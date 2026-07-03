"""Explicit conflict resolution actions for cloud-authoritative sync."""

from __future__ import annotations

import time
from typing import Dict

from ..db import ConflictLogDAO, SyncQueueDAO
from ..master_data_sync import LOCAL_ORG_ID


def _payload(conflict: Dict[str, object]) -> Dict[str, object]:
    obj = conflict.get("payload") or {}
    return obj if isinstance(obj, dict) else {}


def adopt_cloud(db, conflict: Dict[str, object], *, resolved_by: str) -> None:
    """Confirm the cloud-displayed value and close the conflict."""
    ConflictLogDAO(db).resolve(
        int(conflict["id"]),
        resolution="adopt_cloud",
        resolved_by=resolved_by or "local",
    )


def force_local_over_cloud(db, conflict: Dict[str, object], *, resolved_by: str) -> bool:
    """Queue the saved local draft as an explicit overwrite of the current cloud row."""
    payload = _payload(conflict)
    etype = str(payload.get("entity_type") or conflict.get("entity_type") or "")
    if etype == "cell_state" or payload.get("table") == "cell_state":
        ok = _force_cell_state(db, conflict, payload)
    else:
        ok = _force_mirror_row(db, etype, payload)
    if ok:
        ConflictLogDAO(db).resolve(
            int(conflict["id"]),
            resolution="force_local",
            resolved_by=resolved_by or "local",
        )
    return ok


def _force_cell_state(db, conflict: Dict[str, object], payload: Dict[str, object]) -> bool:
    local_row = payload.get("local_row") if isinstance(payload.get("local_row"), dict) else None
    record_id = (local_row.get("record_id") if local_row else payload.get("record_id")) or str(
        conflict.get("entity_key") or ""
    ).split(":", 1)[0]
    column = (local_row.get("column") if local_row else payload.get("column")) or conflict.get(
        "field_key"
    )
    if record_id in (None, "") or column in (None, ""):
        return False
    value = (local_row or {}).get("value")
    if value is None:
        value = conflict.get("local_value") or ""
    now = time.time()
    db.execute(
        """
        INSERT INTO cell_state(
            record_id, column, value, source, updated_at, is_user_modified,
            sync_dirty, server_updated_at
        )
        VALUES(?,?,?,?,?,1,1,?)
        ON CONFLICT(record_id, column) DO UPDATE SET
            value=excluded.value,
            source='user',
            updated_at=excluded.updated_at,
            is_user_modified=1,
            sync_dirty=1,
            server_updated_at=excluded.server_updated_at
        """,
        (
            int(record_id),
            str(column),
            str(value or ""),
            "user",
            now,
            float(payload.get("remote_ts") or payload.get("server_updated_at") or 0.0),
        ),
    )
    return True


def _force_mirror_row(db, etype: str, payload: Dict[str, object]) -> bool:
    from .sync_engine import MIRROR_ENTITIES, SyncEngine

    mirror = MIRROR_ENTITIES.get(etype)
    local_row = payload.get("local_row")
    if mirror is None or not isinstance(local_row, dict):
        return False
    org_id = str(local_row.get("org_id") or LOCAL_ORG_ID)
    keyvals = [local_row.get(c) for c in mirror.key_cols]
    if any(v is None for v in keyvals):
        return False
    cols = {r["name"] for r in db.fetchall(f"PRAGMA table_info({mirror.table})")}
    data: Dict[str, object] = {k: v for k, v in local_row.items() if k in cols}
    if "org_id" in cols:
        data["org_id"] = org_id
    if "updated_at" in cols:
        data["updated_at"] = str(time.time())
    if "revision" in cols and mirror.table not in SyncEngine._WALL_CLOCK_ONLY_TABLES:
        server_row = (
            payload.get("server_row") if isinstance(payload.get("server_row"), dict) else {}
        )
        data["revision"] = (
            int(payload.get("server_revision") or server_row.get("revision") or 0) + 1
        )
    if mirror.table == "cloud_source_rows" and "base_row_hash" in cols:
        server_row = (
            payload.get("server_row") if isinstance(payload.get("server_row"), dict) else {}
        )
        data["base_row_hash"] = str(server_row.get("row_hash") or "")
    if not data:
        return False
    names = list(data)
    where = "org_id=? AND " + " AND ".join(f"{c}=?" for c in mirror.key_cols)
    with db.transaction() as conn:
        conn.execute(
            f"DELETE FROM {mirror.table} WHERE {where}",  # noqa: S608
            (org_id, *keyvals),
        )
        conn.execute(
            f"INSERT INTO {mirror.table}({', '.join(names)}) "  # noqa: S608
            f"VALUES({', '.join('?' for _ in names)})",
            tuple(data[c] for c in names),
        )
    SyncQueueDAO(db).enqueue(
        entity_type=etype,
        entity_key=":".join(str(v) for v in keyvals),
        action="delete" if int(data.get("is_deleted") or 0) else "upsert",
        payload={"org_id": org_id, **{c: local_row.get(c) for c in mirror.key_cols}},
    )
    return True


__all__ = ["adopt_cloud", "force_local_over_cloud"]
