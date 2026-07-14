#!/usr/bin/env python3
"""Prove the pre-release retirement of the public legacy 8443 ingress.

The verifier is deliberately mechanism-neutral: it never changes a firewall,
security group, Nginx, or a container.  It binds machine snapshots produced by
the deployment lane to the exact 2.2.2 source identity and fails closed unless
the public-only closure, post-close public probes and
an immutable reopen command set all agree.
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import platform
import socket
import ssl
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

RELEASE_EVIDENCE_SCHEMA = "costflow.release_evidence.v1"
EVIDENCE_TYPE = "public_ingress_cutover"
SNAPSHOT_SCHEMA = "costflow.public_8443_ingress_snapshot.v1"
PROBE_SCHEMA = "costflow.public_ingress_probe.v1"
PROBE_RUNNER_SCHEMA = "costflow.public_probe_runner.v1"
ROLLBACK_SCHEMA = "costflow.public_8443_reopen_plan.v1"
ROLLBACK_VALIDATION_SCHEMA = "costflow.public_8443_reopen_validation.v1"
FAILURE_REOPEN_SCHEMA = "costflow.public_8443_failure_reopen.v1"
DOMAIN_HEALTH_URLS = {
    "supabase_auth": "https://api.costflowx.com/auth/v1/health",
    "business_api": "https://api.costflowx.com/business-api/health",
    "admin_api": "https://api.costflowx.com/admin-api/health",
    "ai_gateway": "https://api.costflowx.com/ai/health",
}
_INTERNAL_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in (
        "10.0.0.0/8",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)
_SENSITIVE_TOKENS = ("password=", "secret=", "token=", "private_key=", "access_key=")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _load_json_object(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON root must be an object: {path}")
    return payload


def _parse_time(value: object, *, field: str) -> datetime:
    raw = str(value or "").strip()
    if raw.endswith("Z"):
        raw = f"{raw[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a timezone")
    return parsed.astimezone(UTC)


def _clean_hex(value: object, *, length: int, field: str) -> str:
    clean = str(value or "").strip().lower()
    if len(clean) != length or any(char not in "0123456789abcdef" for char in clean):
        raise ValueError(f"{field} must be {length} hexadecimal characters")
    return clean


def _resolve_artifact(
    descriptor: object,
    *,
    parent: Path,
    label: str,
    failures: list[str],
) -> tuple[Path | None, str]:
    raw = descriptor if isinstance(descriptor, dict) else {}
    raw_path = Path(str(raw.get("path") or ""))
    path = raw_path if raw_path.is_absolute() else parent / raw_path
    path = path.resolve()
    expected = str(raw.get("sha256") or "").strip().lower()
    if len(expected) != 64 or any(char not in "0123456789abcdef" for char in expected):
        failures.append(f"{label} SHA-256 is invalid")
        return None, ""
    if not path.is_file():
        failures.append(f"{label} file is missing: {path}")
        return None, expected
    actual = _sha256(path)
    if actual != expected:
        failures.append(f"{label} SHA-256 mismatch")
        return path, actual
    return path, actual


def _artifact(path: Path, *, label: str) -> dict[str, Any]:
    return {
        "label": label,
        "path": str(path.resolve()),
        "size": path.stat().st_size,
        "sha256": _sha256(path),
    }


def _is_public_ingress_rule(entry: object) -> bool:
    row = entry if isinstance(entry, dict) else {}
    if row.get("enabled") is not True:
        return False
    sources = row.get("sources")
    if not isinstance(sources, list) or not sources:
        return False
    for value in sources:
        raw = str(value or "").strip().lower()
        if raw in {"*", "any"}:
            return True
        try:
            source = ipaddress.ip_network(raw, strict=False)
        except ValueError:
            # An unparseable source is not proof of a private-only rule.
            return True
        if not any(
            source.version == internal.version and source.subnet_of(internal)
            for internal in _INTERNAL_NETWORKS
        ):
            return True
    return False


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _validate_full_entry_smoke(
    raw: object, *, prefix: str, failures: list[str]
) -> datetime | None:
    smoke = raw if isinstance(raw, dict) else {}
    if smoke.get("urls") != DOMAIN_HEALTH_URLS:
        failures.append(f"{prefix} URLs do not exactly cover api.costflowx.com entries")
    if smoke.get("system_public_ca") is not True:
        failures.append(f"{prefix} did not use the system public CA store")
    if smoke.get("hostname_verified") is not True:
        failures.append(f"{prefix} did not verify the api.costflowx.com hostname")
    results = smoke.get("results")
    results = results if isinstance(results, dict) else {}
    if set(results) != set(DOMAIN_HEALTH_URLS):
        failures.append(f"{prefix} results do not exactly cover every public entry")
    for name, url in DOMAIN_HEALTH_URLS.items():
        result = results.get(name)
        result = result if isinstance(result, dict) else {}
        if result.get("url") != url:
            failures.append(f"{prefix} {name} URL mismatch")
        if result.get("status_code") != 200 or result.get("passed") is not True:
            failures.append(f"{prefix} {name} did not return a terminal HTTP 200 pass")
    observed = smoke.get("observed_at")
    if observed is None:
        return None
    try:
        return _parse_time(observed, field=f"{prefix}.observed_at")
    except ValueError as exc:
        failures.append(str(exc))
        return None


def _validate_binding(
    payload: dict[str, Any],
    *,
    expected_commit: str,
    expected_tree: str,
    expected_archive: str,
    prefix: str,
    failures: list[str],
) -> None:
    binding = payload.get("binding")
    binding = binding if isinstance(binding, dict) else {}
    expected = {
        "commit": expected_commit,
        "tree": expected_tree,
        "source_archive_sha256": expected_archive,
    }
    for field, value in expected.items():
        if str(binding.get(field) or "").strip().lower() != value:
            failures.append(f"{prefix} {field} does not match the exact source binding")


def _validate_production_smoke(
    path: Path,
    *,
    expected_commit: str,
    expected_tree: str,
    expected_archive: str,
    failures: list[str],
) -> datetime | None:
    try:
        payload = _load_json_object(path)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        failures.append(f"production_smoke evidence is unreadable: {exc}")
        return None
    if payload.get("schema") != RELEASE_EVIDENCE_SCHEMA:
        failures.append(f"production_smoke schema must equal {RELEASE_EVIDENCE_SCHEMA}")
    if payload.get("evidence_type") != "production_smoke":
        failures.append("production_smoke evidence_type mismatch")
    if payload.get("release_version") != "2.2.2":
        failures.append("production_smoke release_version must equal 2.2.2")
    if payload.get("terminal_status") != "passed" or payload.get("ready") is not True:
        failures.append("production_smoke is not terminal passed")
    _validate_binding(
        payload,
        expected_commit=expected_commit,
        expected_tree=expected_tree,
        expected_archive=expected_archive,
        prefix="production_smoke",
        failures=failures,
    )
    observed = _validate_full_entry_smoke(
        payload.get("full_entry_smoke"), prefix="pre-close full-entry smoke", failures=failures
    )
    artifacts = payload.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        failures.append("production_smoke has no machine artifacts")
    else:
        for index, descriptor in enumerate(artifacts):
            _resolve_artifact(
                descriptor,
                parent=path.parent,
                label=f"production_smoke artifact[{index}]",
                failures=failures,
            )
    return observed


def _load_snapshot(
    path: Path, *, expected_phase: str, failures: list[str]
) -> tuple[dict[str, Any], datetime | None]:
    try:
        payload = _load_json_object(path)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        failures.append(f"{expected_phase} ingress snapshot is unreadable: {exc}")
        return {}, None
    if payload.get("schema") != SNAPSHOT_SCHEMA:
        failures.append(f"{expected_phase} ingress snapshot schema must equal {SNAPSHOT_SCHEMA}")
    if payload.get("phase") != expected_phase:
        failures.append(f"{expected_phase} ingress snapshot phase mismatch")
    try:
        captured_at = _parse_time(payload.get("captured_at"), field=f"{expected_phase}.captured_at")
    except ValueError as exc:
        failures.append(str(exc))
        captured_at = None
    return payload, captured_at


def _validate_snapshots(
    before: dict[str, Any], after: dict[str, Any], *, failures: list[str]
) -> dict[str, Any]:
    before_listeners = before.get("public_ingress_rules")
    after_listeners = after.get("public_ingress_rules")
    before_listeners = before_listeners if isinstance(before_listeners, list) else []
    after_listeners = after_listeners if isinstance(after_listeners, list) else []
    before_8443 = [
        item
        for item in before_listeners
        if isinstance(item, dict)
        and item.get("port") == 8443
        and str(item.get("protocol") or "").lower() == "tcp"
        and _is_public_ingress_rule(item)
    ]
    after_8443 = [
        item
        for item in after_listeners
        if isinstance(item, dict)
        and item.get("port") == 8443
        and str(item.get("protocol") or "").lower() == "tcp"
        and _is_public_ingress_rule(item)
    ]
    if not before_8443:
        failures.append("before snapshot does not prove an open public 8443 ingress rule")
    if after_8443:
        failures.append("after snapshot still exposes a public 8443 ingress rule")

    rule_identities = [str(item.get("rule_identity") or "").strip() for item in before_8443]
    if any(not identity for identity in rule_identities):
        failures.append("before snapshot public TCP/8443 rule identity is missing")
    if len(set(rule_identities)) != len(rule_identities):
        failures.append("before snapshot public TCP/8443 rule identities are not unique")
    expected_identities = sorted(identity for identity in rule_identities if identity)
    after_by_identity = {
        str(item.get("rule_identity") or "").strip(): item
        for item in after_listeners
        if isinstance(item, dict) and str(item.get("rule_identity") or "").strip()
    }
    for item in before_8443:
        identity = str(item.get("rule_identity") or "").strip()
        if not identity:
            continue
        closed = after_by_identity.get(identity)
        if not isinstance(closed, dict):
            failures.append(f"after snapshot omits the closed public rule identity {identity}")
            continue
        before_shape = {key: value for key, value in item.items() if key != "enabled"}
        after_shape = {key: value for key, value in closed.items() if key != "enabled"}
        if before_shape != after_shape or closed.get("enabled") is not False:
            failures.append(
                f"after snapshot does not preserve and disable public rule identity {identity}"
            )

    other_before = [
        item
        for item in before_listeners
        if not isinstance(item, dict)
        or str(item.get("rule_identity") or "").strip() not in expected_identities
    ]
    other_after = [
        item
        for item in after_listeners
        if not isinstance(item, dict)
        or str(item.get("rule_identity") or "").strip() not in expected_identities
    ]
    other_unchanged = _canonical(other_before) == _canonical(other_after)
    if not other_unchanged:
        failures.append("public ingress scope changed beyond public 8443")

    network_unchanged = _canonical(before.get("internal_container_network")) == _canonical(
        after.get("internal_container_network")
    )
    if not network_unchanged:
        failures.append("internal container network changed during public 8443 closure")
    before_health = before.get("internal_health")
    after_health = after.get("internal_health")
    health_unchanged = (
        isinstance(before_health, dict)
        and bool(before_health)
        and before_health == after_health
        and all(value == 200 for value in before_health.values())
    )
    if not health_unchanged:
        failures.append("internal container health did not remain unchanged and HTTP 200")

    endpoint = before.get("legacy_public_endpoint")
    endpoint = endpoint if isinstance(endpoint, dict) else {}
    endpoint_host = str(endpoint.get("host") or "").strip()
    if not endpoint_host or endpoint.get("port") != 8443:
        failures.append("before snapshot legacy public endpoint must identify host and TCP/8443")
    if endpoint != after.get("legacy_public_endpoint"):
        failures.append("legacy public endpoint identity changed between snapshots")
    try:
        server_machine_id = _clean_hex(
            before.get("server_machine_id_sha256"),
            length=64,
            field="before.server_machine_id_sha256",
        )
    except ValueError as exc:
        failures.append(str(exc))
        server_machine_id = ""
    if str(after.get("server_machine_id_sha256") or "").strip().lower() != server_machine_id:
        failures.append("server machine identity changed between snapshots")

    ordered_before_rules = sorted(
        before_8443, key=lambda item: str(item.get("rule_identity") or "")
    )
    return {
        "public_8443_open_before": bool(before_8443),
        "public_8443_open_after": bool(after_8443),
        "other_public_ingress_unchanged": other_unchanged,
        "internal_container_network_unchanged": network_unchanged and health_unchanged,
        "public_rule_identities": expected_identities,
        "original_public_rules_sha256": _canonical_sha256(ordered_before_rules),
        "legacy_public_endpoint": {"host": endpoint_host, "port": endpoint.get("port")},
        "server_machine_id_sha256": server_machine_id,
    }


def _validate_probe_runner_attestation(
    path: Path,
    *,
    server_machine_id_sha256: str,
    expected_runner_machine_id_sha256: str,
    failures: list[str],
) -> tuple[bool, datetime | None]:
    failure_count = len(failures)
    try:
        payload = _load_json_object(path)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        failures.append(f"public probe runner attestation is unreadable: {exc}")
        return False, None
    if payload.get("schema") != PROBE_RUNNER_SCHEMA:
        failures.append(f"public probe runner schema must equal {PROBE_RUNNER_SCHEMA}")
    if payload.get("terminal_status") != "passed" or payload.get("ready") is not True:
        failures.append("public probe runner attestation is not terminal passed")
    if payload.get("network_origin") != "public_internet":
        failures.append("public probe runner is not attested as a public Internet origin")
    try:
        runner_machine_id = _clean_hex(
            payload.get("runner_machine_id_sha256"),
            length=64,
            field="probe_runner.runner_machine_id_sha256",
        )
    except ValueError as exc:
        failures.append(str(exc))
        runner_machine_id = ""
    if runner_machine_id != expected_runner_machine_id_sha256:
        failures.append("public probe runner identity does not bind the post-close probe")
    try:
        attested_server_id = _clean_hex(
            payload.get("server_machine_id_sha256"),
            length=64,
            field="probe_runner.server_machine_id_sha256",
        )
    except ValueError as exc:
        failures.append(str(exc))
        attested_server_id = ""
    if not server_machine_id_sha256 or attested_server_id != server_machine_id_sha256:
        failures.append("public probe runner does not bind the target server identity")
    if runner_machine_id and runner_machine_id == attested_server_id:
        failures.append("public probe runner is not distinct from the target server")

    raw_egress_ip = str(payload.get("egress_ip") or "").strip()
    try:
        egress_ip = ipaddress.ip_address(raw_egress_ip)
    except ValueError:
        failures.append("public probe runner egress IP is invalid")
    else:
        if not egress_ip.is_global:
            failures.append("public probe runner egress IP is not globally routable")
    if payload.get("egress_ip_sha256") != hashlib.sha256(
        raw_egress_ip.encode("utf-8")
    ).hexdigest():
        failures.append("public probe runner egress IP hash mismatch")
    try:
        observed_at = _parse_time(
            payload.get("observed_at"), field="probe_runner.observed_at"
        )
        if observed_at > datetime.now(UTC):
            failures.append("public probe runner attestation contains a future timestamp")
    except ValueError as exc:
        failures.append(str(exc))
        observed_at = None
    return len(failures) == failure_count, observed_at


def _validate_probe(
    path: Path,
    *,
    expected_endpoint: dict[str, Any],
    server_machine_id_sha256: str,
    failures: list[str],
) -> tuple[datetime | None, bool, bool]:
    try:
        payload = _load_json_object(path)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        failures.append(f"post-close external probe is unreadable: {exc}")
        return None, False, False
    if payload.get("schema") != PROBE_SCHEMA:
        failures.append(f"post-close external probe schema must equal {PROBE_SCHEMA}")
    if payload.get("terminal_status") != "passed" or payload.get("ready") is not True:
        failures.append("post-close external probe is not terminal passed")
    if payload.get("network_origin") != "external":
        failures.append("post-close probe must run from an external network origin")
    try:
        origin_machine_id = _clean_hex(
            payload.get("origin_machine_id_sha256"),
            length=64,
            field="post_close_probe.origin_machine_id_sha256",
        )
    except ValueError as exc:
        failures.append(str(exc))
        origin_machine_id = ""
    if not server_machine_id_sha256 or origin_machine_id == server_machine_id_sha256:
        failures.append("post-close probe did not prove a distinct external machine origin")
    runner_path, _ = _resolve_artifact(
        payload.get("runner_attestation"),
        parent=path.parent,
        label="public probe runner attestation",
        failures=failures,
    )
    public_runner_proven = False
    runner_observed_at = None
    if runner_path is not None:
        public_runner_proven, runner_observed_at = _validate_probe_runner_attestation(
            runner_path,
            server_machine_id_sha256=server_machine_id_sha256,
            expected_runner_machine_id_sha256=origin_machine_id,
            failures=failures,
        )
    legacy = payload.get("legacy_tcp")
    legacy = legacy if isinstance(legacy, dict) else {}
    observed_endpoint = {
        "host": str(legacy.get("host") or "").strip(),
        "port": legacy.get("port"),
    }
    if observed_endpoint != expected_endpoint:
        failures.append("post-close legacy TCP probe does not target the exact before-snapshot endpoint")
    if legacy.get("reachable") is not False:
        failures.append("old public 8443 endpoint remains reachable")
    _validate_full_entry_smoke(
        payload.get("domain_https"), prefix="post-close full-entry smoke", failures=failures
    )
    try:
        observed_at = _parse_time(payload.get("observed_at"), field="post_close_probe.observed_at")
    except ValueError as exc:
        failures.append(str(exc))
        observed_at = None
    if (
        observed_at is not None
        and runner_observed_at is not None
        and runner_observed_at > observed_at
    ):
        failures.append("public probe runner attestation was recorded after the probe")
        public_runner_proven = False
    return observed_at, legacy.get("reachable") is False, public_runner_proven


def _local_machine_id_sha256() -> str:
    identity = f"{platform.node()}|{uuid.getnode():012x}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _operation_set(
    value: object,
    *,
    field: str,
    expected_rule_identities: list[str],
    failures: list[str],
) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not value:
        failures.append(f"reopen plan operations.{field} must be a non-empty operation list")
        return []
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    required_keys = {"rule_identity", "protocol", "port", "argv"}
    for index, operation in enumerate(value):
        if not isinstance(operation, dict) or set(operation) != required_keys:
            failures.append(
                f"reopen plan operations.{field}[{index}] does not match the exact operation schema"
            )
            continue
        identity = str(operation.get("rule_identity") or "").strip()
        if identity not in expected_rule_identities or identity in seen:
            failures.append(
                f"reopen plan operations.{field}[{index}] has an unbound or duplicate rule identity"
            )
            continue
        seen.add(identity)
        if str(operation.get("protocol") or "").lower() != "tcp" or operation.get("port") != 8443:
            failures.append(
                f"reopen plan operations.{field}[{index}] must bind TCP/8443"
            )
            continue
        argv = operation.get("argv")
        if not isinstance(argv, list) or not argv or any(
            not isinstance(argument, str) or not argument.strip() for argument in argv
        ):
            failures.append(
                f"reopen plan operations.{field}[{index}].argv is not a non-empty argv array"
            )
            continue
        lowered = " ".join(argv).lower()
        if any(token in lowered for token in _SENSITIVE_TOKENS):
            failures.append(f"reopen plan operations.{field}[{index}] contains an inline secret")
            continue
        command = Path(argv[0]).name.lower()
        expected_action = {
            "close": "deletefirewallrules",
            "reopen": "createfirewallrules",
            "verify_reopened": "describefirewallrules",
        }[field]
        if (
            command not in {"tccli", "tccli.exe"}
            or len(argv) < 3
            or argv[1].lower() != "lighthouse"
            or argv[2].lower() != expected_action
        ):
            failures.append(
                f"reopen plan operations.{field}[{index}] is not the expected tccli Lighthouse provider action"
            )
            continue
        if "--InstanceId" not in argv or "--region" not in argv:
            failures.append(
                f"reopen plan operations.{field}[{index}] lacks provider instance/region context"
            )
            continue
        if field != "verify_reopened" and not (
            "--FirewallRules.0.Protocol" in argv
            and "TCP" in argv
            and "--FirewallRules.0.Port" in argv
            and "8443" in argv
        ):
            failures.append(
                f"reopen plan operations.{field}[{index}] does not bind the provider action to TCP/8443"
            )
            continue
        cleaned.append(operation)
    if sorted(seen) != expected_rule_identities:
        failures.append(
            f"reopen plan operations.{field} does not cover every closed public rule identity"
        )
    return cleaned


def _validate_rollback(
    path: Path,
    *,
    expected_rule_identities: list[str],
    original_public_rules_sha256: str,
    failures: list[str],
) -> tuple[bool, Path | None]:
    failure_count = len(failures)
    try:
        payload = _load_json_object(path)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        failures.append(f"public 8443 reopen plan is unreadable: {exc}")
        return False, None
    if payload.get("schema") != ROLLBACK_SCHEMA:
        failures.append(f"reopen plan schema must equal {ROLLBACK_SCHEMA}")
    if payload.get("scope") != "public_8443_only":
        failures.append("reopen plan scope must equal public_8443_only")
    if payload.get("public_rule_identities") != expected_rule_identities:
        failures.append("reopen plan public rule identities do not match the closed snapshot rules")
    operations = payload.get("operations")
    operations = operations if isinstance(operations, dict) else {}
    if set(operations) != {"close", "reopen", "verify_reopened"}:
        failures.append("reopen plan operations must exactly contain close/reopen/verify_reopened")
    close_operations = _operation_set(
        operations.get("close"),
        field="close",
        expected_rule_identities=expected_rule_identities,
        failures=failures,
    )
    reopen_operations = _operation_set(
        operations.get("reopen"),
        field="reopen",
        expected_rule_identities=expected_rule_identities,
        failures=failures,
    )
    verify_operations = _operation_set(
        operations.get("verify_reopened"),
        field="verify_reopened",
        expected_rule_identities=expected_rule_identities,
        failures=failures,
    )
    if close_operations and close_operations == reopen_operations:
        failures.append("reopen operations are identical to close operations")
    if payload.get("internal_container_changes") != []:
        failures.append("reopen plan must preserve internal container communication")

    validation_path, _ = _resolve_artifact(
        payload.get("validation_artifact"),
        parent=path.parent,
        label="rollback validation",
        failures=failures,
    )
    validation: dict[str, Any] = {}
    if validation_path is not None:
        try:
            validation = _load_json_object(validation_path)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            failures.append(f"rollback validation is unreadable: {exc}")
    if validation.get("schema") != ROLLBACK_VALIDATION_SCHEMA:
        failures.append(f"rollback validation schema must equal {ROLLBACK_VALIDATION_SCHEMA}")
    if validation.get("mode") != "provider_read_only" or validation.get("exit_code") != 0:
        failures.append("rollback validation did not pass in provider_read_only mode")
    if validation.get("public_rule_identities") != expected_rule_identities:
        failures.append("rollback validation rule identities do not match the closed snapshot rules")
    if validation.get("protocol") != "tcp" or validation.get("port") != 8443:
        failures.append("rollback validation does not bind TCP/8443")
    if validation.get("command_set_sha256") != _canonical_sha256(operations):
        failures.append("rollback validation does not bind the exact structured command set")
    if validation.get("original_public_rules_sha256") != original_public_rules_sha256:
        failures.append("rollback validation does not bind the original public rules")

    tool = validation.get("tool")
    tool = tool if isinstance(tool, dict) else {}
    resolved_tool = Path(str(tool.get("resolved_path") or ""))
    provider_tool_valid = True
    if tool.get("executable") != "tccli" or tool.get("available") is not True:
        failures.append("rollback provider tool is not an available tccli executable")
        provider_tool_valid = False
    if not resolved_tool.is_absolute() or not resolved_tool.is_file():
        failures.append("rollback provider tool path is not a real executable file")
        provider_tool_valid = False
    elif tool.get("resolved_path_sha256") != _sha256(resolved_tool):
        failures.append("rollback provider tool executable SHA-256 mismatch")
        provider_tool_valid = False

    validation_parent = validation_path.parent if validation_path is not None else path.parent
    tool_version_path, _ = _resolve_artifact(
        validation.get("tool_version_artifact"),
        parent=validation_parent,
        label="rollback provider tool version artifact",
        failures=failures,
    )
    if tool_version_path is not None:
        try:
            tool_version = _load_json_object(tool_version_path)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            failures.append(f"rollback provider tool version artifact is unreadable: {exc}")
        else:
            if (
                tool_version.get("executable") != "tccli"
                or not str(tool_version.get("version") or "").strip()
                or tool_version.get("exit_code") != 0
            ):
                failures.append("rollback provider tool version was not proven")
    elif provider_tool_valid:
        failures.append("rollback provider tool version artifact is missing")

    auth_context = validation.get("auth_context")
    auth_context = auth_context if isinstance(auth_context, dict) else {}
    if (
        auth_context.get("provider") != "tencentcloud"
        or auth_context.get("verified") is not True
        or auth_context.get("secrets_emitted") is not False
    ):
        failures.append("rollback provider authentication context is not safely verified")
    try:
        _clean_hex(
            auth_context.get("principal_fingerprint_sha256"),
            length=64,
            field="rollback.auth_context.principal_fingerprint_sha256",
        )
    except ValueError as exc:
        failures.append(str(exc))

    readback_path, _ = _resolve_artifact(
        validation.get("provider_readback_artifact"),
        parent=validation_parent,
        label="rollback provider firewall readback artifact",
        failures=failures,
    )
    if readback_path is not None:
        try:
            readback = _load_json_object(readback_path)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            failures.append(f"rollback provider firewall readback is unreadable: {exc}")
        else:
            if (
                readback.get("provider") != "tencentcloud_lighthouse"
                or readback.get("action") != "DescribeFirewallRules"
                or readback.get("public_rule_identities") != expected_rule_identities
                or readback.get("original_public_rules_sha256")
                != original_public_rules_sha256
                or not isinstance(readback.get("firewall_version"), int)
                or isinstance(readback.get("firewall_version"), bool)
                or readback.get("firewall_version") <= 0
            ):
                failures.append("rollback provider firewall readback does not bind the original rules")
            try:
                _clean_hex(
                    readback.get("request_id_sha256"),
                    length=64,
                    field="rollback.provider_readback.request_id_sha256",
                )
            except ValueError as exc:
                failures.append(str(exc))
    elapsed_ms = validation.get("elapsed_ms")
    if not isinstance(elapsed_ms, int) or isinstance(elapsed_ms, bool) or elapsed_ms <= 0:
        failures.append("rollback provider validation elapsed_ms is missing or invalid")
    try:
        validated_at = _parse_time(
            validation.get("validated_at"), field="rollback.validation.validated_at"
        )
        if validated_at > datetime.now(UTC):
            failures.append("rollback validation contains a future timestamp")
    except ValueError as exc:
        failures.append(str(exc))
    ready = bool(close_operations and reopen_operations and verify_operations)
    return ready and len(failures) == failure_count, validation_path


def _validate_failure_reopen(
    path: Path,
    *,
    rollback_plan_path: Path,
    post_close_probe_path: Path,
    expected_rule_identities: list[str],
    original_public_rules_sha256: str,
    internal_container_network: object,
    closed_at: datetime | None,
    failures: list[str],
) -> bool:
    failure_count = len(failures)
    try:
        payload = _load_json_object(path)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        failures.append(f"failure reopen proof is unreadable: {exc}")
        return False
    if payload.get("schema") != FAILURE_REOPEN_SCHEMA:
        failures.append(f"failure reopen proof schema must equal {FAILURE_REOPEN_SCHEMA}")
    if payload.get("terminal_status") != "passed" or payload.get("ready") is not True:
        failures.append("failure reopen proof is not terminal passed")
    if payload.get("scope") != "public_8443_only":
        failures.append("failure reopen proof scope must equal public_8443_only")
    if payload.get("public_rule_identities") != expected_rule_identities:
        failures.append("failure reopen proof rule identities do not match the closed rules")
    if payload.get("original_public_rules_sha256") != original_public_rules_sha256:
        failures.append("failure reopen proof does not bind the original public rules")
    if payload.get("triggered_by_post_close_probe_sha256") != _sha256(post_close_probe_path):
        failures.append("failure reopen proof does not bind the failed post-close probe")
    if payload.get("rollback_plan_sha256") != _sha256(rollback_plan_path):
        failures.append("failure reopen proof does not bind the verified rollback plan")
    try:
        rollback = _load_json_object(rollback_plan_path)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        failures.append(f"failure reopen proof cannot reload rollback plan: {exc}")
        rollback = {}
    operations = rollback.get("operations")
    operations = operations if isinstance(operations, dict) else {}
    if payload.get("reopen_command_set_sha256") != _canonical_sha256(
        operations.get("reopen")
    ):
        failures.append("failure reopen proof does not bind the exact reopen command set")
    if payload.get("exit_code") != 0:
        failures.append("failure reopen command did not exit zero")
    if payload.get("internal_container_changes") != []:
        failures.append("failure reopen proof changed internal container communication")
    readback = payload.get("readback")
    readback = readback if isinstance(readback, dict) else {}
    if readback.get("public_8443_open") is not True:
        failures.append("failure reopen readback does not prove public 8443 reopened")
    if readback.get("public_rule_identities") != expected_rule_identities:
        failures.append("failure reopen readback does not prove the exact public rules reopened")
    if readback.get("internal_container_network_sha256") != _canonical_sha256(
        internal_container_network
    ):
        failures.append("failure reopen readback does not preserve internal container networking")
    try:
        completed_at = _parse_time(
            payload.get("completed_at"), field="failure_reopen.completed_at"
        )
        if closed_at is not None and completed_at < closed_at:
            failures.append("failure reopen completed before the public 8443 closure")
        if completed_at > datetime.now(UTC):
            failures.append("failure reopen proof contains a future timestamp")
    except ValueError as exc:
        failures.append(str(exc))
    return len(failures) == failure_count


def collect_public_ingress_cutover_evidence(
    *,
    production_smoke_path: Path,
    before_snapshot_path: Path,
    after_snapshot_path: Path,
    post_close_probe_path: Path,
    rollback_plan_path: Path,
    failure_reopen_path: Path | None = None,
    expected_commit: str,
    expected_tree: str,
    expected_source_archive_sha256: str,
) -> dict[str, Any]:
    """Validate raw machine artifacts and return prepared-release evidence."""

    failures: list[str] = []
    try:
        commit = _clean_hex(expected_commit, length=40, field="expected_commit")
        tree = _clean_hex(expected_tree, length=40, field="expected_tree")
        archive = _clean_hex(
            expected_source_archive_sha256,
            length=64,
            field="expected_source_archive_sha256",
        )
    except ValueError as exc:
        failures.append(str(exc))
        commit = str(expected_commit or "").strip().lower()
        tree = str(expected_tree or "").strip().lower()
        archive = str(expected_source_archive_sha256 or "").strip().lower()

    paths = {
        "production_smoke": Path(production_smoke_path).resolve(),
        "before_snapshot": Path(before_snapshot_path).resolve(),
        "after_snapshot": Path(after_snapshot_path).resolve(),
        "post_close_probe": Path(post_close_probe_path).resolve(),
        "rollback_plan": Path(rollback_plan_path).resolve(),
    }
    for label, path in paths.items():
        if not path.is_file():
            failures.append(f"{label} evidence file is missing: {path}")

    pre_smoke_at = None
    rollback_validation_path = None
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    before_at = None
    after_at = None
    post_probe_at = None
    legacy_unreachable = False
    public_runner_proven = False
    reopen_preserved = False
    failure_reopen_proven = False
    if paths["production_smoke"].is_file():
        pre_smoke_at = _validate_production_smoke(
            paths["production_smoke"],
            expected_commit=commit,
            expected_tree=tree,
            expected_archive=archive,
            failures=failures,
        )
    if paths["before_snapshot"].is_file():
        before, before_at = _load_snapshot(
            paths["before_snapshot"], expected_phase="before", failures=failures
        )
    if paths["after_snapshot"].is_file():
        after, after_at = _load_snapshot(
            paths["after_snapshot"], expected_phase="after", failures=failures
        )
    scope = _validate_snapshots(before, after, failures=failures)
    if paths["post_close_probe"].is_file():
        post_probe_at, legacy_unreachable, public_runner_proven = _validate_probe(
            paths["post_close_probe"],
            expected_endpoint=scope["legacy_public_endpoint"],
            server_machine_id_sha256=scope["server_machine_id_sha256"],
            failures=failures,
        )
    if paths["rollback_plan"].is_file():
        reopen_preserved, rollback_validation_path = _validate_rollback(
            paths["rollback_plan"],
            expected_rule_identities=scope["public_rule_identities"],
            original_public_rules_sha256=scope["original_public_rules_sha256"],
            failures=failures,
        )

    if pre_smoke_at is None:
        failures.append("pre-close full-entry smoke has no observed_at timestamp")
    timestamps = (pre_smoke_at, before_at, after_at, post_probe_at)
    if all(item is not None for item in timestamps):
        assert pre_smoke_at and before_at and after_at and post_probe_at
        if not (pre_smoke_at <= before_at < after_at <= post_probe_at):
            failures.append(
                "evidence chronology must prove smoke before closure and probes after closure"
            )
        if any(item > datetime.now(UTC) for item in timestamps if item is not None):
            failures.append("public ingress cutover evidence contains a future timestamp")

    close_occurred = bool(
        scope["public_8443_open_before"] and scope["public_8443_open_after"] is False
    )
    failure_reopen_required = close_occurred and bool(failures)
    failure_reopen_resolved: Path | None = None
    if failure_reopen_required:
        if failure_reopen_path is None:
            failures.append("failure reopen proof is missing after a failed closed-port cutover")
        else:
            failure_reopen_resolved = Path(failure_reopen_path).resolve()
            if not failure_reopen_resolved.is_file():
                failures.append(
                    f"failure reopen proof is missing: {failure_reopen_resolved}"
                )
            elif paths["rollback_plan"].is_file() and paths["post_close_probe"].is_file():
                failure_reopen_proven = _validate_failure_reopen(
                    failure_reopen_resolved,
                    rollback_plan_path=paths["rollback_plan"],
                    post_close_probe_path=paths["post_close_probe"],
                    expected_rule_identities=scope["public_rule_identities"],
                    original_public_rules_sha256=scope["original_public_rules_sha256"],
                    internal_container_network=before.get("internal_container_network"),
                    closed_at=after_at,
                    failures=failures,
                )

    artifacts = [
        _artifact(path, label=label)
        for label, path in paths.items()
        if path.is_file()
    ]
    if rollback_validation_path is not None and rollback_validation_path.is_file():
        artifacts.append(_artifact(rollback_validation_path, label="rollback_validation"))
    if failure_reopen_resolved is not None and failure_reopen_resolved.is_file():
        artifacts.append(_artifact(failure_reopen_resolved, label="failure_reopen"))
    ready = not failures
    gate = {
        "schema": "costflow.public_ingress_cutover.v1",
        "production_smoke_sha256": (
            _sha256(paths["production_smoke"]) if paths["production_smoke"].is_file() else ""
        ),
        "public_rule_identities": scope["public_rule_identities"],
        "original_public_rules_sha256": scope["original_public_rules_sha256"],
        "legacy_public_endpoint": scope["legacy_public_endpoint"],
        "public_8443_open_before": scope["public_8443_open_before"],
        "public_8443_open_after": scope["public_8443_open_after"],
        "other_public_ingress_unchanged": scope["other_public_ingress_unchanged"],
        "internal_container_network_unchanged": scope[
            "internal_container_network_unchanged"
        ],
        "legacy_public_endpoint_reachable": not legacy_unreachable,
        "external_probe_distinct_machine": public_runner_proven,
        "new_domain_full_entry_healthy": not any(
            "post-close full-entry smoke" in item for item in failures
        ),
        "reopen_plan_preserved": reopen_preserved,
        "failure_reopen_required": failure_reopen_required,
        "failure_reopen_proven": failure_reopen_proven,
        "legacy_2_2_1_transition_retained": False,
    }
    return {
        "schema": RELEASE_EVIDENCE_SCHEMA,
        "evidence_type": EVIDENCE_TYPE,
        "release_version": "2.2.2",
        "binding": {
            "commit": commit,
            "tree": tree,
            "source_archive_sha256": archive,
        },
        "terminal_status": "passed" if ready else "failed",
        "ready": ready,
        "generated_at": datetime.now(UTC).isoformat(),
        "public_ingress_cutover": gate,
        "artifacts": artifacts,
        "blocking_failures": failures,
    }


def collect_live_probe(
    *,
    before_snapshot_path: Path,
    runner_attestation_path: Path,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Collect the external post-close probe with the system CA/hostname checks."""

    snapshot = _load_json_object(Path(before_snapshot_path).resolve())
    if snapshot.get("schema") != SNAPSHOT_SCHEMA or snapshot.get("phase") != "before":
        raise ValueError("live probe requires an exact before ingress snapshot")
    endpoint = snapshot.get("legacy_public_endpoint")
    endpoint = endpoint if isinstance(endpoint, dict) else {}
    legacy_host = str(endpoint.get("host") or "").strip()
    legacy_port = endpoint.get("port")
    if not legacy_host or legacy_port != 8443:
        raise ValueError("before snapshot does not identify the exact legacy TCP/8443 endpoint")
    server_machine_id = _clean_hex(
        snapshot.get("server_machine_id_sha256"),
        length=64,
        field="before.server_machine_id_sha256",
    )
    origin_machine_id = _local_machine_id_sha256()
    runner_attestation = Path(runner_attestation_path).resolve()
    runner_failures: list[str] = []
    public_runner_proven, _ = _validate_probe_runner_attestation(
        runner_attestation,
        server_machine_id_sha256=server_machine_id,
        expected_runner_machine_id_sha256=origin_machine_id,
        failures=runner_failures,
    )
    external_origin = origin_machine_id != server_machine_id and public_runner_proven
    reachable = False
    try:
        with socket.create_connection((legacy_host, legacy_port), timeout=timeout):
            reachable = True
    except OSError:
        reachable = False

    context = ssl.create_default_context()
    results: dict[str, dict[str, Any]] = {}
    for name, url in DOMAIN_HEALTH_URLS.items():
        status_code: int | None = None
        try:
            with urllib.request.urlopen(url, context=context, timeout=timeout) as response:
                status_code = response.status
        except urllib.error.HTTPError as exc:
            status_code = exc.code
        except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError):
            status_code = None
        results[name] = {"url": url, "status_code": status_code, "passed": status_code == 200}
    ready = (
        external_origin
        and not reachable
        and all(result["passed"] for result in results.values())
    )
    return {
        "schema": PROBE_SCHEMA,
        "terminal_status": "passed" if ready else "failed",
        "ready": ready,
        "observed_at": datetime.now(UTC).isoformat(),
        "network_origin": "external" if external_origin else "server_machine",
        "origin_machine_id_sha256": origin_machine_id,
        "runner_attestation": {
            "path": str(runner_attestation),
            "sha256": _sha256(runner_attestation) if runner_attestation.is_file() else "",
        },
        "legacy_tcp": {"host": legacy_host, "port": legacy_port, "reachable": reachable},
        "domain_https": {
            "urls": DOMAIN_HEALTH_URLS,
            "system_public_ca": True,
            "hostname_verified": context.check_hostname,
            "results": results,
        },
        "blocking_failures": runner_failures,
    }


