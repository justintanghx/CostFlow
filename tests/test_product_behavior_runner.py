from __future__ import annotations

import hashlib
import json
import platform
import sys
from argparse import Namespace
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import phase9_product_behavior_runner as runner

EQUIVALENCE_BASIS = {
    "schema": "costflow.performance_resource_equivalence.v1",
    "resource_path": "view.authoritative_projection_load",
    "representative_id": "view:flow:enter",
    "member_operation_ids": ["view:flow:enter", "view:flow:refresh"],
    "shared_handler": "_execute_non_mutation_view_performance_operation",
    "applicability": "measured",
    "evidence": "test resource equivalence",
}
OPERATION_MAPPING = {
    "resource_path": "view.authoritative_projection_load",
    "measurement_source_operation_id": "view:flow:enter",
    "equivalence_basis": EQUIVALENCE_BASIS,
    "equivalence_basis_sha256": hashlib.sha256(
        json.dumps(EQUIVALENCE_BASIS, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest(),
}


def _contract(path: Path) -> Path:
    payload = {
        "schema": "costflow.product_behavior_parity.contract.v1",
        "required_views": ["flow"],
        "required_imports": [],
        "performance_contract": {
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
        },
        "runtime_scenarios": [
            {
                "id": "view.{view}.structure",
                "expand": "required_views",
                "required_state_paths": ["columns", "rows"],
            }
        ],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _entry_inventory(path: Path, *, commit: str, tree: str) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema": "costflow.product_behavior_entry_inventory.v1",
                "binding": {"commit": commit, "tree": tree},
                "ready": True,
                "scan_errors": [],
                "operations": [
                    {
                        "operation_id": "view:flow:enter",
                        "scenario_id": "view.flow.structure",
                        "source": "contract_view_operation",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def _measurements() -> list[dict[str, object]]:
    rows = []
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
                    "content_hash_before": "a" * 64,
                    "content_hash_after": "a" * 64,
                    "second_client_visible_ms": 0,
                    "second_client_visible_p95_ms": 0,
                    "second_client_visible_max_ms": 0,
                    "incremental_projection_p95_ms": 0,
                    "incremental_projection_max_ms": 0,
                    "progress_interval_ms": 0,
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


def _content_proof(multiplier: int = 1) -> dict[str, object]:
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
            "canonical_sha256": "a" * 64,
        },
        "migration": {
            "generated_expression_sha256": "b" * 64,
            "index_definition_sha256": "c" * 64,
            "ledger_readback_sha256": "d" * 64,
            "schema_identity_count": 29,
            "schema_identity_sha256": "e" * 64,
        },
    }


def _performance_run_plan(
    path: Path,
    *,
    release_binding: dict[str, str] | None = None,
) -> Path:
    ca_path = path.parent / "ca.pem"
    ca_path.write_text("test-ca", encoding="utf-8")
    runs = []
    for spec in runner.performance_run_matrix():
        runs.append(
            {
                **spec,
                "template_database": f"template-{spec['dataset']}",
                "working_database": f"costflow_semantic_working_{spec['run_index']}",
                "origin_url": "https://localhost:63511",
                "proxy_url": (
                    "http://127.0.0.1:63488"
                    if spec["network"] == "normal"
                    else "http://127.0.0.1:63489"
                ),
                "ca_path": str(ca_path),
                "runtime_dsn_env": f"COSTFLOW_PHASE7_PRODUCT_RUN_{spec['run_index']:02d}_DSN",
                "business_runtime_dsn_env": (
                    f"COSTFLOW_PHASE7_PRODUCT_RUN_{spec['run_index']:02d}_BUSINESS_DSN"
                ),
                "backend": runner.BUSINESS_ENDPOINT,
                "python_runtime": {
                    **runner.PORTABLE_PYTHON_IDENTITY,
                    "business_worker_count": runner.BUSINESS_WORKER_COUNT,
                },
                "fresh_clone": {
                    "ready": True,
                    "before_absent": True,
                    "template_database": f"template-{spec['dataset']}",
                    "working_database": f"costflow_semantic_working_{spec['run_index']}",
                    "content_proof": _content_proof(1 if spec["dataset"] == "production" else 2),
                },
            }
        )
    path.write_text(
        json.dumps(
            {
                "schema": "costflow.product_operation_performance.run_plan.v1",
                "release_binding": release_binding
                or {
                    "release_version": "2.2.2",
                    "commit": "c" * 40,
                    "tree": "d" * 40,
                    "source_archive_path": str((path.parent / "source.tar").resolve()),
                    "source_archive_sha256": "1" * 64,
                    "migration_ledger_hash": "2" * 64,
                    "canonical_snapshot_sha256": "3" * 64,
                    "fixture_manifest_sha256": "4" * 64,
                    "runtime_manifest_sha256": "5" * 64,
                    "oracle_profile_hash": "6" * 64,
                    "database_fingerprint": "7" * 64,
                },
                "runs": runs,
            }
        ),
        encoding="utf-8",
    )
    return path


def test_performance_run_matrix_is_fixed_to_twelve_fresh_runs() -> None:
    matrix = runner.performance_run_matrix()

    assert len(matrix) == 12
    assert {(row["dataset"], row["network"], row["sample_index"]) for row in matrix} == {
        (dataset, network, sample_index)
        for dataset in ("production", "synthetic_2x")
        for network in ("normal", "3mbps")
        for sample_index in (1, 2, 3)
    }
    assert all(row["include_scenarios"] is False for row in matrix)


def test_merge_performance_runs_requires_unique_working_databases_and_merges_samples() -> None:
    operation_ids = [f"operation.{index:03d}" for index in range(218)]
    runs = []
    for spec in runner.performance_run_matrix():
        measurement = deepcopy(
            next(
                row
                for row in _measurements()
                if row["dataset"] == spec["dataset"] and row["network"] == spec["network"]
            )
        )
        measurement["sample_index"] = spec["sample_index"]
        measurement["stable_ms"] = 100 + spec["sample_index"]
        measurement["stable_p95_ms"] = measurement["stable_ms"]
        measurement["stable_max_ms"] = measurement["stable_ms"]
        operations = []
        for index, operation_id in enumerate(operation_ids):
            family = index % 7
            source_id = operation_ids[family]
            basis = {"schema": "test.v1", "family": family}
            mapping = {
                "resource_path": f"resource.{family}",
                "measurement_source_operation_id": source_id,
                "equivalence_basis": basis,
                "equivalence_basis_sha256": runner._canonical_sha256(basis),
            }
            executed = operation_id == source_id
            operations.append(
                {
                    "operation_id": operation_id,
                    "status": "GREEN" if executed else "MAPPED",
                    **mapping,
                    "executed": executed,
                    "measurements": [
                        {
                            **measurement,
                            **mapping,
                            "executed": executed,
                        }
                    ],
                }
            )
        runs.append(
            {
                "run": {
                    **spec,
                    "template_database": f"template-{spec['dataset']}",
                    "working_database": f"working-{spec['run_index']}",
                },
                "entry_operations": operations,
                "scenarios": [],
            }
        )

    merged = runner.merge_performance_runs(runs)

    assert merged["run_count"] == 12
    assert merged["working_database_count"] == 12
    assert merged["mapped_operation_count"] == 218
    assert merged["measured_resource_path_count"] == 7
    assert merged["measurement_source_operation_count"] == 7
    assert merged["physical_measurement_count"] == 84
    assert merged["template_databases"] == {
        "production": "template-production",
        "synthetic_2x": "template-synthetic_2x",
    }
    assert merged["scenarios"] == []
    source = merged["entry_operations"][0]
    mapped = merged["entry_operations"][7]
    measurements = source["measurements"]
    assert len(measurements) == 4
    assert all(row["sample_count"] == 3 for row in measurements)
    assert all(row["stable_p95_ms"] == 103 for row in measurements)
    assert all(row["stable_max_ms"] == 103 for row in measurements)
    assert all(
        row["source_measurement_sha256"] == runner._canonical_sha256(source_measurement)
        for row, source_measurement in zip(mapped["measurements"], measurements, strict=True)
    )

    runs[-1]["run"]["working_database"] = runs[0]["run"]["working_database"]
    with pytest.raises(runner.EvidenceError, match="working database"):
        runner.merge_performance_runs(runs)
    runs[-1]["run"]["working_database"] = "working-12"
    runs[-1]["entry_operations"][7]["equivalence_basis_sha256"] = "0" * 64
    with pytest.raises(runner.EvidenceError, match="mapping"):
        runner.merge_performance_runs(runs)


def test_performance_cli_builds_twelve_single_dimension_real_ui_commands(
    tmp_path: Path,
) -> None:
    ca_path = tmp_path / "ca.pem"
    ca_path.write_text("test-ca", encoding="utf-8")
    args = Namespace(
        contract=tmp_path / "contract.json",
        entry_inventory=tmp_path / "inventory.json",
        fixture=tmp_path / "fixture.json",
        runtime_required_manifest=None,
    )
    commands = []
    for spec in runner.performance_run_matrix():
        invocation = {
            **spec,
            "template_database": f"template-{spec['dataset']}",
            "working_database": f"working-{spec['run_index']}",
            "origin_url": "https://localhost:63487",
            "proxy_url": (
                "http://127.0.0.1:63488"
                if spec["network"] == "normal"
                else "http://127.0.0.1:63489"
            ),
            "ca_path": str(ca_path),
        }
        commands.append(
            runner._fixed_real_ui_command(
                args,
                tmp_path / f"raw-{spec['run_index']}.json",
                performance_run=invocation,
            )
        )

    assert len(commands) == 12
    assert all("--performance-dataset" in command for command in commands)
    assert all("--performance-network" in command for command in commands)
    assert all("--performance-sample-index" in command for command in commands)
    assert all("--performance-include-scenarios" not in command for command in commands)
    assert {
        command[command.index("--performance-working-database") + 1] for command in commands
    } == {f"working-{index}" for index in range(1, 13)}


def test_performance_run_plan_requires_explicit_fresh_clone_receipts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan_path = _performance_run_plan(tmp_path / "performance-plan.json")
    source = {"commit": "c" * 40, "tree": "d" * 40}
    release_binding = json.loads(plan_path.read_text(encoding="utf-8"))["release_binding"]
    assert len(runner.load_performance_run_plan(plan_path, expected_binding=release_binding)) == 12
    runtime_contract_path = tmp_path / "cloud-runtime-contract.json"
    runtime_contract_path.write_text("{}\n", encoding="utf-8")
    runtime_descriptor = {
        "path": str(runtime_contract_path.resolve()),
        "bytes": runtime_contract_path.stat().st_size,
        "sha256": runner._sha256(runtime_contract_path),
    }
    business_scenario_path = tmp_path / "business-scenario.json"
    business_scenario_path.write_text(
        json.dumps({"producer_inputs": {"cloud_runtime_contract": runtime_descriptor}}),
        encoding="utf-8",
    )
    from scripts import phase9_semantic_parity_cloud_adapter as cloud_adapter

    runtime_identities = {
        name: {"session_id": f"session-{name}", "user_id": f"user-{name}"}
        for name in ("account_a", "account_b", "denied")
    }
    monkeypatch.setattr(
        cloud_adapter,
        "_semantic_runtime_contract",
        lambda _path: {
            "release_identity": dict(release_binding),
            "identities": runtime_identities,
        },
    )

    monkeypatch.setattr(runner, "_checkout_binding", lambda _root: source)
    monkeypatch.setattr(runner, "_require_clean_checkout", lambda _root: None)
    monkeypatch.setattr(
        runner,
        "bind_formal_business_evidence",
        lambda *_args, **_kwargs: (dict(release_binding), {}),
    )
    monkeypatch.setenv(
        "COSTFLOW_TEST_PLAN_ADMIN_DSN",
        "postgresql://admin:secret@127.0.0.1:5432/postgres",
    )
    working = tuple(f"costflow_semantic_task_run_{index:02d}" for index in range(1, 13))
    for index, database in enumerate(working, start=1):
        monkeypatch.setenv(
            f"COSTFLOW_P8_M_PRODUCT_RUN_{index:02d}_PROOF_DSN",
            f"postgresql://proof:secret@127.0.0.1:5432/{database}",
        )
        monkeypatch.setenv(
            f"COSTFLOW_P8_M_PRODUCT_RUN_{index:02d}_BUSINESS_DSN",
            f"postgresql://costflow_business:secret@127.0.0.1:5432/{database}",
        )
    created = []
    monkeypatch.setattr(
        runner,
        "_create_fresh_performance_databases",
        lambda _dsn, *, templates, working_databases: (
            created.append((dict(templates), tuple(working_databases))) or tuple(working_databases)
        ),
    )
    inspections: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        runner,
        "_inspect_clone_content",
        lambda _dsn, **kwargs: (
            inspections.append((_dsn, kwargs))
            or _content_proof(
                1 if int(str(kwargs["expected_database"]).rsplit("_", 1)[1]) <= 6 else 2
            )
        ),
    )
    ca_path = tmp_path / "prepared-ca.pem"
    ca_path.write_text("ca", encoding="utf-8")
    prepared_path = tmp_path / "prepared-plan.json"
    runner.prepare_performance_run_plan(
        Namespace(
            source_commit=source["commit"],
            source_tree=source["tree"],
            business_scenario=business_scenario_path,
            business_gate=tmp_path / "business-gate.json",
            admin_dsn_env="COSTFLOW_TEST_PLAN_ADMIN_DSN",
            production_template_database="template-production",
            synthetic_template_database="template-synthetic",
            working_database_prefix="costflow_semantic_task_run",
            proof_dsn_env_template="COSTFLOW_P8_M_PRODUCT_RUN_{run_index:02d}_PROOF_DSN",
            business_dsn_env_template=("COSTFLOW_P8_M_PRODUCT_RUN_{run_index:02d}_BUSINESS_DSN"),
            origin_url="https://localhost:63511",
            normal_proxy_url="http://127.0.0.1:63512",
            weak_proxy_url="http://127.0.0.1:63513",
            ca_path=ca_path,
            output=prepared_path,
        )
    )
    assert created == [
        (
            {
                "production": "template-production",
                "synthetic_2x": "template-synthetic",
            },
            working,
        )
    ]
    assert len(inspections) == 12
    assert all(
        str(item[1]["runtime_dsn"]).startswith("postgresql://costflow_business:")
        and set(item[1]["required_session_pairs"])
        == {(value["session_id"], value["user_id"]) for value in runtime_identities.values()}
        for item in inspections
    )
    assert (
        len(
            runner.load_performance_run_plan(
                prepared_path,
                expected_binding=release_binding,
            )
        )
        == 12
    )
    stale = json.loads(prepared_path.read_text(encoding="utf-8"))
    stale["release_binding"]["database_fingerprint"] = "e" * 64
    prepared_path.write_text(json.dumps(stale), encoding="utf-8")
    with pytest.raises(runner.EvidenceError, match="release binding mismatch"):
        runner.load_performance_run_plan(prepared_path, expected_binding=release_binding)

    for index, database in enumerate(working, start=1):
        monkeypatch.setenv(
            f"COSTFLOW_P8_M_PRODUCT_RUN_{index:02d}_BUSINESS_DSN",
            f"postgresql://proof:other@127.0.0.1:5432/{database}?application_name=business",
        )
    same_role_path = tmp_path / "same-role-plan.json"
    with pytest.raises(runner.EvidenceError, match="must use costflow_business"):
        runner.prepare_performance_run_plan(
            Namespace(
                source_commit=source["commit"],
                source_tree=source["tree"],
                business_scenario=business_scenario_path,
                business_gate=tmp_path / "business-gate.json",
                admin_dsn_env="COSTFLOW_TEST_PLAN_ADMIN_DSN",
                production_template_database="template-production",
                synthetic_template_database="template-synthetic",
                working_database_prefix="costflow_semantic_task_run",
                proof_dsn_env_template=("COSTFLOW_P8_M_PRODUCT_RUN_{run_index:02d}_PROOF_DSN"),
                business_dsn_env_template=(
                    "COSTFLOW_P8_M_PRODUCT_RUN_{run_index:02d}_BUSINESS_DSN"
                ),
                origin_url="https://localhost:63511",
                normal_proxy_url="http://127.0.0.1:63512",
                weak_proxy_url="http://127.0.0.1:63513",
                ca_path=ca_path,
                output=same_role_path,
            )
        )
    assert not same_role_path.exists()

    for index, database in enumerate(working, start=1):
        monkeypatch.setenv(
            f"COSTFLOW_P8_M_PRODUCT_RUN_{index:02d}_BUSINESS_DSN",
            f"postgresql://costflow_business:secret@127.0.0.1:5432/{database}",
        )
    cleaned: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        runner,
        "_inspect_clone_content",
        Mock(side_effect=[*[_content_proof(1) for _ in range(6)], RuntimeError("fail")]),
    )
    monkeypatch.setattr(
        runner,
        "_drop_task_databases",
        lambda _dsn, databases: cleaned.append(tuple(databases)),
    )
    failed_path = tmp_path / "failed-plan.json"
    with pytest.raises(runner.EvidenceError, match="run_index=7"):
        runner.prepare_performance_run_plan(
            Namespace(
                source_commit=source["commit"],
                source_tree=source["tree"],
                business_scenario=business_scenario_path,
                business_gate=tmp_path / "business-gate.json",
                admin_dsn_env="COSTFLOW_TEST_PLAN_ADMIN_DSN",
                production_template_database="template-production",
                synthetic_template_database="template-synthetic",
                working_database_prefix="costflow_semantic_task_run",
                proof_dsn_env_template=("COSTFLOW_P8_M_PRODUCT_RUN_{run_index:02d}_PROOF_DSN"),
                business_dsn_env_template=(
                    "COSTFLOW_P8_M_PRODUCT_RUN_{run_index:02d}_BUSINESS_DSN"
                ),
                origin_url="https://localhost:63511",
                normal_proxy_url="http://127.0.0.1:63512",
                weak_proxy_url="http://127.0.0.1:63513",
                ca_path=ca_path,
                output=failed_path,
            )
        )
    assert cleaned == [working]
    assert not failed_path.exists()

    payload = json.loads(plan_path.read_text(encoding="utf-8"))
    payload["runs"][5]["fresh_clone"]["before_absent"] = False
    plan_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(runner.EvidenceError, match="fresh-clone"):
        runner.load_performance_run_plan(plan_path, expected_binding=release_binding)


def _fixture(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema": "costflow.product_behavior_fixture.v1",
                "fixture_id": "phase8-formal-cccccccc",
                "seed": 222,
                "data": {
                    "records": [{"record_id": "row-1", "amount": "10.00"}],
                    "release_commit": "c" * 40,
                    "release_tree": "d" * 40,
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def _formal_business_evidence(
    root: Path,
    *,
    commit: str,
    tree: str,
    release_version: str = "2.2.2",
) -> tuple[Path, Path, dict[str, str]]:
    input_files = {
        "source_archive": root / "source.tar",
        "canonical_snapshot": root / "canonical-snapshot.json",
        "migration_ledger": root / "migration-ledger.json",
        "fixture_manifest": root / "fixture-manifest.json",
        "runtime_manifest": root / "runtime-manifest.json",
    }
    descriptors: dict[str, dict[str, object]] = {}
    for name, path in input_files.items():
        path.write_bytes(f"{name}\n".encode())
        descriptors[name] = {
            "path": str(path.resolve()),
            "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    identity = {
        "release_version": "2.2.2",
        "commit": commit,
        "tree": tree,
        "source_archive_path": str(input_files["source_archive"].resolve()),
        "source_archive_sha256": str(descriptors["source_archive"]["sha256"]),
        "migration_ledger_hash": str(descriptors["migration_ledger"]["sha256"]),
        "canonical_snapshot_sha256": str(descriptors["canonical_snapshot"]["sha256"]),
        "fixture_manifest_sha256": str(descriptors["fixture_manifest"]["sha256"]),
        "runtime_manifest_sha256": str(descriptors["runtime_manifest"]["sha256"]),
        "oracle_profile_hash": "e" * 64,
        "database_fingerprint": "f" * 64,
    }
    full_scenario = full_gate = None
    if release_version == "2.4.6":
        from test_business_performance_binding import _business_inputs

        unit_root = root / "business-unit-fixtures"
        unit_root.mkdir()
        full_scenario, full_gate, identity = _business_inputs(
            unit_root, release_version=release_version
        )
        identity.update(commit=commit, tree=tree)
    runtime_contract = root / "semantic-loopback-runtime.json"
    runtime_contract.write_text(
        json.dumps(
            {
                "schema": "costflow.semantic_loopback_runtime.v1",
                "formal_terminal": True,
                "release_identity": {
                    **identity,
                    "canonical_snapshot_row_count": 30_685,
                },
                "api_url": "http://127.0.0.1:63514",
                "dsn_env": "COSTFLOW_SEMANTIC_CLOUD_DSN",
                "database_fingerprint": identity["database_fingerprint"],
                "org_id": "local",
                "project_id": "project-1",
                "identities": {
                    "account_a": {
                        "user_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                        "role": "super_admin",
                        "token_env": "SEMANTIC_TOKEN_A",
                        "session_id": "11111111-1111-4111-8111-111111111111",
                    },
                    "account_b": {
                        "user_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                        "role": "editor",
                        "token_env": "SEMANTIC_TOKEN_B",
                        "session_id": "22222222-2222-4222-8222-222222222222",
                    },
                    "denied": {
                        "user_id": "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
                        "role": "guest",
                        "token_env": "SEMANTIC_TOKEN_DENIED",
                        "session_id": "33333333-3333-4333-8333-333333333333",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    runtime_contract_descriptor = {
        "path": str(runtime_contract.resolve()),
        "bytes": runtime_contract.stat().st_size,
        "sha256": hashlib.sha256(runtime_contract.read_bytes()).hexdigest(),
    }
    scenario = root / "business-scenario.json"
    scenario.write_text(
        json.dumps(
            {
                "release_identity": identity,
                "producer_inputs": {
                    **descriptors,
                    "cloud_runtime_contract": runtime_contract_descriptor,
                    "oracle_profile_hash": identity["oracle_profile_hash"],
                },
            }
        ),
        encoding="utf-8",
    )
    gate = root / "business-gate.json"
    gate.write_text(
        json.dumps(
            {
                "gate": "BUSINESS_SEMANTIC_PARITY_GATE",
                "ready": True,
                "release_identity": identity,
            }
        ),
        encoding="utf-8",
    )
    if full_scenario is not None:
        full_payload = json.loads(full_scenario.read_text())
        full_payload["release_identity"] = identity
        full_payload["producer_inputs"]["cloud_runtime_contract"] = runtime_contract_descriptor
        scenario.write_text(json.dumps(full_payload), encoding="utf-8")
        full_gate_payload = json.loads(full_gate.read_text())
        full_gate_payload["release_identity"] = identity
        gate.write_text(json.dumps(full_gate_payload), encoding="utf-8")
    return scenario, gate, identity


def _nested_keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return {
            *(str(key) for key in value),
            *(nested for child in value.values() for nested in _nested_keys(child)),
        }
    if isinstance(value, list):
        return {nested for child in value for nested in _nested_keys(child)}
    return set()


def _harness(
    path: Path,
    *,
    monkeypatch: pytest.MonkeyPatch,
    include_performance: bool = True,
    omit_rows: bool = False,
    omit_dimension: bool = False,
    runtime_commit: str = "c" * 40,
    runtime_tree: str = "d" * 40,
    corrupt_driver_sha: bool = False,
) -> Path:
    state = {"columns": [{"id": "amount"}], "rows": [{"record_id": "row-1"}]}
    if omit_rows:
        state.pop("rows")
    measurements = _measurements()
    if omit_dimension:
        measurements.pop()
    performance_field = (
        f", **{OPERATION_MAPPING!r}, 'executed': True, 'measurements': measurements"
        if include_performance
        else ""
    )
    driver_sha = (
        "'0' * 64" if corrupt_driver_sha else "hashlib.sha256(driver_path.read_bytes()).hexdigest()"
    )
    code = f"""
import hashlib, json, os
from pathlib import Path
fixture = Path(os.environ['COSTFLOW_PRODUCT_BEHAVIOR_FIXTURE'])
output = Path(os.environ['COSTFLOW_PRODUCT_BEHAVIOR_RAW_OUTPUT'])
driver_path = Path(__file__).resolve()
measurements = {measurements!r}
mapping = {OPERATION_MAPPING!r}
measurements = [dict(row, **mapping, executed=True) for row in measurements]
performance_dataset = os.environ.get('COSTFLOW_PRODUCT_BEHAVIOR_PERFORMANCE_DATASET')
performance_network = os.environ.get('COSTFLOW_PRODUCT_BEHAVIOR_PERFORMANCE_NETWORK')
performance_sample = os.environ.get('COSTFLOW_PRODUCT_BEHAVIOR_PERFORMANCE_SAMPLE_INDEX')
if performance_dataset:
  measurements = [
    dict(row, sample_index=int(performance_sample), **mapping, executed=True)
    for row in measurements
    if row['dataset'] == performance_dataset and row['network'] == performance_network
  ]
scenarios = [{{
  'id': 'view.flow.structure', 'status': 'PASS',
  'execution': {{'driver': 'real_ui', 'entrypoint': 'main_window',
                'actions': ['open-view'], 'observed_control_ids': ['grid']}},
  'state': {state!r}
}}]
if (
  performance_dataset
  and os.environ.get('COSTFLOW_PRODUCT_BEHAVIOR_PERFORMANCE_INCLUDE_SCENARIOS') != 'true'
):
  scenarios = []
payload = {{
  'schema': 'costflow.product_behavior_observations.v1',
  'evidence_phase': os.environ['COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE'],
  'fixture_sha256': os.environ['COSTFLOW_PRODUCT_BEHAVIOR_FIXTURE_SHA256'],
  'runtime_binding': {{'commit': {runtime_commit!r}, 'tree': {runtime_tree!r}}},
  'driver': {{
    'kind': 'tracked_costflow_source_runtime',
    'path': str(driver_path),
    'sha256': {driver_sha},
  }},
  'isolation': {{'disposable_profile': True, 'host_business_data_access': False,
                 'fixture_reset': True}},
  'views': ['flow'], 'imports': [],
  'entry_operations': [{{
    'operation_id': 'view:flow:enter', 'scenario_id': 'view.flow.structure',
    'status': 'GREEN', 'ui_entrypoint': 'main_window.view.flow',
    'semantic_control_id': 'view:flow:enter',
    'state': {{'visible_record_ids': ['row-1']}}{performance_field}
  }}],
  'scenarios': scenarios
}}
output.write_text(json.dumps(payload), encoding='utf-8')
"""
    path.write_text(code, encoding="utf-8")
    monkeypatch.setattr(runner, "_real_ui_driver_path", lambda: path.resolve())
    monkeypatch.setattr(
        runner,
        "_fixed_real_ui_command",
        lambda _args, _raw_path, **_kwargs: [sys.executable, str(path.resolve())],
    )
    return path


@pytest.fixture(autouse=True)
def _bind_checkout_to_test_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        runner,
        "_checkout_binding",
        lambda _root: {"commit": "c" * 40, "tree": "d" * 40},
    )
    monkeypatch.setattr(runner, "_require_clean_checkout", lambda _root: None)


def test_formal_collector_rejects_historical_client_execution() -> None:
    with pytest.raises(SystemExit):
        runner.build_parser().parse_args(
            [
                "collect",
                "--kind",
                "old",
            ]
        )


def test_formal_collector_exposes_no_caller_harness_command_or_cwd() -> None:
    collect = runner.build_parser()._subparsers._group_actions[0].choices["collect"]
    destinations = {action.dest for action in collect._actions}

    assert "harness_command_json" not in destinations
    assert "harness_cwd" not in destinations


@pytest.mark.parametrize(
    ("runtime_commit", "corrupt_driver_sha"),
    [(("e" * 40), False), (("c" * 40), True)],
)
def test_collector_rejects_runtime_or_driver_identity_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_commit: str,
    corrupt_driver_sha: bool,
) -> None:
    contract = _contract(tmp_path / "contract.json")
    fixture = _fixture(tmp_path / "fixture.json")
    asset = tmp_path / "CostFlow-2.2.2.exe"
    asset.write_bytes(b"signed-current")
    _harness(
        tmp_path / "harness.py",
        monkeypatch=monkeypatch,
        runtime_commit=runtime_commit,
        corrupt_driver_sha=corrupt_driver_sha,
    )
    inventory = _entry_inventory(
        tmp_path / "inventory.json",
        commit="c" * 40,
        tree="d" * 40,
    )
    monkeypatch.setattr(
        runner,
        "_authenticode",
        lambda _path: {"status": "Valid", "thumbprint": "E" * 40},
    )

    assert (
        runner.main(
            [
                "collect",
                "--kind",
                "current",
                "--contract",
                str(contract),
                "--fixture",
                str(fixture),
                "--entry-inventory",
                str(inventory),
                "--runtime-asset",
                str(asset),
                "--source-commit",
                "c" * 40,
                "--source-tree",
                "d" * 40,
                "--signer-thumbprint",
                "E" * 40,
                "--output",
                str(tmp_path / "runner.json"),
            ]
        )
        == 1
    )


def test_collector_fails_closed_when_harness_omits_required_structured_state(
    tmp_path: Path, monkeypatch
) -> None:
    contract = _contract(tmp_path / "contract.json")
    fixture = _fixture(tmp_path / "fixture.json")
    asset = tmp_path / "CostFlow-2.2.2.exe"
    asset.write_bytes(b"signed-current")
    _harness(tmp_path / "harness.py", monkeypatch=monkeypatch, omit_rows=True)
    inventory = _entry_inventory(tmp_path / "inventory.json", commit="c" * 40, tree="d" * 40)
    monkeypatch.setattr(
        runner,
        "_authenticode",
        lambda _path: {"status": "Valid", "thumbprint": "E" * 40},
    )

    result = runner.main(
        [
            "collect",
            "--kind",
            "current",
            "--contract",
            str(contract),
            "--fixture",
            str(fixture),
            "--entry-inventory",
            str(inventory),
            "--runtime-asset",
            str(asset),
            "--source-commit",
            "c" * 40,
            "--source-tree",
            "d" * 40,
            "--signer-thumbprint",
            "E" * 40,
            "--output",
            str(tmp_path / "runner.json"),
        ]
    )

    assert result == 1
    failure = json.loads((tmp_path / "runner.json").read_text(encoding="utf-8"))
    assert failure["ready"] is False
    assert failure["execution_failure"]["stage"] == "real_ui_driver"
    assert failure["execution_failure"]["returncode"] == 0
    assert failure["execution_failure"]["child_output"]["schema"] == runner.OBSERVATIONS_SCHEMA


def test_collector_binds_final_signed_current_executable(tmp_path: Path, monkeypatch) -> None:
    contract = _contract(tmp_path / "contract.json")
    fixture = _fixture(tmp_path / "fixture.json")
    asset = tmp_path / "CostFlow-2.2.2.exe"
    asset.write_bytes(b"signed-current")
    _harness(tmp_path / "harness.py", monkeypatch=monkeypatch)
    inventory = _entry_inventory(tmp_path / "inventory.json", commit="c" * 40, tree="d" * 40)
    monkeypatch.setattr(
        runner,
        "_authenticode",
        lambda _path: {"status": "Valid", "thumbprint": "E" * 40},
    )
    output = tmp_path / "runner.json"

    result = runner.main(
        [
            "collect",
            "--kind",
            "current",
            "--contract",
            str(contract),
            "--fixture",
            str(fixture),
            "--entry-inventory",
            str(inventory),
            "--runtime-asset",
            str(asset),
            "--source-commit",
            "c" * 40,
            "--source-tree",
            "d" * 40,
            "--signer-thumbprint",
            "E" * 40,
            "--output",
            str(output),
        ]
    )

    assert result == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["binding"] == {"commit": "c" * 40, "tree": "d" * 40}
    assert payload["runtime_asset"]["source_commit_binding"] == "BOUND"
    assert payload["runtime_asset"]["signature"] == {
        "status": "Valid",
        "thumbprint": "E" * 40,
    }
    assert payload["entry_operation_summary"] == {
        "expected_count": 1,
        "observed_count": 1,
        "green_count": 1,
        "red_count": 0,
        "mapped_count": 0,
        "measured_source_count": 1,
        "missing_ids": [],
        "not_performance_applicable_count": 0,
        "slowest_top_n": [{"operation_id": "view:flow:enter", "stable_ms": 100.0}],
        "performance_target": "2.2.2_exact_h",
        "oracle_performance_usage": "REFERENCE_ONLY_NOT_MEASURED",
    }


def _collect_candidate_unit_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *,
    release_version: str = "2.2.2", source: dict[str, str] | None = None,
    contract_payload: dict | None = None, inventory_payload: dict | None = None,
    observation_override: dict | None = None, runtime_manifest_factory=None,
) -> dict:
    """Synthetic unit fixture: mocked API/PG and scripted driver, no real acceptance."""
    source = source or {"commit": "c" * 40, "tree": "d" * 40}
    commit, tree = source["commit"], source["tree"]
    contract = _contract(tmp_path / "contract.json")
    if contract_payload is not None:
        contract.write_text(json.dumps(contract_payload), encoding="utf-8")
    fixture_template = _fixture(tmp_path / "fixture-template.json")
    import_rows = []
    for import_type in sorted(runner.SIGNED_GUI_REQUIRED_IMPORTS):
        fixture_path = tmp_path / f"import-{import_type}.csv"
        fixture_path.write_text(f"{import_type}\n", encoding="utf-8")
        import_rows.append(
            {
                "import_type": import_type,
                "file": str(fixture_path),
                "bytes": fixture_path.stat().st_size,
                "sha256": hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
            }
        )
    import_manifest = tmp_path / "import-fixture-manifest.json"
    import_manifest.write_text(json.dumps({"imports": import_rows}), encoding="utf-8")
    fixture_template_payload = json.loads(fixture_template.read_text(encoding="utf-8"))
    fixture_template_payload["import_fixture_manifest"] = str(import_manifest)
    fixture_template.write_text(json.dumps(fixture_template_payload), encoding="utf-8")
    ramp_inputs = []
    for form_key in sorted(runner.SIGNED_GUI_RAMP_FORMS):
        fixture_path = tmp_path / f"ramp-{form_key}.csv"
        fixture_path.write_text(f"{form_key}\n", encoding="utf-8")
        ramp_inputs.append(
            {
                "form_key": form_key,
                "file": str(fixture_path),
                "sha256": hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
            }
        )
    ramp_prepare = tmp_path / "ramp-focused-prepare.json"
    ramp_prepare.write_text(json.dumps({"real_inputs": ramp_inputs}), encoding="utf-8")
    fixture = tmp_path / "fixture.json"
    prepared_fixture = runner.prepare_candidate_fixture(
        Namespace(
            template_fixture=fixture_template,
            source_commit=commit,
            source_tree=tree,
            ramp_focused_prepare=ramp_prepare,
            output=fixture,
        )
    )
    assert prepared_fixture["ready"] is True
    assert prepared_fixture["source_binding"] == {"commit": commit, "tree": tree}
    assert json.loads(fixture.read_text(encoding="utf-8"))["data"]["release_commit"] == commit
    import_fixtures = json.loads(fixture.read_text(encoding="utf-8"))["signed_gui_import_fixtures"]
    expected_imports = {
        *((import_type, "") for import_type in runner.SIGNED_GUI_REQUIRED_IMPORTS - {"source_ramp"}),
        *(("source_ramp", form_key) for form_key in runner.SIGNED_GUI_RAMP_FORMS),
    }
    assert len(import_fixtures) == len(expected_imports)
    assert {
        (row["import_type"], row.get("form_key", "")) for row in import_fixtures
    } == expected_imports
    asset = tmp_path / "CostFlow.py"
    asset.write_text("# exact source candidate\n", encoding="utf-8")
    harness_path = _harness(
        tmp_path / "harness.py",
        monkeypatch=monkeypatch,
        include_performance=False,
        runtime_commit=commit,
        runtime_tree=tree,
    )
    inventory = _entry_inventory(tmp_path / "inventory.json", commit=commit, tree=tree)
    if observation_override is not None:
        code = harness_path.read_text()
        code = code.replace("output.write_text(json.dumps(payload), encoding='utf-8')", f"payload.update({observation_override!r})\noutput.write_text(json.dumps(payload), encoding='utf-8')")
        harness_path.write_text(code, encoding="utf-8")
    if inventory_payload is not None:
        inventory.write_text(json.dumps(inventory_payload), encoding="utf-8")
    runtime_manifest = runtime_manifest_factory(inventory) if runtime_manifest_factory else None
    if runtime_manifest is not None:
        code = harness_path.read_text()
        code = code.replace(
            "output.write_text(json.dumps(payload), encoding='utf-8')",
            "runtime_path = Path(os.environ['COSTFLOW_PRODUCT_BEHAVIOR_RUNTIME_REQUIRED_MANIFEST'])\n"
            "payload['runtime_required_manifest'] = {'path': str(runtime_path.resolve()), "
            "'size': runtime_path.stat().st_size, 'sha256': hashlib.sha256(runtime_path.read_bytes()).hexdigest()}\n"
            "output.write_text(json.dumps(payload), encoding='utf-8')",
        )
        harness_path.write_text(code, encoding="utf-8")
    scenario, gate, identity = _formal_business_evidence(
        tmp_path,
        commit=commit,
        tree=tree,
        release_version=release_version,    )
    output = tmp_path / "runner.json"
    expected_tokens = {
        "COSTFLOW_PRODUCT_BEHAVIOR_TOKEN": "candidate-account-a",
        "COSTFLOW_PRODUCT_BEHAVIOR_TOKEN_B": "candidate-account-b",
        "COSTFLOW_PRODUCT_BEHAVIOR_DENIED_TOKEN": "candidate-denied",
    }
    for name, value in expected_tokens.items():
        monkeypatch.setenv(name, value)
    candidate_dsn = (
        "postgresql://costflow_business:temporary-secret@127.0.0.1:5432/costflow_semantic_candidate"
    )
    monkeypatch.setenv("COSTFLOW_SEMANTIC_CLOUD_DSN", candidate_dsn)
    monkeypatch.setenv(
        "COSTFLOW_PRODUCT_BEHAVIOR_ADMIN_DSN",
        "postgresql://admin:temporary-admin@127.0.0.1:5432/postgres",
    )
    monkeypatch.setenv("COSTFLOW_TEST_ACCESS_TOKEN", "ambient-token")
    portable = Path(sys.executable).resolve()
    monkeypatch.setattr(
        runner,
        "PORTABLE_PYTHON_IDENTITY",
        {
            "path": str(portable),
            "version": platform.python_version(),
            "sha256": hashlib.sha256(portable.read_bytes()).hexdigest(),
        },
    )
    clone_calls = []
    drop_calls = []
    monkeypatch.setattr(
        runner,
        "_create_fresh_performance_databases",
        lambda admin_dsn, **kwargs: (
            clone_calls.append((admin_dsn, kwargs)) or tuple(kwargs["working_databases"])
        ),
    )
    monkeypatch.setattr(
        runner,
        "_drop_task_databases",
        lambda admin_dsn, databases: drop_calls.append((admin_dsn, tuple(databases))),
    )
    monkeypatch.setattr(
        runner,
        "_inspect_clone_content",
        lambda _dsn, **_kwargs: _content_proof(1),
    )

    import psycopg

    class _FingerprintCursor:
        def __init__(self, database):
            self.database = database

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, _sql):
            return None

        def fetchone(self):
            return self.database, "PostgreSQL 16 test"

    class _FingerprintConnection:
        def __init__(self, database):
            self.database = database

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def cursor(self):
            return _FingerprintCursor(self.database)

    monkeypatch.setattr(
        psycopg,
        "connect",
        lambda dsn: _FingerprintConnection(dsn.rsplit("/", 1)[1]),
    )

    class _Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    socket_calls = 0

    def create_connection(*_args, **_kwargs):
        nonlocal socket_calls
        socket_calls += 1
        if socket_calls == 2:
            return _Connection()
        raise OSError("listener absent")

    monkeypatch.setattr(runner.socket, "create_connection", create_connection)
    real_popen = runner.subprocess.Popen
    child_envs: list[dict[str, str]] = []
    business_processes = []
    driver_processes = []

    class _BusinessProcess:
        pid = 900_101

        def __init__(self, kwargs):
            self.kwargs = kwargs
            self.exited = False

        def poll(self):
            return 0 if self.exited else None

        @staticmethod
        def wait(**_kwargs):
            return 0

        def kill(self):
            self.exited = True

    class _DriverProcess:
        def __init__(self, process):
            process.wait(timeout=30)
            self.pid = process.pid
            self.returncode = 0
            self.fallback_killed = False
            self.first_poll = True

        def poll(self):
            if self.first_poll:
                self.first_poll = False
                return 0
            return 0 if self.fallback_killed else None

        def wait(self, *, timeout):
            if not self.fallback_killed:
                raise runner.subprocess.TimeoutExpired("driver", timeout)
            return 0

        def kill(self):
            self.fallback_killed = True

    def popen(command, *args, **kwargs):
        if command[1:3] == ["-m", "scripts.phase9_semantic_parity_cloud_adapter"]:
            process = _BusinessProcess(kwargs)
            business_processes.append(process)
            return process
        if "COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE" in kwargs.get("env", {}):
            child_envs.append(dict(kwargs["env"]))
            process = _DriverProcess(real_popen(command, *args, **kwargs))
            driver_processes.append(process)
            return process
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(runner.subprocess, "Popen", popen)
    real_run = runner.subprocess.run

    def run(command, *args, **kwargs):
        if command and command[0] == "taskkill":
            if driver_processes and str(driver_processes[0].pid) in command:
                return runner.subprocess.CompletedProcess(command, 1, b"", b"")
            business_processes[0].exited = True
            return runner.subprocess.CompletedProcess(command, 0, b"", b"")
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(runner.subprocess, "run", run)
    # This unit fixture exercises the guarded Windows taskkill path. Keep the
    # real host OS/pathlib unchanged and mock only the runner's OS observation.
    windows_os = Namespace(**vars(runner.os))
    windows_os.name = "nt"
    monkeypatch.setattr(runner, "os", windows_os)

    result = runner.main(
        [
            "collect",
            "--kind",
            "current",
            "--phase",
            "candidate_behavior",
            *([] if release_version == "2.2.2" else ["--release-version", release_version]),
            "--contract",
            str(contract),
            "--fixture",
            str(fixture),
            "--entry-inventory",
            str(inventory),
            *(["--runtime-required-manifest", str(runtime_manifest)] if runtime_manifest else []),
            "--business-scenario",
            str(scenario),
            "--business-gate",
            str(gate),
            "--runtime-asset",
            str(asset),
            "--source-commit",
            commit,
            "--source-tree",
            tree,
            "--output",
            str(output),
        ]
    )

    assert result == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema"] == "costflow.product_candidate_behavior.runner.v1"
    assert payload["runner_phase"] == "candidate_behavior"
    assert payload["evidence_type"] == "candidate_behavior"
    assert payload["source_asset"]["usage"] == "SOURCE_CANDIDATE_REAL_UI"
    assert payload["release_binding"] == identity
    assert payload["release_version"] == release_version
    assert len(payload["driver_progress_logs"]) == 1
    assert payload["driver_progress_logs"][0]["log"]["size"] >= 0
    assert (
        payload["business_evidence"]["scenario"]["sha256"]
        == hashlib.sha256(scenario.read_bytes()).hexdigest()
    )
    assert (
        payload["business_evidence"]["gate"]["sha256"]
        == hashlib.sha256(gate.read_bytes()).hexdigest()
    )
    operation_count = len(json.loads(inventory.read_text())["operations"])
    assert payload["entry_operation_summary"] == {
        "expected_count": operation_count,
        "observed_count": operation_count,
        "green_count": operation_count,
        "red_count": 0,
        "coverage_percent": 100,
    }
    assert len(child_envs) == 1
    assert {name: child_envs[0][name] for name in expected_tokens} == expected_tokens
    assert "candidate_" in child_envs[0]["COSTFLOW_SEMANTIC_CLOUD_DSN"]
    assert child_envs[0]["COSTFLOW_SEMANTIC_CLOUD_DSN"] != candidate_dsn
    assert "COSTFLOW_TEST_ACCESS_TOKEN" not in child_envs[0]
    assert len(clone_calls) == 1
    assert clone_calls[0][1]["dataset_sequence"] == ("candidate",)
    assert len(drop_calls) == 1
    lifecycle = payload["candidate_runtime_lifecycle"]
    assert lifecycle["lifecycle_entered"] is True
    assert lifecycle["lifecycle_exited"] is True
    assert lifecycle["cleanup_steps"][0] == {
        "step": "driver_tree",
        "status": "GREEN",
        "code": "driver_tree_fallback_stopped",
    }
    assert lifecycle["release_content_proof_before"] == lifecycle["release_content_proof_after"]
    assert lifecycle["cleanup_steps"][-2:] == [
        {
            "step": "candidate_clone_drop",
            "status": "GREEN",
            "code": "candidate_clone_remaining_zero",
        },
        {
            "step": "release_content_proof",
            "status": "GREEN",
            "code": "release_content_proof_match",
        },
    ]
    assert len(business_processes) == 1
    assert business_processes[0].kwargs["env"]["COSTFLOW_SEMANTIC_LOOPBACK_WORKERS"] == "1"
    from scripts.phase9_semantic_parity_cloud_adapter import (
        SEMANTIC_LOOPBACK_RUNTIME_ENV,
        _candidate_runtime_contract_from_env,
    )

    with monkeypatch.context() as child_environment:
        for name, value in business_processes[0].kwargs["env"].items():
            child_environment.setenv(name, value)
        child_contract = _candidate_runtime_contract_from_env(
            Path(business_processes[0].kwargs["env"][SEMANTIC_LOOPBACK_RUNTIME_ENV])
        )
    assert child_contract["release_identity"]["release_version"] == release_version
    assert {field: child_contract["release_identity"][field] for field in ("commit", "tree")} == source
    keys = _nested_keys(payload)
    assert "signature" not in keys
    assert "runtime_asset" not in keys
    assert "measurements" not in keys
    assert "performance_contract" not in keys
    assert "performance_target" not in keys
    assert "oracle_performance_usage" not in keys

    return payload


@pytest.mark.parametrize("release_version", ["2.2.2", "2.4.6"])
def test_collector_emits_independent_candidate_behavior_without_signed_or_performance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, release_version: str
) -> None:
    _collect_candidate_unit_fixture(tmp_path, monkeypatch, release_version=release_version)

def test_collector_rejects_performance_fields_during_candidate_behavior(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    contract = _contract(tmp_path / "contract.json")
    fixture = _fixture(tmp_path / "fixture.json")
    asset = tmp_path / "CostFlow.py"
    asset.write_text("# exact source candidate\n", encoding="utf-8")
    _harness(
        tmp_path / "harness.py",
        monkeypatch=monkeypatch,
        include_performance=True,
    )
    inventory = _entry_inventory(tmp_path / "inventory.json", commit="c" * 40, tree="d" * 40)
    scenario, gate, _identity = _formal_business_evidence(
        tmp_path,
        commit="c" * 40,
        tree="d" * 40,
    )

    result = runner.main(
        [
            "collect",
            "--kind",
            "current",
            "--phase",
            "candidate_behavior",
            "--contract",
            str(contract),
            "--fixture",
            str(fixture),
            "--entry-inventory",
            str(inventory),
            "--business-scenario",
            str(scenario),
            "--business-gate",
            str(gate),
            "--runtime-asset",
            str(asset),
            "--source-commit",
            "c" * 40,
            "--source-tree",
            "d" * 40,
            "--output",
            str(tmp_path / "runner.json"),
        ]
    )

    assert result == 1


def test_collector_emits_release_bound_source_operation_performance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "PERFORMANCE_MAPPED_OPERATION_COUNT", 1)
    monkeypatch.setattr(runner, "PERFORMANCE_MEASUREMENT_SOURCE_COUNT", 1)
    contract = _contract(tmp_path / "contract.json")
    fixture = _fixture(tmp_path / "fixture.json")
    asset = tmp_path / "CostFlow.py"
    asset.write_text("# exact source performance candidate\n", encoding="utf-8")
    _harness(tmp_path / "harness.py", monkeypatch=monkeypatch)
    inventory = _entry_inventory(
        tmp_path / "inventory.json",
        commit="c" * 40,
        tree="d" * 40,
    )
    scenario, gate, identity = _formal_business_evidence(
        tmp_path,
        commit="c" * 40,
        tree="d" * 40,
    )
    output = tmp_path / "operation-performance.json"
    portable = Path(sys.executable).resolve()
    monkeypatch.setattr(
        runner,
        "PORTABLE_PYTHON_IDENTITY",
        {
            "path": str(portable),
            "version": platform.python_version(),
            "sha256": hashlib.sha256(portable.read_bytes()).hexdigest(),
        },
    )
    for spec in runner.performance_run_matrix():
        suffix = f"{spec['run_index']:02d}"
        database = f"costflow_semantic_working_{spec['run_index']}"
        monkeypatch.setenv(
            f"COSTFLOW_PHASE7_PRODUCT_RUN_{suffix}_DSN",
            f"postgresql://proof:temporary-secret@127.0.0.1:5432/{database}",
        )
        monkeypatch.setenv(
            f"COSTFLOW_PHASE7_PRODUCT_RUN_{suffix}_BUSINESS_DSN",
            f"postgresql://costflow_business:temporary-secret@127.0.0.1:5432/{database}",
        )
    monkeypatch.setenv(
        "COSTFLOW_TEST_PLAN_ADMIN_DSN",
        "postgresql://admin:ambient-secret@127.0.0.1:5432/other_run",
    )
    monkeypatch.setenv("COSTFLOW_TEST_ACCESS_TOKEN", "ambient-token")
    monkeypatch.setenv("SUPABASE_URL", "https://ambient.invalid")
    monkeypatch.setenv("PHASE9_SERVICE_ROLE_KEY", "ambient-role-key")
    monkeypatch.setenv(
        "PHASE9_STAGING_DATABASE_URL",
        "postgresql://ambient:secret@127.0.0.1:5432/other_run",
    )
    monkeypatch.setattr(
        runner,
        "_inspect_clone_content",
        lambda dsn, **_kwargs: _content_proof(
            1 if int(dsn.rsplit("costflow_semantic_working_", 1)[1]) <= 6 else 2
        ),
    )

    import psycopg

    class _FingerprintCursor:
        def __init__(self, database):
            self.database = database

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, _sql):
            return None

        def fetchone(self):
            return self.database, "PostgreSQL 16 test"

    class _FingerprintConnection:
        def __init__(self, database):
            self.database = database

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def cursor(self):
            return _FingerprintCursor(self.database)

    monkeypatch.setattr(
        psycopg,
        "connect",
        lambda dsn: _FingerprintConnection(dsn.rsplit("/", 1)[1]),
    )

    class _Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    socket_calls = 0

    def create_connection(*_args, **_kwargs):
        nonlocal socket_calls
        socket_calls += 1
        if socket_calls % 3 == 2:
            return _Connection()
        raise OSError("listener absent")

    monkeypatch.setattr(runner.socket, "create_connection", create_connection)
    real_popen = runner.subprocess.Popen
    popen_calls = []
    driver_envs: list[dict[str, str]] = []

    class _BusinessProcess:
        def __init__(self, command, kwargs):
            self.index = len(popen_calls)
            self.pid = 900_000 + len(popen_calls)
            self.command = command
            self.kwargs = kwargs
            self.exited = False

        def poll(self):
            return 0 if self.exited else None

        def wait(self, **_kwargs):
            return 0

        def terminate(self):
            return None

        def kill(self):
            return None

    def popen(command, *args, **kwargs):
        if command[1:3] == [
            "-m",
            "scripts.phase9_semantic_parity_cloud_adapter",
        ]:
            process = _BusinessProcess(command, kwargs)
            popen_calls.append(process)
            return process
        if "COSTFLOW_PRODUCT_BEHAVIOR_PERFORMANCE_DATASET" in kwargs["env"]:
            if not driver_envs:
                popen_calls[-1].exited = True
            driver_envs.append(dict(kwargs["env"]))
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(runner.subprocess, "Popen", popen)
    real_run = runner.subprocess.run
    taskkill_calls: list[int] = []

    def run(command, *args, **kwargs):
        if command and command[0] == "taskkill":
            pid = int(command[command.index("/PID") + 1])
            taskkill_calls.append(pid)
            if pid == 900_001:
                popen_calls[1].exited = True
            return runner.subprocess.CompletedProcess(
                command,
                1 if pid == 900_001 else 0,
                b"",
                b"",
            )
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(runner.subprocess, "run", run)
    windows_os = Namespace(**vars(runner.os))
    windows_os.name = "nt"
    monkeypatch.setattr(runner, "os", windows_os)

    result = runner.main(
        [
            "collect",
            "--kind",
            "current",
            "--phase",
            "product_operation_performance",
            "--contract",
            str(contract),
            "--fixture",
            str(fixture),
            "--entry-inventory",
            str(inventory),
            "--business-scenario",
            str(scenario),
            "--business-gate",
            str(gate),
            "--runtime-asset",
            str(asset),
            "--performance-run-plan",
            str(
                _performance_run_plan(
                    tmp_path / "performance-plan.json",
                    release_binding=identity,
                )
            ),
            "--source-commit",
            "c" * 40,
            "--source-tree",
            "d" * 40,
            "--output",
            str(output),
        ]
    )

    assert result == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema"] == "costflow.product_operation_performance.runner.v1"
    assert payload["runner_phase"] == "product_operation_performance"
    assert payload["evidence_type"] == "product_operation_performance"
    assert payload["source_asset"]["usage"] == "SOURCE_OPERATION_PERFORMANCE"
    assert payload["release_binding"] == identity
    assert len(popen_calls) == 12
    assert taskkill_calls == [process.pid for process in popen_calls[1:]]
    assert all(process.command[-1] == "--serve-loopback" for process in popen_calls)
    assert all(
        process.kwargs["env"]["COSTFLOW_PRODUCT_BEHAVIOR_RUNTIME_DSN"].startswith(
            "postgresql://costflow_business:temporary-secret@"
        )
        for process in popen_calls
    )
    assert all(
        process.kwargs["env"]["BUSINESS_API_ENVIRONMENT"] == "semantic_terminal"
        and process.kwargs["env"]["COSTFLOW_SEMANTIC_LOOPBACK_WORKERS"] == "1"
        for process in popen_calls
    )
    assert len(driver_envs) == 12
    for child_env in [
        *[dict(process.kwargs["env"]) for process in popen_calls],
        *driver_envs,
    ]:
        assert "COSTFLOW_TEST_PLAN_ADMIN_DSN" not in child_env
        assert "COSTFLOW_TEST_ACCESS_TOKEN" not in child_env
        assert "SUPABASE_URL" not in child_env
        assert "PHASE9_SERVICE_ROLE_KEY" not in child_env
        assert "PHASE9_STAGING_DATABASE_URL" not in child_env
        assert not any(name.startswith("COSTFLOW_PHASE7_PRODUCT_RUN_") for name in child_env)
    assert all(
        child_env["COSTFLOW_SEMANTIC_CLOUD_DSN"].startswith(
            "postgresql://costflow_business:temporary-secret@"
        )
        for child_env in driver_envs
    )
    assert (
        payload["business_evidence"]["scenario"]["sha256"]
        == hashlib.sha256(scenario.read_bytes()).hexdigest()
    )
    assert (
        payload["business_evidence"]["gate"]["sha256"]
        == hashlib.sha256(gate.read_bytes()).hexdigest()
    )
    assert (
        payload["performance_contract_sha256"]
        == hashlib.sha256(
            json.dumps(
                payload["performance_contract"],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
    )
    assert len(payload["entry_operations"]) == 1
    assert payload["scenarios"] == []
    assert payload["performance_run_summary"]["mapped_operation_count"] == 1
    assert payload["performance_run_summary"]["measurement_source_operation_count"] == 1
    assert len(payload["performance_runtime_lifecycles"]) == 12
    assert "temporary-secret" not in json.dumps(payload["performance_runtime_lifecycles"])
    measurements = payload["entry_operations"][0]["measurements"]
    assert len(measurements) == 4
    assert {(row["dataset"], row["network"]) for row in measurements} == {
        ("production", "normal"),
        ("production", "3mbps"),
        ("synthetic_2x", "normal"),
        ("synthetic_2x", "3mbps"),
    }


def test_collector_fails_closed_when_one_performance_dimension_is_missing(
    tmp_path: Path, monkeypatch
) -> None:
    contract = _contract(tmp_path / "contract.json")
    fixture = _fixture(tmp_path / "fixture.json")
    asset = tmp_path / "CostFlow-2.2.2.exe"
    asset.write_bytes(b"signed-current")
    _harness(
        tmp_path / "harness.py",
        monkeypatch=monkeypatch,
        omit_dimension=True,
    )
    inventory = _entry_inventory(tmp_path / "inventory.json", commit="c" * 40, tree="d" * 40)
    monkeypatch.setattr(
        runner,
        "_authenticode",
        lambda _path: {"status": "Valid", "thumbprint": "E" * 40},
    )

    result = runner.main(
        [
            "collect",
            "--kind",
            "current",
            "--contract",
            str(contract),
            "--fixture",
            str(fixture),
            "--entry-inventory",
            str(inventory),
            "--runtime-asset",
            str(asset),
            "--source-commit",
            "c" * 40,
            "--source-tree",
            "d" * 40,
            "--signer-thumbprint",
            "E" * 40,
            "--output",
            str(tmp_path / "runner.json"),
        ]
    )

    assert result == 1


def test_collector_fails_closed_when_cold_p95_exceeds_three_seconds(
    tmp_path: Path, monkeypatch
) -> None:
    contract = _contract(tmp_path / "contract.json")
    fixture = _fixture(tmp_path / "fixture.json")
    asset = tmp_path / "CostFlow-2.2.2.exe"
    asset.write_bytes(b"signed-current")
    harness = _harness(tmp_path / "harness.py", monkeypatch=monkeypatch)
    harness.write_text(
        harness.read_text(encoding="utf-8")
        .replace("'load_kind': 'hot'", "'load_kind': 'cold'")
        .replace("'stable_p95_ms': 100", "'stable_p95_ms': 3001"),
        encoding="utf-8",
    )
    inventory = _entry_inventory(tmp_path / "inventory.json", commit="c" * 40, tree="d" * 40)
    monkeypatch.setattr(
        runner,
        "_authenticode",
        lambda _path: {"status": "Valid", "thumbprint": "E" * 40},
    )

    result = runner.main(
        [
            "collect",
            "--kind",
            "current",
            "--contract",
            str(contract),
            "--fixture",
            str(fixture),
            "--entry-inventory",
            str(inventory),
            "--runtime-asset",
            str(asset),
            "--source-commit",
            "c" * 40,
            "--source-tree",
            "d" * 40,
            "--signer-thumbprint",
            "E" * 40,
            "--output",
            str(tmp_path / "runner.json"),
        ]
    )

    assert result == 1


def test_entry_operation_validation_uses_only_generated_required_ids() -> None:
    inventory = {
        "operations": [
            {
                "operation_id": "view:flow:enter",
                "scenario_id": "view.flow.structure",
            },
            {
                "operation_id": "inventory:static:button:stable",
                "scenario_id": "shell.actions",
            },
        ]
    }
    observed = [
        {
            "operation_id": "view:flow:enter",
            "scenario_id": "view.flow.structure",
            "status": "GREEN",
            "ui_entrypoint": "home.view.flow",
            "semantic_control_id": "view:flow:enter",
            "state": {"visible_record_ids": ["row-1"]},
        }
    ]

    validated, summary = runner.validate_entry_operations(
        observed,
        entry_inventory=inventory,
        contract={},
        kind="old",
        phase="behavior",
        expected_operation_ids={"view:flow:enter"},
    )

    assert [row["operation_id"] for row in validated] == ["view:flow:enter"]
    assert summary["expected_count"] == 1
    with pytest.raises(runner.EvidenceError, match="exactly match"):
        runner.validate_entry_operations(
            [],
            entry_inventory=inventory,
            contract={},
            kind="old",
            phase="behavior",
            expected_operation_ids={"view:flow:enter"},
        )
