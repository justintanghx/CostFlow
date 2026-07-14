from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_business_api_deploy as deploy  # noqa: E402
from phase9_business_api_deploy import (  # noqa: E402
    _compose_patched,
    _deploy_env_updates,
    _kong_patched,
    _mask_sensitive_diff,
    _upsert_env_lines,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_public_reopen_evidence(tmp_path: Path) -> Path:
    validation = tmp_path / "public-8443-reopen-validation.json"
    operations = {
        "close": [
            {
                "rule_identity": "lighthouse-rule-8443",
                "protocol": "tcp",
                "port": 8443,
                "argv": [
                    "tccli",
                    "lighthouse",
                    "DeleteFirewallRules",
                    "--InstanceId",
                    "lhins-test",
                    "--FirewallRules.0.Protocol",
                    "TCP",
                    "--FirewallRules.0.Port",
                    "8443",
                    "--region",
                    "ap-shanghai",
                ],
            }
        ],
        "reopen": [
            {
                "rule_identity": "lighthouse-rule-8443",
                "protocol": "tcp",
                "port": 8443,
                "argv": [
                    "tccli",
                    "lighthouse",
                    "CreateFirewallRules",
                    "--InstanceId",
                    "lhins-test",
                    "--FirewallRules.0.Protocol",
                    "TCP",
                    "--FirewallRules.0.Port",
                    "8443",
                    "--region",
                    "ap-shanghai",
                ],
            }
        ],
        "verify_reopened": [
            {
                "rule_identity": "lighthouse-rule-8443",
                "protocol": "tcp",
                "port": 8443,
                "argv": [
                    "tccli",
                    "lighthouse",
                    "DescribeFirewallRules",
                    "--InstanceId",
                    "lhins-test",
                    "--region",
                    "ap-shanghai",
                ],
            }
        ],
    }
    validation.write_text(
        json.dumps(
            {
                "schema": "costflow.public_8443_reopen_validation.v1",
                "mode": "provider_read_only",
                "exit_code": 0,
                "public_rule_identities": ["lighthouse-rule-8443"],
                "protocol": "tcp",
                "port": 8443,
                "command_set_sha256": deploy._canonical_sha256(operations),
                "original_public_rules_sha256": "e" * 64,
                "validated_at": "2026-07-14T01:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    evidence = tmp_path / "public-8443-reopen-plan.json"
    evidence.write_text(
        json.dumps(
            {
                "schema": "costflow.public_8443_reopen_plan.v1",
                "scope": "public_8443_only",
                "public_rule_identities": ["lighthouse-rule-8443"],
                "operations": operations,
                "internal_container_changes": [],
                "validation_artifact": {
                    "path": validation.name,
                    "sha256": _sha256(validation),
                },
            }
        ),
        encoding="utf-8",
    )
    return evidence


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


def test_apply_requires_complete_rollback_binding_before_remote_inspection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text("PHASE9_PROD_DB_DSN=postgresql://prod\n", encoding="utf-8")
    inspected = False

    def forbidden_build_plan(*_args, **_kwargs):
        nonlocal inspected
        inspected = True
        raise AssertionError("remote inspection must not start")

    monkeypatch.setattr(deploy, "build_plan", forbidden_build_plan)

    with pytest.raises(SystemExit, match="cutover-run-id"):
        deploy.main(
            [
                "--path",
                str(env_path),
                "--target",
                "prod",
                "--apply",
                "--json-out",
                str(tmp_path / "deploy.json"),
            ]
        )

    assert inspected is False


def test_apply_rejects_report_path_that_aliases_rollback_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text("PHASE9_PROD_DB_DSN=postgresql://prod\n", encoding="utf-8")
    reopen = _write_public_reopen_evidence(tmp_path)
    shared_out = tmp_path / "shared.json"
    inspected = False

    def forbidden_build_plan(*_args, **_kwargs):
        nonlocal inspected
        inspected = True
        raise AssertionError("remote inspection must not start")

    monkeypatch.setattr(deploy, "build_plan", forbidden_build_plan)

    with pytest.raises(ValueError, match="must be different"):
        deploy.main(
            [
                "--path",
                str(env_path),
                "--target",
                "prod",
                "--apply",
                "--cutover-run-id",
                "cutover-2.2.2-001",
                "--operator-identity",
                "release-operator",
                "--public-8443-reopen-evidence",
                str(reopen),
                "--rollback-evidence-out",
                str(shared_out),
                "--json-out",
                str(shared_out),
            ]
        )

    assert inspected is False


def test_apply_preserves_hash_bound_source_and_exact_rollback_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reopen = _write_public_reopen_evidence(tmp_path)
    rollback_out = tmp_path / "business-api-rollback.json"
    events: list[str] = []
    source_archive_sha256 = "a" * 64

    def fake_ssh(_values, command: str, *, timeout: int = 60):
        events.append(f"ssh:{command}")
        stdout = source_archive_sha256 + "\n" if "sha256sum" in command else ""
        return subprocess.CompletedProcess(["ssh"], 0, stdout=stdout, stderr="")

    monkeypatch.setattr(deploy, "_ssh", fake_ssh)
    monkeypatch.setattr(
        deploy,
        "_copy_remote_file",
        lambda _values, source, dest: events.append(f"copy:{source}->{dest}"),
    )
    monkeypatch.setattr(
        deploy,
        "_sync_business_api_dir",
        lambda _values: events.append("sync:business_api"),
    )
    monkeypatch.setattr(
        deploy,
        "_upload_text",
        lambda _values, _text, path: events.append(f"upload:{path}"),
    )
    values = {
        "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
        "PHASE9_SSH_HOST": "server.example",
        "PHASE9_SSH_USER": "operator",
        "PHASE9_SSH_KEY_PATH": str(tmp_path / "id_ed25519"),
    }
    plan = {
        "server_dir": "/srv/supabase/docker",
        "env_path": "/srv/supabase/docker/.env",
        "compose_path": "/srv/supabase/docker/docker-compose.yml",
        "kong_path": "/srv/supabase/docker/volumes/api/kong.yml",
        "env_changed": True,
        "compose_changed": True,
        "kong_changed": True,
        "env_new": "MIN_CLIENT_VERSION=2.2.2\n",
        "compose_new": "services: {}\n",
        "kong_new": "_format_version: '2.1'\n",
    }

    steps, rollback = deploy.apply_plan(
        values,
        plan,
        cutover_run_id="cutover-2.2.2-001",
        operator_identity="release-operator",
        public_8443_reopen_evidence=reopen,
        rollback_evidence_out=rollback_out,
        generated_at=datetime(2026, 7, 14, 2, 0, tzinfo=UTC),
    )

    assert steps
    assert rollback_out.is_file()
    assert rollback["schema"] == "costflow.business_api_deploy_rollback.v1"
    assert rollback["ready"] is True
    assert rollback["cutover_run_id"] == "cutover-2.2.2-001"
    assert rollback["prior_business_api"]["sha256"] == source_archive_sha256
    assert rollback["public_8443_reopen_evidence"]["sha256"] == _sha256(reopen)
    assert "phase9_full_cloud_cutover_rollback.py" in " ".join(
        rollback["commands"]["database_cutover_rollback"]
    )
    assert "business_api" in rollback["commands"]["restore_remote_shell"]
    assert "docker compose" in rollback["commands"]["restart_remote_shell"]
    assert "phase9_business_api_smoke.py" in " ".join(
        rollback["commands"]["smoke_local"]
    )
    assert events.index("sync:business_api") > next(
        index for index, item in enumerate(events) if "sha256sum" in item
    )
    assert events.index("sync:business_api") > max(
        index for index, item in enumerate(events) if item.startswith("copy:")
    )


def test_apply_rejects_existing_rollback_evidence_before_remote_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reopen = _write_public_reopen_evidence(tmp_path)
    rollback_out = tmp_path / "business-api-rollback.json"
    rollback_out.write_text("immutable", encoding="utf-8")
    mutated = False

    def forbidden(*_args, **_kwargs):
        nonlocal mutated
        mutated = True
        raise AssertionError("remote mutation must not start")

    monkeypatch.setattr(deploy, "_ssh", forbidden)

    with pytest.raises(ValueError, match="refusing to overwrite immutable rollback evidence"):
        deploy.apply_plan(
            {"PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker"},
            {
                "server_dir": "/srv/supabase/docker",
                "env_path": "/srv/supabase/docker/.env",
                "compose_path": "/srv/supabase/docker/docker-compose.yml",
                "kong_path": "/srv/supabase/docker/kong.yml",
                "env_changed": False,
                "compose_changed": False,
                "kong_changed": False,
                "env_new": "",
                "compose_new": "",
                "kong_new": "",
            },
            cutover_run_id="cutover-2.2.2-001",
            operator_identity="release-operator",
            public_8443_reopen_evidence=reopen,
            rollback_evidence_out=rollback_out,
        )

    assert mutated is False


def test_cloud_cutover_runbook_documents_hash_bound_application_rollback() -> None:
    runbook = (ROOT / "docs" / "CLOUD_CUTOVER_RUNBOOK.md").read_text(
        encoding="utf-8"
    )

    assert "costflow.business_api_deploy_rollback.v1" in runbook
    assert "cutover_run_id" in runbook
    assert "prior business_api source archive SHA-256" in runbook
    assert "validated public-8443 reopen evidence" in runbook
    assert "database rollback" in runbook
    assert "restore/restart/smoke" in runbook
