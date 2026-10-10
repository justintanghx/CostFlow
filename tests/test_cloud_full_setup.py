"""Inert Full Setup contracts. Native/compiler/extractor doubles are explicit."""
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from scripts import cloud_full_setup as full
from scripts import cloud_wrapper_checkpoint as wrapper
from scripts import release_signing_preflight as gate
from tests import test_cloud_wrapper_checkpoint as wrapper_tests
from tests.test_cloud_wrapper_checkpoint import (
    document,
    finish_pack,
    pe,
    put,
    start_setup,
    start_stub,
    synthetic_signature,
)

prepared = wrapper_tests.prepared


def test_iss_no_target_uses_a_completed_local_read_only_query_before_any_child():
    """Source contract only; Linux does not execute Inno or WMI."""
    source = (full.ROOT / full.ISS).read_text(encoding="utf-8-sig")
    query = source.split("function CostFlowRuntimePresent(): Boolean;", 1)[1].split("procedure StopCostFlowRuntime();", 1)[0]
    assert "Locator := CreateOleObject('WbemScripting.SWbemLocator');" in query
    assert "Services := Locator.ConnectServer('.', 'root\\CIMV2');" in query
    assert "'SELECT ProcessId FROM Win32_Process WHERE Name = ''CostFlow.exe''', 'WQL', 0);" in query
    assert "Count := Processes.Count;" in query and "Result := Count > 0;" in query
    assert "if Count < 0 then\n      RaiseException(" in query
    failure = query.split("except", 1)[1].split("  end;", 1)[0]
    assert "Abort;" in failure and "Result :=" not in failure
    assert "GetExceptionMessage" not in query and "Exec(" not in query
    stop = source.split("procedure StopCostFlowRuntime();", 1)[1].split("procedure InstallVelopack();", 1)[0]
    empty = stop.split("if not CostFlowRuntimePresent() then begin", 1)[1].split("  end;", 1)[0]
    assert "Exit;" in empty and "RunOrAbort" not in empty and "Exec(" not in empty
    assert stop.index("Exit;") < stop.index("RunOrAbort(")


def test_iss_expected_target_preserves_all_launch_exit_and_still_running_failures():
    source = (full.ROOT / full.ISS).read_text(encoding="utf-8-sig")
    stop = source.split("procedure StopCostFlowRuntime();", 1)[1].split("procedure InstallVelopack();", 1)[0]
    assert "RunOrAbort(ExpandConstant('{cmd}'), '/c taskkill /IM CostFlow.exe /F /T >nul 2>nul'," in stop
    assert "Exec(" not in stop and stop.count("RunOrAbort(") == 1
    assert stop.index("RunOrAbort(") < stop.index("Sleep(1000);") < stop.index("if CostFlowRuntimePresent() then begin")
    still_running = stop.split("if CostFlowRuntimePresent() then begin", 1)[1]
    assert "Abort;" in still_running
    run = source.split("procedure RunOrAbort(", 1)[1].split("procedure InstallCA();", 1)[0]
    launch_failure = run.split("if not Exec(", 1)[1].split("  end;", 1)[0]
    exit_failure = run.split("if rc <> 0 then begin", 1)[1].split("  end;", 1)[0]
    assert "ewWaitUntilTerminated, rc) then begin" in launch_failure and "Abort;" in launch_failure
    assert "Abort;" in exit_failure and "128" not in run


def test_iss_stop_failure_aborts_setup_before_files_certificate_and_program_install():
    source = (full.ROOT / full.ISS).read_text(encoding="utf-8-sig")
    step = source.split("procedure CurStepChanged(", 1)[1].split("function InitializeSetup()", 1)[0]
    install, post_install = step.split("else if CurStep = ssPostInstall then begin", 1)
    assert "if CurStep = ssInstall then begin" in install
    assert install.count("StopCostFlowRuntime();") == 1
    assert install.index("GetOldInnoUninstaller();") < install.index("StopCostFlowRuntime();")
    assert "StopCostFlowRuntime();" not in post_install
    assert install.index("StopCostFlowRuntime();") < install.index("ExtractTemporaryFile(") < install.index("InstallCA();")
    assert install.index("InstallCA();") < install.index("InstallVelopack();")
    assert "InstallCA();" not in post_install and "InstallVelopack();" not in post_install
    assert post_install.index("GrantUserWriteAccess(") < post_install.index("WriteMigrationMarker();")


