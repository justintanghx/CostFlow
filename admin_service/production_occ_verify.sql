-- CostFlow production OCC verification.
-- Expected clean output:
--   occ_function_missing      NONE
--   stamp_missing             NONE
--   occ_missing               NONE
--   occ_unexpected_excluded   NONE
--   rls_missing               NONE

\set ON_ERROR_STOP on

select 'occ_function_missing' as check_name,
       case
         when to_regprocedure('public.cf_reject_stale_write()') is null
           then 'cf_reject_stale_write'
         else 'NONE'
       end as result;

with expected(table_name) as (
  values
    ('cloud_project_profile'),
    ('cloud_project_cost_overrides'),
    ('cloud_project_mapping'),
    ('cloud_project_master'),
    ('cloud_vendor_master'),
    ('cloud_vendor_mapping'),
    ('cloud_cost_code_dict'),
    ('cloud_custom_cell_values'),
    ('cloud_contract_ledger'),
    ('cloud_contract_ledger_lines'),
    ('cloud_worker_master'),
    ('cloud_permission_rules'),
    ('cloud_cost_code_overrides'),
    ('cell_state')
)
select 'stamp_missing' as check_name,
       coalesce(string_agg(e.table_name, ',' order by e.table_name), 'NONE') as result
from expected e
where to_regclass('public.' || e.table_name) is not null
  and not exists (
    select 1
    from information_schema.triggers t
    where t.trigger_schema = 'public'
      and t.event_object_table = e.table_name
      and t.trigger_name = 'cf_stamp_server_time'
  );

with expected(table_name) as (
  values
    ('cloud_project_profile'),
    ('cloud_project_cost_overrides'),
    ('cloud_project_mapping'),
    ('cloud_project_master'),
    ('cloud_vendor_master'),
    ('cloud_vendor_mapping'),
    ('cloud_cost_code_dict'),
    ('cloud_custom_cell_values'),
    ('cloud_contract_ledger'),
    ('cloud_contract_ledger_lines'),
    ('cloud_worker_master'),
    ('cloud_off_process_cost'),
    ('cloud_permission_rules'),
    ('cloud_project_budget_versions'),
    ('cloud_project_budget_tabs'),
    ('cloud_budget_import_batches'),
    ('cloud_budget_rows'),
    ('cloud_cost_snapshots'),
    ('cloud_report_versions'),
    ('cloud_contract_row_overrides'),
    ('cloud_custom_columns'),
    ('cloud_user_column_preferences'),
    ('cloud_filter_synonyms'),
    ('cloud_user_project_permissions'),
    ('cloud_cost_code_overrides'),
    ('ai_cost_analysis')
)
select 'occ_missing' as check_name,
       coalesce(string_agg(e.table_name, ',' order by e.table_name), 'NONE') as result
from expected e
where to_regclass('public.' || e.table_name) is not null
  and not exists (
    select 1
    from information_schema.triggers t
    where t.trigger_schema = 'public'
      and t.event_object_table = e.table_name
      and t.trigger_name = 'cf_reject_stale_write'
  );

with excluded(table_name) as (
  values
    ('split_rows'),
    ('cell_state'),
    ('cloud_source_batches'),
    ('cloud_audit_log')
)
select 'occ_unexpected_excluded' as check_name,
       coalesce(string_agg(e.table_name, ',' order by e.table_name), 'NONE') as result
from excluded e
where exists (
  select 1
  from information_schema.triggers t
  where t.trigger_schema = 'public'
    and t.event_object_table = e.table_name
    and t.trigger_name = 'cf_reject_stale_write'
);

select 'rls_missing' as check_name,
       case
         when exists (
           select 1
           from pg_class c
           join pg_namespace n on n.oid = c.relnamespace
           join pg_policy p on p.polrelid = c.oid
           where n.nspname = 'public'
             and c.relname = 'cloud_cost_code_overrides'
             and c.relrowsecurity
         ) then 'NONE'
         else 'cloud_cost_code_overrides'
       end as result;

