from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from scripts import phase9_product_behavior_parity as gate
from scripts import phase9_product_behavior_real_ui as real_ui
from scripts import phase9_product_behavior_runner as product_runner
from scripts.product_behavior_runtime_required import canonical_sha256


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
    (repo / "costflow" / "__init__.py").write_text('__version__ = "2.2.0"\n', encoding="utf-8")
    (repo / "costflow" / "views" / "unchanged.py").write_text(
        "def build_unchanged():\n"
        "    stable_button = QPushButton('Stable')\n"
        "    return stable_button\n",
        encoding="utf-8",
    )
    (repo / "costflow" / "views" / "surface.py").write_text(
        "from enum import Enum\n"
        "class ViewMode(str, Enum):\n"
        "    FLOW = 'flow'\n"
        "    COST_CODE = 'cost_code'\n"
        "def build_menu():\n"
        "    open_action = QAction('Open')\n"
        "    open_action.setProperty('costflow_action_id', 'shell.open')\n"
        "    run_button = QPushButton('Run')\n"
        "    tabs.addTab(widget, 'Details')\n"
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
        "    open_action.setProperty('costflow_action_id', 'shell.open')\n"
        "    run_button = QPushButton('Run')\n"
        "    tabs.addTab(widget, 'Details')\n"
        "    return open_action\n"
        "COLUMNS = [GridColumn('amount', 'Amount', 'finance', width=140)]\n"
        "EXPORT_COLUMNS = ('amount', 'vendor')\n",
        encoding="utf-8",
    )
    current_commit, current_tree = _commit(repo, "current")
    return repo, old_commit, old_tree, current_commit, current_tree


def _mini_contract(repo: Path | None = None, ref: str | None = None) -> dict:
    if repo is not None and ref is not None:
        baseline_commit = _git(repo, "rev-parse", f"{ref}^{{commit}}")
        baseline_tree = _git(repo, "rev-parse", f"{baseline_commit}^{{tree}}")
        baseline_tag = None
    else:
        baseline_commit = "265c93fef12035a72bce302b5893c74e7985a879"
        baseline_tree = "bf7be04e6233a6638cdacbd2206dafef0a1e9759"
        baseline_tag = "v2.2.0-phase9"
    return {
        "schema": "costflow.product_behavior_parity.contract.v1",
        "feature_baseline": {
            "role": "PRODUCT_FEATURE_BASELINE",
            "evidence_mode": "STATIC_REFERENCE_ONLY",
            "version": "2.2.0",
            "tag": baseline_tag,
            "commit": baseline_commit,
            "tree": baseline_tree,
        },
        "recognition_provenance": {
            "role": "RECOGNITION_ONLY",
            "version": "2.1.27",
            "commit": "08a6e0c0662752ee8797a8a0af288ae02d3932a2",
            "tree": "4edf410f21026441a88e772648a331e3187629db",
            "rule_ids": [
                "recognition.project",
                "recognition.vendor",
                "recognition.cost_code",
            ],
            "cost_code_scope": "includes_final_automatic_contract_alignment",
            "reference_evidence": {
                "role": "RECOGNITION_ONLY",
                "file_name": "old-reference-observations-r2.json",
                "sha256": ("EB534309F72E65D6AD203A62BAABAE5FB8E7467FA979913D0D3BA75BBC2B5627"),
            },
        },
        "forbidden_product_feature_baseline_versions": ["2.1.27", "2.2.1"],
        "inventory_categories": [
            "view_mode",
            "qaction",
            "button",
            "subtab",
            "table_schema",
            "export_definition",
            "ui_test",
        ],
        "required_views": ["flow"],
        "required_imports": ["source_speed_lark", "off_process_cost"],
        "entry_operation_templates": ["enter", "filter"],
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
            {"id": "shell.actions", "required_state_paths": ["menus"]},
        ],
    }


