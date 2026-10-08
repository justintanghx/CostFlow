"""Synthetic failure replays; no actual signed PE, Windows API, store or installer."""

import hashlib
import json
import os
import stat
import struct
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import cloud_windows_historical_diagnostic as diagnostic
from scripts import cloud_windows_signature as signature


def cms_result():
    return {"cms_signature": True, "signer_thumbprint": signature.SIGNER,
            "code_signing_eku": True, "custom_chain": "unsupported-non-self-issued-anchor"}


def cms_child(monkeypatch, payload, returncode=0):
    monkeypatch.setattr(signature.shutil, "which", lambda *_, **__: "synthetic-pwsh")

    def run(args, **kwargs):
        assert args[0] == "synthetic-pwsh" and kwargs["timeout"] == 30
        assert "input" not in kwargs and "capture_output" not in kwargs
        for name in ("stdin", "stdout", "stderr"):
            assert stat.S_ISREG(os.fstat(kwargs[name].fileno()).st_mode)
        kwargs["stdout"].write(payload)
        kwargs["stderr"].write(b"SECRET-CHILD-ERROR")
        kwargs["stdout"].flush()
        kwargs["stderr"].flush()
        return SimpleNamespace(returncode=returncode)

    monkeypatch.setattr(signature.subprocess, "run", run)


def test_cms_success_preserves_policy_and_reports_only_bounded_process_metadata(monkeypatch):
    cms_child(monkeypatch, json.dumps(cms_result()).encode())
    metadata = {}
    assert signature._cms_assessment(b"SECRET-CMS-BODY", diagnostics=metadata) == cms_result()
    assert metadata["available"] and metadata["exit_code"] == 0 and not metadata["timed_out"]
    assert metadata["executable"] == "pwsh" and metadata["timeout_seconds"] == 30
    assert metadata["stdout_bytes"] > 0 and metadata["stderr_bytes"] == 18
    assert "SECRET" not in json.dumps(metadata) and "synthetic-pwsh" not in json.dumps(metadata)


@pytest.mark.parametrize("code", sorted(signature.CMS_PHASES))
def test_whitelisted_powershell_failure_identifies_phase_without_raw_error(monkeypatch, code):
    cms_child(monkeypatch, json.dumps({"diagnostic_code": "cms.ps." + code,
                                     "exception_kind": "CryptographicException", "hresult": "0x80090008"}).encode(), 1)
    with pytest.raises(signature.SignatureDiagnosticError) as caught:
        signature._cms_assessment(b"SECRET-CMS-BODY")
    assert caught.value.code == "cms.ps." + code
    assert caught.value.process["powershell_phase"] == code
    assert caught.value.process["hresult"] == "0x80090008"
    assert caught.value.process["exit_code"] == 1
    assert "SECRET" not in str(caught.value) + json.dumps(caught.value.process)


@pytest.mark.parametrize("payload,returncode,code", [
    (b"SECRET-NON-JSON", 1, "cms.child_exit"), (b"not json", 0, "cms.json_invalid"),
    (b"\xff", 0, "cms.json_invalid"), (b"x" * 4097, 0, "cms.output_limit"),
    (json.dumps({**cms_result(), "raw_error": "SECRET"}).encode(), 0, "cms.receipt_invalid"),
    (json.dumps({**cms_result(), "cms_signature": 1}).encode(), 0, "cms.receipt_invalid"),
    (json.dumps({"diagnostic_code": ["SECRET"], "exception_kind": "other", "hresult": "0x80090008"}).encode(), 1, "cms.child_exit"),
    (json.dumps({"diagnostic_code": "cms.ps.signature", "exception_kind": ["SECRET"], "hresult": "0x80090008"}).encode(), 1, "cms.child_exit"),
    (json.dumps({"diagnostic_code": "cms.ps.signature", "exception_kind": "other", "hresult": "SECRET"}).encode(), 1, "cms.child_exit"),
])
def test_child_failures_remain_closed_and_never_emit_freeform_data(monkeypatch, payload, returncode, code):
    cms_child(monkeypatch, payload, returncode)
    with pytest.raises(signature.SignatureDiagnosticError) as caught:
        signature._cms_assessment(b"SECRET-CMS-BODY")
    assert caught.value.code == code
    assert "SECRET" not in str(caught.value) + json.dumps(caught.value.process)


