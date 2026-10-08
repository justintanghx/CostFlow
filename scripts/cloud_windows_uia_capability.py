"""One owned Qt/InvokePattern capability check; no product or trust qualification."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import importlib.metadata
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TASK_ENTRY_STARTED = time.monotonic()  # Includes application-module imports and CLI parsing in the 100s control budget.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import cloud_dev  # noqa: E402
from scripts import cloud_windows_acceptance as qa  # noqa: E402
from scripts import cloud_windows_historical_diagnostic as native  # noqa: E402
from scripts import cloud_windows_signature as signatures  # noqa: E402

SCHEMA = "costflow.owned_qt_uia_capability.v2"
CONFIRM = "RUN ONE OWNED QT UIA CAPABILITY CHECK"
BRANCH = "prep/windows-uia-integration-20261007"
WINAPP_ACTION = "07e45eaf0aaadc0334d061257805477991612ce6"
BUTTON = "CostFlowCapabilityInvoke"
COUNTER = "CostFlowCapabilityCounter"
RUNTIME = {"python": "3.13.7", "PyQt6": "6.11.0", "PyQt6-Qt6": "6.11.2",
           "PyQt6-sip": "13.12.0", "psutil": "7.2.2", "winapp": "v0.7.0"}
CHECKS = {"source_bound", "runtime_locked", "tool_version", "child_bound", "window_bound",
          "unique_controls", "invoke_pattern", "counter_zero", "explicit_invoke", "counter_one",
          "cleanup_passed"}
ROOT_FACTS = native.ROOT_CAPABILITY_FACTS
STAGES = {"preflight", "tool", "launch", "ownership", "selection", "properties", "counter-before",
          "invoke", "counter-after", "cleanup", "source-after", "completed"}
CODES = {"host-rejected", "source-rejected", "runtime-rejected", "tool-rejected", "ready-rejected",
         "ownership-rejected", "security-rejected", "target-popup-rejected", "selection-rejected",
         "properties-rejected", "control-identity-rejected", "invoke-pattern-missing",
         "counter-before-rejected", "invoke-result-rejected", "no-effect", "timed-out",
         "cleanup-failed", "operation-failed"}
REPORT_CAP = 16 * 1024  # Reserve the rest of the <=1 MiB artifact for its transport wrapper.
BOOTSTRAP = ("import runpy,sys;sys.path.append(sys.argv.pop(1));sys.argv.pop(0);"
             "runpy.run_path(sys.argv[0],run_name='__main__')")
TASK_SCHEMA = "costflow.owned_taskdialog_compatibility.v3"
TASK_CONFIRM = "RUN ONE OWNED TASKDIALOG COMPATIBILITY CHECK"
TASK_CAP = 64 * 1024
TASK_TEXT = ("CostFlow TaskDialog fixture", "Owned TaskDialog compatibility",
             "Synthetic fixture, no product update.", "CostFlow TaskDialog sentinel")
TASK_PHASES = ("determinate", "marquee", "close-queued")
TASK_CHECKS = {"source_bound", "runtime_locked", "child_bound", "common_controls_v6",
               "determinate", "marquee", "close_queued_overlap", "drained", "natural_exit", "cleanup_passed"}
TASK_STAGES = {"preflight", "launch", *TASK_PHASES, "drain", "cleanup", "source-after", "completed"}
TASK_TERMINAL_CODES = {"fixture-callback-rejected", "fixture-dialog-rejected", "fixture-close-rejected", "fixture-destroy-rejected"}
TASK_CODES = CODES | TASK_TERMINAL_CODES | {"report-limit"}
TASK_MANIFEST = b'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
<assemblyIdentity type="win32" name="CostFlow.OwnedTaskDialogFixture" version="1.0.0.0"/>
<dependency><dependentAssembly><assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls"
 version="6.0.0.0" processorArchitecture="*" publicKeyToken="6595b64144ccf1df" language="*"/>
</dependentAssembly></dependency></assembly>'''
# Fixed public, redirected-console output of WinAppCli v0.7.0, commit 2fdd020c.
# BannerHelper / FirstRunService / TextWriterLogger; never an arbitrary log prefix.
WINAPP_FIRST_RUN = r"""
           _                                 _ _
 __      _(_)_ __   __ _ _ __  _ __      ___| (_)
 \ \ /\ / / | '_ \ / _` | '_ \| '_ \    / __| | |
  \ V  V /| | | | | (_| | |_) | |_) |  | (__| | |
   \_/\_/ |_|_| |_|\__,_| .__/| .__/    \___|_|_|
                        |_|   |_|
 Windows App Development CLI - Version 0.7.0
 Welcome to the Windows App Development CLI! By using this tool, you agree to the collection of anonymous usage data to help improve the product. You can read the full privacy policy at https://go.microsoft.com/fwlink/?LinkId=521839
 You can opt out of telemetry by setting the WINAPP_CLI_TELEMETRY_OPTOUT environment variable to '1'.
 For more information, please visit: https://aka.ms/winappcli-telemetry-optout
"""


class Refusal(RuntimeError):
    def __init__(self, code):
        self.code = code if code in CODES | TASK_TERMINAL_CODES else "operation-failed"
        super().__init__(self.code)


def require(code, condition):
    if condition is not True:
        raise Refusal(code)


def remaining(deadline):
    seconds = deadline - time.monotonic()
    require("timed-out", seconds > 0)
    return min(12, seconds)


def public_tool_diagnostic(value):
    value = value if type(value) is dict else {}
    shape, code = value.get("stdout_shape"), value.get("returncode")
    return {"resolved_expected_exe": value.get("resolved_expected_exe") is True,
            "stdout_shape": shape if type(shape) is str and shape in {"bare", "fixed-welcome", "other"} else None,
            "version_matches": value.get("version_matches") is True,
            "returncode": code if type(code) is int and -(2 ** 31) <= code < 2 ** 32 else None}


def tool_version_output(raw, diagnostic=None):
    """Accept the exact version, optionally after the fixed v0.7.0 first-run notice."""
    if diagnostic is not None:
        diagnostic.update(stdout_shape="other", version_matches=False)
    require("tool-rejected", type(raw) is str and 0 < len(raw.encode("utf-8")) <= 4096)
    lines = raw.strip().splitlines()
    require("tool-rejected", bool(lines))
    version = lines[-1].strip()
    matches = re.fullmatch(r"(?:v)?0\.7\.0(?:\+[0-9a-f]{7,40})?", version) is not None
    # Spectre.Console may wrap the fixed public message for the captured console width.
    # Only whitespace changes are permitted; unknown messages/control sequences fail.
    known_prefix = len(lines) == 1 or " ".join("\n".join(lines[:-1]).split()) == " ".join(WINAPP_FIRST_RUN.split())
    if diagnostic is not None:
        bare = len(lines) == 1 and re.fullmatch(r"(?:v)?[0-9]+\.[0-9]+\.[0-9]+(?:\+[0-9a-f]{7,40})?", version) is not None
        diagnostic.update(version_matches=matches, stdout_shape="bare" if bare else
                          "fixed-welcome" if len(lines) > 1 and known_prefix else "other")
    require("tool-rejected", matches)
    require("tool-rejected", known_prefix)
    return version


def tool_version_command(tool, environment, timeout, diagnostic):
    try:
        raw = qa.command(tool, "--version", env=environment, timeout=timeout)
    except subprocess.CalledProcessError as error:
        diagnostic["returncode"] = public_tool_diagnostic({"returncode": error.returncode})["returncode"]
        try:
            tool_version_output(error.stdout, diagnostic)
        except Exception:
            pass  # Observation cannot replace the original nonzero-exit failure.
        raise
    diagnostic["returncode"] = 0  # qa.command uses subprocess.run(check=True).
    return tool_version_output(raw, diagnostic)


def bounded_source_check(commit, tree, deadline):
    """The existing exact source predicates with a probe-local command/deadline cap."""
    require("source-rejected", all(type(v) is str and re.fullmatch(r"[0-9a-f]{40}", v) for v in (commit, tree)))
    environment = {**native.environment(), "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never",
                   "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "", "GIT_PAGER": "cat"}
    prefix = ("git", "--no-pager", "-c", "credential.helper=", "-c", "core.askPass=",
              "-c", "core.fsmonitor=false", "-c", "core.autocrlf=false", "-C", str(ROOT))
    values = []
    for arguments in (("rev-parse", "HEAD"), ("rev-parse", "HEAD^{tree}"),
                      ("status", "--porcelain", "--untracked-files=all")):
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            process = subprocess.run((*prefix, *arguments), env=environment, stdin=subprocess.DEVNULL,
                                     stdout=output, stderr=errors, timeout=remaining(deadline), check=False)
            remaining(deadline)  # A late exit zero cannot become source-bound success.
            require("source-rejected", process.returncode == 0)
            output.seek(0)
            raw = output.read(cloud_dev.GIT_PREFLIGHT_OUTPUT_LIMIT + 1)
            require("source-rejected", len(raw) <= cloud_dev.GIT_PREFLIGHT_OUTPUT_LIMIT)
            values.append(raw.decode("utf-8"))
    require("source-rejected", values[0].strip() == commit and values[1].strip() == tree and values[2] == "")
    remaining(deadline)


def complete_source_check(report, commit, tree, deadline):
    report["checks"]["source_bound"] = False
    bounded_source_check(commit, tree, deadline)
    remaining(deadline)
    report["checks"]["source_bound"] = True
    report.update(status="passed", checkpoint="completed", failure_code=None)


def make_window():
    """The same real widget is used by QtTest and by the separate Windows process."""
    from PyQt6.QtWidgets import QLineEdit, QPushButton, QVBoxLayout, QWidget

    window = QWidget()
    window.setWindowTitle("CostFlow owned Qt capability")
    window.setAccessibleName("CostFlowCapabilityWindow")
    layout = QVBoxLayout(window)
    button = QPushButton(BUTTON, window)
    button.setAccessibleName(BUTTON)
    counter = QLineEdit("0", window)
    counter.setAccessibleName(COUNTER)
    counter.setReadOnly(True)
    button.clicked.connect(lambda: counter.setText(str(int(counter.text()) + 1)))
    layout.addWidget(button)
    layout.addWidget(counter)
    window.resize(420, 150)
    return window, button, counter


def fixture():
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication

    require("host-rejected", sys.platform == "win32" and os.name == "nt")
    require("runtime-rejected", os.environ.get("QT_QPA_PLATFORM") == "windows")
    cloud_dev.check_python()
    application = QApplication(["costflow-owned-qt-capability"])
    window, _button, _counter = make_window()
    window.show()
    QTimer.singleShot(0, lambda: print(json.dumps({"hwnd": int(window.winId())}), flush=True))
    # A crashed/hung controller cannot leave this fixture running indefinitely.
    QTimer.singleShot(120_000, application.quit)
    return application.exec()


def prepare_lock(destination):
    cloud_dev.check_python()
    cloud_dev.check_locks()
    blocks = re.findall(r"(?m)^([a-z0-9-]+)==[^\n]*(?:\n[ \t]+[^\n]*)*", cloud_dev.LOCK.read_text())
    require("runtime-rejected", all(blocks.count(name.lower()) == 1 for name in RUNTIME if name not in {"python", "winapp"}))
    rows = []
    for name in RUNTIME:
        if name not in {"python", "winapp"}:
            row = re.findall(rf"(?m)^{re.escape(name.lower())}==[^\n]*(?:\n[ \t]+[^\n]*)*", cloud_dev.LOCK.read_text())
            require("runtime-rejected", len(row) == 1 and row[0].startswith(f"{name.lower()}=={RUNTIME[name]} "))
            rows.append(row[0])
    with Path(destination).open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(rows) + "\n")


def safe_summary(value):
    """Strict projection: never publish a selector, text, PID/HWND, path or exception."""
    value = value if type(value) is dict else {}
    source = value.get("source", {})
    source = source if type(source) is dict else {}
    source = {key: source.get(key) for key in ("commit", "tree")}
    require("source-rejected", all(type(v) is str and re.fullmatch(r"[0-9a-f]{40}", v) for v in source.values()))
    checks = value.get("checks", {})
    checks = checks if type(checks) is dict else {}
    checks = {key: checks.get(key) is True for key in sorted(CHECKS)}
    hashes = value.get("hashes", {})
    hashes = hashes if type(hashes) is dict else {}
    hashes = {key: hashes.get(key) if type(hashes.get(key)) is str and re.fullmatch(r"[0-9a-f]{64}", hashes[key]) else None
              for key in ("script", "python_image", "winapp_image")}
    root = value.get("target_root", {})
    root = root if type(root) is dict else {}
    root = {key: root.get(key) if type(root.get(key)) is bool else None for key in sorted(ROOT_FACTS)}
    tool = public_tool_diagnostic(value.get("tool_diagnostic"))
    stage = value.get("checkpoint")
    stage = stage if type(stage) is str and stage in STAGES else "preflight"
    code = value.get("failure_code")
    passed = value.get("status") == "passed" and stage == "completed" and code is None and all(checks.values())
    forced = value.get("forced_cleanup") is True
    passed = passed and not forced and all(hashes.values()) and all(v is True for v in root.values())
    passed = (passed and tool["resolved_expected_exe"] and tool["version_matches"]
              and tool["stdout_shape"] in {"bare", "fixed-welcome"} and tool["returncode"] == 0)
    return {"schema": SCHEMA, "source": source, "runtime": dict(RUNTIME), "winapp_setup_action": WINAPP_ACTION,
            "status": "passed" if passed else "failed", "checkpoint": stage,
            "failure_code": None if passed else code if type(code) is str and code in CODES else "operation-failed",
            "checks": checks, "hashes": hashes, "target_root": root, "tool_diagnostic": tool, "forced_cleanup": forced,
            "native_capability_passed": passed, "native_trust_qualified": False,
            "public_release_qualified": False, "product_acceptance_qualified": False,
            "global_input_used": False}


def validate_summary(value):
    require("operation-failed", type(value) is dict and value == safe_summary(value)
            and set(value) == set(safe_summary(value))
            and set(value["source"]) == {"commit", "tree"}
            and set(value["checks"]) == CHECKS and all(type(v) is bool for v in value["checks"].values())
            and set(value["hashes"]) == {"script", "python_image", "winapp_image"}
            and set(value["target_root"]) == ROOT_FACTS
            and all(v is None or type(v) is bool for v in value["target_root"].values()))
    tool = value["tool_diagnostic"]
    require("operation-failed", type(tool) is dict
            and set(tool) == {"resolved_expected_exe", "stdout_shape", "version_matches", "returncode"}
            and all(type(tool[k]) is bool for k in ("resolved_expected_exe", "version_matches"))
            and (tool["stdout_shape"] is None or type(tool["stdout_shape"]) is str
                 and tool["stdout_shape"] in {"bare", "fixed-welcome", "other"})
            and (tool["returncode"] is None or type(tool["returncode"]) is int
                 and -(2 ** 31) <= tool["returncode"] < 2 ** 32))
    # Python equality considers 0/False and 1/True equal; these fields require exact bools.
    require("operation-failed", all(type(value[k]) is bool for k in ("forced_cleanup", "native_capability_passed",
            "native_trust_qualified", "public_release_qualified", "product_acceptance_qualified", "global_input_used")))
    return value


def write_summary(destination, value):
    summary = validate_summary(safe_summary(value))
    raw = (json.dumps(summary, sort_keys=True, separators=(",", ":")) + "\n").encode()
    require("operation-failed", len(raw) <= REPORT_CAP)
    with (destination / "safe-summary.json").open("xb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    require("operation-failed", (destination / "safe-summary.json").read_bytes() == raw)
    validate_summary(json.loads(raw))
    print(raw.decode(), end="", flush=True)
    return summary


def exercise(pid, hwnd, guarded_uia, guard, checks, checkpoint):
    """Exactly one InvokePattern action; every other operation reads the owned target."""
    def select(name, kind):
        checkpoint("selection")
        result = guarded_uia("search", name, "--type", kind)
        require("selection-rejected", type(result.get("matchCount")) is int and result["matchCount"] == 1
                and result.get("hasMore") is False and len(result.get("matches", [])) == 1)
        row = result["matches"][0]
        selector = row.get("selector")
        require("selection-rejected", type(selector) is str and 0 < len(selector) <= 256
                and row.get("name") == name and row.get("type") == kind)
        return selector

    def properties(selector, name, kind):
        checkpoint("properties")
        result = guarded_uia("get-property", selector)
        require("control-identity-rejected", result.get("elementId") == selector)
        element = result.get("element", {})
        require("properties-rejected", type(element) is dict and element.get("name") == name
                and element.get("type") == kind and native.visible_element(element))
        return element, result.get("properties", {})

    def counter_value(selector, expected):
        _element, props = properties(selector, COUNTER, "Edit")
        checkpoint("counter-before" if expected == "0" else "counter-after")
        code = "counter-before-rejected" if expected == "0" else "no-effect"
        require(code, type(props) is dict and props.get("IsReadOnly") == "True" and props.get("Value") == expected)
        value = guarded_uia("get-value", selector)
        require("control-identity-rejected", value.get("elementId") == selector)
        require(code, value.get("text") == expected)

    button, counter = select(BUTTON, "Button"), select(COUNTER, "Edit")
    checks["unique_controls"] = True
    # Runtime slugs must still resolve uniquely immediately before the action.
    element, _props = properties(button, BUTTON, "Button")
    require("invoke-pattern-missing", element.get("isInvokable") is True)
    counter_value(counter, "0")
    checks["counter_zero"] = True
    require("control-identity-rejected", select(BUTTON, "Button") == button and select(COUNTER, "Edit") == counter)
    element, _props = properties(button, BUTTON, "Button")
    require("invoke-pattern-missing", element.get("isInvokable") is True)
    guard()
    checkpoint("invoke")
    result = guarded_uia("invoke", button, "--action", "invoke")
    require("invoke-result-rejected", result.get("elementId") == button and type(result.get("hwnd")) is int
            and result["hwnd"] == hwnd and result.get("requestedAction") == "invoke"
            and result.get("performedAction") == "invoke" and result.get("pattern") == "InvokePattern")
    checks.update(explicit_invoke=True, invoke_pattern=True)
    guard()
    counter_value(counter, "1")
    checks["counter_one"] = True


def target_scope(windows, pid, hwnd, relatives, security, enabled):
    """No static comparison or background role exemption; reject target-linked roots."""
    require("ownership-rejected", windows.get(hwnd) == pid)
    require("security-rejected", type(security) is dict and set(security) == native.SECURITY_PROCESSES
            and all(type(rows) is list and not rows for rows in security.values()))
    require("target-popup-rejected", enabled is True and [w for w, owner in windows.items() if owner == pid] == [hwnd]
            and all(root != hwnd and owner != hwnd for w, (root, owner) in relatives.items() if w != hwnd))


def root_facts(metadata, pid, hwnd):
    uia = metadata.get("uia", {})
    return {"readable": "error" not in metadata and "error" not in uia and uia.get("property_errors") == {},
            "root_owner": metadata.get("root_owner_hwnd") == hwnd and metadata.get("parent_hwnd") == 0,
            "pid_matches": uia.get("pid") == pid, "hwnd_matches": uia.get("native_hwnd") == hwnd,
            "window_type": uia.get("control_type_id") == 50032, "window_pattern": uia.get("window_pattern") is True,
            "nonmodal": uia.get("is_modal") is False, "non_dialog": uia.get("is_dialog") is False,
            "visible": uia.get("offscreen") is False and uia.get("enabled") is True}


def root_target_contract(parent, target, base_proof, argv, parent_argv, expected_argv, site, source, output,
                         *, mode="run", confirmation=CONFIRM):
    require("ownership-rejected", (mode, confirmation) in {("run", CONFIRM), ("run-taskdialog", TASK_CONFIRM)})
    require("ownership-rejected", parent["image"] == target["image"] == base_proof
            and target["parent_pid"] == parent["pid"] and parent["created"] <= target["created"]
            and argv == list(expected_argv))
    require("ownership-rejected", len(parent_argv) == 11 and Path(parent_argv[0]).resolve() == site.parent.parent / "Scripts/python.exe"
            and Path(parent_argv[1]).resolve() == Path(__file__).resolve()
            and parent_argv[2:8] == [mode, "--source-commit", source["commit"], "--source-tree", source["tree"], "--output"]
            and Path(parent_argv[8]).resolve() == output.resolve()
            and parent_argv[9:] == ["--confirm", confirmation])


def root_worker(pid, hwnd, creation, site, source):
    # Target-only COM work lives in the existing bounded subprocess launcher.
    # This target is the request binding, not an assertion that it was observed.
    target_binding = {"pid": pid, "hwnd": hwnd, "creation": creation}
    require("ownership-rejected", native.valid_root_binding({"source": source, "target": target_binding}))
    facts = dict.fromkeys(root_facts({}, pid, hwnd), False)
    binding = None
    deadline = time.monotonic() + 10  # Inside the parent's <=12-second child cap.
    try:
        import psutil

        from scripts import cloud_windows_passive as passive

        require("host-rejected", sys.platform == "win32" and os.name == "nt" and os.environ.get("GITHUB_ACTIONS") == "true"
                and os.environ.get("GITHUB_SHA") == source["commit"] and os.environ.get("GITHUB_RUN_ATTEMPT") == "1")
        cloud_dev.check_python()
        bounded_source_check(source["commit"], source["tree"], deadline)
        site = native.local_image_path(site).resolve(strict=True)
        require("runtime-rejected", site.is_dir())
        base = native.local_image_path(sys._base_executable).resolve(strict=True)
        proof = native.python_image(str(base))
        script = Path(__file__).resolve()
        expected = (str(base), "-I", "-S", "-B", "-c", BOOTSTRAP, str(site), str(script), "fixture")
        parent, target = native.python_process(os.getppid()), native.python_process(pid)
        output = Path(os.environ["RUNNER_TEMP"]) / "costflow-uia-capability"
        root_target_contract(parent, target, proof, psutil.Process(pid).cmdline(), psutil.Process(parent["pid"]).cmdline(),
                             expected, site, source, output)
        binding = native.hold_owned_handle(pid, base)
        require("ownership-rejected", binding["identity"]["creation"] == creation)
        identity, checks = (target["created"], base), {}
        before = native.gui_target_native_identity(hwnd, pid, identity, proof, binding, checks)
        measured = root_facts(passive.native_window(hwnd, deadline=deadline), pid, hwnd)
        require("ownership-rejected", native.gui_target_native_identity(hwnd, pid, identity, proof, binding, checks) == before
                and native.python_process(parent["pid"]) == parent and native.python_process(pid) == target)
        bounded_source_check(source["commit"], source["tree"], deadline)
        native.close_owned_handle(binding)
        binding = None
        remaining(deadline)
        facts = measured
    except Exception:
        pass
    finally:
        if binding is not None:
            try:
                native.close_owned_handle(binding)
            except Exception:
                facts = dict.fromkeys(facts, False)
    print(json.dumps({"schema": native.ROOT_CAPABILITY_SCHEMA, "source": source, "target": target_binding,
                      "facts": facts}), flush=True)
    return 0


def cleanup_owned(child, binding):
    """Attempt reap and handle close even when the retained stop fails."""
    failed, forced = False, False
    try:
        if binding is not None:
            forced = native.stop_owned_handle(binding, 5)
        elif child.poll() is None:
            child.kill()  # Exact Popen object, never PID enumeration/lookup.
            forced = True
    except Exception:
        failed = True
        try:
            if child.poll() is None:
                child.kill()
                forced = True
        except Exception:
            failed = True
    try:
        require("cleanup-failed", child.wait(timeout=5) in {0, 1})
    except Exception:
        failed = True
    finally:
        if binding is not None:
            try:
                native.close_owned_handle(binding)
            except Exception:
                failed = True
    return forced, not failed


def native_guard(child, binding, hwnd, identity, image_proof, script_proof, argv, deadline, report):
    """Reuse retained-generation checks; inspect other roots only for security/target links."""
    from ctypes import wintypes

    import psutil

    api = ctypes.WinDLL("user32", use_last_error=True, winmode=0x800)
    for name, restype in (("GetAncestor", wintypes.HWND), ("GetWindow", wintypes.HWND)):
        function = getattr(api, name)
        function.argtypes, function.restype = [wintypes.HWND, wintypes.UINT], restype
    api.IsWindowEnabled.argtypes, api.IsWindowEnabled.restype = [wintypes.HWND], wintypes.BOOL
    api.GetParent.argtypes, api.GetParent.restype = [wintypes.HWND], wintypes.HWND
    parent = psutil.Process(os.getpid())
    parent_binding = (parent.create_time(), Path(parent.exe()).resolve())
    first = None

    def guard(*, root=False):
        nonlocal first
        require("timed-out", time.monotonic() < deadline)
        checks = {}
        native.default_desktop(checks)
        context = native.desktop_context()
        session = context.get("session_id")
        require("security-rejected", all(context.get(key) is True for key in ("session_query_succeeded", "station_available",
                "station_is_winsta0", "thread_desktop_available", "thread_desktop_is_default"))
                and session == native.local_process_session(child.pid)
                == native.local_process_session(os.getpid()) and native.local_session_active(session) is True)
        current = native.bind_owned_process(psutil, child, identity[1], image_proof, os.getpid(), parent_binding, checks)
        require("ownership-rejected", current == identity and child.poll() is None)
        process = psutil.Process(child.pid)
        require("ownership-rejected", process.cmdline() == list(argv) and process.children() == [])
        signatures._bound_file(Path(__file__), script_proof["bytes"], script_proof["sha256"])
        observed = native.gui_target_native_identity(hwnd, child.pid, identity, image_proof, binding, checks)
        require("ownership-rejected", first is None or observed == first)
        windows = native.visible_windows(checks)
        security = native.security_process_names(psutil, deadline, owner_pids=set(windows.values()))
        relatives = {window: (int(api.GetAncestor(window, 3) or 0), int(api.GetWindow(window, 4) or 0))
                     for window in windows}
        require("ownership-rejected", all(root for root, _owner in relatives.values()))
        target_scope(windows, child.pid, hwnd, relatives, security, bool(api.IsWindowEnabled(hwnd)))
        require("target-popup-rejected", relatives[hwnd] == (hwnd, 0) and not api.GetParent(hwnd))
        if root:
            source = report["source"]
            command = (*argv[:-1], "root-check", "--target-pid", str(child.pid), "--target-hwnd", str(hwnd),
                       "--target-creation", str(binding["identity"]["creation"]),
                       "--fixture-site", argv[6], "--source-commit", source["commit"], "--source-tree", source["tree"])
            root_binding = {"source": source, "target": {"pid": child.pid, "hwnd": hwnd,
                                                       "creation": binding["identity"]["creation"]}}
            timeout = int(remaining(deadline))
            require("timed-out", timeout >= 1)  # run_json requires whole seconds; never round up the remaining budget.
            receipt = native.run_json(*command, role="root", root_binding=root_binding,
                                      timeout=timeout)
            facts = receipt["facts"]
            report["target_root"] = facts
            require("target-popup-rejected", set(facts) == ROOT_FACTS and all(v is True for v in facts.values()))
            require("ownership-rejected", native.gui_target_native_identity(hwnd, child.pid, identity, image_proof, binding, checks) == observed
                    and psutil.Process(child.pid).cmdline() == list(argv))
        native.default_desktop(checks)
        require("security-rejected", context == native.desktop_context())
        first = observed

    return guard


def execute(commit, tree, output, confirmation):
    source = {"commit": commit, "tree": tree}
    # Reject invalid source before creating any file or process.
    report = {"source": source, "checks": {}, "hashes": {}, "checkpoint": "preflight", "status": "failed",
              "tool_diagnostic": public_tool_diagnostic(None)}
    safe_summary(report)
    destination = Path(output)
    require("host-rejected", destination == Path(os.environ.get("RUNNER_TEMP", "")) / "costflow-uia-capability")
    destination.mkdir(exist_ok=False)
    child = binding = None
    image_proof = None
    started = time.monotonic()
    deadline = started + 100  # Also bounded by a three-minute workflow step.
    def checkpoint(stage):
        report["checkpoint"] = stage
    def command_budget():
        return remaining(deadline)
    try:
        require("host-rejected", confirmation == CONFIRM and sys.platform == "win32" and os.name == "nt"
                and os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_OS") == "Windows"
                and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
                and os.environ.get("GITHUB_SHA") == commit)
        require("host-rejected", not any("PFX" in key.upper() or key.upper().startswith("SIGNING_")
                or key in {"GH_TOKEN", "GITHUB_TOKEN", "COSTFLOW_SOURCE_READ_TOKEN"} for key in os.environ))
        bounded_source_check(commit, tree, deadline)
        report["checks"]["source_bound"] = True
        cloud_dev.check_python()
        cloud_dev.check_locks()
        require("runtime-rejected", all(importlib.metadata.version(name) == version for name, version in RUNTIME.items()
                if name not in {"python", "winapp"}))
        report["checks"]["runtime_locked"] = True
        environment = {**native.environment(), "QT_QPA_PLATFORM": "windows"}
        checkpoint("tool")
        tool = shutil.which("winapp", path=environment.get("PATH", environment.get("Path")))
        report["tool_diagnostic"]["resolved_expected_exe"] = tool is not None and Path(tool).suffix.lower() == ".exe"
        require("tool-rejected", tool is not None and Path(tool).suffix.lower() == ".exe")
        tool = native.local_image_path(tool).resolve(strict=True)
        tool_proof = native.python_image(str(tool))
        tool_version_command(str(tool), environment, command_budget(), report["tool_diagnostic"])
        report["checks"]["tool_version"] = True
        base = native.local_image_path(sys._base_executable).resolve(strict=True)
        site = native.local_image_path(sysconfig.get_path("purelib")).resolve(strict=True)
        require("runtime-rejected", sys.prefix != sys.base_prefix and site.is_dir() and not native.observer_path_overrides(base))
        image_proof = native.python_image(str(base))
        require("runtime-rejected", native.python_process(os.getpid())["image"] == image_proof)
        script_proof = native.python_image(str(Path(__file__).resolve()))
        report["hashes"] = {"script": script_proof["sha256"], "python_image": image_proof["sha256"], "winapp_image": tool_proof["sha256"]}
        argv = (str(base), "-I", "-S", "-B", "-c", BOOTSTRAP, str(site), str(Path(__file__).resolve()), "fixture")
        checkpoint("launch")
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            child = subprocess.Popen(argv, cwd=ROOT, env=environment, shell=False, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)
            binding = native.hold_owned_handle(child.pid, base, child, terminate_owned=True)
            identity = (native.python_process(child.pid)["created"], base)
            ready_deadline = time.monotonic() + min(15, command_budget())
            while True:
                require("ready-rejected", child.poll() is None)
                require("timed-out", time.monotonic() < ready_deadline)
                require("ready-rejected", os.fstat(stdout.fileno()).st_size <= 1024)
                stdout.seek(0)
                raw = stdout.read(1025)
                if raw.endswith(b"\n"):
                    break
                time.sleep(0.02)
            ready = json.loads(raw)
            require("ready-rejected", type(ready) is dict and set(ready) == {"hwnd"}
                    and type(ready["hwnd"]) is int and 0 < ready["hwnd"] < 2**64)
            hwnd = ready["hwnd"]
            checkpoint("ownership")
            guard = native_guard(child, binding, hwnd, identity, image_proof, script_proof, argv, deadline, report)
            guard(root=True)
            report["checks"].update(child_bound=True, window_bound=True)
            def guarded_uia(verb, *arguments):
                guard(root=verb == "invoke")
                signatures._bound_file(tool, tool_proof["bytes"], tool_proof["sha256"])
                try:
                    value = qa.uia(verb, child.pid, *arguments, env=environment, window=hwnd, timeout=command_budget(), executable=str(tool))
                except subprocess.TimeoutExpired:
                    raise Refusal("timed-out") from None
                signatures._bound_file(tool, tool_proof["bytes"], tool_proof["sha256"])
                guard(root=verb == "invoke")
                return value
            exercise(child.pid, hwnd, guarded_uia, guard, report["checks"], checkpoint)
            checkpoint("cleanup")
            def before_close(observed_hwnd):
                require("cleanup-failed", observed_hwnd == hwnd)
                guard(root=True)
            signatures._bound_file(tool, tool_proof["bytes"], tool_proof["sha256"])
            qa.native_close(child, env=environment, window=hwnd, before_close=before_close, timeout=command_budget, uia_executable=str(tool))
            signatures._bound_file(tool, tool_proof["bytes"], tool_proof["sha256"])
            terminal = native.read_owned_handle(binding["api"], binding["handle"], include_image=False)
            require("cleanup-failed", terminal["exited"] is True and terminal["exit_code"] == 0
                    and (terminal["pid"], terminal["creation"]) == (binding["identity"]["pid"], binding["identity"]["creation"]))
            report["checks"]["cleanup_passed"] = True
        checkpoint("source-after")
        complete_source_check(report, commit, tree, deadline)
    except Exception as error:
        report["failure_code"] = (error.code if isinstance(error, Refusal) else "timed-out" if isinstance(error, subprocess.TimeoutExpired)
                                  else "cleanup-failed" if report["checkpoint"] == "cleanup" else "operation-failed")
    finally:
        if child is not None:
            forced, cleaned = cleanup_owned(child, binding)
            report["forced_cleanup"] = forced
            report["checks"]["cleanup_passed"] = cleaned
            if not cleaned and (report.get("status") == "passed" or report.get("failure_code") is None):
                report.update(status="failed", checkpoint="cleanup", failure_code="cleanup-failed")
        if report.get("forced_cleanup") is True and report.get("status") == "passed":
            report.update(status="failed", checkpoint="cleanup", failure_code="cleanup-failed")
        if report.get("status") == "passed" and time.monotonic() >= deadline:
            report.update(status="failed", checkpoint="source-after", failure_code="timed-out")
    return write_summary(destination, report)


def taskdialog_config(callback):
    """The SDK's packed TASKDIALOGCONFIG; pointer-width fields, fixed 32-bit scalars."""
    class Config(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("cbSize", ctypes.c_uint32), ("hwndParent", ctypes.c_void_p), ("hInstance", ctypes.c_void_p),
            ("dwFlags", ctypes.c_uint32), ("dwCommonButtons", ctypes.c_uint32), ("pszWindowTitle", ctypes.c_wchar_p),
            ("pszMainIcon", ctypes.c_void_p), ("pszMainInstruction", ctypes.c_wchar_p), ("pszContent", ctypes.c_wchar_p),
            ("cButtons", ctypes.c_uint32), ("pButtons", ctypes.c_void_p), ("nDefaultButton", ctypes.c_int32),
            ("cRadioButtons", ctypes.c_uint32), ("pRadioButtons", ctypes.c_void_p), ("nDefaultRadioButton", ctypes.c_int32),
            ("pszVerificationText", ctypes.c_wchar_p), ("pszExpandedInformation", ctypes.c_wchar_p),
            ("pszExpandedControlText", ctypes.c_wchar_p), ("pszCollapsedControlText", ctypes.c_wchar_p),
            ("pszFooterIcon", ctypes.c_void_p), ("pszFooter", ctypes.c_wchar_p),
            ("pfCallback", ctypes.c_void_p), ("lpCallbackData", ctypes.c_ssize_t), ("cxWidth", ctypes.c_uint32)]
    config = Config()
    config.cbSize = ctypes.sizeof(Config)
    config.dwFlags = 0x01000000 | 0x0800 | 0x0200  # SIZE_TO_CONTENT / CALLBACK_TIMER / SHOW_PROGRESS_BAR
    config.pszWindowTitle, config.pszMainInstruction, config.pszContent = TASK_TEXT[:3]
    config.pszMainIcon = 0xfffd  # MAKEINTRESOURCE(TD_INFORMATION_ICON), not a custom HICON.
    config.pfCallback = ctypes.cast(callback, ctypes.c_void_p)
    return config


class TaskDialogFixtureState:
    """Only this fixture's UI thread mutates its windows. The observer sends enums."""
    def __init__(self, user, emit, deadline):
        self.user, self.emit, self.deadline = user, emit, deadline
        self.commands = queue.Queue(maxsize=4)
        self.phase, self.hwnd, self.sentinel, self.consumed = None, 0, 0, False
        self.failed, self.ready, self.close_queued = False, False, False
        self.ui_thread = threading.get_ident()
        self.close_requested, self.close_inflight, self.cancel_callback, self.destroyed = False, False, False, False
        self.constructed = False

    def publish(self, termination=None):
        event = {"phase": self.phase, "hwnd": self.hwnd, "sentinel": self.sentinel, "common_controls_v6": True}
        if termination is not None:
            event["termination"] = termination
        self.emit(event)

    def command(self, command):
        expected = {"determinate": "marquee", "marquee": "queue-close", "close-queued": "release-close"}
        require("ready-rejected", threading.get_ident() == self.ui_thread and command == expected.get(self.phase)
                and not self.failed and not self.destroyed and not self.close_requested)
        if command == "marquee":
            self.user.SendMessageW(self.hwnd, 0x0400+103, 1, 0)
            self.user.SendMessageW(self.hwnd, 0x0400+107, 1, 30)
            self.phase = "marquee"
        elif command == "queue-close":
            # Queueing close does NOT consume it. Hold both windows until the observer's ack.
            self.sentinel = int(self.user.CreateWindowExW(0x08000000, "STATIC", TASK_TEXT[3],
                0x90800000, 10, 10, 300, 60, None, None, None, None) or 0)
            require("ready-rejected", self.sentinel > 0)
            self.close_queued = True
            self.phase = "close-queued"
        else:
            require("ready-rejected", self.close_queued and not self.consumed)
            # TaskDialog-specific programmatic Cancel, on its own UI thread.
            # This neither invokes nor clicks the default OK control.
            self.close_requested, self.close_inflight = True, True
            try:
                self.user.SendMessageW(self.hwnd, 0x0400+102, 2, 0)
            finally:
                self.close_inflight = False
            require("fixture-close-rejected", self.cancel_callback and self.consumed and not self.failed)
            return
        self.publish()

    def callback(self, hwnd, message, _wparam, _lparam, _data):
        try:
            remaining(self.deadline)
            require("ready-rejected", threading.get_ident() == self.ui_thread
                    and int(hwnd) > 0 and (self.hwnd in {0,int(hwnd)} if message in {0,7} else int(hwnd) == self.hwnd))
            if message == 7:  # TDN_DIALOG_CONSTRUCTED: bind only, never publish readiness.
                require("ready-rejected", not self.constructed and not self.ready and not self.close_requested
                        and not self.destroyed and self.phase in {None,"determinate"} and _wparam == _lparam == 0)
                self.hwnd, self.constructed = int(hwnd), True
            elif message == 0:  # TDN_CREATED
                require("ready-rejected", self.phase is None and _wparam == _lparam == 0)
                self.hwnd, self.phase = int(hwnd), "determinate"
                self.user.SendMessageW(hwnd, 0x0400+105, 0, 100 << 16)
                self.user.SendMessageW(hwnd, 0x0400+106, 37, 0)
            elif message == 4:  # TDN_TIMER, the only close consumer.
                require("ready-rejected", not self.failed)
                if not self.ready:
                    require("ready-rejected", bool(self.user.IsWindowVisible(self.hwnd)))
                    self.ready = True
                    self.publish()
                try:
                    command = self.commands.get_nowait()
                except queue.Empty:
                    return 0
                self.command(command)
            elif message == 2:  # Only the synchronous fixture-owned Cancel is permitted.
                if (not self.failed and self.close_inflight and self.close_requested and self.close_queued
                        and self.phase == "close-queued" and not self.consumed and not self.destroyed
                        and _wparam == 2 and _lparam == 0):
                    self.close_inflight = False
                    self.consumed, self.cancel_callback = True, True
                    return 0
                self.failed = True
                return 1
            elif message == 5:  # TDN_DESTROYED, separately observed from close acknowledgement.
                require("fixture-destroy-rejected", self.close_requested and self.cancel_callback and self.consumed
                        and not self.failed and not self.destroyed)
                self.destroyed = True
        except Exception:
            self.failed = True
        return 1 if message == 2 and self.failed else 0


def taskdialog_receive(state, stream):
    try:
        while True:
            remaining(state.deadline)
            line = stream.readline(65)
            require("ready-rejected", line in {b"marquee\n", b"queue-close\n", b"release-close\n", b"finish\n"})
            state.commands.put_nowait(line.strip().decode("ascii"))
            if line == b"finish\n":
                return
    except Exception:
        state.failed = True


def taskdialog_join_receiver(receiver, deadline):
    receiver.join(remaining(deadline))
    remaining(deadline)
    require("cleanup-failed", not receiver.is_alive())


def taskdialog_fixture():
    """Real Common Controls v6, private activation context, no Qt or global input."""
    require("host-rejected", sys.platform == "win32" and os.name == "nt")
    cloud_dev.check_python()
    import psutil

    # The private CLI is not an independently selectable native fixture target.
    deadline = time.monotonic()+85
    controller, target = native.python_process(os.getppid()), native.python_process(os.getpid())
    parent_argv, actual = psutil.Process(controller["pid"]).cmdline(), psutil.Process(target["pid"]).cmdline()
    require("ownership-rejected", len(parent_argv) == 11 and len(actual) == 9)
    source = {"commit": parent_argv[4], "tree": parent_argv[6]}
    require("host-rejected", os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GITHUB_SHA") == source["commit"]
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1")
    base = native.local_image_path(sys._base_executable).resolve(strict=True)
    site = native.local_image_path(actual[6]).resolve(strict=True)
    expected = (str(base), "-I", "-S", "-B", "-c", BOOTSTRAP, str(site), str(Path(__file__).resolve()), "taskdialog-fixture")
    root_target_contract(controller, target, native.python_image(str(base)), actual, parent_argv, expected, site, source,
        Path(os.environ["RUNNER_TEMP"])/"costflow-taskdialog-capability", mode="run-taskdialog", confirmation=TASK_CONFIRM)
    bounded_source_check(source["commit"], source["tree"], deadline)
    user = ctypes.WinDLL("user32", use_last_error=True, winmode=0x800)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True, winmode=0x800)
    user.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_size_t, ctypes.c_ssize_t]
    user.SendMessageW.restype = ctypes.c_ssize_t
    user.DestroyWindow.argtypes, user.DestroyWindow.restype = [ctypes.c_void_p], ctypes.c_int32
    user.IsWindowVisible.argtypes, user.IsWindowVisible.restype = [ctypes.c_void_p], ctypes.c_int32
    user.CreateWindowExW.argtypes = [ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32,
        ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32] + [ctypes.c_void_p]*4
    user.CreateWindowExW.restype = ctypes.c_void_p
    class ActCtx(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint32), ("dwFlags", ctypes.c_uint32), ("lpSource", ctypes.c_wchar_p),
            ("architecture", ctypes.c_uint16), ("language", ctypes.c_uint16), ("assembly", ctypes.c_wchar_p),
            ("resource", ctypes.c_wchar_p), ("application", ctypes.c_wchar_p), ("module", ctypes.c_void_p)]
    kernel.CreateActCtxW.argtypes, kernel.CreateActCtxW.restype = [ctypes.POINTER(ActCtx)], ctypes.c_void_p
    kernel.ActivateActCtx.argtypes, kernel.ActivateActCtx.restype = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t)], ctypes.c_int32
    kernel.DeactivateActCtx.argtypes, kernel.DeactivateActCtx.restype = [ctypes.c_uint32, ctypes.c_size_t], ctypes.c_int32
    kernel.ReleaseActCtx.argtypes, kernel.ReleaseActCtx.restype = [ctypes.c_void_p], None
    state = TaskDialogFixtureState(user, lambda value: print(json.dumps(value), flush=True), deadline)
    receiver = threading.Thread(target=taskdialog_receive, args=(state, sys.stdin.buffer), daemon=True)
    with tempfile.TemporaryDirectory(prefix="costflow-taskdialog-", dir=os.environ["RUNNER_TEMP"]) as temporary:
        manifest = Path(temporary)/"common-controls.manifest"
        manifest.write_bytes(TASK_MANIFEST)
        require("runtime-rejected", manifest.read_bytes() == TASK_MANIFEST)
        context = ActCtx(cbSize=ctypes.sizeof(ActCtx), lpSource=str(manifest))
        handle, cookie, active = kernel.CreateActCtxW(ctypes.byref(context)), ctypes.c_size_t(), False
        require("runtime-rejected", handle not in {None, ctypes.c_void_p(-1).value})
        try:
            require("runtime-rejected", bool(kernel.ActivateActCtx(handle, ctypes.byref(cookie))))
            active = True
            common = ctypes.WinDLL("comctl32", use_last_error=True, winmode=0x800)
            class Version(ctypes.Structure):
                _fields_ = [(k, ctypes.c_uint32) for k in ("size", "major", "minor", "build", "platform")]
            version = Version(size=ctypes.sizeof(Version))
            common.DllGetVersion.argtypes, common.DllGetVersion.restype = [ctypes.POINTER(Version)], ctypes.c_int32
            require("runtime-rejected", common.DllGetVersion(ctypes.byref(version)) == 0 and version.major == 6)
            callback = ctypes.WINFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_uint32,
                ctypes.c_size_t, ctypes.c_ssize_t, ctypes.c_ssize_t)(state.callback)
            config = taskdialog_config(callback)
            common.TaskDialogIndirect.argtypes = [ctypes.POINTER(type(config))] + [ctypes.c_void_p]*3
            common.TaskDialogIndirect.restype = ctypes.c_int32
            receiver.start()
            button = ctypes.c_int32()
            hresult = int(common.TaskDialogIndirect(ctypes.byref(config), ctypes.byref(button), None, None))
            termination = {"close_requested":state.close_requested, "cancel_callback":state.cancel_callback,
                "destroyed":state.destroyed, "failed":state.failed, "hresult":hresult & 0xffffffff,
                "button":"cancel" if button.value == 2 else "unset" if button.value == 0 else "other"}
            code = ("fixture-dialog-rejected" if hresult < 0 else "fixture-callback-rejected" if state.failed else
                "fixture-close-rejected" if not state.consumed or not state.cancel_callback or button.value != 2 else
                "fixture-destroy-rejected" if not state.destroyed else None)
            if code is not None:
                print(json.dumps({"capability_entry":"failed", "failure_code":code, "termination":termination}),flush=True)
                raise Refusal(code)
            remaining(state.deadline)
            state.hwnd, state.phase = 0, "drained"
            state.publish(termination)
            # This sentinel is a STATIC owned root; pump it without activating/focusing it.
            class Message(ctypes.Structure):
                _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint32), ("wparam", ctypes.c_size_t),
                    ("lparam", ctypes.c_ssize_t), ("time", ctypes.c_uint32), ("x", ctypes.c_int32),
                    ("y", ctypes.c_int32), ("private", ctypes.c_uint32)]
            user.PeekMessageW.argtypes, user.PeekMessageW.restype = [ctypes.POINTER(Message), ctypes.c_void_p,
                ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32], ctypes.c_int32
            user.TranslateMessage.argtypes, user.TranslateMessage.restype = [ctypes.POINTER(Message)], ctypes.c_int32
            user.DispatchMessageW.argtypes, user.DispatchMessageW.restype = [ctypes.POINTER(Message)], ctypes.c_ssize_t
            while True:
                remaining(state.deadline)
                require("cleanup-failed", not state.failed)
                message = Message()
                while user.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                    user.TranslateMessage(ctypes.byref(message))
                    user.DispatchMessageW(ctypes.byref(message))
                try:
                    require("ready-rejected", state.commands.get_nowait() == "finish")
                    break
                except queue.Empty:
                    time.sleep(0.01)
            taskdialog_join_receiver(receiver, state.deadline)
            require("cleanup-failed", bool(user.DestroyWindow(state.sentinel)))
            state.sentinel, state.phase = 0, "completed"
            state.publish()
        finally:
            if state.sentinel:
                user.DestroyWindow(state.sentinel)  # This exact fixture-created HWND only.
            # A refused return can leave the owned input receiver blocked. The
            # controller closes this pipe on refusal; allow bounded EOF teardown
            # before interpreter shutdown. The successful path already joined it.
            if receiver.is_alive():
                receiver.join(max(0, min(0.25, state.deadline-time.monotonic())))
            try:
                if active:
                    require("cleanup-failed", bool(kernel.DeactivateActCtx(0, cookie)))
            finally:
                kernel.ReleaseActCtx(handle)
    return 0


