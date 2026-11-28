"""Allocate related payments together, before projection workers partition a batch."""

from collections import defaultdict
from dataclasses import replace

from costflow.services.contract_source_allocation import allocate_flow_scope, money_minor


async def has_projected_contracts(cur, records):
    if not records:
        return False
    await cur.execute("""select exists(select 1 from pg_attribute
        where attrelid=to_regclass('business_flow_projection_leaf_rows') and attname='contract_allocation'
        and not attisdropped) as supported""")
    if not (await cur.fetchone())["supported"]:
        return False
    sources, keys = zip(*records, strict=True)
    await cur.execute("""select exists(select 1 from business_flow_projection_leaf_rows l
        join unnest(%s::text[], %s::text[]) x(s,r) on (l.source_key,l.record_key)=(x.s,x.r)
        where l.org_id='local' and l.is_leaf and nullif(l.contract_allocation->>'contract_id','') is not null)
        as linked""", (list(sources), list(keys)))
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
               contract_allocation->>'supplier_key' as v,contract_allocation->>'contract_id' as c
        from business_flow_projection_leaf_rows
        where org_id='local' and is_leaf and nullif(contract_allocation->>'contract_id','') is not null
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


def prepare_flow_scope(sources, manual_by_key, manual_by_id, engine, resolver):
    from .flow_leaf_projection import (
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
    flows, covered, source_by_key = {}, defaultdict(int), {}
    for source in sources:
        record = _record_from_source(source)
        _stamp_record_vendor(record, resolver)
        observed = engine.original_flow(record)
        if not observed or not observed.ready or source.get("status") in {"Recalled", "Rejected"}:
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
        fixed = set()
        for item_id, leaves in mapped.items():
            for row in leaves:
                if (
                    "attributed_contract" not in row.protected_fields
                    or row.historical_contract_reset
                ):
                    continue
                from .flow_leaf_projection import _json_dict

                choice = _json_dict(overrides[row.row_id].get("contract_override_raw_json"))
                selected = lines.get(choice.get("allocation_line_id"))
                if selected:
                    covered[selected] += money_minor(row.split_amount)
                fixed.add(item_id)
            if item_id not in details or len(leaves) != 1 or item_id in fixed:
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
            details[item_id] = replace(details[item_id], **values)
        # A retained manual tree owns its topology. Reserve its explicit choices;
        # never count its preceding automatic choices as current payments.
        if fixed or any(
            item_id not in details or len(leaves) != 1 for item_id, leaves in mapped.items()
        ):
            continue
        ordered = tuple(details.values())
        flows[key] = ordered
        source["_effective_scope_details"] = ordered
    allocated = allocate_flow_scope(flows, contracts, covered=covered)
    for key, allocations in allocated.items():
        source_by_key[key]["_scope_allocations"] = allocations
