"""One frozen signed EXE/Velopack acceptance; preparation is read-only by default."""

from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path, PurePosixPath

try:
    from scripts import cloud_dev, release_226_canary
except ImportError:
    import cloud_dev
    import release_226_canary

SCHEMA = "costflow.hosted_windows_freeze.v1"
SIGNER = "91BBE2E6D18AB05DBF80BC02DDE18C358D58E896"
ROLES = {"baseline_setup", "baseline_full", "candidate_setup", "candidate_full", "feed",
         "signed_build", "source_archive", "baseline_updater"}
USERNAME = "synthetic_cloud_acceptance"
SETTINGS = {"cloud.remember": "1", "cloud.user_id": "synthetic-user", "cloud.username": USERNAME,
            "cloud.user_email": "synthetic@example.invalid", "cloud.remember_pw": "0",
            "cloud.password_enc": "", "ui.language": "zh"}
CONFIRMATION = "RUN ONE FROZEN COSTFLOW HOSTED WINDOWS ACCEPTANCE"


def digest(path: Path) -> str:
    return release_226_canary._sha256(path)


def bound_file(root: Path, row: dict) -> Path:
    if (not isinstance(row, dict) or set(row) != {"name", "bytes", "sha256"}
            or not isinstance(row["name"], str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", row["name"]) is None
            or ".." in row["name"] or type(row["bytes"]) is not int or row["bytes"] <= 0
            or not isinstance(row["sha256"], str)
            or re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) is None):
        raise RuntimeError("Invalid immutable asset descriptor")
    path = root / row["name"]
    if (path.is_symlink() or not path.is_file() or path.stat().st_size != row["bytes"]
            or digest(path) != row["sha256"]):
        raise RuntimeError("Frozen asset unavailable or changed")
    return path


