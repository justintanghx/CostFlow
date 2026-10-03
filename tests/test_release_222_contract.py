from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import tomllib
import zipfile
from functools import partial
from pathlib import Path

import pytest

from business_api.performance_evidence_binding import (
    CANONICAL_PLAN_SHA256,
    RELEASE_2_2_1_BINARY_ASSET_REFERENCE,
    RELEASE_2_2_1_PROVISIONAL_DELTA_MANIFEST_SHA256,
    RELEASE_2_2_1_PROVISIONAL_SOURCE_CEILING,
    collect_all_readiness,
    load_business_performance_binding,
    validate_release_2_2_1_foundation_binding,
)

ROOT = Path(__file__).resolve().parents[1]
PREPARED_EVIDENCE_TYPES = (
    "plan_compliance",
    "business_terminal",
    "candidate_behavior",
    "full_cloud_authority",
    "application_restore",
    "current_source_performance",
    "full_gate",
    "signed_build_manifest",
    "actual_launched_image",
    "signed_gui_acceptance",
    "deployed_source",
    "production_smoke",
    "public_ingress_cutover",
)
GENERIC_PREPARED_EVIDENCE_TYPES = tuple(
    item
    for item in PREPARED_EVIDENCE_TYPES
    if item not in {"signed_build_manifest", "actual_launched_image", "signed_gui_acceptance"}
)
PRE_SIGN_EVIDENCE_TYPES = (
    "business_terminal",
    "candidate_behavior",
    "full_cloud_authority",
    "application_restore",
    "current_source_performance",
    "full_gate",
)
SIGNED_GUI_REQUIRED_MATRIX = (
    "install_start_single_instance",
    "full_setup_fresh_install_start_login",
    "minimize_restore_taskbar",
    "login",
    "views_14",
    "menus_toolbars_context",
    "search_filter_sort",
    "edit_delete_restore",
    "link_copy",
    "imports_11_export",
    "ramp_forms_2_preview",
    "languages_zh_en",
    "revision_hash_sse",
    "error_dialogs_diagnostics",
    "lightweight_performance",
)
DOMAIN_HEALTH_URLS = {
    "supabase_auth": "https://api.costflowx.com/auth/v1/health",
    "business_api": "https://api.costflowx.com/business-api/health",
    "admin_api": "https://api.costflowx.com/admin-api/health",
    "ai_gateway": "https://api.costflowx.com/ai/health",
}


@pytest.mark.parametrize(
    "module_name",
    (
        "scripts.phase9_semantic_parity_evidence",
        "scripts.phase9_product_behavior_runner",
        "scripts.phase9_full_cloud_authority_terminal",
        "scripts.phase9_application_restore_gate",
        "scripts.phase9_acceptance_evidence",
        "scripts.phase9_release_sanity_gate",
    ),
)
def test_terminal_families_share_collect_all_two_failure_contract(
    module_name: str,
) -> None:
    module = importlib.import_module(module_name)
    expected_ids = (
        "technical-red",
        "invalid-return",
        "environment-red",
        "semantic-red",
        "blocked",
        "green",
    )

    def validator(item_id: str) -> dict:
        if item_id == "technical-red":
            raise RuntimeError("sensitive diagnostic detail")
        if item_id == "invalid-return":
            return ["not-a-mapping"]  # type: ignore[return-value]
        if item_id == "environment-red":
            return {
                "status": "red",
                "classification": "environment_red",
                "root_cause_batches": [{"id": "environment", "classification": "environment_red"}],
            }
        if item_id == "semantic-red":
            return {
                "status": "red",
                "classification": "semantic_business_red",
                "semantic_differences": [{"category": "fixture_difference"}],
                "root_cause_batches": [
                    {
                        "id": "fixture-drift",
                        "classification": "semantic_red",
                    }
                ],
            }
        if item_id == "blocked":
            return {
                "status": "blocked",
                "classification": "blocked",
                "blocked_by": ["database:clean-baseline"],
                "root_cause_batches": [{"id": "dependency", "classification": "blocked"}],
            }
        return {"status": "green"}

    receipt = module.collect_readiness_diagnostics(expected_ids, validator)

    assert receipt["expected_ids"] == list(expected_ids)
    assert receipt["visited_ids"] == list(expected_ids)
    assert receipt["missing_ids"] == []
    assert receipt["input_count"] == 6
    assert receipt["visited_count"] == 6
    assert receipt["failure_count"] == 5
    assert receipt["uncovered_count"] == 0
    assert [(item["id"], item["error_type"]) for item in receipt["technical_errors"]] == [
        ("technical-red", "RuntimeError"),
        ("invalid-return", "ValueError"),
    ]
    assert receipt["failed_ids"] == [
        "technical-red",
        "invalid-return",
        "environment-red",
        "semantic-red",
    ]
    assert receipt["blocked_ids"] == ["blocked"]
    assert receipt["green_ids"] == ["green"]
    assert receipt["extra_ids"] == []
    assert receipt["semantic_differences"] == [
        {
            "id": "semantic-red",
            "difference": {"category": "fixture_difference"},
        }
    ]
    assert len(receipt["root_cause_batches"]) == 5
    assert receipt["classification_counts"] == {
        "collector_crash": 2,
        "environment_red": 1,
        "semantic_business_red": 1,
        "blocked": 1,
        "green": 1,
    }
    assert receipt["blocked_dependencies"] == [
        {"id": "blocked", "blocked_by": ["database:clean-baseline"]}
    ]
    assert receipt["collect_all_complete"] is True
    assert "sensitive diagnostic detail" in json.dumps(receipt)


def test_collect_all_requires_exact_dependency_for_blocked_item() -> None:
    receipt = collect_all_readiness(
        family="Semantic",
        expected_ids=("blocked",),
        validator=lambda _item_id: {
            "status": "blocked",
            "classification": "blocked",
        },
    )

    assert receipt["visited_ids"] == ["blocked"]
    assert receipt["missing_ids"] == []
    assert receipt["failure_count"] == 1
    assert receipt["technical_errors"] == [
        {"id": "blocked", "error_type": "BlockedDependencyMissing"}
    ]
    assert receipt["collect_all_complete"] is False


def test_release_2_2_1_foundation_binding_keeps_binary_and_source_separate() -> None:
    assets = RELEASE_2_2_1_BINARY_ASSET_REFERENCE["assets"]
    binding = {
        "release_2_2_1_binary_asset_reference": (RELEASE_2_2_1_BINARY_ASSET_REFERENCE),
        "release_2_2_1_feed_sha256": (RELEASE_2_2_1_BINARY_ASSET_REFERENCE["feed"]["sha256"]),
        "release_2_2_1_asset_hashes": {
            name: descriptor["sha256"] for name, descriptor in assets.items()
        },
        "release_2_2_1_provisional_delta_manifest_sha256": (
            RELEASE_2_2_1_PROVISIONAL_DELTA_MANIFEST_SHA256
        ),
        "release_2_2_1_source_identity_status": (
            RELEASE_2_2_1_PROVISIONAL_SOURCE_CEILING["source_identity_status"]
        ),
        "provisional_source_ceiling_commit": (RELEASE_2_2_1_PROVISIONAL_SOURCE_CEILING["commit"]),
        "provisional_source_ceiling_tree": (RELEASE_2_2_1_PROVISIONAL_SOURCE_CEILING["tree"]),
        "canonical_plan_sha256": CANONICAL_PLAN_SHA256,
    }

    assert validate_release_2_2_1_foundation_binding(binding) == binding
    tampered = json.loads(json.dumps(binding))
    tampered["release_2_2_1_source_identity_status"] = "BOUND"
    with pytest.raises(ValueError, match="release_2_2_1_binding_invalid"):
        validate_release_2_2_1_foundation_binding(tampered)


PRODUCTION_SMOKE_REQUIRED_STATIC_CHECKS = frozenset(
    {
        *(f"entry:{name}" for name in DOMAIN_HEALTH_URLS),
        "public:health",
        "tls:system_public_ca",
        "tls:hostname_verified",
        "public:version",
        "security:docs_disabled",
        "security:openapi_disabled",
        "security:old_client_rejected",
        "security:missing_version_rejected",
        "security:missing_bearer_rejected",
        "security:invalid_login_lockout",
        "auth:admin_me",
        "read:impact_manifest",
        "write:mutation_validate",
        "auth:editor_me",
        "read:permissions_self",
        "read:projects",
        "read:vendors",
        "read:project_info",
        "read:cost_summary",
        "read:off_process_costs",
        "write:diagnostics",
    }
)
COMPLETION_DEFINITION_CHECKS = (
    "postgres_single_authority",
    "zero_runtime_local_shared_business",
    "validated_cache_only",
    "offline_fail_closed",
    "revision_hash_consistency",
    "server_authoritative_compute",
    "views_14",
    "imports_11",
    "retained_edits_cloud",
    "local_authority_rebuild",
    "public_tls_only",
    "application_restore_recovery",
    "performance_gates_implemented",
)


def _signed_gui_checks() -> dict[str, object]:
    return {
        "startup_elapsed_ms": 250.0,
        "high_risk_matrix": {field: True for field in SIGNED_GUI_REQUIRED_MATRIX},
    }


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _write_signed_gui_process_receipt(
    tmp_path: Path,
    *,
    binding: dict,
    image_path: str,
    image_sha256: str,
    pid: int,
    controlled_actions: list[dict] | None = None,
) -> Path:
    challenge = "9" * 64
    plan = tmp_path / "signed_gui_plan.json"
    plan.write_text('{"schema":"costflow.signed_gui_acceptance.plan.v1"}\n', encoding="utf-8")
    inner_categories = [
        category
        for category in SIGNED_GUI_REQUIRED_MATRIX
        if category
        not in {
            "install_start_single_instance",
            "full_setup_fresh_install_start_login",
            "minimize_restore_taskbar",
            "lightweight_performance",
        }
    ]
    if controlled_actions is None:
        actions = [
            {
                "receipt_id": f"{category}-receipt",
                "category": category,
                "operation_id": f"operation:{category}",
                "semantic_control_id": f"control:{category}",
                "interaction": "click",
                "signal_count": 1,
                "repaint_count": 1,
                "result": "PASS",
            }
            for category in inner_categories
        ]
    else:
        actions = []
        for index, source in enumerate(controlled_actions):
            operation_id = str(source["operation_id"])
            semantic_control_id = str(source["semantic_control_id"])
            diagnostic = tmp_path / f"signed_gui_diagnostic_{index:02d}.json"
            diagnostic.write_text(
                json.dumps(
                    {
                        "schema": "costflow.signed_gui_action_diagnostic.v1",
                        "terminal_status": "passed",
                        "pid": pid,
                        "image_sha256": image_sha256,
                        "operation_id": operation_id,
                        "semantic_control_id": semantic_control_id,
                        "observed_state_sha256": hashlib.sha256(
                            f"observed:{operation_id}:{semantic_control_id}".encode()
                        ).hexdigest(),
                    }
                ),
                encoding="utf-8",
            )
            actions.append(
                {
                    "receipt_id": str(source["receipt_id"]),
                    "category": inner_categories[index % len(inner_categories)],
                    "operation_id": operation_id,
                    "semantic_control_id": semantic_control_id,
                    "interaction": "external_windows_ui",
                    "diagnostics_observation": {
                        "path": str(diagnostic.resolve()),
                        "size": diagnostic.stat().st_size,
                        "sha256": hashlib.sha256(diagnostic.read_bytes()).hexdigest(),
                    },
                    "result": "PASS",
                }
            )
    actions_sha256 = _canonical_sha256(actions)
    plan_sha256 = hashlib.sha256(plan.read_bytes()).hexdigest()
    response_payload = {
        "challenge": challenge,
        "plan_sha256": plan_sha256,
        "pid": pid,
        "image_sha256": image_sha256,
        "actions_sha256": actions_sha256,
    }
    matrix = {}
    for category in inner_categories:
        category_receipts = [
            action["receipt_id"] for action in actions if action["category"] == category
        ]
        matrix[category] = {
            "required": category_receipts,
            "passed": category_receipts,
            "ready": True,
        }
    receipt = tmp_path / "signed_gui_process_receipt.json"
    receipt.write_text(
        json.dumps(
            {
                "schema": "costflow.signed_gui_process_receipt.v1",
                "release_version": "2.2.2",
                "ready": True,
                "binding": binding,
                "challenge": challenge,
                "challenge_sha256": hashlib.sha256(challenge.encode("ascii")).hexdigest(),
                "challenge_response_payload": response_payload,
                "challenge_response": _canonical_sha256(response_payload),
                "plan": {
                    "path": str(plan.resolve()),
                    "size": plan.stat().st_size,
                    "sha256": plan_sha256,
                },
                "process": {
                    "pid": pid,
                    "image_path": image_path,
                    "image_sha256": image_sha256,
                    "frozen": True,
                },
                **(
                    {
                        "controller": {
                            "schema": "costflow.external_windows_ui_controller.v1",
                            "execution_boundary": "repository_external",
                            "internal_product_driver": False,
                            "pid": pid,
                            "image_path": image_path,
                            "image_sha256": image_sha256,
                        }
                    }
                    if controlled_actions is not None
                    else {}
                ),
                "candidate_endpoint": {
                    "business_api_url": "http://127.0.0.1:18080/business-api",
                    "supabase_url": "http://localhost:18080",
                    "admin_api_url": "http://[::1]:18080/admin-api",
                    "environment": "disposable",
                    "production": False,
                    "database_fingerprint": binding["database_fingerprint"],
                },
                "actions": actions,
                "actions_sha256": actions_sha256,
                "matrix": matrix,
            }
        ),
        encoding="utf-8",
    )
    return receipt


FUTURE_GATE_SCHEDULE = (
    "formal_performance",
    "release_final_full_gate",
    "clean_signed_build",
    "signed_gui_acceptance",
    "production_deploy_smoke",
    "promotion_post_smoke",
)


def _legacy_release_script(text: str) -> str:
    """Keep shared parameters/helpers and the legacy execution branch."""
    start = text.index("function Invoke-ProductRecoveryBuild {")
    end = text.index("if ($productRecoveryRelease) {", start)
    return text[:start] + text[end:]


