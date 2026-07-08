"""Read-only local preflight for the Phase 9 cloud cutover workflow.

This script never prints secret values. It validates that the out-of-repo
secret env file exists, required keys are populated, local packaging/deployment
tools are available, and sensitive local files (SSH key / signing PFX) exist.
Optional probes can test SSH reachability once the user has filled the env.
"""

from __future__ import annotations

import argparse
import glob
import json
import shutil
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from build_full_setup import find_iscc, find_signtool
from phase9_prepare_env import (
    DEFAULT_ENV_PATH,
    DISCOVER_OR_PROVIDE_KEYS,
    _discover_vm_candidates,
    _parse_env,
)

REQUIRED_LOCAL_COMMANDS = (
    "python",
    "ssh",
    "scp",
    "dotnet",
    "coscmd",
    "tar",
)

REMOTE_FALLBACK_COMMANDS = (
    "docker",
    "pg_dump",
    "pg_restore",
)

COMMAND_CANDIDATES = {
    "coscmd": [
        str(Path.home() / "AppData" / "Local" / "Python" / "pythoncore-3.14-64" / "Scripts" / "coscmd.exe"),
        str(Path.home() / "AppData" / "Roaming" / "Python" / "Python314" / "Scripts" / "coscmd.exe"),
    ],
    "pg_dump": [
        r"C:\Program Files\PostgreSQL\*\bin\pg_dump.exe",
        r"C:\Program Files (x86)\PostgreSQL\*\bin\pg_dump.exe",
    ],
    "pg_restore": [
        r"C:\Program Files\PostgreSQL\*\bin\pg_restore.exe",
        r"C:\Program Files (x86)\PostgreSQL\*\bin\pg_restore.exe",
    ],
}

FILE_KEYS = {
    "PHASE9_SSH_KEY_PATH": "SSH private key",
    "PHASE9_SIGNING_PFX_PATH": "code-signing PFX",
}


@dataclass
class CheckResult:
    name: str
    status: str
    detail: str
    blocking: bool = False


def _result(name: str, status: str, detail: str, *, blocking: bool = False) -> CheckResult:
    return CheckResult(name=name, status=status, detail=detail, blocking=blocking)


def _check_command(name: str) -> CheckResult:
    resolved = shutil.which(name)
    if not resolved:
        for candidate in COMMAND_CANDIDATES.get(name, ()):
            hits = sorted(glob.glob(candidate), reverse=True)
            if hits:
                resolved = hits[0]
                break
    return _result(
        f"command:{name}",
        "pass" if resolved else "fail",
        (
            "available on PATH"
            if shutil.which(name)
            else "available via common install path"
            if resolved
            else "not found on PATH"
        ),
        blocking=resolved is None,
    )


def _check_remote_fallback_command(name: str) -> CheckResult:
    check = _check_command(name)
    if check.status == "pass":
        return check
    return _result(
        f"command:{name}",
        "warn",
        "not found locally; current Phase 9 scripts can use remote server tooling instead",
        blocking=False,
    )


def _check_special_tools() -> list[CheckResult]:
    results = [
        _result(
            "tool:iscc",
            "pass" if find_iscc() else "fail",
            "Inno Setup compiler found" if find_iscc() else "Inno Setup compiler not found",
            blocking=find_iscc() is None,
        ),
        _result(
            "tool:signtool",
            "pass" if find_signtool() else "fail",
            "signtool found" if find_signtool() else "signtool not found",
            blocking=find_signtool() is None,
        ),
    ]
    return results


def _check_required_env(values: dict[str, str]) -> CheckResult:
    missing = [key for key in DISCOVER_OR_PROVIDE_KEYS if not values.get(key)]
    if not missing:
        return _result("env:required_keys", "pass", "all required/discoverable fields are filled")
    return _result(
        "env:required_keys",
        "fail",
        "missing fields: " + ", ".join(missing),
        blocking=True,
    )


def _check_file_key(values: dict[str, str], key: str, label: str) -> CheckResult:
    value = (values.get(key) or "").strip()
    if not value:
        return _result(f"file:{key}", "fail", f"{label} path is missing", blocking=True)
    path = Path(value).expanduser()
    if path.is_file():
        return _result(f"file:{key}", "pass", f"{label} exists")
    return _result(f"file:{key}", "fail", f"{label} not found", blocking=True)


