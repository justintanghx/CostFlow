"""Synthetic adapter/security checks only; no native Windows or binary execution."""

import copy
import hashlib
import io
import json
import socket
import sys
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts import cloud_release_assets as acquisition
from scripts import cloud_velopack_fixture as packer
from scripts import cloud_windows_acceptance as qa
from scripts import cloud_windows_historical_diagnostic as historical
from scripts import cloud_windows_signature as signatures


@pytest.fixture
def synthetic_intake(tmp_path, monkeypatch):
    """Tiny fake owner/transport records; none of these bytes is executable."""
    actual = qa.payload_qa_binding(Path(qa.__file__).with_name("cloud_windows_payload_qa_binding.json"),
                                   qa.PAYLOAD_QA_BINDING_SHA256)
    def build(change=None):
        binding = copy.deepcopy(actual)
        blobs = {"CostFlow.exe": b"synthetic signed main", "_internal/module.dat": b"synthetic unchanged data",
                 "_internal/_baked_version.txt": b"2.4.7-rc.1"}
        rows = [{"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                for name, raw in blobs.items()]
        unsigned = copy.deepcopy(rows)
        unsigned[0].update(bytes=1, sha256="1" * 64)
        if change == "other_signed_target":
            unsigned[1]["sha256"] = "2" * 64
        source = binding["source"]
        documents = {name: {"schema": row[2]} if row[2] else {} for name, row in qa.PAYLOAD_QA_RECEIPTS.items()}
        def encode(value):
            return json.dumps(value, sort_keys=True).encode()
        def sha(name):
            return hashlib.sha256(encode(documents[name])).hexdigest()
        for name in ("readback.json", "unsigned-manifest.json", "normalized-input.json", "result.json", "request-policy.json"):
            documents[name]["source"] = source
        # Original fixed V6 normalized_inventory contract (owner's immutable
        # browser source readback): only commit/tree, unlike the runtime profile.
        documents["normalized-input.json"]["source"] = {key: source[key] for key in ("commit", "tree")}
        for name in ("unsigned-manifest.json", "normalized-input.json"):
            documents[name].update(files=unsigned, sign_targets=["CostFlow.exe"])
        binding["unsigned_build_request"]["inventory_sha256"] = qa.payload_canonical_sha256(unsigned)
        documents["request.json"] = binding["unsigned_build_request"]
        unsigned_sha = sha("unsigned-manifest.json")
        documents["approval.json"].update(internal_manifest_sha256=unsigned_sha,
                                          payload_inventory_sha256=binding["unsigned_build_request"]["inventory_sha256"])
        documents["request-policy.json"]["signer"] = packer.signing.SIGNER
        documents["readback.json"].update(files=rows, unsigned_manifest_sha256=unsigned_sha,
            verification_policy="internal-disposable-test-v1", signatures=[{"path": "CostFlow.exe",
                "signer": packer.signing.SIGNER, "internal_verification": {"status": "Valid"},
                "timestamp": {"verified": True, "authority_certificate_sha256":
                    "2da09da7f4131f9fe72db6c5e6e9c9656755af043f1ea742cc0d2120e141ebfc"}}])
        documents["result.json"].update(unsigned_manifest_sha256=unsigned_sha, readback_sha256=sha("readback.json"),
            approval_sha256=sha("approval.json"), succeeded=True, release_qualified=False, promotion_allowed=False)
        documents["root-result.json"].update(passed=True, cleanup_confirmed=True)
        documents["supervisor.json"]["cleanup_qualified"] = True
        if change == "promotion":
            documents["result.json"]["promotion_allowed"] = True
        raw_documents = {name: encode(value) for name, value in documents.items()}
        if change == "duplicate_json":
            raw_documents["private-diagnostic.json"] = b'{"schema":"costflow.signing_private_diagnostic.v1","duplicate":1,"duplicate":2}'
        index = {name: (len(raw), hashlib.sha256(raw).hexdigest(), qa.PAYLOAD_QA_RECEIPTS[name][2])
                 for name, raw in raw_documents.items()}
        monkeypatch.setattr(qa, "PAYLOAD_QA_RECEIPTS", index)
        receipts = [{"path": "receipts/success/" + name, "bytes": value[0], "sha256": value[1]}
                    for name, value in index.items()]
        binding.update(payload_file_count=len(rows), payload_total_file_bytes=sum(row["bytes"] for row in rows),
            payload_files_canonical_sha256=qa.payload_canonical_sha256(rows), signed_executable=rows[0],
            success_receipts_canonical_sha256=qa.payload_canonical_sha256(receipts),
            success_receipts_total_bytes=sum(row["bytes"] for row in receipts))
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, "w") as archive:
            for name, raw in raw_documents.items():
                archive.writestr(("receipts/success/" if change == "receipt_path" else "") + name, raw)
            for name, raw in blobs.items():
                archive.writestr("payload/" + name, raw)
        binding["transport"].update(inner_archive_bytes=len(inner.getvalue()),
                                     inner_archive_sha256=hashlib.sha256(inner.getvalue()).hexdigest())
        archive_path = tmp_path / "synthetic-outer.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("costflow-fixed-result.zip", inner.getvalue())
        binding["artifact"].update(archive_bytes=archive_path.stat().st_size, verified_download_sha256=qa.digest(archive_path),
                                  expiry_utc=(datetime.now(UTC) + timedelta(days=1)).isoformat())
        baselines = []
        for asset_id, name in ((598034903, "synthetic-old.exe"), (598034912, "synthetic-old.nupkg")):
            path = tmp_path / name
            path.write_bytes(b"synthetic old asset never executed")
            monkeypatch.setitem(acquisition.KNOWN_ASSETS, asset_id, {"bytes": path.stat().st_size, "sha256": qa.digest(path)})
            baselines.append(path)
        return binding, archive_path, baselines
    return build


def test_actual_owner_binding_and_receipt_index_are_exact_and_read_only():
    path = Path(qa.__file__).with_name("cloud_windows_payload_qa_binding.json")
    before = path.read_bytes()
    binding = qa.payload_qa_binding(path, qa.PAYLOAD_QA_BINDING_SHA256)
    assert binding["signed_targets"] == ["CostFlow.exe"] and binding["success_receipts_count"] == 13
    rows = [{"path": "receipts/success/" + name, "bytes": row[0], "sha256": row[1]} for name, row in qa.PAYLOAD_QA_RECEIPTS.items()]
    assert qa.payload_canonical_sha256(rows) == binding["success_receipts_canonical_sha256"]
    assert sum(row["bytes"] for row in rows) == binding["success_receipts_total_bytes"]
    assert path.read_bytes() == before


def test_two_zip_intake_reads_all_fake_receipts_and_complete_payload(synthetic_intake, tmp_path):
    binding, archive, baseline = synthetic_intake()
    context = qa.prepare_payload_context(binding, archive, tmp_path / "intake", *baseline, started=qa.time.monotonic())
    assert len(context["inventory"]) == 3
    assert packer.signing.inventory_rows(context["payload"]) == context["inventory"]
    assert not list((tmp_path / "intake").glob("*.json"))
    assert (context["payload"] / "CostFlow.exe").read_bytes() == b"synthetic signed main"


@pytest.mark.parametrize("change", ["other_signed_target", "promotion", "duplicate_json", "receipt_path"])
def test_authenticated_but_incompatible_fake_intake_blocks_before_extract(synthetic_intake, tmp_path, change):
    binding, archive, baseline = synthetic_intake(change)
    with pytest.raises((RuntimeError, ValueError)):
        qa.prepare_payload_context(binding, archive, tmp_path / "intake", *baseline, started=qa.time.monotonic())
    assert not (tmp_path / "intake").exists()


@pytest.mark.parametrize("change", ["outer_bytes", "inner_hash", "expired"])
def test_transport_drift_and_expiry_block_before_extract(synthetic_intake, tmp_path, change):
    binding, archive, baseline = synthetic_intake()
    if change == "outer_bytes":
        archive.write_bytes(archive.read_bytes() + b"synthetic drift")
    elif change == "inner_hash":
        binding["transport"]["inner_archive_sha256"] = "0" * 64
    else:
        binding["artifact"]["expiry_utc"] = "2020-01-01T00:00:00Z"
    with pytest.raises(RuntimeError):
        qa.prepare_payload_context(binding, archive, tmp_path / "intake", *baseline, started=qa.time.monotonic())
    assert not (tmp_path / "intake").exists()


@pytest.mark.parametrize("name", ["../entry", "Entry", "unapproved/entry", "entry:stream"])
def test_zip_member_paths_cannot_escape_or_alias_the_owner_set(name):
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as archive:
        archive.writestr("entry", b"synthetic")
        archive.writestr(name, b"synthetic")
    with zipfile.ZipFile(io.BytesIO(body.getvalue())) as archive, pytest.raises(RuntimeError):
        qa._payload_zip_members(archive, {"entry"}, 100)


def test_blocked_native_fact_is_retained_without_cms_or_execution(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.exe"
    path.write_bytes(b"synthetic never executed")
    monkeypatch.setattr(signatures, "_native_trust", lambda _: native("0x80096010"))
    monkeypatch.setattr(signatures, "_cms_payload", lambda _: pytest.fail("No CMS after blocked native result"))
    readings = []
    with pytest.raises(RuntimeError, match="blocked"):
        qa.observe_functional_pe(path, {"bytes": path.stat().st_size, "sha256": qa.digest(path)}, qa.SIGNER, readings=readings)
    qa.write_functional_summary(tmp_path / "summary.json", {"commit": "a" * 40, "tree": "b" * 40},
        {"owner_binding_sha256": "c" * 64}, {"payload_readback": "blocked"}, readings)
    reading = json.loads((tmp_path / "summary.json").read_bytes())["pe_readbacks"][0]
    assert reading["native_os_trust"]["status"] == "0x80096010" and not reading["cms_assessed"]


def test_cms_child_never_starts_when_shared_work_budget_is_insufficient(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.exe"
    path.write_bytes(b"synthetic never executed")
    monkeypatch.setattr(signatures, "_native_trust", lambda _: native())
    monkeypatch.setattr(signatures, "_cms_payload", lambda _: b"synthetic cms")
    monkeypatch.setattr(signatures, "_cms_assessment", lambda _: pytest.fail("No CMS child"))
    budgets = iter((40, 34))
    readings = []
    with pytest.raises(RuntimeError, match="CMS child budget"):
        qa.observe_functional_pe(path, {"bytes": path.stat().st_size, "sha256": qa.digest(path)}, qa.SIGNER,
                                 readings=readings, timeout=lambda: next(budgets))
    assert len(readings) == 1 and not readings[0]["cms_assessed"]


def test_shared_pack_deadline_blocks_before_any_tool_or_output(tmp_path, monkeypatch):
    monkeypatch.setattr(packer.time, "monotonic", lambda: 100)
    monkeypatch.setattr(packer, "download_tool", lambda *_a, **_k: pytest.fail("No download"))
    with pytest.raises(packer.signing.PreparationError, match="deadline"):
        packer.pack_verified_payload(tmp_path / "missing", "2.4.7-rc.1", tmp_path / "output", [], deadline=100)
    assert not (tmp_path / "output").exists()


def test_startup_exemption_cannot_hide_unready_qt_dialog(tmp_path):
    from test_cloud_windows_window_guard import SOURCE, payload, snapshot

    value = historical.validate_window_observation(payload(snapshot(tmp_path, name="CostFlow.exe", hwnd=True, visible=True)), SOURCE)
    owner = {key: value["processes"]["10"][key] for key in ("pid", "created", "path", "sha256")}
    owner.update(binding={}, kind="login-candidate", deadline=qa.time.monotonic() + 90)
    with pytest.raises(RuntimeError, match="Unknown startup"):
        qa.functional_window_policy(value, value, {}, Path(owner["path"]), {"sha256": owner["sha256"]}, {}, startup_windows={20: owner})


def test_owner_certificate_mismatch_blocks_even_with_matching_thumbprint(tmp_path, monkeypatch):
    from cryptography.hazmat.primitives.serialization import pkcs7

    path = tmp_path / "synthetic.exe"
    path.write_bytes(b"synthetic never executed")
    monkeypatch.setattr(signatures, "_native_trust", lambda _: native())
    monkeypatch.setattr(signatures, "_cms_payload", lambda _: b"synthetic cms")
    monkeypatch.setattr(signatures, "_cms_assessment", lambda _: {
        "cms_signature": True, "code_signing_eku": True, "signer_thumbprint": qa.SIGNER})
    key = SimpleNamespace(public_bytes=lambda *_: b"synthetic mismatched SPKI")
    certificate = SimpleNamespace(fingerprint=lambda _: bytes.fromhex(qa.SIGNER),
        public_bytes=lambda _: b"synthetic mismatched certificate", public_key=lambda: key)
    monkeypatch.setattr(pkcs7, "load_der_pkcs7_certificates", lambda _: [certificate])
    with pytest.raises(RuntimeError, match="certificate or SPKI"):
        qa.observe_functional_pe(path, {"bytes": path.stat().st_size, "sha256": qa.digest(path)}, qa.SIGNER,
                                 bind_owner_certificate=True)


def test_retained_native_exit_filetime_proves_lifetime_without_image_query():
    def times(_handle, creation, exit_time, *_args):
        creation._obj.low = 100
        exit_time._obj.low, exit_time._obj.high = 3, 2
        return True
    def code(_handle, value):
        value._obj.value = 0
        return True
    api = SimpleNamespace(GetProcessId=lambda _: 7, GetProcessTimes=times, GetExitCodeProcess=code,
                          QueryFullProcessImageNameW=lambda *_: pytest.fail("No exited image read"))
    value = historical.read_owned_handle(api, 7, include_image=False, exit_times=True)
    assert value == {"pid": 7, "creation": 100, "exit_code": 0, "exited": True, "exit_filetime": (2 << 32) | 3}


def native(status="0x800b010a", **changes):
    return {"status": status, "trusted": status == "0x00000000", "state_closed": True,
            "policy": "cache-only-no-revocation", **changes}


@pytest.fixture
def hosted(tmp_path, monkeypatch):
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    for key, value in {"GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows",
        "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_RUN_ATTEMPT": "1", "RUNNER_TEMP": str(tmp_path)}.items():
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize("status", ["0x00000000", "0x800b0109", "0x800b010a"])
def test_exact_native_chain_status_remains_a_diagnostic(status):
    value = native(status)
    original = copy.deepcopy(value)
    qa.functional_native_policy(value)
    assert value == original


@pytest.mark.parametrize("status", ["0x80096010", "0x800b0101", "0x800b010c", "0x800b0004", "unknown"])
def test_bad_digest_expiry_revocation_and_unknown_policy_block(status):
    with pytest.raises(RuntimeError, match="blocked"):
        qa.functional_native_policy(native(status), unsigned_generated=True)


@pytest.mark.parametrize("change", [{"trusted": True}, {"state_closed": False},
                                   {"policy": "online"}, {"trusted": "false"}])
def test_inconsistent_or_unclosed_native_receipt_blocks(change):
    with pytest.raises(RuntimeError):
        qa.functional_native_policy(native(**change))


def test_unsigned_generated_pe_never_becomes_a_signed_role():
    with pytest.raises(RuntimeError):
        qa.functional_native_policy(native("0x800b0100"))
    value = native("0x800b0100")
    qa.functional_native_policy(value, unsigned_generated=True)
    assert value["trusted"] is False


@pytest.mark.parametrize("flag", [1, "true", None])
def test_unsigned_role_flag_requires_an_explicit_boolean(flag):
    with pytest.raises(RuntimeError, match="blocked"):
        qa.functional_native_policy(native("0x800b0100"), unsigned_generated=flag)


def test_credentials_keys_and_offscreen_are_absent_from_child_environment(monkeypatch):
    monkeypatch.setattr(packer.os, "environ", {"SystemRoot": "synthetic-system", "PATH": "synthetic-path",
        "APPDATA": "synthetic-profile", "GITHUB_TOKEN": "synthetic-token", "GH_TOKEN": "synthetic-token",
        "COSTFLOW_SOURCE_READ_TOKEN": "synthetic-token", "SIGNING_PFX": "synthetic-never-opened",
        "ACTIONS_RUNTIME_TOKEN": "synthetic-token", "QT_QPA_PLATFORM": "offscreen"})
    environment = qa.functional_environment()
    assert environment["APPDATA"] == "synthetic-profile"
    assert not any("TOKEN" in key or "PFX" in key or key == "QT_QPA_PLATFORM" for key in environment)


def test_read_credentials_are_cleared_and_signing_environment_blocks(monkeypatch):
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "COSTFLOW_SOURCE_READ_TOKEN"):
        monkeypatch.setenv(name, "synthetic never logged")
    qa.clear_functional_download_credentials()
    assert not any(name in qa.os.environ for name in ("GITHUB_TOKEN", "GH_TOKEN", "COSTFLOW_SOURCE_READ_TOKEN"))
    monkeypatch.setenv("SIGNING_PFX_PASSWORD", "synthetic never read")
    with pytest.raises(RuntimeError, match="signing configuration"):
        qa.clear_functional_download_credentials()


def test_single_batch_clock_expires_without_per_phase_reset(monkeypatch):
    monkeypatch.setattr(qa.time, "monotonic", lambda: 1300)
    assert qa.functional_time_remaining(101) == 1
    for started in (100, 1301, float("nan")):
        with pytest.raises(RuntimeError, match="exhausted"):
            qa.functional_time_remaining(started)


def test_public_report_projects_only_safe_fields_and_preserves_native_failure(tmp_path):
    path = tmp_path / "summary.json"
    reading = {"sha256": "a" * 64, "bytes": 1, "cms_signature": True,
               "signer_thumbprint": "B" * 40, "unsigned_pack_generated": False,
               "native_os_trust": {**native(), "raw_api_body": "synthetic secret body"},
               "private_path": "synthetic private profile"}
    result = qa.write_functional_summary(path, {"commit": "c" * 40, "tree": "d" * 40},
        {"owner_binding_sha256": "e" * 64}, {"shipping_update_now": "not-executed"}, [reading])
    value = json.loads(path.read_bytes())
    assert value["pe_readbacks"][0]["native_os_trust"] == native()
    assert not value["formal_trust_acceptance_qualified"] and not value["release_qualified"]
    assert "secret body" not in path.read_text() and "private profile" not in path.read_text()
    assert result["bytes"] <= 2097152 and result["sha256"] == qa.digest(path)
    with pytest.raises(FileExistsError):
        qa.write_functional_summary(path, value["source"], value["bindings"], value["stages"], [reading])


@pytest.mark.parametrize("stage", ["raw_api_response", "prod_backup", "private_path"])
def test_unreviewed_report_fields_are_refused_before_write(tmp_path, stage):
    path = tmp_path / "summary.json"
    with pytest.raises(RuntimeError, match="invalid"):
        qa.write_functional_summary(path, {"commit": "c" * 40, "tree": "d" * 40},
            {"owner_binding_sha256": "e" * 64}, {stage: "passed"}, [])
    assert not path.exists()


def test_signed_pe_readback_preserves_untrusted_status_and_checks_signer(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.exe"
    path.write_bytes(b"synthetic bytes never executed")
    identity = {"bytes": path.stat().st_size, "sha256": qa.digest(path)}
    monkeypatch.setattr(signatures, "_native_trust", lambda _: native())
    monkeypatch.setattr(signatures, "_cms_payload", lambda _: b"synthetic cms")
    monkeypatch.setattr(signatures, "_cms_assessment", lambda _: {
        "cms_signature": True, "code_signing_eku": True, "signer_thumbprint": "A" * 40})
    result = qa.observe_functional_pe(path, identity, "A" * 40)
    assert result["native_os_trust"] == native()
    assert result["formal_acceptance_qualified"] is False
    with pytest.raises(RuntimeError, match="signer"):
        qa.observe_functional_pe(path, identity, "B" * 40)
    def mutate(_):
        path.write_bytes(b"changed")
        return native()
    monkeypatch.setattr(signatures, "_native_trust", mutate)
    with pytest.raises(RuntimeError):
        qa.observe_functional_pe(path, identity, "A" * 40)


def test_unsigned_setup_skips_cms_and_cannot_borrow_payload_signer(tmp_path, monkeypatch):
    path = tmp_path / "setup.exe"
    path.write_bytes(b"synthetic generated wrapper")
    identity = {"bytes": path.stat().st_size, "sha256": qa.digest(path)}
    monkeypatch.setattr(signatures, "_native_trust", lambda _: native("0x800b0100"))
    monkeypatch.setattr(signatures, "_cms_payload", lambda _: pytest.fail("No unsigned CMS"))
    result = qa.observe_functional_pe(path, identity, None, unsigned_generated=True)
    assert result["unsigned_pack_generated"] and not result["cms_signature"]
    with pytest.raises(RuntimeError):
        qa.observe_functional_pe(path, identity, "A" * 40, unsigned_generated=True)


def test_payload_inventory_drift_blocks_before_tool_download(tmp_path, monkeypatch, hosted):
    payload = tmp_path / "payload"
    payload.mkdir()
    (payload / "CostFlow.exe").write_bytes(b"synthetic")
    expected = packer.signing.inventory_rows(payload)
    (payload / "CostFlow.exe").write_bytes(b"mutated synthetic")
    monkeypatch.setattr(packer, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(packer, "download_tool", lambda *_: pytest.fail("No download"))
    with pytest.raises(packer.signing.PreparationError, match="inventory"):
        packer.pack_verified_payload(payload, "2.4.7-rc.1", tmp_path / "new-output", expected)
    assert not (tmp_path / "new-output").exists()


def test_ported_plain_value_error_remains_sanitized():
    assert packer.failure_code(ValueError("synthetic private path never serialized")) == "FIXTURE_UNCLASSIFIED_CODE"
    assert packer.failure_code(RuntimeError("synthetic source mismatch never serialized")) == "FIXTURE_UNCLASSIFIED_CODE"
    assert packer.failure_code(packer.signing.PreparationError("synthetic private path", "FIXTURE_LOCK_DRIFT")) == "FIXTURE_LOCK_DRIFT"


def test_pack_is_one_call_and_rejects_mutated_signed_input(tmp_path, monkeypatch, hosted):
    payload = tmp_path / "payload"
    (payload / "_internal").mkdir(parents=True)
    (payload / "CostFlow.exe").write_bytes(b"synthetic")
    (payload / "_internal/_baked_version.txt").write_text("2.4.7-rc.1")
    expected = packer.signing.inventory_rows(payload)
    monkeypatch.setattr(packer, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(packer.shutil, "which", lambda _: "synthetic-dotnet")
    monkeypatch.setattr(packer, "download_tool", lambda *_: None)
    monkeypatch.setattr(packer, "extract_locked_tool", lambda *_: Path("synthetic-vpk.dll"))
    calls = []
    def command(args, *_args, **kwargs):
        calls.append((args, kwargs))
        if args[-1] == "--list-runtimes":
            return "Microsoft.NETCore.App 8.0.1"
        (payload / "CostFlow.exe").write_bytes(b"synthetic mutation by fake pack")
        return ""
    monkeypatch.setattr(packer, "command", command)
    with pytest.raises(packer.signing.PreparationError, match="changed signed payload"):
        packer.pack_verified_payload(payload, "2.4.7-rc.1", tmp_path / "pack", expected)
    packs = [row for row in calls if "pack" in row[0]]
    assert len(packs) == 1 and packs[0][1]["timeout_seconds"] == 240
    assert "--signParams" not in packs[0][0]


@pytest.mark.parametrize("change", [None, "feed", "extracted_tool"])
def test_pack_rechecks_feed_and_all_invoked_tool_members(tmp_path, monkeypatch, hosted, change):
    payload = tmp_path / "payload"
    (payload / "_internal").mkdir(parents=True)
    (payload / "CostFlow.exe").write_bytes(b"synthetic")
    (payload / "_internal/_baked_version.txt").write_text("2.4.7-rc.1")
    expected = packer.signing.inventory_rows(payload)
    lock = {"package": {"sha256": qa.digest(payload / "CostFlow.exe")},
            "members": {name: {"bytes": 9, "sha256": hashlib.sha256(b"synthetic").hexdigest()}
                        for name in ("tools/net8.0/any/vpk.dll", "vendor/update.exe")}}
    control = tmp_path / "control"
    (control / "scripts").mkdir(parents=True)
    (control / "scripts/cloud_velopack_tool_lock.json").write_text(json.dumps(lock))
    monkeypatch.setattr(packer, "ROOT", control)
    monkeypatch.setattr(packer, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(packer, "validate_lock", lambda _: None)
    monkeypatch.setattr(packer.shutil, "which", lambda _: "synthetic-dotnet")
    monkeypatch.setattr(packer, "download_tool", lambda path, _: path.write_bytes(b"synthetic"))
    def extract(_archive, destination, _lock):
        for name in lock["members"]:
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"synthetic")
        return destination / "tools/net8.0/any/vpk.dll"
    monkeypatch.setattr(packer, "extract_locked_tool", extract)
    monkeypatch.setattr(packer, "validate_fixture_assets", lambda *_a, **_k: {"synthetic": True})
    calls = []
    def command(args, cwd, *_args, **_kwargs):
        calls.append(args)
        if args[-1] == "--list-runtimes":
            return "Microsoft.NETCore.App 8.0.1"
        full = cwd / "packages/CostFlow-2.4.7-rc.1-full.nupkg"
        full.write_bytes(b"synthetic full package")
        row = {"PackageId": "CostFlow", "Version": "2.4.7-rc.1", "Type": "Full", "FileName": full.name,
               "Size": full.stat().st_size, "SHA1": hashlib.sha1(full.read_bytes()).hexdigest(),
               "SHA256": "0" * 64 if change == "feed" else qa.digest(full)}
        (cwd / "packages/releases.win.json").write_text(json.dumps({"Assets": [row]}))
        if change == "extracted_tool":
            (cwd / "tool/vendor/update.exe").write_bytes(b"changed tool")
        return ""
    monkeypatch.setattr(packer, "command", command)
    if change:
        with pytest.raises(ValueError):
            packer.pack_verified_payload(payload, "2.4.7-rc.1", tmp_path / "pack", expected)
    else:
        result = packer.pack_verified_payload(payload, "2.4.7-rc.1", tmp_path / "pack", expected)
        assert result["pack_calls"] == 1 and result["patch_calls"] == 0
        assert not result["generated_setup_signing_qualified"] and not result["installer_executed"]
    assert len([args for args in calls if "pack" in args]) == 1


@pytest.mark.parametrize("name", sorted(historical.SECURITY_PROCESSES) + ["unknown.exe"])
def test_visible_security_and_unknown_windows_are_not_ignored(tmp_path, name):
    from test_cloud_windows_window_guard import SOURCE, payload, snapshot

    value = historical.validate_window_observation(payload(snapshot(tmp_path, name=name, hwnd=True, visible=True)), SOURCE)
    with pytest.raises(historical.InfrastructureFailure):
        qa.functional_window_policy(value, value, {}, tmp_path / "CostFlow.exe", {}, {})


def test_forged_login_target_cannot_hide_security_window(tmp_path):
    from test_cloud_windows_window_guard import SOURCE, payload, snapshot

    value = historical.validate_window_observation(payload(snapshot(tmp_path, name="smartscreen.exe", hwnd=True, visible=True)), SOURCE)
    owner = {key: value["processes"]["10"][key] for key in ("pid", "created", "path", "sha256")}
    with pytest.raises(RuntimeError, match="Security process"):
        qa.functional_window_policy(value, value, {20: owner}, tmp_path / "CostFlow.exe", {}, {})


@pytest.mark.parametrize("name", ["unknown.exe", "CostFlow.exe"])
def test_copied_foreign_identity_cannot_hide_a_warning_window(tmp_path, name):
    from test_cloud_windows_window_guard import SOURCE, payload, snapshot

    value = historical.validate_window_observation(payload(snapshot(tmp_path, name=name, hwnd=True, visible=True)), SOURCE)
    owner = {key: value["processes"]["10"][key] for key in ("pid", "created", "path", "sha256")}
    with pytest.raises(RuntimeError, match="Manifest-bound"):
        qa.functional_window_policy(value, value, {20: owner}, tmp_path / "actual/CostFlow.exe", {"sha256": "b" * 64}, {})


@pytest.mark.parametrize("modal", [True, False, None])
@pytest.mark.parametrize("change", [None, "pid", "path", "sha256", "session", "native", "root_hwnd",
    "read_failure", "property_failure", "security", "preexisting", "foreign_guard"])
def test_bound_updater_root_is_captured_but_never_exempted(tmp_path, monkeypatch, modal, change):
    proof = {"bytes": 3874440, "sha256": "3efb777551ccb3c9bdfbde6eadee65cfd35e9abaa1cdffd776242f139212ebde"}
    owner = {"pid": 10, "created": 1.0, "path": str(tmp_path / "Update.exe"), "sha256": proof["sha256"],
             "proof": proof, "binding": {}, "role": "shipping-updater"}
    window = {"hwnd": 20, "tid": 30, "pid": 10, "visible": True, "class_sha256": "b" * 64}
    process = {**{key: owner[key] for key in ("pid", "created", "path", "sha256")}, "session_id": 1}
    root = {"pid": 10, "native_hwnd": 20, "control_type_id": 50032,
            "is_dialog": modal, "is_modal": modal, "window_pattern": True, "property_errors": {}}
    metadata = {"uia": root, "private_name": "synthetic PRIVATE never published"}
    current = {"desktop": "WinSta0/Default", "active": True, "session_id": 1, "security": {},
               "processes": {"10": process}, "windows": {"20": window}, "passive": {"windows": {"20": metadata}}}
    baseline = {**current, "windows": {}, "processes": {}}
    if change in {"pid", "path", "sha256", "session"}:
        if change == "pid":
            window["pid"] = 11
        else:
            process[{"session": "session_id"}.get(change, change)] = "synthetic different"
    elif change == "root_hwnd":
        root["native_hwnd"] = 21
    elif change == "read_failure":
        metadata["error"] = {"predicate": "synthetic"}
    elif change == "property_failure":
        root["property_errors"]["is_modal"] = {"predicate": "synthetic failure"}
    elif change == "security":
        current["security"] = {"smartscreen.exe": [10]}
    elif change == "preexisting":
        baseline["windows"] = {"20": window}
    monkeypatch.setattr(historical, "gui_target_native_identity", lambda *_:
        (31 if change == "native" else 30, 10, "b" * 64))
    observations = []
    def other_guard(current, *_a, **_k):
        assert not current["windows"]
        if change == "foreign_guard":
            raise RuntimeError("Synthetic residual security or foreign window failure")
    monkeypatch.setattr(historical, "guard_window_scope", other_guard)
    with pytest.raises(RuntimeError) as failure:
        qa.functional_window_policy(current, baseline, {}, tmp_path / "CostFlow.exe", {}, {},
            updater_windows={20: owner}, updater_observations=observations)
    expected_type = (qa.UpdaterWindowObserved if change is None else
                     RuntimeError if change == "foreign_guard" else qa.FunctionalStageError)
    assert type(failure.value) is expected_type
    if expected_type is qa.FunctionalStageError:
        assert failure.value.checkpoint == "window-policy"
        code = {"pid": "wp-03-rejected", "path": "wp-03-rejected", "sha256": "wp-03-rejected",
                "session": "wp-03-rejected", "security": "wp-04-rejected", "preexisting": "wp-05-rejected"}
        assert failure.value.failure_code == code.get(change, "wp-06-rejected")
    assert len(observations) == (1 if change in {None, "foreign_guard"} else 0)
    if observations:
        assert observations[0]["is_modal"] is modal
        output = tmp_path / "summary.json"
        qa.write_functional_summary(output, {"commit": "c" * 40, "tree": "d" * 40},
            {"owner_binding_sha256": "e" * 64}, {"updater_progress": "blocked"}, [], updater_observations=observations)
        report = json.loads(output.read_bytes())["updater_windows"]
        assert report["unclassified"] and not report["window_contract_qualified"]
        assert not report["security_warning_absence_qualified"] and not report["input_sent"]
        assert "PRIVATE" not in output.read_text()


def test_updater_capture_cannot_publish_unreviewed_fields(tmp_path):
    with pytest.raises(RuntimeError, match="updater observation fields"):
        qa.write_functional_summary(tmp_path / "summary.json", {"commit": "c" * 40, "tree": "d" * 40},
            {"owner_binding_sha256": "e" * 64}, {}, [], updater_observations=[{"private_path": "synthetic private"}])
    assert not (tmp_path / "summary.json").exists()


@pytest.mark.parametrize("path_kind", ["symlink", "dotdot", "outside"])
def test_literal_pack_paths_refuse_aliases_and_scratch_escape(tmp_path, monkeypatch, hosted, path_kind):
    payload = tmp_path / "payload"
    payload.mkdir()
    (payload / "CostFlow.exe").write_bytes(b"synthetic")
    expected = packer.signing.inventory_rows(payload)
    output = tmp_path / "pack"
    if path_kind == "symlink":
        alias = tmp_path / "alias"
        alias.symlink_to(payload, target_is_directory=True)
        payload = alias
    elif path_kind == "dotdot":
        output = tmp_path / "child/../pack"
    else:
        output = tmp_path.parent / "outside-pack"
    monkeypatch.setattr(packer, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(packer, "download_tool", lambda *_: pytest.fail("No download"))
    with pytest.raises(packer.signing.PreparationError):
        packer.pack_verified_payload(payload, "2.4.7-rc.1", output, expected)


def test_update_warning_blocks_before_any_uia_or_invoke(tmp_path, monkeypatch):
    monkeypatch.setattr(historical, "hold_owned_handle", lambda *_: {"synthetic": True})
    closed = []
    monkeypatch.setattr(historical, "close_owned_handle", closed.append)
    monkeypatch.setattr(qa, "uia", lambda *_a, **_k: pytest.fail("No UIA action"))
    def blocked():
        raise RuntimeError("synthetic actual warning")
    with pytest.raises(RuntimeError, match="warning"):
        qa.invoke_functional_update(SimpleNamespace(pid=1), tmp_path / "CostFlow.exe", {}, "user", "update", blocked)
    assert len(closed) == 1


@pytest.mark.parametrize("inspect_only", [False, True])
@pytest.mark.parametrize("change", [None, "button_id", "username_id", "last_warning", "native_identity",
    "missing_once", "disabled_once", "missing_timeout", "ambiguous", "wrong_caption", "warning_after_final_bind"])
def test_update_action_is_bound_to_runtime_selector_and_hwnd(tmp_path, monkeypatch, change, inspect_only):
    from test_cloud_windows_historical_diagnostic import element, tree

    monkeypatch.setattr(historical, "hold_owned_handle", lambda *_: {"synthetic": True})
    closed, calls, guards = [], [], []
    monkeypatch.setattr(historical, "close_owned_handle", closed.append)
    bindings, late_warning = [], [False]
    def bind(*_a, **_k):
        bindings.append(True)
        if change == "warning_after_final_bind" and len(bindings) == 2:
            late_warning[0] = True
        return (1, 2, 3)
    monkeypatch.setattr(historical, "bind_gui_target", bind)
    monkeypatch.setattr(historical, "gui_target_native_identity", lambda *_: (1, 2, 4) if change == "native_identity" else (1, 2, 3))
    user = element(selector="user-runtime", isPassword=False)
    button = {"selector": "update-runtime", "name": "立即更新", "type": "Button",
              "isEnabled": True, "isOffscreen": False, "width": 80, "height": 24, "isInvokable": True}
    control_reads, searches, callbacks, clock = [], [], [], [0.0]
    monkeypatch.setattr(qa.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(qa.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))
    def ui(verb, _pid, *args, **kwargs):
        calls.append((verb, args, kwargs))
        assert "GITHUB_TOKEN" not in kwargs["env"]
        if verb == "inspect":
            return tree([user])
        assert kwargs["window"] == 123
        selector = args[0]
        if verb == "search":
            if selector == "立即更新":
                searches.append(True)
                if change == "missing_timeout" or change == "missing_once" and len(searches) == 1:
                    assert kwargs["allow_zero"] is True
                    raise LookupError("synthetic exact zero matches")
                if change == "ambiguous":
                    raise RuntimeError("synthetic ambiguous search")
                if change == "wrong_caption":
                    return {"matches": [{**button, "name": "another caption"}]}
            return {"matches": [user if selector == "reviewed-user" else button]}
        if verb == "get-value":
            return {"elementId": "wrong" if change == "username_id" else selector, "text": qa.USERNAME}
        if verb == "get-property":
            control_reads.append(selector)
            wrong = change == "button_id" and control_reads.count("update-runtime") == 2
            disabled = change == "disabled_once" and control_reads.count("update-runtime") == 1
            return {"elementId": "other-button" if wrong else selector,
                    "element": user if selector == "user-runtime" else {**button, "isEnabled": not disabled}}
        assert verb == "invoke" and args == ("update-runtime", "--action", "invoke")
        return {"elementId": selector, "hwnd": 123, "pattern": "InvokePattern",
                "requestedAction": "invoke", "performedAction": "invoke"}
    monkeypatch.setattr(qa, "uia", ui)
    def guard():
        guards.append(True)
        if change == "last_warning" and len(guards) == 3 or late_warning[0]:
            raise RuntimeError("synthetic late warning")
    process = SimpleNamespace(pid=2, create_time=lambda: 3)
    def run():
        return qa.invoke_functional_update(process, tmp_path / "CostFlow.exe", {}, "reviewed-user", "立即更新", guard,
            inspect_only=inspect_only, on_invoked=lambda: callbacks.append(True))
    if change in {None, "missing_once", "disabled_once"}:
        result = run()
        assert result["invoked"] is not inspect_only and not result["formal_acceptance_qualified"]
        assert len(callbacks) == (0 if inspect_only else 1)
        assert len([row for row in calls if row[0] == "invoke"]) == (0 if inspect_only else 1)
        if change is not None:
            assert len(searches) == 2
    else:
        with pytest.raises((RuntimeError, historical.InfrastructureFailure)):
            run()
        assert not any(row[0] == "invoke" for row in calls)
        assert not callbacks
        if change == "missing_timeout":
            assert clock[0] == 20
    assert len(closed) == 1


@pytest.mark.parametrize("envelope", [{"matchCount": 0, "hasMore": False, "matches": []},
    {"matchCount": False, "hasMore": False, "matches": []}, {"matchCount": 0, "matches": []},
    {"matchCount": 0, "hasMore": True, "matches": []}, {"matchCount": 0, "hasMore": False, "matches": [{}]},
    {"matchCount": 2, "hasMore": False, "matches": [{}, {}]}])
def test_only_exact_zero_search_envelope_is_retryable(monkeypatch, envelope):
    monkeypatch.setattr(qa, "command", lambda *_a, **_k: json.dumps(envelope))
    error = LookupError if type(envelope.get("matchCount")) is int and envelope == {
        "matchCount": 0, "hasMore": False, "matches": []} else RuntimeError
    with pytest.raises(error):
        qa.uia("search", 1, "立即更新", window=2, allow_zero=True)
    with pytest.raises(RuntimeError):
        qa.uia("search", 1, "立即更新", window=2)


def test_original_strict_signature_still_refuses_untrusted(monkeypatch):
    monkeypatch.setattr(qa, "command", lambda *_a, **_k: '{"status":"NotTrusted","signer":"' + qa.SIGNER + '"}')
    with pytest.raises(RuntimeError, match="Native Authenticode"):
        qa.signature(Path("synthetic.exe"))


@pytest.fixture
def native_flow_simulation(tmp_path, monkeypatch):
    """Controller contract against fake native objects, with no OS child execution."""
    import os
    import shutil

    import psutil
    from test_cloud_windows_historical_diagnostic import element

    root = tmp_path / "flow"
    packages = root / "pack/packages"
    packages.mkdir(parents=True)
    candidate_files = {"CostFlow.exe": b"candidate main", "Squirrel.exe": b"generated update",
        "CostFlow_ExecutionStub.exe": b"generated stub", "sq.version": b"<package><version>2.4.7-rc.1</version></package>"}
    baseline_files = {"CostFlow.exe": b"historical main", "Squirrel.exe": b"historical update",
        "sq.version": b"<package><version>2.4.6</version></package>"}
    full = packages / "CostFlow-2.4.7-rc.1-full.nupkg"
    baseline_full = tmp_path / "baseline.nupkg"
    for package, blobs in ((full, candidate_files), (baseline_full, baseline_files)):
        with zipfile.ZipFile(package, "w") as archive:
            for name, raw in blobs.items():
                archive.writestr("lib/app/" + name, raw)
    baseline_setup = tmp_path / "baseline-Setup.exe"
    baseline_setup.write_bytes(b"fake historical Setup")
    setup = packages / "CostFlow-win-Setup.exe"
    setup.write_bytes(b"fake generated Setup")
    (packages / "releases.win.json").write_text(json.dumps({"Assets": [{"FileName": full.name}]}))
    context = {"version": "2.4.7-rc.1", "baseline": {"setup": baseline_setup, "full": baseline_full}}
    source = {"commit": "a" * 40, "tree": "b" * 40}
    packed = {"pack_calls": 1, "patch_calls": 0, "installer_executed": False,
              "packages": packer.signing.inventory_rows(packages)}
    stages = dict.fromkeys(("candidate_first_install", "baseline_for_setup", "ordinary_setup_upgrade",
        "baseline_for_shipping", "login_update_preflight", "shipping_update_now", "updater_progress", "automatic_restart",
        "second_cold_gui", "profile_preserved"), "not-executed")
    stages["cleanup"] = "passed"
    real_inventory, real_digest = packer.signing.inventory_rows, qa.digest
    legacy = {b"historical main": (32194136, "8931a9420e9c20abfade8d635f937377970491a1f43f32232cbc3834c4197b95"),
              b"historical update": (3874440, "3efb777551ccb3c9bdfbde6eadee65cfd35e9abaa1cdffd776242f139212ebde")}
    def inventory(path):
        rows = real_inventory(path)
        for row in rows:
            raw = (path / row["path"]).read_bytes()
            if raw in legacy:
                row["bytes"], row["sha256"] = legacy[raw]
        return rows
    def digest(path):
        raw = path.read_bytes()
        return legacy[raw][1] if raw in legacy else real_digest(path)
    def bound(path, size, sha):
        if path == baseline_setup:
            assert size == 184105920
            assert sha == "dce2316f36870ea002a5e7bd7c7b375ca763c6c2d08f88c91df766a58f58a001"
        else:
            row = next(row for row in inventory(path.parent) if row["path"] == path.name)
            assert (row["bytes"], row["sha256"]) == (size, sha)
    monkeypatch.setattr(packer.signing, "inventory_rows", inventory)
    monkeypatch.setattr(qa, "digest", digest)
    monkeypatch.setattr(historical.signatures, "_bound_file", bound)
    monkeypatch.setenv("APPDATA", str(tmp_path / "fake-profile"))
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic must never reach a child")
    monkeypatch.setenv("COSTFLOW_SOURCE_READ_TOKEN", "synthetic must never reach a child")
    clock = [0.0]
    monkeypatch.setattr(qa.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(qa.time, "sleep", lambda _: clock.__setitem__(0, clock[0] + 20))
    class Thread:
        def __init__(self, *args, **kwargs):
            self.ident, self.alive = None, False
        def start(self):
            self.ident, self.alive = 1, True
        def join(self, **kwargs):
            self.alive = False
        def is_alive(self):
            return self.alive
    monkeypatch.setattr(qa.threading, "Thread", Thread)
    processes, launches, probes, handles, readings = {}, [], [], [], []
    mode, transition, native_clock = [None], {}, [1000]
    def tick():
        native_clock[0] += 100
        return native_clock[0]
    class Process:
        def __init__(self, path, parent, args=(), *, pid=None):
            self.pid = pid if pid is not None else 100 + len(processes)
            self.path, self.parent, self.args = Path(path).resolve(), parent, list(args)
            self.creation, self.exit_filetime, self.returncode = tick(), 0, None
            self.held = False
            processes[self.pid] = self
        @property
        def info(self):
            return {"pid": self.pid, "ppid": self.parent, "exe": str(self.path),
                    "name": self.path.name, "cmdline": self.args}
        def create_time(self):
            return self.creation / 100
        def exe(self):
            return str(self.path)
        def ppid(self):
            return self.parent
        def exit(self, code=0):
            self.exit_filetime, self.returncode = tick(), code
        def poll(self):
            if "Setup.exe" in self.path.name and self.returncode is None:
                self.exit()
            return self.returncode
        def terminate(self):
            self.exit(1)
        def wait(self, timeout):
            assert timeout > 0 and self.returncode is not None
            return self.returncode
    controller = Process(Path(qa.sys.executable), 0, pid=os.getpid())
    def popen(args, **kwargs):
        assert not any("TOKEN" in key or "PFX" in key for key in kwargs["env"])
        path = Path(args[0])
        proc = Process(path, controller.pid, args)
        launches.append(proc)
        if "Setup.exe" in path.name:
            install = Path(args[args.index("--installto") + 1])
            blobs = baseline_files if path == baseline_setup else candidate_files
            current = install / "current"
            current.mkdir(parents=True, exist_ok=True)
            for name, raw in blobs.items():
                (current / name).write_bytes(raw)
            if path == baseline_setup:
                (install / "Update.exe").write_bytes(b"historical update")
        return proc
    monkeypatch.setattr(qa.subprocess, "Popen", popen)
    monkeypatch.setattr(psutil, "process_iter", lambda *_: list(processes.values()))
    def get_process(pid):
        proc = processes[pid]
        if mode[0] == "adoption_failure" and proc is not controller:
            raise RuntimeError("synthetic lookup failed")
        return proc
    monkeypatch.setattr(psutil, "Process", get_process)
    def hold(pid, path, launcher=None, *, terminate_owned=False):
        proc = processes[pid]
        proc.held = True
        assert proc.path == path
        assert terminate_owned
        return {"api": None, "handle": proc, "identity": {"pid": pid, "path": path, "creation": proc.creation},
                "terminate_owned": terminate_owned}
    monkeypatch.setattr(historical, "hold_owned_handle", hold)
    monkeypatch.setattr(historical, "close_owned_handle", lambda binding: handles.append(binding["handle"].pid))
    monkeypatch.setattr(historical, "bind_owned_process", lambda _ps, p, path, proof, parent, *_:
        bound(path, proof["bytes"], proof["sha256"]) if p.parent == parent else pytest.fail("Parent differs"))
    def apply_if_ready():
        if not transition or transition["applied"] or not transition["updater"].held or mode[0] == "progress":
            return
        old, updater, install = transition["old"], transition["updater"], transition["install"]
        old.exit()
        for name, raw in candidate_files.items():
            (install / "current" / name).write_bytes(raw)
        if mode[0] != "missing_restart":
            new = Process(install / "current/CostFlow.exe", updater.pid)
            transition["new"] = new
        updater.exit()
        if mode[0] == "parent_lifetime":
            transition["new"].creation = updater.exit_filetime + 1
        transition["applied"] = True
    def read(_api, proc, *, include_image=True, exit_times=False):
        apply_if_ready()
        if include_image:
            return {"pid": proc.pid, "creation": proc.creation, "path": proc.path}
        return {"pid": proc.pid, "creation": proc.creation, "exit_code": proc.returncode or 0,
                "exited": proc.returncode is not None, **({"exit_filetime": proc.exit_filetime} if exit_times else {})}
    monkeypatch.setattr(historical, "read_owned_handle", read)
    monkeypatch.setattr(historical, "stop_owned_handle", lambda binding, timeout: binding["handle"].exit(1) or True)
    monkeypatch.setattr(historical, "python_ownership", lambda: {})
    def probe(*args, **kwargs):
        assert kwargs["role"] == "probe" and type(kwargs["timeout"]) is int and kwargs["timeout"] > 0
        probes.append(args[args.index("--probe") + 1])
        return {"cache_canonical_hash": "d" * 64}
    monkeypatch.setattr(historical, "run_json", probe)
    monkeypatch.setattr(historical, "valid_probe_receipt", lambda _: True)
    monkeypatch.setattr(historical, "bind_gui_target", lambda hwnd, pid, *_a, **_k: (pid, hwnd, "c" * 64))
    monkeypatch.setattr(historical, "gui_target_native_identity", lambda hwnd, pid, *_a: (pid, hwnd, "c" * 64))
    monkeypatch.setattr(historical, "window_kind", lambda *_: "login-candidate")
    snapshots = []
    def snapshot(*_args, **_kwargs):
        snapshots.append(True)
        if mode[0] == "initial_guard" and len(snapshots) == 2:
            raise RuntimeError("synthetic initial guard failure")
        live = [proc for proc in processes.values() if proc.returncode is None and proc.path.name == "CostFlow.exe"]
        if mode[0] == "progress" and transition:
            live.append(transition["updater"])
        return {"windows": {str(p.pid): {"hwnd": p.pid + 1000, "pid": p.pid, "visible": True} for p in live},
                "processes": {}, "active": True, "desktop": "WinSta0/Default", "session_id": 1, "security": {}}
    monkeypatch.setattr(historical, "observe_windows", snapshot)
    def policy(current, _baseline, logins, *_args, **kwargs):
        assert not kwargs["startup_windows"]
        if kwargs["updater_windows"]:
            assert mode[0] == "progress"
            assert next(iter(kwargs["updater_windows"].values()))["proof"] == {
                "bytes": 3874440, "sha256": "3efb777551ccb3c9bdfbde6eadee65cfd35e9abaa1cdffd776242f139212ebde"}
            raise qa.UpdaterWindowObserved("synthetic updater content remains unclassified")
        assert {w["hwnd"] for w in current["windows"].values()} == set(logins)
    monkeypatch.setattr(qa, "functional_window_policy", policy)
    user = element(selector="actual-runtime-username", isPassword=False)
    def uia(verb, pid, *args, **kwargs):
        assert not any("TOKEN" in key or "PFX" in key for key in kwargs["env"])
        hwnd = pid + 1000
        assert kwargs["window"] == hwnd
        if verb == "inspect":
            return {"windows": [{"hwnd": hwnd, "elements": [user]}]}
        if verb == "get-property":
            return {"elementId": args[0], "element": user}
        assert verb == "get-value"
        return {"elementId": args[0], "text": qa.USERNAME}
    monkeypatch.setattr(qa, "uia", uia)
    def close(proc, **kwargs):
        kwargs["before_close"](kwargs["window"])
        proc.exit()
    monkeypatch.setattr(qa, "native_close", close)
    def invoke(old, image, proof, _username, update, guard, **kwargs):
        assert update == "立即更新" and callable(kwargs["timeout"])
        assert qa._functional_timeout(kwargs["timeout"]) > 0
        guard()
        if kwargs.get("inspect_only"):
            if mode[0] == "ui_preflight":
                raise RuntimeError("synthetic login preflight failure")
            assert "on_invoked" not in kwargs and not transition
            if mode[0] == "ui_preflight_expiry":
                clock[0] += 20
            return {"invoked": False}
        install = image.parent.parent
        package = install / "packages" / full.name
        package.parent.mkdir()
        shutil.copyfile(full, package)
        args = [str(install / "Update.exe"), "--verbose", "--log", str(tmp_path / "fake-profile/CostFlow/velopack.log"),
                "apply", "--package", str(package), "--waitPid", str(old.pid)]
        updater = Process(install / "Update.exe", old.pid, args)
        transition.update(old=old, updater=updater, install=install, applied=False)
        kwargs["on_invoked"]()
        guard()
    monkeypatch.setattr(qa, "invoke_functional_update", invoke)
    def pe(_path, proof, _signer, **kwargs):
        kwargs["readings"].append({"sha256": proof["sha256"], "bytes": proof["bytes"]})
    monkeypatch.setattr(qa, "observe_functional_pe", pe)
    server = SimpleNamespace(server_port=12345)
    monkeypatch.setattr(historical, "loopback_server", lambda _: server)
    for name in ("start_loopback", "loopback_selfcheck", "loopback_health", "stop_loopback"):
        monkeypatch.setattr(historical, name, lambda *_a, **_k: None)
    diagnostic = qa.diagnostic_state()
    progress = qa.FunctionalStageDiagnostics(payload_error_type=qa.PayloadReadbackError)
    def run(chosen=None, scope="full"):
        mode[0] = chosen
        qa.functional_native_flow(context, packed, root, source, 0.0, stages, readings, scope=scope, diagnostic=diagnostic,
                                  stage_diagnostics=progress)
    return SimpleNamespace(run=run, stages=stages, launches=launches, probes=probes, processes=processes,
        handles=handles, packed=packed, setup=setup, root=root, transition=transition, diagnostic=diagnostic,
        progress=progress, Process=Process)


def test_full_fake_flow_reaches_three_install_paths_restart_and_one_profile(native_flow_simulation):
    sim = native_flow_simulation
    sim.run()
    assert all(state == "passed" for name, state in sim.stages.items() if name != "updater_progress")
    assert sim.stages["updater_progress"] == "not-executed"
    setups = [p for p in sim.launches if "Setup.exe" in p.path.name]
    assert len(setups) == 4
    assert [Path(p.args[p.args.index("--installto") + 1]).name for p in setups] == [
        "first", "ordinary", "ordinary", "shipping"]
    assert sim.probes.count("seed") == 1 and sim.probes.count("read") == 7
    manual_shipping = [p for p in sim.launches if p.path == sim.root / "shipping/current/CostFlow.exe"]
    assert len(manual_shipping) == 2  # old GUI plus second cold launch; no restart fallback
    assert all(p.returncode == 0 for p in sim.launches)
    assert sim.transition["new"].pid in sim.handles


@pytest.mark.parametrize("mode,blocked", [("progress", "updater_progress"),
    ("missing_restart", "automatic_restart"), ("parent_lifetime", "updater_progress"),
    ("adoption_failure", "candidate_first_install"), ("ui_preflight", "login_update_preflight")])
def test_fake_native_failures_remain_blocked_with_no_acceptance_fallback(native_flow_simulation, mode, blocked):
    sim = native_flow_simulation
    with pytest.raises(RuntimeError):
        sim.run(mode)
    assert sim.stages[blocked] == "blocked"
    assert sim.stages["profile_preserved"] == "not-executed"
    if mode == "progress":
        assert sim.stages["shipping_update_now"] == "passed"
    if mode in {"progress", "parent_lifetime", "adoption_failure"}:
        assert sim.stages["cleanup"] == "failed"
    assert all(p.returncode is not None for p in sim.launches)


@pytest.mark.parametrize("mode", [None, "progress", "ui_preflight"])
def test_shipping_observation_reuses_one_root_without_full_acceptance(native_flow_simulation, mode):
    sim = native_flow_simulation
    if mode is None:
        sim.run(scope="shipping-observation")
    else:
        with pytest.raises(RuntimeError):
            sim.run(mode, scope="shipping-observation")
    assert [Path(p.args[p.args.index("--installto") + 1]).name for p in sim.launches if "Setup.exe" in p.path.name] == ["shipping"]
    assert all(sim.stages[name] == "not-executed" for name in (
        "candidate_first_install", "baseline_for_setup", "ordinary_setup_upgrade"))
    assert sim.probes.count("seed") == 1
    if mode == "progress":
        assert sim.stages["login_update_preflight"] == sim.stages["shipping_update_now"] == "passed"
        assert sim.stages["updater_progress"] == "blocked" and sim.stages["cleanup"] == "failed"
        assert sim.diagnostic == {"expected_window_observed": True, "other_window_guards_passed": True,
                                 "owned_cleanup_completed": True, "cleanup_failures": 0, "forced_owned_stops": 2}
    if mode == "ui_preflight":
        assert not sim.transition and sim.stages["shipping_update_now"] == "not-executed"


def test_shipping_initial_guard_failure_does_not_mark_omitted_stages(native_flow_simulation):
    sim = native_flow_simulation
    with pytest.raises(RuntimeError, match="initial guard"):
        sim.run("initial_guard", scope="shipping-observation")
    assert all(sim.stages[name] == "not-executed" for name in (
        "candidate_first_install", "baseline_for_setup", "ordinary_setup_upgrade"))
    assert sim.stages["baseline_for_shipping"] == "blocked" and not sim.launches


def test_shipping_preflight_and_invoke_share_readiness_deadline(native_flow_simulation):
    sim = native_flow_simulation
    with pytest.raises(RuntimeError, match="Shared login"):
        sim.run("ui_preflight_expiry", scope="shipping-observation")
    assert sim.stages["login_update_preflight"] == "passed"
    assert sim.stages["shipping_update_now"] == "blocked" and not sim.transition


def test_pack_output_drift_blocks_before_native_launch(native_flow_simulation):
    sim = native_flow_simulation
    sim.setup.write_bytes(b"synthetic post-pack mutation")
    with pytest.raises(RuntimeError, match="pack output changed"):
        sim.run()
    assert not sim.launches


@pytest.mark.parametrize("scope", ["full", "shipping-observation"])
@pytest.mark.parametrize("scenario", ["passed", "visible_progress", "native_bad_digest"])
def test_unified_entry_fake_intake_pack_flow_and_sanitized_terminal(synthetic_intake, tmp_path, monkeypatch, hosted, scenario, scope):
    binding, archive, baseline = synthetic_intake()
    source = {"commit": "a" * 40, "tree": "b" * 40}
    monkeypatch.setenv("GITHUB_REPOSITORY", "justintanghx/CostFlow-Signing")
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic credential must be cleared")
    monkeypatch.setenv("COSTFLOW_SOURCE_READ_TOKEN", "synthetic credential must be cleared")
    monkeypatch.setattr(qa, "sys", SimpleNamespace(platform="win32"))
    checks, packs = [], []
    monkeypatch.setattr(qa.cloud_dev, "check_source", lambda **values: checks.append(values) if values == source else pytest.fail("Wrong controls source"))
    if scenario == "native_bad_digest":
        monkeypatch.setattr(signatures, "_native_trust", lambda _: native("0x80096010"))
    else:
        def pe(_path, proof, _signer, **kwargs):
            assert kwargs["bind_owner_certificate"] is True and kwargs["timeout"]() > 0
            assert "GITHUB_TOKEN" not in qa.os.environ and "COSTFLOW_SOURCE_READ_TOKEN" not in qa.os.environ
            kwargs["readings"].append({"sha256": proof["sha256"], "bytes": proof["bytes"], "native_os_trust": native(),
                "cms_signature": True, "cms_assessed": True, "signer_thumbprint": qa.SIGNER, "unsigned_pack_generated": False})
        monkeypatch.setattr(qa, "observe_functional_pe", pe)
    def pack(payload, version, output, inventory, **kwargs):
        assert scenario != "native_bad_digest"
        assert packer.signing.inventory_rows(payload) == inventory
        assert version == "2.4.7-rc.1" and 0 < kwargs["deadline"] - qa.time.monotonic() <= 1170
        packs.append(output)
        return {"synthetic": True}
    monkeypatch.setattr(packer, "pack_verified_payload", pack)
    def flow(context, packed, root, controls, started, stages, readings, **kwargs):
        assert context["inventory"] and packed == {"synthetic": True} and controls == source
        assert qa.functional_time_remaining(started) <= 1200
        assert kwargs["scope"] == scope
        for name in ("candidate_first_install", "baseline_for_setup", "ordinary_setup_upgrade"):
            if scope == "full":
                stages[name] = "passed"
        for name in ("baseline_for_shipping", "login_update_preflight", "shipping_update_now"):
            stages[name] = "passed"
        if scenario == "visible_progress":
            stages["updater_progress"] = "blocked"
            raise RuntimeError("synthetic private observer body never published")
        for name in ("automatic_restart", "second_cold_gui", "profile_preserved"):
            stages[name] = "passed"
    monkeypatch.setattr(qa, "functional_native_flow", flow)
    output = tmp_path / "entry"
    result = qa.run_payload_functional(binding, archive, *baseline, str(output), source, qa.PAYLOAD_QA_CONFIRM,
                                      datetime.now(UTC).isoformat(), scope=scope)
    report = json.loads((output / "reports/summary.json").read_bytes())
    assert result["passed"] == (scenario == "passed" and scope == "full")
    assert result["scope"] == report["scope"] == scope
    if scope == "shipping-observation":
        assert all(report["stages"][name] == "not-executed" for name in (
            "candidate_first_install", "baseline_for_setup", "ordinary_setup_upgrade"))
    assert result["release_qualified"] is False and result["binary_upload"] is False
    assert report["formal_trust_acceptance_qualified"] is False and report["trust_store_changed"] is False
    assert checks == [source, source]
    assert len(packs) == (0 if scenario == "native_bad_digest" else 1)
    assert report["required_retention_days"] == 1 and result["summary"]["bytes"] <= 2097152
    assert "private observer body" not in (output / "reports/summary.json").read_text()
    if scenario == "visible_progress":
        assert report["stages"]["shipping_update_now"] == "passed"
        assert report["stages"]["updater_progress"] == "blocked" and report["stages"]["automatic_restart"] == "not-executed"
    if scenario == "native_bad_digest":
        assert report["stages"]["payload_readback"] == "blocked"
        assert report["pe_readbacks"][0]["native_os_trust"]["status"] == "0x80096010"
        assert result["payload_readback_diagnostic"] == {
            "checkpoint": "native-policy", "failure_code": "native-policy-blocked"}
    else:
        assert result["payload_readback_diagnostic"] == {"checkpoint": "completed", "failure_code": None}
    assert result["payload_readback_diagnostic"] == report["payload_readback_diagnostic"]


READBACK_SECRET = 'Bearer SYNTHETIC_PRIVATE_TOKEN; C:\\synthetic-private\\profile; {"receipt":"PRIVATE_RECEIPT_BODY"}; https://example.invalid/api?secret=PRIVATE_API_BODY'


@pytest.fixture
def readback_entry(synthetic_intake, tmp_path, monkeypatch, hosted, capsys):
    """Real entry/projection with fake receipts, public certificate and native adapters."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs7

    binding, archive, baseline = synthetic_intake()
    source = {"commit": "a" * 40, "tree": "b" * 40}
    output = tmp_path / "diagnostic-run"
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("No network in readback tests"))
    monkeypatch.setenv("GITHUB_REPOSITORY", "justintanghx/CostFlow-Signing")
    monkeypatch.setenv("GITHUB_TOKEN", "SYNTHETIC_PRIVATE_TOKEN")
    monkeypatch.setattr(qa, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(qa.cloud_dev, "check_source", lambda **values: None)
    monkeypatch.setattr(qa, "payload_qa_binding", lambda *_: binding)
    monkeypatch.setattr(signatures, "_native_trust", lambda _: native())
    monkeypatch.setattr(signatures, "_cms_payload", lambda _: b"synthetic CMS never executed")
    monkeypatch.setattr(signatures, "_cms_assessment", lambda _: {
        "cms_signature": True, "code_signing_eku": True, "signer_thumbprint": qa.SIGNER})
    # No private key: a synthetic public RSA value and explicit in-memory DER/hash
    # substitutes exercise the owner-check boundary, not real cryptographic acceptance.
    key = rsa.RSAPublicNumbers(65537, (1 << 4095) + 123).public_key()
    der = b"synthetic-owner-certificate".ljust(1396, b"x")
    spki = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    certificate = SimpleNamespace(fingerprint=lambda _: bytes.fromhex(qa.SIGNER),
                                  public_bytes=lambda _: der, public_key=lambda: key)
    original_sha = hashlib.sha256

    def synthetic_owner_hash(data=b"", *args, **kwargs):
        if data == der:
            return SimpleNamespace(hexdigest=lambda: "7b250c5ba84981a81d2077fb3a5392be0d6610903c3e7bf6557e34e426b3e19e")
        if data == spki:
            return SimpleNamespace(hexdigest=lambda: "0dfc38d9cae8e1648b1c3076c5204956a55f9dcf6a4575265fbf501903265c87")
        return original_sha(data, *args, **kwargs)

    monkeypatch.setattr(hashlib, "sha256", synthetic_owner_hash)
    monkeypatch.setattr(pkcs7, "load_der_pkcs7_certificates", lambda _: [certificate])
    monkeypatch.setattr(packer, "pack_verified_payload", lambda *_a, **_k: pytest.fail("No pack after blocked readback"))
    monkeypatch.setattr(qa, "functional_native_flow", lambda *_a, **_k: pytest.fail("No install or GUI"))

    public_logs = []
    def run(allow_historical_logs=False):
        monkeypatch.setattr(sys, "argv", ["acceptance", "--profile", "payload-247", "--apply",
            "--freeze", str(Path(qa.__file__).with_name("cloud_windows_payload_qa_binding.json")),
            "--freeze-sha256", qa.PAYLOAD_QA_BINDING_SHA256, "--signed-archive", str(archive),
            "--baseline-setup", str(baseline[0]), "--baseline-full", str(baseline[1]),
            "--output", str(output), "--source-commit", source["commit"], "--source-tree", source["tree"],
            "--confirm", qa.PAYLOAD_QA_CONFIRM, "--batch-started-utc", datetime.now(UTC).isoformat(),
            "--payload-scope", "shipping-observation"])
        assert qa.main() == 1
        printed = capsys.readouterr()
        if allow_historical_logs:
            public_logs[:] = [json.loads(line) for line in printed.err.splitlines()]
            assert all(set(line) <= {"historical_infrastructure", "state", "observer_failure"} for line in public_logs)
        else:
            assert not printed.err
        result = json.loads(printed.out)
        path = output / "reports/summary.json"
        report = json.loads(path.read_bytes())
        assert result["payload_readback_diagnostic"] == report["payload_readback_diagnostic"]
        assert result["passed"] is False and report["functional_passed"] is False
        assert all(report[key] is False for key in ("release_qualified", "formal_trust_acceptance_qualified",
                                                   "trust_store_changed", "private_key_used"))
        assert all(marker not in printed.out + printed.err + path.read_text() for marker in (
            READBACK_SECRET, "PRIVATE_TOKEN", "synthetic-private", "PRIVATE_RECEIPT_BODY", "PRIVATE_API_BODY",
            "PRIVATE_EXCEPTION_NAME"))
        assert "GITHUB_TOKEN" not in qa.os.environ
        assert qa.check_safe_functional_summary(path, qa.digest(path), source)["safe_public_summary"]
        return result, report

    return SimpleNamespace(run=run, binding=binding, archive=archive, baseline=baseline,
                           output=output, pkcs7=pkcs7, public_logs=public_logs)


@pytest.mark.parametrize("checkpoint", list(qa.PAYLOAD_READBACK_FAILURES))
@pytest.mark.parametrize("known", [True, False])
def test_readback_each_operation_failure_reaches_safe_summary_and_stdout(readback_entry, monkeypatch, checkpoint, known):
    entry = readback_entry
    error = (qa.PayloadReadbackError(checkpoint, READBACK_SECRET) if known else
             type("PRIVATE_EXCEPTION_NAME", (Exception,), {})(READBACK_SECRET))
    error.raw_receipt = READBACK_SECRET
    error.api_body = READBACK_SECRET
    fired = []

    def inject(owner, name, predicate=lambda *_a, **_k: True):
        original = getattr(owner, name)

        def operation(*args, **kwargs):
            if not fired and predicate(*args, **kwargs):
                fired.append(checkpoint)
                raise error
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, operation)

    if checkpoint == "intake":
        inject(packer.signing, "_ordinary", lambda path, **_: path == entry.archive)
    elif checkpoint == "receipt-binding":
        inject(packer.signing, "_unique_object")
    elif checkpoint == "inventory":
        inject(packer.signing, "_declared_inventory")
    elif checkpoint == "extraction":
        inject(zipfile.ZipFile, "open", lambda _zip, member, *_a, **_k:
               isinstance(member, zipfile.ZipInfo) and member.filename.startswith("payload/"))
    elif checkpoint == "baseline":
        inject(packer.signing, "_ordinary", lambda path, **_: path in entry.baseline)
    elif checkpoint == "native-call":
        inject(signatures, "_native_trust")
    elif checkpoint == "native-policy":
        inject(qa, "functional_native_policy")
    elif checkpoint == "cms":
        inject(signatures, "_cms_assessment")
    elif checkpoint == "owner-certificate":
        inject(entry.pkcs7, "load_der_pkcs7_certificates")
    else:
        calls = []

        def final_call(*_):
            calls.append(True)
            return len(calls) == 2

        inject(signatures, "_bound_file", final_call)
    result, report = entry.run()
    assert fired == [checkpoint]
    assert result["payload_readback_diagnostic"] == {
        "checkpoint": checkpoint,
        "failure_code": qa.PAYLOAD_READBACK_FAILURES[checkpoint] if known and checkpoint != "receipt-binding" else "operation-failed"}
    assert report["stages"]["owner_binding"] == "passed" and report["stages"]["payload_readback"] == "blocked"
    assert all(report["stages"][stage] == "not-executed" for stage in (
        "pack_readback", "candidate_first_install", "ordinary_setup_upgrade", "shipping_update_now"))


@pytest.mark.parametrize("change,checkpoint,code", [
    ("outer", "intake", "intake-rejected"),
    ("receipt", "receipt-binding", "receipt-binding-rb01-02-receipt_set-rejected"),
    ("inventory", "inventory", "inventory-rejected"),
    ("baseline", "baseline", "baseline-rejected"),
    ("native-policy", "native-policy", "native-policy-blocked"),
    ("cms", "cms", "cms-rejected"),
    ("owner-certificate", "owner-certificate", "owner-certificate-rejected"),
])
def test_readback_actual_guard_refusals_keep_fail_closed(readback_entry, monkeypatch, change, checkpoint, code):
    entry = readback_entry
    if change == "outer":
        entry.archive.write_bytes(entry.archive.read_bytes() + b"synthetic drift")
    elif change == "receipt":
        entry.binding["success_receipts_total_bytes"] += 1
    elif change == "inventory":
        entry.binding["payload_file_count"] += 1
    elif change == "baseline":
        entry.baseline[0].write_bytes(b"synthetic drift")
    elif change == "native-policy":
        monkeypatch.setattr(signatures, "_native_trust", lambda _: native("0x80096010"))
    elif change == "cms":
        monkeypatch.setattr(signatures, "_cms_assessment", lambda _: {
            "cms_signature": False, "code_signing_eku": False, "signer_thumbprint": None})
    else:
        monkeypatch.setattr(entry.pkcs7, "load_der_pkcs7_certificates", lambda _: [])
    result, report = entry.run()
    assert result["payload_readback_diagnostic"] == {"checkpoint": checkpoint, "failure_code": code}
    assert report["stages"]["payload_readback"] == "blocked" and report["stages"]["pack_readback"] == "not-executed"


def test_readback_success_is_not_overwritten_by_later_pack_failure(readback_entry, monkeypatch):
    def block_pack(*_args, **_kwargs):
        raise RuntimeError(READBACK_SECRET)

    monkeypatch.setattr(packer, "pack_verified_payload", block_pack)
    result, report = readback_entry.run()
    assert result["payload_readback_diagnostic"] == {"checkpoint": "completed", "failure_code": None}
    assert report["stages"]["payload_readback"] == "passed" and report["stages"]["pack_readback"] == "blocked"


def test_readback_final_file_drift_still_blocks_after_cms(readback_entry, monkeypatch):
    original = signatures._cms_assessment

    def mutate_after_assessment(payload):
        value = original(payload)
        (readback_entry.output / "intake/payload/CostFlow.exe").write_bytes(b"synthetic final drift")
        return value

    monkeypatch.setattr(signatures, "_cms_assessment", mutate_after_assessment)
    result, report = readback_entry.run()
    assert result["payload_readback_diagnostic"] == {
        "checkpoint": "final-file-readback", "failure_code": "operation-failed"}
    assert report["stages"]["payload_readback"] == "blocked" and report["stages"]["pack_readback"] == "not-executed"


@pytest.mark.parametrize("budgets,checkpoint,code", [
    ([34], "native-call", "native-call-rejected"), ([40, 34], "cms", "cms-rejected")])
def test_readback_original_native_and_cms_budgets_remain_blocking(readback_entry, monkeypatch, budgets, checkpoint, code):
    remaining = iter(budgets)
    monkeypatch.setattr(qa, "_functional_timeout", lambda _: next(remaining))
    result, report = readback_entry.run()
    assert result["payload_readback_diagnostic"] == {"checkpoint": checkpoint, "failure_code": code}
    assert report["stages"]["payload_readback"] == "blocked" and report["stages"]["pack_readback"] == "not-executed"


@pytest.mark.parametrize("kind", ["subclass", "wrong-checkpoint", "tampered-checkpoint", "missing-checkpoint", "foreign-error"])
def test_readback_unmapped_or_spoofed_error_is_operation_failed(readback_entry, monkeypatch, kind):
    error = qa.PayloadReadbackError("intake", READBACK_SECRET)
    if kind == "subclass":
        error = type("PRIVATE_EXCEPTION_NAME", (qa.PayloadReadbackError,), {})("intake", READBACK_SECRET)
    elif kind == "wrong-checkpoint":
        error.checkpoint = "cms"
    elif kind == "tampered-checkpoint":
        error.checkpoint = READBACK_SECRET
    elif kind == "missing-checkpoint":
        del error.checkpoint
    elif kind == "foreign-error":
        error = RuntimeError(READBACK_SECRET)
        error.checkpoint = "intake"
    error.failure_code = READBACK_SECRET

    def reject(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(qa, "prepare_payload_context", reject)
    result, _ = readback_entry.run()
    assert result["payload_readback_diagnostic"] == {"checkpoint": "intake", "failure_code": "operation-failed"}


@pytest.mark.parametrize("value", [
    {"checkpoint": "cms", "failure_code": "operation-failed", "raw_receipt": READBACK_SECRET},
    {"checkpoint": READBACK_SECRET, "failure_code": "operation-failed"},
    {"checkpoint": "cms", "failure_code": READBACK_SECRET},
    {"checkpoint": "cms", "failure_code": "baseline-rejected"},
    {"checkpoint": "cms", "failure_code": None},
    {"checkpoint": "cms", "failure_code": False},
    {"checkpoint": "cms", "failure_code": 0},
    {"checkpoint": "cms", "failure_code": []},
    {"checkpoint": False, "failure_code": "operation-failed"},
    {"checkpoint": [READBACK_SECRET], "failure_code": "operation-failed"},
    {"checkpoint": "completed", "failure_code": "operation-failed"},
    {"checkpoint": "completed", "failure_code": None},
    {"checkpoint": "not-executed", "failure_code": None},
    {"checkpoint": "cms"},
    [READBACK_SECRET],
])
def test_readback_strict_writer_refuses_unknown_sensitive_and_inconsistent_fields(tmp_path, value):
    path = tmp_path / "must-not-exist.json"
    with pytest.raises(RuntimeError):
        qa.write_functional_summary(path, {"commit": "a" * 40, "tree": "b" * 40},
            {"owner_binding_sha256": "c" * 64}, {"payload_readback": "blocked"}, [], payload_readback=value)
    assert not path.exists()


@pytest.mark.parametrize("change", ["extra", "checkpoint", "code", "bool", "missing", "null", "duplicate", "completed-failure", "blocked-completed"])
def test_readback_both_summary_validators_refuse_unreviewed_projection(observed_receipt, change):
    path, source = observed_receipt
    value = json.loads(path.read_bytes())
    public = value["payload_readback_diagnostic"]
    if change == "extra":
        public["private_path"] = READBACK_SECRET
    elif change == "checkpoint":
        public["checkpoint"] = READBACK_SECRET
    elif change == "code":
        public["failure_code"] = READBACK_SECRET
    elif change == "bool":
        public["failure_code"] = False
    elif change == "missing":
        del value["payload_readback_diagnostic"]
    elif change == "null":
        value["payload_readback_diagnostic"] = None
    elif change == "completed-failure":
        public["failure_code"] = "operation-failed"
    elif change == "blocked-completed":
        value["stages"]["payload_readback"] = "blocked"
    raw = json.dumps(value)
    if change == "duplicate":
        raw = raw.replace('"checkpoint": "completed"', '"checkpoint": "completed", "checkpoint": ' + json.dumps(READBACK_SECRET))
    path.write_text(raw)
    for checker in (lambda: qa.check_safe_functional_summary(path, qa.digest(path), source),
                    lambda: qa.check_shipping_observed_summary(path, qa.digest(path), source, 1)):
        with pytest.raises((RuntimeError, ValueError, KeyError)):
            checker()


@pytest.mark.parametrize("field,value", [("checkpoint", READBACK_SECRET), ("failure_code", READBACK_SECRET),
                                         ("checkpoint", False), ("failure_code", 0)])
def test_readback_mutated_state_cannot_publish_sensitive_or_alias_values(field, value):
    state = qa.PayloadReadbackDiagnostic()
    state.advance("cms")
    state.failed(RuntimeError(READBACK_SECRET))
    setattr(state, field, value)
    with pytest.raises(RuntimeError):
        state.public("blocked")


@pytest.mark.parametrize("boundary", ["wrong_repository", "expired_job_clock", "wrong_confirmation"])
def test_unified_entry_refuses_execution_boundary_before_inputs_or_output(tmp_path, monkeypatch, hosted, boundary):
    monkeypatch.setenv("GITHUB_REPOSITORY", "justintanghx/CostFlow-Signing")
    monkeypatch.setattr(qa, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(qa, "prepare_payload_context", lambda *_a, **_k: pytest.fail("No intake"))
    start = datetime.now(UTC)
    confirmation = qa.PAYLOAD_QA_CONFIRM
    if boundary == "wrong_repository":
        monkeypatch.setenv("GITHUB_REPOSITORY", "justintanghx/CostFlow")
    elif boundary == "expired_job_clock":
        start -= timedelta(minutes=20)
    else:
        confirmation = "wrong"
    with pytest.raises(RuntimeError):
        qa.run_payload_functional({}, tmp_path / "absent", tmp_path / "old.exe", tmp_path / "old.nupkg",
            str(tmp_path / "entry"), {}, confirmation, start.isoformat())
    assert not (tmp_path / "entry").exists()


@pytest.fixture
def observed_receipt(tmp_path, monkeypatch):
    binding = qa.payload_qa_binding(qa.cloud_dev.ROOT / 'scripts/cloud_windows_payload_qa_binding.json', qa.PAYLOAD_QA_BINDING_SHA256)
    source = {'commit': 'a' * 40, 'tree': 'b' * 40}
    monkeypatch.setattr(qa.cloud_dev, 'check_source', lambda **kwargs: None)
    stages = {name: 'not-executed' for name in ('owner_binding', 'payload_readback', 'pack_readback', 'candidate_first_install',
        'baseline_for_setup', 'ordinary_setup_upgrade', 'baseline_for_shipping', 'shipping_update_now', 'login_update_preflight',
        'updater_progress', 'automatic_restart', 'second_cold_gui', 'profile_preserved', 'cleanup')}
    for name in ('owner_binding', 'payload_readback', 'pack_readback', 'baseline_for_shipping', 'shipping_update_now', 'login_update_preflight'):
        stages[name] = 'passed'
    stages.update(updater_progress='blocked', cleanup='failed')
    reading = {**{key: binding['signed_executable'][key] for key in ('sha256', 'bytes')}, 'cms_signature': True, 'cms_assessed': True,
               'signer_thumbprint': qa.SIGNER, 'unsigned_pack_generated': False, 'native_os_trust': native()}
    diagnostic = {'expected_window_observed': True, 'other_window_guards_passed': True, 'owned_cleanup_completed': True,
                  'cleanup_failures': 0, 'forced_owned_stops': 2}
    bindings = {'owner_binding_sha256': qa.PAYLOAD_QA_BINDING_SHA256, 'manifest_sha256': qa.PAYLOAD_QA_RECEIPTS['unsigned-manifest.json'][1],
                'receipt_aggregate_sha256': binding['success_receipts_canonical_sha256']}
    root = {'window_identity_sha256': 'c' * 64, 'class_sha256': 'd' * 64, 'control_type_id': 50032,
            'is_dialog': None, 'is_modal': None, 'window_pattern': None}
    path = tmp_path / 'summary.json'
    stage_diagnostics = qa.default_stage_diagnostics(stages)
    stage_diagnostics['updater_progress'].update(checkpoint='window-policy', failure_code='updater-window-observed')
    stage_diagnostics['cleanup'].update(checkpoint='cleanup-forced-stop', failure_code='owned-forced-stop')
    qa.write_functional_summary(path, source, bindings, stages, [reading], scope='shipping-observation', diagnostic=diagnostic,
                                updater_observations=[root], stage_diagnostics=stage_diagnostics)
    return path, source


def test_observed_goal_completes_without_functional_or_security_qualification(observed_receipt):
    path, source = observed_receipt
    result = qa.check_shipping_observed_summary(path, qa.digest(path), source, 1)
    assert result['observed'] and not result['qualified'] and not result['functional_passed']
    assert not result['formal_trust_acceptance_qualified'] and not result['release_qualified']
    assert json.loads(path.read_bytes())['stages']['cleanup'] == 'failed'


@pytest.mark.parametrize('change', ['functional_passed', 'scope', 'release', 'cleanup_debt', 'cleanup_terminal', 'other_guards', 'typed_stop',
    'no_roots', 'raw_root', 'raw_receipt', 'restart_entered', 'bad_native', 'wrong_main', 'wrong_signer', 'binding', 'source', 'exit', 'hash',
    'duplicate', 'nonfinite'])
def test_observed_goal_refuses_security_infrastructure_cleanup_and_receipt_failures(observed_receipt, change):
    path, source = observed_receipt
    value = json.loads(path.read_bytes())
    exit_code = 1
    if change == 'functional_passed':
        value['functional_passed'] = True
    elif change == 'scope':
        value['scope'] = 'full'
    elif change == 'release':
        value['release_qualified'] = True
    elif change == 'cleanup_debt':
        value['diagnostic']['cleanup_failures'] = 1
    elif change == 'cleanup_terminal':
        value['diagnostic']['owned_cleanup_completed'] = False
    elif change == 'other_guards':
        value['diagnostic']['other_window_guards_passed'] = False
    elif change == 'typed_stop':
        value['diagnostic']['expected_window_observed'] = False
    elif change == 'no_roots':
        value['updater_windows']['observations'] = []
    elif change == 'raw_root':
        value['updater_windows']['observations'][0]['private_name'] = 'synthetic private'
    elif change == 'raw_receipt':
        value['private_path'] = 'synthetic private'
    elif change == 'restart_entered':
        value['stages']['automatic_restart'] = 'blocked'
    elif change == 'bad_native':
        value['pe_readbacks'][0]['native_os_trust']['status'] = '0x80096010'
    elif change == 'wrong_main':
        value['pe_readbacks'][0]['sha256'] = 'f' * 64
    elif change == 'wrong_signer':
        value['pe_readbacks'][0]['signer_thumbprint'] = 'F' * 40
    elif change == 'binding':
        value['bindings']['owner_binding_sha256'] = 'f' * 64
    elif change == 'source':
        value['source']['commit'] = 'f' * 40
    elif change == 'exit':
        exit_code = 0
    raw = json.dumps(value).encode()
    if change == 'duplicate':
        raw = raw[:-1] + b',"functional_passed":false}'
    if change == 'nonfinite':
        raw = raw[:-1] + b',"private_value":NaN}'
    path.write_bytes(raw)
    expected = 'f' * 64 if change == 'hash' else qa.digest(path)
    with pytest.raises((RuntimeError, ValueError)):
        qa.check_shipping_observed_summary(path, expected, source, exit_code)


@pytest.mark.parametrize('failure', ['generation', 'terminate', 'wait', 'exit', 'authority'])
def test_owned_stop_uses_retained_object_and_requires_exact_terminal(monkeypatch, failure):
    calls = []
    class Call:
        def __init__(self, result):
            self.result = result
        def __call__(self, *args):
            calls.append(args)
            return self.result
    handle = object()
    api = SimpleNamespace(TerminateProcess=Call(failure != 'terminate'), WaitForSingleObject=Call(258 if failure == 'wait' else 0))
    binding = {'api': api, 'handle': handle, 'identity': {'pid': 10, 'creation': 20}, 'terminate_owned': failure != 'authority'}
    readings = iter([{'pid': 11 if failure == 'generation' else 10, 'creation': 20, 'exited': False, 'exit_code': 259},
                     {'pid': 10, 'creation': 20, 'exited': failure != 'exit', 'exit_code': 1}])
    def read(actual_api, actual_handle, *, include_image):
        assert actual_api is api and actual_handle is handle and include_image is False
        return next(readings)
    monkeypatch.setattr(historical, 'read_owned_handle', read)
    with pytest.raises(RuntimeError):
        historical.stop_owned_handle(binding, 1)
    assert all(args[0] is handle for args in calls)
    if failure in {'generation', 'authority'}:
        assert not calls


def test_owned_stop_success_never_looks_up_reused_pid(monkeypatch):
    calls = []
    class Call:
        def __init__(self, result):
            self.result = result
        def __call__(self, *args):
            calls.append(args)
            return self.result
    handle = object()
    api = SimpleNamespace(TerminateProcess=Call(True), WaitForSingleObject=Call(0))
    binding = {'api': api, 'handle': handle, 'identity': {'pid': 10, 'creation': 20}, 'terminate_owned': True}
    states = iter([False, True])
    monkeypatch.setattr(historical, 'read_owned_handle', lambda actual_api, actual_handle, **kwargs:
        {'pid': 10, 'creation': 20, 'exited': next(states), 'exit_code': 1})
    assert historical.stop_owned_handle(binding, 1) is True
    assert calls == [(handle, 1), (handle, 1000)]


@pytest.mark.parametrize('change', ['failed_without_stop', 'passed_with_stop'])
def test_observed_goal_requires_cleanup_stage_to_match_actual_owned_stop(observed_receipt, change):
    path, source = observed_receipt
    value = json.loads(path.read_bytes())
    if change == 'failed_without_stop':
        value['diagnostic']['forced_owned_stops'] = 0
    else:
        value['stages']['cleanup'] = 'passed'
    path.write_text(json.dumps(value))
    with pytest.raises(RuntimeError):
        qa.check_shipping_observed_summary(path, qa.digest(path), source, 1)


def test_typed_window_observation_cannot_hide_natural_owned_process_failure(native_flow_simulation, monkeypatch):
    sim = native_flow_simulation
    read = historical.read_owned_handle
    def natural_failure(api, handle, **kwargs):
        row = read(api, handle, **kwargs)
        if handle.returncode == 0 and 'Setup.exe' in handle.path.name:
            row['exit_code'] = 23
        return row
    monkeypatch.setattr(historical, 'read_owned_handle', natural_failure)
    with pytest.raises(qa.UpdaterWindowObserved):
        sim.run('progress', scope='shipping-observation')
    assert sim.diagnostic['expected_window_observed']
    assert not sim.diagnostic['owned_cleanup_completed'] and sim.diagnostic['cleanup_failures'] > 0


@pytest.mark.parametrize('code', [0, 23])
def test_retained_stop_reread_does_not_relabel_natural_exit_as_forced(monkeypatch, code):
    binding = {'api': object(), 'handle': object(), 'identity': {'pid': 10, 'creation': 20}, 'terminate_owned': True}
    monkeypatch.setattr(historical, 'read_owned_handle', lambda *_args, **_kwargs:
        {'pid': 10, 'creation': 20, 'exited': True, 'exit_code': code})
    if code:
        with pytest.raises(RuntimeError, match='naturally failed'):
            historical.stop_owned_handle(binding, 1)
    else:
        assert historical.stop_owned_handle(binding, 1) is False


def test_upload_projection_accepts_truthful_failed_diagnostic_without_marking_observed(observed_receipt):
    path, source = observed_receipt
    value = json.loads(path.read_bytes())
    value['diagnostic']['cleanup_failures'] = 1
    value['diagnostic']['owned_cleanup_completed'] = False
    value['stages']['updater_progress'] = 'failed'
    path.write_text(json.dumps(value))
    before = path.read_bytes()
    result = qa.check_safe_functional_summary(path, qa.digest(path), source)
    assert result['safe_public_summary'] and not result['qualified'] and path.read_bytes() == before
    with pytest.raises(RuntimeError):
        qa.check_shipping_observed_summary(path, qa.digest(path), source, 1)


@pytest.mark.parametrize('change', ['root', 'pe', 'native', 'window', 'qualification', 'duplicate', 'oversize', 'bool_alias', 'int_alias'])
def test_upload_projection_refuses_unreviewed_or_malformed_summary(observed_receipt, change):
    path, source = observed_receipt
    value = json.loads(path.read_bytes())
    if change == 'root':
        value['raw_response'] = 'synthetic private'
    elif change == 'pe':
        value['pe_readbacks'][0]['private_path'] = 'synthetic private'
    elif change == 'native':
        value['pe_readbacks'][0]['native_os_trust']['raw_body'] = 'synthetic private'
    elif change == 'window':
        value['updater_windows']['observations'][0]['private_name'] = 'synthetic private'
    elif change == 'qualification':
        value['release_qualified'] = True
    elif change == 'bool_alias':
        value['release_qualified'] = 0
    elif change == 'int_alias':
        value['required_retention_days'] = True
    raw = json.dumps(value).encode()
    if change == 'duplicate':
        raw = raw[:-1] + b',"functional_passed":false}'
    if change == 'oversize':
        raw += b' ' * 65536
    path.write_bytes(raw)
    with pytest.raises((RuntimeError, ValueError)):
        qa.check_safe_functional_summary(path, qa.digest(path), source)


def test_portable_qa_materials_bind_reviewed_controls_and_original_inputs():
    root = qa.cloud_dev.ROOT / 'scripts/qa/shipping-observation'
    plan = json.loads((root / 'install-plan.json').read_bytes())
    assert plan['schema'] == 'costflow.shipping_observation_portable_install_plan.v1'
    assert plan['controls']['commit'] == 'ec31d0f8ba53d4a10e161c2f653523d079625637'
    assert plan['controls']['tree'] == '6abeafa4b2bd95af61d44fdbf2f4d73a42c2915a'
    template = qa.cloud_dev.ROOT / plan['template']['path']
    assert qa.digest(template) == plan['template']['sha256']
    assert template.stat().st_size == plan['template']['bytes']
    binding = qa.payload_qa_binding(qa.cloud_dev.ROOT / plan['input_binding']['path'], plan['input_binding']['sha256'])
    frozen = plan['frozen_existing_inputs']
    assert frozen['Signing_run_id'] == binding['run_id'] == 37449626136
    assert frozen['Signing_attempt'] == binding['run_attempt'] == 1
    assert frozen['Signing_commit'] == binding['signing_commit']
    assert frozen['artifact'] == binding['artifact'] and frozen['transport'] == binding['transport']
    assert frozen['product_source'] == binding['source'] and frozen['signed_executable'] == binding['signed_executable']
    assert frozen['receipt_canonical_sha256'] == binding['success_receipts_canonical_sha256']
    for row in frozen['baseline_assets']:
        known = acquisition.known_asset(row['asset_id'])
        assert all(row[key] == known[key] for key in ('name', 'bytes', 'sha256'))
    for name in ('install-plan.json', 'README.md', 'signing-shipping-observed-unqualified.yml'):
        assert '/workspace/' not in (root / name).read_text()
    for path in (plan['template']['path'], plan['instructions_path'], plan['input_binding']['path'],
                 plan['controls']['entrypoint'], plan['controls']['acquisition_entrypoint'], frozen['vpk_lock_path']):
        assert not Path(path).is_absolute() and '..' not in Path(path).parts
        assert (qa.cloud_dev.ROOT / path).is_file()


def test_portable_qa_template_keeps_one_isolated_read_only_unqualified_job():
    root = qa.cloud_dev.ROOT / 'scripts/qa/shipping-observation'
    plan = json.loads((root / 'install-plan.json').read_bytes())
    workflow = yaml.load((root / 'signing-shipping-observed-unqualified.yml').read_text(), Loader=yaml.BaseLoader)
    assert workflow['on'] == {'workflow_dispatch': {}}
    assert workflow['permissions'] == {} and len(workflow['jobs']) == 1
    job = workflow['jobs']['observed_unqualified']
    assert job['permissions'] == {'actions': 'read'} and job['timeout-minutes'] == '20'
    assert job['runs-on'] == 'windows-2025' and 'environment' not in job and 'strategy' not in job
    assert "github.event_name == 'workflow_dispatch'" in job['if']
    assert "github.workflow_sha == github.sha" in job['if'] and 'github.event.created' not in job['if']
    assert "github.workflow_ref == 'justintanghx/CostFlow-Signing/" + acquisition.PAYLOAD_QA_WORKFLOW_PATH + '@refs/tags/' + plan['template']['new_tag'] + "'" in job['if']
    assert job['env']['FROZEN_SOURCE_SHA'] == plan['controls']['commit']
    assert job['env']['FROZEN_SOURCE_TREE'] == plan['controls']['tree']
    assert job['env']['OWNER_BINDING_SHA256'] == plan['input_binding']['sha256']
    checkout = [s for s in job['steps'] if s.get('uses', '').startswith('actions/checkout@')]
    assert len(checkout) == 1 and checkout[0]['with']['repository'] == 'justintanghx/CostFlow'
    assert checkout[0]['with']['persist-credentials'] == 'false'
    read_steps = [s for s in job['steps'] if 'GITHUB_TOKEN' in s.get('env', {})]
    assert len(read_steps) == 1 and '--payload-qa' in read_steps[0]['run']
    assert read_steps[0]['env']['GITHUB_TOKEN'] == '${{ github.token }}'
    assert read_steps[0]['env']['COSTFLOW_SOURCE_READ_TOKEN'] == '${{ secrets.COSTFLOW_FIXED_SOURCE_READ_TOKEN }}'
    assert checkout[0]['with']['token'] == read_steps[0]['env']['COSTFLOW_SOURCE_READ_TOKEN']
    assert 'PFX' not in (root / 'signing-shipping-observed-unqualified.yml').read_text()
    diagnostic = next(s for s in job['steps'] if s.get('id') == 'diagnostic')
    assert '--payload-scope shipping-observation' in diagnostic['run'] and not diagnostic.get('env')
    safe = next(s for s in job['steps'] if s.get('id') == 'safe_report')
    assert safe['run'].index('--check-safe-summary') < safe['run'].index("'upload=true'")
    uploads = [s for s in job['steps'] if s.get('uses', '').startswith('actions/upload-artifact@')]
    assert len(uploads) == 1 and uploads[0]['with']['retention-days'] == '1'
    assert uploads[0]['with']['path'] == '${{ steps.safe_report.outputs.path }}'
    assert uploads[0]['if'] == "always() && steps.safe_report.outputs.upload == 'true'"
    assert not any('cache' in s.get('uses', '').lower() or s.get('with', {}).get('cache') for s in job['steps'])


def test_portable_qa_plan_keeps_budget_ledgers_and_owner_read_scope_distinct():
    plan = json.loads((qa.cloud_dev.ROOT / 'scripts/qa/shipping-observation/install-plan.json').read_bytes())
    assert plan['status'] == 'prepared-uninstalled-untriggered-unqualified'
    assert plan['acceptance']['native_executed'] is False and plan['acceptance']['functional_passed'] is False
    assert plan['acceptance']['formal_trust_acceptance_qualified'] is False and plan['acceptance']['release_qualified'] is False
    assert plan['signing_only_ledger'] == {'cap_windows_minutes': 35, 'used': 13, 'reserved': 22, 'unchanged_by_this_observation': True}
    assert plan['limits']['windows_minutes'] == 20 and plan['limits']['free_units_required'] == 40
    assert plan['limits']['artifact_cumulative_cap_bytes'] == 464 * 1024 * 1024
    assert plan['limits']['artifact_upload_allowance_bytes'] == 2 * 1024 * 1024
    assert plan['limits']['fresh_admission_max_age_seconds'] == 300
    snapshot = plan['parent_supplied_official_resource_snapshot']
    assert snapshot['checked_utc'] == '2026-10-06T13:09:50Z'
    assert snapshot['official_remaining_free_units'] - snapshot['this_observation_units_reserved_once'] - snapshot['unledgered_conservative_reserve_units_kept'] == pytest.approx(249.0)
    assert snapshot['conservative_available_units_after_reserves'] == 249.0
    assert snapshot['old_reservations_released'] is False and snapshot['signing_only_35_minute_ledger_changed'] is False
    assert snapshot['artifact_current_bytes'] + snapshot['artifact_upload_allowance_bytes'] == snapshot['artifact_projected_bytes'] < snapshot['artifact_cumulative_cap_bytes']
    assert snapshot['not_final_billing_or_execution_receipt'] is True and snapshot['verified_in_this_environment'] is False
    assert snapshot['recheck_after_installation_and_immediately_before_tag'] is True
    assert snapshot['does_not_fill_live_admission_placeholder_or_authorize_tag'] is True
    readback = plan['owner_single_readback']
    assert readback['workflow_files'] == ['.github/workflows/cloud-signing-fixed.yml', '.github/workflows/cloud-signing-prepared.yml']
    assert readback['include_all_workflows_even_disabled'] is True
    assert set(readback['inspect_events']) == {'push', 'create', 'workflow_run', 'workflow_call', 'workflow_dispatch'}
    assert all(event in readback['workflow_run_closure'] for event in ('requested', 'in_progress', 'completed', 'wildcard'))
    assert len(readback['frozen_refs']) == 2 and 'default branch' in readback['frozen_refs'][0]
    secret = readback['secret_name_only']
    assert secret['confirmed_name'] == 'COSTFLOW_FIXED_SOURCE_READ_TOKEN' and secret['value_requested'] is False
    assert secret['confirmed_existing_scope'] == 'repository'
    assert secret['job_environment_required'] is False and secret['do_not_create_secret_token_scope_environment_or_print_values'] is True
    assert plan['execution_approval_required_after_C_review_and_fresh_resources'] is True
    installation = plan['Signing_installation']
    assert installation['intended_install_ref'] is None and installation['C_must_confirm_before_any_write'] is True
    assert installation['must_exclude_old_signing_release_production_resource_workflows_before_install_write'] is True
    assert installation['post_commit_readback_is_not_a_substitute_for_pre_write_audit'] is True
    assert installation['changed_paths'] == [acquisition.PAYLOAD_QA_WORKFLOW_PATH]
    activation = plan['manual_activation']
    assert activation['event'] == 'workflow_dispatch' and activation['registered_workflow_id'] == 373900761
    assert activation['registered_default_branch_path'] == acquisition.PAYLOAD_QA_WORKFLOW_PATH
    # This immutable historical tag plan predates the current branch intake.
    assert plan['template']['new_tag'] == 'qa-shipping-observed-unqualified-20261006-v1'
    assert activation['exact_ref'] == 'refs/tags/' + plan['template']['new_tag']
    assert activation['automatic_push_or_create_triggers'] is False and activation['tag_creation_is_not_execution'] is True
    assert activation['execution_authority_granted_here'] is False and activation['installed_or_dispatched_here'] is False
    assert activation['pre_dispatch_exact_tag_previous_run_count_required'] == 0
    assert activation['attempt1_does_not_itself_prevent_two_new_dispatch_run_ids'] is True
    assert activation['retries_reruns_duplicate_dispatches_or_ref_recreation_forbidden'] is True
    assert plan['template']['remaining_placeholders'] == ['__C_FRESH_RESOURCE_ADMISSION_JSON__', '__C_FROZEN_RESOURCE_ADMISSION_SHA256__']
    owner = plan['parent_supplied_owner_signing_readback']
    assert owner['main_before'] == owner['main_after'] == installation['default_main_must_remain']
    assert owner['verified_in_this_environment'] is False and owner['secret_values_read'] is False
    assert [w['id'] for w in owner['workflow_inventory']] == [374600393, 373900761]
    assert all(w['events'] == ['workflow_dispatch'] for w in owner['workflow_inventory'])
    assert snapshot['recheck_after_installation_and_immediately_before_manual_dispatch'] is True
