"""Allocate related payments together, before projection workers partition a batch."""

from collections import defaultdict
from dataclasses import replace

from costflow.services.contract_source_allocation import (
    FlowAllocation,
    allocate_flow_scope,
    money_minor,
)


def project_contract_impact(impact):
    """The sole additional stage for a directory change with live contracts."""
    kinds = list(impact.compute_jobs)
    if ("rebuild_project_resolution" not in kinds or "rebuild_vendor_resolution" not in kinds
            or "recalculate_contract_rollups" in kinds):
        return impact
    kinds.insert(kinds.index("rebuild_vendor_resolution") + 1, "recalculate_contract_rollups")
    return impact.model_copy(update={"compute_jobs": kinds,
        "cache_scopes": list(dict.fromkeys([*impact.cache_scopes, "contract"]))})


async def with_project_contract_refresh(cur, impact):
    """Reassign existing contracts between the FLOW and financial publications."""
    expanded = project_contract_impact(impact)
    if expanded is impact:
        return impact
    await cur.execute("""select exists(select 1 from cloud_contract_ledger
        where org_id='local' and coalesce(is_deleted,0)=0) as active""")
    return expanded if (await cur.fetchone())["active"] else impact


async def accounting_family(cur, project_id):
    await cur.execute(
        """with directory as (select project_id,
            nullif(raw_json::jsonb->>'parent_id','') as parent from cloud_project_master
            where org_id='local' and coalesce(is_deleted,0)=0),
        root as (select coalesce(nullif(parent,'__child__'),project_id) as id
            from directory where project_id=%s)
        select project_id from directory,root where project_id=root.id or parent=root.id""",
        (project_id,),
    )
    return {project_id, *(r["project_id"] for r in await cur.fetchall())}


async def has_projected_contracts(cur, records):
    if not records:
        return False
    await cur.execute("""select exists(select 1 from pg_attribute
        where attrelid=to_regclass('business_flow_projection_leaf_rows') and attname='contract_allocation'
        and not attisdropped) as supported""")
    if not (await cur.fetchone())["supported"]:
        return False
    sources, keys = zip(*records, strict=True)
    await cur.execute(
        """select exists(select 1 from business_flow_projection_leaf_rows l
        join unnest(%s::text[], %s::text[]) x(s,r) on (l.source_key,l.record_key)=(x.s,x.r)
        where l.org_id='local' and l.is_leaf and (nullif(l.contract_allocation->>'contract_id','') is not null
          or exists(select 1 from business_contract_attribution_rows a where (a.org_id,a.row_id)=(l.org_id,l.row_id)
            and a.contract_ids_json::jsonb <> '[]'::jsonb))) as linked""",
        (list(sources), list(keys)),
    )
    return (await cur.fetchone())["linked"]


async def expand_payment_scope(cur, records, membership):
    """Find the connected payments that can spend the same contract line.

    Include the memberships of queued FLOW jobs: a second import can commit
    before the first import has materialized its newly created payment.
    """
    from psycopg.types.json import Jsonb

    await cur.execute(
        """with recursive
      known as materialized (
        select source_key as s,record_key as r,contract_allocation->>'project_id' as p,
               coalesce(nullif(contract_allocation->>'supplier_key',''),contract_allocation->>'source_supplier_name') as v,
               contract_allocation->>'contract_id' as c
        from business_flow_projection_leaf_rows
        where org_id='local' and is_leaf and nullif(contract_allocation->>'contract_id','') is not null
        union all
        select l.source_key,l.record_key,a.project_id,v.recognized_vendor_id,c.id
        from business_contract_attribution_rows a join business_flow_projection_leaf_rows l
          on (l.org_id,l.row_id)=(a.org_id,a.row_id) and l.is_leaf
        join source_transactions s on (s.org_id,s.source_key,s.record_key)=(l.org_id,l.source_key,l.record_key)
        left join business_vendor_resolution_rows v on (v.org_id,v.source_key,v.record_key)=(l.org_id,l.source_key,l.record_key)
        cross join lateral jsonb_array_elements_text(a.contract_ids_json::jsonb) c(id)
        where a.org_id='local' and coalesce(s.is_deleted,0)=0 and nullif(l.contract_allocation->>'contract_id','') is null
        union all
        select a->>0,a->>1,a->>2,a->>3,a->>4 from business_compute_jobs j
        cross join lateral jsonb_array_elements(j.request_scope->'allocation_membership') a
        where j.job_type='rebuild_project_resolution' and j.status in ('queued','failed','leased','running')
        union all select a->>0,a->>1,a->>2,a->>3,a->>4 from jsonb_array_elements(%s::jsonb) a
      ), edges as materialized (
        select distinct array['record',s,r] parent, bucket from known
        cross join lateral (values (array['contract',p,c]), (array['supplier',p,v])) as b(bucket)
        where nullif(bucket[3],'') is not null
      ), links as (select parent a,bucket b from edges union all select bucket,parent from edges),
      reachable(node) as (
        select array['record',a->>0,a->>1] from jsonb_array_elements(%s::jsonb) a
        union select links.b from reachable join links on links.a=reachable.node
      ) select node[2] as source_key,node[3] as record_key from reachable where node[1]='record'
        order by 1,2""",
        (Jsonb(membership), Jsonb(records)),
    )
    return tuple((row["source_key"], row["record_key"]) for row in await cur.fetchall())


