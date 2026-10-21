"""Desktop encoding for source.delta.v1; server always verifies supplied hashes."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import UTC, datetime

from costflow.schema import record_id_for_key

# Versioned wire fields, checked against server normalization in contract tests.
_FIELDS = (
    "record_key source_key flow_type request_no status desc_project has_attachment url "
    "attachment_count desc_reason desc_details desc_cost_code sw_cost_code payer payee amount "
    "flow_split_amount sw_split_amount d_door_numbers fg_door_numbers desc_project_addr "
    "sw_project_addr split_row_type split_basis remark source_sheet source_record_id"
).split()
_RECEIPTS = {"imported_at", "updated_at", "source_artifact_path", "source_batch_id"}
SOURCE_DELTA_REQUEST_PATHS = frozenset({"/source/inventory", "/source/delta"})
# Snapshot deletion detection requires the complete identity/hash inventory,
# even when only 200 bodies changed. Keep both client encoding and API ingress
# bounded; other endpoints retain the ordinary request limit.
MAX_SOURCE_DELTA_REQUEST_BYTES = 8 * 1024 * 1024


def encode_source_delta_request(body):
    from .raw_file_import_client import RawImportFailed

    encoded = bytearray()
    for chunk in json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).iterencode(body):
        chunk = chunk.encode("utf-8")
        if len(encoded) + len(chunk) > MAX_SOURCE_DELTA_REQUEST_BYTES:
            raise RawImportFailed("source delta request exceeds 8 MiB", status=413,
                                  code="request_body_too_large")
        encoded.extend(chunk)
    return bytes(encoded)


def _validate_currency(value):
    for key in ("currency", "currency_code", "base_currency"):
        currency = value.get(key)
        if currency not in (None, "") and str(currency).strip() != "USD":
            raise ValueError("source delta requires USD currency")
    raw = value.get("raw_json")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            return
    if isinstance(raw, dict):
        _validate_currency(raw)


def normalized_source_row(row):
    """Apply the same inherited currency that SourceImportRequest supplies."""
    _validate_currency(row)
    return {**row, "currency": "USD"}


def source_content_hash(row, source_key):
    row = normalized_source_row(row)
    values = {key: str(row.get(key) or "").strip() for key in _FIELDS}
    values["source_key"] = source_key
    try:
        values["source_row"] = int(row["source_row"]) if row.get("source_row") not in (None, "") else None
    except (TypeError, ValueError):
        values["source_row"] = None
    values["source_record_id"] = values["source_record_id"] or str(record_id_for_key(values["record_key"]))
    raw = row.get("raw_json")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            raw = {"raw_text": raw}
        else:
            raw = parsed if isinstance(parsed, dict) else {"raw_value": parsed}
    elif not isinstance(raw, dict):
        raw = row
    raw = normalized_source_row(raw)
    values["raw_json"] = {key: value for key, value in raw.items() if key not in _RECEIPTS}
    encoded = json.dumps({"schema": "source.content.v1", "values": values},
                         ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                         default=lambda value: value.astimezone(UTC).isoformat() if isinstance(value, datetime) else str(value))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def build_source_inventory(rows, *, source_key, base_revision, import_mode):
    if import_mode not in {"snapshot", "incremental"}:
        raise ValueError("invalid source delta import mode")
    selected = {}
    for row in rows:
        key = str(row.get("record_key") or "").strip()
        if not key or key != row.get("record_key") or key in selected:
            raise ValueError("source delta requires unique stable record identities")
        selected[key] = source_content_hash(row, source_key)
    protocol = "source.delta.lark.v2" if source_key in {"speed_lark", "payment_lark"} else "source.delta.v1"
    return {"protocol": protocol, "source_key": source_key,
            "base_revision": base_revision, "import_mode": import_mode,
            "items": [{"record_key": key, "content_hash": selected[key]} for key in sorted(selected)]}


class SourceDeltaWorker:
    """Use the existing worker lifecycle and authenticated raw-client transport."""

    def __init__(self, client, request, *, source_key, resume_existing=False):
        self.client, self.request, self.source_key = client, request, source_key
        self.resume_existing = resume_existing
        self.cancelled = threading.Event()
        self.commit_body = None
        self.result = None
        self.commit_encoding = ""

    def cancel(self):
        self.cancelled.set()
        self.client.cancel_active()

    def _check_cancelled(self):
        from .raw_file_import_client import ImportCancelled

        if self.cancelled.is_set():
            raise ImportCancelled("source delta import cancelled")

    def _post(self, path, body):
        from .raw_file_import_client import RawImportFailed, _json_body
        from .source_delta_wire import (
            SOURCE_DELTA_ENCODING,
            SourceDeltaSizeError,
            encode_compressed_source_delta,
        )

        route = path.split("?", 1)[0]
        try:
            encoded = encode_source_delta_request(body) if route in SOURCE_DELTA_REQUEST_PATHS else _json_body(body)
        except RawImportFailed as exc:
            if (route != "/source/delta" or self.commit_encoding != SOURCE_DELTA_ENCODING
                    or exc.code != "request_body_too_large"):
                raise
            try:
                encoded = encode_compressed_source_delta(body, wire_limit=MAX_SOURCE_DELTA_REQUEST_BYTES)
            except SourceDeltaSizeError as size_error:
                raise RawImportFailed(str(size_error), status=413, code="request_body_too_large") from size_error
        return self.client._send_json(self.request, path=path, body=encoded)

    def preview(self, *, progress=None):
        from costflow.integrations.source_ingestion import transform_artifact_to_flow_rows

        from .raw_file_import_client import RawImportFailed

        self._check_cancelled()
        if self.resume_existing:
            try:
                self.result = self._post("/source/delta/result", {
                    "source_key": self.source_key, "idempotency_key": self.request.idempotency_key})
            except RawImportFailed as exc:
                if exc.status != 404 or exc.code != "source_delta_not_found":
                    raise
            else:
                return {**self.result, "status": "succeeded"}
        rows = [normalized_source_row(row) for row in
                transform_artifact_to_flow_rows(self.source_key, self.request.file_path)]
        capture = getattr(self.request, "capture", None)
        if capture is not None:
            capture.verify_file(self.request.file_path)
            from costflow.integrations.lark_identity import coalesce_lark_parents

            rows = coalesce_lark_parents(rows, strict_batch=True)
        self._check_cancelled()
        inventory = build_source_inventory(rows, source_key=self.source_key,
            base_revision=self.request.base_revision, import_mode=self.request.import_mode)
        if capture is not None:
            capture.verify_file(self.request.file_path)
            inventory["capture"] = dict(capture.binding)
        checked = self._post("/source/inventory", inventory)
        self.commit_encoding = checked.get("commit_encoding", "")
        self._check_cancelled()
        needed = set(checked["upload_record_keys"])
        if not needed.issubset({row["record_key"] for row in rows}):
            raise ValueError("source inventory requested an unknown record")
        self.commit_body = {"source_kind": "source_rows", "source_key": self.source_key,
            "base_revision": self.request.base_revision, "client_import_id": self.request.idempotency_key,
            "actor_session_id": self.request.actor_session_id, "idempotency_key": self.request.idempotency_key,
            "source_detail": os.path.basename(self.request.file_path), "import_mode": self.request.import_mode,
            "rows": [row for row in rows if row["record_key"] in needed], "inventory": inventory,
            "inventory_hash": checked["inventory_hash"], "removed_record_keys": checked["removed_record_keys"]}
        if capture is not None:
            self.commit_body["capture"] = dict(capture.binding)
        if progress:
            progress(len(rows), len(rows))
        result = {"status": "awaiting_confirmation", "run_id": self.request.idempotency_key,
            "report": {"rows": len(rows), "import_mode": self.request.import_mode,
                "source_conflicts": [json.loads(row["raw_json"])["__lark_identity_conflict"] for row in rows
                    if isinstance(row.get("raw_json"), str) and "__lark_identity_conflict" in json.loads(row["raw_json"])],
                "delta_upload_rows": len(needed), "identity_reconciliation": {
                    "counts": {"exact_existing": checked["unchanged_count"], "retire": len(checked["removed_record_keys"])},
                    "missing_record_keys": checked["removed_record_keys"], "confirm_allowed": True}}}
        if checked.get("preview_supported") is True:
            preview = self._post("/source/delta?preview=true", {**self.commit_body, "preview_only": True})
            self._check_cancelled()
            counts = preview.get("counts")
            preview_hash = preview.get("preview_hash", "")
            required = {"added_rows", "restored_rows", "content_changed_rows", "provenance_only_rows",
                        "removed_rows", "unchanged_rows"}
            if (preview.get("status") != "awaiting_confirmation" or preview.get("source_key") != self.source_key
                    or preview.get("base_revision") != self.request.base_revision
                    or not isinstance(counts, dict) or not required.issubset(counts)
                    or any(type(counts[k]) is not int or counts[k] < 0 for k in required)
                    or len(preview_hash) != 64 or any(c not in "0123456789abcdef" for c in preview_hash)):
                raise ValueError("source preview returned an invalid scope or change summary")
            self.commit_body["preview_hash"] = preview_hash
            result["report"]["source_change_counts"] = counts
            result["report"]["source_conflicts"] = preview.get("source_conflicts", [])
        return result

    def confirm(self, *, ramp_resolutions=None):
        self._check_cancelled()
        if ramp_resolutions:
            raise ValueError("Ramp reconciliation requires its dedicated source lifecycle")
        if self.result is None:
            if self.commit_body is None:
                raise ValueError("source delta requires a confirmed preview")
            capture = getattr(self.request, "capture", None)
            if capture is not None:
                capture.verify_file(self.request.file_path)
            try:
                self.result = self._post("/source/delta", self.commit_body)
            except Exception as exc:
                if capture is None or not bool(getattr(exc, "retryable", False)):
                    raise
                # Do not issue a new generation or change the request on an
                # uncertain response. The result route waits for its original tx.
                try:
                    self.result = self._post("/source/delta/result", {
                        "source_key": self.source_key, "idempotency_key": self.request.idempotency_key})
                except Exception:
                    raise exc from None
        return {**self.result, "status": "succeeded"}

    def cancel_preview(self):
        self.cancelled.set()
        self.commit_body = None
        return {"status": "cancelled"}
