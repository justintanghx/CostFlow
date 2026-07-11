-- Typed master-data creation and soft deletion need INSERT in addition to the
-- SELECT/UPDATE grant introduced by migration 016.
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'costflow_business') then
    grant select, insert, update on cloud_project_master to costflow_business;
    grant select, insert, update on cloud_vendor_master to costflow_business;
  end if;
end
$$;
