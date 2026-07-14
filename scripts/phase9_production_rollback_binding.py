#!/usr/bin/env python3
"""Bind complete, immutable production rollback inputs for CostFlow 2.2.2.

The default binding mode is deliberately read-only: it hashes local rollback
artifacts and validates already-produced readback evidence without opening a
production connection, invoking rollback, changing a feed, or changing ingress.
The separate ``feed-restore`` subcommand is the explicit, guarded rollback
operation; ``feed-verify`` performs the required HTTPS readback afterwards.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from phase9_public_ingress_cutover import _validate_rollback as _validate_public_reopen

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_SCHEMA = "costflow.production_rollback_binding.v1"
DATABASE_SCHEMA = "costflow.production_database_rollback.v1"
DATABASE_READBACK_SCHEMA = "costflow.production_database_rollback_readback.v1"
SERVICE_SCHEMA = "costflow.production_service_rollback.v1"
SERVICE_READBACK_SCHEMA = "costflow.production_service_rollback_readback.v1"
DEPLOY_ROLLBACK_SCHEMA = "costflow.business_api_deploy_rollback.v1"
FEED_SCHEMA = "costflow.production_feed_rollback.v1"
FEED_READBACK_SCHEMA = "costflow.production_feed_rollback_readback.v1"
PUBLIC_REOPEN_SCHEMA = "costflow.public_8443_reopen_plan.v1"
_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_PLACEHOLDER_MARKERS = (
    "<fill",
    "placeholder",
    "change-me",
    "changeme",
    "todo",
    "tbd",
    "unknown",
    "example",
    "not-set",
    "unavailable",
)
_SENSITIVE_MARKERS = (
    "password=",
    "--password",
    "secret=",
    "--secret",
    "token=",
    "--token",
    "private_key=",
    "private-key=",
    "access_key=",
    "access-key=",
    "postgresql://",
    "postgres://",
    "-----begin private key-----",
)
_SERVICE_BACKUPS = ("service_code", "environment", "compose", "kong")
_DEPLOY_COMMANDS = (
    "database_cutover_rollback",
    "restore_remote_shell",
    "restart_remote_shell",
    "smoke_local",
    "public_8443_reopen",
    "public_8443_verify_reopened",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha256(value: object) -> str:
    raw = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _load_json(path: Path, *, label: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} is not readable JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{label} root must be an object")
    return payload


def _clean_hex(value: object, *, length: int, field: str) -> str:
    clean = str(value or "").strip().lower()
    pattern = _HEX40 if length == 40 else _HEX64
    if pattern.fullmatch(clean) is None:
        raise ValueError(f"{field} must be {length} hexadecimal characters")
    return clean


def _require_concrete(value: object, *, field: str) -> str:
    clean = str(value or "").strip()
    lowered = clean.lower()
    if not clean or any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
        raise ValueError(f"{field} must be a concrete non-placeholder value")
    return clean


def _binding(commit: object, tree: object, archive: object) -> dict[str, str]:
    return {
        "commit": _clean_hex(commit, length=40, field="expected commit"),
        "tree": _clean_hex(tree, length=40, field="expected tree"),
        "source_archive_sha256": _clean_hex(
            archive,
            length=64,
            field="expected source archive SHA-256",
        ),
    }


def _validate_binding(
    value: object,
    *,
    expected: dict[str, str],
    label: str,
) -> None:
    raw = value if isinstance(value, dict) else {}
    normalized = {
        "commit": str(raw.get("commit") or "").strip().lower(),
        "tree": str(raw.get("tree") or "").strip().lower(),
        "source_archive_sha256": str(raw.get("source_archive_sha256") or "")
        .strip()
        .lower(),
    }
    if normalized != expected:
        raise ValueError(f"{label} binding mismatch")


def _validate_target(
    value: object,
    *,
    expected_identity: str,
    label: str,
) -> None:
    target = value if isinstance(value, dict) else {}
    if target.get("environment") != "production":
        raise ValueError(f"{label} target.environment must equal production")
    identity = str(target.get("identity_sha256") or "").strip().lower()
    if identity != expected_identity:
        raise ValueError(f"{label} target production identity mismatch")


def _validate_root(
    payload: dict[str, Any],
    *,
    schema: str,
    expected_binding: dict[str, str],
    expected_identity: str,
    label: str,
) -> None:
    if payload.get("schema") != schema or payload.get("status") != "ready":
        raise ValueError(f"{label} is not ready or has the wrong schema")
    _validate_binding(payload.get("binding"), expected=expected_binding, label=label)
    identity = str(payload.get("production_identity_sha256") or "").strip().lower()
    if identity != expected_identity:
        raise ValueError(f"{label} production identity mismatch")
    _validate_target(
        payload.get("target"),
        expected_identity=expected_identity,
        label=label,
    )


def _artifact(
    descriptor: object,
    *,
    parent: Path,
    label: str,
    component_name: str | None = None,
) -> tuple[Path, dict[str, object]]:
    raw = descriptor if isinstance(descriptor, dict) else {}
    raw_path = _require_concrete(raw.get("path"), field=f"{label} path")
    candidate = Path(raw_path)
    path = candidate if candidate.is_absolute() else parent / candidate
    path = path.resolve()
    expected_sha256 = _clean_hex(
        raw.get("sha256"),
        length=64,
        field=f"{label} SHA-256",
    )
    expected_bytes = raw.get("bytes")
    if (
        not isinstance(expected_bytes, int)
        or isinstance(expected_bytes, bool)
        or expected_bytes <= 0
    ):
        raise ValueError(f"{label} bytes must be a positive integer")
    if not path.is_file():
        raise ValueError(f"{label} file is missing")
    actual_bytes = path.stat().st_size
    if actual_bytes != expected_bytes:
        raise ValueError(f"{label} byte count mismatch")
    actual_sha256 = _sha256(path)
    if actual_sha256 != expected_sha256:
        raise ValueError(f"{label} SHA-256 mismatch")
    summary: dict[str, object] = {
        "bytes": actual_bytes,
        "sha256": actual_sha256,
    }
    if component_name is not None:
        summary["name"] = component_name
    return path, summary


def _validate_command(value: object, *, field: str) -> list[str]:
    if not isinstance(value, list) or len(value) < 2 or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise ValueError(f"{field} must be a non-empty argv array")
    cleaned = [item.strip() for item in value]
    lowered = " ".join(cleaned).lower()
    if any(marker in lowered for marker in _SENSITIVE_MARKERS):
        raise ValueError(f"{field} contains an inline secret")
    if any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
        raise ValueError(f"{field} contains a placeholder")
    return cleaned


def _command_option(command: list[str], option: str, *, field: str) -> str:
    if command.count(option) != 1:
        raise ValueError(f"{field} must contain exactly one {option}")
    index = command.index(option)
    if index + 1 >= len(command) or command[index + 1].startswith("--"):
        raise ValueError(f"{field} has no value for {option}")
    return command[index + 1]


def _require_repo_script(command: list[str], script_name: str, *, field: str) -> Path:
    indexes = [
        index for index, item in enumerate(command) if Path(item).name == script_name
    ]
    if len(indexes) != 1:
        raise ValueError(f"{field} must invoke {script_name} exactly once")
    candidate = Path(command[indexes[0]])
    resolved = candidate.resolve() if candidate.is_absolute() else (ROOT / candidate).resolve()
    expected = (ROOT / "scripts" / script_name).resolve()
    if resolved != expected or not resolved.is_file():
        raise ValueError(f"{field} does not resolve to the repository {script_name}")
    return resolved


def _feed_command_contract(command: list[str], subcommand: str, *, field: str) -> list[str]:
    script_indexes = [
        index
        for index, item in enumerate(command)
        if Path(item).name == Path(__file__).name
    ]
    if len(script_indexes) != 1:
        raise ValueError(f"{field} does not invoke {Path(__file__).name}")
    script_index = script_indexes[0]
    script_path = Path(command[script_index])
    if not script_path.is_absolute():
        script_path = (ROOT / script_path).resolve()
    else:
        script_path = script_path.resolve()
    if script_path != Path(__file__).resolve() or not script_path.is_file():
        raise ValueError(f"{field} script path does not exist or is not this producer")
    if script_index + 1 >= len(command) or command[script_index + 1] != subcommand:
        raise ValueError(f"{field} does not invoke the {subcommand} subcommand")
    return command[script_index + 1 :]


def _validate_shell_command(value: object, *, field: str) -> str:
    clean = _require_concrete(value, field=field)
    lowered = clean.lower()
    if any(marker in lowered for marker in _SENSITIVE_MARKERS):
        raise ValueError(f"{field} contains an inline secret")
    return clean


def _validate_readback_root(
    payload: dict[str, Any],
    *,
    schema: str,
    expected_identity: str,
    label: str,
) -> None:
    if (
        payload.get("schema") != schema
        or payload.get("status") != "passed"
        or payload.get("mode") != "read_only"
    ):
        raise ValueError(f"{label} is not a passed read-only proof")
    _validate_target(
        payload.get("target"),
        expected_identity=expected_identity,
        label=label,
    )


def _validate_database(
    path: Path,
    *,
    expected_binding: dict[str, str],
    expected_identity: str,
) -> dict[str, object]:
    payload = _load_json(path, label="database rollback evidence")
    _validate_root(
        payload,
        schema=DATABASE_SCHEMA,
        expected_binding=expected_binding,
        expected_identity=expected_identity,
        label="database rollback evidence",
    )
    _, backup = _artifact(
        payload.get("backup"),
        parent=path.parent,
        label="database backup",
        component_name="database",
    )
    rollback = payload.get("rollback")
    rollback = rollback if isinstance(rollback, dict) else {}
    command = _validate_command(
        rollback.get("command"),
        field="database rollback command",
    )
    _require_repo_script(
        command,
        "phase9_full_cloud_cutover_rollback.py",
        field="database rollback command",
    )
    if (
        "--target" not in command
        or command[command.index("--target") + 1 : command.index("--target") + 2]
        != ["prod"]
        or "--execute" not in command
        or "--i-understand-production" not in command
    ):
        raise ValueError("database rollback command is not the guarded production rollback")
    verify_command = _validate_command(
        rollback.get("verification_command"),
        field="database verification_command",
    )
    _require_repo_script(
        verify_command,
        "phase9_business_api_smoke.py",
        field="database verification_command",
    )
    readback_path, _ = _artifact(
        rollback.get("readback_artifact"),
        parent=path.parent,
        label="database rollback readback",
    )
    readback = _load_json(readback_path, label="database rollback readback")
    _validate_readback_root(
        readback,
        schema=DATABASE_READBACK_SCHEMA,
        expected_identity=expected_identity,
        label="database rollback readback",
    )
    if (
        readback.get("backup_present") is not True
        or readback.get("backup_sha256") != backup["sha256"]
        or readback.get("rollback_command_sha256") != _canonical_sha256(command)
        or readback.get("verification_command_sha256")
        != _canonical_sha256(verify_command)
    ):
        raise ValueError("database rollback readback is not bound to backup and commands")
    return backup


def _validate_deploy_commands(
    payload: dict[str, Any],
    *,
    service_sha256: str,
) -> dict[str, Any]:
    if (
        payload.get("schema") != DEPLOY_ROLLBACK_SCHEMA
        or payload.get("release_version") != "2.2.2"
        or payload.get("ready") is not True
    ):
        raise ValueError("service deploy rollback evidence is not ready")
    _require_concrete(payload.get("cutover_run_id"), field="deploy cutover_run_id")
    _require_concrete(payload.get("operator_identity"), field="deploy operator_identity")
    source = payload.get("prior_business_api")
    source = source if isinstance(source, dict) else {}
    if source.get("kind") != "source_archive" or source.get("sha256") != service_sha256:
        raise ValueError("service deploy source archive is not SHA-bound")
    source_path = _require_concrete(
        source.get("remote_path"),
        field="service deploy source remote_path",
    )
    configuration = payload.get("prior_remote_configuration")
    configuration = configuration if isinstance(configuration, dict) else {}
    if set(configuration) != {"env", "compose", "kong"}:
        raise ValueError("service deploy configuration backups are incomplete")
    config_paths = {
        name: _require_concrete(value, field=f"service deploy {name} backup path")
        for name, value in configuration.items()
    }
    commands = payload.get("commands")
    commands = commands if isinstance(commands, dict) else {}
    if set(commands) != set(_DEPLOY_COMMANDS):
        raise ValueError("service deploy rollback commands are incomplete")
    database_command = _validate_command(
        commands["database_cutover_rollback"],
        field="service deploy database rollback command",
    )
    _require_repo_script(
        database_command,
        "phase9_full_cloud_cutover_rollback.py",
        field="service deploy database rollback command",
    )
    restore_shell = _validate_shell_command(
        commands["restore_remote_shell"],
        field="service deploy restore_remote_shell",
    )
    if source_path not in restore_shell or service_sha256 not in restore_shell or any(
        value not in restore_shell for value in config_paths.values()
    ):
        raise ValueError("service deploy restore command does not bind every backup")
    restart_shell = _validate_shell_command(
        commands["restart_remote_shell"],
        field="service deploy restart_remote_shell",
    ).lower()
    if "docker" not in restart_shell or "compose" not in restart_shell or "kong" not in restart_shell:
        raise ValueError("service deploy restart command is incomplete")
    smoke_command = _validate_command(
        commands["smoke_local"],
        field="service deploy smoke command",
    )
    _require_repo_script(
        smoke_command,
        "phase9_business_api_smoke.py",
        field="service deploy smoke command",
    )
    if not isinstance(commands["public_8443_reopen"], list) or not isinstance(
        commands["public_8443_verify_reopened"], list
    ):
        raise ValueError("service deploy public reopen commands are incomplete")
    return payload


def _validate_service(
    path: Path,
    *,
    expected_binding: dict[str, str],
    expected_identity: str,
    public_path: Path,
    public_payload: dict[str, Any],
    public_validation_path: Path,
) -> list[dict[str, object]]:
    payload = _load_json(path, label="service rollback evidence")
    _validate_root(
        payload,
        schema=SERVICE_SCHEMA,
        expected_binding=expected_binding,
        expected_identity=expected_identity,
        label="service rollback evidence",
    )
    deploy_path, deploy_artifact = _artifact(
        payload.get("deploy_rollback"),
        parent=path.parent,
        label="service deploy rollback",
    )
    backups = payload.get("backups")
    backups = backups if isinstance(backups, dict) else {}
    if set(backups) != set(_SERVICE_BACKUPS):
        raise ValueError(
            "service backups must exactly contain service_code/environment/compose/kong"
        )
    components: list[dict[str, object]] = []
    for name in _SERVICE_BACKUPS:
        _, component = _artifact(
            backups[name],
            parent=path.parent,
            label=f"service backups.{name}",
            component_name=name,
        )
        components.append(component)
    hashes = {str(item["name"]): str(item["sha256"]) for item in components}
    deploy = _validate_deploy_commands(
        _load_json(deploy_path, label="service deploy rollback"),
        service_sha256=hashes["service_code"],
    )
    embedded = deploy.get("public_8443_reopen_evidence")
    embedded = embedded if isinstance(embedded, dict) else {}
    if (
        embedded.get("path") != str(public_path.resolve())
        or embedded.get("sha256") != _sha256(public_path)
        or embedded.get("validation_path") != str(public_validation_path.resolve())
        or embedded.get("validation_sha256") != _sha256(public_validation_path)
        or embedded.get("public_rule_identities")
        != public_payload.get("public_rule_identities")
        or embedded.get("original_public_rules_sha256")
        != public_payload.get("original_public_rules_sha256")
        or embedded.get("operations") != public_payload.get("operations")
    ):
        raise ValueError("service deploy public reopen evidence mismatch")
    verification = payload.get("verification")
    verification = verification if isinstance(verification, dict) else {}
    command = _validate_command(
        verification.get("command"),
        field="service verification command",
    )
    _require_repo_script(
        command,
        "phase9_business_api_smoke.py",
        field="service verification command",
    )
    readback_path, _ = _artifact(
        verification.get("readback_artifact"),
        parent=path.parent,
        label="service rollback readback",
    )
    readback = _load_json(readback_path, label="service rollback readback")
    _validate_readback_root(
        readback,
        schema=SERVICE_READBACK_SCHEMA,
        expected_identity=expected_identity,
        label="service rollback readback",
    )
    if (
        readback.get("deploy_rollback_sha256") != deploy_artifact["sha256"]
        or readback.get("artifact_sha256") != hashes
        or readback.get("verification_command_sha256") != _canonical_sha256(command)
    ):
        raise ValueError("service rollback readback is not bound to artifacts and command")
    return components


def _validate_feed(
    path: Path,
    *,
    expected_binding: dict[str, str],
    expected_identity: str,
) -> dict[str, object]:
    payload = _load_json(path, label="feed rollback evidence")
    _validate_root(
        payload,
        schema=FEED_SCHEMA,
        expected_binding=expected_binding,
        expected_identity=expected_identity,
        label="feed rollback evidence",
    )
    feed_url = _require_concrete(payload.get("feed_url"), field="feed URL")
    parsed = urlsplit(feed_url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.path.endswith("/releases.win.json")
    ):
        raise ValueError("feed URL must be a credential-free HTTPS releases.win.json URL")
    prior_feed_path, prior_feed = _artifact(
        payload.get("prior_feed"),
        parent=path.parent,
        label="prior feed",
        component_name="prior_feed",
    )
    restore_command = _validate_command(
        payload.get("restore_command"),
        field="feed restore_command",
    )
    verification_command = _validate_command(
        payload.get("verification_command"),
        field="feed verification_command",
    )
    restore_contract = _feed_command_contract(
        restore_command,
        "feed-restore",
        field="feed restore_command",
    )
    verify_contract = _feed_command_contract(
        verification_command,
        "feed-verify",
        field="feed verification_command",
    )
    if (
        Path(
            _command_option(
                restore_command,
                "--prior-feed",
                field="feed restore_command",
            )
        ).resolve()
        != prior_feed_path
        or _command_option(
            restore_command,
            "--expected-sha256",
            field="feed restore_command",
        ).lower()
        != prior_feed["sha256"]
        or "--i-understand-feed-rollback" not in restore_command
    ):
        raise ValueError("feed restore_command is not bound to the prior feed")
    coscmd_path = Path(
        _command_option(restore_command, "--coscmd", field="feed restore_command")
    ).resolve()
    if not coscmd_path.is_file():
        raise ValueError("feed restore_command coscmd executable does not exist")
    remote_key = _require_concrete(
        _command_option(
            restore_command,
            "--remote-key",
            field="feed restore_command",
        ),
        field="feed restore remote key",
    )
    if not remote_key.replace("\\", "/").endswith("/releases.win.json"):
        raise ValueError("feed restore remote key must target releases.win.json")
    if (
        _command_option(
            verification_command,
            "--feed-url",
            field="feed verification_command",
        )
        != feed_url
        or _command_option(
            verification_command,
            "--expected-sha256",
            field="feed verification_command",
        ).lower()
        != prior_feed["sha256"]
        or _command_option(
            verification_command,
            "--expected-bytes",
            field="feed verification_command",
        )
        != str(prior_feed["bytes"])
        or _command_option(
            verification_command,
            "--expected-production-identity-sha256",
            field="feed verification_command",
        ).lower()
        != expected_identity
        or _command_option(
            verification_command,
            "--restore-command-sha256",
            field="feed verification_command",
        ).lower()
        != _canonical_sha256(restore_contract)
    ):
        raise ValueError("feed verification_command is not bound to the prior feed")
    readback_path, _ = _artifact(
        payload.get("readback_artifact"),
        parent=path.parent,
        label="feed rollback readback",
    )
    readback = _load_json(readback_path, label="feed rollback readback")
    _validate_readback_root(
        readback,
        schema=FEED_READBACK_SCHEMA,
        expected_identity=expected_identity,
        label="feed rollback readback",
    )
    if (
        readback.get("feed_url") != feed_url
        or readback.get("prior_feed_sha256") != prior_feed["sha256"]
        or readback.get("restore_command_sha256") != _canonical_sha256(restore_contract)
        or readback.get("verification_command_sha256")
        != _canonical_sha256(verify_contract)
    ):
        raise ValueError("feed rollback readback is not bound to feed and commands")
    return prior_feed


def _validate_public(path: Path) -> tuple[dict[str, Any], Path, dict[str, object]]:
    payload = _load_json(path, label="public 8443 reopen evidence")
    if payload.get("schema") != PUBLIC_REOPEN_SCHEMA:
        raise ValueError("public 8443 reopen evidence has the wrong schema")
    identities = payload.get("public_rule_identities")
    identities = identities if isinstance(identities, list) else []
    validation_descriptor = payload.get("validation_artifact")
    validation_descriptor = (
        validation_descriptor if isinstance(validation_descriptor, dict) else {}
    )
    raw_validation_path = Path(str(validation_descriptor.get("path") or ""))
    validation_path = (
        raw_validation_path
        if raw_validation_path.is_absolute()
        else path.parent / raw_validation_path
    ).resolve()
    validation = (
        _load_json(validation_path, label="public 8443 reopen validation")
        if validation_path.is_file()
        else {}
    )
    original_rules_sha256 = str(
        validation.get("original_public_rules_sha256") or ""
    ).strip().lower()
    failures: list[str] = []
    ready, resolved_validation = _validate_public_reopen(
        path,
        expected_rule_identities=sorted(str(item) for item in identities),
        original_public_rules_sha256=original_rules_sha256,
        failures=failures,
    )
    if not ready or failures or resolved_validation is None:
        detail = failures[0] if failures else "validation did not pass"
        raise ValueError(f"public 8443 reopen evidence is incomplete: {detail}")
    component = {
        "name": "public_8443_reopen",
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
    }
    return payload, resolved_validation, component


def build_binding(
    *,
    database_rollback_evidence: Path,
    service_rollback_evidence: Path,
    feed_rollback_evidence: Path,
    public_8443_reopen_evidence: Path,
    expected_commit: str,
    expected_tree: str,
    expected_source_archive_sha256: str,
    expected_production_identity_sha256: str,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    expected_binding = _binding(
        expected_commit,
        expected_tree,
        expected_source_archive_sha256,
    )
    expected_identity = _clean_hex(
        expected_production_identity_sha256,
        length=64,
        field="expected production identity SHA-256",
    )
    public_path = public_8443_reopen_evidence.expanduser().resolve()
    public_payload, public_validation_path, public_component = _validate_public(public_path)
    components = [
        _validate_database(
            database_rollback_evidence.expanduser().resolve(),
            expected_binding=expected_binding,
            expected_identity=expected_identity,
        ),
        *_validate_service(
            service_rollback_evidence.expanduser().resolve(),
            expected_binding=expected_binding,
            expected_identity=expected_identity,
            public_path=public_path,
            public_payload=public_payload,
            public_validation_path=public_validation_path,
        ),
        _validate_feed(
            feed_rollback_evidence.expanduser().resolve(),
            expected_binding=expected_binding,
            expected_identity=expected_identity,
        ),
        public_component,
    ]
    if [str(item["name"]) for item in components] != [
        "database",
        "service_code",
        "environment",
        "compose",
        "kong",
        "prior_feed",
        "public_8443_reopen",
    ]:
        raise ValueError("production rollback component set is incomplete")
    return {
        "schema": OUTPUT_SCHEMA,
        "status": "ready",
        "release_version": "2.2.2",
        "generated_at": (generated_at or datetime.now(UTC)).astimezone(UTC).isoformat(),
        "binding": expected_binding,
        "production_identity_sha256": expected_identity,
        "production_identity_verified": True,
        "rollback_ready": True,
        "components": components,
        "verification": {
            "commands_present": True,
            "readbacks_verified": True,
            "public_8443_reopen_verified": True,
            "production_untouched": True,
        },
    }


def _write_immutable(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def _feed_restore_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Restore one exact prior COS feed")
    parser.add_argument("--prior-feed", type=Path, required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--remote-key", required=True)
    parser.add_argument("--coscmd", type=Path, required=True)
    parser.add_argument("--i-understand-feed-rollback", action="store_true")
    args = parser.parse_args(argv)
    if not args.i_understand_feed_rollback:
        raise SystemExit("feed restore requires --i-understand-feed-rollback")
    feed = args.prior_feed.expanduser().resolve()
    expected = _clean_hex(
        args.expected_sha256,
        length=64,
        field="expected prior feed SHA-256",
    )
    if not feed.is_file() or _sha256(feed) != expected:
        raise ValueError("prior feed is missing or has a SHA-256 mismatch")
    remote_key = _require_concrete(args.remote_key, field="feed restore remote key")
    if not remote_key.replace("\\", "/").endswith("/releases.win.json"):
        raise ValueError("feed restore remote key must target releases.win.json")
    coscmd = args.coscmd.expanduser().resolve()
    if not coscmd.is_file():
        raise ValueError("coscmd executable does not exist")
    completed = subprocess.run(
        [str(coscmd), "upload", str(feed), remote_key],
        check=False,
        timeout=600,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"coscmd feed restore failed with exit {completed.returncode}")
    print("prior feed uploaded; run feed-verify before declaring rollback complete")
    return 0


def _feed_verify_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Read back and hash one COS feed")
    parser.add_argument("--feed-url", required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--expected-bytes", type=int, required=True)
    parser.add_argument("--expected-production-identity-sha256", required=True)
    parser.add_argument("--restore-command-sha256", required=True)
    parser.add_argument("--json-out", type=Path, required=True)
    args = parser.parse_args(argv)
    expected_sha256 = _clean_hex(
        args.expected_sha256,
        length=64,
        field="expected feed SHA-256",
    )
    expected_identity = _clean_hex(
        args.expected_production_identity_sha256,
        length=64,
        field="expected production identity SHA-256",
    )
    restore_command_sha256 = _clean_hex(
        args.restore_command_sha256,
        length=64,
        field="restore command SHA-256",
    )
    if args.expected_bytes <= 0:
        raise ValueError("expected feed bytes must be positive")
    parsed = urlsplit(args.feed_url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.path.endswith("/releases.win.json")
    ):
        raise ValueError("feed URL must be a credential-free HTTPS releases.win.json URL")
    output = args.json_out.expanduser().resolve()
    if output.exists():
        raise ValueError(f"refusing to overwrite immutable output: {output}")
    request = urllib.request.Request(
        args.feed_url,
        headers={"Cache-Control": "no-cache"},
    )
    digest = hashlib.sha256()
    actual_bytes = 0
    with urllib.request.urlopen(request, timeout=60) as response:
        for chunk in iter(lambda: response.read(1024 * 1024), b""):
            digest.update(chunk)
            actual_bytes += len(chunk)
    if actual_bytes != args.expected_bytes or digest.hexdigest() != expected_sha256:
        raise RuntimeError("remote feed size or SHA-256 mismatch")
    command_contract = ["feed-verify", *argv]
    payload = {
        "schema": FEED_READBACK_SCHEMA,
        "status": "passed",
        "mode": "read_only",
        "target": {
            "environment": "production",
            "identity_sha256": expected_identity,
        },
        "feed_url": args.feed_url,
        "prior_feed_sha256": expected_sha256,
        "restore_command_sha256": restore_command_sha256,
        "verification_command_sha256": _canonical_sha256(command_contract),
    }
    _write_immutable(output, payload)
    print(output)
    return 0


def _binding_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-rollback-evidence", type=Path, required=True)
    parser.add_argument("--service-rollback-evidence", type=Path, required=True)
    parser.add_argument("--feed-rollback-evidence", type=Path, required=True)
    parser.add_argument("--public-8443-reopen-evidence", type=Path, required=True)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--expected-tree", required=True)
    parser.add_argument("--expected-source-archive-sha256", required=True)
    parser.add_argument("--expected-production-identity-sha256", required=True)
    parser.add_argument("--json-out", type=Path, required=True)
    args = parser.parse_args(argv)
    output = args.json_out.expanduser().resolve()
    if output.exists():
        raise ValueError(f"refusing to overwrite immutable output: {output}")
    input_paths = {
        args.database_rollback_evidence.expanduser().resolve(),
        args.service_rollback_evidence.expanduser().resolve(),
        args.feed_rollback_evidence.expanduser().resolve(),
        args.public_8443_reopen_evidence.expanduser().resolve(),
    }
    if output in input_paths:
        raise ValueError("output must not alias an input evidence file")
    payload = build_binding(
        database_rollback_evidence=args.database_rollback_evidence,
        service_rollback_evidence=args.service_rollback_evidence,
        feed_rollback_evidence=args.feed_rollback_evidence,
        public_8443_reopen_evidence=args.public_8443_reopen_evidence,
        expected_commit=args.expected_commit,
        expected_tree=args.expected_tree,
        expected_source_archive_sha256=args.expected_source_archive_sha256,
        expected_production_identity_sha256=args.expected_production_identity_sha256,
    )
    _write_immutable(output, payload)
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw[:1] == ["feed-restore"]:
        return _feed_restore_main(raw[1:])
    if raw[:1] == ["feed-verify"]:
        return _feed_verify_main(raw[1:])
    return _binding_main(raw)


if __name__ == "__main__":
    raise SystemExit(main())
