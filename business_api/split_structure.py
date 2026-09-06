"""Bounded authoritative split subtrees for structural mutations."""

from .repository import MutationRejected

MAX_SPLIT_SUBTREE_ROWS = 1000


async def split_subtree(cur, row_id, *, org_id="local"):
    """Use persisted parentage, or the published tree before first editing."""
    await cur.execute("select row_id from split_rows where org_id=%s and row_id=%s", (org_id, row_id))
    persisted = await cur.fetchone() is not None
    table = "split_rows" if persisted else "business_flow_projection_leaf_rows"
    fields = "row_id,record_id,record_key,parent_row_id,level,recognized_project_id"
    columns = fields.split(",")
    selected = ",".join(f"child.{column}" for column in columns)
    await cur.execute(
        f"""with recursive affected as (
          select {fields} from {table} where org_id=%s and row_id=%s
          union
          select {selected} from {table} child join affected parent on child.parent_row_id=parent.row_id
          where child.org_id=%s
        ) select * from affected limit %s""",
        (org_id, row_id, org_id, MAX_SPLIT_SUBTREE_ROWS + 1),
    )
    rows = [dict(row) for row in await cur.fetchall()]
    if len(rows) > MAX_SPLIT_SUBTREE_ROWS:
        raise MutationRejected(409, "split_structure_capacity", "split subtree exceeds 1000 rows; select a smaller subtree")
    if len({row["record_id"] for row in rows}) > 1 or len({row["row_id"] for row in rows}) != len(rows):
        raise MutationRejected(409, "split_structure_conflict", "split subtree identity is inconsistent; refresh before editing")
    # Sorting in the outer SQL query would consume the entire recursive CTE
    # before LIMIT. Keep the bounded result deterministic only after fetching.
    return sorted(rows, key=lambda row: row["row_id"])


async def split_subtree_projects(cur, rows, *, org_id):
    """Protect current recognition as well as retained manual project inputs."""
    projects = {row["recognized_project_id"] for row in rows if row["recognized_project_id"]}
    if rows:
        await cur.execute("""select distinct recognized_project_id from business_flow_projection_leaf_rows
            where org_id=%s and row_id=any(%s::text[]) and recognized_project_id<>''""",
            (org_id, [row["row_id"] for row in rows]))
        projects.update(row["recognized_project_id"] for row in await cur.fetchall())
    return projects


async def publish_split_child_revisions(cur, rows, *, root_id):
    """Invalidate an open child editor when its ancestor is deleted."""
    changed = sorted((row for row in rows if row["row_id"] != root_id), key=lambda row: row["row_id"])
    if changed:
        await cur.execute("""insert into business_revisions(entity_key,revision)
            select entity_key,revision from unnest(%s::text[],%s::bigint[]) as changes(entity_key,revision) order by entity_key
            on conflict(entity_key) do update set revision=greatest(business_revisions.revision+1,excluded.revision),updated_at=now()""",
            ([f"split_row:{row['row_id']}" for row in changed], [row["revision"] for row in changed]))


async def retain_split_source_identity(cur, rows, *, org_id):
    """Keep the source key when a legacy tree outlives its published rows."""
    missing = [row["row_id"] for row in rows if not row["record_key"]]
    if not missing:
        return
    record_id = rows[0]["record_id"]
    await cur.execute("""select record_key from split_rows where org_id=%s and record_id=%s and record_key<>''
        union select record_key from business_flow_projection_leaf_rows where org_id=%s and record_id=%s""",
        (org_id, record_id, org_id, record_id))
    keys = {row["record_key"] for row in await cur.fetchall() if row["record_key"]}
    if len(keys) != 1:
        raise MutationRejected(409, "split_source_identity_unavailable", "split source identity is missing or ambiguous; refresh before editing")
    await cur.execute("update split_rows set record_key=%s where org_id=%s and row_id=any(%s::text[]) and record_key=''",
                      (next(iter(keys)), org_id, missing))


async def advance_split_structure(cur, record_id, *, org_id):
    """Record-local ABA token; only successful structural writes advance it."""
    await cur.execute("""insert into business_revisions(entity_key,revision) values(%s,1)
        on conflict(entity_key) do update set revision=business_revisions.revision+1,updated_at=now()""",
        (f"split_structure:{org_id}:{record_id}",))


async def split_history_relations(cur, row_id, *, org_id, lock=False):
    """Guard active topology and durable sources without reading audit history."""
    await cur.execute("select record_id from split_rows where org_id=%s and row_id=%s", (org_id, row_id))
    root = await cur.fetchone()
    persisted = root is not None
    if not persisted:
        await cur.execute("select distinct record_id from business_flow_projection_leaf_rows where org_id=%s and row_id=%s",
                          (org_id, row_id))
        roots = await cur.fetchall()
        if len(roots) != 1:
            raise MutationRejected(409, "split_structure_conflict", "split record identity is missing or ambiguous")
        root = roots[0]
    record_id = root["record_id"]
    table = "split_rows" if persisted else "business_flow_projection_leaf_rows"
    active = "and coalesce(is_deleted,0)=0" if persisted else ""
    await cur.execute(f"""select row_id,parent_row_id,level,sort_order from {table}
        where org_id=%s and record_id=%s {active} limit %s""", (org_id, record_id, MAX_SPLIT_SUBTREE_ROWS + 1))
    topology = [dict(row) for row in await cur.fetchall()]
    if len(topology) > MAX_SPLIT_SUBTREE_ROWS:
        raise MutationRejected(409, "split_structure_capacity", "split record exceeds the 1000-row editing limit")
    await cur.execute("select revision from business_revisions where entity_key=%s", (f"split_structure:{org_id}:{record_id}",))
    token = await cur.fetchone()
    result = [{"split_structure": {"record_id": record_id, "revision": token["revision"] if token else 0,
                                   "topology": sorted(topology, key=lambda row: row["row_id"])}}]
    await cur.execute("""select source.source_key,source.record_key,source.revision,source.is_deleted,source.payee
        from source_transactions source where source.org_id=%s and source.record_key in (
          select record_key from split_rows where org_id=%s and record_id=%s and record_key<>''
          union select record_key from business_flow_projection_leaf_rows where org_id=%s and record_id=%s)
        order by source.source_key,source.record_key""" + (" for share" if lock else ""),
        (org_id, org_id, record_id, org_id, record_id))
    result.extend(dict(row) for row in await cur.fetchall())
    return result
