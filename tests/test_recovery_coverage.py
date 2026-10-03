from __future__ import annotations

import hashlib
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_ops_backup_restore_monitoring as ops  # noqa: E402

from scripts.staging_restore_binding import (  # noqa: E402
    StagingBindingError,
    validate_recovery_coverage,
)

NOW = datetime(2026, 10, 3, 10, tzinfo=UTC)
SOURCE = "1" * 64
DUMP = "2" * 64
ORACLE = "3" * 64


def _coverage(completed=NOW):
    data = json.loads((ROOT / "docs/recovery_coverage_manifest.template.json").read_text())
    data["source_fingerprint_sha256"] = SOURCE
    data["capture"].update(
        started_at=(completed - timedelta(minutes=5)).isoformat(),
        completed_at=completed.isoformat(),
        all_writers_quiesced=True,
        scope_inventory_sha256="4" * 64,
        quiescence_readback_sha256="5" * 64,
    )
    for group in (data["databases"], data["components"]):
        for descriptor in group.values():
            descriptor.update(sha256=DUMP, bytes=100, readback_verified=True)
    for service in data["services"].values():
        service.update(
            reference="synthetic/fixture@sha256:" + "6" * 64, image_id="sha256:" + "7" * 64
        )
    data["oracle"].update(
        independently_captured=True, canonical_snapshot_sha256=ORACLE, business_manifest_sha256=DUMP
    )
    data["private_transfer"].update(
        destination="existing_onedrive",
        owner_selection_sha256="8" * 64,
        client_side_encrypted=True,
        separate_key_custody=True,
        ciphertext={"sha256": "9" * 64, "bytes": 200, "readback_verified": True},
    )
    data["retention"].update(
        existing_policy_sha256="a" * 64, max_bytes=1000, max_days=7, quota_verified=True
    )
    return data


def _save(tmp_path, data):
    path = tmp_path / "coverage.json"
    path.write_text(json.dumps(data))
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def _validate(path, digest):
    return validate_recovery_coverage(
        path,
        expected_sha256=digest,
        source_fingerprint_sha256=SOURCE,
        dump_sha256=DUMP,
        canonical_snapshot_sha256=ORACLE,
        now=NOW,
    )


def test_coverage_contract_cannot_claim_external_or_production_acceptance(tmp_path):
    result = _validate(*_save(tmp_path, _coverage()))
    assert result["coverage_contract_validated"] is True
    assert result["external_assertions_verified"] is False
    assert result["production_restore_accepted"] is False
    assert result["database_count"] == 2 and result["service_count"] == 10


