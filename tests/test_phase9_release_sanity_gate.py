from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_release_sanity_gate as mod  # noqa: E402

from costflow import __version__  # noqa: E402


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_release_login_uses_committed_client_version(monkeypatch) -> None:
    seen: dict[str, object] = {}

    def fake_request(method: str, url: str, **kwargs):
        seen.update(method=method, url=url, **kwargs)
        return mod.HttpResult(200, '{"access_token":"token"}')

    monkeypatch.setattr(mod, "_request", fake_request)

    check, token = mod._login(
        "https://api.costflowx.com/business-api",
        username="editor",
        password="secret",
        ssl_context=None,
    )

    assert __version__ == "2.2.2"
    assert check is None
    assert token == "token"
    assert seen["headers"] == {"X-CostFlow-Client-Version": __version__}


def test_release_sanity_gate_accepts_waiver_but_does_not_mark_packet_pass(
    tmp_path: Path,
    monkeypatch,
) -> None:
    plan = tmp_path / "plan"
    artifacts = plan / "artifacts"
    artifacts.mkdir(parents=True)
    env = tmp_path / "phase9.env"
    env.write_text(
        "\n".join(
            [
                "PHASE9_SUPABASE_URL=https://srv",
                "PHASE9_TEST_EDITOR_USERNAME=test",
                "PHASE9_TEST_EDITOR_PASSWORD=Secret1!",
            ]
        ),
        encoding="utf-8",
    )
    _write_json(
        artifacts / "phase9_final_data_invariant_after_split_hash_repair_20260707T000000Z.json",
        {
            "ready": True,
            "business_view_invariants": {
                "project_costs": True,
                "payments": True,
                "indicators": True,
                "budgets": True,
                "contracts": True,
                "report_snapshots": True,
            },
        },
    )
    _write_json(
        artifacts / "phase9_local_fixed_220_installed_hash_vs_nupkg_20260707T000000Z.json",
        {
            "installed_sha256": "ABC",
            "nupkg_costflow_exe": [{"sha256": "ABC"}],
        },
    )
    _write_json(
        artifacts / "phase9_cutover_packet_20260707T000000Z.json",
        {"packet_ready": False, "acceptance_ready": False},
    )
    _write_json(
        artifacts / "phase9_force_password_change_post_verify_20260708T000000Z.json",
        {
            "target_count": 0,
            "status_summary": {
                "total_users": 8,
                "force_password_change_true": 6,
                "current_password_policy_version": 8,
                "legacy_clear_without_force_change": 0,
            },
        },
    )
    _write_json(artifacts / "phase9_release_sanity_gate_latest.json", {"ready": False})
    (artifacts / "phase9_clean_vm_sandbox_hyperv_skip_decision_20260708T000000+0800.md").write_text(
        "waiver",
        encoding="utf-8",
    )
    (
        artifacts / "phase9_local_fixed_220_admin_mfa_bind_prompt_redacted_20260707T000000Z.png"
    ).write_bytes(b"png")
    (
        artifacts / "phase9_local_fixed_220_admin_after_mfa_bind_redacted_20260707T000000Z.png"
    ).write_bytes(b"png")

    responses = {
        ("POST", "https://srv/admin-api/account-requests"): mod.HttpResult(404),
        ("GET", "https://srv/business-api/docs"): mod.HttpResult(404),
        ("GET", "https://srv/business-api/openapi.json"): mod.HttpResult(404),
        ("GET", "https://srv/admin-api/docs"): mod.HttpResult(404),
        ("GET", "https://srv/admin-api/openapi.json"): mod.HttpResult(404),
        ("GET", "https://srv/business-api/version"): mod.HttpResult(426),
        ("GET", "https://srv/admin-api/admin/users"): [
            mod.HttpResult(401),
            mod.HttpResult(403),
        ],
        ("POST", "https://srv/business-api/auth/login"): mod.HttpResult(
            200,
            '{"access_token":"editor-token"}',
        ),
    }

    def fake_request(method: str, url: str, **kwargs):
        value = responses[(method, url)]
        if isinstance(value, list):
            return value.pop(0)
        return value

    monkeypatch.setattr(mod, "_request", fake_request)

    report = mod.build_gate_report(plan_dir=plan, env_path=env, ssl_context=None)

    assert report.ready is False
    by_id = {check.id: check for check in report.checks}
    assert by_id[1].status == "pass"
    assert by_id[2].status == "pass"
    assert by_id[5].status == "pass"
    assert by_id[8].status == "pass"
    assert by_id[12].status == "waiver"
    assert by_id[13].status == "pass"
    assert by_id[14].status == "pass"
    assert by_id[15].status == "pass"
    assert by_id[16].status == "pass"
    assert by_id[17].status == "pass"
    assert by_id[18].status == "pass"
    assert by_id[19].status == "pass"
    assert by_id[20].status == "pass"
    assert by_id[21].status == "pass"
    assert by_id[22].status == "pass"
    assert by_id[23].status == "fail"
    assert by_id[24].status == "fail"
    assert by_id[25].status == "fail"
    assert by_id[26].status == "pass"
    assert by_id[27].status == "fail"
    assert by_id[28].status == "fail"
    assert by_id[29].status == "pass"


