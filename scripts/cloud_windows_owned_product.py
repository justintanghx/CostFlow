"""Target-only adapter for the existing product matrix; no acquisition or run CLI."""

import ctypes
import os
import shutil
import time
from pathlib import Path

from scripts import cloud_windows_acceptance as qa
from scripts import cloud_windows_historical_diagnostic as native
from scripts import cloud_windows_uia_capability as capability

PRODUCT_SOURCE = {"commit": "90d14165ca0aafc156b0bcae61abe34287daea6b",
                  "tree": "8cdbb2e4ddd1a68805b6fed635939a63f0b4f6c7"}
PRODUCT_VERSION = "2.4.7-rc.1"
# There is no new verified Signing receipt for this candidate. A future source
# preparation must freeze that independently checked input hash, never a bool
# supplied by the caller or the expired historical binding.
PRODUCT_INPUT_BINDING_SHA256 = None


def require(code, condition):
    if not condition:
        raise capability.Refusal(code)


def target_policy(current, owners, tracked):
    """No background exemption: only target-linked roots need a product contract."""
    windows, relations = current["windows"], current["relations"]
    require("security-rejected", set(current["security"]) == native.SECURITY_PROCESSES
            and all(type(rows) is list and not rows for rows in current["security"].values()))
    for hwnd, window in windows.items():
        root, owner, parent, enabled = relations[hwnd]
        require("ownership-rejected", root != 0 and type(window["pid"]) is int and window["pid"] > 0)
        if window["pid"] in tracked:
            require("target-popup-rejected", hwnd in owners and owners[hwnd]["pid"] == window["pid"]
                    and (root, owner, parent) == (hwnd, 0, 0) and enabled is True)
        else:
            require("target-popup-rejected", not ({root, owner, parent} & set(owners))
                    and not (set(current["related_pids"][hwnd]) & set(tracked)))
    require("ownership-rejected", set(owners) <= set(windows))


