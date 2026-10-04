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


def _coordinated_coverage():
    data = _coverage()
    start = NOW - timedelta(hours=2)
    boundary_start = start + timedelta(minutes=1)
    boundary_end = boundary_start + timedelta(seconds=5)
    epoch_id = "b" * 64
    data["capture"] = {
        "started_at": start.isoformat(),
        "completed_at": NOW.isoformat(),
        "mode": "coordinated_snapshots",
        "maximum_capture_seconds": 7200,
        "all_writers_quiesced": False,
        "scope_inventory_sha256": "4" * 64,
        "coordinated": {
            "common_epoch": {
                "id_sha256": epoch_id,
                "boundary_started_at": boundary_start.isoformat(),
                "boundary_completed_at": boundary_end.isoformat(),
                "writers_fenced": True,
                "transactions_drained": True,
                "readback_sha256": "c" * 64,
            },
            "database_snapshots": {},
            "globals_control_plane": {
                "fence_started_at": start.isoformat(),
                "fence_released_at": (boundary_end + timedelta(seconds=1)).isoformat(),
                "captured_at": boundary_start.isoformat(),
                "metadata_writes_fenced": True,
                "readback_sha256": "c" * 64,
                **{name + "_sha256": data["components"][name]["sha256"]
                   for name in ("globals", "configuration", "image_inventory")},
            },
            "files": {
                "mode": "immutable_versioned",
                "common_epoch_sha256": epoch_id,
                "epoch_established_at": boundary_start.isoformat(),
                "files_sha256": data["components"]["files"]["sha256"],
                "attachments_sha256": data["components"]["attachments"]["sha256"],
                "readback_sha256": "c" * 64,
            },
            "sequences": {},
        },
    }
    facts = data["capture"]["coordinated"]
    for index, (name, descriptor) in enumerate(data["databases"].items(), 1):
        snapshot_id = str(index) * 64
        imported = {
            "database": name,
            "snapshot_id_sha256": snapshot_id,
            "imported_at": (boundary_end + timedelta(seconds=2)).isoformat(),
            "completed_at": NOW.isoformat(),
            "artifact_sha256": descriptor["sha256"],
            "import_readback_sha256": "c" * 64,
        }
        facts["database_snapshots"][name] = {
            "database": name,
            "snapshot_id_sha256": snapshot_id,
            "exported_at": (boundary_start + timedelta(seconds=index)).isoformat(),
            "exporter_closed_at": (boundary_end + timedelta(seconds=4)).isoformat(),
            "export_readback_sha256": "c" * 64,
            "dump": {**imported, "snapshot_option_applied": True},
            "oracle": {
                **imported,
                "independently_captured": True,
                "imported_before_first_query": True,
            },
        }
        facts["sequences"][name] = {
            "database": name,
            "mode": "fenced_capture",
            "common_epoch_sha256": epoch_id,
            "captured_at": (boundary_start + timedelta(seconds=index)).isoformat(),
            "artifact": {"sha256": "d" * 64, "bytes": 50, "readback_verified": True},
            "restore_policy": "restore_fenced_values_after_dump",
            "restore_policy_sha256": "e" * 64,
            "readback_sha256": "c" * 64,
        }
    return data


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


@pytest.mark.parametrize("file_mode", ["immutable_versioned", "existing_file_snapshot"])
def test_coordinated_capture_releases_boundary_before_long_dump_completes(tmp_path, file_mode):
    data = _coordinated_coverage()
    data["capture"]["coordinated"]["files"]["mode"] = file_mode
    result = _validate(*_save(tmp_path, data))
    assert result["coverage_contract_validated"] is True
    assert result["external_assertions_verified"] is False
    assert result["production_restore_accepted"] is False


def test_coordinated_recent_completion_cannot_hide_stale_epoch(tmp_path):
    data = _coordinated_coverage()
    capture = data["capture"]
    original_start = datetime.fromisoformat(capture["started_at"])
    new_start = NOW - timedelta(hours=27)
    shift = new_start - original_start
    capture["started_at"] = new_start.isoformat()
    capture["completed_at"] = (NOW - timedelta(hours=2)).isoformat()
    capture["maximum_capture_seconds"] = 26 * 3600

    def shift_timestamps(record):
        for key, value in record.items():
            if isinstance(value, dict):
                shift_timestamps(value)
            elif key.endswith("_at"):
                record[key] = (datetime.fromisoformat(value) + shift).isoformat()

    shift_timestamps(capture["coordinated"])
    with pytest.raises(StagingBindingError, match="^recovery_epoch_stale$"):
        _validate(*_save(tmp_path, data))


