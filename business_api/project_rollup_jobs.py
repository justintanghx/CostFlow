"""Typed persisted project rollups for the production compute worker."""

from __future__ import annotations

import json
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from costflow.services.project_facts import (
    COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION as COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION,
)

from .canonical_cost_facts import canonical_flow_cost_facts_cte, effective_contract_ids_sql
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
    _summary_values,
)
from .project_grouping import project_directory_sql, project_group_sql

ORG_ID = "local"
PROJECT_ROLLUP_JOB_TYPE = "recalculate_project_rollups"
PROJECT_ROLLUP_KEY = "project_rollup"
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
    # Hidden projects have no financial value until their first visible calculation.
    hidden_only: bool = False


@dataclass(frozen=True)
class ProjectFinancialInputs:
    project_ids: tuple[str, ...]
    budget_versions: list[dict[str, Any]]
    flow_rows: list[dict[str, Any]]
    off_process_rows: list[dict[str, Any]]
    cost_code_rows: list[dict[str, Any]]
    contract_rows: list[dict[str, Any]]
    override_rows: list[dict[str, Any]]
    legacy_budget_rows: list[dict[str, Any]]
    org_id: str = ORG_ID


async def prepare_project_rollup(cur: Any, job: dict[str, Any], *, full_scope: bool = False) -> PreparedProjectRollup:
    """Calculate project facts before taking the final publication counter lock."""
    guard = await lock_projection_scope(cur, job)
    # Explicit global v2 work has an empty enumerated write set, not an empty
    # financial scope. Match deferred preparation without widening record-only
    # jobs or changing the meaning of retained legacy project requests.
    request = job.get("request_scope") or {}
    # The existing candidate-only bootstrap also holds the global gate, but
    # explicitly carries no financial/source work. Preserve only that exact
    # copy-forward shape; repairs and shared-rule changes still rebuild all.
    directory_only = (request.get("global_reason") == "bootstrap" and request.get("candidate_change") is True
        and request.get("write_project_ids") == [] and request.get("comparison_project_ids") == []
        and not job.get("project_ids") and not job.get("source_key") and not job.get("source_batch_id")
        and "source_records" not in request and not request.get("source_contract_rebuild")
        and request.get("financial_change") is not True)
    full_scope = full_scope or (request.get("scope_version") == 2 and request.get("scope_kind") == "global"
                               and not directory_only)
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
        f"""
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
        from {project_directory_sql()} p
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
    # Source changes can update total FLOW for a hidden project without
    # calculating a new cost for it. Keep its last immutable publication.
    # A visibility change selects the whole family and reads its full history.
    hidden = {str(r["project_id"]) for r in source_rows
              if _effective_show_in_cost_summary(r) != YES_VALUE}
    active_rows = [row for row in source_rows if row["project_id"] not in hidden]
    if hidden:
        project_ids = tuple(pid for pid in project_ids if pid not in hidden)
        if not active_rows and not project_ids:
            return PreparedProjectRollup(project_ids=(), values_by_project={},
                                         copy_forward=not full_scope, hidden_only=True)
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
            _effective_show_in_cost_summary(row) == YES_VALUE
        )
        values["summary_source_project_tokens"] = list(
            source_tokens_by_project.get(project_id, ())
        )
        values.update(project_financial_detail_values(project_id, facts, budget_allocations[project_id],
            budget_version_ids[project_id], row_counts_by_project_code))
        values_by_project[project_id] = values
    return PreparedProjectRollup(project_ids=project_ids, values_by_project=values_by_project)


def project_financial_detail_values(project_id, facts, budget_allocation, budget_version_id, row_counts_by_project_code):
    """One financial detail representation for full publication and edit patches."""
    values = {}
    # Pending, dynamic, overrun, and surplus are formula facts.  Legacy
    # project-level pending overrides remain stored for audit but do not
    # participate in the current financial result.
    values["summary_budget_overrun"] = float(facts.overrun)
    values["summary_budget_surplus"] = float(facts.surplus)
    values["financial_authority_profile"] = "calculation_2_2_0_p1"
    values["financial_by_cost_code_schema_version"] = (
        COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
    )
    values["budget_cost_code_allocation_state"] = budget_allocation.state
    values["budget_cost_code_allocation_strategy"] = budget_allocation.strategy
    values["budget_source_declared_total"] = budget_allocation.source_declared_total
    values["budget_authority_policy"] = "source_preserved_v1"
    values["budget_cost_code_allocation_total"] = budget_allocation.allocated_total
    values["budget_cost_code_allocation_missing_requirements"] = list(
        budget_allocation.missing_requirements
    )
    values["budget_version_id"] = budget_version_id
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
    return values


async def hidden_cost_projects(cur, org_id, project_ids):
    """Return only known, currently hidden scopes. Unknown IDs keep normal authority checks."""
    if not project_ids:
        return set()
    await cur.execute(
        """select requested.project_id,p.show_in_cost_summary,p.cost_owner,
                  case when m.project_id is null then '{"original_name_group":true}'::jsonb
                       else m.raw_json::jsonb end as project_raw_json
           from unnest(%s::text[]) as requested(project_id)
           left join cloud_project_master m on m.org_id=%s and m.project_id=requested.project_id
             and coalesce(m.is_deleted,0)=0
           left join cloud_project_profile p on p.org_id=%s and p.project_id=requested.project_id
             and coalesce(p.is_deleted,0)=0
           where m.project_id is not null or left(requested.project_id,4)='raw:'""",
        (list(project_ids), org_id, org_id),
    )
    return {row["project_id"] for row in await cur.fetchall()
            if _effective_show_in_cost_summary(row) != YES_VALUE}


async def _prepare_project_note_refresh(cur: Any, project_ids: tuple[str, ...]) -> PreparedProjectRollup:
    """Refresh typed note text and edit revisions on verified prior amounts."""
    if not project_ids:
        raise FinancialAuthorityError("note refresh requires scoped prior financial authority")
    await cur.execute(
        f"""select current.project_id,current.values,current.output_revision
        from business_project_financial_current_read current
        join {project_directory_sql()} project on project.org_id=current.org_id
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
    missing = set(project_ids) - {str(row["project_id"]) for row in rows}
    if missing:
        if await hidden_cost_projects(cur, ORG_ID, sorted(missing)) != missing:
            raise FinancialAuthorityError("note refresh has no complete prior financial authority")
        project_ids = tuple(project for project in project_ids if project not in missing)
        if not project_ids:
            return PreparedProjectRollup(project_ids=(), values_by_project={}, copy_forward=True,
                                         hidden_only=True, financial_changed=False)
    values_by_project = {}
    for row in rows:
        values = deepcopy(_json_object(row["values"]))
        revision = int(values.get("financial_output_revision", row["output_revision"]) or 0)
        if (revision <= 0 or values.get("financial_by_cost_code_schema_version")
                != COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION or not isinstance(values.get("financial_by_cost_code"), list)):
            raise FinancialAuthorityError("note refresh has stale prior financial authority")
        values["financial_output_revision"] = revision
        values_by_project[str(row["project_id"])] = values
    # Refresh only verified display fields. Preserve all financial/area values
    # and their versions; the shared publisher still validates input fences.
    await cur.execute(
        f"""select p.project_id,p.raw_json as project_raw_json,pp.project_type,pp.cost_owner,pp.show_in_cost_summary
        from {project_directory_sql()} p left join cloud_project_profile pp
          on pp.org_id=p.org_id and pp.project_id=p.project_id and coalesce(pp.is_deleted,0)=0
        where p.org_id=%s and p.project_id=any(%s::text[]) and coalesce(p.is_deleted,0)=0
        order by p.project_id""", (ORG_ID, list(project_ids)),
    )
    profiles = {str(row["project_id"]): row for row in await cur.fetchall()}
    if set(profiles) != set(project_ids):
        raise FinancialAuthorityError("display refresh has no complete project identity")
    for project_id, values in values_by_project.items():
        info = _project_info_values(profiles[project_id])
        values["summary_project_type"] = info["project_type"]
        values["summary_cost_owner"] = info["project_cost_owner"]
        values["summary_show_in_cost_summary"] = bool(
            _effective_show_in_cost_summary(profiles[project_id]) == YES_VALUE)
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
                                          *, input_proofs_by_project=None, previous_values_by_project=None,
                                          seal_page_bytes=None) -> ProjectRollupResult:
    """Merge the prepared scope into the latest complete snapshot atomically."""
    await validate_projection_scope(cur, job["_dependency_guard"])
    if prepared.replay is not None:
        return prepared.replay
    job_id = str(job.get("job_id") or "").strip()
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

    from .project_financial_versions import publish_versions

    count = await publish_versions(cur, job_id=job_id, prepared=prepared, seals=input_proofs_by_project,
        current_revision=current_revision, output_revision=output_revision, seal_page_bytes=seal_page_bytes)
    return ProjectRollupResult(output_revision=output_revision, row_count=count)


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
    # This read only feeds source_project_tokens: retain its two raw inputs,
    # not every source's original-form/capture payload. Keep non-object JSON
    # intact because that consumer also decodes legacy JSON strings. Missing
    # and JSON-null token keys both have the same .get() value there.
    await cur.execute(
        f"""
        with scoped_flow as materialized (
          select distinct org_id,source_key,record_key,{project_group_sql("business_flow_projection_leaf_rows")} as recognized_project_id
          from business_flow_projection_leaf_rows
          where org_id=%s and is_leaf=true
            and {project_group_sql("business_flow_projection_leaf_rows")}=any(%s::text[])
            and (recognized_project_state in ('confirmed','suggested','manual_override','user')
              or nullif(btrim(recognized_project_id),'') is null)
        )
        select flow.recognized_project_id as project_id,
          source.desc_project,source.desc_project_addr,source.sw_project_addr,
          case when jsonb_typeof(source.raw_json)='object' then jsonb_build_object(
            'source_project_token',source.raw_json->'source_project_token',
            'source_project_text',source.raw_json->'source_project_text')
            else source.raw_json end as raw_json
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
        # A manual raw-name group belongs to its leaf, not the parent
        # source's multi-project text. Standard groups retain source aliases.
        tokens = (project_id[4:],) if project_id.startswith("raw:") else source_project_tokens(row)
        for token in tokens:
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
    """Use the same pure financial calculation for publications and edits."""
    return compute_project_financial_facts(await load_project_financial_inputs(cur, project_ids))


async def load_project_cost_code_rows(cur: Any, *, org_id: str = ORG_ID) -> list[dict[str, Any]]:
    """Shared dictionary input without loading any project's financial facts."""
    await cur.execute(
        """
        select code,description,desc_zh,scope_en,scope_zh,level,sort_index
        from cloud_cost_code_dict
        where org_id=%s and coalesce(is_deleted,0)=0
        order by sort_index,code
        """,
        (org_id,),
    )
    return [dict(row) for row in await cur.fetchall()]


async def load_project_financial_inputs(cur: Any, project_ids: tuple[str, ...], *, org_id: str = ORG_ID) -> ProjectFinancialInputs:
    """Capture database inputs; the calculation performs no external I/O."""

    if not isinstance(org_id, str) or not org_id.strip():
        raise ValueError("financial inputs require an organization")
    # Current deployed financial table policies bind this database to local.
    # Reject other organizations rather than calculate a partially visible set.
    if org_id != ORG_ID:
        raise ValueError("financial input organization is not supported by this deployment")
    if not project_ids:
        return ProjectFinancialInputs((), [], [], [], [], [], [], [], org_id=org_id)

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
        (org_id, list(project_ids)),
    )
    budget_versions = [dict(row) for row in await cur.fetchall()]

    await cur.execute(
        f"""
        with {canonical_flow_cost_facts_cte(project_scoped=True)}
        select fact.project_id,fact.cost_code,
               {effective_contract_ids_sql()} as contract_ids_json,
               sum(fact.split_amount) as paid_amount,count(*) as row_count,
               coalesce(jsonb_agg(jsonb_build_object(
                 'row_id',fact.row_id,'split_amount',fact.split_amount,
                 'allocations',attribution.allocations_json) order by fact.row_id)
                 filter(where jsonb_array_length(({effective_contract_ids_sql()})::jsonb)>1),
                 '[]'::jsonb) as contract_allocation_leaves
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
                 {effective_contract_ids_sql()}
        order by project_id,cost_code
        """,
        (org_id, list(project_ids), org_id, list(project_ids)),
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
          select payment.off_process_cost_id,sum(payment.amount) as paid_amount
          from cloud_off_process_payments payment
          join cloud_off_process_cost scope
            on scope.org_id=payment.org_id and scope.off_process_cost_id=payment.off_process_cost_id
          where payment.org_id=%s and coalesce(payment.is_deleted,0)=0
            and scope.project_id=any(%s::text[]) and coalesce(scope.is_deleted,0)=0
          group by payment.off_process_cost_id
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
        (org_id, list(project_ids), org_id, list(project_ids)),
    )
    off_process_rows = [dict(row) for row in await cur.fetchall()]

    cost_code_rows = await load_project_cost_code_rows(cur, org_id=org_id)

    from .analysis_projections import _ANALYSIS_INPUT_ROW_LIMIT

    await cur.execute(
        """
        select c.id as contract_id,c.contract_name,
               coalesce(override_vendor.vendor_name,imported_vendor.vendor_name,
                        c.vendor_name) as vendor_name,
               c.contract_amount,c.signed_date,c.contracting_method,
               c.award_status,c.vendor_id,c.raw_json as contract_raw_json,
               c.project_id as contract_project_id,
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
            or exists(select 1 from cloud_contract_ledger_lines selected_line
              where selected_line.org_id=c.org_id and selected_line.contract_id=c.id
                and coalesce(selected_line.is_deleted,0)=0
                and coalesce(nullif(selected_line.project_id,''),c.project_id)=any(%s::text[]))
          )
        order by c.id,l.id limit %s
        """,
        (org_id, list(project_ids), list(project_ids), _ANALYSIS_INPUT_ROW_LIMIT + 1),
    )
    contract_rows = [dict(row) for row in await cur.fetchall()]
    if len(contract_rows) > _ANALYSIS_INPUT_ROW_LIMIT:
        from .read_models import ReadModelUnavailable

        raise ReadModelUnavailable("financial contract physical lines exceed bounded analysis input")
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
        (org_id, list(project_ids)),
    )
    override_rows = [dict(row) for row in await cur.fetchall()]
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
        (org_id, list(project_ids)),
    )
    return ProjectFinancialInputs(project_ids, budget_versions, flow_rows, off_process_rows,
        cost_code_rows, contract_rows, override_rows, [dict(row) for row in await cur.fetchall()], org_id=org_id)


