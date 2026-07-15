from __future__ import annotations

import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from scripts import phase9_product_behavior_parity as gate


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=repo, text=True, encoding="utf-8").strip()


def _commit(repo: Path, message: str) -> tuple[str, str]:
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Product Gate",
            "-c",
            "user.email=product-gate@example.invalid",
            "commit",
            "-m",
            message,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return _git(repo, "rev-parse", "HEAD"), _git(repo, "rev-parse", "HEAD^{tree}")


@pytest.fixture
def history_repo(tmp_path: Path) -> tuple[Path, str, str, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "costflow" / "views").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "costflow" / "__init__.py").write_text('__version__ = "2.1.27"\n', encoding="utf-8")
    (repo / "costflow" / "views" / "surface.py").write_text(
        "from enum import Enum\n"
        "class ViewMode(str, Enum):\n"
        "    FLOW = 'flow'\n"
        "    COST_CODE = 'cost_code'\n"
        "def build_menu():\n"
        "    open_action = QAction('Open')\n"
        "    return open_action\n"
        "COLUMNS = [GridColumn('amount', 'Amount', 'finance', width=120)]\n"
        "EXPORT_COLUMNS = ('amount',)\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_surface.py").write_text(
        "def test_flow_filter_changes_visible_record_ids(): pass\n",
        encoding="utf-8",
    )
    old_commit, old_tree = _commit(repo, "old")

    (repo / "costflow" / "views" / "surface.py").write_text(
        "from enum import Enum\n"
        "class ViewMode(str, Enum):\n"
        "    FLOW = 'flow'\n"
        "    COST_CODE = 'cost_code'\n"
        "    PAYMENT = 'payment'\n"
        "def build_menu():\n"
        "    open_action = QAction('Open Cloud')\n"
        "    return open_action\n"
        "COLUMNS = [GridColumn('amount', 'Amount', 'finance', width=140)]\n"
        "EXPORT_COLUMNS = ('amount',)\n",
        encoding="utf-8",
    )
    current_commit, current_tree = _commit(repo, "current")
    return repo, old_commit, old_tree, current_commit, current_tree


def _mini_contract() -> dict:
    return {
        "schema": "costflow.product_behavior_parity.contract.v1",
        "expected_oracle_version": "2.1.27",
        "forbidden_oracle_versions": ["2.2.0", "2.2.1"],
        "inventory_categories": [
            "view_mode",
            "qaction",
            "table_schema",
            "export_definition",
            "ui_test",
        ],
        "required_views": ["flow"],
        "required_imports": ["source_speed_lark"],
        "runtime_scenarios": [
            {
                "id": "view.{view}.structure",
                "expand": "required_views",
                "required_state_paths": [
                    "columns",
                    "rows",
                    "spans",
                    "formats",
                ],
            },
            {
                "id": "view.{view}.filter_query_sort",
                "expand": "required_views",
                "required_state_paths": [
                    "operations.filter.visible_record_ids",
                    "operations.filter.visible_count",
                    "operations.filter.totals",
                    "operations.query.visible_record_ids",
                    "operations.sort.visible_record_ids",
                ],
            },
            {
                "id": "import.{import_type}.roundtrip",
                "expand": "required_imports",
                "required_state_paths": [
                    "preview",
                    "confirm",
                    "visible_record_ids",
                    "exported_record_ids",
                ],
            },
        ],
    }


def _confirmed_identity(repo: Path, old_commit: str, old_tree: str, asset: Path) -> dict:
    with zipfile.ZipFile(asset) as archive:
        embedded = archive.read("lib/app/CostFlow.exe")
    return {
        "schema": "costflow.product_behavior_oracle_identity.v1",
        "status": "CONFIRMED_BY_USER",
        "confirmation_ref": "user-decision-2.1.27-oracle-A",
        "version": "2.1.27",
        "commit": old_commit,
        "tree": old_tree,
        "tag": None,
        "tag_status": "ABSENT_CONFIRMED",
        "assets": [
            {
                "path": str(asset),
                "size": asset.stat().st_size,
                "sha256": hashlib.sha256(asset.read_bytes()).hexdigest(),
                "embedded_executable": {
                    "path": "lib/app/CostFlow.exe",
                    "size": len(embedded),
                    "sha256": hashlib.sha256(embedded).hexdigest(),
                },
                "signature": {
                    "status": "Valid",
                    "signer_thumbprint": "AA11",
                },
                "source_commit_binding": "UNBOUND",
                "usage": "AUXILIARY_ISOLATED_UI_ONLY",
            }
        ],
    }


