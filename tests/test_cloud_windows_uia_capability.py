"""Bounded offline contract evidence; simulated calls never qualify native UIA."""

import ctypes
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from scripts import cloud_windows_uia_capability as probe

COMMIT, TREE = "a" * 40, "b" * 40
PID, HWND = 41, 123


def test_real_qt_window_counter_and_readonly(qtbot):
    window, button, counter = probe.make_window()
    qtbot.addWidget(window)
    window.show()
    assert button.accessibleName() == probe.BUTTON
    assert counter.accessibleName() == probe.COUNTER
    assert counter.isReadOnly() and counter.text() == "0"
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert counter.text() == "1"
    window.close()


def synthetic_summary():
    # An input for projection/validator unit tests, never a native run receipt.
    return {"source": {"commit": COMMIT, "tree": TREE}, "status": "passed", "checkpoint": "completed",
            "failure_code": None, "checks": dict.fromkeys(probe.CHECKS, True),
            "target_root": dict.fromkeys(probe.ROOT_FACTS, True),
            "tool_diagnostic": {"resolved_expected_exe": True, "stdout_shape": "bare", "version_matches": True, "returncode": 0},
            "hashes": dict.fromkeys(("script", "python_image", "winapp_image"), "c" * 64)}


def test_safe_report_fsync_readback_and_strict_projection(tmp_path, capsys):
    value = synthetic_summary()
    value.update(path="C:/secret/PFX", selector="sensitive-selector", receipt={"body": "PRIVATE"})
    result = probe.write_summary(tmp_path, value)
    raw = (tmp_path / "safe-summary.json").read_bytes()
    assert json.loads(raw) == result == probe.validate_summary(result)
    assert capsys.readouterr().out.encode() == raw
    assert len(raw) < probe.REPORT_CAP < 1024 * 1024
    assert not any(word in raw for word in (b"secret", b"PRIVATE", b"sensitive-selector", b"path", b"receipt"))
    assert not result["native_trust_qualified"]
    assert not result["product_acceptance_qualified"]
    assert not result["public_release_qualified"]


@pytest.mark.parametrize("field,bad", [("failure_code", "C:/secret\nTOKEN"), ("failure_code", ["secret"]),
                                     ("checkpoint", ["secret"]), ("hashes", {"script": "secret"})])
def test_unknown_sensitive_values_cannot_be_published_or_pass(field, bad):
    value = synthetic_summary()
    value[field] = bad
    result = probe.safe_summary(value)
    assert result["status"] == "failed" and result["failure_code"] == "operation-failed"
    assert "secret" not in json.dumps(result)
    probe.validate_summary(result)


@pytest.mark.parametrize("field,bad", [("native_capability_passed", 1), ("native_trust_qualified", 0),
                                     ("public_release_qualified", True), ("global_input_used", True),
                                     ("source", {"commit": COMMIT, "tree": TREE, "path": "secret"}),
                                     ("checks", {"source_bound": True}), ("raw_api_body", "secret")])
def test_validator_rejects_schema_and_qualification_drift(field, bad):
    value = probe.safe_summary(synthetic_summary())
    value[field] = bad
    with pytest.raises(probe.Refusal):
        probe.validate_summary(value)


