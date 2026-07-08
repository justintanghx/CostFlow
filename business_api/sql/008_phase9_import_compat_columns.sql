-- Phase 9 import compatibility columns.
--
-- This migration is intentionally additive and idempotent. It aligns older
-- remote public schemas with the current local mirror columns needed by the
-- Phase 9 bundle importer.

alter table if exists public.cloud_project_master
  add column if not exists project_number text;

alter table if exists public.cloud_vendor_master
  add column if not exists vendor_number text;

do $$
declare
  t text;
  tables text[] := array[
    'cell_state',
    'cloud_vendor_master',
    'cloud_project_budget_versions',
    'cloud_project_budget_tabs',
    'cloud_contract_ledger',
    'cloud_contract_ledger_lines',
    'cloud_contract_row_overrides',
    'cloud_cost_code_dict',
    'cloud_cost_snapshots',
    'cloud_permission_rules',
    'cloud_user_column_preferences',
    'cloud_worker_master'
  ];
begin
  foreach t in array tables loop
    if to_regclass('public.' || t) is not null then
      execute format('alter table public.%I add column if not exists content_hash text', t);
    end if;
  end loop;
end
$$;
