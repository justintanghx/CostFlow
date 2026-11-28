"""Read original source transactions into conserved, source-bound flow details.

This adapter never loads split_rows or inferred prior allocations. A caller may
supply structured rows only after decoding a verified upstream detail schema.
"""

import re
from copy import deepcopy
from dataclasses import dataclass, replace
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from costflow.project_map import (
    expanded_address_cores,
    explicit_description_addresses,
    is_project_placeholder,
    numbered_address_parts,
    project_label_address,
    project_label_positions,
)
from costflow.services.budget_recognition import recognize_split_cost_code
from costflow.services.contract_source_allocation import (
    _CHANGE_AMOUNT_LABEL,
    FlowDetail,
    _declared_work_amounts,
    base_invoice_component,
    cent_shares,
    money_minor,
)
from costflow.services.cost_code_utils import (
    dictionary_cost_code,
    source_cost_code_items,
    source_has_code,
)


@dataclass(frozen=True)
class SourceFlowResult:
    source_identity: tuple[str, str]
    total_minor: int | None
    details: tuple[FlowDetail, ...]
    reasons: tuple[str, ...]
    raw_source: dict[str, Any]
    raw_details: tuple[dict[str, Any], ...]
    diagnostics: tuple[str, ...] = ()

    @property
    def ready(self):
        return not self.reasons


def _positions(value):
    if isinstance(value, (list, tuple)):
        return list(value)
    if value is None or value == "":
        return []
    return str(value).split("|")


def _complete_entry_amounts(entries, total):
    """Preserve stated cents; explicit percentages refer to the transaction total."""
    missing = [row for row in entries if row.get("amount") in ("", None)]
    if not missing:
        return
    known = sum(money_minor(row["amount"]) for row in entries if row.get("amount") not in ("", None))
    rest = total - known
    sign = -1 if total < 0 else 1
    if sign * rest < 0:
        raise ValueError("detail_total_mismatch")
    weighted = []
    unweighted = []
    for row in missing:
        ratio = row.get("allocation_percent")
        if ratio in ("", None):
            unweighted.append(row)
            continue
        try:
            pct = Decimal(str(ratio).strip().removesuffix("%"))
        except InvalidOperation as exc:
            raise ValueError("detail_allocation_percent_invalid") from exc
        if not pct.is_finite() or not 0 <= pct <= 100:
            raise ValueError("detail_allocation_percent_invalid")
        exact = Decimal(abs(total)) * pct / 100
        cents = int(exact.to_integral_value(rounding=ROUND_DOWN))
        weighted.append((row, exact - cents, cents))
    exact_total = sum(frac + cents for _, frac, cents in weighted)
    if exact_total > abs(rest) or (not unweighted and abs(rest) != exact_total):
        raise ValueError("detail_allocation_percent_total_mismatch")
    # Largest remainder, with stable source order breaking equal fractions.
    rounded = int(Decimal(exact_total).to_integral_value(rounding=ROUND_HALF_UP))
    extras = rounded - sum(cents for _, _, cents in weighted)
    for i, (row, _, cents) in enumerate(sorted(weighted, key=lambda item: -item[1])):
        row["amount"] = str(Decimal(sign * (cents + (i < extras))).scaleb(-2))
        row["amount_basis"] = "explicit_percent"
    if unweighted:
        cents_left = rest - sign * rounded
        for row, share in zip(unweighted, cent_shares(cents_left, len(unweighted)), strict=True):
            row["amount"] = str(Decimal(share).scaleb(-2))
            row["amount_basis"] = "residual_equal_share"


def _original_project_key(value, resolved):
    """An explicit single original name is a scope, not a standard project ID."""
    name = getattr(resolved, "original_name", "") or str(value or "").strip()
    if (not resolved.project_id and resolved.state != "ignored" and name
            and "|" not in name and not is_project_placeholder(name)
            and name.casefold() != "labor" and len(expanded_address_cores(name)) <= 1):
        return "raw:" + name
    return ""


def _description_project(work, resolver):
    mentions = explicit_description_addresses(work, resolver)
    if not mentions:
        return ""
    resolved = [resolver.resolve_token(mention) for mention in mentions]
    allowed = {"exact_name", "norm_core", "prefix_core", "alias", "site_part"}
    if not all(item.project_id and item.state in {"confirmed", "suggested"}
               and item.method in allowed for item in resolved):
        return ""
    ids = {item.project_id for item in resolved}
    return next(iter(ids)) if len(ids) == 1 else ""