def _confirmed_identity(repo: Path, old_commit: str, old_tree: str, asset: Path) -> dict:
    with zipfile.ZipFile(asset) as archive:
        embedded = archive.read("lib/app/CostFlow.exe")
    return {
        "schema": "costflow.product_behavior_oracle_identity.v1",
        "status": "CONFIRMED_BY_USER",
        "confirmation_ref": "user-decision-2.2.0-feature-baseline",
        "role": "PRODUCT_FEATURE_BASELINE",
        "evidence_mode": "STATIC_REFERENCE_ONLY",
        "version": "2.2.0",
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


def _write_runtime_manifest_inputs(
    tmp_path: Path,
    *,
    repo: Path,
    old_commit: str,
    current_commit: str,
    contract: dict,
) -> tuple[Path, Path, Path, Path]:
    old_inventory = gate.build_entry_inventory(repo=repo, ref=old_commit, contract=contract)
    current_inventory = gate.build_entry_inventory(repo=repo, ref=current_commit, contract=contract)
    old_path = tmp_path / "old-entry-inventory.json"
    current_path = tmp_path / "current-entry-inventory.json"
    decisions_path = tmp_path / "decisions.json"
    evidence_map_path = tmp_path / "evidence-map.json"
    old_path.write_text(json.dumps(old_inventory), encoding="utf-8")
    current_path.write_text(json.dumps(current_inventory), encoding="utf-8")
    decisions_path.write_text(
        json.dumps({"approved_changes": [], "known_bug_fixes": []}), encoding="utf-8"
    )
    evidence_map_path.write_text(
        json.dumps(
            {
                "schema": "costflow.existing_ui_evidence_map.v1",
                "binding": current_inventory["binding"],
                "evidence_nodes": {
                    "E01": {
                        "terminal_product_evidence": False,
                        "node": "tests/test_surface.py::test_flow_filter_changes_visible_record_ids",
                    }
                },
                "summary": {"expanded_scenarios_with_terminal_product_evidence": 0},
            }
        ),
        encoding="utf-8",
    )
    return old_path, current_path, decisions_path, evidence_map_path


def _load_entry_inventory(evidence: dict) -> dict:
    return json.loads(Path(evidence["entry_inventory"]["path"]).read_text(encoding="utf-8"))


def test_runtime_required_manifest_keeps_v2_2_0_inventory_reference_only(
    history_repo: tuple[Path, str, str, str, str], tmp_path: Path
) -> None:
    repo, old_commit, _old_tree, current_commit, _current_tree = history_repo
    contract = _mini_contract(repo, old_commit)
    old_path, current_path, decisions_path, evidence_map_path = _write_runtime_manifest_inputs(
        tmp_path,
        repo=repo,
        old_commit=old_commit,
        current_commit=current_commit,
        contract=contract,
    )

    manifest = gate.build_runtime_required_manifest(
        repo=repo,
        old_ref=old_commit,
        current_ref=current_commit,
        contract=contract,
        old_entry_inventory_path=old_path,
        current_entry_inventory_path=current_path,
        decisions_path=decisions_path,
        evidence_map_path=evidence_map_path,
    )

    assert manifest["ready"] is True
    assert manifest["runtime_required"]["old"] == {
        "operation_ids": [],
        "scenario_ids": [],
    }
    assert "view:flow:enter" in manifest["runtime_required"]["current"]["operation_ids"]
    assert "view.flow.structure" in manifest["runtime_required"]["current"]["scenario_ids"]
    skipped = {row["identity"] for row in manifest["satisfied_without_runtime"]}
    assert any(":stable:" in identity for identity in skipped)
    current_required = set(manifest["runtime_required"]["current"]["operation_ids"])
    assert all(f"inventory:{identity}" not in current_required for identity in skipped)


def _formal_business_binding(
    root: Path,
    *,
    commit: str,
    tree: str,
    identity_extra: dict[str, object] | None = None,
    gate_repeats_identity: bool = True,
) -> tuple[dict[str, str], dict[str, object]]:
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
    identity.update(identity_extra or {})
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
    business_gate = root / "business-gate.json"
    business_gate.write_text(
        json.dumps(
            {
                "gate": "BUSINESS_SEMANTIC_PARITY_GATE",
                "ready": True,
                **({"release_identity": identity} if gate_repeats_identity else {}),
            }
        ),
        encoding="utf-8",
    )
    actual_identity, evidence = product_runner.bind_formal_business_evidence(
        scenario,
        business_gate,
        expected_source={"commit": commit, "tree": tree},
    )
    return actual_identity, evidence


def test_product_runner_formal_business_binding_accepts_additive_row_count(
    tmp_path: Path,
) -> None:
    commit = "a" * 40
    tree = "b" * 40

    identity, evidence = _formal_business_binding(
        tmp_path,
        commit=commit,
        tree=tree,
        identity_extra={"canonical_snapshot_row_count": 30685},
        gate_repeats_identity=False,
    )

    assert identity["commit"] == commit
    assert identity["tree"] == tree
    assert "canonical_snapshot_row_count" not in identity
    assert set(evidence) == {"scenario", "gate", "producer_inputs"}


def test_runtime_required_manifest_rejects_shrinking_and_forged_evidence_hash(
    history_repo: tuple[Path, str, str, str, str], tmp_path: Path
) -> None:
    repo, old_commit, _old_tree, current_commit, _current_tree = history_repo
    contract = _mini_contract(repo, old_commit)
    old_path, current_path, decisions_path, evidence_map_path = _write_runtime_manifest_inputs(
        tmp_path,
        repo=repo,
        old_commit=old_commit,
        current_commit=current_commit,
        contract=contract,
    )
    manifest = gate.build_runtime_required_manifest(
        repo=repo,
        old_ref=old_commit,
        current_ref=current_commit,
        contract=contract,
        old_entry_inventory_path=old_path,
        current_entry_inventory_path=current_path,
        decisions_path=decisions_path,
        evidence_map_path=evidence_map_path,
    )
    shrunk = json.loads(json.dumps(manifest))
    shrunk["runtime_required"]["current"]["operation_ids"].pop()
    unsigned = dict(shrunk)
    unsigned.pop("content_fingerprint")
    shrunk["content_fingerprint"] = canonical_sha256(unsigned)

    with pytest.raises(ValueError, match="does not match generated runtime gaps"):
        gate.validate_runtime_required_manifest(
            manifest=shrunk,
            repo=repo,
            old_ref=old_commit,
            current_ref=current_commit,
            contract=contract,
            old_entry_inventory_path=old_path,
            current_entry_inventory_path=current_path,
            decisions_path=decisions_path,
            evidence_map_path=evidence_map_path,
        )
    forged = json.loads(json.dumps(manifest))
    forged["inputs"]["evidence_map"]["sha256"] = "0" * 64
    unsigned = dict(forged)
    unsigned.pop("content_fingerprint")
    forged["content_fingerprint"] = canonical_sha256(unsigned)
    with pytest.raises(ValueError, match="does not match generated runtime gaps"):
        gate.validate_runtime_required_manifest(
            manifest=forged,
            repo=repo,
            old_ref=old_commit,
            current_ref=current_commit,
            contract=contract,
            old_entry_inventory_path=old_path,
            current_entry_inventory_path=current_path,
            decisions_path=decisions_path,
            evidence_map_path=evidence_map_path,
        )


def test_runtime_required_gap_missing_from_runner_stays_unresolved(
    history_repo: tuple[Path, str, str, str, str], tmp_path: Path
) -> None:
    repo, old_commit, old_tree, current_commit, current_tree = history_repo
    contract = _mini_contract(repo, old_commit)
    old_asset = _write_old_asset(tmp_path / "CostFlow-2.1.27-full.nupkg")
    current_asset = tmp_path / "CostFlow-2.2.2.exe"
    current_asset.write_bytes(b"signed-current")
    fixture = _write_fixture(tmp_path / "fixture.json")
    old_evidence = _runner_evidence(
        old_commit,
        old_tree,
        fixture=fixture,
        runtime_asset=old_asset,
        kind="old",
        repo=repo,
        contract=contract,
    )
    current_evidence = _runner_evidence(
        current_commit,
        current_tree,
        fixture=fixture,
        runtime_asset=current_asset,
        kind="current",
        repo=repo,
        contract=contract,
    )
    decisions_path = tmp_path / "decisions.json"
    decisions = {"approved_changes": [], "known_bug_fixes": []}
    decisions_path.write_text(json.dumps(decisions), encoding="utf-8")
    evidence_map_path = tmp_path / "evidence-map.json"
    evidence_map_path.write_text(
        json.dumps(
            {
                "schema": "costflow.existing_ui_evidence_map.v1",
                "binding": {"commit": current_commit, "tree": current_tree},
                "evidence_nodes": {},
            }
        ),
        encoding="utf-8",
    )
    manifest = gate.build_runtime_required_manifest(
        repo=repo,
        old_ref=old_commit,
        current_ref=current_commit,
        contract=contract,
        old_entry_inventory_path=Path(old_evidence["entry_inventory"]["path"]),
        current_entry_inventory_path=Path(current_evidence["entry_inventory"]["path"]),
        decisions_path=decisions_path,
        evidence_map_path=evidence_map_path,
    )
    manifest_path = tmp_path / "runtime-required.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    manifest_descriptor = {
        "path": str(manifest_path.resolve()),
        "size": manifest_path.stat().st_size,
        "sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
    }
    for kind, evidence in (("old", old_evidence), ("current", current_evidence)):
        required = set(manifest["runtime_required"][kind]["operation_ids"])
        evidence["entry_operations"] = [
            row for row in evidence["entry_operations"] if row["operation_id"] in required
        ]
        _validated, summary = gate.validate_entry_operations(
            evidence["entry_operations"],
            entry_inventory=_load_entry_inventory(evidence),
            contract=contract,
            kind=kind,
            phase="behavior" if kind == "old" else "terminal",
            expected_operation_ids=required,
        )
        evidence["entry_operation_summary"] = summary
        evidence["runtime_required_manifest"] = manifest_descriptor
    current_evidence["entry_operations"].pop()

    report = gate.evaluate_product_behavior(
        repo=repo,
        old_ref=old_commit,
        current_ref=current_commit,
        oracle_identity=_confirmed_identity(repo, old_commit, old_tree, old_asset),
        old_evidence=old_evidence,
        current_evidence=current_evidence,
        decisions=decisions,
        contract=contract,
        runtime_required_manifest=manifest,
        runtime_required_manifest_path=manifest_path,
    )

    assert report["behavior_ready"] is False
    assert report["counts"]["UNRESOLVED"] > 0


