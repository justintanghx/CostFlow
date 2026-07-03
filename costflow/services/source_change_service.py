"""Cloud-ready row-delta staging for imported source transactions."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from typing import Any

from ..db import Database, FlowTransactionDAO, SettingsDAO
from ..master_data_sync import LOCAL_ORG_ID
from .business_edit_service import ensure_change_envelope_payload
from .source_versioning import compute_row_hash
from .sync_contracts import ChangeEnvelope, MutationContext

SOURCE_ROW_ENTITY = "source_row"
SOURCE_ROW_TABLE = "cloud_source_rows"
SOURCE_ROW_DELTA_ENV = "COSTFLOW_SOURCE_ROW_DELTA_SYNC"


SOURCE_ROW_DELTA_SETTING = "sync.source_row_delta_enabled"


def source_row_delta_enabled(db: Database | None = None) -> bool:
    """Feature gate for the 2.2 cloud-ready source-row lane."""

    if os.environ.get(SOURCE_ROW_DELTA_ENV, "0") == "1":
        return True
    if db is None:
        return False
    try:
        return str(SettingsDAO(db).get(SOURCE_ROW_DELTA_SETTING, "0") or "0") == "1"
    except Exception:  # noqa: BLE001 - settings are best-effort; default to disabled.
        return False


class SourceChangeService:
    """Stage explicit user-imported source rows as row-level cloud deltas.

    This service is the write boundary for source data.  It does not infer local
    cache differences by scanning ``flow_transactions`` on a timer; callers must
    pass the rows produced by a real user import/refresh action.
    """

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id

    def record_source_snapshot(
        self,
        source_key: str,
        rows: list[Mapping[str, Any]],
        *,
        context: MutationContext,
        import_batch_id: str = "",
    ) -> dict[str, int]:
        incoming = {
            str(row.get("record_key") or ""): row
            for row in rows
            if str(row.get("record_key") or "")
        }
        current = self._current_rows(source_key)
        now = str(time.time())
        result = {"inserted": 0, "updated": 0, "deleted": 0, "unchanged": 0, "queued": 0}
        with self.db.transaction() as conn:
            for record_key, row in sorted(incoming.items()):
                row_hash = compute_row_hash(row)
                old = current.get(record_key)
                old_hash = str(old.get("row_hash") or "") if old else ""
                was_deleted = int(old.get("is_deleted") or 0) == 1 if old else False
                if old and not was_deleted and old_hash == row_hash:
                    result["unchanged"] += 1
                    continue
                revision = int(old.get("revision") or 0) + 1 if old else 1
                payload = _flow_payload(row)
                envelope = ChangeEnvelope(
                    entity=SOURCE_ROW_ENTITY,
                    primary_key={
                        "org_id": self.org_id,
                        "source_key": source_key,
                        "record_key": record_key,
                    },
                    row_payload=payload,
                    base_revision=int(old.get("revision") or 0) if old else None,
                    base_row_hash=old_hash,
                    reason=context.action,
                    source_module="source_change_service",
                    context=context,
                )
                self._upsert_source_row(
                    conn,
                    source_key=source_key,
                    record_key=record_key,
                    row_hash=row_hash,
                    base_row_hash=envelope.base_row_hash,
                    payload=payload,
                    source_row=_as_int(row.get("source_row")),
                    source_updated_at=str(row.get("updated_at") or ""),
                    import_batch_id=import_batch_id or context.client_request_id,
                    updated_at=now,
                    revision=revision,
                    updated_by=context.actor_user_id,
                    is_deleted=0,
                    deleted_at=None,
                    client_request_id=context.client_request_id,
                    raw_json={"change": _envelope_payload(envelope)},
                )
                self._enqueue(conn, source_key, record_key, "upsert", context, now)
                result["queued"] += 1
                result["updated" if old else "inserted"] += 1

            missing = sorted(set(current) - set(incoming))
            for record_key in missing:
                old = current[record_key]
                if int(old.get("is_deleted") or 0) == 1:
                    result["unchanged"] += 1
                    continue
                revision = int(old.get("revision") or 0) + 1
                envelope = ChangeEnvelope(
                    entity=SOURCE_ROW_ENTITY,
                    primary_key={
                        "org_id": self.org_id,
                        "source_key": source_key,
                        "record_key": record_key,
                    },
                    base_revision=int(old.get("revision") or 0),
                    base_row_hash=str(old.get("row_hash") or ""),
                    delete_flag=True,
                    reason=context.action,
                    source_module="source_change_service",
                    context=context,
                )
                self._upsert_source_row(
                    conn,
                    source_key=source_key,
                    record_key=record_key,
                    row_hash=str(old.get("row_hash") or ""),
                    base_row_hash=envelope.base_row_hash,
                    payload={},
                    source_row=_as_int(old.get("source_row")),
                    source_updated_at=str(old.get("source_updated_at") or ""),
                    import_batch_id=import_batch_id or context.client_request_id,
                    updated_at=now,
                    revision=revision,
                    updated_by=context.actor_user_id,
                    is_deleted=1,
                    deleted_at=now,
                    client_request_id=context.client_request_id,
                    raw_json={"change": _envelope_payload(envelope)},
                )
                self._enqueue(conn, source_key, record_key, "delete", context, now)
                result["queued"] += 1
                result["deleted"] += 1
        return result

    def _current_rows(self, source_key: str) -> dict[str, Mapping[str, Any]]:
        return {
            str(row["record_key"]): {key: row[key] for key in row.keys()}
            for row in self.db.fetchall(
                """
                SELECT * FROM cloud_source_rows
                WHERE org_id=? AND source_key=?
                """,
                (self.org_id, source_key),
            )
        }

    def _upsert_source_row(self, conn, **values: Any) -> None:
        payload_json = json.dumps(values.pop("payload"), ensure_ascii=False, sort_keys=True)
        raw_json = json.dumps(values.pop("raw_json"), ensure_ascii=False, sort_keys=True)
        conn.execute(
            """
            INSERT INTO cloud_source_rows(
                org_id, source_key, record_key, row_hash, base_row_hash,
                payload_json, source_row, source_updated_at, import_batch_id,
                created_at, updated_at, revision, updated_by, is_deleted,
                deleted_at, client_request_id, raw_json
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(org_id, source_key, record_key) DO UPDATE SET
                row_hash=excluded.row_hash,
                base_row_hash=excluded.base_row_hash,
                payload_json=excluded.payload_json,
                source_row=excluded.source_row,
                source_updated_at=excluded.source_updated_at,
                import_batch_id=excluded.import_batch_id,
                updated_at=excluded.updated_at,
                revision=excluded.revision,
                updated_by=excluded.updated_by,
                is_deleted=excluded.is_deleted,
                deleted_at=excluded.deleted_at,
                client_request_id=excluded.client_request_id,
                raw_json=excluded.raw_json
            """,
            (
                self.org_id,
                values["source_key"],
                values["record_key"],
                values["row_hash"],
                values["base_row_hash"],
                payload_json,
                values["source_row"],
                values["source_updated_at"],
                values["import_batch_id"],
                values["updated_at"],
                values["updated_at"],
                values["revision"],
                values["updated_by"],
                values["is_deleted"],
                values["deleted_at"],
                values["client_request_id"],
                raw_json,
            ),
        )

    def _enqueue(
        self,
        conn,
        source_key: str,
        record_key: str,
        action: str,
        context: MutationContext,
        now: str,
    ) -> None:
        payload = {
            "org_id": self.org_id,
            "source_key": source_key,
            "record_key": record_key,
            "client_request_id": context.client_request_id,
            "outbox_created_by": "user_action",
        }
        payload = ensure_change_envelope_payload(
            payload,
            entity_type=SOURCE_ROW_ENTITY,
            entity_key=f"{source_key}:{record_key}",
            action=action,
            source_module="costflow.services.source_change_service.SourceChangeService._enqueue",
        )
        conn.execute(
            """
            INSERT INTO sync_queue(
                entity_type, entity_key, action, payload_json,
                status, attempts, created_at, updated_at
            ) VALUES(?,?,?,?, 'pending', 0, ?, ?)
            ON CONFLICT(entity_type, entity_key) WHERE status='pending'
            DO UPDATE SET
                action=excluded.action,
                payload_json=excluded.payload_json,
                updated_at=excluded.updated_at,
                attempts=0,
                last_error=NULL
            """,
            (
                SOURCE_ROW_ENTITY,
                f"{source_key}:{record_key}",
                action,
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
                now,
                now,
            ),
        )


def apply_cloud_source_row_to_flow(db: Database, row: Mapping[str, Any]) -> str:
    """Apply one accepted cloud source row to the local display cache."""

    source_key = str(row.get("source_key") or "")
    record_key = str(row.get("record_key") or "")
    if not source_key or not record_key:
        return ""
    if int(row.get("is_deleted") or 0) == 1:
        db.execute(
            "DELETE FROM flow_transactions WHERE source_key=? AND record_key=?",
            (source_key, record_key),
        )
        return source_key
    payload = _loads(row.get("payload_json"))
    if not payload:
        return ""
    payload["source_key"] = source_key
    payload["record_key"] = record_key
    columns = [name for name in FlowTransactionDAO.COLUMNS if name in payload]
    if "record_key" not in columns:
        columns.insert(0, "record_key")
    if "source_key" not in columns:
        columns.insert(1, "source_key")
    assignments = ", ".join(f"{name}=excluded.{name}" for name in columns if name != "record_key")
    sql = (
        f"INSERT INTO flow_transactions({', '.join(columns)}) "
        f"VALUES({', '.join('?' for _ in columns)}) "
        f"ON CONFLICT(record_key) DO UPDATE SET {assignments}"
    )
    db.execute(sql, [_coerce_flow_value(name, payload.get(name)) for name in columns])
    return source_key


def _flow_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {name: row.get(name) for name in FlowTransactionDAO.COLUMNS if name in row}


def _envelope_payload(envelope: ChangeEnvelope) -> dict[str, Any]:
    return {
        "entity": envelope.entity,
        "primary_key": dict(envelope.primary_key),
        "base_revision": envelope.base_revision,
        "base_row_hash": envelope.base_row_hash,
        "delete_flag": envelope.delete_flag,
        "reason": envelope.reason,
        "source_module": envelope.source_module,
        "client_request_id": envelope.context.client_request_id if envelope.context else "",
    }


def _loads(payload: Any) -> dict[str, Any]:
    if isinstance(payload, Mapping):
        return dict(payload)
    try:
        data = json.loads(payload or "{}")
        return data if isinstance(data, dict) else {}
    except (TypeError, json.JSONDecodeError):
        return {}


def _as_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _coerce_flow_value(name: str, value: Any) -> Any:
    if name == "source_row":
        return _as_int(value)
    if name in {"imported_at", "updated_at"}:
        try:
            return float(value)
        except (TypeError, ValueError):
            return time.time()
    if name == "raw_json" and isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return value
