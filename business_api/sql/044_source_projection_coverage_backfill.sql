-- CostFlow 2.2.4: rebuild source projections that migration 031 could only
-- describe. Source-local fingerprint/flow work runs first; the organization-
-- wide vendor/supplier/project chain runs once after every source is current.
-- Deterministic identities make the migration additive and idempotent.

with source_state as (
  select manifest.*,
         (select count(*) from public.source_transactions source
          where source.org_id='local'
            and source.source_key=manifest.source_key
            and coalesce(source.is_deleted,0)=0) as active_row_count,
         (select count(*) from public.business_source_fingerprint_rows fingerprint
          where fingerprint.org_id='local'
            and fingerprint.source_key=manifest.source_key) as fingerprint_row_count,
         (select count(*) from public.business_flow_projection_rows flow
          where flow.org_id='local'
            and flow.source_key=manifest.source_key) as flow_row_count,
         (select source_batch_id from public.business_source_fingerprint_outputs output
          where output.source_key=manifest.source_key
          order by output.created_at desc,output.output_revision desc limit 1)
           as fingerprint_batch_id,
         (select source_batch_id from public.business_flow_projection_outputs output
          where output.source_key=manifest.source_key
          order by output.created_at desc,output.output_revision desc limit 1)
           as flow_batch_id,
         (select count(*) from public.source_transactions source
          where source.org_id='local'
            and source.source_key=manifest.source_key
            and coalesce(source.is_deleted,0)=0
            and not exists (
              select 1 from public.business_source_fingerprint_rows fingerprint
              where fingerprint.org_id='local'
                and fingerprint.source_key=source.source_key
                and fingerprint.record_key=source.record_key
            )) as fingerprint_missing_count,
         (select count(*) from public.source_transactions source
          where source.org_id='local'
            and source.source_key=manifest.source_key
            and coalesce(source.is_deleted,0)=0
            and not exists (
              select 1 from public.business_flow_projection_rows flow
              where flow.org_id='local'
                and flow.source_key=source.source_key
                and flow.record_key=source.record_key
            )) as flow_missing_count
  from public.business_source_snapshot_manifests manifest
), source_needs_repair as (
  select source_key
  from source_state
  where active_row_count<>row_count
     or fingerprint_row_count<>row_count
     or flow_row_count<>row_count
     or fingerprint_batch_id is distinct from source_batch_id
     or flow_batch_id is distinct from source_batch_id
     or fingerprint_missing_count<>0
     or flow_missing_count<>0
), current_revisions as (
  select
    coalesce(max(revision) filter (where projection_key='vendor_resolution'),0)
      as vendor_revision,
    coalesce(max(revision) filter (where projection_key='supplier_rollup'),0)
      as supplier_revision,
    coalesce(max(revision) filter (where projection_key='project_rollup'),0)
      as project_revision
  from public.business_projection_revisions
), global_state as (
  select
    (select count(distinct (leaf.source_key,leaf.record_key))
     from public.business_flow_projection_leaf_rows leaf
     join public.source_transactions source
       on source.source_key=leaf.source_key
      and source.record_key=leaf.record_key
      and coalesce(source.is_deleted,0)=0
     where leaf.org_id='local' and leaf.is_leaf=true) as active_leaf_count,
    (select count(*) from public.business_vendor_resolution_rows
     where org_id='local') as vendor_row_count,
    (select count(*) from public.business_vendor_resolution_rows resolution
     join public.business_flow_projection_leaf_rows leaf
       on leaf.org_id=resolution.org_id
      and leaf.source_key=resolution.source_key
      and leaf.record_key=resolution.record_key
      and leaf.is_leaf=true
     join public.source_transactions source
       on source.source_key=leaf.source_key
      and source.record_key=leaf.record_key
      and coalesce(source.is_deleted,0)=0
     where resolution.org_id='local'
       and resolution.source_batch_id is not distinct from source.source_batch_id
       and resolution.flow_output_revision=leaf.output_revision
       and resolution.effective_match_key is not null) as current_vendor_count,
    (select count(*) from public.business_supplier_rollup_rows
     where org_id='local') as supplier_row_count,
    (select count(*) from public.business_project_rollup_rows
     where org_id='local') as project_row_count,
    revisions.vendor_revision,revisions.supplier_revision,revisions.project_revision,
    (select output_revision from public.business_supplier_rollup_outputs
     order by created_at desc,output_revision desc limit 1) as supplier_output_revision,
    (select vendor_resolution_revision from public.business_supplier_rollup_outputs
     order by created_at desc,output_revision desc limit 1) as supplier_vendor_revision,
    (select row_count from public.business_supplier_rollup_outputs
     order by created_at desc,output_revision desc limit 1) as supplier_output_rows,
    (select output_revision from public.business_project_rollup_outputs
     order by created_at desc,output_revision desc limit 1) as project_output_revision,
    (select row_count from public.business_project_rollup_outputs
     order by created_at desc,output_revision desc limit 1) as project_output_rows
  from current_revisions revisions
), repair_required as (
  select exists(select 1 from source_needs_repair)
      or exists (
        select 1 from global_state
        where active_leaf_count<>vendor_row_count
           or active_leaf_count<>current_vendor_count
           or supplier_revision is distinct from supplier_output_revision
           or vendor_revision is distinct from supplier_vendor_revision
           or supplier_row_count is distinct from supplier_output_rows
           or project_revision is distinct from project_output_revision
           or project_row_count is distinct from project_output_rows
      ) as required
), repair_scope as (
  select count(*)::integer as source_count,
         coalesce(sum(row_count),0)::integer as row_count,
         coalesce(max(revision),0)::bigint as revision,
         coalesce(jsonb_agg(
           jsonb_build_object(
             'source_key',source_key,
             'source_batch_id',source_batch_id,
             'row_count',row_count,
             'content_hash',content_hash
           ) order by source_key
         ),'[]'::jsonb) as sources
  from public.business_source_snapshot_manifests
), inserted_mutation as (
  insert into public.business_mutations(
    audit_id,operation_id,diagnostics_id,user_id,entity_key,
    client_mutation_id,actor_session_id,idempotency_key,operation,
    entity_type,entity_id,base_revision,revision,guard_revisions,
    payload,impact,authoritative_result,expected_revision,
    revision_scope,field_key
  )
  select
    'migration-044-audit-source-projection-coverage',
    'migration-044-operation-source-projection-coverage',
    'migration-044-diagnostics-source-projection-coverage',
    'system:migration-044',
    'source_rows:all',
    'migration-044:source-projection-coverage',
    '',
    'migration-044:source-projection-coverage',
    'import',
    'source_rows',
    'all',
    greatest(scope.revision - 1,0),
    scope.revision,
    '{}'::jsonb,
    jsonb_build_object(
      'migration','044_source_projection_coverage_backfill',
      'sources',scope.sources
    ),
    jsonb_build_object(
      'read_models',jsonb_build_array(
        'split_rows','vendor_resolution','supplier_analysis',
        'project_cost_summary','analysis_views'
      ),
      'compute_jobs',jsonb_build_array(
        'fingerprint_source_rows','rebuild_split_rows',
        'rebuild_vendor_resolution','recalculate_supplier_rollups',
        'recalculate_project_rollups'
      ),
      'cache_scopes',jsonb_build_array('source','project','global')
    ),
    jsonb_build_object(
      'source_count',scope.source_count,
      'row_count',scope.row_count,
      'sources',scope.sources
    ),
    scope.revision,
    'collection',
    ''
  from repair_scope scope cross join repair_required repair
  where repair.required and scope.source_count>0
  on conflict(audit_id) do nothing
  returning audit_id
), source_job_types(job_type) as (
  values ('fingerprint_source_rows'),('rebuild_split_rows')
), inserted_source_jobs as (
  insert into public.business_compute_jobs(
    job_id,audit_id,operation_id,diagnostics_id,job_type,
    cache_scopes,project_ids,source_key,source_batch_id,
    source_detail,rows_imported,rows_skipped,status,idempotency_key,
    request_scope,request_payload,client_job_id
  )
  select
    'migration-044-source-job-' || md5(
      source.source_key || ':' || source.source_batch_id || ':' || jobs.job_type
    ),
    'migration-044-audit-source-projection-coverage',
    'migration-044-operation-source-projection-coverage',
    'migration-044-diagnostics-source-projection-coverage',
    jobs.job_type,
    '["source","project","global"]'::jsonb,
    '[]'::jsonb,
    source.source_key,
    source.source_batch_id,
    'legacy source projection coverage backfill',
    source.row_count,
    0,
    'queued',
    'migration-044:source:' || source.source_key || ':' ||
      source.source_batch_id || ':' || jobs.job_type,
    '{}'::jsonb,
    jsonb_build_object('migration','044_source_projection_coverage_backfill'),
    ''
  from public.business_source_snapshot_manifests source
  cross join source_job_types jobs
  cross join repair_required repair
  where repair.required
  on conflict(job_id) do nothing
  returning job_id
), global_job_types(job_type) as (
  values
    ('rebuild_vendor_resolution'),
    ('recalculate_supplier_rollups'),
    ('recalculate_project_rollups')
)
insert into public.business_compute_jobs(
  job_id,audit_id,operation_id,diagnostics_id,job_type,
  cache_scopes,project_ids,source_key,source_batch_id,
  source_detail,rows_imported,rows_skipped,status,idempotency_key,
  request_scope,request_payload,client_job_id
)
select
  'migration-044-global-job-' || md5(jobs.job_type),
  'migration-044-audit-source-projection-coverage',
  'migration-044-operation-source-projection-coverage',
  'migration-044-diagnostics-source-projection-coverage',
  jobs.job_type,
  '["source","project","global"]'::jsonb,
  coalesce((
    select jsonb_agg(project.project_id order by project.project_id)
    from public.cloud_project_master project
    where project.org_id='local' and coalesce(project.is_deleted,0)=0
  ),'[]'::jsonb),
  '',
  '',
  'organization projection coverage backfill',
  scope.row_count,
  0,
  'queued',
  'migration-044:global:' || jobs.job_type,
  '{"source_records":[]}'::jsonb,
  jsonb_build_object('migration','044_source_projection_coverage_backfill'),
  ''
from global_job_types jobs
cross join repair_scope scope
cross join repair_required repair
where repair.required and scope.source_count>0
on conflict(job_id) do nothing;
