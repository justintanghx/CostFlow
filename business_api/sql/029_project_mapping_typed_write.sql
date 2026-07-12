-- Typed project mapping writes require the restricted business role, never clients.
do $$
begin
  if to_regclass('public.cloud_project_mapping') is null then
    raise exception 'cloud_project_mapping is required for typed project mapping writes';
  end if;
  if exists (select 1 from pg_roles where rolname='costflow_business') then
    grant select, insert, update on cloud_project_mapping to costflow_business;
    revoke delete on cloud_project_mapping from costflow_business;
    drop policy if exists costflow_business_all on public.cloud_project_mapping;
    drop policy if exists costflow_business_mapping_select on public.cloud_project_mapping;
    drop policy if exists costflow_business_mapping_insert on public.cloud_project_mapping;
    drop policy if exists costflow_business_mapping_update on public.cloud_project_mapping;
    create policy costflow_business_mapping_select on public.cloud_project_mapping
      for select to costflow_business using (true);
    create policy costflow_business_mapping_insert on public.cloud_project_mapping
      for insert to costflow_business with check (true);
    create policy costflow_business_mapping_update on public.cloud_project_mapping
      for update to costflow_business using (true) with check (true);
  end if;
end
$$;