class SimulatedUia:
    """Use the real action contract with deterministic offline CLI envelopes."""
    def __init__(self, failure=None):
        self.failure = failure
        self.counter = "0"
        self.invocations = 0
        self.calls = []

    def __call__(self, verb, *args):
        self.calls.append((verb, *args))
        if verb == "search":
            name, kind = args[0], args[2]
            count = 2 if self.failure == "multiple" else 0 if self.failure == "missing" else 1
            return {"matchCount": count, "hasMore": False,
                    "matches": [{"selector": "runtime-" + kind, "name": name, "type": kind}] * count}
        selector = args[0]
        kind, name = ("Button", probe.BUTTON) if selector == "runtime-Button" else ("Edit", probe.COUNTER)
        if verb == "get-property":
            props = {"IsReadOnly": "True", "Value": self.counter} if kind == "Edit" else {}
            if self.failure == "name-only" and kind == "Edit":
                props = {"Name": self.counter}
            return {"elementId": "drift" if self.failure == "selector" else selector,
                    "element": {"type": kind, "name": name, "isEnabled": True, "isOffscreen": False,
                                "width": 100, "height": 20, "isInvokable": self.failure != "missing-pattern"},
                    "properties": props}
        if verb == "get-value":
            return {"elementId": selector, "text": self.counter}
        if verb == "invoke":
            self.invocations += 1
            assert args[1:] == ("--action", "invoke")
            if self.failure == "timeout":
                raise subprocess.TimeoutExpired("SECRET command path", 12, output="private", stderr="private")
            self.counter = "0" if self.failure == "no-effect" else "1"
            return {"elementId": selector, "hwnd": HWND, "requestedAction": "invoke", "performedAction": "invoke",
                    "pattern": "TogglePattern" if self.failure == "wrong-pattern" else "InvokePattern"}
        raise AssertionError("Unexpected operation")


def test_real_action_contract_simulated_positive_has_one_invoke():
    uia, checks, stages = SimulatedUia(), {}, []
    probe.exercise(PID, HWND, uia, lambda: None, checks, stages.append)
    assert uia.invocations == 1
    assert checks == {"unique_controls": True, "counter_zero": True, "explicit_invoke": True,
                      "invoke_pattern": True, "counter_one": True}
    assert not any(row[0] in {"focus", "click", "send-keys", "set-value"} for row in uia.calls)


@pytest.mark.parametrize("failure,code,invokes", [("multiple", "selection-rejected", 0), ("missing", "selection-rejected", 0),
    ("missing-pattern", "invoke-pattern-missing", 0), ("name-only", "counter-before-rejected", 0),
    ("selector", "control-identity-rejected", 0), ("wrong-pattern", "invoke-result-rejected", 1),
    ("no-effect", "no-effect", 1)])
def test_real_action_contract_simulated_refusals(failure, code, invokes):
    uia, checks = SimulatedUia(failure), {}
    with pytest.raises(probe.Refusal, match=code):
        probe.exercise(PID, HWND, uia, lambda: None, checks, lambda _: None)
    assert uia.invocations == invokes and checks.get("counter_one") is not True


def test_action_timeout_never_retries_or_claims_readback():
    uia, checks = SimulatedUia("timeout"), {}
    with pytest.raises(subprocess.TimeoutExpired):
        probe.exercise(PID, HWND, uia, lambda: None, checks, lambda _: None)
    assert uia.invocations == 1 and checks.get("counter_one") is not True


def test_unrelated_desktop_changes_do_not_become_pattern_target_constraints():
    empty = {key: [] for key in probe.native.SECURITY_PROCESSES}
    for windows in ({HWND: PID}, {HWND: PID, 500: 70, 501: 80}):
        relatives = {window: (window, 0) for window in windows}
        probe.target_scope(windows, PID, HWND, relatives, empty, True)


@pytest.mark.parametrize("failure,code", [("wrong-pid", "ownership-rejected"), ("extra-owned", "target-popup-rejected"),
    ("foreign-popup", "target-popup-rejected"), ("disabled-modal", "target-popup-rejected"),
    ("uac", "security-rejected"), ("smartscreen", "security-rejected")])
def test_target_scope_real_predicates_reject(failure, code):
    windows, relatives = {HWND: PID}, {HWND: (HWND, 0)}
    security, enabled = {key: [] for key in probe.native.SECURITY_PROCESSES}, True
    if failure == "wrong-pid":
        windows[HWND] = 99
    if failure in {"extra-owned", "foreign-popup"}:
        windows[500] = PID if failure == "extra-owned" else 99
        relatives[500] = (HWND, HWND)
    if failure == "disabled-modal":
        enabled = False
    if failure in {"uac", "smartscreen"}:
        security["consent.exe" if failure == "uac" else "smartscreen.exe"] = [99]
    with pytest.raises(probe.Refusal, match=code):
        probe.target_scope(windows, PID, HWND, relatives, security, enabled)


