"""Versioned decisions inside the existing project ledger transaction.

Client proof fields detect stale intent. Permissions, candidate scope, amounts
and the preview result are always rebuilt from protected server inputs.
"""
from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import asdict, replace
from decimal import Decimal

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.budget_recognition import recognize_split_cost_code
from costflow.services.financial_ledger import (
    EXCLUDED,
    MATCHED,
    MISMATCH,
    NEW_COST_STATUSES,
    OTHER_PROJECT,
    PENDING,
    FlowGroup,
    group_flow_leaves,
    merge_ledger_lines,
    money,
    normalize_payee,
)
from costflow.services.financial_ledger_decisions import (
    DecisionContext,
    decision_comparisons,
    exact_money,
    refresh_candidates,
)

from .repository import MutationRejected


async def load_decision_inputs(cur, project_id, candidates, user, request):
    from .financial_edit import read_financial_edit_leaf
    from .project_rollup_jobs import load_project_financial_inputs

    inputs = await load_project_financial_inputs(cur, (project_id,), org_id=user.org_id)
    # Read the same canonical contribution/contract precedence as publication.
    leaves = {}
    selected = {leaf for decision in request.get("match_decisions", []) for leaf in decision.get("leaf_ids", [])}
    for row in candidates["rows"]:
        if row["recognized_project_id"] == project_id and row["row_id"] in selected:
            leaves[row["row_id"]] = await read_financial_edit_leaf(cur, org_id=user.org_id, row_id=row["row_id"])
    return {"financial_inputs": inputs, "financial_leaves": leaves}


def _facts(inputs):
    from .project_rollup_jobs import compute_project_financial_facts

    facts = compute_project_financial_facts(inputs)[0]
    return {project: json.loads(json.dumps(asdict(value), default=str)) for project, value in facts.items()}


def financial_impact(context, changes, line_map, project):
    """In-memory proposed contributions; no preview mutation or rollback trick."""
    from .financial_edit import compute_financial_patch, derive_edit_impact

    inputs = context["financial_inputs"]
    before = _facts(inputs)
    for change in changes:
        if change["kind"] != "leaf":
            continue
        old = context["financial_leaves"][change["row_id"]]
        after = {**old, "split_amount": change["amount"], "include_in_dynamic": "yes"}
        inputs = compute_financial_patch(inputs, derive_edit_impact(old, after, "split_amount")).inputs
    off = list(inputs.off_process_rows)
    removed = set()
    def remove(link):
        if not link or link.get("retired") or link.get("cost_deleted") or link["cost_id"] in removed:
            return
        removed.add(link["cost_id"])
        if str(link.get("include_in_dynamic", "")).lower() in {"no", "false", "0", "否"}:
            return
        raw = link.get("raw_json") or {}
        raw = json.loads(raw) if isinstance(raw, str) else raw
        payments = {item["payment_id"]: money(item["payment_amount"]) for item in context["links"].values()
                    if item.get("cost_id") == link["cost_id"] and not item.get("payment_deleted")}
        off.append({"project_id": project, "cost_code": link["cost_code"] or "(unrecognized)",
                    "contract_ids_json": raw.get("contract_ids") or [], "incurred_amount": -money(link["amount"]),
                    "paid_amount": -sum(payments.values(), Decimal(0)), "row_count": -1})
    for change in changes:
        if change["kind"] == "retire_cost":
            remove(context["links"].get(change["line_id"]))
        elif change["kind"] == "cost_group":
            for identity in change["line_ids"]:
                remove(context["links"].get(identity))
            off.append({"project_id": project, "cost_code": change["cost_code"], "contract_ids_json": [],
                "incurred_amount": money(change["amount"]),
                "paid_amount": sum((line_map[i].cost for i in change["line_ids"]), Decimal(0)), "row_count": 1})
    inputs = replace(inputs, off_process_rows=off)
    return {"before": before, "after": _facts(inputs)}


