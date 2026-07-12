from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from phase9_business_api_deploy import (  # noqa: E402
    _compose_patched,
    _deploy_env_updates,
    _kong_patched,
    _mask_sensitive_diff,
    _upsert_env_lines,
)


def test_compose_patch_inserts_business_api_between_admin_and_studio():
    original = """
name: supabase

services:
  admin_service:
    build: ./admin_service
    expose:
      - "8080"

  studio:
    image: supabase/studio:latest
""".lstrip()
    patched = _compose_patched(original)
    assert "  business_api:\n" in patched
    assert patched.index("  admin_service:") < patched.index("  business_api:")
    assert patched.index("  business_api:") < patched.index("  studio:")
    assert patched.count("  business_api:\n") == 1


def test_compose_patch_updates_existing_business_api_retention_env():
    original = """
services:
  business_api:
    environment:
      BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_SECONDS: "${BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_SECONDS:-3600}"
""".lstrip()

    patched = _compose_patched(original)

    assert "  business_api:\n" in patched
    assert 'DIAGNOSTICS_RETENTION_DAYS: "${DIAGNOSTICS_RETENTION_DAYS:-180}"' in patched
    assert 'AUDIT_RETENTION_DAYS: "${AUDIT_RETENTION_DAYS:-3650}"' in patched
    assert patched.count("  business_api:\n") == 1


def test_kong_patch_inserts_business_api_before_open_auth_routes():
    original = """
_format_version: '2.1'
services:
  - name: costflow-admin
    url: http://admin_service:8080/
    routes:
      - name: costflow-admin-route
        strip_path: true
        paths:
          - /admin-api
  ## Open Auth routes
  - name: auth-v1-open
    url: http://auth:9999/verify
""".lstrip()
    patched = _kong_patched(original)
    assert "  - name: costflow-business-api\n" in patched
    assert patched.index("  - name: costflow-admin") < patched.index(
        "  - name: costflow-business-api"
    )
    assert patched.index("  - name: costflow-business-api") < patched.index("  ## Open Auth routes")
    assert patched.count("  - name: costflow-business-api\n") == 1


def test_kong_patch_is_idempotent_when_route_already_present():
    original = """
services:
  - name: costflow-business-api
    url: http://business_api:8080/
""".lstrip()
    assert _kong_patched(original) == original


def test_env_patch_appends_business_api_settings_when_missing():
    original = "POSTGRES_PASSWORD=secret\nANON_KEY=anon\n"

    patched = _upsert_env_lines(
        original,
        {
            "BUSINESS_DB_DSN": "postgresql://costflow_business:pw@db:5432/postgres",
            "MIN_CLIENT_VERSION": "2.2.0",
        },
    )

    assert "POSTGRES_PASSWORD=secret\n" in patched
    assert "ANON_KEY=anon\n" in patched
    assert "BUSINESS_DB_DSN=postgresql://costflow_business:pw@db:5432/postgres\n" in patched
    assert "MIN_CLIENT_VERSION=2.2.0\n" in patched


def test_env_patch_replaces_existing_business_api_values():
    original = """
BUSINESS_DB_DSN=old
MIN_CLIENT_VERSION=1.0.0
""".lstrip()

    patched = _upsert_env_lines(
        original,
        {
            "BUSINESS_DB_DSN": "new",
            "MIN_CLIENT_VERSION": "2.2.0",
        },
    )

    assert "BUSINESS_DB_DSN=new\n" in patched
    assert "MIN_CLIENT_VERSION=2.2.0\n" in patched
    assert "BUSINESS_DB_DSN=old" not in patched


def test_deploy_env_updates_pick_prod_dsn_and_defaults():
    updates = _deploy_env_updates(
        {
            "PHASE9_PROD_DB_DSN": "postgresql://prod",
            "PHASE9_STAGING_DB_DSN": "postgresql://staging",
        },
        target="prod",
    )

    assert updates["BUSINESS_DB_DSN"] == "postgresql://prod"
    assert updates["MIN_CLIENT_VERSION"] == "2.2.1"
    assert updates["BUSINESS_API_ENABLE_DOCS"] == "0"
    assert updates["DIAGNOSTICS_RETENTION_DAYS"] == "180"
    assert updates["AUDIT_RETENTION_DAYS"] == "3650"


def test_deploy_env_updates_skip_blank_business_db_dsn():
    updates = _deploy_env_updates(
        {
            "PHASE9_PROD_DB_DSN": "",
        },
        target="prod",
    )

    assert "BUSINESS_DB_DSN" not in updates
    assert updates["MIN_CLIENT_VERSION"] == "2.2.1"


def test_mask_sensitive_diff_hides_dsn_values():
    diff = (
        "-BUSINESS_DB_DSN=postgresql://costflow_business:old-secret@db:5432/postgres\n"
        "+BUSINESS_DB_DSN=postgresql://costflow_business:secret@db:5432/postgres\n"
        "+MIN_CLIENT_VERSION=2.2.0\n"
    )

    masked = _mask_sensitive_diff(
        diff,
        {
            "BUSINESS_DB_DSN": "postgresql://costflow_business:secret@db:5432/postgres",
            "MIN_CLIENT_VERSION": "2.2.0",
        },
    )

    assert "secret" not in masked
    assert "-BUSINESS_DB_DSN=***" in masked
    assert "+BUSINESS_DB_DSN=***" in masked
    assert "MIN_CLIENT_VERSION=2.2.0" in masked
