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
    recovery_capture_sha256,
    validate_recovery_coverage,
    validate_recovery_oracle_bindings,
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


@pytest.mark.parametrize("mode", ["maintenance_window", "coordinated_snapshots"])
def test_service_image_identity_binding_is_explicit_and_offline(tmp_path, monkeypatch, mode):
    data = _coverage() if mode == "maintenance_window" else _coordinated_coverage()
    raw = json.dumps(data).encode()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("preopened image binding must not read files or contact a target")

    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(Path, "stat", forbidden)
    monkeypatch.setattr(ops.subprocess, "run", forbidden)
    arguments = dict(
        expected_sha256=hashlib.sha256(raw).hexdigest(), source_fingerprint_sha256=SOURCE,
        dump_sha256=DUMP, canonical_snapshot_sha256=ORACLE, now=NOW, raw_bytes=raw,
    )
    unbound = validate_recovery_coverage(tmp_path / "unopened", **arguments)
    bound = validate_recovery_coverage(
        tmp_path / "unopened", **arguments,
        expected_service_image_ids={name: value["image_id"] for name, value in data["services"].items()},
    )
    assert unbound["service_image_ids_bound_to_expected"] is False
    assert bound["service_image_ids_bound_to_expected"] is True
    for result in (unbound, bound):
        assert result["coverage_contract_validated"] is True
        assert result["external_assertions_verified"] is False
        assert result["production_restore_accepted"] is False


@pytest.mark.parametrize("changed_services", [
    ("business_api", "projection_job_executor", "diagnostics_retention"),
    *((name,) for name in ("db", "auth", "kong", "rest", "supavisor", "admin_service", "ai_gateway")),
], ids=["application_services", "db", "auth", "kong", "rest", "supavisor", "admin_service", "ai_gateway"])
def test_consistently_stale_service_images_cannot_rebind_themselves(tmp_path, changed_services):
    data = _coverage()
    expected = {name: value["image_id"] for name, value in data["services"].items()}
    for name in changed_services:
        data["services"][name] = {
            "reference": "synthetic/old@sha256:" + "a" * 64, "image_id": "sha256:" + "b" * 64,
        }
    # Rehash the internally consistent stale record; its own hash cannot prove
    # equality with independently selected current deployment expectations.
    path, digest = _save(tmp_path, data)
    assert _validate(path, digest)["coverage_contract_validated"] is True
    with pytest.raises(StagingBindingError, match="^recovery_service_image_binding$"):
        validate_recovery_coverage(
            path, expected_sha256=digest, source_fingerprint_sha256=SOURCE,
            dump_sha256=DUMP, canonical_snapshot_sha256=ORACLE, now=NOW,
            expected_service_image_ids=expected,
        )


@pytest.mark.parametrize("case", ["missing", "extra", "empty", "list", "floating", "nonstring"])
def test_service_image_identity_requires_complete_valid_expected_inventory(tmp_path, case):
    data = _coverage()
    expected = {name: value["image_id"] for name, value in data["services"].items()}
    if case == "missing":
        expected.pop("auth")
    elif case == "extra":
        expected["PRIVATE_SENTINEL_NEVER_PRINT"] = "sha256:" + "7" * 64
    elif case == "empty":
        expected = {}
    elif case == "list":
        expected = list(expected)
    else:
        expected["auth"] = "PRIVATE_SENTINEL_NEVER_PRINT" if case == "floating" else 1
    path, digest = _save(tmp_path, data)
    with pytest.raises(StagingBindingError, match="^recovery_service_image_binding$") as caught:
        validate_recovery_coverage(
            path, expected_sha256=digest, source_fingerprint_sha256=SOURCE,
            dump_sha256=DUMP, canonical_snapshot_sha256=ORACLE, now=NOW,
            expected_service_image_ids=expected,
        )
    assert "PRIVATE_SENTINEL" not in str(caught.value)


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


