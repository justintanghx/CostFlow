"""Organization business rows and their portable, content-bound directories."""

import hashlib
import json

# Domain tables only. User sessions, credentials, user-specific preferences,
# mutation queues, diagnostics and database administration never enter a client.
BUSINESS_TABLES = tuple(
    sorted(
        """
ai_cost_analysis business_contract_attribution_rows business_contract_rollup_rows business_event_scope_heads
business_financial_ledger_comparisons business_financial_ledger_flags
business_financial_ledger_links business_financial_ledgers
business_flow_projection_leaf_rows business_flow_projection_rollups business_flow_projection_rows
business_project_analysis_heads business_project_analysis_rows business_project_financial_heads
business_project_financial_presentations business_project_financial_publications
business_project_financial_versions business_project_rollup_rows business_project_rollup_snapshot_compact
business_project_runtime_snapshots business_retained_flow_recognition business_source_metadata
business_supplier_rollup_rows business_vendor_resolution_rows cell_state cloud_budget_import_batches
cloud_budget_rows cloud_contract_ledger cloud_contract_ledger_lines cloud_contract_row_overrides
cloud_cost_code_dict cloud_cost_code_overrides cloud_cost_snapshots cloud_custom_cell_values
cloud_custom_columns cloud_filter_synonyms cloud_knowledge_base_entries cloud_labor_entries
cloud_labor_recognition_rules cloud_legacy_project_owners cloud_off_process_cost cloud_off_process_payments
cloud_project_budget_tabs cloud_project_budget_versions cloud_project_cost_overrides cloud_project_mapping
cloud_project_master cloud_project_profile cloud_reconciliation_results cloud_report_definitions
cloud_report_revision_versions cloud_report_snapshots cloud_report_versions cloud_source_batches
cloud_source_import_versions cloud_source_rows cloud_source_version_records cloud_vendor_mapping
cloud_vendor_master source_import_batches source_transactions split_rows
""".split()
    )
)


def configure_record_encoding(connection):
    """Use the same lossless PostgreSQL wire text in release and ordinary API reads."""
    connection.execute("""
        SELECT set_config('extra_float_digits','3',true), set_config('TimeZone','UTC',true),
               set_config('DateStyle','ISO, YMD',true), set_config('IntervalStyle','postgres',true),
               set_config('bytea_output','hex',true)
    """)


def bucket_for(identity):
    return hashlib.sha256(identity.encode()).digest()[0]


def directory_hash(entries):
    digest = hashlib.sha256()
    for identity in sorted(entries):
        digest.update(hashlib.sha256(identity.encode()).hexdigest().encode("ascii"))
        digest.update(entries[identity].encode("ascii"))
    return digest.hexdigest()


def directory_bytes(entries):
    return json.dumps(entries, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def catalog_membership(rows):
    """Project identities and exact selections available in the project picker."""
    directory = set()
    groups = {}
    for item in rows:
        values = item["values"]
        project = str(
            values.get("project_uid") or values.get("project_id") or values.get("entity_id") or ""
        ).strip()
        if project:
            directory.add(project)
        for dimension in ("project_info_project_type", "project_info_cost_owner"):
            member = str(values.get(dimension) or "").strip()
            if project and member:
                groups.setdefault((dimension, member), set()).add(project)
    return sorted(directory), sorted(
        {tuple(sorted(projects)) for projects in groups.values() if len(projects) > 1}
    )
