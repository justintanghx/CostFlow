from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from business_api.performance_evidence_binding import (
    BusinessPerformanceBindingError,
    load_business_performance_binding,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _descriptor(path: Path) -> dict[str, object]:
    return {
        "path": str(path.resolve()),
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
    }


def _canonical_hash(value: object) -> str:
    raw = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _business_inputs(
    tmp_path: Path, *, release_version: str = "2.2.2"
) -> tuple[Path, Path, dict[str, str]]:
    files: dict[str, Path] = {}
    for name in (
        "canonical_raw",
        "source_archive",
        "canonical_snapshot",
        "migration_ledger",
        "fixture_manifest",
        "runtime_manifest",
    ):
        path = tmp_path / f"{name}.json"
        path.write_text(f'{{"input":"{name}"}}\n', encoding="utf-8")
        files[name] = path

    legacy = tmp_path / "legacy.db"
    legacy.write_bytes(b"db")
    wal = Path(f"{legacy}-wal")
    wal.write_bytes(b"wal")
    shm = Path(f"{legacy}-shm")
    shm.write_bytes(b"shm")
    legacy_components = {
        "db": _descriptor(legacy),
        "wal": _descriptor(wal),
        "shm": _descriptor(shm),
    }
    release_identity = {
        "release_version": release_version,
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": str(files["source_archive"].resolve()),
        "source_archive_sha256": _sha256(files["source_archive"]),
        "migration_ledger_hash": _sha256(files["migration_ledger"]),
        "canonical_snapshot_sha256": _sha256(files["canonical_snapshot"]),
        "fixture_manifest_sha256": _sha256(files["fixture_manifest"]),
        "runtime_manifest_sha256": _sha256(files["runtime_manifest"]),
        "oracle_profile_hash": "c" * 64,
        "database_fingerprint": "d" * 64,
    }
    producer_inputs = {key: _descriptor(path) for key, path in files.items()}
    producer_inputs.update(
        {
            "recognition_root": {
                "path": str(tmp_path / "recognition"),
                "profile_id": "recognition_2_1_27",
                "version": "2.1.27",
                "commit": "e" * 40,
                "tree": "f" * 40,
            },
            "calculation_root": {
                "path": str(tmp_path / "calculation"),
                "profile_id": "calculation_2_2_0_p1",
                "version": "2.2.0",
                "commit": "1" * 40,
                "tree": "2" * 40,
                "tag": "v2.2.0-phase9",
            },
            "oracle_profile_hash": release_identity["oracle_profile_hash"],
            "legacy_oracle_db": {
                "schema_version": "costflow.sqlite_wal_triplet.v1",
                "components": legacy_components,
                "binding_sha256": _canonical_hash(legacy_components),
            },
            "operation_inputs": {"schema": "operation-inputs.v1"},
            "runtime_scope": {"schema": "runtime-scope.v1"},
        }
    )
    scenario = {
        "all_active_source": True,
        "active_source_manifest": {
            "record_count": 30_685,
            "source_counts": {
                "speed_lark": 24_295,
                "payment_lark": 2_770,
                "ramp": 3_620,
            },
            "content_hash": "3" * 64,
        },
        "release_identity": release_identity,
        "producer_inputs": producer_inputs,
    }
    scenario_path = tmp_path / "scenario.json"
    scenario_path.write_text(json.dumps(scenario), encoding="utf-8")
    gate = {
        "gate": "BUSINESS_SEMANTIC_PARITY_GATE",
        "ready": True,
        "release_identity": release_identity,
        "matrix": {"ready": True},
        "leaf_multiset": {"ready": True},
        "operation_differences": [],
        "view_differences": [],
        "uncovered": [],
        "unauthorized_changes": 0,
    }
    gate_path = tmp_path / "gate.json"
    gate_path.write_text(json.dumps(gate), encoding="utf-8")
    return scenario_path, gate_path, release_identity


def test_business_binding_rehashes_scenario_gate_and_every_producer_file(
    tmp_path: Path,
) -> None:
    scenario, gate, release_identity = _business_inputs(tmp_path)

    result = load_business_performance_binding(scenario, gate)

    assert result["binding"] == release_identity
    assert result["business_evidence"]["scenario"] == _descriptor(scenario)
    assert result["business_evidence"]["gate"] == _descriptor(gate)
    producer_files = result["host_validation"]["producer_files"]
    assert set(producer_files) == {
        "canonical_raw",
        "source_archive",
        "canonical_snapshot",
        "migration_ledger",
        "fixture_manifest",
        "runtime_manifest",
        "legacy_oracle_db.db",
        "legacy_oracle_db.wal",
        "legacy_oracle_db.shm",
    }
    assert all(Path(item["path"]).is_file() for item in producer_files.values())
    assert result["business_evidence"]["producer_inputs"] == dict(sorted(producer_files.items()))


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        ("gate_red", "business_gate_not_green"),
        ("gate_identity", "business_gate_identity_mismatch"),
        ("producer_tamper", "producer_file_descriptor_mismatch:canonical_snapshot"),
        ("missing_input", "producer_inputs_incomplete"),
    ],
)
def test_business_binding_fails_closed_on_red_drift_or_missing_proof(
    tmp_path: Path,
    mutation: str,
    error: str,
) -> None:
    scenario_path, gate_path, _identity = _business_inputs(tmp_path)
    scenario = json.loads(scenario_path.read_text(encoding="utf-8"))
    gate = json.loads(gate_path.read_text(encoding="utf-8"))
    if mutation == "gate_red":
        gate["matrix"]["ready"] = False
        gate_path.write_text(json.dumps(gate), encoding="utf-8")
    elif mutation == "gate_identity":
        gate["release_identity"]["tree"] = "9" * 40
        gate_path.write_text(json.dumps(gate), encoding="utf-8")
    elif mutation == "producer_tamper":
        Path(scenario["producer_inputs"]["canonical_snapshot"]["path"]).write_text(
            "tampered",
            encoding="utf-8",
        )
    else:
        scenario["producer_inputs"].pop("runtime_manifest")
        scenario_path.write_text(json.dumps(scenario), encoding="utf-8")

    with pytest.raises(BusinessPerformanceBindingError, match=error):
        load_business_performance_binding(scenario_path, gate_path)