@pytest.mark.parametrize("case", ["current", "stale", "incomplete", "duplicate", "malformed", "no_manifest"])
def test_offline_ops_can_bind_expected_service_image_ids(tmp_path, monkeypatch, capsys, case):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("offline image binding must not read credentials or invoke a server")

    monkeypatch.setattr(ops, "_parse_env", forbidden)
    monkeypatch.setattr(ops, "_remote", forbidden)
    monkeypatch.setattr(ops, "build_report", forbidden)
    monkeypatch.setattr(ops.subprocess, "run", forbidden)
    data = _coverage(datetime.now(UTC))
    expected = {name: value["image_id"] for name, value in data["services"].items()}
    if case == "stale":
        for name in ("business_api", "projection_job_executor", "diagnostics_retention"):
            data["services"][name]["image_id"] = "sha256:" + "b" * 64
    path, digest = _save(tmp_path, data)
    images = [part for name, value in sorted(expected.items())
              for part in ("--expected-service-image-id", name + "=" + value)]
    if case == "incomplete":
        images = images[:-2]
    elif case == "duplicate":
        images += ["--expected-service-image-id", "auth=" + expected["auth"]]
    elif case == "malformed":
        images[-1] = "PRIVATE_SENTINEL_NEVER_PRINT"
    arguments = [
        "--recovery-coverage-manifest", str(path), "--expected-recovery-coverage-sha256", digest,
        "--expected-source-fingerprint-sha256", SOURCE, "--expected-dump-sha256", DUMP,
        "--expected-canonical-snapshot-sha256", ORACLE,
    ]
    code = ops.main(images if case == "no_manifest" else [*arguments, *images])
    output = capsys.readouterr().out
    assert "PRIVATE_SENTINEL" not in output
    if case == "current":
        assert code == 0
        result = json.loads(output)
        assert result["service_image_ids_bound_to_expected"] is True
        assert result["production_restore_accepted"] is False
    else:
        assert code == 2
        assert output.strip() == ("recovery_coverage_manifest_required" if case == "no_manifest"
                                  else "recovery_service_image_binding")


def _sha(label):
    return hashlib.sha256(label.encode("ascii")).hexdigest()


def _oracle_inputs(tmp_path, mode):
    coverage = _coverage() if mode == "maintenance_window" else _coordinated_coverage()
    coverage["databases"]["_supabase"]["sha256"] = _sha("pooler_dump")
    for name, value in coverage["components"].items():
        value["sha256"] = _sha(name + "_artifact")
    business = coverage["components"]["business_oracle"]["sha256"]
    coverage["oracle"]["business_manifest_sha256"] = business
    source_sha = {name: business if name == "postgres" else _sha(name + "_source_oracle")
                  for name in coverage["databases"]}
    if mode == "coordinated_snapshots":
        facts = coverage["capture"]["coordinated"]
        for name, snapshot in facts["database_snapshots"].items():
            snapshot["dump"]["artifact_sha256"] = coverage["databases"][name]["sha256"]
            snapshot["oracle"]["artifact_sha256"] = source_sha[name]
        for name in ("globals", "configuration", "image_inventory"):
            facts["globals_control_plane"][name + "_sha256"] = coverage["components"][name]["sha256"]
        for name in ("files", "attachments"):
            facts["files"][name + "_sha256"] = coverage["components"][name]["sha256"]
    def oracle(name, source):
        return dict(sql_sha256=_sha(name + "_sql"), expected_stdout_sha256=_sha(name + "_stdout"),
                    source_sha256=source)
    planned = {"globals": oracle("globals", _sha("globals_source_oracle")),
               "databases": {name: oracle(name, source_sha[name]) for name in coverage["databases"]}}
    projection = {"origin":"source", "independently_captured":True,
                  "source_fingerprint_sha256":SOURCE,
                  "capture_sha256":recovery_capture_sha256(coverage["capture"]),
                  "globals":{**planned["globals"], "source_globals_sha256":coverage["components"]["globals"]["sha256"]},
                  "databases":{name:{**value, "dump_sha256":coverage["databases"][name]["sha256"]}
                               for name,value in planned["databases"].items()}}
    artifact_bindings = {group:{name:{key:value[key] for key in ("sha256","bytes")}
                               for name,value in coverage[group].items()}
                         for group in ("databases","components")}
    return dict(path=tmp_path / "coverage.json", coverage=coverage, projection=projection,
                artifacts=artifact_bindings, planned=planned, capture_sha=projection["capture_sha256"],
                business_sha=business, databases=sorted(coverage["databases"]))


def _bind_oracles(inputs, *, coverage_raw=None, projection_raw=None, expected_projection_sha=None,
                  expected_service_image_ids=None):
    raw = json.dumps(inputs["coverage"]).encode() if coverage_raw is None else coverage_raw
    source = json.dumps(inputs["projection"]).encode() if projection_raw is None else projection_raw
    return validate_recovery_oracle_bindings(inputs["path"], expected_sha256=hashlib.sha256(raw).hexdigest(),
        source_fingerprint_sha256=SOURCE, dump_sha256=DUMP, canonical_snapshot_sha256=ORACLE,
        business_manifest_sha256=inputs["business_sha"], expected_capture_sha256=inputs["capture_sha"],
        expected_database_names=inputs["databases"], artifact_bindings=inputs["artifacts"],
        source_oracle_projection=source,
        expected_projection_sha256=expected_projection_sha or hashlib.sha256(source).hexdigest(),
        restore_oracles=inputs["planned"], now=NOW, raw_bytes=raw,
        expected_service_image_ids=expected_service_image_ids)


