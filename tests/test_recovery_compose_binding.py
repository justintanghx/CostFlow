from __future__ import annotations

import copy
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scripts.staging_restore_binding import (
    StagingBindingError,
    validate_recovery_coverage,
    validate_recovery_oracle_bindings,
)
from tests.test_recovery_coverage import (
    DUMP,
    NOW,
    ORACLE,
    SOURCE,
    _coordinated_coverage,
    _coverage,
    _oracle_inputs,
    _save,
    ops,
)


def _chain(count=25):
    result = []
    for index in range(count):
        raw = f"services: {{}} # synthetic override {index}\n".encode()
        result.append({"path": f"/synthetic/compose/{index:02}.yml", "bytes": len(raw),
                       "sha256": hashlib.sha256(raw).hexdigest()})
    return result


def _check(data, expected=None):
    raw = json.dumps(data).encode()
    return validate_recovery_coverage(
        Path("/unopened-coverage.json"), raw_bytes=raw,
        expected_sha256=hashlib.sha256(raw).hexdigest(), source_fingerprint_sha256=SOURCE,
        dump_sha256=DUMP, canonical_snapshot_sha256=ORACLE, now=NOW,
        expected_compose_chain=expected,
    )


@pytest.mark.parametrize("mode", ["maintenance_window", "coordinated_snapshots"])
def test_compose_binding_is_explicit_offline_and_never_production(monkeypatch, mode):
    data = _coverage() if mode == "maintenance_window" else _coordinated_coverage()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("preopened Compose comparison must not read files or invoke a target")

    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(Path, "stat", forbidden)
    monkeypatch.setattr(ops.subprocess, "run", forbidden)
    legacy = _check(data)
    data["compose_chain"] = _chain()
    unbound = _check(data)
    bound = _check(data, _chain())
    assert legacy["compose_chain_bound_to_expected"] is False
    assert unbound["compose_chain_bound_to_expected"] is False
    assert bound["compose_chain_bound_to_expected"] is True
    for result in (legacy, unbound, bound):
        assert result["coverage_contract_validated"] is True
        assert result["external_assertions_verified"] is False
        assert result["production_restore_accepted"] is False
        assert "compose_chain" not in result


@pytest.mark.parametrize("case", ["absent", "old20", "extra", "reorder", "path", "bytes", "sha256"])
def test_independent_compose_expectation_rejects_manifest_drift(case):
    expected = _chain()
    data = _coverage()
    data["compose_chain"] = copy.deepcopy(expected)
    if case == "absent":
        data.pop("compose_chain")
    elif case == "old20":
        data["compose_chain"] = data["compose_chain"][:20]
    elif case == "extra":
        data["compose_chain"].append(_chain(26)[-1])
    elif case == "reorder":
        data["compose_chain"][1:3] = reversed(data["compose_chain"][1:3])
    elif case == "path":
        data["compose_chain"][1]["path"] = "/synthetic/compose/other.yml"
    elif case == "bytes":
        data["compose_chain"][1]["bytes"] += 1
    else:
        data["compose_chain"][1]["sha256"] = "b" * 64
    # Rehashing a coherent declaration does not bind it to the independent chain.
    assert _check(data)["compose_chain_bound_to_expected"] is False
    with pytest.raises(StagingBindingError, match="^recovery_compose_chain_binding$"):
        _check(data, expected)


@pytest.mark.parametrize("side", ["manifest", "expected"])
@pytest.mark.parametrize("case", ["empty", "not_list", "extra_field", "bool_bytes", "zero_bytes",
                                  "invalid_sha", "unsafe_path", "duplicate_path"])
def test_compose_descriptors_are_closed_and_fail_closed(side, case):
    data = _coverage()
    data["compose_chain"] = _chain()
    changed = _chain()
    if case == "empty":
        changed = []
    elif case == "not_list":
        changed = {"PRIVATE_SENTINEL_NEVER_PRINT": "invalid"}
    elif case == "extra_field":
        changed[0]["PRIVATE_SENTINEL_NEVER_PRINT"] = "invalid"
    elif case == "bool_bytes":
        changed[0]["bytes"] = True
    elif case == "zero_bytes":
        changed[0]["bytes"] = 0
    elif case == "invalid_sha":
        changed[0]["sha256"] = "PRIVATE_SENTINEL_NEVER_PRINT"
    elif case == "unsafe_path":
        changed[0]["path"] = "/synthetic/../PRIVATE_SENTINEL_NEVER_PRINT.yml"
    else:
        changed[-1] = copy.deepcopy(changed[0])
    if side == "manifest":
        data["compose_chain"] = changed
    field = "compose_chain" if side == "manifest" else "compose_chain_binding"
    with pytest.raises(StagingBindingError, match="^recovery_" + field + "$") as caught:
        _check(data, changed if side == "expected" else None)
    assert "PRIVATE_SENTINEL" not in str(caught.value)


