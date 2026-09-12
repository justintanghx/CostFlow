"""Typed persisted project rollups for the production compute worker."""

from __future__ import annotations

import json
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .canonical_cost_facts import canonical_flow_cost_facts_cte
from .change_events import canonical_content_hash
from .currency import BASE_CURRENCY
from .dependency_scopes import lock_projection_scope, validate_projection_scope
from .financial_authority import (
    FinancialAuthorityError,
    P1ProjectFinancialFacts,
    calculate_p1_project_financial_facts,
    require_single_current_budget_versions,
)
from .flow_leaf_projection import source_record_scope
from .job_control import checkpoint_job
from .postgres_mutations import source_project_tokens
from .postgres_read_models import (
    YES_VALUE,
    _effective_show_in_cost_summary,
    _project_info_values,
    _project_is_sub_row,
    _summary_values,
)

ORG_ID = "local"
PROJECT_ROLLUP_JOB_TYPE = "recalculate_project_rollups"
PROJECT_ROLLUP_KEY = "project_rollup"
COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION = (
    "costflow.project_cost_code_financial_fact.v12"
)
_COST_CODE_OVERRIDE_FIELDS = frozenset(
    {"incurred", "incurred_manual", "unincurred", "unincurred_remark"}
)


@dataclass(frozen=True)
class ProjectRollupResult:
    output_revision: int
    row_count: int


@dataclass(frozen=True)
class PreparedProjectRollup:
    project_ids: tuple[str, ...]
    values_by_project: dict[str, dict[str, Any]]
    copy_forward: bool = False
    replay: ProjectRollupResult | None = None
    financial_changed: bool = True


async def prepare_project_rollup(cur: Any, job: dict[str, Any], *, full_scope: bool = False) -> PreparedProjectRollup:
    """Calculate project facts before taking the final publication counter lock."""
    guard = await lock_projection_scope(cur, job)
    if full_scope and not guard.scope.global_write:
        raise RuntimeError("complete project preparation requires the organization input guard")
    return await prepare_project_rollup_inputs(cur, job, full_scope=full_scope)


async def prepare_project_rollup_inputs(cur: Any, job: dict[str, Any], *, full_scope: bool = False) -> PreparedProjectRollup:
    """Read financial inputs in the worker's read-only preparation transaction.

    The deferred worker validates the complete captured input vector in a new
    transaction before publishing this result. This function takes no business
    locks and writes no domain state; the eager entry retains its input guard.
    """
    job_id = str(job.get("job_id") or "").strip()
    project_ids = () if full_scope else _project_ids(job)
    from .dependency_scopes import projection_write_projects

    exact_projects = projection_write_projects(job)
    if not full_scope and exact_projects == ():
        return PreparedProjectRollup(project_ids=(), values_by_project={}, copy_forward=True)
    scoped_source_records = source_record_scope(job)
    await checkpoint_job(job, stage="project_rollups", current=0, total=1)
    await cur.execute(
        """
        select output_revision, row_count
        from business_project_rollup_outputs
        where job_id=%s
        """,
        (job_id,),
    )
    replay = await cur.fetchone()
    if replay is not None:
        return PreparedProjectRollup(project_ids=(), values_by_project={}, replay=ProjectRollupResult(
            output_revision=int(replay.get("output_revision") or 0),
            row_count=int(replay.get("row_count") or 0),
        ))

    if scoped_source_records is not None:
        operation_id = str(job.get("operation_id") or "").strip()
        if (job.get("request_scope") or {}).get("requires_supplier_rollup") is not False:
            await cur.execute(
                """select output_revision from business_compute_jobs
                where operation_id=%s and job_type='recalculate_supplier_rollups'
                  and status='succeeded' and output_revision is not null
                order by finished_at desc,job_id
                limit 1""",
                (operation_id,),
            )
            upstream = await cur.fetchone()
            if upstream is None:
                raise RuntimeError(
                    "project rollup requires this operation's persisted supplier rollup"
                )
        await cur.execute(
            """select project_ids,request_scope from business_compute_jobs
            where job_id=%s and operation_id=%s""",
            (job_id, operation_id),
        )
        persisted_job = await cur.fetchone()
        if persisted_job is None or source_record_scope(persisted_job) is None:
            raise RuntimeError("scoped project rollup lost its persisted record scope")
        # The dependency guard includes projects whose saved ledgers reference
        # these records. Persisted scope is deliberately updated only at finish.
        project_ids = () if full_scope else _project_ids(job)
        scoped_source_records = source_record_scope(persisted_job)

    if scoped_source_records is not None and not project_ids and not full_scope:
        return PreparedProjectRollup(project_ids=(), values_by_project={}, copy_forward=True)

    if not full_scope and (job.get("request_scope") or {}).get("financial_change") is False:
        return await _prepare_project_note_refresh(cur, project_ids)

    await cur.execute(
        """
        select
          p.project_id,
          coalesce(nullif(p.project_number,''),p.project_id) as project_number,
          p.project_name,
          p.raw_json as project_raw_json,
          coalesce(pm_rev.revision,p.revision,0) as project_revision,
          pp.project_type, pp.cost_owner, pp.latest_progress, pp.area_type,
          pp.house_type, pp.floor_count, pp.construction_type, pp.zone,
          pp.occupancy_group, pp.plot_area, pp.main_living_area,
          pp.main_floor_1_area, pp.main_floor_2_area, pp.main_floor_3_area,
          pp.main_garage_area, pp.main_porch_area, pp.main_balcony_deck_area,
          pp.main_exterior_wall_area, pp.main_roof_area, pp.adu_living_area,
          pp.adu_garage_area, pp.adu_porch_area, pp.adu_balcony_deck_area,
          pp.adu_exterior_wall_area, pp.adu_roof_area, pp.show_in_cost_summary,
          coalesce(profile_rev.revision,pp.revision,0) as profile_revision,
          coalesce(pending_rev.revision,0) as override_pending_cost_revision,
          coalesce(pending_note_rev.revision,0) as override_pending_cost_note_revision,
          pending_override.override_value as override_pending_cost,
          pending_note_override.override_value as override_pending_cost_note,
          coalesce(pending_override.revision,0) as override_pending_cost_row_revision,
          coalesce(pending_note_override.revision,0)
            as override_pending_cost_note_row_revision
        from cloud_project_master p
        left join cloud_project_profile pp
          on pp.org_id=p.org_id and pp.project_id=p.project_id
         and coalesce(pp.is_deleted,0)=0
        left join business_revisions pm_rev
          on pm_rev.entity_key='project_master:' || p.project_id
        left join business_revisions profile_rev
          on profile_rev.entity_key='project_profile:' || p.project_id
        left join business_revisions pending_rev
          on pending_rev.entity_key=
             'project_cost_override:' || p.project_id || ':override_pending_cost'
        left join business_revisions pending_note_rev
          on pending_note_rev.entity_key=
             'project_cost_override:' || p.project_id || ':override_pending_cost_note'
        left join cloud_project_cost_overrides pending_override
          on pending_override.org_id=p.org_id
         and pending_override.project_id=p.project_id
         and pending_override.field_key='override_pending_cost'
         and coalesce(pending_override.is_deleted,0)=0
        left join cloud_project_cost_overrides pending_note_override
          on pending_note_override.org_id=p.org_id
         and pending_note_override.project_id=p.project_id
         and pending_note_override.field_key='override_pending_cost_note'
         and coalesce(pending_note_override.is_deleted,0)=0
        where p.org_id=%s and coalesce(p.is_deleted,0)=0
          and (cardinality(%s::text[])=0 or p.project_id=any(%s::text[]))
        order by coalesce(nullif(p.project_number,''),p.project_id),p.project_name
        """,
        (
            ORG_ID,
            list(project_ids),
            list(project_ids),
        ),
    )
    source_rows = [dict(row) for row in await cur.fetchall()]
    # The persisted project rollup is shared financial authority for FLOW,
    # payment, metrics and every project-scoped view.  ``show_in_cost_summary``
    # is a presentation choice, not permission to omit a project from that
    # authority.  Persist every active project (including project sub-rows) and
    # let ``cost_summary()`` apply the display flag when it publishes that view.
    active_rows = source_rows
    active_project_ids = tuple(
        str(row.get("project_id") or "").strip()
        for row in active_rows
        if str(row.get("project_id") or "").strip()
    )
    (
        financial_by_project,
        budget_version_ids,
        row_counts_by_project_code,
        budget_allocations,
    ) = (
        await _load_p1_project_financial_facts(cur, active_project_ids)
    )
    source_tokens_by_project = await _load_summary_source_project_tokens(
        cur,
        active_project_ids,
    )

    values_by_project: dict[str, dict[str, Any]] = {}
    total_rows = max(1, len(active_rows))
    for index, row in enumerate(active_rows, start=1):
        if index % 100 == 0 or index == len(active_rows):
            await checkpoint_job(
                job,
                stage="project_rollups",
                current=index,
                total=total_rows,
            )
        project_id = str(row.get("project_id") or "").strip()
        facts = financial_by_project[project_id]
        info = _project_info_values(row)
        values = _summary_values(
            row,
            info=info,
            budget_amount=float(facts.budget),
            incurred_amount=float(facts.incurred),
            paid_amount=float(facts.paid),
            pending_cost_override=facts.pending,
            pending_cost_note=row.get("override_pending_cost_note"),
        )
        values["summary_show_in_cost_summary"] = bool(
            not _project_is_sub_row(row)
            and _effective_show_in_cost_summary(row) == YES_VALUE
        )
        values["summary_source_project_tokens"] = list(
            source_tokens_by_project.get(project_id, ())
        )
        # Pending, dynamic, overrun, and surplus are formula facts.  Legacy
        # project-level pending overrides remain stored for audit but do not
        # participate in the current financial result.
        values["summary_budget_overrun"] = float(facts.overrun)
        values["summary_budget_surplus"] = float(facts.surplus)
        values["financial_authority_profile"] = "calculation_2_2_0_p1"
        values["financial_by_cost_code_schema_version"] = (
            COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
        )
        budget_allocation = budget_allocations[project_id]
        values["budget_cost_code_allocation_state"] = budget_allocation.state
        values["budget_cost_code_allocation_strategy"] = budget_allocation.strategy
        values["budget_source_declared_total"] = budget_allocation.source_declared_total
        values["budget_cost_code_allocation_total"] = budget_allocation.allocated_total
        values["budget_cost_code_allocation_missing_requirements"] = list(
            budget_allocation.missing_requirements
        )
        values["budget_version_id"] = budget_version_ids[project_id]
        values["budget_contribution_diagnostics"] = budget_allocation.diagnostics
        values["financial_by_cost_code"] = [
            {
                **code_row,
                "row_count": row_counts_by_project_code.get(
                    (project_id, str(code_row.get("cost_code") or "")),
                    0,
                ),
            }
            for code_row in facts.cost_codes
        ]
        values["currency"] = BASE_CURRENCY
        values_by_project[project_id] = values
    return PreparedProjectRollup(project_ids=project_ids, values_by_project=values_by_project)