def prepare_decision_accounting(request, context, incoming):
    from .financial_ledger_accounting import _hash, _json, _lines, _protected

    candidates = context["candidates"]
    if any(line.vendor_id and candidates["aliases"].get(normalize_payee(line.payee)) != line.vendor_id for line in incoming):
        raise MutationRejected(400, "ledger_vendor_identity_invalid", "Recipient identity is not authoritative")
    previous = _lines(context["ledger"].get("ledger_lines") or [])
    merged = (context["payment_review"].merged if "payment_review" in context else
        merge_ledger_lines(incoming, previous, mode=request.get("mode"), links=request.get("prior_links")))
    if merged.unresolved:
        raise MutationRejected(409, "ledger_requires_review", "Resolve previous payment identities")
    proposed = request.get("match_decisions")
    if not isinstance(proposed, list) or (not proposed and merged.effective) or len(proposed) > len(merged.effective):
        raise MutationRejected(400, "ledger_decisions_invalid", "Explicit versioned decisions are required")
    draft = {**request, "previous_lines": request.get("previous_lines", [asdict(line) for line in previous]), "decisions": {}}
    try:
        fresh = refresh_candidates(draft, candidates, permission_revision=request.get("candidate_permission_revision"))
        validated = fresh["match_decisions"]
        if any(d.get("status") != "confirmed" or d.get("action") == "unlink" for d in validated):
            raise ValueError("A decision is stale, unconfirmed or unlinked")
        if len({d["decision_id"] for d in validated}) != len(validated):
            raise ValueError("Duplicate decision identity")
        validation = DecisionContext(fresh)
        for decision in validated:
            if exact_money(decision.get("cost_amount")) != validation.validate(decision):
                raise ValueError("The selected cost does not match its basis")
            for row_id, expected in decision.get("expected_leaf_revisions", {}).items():
                actual = validation.rows.get(row_id)
                if not actual or expected.get("output_revision") != actual["output_revision"]:
                    raise ValueError("A selected leaf version changed")
    except (ValueError, KeyError, TypeError) as error:
        raise MutationRejected(409, "ledger_decisions_stale", "Review the affected decisions against current candidates") from error
    groups = tuple(FlowGroup(**{**g, "amount": money(g["amount"])}) for g in candidates["groups"])
    results = decision_comparisons(fresh, merged.effective, groups, complete=True, legacy_decisions={})
    context = {**context, "groups": groups, "aliases": candidates["aliases"], "flow_hash": candidates["flow_content_hash"],
               "validated_decisions": validated, "decision_draft": fresh}
    by_line = {line.line_id: line for line in merged.effective}
    decision_by_line = {identity: decision for decision in validated for identity in decision["line_ids"]}
    index = CostCodeIndex([CostCodeEntry(**{k: v for k, v in row.items() if k != "revision"}) for row in context["dictionary"]])
    changes, warnings, blocked = [], [], []
    retained_cost_lines, consumed = set(), set()
    protected_costs = {link["cost_id"] for link in context["links"].values() if _protected(link)}
    claimed_costs = set()
    for result in results:
        if not result.line_ids:
            continue  # Flow-only rows are informational, never deleted.
        selected = [by_line[i] for i in result.line_ids]
        decision = decision_by_line.get(result.line_ids[0])
        if result.status == PENDING or not decision and result.status in {MISMATCH, EXCLUDED, OTHER_PROJECT}:
            blocked.append({"reason": "matching_requires_confirmation", "line_ids": list(result.line_ids)})
            continue
        if any((context["links"].get(line.line_id) or {}).get("cost_id") in protected_costs for line in selected):
            blocked.append({"reason": "manual_change_requires_review", "line_ids": list(result.line_ids)})
            continue
        if decision and decision["action"] == "confirm" and result.status != OTHER_PROJECT:
            for allocation in decision["allocations"]:
                row_id = allocation["leaf_id"]
                old = context["financial_leaves"][row_id]
                if old["project_id"] != request["project_id"] or row_id in consumed:
                    raise MutationRejected(409, "ledger_leaf_scope_invalid", "Leaf ownership or uniqueness changed")
                consumed.add(row_id)
                if money(old["split_amount"]) != money(allocation["amount"]) or old["include_in_dynamic"] != "yes":
                    changes.append({"kind": "leaf", "row_id": row_id, "amount": str(money(allocation["amount"])),
                        "before_amount": str(old["split_amount"]), "before_include": old["include_in_dynamic"],
                        "manual_revision": old["manual_revision"]})
        elif result.status in NEW_COST_STATUSES or result.status == OTHER_PROJECT:
            parents = {context["links"][line.line_id]["cost_id"] for line in selected
                       if line.line_id in context["links"] and not context["links"][line.line_id].get("retired")}
            if len(parents) > 1 or parents & claimed_costs:
                blocked.append({"reason": "existing_group_requires_review", "line_ids": list(result.line_ids)})
                continue
            claimed_costs.update(parents)
            if result.status == OTHER_PROJECT:
                if not decision or decision.get("allow_cross_project_cost") is not True:
                    blocked.append({"reason": "cross_project_confirmation_required", "line_ids": list(result.line_ids)})
                    continue
                warnings.append({"reason": "other_project_cost_remains", "line_ids": list(result.line_ids)})
            codes = set()
            for line in selected:
                code, _, state = recognize_split_cost_code(line.raw_cost_code,
                    " ".join((line.ledger_type, line.category, line.category2, line.other, line.other2)), index)
                if not line.payment_date or not line.payee or not (line.ledger_type or line.category or line.other) or state not in {"confirmed", "suggested"}:
                    blocked.append({"reason": "new_cost_fields_required", "line_ids": [line.line_id]})
                codes.add(code)
            if len(codes) != 1:
                blocked.append({"reason": "new_cost_code_ambiguous", "line_ids": list(result.line_ids)})
                continue
            amount = money(decision["cost_amount"]) if decision else sum((line.cost for line in selected), Decimal(0))
            changes.append({"kind": "cost_group", "line_ids": list(result.line_ids), "cost_code": next(iter(codes)), "amount": str(amount)})
            retained_cost_lines.update(result.line_ids)
        elif result.status != MATCHED and not (decision and decision["action"] == "exclude"):
            blocked.append({"reason": "matching_requires_confirmation", "line_ids": list(result.line_ids)})
    for identity, link in context["links"].items():
        if identity not in retained_cost_lines and not link.get("retired"):
            if link["cost_id"] in protected_costs:
                warnings.append({"reason": "manual_change_preserved", "line_ids": [identity]})
            else:
                changes.append({"kind": "retire_cost", "line_id": identity})
    impact = financial_impact(context, changes, by_line, request["project_id"])
    revision = int(context["ledger"].get("revision") or 0)
    normalized = {**request, "match_decisions": validated, "base_ledger_revision": revision,
                  "flow_content_hash": candidates["flow_content_hash"]}
    normalized.pop("preview_hash", None)
    # Candidate transport roots may change for unrelated projects. Bind the
    # validated decision dependencies and actual financial inputs instead.
    hash_request = {k: v for k, v in normalized.items() if k != "candidate_revision"}
    hash_request["match_decisions"] = [{k: v for k, v in d.items() if k not in {
        "validated_candidate_revision", "validated_ledger_revision"}} for d in validated]
    digest = _hash({"request": hash_request, "changes": changes, "warnings": warnings, "blocked": blocked,
                    "financial_inputs": asdict(context["financial_inputs"]), "impact": impact,
                    "links": context["links"], "comparisons": [asdict(r) for r in results]})
    english = request.get("language") == "en"
    summary = ("Rules applied: budget, contracts and manual incurred/pending locks" if english else "已应用预算、合同与人工已发生／待发生锁定规则")
    before, after = impact["before"][request["project_id"]], impact["after"][request["project_id"]]
    for key, zh, en in (("incurred", "已发生成本", "Incurred"), ("paid", "已付款", "Paid"), ("pending", "待发生成本", "Pending")):
        summary += f"\n{en if english else zh}: USD {before[key]} → {after[key]}"
    summary += f"\n{'Leaf edits' if english else '本项目叶行修改'}: {sum(c['kind']=='leaf' for c in changes)}"
    labels = {"matching_requires_confirmation": ("存在待确认匹配或成本基准", "Matching or cost basis needs confirmation"),
        "manual_change_requires_review": ("已有人工修改，需核对后重新预览", "Existing manual changes require review"),
        "cross_project_confirmation_required": ("跨项目新增成本须明确确认", "Confirm cross-project new cost"),
        "other_project_cost_remains": ("其他项目原成本保留，本次新增可能重复计入", "Other project costs remain; this may double count"),
        "new_cost_fields_required": ("新增成本须补齐日期、有效科目、收款单位及内容", "Complete date, valid cost code, recipient and description"),
        "new_cost_code_ambiguous": ("本组成本科目不唯一，请拆开确认", "The group has multiple cost codes; confirm separately"),
        "existing_group_requires_review": ("已有成本分组发生变化，请核对后重新预览", "Existing cost groups changed; review before accounting"),
        "manual_change_preserved": ("保留已有人工修改或删除", "Existing manual edits/deletions are preserved")}
    for issue in [*blocked, *warnings]:
        summary += "\n" + labels[issue["reason"]][int(english)]
    public = {"revision": revision, "request": normalized, "preview_hash": digest, "summary": summary,
        "financial_impact": impact, "currency": "USD", "blocked": blocked, "warnings": warnings, "changes": changes,
        "previous_lines": [asdict(line) for line in previous], "groups": candidates["groups"],
        "aliases": candidates["aliases"], "comparisons": json.loads(_json([asdict(r) for r in results])),
        "flow_content_hash": candidates["flow_content_hash"]}
    return public, context, merged, results