def _write_immutable(path: Path, payload: dict[str, Any]) -> None:
    resolved = path.resolve()
    if resolved.exists():
        raise ValueError(f"refusing to overwrite immutable evidence: {resolved}")
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    probe = subparsers.add_parser("probe")
    probe.add_argument("--before-snapshot", type=Path, required=True)
    probe.add_argument("--runner-attestation", type=Path, required=True)
    probe.add_argument("--timeout", type=float, default=10.0)
    probe.add_argument("--json-out", type=Path, required=True)

    verify = subparsers.add_parser("verify")
    verify.add_argument("--production-smoke", type=Path, required=True)
    verify.add_argument("--before-snapshot", type=Path, required=True)
    verify.add_argument("--after-snapshot", type=Path, required=True)
    verify.add_argument("--post-close-probe", type=Path, required=True)
    verify.add_argument("--rollback-plan", type=Path, required=True)
    verify.add_argument("--failure-reopen", type=Path)
    verify.add_argument("--expected-commit", required=True)
    verify.add_argument("--expected-tree", required=True)
    verify.add_argument("--expected-source-archive-sha256", required=True)
    verify.add_argument("--json-out", type=Path, required=True)

    args = parser.parse_args(argv)
    if args.command == "probe":
        payload = collect_live_probe(
            before_snapshot_path=args.before_snapshot,
            runner_attestation_path=args.runner_attestation,
            timeout=args.timeout,
        )
    else:
        payload = collect_public_ingress_cutover_evidence(
            production_smoke_path=args.production_smoke,
            before_snapshot_path=args.before_snapshot,
            after_snapshot_path=args.after_snapshot,
            post_close_probe_path=args.post_close_probe,
            rollback_plan_path=args.rollback_plan,
            failure_reopen_path=args.failure_reopen,
            expected_commit=args.expected_commit,
            expected_tree=args.expected_tree,
            expected_source_archive_sha256=args.expected_source_archive_sha256,
        )
    _write_immutable(args.json_out, payload)
    return 0 if payload.get("ready", True) is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
