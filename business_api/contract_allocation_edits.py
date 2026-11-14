"""Invalidate only manual multi-contract evidence broken by a typed leaf edit."""

import json
from decimal import Decimal

from costflow.services.contract_override_state import (
    contract_override_metadata,
    pending_contract_restore,
)

ALLOCATION_INPUT_FIELDS = frozenset({"split_amount", "recognized_cost_code", "recognized_project_name"})


def requires_contract_reattribution(before, field, value):
    """Allocation input changes require the existing bounded attribution jobs."""
    ids = before.get("contract_ids_json") or []
    if isinstance(ids, str):
        ids = json.loads(ids)
    # Native source allocations are already split into one leaf per contract.
    # Their amount/code evidence still needs rebuilding after a leaf edit;
    # the scalar publisher only writes the leaf, not its persisted attribution.
    allocation = before.get("contract_allocation") or {}
    if len(ids) <= 1 and not allocation.get("source_item_id"):
        return False
    if field == "recognized_vendor_name":
        return not before.get("has_manual_contract_override") and str(value or "") != before.get("supplier_name", "")
    if field == "split_amount":
        return Decimal(str(value)) != Decimal(str(before["split_amount"]))
    previous = {"recognized_cost_code": "cost_code", "recognized_project_name": "project_name"}.get(field)
    return bool(previous and str(value or "").strip() != str(before.get(previous) or "").strip())


def invalidated_manual_allocation(assignment, *, field, before, after):
    """Retain exact choices/provenance; never infer new manual share amounts."""
    if field not in ALLOCATION_INPUT_FIELDS or not assignment or assignment.get("is_deleted"):
        return None
    if field == "split_amount":
        unchanged = Decimal(str(before)) == Decimal(str(after))
    else:
        unchanged = str(before or "") == str(after or "")
    if unchanged:
        return None
    ids = assignment.get("contract_ids_json") or []
    if isinstance(ids, str):
        ids = json.loads(ids)
    raw = contract_override_metadata(assignment.get("raw_json"))
    if len(ids) <= 1 or pending_contract_restore(raw):
        return None
    reason = {"split_amount": "amount", "recognized_cost_code": "code", "recognized_project_name": "project"}[field]
    return {**raw, "contract_rebuild": {"status": "pending_restore",
        "basis": "manual_allocation_" + reason + "_changed", "changed_field": field}}


async def retain_invalidated_manual_allocation(cur, *, org_id, row_id, field, before, after):
    await cur.execute("select contract_ids_json,raw_json,is_deleted from cloud_contract_row_overrides "
                      "where org_id=%s and row_id=%s for update", (org_id, row_id))
    raw = invalidated_manual_allocation(await cur.fetchone(), field=field, before=before, after=after)
    if raw is not None:
        await cur.execute("update cloud_contract_row_overrides set raw_json=%s,revision=revision+1,updated_at=now() "
                          "where org_id=%s and row_id=%s", (json.dumps(raw, ensure_ascii=False, sort_keys=True), org_id, row_id))
