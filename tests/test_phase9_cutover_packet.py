from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from phase9_cutover_packet import (  # noqa: E402
    build_phase9_cutover_packet,
    write_phase9_cutover_packet,
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_approved_data_exception_decisions(path: Path) -> None:
    _write(
        path,
        json.dumps(
            {
                "sync_queue": {
                    "approved": True,
                    "decision": "archive_do_not_import",
                    "reason": "The authoritative migration bundle already contains the target business rows.",
                },
                "conflict_log": {
                    "approved": True,
                    "decision": "archive_main_db_authoritative",
                    "reason": "The local primary database is the cutover authority for Phase 9A.",
                },
                "contract_ledger_line_orphans": {
                    "approved": True,
                    "decision": "known_data_quality_exception",
                    "reason": "The orphan count is recorded as a pre-existing data quality exception.",
                },
            }
        ),
    )


def _write_ready_data_authority_audit(path: Path) -> None:
    _write(
        path,
        json.dumps(
            {
                "ready": True,
                "total_manifest_rows": 127254,
                "imported_authoritative_rows": 78878,
                "archive_only_rows": 48376,
                "blocking_issues": [],
            }
        ),
    )


def _write_release_sanity_gate(path: Path, *, ready: bool = True) -> None:
    payload = {"ready": ready, "blocking_failures": []}
    if not ready:
        payload["blocking_failures"] = [
            "5. production_docs_openapi_unavailable: production docs/openapi endpoint is exposed"
        ]
    _write(path, json.dumps(payload))


def test_phase9_cutover_packet_reports_missing_operator_gaps(tmp_path: Path) -> None:
    plan_dir = tmp_path / ".planning" / "2026-07-07-cloud-deploy-cutover"
    artifacts = plan_dir / "artifacts"
    env_path = tmp_path / "phase9.env"
    _write(plan_dir / "task_plan.md", "# task\n")
    _write(plan_dir / "findings.md", "# findings\n")
    _write(plan_dir / "progress.md", "# progress\n")
    _write(plan_dir / "evidence_index.md", "# evidence\n")
    _write(plan_dir / "postgres_topology_decision.md", "# decision\n")
    for name in (
        "phase9_preflight_local.json",
        "phase9_preflight_remote.json",
        "phase9_postgres_prepare_inspect.json",
        "phase9_postgres_prepare_shared_prod.json",
        "phase9_postgres_prepare_isolated_prod.json",
    ):
        _write(artifacts / name, json.dumps({"ready": False}))
    _write(env_path, "PHASE9_PROD_DB_DSN=\nPHASE9_STAGING_DB_DSN=\nPHASE9_SHADOW_DB_DSN=\n")

    report = build_phase9_cutover_packet(plan_dir=plan_dir, env_path=env_path)

    assert report.foundation_ready is True
    assert report.topology_artifacts_ready is True
    assert report.topology_selected is False
    assert report.packet_ready is False
    assert (
        "topology / DSN selection is not confirmed in the local secret env" in report.operator_gaps
    )
    assert "main_local_db_backup_path is missing" in report.operator_gaps
    assert "PHASE9_VM_NAME_OR_PATH is missing" in report.operator_gaps
    assert "data authority audit ref is missing" in report.operator_gaps
    assert "data exception decision missing: sync_queue" in report.operator_gaps
    assert report.data_authority_audit_ready is False
    assert report.data_exception_decisions_ready is False
    assert report.production_replace_ready is False


def test_phase9_cutover_packet_marks_ready_when_required_artifacts_and_refs_exist(
    tmp_path: Path,
) -> None:
    plan_dir = tmp_path / ".planning" / "2026-07-07-cloud-deploy-cutover"
    artifacts = plan_dir / "artifacts"
    env_path = tmp_path / "phase9.env"
    decisions_path = artifacts / "data_exception_decisions.json"
    authority_audit_path = artifacts / "data_authority_audit.json"
    release_gate_path = artifacts / "phase9_release_sanity_gate_latest.json"
    for name in (
        "task_plan.md",
        "findings.md",
        "progress.md",
        "evidence_index.md",
        "postgres_topology_decision.md",
    ):
        _write(plan_dir / name, f"# {name}\n")
    for name, payload in {
        "phase9_preflight_local.json": {"ready": False},
        "phase9_preflight_remote.json": {"ready": True},
        "phase9_postgres_prepare_inspect.json": {"report": {"topology": ""}},
        "phase9_postgres_prepare_shared_prod.json": {"report": {"topology": "shared-prod-db"}},
        "phase9_postgres_prepare_isolated_prod.json": {"report": {"topology": "isolated-prod-db"}},
        "phase9_postgres_prepare_shared-prod-db_apply.json": {"mode": "apply"},
        "phase9_preflight_remote_after_shared-prod-db_apply.json": {"ready": True},
        "phase9_business_api_deploy_shared-prod-db_apply.json": {"mode": "apply"},
        "phase9_after_topology_shared-prod-db_apply.json": {
            "mode": "apply",
            "topology": "shared-prod-db",
        },
    }.items():
        _write(artifacts / name, json.dumps(payload))
    _write(
        env_path,
        "\n".join(
            [
                "PHASE9_PROD_DB_DSN=postgresql://prod",
                "PHASE9_STAGING_DB_DSN=postgresql://staging",
                "PHASE9_SHADOW_DB_DSN=postgresql://shadow",
                "PHASE9_VM_NAME_OR_PATH=C:\\vm\\clean-win11.vbox",
                "PHASE9_REMOTE_USER_CONTACT=remote-user@example.com",
            ]
        )
        + "\n",
    )
    _write_approved_data_exception_decisions(decisions_path)
    _write_ready_data_authority_audit(authority_audit_path)
    _write_release_sanity_gate(release_gate_path)

    report = build_phase9_cutover_packet(
        plan_dir=plan_dir,
        env_path=env_path,
        main_local_db_backup_path="C:/backups/main.db.bak",
        server_postgres_backup_ref="postgres://backup/20260707",
        prod_schema_apply_ref="phase9_prod_business_sql_001_008_apply.json",
        shadow_import_verify_ref="phase9_bundle_import_shadow_rowcount_verify.json",
        production_import_dry_run_ref="phase9_bundle_import_prod_dry_run.json",
        production_import_apply_ref="phase9_bundle_import_prod_apply.json",
        production_rowcount_verify_ref="phase9_bundle_import_prod_rowcount_verify.json",
        data_authority_audit_ref=str(authority_audit_path),
        data_exception_decision_ref=str(decisions_path),
        released_client_version="2.2.0",
        released_client_package_ref="CostFlow-win-Setup-2.2.0.exe",
        readonly_fallback_client_ref="CostFlow-readonly-2.1.99.exe",
        staging_smoke_ref="staging-smoke.md",
        production_smoke_ref="prod-smoke.md",
        remote_acceptance_ref="remote-acceptance.md",
    )
    json_path, markdown_path = write_phase9_cutover_packet(
        report,
        output_dir=artifacts,
        timestamp="20260707T010203Z",
    )

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    markdown = markdown_path.read_text(encoding="utf-8")

    assert report.topology_selected is True
    assert report.apply_chain_ready is True
    assert report.rollback_ready is True
    assert report.migration_evidence_ready is True
    assert report.data_authority_audit_ready is True
    assert report.data_exception_decisions_ready is True
    assert report.production_replace_ready is True
    assert report.staging_release_ready is False
    assert report.release_sanity_gate_ready is True
    assert report.release_ready is True
    assert report.acceptance_ready is True
    assert report.packet_ready is True
    assert payload["packet_ready"] is True
    assert "# Phase 9 Cutover Packet" in markdown
    assert "## Data Exception Decisions" in markdown
    assert "## Artifact Checks" in markdown


def test_phase9_cutover_packet_blocks_production_replace_when_decision_unapproved(
    tmp_path: Path,
) -> None:
    plan_dir = tmp_path / ".planning" / "2026-07-07-cloud-deploy-cutover"
    artifacts = plan_dir / "artifacts"
    env_path = tmp_path / "phase9.env"
    decisions_path = artifacts / "data_exception_decisions.json"
    authority_audit_path = artifacts / "data_authority_audit.json"
    for name in (
        "task_plan.md",
        "findings.md",
        "progress.md",
        "evidence_index.md",
        "postgres_topology_decision.md",
    ):
        _write(plan_dir / name, f"# {name}\n")
    for name, payload in {
        "phase9_preflight_local.json": {"ready": True},
        "phase9_preflight_remote.json": {"ready": True},
        "phase9_postgres_prepare_inspect.json": {"report": {"topology": ""}},
        "phase9_postgres_prepare_shared_prod.json": {"report": {"topology": "shared-prod-db"}},
        "phase9_postgres_prepare_isolated_prod.json": {"report": {"topology": "isolated-prod-db"}},
        "phase9_postgres_prepare_shared-prod-db_apply.json": {"mode": "apply"},
        "phase9_preflight_remote_after_shared-prod-db_apply.json": {"ready": True},
        "phase9_business_api_deploy_shared-prod-db_apply.json": {"mode": "apply"},
        "phase9_after_topology_shared-prod-db_apply.json": {
            "mode": "apply",
            "topology": "shared-prod-db",
        },
    }.items():
        _write(artifacts / name, json.dumps(payload))
    _write(
        env_path,
        "\n".join(
            [
                "PHASE9_PROD_DB_DSN=postgresql://prod",
                "PHASE9_STAGING_DB_DSN=postgresql://staging",
                "PHASE9_SHADOW_DB_DSN=postgresql://shadow",
                "PHASE9_VM_NAME_OR_PATH=WindowsSandbox",
                "PHASE9_REMOTE_USER_CONTACT=test-18945521",
            ]
        )
        + "\n",
    )
    _write(
        decisions_path,
        json.dumps(
            {
                "sync_queue": {
                    "approved": False,
                    "decision": "archive_do_not_import",
                    "reason": "Needs explicit approval.",
                },
                "conflict_log": {
                    "approved": True,
                    "decision": "archive_main_db_authoritative",
                    "reason": "Approved.",
                },
                "contract_ledger_line_orphans": {
                    "approved": True,
                    "decision": "known_data_quality_exception",
                    "reason": "Approved.",
                },
            }
        ),
    )
    _write_ready_data_authority_audit(authority_audit_path)

    report = build_phase9_cutover_packet(
        plan_dir=plan_dir,
        env_path=env_path,
        main_local_db_backup_path="C:/backups/main.db.bak",
        server_postgres_backup_ref="postgres://backup/20260707",
        prod_schema_apply_ref="phase9_prod_business_sql_001_008_apply.json",
        shadow_import_verify_ref="phase9_bundle_import_shadow_rowcount_verify.json",
        production_import_dry_run_ref="phase9_bundle_import_prod_dry_run.json",
        production_import_apply_ref="phase9_bundle_import_prod_apply.json",
        production_rowcount_verify_ref="phase9_bundle_import_prod_rowcount_verify.json",
        data_authority_audit_ref=str(authority_audit_path),
        data_exception_decision_ref=str(decisions_path),
    )

    assert report.data_exception_decisions_ready is False
    assert report.production_replace_ready is False
    assert "data exception decision is not approved: sync_queue" in report.operator_gaps


def test_phase9_cutover_packet_blocks_production_replace_when_authority_audit_fails(
    tmp_path: Path,
) -> None:
    plan_dir = tmp_path / ".planning" / "2026-07-07-cloud-deploy-cutover"
    artifacts = plan_dir / "artifacts"
    env_path = tmp_path / "phase9.env"
    decisions_path = artifacts / "data_exception_decisions.json"
    authority_audit_path = artifacts / "data_authority_audit.json"
    for name in (
        "task_plan.md",
        "findings.md",
        "progress.md",
        "evidence_index.md",
        "postgres_topology_decision.md",
    ):
        _write(plan_dir / name, f"# {name}\n")
    for name, payload in {
        "phase9_preflight_local.json": {"ready": True},
        "phase9_preflight_remote.json": {"ready": True},
        "phase9_postgres_prepare_inspect.json": {"report": {"topology": ""}},
        "phase9_postgres_prepare_shared_prod.json": {"report": {"topology": "shared-prod-db"}},
        "phase9_postgres_prepare_isolated_prod.json": {"report": {"topology": "isolated-prod-db"}},
        "phase9_postgres_prepare_shared-prod-db_apply.json": {"mode": "apply"},
        "phase9_preflight_remote_after_shared-prod-db_apply.json": {"ready": True},
        "phase9_business_api_deploy_shared-prod-db_apply.json": {"mode": "apply"},
        "phase9_after_topology_shared-prod-db_apply.json": {
            "mode": "apply",
            "topology": "shared-prod-db",
        },
    }.items():
        _write(artifacts / name, json.dumps(payload))
    _write(
        env_path,
        "\n".join(
            [
                "PHASE9_PROD_DB_DSN=postgresql://prod",
                "PHASE9_STAGING_DB_DSN=postgresql://staging",
                "PHASE9_SHADOW_DB_DSN=postgresql://shadow",
                "PHASE9_VM_NAME_OR_PATH=WindowsSandbox",
                "PHASE9_REMOTE_USER_CONTACT=test-18945521",
            ]
        )
        + "\n",
    )
    _write_approved_data_exception_decisions(decisions_path)
    _write(
        authority_audit_path,
        json.dumps(
            {
                "ready": False,
                "blocking_issues": [
                    "sync_queue is archive-only but planned for import",
                ],
            }
        ),
    )

    report = build_phase9_cutover_packet(
        plan_dir=plan_dir,
        env_path=env_path,
        main_local_db_backup_path="C:/backups/main.db.bak",
        server_postgres_backup_ref="postgres://backup/20260707",
        prod_schema_apply_ref="phase9_prod_business_sql_001_008_apply.json",
        shadow_import_verify_ref="phase9_bundle_import_shadow_rowcount_verify.json",
        production_import_dry_run_ref="phase9_bundle_import_prod_dry_run.json",
        production_import_apply_ref="phase9_bundle_import_prod_apply.json",
        production_rowcount_verify_ref="phase9_bundle_import_prod_rowcount_verify.json",
        data_authority_audit_ref=str(authority_audit_path),
        data_exception_decision_ref=str(decisions_path),
    )

    assert report.data_authority_audit_ready is False
    assert report.production_replace_ready is False
    assert (
        "data authority audit blocks replace: sync_queue is archive-only but planned for import"
        in report.operator_gaps
    )


def test_phase9_cutover_packet_blocks_packet_ready_when_release_sanity_gate_fails(
    tmp_path: Path,
) -> None:
    plan_dir = tmp_path / ".planning" / "2026-07-07-cloud-deploy-cutover"
    artifacts = plan_dir / "artifacts"
    env_path = tmp_path / "phase9.env"
    decisions_path = artifacts / "data_exception_decisions.json"
    authority_audit_path = artifacts / "data_authority_audit.json"
    release_gate_path = artifacts / "phase9_release_sanity_gate_latest.json"
    for name in (
        "task_plan.md",
        "findings.md",
        "progress.md",
        "evidence_index.md",
        "postgres_topology_decision.md",
    ):
        _write(plan_dir / name, f"# {name}\n")
    for name, payload in {
        "phase9_preflight_local.json": {"ready": True},
        "phase9_preflight_remote.json": {"ready": True},
        "phase9_postgres_prepare_inspect.json": {"report": {"topology": ""}},
        "phase9_postgres_prepare_shared_prod.json": {"report": {"topology": "shared-prod-db"}},
        "phase9_postgres_prepare_isolated_prod.json": {"report": {"topology": "isolated-prod-db"}},
        "phase9_postgres_prepare_shared-prod-db_apply.json": {"mode": "apply"},
        "phase9_preflight_remote_after_shared-prod-db_apply.json": {"ready": True},
        "phase9_business_api_deploy_shared-prod-db_apply.json": {"mode": "apply"},
        "phase9_after_topology_shared-prod-db_apply.json": {
            "mode": "apply",
            "topology": "shared-prod-db",
        },
    }.items():
        _write(artifacts / name, json.dumps(payload))
    _write(
        env_path,
        "\n".join(
            [
                "PHASE9_PROD_DB_DSN=postgresql://prod",
                "PHASE9_STAGING_DB_DSN=postgresql://staging",
                "PHASE9_SHADOW_DB_DSN=postgresql://shadow",
                "PHASE9_VM_NAME_OR_PATH=WindowsSandbox",
                "PHASE9_REMOTE_USER_CONTACT=test-18945521",
            ]
        )
        + "\n",
    )
    _write_approved_data_exception_decisions(decisions_path)
    _write_ready_data_authority_audit(authority_audit_path)
    _write_release_sanity_gate(release_gate_path, ready=False)

    report = build_phase9_cutover_packet(
        plan_dir=plan_dir,
        env_path=env_path,
        main_local_db_backup_path="C:/backups/main.db.bak",
        server_postgres_backup_ref="postgres://backup/20260707",
        prod_schema_apply_ref="phase9_prod_business_sql_001_008_apply.json",
        shadow_import_verify_ref="phase9_bundle_import_shadow_rowcount_verify.json",
        production_import_dry_run_ref="phase9_bundle_import_prod_dry_run.json",
        production_import_apply_ref="phase9_bundle_import_prod_apply.json",
        production_rowcount_verify_ref="phase9_bundle_import_prod_rowcount_verify.json",
        data_authority_audit_ref=str(authority_audit_path),
        data_exception_decision_ref=str(decisions_path),
        released_client_version="2.2.0",
        released_client_package_ref="CostFlow-win-Setup-2.2.0.exe",
        readonly_fallback_client_ref="CostFlow-readonly-2.1.99.exe",
        staging_smoke_ref="staging-smoke.md",
        production_smoke_ref="prod-smoke.md",
        remote_acceptance_ref="remote-acceptance.md",
    )

    assert report.release_sanity_gate_ready is False
    assert report.packet_ready is False
    assert (
        "release sanity gate blocks release: 5. production_docs_openapi_unavailable: "
        "production docs/openapi endpoint is exposed"
    ) in report.operator_gaps


def test_phase9_cutover_packet_tracks_staging_release_without_marking_official_release_ready(
    tmp_path: Path,
) -> None:
    plan_dir = tmp_path / ".planning" / "2026-07-07-cloud-deploy-cutover"
    artifacts = plan_dir / "artifacts"
    env_path = tmp_path / "phase9.env"
    for name in (
        "task_plan.md",
        "findings.md",
        "progress.md",
        "evidence_index.md",
        "postgres_topology_decision.md",
    ):
        _write(plan_dir / name, f"# {name}\n")
    for name, payload in {
        "phase9_preflight_local.json": {"ready": True},
        "phase9_preflight_remote.json": {"ready": True},
        "phase9_postgres_prepare_inspect.json": {"report": {"topology": ""}},
        "phase9_postgres_prepare_shared_prod.json": {"report": {"topology": "shared-prod-db"}},
        "phase9_postgres_prepare_isolated_prod.json": {"report": {"topology": "isolated-prod-db"}},
    }.items():
        _write(artifacts / name, json.dumps(payload))
    _write(
        env_path,
        "\n".join(
            [
                "PHASE9_PROD_DB_DSN=postgresql://prod",
                "PHASE9_STAGING_DB_DSN=postgresql://staging",
                "PHASE9_SHADOW_DB_DSN=postgresql://shadow",
                "PHASE9_VM_NAME_OR_PATH=WindowsSandbox",
                "PHASE9_REMOTE_USER_CONTACT=test-18945521",
            ]
        )
        + "\n",
    )

    report = build_phase9_cutover_packet(
        plan_dir=plan_dir,
        env_path=env_path,
        staging_client_version="2.2.0",
        staging_client_package_ref="phase9_cos_staging_verify.json",
        staging_update_download_ref="phase9_velopack_staging_download_verify.json",
    )

    assert report.staging_release_ready is True
    assert report.release_ready is False
    assert report.packet_ready is False


def test_phase9_cutover_packet_marks_pre_promote_candidate_without_official_release_refs(
    tmp_path: Path,
) -> None:
    plan_dir = tmp_path / ".planning" / "2026-07-07-cloud-deploy-cutover"
    artifacts = plan_dir / "artifacts"
    env_path = tmp_path / "phase9.env"
    decisions_path = artifacts / "data_exception_decisions.json"
    authority_audit_path = artifacts / "data_authority_audit.json"
    release_gate_path = artifacts / "phase9_release_sanity_gate_latest.json"
    for name in (
        "task_plan.md",
        "findings.md",
        "progress.md",
        "evidence_index.md",
        "postgres_topology_decision.md",
    ):
        _write(plan_dir / name, f"# {name}\n")
    for name, payload in {
        "phase9_preflight_local.json": {"ready": True},
        "phase9_preflight_remote.json": {"ready": True},
        "phase9_postgres_prepare_inspect.json": {"report": {"topology": ""}},
        "phase9_postgres_prepare_shared_prod.json": {"report": {"topology": "shared-prod-db"}},
        "phase9_postgres_prepare_isolated_prod.json": {"report": {"topology": "isolated-prod-db"}},
        "phase9_postgres_prepare_shared-prod-db_apply.json": {"mode": "apply"},
        "phase9_preflight_remote_after_shared-prod-db_apply.json": {"ready": True},
        "phase9_business_api_deploy_shared-prod-db_apply.json": {"mode": "apply"},
        "phase9_after_topology_shared-prod-db_apply.json": {
            "mode": "apply",
            "topology": "shared-prod-db",
        },
    }.items():
        _write(artifacts / name, json.dumps(payload))
    _write(
        artifacts / "phase9_clean_vm_sandbox_hyperv_skip_decision_20260708T032142+0800.md",
        "# Clean-machine waiver\n",
    )
    _write(
        env_path,
        "\n".join(
            [
                "PHASE9_PROD_DB_DSN=postgresql://prod",
                "PHASE9_STAGING_DB_DSN=postgresql://staging",
                "PHASE9_SHADOW_DB_DSN=postgresql://shadow",
                "PHASE9_VM_NAME_OR_PATH=WindowsSandbox",
                "PHASE9_REMOTE_USER_CONTACT=test-18945521",
            ]
        )
        + "\n",
    )
    _write_approved_data_exception_decisions(decisions_path)
    _write_ready_data_authority_audit(authority_audit_path)
    _write_release_sanity_gate(release_gate_path)

    report = build_phase9_cutover_packet(
        plan_dir=plan_dir,
        env_path=env_path,
        main_local_db_backup_path="C:/backups/main.db.bak",
        server_postgres_backup_ref="postgres://backup/20260707",
        prod_schema_apply_ref="phase9_prod_business_sql_001_008_apply.json",
        shadow_import_verify_ref="phase9_bundle_import_shadow_rowcount_verify.json",
        production_import_dry_run_ref="phase9_bundle_import_prod_dry_run.json",
        production_import_apply_ref="phase9_bundle_import_prod_apply.json",
        production_rowcount_verify_ref="phase9_bundle_import_prod_rowcount_verify.json",
        data_authority_audit_ref=str(authority_audit_path),
        data_exception_decision_ref=str(decisions_path),
        staging_client_version="2.2.0",
        staging_client_package_ref="phase9_cos_staging_verify_fixed.json",
        staging_update_download_ref="phase9_velopack_staging_download_verify_fixed.json",
        readonly_fallback_client_ref="phase9_readonly_fallback_strategy.md",
        staging_smoke_ref="staging-smoke.md",
        production_smoke_ref="prod-smoke.md",
        remote_acceptance_ref="host-real-machine-acceptance.md",
    )

    assert report.pre_promote_ready is True
    assert report.pre_promote_gaps == ()
    assert report.release_ready is False
    assert report.clean_machine_waiver_active is True
    assert report.acceptance_ready is False
    assert report.packet_ready is False
    assert "released_client_version is missing" in report.operator_gaps
    assert "released_client_package_ref is missing" in report.operator_gaps

    missing_fallback = build_phase9_cutover_packet(
        plan_dir=plan_dir,
        env_path=env_path,
        main_local_db_backup_path="C:/backups/main.db.bak",
        server_postgres_backup_ref="postgres://backup/20260707",
        prod_schema_apply_ref="phase9_prod_business_sql_001_008_apply.json",
        shadow_import_verify_ref="phase9_bundle_import_shadow_rowcount_verify.json",
        production_import_dry_run_ref="phase9_bundle_import_prod_dry_run.json",
        production_import_apply_ref="phase9_bundle_import_prod_apply.json",
        production_rowcount_verify_ref="phase9_bundle_import_prod_rowcount_verify.json",
        data_authority_audit_ref=str(authority_audit_path),
        data_exception_decision_ref=str(decisions_path),
        staging_client_version="2.2.0",
        staging_client_package_ref="phase9_cos_staging_verify_fixed.json",
        staging_update_download_ref="phase9_velopack_staging_download_verify_fixed.json",
        staging_smoke_ref="staging-smoke.md",
        production_smoke_ref="prod-smoke.md",
        remote_acceptance_ref="host-real-machine-acceptance.md",
    )

    assert missing_fallback.pre_promote_ready is False
    assert "readonly_fallback_client_ref is missing" in missing_fallback.pre_promote_gaps


def test_phase9_cutover_packet_requires_production_apply_and_rowcount_refs(
    tmp_path: Path,
) -> None:
    plan_dir = tmp_path / ".planning" / "2026-07-07-cloud-deploy-cutover"
    artifacts = plan_dir / "artifacts"
    env_path = tmp_path / "phase9.env"
    decisions_path = artifacts / "data_exception_decisions.json"
    authority_audit_path = artifacts / "data_authority_audit.json"
    for name in (
        "task_plan.md",
        "findings.md",
        "progress.md",
        "evidence_index.md",
        "postgres_topology_decision.md",
    ):
        _write(plan_dir / name, f"# {name}\n")
    for name, payload in {
        "phase9_preflight_local.json": {"ready": True},
        "phase9_preflight_remote.json": {"ready": True},
        "phase9_postgres_prepare_inspect.json": {"report": {"topology": ""}},
        "phase9_postgres_prepare_shared_prod.json": {"report": {"topology": "shared-prod-db"}},
        "phase9_postgres_prepare_isolated_prod.json": {"report": {"topology": "isolated-prod-db"}},
        "phase9_postgres_prepare_shared-prod-db_apply.json": {"mode": "apply"},
        "phase9_preflight_remote_after_shared-prod-db_apply.json": {"ready": True},
        "phase9_business_api_deploy_shared-prod-db_apply.json": {"mode": "apply"},
        "phase9_after_topology_shared-prod-db_apply.json": {
            "mode": "apply",
            "topology": "shared-prod-db",
        },
    }.items():
        _write(artifacts / name, json.dumps(payload))
    _write(
        env_path,
        "\n".join(
            [
                "PHASE9_PROD_DB_DSN=postgresql://prod",
                "PHASE9_STAGING_DB_DSN=postgresql://staging",
                "PHASE9_SHADOW_DB_DSN=postgresql://shadow",
                "PHASE9_VM_NAME_OR_PATH=WindowsSandbox",
                "PHASE9_REMOTE_USER_CONTACT=test-18945521",
            ]
        )
        + "\n",
    )
    _write_approved_data_exception_decisions(decisions_path)
    _write_ready_data_authority_audit(authority_audit_path)

    report = build_phase9_cutover_packet(
        plan_dir=plan_dir,
        env_path=env_path,
        main_local_db_backup_path="C:/backups/main.db.bak",
        server_postgres_backup_ref="postgres://backup/20260707",
        prod_schema_apply_ref="phase9_prod_business_sql_001_008_apply.json",
        shadow_import_verify_ref="phase9_bundle_import_shadow_rowcount_verify.json",
        production_import_dry_run_ref="phase9_bundle_import_prod_dry_run.json",
        data_authority_audit_ref=str(authority_audit_path),
        data_exception_decision_ref=str(decisions_path),
        released_client_version="2.2.0",
        released_client_package_ref="CostFlow-win-Setup-2.2.0.exe",
        readonly_fallback_client_ref="CostFlow-readonly-2.1.99.exe",
        staging_smoke_ref="staging-smoke.md",
        production_smoke_ref="prod-smoke.md",
        remote_acceptance_ref="remote-acceptance.md",
    )

    assert report.migration_evidence_ready is False
    assert report.production_replace_ready is False
    assert "production_import_apply_ref is missing" in report.operator_gaps
    assert "production_rowcount_verify_ref is missing" in report.operator_gaps