@pytest.mark.parametrize("missing", [True, False])
def test_missing_or_unstartable_powershell_has_distinct_sanitized_receipt(monkeypatch, missing):
    monkeypatch.setattr(signature.shutil, "which", lambda *_, **__: None if missing else "/SECRET/pwsh")

    def fail(*_, **__):
        if missing:
            pytest.fail("Missing executable must fail before subprocess")
        raise OSError("SECRET filesystem/provider failure")

    monkeypatch.setattr(signature.subprocess, "run", fail)
    with pytest.raises(signature.SignatureDiagnosticError) as caught:
        signature._cms_assessment(b"synthetic")
    assert caught.value.code == ("cms.executable_missing" if missing else "cms.start_failed")
    assert caught.value.process["available"] is not missing
    assert caught.value.process["exit_code"] is None
    assert "SECRET" not in str(caught.value) + json.dumps(caught.value.process)


def test_real_child_timeout_is_not_extended_by_inherited_output(monkeypatch):
    original = subprocess.run
    monkeypatch.setattr(signature.shutil, "which", lambda *_, **__: sys.executable)
    monkeypatch.setattr(signature, "CMS_TIMEOUT_SECONDS", 0.2)

    def child(*_, **kwargs):
        program = "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c','import time;time.sleep(1)']);print('SECRET',flush=True);time.sleep(10)"
        return original([sys.executable, "-c", program], **kwargs)

    monkeypatch.setattr(signature.subprocess, "run", child)
    started = time.monotonic()
    with pytest.raises(signature.SignatureDiagnosticError) as caught:
        signature._cms_assessment(b"synthetic")
    assert time.monotonic() - started < 0.9
    assert caught.value.code == "cms.timeout" and caught.value.process["timed_out"]
    assert caught.value.process["stdout_bytes"] > 0 and caught.value.process["exit_code"] is None
    assert "SECRET" not in json.dumps(caught.value.process)


def pe_bytes(prefix=None):
    data = bytearray(512) if prefix is None else bytearray(prefix)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 64)
    data[64:68] = b"PE\0\0"
    struct.pack_into("<H", data, 70, 1)
    struct.pack_into("<H", data, 84, 240)
    struct.pack_into("<H", data, 88, 0x20B)
    struct.pack_into("<I", data, 196, 16)
    data += b"\0" * (-len(data) % 8)
    struct.pack_into("<II", data, 232, len(data), 16)
    return bytes(data + struct.pack("<IHH", 13, 0x200, 2) + b"\x30\x03abc" + b"\0" * 3)


