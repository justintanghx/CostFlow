from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_production_rollback_binding as mod  # noqa: E402

COMMIT = "1" * 40
TREE = "2" * 40
SOURCE_ARCHIVE_SHA256 = "3" * 64
PRODUCTION_IDENTITY_SHA256 = "4" * 64


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _canonical_sha256(value: object) -> str:
    raw = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _write_json(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _descriptor(path: Path) -> dict[str, object]:
    return {
        "path": path.name,
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
    }


def _binding() -> dict[str, str]:
    return {
        "commit": COMMIT,
        "tree": TREE,
        "source_archive_sha256": SOURCE_ARCHIVE_SHA256,
    }


def _target() -> dict[str, str]:
    return {
        "environment": "production",
        "identity_sha256": PRODUCTION_IDENTITY_SHA256,
    }


def _write_public_reopen(tmp_path: Path) -> Path:
    tool = tmp_path / "tccli.exe"
    tool.write_bytes(b"pinned tccli executable")
    tool_version = _write_json(
        tmp_path / "tccli-version.json",
        {"executable": "tccli", "version": "3.0.1000", "exit_code": 0},
    )
    original_rules = [
        {
            "rule_identity": "lighthouse-rule-8443-a1b2",
            "sources": ["0.0.0.0/0", "::/0"],
            "port": 8443,
            "protocol": "tcp",
            "enabled": True,
        }
    ]
    original_rules_sha256 = _canonical_sha256(original_rules)
    operations = {
        "close": [
            {
                "rule_identity": "lighthouse-rule-8443-a1b2",
                "protocol": "tcp",
                "port": 8443,
                "argv": [
                    "tccli",
                    "lighthouse",
                    "DeleteFirewallRules",
                    "--InstanceId",
                    "lhins-a1b2c3d4",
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
                "rule_identity": "lighthouse-rule-8443-a1b2",
                "protocol": "tcp",
                "port": 8443,
                "argv": [
                    "tccli",
                    "lighthouse",
                    "CreateFirewallRules",
                    "--InstanceId",
                    "lhins-a1b2c3d4",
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
                "rule_identity": "lighthouse-rule-8443-a1b2",
                "protocol": "tcp",
                "port": 8443,
                "argv": [
                    "tccli",
                    "lighthouse",
                    "DescribeFirewallRules",
                    "--InstanceId",
                    "lhins-a1b2c3d4",
                    "--region",
                    "ap-shanghai",
                ],
            }
        ],
    }
    provider_readback = _write_json(
        tmp_path / "provider-firewall-readback.json",
        {
            "provider": "tencentcloud_lighthouse",
            "action": "DescribeFirewallRules",
            "request_id_sha256": "5" * 64,
            "firewall_version": 7,
            "public_rule_identities": ["lighthouse-rule-8443-a1b2"],
            "original_public_rules_sha256": original_rules_sha256,
        },
    )
    validation = _write_json(
        tmp_path / "public-reopen-validation.json",
        {
            "schema": "costflow.public_8443_reopen_validation.v1",
            "mode": "provider_read_only",
            "exit_code": 0,
            "validated_at": "2026-07-14T02:00:00+00:00",
            "public_rule_identities": ["lighthouse-rule-8443-a1b2"],
            "protocol": "tcp",
            "port": 8443,
            "command_set_sha256": _canonical_sha256(operations),
            "original_public_rules_sha256": original_rules_sha256,
            "tool": {
                "executable": "tccli",
                "resolved_path": str(tool),
                "resolved_path_sha256": _sha256(tool),
                "available": True,
            },
            "tool_version_artifact": _descriptor(tool_version),
            "auth_context": {
                "provider": "tencentcloud",
                "verified": True,
                "principal_fingerprint_sha256": "6" * 64,
                "secrets_emitted": False,
            },
            "provider_readback_artifact": _descriptor(provider_readback),
            "elapsed_ms": 625,
        },
    )
    return _write_json(
        tmp_path / "public-reopen.json",
        {
            "schema": "costflow.public_8443_reopen_plan.v1",
            "scope": "public_8443_only",
            "public_rule_identities": ["lighthouse-rule-8443-a1b2"],
            "operations": operations,
            "original_public_rules_sha256": original_rules_sha256,
            "validation_artifact": _descriptor(validation),
            "internal_container_changes": [],
        },
    )


def _write_inputs(tmp_path: Path) -> dict[str, Path]:
    database_backup = tmp_path / "postgres-before.dump"
    database_backup.write_bytes(b"postgres custom backup")
    service_source = tmp_path / "business-api-before.tar.gz"
    service_source.write_bytes(b"business api source")
    env_backup = tmp_path / "env-before"
    env_backup.write_text("SUPABASE_KEY=stored-outside-binding\n", encoding="utf-8")
    compose_backup = tmp_path / "compose-before.yml"
    compose_backup.write_text("services: {}\n", encoding="utf-8")
    kong_backup = tmp_path / "kong-before.yml"
    kong_backup.write_text("_format_version: '2.1'\n", encoding="utf-8")
    old_feed = tmp_path / "releases.win.before.json"
    old_feed.write_text('{"Assets": []}\n', encoding="utf-8")
    coscmd = tmp_path / "coscmd.exe"
    coscmd.write_bytes(b"coscmd executable")
    public_reopen = _write_public_reopen(tmp_path)
    public_payload = json.loads(public_reopen.read_text(encoding="utf-8"))
    public_validation = tmp_path / public_payload["validation_artifact"]["path"]
    public_summary = {
        "path": str(public_reopen.resolve()),
        "sha256": _sha256(public_reopen),
        "validation_path": str(public_validation.resolve()),
        "validation_sha256": _sha256(public_validation),
        "public_rule_identities": public_payload["public_rule_identities"],
        "original_public_rules_sha256": public_payload["original_public_rules_sha256"],
        "operations": public_payload["operations"],
    }

    database_rollback_command = [
        "python",
        "scripts/phase9_full_cloud_cutover_rollback.py",
        "--target",
        "prod",
        "--cutover-run-id",
        "cutover-222-a1b2",
        "--operator-identity",
        "release-operator-a1b2",
        "--json-out",
        "rollback-result.json",
        "--execute",
        "--i-understand-production",
    ]
    database_verify_command = [
        "python",
        "scripts/phase9_business_api_smoke.py",
        "--target",
        "prod-rollback",
        "--base-url",
        "https://api.costflowx.com/business-api",
        "--skip-lockout-check",
        "--json-out",
        "rollback-smoke.json",
    ]
    database_readback = _write_json(
        tmp_path / "database-readback.json",
        {
            "schema": "costflow.production_database_rollback_readback.v1",
            "status": "passed",
            "mode": "read_only",
            "target": _target(),
            "backup_present": True,
            "backup_sha256": _sha256(database_backup),
            "rollback_command_sha256": _canonical_sha256(database_rollback_command),
            "verification_command_sha256": _canonical_sha256(database_verify_command),
        },
    )
    database = _write_json(
        tmp_path / "database-rollback.json",
        {
            "schema": "costflow.production_database_rollback.v1",
            "status": "ready",
            "binding": _binding(),
            "production_identity_sha256": PRODUCTION_IDENTITY_SHA256,
            "target": _target(),
            "backup": _descriptor(database_backup),
            "rollback": {
                "command": database_rollback_command,
                "verification_command": database_verify_command,
                "readback_artifact": _descriptor(database_readback),
            },
        },
    )

    source_remote = "/srv/supabase/.costflow-rollback/business_api.before.tar.gz"
    env_remote = "/srv/supabase/.costflow-rollback/env.before"
    compose_remote = "/srv/supabase/.costflow-rollback/compose.before"
    kong_remote = "/srv/supabase/.costflow-rollback/kong.before"
    deploy_commands = {
        "database_cutover_rollback": database_rollback_command,
        "restore_remote_shell": (
            f"test -f {source_remote}; test {_sha256(service_source)}; "
            f"tar -xzf {source_remote}; cp {env_remote} .env; "
            f"cp {compose_remote} docker-compose.yml; cp {kong_remote} kong.yml"
        ),
        "restart_remote_shell": "docker compose up -d business_api && docker compose restart kong",
        "smoke_local": database_verify_command,
        "public_8443_reopen": public_payload["operations"]["reopen"],
        "public_8443_verify_reopened": public_payload["operations"]["verify_reopened"],
    }
    deploy_rollback = _write_json(
        tmp_path / "deploy-rollback.json",
        {
            "schema": "costflow.business_api_deploy_rollback.v1",
            "release_version": "2.2.2",
            "ready": True,
            "cutover_run_id": "cutover-222-a1b2",
            "operator_identity": "release-operator-a1b2",
            "prior_business_api": {
                "kind": "source_archive",
                "remote_path": source_remote,
                "sha256": _sha256(service_source),
            },
            "prior_remote_configuration": {
                "env": env_remote,
                "compose": compose_remote,
                "kong": kong_remote,
            },
            "public_8443_reopen_evidence": public_summary,
            "commands": deploy_commands,
        },
    )
    service_verify_command = [
        "python",
        "scripts/phase9_business_api_smoke.py",
        "--target",
        "prod-rollback",
        "--base-url",
        "https://api.costflowx.com/business-api",
        "--skip-lockout-check",
        "--json-out",
        "service-rollback-smoke.json",
    ]
    service_hashes = {
        "service_code": _sha256(service_source),
        "environment": _sha256(env_backup),
        "compose": _sha256(compose_backup),
        "kong": _sha256(kong_backup),
    }
    service_readback = _write_json(
        tmp_path / "service-readback.json",
        {
            "schema": "costflow.production_service_rollback_readback.v1",
            "status": "passed",
            "mode": "read_only",
            "target": _target(),
            "deploy_rollback_sha256": _sha256(deploy_rollback),
            "artifact_sha256": service_hashes,
            "verification_command_sha256": _canonical_sha256(service_verify_command),
        },
    )
    service = _write_json(
        tmp_path / "service-rollback.json",
        {
            "schema": "costflow.production_service_rollback.v1",
            "status": "ready",
            "binding": _binding(),
            "production_identity_sha256": PRODUCTION_IDENTITY_SHA256,
            "target": _target(),
            "deploy_rollback": _descriptor(deploy_rollback),
            "backups": {
                "service_code": _descriptor(service_source),
                "environment": _descriptor(env_backup),
                "compose": _descriptor(compose_backup),
                "kong": _descriptor(kong_backup),
            },
            "verification": {
                "command": service_verify_command,
                "readback_artifact": _descriptor(service_readback),
            },
        },
    )

    rollback_script = str((ROOT / "scripts" / "phase9_production_rollback_binding.py").resolve())
    feed_restore_command = [
        "python",
        rollback_script,
        "feed-restore",
        "--prior-feed",
        str(old_feed.resolve()),
        "--expected-sha256",
        _sha256(old_feed),
        "--remote-key",
        "costflow/velopack/releases.win.json",
        "--coscmd",
        str(coscmd.resolve()),
        "--i-understand-feed-rollback",
    ]
    feed_verify_command = [
        "python",
        rollback_script,
        "feed-verify",
        "--feed-url",
        "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/"
        "costflow/velopack/releases.win.json",
        "--expected-sha256",
        _sha256(old_feed),
        "--expected-bytes",
        str(old_feed.stat().st_size),
        "--expected-production-identity-sha256",
        PRODUCTION_IDENTITY_SHA256,
        "--restore-command-sha256",
        _canonical_sha256(feed_restore_command[2:]),
        "--json-out",
        str((tmp_path / "feed-rollback-result.json").resolve()),
    ]
    feed_readback = _write_json(
        tmp_path / "feed-readback.json",
        {
            "schema": "costflow.production_feed_rollback_readback.v1",
            "status": "passed",
            "mode": "read_only",
            "target": _target(),
            "feed_url": "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/"
            "costflow/velopack/releases.win.json",
            "prior_feed_sha256": _sha256(old_feed),
            "restore_command_sha256": _canonical_sha256(feed_restore_command[2:]),
            "verification_command_sha256": _canonical_sha256(feed_verify_command[2:]),
        },
    )
    feed = _write_json(
        tmp_path / "feed-rollback.json",
        {
            "schema": "costflow.production_feed_rollback.v1",
            "status": "ready",
            "binding": _binding(),
            "production_identity_sha256": PRODUCTION_IDENTITY_SHA256,
            "target": _target(),
            "feed_url": "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/"
            "costflow/velopack/releases.win.json",
            "prior_feed": _descriptor(old_feed),
            "restore_command": feed_restore_command,
            "verification_command": feed_verify_command,
            "readback_artifact": _descriptor(feed_readback),
        },
    )
    return {
        "database": database,
        "service": service,
        "feed": feed,
        "public": public_reopen,
    }


def _argv(tmp_path: Path, inputs: dict[str, Path]) -> list[str]:
    return [
        "--database-rollback-evidence",
        str(inputs["database"]),
        "--service-rollback-evidence",
        str(inputs["service"]),
        "--feed-rollback-evidence",
        str(inputs["feed"]),
        "--public-8443-reopen-evidence",
        str(inputs["public"]),
        "--expected-commit",
        COMMIT,
        "--expected-tree",
        TREE,
        "--expected-source-archive-sha256",
        SOURCE_ARCHIVE_SHA256,
        "--expected-production-identity-sha256",
        PRODUCTION_IDENTITY_SHA256,
        "--json-out",
        str(tmp_path / "production-rollback-binding.json"),
    ]


def test_main_writes_one_immutable_secret_free_ready_binding(tmp_path: Path) -> None:
    inputs = _write_inputs(tmp_path)
    before = {name: _sha256(path) for name, path in inputs.items()}

    assert mod.main(_argv(tmp_path, inputs)) == 0

    output = tmp_path / "production-rollback-binding.json"
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema"] == "costflow.production_rollback_binding.v1"
    assert payload["status"] == "ready"
    assert payload["rollback_ready"] is True
    assert payload["production_identity_verified"] is True
    assert payload["binding"] == _binding()
    assert payload["production_identity_sha256"] == PRODUCTION_IDENTITY_SHA256
    assert {item["name"] for item in payload["components"]} == {
        "database",
        "service_code",
        "environment",
        "compose",
        "kong",
        "prior_feed",
        "public_8443_reopen",
    }
    assert all(item["bytes"] > 0 and len(item["sha256"]) == 64 for item in payload["components"])
    assert payload["verification"] == {
        "commands_present": True,
        "readbacks_verified": True,
        "public_8443_reopen_verified": True,
        "production_untouched": True,
    }
    serialized = output.read_text(encoding="utf-8").lower()
    assert "supabase_key" not in serialized
    assert "stored-outside-binding" not in serialized
    assert before == {name: _sha256(path) for name, path in inputs.items()}


def test_rejects_hash_mismatch_before_creating_output(tmp_path: Path) -> None:
    inputs = _write_inputs(tmp_path)
    service = json.loads(inputs["service"].read_text(encoding="utf-8"))
    service["backups"]["environment"]["sha256"] = "f" * 64
    _write_json(inputs["service"], service)

    with pytest.raises(ValueError, match="service backups.environment SHA-256 mismatch"):
        mod.main(_argv(tmp_path, inputs))

    assert not (tmp_path / "production-rollback-binding.json").exists()


@pytest.mark.parametrize(
    ("evidence_name", "field", "value", "message"),
    [
        ("database", "binding", {**_binding(), "tree": "9" * 40}, "binding mismatch"),
        ("feed", "production_identity_sha256", "8" * 64, "production identity mismatch"),
        (
            "database",
            "target",
            {"environment": "<fill>", "identity_sha256": PRODUCTION_IDENTITY_SHA256},
            "target.environment must equal production",
        ),
    ],
)
def test_rejects_mismatched_or_placeholder_identity_and_target(
    tmp_path: Path,
    evidence_name: str,
    field: str,
    value: object,
    message: str,
) -> None:
    inputs = _write_inputs(tmp_path)
    payload = json.loads(inputs[evidence_name].read_text(encoding="utf-8"))
    payload[field] = value
    _write_json(inputs[evidence_name], payload)

    with pytest.raises(ValueError, match=message):
        mod.main(_argv(tmp_path, inputs))


def test_rejects_incomplete_service_bundle_and_inline_command_secret(tmp_path: Path) -> None:
    inputs = _write_inputs(tmp_path)
    service = json.loads(inputs["service"].read_text(encoding="utf-8"))
    del service["backups"]["kong"]
    _write_json(inputs["service"], service)
    with pytest.raises(ValueError, match="service backups must exactly contain"):
        mod.main(_argv(tmp_path, inputs))

    inputs = _write_inputs(tmp_path)
    feed = json.loads(inputs["feed"].read_text(encoding="utf-8"))
    feed["restore_command"].append("--token=do-not-emit")
    _write_json(inputs["feed"], feed)
    with pytest.raises(ValueError, match="feed restore_command contains an inline secret"):
        mod.main(_argv(tmp_path, inputs))


def test_rejects_public_reopen_without_provider_readback(tmp_path: Path) -> None:
    inputs = _write_inputs(tmp_path)
    public = json.loads(inputs["public"].read_text(encoding="utf-8"))
    validation_path = tmp_path / public["validation_artifact"]["path"]
    validation = json.loads(validation_path.read_text(encoding="utf-8"))
    del validation["provider_readback_artifact"]
    _write_json(validation_path, validation)
    public["validation_artifact"]["sha256"] = _sha256(validation_path)
    _write_json(inputs["public"], public)

    with pytest.raises(ValueError, match="public 8443 reopen evidence is incomplete"):
        mod.main(_argv(tmp_path, inputs))


def test_rejects_service_deploy_evidence_that_is_not_bound_to_public_plan(
    tmp_path: Path,
) -> None:
    inputs = _write_inputs(tmp_path)
    service = json.loads(inputs["service"].read_text(encoding="utf-8"))
    deploy_path = tmp_path / service["deploy_rollback"]["path"]
    deploy = json.loads(deploy_path.read_text(encoding="utf-8"))
    deploy["public_8443_reopen_evidence"]["sha256"] = "9" * 64
    _write_json(deploy_path, deploy)
    service["deploy_rollback"] = _descriptor(deploy_path)
    readback_path = tmp_path / service["verification"]["readback_artifact"]["path"]
    readback = json.loads(readback_path.read_text(encoding="utf-8"))
    readback["deploy_rollback_sha256"] = _sha256(deploy_path)
    _write_json(readback_path, readback)
    service["verification"]["readback_artifact"] = _descriptor(readback_path)
    _write_json(inputs["service"], service)

    with pytest.raises(ValueError, match="service deploy public reopen evidence mismatch"):
        mod.main(_argv(tmp_path, inputs))


def test_refuses_to_overwrite_immutable_output_before_reading_inputs(tmp_path: Path) -> None:
    inputs = _write_inputs(tmp_path)
    output = tmp_path / "production-rollback-binding.json"
    output.write_text("immutable", encoding="utf-8")
    inputs["database"].unlink()

    with pytest.raises(ValueError, match="refusing to overwrite immutable output"):
        mod.main(_argv(tmp_path, inputs))

    assert output.read_text(encoding="utf-8") == "immutable"


def test_binding_rejects_nonexistent_feed_subcommand(tmp_path: Path) -> None:
    inputs = _write_inputs(tmp_path)
    feed = json.loads(inputs["feed"].read_text(encoding="utf-8"))
    feed["restore_command"][2] = "restore-feed-does-not-exist"
    _write_json(inputs["feed"], feed)

    with pytest.raises(ValueError, match="does not invoke the feed-restore subcommand"):
        mod.main(_argv(tmp_path, inputs))


@pytest.mark.parametrize(
    "command_location",
    [
        "database_rollback",
        "database_verify",
        "deploy_database_rollback",
        "deploy_smoke",
        "service_verify",
    ],
)
def test_binding_rejects_fake_same_basename_repository_script_paths(
    tmp_path: Path,
    command_location: str,
) -> None:
    inputs = _write_inputs(tmp_path)
    if command_location.startswith("database_"):
        database = json.loads(inputs["database"].read_text(encoding="utf-8"))
        field = "command" if command_location == "database_rollback" else "verification_command"
        script = (
            "phase9_full_cloud_cutover_rollback.py"
            if command_location == "database_rollback"
            else "phase9_business_api_smoke.py"
        )
        database["rollback"][field][1] = f"C:/outside/scripts/{script}"
        _write_json(inputs["database"], database)
    else:
        service = json.loads(inputs["service"].read_text(encoding="utf-8"))
        if command_location == "service_verify":
            service["verification"]["command"][1] = (
                "C:/outside/scripts/phase9_business_api_smoke.py"
            )
        else:
            deploy_path = tmp_path / service["deploy_rollback"]["path"]
            deploy = json.loads(deploy_path.read_text(encoding="utf-8"))
            key = (
                "database_cutover_rollback"
                if command_location == "deploy_database_rollback"
                else "smoke_local"
            )
            script = (
                "phase9_full_cloud_cutover_rollback.py"
                if command_location == "deploy_database_rollback"
                else "phase9_business_api_smoke.py"
            )
            deploy["commands"][key][1] = f"C:/outside/scripts/{script}"
            _write_json(deploy_path, deploy)
            service["deploy_rollback"] = _descriptor(deploy_path)
        _write_json(inputs["service"], service)

    with pytest.raises(ValueError, match="does not resolve to the repository"):
        mod.main(_argv(tmp_path, inputs))


def test_legacy_feed_restore_validates_inputs_but_never_invokes_coscmd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    feed = tmp_path / "releases.win.before.json"
    feed.write_text('{"Assets": []}\n', encoding="utf-8")
    coscmd = tmp_path / "coscmd.exe"
    coscmd.write_bytes(b"coscmd")
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        assert kwargs == {"check": False, "timeout": 600}
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    args = [
        "--prior-feed",
        str(feed),
        "--expected-sha256",
        _sha256(feed),
        "--remote-key",
        "costflow/velopack/releases.win.json",
        "--coscmd",
        str(coscmd),
    ]
    with pytest.raises(SystemExit, match="--i-understand-feed-rollback"):
        mod.main(["feed-restore", *args])
    assert calls == []

    wrong_hash_args = list(args)
    wrong_hash_args[wrong_hash_args.index("--expected-sha256") + 1] = "0" * 64
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        mod.main(["feed-restore", *wrong_hash_args, "--i-understand-feed-rollback"])
    assert calls == []
    with pytest.raises(SystemExit, match="exclusive release lock"):
        mod.main(["feed-restore", *args, "--i-understand-feed-rollback"])
    assert calls == []


def test_feed_verify_uses_https_readback_and_writes_immutable_hash_proof(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = b'{"Assets": []}\n'

    class Response:
        def __init__(self) -> None:
            self.remaining = data

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, _size: int) -> bytes:
            chunk, self.remaining = self.remaining, b""
            return chunk

    monkeypatch.setattr(mod.urllib.request, "urlopen", lambda *_args, **_kwargs: Response())
    output = tmp_path / "feed-readback.json"
    restore_hash = "a" * 64
    args = [
        "--feed-url",
        "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/"
        "costflow/velopack/releases.win.json",
        "--expected-sha256",
        hashlib.sha256(data).hexdigest(),
        "--expected-bytes",
        str(len(data)),
        "--expected-production-identity-sha256",
        PRODUCTION_IDENTITY_SHA256,
        "--restore-command-sha256",
        restore_hash,
        "--json-out",
        str(output),
    ]

    assert mod.main(["feed-verify", *args]) == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema"] == "costflow.production_feed_rollback_readback.v1"
    assert payload["mode"] == "read_only"
    assert payload["restore_command_sha256"] == restore_hash
    assert payload["verification_command_sha256"] == _canonical_sha256(["feed-verify", *args])
    with pytest.raises(ValueError, match="refusing to overwrite immutable output"):
        mod.main(["feed-verify", *args])