def test_obsolete_local_architecture_requires_an_explicit_user_decision() -> None:
    identity = "static:service:costflow/services/sync_engine.py:SyncEngine"
    decisions = {
        "obsolete_local_architecture": [
            {
                "pattern": "static:service:*sync_engine.py:*",
                "reason": "2.2.2 retires local shared-business synchronization",
                "user_instruction_ref": "full-cloud-zero-local-authority",
            }
        ]
    }

    status, decision = gate._decision_for(identity, decisions)

    assert status == "OBSOLETE_LOCAL_ARCHITECTURE"
    assert decision is not None
    assert gate._decision_for(identity, {}) == ("MISSING_OR_DRIFTED", None)


def test_shipped_product_oracle_identity_uses_approved_v2_2_0_feature_baseline() -> None:
    repo = Path(__file__).parents[1]
    contract = json.loads(
        (repo / "scripts" / "product_behavior_parity_contract_v1.json").read_text(encoding="utf-8")
    )
    identity_path = repo / "scripts" / "product_behavior_oracle_2_2_0.json"
    identity = json.loads(identity_path.read_text(encoding="utf-8"))

    validation = gate.validate_oracle_identity(
        repo=repo,
        old_ref=contract["feature_baseline"]["commit"],
        identity=identity,
        contract=contract,
    )

    assert validation["valid"] is True, validation["errors"]
    assert validation["binding"] == {
        "role": "PRODUCT_FEATURE_BASELINE",
        "evidence_mode": "STATIC_REFERENCE_ONLY",
        "version": "2.2.0",
        "commit": "265c93fef12035a72bce302b5893c74e7985a879",
        "tree": "bf7be04e6233a6638cdacbd2206dafef0a1e9759",
        "tag": "v2.2.0-phase9",
    }
    superseded = json.loads(
        (repo / "scripts" / "product_behavior_oracle_2_1_27.json").read_text(encoding="utf-8")
    )
    assert superseded == {
        "schema": "costflow.product_behavior_oracle_alias.v1",
        "status": "SUPERSEDED",
        "role": "RECOGNITION_ONLY",
        "version": "2.1.27",
        "replacement": "scripts/product_behavior_oracle_2_2_0.json",
        "reason": (
            "2.2.0 is the approved PRODUCT feature baseline; "
            "2.1.27 remains recognition-only provenance"
        ),
    }