def validate_freeze(path: Path, expected_sha: str) -> dict:
    """No downloads, execution, trust changes or writes; repeat immediately before apply."""
    if path.is_symlink() or re.fullmatch(r"[0-9a-f]{64}", expected_sha or "") is None:
        raise RuntimeError("Exact frozen manifest SHA-256 required")
    if not path.is_file() or path.stat().st_size > 64 * 1024 or digest(path) != expected_sha:
        raise RuntimeError("Freeze manifest unavailable or changed")
    value = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(value, dict) or value.get("schema") != SCHEMA or value.get("ready") is not True
            or value.get("package_type") != "velopack-exe"
            or value.get("baseline_version") != "2.4.5" or value.get("candidate_version") != "2.4.6"
            or value.get("signer_thumbprint") != SIGNER
            or value.get("trust") != "existing-native-trusted-chain-no-import"
            or value.get("winapp_version") != "v0.7.0"
            or value.get("recovery") != "old-version-reinstall-fresh-root"
            or value.get("network") != "loopback-feed-no-authentication"
            or not isinstance(value.get("assets"), dict) or set(value["assets"]) != ROLES):
        raise RuntimeError("Frozen prerequisites incomplete; no Windows execution permitted")
    source = value.get("source", {})
    if not isinstance(source, dict) or set(source) != {"commit", "tree"} or any(
            not isinstance(source[key], str) or re.fullmatch(r"[0-9a-f]{40}", source[key]) is None for key in source):
        raise RuntimeError("Frozen source commit/tree invalid")
    selectors = value.get("uia", {})
    if not isinstance(selectors, dict) or set(selectors) != {"username", "update"} or any(
            not isinstance(item, str) or not item.strip() or len(item) > 100
            or any(ord(char) < 32 for char in item) for item in selectors.values()):
        raise RuntimeError("Reviewed UIA selectors required")
    files = {role: bound_file(path.parent, row) for role, row in value["assets"].items()}
    if len({file.name for file in files.values()}) != len(files):
        raise RuntimeError("Frozen asset roles overlap")
    for role, expected_size, expected_hash in (
        ("baseline_setup", release_226_canary.BASELINE_SETUP_BYTES, release_226_canary.BASELINE_SETUP_SHA256),
        ("baseline_full", release_226_canary.BASELINE_FULL_BYTES, release_226_canary.BASELINE_FULL_SHA256),
    ):
        row = value["assets"][role]
        if row["bytes"] != expected_size or row["sha256"] != expected_hash:
            raise RuntimeError("Known baseline identity differs")
    if any(files[role].suffix.lower() != ".exe" for role in ("baseline_setup", "candidate_setup")):
        raise RuntimeError("Expected Velopack Setup EXE; MSI/Inno bootstrap unsupported here")
    if any(files[role].suffix.lower() != ".nupkg" for role in ("baseline_full", "candidate_full")):
        raise RuntimeError("Expected frozen full nupkg")
    signed = json.loads(files["signed_build"].read_text(encoding="utf-8-sig"))
    if (not isinstance(signed, dict) or not isinstance(signed.get("binding"), dict)
            or not isinstance(signed.get("assets"), list)
            or any(not isinstance(row, dict) for row in signed["assets"])
            or signed.get("schema") != "costflow.product_recovery_signed_build.v1"
            or signed.get("ready") is not True or signed.get("release_version") != "2.4.6"
            or signed.get("signer_thumbprint") != SIGNER or signed.get("remote_writes") is not False
            or signed.get("pfx_used") is not False
            or any(signed.get("binding", {}).get(key) != source[key] for key in source)
            or signed.get("binding", {}).get("source_archive_sha256") != value["assets"]["source_archive"]["sha256"]):
        raise RuntimeError("Signed product source/provenance mismatch")
    for role, label in (("candidate_setup", "setup"), ("candidate_full", "full_nupkg"), ("feed", "feed")):
        rows = [row for row in signed.get("assets", []) if row.get("label") == label]
        if len(rows) != 1 or any(rows[0].get(key) != value["assets"][role][key] for key in ("bytes", "sha256")):
            raise RuntimeError("Signed asset set does not match freeze")
    feed = json.loads(files["feed"].read_text(encoding="utf-8"))
    if not isinstance(feed, dict) or not isinstance(feed.get("Assets"), list):
        raise RuntimeError("Frozen feed metadata invalid")
    rows = [row for row in feed.get("Assets", []) if isinstance(row, dict)
            and row.get("Version") == "2.4.6" and row.get("Type") == "Full"]
    if len(rows) != 1 or any(rows[0].get(key) != expected for key, expected in {
            "PackageId": "CostFlow", "Version": "2.4.6", "Type": "Full",
            "FileName": files["candidate_full"].name, "Size": value["assets"]["candidate_full"]["bytes"],
            "SHA256": value["assets"]["candidate_full"]["sha256"],
    }.items()):
        raise RuntimeError("Frozen feed lacks one exact candidate full package")
    images = {role: release_226_canary._package_executable({"path": str(files[role]),
                "sha256": value["assets"][role]["sha256"]}) for role in ("baseline_full", "candidate_full")}
    return {"freeze": value, "files": files, "images": images, "freeze_sha256": expected_sha,
            "local_feed": {"Assets": rows}}


