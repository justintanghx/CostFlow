-- Restricted API role grants for typed budget, override, and custom-field mutations.
do $$ begin
  if exists (select 1 from pg_roles where rolname='costflow_business') then
    grant select,insert,update on cloud_project_cost_overrides, cloud_custom_columns,
      cloud_custom_cell_values, cloud_project_budget_versions to costflow_business;
  end if;
end $$;