def test_iss_install_steps_abort_from_supported_phase_before_marker_and_start():
    """Static lifecycle wiring, not an Inno interpreter or native exit observation."""
    source = (full.ROOT / full.ISS).read_text(encoding="utf-8-sig")
    step = source.split("procedure CurStepChanged(", 1)[1].split("function InitializeSetup()", 1)[0]
    install, post_install = step.split("else if CurStep = ssPostInstall then begin", 1)
    extracted = ["costflow_ca.cer", "InstallCert.ps1", "CostFlow-Setup.exe"]
    assert [line.strip() for line in install.splitlines() if "ExtractTemporaryFile(" in line] == [
        f"ExtractTemporaryFile('{name}');" for name in extracted]
    assert install.index("ExtractTemporaryFile('CostFlow-Setup.exe');") < install.index("InstallCA();")
    assert install.index("InstallCA();") < install.index("InstallVelopack();")
    assert "WriteMigrationMarker();" not in install
    assert "InstallCA();" not in post_install and "InstallVelopack();" not in post_install
    assert "except" not in step  # No caught Abort followed by successful continuation.
    for name, following in (("InstallCA", "CostFlowRuntimePresent"), ("InstallVelopack", "GrantUserWriteAccess")):
        body = source.split("procedure " + name + "();", 1)[1].split(following, 1)[0]
        assert body.count("RunOrAbort(") == 1 and "except" not in body
    files = source.split("[Files]", 1)[1].split("[Run]", 1)[0]
    assert [line for line in files.splitlines() if line.startswith("Source:")] == [
        f'Source: "..\\dist_full\\{name}"; DestDir: "{{tmp}}"; Flags: dontcopy' for name in extracted]
    assert "PrivilegesRequired=admin" in source and "PrivilegesRequiredOverridesAllowed=dialog" in source
    assert "dontverifychecksum" not in source and "external" not in files


def make_completion(value, sealed):
    plan, path = value["plan"], value["path"]
    policy_sha = gate._sha256(path)
    result = {"schema": "costflow.wrapper_signed_result.v1", "source": plan["source"], "role": "full_setup",
              "unsigned": plan["target"]["unsigned"], "signed": wrapper.identity(Path(plan["target"]["signed"]["path"])),
              "dependency": full.dependency(plan, sealed, policy_sha), "cleanup": wrapper.CLEANUP,
              "native_codes": wrapper.NATIVE_CODES, "succeeded": True,
              "release_qualified": False, "promotion_allowed": False}
    native_result = document(path.parent / "full-result.json", result)
    return document(path.parent / "full-completion.json", {"schema": "costflow.full_setup_completion.v1",
        "policy_sha256": policy_sha, "pack": sealed, "result": native_result})


