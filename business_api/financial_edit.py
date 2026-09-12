"""Exact leaf contribution patches over the shared authoritative calculation."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass, replace
from decimal import Decimal

from .project_rollup_jobs import ProjectFinancialInputs, compute_project_financial_facts


@dataclass(frozen=True)
class EditImpact:
    before: dict
    after: dict
    field: str
    project_ids: tuple[str, ...]
    financial_changed: bool


@dataclass(frozen=True)
class FinancialPatch:
    inputs: ProjectFinancialInputs
    changed_project_ids: tuple[str, ...]
    result: tuple | None


_FIELDS = frozenset({"recognized_cost_code", "recognized_project_name", "split_amount",
                     "include_in_dynamic", "recognized_vendor_name", "remark", "attributed_contract"})


def _amount(value):
    amount = Decimal(str(value))
    if not amount.is_finite():
        raise ValueError("financial edit amount must be finite")
    return amount


def _group(row):
    contracts = row["contract_ids_json"]
    if isinstance(contracts, str):
        contracts = json.loads(contracts)
    if not isinstance(contracts, list) or any(not isinstance(item, str) for item in contracts):
        raise ValueError("financial edit requires resolved contract identities")
    return row["project_id"], row["cost_code"], json.dumps(contracts, separators=(",", ":"))


def _contribution(row):
    if row["include_in_dynamic"] not in {"yes", "no"}:
        raise ValueError("financial edit requires canonical dynamic membership")
    return (*_group(row), _amount(row["split_amount"])) if row["include_in_dynamic"] == "yes" else None


def derive_edit_impact(before: dict, after: dict, field: str) -> EditImpact:
    """Accept server-resolved before/after leaves, never client scope hints."""
    if field not in _FIELDS:
        raise ValueError("unsupported financial leaf edit field")
    for key in ("org_id", "source_key", "record_key", "row_id"):
        if not before.get(key) or before[key] != after.get(key):
            raise ValueError("financial edit leaf identity changed")
    for key in ("project_id", "cost_code"):
        if any(not isinstance(row.get(key), str) or not row[key] for row in (before, after)):
            raise ValueError("financial edit requires resolved project and cost code")
    changed = _contribution(before) != _contribution(after)
    if field == "remark" and changed:
        raise ValueError("remark edit changed financial contribution")
    return EditImpact(deepcopy(before), deepcopy(after), field,
                      tuple(sorted({before["project_id"], after["project_id"]})), changed)


def compute_financial_patch(inputs: ProjectFinancialInputs, impact: EditImpact) -> FinancialPatch:
    """Replace one contribution, then reuse contract/budget/manual-lock rules.

    This function performs no reads or writes. Its caller must capture the
    inputs and resolved leaf in the same protected database snapshot.
    """
    if inputs.org_id != impact.before["org_id"] or inputs.org_id != impact.after["org_id"]:
        raise ValueError("financial edit inputs belong to another organization")
    if not impact.financial_changed:
        return FinancialPatch(inputs, (), None)
    if not set(impact.project_ids) <= set(inputs.project_ids):
        raise ValueError("financial edit inputs omit an affected project")
    grouped = {}
    for row in inputs.flow_rows:
        key = _group(row)
        count = row["row_count"]
        if type(count) is not int or count <= 0:
            raise ValueError("financial input row count is invalid")
        amount, previous_count = grouped.get(key, (Decimal(0), 0))
        grouped[key] = amount + _amount(row["paid_amount"]), previous_count + count
    for row, direction in ((impact.before, -1), (impact.after, 1)):
        contribution = _contribution(row)
        if contribution is None:
            continue
        key, value = contribution[:3], contribution[3]
        amount, count = grouped.get(key, (Decimal(0), 0))
        if direction == -1 and count == 0:
            raise ValueError("financial input does not contain the old leaf contribution")
        amount, count = amount + direction * value, count + direction
        if count == 0:
            if amount != 0:
                raise ValueError("financial input differs from the old leaf contribution")
            grouped.pop(key, None)
        else:
            grouped[key] = amount, count
    updated = replace(inputs, flow_rows=[{
        "project_id": key[0], "cost_code": key[1], "contract_ids_json": key[2],
        "paid_amount": amount, "row_count": count,
    } for key, (amount, count) in sorted(grouped.items())])
    before_result = compute_project_financial_facts(inputs)
    after_result = compute_project_financial_facts(updated)
    changed = tuple(project for project in impact.project_ids
                    if before_result[0][project] != after_result[0][project]
                    or {key: value for key, value in before_result[2].items() if key[0] == project}
                    != {key: value for key, value in after_result[2].items() if key[0] == project})
    return FinancialPatch(updated, changed, after_result)
