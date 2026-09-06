"""Durable source and active split identity for guarded personal restoration."""

from .repository import MutationRejected
from .split_structure import MAX_SPLIT_SUBTREE_ROWS


async def source_relations(cur, record_id, *, org_id, lock=False):
    await cur.execute("""select source.source_key,source.record_key,source.revision,source.is_deleted,source.payee
        from source_transactions source where source.org_id=%s and source.record_key in (
          select record_key from split_rows where org_id=%s and record_id=%s and record_key<>''
          union select record_key from business_flow_projection_leaf_rows where org_id=%s and record_id=%s)
        order by source.source_key,source.record_key""" + (" for share" if lock else ""),
        (org_id, org_id, record_id, org_id, record_id))
    return [dict(row) for row in await cur.fetchall()]


async def assignment_relations(cur, row_id, *, org_id):
    # Retained inputs outlive rebuilding a deleted flow's display projection.
    # Before first materialization, the published row supplies that identity.
    await cur.execute("""select source.source_key,source.record_key,manual.record_id,
        manual.recognized_project_id,source.revision as source_revision,source.is_deleted as source_deleted,
        manual.revision as split_revision,manual.is_deleted as split_deleted
        from split_rows manual join source_transactions source on source.org_id=manual.org_id
          and (source.record_key=manual.record_key or (manual.record_key='' and exists(
            select 1 from business_flow_projection_leaf_rows leaf where leaf.org_id=manual.org_id
              and leaf.row_id=manual.row_id and leaf.source_key=source.source_key and leaf.record_key=source.record_key)))
        where manual.org_id=%s and manual.row_id=%s
        union all select leaf.source_key,leaf.record_key,leaf.record_id,leaf.recognized_project_id,
          source.revision,source.is_deleted,0,0
        from business_flow_projection_leaf_rows leaf join source_transactions source
          on source.org_id=leaf.org_id and source.source_key=leaf.source_key and source.record_key=leaf.record_key
        where leaf.org_id=%s and leaf.row_id=%s and leaf.is_leaf
          and not exists(select 1 from split_rows manual where manual.org_id=leaf.org_id and manual.row_id=leaf.row_id)
        order by source_key,record_key""", (org_id, row_id, org_id, row_id))
    return [dict(row) for row in await cur.fetchall()]


async def retained_flow_identities(cur, record_id, *, org_id):
    """Accept only live leaves connected to a live root and one live source.

    Called only by the internal, already-guarded history inverse. A client
    payload cannot opt into editing unpublished retained inputs.
    """
    await cur.execute("""select row_id,parent_row_id,recognized_project_id,is_deleted from split_rows
        where org_id=%s and record_id=%s limit %s""", (org_id, record_id, MAX_SPLIT_SUBTREE_ROWS + 1))
    rows = [dict(row) for row in await cur.fetchall()]
    if len(rows) > MAX_SPLIT_SUBTREE_ROWS:
        raise MutationRejected(409, "split_structure_capacity", "split record exceeds the 1000-row editing limit")
    active = {row["row_id"]: row for row in rows if not row["is_deleted"]}
    children = {}
    for row in active.values():
        children.setdefault(row["parent_row_id"] or "", []).append(row["row_id"])
    pending = list(children.get("", ()))
    seen, leaves = set(), []
    while pending:
        row_id = pending.pop()
        if row_id in seen:
            raise MutationRejected(409, "split_structure_conflict", "retained split parentage is inconsistent")
        seen.add(row_id)
        nested = children.get(row_id, ())
        if nested:
            pending.extend(nested)
        else:
            leaves.append(active[row_id])
    sources = await source_relations(cur, record_id, org_id=org_id)
    if len(sources) != 1 or sources[0]["is_deleted"] or not leaves:
        raise MutationRejected(409, "flow_history_identity_changed", "the retained flow source or active leaves are unavailable")
    source = sources[0]
    return [{"source_key": source["source_key"], "record_key": source["record_key"], "record_id": record_id,
             "row_id": row["row_id"], "project_id": row["recognized_project_id"]} for row in leaves]