def test_release_sanity_gate_fails_when_packet_counts_waiver_as_ready(tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(parents=True)
    _write_json(artifacts / "phase9_cutover_packet_20260707T000000Z.json", {"packet_ready": True})
    (artifacts / "phase9_clean_vm_sandbox_hyperv_skip_decision_20260708T000000+0800.md").write_text(
        "waiver",
        encoding="utf-8",
    )

    check = mod._check_waiver_not_counted_as_pass(artifacts)

    assert check.status == "fail"
    assert "count incomplete" in check.detail


def test_release_sanity_gate_fails_when_release_baseline_is_not_reproducible(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        mod,
        "collect_reproducibility_evidence",
        lambda artifact_dir: {
            "ready": False,
            "blocking_failures": ["release provenance artifact is missing"],
            "provenance": {"path": None},
        },
    )

    check = mod._check_release_baseline_reproducible(tmp_path)

    assert check.status == "fail"
    assert "not reproducibly tied" in check.detail
    assert "release provenance artifact is missing" in check.observed


def test_release_sanity_gate_passes_when_release_baseline_is_reproducible(
    tmp_path: Path,
    monkeypatch,
) -> None:
    provenance = tmp_path / "phase9_release_provenance_20260708T000000Z.json"
    monkeypatch.setattr(
        mod,
        "collect_reproducibility_evidence",
        lambda artifact_dir: {
            "ready": True,
            "blocking_failures": [],
            "provenance": {"path": str(provenance)},
        },
    )

    check = mod._check_release_baseline_reproducible(tmp_path)

    assert check.status == "pass"
    assert str(provenance) in check.evidence


def test_release_sanity_gate_fails_without_legacy_password_change_post_verify(
    tmp_path: Path,
) -> None:
    check = mod._check_legacy_accounts_force_password_change(tmp_path)

    assert check.status == "fail"
    assert "post-verify evidence is missing" in check.detail


def test_release_sanity_gate_fails_when_final_data_invariant_is_too_narrow(
    tmp_path: Path,
) -> None:
    _write_json(
        tmp_path / "phase9_final_data_invariant_after_split_hash_repair_20260707T000000Z.json",
        {"ready": True, "content_hash_sets": []},
    )

    check = mod._check_final_data_invariant(tmp_path)

    assert check.status == "fail"
    assert "too narrow" in check.detail
    assert "project_costs" in check.observed


def test_release_sanity_gate_fails_when_legacy_password_change_targets_remain(
    tmp_path: Path,
) -> None:
    _write_json(
        tmp_path / "phase9_force_password_change_post_verify_20260708T000000Z.json",
        {
            "target_count": 1,
            "status_summary": {"legacy_clear_without_force_change": 1},
        },
    )

    check = mod._check_legacy_accounts_force_password_change(tmp_path)

    assert check.status == "fail"
    assert "remain outside" in check.detail


def test_release_sanity_gate_fails_when_cloud_client_wires_legacy_local_ui(monkeypatch) -> None:
    def fake_read_text(path: Path) -> str:
        if path.name == "main_window.py":
            return "\n".join(
                [
                    "def _v2_business_api_mode(self):",
                    "    return True",
                    "self._v2_pause_btn = QToolButton(self)",
                    "def _v2_toggle_recompute_pause(self): pass",
                    'account_menu.addAction(_t("account.sync_conflicts"), self._v2_show_conflict_inbox)',
                ]
            )
        if path.name == "grid_controller.py":
            return "if getattr(self, '_v2_recompute_paused', False): return"
        if path.name == "test_login_gate.py":
            return "def test_business_api_cloud_client_does_not_wire_legacy_local_ui(): pass"
        return ""

    monkeypatch.setattr(mod, "_read_text", fake_read_text)

    check = mod._check_legacy_local_ui_not_wired_static()

    assert check.status == "fail"
    assert "legacy local sync/rescue/restore/recompute UI wiring" in check.detail
    assert "_v2_toggle_recompute_pause" in check.observed
    assert "grid_controller.py:_v2_recompute_paused" in check.observed


def test_release_sanity_gate_fails_when_desktop_cloud_authority_can_fallback_to_local(
    monkeypatch,
) -> None:
    def fake_read_text(path: Path) -> str:
        if path.name == "cloud.py":
            return "\n".join(
                [
                    "SETTING_BUSINESS_API_URL",
                    'self._save_setting(SETTING_BUSINESS_API_READ_MODELS, "1")',
                ]
            )
        if path.name == "business_api_read_models.py":
            return "SETTING_BUSINESS_API_ALLOW_LOCAL_FALLBACK = 'cloud.business_api_allow_local_fallback'"
        if path.name == "test_login_gate.py":
            return "def test_ensure_default_config_enforces_business_api_cloud_authority(): pass"
        if path.name == "test_business_api_read_path.py":
            return "def test_business_api_read_models_fail_closed_without_local_master_fallback(): pass"
        return ""

    monkeypatch.setattr(mod, "_read_text", fake_read_text)

    check = mod._check_desktop_cloud_authority_fail_closed_static()

    assert check.status == "fail"
    assert "desktop cloud authority" in check.detail


def test_release_sanity_gate_rejects_old_source_import_route(monkeypatch) -> None:
    def fake_read_text(path: Path) -> str:
        if path.name == "app.py":
            return '@app.post("/imports/files")\n@app.post("/source/import")\nparse_import_file\n_apply_source_import_write_contract\n_permission_for_import_type'
        if path.name == "file_imports.py":
            return "\n".join(
                [
                    "MAX_IMPORT_FILE_BYTES = 50 * 1024 * 1024",
                    '"source_speed_lark"',
                    '"source_payment_lark"',
                    '"source_ramp"',
                    '"project_budget"',
                    '"off_process_cost"',
                    '"project_master"',
                    '"vendor_master"',
                    '"project_area"',
                    '"contract_ledger"',
                    '"worker_roster"',
                    '"cost_code_dict"',
                    "transform_artifact_to_flow_rows",
                    "BUSINESS_IMPORT_ENTITY_TYPES",
                ]
            )
        if path.name == "business_api_source_imports.py":
            return "SOURCE_FILE_IMPORT_TYPES\nBUSINESS_FILE_IMPORT_TYPES\nclient.import_file"
        if path.name == "refresh.py":
            return "ingest_source_artifact\nimport_adapter=import_adapter"
        if path.name in {"test_business_api_contracts.py", "test_workers.py"}:
            return "\n".join(
                [
                    "test_business_api_file_import_is_idempotent_and_advances_revision",
                    "test_business_api_source_import_service_uploads_raw_file",
                    "test_business_api_source_import_service_has_no_prepared_row_method",
                ]
            )
        return ""

    monkeypatch.setattr(mod, "_read_text", fake_read_text)

    check = mod._check_cloud_file_import_surface_static()

    assert check.status == "fail"
    assert "/source/import route" in check.observed


def test_release_sanity_gate_accepts_authorization_first_file_import_router() -> None:
    check = mod._check_cloud_file_import_surface_static()

    assert check.status == "pass"
    assert "server-side parsing" in check.detail


def test_release_sanity_gate_accepts_persisted_compute_projection_runner() -> None:
    check = mod._check_cloud_compute_job_execution_static()

    assert check.status == "pass"
    assert "cloud-job ready" in check.detail


def test_release_sanity_gate_requires_all_cloud_file_import_types(monkeypatch) -> None:
    def fake_read_text(path: Path) -> str:
        if path.name == "app.py":
            return '@app.post("/imports/files")\nparse_import_file\n_apply_source_import_write_contract\n_permission_for_import_type'
        if path.name == "file_imports.py":
            return "\n".join(
                [
                    "MAX_IMPORT_FILE_BYTES = 50 * 1024 * 1024",
                    '"source_speed_lark"',
                    '"source_payment_lark"',
                    # source_ramp intentionally missing.
                    '"project_budget"',
                    '"off_process_cost"',
                    '"project_master"',
                    '"vendor_master"',
                    '"project_area"',
                    '"contract_ledger"',
                    '"worker_roster"',
                    '"cost_code_dict"',
                    "transform_artifact_to_flow_rows",
                    "BUSINESS_IMPORT_ENTITY_TYPES",
                ]
            )
        if path.name == "business_api_source_imports.py":
            return "SOURCE_FILE_IMPORT_TYPES\nBUSINESS_FILE_IMPORT_TYPES\nclient.import_file"
        if path.name == "refresh.py":
            return "ingest_source_artifact\nimport_adapter=import_adapter"
        if path.name in {"test_business_api_contracts.py", "test_workers.py"}:
            return "\n".join(
                [
                    "test_business_api_file_import_is_idempotent_and_advances_revision",
                    "test_business_api_source_import_service_uploads_raw_file",
                    "test_business_api_source_import_service_has_no_prepared_row_method",
                ]
            )
        return ""

    monkeypatch.setattr(mod, "_read_text", fake_read_text)

    check = mod._check_cloud_file_import_surface_static()

    assert check.status == "fail"
    assert '"source_ramp"' in check.observed


def test_release_sanity_gate_fails_when_cloud_diagnostics_ingestion_is_missing(
    monkeypatch,
) -> None:
    def fake_read_text(path: Path) -> str:
        if path.name == "business_api_client.py":
            return "def record_client_diagnostic(): pass"
        if path.name == "cloud_diagnostics.py":
            return "SENSITIVE_KEY_PARTS = ()"
        if path.name == "app.py":
            return "async def _record_auth_diagnostic(): pass"
        if path.name == "models.py":
            return "class ClientDiagnosticListResponse: pass"
        if path.name == "error_guard.py":
            return 'component="desktop.exception"'
        if path.name == "perf_log.py":
            return 'component="desktop.performance"'
        return ""

    monkeypatch.setattr(mod, "_read_text", fake_read_text)

    check = mod._check_cloud_diagnostics_ingestion_static()

    assert check.status == "fail"
    assert "cloud diagnostics/log ingestion" in check.detail


def test_release_sanity_gate_fails_when_phase9s_security_baseline_is_missing(
    monkeypatch,
) -> None:
    monkeypatch.setattr(mod, "_read_text", lambda path: "")

    check = mod._check_security_baseline_closure_static()

    assert check.status == "fail"
    assert "Phase 9S security baseline" in check.detail
    assert "test_business_api_login_lockout_escalates_repeated_failures" in check.observed


def test_release_sanity_gate_fails_when_server_side_permission_model_is_missing(
    monkeypatch,
) -> None:
    monkeypatch.setattr(mod, "_read_text", lambda path: "")

    check = mod._check_server_side_permission_model_static()

    assert check.status == "fail"
    assert "server-side permission model" in check.detail
    assert "test_business_api_file_import_respects_import_deny_rule" in check.observed


def test_release_sanity_gate_rejects_external_cost_runtime_bridge(monkeypatch) -> None:
    def fake_read_text(path: Path) -> str:
        if path.name == "app.py" and path.parent.name == "business_api":
            return 'ROUTES = ["/source/import"]\nkind = "external_costs"'
        if path.name == "012_drop_external_cost_snapshots.sql":
            return "drop table if exists external_cost_snapshots;"
        if path.name == "test_invariants.py":
            return "def test_external_cost_import_bridge_stays_retired(): pass"
        return ""

    monkeypatch.setattr(mod, "_read_text", fake_read_text)

    check = mod._check_external_cost_import_bridge_retired_static()

    assert check.status == "fail"
    assert "external_costs" in check.observed


def test_release_sanity_gate_requires_external_cost_drop_sql(monkeypatch) -> None:
    def fake_read_text(path: Path) -> str:
        if path.name == "test_invariants.py":
            return "def test_external_cost_import_bridge_stays_retired(): pass"
        return ""

    monkeypatch.setattr(mod, "_read_text", fake_read_text)

    check = mod._check_external_cost_import_bridge_retired_static()

    assert check.status == "fail"
    assert "drop sql missing" in check.observed


def test_release_sanity_gate_flags_local_raw_source_runtime(monkeypatch) -> None:
    monkeypatch.setattr(
        mod,
        "build_runtime_authority_report",
        lambda _root: SimpleNamespace(
            local_raw_source_findings=(
                SimpleNamespace(path="costflow/master_data_sync.py", token="FlowTransactionDAO"),
            ),
        ),
    )

    check = mod._check_strict_local_raw_source_code_removed_static()

    assert check.status == "fail"
    assert "FlowTransactionDAO" in check.observed


def test_release_sanity_gate_allows_classified_recovery_local_source_paths(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        mod,
        "build_runtime_authority_report",
        lambda _root: SimpleNamespace(
            local_raw_source_findings=(),
            allowed_recovery_diagnostic_findings=(
                SimpleNamespace(path="costflow/loader.py", token="FlowTransactionDAO"),
            ),
        ),
    )

    check = mod._check_strict_local_raw_source_code_removed_static()

    assert check.status == "pass"


def test_release_sanity_gate_fails_when_cloud_compute_job_execution_is_missing(
    monkeypatch,
) -> None:
    monkeypatch.setattr(mod, "_read_text", lambda path: "")

    check = mod._check_cloud_compute_job_execution_static()

    assert check.status == "fail"
    assert "cloud compute jobs" in check.detail
    assert "test_business_api_compute_job_run_once_marks_known_jobs_done" in check.observed


def test_release_sanity_gate_waives_cloud_job_scope_only_with_explicit_exception(
    tmp_path: Path,
    monkeypatch,
) -> None:
    def fake_read_text(path: Path) -> str:
        if path.suffix == ".json":
            return path.read_text(encoding="utf-8")
        if path.name == "compute_projection_jobs.py":
            return (
                "PERSISTED_OUTPUT_HANDLERS\n"
                "async def run_compute_projection_jobs(): pass\n"
                "for update skip locked"
            )
        if path.name == "models.py":
            return "class ComputeJobRunResponse: pass"
        if path.name == "app.py":
            return '@app.post("/jobs/run-once"\nfeature="compute job runner"'
        if path.name == "repository.py":
            return "async def run_queued_compute_jobs(): pass"
        if path.name == "sqlite_repository.py":
            return "async def run_queued_compute_jobs(): pass\nUPDATE business_compute_jobs"
        if path.name == "postgres_repository.py":
            return "async def run_queued_compute_jobs(): pass\nrun_compute_projection_jobs"
        if path.name == "test_business_api_contracts.py":
            return "\n".join(
                [
                    "test_business_api_compute_job_run_once_requires_admin",
                    "test_business_api_compute_job_run_once_marks_known_jobs_done",
                ]
            )
        if path.name == "import_worker.py":
            return "class DataSourceImportWorker(QThread): pass"
        if path.name == "recalc_worker.py":
            return "class WorkbookRecalculateWorker(QThread): pass"
        return ""

    monkeypatch.setattr(mod, "_read_text", fake_read_text)
    _write_json(
        tmp_path / "phase9_p0_10_cloud_job_scope_exception_20260708T000000Z.json",
        {
            "approved": True,
            "scope": "desktop-side parsing remains for Phase 9A",
            "first_principles_reason": "authority writes and persisted jobs are server-side",
            "risk": "not every long-running path is server-hosted",
            "mitigation": "block local-authority writes and track follow-up",
            "owner": "CostFlow",
            "follow_up_version": "Phase 9B",
        },
    )

    check = mod._check_cloud_compute_job_execution_static(tmp_path)

    assert check.status == "waiver"
    assert "explicitly approved" in check.detail


def test_release_sanity_gate_waives_final_quality_gate_only_with_explicit_exception(
    tmp_path: Path,
) -> None:
    _write_json(
        tmp_path / "phase9_final_quality_gate_exception_20260708T000000Z.json",
        {
            "approved": True,
            "scope": "skip repeat full scripts/check.ps1 rerun",
            "first_principles_reason": "targeted gate already covers current release blocker",
            "risk": "full suite was not rerun at final commit",
            "mitigation": "record exception and rerun before next release train",
            "owner": "CostFlow",
        },
    )

    check = mod._check_final_quality_gate(tmp_path)

    assert check.status == "waiver"
    assert "explicitly waived" in check.detail


def test_release_sanity_gate_accepts_complete_same_version_update_evidence(
    tmp_path: Path,
) -> None:
    _write_json(
        tmp_path / "phase9_same_version_update_strategy_20260708T000000Z.json",
        {
            "ready": True,
            "old_version_upgrade_verified": True,
            "same_version_overwrite_verified": True,
            "fixed_hash_visible_or_diagnostic": True,
        },
    )

    check = mod._check_same_version_update_strategy(tmp_path)

    assert check.status == "pass"


def test_release_sanity_gate_rejects_multi_machine_booleans_without_evidence_refs(
    tmp_path: Path,
) -> None:
    _write_json(
        tmp_path / "phase9_multi_machine_acceptance_20260708T000000Z.json",
        {
            "ready": True,
            "two_real_machines": True,
            "two_users": True,
            "same_project_refresh_consistent": True,
            "permission_denial_verified": True,
            "cloud_diagnostics_visible": True,
        },
    )

    check = mod._check_multi_machine_acceptance(tmp_path)

    assert check.status == "fail"
    assert "missing_evidence" in check.observed
    assert "two_real_machines:missing evidence_refs" in check.observed


def test_release_sanity_gate_accepts_multi_machine_with_existing_evidence_refs(
    tmp_path: Path,
) -> None:
    evidence_refs = {}
    for key in (
        "two_real_machines",
        "two_users",
        "same_project_refresh_consistent",
        "permission_denial_verified",
        "cloud_diagnostics_visible",
    ):
        path = tmp_path / f"{key}.png"
        path.write_bytes(b"proof")
        evidence_refs[key] = [path.name]
    _write_json(
        tmp_path / "phase9_multi_machine_acceptance_20260708T000000Z.json",
        {
            "ready": True,
            "two_real_machines": True,
            "two_users": True,
            "same_project_refresh_consistent": True,
            "permission_denial_verified": True,
            "cloud_diagnostics_visible": True,
            "evidence_refs": evidence_refs,
        },
    )

    check = mod._check_multi_machine_acceptance(tmp_path)

    assert check.status == "pass"


def test_release_sanity_gate_waives_multi_machine_when_exception_is_approved(
    tmp_path: Path,
) -> None:
    _write_json(
        tmp_path / "phase9_multi_machine_acceptance_20260708T000000Z.json",
        {
            "ready": False,
            "two_real_machines": False,
            "two_users": False,
            "same_project_refresh_consistent": False,
            "permission_denial_verified": False,
            "cloud_diagnostics_visible": False,
        },
    )
    _write_json(
        tmp_path / "phase9_p1_12_multi_machine_acceptance_exception_20260708T010000Z.json",
        {
            "approved": True,
            "scope": "clean VM/Sandbox and separate remote ordinary-user machine",
            "first_principles_reason": "host real-machine evidence covers the release-risk boundary",
            "risk": "environment-specific clean-machine issues may remain undiscovered",
            "mitigation": "keep waiver in cutover packet and rerun on next available clean VM",
            "owner": "CostFlow",
        },
    )

    check = mod._check_multi_machine_acceptance(tmp_path)

    assert check.status == "waiver"
    assert "explicitly waived" in check.detail


def test_release_sanity_gate_rejects_admin_workflow_booleans_without_evidence_refs(
    tmp_path: Path,
) -> None:
    _write_json(
        tmp_path / "phase9_admin_workflow_acceptance_20260708T000000Z.json",
        {
            "ready": True,
            "create_user": True,
            "disable_user": True,
            "edit_permissions": True,
            "force_offline": True,
            "sensitive_step_up": True,
            "import_flow": True,
            "offline_readonly": True,
            "server_audit_visible": True,
        },
    )

    check = mod._check_admin_workflow_acceptance(tmp_path)

    assert check.status == "fail"
    assert "missing_evidence" in check.observed
    assert "create_user:missing evidence_refs" in check.observed


def test_release_sanity_gate_accepts_admin_workflow_with_existing_evidence_refs(
    tmp_path: Path,
) -> None:
    evidence_refs = {}
    payload = {"ready": True}
    for key in (
        "create_user",
        "disable_user",
        "edit_permissions",
        "force_offline",
        "sensitive_step_up",
        "import_flow",
        "offline_readonly",
        "server_audit_visible",
    ):
        path = tmp_path / f"{key}.json"
        path.write_text('{"ok": true}', encoding="utf-8")
        payload[key] = True
        evidence_refs[key] = [path.name]
    payload["evidence_refs"] = evidence_refs
    _write_json(tmp_path / "phase9_admin_workflow_acceptance_20260708T000000Z.json", payload)

    check = mod._check_admin_workflow_acceptance(tmp_path)

    assert check.status == "pass"


def test_release_sanity_gate_fails_when_encoding_guard_reports_issue(
    tmp_path: Path,
    monkeypatch,
) -> None:
    broken = tmp_path / "broken.py"
    issue = mod.phase9_encoding_guard.GuardIssue(broken, "compile", "SyntaxError")
    monkeypatch.setattr(mod.phase9_encoding_guard, "discover_all_text_files", lambda root: [broken])
    monkeypatch.setattr(mod.phase9_encoding_guard, "check_paths", lambda root, paths: [issue])

    check = mod._check_source_encoding_compile_guard()

    assert check.status == "fail"
    assert "UTF-8 readable" in check.detail
    assert "SyntaxError" in check.observed


def test_release_sanity_gate_requires_session_revocation_force_offline() -> None:
    check = mod._check_session_revocation_ready_static()

    assert check.status == "pass"


def test_release_sanity_gate_rejects_missing_session_revocation_sql(monkeypatch) -> None:
    original = mod._read_text

    def fake_read(path: Path) -> str:
        if path.as_posix().endswith("admin_service/session_revocation.sql"):
            return "-- missing revoked_at"
        return original(path)

    monkeypatch.setattr(mod, "_read_text", fake_read)

    check = mod._check_session_revocation_ready_static()

    assert check.status == "fail"
    assert "session_revocation.sql:add column if not exists revoked_at" in check.observed
