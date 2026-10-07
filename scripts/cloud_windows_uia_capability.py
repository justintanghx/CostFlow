"""One owned Qt/InvokePattern capability check; no product or trust qualification."""

from __future__ import annotations

import argparse
import ctypes
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import cloud_dev  # noqa: E402
from scripts import cloud_windows_acceptance as qa  # noqa: E402
from scripts import cloud_windows_historical_diagnostic as native  # noqa: E402
from scripts import cloud_windows_signature as signatures  # noqa: E402

SCHEMA = "costflow.owned_qt_uia_capability.v2"
CONFIRM = "RUN ONE OWNED QT UIA CAPABILITY CHECK"
BRANCH = "cloud/windows-uia-capability-preparation-20261007"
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
        self.code = code if code in CODES else "operation-failed"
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


def root_target_contract(parent, target, base_proof, argv, parent_argv, expected_argv, site, source, output):
    require("ownership-rejected", parent["image"] == target["image"] == base_proof
            and target["parent_pid"] == parent["pid"] and parent["created"] <= target["created"]
            and argv == list(expected_argv))
    require("ownership-rejected", len(parent_argv) == 11 and Path(parent_argv[0]).resolve() == site.parent.parent / "Scripts/python.exe"
            and Path(parent_argv[1]).resolve() == Path(__file__).resolve()
            and parent_argv[2:8] == ["run", "--source-commit", source["commit"], "--source-tree", source["tree"], "--output"]
            and Path(parent_argv[8]).resolve() == output.resolve()
            and parent_argv[9:] == ["--confirm", CONFIRM])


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare-lock", "fixture", "root-check", "run"))
    parser.add_argument("--source-commit")
    parser.add_argument("--source-tree")
    parser.add_argument("--output")
    parser.add_argument("--confirm", default="")
    parser.add_argument("--target-pid", type=int)
    parser.add_argument("--target-hwnd", type=int)
    parser.add_argument("--target-creation", type=int)
    parser.add_argument("--fixture-site")
    args = parser.parse_args()
    if args.mode == "fixture":
        return fixture()
    if args.mode == "root-check":
        return root_worker(args.target_pid, args.target_hwnd, args.target_creation, args.fixture_site,
                           {"commit": args.source_commit, "tree": args.source_tree})
    if args.mode == "prepare-lock":
        prepare_lock(args.output)
        return 0
    result = execute(args.source_commit, args.source_tree, args.output, args.confirm)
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