async def edited_allocation_peers(cur, bodies, user, records):
    """Close typed edits over payments sharing the old or newly selected contract scope."""
    from .postgres_mutations import (
        _descriptor_field_key,
        _project_identity_for_name,
        _vendor_identity_for_name,
    )

    edits = {
        b.entity_id: b
        for b in bodies
        if b.entity_type == "split_row"
        and b.operation == "update"
        and _descriptor_field_key(b)
        in {
            "recognized_project_name",
            "recognized_vendor_name",
            "recognized_cost_code",
            "split_amount",
            "attributed_contract",
            "include_in_dynamic",
        }
    }
    if not edits or not records:
        return (), ()
    # The overlay can also serve retained schemas that predate source allocations.
    # Reading the optional leaf field through to_jsonb keeps those paths compatible.
    await cur.execute(
        """select source_key,record_key,row_id,to_jsonb(l)->'contract_allocation' as allocation
        from business_flow_projection_leaf_rows l where org_id=%s and row_id=any(%s::text[])
        and is_leaf and to_jsonb(l)->'contract_allocation' ? 'source_item_id'""",
        (user.org_id, sorted(edits)),
    )
    selected = list(await cur.fetchall())
    missing = sorted(set(edits) - {row["row_id"] for row in selected})
    if missing and await has_projected_contracts(cur, records):
        await cur.execute("""select l.source_key,l.record_key,l.row_id,
            jsonb_build_object('project_id',a.project_id,'supplier_key',v.recognized_vendor_id) as allocation
            from business_flow_projection_leaf_rows l join business_contract_attribution_rows a
              on (a.org_id,a.row_id)=(l.org_id,l.row_id)
            left join business_vendor_resolution_rows v on (v.org_id,v.source_key,v.record_key)=(l.org_id,l.source_key,l.record_key)
            where l.org_id=%s and l.is_leaf and l.row_id=any(%s::text[]) and a.contract_ids_json::jsonb <> '[]'::jsonb""",
            (user.org_id, missing))
        selected.extend(await cur.fetchall())
    if not selected:
        return (), ()
    membership = []
    for row in selected:
        packet = row["allocation"]
        body = edits[row["row_id"]]
        field, value = _descriptor_field_key(body), body.payload.get("new_value")
        project = packet.get("project_id", "")
        supplier = packet.get("supplier_key") or packet.get("source_supplier_name", "")
        if field == "recognized_project_name" and value:
            project, _ = await _project_identity_for_name(cur, value, user)
        if field == "recognized_vendor_name" and value:
            supplier, _ = await _vendor_identity_for_name(cur, value)
        membership.append([row["source_key"], row["record_key"], project, supplier, ""])
    peers = await expand_payment_scope(cur, tuple(sorted(records)), membership)
    additional = sorted(set(peers) - set(records))
    if not additional:
        return (), ()
    from .project_grouping import project_group_sql

    channels, keys = zip(*additional, strict=True)
    await cur.execute(
        f"""select distinct {project_group_sql("l")} as project from business_flow_projection_leaf_rows l
        join unnest(%s::text[],%s::text[]) x(s,r) on (l.source_key,l.record_key)=(x.s,x.r)
        where org_id=%s and l.is_leaf""",
        (list(channels), list(keys), user.org_id),
    )
    return additional, tuple(r["project"] for r in await cur.fetchall() if r["project"])