@pytest.mark.parametrize("mode", ["maintenance_window", "coordinated_snapshots"])
def test_source_oracle_preflight_preserves_service_image_identity_binding(tmp_path, mode):
    inputs = _oracle_inputs(tmp_path, mode)
    services = inputs["coverage"]["services"]
    expected = {name: value["image_id"] for name, value in services.items()}
    result = _bind_oracles(inputs, expected_service_image_ids=expected)
    assert result["service_image_ids_bound_to_expected"] is True
    assert result["production_restore_accepted"] is False
    for name in ("business_api", "projection_job_executor", "diagnostics_retention"):
        services[name]["image_id"] = "sha256:" + "b" * 64
    with pytest.raises(StagingBindingError, match="^recovery_service_image_binding$"):
        _bind_oracles(inputs, expected_service_image_ids=expected)


@pytest.mark.parametrize("mode", ["maintenance_window", "coordinated_snapshots"])
def test_source_oracle_preflight_binds_both_capture_modes_without_file_or_target_reads(tmp_path, monkeypatch, mode):
    inputs = _oracle_inputs(tmp_path, mode)
    def forbidden(*_args, **_kwargs):
        raise AssertionError("preopened source bindings must not read artifacts or any target")
    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(Path, "read_bytes", forbidden)
    result = _bind_oracles(inputs)
    assert result["source_oracle_contract_validated"] is True and result["coverage_contract_validated"] is True
    assert result["database_oracle_count"] == 2 and result["component_artifact_count"] == 6
    assert result["capture_sha256"] == inputs["capture_sha"]
    assert all(result[field] is False for field in ("capture_authenticity_verified",
               "resident_artifact_contents_verified", "external_assertions_verified", "production_restore_accepted"))
    assert "sql_sha256" not in result and "databases" not in result


@pytest.mark.parametrize("mode", ["maintenance_window", "coordinated_snapshots"])
@pytest.mark.parametrize("case,field", [
    ("wrong_capture", "capture_binding"), ("wrong_projection_epoch", "capture_binding"),
    ("target_origin", "source_origin"), ("target_fingerprint", "source_origin"),
    ("derived_projection", "source_origin"), ("integer_independence", "source_origin"),
    ("missing_database", "database_inventory"), ("extra_database", "database_inventory"),
    ("duplicate_discovered_database", "database_inventory"), ("omitted_discovery", "database_inventory"),
    ("wrong_globals_artifact", "globals_source"), ("wrong_db_dump", "database_source"),
    ("wrong_globals_sql", "globals_expectation"), ("wrong_globals_stdout", "globals_expectation"),
    ("wrong_globals_source", "globals_expectation"), ("wrong_db_sql", "database_expectation"),
    ("wrong_db_stdout", "database_expectation"), ("wrong_db_source", "database_expectation"),
    ("missing_globals_oracle", "restore_inventory"), ("missing_db_oracle", "restore_inventory"),
    ("missing_source_sql", "database"), ("wrong_business_source", "business_source"),
    ("secret_extra_field", "projection"), ("projection_reference", "projection_binding")])
