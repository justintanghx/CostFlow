-- Restricted API role grants and RLS for typed budget, override, and custom-field writes.
do $$
declare
  role_name text := 'costflow_business';
  table_name text;
  writable_tables text[] := array[
    'cloud_project_cost_overrides',
    'cloud_custom_columns',
    'cloud_custom_cell_values',
    'cloud_project_budget_versions',
    'cloud_project_budget_tabs'
  ];
begin
  if not exists (select 1 from pg_roles where rolname = role_name) then
    raise notice 'role % does not exist; skipping typed-write grants', role_name;
    return;
  end if;

  foreach table_name in array writable_tables loop
    if to_regclass('public.' || table_name) is not null then
      execute format(
        'grant select, insert, update on table public.%I to %I',
        table_name,
        role_name
      );
      execute format(
        'drop policy if exists costflow_business_write on public.%I',
        table_name
      );
      execute format(
        'create policy costflow_business_write on public.%I for all to %I using (true) with check (true)',
        table_name,
        role_name
      );
    end if;
  end loop;
end
$$;