def _explicit_daily_items(entries, total, resolver):
    """Expand only a complete original daily-rate schedule, never weighted means.

    Hour/day conversion, multiple rates, unresolved projects and any unmatched
    schedule text retain the original unresolved total. Every derived cent has
    its original quantity/rate provenance and the complete source must balance.
    """
    if len(entries) != 1 or total is None:
        return entries
    entry = entries[0]
    if (entry.get("source_item_id") != "original-total"
            or str(entry.get("project") or "").strip().casefold() != "labor"):
        return entries
    text = str(entry.get("work_description") or "").splitlines()
    if len(text) != 2:
        return entries
    rates = re.findall(r"(?<![\w.])(\d+(?:\.\d+)?)\s*days?\s*\*\s*\$?(\d+(?:\.\d+)?)", text[0], re.I)
    if len(rates) != 1:
        return entries
    days, rate = map(Decimal, rates[0])
    if days <= 0 or rate < 0 or days * rate * 100 != total:
        return entries
    result, observed_days = [], Decimal(0)
    for pos, token in enumerate(text[1].split("|")):
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*days?\s+at\s+(.+?)\s*", token, re.I)
        if not match:
            return entries
        quantity, project = Decimal(match[1]), match[2]
        resolved = resolver.resolve_token(project)
        if (quantity <= 0 or resolved.state not in {"confirmed", "suggested"}
                or not resolved.project_id or resolved.method == "fuzzy"):
            return entries
        amount = quantity * rate
        if amount * 100 != (amount * 100).to_integral_value():
            return entries
        observed_days += quantity
        result.append({**entry, "source_item_id": f"original-total:daily:{pos}",
                       "project": project, "amount": str(amount),
                       "amount_basis": "explicit_days_times_daily_rate",
                       "source_days": match[1], "source_daily_rate": rates[0][1]})
    return result if observed_days == days else entries


