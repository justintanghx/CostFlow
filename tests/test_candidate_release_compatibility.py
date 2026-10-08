"""Synthetic unit fixtures only: no real PG, signed image, GUI or acceptance run."""

from __future__ import annotations

import json
from argparse import Namespace
from copy import deepcopy
from pathlib import Path

import pytest
from test_current_signed_gui_adapter import _current_fixture, _descriptor, _load, _write
from test_product_behavior_parity import (
    _candidate_report_unit_fixture,
    _confirmed_identity,
    _mini_contract,
    _write_old_asset,
)
from test_product_behavior_parity import history_repo as history_repo
from test_product_behavior_runner import _collect_candidate_unit_fixture, _formal_business_evidence
from test_signed_gui_acceptance import _action_manifest_inputs

from business_api.semantic_parity_producers import ProducerInputError
from costflow.app import signed_gui_acceptance as gui_driver
from scripts import phase9_product_behavior_parity as gate
from scripts import phase9_product_behavior_runner as runner
from scripts import phase9_semantic_parity_cloud_adapter as adapter


@pytest.mark.parametrize("version", ["2.2.2", "2.4.6"])
def test_candidate_cli_selection_and_historical_default(version: str) -> None:
    collect = runner.build_parser().parse_args(
        [
            "collect",
            "--kind",
            "current",
            "--phase",
            "candidate_behavior",
            "--contract",
            "unit-contract",
            "--fixture",
            "unit-fixture",
            "--entry-inventory",
            "unit-inventory",
            "--runtime-asset",
            "unit-source",
            "--output",
            "unit-output",
            *([] if version == "2.2.2" else ["--release-version", version]),
        ]
    )
    evaluate = gate.build_parser().parse_args(
        [
            "evaluate",
            "--old-ref",
            "unit-old",
            "--current-ref",
            "unit-current",
            "--oracle-identity",
            "unit-oracle",
            "--current-evidence",
            "unit-evidence",
            "--decisions",
            "unit-decisions",
            "--output",
            "unit-output",
            *([] if version == "2.2.2" else ["--release-version", version]),
        ]
    )
    assert collect.release_version == evaluate.release_version == version


def test_unsupported_or_wrong_phase_selection_fails_before_io() -> None:
    for version, phase in (
        ("2.4.7", "candidate_behavior"),
        ("2.4.6", "terminal"),
        ("2.4.6", "product_operation_performance"),
    ):
        with pytest.raises(runner.EvidenceError, match="unsupported|only for candidate"):
            runner.collect(Namespace(release_version=version, kind="current", phase=phase))
    with pytest.raises(ValueError, match="unsupported"):
        gate.evaluate_product_behavior(
            release_version="2.4.7",
            repo=Path("missing"),
            old_ref="",
            current_ref="",
            oracle_identity={},
            old_evidence={},
            current_evidence={},
            decisions={},
            contract={},
        )
    with pytest.raises(ValueError, match="only for candidate"):
        gate.evaluate_product_behavior(
            release_version="2.4.6",
            repo=Path("missing"),
            old_ref="",
            current_ref="",
            oracle_identity={},
            old_evidence={},
            current_evidence={"runner_phase": "terminal"},
            decisions={},
            contract={},
        )