def taskdialog_node(properties, errors, name, depth, pid, hwnd, ok):
    """Complete typed structure, no raw names, handles, IDs, rectangles or messages."""
    properties, errors, name = (v if type(v) is dict else {} for v in (properties, errors, name))
    text = name.get("text") if name.get("state") == "measured" else None
    tokens = dict(zip((*TASK_TEXT, "", "OK", "&OK"), ("title", "heading", "content", "sentinel", "empty", "idok", "idok"), strict=True))
    safe_errors = {}
    for key in sorted(native.passive.PROPERTIES):
        if key in errors:
            error = errors[key] if type(errors[key]) is dict else {}
            code, result = error.get("predicate"), error.get("hresult")
            safe_errors[key] = {"predicate": code if type(code) is str and code in native.passive.PREDICATES else "unknown",
                "hresult": int(result, 16) if type(result) is str and re.fullmatch(r"0x[0-9a-f]{8}", result) else None,
                "cleanup_failed": bool(error.get("cleanup"))}
    kind, handle = properties.get("control_type_id"), properties.get("native_hwnd")
    return {"depth": depth if type(depth) is int and 0 <= depth <= 8 else None,
            "control_type_id": kind if type(kind) is int and 50000 <= kind <= 50040 else None,
            "name": tokens.get(text, "unknown") if type(text) is str else "unknown",
            "name_measured": type(text) is str,
            "pid_matches": type(properties.get("pid")) is int and properties["pid"] == pid,
            "native_handle_present": type(handle) is int and handle > 0,
            "is_root_handle": type(handle) is int and handle == hwnd,
            "is_idok_handle": type(handle) is int and ok > 0 and handle == ok,
            **{key: properties.get(key) if type(properties.get(key)) is bool else None
               for key in ("enabled", "offscreen", "is_dialog", "window_pattern", "is_modal", "keyboard_focus")},
            "property_errors": safe_errors}


