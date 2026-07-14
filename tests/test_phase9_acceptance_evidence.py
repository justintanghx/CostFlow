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


def _artifact(
    tmp_path: Path,
    section: str,
    *,
    binding: dict[str, str],
    terminal_status: str = "passed",
) -> dict[str, str]:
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
            "business_table_count": 43,
            "restore_zero_errors": True,
            "table_parity": True,
            "ledger_complete": True,
            "ledger_migrations": ["001", "031"],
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