async def _prepare_project_note_refresh(cur: Any, project_ids: tuple[str, ...]) -> PreparedProjectRollup:
    """Refresh typed note text and edit revisions on verified prior amounts."""
    if not project_ids:
        raise FinancialAuthorityError("note refresh requires scoped prior financial authority")
    await cur.execute(
        """select current.project_id,current.values,current.output_revision
        from business_project_financial_current_read current
        join cloud_project_master project on project.org_id=current.org_id
          and project.project_id=current.project_id and coalesce(project.is_deleted,0)=0
        join business_projection_revisions counter on counter.projection_key='project_rollup'
          and counter.revision=current.output_revision
        join business_project_financial_snapshot_read snapshot on snapshot.org_id=current.org_id
          and snapshot.project_id=current.project_id and snapshot.output_revision=current.output_revision
          and snapshot.values=current.values
        where current.org_id=%s and current.project_id=any(%s::text[]) order by current.project_id""",
        (ORG_ID, list(project_ids)),
    )
    rows = await cur.fetchall()
    if {str(row["project_id"]) for row in rows} != set(project_ids):
        raise FinancialAuthorityError("note refresh has no complete prior financial authority")
    values_by_project = {}
    for row in rows:
        values = deepcopy(_json_object(row["values"]))
        revision = int(values.get("financial_output_revision", row["output_revision"]) or 0)
        if (revision <= 0 or values.get("financial_by_cost_code_schema_version")
                != COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION or not isinstance(values.get("financial_by_cost_code"), list)):
            raise FinancialAuthorityError("note refresh has stale prior financial authority")
        values["financial_output_revision"] = revision
        values_by_project[str(row["project_id"])] = values
    await cur.execute(
        """select project_id,override_value from cloud_project_cost_overrides
        where org_id=%s and project_id=any(%s::text[])
          and field_key='override_pending_cost_note' and coalesce(is_deleted,0)=0""",
        (ORG_ID, list(project_ids)),
    )
    project_notes = {str(row["project_id"]): str(row.get("override_value") or "") for row in await cur.fetchall()}
    await cur.execute(
        """select project_id,cost_code,field_key,override_value,revision from cloud_cost_code_overrides
        where org_id=%s and project_id=any(%s::text[])
          and field_key='unincurred_remark' and coalesce(is_deleted,0)=0 order by project_id,cost_code""",
        (ORG_ID, list(project_ids)),
    )
    code_notes = _cost_code_overrides_by_project(project_ids, [dict(row) for row in await cur.fetchall()])
    for project_id, values in values_by_project.items():
        values["summary_pending_cost_note"] = project_notes.get(project_id, "")
        for fact in values["financial_by_cost_code"]:
            note = code_notes.get(project_id, {}).get(str(fact.get("cost_code") or ""), {}).get("unincurred_remark")
            fact["pending_remark"] = "" if note is None else note["value"]
            fact["pending_remark_override_value"] = None if note is None else note["value"]
            fact["pending_remark_override_revision"] = 0 if note is None else note["revision"]
    return PreparedProjectRollup(project_ids=project_ids, values_by_project=values_by_project, financial_changed=False)


