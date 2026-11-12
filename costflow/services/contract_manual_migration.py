"""Pure preservation plan for manual choices during contract-ledger replacement.

This module never clears an old choice or makes pending references effective.
Callers persist the returned snapshot and update verified references atomically.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


def _object(value: object) -> dict:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, Mapping):
        raise ValueError("manual_choice_metadata_invalid")
    return dict(value)


@dataclass(frozen=True)
class ManualAllocationProtection:
    attribution_locked: bool
    amount_locked: bool
    legacy_amount_unknown: bool
    protected_fields: frozenset[str]


def manual_allocation_protection(row: Mapping[str, Any], *, contract_override: Mapping | None = None) -> ManualAllocationProtection:
    values = _object(row.get("leaf_overrides_json") or {})
    fields = set(values) - {"__amount_origin_v1"}
    if row.get("recognized_cost_code_state") == "user":
        fields.add("recognized_cost_code")
    if row.get("recognized_project_state") in {"user", "manual_override"}:
        fields.add("recognized_project_id")
    if contract_override is not None and contract_override.get("is_deleted", 0) == 0:
        fields.add("attributed_contract")
    # Presence, not truthiness, protects an explicitly cleared cell.
    locked = bool({"recognized_cost_code", "attributed_contract"} & fields)
    origin = values.get("__amount_origin_v1")
    amount_locked = origin == "manual" or "split_amount" in fields
    legacy_unknown = bool(row.get("is_user_modified")) and origin not in {"auto", "manual"}
    return ManualAllocationProtection(locked, amount_locked, legacy_unknown, frozenset(fields))


@dataclass(frozen=True)
class ContractLineIdentity:
    line_id: str
    project_id: str
    code: str
    source_identity: tuple[str, ...] = ()


@dataclass(frozen=True)
class ContractReferenceIdentity:
    contract_id: str
    source_identity: tuple[str, ...]
    project_ids: tuple[str, ...]
    supplier_key: str
    scope: str
    signed_date: str
    awarded: bool | None
    change_order: bool | None
    lines: tuple[ContractLineIdentity, ...]
    eligible: bool = False


@dataclass(frozen=True)
class ManualReferencePlan:
    status: str
    old_contract_id: str
    old_line_id: str
    new_contract_id: str
    new_line_id: str
    basis: str
    effective_for_deduplication: bool
    # Retained even for unresolved old IDs; never inserted as an active contract.
    original_choice: Mapping[str, Any]


def _business_key(contract: ContractReferenceIdentity) -> tuple | None:
    if (not contract.project_ids or any(not key for key in contract.project_ids)
            or not contract.supplier_key or not contract.scope.strip() or not contract.signed_date
            or type(contract.awarded) is not bool or type(contract.change_order) is not bool):
        return None
    return (tuple(sorted(set(contract.project_ids))), contract.supplier_key,
            " ".join(contract.scope.casefold().split()), contract.signed_date,
            contract.awarded, contract.change_order)


def plan_manual_reference(
    original_choice: Mapping[str, Any],
    old: ContractReferenceIdentity | None,
    replacements: tuple[ContractReferenceIdentity, ...],
    *,
    old_line_id: str = "",
    explicit_clear: bool = False,
    manual_code: str | None = None,
) -> ManualReferencePlan:
    """Preserve one manual contract/line choice by source identity, else full key.

    ``manual_code=None`` means no manual code decision. Empty string means a
    protected explicit clear. Source identity is the verified provider tuple,
    not an unverified name, amount, internal row ID or list position.
    """
    snapshot = json.loads(json.dumps(dict(original_choice), ensure_ascii=False))
    old_id = old.contract_id if old is not None else str(original_choice.get("contract_id") or "")

    def pending(reason: str) -> ManualReferencePlan:
        return ManualReferencePlan("pending_restore", old_id, old_line_id, "", "", reason, False, snapshot)

    metadata = _object(snapshot.get("raw_json") or {})
    values = _object(snapshot.get("leaf_overrides_json") or {})
    if snapshot.get("contract_id") and snapshot["contract_id"] != old_id:
        return pending("manual_contract_metadata_conflicts")
    contract_ids = snapshot.get("contract_ids_json")
    if isinstance(contract_ids, str):
        contract_ids = json.loads(contract_ids)
    if contract_ids is not None:
        if not isinstance(contract_ids, list) or any(not isinstance(value, str) or not value for value in contract_ids):
            return pending("manual_contract_metadata_invalid")
        if len(contract_ids) > 1:
            return pending("manual_multi_contract_choice_requires_batch")
        if contract_ids and contract_ids[0] != old_id:
            return pending("manual_contract_metadata_conflicts")
    recorded_manual_code = values.get("recognized_cost_code") if "recognized_cost_code" in values else (
        snapshot.get("recognized_cost_code", "") if snapshot.get("recognized_cost_code_state") == "user" else None)
    if recorded_manual_code is not None:
        if manual_code is not None and manual_code != recorded_manual_code:
            return pending("manual_code_metadata_conflicts")
        manual_code = str(recorded_manual_code)
    candidates = [value for value in (
        old_line_id, snapshot.get("allocation_line_id"), metadata.get("allocation_line_id"),
        snapshot.get("attributed_contract"), values.get("attributed_contract")) if value]
    if len(set(candidates)) > 1:
        return pending("manual_line_metadata_conflicts")
    old_line_id = str(candidates[0]) if candidates else ""
    clear_from_snapshot = any("attributed_contract" in item and item["attributed_contract"] == ""
                              for item in (snapshot, values)) or contract_ids == [] or any(
                                  "allocation_line_id" in item and item["allocation_line_id"] == ""
                                  for item in (snapshot, metadata))
    if clear_from_snapshot and old_line_id and not explicit_clear:
        return pending("manual_clear_metadata_conflicts")
    if explicit_clear or clear_from_snapshot:
        return ManualReferencePlan("manual_clear", old_id, old_line_id, "", "", "explicit_manual_clear", False, snapshot)
    if old is None or not old.contract_id:
        return pending("old_contract_identity_unavailable")
    if old.source_identity:
        hits = [candidate for candidate in replacements if candidate.source_identity == old.source_identity]
        basis = "same_source_identity"
        # A missing known source must not silently fall back to another source
        # with a similar business caption.
        if len(hits) != 1:
            return pending("source_identity_missing_or_ambiguous")
    else:
        key = _business_key(old)
        if key is None:
            return pending("business_identity_incomplete")
        hits = [candidate for candidate in replacements if _business_key(candidate) == key]
        if len(hits) != 1:
            return pending("business_identity_missing_or_ambiguous")
        basis = "unique_complete_business_identity"
    target = hits[0]
    if not target.contract_id:
        return pending("replacement_contract_identity_missing")
    if set(old.project_ids) != set(target.project_ids) or old.supplier_key != target.supplier_key:
        return pending("source_identity_project_or_supplier_changed")
    line_id = ""
    if old_line_id:
        old_lines = [line for line in old.lines if line.line_id == old_line_id]
        if len(old_lines) != 1:
            return pending("old_line_identity_unavailable")
        old_line = old_lines[0]
        if old_line.source_identity:
            new_lines = [line for line in target.lines if line.source_identity == old_line.source_identity]
        else:
            new_lines = [line for line in target.lines
                         if line.project_id == old_line.project_id and line.code == old_line.code]
        if len(new_lines) != 1:
            return pending("allocation_line_missing_or_ambiguous")
        new_line = new_lines[0]
        if not new_line.line_id:
            return pending("replacement_line_identity_missing")
        if sum(line.line_id == new_line.line_id for line in target.lines) != 1:
            return pending("replacement_line_identity_duplicated")
        if new_line.project_id != old_line.project_id or new_line.code != old_line.code:
            return pending("allocation_line_identity_changed")
        if manual_code is not None and new_line.code != manual_code:
            return pending("manual_code_conflicts_with_replacement_line")
        line_id = new_line.line_id
    elif manual_code is not None:
        # Contract-only old choices may survive without a line, but cannot
        # turn a protected clear or conflicting code into an effective match.
        if not manual_code or not any(line.code == manual_code for line in target.lines):
            return pending("manual_code_conflicts_with_replacement_contract")
    return ManualReferencePlan("migrated", old_id, old_line_id, target.contract_id,
                               line_id, basis, target.eligible is True and target.awarded is True, snapshot)