@pytest.mark.parametrize(
    "mutation",
    [
        "version",
        "commit",
        "tree",
        "execution_performed",
        "acceptance_status",
        "terminal_status",
        "binding_artifact",
        "file_hash",
    ],
)
def test_current_collector_rejects_mismatched_or_unexecuted_business_inputs(
    tmp_path: Path, mutation: str
) -> None:
    scenario, business_gate, _identity = _formal_business_evidence(
        tmp_path, commit="c" * 40, tree="d" * 40, release_version="2.4.6"
    )
    payload = json.loads(business_gate.read_text())
    if mutation in {"version", "commit", "tree"}:
        field = "release_version" if mutation == "version" else mutation
        value = "2.2.2" if mutation == "version" else "9" * 40
        payload["release_identity"][field] = value
        source = json.loads(scenario.read_text())
        source["release_identity"][field] = value
        _write(scenario, source)
    elif mutation == "execution_performed":
        payload[mutation] = False
    elif mutation in {"acceptance_status", "terminal_status"}:
        payload[mutation] = "UNVERIFIED"
    elif mutation == "binding_artifact":
        payload["schema"] = "costflow.product_business_evidence_binding.v1"
    else:
        source = json.loads(scenario.read_text())
        Path(source["producer_inputs"]["canonical_snapshot"]["path"]).write_bytes(b"unit tamper")
    _write(business_gate, payload)
    contract = tmp_path / "unit-contract.json"
    _write(contract, {"schema": runner.CONTRACT_SCHEMA})
    fixture = tmp_path / "unit-fixture.json"
    _write(
        fixture,
        {
            "schema": "costflow.product_behavior_fixture.v1",
            "fixture_id": "phase8-formal-cccccccc",
            "seed": 1,
            "production": False,
            "data": {"release_commit": "c" * 40, "release_tree": "d" * 40},
        },
    )
    asset = tmp_path / "unit-source.py"
    asset.write_text("# synthetic unit fixture\n")
    with pytest.raises(runner.EvidenceError, match="formal BUSINESS binding invalid"):
        runner.collect(
            Namespace(
                release_version="2.4.6",
                kind="current",
                phase="candidate_behavior",
                contract=contract,
                fixture=fixture,
                runtime_asset=asset,
                source_commit="c" * 40,
                source_tree="d" * 40,
                business_scenario=scenario,
                business_gate=business_gate,
            )
        )


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_pins",
        "commit",
        "tree",
        "runner_version",
        "historical_relabel",
        "execution_performed",
        "acceptance_status",
        "terminal_status",
        "missing_oracle_tag",
        "coverage",
    ],
)
def test_current_report_selection_never_promotes_mismatched_or_unverified_evidence(
    history_repo, tmp_path: Path, mutation: str
) -> None:
    _report, evidence, options = _candidate_report_unit_fixture(
        history_repo, tmp_path, release_version="2.4.6"
    )
    if mutation == "missing_pins":
        options.pop("expected_source")
        with pytest.raises(ValueError, match="requires explicit source"):
            gate.evaluate_product_behavior(**options)
        return
    if mutation in {"commit", "tree"}:
        options["expected_source"][mutation] = "9" * 40
        with pytest.raises(ValueError, match="source pins"):
            gate.evaluate_product_behavior(**options)
        return
    if mutation in {"runner_version", "historical_relabel"}:
        if mutation == "historical_relabel":
            options.pop("release_version")
            options.pop("expected_source")
        else:
            evidence["release_version"] = "2.2.2"
    elif mutation == "execution_performed":
        evidence[mutation] = False
    elif mutation in {"acceptance_status", "terminal_status"}:
        evidence[mutation] = "UNVERIFIED"
    elif mutation == "missing_oracle_tag":
        options["contract"]["feature_baseline"]["tag"] = "unit-missing-legacy-tag"
        options["oracle_identity"]["tag"] = "unit-missing-legacy-tag"
    else:
        evidence["entry_operations"].pop()
    report = gate.evaluate_product_behavior(**options)
    assert report["ready"] is False
    assert report["candidate_behavior_ready"] is False
    assert report["status"] == "RED"
    assert report["release_version"] == evidence["release_version"]
    assert report["release_binding"] == evidence["release_binding"]
    if mutation in {"execution_performed", "acceptance_status", "terminal_status"}:
        assert {
            "scenario": "<formal_business_binding>",
            "missing_path": "candidate.not_executed",
        } in report["runtime_evidence_errors"]
    if mutation == "missing_oracle_tag":
        assert report["oracle"]["valid"] is False


@pytest.mark.parametrize(
    "mutation", ["default", "missing_pins", "wrong_version", "wrong_source", "wrong_phase"]
)
def test_current_runtime_contract_requires_explicit_matching_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    scenario, _gate, _identity = _formal_business_evidence(
        tmp_path, commit="c" * 40, tree="d" * 40, release_version="2.4.6"
    )
    path = Path(
        json.loads(scenario.read_text())["producer_inputs"]["cloud_runtime_contract"]["path"]
    )
    options = {
        "expected_release_version": "2.4.6",
        "expected_source": {"commit": "c" * 40, "tree": "d" * 40},
    }
    assert (
        adapter._semantic_runtime_contract(path, **options)["release_identity"]["release_version"]
        == "2.4.6"
    )
    if mutation == "default":
        options = {}
    elif mutation == "missing_pins":
        options.pop("expected_source")
    elif mutation == "wrong_version":
        options["expected_release_version"] = "2.4.7"
    elif mutation == "wrong_source":
        options["expected_source"]["tree"] = "9" * 40
    else:
        monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_RELEASE_VERSION", "2.4.6")
        monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE", "terminal")
        with pytest.raises(ProducerInputError, match="release_selection_invalid"):
            adapter._candidate_runtime_contract_from_env(path)
        return
    with pytest.raises(
        ProducerInputError,
        match="contract_invalid|release_selection_invalid|source_binding_mismatch",
    ):
        adapter._semantic_runtime_contract(path, **options)