def _scenario(scenario_id: str, state: dict) -> dict:
    return {
        "id": scenario_id,
        "status": "PASS",
        "execution": {
            "driver": "real_ui",
            "entrypoint": "fixture-main-window",
            "actions": ["fixture-action"],
            "observed_control_ids": ["fixture-control"],
        },
        "state": state,
    }


def _write_old_asset(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("lib/app/CostFlow.exe", b"signed-old-oracle")
    return path


def _write_fixture(path: Path, *, value: int = 1) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema": "costflow.product_behavior_fixture.v1",
                "fixture_id": "fixture-001",
                "seed": 222,
                "data": {"value": value},
            }
        ),
        encoding="utf-8",
    )
    return path


def _runner_evidence(
    commit: str,
    tree: str,
    *,
    fixture: Path,
    runtime_asset: Path,
    kind: str,
) -> dict:
    common_rows = [{"record_id": "row-1", "values": {"amount": "10.00"}}]
    evidence = {
        "schema": "costflow.product_behavior_runner.v1",
        "runner_kind": kind,
        "fixture": _fixture_descriptor(fixture),
        "harness": {"exit_code": 0, "structured_real_ui": True},
        "isolation": {
            "disposable_profile": True,
            "host_business_data_access": False,
            "fixture_reset": True,
        },
        "views": ["flow"],
        "imports": ["source_speed_lark"],
        "scenarios": [
            _scenario(
                "view.flow.structure",
                {
                    "columns": [
                        {
                            "id": "amount",
                            "title": "Amount",
                            "order": 0,
                            "visible": True,
                            "format": "currency",
                        }
                    ],
                    "rows": common_rows,
                    "spans": [],
                    "formats": {"amount": "currency"},
                    "screenshot": "supplement-only.png",
                },
            ),
            _scenario(
                "view.flow.filter_query_sort",
                {
                    "operations": {
                        "filter": {
                            "visible_record_ids": ["row-1"],
                            "visible_count": 1,
                            "totals": {"amount": "10.00"},
                        },
                        "query": {"visible_record_ids": ["row-1"]},
                        "sort": {"visible_record_ids": ["row-1"]},
                    }
                },
            ),
            _scenario(
                "import.source_speed_lark.roundtrip",
                {
                    "preview": {"rows": 1},
                    "confirm": {"revision": 7},
                    "visible_record_ids": ["row-1"],
                    "exported_record_ids": ["row-1"],
                },
            ),
        ],
    }
    if kind == "old":
        with zipfile.ZipFile(runtime_asset) as archive:
            executable = archive.read("lib/app/CostFlow.exe")
        evidence["oracle_source"] = {"commit": commit, "tree": tree}
        evidence["runtime_asset"] = {
            "source_commit_binding": "UNBOUND",
            "usage": "AUXILIARY_ISOLATED_UI_ONLY",
            "package": {
                "path": str(runtime_asset),
                "size": runtime_asset.stat().st_size,
                "sha256": hashlib.sha256(runtime_asset.read_bytes()).hexdigest(),
            },
            "executable": {
                "path": "lib/app/CostFlow.exe",
                "size": len(executable),
                "sha256": hashlib.sha256(executable).hexdigest(),
            },
        }
    else:
        evidence["binding"] = {"commit": commit, "tree": tree}
        evidence["runtime_asset"] = {
            "source_commit_binding": "BOUND",
            "usage": "FINAL_SIGNED_UI",
            "commit": commit,
            "tree": tree,
            "executable": {
                "path": str(runtime_asset),
                "size": runtime_asset.stat().st_size,
                "sha256": hashlib.sha256(runtime_asset.read_bytes()).hexdigest(),
            },
            "signature": {"status": "Valid", "thumbprint": "B" * 40},
        }
    return evidence


