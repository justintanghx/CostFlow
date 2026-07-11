-- Restricted API role grants for typed project and vendor master mutations.
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'costflow_business') then
    grant select, update on cloud_project_master to costflow_business;
    grant select, update on cloud_vendor_master to costflow_business;
  end if;
end
$$;