def file_identity(path):
    return {"bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


@pytest.fixture
def replay(tmp_path, monkeypatch):
    full = tmp_path / "synthetic.nupkg"
    with zipfile.ZipFile(full, "w") as archive:
        archive.writestr("CostFlow.nuspec", '<package><metadata><id>CostFlow</id><version>2.4.6</version><mainExe>CostFlow.exe</mainExe></metadata></package>')
        archive.writestr("lib/app/CostFlow.exe", pe_bytes())
        archive.writestr("lib/app/Squirrel.exe", pe_bytes())
    setup = tmp_path / "synthetic-setup.exe"
    setup.write_bytes(pe_bytes(b"\0" * diagnostic.SETUP_PACKAGE_OFFSET + full.read_bytes()))
    context = {"files": {"full": full, "setup": setup},
               "freeze": {"source": {"commit": "1" * 40, "tree": "2" * 40},
                          "assets": {"full": file_identity(full)}}, "freeze_sha256": "3" * 64,
               "proof": {"files": {"image": {"bytes": len(pe_bytes()), "sha256": hashlib.sha256(pe_bytes()).hexdigest()},
                                   "updater": {"bytes": len(pe_bytes()), "sha256": hashlib.sha256(pe_bytes()).hexdigest()},
                                   "setup": file_identity(setup)}}}
    provider_calls = []
    monkeypatch.setattr(diagnostic, "public_chain", lambda *_, **__: {"os_store_trust": "not-implied"})

    def cms(_, *, diagnostics):
        diagnostics.update(executable="pwsh", available=True, timeout_seconds=30, timed_out=False, exit_code=0)
        return cms_result()

    def native(path):
        provider_calls.append(path)
        return {"trusted": False, "status": "0x800B0109", "state_closed": True,
                "policy": "cache-only-no-revocation", "acceptance_gate": "not-evaluated"}

    monkeypatch.setattr(signature, "_cms_assessment", cms)
    monkeypatch.setattr(signature, "_native_trust", native)
    return context, provider_calls


def test_all_three_pe_roles_and_embedded_package_replay_without_qualifying_native_trust(replay, tmp_path):
    context, calls = replay
    root = tmp_path / "replay"
    root.mkdir()
    result = {"steps": {}, "provenance_checks": {}}
    diagnostic.verify_public_provenance(context, root, result)
    assert len(calls) == 3
    for role in ("image", "updater", "setup"):
        assessment = result["steps"]["public_provenance"][role]
        assert assessment["cms_signature_rechecked"] and not assessment["release_gate_satisfied"]
        assert not assessment["native_os_trust"]["trusted"]
        assert result["provenance_checks"][role + ".cms_verify"]["subprocess"]["exit_code"] == 0
    assert all(x["state"] == "complete" for x in result["provenance_checks"].values())
    assert result["provenance_checks"]["setup.embedded_package"]["state"] == "complete"


@pytest.mark.parametrize("mutation,code", [("full", "full.bound_before"), ("size", "image.member"),
                                         ("hash", "image.bound_before"), ("embedded", "setup.embedded_package")])
def test_frozen_byte_assertions_still_block_at_exact_checkpoint(replay, tmp_path, mutation, code):
    context, _ = replay
    if mutation == "full":
        context["freeze"]["assets"]["full"]["sha256"] = "0" * 64
    elif mutation == "size":
        context["proof"]["files"]["image"]["bytes"] += 1
    elif mutation == "hash":
        context["proof"]["files"]["image"]["sha256"] = "0" * 64
    else:
        path = context["files"]["setup"]
        value = bytearray(path.read_bytes())
        value[diagnostic.SETUP_PACKAGE_OFFSET] ^= 1
        path.write_bytes(value)
        context["proof"]["files"]["setup"] = file_identity(path)
    root = tmp_path / "failure"
    root.mkdir()
    result = {"steps": {}, "provenance_checks": {}}
    with pytest.raises(diagnostic.ProvenanceFailure) as caught:
        diagnostic.verify_public_provenance(context, root, result)
    assert caught.value.receipt["code"] == code
    assert result["provenance_checks"][code]["state"] == "failed"


@pytest.mark.parametrize("stage", ["cms", "native", "after"])
def test_provider_failure_and_after_readback_do_not_lose_checkpoint_or_leak_message(replay, tmp_path, stage, capsys):
    context, _ = replay
    if stage == "cms":
        def fail(*_, **__):
            raise signature.SignatureDiagnosticError("cms.ps.signature", {"available": True, "exit_code": 1})
        monkeypatch_target = (signature, "_cms_assessment", fail)
        code = "cms.ps.signature"
    else:
        def native(path):
            if stage == "native":
                raise OSError("SECRET-provider/path")
            path.write_bytes(path.read_bytes() + b"drift")
            return {"trusted": False}
        monkeypatch_target = (signature, "_native_trust", native)
        code = "image.native_trust" if stage == "native" else "image.bound_after"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(*monkeypatch_target)
        root = tmp_path / "provider"
        root.mkdir()
        result = {"steps": {}, "provenance_checks": {}}
        with pytest.raises(diagnostic.ProvenanceFailure) as caught:
            diagnostic.verify_public_provenance(context, root, result)
    assert caught.value.receipt["code"] == code
    assert "SECRET" not in json.dumps(result) + str(caught.value) + capsys.readouterr().err


@pytest.mark.parametrize("failed", [False, True])
def test_readonly_execute_writes_informative_receipt_without_profile_or_packaged_process(replay, tmp_path, monkeypatch, failed):
    context, _ = replay
    appdata = tmp_path / "appdata"
    appdata.mkdir()
    monkeypatch.setattr(diagnostic, "os", SimpleNamespace(name="nt", getpid=os.getpid,
        environ={"APPDATA": str(appdata), "GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows", "GITHUB_RUN_ATTEMPT": "1"}))
    import psutil
    monkeypatch.setattr(psutil, "process_iter", lambda *_, **__: [])
    monkeypatch.setattr(diagnostic.cloud_dev, "check_source", lambda *_, **__: None)
    monkeypatch.setattr(diagnostic, "probe", lambda *_, **__: pytest.fail("Profile touched"))
    monkeypatch.setattr(diagnostic, "default_desktop", lambda: pytest.fail("Desktop touched"))
    monkeypatch.setattr(diagnostic.subprocess, "Popen", lambda *_, **__: pytest.fail("Packaged process created"))
    if failed:
        context["proof"]["files"]["image"]["bytes"] += 1
    root = tmp_path / "readonly"
    result = diagnostic.execute(context, str(root), diagnostic.CONFIRM, provenance_only=True)
    receipt = json.loads((root / "evidence/receipt.json").read_bytes())
    assert receipt == result and result["passed"] is not failed
    assert result["diagnostic_mode"] == "public-provenance-only"
    assert not result["packaged_code_executed"] and not result["profile_accessed"]
    assert not (appdata / "CostFlow").exists()
    assert not result["trust_store_changed"] and not result["private_key_used"]
    assert all(not value for name, value in result.items() if name.endswith("_qualified"))
    if failed:
        assert result["failure"]["code"] == "image.member"
    assert (root / "evidence/receipt.json").stat().st_size < diagnostic.MAX_RECEIPT


def test_readonly_provenance_flag_cannot_claim_dry_prepared_execution(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["diagnostic", "--provenance-only"])
    with pytest.raises(SystemExit) as caught:
        diagnostic.main()
    assert caught.value.code == 2


def test_combined_workflow_keeps_readonly_provenance_before_guarded_installation():
    workflow = (Path(diagnostic.ROOT) / ".github/workflows/cloud-windows-historical-diagnostic.yml").read_text()
    assert "false && github.repository" in workflow
    assert "timeout-minutes: 18" in workflow and "timeout-minutes: 12" in workflow
    assert "timeout-minutes: 2" in workflow and "retention-days: 1" in workflow
    validate = workflow.index("- name: Validate separate historical freeze and public proof")
    tools = workflow.index("- uses: microsoft/setup-WinAppCli@")
    applied = workflow.index("- name: Bound catalog and body precheck then historical installation and cold launches")
    assert validate < tools < applied and "--apply" not in workflow[validate:tools]
    assert "--apply --confirm" in workflow[applied:]
    assert "--provenance-only" not in workflow


def test_error_objects_cannot_publish_unknown_process_or_parser_fields():
    error = signature.SignatureDiagnosticError("cms.child_exit", {
        "executable": "/SECRET/path", "raw_error": "SECRET", "available": 1,
        "exit_code": 1, "hresult": "SECRET", "powershell_phase": "SECRET"})
    assert error.process == {"exit_code": 1}
    parser = signature.SignatureFormatError("pe.format", "fixed", {
        "file_bytes": 512, "raw_error": "SECRET", "cms_payload_bytes": "SECRET"})
    assert parser.metadata == {"file_bytes": 512}


def test_pe_der_failure_preserves_strict_length_rule_and_bounded_numeric_structure(tmp_path):
    payload = bytearray(pe_bytes())
    struct.pack_into("<I", payload, 512, 14)  # Partial padding is neither exact DER nor finalized quadword length.
    path = tmp_path / "synthetic.exe"
    path.write_bytes(payload)
    with pytest.raises(signature.SignatureFormatError) as caught:
        signature._cms_payload(path)
    assert caught.value.code == "cms.der_length_mismatch"
    assert caught.value.metadata["certificate_record_bytes"] == 14
    assert caught.value.metadata["cms_payload_bytes"] == 6
    assert caught.value.metadata["der_envelope_bytes"] == 5
    assert all(type(value) is int for value in caught.value.metadata.values())


def test_os_errors_publish_only_numeric_codes_and_check_name():
    checks = {}

    def fail():
        raise PermissionError(13, "SECRET", "/SECRET/path")

    with pytest.raises(diagnostic.ProvenanceFailure) as caught:
        diagnostic.provenance_check(checks, "image.extract", fail)
    assert caught.value.receipt["check"] == "image.extract"
    assert caught.value.receipt["os_error"] == {"errno": 13}
    assert "SECRET" not in json.dumps(checks) + json.dumps(caught.value.receipt)


def test_unknown_phase_cannot_enter_receipt_or_log(capsys):
    checks = {}
    with pytest.raises(RuntimeError):
        diagnostic.provenance_check(checks, "image.secret", lambda: pytest.fail("Unknown phase executed"))
    assert not checks and not capsys.readouterr().err


@pytest.mark.parametrize("mutation,code", [("duplicate", "image.member"), ("crc", "image.extract"),
                                         ("pe", "pe.format")])
def test_package_member_and_parser_failures_are_distinct_before_provider_calls(replay, tmp_path, mutation, code):
    context, calls = replay
    full = context["files"]["full"]
    if mutation == "duplicate":
        with pytest.warns(UserWarning, match="Duplicate name"):
            with zipfile.ZipFile(full, "a") as archive:
                archive.writestr("lib/app/CostFlow.exe", pe_bytes())
    elif mutation == "crc":
        with zipfile.ZipFile(full) as archive:
            entry = archive.getinfo("lib/app/CostFlow.exe")
        payload = bytearray(full.read_bytes())
        offset = entry.header_offset + 30 + len(entry.filename.encode()) + len(entry.extra)
        payload[offset] ^= 1
        full.write_bytes(payload)
    else:
        with zipfile.ZipFile(full) as archive:
            contents = {entry.filename: archive.read(entry) for entry in archive.infolist()}
        invalid = b"ZZ" + contents["lib/app/CostFlow.exe"][2:]
        contents["lib/app/CostFlow.exe"] = invalid
        with zipfile.ZipFile(full, "w") as archive:
            for name, payload in contents.items():
                archive.writestr(name, payload)
        context["proof"]["files"]["image"]["sha256"] = hashlib.sha256(invalid).hexdigest()
    context["freeze"]["assets"]["full"] = file_identity(full)
    root = tmp_path / "package-failure"
    root.mkdir()
    result = {"steps": {}, "provenance_checks": {}}
    with pytest.raises(diagnostic.ProvenanceFailure) as caught:
        diagnostic.verify_public_provenance(context, root, result)
    assert caught.value.receipt["code"] == code and not calls
    if mutation == "pe":
        assert caught.value.receipt["check"] == "image.cms_payload"
        assert caught.value.receipt["parser"] == {"file_bytes": len(pe_bytes())}


@pytest.mark.parametrize("change", [{"cms_signature": False}, {"code_signing_eku": False},
                                   {"signer_thumbprint": "0" * 40}])
def test_invalid_cms_signer_or_eku_cannot_reach_native_provider(replay, tmp_path, monkeypatch, change):
    context, calls = replay
    monkeypatch.setattr(signature, "_cms_assessment", lambda *_, **__: {**cms_result(), **change})
    root = tmp_path / "policy"
    root.mkdir()
    result = {"steps": {}, "provenance_checks": {}}
    with pytest.raises(diagnostic.ProvenanceFailure) as caught:
        diagnostic.verify_public_provenance(context, root, result)
    assert caught.value.receipt["code"] == "image.cms_policy" and not calls
