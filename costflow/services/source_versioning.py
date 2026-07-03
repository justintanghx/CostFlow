"""Source versioning, row fingerprints and mockable background refresh services."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol

from ..db import AuditLogDAO, ConflictLogDAO, Database, FlowTransactionDAO, SyncQueueDAO
from ..master_data_sync import LOCAL_ORG_ID
from ..schema import record_id_for_key

ROW_NEW = "new"
ROW_UPDATED = "updated"
ROW_MISSING = "missing_candidate"
ROW_UNCHANGED = "unchanged"

BROWSER_SESSION_VALID = "session_valid"
BROWSER_LOGIN_REQUIRED = "login_required"
BROWSER_DOWNLOAD_SUCCESS = "download_success"
BROWSER_DOWNLOAD_FAILED = "download_failed"
BROWSER_HEADLESS_BLOCKED_FALLBACK = "headless_blocked_fallback"

SENSITIVE_PATTERN = re.compile(
    r"(?i)(token|cookie|password|passwd|authorization|secret)=([^;\s]+)"
)


@dataclass(frozen=True)
class RowFingerprint:
    source_key: str
    version_id: str
    record_key: str
    row_hash: str


@dataclass(frozen=True)
class RowDiff:
    record_key: str
    state: str
    changed_fields: Mapping[str, tuple[Any, Any]] = field(default_factory=dict)


@dataclass(frozen=True)
class OverwritePrompt:
    record_key: str
    field_key: str
    previous_source_value: Any
    incoming_source_value: Any
    local_edited_value: Any
    source_version_id: str
    editor: str = ""
    edit_timestamp: float | None = None


@dataclass(frozen=True)
class SourceVersionResult:
    source_key: str
    version_id: str
    artifact_hash: str
    row_count: int
    row_fingerprint_hash: str
    insert_count: int
    update_count: int
    delete_or_missing_count: int
    diffs: tuple[RowDiff, ...]
    conflicts: tuple[OverwritePrompt, ...] = ()


@dataclass(frozen=True)
class RollbackPlan:
    source_key: str
    version_id: str
    affected_record_keys: tuple[str, ...]
    rollback_rows: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True)
class BrowserRefreshResult:
    status: str
    source_key: str
    artifact_path: str = ""
    message: str = ""


class BrowserDownloadAdapter(Protocol):
    def validate_session(self, source_key: str) -> bool:
        ...

    def download(self, source_key: str, *, headless: bool = True) -> BrowserRefreshResult:
        ...


class SourceVersionService:
    """Local DAO/service for source fingerprints and incremental import decisions."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID, client_id: str = "local"):
        self.db = db
        self.org_id = org_id
        self.client_id = client_id
        self.audit = AuditLogDAO(db)
        self.conflicts = ConflictLogDAO(db)
        self.sync_queue = SyncQueueDAO(db)

    def record_version(
        self,
        source_key: str,
        rows: list[Mapping[str, Any]],
        *,
        artifact_bytes: bytes | None = None,
        artifact_name: str = "",
        created_by: str = "local",
        version_id: str | None = None,
        source_updated_at: str = "",
        apply: bool = False,
    ) -> SourceVersionResult:
        artifact_hash = sha256_bytes(artifact_bytes or _rows_payload(rows))
        version_id = version_id or f"{source_key}:{artifact_hash[:12]}:{int(time.time())}"
        fingerprints = {
            str(row.get("record_key") or ""): compute_row_hash(row)
            for row in rows
            if str(row.get("record_key") or "")
        }
        latest = self.latest_fingerprints(source_key)
        diffs = tuple(_diff_rows(rows, fingerprints, latest))
        row_fingerprint_hash = collection_hash(fingerprints)
        result = SourceVersionResult(
            source_key=source_key,
            version_id=version_id,
            artifact_hash=artifact_hash,
            row_count=len(fingerprints),
            row_fingerprint_hash=row_fingerprint_hash,
            insert_count=sum(1 for diff in diffs if diff.state == ROW_NEW),
            update_count=sum(1 for diff in diffs if diff.state == ROW_UPDATED),
            delete_or_missing_count=sum(1 for diff in diffs if diff.state == ROW_MISSING),
            diffs=diffs,
        )
        self._write_version_record(
            result,
            artifact_name=artifact_name,
            source_updated_at=source_updated_at,
            created_by=created_by,
        )
        self._write_fingerprints(source_key, version_id, fingerprints)
        if apply:
            result = self.apply_incremental_import(result, rows, imported_by=created_by)
        return result

    def latest_fingerprints(self, source_key: str) -> dict[str, str]:
        version = self.db.fetchone(
            """
            SELECT version_id FROM cloud_source_version_records
            WHERE org_id=? AND source_key=? AND is_deleted=0
            ORDER BY created_at DESC, version_id DESC
            LIMIT 1
            """,
            (self.org_id, source_key),
        )
        if not version:
            return {}
        return {
            str(row["record_key"]): str(row["row_hash"])
            for row in self.db.fetchall(
                """
                SELECT record_key, row_hash FROM cloud_source_row_fingerprints
                WHERE org_id=? AND source_key=? AND version_id=? AND is_deleted=0
                """,
                (self.org_id, source_key, version["version_id"]),
            )
        }

    def apply_incremental_import(
        self,
        version: SourceVersionResult,
        rows: list[Mapping[str, Any]],
        *,
        imported_by: str = "local",
    ) -> SourceVersionResult:
        rows_by_key = {str(row.get("record_key") or ""): row for row in rows}
        old_rows = {
            str(row.get("record_key") or ""): row
            for row in FlowTransactionDAO(self.db).all_rows()
            if row.get("source_key") == version.source_key
        }
        conflicts: list[OverwritePrompt] = []
        rollback_rows = []
        affected = []
        for diff in version.diffs:
            if diff.state not in {ROW_NEW, ROW_UPDATED}:
                continue
            incoming = dict(rows_by_key.get(diff.record_key, {}))
            if not incoming:
                continue
            old = old_rows.get(diff.record_key)
            if old:
                rollback_rows.append(dict(old))
            conflict_fields = self._conflict_prompts(diff, old or {}, incoming, version.version_id)
            conflicts.extend(conflict_fields)
            if conflict_fields:
                for prompt in conflict_fields:
                    self.conflicts.append(
                        entity_type="flow_transaction",
                        entity_key=prompt.record_key,
                        field_key=prompt.field_key,
                        local_value=str(prompt.local_edited_value),
                        remote_value=str(prompt.incoming_source_value),
                        payload={"source_version_id": version.version_id},
                    )
                continue
            self._upsert_flow_row(incoming)
            affected.append(diff.record_key)
        self._write_import_version(
            version,
            affected_record_keys=tuple(affected),
            rollback_rows=tuple(rollback_rows),
            imported_by=imported_by,
        )
        if affected:
            self.audit.append(
                entity_type="source_version",
                entity_key=version.version_id,
                action="incremental_import",
                source_window="source_versioning",
                created_by=imported_by,
                payload={"affected_record_keys": affected},
            )
        return SourceVersionResult(
            source_key=version.source_key,
            version_id=version.version_id,
            artifact_hash=version.artifact_hash,
            row_count=version.row_count,
            row_fingerprint_hash=version.row_fingerprint_hash,
            insert_count=version.insert_count,
            update_count=version.update_count,
            delete_or_missing_count=version.delete_or_missing_count,
            diffs=version.diffs,
            conflicts=tuple(conflicts),
        )

    def rollback_plan(self, source_key: str, version_id: str) -> RollbackPlan:
        row = self.db.fetchone(
            """
            SELECT affected_record_keys, raw_json FROM cloud_source_import_versions
            WHERE org_id=? AND source_key=? AND version_id=? AND client_id=?
            """,
            (self.org_id, source_key, version_id, self.client_id),
        )
        if not row:
            return RollbackPlan(source_key, version_id, (), ())
        raw = _loads(row["raw_json"])
        return RollbackPlan(
            source_key=source_key,
            version_id=version_id,
            affected_record_keys=tuple(_loads(row["affected_record_keys"]).get("keys", ())),
            rollback_rows=tuple(raw.get("rollback_rows", ())),
        )

    def _write_version_record(
        self,
        result: SourceVersionResult,
        *,
        artifact_name: str,
        source_updated_at: str,
        created_by: str,
    ) -> None:
        now = str(time.time())
        self.db.execute(
            """
            INSERT INTO cloud_source_version_records(
                org_id, source_key, version_id, source_updated_at, artifact_name,
                artifact_hash, row_count, insert_count, update_count,
                delete_or_missing_count, row_fingerprint_hash, created_by,
                created_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(org_id, source_key, version_id) DO UPDATE SET
                artifact_hash=excluded.artifact_hash,
                row_count=excluded.row_count,
                insert_count=excluded.insert_count,
                update_count=excluded.update_count,
                delete_or_missing_count=excluded.delete_or_missing_count,
                row_fingerprint_hash=excluded.row_fingerprint_hash,
                updated_at=excluded.updated_at,
                revision=cloud_source_version_records.revision+1
            """,
            (
                self.org_id,
                result.source_key,
                result.version_id,
                source_updated_at,
                artifact_name,
                result.artifact_hash,
                result.row_count,
                result.insert_count,
                result.update_count,
                result.delete_or_missing_count,
                result.row_fingerprint_hash,
                created_by,
                now,
                now,
            ),
        )

    def _write_fingerprints(
        self, source_key: str, version_id: str, fingerprints: Mapping[str, str]
    ) -> None:
        now = str(time.time())
        for record_key, row_hash in fingerprints.items():
            self.db.execute(
                """
                INSERT OR REPLACE INTO cloud_source_row_fingerprints(
                    org_id, source_key, version_id, record_key, row_hash, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?)
                """,
                (self.org_id, source_key, version_id, record_key, row_hash, now, now),
            )

    def _write_import_version(
        self,
        version: SourceVersionResult,
        *,
        affected_record_keys: tuple[str, ...],
        rollback_rows: tuple[Mapping[str, Any], ...],
        imported_by: str,
    ) -> None:
        now = str(time.time())
        payload = {
            "rollback_rows": list(rollback_rows),
            "imported_by": imported_by,
        }
        self.db.execute(
            """
            INSERT OR REPLACE INTO cloud_source_import_versions(
                org_id, source_key, version_id, client_id, imported_at,
                affected_record_keys, rollback_payload_ref, created_at, updated_at, raw_json
            ) VALUES(?,?,?,?,?,?,?,?,?,?)
            """,
            (
                self.org_id,
                version.source_key,
                version.version_id,
                self.client_id,
                now,
                json.dumps({"keys": affected_record_keys}, ensure_ascii=False, sort_keys=True),
                f"local:{version.version_id}",
                now,
                now,
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
            ),
        )

    def _conflict_prompts(
        self,
        diff: RowDiff,
        old: Mapping[str, Any],
        incoming: Mapping[str, Any],
        version_id: str,
    ) -> list[OverwritePrompt]:
        prompts = []
        record_id = _record_id(old or incoming)
        if record_id <= 0:
            return prompts
        for field_key, (previous, new_value) in diff.changed_fields.items():
            if not _is_user_modified(self.db, record_id, field_key):
                continue
            local = self.db.fetchone(
                "SELECT value, updated_at FROM cell_state WHERE record_id=? AND column=?",
                (record_id, field_key),
            )
            prompts.append(
                OverwritePrompt(
                    record_key=diff.record_key,
                    field_key=field_key,
                    previous_source_value=previous,
                    incoming_source_value=new_value,
                    local_edited_value=local["value"] if local else old.get(field_key),
                    source_version_id=version_id,
                    editor="local",
                    edit_timestamp=float(local["updated_at"]) if local else None,
                )
            )
        return prompts

    def _upsert_flow_row(self, row: Mapping[str, Any]) -> None:
        columns = [name for name in FlowTransactionDAO.COLUMNS if name in row]
        if "record_key" not in columns:
            raise ValueError("record_key is required for source import")
        if "source_key" not in columns:
            columns.append("source_key")
        assignments = ", ".join(f"{name}=excluded.{name}" for name in columns if name != "record_key")
        placeholders = ", ".join("?" for _ in columns)
        sql = (
            f"INSERT INTO flow_transactions({', '.join(columns)}) VALUES({placeholders}) "
            f"ON CONFLICT(record_key) DO UPDATE SET {assignments}"
        )
        values = [_coerce_flow_value(name, row.get(name)) for name in columns]
        self.db.execute(sql, values)