def taskdialog_tree(metadata, pid, hwnd, ok):
    uia = metadata.get("uia", {})
    body = uia.get("body", {})
    rows = body.get("rows", [])
    require("properties-rejected", type(rows) is list and len(rows) <= 128)
    nodes = [taskdialog_node(uia, uia.get("property_errors"), uia.get("private_name"), 0, pid, hwnd, ok)]
    nodes += [taskdialog_node(r.get("properties"), r.get("property_errors"), r.get("name"), r.get("depth"), pid, hwnd, ok)
              for r in rows if type(r) is dict]
    require("properties-rejected", len(nodes) == len(rows)+1)
    return {"readable": "error" not in metadata and "error" not in uia,
            "complete": body.get("complete") is True, "text_complete": body.get("text_complete") is True,
            "readonly_policy": body.get("input_policy") == "no-global-input", "warning_text": body.get("warning_text") is not False,
            "root_owner_matches": metadata.get("root_owner_hwnd") == hwnd and metadata.get("parent_hwnd") == 0,
            "nodes": nodes}


def taskdialog_observe(pid, hwnd, sentinel, identity, proof, binding, checks, deadline):
    """Actual retained identity -> native COM reader -> shared classifier. No actions."""
    from scripts import cloud_windows_owned_product as owned

    user = ctypes.WinDLL("user32", use_last_error=True, winmode=0x800)
    user.GetClassNameW.argtypes, user.GetClassNameW.restype = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int32], ctypes.c_int32
    def read(window):
        remaining(deadline)
        before = native.gui_target_native_identity(window, pid, identity, proof, binding, checks)
        native.default_desktop(checks)
        context = native.desktop_context()
        metadata = native.passive.native_window(window, deadline=deadline, collect_body=True, operation_scope="read-only",
            private_root_text=True, private_owner_pid=pid, private_binding_check=lambda:
            native.gui_target_native_identity(window, pid, identity, proof, binding, checks) == before)
        require("ownership-rejected", before == native.gui_target_native_identity(window, pid, identity, proof, binding, checks))
        native.default_desktop(checks)
        require("security-rejected", context == native.desktop_context())
        remaining(deadline)
        return metadata
    metadata = read(hwnd)
    root_identity = native.gui_target_native_identity(hwnd, pid, identity, proof, binding, checks)
    ok, mapping = owned.taskdialog_button_binding(metadata, hwnd, pid, deadline,
        lambda: native.gui_target_native_identity(hwnd, pid, identity, proof, binding, checks) == root_identity)
    result = {"dialog": taskdialog_tree(metadata, pid, hwnd, ok), "sentinel": None, "classified": False,
        "idok_mapping": mapping}
    try:
        require("properties-rejected", mapping["reason"] == "matched")
        owned.taskdialog_metadata_contract(metadata, hwnd, pid, ok, title=TASK_TEXT[0], heading=TASK_TEXT[1], content=TASK_TEXT[2])
        result["classified"] = True
    except (Refusal, owned.capability.Refusal):
        pass  # Retain the complete safe tree even when the exact metadata contract rejects it.
    if sentinel:
        measured = read(sentinel)
        tree = taskdialog_tree(measured, pid, sentinel, 0)
        result["sentinel"] = tree
        uia = measured.get("uia", {})
        classname = ctypes.create_unicode_buffer(256)
        require("ownership-rejected", user.GetClassNameW(sentinel, classname, len(classname)) > 0 and classname.value.casefold() == "static")
        result["classified"] = (result["classified"] and tree["readable"] and tree["complete"] and tree["root_owner_matches"]
            and len(tree["nodes"]) == 1 and uia.get("pid") == pid and uia.get("native_hwnd") == sentinel
            and type(uia.get("control_type_id")) is int and 50000 <= uia["control_type_id"] <= 50040
            and uia.get("private_name", {}).get("state") == "measured" and uia["private_name"].get("text") == TASK_TEXT[3]
            and native.passive.root_nonmodal(uia, allow_unsupported=True, allow_nonwindow_unknown=True))
    remaining(deadline)
    return result