def test_static_inventory_uses_stable_control_id_across_module_relocation(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "stable-control-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "costflow").mkdir()
    (repo / "tests").mkdir()
    (repo / "tests" / "test_placeholder.py").write_text(
        "def test_placeholder(): pass\n", encoding="utf-8"
    )
    old_file = repo / "costflow" / "old_window.py"
    old_file.write_text(
        "def build():\n"
        "    button = QPushButton('Run')\n"
        "    button.setProperty('costflow_action_id', 'jobs.run')\n"
        "    return button\n",
        encoding="utf-8",
    )
    old_commit, _old_tree = _commit(repo, "old-control-location")
    old_file.unlink()
    new_file = repo / "costflow" / "controllers" / "jobs.py"
    new_file.parent.mkdir()
    new_file.write_text(
        "class JobController:\n"
        "    def build(self):\n"
        "        action = QPushButton('Run job')\n"
        "        action.setProperty('costflow_action_id', 'jobs.run')\n"
        "        return action\n",
        encoding="utf-8",
    )
    current_commit, _current_tree = _commit(repo, "new-control-location")
    contract = {"inventory_categories": ["button"]}

    old = gate.collect_static_inventory(repo=repo, ref=old_commit, contract=contract)
    current = gate.collect_static_inventory(repo=repo, ref=current_commit, contract=contract)

    assert old["errors"] == current["errors"] == []
    assert [row["id"] for row in old["entries"]] == ["static:button:stable:jobs.run:occurrence-1"]
    assert [row["id"] for row in current["entries"]] == [
        "static:button:stable:jobs.run:occurrence-1"
    ]
    assert old["entries"][0]["fingerprint"] != current["entries"][0]["fingerprint"]


def test_static_inventory_does_not_treat_runtime_action_id_variable_as_stable(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "dynamic-control-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "costflow").mkdir()
    (repo / "tests").mkdir()
    (repo / "tests" / "test_placeholder.py").write_text(
        "def test_placeholder(): pass\n", encoding="utf-8"
    )
    for name in ("menu", "toolbar"):
        (repo / "costflow" / f"{name}.py").write_text(
            "def build(label, action_id):\n"
            "    action = QAction(label)\n"
            "    action.setProperty('costflow_action_id', action_id)\n"
            "    return action\n",
            encoding="utf-8",
        )
    commit, _tree = _commit(repo, "dynamic-control-ids")

    inventory = gate.collect_static_inventory(
        repo=repo,
        ref=commit,
        contract={"inventory_categories": ["qaction"]},
    )

    assert inventory["errors"] == []
    assert len(inventory["entries"]) == 2
    assert all(":stable:" not in row["id"] for row in inventory["entries"])


def _runner_evidence(
    commit: str,
    tree: str,
    *,
    fixture: Path,
    runtime_asset: Path,
    kind: str,
    repo: Path,
    contract: dict,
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
        "imports": list(contract["required_imports"]),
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
            _scenario(
                "import.off_process_cost.roundtrip",
                {
                    "preview": {"rows": 1},
                    "confirm": {"revision": 7},
                    "visible_record_ids": ["row-1"],
                    "exported_record_ids": ["row-1"],
                },
            ),
            _scenario("shell.actions", {"menus": ["Open"]}),
        ],
    }
    inventory = gate.build_entry_inventory(repo=repo, ref=commit, contract=contract)
    inventory_path = fixture.parent / f"entry-inventory-{kind}.json"
    inventory_path.write_text(json.dumps(inventory), encoding="utf-8")
    measurements = []
    for dataset in ("production", "synthetic_2x"):
        for network in ("normal", "3mbps"):
            measurements.append(
                {
                    "dataset": dataset,
                    "network": network,
                    "load_kind": "hot",
                    "feedback_ms": 10,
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
                    "second_client_visible_ms": 0,
                    "second_client_visible_p95_ms": 0,
                    "second_client_visible_max_ms": 0,
                    "incremental_projection_p95_ms": 0,
                    "incremental_projection_max_ms": 0,
                    "progress_interval_ms": 0,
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
    evidence["entry_inventory"] = {
        "path": str(inventory_path),
        "size": inventory_path.stat().st_size,
        "sha256": hashlib.sha256(inventory_path.read_bytes()).hexdigest(),
        "binding": inventory["binding"],
    }
    if kind == "current":
        mappings = real_ui.performance_operation_mappings(inventory["operations"])
        source_measurements = {
            operation_id: [
                {**measurement, **mapping, "executed": True} for measurement in measurements
            ]
            for operation_id, mapping in mappings.items()
            if mapping["measurement_source_operation_id"] == operation_id
        }
        entry_operations = []
        for row in inventory["operations"]:
            operation_id = row["operation_id"]
            mapping = mappings[operation_id]
            source_id = mapping["measurement_source_operation_id"]
            executed = source_id == operation_id
            if source_id is None:
                status = "NOT_PERFORMANCE_APPLICABLE"
                mapped_measurements = []
            elif executed:
                status = "GREEN"
                mapped_measurements = source_measurements[operation_id]
            else:
                status = "MAPPED"
                mapped_measurements = [
                    {
                        "dataset": source_measurement["dataset"],
                        "network": source_measurement["network"],
                        **mapping,
                        "executed": False,
                        "source_measurement_sha256": canonical_sha256(source_measurement),
                    }
                    for source_measurement in source_measurements[str(source_id)]
                ]
            entry_operations.append(
                {
                    "operation_id": operation_id,
                    "scenario_id": row["scenario_id"],
                    "status": status,
                    "ui_entrypoint": operation_id,
                    "semantic_control_id": operation_id,
                    "state": {"visible_record_ids": ["row-1"]},
                    **mapping,
                    "executed": executed,
                    "measurements": mapped_measurements,
                }
            )
        evidence["entry_operations"] = entry_operations
        _validated, summary = product_runner.validate_entry_operations(
            entry_operations,
            entry_inventory=inventory,
            contract=contract,
            kind=kind,
            phase="terminal",
        )
        evidence["entry_operation_summary"] = summary
    else:
        evidence["entry_operations"] = [
            {
                "operation_id": row["operation_id"],
                "scenario_id": row["scenario_id"],
                "status": "GREEN",
                "ui_entrypoint": row["operation_id"],
                "semantic_control_id": row["operation_id"],
                "state": {"visible_record_ids": ["row-1"]},
            }
            for row in inventory["operations"]
        ]
        _validated, summary = product_runner.validate_entry_operations(
            evidence["entry_operations"],
            entry_inventory=inventory,
            contract=contract,
            kind=kind,
            phase="behavior",
        )
        evidence["entry_operation_summary"] = summary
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
        old_commit,
        old_tree,
        fixture=fixture,
        runtime_asset=asset,
        kind="old",
        repo=repo,
        contract=_mini_contract(repo, old_commit),
    )
    current_evidence = _runner_evidence(
        current_commit,
        current_tree,
        fixture=fixture,
        runtime_asset=current_asset,
        kind="current",
        repo=repo,
        contract=_mini_contract(repo, old_commit),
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
        contract=_mini_contract(repo, old_commit),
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
                "pattern": "static:export_definition:*export_columns*",
                "reason": "Cloud export adds the vendor field",
                "user_instruction_ref": "cloud-export-contract",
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
        contract=_mini_contract(repo, old_commit),
    )

    assert classified["counts"]["APPROVED_CHANGE"] >= 2
    assert classified["counts"]["KNOWN_BUG_FIXED"] >= 1
    assert classified["counts"]["MISSING_OR_DRIFTED"] == 0
    assert classified["ready"] is True
    assert classified["performance_target"] == "2.2.2_exact_h"
    assert classified["oracle_performance_usage"] == "REFERENCE_ONLY_NOT_MEASURED"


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
        old_commit,
        old_tree,
        fixture=fixture,
        runtime_asset=asset,
        kind="old",
        repo=repo,
        contract=_mini_contract(repo, old_commit),
    )
    current_evidence = _runner_evidence(
        current_commit,
        current_tree,
        fixture=fixture,
        runtime_asset=current_asset,
        kind="current",
        repo=repo,
        contract=_mini_contract(repo, old_commit),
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
        contract=_mini_contract(repo, old_commit),
    )

    assert report["ready"] is False
    assert report["counts"]["UNRESOLVED"] > 0
    assert {
        "scenario": "view.flow.filter_query_sort",
        "missing_path": "operations.filter.visible_record_ids",
    } in report["runtime_evidence_errors"]


@pytest.mark.parametrize(
    ("status", "version"),
    [
        ("UNRESOLVED", "2.2.0"),
        ("CONFIRMED_BY_USER", "2.1.27"),
        ("CONFIRMED_BY_USER", "2.2.1"),
    ],
)
def test_gate_rejects_unconfirmed_or_nonbaseline_feature_oracle(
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
        contract=_mini_contract(repo, old_commit),
    )

    assert result["valid"] is False
    assert result["errors"]


def test_release_product_contract_uses_exact_v2_2_0_static_feature_baseline() -> None:
    repo = Path(__file__).parents[1]
    contract = json.loads(
        (repo / "scripts" / "product_behavior_parity_contract_v1.json").read_text(encoding="utf-8")
    )
    baseline = contract["feature_baseline"]
    recognition = contract["recognition_provenance"]

    assert baseline == {
        "role": "PRODUCT_FEATURE_BASELINE",
        "evidence_mode": "STATIC_REFERENCE_ONLY",
        "version": "2.2.0",
        "tag": "v2.2.0-phase9",
        "commit": "265c93fef12035a72bce302b5893c74e7985a879",
        "tree": "bf7be04e6233a6638cdacbd2206dafef0a1e9759",
    }
    assert recognition == {
        "role": "RECOGNITION_ONLY",
        "version": "2.1.27",
        "commit": "08a6e0c0662752ee8797a8a0af288ae02d3932a2",
        "tree": "4edf410f21026441a88e772648a331e3187629db",
        "rule_ids": [
            "recognition.project",
            "recognition.vendor",
            "recognition.cost_code",
        ],
        "cost_code_scope": "includes_final_automatic_contract_alignment",
        "reference_evidence": {
            "role": "RECOGNITION_ONLY",
            "file_name": "old-reference-observations-r2.json",
            "sha256": ("EB534309F72E65D6AD203A62BAABAE5FB8E7467FA979913D0D3BA75BBC2B5627"),
        },
    }
    identity = {
        "schema": "costflow.product_behavior_oracle_identity.v1",
        "status": "CONFIRMED_BY_USER",
        "confirmation_ref": "user-approved-composite-oracle-2026-07-19",
        **baseline,
        "assets": [],
    }

    result = gate.validate_oracle_identity(
        repo=repo,
        old_ref="v2.2.0-phase9",
        identity=identity,
        contract=contract,
    )
    inventory = gate.build_entry_inventory(
        repo=repo,
        ref="v2.2.0-phase9",
        contract=contract,
    )

    assert result["valid"] is True
    assert inventory["binding"] == {
        "commit": baseline["commit"],
        "tree": baseline["tree"],
    }
    assert inventory["reference_role"] == "PRODUCT_FEATURE_BASELINE"

    invalid = gate.validate_oracle_identity(
        repo=repo,
        old_ref=recognition["commit"],
        identity={
            "schema": "costflow.product_behavior_oracle_identity.v1",
            "status": "CONFIRMED_BY_USER",
            "confirmation_ref": "recognition-provenance-only",
            **recognition,
            "tag": None,
            "tag_status": "ABSENT_CONFIRMED",
            "assets": [],
        },
        contract=contract,
    )
    assert invalid["valid"] is False
    assert any("product feature baseline" in error for error in invalid["errors"])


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
            old_commit,
            old_tree,
            fixture=fixture,
            runtime_asset=asset,
            kind="old",
            repo=repo,
            contract=_mini_contract(repo, old_commit),
        ),
        "current": _runner_evidence(
            current_commit,
            current_tree,
            fixture=fixture,
            runtime_asset=current_asset,
            kind="current",
            repo=repo,
            contract=_mini_contract(repo, old_commit),
        ),
        "decisions": {"approved_changes": [], "known_bug_fixes": []},
        "contract": _mini_contract(repo, old_commit),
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
        old_commit,
        old_tree,
        fixture=fixture,
        runtime_asset=old_asset,
        kind="old",
        repo=repo,
        contract=_mini_contract(repo, old_commit),
    )
    old_evidence["scenarios"][0]["state"].pop("columns")
    current_evidence = _runner_evidence(
        current_commit,
        current_tree,
        fixture=fixture,
        runtime_asset=current_asset,
        kind="current",
        repo=repo,
        contract=_mini_contract(repo, old_commit),
    )

    report = gate.evaluate_product_behavior(
        repo=repo,
        old_ref=old_commit,
        current_ref=current_commit,
        oracle_identity=identity,
        old_evidence=old_evidence,
        current_evidence=current_evidence,
        decisions={"approved_changes": [], "known_bug_fixes": []},
        contract=_mini_contract(repo, old_commit),
    )

    assert report["ready"] is False
    assert {
        "scenario": "view.flow.structure",
        "missing_path": "columns",
    } in report["runtime_evidence_errors"]
    assert not any(
        error["missing_path"] == "binding.commit" for error in report["runtime_evidence_errors"]
    )

    old_evidence["binding"] = {"commit": old_commit, "tree": old_tree}
    forged = gate.evaluate_product_behavior(
        repo=repo,
        old_ref=old_commit,
        current_ref=current_commit,
        oracle_identity=identity,
        old_evidence=old_evidence,
        current_evidence=current_evidence,
        decisions={"approved_changes": [], "known_bug_fixes": []},
        contract=_mini_contract(repo, old_commit),
    )
    assert {
        "scenario": "<runtime_asset>",
        "missing_path": "binding.forbidden_for_unbound_runtime",
    } in forged["runtime_evidence_errors"]


