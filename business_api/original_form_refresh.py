"""Official-reader original forms installed through the existing source transaction.

No uploaded evidence, credentials, new source records, or scheduler activation.
Capture occurs outside the write transaction; revision + content are rechecked
inside it. Each request installs at most 500 existing records.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from copy import deepcopy
from dataclasses import asdict

from costflow.integrations.lark_nightly_collector import LarkNightlyCollector
from costflow.integrations.original_form_evidence_binding import bind_original_form_evidence

from .models import SourceDeltaCommitRequest, SourceInventoryRequest
from .repository import MutationRejected
from .source_import_changes import (
    FLOW_TRANSACTION_COLUMNS,
    SourceImportChanges,
    _flow_raw_json_payload,
    source_content_hash,
)

_SEAL = object()


def _encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str).encode()


def _digest(value):
    return hashlib.sha256(_encoded(value)).hexdigest()


class _OfficialReceipt:
    """In-memory capability; never accepted from a request body or a file."""
    def __init__(self, seal, *, user, session, run, snapshots, packets, source_proof, remainder_hash,
                 prepared_fingerprints=(), scheduled_original_forms=None):
        if seal is not _SEAL:
            raise ValueError("original_form_receipt_not_official")
        self.seal = seal
        self.owner = (user.org_id, user.user_id, session)
        self.run = dict(run)
        self.snapshots = dict(snapshots)
        self.packets = deepcopy(packets)
        self.source_proof = dict(source_proof)
        self.remainder_hash = remainder_hash
        self.prepared_fingerprints = tuple(prepared_fingerprints)
        self.hash = _digest([self.source_proof, self.remainder_hash, self.snapshots, self.packets, self.prepared_fingerprints])
        self.scheduled_original_forms = scheduled_original_forms


def scheduled_receipt_authority(receipt):
    if receipt is None:
        return None
    if type(receipt) is not _OfficialReceipt or receipt.seal is not _SEAL:
        raise ValueError("original_form_receipt_not_official")
    if receipt.scheduled_original_forms is not None:
        from .original_form_authorization import ScheduledOriginalForms
        if type(receipt.scheduled_original_forms) is not ScheduledOriginalForms:
            raise ValueError("scheduled_original_form_authorization_denied")
    return receipt.scheduled_original_forms


class OriginalFormSink:
    """Minimal registered collector sink, with no business or master side effects."""
    def __init__(self):
        self.groups = {}

    async def original_form_schema(self, sid, schema):
        if sid in self.groups:
            raise ValueError("original_form_duplicate_capture")
        self.groups[sid] = {"source_id": sid, "schema": deepcopy(schema), "records": []}

    async def original_form_page(self, sid, page, cursor, envelope, receipt):
        group = self.groups[sid]
        if page != group.get("last_page", 0) + 1:
            raise ValueError("original_form_page_order")
        group["last_page"] = page
        group["records"].extend(deepcopy(envelope["data"]["items"]))
        if len(_encoded(self.groups)) > 100 * 1024 * 1024:
            raise ValueError("original_form_capture_byte_limit")

    async def original_form_complete(self, sid, receipt, schema_hash):
        group = self.groups[sid]
        group["capture"] = asdict(receipt)
        group["schema_hash"] = schema_hash


async def _read_sources(cur, source_key, org_id, record_keys=None):
    predicate = " and record_key=any(%s::text[])" if record_keys is not None else ""
    params = (org_id, source_key, list(record_keys)) if record_keys is not None else (org_id, source_key)
    await cur.execute(f"select {', '.join(FLOW_TRANSACTION_COLUMNS)},is_deleted "
        "from source_transactions where org_id=%s and source_key=%s "
        "and coalesce(is_deleted,0)=0" + predicate + " order by record_key", params)
    return [dict(row) for row in await cur.fetchall()]


async def admit_original_form_receipt(cur, receipt, *, body, user, changes):
    """Called only within import_source's existing write fence and revision lock."""
    if (not isinstance(receipt, _OfficialReceipt) or receipt.seal is not _SEAL
            or receipt.owner != (user.org_id, user.user_id, body.actor_session_id)
            or body.capture is None or body.capture.run_id != receipt.run["run_id"]
            or body.capture.artifact_sha256 != receipt.hash
            or body.base_revision != receipt.run["base_revision"]
            or changes.changed_rows or changes.removed_keys or body.rows):
        raise ValueError("original_form_receipt_invalid")
    scheduled_scope = None
    if receipt.scheduled_original_forms is not None:
        from .original_form_authorization import require_scheduled_owner
        capability = receipt.scheduled_original_forms
        scheduled_scope = await require_scheduled_owner(capability, capability.schedule.repository.source_refresh,
            user=user, session_id=body.actor_session_id, source_key=body.source_key, cursor=cur)
        if sorted(receipt.packets) != sorted(capability.record_keys):
            raise ValueError("original_form_receipt_invalid")
    from .original_form_source_state import progress_source_proof, read_source_state
    proof, _identities, remainder = await read_source_state(cur, body.source_key, user.org_id,
                                                           selected=receipt.packets)
    if scheduled_scope is not None:
        slot = await capability.schedule._locked_claim(cur, capability.claim, user.org_id)
        if proof != progress_source_proof(slot["progress"]):
            raise ValueError("scheduled_original_form_source_changed")
    if proof != receipt.source_proof or remainder != receipt.remainder_hash:
        raise ValueError("original_form_source_changed_retry")
    rows = await _read_sources(cur, body.source_key, user.org_id, receipt.packets)
    current = {r["record_key"]: source_content_hash(r, body.source_key) for r in rows}
    if (current != receipt.snapshots or set(current) != set(receipt.packets)
            or receipt.hash != _digest([receipt.source_proof, receipt.remainder_hash, receipt.snapshots, receipt.packets,
                                       receipt.prepared_fingerprints])):
        raise ValueError("original_form_source_changed_retry")
    from .original_form_source_state import install_content_fingerprints
    await install_content_fingerprints(cur, body.source_key, user.org_id, receipt.prepared_fingerprints)
    changed = []
    by_key = {row["record_key"]: row for row in rows}
    for key, packet in receipt.packets.items():
        old = by_key[key]
        raw = _flow_raw_json_payload(old.get("raw_json"), old)
        from costflow.integrations.native_approval_source import SCHEMA
        existing = raw.get("_original_form")
        if existing == packet or isinstance(existing, dict) and existing.get("schema") == SCHEMA:
            continue
        raw = deepcopy(raw)
        raw["_original_form"] = deepcopy(packet)
        changed.append({**old, "raw_json": raw})
    return SourceImportChanges(changed, [], len(receipt.packets),
                               content_changed_count=len(changed))


