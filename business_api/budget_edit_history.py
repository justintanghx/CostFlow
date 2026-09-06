"""Explicit budget-tab inverses, without retaining workbook snapshots."""

from .repository import MutationRejected


def budget_tab_target(body):
    from .postgres_mutations import _canonical_project_id

    if body.entity_type != "project_budget_version" or body.operation not in {"soft_delete", "restore"}:
        return None
    return {"table": "cloud_project_budget_tabs", "keys": {"project_id": _canonical_project_id(body)},
            "fields": ["tab_alias", "tab_order", "is_deleted"], "value_field": "tab_alias"}


async def budget_versions_guard(cur, target, user):
    # All budget writers hold the project lock before revisions/versions.
    # Only identities and revisions are retained, never workbook contents.
    await cur.execute("select version_id,revision,is_current,is_deleted from cloud_project_budget_versions "
                      "where org_id=%s and project_id=%s order by version_id limit 1001",
                      (user.org_id, target["keys"]["project_id"]))
    versions = [dict(row) for row in await cur.fetchall()]
    if len(versions) > 1000:
        raise MutationRejected(409, "edit_history_capacity", "this project exceeds the supported budget-version history count")
    return versions


def budget_tab_inverse(body, effects, *, side):
    if budget_tab_target(body) is None:
        return None
    desired = effects[0][side]
    operation = "soft_delete" if not desired or desired["is_deleted"] else "restore"
    return body.model_copy(update={"operation": operation})
