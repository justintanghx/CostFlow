"""Impact rules used before real cloud writes are enabled.

These rules are the first code-level expression of the influence network: a
mutation declares what it changes, and the service derives the read models,
compute jobs and cache scopes that must be refreshed.
"""

from __future__ import annotations

from .models import ImpactManifest, ImpactRule

DEFAULT_RULES: tuple[ImpactRule, ...] = (
    ImpactRule(
        operation="bind",
        entity_type="project_mapping",
        direct_tables=["project_mapping"],
        read_models=["project_resolution", "flow_projection", "analysis_views"],
        compute_jobs=["rebuild_project_resolution", "recalculate_project_rollups"],
        cache_scopes=["project", "source"],
    ),
    ImpactRule(
        operation="unbind",
        entity_type="project_mapping",
        direct_tables=["project_mapping"],
        read_models=["project_resolution", "flow_projection", "analysis_views"],
        compute_jobs=["rebuild_project_resolution", "recalculate_project_rollups"],
        cache_scopes=["project", "source"],
    ),
    ImpactRule(
        operation="restore_automatic",
        entity_type="project_mapping",
        direct_tables=["project_mapping"],
        read_models=["project_resolution", "flow_projection", "analysis_views"],
        compute_jobs=["rebuild_project_resolution", "recalculate_project_rollups"],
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
        compute_jobs=["rebuild_project_resolution", "recalculate_project_rollups"],
        cache_scopes=["global", "project"],
    ),
    ImpactRule(
        operation="upsert",
        entity_type="vendor_master",
        direct_tables=["vendor_master"],
        read_models=["vendor_resolution", "supplier_analysis", "analysis_views"],
        compute_jobs=["rebuild_vendor_resolution", "recalculate_supplier_rollups"],
        cache_scopes=["global", "vendor", "project"],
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
        compute_jobs=["rebuild_project_resolution", "recalculate_project_rollups"],
        cache_scopes=["global", "project"],
    ),
    ImpactRule(
        operation="delete",
        entity_type="vendor_master",
        direct_tables=["vendor_master"],
        read_models=["vendor_resolution", "supplier_analysis", "analysis_views"],
        compute_jobs=["rebuild_vendor_resolution", "recalculate_supplier_rollups"],
        cache_scopes=["global", "vendor", "project"],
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
        compute_jobs=["rebuild_project_resolution", "recalculate_project_rollups"],
        cache_scopes=["global", "project"],
    ),
    ImpactRule(
        operation="import",
        entity_type="vendor_master",
        direct_tables=["vendor_master"],
        read_models=["vendor_resolution", "supplier_analysis", "analysis_views"],
        compute_jobs=["rebuild_vendor_resolution", "recalculate_supplier_rollups"],
        cache_scopes=["global", "vendor", "project"],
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
        compute_jobs=["rebuild_split_rows", "recalculate_project_rollups"],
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
        entity_type="worker_master",
        direct_tables=["worker_master"],
        read_models=["project_cost_summary", "analysis_views"],
        compute_jobs=["recalculate_project_rollups"],
        cache_scopes=["global", "project"],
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
        read_models=["project_cost_summary", "analysis_views", "report_snapshots"],
        compute_jobs=["recalculate_project_rollups"],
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
        entity_type="custom_cell_value",
        direct_tables=["custom_cell_values"],
        read_models=["project_info", "project_cost_summary", "report_snapshots"],
        compute_jobs=[],
        cache_scopes=["project"],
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

    def manifest(self) -> ImpactManifest:
        return ImpactManifest(rules=list(self._rules))

    def resolve(self, operation: str, entity_type: str) -> ImpactRule:
        key = ((operation or "").strip(), (entity_type or "").strip())
        return self._by_key.get(key, FALLBACK_RULE)
