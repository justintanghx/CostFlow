"""Validate the current parent and retain source inputs before adding a split."""

from .flow_history_identity import source_relations
from .repository import MutationRejected
from .split_structure import MAX_SPLIT_SUBTREE_ROWS, retain_split_source_identity


async def prepare_split_creation(cur, body, user):
    from .postgres_mutations import (
        _materialize_automatic_projection_tree,
        _require_project,
        _required_int,
    )

    record_id = _required_int(body.payload.get("record_id"), field="record_id")
    parent_id = str(body.payload.get("parent_row_id") or "")
    await cur.execute("""select row_id from split_rows where org_id=%s and row_id=%s
        union all select row_id from business_flow_projection_leaf_rows where org_id=%s and row_id=%s limit 1""",
        (user.org_id, body.entity_id, user.org_id, body.entity_id))
    if await cur.fetchone() is not None:
        raise MutationRejected(409, "entity_exists", "split identity already exists; use restore for a deleted row")
    await cur.execute("""select row_id,record_id,record_key,parent_row_id,level,revision,is_deleted,recognized_project_id
        from split_rows where org_id=%s and record_id=%s limit %s""", (user.org_id, record_id, MAX_SPLIT_SUBTREE_ROWS + 1))
    retained = {row["row_id"]: dict(row) for row in await cur.fetchall()}
    await cur.execute("""select row_id,record_id,record_key,parent_row_id,level,output_revision,recognized_project_id
        from business_flow_projection_leaf_rows where org_id=%s and record_id=%s limit %s""",
        (user.org_id, record_id, MAX_SPLIT_SUBTREE_ROWS + 1))
    published = {row["row_id"]: dict(row) for row in await cur.fetchall()}
    if len(set(retained) | set(published)) >= MAX_SPLIT_SUBTREE_ROWS:
        raise MutationRejected(409, "split_structure_capacity", "split record has reached the 1000-row editing limit")
    sources = await source_relations(cur, record_id, org_id=user.org_id)
    if len(sources) != 1 or sources[0]["is_deleted"]:
        raise MutationRejected(409, "split_source_identity_unavailable", "split source identity is missing or ambiguous")
    if parent_id:
        parent = retained.get(parent_id) or published.get(parent_id)
        if not parent or parent.get("is_deleted"):
            raise MutationRejected(409, "split_parent_changed", "the selected parent is no longer active in this flow")
        topology = {**published, **retained}
        ancestor, seen = parent, set()
        while ancestor:
            if ancestor["row_id"] in seen or ancestor.get("is_deleted"):
                raise MutationRejected(409, "split_parent_changed", "the selected parent is hidden or has inconsistent ancestry")
            seen.add(ancestor["row_id"])
            ancestor_id = ancestor["parent_row_id"]
            ancestor = topology.get(ancestor_id) if ancestor_id else None
            if ancestor_id and ancestor is None:
                raise MutationRejected(409, "split_parent_changed", "the selected parent has a missing ancestor")
        await cur.execute("select revision from business_revisions where entity_key=%s", (f"split_row:{parent_id}",))
        token = await cur.fetchone()
        revision = token["revision"] if token else parent.get("revision", parent.get("output_revision"))
        expected = body.payload.get("parent_expected_revision")
        if expected is None or _required_int(expected, field="parent_expected_revision") != revision:
            raise MutationRejected(409, "split_parent_changed", "the selected parent changed; refresh before adding a split")
        level = _required_int(body.payload.get("level"), field="level")
        if int(parent["level"]) >= 3 or level != int(parent["level"]) + 1:
            raise MutationRejected(400, "split_level_invalid", "the new split level does not match its parent")
        from .split_structure import split_subtree, split_subtree_projects

        parent_rows = await split_subtree(cur, parent_id, org_id=user.org_id)
        for project_id in sorted(await split_subtree_projects(cur, parent_rows, org_id=user.org_id)):
            await _require_project(cur, project_id, user)
    else:
        if _required_int(body.payload.get("level"), field="level") not in range(4):
            raise MutationRejected(400, "split_level_invalid", "split level is outside the supported range")
        for project_id in sorted({str(row["recognized_project_id"]) for row in (*retained.values(), *published.values())
                                  if row.get("recognized_project_id")}):
            await _require_project(cur, project_id, user)
    if retained:
        await retain_split_source_identity(cur, list(retained.values()), org_id=user.org_id)
    missing = sorted(set(published) - set(retained))
    if missing:
        target_id = parent_id if parent_id in missing else missing[0]
        target = published[target_id]
        materialize = body.model_copy(update={"entity_id": target_id, "expected_revision": target["output_revision"]})
        await _materialize_automatic_projection_tree(cur, materialize, row_id=target_id, allow_parent=True)
    return {"record_key": sources[0]["record_key"], "materialized_ids": missing}
