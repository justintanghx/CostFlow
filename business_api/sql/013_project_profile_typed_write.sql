-- Persist each mutation's original authoritative response for idempotent replay.
alter table if exists business_mutations
  add column if not exists authoritative_result jsonb not null default '{}'::jsonb;

-- Allow the restricted API role to perform the first typed domain write.
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'costflow_business') then
    if to_regclass('public.cloud_project_profile') is not null then
      grant select, insert, update on table public.cloud_project_profile to costflow_business;
      drop policy if exists costflow_business_write on public.cloud_project_profile;
      create policy costflow_business_write on public.cloud_project_profile
        for all to costflow_business using (true) with check (true);
    end if;
  end if;
end
$$;
