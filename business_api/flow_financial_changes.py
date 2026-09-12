"""Compact published leaf baselines for exact source/leaf financial differences.

Read the old persisted digest before rebuilding FLOW. Never reconstruct the old
side by joining a new source row to an old leaf. Missing baselines are explicitly
reported and must not qualify an existing database for scoped source cutover.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .canonical_cost_facts import canonical_flow_cost_facts_cte
from .change_events import canonical_content_hash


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
        "from business_flow_leaf_financial_fingerprints baseline where org_id=%s and " + predicate,
        (org_id, *params))
    rows = {row["row_id"]: {"project_id": row["project_id"], "financial_hash": row["financial_hash"]}
            for row in await cur.fetchall()}
    predicate, params = _scope(source_key, source_records, alias="leaf")
    await cur.execute("""select count(*) as missing_leaf_count
        from business_flow_projection_leaf_rows leaf
        left join business_flow_leaf_financial_fingerprints baseline
          on baseline.org_id=leaf.org_id and baseline.row_id=leaf.row_id
        where leaf.org_id=%s and leaf.is_leaf=true and baseline.row_id is null
          and nullif(btrim(leaf.recognized_project_id),'') is not null
          and leaf.recognized_project_state in ('confirmed','suggested','manual_override','user')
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


async def publish_financial_leaf_baseline(cur, *, org_id, source_key, source_records, before):
    """Run after leaf derivation inside its transaction; unchanged hashes stay untouched."""
    baseline_complete = before.missing_leaf_count == 0
    before = before.rows
    predicate, params = _scope(source_key, source_records, alias="fact")
    await cur.execute(f"""with {canonical_flow_cost_facts_cte()}
        select fact.row_id,fact.source_key,fact.record_key,fact.project_id,fact.cost_code,
          fact.split_amount,fact.include_in_dynamic,fact.leaf_vendor_id,fact.leaf_vendor_name,
          fact.payee,fact.allocation_line_id
        from canonical_flow_cost_facts fact where {predicate} order by fact.row_id""", (org_id, *params))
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
        await cur.execute("delete from business_flow_leaf_financial_fingerprints "
                          "where org_id=%s and row_id=any(%s::text[])", (org_id, removed))
    for offset in range(0, len(writes), 512):
        await cur.execute("""insert into business_flow_leaf_financial_fingerprints
            (org_id,row_id,source_key,record_key,project_id,financial_hash)
            select * from unnest(%s::text[],%s::text[],%s::text[],%s::text[],%s::text[],%s::text[])
            on conflict(org_id,row_id) do update set source_key=excluded.source_key,
              record_key=excluded.record_key,project_id=excluded.project_id,financial_hash=excluded.financial_hash
            where (business_flow_leaf_financial_fingerprints.project_id,
                   business_flow_leaf_financial_fingerprints.financial_hash)
              is distinct from (excluded.project_id,excluded.financial_hash)""",
            tuple(list(column) for column in zip(*writes[offset:offset + 512], strict=True)))
    difference = financial_leaf_difference(before, after)
    return FinancialLeafInputDifference(difference.changed_leaf_ids, difference.candidate_project_ids,
                                        baseline_complete=baseline_complete)