@pytest.fixture
def assembled(prepared, tmp_path, monkeypatch):
    start_stub(prepared)
    start_setup(prepared)
    packages, sealed = finish_pack(prepared)
    control = tmp_path / "full-control"
    for name in full.CODE:
        target = control / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(full.ROOT / name, target)
    compiler = tmp_path / "compiler"
    for name in ("ISCC.exe", "ISCmplr.dll", "ISPP.dll", "Default.isl"):
        put(compiler / name, b"inert fixture compiler distribution " + name.encode())
    compiler_lock = json.loads((control / full.COMPILER_LOCK).read_text())
    compiler_lock.update(ready=True, enabled=True, members=gate.inventory_rows(compiler), pending=[])
    document(control / full.COMPILER_LOCK, compiler_lock)
    extractor = tmp_path / "extractor/innoextract.exe"
    put(extractor, b"inert fixture extractor, never executed")
    extractor_lock = json.loads((control / full.EXTRACTOR_LOCK).read_text())
    extractor_lock.update(ready=True, enabled=True, windows_qualified=True, binary=wrapper.identity(extractor),
                          qualified_setup_data_versions=["6.4.0.1 (unicode)"],
                          members=gate.inventory_rows(extractor.parent), pending=[])
    document(control / full.EXTRACTOR_LOCK, extractor_lock)
    ca = put(tmp_path / "fixed-public-root.cer", b"inert public CA fixture, no private certificate")
    monkeypatch.setitem(gate.SIGNER, "root_sha256", ca["sha256"])
    monkeypatch.setattr(full, "ROOT", control)
    monkeypatch.setattr(full.inno, "ROOT", control)
    monkeypatch.setattr(full, "sys", type("Platform", (), {"platform": "win32"}))
    monkeypatch.setattr(full.inno, "sys", type("Platform", (), {"platform": "win32"}))
    for key, value in {"GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows",
                       "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_RUN_ATTEMPT": "1"}.items():
        monkeypatch.setenv(key, value)
    raw = pe(b"inert Inno envelope, version " + prepared["context"]["version"].encode())
    unsigned = put(tmp_path / "fixture-unsigned.exe", raw)
    signed = put(tmp_path / "fixture-signed.exe", synthetic_signature(raw))
    plan = {"schema": full.SCHEMA, "enabled": True, "assembly_approved": True, "import_approved": True,
            "signing_allowed": False, "promotion_allowed": False,
            "source": prepared["plan"]["source"], "version": prepared["context"]["version"],
            "inner_checkpoint": {"path": str(prepared["plan_path"]), **wrapper.identity(prepared["plan_path"])},
            "code": {name: gate._sha256(control / name) for name in full.CODE},
            "inputs": {"ca": ca, "installer": {"path": str(control / full.ISS), **wrapper.identity(control / full.ISS)},
                       "install_script": {"path": str(control / full.INSTALL_SCRIPT), **wrapper.identity(control / full.INSTALL_SCRIPT)}},
            "compiler_root": str(compiler), "extractor": {"path": str(extractor), **wrapper.identity(extractor)},
            "verification_tools": prepared["plan"]["verification_tools"],
            "target": {"unsigned": {key: unsigned[key] for key in ("bytes", "sha256")},
                       "signed": signed}}
    path = tmp_path / "full-plan.json"
    document(path, plan)
    calls = []

    def native(path, role, plan, *, deadline, owned=False, diagnostics=None):
        assert deadline == prepared["context"]["_invocation"].deadline
        wrapper.budget(deadline)
        if diagnostics is not None:
            assert owned is True
            diagnostics["tree_cleanup_complete"] = True  # Explicit double, no native proof.
        calls.append(("native", role))
        return {"verified": True, "role": role, **wrapper.identity(path)}

    def command(args, work, log, deadline, diagnostics):
        assert deadline == prepared["context"]["_invocation"].deadline
        wrapper.budget(deadline)
        diagnostics["tree_cleanup_complete"] = True
        calls.append(tuple(args))
        if Path(args[0]).name == "ISCC.exe":
            assert f"/dMyAppVersion={plan['version']}" in args
            destination = Path(next(a.split("=", 1)[1] for a in args if a.startswith("/dOutputDir=")))
            put(destination / f"CostFlow-Full-Setup-{plan['version']}.exe", raw)
            reply = "synthetic compile; no binary executed\n"
        elif "--data-version" in args:
            reply = "6.4.0.1 (unicode)\n"
        elif "--list" in args:
            reply = "".join(f"{p.stat().st_size} tmp\\{p.name}\r\n" for p in sorted((work / "dist_full").iterdir()))
        else:
            destination = Path(args[args.index("--output-dir") + 1]) / "tmp"
            destination.mkdir()
            for p in (work / "dist_full").iterdir():
                shutil.copyfile(p, destination / p.name)
            reply = ""
        log.write_text(reply)
        return reply

    monkeypatch.setattr(wrapper, "verify_signature", native)
    monkeypatch.setattr(full, "command", command)
    value = {"context": prepared["context"], "packages": packages, "sealed": sealed, "prepared": prepared,
            "plan": plan, "path": path, "calls": calls, "native": native, "command": command,
            "output": Path(prepared["context"]["output"]) / "full-setup"}
    value["completion"] = make_completion(value, sealed)
    return value


