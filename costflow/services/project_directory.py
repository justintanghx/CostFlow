"""The verified Project Info directory supplies identities and display labels."""

from __future__ import annotations


def current_project_directory(owner):
    """Return this session's complete directory, including verified emptiness."""
    state = owner.__dict__
    if state.get("_v2_cloud_session_loss_applied"):
        return None
    context = (state.get("_v2_cloud_account_id"), state.get("_v2_cloud_org_id"),
               state.get("_v2_cloud_transport_epoch"))
    if (not state.get("_nav_cloud_project_catalog_revision")
            or state.get("_v2_cloud_project_owner_context") != context):
        return None
    return {str(pid): dict(row) for pid, row in (state.get("_nav_cloud_project_catalog") or {}).items()}


def budget_directory_rows(payload, project_directory=None):
    """Join version facts to directory identities without changing either input.

    A project absent from a budget snapshot remains searchable. Historical
    version identities outside the active directory stay accessible separately.
    Missing version facts are never converted into a zero budget.
    """
    current = [dict(row) for row in payload.get("current_versions") or ()]
    if not current and isinstance(payload.get("current_version"), dict):
        current = [dict(payload["current_version"])]
    current_by_project = {str(row.get("project_id") or ""): row for row in current
                          if row.get("project_id") and row.get("project_id") != "__org__"}
    aliases = {str(row.get("project_id") or ""): str(row.get("tab_alias") or "").strip()
               for row in payload.get("tabs") or () if isinstance(row, dict)}
    history = {str(row.get("project_id") or payload.get("project_id") or "")
               for row in payload.get("versions") or () if isinstance(row, dict)}
    if project_directory is None:
        ids = list(current_by_project)
    else:
        ids = list(project_directory)
        ids.extend(pid for pid in current_by_project if pid not in project_directory)
        ids.extend(pid for pid in sorted(history) if pid and pid != "__org__" and pid not in ids)
    rows = []
    for pid in ids:
        entry = dict((project_directory or {}).get(pid) or {})
        authoritative_identity = project_directory is not None and pid in project_directory
        version = current_by_project.get(pid)
        rows.append({
            "project_id": pid,
            "project_number": str(entry.get("project_number") or "") if authoritative_identity else pid,
            "project_name": (str(entry.get("project_name") or "") if authoritative_identity
                             else str(aliases.get(pid) or pid)),
            "project_type": str(entry.get("project_type") or ""),
            "cost_owner": str(entry.get("cost_owner") or ""),
            "house_type": str(entry.get("house_type") or ""),
            "floor_count": entry.get("floor_count"),
            "building_area": entry.get("building_area"),
            "current_version": dict(version) if version is not None else None,
            "has_history": pid in history or version is not None,
            "outside_directory": project_directory is not None and pid not in project_directory,
        })
    return rows
