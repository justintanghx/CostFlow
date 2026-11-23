"""Atomic interactive edits: one user action, one transaction, one retry receipt."""

from __future__ import annotations

import hashlib
import json
import uuid

from .edit_history import PendingActions, load_history, publish_history_revision, save_history
from .edit_history_effects import read_effects, targets_for
from .edit_history_mutations import TransactionPermissions, coalesce_history_jobs
from .financial_ledger_accounting import lock_accounting_mutation_scopes
from .impact import ImpactGraph
from .permissions import check_business_permission, mutation_action
from .repository import MutationRejected, _entity_key


def batch_request_hash(body):
    commands = [command.model_dump(mode="json", exclude={"actor_session_id"}) for command in body.commands]
    return hashlib.sha256(json.dumps(commands, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def combined_action(actions):
    count = len(actions)
    descriptions = {language: (f"批量编辑 {count} 项 · " if language == "zh" else f"Edit {count} items · ")
                    + "；".join(action["description"][language] for action in actions)
                    for language in ("zh", "en")}
    return {
        "action_id": uuid.uuid4().hex,
        "description": {language: text if len(text) <= 1199 else text[:1198] + "…"
                        for language, text in descriptions.items()},
        "project_ids": sorted({project for action in actions for project in action["project_ids"]}),
        "created_at": actions[0]["created_at"], "edit_count": count,
        "commands": [action["commands"][0] for action in actions],
        "effects": [{**effect, "command_index": index} for index, action in enumerate(actions)
                    for effect in action["effects"]],
    }


def net_effects(actions):
    """Compare the user action's initial/final inputs, including input modes."""
    rows = {}
    for action in actions:
        structural = any(effect["target"].get("split_structure") for effect in action["effects"])
        for effect in action["effects"]:
            target = effect["target"]
            key = json.dumps([target["table"], target["keys"]], sort_keys=True)
            row = rows.setdefault(key, {"before": {}, "after": {}, "revision": effect["before_revision"],
                                        "absent": effect["before"] is None, "command": action["commands"][0],
                                        "before_versions": effect.get("before_versions", []), "target": target})
            if target.get("split_structure") or target.get("split_assignment_guard"):
                # A structural read includes the split and its assignment guard.
                # Prefer it even when a field edit touched the guard first.
                row.setdefault("structure_command" if structural else "assignment_command", action["commands"][0])
            for field in target["fields"]:
                row["before"].setdefault(field, (effect["before"] or {}).get(field))
                row["after"][field] = (effect["after"] or {}).get(field)
            row["command"] = action["commands"][0]
    changed = any(
        row["before"] != row["after"]
        and not ((row["absent"] or row["before"].get("is_deleted")) and row["after"].get("is_deleted"))
        for row in rows.values()
    )
    return changed, rows.values()


async def commit_batch(repository, body, *, user, operation_id, diagnostics_id):
    from psycopg.types.json import Jsonb

    # Every child needs a domain inverse. Refuse an unsupported operation before
    # touching any row; never advertise a partially undoable batch as one action.
    if any(not targets_for(command) or (command.entity_type, command.operation) == ("project_budget_version", "rename")
           for command in body.commands):
        raise MutationRejected(400, "batch_edit_not_supported", "a selected edit has no atomic batch contract")
    digest = batch_request_hash(body)
    async with repository._pool.connection() as connection:
        async with connection.cursor() as cur:
            history = await load_history(cur, user, lock=True)
            await cur.execute(
                """select request_hash,result from business_mutation_batches
                where org_id=%s and user_id=%s and idempotency_key=%s""",
                (user.org_id, user.user_id, body.idempotency_key),
            )
            existing = await cur.fetchone()
            if existing:
                if existing["request_hash"] != digest:
                    raise MutationRejected(409, "idempotency_payload_mismatch", "retry must use the original batch")
                return existing["result"]
            scopes = await lock_accounting_mutation_scopes(cur, body.commands, user)
            permissions = TransactionPermissions(cur, user.org_id)
            for command, projects in zip(body.commands, scopes, strict=True):
                decision = await check_business_permission(
                    permissions, user, action=mutation_action(command.operation, command.entity_type),
                    project_ids=sorted(projects),
                )
                if not decision.allowed:
                    raise MutationRejected(403, "batch_permission_denied", "you cannot edit every selected record")
            child_keys = sorted(command.idempotency_key or command.client_mutation_id for command in body.commands)
            for key in child_keys:
                await repository._lock_mutation_idempotency_key(cur, key)
                if await repository._mutation_by_idempotency_key(cur, key) is not None:
                    raise MutationRejected(409, "batch_child_already_used", "an edit belongs to another submitted request")
            actions, responses, revisions = PendingActions(), [], {}
            for command in body.commands:
                key = _entity_key(command, user_id=user.user_id)
                expected = command.expected_revision if command.expected_revision is not None else command.base_revision
                adjusted = command
                if key in revisions and expected == revisions[key][0]:
                    adjusted = command.model_copy(update={"expected_revision": revisions[key][1],
                                                          "base_revision": revisions[key][1]})
                response = await repository._commit_mutation_in_transaction(
                    cur, adjusted, user=user, impact=ImpactGraph().resolve(command.operation, command.entity_type),
                    operation_id=operation_id, diagnostics_id=diagnostics_id,
                    history=history, history_actions=actions,
                )
                original_revision = revisions[key][0] if key in revisions else expected
                revisions[key] = (original_revision, response.revision)
                responses.append(response)
            changed, touched = net_effects(actions)
            if changed:
                history.append(combined_action(actions))
            else:
                from .budget_edit_history import rebase_budget_relations
                from .budget_selection_history import rebase_selection_versions
                from .contract_edit_history import rebase_assignment_split_guard
                from .custom_column_history import rebase_column_relations
                from .models import MutationDryRunRequest
                from .off_process_edit_history import rebase_off_process_relations
                from .split_structure_history import rebase_structure_relations

                structural_reads = {}
                for row in touched:
                    command = MutationDryRunRequest.model_validate(row["command"])
                    guard_command = row.get("structure_command") or row.get("assignment_command")
                    if guard_command:
                        structural_command = MutationDryRunRequest.model_validate(guard_command)
                        key = (structural_command.entity_id, structural_command.operation)
                        if key not in structural_reads:
                            structural_reads[key] = await read_effects(cur, structural_command, user)
                        matching = [current for current in structural_reads[key]
                                    if (current["target"]["table"], current["target"]["keys"])
                                    == (row["target"]["table"], row["target"]["keys"])]
                        if len(matching) != 1:
                            raise MutationRejected(409, "edit_history_conflict", "split batch identity changed")
                        current = matching[0]
                        history.rebase_guard(target=current["target"], previous_revision=row["revision"],
                                             revision=current["revision"], state=current["state"],
                                             row_state=current["row_state"], related=None)
                        if current["target"]["table"] == "split_rows":
                            await rebase_assignment_split_guard(cur, history, row_id=current["target"]["keys"]["row_id"],
                                previous_revision=row["revision"], desired=row["before"], user=user)
                        continue
                    current_rows = await read_effects(cur, command, user)
                    related_cost = command.entity_type in {"off_process_cost", "off_process_payment"}
                    related_column = command.entity_type in {"custom_column", "custom_cell_value"}
                    related_budget = command.entity_type == "project_budget_version"
                    for current in current_rows:
                        history.rebase_guard(target=current["target"], previous_revision=row["revision"],
                                             revision=current["revision"], state=current["state"],
                                             row_state=current["row_state"],
                                             related=None if related_cost or related_column or related_budget
                                             or command.entity_type in {"split_row", "contract_row_override"} else current["related"])
                        if current["target"]["table"] == "split_rows":
                            await rebase_assignment_split_guard(cur, history, row_id=current["target"]["keys"]["row_id"],
                                previous_revision=row["revision"], desired=row["before"], user=user)
                    if related_cost or related_column or related_budget:
                        boundaries = [{"target": current["target"], "before_revision": row["revision"],
                                       "before": None if row["absent"] else row["before"],
                                       "before_versions": row["before_versions"]} for current in current_rows]
                    if related_cost:
                        await rebase_off_process_relations(cur, history, command, boundaries, current_rows, side="before", user=user)
                    if related_column:
                        rebase_column_relations(history, command, boundaries, current_rows, side="before")
                    if related_budget:
                        rebase_budget_relations(history, command, boundaries, current_rows, side="before")
                        await rebase_selection_versions(cur, history, command, boundaries, current_rows, side="before", user=user)
                # A record may have several structural roots and field edits in
                # any order. Its first structural boundary is the batch's
                # original topology; intermediate subtree boundaries are not.
                bridged_records = set()
                for action in actions:
                    for effect in action["effects"]:
                        target = effect["target"]
                        if not target.get("split_structure") or target.get("split_descendant"):
                            continue
                        record_id = effect["before_related"][0]["split_structure"]["record_id"]
                        if record_id in bridged_records:
                            continue
                        command = MutationDryRunRequest.model_validate(action["commands"][0])
                        current = structural_reads[(command.entity_id, command.operation)][0]
                        rebase_structure_relations(history, [effect], [current], side="before")
                        bridged_records.add(record_id)
            await save_history(cur, user, history)
            if changed:
                await publish_history_revision(cur, user, history, operation_id=operation_id,
                                               diagnostics_id=diagnostics_id)
            jobs = await coalesce_history_jobs(cur, responses)
            # Child responses expose only retained jobs, never cancelled duplicates.
            retained = {job["job_id"] for job in jobs}
            for response in responses:
                response.queued_jobs = [job for job in response.queued_jobs if job.job_id in retained]
            result = {"batch_id": body.idempotency_key, "history": history.public(), "queued_jobs": jobs,
                      "mutations": [response.model_dump(mode="json") for response in responses]}
            await cur.execute(
                """insert into business_mutation_batches(org_id,user_id,idempotency_key,request_hash,result)
                values(%s,%s,%s,%s,%s)""", (user.org_id, user.user_id, body.idempotency_key, digest, Jsonb(result)),
            )
            return result
