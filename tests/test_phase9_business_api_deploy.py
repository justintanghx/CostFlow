from __future__ import annotations

import hashlib
import json
import shlex
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_business_api_deploy as deploy  # noqa: E402
import production_deploy_gate as deploy_gate  # noqa: E402
from phase9_business_api_deploy import (  # noqa: E402
    _compose_patched,
    _deploy_env_updates,
    _kong_patched,
    _mask_sensitive_diff,
    _upsert_env_lines,
)

CURRENT_IMAGE = "sha256:" + "a" * 64
ROLLBACK_IMAGE = "sha256:" + "b" * 64
BACKUP_TARGET = "9" * 64


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _migration_ledger_stdout(
    contracts: tuple[dict[str, str], ...] | None = None,
) -> str:
    selected = contracts or deploy._migration_contracts()
    return "".join(
        f"{contract['version']}|{contract['filename']}|{contract['ledger_sha256']}\n"
        for contract in selected
    )


def _migration_schema_stdout() -> str:
    tokens = sorted(set().union(*deploy._MIGRATION_SCHEMA_TOKENS.values()))
    return (
        "\n".join(tokens)
        + "\n"
        + "generated_definitions|"
        + json.dumps(deploy._MIGRATION_043_GENERATED_EXPRESSIONS, sort_keys=True)
        + "\nindex_definitions|"
        + json.dumps(deploy._MIGRATION_043_INDEX_DEFINITIONS, sort_keys=True)
        + "\n"
    )


def _vendor_upgrade_stdout(*, legacy_null_count: int = 0) -> str:
    return json.dumps(
        {
            "schema": "costflow.vendor_match_key_upgrade.v1",
            "algorithm": "python.str.casefold.v1",
            "batch_size": 1000,
            "legacy_null_count": legacy_null_count,
            "updated_count": legacy_null_count,
            "verified_row_count": 3,
            "remaining_null_count": 0,
            "mismatch_count": 0,
            "verification_sha256": "a" * 64,
            "resolution_coverage": {
                "active_identity_count": 3,
                "current_resolution_count": 3,
                "missing_resolution_count": 0,
                "duplicate_resolution_count": 0,
                "stale_batch_count": 0,
                "stale_revision_count": 0,
                "missing_match_key_count": 0,
                "authority": "active_leaf_source_identity",
                "verified": True,
            },
            "verified": True,
        }
    )


def _write_business_scenario(
    tmp_path: Path,
    *,
    archive: Path,
    commit: str,
    tree: str,
) -> tuple[Path, dict[str, str]]:
    binding = {
        "release_version": "2.2.2",
        "commit": commit,
        "tree": tree,
        "source_archive_path": str(archive.resolve()),
        "source_archive_sha256": _sha256(archive),
        "migration_ledger_hash": "c" * 64,
        "canonical_snapshot_sha256": "d" * 64,
        "fixture_manifest_sha256": "e" * 64,
        "runtime_manifest_sha256": "f" * 64,
        "oracle_profile_hash": "1" * 64,
        "database_fingerprint": "2" * 64,
    }
    path = tmp_path / "business-scenario.json"
    path.write_text(json.dumps({"release_identity": binding}), encoding="utf-8")
    return path, binding


def _write_production_backup_evidence(
    tmp_path: Path,
    *,
    binding: dict[str, str],
) -> Path:
    path = tmp_path / "production-prewrite-backup.json"
    backups = {
        name: {
            "reference": f"immutable://costflow/{name}",
            "bytes": index + 1,
            "sha256": f"{index + 3:x}" * 64,
            "readback_verified": True,
        }
        for index, name in enumerate(sorted(deploy._PRODUCTION_BACKUP_COMPONENTS))
    }
    path.write_text(
        json.dumps(
            {
                "schema": deploy.PRODUCTION_PREWRITE_BACKUP_SCHEMA,
                "release_version": "2.2.2",
                "binding": binding,
                "backups": backups,
                "production_identity_sha256": "a" * 64,
                "captured_at": "2026-07-14T01:30:00+00:00",
                "ready": True,
            }
        ),
        encoding="utf-8",
    )
    return path