async def publish_prepared_project_rollup(cur: Any, job: dict[str, Any], prepared: PreparedProjectRollup,
                                          *, input_proofs_by_project=None, previous_values_by_project=None) -> ProjectRollupResult:
    """Merge the prepared scope into the latest complete snapshot atomically."""
    from .postgres_bulk import execute_values

    await validate_projection_scope(cur, job["_dependency_guard"])
    if prepared.replay is not None:
        return prepared.replay
    job_id = str(job.get("job_id") or "").strip()
    project_ids = prepared.project_ids
    proof_columns = ",input_proof,input_hash" if input_proofs_by_project is not None else ""
    if input_proofs_by_project is not None:
        if set(input_proofs_by_project) != set(prepared.values_by_project):
            raise RuntimeError("sealed project inputs do not match the calculated scope")
        for project_id, sealed in input_proofs_by_project.items():
            proof = sealed.get("proof") if isinstance(sealed, dict) else None
            if (not isinstance(proof, dict) or proof.get("project_id") != project_id
                    or proof.get("org_id") != ORG_ID or proof.get("schema_version") not in (1, 2)
                    or canonical_content_hash(proof) != sealed.get("hash")):
                raise RuntimeError("sealed project inputs have an invalid identity")
    await cur.execute(
        """
        insert into business_projection_revisions(projection_key,revision,updated_at)
        values(%s,0,now()) on conflict(projection_key) do nothing
        """,
        (PROJECT_ROLLUP_KEY,),
    )
    await cur.execute(
        """
        select revision from business_projection_revisions
        where projection_key=%s for update
        """,
        (PROJECT_ROLLUP_KEY,),
    )
    current = await cur.fetchone()
    current_revision = int((current or {}).get("revision") or 0)
    output_revision = current_revision + 1

    if prepared.copy_forward:
        if current_revision <= 0:
            raise RuntimeError(
                "scoped project rollup without affected projects requires a prior output"
            )
        await cur.execute(
            """select project_ids,row_count,content_hash
            from business_project_rollup_outputs
            where output_revision=%s""",
            (current_revision,),
        )
        prior_output = await cur.fetchone()
        if prior_output is None or not str(prior_output.get("content_hash") or "").strip():
            raise RuntimeError(
                "scoped project rollup without affected projects requires a verified prior output"
            )
        prior_project_ids = prior_output.get("project_ids")
        if isinstance(prior_project_ids, str):
            try:
                prior_project_ids = json.loads(prior_project_ids)
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    "scoped project rollup prior project identity is invalid"
                ) from exc
        if not isinstance(prior_project_ids, list) or any(
            not isinstance(item, str) or not item.strip() for item in prior_project_ids
        ):
            raise RuntimeError("scoped project rollup prior project identity is invalid")
        await cur.execute(
            f"""insert into business_project_rollup_snapshot_rows(
              output_revision,org_id,project_id,values,created_at{proof_columns}
            )
            select %s,org_id,project_id,values,now(){proof_columns}
            from business_project_rollup_snapshot_rows
            where output_revision=%s and org_id=%s""",
            (output_revision, current_revision, ORG_ID),
        )
        copied_rows = int(getattr(cur, "rowcount", 0) or 0)
        if copied_rows != int(prior_output.get("row_count") or 0):
            raise RuntimeError("scoped project rollup copy-forward row count mismatch")
        await cur.execute(
            """select project_id,values
            from business_project_rollup_snapshot_rows
            where output_revision=%s and org_id=%s
            order by project_id""",
            (output_revision, ORG_ID),
        )
        copied_identity = [
            {
                "project_id": str(row.get("project_id") or ""),
                "values": _json_object(row.get("values")),
            }
            for row in await cur.fetchall()
        ]
        prior_content_hash = str(prior_output.get("content_hash") or "")
        if canonical_content_hash(copied_identity) != prior_content_hash:
            raise RuntimeError("scoped project rollup copy-forward content hash mismatch")
        for item in copied_identity:
            item["values"].setdefault("financial_output_revision", current_revision)
        copied_content_hash = canonical_content_hash(copied_identity)
        await cur.execute(
            """update business_project_rollup_snapshot_rows
            set values=values || jsonb_build_object('financial_output_revision',%s::bigint)
            where output_revision=%s and org_id=%s
              and not (values ? 'financial_output_revision')""",
            (current_revision, output_revision, ORG_ID),
        )
        await cur.execute(
            """update business_project_rollup_rows
            set values=case when values ? 'financial_output_revision' then values
              else values || jsonb_build_object('financial_output_revision',output_revision) end,
              output_revision=%s,updated_at=now()
            where org_id=%s""",
            (output_revision, ORG_ID),
        )
        if int(getattr(cur, "rowcount", 0) or 0) != copied_rows:
            raise RuntimeError("scoped project rollup current row count mismatch")
        await cur.execute(
            """update business_projection_revisions set revision=%s,updated_at=now()
            where projection_key=%s and revision=%s""",
            (output_revision, PROJECT_ROLLUP_KEY, current_revision),
        )
        if int(getattr(cur, "rowcount", 0) or 0) != 1:
            raise RuntimeError("stale project rollup cannot advance the current pointer")
        await cur.execute(
            """insert into business_project_rollup_outputs(
              output_revision,job_id,job_type,project_ids,row_count,created_at,content_hash
            ) values(%s,%s,%s,%s::jsonb,%s,now(),%s)""",
            (
                output_revision,
                job_id,
                PROJECT_ROLLUP_JOB_TYPE,
                json.dumps(prior_project_ids, separators=(",", ":")),
                copied_rows,
                copied_content_hash,
            ),
        )
        return ProjectRollupResult(output_revision=output_revision, row_count=copied_rows)

    if project_ids:
        proof_values = ",prior.input_proof,prior.input_hash" if input_proofs_by_project is not None else ""
        proof_join = ("left join business_project_rollup_snapshot_rows prior "
                      "on prior.output_revision=current_rows.output_revision "
                      "and prior.org_id=current_rows.org_id and prior.project_id=current_rows.project_id"
                      if input_proofs_by_project is not None else "")
        await cur.execute(
            f"""
            insert into business_project_rollup_snapshot_rows(
              output_revision,org_id,project_id,values,created_at{proof_columns}
            )
            select %s,current_rows.org_id,current_rows.project_id,
              case when current_rows.values ? 'financial_output_revision' then current_rows.values
              else current_rows.values || jsonb_build_object(
                'financial_output_revision',current_rows.output_revision) end,now(){proof_values}
            from business_project_rollup_rows current_rows
            {proof_join}
            where current_rows.org_id=%s
              and current_rows.project_id<>all(%s::text[])
            on conflict(output_revision,org_id,project_id) do nothing
            """,
            (output_revision, ORG_ID, list(project_ids)),
        )

    previous_values = {}
    if input_proofs_by_project is not None and prepared.values_by_project:
        if previous_values_by_project is not None:
            # The two-phase caller has compared these exact values under its
            # fresh input guard, including a concurrent disjoint F advance.
            previous_values = previous_values_by_project
        else:
            await cur.execute("select project_id,values from business_project_rollup_rows "
                              "where org_id=%s and project_id=any(%s::text[])",
                              (ORG_ID, list(prepared.values_by_project)))
            previous_values = {str(row["project_id"]): _json_object(row["values"]) for row in await cur.fetchall()}
    proof_values = ",%s::jsonb,%s" if input_proofs_by_project is not None else ""
    insert_sql = f"""insert into business_project_rollup_snapshot_rows(
        output_revision,org_id,project_id,values,created_at{proof_columns}
      ) values{{values}}"""
    row_template = f"(%s,%s,%s,%s::jsonb,now(){proof_values})"
    pending_rows = []
    for project_id, values in prepared.values_by_project.items():
        if prepared.financial_changed:
            previous = previous_values.get(project_id, {})
            same_values = (bool(previous) and
                {key: value for key, value in previous.items() if key != "financial_output_revision"} ==
                {key: value for key, value in values.items() if key != "financial_output_revision"})
            financial_revision = (int(previous.get("financial_output_revision") or 0)
                                  if same_values else output_revision)
            values = {**values, "financial_output_revision": financial_revision or output_revision}
        sealed = (input_proofs_by_project or {}).get(project_id)
        parameters = (output_revision, ORG_ID, project_id,
                      json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"))) + (
                          (json.dumps(sealed["proof"], ensure_ascii=False, sort_keys=True,
                                      separators=(",", ":")), sealed["hash"]) if sealed else ())
        if input_proofs_by_project is None:
            await cur.execute(insert_sql.replace("{values}", row_template), parameters)
        else:
            pending_rows.append(parameters)
            if len(pending_rows) == 100:
                await execute_values(cur, insert_sql, pending_rows, template=row_template)
                pending_rows.clear()
    if pending_rows:
        await execute_values(cur, insert_sql, pending_rows, template=row_template)

    await cur.execute(
        """
        select project_id,values
        from business_project_rollup_snapshot_rows
        where output_revision=%s and org_id=%s
        order by project_id
        """,
        (output_revision, ORG_ID),
    )
    snapshot_rows = [dict(row) for row in await cur.fetchall()]
    snapshot_identity = [
        {
            "project_id": str(row.get("project_id") or ""),
            "values": _json_object(row.get("values")),
        }
        for row in snapshot_rows
    ]
    content_hash = canonical_content_hash(snapshot_identity)
    snapshot_project_ids = tuple(item["project_id"] for item in snapshot_identity)

    if project_ids:
        await cur.execute(
            """
            delete from business_project_rollup_rows
            where org_id=%s and project_id=any(%s::text[])
            """,
            (ORG_ID, list(project_ids)),
        )
        await cur.execute(
            """
            insert into business_project_rollup_rows(
              org_id,project_id,values,output_revision,updated_at
            )
            select org_id,project_id,values,output_revision,now()
            from business_project_rollup_snapshot_rows
            where output_revision=%s and org_id=%s
              and project_id=any(%s::text[])
            """,
            (output_revision, ORG_ID, list(project_ids)),
        )
    else:
        await cur.execute(
            "delete from business_project_rollup_rows where org_id=%s",
            (ORG_ID,),
        )
        await cur.execute(
            """
            insert into business_project_rollup_rows(
              org_id,project_id,values,output_revision,updated_at
            )
            select org_id,project_id,values,output_revision,now()
            from business_project_rollup_snapshot_rows
            where output_revision=%s and org_id=%s
            """,
            (output_revision, ORG_ID),
        )

    await cur.execute(
        """update business_project_rollup_rows
        set values=case when values ? 'financial_output_revision' then values
          else values || jsonb_build_object('financial_output_revision',output_revision) end,
          output_revision=%s,updated_at=now()
        where org_id=%s""",
        (output_revision, ORG_ID),
    )

    await cur.execute(
        """
        update business_projection_revisions set revision=%s,updated_at=now()
        where projection_key=%s and revision=%s
        """,
        (output_revision, PROJECT_ROLLUP_KEY, output_revision - 1),
    )
    if int(getattr(cur, "rowcount", 0) or 0) != 1:
        raise RuntimeError("stale project rollup cannot advance the current pointer")
    await cur.execute(
        """
        insert into business_project_rollup_outputs(
          output_revision,job_id,job_type,project_ids,row_count,created_at,content_hash
        ) values(%s,%s,%s,%s::jsonb,%s,now(),%s)
        """,
        (
            output_revision,
            job_id,
            PROJECT_ROLLUP_JOB_TYPE,
            json.dumps(list(snapshot_project_ids), separators=(",", ":")),
            len(snapshot_rows),
            content_hash,
        ),
    )
    return ProjectRollupResult(output_revision=output_revision, row_count=len(snapshot_rows))