def test_release_contract_expands_to_exactly_73_structured_scenarios() -> None:
    contract = json.loads(
        (
            Path(__file__).parents[1] / "scripts" / "product_behavior_parity_contract_v1.json"
        ).read_text(encoding="utf-8")
    )

    expanded = gate._expanded_scenarios(contract)

    assert len(expanded) == 73
    assert len({scenario["id"] for scenario in expanded}) == 73
    assert all(scenario["required_state_paths"] for scenario in expanded)
    cloud = next(item for item in expanded if item["id"] == "cloud.sse_state_preservation")
    assert "empty_race.first_empty_then_same_revision_nonempty" in cloud["required_state_paths"]
    assert contract["not_applicable_view_operations"] == [
        {
            "views": [
                "cost_code",
                "cost_report",
                "cost_summary",
                "cost_summary_detail",
                "fee_category",
                "flow",
                "metrics",
                "payment",
                "project_budget",
            ],
            "operations": ["create", "delete", "restore"],
            "reason": (
                "These derived or read-only views do not expose generic row "
                "create/delete/restore operations; their real edit, import, version, filter, "
                "search, sort, refresh, export, link, and typed mutation entries remain required."
            ),
            "user_instruction_ref": "confirmed-read-only-derived-view-crud",
        },
        {
            "views": ["cost_summary_detail"],
            "operations": ["edit"],
            "reason": "Cost summary detail contains only calculated project financial and area indicators; edit their authoritative source views.",
            "user_instruction_ref": "supplier-unification-requirement-27",
        },
    ]


def test_entry_inventory_expands_every_view_operation_and_static_ui_entry(
    history_repo: tuple[Path, str, str, str, str],
) -> None:
    repo, old_commit, old_tree, _current_commit, _current_tree = history_repo
    inventory = gate.build_entry_inventory(
        repo=repo,
        ref=old_commit,
        contract=_mini_contract(repo, old_commit),
    )
    operation_ids = {row["operation_id"] for row in inventory["operations"]}

    assert inventory["binding"] == {"commit": old_commit, "tree": old_tree}
    assert "view:flow:enter" in operation_ids
    assert "view:flow:filter" in operation_ids
    assert "import:source_speed_lark:roundtrip" in operation_ids
    assert any("static:qaction:" in operation_id for operation_id in operation_ids)
    assert any("static:button:" in operation_id for operation_id in operation_ids)
    assert any("static:subtab:" in operation_id for operation_id in operation_ids)
    static_rows = [row for row in inventory["operations"] if row["source"] == "static_inventory"]
    assert static_rows
    assert all(row["static_category"] for row in static_rows)
    assert all(row["static_attributes"] for row in static_rows)
    assert all(len(row["static_fingerprint"]) == 64 for row in static_rows)


def test_static_inventory_uses_explicit_qaction_semantic_id() -> None:
    source = (
        "def build(menu):\n"
        "    action = QAction('Translated label', menu)\n"
        "    action.setProperty('costflow_action_id', 'language.toggle')\n"
        "    return action\n"
    )
    visitor = gate._InventoryVisitor(path="costflow/views/menu.py")
    visitor.visit(ast.parse(source))

    matching = [
        row.as_dict()
        for row in visitor.entries
        if row.category == "qaction" and row.attributes.get("action_id") == "language.toggle"
    ]
    assert len(matching) == 1
    assert ":language.toggle:occurrence-" in matching[0]["id"]


def test_static_inventory_excludes_synthetic_test_qt_controls(monkeypatch) -> None:
    monkeypatch.setattr(
        gate,
        "_git_python_sources",
        lambda _repo, _ref: iter(
            [
                (
                    "tests/test_fake_ui.py",
                    "def test_fake():\n"
                    "    fake = QPushButton('Not product')\n"
                    "    fake.setObjectName('fake_control')\n",
                ),
                (
                    "costflow/views/real.py",
                    "def build():\n"
                    "    real = QPushButton('Product')\n"
                    "    real.setObjectName('real_control')\n",
                ),
            ]
        ),
    )

    inventory = gate.collect_static_inventory(
        repo=Path("."),
        ref="unused",
        contract={"inventory_categories": ["button", "ui_test"]},
    )

    assert {(row["category"], row["attributes"]["path"]) for row in inventory["entries"]} == {
        ("button", "costflow/views/real.py"),
        ("ui_test", "tests/test_fake_ui.py"),
    }