def test_original_native_identity_detects_held_generation_reuse(monkeypatch, tmp_path):
    binding = {"api": object(), "handle": object(), "identity": {"pid": PID, "creation": 100, "path": tmp_path}}
    api = SimpleNamespace()
    for name in ("IsWindow", "IsWindowVisible", "GetWindowThreadProcessId", "GetClassNameW"):
        setattr(api, name, lambda *_: 1)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: api, raising=False)
    monkeypatch.setattr(probe.native, "read_owned_handle", lambda *_: {**binding["identity"], "creation": 101})
    with pytest.raises(probe.native.InfrastructureFailure) as caught:
        probe.native.gui_target_native_identity(HWND, PID, (1, tmp_path), {}, binding, {})
    assert caught.value.receipt["infrastructure_code"] == "process.track"


def test_original_native_identity_rejects_wrong_hwnd_pid(monkeypatch, tmp_path):
    import psutil

    image = tmp_path / "python.exe"
    image.write_bytes(b"synthetic-image-not-executed")
    binding = {"api": object(), "handle": object(), "identity": {"pid": PID, "creation": 100, "path": image}}
    def get_owner(_hwnd, pointer):
        pointer._obj.value = PID + 1
        return 22
    api = SimpleNamespace(IsWindow=lambda *_: 1, IsWindowVisible=lambda *_: 1,
                          GetWindowThreadProcessId=get_owner, GetClassNameW=lambda *_: 1)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: api, raising=False)
    monkeypatch.setattr(probe.native, "read_owned_handle", lambda *_: binding["identity"])
    monkeypatch.setattr(psutil, "Process", lambda _: SimpleNamespace(create_time=lambda: 1, exe=lambda: str(image)))
    proof = {"bytes": image.stat().st_size, "sha256": probe.qa.digest(image)}
    with pytest.raises(probe.native.InfrastructureFailure) as caught:
        probe.native.gui_target_native_identity(HWND, PID, (1, image), proof, binding, {})
    assert caught.value.receipt["infrastructure_code"] == "app.close_owner"


@pytest.mark.parametrize("field", sorted(probe.ROOT_FACTS))
def test_every_real_root_predicate_is_required(field):
    metadata = {"root_owner_hwnd": HWND, "parent_hwnd": 0, "uia": {"pid": PID, "native_hwnd": HWND,
        "control_type_id": 50032, "window_pattern": True, "is_modal": False, "is_dialog": False,
        "offscreen": False, "enabled": True, "property_errors": {}}}
    assert all(probe.root_facts(metadata, PID, HWND).values())
    if field == "readable":
        metadata["uia"]["property_errors"] = {"is_modal": {"hresult": -1, "message": "secret"}}
    elif field == "root_owner":
        metadata["root_owner_hwnd"] = HWND + 1
    else:
        key = {"pid_matches": "pid", "hwnd_matches": "native_hwnd", "window_type": "control_type_id",
               "nonmodal": "is_modal", "non_dialog": "is_dialog", "visible": "offscreen", "window_pattern": "window_pattern"}[field]
        metadata["uia"][key] = None
    facts = probe.root_facts(metadata, PID, HWND)
    assert facts[field] is False
    value = synthetic_summary()
    value["target_root"] = facts
    result = probe.safe_summary(value)
    assert not result["native_capability_passed"] and "secret" not in json.dumps(result)


