-- Wake the organization edition publisher only after actual business writes commit.
-- No business values enter the notification. PostgreSQL folds identical messages
-- within a transaction; rollback discards them.
create function public.costflow_notify_business_edition() returns trigger
language plpgsql set search_path = pg_catalog as $notify$
begin
    if tg_op in ('INSERT','DELETE') then
        if not exists(select 1 from edition_changed_rows) then
            return null;
        end if;
    end if;
    perform pg_notify('costflow_business_edition', '');
    return null;
end;
$notify$;

do $install$
declare
    relation_name text;
begin
    foreach relation_name in array array[
        'ai_cost_analysis', 'business_contract_attribution_rows',
        'business_contract_rollup_rows', 'business_event_scope_heads',
        'business_financial_ledger_comparisons', 'business_financial_ledger_flags',
        'business_financial_ledger_links', 'business_financial_ledgers',
        'business_flow_projection_leaf_rows', 'business_flow_projection_rollups',
        'business_flow_projection_rows', 'business_project_analysis_heads',
        'business_project_analysis_rows', 'business_project_financial_heads',
        'business_project_financial_presentations', 'business_project_financial_publications',
        'business_project_financial_versions', 'business_project_rollup_rows',
        'business_project_rollup_snapshot_compact', 'business_project_runtime_snapshots',
        'business_report_snapshots', 'business_retained_flow_recognition',
        'business_source_metadata', 'business_supplier_rollup_rows',
        'business_vendor_resolution_rows', 'cell_state',
        'cloud_budget_import_batches', 'cloud_budget_rows',
        'cloud_contract_ledger', 'cloud_contract_ledger_lines',
        'cloud_contract_row_overrides', 'cloud_cost_code_dict',
        'cloud_cost_code_overrides', 'cloud_cost_snapshots',
        'cloud_custom_cell_values', 'cloud_custom_columns',
        'cloud_filter_synonyms', 'cloud_knowledge_base_entries',
        'cloud_labor_entries', 'cloud_labor_recognition_rules',
        'cloud_legacy_project_owners', 'cloud_off_process_cost',
        'cloud_off_process_payments', 'cloud_project_budget_tabs',
        'cloud_project_budget_versions', 'cloud_project_cost_overrides',
        'cloud_project_mapping', 'cloud_project_master',
        'cloud_project_profile', 'cloud_reconciliation_results',
        'cloud_report_definitions', 'cloud_report_revision_versions',
        'cloud_report_snapshots', 'cloud_report_versions',
        'cloud_source_batches', 'cloud_source_import_versions',
        'cloud_source_rows', 'cloud_source_version_records',
        'cloud_vendor_mapping', 'cloud_vendor_master',
        'source_import_batches', 'source_transactions',
        'split_rows'
    ] loop
        execute format('create trigger costflow_edition_insert after insert on public.%I
                        referencing new table as edition_changed_rows
                        for each statement execute function public.costflow_notify_business_edition()', relation_name);
        execute format('create trigger costflow_edition_delete after delete on public.%I
                        referencing old table as edition_changed_rows
                        for each statement execute function public.costflow_notify_business_edition()', relation_name);
        execute format('create trigger costflow_edition_content after update on public.%I
                        for each row when (old.* is distinct from new.*)
                        execute function public.costflow_notify_business_edition()', relation_name);
        execute format('create trigger costflow_edition_truncate after truncate on public.%I
                        for each statement execute function public.costflow_notify_business_edition()', relation_name);
    end loop;
end;
$install$;