def test_source_oracle_preflight_rejects_epoch_target_or_incomplete_expectations(tmp_path, mode, case, field):
    inputs = _oracle_inputs(tmp_path, mode)
    source, planned = inputs["projection"], inputs["planned"]
    projection_sha = None
    if case == "wrong_capture":
        inputs["capture_sha"] = "f"*64
    elif case == "wrong_projection_epoch":
        source["capture_sha256"] = "f"*64
    elif case == "target_origin":
        source["origin"] = "restored_target"
    elif case == "target_fingerprint":
        source["source_fingerprint_sha256"] = "f"*64
    elif case in {"derived_projection", "integer_independence"}:
        source["independently_captured"] = False if case == "derived_projection" else 1
    elif case == "missing_database":
        source["databases"].pop("_supabase")
    elif case == "extra_database":
        source["databases"]["uncovered"] = source["databases"]["postgres"]
    elif case == "duplicate_discovered_database":
        inputs["databases"].append("postgres")
    elif case == "omitted_discovery":
        inputs["databases"] = ["postgres"]
    elif case == "wrong_globals_artifact":
        source["globals"]["source_globals_sha256"] = "f"*64
    elif case == "wrong_db_dump":
        source["databases"]["_supabase"]["dump_sha256"] = "f"*64
    elif case.startswith("wrong_globals_"):
        key = {"sql":"sql_sha256", "stdout":"expected_stdout_sha256", "source":"source_sha256"}[case.rsplit("_",1)[1]]
        planned["globals"][key] = "f"*64
    elif case.startswith("wrong_db_"):
        key = {"sql":"sql_sha256", "stdout":"expected_stdout_sha256", "source":"source_sha256"}[case.rsplit("_",1)[1]]
        planned["databases"]["_supabase"][key] = "f"*64
    elif case == "missing_globals_oracle":
        planned.pop("globals")
    elif case == "missing_db_oracle":
        planned["databases"].pop("_supabase")
    elif case == "missing_source_sql":
        source["databases"]["_supabase"].pop("sql_sha256")
    elif case == "wrong_business_source":
        source["databases"]["postgres"]["source_sha256"] = "f"*64
        planned["databases"]["postgres"]["source_sha256"] = "f"*64
    elif case == "secret_extra_field":
        source["PRIVATE_SENTINEL_NEVER_PRINT"] = "private-value"
    elif case == "projection_reference":
        projection_sha = "f"*64
    with pytest.raises(StagingBindingError, match="^recovery_oracle_"+field+"$") as caught:
        _bind_oracles(inputs, expected_projection_sha=projection_sha)
    assert "PRIVATE_SENTINEL" not in str(caught.value) and "private-value" not in str(caught.value)


@pytest.mark.parametrize("mode", ["maintenance_window", "coordinated_snapshots"])
@pytest.mark.parametrize("component", sorted({"globals","files","configuration","attachments","image_inventory","business_oracle"}))
@pytest.mark.parametrize("change", ["missing", "sha256", "bytes"])
def test_every_existing_component_requires_exact_observed_binding(tmp_path, mode, component, change):
    inputs = _oracle_inputs(tmp_path, mode)
    if change == "missing":
        inputs["artifacts"]["components"].pop(component)
    elif change == "sha256":
        inputs["artifacts"]["components"][component]["sha256"] = "f"*64
    else:
        inputs["artifacts"]["components"][component]["bytes"] += 1
    with pytest.raises(StagingBindingError, match="^recovery_oracle_artifact_(inventory|binding)$"):
        _bind_oracles(inputs)


def test_coordinated_nonbusiness_source_oracle_must_match_original_snapshot_artifact(tmp_path):
    inputs = _oracle_inputs(tmp_path, "coordinated_snapshots")
    for section in (inputs["planned"],inputs["projection"]):
        section["databases"]["_supabase"]["source_sha256"] = "f"*64
    with pytest.raises(StagingBindingError, match="^recovery_oracle_snapshot_source$"):
        _bind_oracles(inputs)


@pytest.mark.parametrize("record", ["coverage", "projection"])
def test_source_evidence_duplicate_keys_never_take_last_value(tmp_path, record):
    inputs = _oracle_inputs(tmp_path, "maintenance_window")
    raw = json.dumps(inputs[record]).encode()
    # Last-value JSON parsers would see a valid true value and miss the conflict.
    raw = raw.replace(b'"independently_captured": true', b'"independently_captured": false, "independently_captured": true',1)
    with pytest.raises(StagingBindingError, match="^recovery_duplicate_json_key$"):
        _bind_oracles(inputs, **{record+"_raw":raw})


def test_original_coverage_api_also_rejects_duplicate_keys(tmp_path):
    data = _coverage()
    raw = json.dumps(data).replace('"independently_captured": true',
        '"independently_captured": false, "independently_captured": true').encode()
    with pytest.raises(StagingBindingError, match="^recovery_duplicate_json_key$"):
        validate_recovery_coverage(tmp_path / "not-opened", expected_sha256=hashlib.sha256(raw).hexdigest(),
            source_fingerprint_sha256=SOURCE, dump_sha256=DUMP, canonical_snapshot_sha256=ORACLE,
            now=NOW, raw_bytes=raw)


def test_capture_identity_is_order_stable_but_changes_with_source_epoch(tmp_path):
    data = _coordinated_coverage()["capture"]
    assert recovery_capture_sha256(data) == recovery_capture_sha256(dict(reversed(list(data.items()))))
    before = recovery_capture_sha256(data)
    data["coordinated"]["common_epoch"]["id_sha256"] = "f"*64
    assert recovery_capture_sha256(data) != before


