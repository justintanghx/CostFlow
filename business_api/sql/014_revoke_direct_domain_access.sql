-- The business API role is the only database principal allowed to access domain data.
do $$
declare
  role_name text;
  table_name text;
  domain_tables text[] := array[
    'business_revisions', 'business_mutations', 'business_compute_jobs',
    'cloud_project_master', 'cloud_project_profile', 'cloud_vendor_master',
    'cloud_project_budget_versions', 'cloud_project_cost_overrides',
    'cloud_cost_code_dict', 'cloud_cost_code_overrides', 'cloud_contract_ledger',
    'cloud_worker_master', 'cloud_off_process_cost', 'source_transactions', 'split_rows'
  ];
begin
  foreach role_name in array array['anon', 'authenticated'] loop
    foreach table_name in array domain_tables loop
      if to_regclass('public.' || table_name) is not null then
        execute format('revoke all privileges on table public.%I from %I', table_name, role_name);
      end if;
    end loop;
    execute format('revoke all privileges on all sequences in schema public from %I', role_name);
    execute format('revoke all privileges on all functions in schema public from %I', role_name);
    execute format('alter default privileges in schema public revoke all on tables from %I', role_name);
    execute format('alter default privileges in schema public revoke all on sequences from %I', role_name);
    execute format('alter default privileges in schema public revoke execute on functions from %I', role_name);
  end loop;
end
$$;