def test_gate_classifies_static_and_runtime_differences_fail_closed(
    history_repo: tuple[Path, str, str, str, str], tmp_path: Path
) -> None:
    repo, old_commit, old_tree, current_commit, current_tree = history_repo
    asset = tmp_path / "CostFlow-2.1.27.exe"
    _write_old_asset(asset)
    current_asset = tmp_path / "CostFlow-2.2.2.exe"
    current_asset.write_bytes(b"signed-current")
    fixture = _write_fixture(tmp_path / "fixture.json")
    old_evidence = _runner_evidence(
        old_commit, old_tree, fixture=fixture, runtime_asset=asset, kind="old"
    )
    current_evidence = _runner_evidence(
        current_commit,
        current_tree,
        fixture=fixture,
        runtime_asset=current_asset,
        kind="current",
    )
    current_evidence["scenarios"][0]["state"]["screenshot"] = "new.png"

    preview = gate.evaluate_product_behavior(
        repo=repo,
        old_ref=old_commit,
        current_ref=current_commit,
        oracle_identity=_confirmed_identity(repo, old_commit, old_tree, asset),
        old_evidence=old_evidence,
        current_evidence=current_evidence,
        decisions={"approved_changes": [], "known_bug_fixes": []},
        contract=_mini_contract(),
    )

    assert preview["ready"] is False
    assert preview["counts"]["MISSING_OR_DRIFTED"] >= 3
    assert any(
        item["category"] == "view_mode" and "payment" in item["id"]
        for item in preview["differences"]
    )
    # Screenshots are supplemental; changing only a screenshot is not a behavior drift.
    assert not any(item["id"] == "runtime:view.flow.structure" for item in preview["differences"])

    decisions = {
        "approved_changes": [
            {
                "pattern": "static:view_mode:*payment*",
                "reason": "Cloud plan adds the payment authority view",
                "user_instruction_ref": "cloud-plan-view-coverage",
            },
            {
                "pattern": "static:qaction:*build_menu*",
                "reason": "Public cloud action wording",
                "user_instruction_ref": "public-domain-cutover",
            },
        ],
        "known_bug_fixes": [
            {
                "pattern": "static:table_schema:*amount*",
                "reason": "Approved visible width correction",
                "user_instruction_ref": "known-ui-width-bug",
            }
        ],
    }
    classified = gate.evaluate_product_behavior(
        repo=repo,
        old_ref=old_commit,
        current_ref=current_commit,
        oracle_identity=_confirmed_identity(repo, old_commit, old_tree, asset),
        old_evidence=old_evidence,
        current_evidence=current_evidence,
        decisions=decisions,
        contract=_mini_contract(),
    )

    assert classified["counts"]["APPROVED_CHANGE"] >= 2
    assert classified["counts"]["KNOWN_BUG_FIXED"] >= 1
    assert classified["counts"]["MISSING_OR_DRIFTED"] == 0
    assert classified["ready"] is True