async def apply_decision_leaves(cur, parent, user, changes, context):
    """Existing typed leaf edits and history, inside the caller's transaction."""
    import uuid
    from datetime import UTC, datetime

    from .edit_history import PendingActions, publish_history_revision, save_history
    from .edit_history_effects import describe_edit, effects_between, read_effects
    from .edit_history_mutations import TransactionPermissions
    from .financial_ledger_accounting import (
        _child_body,
        _sync_revision,
        lock_accounting_mutation_scopes,
    )
    from .mutation_batches import combined_action
    from .permissions import check_business_permission, mutation_action
    from .postgres_mutations import apply_split_row_mutation
    from .split_edit_inputs import prepare_split_input

    commands = []
    for change in sorted(changes, key=lambda item: item["row_id"]):
        for field, value, changed in (("split_amount", change["amount"], money(change["amount"]) != money(change["before_amount"])),
                ("include_in_dynamic", "yes", change["before_include"] != "yes")):
            if changed:
                old = context["financial_leaves"][change["row_id"]]
                commands.append(_child_body(parent, "split_row", change["row_id"],
                    {"project_id": parent.payload["project_id"], "field_key": field, "new_value": value}, operation="update").model_copy(
                        update={"base_revision": old["manual_revision"] or old["output_revision"]}))
    if not commands:
        return
    await lock_accounting_mutation_scopes(cur, commands, user)
    permissions = TransactionPermissions(cur, user.org_id)
    for command in commands:
        decision = await check_business_permission(permissions, user,
            action=mutation_action(command.operation, command.entity_type), project_ids=[parent.payload["project_id"]])
        if not decision.allowed:
            raise MutationRejected(403, "ledger_leaf_edit_denied", "You cannot edit the selected project leaves")
    actions = PendingActions()
    for command in commands:
        await prepare_split_input(cur, command, user)
        before = await read_effects(cur, command, user, lock=True, before_forward=True)
        await apply_split_row_mutation(cur, command, user)
        row = dict(await (await cur.execute("select * from split_rows where org_id=%s and row_id=%s", (user.org_id, command.entity_id))).fetchone())
        await _sync_revision(cur, command, row, user)
        await _sync_revision(cur, command.model_copy(update={"revision_scope": "field", "field_key": command.payload["field_key"]}), row, user)
        after = await read_effects(cur, command, user)
        effects = effects_between(before, after)
        if effects:
            description, projects = await describe_edit(cur, command, before, after, user, effects=effects)
            actions.append({"action_id": uuid.uuid4().hex, "description": description, "project_ids": projects,
                "created_at": datetime.now(UTC).isoformat(), "commands": [command.model_dump(mode="json")], "effects": effects})
    if actions:
        history = context["leaf_history"]
        history.append(combined_action(actions))
        await save_history(cur, user, history)
        await publish_history_revision(cur, user, history, operation_id=parent.client_mutation_id, diagnostics_id="ledger-accounting")


