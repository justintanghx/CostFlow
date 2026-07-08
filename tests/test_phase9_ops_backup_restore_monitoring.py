from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_ops_backup_restore_monitoring as mod  # noqa: E402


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