def run(value):
    return full.complete_full_setup(value["context"], value["packages"], value["sealed"],
                                    value["path"], gate._sha256(value["path"]),
                                    value["completion"]["path"], gate._sha256(Path(value["completion"]["path"])))


def test_full_setup_orders_inner_compile_readback_outer_and_keeps_authority_false(assembled):
    value = run(assembled)
    assert value["succeeded"] is True and value["temporary_cleanup_complete"] is True
    assert all(value[key] is False for key in full.FLAGS)
    assert value["full_setup_signature_import_verified"] is True
    assert [c for c in assembled["calls"] if c[0] == "native"] == [
        ("native", "setup"), ("native", "full_setup"), ("native", "full_setup")]
    assert len([c for c in assembled["calls"] if c[0] != "native"]) == 10
    extractions = [c for c in assembled["calls"] if "--extract" in c]
    assert len(extractions) == 3  # Unsigned, signed import and final copy share the repaired reader.
    assert all(c[c.index("--timestamps") + 1] == "utc" for c in extractions)
    assert assembled["calls"][0] == ("native", "setup")
    assert Path(assembled["calls"][1][0]).name == "ISCC.exe"
    assert not any(p.name.startswith("inno-owned-") for p in assembled["output"].iterdir())
    proof = value["readback"]
    assert proof["extraction"]["file_count"] == 3
    assert proof["nested"]["inno_payload"]["embedded_files_match"] is True
    assert proof["nested"]["pack_readback"]["invocation"] == value["invocation"]
    with pytest.raises(gate.PreparationError, match="REPLAY"):
        run(assembled)


@pytest.mark.parametrize("change", ["disabled", "assembly", "import", "integer", "signing", "promotion",
                                   "source", "version", "pack", "code", "extra_target", "dependency",
                                   "ca", "script", "verifier", "compiler", "extractor"])
def test_binding_and_pending_tools_reject_before_output(assembled, change):
    plan = copy.deepcopy(assembled["plan"])
    if change in {"disabled", "assembly", "import"}:
        plan[{"disabled": "enabled", "assembly": "assembly_approved", "import": "import_approved"}[change]] = False
    elif change == "integer":
        plan["enabled"] = 1
    elif change in {"signing", "promotion"}:
        plan[change + "_allowed"] = True
    elif change == "source":
        plan["source"]["commit"] = "9" * 40
    elif change == "version":
        plan["version"] = "0.0.3"
    elif change == "pack":
        path = Path(assembled["completion"]["path"])
        value = json.loads(path.read_text())
        value["pack"]["invocation"] = "copied-old-run"
        document(path, value)
    elif change == "code":
        plan["code"][full.ISS] = "0" * 64
    elif change == "extra_target":
        plan["target"]["other.exe"] = {}
    elif change == "dependency":
        path = Path(assembled["completion"]["path"])
        value = json.loads(path.read_text())
        value["policy_sha256"] = "0" * 64
        document(path, value)
    elif change in {"ca", "script"}:
        name = "ca" if change == "ca" else "install_script"
        plan["inputs"][name] = put(assembled["path"].parent / "replacement.txt", b"wrong input")
    elif change == "verifier":
        plan["verification_tools"]["signtool"] = put(assembled["path"].parent / "wrong-tool.exe", b"wrong")
    elif change == "compiler":
        put(Path(plan["compiler_root"]) / "extra.dll", b"unlocked compiler dependency")
    else:
        put(Path(plan["extractor"]["path"]).parent / "extra.dll", b"unlocked extractor dependency")
    document(assembled["path"], plan)
    with pytest.raises((gate.PreparationError, full.inno.ExtractionError)):
        run(assembled)
    assert not assembled["output"].exists() and not assembled["calls"]


@pytest.mark.parametrize("change", ["result_source", "result_dependency", "cleanup", "native", "native_final",
                                   "unsigned", "pe_body", "nested", "extra", "deadline", "staged_script"])