async def rebuild_project_rollup(cur: Any, job: dict[str, Any]) -> ProjectRollupResult:
    """Compatibility entry for callers using the complete projection handler."""
    await lock_projection_scope(cur, job)
    prepared = await prepare_project_rollup(cur, job)
    return await publish_prepared_project_rollup(cur, job, prepared)


async def _load_summary_source_project_tokens(
    cur: Any,
    project_ids: tuple[str, ...],
) -> dict[str, tuple[str, ...]]:
    """Derive each summary row's source tokens from the current flow authority."""
    if not project_ids:
        return {}
    await cur.execute(
        """
        with scoped_flow as materialized (
          select distinct org_id,source_key,record_key,recognized_project_id
          from business_flow_projection_leaf_rows
          where org_id=%s and is_leaf=true
            and recognized_project_id=any(%s::text[])
            and recognized_project_state in
                ('confirmed','suggested','manual_override','user')
        )
        select flow.recognized_project_id as project_id,
          source.desc_project,source.desc_project_addr,source.sw_project_addr,
          source.raw_json
        from scoped_flow flow
        join source_transactions source
          on source.org_id=flow.org_id
         and source.source_key=flow.source_key
         and source.record_key=flow.record_key
        where coalesce(source.is_deleted,0)=0
        order by flow.recognized_project_id,flow.source_key,flow.record_key
        """,
        (ORG_ID, list(project_ids)),
    )
    tokens_by_project: dict[str, dict[str, str]] = defaultdict(dict)
    for source in await cur.fetchall():
        row = dict(source)
        project_id = str(row.get("project_id") or "").strip()
        if not project_id:
            continue
        for token in source_project_tokens(row):
            clean = str(token or "").strip()
            if clean:
                tokens_by_project[project_id].setdefault(clean.casefold(), clean)
    return {
        project_id: tuple(
            value
            for _folded, value in sorted(tokens.items(), key=lambda item: item[0])
        )
        for project_id, tokens in tokens_by_project.items()
    }


