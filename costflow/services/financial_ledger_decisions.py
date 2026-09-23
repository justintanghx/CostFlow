"""Private, versioned ledger decisions; never writes or prepares cloud accounting.

Candidate generations are transport bindings. A decision depends on its actual
payment rows, leaf versions and the matching search domain, including absent or
new competitors. Global vendor publication counters are copy-forward metadata.
"""
from __future__ import annotations

from dataclasses import asdict, replace
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from .financial_ledger import (
    EXCLUDED,
    MATCHED,
    MAX_COMPARISON_LINKS,
    MISMATCH,
    MISSING_PAYMENT,
    NO_NUMBER,
    OTHER_PROJECT,
    PENDING,
    RULE_VERSION,
    UNKNOWN_FLOW,
    ZERO,
    Comparison,
    FlowGroup,
    compare_ledger,
    money,
    normalize_payee,
    recipient_key,
)
from .financial_ledger_candidates import candidate_hash

USER_EXCLUDED = "user_excluded"
LEDGER_ONLY = "ledger_only"
CATEGORIES = (MATCHED, MISMATCH, EXCLUDED, OTHER_PROJECT, LEDGER_ONLY,
              MISSING_PAYMENT, PENDING, USER_EXCLUDED)
SCHEMA = "ledger_private_decision.v1"


def category(status):
    return LEDGER_ONLY if status in {NO_NUMBER, UNKNOWN_FLOW} else status


def exact_money(value):
    """Reject sub-cent allocations instead of silently rounding them."""
    try:
        amount = Decimal(str(value).strip())
        rounded = money(amount)
    except (ValueError, InvalidOperation) as error:
        raise ValueError("ledger.decision_bad_amount") from error
    if amount != rounded:
        raise ValueError("ledger.decision_bad_amount")
    return rounded


def effective_lines(draft):
    from .financial_ledger_adjustments import review_payments

    review = review_payments(draft)
    return (review.originals if review.merged.unresolved else review.merged.effective), not (review.merged.unresolved or review.conflicts)