async def apply_cost_group(cur, parent, user, change, lines, links):
    """One parent cost with the original signed payment/refund children."""
    import uuid

    from .financial_ledger_accounting import _apply_cost

    selected = sorted((lines[i] for i in change["line_ids"]), key=lambda line: (line.sheet, line.row_number, line.line_id))
    previous = {links[i]["cost_id"] for i in change["line_ids"] if links.get(i) and not links[i].get("retired")}
    if len(previous) > 1:
        raise MutationRejected(409, "ledger_requires_review", "Existing separate costs cannot be silently merged")
    cost_id = next(iter(previous), str(uuid.uuid5(uuid.NAMESPACE_URL,
        f"costflow:ledger:{user.org_id}:{parent.payload['project_id']}:{selected[0].line_id}")))
    for line in selected:
        # Preserve existing protection checks in preparation, then route every
        # child through the existing cost/payment validators and OCC updates.
        link = links.get(line.line_id)
        if not link or link.get("retired"):
            link = {"cost_id": cost_id, "retired": True}
        await _apply_cost(cur, parent, user, line, change, link, parent_line=selected[0])
    await cur.execute("update business_financial_ledger_links link set applied_cost_revision=cost.revision "
        "from cloud_off_process_cost cost where link.org_id=%s and link.project_id=%s and link.cost_id=%s "
        "and cost.org_id=link.org_id and cost.id=link.cost_id and not link.retired",
        (user.org_id, parent.payload["project_id"], cost_id))
    return {line.line_id: cost_id for line in selected}


