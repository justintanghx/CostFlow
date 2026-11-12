"""Atomic movement of authenticated users' retained business edit history."""

from __future__ import annotations

import hashlib
import json
import uuid
from copy import deepcopy

from .edit_history import load_history, publish_history_revision, save_history
from .edit_history_effects import check_effect_guards, inverse_command, read_effects
from .impact import ImpactGraph
from .models import MutationDryRunRequest
from .permissions import PermissionRule, check_business_permission, mutation_action
from .repository import MutationRejected, _entity_key


def request_hash(request):
    semantic = {key: value for key, value in request.items() if key != "actor_session_id"}
    return hashlib.sha256(json.dumps(semantic, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class TransactionPermissions:
    """Reuse the existing permission evaluator without taking another pool lease."""

    def __init__(self, cur, org_id):
        self.cur, self.org_id = cur, org_id

    async def permission_rules(self, *, user_id, action):
        await self.cur.execute(
            """select action,effect,coalesce(scope_type,'global') as scope_type,
            coalesce(scope_value,'') as scope_value from cloud_permission_rules
            where org_id=%s and subject_type='user' and subject_id=%s
              and action=%s and coalesce(is_deleted,0)=0""", (self.org_id, user_id, action),
        )
        return [PermissionRule(**dict(row)) for row in await self.cur.fetchall()]

    async def _profile(self, project_id):
        await self.cur.execute(
            """select project_type,cost_owner from cloud_project_profile
            where org_id=%s and project_id=%s and coalesce(is_deleted,0)=0""", (self.org_id, project_id),
        )
        return dict(await self.cur.fetchone() or {})

    async def project_type(self, *, project_id):
        return str((await self._profile(project_id)).get("project_type") or "")

    async def project_cost_owner(self, *, project_id):
        return str((await self._profile(project_id)).get("cost_owner") or "")


async def coalesce_history_jobs(cur, responses):
    """Keep one job per compatible dependency scope before the transaction publishes."""
    from psycopg.types.json import Jsonb

    grouped = {}
    for response in responses:
        for job in response.queued_jobs:
            extra_scope = {key: value for key, value in job.request_scope.items()
                           if key not in {"source_records", "financial_change", "requires_supplier_rollup"}}
            key = (job.job_type, job.source_key, job.source_batch_id,
                   json.dumps(extra_scope, sort_keys=True, separators=(",", ":")))
            if key not in grouped:
                grouped[key] = job.model_copy(deep=True)
                continue
            retained = grouped[key]
            for flag in ("financial_change", "requires_supplier_rollup"):
                retained.request_scope[flag] = (retained.request_scope.get(flag) is not False
                                                or job.request_scope.get(flag) is not False)
            retained.project_ids = (sorted(set(retained.project_ids) | set(job.project_ids))
                                    if retained.project_ids and job.project_ids else [])
            retained.cache_scopes = sorted(set(retained.cache_scopes) | set(job.cache_scopes))
            if "source_records" in retained.request_scope and "source_records" in job.request_scope:
                records = {json.dumps(row, sort_keys=True): row for row in
                           (*retained.request_scope["source_records"], *job.request_scope["source_records"])}
                retained.request_scope["source_records"] = [records[key] for key in sorted(records)]
            else:
                retained.request_scope.pop("source_records", None)
            await cur.execute(
                """update business_compute_jobs set status='cancelled',
                request_scope=request_scope || jsonb_build_object('_coalesced_into_job_id',%s::text)
                where job_id=%s and status='queued'""",
                (retained.job_id, job.job_id),
            )
            await cur.execute(
                """update business_compute_jobs set project_ids=%s,cache_scopes=%s,request_scope=%s
                where job_id=%s and status='queued'""",
                (Jsonb(retained.project_ids), Jsonb(retained.cache_scopes),
                 Jsonb(retained.request_scope), retained.job_id),
            )
    return [job.model_dump(mode="json") for job in grouped.values()]


async def move_history(repository, request, *, user, operation_id, diagnostics_id):
    from psycopg.types.json import Jsonb

    from .postgres_mutations import _require_project, read_authoritative_mutation
    from .postgres_repository import _authoritative_row_revision

    direction = request["direction"]
    key = request["idempotency_key"]
    digest = request_hash(request)
    conn = await repository._pool.acquire()
    async with conn:
        async with conn.cursor() as cur:
            history = await load_history(cur, user, lock=True)
            await cur.execute(
                """select request_hash,result from business_edit_history_moves
                where org_id=%s and user_id=%s and idempotency_key=%s""",
                (user.org_id, user.user_id, key),
            )
            existing = await cur.fetchone()
            if existing:
                if existing["request_hash"] != digest:
                    raise MutationRejected(409, "idempotency_payload_mismatch", "retry must use the original history request")
                return existing["result"]
            indices = history.selected(direction=direction, target_action_id=request["target_action_id"],
                                       expected_revision=request["expected_revision"])
            from .financial_ledger_accounting import lock_accounting_mutation_scopes

            selected_commands = [MutationDryRunRequest.model_validate(command)
                                 for index in indices for command in history.actions[index]["commands"]]
            if any(command.entity_type == "worker_master" for command in selected_commands):
                raise MutationRejected(
                    409, "edit_history_feature_retired",
                    "This history contains retired worker edits. Original rows remain archived; use Suppliers for new edits.",
                )
            master_projects = {command.entity_id for command in selected_commands if command.entity_type == "project_master"}
            projects = sorted({project for index in indices for project in history.actions[index]["project_ids"]})
            await lock_accounting_mutation_scopes(cur, selected_commands, user,
                                                 extra_project_ids=projects, allow_deleted_projects=master_projects)
            for project in projects:
                await _require_project(cur, project, user, allow_deleted=project in master_projects)
            responses = []
            side, expected_side = ("before", "after") if direction == "undo" else ("after", "before")
            for index in indices:
                action = history.actions[index]
                command_indices = range(len(action["commands"]))
                if direction == "undo":
                    command_indices = reversed(command_indices)
                for command_index in command_indices:
                    original = MutationDryRunRequest.model_validate(action["commands"][command_index])
                    decision = await check_business_permission(
                        TransactionPermissions(cur, user.org_id), user,
                        action=mutation_action(original.operation, original.entity_type),
                        project_ids=list(action["project_ids"]),
                    )
                    if not decision.allowed:
                        raise MutationRejected(403, "edit_history_permission_denied", "you can no longer edit a selected record")
                    effects = [effect for effect in action["effects"] if effect["command_index"] == command_index]
                    if not effects:
                        continue
                    from .financial_ledger_accounting import lock_accounting_mutation_scope

                    await lock_accounting_mutation_scope(cur, original, user)
                    current = await read_effects(cur, original, user, lock=True, recorded_effects=effects)
                    check_effect_guards(current, effects, side=expected_side)
                    replay = inverse_command(original, effects, side=side)
                    entity_key = _entity_key(replay, user_id=user.user_id)
                    await cur.execute("select revision from business_revisions where entity_key=%s", (entity_key,))
                    revision_row = await cur.fetchone()
                    revision = (int(revision_row["revision"]) if revision_row else
                                _authoritative_row_revision(await read_authoritative_mutation(cur, replay, user=user)))
                    child_id = uuid.uuid5(uuid.NAMESPACE_URL,
                                         f"costflow-history:{user.org_id}:{user.user_id}:{key}:{index}:{command_index}").hex
                    body = replay.model_copy(update={
                        "base_revision": revision, "expected_revision": revision,
                        "client_mutation_id": child_id, "idempotency_key": child_id,
                        "actor_session_id": request.get("actor_session_id", ""),
                    })
                    response = await repository._commit_mutation_in_transaction(
                        cur, body, user=user, impact=ImpactGraph().resolve(body.operation, body.entity_type),
                        operation_id=operation_id, diagnostics_id=diagnostics_id,
                        restore={"effects": effects, "side": side, "original": original,
                                 "authorized_project_ids": tuple(action["project_ids"])},
                    )
                    responses.append(response)
                    updated = await read_effects(cur, original, user, recorded_effects=effects)
                    from .split_structure_history import rebase_structure_relations

                    rebase_structure_relations(history, effects, updated, side=side)
                    from .off_process_edit_history import rebase_off_process_relations

                    await rebase_off_process_relations(cur, history, original, effects, updated, side=side, user=user)
                    from .custom_column_history import rebase_column_relations

                    rebase_column_relations(history, original, effects, updated, side=side)
                    from .budget_edit_history import rebase_budget_relations

                    rebase_budget_relations(history, original, effects, updated, side=side)
                    from .budget_move_history import rebase_move_relations

                    await rebase_move_relations(cur, history, original, effects, updated, side=side, user=user)
                    from .budget_selection_history import rebase_selection_versions

                    await rebase_selection_versions(cur, history, original, effects, updated, side=side, user=user)
                    if original.entity_type == "split_row":
                        from .contract_edit_history import rebase_assignment_split_guard

                        for effect in effects:
                            if effect["target"]["table"] == "split_rows":
                                await rebase_assignment_split_guard(cur, history, row_id=effect["target"]["keys"]["row_id"],
                                    previous_revision=effect[f"{side}_revision"], desired=effect[side], user=user)
                    for effect, row in zip(effects, updated, strict=True):
                        # Bridge only the exact original boundary of this action.
                        boundary_revision = effect[f"{side}_revision"]
                        history.rebase_guard(target=effect["target"], previous_revision=boundary_revision,
                                             revision=row["revision"], state=effect[side],
                                             row_state=row["row_state"],
                                             related=None if original.entity_type in {
                                                 "off_process_cost", "off_process_payment", "custom_column", "custom_cell_value", "project_budget_version", "split_row", "contract_row_override"}
                                             else row["related"])
                        effect["guard_revision"] = row["revision"]
                        effect["related"] = deepcopy(row["related"])
                        effect[f"{side}_revision"] = row["revision"]
                # Sequential cursor movement exists only in the transaction's
                # private state; any later conflict rolls every write back.
                history.cursor = index if direction == "undo" else index + 1
            history.revision += 1
            await save_history(cur, user, history)
            await publish_history_revision(cur, user, history, operation_id=operation_id, diagnostics_id=diagnostics_id)
            jobs = await coalesce_history_jobs(cur, responses)
            retained_job_ids = {job["job_id"] for job in jobs}
            for response in responses:
                response.queued_jobs = [job for job in response.queued_jobs if job.job_id in retained_job_ids]
            result = {"history": history.public(), "direction": direction,
                      "restored_actions": len(indices), "queued_jobs": jobs,
                      "mutations": [response.model_dump(mode="json") for response in responses]}
            await cur.execute(
                """insert into business_edit_history_moves(org_id,user_id,idempotency_key,request_hash,result)
                values(%s,%s,%s,%s,%s)""", (user.org_id, user.user_id, key, digest, Jsonb(result)),
            )
            return result