def compute_project_financial_facts(inputs: ProjectFinancialInputs) -> tuple[
    dict[str, P1ProjectFinancialFacts], dict[str, str], dict[tuple[str, str], int], dict[str, Any],
]:
    """Calculate authoritative money using the shared captured-input rules."""
    return _compute_project_financial_variants(inputs, (inputs.flow_rows,))[0]


def compute_project_financial_pair(inputs: ProjectFinancialInputs, updated_flow_rows):
    """Compare one leaf edit without parsing unchanged budget/contract inputs twice.

    Both flow variants use the same protected inputs and the same calculation
    as a full recompute. Prepared rules live only for this call, never in a
    process cache that could outlive their dependency revisions.
    """
    return _compute_project_financial_variants(inputs, (inputs.flow_rows, updated_flow_rows))


def _compute_project_financial_variants(inputs, flow_variants):
    from costflow.services.contract_ledger_split import reconcile_effective_contract_line_amounts

    project_ids = inputs.project_ids
    if not project_ids:
        return tuple(({}, {}, {}, {}) for _ in flow_variants)
    current_budgets = require_single_current_budget_versions(project_ids, inputs.budget_versions)
    off_process_rows, cost_code_rows = inputs.off_process_rows, inputs.cost_code_rows
    from costflow.services.contract_source_records import (
        cost_eligible_contract_rows,
        source_contract_paused_payment_lines,
    )

    physical_contract_rows = reconcile_effective_contract_line_amounts(inputs.contract_rows)
    dictionary = {str(row.get("code") or "") for row in cost_code_rows}
    contract_rows = cost_eligible_contract_rows(
        physical_contract_rows, dictionary,
        complete_contract_rows=physical_contract_rows,
    )
    # Preserve exact, existing manual shares across an award downgrade. Only
    # contract_rows below can create a commitment or accept a deduction.
    payment_lines = contract_rows + source_contract_paused_payment_lines(
        physical_contract_rows, dictionary, complete_contract_rows=physical_contract_rows,
    )
    contract_lines = {str(row.get("line_id")): (
        str(row.get("contract_id") or ""),
        str(row.get("line_project_id") or row.get("contract_project_id") or ""),
        str(row.get("scope_cost_code") or "")) for row in payment_lines if row.get("line_id")}
    overrides_by_project = _cost_code_overrides_by_project(project_ids, inputs.override_rows)
    cost_code_index = _cost_code_index(cost_code_rows)
    legacy_budget_rows = _legacy_budget_rows_by_project(inputs.legacy_budget_rows, cost_code_index)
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

    prepared_budget_allocations = budget_allocations
    parent_codes = _cost_code_parent_codes(cost_code_rows)

    def calculate(flow_rows):
        # Legacy allocation results are completed below. Keep each result's
        # mapping independent, while sharing the immutable workbook parsing.
        budget_allocations = dict(prepared_budget_allocations)
        flow_paid: dict[tuple[str, str], Decimal] = {}
        off_process_incurred: dict[tuple[str, str], Decimal] = {}
        off_process_paid: dict[tuple[str, str], Decimal] = {}
        linked_costs: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
        row_counts: dict[tuple[str, str], int] = defaultdict(int)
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
            shares = _flow_contract_cost_shares(row, key, contract_lines)
            for contract_ids, amount in shares:
                _add_linked_contract_cost(
                    linked_costs, contract_scopes, contract_aliases, unclassified_contracts,
                    key, contract_ids, amount,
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
                if code_level(str(code)) in {1, 2}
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

    return tuple(calculate(rows) for rows in flow_variants)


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
            code_level(code) in {1, 2}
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
                    if pending_override is None or level not in {1, 2}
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


def _source_contract_packet(row):
    from costflow.services.contract_source_records import source_contract_packet_from_raw

    return source_contract_packet_from_raw(row.get("contract_raw_json"))


def _contract_commitments_by_scope(
    rows: list[dict[str, Any]],
    *,
    cost_code_index: Any,
    project_ids: tuple[str, ...],
) -> tuple[dict[tuple[str, str, str], Decimal], dict[tuple[str, str], str]]:
    from costflow.services.budget_recognition import recognize_contract_leaf_code
    from costflow.services.contract_award_status import is_awarded
    from costflow.services.contract_index import _dedup_ledger_contracts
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
        source_packet = _source_contract_packet(row)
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
                # Packet-only compatibility is distinct from an explicit blank ledger status.
                "award_status": row.get("award_status", source_packet is not None),
                "raw": row.get("contract_raw_json"),
                "project_id": project_id,
                "vendor_id": str(row.get("vendor_id") or ""),
                "source_packet": source_packet,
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
        if contract.source_packet is not None:
            return (contract.contract_id, contract.project_id)
        return (_norm(contract.project), _norm(contract.name), _norm(contract.vendor),
                round(contract.amount, 2))

    # Preserve the existing duplicate-import identity rule, including links
    # that still name the duplicate which the commitment index consolidates.
    retained = {identity(contract): contract.contract_id for contract in contracts}
    aliases = {(contract.project, contract.contract_id): retained[identity(contract)]
               for contract in all_contracts}
    scopes: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    for contract in contracts:
        if not is_awarded(contract.award_status, contract.raw) or contract.project not in project_ids:
            continue
        for raw_code, amount in contract.lines:
            if contract.source_packet is not None:
                code = raw_code if raw_code in cost_code_index.by_code else ""
            else:
                code, _description = recognize_contract_leaf_code(
                    raw_code, contract.contract_method, contract.name, cost_code_index
                )
            # An unresolved scope is a classification warning, never permission
            # to remove a signed liability. Keep it in the same visible unmatched
            # bucket as other cost sources, without rewriting the ledger text.
            scopes[(contract.project, contract.contract_id, code or "(unrecognized)")] += _decimal(amount)
    return dict(scopes), aliases


def _contract_ids(value):
    from costflow.services.contract_cost_shares import ContractAllocationError
    from costflow.services.contract_cost_shares import _contract_ids as parse

    try:
        return parse(value)
    except ContractAllocationError as exc:
        raise FinancialAuthorityError(str(exc)) from exc


def _allocation_array(value):
    from costflow.services.contract_cost_shares import ContractAllocationError
    from costflow.services.contract_cost_shares import _allocation_array as parse

    try:
        return parse(value)
    except ContractAllocationError as exc:
        raise FinancialAuthorityError(str(exc)) from exc


def _flow_contract_cost_shares(row, scope, contract_lines):
    from costflow.services.contract_cost_shares import (
        ContractAllocationError,
        flow_contract_cost_shares,
    )

    try:
        return flow_contract_cost_shares(row, scope, contract_lines)
    except ContractAllocationError as exc:
        raise FinancialAuthorityError(str(exc)) from exc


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

    ids = _contract_ids(raw_contract_ids)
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
