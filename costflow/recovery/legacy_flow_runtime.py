"""Legacy local flow helpers for explicitly disabled Business API sessions."""

from __future__ import annotations


def flow_rows_for_disabled_business_api(db) -> tuple[dict, ...]:
    """Read local flow rows only for an explicitly disabled Business API session."""
    from costflow.db import FlowTransactionDAO

    return tuple(dict(row) for row in FlowTransactionDAO(db).all_rows())


def affected_flow_rows(window, token: str) -> list[dict]:
    """Return legacy local flow rows affected by one mapping token."""
    rows = [
        row
        for row in window._costflow_db.fetchall("SELECT * FROM flow_transactions")
        if token
        and token
        in " ".join(
            str(row[key] or "").casefold()
            for key in ("sw_project_addr", "desc_project_addr", "desc_project")
            if key in row.keys()
        )
    ]
    return [dict(row) for row in rows]


def record_ids_matching_scope(window, scope) -> set[int]:
    """Return legacy local record ids recognized into one scope."""
    from costflow.schema import record_id_for_key
    from costflow.services.scoped_views import ScopedViewService

    project_ids = ScopedViewService(window._costflow_db).project_ids_for_scope(scope)
    if not project_ids:
        return set()
    placeholders = ",".join("?" for _ in project_ids)
    rows = window._costflow_db.fetchall(
        f"""
        SELECT DISTINCT record_key FROM flow_transactions
        WHERE recognized_project_id IN ({placeholders})
        """,
        list(sorted(project_ids)),
    )
    out: set[int] = set()
    for row in rows:
        record_id = record_id_for_key(str(row["record_key"] or ""))
        if record_id > 0:
            out.add(record_id)
    return out


def sync_flow_recognition_for_scope(
    window,
    scope,
    record_ids: set[int],
    project_id_by_record: dict[int, str] | None = None,
) -> None:
    """Persist legacy local recognition for an explicitly recovered scope."""
    from costflow.db import FlowTransactionDAO
    from costflow.services.project_views import _flow_rows_by_record_id
    from costflow.services.scoped_views import ScopedViewService

    project_ids = ScopedViewService(window._costflow_db).project_ids_for_scope(scope)
    project_id_by_record = dict(project_id_by_record or {})
    flow_by_record = _flow_rows_by_record_id(window._costflow_db)
    index = getattr(window, "_costflow_projects", None)
    dao = FlowTransactionDAO(window._costflow_db)
    for record_id in sorted(record_ids):
        flow = flow_by_record.get(int(record_id), {})
        project_id = str(project_id_by_record.get(int(record_id)) or "").strip()
        if not project_id:
            project_id = str(flow.get("recognized_project_id") or "").strip()
        if not project_id or project_id not in project_ids:
            continue
        record_key = str(flow.get("record_key") or record_id)
        project_name = project_id
        if index is not None:
            project = index.by_id.get(project_id.upper()) or index.by_id.get(project_id)
            if project is not None:
                project_name = project.name
        dao.update_project_recognition(
            record_key,
            project_id=project_id,
            project_name=project_name,
            state="confirmed",
            method="scoped_open",
            score=1.0,
        )


def all_flow_keys(window) -> set[str]:
    """Return every legacy local flow record key."""
    return {
        str(row["record_key"])
        for row in window._costflow_db.fetchall("SELECT record_key FROM flow_transactions")
    }


def projects_for_keys(window, keys) -> list[str]:
    """Return legacy local project-address labels for selected flow keys."""
    keys = list(keys or [])[:800]
    if not keys:
        return []
    placeholders = ",".join("?" for _ in keys)
    rows = window._costflow_db.fetchall(
        "SELECT DISTINCT desc_project_addr FROM flow_transactions "
        f"WHERE record_key IN ({placeholders})",
        tuple(keys),
    )
    out: list[str] = []
    for row in rows:
        project = str(row["desc_project_addr"] or "").strip()
        if project and project not in out:
            out.append(project)
    return out