def test_failures_preserve_diagnostics_and_never_accept_signed_output(assembled, monkeypatch, change):
    plan = assembled["plan"]
    completion_path = Path(assembled["completion"]["path"])
    completion = json.loads(completion_path.read_text())
    if change in {"result_source", "result_dependency", "cleanup"}:
        path = Path(completion["result"]["path"])
        value = json.loads(path.read_text())
        if change == "cleanup":
            value["cleanup"]["certificate_absent"] = False
        elif change == "result_source":
            value["source"]["tree"] = "9" * 40
        else:
            value["dependency"]["sha256"] = "0" * 64
        completion["result"] = document(path, value)
        document(completion_path, completion)
    if change == "pe_body":
        path = Path(plan["target"]["signed"]["path"])
        raw = bytearray(path.read_bytes())
        raw[512] ^= 1
        path.write_bytes(raw)
        # Rebind both public descriptors before intake. Their consistency still
        # cannot authorize replacement of the compiled unsigned PE's resources.
        plan["target"]["signed"] = {"path": str(path), **wrapper.identity(path)}
        document(assembled["path"], plan)
        assembled["completion"] = make_completion(assembled, assembled["sealed"])
    native_count = 0

    def native(*args, **kwargs):
        nonlocal native_count
        native_count += 1
        if (change == "native" and native_count == 2) or (change == "native_final" and native_count == 3):
            gate._require(False, "Synthetic native rejection", "NATIVE_TEST_REJECTED")
        return assembled["native"](*args, **kwargs)

    def command(args, work, log, deadline, diagnostics):
        value = assembled["command"](args, work, log, deadline, diagnostics)
        if Path(args[0]).name == "ISCC.exe":
            if change == "deadline":
                assembled["context"]["_invocation"].deadline = time.monotonic() - 1
            elif change in {"unsigned", "staged_script"}:
                target = (next((work / "compiled").iterdir()) if change == "unsigned"
                          else work / "dist_full/InstallCert.ps1")
                target.write_bytes(target.read_bytes() + b"tampered")
        if "--extract" in args and change in {"nested", "extra"}:
            destination = Path(args[args.index("--output-dir") + 1])
            if change == "nested":
                (destination / "tmp/CostFlow-Setup.exe").write_bytes(b"old unsigned or other-source Setup")
            else:
                (destination / "unapproved.exe").write_bytes(b"extra target")
        return value

    monkeypatch.setattr(wrapper, "verify_signature", native)
    monkeypatch.setattr(full, "command", command)
    with pytest.raises((gate.PreparationError, full.inno.ExtractionError)):
        run(assembled)
    output = assembled["output"]
    diagnostics = json.loads((output / "diagnostics.json").read_text())
    assert diagnostics["succeeded"] is False and diagnostics["failure_code"]
    assert not list((output / "signed").glob("*.exe"))
    assert diagnostics["temporary_cleanup_complete"] is (change != "extra")
    assert assembled["context"]["_invocation"].cancelled is True
    if change == "pe_body":
        assert diagnostics["failure_code"] == "WRAPPER_PE_CONTENT_DIFFER"


def test_public_pack_receipt_cannot_restore_protected_controller(assembled):
    context = {key: value for key, value in assembled["context"].items() if key != "_invocation"}
    with pytest.raises(gate.PreparationError, match="INVOCATION_REQUIRED"):
        full.complete_full_setup(context, assembled["packages"], assembled["sealed"],
                                 assembled["path"], gate._sha256(assembled["path"]),
                                 assembled["completion"]["path"], gate._sha256(Path(assembled["completion"]["path"])))
    assert not assembled["output"].exists()


@pytest.mark.parametrize("change", ["unfinished", "inner_setup", "committed_disabled", "compiler_pending", "extractor_pending",
    "compiler_disabled", "extractor_disabled"])
def test_order_and_actual_disabled_contract_block_before_any_tool(assembled, change):
    plan = copy.deepcopy(assembled["plan"])
    if change == "unfinished":
        assembled["context"]["_invocation"].completed = False
    elif change == "inner_setup":
        (assembled["packages"] / wrapper.SETUP).write_bytes(b"other or unsigned Setup")
    elif change == "committed_disabled":
        root = Path(__file__).resolve().parents[1]
        document(assembled["path"], json.loads((root /
            "docs/signing-owner-approval/full-setup-import-20261009/checkpoint.disabled.json").read_text()))
    else:
        name = full.COMPILER_LOCK if change.startswith("compiler_") else full.EXTRACTOR_LOCK
        lock_path = full.ROOT / name
        lock = json.loads(lock_path.read_text())
        lock["enabled" if change.endswith("disabled") else "ready"] = False
        document(lock_path, lock)
        plan["code"][name] = gate._sha256(lock_path)
        document(assembled["path"], plan)
    with pytest.raises(gate.PreparationError):
        run(assembled)
    assert not assembled["output"].exists() and not assembled["calls"]


