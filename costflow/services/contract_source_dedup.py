"""Deterministic duplicate classification for a complete mapped source capture.

Every source identity remains addressable for later updates. Duplicate rows are
retained in the ledger; only the canonical consistent source contributes cost.
Conflicting business-key groups require source review and never sum all amounts.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .contract_source_allocation import money_minor, source_supplier_name_key


@dataclass(frozen=True)
class SourceDuplicateDecision:
    source_identity: tuple[str, ...]
    state: str
    canonical_source_identity: tuple[str, ...] | None
    reason: str
    cost_eligible: bool


def _text(value: object) -> str:
    return " ".join(str(value or "").casefold().split())


def _business_key(row: Mapping) -> tuple | None:
    scope = row.get("scope")
    if isinstance(scope, str):
        scope = [scope]
    if not isinstance(scope, (list, tuple)) or any(not _text(item) for item in scope):
        return None
    projects = tuple(sorted({p["project_id"] for p in row.get("projects", ()) if p.get("project_id")}))
    if not projects and row.get("project_id"):
        projects = (row["project_id"],)
    source = row.get("source_supplier") or {}
    supplier = ("id", row["vendor_id"]) if row.get("vendor_id") else ("name", source_supplier_name_key(source.get("name")))
    codes = tuple(sorted(set(row.get("codes", ()))))
    if (not projects or not supplier[1] or not (scope or codes) or row.get("awarded") is not True
            or (supplier[0] == "name" and source.get("match_review"))):
        return None
    try:
        total = money_minor(row.get("amount"))
    except ValueError:
        return None
    key = projects, supplier, tuple(sorted({_text(item) for item in scope})), codes, total
    # Multiple physical lots can use one accounting parent. Their contracts
    # still have distinct source scopes even with identical prices and trades.
    parts = tuple(row.get("source_site_parts") or ())
    return (*key, parts) if parts else key


def _financial_fingerprint(row: Mapping) -> tuple | None:
    if row.get("amount") is None or not row.get("codes") or not row.get("details"):
        return None
    try:
        amount = Decimal(str(row["amount"]))
        details = tuple(sorted((str(item["project_id"]), str(item["code"]), Decimal(str(item["amount"])))
                               for item in row["details"]))
    except (InvalidOperation, KeyError, TypeError, ValueError):
        return None
    if not amount.is_finite() or any(not item[2].is_finite() for item in details):
        return None
    if sum(item[2] for item in details) != amount:
        return None
    return amount, tuple(sorted(row["codes"])), details


def classify_source_duplicates(rows: Sequence[Mapping]) -> tuple[SourceDuplicateDecision, ...]:
    by_identity = {}
    groups = defaultdict(list)
    decisions = {}
    for row in rows:
        identity = tuple(row.get("source_identity") or ())
        if not identity or any(not isinstance(value, str) or not value for value in identity):
            raise ValueError("source_identity_missing")
        if identity in by_identity:
            raise ValueError("duplicate_source_identity_in_capture")
        by_identity[identity] = row
        key = _business_key(row)
        if key is None:
            decisions[identity] = SourceDuplicateDecision(identity, "independent", identity,
                                                          "business_identity_incomplete", row.get("eligible") is True and row.get("awarded") is True)
        else:
            groups[key].append(identity)
    for identities in groups.values():
        ordered = sorted(identities)
        if len(ordered) == 1:
            key = ordered[0]
            decisions[key] = SourceDuplicateDecision(key, "independent", key,
                                                     "no_business_duplicate", by_identity[key].get("eligible") is True and by_identity[key].get("awarded") is True)
            continue
        fingerprints = {key: _financial_fingerprint(by_identity[key]) for key in ordered}
        complete_rows = [key for key in ordered if fingerprints[key] is not None]
        complete = bool(complete_rows)
        consistent = complete and len({fingerprints[key] for key in complete_rows}) == 1
        if not consistent:
            reason = "financial_evidence_incomplete" if not complete else "contradictory_amount_or_details"
            for key in ordered:
                decisions[key] = SourceDuplicateDecision(key, "conflict", None, reason, False)
            continue
        canonical = next((key for key in complete_rows if by_identity[key].get("eligible") is True), complete_rows[0])
        for key in ordered:
            decisions[key] = SourceDuplicateDecision(
                key, "canonical" if key == canonical else "duplicate", canonical,
                "same_complete_business_and_financial_evidence",
                key == canonical and by_identity[key].get("eligible") is True and by_identity[key].get("awarded") is True,
            )
    return tuple(decisions[key] for key in sorted(decisions))
