"""Source-preserving payment overrides and explicit reimport conflict review."""
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from decimal import Decimal

from .financial_ledger import LedgerMerge, PaymentLine, merge_ledger_lines, money
from .financial_ledger_limits import check_ledger_fields, check_ledger_rows

EDITABLE = frozenset({"raw_amount", "flow_no", "payee", "payment_date", "ledger_type", "category",
    "category2", "bank_card", "other", "other2", "raw_cost_code"})


@dataclass(frozen=True)
class PaymentReview:
    originals: tuple[PaymentLine, ...]
    merged: LedgerMerge
    adjustments: dict
    conflicts: dict


def review_payments(draft, *, previous_adjustments=None, protected_ids=()):
    """Identity merge first. Neither source content nor row order chooses IDs."""
    incoming = tuple(PaymentLine(**v) for v in draft["lines"])
    previous = tuple(PaymentLine(**v) for v in draft.get("previous_lines", []))
    merged = merge_ledger_lines(incoming, previous, mode=draft["mode"], links=draft.get("prior_links"))
    state = deepcopy(draft.get("published_adjustments", {}) if previous_adjustments is None else previous_adjustments)
    if merged.unresolved:
        return PaymentReview(incoming, merged, state, {})
    originals = {line.line_id: line for line in merged.effective}
    source_signatures = {identity: line.content_signature() for identity, line in originals.items()}
    old = {line.line_id: line for line in previous}
    changes = draft.get("payment_changes") or []
    check_ledger_rows(len(changes))
    resolved = set()
    seen = set()
    for change in changes:
        if not isinstance(change, dict) or not change.get("change_id") or change["change_id"] in seen:
            raise ValueError("ledger.payment_change_invalid")
        seen.add(change["change_id"])
        identity = change["line_id"]
        original = originals.get(identity)
        expected = source_signatures.get(identity, "missing")
        if identity not in originals and identity not in old or change.get("source_signature") != expected:
            raise ValueError("ledger.payment_change_stale")
        action = change.get("action")
        if action not in {"correct", "delete", "restore", "keep", "source"}:
            raise ValueError("ledger.payment_change_invalid")
        values = change.get("values") or {}
        if not isinstance(values, dict) or set(values) - EDITABLE or action != "correct" and values:
            raise ValueError("ledger.payment_change_invalid")
        if any(not isinstance(value, str) for value in values.values()):
            raise ValueError("ledger.payment_change_invalid")
        check_ledger_fields(values)
        if "raw_amount" in values and money(values["raw_amount"]) != Decimal(values["raw_amount"]):
            raise ValueError("ledger.decision_bad_amount")
        current = deepcopy(state.get(identity) or {"values": {}, "deleted": False})
        if action == "source":
            state.pop(identity, None)
        else:
            if action == "correct":
                current["values"].update(values)
            elif action in {"delete", "restore"}:
                current["deleted"] = action == "delete"
            state[identity] = current
            if original is None:
                originals[identity] = old[identity]
        resolved.add(identity)
    conflicts = {}
    protected = set(state) | set(protected_ids) | {
        i for decision in draft.get("published_decisions", []) for i in decision.get("line_ids", [])}
    for identity in protected:
        original, previous_line = originals.get(identity), old.get(identity)
        if previous_line is None:
            continue
        missing = identity in merged.retired_line_ids
        changed = original is not None and original.content_signature() != previous_line.content_signature()
        if (missing or changed or draft.get("reimport_review") and state.get(identity, {}).get("deleted") and identity in (draft.get("prior_links") or {}).values()) and identity not in resolved:
            conflicts[identity] = {"reason": "missing" if missing else "deleted" if state.get(identity, {}).get("deleted") else "changed",
                "previous": asdict(previous_line), "incoming": asdict(original) if original else None,
                "override": state.get(identity), "source_signature": original.content_signature() if original else "missing"}
            if original is None:
                originals[identity] = previous_line
    effective = []
    for identity, line in originals.items():
        adjustment = state.get(identity) or {}
        if not adjustment.get("deleted"):
            effective.append(replace(line, **adjustment.get("values", {})))
    check_ledger_rows(len(originals))
    retired = tuple(identity for identity in merged.retired_line_ids if identity not in originals)
    return PaymentReview(tuple(originals.values()), LedgerMerge(tuple(effective), retired, {}), state, conflicts)


def stage_private_review(draft):
    """Retain a resolved private review as the next import's explicit base.

    This is a compact state transition from the published revision, not an
    inferred prior identity. The API rebuilds it against its own saved state.
    """
    from uuid import uuid4

    review = review_payments(draft)
    if review.conflicts or review.merged.unresolved:
        raise ValueError("ledger.payment_identity_required")
    original = {line.line_id: line for line in review.originals}
    published = {line["line_id"]: line for line in draft.get("published_original_lines", draft.get("published_lines", []))}
    changes = []
    for identity in sorted(set(published) | set(original)):
        line = original.get(identity)
        signature = line.content_signature() if line else "missing"
        def add(action, values=None, *, identity=identity, signature=signature):
            changes.append({"change_id": uuid4().hex, "line_id": identity, "action": action,
                "values": values or {}, "source_signature": signature})
        if line is None:
            add("source")
            continue
        # Explicitly preserve the already reviewed private state, including a
        # released override, across the next source file's identity merge.
        adjustment = review.adjustments.get(identity)
        baseline = draft.get("authoritative_adjustments", draft.get("published_adjustments", {})).get(identity)
        source_changed = identity in published and line.content_signature() != PaymentLine(**published[identity]).content_signature()
        if adjustment == baseline and not source_changed:
            continue
        add("source")
        if adjustment:
            if adjustment.get("values"):
                add("correct", adjustment["values"])
            add("delete" if adjustment.get("deleted") else "keep")
    return {"lines": [asdict(line) for line in review.originals], "changes": changes,
        "audit": [*draft.get("private_base", {}).get("audit", []), *draft.get("payment_changes", [])]}


def bind_published_review(request, ledger):
    """Use only the server's published base; private additions are explicit input."""
    saved = ledger.get("import_context") or {}
    previous = saved.get("original_lines", ledger.get("ledger_lines") or [])
    adjustments = saved.get("payment_adjustments", {})
    base = request.get("private_base")
    if base:
        if not isinstance(base, dict) or not isinstance(base.get("lines"), list) or not isinstance(base.get("changes"), list):
            raise ValueError("ledger.payment_change_invalid")
        published_ids = {line["line_id"] for line in previous}
        staged = review_payments({"lines": base["lines"], "previous_lines": previous, "mode": "complete",
            "prior_links": {line["line_id"]: line["line_id"] if line["line_id"] in published_ids else "new" for line in base["lines"]},
            "published_adjustments": adjustments, "published_decisions": saved.get("match_decisions", []),
            "payment_changes": base["changes"]})
        if staged.conflicts or staged.merged.unresolved:
            raise ValueError("ledger.payment_identity_required")
        previous, adjustments = [asdict(line) for line in staged.originals], staged.adjustments
    return {**request, "previous_lines": previous, "published_adjustments": adjustments,
        "published_decisions": saved.get("match_decisions", [])}
