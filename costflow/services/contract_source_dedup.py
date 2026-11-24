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
    if not isinstance(scope, (list, tuple)) or not scope or any(not _text(item) for item in scope):
        return None
    project, vendor, date = (row.get(field) for field in ("project_id", "vendor_id", "date_utc"))
    if not project or not vendor or not date or any(type(row.get(field)) is not bool for field in ("awarded", "change_order")):
        return None
    if isinstance(project, str) and project.startswith("raw:") and row.get("source_project_lot"):
        project = (project, "explicit_source_lot", row["source_project_lot"])
    return (project, vendor, tuple(sorted({_text(item) for item in scope})), date,
            row["awarded"], row["change_order"])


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
        fingerprints = [_financial_fingerprint(by_identity[key]) for key in ordered]
        attachment_conflict = False
        for role in ("proposals", "contract_attachments"):
            attachments = [{item.get("file_token") for item in by_identity[key].get(role, ())
                            if item.get("file_token")} for key in ordered]
            nonempty = [value for value in attachments if value]
            if nonempty and any(value != nonempty[0] for value in nonempty):
                attachment_conflict = True
        complete = all(value is not None for value in fingerprints)
        consistent = complete and len(set(fingerprints)) == 1 and not attachment_conflict
        if not consistent:
            reason = ("different_attachment_sources" if attachment_conflict else
                      "financial_evidence_incomplete" if not complete else "contradictory_amount_or_details")
            for key in ordered:
                decisions[key] = SourceDuplicateDecision(key, "conflict", None, reason, False)
            continue
        canonical = ordered[0]
        for key in ordered:
            decisions[key] = SourceDuplicateDecision(
                key, "canonical" if key == canonical else "duplicate", canonical,
                "same_complete_business_and_financial_evidence",
                key == canonical and by_identity[key].get("eligible") is True and by_identity[key].get("awarded") is True,
            )
    return tuple(decisions[key] for key in sorted(decisions))