def test_full_native_request_binds_version_and_owns_public_transport(assembled, monkeypatch):
    from scripts import cloud_windows_signature

    monkeypatch.setattr(cloud_windows_signature, "_cms_payload", lambda _: b"inert CMS request fixture")
    monkeypatch.setattr(wrapper, "sys", type("Platform", (), {"platform": "win32"}))
    seen = []

    def owner(args, cwd, env, outgoing, timeout, *, diagnostics, stdin_path):
        request = json.loads(stdin_path.read_text())
        seen.append((request, stdin_path))
        assert args[-1] == str(wrapper.ROOT / wrapper.VERIFIER)
        diagnostics["tree_cleanup_complete"] = True
        outgoing.write(json.dumps({"verified": True, "role": request["role"], "bytes": request["bytes"],
            "sha256": request["sha256"], "signer_thumbprint": gate.SIGNER["thumbprint"]}).encode())
        return 0

    monkeypatch.setattr(wrapper, "owned_command", owner)
    # Invoke the retained real Python verifier with an explicit native double.
    path = Path(assembled["plan"]["target"]["signed"]["path"])
    diagnostics = {}
    wrapper_tests.NATIVE_VERIFIER(path, "full_setup", assembled["plan"],
        deadline=assembled["context"]["_invocation"].deadline, owned=True, diagnostics=diagnostics)
    assert seen[0][0]["version"] == assembled["plan"]["version"]
    assert not seen[0][1].exists() and diagnostics["tree_cleanup_complete"] is True