def _current_binding(scenario: Path, gate: Path, **overrides):
    return load_business_performance_binding(
        scenario,
        gate,
        **{
            "expected_release_version": "2.4.6",
            "expected_source": {"commit": "a" * 40, "tree": "b" * 40},
            **overrides,
        },
    )


@pytest.mark.parametrize("release_version", ["2.4.6", "2.4.7-rc.1"])
def test_current_version_preserves_all_fields_and_rehashed_producer_files(tmp_path: Path, release_version) -> None:
    scenario, gate, identity = _business_inputs(tmp_path, release_version=release_version)
    result = _current_binding(scenario, gate, expected_release_version=release_version)
    assert result["binding"] == identity
    assert len(result["binding"]) == 11
    assert len(result["host_validation"]["producer_files"]) == 9
    with pytest.raises(BusinessPerformanceBindingError, match="business_release_identity_invalid"):
        load_business_performance_binding(scenario, gate)


@pytest.mark.parametrize("recovered_version,evidence_version", [
    ("2.4.7-rc.1", "2.4.6"), ("2.4.6", "2.4.7-rc.1"),
])
def test_equal_schema_does_not_make_product_evidence_versions_interchangeable(
    tmp_path, recovered_version, evidence_version,
):
    scenario, gate, _identity = _business_inputs(tmp_path, release_version=evidence_version)
    with pytest.raises(BusinessPerformanceBindingError, match="business_release_identity_invalid"):
        _current_binding(scenario, gate, expected_release_version=recovered_version)


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"expected_release_version": "2.4.7"}, "business_release_version_unsupported"),
        ({"expected_release_version": "2.2.2"}, "business_release_identity_invalid"),
        ({"expected_source": None}, "business_expected_source_required"),
        ({"expected_source": {"commit": "a" * 40}}, "business_expected_source_invalid"),
        ({"expected_source": {"commit": "z" * 40, "tree": "b" * 40}}, "business_expected_source_invalid"),
        ({"expected_source": {"commit": "9" * 40, "tree": "b" * 40}}, "business_source_identity_mismatch"),
    ],
)
def test_current_version_requires_explicit_supported_version_and_source(
    tmp_path: Path, overrides: dict, error: str
) -> None:
    scenario, gate, _identity = _business_inputs(tmp_path, release_version="2.4.6")
    with pytest.raises(BusinessPerformanceBindingError, match=error):
        _current_binding(scenario, gate, **overrides)


