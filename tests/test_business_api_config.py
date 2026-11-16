import json
from pathlib import Path

import pytest
import yaml


def test_internal_gotrue_origin_is_explicit_and_default_unchanged(monkeypatch):
    from business_api.config import Settings

    monkeypatch.delenv("BUSINESS_API_GOTRUE_INTERNAL_URL", raising=False)
    assert Settings().gotrue_url == "http://kong:8000/auth/v1"
    assert Settings.from_env().gotrue_internal_url == ""
    monkeypatch.setenv("BUSINESS_API_GOTRUE_INTERNAL_URL", "http://fixture-auth:9999/")
    assert Settings.from_env().gotrue_url == "http://fixture-auth:9999"


@pytest.mark.parametrize("origin", [
    "file:///tmp/auth", "http://user:secret@auth:9999", "http://auth:9999/user",
    "http://auth:9999?", "http://auth:9999#", "http://auth:9999/?token=x",
    "http://auth:99999", "http://auth:bad", "http://auth:9999\n", "http:///",
    "http://[broken", "http://auth:0", "http://auth\uff0fexample.test",
])
def test_internal_gotrue_rejects_ambiguous_origins(origin):
    from business_api.config import Settings

    with pytest.raises(ValueError, match="Invalid internal GoTrue origin"):
        _ = Settings(gotrue_internal_url=origin).gotrue_url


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


def _lark_wiring_environment(monkeypatch):
    overlay = yaml.safe_load(
        Path("business_api/docker-compose.lark-alphax.override.yml").read_text(encoding="utf-8")
    )
    environment = overlay["services"]["business_api"]["environment"]
    for key, value in environment.items():
        if str(value).startswith("${"):
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, str(value))
    return overlay, environment


def test_optional_lark_wiring_is_default_off_and_does_not_replace_the_deployment(monkeypatch):
    from business_api.config import Settings

    overlay, environment = _lark_wiring_environment(monkeypatch)
    assert set(overlay["services"]) == {"business_api"}
    assert set(overlay["services"]["business_api"]) == {"environment"}
    assert environment["LARK_APP_SECRET"] == "${LARK_APP_SECRET}"
    assert Settings.from_env().lark_login_enabled is False
    assert Settings.from_env().is_production is True
    assert environment["LARK_LOGIN_SCOPES"] == ""
    assert json.loads(environment["LARK_DEPARTMENT_GRANTS_JSON"]) == []
    assert json.loads(environment["LARK_COST_DEPARTMENT_POLICY_JSON"]) is None


@pytest.mark.parametrize("missing", ["secret", "scope"])
def test_lark_wiring_cannot_enable_without_private_secret_and_reviewed_scope(monkeypatch, missing):
    from business_api.lark_provider import LarkSettings

    _, environment = _lark_wiring_environment(monkeypatch)
    policy = json.loads(environment["LARK_EDITOR_POLICY_JSON"])
    if missing == "secret":
        pass
    else:
        monkeypatch.setenv("LARK_APP_SECRET", "unit-test-only-canary")
        policy.pop("editor_project_scope")
    monkeypatch.setenv("LARK_EDITOR_POLICY_JSON", json.dumps(policy))
    monkeypatch.setenv("BUSINESS_API_LARK_LOGIN_ENABLED", "1")
    with pytest.raises(ValueError) as exc:
        LarkSettings.from_env()
    assert "unit-test-only-canary" not in str(exc.value)


def test_reviewed_lark_wiring_reuses_the_fixed_group_and_existing_org(monkeypatch):
    from business_api.lark_provider import ChatMemberPolicy, LarkSettings

    _, environment = _lark_wiring_environment(monkeypatch)
    policy = json.loads(environment["LARK_EDITOR_POLICY_JSON"])
    monkeypatch.setenv("LARK_EDITOR_POLICY_JSON", json.dumps(policy))
    monkeypatch.setenv("LARK_APP_SECRET", "unit-test-only-canary")
    settings = LarkSettings.from_env()
    assert settings.app_id == "cli_aa87c1d0d1355ed4"
    assert settings.tenant_key == "122f944ae88f175a"
    assert settings.org_id == "local"
    assert settings.redirect_uri == "https://api.costflowx.com/business-api/auth/lark/callback"
    assert settings.scopes == ()
    assert isinstance(settings.active_policy, ChatMemberPolicy)
    assert settings.active_policy.chat_id == "oc_3bdfe3ab137a0ecae7c3b22d378f7fcf"
    assert settings.active_policy.cost_department_absence_confirmed is True
    assert settings.active_policy.editor_project_ids == ()
    assert settings.active_policy.editor_project_scope == "all_active_org_projects"
