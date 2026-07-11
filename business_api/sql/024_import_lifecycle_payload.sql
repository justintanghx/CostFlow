-- Persist preview inputs so confirmation can resume after an API process restart.
alter table if exists public.file_import_runs
  add column if not exists preview_metadata jsonb not null default '{}'::jsonb,
  add column if not exists upload_payload bytea,
  add column if not exists parsed_state jsonb not null default '{}'::jsonb;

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
