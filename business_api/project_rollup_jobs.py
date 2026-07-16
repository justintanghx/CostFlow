"""Typed persisted project rollups for the production compute worker."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .change_events import canonical_content_hash
from .currency import BASE_CURRENCY
from .job_control import checkpoint_job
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


@dataclass(frozen=True)
class ProjectRollupResult:
    output_revision: int
    row_count: int


async def rebuild_project_rollup(cur: Any, job: dict[str, Any]) -> ProjectRollupResult:
    """Persist one complete immutable cost-summary revision.

    Scoped jobs recompute only affected projects and copy forward every
    unaffected row.  An empty project scope is the explicit low-frequency full
    rebuild path.  The global projection-revision row serializes writers and
    fences stale workers before the current pointer advances.
    """
    job_id = str(job.get("job_id") or "").strip()
    project_ids = _project_ids(job)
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
        return ProjectRollupResult(
            output_revision=int(replay.get("output_revision") or 0),
            row_count=int(replay.get("row_count") or 0),
        )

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
    output_revision = int((current or {}).get("revision") or 0) + 1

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
          coalesce(financial.incurred_amount,0) as incurred_amount,
          coalesce(financial.paid_amount,0) as paid_amount,
          coalesce(budget.budget_amount,0) as budget_amount,
          coalesce(financial.incurred_amount,0) as financial_authority_amount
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
        left join (
          select project_id, max(budget_amount) as budget_amount
          from cloud_project_budget_versions
          where org_id=%s and coalesce(is_deleted,0)=0
          group by project_id
        ) budget on budget.project_id=p.project_id
        left join (
          select project_id,sum(incurred_amount) as incurred_amount,
                 sum(paid_amount) as paid_amount
          from (
            select c.project_id,
                   sum(greatest(coalesce(c.contract_amount,0),
                                coalesce(attributed.amount,0))) as incurred_amount,
                   0::numeric as paid_amount
            from cloud_contract_ledger c
            left join (
              select contract_id,sum(leaf.split_amount) as amount
              from business_flow_projection_leaf_rows leaf
              join source_transactions source
                on source.source_key=leaf.source_key
               and source.record_key=leaf.record_key
               and coalesce(source.is_deleted,0)=0
              left join cloud_contract_row_overrides override
                on override.org_id=leaf.org_id and override.row_id=leaf.row_id
               and coalesce(override.is_deleted,0)=0
              left join business_contract_attribution_rows attribution
                on attribution.org_id=leaf.org_id and attribution.row_id=leaf.row_id
              cross join lateral jsonb_array_elements_text(
                coalesce(nullif(override.contract_ids_json,''),
                         nullif(attribution.contract_ids_json,''),'[]')::jsonb
              ) as contract_ids(contract_id)
              left join cell_state cell
                on cell.org_id=leaf.org_id and cell.record_id=leaf.record_id
               and cell.column='include_in_dynamic' and coalesce(cell.is_deleted,0)=0
              where leaf.org_id=%s and leaf.is_leaf=true
                and source.flow_type='Payment - Project Expense (Hard Cost)'
                and lower(coalesce(cell.value,'')) not in ('no','false','0','否')
              group by contract_ids.contract_id
            ) attributed on attributed.contract_id=c.id
            where c.org_id=%s and coalesce(c.is_deleted,0)=0
            group by c.project_id
            union all
            select leaf.recognized_project_id as project_id,
                   sum(leaf.split_amount) as incurred_amount,0::numeric as paid_amount
            from business_flow_projection_leaf_rows leaf
            join source_transactions source
              on source.source_key=leaf.source_key and source.record_key=leaf.record_key
             and coalesce(source.is_deleted,0)=0
            left join cloud_contract_row_overrides override
              on override.org_id=leaf.org_id and override.row_id=leaf.row_id
             and coalesce(override.is_deleted,0)=0
            left join business_contract_attribution_rows attribution
              on attribution.org_id=leaf.org_id and attribution.row_id=leaf.row_id
            left join cell_state cell
              on cell.org_id=leaf.org_id and cell.record_id=leaf.record_id
             and cell.column='include_in_dynamic' and coalesce(cell.is_deleted,0)=0
            where leaf.org_id=%s and leaf.is_leaf=true
              and source.flow_type='Payment - Project Expense (Hard Cost)'
              and lower(coalesce(cell.value,'')) not in ('no','false','0','否')
              and jsonb_array_length(
                coalesce(nullif(override.contract_ids_json,''),
                         nullif(attribution.contract_ids_json,''),'[]')::jsonb
              )=0
            group by leaf.recognized_project_id
            union all
            select leaf.recognized_project_id as project_id,0::numeric as incurred_amount,
                   sum(leaf.split_amount) as paid_amount
            from business_flow_projection_leaf_rows leaf
            join source_transactions source
              on source.source_key=leaf.source_key and source.record_key=leaf.record_key
             and coalesce(source.is_deleted,0)=0
            left join cell_state cell
              on cell.org_id=leaf.org_id and cell.record_id=leaf.record_id
             and cell.column='include_in_dynamic' and coalesce(cell.is_deleted,0)=0
            where leaf.org_id=%s and leaf.is_leaf=true
              and source.flow_type='Payment - Project Expense (Hard Cost)'
              and lower(coalesce(cell.value,'')) not in ('no','false','0','否')
            group by leaf.recognized_project_id
            union all
            select parent.project_id,
                   sum(coalesce(nullif(parent.amount,''),'0')::numeric) as incurred_amount,
                   sum(coalesce(payments.paid_amount,0)) as paid_amount
            from cloud_off_process_cost parent
            left join (
              select off_process_cost_id,sum(amount) as paid_amount
              from cloud_off_process_payments
              where org_id=%s and coalesce(is_deleted,0)=0
              group by off_process_cost_id
            ) payments on payments.off_process_cost_id=parent.off_process_cost_id
            where parent.org_id=%s and coalesce(parent.is_deleted,0)=0
              and lower(coalesce(parent.include_in_dynamic,'')) not in ('no','false','0','否')
            group by parent.project_id
          ) authority_inputs
          group by project_id
        ) financial on financial.project_id=p.project_id
        where p.org_id=%s and coalesce(p.is_deleted,0)=0
          and (cardinality(%s::text[])=0 or p.project_id=any(%s::text[]))
        order by coalesce(nullif(p.project_number,''),p.project_id),p.project_name
        """,
        (
            ORG_ID, ORG_ID, ORG_ID, ORG_ID, ORG_ID, ORG_ID, ORG_ID, ORG_ID,
            list(project_ids), list(project_ids),
        ),
    )
    source_rows = [dict(row) for row in await cur.fetchall()]

    if project_ids:
        await cur.execute(
            """
            insert into business_project_rollup_snapshot_rows(
              output_revision,org_id,project_id,values,created_at
            )
            select %s,current_rows.org_id,current_rows.project_id,current_rows.values,now()
            from business_project_rollup_rows current_rows
            where current_rows.org_id=%s
              and current_rows.project_id<>all(%s::text[])
            on conflict(output_revision,org_id,project_id) do nothing
            """,
            (output_revision, ORG_ID, list(project_ids)),
        )

    persisted = 0
    total_rows = max(1, len(source_rows))
    for index, row in enumerate(source_rows, start=1):
        if index % 100 == 0 or index == len(source_rows):
            await checkpoint_job(
                job,
                stage="project_rollups",
                current=index,
                total=total_rows,
            )
        if _project_is_sub_row(row) or _effective_show_in_cost_summary(row) != YES_VALUE:
            continue
        project_id = str(row.get("project_id") or "").strip()
        info = _project_info_values(row)
        values = _summary_values(
            row,
            info=info,
            budget_amount=float(row.get("budget_amount") or 0),
            incurred_amount=float(row.get("incurred_amount") or 0),
            paid_amount=float(row.get("paid_amount") or 0),
        )
        values["currency"] = BASE_CURRENCY
        await cur.execute(
            """
            insert into business_project_rollup_snapshot_rows(
              output_revision,org_id,project_id,values,created_at
            ) values(%s,%s,%s,%s::jsonb,now())
            """,
            (
                output_revision,
                ORG_ID,
                project_id,
                json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            ),
        )
        persisted += 1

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
