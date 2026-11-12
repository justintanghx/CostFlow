"""Readable contract labels without changing the stored attribution identity."""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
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