class DecisionContext:
    """One indexed candidate snapshot reused by every decision in a refresh."""

    def __init__(self, draft):
        self.draft = draft
        self.remaining_links = MAX_COMPARISON_LINKS
        lines, resolved = effective_lines(draft)
        self.lines = {line.line_id: line for line in lines}
        self.rows = {row["row_id"]: row for row in draft.get("candidate_rows", [])}
        self.groups = tuple(FlowGroup(**{**g, "amount": money(g["amount"])}) for g in draft.get("groups", []))
        self.by_leaf = {leaf: group for group in self.groups for leaf in group.leaf_ids}
        self.by_no, self.by_amount = {}, {}
        for group in self.groups:
            self.by_no.setdefault(group.flow_no, []).append(group)
            if group.source_key == "ramp":
                self.by_amount.setdefault(group.amount, []).append(group)
        self.sources = {(r["source_key"], r["record_key"]): r for r in draft.get("candidate_source_versions", [])}
        self.aliases = draft.get("aliases") or {}
        self.project = draft["project_id"]
        self.ready = bool(resolved and draft.get("complete") and draft.get("candidate_revision")
            and draft.get("candidate_proof_version") == 1
            and set(self.rows) == set(self.by_leaf)
            and draft.get("candidate_scope", {}).get("project_id") == self.project)

    def dependency(self, decision):
        if not self.ready:
            raise ValueError("ledger.decision_proof_missing")
        ids = decision["line_ids"]
        if not ids or len(set(ids)) != len(ids) or any(i not in self.lines for i in ids):
            raise ValueError("ledger.decision_lines_changed")
        selected = decision.get("leaf_ids", [])
        if len(set(selected)) != len(selected) or any(i not in self.rows for i in selected):
            raise ValueError("ledger.decision_leaves_changed")
        lines = [self.lines[i] for i in sorted(ids)]
        domain = {self.by_leaf[i].group_id: self.by_leaf[i] for i in selected}
        numbers = {g.flow_no for g in domain.values() if g.flow_no and g.source_key != "ramp"}
        amounts = {g.amount for g in domain.values() if g.source_key == "ramp"}
        for line in lines:
            if line.is_ramp:
                amounts.add(line.cost)
            elif line.flow_no:
                numbers.add(line.flow_no)
        for number in numbers:
            domain.update((g.group_id, g) for g in self.by_no.get(number, ()))
        for amount in amounts:
            domain.update((g.group_id, g) for g in self.by_amount.get(amount, ()))
        leaf_ids = sorted({i for g in domain.values() for i in g.leaf_ids})
        self.remaining_links -= len(ids) + len(leaf_ids)
        if self.remaining_links < 0:
            raise ValueError("ledger.capacity")
        rows = []
        for i in leaf_ids:
            # Vendor revision is globally copied forward. All published identity,
            # schema, raw-payee and source binding fields still participate.
            rows.append({k: v for k, v in self.rows[i].items() if k != "vendor_revision"})
        records = sorted({(r["source_key"], r["record_key"]) for r in rows})
        if any(key not in self.sources for key in records):
            raise ValueError("ledger.decision_proof_missing")
        names = {normalize_payee(line.payee) for line in lines}
        names.update(normalize_payee(g.payee) for g in domain.values())
        body = {"rule": RULE_VERSION, "scope": self.draft["candidate_scope"],
            "permission_revision": self.draft.get("candidate_permission_revision"),
            "lines": [asdict(line) for line in lines],
            "ledger_lines": {i: self.draft.get("candidate_ledger_lines", {}).get(i) for i in sorted(ids)},
            "rows": rows, "groups": [asdict(domain[key]) for key in sorted(domain)],
            "sources": [self.sources[key] for key in records],
            "aliases": {name: self.aliases.get(name) for name in sorted(names)}}
        return candidate_hash(body)

    def validate(self, decision):
        lines = [self.lines[i] for i in decision["line_ids"]]
        if any(line.issues for line in lines):
            raise ValueError("ledger.decision_lines_changed")
        recipients = {recipient_key(line.payee, line.vendor_id, self.aliases) for line in lines}
        if len(recipients) != 1 or (recipients == {"name:"} and decision.get("action") == "confirm"):
            raise ValueError("ledger.decision_recipient")
        rows = [self.rows[i] for i in decision.get("leaf_ids", [])]
        groups = {self.by_leaf[r["row_id"]].group_id: self.by_leaf[r["row_id"]] for r in rows}
        flow_recipients = {recipient_key(g.payee, g.vendor_id, self.aliases) for g in groups.values()}
        if len(flow_recipients) > 1:
            raise ValueError("ledger.decision_recipient")
        if flow_recipients and flow_recipients != recipients:
            confirmed_ids = {key for key in recipients | flow_recipients if key.startswith("vendor:")}
            if len(confirmed_ids) > 1 or decision.get("confirm_recipient_identity") is not True:
                raise ValueError("ledger.decision_recipient_confirmation")
        action, basis = decision.get("action"), decision.get("cost_basis")
        if action not in {"confirm", "no_match", "exclude", "unlink"} or basis not in {"recognized", "ledger", "custom"}:
            raise ValueError("ledger.decision_invalid")
        if action == "confirm" and not rows:
            raise ValueError("ledger.decision_choose_leaves")
        if action != "confirm" and rows:
            raise ValueError("ledger.decision_invalid")
        foreign = any(r["recognized_project_id"] != self.project for r in rows)
        local = [r for r in rows if r["recognized_project_id"] == self.project]
        if foreign and (local or decision.get("allow_cross_project_cost") is not True):
            raise ValueError("ledger.decision_cross_project")
        if basis == "recognized" and not rows:
            raise ValueError("ledger.decision_choose_leaves")
        amount = sum((money(r["split_amount"]) for r in rows), ZERO) if basis == "recognized" else (
            sum((line.cost for line in lines), ZERO) if basis == "ledger" else exact_money(decision.get("custom_amount")))
        allocations = decision.get("allocations") or []
        allocation_ids = [item["leaf_id"] for item in allocations]
        if len(set(allocation_ids)) != len(allocation_ids) or set(allocation_ids) != {r["row_id"] for r in local}:
            raise ValueError("ledger.decision_allocations")
        if any(item.get("project_id") != self.project for item in allocations):
            raise ValueError("ledger.decision_cross_project")
        if local and sum((exact_money(item["amount"]) for item in allocations), ZERO) != amount:
            raise ValueError("ledger.decision_allocation_sum")
        return amount


def _intent_hash(decision):
    keys = ("schema", "decision_id", "line_ids", "leaf_ids", "action", "cost_basis", "custom_amount",
            "cost_amount", "allocations", "allow_cross_project_cost", "confirm_recipient_identity", "expected_ledger_revision",
            "expected_leaf_revisions", "candidate_revision", "dependency_hash")
    return candidate_hash({key: decision.get(key) for key in keys})