def taskdialog_scope(windows, pid, roots, relatives, security, *, relation_pids):
    require("security-rejected", type(security) is dict and set(security) == native.SECURITY_PROCESSES
            and all(type(v) is list and not v for v in security.values()))
    require("ownership-rejected", all(type(w) is int and w > 0 and windows.get(w) == pid for w in roots))
    require("ownership-rejected", set(relation_pids) == set(windows)
            and all(type(owners) is dict and set(owners) == set(relatives[w]) - {0}
                    and all(type(p) is int and p > 0 for p in owners.values()) for w,owners in relation_pids.items()))
    require("target-popup-rejected", {w for w, p in windows.items() if p == pid} == set(roots)
            and all(relatives[w] == (w, 0, 0) for w in roots)
            and all(not (set(relation) & set(roots)) and pid not in relation_pids[w].values()
                    for w, relation in relatives.items() if w not in roots))


def taskdialog_reader(pid, hwnd, sentinel, creation, site, source, seconds):
    """Private bounded child CLI. Accept only the controller's exact fixture argv/generation."""
    import psutil

    require("host-rejected", sys.platform == "win32" and os.name == "nt" and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("GITHUB_SHA") == source["commit"] and os.environ.get("GITHUB_RUN_ATTEMPT") == "1")
    require("timed-out", type(seconds) in (int, float) and 0 < seconds <= 10)
    deadline, binding = time.monotonic()+seconds, None
    try:
        bounded_source_check(source["commit"], source["tree"], deadline)
        cloud_dev.check_python()
        site = native.local_image_path(site).resolve(strict=True)
        base = native.local_image_path(sys._base_executable).resolve(strict=True)
        proof = native.python_image(str(base))
        argv = (str(base), "-I", "-S", "-B", "-c", BOOTSTRAP, str(site), str(Path(__file__).resolve()), "taskdialog-fixture")
        target = native.python_process(pid)
        controller = native.python_process(target["parent_pid"])
        require("ownership-rejected", os.getppid() == controller["pid"] and native.python_process(os.getpid())["image"] == proof)
        parent_argv = psutil.Process(controller["pid"]).cmdline()
        root_target_contract(controller, target, proof, psutil.Process(pid).cmdline(), parent_argv, argv, site,
            source, Path(os.environ["RUNNER_TEMP"])/"costflow-taskdialog-capability", mode="run-taskdialog", confirmation=TASK_CONFIRM)
        binding = native.hold_owned_handle(pid, base)
        require("ownership-rejected", binding["identity"]["creation"] == creation)
        result = taskdialog_observe(pid, hwnd, sentinel, (target["created"], base), proof, binding, {}, deadline)
        require("ownership-rejected", native.python_process(pid) == target and native.python_process(controller["pid"]) == controller
                and psutil.Process(pid).cmdline() == list(argv) and psutil.Process(controller["pid"]).cmdline() == parent_argv)
        bounded_source_check(source["commit"], source["tree"], deadline)
        native.close_owned_handle(binding)
        binding = None
        remaining(deadline)
        raw = json.dumps({"schema": TASK_SCHEMA, "source": source,
            "target": {"pid": pid, "hwnd": hwnd, "sentinel": sentinel, "creation": creation}, "observation": result})
        require("properties-rejected", len(raw.encode()) <= TASK_CAP)
        print(raw, flush=True)
        return 0
    finally:
        if binding is not None:
            native.close_owned_handle(binding)


