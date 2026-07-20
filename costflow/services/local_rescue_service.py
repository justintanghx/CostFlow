"""Retired local unsynced-data rescue workflow.

This module remains for migration, rollback, and historical tests only.  It is
not reachable from the CostFlow 2.2.2 shipping cloud runtime, where PostgreSQL
is the sole shared-business authority and no local rescue request may re-enqueue
business state through ``sync_queue``.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from ..db import AuditLogDAO, Database, SyncQueueDAO
from ..master_data_sync import LOCAL_ORG_ID

RESCUE_ENTITY = "rescue_request"
RESCUE_TABLE = "cloud_rescue_requests"
STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"


_ENTITY_TABLES: dict[str, tuple[str, tuple[str, ...], str]] = {
    "project_master": ("cloud_project_master", ("org_id", "project_id"), "project_id"),
    "project_profile": ("cloud_project_profile", ("org_id", "project_id"), "project_id"),
    "split_row": ("split_rows", ("row_id",), "recognized_project_id"),
    "cost_code_override": (
        "cloud_cost_code_overrides",
        ("org_id", "project_id", "cost_code", "field_key"),
        "project_id",
    ),
    "project_cost_override": (
        "cloud_project_cost_overrides",
        ("org_id", "project_id", "field_key"),
        "project_id",
    ),
}


class LocalRescueService:
    """Build and approve project-scoped rescue requests."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id
        self.queue = SyncQueueDAO(db)
        self.audit = AuditLogDAO(db)

    def scan_projects(self) -> list[dict[str, Any]]:
        """Return projects with local state worth reviewing for rescue."""

        projects: dict[str, dict[str, Any]] = {}

        def ensure(pid: str, name: str = "") -> dict[str, Any]:
            item = projects.setdefault(
                pid,
                {
                    "project_id": pid,
                    "project_name": name,
                    "profile_rows": 0,
                    "split_rows": 0,
                    "user_split_rows": 0,
                    "override_rows": 0,
                    "dead_queue_rows": 0,
                    "last_local_update": 0.0,
                },
            )
            if name and not item.get("project_name"):
                item["project_name"] = name
            return item

        for row in self.db.fetchall(
            """
            SELECT m.project_id, m.project_name, p.updated_at, p.revision
            FROM cloud_project_profile p
            LEFT JOIN cloud_project_master m
              ON m.org_id=p.org_id AND m.project_id=p.project_id
            WHERE p.org_id=? AND COALESCE(p.is_deleted,0)=0
              AND COALESCE(p.revision,1) > 1
            """,
            (self.org_id,),
        ):
            pid = str(row["project_id"] or "")
            if not pid:
                continue
            item = ensure(pid, str(row["project_name"] or ""))
            item["profile_rows"] = int(item["profile_rows"]) + 1
            item["last_local_update"] = max(
                float(item["last_local_update"]), _as_float(row["updated_at"])
            )

        for row in self.db.fetchall(
            """
            SELECT recognized_project_id AS project_id,
                   COUNT(*) AS split_rows,
                   SUM(CASE WHEN COALESCE(is_user_modified,0)=1 THEN 1 ELSE 0 END) AS user_split_rows,
                   MAX(updated_at) AS updated_at
            FROM split_rows
            WHERE org_id=? AND COALESCE(recognized_project_id,'')<>''
            GROUP BY recognized_project_id
            HAVING split_rows > 0
            """,
            (self.org_id,),
        ):
            pid = str(row["project_id"] or "")
            item = ensure(pid, self._project_name(pid))
            item["split_rows"] = int(row["split_rows"] or 0)
            item["user_split_rows"] = int(row["user_split_rows"] or 0)
            item["last_local_update"] = max(
                float(item["last_local_update"]), _as_float(row["updated_at"])
            )

        for table in ("cloud_cost_code_overrides", "cloud_project_cost_overrides"):
            for row in self.db.fetchall(
                f"""
                SELECT project_id, COUNT(*) AS n, MAX(updated_at) AS updated_at
                FROM {table}
                WHERE org_id=? AND COALESCE(project_id,'')<>''
                GROUP BY project_id
                """,
                (self.org_id,),
            ):
                pid = str(row["project_id"] or "")
                item = ensure(pid, self._project_name(pid))
                item["override_rows"] = int(item["override_rows"]) + int(row["n"] or 0)
                item["last_local_update"] = max(
                    float(item["last_local_update"]), _as_float(row["updated_at"])
                )

        for row in self.db.fetchall(
            """
            SELECT entity_key, payload_json, COUNT(*) AS n, MAX(updated_at) AS updated_at
            FROM sync_queue
            WHERE status='dead'
            GROUP BY entity_key, payload_json
            """
        ):
            pid = _infer_project_id(row["entity_key"], row["payload_json"])
            if not pid:
                continue
            item = ensure(pid, self._project_name(pid))
            item["dead_queue_rows"] = int(item["dead_queue_rows"]) + int(row["n"] or 0)
            item["last_local_update"] = max(
                float(item["last_local_update"]), _as_float(row["updated_at"])
            )

        return sorted(
            projects.values(),
            key=lambda r: (float(r.get("last_local_update") or 0), str(r.get("project_id") or "")),
            reverse=True,
        )

    def create_project_request(
        self,
        project_id: str,
        *,
        requester_user_id: str,
        requester_label: str = "",
    ) -> str:
        """Create a pending rescue request for one local project."""

        project_id = str(project_id or "").strip()
        if not project_id:
            raise ValueError("project_id is required")
        request_id = uuid.uuid4().hex
        project_name = self._project_name(project_id)
        package = self._build_project_package(project_id)
        summary = _summarize_package(package)
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO cloud_rescue_requests(
                    org_id, id, requester_user_id, requester_label,
                    project_id, project_name, status, summary_json, payload_json,
                    requested_at, created_at, updated_at, raw_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    self.org_id,
                    request_id,
                    requester_user_id,
                    requester_label,
                    project_id,
                    project_name,
                    STATUS_PENDING,
                    json.dumps(summary, ensure_ascii=False, sort_keys=True),
                    json.dumps(package, ensure_ascii=False, sort_keys=True),
                    now,
                    now,
                    now,
                    json.dumps({"version": 1}, ensure_ascii=False, sort_keys=True),
                ),
            )
        self.queue.enqueue(
            entity_type=RESCUE_ENTITY,
            entity_key=request_id,
            action="upsert",
            payload={"org_id": self.org_id, "id": request_id, "project_id": project_id},
        )
        self.audit.append(
            entity_type=RESCUE_ENTITY,
            entity_key=request_id,
            action="submit",
            created_by=requester_user_id,
            payload={"project_id": project_id, "summary": summary},
        )
        return request_id

    def pending_requests(self) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT * FROM cloud_rescue_requests
            WHERE org_id=? AND status=? AND COALESCE(is_deleted,0)=0
            ORDER BY CAST(requested_at AS REAL) ASC, id ASC
            """,
            (self.org_id, STATUS_PENDING),
        )
        return [self._request_row(row) for row in rows]

    def approve_request(self, request_id: str, *, approved_by: str) -> dict[str, int]:
        """Apply a rescue package locally and enqueue accepted rows for upload."""

        request = self._load_request(request_id)
        if request["status"] != STATUS_PENDING:
            raise ValueError(f"rescue request is not pending: {request_id}")
        package = request["payload"]
        entities = package.get("entities") if isinstance(package, dict) else None
        if not isinstance(entities, dict):
            raise ValueError("rescue request payload is invalid")

        counts: dict[str, int] = {}
        now = str(time.time())
        project_id = str(request.get("project_id") or package.get("project_id") or "")
        with self.db.transaction(suppress_outbox=True) as conn:
            for entity_type, rows in entities.items():
                if entity_type not in _ENTITY_TABLES or not isinstance(rows, list):
                    continue
                table, pk_cols, project_col = _ENTITY_TABLES[entity_type]
                if entity_type in {
                    "split_row",
                    "cost_code_override",
                    "project_cost_override",
                }:
                    self._delete_project_rows(conn, table, project_col, project_id, rows, pk_cols)
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    self._upsert_row(conn, table, pk_cols, row)
                    counts[entity_type] = counts.get(entity_type, 0) + 1
            conn.execute(
                """
                UPDATE cloud_rescue_requests SET
                    status=?, reviewed_by=?, reviewed_at=?, updated_at=?, revision=revision+1
                WHERE org_id=? AND id=?
                """,
                (STATUS_APPROVED, approved_by, now, now, self.org_id, request_id),
            )

        for entity_type, rows in entities.items():
            if entity_type not in _ENTITY_TABLES or not isinstance(rows, list):
                continue
            _, pk_cols, _ = _ENTITY_TABLES[entity_type]
            for row in rows:
                if isinstance(row, dict):
                    self._enqueue_entity(entity_type, row, pk_cols)
        self.queue.enqueue(
            entity_type=RESCUE_ENTITY,
            entity_key=request_id,
            action="upsert",
            payload={"org_id": self.org_id, "id": request_id, "status": STATUS_APPROVED},
        )
        self.audit.append(
            entity_type=RESCUE_ENTITY,
            entity_key=request_id,
            action="approve",
            created_by=approved_by,
            payload={"project_id": project_id, "counts": counts},
        )
        return counts

    def reject_request(self, request_id: str, *, rejected_by: str, reason: str = "") -> None:
        now = str(time.time())
        self.db.execute(
            """
            UPDATE cloud_rescue_requests SET
                status=?, reviewed_by=?, reviewed_at=?, updated_at=?, revision=revision+1,
                raw_json=?
            WHERE org_id=? AND id=? AND status=?
            """,
            (
                STATUS_REJECTED,
                rejected_by,
                now,
                now,
                json.dumps({"reason": reason}, ensure_ascii=False, sort_keys=True),
                self.org_id,
                request_id,
                STATUS_PENDING,
            ),
        )
        self.queue.enqueue(
            entity_type=RESCUE_ENTITY,
            entity_key=request_id,
            action="upsert",
            payload={"org_id": self.org_id, "id": request_id, "status": STATUS_REJECTED},
        )

    def _build_project_package(self, project_id: str) -> dict[str, Any]:
        entities: dict[str, list[dict[str, Any]]] = {}
        for entity_type, (table, _pk_cols, project_col) in _ENTITY_TABLES.items():
            rows = self.db.fetchall(
                f"SELECT * FROM {table} WHERE org_id=? AND {project_col}=?",
                (self.org_id, project_id),
            )
            entities[entity_type] = [_row_dict(row) for row in rows]
        return {
            "version": 1,
            "project_id": project_id,
            "project_name": self._project_name(project_id),
            "created_at": time.time(),
            "entities": entities,
        }

    def _project_name(self, project_id: str) -> str:
        row = self.db.fetchone(
            """
            SELECT project_name FROM cloud_project_master
            WHERE org_id=? AND project_id=? AND COALESCE(is_deleted,0)=0
            """,
            (self.org_id, project_id),
        )
        return str(row["project_name"] or "") if row else ""

    def _load_request(self, request_id: str) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT * FROM cloud_rescue_requests WHERE org_id=? AND id=?",
            (self.org_id, request_id),
        )
        if not row:
            raise ValueError(f"unknown rescue request: {request_id}")
        return self._request_row(row)

    @staticmethod
    def _request_row(row) -> dict[str, Any]:
        out = _row_dict(row)
        out["summary"] = _loads(out.get("summary_json"))
        out["payload"] = _loads(out.get("payload_json"))
        return out

    def _delete_project_rows(
        self,
        conn,
        table: str,
        project_col: str,
        project_id: str,
        rows: Iterable[Mapping[str, Any]],
        pk_cols: tuple[str, ...],
    ) -> None:
        if not project_id:
            return
        keys = {
            tuple(str(row.get(col) or "") for col in pk_cols)
            for row in rows
            if isinstance(row, Mapping)
        }
        existing = conn.execute(
            f"SELECT {', '.join(pk_cols)} FROM {table} WHERE org_id=? AND {project_col}=?",
            (self.org_id, project_id),
        ).fetchall()
        for old in existing:
            key = tuple(str(old[col] or "") for col in pk_cols)
            if key not in keys:
                where = " AND ".join(f"{col}=?" for col in pk_cols)
                conn.execute(f"DELETE FROM {table} WHERE {where}", key)

    def _upsert_row(self, conn, table: str, pk_cols: tuple[str, ...], row: Mapping[str, Any]) -> None:
        cols = [c for c in self._table_columns(table) if c in row]
        if "org_id" in self._table_columns(table) and "org_id" not in cols:
            cols.insert(0, "org_id")
            row = {**row, "org_id": self.org_id}
        placeholders = ", ".join("?" for _ in cols)
        update_cols = [c for c in cols if c not in pk_cols]
        updates = ", ".join(f"{c}=excluded.{c}" for c in update_cols)
        sql = (
            f"INSERT INTO {table}({', '.join(cols)}) VALUES({placeholders}) "
            f"ON CONFLICT({', '.join(pk_cols)}) DO UPDATE SET {updates}"
        )
        conn.execute(sql, tuple(row.get(c) for c in cols))

    def _enqueue_entity(self, entity_type: str, row: Mapping[str, Any], pk_cols: tuple[str, ...]) -> None:
        key_cols = tuple(c for c in pk_cols if c != "org_id")
        entity_key = ":".join(str(row.get(c) or "") for c in key_cols)
        payload = {"org_id": self.org_id, **{c: row.get(c) for c in key_cols}}
        if "project_id" in row:
            payload["project_id"] = row.get("project_id")
        self.queue.enqueue(
            entity_type=entity_type,
            entity_key=entity_key,
            action="upsert",
            payload=payload,
        )

    def _table_columns(self, table: str) -> list[str]:
        return [str(row["name"]) for row in self.db.fetchall(f"PRAGMA table_info({table})")]


def _summarize_package(package: Mapping[str, Any]) -> dict[str, Any]:
    entities = package.get("entities")
    counts = {}
    if isinstance(entities, dict):
        counts = {key: len(value) for key, value in entities.items() if isinstance(value, list)}
    return {
        "project_id": package.get("project_id"),
        "project_name": package.get("project_name"),
        "counts": counts,
    }


def _infer_project_id(entity_key: Any, payload_json: Any) -> str:
    try:
        payload = json.loads(str(payload_json or "{}"))
    except json.JSONDecodeError:
        payload = {}
    if isinstance(payload, dict) and payload.get("project_id"):
        return str(payload["project_id"])
    key = str(entity_key or "")
    if ":" in key:
        head = key.split(":", 1)[0]
        if head:
            return head
    return key


def _loads(value: Any) -> dict[str, Any]:
    if not value:
        return {}
    try:
        obj = json.loads(str(value))
    except json.JSONDecodeError:
        return {}
    return obj if isinstance(obj, dict) else {}


def _row_dict(row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def _as_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


__all__ = [
    "LocalRescueService",
    "RESCUE_ENTITY",
    "RESCUE_TABLE",
    "STATUS_APPROVED",
    "STATUS_PENDING",
    "STATUS_REJECTED",
]