@pytest.mark.parametrize("failure", [None, "stop", "wait", "close"])
def test_owned_cleanup_attempts_reap_and_handle_close_on_each_failure(monkeypatch, failure):
    calls = []
    def stop(_binding, _timeout):
        calls.append("stop")
        if failure == "stop":
            raise RuntimeError("SECRET SID path")
        return False
    def wait(timeout):
        calls.append("wait")
        if failure == "wait":
            raise subprocess.TimeoutExpired("secret", timeout)
        return 0
    def close(_binding):
        calls.append("close")
        if failure == "close":
            raise RuntimeError("secret")
    monkeypatch.setattr(probe.native, "stop_owned_handle", stop)
    monkeypatch.setattr(probe.native, "close_owned_handle", close)
    child = SimpleNamespace(wait=wait, poll=lambda: 0, kill=lambda: pytest.fail("Exited owned child cannot be killed"))
    forced, cleaned = probe.cleanup_owned(child, {"held": True})
    assert calls == ["stop", "wait", "close"]
    assert not forced and cleaned is (failure is None)


def test_shared_uia_absolute_executable_and_hwnd_scope(monkeypatch, tmp_path):
    commands = []
    def command(*args, **kwargs):
        commands.append((args, kwargs))
        return '{"matchCount":1,"matches":[{}],"hasMore":false}'
    monkeypatch.setattr(probe.qa, "command", command)
    tool = str(tmp_path / "pinned-winapp.exe")
    probe.qa.uia("search", PID, "synthetic", window=HWND, timeout=7, executable=tool)
    assert commands[0][0] == (tool, "ui", "search", "synthetic", "-w", str(HWND), "--json")
    probe.qa.uia("search", PID, "synthetic", window=HWND)
    assert commands[1][0][0] == "winapp"  # Existing callers retain their old default.
    with pytest.raises(RuntimeError):
        probe.qa.uia("search", PID, "synthetic", executable="relative.exe")


@pytest.mark.parametrize("failure", [None, "parent", "image", "argv", "parent-script", "parent-confirm"])
def test_root_worker_scope_requires_the_same_owned_fixture_contract(tmp_path, failure):
    source = {"commit": COMMIT, "tree": TREE}
    site = tmp_path / "venv/Lib/site-packages"
    output = tmp_path / "costflow-uia-capability"
    image = {"path": str(tmp_path / "base-python.exe"), "bytes": 10, "sha256": "c" * 64}
    parent = {"pid": 20, "image": image, "created": 1}
    target = {"pid": PID, "parent_pid": 20, "image": image, "created": 2}
    expected = (image["path"], "-I", "-S", "-B", "-c", probe.BOOTSTRAP, str(site), str(Path(probe.__file__).resolve()), "fixture")
    argv = list(expected)
    parent_argv = [str(site.parent.parent / "Scripts/python.exe"), str(Path(probe.__file__).resolve()), "run",
                   "--source-commit", COMMIT, "--source-tree", TREE, "--output", str(output), "--confirm", probe.CONFIRM]
    if failure == "parent":
        target["parent_pid"] = 99
    if failure == "image":
        target["image"] = {**image, "sha256": "d" * 64}
    if failure == "argv":
        argv[-1] = "arbitrary-script"
    if failure == "parent-script":
        parent_argv[1] = str(tmp_path / "arbitrary.py")
    if failure == "parent-confirm":
        parent_argv[-1] = ""
    if failure is None:
        probe.root_target_contract(parent, target, image, argv, parent_argv, expected, site, source, output)
    else:
        with pytest.raises(probe.Refusal, match="ownership-rejected"):
            probe.root_target_contract(parent, target, image, argv, parent_argv, expected, site, source, output)


def test_cleanup_failed_and_forced_can_never_validate_pass():
    for mutate in (lambda x: x["checks"].update(cleanup_passed=False), lambda x: x.update(forced_cleanup=True)):
        value = synthetic_summary()
        mutate(value)
        result = probe.safe_summary(value)
        assert result["status"] == "failed" and not result["native_capability_passed"]


