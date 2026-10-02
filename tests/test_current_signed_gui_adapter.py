"""Synthetic contract fixtures only; no signed image or Windows is executed."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest
from test_business_performance_binding import _business_inputs
from test_release_226_tail import _release_inputs
from test_signed_gui_acceptance import _build_plan

from business_api.performance_evidence_binding import (
    BusinessPerformanceBindingError,
    load_business_performance_binding,
)
from costflow.app import signed_gui_acceptance as driver
from scripts import phase9_product_behavior_runner as product_runner
from scripts import phase9_windows_sandbox_config as generator


def _write(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


def _descriptor(path: Path, *, size_key: str = "size") -> dict:
    return {
        "path": str(path.resolve()),
        size_key: path.stat().st_size,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def _current_fixture(root: Path, *, business_inputs: tuple[Path, Path, dict] | None = None) -> dict:
    release = root / "release"
    business = root / "business"
    gui = root / "gui"
    for folder in (release, business, gui):
        folder.mkdir()
    assets = _release_inputs(release)
    signed_path = assets["signed_build"]
    signed = json.loads(signed_path.read_text())
    portable = next(row for row in signed["assets"] if row["label"] == "portable")
    with zipfile.ZipFile(portable["path"], "w") as archive:
        archive.writestr("current/CostFlow.exe", b"full-2.4.6")
    portable.update(_descriptor(Path(portable["path"]), size_key="bytes"))
    if business_inputs is not None:
        scenario_path, gate_path, identity = business_inputs
        signed["binding"] = {field: identity[field] for field in signed["binding"]}
    else:
        scenario_path, gate_path, identity = _business_inputs(business, release_version="2.4.6")
        identity.update(signed["binding"])
    _write(signed_path, signed)
    if business_inputs is None:
        scenario = json.loads(scenario_path.read_text())
        scenario["release_identity"] = identity
        scenario["producer_inputs"]["source_archive"] = _descriptor(
            Path(identity["source_archive_path"]), size_key="bytes"
        )
        _write(scenario_path, scenario)
        gate = json.loads(gate_path.read_text())
        gate["release_identity"] = identity
        _write(gate_path, gate)
    source = {field: identity[field] for field in ("commit", "tree")}
    current = driver.load_current_signed_gui_binding(
        signed_build_path=signed_path,
        business_scenario_path=scenario_path,
        business_gate_path=gate_path,
        expected_source=source,
    )
    plan_path, _sha, challenge, plan = _build_plan(gui)
    plan.update(
        schema=driver.CURRENT_PLAN_SCHEMA,
        release_version="2.4.6",
        binding=identity,
        current_candidate_inputs=current["inputs"],
    )
    plan["candidate_endpoint"]["database_fingerprint"] = identity["database_fingerprint"]
    if business_inputs is not None:
        operations_path = Path(plan["inputs"]["operation_manifest"]["path"])
        operations = json.loads(operations_path.read_text())
        operations["binding"] = source
        _write(operations_path, operations)
        plan["inputs"]["operation_manifest"] = _descriptor(operations_path)
        runtime_path = Path(plan["inputs"]["runtime_manifest"]["path"])
        runtime = json.loads(runtime_path.read_text())
        runtime["binding"]["current"] = source
        runtime["inputs"]["current_entry_inventory"] = _descriptor(operations_path)
        runtime.pop("content_fingerprint")
        runtime["content_fingerprint"] = driver._canonical_sha256(runtime)
        _write(runtime_path, runtime)
        plan["inputs"]["runtime_manifest"] = _descriptor(runtime_path)
    candidate_path = Path(plan["inputs"]["candidate_behavior"]["path"])
    candidate = json.loads(candidate_path.read_text())
    candidate.update(
        release_version="2.4.6",
        release_binding=identity,
        business_evidence=current["business_evidence"],
    )
    candidate["signed_gui_input_binding"] = {
        "candidate_fixture": plan["inputs"]["fixture_manifest"],
        "runtime_required_manifest": plan["inputs"]["runtime_manifest"],
        "operation_manifest": plan["inputs"]["operation_manifest"],
    }
    _write(candidate_path, candidate)
    plan["inputs"]["candidate_behavior"] = _descriptor(candidate_path)
    _write(plan_path, plan)
    return {
        "signed_path": signed_path,
        "scenario": scenario_path,
        "gate": gate_path,
        "identity": identity,
        "source": source,
        "current": current,
        "plan_path": plan_path,
        "challenge": challenge,
        "plan": plan,
        "release": release,
    }


def _load(fixture: dict):
    return driver.load_plan(
        plan_path=fixture["plan_path"],
        expected_sha256=_descriptor(fixture["plan_path"])["sha256"],
        challenge=fixture["challenge"],
    )


def test_current_adapter_reopens_full_chain_and_preserves_all_actions(tmp_path: Path) -> None:
    fixture = _current_fixture(tmp_path)
    plan = _load(fixture)
    assert plan.binding == fixture["identity"]
    assert len(plan.binding) == 11
    assert {action["category"] for action in plan.actions} == set(driver.INNER_REQUIRED_CATEGORIES)
    assert len(plan.import_fixtures) == 11


def test_current_adapter_rejects_wrong_packaged_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import costflow

    fixture = _current_fixture(tmp_path)
    monkeypatch.setattr(driver.sys, "frozen", True, raising=False)
    monkeypatch.setattr(costflow, "__version__", "2.4.5")
    with pytest.raises(driver.SignedGuiAcceptanceError, match="current_packaged_version_mismatch"):
        _load(fixture)


@pytest.mark.parametrize("packaged_version", ["2.2.2", "2.4.6"])
def test_historical_v1_plan_only_accepts_matching_frozen_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, packaged_version: str
) -> None:
    import costflow

    path, sha256, challenge, _plan = _build_plan(tmp_path)
    monkeypatch.setattr(driver.sys, "frozen", True, raising=False)
    monkeypatch.setattr(costflow, "__version__", packaged_version)
    if packaged_version == "2.2.2":
        assert (
            driver.load_plan(plan_path=path, expected_sha256=sha256, challenge=challenge).binding[
                "release_version"
            ]
            == packaged_version
        )
    else:
        with pytest.raises(
            driver.SignedGuiAcceptanceError, match="historical_packaged_version_mismatch"
        ):
            driver.load_plan(plan_path=path, expected_sha256=sha256, challenge=challenge)


@pytest.mark.parametrize(
    "mutation",
    [
        "version",
        "ready",
        "business_evidence",
        "acceptance_status",
        "execution_performed",
        "terminal_status",
    ],
)
def test_current_driver_rejects_contradictory_candidate_evidence(
    tmp_path: Path, mutation: str
) -> None:
    fixture = _current_fixture(tmp_path)
    path = Path(fixture["plan"]["inputs"]["candidate_behavior"]["path"])
    payload = json.loads(path.read_text())
    if mutation == "version":
        payload["release_version"] = "2.2.2"
    elif mutation == "ready":
        payload["ready"] = False
    elif mutation == "business_evidence":
        payload["business_evidence"]["gate"]["sha256"] = "9" * 64
    elif mutation == "execution_performed":
        payload[mutation] = False
    else:
        payload[mutation] = "UNVERIFIED"
    _write(path, payload)
    fixture["plan"]["inputs"]["candidate_behavior"] = _descriptor(path)
    _write(fixture["plan_path"], fixture["plan"])
    with pytest.raises(
        driver.SignedGuiAcceptanceError,
        match="candidate_behavior_not_green|current_candidate_business_evidence_mismatch",
    ):
        _load(fixture)
    with pytest.raises(
        ValueError, match="not signed-GUI ready|must bind executed BUSINESS evidence"
    ):
        generator.write_host_acceptance_script(
            output_path=tmp_path / "rejected.ps1",
            release_dir=fixture["release"],
            evidence_dir=tmp_path / "rejected-evidence",
            install_dir=tmp_path / "fresh-install",
            signed_build_manifest=fixture["signed_path"],
            release_version="2.4.6",
            expected_source=fixture["source"],
            business_scenario=fixture["scenario"],
            business_gate=fixture["gate"],
            **{label: Path(row["path"]) for label, row in fixture["plan"]["inputs"].items()},
        )
    assert not (tmp_path / "rejected.ps1").exists()


@pytest.mark.parametrize("mutation", ["production", "endpoint", "environment", "database"])
def test_current_v2_rejects_nonisolated_authority(tmp_path: Path, mutation: str) -> None:
    fixture = _current_fixture(tmp_path)
    endpoint = fixture["plan"]["candidate_endpoint"]
    if mutation == "production":
        endpoint["production"] = True
    elif mutation == "endpoint":
        endpoint["business_api_url"] = "https://api.costflowx.com/business-api"
    elif mutation == "environment":
        endpoint["environment"] = "production"
    else:
        endpoint["database_fingerprint"] = "9" * 64
    _write(fixture["plan_path"], fixture["plan"])
    with pytest.raises(
        driver.SignedGuiAcceptanceError,
        match="production_forbidden|not_loopback|environment_invalid|fingerprint_mismatch",
    ):
        _load(fixture)


@pytest.mark.parametrize("field", driver.RELEASE_BINDING_FIELDS)
def test_current_v2_requires_every_plan_identity_field(tmp_path: Path, field: str) -> None:
    fixture = _current_fixture(tmp_path)
    del fixture["plan"]["binding"][field]
    _write(fixture["plan_path"], fixture["plan"])
    with pytest.raises(
        driver.SignedGuiAcceptanceError,
        match="plan_binding_.*invalid|plan_binding_source_archive_path_missing",
    ):
        _load(fixture)


def test_unverified_terminal_receipt_cannot_be_promoted_to_business_gate(tmp_path: Path) -> None:
    fixture = _current_fixture(tmp_path)
    gate = json.loads(fixture["gate"].read_text())
    gate["terminal_status"] = "unverified"
    _write(fixture["gate"], gate)
    with pytest.raises(BusinessPerformanceBindingError, match="business_evidence_not_executed"):
        load_business_performance_binding(
            fixture["scenario"],
            fixture["gate"],
            expected_release_version="2.4.6",
            expected_source=fixture["source"],
        )


def test_current_adapter_rehashes_business_producer_inputs_at_process_load(tmp_path: Path) -> None:
    fixture = _current_fixture(tmp_path)
    scenario = json.loads(fixture["scenario"].read_text())
    Path(scenario["producer_inputs"]["migration_ledger"]["path"]).write_bytes(
        b"changed ledger fixture"
    )
    with pytest.raises(
        driver.SignedGuiAcceptanceError, match="producer_file_descriptor_mismatch:migration_ledger"
    ):
        _load(fixture)


@pytest.mark.parametrize("label", ["signed_build", "business_scenario", "business_gate"])
def test_current_adapter_rejects_missing_or_changed_prerequisite(
    tmp_path: Path, label: str
) -> None:
    fixture = _current_fixture(tmp_path)
    path = Path(fixture["plan"]["current_candidate_inputs"][label]["path"])
    path.write_text(path.read_text() + "\n")
    with pytest.raises(driver.SignedGuiAcceptanceError, match="size_mismatch|sha256_mismatch"):
        _load(fixture)
    del fixture["plan"]["current_candidate_inputs"][label]
    _write(fixture["plan_path"], fixture["plan"])
    with pytest.raises(
        driver.SignedGuiAcceptanceError, match="current_candidate_inputs_incomplete"
    ):
        _load(fixture)


@pytest.mark.parametrize("label", ["scenario", "gate"])
def test_unverified_binding_cannot_satisfy_executed_business_gate_even_with_green_flags(
    tmp_path: Path, label: str
) -> None:
    fixture = _current_fixture(tmp_path)
    path = fixture[label]
    payload = json.loads(path.read_text())
    payload.update(
        schema="costflow.product_business_evidence_binding.v1",
        binding_verified=True,
        acceptance_status="unverified",
        execution_performed=False,
    )
    _write(path, payload)
    with pytest.raises(BusinessPerformanceBindingError, match="business_evidence_not_executed"):
        load_business_performance_binding(
            fixture["scenario"],
            fixture["gate"],
            expected_release_version="2.4.6",
            expected_source=fixture["source"],
        )
    with pytest.raises(driver.SignedGuiAcceptanceError, match="business_evidence_not_executed"):
        generator._load_signed_build_manifest(
            fixture["signed_path"],
            release_dir=fixture["release"],
            release_version="2.4.6",
            expected_source=fixture["source"],
            business_scenario=fixture["scenario"],
            business_gate=fixture["gate"],
        )


def test_historical_runner_also_rejects_unverified_business_binding_artifact(
    tmp_path: Path,
) -> None:
    scenario, gate, identity = _business_inputs(tmp_path)
    payload = json.loads(gate.read_text())
    payload["schema"] = "costflow.product_business_evidence_binding.v1"
    _write(gate, payload)
    with pytest.raises(product_runner.EvidenceError, match="not executed"):
        product_runner.bind_formal_business_evidence(
            scenario, gate, expected_source={field: identity[field] for field in ("commit", "tree")}
        )


@pytest.mark.parametrize(
    "mutation", ["unsupported_version", "legacy_schema", "source", "waiver", "candidate_binding"]
)
def test_current_adapter_rejects_unsupported_stale_and_waived_bindings(
    tmp_path: Path, mutation: str
) -> None:
    fixture = _current_fixture(tmp_path)
    plan = fixture["plan"]
    if mutation == "unsupported_version":
        plan["release_version"] = "2.4.7"
    elif mutation == "legacy_schema":
        plan["schema"] = driver.PLAN_SCHEMA
    elif mutation == "source":
        plan["binding"]["commit"] = "9" * 40
    elif mutation == "waiver":
        signed = json.loads(fixture["signed_path"].read_text())
        signed["full_gate"] = {
            "status": "waived",
            "authority": "explicit_product_owner_instruction",
            "reason": "fixture",
        }
        _write(fixture["signed_path"], signed)
        plan["current_candidate_inputs"]["signed_build"] = _descriptor(fixture["signed_path"])
    else:
        candidate_path = Path(plan["inputs"]["candidate_behavior"]["path"])
        candidate = json.loads(candidate_path.read_text())
        candidate["release_binding"]["oracle_profile_hash"] = "9" * 64
        _write(candidate_path, candidate)
        plan["inputs"]["candidate_behavior"] = _descriptor(candidate_path)
    _write(fixture["plan_path"], plan)
    with pytest.raises(driver.SignedGuiAcceptanceError):
        _load(fixture)


def test_current_host_generator_retains_signature_checks_and_unverified_windows_gates(
    tmp_path: Path,
) -> None:
    fixture = _current_fixture(tmp_path)
    paths = {label: Path(row["path"]) for label, row in fixture["plan"]["inputs"].items()}
    script = generator.write_host_acceptance_script(
        output_path=tmp_path / "acceptance.ps1",
        release_dir=fixture["release"],
        evidence_dir=tmp_path / "evidence",
        install_dir=tmp_path / "isolated-install",
        signed_build_manifest=fixture["signed_path"],
        release_version="2.4.6",
        expected_source=fixture["source"],
        business_scenario=fixture["scenario"],
        business_gate=fixture["gate"],
        **paths,
    )
    text = script.read_text()
    assert driver.CURRENT_PLAN_SCHEMA in text
    assert driver.CURRENT_PROCESS_RECEIPT_SCHEMA in text
    assert "costflow.signed_gui_acceptance.v2" in text
    assert "Get-AuthenticodeSignature" in text
    assert "'Valid'" in text
    assert "signed GUI random challenge response mismatch" in text
    assert "$result.gui_scope_passed = $ready" in text
    assert "$result.ready = $false" in text
    assert "$result.terminal_status = 'unverified'" in text
    assert "param([string]$AcceptanceConfirmation)" in text
    assert "exact signed GUI execution approval is required" in text
    assert "current signed GUI install root must be absent" in text
    assert "current signed GUI evidence already exists" in text
    assert "current signed GUI host has pre-existing CostFlow processes" in text
    assert "[guid]::NewGuid()" in text
    assert "Remove-Item -LiteralPath $portableRoot" not in text
    for name in (
        "fresh_install_interactive",
        "upgrade",
        "automatic_update",
        "cancellation",
        "launch_interactive",
        "uninstall",
        "rollback",
    ):
        assert f"{name}='unverified'" in text
    for field in driver.RELEASE_BINDING_FIELDS:
        assert field in text
    assert "CostFlow-2.2.2-Portable" not in text
    assert "Assert-FileHash '" + str(fixture["scenario"]) in text
    with pytest.raises(ValueError, match="Sandbox mapping is unavailable"):
        generator.write_wsb_config(
            output_path=tmp_path / "unavailable.wsb",
            signed_build_manifest=fixture["signed_path"],
            release_version="2.4.6",
            **paths,
        )
    assert not (tmp_path / "unavailable.wsb").exists()


def test_current_generator_rejects_portable_package_image_drift(tmp_path: Path) -> None:
    fixture = _current_fixture(tmp_path)
    signed = json.loads(fixture["signed_path"].read_text())
    portable = next(row for row in signed["assets"] if row["label"] == "portable")
    with zipfile.ZipFile(portable["path"], "w") as archive:
        archive.writestr("current/CostFlow.exe", b"different executable")
    portable.update(_descriptor(Path(portable["path"]), size_key="bytes"))
    _write(fixture["signed_path"], signed)
    with pytest.raises(ValueError, match="executable mismatch"):
        generator._load_signed_build_manifest(
            fixture["signed_path"],
            release_dir=fixture["release"],
            release_version="2.4.6",
            expected_source=fixture["source"],
            business_scenario=fixture["scenario"],
            business_gate=fixture["gate"],
        )