def _write_deploy_gate(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "production-deploy-gate.json"
    payload = {
        "schema": deploy_gate.SCHEMA,
        "captured_at": "2026-07-14T01:55:00+00:00",
        "root_total_bytes": 40 * 1024**3,
        "root_free_bytes": 23 * 1024**3,
        "root_usage_percent": 43,
        "projected_deploy_bytes": 2 * 1024**3,
        "projected_post_deploy_free_bytes": 21 * 1024**3,
        "backup_dir_bytes": 200 * 1024**2,
        "backups": {
            "hourly": {
                "kind": "export",
                "target_sha256": BACKUP_TARGET,
                "completed_at": "2026-07-14T01:00:00+00:00",
                "reference": "/opt/costflow/backups/hourly/current.dump",
                "bytes": 123,
                "sha256": "4" * 64,
                "readback_verified": True,
                "complete": True,
            },
            "daily_secondary": {
                "kind": "export",
                "target_sha256": BACKUP_TARGET,
                "completed_at": "2026-07-13T01:30:00+00:00",
                "reference": "onedrive:CostFlow/daily/current.dump",
                "bytes": 456,
                "sha256": "5" * 64,
                "readback_verified": True,
                "complete": True,
            },
        },
        "images": {
            "current": [CURRENT_IMAGE],
            "rollback": [ROLLBACK_IMAGE],
            "installed": [CURRENT_IMAGE, ROLLBACK_IMAGE],
        },
        "service_images": dict.fromkeys(deploy._MANAGED_PRODUCTION_SERVICES, CURRENT_IMAGE),
        "rollback_service_images": dict.fromkeys(
            deploy._MANAGED_PRODUCTION_SERVICES, ROLLBACK_IMAGE
        ),
        "ready": True,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path, _sha256(path)


def _deploy_gate_kwargs(tmp_path: Path) -> dict[str, object]:
    path, digest = _write_deploy_gate(tmp_path)
    return {
        "production_deploy_gate": path,
        "expected_production_deploy_gate_sha256": digest,
        "expected_backup_target_sha256": BACKUP_TARGET,
        "expected_current_image_ids": {CURRENT_IMAGE},
        "expected_rollback_image_ids": {ROLLBACK_IMAGE},
        "expected_business_image_id": CURRENT_IMAGE,
        "expected_business_rollback_image_id": ROLLBACK_IMAGE,
    }


def _loaded_gate_summary() -> dict[str, object]:
    return {
        "images": {"current": [CURRENT_IMAGE], "rollback": [ROLLBACK_IMAGE]},
        "sha256": "8" * 64,
        "captured_at": "2026-07-14T01:55:00+00:00",
    }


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
    assert (
        'BUSINESS_API_TRUSTED_PROXY_IPS: "${BUSINESS_API_TRUSTED_PROXY_IPS:-172.18.0.3}"' in patched
    )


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
    assert (
        'BUSINESS_API_TRUSTED_PROXY_IPS: "${BUSINESS_API_TRUSTED_PROXY_IPS:-172.18.0.3}"' in patched
    )
    assert patched.count("  business_api:\n") == 1
    assert _compose_patched(patched) == patched


def test_compose_patch_normalizes_existing_wrong_business_api_proxy_value():
    original = """
services:
  business_api:
    environment:
      BUSINESS_API_TRUSTED_PROXY_IPS: "172.18.0.30"
""".lstrip()

    patched = _compose_patched(original)

    assert 'BUSINESS_API_TRUSTED_PROXY_IPS: "172.18.0.30"' not in patched
    assert (
        'BUSINESS_API_TRUSTED_PROXY_IPS: "${BUSINESS_API_TRUSTED_PROXY_IPS:-172.18.0.3}"' in patched
    )
    assert _compose_patched(patched) == patched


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
    assert "    connect_timeout: 60000\n" in patched
    assert "    read_timeout: 900000\n" in patched
    assert "    write_timeout: 900000\n" in patched
    assert "        request_buffering: false\n" in patched
    assert "        response_buffering: false\n" in patched


def test_kong_patch_repairs_existing_business_api_route_in_place():
    original = """
services:
  - name: costflow-business-api
    url: http://business_api:8080/
    connect_timeout: 1000
    routes:
      - name: costflow-business-api-route
        strip_path: true
        paths:
          - /business-api
  - name: auth-v1-open
    url: http://auth:9999/verify
""".lstrip()
    patched = _kong_patched(original)
    assert patched.count("  - name: costflow-business-api\n") == 1
    assert "    connect_timeout: 60000\n" in patched
    assert "    read_timeout: 900000\n" in patched
    assert "    write_timeout: 900000\n" in patched
    assert "        request_buffering: false\n" in patched
    assert "        response_buffering: false\n" in patched
    assert "  - name: auth-v1-open\n" in patched
    assert _kong_patched(patched) == patched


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
    assert updates["BUSINESS_API_TRUSTED_PROXY_IPS"] == "172.18.0.3"
    assert updates["DIAGNOSTICS_RETENTION_DAYS"] == "180"
    assert updates["AUDIT_RETENTION_DAYS"] == "3650"


def test_trusted_proxy_boundary_is_a_fail_closed_ingress_and_kong_subshell():
    command = deploy._trusted_proxy_topology_command("compose -f docker-compose.yml")
    snippet = deploy.NGINX_FORWARDING_SNIPPET.read_text(encoding="utf-8")

    assert command.startswith("(set -eu; ")
    assert command.endswith(")")
    assert deploy.PRODUCTION_NGINX_SITE_PATH in command
    assert "nginx -t" in command
    assert 'test "$all_xff_count" -gt 0' in command
    assert 'test "$exact_xff_count" -eq "$all_xff_count"' in command
    assert "proxy_add_x_forwarded_for" in command
    assert "remote_addr" in command
    assert "config --format json" in command
    assert "services.get" in command
    assert "business_api" in command
    assert "python3 -c" in command
    assert "trusted-proxy-ready" in command
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in snippet
    assert "proxy_add_x_forwarded_for" not in snippet


def test_trusted_proxy_boundary_executes_with_real_bash_command_substitution(tmp_path, monkeypatch):
    token = hashlib.sha256(str(tmp_path).encode("utf-8")).hexdigest()[:12]
    nginx_path = f"/tmp/costflow-proxy-boundary-{token}.conf"
    monkeypatch.setattr(deploy, "PRODUCTION_NGINX_SITE_PATH", nginx_path)
    command = deploy._trusted_proxy_topology_command("compose -f docker-compose.yml")
    script = f"""
set -eu
trap 'rm -f {nginx_path}' EXIT
printf '%s\n' 'proxy_set_header X-Forwarded-For $remote_addr;' > {nginx_path}
nginx() {{ return 0; }}
sudo() {{ test "$1" = "-n"; shift; "$@"; }}
docker() {{
    if [ "$1" = "compose" ] && [ "$4" = "config" ]; then
        test "$5" = "--format"
        test "$6" = "json"
        if [ "$PROXY_MODE" = "ready" ]; then
            printf '%s\n' '{{"services":{{"business_api":{{"environment":{{"BUSINESS_API_TRUSTED_PROXY_IPS":"172.18.0.3"}}}}}}}}'
        else
            printf '%s\n' '{{"services":{{"business_api":{{"environment":{{"BUSINESS_API_TRUSTED_PROXY_IPS":"172.18.0.30"}}}},"other":{{"environment":{{"BUSINESS_API_TRUSTED_PROXY_IPS":"172.18.0.3"}}}}}}}}'
        fi
        return 0
    fi
    if [ "$1" = "compose" ] && [ "$4" = "ps" ]; then
        test "$5" = "-q"
        test "$6" = "kong"
        printf '%s\n' 'kong-container'
        return 0
    fi
    if [ "$1" = "inspect" ]; then
        test "$4" = "kong-container"
        printf '%s\n' '172.18.0.3'
        return 0
    fi
    return 97
}}
PROXY_MODE=ready
{command}
PROXY_MODE=wrong
export PROXY_MODE
export -f nginx sudo docker
if bash -c {shlex.quote(command)}; then
    exit 88
fi
"""
    shell_command = (
        ["wsl.exe", "-e", "bash", "-c", script]
        if sys.platform == "win32"
        else ["bash", "-c", script]
    )
    try:
        completed = subprocess.run(
            shell_command,
            check=False,
            capture_output=True,
            timeout=30,
        )
    except FileNotFoundError:
        pytest.skip("bash is unavailable for the real shell boundary check")

    stderr = completed.stderr.decode("utf-8", errors="replace")
    stdout = completed.stdout.decode("utf-8", errors="replace")
    assert completed.returncode == 0, stderr
    assert stdout.strip() == "trusted-proxy-ready"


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


def test_default_dry_run_is_offline_and_never_inspects_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text(
        "\n".join(
            [
                "PHASE9_SERVER_SUPABASE_DIR=/srv/supabase/docker",
                "PHASE9_SERVER_COMPOSE_FILE=docker-compose.yml",
                "PHASE9_KONG_YML_PATH=volumes/api/kong.yml",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    report_path = tmp_path / "deploy-plan.json"

    def forbidden(*_args, **_kwargs):
        raise AssertionError("dry-run must not inspect or mutate a remote host")

    monkeypatch.setattr(deploy, "_ssh", forbidden)
    monkeypatch.setattr(deploy, "_read_remote_text", forbidden)
    monkeypatch.setattr(deploy, "build_plan", forbidden)

    assert (
        deploy.main(
            [
                "--path",
                str(env_path),
                "--json-out",
                str(report_path),
            ]
        )
        == 0
    )

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["mode"] == "dry-run"
    assert report["target"] == "prod"
    assert report["plan"]["schema"] == "costflow.business_api_deploy_plan.v2"
    assert report["plan"]["remote_inspection_performed"] is False
    assert report["plan"]["remote_mutation_performed"] is False


def test_min_client_floor_dry_run_is_local_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text("", encoding="utf-8")
    prepared_path = tmp_path / "prepared.json"
    feed_path = tmp_path / "feed-readback.json"
    prepared_path.write_text("{}", encoding="utf-8")
    feed_path.write_text("{}", encoding="utf-8")
    output = tmp_path / "floor-plan.json"
    binding = {"commit": "a" * 40}

    monkeypatch.setattr(
        deploy,
        "_load_feed_promotion_binding",
        lambda **_kwargs: (
            {"binding": binding},
            {
                "feed_readback": {
                    "release_version": "2.2.2",
                    "sha256": "b" * 64,
                    "cache_bypassed": True,
                    "download_ready": True,
                }
            },
        ),
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("MIN_CLIENT_VERSION dry-run must not inspect production")

    monkeypatch.setattr(deploy, "_ssh", forbidden)
    monkeypatch.setattr(deploy, "_read_remote_text", forbidden)

    assert (
        deploy.main(
            [
                "--path",
                str(env_path),
                "--promote-min-client-floor",
                "--prepared-manifest",
                str(prepared_path),
                "--feed-promotion-readback",
                str(feed_path),
                "--json-out",
                str(output),
            ]
        )
        == 0
    )

    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["schema"] == "costflow.min_client_floor_plan.v1"
    assert report["production_untouched"] is True
    assert report["requested"] == {
        "before": "2.2.1",
        "after": "2.2.2",
        "restart_service": "business_api",
    }


def test_min_client_floor_apply_changes_only_after_feed_and_reads_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared_path = tmp_path / "prepared.json"
    feed_path = tmp_path / "feed-readback.json"
    prepared_path.write_text("{}", encoding="utf-8")
    feed_path.write_text('{"feed":"ready"}', encoding="utf-8")
    binding = {"release_version": "2.2.2", "commit": "a" * 40}
    feed = {
        "feed_readback": {
            "release_version": "2.2.2",
            "sha256": "b" * 64,
            "cache_bypassed": True,
            "download_ready": True,
            "verified_at": "2026-07-19T01:00:00+00:00",
        }
    }
    monkeypatch.setattr(
        deploy,
        "_load_feed_promotion_binding",
        lambda **_kwargs: ({"binding": binding}, feed),
    )
    remote_state = {
        "env": (
            f"ANON_KEY=secret\nCOSTFLOW_BUSINESS_IMAGE={CURRENT_IMAGE}\n"
            "MIN_CLIENT_VERSION=2.2.1\n"
        ),
    }
    events: list[str] = []
    ssh_commands: list[str] = []

    def read_remote(_values, _path):
        events.append("read-env")
        return remote_state["env"]

    def copy_remote(_values, _source, _destination):
        events.append("backup-env")

    def upload_remote(_values, text, _path):
        events.append("upload-env")
        remote_state["env"] = text

    def run_ssh(_values, command, *, timeout):
        ssh_commands.append(command)
        if "image inspect --format" in command:
            stdout = CURRENT_IMAGE + "\n"
        elif "inspect --format '{{json .}}'" in command:
            stdout = json.dumps(
                {
                    "Image": CURRENT_IMAGE,
                    "State": {"Running": True},
                    "HostConfig": {
                        "LogConfig": {
                            "Type": "json-file",
                            "Config": {"max-size": "10m", "max-file": "3"},
                        }
                    },
                }
            )
        elif "trusted-proxy-ready" in command:
            events.append("proxy-preflight")
            stdout = "trusted-proxy-ready\n"
        elif "force-recreate" in command:
            events.append("restart")
            stdout = ""
        elif "printenv MIN_CLIENT_VERSION" in command:
            events.append("container-readback")
            stdout = "2.2.2\n"
        elif "printenv BUSINESS_API_TRUSTED_PROXY_IPS" in command:
            events.append("proxy-readback")
            stdout = "172.18.0.3\n"
        else:
            stdout = ""
        return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")

    report = deploy.promote_min_client_floor(
        {
            "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
            "PHASE9_SERVER_COMPOSE_FILE": "docker-compose.yml",
            "PHASE9_COSTFLOW_BUSINESS_IMAGE": CURRENT_IMAGE,
        },
        prepared_manifest_path=prepared_path,
        feed_promotion_readback_path=feed_path,
        operator_identity="release-operator",
        business_api_base_url="https://api.costflowx.com/business-api",
        production_deploy_gate=_loaded_gate_summary(),
        expected_business_image_id=CURRENT_IMAGE,
        read_remote=read_remote,
        copy_remote=copy_remote,
        upload_remote=upload_remote,
        run_ssh=run_ssh,
        public_readback=lambda _url: "2.2.2",
    )

    assert events[:4] == ["read-env", "proxy-preflight", "backup-env", "upload-env"]
    assert any("--no-build --pull never --force-recreate" in item for item in ssh_commands)
    assert not any(" up -d --build " in item for item in ssh_commands)
    assert report["schema"] == "costflow.min_client_floor_promotion.v1"
    assert report["ready"] is True
    assert report["binding"] == binding
    assert report["min_client_floor"] == {
        "before": "2.2.1",
        "requested": "2.2.2",
        "remote_env_readback": "2.2.2",
        "business_api_readback": "2.2.2",
        "trusted_proxy_verified": True,
        "changed_after_feed_readback": True,
        "service_restart_readback": True,
    }
    assert "secret" not in json.dumps(report)


def test_min_client_floor_failure_restores_prior_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared_path = tmp_path / "prepared.json"
    feed_path = tmp_path / "feed-readback.json"
    prepared_path.write_text("{}", encoding="utf-8")
    feed_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        deploy,
        "_load_feed_promotion_binding",
        lambda **_kwargs: (
            {"binding": {"release_version": "2.2.2"}},
            {
                "feed_readback": {
                    "release_version": "2.2.2",
                    "verified_at": "2026-07-19T01:00:00+00:00",
                }
            },
        ),
    )
    original = (
        f"COSTFLOW_BUSINESS_IMAGE={CURRENT_IMAGE}\n"
        "MIN_CLIENT_VERSION=2.2.1\nPRIVATE_VALUE=must-not-leak\n"
    )
    remote_state = {"env": original}
    uploads: list[str] = []
    restarts = 0

    def upload_remote(_values, text, _path):
        uploads.append(text)
        remote_state["env"] = text

    def run_ssh(_values, command, *, timeout):
        nonlocal restarts
        if "image inspect --format" in command:
            return subprocess.CompletedProcess([], 0, stdout=CURRENT_IMAGE + "\n", stderr="")
        if "inspect --format '{{json .}}'" in command:
            return subprocess.CompletedProcess(
                [],
                0,
                stdout=json.dumps(
                    {
                        "Image": CURRENT_IMAGE,
                        "State": {"Running": True},
                        "HostConfig": {
                            "LogConfig": {
                                "Type": "json-file",
                                "Config": {"max-size": "10m", "max-file": "3"},
                            }
                        },
                    }
                ),
                stderr="",
            )
        if "trusted-proxy-ready" in command:
            return subprocess.CompletedProcess([], 0, stdout="trusted-proxy-ready\n", stderr="")
        if "force-recreate" in command:
            restarts += 1
        if "printenv MIN_CLIENT_VERSION" in command:
            stdout = "2.2.2\n"
        elif "printenv BUSINESS_API_TRUSTED_PROXY_IPS" in command:
            stdout = "172.18.0.3\n"
        else:
            stdout = ""
        return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")

    with pytest.raises(RuntimeError, match="readback mismatch"):
        deploy.promote_min_client_floor(
            {
                "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
                "PHASE9_SERVER_COMPOSE_FILE": "docker-compose.yml",
                "PHASE9_COSTFLOW_BUSINESS_IMAGE": CURRENT_IMAGE,
            },
            prepared_manifest_path=prepared_path,
            feed_promotion_readback_path=feed_path,
            operator_identity="release-operator",
            business_api_base_url="https://api.costflowx.com/business-api",
            production_deploy_gate=_loaded_gate_summary(),
            expected_business_image_id=CURRENT_IMAGE,
            read_remote=lambda _values, _path: remote_state["env"],
            copy_remote=lambda _values, _source, _destination: None,
            upload_remote=upload_remote,
            run_ssh=run_ssh,
            public_readback=lambda _url: "2.2.1",
        )

    assert uploads[-1] == original
    assert remote_state["env"] == original
    assert restarts == 2


def test_apply_rejects_non_production_target_before_remote_inspection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text("PHASE9_STAGING_DB_DSN=postgresql://staging\n", encoding="utf-8")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("non-production apply must fail before remote inspection")

    monkeypatch.setattr(deploy, "build_plan", forbidden)

    with pytest.raises(SystemExit, match="only supports --target prod"):
        deploy.main(
            [
                "--path",
                str(env_path),
                "--target",
                "staging",
                "--apply",
            ]
        )


def test_release_source_binding_requires_clean_exact_checkout_and_archive(
    tmp_path: Path,
) -> None:
    archive = tmp_path / "source.zip"
    archive.write_bytes(b"release source")
    commit = "a" * 40
    tree = "b" * 40
    business_scenario, expected_binding = _write_business_scenario(
        tmp_path,
        archive=archive,
        commit=commit,
        tree=tree,
    )

    def clean_git_output(args: list[str]) -> str:
        return {
            ("rev-parse", "HEAD"): commit,
            ("rev-parse", "HEAD^{tree}"): tree,
            ("status", "--porcelain"): "",
        }[tuple(args)]

    binding = deploy._validate_release_source_binding(
        expected_commit=commit,
        expected_tree=tree,
        source_archive=archive,
        expected_source_archive_sha256=_sha256(archive),
        business_scenario=business_scenario,
        git_output=clean_git_output,
    )

    assert binding == expected_binding

    def dirty_git_output(args: list[str]) -> str:
        if args == ["status", "--porcelain"]:
            return " M tracked.py"
        return clean_git_output(args)

    with pytest.raises(ValueError, match="clean exact-H checkout"):
        deploy._validate_release_source_binding(
            expected_commit=commit,
            expected_tree=tree,
            source_archive=archive,
            expected_source_archive_sha256=_sha256(archive),
            business_scenario=business_scenario,
            git_output=dirty_git_output,
        )


def test_deploy_prebuilt_restart_and_readback_are_all_required(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binding = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": str(tmp_path / "source.zip"),
        "source_archive_sha256": "c" * 64,
        "source_archive_bytes": 123,
    }
    plan = {
        "server_dir": "/srv/supabase/docker",
        "compose_path": "/srv/supabase/docker/docker-compose.yml",
    }
    commands: list[str] = []

    def fake_ssh(_values, command: str, *, timeout: int = 60):
        commands.append(command)
        if "config --services" in command:
            stdout = "business_api\nprojection_job_executor\ndiagnostics_retention\nkong\n"
        elif "trusted-proxy-ready" in command:
            stdout = "trusted-proxy-ready\n"
        elif "select migration_version" in command:
            stdout = _migration_ledger_stdout()
        elif "information_schema.columns" in command:
            stdout = _migration_schema_stdout()
        elif "business_api.vendor_match_key_upgrade" in command:
            stdout = _vendor_upgrade_stdout(legacy_null_count=2)
        elif (
            f"cat /srv/supabase/docker/business_api/{deploy._RELEASE_BINDING_REMOTE_NAME}"
            in command
        ):
            stdout = json.dumps(binding)
        elif "docker inspect" in command:
            stdout = "\n".join(
                [
                    json.dumps(
                        {
                            "Id": "container-business",
                            "Image": CURRENT_IMAGE,
                            "Config": {
                                "Labels": {
                                    "com.docker.compose.service": "business_api",
                                },
                                "Env": ["BUSINESS_API_TRUSTED_PROXY_IPS=172.18.0.3"],
                            },
                            "State": {"Running": True},
                            "HostConfig": {
                                "LogConfig": {
                                    "Type": "json-file",
                                    "Config": {"max-size": "10m", "max-file": "3"},
                                }
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "Id": "container-projection",
                            "Image": CURRENT_IMAGE,
                            "Config": {
                                "Labels": {
                                    "com.docker.compose.service": "projection_job_executor",
                                }
                            },
                            "State": {"Running": True},
                            "HostConfig": {
                                "LogConfig": {
                                    "Type": "json-file",
                                    "Config": {"max-size": "10m", "max-file": "3"},
                                }
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "Id": "container-retention",
                            "Image": CURRENT_IMAGE,
                            "Config": {
                                "Labels": {
                                    "com.docker.compose.service": "diagnostics_retention",
                                }
                            },
                            "State": {"Running": True},
                            "HostConfig": {
                                "LogConfig": {
                                    "Type": "json-file",
                                    "Config": {"max-size": "10m", "max-file": "3"},
                                }
                            },
                        }
                    ),
                ]
            )
        else:
            stdout = ""
        return subprocess.CompletedProcess(["ssh"], 0, stdout=stdout, stderr="")

    monkeypatch.setattr(deploy, "_ssh", fake_ssh)

    steps, readback = deploy._deploy_restart_readback(
        {},
        plan,
        release_source_binding=binding,
        expected_business_image_id=CURRENT_IMAGE,
    )

    assert [step.name for step in steps] == [
        "verify:compose",
        "verify:trusted-proxy-topology",
        "migration:apply-042-044",
        "migration:readback",
        "deploy:quiesce-business-api",
        "upgrade:vendor-match-keys",
        "deploy:restart",
        "readback:trusted-proxy-topology",
        "readback:vendor-match-keys",
        "evidence:local-release-source",
        "readback:containers",
    ]
    assert not any(" build " in item or "--build" in item for item in commands)
    assert any(
        " up -d --no-deps --no-build --pull never business_api "
        "projection_job_executor diagnostics_retention" in item
        for item in commands
    )
    assert any(" restart kong" in item for item in commands)
    assert readback["release_source"] == binding
    assert readback["migration"]["verified"] is True
    assert readback["migration"]["ordered_versions"] == ["042", "043", "044"]
    assert readback["migration"]["schema_identity_count"] == 29
    assert readback["vendor_match_key_upgrade"]["before_restart"]["updated_count"] == 2
    assert set(readback["services"]) == set(deploy._MANAGED_PRODUCTION_SERVICES)
    assert all(item["running"] is True for item in readback["services"].values())
    assert readback["trusted_proxy_verified"] is True
    assert readback["services"]["business_api"]["trusted_proxy_verified"] is True
    assert readback["services"]["diagnostics_retention"]["trusted_proxy_verified"] is False


def test_migration_readback_rejects_missing_044_ledger() -> None:
    contracts = deploy._migration_contracts()

    with pytest.raises(RuntimeError, match="ordered migration ledger"):
        deploy._parse_migration_readback(
            ledger_stdout=_migration_ledger_stdout(contracts[:2]),
            schema_stdout=_migration_schema_stdout(),
            contracts=contracts,
        )


def test_migration_readback_rejects_wrong_043_generated_expression() -> None:
    altered = dict(deploy._MIGRATION_043_GENERATED_EXPRESSIONS)
    altered["contract_match_code"] = "lower(recognized_cost_code)"
    schema_stdout = _migration_schema_stdout().replace(
        json.dumps(deploy._MIGRATION_043_GENERATED_EXPRESSIONS, sort_keys=True),
        json.dumps(altered, sort_keys=True),
    )

    with pytest.raises(RuntimeError, match="generated expression identity"):
        deploy._parse_migration_readback(
            ledger_stdout=_migration_ledger_stdout(),
            schema_stdout=schema_stdout,
            contracts=deploy._migration_contracts(),
        )


def test_deploy_rejects_incomplete_vendor_resolution_coverage_before_readiness() -> None:
    payload = json.loads(_vendor_upgrade_stdout())
    payload["resolution_coverage"].update(
        {
            "current_resolution_count": 2,
            "missing_resolution_count": 1,
            "verified": False,
        }
    )

    with pytest.raises(RuntimeError, match="not verified"):
        deploy._parse_vendor_match_key_upgrade(json.dumps(payload))


def test_deploy_failure_reports_stage_and_hashes_without_remote_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_ssh(_values, command: str, *, timeout: int = 60):
        if "config --services" in command:
            return subprocess.CompletedProcess(
                ["ssh"],
                0,
                stdout="business_api\nprojection_job_executor\ndiagnostics_retention\n",
                stderr="",
            )
        if "trusted-proxy-ready" in command:
            return subprocess.CompletedProcess(
                ["ssh"], 0, stdout="trusted-proxy-ready\n", stderr=""
            )
        if "select migration_version" in command:
            return subprocess.CompletedProcess(
                ["ssh"],
                0,
                stdout=_migration_ledger_stdout(),
                stderr="",
            )
        if "information_schema.columns" in command:
            return subprocess.CompletedProcess(
                ["ssh"],
                0,
                stdout=_migration_schema_stdout(),
                stderr="",
            )
        if "base64 -d" in command:
            return subprocess.CompletedProcess(["ssh"], 0, stdout="", stderr="")
        return subprocess.CompletedProcess(
            ["ssh"],
            23,
            stdout="remote output with sensitive detail",
            stderr="remote stderr with sensitive detail",
        )

    monkeypatch.setattr(deploy, "_ssh", fake_ssh)

    with pytest.raises(RuntimeError) as captured:
        deploy._deploy_restart_readback(
            {},
            {
                "server_dir": "/srv/supabase/docker",
                "compose_path": "/srv/supabase/docker/docker-compose.yml",
            },
            release_source_binding={
                "commit": "a" * 40,
                "tree": "b" * 40,
                "source_archive_sha256": "c" * 64,
            },
            expected_business_image_id=CURRENT_IMAGE,
        )

    message = str(captured.value)
    assert "deploy:quiesce-business-api" in message
    assert "rc=23" in message
    assert "stdout_sha256=" in message
    assert "stderr_sha256=" in message
    assert "sensitive detail" not in message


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
    source_archive = tmp_path / "source.zip"
    source_archive.write_bytes(b"source")

    def fake_ssh(_values, command: str, *, timeout: int = 60):
        events.append(f"ssh:{command}")
        if "image inspect --format" in command:
            stdout = CURRENT_IMAGE + "\n"
        elif "sha256sum" in command:
            stdout = source_archive_sha256 + "\n"
        else:
            stdout = ""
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
    monkeypatch.setattr(
        deploy,
        "_deploy_restart_readback",
        lambda _values, _plan, *, release_source_binding, expected_business_image_id: (
            [deploy._step("deploy:mock", "pass", "mocked")],
            {
                "release_source": release_source_binding,
                "services": {
                    "business_api": {"running": True},
                    "diagnostics_retention": {"running": True},
                },
            },
        ),
    )
    values = {
        "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
        "PHASE9_SSH_HOST": "server.example",
        "PHASE9_SSH_USER": "operator",
        "PHASE9_SSH_KEY_PATH": str(tmp_path / "id_ed25519"),
        "PHASE9_COSTFLOW_BUSINESS_IMAGE": CURRENT_IMAGE,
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

    release_binding: dict[str, str] = {
        "release_version": "2.2.2",
        "commit": "b" * 40,
        "tree": "c" * 40,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": _sha256(source_archive),
        "migration_ledger_hash": "d" * 64,
        "canonical_snapshot_sha256": "e" * 64,
        "fixture_manifest_sha256": "f" * 64,
        "runtime_manifest_sha256": "1" * 64,
        "oracle_profile_hash": "2" * 64,
        "database_fingerprint": "3" * 64,
    }
    production_backup = _write_production_backup_evidence(
        tmp_path,
        binding=release_binding,
    )
    steps, rollback, deployment_readback = deploy.apply_plan(
        values,
        plan,
        cutover_run_id="cutover-2.2.2-001",
        operator_identity="release-operator",
        public_8443_reopen_evidence=reopen,
        production_backup_evidence=production_backup,
        rollback_evidence_out=rollback_out,
        release_source_binding=release_binding,
        generated_at=datetime(2026, 7, 14, 2, 0, tzinfo=UTC),
        **_deploy_gate_kwargs(tmp_path),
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
    assert rollback["trusted_proxy_security_overlay"]["expected_kong_ip"] == "172.18.0.3"
    assert len(rollback["trusted_proxy_security_overlay"]["sha256"]) == 64
    assert "trusted-proxy-security.override.yml" in rollback["commands"]["restore_remote_shell"]
    assert rollback["commands"]["restart_remote_shell"].count(" -f ") >= 2
    assert "trusted-proxy-ready" in rollback["commands"]["restart_remote_shell"]
    assert "printenv BUSINESS_API_TRUSTED_PROXY_IPS" in rollback["commands"]["restart_remote_shell"]
    restart_command = rollback["commands"]["restart_remote_shell"]
    first_preflight = restart_command.index("test -f /etc/nginx/sites-enabled")
    service_start = restart_command.index(" up -d --no-deps --no-build --pull never business_api")
    kong_restart = restart_command.index(" restart kong")
    second_postcheck = restart_command.index(
        "test -f /etc/nginx/sites-enabled",
        first_preflight + 1,
    )
    live_env_readback = restart_command.index("printenv BUSINESS_API_TRUSTED_PROXY_IPS")
    assert restart_command.startswith("set -eu && ")
    assert first_preflight < service_start < kong_restart < second_postcheck
    assert second_postcheck < live_env_readback
    assert "phase9_business_api_smoke.py" in " ".join(rollback["commands"]["smoke_local"])
    assert deployment_readback["release_source"] == release_binding
    assert "sync:business_api" not in events
    assert not any(deploy._RELEASE_BINDING_REMOTE_NAME in item for item in events)
    image_preflight = next(
        index for index, item in enumerate(events) if "image inspect --format" in item
    )
    first_remote_write = min(
        index
        for index, item in enumerate(events)
        if item.startswith(("copy:", "upload:"))
    )
    assert image_preflight < first_remote_write


def test_apply_rejects_existing_rollback_evidence_before_remote_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reopen = _write_public_reopen_evidence(tmp_path)
    rollback_out = tmp_path / "business-api-rollback.json"
    rollback_out.write_text("immutable", encoding="utf-8")
    source_archive = tmp_path / "source.zip"
    source_archive.write_bytes(b"source")
    release_binding: dict[str, str] = {
        "release_version": "2.2.2",
        "commit": "b" * 40,
        "tree": "c" * 40,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": _sha256(source_archive),
        "migration_ledger_hash": "d" * 64,
        "canonical_snapshot_sha256": "e" * 64,
        "fixture_manifest_sha256": "f" * 64,
        "runtime_manifest_sha256": "1" * 64,
        "oracle_profile_hash": "2" * 64,
        "database_fingerprint": "3" * 64,
    }
    production_backup = _write_production_backup_evidence(
        tmp_path,
        binding=release_binding,
    )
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
            production_backup_evidence=production_backup,
            rollback_evidence_out=rollback_out,
            release_source_binding=release_binding,
            **_deploy_gate_kwargs(tmp_path),
        )

    assert mutated is False


def test_apply_rejects_incomplete_production_backup_before_remote_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reopen = _write_public_reopen_evidence(tmp_path)
    rollback_out = tmp_path / "business-api-rollback.json"
    source_archive = tmp_path / "source.zip"
    source_archive.write_bytes(b"source")
    release_binding: dict[str, str] = {
        "release_version": "2.2.2",
        "commit": "b" * 40,
        "tree": "c" * 40,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": _sha256(source_archive),
        "migration_ledger_hash": "d" * 64,
        "canonical_snapshot_sha256": "e" * 64,
        "fixture_manifest_sha256": "f" * 64,
        "runtime_manifest_sha256": "1" * 64,
        "oracle_profile_hash": "2" * 64,
        "database_fingerprint": "3" * 64,
    }
    production_backup = _write_production_backup_evidence(
        tmp_path,
        binding=release_binding,
    )
    payload = json.loads(production_backup.read_text(encoding="utf-8"))
    payload["backups"].pop("database")
    production_backup.write_text(json.dumps(payload), encoding="utf-8")
    mutated = False

    def forbidden(*_args, **_kwargs):
        nonlocal mutated
        mutated = True
        raise AssertionError("remote mutation must not start")

    monkeypatch.setattr(deploy, "_ssh", forbidden)

    with pytest.raises(ValueError, match="must exactly cover"):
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
            production_backup_evidence=production_backup,
            rollback_evidence_out=rollback_out,
            release_source_binding=release_binding,
            **_deploy_gate_kwargs(tmp_path),
        )

    assert mutated is False


def test_cloud_cutover_runbook_documents_hash_bound_application_rollback() -> None:
    runbook = (ROOT / "docs" / "CLOUD_CUTOVER_RUNBOOK.md").read_text(encoding="utf-8")

    assert "costflow.business_api_deploy_rollback.v1" in runbook
    assert "cutover_run_id" in runbook
    assert "prior business_api source archive SHA-256" in runbook
    assert "validated public-8443 reopen evidence" in runbook
    assert "database rollback" in runbook
    assert "restore/restart/smoke" in runbook
