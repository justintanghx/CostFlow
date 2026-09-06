"""Ledger annotations and off-process details for the shared subject scope."""

from __future__ import annotations

from costflow.services.off_process_cost import build_off_process_synthetics

from .read_models import ReadModelUnavailable


def load_ledger_details(fetchall, *, org_id, project_ids, limit):
    comparisons = fetchall(
        """select row_kind,row_id,status,ledger_amount,flow_amount,line_refs,project_names,reason
        from business_financial_ledger_comparisons
        where org_id=%s and project_id=any(%s) and is_deleted=0
        order by project_id,row_kind,row_id limit %s""",
        (org_id, list(project_ids), limit + 1),
    )
    costs = fetchall(
        """select cost.* from cloud_off_process_cost cost
        where cost.org_id=%s and cost.project_id=any(%s) and coalesce(cost.is_deleted,0)=0
        order by cost.project_id,cost.id limit %s""",
        (org_id, list(project_ids), limit + 1),
    )
    if len(comparisons) > limit or len(costs) > limit:
        raise ReadModelUnavailable("ledger detail exceeds the bounded analysis input")
    # PostgreSQL NUMERIC is Decimal. Keep exact currency text at the persisted
    # presentation boundary rather than leaking a Python-only value into JSONB.
    annotations = {(row["row_kind"], row["row_id"]): {
        **dict(row), **{key: str(row[key]) if row[key] is not None else None
                      for key in ("ledger_amount", "flow_amount")},
    } for row in comparisons}
    records, splits = build_off_process_synthetics(costs)
    by_record = {record.record_id: record for record in records}
    by_id = {row["id"]: dict(row) for row in costs}
    details = []
    for split in splits:
        record = by_record[split.record_id]
        cost_id = record.derived["off_process_id"]
        cost = by_id[cost_id]
        details.append({
            "source_key": "off_process_cost", "record_key": record.record_key,
            "record_id": record.record_id, "row_id": split.row_id,
            "off_process_id": cost_id, "is_off_process": True,
            "parent_row_id": "", "level": 0, "sort_order": 0,
            "project_id": split.recognized_project_id,
            "recognized_project_id": split.recognized_project_id,
            "recognized_project_name": split.recognized_project_name,
            "recognized_project_state": "user", "project_name": split.project_name,
            "cost_code": split.cost_code, "recognized_cost_code": split.cost_code,
            "recognized_cost_code_state": "user", "flow_cost_code": "",
            "split_amount": cost["amount"], "flow_amount": cost["amount"],
            "include_in_dynamic": record.derived["include_in_dynamic"],
            "vendor_id": cost.get("vendor_id", ""), "vendor_name": cost.get("payee", ""),
            "payee": cost.get("payee", ""), "request_no": cost.get("pay_date", ""),
            "flow_details": record.effective.get("desc_details", ""),
            "row_revision": cost["revision"], "output_revision": cost["revision"],
            "contract_ids_json": "[]",
            "ledger_comparison": annotations.get(("off_process", cost_id), {}),
        })
    return details, annotations
