from pathlib import Path


def test_diagnostics_retention_config_matches_binding_180_day_contract(monkeypatch) -> None:
    from business_api.config import Settings
    from business_api.diagnostics_retention_scheduler import RETENTION_DAYS

    monkeypatch.delenv("DIAGNOSTICS_RETENTION_DAYS", raising=False)
    assert Settings.diagnostics_retention_days == 180
    assert Settings.from_env().diagnostics_retention_days == 180

    monkeypatch.setenv("DIAGNOSTICS_RETENTION_DAYS", "365")
    assert Settings.from_env().diagnostics_retention_days == 365

    monkeypatch.setenv("DIAGNOSTICS_RETENTION_DAYS", "not-an-integer")
    assert Settings.from_env().diagnostics_retention_days == 180

    assert RETENTION_DAYS == Settings.diagnostics_retention_days
    compose = Path("business_api/docker-compose.snippet.yml").read_text(encoding="utf-8")
    migration = Path("business_api/sql/021_unified_diagnostics_retention.sql").read_text(
        encoding="utf-8"
    )
    assert 'DIAGNOSTICS_RETENTION_DAYS: "${DIAGNOSTICS_RETENTION_DAYS:-180}"' in compose
    assert "projection_job_executor:" in compose
    assert "business_api.compute_projection_jobs" in compose
    assert "restart: unless-stopped" in compose
    assert "interval '180 days'" in migration