def make_decision(draft, *, line_ids, leaf_ids=(), action="confirm", cost_basis="ledger",
                  allocations=(), custom_amount=None, allow_cross_project_cost=False, confirm_recipient_identity=False, decision_id=None):
    context = DecisionContext(draft)
    value = {"schema": SCHEMA, "decision_id": decision_id or uuid4().hex,
        "line_ids": sorted(line_ids), "leaf_ids": sorted(leaf_ids), "action": action,
        "cost_basis": cost_basis, "custom_amount": custom_amount,
        "allocations": [dict(item) for item in allocations], "allow_cross_project_cost": bool(allow_cross_project_cost),
        "confirm_recipient_identity": bool(confirm_recipient_identity),
        "expected_ledger_revision": draft.get("candidate_ledger_revision"),
        "expected_leaf_revisions": {i: {"output_revision": context.rows.get(i, {}).get("output_revision"),
                                       "content_hash": candidate_hash({k: v for k, v in context.rows.get(i, {}).items() if k != "vendor_revision"})} for i in leaf_ids},
        "candidate_revision": draft.get("candidate_revision")}
    dependency = context.dependency(value)
    amount = context.validate(value)
    value.update(cost_amount=str(amount), dependency_hash=dependency, status="confirmed",
                 validated_candidate_revision=draft["candidate_revision"],
                 validated_ledger_revision=draft.get("candidate_ledger_revision"))
    value["intent_hash"] = _intent_hash(value)
    for old in draft.get("match_decisions", []):
        if old["decision_id"] == value["decision_id"]:
            continue
        if set(old["line_ids"]) & set(value["line_ids"]) or set(old.get("leaf_ids", [])) & set(value["leaf_ids"]):
            raise ValueError("ledger.decision_duplicate")
    return value


def revalidate_decisions(draft):
    context = DecisionContext(draft)
    result = []
    used_lines, used_leaves = set(), set()
    for original in draft.get("match_decisions", []):
        value = dict(original)
        try:
            if value.get("schema") != SCHEMA or not value.get("dependency_hash"):
                raise ValueError("ledger.decision_proof_missing")
            if value.get("intent_hash") != _intent_hash(value):
                raise ValueError("ledger.decision_changed")
            if value.get("status") == "needs_review":
                raise ValueError(value.get("review_reason") or "ledger.decision_changed")
            if value["dependency_hash"] != context.dependency(value):
                raise ValueError("ledger.decision_changed")
            context.validate(value)
            if set(value["line_ids"]) & used_lines or set(value.get("leaf_ids", [])) & used_leaves:
                raise ValueError("ledger.decision_duplicate")
            value.update(status="confirmed", validated_candidate_revision=draft["candidate_revision"],
                         validated_ledger_revision=draft.get("candidate_ledger_revision"))
        except (ValueError, KeyError, TypeError) as error:
            value.update(status="needs_review", review_reason=str(error))
        used_lines.update(value.get("line_ids", []))
        used_leaves.update(value.get("leaf_ids", []))
        result.append(value)
    return result


def retire_legacy_decisions(draft):
    """Preserve old choices as explicit review items when their proof expires."""
    archive = {**draft.get("legacy_decision_archive", {}), **draft["decisions"]}
    migrated = list(draft.get("match_decisions", []))
    existing = {i for d in migrated for i in d.get("line_ids", [])}
    for line_id, choice in draft["decisions"].items():
        effective = (draft.get("prior_links") or {}).get(line_id, line_id)
        effective = line_id if effective == "new" else effective
        if effective not in existing:
            group = next((g for g in draft.get("groups", []) if g["group_id"] == choice), {})
            migrated.append({"schema": SCHEMA, "decision_id": uuid4().hex, "line_ids": [effective],
                "leaf_ids": group.get("leaf_ids", []), "action": "no_match" if choice == "no_match" else "confirm",
                "cost_basis": "ledger", "allocations": [], "legacy_choice": choice,
                "candidate_revision": draft.get("candidate_revision"), "status": "needs_review",
                "review_reason": "ledger.decision_proof_missing"})
    return {"decisions": {}, "legacy_decision_archive": archive, "match_decisions": migrated}


def refresh_candidates(draft, value, *, permission_revision=None):
    """Called only after verify_candidates; no cloud writes or auto-confirmation."""
    updated = {**draft, "groups": value["groups"], "aliases": value["aliases"], "complete": True,
        "rule_version": RULE_VERSION, "flow_content_hash": value["flow_content_hash"],
        "candidate_revision": value["candidate_revision"], "candidate_scope": value["scope"],
        "candidate_accounting_protocols": value.get("decision_protocols", []),
        "candidate_payment_edit_protocols": value.get("payment_edit_protocols", []),
        "candidate_rows": value["rows"], "candidate_source_versions": value.get("source_versions", []),
        "candidate_ledger_revision": value.get("ledger_revision"),
        "candidate_ledger_lines": value.get("ledger_line_revisions", {}),
        "candidate_permission_revision": permission_revision,
        "candidate_proof_version": 1 if all(k in value for k in ("source_versions", "ledger_revision", "ledger_line_revisions")) else 0}
    # Legacy choices with no dependency proof remain visible, never discarded or
    # silently promoted to versioned confirmations on a new generation.
    if draft.get("decisions") and draft.get("candidate_revision") != value["candidate_revision"]:
        updated.update(retire_legacy_decisions(draft))
    updated["match_decisions"] = revalidate_decisions(updated)
    return updated