def test_gate_requires_structured_actual_operation_evidence(
    history_repo: tuple[Path, str, str, str, str], tmp_path: Path
) -> None:
    repo, old_commit, old_tree, current_commit, current_tree = history_repo
    asset = tmp_path / "CostFlow-2.1.27.exe"
    _write_old_asset(asset)
    current_asset = tmp_path / "CostFlow-2.2.2.exe"
    current_asset.write_bytes(b"signed-current")
    fixture = _write_fixture(tmp_path / "fixture.json")
    old_evidence = _runner_evidence(
        old_commit, old_tree, fixture=fixture, runtime_asset=asset, kind="old"
    )
    current_evidence = _runner_evidence(
        current_commit,
        current_tree,
        fixture=fixture,
        runtime_asset=current_asset,
        kind="current",
    )
    current_evidence["scenarios"][1]["state"]["operations"]["filter"].pop("visible_record_ids")

    report = gate.evaluate_product_behavior(
        repo=repo,
        old_ref=old_commit,
        current_ref=current_commit,
        oracle_identity=_confirmed_identity(repo, old_commit, old_tree, asset),
        old_evidence=old_evidence,
        current_evidence=current_evidence,
        decisions={
            "approved_changes": [
                {
                    "pattern": "static:*",
                    "reason": "fixture",
                    "user_instruction_ref": "fixture-approved-static",
                }
            ],
            "known_bug_fixes": [],
        },
        contract=_mini_contract(),
    )

    assert report["ready"] is False
    assert {
        "scenario": "view.flow.filter_query_sort",
        "missing_path": "operations.filter.visible_record_ids",
    } in report["runtime_evidence_errors"]


@pytest.mark.parametrize(
    ("status", "version"),
    [
        ("UNRESOLVED", "2.1.27"),
        ("CONFIRMED_BY_USER", "2.2.0"),
        ("CONFIRMED_BY_USER", "2.2.1"),
    ],
)
def test_gate_rejects_unconfirmed_or_migration_era_oracle(
    history_repo: tuple[Path, str, str, str, str],
    tmp_path: Path,
    status: str,
    version: str,
) -> None:
    repo, old_commit, old_tree, _current_commit, _current_tree = history_repo
    asset = tmp_path / "oracle.exe"
    _write_old_asset(asset)
    identity = _confirmed_identity(repo, old_commit, old_tree, asset)
    identity["status"] = status
    identity["version"] = version

    result = gate.validate_oracle_identity(
        repo=repo,
        old_ref=old_commit,
        identity=identity,
        contract=_mini_contract(),
    )

    assert result["valid"] is False
    assert result["errors"]


def test_write_report_is_canonical_and_cli_red_exit_is_one(
    history_repo: tuple[Path, str, str, str, str], tmp_path: Path
) -> None:
    repo, old_commit, old_tree, current_commit, current_tree = history_repo
    asset = tmp_path / "CostFlow-2.1.27.exe"
    _write_old_asset(asset)
    current_asset = tmp_path / "CostFlow-2.2.2.exe"
    current_asset.write_bytes(b"signed-current")
    fixture = _write_fixture(tmp_path / "fixture.json")
    paths = {}
    for name, payload in {
        "oracle": _confirmed_identity(repo, old_commit, old_tree, asset),
        "old": _runner_evidence(
            old_commit, old_tree, fixture=fixture, runtime_asset=asset, kind="old"
        ),
        "current": _runner_evidence(
            current_commit,
            current_tree,
            fixture=fixture,
            runtime_asset=current_asset,
            kind="current",
        ),
        "decisions": {"approved_changes": [], "known_bug_fixes": []},
        "contract": _mini_contract(),
    }.items():
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        paths[name] = path
    output = tmp_path / "report.json"

    exit_code = gate.main(
        [
            "evaluate",
            "--repo",
            str(repo),
            "--old-ref",
            old_commit,
            "--current-ref",
            current_commit,
            "--oracle-identity",
            str(paths["oracle"]),
            "--old-evidence",
            str(paths["old"]),
            "--current-evidence",
            str(paths["current"]),
            "--decisions",
            str(paths["decisions"]),
            "--contract",
            str(paths["contract"]),
            "--output",
            str(output),
        ]
    )

    assert exit_code == 1
    raw = output.read_text(encoding="utf-8")
    assert raw.endswith("\n")
    assert json.loads(raw)["ready"] is False


