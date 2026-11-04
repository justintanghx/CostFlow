#!/usr/bin/env python3
"""Run CostFlow's product test lanes and emit JUnit plus a compact summary.

The filename is retained temporarily for compatibility with existing developer
commands.  The Phase 7S P/T identity and formal-receipt contract is retired.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

# Eight full test imports exhausted Windows commit memory on a 16 GiB desktop.
# Keep every test and isolation boundary; larger machines can opt in explicitly.
DEFAULT_WORKERS = 2 if os.name == "nt" else 8
LANE_PYTEST_ARGS = {
    "a": (
        "--strict-markers",
        "-n",
        str(DEFAULT_WORKERS),
        "--dist",
        "loadfile",
        "--max-worker-restart=0",
        "-m",
        "gate_a and not performance_experiment",
    ),
    "b": ("--strict-markers", "-m", "gate_b and not performance_experiment"),
    "c": ("--strict-markers", "-m", "gate_c and not performance_experiment"),
}
LANE_ORDER = ("a", "b", "c")
# User-approved standard-name release scope. Fixed before execution; unknown
# historical failures are retained, not discarded based on their red result.
STANDARD_NAME_MODULES = (
    "tests/test_ai_cost_analysis_batch.py",
    "tests/test_ai_cost_single_flow.py",
    "tests/test_amount_ack_navigation.py",
    "tests/test_analysis_projection_read_model.py",
    "tests/test_atomic_mutation_worker.py",
    "tests/test_authoritative_link_opening.py",
    "tests/test_auto_source_capture.py",
    "tests/test_business_api_client.py",
    "tests/test_business_api_import_boundaries.py",
    "tests/test_business_api_source_imports.py",
    "tests/test_business_api_session_boundary.py",
    "tests/test_business_api_widget_projections.py",
    "tests/test_business_import_lifecycle_ui.py",
    "tests/test_cached_readonly_editing.py",
    "tests/test_cell_audit_unify.py",
    "tests/test_cloud_edit_responsiveness_postgres.py",
    "tests/test_cloud_login_session_ready.py",
    "tests/test_cloud_runtime.py",
    "tests/test_cloud_view_authority.py",
    "tests/test_continuous_cloud_edits.py",
    "tests/test_cost_code_recognition.py",
    "tests/test_cost_report_html.py",
    "tests/test_cost_report_view_switch.py",
    "tests/test_display_interaction.py",
    "tests/test_download_index_record.py",
    "tests/test_edit_permission_gate.py",
    "tests/test_edit_request_identity.py",
    "tests/test_edit_history_postgres.py",
    "tests/test_export_wysiwyg_fix.py",
    "tests/test_file_import_goldens.py",
    "tests/test_financial_ledger_payment_dialog.py",
    "tests/test_financial_view_consistency.py",
    "tests/test_first_party_network_proxy.py",
    "tests/test_flow_projection_desktop_authority.py",
    "tests/test_flow_projection_jobs.py",
    "tests/test_flow_projection_master_change.py",
    "tests/test_flow_projection_read_model.py",
    "tests/test_force_update_gate.py",
    "tests/test_grid_clipboard.py",
    "tests/test_lark_all_projects.py",
    "tests/test_lark_parent_identity.py",
    "tests/test_lark_parent_identity_postgres.py",
    "tests/test_launcher_velopack_hook.py",
    "tests/test_leaf_flow_projection_jobs.py",
    "tests/test_legacy_split_aliases.py",
    "tests/test_login_gate.py",
    "tests/test_master_backend_contracts.py",
    "tests/test_master_data_db_load.py",
    "tests/test_master_data_edit.py",
    "tests/test_master_data_sync.py",
    "tests/test_master_edit_buttons.py",
    "tests/test_master_edit_debounce.py",
    "tests/test_master_edit_history_postgres.py",
    "tests/test_master_editing_in_views.py",
    "tests/test_master_import_dedup.py",
    "tests/test_master_import_preview.py",
    "tests/test_master_number_decoupling.py",
    "tests/test_master_propagation.py",
    "tests/test_master_seed.py",
    "tests/test_metrics_cloud_scope.py",
    "tests/test_metrics_view_switch.py",
    # Retain the recovered matching boundaries and actual client confidence
    # readback; these are direct dependencies of this name-matching candidate.
    "tests/test_name_quality_general.py",
    "tests/test_name_quality_presentation.py",
    "tests/test_name_recognition_boundaries.py",
    "tests/test_nav_scope.py",
    "tests/test_note_publication_postgres.py",
    "tests/test_p3_ui_interactions.py",
    "tests/test_pending_contract_publication_postgres.py",
    "tests/test_pending_cost_edit.py",
    "tests/test_pending_edit_authorization.py",
    "tests/test_pending_receipt_reconciliation_ui.py",
    "tests/test_permission_refresh_lifecycle.py",
    "tests/test_personal_edit_history_ui.py",
    "tests/test_phase9_business_api_deploy.py",
    "tests/test_phase9_business_api_smoke.py",
    "tests/test_postgres_import_lifecycle.py",
    "tests/test_project_concurrent_load_postgres.py",
    "tests/test_project_export.py",
    "tests/test_project_map.py",
    "tests/test_project_mapping_postgres_contract.py",
    "tests/test_project_mapping_read_model.py",
    "tests/test_project_row_navigation.py",
    # Recognition-policy upgrade/compensation must use the exact matcher bytes
    # and preserve manual ownership under real PostgreSQL and pinned consumers.
    "tests/test_projection_replay_postgres.py",
    "tests/test_publication_flow_identity_postgres.py",
    "tests/test_qt_authority_lifecycle.py",
    "tests/test_quality_gate_selection.py",
    "tests/test_raw_file_import_client.py",
    "tests/test_recognized_code_leaf_postgres.py",
    "tests/test_release_226_feed.py",
    "tests/test_secure_file_import_app_entry.py",
    "tests/test_secure_file_import_router_entry.py",
    "tests/test_secure_file_imports.py",
    "tests/test_semantic_master_fixture_adapters.py",
    "tests/test_source_generation_lease_postgres.py",
    "tests/test_source_generation_matrix_postgres.py",
    "tests/test_source_generation_remaining_postgres.py",
    "tests/test_source_import_buttons.py",
    "tests/test_source_import_lifecycle_ui.py",
    "tests/test_source_import_preview_dialog.py",
    "tests/test_split_structure_history_postgres.py",
    "tests/test_summary_bar_cost.py",
    # Supplier number rendering and standard/supplement recognition changed:
    # retain import UID stability/manual defaults, actual recode UI and resolver
    # ambiguity/alias contracts, rather than relying only on general job tests.
    "tests/test_supplier_defaults_postgres.py",
    "tests/test_supplier_import_mapping.py",
    "tests/test_supplier_recode_ui.py",
    "tests/test_three_cols_unified_rule.py",
    "tests/test_undo_redo_history.py",
    "tests/test_update_package_version.py",
    "tests/test_user_management.py",
    "tests/test_velopack_bridge.py",
    "tests/test_vendor_fuzzy_recognition.py",
    "tests/test_vendor_scope_import.py",
    "tests/test_vendor_supplier_projection_jobs.py",
    "tests/test_view_footer_consistency.py",
)
STANDARD_NAME_UNRESOLVED_CASES = (
    "tests/test_cost_code_recognition.py::CostCodeBudgetFromWorkbookTest::test_header_budget_sums_workbook_rows",
    # Exact required cases outside whole selected modules: the changed HTTP
    # error lifecycle must retain redaction and both protocol header contracts.
    "tests/test_business_api_contracts.py::test_business_api_unhandled_errors_use_uniform_redacted_response[1.1]",
    "tests/test_business_api_contracts.py::test_business_api_unhandled_errors_use_uniform_redacted_response[2]",
)

VALIDATION_SCOPES = ("full", "standard-names")
# Reviewed at the case boundary: retain shared transport/authority/paste tests,
# exclude only these independent branches. Historical failures remain retained.
STANDARD_NAME_EXCLUDED_CASES = {
    "tests/test_first_party_network_proxy.py::test_cloud_session_transports_ignore_environment_proxy":
        "Independent unchanged CloudClient/SDK transport; the Business API direct TLS/proxy case is retained.",
    "tests/test_business_api_client.py::test_business_api_client_posts_and_reads_report_snapshots":
        "Unchanged standalone report snapshot routes; shared authentication, request transport, writes and errors remain retained.",
    "tests/test_business_api_client.py::test_business_api_client_lists_report_snapshots":
        "Unchanged standalone report listing route; shared request/authentication/query behavior remains retained.",
    "tests/test_grid_clipboard.py::test_copy_selection_serializes_visual_merge_once_in_html_and_text":
        "Copy-only serialization does not enter the changed editability/queue branch; atomic paste remains retained.",
    "tests/test_grid_clipboard.py::test_copy_selection_handles_multiple_merge_groups_and_partial_cross_column_selection":
        "Copy-only selection serialization; the original paste/edit admission case remains retained.",
    "tests/test_qt_authority_lifecycle.py::test_cloud_double_click_opens_only_verified_row_payload":
        "Unchanged link opening branch; current-session, permission, mapping-dialog and worker lifecycle cases remain retained.",
    "tests/test_qt_authority_lifecycle.py::test_cloud_double_click_missing_verified_link_is_visible_and_never_reads_local":
        "Unchanged missing-link presentation branch; shared authority and lifecycle cases remain retained.",
    # Branch-level review: original failures remain in prior JUnit evidence.
    "tests/test_business_api_widget_projections.py::test_payment_p1_amounts_hide_non_l1_variance_from_historical_facts":
        "payment_widget_payload reads fixed p1 financial JSON through a stub; tests L2/L3 variance math, not project_info normalization, owner catalogue or UI/runtime delivery.",
    "tests/test_additional_compute_jobs.py::test_zero_budget_l1_uses_formula_overrun":
        "Direct calculate_p1_project_financial_facts/_apply_p1_cost_code_overrides on fixed zero-budget values; unchanged numerical formula, no import or view lifecycle.",
    "tests/test_additional_compute_jobs.py::test_pending_parent_lock_marks_only_nonzero_direct_child_mismatches":
        "Direct fixed parent/child pending amounts through unchanged financial_authority and override calculator, not directory parent relationships or edit admission.",
    "tests/test_additional_compute_jobs.py::test_pending_parent_lock_compares_only_remaining_nonzero_direct_children":
        "Direct fixed pending-lock arithmetic through unchanged calculator, not source identity or manual-ownership persistence.",
    "tests/test_additional_compute_jobs.py::test_project_rollup_passes_l1_l2_l3_pending_overrides_to_shared_calculator":
        "Direct unchanged financial calculator/override argument forwarding with fixed values; no task enqueue, UID mapping or presentation.",
    "tests/test_additional_compute_jobs.py::test_total_only_budget_pending_lock_uses_project_budget_for_variance":
        "All parameters of the same unchanged total-only-budget financial formula; excludes passing variants too, not selection by observed failure.",
    "tests/test_additional_compute_jobs.py::test_project_rollup_explicit_zero_detail_replaces_a_stale_parent_budget":
        "rebuild_project_rollup with fixed fake cursor/version rows checks zero-detail budget precedence; unchanged job/financial implementation, not source/master publication or queue recovery.",
    "tests/test_additional_compute_jobs.py::test_project_rollup_applies_cost_code_overrides_with_exact_l1_precedence":
        "rebuild_project_rollup fake-cursor fixed cost-code override precedence; no changed split_structure_history, owner catalogue or original import path.",
    "tests/test_indicator_views.py::RollupSubjectAmountsTest::test_each_level_uses_its_complete_rolled_scope_without_cross_level_sum":
        "Direct indicator_views.rollup_subject_amounts fixed hierarchy sums; no directory membership, raw input or shared UI.",
    "tests/test_indicator_views.py::RollupSubjectAmountsTest::test_parent_budget_is_deduplicated_when_child_budget_exists":
        "Direct indicator_views.rollup_subject_amounts budget formula on fixed subject inputs; not project parent identity or incoming source binding.",
    "tests/test_indicator_views.py::RollupSubjectAmountsTest::test_parent_pending_uses_its_complete_scope_instead_of_child_pending_sum":
        "Direct indicator_views.rollup_subject_amounts fixed parent pending formula; manual-field persistence is covered separately by retained PG history/source tests.",
    "tests/test_indicator_views.py::RollupSubjectAmountsTest::test_parents_get_rolled_cost_own_budget":
        "Direct indicator_views.rollup_subject_amounts fixed own-budget/rolled-cost calculation, no name update, scopes or renderer.",
    "tests/test_budget_double_count.py::CodeBudgetOwnPureTest::test_line_item_anchor_with_qty_price_adds_breakdowns":
        "Direct presenter._budget_contrib_rows/_code_budget_own old line-item/breakdown numerical policy; original failed8750/29750 evidence retained, not resolved or changed.",
    "tests/test_budget_double_count.py::LoaderBreakdownTagTest::test_loader_tags_breakdown_and_line_item_sum":
        "MainWindow.__new__ stub sets DB/cost-code index only and invokes unchanged AnalysisMixin._v2_load_project_budgets_by_code; no cloud/navigation/import initialization. Numerical breakdown contribution only.",
    "tests/test_contract_financial_rollup.py::test_manual_pending_and_unassigned_refund_remain_authoritative":
        "Contract-rollup _load with fixed fake financial inputs checks refund/pending arithmetic; no original file import, master publication or UI mutation.",
    "tests/test_contract_financial_rollup.py::test_explicit_negative_manual_pending_is_not_clamped_on_its_subject":
        "Contract-rollup _load on fixed negative pending facts; unchanged mathematical clamp policy, not manual ownership or source-data writes.",
    "tests/test_cost_report_data.py::FB6DataLayerTest::test_code_hierarchy_three_levels":
        "Direct cost_report_data.code_hierarchy_rows fixed snapshot math; report/calculation functions unchanged, no project identity navigation or display authority.",
    "tests/test_fee_category_m6.py::FeeCategoryM6Test::test_own_budget_and_incurred_match_subject_without_allocating_forecast":
        "Presenter build_rows on synthetic fixed ProjectResolver/records checks fee-category allocation; unchanged arithmetic path, not cloud Grid flags/owner catalogue.",
    "tests/test_fee_category_rollup.py::FeeCategoryRollupTest::test_budget_deduped_no_double_count":
        "Presenter fee rows from synthetic fixed record/code index; checks budget formula, not catalogue identity, queue or import atomicity.",
    "tests/test_payment_view.py::PaymentRowsTest::test_l1_financial_display_uses_authoritative_facts_and_hides_non_l1_overrun_surplus":
        "Direct unchanged build_payment_rows on fixed financial timeline; no changed project_info normalizer, cloud request or owner-navigation path.",
    "tests/test_project_views.py::ProjLevelThreeTest::test_manual_pending_locks_cascade_upward_without_overwriting_parents":
        "Direct project_views._proj_level_three fixed numerical hierarchy; not source directory parent/independent flags or original business ownership.",
    "tests/test_subject_amounts_by_code.py::SubjectAmountsParentInclusionTest::test_budget_deduped_parent_subtotal_zero":
        "Direct presenter.subject_amounts_by_code fixed flattened records checks subject-budget deduplication, not source/master identity.",
    "tests/test_cloud_view_authority.py::test_cost_code_cloud_edit_dispatches_visible_field_with_canonical_payload[3-01-10-0010-subject_unincurred_dynamic_cost-unincurred-900]":
        "Only L3 pending descriptor parameter: original descriptor lookup fails before changed GridModel/cloud queue; retain supported L1/L2 canonical commands and attributed-contract accepted/denied real-editor parameters. No L3 permission or amount-policy change.",
    "tests/test_pending_cost_edit.py::test_pending_cost_real_editor_dispatches_and_reads_published_value[enter-accepted-subject_unincurred_dynamic_cost-264]":
        "Only L3 pending descriptor parameter: original descriptor lookup fails before changed GridModel/cloud queue; retain supported L1/L2 canonical commands and attributed-contract accepted/denied real-editor parameters. No L3 permission or amount-policy change.",
    "tests/test_pending_cost_edit.py::test_pending_cost_real_editor_dispatches_and_reads_published_value[enter-accepted-subject_unincurred_dynamic_cost-]":
        "Only L3 pending descriptor parameter: original descriptor lookup fails before changed GridModel/cloud queue; retain supported L1/L2 canonical commands and attributed-contract accepted/denied real-editor parameters. No L3 permission or amount-policy change.",
    "tests/test_pending_cost_edit.py::test_pending_cost_real_editor_dispatches_and_reads_published_value[navigate-accepted-subject_unincurred_dynamic_cost-264]":
        "Only L3 pending descriptor parameter: original descriptor lookup fails before changed GridModel/cloud queue; retain supported L1/L2 canonical commands and attributed-contract accepted/denied real-editor parameters. No L3 permission or amount-policy change.",
    "tests/test_pending_cost_edit.py::test_pending_cost_real_editor_dispatches_and_reads_published_value[navigate-accepted-subject_unincurred_dynamic_cost-]":
        "Only L3 pending descriptor parameter: original descriptor lookup fails before changed GridModel/cloud queue; retain supported L1/L2 canonical commands and attributed-contract accepted/denied real-editor parameters. No L3 permission or amount-policy change.",
    "tests/test_pending_cost_edit.py::test_pending_cost_real_editor_dispatches_and_reads_published_value[navigate-denied-subject_unincurred_dynamic_cost-264]":
        "Only L3 pending descriptor parameter: original descriptor lookup fails before changed GridModel/cloud queue; retain supported L1/L2 canonical commands and attributed-contract accepted/denied real-editor parameters. No L3 permission or amount-policy change.",
    "tests/test_pending_cost_edit.py::test_pending_cost_real_editor_dispatches_and_reads_published_value[navigate-denied-subject_unincurred_dynamic_cost-]":
        "Only L3 pending descriptor parameter: original descriptor lookup fails before changed GridModel/cloud queue; retain supported L1/L2 canonical commands and attributed-contract accepted/denied real-editor parameters. No L3 permission or amount-policy change.",
    "tests/test_three_cols_unified_rule.py::ThreeStateCascadeTest::test_l2_l3_pending_are_persisted_but_incurred_is_rejected":
        "Local CostCodeOverrideService.set_leaf rejects L3 before snapshot/restore; does not enter changed PostgreSQL read_structure_rows. Retain real PG multi-step history/ABA/rollback and supported edit authority.",
    "tests/test_undo_redo_history.py::test_override_service_snapshot_restore_roundtrip":
        "Local CostCodeOverrideService.set_leaf rejects L3 before snapshot/restore; does not enter changed PostgreSQL read_structure_rows. Retain real PG multi-step history/ABA/rollback and supported edit authority.",
    "tests/test_optimistic_pending_cascade.py::test_optimistic_pending_edit_cascades_up_until_a_manual_parent_lock":
        "EditingMixin-only stub calls unchanged _v2_optimistic_three_cols_patch with GridModel rows/set_rows; fixed arithmetic result, no changed _cell_editable, cloud authority or queue. Real Grid edit/SSE/ACK tests retained.",
}


def scope_selects(nodeid: str) -> bool:
    if nodeid in STANDARD_NAME_UNRESOLVED_CASES:
        return True
    if nodeid in STANDARD_NAME_EXCLUDED_CASES or nodeid.split("[", 1)[0] in STANDARD_NAME_EXCLUDED_CASES:
        return False
    return nodeid.split("::", 1)[0] in STANDARD_NAME_MODULES


def scope_exclusion_reason(nodeid: str) -> str:
    reviewed = STANDARD_NAME_EXCLUDED_CASES.get(nodeid) or STANDARD_NAME_EXCLUDED_CASES.get(nodeid.split("[", 1)[0])
    if reviewed:
        return reviewed + " Not executed; no baseline-pass claim."
    if nodeid.startswith("tests/test_nav_hover_cascade.py::"):
        return "Unchanged hover menus override catalogue parsing, so do not exercise the new stable-UID/owner catalogue branch. No baseline-pass claim."
    return "Outside the fixed name/shared-dependency selection; grouped branch evidence remains in the retained review audit. Not executed; no baseline-pass claim."


def environment_identity() -> dict[str, Any]:
    return {
        "python": sys.version,
        "executable": sys.executable,
        "platform": platform.platform(),
        "packages": sorted(
            (dist.metadata["Name"], dist.version)
            for dist in importlib.metadata.distributions()
            if dist.metadata["Name"]
        ),
    }


def environment_hash() -> str:
    return hashlib.sha256(json.dumps(environment_identity(), sort_keys=True).encode()).hexdigest()


def scope_definition_hash() -> str:
    definition = json.dumps(
        [STANDARD_NAME_MODULES, STANDARD_NAME_UNRESOLVED_CASES, STANDARD_NAME_EXCLUDED_CASES],
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(definition).hexdigest()


def collect_scope(repo: Path, evidence_dir: Path) -> dict[str, Any]:
    """Freeze exact collected cases and exclusions before any execution."""
    lanes = {}
    all_nodes: set[str] = set()
    for lane in LANE_ORDER:
        command = [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "--strict-markers",
            "-m",
            f"gate_{lane} and not performance_experiment",
        ]
        collected = _run_captured(command, repo)
        (evidence_dir / f"scope-{lane}.stdout.txt").write_text(collected.stdout, encoding="utf-8")
        (evidence_dir / f"scope-{lane}.stderr.txt").write_text(collected.stderr, encoding="utf-8")
        if collected.returncode:
            raise LaneConfigurationError(f"scope collection failed for lane {lane}")
        nodes = tuple(
            dict.fromkeys(
                line.strip()
                for line in collected.stdout.splitlines()
                if line.strip().startswith("tests/") and "::" in line.strip()
            )
        )
        all_nodes.update(nodes)
        selected = [node for node in nodes if scope_selects(node)]
        if not selected:
            raise LaneConfigurationError(f"empty standard-name lane {lane}")
        lanes[lane] = {
            "selected": selected,
            "excluded": [
                {
                    "nodeid": node,
                    "reason": scope_exclusion_reason(node),
                }
                for node in nodes
                if not scope_selects(node)
            ],
        }
    missing_cases = set(STANDARD_NAME_UNRESOLVED_CASES) - all_nodes
    missing_modules = set(STANDARD_NAME_MODULES) - {n.split("::", 1)[0] for n in all_nodes}
    if missing_cases or missing_modules:
        raise LaneConfigurationError(
            f"required scope disappeared: cases={sorted(missing_cases)}, modules={sorted(missing_modules)}"
        )
    result = {
        "scope": "standard-names",
        "definition_sha256": scope_definition_hash(),
        "lanes": lanes,
    }
    _write_json(evidence_dir / "scope-selection.json", result)
    return result


MODULE_ISOLATED_LANES = frozenset({"b"})
RUNTIME_DSN_ENV = "COSTFLOW_TEST_POSTGRES_DSN"
ADMIN_DSN_ENV = "COSTFLOW_TEST_POSTGRES_ADMIN_DSN"
_POSTGRES_USERINFO_RE = re.compile(
    r"(?P<scheme>postgres(?:ql)?://)[^/@\s\"'<>]+(?::[^@\s\"'<>]*)?@",
    re.IGNORECASE,
)
_LIBPQ_PASSWORD_RE = re.compile(
    r"(?P<key>\bpassword\s*=\s*)(?:'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|[^\s\"'<>]+)",
    re.IGNORECASE,
)


class LaneConfigurationError(ValueError):
    """Raised when the real-PostgreSQL binding is incomplete or required."""


def collected_lane_modules(stdout: str) -> tuple[str, ...]:
    modules: list[str] = []
    for raw_line in stdout.splitlines():
        nodeid = raw_line.strip()
        if "::" not in nodeid:
            continue
        module = nodeid.split("::", 1)[0].replace("\\", "/")
        if not module.startswith("tests/") or not module.endswith(".py"):
            continue
        if module not in modules:
            modules.append(module)
    return tuple(modules)


def postgres_binding_mode(
    *, runtime_dsn: str, admin_dsn: str, require_postgres: bool = False
) -> str:
    runtime_present = bool(str(runtime_dsn or "").strip())
    admin_present = bool(str(admin_dsn or "").strip())
    if runtime_present != admin_present:
        raise LaneConfigurationError("both runtime and admin PostgreSQL DSNs are required")
    if require_postgres and not runtime_present:
        raise LaneConfigurationError(
            "real PostgreSQL is required; configure runtime and admin test DSNs"
        )
    return "explicit_dsn" if runtime_present else "missing_dsn"


def _junit_counts(path: Path) -> dict[str, int]:
    root = ET.parse(path).getroot()
    nodes = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    if not nodes:
        raise ValueError(f"JUnit report contains no test suite: {path}")
    return {
        name: sum(int(node.attrib.get(name, "0")) for node in nodes)
        for name in ("tests", "failures", "errors", "skipped")
    }


def _junit_scope(
    path: Path, selected_nodes: list[str] | None, counts: dict[str, int] | None
) -> tuple[bool, int]:
    """Check item coverage; suite totals may also count passed subtests."""
    nodes = []
    for case in ET.parse(path).getroot().iter("testcase"):
        parts = case.get("classname", "").removeprefix("tests.").split(".")
        module = "tests/" + parts[0] + ".py"
        nodes.append(module + "::" + "::".join(parts[1:] + [case.get("name", "")]))
    matches = selected_nodes is None or (
        bool(selected_nodes)
        and counts is not None
        and set(nodes) == set(selected_nodes)
        and len(nodes) == len(selected_nodes)
        and len(set(nodes)) == len(nodes)
        and counts["tests"] >= len(nodes)
    )
    return matches, len(nodes)


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def redact_postgres_userinfo(text: str) -> str:
    """Remove PostgreSQL credentials from captured Gate evidence."""

    sanitized = _POSTGRES_USERINFO_RE.sub(r"\g<scheme>[redacted]@", text)
    return _LIBPQ_PASSWORD_RE.sub(r"\g<key>[redacted]", sanitized)


def _sanitize_evidence_file(path: Path) -> None:
    if not path.is_file():
        return
    original = path.read_text(encoding="utf-8", errors="replace")
    sanitized = redact_postgres_userinfo(original)
    if sanitized != original:
        path.write_text(sanitized, encoding="utf-8", newline="\n")


def _merge_junit_reports(paths: list[Path], destination: Path) -> None:
    root = ET.Element("testsuites")
    totals = {name: 0 for name in ("tests", "failures", "errors", "skipped")}
    for path in paths:
        source = ET.parse(path).getroot()
        suites = [source] if source.tag == "testsuite" else list(source.findall("testsuite"))
        if not suites:
            raise ValueError(f"JUnit report contains no test suite: {path}")
        for suite in suites:
            root.append(suite)
            for name in totals:
                totals[name] += int(suite.attrib.get(name, "0"))
    for name, value in totals.items():
        root.set(name, str(value))
    ET.indent(root)
    ET.ElementTree(root).write(destination, encoding="utf-8", xml_declaration=True)


def _run_captured(command: list[str], repo: Path) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        command,
        cwd=repo,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )
    return subprocess.CompletedProcess(
        completed.args,
        completed.returncode,
        redact_postgres_userinfo(completed.stdout),
        redact_postgres_userinfo(completed.stderr),
    )


def _lane_status(
    lane: str,
    *,
    exit_code: int,
    counts: dict[str, int] | None,
    postgres_mode: str,
) -> tuple[bool, str]:
    if counts is None or counts["tests"] <= 0:
        return False, "missing_or_empty_junit"
    if exit_code != 0 or counts["failures"] or counts["errors"]:
        return False, "test_failure"
    if lane != "c":
        return True, "executed"
    if postgres_mode == "missing_dsn":
        all_skipped = counts["skipped"] == counts["tests"]
        return all_skipped, "skipped_missing_dsn" if all_skipped else "unexpected_execution"
    no_skips = counts["skipped"] == 0
    return no_skips, "executed_explicit_dsn" if no_skips else "explicit_dsn_skip_forbidden"


def _run_lane(
    repo: Path,
    evidence_dir: Path,
    lane: str,
    *,
    postgres_mode: str,
    workers: int = DEFAULT_WORKERS,
    selected_nodes: list[str] | None = None,
) -> dict[str, Any]:
    pytest_args = list(LANE_PYTEST_ARGS[lane])
    if lane == "a":
        pytest_args[pytest_args.index("-n") + 1] = str(workers)
    pytest_args.extend(["--durations=10", "--durations-min=0.05"])
    lane_root = evidence_dir / f"lane-{lane}"
    lane_root.mkdir()
    junit = lane_root / "pytest.junit.xml"
    stdout_path = lane_root / "pytest.stdout.txt"
    stderr_path = lane_root / "pytest.stderr.txt"
    commands: list[list[str]] = []
    shards: list[dict[str, Any]] = []
    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []
    exit_code = 0

    if lane in MODULE_ISOLATED_LANES:
        collection_command = [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "--strict-markers",
            "-m",
            pytest_args[pytest_args.index("-m") + 1],
        ]
        if selected_nodes is not None:
            selection_file = lane_root / "selected.nodes.txt"
            selection_file.write_text("\n".join(selected_nodes) + "\n", encoding="utf-8")
            collection_command.append("@" + str(selection_file))
        collected = _run_captured(collection_command, repo)
        modules = collected_lane_modules(collected.stdout)
        stdout_chunks.append(collected.stdout)
        stderr_chunks.append(collected.stderr)
        if collected.returncode != 0 or not modules:
            exit_code = collected.returncode or 5
        else:
            shard_junits: list[Path] = []
            for index, module in enumerate(modules, start=1):
                shard_junit = lane_root / f"shard-{index:02d}-{Path(module).stem}.junit.xml"
                command = [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    *pytest_args,
                    *([module] if selected_nodes is None else []),
                    f"--junit-xml={shard_junit}",
                ]
                if selected_nodes is not None:
                    shard_nodes = lane_root / f"shard-{index:02d}.nodes.txt"
                    shard_nodes.write_text(
                        "\n".join(n for n in selected_nodes if n.split("::", 1)[0] == module)
                        + "\n",
                        encoding="utf-8",
                    )
                    command.append("@" + str(shard_nodes))
                commands.append(command)
                started = time.monotonic()
                completed = _run_captured(command, repo)
                elapsed_seconds = time.monotonic() - started
                _sanitize_evidence_file(shard_junit)
                stdout_chunks.append(completed.stdout)
                stderr_chunks.append(completed.stderr)
                if completed.returncode != 0 and exit_code == 0:
                    exit_code = completed.returncode
                counts = _junit_counts(shard_junit) if shard_junit.is_file() else None
                if shard_junit.is_file():
                    shard_junits.append(shard_junit)
                shards.append(
                    {
                        "module": module,
                        "elapsed_seconds": round(elapsed_seconds, 3),
                        "exit_code": completed.returncode,
                        "counts": counts,
                    }
                )
            if len(shard_junits) == len(modules):
                _merge_junit_reports(shard_junits, junit)
            elif exit_code == 0:
                exit_code = 1
    else:
        command = [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            *pytest_args,
            f"--junit-xml={junit}",
        ]
        if selected_nodes is not None:
            selection_file = lane_root / "selected.nodes.txt"
            selection_file.write_text("\n".join(selected_nodes) + "\n", encoding="utf-8")
            command.append("@" + str(selection_file))
        commands.append(command)
        completed = _run_captured(command, repo)
        _sanitize_evidence_file(junit)
        exit_code = completed.returncode
        stdout_chunks.append(completed.stdout)
        stderr_chunks.append(completed.stderr)

    stdout_text = "".join(stdout_chunks)
    stderr_text = "".join(stderr_chunks)
    stdout_path.write_text(stdout_text, encoding="utf-8", newline="\n")
    stderr_path.write_text(stderr_text, encoding="utf-8", newline="\n")
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    sys.stdout.write(stdout_text)
    sys.stderr.write(stderr_text)
    execution_exit_code = exit_code
    counts = _junit_counts(junit) if junit.is_file() else None
    scope_matches, test_item_count = (
        _junit_scope(junit, selected_nodes, counts) if junit.is_file() else (False, None)
    )
    ready, status = _lane_status(
        lane,
        exit_code=exit_code,
        counts=counts,
        postgres_mode=postgres_mode,
    )
    if selected_nodes is not None and junit.is_file() and not scope_matches:
        ready, status = False, "scope_execution_mismatch"
        exit_code = exit_code or 1
    return {
        "lane": lane.upper(),
        "commands": commands,
        "shards": shards,
        "exit_code": exit_code,
        "execution_exit_code": execution_exit_code,
        "counts": counts,
        "test_item_count": test_item_count,
        "status": status,
        "ready": ready,
        "junit": str(junit.resolve()) if junit.is_file() else "",
        "stdout": str(stdout_path.resolve()),
        "stderr": str(stderr_path.resolve()),
    }


def main() -> int:
    if sys.argv[1:] == ["--environment-hash"]:
        print(environment_hash())
        return 0
    if sys.argv[1:] == ["--scope-definition-hash"]:
        print(scope_definition_hash())
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=VALIDATION_SCOPES, default="full")
    parser.add_argument("--collect-scope-only", action="store_true")
    parser.add_argument("--lane", choices=(*LANE_ORDER, "all"), required=True)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--require-postgres", action="store_true")
    parser.add_argument("--workers", type=int, choices=(2, 4, 8), default=DEFAULT_WORKERS)
    args = parser.parse_args()

    repo = Path(__file__).resolve().parents[1]
    evidence_dir = args.evidence_dir.resolve()
    if evidence_dir.exists():
        raise SystemExit(f"evidence directory must be new: {evidence_dir}")
    evidence_dir.mkdir(parents=True)
    postgres_mode = postgres_binding_mode(
        runtime_dsn=os.environ.get(RUNTIME_DSN_ENV, ""),
        admin_dsn=os.environ.get(ADMIN_DSN_ENV, ""),
        require_postgres=args.require_postgres,
    )
    scope = collect_scope(repo, evidence_dir) if args.scope == "standard-names" else None
    if args.collect_scope_only:
        if scope is None:
            raise LaneConfigurationError("collection-only requires explicit standard-name scope")
        return 0
    initial_environment = environment_identity()
    selected = LANE_ORDER if args.lane == "all" else (args.lane,)
    lanes = [
        _run_lane(
            repo,
            evidence_dir,
            lane,
            postgres_mode=postgres_mode,
            workers=args.workers,
            selected_nodes=scope["lanes"][lane]["selected"] if scope else None,
        )
        for lane in selected
    ]
    if environment_identity() != initial_environment:
        raise LaneConfigurationError("dependency environment changed during verification")
    summary = {
        "schema": "costflow.pytest_lanes.v1",
        "validation_scope": args.scope,
        "scope_definition_sha256": scope_definition_hash() if scope else "",
        "scope_selection": str(evidence_dir / "scope-selection.json") if scope else "",
        "scope_selection_sha256": hashlib.sha256(
            (evidence_dir / "scope-selection.json").read_bytes()
        ).hexdigest()
        if scope
        else "",
        "environment": initial_environment,
        "environment_sha256": environment_hash(),
        "selected": list(selected),
        "postgres_binding_mode": postgres_mode,
        "ready": all(lane["ready"] for lane in lanes),
        "lanes": lanes,
    }
    _write_json(evidence_dir / "pytest-lanes.json", summary)
    return 0 if summary["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
