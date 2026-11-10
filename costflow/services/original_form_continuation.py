"""Continue original-form verification in the existing import worker, with receipts."""
import hashlib
import json
import uuid

from costflow.db import SettingsDAO
from costflow.services.original_form_batches import (
    original_form_chunk_size,
    require_original_form_receipt,
)


def continue_original_forms(client, db, response, *, progress=None, cancelled=None):
    source = response.get("source_key")
    if source in {"speed_lark", "payment_lark"} and "changed_record_keys" not in response:
        return {"status": "pending", "error_code": "original_form_change_scope_unavailable", "remaining": "unknown"}
    keys = sorted(set(response.get("changed_record_keys") or []))
    if source not in {"speed_lark", "payment_lark"} or not keys:
        return {"status": "not_required", "remaining": 0}
    scope = hashlib.sha256(json.dumps([source, response.get("source_batch_id"), keys]).encode()).hexdigest()
    slot = "imports.original_forms." + scope
    settings = SettingsDAO(db)
    raw = settings.get(slot, "")
    state = json.loads(raw) if raw else {"completed": [], "capture_id": "", "pending": None}
    session = client._actor_session()
    if state.get("session") not in (None, session):
        return {"status": "blocked", "error_code": "original_form_resume_session_changed",
                "remaining": len(set(keys)-set(state.get("completed", [])))}
    state["session"] = session
    def save():
        settings.set(slot, json.dumps(state, sort_keys=True))
    def stopped(code, status="pending"):
        save()
        return {"status": status, "error_code": code, "completed": len(state['completed']),
                "remaining": len(set(keys)-set(state['completed'])), "resume_scope": scope}
    chunk = original_form_chunk_size(source)
    expired_retry = False
    while True:
        if cancelled and cancelled():
            return stopped("original_form_paused_after_source_commit")
        remaining = [key for key in keys if key not in state["completed"]]
        if not remaining:
            settings.set(slot, "")
            return {"status": "completed", "completed": len(keys), "remaining": 0}
        pending = state.get("pending")
        if pending:
            try:
                current = client._request("POST", f"/source/refresh/{pending['run_id']}",
                    payload={"source_key": source, "action": "read"})
            except Exception:
                return stopped("original_form_outcome_unknown")
            status = current.get("status")
            if status == "collecting":
                return stopped("original_form_run_still_collecting")
            if status in {"failed", "cancelled", "expired", "superseded"}:
                state["pending"] = None
                save()
                pending = None
            elif status != "succeeded":
                return stopped("original_form_run_state_unknown")
        if not pending:
            opening = state.get("opening")
            if not opening:
                opening = {"begin_key": str(uuid.uuid4()), "record_keys": remaining[:chunk]}
                state["opening"] = opening
                save()
            try:
                # begin is idempotent for this owner/source/key. If its reply
                # was lost, recover that same lease, never create a new chain.
                run = client._request("POST", "/source/refresh/begin",
                    payload={"source_key": source, "begin_key": opening["begin_key"]})
            except Exception as exc:
                return stopped(str(getattr(exc, "code", "original_form_begin_failed")))
            pending = {"run_id": run["run_id"], **opening}
            state["pending"] = pending
            state.pop("opening", None)
            save()
        try:
            value = client._request("POST", "/source/refresh/original-forms", timeout_seconds=300,
                payload={"source_key": source, "begin_key": pending["begin_key"],
                         "record_keys": pending["record_keys"], "capture_id": state["capture_id"]})
            receipt = value.get("result", {})
            try:
                require_original_form_receipt(receipt, pending["record_keys"])
            except ValueError:
                return stopped("original_form_receipt_scope_mismatch")
            state["completed"] = sorted(set(state["completed"]) | set(pending["record_keys"]))
            state["capture_id"] = value.get("capture_id") or ""
            state["pending"] = None
            expired_retry = False
            save()
            if progress:
                progress(len(state["completed"]), len(keys))
        except Exception as exc:
            code = str(getattr(exc, "code", "original_form_outcome_unknown"))
            if code in {"original_form_capture_expired", "original_form_capture_source_changed"} and not expired_retry:
                # These failures occur before receipt admission; still read the
                # lease before abandoning it. Never repeat an uncertain write.
                try:
                    run = client._request("POST", f"/source/refresh/{pending['run_id']}",
                        payload={"source_key": source, "action": "read"})
                except Exception:
                    return stopped("original_form_outcome_unknown")
                if run.get("status") == "failed":
                    state.update(capture_id="", pending=None)
                    expired_retry = True
                    save()
                    continue
            blocked = getattr(exc, "status_code", None) == 403 or any(word in code for word in ("forbidden", "denied", "permission"))
            return stopped(code, "blocked" if blocked else "pending")