def test_coordinated_capture_must_fit_its_reviewed_duration_policy(tmp_path):
    data = _coordinated_coverage()
    data["capture"]["maximum_capture_seconds"] = 7199
    with pytest.raises(StagingBindingError, match="^recovery_capture_window$"):
        _validate(*_save(tmp_path, data))


@pytest.mark.parametrize("maximum", [None, False, 0, 26 * 3600 + 1, "7200"])
def test_coordinated_capture_requires_bounded_integer_duration_policy(tmp_path, maximum):
    data = _coordinated_coverage()
    data["capture"]["maximum_capture_seconds"] = maximum
    with pytest.raises(StagingBindingError, match="^recovery_capture_policy$"):
        _validate(*_save(tmp_path, data))


@pytest.mark.parametrize(
    "case,code",
    [
        ("missing_facts", "capture"),
        ("integer_quiescence", "consistency"),
        ("missing_database", "database_snapshots"),
        ("extra_database", "database_snapshots"),
        ("wrong_export_database", "snapshot_database"),
        ("wrong_dump_database", "snapshot_database"),
        ("wrong_oracle_database", "snapshot_database"),
        ("shared_cross_database_snapshot", "snapshot_database"),
        ("wrong_dump_snapshot", "snapshot_binding"),
        ("wrong_oracle_snapshot", "snapshot_binding"),
        ("wrong_dump_artifact", "snapshot_artifact"),
        ("wrong_business_oracle_artifact", "snapshot_artifact"),
        ("missing_oracle", "database_snapshot"),
        ("dump_omitted_option", "snapshot_import"),
        ("oracle_queried_before_import", "snapshot_import"),
        ("oracle_derived_from_dump", "snapshot_import"),
        ("export_outside_boundary", "snapshot_lifecycle"),
        ("dump_import_after_exporter_closed", "snapshot_lifecycle"),
        ("oracle_import_after_exporter_closed", "snapshot_lifecycle"),
        ("oracle_import_before_export", "snapshot_lifecycle"),
        ("missing_export_readback", "snapshot_export"),
        ("writers_not_fenced", "common_epoch"),
        ("transactions_not_drained", "common_epoch"),
        ("globals_not_fenced", "control_plane"),
        ("globals_fence_released_before_boundary", "control_plane"),
        ("wrong_globals_artifact", "control_plane_binding"),
        ("wrong_file_epoch", "file_epoch"),
        ("live_files", "file_epoch"),
        ("file_epoch_after_boundary", "file_epoch"),
        ("wrong_files_artifact", "file_epoch_binding"),
        ("missing_sequence_database", "sequences"),
        ("sequence_assumed_mvcc", "sequence_capture"),
        ("sequence_after_boundary", "sequence_capture"),
        ("wrong_sequence_database", "sequence_capture"),
        ("wrong_sequence_epoch", "sequence_capture"),
        ("missing_sequence_policy", "sequence_capture"),
        ("unverified_sequence", "sequence_artifact"),
        ("sequence_not_restored_after_dump", "sequence_capture"),
    ],
)
def test_coordinated_capture_fails_closed_on_missing_or_conflicting_facts(tmp_path, case, code):
    data = _coordinated_coverage()
    capture = data["capture"]
    facts = capture["coordinated"]
    snapshot = facts["database_snapshots"]["postgres"]
    boundary = facts["common_epoch"]
    sequence = facts["sequences"]["postgres"]
    if case == "missing_facts":
        capture.pop("coordinated")
    elif case == "integer_quiescence":
        capture["all_writers_quiesced"] = 0
    elif case == "missing_database":
        facts["database_snapshots"].pop("_supabase")
    elif case == "extra_database":
        facts["database_snapshots"]["other"] = snapshot
    elif case == "wrong_export_database":
        snapshot["database"] = "_supabase"
    elif case in {"wrong_dump_database", "wrong_oracle_database"}:
        snapshot[case.split("_")[1]]["database"] = "_supabase"
    elif case == "shared_cross_database_snapshot":
        other = facts["database_snapshots"]["_supabase"]
        for record in (other, other["dump"], other["oracle"]):
            record["snapshot_id_sha256"] = snapshot["snapshot_id_sha256"]
    elif case in {"wrong_dump_snapshot", "wrong_oracle_snapshot"}:
        snapshot[case.split("_")[1]]["snapshot_id_sha256"] = "f" * 64
    elif case == "wrong_dump_artifact":
        snapshot["dump"]["artifact_sha256"] = "f" * 64
    elif case == "wrong_business_oracle_artifact":
        snapshot["oracle"]["artifact_sha256"] = "f" * 64
    elif case == "missing_oracle":
        snapshot.pop("oracle")
    elif case == "dump_omitted_option":
        snapshot["dump"]["snapshot_option_applied"] = False
    elif case == "oracle_queried_before_import":
        snapshot["oracle"]["imported_before_first_query"] = False
    elif case == "oracle_derived_from_dump":
        snapshot["oracle"]["independently_captured"] = False
    elif case == "export_outside_boundary":
        snapshot["exported_at"] = capture["started_at"]
    elif case in {"dump_import_after_exporter_closed", "oracle_import_after_exporter_closed"}:
        snapshot[case.split("_")[0]]["imported_at"] = snapshot["exporter_closed_at"]
    elif case == "oracle_import_before_export":
        snapshot["oracle"]["imported_at"] = capture["started_at"]
    elif case == "missing_export_readback":
        snapshot["export_readback_sha256"] = None
    elif case == "writers_not_fenced":
        boundary["writers_fenced"] = False
    elif case == "transactions_not_drained":
        boundary["transactions_drained"] = False
    elif case == "globals_not_fenced":
        facts["globals_control_plane"]["metadata_writes_fenced"] = False
    elif case == "globals_fence_released_before_boundary":
        facts["globals_control_plane"]["fence_released_at"] = capture["started_at"]
    elif case == "wrong_globals_artifact":
        facts["globals_control_plane"]["globals_sha256"] = "f" * 64
    elif case == "wrong_file_epoch":
        facts["files"]["common_epoch_sha256"] = "f" * 64
    elif case == "live_files":
        facts["files"]["mode"] = "live_copy"
    elif case == "file_epoch_after_boundary":
        facts["files"]["epoch_established_at"] = capture["completed_at"]
    elif case == "wrong_files_artifact":
        facts["files"]["files_sha256"] = "f" * 64
    elif case == "missing_sequence_database":
        facts["sequences"].pop("_supabase")
    elif case == "sequence_assumed_mvcc":
        sequence["mode"] = "snapshot"
    elif case == "sequence_after_boundary":
        sequence["captured_at"] = capture["completed_at"]
    elif case == "wrong_sequence_database":
        sequence["database"] = "_supabase"
    elif case == "wrong_sequence_epoch":
        sequence["common_epoch_sha256"] = "f" * 64
    elif case == "missing_sequence_policy":
        sequence.pop("restore_policy_sha256")
    elif case == "unverified_sequence":
        sequence["artifact"]["readback_verified"] = False
    elif case == "sequence_not_restored_after_dump":
        sequence["restore_policy"] = "use_dump_values"
    with pytest.raises(StagingBindingError, match="^recovery_" + code + "$"):
        _validate(*_save(tmp_path, data))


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


