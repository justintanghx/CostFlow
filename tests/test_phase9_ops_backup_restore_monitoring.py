from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_ops_backup_restore_monitoring as mod  # noqa: E402


@pytest.mark.parametrize("suffix,reader", [(".dump", "cat --"), (".dump.zst", "zstd -q -dc --long=27 --")])
@pytest.mark.parametrize("restore_rc", [0, 1])
def test_restore_reads_complete_formats_and_rejects_pipeline_failure(monkeypatch, suffix, reader, restore_rc):
    backup = "/opt/costflow/backups/daily/costflow-20260927" + suffix
    monkeypatch.setattr(mod, "_latest_backup", lambda _: {"chosen_for_restore": backup})
    commands = []

    def remote(_values, command, *, timeout):
        commands.append(command)
        return subprocess.CompletedProcess([], restore_rc if len(commands) == 1 else 0, "", "")

    monkeypatch.setattr(mod, "_remote", remote)
    monkeypatch.setattr(mod, "_psql", lambda *args, **kwargs: "12")
    result = mod.run_restore_drill({"PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase"}, timestamp="format-test")
    assert result["passed"] is (restore_rc == 0)
    shell = shlex.split(commands[0])
    assert shell[:4] == ["bash", "-o", "pipefail", "-c"]
    assert reader + " " + backup in shell[4]
    assert result["drop_status"] == "pass"


def test_backup_inventory_accepts_both_complete_formats(monkeypatch):
    commands = []

    def remote(_values, command):
        commands.append(command)
        return "/opt/costflow/backups/daily/costflow-20260927.dump.zst"

    monkeypatch.setattr(mod, "_remote_text", remote)
    result = mod._latest_backup({})
    assert result["chosen_for_restore"].endswith(".dump.zst")
    assert len(commands) == 2
    for command in commands:
        assert "/costflow-*.dump " in command and "/costflow-*.dump.zst " in command
        assert ".tmp" not in command and ".partial" not in command


def test_build_report_requires_all_gate_fields(monkeypatch, tmp_path: Path) -> None:
    env_file = tmp_path / "phase9.env"
    env_file.write_text(
        "PHASE9_SSH_HOST=x\nPHASE9_SSH_USER=u\nPHASE9_SSH_KEY_PATH=k\n", encoding="utf-8"
    )

    monkeypatch.setattr(
        mod,
        "inspect_backup_schedule",
        lambda _values: {"configured": True},
    )
    monkeypatch.setattr(
        mod,
        "inspect_monitoring",
        lambda _values: {
            "business_api_health_monitor": True,
            "postgres_health_monitor": True,
        },
    )
    monkeypatch.setattr(
        mod,
        "inspect_alerting",
        lambda _values: {"configured": True},
    )
    monkeypatch.setattr(
        mod,
        "inspect_audit_retention",
        lambda _values: {"configured_180_days": True},
    )

    report = mod.build_report(env_file=env_file, timestamp="20260708T000000Z")

    assert report["backup_schedule_configured"] is True
    assert report["restore_drill_passed"] is False
    assert report["business_api_health_monitor"] is True
    assert report["postgres_health_monitor"] is True
    assert report["alerting_configured"] is True
    assert report["audit_retention_180_days"] is True
    assert report["ready"] is False


def test_build_report_can_pass_with_restore_drill(monkeypatch, tmp_path: Path) -> None:
    env_file = tmp_path / "phase9.env"
    env_file.write_text(
        "PHASE9_SSH_HOST=x\nPHASE9_SSH_USER=u\nPHASE9_SSH_KEY_PATH=k\n", encoding="utf-8"
    )

    monkeypatch.setattr(mod, "inspect_backup_schedule", lambda _values: {"configured": True})
    monkeypatch.setattr(
        mod,
        "inspect_monitoring",
        lambda _values: {
            "business_api_health_monitor": True,
            "postgres_health_monitor": True,
        },
    )
    monkeypatch.setattr(mod, "inspect_alerting", lambda _values: {"configured": True})
    monkeypatch.setattr(
        mod, "inspect_audit_retention", lambda _values: {"configured_180_days": True}
    )
    monkeypatch.setattr(
        mod,
        "run_restore_drill",
        lambda _values, *, timestamp: {"passed": True, "database": f"restore_{timestamp}"},
    )

    report = mod.build_report(
        env_file=env_file,
        timestamp="20260708T000000Z",
        run_restore=True,
    )

    assert report["restore_drill_passed"] is True
    assert report["ready"] is True


def test_inspect_monitoring_detects_business_api_and_postgres(monkeypatch) -> None:
    monkeypatch.setattr(
        mod,
        "_remote_text",
        lambda _values, _command: (
            "curl https://127.0.0.1/business-api/health\npg_isready -h db -p 5432"
        ),
    )

    result = mod.inspect_monitoring({})

    assert result["business_api_health_monitor"] is True
    assert result["postgres_health_monitor"] is True


def test_inspect_alerting_ignores_generic_systemd_notify(monkeypatch) -> None:
    monkeypatch.setattr(
        mod,
        "_remote_text",
        lambda _values, _command: "/etc/systemd/system/docker.service:Type=notify",
    )

    result = mod.inspect_alerting({})

    assert result["configured"] is False
