-- Select relevant source jobs before expanding their potentially large record
-- arrays. This is an access index over existing evidence, not a second copy of
-- source facts or a replacement for latest/failed/coalesced job validation.
create or replace function public.business_source_job_record_tokens(scope jsonb)
returns text[] language sql immutable parallel safe cost 1000
set search_path = pg_catalog
as $$
  select coalesce(array_agg(distinct token order by token), '{}'::text[])
  from (
    select jsonb_build_array(ref->'source_key',ref->'record_key')::text collate "C" as token
    from jsonb_array_elements(case when jsonb_typeof(scope->'source_records')='array'
      then scope->'source_records' else '[]'::jsonb end) ref
    where jsonb_typeof(ref->'source_key')='string' and jsonb_typeof(ref->'record_key')='string'
  ) records
$$;

create index if not exists business_compute_jobs_source_records_gin
  on public.business_compute_jobs using gin (public.business_source_job_record_tokens(request_scope))
  with (fastupdate=off)
  where job_type in ('fingerprint_source_rows','rebuild_split_rows',
                    'rebuild_project_resolution','rebuild_vendor_resolution')
    and request_scope ? 'source_records';

-- Legacy matching must not detoast all new explicit record scopes just to
-- prove that those jobs are not legacy writers.
create index if not exists business_compute_jobs_legacy_source_scope_idx
  on public.business_compute_jobs(job_type,job_id)
  where job_type in ('fingerprint_source_rows','rebuild_split_rows',
                    'rebuild_project_resolution','rebuild_vendor_resolution')
    and not (request_scope ? 'source_records');
