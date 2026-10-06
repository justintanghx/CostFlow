#!/usr/bin/env python3
"""One read-only baseline observation; never install, launch or classify CostFlow."""
import argparse
import ctypes
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import cloud_dev

SCHEMA = "costflow.windows_baseline_inventory.v1"
LIMIT = 262144
TIMEOUT = 30
SCRIPT = Path(__file__).with_suffix(".ps1")
TOP_FIELDS = {"schema", "complete", "stage", "windows", "processes", "security_counts",
              "context", "observer_identity", "native_enumeration", "windows_stable",
              "processes_stable", "context_stable", "classified_safe_windows", "error",
              "desktop_handle_closed", "observer_runtime"}
WINDOW_FIELDS = {"hwnd", "pid", "tid", "class", "visible", "owner_hwnd", "parent_hwnd",
                 "root_owner_hwnd", "uia"}
UIA_FIELDS = {"root_only", "control_type_id", "native_hwnd", "pid", "enabled", "offscreen", "error"}
PROCESS_FIELDS = {"pid", "readable", "signature", "created_utc_ticks", "session_id", "path",
                  "sha256", "path_sha256", "error"}
CONTEXT_FIELDS = {"session_id", "active", "input_desktop", "station", "thread_desktop",
                  "shell_hwnd", "desktop_hwnd", "windows_directory"}


def error_shape(value):
    return (isinstance(value, dict) and set(value) == {"kind", "hresult"}
            and isinstance(value["kind"], str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,63}", value["kind"])
            and isinstance(value["hresult"], str) and re.fullmatch(r"0x[0-9a-f]{8}", value["hresult"]))


def text_shape(value, limit=1024):
    return isinstance(value, str) and 0 < len(value) <= limit and all(ord(x) >= 32 for x in value)


