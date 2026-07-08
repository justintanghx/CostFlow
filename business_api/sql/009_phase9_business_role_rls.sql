-- Phase 9 business_api restricted-role RLS policies.
--
-- The business_api service connects as costflow_business, not as Supabase's
-- request-scoped authenticated role. Tables that already have RLS enabled need
-- explicit policies for this server-side role, otherwise the service sees zero
-- rows even when table grants exist. This migration is idempotent and does not
-- disable RLS or add costflow_business to broader roles.

do $$
declare
  role_name text := 'costflow_business';
  table_name text;
  writable_tables text[] := array[
    'business_revisions',
    'business_mutations',
    'business_compute_jobs',
    'business_diagnostics',
    'business_report_snapshots',
    'data_source_meta',
    'external_cost_snapshots',
    'source_import_batches',
    'source_transactions'
  ];
  readable_tables text[] := array[
    'ai_cost_analysis',
    'cell_state',
    'cloud_budget_import_batches',
    'cloud_budget_rows',
    'cloud_contract_ledger',
    'cloud_contract_ledger_lines',
    'cloud_contract_row_overrides',
    'cloud_cost_code_dict',
    'cloud_cost_code_overrides',
    'cloud_cost_snapshots',
    'cloud_custom_cell_values',
    'cloud_custom_columns',
    'cloud_filter_synonyms',
    'cloud_off_process_cost',
    'cloud_permission_rules',
    'cloud_project_budget_tabs',
    'cloud_project_budget_versions',
    'cloud_project_cost_overrides',
    'cloud_project_mapping',
    'cloud_project_master',
    'cloud_project_profile',
    'cloud_report_revision_versions',
    'cloud_report_snapshots',
    'cloud_report_versions',
    'cloud_rescue_requests',
    'cloud_user_column_preferences',
    'cloud_user_project_permissions',
    'cloud_vendor_mapping',
    'cloud_vendor_master',
    'cloud_worker_master',
    'split_rows'
  ];
begin
  if not exists (select 1 from pg_roles where rolname = role_name) then
    raise notice 'role % does not exist; skipping business_api RLS policies', role_name;
    return;
  end if;

  foreach table_name in array writable_tables loop
    if to_regclass('public.' || table_name) is not null then
      execute format('grant select, insert, update, delete on table public.%I to %I', table_name, role_name);
      execute format('drop policy if exists costflow_business_all on public.%I', table_name);
      execute format(
        'create policy costflow_business_all on public.%I for all to %I using (true) with check (true)',
        table_name,
        role_name
      );
    end if;
  end loop;

  foreach table_name in array readable_tables loop
    if to_regclass('public.' || table_name) is not null then
      execute format('grant select on table public.%I to %I', table_name, role_name);
      if not (table_name = any(writable_tables)) then
        execute format('drop policy if exists costflow_business_select on public.%I', table_name);
        execute format(
          'create policy costflow_business_select on public.%I for select to %I using (true)',
          table_name,
          role_name
        );
      end if;
    end if;
  end loop;
end
$$;
