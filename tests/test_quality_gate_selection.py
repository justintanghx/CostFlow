"""Routine Gate selection must not execute separately authorized experiments."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import phase7s_pytest_lanes as lanes


@pytest.mark.parametrize("lane", ["a", "b", "c"])
def test_gate_collection_and_execution_exclude_opt_in_experiments(tmp_path, monkeypatch, lane):
    commands = []

    def run(command, repo):
        commands.append(command)
        if "--collect-only" in command:
            return subprocess.CompletedProcess(
                command, 0, "tests/test_retained.py::test_real\n", ""
            )
        junit = Path(
            next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junit-xml="))
        )
        junit.write_text(
            '<testsuite tests="1" failures="0" errors="0" skipped="0"/>', encoding="utf-8"
        )
        return subprocess.CompletedProcess(command, 0, "1 passed\n", "")

    stream = SimpleNamespace(reconfigure=lambda **kwargs: None, write=lambda value: None)
    monkeypatch.setattr(
        lanes, "sys", SimpleNamespace(executable=sys.executable, stdout=stream, stderr=stream)
    )
    monkeypatch.setattr(lanes, "_run_captured", run)
    # Even an inherited opt-in flag must not turn a routine Gate into an experiment.
    monkeypatch.setenv("COSTFLOW_RUN_V2_BASELINE", "1")
    monkeypatch.setenv("COSTFLOW_RUN_PRESEED_BASELINE", "1")
    result = lanes._run_lane(tmp_path, tmp_path, lane, postgres_mode="explicit_dsn")
    assert result["ready"] and result["counts"]["tests"] == 1
    assert len(commands) == (2 if lane == "b" else 1)
    for command in commands:
        marker_index = command.index("-m", command.index("pytest") + 1)
        assert command[marker_index + 1] == f"gate_{lane} and not performance_experiment"
        assert "--strict-markers" in command
    if lane == "b":
        assert "tests/test_retained.py" in commands[1]


@pytest.mark.parametrize(
    "counts,exit_code,status",
    [
        (None, 0, "missing_or_empty_junit"),
        ({"tests": 0, "failures": 0, "errors": 0, "skipped": 0}, 0, "missing_or_empty_junit"),
        ({"tests": 2, "failures": 0, "errors": 0, "skipped": 1}, 0, "explicit_dsn_skip_forbidden"),
        ({"tests": 2, "failures": 1, "errors": 0, "skipped": 0}, 0, "test_failure"),
        ({"tests": 2, "failures": 0, "errors": 1, "skipped": 0}, 0, "test_failure"),
        ({"tests": 2, "failures": 0, "errors": 0, "skipped": 0}, 1, "test_failure"),
    ],
)
def test_explicit_postgres_gate_remains_fail_closed(counts, exit_code, status):
    assert lanes._lane_status(
        "c", exit_code=exit_code, counts=counts, postgres_mode="explicit_dsn"
    ) == (False, status)


@pytest.mark.parametrize("runtime,admin", [("", ""), ("runtime", ""), ("", "admin")])
def test_candidate_gate_requires_both_postgres_bindings(runtime, admin):
    with pytest.raises(lanes.LaneConfigurationError):
        lanes.postgres_binding_mode(runtime_dsn=runtime, admin_dsn=admin, require_postgres=True)


def test_standard_name_scope_retains_shared_and_unresolved_cases():
    for protocol in ("1.1", "2"):
        assert lanes.scope_selects(
            "tests/test_business_api_contracts.py::"
            f"test_business_api_unhandled_errors_use_uniform_redacted_response[{protocol}]")
    assert lanes.scope_selects("tests/test_nav_scope.py::test_any")
    assert lanes.scope_selects("tests/test_pending_cost_edit.py::test_any")
    assert lanes.scope_selects(
        "tests/test_cost_code_recognition.py::CostCodeBudgetFromWorkbookTest::test_header_budget_sums_workbook_rows"
    )
    assert not lanes.scope_selects("tests/test_unrelated_new_domain.py::test_other")
    for node in (
        "tests/test_amount_ack_navigation.py::test_explicit_permission_rejection_never_replaces_verified_amount",
        "tests/test_atomic_mutation_worker.py::test_worker_refuses_nonatomic_fallback_before_any_child_is_sent",
        "tests/test_cached_readonly_editing.py::test_stale_grid_cannot_edit_or_set_data_and_fresh_read_restores_metadata",
        "tests/test_pending_edit_authorization.py::test_edit_resumes_once_only_for_original_intent[session]",
        "tests/test_pending_receipt_reconciliation_ui.py::test_committed_forward_request_is_confirmed_read_only_after_restart",
        "tests/test_business_api_session_boundary.py::test_business_api_terminal_auth_error_announces_session_loss_once",
        "tests/test_qt_authority_lifecycle.py::test_mapping_session_boundary_aborts_and_invalidates_open_dialog",
        "tests/test_personal_edit_history_ui.py::test_completed_history_callback_does_not_access_destroyed_owner",
        "tests/test_edit_history_postgres.py::test_split_history_restores_automatic_inputs_and_refreshes_before_next_edit",
        "tests/test_first_party_network_proxy.py::test_business_login_uses_same_direct_tls_policy",
        "tests/test_grid_clipboard.py::test_code_paste_uses_visible_rows_and_one_cloud_batch[flow]",
        "tests/test_business_api_client.py::test_project_directory_review_methods_keep_the_original_authenticated_http_contract",
        "tests/test_supplier_defaults_postgres.py::test_supplier_import_does_not_replace_supplement_uid_with_standard_match",
        "tests/test_supplier_recode_ui.py::test_supplier_preview_entry_groups_flow_and_off_process_then_submits_once",
        "tests/test_vendor_fuzzy_recognition.py::test_supplemental_names_do_not_override_standard_supplier_candidates",
    ):
        assert lanes.scope_selects(node), node
    # Shared safety stays selected; pure numeric policy is excluded by branch,
    # including all parameters of the same function rather than only red ones.
    assert lanes.scope_selects("tests/test_permission_refresh_lifecycle.py::PermissionRefreshLifecycleTests::test_native_qt_timeout_reaches_terminal_state")
    assert lanes.scope_selects("tests/test_cloud_view_authority.py::test_cost_code_cloud_edit_dispatches_visible_field_with_canonical_payload[2-01-10-0000-subject_unincurred_dynamic_cost-unincurred-264]")
    assert lanes.scope_selects("tests/test_pending_cost_edit.py::test_pending_cost_real_editor_dispatches_and_reads_published_value[enter-accepted-attributed_contract-allocation-1]")
    assert not lanes.scope_selects("tests/test_additional_compute_jobs.py::test_total_only_budget_pending_lock_uses_project_budget_for_variance[passing-variant]")
    assert all(lanes.scope_selects(node) for node in lanes.STANDARD_NAME_UNRESOLVED_CASES)
    for node, reason in lanes.STANDARD_NAME_EXCLUDED_CASES.items():
        assert not lanes.scope_selects(node), node
        assert reason in lanes.scope_exclusion_reason(node)
    assert "hover" in lanes.scope_exclusion_reason("tests/test_nav_hover_cascade.py::test_menu")
    assert len(lanes.scope_definition_hash()) == 64


def test_standard_name_scope_rejects_disappeared_required_cases(tmp_path, monkeypatch):
    monkeypatch.setattr(lanes, "STANDARD_NAME_MODULES", ("tests/test_required.py",))
    monkeypatch.setattr(
        lanes, "STANDARD_NAME_UNRESOLVED_CASES", ("tests/test_required.py::test_missing",)
    )
    monkeypatch.setattr(
        lanes,
        "_run_captured",
        lambda command, repo: subprocess.CompletedProcess(
            command, 0, "tests/test_required.py::test_other\n", ""
        ),
    )
    with pytest.raises(lanes.LaneConfigurationError, match="disappeared"):
        lanes.collect_scope(tmp_path, tmp_path)


@pytest.mark.parametrize(
    "names,selected,lane,failures,errors,skipped,process_exit,ready,status",
    [
        (["test_real"], ["test_real"], "a", 0, 0, 0, 0, True, "executed"),
        ([], [], "a", 0, 0, 0, 0, False, "scope_execution_mismatch"),
        ([], ["test_real"], "a", 0, 0, 0, 0, False, "scope_execution_mismatch"),
        (["test_real", "test_extra"], ["test_real"], "a", 0, 0, 0, 0, False, "scope_execution_mismatch"),
        (["test_real", "test_real"], ["test_real"], "a", 0, 0, 0, 0, False, "scope_execution_mismatch"),
        (["test_real"], ["test_real", "test_real"], "a", 0, 0, 0, 0, False, "scope_execution_mismatch"),
        (["test_a", "test_b", "test_c", "test_d", "test_e"],
         ["test_a", "test_b", "test_c", "test_d", "test_e"],
         "a", 0, 0, 0, 0, False, "scope_execution_mismatch"),
        (["test_real"], ["test_real"], "a", 1, 0, 0, 0, False, "test_failure"),
        (["test_real"], ["test_real"], "a", 0, 1, 0, 0, False, "test_failure"),
        (["test_real"], ["test_real"], "c", 0, 0, 1, 0, False, "explicit_dsn_skip_forbidden"),
        (["test_real"], ["test_real"], "a", 0, 0, 0, 2, False, "test_failure"),
    ],
)
def test_scope_counts_items_separately_from_subtests(
        tmp_path, monkeypatch, names, selected, lane, failures, errors, skipped,
        process_exit, ready, status):
    def run(command, repo):
        path = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junit-xml=")))
        child = "<failure/>" if failures else "<error/>" if errors else "<skipped/>" if skipped else ""
        cases = "".join(f'<testcase classname="tests.test_required" name="{name}">{child}</testcase>'
                        for name in names)
        # pytest-subtests adds passed subtests to this aggregate, not testcase nodes.
        path.write_text(f'<testsuite tests="4" failures="{failures}" errors="{errors}" '
                        f'skipped="{skipped}">{cases}</testsuite>', encoding="utf-8")
        return subprocess.CompletedProcess(command, process_exit, "1 passed, 3 subtests passed\n", "")

    stream = SimpleNamespace(reconfigure=lambda **kwargs: None, write=lambda value: None)
    monkeypatch.setattr(lanes, "sys", SimpleNamespace(executable=sys.executable, stdout=stream, stderr=stream))
    monkeypatch.setattr(lanes, "_run_captured", run)
    result = lanes._run_lane(tmp_path, tmp_path, lane, postgres_mode="explicit_dsn",
                             selected_nodes=[f"tests/test_required.py::{name}" for name in selected])
    assert (result["ready"], result["status"]) == (ready, status)
    if ready:
        assert result["counts"]["tests"] == 4
        assert result["test_item_count"] == 1
    assert result["execution_exit_code"] == process_exit
