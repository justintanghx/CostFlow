-- Persist preview inputs so confirmation can resume after an API process restart.
alter table if exists public.file_import_runs
  add column if not exists preview_metadata jsonb not null default '{}'::jsonb,
  add column if not exists upload_payload bytea,
  add column if not exists parsed_state jsonb not null default '{}'::jsonb,
  add column if not exists apply_claim_id uuid,
  add column if not exists apply_lease_until timestamptz,
  add column if not exists apply_attempt_count integer not null default 0;

create index if not exists file_import_runs_apply_lease_idx
  on public.file_import_runs (apply_lease_until)
  where status = 'applying';

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'costflow_business')
     and to_regclass('public.file_import_runs') is not null then
    grant select, insert, update on table public.file_import_runs to costflow_business;
    drop policy if exists costflow_business_import_lifecycle on public.file_import_runs;
    create policy costflow_business_import_lifecycle on public.file_import_runs
      for all to costflow_business using (true) with check (true);
  end if;
end
$$;