@pytest.mark.parametrize("database", ["postgres", "_supabase"])
@pytest.mark.parametrize("change", ["missing", "sha256", "bytes", "boolean_bytes"])
def test_exact_database_artifact_bindings_precede_all_oracle_admission(tmp_path, database, change):
    inputs = _oracle_inputs(tmp_path, "maintenance_window")
    if change == "missing":
        inputs["artifacts"]["databases"].pop(database)
    elif change == "sha256":
        inputs["artifacts"]["databases"][database]["sha256"] = "f"*64
    else:
        inputs["artifacts"]["databases"][database]["bytes"] = True if change == "boolean_bytes" else 101
    with pytest.raises(StagingBindingError, match="^recovery_oracle_artifact_(inventory|binding)$"):
        _bind_oracles(inputs)


@pytest.mark.parametrize("value", [b"", b"x"*16385, "text", bytearray(b"{}")])
def test_source_projection_is_strictly_bounded_preopened_bytes(tmp_path, value):
    inputs = _oracle_inputs(tmp_path, "maintenance_window")
    with pytest.raises(StagingBindingError, match="^recovery_oracle_projection$"):
        _bind_oracles(inputs, projection_raw=value, expected_projection_sha="f"*64)


@pytest.mark.parametrize("record", ["coverage", "projection"])
def test_nonfinite_json_in_original_source_records_cannot_derive_a_capture_binding(tmp_path, record):
    inputs = _oracle_inputs(tmp_path, "maintenance_window")
    raw = json.dumps(inputs[record]).encode()
    if record == "coverage":
        raw = raw.replace(b'"bytes": 100', b'"bytes": NaN', 1)
    else:
        raw = raw.replace(b'"independently_captured": true', b'"independently_captured": NaN', 1)
    with pytest.raises(StagingBindingError, match="^recovery_json_constant$"):
        _bind_oracles(inputs, **{record+"_raw":raw})


def test_projection_binding_rejects_changed_source_bytes_even_if_parsed_values_match(tmp_path):
    inputs = _oracle_inputs(tmp_path, "maintenance_window")
    original = json.dumps(inputs["projection"]).encode()
    with pytest.raises(StagingBindingError, match="^recovery_oracle_projection_binding$"):
        _bind_oracles(inputs, projection_raw=original+b"\n", expected_projection_sha=hashlib.sha256(original).hexdigest())


def test_source_artifact_declarations_cannot_claim_their_own_authenticity(tmp_path):
    inputs = _oracle_inputs(tmp_path, "maintenance_window")
    # Plausible declarations can still be fabricated: success must never promote
    # filesystem reads, authentic capture or production readiness by itself.
    result = _bind_oracles(inputs)
    assert result["source_oracle_contract_validated"] is True
    assert result["capture_authenticity_verified"] is False
    assert result["resident_artifact_contents_verified"] is False
    assert result["external_assertions_verified"] is False
    assert result["production_restore_accepted"] is False


def test_coverage_file_growth_cannot_bypass_the_existing_metadata_byte_cap(tmp_path, monkeypatch):
    path = tmp_path / "coverage.json"
    raw = b" "*(1024*1024+1)
    path.write_bytes(raw)
    original_stat = Path.stat
    def stale_small_stat(item, *args, **kwargs):
        if item == path:
            return type("Snapshot", (), {"st_size":1})()
        return original_stat(item, *args, **kwargs)
    monkeypatch.setattr(Path, "stat", stale_small_stat)
    # Bypass only the separate symlink query; the bounded read must still stop.
    monkeypatch.setattr(Path, "is_symlink", lambda _path:False)
    with pytest.raises(StagingBindingError, match="^recovery_manifest$"):
        validate_recovery_coverage(path, expected_sha256=hashlib.sha256(raw).hexdigest(),
            source_fingerprint_sha256=SOURCE, dump_sha256=DUMP, canonical_snapshot_sha256=ORACLE, now=NOW)


def test_deep_source_metadata_is_a_field_only_failed_terminal(tmp_path):
    raw = b"["*2000+b"0"+b"]"*2000
    # Parsers may reject nesting or finish parsing and reject the root shape.
    with pytest.raises(StagingBindingError, match="^recovery_(manifest_unreadable|shape)$"):
        validate_recovery_coverage(tmp_path / "not-opened", expected_sha256=hashlib.sha256(raw).hexdigest(),
            source_fingerprint_sha256=SOURCE, dump_sha256=DUMP, canonical_snapshot_sha256=ORACLE, now=NOW, raw_bytes=raw)