def test_static_inventory_expands_declared_menu_helper_action_ids(monkeypatch) -> None:
    monkeypatch.setattr(
        gate,
        "_git_python_sources",
        lambda _repo, _ref: iter(
            [
                (
                    "costflow/views/shell/top_menu_bar.py",
                    "def build_menus(window, parent):\n"
                    "    add(menu, 'Help', 'manual_import.format_help')\n"
                    "    add_call(menu, 'Import', 'ask_manual_data_refresh', "
                    "action_id='manual_import.source_file')\n",
                ),
                (
                    "costflow/views/grid_context_menu.py",
                    "def build(menu):\n"
                    "    copy_action = menu.addAction('Copy')\n"
                    "    copy_action.setProperty('costflow_action_id', "
                    "'clipboard.copy_cell')\n"
                    "    download_actions = []\n"
                    "    download_actions.extend([\n"
                    "        ('Open link', callback, True, 'source_row.open_link'),\n"
                    "    ])\n"
                    "    return GridContextMenuSection(actions=download_actions)\n",
                ),
            ]
        ),
    )

    inventory = gate.collect_static_inventory(
        repo=Path("."),
        ref="unused",
        contract={"inventory_categories": ["qaction", "context_menu"]},
    )
    action_ids = {
        row["attributes"].get("action_id")
        for row in inventory["entries"]
        if row["attributes"].get("action_id")
    }

    assert action_ids == {
        "manual_import.format_help",
        "manual_import.source_file",
        "clipboard.copy_cell",
        "source_row.open_link",
    }


def test_entry_inventory_marks_only_confirmed_read_only_crud_not_applicable(
    history_repo: tuple[Path, str, str, str, str],
) -> None:
    repo, old_commit, _old_tree, _current_commit, _current_tree = history_repo
    contract = _mini_contract(repo, old_commit)
    contract["entry_operation_templates"] = [
        "enter",
        "create",
        "edit",
        "delete",
        "restore",
        "refresh",
        "export",
    ]
    contract["not_applicable_view_operations"] = [
        {
            "views": ["flow"],
            "operations": ["create", "delete", "restore"],
            "reason": "The mature UI exposes flow as a read-only derived view.",
            "user_instruction_ref": "confirmed-read-only-derived-view-crud",
        },
        {
            "views": ["cost_summary_detail"],
            "operations": ["edit"],
            "reason": "Cost summary detail contains only calculated project financial and area indicators; edit their authoritative source views.",
            "user_instruction_ref": "supplier-unification-requirement-27",
        },
    ]

    inventory = gate.build_entry_inventory(repo=repo, ref=old_commit, contract=contract)
    operation_ids = {row["operation_id"] for row in inventory["operations"]}

    assert "view:flow:create" not in operation_ids
    assert "view:flow:delete" not in operation_ids
    assert "view:flow:restore" not in operation_ids
    assert {
        "view:flow:enter",
        "view:flow:edit",
        "view:flow:refresh",
        "view:flow:export",
    }.issubset(operation_ids)
    assert {row["operation_id"] for row in inventory["not_applicable_operations"]} == {
        "view:flow:create",
        "view:flow:delete",
        "view:flow:restore",
    }
    assert all(
        row["classification"] == "NOT_APPLICABLE" for row in inventory["not_applicable_operations"]
    )


def test_oracle_inventory_carries_owner_binding_for_duplicate_jump_labels() -> None:
    repo = Path(__file__).parents[1]
    contract = json.loads(
        (repo / "scripts" / "product_behavior_parity_contract_v1.json").read_text(encoding="utf-8")
    )

    inventory = gate.build_entry_inventory(
        repo=repo,
        ref="08a6e0c0662752ee8797a8a0af288ae02d3932a2",
        contract=contract,
    )
    rows = [
        row
        for row in inventory["operations"]
        if row.get("source") == "static_inventory"
        and row.get("static_attributes", {}).get("path")
        in {"costflow/views/payment_widget.py", "costflow/views/budget_workbook.py"}
        and (
            row.get("static_attributes", {}).get("translation_key") == "wd.budget.jump"
            or row.get("static_attributes", {}).get("label_or_key") == "跳转项目 ▾"
        )
    ]

    assert {row["static_attributes"]["path"] for row in rows} == {
        "costflow/views/payment_widget.py",
        "costflow/views/budget_workbook.py",
    }
    assert any(row["static_attributes"].get("translation_key") == "wd.budget.jump" for row in rows)
    assert any(row["static_attributes"].get("label_or_key") == "跳转项目 ▾" for row in rows)
    assert all(not row["static_attributes"].get("action_id") for row in rows)


@pytest.mark.parametrize(
    ("groups", "expected_error"),
    [
        ([{"views": ["flow"], "operations": ["create"]}], "reason is required"),
        (
            [
                {
                    "views": ["unknown"],
                    "operations": ["create"],
                    "reason": "confirmed",
                    "user_instruction_ref": "user-ref",
                }
            ],
            "unknown views",
        ),
        (
            [
                {
                    "views": ["flow"],
                    "operations": ["create"],
                    "reason": "confirmed",
                    "user_instruction_ref": "user-ref",
                },
                {
                    "views": ["flow"],
                    "operations": ["create"],
                    "reason": "duplicate",
                    "user_instruction_ref": "user-ref",
                },
            ],
            "duplicate exclusions",
        ),
    ],
)
def test_not_applicable_contract_fails_closed(groups, expected_error) -> None:
    contract = _mini_contract()
    contract["entry_operation_templates"] = ["enter", "create"]
    contract["not_applicable_view_operations"] = groups

    exclusions, errors = gate._not_applicable_view_operations(
        contract, templates=contract["entry_operation_templates"]
    )

    assert exclusions == {}
    assert any(expected_error in row["error"] for row in errors)


def test_not_applicable_operations_remain_explicit_in_terminal_matrix(
    history_repo: tuple[Path, str, str, str, str], tmp_path: Path
) -> None:
    repo, old_commit, old_tree, current_commit, current_tree = history_repo
    contract = _mini_contract(repo, old_commit)
    contract["entry_operation_templates"] = [
        "enter",
        "filter",
        "create",
        "delete",
        "restore",
    ]
    contract["not_applicable_view_operations"] = [
        {
            "views": ["flow"],
            "operations": ["create", "delete", "restore"],
            "reason": "The generic CRUD operations are confirmed not applicable.",
            "user_instruction_ref": "confirmed-read-only-derived-view-crud",
        },
        {
            "views": ["cost_summary_detail"],
            "operations": ["edit"],
            "reason": "Cost summary detail contains only calculated project financial and area indicators; edit their authoritative source views.",
            "user_instruction_ref": "supplier-unification-requirement-27",
        },
    ]
    old_asset = _write_old_asset(tmp_path / "CostFlow-2.1.27-full.nupkg")
    current_asset = tmp_path / "CostFlow-2.2.2.exe"
    current_asset.write_bytes(b"signed-current")
    fixture = _write_fixture(tmp_path / "fixture.json")
    old_evidence = _runner_evidence(
        old_commit,
        old_tree,
        fixture=fixture,
        runtime_asset=old_asset,
        kind="old",
        repo=repo,
        contract=contract,
    )
    current_evidence = _runner_evidence(
        current_commit,
        current_tree,
        fixture=fixture,
        runtime_asset=current_asset,
        kind="current",
        repo=repo,
        contract=contract,
    )

    report = gate.evaluate_product_behavior(
        repo=repo,
        old_ref=old_commit,
        current_ref=current_commit,
        oracle_identity=_confirmed_identity(repo, old_commit, old_tree, old_asset),
        old_evidence=old_evidence,
        current_evidence=current_evidence,
        decisions={"approved_changes": [], "known_bug_fixes": []},
        contract=contract,
    )

    not_applicable = [row for row in report["entry_operation_matrix"] if row.get("applicability")]
    assert {row["operation_id"] for row in not_applicable} == {
        "view:flow:create",
        "view:flow:delete",
        "view:flow:restore",
    }
    assert all(row["status"] == "APPROVED_CHANGE" for row in not_applicable)
    assert all(row["applicability"] == "NOT_APPLICABLE" for row in not_applicable)
    assert report["counts"]["APPROVED_CHANGE"] >= 3