def _published_draft(draft):
    """Publication counters change because of this commit; input versions do not.

    The post-write manual/source revisions and complete candidate domain are
    retained. Only derived output counters are normalized for the subsequent
    normal publisher, which is not allowed to invent another input change.
    """
    result = deepcopy(draft)
    result["candidate_permission_revision"] = None
    result["candidate_rows"] = [{**row, "output_revision": 0, "vendor_revision": 0,
                                "split_amount": str(money(row["split_amount"]))}
                               for row in result["candidate_rows"]]
    result["groups"] = [{**asdict(group), "amount": str(group.amount)} for group in group_flow_leaves(result["candidate_rows"])]
    return result


async def published_decisions(cur, context, merged, changes, *, org_id):
    from costflow.services.financial_ledger_candidates import candidate_hash

    draft = deepcopy(context["decision_draft"])
    lines = [asdict(line) for line in merged.effective]
    draft.update(lines=lines, previous_lines=[], mode="complete", prior_links={},
                 payment_changes=[], published_adjustments={}, published_decisions=[],
                 candidate_ledger_lines={line["line_id"]: candidate_hash(line) for line in lines})
    ids = [r["row_id"] for r in draft["candidate_rows"]]
    await cur.execute("select row_id,revision from split_rows where org_id=%s and row_id=any(%s::text[]) and coalesce(is_deleted,0)=0", (org_id, ids))
    revisions = {r["row_id"]: r["revision"] for r in await cur.fetchall()}
    edits = {c["row_id"]: c for c in changes}
    for row in draft["candidate_rows"]:
        row["manual_revision"] = revisions.get(row["row_id"], 0)
        if row["row_id"] in edits:
            row.update(split_amount=edits[row["row_id"]]["amount"], include_in_dynamic="yes")
    context_for_proof = DecisionContext(_published_draft(draft))
    return [{**decision, "published_dependency_hash": context_for_proof.dependency(decision)}
            for decision in context["validated_decisions"]]


async def readable_decision_context(cur, context, user):
    """Published choices retain foreign identities; recheck today's read scope."""
    from .postgres_mutations import _require_project

    selected = sorted({leaf for decision in context.get("match_decisions", []) for leaf in decision.get("leaf_ids", [])})
    if selected:
        await cur.execute("""select row_id,recognized_project_id as project_id from business_flow_projection_leaf_rows
            where org_id=%s and row_id=any(%s::text[])
            union select row_id,recognized_project_id from split_rows where org_id=%s and row_id=any(%s::text[])""",
            (user.org_id, selected, user.org_id, selected))
        rows = await cur.fetchall()
        unrestricted = str(user.role).strip() in {"super_admin", "admin"}
        if {r["row_id"] for r in rows} != set(selected) or any(not r["project_id"] for r in rows) and not unrestricted:
            raise MutationRejected(403, "ledger_decision_scope_denied", "published decision scope is unavailable")
        for project in sorted({r["project_id"] for r in rows if r["project_id"]}):
            await _require_project(cur, project, user, lock=False)
    # The original reader's full project set is internal dependency evidence,
    # not metadata belonging to this project or to its next reader.
    return {key: value for key, value in context.items() if key != "decision_scope"}


async def published_comparisons(cur, ledger, context, *, org_id):
    from .financial_ledger_accounting import _lines
    from .financial_ledger_candidates import build_candidates, read_candidate_inputs
    from .models import UserContext

    scope = context["decision_scope"]
    # This is a system annotation read, not authorization to mutate or return
    # foreign data. Retain the original authorized candidate boundary exactly.
    user = UserContext(org_id=org_id, user_id=scope["user_id"], role="viewer", project_ids=scope["visible_project_ids"])
    request = {"project_id": ledger["project_id"], "lines": ledger["ledger_lines"], "previous_lines": [], "mode": "complete"}
    value = build_candidates(await read_candidate_inputs(cur, request, user, retained_scope=scope))
    value["scope"] = {**scope, "visible_project_ids": value["scope"]["visible_project_ids"]}
    fresh = refresh_candidates(request, value)
    proof = DecisionContext(_published_draft(fresh))
    decisions = []
    for original in context["match_decisions"]:
        decision = dict(original)
        try:
            if decision.get("published_dependency_hash") != proof.dependency(decision):
                raise ValueError("changed")
        except (KeyError, ValueError, TypeError):
            decision.update(status="needs_review", review_reason="selected_candidate_is_stale")
        decisions.append(decision)
    fresh["match_decisions"] = decisions
    groups = tuple(FlowGroup(**{**g, "amount": money(g["amount"])}) for g in value["groups"])
    return decision_comparisons(fresh, _lines(ledger["ledger_lines"]), groups, complete=True, legacy_decisions={}), groups