def adapt_source_transaction(
    source,
    *,
    project_resolver,
    vendor_resolver,
    code_index,
    structured_details=None,
    supplier_from_raw=None,
    contract_supplier=None,
    native_instance=False,
):
    """Return source evidence plus FlowDetail rows or explicit pending reasons.

    structured_details, when supplied, is an ordered sequence of dictionaries
    with source_item_id, project, code, work_description, amount, and optional
    supplier. It is supplied by a verified source-schema decoder, not discovered
    by probing arbitrary JSON keys. Missing structured values do not fall back
    to an old generated split or distribute the transaction total.

    contract_supplier is a separately verified supplier name from an original
    approval or linked vendor form. It is not the payment recipient and never
    replaces source.payee. A supplied empty/invalid name remains unresolved.
    """
    raw = deepcopy(source)
    channel = str(source.get("source_key") or "").strip()
    identity = str(source.get("source_record_id") or "").strip()
    # No row number, date, or display description is an alternate identity.
    reasons = []
    diagnostics = []
    if not channel or not identity:
        reasons.append("source_identity_missing")
    try:
        total = money_minor(source.get("amount"))
    except ValueError:
        total = None
        reasons.append("source_total_missing_or_invalid")
    vendor_raw = source.get("payee") or ""
    if not vendor_raw and supplier_from_raw is not None:
        vendor_raw = supplier_from_raw(raw)
    if contract_supplier is not None:
        if not isinstance(contract_supplier, str):
            reasons.append("contract_supplier_invalid")
            vendor_raw = ""
        else:
            vendor_raw = contract_supplier.strip()

    if structured_details is not None:
        if not isinstance(structured_details, (list, tuple)) or not structured_details:
            reasons.append("structured_details_empty_or_invalid")
            entries = []
        elif not all(isinstance(item, dict) for item in structured_details):
            reasons.append("structured_detail_not_object")
            entries = []
        else:
            entries = deepcopy(list(structured_details))
    else:
        amounts = _positions(source.get("flow_split_amount"))
        if not amounts:
            amounts = [source.get("amount")]
        codes = source_cost_code_items(source.get("sw_cost_code"), preserve_empty=True)
        projects = project_label_positions(source.get("sw_project_addr"), project_resolver, len(amounts))
        work = _positions(source.get("desc_details"))
        if not work:
            work = _positions(source.get("desc_reason"))
        count = len(amounts)
        if count == 1:
            # These are scope labels on one observed amount, not monetary rows.
            # Keep every code/work hint for the existing contract allocator.
            if len(projects) > 1:
                matches = [project_resolver.resolve_token(
                    project_label_address(str(value or ""), project_resolver)) for value in projects]
                keys = [match.project_id if match.state in {"confirmed", "suggested"}
                        else _original_project_key(value, match)
                        for value, match in zip(projects, matches, strict=True)]
                if all(keys) and len(set(keys)) == 1:
                    projects = [projects[0]]
            # A single source amount can cover several separately named
            # projects. Keep positional code/work evidence attached to each.
            if len(projects) > 1 and all(str(project or "").strip() for project in projects):
                try:
                    observed = money_minor(amounts[0])
                except ValueError:
                    pass  # The original amount validation records the issue below.
                else:
                    count = len(projects)
                    amounts = [str(Decimal(cents).scaleb(-2)) for cents in cent_shares(observed, count)]
            if count == 1:
                codes = [source.get("sw_cost_code") or ""]
                work = ["\n".join(str(value or "") for value in work)]
        elif len(projects) > 1 and len(projects) != count:
            # Explicit money slots already exist. Duplicated project tokens
            # may share a scope, not change those slots or their code/work.
            # A blank or explicit lot/unit/dwelling label is not safe to
            # broadcast on a count mismatch, even if an alias maps to a parent.
            probes = [project_label_address(str(value or ""), project_resolver) for value in projects]
            address_sets = [expanded_address_cores(probe) for probe in probes]
            if len({core for cores in address_sets for core in cores}) <= 1 and all(
                str(raw or "").strip()
                and not re.search(r"\b(?:lots?|units?|suites?|ste|apartments?|apart|apts?|adt|adus?|sb9|buildings?|bldg|phases?)(?=\b|\d)|#\s*[a-z0-9]", str(raw), re.I)
                and len(cores) <= 1
                for raw, cores in zip(projects, address_sets, strict=True)
            ):
                matches = [project_resolver.resolve_token(probe) for probe in probes]
                keys = [
                    match.project_id
                    if match.project_id and match.state == "confirmed"
                    and match.method in {"exact_name", "norm_core", "alias"}
                    else _original_project_key(raw, match) if match.state == "unmatched" else ""
                    for raw, match in zip(projects, matches, strict=True)
                ]
                if all(keys) and len(set(keys)) == 1:
                    projects = [projects[0]]
        if len(codes) not in (0, 1, count):
            # Unknown code positions do not erase observed project/amount rows.
            codes = [source.get("sw_cost_code") or ""]
        for name, values in (("codes", codes), ("projects", projects)):
            if len(values) not in (0, 1, count):
                reasons.append(name + "_amount_position_conflict")
        if count == 1 and (len(codes) > 1 or len(projects) > 1):
            reasons.append("multiple_items_without_real_amounts")

        # Descriptions cannot create additional rows or displace explicit amounts.
        def at(values, pos):
            return values[pos] if len(values) == count else (values[0] if len(values) == 1 else "")

        entries = [
            {
                "source_item_id": str(pos),
                "project": at(projects, pos),
                "code": at(codes, pos),
                "work_description": at(work, pos),
                "amount": amount,
            }
            for pos, amount in enumerate(amounts)
        ]
        if len(work) not in (0, 1, count):
            reasons.append("description_amount_position_conflict")
    if structured_details is not None and not reasons:
        entries = _explicit_daily_items(entries, total, project_resolver)
    raw_entries = tuple(deepcopy(entries))
    if total is not None and not reasons and entries:
        try:
            _complete_entry_amounts(entries, total)
        except ValueError as exc:
            reasons.append(str(exc))
    positions_valid = not reasons
    expanded = []
    for entry in entries:
        label = str(entry.get("project") or "")
        parts = numbered_address_parts(label)
        if len(parts) == 1 or not entry.get("source_item_id"):
            expanded.append(entry)
            continue
        owners = {}
        for part in parts:
            owner = project_resolver.resolve_token(part)
            owners.setdefault(owner.project_id or part, part)
        if len(owners) == 1:
            expanded.append({**entry, "project": next(iter(owners.values()))})
            continue
        try:
            amounts = cent_shares(money_minor(entry.get("amount")), len(owners))
        except ValueError:
            expanded.append(entry)
            continue
        for (key, part), cents in zip(sorted(owners.items()), amounts, strict=True):
            expanded.append({**entry, "source_item_id": f"{entry['source_item_id']}:project:{key}",
                             "project": part, "amount": str(Decimal(cents).scaleb(-2))})
    entries = expanded
    details = []
    item_ids = set()
    for pos, entry in enumerate(entries):
        item_id = str(entry.get("source_item_id") or "")
        if not item_id or item_id in item_ids:
            reasons.append(f"item:{pos}:identity_missing_or_duplicate")
        item_ids.add(item_id)
        try:
            amount = money_minor(entry.get("amount"))
        except ValueError:
            reasons.append(f"item:{pos}:amount_missing_or_invalid")
            continue
        project_raw = str(entry.get("project") or "")
        project_probe = project_label_address(project_raw, project_resolver)
        variants = expanded_address_cores(project_probe)
        probes = variants if len(variants) > 1 else [project_probe]
        resolved = [project_resolver.resolve_token(probe) for probe in probes]
        project_ids = {
            result.project_id
            for result in resolved
            if result.state in {"confirmed", "suggested"} and result.project_id
        }
        complete = all(
            result.state in {"confirmed", "suggested"} and result.project_id for result in resolved
        )
        project_id = next(iter(project_ids)) if len(project_ids) == 1 and complete else ""
        fallback_allowed = not project_raw.strip() or (
            is_project_placeholder(project_raw)
            and all(item.method == "project_placeholder" for item in resolved)
        )
        if fallback_allowed and positions_valid:
            # Use only the description belonging to this real monetary item.
            # Positional conflicts, explicit project failures and Labor headings
            # never fall back to text, nor may text create extra amount rows.
            project_id = _description_project(str(entry.get("work_description") or ""), project_resolver)
        if not project_id and len(probes) == 1:
            project_id = _original_project_key(project_raw, resolved[0])
            if project_id:
                diagnostics.append(f"item:{pos}:project_original_name")
        if len(project_ids) > 1:
            reasons.append(f"item:{pos}:multiple_projects_without_item_amounts")
        if not project_id:
            if fallback_allowed:
                diagnostics.append(f"item:{pos}:no_project_name")
            else:
                reasons.append(f"item:{pos}:project_unresolved")
        raw_supplier = entry.get("supplier") or vendor_raw
        vendor = vendor_resolver.resolve(str(raw_supplier))
        vendor_id = vendor.vendor_id if vendor.state == "confirmed" else ""
        if not vendor_id:
            diagnostics.append(f"item:{pos}:supplier_unresolved")
        original_code = entry.get("code") or ""
        work = str(entry.get("work_description") or "")
        if source_has_code(original_code):
            code = dictionary_cost_code(original_code, code_index)
            if not code:
                if len(source_cost_code_items(original_code)) > 1:
                    # The project-specific amount is observed. Only its code /
                    # contract allocation is unknown, so let the allocator use
                    # the eligible same-project/supplier candidates. This does
                    # not fill missing amounts in a contract's own ledger.
                    diagnostics.append(f"item:{pos}:multiple_codes_without_item_amounts")
                elif native_instance:
                    from .cost_code_utils import explicit_cost_code
                    code = explicit_cost_code(source_cost_code_items(original_code)[0])
                    diagnostics.append(f"item:{pos}:source_code_outside_dictionary")
                else:
                    diagnostics.append(f"item:{pos}:code_unrecognized")
        else:
            code, _, _ = recognize_split_cost_code(original_code, work, code_index)
        details.append(
            FlowDetail(
                f"{channel}:{identity}:{item_id}",
                project_id,
                vendor_id,
                amount,
                code,
                work,
                source_supplier_name=raw_supplier if isinstance(raw_supplier, str) and vendor.state == "unmatched" else "",
            )
        )
    if total is not None and sum(item.amount_minor for item in details) != total:
        reasons.append("detail_total_mismatch")
    if not reasons:
        # Establish the relation only while all original items are present.
        # Generated leaves and manual amounts cannot supply missing siblings.
        groups = {}
        for item in details:
            key = (item.project_id, item.supplier_key or item.source_supplier_name, item.work_description)
            groups.setdefault(key, []).append(item)
        relations = {}
        relation_states = {}
        for key, items in groups.items():
            components = tuple((item.source_item_id, item.amount_minor) for item in items)
            if all(key) and any(base_invoice_component(item.source_item_id, key[2], components)
                                for item in items):
                relations.update((item.source_item_id, components) for item in items)
                relation_states.update((item.source_item_id, "bound") for item in items)
            elif len(items) > 1 and _declared_work_amounts(key[2], "contract", strict=False):
                changes = _declared_work_amounts(key[2], _CHANGE_AMOUNT_LABEL, strict=False)
                candidates = [item for item in items if item.amount_minor in changes]
                if candidates and (len(candidates) > 1 or len(set(changes)) > 1
                        or changes != _declared_work_amounts(key[2], _CHANGE_AMOUNT_LABEL)):
                    # Only actual candidate CO identities can conflict. No matching
                    # original item means these remain ordinary summary amounts.
                    relation_states.update((item.source_item_id, "mixed_unresolved") for item in items)
        details = [replace(item, invoice_components=relations.get(item.source_item_id, ()),
                           invoice_relation_state=relation_states.get(item.source_item_id, ""))
                   for item in details]
    return SourceFlowResult(
        (channel, identity),
        total,
        tuple(details),
        tuple(dict.fromkeys(reasons)),
        raw,
        raw_entries,
        tuple(diagnostics),
    )