@pytest.mark.parametrize("case", ["current", "old20", "null", "empty", "invalid_json",
                                  "duplicate_key", "no_manifest", "remote_operation"])
def test_offline_cli_compares_existing_compose_descriptors(tmp_path, monkeypatch, capsys, case):
    data = _coverage(datetime.now(UTC))
    data["compose_chain"] = _chain(20 if case == "old20" else 25)
    path, digest = _save(tmp_path, data)
    expected = json.dumps(_chain())
    if case == "null":
        expected = "null"
    elif case in {"empty", "no_manifest"}:
        expected = ""
    elif case == "invalid_json":
        expected = "{PRIVATE_SENTINEL_NEVER_PRINT}"
    elif case == "duplicate_key":
        expected = expected.replace('"bytes":', '"bytes":1,"bytes":', 1)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("offline Compose arguments must never enter the remote branch")

    monkeypatch.setattr(ops, "_parse_env", forbidden)
    monkeypatch.setattr(ops, "_remote", forbidden)
    monkeypatch.setattr(ops, "build_report", forbidden)
    monkeypatch.setattr(ops.subprocess, "run", forbidden)
    arguments = ["--expected-compose-chain", expected]
    if case != "no_manifest":
        arguments += ["--recovery-coverage-manifest", str(path),
                      "--expected-recovery-coverage-sha256", digest,
                      "--expected-source-fingerprint-sha256", SOURCE,
                      "--expected-dump-sha256", DUMP,
                      "--expected-canonical-snapshot-sha256", ORACLE]
    if case == "remote_operation":
        arguments += ["--run-restore-drill"]
    code = ops.main(arguments)
    output = capsys.readouterr().out
    assert "PRIVATE_SENTINEL" not in output
    if case == "current":
        assert code == 0
        result = json.loads(output)
        assert result["compose_chain_bound_to_expected"] is True
        assert result["production_restore_accepted"] is False
        assert result["external_assertions_verified"] is False
    else:
        assert code == 2
        assert output.strip() == {
            "no_manifest": "recovery_coverage_manifest_required",
            "remote_operation": "recovery_offline_validation_cannot_request_remote_operations",
        }.get(case, "recovery_compose_chain_binding")


@pytest.mark.parametrize("mode", ["maintenance_window", "coordinated_snapshots"])
def test_oracle_preflight_keeps_independent_ordered_compose_binding(tmp_path, monkeypatch, mode):
    inputs = _oracle_inputs(tmp_path, mode)
    inputs["coverage"]["compose_chain"] = _chain()
    source = json.dumps(inputs["projection"]).encode()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("preopened oracle comparison must not read files or invoke a target")

    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(ops.subprocess, "run", forbidden)

    def bind():
        raw = json.dumps(inputs["coverage"]).encode()
        return validate_recovery_oracle_bindings(
            inputs["path"], raw_bytes=raw, expected_sha256=hashlib.sha256(raw).hexdigest(),
            source_fingerprint_sha256=SOURCE, dump_sha256=DUMP, canonical_snapshot_sha256=ORACLE,
            business_manifest_sha256=inputs["business_sha"], expected_capture_sha256=inputs["capture_sha"],
            expected_database_names=inputs["databases"], artifact_bindings=inputs["artifacts"],
            source_oracle_projection=source, expected_projection_sha256=hashlib.sha256(source).hexdigest(),
            restore_oracles=inputs["planned"], now=NOW, expected_compose_chain=_chain(),
        )

    result = bind()
    assert result["compose_chain_bound_to_expected"] is True
    assert result["capture_authenticity_verified"] is False
    assert result["resident_artifact_contents_verified"] is False
    assert result["production_restore_accepted"] is False
    inputs["coverage"]["compose_chain"] = inputs["coverage"]["compose_chain"][:20]
    with pytest.raises(StagingBindingError, match="^recovery_compose_chain_binding$"):
        bind()
