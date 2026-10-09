"""Synthetic offline contracts only; these bytes are not Windows evidence."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, datetime

import pytest

from scripts import phase9_windows_sandbox_config as audit
from scripts import release_signing_preflight as signing

NOW = datetime(2026, 10, 9, 12, tzinfo=UTC)
SOURCE = {"commit": "a" * 40, "tree": "b" * 40, "release_version": "2.4.7-rc.1"}
BASELINE = {"commit": "c" * 40, "tree": "d" * 40, "release_version": "2.4.6"}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def put(root, name, raw):
    path = root / name
    path.write_bytes(raw)
    return {"name": name, "bytes": len(raw), "sha256": digest(raw)}


def json_file(root, name, value):
    return put(root, name, (json.dumps(value, sort_keys=True) + "\n").encode())


@pytest.fixture
def packet(tmp_path):
    artifacts = {}
    for role in sorted(audit.WINDOWS_ARTIFACT_ROLES):
        descriptor = put(tmp_path, role + ".fixture", ("synthetic " + role + "; never execute").encode())
        artifacts[role] = {"source": BASELINE if role.startswith("baseline_") else SOURCE,
                           "file": descriptor, "available_until_utc": "2026-10-10T00:00:00Z"}
    artifact_set = digest(json.dumps(artifacts, sort_keys=True, separators=(",", ":")).encode())
    checkpoint = {"schema": audit.WINDOWS_CHECKPOINT_SCHEMA, "source": SOURCE,
                  "baseline_source": BASELINE, "artifacts": artifacts, "cases": {}}
    records = {}
    for case, entry in audit.WINDOWS_CASE_ENTRIES.items():
        row = {key: digest((case + key).encode()) for key in ("checkpoint_id", "target_id", "session_id")}
        binding = {"source": SOURCE, "baseline_source": BASELINE, "artifact_set_sha256": artifact_set,
                   "case": case, **row}
        row["evidence"] = {}
        checkpoint["cases"][case] = row
        before_image = "absent" if case in {"fresh_install", "uac_accept", "uac_deny", "cancel_install"} else (
            "candidate_exe" if case in {"uninstall", "cancel_uninstall", "rollback", "launch"} else "baseline_exe")
        after_image = "absent" if case in {"uac_deny", "cancel_install", "uninstall"} else (
            "baseline_exe" if case in {"cancel_update", "rollback"} else "candidate_exe")

        def state(image):
            return {"image": image, "image_sha256": None if image == "absent" else artifacts[image]["file"]["sha256"],
                    "inventory_sha256": digest(image.encode()), "registration": "absent" if image == "absent" else "present",
                    "shortcuts": "absent" if image == "absent" else "present", "running_processes": 0,
                    **{key: digest(key.encode()) for key in ("trust_store_sha256", "acl_sha256",
                                                           "profile_sha256", "unowned_files_sha256")}}

        role = "candidate_full_setup" if case in {"fresh_install", "uac_accept", "uac_deny", "cancel_install"} else (
            "baseline_exe" if case in {"upgrade", "automatic_update", "cancel_update"} else (
                "candidate_updater" if case in {"uninstall", "cancel_uninstall"} else (
                    "baseline_setup" if case == "rollback" else "candidate_exe")))
        updating = case in {"upgrade", "automatic_update"}
        terminal = "cancelled" if case.startswith("cancel_") or case == "uac_deny" else (
            "removed" if case == "uninstall" else "recovered" if case == "rollback" else "completed")
        data = {key: digest((case + key).encode()) for key in ("scope", "business", "manual_cells", "ledger", "config")}
        empty_store = case in {"uac_deny", "cancel_install"}
        dpapi_hash = digest(b"" if empty_store else (case + "synthetic DPAPI placeholder").encode())
        parts = {
            "target": {"os": "Windows 11", "build": "26100.1000", "product_type": 1, "architecture": "AMD64",
                       "account": "standard", "elevated": False, "uac": True, "interactive": True},
            "entry_terminal": {"entry": entry, "terminal": terminal, "exit_code": 1 if terminal == "cancelled" else 0,
                               "timed_out": False, "launched_image_sha256": artifacts[role]["file"]["sha256"],
                               "pid": 1000, "coverage": "all-supported-boundaries",
                               "package_role": "candidate_full" if updating else None,
                               "download_sha256": artifacts["candidate_full"]["file"]["sha256"] if updating else None,
                               "feed_sha256": artifacts["candidate_feed"]["file"]["sha256"] if updating else None,
                               "restart_image_sha256": artifacts["candidate_exe"]["file"]["sha256"] if updating else None,
                               "check_interval_seconds": 900 if updating else None},
            "before_state": state(before_image), "after_state": state(after_image),
            "signatures": {key: {"sha256": asset["file"]["sha256"], "signer": signing.SIGNER,
                                "authenticode": "Valid", "chain": "native-observed", "timestamp_utc": "2026-10-01T00:00:00Z"}
                           for key, asset in artifacts.items() if key.endswith(("exe", "setup", "updater"))},
            "data": {"before": data, "after": copy.deepcopy(data), "compatibility": "observed",
                     "rollback_checkpoint_sha256": digest(b"synthetic coordinated checkpoint") if case == "rollback" else None},
            "dpapi": {"before_sha256": dpapi_hash, "after_sha256": dpapi_hash,
                      "same_account_readback": "absent-store-observed" if empty_store else "observed",
                      "other_account_rejection": "absent-store-observed" if empty_store else "observed"},
        }
        for part, facts in parts.items():
            capture = put(tmp_path, f"{case}-{part}-capture.txt", f"synthetic {case} {part}; no native measurement\n".encode())
            observed = "2026-10-09T10:00:00Z" if part in {"target", "before_state", "signatures"} else "2026-10-09T11:00:00Z"
            record = {"schema": audit.WINDOWS_OBSERVATION_SCHEMA, "binding": binding, "part": part,
                      "origin": "manual_declaration" if part == "entry_terminal" else "tool_measurement",
                      "producer_sha256": digest(b"synthetic producer placeholder; provenance not authenticated"),
                      "observed_utc": observed, "capture": capture, "facts": facts}
            records[case, part] = record
            row["evidence"][part] = json_file(tmp_path, f"{case}-{part}.json", record)
    return tmp_path, checkpoint, records


def run(packet, source=SOURCE, now=NOW):
    root, checkpoint, _ = packet
    descriptor = json_file(root, "checkpoint.json", checkpoint)
    return audit.audit_windows_checkpoint(root / descriptor["name"], descriptor["sha256"], source, now=now)


def change_record(packet, case, part, change):
    root, checkpoint, records = packet
    change(records[case, part])
    checkpoint["cases"][case]["evidence"][part] = json_file(root, f"{case}-{part}.json", records[case, part])


def test_complete_synthetic_contract_never_becomes_native_pass(packet):
    report = run(packet)
    assert report["contract_consistent"] is True
    assert report["terminal_status"] == "unverified"
    assert not report["missing_or_conflicting"]
    assert all(row["terminal_status"] == "unverified" for row in report["cases"].values())
    assert all(report[key] is False for key in ("ready", "native_acceptance_qualified", "release_qualified",
                                               "receipt_authenticated", "execution_supported"))
    assert report["cases"]["upgrade"]["origins"]["entry_terminal"] == "manual_declaration"
    assert report["cases"]["upgrade"]["origins"]["signatures"] == "tool_measurement"


@pytest.mark.parametrize("part", audit.WINDOWS_EVIDENCE_PARTS)
def test_every_missing_observation_is_named_and_blocked(packet, part):
    del packet[1]["cases"]["upgrade"]["evidence"][part]
    report = run(packet)
    assert not report["contract_consistent"]
    assert any(item.startswith(f"upgrade:{part}.") for item in report["missing_or_conflicting"])


@pytest.mark.parametrize("case", audit.WINDOWS_CASE_ENTRIES)
def test_each_manual_terminal_is_required(packet, case):
    del packet[1]["cases"][case]
    report = run(packet)
    assert report["cases"][case]["terminal_status"] == "blocked"
    assert f"{case}:case.missing_or_invalid" in report["missing_or_conflicting"]


@pytest.mark.parametrize("field,value", [
    ("os", "Windows Server 2025"), ("product_type", 3), ("product_type", True),
    ("account", "administrator"), ("elevated", True), ("elevated", 0), ("uac", False),
    ("interactive", False), ("build", "unknown"), ("architecture", "ARM64"),
])
def test_server_admin_and_uac_off_never_supply_consumer_coverage(packet, field, value):
    change_record(packet, "fresh_install", "target", lambda r: r["facts"].update({field: value}))
    report = run(packet)
    assert "fresh_install:target.consumer_user_uac" in report["missing_or_conflicting"]


@pytest.mark.parametrize("part,field,value", [
    ("entry_terminal", "entry", "direct-update-exe"),
    ("entry_terminal", "terminal", "passed"),
    ("entry_terminal", "exit_code", True),
    ("entry_terminal", "timed_out", True),
    ("entry_terminal", "download_sha256", "f" * 64),
    ("entry_terminal", "feed_sha256", "f" * 64),
    ("entry_terminal", "restart_image_sha256", "f" * 64),
    ("entry_terminal", "check_interval_seconds", True),
    ("after_state", "image", "baseline_exe"),
    ("after_state", "image_sha256", "f" * 64),
    ("dpapi", "after_sha256", "f" * 64),
    ("dpapi", "same_account_readback", True),
    ("dpapi", "other_account_rejection", "unverified"),
])
def test_upgrade_requires_shipping_terminal_and_bound_readbacks(packet, part, field, value):
    change_record(packet, "upgrade", part, lambda r: r["facts"].update({field: value}))
    report = run(packet)
    assert report["cases"]["upgrade"]["terminal_status"] == "blocked"


@pytest.mark.parametrize("part,change", [
    ("data", lambda r: r["facts"]["after"].update(ledger="f" * 64)),
    ("data", lambda r: r["facts"]["after"].update(manual_cells="f" * 64)),
    ("data", lambda r: r["facts"]["after"].update(config="f" * 64)),
    ("data", lambda r: r["facts"]["after"].update(scope="f" * 64)),
    ("data", lambda r: r["facts"].update(rollback_checkpoint_sha256=None)),
    ("data", lambda r: r["facts"].update(compatibility="unverified")),
    ("dpapi", lambda r: r["facts"].update(after_sha256="f" * 64)),
])
def test_rollback_has_separate_data_checkpoint_compatibility_and_dpapi(packet, part, change):
    change_record(packet, "rollback", part, change)
    assert run(packet)["cases"]["rollback"]["terminal_status"] == "blocked"


@pytest.mark.parametrize("case,field,value", [
    ("cancel_update", "inventory_sha256", "f" * 64),
    ("cancel_install", "running_processes", 1),
    ("cancel_uninstall", "registration", "absent"),
    ("uninstall", "shortcuts", "present"),
    ("uninstall", "profile_sha256", "f" * 64),
    ("uninstall", "unowned_files_sha256", "f" * 64),
    ("uac_deny", "image", "candidate_exe"),
])
def test_cancel_and_uninstall_cannot_hide_drift_or_orphans(packet, case, field, value):
    change_record(packet, case, "after_state", lambda r: r["facts"].update({field: value}))
    assert run(packet)["cases"][case]["terminal_status"] == "blocked"


@pytest.mark.parametrize("role,field,value", [
    ("candidate_full_setup", "authenticode", "NotSigned"),
    ("candidate_setup", "sha256", "f" * 64),
    ("baseline_updater", "chain", "unverified"),
    ("candidate_exe", "timestamp_utc", "2026-10-10T00:00:00Z"),
    ("candidate_full_setup", "signer", {**signing.SIGNER, "thumbprint": "F" * 40}),
])
def test_payload_signature_does_not_cover_wrapper_or_wrong_signer(packet, role, field, value):
    change_record(packet, "fresh_install", "signatures", lambda r: r["facts"][role].update({field: value}))
    assert run(packet)["cases"]["fresh_install"]["terminal_status"] == "blocked"


@pytest.mark.parametrize("field,value", [
    ("observed_utc", "2026-10-01T00:00:00Z"), ("observed_utc", "2026-10-10T00:00:00Z"),
    ("origin", "manual_declaration"), ("origin", True), ("producer_sha256", True),
    ("part", "dpapi"), ("schema", "historical.receipt"),
])
def test_stale_and_relabelled_measurements_are_blocked(packet, field, value):
    change_record(packet, "upgrade", "target", lambda r: r.update({field: value}))
    assert run(packet)["cases"]["upgrade"]["terminal_status"] == "blocked"


@pytest.mark.parametrize("field,value", [
    ("source", BASELINE), ("case", "rollback"), ("checkpoint_id", "f" * 64),
    ("artifact_set_sha256", "f" * 64), ("target_id", "f" * 64), ("session_id", "f" * 64),
])
def test_other_source_target_session_or_checkpoint_is_not_reusable(packet, field, value):
    change_record(packet, "upgrade", "data", lambda r: r["binding"].update({field: value}))
    assert run(packet)["cases"]["upgrade"]["terminal_status"] == "blocked"


@pytest.mark.parametrize("change", ["hash", "missing", "expired", "source", "wrapper", "version", "true"])
def test_checkpoint_prerequisites_cannot_be_painted_green(packet, change):
    root, checkpoint, _ = packet
    asset = checkpoint["artifacts"]["candidate_setup"]
    path = root / asset["file"]["name"]
    if change == "hash":
        path.write_bytes(b"tamper")
    elif change == "missing":
        path.unlink()
    elif change == "expired":
        asset["available_until_utc"] = "2026-10-09T12:00:00Z"
    elif change == "source":
        asset["source"] = BASELINE
    elif change == "wrapper":
        del checkpoint["artifacts"]["candidate_full_setup"]
    elif change == "version":
        checkpoint["source"] = {**SOURCE, "release_version": "2.4.6"}
    else:
        checkpoint["ready"] = True
        checkpoint["native_acceptance_qualified"] = True
    report = run(packet)
    assert report["terminal_status"] == "blocked" and not report["contract_consistent"]
    assert report["native_acceptance_qualified"] is False


@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_native_linux_checkpoint_filesystem_links_are_rejected(packet, link_kind):
    # Exact Linux owner function; no optional skip or Windows privilege change.
    assert sys.platform == "linux"
    root, checkpoint, _ = packet
    path = root / checkpoint["artifacts"]["candidate_setup"]["file"]["name"]
    if link_kind == "symlink":
        path.unlink()
        path.symlink_to(root / checkpoint["artifacts"]["candidate_exe"]["file"]["name"])
    else:
        (root / "alias.fixture").hardlink_to(path)
    report = run(packet)
    assert report["terminal_status"] == "blocked" and not report["contract_consistent"]
    assert report["native_acceptance_qualified"] is False


@pytest.mark.parametrize("claim", ["symlink", "junction", "hardlink", "relative_escape", "windows_absolute"])
def test_checkpoint_rejects_link_and_unsafe_path_claims_without_native_links(packet, monkeypatch, claim):
    from pathlib import Path

    root, checkpoint, _ = packet
    descriptor = checkpoint["artifacts"]["candidate_setup"]["file"]
    selected = root / descriptor["name"]
    if claim in {"symlink", "junction"}:
        method = "is_symlink" if claim == "symlink" else "is_junction"
        original = getattr(Path, method)
        monkeypatch.setattr(Path, method, lambda path: path == selected or original(path))
    elif claim == "hardlink":
        original_stat = Path.stat

        def linked_metadata(path, *args, **kwargs):
            metadata = original_stat(path, *args, **kwargs)
            if path == selected:
                values = list(metadata)
                values[3] = 2  # st_nlink; no actual hardlink is created.
                return os.stat_result(values)
            return metadata

        monkeypatch.setattr(Path, "stat", linked_metadata)
    else:
        descriptor["name"] = "../synthetic-path.fixture" if claim == "relative_escape" else r"C:\synthetic\path.fixture"
    report = run(packet)
    assert report["terminal_status"] == "blocked" and not report["contract_consistent"]
    assert report["native_acceptance_qualified"] is False


def test_duplicate_json_keys_and_wrong_selected_hash_rejected(packet):
    root = packet[0]
    path = root / "duplicate.json"
    raw = b'{"schema":"old","schema":"costflow.windows_acceptance_checkpoint.v1","ready":true}'
    path.write_bytes(raw)
    for sha in (digest(raw), "f" * 64):
        report = audit.audit_windows_checkpoint(path, sha, SOURCE, now=NOW)
        assert report["terminal_status"] == "blocked"


@pytest.mark.parametrize("bad_hash", [
    "/private/synthetic/SYNTHETIC_PRIVATE_MARKER.json",
    r"C:\Users\synthetic\SYNTHETIC_PRIVATE_MARKER\checkpoint.json",
    "SYNTHETIC_PRIVATE_MARKER\n" + "a" * 64,
    "A" * 64,
    True,
])
def test_bad_public_hash_is_rejected_before_read_and_never_echoed(tmp_path, monkeypatch, bad_hash):
    def forbidden(*args, **kwargs):
        pytest.fail("Invalid public pins must be rejected before checkpoint reads")

    monkeypatch.setattr(signing, "_json", forbidden)
    report = audit.audit_windows_checkpoint(tmp_path / "absent.json", bad_hash, SOURCE, now=NOW)
    assert report["source"] is None and report["checkpoint_sha256"] is None
    assert report["missing_or_conflicting"] == ["checkpoint.sha256_format"]
    assert report["terminal_status"] == "blocked" and not report["native_acceptance_qualified"]
    assert "SYNTHETIC_PRIVATE_MARKER" not in json.dumps(report)


@pytest.mark.parametrize("bad_source", [
    {**SOURCE, "commit": "/private/SYNTHETIC_PRIVATE_MARKER"},
    {**SOURCE, "tree": r"C:\SYNTHETIC_PRIVATE_MARKER"},
    {**SOURCE, "release_version": "SYNTHETIC_PRIVATE_MARKER"},
    {**SOURCE, "private": "SYNTHETIC_PRIVATE_MARKER"},
    "SYNTHETIC_PRIVATE_MARKER",
])
def test_unvalidated_source_never_reaches_public_result(tmp_path, monkeypatch, bad_source):
    monkeypatch.setattr(signing, "_json", lambda *args: pytest.fail("Unvalidated source read"))
    report = audit.audit_windows_checkpoint(tmp_path / "absent.json", "f" * 64, bad_source, now=NOW)
    assert report["source"] is None and report["checkpoint_sha256"] is None
    assert report["terminal_status"] == "blocked"
    assert report["missing_or_conflicting"] in (["source.identity"], ["source.fields"])
    assert "SYNTHETIC_PRIVATE_MARKER" not in json.dumps(report)


@pytest.mark.parametrize("bad_hash", [
    "/private/synthetic/SYNTHETIC_PRIVATE_MARKER.json",
    r"C:\Users\synthetic\SYNTHETIC_PRIVATE_MARKER\checkpoint.json",
])
def test_cli_bad_hash_stdout_contains_only_validated_pins_and_fixed_codes(tmp_path, monkeypatch, capsys, bad_hash):
    from scripts import cloud_dev

    monkeypatch.setattr(cloud_dev, "check_source", lambda **kwargs: None)
    args = ["--checkpoint", str(tmp_path / "absent.json"), "--checkpoint-sha256", bad_hash,
            "--source-commit", SOURCE["commit"], "--source-tree", SOURCE["tree"],
            "--release-version", SOURCE["release_version"]]
    assert audit._audit_checkpoint_cli(args) == 3
    output = capsys.readouterr().out
    assert bad_hash not in output and "SYNTHETIC_PRIVATE_MARKER" not in output
    report = json.loads(output)
    assert report["missing_or_conflicting"] == ["checkpoint.sha256_format"]
    assert report["checkpoint_sha256"] is None and report["source"] is None
    assert report["terminal_status"] == "blocked" and not report["ready"]


def test_validated_source_projection_does_not_alias_the_caller(packet):
    selected = copy.deepcopy(SOURCE)
    report = run(packet, selected)
    selected["commit"] = "SYNTHETIC_PRIVATE_MARKER"
    assert report["source"] == SOURCE
    assert "SYNTHETIC_PRIVATE_MARKER" not in json.dumps(report)


def test_same_checkpoint_or_reused_observation_is_not_independent(packet):
    packet[1]["cases"]["rollback"]["checkpoint_id"] = packet[1]["cases"]["upgrade"]["checkpoint_id"]
    assert run(packet)["cases"]["rollback"]["terminal_status"] == "blocked"


def test_record_reuse_nonfinite_json_and_raw_capture_tamper_are_rejected(packet):
    root, checkpoint, records = packet
    checkpoint["cases"]["rollback"]["evidence"]["data"] = checkpoint["cases"]["upgrade"]["evidence"]["data"]
    record = records["upgrade", "data"]
    (root / record["capture"]["name"]).write_bytes(b"changed raw capture")
    descriptor = checkpoint["cases"]["launch"]["evidence"]["target"]
    raw = b'{"schema":NaN}'
    checkpoint["cases"]["launch"]["evidence"]["target"] = put(root, descriptor["name"], raw)
    report = run(packet)
    assert all(report["cases"][case]["terminal_status"] == "blocked" for case in ("rollback", "upgrade", "launch"))


def test_automatic_detection_cannot_be_manual_update_now(packet):
    change_record(packet, "automatic_update", "entry_terminal",
                  lambda r: r["facts"].update(entry="shipping-update-now"))
    assert "automatic_update:entry.terminal" in run(packet)["missing_or_conflicting"]


def test_readonly_audit_never_invokes_native_or_network_or_changes_inputs(packet, monkeypatch):
    import socket
    import subprocess

    from scripts import cloud_windows_acceptance as native

    def forbidden(*args, **kwargs):
        pytest.fail("Offline audit attempted native process/network execution")

    root, checkpoint, _ = packet
    descriptor = json_file(root, "checkpoint.json", checkpoint)
    before = {path.name: digest(path.read_bytes()) for path in root.iterdir()}
    monkeypatch.setattr(native, "run_payload_functional", forbidden)
    monkeypatch.setattr(native, "execute", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    report = audit.audit_windows_checkpoint(root / "checkpoint.json", descriptor["sha256"], SOURCE, now=NOW)
    assert report["contract_consistent"] and not report["native_acceptance_qualified"]
    assert before == {path.name: digest(path.read_bytes()) for path in root.iterdir()}


@pytest.mark.parametrize("field,value", [("commit", "f" * 40), ("tree", "f" * 40), ("release_version", "2.4.7-rc.2")])
def test_expected_current_identity_cannot_be_inferred_from_packet(packet, field, value):
    report = run(packet, {**SOURCE, field: value})
    assert report["terminal_status"] == "blocked"
    assert "checkpoint.current_source" in report["missing_or_conflicting"]


def test_missing_raw_capture_and_before_after_time_conflict(packet):
    record = packet[2]["upgrade", "data"]
    (packet[0] / record["capture"]["name"]).unlink()
    change_record(packet, "rollback", "before_state", lambda r: r.update(observed_utc="2026-10-09T11:30:00Z"))
    report = run(packet)
    assert report["cases"]["upgrade"]["terminal_status"] == "blocked"
    assert "rollback:state.time_order" in report["missing_or_conflicting"]


def test_cli_is_readonly_always_nonzero_and_checks_current_source(packet, monkeypatch, capsys):
    from scripts import cloud_dev

    report = run(packet)
    checks = []
    monkeypatch.setattr(cloud_dev, "check_source", lambda **kwargs: checks.append(kwargs))
    args = ["--checkpoint", str(packet[0] / "checkpoint.json"), "--checkpoint-sha256", report["checkpoint_sha256"],
            "--source-commit", SOURCE["commit"], "--source-tree", SOURCE["tree"], "--release-version", SOURCE["release_version"]]
    # Use a current clock in the bounded contract, without changing the system clock.
    monkeypatch.setattr(audit, "datetime", type("Clock", (), {"now": staticmethod(lambda _: NOW),
                                                          "fromisoformat": staticmethod(datetime.fromisoformat)}))
    assert audit._audit_checkpoint_cli(args) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["terminal_status"] == "unverified" and result["ready"] is False
    assert checks == [{"commit": SOURCE["commit"], "tree": SOURCE["tree"]}] * 2
    args[-1] = "2.4.6"
    assert audit._audit_checkpoint_cli(args) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["missing_or_conflicting"] == ["current_checkout_or_version_mismatch"]


def test_direct_script_version_check_uses_source_bytes_without_application_import(tmp_path):
    # Synthetic Git preflight adapter only; this is not source qualification.
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    script = scripts / "phase9_windows_sandbox_config.py"
    script.write_bytes((audit.ROOT / "scripts/phase9_windows_sandbox_config.py").read_bytes())
    (scripts / "cloud_dev.py").write_text("def check_source(**kwargs):\n    return None\n")
    (tmp_path / "costflow").mkdir()
    (tmp_path / "costflow/__init__.py").write_text(
        '__version__ = "2.4.7-rc.1"\nraise RuntimeError("Application code must not be imported")\n')
    environment = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    command = [sys.executable, "-B", str(script), "audit-checkpoint", "--checkpoint", str(tmp_path / "absent.json"),
               "--checkpoint-sha256", "f" * 64, "--source-commit", "a" * 40, "--source-tree", "b" * 40,
               "--release-version", "2.4.6"]
    result = subprocess.run(command, cwd=scripts, env=environment, capture_output=True, text=True, timeout=15)
    assert result.returncode == 3
    assert json.loads(result.stdout)["missing_or_conflicting"] == ["current_checkout_or_version_mismatch"]
    assert "Traceback" not in result.stderr