def prepare_flow_scope(sources, manual_by_key, manual_by_id, engine, resolver):
    from costflow.integrations.source_flow_evidence import source_currency_blocking_reason

    from .financial_authority import p1_effective_in_dynamic
    from .flow_leaf_projection import (
        _json_dict,
        _manual_projection_rows,
        _record_from_source,
        _stamp_record_vendor,
    )

    contracts = engine.contract_index.source_eligibilities
    if not any(assessment.eligible for assessment in contracts):
        return
    lines = {
        line.line_id: (line.project_id, item.contract.contract_id, line.code)
        for item in contracts
        if item.eligible
        for line in item.contract.details
    }

    def billable_leaf(row, edits, include_source, currency_allowed):
        cells = _json_dict(edits[row.row_id].get("leaf_overrides_json"))
        # A present leaf cell wins even when the operator explicitly cleared it.
        return currency_allowed and (
            cells["include_in_dynamic"] == "yes"
            if "include_in_dynamic" in cells
            else include_source
        )

    flows, covered, source_by_key = {}, defaultdict(int), {}
    fixed_allocations = defaultdict(list)
    nonbilling = set()
    for source in sources:
        record = _record_from_source(source)
        _stamp_record_vendor(record, resolver)
        observed = engine.original_flow(record)
        if not observed or not observed.ready:
            continue
        key = (source["source_key"], source["record_key"])
        source_by_key[key] = source
        details = {detail.source_item_id: detail for detail in observed.details}
        if "_manual_source_amount" in source:
            if len(details) != 1:
                continue
            item = observed.details[0]
            details[item.source_item_id] = replace(
                item, amount_minor=money_minor(source["_manual_source_amount"])
            )
        if record.derived.get("recognized_vendor_state") == "user":
            details = {
                item_id: replace(
                    item,
                    supplier_key=record.derived.get("recognized_vendor_id") or "",
                    source_supplier_name="",
                )
                for item_id, item in details.items()
            }
        edits = manual_by_key.get(record.record_key) or manual_by_id.get(record.record_id) or []
        rows = _manual_projection_rows(
            source, record_id=record.record_id, manual_rows=edits, output_revision=0
        )
        mapped = defaultdict(list)
        for row in rows:
            if not row.is_leaf:
                continue
            item_id = row.contract_allocation.get("source_item_id")
            if not item_id and len(details) == 1 and row.level == 0:
                item_id = next(iter(details))
            mapped[item_id].append(row)
        overrides = {row["row_id"]: row for row in edits}
        currency_allowed = not source_currency_blocking_reason(
            source.get("_original_source", source)
        )
        include_source = p1_effective_in_dynamic(
            source.get("flow_type"),
            source.get("status"),
            source.get("_include_in_dynamic_override"),
        )

        for item_id in details:
            leaves = mapped.get(item_id, ())
            included = (
                billable_leaf(leaves[0], overrides, include_source, currency_allowed)
                if len(leaves) == 1
                else currency_allowed and include_source
            )
            if not included:
                nonbilling.add((key, item_id))
        fixed = set()
        for item_id, leaves in mapped.items():
            if item_id not in details or len(leaves) != 1:
                # An unbound legacy subtree keeps its own topology, but its
                # explicit amounts still reserve capacity for other payments.
                for row in leaves:
                    if (
                        "attributed_contract" in row.protected_fields
                        and not row.historical_contract_reset
                    ):
                        choice = _json_dict(overrides[row.row_id].get("contract_override_raw_json"))
                        selected = lines.get(choice.get("allocation_line_id"))
                        if selected and billable_leaf(
                            row, overrides, include_source, currency_allowed
                        ):
                            covered[selected] += money_minor(row.split_amount)
                continue
            row = leaves[0]
            values = {}
            if "recognized_project_id" in row.protected_fields:
                values["project_id"] = row.recognized_project_id or (
                    "raw:" + row.recognized_project_name if row.recognized_project_name else ""
                )
            if "recognized_cost_code" in row.protected_fields:
                values.update(code=row.recognized_cost_code, code_protected=True)
            if "split_amount" in row.protected_fields or row.amount_origin == "manual":
                values["amount_minor"] = money_minor(row.split_amount)
            item = replace(details[item_id], **values)
            details[item_id] = item
            if "attributed_contract" in row.protected_fields and not row.historical_contract_reset:
                choice = _json_dict(overrides[row.row_id].get("contract_override_raw_json"))
                line_id = choice.get("allocation_line_id")
                selected = lines.get(line_id)
                cid, cost_code, ids = "", item.code, ()
                if selected and selected[0] == item.project_id:
                    cid, cost_code, ids = selected[1], selected[2], (line_id,)
                    if billable_leaf(row, overrides, include_source, currency_allowed):
                        covered[selected] += item.amount_minor
                fixed.add(item_id)
                fixed_allocations[key].append(
                    FlowAllocation(
                        item_id,
                        item.project_id,
                        cost_code,
                        item.amount_minor,
                        cid,
                        ids,
                        "manual_contract_override",
                    )
                )
        if any(item_id not in details or len(leaves) != 1 for item_id, leaves in mapped.items()):
            continue
        ordered = tuple(details.values())
        flows[key] = tuple(d for d in ordered if d.source_item_id not in fixed)
        source["_effective_scope_details"] = ordered
        # The scope allocator and the subsequent split use the same immutable
        # source and authority snapshot. Share its decision for this job only.
        # Do not serialize another copy of the native form to every worker.
        source["_prepared_flow"] = replace(observed, raw_source={}, raw_details=())
    allocated = allocate_flow_scope(flows, contracts, covered=covered, nonbilling=nonbilling)
    for key, allocations in allocated.items():
        source_by_key[key]["_scope_allocations"] = tuple(
            sorted((*allocations, *fixed_allocations[key]), key=lambda a: a.source_item_id)
        )