class OwnedProductUIA:
    def __init__(self, source, environment, budget):
        self.source, self.environment, self.budget = source, environment, budget
        self.targets = {}
        tool = shutil.which("winapp", path=environment.get("PATH", environment.get("Path")))
        require("tool-rejected", tool is not None and Path(tool).suffix.lower() == ".exe")
        self.tool = native.local_image_path(tool).resolve(strict=True)
        self.proof = native.python_image(str(self.tool))
        capability.tool_version_output(qa.command(str(self.tool), "--version", env=environment, timeout=self.timeout()))
        self.check_tool()

    def check_tool(self):
        native.signatures._bound_file(self.tool, self.proof["bytes"], self.proof["sha256"])

    def timeout(self, cap=15):
        return min(cap, qa._functional_timeout(self.budget))

    def uia(self, verb, pid, *arguments, env=None, window=None, timeout=15, **options):
        require("ownership-rejected", type(pid) is int and pid > 0 and type(window) is int and window > 0)
        require("ownership-rejected", (pid, window) in self.targets and self.targets[(pid, window)]["role"] == "login")
        require("invoke-result-rejected", verb in {"inspect", "search", "get-property", "get-value", "invoke"}
                and (verb != "invoke" or len(arguments) == 3 and arguments[1:] == ("--action", "invoke")))
        row = self.targets[(pid, window)]
        def owner():
            return native.gui_target_native_identity(window, pid, row["identity"], row["proof"], row["binding"], {})
        require("ownership-rejected", owner() == row["native"])
        self.check_tool()
        value = qa.uia(verb, pid, *arguments, env=self.environment, window=window,
                       timeout=min(qa._functional_timeout(timeout), self.timeout()), executable=str(self.tool), **options)
        self.timeout()
        self.check_tool()
        held = native.read_owned_handle(row["binding"]["api"], row["binding"]["handle"], include_image=False, exit_times=True)
        require("ownership-rejected", held["pid"] == pid and held["creation"] == row["binding"]["identity"]["creation"])
        # Invoke may intentionally make the old GUI exit. Only the retained
        # original object may explain its absence; a read never admits that.
        require("ownership-rejected", type(held["exited"]) is bool
                and (verb == "invoke" and held["exited"] or held["exited"] is False and owner() == row["native"]))
        if verb == "inspect":
            require("ownership-rejected", len(value["windows"]) == 1
                    and int(str(value["windows"][0].get("hwnd", 0)), 0) == window)
        return value

    def bind(self, hwnd, pid, identity, proof, binding, checks, *, product_role="login", deadline=None):
        # The old direct worker flag carries an exact target request here. No
        # observe_windows(direct_baseline=True) or desktop-body collection occurs.
        def left():
            seconds = self.timeout() if deadline is None else min(self.timeout(), deadline - time.monotonic())
            require("timed-out", seconds > 0)
            return seconds
        left()
        before = native.gui_target_native_identity(hwnd, pid, identity, proof, binding, checks)
        target = {"hwnd": hwnd, "pid": pid, "created": identity[0], "path": str(identity[1]),
                  "bytes": proof["bytes"], "sha256": proof["sha256"],
                  "native_creation_filetime": binding["identity"]["creation"]}
        require("ownership-rejected", native.valid_gui_target(target))
        timeout = int(left())
        require("timed-out", timeout >= 1)
        value = native.run_json(*native.observation_command(self.source, direct_baseline=True),
                                role="observation", timeout=timeout, gui_target=target, product_role=product_role)
        left()
        require("target-popup-rejected", native.valid_product_gui_binding(value, self.source, target, product_role, runtime=True))
        require("ownership-rejected", tuple(value["native_binding"]) == before
                == native.gui_target_native_identity(hwnd, pid, identity, proof, binding, checks))
        left()
        self.targets[(pid, hwnd)] = {"role": product_role, "identity": identity, "proof": proof,
                                    "binding": binding, "native": before}
        return before

    def snapshot(self, checks, tracked):
        """Enumerate scalar owners/links; never read unrelated UIA bodies."""
        from ctypes import wintypes

        import psutil

        native.default_desktop(checks)
        context = native.desktop_context()
        session = context.get("session_id")
        require("security-rejected", all(context.get(key) is True for key in
            ("session_query_succeeded", "station_available", "station_is_winsta0", "thread_desktop_available",
             "thread_desktop_is_default")) and session == native.local_process_session(os.getpid())
            and native.local_session_active(session) is True)
        windows = native.visible_windows(checks)
        deadline = time.monotonic() + self.timeout(12)
        security = native.security_process_names(psutil, deadline, owner_pids=set(windows.values()))
        api = ctypes.WinDLL("user32", use_last_error=True, winmode=0x800)
        for name in ("GetAncestor", "GetWindow"):
            function = getattr(api, name)
            function.argtypes, function.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
        api.GetParent.argtypes, api.GetParent.restype = [wintypes.HWND], wintypes.HWND
        api.IsWindowEnabled.argtypes, api.IsWindowEnabled.restype = [wintypes.HWND], wintypes.BOOL
        api.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        api.GetWindowThreadProcessId.restype = wintypes.DWORD
        relations = {hwnd: (int(api.GetAncestor(hwnd, 3) or 0), int(api.GetWindow(hwnd, 4) or 0),
                            int(api.GetParent(hwnd) or 0), bool(api.IsWindowEnabled(hwnd))) for hwnd in windows}
        related_pids = {}
        for hwnd, links in relations.items():
            related_pids[hwnd] = set()
            for link in links[:3]:
                if link:
                    pid = wintypes.DWORD()
                    require("ownership-rejected", api.GetWindowThreadProcessId(link, ctypes.byref(pid)) != 0 and pid.value != 0)
                    related_pids[hwnd].add(pid.value)
        for pid, row in tracked.items():
            held = native.read_owned_handle(row["binding"]["api"], row["binding"]["handle"], include_image=False, exit_times=True)
            require("ownership-rejected", held["pid"] == pid and held["creation"] == row["binding"]["identity"]["creation"])
            if not held["exited"]:
                require("security-rejected", session == native.local_process_session(pid))
        native.default_desktop(checks)
        require("security-rejected", context == native.desktop_context())
        self.timeout()
        return {"desktop": "WinSta0/Default", "active": True, "session_id": session, "security": security,
                "windows": {hwnd: {"hwnd": hwnd, "pid": pid, "visible": True} for hwnd, pid in windows.items()},
                "relations": relations, "related_pids": related_pids}
