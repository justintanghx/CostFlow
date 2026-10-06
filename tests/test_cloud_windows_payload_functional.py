"""Synthetic adapter/security checks only; no native Windows or binary execution."""

import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import cloud_velopack_fixture as packer
from scripts import cloud_windows_acceptance as qa
from scripts import cloud_windows_historical_diagnostic as historical
from scripts import cloud_windows_signature as signatures


def native(status="0x800b010a", **changes):
    return {"status": status, "trusted": status == "0x00000000", "state_closed": True,
            "policy": "cache-only-no-revocation", **changes}


@pytest.fixture
def hosted(tmp_path, monkeypatch):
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


@pytest.mark.parametrize("change", [None, "button_id", "username_id", "last_warning", "native_identity"])
def test_update_action_is_bound_to_runtime_selector_and_hwnd(tmp_path, monkeypatch, change):
    from test_cloud_windows_historical_diagnostic import element, tree

    monkeypatch.setattr(historical, "hold_owned_handle", lambda *_: {"synthetic": True})
    closed, calls, guards = [], [], []
    monkeypatch.setattr(historical, "close_owned_handle", closed.append)
    monkeypatch.setattr(historical, "bind_gui_target", lambda *_: (1, 2, 3))
    monkeypatch.setattr(historical, "gui_target_native_identity", lambda *_: (1, 2, 4) if change == "native_identity" else (1, 2, 3))
    user = element(selector="user-runtime", isPassword=False)
    button = {"selector": "update-runtime", "name": "立即更新", "type": "Button",
              "isEnabled": True, "isOffscreen": False, "width": 80, "height": 24, "isInvokable": True}
    control_reads = []
    def ui(verb, _pid, *args, **kwargs):
        calls.append((verb, args, kwargs))
        assert "GITHUB_TOKEN" not in kwargs["env"]
        if verb == "inspect":
            return tree([user])
        assert kwargs["window"] == 123
        selector = args[0]
        if verb == "search":
            return {"matches": [user if selector == "reviewed-user" else button]}
        if verb == "get-value":
            return {"elementId": "wrong" if change == "username_id" else selector, "text": qa.USERNAME}
        if verb == "get-property":
            control_reads.append(selector)
            wrong = change == "button_id" and control_reads.count("update-runtime") == 2
            return {"elementId": "other-button" if wrong else selector, "element": user if selector == "user-runtime" else button}
        assert verb == "invoke" and args == ("update-runtime", "--action", "invoke")
        return {"elementId": selector, "hwnd": 123, "pattern": "InvokePattern",
                "requestedAction": "invoke", "performedAction": "invoke"}
    monkeypatch.setattr(qa, "uia", ui)
    def guard():
        guards.append(True)
        if change == "last_warning" and len(guards) == 3:
            raise RuntimeError("synthetic late warning")
    process = SimpleNamespace(pid=2, create_time=lambda: 3)
    if change is None:
        result = qa.invoke_functional_update(process, tmp_path / "CostFlow.exe", {}, "reviewed-user", "立即更新", guard)
        assert result["invoked"] and not result["formal_acceptance_qualified"]
    else:
        with pytest.raises((RuntimeError, historical.InfrastructureFailure)):
            qa.invoke_functional_update(process, tmp_path / "CostFlow.exe", {}, "reviewed-user", "立即更新", guard)
        assert not any(row[0] == "invoke" for row in calls)
    assert len(closed) == 1


def test_original_strict_signature_still_refuses_untrusted(monkeypatch):
    monkeypatch.setattr(qa, "command", lambda *_a, **_k: '{"status":"NotTrusted","signer":"' + qa.SIGNER + '"}')
    with pytest.raises(RuntimeError, match="Native Authenticode"):
        qa.signature(Path("synthetic.exe"))
