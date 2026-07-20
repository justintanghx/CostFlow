#!/usr/bin/env python3
"""Prove and explicitly execute the retirement of the public legacy 8443 ingress.

The ``verify`` and ``probe`` paths are deliberately mechanism-neutral.  The
separate ``provider-sequence`` path is an explicit production mutation gate: it
executes only a pre-validated Describe/close/Describe/reopen/Describe/close/
Describe sequence, records immutable raw-output hashes, and derives canonical
provider snapshots from every Describe response.  The existing machine and
public-probe evidence remains an independent state gate.
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import platform
import re
import socket
import ssl
import subprocess
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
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
PROVIDER_SEQUENCE_SCHEMA = "costflow.public_8443_provider_sequence.v1"
PROVIDER_SNAPSHOT_SCHEMA = "costflow.public_8443_provider_snapshot.v1"
DOMAIN_HEALTH_URLS = {
    "supabase_auth": "https://api.costflowx.com/auth/v1/health",
    "business_api": "https://api.costflowx.com/business-api/health",
    "admin_api": "https://api.costflowx.com/admin-api/health",
    "ai_gateway": "https://api.costflowx.com/ai/health",
}
RELEASE_BINDING_FIELDS = (
    "release_version",
    "commit",
    "tree",
    "source_archive_path",
    "source_archive_sha256",
    "migration_ledger_hash",
    "canonical_snapshot_sha256",
    "fixture_manifest_sha256",
    "runtime_manifest_sha256",
    "oracle_profile_hash",
    "database_fingerprint",
)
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


def _validate_full_entry_smoke(raw: object, *, prefix: str, failures: list[str]) -> datetime | None:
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


def _validate_sequence_snapshots(
    before: dict[str, Any],
    initial_closed: dict[str, Any],
    reopened: dict[str, Any],
    final_closed: dict[str, Any],
    *,
    failures: list[str],
) -> dict[str, Any]:
    scope = _validate_snapshots(before, initial_closed, failures=failures)
    state_fields = (
        "public_ingress_rules",
        "internal_container_network",
        "internal_health",
        "legacy_public_endpoint",
        "server_machine_id_sha256",
    )
    before_state = {field: before.get(field) for field in state_fields}
    initial_closed_state = {
        field: initial_closed.get(field) for field in state_fields
    }
    reopened_state = {field: reopened.get(field) for field in state_fields}
    final_closed_state = {field: final_closed.get(field) for field in state_fields}
    reopened_matches_before = _canonical(reopened_state) == _canonical(before_state)
    if not reopened_matches_before:
        failures.append(
            "reopened snapshot does not exactly restore the original public rule and network state"
        )
    final_matches_initial = _canonical(final_closed_state) == _canonical(
        initial_closed_state
    )
    if not final_matches_initial:
        failures.append(
            "final-closed snapshot does not exactly reproduce the initial closed state"
        )
    return {
        **scope,
        "reopened_snapshot_matches_before": reopened_matches_before,
        "final_closed_snapshot_matches_initial": final_matches_initial,
    }


def _validate_provider_sequence_receipt(
    path: Path,
    *,
    rollback_plan_path: Path,
    failures: list[str],
) -> datetime | None:
    try:
        payload = _load_json_object(path)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        failures.append(f"provider sequence receipt is unreadable: {exc}")
        return None
    expected_sequence = [
        {"stage": stage, "operation": operation}
        for stage, operation in (
            ("snapshot_before", "verify_reopened"),
            ("close_initial", "close"),
            ("readback_closed", "verify_reopened"),
            ("reopen", "reopen"),
            ("readback_reopened", "verify_reopened"),
            ("close_final", "close"),
            ("readback_final_closed", "verify_reopened"),
        )
    ]
    if payload.get("schema") != PROVIDER_SEQUENCE_SCHEMA:
        failures.append(f"provider sequence schema must equal {PROVIDER_SEQUENCE_SCHEMA}")
    if (
        payload.get("sequence") != expected_sequence
        or payload.get("sequence_completed") is not True
        or payload.get("blocking_failures") != []
        or payload.get("provider_state_interpreted") is not True
        or payload.get("provider_state_claim")
        != {
            "before_open": True,
            "initial_closed": True,
            "reopened_exact": True,
            "final_closed": True,
            "other_rules_unchanged": True,
        }
        or payload.get("requires_snapshot_probe_verifier") is not False
        or not str(payload.get("operator_identity") or "").strip()
    ):
        failures.append("provider sequence receipt is incomplete or not terminal")
    rollback_descriptor = payload.get("rollback_plan")
    rollback_resolved, rollback_sha = _resolve_artifact(
        rollback_descriptor,
        parent=path.parent,
        label="provider sequence rollback plan",
        failures=failures,
    )
    expected_rollback = rollback_plan_path.resolve()
    if rollback_resolved != expected_rollback or (
        expected_rollback.is_file() and rollback_sha != _sha256(expected_rollback)
    ):
        failures.append("provider sequence does not bind the exact rollback plan")

    try:
        plan = _load_json_object(expected_rollback)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        failures.append(f"provider sequence rollback plan is unreadable: {exc}")
        plan = {}
    operations = plan.get("operations")
    operations = operations if isinstance(operations, dict) else {}
    expected_receipts: list[tuple[str, str, dict[str, Any]]] = []
    for item in expected_sequence:
        raw_operations = operations.get(item["operation"])
        raw_operations = raw_operations if isinstance(raw_operations, list) else []
        for operation in raw_operations:
            if isinstance(operation, dict):
                expected_receipts.append(
                    (item["stage"], item["operation"], operation)
                )
    receipts = payload.get("command_receipts")
    receipts = receipts if isinstance(receipts, list) else []
    receipt_by_stage: dict[str, dict[str, Any]] = {}
    if len(receipts) != len(expected_receipts):
        failures.append("provider sequence command receipt count is not exact")
    for index, expected in enumerate(expected_receipts):
        if index >= len(receipts):
            break
        stage, operation_name, operation = expected
        receipt = receipts[index]
        if not isinstance(receipt, dict):
            failures.append(f"provider sequence command receipt[{index}] is invalid")
            continue
        receipt_by_stage[stage] = receipt
        executed_argv = receipt.get("argv")
        planned_argv = operation.get("argv")
        if (
            receipt.get("stage") != stage
            or receipt.get("operation") != operation_name
            or receipt.get("rule_identity") != operation.get("rule_identity")
            or receipt.get("exit_code") != 0
            or not isinstance(executed_argv, list)
            or not isinstance(planned_argv, list)
            or len(executed_argv) != len(planned_argv)
            or executed_argv[1:] != planned_argv[1:]
            or receipt.get("planned_argv_sha256")
            != _canonical_sha256(planned_argv)
            or receipt.get("executed_argv_sha256")
            != _canonical_sha256(executed_argv)
        ):
            failures.append(
                f"provider sequence command receipt[{index}] does not match the fixed plan"
            )
        for stream in ("stdout_artifact", "stderr_artifact"):
            _resolve_artifact(
                receipt.get(stream),
                parent=path.parent,
                label=f"provider sequence command receipt[{index}] {stream}",
                failures=failures,
            )
    raw_snapshots = payload.get("provider_snapshots")
    raw_snapshots = raw_snapshots if isinstance(raw_snapshots, list) else []
    expected_snapshot_stages = (
        "snapshot_before",
        "readback_closed",
        "readback_reopened",
        "readback_final_closed",
    )
    snapshots: dict[str, dict[str, Any]] = {}
    if [str(item.get("stage") or "") for item in raw_snapshots if isinstance(item, dict)] != list(
        expected_snapshot_stages
    ):
        failures.append("provider sequence canonical snapshot descriptor set is not exact")
    for index, raw_snapshot in enumerate(raw_snapshots):
        if not isinstance(raw_snapshot, dict):
            failures.append(f"provider sequence snapshot[{index}] is invalid")
            continue
        stage = str(raw_snapshot.get("stage") or "")
        snapshot_path, _ = _resolve_artifact(
            raw_snapshot,
            parent=path.parent,
            label=f"provider sequence snapshot[{index}]",
            failures=failures,
        )
        if not snapshot_path.is_file():
            continue
        try:
            snapshot = _load_json_object(snapshot_path)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            failures.append(f"provider sequence snapshot[{index}] is unreadable: {exc}")
            continue
        if snapshot.get("schema") != PROVIDER_SNAPSHOT_SCHEMA or snapshot.get("stage") != stage:
            failures.append(f"provider sequence snapshot[{index}] identity mismatch")
            continue
        receipt = receipt_by_stage.get(stage)
        stdout_descriptor = receipt.get("stdout_artifact") if isinstance(receipt, dict) else None
        if snapshot.get("source_stdout_artifact") != stdout_descriptor:
            failures.append(f"provider sequence snapshot[{index}] stdout binding mismatch")
            continue
        stdout_path, _ = _resolve_artifact(
            stdout_descriptor,
            parent=path.parent,
            label=f"provider sequence snapshot[{index}] source stdout",
            failures=failures,
        )
        if not stdout_path.is_file():
            continue
        try:
            regenerated = _parse_provider_snapshot(
                stage=stage,
                stdout=stdout_path.read_text(encoding="utf-8"),
                stdout_artifact=dict(stdout_descriptor),
                public_rule_identities=list(plan.get("public_rule_identities") or []),
            )
        except (OSError, UnicodeError, ValueError) as exc:
            failures.append(f"provider sequence snapshot[{index}] cannot be regenerated: {exc}")
            continue
        if regenerated != snapshot:
            failures.append(f"provider sequence snapshot[{index}] is not stdout-derived")
            continue
        snapshots[stage] = snapshot
    failures.extend(_validate_provider_snapshot_sequence(snapshots))
    try:
        generated_at = _parse_time(
            payload.get("generated_at"),
            field="provider_sequence.generated_at",
        )
        if generated_at > datetime.now(UTC):
            failures.append("provider sequence receipt contains a future timestamp")
    except ValueError as exc:
        failures.append(str(exc))
        generated_at = None
    return generated_at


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
    if payload.get("egress_ip_sha256") != hashlib.sha256(raw_egress_ip.encode("utf-8")).hexdigest():
        failures.append("public probe runner egress IP hash mismatch")
    try:
        observed_at = _parse_time(payload.get("observed_at"), field="probe_runner.observed_at")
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
    expected_reachable: bool = False,
    label: str = "post-close",
) -> tuple[datetime | None, bool, bool]:
    try:
        payload = _load_json_object(path)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        failures.append(f"{label} external probe is unreadable: {exc}")
        return None, False, False
    if payload.get("schema") != PROBE_SCHEMA:
        failures.append(f"{label} external probe schema must equal {PROBE_SCHEMA}")
    if payload.get("terminal_status") != "passed" or payload.get("ready") is not True:
        failures.append(f"{label} external probe is not terminal passed")
    if payload.get("network_origin") != "external":
        failures.append(f"{label} probe must run from an external network origin")
    try:
        origin_machine_id = _clean_hex(
            payload.get("origin_machine_id_sha256"),
            length=64,
            field=f"{label}_probe.origin_machine_id_sha256",
        )
    except ValueError as exc:
        failures.append(str(exc))
        origin_machine_id = ""
    if not server_machine_id_sha256 or origin_machine_id == server_machine_id_sha256:
        failures.append(f"{label} probe did not prove a distinct external machine origin")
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
        failures.append(
            f"{label} legacy TCP probe does not target the exact before-snapshot endpoint"
        )
    if legacy.get("reachable") is not expected_reachable:
        if label == "post-close" and not expected_reachable:
            failures.append("old public 8443 endpoint remains reachable")
        else:
            expected_state = "reachable" if expected_reachable else "unreachable"
            failures.append(f"{label} public 8443 endpoint is not {expected_state}")
    _validate_full_entry_smoke(
        payload.get("domain_https"),
        prefix=f"{label} full-entry smoke",
        failures=failures,
    )
    try:
        observed_at = _parse_time(
            payload.get("observed_at"),
            field=f"{label}_probe.observed_at",
        )
    except ValueError as exc:
        failures.append(str(exc))
        observed_at = None
    if (
        observed_at is not None
        and runner_observed_at is not None
        and runner_observed_at > observed_at
    ):
        failures.append(f"{label} public probe runner attestation was recorded after the probe")
        public_runner_proven = False
    return (
        observed_at,
        legacy.get("reachable") is expected_reachable,
        public_runner_proven,
    )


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
            failures.append(f"reopen plan operations.{field}[{index}] must bind TCP/8443")
            continue
        argv = operation.get("argv")
        if (
            not isinstance(argv, list)
            or not argv
            or any(not isinstance(argument, str) or not argument.strip() for argument in argv)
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
        failures.append(
            "rollback validation rule identities do not match the closed snapshot rules"
        )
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
                or readback.get("original_public_rules_sha256") != original_public_rules_sha256
                or not isinstance(readback.get("firewall_version"), int)
                or isinstance(readback.get("firewall_version"), bool)
                or readback.get("firewall_version") <= 0
            ):
                failures.append(
                    "rollback provider firewall readback does not bind the original rules"
                )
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
    if payload.get("reopen_command_set_sha256") != _canonical_sha256(operations.get("reopen")):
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
        completed_at = _parse_time(payload.get("completed_at"), field="failure_reopen.completed_at")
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
    provider_sequence_path: Path | None = None,
    initial_closed_snapshot_path: Path | None = None,
    initial_closed_probe_path: Path | None = None,
    reopened_snapshot_path: Path | None = None,
    reopened_probe_path: Path | None = None,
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

    paths: dict[str, Path] = {
        "production_smoke": Path(production_smoke_path).resolve(),
        "before_snapshot": Path(before_snapshot_path).resolve(),
        "final_closed_snapshot": Path(after_snapshot_path).resolve(),
        "final_closed_probe": Path(post_close_probe_path).resolve(),
        "rollback_plan": Path(rollback_plan_path).resolve(),
    }
    for label, value in (
        ("provider_sequence", provider_sequence_path),
        ("initial_closed_snapshot", initial_closed_snapshot_path),
        ("initial_closed_probe", initial_closed_probe_path),
        ("reopened_snapshot", reopened_snapshot_path),
        ("reopened_probe", reopened_probe_path),
    ):
        if value is None:
            failures.append(f"{label} evidence path is required")
        else:
            paths[label] = Path(value).resolve()
    for label, path in paths.items():
        if not path.is_file():
            failures.append(f"{label} evidence file is missing: {path}")

    pre_smoke_at = None
    production_binding: dict[str, str] = {}
    rollback_validation_path = None
    before: dict[str, Any] = {}
    initial_closed: dict[str, Any] = {}
    reopened: dict[str, Any] = {}
    final_closed: dict[str, Any] = {}
    before_at = None
    initial_closed_at = None
    initial_probe_at = None
    reopened_at = None
    reopened_probe_at = None
    final_closed_at = None
    final_probe_at = None
    initial_close_unreachable = False
    reopen_reachable = False
    final_close_unreachable = False
    probe_runner_proofs: list[bool] = []
    provider_sequence_at = None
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
        try:
            smoke_payload = json.loads(paths["production_smoke"].read_text(encoding="utf-8"))
            raw_binding = smoke_payload.get("binding") if isinstance(smoke_payload, dict) else {}
            raw_binding = raw_binding if isinstance(raw_binding, dict) else {}
            production_binding = {
                field: str(raw_binding.get(field) or "").strip() for field in RELEASE_BINDING_FIELDS
            }
            production_binding["commit"] = production_binding["commit"].lower()
            production_binding["tree"] = production_binding["tree"].lower()
            for field in RELEASE_BINDING_FIELDS[4:]:
                production_binding[field] = production_binding[field].lower()
            if production_binding["release_version"] != "2.2.2":
                raise ValueError("production_smoke binding release_version must equal 2.2.2")
            if not production_binding["source_archive_path"]:
                raise ValueError("production_smoke binding source_archive_path is missing")
            _clean_hex(production_binding["commit"], length=40, field="binding.commit")
            _clean_hex(production_binding["tree"], length=40, field="binding.tree")
            for field in RELEASE_BINDING_FIELDS[4:]:
                _clean_hex(production_binding[field], length=64, field=f"binding.{field}")
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            failures.append(str(exc))
    if paths["before_snapshot"].is_file():
        before, before_at = _load_snapshot(
            paths["before_snapshot"], expected_phase="before", failures=failures
        )
    if paths.get("initial_closed_snapshot", Path()).is_file():
        initial_closed, initial_closed_at = _load_snapshot(
            paths["initial_closed_snapshot"],
            expected_phase="initial_closed",
            failures=failures,
        )
    if paths.get("reopened_snapshot", Path()).is_file():
        reopened, reopened_at = _load_snapshot(
            paths["reopened_snapshot"],
            expected_phase="reopened",
            failures=failures,
        )
    if paths["final_closed_snapshot"].is_file():
        final_closed, final_closed_at = _load_snapshot(
            paths["final_closed_snapshot"],
            expected_phase="final_closed",
            failures=failures,
        )
    scope = _validate_sequence_snapshots(
        before,
        initial_closed,
        reopened,
        final_closed,
        failures=failures,
    )
    if paths.get("initial_closed_probe", Path()).is_file():
        initial_probe_at, initial_close_unreachable, runner_proven = _validate_probe(
            paths["initial_closed_probe"],
            expected_endpoint=scope["legacy_public_endpoint"],
            server_machine_id_sha256=scope["server_machine_id_sha256"],
            failures=failures,
            expected_reachable=False,
            label="initial-close",
        )
        probe_runner_proofs.append(runner_proven)
    if paths.get("reopened_probe", Path()).is_file():
        reopened_probe_at, reopen_reachable, runner_proven = _validate_probe(
            paths["reopened_probe"],
            expected_endpoint=scope["legacy_public_endpoint"],
            server_machine_id_sha256=scope["server_machine_id_sha256"],
            failures=failures,
            expected_reachable=True,
            label="reopened",
        )
        probe_runner_proofs.append(runner_proven)
    if paths["final_closed_probe"].is_file():
        final_probe_at, final_close_unreachable, runner_proven = _validate_probe(
            paths["final_closed_probe"],
            expected_endpoint=scope["legacy_public_endpoint"],
            server_machine_id_sha256=scope["server_machine_id_sha256"],
            failures=failures,
            expected_reachable=False,
            label="final-close",
        )
        probe_runner_proofs.append(runner_proven)
    if paths["rollback_plan"].is_file():
        reopen_preserved, rollback_validation_path = _validate_rollback(
            paths["rollback_plan"],
            expected_rule_identities=scope["public_rule_identities"],
            original_public_rules_sha256=scope["original_public_rules_sha256"],
            failures=failures,
        )
    if paths.get("provider_sequence", Path()).is_file():
        provider_sequence_at = _validate_provider_sequence_receipt(
            paths["provider_sequence"],
            rollback_plan_path=paths["rollback_plan"],
            failures=failures,
        )

    if pre_smoke_at is None:
        failures.append("pre-close full-entry smoke has no observed_at timestamp")
    timestamps = (
        pre_smoke_at,
        before_at,
        initial_closed_at,
        initial_probe_at,
        reopened_at,
        reopened_probe_at,
        final_closed_at,
        final_probe_at,
    )
    if all(item is not None for item in timestamps):
        (
            checked_pre_smoke_at,
            checked_before_at,
            checked_initial_closed_at,
            checked_initial_probe_at,
            checked_reopened_at,
            checked_reopened_probe_at,
            checked_final_closed_at,
            checked_final_probe_at,
        ) = timestamps
        assert all(item is not None for item in timestamps)
        if not (
            checked_pre_smoke_at
            <= checked_before_at
            < checked_initial_closed_at
            <= checked_initial_probe_at
            < checked_reopened_at
            <= checked_reopened_probe_at
            < checked_final_closed_at
            <= checked_final_probe_at
        ):
            failures.append(
                "evidence chronology must prove close/probe/reopen/probe/close/probe order"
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
                failures.append(f"failure reopen proof is missing: {failure_reopen_resolved}")
            elif paths["rollback_plan"].is_file() and paths["final_closed_probe"].is_file():
                failure_reopen_proven = _validate_failure_reopen(
                    failure_reopen_resolved,
                    rollback_plan_path=paths["rollback_plan"],
                    post_close_probe_path=paths["final_closed_probe"],
                    expected_rule_identities=scope["public_rule_identities"],
                    original_public_rules_sha256=scope["original_public_rules_sha256"],
                    internal_container_network=before.get("internal_container_network"),
                    closed_at=final_closed_at,
                    failures=failures,
                )

    artifacts = [_artifact(path, label=label) for label, path in paths.items() if path.is_file()]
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
        "internal_container_network_unchanged": scope["internal_container_network_unchanged"],
        "reopened_snapshot_matches_before": scope["reopened_snapshot_matches_before"],
        "final_closed_snapshot_matches_initial": scope[
            "final_closed_snapshot_matches_initial"
        ],
        "provider_sequence_completed": provider_sequence_at is not None,
        "initial_close_unreachable": initial_close_unreachable,
        "reopen_reachable": reopen_reachable,
        "final_close_unreachable": final_close_unreachable,
        "legacy_public_endpoint_reachable": not final_close_unreachable,
        "external_probe_distinct_machine": (
            len(probe_runner_proofs) == 3 and all(probe_runner_proofs)
        ),
        "new_domain_full_entry_healthy": not any(
            "full-entry smoke" in item for item in failures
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
        "binding": production_binding,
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
        external_origin and not reachable and all(result["passed"] for result in results.values())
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


def _run_provider_command(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def _validated_provider_sequence_plan(
    rollback_plan_path: Path,
) -> tuple[dict[str, Any], Path]:
    path = Path(rollback_plan_path).resolve()
    payload = _load_json_object(path)
    identities = payload.get("public_rule_identities")
    if (
        not isinstance(identities, list)
        or not identities
        or any(not isinstance(value, str) or not value.strip() for value in identities)
        or identities != sorted(identities)
    ):
        raise ValueError("provider sequence requires sorted public rule identities")
    descriptor = payload.get("validation_artifact")
    descriptor = descriptor if isinstance(descriptor, dict) else {}
    raw_validation_path = Path(str(descriptor.get("path") or ""))
    validation_path = (
        raw_validation_path
        if raw_validation_path.is_absolute()
        else path.parent / raw_validation_path
    ).resolve()
    validation_sha256 = _clean_hex(
        descriptor.get("sha256"),
        length=64,
        field="rollback validation SHA-256",
    )
    if not validation_path.is_file() or _sha256(validation_path) != validation_sha256:
        raise ValueError("provider sequence rollback validation artifact is missing or changed")
    validation = _load_json_object(validation_path)
    original_public_rules_sha256 = _clean_hex(
        validation.get("original_public_rules_sha256"),
        length=64,
        field="original public rules SHA-256",
    )
    failures: list[str] = []
    ready, _ = _validate_rollback(
        path,
        expected_rule_identities=identities,
        original_public_rules_sha256=original_public_rules_sha256,
        failures=failures,
    )
    if not ready:
        raise ValueError(
            "provider sequence rollback plan failed validation: " + "; ".join(failures)
        )
    tool = validation.get("tool")
    tool = tool if isinstance(tool, dict) else {}
    resolved_tool = Path(str(tool.get("resolved_path") or "")).resolve()
    if not resolved_tool.is_file():
        raise ValueError("provider sequence validated tccli executable is unavailable")
    return payload, resolved_tool


def _write_raw_output(path: Path, value: str | bytes) -> dict[str, Any]:
    data = value if isinstance(value, bytes) else value.encode("utf-8")
    with path.open("xb") as handle:
        handle.write(data)
    return {
        "path": str(path.resolve()),
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _provider_response(payload: dict[str, Any]) -> dict[str, Any]:
    response = payload.get("Response")
    return response if isinstance(response, dict) else payload


def _provider_rule_covers_port(rule: dict[str, Any], port: int) -> bool:
    raw = rule.get("Port")
    if isinstance(raw, int):
        return raw == port
    text = str(raw or "").strip()
    for part in text.split(","):
        clean = part.strip()
        if re.fullmatch(r"[0-9]+", clean) and int(clean) == port:
            return True
        range_match = re.fullmatch(r"([0-9]+)-([0-9]+)", clean)
        if range_match and int(range_match.group(1)) <= port <= int(range_match.group(2)):
            return True
    return False


def _provider_rule_is_public_8443(rule: dict[str, Any]) -> bool:
    protocol = str(rule.get("Protocol") or "").strip().casefold()
    action = str(rule.get("Action") or "ACCEPT").strip().casefold()
    cidr = str(
        rule.get("CidrBlock")
        or rule.get("Ipv6CidrBlock")
        or rule.get("CIDR")
        or ""
    ).strip()
    return (
        protocol in {"tcp", "all"}
        and _provider_rule_covers_port(rule, 8443)
        and action in {"accept", "allow"}
        and cidr in {"0.0.0.0/0", "::/0"}
    )


def _parse_provider_snapshot(
    *,
    stage: str,
    stdout: str,
    stdout_artifact: dict[str, Any],
    public_rule_identities: list[str],
) -> dict[str, Any]:
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{stage} provider DescribeFirewallRules stdout is not JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{stage} provider DescribeFirewallRules stdout is not an object")
    response = _provider_response(payload)
    raw_rules = response.get("FirewallRuleSet")
    if raw_rules is None:
        raw_rules = response.get("FirewallRules")
    if not isinstance(raw_rules, list) or any(not isinstance(item, dict) for item in raw_rules):
        raise ValueError(f"{stage} provider DescribeFirewallRules has no rule set")
    rules = sorted((dict(item) for item in raw_rules), key=_canonical_sha256)
    target_rules = [item for item in rules if _provider_rule_is_public_8443(item)]
    non_target_rules = [item for item in rules if not _provider_rule_is_public_8443(item)]
    request_id = str(
        response.get("RequestId") or payload.get("RequestId") or ""
    ).strip()
    if not request_id:
        raise ValueError(f"{stage} provider DescribeFirewallRules request identity is missing")
    return {
        "schema": PROVIDER_SNAPSHOT_SCHEMA,
        "stage": stage,
        "source_stdout_artifact": dict(stdout_artifact),
        "request_id_sha256": hashlib.sha256(request_id.encode("utf-8")).hexdigest(),
        "public_rule_identities": list(public_rule_identities),
        "provider_rules": rules,
        "provider_rule_set_sha256": _canonical_sha256(rules),
        "public_8443_rules": target_rules,
        "public_8443_rules_sha256": _canonical_sha256(target_rules),
        "non_target_rules_sha256": _canonical_sha256(non_target_rules),
        "public_8443_open": bool(target_rules),
    }


def _validate_provider_snapshot_sequence(
    snapshots: dict[str, dict[str, Any]],
) -> list[str]:
    failures: list[str] = []
    expected_stages = {
        "snapshot_before",
        "readback_closed",
        "readback_reopened",
        "readback_final_closed",
    }
    if set(snapshots) != expected_stages:
        return ["provider DescribeFirewallRules snapshot set is incomplete"]
    before = snapshots["snapshot_before"]
    closed = snapshots["readback_closed"]
    reopened = snapshots["readback_reopened"]
    final_closed = snapshots["readback_final_closed"]
    if before.get("public_8443_open") is not True:
        failures.append("provider snapshot_before does not prove public TCP/8443 open")
    if closed.get("public_8443_open") is not False:
        failures.append("provider readback_closed still exposes public TCP/8443")
    if reopened.get("public_8443_open") is not True:
        failures.append("provider readback_reopened does not prove public TCP/8443 restored")
    if final_closed.get("public_8443_open") is not False:
        failures.append("provider readback_final_closed still exposes public TCP/8443")
    if (
        before.get("public_8443_rules_sha256")
        != reopened.get("public_8443_rules_sha256")
    ):
        failures.append("provider reopened public TCP/8443 rules differ from original")
    if (
        closed.get("provider_rule_set_sha256")
        != final_closed.get("provider_rule_set_sha256")
    ):
        failures.append("provider final closed rule set differs from initial closed rule set")
    non_target_hashes = {
        str(item.get("non_target_rules_sha256") or "")
        for item in snapshots.values()
    }
    if len(non_target_hashes) != 1:
        failures.append("provider rule scope changed outside public TCP/8443")
    return failures


def execute_provider_sequence(
    *,
    rollback_plan_path: Path,
    operator_identity: str,
    artifact_dir: Path,
    command_runner: Callable[[list[str]], subprocess.CompletedProcess[str]] = _run_provider_command,
) -> dict[str, Any]:
    """Execute the fixed provider command sequence and bind Describe readbacks."""

    operator = str(operator_identity or "").strip()
    if not operator:
        raise ValueError("provider sequence requires an operator identity")
    output_dir = Path(artifact_dir).resolve()
    if output_dir.exists():
        raise ValueError(f"refusing to reuse provider sequence artifact directory: {output_dir}")
    rollback_path = Path(rollback_plan_path).resolve()
    plan, resolved_tool = _validated_provider_sequence_plan(rollback_path)
    operations = plan["operations"]
    if len(operations.get("verify_reopened") or []) != 1:
        raise ValueError(
            "provider sequence requires exactly one canonical DescribeFirewallRules readback"
        )
    sequence = (
        ("snapshot_before", "verify_reopened"),
        ("close_initial", "close"),
        ("readback_closed", "verify_reopened"),
        ("reopen", "reopen"),
        ("readback_reopened", "verify_reopened"),
        ("close_final", "close"),
        ("readback_final_closed", "verify_reopened"),
    )
    output_dir.mkdir(parents=True, exist_ok=False)
    receipts: list[dict[str, Any]] = []
    snapshots: dict[str, dict[str, Any]] = {}
    snapshot_artifacts: list[dict[str, Any]] = []
    failures: list[str] = []
    stop = False
    for stage, operation_name in sequence:
        for index, operation in enumerate(operations[operation_name], start=1):
            planned_argv = list(operation["argv"])
            executed_argv = [str(resolved_tool), *planned_argv[1:]]
            completed = command_runner(executed_argv)
            stdout_artifact = _write_raw_output(
                output_dir / f"{stage}-{index:02d}.stdout",
                completed.stdout or "",
            )
            stderr_artifact = _write_raw_output(
                output_dir / f"{stage}-{index:02d}.stderr",
                completed.stderr or "",
            )
            receipts.append(
                {
                    "stage": stage,
                    "operation": operation_name,
                    "rule_identity": operation["rule_identity"],
                    "argv": executed_argv,
                    "planned_argv_sha256": _canonical_sha256(planned_argv),
                    "executed_argv_sha256": _canonical_sha256(executed_argv),
                    "exit_code": completed.returncode,
                    "stdout_artifact": stdout_artifact,
                    "stderr_artifact": stderr_artifact,
                }
            )
            if completed.returncode != 0:
                failures.append(
                    f"provider command failed at {stage} with exit code {completed.returncode}"
                )
                stop = True
                break
            if operation_name == "verify_reopened":
                try:
                    snapshot = _parse_provider_snapshot(
                        stage=stage,
                        stdout=completed.stdout or "",
                        stdout_artifact=stdout_artifact,
                        public_rule_identities=list(plan["public_rule_identities"]),
                    )
                except ValueError as exc:
                    failures.append(str(exc))
                    if stage in {"snapshot_before", "readback_closed"}:
                        stop = True
                        break
                else:
                    snapshot_artifact = _write_raw_output(
                        output_dir / f"{stage}-provider-snapshot.json",
                        json.dumps(
                            snapshot,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        )
                        + "\n",
                    )
                    snapshots[stage] = snapshot
                    snapshot_artifacts.append(
                        {
                            "stage": stage,
                            **snapshot_artifact,
                        }
                    )
        if stop:
            break
    if not stop:
        failures.extend(_validate_provider_snapshot_sequence(snapshots))
    sequence_completed = not failures and len({receipt["stage"] for receipt in receipts}) == len(
        sequence
    )
    provider_state_claim = (
        {
            "before_open": True,
            "initial_closed": True,
            "reopened_exact": True,
            "final_closed": True,
            "other_rules_unchanged": True,
        }
        if sequence_completed
        else None
    )
    return {
        "schema": PROVIDER_SEQUENCE_SCHEMA,
        "generated_at": datetime.now(UTC).isoformat(),
        "operator_identity": operator,
        "rollback_plan": _artifact(rollback_path, label="public_8443_reopen_plan"),
        "sequence": [{"stage": stage, "operation": operation} for stage, operation in sequence],
        "sequence_completed": sequence_completed,
        "command_receipts": receipts,
        "provider_snapshots": snapshot_artifacts,
        "provider_state_interpreted": bool(snapshots),
        "provider_state_claim": provider_state_claim,
        "requires_snapshot_probe_verifier": False,
        "blocking_failures": failures,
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
    verify.add_argument("--provider-sequence", type=Path, required=True)
    verify.add_argument("--before-snapshot", type=Path, required=True)
    verify.add_argument("--initial-closed-snapshot", type=Path, required=True)
    verify.add_argument("--initial-closed-probe", type=Path, required=True)
    verify.add_argument("--reopened-snapshot", type=Path, required=True)
    verify.add_argument("--reopened-probe", type=Path, required=True)
    verify.add_argument("--final-closed-snapshot", type=Path, required=True)
    verify.add_argument("--final-closed-probe", type=Path, required=True)
    verify.add_argument("--rollback-plan", type=Path, required=True)
    verify.add_argument("--failure-reopen", type=Path)
    verify.add_argument("--expected-commit", required=True)
    verify.add_argument("--expected-tree", required=True)
    verify.add_argument("--expected-source-archive-sha256", required=True)
    verify.add_argument("--json-out", type=Path, required=True)

    provider_sequence = subparsers.add_parser("provider-sequence")
    provider_sequence.add_argument("--rollback-plan", type=Path, required=True)
    provider_sequence.add_argument("--operator-identity", required=True)
    provider_sequence.add_argument("--artifact-dir", type=Path, required=True)
    provider_sequence.add_argument("--json-out", type=Path, required=True)
    provider_sequence.add_argument("--apply", action="store_true")
    provider_sequence.add_argument("--i-understand-production", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "probe":
        payload = collect_live_probe(
            before_snapshot_path=args.before_snapshot,
            runner_attestation_path=args.runner_attestation,
            timeout=args.timeout,
        )
    elif args.command == "verify":
        payload = collect_public_ingress_cutover_evidence(
            production_smoke_path=args.production_smoke,
            before_snapshot_path=args.before_snapshot,
            after_snapshot_path=args.final_closed_snapshot,
            post_close_probe_path=args.final_closed_probe,
            rollback_plan_path=args.rollback_plan,
            failure_reopen_path=args.failure_reopen,
            expected_commit=args.expected_commit,
            expected_tree=args.expected_tree,
            expected_source_archive_sha256=args.expected_source_archive_sha256,
            provider_sequence_path=args.provider_sequence,
            initial_closed_snapshot_path=args.initial_closed_snapshot,
            initial_closed_probe_path=args.initial_closed_probe,
            reopened_snapshot_path=args.reopened_snapshot,
            reopened_probe_path=args.reopened_probe,
        )
    else:
        if not args.apply or not args.i_understand_production:
            raise SystemExit("provider-sequence requires --apply and --i-understand-production")
        if args.json_out.resolve().exists():
            raise ValueError(f"refusing to overwrite immutable evidence: {args.json_out.resolve()}")
        payload = execute_provider_sequence(
            rollback_plan_path=args.rollback_plan,
            operator_identity=args.operator_identity,
            artifact_dir=args.artifact_dir,
        )
    _write_immutable(args.json_out, payload)
    if args.command == "provider-sequence":
        return 0 if payload.get("sequence_completed") is True else 1
    return 0 if payload.get("ready", True) is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