def _load_promotion_module(*, reference_identity=True):
    path = ROOT / "scripts" / "release_promotion_manifest.py"
    spec = importlib.util.spec_from_file_location("release_promotion_manifest", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if reference_identity:
        # Receipt/asset tests use a consistent historical input. Keep the real
        # validator, and keep the actual migration catalog and artifact guards.
        module.repository_version_identity = partial(
            module.repository_version_identity,
            repository_root=ROOT / "tests" / "fixtures" / "release_222_identity",
        )
    return module


def _load_deploy_module():
    path = ROOT / "scripts" / "phase9_business_api_deploy.py"
    scripts_path = str(path.parent)
    inserted = scripts_path not in sys.path
    if inserted:
        sys.path.insert(0, scripts_path)
    try:
        spec = importlib.util.spec_from_file_location(
            "phase9_business_api_deploy",
            path,
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        if inserted:
            sys.path.remove(scripts_path)


def _load_sandbox_module():
    path = ROOT / "scripts" / "phase9_windows_sandbox_config.py"
    spec = importlib.util.spec_from_file_location("phase9_windows_sandbox_config", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_signed_build_assets(release_dir: Path) -> bytes:
    release_dir.mkdir()
    portable_exe = b"signed portable executable"
    (release_dir / "CostFlow-win-Setup.exe").write_bytes(b"signed setup")
    (release_dir / "CostFlow-2.2.2-full.nupkg").write_bytes(b"full package")
    (release_dir / "CostFlow-Full-Setup-2.2.2.exe").write_bytes(b"signed full setup")
    (release_dir / "releases.win.json").write_text(
        json.dumps(
            {
                "Assets": [
                    {
                        "PackageId": "CostFlow",
                        "Version": "2.2.2",
                        "Type": "Full",
                        "FileName": "CostFlow-2.2.2-full.nupkg",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with zipfile.ZipFile(release_dir / "CostFlow-win-Portable.zip", "w") as archive:
        archive.writestr(".portable", b"")
        archive.writestr("current/CostFlow.exe", portable_exe)
    return portable_exe


def _write_business_release_evidence(
    tmp_path: Path,
    *,
    source_commit: str = "f" * 40,
    source_tree: str = "e" * 40,
) -> tuple[Path, Path, dict[str, str]]:
    def descriptor(path: Path) -> dict[str, object]:
        resolved = path.resolve()
        return {
            "path": str(resolved),
            "bytes": resolved.stat().st_size,
            "sha256": hashlib.sha256(resolved.read_bytes()).hexdigest(),
        }

    def canonical_hash(value: object) -> str:
        raw = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        return hashlib.sha256(raw).hexdigest()

    canonical_raw = tmp_path / "canonical-raw.json"
    source_archive = tmp_path / "source.tar"
    migration_ledger = tmp_path / "migration.json"
    canonical_snapshot = tmp_path / "snapshot.json"
    fixture_manifest = tmp_path / "fixture.json"
    runtime_manifest = tmp_path / "runtime.json"
    operation_manifest = tmp_path / "operation-manifest.json"
    oracle_profile = tmp_path / "oracle.json"
    legacy_db = tmp_path / "legacy.sqlite3"
    legacy_wal = tmp_path / "legacy.sqlite3-wal"
    legacy_shm = tmp_path / "legacy.sqlite3-shm"
    for path, content in (
        (canonical_raw, b"canonical-raw"),
        (source_archive, b"source"),
        (migration_ledger, b"migration"),
        (canonical_snapshot, b"snapshot"),
        (oracle_profile, b"oracle"),
        (legacy_db, b"legacy-db"),
        (legacy_wal, b"legacy-wal"),
        (legacy_shm, b"legacy-shm"),
    ):
        path.write_bytes(content)
    import_types = {
        "source_speed_lark",
        "source_payment_lark",
        "contract_ledger",
        "cost_code_dict",
        "off_process_cost",
        "project_area",
        "project_budget",
        "project_master",
        "vendor_master",
    }
    fixture_rows = []
    identities = [
        *((import_type, "") for import_type in sorted(import_types)),
        ("source_ramp", "construction_ramp"),
        ("source_ramp", "other_ramp"),
    ]
    for import_type, form_key in identities:
        path = tmp_path / f"fixture-{import_type}-{form_key or 'default'}.csv"
        path.write_text(f"{import_type},{form_key}\n", encoding="utf-8")
        row = {
            "import_type": import_type,
            "file": path.name,
            "size": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        if form_key:
            row["form_key"] = form_key
        fixture_rows.append(row)
    fixture_manifest.write_text(
        json.dumps(
            {
                "schema": "costflow.product_behavior_fixture.v1",
                "signed_gui_import_fixtures": fixture_rows,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    operation_manifest.write_text(
        json.dumps(
            {
                "schema": "costflow.product_behavior_entry_inventory.v1",
                "binding": {"commit": source_commit, "tree": source_tree},
                "operations": [],
                "not_applicable_operations": [],
                "scan_errors": [],
                "ready": True,
            }
        ),
        encoding="utf-8",
    )
    runtime_manifest.write_text(
        json.dumps(
            {
                "schema": "costflow.product_behavior_runtime_required.v1",
                "ready": True,
                "errors": [],
                "inputs": {
                    "current_entry_inventory": {
                        "path": str(operation_manifest.resolve()),
                        "size": operation_manifest.stat().st_size,
                        "sha256": hashlib.sha256(operation_manifest.read_bytes()).hexdigest(),
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    legacy_components = {
        "db": descriptor(legacy_db),
        "wal": descriptor(legacy_wal),
        "shm": descriptor(legacy_shm),
    }
    binding = {
        "release_version": "2.2.2",
        "commit": source_commit,
        "tree": source_tree,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": hashlib.sha256(source_archive.read_bytes()).hexdigest(),
        "migration_ledger_hash": hashlib.sha256(migration_ledger.read_bytes()).hexdigest(),
        "canonical_snapshot_sha256": hashlib.sha256(canonical_snapshot.read_bytes()).hexdigest(),
        "fixture_manifest_sha256": hashlib.sha256(fixture_manifest.read_bytes()).hexdigest(),
        "runtime_manifest_sha256": hashlib.sha256(runtime_manifest.read_bytes()).hexdigest(),
        "oracle_profile_hash": hashlib.sha256(oracle_profile.read_bytes()).hexdigest(),
        "database_fingerprint": "3" * 64,
    }
    scenario = tmp_path / "business-scenario.json"
    scenario.write_text(
        json.dumps(
            {
                "release_identity": binding,
                "all_active_source": True,
                "active_source_manifest": {
                    "record_count": 30_685,
                    "source_counts": {
                        "speed_lark": 24_295,
                        "payment_lark": 2_770,
                        "ramp": 3_620,
                    },
                    "content_hash": "4" * 64,
                },
                "producer_inputs": {
                    "canonical_raw": descriptor(canonical_raw),
                    "source_archive": descriptor(source_archive),
                    "canonical_snapshot": descriptor(canonical_snapshot),
                    "migration_ledger": descriptor(migration_ledger),
                    "fixture_manifest": descriptor(fixture_manifest),
                    "runtime_manifest": descriptor(runtime_manifest),
                    "recognition_root": {
                        "path": str((tmp_path / "recognition").resolve()),
                        "profile_id": "recognition_2_1_27",
                        "version": "2.1.27",
                        "commit": "1" * 40,
                        "tree": "2" * 40,
                    },
                    "calculation_root": {
                        "path": str((tmp_path / "calculation").resolve()),
                        "profile_id": "calculation_2_2_0_p1",
                        "version": "2.2.0",
                        "commit": "3" * 40,
                        "tree": "4" * 40,
                        "tag": "v2.2.0-phase9",
                    },
                    "oracle_profile_hash": binding["oracle_profile_hash"],
                    "legacy_oracle_db": {
                        "schema_version": "costflow.sqlite_wal_triplet.v1",
                        "components": legacy_components,
                        "binding_sha256": canonical_hash(legacy_components),
                    },
                    "operation_inputs": {"sha256": "5" * 64},
                    "runtime_scope": {"sha256": "6" * 64},
                },
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    gate = tmp_path / "business-gate.json"
    gate.write_text(
        json.dumps(
            {
                "gate": "BUSINESS_SEMANTIC_PARITY_GATE",
                "ready": True,
                "release_identity": binding,
                "matrix": {"ready": True},
                "leaf_multiset": {"ready": True},
                "operation_differences": [],
                "view_differences": [],
                "uncovered": [],
                "unauthorized_changes": 0,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return scenario, gate, binding


def _write_application_restore_gate(
    tmp_path: Path,
    *,
    scenario: Path,
    gate: Path,
    binding: dict[str, str],
) -> Path:
    formal = load_business_performance_binding(scenario, gate)
    business_child = tmp_path / "application-restore-business.json"
    migration_child = tmp_path / "application-restore-migration.json"
    business_child.write_text('{"status":"passed"}\n', encoding="utf-8")
    migration_child.write_text('{"status":"passed"}\n', encoding="utf-8")
    path = tmp_path / "application_restore.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "evidence_type": "costflow.application_restore_gate.v1",
                "status": "passed",
                "ready": True,
                "binding": binding,
                "business_evidence": formal["business_evidence"],
                "business_host_validation": formal["host_validation"],
                "artifacts": {
                    "business_verify": {
                        "path": business_child.name,
                        "bytes": business_child.stat().st_size,
                        "sha256": hashlib.sha256(business_child.read_bytes()).hexdigest(),
                    },
                    "migration_rollback_reapply": {
                        "path": migration_child.name,
                        "bytes": migration_child.stat().st_size,
                        "sha256": hashlib.sha256(migration_child.read_bytes()).hexdigest(),
                    },
                },
                "checks": {
                    "business_verify_passed": True,
                    "migration_rollback_succeeded": True,
                    "migration_reapply_succeeded": True,
                    "migration_contract_pairs_equal": True,
                    "same_instance": True,
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def _write_local_dump_restore_receipt(
    tmp_path: Path,
    *,
    application_restore: Path,
    binding: dict[str, str],
) -> Path:
    dump = tmp_path / "candidate.dump"
    dump.write_bytes(b"PGDMP-current-candidate")
    dump_sha = hashlib.sha256(dump.read_bytes()).hexdigest()
    application_sha = hashlib.sha256(application_restore.read_bytes()).hexdigest()
    image_digest = "7" * 64
    image_ref = f"supabase/postgres@sha256:{image_digest}"
    receipt = tmp_path / "local-dump-restore.json"
    receipt.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "mode": "apply",
                "status": "passed",
                "production_touched": False,
                "binding": {
                    "release_version": "2.2.2",
                    "commit": binding["commit"],
                    "tree": binding["tree"],
                    "source_archive_sha256": binding["source_archive_sha256"],
                    "canonical_snapshot_sha256": binding["canonical_snapshot_sha256"],
                    "active_source_count": 30_685,
                },
                "dump": {
                    "path": str(dump.resolve()),
                    "bytes": dump.stat().st_size,
                    "expected_sha256": dump_sha,
                    "actual_sha256": dump_sha,
                },
                "image": {
                    "reference": image_ref,
                    "expected_digest": image_digest,
                    "local_image_id": "sha256:" + "8" * 64,
                    "repo_digests": [image_ref],
                    "provenance_verified": True,
                },
                "container": {
                    "run_id": "20260719t000000z-deadbeef",
                    "name": "costflow-restore-20260719t000000z-deadbeef",
                    "id": "9" * 64,
                    "loopback_binding": "127.0.0.1::5432",
                    "host": "127.0.0.1",
                    "port": 49152,
                    "ownership_verified": True,
                },
                "restore": {
                    "executor_role": "supabase_admin",
                    "returncode": 0,
                    "platform_event_triggers_disabled": 0,
                },
                "verification": {
                    "requested": True,
                    "status": "passed",
                    "returncode": 0,
                    "artifact_bytes": application_restore.stat().st_size,
                    "artifact_sha256": application_sha,
                },
                "cleanup": {"status": "passed", "returncode": 0},
            }
        ),
        encoding="utf-8",
    )
    return receipt


def _phase7s_event_loop_contract() -> dict[str, object]:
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


def _write_pre_sign_evidence(
    tmp_path: Path,
    *,
    scenario: Path,
    gate: Path,
    binding: dict[str, str],
) -> dict[str, Path]:
    def raw_performance_receipt(label: str) -> dict[str, object]:
        path = tmp_path / f"raw-performance-{label}.json"
        payload = {"schema": f"test.{label}.v1", "ready": True}
        if label == "qt-client":
            payload["ui_event_loop_gap"] = _phase7s_event_loop_contract()
        path.write_text(
            json.dumps(payload),
            encoding="utf-8",
        )
        descriptor = {
            "path": str(path.resolve()),
            "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "ready": True,
            "blocking_failures": [],
        }
        if label == "qt-client":
            descriptor["event_loop_contract"] = payload["ui_event_loop_gap"]
        return descriptor

    formal = load_business_performance_binding(scenario, gate)
    candidate = tmp_path / "candidate-behavior.json"
    candidate.write_text(
        json.dumps(
            {
                "schema": "costflow.product_candidate_behavior.report.v1",
                "gate_name": "PRODUCT_CANDIDATE_BEHAVIOR_GATE",
                "evidence_type": "candidate_behavior",
                "evidence_phase": "candidate_behavior",
                "release_version": "2.2.2",
                "status": "GREEN",
                "candidate_behavior_ready": True,
                "ready": True,
                "release_binding": binding,
                "business_evidence": formal["business_evidence"],
            }
        ),
        encoding="utf-8",
    )
    full_cloud = tmp_path / "full-cloud-authority.json"
    full_cloud_binding = dict(binding)
    full_cloud_binding["canonical_snapshot_row_count"] = 30_685
    runtime_authority_counters = {
        "sync_engine_calls": 0,
        "local_compute_calls": 0,
        "sync_queue_rows": 0,
        "passed": True,
        "trace_sha256": "4" * 64,
    }
    shipping_spec = ROOT / "CostFlow.spec"
    shipping_reachability = {
        "passed": True,
        "spec": {
            "path": str(shipping_spec.resolve()),
            "bytes": shipping_spec.stat().st_size,
            "sha256": hashlib.sha256(shipping_spec.read_bytes()).hexdigest(),
        },
        "excluded_modules": [
            "costflow.recovery",
            "costflow.services.cost_code_override_service",
            "costflow.services.local_rescue_service",
            "costflow.services.reconcile",
            "costflow.services.sync_driver",
            "costflow.services.sync_engine",
            "costflow.views.conflict_inbox_dialog",
            "costflow.views.dead_queue_dialog",
            "costflow.views.local_rescue_dialog",
            "costflow.views.reconcile_dialog",
        ],
        "collect_submodules_filter_bound": True,
        "analysis_excludes_bound": True,
        "sync_engine_shipping_reachable": False,
        "local_authority_shipping_reachable": False,
    }
    full_cloud_artifacts: dict[str, dict[str, str]] = {}
    for section_name, section in (
        ("runtime_authority_counters", runtime_authority_counters),
        ("shipping_reachability", shipping_reachability),
    ):
        machine = tmp_path / f"full-cloud-{section_name}.json"
        machine.write_text(
            json.dumps(
                {
                    "schema": "costflow.staging_machine_evidence.v1",
                    "evidence_type": section_name,
                    "release_version": "2.2.2",
                    "terminal_status": "passed",
                    "ready": True,
                    "binding": full_cloud_binding,
                    "section": section,
                }
            ),
            encoding="utf-8",
        )
        full_cloud_artifacts[section_name] = {
            "label": section_name,
            "path": str(machine.resolve()),
            "sha256": hashlib.sha256(machine.read_bytes()).hexdigest(),
        }
    full_cloud.write_text(
        json.dumps(
            {
                "schema": "costflow.full_cloud_authority_terminal.v1",
                "ready": True,
                "terminal_status": "passed",
                "binding": full_cloud_binding,
                "sections": {
                    "runtime_authority_counters": runtime_authority_counters,
                    "shipping_reachability": shipping_reachability,
                },
                "artifacts": full_cloud_artifacts,
            }
        ),
        encoding="utf-8",
    )
    performance = tmp_path / "current-source-performance.json"
    performance.write_text(
        json.dumps(
            {
                "schema": "costflow.current_source_performance.v1",
                "evidence_type": "current_source_performance",
                "release_version": "2.2.2",
                "ready": True,
                "blocking_failures": [],
                "binding": binding,
                "business_evidence": formal["business_evidence"],
                "receipts": {
                    "projection_server": raw_performance_receipt("projection-server"),
                    "qt_client": raw_performance_receipt("qt-client"),
                    "query_plans": {
                        "production": raw_performance_receipt("query-plan-production"),
                        "synthetic_2x": raw_performance_receipt("query-plan-synthetic-2x"),
                    },
                    "product_operations": raw_performance_receipt("product-operations"),
                },
            }
        ),
        encoding="utf-8",
    )
    full_gate = tmp_path / "full-quality-gate.json"
    full_gate.write_text(
        json.dumps(
            {
                "schema": "costflow.full_quality_gate.v1",
                "ready": True,
                "terminal_status": "passed",
                "worktree_clean": True,
                "binding": binding,
                "commands": [
                    {
                        "command": "python",
                        "arguments": [
                            "-m",
                            "pytest",
                            "-n",
                            "8",
                            "--dist",
                            "loadfile",
                            "-q",
                        ],
                        "exit_code": 0,
                        "advisory": False,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return {
        "business_terminal": gate,
        "candidate_behavior": candidate,
        "full_cloud_authority": full_cloud,
        "application_restore": _write_application_restore_gate(
            tmp_path,
            scenario=scenario,
            gate=gate,
            binding=binding,
        ),
        "current_source_performance": performance,
        "full_gate": full_gate,
    }


def _write_release_assets(release_dir: Path) -> None:
    release_dir.mkdir()
    with zipfile.ZipFile(release_dir / "CostFlow-win-Portable.zip", "w") as archive:
        archive.writestr(".portable", b"")
        archive.writestr("current/CostFlow.exe", b"portable executable")
    for name, payload in {
        "CostFlow-2.2.2-full.nupkg": b"package",
        "CostFlow-win-Setup.exe": b"setup",
        "CostFlow-Full-Setup-2.2.2.exe": b"full setup",
        "RELEASES": b"legacy-feed",
        "assets.win.json": json.dumps(
            [
                {"RelativeFileName": "CostFlow-win-Setup.exe", "Type": "Installer"},
                {"RelativeFileName": "CostFlow-2.2.2-full.nupkg", "Type": "Full"},
                {"RelativeFileName": "CostFlow-win-Portable.zip", "Type": "Portable"},
            ]
        ).encode(),
        "releases.win.json": json.dumps(
            {
                "Assets": [
                    {
                        "PackageId": "CostFlow",
                        "Version": "2.2.2",
                        "Type": "Full",
                        "FileName": "CostFlow-2.2.2-full.nupkg",
                    }
                ]
            }
        ).encode(),
    }.items():
        (release_dir / name).write_bytes(payload)


def _write_bound_evidence(
    tmp_path: Path,
    evidence_type: str,
    *,
    source_commit: str = "f" * 40,
    source_tree: str = "e" * 40,
    source_archive_sha256: str | None = None,
    signer_thumbprint: str = "B" * 40,
) -> Path:
    _, _, common_binding = _write_business_release_evidence(
        tmp_path,
        source_commit=source_commit,
        source_tree=source_tree,
    )
    if source_archive_sha256 is not None:
        common_binding["source_archive_sha256"] = source_archive_sha256
    path = tmp_path / f"{evidence_type}.json"
    artifact = tmp_path / f"{evidence_type}.machine-artifact"
    artifact.write_bytes(f"{evidence_type} machine result".encode())
    payload = {
        "schema": "costflow.release_evidence.v1",
        "evidence_type": evidence_type,
        "release_version": "2.2.2",
        "binding": common_binding,
        "terminal_status": "passed",
        "ready": True,
        "artifacts": [
            {
                "label": f"{evidence_type}_machine_result",
                "path": str(artifact),
                "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
            }
        ],
    }
    if evidence_type == "focused_static":
        payload["command_receipts"] = []
        commands = {
            "focused_pytest": [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "tests/test_release_222_contract.py::test_pre_freeze_plan_compliance_checks_matrix_and_exact_source_once",
            ],
            "ruff_check": [
                sys.executable,
                "-m",
                "ruff",
                "check",
                "tests/test_release_222_contract.py",
            ],
            "ruff_format_check": [
                sys.executable,
                "-m",
                "ruff",
                "format",
                "--check",
                "tests/test_release_222_contract.py",
            ],
            "compileall": [
                sys.executable,
                "-m",
                "compileall",
                "-q",
                "-f",
                "scripts/release_promotion_manifest.py",
            ],
            "gen_docs_check": [sys.executable, "scripts/gen_docs.py", "--check"],
            "git_diff_check": ["git", "diff", "--check"],
        }
        for stage, argv in commands.items():
            payload["command_receipts"].append(
                {
                    "tool": Path(argv[0]).name,
                    "stage": stage,
                    "argv": argv,
                    "argv_sha256": hashlib.sha256(
                        json.dumps(
                            argv,
                            ensure_ascii=False,
                            sort_keys=False,
                            separators=(",", ":"),
                        ).encode("utf-8")
                    ).hexdigest(),
                    "exit_code": 0,
                    "stdout_bytes": 0,
                    "stdout_sha256": hashlib.sha256(b"").hexdigest(),
                    "stderr_bytes": 0,
                    "stderr_sha256": hashlib.sha256(b"").hexdigest(),
                }
            )
    if evidence_type == "signed_gui_acceptance":
        payload["signer_thumbprint"] = signer_thumbprint
        payload["version_identity"] = {
            "about_version": "2.2.2",
            "installer_version": "2.2.2",
        }
        payload["checks"] = _signed_gui_checks()
    if evidence_type == "deployed_source":
        payload["production_version"] = "2.2.2"
        deploy = _load_deploy_module()
        contracts = deploy._migration_contracts()
        schema_tokens = set().union(
            *(deploy._MIGRATION_SCHEMA_TOKENS[contract["version"]] for contract in contracts)
        )
        migration_entries = [
            {
                "version": contract["version"],
                "filename": contract["filename"],
                "migration_raw_sha256": contract["raw_sha256"],
                "migration_ledger_sha256": contract["ledger_sha256"],
                "schema_identity_sha256": deploy._canonical_sha256(
                    sorted(deploy._MIGRATION_SCHEMA_TOKENS[contract["version"]])
                ),
                "schema_identity_count": len(deploy._MIGRATION_SCHEMA_TOKENS[contract["version"]]),
            }
            for contract in contracts
        ]
        ledger_stdout = "".join(
            f"{contract['version']}|{contract['filename']}|{contract['ledger_sha256']}\n"
            for contract in contracts
        )
        backup_receipt = tmp_path / "production-prewrite-backup.json"
        backup_payload = {
            "schema": "costflow.production_prewrite_backup.v1",
            "release_version": "2.2.2",
            "binding": common_binding,
            "backups": {
                name: {
                    "reference": f"immutable://costflow/{name}",
                    "bytes": index + 1,
                    "sha256": f"{index + 3:x}" * 64,
                    "readback_verified": True,
                }
                for index, name in enumerate(
                    sorted(
                        {
                            "database",
                            "source_image",
                            "environment",
                            "compose",
                            "kong",
                            "feed",
                            "provider_firewall",
                        }
                    )
                )
            },
            "production_identity_sha256": "a" * 64,
            "captured_at": "2026-07-14T01:30:00+00:00",
            "ready": True,
        }
        backup_receipt.write_text(json.dumps(backup_payload), encoding="utf-8")
        backup_sha256 = hashlib.sha256(backup_receipt.read_bytes()).hexdigest()
        payload["artifacts"].append(
            {
                "label": "production_prewrite_backup",
                "path": str(backup_receipt),
                "sha256": backup_sha256,
            }
        )
        payload["production_prewrite_backup"] = {
            "path": str(backup_receipt.resolve()),
            "size": backup_receipt.stat().st_size,
            "sha256": backup_sha256,
            "production_identity_sha256": "a" * 64,
            "binding": common_binding,
            "backups": backup_payload["backups"],
        }
        ledger_command = (
            "docker exec supabase-db psql -X -At -v ON_ERROR_STOP=1 "
            "-U postgres -d postgres -c " + shlex.quote(deploy._migration_ledger_readback_sql())
        )
        schema_command = (
            "docker exec supabase-db psql -X -At -v ON_ERROR_STOP=1 "
            "-U postgres -d postgres -c " + shlex.quote(deploy._migration_schema_readback_sql())
        )
        expected_command_hashes = {
            "migration:apply-042-043": deploy._text_sha256(
                deploy._migration_apply_command(contracts)
            ),
            "migration:ledger-readback": deploy._text_sha256(ledger_command),
            "migration:schema-readback": deploy._text_sha256(schema_command),
        }
        receipt_stages = (
            "verify:compose",
            "migration:apply-042-043",
            "migration:ledger-readback",
            "migration:schema-readback",
            "deploy:build",
            "deploy:quiesce-business-api",
            "upgrade:vendor-match-keys",
            "deploy:restart",
            "readback:vendor-match-keys",
            "readback:release-binding",
            "readback:containers",
        )
        payload["deployment_readback"] = {
            "migration": {
                "ordered_versions": [contract["version"] for contract in contracts],
                "migrations": migration_entries,
                "ledger_readback_sha256": deploy._text_sha256(ledger_stdout),
                "schema_identity_sha256": deploy._canonical_sha256(sorted(schema_tokens)),
                "schema_identity_count": len(schema_tokens),
                "generated_expression_sha256": deploy._canonical_sha256(
                    deploy._MIGRATION_043_GENERATED_EXPRESSIONS
                ),
                "index_definition_sha256": deploy._canonical_sha256(
                    deploy._MIGRATION_043_INDEX_DEFINITIONS
                ),
                "verified": True,
            },
            "vendor_match_key_upgrade": {
                stage: {
                    "schema": "costflow.vendor_match_key_upgrade.v1",
                    "algorithm": "python.str.casefold.v1",
                    "remaining_null_count": 0,
                    "mismatch_count": 0,
                    "verified": True,
                    "resolution_coverage": {
                        "active_identity_count": 3,
                        "current_resolution_count": 3,
                        "missing_resolution_count": 0,
                        "duplicate_resolution_count": 0,
                        "stale_batch_count": 0,
                        "stale_revision_count": 0,
                        "missing_match_key_count": 0,
                        "authority": "active_leaf_source_identity",
                        "verified": True,
                    },
                }
                for stage in ("before_restart", "after_restart")
            },
            "command_receipts": [
                {
                    "stage": stage,
                    "command_sha256": expected_command_hashes.get(
                        stage,
                        f"{index + 4:x}" * 64,
                    ),
                    "exit_code": 0,
                }
                for index, stage in enumerate(receipt_stages)
            ],
        }
    if evidence_type == "github_release":
        payload["artifacts"][0]["label"] = "github_release_api_result"
        payload["github_release"] = {
            "repository": "justintanghx/CostFlow",
            "release_version": "2.2.2",
            "tag_name": "v2.2.2",
            "target_commit": source_commit,
            "draft": False,
            "prerelease": False,
            "published": True,
            "url": ("https://github.com/justintanghx/CostFlow/releases/tag/v2.2.2"),
        }
    if evidence_type == "post_promote_smoke":
        payload["artifacts"] = []
        for label in (
            "feed_readback",
            "min_client_floor_readback",
            "post_promote_host_update",
            "post_promote_sandbox_update",
        ):
            receipt = tmp_path / f"{label}.json"
            receipt.write_text(json.dumps({"label": label, "ready": True}), encoding="utf-8")
            payload["artifacts"].append(
                {
                    "label": label,
                    "path": str(receipt),
                    "sha256": hashlib.sha256(receipt.read_bytes()).hexdigest(),
                }
            )
        payload["feed_readback"] = {
            "release_version": "2.2.2",
            "cache_bypassed": True,
            "download_ready": True,
            "sha256": "a" * 64,
        }
        payload["min_client_floor"] = {
            "before": "2.2.1",
            "requested": "2.2.2",
            "remote_env_readback": "2.2.2",
            "business_api_readback": "2.2.2",
            "changed_after_feed_readback": True,
            "service_restart_readback": True,
        }
        payload["client_update_matrix"] = {
            context: {
                "ready": True,
                "source": "actual_production_feed",
                "installed_version": "2.2.2",
                "signature_valid": True,
                "launch_ready": True,
                "login_ready": True,
                "views_14_ready": True,
                "image_sha256": ("b" if context == "host" else "c") * 64,
            }
            for context in ("host", "windows_sandbox")
        }
        payload["production_smoke_ready"] = True
    if evidence_type == "plan_compliance":
        labels = (
            "completion_matrix",
            "application_restore",
            "local_dump_restore",
            "candidate_dump",
            "focused_static",
            "business_terminal",
            "candidate_behavior",
            "full_cloud_authority",
            "tracked_plan",
            "tracked_attestation",
            "source_archive",
            "business_scenario",
            "business_gate",
        )
        artifacts = []
        for label in labels:
            bound = tmp_path / f"plan-compliance-{label}.machine-artifact"
            bound.write_text(label, encoding="utf-8")
            artifacts.append(
                {
                    "label": label,
                    "path": str(bound),
                    "sha256": hashlib.sha256(bound.read_bytes()).hexdigest(),
                }
            )
        payload["artifacts"] = artifacts
        payload["plan_compliance"] = {
            "schema": "costflow.plan_compliance.v1",
            "phase": "pre_freeze",
            "checks_run": 1,
            "source_binding_verified": True,
            "completion_definition_verified": True,
            "hard_gate_matrix_verified": True,
            "completion_definition_checks": list(COMPLETION_DEFINITION_CHECKS),
            "future_gate_schedule": list(FUTURE_GATE_SCHEDULE),
            "nonduplication_verified": True,
        }
    if evidence_type == "production_smoke":
        observed_at = "2026-07-14T01:00:00Z"
        payload["full_entry_smoke"] = {
            "observed_at": observed_at,
            "urls": DOMAIN_HEALTH_URLS,
            "system_public_ca": True,
            "hostname_verified": True,
            "results": {
                name: {"url": url, "status_code": 200, "passed": True}
                for name, url in DOMAIN_HEALTH_URLS.items()
            },
        }
        payload["generated_at"] = observed_at
        payload["blocking_failures"] = []
        checks = [
            {"name": name, "status": "pass", "detail": "ok"}
            for name in sorted(PRODUCTION_SMOKE_REQUIRED_STATIC_CHECKS)
        ]
        for check in checks:
            if check["name"] == "security:invalid_login_lockout":
                check["status_code"] = 429
        checks.extend(
            [
                {"name": "login:admin", "status": "pass", "detail": "ok"},
                {"name": "login:editor", "status": "pass", "detail": "ok"},
                {
                    "name": "security:invalid_login_attempt_1",
                    "status": "pass",
                    "detail": "lockout observed",
                    "status_code": 429,
                },
            ]
        )
        machine = {
            "generated_at": observed_at,
            "target": "prod",
            "base_url": "https://api.costflowx.com/business-api",
            "checks": checks,
            "blocking_failures": [],
            "ready": True,
            "admin_username": "admin",
            "editor_username": "editor",
            "full_entry_smoke": payload["full_entry_smoke"],
            "formal_validation": {
                "schema": "costflow.production_smoke_machine.v1",
                "required_static_checks": sorted(PRODUCTION_SMOKE_REQUIRED_STATIC_CHECKS),
                "passed": True,
                "failures": [],
            },
        }
        artifact.write_text(json.dumps(machine), encoding="utf-8")
        payload["artifacts"][0]["sha256"] = hashlib.sha256(artifact.read_bytes()).hexdigest()
    if evidence_type == "public_ingress_cutover":
        production_smoke = tmp_path / "production_smoke.json"
        assert production_smoke.is_file()
        gate_artifacts = [
            {
                "label": "production_smoke",
                "path": str(production_smoke),
                "sha256": hashlib.sha256(production_smoke.read_bytes()).hexdigest(),
            }
        ]
        sequence = [
            {"stage": stage, "operation": operation}
            for stage, operation in (
                ("snapshot_before", "verify_reopened"),
                ("close_initial", "close"),
                ("readback_closed", "verify_reopened"),
                ("reopen", "reopen"),
                ("readback_reopened", "verify_reopened"),
                ("close_final", "close"),
                ("readback_final_closed", "verify_reopened"),
            )
        ]
        provider = tmp_path / "public-ingress-provider_sequence.machine-artifact"
        provider.write_text(
            json.dumps(
                {
                    "schema": "costflow.public_8443_provider_sequence.v1",
                    "sequence": sequence,
                    "sequence_completed": True,
                    "blocking_failures": [],
                    "provider_state_interpreted": False,
                    "requires_snapshot_probe_verifier": True,
                }
            ),
            encoding="utf-8",
        )
        gate_artifacts.append(
            {
                "label": "provider_sequence",
                "path": str(provider),
                "sha256": hashlib.sha256(provider.read_bytes()).hexdigest(),
            }
        )
        public_rules = [
            {
                "rule_identity": "legacy-public-https",
                "sources": ["0.0.0.0/0", "::/0"],
                "port": 8443,
                "protocol": "tcp",
                "enabled": True,
            }
        ]
        closed_rules = [{**public_rules[0], "enabled": False}]
        for label, phase, rules in (
            ("before_snapshot", "before", public_rules),
            ("initial_closed_snapshot", "initial_closed", closed_rules),
            ("reopened_snapshot", "reopened", public_rules),
            ("final_closed_snapshot", "final_closed", closed_rules),
        ):
            gate_artifact = tmp_path / f"public-ingress-{label}.machine-artifact"
            gate_artifact.write_text(
                json.dumps(
                    {
                        "schema": "costflow.public_8443_ingress_snapshot.v1",
                        "phase": phase,
                        "public_ingress_rules": rules,
                    }
                ),
                encoding="utf-8",
            )
            gate_artifacts.append(
                {
                    "label": label,
                    "path": str(gate_artifact),
                    "sha256": hashlib.sha256(gate_artifact.read_bytes()).hexdigest(),
                }
            )
        for label, reachable in (
            ("initial_closed_probe", False),
            ("reopened_probe", True),
            ("final_closed_probe", False),
        ):
            gate_artifact = tmp_path / f"public-ingress-{label}.machine-artifact"
            gate_artifact.write_text(
                json.dumps(
                    {
                        "schema": "costflow.public_ingress_probe.v1",
                        "terminal_status": "passed",
                        "ready": True,
                        "network_origin": "external",
                        "legacy_tcp": {
                            "host": "124.223.205.189",
                            "port": 8443,
                            "reachable": reachable,
                        },
                        "domain_https": {
                            "observed_at": "2026-07-14T01:00:00Z",
                            "urls": DOMAIN_HEALTH_URLS,
                            "system_public_ca": True,
                            "hostname_verified": True,
                            "results": {
                                name: {
                                    "url": url,
                                    "status_code": 200,
                                    "passed": True,
                                }
                                for name, url in DOMAIN_HEALTH_URLS.items()
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            gate_artifacts.append(
                {
                    "label": label,
                    "path": str(gate_artifact),
                    "sha256": hashlib.sha256(gate_artifact.read_bytes()).hexdigest(),
                }
            )
        for label in ("rollback_plan", "rollback_validation"):
            gate_artifact = tmp_path / f"public-ingress-{label}.machine-artifact"
            gate_artifact.write_text(label, encoding="utf-8")
            gate_artifacts.append(
                {
                    "label": label,
                    "path": str(gate_artifact),
                    "sha256": hashlib.sha256(gate_artifact.read_bytes()).hexdigest(),
                }
            )
        payload["artifacts"] = gate_artifacts
        payload["blocking_failures"] = []
        payload["public_ingress_cutover"] = {
            "schema": "costflow.public_ingress_cutover.v1",
            "production_smoke_sha256": hashlib.sha256(production_smoke.read_bytes()).hexdigest(),
            "public_rule_identities": ["legacy-public-https"],
            "original_public_rules_sha256": "c" * 64,
            "legacy_public_endpoint": {"host": "124.223.205.189", "port": 8443},
            "public_8443_open_before": True,
            "public_8443_open_after": False,
            "other_public_ingress_unchanged": True,
            "internal_container_network_unchanged": True,
            "reopened_snapshot_matches_before": True,
            "final_closed_snapshot_matches_initial": True,
            "provider_sequence_completed": True,
            "initial_close_unreachable": True,
            "reopen_reachable": True,
            "final_close_unreachable": True,
            "legacy_public_endpoint_reachable": False,
            "new_domain_full_entry_healthy": True,
            "failure_reopen_required": False,
            "failure_reopen_proven": False,
            "external_probe_distinct_machine": True,
            "reopen_plan_preserved": True,
            "legacy_2_2_1_transition_retained": False,
        }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _prepared_evidence(tmp_path: Path) -> dict[str, Path]:
    release_dir = tmp_path / "release"
    module = _load_promotion_module()
    scenario, gate, binding = _write_business_release_evidence(tmp_path)
    evidence = {
        key: _write_bound_evidence(tmp_path, key)
        for key in GENERIC_PREPARED_EVIDENCE_TYPES
        if key not in PRE_SIGN_EVIDENCE_TYPES
    }
    pre_sign_evidence = _write_pre_sign_evidence(
        tmp_path,
        scenario=scenario,
        gate=gate,
        binding=binding,
    )
    evidence.update(pre_sign_evidence)
    signed_build = release_dir / "signed-build-2.2.2.json"
    signed_build.write_text(
        json.dumps(
            module.build_signed_build_manifest(
                release_dir,
                version="2.2.2",
                source_commit=binding["commit"],
                source_tree=binding["tree"],
                build_invocation_id="1" * 32,
                business_scenario_path=scenario,
                business_gate_path=gate,
                evidence_paths=pre_sign_evidence,
                signer_thumbprint="B" * 40,
            )
        ),
        encoding="utf-8",
    )
    with zipfile.ZipFile(release_dir / "CostFlow-win-Portable.zip") as archive:
        launched_hash = hashlib.sha256(archive.read("current/CostFlow.exe")).hexdigest()
    launched_path = "C:/Program Files/CostFlow/CostFlow.exe"
    launched_pid = 1234
    process_receipt = _write_signed_gui_process_receipt(
        tmp_path,
        binding=binding,
        image_path=launched_path,
        image_sha256=launched_hash,
        pid=launched_pid,
    )
    signed_gui = tmp_path / "signed_gui_acceptance.json"
    signed_gui.write_text(
        json.dumps(
            {
                "schema": "costflow.signed_gui_acceptance.v1",
                "evidence_type": "signed_gui_acceptance",
                "release_version": "2.2.2",
                "terminal_status": "passed",
                "ready": True,
                "binding": binding,
                "signer_thumbprint": "B" * 40,
                "input_manifest": {
                    "path": str(signed_build.resolve()),
                    "sha256": hashlib.sha256(signed_build.read_bytes()).hexdigest(),
                },
                "version_identity": {
                    "about_version": "2.2.2",
                    "installer_version": "2.2.2",
                },
                "checks": _signed_gui_checks(),
                "process_receipt": {
                    "path": str(process_receipt.resolve()),
                    "size": process_receipt.stat().st_size,
                    "sha256": hashlib.sha256(process_receipt.read_bytes()).hexdigest(),
                },
                "launched_image": {
                    "pid": launched_pid,
                    "path": launched_path,
                    "sha256": launched_hash,
                    "expected_sha256": launched_hash,
                    "path_matches_installed": True,
                    "hash_matches_signed_manifest": True,
                    "authenticode_status": "Valid",
                    "signer_thumbprint": "B" * 40,
                    "signature_valid": True,
                    "error": None,
                },
            }
        ),
        encoding="utf-8",
    )
    evidence["signed_build_manifest"] = signed_build
    evidence["signed_gui_acceptance"] = signed_gui
    evidence["actual_launched_image"] = signed_gui
    return evidence


def _controlled_phase8_evidence(tmp_path: Path) -> tuple[dict[str, Path], dict[str, str]]:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    (release_dir / "CostFlow-2.2.1-full.nupkg").write_bytes(b"delta baseline")
    (release_dir / "CostFlow-2.2.2-delta.nupkg").write_bytes(b"delta package")
    feed_path = release_dir / "releases.win.json"
    feed = json.loads(feed_path.read_text(encoding="utf-8"))
    feed["Assets"].append(
        {
            "PackageId": "CostFlow",
            "Version": "2.2.2",
            "Type": "Delta",
            "FileName": "CostFlow-2.2.2-delta.nupkg",
        }
    )
    feed_path.write_text(json.dumps(feed), encoding="utf-8")

    scenario, gate, historical_binding = _write_business_release_evidence(tmp_path)
    historical = _write_pre_sign_evidence(
        tmp_path,
        scenario=scenario,
        gate=gate,
        binding=historical_binding,
    )
    candidate_payload = json.loads(historical["candidate_behavior"].read_text(encoding="utf-8"))
    candidate_payload["release_binding"] = {
        **candidate_payload["release_binding"],
        "commit": "7" * 40,
        "tree": "8" * 40,
        "source_archive_path": str((tmp_path / "frozen-candidate-source.tar").resolve()),
        "source_archive_sha256": "6" * 64,
        "database_fingerprint": "5" * 64,
    }
    historical["candidate_behavior"].write_text(json.dumps(candidate_payload), encoding="utf-8")
    current_archive = tmp_path / "current-source.tar"
    current_archive.write_bytes(b"current controlled source")
    current_binding = {
        **historical_binding,
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": str(current_archive.resolve()),
        "source_archive_sha256": hashlib.sha256(current_archive.read_bytes()).hexdigest(),
        "database_fingerprint": "9" * 64,
    }
    p_identity = tmp_path / "gate-p.json"
    t_identity = tmp_path / "gate-t.json"
    for path in (p_identity, t_identity):
        path.write_text(
            json.dumps(
                {
                    "head": current_binding["commit"],
                    "tree": current_binding["tree"],
                    "tracked_dirty_count": 0,
                }
            ),
            encoding="utf-8",
        )

    def descriptor(path: Path) -> dict[str, object]:
        return {
            "path": str(path.resolve()),
            "size": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }

    full_gate = tmp_path / "current-full-quality-gate.json"
    full_gate.write_text(
        json.dumps(
            {
                "schema": "costflow.full_quality_gate.v1",
                "formal": False,
                "ready": False,
                "terminal_status": "passed_non_formal",
                "aggregate_exit_code": 0,
                "worktree_clean": True,
                "sections": [
                    {"name": name, "gating": True, "passed": True}
                    for name in ("compile", "pytest", "ruff", "generated_docs")
                ],
                "phase7s_identity": {
                    "P": {
                        "manifest": {
                            **descriptor(p_identity),
                            "bytes": p_identity.stat().st_size,
                        }
                    },
                    "T": {
                        "manifest": {
                            **descriptor(t_identity),
                            "bytes": t_identity.stat().st_size,
                        }
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    action_inventory = tmp_path / "current-action-inventory.json"
    actions = [
        {
            "receipt_id": f"receipt-{index:02d}",
            "category": "controlled_release",
            "operation_id": f"operation:{index:02d}",
            "semantic_control_id": f"control:{index:02d}",
        }
        for index in range(41)
    ]
    actions[1]["operation_id"] = actions[0]["operation_id"]
    actions[1]["semantic_control_id"] = actions[0]["semantic_control_id"]
    action_inventory.write_text(
        json.dumps(
            {
                "schema": "costflow.signed_gui_action_manifest.v1",
                "actions": actions,
                "content_sha256": _canonical_sha256(
                    {
                        "schema": "costflow.signed_gui_action_manifest.v1",
                        "actions": actions,
                    }
                ),
            }
        ),
        encoding="utf-8",
    )
    signed_build = release_dir / "signed-build-2.2.2.json"
    signed_build.write_text(
        json.dumps(
            module.build_controlled_signed_build_manifest(
                release_dir,
                version="2.2.2",
                source_commit=current_binding["commit"],
                source_tree=current_binding["tree"],
                source_archive_path=current_archive,
                database_fingerprint=current_binding["database_fingerprint"],
                build_invocation_id="3" * 32,
                business_scenario_path=scenario,
                business_gate_path=gate,
                evidence_paths={**historical, "full_gate": full_gate},
                candidate_action_inventory_path=action_inventory,
                signer_thumbprint="B" * 40,
            )
        ),
        encoding="utf-8",
    )
    with zipfile.ZipFile(release_dir / "CostFlow-win-Portable.zip") as archive:
        launched_hash = hashlib.sha256(archive.read("current/CostFlow.exe")).hexdigest()
    process_receipt = _write_signed_gui_process_receipt(
        tmp_path,
        binding=current_binding,
        image_path="C:/Program Files/CostFlow/CostFlow.exe",
        image_sha256=launched_hash,
        pid=4321,
        controlled_actions=actions,
    )
    signed_gui = tmp_path / "controlled-signed-gui.json"
    signed_gui.write_text(
        json.dumps(
            {
                "schema": "costflow.signed_gui_acceptance.v1",
                "evidence_type": "signed_gui_acceptance",
                "release_version": "2.2.2",
                "terminal_status": "passed",
                "ready": True,
                "execution_boundary": "repository_external",
                "internal_product_driver": False,
                "binding": current_binding,
                "signer_thumbprint": "B" * 40,
                "input_manifest": descriptor(signed_build),
                "version_identity": {
                    "about_version": "2.2.2",
                    "installer_version": "2.2.2",
                },
                "checks": _signed_gui_checks(),
                "process_receipt": descriptor(process_receipt),
                "launched_image": {
                    "pid": 4321,
                    "path": "C:/Program Files/CostFlow/CostFlow.exe",
                    "sha256": launched_hash,
                    "expected_sha256": launched_hash,
                    "path_matches_installed": True,
                    "hash_matches_signed_manifest": True,
                    "authenticode_status": "Valid",
                    "signer_thumbprint": "B" * 40,
                    "signature_valid": True,
                    "error": None,
                },
            }
        ),
        encoding="utf-8",
    )
    evidence = {
        **historical,
        "full_gate": full_gate,
        "signed_build_manifest": signed_build,
        "actual_launched_image": signed_gui,
        "signed_gui_acceptance": signed_gui,
    }
    return evidence, current_binding


def test_r0_qt_reliability_runner_freezes_exact_sample_contract() -> None:
    from scripts import r0_qt_reliability as r0

    assert r0.TARGET_NODE.endswith(
        "test_perform_qt_action_drives_ramp_form_file_and_preview_cancel"
    )
    assert r0.FIXED_SAMPLE_COUNTS == {
        "diagnose-ownership": 10,
        "verify-ownership": 10,
        "diagnose-causal": 10,
        "verify-causal": 10,
        "qualify-exact": 300,
        "qualify-module": 30,
        "qualify-gate-b-normal": 20,
        "qualify-gate-b-load": 20,
    }
    assert r0.DIAGNOSTIC_PROBE_SECONDS == 5.0
    assert r0.SAMPLE_HARD_CAP_SECONDS > 120.0


def test_r0_qt_reliability_runner_uses_real_pytest_and_gate_b_paths(tmp_path: Path) -> None:
    from scripts import r0_qt_reliability as r0

    ownership, ownership_junit = r0._command_for("verify-ownership", tmp_path)
    exact, junit = r0._command_for("qualify-exact", tmp_path)
    gate_b, gate_junit = r0._command_for("qualify-gate-b-normal", tmp_path)

    assert ownership[:4] == [sys.executable, "-m", "pytest", "-q"]
    assert r0.TARGET_NODE in ownership
    assert ownership_junit == tmp_path / "pytest.junit.xml"
    assert exact[:4] == [sys.executable, "-m", "pytest", "-q"]
    assert r0.TARGET_NODE in exact
    assert junit == tmp_path / "pytest.junit.xml"
    assert gate_b[:2] == [sys.executable, "scripts/phase7s_pytest_lanes.py"]
    assert gate_b[gate_b.index("--lane") + 1] == "b"
    assert gate_junit is None


def _retired_phase7s_identity_policy_separates_shipping_and_tooling_roles() -> None:
    from scripts.phase7s_identity import classify_tracked_paths

    tracked = [
        "CostFlow.py",
        "business_api/app.py",
        "business_api/sql/043_phase7_read_plan_indexes.sql",
        "business_api/performance_evidence_binding.py",
        "scripts/check.ps1",
        "tests/test_release_222_contract.py",
        "velopack_poc/InstallCert.ps1",
        "velopack_poc/hello_world.py",
    ]

    product, tooling = classify_tracked_paths(tracked)

    assert product == [
        "CostFlow.py",
        "business_api/app.py",
        "business_api/sql/043_phase7_read_plan_indexes.sql",
        "velopack_poc/InstallCert.ps1",
    ]
    assert tooling == [
        "business_api/performance_evidence_binding.py",
        "scripts/check.ps1",
        "tests/test_release_222_contract.py",
        "velopack_poc/hello_world.py",
    ]
    assert set(product).isdisjoint(tooling)
    assert sorted(product + tooling) == sorted(tracked)


def _retired_phase7s_lane_contract_is_shared_by_local_and_ci() -> None:
    from scripts.phase7s_pytest_lanes import (
        LANE_PYTEST_ARGS,
        LaneConfigurationError,
        collected_lane_modules,
        identity_hashes_match,
        postgres_binding_mode,
    )

    assert LANE_PYTEST_ARGS == {
        "a": (
            "--strict-markers",
            "-n",
            "8",
            "--dist",
            "loadfile",
            "--max-worker-restart=0",
            "-m",
            "gate_a",
        ),
        "b": ("--strict-markers", "-m", "gate_b"),
        "c": ("--strict-markers", "-m", "gate_c"),
    }
    assert postgres_binding_mode(runtime_dsn="", admin_dsn="") == "missing_dsn"
    assert (
        postgres_binding_mode(
            runtime_dsn="postgresql://runtime/db", admin_dsn="postgresql://admin/db"
        )
        == "explicit_dsn"
    )
    with pytest.raises(LaneConfigurationError, match="both.*DSN"):
        postgres_binding_mode(runtime_dsn="postgresql://runtime/db", admin_dsn="")
    before = {
        "P": {"identity_sha256": "a" * 64, "manifest": {"path": "before/P.json"}},
        "T": {"identity_sha256": "b" * 64, "manifest": {"path": "before/T.json"}},
    }
    after = {
        "P": {"identity_sha256": "a" * 64, "manifest": {"path": "after/P.json"}},
        "T": {"identity_sha256": "b" * 64, "manifest": {"path": "after/T.json"}},
    }
    assert identity_hashes_match(before, after)
    after["T"]["identity_sha256"] = "c" * 64
    assert not identity_hashes_match(before, after)
    assert collected_lane_modules(
        """
        tests/test_tls.py::test_handshake
        tests/test_qt.py::test_first
        tests/test_qt.py::test_second[param]
        3/3 tests collected (2 deselected) in 0.10s
        """
    ) == ("tests/test_tls.py", "tests/test_qt.py")

    markers = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"][
        "pytest"
    ]["ini_options"]["markers"]
    assert any(marker.startswith("gate_a:") for marker in markers)
    assert any(marker.startswith("gate_b:") for marker in markers)
    assert any(marker.startswith("gate_c:") for marker in markers)
    runner_call = "python scripts/phase7s_pytest_lanes.py --lane all --evidence-dir"
    assert runner_call in (ROOT / "scripts/check.ps1").read_text(encoding="utf-8-sig")
    assert runner_call in (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")


def test_quality_lane_runner_supports_the_documented_script_entrypoint() -> None:
    completed = subprocess.run(
        [sys.executable, "scripts/phase7s_pytest_lanes.py", "--help"],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "--lane" in completed.stdout
    assert "--require-postgres" in completed.stdout


def _retired_check_ps1_runs_one_shared_three_lane_suite() -> None:
    text = (ROOT / "scripts" / "check.ps1").read_text(encoding="utf-8-sig")

    lane_lines = [
        line.strip()
        for line in text.splitlines()
        if "python scripts/phase7s_pytest_lanes.py" in line
    ]

    assert "python -m compileall -q business_api costflow scripts tests CostFlow.py" in text
    assert lane_lines == [
        "python scripts/phase7s_pytest_lanes.py --lane all --evidence-dir $pytestEvidenceRoot"
    ]
    assert "maxfail" not in text.lower()
    assert 'Write-Host "pytest lanes exited $pytestExit" -ForegroundColor Red' in text
    assert "$pytestExit -ne 0" in text
    assert "exit 1" not in text
    assert "exit $aggregateExit" in text
    assert "Quality gate FAILED after all sections completed." in text


def _retired_check_ps1_writes_formal_quality_evidence_outside_repo() -> None:
    text = (ROOT / "scripts" / "check.ps1").read_text(encoding="utf-8-sig")

    for parameter in (
        "$EvidenceDir",
        "$SourceArchivePath",
        "$CanonicalSnapshotPath",
        "$MigrationLedgerPath",
        "$FixtureManifestPath",
        "$RuntimeManifestPath",
        "$OracleProfilePath",
        "$BusinessScenarioPath",
        "$BusinessGatePath",
    ):
        assert parameter in text
    assert "quality evidence directory must be outside the repository" in text
    assert 'Join-Path $evidenceRoot "pytest-lanes"' in text
    assert 'Join-Path $pytestEvidenceRoot "phase7s-pytest-lanes.json"' in text
    assert 'Join-Path $evidenceRoot "quality-gate.stdout.txt"' in text
    assert 'schema = "costflow.full_quality_gate.v1"' in text
    assert "commands = @($commandReceipts)" in text
    assert "exit_code = $ExitCode" in text
    assert "arguments = @($Arguments)" in text
    assert "load_business_performance_binding" in text
    assert text.index("load_business_performance_binding") < text.index("python -m compileall")
    assert "$receiptHostValidation = $formalBusiness.host_validation" in text
    assert "business_host_validation = $receiptHostValidation" in text
    for field in (
        "release_version",
        "source_archive_path",
        "source_archive_sha256",
        "migration_ledger_hash",
        "canonical_snapshot_sha256",
        "fixture_manifest_sha256",
        "runtime_manifest_sha256",
        "oracle_profile_hash",
        "database_fingerprint",
    ):
        assert field in text
    assert "git rev-parse HEAD" in text
    assert "git rev-parse 'HEAD^{tree}'" in text
    assert "[System.Security.Cryptography.SHA256]::Create()" in text
    assert "sha256 = File-Sha256 $resolved" in text
    assert 'Join-Path $evidenceRoot "full-quality-gate.json"' in text
    assert "New-Object System.Text.UTF8Encoding($false)" in text
    assert "[System.IO.File]::WriteAllText($receiptPath, $receiptJson, $utf8NoBom)" in text
    assert "Set-Content -LiteralPath $receiptPath -Encoding UTF8" not in text
    assert "Remove-Item $pytestReport" not in text
    for environment_variable in (
        "COSTFLOW_QUALITY_EVIDENCE_DIR",
        "COSTFLOW_QUALITY_SOURCE_ARCHIVE",
        "COSTFLOW_QUALITY_CANONICAL_SNAPSHOT",
        "COSTFLOW_QUALITY_MIGRATION_LEDGER",
        "COSTFLOW_QUALITY_FIXTURE_MANIFEST",
        "COSTFLOW_QUALITY_RUNTIME_MANIFEST",
        "COSTFLOW_QUALITY_ORACLE_PROFILE",
        "COSTFLOW_QUALITY_BUSINESS_SCENARIO",
        "COSTFLOW_QUALITY_BUSINESS_GATE",
    ):
        assert environment_variable in text
    assert "partial formal quality binding configuration" in text
    assert "$formalMode = $true" in text
    assert 'planned_command = "powershell -File scripts/check.ps1"' in text
    assert "aggregate_exit_code = $aggregateExit" in text
    assert "sections = @($sectionResults)" in text
    assert "formal = $formalMode" in text
    assert "ready = ($formalMode -and $aggregateExit -eq 0)" in text


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell 5.1 contract")
def _retired_check_ps1_collects_all_failures_and_writes_nonformal_receipt(
    tmp_path: Path,
) -> None:
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    log_path = tmp_path / "python-commands.log"
    evidence_dir = tmp_path / "quality-evidence"
    fake_python = tmp_path / "fake_quality_python.py"
    fake_python.write_text(
        """
from __future__ import annotations

import os
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["COSTFLOW_FAKE_QUALITY_LOG"]).open("a", encoding="utf-8") as handle:
    handle.write(" ".join(args) + "\\n")

if args and args[0].endswith("business-binding-preflight.py"):
    Path(args[-1]).write_text(
        os.environ["COSTFLOW_FAKE_PREFLIGHT_JSON"] + "\\n",
        encoding="utf-8",
    )
    raise SystemExit(0)
if args and args[0] == "scripts/phase7s_pytest_lanes.py":
    evidence_root = Path(args[args.index("--evidence-dir") + 1])
    exit_code = int(os.environ["COSTFLOW_FAKE_PYTEST_EXIT"])
    for lane in ("a", "b", "c"):
        lane_root = evidence_root / f"lane-{lane}"
        lane_root.mkdir(parents=True, exist_ok=True)
        lane_root.joinpath("pytest.junit.xml").write_text(
            (
                f'<testsuites tests="1" failures="{int(exit_code != 0)}" '
                'errors="0" skipped="0"></testsuites>\\n'
            ),
            encoding="utf-8",
        )
    evidence_root.joinpath("phase7s-pytest-lanes.json").write_text(
        __import__("json").dumps(
            {
                "schema": "costflow.phase7s.pytest_lanes.v1",
                "ready": exit_code == 0,
                "canonical_plan": {"canonical_sha256": "c" * 64},
                "P": {"identity_sha256": "d" * 64},
                "T": {"identity_sha256": "e" * 64},
            }
        ),
        encoding="utf-8",
    )
    raise SystemExit(exit_code)
if args[:2] == ["-m", "compileall"]:
    raise SystemExit(int(os.environ["COSTFLOW_FAKE_COMPILE_EXIT"]))
if args[:3] == ["-m", "ruff", "format"]:
    raise SystemExit(int(os.environ["COSTFLOW_FAKE_RUFF_FORMAT_EXIT"]))
if args[:4] == ["-m", "ruff", "check", "tests"]:
    raise SystemExit(int(os.environ["COSTFLOW_FAKE_RUFF_CHECK_EXIT"]))
if args and args[0] == "scripts/gen_docs.py":
    raise SystemExit(int(os.environ["COSTFLOW_FAKE_DOCS_EXIT"]))
if args[:4] == ["-m", "ruff", "check", "."]:
    raise SystemExit(int(os.environ["COSTFLOW_FAKE_ADVISORY_EXIT"]))
raise SystemExit(99)
""".lstrip(),
        encoding="utf-8",
    )
    (fake_bin / "python.cmd").write_text(
        f'@"{sys.executable}" "{fake_python}" %*\n',
        encoding="utf-8",
    )
    fake_git = tmp_path / "fake_quality_git.py"
    fake_git.write_text(
        """
from __future__ import annotations

import os
import sys

args = sys.argv[1:]
if args[:2] == ["status", "--porcelain"]:
    raise SystemExit(0)
if args == ["rev-parse", "HEAD"]:
    print(os.environ["COSTFLOW_FAKE_HEAD"])
    raise SystemExit(0)
if len(args) == 2 and args[0] == "rev-parse" and args[1].startswith("HEAD"):
    print(os.environ["COSTFLOW_FAKE_TREE"])
    raise SystemExit(0)
raise SystemExit(98)
""".lstrip(),
        encoding="utf-8",
    )
    (fake_bin / "git.cmd").write_text(
        f'@"{sys.executable}" "{fake_git}" %*\n',
        encoding="utf-8",
    )
    env = os.environ.copy()
    for name in tuple(env):
        if name.startswith("COSTFLOW_QUALITY_"):
            env.pop(name)
    env.update(
        {
            "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
            "PSExecutionPolicyPreference": "Bypass",
            "COSTFLOW_QUALITY_EVIDENCE_DIR": str(evidence_dir),
            "COSTFLOW_FAKE_QUALITY_LOG": str(log_path),
            "COSTFLOW_FAKE_COMPILE_EXIT": "11",
            "COSTFLOW_FAKE_PYTEST_EXIT": "12",
            "COSTFLOW_FAKE_RUFF_CHECK_EXIT": "14",
            "COSTFLOW_FAKE_RUFF_FORMAT_EXIT": "15",
            "COSTFLOW_FAKE_DOCS_EXIT": "16",
            "COSTFLOW_FAKE_ADVISORY_EXIT": "17",
            "COSTFLOW_FAKE_HEAD": "a" * 40,
            "COSTFLOW_FAKE_TREE": "b" * 40,
        }
    )

    completed = subprocess.run(
        ["powershell.exe", "-File", "scripts/check.ps1"],
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=180,
    )

    assert completed.returncode == 1, completed.stdout + completed.stderr
    commands = log_path.read_text(encoding="utf-8")
    for expected in (
        "-m compileall",
        "scripts/phase7s_pytest_lanes.py --lane all --evidence-dir",
        "-m ruff check tests",
        "-m ruff format --check tests",
        "scripts/gen_docs.py --check",
        "-m ruff check . --statistics",
    ):
        assert expected in commands
    receipt_path = evidence_dir / "full-quality-gate.json"
    assert receipt_path.is_file(), completed.stdout + completed.stderr
    receipt = json.loads(receipt_path.read_text("utf-8"))
    assert receipt["schema"] == "costflow.full_quality_gate.v1"
    assert receipt["formal"] is False
    assert receipt["ready"] is False
    assert receipt["terminal_status"] == "failed"
    assert receipt["planned_command"] == "powershell -File scripts/check.ps1"
    assert receipt["aggregate_exit_code"] == 1
    sections = {item["name"]: item for item in receipt["sections"]}
    assert sections["compile"]["exit_codes"] == {"compileall": 11}
    assert sections["pytest"]["exit_codes"] == {
        "lanes": 12,
        "receipt_validation": 0,
    }
    assert sections["ruff"]["exit_codes"] == {"check": 14, "format_check": 15}
    assert sections["generated_docs"]["exit_codes"] == {"gen_docs_check": 16}
    assert sections["advisory_lint"]["exit_codes"] == {"ruff_statistics": 17}
    assert receipt["stdout"]["sha256"]
    assert receipt["pytest_lanes"]["sha256"]
    assert receipt["phase7s_identity"]["P"]["identity_sha256"] == "d" * 64
    assert receipt["phase7s_identity"]["T"]["identity_sha256"] == "e" * 64
    assert len(receipt["junit"]) == 3
    assert all(item["sha256"] for item in receipt["junit"])

    artifacts = {
        "COSTFLOW_QUALITY_SOURCE_ARCHIVE": tmp_path / "source.zip",
        "COSTFLOW_QUALITY_CANONICAL_SNAPSHOT": tmp_path / "snapshot.json",
        "COSTFLOW_QUALITY_MIGRATION_LEDGER": tmp_path / "migrations.json",
        "COSTFLOW_QUALITY_FIXTURE_MANIFEST": tmp_path / "fixtures.json",
        "COSTFLOW_QUALITY_RUNTIME_MANIFEST": tmp_path / "runtime.json",
        "COSTFLOW_QUALITY_ORACLE_PROFILE": tmp_path / "oracle.json",
        "COSTFLOW_QUALITY_BUSINESS_SCENARIO": tmp_path / "scenario.json",
        "COSTFLOW_QUALITY_BUSINESS_GATE": tmp_path / "gate.json",
    }
    for index, artifact in enumerate(artifacts.values(), start=1):
        artifact.write_bytes(f"formal-artifact-{index}\n".encode())
    source_archive = artifacts["COSTFLOW_QUALITY_SOURCE_ARCHIVE"].resolve()
    formal_binding = {
        "release_version": "2.2.2",
        "commit": env["COSTFLOW_FAKE_HEAD"],
        "tree": env["COSTFLOW_FAKE_TREE"],
        "source_archive_path": str(source_archive),
        "source_archive_sha256": hashlib.sha256(source_archive.read_bytes()).hexdigest(),
        "migration_ledger_hash": hashlib.sha256(
            artifacts["COSTFLOW_QUALITY_MIGRATION_LEDGER"].read_bytes()
        ).hexdigest(),
        "canonical_snapshot_sha256": hashlib.sha256(
            artifacts["COSTFLOW_QUALITY_CANONICAL_SNAPSHOT"].read_bytes()
        ).hexdigest(),
        "fixture_manifest_sha256": hashlib.sha256(
            artifacts["COSTFLOW_QUALITY_FIXTURE_MANIFEST"].read_bytes()
        ).hexdigest(),
        "runtime_manifest_sha256": hashlib.sha256(
            artifacts["COSTFLOW_QUALITY_RUNTIME_MANIFEST"].read_bytes()
        ).hexdigest(),
        "oracle_profile_hash": hashlib.sha256(
            artifacts["COSTFLOW_QUALITY_ORACLE_PROFILE"].read_bytes()
        ).hexdigest(),
        "database_fingerprint": "d" * 64,
    }
    formal_evidence_dir = tmp_path / "formal-quality-evidence"
    formal_env = env.copy()
    formal_env.update({name: str(path) for name, path in artifacts.items()})
    formal_env.update(
        {
            "COSTFLOW_QUALITY_EVIDENCE_DIR": str(formal_evidence_dir),
            "COSTFLOW_FAKE_PREFLIGHT_JSON": json.dumps(
                {
                    "binding": formal_binding,
                    "host_validation": {"ready": True},
                }
            ),
            "COSTFLOW_FAKE_COMPILE_EXIT": "0",
            "COSTFLOW_FAKE_PYTEST_EXIT": "0",
            "COSTFLOW_FAKE_RUFF_CHECK_EXIT": "0",
            "COSTFLOW_FAKE_RUFF_FORMAT_EXIT": "0",
            "COSTFLOW_FAKE_DOCS_EXIT": "0",
            "COSTFLOW_FAKE_ADVISORY_EXIT": "0",
        }
    )

    formal_completed = subprocess.run(
        ["powershell.exe", "-File", "scripts/check.ps1"],
        cwd=ROOT,
        env=formal_env,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert formal_completed.returncode == 0, formal_completed.stdout + formal_completed.stderr
    formal_receipt_path = formal_evidence_dir / "full-quality-gate.json"
    assert formal_receipt_path.is_file()
    formal_receipt = json.loads(formal_receipt_path.read_text(encoding="utf-8"))
    assert formal_receipt["formal"] is True
    assert formal_receipt["ready"] is True
    assert formal_receipt["terminal_status"] == "passed"
    assert formal_receipt["aggregate_exit_code"] == 0
    assert formal_receipt["binding"] == formal_binding
    assert formal_receipt["worktree_clean"] is True
    formal_sections = {item["name"]: item for item in formal_receipt["sections"]}
    assert formal_sections["binding_preflight"]["passed"] is True
    assert formal_sections["binding_postflight"]["passed"] is True

    partial_evidence_dir = tmp_path / "partial-quality-evidence"
    partial_env = env.copy()
    for name in artifacts:
        partial_env.pop(name, None)
    partial_env.update(
        {
            "COSTFLOW_QUALITY_EVIDENCE_DIR": str(partial_evidence_dir),
            "COSTFLOW_QUALITY_SOURCE_ARCHIVE": str(source_archive),
        }
    )
    partial_completed = subprocess.run(
        ["powershell.exe", "-File", "scripts/check.ps1"],
        cwd=ROOT,
        env=partial_env,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert partial_completed.returncode == 1
    assert "partial formal quality binding configuration" in (
        partial_completed.stdout + partial_completed.stderr
    )
    assert not partial_evidence_dir.exists()


def test_quality_lane_contract_is_shared_by_local_and_ci() -> None:
    from scripts.phase7s_pytest_lanes import (
        DEFAULT_WORKERS,
        LANE_PYTEST_ARGS,
        LaneConfigurationError,
        collected_lane_modules,
        postgres_binding_mode,
    )

    assert LANE_PYTEST_ARGS == {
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
    assert postgres_binding_mode(runtime_dsn="", admin_dsn="") == "missing_dsn"
    assert (
        postgres_binding_mode(
            runtime_dsn="postgresql://runtime/db",
            admin_dsn="postgresql://admin/db",
        )
        == "explicit_dsn"
    )
    with pytest.raises(LaneConfigurationError, match="both.*DSN"):
        postgres_binding_mode(runtime_dsn="postgresql://runtime/db", admin_dsn="")
    with pytest.raises(LaneConfigurationError, match="required"):
        postgres_binding_mode(runtime_dsn="", admin_dsn="", require_postgres=True)
    assert collected_lane_modules(
        """
        tests/test_tls.py::test_handshake
        tests/test_qt.py::test_first
        tests/test_qt.py::test_second[param]
        3/3 tests collected (2 deselected) in 0.10s
        """
    ) == ("tests/test_tls.py", "tests/test_qt.py")

    markers = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"][
        "pytest"
    ]["ini_options"]["markers"]
    assert any(marker.startswith("gate_a: offline") for marker in markers)
    assert any(marker.startswith("gate_b: serial") for marker in markers)
    assert any(marker.startswith("gate_c: serial") for marker in markers)
    check_text = (ROOT / "scripts/check.ps1").read_text(encoding="utf-8-sig")
    ci_text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "scripts/phase7s_pytest_lanes.py" in check_text
    # CI retains A/B and partitions C across Windows/Linux with an exact-coverage
    # readback. Local check.ps1 still runs all lanes. Neither route includes the
    # separately authorized performance experiments.
    assert 'python scripts/phase7s_pytest_lanes.py --lane a --workers 2 --require-postgres --evidence-dir' in ci_text
    assert 'python scripts/phase7s_pytest_lanes.py --lane b --require-postgres --evidence-dir' in ci_text
    assert 'python scripts/ci_postgres_partition.py --platform windows --output' in ci_text
    assert 'python scripts/ci_postgres_partition.py --platform linux' in ci_text
    assert 'python scripts/ci_postgres_partition.py --verify' in ci_text
    assert 'windows-checks/costflow-c-windows/partition.json linux-recovery/partition.json' in ci_text
    assert "phase7s_identity" not in check_text
    assert "FormalReceipt" not in check_text


def test_check_ps1_uses_compact_product_quality_summary() -> None:
    text = (ROOT / "scripts/check.ps1").read_text(encoding="utf-8-sig")
    release_text = (ROOT / "scripts/release.ps1").read_text(encoding="utf-8-sig")

    assert "[switch]$RequirePostgres" in text
    assert 'schema = "costflow.quality_gate.v2"' in text
    assert 'Join-Path $evidenceRoot "quality-gate.json"' in text
    assert 'Join-Path $pytestEvidenceRoot "pytest-lanes.json"' in text
    assert "aggregate_exit_code = $aggregateExit" in text
    assert "sections = @($sections)" in text
    assert "formal" not in text.lower()
    assert "canonical" not in text.lower()
    assert "COSTFLOW_QUALITY_SOURCE_ARCHIVE" not in text
    assert "exit $aggregateExit" in text
    assert "2.2.3+ accepts -ReleasePhase Build only" in release_text
    assert "scripts/release_226_tail.py" in release_text


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell 5.1 contract")
def test_powershell_51_utf8_writer_emits_no_bom(tmp_path: Path) -> None:
    output = tmp_path / "receipt.json"
    escaped_output = str(output).replace("'", "''")
    command = (
        "$utf8NoBom = New-Object System.Text.UTF8Encoding($false); "
        f"[System.IO.File]::WriteAllText('{escaped_output}', "
        "'{\"ready\":true}', $utf8NoBom)"
    )

    completed = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", command],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert completed.returncode == 0, completed.stderr
    assert output.read_bytes() == b'{"ready":true}'
    assert not output.read_bytes().startswith(b"\xef\xbb\xbf")


def test_promotion_manifest_requires_feed_last_and_hashes_every_asset(tmp_path: Path) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)

    manifest = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
            "source_archive_sha256"
        ],
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )

    assert manifest["ready"] is True
    assert manifest["manifest_type"] == "prepared"
    assert manifest["upload_order"][-1] == "releases.win.json"
    assert manifest["feed_upload_planned_last"] is True
    assert "feed_published_last" not in manifest
    assert len(manifest["assets"]) == 7
    assert all(item["size"] > 0 and len(item["sha256"]) == 64 for item in manifest["assets"])
    assert manifest["source"]["commit"] == "f" * 40
    assert set(manifest["evidence"]) == set(PREPARED_EVIDENCE_TYPES)
    assert all(item["artifacts"] for item in manifest["evidence"].values())
    identity = manifest["version_identity"]
    assert identity["version"] == "2.2.2"
    assert identity["signer_thumbprint"] == "B" * 40
    assert identity["database_migration"]["version"] == max(
        path.name.split("_", 1)[0]
        for path in (ROOT / "business_api" / "sql").glob("[0-9][0-9][0-9]_*.sql")
    )
    assert identity["github_release"] == {
        "repository": "justintanghx/CostFlow",
        "release_version": "2.2.2",
        "tag_name": "v2.2.2",
        "target_commit": "f" * 40,
        "draft": False,
        "prerelease": False,
        "expected_url": ("https://github.com/justintanghx/CostFlow/releases/tag/v2.2.2"),
    }
    hashes = identity["artifact_sha256"]
    assert hashes["portable_exe"] == hashlib.sha256(b"portable executable").hexdigest()
    assert hashes["setup"] == hashlib.sha256(b"setup").hexdigest()
    assert hashes["full_nupkg"] == hashlib.sha256(b"package").hexdigest()
    assert (
        hashes["feed"]
        == hashlib.sha256((release_dir / "releases.win.json").read_bytes()).hexdigest()
    )


def test_promotion_manifest_rejects_metadata_that_references_missing_asset(tmp_path: Path) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    (release_dir / "assets.win.json").write_bytes(
        b'[{"RelativeFileName":"missing.exe","Type":"Installer"}]'
    )

    manifest = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
            "source_archive_sha256"
        ],
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )

    assert manifest["ready"] is False
    assert "metadata references missing release asset: missing.exe" in manifest["issues"]


def test_promotion_rejects_manifest_if_feed_is_not_last(tmp_path: Path) -> None:
    module = _load_promotion_module()
    payload = {
        "schema_version": 2,
        "manifest_type": "prepared",
        "ready": True,
        "release_dir": str(tmp_path),
        "upload_order": ["releases.win.json", "asset.nupkg"],
        "assets": [],
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="feed must be the final upload"):
        module.load_promotion_manifest(path)


def test_required_full_setup_has_a_distinct_promotion_role() -> None:
    module = _load_promotion_module()

    assert module._asset_role(Path("CostFlow-win-Setup.exe"), version="2.2.2") == "setup"
    assert (
        module._asset_role(Path("CostFlow-Full-Setup-2.2.2.exe"), version="2.2.2") == "full_setup"
    )


def test_signed_build_cli_emits_deterministic_sandbox_compatible_manifest(
    tmp_path: Path,
) -> None:
    promotion = _load_promotion_module()
    sandbox = _load_sandbox_module()
    release_dir = tmp_path / "release"
    portable_exe = _write_signed_build_assets(release_dir)
    business_scenario, business_gate, release_binding = _write_business_release_evidence(tmp_path)
    pre_sign_evidence = _write_pre_sign_evidence(
        tmp_path,
        scenario=business_scenario,
        gate=business_gate,
        binding=release_binding,
    )
    common = [
        "signed-build",
        "--release-dir",
        str(release_dir),
        "--version",
        "2.2.2",
        "--source-commit",
        "f" * 40,
        "--source-tree",
        "e" * 40,
        "--build-invocation-id",
        "1" * 32,
        "--business-scenario",
        str(business_scenario),
        "--business-gate",
        str(business_gate),
        "--signer-thumbprint",
        "B" * 40,
    ]
    for evidence_type in PRE_SIGN_EVIDENCE_TYPES:
        common.extend(
            [
                f"--{evidence_type.replace('_', '-')}-evidence",
                str(pre_sign_evidence[evidence_type]),
            ]
        )
    first = release_dir / "signed-build-2.2.2.json"
    second = release_dir / "signed-build-2.2.2-copy.json"

    assert promotion.main([*common, "--json-out", str(first)]) == 0
    assert promotion.main([*common, "--json-out", str(second)]) == 0
    assert first.read_bytes() == second.read_bytes()

    payload = json.loads(first.read_text(encoding="utf-8"))
    formal_business = load_business_performance_binding(
        business_scenario,
        business_gate,
    )
    preflight = promotion.build_signed_build_preflight(
        source_commit=release_binding["commit"],
        source_tree=release_binding["tree"],
        build_invocation_id="1" * 32,
        business_scenario_path=business_scenario,
        business_gate_path=business_gate,
        evidence_paths=pre_sign_evidence,
    )
    assert payload == {
        "schema": "costflow.signed_build.v1",
        "release_version": "2.2.2",
        "build_invocation_id": "1" * 32,
        "asset_set_sha256": payload["asset_set_sha256"],
        "binding": release_binding,
        "business_evidence": formal_business["business_evidence"],
        "business_host_validation": formal_business["host_validation"],
        "required_pre_sign_evidence": preflight["required_evidence"],
        "signer_thumbprint": "B" * 40,
        "artifacts": [
            {
                "label": "setup",
                "path": "CostFlow-win-Setup.exe",
                "size": len(b"signed setup"),
                "sha256": hashlib.sha256(b"signed setup").hexdigest(),
            },
            {
                "label": "portable_zip",
                "path": "CostFlow-win-Portable.zip",
                "size": (release_dir / "CostFlow-win-Portable.zip").stat().st_size,
                "sha256": hashlib.sha256(
                    (release_dir / "CostFlow-win-Portable.zip").read_bytes()
                ).hexdigest(),
            },
            {
                "label": "portable_exe",
                "path": "CostFlow-win-Portable.zip::current/CostFlow.exe",
                "size": len(portable_exe),
                "sha256": hashlib.sha256(portable_exe).hexdigest(),
            },
            {
                "label": "full_nupkg",
                "path": "CostFlow-2.2.2-full.nupkg",
                "size": len(b"full package"),
                "sha256": hashlib.sha256(b"full package").hexdigest(),
            },
            {
                "label": "full_setup",
                "path": "CostFlow-Full-Setup-2.2.2.exe",
                "size": len(b"signed full setup"),
                "sha256": hashlib.sha256(b"signed full setup").hexdigest(),
            },
            {
                "label": "feed",
                "path": "releases.win.json",
                "size": (release_dir / "releases.win.json").stat().st_size,
                "sha256": hashlib.sha256(
                    (release_dir / "releases.win.json").read_bytes()
                ).hexdigest(),
            },
        ],
    }
    assert payload["asset_set_sha256"] == _canonical_sha256(
        {
            "build_invocation_id": "1" * 32,
            "artifacts": payload["artifacts"],
        }
    )

    candidate_for_gui = tmp_path / "candidate-for-signed-gui.json"
    candidate_payload = json.loads(
        pre_sign_evidence["candidate_behavior"].read_text(encoding="utf-8")
    )
    candidate_payload["signed_gui_action_manifest"] = {"schema": "test-only"}
    candidate_payload["signed_gui_input_binding"] = {
        label: {
            "path": str(path.resolve()),
            "size": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        for label, path in {
            "candidate_fixture": tmp_path / "fixture.json",
            "runtime_required_manifest": tmp_path / "runtime.json",
            "operation_manifest": tmp_path / "operation-manifest.json",
        }.items()
    }
    candidate_for_gui.write_text(json.dumps(candidate_payload), encoding="utf-8")
    output = sandbox.write_wsb_config(
        output_path=tmp_path / "CostFlow-2.2.2.wsb",
        repo_root=ROOT,
        release_dir=release_dir,
        evidence_dir=tmp_path / "evidence",
        signed_build_manifest=first,
        candidate_behavior=candidate_for_gui,
        fixture_manifest=tmp_path / "fixture.json",
        runtime_manifest=tmp_path / "runtime.json",
        operation_manifest=tmp_path / "operation-manifest.json",
    )
    assert output.is_file()


def test_release_script_never_mutates_committed_version() -> None:
    text = (ROOT / "scripts" / "release.ps1").read_text(encoding="utf-8-sig")

    # Writing a task's build receipt is not a version-source mutation.
    assert re.findall(r"\[System.IO.File\]::WriteAllText\(\s*([^,\n]+)", text) == ["$manifestPath"]
    assert "__version__ =" not in text
    text = _legacy_release_script(text)
    assert "release_promotion_manifest.py" in text
    assert "git status --porcelain" in text
    assert "--untracked-files=no" not in text
    assert "git rev-parse 'HEAD^{tree}'" in text
    assert 'Join-Path $portableStage ".portable"' in text
    assert "function New-PortableZip" in text
    assert '.Replace("\\", "/")' in text
    assert "$archive.CreateEntry(" in text
    assert "Compress-Archive" not in text
    assert "New-PortableZip -SourceRoot $portableStage -DestinationPath $portableZip" in text
    assert "[switch]$ControlledProductRecovery" in text
    assert "$controlledCommits.Count -ne 2" in text
    assert "$firstControlledCommit -ne $sourceParent" in text
    assert "$secondControlledCommit -ne $sourceCommit.ToLower()" in text
    assert '"costflow/views/cloud_login_dialog.py"' in text
    assert "ControlledRelease Gate P/T must be same-H" in text
    assert "$controlledPaths.Count -ne 0" in text
    assert "controlled-signed-build" in text
    assert "--candidate-action-inventory $CandidateActionInventory" in text
    assert "$controlledPreflight.controlled_release.action_count -ne 41" in text
    assert '[string]$DeltaBaselineNupkgPath = ""' in text
    assert "[switch]$ControlledDeltaRecovery" in text
    assert '$requiredDeltaBaselineVersion = "2.2.1"' in text
    assert "$requiredDeltaBaselineBytes = 173251001" in text
    assert (
        '$requiredDeltaBaselineSha256 = "23040d967ecb41ce7f9a041fcc66f1052436171c53e6dd738a578299a9c0bc28"'
        in text
    )
    assert 'Join-Path $releaseDir "CostFlow-$Version-delta.nupkg"' in text
    assert 'throw "vpk required release asset is missing:' in text
    assert "$deltaFeedEntries.Count -ne 1" in text
    assert 'label = "delta_baseline_full_nupkg"' in text
    assert 'label = "delta_nupkg"' in text
    assert "controlled signed build manifest generation failed" in text
    assert "$controlledManifest.artifacts.Count -ne 8" in text
    assert "$controlledCommits.Count -ne 3" in text
    assert "[switch]$ControlledDeltaRecovery" in text
    assert '$_.FullName -ceq "lib/app/CostFlow.exe"' in text
    assert "$nupkgMainExeEntries.Count -ne 1" in text
    assert "$appDistMainExeSha256 -ne $nupkgMainExeSha256" in text
    assert '$_.FullName -ceq "current/CostFlow.exe"' in text
    assert "$portableEntries.Count -ne 1" in text
    assert "$portableExeSha256 -ne $appDistMainExeSha256" in text
    assert '$preFullSetupSignature.Status -ne "Valid"' in text
    assert "$fullSetupSignature" in text
    assert (
        '[ValidateSet("PreFreeze", "Build", "SignPrepared", "ControlledRelease", "PrepareAndPromote", "PostPromoteFloor", "Finalize", "Terminal")]'
        in text
    )
    assert "--completion-matrix" in text
    assert "--plan-compliance-evidence" in text
    assert "--full-gate-evidence" in text
    assert "--production-smoke-evidence" in text
    assert "--public-ingress-cutover-evidence" in text
    assert "release_promotion_manifest.py terminal" in text
    assert "release_promotion_manifest.py signed-build" in text
    assert '"signed-build-$Version.json"' in text
    assert "--post-promote-evidence" in text
    assert "--github-release-evidence" in text
    assert "--feed-promotion-readback" in text
    assert "--i-understand-min-client-floor" in text
    assert "release_promotion_manifest.py finalize" in text
    assert 'throw "releases.win.json' in text


def test_release_contract_replaces_staging_aggregate_with_explicit_hard_gates() -> None:
    module = _load_promotion_module()

    assert "staging" not in module.PREPARED_EVIDENCE_TYPES
    assert {
        "business_terminal",
        "candidate_behavior",
        "full_cloud_authority",
        "application_restore",
        "current_source_performance",
        "full_gate",
        "signed_build_manifest",
        "actual_launched_image",
        "signed_gui_acceptance",
    }.issubset(module.PREPARED_EVIDENCE_TYPES)


def test_prepared_manifest_accepts_each_explicit_raw_terminal_only_when_same_binding(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    signed_build_payload = json.loads(evidence["signed_build_manifest"].read_text(encoding="utf-8"))
    binding = signed_build_payload["binding"]
    business_gate = evidence["business_terminal"]
    scenario = Path(signed_build_payload["business_evidence"]["scenario"]["path"])

    phase8_out = tmp_path / "phase8-final-evaluator.json"
    phase8_args = [
        "phase8-evaluate",
        "--release-dir",
        str(release_dir),
        "--version",
        "2.2.2",
        "--source-commit",
        binding["commit"],
        "--source-tree",
        binding["tree"],
        "--source-archive-sha256",
        binding["source_archive_sha256"],
        "--signer-thumbprint",
        "B" * 40,
    ]
    for evidence_type in module.PHASE8_FINAL_EVIDENCE_TYPES:
        phase8_args.extend(
            [
                f"--{evidence_type.replace('_', '-')}-evidence",
                str(evidence[evidence_type]),
            ]
        )
    phase8_args.extend(["--json-out", str(phase8_out)])
    assert module.main(phase8_args) == 0
    phase8 = json.loads(phase8_out.read_text(encoding="utf-8"))
    assert phase8["schema"] == "costflow.phase8_final_evaluator.v1"
    assert phase8["terminal_status"] == "passed"
    assert phase8["ready"] is True
    assert set(phase8["evidence"]) == {
        "business",
        "candidate_behavior",
        "full_cloud_authority",
        "application_restore",
        "current_source_performance",
        "quality",
        "signed_build",
        "actual_image",
        "signed_gui_acceptance",
    }

    manifest = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit=binding["commit"],
        source_tree=binding["tree"],
        source_archive_sha256=binding["source_archive_sha256"],
        signer_thumbprint="B" * 40,
        evidence_paths=evidence,
    )

    assert manifest["ready"] is True
    assert manifest["binding"] == binding
    assert manifest["evidence"]["business_terminal"]["path"] == str(business_gate.resolve())
    assert manifest["evidence"]["candidate_behavior"]["schema"].endswith(
        "candidate_behavior.report.v1"
    )
    assert manifest["evidence"]["current_source_performance"]["schema"] == (
        "costflow.current_source_performance.v1"
    )
    assert (
        manifest["evidence"]["current_source_performance"]["event_loop_contract"]
        == _phase7s_event_loop_contract()
    )
    assert (
        Path(manifest["evidence"]["signed_build_manifest"]["path"])
        == evidence["signed_build_manifest"].resolve()
    )
    assert manifest["evidence"]["actual_launched_image"]["launched_image"]["pid"] == 1234
    assert Path(scenario).is_file()


def test_controlled_signed_manifest_reaches_phase8_evaluator_and_tampering_fails_closed(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    evidence, binding = _controlled_phase8_evidence(tmp_path)
    release_dir = tmp_path / "release"

    result = module.build_phase8_final_evaluator(
        release_dir,
        version="2.2.2",
        source_commit=binding["commit"],
        source_tree=binding["tree"],
        source_archive_sha256=binding["source_archive_sha256"],
        signer_thumbprint="B" * 40,
        evidence_paths=evidence,
    )

    assert result["ready"] is True
    assert result["terminal_status"] == "passed"
    assert (
        result["evidence"]["signed_build"]["required_pre_sign_evidence"]["candidate_behavior"][
            "original_binding"
        ]["commit"]
        == "7" * 40
    )
    assert result["evidence"]["signed_build"]["controlled_release"]["action_count"] == 41
    assert (
        result["evidence"]["signed_build"]["controlled_release"]["delta"]["feed_entry_verified"]
        is True
    )
    assert (
        result["evidence"]["signed_gui_acceptance"]["execution_boundary"] == "repository_external"
    )
    assert result["evidence"]["signed_gui_acceptance"]["internal_product_driver"] is False

    signed_path = evidence["signed_build_manifest"]
    pristine = signed_path.read_text(encoding="utf-8")

    def reject(mutator, expected: str) -> None:
        payload = json.loads(pristine)
        mutator(payload)
        signed_path.write_text(json.dumps(payload), encoding="utf-8")
        signed_gui_path = evidence["signed_gui_acceptance"]
        signed_gui = json.loads(signed_gui_path.read_text(encoding="utf-8"))
        signed_gui["input_manifest"]["size"] = signed_path.stat().st_size
        signed_gui["input_manifest"]["sha256"] = hashlib.sha256(
            signed_path.read_bytes()
        ).hexdigest()
        signed_gui_path.write_text(json.dumps(signed_gui), encoding="utf-8")
        with pytest.raises(ValueError, match=expected):
            module.build_phase8_final_evaluator(
                release_dir,
                version="2.2.2",
                source_commit=binding["commit"],
                source_tree=binding["tree"],
                source_archive_sha256=binding["source_archive_sha256"],
                signer_thumbprint="B" * 40,
                evidence_paths=evidence,
            )
        signed_path.write_text(pristine, encoding="utf-8")
        signed_gui["input_manifest"]["size"] = signed_path.stat().st_size
        signed_gui["input_manifest"]["sha256"] = hashlib.sha256(
            signed_path.read_bytes()
        ).hexdigest()
        signed_gui_path.write_text(json.dumps(signed_gui), encoding="utf-8")

    reject(
        lambda payload: payload["controlled_release"].__setitem__("gate_head", "c" * 40),
        "same-H",
    )
    reject(
        lambda payload: payload["required_pre_sign_evidence"]["candidate_behavior"].__setitem__(
            "sha256", "d" * 64
        ),
        "candidate_behavior.*changed|descriptor",
    )
    reject(
        lambda payload: payload["controlled_release"]["delta"].__setitem__(
            "package_sha256", "e" * 64
        ),
        "delta",
    )
    reject(
        lambda payload: payload.__setitem__("signer_thumbprint", "A" * 40),
        "signer",
    )

    signed_gui_path = evidence["signed_gui_acceptance"]
    external = json.loads(signed_gui_path.read_text(encoding="utf-8"))
    external["internal_product_driver"] = True
    signed_gui_path.write_text(json.dumps(external), encoding="utf-8")
    with pytest.raises(ValueError, match="external controller boundary"):
        module.build_phase8_final_evaluator(
            release_dir,
            version="2.2.2",
            source_commit=binding["commit"],
            source_tree=binding["tree"],
            source_archive_sha256=binding["source_archive_sha256"],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_controlled_frozen_internal_signed_gui_reaches_phase8_evaluator_and_requires_41_actions(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    evidence, binding = _controlled_phase8_evidence(tmp_path)
    release_dir = tmp_path / "release"
    signed_gui_path = evidence["signed_gui_acceptance"]
    signed_gui = json.loads(signed_gui_path.read_text(encoding="utf-8"))
    process_path = Path(signed_gui["process_receipt"]["path"])
    process = json.loads(process_path.read_text(encoding="utf-8"))

    process.pop("controller")
    for action in process["actions"]:
        action.pop("diagnostics_observation")
        action["interaction"] = "qt_qtest"
        action["signal_count"] = 1
    process["actions_sha256"] = _canonical_sha256(process["actions"])
    process["challenge_response_payload"]["actions_sha256"] = process["actions_sha256"]
    process["challenge_response"] = _canonical_sha256(process["challenge_response_payload"])
    process_path.write_text(json.dumps(process), encoding="utf-8")
    signed_gui["execution_boundary"] = "frozen_signed_release_acceptance"
    signed_gui["internal_product_driver"] = True
    signed_gui["process_receipt"] = {
        "path": str(process_path.resolve()),
        "size": process_path.stat().st_size,
        "sha256": hashlib.sha256(process_path.read_bytes()).hexdigest(),
    }
    signed_gui_path.write_text(json.dumps(signed_gui), encoding="utf-8")

    result = module.build_phase8_final_evaluator(
        release_dir,
        version="2.2.2",
        source_commit=binding["commit"],
        source_tree=binding["tree"],
        source_archive_sha256=binding["source_archive_sha256"],
        signer_thumbprint="B" * 40,
        evidence_paths=evidence,
    )
    assert result["ready"] is True
    assert (
        result["evidence"]["signed_gui_acceptance"]["execution_boundary"]
        == "frozen_signed_release_acceptance"
    )
    assert result["evidence"]["signed_gui_acceptance"]["internal_product_driver"] is True

    removed = process["actions"].pop()
    category = removed["category"]
    process["matrix"][category]["required"].remove(removed["receipt_id"])
    process["matrix"][category]["passed"].remove(removed["receipt_id"])
    process["actions_sha256"] = _canonical_sha256(process["actions"])
    process["challenge_response_payload"]["actions_sha256"] = process["actions_sha256"]
    process["challenge_response"] = _canonical_sha256(process["challenge_response_payload"])
    process_path.write_text(json.dumps(process), encoding="utf-8")
    signed_gui["process_receipt"] = {
        "path": str(process_path.resolve()),
        "size": process_path.stat().st_size,
        "sha256": hashlib.sha256(process_path.read_bytes()).hexdigest(),
    }
    signed_gui_path.write_text(json.dumps(signed_gui), encoding="utf-8")
    with pytest.raises(ValueError, match="41-action inventory"):
        module.build_phase8_final_evaluator(
            release_dir,
            version="2.2.2",
            source_commit=binding["commit"],
            source_tree=binding["tree"],
            source_archive_sha256=binding["source_archive_sha256"],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_prepared_manifest_requires_full_cloud_zero_runtime_and_shipping_sections(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    full_cloud = evidence["full_cloud_authority"]
    payload = json.loads(full_cloud.read_text(encoding="utf-8"))
    payload["sections"]["runtime_authority_counters"]["sync_engine_calls"] = 1
    full_cloud.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="runtime authority counters"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
                "source_archive_sha256"
            ],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )

    payload["sections"]["runtime_authority_counters"]["sync_engine_calls"] = 0
    payload["sections"]["shipping_reachability"]["excluded_modules"].remove(
        "costflow.views.local_rescue_dialog"
    )
    full_cloud.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="shipping reachability"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
                "source_archive_sha256"
            ],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


@pytest.mark.parametrize("mutation", ["tamper", "delete"])
def test_prepared_manifest_reopens_all_raw_performance_receipts(
    tmp_path: Path,
    mutation: str,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    performance = json.loads(evidence["current_source_performance"].read_text(encoding="utf-8"))
    raw_path = Path(performance["receipts"]["query_plans"]["synthetic_2x"]["path"])
    if mutation == "tamper":
        raw_path.write_text('{"ready":false}', encoding="utf-8")
    else:
        raw_path.unlink()
    signed_build = json.loads(evidence["signed_build_manifest"].read_text(encoding="utf-8"))

    with pytest.raises(ValueError, match="raw receipts are missing, tampered, or RED"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit=signed_build["binding"]["commit"],
            source_tree=signed_build["binding"]["tree"],
            source_archive_sha256=signed_build["binding"]["source_archive_sha256"],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_prepared_manifest_recalculates_qt_event_loop_contract_after_rehash(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    performance_path = evidence["current_source_performance"]
    performance = json.loads(performance_path.read_text(encoding="utf-8"))
    qt_receipt = performance["receipts"]["qt_client"]
    raw_path = Path(qt_receipt["path"])
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    raw["ui_event_loop_gap"]["classes"]["cold_async_publication"]["p99_ms"] = 999.0
    raw_path.write_text(json.dumps(raw), encoding="utf-8")
    qt_receipt["bytes"] = raw_path.stat().st_size
    qt_receipt["sha256"] = hashlib.sha256(raw_path.read_bytes()).hexdigest()
    performance_path.write_text(json.dumps(performance), encoding="utf-8")
    signed_build = json.loads(evidence["signed_build_manifest"].read_text(encoding="utf-8"))
    declared = signed_build["required_pre_sign_evidence"]["current_source_performance"]
    aggregate_sha = hashlib.sha256(performance_path.read_bytes()).hexdigest()
    declared["size"] = performance_path.stat().st_size
    declared["sha256"] = aggregate_sha
    declared["artifacts"][0]["size"] = performance_path.stat().st_size
    declared["artifacts"][0]["sha256"] = aggregate_sha
    evidence["signed_build_manifest"].write_text(
        json.dumps(signed_build),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="raw receipts are missing, tampered, or RED"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit=signed_build["binding"]["commit"],
            source_tree=signed_build["binding"]["tree"],
            source_archive_sha256=signed_build["binding"]["source_archive_sha256"],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_prepared_manifest_rejects_duplicated_signed_process_action_receipt(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    _write_release_assets(tmp_path / "release")
    evidence = _prepared_evidence(tmp_path)
    aggregate_path = evidence["signed_gui_acceptance"]
    aggregate = json.loads(aggregate_path.read_text(encoding="utf-8"))
    process_path = Path(aggregate["process_receipt"]["path"])
    process = json.loads(process_path.read_text(encoding="utf-8"))
    process["actions"].append(dict(process["actions"][0]))
    process["actions_sha256"] = _canonical_sha256(process["actions"])
    process_path.write_text(json.dumps(process), encoding="utf-8")
    aggregate["process_receipt"] = {
        "path": str(process_path.resolve()),
        "size": process_path.stat().st_size,
        "sha256": hashlib.sha256(process_path.read_bytes()).hexdigest(),
    }
    aggregate_path.write_text(json.dumps(aggregate), encoding="utf-8")
    _, _, binding = _write_business_release_evidence(tmp_path)

    with pytest.raises(
        ValueError,
        match="process action receipt is invalid",
    ):
        module.build_promotion_manifest(
            tmp_path / "release",
            version="2.2.2",
            source_commit=binding["commit"],
            source_tree=binding["tree"],
            source_archive_sha256=binding["source_archive_sha256"],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_post_promote_evidence_requires_min_client_222_remote_readback(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    evidence = _write_bound_evidence(tmp_path, "post_promote_smoke")
    payload = json.loads(evidence.read_text(encoding="utf-8"))
    payload["min_client_floor"]["business_api_readback"] = "2.2.1"
    evidence.write_text(json.dumps(payload), encoding="utf-8")
    _, _, binding = _write_business_release_evidence(tmp_path)

    with pytest.raises(ValueError, match="MIN_CLIENT_VERSION floor"):
        module._load_bound_evidence(
            evidence,
            evidence_type="post_promote_smoke",
            source=binding,
        )


def test_prepared_manifest_rejects_wrapped_application_restore_binding(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    evidence["application_restore"] = _write_bound_evidence(
        tmp_path,
        "application_restore",
    )
    _, _, binding = _write_business_release_evidence(tmp_path)

    with pytest.raises(
        ValueError,
        match="original complete-binding gate artifact",
    ):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit=binding["commit"],
            source_tree=binding["tree"],
            source_archive_sha256=binding["source_archive_sha256"],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_prepared_manifest_rehashes_application_restore_child_artifacts(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    restore = json.loads(evidence["application_restore"].read_text(encoding="utf-8"))
    child = evidence["application_restore"].parent / restore["artifacts"]["business_verify"]["path"]
    child.write_text("tampered\n", encoding="utf-8")
    _, _, binding = _write_business_release_evidence(tmp_path)

    with pytest.raises(
        ValueError,
        match="business_verify artifact (size|SHA-256) mismatch",
    ):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit=binding["commit"],
            source_tree=binding["tree"],
            source_archive_sha256=binding["source_archive_sha256"],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_signed_build_manifest_requires_complete_release_binding(tmp_path: Path) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_signed_build_assets(release_dir)
    business_scenario, business_gate, release_binding = _write_business_release_evidence(tmp_path)
    pre_sign_evidence = _write_pre_sign_evidence(
        tmp_path,
        scenario=business_scenario,
        gate=business_gate,
        binding=release_binding,
    )

    payload = module.build_signed_build_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        build_invocation_id="2" * 32,
        business_scenario_path=business_scenario,
        business_gate_path=business_gate,
        evidence_paths=pre_sign_evidence,
        signer_thumbprint="B" * 40,
    )

    assert payload["binding"] == release_binding


@pytest.mark.parametrize("mutation", ("missing", "red", "cross_h"))
def test_signed_build_preflight_rejects_missing_red_or_cross_h_gate(
    tmp_path: Path,
    mutation: str,
) -> None:
    module = _load_promotion_module()
    scenario, gate, binding = _write_business_release_evidence(tmp_path)
    evidence = _write_pre_sign_evidence(
        tmp_path,
        scenario=scenario,
        gate=gate,
        binding=binding,
    )
    if mutation == "missing":
        evidence.pop("full_gate")
        expected = "evidence matrix is incomplete"
    else:
        candidate_path = evidence["candidate_behavior"]
        candidate = json.loads(candidate_path.read_text(encoding="utf-8"))
        if mutation == "red":
            candidate["ready"] = False
            expected = "candidate_behavior evidence is not GREEN"
        else:
            candidate["release_binding"]["commit"] = "0" * 40
            expected = "candidate_behavior release binding mismatch"
        candidate_path.write_text(json.dumps(candidate), encoding="utf-8")

    with pytest.raises(ValueError, match=expected):
        module.build_signed_build_preflight(
            source_commit=binding["commit"],
            source_tree=binding["tree"],
            build_invocation_id="3" * 32,
            business_scenario_path=scenario,
            business_gate_path=gate,
            evidence_paths=evidence,
        )


def test_release_build_is_no_cache_and_uses_frozen_source_archive() -> None:
    text = (ROOT / "scripts" / "release.ps1").read_text(encoding="utf-8-sig")
    # These 2.2.2 ordering assertions apply after the current-release dispatcher
    # returns, not to the separately authorized current build function above it.
    text = _legacy_release_script(text)
    full_setup = (ROOT / "scripts" / "build_full_setup.py").read_text(encoding="utf-8")

    assert "SkipBuild" not in text
    assert "$ReleaseWorkspace" in text
    assert "release workspace must be outside the repository" in text
    assert "release workspace must not already exist" in text
    assert "--clean" in text
    assert "2.2.2 Build requires -FullSetup" in text
    assert "Full Setup is mandatory for the 2.2.2 signed asset set" in text
    assert "--build-invocation-id $buildInvocationId" in text
    assert "git archive --format=tar" not in text
    assert "Get-FileHash -LiteralPath $SourceArchivePath" in text
    assert "--source-archive $SourceArchivePath" in text
    assert "--business-scenario $BusinessScenarioEvidence" in text
    assert "--business-gate $BusinessGateEvidence" in text
    for argument in (
        "--business-terminal-evidence",
        "--candidate-behavior-evidence",
        "--full-cloud-authority-evidence",
        "--application-restore-evidence",
        "--current-source-performance-evidence",
        "--full-gate-evidence",
    ):
        assert text.count(argument) >= 2
    assert "--preflight-only" in text
    assert text.index("--preflight-only") < text.index("python -m PyInstaller")
    assert "--output-dir $releaseDir" in text
    assert "--staging-dir $fullSetupStage" in text
    assert '$fullSetupStage = Join-Path $releaseWorkspacePath "full-setup"' in text
    assert 'ap.add_argument(\n        "--staging-dir"' in full_setup
    assert 'dist_full = os.path.join(staging_root, "dist_full")' in full_setup
    assert "shutil.copy2(installer_iss, staged_installer_iss)" in full_setup
    assert 'verify_cmd = [signtool, "verify", "/pa", "/all", "/tw", setup_exe]' in full_setup
    assert "verify_result.returncode != 0" in full_setup
    assert '["powershell", "-NoProfile", "-Command", ps]' not in full_setup
    assert "[switch]$ControlledFullSetupVerifyRecovery" in text
    assert "$controlledCommits.Count -ne 4" in text
    assert '"scripts/build_full_setup.py"' in text
    assert "$controlledManifest.artifacts.Count -ne 8" in text
    assert "[switch]$ControlledTerminalProductRecovery" in text
    assert "$gateHead -eq $sourceCommit.ToLower()" in text
    assert "$gateTree -eq $sourceTree.ToLower()" in text
    assert "$sourceParent -eq $expectedTerminalRecoveryParent" in text
    assert '"business_api/compute_projection_jobs.py"' in text
    assert "Controlled terminal product recovery requires the exact same-H product Gate" in text
    assert "$gateHead -eq $sourceParent" in text
    assert "$gateTree -eq $sourceParentTree" in text
    assert '"tests/test_release_222_contract.py"' in text
    assert '"costflow/app/signed_gui_acceptance.py"' in text
    assert '"costflow/services/business_api_client.py"' in text
    assert '"tests/test_business_api_client.py"' in text
    assert '"tests/test_signed_gui_acceptance.py"' in text
    assert "$gateHead -eq $sourceGrandParent" in text
    assert (
        "-not $terminalProductSameH -and -not $terminalMethodSuccessor -and "
        "-not $terminalSignedGuiRecovery"
    ) in text


def test_repository_release_version_contract_is_single_source_and_complete() -> None:
    module = _load_promotion_module()

    identity = module.repository_version_identity("2.2.2")

    assert identity == {
        "version": "2.2.2",
        "code_version": "2.2.2",
        "about_uses_code_version": True,
        "release_script_immutable_version": True,
        "changelog_sections": [
            "Features",
            "Fixes",
            "Business semantics",
            "Schema / migration",
            "Known issues",
            "Compatibility / rollback",
        ],
    }


def test_live_repository_identity_still_rejects_an_unrelated_release_version() -> None:
    module = _load_promotion_module(reference_identity=False)
    with pytest.raises(ValueError, match="tracked code version does not match release"):
        module.repository_version_identity("0.0.0-unrelated")


@pytest.mark.parametrize(
    ("evidence_type", "field", "expected_message"),
    [
        ("deployed_source", "production_version", "production deployment version"),
        (
            "signed_gui_acceptance",
            "version_identity",
            "signed_gui version identity",
        ),
    ],
)
def test_prepared_manifest_rejects_runtime_version_identity_drift(
    tmp_path: Path,
    evidence_type: str,
    field: str,
    expected_message: str,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    path = evidence[evidence_type]
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload[field] = "2.2.1" if field == "production_version" else {}
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match=expected_message):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
                "source_archive_sha256"
            ],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_prepared_manifest_rejects_deployed_migration_readback_drift(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    path = evidence["deployed_source"]
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["deployment_readback"]["migration"]["schema_identity_count"] = 16
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="migration 042"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
                "source_archive_sha256"
            ],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_prepared_manifest_rejects_deploy_definition_hash_drift(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    path = evidence["deployed_source"]
    payload = json.loads(path.read_text(encoding="utf-8"))
    observed = payload["deployment_readback"]["migration"]["index_definition_sha256"]
    payload["deployment_readback"]["migration"]["index_definition_sha256"] = observed[:-1] + (
        "0" if observed[-1] != "0" else "1"
    )
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match=r"migration 042\+043"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
                "source_archive_sha256"
            ],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


@pytest.mark.parametrize("mutation", ["out_of_order", "duplicate"])
def test_prepared_manifest_rejects_upgrade_receipt_sequence_drift(
    tmp_path: Path,
    mutation: str,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    path = evidence["deployed_source"]
    payload = json.loads(path.read_text(encoding="utf-8"))
    receipts = payload["deployment_readback"]["command_receipts"]
    upgrade_index = next(
        index
        for index, receipt in enumerate(receipts)
        if receipt["stage"] == "upgrade:vendor-match-keys"
    )
    if mutation == "out_of_order":
        receipts[upgrade_index - 1], receipts[upgrade_index] = (
            receipts[upgrade_index],
            receipts[upgrade_index - 1],
        )
    else:
        receipts.insert(upgrade_index + 1, dict(receipts[upgrade_index]))
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="receipt sequence"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
                "source_archive_sha256"
            ],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_prepared_manifest_rejects_database_migration_identity_tampering(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    manifest = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
            "source_archive_sha256"
        ],
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )
    manifest["version_identity"]["database_migration"]["version"] = "000"
    path = tmp_path / "prepared.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="version identity changed"):
        module.load_promotion_manifest(path)


def _write_pre_freeze_matrix(
    tmp_path: Path,
    *,
    future_gate_schedule: list[dict[str, object]] | None = None,
) -> tuple[Path, Path, Path, Path]:
    archive = tmp_path / "source.tar"
    archive.write_bytes(b"source")
    archive_sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    plan = tmp_path / "plan.md"
    plan.write_text("# locked completion definition\n", encoding="utf-8")
    plan_sha = _load_promotion_module().canonical_text_sha256(plan).upper()
    attestation = tmp_path / "attestation.md"
    attestation.write_text(f"- Plan SHA-256: `{plan_sha}`\n", encoding="utf-8")
    scenario, gate, binding = _write_business_release_evidence(tmp_path)
    pre_sign = _write_pre_sign_evidence(
        tmp_path,
        scenario=scenario,
        gate=gate,
        binding=binding,
    )
    application_restore = pre_sign["application_restore"]
    local_dump_restore = _write_local_dump_restore_receipt(
        tmp_path,
        application_restore=application_restore,
        binding=binding,
    )
    focused_static = _write_bound_evidence(
        tmp_path,
        "focused_static",
        source_archive_sha256=archive_sha,
    )
    matrix = tmp_path / "pre-freeze-completion-matrix.json"
    matrix.write_text(
        json.dumps(
            {
                "schema": "costflow.pre_freeze_completion_matrix.v1",
                "release_version": "2.2.2",
                "binding": {
                    "commit": "f" * 40,
                    "tree": "e" * 40,
                    "source_archive_sha256": archive_sha,
                },
                "completion_definition": {name: True for name in COMPLETION_DEFINITION_CHECKS},
                "future_gate_schedule": future_gate_schedule
                or [
                    {
                        "name": name,
                        "state": "scheduled",
                        "max_runs": 1,
                    }
                    for name in FUTURE_GATE_SCHEDULE
                ],
                "nonduplication": {
                    "intermediate_full_gates": 0,
                    "intermediate_package_builds": 0,
                    "intermediate_full_gui_acceptances": 0,
                    "pre_freeze_plan_checks": 1,
                    "terminal_plan_checks": 0,
                },
                "application_restore_evidence": {
                    "path": application_restore.name,
                    "sha256": hashlib.sha256(application_restore.read_bytes()).hexdigest(),
                },
                "business_terminal_evidence": {
                    "path": pre_sign["business_terminal"].name,
                    "sha256": hashlib.sha256(
                        pre_sign["business_terminal"].read_bytes()
                    ).hexdigest(),
                },
                "candidate_behavior_evidence": {
                    "path": pre_sign["candidate_behavior"].name,
                    "sha256": hashlib.sha256(
                        pre_sign["candidate_behavior"].read_bytes()
                    ).hexdigest(),
                },
                "full_cloud_authority_evidence": {
                    "path": pre_sign["full_cloud_authority"].name,
                    "sha256": hashlib.sha256(
                        pre_sign["full_cloud_authority"].read_bytes()
                    ).hexdigest(),
                },
                "local_dump_restore_evidence": {
                    "path": local_dump_restore.name,
                    "sha256": hashlib.sha256(local_dump_restore.read_bytes()).hexdigest(),
                },
                "focused_static_evidence": {
                    "path": focused_static.name,
                    "sha256": hashlib.sha256(focused_static.read_bytes()).hexdigest(),
                },
            }
        ),
        encoding="utf-8",
    )
    return matrix, archive, plan, attestation


def test_pre_freeze_plan_compliance_checks_matrix_and_exact_source_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_promotion_module()
    matrix, archive, plan, attestation = _write_pre_freeze_matrix(tmp_path)
    business_scenario, business_gate, _binding = _write_business_release_evidence(tmp_path)

    def git_run(args: list[str]) -> str:
        return {
            ("rev-parse", "HEAD"): "f" * 40,
            ("rev-parse", "HEAD^{tree}"): "e" * 40,
            ("status", "--porcelain"): "",
        }[tuple(args)]

    payload = module.build_pre_freeze_plan_compliance(
        matrix,
        source_archive_path=archive,
        source_commit="f" * 40,
        source_tree="e" * 40,
        business_scenario_path=business_scenario,
        business_gate_path=business_gate,
        plan_path=plan,
        attestation_path=attestation,
        git_run=git_run,
    )

    assert payload["ready"] is True
    assert payload["plan_compliance"]["checks_run"] == 1
    assert payload["plan_compliance"]["completion_definition_verified"] is True
    assert payload["plan_compliance"]["hard_gate_matrix_verified"] is True
    assert json.loads(matrix.read_text(encoding="utf-8"))["future_gate_schedule"][0] == {
        "name": "formal_performance",
        "state": "scheduled",
        "max_runs": 1,
    }
    assert {item["label"] for item in payload["artifacts"]} == {
        "completion_matrix",
        "application_restore",
        "local_dump_restore",
        "candidate_dump",
        "focused_static",
        "business_terminal",
        "candidate_behavior",
        "full_cloud_authority",
        "tracked_plan",
        "tracked_attestation",
        "source_archive",
        "business_scenario",
        "business_gate",
    }

    matrix_payload = json.loads(matrix.read_text(encoding="utf-8"))
    focused_commands = [
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_release_222_contract.py::test_pre_freeze_plan_compliance_checks_matrix_and_exact_source_once",
        ],
        [sys.executable, "-m", "ruff", "check", "tests/test_release_222_contract.py"],
        [
            sys.executable,
            "-m",
            "ruff",
            "format",
            "--check",
            "tests/test_release_222_contract.py",
        ],
        [
            sys.executable,
            "-m",
            "compileall",
            "-q",
            "-f",
            "scripts/release_promotion_manifest.py",
        ],
        [sys.executable, "scripts/gen_docs.py", "--check"],
        ["git", "diff", "--check"],
    ]
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(command, 0, "ok\n", ""),
    )
    prepared_focused = tmp_path / "prepared-focused-static.json"
    prepared_matrix = tmp_path / "prepared-completion-matrix.json"
    prepared = module.prepare_pre_freeze_completion_inputs(
        source_archive_path=archive,
        source_commit="f" * 40,
        source_tree="e" * 40,
        business_scenario_path=business_scenario,
        business_gate_path=business_gate,
        business_terminal_path=(tmp_path / matrix_payload["business_terminal_evidence"]["path"]),
        candidate_behavior_path=(tmp_path / matrix_payload["candidate_behavior_evidence"]["path"]),
        full_cloud_authority_path=(
            tmp_path / matrix_payload["full_cloud_authority_evidence"]["path"]
        ),
        application_restore_path=(
            tmp_path / matrix_payload["application_restore_evidence"]["path"]
        ),
        local_dump_restore_path=(tmp_path / matrix_payload["local_dump_restore_evidence"]["path"]),
        focused_commands=focused_commands,
        focused_static_out=prepared_focused,
        completion_matrix_out=prepared_matrix,
        git_run=git_run,
    )
    assert prepared["completion_matrix"]["path"] == str(prepared_matrix.resolve())
    prepared_focused_payload = json.loads(prepared_focused.read_text(encoding="utf-8"))
    assert prepared_focused_payload["binding"] == _binding
    assert {receipt["stage"] for receipt in prepared_focused_payload["command_receipts"]} == {
        "focused_pytest",
        "ruff_check",
        "ruff_format_check",
        "compileall",
        "gen_docs_check",
        "git_diff_check",
    }
    assert all(
        receipt["exit_code"] == 0 for receipt in prepared_focused_payload["command_receipts"]
    )
    prepared_gate = module.build_pre_freeze_plan_compliance(
        prepared_matrix,
        source_archive_path=archive,
        source_commit="f" * 40,
        source_tree="e" * 40,
        business_scenario_path=business_scenario,
        business_gate_path=business_gate,
        plan_path=plan,
        attestation_path=attestation,
        git_run=git_run,
    )
    assert prepared_gate["ready"] is True

    collision_focused = tmp_path / "collision-focused-static.json"
    collision_matrix = tmp_path / "collision-completion-matrix.json"
    original_write = module._write_manifest

    def raced_write(path: Path, payload: dict[str, object]) -> None:
        if path.resolve() == collision_matrix.resolve():
            path.write_text("competing matrix\n", encoding="utf-8")
        original_write(path, payload)

    monkeypatch.setattr(module, "_write_manifest", raced_write)
    with pytest.raises(FileExistsError):
        module.prepare_pre_freeze_completion_inputs(
            source_archive_path=archive,
            source_commit="f" * 40,
            source_tree="e" * 40,
            business_scenario_path=business_scenario,
            business_gate_path=business_gate,
            business_terminal_path=(
                tmp_path / matrix_payload["business_terminal_evidence"]["path"]
            ),
            candidate_behavior_path=(
                tmp_path / matrix_payload["candidate_behavior_evidence"]["path"]
            ),
            full_cloud_authority_path=(
                tmp_path / matrix_payload["full_cloud_authority_evidence"]["path"]
            ),
            application_restore_path=(
                tmp_path / matrix_payload["application_restore_evidence"]["path"]
            ),
            local_dump_restore_path=(
                tmp_path / matrix_payload["local_dump_restore_evidence"]["path"]
            ),
            focused_commands=focused_commands,
            focused_static_out=collision_focused,
            completion_matrix_out=collision_matrix,
            git_run=git_run,
        )
    assert not collision_focused.exists()
    assert collision_matrix.read_text(encoding="utf-8") == "competing matrix\n"


def _run_pre_freeze_plan_compliance(
    module,
    tmp_path: Path,
    matrix: Path,
    archive: Path,
    plan: Path,
    attestation: Path,
):
    return module.build_pre_freeze_plan_compliance(
        matrix,
        source_archive_path=archive,
        source_commit="f" * 40,
        source_tree="e" * 40,
        business_scenario_path=_write_business_release_evidence(tmp_path)[0],
        business_gate_path=_write_business_release_evidence(tmp_path)[1],
        plan_path=plan,
        attestation_path=attestation,
        git_run=lambda args: {
            ("rev-parse", "HEAD"): "f" * 40,
            ("rev-parse", "HEAD^{tree}"): "e" * 40,
            ("status", "--porcelain"): "",
        }[tuple(args)],
    )


def test_pre_freeze_plan_compliance_requires_outer_dump_restore_receipt(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    matrix, archive, plan, attestation = _write_pre_freeze_matrix(tmp_path)
    payload = json.loads(matrix.read_text(encoding="utf-8"))
    payload.pop("local_dump_restore_evidence")
    matrix.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="local_dump_restore evidence SHA-256"):
        _run_pre_freeze_plan_compliance(
            module,
            tmp_path,
            matrix,
            archive,
            plan,
            attestation,
        )


def test_pre_freeze_plan_compliance_rejects_failed_dump_cleanup(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    matrix, archive, plan, attestation = _write_pre_freeze_matrix(tmp_path)
    matrix_payload = json.loads(matrix.read_text(encoding="utf-8"))
    receipt_path = matrix.parent / matrix_payload["local_dump_restore_evidence"]["path"]
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["cleanup"] = {"status": "failed", "returncode": 1}
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    matrix_payload["local_dump_restore_evidence"]["sha256"] = hashlib.sha256(
        receipt_path.read_bytes()
    ).hexdigest()
    matrix.write_text(json.dumps(matrix_payload), encoding="utf-8")

    with pytest.raises(ValueError, match="cleanup proof is incomplete"):
        _run_pre_freeze_plan_compliance(
            module,
            tmp_path,
            matrix,
            archive,
            plan,
            attestation,
        )


def test_pre_freeze_plan_compliance_rehashes_candidate_dump(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    matrix, archive, plan, attestation = _write_pre_freeze_matrix(tmp_path)
    matrix_payload = json.loads(matrix.read_text(encoding="utf-8"))
    receipt_path = matrix.parent / matrix_payload["local_dump_restore_evidence"]["path"]
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    Path(receipt["dump"]["path"]).write_bytes(b"tampered-candidate-dump")

    with pytest.raises(ValueError, match="candidate dump descriptor mismatch"):
        _run_pre_freeze_plan_compliance(
            module,
            tmp_path,
            matrix,
            archive,
            plan,
            attestation,
        )


def test_pre_freeze_plan_compliance_rejects_incomplete_hard_gate_matrix(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    future = [
        {
            "name": name,
            "state": "scheduled",
            "max_runs": 1,
        }
        for name in FUTURE_GATE_SCHEDULE
        if name != "release_final_full_gate"
    ]
    matrix, archive, plan, attestation = _write_pre_freeze_matrix(
        tmp_path,
        future_gate_schedule=future,
    )

    with pytest.raises(ValueError, match="future hard-gate schedule"):
        module.build_pre_freeze_plan_compliance(
            matrix,
            source_archive_path=archive,
            source_commit="f" * 40,
            source_tree="e" * 40,
            business_scenario_path=_write_business_release_evidence(tmp_path)[0],
            business_gate_path=_write_business_release_evidence(tmp_path)[1],
            plan_path=plan,
            attestation_path=attestation,
            git_run=lambda args: {
                ("rev-parse", "HEAD"): "f" * 40,
                ("rev-parse", "HEAD^{tree}"): "e" * 40,
                ("status", "--porcelain"): "",
            }[tuple(args)],
        )


def test_pre_freeze_plan_compliance_rejects_intermediate_full_gui_acceptance(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    matrix, archive, plan, attestation = _write_pre_freeze_matrix(tmp_path)
    payload = json.loads(matrix.read_text(encoding="utf-8"))
    payload["nonduplication"]["intermediate_full_gui_acceptances"] = 1
    matrix.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="nonduplication contract"):
        module.build_pre_freeze_plan_compliance(
            matrix,
            source_archive_path=archive,
            source_commit="f" * 40,
            source_tree="e" * 40,
            business_scenario_path=_write_business_release_evidence(tmp_path)[0],
            business_gate_path=_write_business_release_evidence(tmp_path)[1],
            plan_path=plan,
            attestation_path=attestation,
            git_run=lambda args: {
                ("rev-parse", "HEAD"): "f" * 40,
                ("rev-parse", "HEAD^{tree}"): "e" * 40,
                ("status", "--porcelain"): "",
            }[tuple(args)],
        )


def test_tracked_attestation_uses_external_terminal_identity_binding() -> None:
    module = _load_promotion_module()
    attestation_path = ROOT / "docs" / "plans" / "COSTFLOW_2_2_2_PLAN_ATTESTATION.md"
    plan_path = ROOT / "docs" / "plans" / "COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md"
    text = attestation_path.read_text(encoding="utf-8")
    match = re.search(r"^- Plan SHA-256: `([0-9A-F]{64})`$", text, re.MULTILINE)

    assert match is not None
    assert match.group(1) == module.canonical_text_sha256(plan_path).upper()
    assert "Final commit: `unbound`" not in text
    assert "annotated `v2.2.2` tag" in text
    assert "immutable promotion manifest" in text
    assert "does not attempt to contain the SHA-1" in text
    assert "all resolve to the same final commit" in text


def test_tracked_plan_logical_hash_normalizes_only_line_endings(tmp_path: Path) -> None:
    module = _load_promotion_module()
    lf = tmp_path / "plan-lf.md"
    crlf = tmp_path / "plan-crlf.md"
    changed = tmp_path / "plan-changed.md"
    lf.write_bytes(b"# Plan\n\nBinding outcome.\n")
    crlf.write_bytes(b"# Plan\r\n\r\nBinding outcome.\r\n")
    changed.write_bytes(b"# Plan\n\nBinding outcome changed.\n")

    assert module.canonical_text_sha256(lf) == module.canonical_text_sha256(crlf)
    assert module.canonical_text_sha256(changed) != module.canonical_text_sha256(lf)


def test_prepared_manifest_rejects_placeholder_or_cross_commit_evidence(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    evidence["full_gate"].write_text(
        json.dumps(
            {
                "schema": "costflow.release_evidence.v1",
                "evidence_type": "full_gate",
                "release_version": "2.2.2",
                "binding": {
                    "commit": "f" * 40,
                    "tree": "e" * 40,
                    "source_archive_sha256": "a" * 64,
                },
                "terminal_status": "passed",
                "ready": True,
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="full_gate must be the original same-H gate artifact before signing",
    ):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
                "source_archive_sha256"
            ],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )

    evidence["full_gate"] = _write_bound_evidence(tmp_path, "full_gate", source_commit="c" * 40)
    with pytest.raises(
        ValueError,
        match="full_gate must be the original same-H gate artifact before signing",
    ):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
                "source_archive_sha256"
            ],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_prepared_manifest_rejects_unlinked_or_incomplete_public_8443_cutover(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    payload = json.loads(evidence["public_ingress_cutover"].read_text(encoding="utf-8"))
    payload["public_ingress_cutover"]["production_smoke_sha256"] = "0" * 64
    evidence["public_ingress_cutover"].write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="production_smoke SHA-256"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
                "source_archive_sha256"
            ],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )

    evidence["public_ingress_cutover"] = _write_bound_evidence(tmp_path, "public_ingress_cutover")
    payload = json.loads(evidence["public_ingress_cutover"].read_text(encoding="utf-8"))
    payload["artifacts"] = [
        item for item in payload["artifacts"] if item["label"] != "rollback_plan"
    ]
    evidence["public_ingress_cutover"].write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="artifact labels"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
                "source_archive_sha256"
            ],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_prepared_manifest_reopens_reachable_probe_machine_artifact(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    ingress_path = evidence["public_ingress_cutover"]
    ingress = json.loads(ingress_path.read_text(encoding="utf-8"))
    descriptor = next(item for item in ingress["artifacts"] if item["label"] == "reopened_probe")
    probe_path = Path(descriptor["path"])
    probe = json.loads(probe_path.read_text(encoding="utf-8"))
    probe["legacy_tcp"]["reachable"] = False
    probe_path.write_text(json.dumps(probe), encoding="utf-8")
    descriptor["sha256"] = hashlib.sha256(probe_path.read_bytes()).hexdigest()
    ingress_path.write_text(json.dumps(ingress), encoding="utf-8")

    with pytest.raises(ValueError, match="reopened_probe does not prove"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
                "source_archive_sha256"
            ],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_prepared_manifest_does_not_reintroduce_retired_access_audit_gate(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    manifest = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
            "source_archive_sha256"
        ],
        signer_thumbprint="B" * 40,
        evidence_paths=evidence,
    )

    gate = manifest["evidence"]["public_ingress_cutover"]["public_ingress_cutover"]
    assert not any("audit" in field for field in gate)
    labels = {item["label"] for item in manifest["evidence"]["public_ingress_cutover"]["artifacts"]}
    assert "access_audit" not in labels
    assert "access_records" not in labels


def test_prepared_manifest_rejects_production_smoke_without_full_domain_entries(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    payload = json.loads(evidence["production_smoke"].read_text(encoding="utf-8"))
    payload.pop("full_entry_smoke")
    evidence["production_smoke"].write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="api.costflowx.com entry"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
                "source_archive_sha256"
            ],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_prepared_manifest_reopens_formal_smoke_machine_and_rejects_skip(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    outer_path = evidence["production_smoke"]
    outer = json.loads(outer_path.read_text(encoding="utf-8"))
    machine_path = Path(outer["artifacts"][0]["path"])
    machine = json.loads(machine_path.read_text(encoding="utf-8"))
    diagnostics = next(item for item in machine["checks"] if item["name"] == "write:diagnostics")
    diagnostics["status"] = "skip"
    machine_path.write_text(json.dumps(machine), encoding="utf-8")
    outer["artifacts"][0]["sha256"] = hashlib.sha256(machine_path.read_bytes()).hexdigest()
    outer_path.write_text(json.dumps(outer), encoding="utf-8")

    with pytest.raises(ValueError, match="machine check is not pass: write:diagnostics"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
                "source_archive_sha256"
            ],
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


@pytest.mark.parametrize(
    "prefix",
    ["isolated-tests/velopack", "costflow/velopack", "/costflow/velopack/"],
)
def test_prepared_promotion_uploads_and_verifies_feed_last(
    tmp_path: Path, prefix: str
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    # This seam consumes an already-prepared historical manifest. Generating
    # one from the current successor sources would correctly reject 2.2.2.
    assets = [
        {
            "name": path.name,
            "path": str(path),
            "size": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        for path in sorted(release_dir.iterdir())
    ]
    prepared = {
        "schema_version": 2,
        "manifest_type": "prepared",
        "version": "2.2.2",
        "ready": True,
        "feed_upload_planned_last": True,
        "binding": {"source_commit": "f" * 40},
        "assets": assets,
        "upload_order": [
            item["name"] for item in assets if item["name"] != "releases.win.json"
        ] + ["releases.win.json"],
    }
    events: list[tuple[str, str]] = []

    if prefix != "isolated-tests/velopack":
        with pytest.raises(ValueError, match="exclusive release lock"):
            module.promote(
                prepared,
                upload=lambda _path, key: events.append(("upload", key)),
                verify=lambda key, _size, _sha: events.append(("verify", key)),
                prefix=prefix,
            )
        assert events == []
        return

    remote_objects: dict[str, bytes] = {}

    def upload(path: Path, key: str) -> None:
        remote_objects[key] = path.read_bytes()
        events.append(("upload", key))

    def verify(key: str, size: int, digest: str) -> dict[str, object]:
        assert len(remote_objects[key]) == size
        assert hashlib.sha256(remote_objects[key]).hexdigest() == digest
        events.append(("verify", key))
        return {"cache_bypassed": True, "verified_at": "2026-07-19T01:02:03+00:00"}

    receipt = module.promote(prepared, upload=upload, verify=verify, prefix=prefix)

    assert events[-2:] == [
        ("upload", "isolated-tests/velopack/releases.win.json"),
        ("verify", "isolated-tests/velopack/releases.win.json"),
    ]
    assert all(
        events[index][0] == "upload" and events[index + 1][0] == "verify"
        for index in range(0, len(events), 2)
    )
    assert receipt["schema"] == "costflow.feed_promotion_readback.v1"
    assert receipt["ready"] is True
    assert receipt["feed_readback"]["release_version"] == "2.2.2"
    assert receipt["feed_readback"]["cache_bypassed"] is True


def test_legacy_promotion_cli_is_retired_before_remote_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _load_promotion_module()
    calls: list[object] = []
    monkeypatch.setattr(
        module.subprocess, "run", lambda *args, **kwargs: calls.append((args, kwargs))
    )
    output = tmp_path / "readback.json"
    args = [
        "promote",
        "--manifest", str(tmp_path / "historical-prepared.json"),
        "--prefix", "costflow/velopack",
        "--base-url", "https://example.invalid",
        "--json-out", str(output),
    ]
    with pytest.raises(SystemExit, match="--i-understand-feed-promotion"):
        module.main(args)
    with pytest.raises(SystemExit, match="exclusive release lock"):
        module.main([*args, "--i-understand-feed-promotion"])
    assert calls == []
    assert not output.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell parser required")
@pytest.mark.parametrize("script_name", ["build_test_unsigned.ps1", "repack_upload_2116.ps1"])
def test_retired_unsigned_release_scripts_throw_before_any_side_effect(script_name: str) -> None:
    script_path = str(ROOT / "scripts" / script_name).replace("'", "''")
    command = (
        "$parseTokens = $null; $parseErrors = $null; "
        "$scriptAst = [System.Management.Automation.Language.Parser]::ParseFile("
        f"'{script_path}', [ref]$parseTokens, [ref]$parseErrors); "
        "if ($parseErrors.Count) { exit 10 }; "
        "$firstStatement = $scriptAst.EndBlock.Statements[0]; "
        "if ($firstStatement -isnot "
        "[System.Management.Automation.Language.ThrowStatementAst]) { exit 11 }; "
        "if ($firstStatement.Extent.Text -notmatch 'retired.*exclusive release lock') "
        "{ exit 12 }"
    )
    completed = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout


def test_terminal_manifest_is_new_file_bound_to_prepared_tag_main_and_post_smoke(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    prepared_payload = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
            "source_archive_sha256"
        ],
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )
    prepared_path = tmp_path / "promotion-prepared-2.2.2.json"
    prepared_path.write_text(json.dumps(prepared_payload), encoding="utf-8")
    prepared_before = prepared_path.read_bytes()
    post_smoke = _write_bound_evidence(tmp_path, "post_promote_smoke")
    github_release = _write_bound_evidence(tmp_path, "github_release")
    required_hashes = [
        prepared_payload["source"]["commit"],
        prepared_payload["source"]["tree"],
        prepared_payload["source"]["archive_sha256"],
        hashlib.sha256(prepared_before).hexdigest(),
        hashlib.sha256(post_smoke.read_bytes()).hexdigest(),
        *(item["sha256"] for item in prepared_payload["assets"]),
        *(item["sha256"] for item in prepared_payload["evidence"].values()),
        *(
            artifact["sha256"]
            for item in prepared_payload["evidence"].values()
            for artifact in item["artifacts"]
        ),
        *(artifact["sha256"] for artifact in json.loads(post_smoke.read_text())["artifacts"]),
    ]
    tag_message = "CostFlow 2.2.2\n" + "\n".join(required_hashes)

    def git_run(args: list[str]) -> str:
        responses = {
            ("cat-file", "-t", "refs/tags/v2.2.2"): "tag",
            ("rev-list", "-n", "1", "v2.2.2"): "f" * 40,
            ("for-each-ref", "--format=%(contents)", "refs/tags/v2.2.2"): tag_message,
            ("rev-parse", "main"): "f" * 40,
        }
        return responses[tuple(args)]

    terminal = module.build_terminal_manifest(
        prepared_path,
        post_promote_evidence_path=post_smoke,
        github_release_evidence_path=github_release,
        tag="v2.2.2",
        main_ref="main",
        git_run=git_run,
    )

    assert prepared_path.read_bytes() == prepared_before
    assert terminal["ready"] is True
    assert terminal["manifest_type"] == "terminal"
    assert terminal["feed_published_last"] is True
    assert terminal["prepared_manifest"]["sha256"] == hashlib.sha256(prepared_before).hexdigest()
    assert terminal["source"] == prepared_payload["source"]
    assert terminal["annotated_tag"]["target_commit"] == "f" * 40
    assert terminal["version_identity"] == prepared_payload["version_identity"]
    assert (
        terminal["github_release_evidence"]["sha256"]
        == hashlib.sha256(github_release.read_bytes()).hexdigest()
    )
    assert terminal["github_release"] == {
        "repository": "justintanghx/CostFlow",
        "release_version": "2.2.2",
        "tag_name": "v2.2.2",
        "target_commit": "f" * 40,
        "draft": False,
        "prerelease": False,
        "published": True,
        "url": "https://github.com/justintanghx/CostFlow/releases/tag/v2.2.2",
    }


def test_release_finalizer_fast_forwards_main_creates_annotated_tag_and_reads_github(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    prepared_payload = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
            "source_archive_sha256"
        ],
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )
    prepared = tmp_path / "prepared.json"
    prepared.write_text(json.dumps(prepared_payload), encoding="utf-8")
    post_smoke = _write_bound_evidence(tmp_path, "post_promote_smoke")
    events: list[tuple[str, list[str]]] = []
    main_pushed = False
    tag_created = False
    tag_pushed = False
    tag_message_text = ""

    def completed(
        args: list[str], returncode: int = 0, stdout: str = "", stderr: str = ""
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args,
            returncode,
            stdout=stdout,
            stderr=stderr,
        )

    def git_run(args: list[str]) -> subprocess.CompletedProcess[str]:
        nonlocal main_pushed, tag_created, tag_pushed, tag_message_text
        events.append(("git", list(args)))
        if args == ["status", "--porcelain"]:
            return completed(args)
        if args == ["rev-parse", "HEAD"]:
            return completed(args, stdout="f" * 40 + "\n")
        if args == ["rev-parse", "HEAD^{tree}"]:
            return completed(args, stdout="e" * 40 + "\n")
        if args == ["rev-parse", "refs/heads/main"]:
            return completed(args, stdout="d" * 40 + "\n")
        if args == ["fetch", "--no-tags", "origin", "refs/heads/main"]:
            return completed(args)
        if args == ["rev-parse", "FETCH_HEAD"]:
            return completed(args, stdout="d" * 40 + "\n")
        if args == ["ls-remote", "--heads", "origin", "refs/heads/main"]:
            target = "f" * 40 if main_pushed else "d" * 40
            return completed(args, stdout=f"{target}\trefs/heads/main\n")
        if args[:2] == ["merge-base", "--is-ancestor"]:
            return completed(args)
        if args == ["show-ref", "--verify", "--quiet", "refs/tags/v2.2.2"]:
            return completed(args, returncode=1)
        if args == [
            "ls-remote",
            "--tags",
            "origin",
            "refs/tags/v2.2.2",
            "refs/tags/v2.2.2^{}",
        ]:
            if tag_pushed:
                return completed(
                    args,
                    stdout=(f"{'c' * 40}\trefs/tags/v2.2.2\n{'f' * 40}\trefs/tags/v2.2.2^{{}}\n"),
                )
            return completed(args)
        if args == ["push", "origin", f"{'f' * 40}:refs/heads/main"]:
            main_pushed = True
            return completed(args)
        if args == [
            "update-ref",
            "refs/heads/main",
            "f" * 40,
            "d" * 40,
        ]:
            return completed(args)
        if args[:4] == ["tag", "-a", "v2.2.2", "f" * 40]:
            assert args[4] == "-F"
            assert Path(args[5]).is_file()
            tag_message_text = Path(args[5]).read_text(encoding="utf-8")
            tag_created = True
            return completed(args)
        if args == ["cat-file", "-t", "refs/tags/v2.2.2"]:
            return completed(args, stdout="tag\n" if tag_created else "")
        if args == ["rev-list", "-n", "1", "v2.2.2"]:
            return completed(args, stdout="f" * 40 + "\n")
        if args == [
            "for-each-ref",
            "--format=%(contents)",
            "refs/tags/v2.2.2",
        ]:
            return completed(args, stdout=tag_message_text)
        if args == ["push", "origin", "refs/tags/v2.2.2"]:
            tag_pushed = True
            return completed(args)
        raise AssertionError(args)

    github_created = False

    def gh_run(args: list[str]) -> subprocess.CompletedProcess[str]:
        nonlocal github_created
        events.append(("gh", list(args)))
        if args[:3] == ["release", "create", "v2.2.2"]:
            github_created = True
            assert "--verify-tag" in args
            assert "--target" in args
            return completed(args, stdout=module.GITHUB_RELEASE_URL + "\n")
        if args[:3] == ["release", "view", "v2.2.2"]:
            if not github_created:
                return completed(args, returncode=1, stderr="release not found")
            return completed(
                args,
                stdout=json.dumps(
                    {
                        "tagName": "v2.2.2",
                        "targetCommitish": "f" * 40,
                        "isDraft": False,
                        "isPrerelease": False,
                        "url": module.GITHUB_RELEASE_URL,
                        "publishedAt": "2026-07-19T12:00:00Z",
                        "assets": [
                            {
                                "name": item["name"],
                                "size": item["size"],
                                "digest": f"sha256:{item['sha256']}",
                            }
                            for item in prepared_payload["assets"]
                        ],
                    }
                ),
            )
        raise AssertionError(args)

    evidence = module.finalize_release_identity(
        prepared_manifest_path=prepared,
        post_promote_evidence_path=post_smoke,
        operator_identity="release-operator",
        artifact_dir=tmp_path / "release-finalization",
        git_run=git_run,
        gh_run=gh_run,
    )

    assert evidence["ready"] is True
    assert evidence["evidence_type"] == "github_release"
    assert evidence["github_release"]["target_commit"] == "f" * 40
    assert evidence["main_ref"]["fast_forward_only"] is True
    assert evidence["annotated_tag"]["object_type"] == "tag"
    assert evidence["github_asset_readback"]["verified"] is True
    assert any(
        tool == "git" and args == ["push", "origin", f"{'f' * 40}:refs/heads/main"]
        for tool, args in events
    )
    assert any(
        tool == "gh" and args[:3] == ["release", "create", "v2.2.2"] for tool, args in events
    )
    assert any(tool == "gh" and args[:3] == ["release", "view", "v2.2.2"] for tool, args in events)


def test_release_finalizer_resumes_only_after_exact_main_tag_and_release_readback(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    prepared_payload = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
            "source_archive_sha256"
        ],
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )
    prepared = tmp_path / "prepared.json"
    prepared.write_text(json.dumps(prepared_payload), encoding="utf-8")
    post_smoke = _write_bound_evidence(tmp_path, "post_promote_smoke")
    artifact_dir = tmp_path / "release-finalization"
    artifact_dir.mkdir()
    events: list[tuple[str, list[str]]] = []

    def completed(
        args: list[str], returncode: int = 0, stdout: str = "", stderr: str = ""
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args,
            returncode,
            stdout=stdout,
            stderr=stderr,
        )

    def git_run(args: list[str]) -> subprocess.CompletedProcess[str]:
        events.append(("git", list(args)))
        if args == ["status", "--porcelain"]:
            return completed(args)
        if args == ["rev-parse", "HEAD"]:
            return completed(args, stdout="f" * 40 + "\n")
        if args == ["rev-parse", "HEAD^{tree}"]:
            return completed(args, stdout="e" * 40 + "\n")
        if args == ["rev-parse", "refs/heads/main"]:
            return completed(args, stdout="f" * 40 + "\n")
        if args == ["ls-remote", "--heads", "origin", "refs/heads/main"]:
            return completed(args, stdout=f"{'f' * 40}\trefs/heads/main\n")
        if args == ["fetch", "--no-tags", "origin", "refs/heads/main"]:
            return completed(args)
        if args == ["rev-parse", "FETCH_HEAD"]:
            return completed(args, stdout="f" * 40 + "\n")
        if args[:2] == ["merge-base", "--is-ancestor"]:
            return completed(args)
        if args == ["show-ref", "--verify", "--quiet", "refs/tags/v2.2.2"]:
            return completed(args)
        if args == [
            "ls-remote",
            "--tags",
            "origin",
            "refs/tags/v2.2.2",
            "refs/tags/v2.2.2^{}",
        ]:
            return completed(
                args,
                stdout=(f"{'c' * 40}\trefs/tags/v2.2.2\n{'f' * 40}\trefs/tags/v2.2.2^{{}}\n"),
            )
        if args == ["cat-file", "-t", "refs/tags/v2.2.2"]:
            return completed(args, stdout="tag\n")
        if args == ["rev-list", "-n", "1", "v2.2.2"]:
            return completed(args, stdout="f" * 40 + "\n")
        if args == [
            "for-each-ref",
            "--format=%(contents)",
            "refs/tags/v2.2.2",
        ]:
            return completed(
                args,
                stdout=(artifact_dir / "v2.2.2-tag-message.txt").read_text(encoding="utf-8"),
            )
        raise AssertionError(args)

    def gh_run(args: list[str]) -> subprocess.CompletedProcess[str]:
        events.append(("gh", list(args)))
        if args[:3] != ["release", "view", "v2.2.2"]:
            raise AssertionError(args)
        return completed(
            args,
            stdout=json.dumps(
                {
                    "tagName": "v2.2.2",
                    "targetCommitish": "f" * 40,
                    "isDraft": False,
                    "isPrerelease": False,
                    "url": module.GITHUB_RELEASE_URL,
                    "publishedAt": "2026-07-19T12:00:00Z",
                    "assets": [
                        {
                            "name": item["name"],
                            "size": item["size"],
                            "digest": f"sha256:{item['sha256']}",
                        }
                        for item in prepared_payload["assets"]
                    ],
                }
            ),
        )

    evidence = module.finalize_release_identity(
        prepared_manifest_path=prepared,
        post_promote_evidence_path=post_smoke,
        operator_identity="release-operator",
        artifact_dir=artifact_dir,
        git_run=git_run,
        gh_run=gh_run,
    )

    assert evidence["ready"] is True
    assert evidence["resume_state"] == {
        "remote_main_already_exact": True,
        "local_main_already_exact": True,
        "local_tag_created_now": False,
        "remote_tag_already_exact": True,
        "github_release_already_exact": True,
    }
    mutating_git = {"push", "update-ref", "tag"}
    assert not any(tool == "git" and args and args[0] in mutating_git for tool, args in events)
    assert not any(
        tool == "gh" and args[:3] == ["release", "create", "v2.2.2"] for tool, args in events
    )


def test_release_finalizer_rejects_non_fast_forward_before_any_mutation(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    prepared_payload = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
            "source_archive_sha256"
        ],
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )
    prepared = tmp_path / "prepared.json"
    prepared.write_text(json.dumps(prepared_payload), encoding="utf-8")
    post_smoke = _write_bound_evidence(tmp_path, "post_promote_smoke")
    git_events: list[list[str]] = []

    def git_run(args: list[str]) -> subprocess.CompletedProcess[str]:
        git_events.append(list(args))
        stdout = ""
        returncode = 0
        if args == ["rev-parse", "HEAD"]:
            stdout = "f" * 40
        elif args == ["rev-parse", "HEAD^{tree}"]:
            stdout = "e" * 40
        elif args == ["rev-parse", "refs/heads/main"]:
            stdout = "d" * 40
        elif args == ["fetch", "--no-tags", "origin", "refs/heads/main"]:
            pass
        elif args == ["rev-parse", "FETCH_HEAD"]:
            stdout = "c" * 40
        elif args == ["ls-remote", "--heads", "origin", "refs/heads/main"]:
            stdout = f"{'c' * 40}\trefs/heads/main"
        elif args == ["merge-base", "--is-ancestor", "d" * 40, "f" * 40]:
            returncode = 1
        return subprocess.CompletedProcess(
            args,
            returncode,
            stdout=stdout,
            stderr="",
        )

    with pytest.raises(ValueError, match="local main is not an ancestor"):
        module.finalize_release_identity(
            prepared_manifest_path=prepared,
            post_promote_evidence_path=post_smoke,
            operator_identity="release-operator",
            artifact_dir=tmp_path / "release-finalization",
            git_run=git_run,
            gh_run=lambda args: pytest.fail(f"gh must not run: {args}"),
        )

    assert not any(args and args[0] in {"push", "update-ref", "tag"} for args in git_events)


def test_terminal_manifest_rejects_lightweight_tag_or_unbound_tag_message(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    prepared_payload = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
            "source_archive_sha256"
        ],
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )
    prepared_path = tmp_path / "prepared.json"
    prepared_path.write_text(json.dumps(prepared_payload), encoding="utf-8")
    post_smoke = _write_bound_evidence(tmp_path, "post_promote_smoke")
    github_release = _write_bound_evidence(tmp_path, "github_release")

    def lightweight(args: list[str]) -> str:
        if args[:2] == ["cat-file", "-t"]:
            return "commit"
        raise AssertionError(args)

    with pytest.raises(ValueError, match="annotated tag"):
        module.build_terminal_manifest(
            prepared_path,
            post_promote_evidence_path=post_smoke,
            github_release_evidence_path=github_release,
            git_run=lightweight,
        )

    def unbound(args: list[str]) -> str:
        responses = {
            ("cat-file", "-t", "refs/tags/v2.2.2"): "tag",
            ("rev-list", "-n", "1", "v2.2.2"): "f" * 40,
            ("for-each-ref", "--format=%(contents)", "refs/tags/v2.2.2"): "no hashes",
            ("rev-parse", "main"): "f" * 40,
        }
        return responses[tuple(args)]

    with pytest.raises(ValueError, match="tag message does not bind"):
        module.build_terminal_manifest(
            prepared_path,
            post_promote_evidence_path=post_smoke,
            github_release_evidence_path=github_release,
            git_run=unbound,
        )


def test_terminal_manifest_rejects_github_release_version_or_commit_drift(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    prepared_payload = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256=_write_business_release_evidence(tmp_path)[2][
            "source_archive_sha256"
        ],
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )
    prepared_path = tmp_path / "prepared.json"
    prepared_path.write_text(json.dumps(prepared_payload), encoding="utf-8")
    post_smoke = _write_bound_evidence(tmp_path, "post_promote_smoke")
    github_release = _write_bound_evidence(tmp_path, "github_release")
    payload = json.loads(github_release.read_text(encoding="utf-8"))
    payload["github_release"]["release_version"] = "2.2.1"
    github_release.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="GitHub Release version"):
        module.build_terminal_manifest(
            prepared_path,
            post_promote_evidence_path=post_smoke,
            github_release_evidence_path=github_release,
            git_run=lambda args: pytest.fail(f"git must not run: {args}"),
        )


def test_prepared_cli_refuses_to_overwrite_immutable_manifest(tmp_path: Path) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    out = tmp_path / "prepared.json"
    argv = [
        "prepared",
        "--release-dir",
        str(release_dir),
        "--version",
        "2.2.2",
        "--source-commit",
        "f" * 40,
        "--source-tree",
        "e" * 40,
        "--source-archive-sha256",
        _write_business_release_evidence(tmp_path)[2]["source_archive_sha256"],
        "--signer-thumbprint",
        "B" * 40,
    ]
    for evidence_type, path in evidence.items():
        argv.extend([f"--{evidence_type.replace('_', '-')}-evidence", str(path)])
    argv.extend(["--json-out", str(out)])

    assert module.main(argv) == 0
    original = out.read_bytes()
    with pytest.raises(FileExistsError):
        module.main(argv)
    assert out.read_bytes() == original
