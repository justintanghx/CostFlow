"""Source-bound contract eligibility and conserved flow allocation, without I/O.

Amounts are integer currency minor units. Callers resolve project and supplier
identities with the shared master-data resolvers before invoking this module.
The result is a replacement allocation set, never an additional cost source.
"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


def source_supplier_name_key(value: object) -> str:
    """Exact source label; punctuation and company suffixes are significant."""
    if not isinstance(value, str) or any(ord(ch) < 32 for ch in value.strip()):
        return ""
    key = " ".join(unicodedata.normalize("NFKC", value).casefold().split())
    if not any(ch.isalpha() for ch in key) or key in {
        "unknown", "n/a", "na", "none", "tbd", "pending", "unassigned",
        "not applicable", "not available", "not assigned", "unknown vendor",
        "unknown supplier", "select", "select vendor", "select supplier",
        "待定", "未知", "未指定",
    }:
        return ""
    return key


def money_minor(value: object) -> int:
    """Parse an observed USD amount without replacing blank/invalid values by zero."""
    if value is None or isinstance(value, bool) or not str(value).strip():
        raise ValueError("amount_missing_or_invalid")
    try:
        amount = Decimal(str(value).strip())
        if not amount.is_finite():
            raise ValueError("amount_not_finite")
        return int(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError("amount_invalid") from exc


@dataclass(frozen=True)
class ContractDetail:
    line_id: str
    project_id: str
    code: str
    amount_minor: int | None
    source_path: str
    description: str = ""


@dataclass(frozen=True)
class SourceContract:
    contract_id: str
    source_table: str
    source_record_id: str
    supplier_key: str
    total_minor: int | None
    awarded: bool
    projects: tuple[str, ...]
    codes: tuple[str, ...]
    details: tuple[ContractDetail, ...]
    details_complete: bool
    scope: str = ""
    signed_date: str = ""
    change_order: bool = False
    source_supplier_name: str = ""
    source_supplier_match_review: bool = False
    source_supplier_display_name: str = ""


@dataclass(frozen=True)
class ContractEligibility:
    contract: SourceContract
    reasons: tuple[str, ...]
    billing_part: str = ""

    @property
    def eligible(self) -> bool:
        return not self.reasons


def assess_contract(contract: SourceContract, dictionary: frozenset[str]) -> ContractEligibility:
    """Validate the whole contract before filtering it to any one project."""
    reasons = []
    if not contract.contract_id or not contract.source_table or not contract.source_record_id:
        reasons.append("source_identity_missing")
    if not contract.supplier_key and not source_supplier_name_key(contract.source_supplier_name):
        reasons.append("supplier_unresolved")
    if contract.awarded is not True:
        reasons.append("not_awarded")
    if type(contract.total_minor) is not int:
        reasons.append("contract_total_missing_or_invalid")
    if not contract.projects or any(not p for p in contract.projects):
        reasons.append("project_identity_missing")
    if not contract.codes or any(c not in dictionary for c in contract.codes):
        reasons.append("cost_code_missing_or_unknown")
    if contract.details_complete is not True or not contract.details:
        reasons.append("source_detail_structure_incomplete")
    identities = [line.line_id for line in contract.details]
    if any(not key for key in identities) or len(identities) != len(set(identities)):
        reasons.append("detail_identity_missing_or_duplicated")
    if any(not line.source_path for line in contract.details):
        reasons.append("detail_amount_source_missing")
    if any(not line.project_id or line.project_id not in contract.projects for line in contract.details):
        reasons.append("detail_project_missing_or_unexpected")
    if any(line.code not in dictionary or line.code not in contract.codes for line in contract.details):
        reasons.append("detail_code_missing_or_unexpected")
    if {line.project_id for line in contract.details} != set(contract.projects):
        reasons.append("source_projects_not_fully_allocated")
    if {line.code for line in contract.details} != set(contract.codes):
        reasons.append("source_codes_not_fully_allocated")
    if any(type(line.amount_minor) is not int for line in contract.details):
        reasons.append("detail_amount_missing_or_invalid")
    elif type(contract.total_minor) is int and sum(line.amount_minor for line in contract.details) != contract.total_minor:
        reasons.append("contract_detail_total_mismatch")
    return ContractEligibility(contract, tuple(dict.fromkeys(reasons)))


@dataclass(frozen=True)
class FlowDetail:
    """One original project/work/amount relation; never an old automatic split."""
    source_item_id: str
    project_id: str
    supplier_key: str
    amount_minor: int
    code: str = ""
    work_description: str = ""
    # A reference actually read from this source item, not inferred from money.
    source_contract_reference: tuple[str, str] | None = None
    # Complete original monetary siblings sharing one invoice, not current leaves.
    invoice_components: tuple[tuple[str, int], ...] = ()
    invoice_relation_state: str = ""
    source_supplier_name: str = ""
    code_protected: bool = False
    project_evidence: tuple[str, ...] = ()
    item_supplier: bool = False
    # The source selection is independent of the contract's billing scope.
    selected_code: bool = False
    original_code_description: str = ""
    original_price_minor: int | None = None
    price_basis: str = ""


def selected_expense_work(metadata, code):
    """Accept only a selection bound to this exact item and current expense."""
    work = (metadata or {}).get("source_work")
    if (code and isinstance(work, dict) and work.get("expense_code") == code
            and work.get("source_item_id") and work["source_item_id"] == metadata.get("source_item_id")):
        return work
    return {}


def effective_supplier_key(derived, allocation):
    """The latest supplier recognition supersedes automatic allocation history.

    An explicitly observed item supplier belongs to that detail alone. It must
    not inherit a different payee from the header, even if it is unresolved.
    """
    state = derived.get("recognized_vendor_state")
    current = str(derived.get("recognized_vendor_id") or "")
    if state == "user" or derived.get("vendor_is_manual"):
        return current
    metadata = allocation or {}
    work = metadata.get("source_work")
    if (isinstance(work, dict) and work.get("item_supplier") is True
            and work.get("source_item_id") and work["source_item_id"] == metadata.get("source_item_id")):
        return str(metadata.get("supplier_key") or "")
    if state:
        return current if state == "confirmed" else ""
    return current or str(metadata.get("supplier_key") or "")


@dataclass(frozen=True)
class FlowAllocation:
    source_item_id: str
    project_id: str
    code: str
    amount_minor: int
    contract_id: str = ""
    contract_line_ids: tuple[str, ...] = ()
    basis: str = "independent_no_eligible_contract"
    assumed_average: bool = False


def cent_shares(total: int, count: int) -> tuple[int, ...]:
    """Split signed minor units, assigning remainder cents in caller order."""
    if type(total) is not int or count < 1:
        raise ValueError("invalid_allocation_amount_or_count")
    quotient, remainder = divmod(abs(total), count)
    sign = -1 if total < 0 else 1
    return tuple(sign * (quotient + (index < remainder)) for index in range(count))


def _text(value: str) -> str:
    return " ".join(value.casefold().split())


def billing_part(text: str, *, scope=False) -> str:
    """A single explicit lot/unit, independent of parent cost consolidation."""
    from costflow.project_addresses import site_part

    if re.search(r"\b(?:not|without|except|exclud\w*)\b", text, re.I):
        return ""
    mentions = list(re.finditer(r"\b(?:unit|lot|apt|suite)\s*#?\s*(?=[a-z]?\d{1,6}[a-z]?\b)", text, re.I))
    if not mentions or (scope and text[:mentions[0].start()].strip()):
        return ""
    parts = set()
    for match in mentions:
        part, rest = site_part(text[match.start():])
        if not part or re.match(r"\s*(?:[-–—,&/+]|and|to)\s*(?:unit|lot|apt|suite)?\s*#?\s*\d", rest, re.I):
            return ""
        parts.add(part)
    # The parser retains Lot 4 Unit 2 as a hierarchy. The standalone Unit 2
    # also found by the scan is a suffix of that same mention.
    longest = max(parts, key=len)
    return longest if all(longest == p or longest.endswith(" " + p) for p in parts) else ""


def _work_mentions_scope(work: str, scope: str) -> bool:
    """Use explicit bounded scope words in original work, never vendor substrings."""
    if re.search(r"\b(?:not|without|except|exclud\w*)\b", work):
        return False
    words = re.findall(r"\w+", _text(scope))
    if not words or not any(any(char.isalpha() for char in word) for word in words):
        return False
    pattern = r"(?<!\w)" + r"\W+".join(re.escape(word) for word in words) + r"(?!\w)"
    return re.search(pattern, work) is not None


SOURCE_CONTRACT_REVIEW_BASES = frozenset({
    "source_contract_change_order_conflict",
    "source_contract_amount_conflict",
    "source_contract_source_item_review",
    "source_supplier_name_ambiguous",
})


def _declared_work_amounts(work: str, label: str, *, strict: bool = True) -> tuple[int, ...]:
    amounts = re.findall(
        rf"^[ \t]*(?:{label})[ \t]+amount[ \t]*:[ \t]*"
        r"(?:USD[ \t]*)?\$?[ \t]*(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)[ \t]*$",
        work, re.IGNORECASE | re.MULTILINE,
    )
    parsed = []
    for amount in amounts:
        try:
            parsed.append(money_minor(amount.replace(",", "")))
        except ValueError:
            if strict:
                return ()
    return tuple(parsed)


_CHANGE_AMOUNT_LABEL = r"CO[ \t]+contract|change[ \t-]+order(?:[ \t]+contract)?"


def base_invoice_component(source_item_id: str, work: str, components) -> bool:
    """Bind a base item to a complete original base/CO invoice relation.

    Complete original monetary items with the same scope and description may
    supply this relation. Their conservation is checked by the source adapter,
    not a free-text invoice total. A lone leaf or ambiguous CO identity cannot.
    """
    if (not isinstance(components, (tuple, list)) or len(components) < 2
            or any(not isinstance(item, (tuple, list)) or len(item) != 2
                   or not isinstance(item[0], str) or not item[0]
                   or type(item[1]) is not int or item[1] <= 0 for item in components)):
        return False
    items = dict(components)
    if len(items) != len(components) or source_item_id not in items:
        return False
    change = tuple(dict.fromkeys(_declared_work_amounts(work, _CHANGE_AMOUNT_LABEL)))
    base = _declared_work_amounts(work, "contract")
    return (len(change) == 1 and bool(base)
            and change[0] > 0
            and list(items.values()).count(change[0]) == 1
            and items[source_item_id] != change[0])


def _ordinary_contract_summary(work: str) -> bool:
    """Co-listed agreement totals do not identify the current item as a CO."""
    if (not _declared_work_amounts(work, "contract", strict=False)
            or not _declared_work_amounts(work, _CHANGE_AMOUNT_LABEL, strict=False)):
        return False
    for line in work.splitlines():
        if re.match(rf"^[ \t]*(?:{_CHANGE_AMOUNT_LABEL})[ \t]+amount[ \t]*:", line, re.IGNORECASE):
            continue
        # Background words must describe the CO itself, not its construction work.
        mention = re.search(r"\b(?:change[ \t-]+orders?|CO)\b", line, re.IGNORECASE)
        if mention:
            prefix, suffix = line[:mention.start()], line[mention.end():]
            if re.match(r"^[ \t]*(?:no|without|historical|previous(?:ly)?|prior|past)\b", prefix, re.IGNORECASE):
                continue
            if re.search(r"\b(?:includes?|including|covers?|covered)(?:[ \t]+(?:a|the|this|that))?[ \t]*$", prefix, re.IGNORECASE):
                continue
            suffix = re.sub(r"^[ \t]*(?:(?:#|no\.?[ \t]*)?\d[\w-]*)?[ \t]*:?[ \t]*", "", suffix, flags=re.IGNORECASE)
            if re.fullmatch(r"(?:none|(?:(?:is|was|already|previously|has been|had been)[ \t]+)?"
                            r"(?:included|covered|excluded)(?:[ \t]+(?:in|under|by|from)\b.*)?)[ \t.]*", suffix, re.IGNORECASE):
                continue
        if re.match(r"^[ \t]*(?:change[ \t-]+order|CO)\b", line, re.IGNORECASE):
            return False
        # A short trade caption may prefix the explicit title (e.g. Roofing CO 1012).
        if re.fullmatch(r"[ \t]*(?:[\w/&()]+[ \t]+){1,6}(?:[-:][ \t]*)?"
                        r"(?:change[ \t-]+order|CO)(?:[ \t]+(?:#|no\.?[ \t]*)?\d[\w-]*"
                        r"(?:[ \t]*[-:].*)?|[ \t]*:[ \t]*\S.*)?[ \t]*", line, re.IGNORECASE):
            return False
    return True


def _source_contract_conflict(work: str, contracts: tuple[SourceContract, ...], *,
                              source_item_id: str = "", invoice_components=(), invoice_relation_state="",
                              matched_details=()) -> str:
    """Review only a separately priced change, never ordinary progress payments.

    A generic change-order mention or invoice's declared base total is not a
    prerequisite for attribution. A separately priced CO remains local to its
    own source item unless an eligible agreement already represents that amount.
    """
    if base_invoice_component(source_item_id, work, invoice_components):
        return ""
    if not invoice_components and not invoice_relation_state and _ordinary_contract_summary(work):
        return ""
    declared = set(_declared_work_amounts(work, _CHANGE_AMOUNT_LABEL, strict=False))
    if not declared:
        return ""
    if not contracts:
        return "source_contract_change_order_conflict"
    for contract in contracts:
        represented = {contract.total_minor}
        lines = [line for contract_id, line in matched_details if contract_id == contract.contract_id]
        # Only the already-selected project/code scope can show an included CO.
        # An unrelated same-amount detail elsewhere in the agreement cannot.
        if lines and len({(line.project_id, line.code) for line in lines}) == 1:
            represented.add(sum(line.amount_minor for line in lines))
        # One agreement cannot supply another candidate's CO representation.
        # Keep this item independent rather than guess a contract by its amount.
        if not declared <= represented:
            return "source_contract_change_order_conflict"
    return ""


def source_supplier_candidates(project_id, name, assessments):
    key = source_supplier_name_key(name)
    if not key or not project_id:
        return (), False
    matches = tuple(a.contract for a in assessments if a.eligible
                    and key in {source_supplier_name_key(a.contract.source_supplier_name),
                                source_supplier_name_key(a.contract.source_supplier_display_name)}
                    and any(line.project_id == project_id for line in a.contract.details))
    ambiguous = (any(c.source_supplier_match_review for c in matches)
                 or len({c.supplier_key for c in matches if c.supplier_key}) > 1)
    return matches, ambiguous


def _milestone_scope_matches(work, scope):
    if _work_mentions_scope(work, scope):
        return True
    # A single trade can be written as a noun in a payment condition
    # and as a gerund in the agreement (e.g. roof / roofing).
    trade = re.fullmatch(r"([a-z]{4,})ing", _text(scope))
    return bool(trade and _work_mentions_scope(work, trade[1]))


def allocate_source_detail(
    detail: FlowDetail, eligible_contracts: tuple[ContractEligibility, ...], *, covered=None
) -> tuple[FlowAllocation, ...]:
    """Exact code, division, source evidence, then stable uncovered commitment.

    Prefer the existing standardized identity. Without one, require a unique
    exact source name and contract. Never approximate supplier names.
    """
    if type(detail.amount_minor) is not int or not detail.source_item_id:
        raise ValueError("flow_source_amount_or_identity_invalid")
    candidates = []
    contracts_by_id = {}
    source_keys = set()
    candidate_ids = set()
    for assessed in eligible_contracts:
        if not assessed.eligible:
            continue
        c = assessed.contract
        key = (c.source_table, c.source_record_id)
        if key in source_keys or c.contract_id in candidate_ids:
            raise ValueError("duplicate_candidate_source_or_contract_identity")
        source_keys.add(key)
        candidate_ids.add(c.contract_id)
    for assessed in eligible_contracts:
        c = assessed.contract
        if not assessed.eligible or not detail.project_id or not detail.supplier_key:
            continue
        if c.supplier_key != detail.supplier_key:
            continue
        project_lines = [line for line in c.details if line.project_id == detail.project_id]
        if not project_lines:
            continue
        if c.contract_id in contracts_by_id:
            raise ValueError("duplicate_candidate_contract_identity")
        contracts_by_id[c.contract_id] = c
        candidates.extend((c, line) for line in project_lines)
    source_name_match = False
    if not candidates and detail.project_id and not detail.supplier_key:
        matches, ambiguous = source_supplier_candidates(detail.project_id, detail.source_supplier_name, eligible_contracts)
        if ambiguous:
            return (FlowAllocation(detail.source_item_id, detail.project_id, detail.code,
                                   detail.amount_minor, basis="source_supplier_name_ambiguous"),)
        candidates = [(c, line) for c in matches for line in c.details if line.project_id == detail.project_id]
        source_name_match = bool(candidates)
    if detail.code_protected:
        candidates = [(c, line) for c, line in candidates if detail.code and line.code == detail.code]
    if detail.selected_code:
        from .contract_matching import _hier_match

        coverage = None if detail.original_code_description else _hier_match(
            {line.code for _, line in candidates}, detail.code)
        candidates = [(c, line) for c, line in candidates if coverage and line.code == coverage[1]]
    if detail.invoice_relation_state == "priced_milestone":
        work = _text(detail.work_description)
        selected = [(c, line) for c, line in candidates
                    if _milestone_scope_matches(work, c.scope) or _milestone_scope_matches(work, line.description)]
        if (len({(c.contract_id, line.code) for c, line in selected}) != 1
                or (detail.code and selected[0][1].code != detail.code)
                or (not detail.code_protected and re.search(r"\b(?:and|or)\b|[&+/]", work))):
            return (FlowAllocation(detail.source_item_id, detail.project_id, detail.code, detail.amount_minor,
                                   basis="source_contract_source_item_review"),)
        candidates = selected
    if not candidates:
        basis = ("source_project_unresolved" if not detail.project_id else
                 "source_supplier_unresolved" if not detail.supplier_key else
                 "independent_no_eligible_contract")
        return (FlowAllocation(detail.source_item_id, detail.project_id, detail.code,
                               detail.amount_minor, basis=basis),)

    basis = "unique_contract_single_code"
    exact = [(c, line) for c, line in candidates if detail.code and line.code == detail.code]
    if exact:
        candidates, basis = exact, "exact_cost_code"
    else:
        division = detail.code.split("-")[0] if detail.code else ""
        first_level = [(c, line) for c, line in candidates if division and line.code.split("-")[0] == division]
        if first_level:
            candidates, basis = first_level, "first_level_cost_code"
        else:
            basis = "same_project_supplier_candidates"

    if detail.source_contract_reference is not None:
        selected = [(c, line) for c, line in candidates
                    if (c.source_table, c.source_record_id) == detail.source_contract_reference]
        if selected:
            candidates, basis = selected, "original_contract_reference"
        else:
            # An explicit source reference that conflicts with the code-derived
            # candidates needs review; it must not become an arbitrary average.
            return (FlowAllocation(detail.source_item_id, detail.project_id, detail.code,
                                   detail.amount_minor, basis="source_reference_conflict"),)
    work = _text(detail.work_description)
    if work:
        selected = [(c, line) for c, line in candidates
                    if _work_mentions_scope(work, c.scope)
                    or _work_mentions_scope(work, line.description)]
        if (_declared_work_amounts(detail.work_description, _CHANGE_AMOUNT_LABEL, strict=False)
                and not base_invoice_component(detail.source_item_id, detail.work_description, detail.invoice_components)
                and (detail.invoice_components or detail.invoice_relation_state
                     or not _ordinary_contract_summary(detail.work_description))):
            by_agreement = defaultdict(list)
            for contract, line in selected:
                by_agreement[contract.contract_id].append((contract, line))
            selected = []
            # Resolve one named detail within each agreement, never use one
            # agreement's evidence to pick or eliminate another by amount.
            for lines in by_agreement.values():
                described = [(c, line) for c, line in lines if _work_mentions_scope(work, line.description)]
                selected.extend(described if len(described) == 1 else lines)
        if selected:
            candidates, basis = selected, "original_work_description"

    if detail.source_contract_reference is None and len({c.contract_id for c, _ in candidates}) > 1:
        # Some parent projects share an accounting identity across units. A
        # priced invoice for one unit must not spend a sibling's balance.
        parts = {a.contract.contract_id: a.billing_part for a in eligible_contracts if a.eligible and a.billing_part}
        labels = {parts[c.contract_id] for c, _ in candidates if c.contract_id in parts}
        if len(labels) > 1 and (part := billing_part(detail.work_description)):
            matching = [(c, line) for c, line in candidates if parts.get(c.contract_id) == part]
            if len({(c.contract_id, line.code) for c, line in matching}) != 1:
                return (FlowAllocation(detail.source_item_id, detail.project_id, detail.code, detail.amount_minor,
                                       basis="source_contract_source_item_review"),)
            candidates, basis = matching, "original_work_description"

    conflict = _source_contract_conflict(detail.work_description, tuple(
        {contract.contract_id: contract for contract, _line in candidates}.values()),
        source_item_id=detail.source_item_id, invoice_components=detail.invoice_components,
        invoice_relation_state=detail.invoice_relation_state,
        matched_details=tuple((contract.contract_id, line) for contract, line in candidates))
    if conflict:
        return (FlowAllocation(detail.source_item_id, detail.project_id, detail.code,
                               detail.amount_minor, basis=conflict),)

    # An invoice for a specific stage is not a draw against every trade
    # performed by this supplier. A balance cannot identify its cost code.
    if (not detail.code and basis == "same_project_supplier_candidates"
            and len({line.code for _, line in candidates}) > 1
            and re.search(r"\b(?:contract amount|invoice (?:amount|number)|progress payment|"
                          r"(?:start|completion|signing) of|after (?:delivery|installation|completion)|"
                          r"(?:first|final|\d+(?:st|nd|rd|th)) (?:draw|payment))\b", work)):
        return (FlowAllocation(detail.source_item_id, detail.project_id, "", detail.amount_minor,
                               basis="source_contract_source_item_review"),)

    by_contract = defaultdict(lambda: defaultdict(list))
    committed = defaultdict(int)
    for c, line in candidates:
        by_contract[c.contract_id][line.code].append(line.line_id)
        committed[c.contract_id, line.code] += line.amount_minor
    if source_name_match:
        basis = "exact_source_supplier_name"
    elif detail.invoice_relation_state == "priced_milestone":
        basis = "original_work_description"
    output = []
    targets = sorted(committed)
    balances = covered if covered is not None else {}
    remaining = detail.amount_minor
    for index, (contract_id, code) in enumerate(targets):
        paid = balances.get((detail.project_id, contract_id, code), 0)
        if index == len(targets) - 1:
            amount = remaining
        elif remaining >= 0:
            amount = min(remaining, max(0, committed[contract_id, code] - paid))
        else:
            amount = -min(-remaining, max(0, paid))
        if amount or (detail.amount_minor == 0 and index == 0):
            output.append(FlowAllocation(
                detail.source_item_id, detail.project_id, code, amount, contract_id,
                tuple(sorted(by_contract[contract_id][code])),
                "remaining_contract_amount:" + basis if len(targets) > 1 else basis,
            ))
        remaining -= amount
        if remaining == 0:
            break
    if sum(row.amount_minor for row in output) != detail.amount_minor:
        raise AssertionError("flow_detail_amount_not_conserved")
    return tuple(output)


def allocate_original_flow(
    total_minor: int,
    details: tuple[FlowDetail, ...],
    eligible_contracts: tuple[ContractEligibility, ...],
    *,
    covered=None,
) -> tuple[FlowAllocation, ...]:
    """Replace automatic allocations only after original amount closure is proven.

    Caller must preserve protected manual allocation groups and resolve missing
    project amounts before invoking this function; no guessed cross-project split.
    """
    if type(total_minor) is not int or not details:
        raise ValueError("flow_total_or_details_missing")
    if len({item.source_item_id for item in details}) != len(details):
        raise ValueError("duplicate_flow_source_item_identity")
    if any(type(item.amount_minor) is not int for item in details):
        raise ValueError("flow_detail_amount_invalid")
    if sum(item.amount_minor for item in details) != total_minor:
        raise ValueError("original_flow_detail_total_mismatch")
    return allocate_flow_scope({0: details}, eligible_contracts, covered=covered)[0]


def contract_supplier_pools(eligible_contracts):
    """Index one validated contract scope for both projection and reattribution."""
    by_supplier, by_name = defaultdict(list), defaultdict(list)
    source_ids, contract_ids = set(), set()
    for assessment in eligible_contracts:
        if not assessment.eligible:
            continue
        contract = assessment.contract
        identity = contract.source_table, contract.source_record_id
        if identity in source_ids or contract.contract_id in contract_ids:
            raise ValueError("duplicate_candidate_source_or_contract_identity")
        source_ids.add(identity)
        contract_ids.add(contract.contract_id)
        names = {source_supplier_name_key(name) for name in
                 (contract.source_supplier_name, contract.source_supplier_display_name) if name}
        for project_id in {line.project_id for line in contract.details}:
            if contract.supplier_key:
                by_supplier[project_id, contract.supplier_key].append(assessment)
            for name in names:
                by_name[project_id, name].append(assessment)

    def candidates(project_id, supplier_key, observed_name):
        if supplier_key:
            return by_supplier.get((project_id, supplier_key), ())
        return by_name.get((project_id, source_supplier_name_key(observed_name)), ())

    return candidates


def allocate_flow_scope(flows, eligible_contracts, *, covered=None, nonbilling=frozenset()):
    """Reserve explicit items across all parents before spending their common balances."""
    balances = defaultdict(int, covered or {})
    selected = defaultdict(list)
    deferred = []
    candidates = contract_supplier_pools(eligible_contracts)

    def reserve(key, rows):
        selected[key].extend(rows)
        for row in rows:
            if row.contract_id and (key, row.source_item_id) not in nonbilling:
                balances[row.project_id, row.contract_id, row.code] += row.amount_minor

    for key in sorted(flows):
        details = flows[key]
        if len({item.source_item_id for item in details}) != len(details):
            raise ValueError("duplicate_flow_source_item_identity")
        for detail in sorted(details, key=lambda item: item.source_item_id):
            pool = candidates(detail.project_id, detail.supplier_key, detail.source_supplier_name)
            rows = allocate_source_detail(detail, pool)
            if rows[0].basis.startswith("remaining_contract_amount:"):
                deferred.append((key, detail, pool))
            else:
                reserve(key, rows)
    for key, detail, pool in deferred:
        reserve(key, allocate_source_detail(detail, pool, covered=balances))
    for key, details in flows.items():
        expected = {(d.project_id, d.source_item_id): d.amount_minor for d in details}
        actual = defaultdict(int)
        for row in selected[key]:
            actual[row.project_id, row.source_item_id] += row.amount_minor
        if actual != expected:
            raise AssertionError("flow_project_amount_not_conserved")
    return {key: tuple(sorted(rows, key=lambda row: row.source_item_id)) for key, rows in selected.items()}
