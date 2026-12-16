"""Recipient-level ledger reconciliation shared by local preview and the API.

This module never writes costs, guesses a split allocation, or resolves an
ambiguous payment by ordering. Source payments and authoritative leaf identities
remain separate from the comparison groups shown to the user.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field, replace
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from typing import Any

from .financial_ledger_limits import check_ledger_rows

RULE_VERSION = "financial-ledger.v2"
CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def comparison_content_hash(rows):
    fields = ("row_kind", "row_id", "status", "ledger_amount", "flow_amount", "line_refs", "project_names", "reason")
    values = [{key: row.get(key) for key in fields} for row in rows]
    for row in values:
        row["line_refs"] = sorted(row.get("line_refs") or (), key=lambda item: item["line_id"])
    values.sort(key=lambda row: (row["row_kind"], row["row_id"]))
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), default=str).encode()).hexdigest()


MATCHED = "matched"
MISMATCH = "amount_mismatch"
EXCLUDED = "originally_excluded"
UNKNOWN_FLOW = "flow_not_found"
NO_NUMBER = "no_flow_number"
OTHER_PROJECT = "other_project"
MISSING_PAYMENT = "payment_not_found"
PENDING = "pending_confirmation"
NEW_COST_STATUSES = frozenset({UNKNOWN_FLOW, NO_NUMBER, OTHER_PROJECT})
MAX_COMPARISON_LINKS = 100_000


def money(value: Any) -> Decimal:
    """Parse a saved currency value, rejecting blanks/errors instead of zeroing."""
    if value is None or isinstance(value, bool):
        raise ValueError("amount is missing or invalid")
    text = str(value).strip().replace(",", "").replace("$", "")
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    try:
        amount = Decimal(text)
        if not amount.is_finite():
            raise ValueError("amount must be finite")
        return amount.quantize(CENT)
    except InvalidOperation as exc:
        raise ValueError("amount is not a saved number") from exc


def identifier(value: Any, *, number_format: str = "") -> str:
    """Preserve text identifiers and numeric Excel leading-zero display formats."""
    if value is None:
        return ""
    if isinstance(value, bool):
        raise ValueError("boolean is not an identifier")
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value))
        if not number.is_finite() or number != number.to_integral_value():
            raise ValueError("identifier must be integral")
        text = format(number, "f").split(".")[0]
        if len(text.lstrip("-")) > 15:
            raise ValueError("numeric Excel identifier exceeds reliable precision")
        if re.fullmatch(r"0+", number_format):
            text = text.zfill(len(number_format))
        return text
    return str(value).strip()


def normalize_payee(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(text.split())


def recipient_key(name: str, vendor_id: str = "", aliases=None) -> str:
    if vendor_id:
        return "vendor:" + str(vendor_id)
    normalized = normalize_payee(name)
    resolved = (aliases or {}).get(normalized)
    return "vendor:" + str(resolved) if resolved else "name:" + normalized


@dataclass(frozen=True, slots=True)
class PaymentLine:
    line_id: str
    sheet: str
    row_number: int
    raw_amount: str
    flow_no: str = ""
    payee: str = ""
    payment_date: str = ""
    ledger_type: str = ""
    category: str = ""
    category2: str = ""
    bank_card: str = ""
    other: str = ""
    other2: str = ""
    raw_cost_code: str = ""
    vendor_id: str = ""
    raw_values: dict[str, Any] = field(default_factory=dict)
    issues: tuple[str, ...] = ()

    @property
    def cost(self) -> Decimal:
        return -money(self.raw_amount)

    @property
    def is_ramp(self) -> bool:
        return "ramp" in self.ledger_type.casefold()

    def content_signature(self) -> str:
        # A comparison aid, never a transaction identity. Equal payments are
        # intentionally retained and ambiguous prior identities require review.
        values = asdict(self)
        for key in ("line_id", "sheet", "row_number", "issues"):
            values.pop(key)
        return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class FlowGroup:
    group_id: str
    project_id: str
    project_name: str
    source_key: str
    flow_no: str
    payee: str
    vendor_id: str
    leaf_ids: tuple[str, ...]
    record_keys: tuple[str, ...]
    amount: Decimal
    included: bool | None
    record_project_ids: tuple[str, ...] = ()
    shared_record: bool = False


def ledger_group_content_hash(groups, *, include_dynamic=True):
    values = [asdict(group) for group in sorted(groups, key=lambda group: group.group_id)]
    for value in values:
        if not value.get("shared_record"):
            value.pop("shared_record", None)
    if not include_dynamic:
        for value in values:
            value.pop("included")
    return hashlib.sha256(json.dumps(
        values, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str,
    ).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Comparison:
    status: str
    line_ids: tuple[str, ...]
    group_ids: tuple[str, ...] = ()
    leaf_ids: tuple[str, ...] = ()
    ledger_amount: Decimal = ZERO
    flow_amount: Decimal | None = None
    candidate_ids: tuple[str, ...] = ()
    project_names: tuple[str, ...] = ()
    reason: str = ""

    @property
    def difference(self) -> Decimal | None:
        return None if self.flow_amount is None else self.ledger_amount - self.flow_amount


def flow_recipient_aliases(rows):
    candidates = defaultdict(set)
    for row in rows:
        vendor_id = str(row.get("recognized_vendor_id") or row.get("vendor_id") or "")
        if not vendor_id:
            continue
        for field_key in ("recognized_vendor_name", "vendor_name", "payee", "_source_payee"):
            name = normalize_payee(row.get(field_key))
            if name:
                candidates[name].add(vendor_id)
    return {name: next(iter(ids)) for name, ids in candidates.items() if len(ids) == 1}


def group_flow_leaves(rows, *, aliases=None) -> tuple[FlowGroup, ...]:
    """Consume actual persisted leaf DTOs; reject contradictory duplicate leaves."""
    seen = {}
    grouped = defaultdict(list)
    record_projects = defaultdict(set)
    for row in rows:
        if row.get("is_group") or row.get("is_off_process") or row.get("is_leaf") is False:
            continue
        if str(row.get("row_kind") or "detail") not in {"detail", "flow_detail"}:
            continue
        leaf = str(row.get("row_id") or row.get("row_key") or "")
        source = str(row.get("source_key") or "")
        record = str(row.get("record_key") or "")
        project = str(row.get("recognized_project_id") or row.get("project_id") or "")
        if not all((leaf, source, record)):
            raise ValueError("complete authoritative leaf identity is required")
        identity = (source, record, leaf)
        if identity in seen:
            if seen[identity] != row:
                raise ValueError("conflicting duplicate authoritative leaf")
            continue
        seen[identity] = row
        record_projects[(source, record)].update(
            {project, *(str(value) for value in row.get("project_ids", ()) if value)}
        )
        flow_no = identifier(row.get("request_no"))
        if row.get("vendor_schema_version") in ("vendor_names.v8", "vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16") or row.get("vendor_recognition_schema_version") in ("vendor_names.v8", "vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16"):
            payee = str(row.get("recognized_vendor_name") or "")
        else:
            payee = str(row.get("recognized_vendor_name") or row.get("payee") or "")
        vendor_id = str(row.get("recognized_vendor_id") or row.get("vendor_id") or "")
        key = (project, source, record if source == "ramp" or not flow_no else flow_no,
               recipient_key(payee, vendor_id, aliases))
        grouped[key].append((row, leaf, record, flow_no, payee, vendor_id))
    result = []
    for key, members in grouped.items():
        first = members[0]
        flags = {str(item[0].get("include_in_dynamic") or "").casefold() for item in members}
        included_values = {True if flag in {"yes", "true", "1", "是"}
                           else False if flag in {"no", "false", "0", "否"} else None
                           for flag in flags}
        result.append(FlowGroup(
            group_id=hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest(),
            project_id=key[0], project_name=str(first[0].get("recognized_project_name") or key[0]),
            source_key=key[1], flow_no=first[3], payee=first[4], vendor_id=first[5],
            leaf_ids=tuple(item[1] for item in members),
            record_keys=tuple(sorted({item[2] for item in members})),
            amount=sum((money(item[0].get("split_amount")) for item in members), ZERO),
            included=next(iter(included_values)) if len(included_values) == 1 else None,
            record_project_ids=tuple(sorted(set().union(*(
                record_projects[(key[1], item[2])] for item in members
            )))),
            shared_record=any(item[0].get("shared_record", False) for item in members),
        ))
    return tuple(result)


def _compare_group(lines, group, project_id):
    amount = sum((line.cost for line in lines), ZERO)
    result = Comparison(
        status=MATCHED, line_ids=tuple(line.line_id for line in lines),
        group_ids=(group.group_id,), leaf_ids=group.leaf_ids,
        ledger_amount=amount, flow_amount=group.amount,
    )
    if group.project_id != project_id:
        if not group.project_id:
            return replace(result, status=PENDING, reason="project_assignment_unknown")
        return replace(result, status=OTHER_PROJECT, leaf_ids=(), project_names=(group.project_name,))
    if group.included is None:
        return replace(result, status=PENDING, reason="dynamic_membership_unknown")
    if not group.included:
        if group.shared_record or set(group.record_project_ids) - {project_id}:
            return replace(result, status=PENDING, reason="dynamic_change_affects_other_projects")
        return replace(result, status=EXCLUDED)
    return replace(result, status=MATCHED if amount == group.amount else MISMATCH)


def compare_ledger(lines, groups, *, project_id, complete, aliases=None, decisions=None):
    """Return one result per payment group plus unmatched current-project groups.

    Fuzzy names rank review candidates. Only unique, unopposed normalized-name
    and amount matches are automatic; user decisions bind stable group IDs.
    """
    lines, groups = tuple(lines), tuple(groups)
    if len({line.line_id for line in lines}) != len(lines):
        raise ValueError("duplicate ledger line identity")
    decisions = decisions or {}
    by_id = {group.group_id: group for group in groups}
    by_no = defaultdict(list)
    ramp_by_amount = defaultdict(list)
    for group in groups:
        if group.flow_no:
            by_no[group.flow_no].append(group)
        if group.source_key == "ramp":
            ramp_by_amount[group.amount].append(group)
    batches = defaultdict(list)
    for line in lines:
        key = ("ramp", line.line_id) if line.is_ramp else (
            "number", line.flow_no, recipient_key(line.payee, line.vendor_id, aliases)
        ) if line.flow_no else ("blank", line.line_id)
        batches[key].append(line)
    results = []
    candidate_links = 0

    def pending_candidates(base, candidates, reason, *, rank_payee=None):
        nonlocal candidate_links
        candidate_links += len(candidates)
        if candidate_links > MAX_COMPARISON_LINKS:
            raise ValueError("Too many ambiguous ledger matches; narrow the import or confirm recipient identities.")
        if rank_payee is not None:
            candidates = sorted(candidates, key=lambda group: SequenceMatcher(
                None, normalize_payee(rank_payee), normalize_payee(group.payee)
            ).ratio(), reverse=True)
        return replace(base, candidate_ids=tuple(group.group_id for group in candidates), reason=reason)

    for key, members in batches.items():
        first = members[0]
        try:
            amount = sum((line.cost for line in members), ZERO)
        except ValueError:
            results.append(Comparison(PENDING, tuple(line.line_id for line in members), reason="invalid_amount"))
            continue
        base = Comparison(PENDING, tuple(line.line_id for line in members), ledger_amount=amount)
        if any(line.issues for line in members):
            results.append(replace(base, reason="source_values_require_review"))
            continue
        if first.is_ramp:
            selected = decisions.get(first.line_id)
            if selected == "no_match":
                results.append(replace(base, status=UNKNOWN_FLOW if complete else PENDING,
                                       reason="confirmed_no_ramp_match" if complete else "scope_incomplete"))
                continue
            if selected:
                group = by_id.get(selected)
                if group is None or group.source_key != "ramp":
                    results.append(replace(base, reason="selected_candidate_is_stale"))
                else:
                    results.append(_compare_group(members, group, project_id))
                continue
            candidates = ramp_by_amount.get(amount, [])
            exact = [group for group in candidates
                     if normalize_payee(first.payee) and recipient_key(first.payee, first.vendor_id, aliases)
                     == recipient_key(group.payee, group.vendor_id, aliases)]
            local = [group for group in exact if group.project_id == project_id]
            exact = local or exact
            if complete and len(exact) == 1:
                results.append(_compare_group(members, exact[0], project_id))
            else:
                # Suggestions are not evidence of financial identity.
                results.append(pending_candidates(base, candidates,
                    "ramp_match_requires_confirmation" if complete else "scope_incomplete", rank_payee=first.payee))
            continue
        if not first.flow_no:
            results.append(replace(base, status=NO_NUMBER))
            continue
        candidates = by_no.get(first.flow_no, [])
        local = [group for group in candidates if group.project_id == project_id]
        exact = [group for group in local if normalize_payee(first.payee)
                 and recipient_key(group.payee, group.vendor_id, aliases) == key[2]]
        if not complete:
            results.append(replace(base, reason="scope_incomplete"))
        elif len(exact) == 1:
            results.append(_compare_group(members, exact[0], project_id))
        elif local:
            results.append(pending_candidates(base, local, "recipient_or_source_ambiguous"))
        elif any(not group.project_id for group in candidates):
            results.append(replace(base, status=PENDING, reason="project_assignment_unknown"))
        elif candidates:
            foreign = [group for group in candidates if normalize_payee(first.payee)
                       and recipient_key(group.payee, group.vendor_id, aliases) == key[2]]
            if len(foreign) == 1:
                results.append(_compare_group(members, foreign[0], project_id))
            else:
                results.append(pending_candidates(base, candidates, "recipient_or_source_ambiguous"))
        else:
            results.append(replace(base, status=UNKNOWN_FLOW))
    claims = Counter(group_id for item in results for group_id in item.group_ids)
    results = [replace(item, status=PENDING, candidate_ids=item.group_ids,
                       group_ids=(), leaf_ids=(), reason="candidate_claimed_by_multiple_payments")
               if any(claims[group_id] > 1 for group_id in item.group_ids) else item
               for item in results]
    referenced = {group_id for item in results for group_id in (*item.group_ids, *item.candidate_ids)}
    if complete:
        for group in groups:
            if group.project_id == project_id and group.included and group.group_id not in referenced:
                results.append(Comparison(MISSING_PAYMENT, (), (group.group_id,), group.leaf_ids,
                                          flow_amount=group.amount))
    reference_count = 0
    for item in results:
        target_count = len(item.leaf_ids) + sum(len(by_id[key].leaf_ids) for key in item.candidate_ids)
        if item.status in NEW_COST_STATUSES:
            target_count += len(item.line_ids)
        reference_count += max(1, len(item.line_ids)) * target_count
        if reference_count > MAX_COMPARISON_LINKS:
            raise ValueError("Too many ledger row references; narrow the import or confirm recipient identities.")
    return tuple(results)


def persisted_comparison_display(data, *, language="zh"):
    if not data or not data.get("status"):
        return "", ""
    item = Comparison(
        status=data["status"], line_ids=(),
        ledger_amount=money(data.get("ledger_amount") or "0"),
        flow_amount=None if data.get("flow_amount") is None else money(data["flow_amount"]),
        project_names=tuple(data.get("project_names") or ()),
    )
    text = comparison_text(item, language=language)
    references = [f"{ref.get('sheet', '')} / {ref.get('row_number', '')}"
                  for ref in data.get("line_refs") or ()]
    tooltip = text
    if data.get("reason") == "existing_cost_requires_review":
        tooltip += ("\nAn existing off-process cost overlaps this flow; review the cost before accounting again."
                    if language == "en" else "\n已有无流程成本与该流程重合，请先核对该成本，再进行成本核算。")
    if data.get("reason") == "selected_candidate_is_stale":
        tooltip += ("\nFlow or recipient data changed. Confirm the previous manual Ramp match again."
                    if language == "en" else "\n流程或收款信息已变化，请重新确认之前的 Ramp 人工匹配。")
    if references:
        tooltip += "\n" + ("Ledger rows: " if language == "en" else "流水行：") + "; ".join(references)
    if item.difference is not None:
        tooltip += ("\nDifference (ledger - flow): " if language == "en" else "\n差异（流水－流程）：") + f"{item.difference:,.2f}"
    return text, tooltip


def comparison_text(item: Comparison, *, language="zh") -> str:
    if language == "en":
        labels = {MATCHED: "Flow and ledger amounts match", MISMATCH: "Flow and ledger amounts differ",
                  EXCLUDED: "This flow was previously excluded from dynamic cost",
                  UNKNOWN_FLOW: "Ledger flow number not found in flows", NO_NUMBER: "Ledger has no flow number",
                  OTHER_PROJECT: "Ledger flow belongs to another project", MISSING_PAYMENT: "Flow has no ledger payment",
                  PENDING: "Match requires confirmation"}
    else:
        labels = {MATCHED: "流程与流水金额一致", MISMATCH: "流程与流水金额不一致",
                  EXCLUDED: "该流水对应流程原本不计入动态成本", UNKNOWN_FLOW: "流程号查找不到流水",
                  NO_NUMBER: "没有流程号流水", OTHER_PROJECT: "流程号不属于本项目流水",
                  MISSING_PAYMENT: "流水中查找不到流程", PENDING: "待确认匹配"}
    text = labels[item.status]
    if item.status == MISMATCH or (item.status == EXCLUDED and item.difference):
        text += (f", flow {item.flow_amount:,.2f}, ledger {item.ledger_amount:,.2f}" if language == "en"
                 else f"，流程金额为{item.flow_amount:,.2f}，流水金额为{item.ledger_amount:,.2f}")
    if item.status == OTHER_PROJECT and item.project_names:
        text += (": " if language == "en" else "，该流程号属于") + "、".join(item.project_names)
        if language != "en":
            text += "项目"
    return text


@dataclass(frozen=True, slots=True)
class LedgerMerge:
    effective: tuple[PaymentLine, ...]
    retired_line_ids: tuple[str, ...]
    unresolved: dict[str, tuple[str, ...]]


def prior_line_candidates(incoming, previous):
    """Propose old identities for explicit review; signatures never deduplicate."""
    signatures, payment_keys = defaultdict(list), defaultdict(list)

    def payment_key(line):
        return (line.payment_date, line.flow_no, recipient_key(line.payee, line.vendor_id),
                line.ledger_type.casefold(), line.bank_card)

    for line in previous:
        signatures[line.content_signature()].append(line.line_id)
        if line.payment_date:
            payment_keys[payment_key(line)].append(line.line_id)
    result, count = {}, 0
    for line in incoming:
        candidates = signatures[line.content_signature()] or payment_keys[payment_key(line)]
        count += len(candidates)
        if count > MAX_COMPARISON_LINKS:
            raise ValueError("Too many ambiguous prior payment references; narrow the ledger import")
        result[line.line_id] = tuple(candidates)
    return result


def merge_ledger_lines(incoming, previous, *, mode, links=None):
    """Merge only user-confirmed prior identities; retain legitimate duplicates.

    links maps each ambiguous incoming line to an old line ID or the explicit
    value 'new'. Unmentioned old lines survive partial imports. A full import
    reports retired identities for the transactional manual-preservation policy.
    """
    if mode not in {"complete", "partial"}:
        raise ValueError("choose complete or partial ledger import")
    incoming, previous = tuple(incoming), tuple(previous)
    check_ledger_rows(max(len(incoming), len(previous)))
    previous_by_id = {line.line_id: line for line in previous}
    if len(previous_by_id) != len(previous) or len({line.line_id for line in incoming}) != len(incoming):
        raise ValueError("duplicate ledger line identity")
    links = links or {}
    if set(links) - {line.line_id for line in incoming}:
        raise ValueError("prior link references a missing incoming line")
    proposals = prior_line_candidates((line for line in incoming if links.get(line.line_id) is None), previous)
    chosen, unresolved, replacements = set(), {}, []
    for line in incoming:
        target = links.get(line.line_id)
        if target is None and proposals[line.line_id]:
            unresolved[line.line_id] = proposals[line.line_id]
            continue
        if target not in (None, "new"):
            if target not in previous_by_id:
                raise ValueError("prior ledger identity is stale")
            if target in chosen:
                raise ValueError("two incoming payments cannot replace the same prior payment")
            chosen.add(target)
            replacements.append(replace(line, line_id=target))
        else:
            if line.line_id in previous_by_id:
                raise ValueError("new payment identity collides with prior payment")
            replacements.append(line)
    if unresolved:
        # Partial output must never be accidentally accepted as a complete batch.
        return LedgerMerge((), (), unresolved)
    unmentioned = tuple(line for line in previous if line.line_id not in chosen)
    check_ledger_rows(len(replacements) + (len(unmentioned) if mode == "partial" else 0))
    return LedgerMerge(
        (*unmentioned, *replacements) if mode == "partial" else tuple(replacements),
        tuple(line.line_id for line in unmentioned) if mode == "complete" else (),
        {},
    )