def extract_app(package: Path, destination: Path) -> Path:
    """Extract only lib/app with bounded expansion; never follow package paths/symlinks."""
    with zipfile.ZipFile(package) as archive:
        seen = set()
        size = 0
        entries = []
        for entry in archive.infolist():
            if not entry.filename.startswith("lib/app/") or entry.is_dir():
                continue
            name = PurePosixPath(entry.filename.removeprefix("lib/app/"))
            if (name.is_absolute() or ".." in name.parts or "\\" in entry.filename
                    or ":" in entry.filename or not name.parts
                    or (entry.external_attr >> 16) & 0o170000 == 0o120000):
                raise RuntimeError("Unsafe frozen package path")
            key = str(name).casefold()
            if key in seen:
                raise RuntimeError("Ambiguous frozen package path")
            seen.add(key)
            size += entry.file_size
            if size > 1024 * 1024 * 1024:
                raise RuntimeError("Frozen package expansion exceeds 1GiB")
            entries.append((entry, name))
        destination.mkdir(parents=True, exist_ok=False)
        for entry, name in entries:
            target = destination.joinpath(*name.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as stream, target.open("xb") as output:
                while chunk := stream.read(1024 * 1024):
                    output.write(chunk)
    executable = destination / "CostFlow.exe"
    if not executable.is_file():
        raise RuntimeError("Package executable missing")
    return executable


def command(*args: str, timeout: int = 60, env: dict | None = None) -> str:
    result = subprocess.run(args, check=True, capture_output=True, text=True, encoding="utf-8",
                            timeout=timeout, env=env, cwd=cloud_dev.ROOT)
    if len(result.stdout.encode()) > 256 * 1024:
        raise RuntimeError("Command evidence too large")
    return result.stdout


def signature(path: Path, expected_signer: str | None = SIGNER) -> dict:
    # Paths pass as environment data, never interpolated PowerShell code.
    code = "$s=Get-AuthenticodeSignature -LiteralPath $env:COSTFLOW_VERIFY_FILE; @{status=[string]$s.Status; signer=$s.SignerCertificate.Thumbprint}|ConvertTo-Json -Compress"
    result = json.loads(command("pwsh", "-NoProfile", "-Command", code,
                                env={**os.environ, "COSTFLOW_VERIFY_FILE": str(path)}))
    if (not isinstance(result, dict) or result.get("status") != "Valid"
            or not isinstance(result.get("signer"), str)
            or re.fullmatch(r"[0-9A-F]{40}", result["signer"]) is None
            or (expected_signer is not None and result["signer"] != expected_signer)):
        raise RuntimeError("Native Authenticode/chain/signer invalid; no certificate import permitted")
    return result


def native_close(process) -> None:
    """Close owned native windows; forced termination belongs to failure cleanup only."""
    import ctypes
    from ctypes import wintypes

    ctypes.windll.user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    ctypes.windll.user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    ctypes.windll.user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    ctypes.windll.user32.PostMessageW.restype = wintypes.BOOL
    windows = uia("inspect", process.pid)["windows"]
    closed = 0
    for window in windows:
        hwnd = int(str(window.get("hwnd", 0)), 0)
        owner = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if hwnd and owner.value == process.pid:
            if not ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0):
                raise RuntimeError("Native close failed")
            closed += 1
    if not closed:
        raise RuntimeError("No owned window to close")
    process.wait(timeout=30)


def profile(root: Path, *, seed: bool = False) -> dict:
    from costflow.services.business_api_read_cache import BusinessApiReadCache, ReadCacheKey

    database = root / "costflow.db"
    cache = BusinessApiReadCache(root / "state/business_api_read_cache.sqlite")
    key = ReadCacheKey(account_id="synthetic-user", org_id="synthetic-org", read_model="synthetic-acceptance")
    envelope = {"revision": "synthetic-revision-1", "rows": [{"id": 1, "value": "preserve"}]}
    if seed:
        from costflow.db import SettingsDAO, open_db

        db = open_db(str(database), device_settings_only=True)
        settings = SettingsDAO(db)
        for name, value in SETTINGS.items():
            settings.set(name, value)
        db.close()
        cache.put(key, envelope, revision="synthetic-revision-1")
    with sqlite3.connect(database) as connection:
        if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise RuntimeError("Synthetic profile SQLite integrity failed")
        actual = {name: connection.execute("SELECT value FROM settings WHERE key=?", (name,)).fetchone()
                  for name in SETTINGS}
    if actual != {name: (value,) for name, value in SETTINGS.items()}:
        raise RuntimeError("Synthetic profile settings changed")
    entry = cache.get(key)
    if entry is None or entry.envelope != envelope or entry.revision != "synthetic-revision-1":
        raise RuntimeError("Synthetic encrypted read cache lost or undecryptable")
    return {"settings_preserved": True, "cache_envelope_preserved": True, "same_user_dpapi": True,
            "sqlite_integrity": "ok", "cache_canonical_hash": entry.canonical_hash}


def uia(verb: str, target: int, *arguments: str) -> dict:
    result = json.loads(command("winapp", "ui", verb, *arguments, "-a", str(target), "--json"))
    if not isinstance(result, dict):
        raise RuntimeError("Native UIA result envelope invalid")
    if verb == "inspect" and not result.get("windows"):
        raise RuntimeError("No real UIA window")
    if verb == "search" and (result.get("matchCount") != 1 or result.get("hasMore")):
        raise RuntimeError("UIA control missing or ambiguous")
    if verb == "wait-for" and (result.get("found") is not True or result.get("timedOut")):
        raise RuntimeError("UIA terminal not observed")
    if verb == "get-property":
        element = result.get("element", {})
        if (not isinstance(element, dict) or element.get("isOffscreen") is not False
                or not isinstance(element.get("width"), (int, float)) or element["width"] <= 0
                or not isinstance(element.get("height"), (int, float)) or element["height"] <= 0):
            raise RuntimeError("Native UIA control is not visibly rendered")
    return result


