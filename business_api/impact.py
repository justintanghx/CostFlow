"""Impact rules used before real cloud writes are enabled.

These rules are the first code-level expression of the influence network: a
mutation declares what it changes, and the service derives the read models,
compute jobs and cache scopes that must be refreshed.
"""

from __future__ import annotations

from .models import ImpactManifest, ImpactRule


def mutation_changes_financial_values(body) -> bool:
    """Only these typed text overrides are proven independent of all amounts."""
    if body.entity_type == "split_row" and body.operation == "update":
        from .postgres_mutations import _descriptor_field_key

        return _descriptor_field_key(body) != "remark"
    if body.operation not in {"upsert", "delete", "restore"}:
        return True
    if body.entity_type == "project_profile" and body.operation == "upsert":
        # Project type is display-only. Participation changes are resolved
        # against the stored profile inside the mutation transaction.
        return body.payload.get("field_key") != "project_type"
    if body.entity_type == "cell_state":
        from .postgres_mutations import _cell_state_identity

        return _cell_state_identity(body)[1] != "remark"
    note_fields = {"cost_code_override": "unincurred_remark",
                   "project_cost_override": "override_pending_cost_note"}
    if body.entity_type not in note_fields:
        return True
    field = str(body.payload.get("field_key") or body.field_key or str(body.entity_id).rpartition(":")[2])
    return field != note_fields[body.entity_type]