def test_lock_projection_uses_original_four_hashed_blocks(tmp_path):
    target = tmp_path / "minimal.lock"
    probe.prepare_lock(target)
    raw = target.read_text()
    names = [name for name in probe.RUNTIME if name not in {"python", "winapp"}]
    assert all(f"{name.lower()}=={probe.RUNTIME[name]} " in raw for name in names)
    assert raw.count("==") == 4 and "--hash=sha256:" in raw
    assert "\npyqt6-webengine==" not in raw and "\npytest==" not in raw


def test_linux_real_entry_is_blocked_without_child_or_native_pass(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setattr(probe.sys, "platform", "linux")
    monkeypatch.setattr(probe.subprocess, "Popen", lambda *_a, **_k: pytest.fail("No child allowed"))
    result = probe.execute(COMMIT, TREE, tmp_path / "costflow-uia-capability", probe.CONFIRM)
    assert result["failure_code"] == "host-rejected"
    assert result["status"] == "failed" and not result["native_capability_passed"]
    assert json.loads(capsys.readouterr().out) == result


def test_workflow_independent_manual_path_and_resource_contract():
    import yaml

    path = Path(probe.ROOT) / ".github/workflows/native-windows-capability.yml"
    value = yaml.safe_load(path.read_text())
    assert set(value["on"]) == {"workflow_dispatch"}
    assert value["on"]["workflow_dispatch"]["inputs"]["confirmation"]["default"] == ""
    assert value["permissions"] == {"contents": "read"}
    assert set(value["jobs"]) == {"capability"}
    job = value["jobs"]["capability"]
    assert job["timeout-minutes"] == 7 and job["runs-on"] == "windows-2025"
    assert "github.run_attempt == 1" in job["if"] and "inputs.source_commit == github.sha" in job["if"]
    assert "refs/heads/cloud/windows-owned-product-acceptance-20261007" in job["if"]
    assert "inputs.confirmation == '" + probe.TASK_CONFIRM + "'" in job["if"]
    assert value["concurrency"] == {"group":"costflow-owned-taskdialog-compatibility","cancel-in-progress":False}
    raw = path.read_text()
    assert "secrets." not in raw and "cache" not in " ".join(row.get("uses", "") for row in job["steps"])
    checkout = next(row for row in job["steps"] if row.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["sparse-checkout-cone-mode"] is False
    assert "scripts/*.py" in checkout["with"]["sparse-checkout"] and "tests/" not in checkout["with"]["sparse-checkout"]
    uploads = [row for row in job["steps"] if "upload-artifact@" in row.get("uses", "")]
    assert len(uploads) == 1 and uploads[0]["with"]["retention-days"] == 1
    assert uploads[0]["with"]["path"].endswith("/costflow-taskdialog-safe.zip")
    assert uploads[0]["with"]["compression-level"] == 0 and uploads[0]["with"]["overwrite"] is False
    assert any(row.get("uses") == "microsoft/setup-WinAppCli@" + probe.WINAPP_ACTION
               and row["with"] == {"version": "v0.7.0"} for row in job["steps"])
    run = next(row["run"] for row in job["steps"] if row.get("id") == "probe")
    assert "cloud_windows_uia_capability.py run-taskdialog --source-commit" in run
    assert "costflow-taskdialog-capability" in run and "costflow-uia-capability\"" not in run
    report = next(row["run"] for row in job["steps"] if row.get("id") == "report")
    assert "TASK_CAP,validate_taskdialog_summary" in report and "REPORT_CAP,validate_summary" not in report
    assert "1024*1024-4096" in report and "zipfile.ZIP_STORED" in report
    assert all("--require-hashes" in line for line in raw.splitlines() if "-m pip install" in line)
    assert all("@" not in row.get("uses", "") or len(row["uses"].split("@")[1]) == 40 for row in job["steps"])
    assert "FROZEN_OWNED" not in raw and "SIGNING_" not in raw and "PFX" not in raw
