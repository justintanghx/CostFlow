from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

from scripts import phase9_product_behavior_runner as runner


def _contract(path: Path) -> Path:
    payload = {
        "schema": "costflow.product_behavior_parity.contract.v1",
        "required_views": ["flow"],
        "required_imports": [],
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


def _harness(path: Path, *, omit_rows: bool = False) -> Path:
    state = {"columns": [{"id": "amount"}], "rows": [{"record_id": "row-1"}]}
    if omit_rows:
        state.pop("rows")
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
    harness = _harness(tmp_path / "harness.py")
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


def test_collector_fails_closed_when_harness_omits_required_structured_state(
    tmp_path: Path, monkeypatch
) -> None:
    contract = _contract(tmp_path / "contract.json")
    fixture = _fixture(tmp_path / "fixture.json")
    asset = tmp_path / "CostFlow-2.2.2.exe"
    asset.write_bytes(b"signed-current")
    harness = _harness(tmp_path / "harness.py", omit_rows=True)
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