def taskdialog_read_command(argv, request, deadline):
    """Real subprocess and exact JSON consumer; no DPAPI/probe schema reuse."""
    seconds = min(10, remaining(deadline))
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        child = subprocess.run((*argv[:-1], "taskdialog-read", "--source-commit", request["source"]["commit"],
            "--source-tree", request["source"]["tree"], "--target-pid", str(request["target"]["pid"]),
            "--target-hwnd", str(request["target"]["hwnd"]), "--sentinel-hwnd", str(request["target"]["sentinel"]),
            "--target-creation", str(request["target"]["creation"]), "--fixture-site", argv[6],
            "--read-budget", str(seconds)), cwd=ROOT, env=native.environment(), stdin=subprocess.DEVNULL,
            stdout=stdout, stderr=stderr, timeout=seconds, check=False)
        remaining(deadline)
        require("properties-rejected", child.returncode == 0 and os.fstat(stdout.fileno()).st_size <= TASK_CAP
                and os.fstat(stderr.fileno()).st_size <= TASK_CAP)
        stdout.seek(0)
        value = json.loads(stdout.read(TASK_CAP+1))
    require("ownership-rejected", type(value) is dict and set(value) == {"schema", "source", "target", "observation"}
            and value["schema"] == TASK_SCHEMA and value["source"] == request["source"] and value["target"] == request["target"]
            and all(type(v) is int for v in value["target"].values()))
    observation = value["observation"]
    validate_taskdialog_observation(observation)
    remaining(deadline)
    return observation