def test_semantic_control_inventory_aligns_unique_real_runtime_controls() -> None:
    evidence = {
        "entry_operations": [
            {
                "operation_id": "inventory:static:button:old-label",
                "semantic_control_id": "view.flow.search",
                "state": {
                    "visible_record_ids": ["row-1"],
                    "qt_observation": {"text": "旧标签"},
                },
            }
        ]
    }

    controls = gate._semantic_control_inventory(evidence)

    assert controls["view.flow.search"][0] == "static:button:old-label"
    assert len(controls["view.flow.search"][1]["fingerprint"]) == 64


def test_semantic_control_inventory_rejects_ambiguous_runtime_identity() -> None:
    evidence = {
        "entry_operations": [
            {
                "operation_id": f"inventory:static:button:{suffix}",
                "semantic_control_id": "duplicate.control",
                "state": {},
            }
            for suffix in ("a", "b")
        ]
    }

    assert "duplicate.control" not in gate._semantic_control_inventory(evidence)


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
        repo=repo,
        contract=_mini_contract(repo, old_commit),
    )
    current_evidence = _runner_evidence(
        current_commit,
        current_tree,
        fixture=current_fixture,
        runtime_asset=current_asset,
        kind="current",
        repo=repo,
        contract=_mini_contract(repo, old_commit),
    )

    report = gate.evaluate_product_behavior(
        repo=repo,
        old_ref=old_commit,
        current_ref=current_commit,
        oracle_identity=identity,
        old_evidence=old_evidence,
        current_evidence=current_evidence,
        decisions={"approved_changes": [], "known_bug_fixes": []},
        contract=_mini_contract(repo, old_commit),
    )

    assert report["ready"] is False
    assert {
        "scenario": "<fixture>",
        "missing_path": "same_fixture.sha256",
    } in report["runtime_evidence_errors"]


