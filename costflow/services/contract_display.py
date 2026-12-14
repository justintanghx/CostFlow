"""Readable contract labels without changing the stored attribution identity."""

import json
from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import partial

from costflow.services.i18n import current_language, t_for_language


def contract_scope_text(entries, *, language: str | None = None) -> str:
    language = language or current_language()
    t = partial(t_for_language, lang=language)
    lines = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        line = str(entry.get("name") or t("contract.unnamed"))
        try:
            amount = Decimal(str(entry.get("total_amount") or 0))
        except InvalidOperation:
            amount = Decimal(0)
        if amount.is_finite():
            line += "　　" + t("presenter.contract.amount").format(value=f"{amount:,.2f}")
        details = []
        vendor = str(entry.get("vendor") or "").strip()
        if vendor:
            details.append(t("presenter.contract.vendor").format(value=vendor))
        method = str(entry.get("contract_method") or "").strip()
        if method:
            details.append(t("presenter.contract.method").format(value=method))
        lines.append(line + ("\n" + "　".join(details) if details else ""))
    return "\n".join(lines)


def contract_allocation_text(entry, line, *, language: str | None = None) -> str:
    language = language or current_language()
    t = partial(t_for_language, lang=language)
    amount = Decimal(str(line.get("split_amount") or 0))
    difference = Decimal(str(entry.get("allocation_difference") or 0))
    code = str(line.get("scope_cost_code") or "")
    return contract_scope_text([entry], language=language) + "\n" + t("contract.allocation.choice").format(
        code=code or t("contract.allocation.unclassified"), amount=f"{amount:,.2f}", difference=f"{difference:,.2f}")


def attributed_contract_text(values: Mapping, *, language: str | None = None) -> str:
    language = language or current_language()
    t = partial(t_for_language, lang=language)
    from costflow.services.contract_override_state import contract_restore_reason

    pending_reason = contract_restore_reason(values.get("warning_flags"))
    if pending_reason:
        return t("contract.restore.pending").format(reason=t(pending_reason))
    ids = values.get("contract_ids") or ()
    if not ids:
        return ""
    if not isinstance(ids, (list, tuple)):
        return t("contract.attribution.unavailable")
    entries = {
        str(entry.get("id")): entry
        for entry in values.get("attributed_contract_entries") or ()
        if isinstance(entry, Mapping)
    }
    labels = []
    for contract_id in ids:
        entry = entries.get(str(contract_id))
        labels.append(
            contract_scope_text([entry], language=language)
            if entry and (entry.get("name") or entry.get("resolved"))
            else t("contract.attribution.unavailable")
        )
    return "\n".join(labels)


# Successful automatic identities only. This display rule never creates a match.
AUTOMATIC_ALLOCATION_DISPLAY_BASES = frozenset({
    "unique_contract_single_code", "exact_cost_code", "first_level_cost_code",
    "same_project_supplier_candidates", "original_contract_reference", "original_work_description",
})


def published_allocation_basis(values: Mapping) -> str:
    """Prefer an agreed published allocation over its stale automatic review label.

    The original diagnostics and financial inputs remain untouched. Incomplete,
    manual or disagreeing evidence retains the original display label.
    """
    from costflow.services.contract_source_allocation import SOURCE_CONTRACT_REVIEW_BASES

    basis = str(values.get("projection_split_basis") or values.get("split_basis") or "")
    if basis not in SOURCE_CONTRACT_REVIEW_BASES:
        return basis

    def decoded(value):
        if isinstance(value, str):
            try:
                return json.loads(value)
            except (ValueError, TypeError, RecursionError):
                return None
        return value

    if any(values.get(field) is not None and not isinstance(values[field], str)
           for field in ("recognized_project_state", "recognized_cost_code_state")):
        return basis
    if (values.get("is_user_modified") or values.get("allocation_assignment_revision")
            or values.get("allocation_line_id") or values.get("override_contract_ids_json") is not None
            or values.get("recognized_project_state") in {"user", "manual_override", "ignored"}
            or values.get("recognized_cost_code_state") in {"user", "manual_override"}):
        return basis
    warnings = decoded(values.get("warning_flags", []))
    if not isinstance(warnings, (list, tuple)) or any(
            str(flag).startswith("manual_contract_pending_restore:") for flag in warnings):
        return basis
    allocation = decoded(values.get("contract_allocation"))
    # The published TEXT is proof, not a re-encoded decoded-array substitute.
    published_raw = values.get("contract_allocations_json")
    if not isinstance(published_raw, str):
        return basis
    contract_ids = decoded(values.get("contract_ids_json", values.get("contract_ids")))
    if not isinstance(allocation, Mapping):
        return basis
    success = allocation.get("basis")
    if (not isinstance(success, str)
            or success.removeprefix("equal_contract_then_code:").removeprefix("remaining_contract_amount:") not in AUTOMATIC_ALLOCATION_DISPLAY_BASES):
        return basis
    project = str(values.get("project_id") or values.get("recognized_project_id") or "").strip()
    if not project and str(values.get("recognized_project_name") or "").strip():
        project = "raw:" + str(values["recognized_project_name"]).strip()
    code = values.get("recognized_cost_code_key", values.get("recognized_cost_code"))
    amount = allocation.get("amount_minor")
    try:
        current_amount = Decimal(str(values.get("split_amount")))
        if not current_amount.is_finite() or type(amount) is not int:
            return basis
        current_minor = int(current_amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        return basis
    source_item = allocation.get("source_item_id")
    work = allocation.get("source_work")
    if (not project or not isinstance(code, str) or not code.strip() or allocation.get("project_id") != project
            or allocation.get("code") != code or amount != current_minor
            or not isinstance(source_item, str) or not source_item.strip()
            or not isinstance(work, Mapping) or work.get("source_item_id") != source_item
            or not isinstance(work.get("description"), str)):
        return basis
    contract = allocation.get("contract_id")
    lines = allocation.get("contract_line_ids")
    if (not isinstance(contract, str) or not contract.strip()
            or not isinstance(contract_ids, (list, tuple)) or list(contract_ids) != [contract]
            or not isinstance(lines, (list, tuple)) or not lines
            or any(not isinstance(line, str) or not line.strip() for line in lines)
            or len(lines) != len(set(lines))
            or type(allocation.get("assumed_average")) is not bool):
        return basis
    fields = ("source_item_id", "project_id", "code", "amount_minor", "contract_id", "basis", "assumed_average")
    # Match the existing attribution writer's compact JSON exactly. SQL can
    # construct this from valid allocation JSONB without parsing unchecked TEXT.
    # Preserve a noncanonical publication as-is rather than normalize its proof.
    expected = [{field: allocation[field] for field in (*fields, "contract_line_ids")}]
    try:
        canonical = json.dumps(expected, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        actual = published_raw
    except (TypeError, ValueError, RecursionError):
        return basis
    return success if actual == canonical else basis
