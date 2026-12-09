"""Select the payments and financial owners affected by an SFH upsert."""

from collections import defaultdict

from costflow.integrations.source_flow_evidence import source_supplier_name
from costflow.services.contract_source_allocation import source_supplier_name_key

from .project_grouping import project_group_sql


def contract_owners(head, packet):
    contract = packet.get("source_contract") or {}
    projects = set(contract.get("projects") or ())
    projects.update(line.get("project_id") for line in contract.get("details") or ())
    projects.add(head.get("project_id"))
    supplier = contract.get("supplier_key") or head.get("vendor_id") or ""
    name = (packet.get("display") or {}).get("vendor_name") or head.get("vendor_name")
    return {(p, supplier, source_supplier_name_key(name)) for p in projects if p}


async def incremental_contract_scope(cur, owners):
    from .dependency_scopes import _expand_scope
    from .flow_contract_scope import expand_payment_scope
    from .flow_leaf_projection import _source_rows
    from .leaf_cell_overrides import leaf_override_sql
    from .source_import_changes import incoming_project_candidates

    projects = set()
    vendors = defaultdict(set)
    names = defaultdict(set)
    source_only_names = defaultdict(set)
    for entries in owners.values():
        for project, vendor, name in entries:
            projects.add(project)
            if vendor:
                vendors[project].add(vendor)
            if name:
                names[project].add(name)
                if not vendor:
                    source_only_names[project].add(name)

    def matches(project, vendor, name):
        if project not in projects:
            return False
        name_key = source_supplier_name_key(name)
        if vendor:
            return vendor in vendors[project] or name_key in source_only_names[project]
        return bool(name_key and name_key in names[project])

    ids = sorted(owners)
    keys = set()
    # A previously attributed/explicitly selected payment remains in scope even
    # after its contract moves, loses eligibility or acquires a different payee.
    query = f"""select l.source_key,l.record_key,{project_group_sql('l')} project_id,
            case when manual.row_id is not null then {project_group_sql('manual')} end manual_project,l.contract_allocation,
            {leaf_override_sql("recognized_vendor_id", "v.recognized_vendor_id")} vendor_id,
            {leaf_override_sql("recognized_vendor_name", "v.recognized_vendor_name")} vendor_name,s.payee,s.source_record_id,s.request_no,s.amount,s.status,
            case when s.source_key='payment_lark' and nullif(v.recognized_vendor_id,'') is null
                 then s.raw_json->'_original_form' end original_form,
            coalesce(l.contract_allocation->>'contract_id'=any(%s),false)
              or coalesce(a.contract_ids_json::jsonb ?| %s,false)
              or coalesce(m.contract_ids_json::jsonb ?| %s,false) as linked
        from business_flow_projection_leaf_rows l
        join source_transactions s using(org_id,source_key,record_key)
        left join business_vendor_resolution_rows v using(org_id,source_key,record_key)
        left join split_rows manual on (manual.org_id,manual.row_id)=(l.org_id,l.row_id)
            and coalesce(manual.is_deleted,0)=0
        left join business_contract_attribution_rows a on (a.org_id,a.row_id)=(l.org_id,l.row_id)
        left join cloud_contract_row_overrides m on (m.org_id,m.row_id)=(l.org_id,l.row_id)
            and coalesce(m.is_deleted,0)=0
        where l.org_id='local' and l.is_leaf and coalesce(s.is_deleted,0)=0 and
          ({project_group_sql('l')}=any(%s) or (manual.row_id is not null and {project_group_sql('manual')}=any(%s)) or l.contract_allocation->>'contract_id'=any(%s)
           or a.contract_ids_json::jsonb ?| %s or m.contract_ids_json::jsonb ?| %s)"""
    async with cur.connection.cursor(name="sfh_changed_contract_payments") as stream:
        await stream.execute(query, (ids, ids, ids, sorted(projects), sorted(projects), ids, ids, ids))
        async for row in stream:
            allocation = row["contract_allocation"] or {}
            if row["linked"] or any(
                matches(project, allocation.get("supplier_key"), allocation.get("source_supplier_name"))
                or matches(project, row["vendor_id"], row["vendor_name"])
                or (not row["vendor_id"] and matches(project, "", source_supplier_name(row)))
                for project in (row["project_id"], row["manual_project"])
            ):
                keys.add((row["source_key"], row["record_key"]))

    # An upload may already have committed while its FLOW job is still queued.
    # Resolve those inputs with the same projection used at source import.
    after = ("", "")
    while projects:
        await cur.execute("""select s.source_key,s.record_key from source_transactions s
            where s.org_id='local' and coalesce(s.is_deleted,0)=0 and s.source_key=any(%s::text[])
              and (s.source_key,s.record_key)>(%s,%s)
              and not exists(select 1 from business_flow_projection_leaf_rows l
                where (l.org_id,l.source_key,l.record_key)=(s.org_id,s.source_key,s.record_key)
                  and l.is_leaf and l.source_batch_id is not distinct from s.source_batch_id)
            order by s.source_key,s.record_key limit 256""",
            (["payment_lark", "speed_lark", "ramp"], *after))
        pending = [(r["source_key"], r["record_key"]) for r in await cur.fetchall()]
        if not pending:
            break
        inputs = defaultdict(list)
        for row in await _source_rows(cur, source_key="", source_records=tuple(pending)):
            inputs[row["source_key"]].append(row)
        for source, rows in inputs.items():
            candidates = set()
            await incoming_project_candidates(cur, source_key=source, rows=rows, contract_candidates=candidates, persisted=True)
            for key, project, vendor, name, contract_id in candidates:
                if contract_id in owners or matches(project, vendor, name):
                    keys.add((source, key))
        after = pending[-1]
    records = await expand_payment_scope(cur, tuple(sorted(keys)), ()) if keys else ()
    affected = await _expand_scope(cur, records=records, expand_ledgers=True) if records else None
    if affected:
        projects.update(affected.project_ids)
    return tuple(sorted(projects)), records