def execute(context: dict, output: str, confirmation: str) -> dict:
    """One fresh hosted VM; no signing/build, trust imports, external feed or auth."""
    if (confirmation != CONFIRMATION or os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_OS") != "Windows" or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"
            or os.environ.get("QT_QPA_PLATFORM", "").lower() in {"offscreen", "minimal"}):
        raise RuntimeError("Exact one-attempt native hosted execution boundary required")
    import psutil

    frozen = context["freeze"]
    cloud_dev.check_source(**frozen["source"])
    if any((process.info["name"] or "").casefold() == "costflow.exe" for process in psutil.process_iter(["name"])):
        raise RuntimeError("Pre-existing CostFlow process; fresh VM required")
    data = Path(os.environ["APPDATA"]) / "CostFlow"
    if data.exists():
        raise RuntimeError("Pre-existing CostFlow profile; no user data may be accessed")
    root = cloud_dev.fresh_output(output)
    evidence = root / "evidence"
    evidence.mkdir()
    result = {"schema": "costflow.hosted_windows_acceptance.v1", "freeze_sha256": context["freeze_sha256"],
              "source": frozen["source"], "passed": False, "steps": {}, "failure": None,
              "scope": "signed-login-UIA-local-shipping-upgrade-synthetic-profile",
              "true_rollback": "unverified", "authenticated_business_gui": "unverified",
              "consumer_windows_uac": "unverified", "release_qualified": False,
              "runner": "windows-2025", "run_attempt": 1, "retention_days": 1}
    active_step = "signatures"
    server = None
    tracked = {}

    def track(process) -> None:
        path = Path(process.exe()).resolve()
        if root not in path.parents:
            raise RuntimeError("Process outside task-owned root")
        tracked[process.pid] = {"created": process.create_time(), "path": path}
    try:
        files = context["files"]
        candidate = extract_app(files["candidate_full"], root / "portable")
        baseline = root / "baseline-image.exe"
        with zipfile.ZipFile(files["baseline_full"]) as archive:
            baseline.write_bytes(archive.read("lib/app/CostFlow.exe"))
        result["steps"][active_step] = {role: signature(path) for role, path in {
            "baseline_setup": files["baseline_setup"], "candidate_setup": files["candidate_setup"],
            "baseline_image": baseline, "candidate_image": candidate}.items()}
        result["steps"][active_step]["baseline_updater"] = signature(files["baseline_updater"], None)
        active_step = "native_self_test"
        child_env = {**os.environ, "COSTFLOW_MANIFEST_URL": "http://127.0.0.1:9/manifest.json"}
        child_env.pop("QT_QPA_PLATFORM", None)
        self_test = root / "self-test.txt"
        command(str(candidate), "--self-test", str(self_test), timeout=120, env=child_env)
        lines = self_test.read_text(encoding="utf-8").splitlines()
        if not lines or lines[-1] != "SELFTEST_OK" or "SELFTEST_FAILED" in lines:
            raise RuntimeError("Frozen native self-test failed")
        result["steps"][active_step] = {"passed": True, "sha256": digest(self_test)}
        active_step = "synthetic_profile"
        data.mkdir(exist_ok=False)
        initial = profile(data, seed=True)
        result["steps"][active_step] = initial
        # A flat private HTTP handler serves only two frozen, verified local files.
        local_feed = json.dumps(context["local_feed"]).encode()
        result["local_feed_sha256"] = hashlib.sha256(local_feed).hexdigest()
        package_route = "/velopack/" + files["candidate_full"].name

        class Feed(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                if self.path == "/velopack/releases.win.json":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(local_feed)))
                    self.end_headers()
                    self.wfile.write(local_feed)
                    return
                if self.path != package_route:
                    self.send_error(404)
                    return
                path = bound_file(files["candidate_full"].parent, frozen["assets"]["candidate_full"])
                self.send_response(200)
                self.send_header("Content-Length", str(path.stat().st_size))
                self.end_headers()
                with path.open("rb") as stream:
                    while chunk := stream.read(1024 * 1024):
                        self.wfile.write(chunk)

            def log_message(self, *_args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Feed)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        child_env["COSTFLOW_MANIFEST_URL"] = f"http://127.0.0.1:{server.server_port}/manifest.json"

        def installed(install: Path, role: str, version: str) -> Path:
            exe = install / "current/CostFlow.exe"
            expected = context["images"][role]
            if not exe.is_file() or exe.stat().st_size != expected["bytes"] or digest(exe) != expected["sha256"]:
                raise RuntimeError("Installed executable identity mismatch")
            import xml.etree.ElementTree as ET

            if ET.parse(install / "current/sq.version").findtext(".//version") != version:
                raise RuntimeError("Installed Velopack version mismatch")
            signature(exe)
            return exe

        def native_process(exe: Path, *, launch: bool) -> psutil.Process:
            if launch:
                child = subprocess.Popen([str(exe)], env=child_env, cwd=exe.parent)
                track(psutil.Process(child.pid))
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                matches = []
                for process in psutil.process_iter(["name", "exe"]):
                    if ((process.info["name"] or "").casefold() == "costflow.exe" and process.info["exe"]
                            and Path(process.info["exe"]).resolve() == exe.resolve()):
                        matches.append(process)
                native = []
                for match in matches:
                    track(match)
                    try:
                        uia("inspect", match.pid)
                        uia("search", match.pid, frozen["uia"]["username"], "--type", "Edit")
                        native.append(match)
                    except (RuntimeError, subprocess.CalledProcessError, psutil.NoSuchProcess):
                        continue
                if len(native) == 1:
                    return native[0]
                time.sleep(0.25)
            raise RuntimeError("Unique exact installed process did not launch")

        def witness(process: psutil.Process) -> dict:
            uia("wait-for", process.pid, frozen["uia"]["username"], "--value", USERNAME, "--timeout", "30000")
            tree = uia("inspect", process.pid)
            if not any(window.get("hwnd") for window in tree["windows"]):
                raise RuntimeError("Native UIA window handle missing")
            control = uia("get-property", process.pid, frozen["uia"]["username"])["element"]
            if control.get("type") != "Edit":
                raise RuntimeError("Native username control type invalid")
            return {"pid": process.pid, "installed_image_sha256": digest(Path(process.exe())),
                    "native_window_observed": True, "username_prefill_observed": True,
                    "control": {key: control[key] for key in ("type", "isOffscreen", "width", "height")},
                    "profile": profile(data)}

        active_step = "baseline_install"
        install = root / "install"
        command(str(files["baseline_setup"]), "--silent", "--installto", str(install),
                "--log", str(root / "setup.log"), timeout=180, env=child_env)
        exe = installed(install, "baseline_full", "2.4.5")
        if digest(install / "Update.exe") != frozen["assets"]["baseline_updater"]["sha256"]:
            raise RuntimeError("Installed updater differs from frozen native updater")
        signature(install / "Update.exe", None)
        process = native_process(exe, launch=True)
        result["steps"][active_step] = witness(process)
        active_step = "shipping_upgrade"
        # The installed signed client owns download/apply/restart; no manual package copy or Update.exe apply.
        uia("wait-for", process.pid, frozen["uia"]["update"], "--timeout", "30000")
        uia("search", process.pid, frozen["uia"]["update"], "--type", "Button")
        button = uia("get-property", process.pid, frozen["uia"]["update"])["element"]
        if button.get("type") != "Button":
            raise RuntimeError("Native update control type invalid")
        uia("invoke", process.pid, frozen["uia"]["update"])
        updater_pid = None
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            for update in psutil.process_iter(["name", "exe", "ppid", "cmdline"]):
                row = update.info
                args = row["cmdline"] or []
                if ((row["name"] or "").casefold() == "update.exe" and row["ppid"] == process.pid
                        and row["exe"] and Path(row["exe"]).resolve() == (install / "Update.exe").resolve()
                        and "apply" in args and "--waitPid" in args
                        and args[args.index("--waitPid") + 1:args.index("--waitPid") + 2] == [str(process.pid)]):
                    updater_pid = update.pid
                    track(update)
            if not process.is_running():
                break
            time.sleep(0.1)
        process.wait(timeout=1)
        if updater_pid is None:
            raise RuntimeError("Exact shipping updater child process not observed")
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            try:
                if digest(exe) == context["images"]["candidate_full"]["sha256"]:
                    break
            except FileNotFoundError:
                pass
            time.sleep(0.25)
        exe = installed(install, "candidate_full", "2.4.6")
        updated = native_process(exe, launch=False)
        candidate_parent = updated.ppid()
        ancestry = [updated.pid]
        parent_pid = candidate_parent
        for _ in range(4):
            ancestry.append(parent_pid)
            if parent_pid == updater_pid:
                break
            try:
                parent_pid = psutil.Process(parent_pid).ppid()
            except psutil.NoSuchProcess:
                break
        if updater_pid not in ancestry:
            raise RuntimeError("Shipping updater restart provenance missing")
        update_log = (data / "update.log").read_text(encoding="utf-8")
        if (f"pid={process.pid}" not in update_log or f"vp_spawn_apply Popen waitPid={process.pid}" not in update_log):
            raise RuntimeError("Shipping update/apply log witness missing")
        result["steps"][active_step] = {**witness(updated), "baseline_pid": process.pid,
                                       "candidate_parent_pid": candidate_parent, "restart_ancestry": ancestry,
                                       "update_log_sha256": digest(data / "update.log")}
        native_close(updated)
        active_step = "second_launch"
        second = native_process(exe, launch=True)
        result["steps"][active_step] = witness(second)
        native_close(second)
        active_step = "old_version_reinstall"
        recovery_root = root / "reinstalled-old"
        command(str(files["baseline_setup"]), "--silent", "--installto", str(recovery_root),
                "--log", str(root / "reinstall.log"), timeout=180, env=child_env)
        recovered_exe = installed(recovery_root, "baseline_full", "2.4.5")
        # No claim that in-place updater downgrade or cloud/database rollback was performed.
        recovered = native_process(recovered_exe, launch=True)
        result["steps"][active_step] = {**witness(recovered), "kind": "fresh-root-old-version-reinstall"}
        native_close(recovered)
        result["passed"] = True
    except Exception as exc:
        # Error type/step only: native stderr/tree/logs may contain unreviewed runtime details.
        result["failure"] = {"step": active_step, "type": type(exc).__name__}
    finally:
        if server:
            server.shutdown()
            server.server_close()
        result["cleanup"] = []
        for pid, identity in tracked.items():
            try:
                process = psutil.Process(pid)
                if process.create_time() != identity["created"]:
                    continue
                if Path(process.exe()).resolve() != identity["path"]:
                    raise RuntimeError("Owned process identity changed")
                try:
                    process.wait(timeout=5)
                except psutil.TimeoutExpired:
                    result["passed"] = False
                    if result["failure"] is None:
                        result["failure"] = {"step": "cleanup", "type": "OwnedProcessStillRunning"}
                    process.terminate()
                    process.wait(timeout=10)
                    result["cleanup"].append({"pid": pid, "forced_after_failure": True})
            except psutil.NoSuchProcess:
                pass
            except (psutil.AccessDenied, psutil.TimeoutExpired, RuntimeError):
                result["passed"] = False
                if result["failure"] is None:
                    result["failure"] = {"step": "cleanup", "type": "OwnedProcessCleanupFailed"}
                result["cleanup"].append({"pid": pid, "verified_closed": False})
        try:
            cloud_dev.check_source(**frozen["source"])
        except RuntimeError:
            result["passed"] = False
            result["source_drift"] = True
            if result["failure"] is None:
                result["failure"] = {"step": "source_readback", "type": "SourceDrift"}
        encoded = (json.dumps(result, indent=2) + "\n").encode()
        if len(encoded) > cloud_dev.UNSIGNED_RAW_LIMIT:
            raise RuntimeError("Acceptance evidence exceeds bounded raw limit")
        (evidence / "receipt.json").write_bytes(encoded)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze", type=Path, required=True)
    parser.add_argument("--freeze-sha256", required=True)
    parser.add_argument("--output")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm", default="")
    args = parser.parse_args()
    cloud_dev.check_python()
    cloud_dev.check_locks()
    context = validate_freeze(args.freeze, args.freeze_sha256)
    cloud_dev.check_source(**context["freeze"]["source"])
    if not args.apply:
        print(json.dumps({"prepared": True, "executed": False, "freeze_sha256": context["freeze_sha256"],
                          "source": context["freeze"]["source"], "true_rollback": "unverified"}))
        return 0
    if not args.output:
        raise RuntimeError("New external task output required")
    result = execute(context, args.output, args.confirm)
    print(json.dumps(result))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"Acceptance blocked: {type(exc).__name__}", file=sys.stderr)
        raise SystemExit(2) from None