@pytest.mark.parametrize(
    "case,code",
    [
        ("source", "source"),
        ("unquiesced", "consistency"),
        ("online", "consistency"),
        ("long_window", "capture_window"),
        ("future", "stale"),
        ("stale", "stale"),
        ("missing_db", "databases"),
        ("wrong_dump", "dump"),
        ("partial_globals", "component_artifact"),
        ("missing_files", "components"),
        ("empty_attachments", "component_artifact"),
        ("missing_pooler", "services"),
        ("floating_pin", "image_pin"),
        ("different_worker", "worker_image_binding"),
        ("derived_oracle", "oracle"),
        ("integer_oracle", "oracle"),
        ("wrong_oracle", "oracle"),
        ("new_destination", "private_transfer"),
        ("plaintext", "private_transfer"),
        ("no_readback", "ciphertext"),
        ("key_with_bundle", "private_transfer"),
        ("unknown_quota", "retention_budget"),
        ("unbounded_days", "retention_budget"),
        ("oversize", "retention_budget"),
        ("secret_field", "shape"),
    ],
)
def test_incomplete_coverage_fails_with_field_only_errors(tmp_path, case, code):
    data = _coverage()
    if case == "source":
        data["source_fingerprint_sha256"] = "a" * 64
    elif case == "unquiesced":
        data["capture"]["all_writers_quiesced"] = False
    elif case == "online":
        data["capture"]["mode"] = "online"
    elif case == "long_window":
        data["capture"]["started_at"] = (NOW - timedelta(hours=2)).isoformat()
    elif case in {"future", "stale"}:
        data = _coverage(NOW + (timedelta(hours=1) if case == "future" else -timedelta(hours=27)))
    elif case == "missing_db":
        data["databases"].pop("_supabase")
    elif case == "wrong_dump":
        data["databases"]["postgres"]["sha256"] = "a" * 64
    elif case == "partial_globals":
        data["components"]["globals"]["readback_verified"] = False
    elif case == "missing_files":
        data["components"].pop("files")
    elif case == "empty_attachments":
        data["components"]["attachments"]["bytes"] = 0
    elif case == "missing_pooler":
        data["services"].pop("supavisor")
    elif case == "floating_pin":
        data["services"]["db"]["reference"] = "supabase/postgres:15.8.1.085"
    elif case == "different_worker":
        data["services"]["projection_job_executor"]["image_id"] = "sha256:" + "a" * 64
    elif case in {"derived_oracle", "integer_oracle"}:
        data["oracle"]["independently_captured"] = False if case == "derived_oracle" else 1
    elif case == "wrong_oracle":
        data["oracle"]["canonical_snapshot_sha256"] = "a" * 64
    elif case == "new_destination":
        data["private_transfer"]["destination"] = "new_paid_bucket"
    elif case == "plaintext":
        data["private_transfer"]["client_side_encrypted"] = False
    elif case == "no_readback":
        data["private_transfer"]["ciphertext"]["readback_verified"] = False
    elif case == "key_with_bundle":
        data["private_transfer"]["separate_key_custody"] = False
    elif case == "unknown_quota":
        data["retention"]["quota_verified"] = False
    elif case == "unbounded_days":
        data["retention"]["max_days"] = 999
    elif case == "oversize":
        data["retention"]["max_bytes"] = 199
    elif case == "secret_field":
        data["production_password"] = "PRIVATE_SENTINEL_NEVER_PRINT"
    with pytest.raises(StagingBindingError, match="^recovery_" + code + "$") as caught:
        _validate(*_save(tmp_path, data))
    assert "PRIVATE_SENTINEL" not in str(caught.value)


def test_coverage_hash_tamper_symlink_and_inert_template_fail(tmp_path):
    path, digest = _save(tmp_path, _coverage())
    path.write_text(path.read_text() + " ")
    with pytest.raises(StagingBindingError, match="manifest_sha256"):
        _validate(path, digest)
    link = tmp_path / "linked.json"
    link.symlink_to(path)
    with pytest.raises(StagingBindingError, match="recovery_manifest"):
        _validate(link, digest)
    template = ROOT / "docs/recovery_coverage_manifest.template.json"
    with pytest.raises(StagingBindingError):
        _validate(template, hashlib.sha256(template.read_bytes()).hexdigest())


def test_business_oracle_binding_must_equal_verifiers_expected_manifest(tmp_path):
    path, digest = _save(tmp_path, _coverage())
    with pytest.raises(StagingBindingError, match="business_oracle_binding"):
        validate_recovery_coverage(
            path,
            expected_sha256=digest,
            source_fingerprint_sha256=SOURCE,
            dump_sha256=DUMP,
            canonical_snapshot_sha256=ORACLE,
            business_manifest_sha256="a" * 64,
            now=NOW,
        )


def test_offline_ops_validation_never_reads_env_or_contacts_server(tmp_path, monkeypatch, capsys):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("offline validation must not read credentials or invoke server")

    monkeypatch.setattr(ops, "_parse_env", forbidden)
    monkeypatch.setattr(ops, "_remote", forbidden)
    path, digest = _save(tmp_path, _coverage(datetime.now(UTC)))
    args = [
        "--recovery-coverage-manifest",
        str(path),
        "--expected-recovery-coverage-sha256",
        digest,
        "--expected-source-fingerprint-sha256",
        SOURCE,
        "--expected-dump-sha256",
        DUMP,
        "--expected-canonical-snapshot-sha256",
        ORACLE,
    ]
    assert ops.main(args) == 0
    assert json.loads(capsys.readouterr().out)["production_restore_accepted"] is False
    assert ops.main([*args, "--run-restore-drill"]) == 2
    assert ops.main(["--expected-dump-sha256", DUMP]) == 2
