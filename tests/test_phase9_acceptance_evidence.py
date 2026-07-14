from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_acceptance_evidence as mod  # noqa: E402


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
        },
        "business_tables": {
            "expected_count": 43,
            "actual_count": 43,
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
            "business_table_count": 43,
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
    dump_sha256 = "b" * 64
    expected_manifest_ref = _write_json(
        tmp_path / "restore-expected-manifest.json",
        {
            "schema_version": 1,
            "evidence_type": "costflow.business_restore_expected.v1",
            "business_tables": [
                {
                    "name": f"business_{index:02d}",
                    "row_count": index,
                    "content_sha256": f"{index + 1:064x}",
                    "rls_enabled": True,
                    "rls_forced": False,
                }
                for index in range(43)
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
                "business_table_count": 43,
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
                "business_table_count": 43,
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
            "migration_catalog": {
                "versions": {"first": "013", "last": "032"},
                "count": 20,
                "sha256": "9" * 64,
            },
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
            "business_table_count": 43,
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


def _staging_manifest(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    source_archive = tmp_path / "source.tar"
    source_archive.write_bytes(b"exact source archive")
    binding = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_sha256": _sha256(source_archive),
    }
    sections = {
        "restore_parity": {
            "passed": True,
            "application_restore_verified": True,
            "production_untouched": True,
            "production_rollback_bound": True,
            "business_table_count": 43,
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
            "expected_mutations": [
                {"operation": "upsert", "entity_type": "project_master"}
            ],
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
            "artifacts": [
                _artifact(tmp_path, "typed_mutations_jobs", binding=binding)
            ],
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
                "hot_view_p95_ms": 1000,
                "cold_view_p95_ms": 3000,
                "cold_view_max_ms": 5000,
                "cell_pending_max_ms": 100,
                "cell_confirm_p95_ms": 2000,
                "cell_confirm_max_ms": 5000,
                "propagation_normal_p95_ms": 1000,
                "propagation_weak_p95_ms": 2000,
                "propagation_weak_max_ms": 5000,
                "incremental_recalc_p95_ms": 2000,
                "incremental_recalc_max_ms": 5000,
                "task_progress_interval_max_ms": 500,
                "task_cancel_max_ms": 1000,
                "task_ui_gap_max_ms": 150,
                "server_query_500_p95_ms": 300,
                "server_query_500_max_ms": 1000,
            },
            "non_blocking": True,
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
    raw["sections"]["restore_parity"]["artifacts"][0]["sha256"] = _sha256(
        outer_path
    )
    manifest.write_text(json.dumps(raw), encoding="utf-8")


def _replace_restore_outer(manifest: Path, tmp_path: Path, payload: dict) -> None:
    outer_path = tmp_path / "restore_parity.json"
    outer_path.write_text(json.dumps(payload), encoding="utf-8")
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["sections"]["restore_parity"]["artifacts"][0]["sha256"] = _sha256(
        outer_path
    )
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
    binding_contract = {
        key: value for key, value in capture["binding"].items() if key != "sha256"
    }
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