@pytest.mark.parametrize(
    "field",
    ["release_version", "commit", "tree", "source_archive_path", "source_archive_sha256",
     "migration_ledger_hash", "canonical_snapshot_sha256", "fixture_manifest_sha256",
     "runtime_manifest_sha256", "oracle_profile_hash", "database_fingerprint"],
)
@pytest.mark.parametrize("release_version", ["2.4.6", "2.4.7-rc.1"])
def test_current_version_rejects_each_missing_binding_field(tmp_path: Path, field: str, release_version) -> None:
    scenario, gate, _identity = _business_inputs(tmp_path, release_version=release_version)
    payload = json.loads(scenario.read_text())
    del payload["release_identity"][field]
    scenario.write_text(json.dumps(payload))
    with pytest.raises(BusinessPerformanceBindingError, match="business_release_identity_invalid"):
        _current_binding(scenario, gate, expected_release_version=release_version)


@pytest.mark.parametrize(
    "label", ["canonical_raw", "source_archive", "canonical_snapshot", "migration_ledger",
              "fixture_manifest", "runtime_manifest"]
)
@pytest.mark.parametrize("release_version", ["2.4.6", "2.4.7-rc.1"])
def test_current_version_rehashes_every_required_input(tmp_path: Path, label: str, release_version) -> None:
    scenario, gate, _identity = _business_inputs(tmp_path, release_version=release_version)
    payload = json.loads(scenario.read_text())
    Path(payload["producer_inputs"][label]["path"]).write_bytes(b"changed fixture input")
    with pytest.raises(BusinessPerformanceBindingError, match=f"producer_file_descriptor_mismatch:{label}"):
        _current_binding(scenario, gate, expected_release_version=release_version)


@pytest.mark.parametrize("mutation", ["red_gate", "gate_identity", "forged_hash", "missing_input", "oracle_hash"])
@pytest.mark.parametrize("release_version", ["2.4.6", "2.4.7-rc.1"])
def test_current_version_rejects_red_forged_and_incomplete_evidence(tmp_path: Path, mutation: str, release_version) -> None:
    scenario, gate, _identity = _business_inputs(tmp_path, release_version=release_version)
    payload = json.loads(scenario.read_text())
    gate_payload = json.loads(gate.read_text())
    if mutation == "red_gate":
        gate_payload["leaf_multiset"]["ready"] = False
    elif mutation == "gate_identity":
        gate_payload["release_identity"]["tree"] = "9" * 40
    elif mutation == "forged_hash":
        payload["release_identity"]["canonical_snapshot_sha256"] = "9" * 64
        gate_payload["release_identity"] = payload["release_identity"]
    elif mutation == "missing_input":
        del payload["producer_inputs"]["fixture_manifest"]
    else:
        payload["producer_inputs"]["oracle_profile_hash"] = "9" * 64
    scenario.write_text(json.dumps(payload))
    gate.write_text(json.dumps(gate_payload))
    with pytest.raises(BusinessPerformanceBindingError):
        _current_binding(scenario, gate, expected_release_version=release_version)