def original_form_pending_keys(rows):
    from costflow.integrations.source_flow_evidence import (
        source_currency_blocking_reason,
        source_supplier_name,
    )
    return sorted(row["record_key"] for row in rows
        if (_flow_raw_json_payload(row.get("raw_json"), row).get("_original_form") or {}).get("unique_request_match") is not True
        or row["source_key"] == "payment_lark" and not source_supplier_name(row)
        or row["source_key"] == "speed_lark" and source_currency_blocking_reason(row))


async def original_form_commit_state(cur, receipt, *, user, source_key):
    """Original mutation readback, saved in its own transaction, not a second job."""
    from .original_form_source_state import SCHEMA, read_source_state
    after, _identities, remainder = await read_source_state(cur, source_key, user.org_id, selected=receipt.packets)
    if (remainder != receipt.remainder_hash or after["identity_hash"] != receipt.source_proof["identity_hash"]
            or after["row_count"] != receipt.source_proof["row_count"]):
        raise ValueError("original_form_source_changed_retry")
    rows = await _read_sources(cur, source_key, user.org_id, receipt.packets)
    return {"schema": SCHEMA, "run_id": receipt.run["run_id"], "before": receipt.source_proof,
            "after": after, "record_keys": sorted(receipt.packets),
            "pending_binding_keys": original_form_pending_keys(rows)}