def validate_taskdialog_observation(observation):
    require("properties-rejected", type(observation) is dict and set(observation) == {"dialog", "sentinel", "classified", "idok_mapping"}
            and type(observation["classified"]) is bool)
    mapping = observation["idok_mapping"]
    booleans = {"present","owner_matches","direct_lookup_present","candidate_unique","child_matches","root_matches","visible","enabled","stable"}
    require("properties-rejected", type(mapping) is dict and set(mapping) == booleans | {"reason"}
            and all(type(mapping[k]) is bool for k in booleans)
            and type(mapping["reason"]) is str and mapping["reason"] in {"matched", "missing", "ambiguous", "candidate-rejected", "owner-unavailable",
                "owner-mismatch", "relationship-rejected", "state-rejected", "unstable"}
            and (mapping["reason"] != "matched" or all(mapping[k] for k in booleans - {"direct_lookup_present"}))
            and (not observation["classified"] or mapping["reason"] == "matched"))
    reason = mapping["reason"]
    if reason in {"missing", "ambiguous", "candidate-rejected"}:
        require("properties-rejected", not any(mapping[k] for k in booleans - {"direct_lookup_present", "candidate_unique"})
                and mapping["candidate_unique"] == (reason == "candidate-rejected"))
    else:
        require("properties-rejected", mapping["present"] and mapping["candidate_unique"]
                and mapping["owner_matches"] == (reason not in {"owner-unavailable", "owner-mismatch"}))
        if reason == "state-rejected":
            require("properties-rejected", mapping["child_matches"] and mapping["root_matches"]
                    and not (mapping["visible"] and mapping["enabled"]))
        if reason == "unstable":
            require("properties-rejected", all(mapping[k] for k in ("child_matches", "root_matches", "visible", "enabled"))
                    and not mapping["stable"])
    for key in ("dialog", "sentinel"):
        tree = observation[key]
        if key == "sentinel" and tree is None:
            continue
        require("properties-rejected", type(tree) is dict and set(tree) == {"readable", "complete", "text_complete", "readonly_policy", "warning_text", "root_owner_matches", "nodes"}
                and all(type(tree[k]) is bool for k in tree if k != "nodes")
                and type(tree["nodes"]) is list and 1 <= len(tree["nodes"]) <= 129)
        for node in tree["nodes"]:
            booleans = {"name_measured", "pid_matches", "native_handle_present", "is_root_handle", "is_idok_handle"}
            optional = {"enabled", "offscreen", "is_dialog", "window_pattern", "is_modal", "keyboard_focus"}
            require("properties-rejected", type(node) is dict and set(node) == booleans | optional | {"depth", "control_type_id", "name", "property_errors"}
                    and all(type(node[k]) is bool for k in booleans)
                    and all(node[k] is None or type(node[k]) is bool for k in optional)
                    and (node["depth"] is None or type(node["depth"]) is int and 0 <= node["depth"] <= 8)
                    and (node["control_type_id"] is None or type(node["control_type_id"]) is int and 50000 <= node["control_type_id"] <= 50040)
                    and type(node["name"]) is str and node["name"] in {"title", "heading", "content", "sentinel", "empty", "idok", "unknown"}
                    and (node["name_measured"] or node["name"] == "unknown")
                    and type(node["property_errors"]) is dict and set(node["property_errors"]) <= set(native.passive.PROPERTIES))
            for error in node["property_errors"].values():
                require("properties-rejected", type(error) is dict and set(error) == {"predicate", "hresult", "cleanup_failed"}
                        and type(error["predicate"]) is str and error["predicate"] in native.passive.PREDICATES | {"unknown"}
                        and (error["hresult"] is None or type(error["hresult"]) is int and 0 <= error["hresult"] < 2**32)
                        and type(error["cleanup_failed"]) is bool)
    return observation