def _fixture_descriptor(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return {
        "schema": "costflow.product_behavior_fixture.v1",
        "fixture_id": payload["fixture_id"],
        "path": str(path),
        "size": path.stat().st_size,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def test_gate_keeps_old_runtime_asset_unbound_and_requires_complete_old_state(
    history_repo: tuple[Path, str, str, str, str], tmp_path: Path
) -> None:
    repo, old_commit, old_tree, current_commit, current_tree = history_repo
    old_asset = tmp_path / "CostFlow-2.1.27-full.nupkg"
    _write_old_asset(old_asset)
    current_asset = tmp_path / "CostFlow-2.2.2.exe"
    current_asset.write_bytes(b"signed-current")
    fixture = _write_fixture(tmp_path / "fixture.json")
    identity = _confirmed_identity(repo, old_commit, old_tree, old_asset)

    old_evidence = _runner_evidence(
        old_commit, old_tree, fixture=fixture, runtime_asset=old_asset, kind="old"
    )
    old_evidence["scenarios"][0]["state"].pop("columns")
    current_evidence = _runner_evidence(
        current_commit,
        current_tree,
        fixture=fixture,
        runtime_asset=current_asset,
        kind="current",
    )

    report = gate.evaluate_product_behavior(
        repo=repo,
        old_ref=old_commit,
        current_ref=current_commit,
        oracle_identity=identity,
        old_evidence=old_evidence,
        current_evidence=current_evidence,
        decisions={"approved_changes": [], "known_bug_fixes": []},
        contract=_mini_contract(),
    )

    assert report["ready"] is False
    assert {
        "scenario": "view.flow.structure",
        "missing_path": "columns",
    } in report["runtime_evidence_errors"]
    assert not any(error["missing_path"] == "binding.commit" for error in report["runtime_evidence_errors"])

    old_evidence["binding"] = {"commit": old_commit, "tree": old_tree}
    forged = gate.evaluate_product_behavior(
        repo=repo,
        old_ref=old_commit,
        current_ref=current_commit,
        oracle_identity=identity,
        old_evidence=old_evidence,
        current_evidence=current_evidence,
        decisions={"approved_changes": [], "known_bug_fixes": []},
        contract=_mini_contract(),
    )
    assert {
        "scenario": "<runtime_asset>",
        "missing_path": "binding.forbidden_for_unbound_runtime",
    } in forged["runtime_evidence_errors"]


def test_release_contract_expands_to_exactly_74_structured_scenarios() -> None:
    contract = json.loads(
        (Path(__file__).parents[1] / "scripts" / "product_behavior_parity_contract_v1.json").read_text(
            encoding="utf-8"
        )
    )

    expanded = gate._expanded_scenarios(contract)

    assert len(expanded) == 74
    assert len({scenario["id"] for scenario in expanded}) == 74
    assert all(scenario["required_state_paths"] for scenario in expanded)


def test_gate_rejects_different_fixture_bytes_between_runners(
    history_repo: tuple[Path, str, str, str, str], tmp_path: Path
) -> None:
    repo, old_commit, old_tree, current_commit, current_tree = history_repo
    old_asset = tmp_path / "old.nupkg"
    _write_old_asset(old_asset)
    current_asset = tmp_path / "current.exe"
    current_asset.write_bytes(b"current")
    old_fixture = _write_fixture(tmp_path / "old-fixture.json", value=1)
    current_fixture = _write_fixture(tmp_path / "current-fixture.json", value=2)
    identity = _confirmed_identity(repo, old_commit, old_tree, old_asset)

    old_evidence = _runner_evidence(
        old_commit,
        old_tree,
        fixture=old_fixture,
        runtime_asset=old_asset,
        kind="old",
    )
    current_evidence = _runner_evidence(
        current_commit,
        current_tree,
        fixture=current_fixture,
        runtime_asset=current_asset,
        kind="current",
    )

    report = gate.evaluate_product_behavior(
        repo=repo,
        old_ref=old_commit,
        current_ref=current_commit,
        oracle_identity=identity,
        old_evidence=old_evidence,
        current_evidence=current_evidence,
        decisions={"approved_changes": [], "known_bug_fixes": []},
        contract=_mini_contract(),
    )

    assert report["ready"] is False
    assert {
        "scenario": "<fixture>",
        "missing_path": "same_fixture.sha256",
    } in report["runtime_evidence_errors"]