def _check_vm_reference(values: dict[str, str]) -> CheckResult:
    value = (values.get("PHASE9_VM_NAME_OR_PATH") or "").strip()
    if not value:
        candidates = _discover_vm_candidates()
        if candidates:
            return _result(
                "vm:reference",
                "fail",
                "VM reference is missing; discovered candidates: " + ", ".join(candidates[:3]),
                blocking=True,
            )
        return _result(
            "vm:reference",
            "fail",
            "VM reference is missing; no local VM candidates were auto-discovered",
            blocking=True,
        )
    if any(sep in value for sep in ("/", "\\", ":")):
        return _result(
            "vm:reference",
            "pass" if Path(value).exists() else "fail",
            "VM path exists" if Path(value).exists() else "VM path not found",
            blocking=not Path(value).exists(),
        )
    return _result("vm:reference", "pass", "VM identifier provided")


def _probe_ssh(values: dict[str, str]) -> CheckResult:
    host = (values.get("PHASE9_SSH_HOST") or "").strip()
    user = (values.get("PHASE9_SSH_USER") or "").strip()
    key_path = (values.get("PHASE9_SSH_KEY_PATH") or "").strip()
    port = (values.get("PHASE9_SSH_PORT") or "22").strip() or "22"
    if not host or not user or not key_path:
        return _result(
            "probe:ssh",
            "skip",
            "SSH probe skipped because host/user/key path is incomplete",
        )
    if not Path(key_path).expanduser().is_file():
        return _result("probe:ssh", "fail", "SSH key file is missing", blocking=True)
    cmd = [
        "ssh",
        "-i",
        str(Path(key_path).expanduser()),
        "-p",
        port,
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "ConnectTimeout=8",
        f"{user}@{host}",
        "exit",
    ]
    try:
        completed = subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.TimeoutExpired:
        return _result("probe:ssh", "fail", "SSH probe timed out", blocking=True)
    if completed.returncode == 0:
        return _result("probe:ssh", "pass", "SSH login probe succeeded")
    detail = (completed.stderr or completed.stdout or "").strip().splitlines()
    message = detail[-1] if detail else f"ssh exited with {completed.returncode}"
    return _result("probe:ssh", "fail", f"SSH probe failed: {message}", blocking=True)


def build_report(env_path: Path, *, probe_ssh: bool = False) -> dict[str, Any]:
    values = _parse_env(env_path)
    checks: list[CheckResult] = []
    checks.append(
        _result(
            "env:file",
            "pass" if env_path.exists() else "fail",
            "env file exists" if env_path.exists() else "env file is missing",
            blocking=not env_path.exists(),
        )
    )
    checks.append(_check_required_env(values))
    for key, label in FILE_KEYS.items():
        checks.append(_check_file_key(values, key, label))
    checks.append(_check_vm_reference(values))
    checks.extend(_check_command(name) for name in REQUIRED_LOCAL_COMMANDS)
    checks.extend(_check_remote_fallback_command(name) for name in REMOTE_FALLBACK_COMMANDS)
    checks.extend(_check_special_tools())
    if probe_ssh:
        checks.append(_probe_ssh(values))
    blockers = [asdict(check) for check in checks if check.blocking and check.status == "fail"]
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "env_path": str(env_path),
        "probe_ssh": probe_ssh,
        "checks": [asdict(check) for check in checks],
        "blocking_failures": blockers,
        "blocking_failure_count": len(blockers),
        "ready": len(blockers) == 0,
    }
    return report


def _print_report(report: dict[str, Any]) -> None:
    print(f"phase9 preflight env: {report['env_path']}")
    print("secret values were not printed")
    for check in report["checks"]:
        print(f"[{check['status'].upper():4}] {check['name']} - {check['detail']}")
    print(f"blocking failures: {report['blocking_failure_count']}")
    print(f"ready: {report['ready']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--probe-ssh", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    report = build_report(args.path, probe_ssh=args.probe_ssh)
    _print_report(report)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"json report written: {args.json_out}")
    return 0 if report["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