def taskdialog_projected_contract(observation):
    """Reapply the same pure classifier to public facts; no inferred native authority."""
    from scripts import cloud_windows_owned_product as owned

    texts = dict(zip(("title","heading","content","sentinel","empty","idok"), (*TASK_TEXT,"","OK"), strict=True))
    def metadata(tree, hwnd, ok):
        def node(row):
            errors = {key:{"predicate":error["predicate"], "hresult":None if error["hresult"] is None else f"0x{error['hresult']:08x}",
                **({"cleanup":["failed"]} if error["cleanup_failed"] else {})} for key,error in row["property_errors"].items()}
            require("properties-rejected", not (row["is_root_handle"] and row["is_idok_handle"])
                    and (not row["is_root_handle"] and not row["is_idok_handle"] or row["native_handle_present"])
                    and row["control_type_id"] is not None)
            handle = hwnd if row["is_root_handle"] else ok if row["is_idok_handle"] else 80 if row["native_handle_present"] else 0
            properties = {key:row[key] for key in ("enabled","offscreen","is_dialog","window_pattern","is_modal","keyboard_focus")}
            require("properties-rejected", all(v is not None or key in errors for key,v in properties.items()))
            properties.update(pid=42 if row["pid_matches"] else 0, native_hwnd=None if "native_hwnd" in errors else handle,
                              control_type_id=row["control_type_id"])
            return {"depth":row["depth"],"properties":properties,"property_errors":errors,
                    "name":{"state":"measured" if row["name_measured"] else "unavailable","text":texts.get(row["name"],"unknown")}}
        require("properties-rejected", tree["readable"] and tree["complete"] and tree["text_complete"]
                and tree["readonly_policy"] and not tree["warning_text"] and tree["root_owner_matches"]
                and tree["nodes"][0]["depth"] == 0 and all(n["depth"] is not None and n["depth"] > 0 for n in tree["nodes"][1:]))
        rows = [node(row) for row in tree["nodes"]]
        root = rows[0]
        return {"root_owner_hwnd":hwnd,"parent_hwnd":0,"uia":{**root["properties"],"property_errors":root["property_errors"],
            "private_name":root["name"],"body":{"complete":True,"text_complete":True,"input_policy":"no-global-input",
                "warning_text":False,"rows":rows[1:]}}}
    try:
        require("properties-rejected", observation["classified"] is True
                and observation["idok_mapping"]["reason"] == "matched"
                and all(v for k,v in observation["idok_mapping"].items() if k not in {"direct_lookup_present","reason"}))
        dialog = metadata(observation["dialog"],100,50)
        owned.taskdialog_metadata_contract(dialog,100,42,50,title=TASK_TEXT[0],heading=TASK_TEXT[1],content=TASK_TEXT[2])
        if observation["sentinel"] is not None:
            sentinel = metadata(observation["sentinel"],200,0)["uia"]
            require("properties-rejected", sentinel["pid"] == 42 and sentinel["native_hwnd"] == 200
                and sentinel["private_name"]["state"] == "measured" and sentinel["private_name"]["text"] == TASK_TEXT[3]
                and not sentinel["body"]["rows"]
                and native.passive.root_nonmodal(sentinel,allow_unsupported=True,allow_nonwindow_unknown=True))
        return True
    except (Refusal, owned.capability.Refusal):
        return False


def taskdialog_termination(value=None):
    if value is None:
        return {"close_requested":False, "cancel_callback":False, "destroyed":False, "failed":False, "hresult":None, "button":"unknown"}
    require("ready-rejected", type(value) is dict and set(value) == {"close_requested", "cancel_callback", "destroyed", "failed", "hresult", "button"}
            and all(type(value[k]) is bool for k in ("close_requested", "cancel_callback", "destroyed", "failed"))
            and (value["hresult"] is None or type(value["hresult"]) is int and 0 <= value["hresult"] < 2**32)
            and type(value["button"]) is str and value["button"] in {"unknown", "unset", "cancel", "other"})
    return dict(value)


def taskdialog_termination_passed(value):
    return (all(value[k] for k in ("close_requested", "cancel_callback", "destroyed"))
            and not value["failed"] and value["hresult"] is not None and value["hresult"] < 2**31 and value["button"] == "cancel")


def taskdialog_safe_summary(value):
    source = value.get("source", {})
    require("source-rejected", type(source) is dict and set(source) == {"commit", "tree"}
            and all(type(v) is str and re.fullmatch(r"[0-9a-f]{40}", v) for v in source.values()))
    observations = {key: value.get("observations", {}).get(key) for key in TASK_PHASES}
    for observation in observations.values():
        if observation is not None:
            validate_taskdialog_observation(observation)
    checks = {key: value.get("checks", {}).get(key) is True for key in sorted(TASK_CHECKS)}
    hashes = {key: value.get("hashes", {}).get(key) for key in ("script", "python_image")}
    hashes = {key: v if type(v) is str and re.fullmatch(r"[0-9a-f]{64}", v) else None for key, v in hashes.items()}
    stage, code = value.get("checkpoint"), value.get("failure_code")
    stage = stage if type(stage) is str and stage in TASK_STAGES else "preflight"
    forced = value.get("forced_cleanup") is True
    termination = taskdialog_termination(value.get("termination"))
    passed = (value.get("status") == "passed" and stage == "completed" and code is None and all(checks.values())
        and all(hashes.values()) and not forced and all(observations.values())
        and all(taskdialog_projected_contract(o) for o in observations.values())
        and observations["determinate"]["sentinel"] is None and observations["marquee"]["sentinel"] is None
        and observations["close-queued"]["sentinel"] is not None and taskdialog_termination_passed(termination))
    focused = any(n["is_idok_handle"] and n["keyboard_focus"] is True
        for o in observations.values() if o is not None and o["idok_mapping"]["reason"] == "matched" for n in o["dialog"]["nodes"])
    return {"schema": TASK_SCHEMA, "source": dict(source), "fixture_only": True, "product": False, "release": False,
        "native_trust_qualified": False, "global_input_used": False,
        "status": "passed" if passed else "failed", "checkpoint": stage,
        "failure_code": None if passed else code if type(code) is str and code in TASK_CODES else "operation-failed",
        "checks": checks, "hashes": hashes, "observations": observations, "forced_cleanup": forced,
        "termination": termination,
        "focused_idok_coverage": "observed" if focused else "not-observed",
        "progress_mode_evidence": "fixture-state-ack", "budget_seconds": 100, "cleanup_reserve_seconds": 15,
        "read_cap_seconds": 10, "drain_cap_seconds": 5,
        "activation_manifest_sha256": hashlib.sha256(TASK_MANIFEST).hexdigest()}


def validate_taskdialog_summary(value):
    require("operation-failed", type(value) is dict and value == taskdialog_safe_summary(value)
        and set(value) == set(taskdialog_safe_summary(value)) and set(value["checks"]) == TASK_CHECKS
        and all(type(v) is bool for v in value["checks"].values())
        and all(type(value[k]) is bool for k in ("fixture_only", "product", "release", "native_trust_qualified", "global_input_used", "forced_cleanup"))
        and set(value["observations"]) == set(TASK_PHASES) and set(value["hashes"]) == {"script", "python_image"}
        and all(type(value[k]) is int for k in ("budget_seconds", "cleanup_reserve_seconds", "read_cap_seconds", "drain_cap_seconds")))
    require("properties-rejected", len(json.dumps(value, separators=(",", ":")).encode())+1 <= TASK_CAP)
    return value


def taskdialog_event(stdout, child, offset, expected, deadline, *, termination=None):
    while True:
        remaining(deadline)
        require("ready-rejected", os.fstat(stdout.fileno()).st_size <= 4096)
        stdout.seek(offset)
        raw = stdout.readline(4097)
        if raw.endswith(b"\n"):
            event = json.loads(raw)
            if expected == "drained" and type(event) is dict and set(event) == {"capability_entry", "failure_code", "termination"}:
                require("ready-rejected", event["capability_entry"] == "failed"
                        and type(event["failure_code"]) is str and event["failure_code"] in TASK_TERMINAL_CODES)
                facts = taskdialog_termination(event["termination"])
                if termination is not None:
                    termination.update(facts)
                raise Refusal(event["failure_code"])
            if expected == "drained" and type(event) is dict and set(event) == {"capability_entry", "failure_code"}:
                require("ready-rejected", event["capability_entry"] == "failed"
                        and type(event["failure_code"]) is str and event["failure_code"] in TASK_CODES)
                raise Refusal(event["failure_code"])
            require("ready-rejected", child.poll() is None or expected == "completed" and child.poll() == 0)
            keys = {"phase", "hwnd", "sentinel", "common_controls_v6"} | ({"termination"} if expected == "drained" else set())
            require("ready-rejected", type(event) is dict and set(event) == keys
                and event["phase"] == expected and event["common_controls_v6"] is True
                and all(type(event[k]) is int and 0 <= event[k] < 2**64 for k in ("hwnd", "sentinel")))
            live = expected in TASK_PHASES
            require("ready-rejected", (event["hwnd"] > 0) == live and (event["sentinel"] > 0) == (expected in {"close-queued", "drained"})
                    and (not live or event["hwnd"] != event["sentinel"]))
            if expected == "drained":
                facts = taskdialog_termination(event["termination"])
                if termination is not None:
                    termination.update(facts)
                require("ready-rejected", taskdialog_termination_passed(facts))
            remaining(deadline)
            return event, offset+len(raw)
        require("ready-rejected", child.poll() is None or expected == "completed" and child.poll() == 0)
        time.sleep(min(0.01, remaining(deadline)))


def taskdialog_guard(child, binding, identity, image_proof, script_proof, argv, deadline):
    import psutil

    user = ctypes.WinDLL("user32", use_last_error=True, winmode=0x800)
    for key in ("GetAncestor", "GetWindow"):
        getattr(user, key).argtypes, getattr(user, key).restype = [ctypes.c_void_p, ctypes.c_uint32], ctypes.c_void_p
    user.GetParent.argtypes, user.GetParent.restype = [ctypes.c_void_p], ctypes.c_void_p
    user.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p,ctypes.POINTER(ctypes.c_uint32)]
    user.GetWindowThreadProcessId.restype = ctypes.c_uint32
    parent = psutil.Process(os.getpid())
    parent_identity, roots_seen = (parent.create_time(), Path(parent.exe()).resolve()), {}
    def guard(roots):
        remaining(deadline)
        checks = {}
        native.default_desktop(checks)
        context = native.desktop_context()
        session = context.get("session_id")
        require("security-rejected", all(context.get(k) is True for k in ("session_query_succeeded", "station_available",
            "station_is_winsta0", "thread_desktop_available", "thread_desktop_is_default"))
            and session == native.local_process_session(child.pid) == native.local_process_session(os.getpid())
            and native.local_session_active(session) is True)
        require("ownership-rejected", native.read_owned_handle(binding["api"], binding["handle"]) == binding["identity"]
            and native.bind_owned_process(psutil, child, identity[1], image_proof, os.getpid(), parent_identity, checks) == identity
            and child.poll() is None and psutil.Process(child.pid).cmdline() == list(argv) and psutil.Process(child.pid).children() == [])
        signatures._bound_file(Path(__file__), script_proof["bytes"], script_proof["sha256"])
        windows = native.visible_windows(checks)
        relations = {w: (int(user.GetAncestor(w,3) or 0), int(user.GetWindow(w,4) or 0), int(user.GetParent(w) or 0)) for w in windows}
        relation_pids = {}
        for window,related in relations.items():
            relation_pids[window] = {}
            for handle in set(related)-{0}:
                remaining(deadline)
                owner = ctypes.c_uint32()
                require("ownership-rejected", user.GetWindowThreadProcessId(handle,ctypes.byref(owner)) != 0 and owner.value > 0)
                relation_pids[window][handle] = owner.value
        security = native.security_process_names(psutil, deadline, owner_pids=set(windows.values()))
        taskdialog_scope(windows, child.pid, roots, relations, security, relation_pids=relation_pids)
        for window in roots:
            current = native.gui_target_native_identity(window, child.pid, identity, image_proof, binding, checks)
            require("ownership-rejected", roots_seen.get(window, current) == current)
            roots_seen[window] = current
        native.default_desktop(checks)
        require("security-rejected", native.desktop_context() == context)
        remaining(deadline)
    return guard