def test_synthetic_unit_producer_report_gui_chain_preserves_exact_full_binding(
    history_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, old_commit, old_tree, commit, tree = history_repo
    source = {"commit": commit, "tree": tree}
    monkeypatch.setattr(runner, "_checkout_binding", lambda _root: source)
    monkeypatch.setattr(runner, "_require_clean_checkout", lambda _root: None)
    contract = _mini_contract(repo, old_commit)
    contract.update(
        required_views=sorted(gate.SIGNED_GUI_REQUIRED_VIEWS),
        required_imports=sorted(gate.SIGNED_GUI_REQUIRED_IMPORTS),
        runtime_scenarios=[
            {"id": "view.flow.structure", "required_state_paths": ["columns", "rows"]}
        ],
    )
    manifest, _matrix = _action_manifest_inputs()
    manifest.update(
        binding=source,
        ready=True,
        scan_errors=[],
        not_applicable_operations=[],
        reference_role="CURRENT_CANDIDATE",
    )
    old_inventory = {
        **deepcopy(manifest),
        "binding": {"commit": old_commit, "tree": old_tree},
        "operations": [],
        "reference_role": "PRODUCT_FEATURE_BASELINE",
    }
    # Unit source-inventory fixtures only; all evidence/hash/coverage validators remain real.
    monkeypatch.setattr(
        gate, "collect_static_inventory", lambda **kwargs: {"entries": [], "scan_errors": [], "errors": []}
    )
    monkeypatch.setattr(
        gate,
        "build_entry_inventory",
        lambda **kwargs: deepcopy(old_inventory if kwargs["ref"] == old_commit else manifest),
    )
    collect_root = tmp_path / "collector-unit"
    collect_root.mkdir()
    old_path = collect_root / "old-inventory.json"
    decisions_path = collect_root / "decisions.json"
    evidence_map_path = collect_root / "evidence-map.json"
    _write(old_path, old_inventory)
    _write(decisions_path, {"approved_changes": [], "known_bug_fixes": []})
    _write(
        evidence_map_path, {"schema": "costflow.existing_ui_evidence_map.v1", "evidence_nodes": {}}
    )
    runtime_path = collect_root / "runtime-required.json"

    def runtime_factory(inventory):
        runtime = gate.build_runtime_required_manifest(
            repo=repo,
            old_ref=old_commit,
            current_ref=commit,
            contract=contract,
            old_entry_inventory_path=old_path,
            current_entry_inventory_path=inventory,
            decisions_path=decisions_path,
            evidence_map_path=evidence_map_path,
        )
        assert runtime["ready"] is True
        assert len(runtime["runtime_required"]["current"]["operation_ids"]) == len(
            manifest["operations"]
        )
        _write(runtime_path, runtime)
        return runtime_path

    operations = [
        {
            "operation_id": row["operation_id"],
            "scenario_id": row["scenario_id"],
            "status": "GREEN",
            "ui_entrypoint": row["operation_id"],
            "semantic_control_id": row["operation_id"],
            "state": {"visible_record_ids": ["unit-row"]},
        }
        for row in manifest["operations"]
    ]
    evidence = _collect_candidate_unit_fixture(
        collect_root,
        monkeypatch,
        release_version="2.4.6",
        source=source,
        contract_payload=contract,
        inventory_payload=manifest,
        observation_override={
            "views": contract["required_views"],
            "imports": contract["required_imports"],
            "entry_operations": operations,
        },
        runtime_manifest_factory=runtime_factory,
    )
    old_asset = _write_old_asset(tmp_path / "unit-old.nupkg")
    report = gate.evaluate_product_behavior(
        repo=repo,
        old_ref=old_commit,
        current_ref=commit,
        oracle_identity={
            **_confirmed_identity(repo, old_commit, old_tree, old_asset),
            "assets": [],
        },
        old_evidence={},
        current_evidence=evidence,
        decisions=json.loads(decisions_path.read_text()),
        contract=contract,
        runtime_required_manifest=json.loads(runtime_path.read_text()),
        runtime_required_manifest_path=runtime_path,
        release_version="2.4.6",
        expected_source=source,
    )
    assert report["ready"] is True, report["runtime_evidence_errors"]
    assert (
        report["coverage"]["operations"]["percent"]
        == report["coverage"]["scenarios"]["percent"]
        == 100
    )
    assert report["release_binding"] == evidence["release_binding"]
    assert len(report["release_binding"]) == 11
    assert report["business_evidence"] == evidence["business_evidence"]
    assert report["signed_gui_action_manifest"] is not None
    assert report["signed_gui_input_binding"] is not None
    gui_root = tmp_path / "gui-unit"
    gui_root.mkdir()
    gui = _current_fixture(
        gui_root,
        business_inputs=(
            Path(evidence["business_evidence"]["scenario"]["path"]),
            Path(evidence["business_evidence"]["gate"]["path"]),
            evidence["release_binding"],
        ),
    )
    plan = gui["plan"]
    report_path = gui_root / "unit-candidate-report.json"
    _write(report_path, report)
    plan["inputs"] = {
        "candidate_behavior": _descriptor(report_path),
        "fixture_manifest": deepcopy(report["signed_gui_input_binding"]["candidate_fixture"]),
        "runtime_manifest": deepcopy(
            report["signed_gui_input_binding"]["runtime_required_manifest"]
        ),
        "operation_manifest": deepcopy(report["signed_gui_input_binding"]["operation_manifest"]),
    }
    fixture = json.loads(Path(plan["inputs"]["fixture_manifest"]["path"]).read_text())
    plan["import_fixtures"] = [
        {**{k: v for k, v in row.items() if k != "file"}, "path": row["file"]}
        for row in fixture["signed_gui_import_fixtures"]
    ]
    _write(gui["plan_path"], plan)
    loaded = _load(gui)
    assert loaded.binding == report["release_binding"] == evidence["release_binding"]
    assert len(loaded.import_fixtures) == 11
    assert {row["category"] for row in loaded.actions} == set(gui_driver.INNER_REQUIRED_CATEGORIES)
    assert report.get("terminal_status") != "passed"
    assert "gui_scope_passed" not in report