def test_current_product_binding_producer_and_revalidator_do_not_execute_acceptance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import phase9_product_behavior_runner as runner

    scenario, gate, identity = _business_inputs(tmp_path, release_version="2.4.6")
    source = {field: identity[field] for field in ("commit", "tree")}
    monkeypatch.setattr(runner, "_checkout_binding", lambda _root: source)
    monkeypatch.setattr(runner, "_require_clean_checkout", lambda _root: None)
    output = tmp_path / "fixture-binding.json"
    command = [
        "bind-business-evidence", "--release-version", "2.4.6",
        "--source-commit", identity["commit"], "--source-tree", identity["tree"],
        "--business-scenario", str(scenario), "--business-gate", str(gate), "--output", str(output),
    ]
    assert runner.main(command) == 0
    payload = json.loads(output.read_text())
    assert payload["schema"] == "costflow.product_business_evidence_binding.v1"
    assert payload["release_binding"] == identity
    assert payload["binding"] == source
    assert payload["binding_verified"] is True
    assert payload["acceptance_status"] == "unverified"
    assert payload["execution_performed"] is False
    assert "ready" not in payload
    kwargs = {
        "release_binding": payload["release_binding"],
        "business_evidence": payload["business_evidence"],
        "expected_source": {"commit": identity["commit"], "tree": identity["tree"]},
        "expected_release_version": "2.4.6",
    }
    assert runner.validate_formal_business_evidence(**kwargs) == identity
    before = output.read_bytes()
    assert runner.main(command) == 1
    assert output.read_bytes() == before
    payload["business_evidence"]["scenario"]["sha256"] = "9" * 64
    with pytest.raises(runner.EvidenceError, match="actual input bytes"):
        runner.validate_formal_business_evidence(**kwargs)
    scenario.write_text(scenario.read_text() + "\n")
    with pytest.raises(runner.EvidenceError, match="actual input bytes"):
        runner.validate_formal_business_evidence(**{**kwargs, "business_evidence": json.loads(before)["business_evidence"]})


def test_current_product_binding_producer_fails_closed_without_passing_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import phase9_product_behavior_runner as runner

    scenario, gate, identity = _business_inputs(tmp_path, release_version="2.4.6")
    monkeypatch.setattr(runner, "_checkout_binding", lambda _root: {"commit": "9" * 40, "tree": identity["tree"]})
    monkeypatch.setattr(runner, "_require_clean_checkout", lambda _root: None)
    output = tmp_path / "rejected-fixture-binding.json"
    assert runner.main([
        "bind-business-evidence", "--release-version", "2.4.6",
        "--source-commit", "9" * 40, "--source-tree", identity["tree"],
        "--business-scenario", str(scenario), "--business-gate", str(gate), "--output", str(output),
    ]) == 1
    payload = json.loads(output.read_text())
    assert payload["schema"] == "costflow.product_business_evidence_binding.v1"
    assert payload["ready"] is False
    assert "binding_verified" not in payload


@pytest.mark.parametrize("mutation", ["checkout_source", "dirty_source"])
def test_product_binding_producer_rejects_stale_or_dirty_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    from argparse import Namespace

    from scripts import phase9_product_behavior_runner as runner

    scenario, gate, identity = _business_inputs(tmp_path, release_version="2.4.6")
    source = {field: identity[field] for field in ("commit", "tree")}
    monkeypatch.setattr(runner, "_checkout_binding", lambda _root: source)

    def dirty(_root):
        raise runner.EvidenceError("checkout is dirty")

    monkeypatch.setattr(runner, "_require_clean_checkout", dirty)
    args = Namespace(
        source_commit="9" * 40 if mutation == "checkout_source" else identity["commit"],
        source_tree=identity["tree"], release_version="2.4.6",
        business_scenario=scenario, business_gate=gate,
    )
    with pytest.raises(runner.EvidenceError, match="actual checkout|dirty"):
        runner.prepare_business_evidence_binding(args)
