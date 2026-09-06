"""Collect a remote-user Phase 9 diagnostic bundle.

The bundle is designed for the Phase 6 acceptance path in the cloud cutover
plan: one-click collection of the local SQLite snapshot, logs, a redacted
config summary, API reachability probes, and a screenshot checklist. When 7-Zip
and an archive password are available, the script also emits an encrypted 7z
archive beside the directory bundle.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env  # noqa: E402

from costflow.paths import db_path, diagnostics_dir, logs_dir, state_dir  # noqa: E402
from costflow.services.business_api_client import (  # noqa: E402
    DEFAULT_BUSINESS_API_URL,
    SETTING_BUSINESS_API_URL,
)
from costflow.services.cloud import (  # noqa: E402
    CONFIG_KEYS,
    DEFAULT_SUPABASE_URL,
    _cloud_ssl_context,
)

DIAGNOSTIC_PREFIX = "phase9_remote_diagnostics_"


def find_7z() -> str | None:
    """Find the optional diagnostic archiver without importing installer tooling."""
    for candidate in (
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WindowsApps\7z.exe"),
        os.path.expandvars(r"%ProgramFiles%\7-Zip\7z.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\7-Zip\7z.exe"),
    ):
        if os.path.isfile(candidate):
            return candidate
    return None


SENSITIVE_KEYS = {
    CONFIG_KEYS["anon_key"],
    CONFIG_KEYS["password_enc"],
}
SETTINGS_SUMMARY_KEYS = (
    CONFIG_KEYS["url"],
    CONFIG_KEYS["anon_key"],
    SETTING_BUSINESS_API_URL,
    CONFIG_KEYS["admin_api"],
    CONFIG_KEYS["username"],
    CONFIG_KEYS["user_id"],
    CONFIG_KEYS["user_email"],
    CONFIG_KEYS["remember"],
    CONFIG_KEYS["remember_pw"],
    CONFIG_KEYS["password_enc"],
    CONFIG_KEYS["force_password_change"],
    CONFIG_KEYS["last_online_auth_ts"],
    CONFIG_KEYS["machine_id"],
    CONFIG_KEYS["last_push"],
    CONFIG_KEYS["last_pull"],
)


@dataclass(frozen=True)
class ProbeResult:
    name: str
    url: str
    ok: bool
    status_code: int | None
    detail: str
    body_preview: str = ""


@dataclass(frozen=True)
class BundleReport:
    generated_at: str
    bundle_dir: str
    bundle_json: str
    bundle_markdown: str
    archive_path: str
    archive_encrypted: bool
    archive_detail: str
    database_copy_mode: str
    database_path: str
    logs_path: str
    state_path: str
    diagnostics_root: str
    source_db_exists: bool
    logs_exists: bool
    settings_summary_path: str
    api_probe_path: str
    screenshot_checklist_path: str
    inventory_path: str
    copied_log_files: int
    copied_log_bytes: int
    pruned_entries: tuple[str, ...]
    probe_results: tuple[ProbeResult, ...]
    warnings: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["probe_results"] = [asdict(item) for item in self.probe_results]
        return payload


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(timestamp: str | None = None) -> str:
    if timestamp:
        return timestamp
    return _utc_now().strftime("%Y%m%dT%H%M%SZ")


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _mask_token(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) <= 8:
        return "*" * len(text)
    return f"{text[:4]}...{text[-4:]}"


def _redact_setting(key: str, value: str) -> dict[str, Any]:
    if key in SENSITIVE_KEYS:
        return {"present": bool(value), "redacted": True}
    if key in {CONFIG_KEYS["user_id"], CONFIG_KEYS["machine_id"]}:
        return {"value": _mask_token(value), "redacted": True}
    if key == CONFIG_KEYS["user_email"]:
        local, _, domain = str(value or "").partition("@")
        masked_local = local[:2] + "***" if local else ""
        masked_domain = domain[:2] + "***" if domain else ""
        masked = f"{masked_local}@{masked_domain}" if domain else masked_local
        return {"value": masked, "redacted": True}
    return {"value": value, "redacted": False}


def _read_sqlite_settings(database_file: Path) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "database_exists": database_file.exists(),
        "settings_table_present": False,
        "settings_row_count": 0,
        "selected_settings": {},
    }
    if not database_file.exists():
        return summary
    connection = sqlite3.connect(f"file:{database_file}?mode=ro", uri=True)
    try:
        table = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='settings'"
        ).fetchone()
        if not table:
            return summary
        summary["settings_table_present"] = True
        row = connection.execute("SELECT COUNT(*) FROM settings").fetchone()
        summary["settings_row_count"] = int(row[0]) if row else 0
        rows = connection.execute(
            "SELECT key, value FROM settings WHERE key IN ({})".format(
                ",".join("?" for _ in SETTINGS_SUMMARY_KEYS)
            ),
            SETTINGS_SUMMARY_KEYS,
        ).fetchall()
        selected: dict[str, Any] = {}
        for key, value in rows:
            selected[str(key)] = _redact_setting(str(key), str(value or ""))
        summary["selected_settings"] = selected
        return summary
    finally:
        connection.close()


def _read_setting_value_map(database_file: Path) -> dict[str, str]:
    if not database_file.exists():
        return {}
    connection = sqlite3.connect(f"file:{database_file}?mode=ro", uri=True)
    try:
        table = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='settings'"
        ).fetchone()
        if not table:
            return {}
        rows = connection.execute(
            "SELECT key, value FROM settings WHERE key IN ({})".format(
                ",".join("?" for _ in SETTINGS_SUMMARY_KEYS)
            ),
            SETTINGS_SUMMARY_KEYS,
        ).fetchall()
        return {str(key): str(value or "") for key, value in rows}
    finally:
        connection.close()


def _resolved_setting_value(summary: dict[str, Any], key: str) -> str:
    selected = summary.get("selected_settings", {})
    payload = selected.get(key)
    if not isinstance(payload, dict):
        return ""
    if payload.get("redacted"):
        return ""
    return str(payload.get("value") or "").strip()


def _file_entry(path: Path, *, base: Path) -> dict[str, Any]:
    stat = path.stat()
    return {
        "relative_path": path.relative_to(base).as_posix(),
        "size_bytes": stat.st_size,
        "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
    }


def _inventory_tree(path: Path, *, max_entries: int = 200) -> dict[str, Any]:
    if not path.exists():
        return {"exists": False, "file_count": 0, "total_bytes": 0, "entries": []}
    entries: list[dict[str, Any]] = []
    total_bytes = 0
    file_count = 0
    for file_path in sorted(item for item in path.rglob("*") if item.is_file()):
        file_count += 1
        total_bytes += file_path.stat().st_size
        if len(entries) < max_entries:
            entries.append(_file_entry(file_path, base=path))
    return {
        "exists": True,
        "file_count": file_count,
        "total_bytes": total_bytes,
        "entries": entries,
        "truncated": file_count > len(entries),
    }


def _snapshot_database(source: Path, target: Path) -> str:
    if not source.exists():
        return "missing"
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(target)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        return "sqlite-backup"
    except sqlite3.Error:
        shutil.copy2(source, target)
        for suffix in ("-wal", "-shm"):
            sidecar = source.with_name(source.name + suffix)
            if sidecar.exists():
                shutil.copy2(sidecar, target.parent / sidecar.name)
        return "raw-copy"


def _copy_tree(source: Path, destination: Path) -> tuple[int, int]:
    if not source.exists():
        return 0, 0
    copied_files = 0
    copied_bytes = 0
    for file_path in sorted(item for item in source.rglob("*") if item.is_file()):
        rel = file_path.relative_to(source)
        dest = destination / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file_path, dest)
        copied_files += 1
        copied_bytes += file_path.stat().st_size
    return copied_files, copied_bytes


def _probe_endpoint(
    name: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    ssl_context: ssl.SSLContext | None = None,
) -> ProbeResult:
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, context=ssl_context, timeout=10) as response:
            body = response.read(256).decode("utf-8", errors="replace").strip()
            return ProbeResult(
                name=name,
                url=url,
                ok=200 <= response.status < 400,
                status_code=response.status,
                detail=f"HTTP {response.status}",
                body_preview=body[:200],
            )
    except urllib.error.HTTPError as exc:
        body = exc.read(256).decode("utf-8", errors="replace").strip()
        return ProbeResult(
            name=name,
            url=url,
            ok=False,
            status_code=exc.code,
            detail=f"HTTP {exc.code}",
            body_preview=body[:200],
        )
    except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError) as exc:
        return ProbeResult(
            name=name,
            url=url,
            ok=False,
            status_code=None,
            detail=str(exc),
        )


def _build_probe_results(
    *,
    supabase_url: str,
    business_api_url: str,
    anon_key: str,
) -> tuple[ProbeResult, ...]:
    context = _cloud_ssl_context()
    results = [
        _probe_endpoint(
            "business_api_health",
            business_api_url.rstrip("/") + "/health",
            ssl_context=context,
        ),
        _probe_endpoint(
            "business_api_version",
            business_api_url.rstrip("/") + "/version",
            ssl_context=context,
        ),
        _probe_endpoint(
            "supabase_auth_health",
            supabase_url.rstrip("/") + "/auth/v1/health",
            headers={"apikey": anon_key} if anon_key else None,
            ssl_context=context,
        ),
    ]
    return tuple(results)


def _render_screenshot_checklist() -> str:
    return "\n".join(
        [
            "# Phase 9 远程用户截图清单",
            "",
            "- [ ] 登录界面（输入用户名后、未提交前）",
            "- [ ] 登录失败或异常提示（如有）",
            "- [ ] 登录成功后的主界面",
            "- [ ] 账户信息/版本信息界面",
            "- [ ] 执行一次业务 API 读操作后的界面或提示",
            "- [ ] 如有导入失败，请补一张导入错误提示截图",
            "",
            "说明：截图文件可手工放入同级 `screenshots/` 目录后再上传诊断包。",
            "",
        ]
    )


def _load_archive_password(env_file: Path, explicit_password: str) -> str:
    if explicit_password:
        return explicit_password
    env_password = os.environ.get("PHASE9_DIAGNOSTIC_ARCHIVE_PASSWORD", "").strip()
    if env_password:
        return env_password
    if env_file.exists():
        return str(_parse_env(env_file).get("PHASE9_DIAGNOSTIC_ARCHIVE_PASSWORD") or "").strip()
    return ""


def _archive_bundle(bundle_dir: Path, *, archive_password: str) -> tuple[str, bool, str]:
    sevenzip = find_7z()
    if not sevenzip:
        return "", False, "7z not found; directory bundle kept unencrypted"
    if not archive_password:
        return "", False, "archive password is missing; directory bundle kept unencrypted"
    archive_path = bundle_dir.parent / f"{bundle_dir.name}.7z"
    completed = subprocess.run(
        [
            sevenzip,
            "a",
            "-t7z",
            str(archive_path),
            bundle_dir.name,
            f"-p{archive_password}",
            "-mhe=on",
        ],
        check=False,
        capture_output=True,
        text=True,
        cwd=bundle_dir.parent,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip() or "7z archive failed"
        return "", False, detail
    return str(archive_path), True, "encrypted 7z archive created"


def _prune_old_diagnostics(root: Path, *, retention_days: int, now: datetime) -> tuple[str, ...]:
    if retention_days <= 0 or not root.exists():
        return ()
    cutoff = now - timedelta(days=retention_days)
    removed: list[str] = []
    for path in sorted(root.iterdir()):
        if not path.name.startswith(DIAGNOSTIC_PREFIX):
            continue
        modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        if modified >= cutoff:
            continue
        resolved_root = root.resolve()
        resolved_path = path.resolve()
        try:
            resolved_path.relative_to(resolved_root)
        except ValueError:
            continue
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
        removed.append(path.name)
    return tuple(removed)


def _render_markdown(report: BundleReport) -> str:
    lines = [
        "# Phase 9 Remote Diagnostics",
        "",
        f"- Generated at: `{report.generated_at}`",
        f"- Bundle dir: `{report.bundle_dir}`",
        f"- Archive path: `{report.archive_path or '-'}`",
        f"- Archive encrypted: `{'yes' if report.archive_encrypted else 'no'}`",
        f"- Archive detail: `{report.archive_detail}`",
        f"- Database copy mode: `{report.database_copy_mode}`",
        f"- Source DB exists: `{'yes' if report.source_db_exists else 'no'}`",
        f"- Logs copied: `{report.copied_log_files}` files / `{report.copied_log_bytes}` bytes",
        "",
        "## Probe Results",
        "",
    ]
    for probe in report.probe_results:
        lines.append(
            f"- `{probe.name}` -> `{probe.detail}` ({probe.url})"
            + (f" body=`{probe.body_preview}`" if probe.body_preview else "")
        )
    if report.warnings:
        lines.extend(["", "## Warnings", ""])
        for warning in report.warnings:
            lines.append(f"- {warning}")
    if report.pruned_entries:
        lines.extend(["", "## Pruned Entries", ""])
        for item in report.pruned_entries:
            lines.append(f"- {item}")
    return "\n".join(lines) + "\n"


def build_phase9_remote_diagnostics_bundle(
    *,
    root: str | None = None,
    output_dir: str | None = None,
    db_file: str | None = None,
    logs_source: str | None = None,
    state_source: str | None = None,
    supabase_url: str = "",
    business_api_url: str = "",
    archive_password: str = "",
    env_file: str | None = None,
    timestamp: str | None = None,
    retention_days: int = 30,
    prune: bool = True,
) -> BundleReport:
    now = _utc_now()
    bundle_stamp = _stamp(timestamp)
    env_path = Path(env_file) if env_file else DEFAULT_ENV_PATH
    archive_password = _load_archive_password(env_path, archive_password)

    source_db = Path(db_file) if db_file else Path(db_path(root))
    source_logs = Path(logs_source) if logs_source else Path(logs_dir(root))
    source_state = Path(state_source) if state_source else Path(state_dir(root))
    diag_root = Path(output_dir) if output_dir else Path(diagnostics_dir(root))
    diag_root.mkdir(parents=True, exist_ok=True)
    pruned_entries = _prune_old_diagnostics(diag_root, retention_days=retention_days, now=now) if prune else ()

    bundle_dir = diag_root / f"{DIAGNOSTIC_PREFIX}{bundle_stamp}"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    db_dir = bundle_dir / "db"
    logs_dir_target = bundle_dir / "logs"
    config_dir = bundle_dir / "config"
    screenshots_dir = bundle_dir / "screenshots"
    logs_dir_target.mkdir(parents=True, exist_ok=True)
    screenshots_dir.mkdir(parents=True, exist_ok=True)

    settings_summary = _read_sqlite_settings(source_db)
    setting_values = _read_setting_value_map(source_db)
    resolved_supabase_url = (
        supabase_url.strip()
        or str(setting_values.get(CONFIG_KEYS["url"]) or "").strip()
        or DEFAULT_SUPABASE_URL
    )
    resolved_business_api_url = (
        business_api_url.strip()
        or str(setting_values.get(SETTING_BUSINESS_API_URL) or "").strip()
        or DEFAULT_BUSINESS_API_URL
    )
    anon_key = str(setting_values.get(CONFIG_KEYS["anon_key"]) or "").strip()

    database_copy_mode = _snapshot_database(source_db, db_dir / "costflow.db")
    copied_log_files, copied_log_bytes = _copy_tree(source_logs, logs_dir_target)
    state_inventory = _inventory_tree(source_state)
    logs_inventory = _inventory_tree(source_logs)
    probe_results = _build_probe_results(
        supabase_url=resolved_supabase_url,
        business_api_url=resolved_business_api_url,
        anon_key=anon_key,
    )

    machine_summary = {
        "hostname": socket.gethostname(),
        "os_username": os.environ.get("USERNAME", ""),
        "appdata": os.environ.get("APPDATA", ""),
        "bundle_stamp": bundle_stamp,
        "database_source": str(source_db),
        "logs_source": str(source_logs),
        "state_source": str(source_state),
        "supabase_url": resolved_supabase_url,
        "business_api_url": resolved_business_api_url,
        "settings_summary": settings_summary,
    }
    inventory_payload = {
        "logs": logs_inventory,
        "state": state_inventory,
    }
    settings_summary_path = config_dir / "config_summary.json"
    api_probe_path = config_dir / "api_probe.json"
    inventory_path = config_dir / "inventory.json"
    screenshot_checklist_path = config_dir / "screenshot_checklist.md"
    _write_json(settings_summary_path, machine_summary)
    _write_json(api_probe_path, {"probe_results": [asdict(item) for item in probe_results]})
    _write_json(inventory_path, inventory_payload)
    screenshot_checklist_path.write_text(_render_screenshot_checklist(), encoding="utf-8")

    archive_path, archive_encrypted, archive_detail = _archive_bundle(
        bundle_dir,
        archive_password=archive_password,
    )

    warnings: list[str] = []
    if not source_db.exists():
        warnings.append("source database is missing")
    if not source_logs.exists():
        warnings.append("logs directory is missing")
    if not archive_encrypted:
        warnings.append(archive_detail)
    if not any(item.status_code is not None for item in probe_results):
        warnings.append("all API probes failed at the network/TLS layer")

    bundle_json = bundle_dir / "manifest.json"
    bundle_markdown = bundle_dir / "summary.md"
    report = BundleReport(
        generated_at=now.isoformat(),
        bundle_dir=str(bundle_dir),
        bundle_json=str(bundle_json),
        bundle_markdown=str(bundle_markdown),
        archive_path=archive_path,
        archive_encrypted=archive_encrypted,
        archive_detail=archive_detail,
        database_copy_mode=database_copy_mode,
        database_path=str(source_db),
        logs_path=str(source_logs),
        state_path=str(source_state),
        diagnostics_root=str(diag_root),
        source_db_exists=source_db.exists(),
        logs_exists=source_logs.exists(),
        settings_summary_path=str(settings_summary_path),
        api_probe_path=str(api_probe_path),
        screenshot_checklist_path=str(screenshot_checklist_path),
        inventory_path=str(inventory_path),
        copied_log_files=copied_log_files,
        copied_log_bytes=copied_log_bytes,
        pruned_entries=pruned_entries,
        probe_results=probe_results,
        warnings=tuple(warnings),
    )
    _write_json(bundle_json, report.to_dict())
    bundle_markdown.write_text(_render_markdown(report), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect a Phase 9 remote-user diagnostic bundle.")
    parser.add_argument("--root", default=str(ROOT), help="Project root for source checkout runs.")
    parser.add_argument("--output-dir", default="", help="Override the diagnostics output directory.")
    parser.add_argument("--db-file", default="", help="Explicit SQLite database path.")
    parser.add_argument("--logs-dir", default="", help="Explicit logs directory path.")
    parser.add_argument("--state-dir", default="", help="Explicit state directory path.")
    parser.add_argument("--supabase-url", default="", help="Override the Supabase URL for probes.")
    parser.add_argument("--business-api-url", default="", help="Override the business API URL for probes.")
    parser.add_argument(
        "--archive-password",
        default="",
        help="Optional password for the encrypted 7z archive.",
    )
    parser.add_argument(
        "--env-file",
        default=str(DEFAULT_ENV_PATH),
        help="Optional local env file used to read PHASE9_DIAGNOSTIC_ARCHIVE_PASSWORD.",
    )
    parser.add_argument("--timestamp", default="", help="Optional fixed UTC timestamp suffix.")
    parser.add_argument(
        "--retention-days",
        type=int,
        default=30,
        help="Delete older phase9_remote_diagnostics_* entries under the diagnostics root.",
    )
    parser.add_argument(
        "--no-prune",
        action="store_true",
        help="Skip retention cleanup before collecting a new bundle.",
    )
    args = parser.parse_args()

    report = build_phase9_remote_diagnostics_bundle(
        root=args.root or None,
        output_dir=args.output_dir or None,
        db_file=args.db_file or None,
        logs_source=args.logs_dir or None,
        state_source=args.state_dir or None,
        supabase_url=args.supabase_url,
        business_api_url=args.business_api_url,
        archive_password=args.archive_password,
        env_file=args.env_file or None,
        timestamp=args.timestamp or None,
        retention_days=args.retention_days,
        prune=not args.no_prune,
    )
    print(report.bundle_json)
    print(report.bundle_markdown)
    if report.archive_path:
        print(report.archive_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
