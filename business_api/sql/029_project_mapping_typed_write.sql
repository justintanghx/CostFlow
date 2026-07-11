-- Typed project mapping writes require the restricted business role, never clients.
do $$
begin
  if to_regclass('public.cloud_project_mapping') is null then
    raise exception 'cloud_project_mapping is required for typed project mapping writes';
  end if;
  if exists (select 1 from pg_roles where rolname='costflow_business') then
    grant select, insert, update on cloud_project_mapping to costflow_business;
    drop policy if exists costflow_business_all on public.cloud_project_mapping;
    create policy costflow_business_all on public.cloud_project_mapping
      for all to costflow_business using (true) with check (true);
  end if;
end
$$;