def test_preopened_coverage_bytes_skip_path_access_and_keep_all_validation(tmp_path, monkeypatch):
    data = _coordinated_coverage()
    raw = json.dumps(data).encode("utf-8")
    expected_hash = hashlib.sha256(raw).hexdigest()
    path = tmp_path / "must-not-be-opened.json"

    def forbidden(*_args, **_kwargs):
        raise AssertionError("preopened coverage must not touch the path")

    monkeypatch.setattr(Path, "is_symlink", forbidden)
    monkeypatch.setattr(Path, "stat", forbidden)
    monkeypatch.setattr(Path, "read_bytes", forbidden)

    def validate_raw(value, expected=expected_hash):
        return validate_recovery_coverage(
            path, expected_sha256=expected, source_fingerprint_sha256=SOURCE,
            dump_sha256=DUMP, canonical_snapshot_sha256=ORACLE, now=NOW, raw_bytes=value,
        )

    assert validate_raw(raw)["coverage_contract_validated"] is True
    with pytest.raises(StagingBindingError, match="^recovery_manifest_sha256$"):
        validate_raw(raw + b" ")
    for invalid in (bytearray(raw), raw.decode("utf-8"), b"x" * (1024 * 1024 + 1)):
        with pytest.raises(StagingBindingError, match="^recovery_manifest$"):
            validate_raw(invalid)
    data["capture"]["coordinated"]["sequences"]["postgres"]["mode"] = "mvcc_snapshot"
    invalid_raw = json.dumps(data).encode("utf-8")
    with pytest.raises(StagingBindingError, match="^recovery_sequence_capture$"):
        validate_raw(invalid_raw, hashlib.sha256(invalid_raw).hexdigest())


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