async def _load_p1_project_financial_facts(
    cur: Any,
    project_ids: tuple[str, ...],
) -> tuple[
    dict[str, P1ProjectFinancialFacts],
    dict[str, str],
    dict[tuple[str, str], int],
    dict[str, Any],
]:
    """Load one set-based P1 fact set for rollups and report snapshots."""

    if not project_ids:
        return {}, {}, {}, {}

    await cur.execute(
        """
        select project_id,version_id,budget_amount,snapshot_json,
               column_label_map_json,recognized_json,summary_row_index,
               summary_row_manual,is_current,is_deleted,source_sheet_name
        from cloud_project_budget_versions
        where org_id=%s and project_id=any(%s::text[])
          and is_current=1 and coalesce(is_deleted,0)=0
        order by project_id,version_id
        """,
        (ORG_ID, list(project_ids)),
    )
    current_budgets = require_single_current_budget_versions(
        project_ids,
        [dict(row) for row in await cur.fetchall()],
    )

    await cur.execute(
        f"""
        with {canonical_flow_cost_facts_cte()}
        select fact.project_id,fact.cost_code,
               coalesce(override.contract_ids_json,
                        attribution.contract_ids_json,'[]') as contract_ids_json,
               sum(fact.split_amount) as paid_amount,count(*) as row_count
        from canonical_flow_cost_facts fact
        left join cloud_contract_row_overrides override
          on override.org_id=fact.org_id and override.row_id=fact.row_id
         and coalesce(override.is_deleted,0)=0
        left join business_contract_attribution_rows attribution
          on attribution.org_id=fact.org_id and attribution.row_id=fact.row_id
         and attribution.project_id=fact.project_id
        where fact.project_id=any(%s::text[])
          and fact.include_in_dynamic='yes'
        group by fact.project_id,fact.cost_code,
                 coalesce(override.contract_ids_json,attribution.contract_ids_json,'[]')
        order by project_id,cost_code
        """,
        (ORG_ID, list(project_ids)),
    )
    flow_rows = [dict(row) for row in await cur.fetchall()]

    await cur.execute(
        """
        select parent.project_id,
               coalesce(nullif(parent.cost_code,''),'(unrecognized)') as cost_code,
               coalesce(nullif(parent.raw_json,'')::jsonb->'contract_ids','[]'::jsonb)
                 as contract_ids_json,
               sum(coalesce(nullif(parent.amount,''),'0')::numeric) as incurred_amount,
               sum(coalesce(payments.paid_amount,0)) as paid_amount,
               count(*) as row_count
        from cloud_off_process_cost parent
        left join (
          select off_process_cost_id,sum(amount) as paid_amount
          from cloud_off_process_payments
          where org_id=%s and coalesce(is_deleted,0)=0
          group by off_process_cost_id
        ) payments on payments.off_process_cost_id=parent.off_process_cost_id
        where parent.org_id=%s and parent.project_id=any(%s::text[])
          and coalesce(parent.is_deleted,0)=0
          and lower(btrim(coalesce(parent.include_in_dynamic,'')))
              not in ('no','false','0','否')
        group by parent.project_id,
                 coalesce(nullif(parent.cost_code,''),'(unrecognized)'),
                 coalesce(nullif(parent.raw_json,'')::jsonb->'contract_ids','[]'::jsonb)
        order by parent.project_id,cost_code
        """,
        (ORG_ID, ORG_ID, list(project_ids)),
    )
    off_process_rows = [dict(row) for row in await cur.fetchall()]

    await cur.execute(
        """
        select code,description,desc_zh,scope_en,scope_zh,level,sort_index
        from cloud_cost_code_dict
        where org_id=%s and coalesce(is_deleted,0)=0
        order by sort_index,code
        """,
        (ORG_ID,),
    )
    cost_code_rows = [dict(row) for row in await cur.fetchall()]

    await cur.execute(
        """
        select c.id as contract_id,c.contract_name,
               coalesce(override_vendor.vendor_name,imported_vendor.vendor_name,
                        c.vendor_name) as vendor_name,
               c.contract_amount,c.signed_date,c.contracting_method,
               c.award_status,c.project_id as contract_project_id,
               l.id as line_id,l.project_id as line_project_id,
               l.scope_cost_code,l.split_amount,
               l.raw_json as line_raw_json
        from cloud_contract_ledger c
        left join cloud_contract_ledger_lines l
          on l.org_id=c.org_id and l.contract_id=c.id
         and coalesce(l.is_deleted,0)=0
        left join cloud_custom_cell_values vendor_override
          on vendor_override.org_id=c.org_id
         and vendor_override.view_key='contract_ledger'
         and vendor_override.row_key=c.id
         and vendor_override.column_key='recognized_vendor_id'
         and coalesce(vendor_override.is_deleted,0)=0
        left join cloud_vendor_master override_vendor
          on override_vendor.org_id=c.org_id
         and override_vendor.vendor_id=vendor_override.value
         and coalesce(override_vendor.is_deleted,0)=0
        left join cloud_vendor_master imported_vendor
          on imported_vendor.org_id=c.org_id
         and imported_vendor.vendor_id=c.vendor_id
         and coalesce(imported_vendor.is_deleted,0)=0
        where c.org_id=%s and coalesce(c.is_deleted,0)=0
          and (
            c.project_id=any(%s::text[])
            or coalesce(nullif(l.project_id,''),c.project_id)=any(%s::text[])
          )
        order by c.id,l.id
        """,
        (ORG_ID, list(project_ids), list(project_ids)),
    )
    contract_rows = [dict(row) for row in await cur.fetchall()]
    from costflow.services.contract_ledger_split import (
        reconcile_effective_contract_line_amounts,
    )

    contract_rows = reconcile_effective_contract_line_amounts(contract_rows)

    await cur.execute(
        """
        select project_id,cost_code,field_key,override_value,revision
        from cloud_cost_code_overrides
        where org_id=%s and project_id=any(%s::text[])
          and cost_code<>'*'
          and field_key in ('incurred','incurred_manual','unincurred','unincurred_remark')
          and coalesce(is_deleted,0)=0
        order by project_id,cost_code,field_key
        """,
        (ORG_ID, list(project_ids)),
    )
    overrides_by_project = _cost_code_overrides_by_project(
        project_ids,
        [dict(row) for row in await cur.fetchall()],
    )

    cost_code_index = _cost_code_index(cost_code_rows)
    await cur.execute(
        """
        select project_id,scope_cost_code,
               sum(coalesce(budget_amount,0)) as budget_amount,
               count(budget_amount) as budget_value_count
        from cloud_budget_rows
        where org_id=%s and project_id=any(%s::text[])
          and coalesce(is_deleted,0)=0
        group by project_id,scope_cost_code
        order by project_id,scope_cost_code
        """,
        (ORG_ID, list(project_ids)),
    )
    legacy_budget_rows = _legacy_budget_rows_by_project(
        [dict(row) for row in await cur.fetchall()],
        cost_code_index,
    )
    budget_rows, budget_allocations = _budget_rows_by_project(
        current_budgets.values(), cost_code_index
    )
    contract_scopes, contract_aliases = _contract_commitments_by_scope(
        contract_rows,
        cost_code_index=cost_code_index,
        project_ids=project_ids,
    )
    commitments: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    for (project_id, _contract_id, code), amount in contract_scopes.items():
        commitments[project_id][code] += amount
    unclassified_contracts = {
        (pid, cid) for pid, cid, code in contract_scopes if code == "(unrecognized)"
    } - {(pid, cid) for pid, cid, code in contract_scopes if code != "(unrecognized)"}

    flow_paid: dict[tuple[str, str], Decimal] = {}
    off_process_incurred: dict[tuple[str, str], Decimal] = {}
    off_process_paid: dict[tuple[str, str], Decimal] = {}
    linked_costs: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    row_counts: dict[tuple[str, str], int] = defaultdict(int)
    parent_codes = _cost_code_parent_codes(cost_code_rows)
    for row in flow_rows:
        key = (
            str(row.get("project_id") or ""),
            _resolve_financial_cost_code(
                cost_code_index,
                row.get("cost_code"),
            ),
        )
        flow_paid[key] = flow_paid.get(key, Decimal("0")) + _decimal(
            row.get("paid_amount")
        )
        _add_linked_contract_cost(
            linked_costs, contract_scopes, contract_aliases, unclassified_contracts, key,
            row.get("contract_ids_json"), _decimal(row.get("paid_amount")),
        )
        row_counts[key] += int(row.get("row_count") or 0)
    for row in off_process_rows:
        key = (
            str(row.get("project_id") or ""),
            _resolve_financial_cost_code(
                cost_code_index,
                row.get("cost_code"),
            ),
        )
        off_process_incurred[key] = off_process_incurred.get(
            key, Decimal("0")
        ) + _decimal(row.get("incurred_amount"))
        off_process_paid[key] = off_process_paid.get(
            key, Decimal("0")
        ) + _decimal(row.get("paid_amount"))
        _add_linked_contract_cost(
            linked_costs, contract_scopes, contract_aliases, unclassified_contracts, key,
            row.get("contract_ids_json"), _decimal(row.get("incurred_amount")),
        )
        row_counts[key] += int(row.get("row_count") or 0)

    # Actual costs stay on their source subject once. Only the uncovered part
    # of each signed contract's registered scope is added at that scope. This
    # is algebraically max(commitment, linked flow + linked off-process), while
    # unassigned costs and other contracts cannot consume its commitment.
    uncovered_commitments: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for scope, amount in contract_scopes.items():
        project_id, _contract_id, code = scope
        uncovered_commitments[(project_id, code)] += max(
            amount - linked_costs.get(scope, Decimal("0")), Decimal("0")
        )

    facts_by_project: dict[str, P1ProjectFinancialFacts] = {}
    version_ids: dict[str, str] = {}
    from costflow.cost_rollup import budget_leaf_codes, code_level
    from costflow.services.project_budget_projection import BudgetAllocationResult

    for project_id in project_ids:
        version = current_budgets.get(project_id)
        project_budget_rows = (
            budget_rows.get(project_id, {})
            if version is not None
            else legacy_budget_rows.get(project_id, {})
        )
        budget_by_code = {
            code: _decimal(amount)
            for code, amount in project_budget_rows.items()
        }
        if version is not None:
            budget_allocation = budget_allocations[project_id]
        else:
            legacy_leaf_codes = budget_leaf_codes(
                {code: float(amount) for code, amount in budget_by_code.items()},
                declared_codes=budget_by_code.keys(),
            )
            legacy_total = round(
                sum(float(budget_by_code[code]) for code in legacy_leaf_codes), 2
            )
            budget_allocation = BudgetAllocationResult(
                amounts={
                    str(code): float(amount)
                    for code, amount in project_budget_rows.items()
                },
                source_declared_total=legacy_total,
                authoritative_total=legacy_total,
                allocated_total=legacy_total,
                strategy="legacy_detail_bottom_up",
                state="verified",
            )
            budget_allocations[project_id] = budget_allocation
        commitment_by_code = commitments.get(project_id, {})
        effective_override_codes = {
            str(code)
            for code, fields in overrides_by_project.get(project_id, {}).items()
            if code_level(str(code)) in {1, 2, 3}
            and fields.get("unincurred") is not None
            and fields["unincurred"].get("value") is not None
            and str(fields["unincurred"].get("value")).strip()
        }
        codes = (
            set(budget_by_code)
            | set(commitment_by_code)
            | {code for pid, code in flow_paid if pid == project_id}
            | {code for pid, code in off_process_incurred if pid == project_id}
            | {code for pid, code in off_process_paid if pid == project_id}
            | effective_override_codes
        )
        incurred_by_code: dict[str, Decimal] = {}
        paid_by_code: dict[str, Decimal] = {}
        for code in codes:
            flow_amount = flow_paid.get((project_id, code), Decimal("0"))
            incurred_by_code[code] = (
                flow_amount + uncovered_commitments.get((project_id, code), Decimal("0"))
            ) + off_process_incurred.get((project_id, code), Decimal("0"))
            paid_by_code[code] = flow_amount + off_process_paid.get(
                (project_id, code),
                Decimal("0"),
            )
        base_facts = calculate_p1_project_financial_facts(
            budget_amount=_decimal(budget_allocation.authoritative_total),
            budget_by_code=budget_by_code,
            incurred_by_code=incurred_by_code,
            paid_by_code=paid_by_code,
            contract_by_code=commitment_by_code,
        )
        facts_by_project[project_id] = _apply_p1_cost_code_overrides(
            base_facts,
            overrides_by_project.get(project_id, {}),
            parent_codes=parent_codes,
            budget_allocation_state=budget_allocation.state,
        )
        version_ids[project_id] = (
            str(version.get("version_id") or "") if version is not None else ""
        )
    return facts_by_project, version_ids, dict(row_counts), budget_allocations