async def refresh_original_forms(repository, *, user, session_id, source_key,
                                 record_keys, begin_key, impact, operation_id, diagnostics_id, before_commit=None,
                                 capture_id="", scheduled_original_forms=None):
    """Explicit authenticated refresh; existing actor, lease, audit and jobs apply."""
    if scheduled_original_forms is not None:
        raise ValueError("scheduled_original_form_refresh_not_enabled")
    if (user.org_id != "local" or user.role not in {"admin", "super_admin"}
            or not session_id and scheduled_original_forms is None
            or source_key not in {"payment_lark", "speed_lark"}
            or not 1 <= len(record_keys) <= 500 or len(set(record_keys)) != len(record_keys)):
        raise MutationRejected(403, "original_form_refresh_forbidden", "Invalid original form scope")
    store = repository.source_refresh
    cache_owner = (user.org_id, user.user_id, session_id, source_key)
    if scheduled_original_forms is not None:
        cache_owner += (scheduled_original_forms.claim.run_id,)
    options = {}
    if scheduled_original_forms is not None:
        from .original_form_authorization import ScheduledOriginalForms, require_scheduled_owner
        if (type(scheduled_original_forms) is not ScheduledOriginalForms
                or tuple(record_keys) != scheduled_original_forms.record_keys
                or begin_key != scheduled_original_forms.begin_key):
            raise ValueError("scheduled_original_form_authorization_denied")
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await require_scheduled_owner(scheduled_original_forms, store, user=user,
                    session_id=session_id, source_key=source_key, cursor=cur)
        options["scheduled_original_forms"] = scheduled_original_forms
    run = await store.begin(user=user, session_id=session_id,
                            source_key=source_key, begin_key=begin_key, **options)
    if run.get("status") == "succeeded":
        from types import SimpleNamespace
        saved = await repository.source_delta_result(SimpleNamespace(
            source_key=source_key, idempotency_key=run["commit_idempotency_key"]), user=user)
        if saved is None or sorted(saved.original_form_record_keys) != sorted(record_keys):
            raise ValueError("original_form_refresh_replay_scope_mismatch")
        from .original_form_capture_cache import advance_capture
        from .original_form_source_state import receipt_state
        state = receipt_state(saved.model_dump())
        if capture_id:
            await asyncio.to_thread(advance_capture, capture_id, cache_owner, state["before"], state["after"])
        return {"result": saved.model_dump(mode="json"), "selected": len(record_keys),
                "replayed": True, "capture_id": capture_id, "run_id": run["run_id"]}
    if run.get("status", "collecting") != "collecting":
        raise ValueError("original_form_refresh_use_existing_result_or_new_begin_key")
    async def renew():
        while True:
            await asyncio.sleep(25)
            await store.operate(user=user, session_id=session_id, source_key=source_key,
                                run_id=run["run_id"], action="renew", **options)
    renewal = asyncio.create_task(renew())
    try:
        from .original_form_source_state import prepare_content_fingerprints, read_source_state
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("set transaction isolation level repeatable read read only")
                source_proof, source_identities, remainder = await read_source_state(cur, source_key, user.org_id,
                                                                                    selected=record_keys)
                rows = await _read_sources(cur, source_key, user.org_id, record_keys)
                prepared = await prepare_content_fingerprints(cur, source_key, user.org_id, source_identities)
        if source_proof["revision"] != run["base_revision"]:
            raise ValueError("original_form_source_changed_retry")
        if scheduled_original_forms is not None:
            from .original_form_source_state import progress_source_proof
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await require_scheduled_owner(scheduled_original_forms, store, user=user,
                        session_id=session_id, source_key=source_key, cursor=cur)
                    slot = await scheduled_original_forms.schedule._locked_claim(cur, scheduled_original_forms.claim, user.org_id)
                    if source_proof != progress_source_proof(slot["progress"]):
                        raise ValueError("scheduled_original_form_source_changed")
        by_key = {row["record_key"]: row for row in rows}
        identities = [(row["source_key"], str(row.get("source_record_id") or "")) for row in source_identities]
        if len(set(identities)) != len(identities):
            raise ValueError("original_form_source_identity_not_unique")
        if not set(record_keys) <= by_key.keys():
            raise ValueError("original_form_existing_records_required")
        from .original_form_capture_cache import advance_capture, get_capture, put_capture
        selected_identities = [(row["source_key"], str(row.get("source_record_id") or "")) for row in rows]
        if capture_id:
            bound = await asyncio.to_thread(get_capture, capture_id, cache_owner, source_proof, selected_identities)
        else:
            sink = OriginalFormSink()
            units = ("payment",) if source_key == "payment_lark" else ("speed_1", "speed_2", "speed_3")
            for sid in units:
                await LarkNightlyCollector(sink=sink, capture_unit=f"flow:{sid}")(None)
                if renewal.done():
                    renewal.result()
            bound = await asyncio.to_thread(bind_original_form_evidence, source_identities, list(sink.groups.values()))
            capture_id = await asyncio.to_thread(put_capture, cache_owner, source_proof, bound)
            # Drop complete capture/binding bodies before entering the writer.
            del sink, bound
            bound = await asyncio.to_thread(get_capture, capture_id, cache_owner, source_proof, selected_identities)
        del source_identities, identities
        by_identity = {tuple(item["source_identity"]): item for item in bound}
        packets = {}
        pending = 0
        for key in record_keys:
            row = by_key[key]
            identity = [source_key, str(row.get("source_record_id") or "")]
            item = by_identity[tuple(identity)]
            packet = item["original_form"]
            if packet is None:
                pending += 1
                packet = {"schema": "costflow.original-form.v1", "source_identity": identity,
                          "unique_request_match": False,
                          "binding_invalidated_reason": ",".join(item["pending_binding_reasons"])}
            # Approval proofs are never accepted from uploads. The official
            # approval verifier is a separate capability, not a boolean flag.
            if source_key == "payment_lark" and packet.get("unique_request_match"):
                packet["supplier_proof_status"] = "official_approval_verification_required"
            packets[key] = packet
        async def archive_instance(settings, code, data, observed_at):
            from .native_approval_instances import save_instance
            if settings.org_id != user.org_id:
                raise ValueError("native_approval_org_mismatch")
            if before_commit is not None:
                await before_commit()
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await save_instance(cur, org_id=user.org_id, tenant_key=settings.tenant_key,
                                        code=code, instance=data, observed_at=observed_at)

        import os
        archive = archive_instance if os.environ.get("BUSINESS_API_NATIVE_APPROVAL_RUNTIME_ENABLED") == "1" else None
        if source_key == "payment_lark":
            from .original_form_approval import verify_payment_packets
            await verify_payment_packets(packets, archive_instance=archive)
        if source_key == "speed_lark":
            from .original_form_speed_approval import verify_speed_currency_packets
            await verify_speed_currency_packets(packets, archive_instance=archive)
        receipt = _OfficialReceipt(_SEAL, user=user, session=session_id, run=run,
            snapshots={r["record_key"]: source_content_hash(r, source_key) for r in rows}, packets=packets,
            source_proof=source_proof, remainder_hash=remainder,
            prepared_fingerprints=prepared,
            scheduled_original_forms=scheduled_original_forms)
        capture = {k: run[k] for k in ("run_id", "generation", "export_scope_id")}
        capture.update(artifact_sha256=receipt.hash, artifact_bytes=len(_encoded(packets)))
        # No source bodies are submitted: only the private capability may add
        # cached evidence after the ordinary delta's empty preview is checked.
        inventory = SourceInventoryRequest(protocol="source.delta.lark.v2", source_key=source_key,
            base_revision=run["base_revision"], import_mode="incremental", items=[], capture=capture)
        compared = await repository.compare_source_inventory(inventory, user=user, actor_session_id=session_id, **options)
        body = SourceDeltaCommitRequest(source_kind="source_rows", source_key=source_key,
            base_revision=run["base_revision"], actor_session_id=session_id,
            idempotency_key=run["commit_idempotency_key"], client_import_id=run["commit_idempotency_key"],
            capture=capture, inventory=inventory, inventory_hash=compared.inventory_hash, preview_only=True)
        preview = await repository.preview_source_delta(body, user=user, **options)
        if preview.source_conflicts:
            raise ValueError("original_form_source_conflict")
        body = body.model_copy(update={"preview_only": False, "preview_hash": preview.preview_hash})
        if before_commit is not None:
            await before_commit()
        result = await repository.import_source(body, user=user, impact=impact,
            operation_id=operation_id, diagnostics_id=diagnostics_id, original_form_receipt=receipt)
        from .original_form_source_state import receipt_state
        state = receipt_state(result.model_dump())
        await asyncio.to_thread(advance_capture, capture_id, cache_owner, state["before"], state["after"])
        return {"result": result.model_dump(mode="json"), "selected": len(packets), "capture_id": capture_id,
                "run_id": run["run_id"],
                "pending_binding": pending, "supplier_proof_verified": sum(p.get("supplier_proof_status") == "official_approval_verified" for p in packets.values())}
    except BaseException:
        try:
            await store.operate(user=user, session_id=session_id, source_key=source_key,
                                run_id=run["run_id"], action="failed", **options)
        except Exception:
            pass  # Preserve the actual cause; the bounded lease still expires.
        raise
    finally:
        renewal.cancel()
        try:
            await renewal
        except asyncio.CancelledError:
            pass
