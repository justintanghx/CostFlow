"""Validate persisted contract shares for both financial and native view consumers."""

import json
from decimal import Decimal


class ContractAllocationError(ValueError):
    """Persisted multi-contract evidence is incomplete or inconsistent."""


def _contract_ids(value):
    try:
        ids = json.loads(value) if isinstance(value, str) else value
    except (TypeError, json.JSONDecodeError) as exc:
        raise ContractAllocationError("contract attribution JSON is invalid") from exc
    if ids is None:
        ids = []
    if not isinstance(ids, list) or any(not isinstance(item, str) or not item.strip() for item in ids):
        raise ContractAllocationError("contract attribution must contain contract identities")
    return list(dict.fromkeys(ids))


def _allocation_array(value):
    try:
        value = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError) as exc:
        raise ContractAllocationError("contract allocation JSON is invalid") from exc
    if not isinstance(value, list) or not value:
        raise ContractAllocationError("cost row has multiple contract attributions without an allocation")
    return value


def flow_contract_cost_shares(row, scope, contract_lines):
    """Use persisted per-leaf cents once; an effective clear never consults them."""
    from costflow.services.contract_source_allocation import money_minor

    ids = _contract_ids(row.get("contract_ids_json"))
    if len(ids) <= 1:
        value = row.get("paid_amount")
        amount = Decimal("0") if value in (None, "") else Decimal(str(value)).quantize(Decimal("0.01"))
        return [(ids, amount)]
    leaves = _allocation_array(row.get("contract_allocation_leaves"))
    if type(row.get("row_count")) is not int or len(leaves) != row["row_count"]:
        raise ContractAllocationError("contract allocations omit or duplicate financial leaves")
    seen_leaves, total, shares = set(), 0, []
    for leaf in leaves:
        if (not isinstance(leaf, dict) or not isinstance(leaf.get("row_id"), str)
                or not leaf["row_id"].strip() or leaf["row_id"] in seen_leaves):
            raise ContractAllocationError("contract allocation leaf identity is invalid")
        seen_leaves.add(leaf["row_id"])
        allocations = _allocation_array(leaf.get("allocations"))
        selected, seen_allocations, leaf_total = set(), set(), 0
        for allocation in allocations:
            if (not isinstance(allocation, dict) or type(allocation.get("amount_minor")) is not int
                    or not isinstance(allocation.get("source_item_id"), str)
                    or not allocation["source_item_id"].strip()
                    or not isinstance(allocation.get("basis"), str) or not allocation["basis"].strip()
                    or type(allocation.get("assumed_average")) is not bool
                    or allocation.get("project_id") != scope[0] or allocation.get("code") != scope[1]
                    or allocation.get("contract_id") not in ids):
                raise ContractAllocationError("contract allocation amount, identity or scope is invalid")
            cid = allocation["contract_id"]
            lines = allocation.get("contract_line_ids")
            if (not isinstance(lines, (list, tuple)) or not lines
                    or any(not isinstance(line, str) or not line for line in lines)
                    or len(set(lines)) != len(lines)
                    or any(contract_lines.get(line) != (cid, *scope) for line in lines)):
                raise ContractAllocationError("contract allocation does not bind current eligible physical lines")
            identity = (allocation["source_item_id"], cid, tuple(sorted(lines)))
            if identity in seen_allocations:
                raise ContractAllocationError("contract allocation identity is duplicated")
            seen_allocations.add(identity)
            selected.add(cid)
            leaf_total += allocation["amount_minor"]
            shares.append(([cid], Decimal(allocation["amount_minor"]) / 100))
        try:
            conserved = leaf_total == money_minor(leaf.get("split_amount"))
        except ValueError as exc:
            raise ContractAllocationError("contract allocation leaf total is invalid") from exc
        if not conserved or selected != set(ids):
            raise ContractAllocationError("contract allocation does not conserve the selected leaf")
        total += leaf_total
    try:
        conserved = total == money_minor(row.get("paid_amount"))
    except ValueError as exc:
        raise ContractAllocationError("contract allocation group total is invalid") from exc
    if not conserved:
        raise ContractAllocationError("contract allocations do not conserve the financial group")
    return shares
