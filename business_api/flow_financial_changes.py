"""Compact published leaf baselines for exact source/leaf financial differences.

Read the old persisted digest before rebuilding FLOW. Never reconstruct the old
side by joining a new source row to an old leaf. Missing baselines are explicitly
reported and must not qualify an existing database for scoped source cutover.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal

from .canonical_cost_facts import canonical_flow_cost_facts_cte, effective_contract_ids_sql
from .change_events import canonical_content_hash
from .leaf_cell_overrides import unlisted_supplier_caption_sql
from .project_grouping import project_group_sql


@dataclass(frozen=True)
class FinancialLeafBaseline:
    rows: dict
    missing_leaf_count: int


@dataclass(frozen=True)
class FinancialLeafInputDifference:
    changed_leaf_ids: tuple[str, ...]
    candidate_project_ids: tuple[str, ...]
    baseline_complete: bool = True


def financial_leaf_difference(before, after):
    changed = tuple(sorted(row_id for row_id in before.keys() | after.keys()
                           if before.get(row_id) != after.get(row_id)))
    projects = {snapshot[row_id]["project_id"] for snapshot in (before, after)
                for row_id in changed if row_id in snapshot}
    return FinancialLeafInputDifference(changed, tuple(sorted(projects)))


def _scope(source_key, source_records, *, alias):
    if source_records is not None:
        return (f"({alias}.source_key,{alias}.record_key) in "
                "(select * from unnest(%s::text[],%s::text[]))",
                ([record[0] for record in source_records], [record[1] for record in source_records]))
    return f"(%s='' or {alias}.source_key=%s)", (source_key, source_key)


async def read_financial_leaf_baseline(cur, *, org_id, source_key, source_records):
    predicate, params = _scope(source_key, source_records, alias="baseline")
    await cur.execute("select row_id,project_id,financial_hash "
        "from business_flow_leaf_financial_fingerprints baseline where org_id=%s and input_active and " + predicate,
        (org_id, *params))
    rows = {row["row_id"]: {"project_id": row["project_id"], "financial_hash": row["financial_hash"]}
            for row in await cur.fetchall()}
    predicate, params = _scope(source_key, source_records, alias="leaf")
    await cur.execute(f"""select count(*) as missing_leaf_count
        from business_flow_projection_leaf_rows leaf
        left join business_flow_leaf_financial_fingerprints baseline
          on baseline.org_id=leaf.org_id and baseline.row_id=leaf.row_id
        where leaf.org_id=%s and leaf.is_leaf=true and baseline.row_id is null
          and {project_group_sql()} is not null
          and (leaf.recognized_project_state in ('confirmed','suggested','manual_override','user')
            or nullif(btrim(leaf.recognized_project_id),'') is null)
          and """ + predicate, (org_id, *params))
    return FinancialLeafBaseline(rows, int((await cur.fetchone())["missing_leaf_count"]))


def _financial_hash(row):
    amount = Decimal(str(row["split_amount"]))
    if not amount.is_finite():
        raise ValueError("financial leaf amount must be finite")
    amount_text = format(amount, "f")
    if "." in amount_text:
        amount_text = amount_text.rstrip("0").rstrip(".")
    if amount == 0:
        amount_text = "0"
    return canonical_content_hash({
        "schema": "flow.financial-input.v1", "project_id": row["project_id"],
        "cost_code": row["cost_code"], "split_amount": amount_text,
        "include_in_dynamic": row["include_in_dynamic"],
        "leaf_vendor_id": row["leaf_vendor_id"], "leaf_vendor_name": row["leaf_vendor_name"],
        "payee": row["payee"], "allocation_line_id": row["allocation_line_id"],
    })


async def _retire_leaf_fingerprints(cur, org_id, removed, *, unpublished):
    """Retire derived links while the scoped fingerprint still proves row ownership.

    A vendor refresh can finalize the difference before the contract job.
    The latter can no longer look up old split IDs once the fingerprints
    are gone. Keep live leaves (including excluded costs) and manual overrides.
    """
    condition = "output_hash is null" if unpublished else "not input_active"
    await cur.execute(f"""with retired as (
        delete from business_flow_leaf_financial_fingerprints
        where org_id=%s and row_id=any(%s::text[]) and {condition} returning org_id,row_id
      )
      delete from business_contract_attribution_rows a using retired r
      where (a.org_id,a.row_id)=(r.org_id,r.row_id)
        and not exists (select 1 from business_flow_projection_leaf_rows l
          where (l.org_id,l.row_id)=(r.org_id,r.row_id) and l.is_leaf)""", (org_id, removed))


async def publish_financial_leaf_baseline(cur, *, org_id, source_key, source_records, before):
    """Run after leaf derivation inside its transaction; unchanged hashes stay untouched."""
    baseline_complete = before.missing_leaf_count == 0
    before = before.rows
    predicate, params = _scope(source_key, source_records, alias="fact")
    query_params = (org_id, *params)
    if source_records is not None:
        query_params = (*query_params, *query_params)
    await cur.execute(f"""with {canonical_flow_cost_facts_cte(record_scoped=source_records is not None)}
        select fact.row_id,fact.source_key,fact.record_key,fact.project_id,fact.cost_code,
          fact.split_amount,fact.include_in_dynamic,fact.leaf_vendor_id,fact.leaf_vendor_name,
          fact.payee,fact.allocation_line_id
        from canonical_flow_cost_facts fact where {predicate} order by fact.row_id""", query_params)
    after, writes = {}, []
    for row in await cur.fetchall():
        row_id = row["row_id"]
        if row_id in after:
            raise ValueError("duplicate canonical financial leaf identity")
        current = {"project_id": row["project_id"], "financial_hash": _financial_hash(row)}
        after[row_id] = current
        if before.get(row_id) != current:
            writes.append((org_id, row_id, row["source_key"], row["record_key"],
                           current["project_id"], current["financial_hash"]))
    removed = sorted(before.keys() - after.keys())
    if removed:
        await _retire_leaf_fingerprints(cur, org_id, removed, unpublished=True)
        await cur.execute("update business_flow_leaf_financial_fingerprints set input_active=false "
                          "where org_id=%s and row_id=any(%s::text[]) and input_active", (org_id, removed))
    for offset in range(0, len(writes), 512):
        await cur.execute("""insert into business_flow_leaf_financial_fingerprints
            (org_id,row_id,source_key,record_key,project_id,financial_hash)
            select * from unnest(%s::text[],%s::text[],%s::text[],%s::text[],%s::text[],%s::text[])
            on conflict(org_id,row_id) do update set source_key=excluded.source_key,
              record_key=excluded.record_key,project_id=excluded.project_id,financial_hash=excluded.financial_hash,
              input_active=true
            where (business_flow_leaf_financial_fingerprints.project_id,
                   business_flow_leaf_financial_fingerprints.financial_hash)
              is distinct from (excluded.project_id,excluded.financial_hash)
              or not business_flow_leaf_financial_fingerprints.input_active""",
            tuple(list(column) for column in zip(*writes[offset:offset + 512], strict=True)))
    difference = financial_leaf_difference(before, after)
    return FinancialLeafInputDifference(difference.changed_leaf_ids, difference.candidate_project_ids,
                                        baseline_complete=baseline_complete)


def _resolved_financial_hash(row):
    contracts = row["contract_ids_json"]
    if isinstance(contracts, str):
        contracts = json.loads(contracts)
    if not isinstance(contracts, list) or any(not isinstance(value, str) for value in contracts):
        raise ValueError("financial contract identities must be a list")
    # Reuse the exact-amount normalization; raw supplier spelling is excluded
    # when the actual resolved supplier group has not changed.
    values = {**row, "leaf_vendor_id": None, "leaf_vendor_name": None, "payee": "",
              "allocation_line_id": ""}
    supplier_group = row["supplier_group"]
    if supplier_group.startswith("unmatched:"):
        payee = supplier_group.removeprefix("unmatched:").strip()
        supplier_group = f"unmatched:{payee}" if payee else "empty:"
    return canonical_content_hash({"schema": "flow.financial-output.v1",
        "cost": _financial_hash(values), "supplier_group": supplier_group,
        "contracts": sorted(set(contracts))})


async def publish_resolved_financial_leaf_outputs(cur, *, org_id, source_key, source_records):
    """Resolve source differences only after the vendor authority is committed in this transaction."""
    predicate, params = _scope(source_key, source_records, alias="baseline")
    await cur.execute("select row_id,published_project_id as project_id,output_hash as financial_hash "
        "from business_flow_leaf_financial_fingerprints baseline where org_id=%s and output_hash is not null and "
        + predicate, (org_id, *params))
    before = {row["row_id"]: {"project_id": row["project_id"], "financial_hash": row["financial_hash"]}
              for row in await cur.fetchall()}
    predicate, params = _scope(source_key, source_records, alias="fact")
    query_params = (org_id, *params)
    if source_records is not None:
        query_params = (*query_params, *query_params)
    await cur.execute(f"""with {canonical_flow_cost_facts_cte(record_scoped=source_records is not None)}
        select fact.row_id,fact.project_id,fact.cost_code,fact.split_amount,fact.include_in_dynamic,
          case when vendor.vendor_id is not null then 'master:'||vendor.vendor_id
            when nullif(btrim({unlisted_supplier_caption_sql()}), '') is not null
              then 'unmatched:'||btrim({unlisted_supplier_caption_sql()})
            else 'empty:' end as supplier_group,
          {effective_contract_ids_sql()} as contract_ids_json
        from canonical_flow_cost_facts fact
        join business_vendor_resolution_rows resolution on resolution.org_id=fact.org_id
          and resolution.source_key=fact.source_key and resolution.record_key=fact.record_key
        left join cloud_vendor_master vendor on vendor.org_id=fact.org_id
          and vendor.vendor_id=coalesce(fact.leaf_vendor_id,resolution.recognized_vendor_id)
          and coalesce(vendor.is_deleted,0)=0
        left join cloud_contract_row_overrides override on override.org_id=fact.org_id
          and override.row_id=fact.row_id and coalesce(override.is_deleted,0)=0
        left join business_contract_attribution_rows attribution on attribution.org_id=fact.org_id
          and attribution.row_id=fact.row_id and attribution.project_id=fact.project_id
        where fact.include_in_dynamic='yes' and {predicate} order by fact.row_id""", query_params)
    after = {}
    for row in await cur.fetchall():
        if row["row_id"] in after:
            raise ValueError("duplicate resolved financial leaf identity")
        after[row["row_id"]] = {"project_id": row["project_id"], "financial_hash": _resolved_financial_hash(row)}
    difference = financial_leaf_difference(before, after)
    changed = [(row_id, after[row_id]["project_id"], after[row_id]["financial_hash"])
               for row_id in difference.changed_leaf_ids if row_id in after]
    for offset in range(0, len(changed), 512):
        await cur.execute("""update business_flow_leaf_financial_fingerprints baseline
            set published_project_id=changed.project_id,output_hash=changed.output_hash
            from unnest(%s::text[],%s::text[],%s::text[]) changed(row_id,project_id,output_hash)
            where baseline.org_id=%s and baseline.row_id=changed.row_id and baseline.input_active""",
            (*tuple(list(column) for column in zip(*changed[offset:offset + 512], strict=True)), org_id))
        if cur.rowcount != len(changed[offset:offset + 512]):
            raise ValueError("resolved financial output lacks its FLOW input baseline")
    removed = sorted(before.keys() - after.keys())
    if removed:
        await _retire_leaf_fingerprints(cur, org_id, removed, unpublished=False)
        await cur.execute("update business_flow_leaf_financial_fingerprints "
                          "set published_project_id=null,output_hash=null where org_id=%s "
                          "and row_id=any(%s::text[]) and output_hash is not null", (org_id, removed))
    return difference
