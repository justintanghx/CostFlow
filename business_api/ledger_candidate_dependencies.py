"""Prove when another project's code edits preserve published ledger candidates."""

from __future__ import annotations


def read_candidate_job_state(fetchall, *, org_id, source_records, ledger_project_ids):
    from .analysis_projections import _ANALYSIS_INPUT_ROW_LIMIT
    from .read_models import ReadModelUnavailable

    # Job/audit/output tables belong to the single local business database;
    # unlike source/leaf tables they have no organization column.
    if org_id != "local":
        raise ReadModelUnavailable("ledger candidate history requires the local business organization")
    records = tuple(sorted(set(source_records)))
    if len(records) > _ANALYSIS_INPUT_ROW_LIMIT:
        raise ReadModelUnavailable("ledger candidate history exceeds the bounded input capacity")
    if not records:
        return {}
    rows = fetchall(
        """with selected(source_key,record_key) as (
          select * from unnest(%s::text[],%s::text[])
        ), records as (
          select selected.source_key,selected.record_key,
            array_agg(distinct leaf.recognized_project_id) as project_ids,
            count(leaf.row_id)>0 and bool_and(coalesce(leaf.recognized_project_id,'')<>''
              and leaf.recognized_project_id<>all(%s::text[])) as foreign_record
          from selected left join business_flow_projection_leaf_rows leaf
            on leaf.org_id=%s and leaf.source_key=selected.source_key
              and leaf.record_key=selected.record_key and leaf.is_leaf
          group by selected.source_key,selected.record_key
        ), jobs as materialized (
          select job.job_id,job.operation_id,job.job_type,job.source_key as job_source_key,job.source_batch_id,
            job.status,job.cancel_requested_at,job.output_revision,job.created_at,job.project_ids,
            job.request_scope ? 'source_records' as record_scoped,
            job.request_scope->'source_records' as source_records,
            job.request_scope->'candidate_change'='false'::jsonb as candidate_unchanged,
            job.request_scope->'dependency_global'='false'::jsonb as dependency_local,
            job.request_scope->>'mutation_entity_type' as mutation_entity_type,
            job.request_scope->>'_coalesced_into_job_id' as retained_job_id,
            case when job.job_type='rebuild_project_resolution' then 'rebuild_split_rows' else job.job_type end as family
          from business_compute_jobs job
          where job.job_type in ('fingerprint_source_rows','rebuild_split_rows',
                                'rebuild_project_resolution','rebuild_vendor_resolution')
        ), expanded as materialized (
          select distinct job.job_id,ref->>'source_key' as source_key,ref->>'record_key' as record_key
          from jobs job cross join lateral jsonb_array_elements(
            case when jsonb_typeof(job.source_records)='array' then job.source_records else '[]'::jsonb end) ref
        ), matches as (
          select record.source_key,record.record_key,record.foreign_record,expanded.job_id
          from records record join expanded using(source_key,record_key)
          union all
          select record.source_key,record.record_key,record.foreign_record,job.job_id
          from records record join jobs job on not job.record_scoped
            and (job.project_ids ?| record.project_ids or job.project_ids='[]'::jsonb)
            and (job.job_source_key='' or job.job_source_key=record.source_key)
        ), scoped_jobs as (
          select matched.source_key,matched.record_key,matched.foreign_record,
            job.job_id,job.operation_id,job.job_type,job.job_source_key,job.source_batch_id,
            job.status,job.cancel_requested_at,job.output_revision,job.created_at,
            job.candidate_unchanged,job.dependency_local,job.mutation_entity_type,job.retained_job_id,job.family
          from matches matched join jobs job using(job_id)
        ), operations as (
          select mutation.operation_id,bool_and(coalesce(mutation.entity_type='split_row'
            and mutation.operation in ('update','upsert') and mutation.field_key='recognized_cost_code',false)) as code_only
          from business_mutations mutation
          where mutation.operation_id in (select operation_id from scoped_jobs)
          group by mutation.operation_id
        ), classified as (
          select job.*,
            coalesce(job.foreign_record and job.candidate_unchanged and job.dependency_local
              and job.mutation_entity_type='split_row'
              and coalesce(job.source_batch_id,'')='' and operations.code_only,false) as pure_code
          from scoped_jobs job left join operations using(operation_id)
        ), latest as (
          select distinct on (source_key,record_key,family) * from classified
          where not pure_code order by source_key,record_key,family,created_at desc,job_id desc
        ), states as (
          select latest.*,
            latest.status in ('succeeded','done') and latest.cancel_requested_at is null
            or (latest.status='cancelled' and latest.cancel_requested_at is null
              and retained.status in ('succeeded','done') and retained.operation_id=latest.operation_id
              and retained.job_type=latest.job_type
              and retained.source_key is not distinct from latest.job_source_key
              and retained.source_batch_id is not distinct from latest.source_batch_id) as complete
          from latest left join business_compute_jobs retained
            on retained.job_id=latest.retained_job_id
        ), matching as (
          select source_key,record_key,count(*) filter(where not coalesce(complete,false)) as pending_count,
            max(output_revision) filter(where family='rebuild_split_rows' and complete) as matching_flow_revision
          from states group by source_key,record_key
        ), code_outputs as (
          select job.source_key,job.record_key,max(job.output_revision) as code_flow_revision
          from classified job join business_flow_projection_outputs output on output.output_revision=job.output_revision
          where job.pure_code and job.family='rebuild_split_rows'
            and job.status in ('succeeded','done') and job.cancel_requested_at is null
          group by job.source_key,job.record_key
        ) select record.source_key,record.record_key,coalesce(matching.pending_count,0) as pending_count,
            matching.matching_flow_revision,code_outputs.code_flow_revision
          from records record left join matching using(source_key,record_key)
          left join code_outputs using(source_key,record_key)""",
        ([record[0] for record in records], [record[1] for record in records], list(ledger_project_ids), org_id),
    )
    return {(row["source_key"], row["record_key"]): dict(row) for row in rows}


def preserves_vendor_binding(state, *, vendor_revision, leaf_revision):
    """Unknown history and an intervening real candidate change stay blocked."""
    return bool(state and not state["pending_count"] and vendor_revision and leaf_revision
        and state["matching_flow_revision"] is not None
        and state["matching_flow_revision"] <= vendor_revision <= leaf_revision
        and state["code_flow_revision"] is not None and state["code_flow_revision"] >= leaf_revision)