def identity_shape(value):
    return (isinstance(value, dict) and set(value) == {
        "pid", "created_utc_ticks", "session_id", "path", "sha256"}
        and all(type(value[k]) is int and 0 <= value[k] < 2**63
                for k in ("pid", "created_utc_ticks", "session_id"))
        and value["pid"] > 0 and value["created_utc_ticks"] > 0 and text_shape(value["path"])
        and isinstance(value["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]))


def read_receipt(path: Path) -> dict:
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= LIMIT:
        raise RuntimeError("Bounded regular inventory receipt required")
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict) or value.get("schema") != SCHEMA:
        raise RuntimeError("Inventory schema required")
    if (set(value) - TOP_FIELDS or type(value.get("complete")) is not bool
            or not isinstance(value.get("windows"), list) or len(value["windows"]) > 128
            or not isinstance(value.get("processes"), list) or len(value["processes"]) > 32):
        raise RuntimeError("Bounded structural inventory required")
    if not isinstance(value.get("stage"), str) or value["stage"] not in {"compile", "context", "native-windows", "process-identities",
                                   "root-uia", "identity-readback", "finished"}:
        raise RuntimeError("Fixed inventory stage required")
    for key in {"windows_stable", "processes_stable", "context_stable",
                "classified_safe_windows", "desktop_handle_closed"} & value.keys():
        if type(value[key]) is not bool:
            raise RuntimeError("Measured inventory booleans required")
    for row in value["windows"]:
        if (not isinstance(row, dict) or set(row) - WINDOW_FIELDS
                or not isinstance(row.get("class"), str) or len(row["class"]) > 255
                or any(ord(x) < 32 or ord(x) > 126 for x in row["class"])):
            raise RuntimeError("Bounded window class required")
        if (type(row.get("visible")) is not bool or any(
                type(row.get(k)) is not int or not 0 <= row[k] < 2**63
                for k in ("hwnd", "pid", "tid", "owner_hwnd", "parent_hwnd", "root_owner_hwnd"))):
            raise RuntimeError("Numeric native window metadata required")
        if "uia" in row and (not isinstance(row["uia"], dict) or set(row["uia"]) - UIA_FIELDS
                             or row["uia"].get("root_only") is not True):
            raise RuntimeError("Root-only structural UIA required")
        for key, item in row.get("uia", {}).items():
            if key in {"control_type_id", "native_hwnd", "pid"} and type(item) is not int:
                raise RuntimeError("Numeric UIA metadata required")
            if key in {"enabled", "offscreen"} and type(item) is not bool:
                raise RuntimeError("Boolean UIA metadata required")
    for row in value["processes"]:
        if not isinstance(row, dict) or set(row) - PROCESS_FIELDS:
            raise RuntimeError("Structural process fields required")
        if "signature" in row and (not isinstance(row["signature"], dict) or set(row["signature"]) - {
                "status", "microsoft_subject_candidate", "trusted", "state_closed", "policy",
                "embedded_leaf_thumbprint", "signer_source"}):
            raise RuntimeError("Public signature fields required")
        if type(row.get("readable")) is not bool or type(row.get("pid")) is not int:
            raise RuntimeError("Measured process readability required")
        if row["readable"] and not identity_shape({k: row.get(k) for k in (
                "pid", "created_utc_ticks", "session_id", "path", "sha256")}):
            raise RuntimeError("Exact process identity required")
        if "path_sha256" in row and (not isinstance(row["path_sha256"], str)
                                      or not re.fullmatch(r"[0-9a-f]{64}", row["path_sha256"])):
            raise RuntimeError("Path fingerprint required")
        signature = row.get("signature", {})
        for key, item in signature.items():
            if key in {"trusted", "state_closed", "microsoft_subject_candidate"} and type(item) is not bool:
                raise RuntimeError("Measured signature booleans required")
            if key == "status" and (not isinstance(item, str) or item != "unknown"
                                    and re.fullmatch(r"0x[0-9a-f]{8}", item) is None):
                raise RuntimeError("Fixed signature status required")
            if key == "policy" and item != "cache-only-no-revocation":
                raise RuntimeError("Read-only cached signature policy required")
            if key == "embedded_leaf_thumbprint" and (not isinstance(item, str)
                                                       or not re.fullmatch(r"[0-9A-F]{40}", item)):
                raise RuntimeError("Public leaf fingerprint required")
            if key == "signer_source" and item not in {"embedded", "embedded-unavailable-catalog-not-inspected"}:
                raise RuntimeError("Fixed signer metadata source required")
    if "context" in value:
        context = value["context"]
        if (not isinstance(context, dict) or set(context) != CONTEXT_FIELDS
                or type(context["active"]) is not bool
                or any(type(context[k]) is not int for k in ("session_id", "shell_hwnd", "desktop_hwnd"))
                or any(not text_shape(context[k]) for k in (
                    "input_desktop", "station", "thread_desktop", "windows_directory"))):
            raise RuntimeError("Structural desktop context required")
    if "observer_identity" in value and not identity_shape(value["observer_identity"]):
        raise RuntimeError("Structural observer identity required")
    if "native_enumeration" in value:
        enum = value["native_enumeration"]
        if (not isinstance(enum, dict) or set(enum) != {"complete", "error_kind", "os_error"}
                or type(enum["complete"]) is not bool or type(enum["os_error"]) is not int
                or enum["error_kind"] is not None and (
                    not isinstance(enum["error_kind"], str)
                    or not re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,63}", enum["error_kind"]))):
            raise RuntimeError("Sanitized enumeration result required")
    if "security_counts" in value and (not isinstance(value["security_counts"], dict)
                                      or set(value["security_counts"]) - {
                                          "consent", "smartscreen", "SecurityHealthHost", "LogonUI"}
                                      or any(type(x) is not int or x < 0
                                             for x in value["security_counts"].values())):
        raise RuntimeError("Fixed numeric security telemetry required")
    if "observer_runtime" in value:
        runtime = value["observer_runtime"]
        if (not isinstance(runtime, dict) or set(runtime) != {"edition", "version", "addtype_mode"}
                or runtime["edition"] not in {"Core", "other"}
                or not isinstance(runtime["version"], str)
                or not re.fullmatch(r"\d{1,4}(?:\.\d{1,8}){2,3}", runtime["version"])
                or runtime["addtype_mode"] not in {"not-invoked", "in-process-Roslyn"}):
            raise RuntimeError("Fixed observer runtime evidence required")
    for row in [value, *value["processes"], *(w.get("uia", {}) for w in value["windows"])]:
        if "error" in row and not error_shape(row["error"]):
            raise RuntimeError("Sanitized numeric error required")
    if value["complete"] and (value["stage"] != "finished" or any(
            value.get(k) is not True for k in (
                "windows_stable", "processes_stable", "context_stable", "desktop_handle_closed"))
            or "context" not in value or "observer_identity" not in value
            or value.get("native_enumeration", {}).get("complete") is not True):
        raise RuntimeError("Complete inventory needs stable finished evidence")
    return value


def run_owned(command, receipt: Path, cwd: Path) -> dict:
    """Only the direct Popen-owned PowerShell handle is killed on the 30s limit."""
    lifecycle = {"timeout_seconds": TIMEOUT, "timed_out": False, "worker_reaped": False,
                 "shell": False, "worker_command_sha256": hashlib.sha256(
                     json.dumps(command).encode()).hexdigest()}
    allowed = {"path", "systemroot", "windir", "pathext", "temp", "tmp", "userprofile",
               "appdata", "localappdata", "comspec", "programfiles", "programfiles(x86)",
               "programw6432"}
    env = {k: v for k, v in os.environ.items() if k.casefold() in allowed}
    env.update(POWERSHELL_TELEMETRY_OPTOUT="1", POWERSHELL_UPDATECHECK="Off")
    with tempfile.TemporaryFile() as outgoing, tempfile.TemporaryFile() as errors:
        child = subprocess.Popen(command, cwd=cwd, env=env, shell=False,
                                 stdin=subprocess.DEVNULL, stdout=outgoing, stderr=errors)
        lifecycle["worker_pid"] = child.pid
        try:
            try:
                lifecycle["exit_code"] = child.wait(timeout=TIMEOUT)
            except subprocess.TimeoutExpired:
                lifecycle["timed_out"] = True
        finally:
            if child.poll() is None:
                child.kill()
            lifecycle["exit_code"] = child.wait(timeout=5)
            lifecycle["worker_reaped"] = True
        outgoing.seek(0, 2)
        errors.seek(0, 2)
        lifecycle.update(stdout_bytes=outgoing.tell(), stderr_bytes=errors.tell())
    # Worker checkpoints preserve native facts even if a UIA provider hangs.
    try:
        report = read_receipt(receipt)
    except (OSError, ValueError, RuntimeError):
        report = {"schema": SCHEMA, "complete": False, "stage": "receipt-unavailable"}
    report["observer_lifecycle"] = lifecycle
    if lifecycle["timed_out"] or lifecycle["exit_code"] or max(
            lifecycle["stdout_bytes"], lifecycle["stderr_bytes"]) > LIMIT:
        report["complete"] = False
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--source-tree", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--powershell-executable", type=Path, required=True)
    args = parser.parse_args()
    source = {"commit": args.source_commit, "tree": args.source_tree}
    cloud_dev.check_python()
    cloud_dev.check_source(**source)
    if (os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_OS") != "Windows"
            or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"):
        raise RuntimeError("One native hosted inventory boundary required")
    shell = ctypes.WinDLL("shell32", winmode=0x800)
    shell.SHGetKnownFolderPath.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                         ctypes.POINTER(ctypes.c_void_p)]
    shell.SHGetKnownFolderPath.restype = ctypes.c_int32
    folder = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(
        "905e63b6-c1bf-494e-b29c-65b732d3d21a").bytes_le)  # FOLDERID_ProgramFiles.
    pointer = ctypes.c_void_p()
    status = shell.SHGetKnownFolderPath(ctypes.byref(folder), 0, None, ctypes.byref(pointer))
    memory = ctypes.WinDLL("ole32", winmode=0x800)
    memory.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    memory.CoTaskMemFree.restype = None
    try:
        if status != 0 or not pointer.value:
            raise RuntimeError("Actual ProgramFiles directory required")
        executable = Path(ctypes.wstring_at(pointer)) / "PowerShell/7/pwsh.exe"
    finally:
        if pointer.value:
            memory.CoTaskMemFree(pointer)
    if (str(args.powershell_executable).casefold() != str(executable).casefold()
            or not executable.is_file() or any(p.is_symlink() or p.is_junction()
                                       for p in (*executable.parents, executable))):
        raise RuntimeError("Existing native ProgramFiles PowerShell7 required")
    output = cloud_dev.fresh_output(str(args.output))
    receipt = output / "worker.json"
    command = [str(executable), "-NoLogo", "-NoProfile", "-NonInteractive", "-File",
               str(SCRIPT), "-Receipt", str(receipt)]
    expected_hash = hashlib.sha256(executable.read_bytes()).hexdigest()
    report = run_owned(command, receipt, cloud_dev.ROOT)
    report.update(source=source, read_only=True, classified_safe_windows=False,
                  installed_or_product_executed=False, release_qualified=False)
    observer = report.get("observer_identity", {})
    report["worker_identity_matches"] = (observer.get("pid") == report["observer_lifecycle"]["worker_pid"]
                                         and observer.get("path", "").casefold() == str(executable).casefold()
                                         and observer.get("sha256") == expected_hash
                                         and hashlib.sha256(executable.read_bytes()).hexdigest() == expected_hash)
    if not report["worker_identity_matches"]:
        report["complete"] = False
    try:
        cloud_dev.check_source(**source)
        report["source_verified_after"] = True
    except (OSError, RuntimeError):
        report["source_verified_after"] = False
        report["complete"] = False
    (output / "receipt.json").write_text(json.dumps(report, ensure_ascii=True, indent=2) + "\n")
    print(json.dumps({"output": str(output / "receipt.json"), "complete": report.get("complete") is True,
                      "native_inventory_only": True, "release_qualified": False}))
    return 0 if report.get("complete") is True else 1


if __name__ == "__main__":
    sys.exit(main())
