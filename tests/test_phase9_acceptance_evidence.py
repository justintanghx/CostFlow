from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_acceptance_evidence as mod  # noqa: E402

from scripts.phase9_migration_rollback_reapply import (  # noqa: E402
    _catalog_contract,
    discover_migrations,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _canonical_object_sha256(payload: dict) -> str:
    rendered = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()


def _write_json(path: Path, payload: dict, *, newline: bool = False) -> dict[str, str]:
    rendered = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    path.write_text(rendered + ("\n" if newline else ""), encoding="utf-8")
    return {"path": path.name, "sha256": _sha256(path)}


def _business_restore_verify_payload(expected_manifest_sha256: str) -> dict:
    expected_table_count = mod.EXPECTED_BUSINESS_TABLE_MANIFEST["business_table_count"]
    expected_table_manifest_sha256 = mod.EXPECTED_BUSINESS_TABLE_MANIFEST["sha256"]
    table_hash = "1" * 64
    role_hash = "2" * 64
    rls_table_hash = "3" * 64
    policy_hash = "4" * 64
    uuid_hash = "5" * 64
    mfa_hash = "6" * 64
    permission_hash = "7" * 64
    return {
        "schema_version": 2,
        "evidence_type": "costflow.business_restore_verify.v2",
        "status": "passed",
        "target": {"transport": "loopback", "loopback_target_verified": True},
        "expected_manifest": {
            "evidence_type": "costflow.business_restore_expected.v1",
            "sha256": expected_manifest_sha256,
            "business_table_count": expected_table_count,
            "business_table_manifest_sha256": expected_table_manifest_sha256,
            "migration_last": "043",
        },
        "business_tables": {
            "expected_count": expected_table_count,
            "actual_count": expected_table_count,
            "expected_identity_sha256": table_hash,
            "actual_identity_sha256": table_hash,
            "expected_aggregate_sha256": table_hash,
            "actual_aggregate_sha256": table_hash,
            "identity_match": True,
            "counts_match": True,
            "content_hashes_match": True,
        },
        "roles": {
            "expected_count": 1,
            "actual_count": 1,
            "expected_contract_sha256": role_hash,
            "actual_contract_sha256": role_hash,
            "verified": True,
            "costflow_business_login_least_privilege": True,
        },
        "rls": {
            "expected_table_contract_sha256": rls_table_hash,
            "actual_table_contract_sha256": rls_table_hash,
            "expected_policy_count": 1,
            "actual_policy_count": 1,
            "expected_policy_contract_sha256": policy_hash,
            "actual_policy_contract_sha256": policy_hash,
            "verified": True,
        },
        "accounts": {
            "expected_uuid_count": 1,
            "actual_uuid_count": 1,
            "expected_uuid_sha256": uuid_hash,
            "actual_uuid_sha256": uuid_hash,
            "uuid_verified": True,
            "expected_mfa_count": 1,
            "actual_mfa_count": 1,
            "expected_mfa_sha256": mfa_hash,
            "actual_mfa_sha256": mfa_hash,
            "mfa_verified": True,
            "account_uuid_mfa_verified": True,
        },
        "permissions": {
            "probe_count": 1,
            "expected_contract_sha256": permission_hash,
            "actual_contract_sha256": permission_hash,
            "verified": True,
        },
        "failure_codes": [],
        "summary": {
            "business_table_count": expected_table_count,
            "business_table_manifest_sha256": expected_table_manifest_sha256,
            "migration_last": "043",
            "all_table_data_match": True,
            "costflow_roles_verified": True,
            "costflow_business_login_least_privilege": True,
            "row_security_contract_verified": True,
            "account_uuid_mfa_verified": True,
            "permissions_verified": True,
            "loopback_target_verified": True,
        },
    }


def _restore_artifact(
    tmp_path: Path,
    *,
    binding: dict[str, str],
    terminal_status: str,
) -> dict[str, str]:
    expected_table_count = mod.EXPECTED_BUSINESS_TABLE_MANIFEST["business_table_count"]
    expected_table_manifest_sha256 = mod.EXPECTED_BUSINESS_TABLE_MANIFEST["sha256"]
    dump_sha256 = "b" * 64
    expected_manifest_ref = _write_json(
        tmp_path / "restore-expected-manifest.json",
        {
            "schema_version": 1,
            "evidence_type": "costflow.business_restore_expected.v1",
            "business_table_manifest": mod.EXPECTED_BUSINESS_TABLE_MANIFEST,
            "business_tables": [
                {
                    "name": name,
                    "row_count": index,
                    "content_sha256": f"{index + 1:064x}",
                    "rls_enabled": True,
                    "rls_forced": False,
                }
                for index, name in enumerate(mod.EXPECTED_BUSINESS_TABLES)
            ],
            "roles": [],
            "role_memberships": [],
            "policies": {},
            "permission_probes": [],
            "accounts": {},
        },
    )
    expected_manifest_sha256 = expected_manifest_ref["sha256"]
    production_identity_sha256 = "a" * 64
    capture_spec_sha256 = "c" * 64
    capture_source = {
        "commit": binding["commit"],
        "tree": binding["tree"],
        "source_archive_sha256": binding["source_archive_sha256"],
        "canonical_snapshot_sha256": binding["canonical_snapshot_sha256"],
        "active_source_count": 30_685,
    }
    capture_binding = {
        "dump_sha256": dump_sha256,
        "production_database_identity_sha256": production_identity_sha256,
        "capture_spec_sha256": capture_spec_sha256,
        "expected_manifest_sha256": expected_manifest_sha256,
        "source": capture_source,
    }
    expected_capture_ref = _write_json(
        tmp_path / "restore-expected-capture.json",
        {
            "schema_version": 1,
            "evidence_type": "costflow.business_restore_expected_capture.v1",
            "status": "passed",
            "dump": {"sha256": dump_sha256, "verified": True},
            "production_database_identity": {
                "expected_sha256": production_identity_sha256,
                "actual_sha256": production_identity_sha256,
                "verified": True,
            },
            "capture_spec": {
                "sha256": capture_spec_sha256,
                "business_table_count": expected_table_count,
                "business_table_manifest_sha256": expected_table_manifest_sha256,
                "migration_last": "043",
                "permission_probe_count": 303,
            },
            "transaction": {
                "isolation": "repeatable read",
                "read_only": True,
                "rolled_back": True,
            },
            "expected_manifest": {
                "evidence_type": "costflow.business_restore_expected.v1",
                "sha256": expected_manifest_sha256,
            },
            "source": capture_source,
            "binding": {
                **capture_binding,
                "sha256": _canonical_object_sha256(capture_binding),
            },
            "summary": {
                "business_table_count": expected_table_count,
                "role_count": 1,
                "role_membership_count": 0,
                "policy_count": 1,
                "permission_probe_count": 303,
                "account_uuid_count": 1,
                "mfa_identity_count": 1,
            },
        },
    )
    business_ref = _write_json(
        tmp_path / "restore-business-verify.json",
        _business_restore_verify_payload(expected_manifest_sha256),
        newline=True,
    )
    image_digest = "a" * 64
    local_image_config_digest = "f" * 64
    image_reference = f"supabase/postgres@sha256:{image_digest}"
    local_restore = {
        "schema_version": 1,
        "mode": "apply",
        "status": "passed",
        "production_touched": False,
        "binding": binding,
        "dump": {
            "expected_sha256": dump_sha256,
            "actual_sha256": dump_sha256,
        },
        "image": {
            "reference": image_reference,
            "expected_digest": image_digest,
            "local_image_id": f"sha256:{local_image_config_digest}",
            "repo_digests": [image_reference],
            "provenance_verified": True,
        },
        "container": {
            "run_id": "20260714t010203z-1234abcd",
            "name": "costflow-restore-20260714t010203z-1234abcd",
            "id": "c" * 64,
            "host": "127.0.0.1",
            "port": 54321,
            "loopback_binding": "127.0.0.1::54321",
            "ownership_verified": True,
            "readiness": {"init_complete": True, "final_server_ready": True},
        },
        "restore": {
            "returncode": 0,
            "stderr_bytes": 0,
            "required_login_least_privilege_roles": [
                {"role": "costflow_business", "verified": True}
            ],
        },
        "verification": {
            "status": "passed",
            "returncode": 0,
            "dsn_delivery": "environment_only",
            "stdout_bytes": 0,
            "stdout_sha256": "0" * 64,
            "artifact_bytes": 0,
            "artifact_sha256": "0" * 64,
        },
        "cleanup": {"status": "passed", "returncode": 0},
    }
    migration_ref = _write_json(
        tmp_path / "restore-migration-rollback-reapply.json",
        {
            "schema_version": 1,
            "evidence_type": "costflow.migration_rollback_reapply.v1",
            "status": "passed",
            "binding": binding,
            "target": {
                "transport": "loopback",
                "database": "costflow_restore_once",
                "database_exact_match": True,
            },
            "migration_catalog": _catalog_contract(discover_migrations(ROOT)),
            "contract_sha256": {
                "pre_apply": "c" * 64,
                "pre_rollback": "d" * 64,
                "post_rollback": "c" * 64,
                "post_reapply": "d" * 64,
            },
            "rollback_succeeded": True,
            "reapply_succeeded": True,
            "ledger_verified": True,
        },
    )
    business_path = tmp_path / business_ref["path"]
    migration_path = tmp_path / migration_ref["path"]
    application_gate_ref = _write_json(
        tmp_path / "restore-application-gate.json",
        {
            "schema_version": 1,
            "evidence_type": "costflow.application_restore_gate.v1",
            "status": "passed",
            "ready": True,
            "binding": binding,
            "target": {
                "transport": "loopback",
                "database": "costflow_restore_once",
                "same_instance": True,
            },
            "artifacts": {
                "business_verify": {
                    **business_ref,
                    "bytes": business_path.stat().st_size,
                },
                "migration_rollback_reapply": {
                    **migration_ref,
                    "bytes": migration_path.stat().st_size,
                },
            },
            "checks": {
                "business_verify_passed": True,
                "migration_rollback_succeeded": True,
                "migration_reapply_succeeded": True,
                "migration_contract_pairs_equal": True,
                "same_instance": True,
            },
        },
    )
    application_gate_path = tmp_path / application_gate_ref["path"]
    local_restore["verification"].update(
        {
            "stdout_bytes": application_gate_path.stat().st_size,
            "stdout_sha256": application_gate_ref["sha256"],
            "artifact_bytes": application_gate_path.stat().st_size,
            "artifact_sha256": application_gate_ref["sha256"],
        }
    )
    local_ref = _write_json(tmp_path / "restore-local-run.json", local_restore)
    rollback_ref = _write_json(
        tmp_path / "restore-production-rollback.json",
        {
            "schema": "costflow.production_rollback_binding.v1",
            "status": "ready",
            "release_version": "2.2.2",
            "generated_at": "2026-07-14T06:00:00+00:00",
            "binding": binding,
            "production_identity_sha256": production_identity_sha256,
            "rollback_ready": True,
            "production_identity_verified": True,
            "components": [
                {"name": name, "bytes": index + 1, "sha256": f"{index + 1:064x}"}
                for index, name in enumerate(
                    (
                        "database",
                        "service_code",
                        "environment",
                        "compose",
                        "kong",
                        "prior_feed",
                        "public_8443_reopen",
                    )
                )
            ],
            "verification": {
                "commands_present": True,
                "readbacks_verified": True,
                "public_8443_reopen_verified": True,
                "production_untouched": True,
            },
        },
    )
    outer = {
        "schema": mod.STAGING_MACHINE_EVIDENCE_SCHEMA,
        "evidence_type": "restore_parity",
        "release_version": "2.2.2",
        "binding": binding,
        "terminal_status": terminal_status,
        "ready": terminal_status == "passed",
        "restore_contract": {
            "schema": "costflow.application_restore_gate.v1",
            "expected_manifest": expected_manifest_ref,
            "expected_capture": expected_capture_ref,
            "local_restore": local_ref,
            "application_restore_gate": application_gate_ref,
            "production_rollback": rollback_ref,
        },
        "summary": {
            "application_restore_verified": True,
            "production_untouched": True,
            "restore_zero_errors": True,
            "business_table_count": expected_table_count,
            "business_table_manifest_sha256": expected_table_manifest_sha256,
            "migration_last": "043",
            "costflow_roles_verified": True,
            "row_security_contract_verified": True,
            "account_uuid_mfa_verified": True,
            "permissions_verified": True,
            "migration_rollback_reapply": True,
            "production_rollback_bound": True,
            "cleanup_verified": True,
        },
    }
    path = tmp_path / "restore_parity.json"
    path.write_text(json.dumps(outer), encoding="utf-8")
    return {"label": "restore_parity", "path": path.name, "sha256": _sha256(path)}


def _artifact(
    tmp_path: Path,
    section: str,
    *,
    binding: dict[str, str],
    terminal_status: str = "passed",
) -> dict[str, str]:
    if section == "restore_parity":
        return _restore_artifact(
            tmp_path,
            binding=binding,
            terminal_status=terminal_status,
        )
    path = tmp_path / f"{section}.json"
    path.write_text(
        json.dumps(
            {
                "schema": mod.STAGING_MACHINE_EVIDENCE_SCHEMA,
                "evidence_type": section,
                "release_version": "2.2.2",
                "binding": binding,
                "terminal_status": terminal_status,
                "ready": terminal_status == "passed",
            }
        ),
        encoding="utf-8",
    )
    return {"label": section, "path": path.name, "sha256": _sha256(path)}


def _valid_projection_parity(rows: int, *, revision: int) -> dict:
    return {
        "rows": {"expected": rows, "actual": rows, "match": True},
        "amounts": {"expected": "a" * 64, "actual": "a" * 64, "match": True},
        "recognition": {"expected": "b" * 64, "actual": "b" * 64, "match": True},
        "revision": {"expected": revision, "actual": revision, "match": True},
        "content_hash": {"expected": "c" * 64, "actual": "c" * 64, "match": True},
    }


def _valid_query_plan(**extra: object) -> dict:
    statement = {
        "sql_sha256": "1" * 64,
        "params_sha256": "2" * 64,
        "plan_sha256": "3" * 64,
        "predicate_present": True,
        "index_names": ["idx_fixture"],
        "seq_scan_actual_rows_max": 0,
        "explain_analyze_buffers": True,
    }
    return {
        "explain_analyze_buffers": True,
        "n_plus_one_free": True,
        "unreasonable_full_scan_free": True,
        "predicate_index_verified": True,
        "plan_sha256": "d" * 64,
        "statement_count": 1,
        "statement_sha256": "4" * 64,
        "params_sha256": "5" * 64,
        "predicate_sha256": "6" * 64,
        "index_evidence_sha256": "7" * 64,
        "executed_statements": [statement],
        **extra,
    }


def _valid_source_reconciliation(counts: dict[str, int]) -> dict:
    return {
        source_key: {
            "local_count": count,
            "staging_count": count,
            "local_record_key_sha256": "e" * 64,
            "staging_record_key_sha256": "e" * 64,
            "local_business_content_sha256": "f" * 64,
            "staging_business_content_sha256": "f" * 64,
            "match": True,
        }
        for source_key, count in counts.items()
    }


def _valid_golden_fixture_records() -> list[dict]:
    identities = (
        ("ramp", "ramp:request:20260714"),
        ("phase9.acceptance.20260708T145909Z", "phase9-row-1"),
        ("pg-source-ec4c7676954a4a86af88a0ed4078c912", "row-1"),
        ("pg-source-ec4c7676954a4a86af88a0ed4078c912", "row-2"),
    )
    return [
        {
            "source_key": source_key,
            "record_key": record_key,
            "identity_sha256": f"{index}" * 64,
            "excluded": True,
            "cleanup_verified": True,
        }
        for index, (source_key, record_key) in enumerate(identities, start=1)
    ]


def _performance_machine_evidence(tmp_path: Path, manifest: Path, binding: dict[str, str]) -> Path:
    terminal = json.loads(manifest.read_text(encoding="utf-8"))
    path = tmp_path / "performance-machine.json"
    path.write_text(
        json.dumps(
            {
                "schema": mod.STAGING_MACHINE_EVIDENCE_SCHEMA,
                "evidence_type": "performance",
                "release_version": "2.2.2",
                "binding": binding,
                "terminal_status": "passed",
                "ready": True,
                "performance": terminal["sections"]["performance"],
            }
        ),
        encoding="utf-8",
    )
    return path


def _staging_manifest(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    source_archive = tmp_path / "source.tar"
    source_archive.write_bytes(b"exact source archive")
    binding = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_sha256": _sha256(source_archive),
        "canonical_snapshot_sha256": "c" * 64,
    }
    sections = {
        "restore_parity": {
            "passed": True,
            "application_restore_verified": True,
            "production_untouched": True,
            "production_rollback_bound": True,
            "business_table_count": mod.EXPECTED_BUSINESS_TABLE_MANIFEST["business_table_count"],
            "business_table_manifest_sha256": mod.EXPECTED_BUSINESS_TABLE_MANIFEST["sha256"],
            "migration_last": "043",
            "restore_zero_errors": True,
            "table_parity": True,
            "ledger_complete": True,
            "ledger_migrations": ["001", "032"],
            "content_hash_parity": True,
            "rollback_reapply": True,
            "artifacts": [_artifact(tmp_path, "restore_parity", binding=binding)],
        },
        "views": {
            "passed": True,
            "matrix": [
                {"view_key": key, "postgres_roundtrip": True, "passed": True}
                for key in sorted(mod.EXPECTED_STAGING_VIEW_KEYS)
            ],
            "artifacts": [_artifact(tmp_path, "views", binding=binding)],
        },
        "imports": {
            "passed": True,
            "matrix": [
                {
                    "import_type": key,
                    "ui": True,
                    "preview": True,
                    "confirm": True,
                    "postgres": True,
                    "second_client": True,
                    "passed": True,
                }
                for key in mod.EXPECTED_STAGING_IMPORT_TYPES
            ],
            "artifacts": [_artifact(tmp_path, "imports", binding=binding)],
        },
        "typed_mutations_jobs": {
            "passed": True,
            "expected_mutations": [{"operation": "upsert", "entity_type": "project_master"}],
            "mutations": [
                {
                    "operation": "upsert",
                    "entity_type": "project_master",
                    "postgres_roundtrip": True,
                    "permission": True,
                    "occ_revision": True,
                    "idempotency": True,
                    "audit_event": True,
                    "authoritative_readback": True,
                    "passed": True,
                }
            ],
            "expected_jobs": ["rebuild_split_rows"],
            "jobs": [
                {
                    "job_type": "rebuild_split_rows",
                    "postgres_roundtrip": True,
                    "lease": True,
                    "retry": True,
                    "dead_letter": True,
                    "output_revision": True,
                    "passed": True,
                }
            ],
            "artifacts": [_artifact(tmp_path, "typed_mutations_jobs", binding=binding)],
        },
        "dual_windows": {
            "passed": True,
            "contexts": ["host", "windows_sandbox"],
            "accounts": 2,
            "isolated_caches": True,
            "same_scope": True,
            "same_revision": True,
            "same_content_hash": True,
            "sse_propagation": True,
            "last_event_id_reconnect": True,
            "missed_event_recovery": True,
            "reported_as_isolated_windows": True,
            "artifacts": [_artifact(tmp_path, "dual_windows", binding=binding)],
        },
        "performance": {
            "passed": True,
            "datasets": ["production", "synthetic_2x"],
            "network_profiles": {
                "normal": {"bandwidth_mbps": 10, "rtt_ms": 50},
                "weak": {"bandwidth_mbps": 3, "rtt_ms": 150},
            },
            "metrics": {
                "navigation_feedback_max_ms": 100,
                "ui_event_loop_gap_p95_ms": 50,
                "ui_event_loop_gap_max_ms": 150,
                "login_session_ready_p95_ms": 5000,
                "login_session_ready_max_ms": 10000,
                "main_interactive_max_ms": 2000,
                "hot_view_p95_ms": 300,
                "cold_view_p95_ms": 1500,
                "cold_view_max_ms": 5000,
                "cell_pending_max_ms": 50,
                "cell_confirm_p95_ms": 400,
                "cell_confirm_max_ms": 800,
                "current_repaint_p95_ms": 500,
                "current_repaint_max_ms": 1000,
                "propagation_normal_p95_ms": 800,
                "propagation_normal_max_ms": 1500,
                "propagation_weak_p95_ms": 800,
                "propagation_weak_max_ms": 1500,
                "incremental_recalc_p95_ms": 500,
                "incremental_recalc_max_ms": 1000,
                "task_progress_interval_max_ms": 500,
                "task_cancel_max_ms": 1000,
                "task_ui_gap_max_ms": 150,
                "server_query_500_p95_ms": 300,
                "server_query_500_max_ms": 1000,
            },
            "non_blocking": True,
            "benchmark_environment": {
                "cpu_quota_cores": 4,
                "visible_cpu_cores": 4,
                "memory_limit_bytes": 4 * 1024**3,
                "runtime_identity": "docker:costflow-222-performance",
                "evidence_sha256": "7" * 64,
                "production_environment_sha256": "6" * 64,
                "synthetic_2x_environment_sha256": "6" * 64,
                "same_commit": True,
                "same_database_config": True,
            },
            "projection_contract": {
                "immutable_output": True,
                "input_revision_hash_bound": True,
                "master_data_revision_bound": True,
                "rules_version_bound": True,
                "fingerprints": {
                    "input": "1" * 64,
                    "master_data": "2" * 64,
                    "rules": "3" * 64,
                    "output": "4" * 64,
                },
                "fingerprint_idempotent_reuse": True,
                "stale_job_protection": True,
                "no_recompute_triggers": {
                    "startup": True,
                    "login": True,
                    "view_navigation": True,
                    "sort": True,
                    "filter": True,
                    "unrelated_edit": True,
                },
                "no_recompute_events": {
                    trigger: {
                        "observed_events": 1,
                        "full_recompute_jobs": 0,
                        "evidence_sha256": "9" * 64,
                    }
                    for trigger in (
                        "startup",
                        "login",
                        "view_navigation",
                        "sort",
                        "filter",
                        "unrelated_edit",
                    )
                },
            },
            "scale_runs": {
                "production": {
                    "source_input_rows": 30685,
                    "active_source_rows": 30685,
                    "active_source_rows_by_source": {
                        "speed_lark": 24295,
                        "ramp": 3620,
                        "payment_lark": 2770,
                    },
                    "source_reconciliation": _valid_source_reconciliation(
                        {"speed_lark": 24295, "ramp": 3620, "payment_lark": 2770}
                    ),
                    "existing_split_rows": 44_321,
                    "existing_split_sha256": "f" * 64,
                    "actual_projection_rows": 45_678,
                    "golden_fixture_rows": 4,
                    "golden_fixture_excluded": True,
                    "golden_fixture_cleanup_verified": True,
                    "golden_fixture_records": _valid_golden_fixture_records(),
                    "current_run_fixture_sources": [
                        {
                            "source_key": "phase9.performance.current-run",
                            "cleanup_verified": True,
                            "remaining_rows": 0,
                            "evidence_sha256": "8" * 64,
                        }
                    ],
                    "elapsed_ms": 15000,
                    "median_ms": 15000,
                    "warmup_runs": 1,
                    "measured_runs_ms": [14000, 15000, 16000],
                    "parity": _valid_projection_parity(45_678, revision=20),
                },
                "synthetic_2x": {
                    "source_input_rows": 61370,
                    "active_source_rows": 61370,
                    "active_source_rows_by_source": {
                        "speed_lark": 48590,
                        "ramp": 7240,
                        "payment_lark": 5540,
                    },
                    "source_reconciliation": _valid_source_reconciliation(
                        {"speed_lark": 48590, "ramp": 7240, "payment_lark": 5540}
                    ),
                    "existing_split_rows": 88_642,
                    "existing_split_sha256": "e" * 64,
                    "actual_projection_rows": 91_356,
                    "elapsed_ms": 30000,
                    "median_ms": 30000,
                    "warmup_runs": 1,
                    "measured_runs_ms": [28000, 30000, 32000],
                    "median_ratio": 2.0,
                    "median_ratio_exact": "30000/15000",
                    "target_ratio_met": True,
                    "near_linear": True,
                    "real_distribution_preserved": True,
                    "independent_primary_keys": True,
                    "duplicate_key_cache_advantage": False,
                    "parity": _valid_projection_parity(91_356, revision=21),
                },
            },
            "query_plans": {
                dataset: {
                    "views": [
                        _valid_query_plan(view_key=view_key)
                        for view_key in sorted(mod.EXPECTED_STAGING_VIEW_KEYS)
                    ],
                    "mutation": _valid_query_plan(),
                    "sse": _valid_query_plan(),
                    "job": _valid_query_plan(),
                }
                for dataset in ("production", "synthetic_2x")
            },
            "projection_write": {
                "method": "copy",
                "row_by_row_executemany": False,
                "evidence_sha256": "e" * 64,
            },
            "large_transfers": [{"gzip_bytes": 307200, "elapsed_ms": 2500}],
            "artifacts": [_artifact(tmp_path, "performance", binding=binding)],
        },
        "public_tls": {
            "passed": True,
            "urls": dict(mod.EXPECTED_PUBLIC_TLS_URLS),
            "system_public_ca": True,
            "hostname_verified": True,
            "legacy_ip_fallback": False,
            "production_custom_ca": False,
            "certificate_expiry_monitor": True,
            "nginx_reload_monitor": True,
            "nginx_gzip": True,
            "sse_proxy_buffering": False,
            "artifacts": [_artifact(tmp_path, "public_tls", binding=binding)],
        },
        "local_authority": {
            "passed": True,
            "shared_business_reads": 0,
            "shared_business_writes": 0,
            "fallbacks": 0,
            "outbox_rows": 0,
            "shared_compute": 0,
            "offline_old_data_displayed": 0,
            "offline_edit_enabled": False,
            "sqlite_write_guard": True,
            "artifacts": [_artifact(tmp_path, "local_authority", binding=binding)],
        },
    }
    manifest = tmp_path / "staging-terminal-input.json"
    manifest.write_text(
        json.dumps(
            {
                "schema": mod.STAGING_TERMINAL_SCHEMA,
                "release_version": "2.2.2",
                "binding": {
                    "commit": binding["commit"],
                    "tree": binding["tree"],
                    "source_archive": {
                        "path": source_archive.name,
                        "sha256": binding["source_archive_sha256"],
                    },
                },
                "sections": sections,
            }
        ),
        encoding="utf-8",
    )
    return manifest, binding


def _rewrite_restore_subartifact(
    manifest: Path,
    tmp_path: Path,
    key: str,
    payload: dict,
) -> None:
    outer_path = tmp_path / "restore_parity.json"
    outer = json.loads(outer_path.read_text(encoding="utf-8"))

    def sync_application_gate_and_local() -> None:
        gate_ref = outer["restore_contract"]["application_restore_gate"]
        gate_path = tmp_path / gate_ref["path"]
        gate_ref.update(_write_json(gate_path, gate))
        local_ref = outer["restore_contract"]["local_restore"]
        local_path = tmp_path / local_ref["path"]
        local = json.loads(local_path.read_text(encoding="utf-8"))
        gate_bytes = gate_path.stat().st_size
        local["verification"].update(
            {
                "stdout_bytes": gate_bytes,
                "stdout_sha256": gate_ref["sha256"],
                "artifact_bytes": gate_bytes,
                "artifact_sha256": gate_ref["sha256"],
            }
        )
        local_ref.update(_write_json(local_path, local))

    if key in {"business_verify", "migration_rollback_reapply"}:
        gate_ref = outer["restore_contract"]["application_restore_gate"]
        gate_path = tmp_path / gate_ref["path"]
        gate = json.loads(gate_path.read_text(encoding="utf-8"))
        ref = gate["artifacts"][key]
        sub_path = tmp_path / ref["path"]
        ref.update(_write_json(sub_path, payload, newline=key == "business_verify"))
        ref["bytes"] = sub_path.stat().st_size
        sync_application_gate_and_local()
    else:
        ref = outer["restore_contract"][key]
        sub_path = tmp_path / ref["path"]
        ref.update(_write_json(sub_path, payload))
        if key == "application_restore_gate":
            gate = payload
            sync_application_gate_and_local()
    outer_path.write_text(json.dumps(outer), encoding="utf-8")
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["sections"]["restore_parity"]["artifacts"][0]["sha256"] = _sha256(outer_path)
    manifest.write_text(json.dumps(raw), encoding="utf-8")


def _replace_restore_outer(manifest: Path, tmp_path: Path, payload: dict) -> None:
    outer_path = tmp_path / "restore_parity.json"
    outer_path.write_text(json.dumps(payload), encoding="utf-8")
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["sections"]["restore_parity"]["artifacts"][0]["sha256"] = _sha256(outer_path)
    manifest.write_text(json.dumps(raw), encoding="utf-8")


def _evidence_files(tmp_path: Path, required: tuple[str, ...]) -> dict[str, list[str]]:
    refs: dict[str, list[str]] = {}
    for key in required:
        path = tmp_path / f"{key}.png"
        path.write_bytes(b"proof")
        refs[key] = [str(path)]
    return refs


def test_multi_machine_evidence_fails_closed_without_files(tmp_path: Path) -> None:
    payload = mod.collect_acceptance_evidence(
        "multi-machine",
        passed_checks=set(mod.MULTI_MACHINE_CHECKS),
        evidence_refs={},
        artifact_dir=tmp_path,
    )

    assert payload["ready"] is False
    assert payload["two_real_machines"] is True
    assert "two_real_machines has no evidence reference" in payload["blocking_failures"]


def test_multi_machine_evidence_passes_with_all_flags_and_files(tmp_path: Path) -> None:
    payload = mod.collect_acceptance_evidence(
        "multi-machine",
        passed_checks=set(mod.MULTI_MACHINE_CHECKS),
        evidence_refs=_evidence_files(tmp_path, mod.MULTI_MACHINE_CHECKS),
        artifact_dir=tmp_path,
        operator="phase9",
    )

    assert payload["ready"] is True
    assert payload["blocking_failures"] == []
    assert payload["operator"] == "phase9"
    assert all(payload[key] is True for key in mod.MULTI_MACHINE_CHECKS)


def test_admin_workflow_evidence_requires_every_check(tmp_path: Path) -> None:
    refs = _evidence_files(tmp_path, mod.ADMIN_WORKFLOW_CHECKS)
    passed = set(mod.ADMIN_WORKFLOW_CHECKS) - {"force_offline"}

    payload = mod.collect_acceptance_evidence(
        "admin-workflow",
        passed_checks=passed,
        evidence_refs=refs,
        artifact_dir=tmp_path,
    )

    assert payload["ready"] is False
    assert payload["force_offline"] is False
    assert "force_offline was not explicitly marked pass" in payload["blocking_failures"]


def test_cli_writes_ready_admin_workflow_artifact(tmp_path: Path) -> None:
    refs = _evidence_files(tmp_path, mod.ADMIN_WORKFLOW_CHECKS)
    out = tmp_path / "admin.json"
    argv = ["admin-workflow", "--artifact-dir", str(tmp_path), "--json-out", str(out)]
    for key, paths in refs.items():
        argv.extend(["--pass-check", key, "--evidence", f"{key}={paths[0]}"])

    exit_code = mod.main(argv)
    payload = json.loads(out.read_text(encoding="utf-8"))

    assert exit_code == 0
    assert payload["ready"] is True
    assert payload["server_audit_visible"] is True


def test_staging_terminal_evidence_accepts_only_complete_bound_hard_gates(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    assert payload["ready"] is True
    assert payload["blocking_failures"] == []
    assert payload["binding"]["matches_expected"] is True
    assert set(payload["section_status"]) == set(mod.STAGING_TERMINAL_SECTIONS)
    assert all(item["ready"] for item in payload["section_status"].values())
    assert payload["evidence_manifest_sha256"] == _sha256(manifest)


def test_cli_writes_machine_readable_staging_terminal_verdict(tmp_path: Path) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    out = tmp_path / "staging-verdict.json"

    exit_code = mod.main(
        [
            "staging-terminal",
            "--evidence-manifest",
            str(manifest),
            "--expected-commit",
            binding["commit"],
            "--expected-tree",
            binding["tree"],
            "--expected-source-archive-sha256",
            binding["source_archive_sha256"],
            "--json-out",
            str(out),
        ]
    )
    payload = json.loads(out.read_text(encoding="utf-8"))

    assert exit_code == 0
    assert payload["acceptance_type"] == "staging-terminal"
    assert payload["ready"] is True


def test_cli_staging_performance_fails_closed_on_wrong_scale_and_accepts_exact_evidence(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    terminal = json.loads(manifest.read_text(encoding="utf-8"))
    evidence = {
        "schema": mod.STAGING_MACHINE_EVIDENCE_SCHEMA,
        "evidence_type": "performance",
        "release_version": "2.2.2",
        "binding": binding,
        "terminal_status": "passed",
        "ready": True,
        "performance": terminal["sections"]["performance"],
    }
    evidence["performance"]["scale_runs"]["production"]["active_source_rows"] = 24_295
    evidence_path = tmp_path / "performance-machine.json"
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
    red_out = tmp_path / "performance-red-verdict.json"

    red_exit = mod.main(
        [
            "staging-performance",
            "--evidence-manifest",
            str(evidence_path),
            "--expected-commit",
            binding["commit"],
            "--expected-tree",
            binding["tree"],
            "--expected-source-archive-sha256",
            binding["source_archive_sha256"],
            "--json-out",
            str(red_out),
        ]
    )
    red = json.loads(red_out.read_text(encoding="utf-8"))

    assert red_exit == 2
    assert red["ready"] is False
    assert "production active_source_rows must equal 30685" in red["blocking_failures"]
    assert red["evidence_manifest_sha256"] == _sha256(evidence_path)

    evidence["performance"]["scale_runs"]["production"]["active_source_rows"] = 30_685
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
    green_out = tmp_path / "performance-green-verdict.json"
    green_exit = mod.main(
        [
            "staging-performance",
            "--evidence-manifest",
            str(evidence_path),
            "--expected-commit",
            binding["commit"],
            "--expected-tree",
            binding["tree"],
            "--expected-source-archive-sha256",
            binding["source_archive_sha256"],
            "--json-out",
            str(green_out),
        ]
    )
    green = json.loads(green_out.read_text(encoding="utf-8"))

    assert green_exit == 0
    assert green["acceptance_type"] == "staging-performance"
    assert green["ready"] is True


def test_staging_terminal_evidence_fails_closed_on_matrix_gap_and_tampering(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["sections"]["views"]["matrix"].pop()
    manifest.write_text(json.dumps(raw), encoding="utf-8")
    (tmp_path / "imports.json").write_text("tampered", encoding="utf-8")

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    assert payload["ready"] is False
    assert any("view matrix mismatch" in item for item in payload["blocking_failures"])
    assert any("imports SHA-256 mismatch" in item for item in payload["blocking_failures"])


def test_staging_terminal_evidence_rejects_binding_tls_local_and_performance_reds(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["sections"]["public_tls"]["urls"]["business_api"] = "https://127.0.0.1"
    raw["sections"]["local_authority"]["shared_business_reads"] = 1
    raw["sections"]["performance"]["metrics"]["ui_event_loop_gap_p95_ms"] = 50.1
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit="c" * 40,
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["blocking_failures"]
    assert payload["ready"] is False
    assert "binding: commit does not match expected_commit" in failures
    assert any("public TLS URLs" in item for item in failures)
    assert any("shared_business_reads must equal zero" in item for item in failures)
    assert any("ui_event_loop_gap_p95_ms exceeds 50 ms" in item for item in failures)


def test_staging_performance_rejects_speed_only_production_scale(tmp_path: Path) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["sections"]["performance"]["scale_runs"] = {
        "production": {
            "active_source_rows": 24_295,
            "active_source_rows_by_source": {
                "speed_lark": 24_295,
                "ramp": 0,
                "payment_lark": 0,
            },
            "existing_split_rows": 35_190,
            "golden_fixture_rows": 4,
            "golden_fixture_excluded": False,
            "golden_fixture_cleanup_verified": False,
        }
    }
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["performance"]["blocking_failures"]
    assert payload["ready"] is False
    assert "production active_source_rows must equal 30685" in failures
    assert "production existing split inventory must bind a derived count and SHA-256" in failures
    assert (
        "production source counts do not match the authoritative three-source baseline" in failures
    )
    assert "production Golden fixture rows were not excluded and cleaned up" in failures


def test_staging_performance_enforces_final_cloud_latency_contract(tmp_path: Path) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    metrics = raw["sections"]["performance"]["metrics"]
    metrics.update(
        {
            "hot_view_p95_ms": 301,
            "cold_view_p95_ms": 1_501,
            "cell_pending_max_ms": 51,
            "cell_confirm_p95_ms": 401,
            "cell_confirm_max_ms": 801,
            "current_repaint_p95_ms": 501,
            "current_repaint_max_ms": 1_001,
            "propagation_normal_p95_ms": 801,
            "propagation_normal_max_ms": 1_501,
            "propagation_weak_p95_ms": 801,
            "propagation_weak_max_ms": 1_501,
            "incremental_recalc_p95_ms": 501,
            "incremental_recalc_max_ms": 1_001,
        }
    )
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["performance"]["blocking_failures"]
    for expected in (
        "hot_view_p95_ms exceeds 300 ms",
        "cold_view_p95_ms exceeds 1500 ms",
        "cell_pending_max_ms exceeds 50 ms",
        "cell_confirm_p95_ms exceeds 400 ms",
        "cell_confirm_max_ms exceeds 800 ms",
        "current_repaint_p95_ms exceeds 500 ms",
        "current_repaint_max_ms exceeds 1000 ms",
        "propagation_normal_p95_ms exceeds 800 ms",
        "propagation_normal_max_ms exceeds 1500 ms",
        "propagation_weak_p95_ms exceeds 800 ms",
        "propagation_weak_max_ms exceeds 1500 ms",
        "incremental_recalc_p95_ms exceeds 500 ms",
        "incremental_recalc_max_ms exceeds 1000 ms",
    ):
        assert any(expected in failure for failure in failures)


def test_staging_performance_requires_projection_binding_and_no_recompute(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["sections"]["performance"]["projection_contract"] = {
        "immutable_output": False,
        "input_revision_hash_bound": False,
        "master_data_revision_bound": False,
        "rules_version_bound": False,
        "fingerprints": {
            "input": "not-a-sha",
            "master_data": "",
            "rules": "",
            "output": "",
        },
        "fingerprint_idempotent_reuse": False,
        "stale_job_protection": False,
        "no_recompute_triggers": {
            "startup": False,
            "login": False,
            "view_navigation": False,
            "sort": False,
            "filter": False,
            "unrelated_edit": False,
        },
    }
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["performance"]["blocking_failures"]
    for field in (
        "immutable_output",
        "input_revision_hash_bound",
        "master_data_revision_bound",
        "rules_version_bound",
        "fingerprint_idempotent_reuse",
        "stale_job_protection",
    ):
        assert f"projection_contract {field} is not true" in failures
    for field in ("input", "master_data", "rules", "output"):
        assert f"projection_contract fingerprint {field} is not a SHA-256" in failures
    for trigger in ("startup", "login", "view_navigation", "sort", "filter", "unrelated_edit"):
        assert f"projection_contract no-recompute {trigger} is not true" in failures


def test_staging_performance_requires_source_reconciliation_fixture_identities_and_events(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    performance = raw["sections"]["performance"]
    performance["scale_runs"] = {
        "production": {
            "source_input_rows": 24_295,
            "source_reconciliation": {
                "speed_lark": {
                    "local_count": 24_295,
                    "staging_count": 24_294,
                    "local_record_key_sha256": "1" * 64,
                    "staging_record_key_sha256": "2" * 64,
                    "local_business_content_sha256": "3" * 64,
                    "staging_business_content_sha256": "4" * 64,
                    "match": False,
                }
            },
            "golden_fixture_records": [
                {
                    "source_key": "ramp",
                    "record_key": "fixture-1",
                    "identity_sha256": "invalid",
                    "excluded": False,
                    "cleanup_verified": False,
                }
            ],
        }
    }
    performance["projection_contract"]["no_recompute_events"] = {
        trigger: {
            "observed_events": 0,
            "full_recompute_jobs": 1,
            "evidence_sha256": "invalid",
        }
        for trigger in ("startup", "login", "view_navigation", "sort", "filter", "unrelated_edit")
    }
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["performance"]["blocking_failures"]
    assert "production source_input_rows must equal 30685" in failures
    assert "production source reconciliation matrix mismatch" in failures
    assert "production source speed_lark local/staging count or hash does not match" in failures
    assert "production Golden fixture identities must match the four diagnosed records" in failures
    assert "production Golden fixture ramp/fixture-1 was not excluded and cleaned up" in failures
    assert "production current-run Golden fixture sources were not cleaned" in failures
    for trigger in ("startup", "login", "view_navigation", "sort", "filter", "unrelated_edit"):
        assert f"projection_contract no-recompute {trigger} has no observed events" in failures
        assert f"projection_contract no-recompute {trigger} started a full recompute" in failures
        assert (
            f"projection_contract no-recompute {trigger} evidence_sha256 is not a SHA-256"
            in failures
        )


def test_staging_performance_rejects_scale_runtime_and_projection_parity_reds(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    mismatch = {
        "rows": {"expected": 45_678, "actual": 45_677, "match": False},
        "amounts": {"expected": "1" * 64, "actual": "2" * 64, "match": False},
        "recognition": {"expected": "3" * 64, "actual": "4" * 64, "match": False},
        "revision": {"expected": 20, "actual": 19, "match": False},
        "content_hash": {"expected": "5" * 64, "actual": "6" * 64, "match": False},
    }
    raw["sections"]["performance"]["scale_runs"] = {
        "production": {
            "active_source_rows": 30_685,
            "active_source_rows_by_source": {
                "speed_lark": 24_295,
                "ramp": 3_620,
                "payment_lark": 2_770,
            },
            "existing_split_rows": 44_321,
            "existing_split_sha256": "f" * 64,
            "golden_fixture_rows": 4,
            "golden_fixture_excluded": True,
            "golden_fixture_cleanup_verified": True,
            "elapsed_ms": 30_001,
            "parity": mismatch,
        },
        "synthetic_2x": {
            "active_source_rows": 61_370,
            "active_source_rows_by_source": {
                "speed_lark": 48_590,
                "ramp": 7_239,
                "payment_lark": 5_540,
            },
            "existing_split_rows": 88_642,
            "existing_split_sha256": "e" * 64,
            "elapsed_ms": 60_001,
            "near_linear": False,
            "parity": mismatch,
        },
    }
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["performance"]["blocking_failures"]
    assert "production elapsed_ms exceeds 30000 ms: 30001" in failures
    assert "synthetic_2x elapsed_ms exceeds 60000 ms: 60001" in failures
    assert "synthetic_2x source counts do not equal twice the production baseline" in failures
    assert "synthetic_2x measured_runs_ms must contain exactly three finite runs" in failures
    for dataset in ("production", "synthetic_2x"):
        for field in ("rows", "amounts", "recognition", "revision", "content_hash"):
            assert f"{dataset} parity {field} does not match" in failures


def test_staging_performance_requires_warmed_three_run_near_linear_contract(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    performance = raw["sections"]["performance"]
    performance["benchmark_environment"] = {
        "cpu_quota_cores": 8,
        "visible_cpu_cores": 8,
        "memory_limit_bytes": 16 * 1024**3,
        "runtime_identity": "",
        "evidence_sha256": "invalid",
        "production_environment_sha256": "1" * 64,
        "synthetic_2x_environment_sha256": "2" * 64,
        "same_commit": False,
        "same_database_config": False,
    }
    production = performance["scale_runs"]["production"]
    production.update({"warmup_runs": 0, "measured_runs_ms": [10_000, 15_000]})
    synthetic = performance["scale_runs"]["synthetic_2x"]
    synthetic.update(
        {
            "warmup_runs": 2,
            "measured_runs_ms": [30_000, 37_500, 60_001],
            "real_distribution_preserved": False,
            "independent_primary_keys": False,
            "duplicate_key_cache_advantage": True,
        }
    )
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["performance"]["blocking_failures"]
    assert "benchmark environment effective limits must be 4 cores and 4 GiB" in failures
    assert "benchmark environment runtime identity is not SHA-bound" in failures
    assert "benchmark production and synthetic_2x environments do not match" in failures
    assert "benchmark environment must use the same H and database config" in failures
    assert "production warmup_runs must equal 1" in failures
    assert "production measured_runs_ms must contain exactly three finite runs" in failures
    assert "synthetic_2x warmup_runs must equal 1" in failures
    assert "synthetic_2x measured run exceeds 60000 ms: 60001" in failures
    assert (
        "synthetic_2x did not preserve the real source/field/project/cost-code distribution"
        in failures
    )
    assert "synthetic_2x primary keys are not independently generated" in failures
    assert "synthetic_2x used a duplicate-key cache advantage" in failures
    assert "synthetic_2x median ratio exceeds release hard maximum 2.5: 2.5" not in failures


def test_staging_performance_single_hard_run_is_red_with_green_ratio(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    production = raw["sections"]["performance"]["scale_runs"]["production"]
    production.update(
        {
            "measured_runs_ms": [21_710, 26_791, 24_348],
            "elapsed_ms": 24_348,
            "median_ms": 24_348,
        }
    )
    synthetic = raw["sections"]["performance"]["scale_runs"]["synthetic_2x"]
    synthetic.update(
        {
            "measured_runs_ms": [70_383, 52_274, 41_190],
            "elapsed_ms": 52_274,
            "median_ms": 52_274,
            "median_ratio": 52_274 / 24_348,
            "median_ratio_exact": "52274/24348",
            "target_ratio_met": True,
            "near_linear": True,
        }
    )
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_performance_evidence(
        _performance_machine_evidence(tmp_path, manifest, binding),
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    summary = payload["performance_summary"]
    assert payload["ready"] is False
    assert summary["ratio_status"] == "green"
    assert summary["status"] == "red"
    assert summary["release_allowed"] is False
    assert (
        "synthetic_2x measured run exceeds 60000 ms: 70383"
        in (summary["release_blocking_failures"])
    )


def test_staging_performance_rejects_unconstrained_runtime_self_declaration(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["sections"]["performance"]["benchmark_environment"] = {
        "cpu_cores": 4,
        "memory_gb": 4,
        "cpu_quota_cores": 0,
        "visible_cpu_cores": 4,
        "memory_limit_bytes": 0,
        "runtime_identity": "docker:unconstrained",
        "evidence_sha256": "5" * 64,
        "production_environment_sha256": "6" * 64,
        "synthetic_2x_environment_sha256": "6" * 64,
        "same_commit": True,
        "same_database_config": True,
    }
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["performance"]["blocking_failures"]
    assert "benchmark environment effective limits must be 4 cores and 4 GiB" in failures


def test_staging_performance_rejects_median_ratio_above_release_hard_maximum(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    synthetic = raw["sections"]["performance"]["scale_runs"]["synthetic_2x"]
    synthetic.update(
        {
            "measured_runs_ms": [37_000, 38_000, 39_000],
            "elapsed_ms": 38_000,
            "median_ms": 38_000,
            "median_ratio": 38_000 / 15_000,
            "median_ratio_exact": "38000/15000",
            "target_ratio_met": False,
            "near_linear": False,
        }
    )
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["performance"]["blocking_failures"]
    assert any(
        failure.startswith("synthetic_2x median ratio exceeds release hard maximum 2.5: 2.533")
        for failure in failures
    )


def test_staging_performance_reports_amber_exact_ratio_without_rounding(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    synthetic = raw["sections"]["performance"]["scale_runs"]["synthetic_2x"]
    synthetic.update(
        {
            "measured_runs_ms": [34_000, 34_501, 35_000],
            "elapsed_ms": 34_501,
            "median_ms": 34_501,
            "median_ratio": 34_501 / 15_000,
            "median_ratio_exact": "34501/15000",
            "target_ratio_met": False,
            "near_linear": True,
        }
    )
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_performance_evidence(
        _performance_machine_evidence(tmp_path, manifest, binding),
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    assert payload["ready"] is True
    assert payload["performance_summary"] == {
        "status": "amber",
        "ratio_status": "amber",
        "release_allowed": True,
        "production_median_ms": 15_000,
        "synthetic_2x_median_ms": 34_501,
        "median_ratio": 34_501 / 15_000,
        "median_ratio_exact": "34501/15000",
        "production_measured_runs_ms": [14_000, 15_000, 16_000],
        "synthetic_2x_measured_runs_ms": [34_000, 34_501, 35_000],
        "release_blocking_failures": [],
        "warnings": [
            "synthetic_2x median ratio exceeds target 2.2 but remains within "
            "release hard maximum 2.5",
            "synthetic_2x median exceeds target 30000 ms",
        ],
    }
    terminal = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )
    terminal_summary = terminal["section_status"]["performance"]["performance_summary"]
    assert terminal["ready"] is True
    assert terminal_summary["status"] == "amber"
    assert terminal_summary["release_allowed"] is True
    assert terminal_summary["median_ratio_exact"] == "34501/15000"


def test_staging_performance_amber_is_not_releasable_when_parity_is_red(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    synthetic = raw["sections"]["performance"]["scale_runs"]["synthetic_2x"]
    synthetic.update(
        {
            "measured_runs_ms": [34_000, 34_501, 35_000],
            "elapsed_ms": 34_501,
            "median_ms": 34_501,
            "median_ratio": 34_501 / 15_000,
            "median_ratio_exact": "34501/15000",
            "target_ratio_met": False,
            "near_linear": True,
        }
    )
    synthetic["parity"]["content_hash"]["match"] = False
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_performance_evidence(
        _performance_machine_evidence(tmp_path, manifest, binding),
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    summary = payload["performance_summary"]
    assert payload["ready"] is False
    assert summary["ratio_status"] == "amber"
    assert summary["status"] == "red"
    assert summary["release_allowed"] is False
    assert summary["median_ratio_exact"] == "34501/15000"
    assert summary["warnings"] == [
        "synthetic_2x median ratio exceeds target 2.2 but remains within release hard maximum 2.5",
        "synthetic_2x median exceeds target 30000 ms",
    ]
    assert (
        "synthetic_2x parity content_hash does not match" in (summary["release_blocking_failures"])
    )
    terminal = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )
    terminal_summary = terminal["section_status"]["performance"]["performance_summary"]
    assert terminal["ready"] is False
    assert terminal_summary["ratio_status"] == "amber"
    assert terminal_summary["status"] == "red"
    assert terminal_summary["release_allowed"] is False
    assert (
        "synthetic_2x parity content_hash does not match"
        in (terminal_summary["release_blocking_failures"])
    )


def test_staging_performance_ratio_boundaries_remain_releasable_with_target_warning(
    tmp_path: Path,
) -> None:
    for median, expected_ratio_status in ((33_000, "green"), (37_500, "amber")):
        case_dir = tmp_path / str(median)
        case_dir.mkdir()
        manifest, binding = _staging_manifest(case_dir)
        raw = json.loads(manifest.read_text(encoding="utf-8"))
        synthetic = raw["sections"]["performance"]["scale_runs"]["synthetic_2x"]
        synthetic.update(
            {
                "measured_runs_ms": [median - 1, median, median + 1],
                "elapsed_ms": median,
                "median_ms": median,
                "median_ratio": median / 15_000,
                "median_ratio_exact": f"{median}/15000",
                "target_ratio_met": median <= 33_000,
                "near_linear": True,
            }
        )
        manifest.write_text(json.dumps(raw), encoding="utf-8")

        payload = mod.collect_staging_performance_evidence(
            _performance_machine_evidence(case_dir, manifest, binding),
            expected_commit=binding["commit"],
            expected_tree=binding["tree"],
            expected_source_archive_sha256=binding["source_archive_sha256"],
        )

        assert payload["ready"] is True
        assert payload["performance_summary"]["status"] == "amber"
        assert payload["performance_summary"]["ratio_status"] == expected_ratio_status
        assert payload["performance_summary"]["median_ratio_exact"] == (f"{median}/15000")


@pytest.mark.parametrize(
    ("synthetic_median", "expected_status", "expected_release_allowed"),
    [
        (2_200_000_000_000_000_000, "green", True),
        (2_200_000_000_000_000_001, "amber", True),
        (2_500_000_000_000_000_000, "amber", True),
        (2_500_000_000_000_000_001, "red", False),
    ],
)
def test_performance_summary_uses_exact_ratio_at_float_precision_boundaries(
    synthetic_median: int,
    expected_status: str,
    expected_release_allowed: bool,
) -> None:
    production_median = 1_000_000_000_000_000_000
    section = {
        "scale_runs": {
            "production": {
                "measured_runs_ms": [
                    production_median - 1,
                    production_median,
                    production_median + 1,
                ]
            },
            "synthetic_2x": {
                "measured_runs_ms": [
                    synthetic_median - 1,
                    synthetic_median,
                    synthetic_median + 1,
                ]
            },
        }
    }

    summary = mod._performance_ratio_summary(section)

    assert summary["median_ratio"] == synthetic_median / production_median
    assert summary["median_ratio_exact"] == f"{synthetic_median}/{production_median}"
    assert summary["ratio_status"] == expected_status
    assert summary["status"] == ("red" if expected_status == "red" else "amber")
    assert summary["release_allowed"] is expected_release_allowed


def test_performance_summary_is_red_with_blocking_failures() -> None:
    production_median = 1_000_000_000_000_000_000
    synthetic_median = 2_200_000_000_000_000_001
    section = {
        "scale_runs": {
            "production": {
                "measured_runs_ms": [production_median] * 3,
            },
            "synthetic_2x": {
                "measured_runs_ms": [synthetic_median] * 3,
            },
        }
    }

    summary = mod._performance_ratio_summary(
        section,
        blocking_failures=["parity failed"],
    )

    assert summary["ratio_status"] == "amber"
    assert summary["status"] == "red"
    assert summary["release_allowed"] is False
    assert summary["release_blocking_failures"] == ["parity failed"]


def test_performance_summary_is_amber_when_absolute_targets_are_missed() -> None:
    section = {
        "scale_runs": {
            "production": {"measured_runs_ms": [19_000, 20_000, 21_000]},
            "synthetic_2x": {"measured_runs_ms": [39_000, 40_000, 41_000]},
        }
    }

    summary = mod._performance_ratio_summary(section)

    assert summary["ratio_status"] == "green"
    assert summary["status"] == "amber"
    assert summary["release_allowed"] is True
    assert summary["warnings"] == [
        "production median exceeds target 15000 ms",
        "synthetic_2x median exceeds target 30000 ms",
    ]


def test_staging_performance_rejects_declared_ratio_and_elapsed_gaming(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    production = raw["sections"]["performance"]["scale_runs"]["production"]
    production["elapsed_ms"] = 29_999
    synthetic = raw["sections"]["performance"]["scale_runs"]["synthetic_2x"]
    synthetic.update(
        {
            "measured_runs_ms": [37_499, 37_501, 37_502],
            "elapsed_ms": 37_501,
            "median_ms": 37_501,
            "median_ratio": 2.5,
            "median_ratio_exact": "37500/15000",
            "target_ratio_met": False,
            "near_linear": True,
        }
    )
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_performance_evidence(
        _performance_machine_evidence(tmp_path, manifest, binding),
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    assert payload["ready"] is False
    assert "production elapsed_ms must equal the measured median" in payload["blocking_failures"]
    assert (
        "synthetic_2x median_ratio_exact does not match measured runs"
        in payload["blocking_failures"]
    )
    assert "synthetic_2x median_ratio does not match measured runs" in payload["blocking_failures"]
    assert any(
        failure.startswith("synthetic_2x median ratio exceeds release hard maximum 2.5:")
        for failure in payload["blocking_failures"]
    )
    assert payload["performance_summary"]["median_ratio_exact"] == "37501/15000"


def test_staging_performance_does_not_conflate_existing_splits_with_rebuilt_projection(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    scale_runs = raw["sections"]["performance"]["scale_runs"]
    scale_runs["production"]["actual_projection_rows"] = 50_001
    scale_runs["production"]["parity"] = _valid_projection_parity(50_001, revision=20)
    scale_runs["synthetic_2x"]["actual_projection_rows"] = 99_777
    scale_runs["synthetic_2x"]["parity"] = _valid_projection_parity(99_777, revision=21)
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["performance"]["blocking_failures"]
    assert not any("actual_projection_rows" in failure for failure in failures)


def test_staging_performance_binds_runtime_derived_split_count_and_hash(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    scale_runs = raw["sections"]["performance"]["scale_runs"]
    scale_runs["production"]["existing_split_rows"] = 50_123
    scale_runs["production"]["existing_split_sha256"] = "1" * 64
    scale_runs["synthetic_2x"]["existing_split_rows"] = 100_246
    scale_runs["synthetic_2x"]["existing_split_sha256"] = "2" * 64
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["performance"]["blocking_failures"]
    assert payload["ready"] is True
    assert not any("existing split inventory" in failure for failure in failures)


def test_staging_performance_requires_query_plans_and_set_based_projection_write(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    invalid_plan = {
        "explain_analyze_buffers": False,
        "n_plus_one_free": False,
        "unreasonable_full_scan_free": False,
        "predicate_index_verified": False,
        "plan_sha256": "invalid",
    }
    raw["sections"]["performance"]["query_plans"] = {
        dataset: {
            "views": [
                {"view_key": "flow", **invalid_plan},
            ],
            "mutation": invalid_plan,
            "sse": invalid_plan,
            "job": invalid_plan,
        }
        for dataset in ("production", "synthetic_2x")
    }
    raw["sections"]["performance"]["projection_write"] = {
        "method": "executemany",
        "row_by_row_executemany": True,
        "evidence_sha256": "invalid",
    }
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["performance"]["blocking_failures"]
    for dataset in ("production", "synthetic_2x"):
        assert f"{dataset} query-plan view matrix mismatch" in failures
        for category in ("mutation", "sse", "job"):
            assert f"{dataset} {category} query plan is not acceptable" in failures
    assert "projection_write method must be copy or set_based" in failures
    assert "projection_write row_by_row_executemany must be false" in failures
    assert "projection_write evidence_sha256 is not a SHA-256" in failures


def test_query_plan_sampler_executes_every_current_read_path_once_and_sql_categories() -> None:
    class Runner:
        def __init__(self) -> None:
            self.records: list[dict] = []
            self.statements: list[str] = []

        def __call__(self, sql: str, params: tuple = ()) -> list[dict]:
            self.statements.append(sql)
            self.records.append(
                mod._query_plan_record(
                    sql,
                    params,
                    {
                        "Plan": {
                            "Node Type": "Index Scan",
                            "Index Name": "idx_phase9_fixture",
                            "Actual Rows": 1,
                        }
                    },
                )
            )
            return []

        def explain_only(self, sql: str, params: tuple = ()) -> None:
            self.__call__(sql, params)

    class Provider:
        def __init__(self, runner: Runner) -> None:
            self.runner = runner
            self.calls: list[str] = []

        def _call(self, view_key: str) -> dict:
            self.calls.append(view_key)
            self.runner(
                f"select id from cloud_{view_key} where org_id=%s and id=%s",
                ("local", "row-1"),
            )
            return {}

        def __getattr__(self, name: str):
            if name == "analysis_projection":
                return lambda **kwargs: self._call(kwargs["view_key"])
            aliases = {
                "off_process_costs": "off_process_cost",
                "flow_projection": "flow",
            }
            return lambda **_kwargs: self._call(aliases.get(name, name))

    runner = Runner()
    provider = Provider(runner)

    payload = mod.sample_staging_query_plans(
        provider,
        runner,
        project_ids=("project-1",),
    )

    expected_views = {
        "flow", "cost_code", "fee_category", "metrics", "supplier", "cost_code_dict",
        "project_budget", "contract_ledger", "payment", "cost_report", "project_info",
        "cost_summary", "off_process_cost",
    }
    assert mod.EXPECTED_STAGING_VIEW_KEYS == expected_views
    assert set(provider.calls) == expected_views
    assert len(provider.calls) == len(expected_views) == 13
    assert len(set(provider.calls)) == len(provider.calls)
    assert set(row["view_key"] for row in payload["views"]) == (mod.EXPECTED_STAGING_VIEW_KEYS)
    for category in ("mutation", "sse", "job"):
        assert payload[category]["statement_count"] == 1
        assert payload[category]["explain_analyze_buffers"] is True
    assert all(sql.lstrip().lower().startswith("select") for sql in runner.statements)
    assert "for update skip locked" in runner.statements[-1].lower()


def test_query_plan_contract_rejects_unbound_statement_evidence() -> None:
    assert (
        mod._query_plan_is_acceptable(
            {
                "explain_analyze_buffers": True,
                "n_plus_one_free": True,
                "unreasonable_full_scan_free": True,
                "predicate_index_verified": True,
                "plan_sha256": "a" * 64,
            }
        )
        is False
    )


def test_query_plan_collector_uses_bound_business_identity_and_rolls_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Cursor:
        def __init__(self, *, one=None, many=None) -> None:
            self._one = one
            self._many = many or []

        def fetchone(self):
            return self._one

        def fetchall(self):
            return self._many

    class Connection:
        def __init__(self) -> None:
            self.statements: list[str] = []
            self.rolled_back = False
            self.closed = False

        def execute(self, sql: str, _params: tuple = ()) -> Cursor:
            normalized = " ".join(sql.split()).lower()
            self.statements.append(normalized)
            if "select current_database()" in normalized:
                return Cursor(one={"database_name": "costflow_staging"})
            if "from cloud_project_master project" in normalized:
                return Cursor(many=[{"project_id": "project-1"}])
            if normalized.startswith("explain (analyze, buffers, format json)"):
                return Cursor(
                    one={
                        "QUERY PLAN": [
                            {
                                "Plan": {
                                    "Node Type": "Index Scan",
                                    "Index Name": "idx_phase9_fixture",
                                    "Actual Rows": 1,
                                }
                            }
                        ]
                    }
                )
            return Cursor(many=[])

        def rollback(self) -> None:
            self.rolled_back = True

        def close(self) -> None:
            self.closed = True

    class Provider:
        def __init__(self, _dsn: str, *, query_runner, **_kwargs) -> None:
            self.runner = query_runner

        def _call(self, view_key: str) -> dict:
            self.runner(
                f"select id from cloud_{view_key} where org_id=%s and id=%s",
                ("local", "row-1"),
            )
            return {}

        def __getattr__(self, name: str):
            if name == "analysis_projection":
                return lambda **kwargs: self._call(kwargs["view_key"])
            aliases = {
                "off_process_costs": "off_process_cost",
                "flow_projection": "flow",
            }
            return lambda **_kwargs: self._call(aliases.get(name, name))

    import business_api.postgres_read_models as read_models

    monkeypatch.setattr(read_models, "PostgresReadModelProvider", Provider)
    monkeypatch.setenv(
        "PHASE9_QUERY_PLAN_TEST_DSN",
        "postgresql://fixture:secret@127.0.0.1/costflow_staging",
    )
    binding = _source_performance_binding()
    business_evidence = {
        "scenario": {"path": "scenario.json", "bytes": 1, "sha256": "6" * 64},
        "gate": {"path": "gate.json", "bytes": 1, "sha256": "7" * 64},
        "producer_inputs": {},
    }
    monkeypatch.setattr(
        mod,
        "load_business_performance_binding",
        lambda _scenario, _gate: {
            "binding": binding,
            "business_evidence": business_evidence,
            "host_validation": {"producer_files": {}},
        },
    )
    connection = Connection()
    captured: list[str] = []

    def connection_factory(dsn: str) -> Connection:
        captured.append(dsn)
        return connection

    def git_output(command: list[str]) -> str:
        if command[-1] == "HEAD":
            return binding["commit"] + "\n"
        if command[-1] == "HEAD^{tree}":
            return binding["tree"] + "\n"
        if command[1:3] == ["status", "--porcelain"]:
            return ""
        raise AssertionError(f"unexpected git command: {command}")

    payload = mod.collect_staging_query_plan_evidence(
        dataset="production",
        dsn_env="PHASE9_QUERY_PLAN_TEST_DSN",
        business_scenario=tmp_path / "scenario.json",
        business_gate=tmp_path / "gate.json",
        connection_factory=connection_factory,
        git_output=git_output,
    )

    assert captured == ["postgresql://fixture:secret@127.0.0.1/costflow_staging"]
    assert payload["ready"] is True
    assert payload["release_version"] == "2.2.2"
    assert payload["binding"] == binding
    assert payload["business_evidence"] == business_evidence
    assert payload["target"] == {
        "database": "costflow_staging",
        "dsn_env": "PHASE9_QUERY_PLAN_TEST_DSN",
        "rollback_verified": True,
        "production_mutation": False,
    }
    assert connection.rolled_back is True
    assert connection.closed is True
    project_sample = next(
        sql for sql in connection.statements if "from cloud_project_master project" in sql
    )
    assert "join business_flow_projection_leaf_rows leaf" in project_sample
    assert "leaf.is_leaf=true" in project_sample
    assert "order by count(*) desc,project.project_id limit 1" in project_sample
    assert "limit 250" not in project_sample
    assert not any(
        sql.startswith(("insert ", "update ", "delete ", "truncate ", "drop "))
        for sql in connection.statements
    )
    sse_plans = [
        sql for sql in connection.statements if "from business_change_events events" in sql
    ]
    assert len(sse_plans) == 1
    assert sse_plans[0].count("left join business_mutations mutation") == 1
    assert "mutation.audit_id=events.audit_id" in sse_plans[0]


def test_query_plan_collector_rejects_dirty_checkout_before_connect(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv(
        "PHASE9_QUERY_PLAN_TEST_DSN",
        "postgresql://fixture:secret@127.0.0.1/costflow_staging",
    )
    binding = _source_performance_binding()
    monkeypatch.setattr(
        mod,
        "load_business_performance_binding",
        lambda _scenario, _gate: {
            "binding": binding,
            "business_evidence": {},
            "host_validation": {},
        },
    )

    def git_output(command: list[str]) -> str:
        if command[-1] == "HEAD":
            return binding["commit"] + "\n"
        if command[-1] == "HEAD^{tree}":
            return binding["tree"] + "\n"
        if command[1:3] == ["status", "--porcelain"]:
            return " M scripts/phase9_acceptance_evidence.py\n"
        raise AssertionError(f"unexpected git command: {command}")

    def forbidden_connection(_dsn: str):
        raise AssertionError("must reject a dirty checkout before connecting")

    with pytest.raises(ValueError, match="source checkout is not clean"):
        mod.collect_staging_query_plan_evidence(
            dataset="production",
            dsn_env="PHASE9_QUERY_PLAN_TEST_DSN",
            business_scenario=tmp_path / "scenario.json",
            business_gate=tmp_path / "gate.json",
            connection_factory=forbidden_connection,
            git_output=git_output,
        )


def test_query_plan_collector_rejects_non_staging_dsn_before_connect(
    monkeypatch,
) -> None:
    monkeypatch.setenv(
        "PHASE9_QUERY_PLAN_TEST_DSN",
        "postgresql://fixture:secret@127.0.0.1/postgres",
    )

    def forbidden_connection(_dsn: str):
        raise AssertionError("must reject the database identity before connecting")

    try:
        mod.collect_staging_query_plan_evidence(
            dataset="production",
            dsn_env="PHASE9_QUERY_PLAN_TEST_DSN",
            business_scenario=Path("scenario.json"),
            business_gate=Path("gate.json"),
            connection_factory=forbidden_connection,
        )
    except ValueError as exc:
        assert str(exc) == "query-plan sampler requires the exact costflow_staging database"
    else:  # pragma: no cover - fail-closed assertion
        raise AssertionError("non-staging DSN must be rejected")


def test_staging_terminal_evidence_rejects_placeholder_machine_evidence(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    placeholder = tmp_path / "views.json"
    placeholder.write_text(json.dumps({"section": "views"}), encoding="utf-8")
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["sections"]["views"]["artifacts"][0]["sha256"] = _sha256(placeholder)
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["views"]["blocking_failures"]
    assert payload["ready"] is False
    assert any("machine evidence schema" in item for item in failures)
    assert any("terminal_status" in item for item in failures)


def test_staging_terminal_evidence_rejects_machine_evidence_from_other_commit(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    wrong_binding = dict(binding)
    wrong_binding["commit"] = "c" * 40
    wrong = _artifact(tmp_path, "views", binding=wrong_binding)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["sections"]["views"]["artifacts"] = [wrong]
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["views"]["blocking_failures"]
    assert payload["ready"] is False
    assert "views machine evidence commit does not match staging binding" in failures


def test_restore_gate_rejects_legacy_full_platform_self_declaration(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    _replace_restore_outer(
        manifest,
        tmp_path,
        {
            "schema": mod.STAGING_MACHINE_EVIDENCE_SCHEMA,
            "evidence_type": "restore_parity",
            "release_version": "2.2.2",
            "binding": binding,
            "terminal_status": "passed",
            "ready": True,
            "summary": {
                "platform_roles_acl": True,
                "auth_storage_graphql_cron_net": True,
            },
        },
    )

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["restore_parity"]["blocking_failures"]
    assert payload["ready"] is False
    assert any("application restore contract" in item for item in failures)


def test_restore_gate_requires_expected_capture_artifact(tmp_path: Path) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    outer_path = tmp_path / "restore_parity.json"
    outer = json.loads(outer_path.read_text(encoding="utf-8"))
    del outer["restore_contract"]["expected_capture"]
    _replace_restore_outer(manifest, tmp_path, outer)

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["restore_parity"]["blocking_failures"]
    assert payload["ready"] is False
    assert any("expected capture artifact path is missing" in item for item in failures)


def test_restore_gate_requires_exact_expected_manifest_artifact(tmp_path: Path) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    outer_path = tmp_path / "restore_parity.json"
    outer = json.loads(outer_path.read_text(encoding="utf-8"))
    del outer["restore_contract"]["expected_manifest"]
    _replace_restore_outer(manifest, tmp_path, outer)

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["restore_parity"]["blocking_failures"]
    assert payload["ready"] is False
    assert any("expected manifest artifact path is missing" in item for item in failures)


def test_restore_gate_rejects_expected_capture_without_independent_readonly_binding(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    capture_path = tmp_path / "restore-expected-capture.json"
    capture = json.loads(capture_path.read_text(encoding="utf-8"))
    capture["production_database_identity"]["actual_sha256"] = "0" * 64
    capture["transaction"]["read_only"] = False
    capture["source"]["commit"] = "c" * 40
    _rewrite_restore_subartifact(manifest, tmp_path, "expected_capture", capture)

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["restore_parity"]["blocking_failures"]
    assert payload["ready"] is False
    assert any("expected capture production identity" in item for item in failures)
    assert any("expected capture transaction" in item for item in failures)
    assert any("expected capture source binding" in item for item in failures)


def test_restore_gate_rejects_capture_bound_to_different_dump_or_manifest(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    capture_path = tmp_path / "restore-expected-capture.json"
    capture = json.loads(capture_path.read_text(encoding="utf-8"))
    capture["dump"]["sha256"] = "e" * 64
    capture["expected_manifest"]["sha256"] = "f" * 64
    capture["binding"]["dump_sha256"] = "e" * 64
    capture["binding"]["expected_manifest_sha256"] = "f" * 64
    binding_contract = {key: value for key, value in capture["binding"].items() if key != "sha256"}
    capture["binding"]["sha256"] = _canonical_object_sha256(binding_contract)
    _rewrite_restore_subartifact(manifest, tmp_path, "expected_capture", capture)

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["restore_parity"]["blocking_failures"]
    assert payload["ready"] is False
    assert any("expected capture dump does not match" in item for item in failures)
    assert any("expected capture manifest does not match" in item for item in failures)


def test_restore_gate_rejects_mutable_image_unowned_container_restore_error_and_cleanup(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    local_path = tmp_path / "restore-local-run.json"
    local = json.loads(local_path.read_text(encoding="utf-8"))
    local["image"]["reference"] = "supabase/postgres:latest"
    local["container"]["ownership_verified"] = False
    local["container"]["host"] = "localhost"
    local["restore"]["returncode"] = 1
    local["restore"]["stderr_bytes"] = 12
    local["cleanup"] = {"status": "pending", "returncode": 1}
    _rewrite_restore_subartifact(manifest, tmp_path, "local_restore", local)

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["restore_parity"]["blocking_failures"]
    assert payload["ready"] is False
    assert any("immutable image" in item for item in failures)
    assert any("owned disposable container" in item for item in failures)
    assert any("pg_restore zero-error" in item for item in failures)
    assert any("cleanup" in item for item in failures)


def test_restore_gate_rechecks_business_verifier_v2_hash_parity(tmp_path: Path) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    business_path = tmp_path / "restore-business-verify.json"
    business = json.loads(business_path.read_text(encoding="utf-8"))
    business["status"] = "failed"
    business["business_tables"]["content_hashes_match"] = False
    business["failure_codes"] = ["business_table_content_mismatch"]
    business["summary"]["all_table_data_match"] = False
    _rewrite_restore_subartifact(
        manifest,
        tmp_path,
        "business_verify",
        business,
    )

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["restore_parity"]["blocking_failures"]
    assert payload["ready"] is False
    assert any("business verifier status" in item for item in failures)
    assert any("business table hash parity" in item for item in failures)


def test_restore_gate_binds_local_restore_persisted_verifier_artifact(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    local_path = tmp_path / "restore-local-run.json"
    local = json.loads(local_path.read_text(encoding="utf-8"))
    local["verification"]["artifact_sha256"] = "0" * 64
    _rewrite_restore_subartifact(manifest, tmp_path, "local_restore", local)

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["restore_parity"]["blocking_failures"]
    assert payload["ready"] is False
    assert any("passed application restore gate output" in item for item in failures)


def test_restore_gate_requires_local_and_combined_gate_source_binding(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    local_path = tmp_path / "restore-local-run.json"
    local = json.loads(local_path.read_text(encoding="utf-8"))
    local["binding"]["tree"] = "c" * 40
    _rewrite_restore_subartifact(manifest, tmp_path, "local_restore", local)
    gate_path = tmp_path / "restore-application-gate.json"
    gate = json.loads(gate_path.read_text(encoding="utf-8"))
    gate["binding"]["commit"] = "c" * 40
    _rewrite_restore_subartifact(manifest, tmp_path, "application_restore_gate", gate)

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["restore_parity"]["blocking_failures"]
    assert payload["ready"] is False
    assert any("local restore binding tree" in item for item in failures)
    assert any("application restore gate binding commit" in item for item in failures)


def test_restore_gate_requires_same_binding_and_migration_rollback_reapply(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    migration_path = tmp_path / "restore-migration-rollback-reapply.json"
    migration = json.loads(migration_path.read_text(encoding="utf-8"))
    migration["binding"]["commit"] = "c" * 40
    migration["rollback_succeeded"] = False
    _rewrite_restore_subartifact(
        manifest,
        tmp_path,
        "migration_rollback_reapply",
        migration,
    )

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["restore_parity"]["blocking_failures"]
    assert payload["ready"] is False
    assert any("migration rollback/reapply binding" in item for item in failures)
    assert any("migration rollback/reapply proof" in item for item in failures)


def test_restore_gate_requires_rollback_to_restore_pre_apply_state(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    migration_path = tmp_path / "restore-migration-rollback-reapply.json"
    migration = json.loads(migration_path.read_text(encoding="utf-8"))
    migration["contract_sha256"]["post_rollback"] = "e" * 64
    _rewrite_restore_subartifact(
        manifest,
        tmp_path,
        "migration_rollback_reapply",
        migration,
    )

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["restore_parity"]["blocking_failures"]
    assert payload["ready"] is False
    assert any("migration rollback/reapply proof" in item for item in failures)


def test_restore_gate_requires_bound_production_rollback(tmp_path: Path) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    rollback_path = tmp_path / "restore-production-rollback.json"
    rollback = json.loads(rollback_path.read_text(encoding="utf-8"))
    rollback["binding"]["tree"] = "c" * 40
    rollback["rollback_ready"] = False
    _rewrite_restore_subartifact(manifest, tmp_path, "production_rollback", rollback)

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["restore_parity"]["blocking_failures"]
    assert payload["ready"] is False
    assert any("production rollback binding" in item for item in failures)
    assert any("production rollback is not ready" in item for item in failures)


def test_restore_gate_requires_exact_production_rollback_producer_contract(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    rollback_path = tmp_path / "restore-production-rollback.json"
    rollback = json.loads(rollback_path.read_text(encoding="utf-8"))
    rollback["components"][0], rollback["components"][1] = (
        rollback["components"][1],
        rollback["components"][0],
    )
    rollback["components"][2]["bytes"] = 0
    rollback["production_identity_sha256"] = "not-a-sha256"
    rollback["verification"]["public_8443_reopen_verified"] = False
    _rewrite_restore_subartifact(manifest, tmp_path, "production_rollback", rollback)

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["restore_parity"]["blocking_failures"]
    assert payload["ready"] is False
    assert any("production rollback is not ready" in item for item in failures)


def test_restore_gate_binds_rollback_to_captured_production_identity(
    tmp_path: Path,
) -> None:
    manifest, binding = _staging_manifest(tmp_path)
    rollback_path = tmp_path / "restore-production-rollback.json"
    rollback = json.loads(rollback_path.read_text(encoding="utf-8"))
    rollback["production_identity_sha256"] = "e" * 64
    _rewrite_restore_subartifact(manifest, tmp_path, "production_rollback", rollback)

    payload = mod.collect_staging_terminal_evidence(
        manifest,
        expected_commit=binding["commit"],
        expected_tree=binding["tree"],
        expected_source_archive_sha256=binding["source_archive_sha256"],
    )

    failures = payload["section_status"]["restore_parity"]["blocking_failures"]
    assert payload["ready"] is False
    assert any("production identity" in item for item in failures)


def _source_performance_binding() -> dict[str, str]:
    return {
        "release_version": "2.2.2",
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": "C:/tmp/source.tar",
        "source_archive_sha256": "c" * 64,
        "migration_ledger_hash": "d" * 64,
        "canonical_snapshot_sha256": "e" * 64,
        "fixture_manifest_sha256": "f" * 64,
        "runtime_manifest_sha256": "1" * 64,
        "oracle_profile_hash": "2" * 64,
        "database_fingerprint": "3" * 64,
    }


def _source_performance_event_loop_contract() -> dict[str, object]:
    classes = {}
    for sample_class, stage in (
        ("cold_async_publication", "cold_publication"),
        ("direct_user_operation", "filter"),
        ("startup", "desktop_construct"),
        ("login", "authenticate_and_register"),
        ("main_interactive", "desktop_configure"),
    ):
        classes[sample_class] = {
            "sample_class": sample_class,
            "samples_ms": [1.0],
            "sample_stages": [stage],
            "sample_classes": [sample_class],
            "p95_ms": 1.0,
            "p99_ms": 1.0,
            "max_ms": 1.0,
            "max_sample_stage": stage,
            "max_sample_class": sample_class,
            "within_budget": True,
        }
    return {
        "schema": "costflow.phase7s.event_loop_contract.v1",
        "classes": classes,
        "within_budget": True,
    }


def _source_performance_descriptor(path: Path) -> dict[str, object]:
    return {
        "path": str(path.resolve()),
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
    }


def _source_performance_measurements() -> list[dict[str, object]]:
    basis = {
        "schema": "costflow.performance_resource_equivalence.v1",
        "resource_path": "view.authoritative_projection_load",
        "representative_id": "view:flow:enter",
        "member_operation_ids": ["view:flow:enter", "view:flow:refresh"],
        "shared_handler": "_execute_non_mutation_view_performance_operation",
        "applicability": "measured",
        "evidence": "test resource equivalence",
    }
    mapping = {
        "resource_path": "view.authoritative_projection_load",
        "measurement_source_operation_id": "view:flow:enter",
        "equivalence_basis": basis,
        "equivalence_basis_sha256": _canonical_object_sha256(basis),
        "executed": True,
    }
    rows: list[dict[str, object]] = []
    for dataset in ("production", "synthetic_2x"):
        for network in ("normal", "3mbps"):
            rows.append(
                {
                    "dataset": dataset,
                    "network": network,
                    "load_kind": "hot",
                    "feedback_ms": 20,
                    "progress_shown": False,
                    "stable_ms": 100,
                    "stable_p95_ms": 100,
                    "stable_max_ms": 100,
                    "event_loop_p95_gap_ms": 10,
                    "event_loop_max_gap_ms": 20,
                    "http_request_count": 1,
                    "http_bytes": 100,
                    "server_query_job_ms": 20,
                    "server_query_job_p95_ms": 20,
                    "server_query_job_max_ms": 20,
                    "affected_records": 1,
                    "affected_projections": 1,
                    "repaint_count": 1,
                    "local_business_writes": 0,
                    "triggered_full_table_read": False,
                    "triggered_full_rebuild": False,
                    "sync_engine": False,
                    "sync_queue": False,
                    "polling": False,
                    "ui_thread_io": False,
                    "atomic_snapshot": True,
                    "generation_id": "generation-1",
                    "cancellation_token": "cancel-1",
                    "revision_before": "1",
                    "revision_after": "1",
                    "content_hash_before": "4" * 64,
                    "content_hash_after": "4" * 64,
                    "second_client_visible_ms": 0,
                    "second_client_visible_p95_ms": 0,
                    "second_client_visible_max_ms": 0,
                    "incremental_projection_p95_ms": 0,
                    "incremental_projection_max_ms": 0,
                    "progress_interval_ms": 0,
                    "sample_count": 3,
                    "sample_indices": [1, 2, 3],
                    "samples": [{"sample_index": index} for index in (1, 2, 3)],
                    **mapping,
                    "cloud_path": {
                        "qt_entry": True,
                        "cloud_runtime": True,
                        "api_client": True,
                        "https": True,
                        "business_api": True,
                        "postgres_or_job": True,
                        "sse": True,
                        "verified_cache": True,
                        "atomic_repaint": True,
                    },
                }
            )
    return rows


def _source_performance_contract() -> dict[str, object]:
    return {
        "datasets": ["production", "synthetic_2x"],
        "networks": ["normal", "3mbps"],
        "feedback_or_progress_max_ms": 100,
        "event_loop_p95_gap_max_ms": 50,
        "event_loop_max_gap_max_ms": 150,
        "hot_stable_p95_max_ms": 1000,
        "cold_stable_p95_max_ms": 3000,
        "cold_stable_max_ms": 5000,
        "mutation_stable_p95_max_ms": 500,
        "mutation_stable_max_ms": 1000,
        "mutation_server_p95_max_ms": 400,
        "mutation_server_max_ms": 800,
        "incremental_projection_p95_max_ms": 500,
        "incremental_projection_max_ms": 1000,
        "second_client_visible_p95_max_ms": 800,
        "second_client_visible_max_ms": 1500,
        "long_task_progress_interval_max_ms": 500,
        "top_n": 20,
    }


def _source_performance_content_proof(multiplier: int) -> dict[str, object]:
    return {
        "active_source": {
            "row_count": 30_685 * multiplier,
            "partitions": {
                "payment_lark": 2_770 * multiplier,
                "ramp": 3_620 * multiplier,
                "speed_lark": 24_295 * multiplier,
            },
        },
        "canonical_split": {
            "joined_active_rows": 43_312 * multiplier,
            "canonical_sha256": "8" * 64,
        },
        "migration": {
            "generated_expression_sha256": "9" * 64,
            "index_definition_sha256": "a" * 64,
            "ledger_readback_sha256": "b" * 64,
            "schema_identity_count": 29,
            "schema_identity_sha256": "c" * 64,
        },
    }


def _source_performance_product_receipt(
    tmp_path: Path,
    *,
    binding: dict[str, str],
    business_evidence: dict[str, object],
) -> dict[str, object]:
    measurements = _source_performance_measurements()
    mapping = {
        key: measurements[0][key]
        for key in (
            "resource_path",
            "measurement_source_operation_id",
            "equivalence_basis",
            "equivalence_basis_sha256",
        )
    }
    inventory_path = tmp_path / "entry-inventory.json"
    inventory_path.write_text(
        json.dumps(
            {
                "schema": "costflow.product_behavior_entry_inventory.v1",
                "binding": {
                    "commit": binding["commit"],
                    "tree": binding["tree"],
                },
                "ready": True,
                "operations": [
                    {
                        "operation_id": "view:flow:enter",
                        "scenario_id": "view.flow.structure",
                    },
                    {
                        "operation_id": "view:flow:refresh",
                        "scenario_id": "view.flow.structure",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    source_asset = tmp_path / "CostFlow.py"
    source_asset.write_text("# exact source candidate\n", encoding="utf-8")
    fixture = tmp_path / "product-fixture.json"
    fixture.write_text('{"schema":"costflow.product_behavior_fixture.v1"}', encoding="utf-8")
    contract = _source_performance_contract()
    real_ui_driver = ROOT / "scripts" / "phase9_product_behavior_real_ui.py"
    driver_descriptor = _source_performance_descriptor(real_ui_driver)
    driver = {
        "kind": "tracked_costflow_source_runtime",
        "path": driver_descriptor["path"],
        "sha256": driver_descriptor["sha256"],
    }
    from scripts import phase9_product_behavior_runner as product_runner

    lifecycles = []
    for run_index in range(1, 13):
        proof = _source_performance_content_proof(1 if run_index <= 6 else 2)
        lifecycles.append(
            {
                "run_index": run_index,
                "working_database": f"costflow_semantic_task_run_{run_index:02d}",
                "expected_content_proof": proof,
                "content_proof_before": proof,
                "content_proof_after": proof,
                "release_database_fingerprint": binding["database_fingerprint"],
                "python_runtime": {
                    **product_runner.PORTABLE_PYTHON_IDENTITY,
                    "path": str(Path(product_runner.PORTABLE_PYTHON_IDENTITY["path"]).resolve()),
                    "business_worker_count": product_runner.BUSINESS_WORKER_COUNT,
                },
                "business_endpoint": product_runner.BUSINESS_ENDPOINT,
                "lifecycle_entered": True,
                "lifecycle_exited": True,
            }
        )
    return {
        "schema": "costflow.product_operation_performance.runner.v1",
        "runner_kind": "current",
        "runner_phase": "product_operation_performance",
        "evidence_type": "product_operation_performance",
        "release_version": "2.2.2",
        "release_binding": binding,
        "business_evidence": business_evidence,
        "source_asset": {
            "source_commit_binding": "BOUND",
            "usage": "SOURCE_OPERATION_PERFORMANCE",
            "commit": binding["commit"],
            "tree": binding["tree"],
            "executable": _source_performance_descriptor(source_asset),
        },
        "fixture": _source_performance_descriptor(fixture),
        "entry_inventory": {
            **_source_performance_descriptor(inventory_path),
            "binding": {
                "commit": binding["commit"],
                "tree": binding["tree"],
            },
        },
        "runtime_required_manifest": None,
        "harness": {
            "module": "scripts.phase9_product_behavior_real_ui",
            "path": driver_descriptor["path"],
            "bytes": driver_descriptor["bytes"],
            "sha256": driver_descriptor["sha256"],
            "cwd": str(ROOT),
            "command_sha256": "5" * 64,
            "exit_code": 0,
            "structured_real_ui": True,
        },
        "runtime_binding": binding,
        "driver": driver,
        "performance_contract": contract,
        "performance_contract_sha256": _canonical_object_sha256(contract),
        "performance_runtime_lifecycles": lifecycles,
        "entry_operations": [
            {
                "operation_id": "view:flow:enter",
                "scenario_id": "view.flow.structure",
                "status": "GREEN",
                "ui_entrypoint": "main_window.view.flow",
                "semantic_control_id": "view:flow:enter",
                "state": {"visible_record_ids": ["row-1"]},
                **mapping,
                "executed": True,
                "measurements": measurements,
            },
            {
                "operation_id": "view:flow:refresh",
                "scenario_id": "view.flow.structure",
                "status": "MAPPED",
                "state": {"mapping_only": True},
                **mapping,
                "executed": False,
                "measurements": [
                    {
                        "dataset": measurement["dataset"],
                        "network": measurement["network"],
                        **mapping,
                        "executed": False,
                        "source_measurement_sha256": _canonical_object_sha256(measurement),
                    }
                    for measurement in measurements
                ],
            },
        ],
        "entry_operation_summary": {
            "expected_count": 2,
            "observed_count": 2,
            "green_count": 1,
            "red_count": 0,
            "measured_source_count": 1,
            "mapped_count": 1,
            "not_performance_applicable_count": 0,
            "missing_ids": [],
            "slowest_top_n": [{"operation_id": "view:flow:enter", "stable_ms": 100.0}],
            "performance_target": "2.2.2_exact_h",
            "oracle_performance_usage": "REFERENCE_ONLY_NOT_MEASURED",
        },
        "performance_run_summary": {
            "run_count": 12,
            "mapped_operation_count": 2,
            "measured_resource_path_count": 1,
            "physical_measurement_count": 12,
        },
    }


def _source_performance_query_receipt(
    dataset: str,
    *,
    binding: dict[str, str],
    business_evidence: dict[str, object],
) -> dict[str, object]:
    plans = {
        "views": [
            _valid_query_plan(view_key=view_key)
            for view_key in sorted(mod.EXPECTED_STAGING_VIEW_KEYS)
        ],
        "mutation": _valid_query_plan(),
        "sse": _valid_query_plan(),
        "job": _valid_query_plan(),
    }
    return {
        "schema": mod.STAGING_QUERY_PLAN_SCHEMA,
        "release_version": "2.2.2",
        "dataset": dataset,
        "binding": binding,
        "business_evidence": business_evidence,
        "target": {
            "database": "costflow_staging",
            "dsn_env": "COSTFLOW_STAGING_PERFORMANCE_DSN",
            "rollback_verified": True,
            "production_mutation": False,
        },
        "query_plans": plans,
        "ready": True,
    }


def test_current_source_performance_fans_in_sha_bound_raw_receipts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    binding = _source_performance_binding()
    business_evidence = {
        "scenario": {"path": "scenario.json", "bytes": 1, "sha256": "6" * 64},
        "gate": {"path": "gate.json", "bytes": 1, "sha256": "7" * 64},
        "producer_inputs": {},
    }
    monkeypatch.setattr(
        mod,
        "load_business_performance_binding",
        lambda _scenario, _gate: {
            "binding": binding,
            "business_evidence": business_evidence,
            "host_validation": {"producer_files": {}},
        },
    )
    prepared_manifest = {
        "schema": "costflow.projection_performance.inputs.v1",
        "bytes": 123,
        "sha256": "8" * 64,
    }

    def projection_validator(payload, **_kwargs):
        return (
            []
            if payload.get("prepared_input_manifest") == prepared_manifest
            else ["prepared projection input manifest binding is incomplete"]
        )

    monkeypatch.setattr(mod, "validate_projection_performance_evidence", projection_validator)
    monkeypatch.setattr(
        mod,
        "validate_client_performance_evidence",
        lambda *_args, **_kwargs: [],
    )
    paths: dict[str, Path] = {}
    payloads = {
        "projection_server": {
            "binding": binding,
            "business_evidence": business_evidence,
            "prepared_input_manifest": dict(prepared_manifest),
        },
        "qt_client": {
            "binding": binding,
            "business_evidence": business_evidence,
            "ui_event_loop_gap": _source_performance_event_loop_contract(),
        },
        "query_plan_production": _source_performance_query_receipt(
            "production",
            binding=binding,
            business_evidence=business_evidence,
        ),
        "query_plan_synthetic_2x": _source_performance_query_receipt(
            "synthetic_2x",
            binding=binding,
            business_evidence=business_evidence,
        ),
        "product_operations": _source_performance_product_receipt(
            tmp_path,
            binding=binding,
            business_evidence=business_evidence,
        ),
    }
    for label, payload in payloads.items():
        path = tmp_path / f"{label}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        paths[label] = path

    result = mod.collect_current_source_performance_evidence(
        business_scenario=tmp_path / "scenario.json",
        business_gate=tmp_path / "gate.json",
        projection_server_evidence=paths["projection_server"],
        qt_client_evidence=paths["qt_client"],
        production_query_plan_evidence=paths["query_plan_production"],
        synthetic_2x_query_plan_evidence=paths["query_plan_synthetic_2x"],
        product_operation_evidence=paths["product_operations"],
    )

    assert result["schema"] == "costflow.current_source_performance.v1"
    assert result["evidence_type"] == "current_source_performance"
    assert result["binding"] == binding
    assert result["ready"] is True
    assert result["blocking_failures"] == []
    assert result["receipts"]["projection_server"]["sha256"] == _sha256(paths["projection_server"])
    assert (
        result["receipts"]["qt_client"]["event_loop_contract"]
        == (payloads["qt_client"]["ui_event_loop_gap"])
    )
    assert all(
        receipt["ready"] is True
        for receipt in (
            result["receipts"]["projection_server"],
            result["receipts"]["qt_client"],
            result["receipts"]["query_plans"]["production"],
            result["receipts"]["query_plans"]["synthetic_2x"],
            result["receipts"]["product_operations"],
        )
    )

    green_projection_sha = result["receipts"]["projection_server"]["sha256"]
    payloads["projection_server"]["prepared_input_manifest"]["sha256"] = "9" * 64
    paths["projection_server"].write_text(
        json.dumps(payloads["projection_server"]), encoding="utf-8"
    )
    manifest_red = mod.collect_current_source_performance_evidence(
        business_scenario=tmp_path / "scenario.json",
        business_gate=tmp_path / "gate.json",
        projection_server_evidence=paths["projection_server"],
        qt_client_evidence=paths["qt_client"],
        production_query_plan_evidence=paths["query_plan_production"],
        synthetic_2x_query_plan_evidence=paths["query_plan_synthetic_2x"],
        product_operation_evidence=paths["product_operations"],
    )
    assert manifest_red["ready"] is False
    assert _sha256(paths["projection_server"]) != green_projection_sha
    assert any(
        "prepared projection input manifest binding is incomplete" in failure
        for failure in manifest_red["blocking_failures"]
    )
    payloads["projection_server"]["prepared_input_manifest"] = dict(prepared_manifest)
    paths["projection_server"].write_text(
        json.dumps(payloads["projection_server"]), encoding="utf-8"
    )

    def invalid_projection_validator(*_args, **_kwargs):
        raise ValueError("malformed raw receipt")

    monkeypatch.setattr(
        mod,
        "validate_projection_performance_evidence",
        invalid_projection_validator,
    )
    red = mod.collect_current_source_performance_evidence(
        business_scenario=tmp_path / "scenario.json",
        business_gate=tmp_path / "gate.json",
        projection_server_evidence=paths["projection_server"],
        qt_client_evidence=paths["qt_client"],
        production_query_plan_evidence=paths["query_plan_production"],
        synthetic_2x_query_plan_evidence=paths["query_plan_synthetic_2x"],
        product_operation_evidence=paths["product_operations"],
    )
    assert red["ready"] is False
    assert any(
        "projection_server:receipt validator failed closed:ValueError" in item
        for item in red["blocking_failures"]
    )

    qt_payload = json.loads(paths["qt_client"].read_text(encoding="utf-8"))
    qt_payload["ui_event_loop_gap"]["classes"]["cold_async_publication"]["p99_ms"] = 999.0
    paths["qt_client"].write_text(json.dumps(qt_payload), encoding="utf-8")
    monkeypatch.setattr(
        mod,
        "validate_projection_performance_evidence",
        lambda *_args, **_kwargs: [],
    )
    drifted = mod.collect_current_source_performance_evidence(
        business_scenario=tmp_path / "scenario.json",
        business_gate=tmp_path / "gate.json",
        projection_server_evidence=paths["projection_server"],
        qt_client_evidence=paths["qt_client"],
        production_query_plan_evidence=paths["query_plan_production"],
        synthetic_2x_query_plan_evidence=paths["query_plan_synthetic_2x"],
        product_operation_evidence=paths["product_operations"],
    )
    assert drifted["ready"] is False
    assert any("qt_client:event-loop" in failure for failure in drifted["blocking_failures"])


def test_current_source_performance_rejects_query_and_product_matrix_gaps(
    tmp_path: Path,
) -> None:
    binding = _source_performance_binding()
    business_evidence = {
        "scenario": {"path": "scenario.json", "bytes": 1, "sha256": "6" * 64},
        "gate": {"path": "gate.json", "bytes": 1, "sha256": "7" * 64},
        "producer_inputs": {},
    }
    query = _source_performance_query_receipt(
        "production",
        binding=binding,
        business_evidence=business_evidence,
    )
    query["query_plans"]["views"].pop()
    query_failures = mod.validate_query_plan_performance_evidence(
        query,
        dataset="production",
        expected_binding=binding,
        expected_business_evidence=business_evidence,
    )
    assert "production query-plan view matrix mismatch" in query_failures

    product = _source_performance_product_receipt(
        tmp_path,
        binding=binding,
        business_evidence=business_evidence,
    )
    product["entry_operations"][0]["measurements"].pop()
    product_failures = mod.validate_product_operation_performance_evidence(
        product,
        expected_binding=binding,
        expected_business_evidence=business_evidence,
    )
    assert any("mapping/measurement invalid" in item for item in product_failures)

    product = _source_performance_product_receipt(
        tmp_path,
        binding=binding,
        business_evidence=business_evidence,
    )
    product["entry_operations"][1]["measurements"][0]["source_measurement_sha256"] = "0" * 64
    product_failures = mod.validate_product_operation_performance_evidence(
        product,
        expected_binding=binding,
        expected_business_evidence=business_evidence,
    )
    assert any("source measurement hash drifted" in item for item in product_failures)

    fixed_driver_product = _source_performance_product_receipt(
        tmp_path,
        binding=binding,
        business_evidence=business_evidence,
    )
    fixed_driver_product["harness"]["module"] = "caller.selected.harness"
    fixed_driver_failures = mod.validate_product_operation_performance_evidence(
        fixed_driver_product,
        expected_binding=binding,
        expected_business_evidence=business_evidence,
    )
    assert "PRODUCT real-UI harness proof is incomplete" in fixed_driver_failures


def test_product_performance_rejects_runtime_lifecycle_drift(
    tmp_path: Path,
) -> None:
    binding = _source_performance_binding()
    business_evidence = {
        "scenario": {"path": "scenario.json", "bytes": 1, "sha256": "6" * 64},
        "gate": {"path": "gate.json", "bytes": 1, "sha256": "7" * 64},
        "producer_inputs": {},
    }

    product = _source_performance_product_receipt(
        tmp_path,
        binding=binding,
        business_evidence=business_evidence,
    )
    product["performance_runtime_lifecycles"].pop()
    failures = mod.validate_product_operation_performance_evidence(
        product,
        expected_binding=binding,
        expected_business_evidence=business_evidence,
    )
    assert "PRODUCT Business runtime lifecycle count must equal 12" in failures

    for field, value in (
        ("run_index", 2),
        ("working_database", ""),
        ("content_proof_after", {}),
        ("release_database_fingerprint", "0" * 64),
        ("python_runtime", {}),
        ("business_endpoint", {}),
    ):
        product = _source_performance_product_receipt(
            tmp_path,
            binding=binding,
            business_evidence=business_evidence,
        )
        product["performance_runtime_lifecycles"][0][field] = value
        failures = mod.validate_product_operation_performance_evidence(
            product,
            expected_binding=binding,
            expected_business_evidence=business_evidence,
        )
        assert any(item.endswith(":1") and "Business runtime" in item for item in failures)

    product = _source_performance_product_receipt(
        tmp_path,
        binding=binding,
        business_evidence=business_evidence,
    )
    product["performance_runtime_lifecycles"][1]["working_database"] = (
        "costflow_semantic_other_run_02"
    )
    failures = mod.validate_product_operation_performance_evidence(
        product,
        expected_binding=binding,
        expected_business_evidence=business_evidence,
    )
    assert "PRODUCT Business runtime database identity invalid:2" in failures


def test_cli_current_source_performance_writes_only_a_new_artifact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "schema": mod.CURRENT_SOURCE_PERFORMANCE_SCHEMA,
        "evidence_type": "current_source_performance",
        "ready": True,
    }
    monkeypatch.setattr(
        mod,
        "collect_current_source_performance_evidence",
        lambda **_kwargs: payload,
    )
    out = tmp_path / "current-source-performance.json"
    argv = [
        "current-source-performance",
        "--business-scenario",
        str(tmp_path / "scenario.json"),
        "--business-gate",
        str(tmp_path / "gate.json"),
        "--projection-server-evidence",
        str(tmp_path / "projection.json"),
        "--qt-client-evidence",
        str(tmp_path / "qt.json"),
        "--production-query-plan-evidence",
        str(tmp_path / "production-query.json"),
        "--synthetic-2x-query-plan-evidence",
        str(tmp_path / "synthetic-query.json"),
        "--product-operation-evidence",
        str(tmp_path / "product.json"),
        "--json-out",
        str(out),
    ]

    assert mod.main(argv) == 0
    assert json.loads(out.read_text(encoding="utf-8")) == payload

    with pytest.raises(SystemExit, match="2"):
        mod.main(argv)


def test_query_plan_cli_persists_sanitized_failure_artifact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / "query-plan-red.json"
    secret = "query-plan-secret-never-persist"
    monkeypatch.setattr(
        mod,
        "collect_staging_query_plan_evidence",
        lambda **_kwargs: (_ for _ in ()).throw(
            RuntimeError(f"dsn=postgresql://user:{secret}@localhost/db")
        ),
    )

    assert (
        mod.main(
            [
                "staging-query-plans",
                "--dataset",
                "production",
                "--business-scenario",
                str(tmp_path / "scenario.json"),
                "--business-gate",
                str(tmp_path / "gate.json"),
                "--json-out",
                str(output),
            ]
        )
        == 2
    )
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["ready"] is False
    assert payload["execution_failure"]["stage"] == "query_plan_collection"
    assert secret not in json.dumps(payload)