def taskdialog_cleanup(child, binding, deadline):
    failed, forced = False, False
    try:
        if binding is not None:
            forced = native.stop_owned_handle(binding, min(5, remaining(deadline)))
        elif child.poll() is None:
            child.kill()  # Retained Popen, never newly looked-up PID.
            forced = True
        require("cleanup-failed", child.wait(timeout=min(5, remaining(deadline))) == (1 if forced else 0))
    except Exception:
        failed = True
        try:
            if child.poll() is None:
                child.kill()
                forced = True
            child.wait(timeout=min(5, remaining(deadline)))
        except Exception:
            pass
    finally:
        try:
            if child.stdin is not None:
                child.stdin.close()
        except Exception:
            failed = True
        try:
            if binding is not None:
                native.close_owned_handle(binding)
            remaining(deadline)
        except Exception:
            failed = True
    return forced, not failed


def write_taskdialog_summary(destination, report, deadline):
    def deadline_failure():
        if time.monotonic() >= deadline and report.get("failure_code") is None:
            report.update(status="failed", checkpoint="source-after", failure_code="timed-out")
    deadline_failure()
    summary = taskdialog_safe_summary(report)
    if len(json.dumps(summary,separators=(",", ":")).encode())+1 > TASK_CAP:
        report.update(status="failed", failure_code=report.get("failure_code") or "report-limit", observations={})
        summary = taskdialog_safe_summary(report)
    validate_taskdialog_summary(summary)
    path = destination/"safe-summary.json"
    with path.open("xb") as handle:
        raw = (json.dumps(summary, sort_keys=True, separators=(",", ":"))+"\n").encode()
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    require("operation-failed", path.read_bytes() == raw)
    deadline_failure()
    if report.get("failure_code") is not None and summary["failure_code"] != report["failure_code"]:
        summary = validate_taskdialog_summary(taskdialog_safe_summary(report))
        raw = (json.dumps(summary, sort_keys=True, separators=(",", ":"))+"\n").encode()
        with path.open("r+b") as handle:
            handle.write(raw)
            handle.truncate()
            handle.flush()
            os.fsync(handle.fileno())
        require("operation-failed", path.read_bytes() == raw)
    print(raw.decode(),end="",flush=True)
    return summary


def execute_taskdialog(commit, tree, output, confirmation):
    started = TASK_ENTRY_STARTED
    total_deadline, work_deadline = started+100, started+85
    source = {"commit": commit, "tree": tree}
    report = {"source": source, "checks": {}, "hashes": {}, "checkpoint": "preflight", "status": "failed"}
    taskdialog_safe_summary(report)
    require("host-rejected", confirmation == TASK_CONFIRM and sys.platform == "win32" and os.name == "nt"
        and os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_OS") == "Windows"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
        and os.environ.get("GITHUB_SHA") == commit and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and os.environ.get("GITHUB_REF") == "refs/heads/cloud/windows-owned-product-acceptance-20261007"
        and not any("PFX" in key.upper() or key.upper().startswith("SIGNING_") or key in
            {"GH_TOKEN", "GITHUB_TOKEN", "COSTFLOW_SOURCE_READ_TOKEN"} for key in os.environ))
    destination = Path(output)
    require("host-rejected", destination == Path(os.environ.get("RUNNER_TEMP", ""))/"costflow-taskdialog-capability")
    remaining(work_deadline)
    destination.mkdir(exist_ok=False)
    child = binding = None
    try:
        bounded_source_check(commit, tree, work_deadline)
        report["checks"]["source_bound"] = True
        cloud_dev.check_python()
        cloud_dev.check_locks()
        require("runtime-rejected", importlib.metadata.version("psutil") == RUNTIME["psutil"])
        base = native.local_image_path(sys._base_executable).resolve(strict=True)
        site = native.local_image_path(sysconfig.get_path("purelib")).resolve(strict=True)
        require("runtime-rejected", sys.prefix != sys.base_prefix and site.is_dir() and not native.observer_path_overrides(base))
        image_proof, script_proof = native.python_image(str(base)), native.python_image(str(Path(__file__).resolve()))
        require("runtime-rejected", native.python_process(os.getpid())["image"] == image_proof)
        report["hashes"] = {"script": script_proof["sha256"], "python_image": image_proof["sha256"]}
        report["checks"]["runtime_locked"] = True
        argv = (str(base), "-I", "-S", "-B", "-c", BOOTSTRAP, str(site), str(Path(__file__).resolve()), "taskdialog-fixture")
        report["checkpoint"] = "launch"
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            remaining(work_deadline)
            child = subprocess.Popen(argv, cwd=ROOT, env=native.environment(), stdin=subprocess.PIPE, stdout=stdout, stderr=stderr, shell=False)
            binding = native.hold_owned_handle(child.pid, base, child, terminate_owned=True)
            identity = (native.python_process(child.pid)["created"], base)
            guard = taskdialog_guard(child, binding, identity, image_proof, script_proof, argv, work_deadline)
            offset, dialog = 0, None
            report["observations"] = {}
            def send(command):
                remaining(work_deadline)
                child.stdin.write((command+"\n").encode("ascii"))
                child.stdin.flush()
                remaining(work_deadline)
            for phase, command in zip(TASK_PHASES, (None, "marquee", "queue-close"), strict=True):
                report["checkpoint"] = phase
                if command:
                    send(command)
                phase_deadline = min(work_deadline, time.monotonic()+10)
                event, offset = taskdialog_event(stdout, child, offset, phase, phase_deadline)
                require("ownership-rejected", dialog is None or event["hwnd"] == dialog)
                dialog = event["hwnd"]
                roots = {w for w in (dialog,event["sentinel"]) if w}
                guard(roots)
                report["checks"].update(child_bound=True, common_controls_v6=True)
                request = {"source": source, "target": {"pid": child.pid, "hwnd": dialog,
                    "sentinel": event["sentinel"], "creation": binding["identity"]["creation"]}}
                observation = taskdialog_read_command(argv, request, phase_deadline)
                report["observations"][phase] = observation
                guard(roots)
                require("properties-rejected", observation["classified"] is True
                        and (observation["sentinel"] is not None) == (phase == "close-queued"))
                remaining(phase_deadline)
                report["checks"][{"close-queued":"close_queued_overlap"}.get(phase,phase)] = True
            report["checkpoint"] = "drain"
            drain_deadline = min(work_deadline, time.monotonic()+5)
            send("release-close")
            report["termination"] = taskdialog_termination()
            event, offset = taskdialog_event(stdout, child, offset, "drained", drain_deadline, termination=report["termination"])
            require("ownership-rejected", event["sentinel"] == request["target"]["sentinel"])
            guard({event["sentinel"]})  # Proves the original HWND is absent, not merely close-queued.
            remaining(drain_deadline)
            report["checks"]["drained"] = True
            send("finish")
            event, offset = taskdialog_event(stdout, child, offset, "completed", min(work_deadline, time.monotonic()+5))
            child.wait(timeout=remaining(work_deadline))
            terminal = native.read_owned_handle(binding["api"], binding["handle"], include_image=False)
            require("cleanup-failed", terminal["exited"] is True and terminal["exit_code"] == child.returncode == 0
                and (terminal["pid"],terminal["creation"]) == (child.pid,binding["identity"]["creation"])
                and child.pid not in native.visible_windows({}).values()
                and os.fstat(stdout.fileno()).st_size == offset and os.fstat(stderr.fileno()).st_size == 0)
            remaining(work_deadline)
            report["checks"]["natural_exit"] = True
    except Exception as error:
        report["failure_code"] = error.code if isinstance(error, Refusal) else "timed-out" if isinstance(error, subprocess.TimeoutExpired) else "operation-failed"
    finally:
        if child is not None:
            if report.get("failure_code") is None:
                report["checkpoint"] = "cleanup"
            report["forced_cleanup"], report["checks"]["cleanup_passed"] = taskdialog_cleanup(child,binding,total_deadline)
    try:
        require("cleanup-failed", child is None or report["checks"]["cleanup_passed"] and not report["forced_cleanup"])
        if report.get("failure_code") is None:
            report["checkpoint"] = "source-after"
            complete_source_check(report, commit, tree, total_deadline)
        remaining(total_deadline)
    except Exception as error:
        if report.get("failure_code") is None:
            report.update(status="failed", failure_code=error.code if isinstance(error, Refusal) else "operation-failed")
    return write_taskdialog_summary(destination,report,total_deadline)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare-lock", "fixture", "root-check", "run", "run-taskdialog", "taskdialog-fixture", "taskdialog-read"))
    parser.add_argument("--source-commit")
    parser.add_argument("--source-tree")
    parser.add_argument("--output")
    parser.add_argument("--confirm", default="")
    parser.add_argument("--target-pid", type=int)
    parser.add_argument("--target-hwnd", type=int)
    parser.add_argument("--target-creation", type=int)
    parser.add_argument("--fixture-site")
    parser.add_argument("--sentinel-hwnd", type=int, default=0)
    parser.add_argument("--read-budget", type=float, default=10)
    args = parser.parse_args()
    if args.mode == "fixture":
        return fixture()
    if args.mode == "taskdialog-fixture":
        return taskdialog_fixture()
    if args.mode == "taskdialog-read":
        return taskdialog_reader(args.target_pid, args.target_hwnd, args.sentinel_hwnd, args.target_creation,
            args.fixture_site, {"commit": args.source_commit, "tree": args.source_tree}, args.read_budget)
    if args.mode == "root-check":
        return root_worker(args.target_pid, args.target_hwnd, args.target_creation, args.fixture_site,
                           {"commit": args.source_commit, "tree": args.source_tree})
    if args.mode == "prepare-lock":
        prepare_lock(args.output)
        return 0
    runner = execute_taskdialog if args.mode == "run-taskdialog" else execute
    result = runner(args.source_commit, args.source_tree, args.output, args.confirm)
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    try:
        exit_code = main()
    except Exception as error:
        # Pre-report failures also withhold every raw exception and local path.
        code = error.code if isinstance(error, Refusal) else "operation-failed"
        print(json.dumps({"capability_entry": "failed", "failure_code": code}), flush=True)
        exit_code = 1
    raise SystemExit(exit_code)
