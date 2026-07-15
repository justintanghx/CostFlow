from __future__ import annotations

import hashlib
import json
import sys
import zipfile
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


def _harness(
    path: Path,
    *,
    include_performance: bool = True,
    omit_rows: bool = False,
    omit_dimension: bool = False,
) -> Path:
    state = {"columns": [{"id": "amount"}], "rows": [{"record_id": "row-1"}]}
    if omit_rows:
        state.pop("rows")
    measurements = _measurements()
    if omit_dimension:
        measurements.pop()
    performance_field = f", 'measurements': {measurements!r}" if include_performance else ""
    code = f"""
import json, os
from pathlib import Path
fixture = Path(os.environ['COSTFLOW_PRODUCT_BEHAVIOR_FIXTURE'])
output = Path(os.environ['COSTFLOW_PRODUCT_BEHAVIOR_RAW_OUTPUT'])
payload = {{
  'schema': 'costflow.product_behavior_observations.v1',
  'fixture_sha256': os.environ['COSTFLOW_PRODUCT_BEHAVIOR_FIXTURE_SHA256'],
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
    return path


def test_collector_executes_harness_and_binds_fixture_and_unbound_old_asset(tmp_path: Path) -> None:
    contract = _contract(tmp_path / "contract.json")
    fixture = _fixture(tmp_path / "fixture.json")
    asset = tmp_path / "CostFlow-2.1.27-full.nupkg"
    embedded = b"signed-old-executable"
    with zipfile.ZipFile(asset, "w") as archive:
        archive.writestr("lib/app/CostFlow.exe", embedded)
    identity = tmp_path / "oracle.json"
    identity.write_text(
        json.dumps(
            {
                "commit": "a" * 40,
                "tree": "b" * 40,
                "assets": [
                    {
                        "path": str(asset),
                        "size": asset.stat().st_size,
                        "sha256": hashlib.sha256(asset.read_bytes()).hexdigest(),
                        "source_commit_binding": "UNBOUND",
                        "usage": "AUXILIARY_ISOLATED_UI_ONLY",
                        "embedded_executable": {
                            "path": "lib/app/CostFlow.exe",
                            "size": len(embedded),
                            "sha256": hashlib.sha256(embedded).hexdigest(),
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    harness = _harness(tmp_path / "harness.py", include_performance=False)
    inventory = _entry_inventory(tmp_path / "inventory.json", commit="a" * 40, tree="b" * 40)
    output = tmp_path / "runner.json"

    result = runner.main(
        [
            "collect",
            "--kind",
            "old",
            "--contract",
            str(contract),
            "--fixture",
            str(fixture),
            "--entry-inventory",
            str(inventory),
            "--runtime-asset",
            str(asset),
            "--oracle-identity",
            str(identity),
            "--harness-command-json",
            json.dumps([sys.executable, str(harness)]),
            "--output",
            str(output),
        ]
    )

    assert result == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["oracle_source"] == {"commit": "a" * 40, "tree": "b" * 40}
    assert payload["runtime_asset"]["source_commit_binding"] == "UNBOUND"
    assert payload["runtime_asset"]["usage"] == "AUXILIARY_ISOLATED_UI_ONLY"
    assert payload["fixture"]["sha256"] == hashlib.sha256(fixture.read_bytes()).hexdigest()
    assert payload["scenarios"][0]["execution"]["driver"] == "real_ui"
    assert payload["entry_operation_summary"]["performance_target"] == (
        "REFERENCE_ONLY_NOT_MEASURED"
    )
    assert payload["entry_operation_summary"]["oracle_performance_usage"] == (
        "REFERENCE_ONLY_NOT_MEASURED"
    )
    assert payload["entry_operation_summary"]["slowest_top_n"] == []


def test_collector_fails_closed_when_harness_omits_required_structured_state(
    tmp_path: Path, monkeypatch
) -> None:
    contract = _contract(tmp_path / "contract.json")
    fixture = _fixture(tmp_path / "fixture.json")
    asset = tmp_path / "CostFlow-2.2.2.exe"
    asset.write_bytes(b"signed-current")
    harness = _harness(tmp_path / "harness.py", omit_rows=True)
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
            "--harness-command-json",
            json.dumps([sys.executable, str(harness)]),
            "--output",
            str(tmp_path / "runner.json"),
        ]
    )

    assert result == 1
    assert not (tmp_path / "runner.json").exists()


def test_collector_binds_final_signed_current_executable(tmp_path: Path, monkeypatch) -> None:
    contract = _contract(tmp_path / "contract.json")
    fixture = _fixture(tmp_path / "fixture.json")
    asset = tmp_path / "CostFlow-2.2.2.exe"
    asset.write_bytes(b"signed-current")
    harness = _harness(tmp_path / "harness.py")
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
            "--harness-command-json",
            json.dumps([sys.executable, str(harness)]),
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


def test_collector_accepts_prefreeze_current_behavior_without_performance(
    tmp_path: Path,
) -> None:
    contract = _contract(tmp_path / "contract.json")
    fixture = _fixture(tmp_path / "fixture.json")
    asset = tmp_path / "CostFlow.py"
    asset.write_text("# exact source candidate\n", encoding="utf-8")
    harness = _harness(tmp_path / "harness.py", include_performance=False)
    inventory = _entry_inventory(tmp_path / "inventory.json", commit="c" * 40, tree="d" * 40)
    output = tmp_path / "runner.json"

    result = runner.main(
        [
            "collect",
            "--kind",
            "current",
            "--phase",
            "behavior",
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
            "--harness-command-json",
            json.dumps([sys.executable, str(harness)]),
            "--output",
            str(output),
        ]
    )

    assert result == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["runner_phase"] == "behavior"
    assert payload["runtime_asset"]["usage"] == "SOURCE_CANDIDATE_REAL_UI"
    assert payload["entry_operation_summary"]["performance_target"] == "PENDING_FINAL_H"
    assert payload["entry_operation_summary"]["slowest_top_n"] == []


def test_collector_rejects_performance_fields_during_prefreeze_behavior(
    tmp_path: Path,
) -> None:
    contract = _contract(tmp_path / "contract.json")
    fixture = _fixture(tmp_path / "fixture.json")
    asset = tmp_path / "CostFlow.py"
    asset.write_text("# exact source candidate\n", encoding="utf-8")
    harness = _harness(tmp_path / "harness.py", include_performance=True)
    inventory = _entry_inventory(tmp_path / "inventory.json", commit="c" * 40, tree="d" * 40)

    result = runner.main(
        [
            "collect",
            "--kind",
            "current",
            "--phase",
            "behavior",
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
            "--harness-command-json",
            json.dumps([sys.executable, str(harness)]),
            "--output",
            str(tmp_path / "runner.json"),
        ]
    )

    assert result == 1


def test_collector_fails_closed_when_one_performance_dimension_is_missing(
    tmp_path: Path, monkeypatch
) -> None:
    contract = _contract(tmp_path / "contract.json")
    fixture = _fixture(tmp_path / "fixture.json")
    asset = tmp_path / "CostFlow-2.2.2.exe"
    asset.write_bytes(b"signed-current")
    harness = _harness(tmp_path / "harness.py", omit_dimension=True)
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
            "--harness-command-json",
            json.dumps([sys.executable, str(harness)]),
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
    harness = _harness(tmp_path / "harness.py")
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
            "--harness-command-json",
            json.dumps([sys.executable, str(harness)]),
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