def _cost_code_overrides_by_project(
    project_ids: tuple[str, ...],
    rows: list[dict[str, Any]],
) -> dict[str, dict[str, dict[str, dict[str, Any]]]]:
    expected_projects = set(project_ids)
    grouped: dict[str, dict[str, dict[str, dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(dict)
    )
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        project_id = str(row.get("project_id") or "").strip()
        if project_id not in expected_projects:
            raise FinancialAuthorityError(
                "cost-code override project scope does not match the requested project set"
            )
        cost_code = str(row.get("cost_code") or "").strip()
        if not cost_code or cost_code == "*":
            raise FinancialAuthorityError(
                "cost-code override requires a concrete cost-code identity"
            )
        field_key = str(row.get("field_key") or "").strip()
        if field_key not in _COST_CODE_OVERRIDE_FIELDS:
            raise FinancialAuthorityError(
                f"unsupported cost-code override field: {field_key or '(blank)'}"
            )
        identity = (project_id, cost_code, field_key)
        if identity in seen:
            raise FinancialAuthorityError(
                "duplicate active cost-code override identity: "
                f"{project_id}/{cost_code}/{field_key}"
            )
        seen.add(identity)
        try:
            revision = int(row.get("revision") or 0)
        except (TypeError, ValueError) as exc:
            raise FinancialAuthorityError(
                "cost-code override revision must be an integer"
            ) from exc
        grouped[project_id][cost_code][field_key] = {
            "value": (
                ""
                if row.get("override_value") is None
                else str(row.get("override_value"))
            ),
            "revision": revision,
        }
    return {
        project_id: {
            cost_code: dict(fields)
            for cost_code, fields in by_code.items()
        }
        for project_id, by_code in grouped.items()
    }


def _cost_code_parent_codes(rows: list[dict[str, Any]]) -> set[str]:
    from costflow.cost_rollup import code_ancestors

    codes = {
        str(row.get("code") or "").strip()
        for row in rows
        if str(row.get("code") or "").strip()
    }
    return {
        ancestor
        for code in codes
        for ancestor in code_ancestors(code)
        if ancestor in codes
    }


def _apply_p1_cost_code_overrides(
    facts: P1ProjectFinancialFacts,
    overrides_by_code: dict[str, dict[str, dict[str, Any]]],
    *,
    parent_codes: set[str],
    budget_allocation_state: str = "",
) -> P1ProjectFinancialFacts:
    from costflow.cost_rollup import (
        code_ancestors,
        code_level,
        hierarchy_rollup,
        pending_override_mismatch_codes,
        three_cols_by_level,
    )

    del parent_codes

    rows = [dict(row) for row in facts.cost_codes]
    by_code = {
        str(row.get("cost_code") or ""): row
        for row in rows
        if str(row.get("cost_code") or "")
    }
    own_incurred = {
        code: float(_decimal(row.get("own_incurred_amount")))
        for code, row in by_code.items()
    }
    displayed_budget = {
        code: float(_decimal(row.get("budget_amount")))
        for code, row in by_code.items()
    }
    total_only_budget = bool(facts.budget) and (
        str(budget_allocation_state or "").strip() == "verified_total_only"
        or not any(bool(row.get("has_own_budget")) for row in rows)
    )
    pending_overrides: dict[str, object] = {}
    for code, overrides in overrides_by_code.items():
        pending_override = overrides.get("unincurred")
        pending_value = (
            None if pending_override is None else pending_override.get("value")
        )
        if (
            code_level(code) in {1, 2, 3}
            and pending_value is not None
            and str(pending_value).strip()
        ):
            pending_overrides[code] = pending_value
    has_pending_override = bool(pending_overrides)

    target_codes = set(by_code)
    displayed_incurred = {
        code: float(values.get("incurred", 0.0))
        for code, values in hierarchy_rollup(
            {
                code: {"incurred": amount}
                for code, amount in own_incurred.items()
            },
            target_codes=target_codes,
        ).items()
    }
    automatic_incurred = dict(displayed_incurred)
    incurred_locks = {
        code: _decimal(fields["incurred_manual"]["value"])
        for code, fields in overrides_by_code.items()
        if code in by_code and "incurred_manual" in fields
    }
    effective_own_incurred = dict(own_incurred)
    if incurred_locks:
        children: dict[str, list[str]] = defaultdict(list)
        for code in by_code:
            parent = next((item for item in code_ancestors(code) if item in by_code), None)
            if parent is not None:
                children[parent].append(code)
        for code in sorted(by_code, key=lambda item: len(code_ancestors(item)), reverse=True):
            child_total = sum((_decimal(displayed_incurred[child]) for child in children[code]), Decimal(0))
            effective = incurred_locks.get(code, _decimal(own_incurred[code]) + child_total)
            displayed_incurred[code] = float(effective)
            # This is additive footer ownership, not a change to source costs.
            effective_own_incurred[code] = float(effective - child_total)
    three_columns = three_cols_by_level(
        displayed_incurred,
        displayed_budget,
        unincurred_override_by_code=pending_overrides,
        target_codes=target_codes,
    )
    pending_mismatch_codes = pending_override_mismatch_codes(
        {code: values[0] for code, values in three_columns.items()},
        pending_overrides,
    )

    footer_pending_total = Decimal("0")
    footer_overrun_total = Decimal("0")
    footer_surplus_total = Decimal("0")
    output_rows: list[dict[str, Any]] = []
    for row in rows:
        code = str(row.get("cost_code") or "")
        overrides = overrides_by_code.get(code, {})
        incurred_override = overrides.get("incurred")
        pending_override = overrides.get("unincurred")
        remark_override = overrides.get("unincurred_remark")

        row["incurred_amount"] = float(
            _decimal(displayed_incurred.get(code, row.get("incurred_amount")))
        )
        row["automatic_incurred_amount"] = automatic_incurred.get(code, 0.0)
        row["incurred_manual_active"] = code in incurred_locks
        row["incurred_manual_value"] = float(incurred_locks[code]) if code in incurred_locks else None

        pending, overrun, surplus, dynamic = three_columns.get(
            code,
            (None, None, None, displayed_incurred.get(code, 0.0)),
        )
        row["pending_amount"] = (
            None if pending is None else float(_decimal(pending))
        )
        row["budget_overrun"] = (
            None
            if total_only_budget or overrun is None
            else float(_decimal(overrun))
        )
        row["budget_surplus"] = (
            None
            if total_only_budget or surplus is None
            else float(_decimal(surplus))
        )
        row["dynamic_amount"] = float(_decimal(dynamic))

        level = code_level(code)
        # L1 is the only additive footer owner for pending / balance.  L2/L3
        # still carry their overlapping scope pending and dynamic display facts,
        # which must not be added to the same project total again.
        pending_footer_owner = level == 1
        footer_incurred = _decimal(effective_own_incurred.get(code, 0.0))
        footer_pending = (
            _decimal(pending) if pending_footer_owner and pending is not None
            else Decimal("0")
        )
        footer_overrun = (
            _decimal(overrun)
            if not total_only_budget and level == 1 and overrun is not None
            else Decimal("0")
        )
        footer_surplus = (
            _decimal(surplus)
            if not total_only_budget and level == 1 and surplus is not None
            else Decimal("0")
        )

        row.update(
            {
                "incurred_override_value": (
                    None
                    if incurred_override is None
                    else incurred_override["value"]
                ),
                "incurred_override_revision": (
                    0
                    if incurred_override is None
                    else incurred_override["revision"]
                ),
                "pending_override_value": (
                    None
                    if pending_override is None
                    else pending_override["value"]
                ),
                "pending_override_revision": (
                    0
                    if pending_override is None
                    else pending_override["revision"]
                ),
                "pending_children_mismatch": code in pending_mismatch_codes,
                "pending_remark": (
                    ""
                    if remark_override is None
                    else remark_override["value"]
                ),
                "pending_remark_override_value": (
                    None
                    if remark_override is None
                    else remark_override["value"]
                ),
                "pending_remark_override_revision": (
                    0
                    if remark_override is None
                    else remark_override["revision"]
                ),
                "pending_footer_owner": pending_footer_owner,
                "footer_incurred_amount": float(footer_incurred),
                "footer_pending_amount": float(footer_pending),
                "footer_budget_overrun": float(footer_overrun),
                "footer_budget_surplus": float(footer_surplus),
                "footer_dynamic_amount": float(
                    _decimal(footer_incurred + footer_pending)
                ),
            }
        )
        footer_pending_total += footer_pending
        footer_overrun_total += footer_overrun
        footer_surplus_total += footer_surplus
        output_rows.append(row)

    # Source incurred remains observable separately from the effective locks. Allocated budgets
    # sum L1 owners; the established total-only budget formula remains a
    # project-summary fallback until the budget has a cost-code allocation.
    incurred_total = sum((_decimal(value) for value in effective_own_incurred.values()), Decimal(0))
    paid_total = _decimal(facts.paid)
    if total_only_budget and not has_pending_override:
        pending_total = max(_decimal(facts.budget) - incurred_total, Decimal(0))
        dynamic_total = incurred_total + pending_total
        remaining_total = max(dynamic_total - paid_total, Decimal(0))
        overrun_total = max(dynamic_total - _decimal(facts.budget), Decimal(0))
        surplus_total = max(_decimal(facts.budget) - dynamic_total, Decimal(0))
    else:
        pending_total = _decimal(footer_pending_total)
        dynamic_total = _decimal(incurred_total + pending_total)
        remaining_total = _decimal(max(dynamic_total - paid_total, Decimal("0")))
        if total_only_budget:
            # A total-only project budget has no defensible L1 allocation, so
            # cost-code rows keep their balance cells blank.  Once an L1/L2/L3
            # pending lock changes the forecast, however, the project summary
            # still has an exact budget boundary and must expose its variance.
            overrun_total = _decimal(
                max(dynamic_total - _decimal(facts.budget), Decimal("0"))
            )
            surplus_total = _decimal(
                max(_decimal(facts.budget) - dynamic_total, Decimal("0"))
            )
        else:
            overrun_total = _decimal(footer_overrun_total)
            surplus_total = _decimal(footer_surplus_total)
    return P1ProjectFinancialFacts(
        budget=_decimal(facts.budget),
        incurred=incurred_total,
        pending=pending_total,
        dynamic=dynamic_total,
        paid=paid_total,
        remaining=remaining_total,
        overrun=overrun_total,
        surplus=surplus_total,
        cost_codes=tuple(output_rows),
    )


def _cost_code_index(rows: list[dict[str, Any]]):
    from costflow.cost_code import CostCodeEntry, CostCodeIndex

    return CostCodeIndex(
        [
            CostCodeEntry(
                code=str(row.get("code") or ""),
                description=str(row.get("description") or ""),
                desc_zh=str(row.get("desc_zh") or ""),
                scope_en=str(row.get("scope_en") or ""),
                scope_zh=str(row.get("scope_zh") or ""),
                level=int(row.get("level") or 3),
                sort_index=int(row.get("sort_index") or 0),
            )
            for row in rows
            if str(row.get("code") or "")
        ]
    )


def _resolve_financial_cost_code(cost_code_index: Any, value: Any) -> str:
    """Classify own contributions before any hierarchy aggregation."""
    from costflow.services.cost_code_utils import dictionary_cost_code

    return dictionary_cost_code(value, cost_code_index) or "(unrecognized)"


def _budget_rows_by_project(
    versions: Any,
    cost_code_index: Any,
) -> tuple[dict[str, dict[str, float]], dict[str, Any]]:
    from costflow.services.project_budget_projection import (
        budget_rows_by_project_and_code,
        reconciled_budget_allocation,
    )

    def resolve_cost_code(value: str) -> str:
        return _resolve_financial_cost_code(cost_code_index, value)

    selected_versions = tuple(versions)
    normalized = budget_rows_by_project_and_code(
        selected_versions,
        resolve_cost_code=resolve_cost_code,
    )
    authority_by_project = {
        str(version.get("project_id") or ""): version.get("budget_amount")
        for version in selected_versions
    }
    allocations = {
        project_id: reconciled_budget_allocation(
            normalized.get(project_id, {}),
            authoritative_total=authoritative_total,
        )
        for project_id, authoritative_total in authority_by_project.items()
    }
    return (
        {
            project_id: dict(allocation.amounts)
            for project_id, allocation in allocations.items()
        },
        allocations,
    )


def _legacy_budget_rows_by_project(
    rows: list[dict[str, Any]],
    cost_code_index: Any,
) -> dict[str, dict[str, Decimal]]:
    """Return active legacy rows by project/code for P1's no-version fallback."""

    def resolve_cost_code(value: str) -> str:
        return _resolve_financial_cost_code(cost_code_index, value)

    grouped: dict[str, dict[str, Decimal]] = defaultdict(
        lambda: defaultdict(lambda: Decimal("0"))
    )
    for row in rows:
        project_id = str(row.get("project_id") or "").strip()
        cost_code = resolve_cost_code(str(row.get("scope_cost_code") or ""))
        raw_presence = row.get("budget_value_count")
        has_budget = (
            int(raw_presence or 0) > 0
            if raw_presence is not None
            else row.get("budget_amount") is not None
        )
        if project_id and cost_code and has_budget:
            grouped[project_id][cost_code] += _decimal(row.get("budget_amount"))
    return {project_id: dict(by_code) for project_id, by_code in grouped.items()}


def _contract_commitments_by_scope(
    rows: list[dict[str, Any]],
    *,
    cost_code_index: Any,
    project_ids: tuple[str, ...],
) -> tuple[dict[tuple[str, str, str], Decimal], dict[tuple[str, str], str]]:
    from costflow.services.budget_recognition import recognize_contract_leaf_code
    from costflow.services.contract_index import (
        _dedup_ledger_contracts,
        _is_signed,
    )
    from costflow.services.contract_matching import LedgerContract, _norm

    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        contract_id = str(row.get("contract_id") or "")
        project_id = str(
            row.get("line_project_id")
            or row.get("contract_project_id")
            or ""
        )
        if not contract_id or not project_id:
            continue
        key = (contract_id, project_id)
        contract = grouped.setdefault(
            key,
            {
                "contract_id": contract_id,
                "name": str(row.get("contract_name") or ""),
                "vendor": str(row.get("vendor_name") or ""),
                "project": project_id,
                "amount": float(_decimal(row.get("contract_amount"))),
                "signed_date": str(row.get("signed_date") or ""),
                "contract_method": str(row.get("contracting_method") or ""),
                "award_status": str(row.get("award_status") or ""),
                "lines": [],
            },
        )
        if row.get("line_id") is not None and (
            str(row.get("scope_cost_code") or "").strip()
            or row.get("split_amount") not in (None, "")
        ):
            contract["lines"].append(
                (
                    str(row.get("scope_cost_code") or ""),
                    float(_decimal(row.get("split_amount"))),
                )
            )
    all_contracts = [LedgerContract(**contract) for contract in grouped.values()]
    contracts = _dedup_ledger_contracts(all_contracts)

    def identity(contract):
        return (_norm(contract.project), _norm(contract.name), _norm(contract.vendor),
                round(contract.amount, 2))

    # Preserve the existing duplicate-import identity rule, including links
    # that still name the duplicate which the commitment index consolidates.
    retained = {identity(contract): contract.contract_id for contract in contracts}
    aliases = {(contract.project, contract.contract_id): retained[identity(contract)]
               for contract in all_contracts}
    scopes: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    for contract in contracts:
        if not _is_signed(contract.award_status) or contract.project not in project_ids:
            continue
        for raw_code, amount in contract.lines:
            code, _description = recognize_contract_leaf_code(
                raw_code, contract.contract_method, contract.name, cost_code_index
            )
            # An unresolved scope is a classification warning, never permission
            # to remove a signed liability. Keep it in the same visible unmatched
            # bucket as other cost sources, without rewriting the ledger text.
            scopes[(contract.project, contract.contract_id, code or "(unrecognized)")] += _decimal(amount)
    return dict(scopes), aliases


def _add_linked_contract_cost(
    linked_costs: dict[tuple[str, str, str], Decimal],
    scopes: dict[tuple[str, str, str], Decimal],
    aliases: dict[tuple[str, str], str],
    unclassified_contracts: set[tuple[str, str]],
    source_key: tuple[str, str],
    raw_contract_ids: Any,
    amount: Decimal,
) -> None:
    """Consume one persisted attribution against its most specific scope."""
    from costflow.cost_rollup import code_ancestors

    try:
        ids = json.loads(raw_contract_ids) if isinstance(raw_contract_ids, str) else raw_contract_ids
    except (TypeError, json.JSONDecodeError) as exc:
        raise FinancialAuthorityError("contract attribution JSON is invalid") from exc
    if ids is None:
        ids = []
    if not isinstance(ids, list) or any(not isinstance(value, str) or not value.strip() for value in ids):
        raise FinancialAuthorityError("contract attribution must contain contract identities")
    ids = list(dict.fromkeys(ids))
    if len(ids) > 1:
        raise FinancialAuthorityError("cost row has multiple contract attributions without an allocation")
    if not ids:
        return
    project_id, code = source_key
    contract_id = aliases.get((project_id, ids[0]), ids[0])
    for candidate in (code, *code_ancestors(code)):
        scope = (project_id, contract_id, candidate)
        if scope in scopes:
            linked_costs[scope] += amount
            return
    unresolved = (project_id, contract_id, "(unrecognized)")
    if (project_id, contract_id) in unclassified_contracts:
        # A wholly unclassified contract still has one exact identity and one
        # total. Do not infer an allocation when it also has recognized scopes.
        linked_costs[unresolved] += amount


def _decimal(value: Any) -> Decimal:
    if value in (None, ""):
        return Decimal("0")
    return Decimal(str(value)).quantize(Decimal("0.01"))


def _project_ids(job: dict[str, Any]) -> tuple[str, ...]:
    raw = job.get("project_ids") or ()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raw = ()
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(dict.fromkeys(str(item or "").strip() for item in raw if str(item or "").strip()))


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    return {}