DEFAULT_RULES: tuple[ImpactRule, ...] = (
    ImpactRule(
        operation="bind",
        entity_type="project_mapping",
        direct_tables=["project_mapping"],
        read_models=["project_resolution", "flow_projection", "analysis_views"],
        compute_jobs=[
            "rebuild_project_resolution",
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        ],
        cache_scopes=["project", "source"],
    ),
    ImpactRule(
        operation="unbind",
        entity_type="project_mapping",
        direct_tables=["project_mapping"],
        read_models=["project_resolution", "flow_projection", "analysis_views"],
        compute_jobs=[
            "rebuild_project_resolution",
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        ],
        cache_scopes=["project", "source"],
    ),
    ImpactRule(
        operation="restore_automatic",
        entity_type="project_mapping",
        direct_tables=["project_mapping"],
        read_models=["project_resolution", "flow_projection", "analysis_views"],
        compute_jobs=[
            "rebuild_project_resolution",
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        ],
        cache_scopes=["project", "source"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="project_master",
        direct_tables=["project_master"],
        read_models=[
            "project_resolution",
            "project_cost_summary",
            "analysis_views",
            "report_snapshots",
        ],
        compute_jobs=[
            "rebuild_project_resolution",
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        ],
        cache_scopes=["global", "project"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="vendor_master",
        direct_tables=["vendor_master"],
        read_models=["vendor_resolution", "supplier_analysis", "contract_planning", "analysis_views"],
        compute_jobs=["rebuild_vendor_resolution", "recalculate_supplier_rollups",
                      "recalculate_contract_rollups", "recalculate_project_rollups"],
        cache_scopes=["global", "vendor", "contract", "project"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="project_master",
        direct_tables=["project_master"],
        read_models=[
            "project_resolution",
            "project_cost_summary",
            "analysis_views",
            "report_snapshots",
        ],
        compute_jobs=[
            "rebuild_project_resolution",
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        ],
        cache_scopes=["global", "project"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="vendor_master",
        direct_tables=["vendor_master"],
        read_models=["vendor_resolution", "supplier_analysis", "contract_planning", "analysis_views"],
        compute_jobs=["rebuild_vendor_resolution", "recalculate_supplier_rollups",
                      "recalculate_contract_rollups", "recalculate_project_rollups"],
        cache_scopes=["global", "vendor", "contract", "project"],
    ),
    ImpactRule(
        operation="import",
        entity_type="source_rows",
        direct_tables=["source_transactions", "source_versions"],
        read_models=[
            "split_rows",
            "vendor_resolution",
            "supplier_analysis",
            "project_cost_summary",
            "analysis_views",
            "report_snapshots",
        ],
        compute_jobs=[
            "fingerprint_source_rows",
            "rebuild_split_rows",
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        ],
        cache_scopes=["source", "project", "global"],
    ),
    ImpactRule(
        operation="import",
        entity_type="project_master",
        direct_tables=["project_master"],
        read_models=["project_resolution", "project_cost_summary", "analysis_views"],
        compute_jobs=[
            "rebuild_project_resolution",
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        ],
        cache_scopes=["global", "project"],
    ),
    ImpactRule(
        operation="import",
        entity_type="vendor_master",
        direct_tables=["vendor_master"],
        read_models=["vendor_resolution", "supplier_analysis", "contract_planning", "analysis_views"],
        compute_jobs=["rebuild_vendor_resolution", "recalculate_supplier_rollups",
                      "recalculate_contract_rollups", "recalculate_project_rollups"],
        cache_scopes=["global", "vendor", "contract", "project"],
    ),
    ImpactRule(
        operation="import",
        entity_type="project_profile",
        direct_tables=["project_profiles"],
        read_models=["project_info", "project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project"],
    ),
    ImpactRule(
        operation="import",
        entity_type="cost_code_dict",
        direct_tables=["cost_code_dict"],
        read_models=["split_rows", "project_cost_summary", "analysis_views"],
        compute_jobs=["scan_cost_code_projection_changes", "recalculate_project_rollups"],
        cache_scopes=["global", "source", "project"],
    ),
    ImpactRule(
        operation="import",
        entity_type="contract_ledger",
        direct_tables=["contract_ledger", "contract_ledger_lines"],
        read_models=["contract_planning", "project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_contract_rollups", "recalculate_project_rollups"],
        cache_scopes=["project", "contract"],
    ),
    ImpactRule(
        operation="import",
        entity_type="off_process_cost",
        direct_tables=["off_process_cost"],
        read_models=["off_process_costs", "project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="import",
        entity_type="project_budget_version",
        direct_tables=["project_budget_versions", "project_budget_tabs"],
        read_models=["project_cost_summary", "analysis_views", "report_snapshots"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="update",
        entity_type="split_row",
        direct_tables=["split_rows"],
        read_models=[
            "flow_projection",
            "vendor_resolution",
            "supplier_analysis",
            "project_cost_summary",
            "analysis_views",
            "report_snapshots",
        ],
        compute_jobs=[
            "rebuild_split_rows",
            "rebuild_vendor_resolution",
            "recalculate_contract_rollups",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        ],
        cache_scopes=["project", "record"],
    ),
    ImpactRule(
        operation="insert",
        entity_type="split_row",
        direct_tables=["split_rows"],
        read_models=[
            "flow_projection",
            "vendor_resolution",
            "supplier_analysis",
            "project_cost_summary",
            "analysis_views",
            "report_snapshots",
        ],
        compute_jobs=[
            "rebuild_split_rows",
            "rebuild_vendor_resolution",
            "recalculate_contract_rollups",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        ],
        cache_scopes=["project", "record"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="split_row",
        direct_tables=["split_rows"],
        read_models=[
            "flow_projection",
            "vendor_resolution",
            "supplier_analysis",
            "project_cost_summary",
            "analysis_views",
            "report_snapshots",
        ],
        compute_jobs=[
            "rebuild_split_rows",
            "rebuild_vendor_resolution",
            "recalculate_contract_rollups",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        ],
        cache_scopes=["project", "record"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="split_row",
        direct_tables=["split_rows"],
        read_models=[
            "flow_projection",
            "vendor_resolution",
            "supplier_analysis",
            "project_cost_summary",
            "analysis_views",
            "report_snapshots",
        ],
        compute_jobs=[
            "rebuild_split_rows",
            "rebuild_vendor_resolution",
            "recalculate_contract_rollups",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        ],
        cache_scopes=["project", "record"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="project_profile",
        direct_tables=["project_profiles"],
        read_models=["project_info", "project_cost_summary", "report_snapshots"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="project_cost_override",
        direct_tables=["project_cost_overrides"],
        read_models=["project_cost_summary", "report_snapshots"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="cost_code_override",
        direct_tables=["cloud_cost_code_overrides"],
        read_models=["project_cost_summary", "analysis_views", "report_snapshots"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="custom_cell_value",
        direct_tables=["custom_cell_values"],
        read_models=["project_info", "project_cost_summary", "metrics", "report_snapshots"],
        compute_jobs=[],
        cache_scopes=["project", "view", "global"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="custom_column",
        direct_tables=["custom_columns"],
        read_models=["project_info", "project_cost_summary"],
        compute_jobs=[],
        cache_scopes=["global"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="contract_row_override",
        direct_tables=["contract_row_overrides"],
        read_models=["contract_planning", "project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_contract_rollups", "recalculate_project_rollups"],
        cache_scopes=["project", "contract", "record"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="contract_vendor_resolution_override",
        direct_tables=["custom_cell_values"],
        read_models=[
            "split_rows",
            "contract_planning",
            "project_cost_summary",
            "analysis_views",
        ],
        compute_jobs=[
            "rebuild_split_rows",
            "recalculate_contract_rollups",
            "recalculate_project_rollups",
        ],
        cache_scopes=["source", "project", "contract", "vendor"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="financial_ledger",
        direct_tables=["financial_ledgers", "off_process_cost", "off_process_payments", "cell_state"],
        read_models=["off_process_costs", "project_cost_summary", "analysis_views", "payment_timeline"],
        compute_jobs=["recalculate_contract_rollups", "recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="off_process_cost",
        direct_tables=["off_process_cost"],
        read_models=[
            "off_process_costs",
            "project_cost_summary",
            "analysis_views",
            "report_snapshots",
        ],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="off_process_cost",
        direct_tables=["off_process_cost"],
        read_models=["off_process_costs", "project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="off_process_cost",
        direct_tables=["off_process_cost"],
        read_models=["off_process_costs", "project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="off_process_payment",
        direct_tables=["off_process_payments"],
        read_models=["off_process_costs", "payment_timeline", "project_cost_summary"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="off_process_payment",
        direct_tables=["off_process_payments"],
        read_models=["off_process_costs", "payment_timeline", "project_cost_summary"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="off_process_payment",
        direct_tables=["off_process_payments"],
        read_models=["off_process_costs", "payment_timeline", "project_cost_summary"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="cost_code_dict",
        direct_tables=["cost_code_dict"],
        read_models=["cost_code_dict", "split_rows", "analysis_views"],
        compute_jobs=["scan_cost_code_projection_changes", "recalculate_project_rollups"],
        cache_scopes=["global", "source", "project"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="cost_code_dict",
        direct_tables=["cost_code_dict"],
        read_models=["cost_code_dict", "split_rows", "analysis_views"],
        compute_jobs=["scan_cost_code_projection_changes", "recalculate_project_rollups"],
        cache_scopes=["global", "source", "project"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="cost_code_dict",
        direct_tables=["cost_code_dict"],
        read_models=["cost_code_dict", "split_rows", "analysis_views"],
        compute_jobs=["scan_cost_code_projection_changes", "recalculate_project_rollups"],
        cache_scopes=["global", "source", "project"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="knowledge_base_entry",
        direct_tables=["cloud_knowledge_base_entries"],
        read_models=["knowledge_base"],
        compute_jobs=[],
        cache_scopes=["global"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="user_column_pref",
        direct_tables=["cloud_user_column_preferences"],
        read_models=["runtime_snapshot"],
        compute_jobs=[],
        cache_scopes=["account", "view"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="user_column_pref",
        direct_tables=["cloud_user_column_preferences"],
        read_models=["runtime_snapshot"],
        compute_jobs=[],
        cache_scopes=["account", "view"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="user_column_pref",
        direct_tables=["cloud_user_column_preferences"],
        read_models=["runtime_snapshot"],
        compute_jobs=[],
        cache_scopes=["account", "view"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="cell_state",
        direct_tables=["cell_state"],
        read_models=["flow_projection", "project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "record"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="vendor_resolution_override",
        direct_tables=["cell_state"],
        read_models=["vendor_resolution", "supplier_analysis", "analysis_views"],
        compute_jobs=[
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        ],
        cache_scopes=["global", "vendor", "project", "record"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="flow_amount_override",
        direct_tables=["cell_state"],
        read_models=[
            "flow_projection",
            "vendor_resolution",
            "supplier_analysis",
            "project_cost_summary",
            "analysis_views",
        ],
        compute_jobs=[
            "rebuild_split_rows",
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        ],
        cache_scopes=["global", "vendor", "project", "record"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="cell_state",
        direct_tables=["cell_state"],
        read_models=["flow_projection", "project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "record"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="cell_state",
        direct_tables=["cell_state"],
        read_models=["flow_projection", "project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "record"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="cost_report_snapshot",
        direct_tables=["cloud_cost_snapshots"],
        read_models=["cost_report", "report_snapshots"],
        compute_jobs=[],
        cache_scopes=["project"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="cost_report_snapshot",
        direct_tables=["cloud_cost_snapshots"],
        read_models=["cost_report", "report_snapshots"],
        compute_jobs=[],
        cache_scopes=["project"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="knowledge_base_entry",
        direct_tables=["cloud_knowledge_base_entries"],
        read_models=["knowledge_base"],
        compute_jobs=[],
        cache_scopes=["global"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="knowledge_base_entry",
        direct_tables=["cloud_knowledge_base_entries"],
        read_models=["knowledge_base"],
        compute_jobs=[],
        cache_scopes=["global"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="reconciliation_result",
        direct_tables=["cloud_reconciliation_results"],
        read_models=["reconciliation_results"],
        compute_jobs=[],
        cache_scopes=["global", "record"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="reconciliation_result",
        direct_tables=["cloud_reconciliation_results"],
        read_models=["reconciliation_results"],
        compute_jobs=[],
        cache_scopes=["global", "record"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="reconciliation_result",
        direct_tables=["cloud_reconciliation_results"],
        read_models=["reconciliation_results"],
        compute_jobs=[],
        cache_scopes=["global", "record"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="ai_cost_analysis",
        direct_tables=["ai_cost_analysis"],
        read_models=["ai_cost_analysis", "analysis_views"],
        compute_jobs=[],
        cache_scopes=["project", "record"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="ai_cost_analysis",
        direct_tables=["ai_cost_analysis"],
        read_models=["ai_cost_analysis", "analysis_views"],
        compute_jobs=[],
        cache_scopes=["project", "record"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="ai_cost_analysis",
        direct_tables=["ai_cost_analysis"],
        read_models=["ai_cost_analysis", "analysis_views"],
        compute_jobs=[],
        cache_scopes=["project", "record"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="source_version_record",
        direct_tables=["cloud_source_version_records"],
        read_models=["source_versions", "source_metadata"],
        compute_jobs=[],
        cache_scopes=["source", "global"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="source_version_record",
        direct_tables=["cloud_source_version_records"],
        read_models=["source_versions", "source_metadata"],
        compute_jobs=[],
        cache_scopes=["source", "global"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="source_version_record",
        direct_tables=["cloud_source_version_records"],
        read_models=["source_versions", "source_metadata"],
        compute_jobs=[],
        cache_scopes=["source", "global"],
    ),
    ImpactRule(
        operation="soft_delete",
        entity_type="project_budget_version",
        direct_tables=["project_budget_versions", "project_budget_tabs"],
        read_models=["project_cost_summary", "analysis_views", "report_snapshots"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="project_budget_version",
        direct_tables=["project_budget_versions", "project_budget_tabs"],
        read_models=["project_cost_summary", "analysis_views", "report_snapshots"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="update_current",
        entity_type="project_budget_version",
        direct_tables=["project_budget_versions"],
        read_models=["project_cost_summary", "analysis_views", "report_snapshots"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="hard_delete",
        entity_type="project_budget_version",
        direct_tables=["project_budget_versions", "project_budget_tabs", "budget_rows"],
        read_models=["project_cost_summary", "analysis_views", "report_snapshots"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="rename",
        entity_type="project_budget_version",
        direct_tables=["project_budget_versions", "project_budget_tabs", "budget_rows"],
        read_models=["project_cost_summary", "analysis_views", "report_snapshots"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="set_current",
        entity_type="project_budget_version",
        direct_tables=["project_budget_versions", "project_budget_tabs"],
        read_models=["project_cost_summary", "analysis_views", "report_snapshots"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="project_budget_version",
        direct_tables=["project_budget_versions", "project_budget_tabs"],
        read_models=["project_cost_summary", "analysis_views", "report_snapshots"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["project", "global"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="contract_ledger",
        direct_tables=["contract_ledger", "contract_ledger_lines"],
        read_models=["contract_planning", "project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_contract_rollups", "recalculate_project_rollups"],
        cache_scopes=["project", "contract"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="contract_ledger",
        direct_tables=["contract_ledger", "contract_ledger_lines"],
        read_models=["contract_planning", "project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_contract_rollups", "recalculate_project_rollups"],
        cache_scopes=["project", "contract"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="contract_ledger",
        direct_tables=["contract_ledger", "contract_ledger_lines"],
        read_models=["contract_planning", "project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_contract_rollups", "recalculate_project_rollups"],
        cache_scopes=["project", "contract"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="contract_ledger_line",
        direct_tables=["contract_ledger_lines"],
        read_models=["contract_planning", "project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_contract_rollups", "recalculate_project_rollups"],
        cache_scopes=["project", "contract"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="contract_ledger_line",
        direct_tables=["contract_ledger_lines"],
        read_models=["contract_planning", "project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_contract_rollups", "recalculate_project_rollups"],
        cache_scopes=["project", "contract"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="contract_ledger_line",
        direct_tables=["contract_ledger_lines"],
        read_models=["contract_planning", "project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_contract_rollups", "recalculate_project_rollups"],
        cache_scopes=["project", "contract"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="project_master",
        direct_tables=["project_master"],
        read_models=["project_resolution", "project_cost_summary", "analysis_views"],
        compute_jobs=[
            "rebuild_project_resolution",
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        ],
        cache_scopes=["global", "project"],
    ),
    ImpactRule(
        operation="restore",
        entity_type="vendor_master",
        direct_tables=["vendor_master"],
        read_models=["vendor_resolution", "supplier_analysis", "contract_planning", "analysis_views"],
        compute_jobs=["rebuild_vendor_resolution", "recalculate_supplier_rollups",
                      "recalculate_contract_rollups", "recalculate_project_rollups"],
        cache_scopes=["global", "vendor", "contract", "project"],
    ),
)

FALLBACK_RULE = ImpactRule(
    operation="*",
    entity_type="*",
    direct_tables=[],
    read_models=["unknown"],
    compute_jobs=["manual_review_required"],
    cache_scopes=["global"],
)


class ImpactGraph:
    def __init__(self, rules: tuple[ImpactRule, ...] = DEFAULT_RULES) -> None:
        self._rules = rules
        self._by_key = {(rule.operation, rule.entity_type): rule for rule in rules}

    def resolve_mutation(self, body) -> ImpactRule:
        impact = self.resolve(body.operation, body.entity_type)
        if (body.entity_type == "custom_cell_value" and body.operation == "upsert"
                and (body.entity_id or "").partition(":")[0].strip() in {"project_info", "cost_summary"}):
            # Project cells advance the project's dependency revision. Publish
            # a fresh input seal even when this is the only edit in the queue.
            return impact.model_copy(update={"compute_jobs": list(dict.fromkeys(
                [*impact.compute_jobs, "recalculate_project_rollups"]))})
        if (body.entity_type == "project_profile" and body.operation == "upsert"
                and body.payload.get("field_key") in {"show_in_cost_summary", "cost_owner"}):
            ownership = self.resolve("upsert", "project_master")
            return impact.model_copy(update={"compute_jobs": list(dict.fromkeys(
                [*ownership.compute_jobs, *impact.compute_jobs]))})
        return impact

    def manifest(self) -> ImpactManifest:
        return ImpactManifest(rules=list(self._rules))

    def resolve(self, operation: str, entity_type: str) -> ImpactRule:
        key = ((operation or "").strip(), (entity_type or "").strip())
        return self._by_key.get(key, FALLBACK_RULE)
