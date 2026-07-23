from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from scripts import phase9_product_behavior_runner as runner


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


def _fixture(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema": "costflow.product_behavior_fixture.v1",
                "fixture_id": "fixture-001",
                "seed": 222,
                "data": {"records": [{"record_id": "row-1", "amount": "10.00"}]},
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
        "canonical_snapshot_sha256": str(
            descriptors["canonical_snapshot"]["sha256"]
        ),
        "fixture_manifest_sha256": str(descriptors["fixture_manifest"]["sha256"]),
        "runtime_manifest_sha256": str(descriptors["runtime_manifest"]["sha256"]),
        "oracle_profile_hash": "e" * 64,
        "database_fingerprint": "f" * 64,
    }
    scenario = root / "business-scenario.json"
    scenario.write_text(
        json.dumps(
            {
                "release_identity": identity,
                "producer_inputs": {
                    **descriptors,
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
    return scenario, gate, identity


def _nested_keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return {
            *(str(key) for key in value),
            *(
                nested
                for child in value.values()
                for nested in _nested_keys(child)
            ),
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
    performance_field = f", 'measurements': {measurements!r}" if include_performance else ""
    driver_sha = (
        "'0' * 64"
        if corrupt_driver_sha
        else "hashlib.sha256(driver_path.read_bytes()).hexdigest()"
    )
    code = f"""
import hashlib, json, os
from pathlib import Path
fixture = Path(os.environ['COSTFLOW_PRODUCT_BEHAVIOR_FIXTURE'])
output = Path(os.environ['COSTFLOW_PRODUCT_BEHAVIOR_RAW_OUTPUT'])
driver_path = Path(__file__).resolve()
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
  'scenarios': [{{
    'id': 'view.flow.structure', 'status': 'PASS',
    'execution': {{'driver': 'real_ui', 'entrypoint': 'main_window',
                  'actions': ['open-view'], 'observed_control_ids': ['grid']}},
    'state': {state!r}
  }}]
}}
output.write_text(json.dumps(payload), encoding='utf-8')
"""
    path.write_text(code, encoding="utf-8")
    monkeypatch.setattr(runner, "_real_ui_driver_path", lambda: path.resolve())
    monkeypatch.setattr(
        runner,
        "_fixed_real_ui_command",
        lambda _args, _raw_path: [sys.executable, str(path.resolve())],
    )
    return path


@pytest.fixture(autouse=True)
def _bind_checkout_to_test_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        runner,
        "_checkout_binding",
        lambda _root: {"commit": "c" * 40, "tree": "d" * 40},
    )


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
    assert (
        failure["execution_failure"]["child_output"]["schema"]
        == runner.OBSERVATIONS_SCHEMA
    )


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
        "slowest_top_n": [{"operation_id": "view:flow:enter", "stable_ms": 100.0}],
        "performance_target": "2.2.2_exact_h",
        "oracle_performance_usage": "REFERENCE_ONLY_NOT_MEASURED",
    }


def test_collector_emits_independent_candidate_behavior_without_signed_or_performance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    contract = _contract(tmp_path / "contract.json")
    fixture = _fixture(tmp_path / "fixture.json")
    asset = tmp_path / "CostFlow.py"
    asset.write_text("# exact source candidate\n", encoding="utf-8")
    _harness(
        tmp_path / "harness.py",
        monkeypatch=monkeypatch,
        include_performance=False,
    )
    inventory = _entry_inventory(tmp_path / "inventory.json", commit="c" * 40, tree="d" * 40)
    scenario, gate, identity = _formal_business_evidence(
        tmp_path,
        commit="c" * 40,
        tree="d" * 40,
    )
    output = tmp_path / "runner.json"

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
    assert payload["business_evidence"]["scenario"]["sha256"] == hashlib.sha256(
        scenario.read_bytes()
    ).hexdigest()
    assert payload["business_evidence"]["gate"]["sha256"] == hashlib.sha256(
        gate.read_bytes()
    ).hexdigest()
    assert payload["entry_operation_summary"] == {
        "expected_count": 1,
        "observed_count": 1,
        "green_count": 1,
        "red_count": 0,
        "coverage_percent": 100,
    }
    keys = _nested_keys(payload)
    assert "signature" not in keys
    assert "runtime_asset" not in keys
    assert "measurements" not in keys
    assert "performance_contract" not in keys
    assert "performance_target" not in keys
    assert "oracle_performance_usage" not in keys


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
    assert payload["business_evidence"]["scenario"]["sha256"] == hashlib.sha256(
        scenario.read_bytes()
    ).hexdigest()
    assert payload["business_evidence"]["gate"]["sha256"] == hashlib.sha256(
        gate.read_bytes()
    ).hexdigest()
    assert payload["performance_contract_sha256"] == hashlib.sha256(
        json.dumps(
            payload["performance_contract"],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    assert len(payload["entry_operations"]) == 1
    measurements = payload["entry_operations"][0]["measurements"]
    assert len(measurements) == 4
    assert {
        (row["dataset"], row["network"])
        for row in measurements
    } == {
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