def _candidate_report_unit_fixture(
    history_repo: tuple[Path, str, str, str, str], tmp_path: Path, *,
    release_version: str = "2.2.2", business_binding: tuple[dict, dict] | None = None,
) -> tuple[dict, dict, dict]:
    """Synthetic source history and runtime observations; never real UI evidence."""
    repo, old_commit, old_tree, current_commit, current_tree = history_repo
    old_asset = _write_old_asset(tmp_path / "CostFlow-2.1.27-full.nupkg")
    current_asset = tmp_path / "CostFlow.py"
    current_asset.write_text("# exact current source candidate\n", encoding="utf-8")
    fixture = _write_fixture(tmp_path / "fixture.json")
    contract = _mini_contract(repo, old_commit)
    current_evidence = _runner_evidence(
        current_commit,
        current_tree,
        fixture=fixture,
        runtime_asset=current_asset,
        kind="current",
        repo=repo,
        contract=contract,
    )
    current_evidence["schema"] = "costflow.product_candidate_behavior.runner.v1"
    current_evidence["runner_phase"] = "candidate_behavior"
    current_evidence["evidence_type"] = "candidate_behavior"
    current_evidence["source_asset"] = {
        key: value
        for key, value in current_evidence.pop("runtime_asset").items()
        if key != "signature"
    }
    current_evidence["source_asset"]["usage"] = "SOURCE_CANDIDATE_REAL_UI"
    if business_binding is not None:
        release_binding, business_evidence = business_binding
    elif release_version == "2.4.6":
        from test_business_performance_binding import _business_inputs

        unit_root = tmp_path / "business-unit-fixtures"
        unit_root.mkdir()
        scenario, business_gate, identity = _business_inputs(unit_root, release_version=release_version)
        identity.update(commit=current_commit, tree=current_tree)
        for path in (scenario, business_gate):
            payload = json.loads(path.read_text())
            payload["release_identity"] = identity
            path.write_text(json.dumps(payload), encoding="utf-8")
        release_binding, business_evidence = product_runner.bind_formal_business_evidence(
            scenario, business_gate, expected_source={"commit": current_commit, "tree": current_tree},
            expected_release_version=release_version,
        )
    else:
        release_binding, business_evidence = _formal_business_binding(
            tmp_path, commit=current_commit, tree=current_tree,
        )
    current_evidence["release_version"] = release_version
    current_evidence["release_binding"] = release_binding
    current_evidence["business_evidence"] = business_evidence
    runtime_contract_path = tmp_path / "candidate-semantic-runtime.json"
    runtime_contract_path.write_text(
        json.dumps(
            {
                "schema": "costflow.semantic_loopback_runtime.v1",
                "formal_terminal": True,
                "dsn_env": "COSTFLOW_PRODUCT_BEHAVIOR_RUNTIME_DSN",
                "database_fingerprint": "9" * 64,
                "release_identity": {
                    **release_binding,
                    "commit": current_commit,
                    "tree": current_tree,
                    "source_archive_sha256": release_binding["source_archive_sha256"],
                    "database_fingerprint": "9" * 64,
                    "canonical_snapshot_row_count": 30_685,
                },
                "api_url": "http://127.0.0.1:63514",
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
                },
            }
        ),
        encoding="utf-8",
    )
    content_proof = {
        "active_source": {
            "row_count": 3,
            "partitions": {"payment_lark": 1, "ramp": 1, "speed_lark": 1},
        },
        "canonical_split": {"joined_active_rows": 3, "canonical_sha256": "a" * 64},
        "migration": {
            "generated_expression_sha256": "b" * 64,
            "index_definition_sha256": "c" * 64,
            "ledger_readback_sha256": "d" * 64,
            "schema_identity_count": 1,
            "schema_identity_sha256": "e" * 64,
        },
    }
    current_evidence["candidate_runtime_lifecycle"] = {
        "working_database": "costflow_semantic_candidate_working",
        "template_database": "costflow_semantic_candidate_template",
        "expected_content_proof": content_proof,
        "content_proof_before": content_proof,
        "release_content_proof_before": content_proof,
        "release_content_proof_after": content_proof,
        "semantic_runtime_contract": {
            "path": str(runtime_contract_path),
            "bytes": runtime_contract_path.stat().st_size,
            "sha256": hashlib.sha256(runtime_contract_path.read_bytes()).hexdigest(),
        },
        "cleanup_steps": [
            {"step": step, "status": "GREEN", "code": f"{step}_ok"}
            for step in (
                "driver_tree",
                "taskkill_tree",
                "parent_wait",
                "listener_absence",
                "candidate_clone_drop",
                "release_content_proof",
            )
        ],
        "lifecycle_entered": True,
        "lifecycle_exited": True,
    }
    for operation in current_evidence["entry_operations"]:
        for field in (
            "measurements",
            "resource_path",
            "measurement_source_operation_id",
            "equivalence_basis",
            "equivalence_basis_sha256",
            "executed",
        ):
            operation.pop(field, None)
        operation["status"] = "GREEN"
    _validated, candidate_summary = gate.validate_entry_operations(
        current_evidence["entry_operations"],
        entry_inventory=_load_entry_inventory(current_evidence),
        contract=contract,
        kind="current",
        phase="candidate_behavior",
    )
    current_evidence["entry_operation_summary"] = candidate_summary
    decisions = {"approved_changes": [], "known_bug_fixes": []}

    options = dict(
        repo=repo,
        old_ref=old_commit,
        current_ref=current_commit,
        oracle_identity={
            **_confirmed_identity(repo, old_commit, old_tree, old_asset),
            "assets": [],
        },
        old_evidence={},
        current_evidence=current_evidence,
        decisions=decisions,
        contract=contract,
        **({"release_version": release_version,
            "expected_source": {"commit": current_commit, "tree": current_tree}}
           if release_version == "2.4.6" else {}),
    )
    report = gate.evaluate_product_behavior(**options)

    assert report["counts"]["MISSING_OR_DRIFTED"] == 0, json.dumps(
        {
            "runtime_evidence_errors": report.get("runtime_evidence_errors"),
            "classifications": [
                row
                for row in report.get("classifications", [])
                if row.get("status") == "MISSING_OR_DRIFTED"
            ],
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    assert report["counts"]["UNRESOLVED"] == 0
    assert report["schema"] == "costflow.product_candidate_behavior.report.v1"
    assert report["gate_name"] == "PRODUCT_CANDIDATE_BEHAVIOR_GATE"
    assert report["evidence_type"] == "candidate_behavior"
    assert report["evidence_phase"] == "candidate_behavior"
    assert report["status"] == "GREEN"
    assert report["candidate_behavior_ready"] is True
    assert report["ready"] is True
    assert report["release_version"] == release_version
    assert report["release_binding"] == release_binding
    assert report["business_evidence"] == business_evidence
    assert report["coverage"]["operations"]["percent"] == 100
    assert report["coverage"]["scenarios"]["percent"] == 100
    assert all(row.get("old_fingerprint") is None for row in report["classifications"])
    raw_inventory_ids = {
        row["inventory_id"]
        for row in _load_entry_inventory(current_evidence)["operations"]
        if "inventory_id" in row
    }
    assert raw_inventory_ids.isdisjoint({row["id"] for row in report["classifications"]})
    assert report["references"]["feature_inventory"]["version"] == "2.2.0"
    assert report["references"]["feature_inventory"]["evidence_mode"] == ("STATIC_REFERENCE_ONLY")
    assert report["references"]["recognition"]["version"] == "2.1.27"
    assert report["references"]["recognition"]["rule_ids"] == [
        "recognition.project",
        "recognition.vendor",
        "recognition.cost_code",
    ]
    assert all("stable_ms" not in row for row in report["entry_operation_matrix"])
    candidate_keys = {
        str(key)
        for value in (report, *report["classifications"], *report["entry_operation_matrix"])
        if isinstance(value, dict)
        for key in value
    }
    assert "signature" not in candidate_keys
    assert "measurements" not in candidate_keys
    assert "performance_ready" not in candidate_keys
    assert "performance_target" not in candidate_keys
    assert "slowest_top_n" not in candidate_keys

    return report, current_evidence, options


@pytest.mark.parametrize("release_version", ["2.2.2", "2.4.6"])
def test_candidate_behavior_is_independently_green_without_old_runtime_signed_or_performance(
    history_repo: tuple[Path, str, str, str, str], tmp_path: Path, release_version: str
) -> None:
    report, current_evidence, options = _candidate_report_unit_fixture(
        history_repo, tmp_path, release_version=release_version
    )
    content_proof = current_evidence["candidate_runtime_lifecycle"]["expected_content_proof"]
    runtime_contract_path = Path(current_evidence["candidate_runtime_lifecycle"]["semantic_runtime_contract"]["path"])
    business_evidence = report["business_evidence"]
    current_evidence["candidate_runtime_lifecycle"]["cleanup_steps"][0]["status"] = "RED"
    lifecycle_tampered = gate.evaluate_product_behavior(**options)
    assert lifecycle_tampered["ready"] is False
    assert {
        "scenario": "<candidate_runtime_lifecycle>",
        "missing_path": "candidate_runtime_lifecycle.closed_task_owned_clone",
    } in lifecycle_tampered["runtime_evidence_errors"]
    current_evidence["candidate_runtime_lifecycle"]["cleanup_steps"][0]["status"] = "GREEN"

    proof_fields = (
        "expected_content_proof",
        "content_proof_before",
        "release_content_proof_before",
        "release_content_proof_after",
    )
    invalid_content_proof = json.loads(json.dumps(content_proof))
    invalid_content_proof["canonical_split"]["joined_active_rows"] = -1
    invalid_content_proof["canonical_split"]["canonical_sha256"] = "z" * 64
    for field in proof_fields:
        current_evidence["candidate_runtime_lifecycle"][field] = invalid_content_proof
    invalid_proofs = gate.evaluate_product_behavior(**options)
    assert invalid_proofs["ready"] is False
    assert {
        "scenario": "<candidate_runtime_lifecycle>",
        "missing_path": "candidate_runtime_lifecycle.closed_task_owned_clone",
    } in invalid_proofs["runtime_evidence_errors"]
    for field in proof_fields:
        current_evidence["candidate_runtime_lifecycle"][field] = content_proof

    runtime_contract_payload = json.loads(runtime_contract_path.read_text(encoding="utf-8"))
    runtime_contract_payload["identities"]["account_b"]["role"] = "super_admin"
    runtime_contract_path.write_text(json.dumps(runtime_contract_payload), encoding="utf-8")
    runtime_descriptor = current_evidence["candidate_runtime_lifecycle"][
        "semantic_runtime_contract"
    ]
    runtime_descriptor["bytes"] = runtime_contract_path.stat().st_size
    runtime_descriptor["sha256"] = hashlib.sha256(runtime_contract_path.read_bytes()).hexdigest()
    authority_tampered = gate.evaluate_product_behavior(**options)
    assert authority_tampered["ready"] is False
    assert {
        "scenario": "<candidate_runtime_lifecycle>",
        "missing_path": "candidate_runtime_lifecycle.semantic_runtime_contract.binding",
    } in authority_tampered["runtime_evidence_errors"]
    runtime_contract_payload["identities"]["account_b"]["role"] = "editor"
    runtime_contract_path.write_text(json.dumps(runtime_contract_payload), encoding="utf-8")
    runtime_descriptor["bytes"] = runtime_contract_path.stat().st_size
    runtime_descriptor["sha256"] = hashlib.sha256(runtime_contract_path.read_bytes()).hexdigest()

    Path(business_evidence["producer_inputs"]["canonical_snapshot"]["path"]).write_bytes(
        b"tampered\n"
    )
    tampered = gate.evaluate_product_behavior(**options)
    assert tampered["ready"] is False
    assert {
        "scenario": "<formal_business_binding>",
        "missing_path": "release_binding.actual_input_bytes",
    } in tampered["runtime_evidence_errors"]