class BackgroundRefreshService:
    """Browser-refresh orchestration around a mockable adapter."""

    def __init__(self, adapter: BrowserDownloadAdapter):
        self.adapter = adapter

    def refresh(self, source_key: str) -> BrowserRefreshResult:
        if not self.adapter.validate_session(source_key):
            return BrowserRefreshResult(BROWSER_LOGIN_REQUIRED, source_key, message="login required")
        result = self.adapter.download(source_key, headless=True)
        if result.status == BROWSER_HEADLESS_BLOCKED_FALLBACK:
            result = self.adapter.download(source_key, headless=False)
        return BrowserRefreshResult(
            result.status,
            source_key,
            artifact_path=result.artifact_path,
            message=sanitize_log_message(result.message),
        )


def compute_row_hash(row: Mapping[str, Any]) -> str:
    volatile_keys = {"imported_at", "updated_at", "source_artifact_path", "source_row", "raw_json"}
    normalized = {
        key: row.get(key)
        for key in sorted(row)
        if key not in volatile_keys
    }
    return sha256_bytes(json.dumps(normalized, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def collection_hash(fingerprints: Mapping[str, str]) -> str:
    return sha256_bytes(
        json.dumps(fingerprints, ensure_ascii=False, sort_keys=True).encode("utf-8")
    )


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sanitize_log_message(message: str) -> str:
    return SENSITIVE_PATTERN.sub(lambda match: f"{match.group(1)}=<redacted>", message)


def _diff_rows(
    rows: list[Mapping[str, Any]],
    fingerprints: Mapping[str, str],
    previous: Mapping[str, str],
) -> list[RowDiff]:
    rows_by_key = {str(row.get("record_key") or ""): row for row in rows}
    diffs: list[RowDiff] = []
    for record_key, row_hash in sorted(fingerprints.items()):
        old_hash = previous.get(record_key)
        if not old_hash:
            diffs.append(RowDiff(record_key, ROW_NEW))
        elif old_hash != row_hash:
            diffs.append(RowDiff(record_key, ROW_UPDATED, _changed_fields(record_key, rows_by_key)))
        else:
            diffs.append(RowDiff(record_key, ROW_UNCHANGED))
    for record_key in sorted(set(previous) - set(fingerprints)):
        diffs.append(RowDiff(record_key, ROW_MISSING))
    return diffs


def _changed_fields(
    record_key: str, rows_by_key: Mapping[str, Mapping[str, Any]]
) -> Mapping[str, tuple[Any, Any]]:
    incoming = rows_by_key.get(record_key, {})
    raw_previous = _loads(incoming.get("_previous"))
    if raw_previous:
        return {
            key: (raw_previous.get(key), incoming.get(key))
            for key in incoming
            if key in FlowTransactionDAO.COLUMNS and raw_previous.get(key) != incoming.get(key)
        }
    return {
        key: (None, incoming.get(key))
        for key in incoming
        if key in FlowTransactionDAO.COLUMNS and key not in {"record_key", "source_key"}
    }


def _is_user_modified(db: Database, record_id: int, field_key: str) -> bool:
    row = db.fetchone(
        "SELECT is_user_modified FROM cell_state WHERE record_id=? AND column=?",
        (record_id, field_key),
    )
    return bool(row and row["is_user_modified"])


def _record_id(row: Mapping[str, Any]) -> int:
    """Stable in-memory record_id for cell_state lookups — hash of record_key,
    matching ``loader.stable_record_id_from_flow_row``."""
    return record_id_for_key(str(row.get("record_key") or ""))


def _rows_payload(rows: list[Mapping[str, Any]]) -> bytes:
    return json.dumps(rows, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _loads(payload: Any) -> dict[str, Any]:
    if isinstance(payload, Mapping):
        return dict(payload)
    try:
        return json.loads(payload or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}


def _coerce_flow_value(name: str, value: Any) -> Any:
    if name in {"source_row"} and value not in (None, ""):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    if name in {"imported_at", "updated_at"}:
        try:
            return float(value)
        except (TypeError, ValueError):
            return time.time()
    if name == "raw_json" and isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return value
