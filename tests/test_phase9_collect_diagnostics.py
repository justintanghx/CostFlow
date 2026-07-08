from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_collect_diagnostics as mod  # noqa: E402


def _create_settings_db(path: Path) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        connection.executemany(
            "INSERT INTO settings(key, value) VALUES(?, ?)",
            [
                ("cloud.supabase_url", "https://127.0.0.1:8443"),
                ("cloud.business_api_url", "https://127.0.0.1:8443/business-api"),
                ("cloud.username", "remote_user"),
                ("cloud.user_id", "1234567890abcdef"),
                ("cloud.user_email", "remote.user@example.com"),
                ("cloud.remember", "1"),
                ("cloud.password_enc", "ciphertext"),
            ],
        )
        connection.commit()
    finally:
        connection.close()


def test_collect_bundle_copies_db_logs_and_writes_reports(
    monkeypatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "root"
    data = root / "data"
    logs = data / "logs"
    state = data / "state"
    diagnostics = data / "diagnostics"
    logs.mkdir(parents=True)
    state.mkdir(parents=True)
    diagnostics.mkdir(parents=True)
    db_file = data / "costflow.db"
    _create_settings_db(db_file)
    (logs / "app.log").write_text("hello", encoding="utf-8")
    (state / "local.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(
        mod,
        "_build_probe_results",
        lambda **_: (
            mod.ProbeResult(
                name="business_api_health",
                url="https://127.0.0.1:8443/business-api/health",
                ok=True,
                status_code=200,
                detail="HTTP 200",
                body_preview='{"ok":true}',
            ),
        ),
    )
    monkeypatch.setattr(mod, "find_7z", lambda: None)

    report = mod.build_phase9_remote_diagnostics_bundle(
        root=str(root),
        timestamp="20260707T070000Z",
        prune=False,
    )

    bundle_dir = Path(report.bundle_dir)
    assert report.source_db_exists is True
    assert report.database_copy_mode == "sqlite-backup"
    assert (bundle_dir / "db" / "costflow.db").is_file()
    assert (bundle_dir / "logs" / "app.log").read_text(encoding="utf-8") == "hello"
    assert report.archive_encrypted is False
    assert "7z not found" in report.archive_detail

    config_summary = json.loads(
        (bundle_dir / "config" / "config_summary.json").read_text(encoding="utf-8")
    )
    selected = config_summary["settings_summary"]["selected_settings"]
    assert selected["cloud.username"]["value"] == "remote_user"
    assert selected["cloud.user_id"]["redacted"] is True
    assert selected["cloud.password_enc"]["present"] is True
    assert selected["cloud.password_enc"]["redacted"] is True

    inventory = json.loads((bundle_dir / "config" / "inventory.json").read_text(encoding="utf-8"))
    assert inventory["logs"]["file_count"] == 1
    assert inventory["state"]["file_count"] == 1


def test_archive_bundle_uses_password_and_marks_encrypted(monkeypatch, tmp_path: Path) -> None:
    bundle_dir = tmp_path / "phase9_remote_diagnostics_20260707T080000Z"
    bundle_dir.mkdir()
    (bundle_dir / "manifest.json").write_text("{}", encoding="utf-8")
    archive_path = bundle_dir.parent / f"{bundle_dir.name}.7z"

    def fake_run(cmd: list[str], **kwargs):
        archive_path.write_text("archive", encoding="utf-8")

        class Result:
            returncode = 0
            stdout = ""
            stderr = ""

        assert cmd[0] == "C:/Program Files/7-Zip/7z.exe"
        assert "-psecret-123" in cmd
        return Result()

    monkeypatch.setattr(mod, "find_7z", lambda: "C:/Program Files/7-Zip/7z.exe")
    monkeypatch.setattr(mod.subprocess, "run", fake_run)

    path, encrypted, detail = mod._archive_bundle(bundle_dir, archive_password="secret-123")

    assert path == str(archive_path)
    assert encrypted is True
    assert detail == "encrypted 7z archive created"


def test_prune_old_diagnostics_only_removes_matching_old_entries(tmp_path: Path) -> None:
    root = tmp_path / "diagnostics"
    root.mkdir()
    old_dir = root / "phase9_remote_diagnostics_old"
    old_dir.mkdir()
    recent_dir = root / "phase9_remote_diagnostics_recent"
    recent_dir.mkdir()
    keep_file = root / "notes.txt"
    keep_file.write_text("keep", encoding="utf-8")

    old_time = datetime.now(UTC) - timedelta(days=31)
    recent_time = datetime.now(UTC) - timedelta(days=5)
    old_ts = old_time.timestamp()
    recent_ts = recent_time.timestamp()
    os.utime(old_dir, (old_ts, old_ts))
    os.utime(recent_dir, (recent_ts, recent_ts))

    removed = mod._prune_old_diagnostics(
        root,
        retention_days=30,
        now=datetime.now(UTC),
    )

    assert removed == ("phase9_remote_diagnostics_old",)
    assert not old_dir.exists()
    assert recent_dir.exists()
    assert keep_file.exists()