def test_committed_tool_locks_cannot_be_replaced_with_guessed_versions():
    root = Path(__file__).resolve().parents[1]
    compiler = json.loads((root / full.COMPILER_LOCK).read_text())
    extractor = json.loads((root / full.EXTRACTOR_LOCK).read_text())
    assert compiler["ready"] is compiler["enabled"] is compiler["installer_execution_allowed"] is compiler["signing_allowed"] is False
    assert compiler["source"]["sha256"] == "a360db165cfb1d42d195b020700181e7eaf5db45c1249a24edb51c3c33e9d659"
    members = full.inno.known_inventory(compiler["members"])
    assert len(members) == 93 and sum(row["bytes"] for row in members.values()) == 15548807
    assert {"ISCC.exe", "ISCmplr.dll", "ISPP.dll", "Default.isl"} <= set(members)
    assert hashlib.sha256(json.dumps(compiler["members"], sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest() == (
        "b33b80a18702a3984efbc4946c5f270e4015f411b0943507268b8043b8d7e6e3")
    evidence = json.loads((root / compiler["provenance"]["evidence"]).read_text())
    assert evidence["compiler_members"] == compiler["members"]
    assert extractor["ready"] is extractor["windows_qualified"] is False
    assert extractor["enabled"] is extractor["signing_allowed"] is extractor["installer_execution_allowed"] is False
    assert extractor["binary"] == {"bytes": 2241051,
        "sha256": "666bbba852b5428e1d2dc502c48cc9df96cade556271dca349f3fcc6115985d3"}
    assert extractor["qualified_setup_data_versions"] == ["6.4.0.1 (unicode)"]
    members = full.inno.known_inventory(extractor["members"])
    assert members["innoextract.exe"] == extractor["binary"]
    assert len(members) == 11 and sum(row["bytes"] for row in members.values()) == 2420918
    assert hashlib.sha256(json.dumps(extractor["members"], sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest() == (
        "bd250d76e7a30fb38197700264b51f7d01d92277645cca25cb7f8d3eb0b3a7fb")
    for lock in (compiler, extractor):
        provenance = lock["provenance"]
        assert provenance["consumer_qualified"] is provenance["production_admission_allowed"] is False
        native = provenance["native_tool_diagnostic"]
        assert native["run_id"] == 38000991945 and native["fixed_tools_qualified"] is True
        assert native["source_commit"] == "4f4aec62417c92d3ef4c4030d32f13b666b32e11"
    with pytest.raises(gate.PreparationError, match="COMPILER_PIN_PENDING") as rejected:
        full.tools({})
    assert rejected.value.code == "FULL_SETUP_COMPILER_PIN_PENDING"


@pytest.mark.parametrize("change", ["disabled", "missing_sha", "missing_wrapper"])
def test_optional_full_pack_entry_blocks_before_tool_discovery(prepared, tmp_path, monkeypatch, change):
    packer = wrapper_tests.packer
    monkeypatch.setattr(packer, "sys", type("Platform", (), {"platform": "win32"}))
    for key, value in {"GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows", "RUNNER_ENVIRONMENT": "github-hosted",
                       "GITHUB_RUN_ATTEMPT": "1", "RUNNER_TEMP": str(tmp_path)}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(packer.shutil, "which", lambda _: pytest.fail("disabled Full Setup reached discovery"))
    root = Path(__file__).resolve().parents[1]
    path = root / "docs/signing-owner-approval/full-setup-import-20261009/checkpoint.disabled.json"
    arguments = {"full_setup_checkpoint": path}
    if change != "missing_sha":
        arguments["full_setup_checkpoint_sha256"] = gate._sha256(path)
    if change != "missing_wrapper":
        arguments.update(wrapper_checkpoint=prepared["plan_path"],
                         wrapper_checkpoint_sha256=gate._sha256(prepared["plan_path"]))
    output = tmp_path / "full-disabled-entry"
    with pytest.raises(gate.PreparationError):
        packer.pack_verified_payload(prepared["payload"], prepared["context"]["version"], output,
                                     prepared["context"]["inventory"], **arguments)
    assert not output.exists()


@pytest.mark.parametrize("change", [None, "old_receipt", "old_result", "replace_input"])
def test_public_pack_api_completes_two_phases_without_predicting_future_seal(assembled, tmp_path, monkeypatch, change):
    prepared = assembled["prepared"]
    packer = wrapper_tests.packer
    monkeypatch.setattr(packer, "sys", type("Platform", (), {"platform": "win32"}))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setattr(packer.shutil, "which", lambda _: "inert-dotnet")
    raw_tool, raw_archive = b"inert vpk dll", b"inert public package archive"
    lock_path = Path(packer.LOCK_NAME)
    lock = json.loads(lock_path.read_text())
    lock["members"]["tools/net8.0/any/vpk.dll"] = {
        "bytes": len(raw_tool), "sha256": hashlib.sha256(raw_tool).hexdigest()}
    lock["package"] = {"sha256": hashlib.sha256(raw_archive).hexdigest()}
    document(lock_path, lock)
    def download_tool(path, _lock, *, deadline):
        assert deadline == work_deadline
        path.write_bytes(raw_archive)
    monkeypatch.setattr(packer, "download_tool", download_tool)

    def extract(_archive, destination, _lock):
        put(destination / "vendor/update.exe", prepared["files"]["lib/app/Squirrel.exe"])
        put(destination / "tools/net8.0/any/vpk.dll", raw_tool)
        return destination / "tools/net8.0/any/vpk.dll"

    pack_calls, selected_seals = [], []
    policy_sha = gate._sha256(assembled["path"])
    old_seal = copy.deepcopy(assembled["sealed"])
    old_manifest = json.loads(Path(assembled["completion"]["path"]).read_text())
    old_result = put(tmp_path / "old-result.json", Path(old_manifest["result"]["path"]).read_bytes())
    assert "pack" not in assembled["plan"] and "result" not in assembled["plan"]["target"]

    def pack_command(args, cwd, *_args, **kwargs):
        if args[-1] == "--list-runtimes":
            return "Microsoft.NETCore.App 8.0.1"
        pack_calls.append(args)
        context = kwargs["wrapper_context"]
        prepared["context"] = context
        temporary = cwd / "vpk-temp/temp.1"
        shutil.copytree(prepared["temporary"], temporary)
        stub = temporary / "PreprocessPackDirWin" / wrapper.STUB
        put(stub, pe(b"synthetic generated stub"))
        local = {**prepared, "temporary": temporary, "stub": stub}
        start_stub(local)
        start_setup(local)
        finish_pack(local)  # Explicit inert tool exit; real protected finish is used.
        return "inert single pack; no native executable ran"

    def select_completion(sealed):
        assert len(pack_calls) == 1
        assert sealed["invocation"] != old_seal["invocation"]
        assert gate._sha256(assembled["path"]) == policy_sha
        selected_seals.append(copy.deepcopy(sealed))
        if change == "replace_input":
            Path(assembled["plan"]["inputs"]["install_script"]["path"]).write_bytes(b"substituted script")
        selected = make_completion(assembled, old_seal if change == "old_receipt" else sealed)
        if change == "old_result":
            # Even a completion with the correct current seal cannot replay a
            # native result bound to the prior invocation/event identities.
            path = Path(selected["path"])
            manifest = json.loads(path.read_text())
            manifest["result"] = old_result
            selected = document(path, manifest)
        return selected

    monkeypatch.setattr(packer, "extract_locked_tool", extract)
    monkeypatch.setattr(packer, "command", pack_command)
    output = tmp_path / "public-two-phase-entry"
    work_deadline = time.monotonic() + 120

    def invoke():
        return packer.pack_verified_payload(prepared["payload"], assembled["plan"]["version"], output,
            gate.inventory_rows(prepared["payload"]), deadline=work_deadline, wrapper_checkpoint=prepared["plan_path"],
            wrapper_checkpoint_sha256=gate._sha256(prepared["plan_path"]),
            full_setup_checkpoint=assembled["path"], full_setup_checkpoint_sha256=policy_sha,
            full_setup_completion=select_completion)

    if change:
        expected = {"old_receipt": "PACK_BINDING", "old_result": "RESULT_BINDING", "replace_input": "CODE_DRIFT"}[change]
        with pytest.raises(gate.PreparationError, match=expected):
            invoke()
        if change == "old_result":
            diagnostic = json.loads((output / "full-setup/diagnostics.json").read_text())
            assert diagnostic["succeeded"] is False and diagnostic["temporary_cleanup_complete"] is True
            assert not (output / "full-setup/signed").exists()
        else:
            assert not (output / "full-setup").exists()
    else:
        reply = invoke()
        assert reply["pack_calls"] == 1 and reply["full_setup_import"]["succeeded"] is True
        assert reply["wrapper_import"] == selected_seals[0]
        assert reply["full_setup_import"]["invocation"] == selected_seals[0]["invocation"]
        assert reply["full_setup_import"]["readback"]["nested"]["pack_readback"] == selected_seals[0]
        assert all(reply["full_setup_import"][key] is False for key in full.FLAGS)
        assert wrapper.invocation(prepared["context"]).deadline == work_deadline
    assert gate._sha256(assembled["path"]) == policy_sha
    assert len(pack_calls) == len(selected_seals) == 1


@pytest.mark.skipif(os.name == "nt", reason="Linux inert stdin transport interface only")
def test_native_public_request_transport_uses_existing_owned_command(tmp_path):
    incoming = tmp_path / "public-request.json"
    incoming.write_bytes(b'{"public":"fixture"}')
    diagnostics = {}
    with tempfile.TemporaryFile() as stream:
        assert wrapper.owned_command([sys.executable, "-I", "-c",
                                      "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"],
                                     tmp_path, {}, stream, 3, diagnostics=diagnostics,
                                     stdin_path=incoming) == 0
        stream.seek(0)
        assert stream.read() == incoming.read_bytes()
    assert diagnostics["tree_cleanup_complete"] is True


def test_owned_request_transport_failure_retains_cleanup_proof(tmp_path):
    incoming = tmp_path / "public-request.json"
    incoming.write_bytes(b"public only")
    diagnostics = {}
    with tempfile.TemporaryFile() as stream, pytest.raises(subprocess.TimeoutExpired):
        wrapper.owned_command([sys.executable, "-I", "-c", "import time; time.sleep(3)"],
                              tmp_path, {}, stream, .1, diagnostics=diagnostics, stdin_path=incoming)
    assert diagnostics["tree_cleanup_complete"] is True