def decision_comparisons(draft, lines, groups, *, complete, legacy_decisions, compare=compare_ledger):
    """Overlay private intent on the existing comparison, without cost mutation."""
    decisions = draft.get("match_decisions", [])
    by_id = {line.line_id: line for line in lines}
    reserved = {i for d in decisions for i in d.get("line_ids", [])}
    rows = {r["row_id"]: r for r in draft.get("candidate_rows", [])}
    by_leaf = {i: g for g in groups for i in g.leaf_ids}
    manual, claimed = [], set()
    for decision in decisions:
        ids = tuple(i for i in decision.get("line_ids", []) if i in by_id)
        if not ids:
            continue
        leaves = tuple(i for i in decision.get("leaf_ids", []) if i in rows)
        chosen = {by_leaf[i].group_id: by_leaf[i] for i in leaves}
        flow = sum((money(rows[i]["split_amount"]) for i in leaves), ZERO) if leaves else None
        amount = sum((by_id[i].cost for i in ids), ZERO)
        status = PENDING
        if complete and decision.get("status") == "confirmed":
            action = decision["action"]
            if action == "exclude":
                status = USER_EXCLUDED
            elif action == "no_match":
                status = UNKNOWN_FLOW
            elif action == "confirm":
                # An explicit selection can contain both included and excluded
                # local leaves. Group-level mixed inclusion is not ambiguity
                # when each selected leaf has a known, independently owned flag.
                flags = {str(rows[i].get("include_in_dynamic", "")).strip().lower() for i in leaves}
                known_flags = {"yes", "true", "1", "是", "no", "false", "0", "否"}
                status = OTHER_PROJECT if any(g.project_id != draft["project_id"] for g in chosen.values()) else (
                    PENDING if not flags <= known_flags else
                    EXCLUDED if flags & {"no", "false", "0", "否"} else MATCHED if amount == flow else MISMATCH)
        claimed.update(leaves)
        manual.append(Comparison(status, ids, tuple(chosen), leaves, amount, flow,
            project_names=tuple(sorted({g.project_name for g in chosen.values()})),
            reason=decision.get("review_reason") if decision.get("status") != "confirmed" else "manual_" + decision["action"]))
    automatic = compare([line for line in lines if line.line_id not in reserved], groups,
        project_id=draft["project_id"], complete=complete, aliases=draft.get("aliases"), decisions=legacy_decisions)
    output = list(manual)
    for result in automatic:
        if not result.line_ids:
            remaining = tuple(i for i in result.leaf_ids if i not in claimed)
            if remaining:
                output.append(replace(result, leaf_ids=remaining,
                    flow_amount=sum((money(rows[i]["split_amount"]) for i in remaining), ZERO)
                    if rows else result.flow_amount))
        elif set(result.leaf_ids) & claimed:
            output.append(replace(result, status=PENDING, reason="ledger.decision_duplicate"))
        else:
            output.append(result)
    represented = {i for result in output for i in (*result.group_ids, *result.candidate_ids)}
    for group in groups:
        if group.group_id not in represented:
            # Keep even unmatched excluded/unknown or foreign candidates visible
            # in one of the eight categories; they never imply a cost write.
            status = EXCLUDED if group.project_id == draft["project_id"] and group.included is False else PENDING
            output.append(Comparison(status, (), (group.group_id,), tuple(group.leaf_ids), ZERO, group.amount,
                project_names=(group.project_name,), reason="not_included_or_unselected_candidate"))
    return tuple(output)


def accounting_unavailable(draft):
    # A frozen uncertain command must be replayed byte-for-byte. New private
    # intent cannot alter that command or flow through the legacy preview.
    if draft.get("accounting_command"):
        return False
    if (draft.get("payment_changes") or draft.get("published_adjustments") or draft.get("private_base")) and 1 not in draft.get("candidate_payment_edit_protocols", []):
        return True
    return bool(draft.get("match_decisions")) and (
        "ledger_decisions.v1" not in draft.get("candidate_accounting_protocols", [])
        or any(d.get("status") != "confirmed" or d.get("action") == "unlink" for d in draft["match_decisions"]))
