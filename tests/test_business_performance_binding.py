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


def _business_inputs(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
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
        "release_version": "2.2.2",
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
    producer_inputs = {
        key: _descriptor(path) for key, path in files.items()
    }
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
    assert result["business_evidence"]["producer_inputs"] == dict(
        sorted(producer_files.items())
    )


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
