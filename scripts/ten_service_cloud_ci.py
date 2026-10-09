"""Manual hosted-Linux acquisition adapter for the retained ten-service executor.

No dispatch, production input, daemon change, secret, mirror or broad cleanup.
The workflow checks out this construction code and an immutable source separately.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import importlib
import importlib.util
import json
import math
import os
import re
import resource
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
from contextlib import closing
from datetime import UTC, datetime
from itertools import chain, islice
from pathlib import Path

if __package__:
    from . import service_build_inputs as service_inputs
    from . import storage_lifecycle_audit as storage
else:
    _storage_spec = importlib.util.spec_from_file_location("costflow_storage_inventory", Path(__file__).with_name("storage_lifecycle_audit.py"))
    storage = importlib.util.module_from_spec(_storage_spec)
    _storage_spec.loader.exec_module(storage)
    _inputs_spec = importlib.util.spec_from_file_location("costflow_service_build_inputs", Path(__file__).with_name("service_build_inputs.py"))
    service_inputs = importlib.util.module_from_spec(_inputs_spec)
    _inputs_spec.loader.exec_module(service_inputs)

GIB, MIB = 1024**3, 1024**2
PUBLIC_LIMIT = 64 * 1024
LABEL = "com.costflow.synthetic.cloud-run"
SOURCE_EXECUTOR = "scripts/phase9_synthetic_api_rehearsal.py"
ENTRY_NUMBERS = ("root_available_bytes", "root_required_bytes", "root_deficit_bytes", "seconds_remaining",
    "seconds_required", "available_memory_bytes", "required_memory_bytes", "cpu_millicores", "required_cpu_millicores",
    "host_cpu_millicores", "host_cpu_required_millicores")
SDK_ROOT = Path("/usr/local/lib/android/sdk")
CAPACITY_TARGET = 20 * GIB + 64 * MIB  # Entire remaining chain plus bounded preparation metadata.
SDK_UNUSED_SOURCE = ("a8e49b8d3d0f79d2ce1b5a0d64c80147a5f747a0", "2ffce31f84ebc2cfd0b2943e775813423b86a452")
SDK_METADATA_LIMIT, SDK_TOP_ENTRIES = 16 * 1024, 64
SDK_SCAN_MAX_DEPTH = 128  # Both stdlib walks retain directory FDs by depth, never by sibling count.
SDK_FAMILIES = frozenset({"build-tools", "cmdline-tools", "cmake", "extras", "licenses", "ndk", "platform-tools",
    "platforms", "emulator", "tools", "sources", "system-images", ".temp", ".knownPackages"})  # Classification only.
PUBLIC_EXCEPTION_TYPES = frozenset({"Blocked", "SmokeFailure", "RehearsalBlocked", "PermissionError", "FileNotFoundError",
    "TimeoutError", "OSError", "OperationalError", "ProgrammingError", "IntegrityError", "InvalidPassword", "UndefinedTable",
    "ValueError", "RuntimeError", "TypeError", "KeyError", "AssertionError", "MemoryError", "AttributeError", "NameError",
    "IndexError", "LookupError", "NotImplementedError", "ZeroDivisionError", "UnicodeDecodeError", "JSONDecodeError",
    "CalledProcessError", "TimeoutExpired", "InterruptedError", "ConnectionError", "ConnectionRefusedError",
    "BrokenPipeError", "CancelledError", "KeyboardInterrupt", "SystemExit", "SSLError", "SSLCertVerificationError",
    "HTTPError", "HTTPStatusError", "RequestError", "TransportError", "ConnectError", "ConnectTimeout", "ReadError",
    "ReadTimeout", "WriteError", "WriteTimeout", "PoolTimeout", "RemoteProtocolError", "LocalProtocolError",
    "Error", "DatabaseError", "InterfaceError", "DataError", "InternalError", "NotSupportedError", "UndefinedColumn",
    "UndefinedFunction", "UndefinedObject", "InvalidCatalogName", "InvalidSchemaName", "InsufficientPrivilege",
    "DuplicateTable", "DuplicateObject", "DuplicateDatabase", "UniqueViolation", "ForeignKeyViolation",
    "NotNullViolation", "CheckViolation", "SerializationFailure", "DeadlockDetected", "QueryCanceled"})
RUNTIME_FRAME_FILES = frozenset({"phase9_synthetic_api_rehearsal.py", "phase9_local_dump_restore.py",
    "phase9_synthetic_migration_rehearsal.py", "real_auth_stack.py", "real_auth_recovery.py",
    "real_auth_rehearsal.py", "server_rebuild_reference.py", "tests/test_business_api_postgres_roundtrip.py"})
PUBLIC_SEED_PATHS = frozenset({"admin_service/schema.sql", "admin_service/cloud_sync_user_data.sql",
    "admin_service/audit_sync.sql", "admin_service/sync_hardening.sql", "costflow/db.py",
    "tests/fixtures/synthetic_migration_086_legacy.sql"})


def public_exception_type(value):
    if type(value) is not str or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", value):
        return "exception_unavailable"
    if value in PUBLIC_EXCEPTION_TYPES:
        return value
    # Loaded only for runtime diagnostics after the dependency bootstrap. Accept
    # official library exception classes, never a class name from private text.
    for module_name in ("builtins", "psycopg.errors", "psycopg_pool", "httpx", "ssl", "asyncio", "psutil", "pydantic"):
        try:
            candidate = getattr(importlib.import_module(module_name), value, None)
            if isinstance(candidate, type) and issubclass(candidate, BaseException):
                return value
        except ImportError:
            continue
    return "exception_unavailable"


class Blocked(ValueError):
    pass


def require(ok, code):
    if not ok:
        raise Blocked(code)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def inputs(env=None, *, now=None):
    env, now = os.environ if env is None else env, now or datetime.now(UTC)
    require(env.get("GITHUB_ACTIONS") == "true" and env.get("GITHUB_REPOSITORY") == "justintanghx/CostFlow"
            and env.get("GITHUB_JOB") == "postgres-linux" and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and env.get("RUNNER_ENVIRONMENT") == "github-hosted" and env.get("RUNNER_OS") == "Linux"
            and env.get("RUNNER_ARCH") == "X64"
            and env.get("GITHUB_RUN_ATTEMPT") == "1" and re.fullmatch(r"\d+", env.get("GITHUB_RUN_ID", "")),
            "existing_manual_hosted_job_required")
    for key, width in (("CF_SOURCE_SHA", 40), ("CF_SOURCE_TREE", 40), ("CF_CONSTRUCTION_SHA", 40),
                       ("CF_ZERO_SPEND_EVIDENCE_SHA256", 64)):
        require(re.fullmatch(r"[0-9a-f]{" + str(width) + "}", env.get(key, "")), "immutable_review_inputs_required")
    require(env.get("CF_ZERO_INCREMENTAL_SPEND") == "true", "zero_spend_confirmation_required")
    try:
        reviewed = datetime.fromisoformat(env["CF_BUDGET_REVIEWED_AT"].replace("Z", "+00:00"))
        require(reviewed.tzinfo is not None and 0 <= (now - reviewed).total_seconds() <= 3600, "stale_zero_spend_review")
        require(all(re.fullmatch(r"\d+", env[k]) for k in ("CF_INCLUDED_MINUTES", "CF_INCLUDED_ARTIFACT_BYTES")),
                "zero_spend_allowance_required")
        require(25 <= int(env["CF_INCLUDED_MINUTES"]) <= 100000
                and 2 * MIB <= int(env["CF_INCLUDED_ARTIFACT_BYTES"]) <= 2**60, "zero_spend_allowance_required")
    except (KeyError, ValueError, TypeError):
        raise Blocked("zero_spend_allowance_required") from None
    return {key: env[key] for key in ("CF_SOURCE_SHA", "CF_SOURCE_TREE", "CF_CONSTRUCTION_SHA",
        "CF_ZERO_SPEND_EVIDENCE_SHA256", "CF_BUDGET_REVIEWED_AT", "CF_INCLUDED_MINUTES", "CF_INCLUDED_ARTIFACT_BYTES")}


def public_code(value, fallback="unavailable"):
    return value if type(value) is str and re.fullmatch(r"[a-z_]{1,80}", value) else fallback


def source_reason_code(source, value, fallback="runtime_contract_failure_unavailable"):
    """Allow only fixed identifiers from reviewed code, never private free text."""
    if type(value) is not str or len(value) > 80 or public_code(value.replace(":", "_"), None) is None:
        return fallback
    codes = set()
    try:
        for relative in (SOURCE_EXECUTOR, "scripts/real_auth_recovery.py", "scripts/real_auth_stack.py",
                         "scripts/real_auth_rehearsal.py", "scripts/phase9_synthetic_migration_rehearsal.py", "scripts/ten_service_cloud_ci.py"):
            path = source / relative
            require(not path.is_symlink() and path.resolve() == path and path.stat().st_size <= 512 * 1024,
                "runtime_code_source_unverified")
            codes.update(node.value for node in ast.walk(ast.parse(path.read_bytes())) if isinstance(node, ast.Constant)
                and type(node.value) is str and len(node.value) <= 80 and public_code(node.value.replace(":", "_"), None) is not None)
    except (OSError, ValueError, SyntaxError, MemoryError, RecursionError):
        return "runtime_reason_source_unavailable"
    normalized = value.replace(":", "_")
    normalized_codes = {code.replace(":", "_") for code in codes}
    known = normalized in normalized_codes or any(
        normalized.startswith(prefix.replace(":", "_"))
        and normalized.removeprefix(prefix.replace(":", "_")) in normalized_codes
        for prefix in codes if prefix.endswith(("_", ":")))
    return normalized if known else fallback


def entry_numbers(record):
    entry = record.get("capacity_observations", {}).get("entry", {})
    return {key: entry[key] for key in ENTRY_NUMBERS
            if type(entry.get(key)) is int and -86400 <= entry[key] <= 2**60}


def redacted_docker_error(raw, *, redactions=(), truncated=False):
    """Bound synthetic Docker failure structure; redact before the character cap."""
    if isinstance(raw, bytes):
        value = raw[:65536].decode("utf-8", errors="replace")
    elif type(raw) is str:
        value = raw[:65536]
    else:
        value = ""
    truncated = truncated or isinstance(raw, (str, bytes)) and len(raw) > 65536
    value = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value)
    value = "".join(c for c in value if c in "\n\t" or ord(c) >= 32 and ord(c) != 127)
    for private in sorted({s for s in redactions if type(s) is str and s}, key=len, reverse=True):
        value = value.replace(private, "<redacted>")
        if truncated:
            for size in range(min(len(private) - 1, len(value)), 0, -1):
                if value.endswith(private[:size]):
                    value = value[:-size] + "<redacted>"
                    break
    value = re.sub(r"(?i)\b[a-z][a-z0-9+.-]{1,20}://[^\s<>\"']*", "<redacted-dsn>", value)
    value = re.sub(r"(?i)\bBearer\s+[^\s<>\"',;]+", "Bearer <redacted>", value)
    value = re.sub(r"\beyJ[A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]*){0,2}", "<redacted-jwt>", value)
    value = re.sub(r"[A-Za-z0-9_-]{3,}\.[A-Za-z0-9_-]{3,}\.[A-Za-z0-9_-]{3,}", "<redacted-jwt>", value)
    value = re.sub(r"(?i)\b(?:[A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_KEY|APIKEY|AUTHORIZATION|"
                   r"PRIVATE_KEY|SECRET_KEY|DSN|DATABASE_URL)|hostaddr|host|dbname|user)\b[\"']?\s*[:=]\s*"
                   r"(?:\"(?:\\.|[^\"\\\n])*(?:\"|$)|'(?:\\.|[^'\\\n])*(?:'|$)|(?:\\.|[^\s,;])+)",
                   "credential=<redacted>", value)
    # Remove quoted paths as a unit, including spaces, then unquoted Unix,
    # Windows and UNC paths. Never retain a host directory or executable path.
    value = re.sub(r"([\"'])(?:/|[A-Za-z]:[\\/]|\\\\)[^\n]*?\1", "<host-path>", value)
    value = re.sub(r"(?:[A-Za-z]:[\\/]|\\\\)[^\s<>\"'(){}\[\],;]+", "<host-path>", value)
    value = re.sub(r"/[^\s<>\"'(){}\[\],;]+", "<host-path>", value)
    value = re.sub(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{40,}(?![A-Za-z0-9_-])", "<redacted-token>", value)
    value = re.sub(r"(?i)\b[0-9a-f]{32,}\b", "<redacted-token>", value)
    value = "".join(c if c in "\n\t" or 32 <= ord(c) <= 126 else "?" for c in value)
    return {"text": value[:1024], "truncated": truncated or len(value) > 1024,
        "limit_characters": 1024, "scope": "owned_synthetic_docker_error"}


def reduced_docker_error(value):
    """Revalidate and redact the bounded structure on every receipt reduction."""
    if type(value) is not dict or value.get("scope") != "owned_synthetic_docker_error" \
            or value.get("limit_characters") != 1024 or type(value.get("text")) is not str \
            or len(value["text"]) > 1024 or type(value.get("truncated")) is not bool:
        return None
    return redacted_docker_error(value["text"], truncated=value["truncated"])


def reduced_http_probe(contracts, value):
    """Only the source's fixed health endpoint identity and typed results are public."""
    names = {"auth", "kong_auth", "business_ready", "admin_service", "ai_gateway", "supavisor"}
    if type(contracts) is not dict or type(value) is not dict or type(value.get("check")) is not str or value["check"] not in names:
        return None
    profile = contracts.get(value["check"])
    if type(profile) is not tuple or len(profile) != 4:
        return None
    service, port, route, expected = profile
    if type(service) is not str or service not in {"auth", "kong", "business_api", "admin_service", "ai_gateway", "supavisor"} \
            or type(port) is not int or port not in {9999, 8000, 8080, 4000} \
            or type(route) is not str or route not in {"/health", "/auth/v1/health", "/ready", "/ai/health", "/api/health"} \
            or type(expected) is not int or expected not in {200, 204} \
            or any(value.get(k) != v for k, v in zip(("service", "port", "route", "expected_status"), profile, strict=True)):
        return None
    result = {"check": value["check"], "service": service, "port": port, "route": route,
        "expected_status": expected, "last_http_status": None, "last_transport_error": None, "successful_checks": {}}
    status = value.get("last_http_status")
    if type(status) is int and 100 <= status <= 599:
        result["last_http_status"] = status
    transport = value.get("last_transport_error")
    if type(transport) is dict:
        name = transport.get("exception_type")
        allowed = {"HTTPError", "RequestError", "TransportError", "TimeoutException", "ConnectError", "ConnectTimeout",
            "ReadError", "ReadTimeout", "WriteError", "WriteTimeout", "CloseError", "PoolTimeout", "NetworkError",
            "ProtocolError", "RemoteProtocolError", "LocalProtocolError", "ProxyError", "UnsupportedProtocol",
            "DecodingError", "TooManyRedirects", "HTTPStatusError"}
        result["last_transport_error"] = {"exception_type": name if type(name) is str and name in allowed else "exception_unavailable"}
        if type(transport.get("errno")) is int and 0 <= transport["errno"] <= 4095:
            result["last_transport_error"]["errno"] = transport["errno"]
    successes = value.get("successful_checks")
    if type(successes) is dict:
        for name, prior in list(contracts.items())[:6]:
            if name == value["check"]:
                break
            if name in names and type(prior) is tuple and len(prior) == 4 and type(successes.get(name)) is int and successes[name] == prior[3]:
                result["successful_checks"][name] = successes[name]
    return result


def runtime_failure_metadata(source, value):
    """Retain typed metadata and bounded redacted synthetic Docker failure structure."""
    if type(value) is not dict:
        return None
    try:
        path = source / SOURCE_EXECUTOR
        require(not path.is_symlink() and path.resolve() == path and path.stat().st_size <= 512 * 1024,
                "runtime_code_source_unverified")
        nodes = ast.parse(path.read_bytes()).body
        stages = next(ast.literal_eval(node.value) for node in nodes
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "TEN_RUNTIME_STAGES" for t in node.targets))
        health_contracts = next((ast.literal_eval(node.value) for node in nodes
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "TEN_HTTP_HEALTH" for t in node.targets)), {})
    except (OSError, ValueError, SyntaxError, StopIteration, MemoryError, RecursionError):
        stages, health_contracts = (), {}
    result = {"stage": value.get("stage") if type(value.get("stage")) is str and value["stage"] in stages else "runtime_stage_unavailable",
        "exception_type": public_exception_type(value.get("exception_type")),
        "reason": source_reason_code(source, value.get("reason"))}
    for key, low, high in (("errno", 0, 4095), ("exit_code", -128, 255), ("http_status", 100, 599)):
        if type(value.get(key)) is int and low <= value[key] <= high:
            result[key] = value[key]
    if type(value.get("sqlstate")) is str and re.fullmatch(r"[A-Z0-9]{5}", value["sqlstate"]):
        result["sqlstate"] = value["sqlstate"]
    if value.get("stage") == "health_http":
        probe = reduced_http_probe(health_contracts, value.get("http_probe"))
        if probe is not None:
            result["http_probe"] = probe
    probe = value.get("sql_probe")
    if result["stage"] in {"db_seed_schema", "admin_sql"} and type(probe) is dict:
        safe = {}
        for key in ("session_rows", "seed_session_rows", "total_session_rows", "operator_users", "verified_totp_factors"):
            if type(probe.get(key)) is int and 0 <= probe[key] <= 2**31 - 1:
                safe[key] = probe[key]
        for key in ("session_revoked", "seed_sessions_unchanged", "session_acl_verified", "runtime_insert_allowed",
                "runtime_delete_allowed", "runtime_identity_update_allowed", "runtime_revocation_update_allowed",
                "runtime_session_read_allowed", "session_rls_enabled", "session_policies_expected"):
            if type(probe.get(key)) is bool:
                safe[key] = probe[key]
        if safe:
            result["sql_probe"] = safe
    name = value.get("source_path")
    if type(name) is str and (name in PUBLIC_SEED_PATHS or re.fullmatch(
            r"business_api/sql/[0-9]{3}_[a-z0-9_]+\.sql", name)):
        try:
            if subprocess.run(["git", "-C", str(source), "ls-files", "--error-unmatch", "--", name],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2).returncode == 0:
                result["source_path"] = name
        except (OSError, subprocess.SubprocessError):
            pass
    frames = value.get("source_frames")
    if type(frames) is list:
        result["source_frames"] = []
        for frame in frames[:4]:
            if type(frame) is not dict or type(frame.get("file")) is not str or type(frame.get("line")) is not int or not 0 < frame["line"] <= 1000000:
                continue
            name = frame["file"]
            allowed = name in RUNTIME_FRAME_FILES
            if not allowed and re.fullmatch(r"(?:scripts|business_api|admin_service|ai_gateway|costflow)/(?:[A-Za-z0-9_]+/){0,7}[A-Za-z0-9_]+\.py", name):
                path = source / name
                try:
                    allowed = path.is_file() and path.resolve() == path and subprocess.run(
                        ["git", "-C", str(source), "ls-files", "--error-unmatch", "--", name],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2).returncode == 0
                except (OSError, RuntimeError, subprocess.SubprocessError):
                    allowed = False
            if allowed:
                result["source_frames"].append({"file": name, "line": frame["line"]})
    command = value.get("command")
    if type(command) is dict:
        safe = {"operation": command.get("operation") if type(command.get("operation")) is str and command["operation"] in {
            "create", "start", "exec", "inspect", "network", "rm", "wait", "top", "logs", "image", "container", "volume"} else "operation_unavailable"}
        for key, low, high in (("exit_code", -128, 255), ("errno", 0, 4095), ("captured_bytes", 0, 2**30)):
            if type(command.get(key)) is int and low <= command[key] <= high:
                safe[key] = command[key]
        if type(command.get("codes")) is list:
            safe["codes"] = [source_reason_code(source, code) for code in command["codes"][:32]]
        if type(command.get("os_error_numbers")) is list:
            safe["os_error_numbers"] = sorted({number for number in command["os_error_numbers"][:8]
                if type(number) is int and 0 <= number <= 4095})
        for key in ("classified_bytes", "classification_limit_bytes"):
            if type(command.get(key)) is int and 0 <= command[key] <= 16384:
                safe[key] = command[key]
        if type(command.get("classification_truncated")) is bool:
            safe["classification_truncated"] = command["classification_truncated"]
        structure = reduced_docker_error(command.get("error_structure"))
        if structure is not None:
            safe["error_structure"] = structure
        result["command"] = safe
    return result


def runtime_container_metadata(source, rows):
    if type(rows) is not list:
        return []
    result = []
    for row in rows[:10]:
        if type(row) is not dict or type(row.get("service")) is not str or row["service"] not in {
            "db", "auth", "kong", "rest", "supavisor", "business_api", "admin_service", "ai_gateway",
            "projection_job_executor", "diagnostics_retention"} or row.get("scope") != "owned_synthetic_only":
            continue
        item = {"service": row["service"], "scope": "owned_synthetic_only"}
        for key in ("absent", "running", "oom_killed"):
            if type(row.get(key)) is bool:
                item[key] = row[key]
        if type(row.get("exit_code")) is int and -128 <= row["exit_code"] <= 255:
            item["exit_code"] = row["exit_code"]
        structure = reduced_docker_error(row.get("state_error"))
        if structure is not None:
            item["state_error"] = structure
        if type(row.get("state_status")) is str and row["state_status"] in {
                "created", "running", "paused", "restarting", "removing", "exited", "dead"}:
            item["state_status"] = row["state_status"]
        if type(row.get("state_pid")) is int and 0 <= row["state_pid"] <= 2**31 - 1:
            item["state_pid"] = row["state_pid"]
        logs = row.get("log_summary")
        if type(logs) is dict:
            codes = logs.get("codes")
            item["log_summary"] = {"codes": [source_reason_code(source, code) for code in codes[:32]]
                if type(codes) is list else []}
            for key, maximum in (("captured_bytes", 16384), ("observer_returncode", 255)):
                if type(logs.get(key)) is int and -128 <= logs[key] <= maximum:
                    item["log_summary"][key] = logs[key]
            if type(logs.get("observer_pid")) is int and 0 < logs["observer_pid"] <= 2**31 - 1:
                item["log_summary"]["observer_pid"] = logs["observer_pid"]
            if logs.get("capture_limit") is None or logs.get("capture_limit") in ("deadline", "byte_ceiling"):
                item["log_summary"]["capture_limit"] = logs.get("capture_limit")
        if type(row.get("diagnostic_failure")) is dict:
            item["diagnostic_failure"] = runtime_failure_metadata(source, row["diagnostic_failure"])
        result.append(item)
    return result


def runtime_evidence_diagnostics(source, record):
    """One reduction path shared by execution, recovery and recovery failure."""
    if type(record) is not dict:
        return {}
    value = {}
    for key in ("failure", "terminal_failure"):
        if key in record:
            value[key] = source_reason_code(source, record[key])
    for key in ("failure_diagnostic", "cleanup_diagnostic", "terminal_diagnostic", "sampler_diagnostic",
                "diagnostic_collection_failure", "recovery_diagnostic", "outer_cleanup_diagnostic", "metadata_diagnostic", "receipt_diagnostic"):
        if type(record.get(key)) is dict:
            value[key] = runtime_failure_metadata(source, record[key])
    if type(record.get("container_diagnostics")) is list:
        value["container_diagnostics"] = runtime_container_metadata(source, record["container_diagnostics"])
    cleanup = record.get("cleanup")
    failures = record.get("cleanup_failures")
    if failures is None and type(cleanup) is dict:
        failures = cleanup.get("failure_diagnostics")
    if type(failures) is list:
        value["cleanup_failures"] = [runtime_failure_metadata(source, item) for item in failures[:16] if type(item) is dict]
    if "exception_type" in record:
        value["exception_type"] = public_exception_type(record["exception_type"])
    return value


def public_diagnostic(record):
    # Never echo exception text, environment, private paths or provider output.
    fields = ["status=" + public_code(record.get("status")),
        "stage=" + public_code(record.get("failed_stage")),
        "reason=" + public_code(record.get("failure", record.get("code", "none"))),
        "cleanup=" + public_code(record.get("cleanup", {}).get("status"))]
    sdk = record.get("capacity_preparation", {})
    if sdk.get("failed_operation"):
        fields.append("sdk_operation=" + public_code(sdk["failed_operation"]))
    runtime = record.get("runtime_evidence")
    runtime = runtime if type(runtime) is dict else {}
    for key in ("failed_substage", "runtime_failure", "runtime_terminal_failure"):
        value = record.get(key) if key == "failed_substage" else runtime.get(key.removeprefix("runtime_"))
        if value is not None:
            fields.append(key + "=" + public_code(value))
    for key in ("failure_diagnostic", "cleanup_diagnostic", "terminal_diagnostic", "sampler_diagnostic", "recovery_diagnostic", "outer_cleanup_diagnostic", "metadata_diagnostic", "receipt_diagnostic"):
        diagnostic = runtime_failure_metadata(Path(__file__).resolve().parents[1], runtime.get(key))
        if type(diagnostic) is dict:
            for field in ("stage", "exception_type", "reason", "sqlstate"):
                value = diagnostic.get(field)
                if type(value) is str and re.fullmatch(r"[A-Za-z0-9_]{1,80}", value):
                    fields.append("runtime_" + key + "_" + field + "=" + value)
            for field in ("errno", "exit_code", "http_status"):
                if type(diagnostic.get(field)) is int:
                    fields.append("runtime_" + key + "_" + field + "=" + str(diagnostic[field]))
            probe = diagnostic.get("http_probe")
            if type(probe) is dict:
                for field in ("check", "service", "port", "route", "expected_status", "last_http_status"):
                    fields.append("runtime_" + key + "_http_" + field + "=" + str(probe[field]))
                transport = probe.get("last_transport_error")
                if type(transport) is dict:
                    for field in ("exception_type", "errno"):
                        if field in transport:
                            fields.append("runtime_" + key + "_http_transport_" + field + "=" + str(transport[field]))
            command = diagnostic.get("command", {})
            for field in ("operation", "exit_code"):
                if field in command:
                    fields.append("runtime_" + key + "_command_" + field + "=" + str(command[field]))
            for code in command.get("codes", []):
                fields.append("runtime_" + key + "_command_code=" + code)
            for number in command.get("os_error_numbers", []):
                fields.append("runtime_" + key + "_command_os_error=" + str(number))
    errors = record.get("cleanup", {}).get("errors", [])
    fields.extend("cleanup_reason=" + public_code(code) for code in errors[:8])
    if "exception_type" in record:
        value = record["exception_type"]
        fields.append("exception_type=" + (value if type(value) is str and value in PUBLIC_EXCEPTION_TYPES else "exception_unavailable"))
    if type(record.get("errno")) is int and 0 <= record["errno"] <= 4095:
        fields.append("errno=" + str(record["errno"]))
    fields.extend(f"{key}={value}" for key, value in entry_numbers(record).items())
    sampling = {phase: record.get("capacity_observations", {}).get(phase, {}) for phase in ("pg_acquisition", "serial_acquisition")}
    sampling.update(runtime=runtime.get("resource_sampling", {}), cleanup=record.get("cleanup", {}).get("resource_sampling", {}))
    for phase, values in sampling.items():
        for key in ("count", "minimum_root_available_bytes", "minimum_available_memory_bytes"):
            value = values.get(key)
            if type(value) is int and 0 <= value <= 2**60:
                fields.append(f"{phase}_{key}={value}")
        for key in ("elapsed_seconds", "maximum_sample_gap_seconds"):
            value = values.get(key)
            if type(value) in {int, float} and math.isfinite(value) and 0 <= value <= 86400:
                fields.append(f"{phase}_{key}={value:.3f}")
    for phase in ("acquisition_command_failure", "cleanup_command_failure"):
        metadata = record.get("capacity_observations", {}).get(phase, {})
        if metadata:
            fields.append(phase + "=" + public_code(metadata.get("operation")))
            for key in ("returncode", "captured_bytes", "output_limit_bytes", "errno"):
                value = metadata.get(key)
                if type(value) is int and -128 <= value <= 64 * MIB + 1:
                    fields.append(f"{phase}_{key}={value}")
    print("CostFlow ten-service: " + "; ".join(fields), flush=True)


def public_receipt(path, record):
    # Only controller-created typed metadata reaches the one-day artifact.
    if path.exists() and path.stat().st_size <= PUBLIC_LIMIT and "capacity_preparation" not in record:
        prior = json.loads(path.read_bytes())
        previous = prior.get("capacity_preparation")
        if type(previous) is dict and previous.get("schema") == "costflow.ten_cloud_sdk_capacity.v2":
            record["capacity_preparation"] = previous
        if "capacity_observations" not in record:
            record["capacity_observations"] = {"entry": entry_numbers(prior)}
    sdk = record.get("capacity_preparation", {}).get("sdk_cleanup")
    if isinstance(sdk, dict):
        cleanup = record.setdefault("cleanup", {"complete": False, "status": "unavailable"})
        stages = cleanup.setdefault("stages", {})
        stages.setdefault("images_containers", {"complete": cleanup.get("complete") is True,
            "scope": cleanup.get("scope", "owned images and containers")})
        stages["sdk"] = sdk
        cleanup["complete"] = stages["images_containers"]["complete"] and sdk.get("complete") is True
        cleanup["status"] = "complete" if cleanup["complete"] else "cleanup_incomplete"
        if sdk.get("complete") is not True:
            cleanup.update(complete=False, status="cleanup_incomplete")
            if record.get("status") in {"passed", "prepared"}:
                record.update(status="failed", native_ten_service_qualified=False,
                    failure="sdk_cleanup_readback_unverified", failed_stage="sdk_finalization")
    raw = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode()
    require(len(raw) <= 48 * 1024, "public_receipt_bound")
    path.write_bytes(raw)
    path.chmod(0o600)
    public_diagnostic(record)


def verify_source(source, sha, tree):
    require(source.is_absolute() and source.resolve() == source, "source_path_rejected")
    def git(*argv):
        return subprocess.check_output(["git", "-C", str(source), *argv], text=True, timeout=10).strip()
    require((git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}"),
             git("status", "--porcelain", "--untracked-files=all")) == (sha, tree, ""), "source_identity_changed")
    require((source / SOURCE_EXECUTOR).is_file(), "source_executor_missing")


def sdk_tree_metadata(root, deadline, owner, ancestors, cap):
    """Stream metadata with stdlib fwalk; retain no leaf identities or inventory."""
    parent_fd, _ = storage.literal_directory_fd(root.parent, ancestors)
    descriptor = None
    try:
        info = os.stat(root.name, dir_fd=parent_fd, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            descriptor = os.open(root.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
            require(storage.literal_stat("", os.fstat(descriptor))[:7] == storage.literal_stat("", info)[:7],
                "sdk_child_identity_changed")
    except BaseException:
        if descriptor is not None:
            os.close(descriptor)
        raise
    finally:
        os.close(parent_fd)
    entries, allocated, maximum_depth = 1, info.st_blocks * 512, 0
    expected_directories, visited_directories = 1, 0
    def validate(observed, depth):
        require(time.monotonic() < deadline, "sdk_cleanup_deadline_or_reserve")
        kind = "d" if stat.S_ISDIR(observed.st_mode) else "f" if stat.S_ISREG(observed.st_mode) else "l" if stat.S_ISLNK(observed.st_mode) else "other"
        code = "sdk_top_child_type_rejected" if kind == "other" else (
            "sdk_owner_or_device_unverified" if observed.st_dev != owner.st_dev
            or (observed.st_uid, observed.st_gid) != (owner.st_uid, owner.st_gid)
            or (kind in {"f", "l"} and observed.st_nlink != 1) else
            "sdk_sticky_directory_rejected" if kind == "d" and observed.st_mode & stat.S_ISVTX else None)
        if code:
            cap["scan_failure"] = {"type": kind, "device": observed.st_dev, "uid": observed.st_uid,
                "gid": observed.st_gid, "mode": oct(observed.st_mode), "depth": depth}
            raise Blocked(code)
        return kind
    def walk_error(error):
        raise error
    try:
        validate(info, 0)
        if descriptor is not None:
            require(hasattr(os, "fwalk"), "sdk_safe_stdlib_unavailable")
            with closing(os.fwalk(".", dir_fd=descriptor, follow_symlinks=False, onerror=walk_error)) as walk:
                for relative, directories, files, directory in walk:
                    visited_directories += 1
                    depth = relative.count(os.sep)
                    maximum_depth = max(maximum_depth, depth)
                    require(depth <= SDK_SCAN_MAX_DEPTH, "sdk_scan_depth_bound")
                    validate(os.fstat(directory), depth)
                    require(os.access(".", os.W_OK | os.X_OK, dir_fd=directory, effective_ids=True), "sdk_directory_not_writable")
                    with os.scandir(directory) as direct:
                        require({entry.name for entry in direct} == set(chain(directories, files)),
                            "sdk_scan_directory_incomplete")
                    actual_directories = set()
                    for name in chain(directories, files):
                        observed = os.stat(name, dir_fd=directory, follow_symlinks=False)
                        kind = validate(observed, depth + 1)
                        require(kind != "d" or depth < SDK_SCAN_MAX_DEPTH, "sdk_scan_depth_bound")
                        if kind == "d":
                            expected_directories += 1
                            actual_directories.add(name)
                        entries += 1
                        allocated += observed.st_blocks * 512
                    directories[:] = [name for name in directories if name in actual_directories]
            require(visited_directories == expected_directories, "sdk_scan_directory_incomplete")
        require(entries <= 2**60 and allocated <= 2**60, "sdk_scan_numeric_bound")
        return {"identity": storage.literal_stat("", info)[:7], "allocated_bytes": allocated, "entries": entries,
            "scan_mode": "stdlib_fwalk_metadata_only", "maximum_depth": maximum_depth}
    finally:
        if descriptor is not None:
            os.close(descriptor)


def sdk_metadata_snapshot(sdk_fd, cap, deadline, checkpoint):
    """Bounded, JSON-escaped direct-child identities; names classify, never authorize."""
    names = []
    with os.scandir(sdk_fd) as iterator:
        for entry in iterator:
            require(time.monotonic() < deadline, "sdk_cleanup_deadline_or_reserve")
            names.append(entry.name)
            if len(names) > SDK_TOP_ENTRIES:
                break
    cap.update(snapshot_complete=len(names) <= SDK_TOP_ENTRIES, children_count=len(names),
        children_count_exact=len(names) <= SDK_TOP_ENTRIES, identity_columns=list(storage.LITERAL_COLUMNS[:7]))
    hashed = hashlib.sha256()
    for name in sorted(names[:SDK_TOP_ENTRIES]):
        row = storage.literal_stat("", os.stat(name, dir_fd=sdk_fd, follow_symlinks=False))
        candidate = {"name": name, "status": "observed", "classification": "vendor_family" if name in SDK_FAMILIES else "other_sdk_content",
            "identity": row[:7], "mode": oct(row[6]), "size": row[7], "entry_allocated_bytes": row[8] * 512, "links": row[9]}
        cap["candidates"].append(candidate)
        projected = dict(cap, candidates=[dict(row, allocated_bytes=2**60, entries=2**60,
            scan_mode="stdlib_fwalk_metadata_only", maximum_depth=SDK_SCAN_MAX_DEPTH,
            preflight_seconds=999.999, capture_recheck_seconds=999.999, deletion_seconds=999.999,
            metadata_rechecked_after_capture=True, status="removal_pending")
            for row in cap["candidates"]], selected=[row["name"] for row in cap["candidates"]],
            conservative_reclaim_bytes=2**60, allocated_bytes=2**60, entries=2**60)
        if len(json.dumps(projected, ensure_ascii=True).encode()) > SDK_METADATA_LIMIT - 2048:
            cap["candidates"].pop()
            cap["snapshot_complete"] = False
            break
        hashed.update(json.dumps({key: value for key, value in candidate.items() if key != "status"},
            sort_keys=True, separators=(",", ":")).encode() + b"\n")
    cap["observed_metadata_sha256"] = hashed.hexdigest()
    cap["snapshot_hash_scope"] = "recorded_direct_child_metadata"
    cap["observed_children"] = len(cap["candidates"])
    checkpoint()
    print("CostFlow SDK metadata: " + json.dumps(cap, ensure_ascii=True, sort_keys=True, separators=(",", ":")), flush=True)
    require(cap["snapshot_complete"], "sdk_metadata_bound")
    require(names, "sdk_empty")
    return sorted(names)


def reclaim_sdk_contents(cap, deadline, protected, checkpoint):
    """One authorized unused SDK subtree; preserve roots, ancestors and permissions."""
    require(shutil.rmtree.avoids_symlink_attacks and os.access in os.supports_effective_ids, "sdk_safe_stdlib_unavailable")
    started = time.monotonic()
    sdk_fd, ancestors = storage.literal_directory_fd(SDK_ROOT)
    capture_fd = None
    capture_name = ".costflow-sdk-capture-" + os.environ["GITHUB_RUN_ID"]
    try:
        owner = os.fstat(sdk_fd)
        writable = os.access(".", os.W_OK | os.X_OK, dir_fd=sdk_fd, effective_ids=True)
        cap.update(sdk_root=str(SDK_ROOT), root_ancestor_identities=ancestors, root_preserved=True,
            root_identity={"device": owner.st_dev, "inode": owner.st_ino, "uid": owner.st_uid, "gid": owner.st_gid,
                "mode": oct(owner.st_mode), "type": "d", "effective_write_search": writable},
            candidates=[], selected=[], removed_children=0, preflight_complete=False, operation="snapshot",
            metadata_scope="direct_child_identity_and_streamed_capacity", scan_maximum_depth=SDK_SCAN_MAX_DEPTH)
        checkpoint()
        require(owner.st_dev == Path("/").stat().st_dev, "sdk_root_rejected")
        require(owner.st_uid in {0, os.getuid()} and not owner.st_mode & stat.S_ISVTX, "sdk_root_owner_unverified")
        require(writable, "sdk_directory_not_writable")
        require(not any(mount == SDK_ROOT or SDK_ROOT in mount.parents for mount in storage.literal_mounts()), "sdk_mount_rejected")
        require(not any(path.is_relative_to(SDK_ROOT) for path in protected), "required_tool_in_sdk_candidate")
        sdk_metadata_snapshot(sdk_fd, cap, deadline, checkpoint)
        candidates = cap["candidates"]
        # Check every direct identity, but never enumerate an unselected subtree.
        for candidate in candidates:
            name, identity = candidate["name"], candidate["identity"]
            require(not name.startswith(".costflow-sdk-capture-"), "sdk_pending_capture_rejected")
            require(identity[1] in {"d", "f", "l"}, "sdk_top_child_type_rejected")
            require(identity[2] == owner.st_dev and (identity[4], identity[5]) == (owner.st_uid, owner.st_gid)
                and (identity[1] not in {"f", "l"} or candidate["links"] == 1), "sdk_owner_or_device_unverified")
        def namespace(*, captured=None, capture_present=False):
            require(time.monotonic() < deadline, "sdk_cleanup_deadline_or_reserve")
            check_fd, _ = storage.literal_directory_fd(SDK_ROOT, ancestors)
            os.close(check_fd)
            require(not any(mount == SDK_ROOT or SDK_ROOT in mount.parents for mount in storage.literal_mounts()), "sdk_mount_rejected")
            remaining = [row for row in candidates if row["status"] != "removed" and row["name"] != captured]
            with os.scandir(sdk_fd) as iterator:
                observed_names = {entry.name for entry in islice(iterator, SDK_TOP_ENTRIES + 2)}
            require(len(observed_names) <= SDK_TOP_ENTRIES + 1, "sdk_child_list_changed")
            require(observed_names == {*(row["name"] for row in remaining),
                *([capture_name] if capture_present else [])}, "sdk_child_list_changed")
            for row in remaining:
                observed = storage.literal_stat("", os.stat(row["name"], dir_fd=sdk_fd, follow_symlinks=False))
                require(observed[:7] == row["identity"] and observed[9] == row["links"], "sdk_child_identity_changed")
        selected = []
        cap["conservative_reclaim_bytes"] = 0
        priority = {name: index for index, name in enumerate(("ndk", "build-tools", "extras"))}
        for candidate in sorted(candidates, key=lambda row: (priority.get(row["name"], 3), row["name"])):
            name, identity = candidate["name"], candidate["identity"]
            cap.update(operation="preflight", active_candidate=name)
            checkpoint()
            expected = dict(ancestors)
            scan_started = time.monotonic()
            try:
                metadata = sdk_tree_metadata(SDK_ROOT / name, deadline, owner, expected, cap)
            finally:
                candidate["preflight_seconds"] = round(time.monotonic() - scan_started, 3)
            require(metadata["identity"] == identity, "sdk_child_identity_changed")
            candidate.update(metadata, status="verified")
            selected.append(candidate)
            # Old observations only order scans; credit is this run's validated stat data.
            cap["conservative_reclaim_bytes"] += metadata["allocated_bytes"] - (
                os.stat(name, dir_fd=sdk_fd, follow_symlinks=False).st_blocks * 512 if identity[1] == "d" else 0)
            if shutil.disk_usage("/").free + cap["conservative_reclaim_bytes"] >= CAPACITY_TARGET:
                break
        cap.pop("active_candidate", None)
        cap.update(preflight_complete=True, operation="planned", selected=[row["name"] for row in selected],
            allocated_bytes=sum(row["allocated_bytes"] for row in selected), entries=sum(row["entries"] for row in selected))
        # Reserve worst-case statuses/failure/final fields before the first mutation.
        require(len(json.dumps(cap, ensure_ascii=True).encode()) <= SDK_METADATA_LIMIT - 2048, "sdk_metadata_bound")
        checkpoint()
        require(shutil.disk_usage("/").free + cap["conservative_reclaim_bytes"] >= CAPACITY_TARGET,
            "unused_sdk_capacity_insufficient")
        require(re.fullmatch(r"[0-9]{1,20}", os.environ["GITHUB_RUN_ID"]), "sdk_run_identity_rejected")
        require(time.monotonic() < deadline and shutil.disk_usage("/").free >= 8 * GIB, "sdk_cleanup_deadline_or_reserve")
        namespace()
        check_fd, _ = storage.literal_directory_fd(SDK_ROOT, ancestors)
        os.close(check_fd)
        cap["capture_name"] = capture_name
        os.mkdir(capture_name, mode=0o700, dir_fd=sdk_fd)
        capture_fd = os.open(capture_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=sdk_fd)
        capture = os.fstat(capture_fd)
        capture_identity = [capture.st_dev, capture.st_ino, capture.st_uid, capture.st_gid, capture.st_mode]
        require(capture.st_dev == owner.st_dev and capture.st_uid == os.getuid() and stat.S_IMODE(capture.st_mode) == 0o700,
            "sdk_capture_owner_unverified")
        cap["capture_identity"] = capture_identity
        def rebind_capture():
            check_fd, _ = storage.literal_directory_fd(SDK_ROOT, ancestors)
            os.close(check_fd)
            observed = storage.literal_stat("", os.stat(capture_name, dir_fd=sdk_fd, follow_symlinks=False))
            require([observed[2], observed[3], observed[4], observed[5], observed[6]] == capture_identity,
                "sdk_capture_identity_changed")
            require(not any(mount == SDK_ROOT or SDK_ROOT in mount.parents for mount in storage.literal_mounts()), "sdk_mount_rejected")
        for candidate in selected:
            cap.update(operation="capture", active_candidate=candidate["name"])
            require(time.monotonic() < deadline and shutil.disk_usage("/").free >= 8 * GIB, "sdk_cleanup_deadline_or_reserve")
            rebind_capture()
            candidate["status"] = "capture_pending"
            checkpoint()
            rebind_capture()
            namespace(capture_present=True)
            os.rename(candidate["name"], candidate["name"], src_dir_fd=sdk_fd, dst_dir_fd=capture_fd)
            captured = storage.literal_stat("", os.stat(candidate["name"], dir_fd=capture_fd, follow_symlinks=False))
            require(captured[:7] == candidate["identity"], "sdk_child_identity_changed")
            expected = dict(ancestors)
            expected[str(SDK_ROOT / capture_name)] = capture_identity
            cap["operation"] = "capture_recheck"
            scan_started = time.monotonic()
            try:
                observed = sdk_tree_metadata(SDK_ROOT / capture_name / candidate["name"], deadline, owner, expected, cap)
            finally:
                candidate["capture_recheck_seconds"] = round(time.monotonic() - scan_started, 3)
            require(all(observed[key] == candidate[key] for key in ("allocated_bytes", "entries", "maximum_depth")),
                "sdk_child_capacity_changed")
            candidate["metadata_rechecked_after_capture"] = True
            candidate["status"] = "removal_pending"
            cap["operation"] = "delete"
            checkpoint()
            rebind_capture()
            namespace(captured=candidate["name"], capture_present=True)
            require(storage.literal_stat("", os.stat(candidate["name"], dir_fd=capture_fd, follow_symlinks=False))[:7]
                == candidate["identity"], "sdk_child_identity_changed")
            require(time.monotonic() < deadline and shutil.disk_usage("/").free >= 8 * GIB, "sdk_cleanup_deadline_or_reserve")
            delete_started = time.monotonic()
            try:
                if candidate["identity"][1] == "d":
                    shutil.rmtree(candidate["name"], dir_fd=capture_fd)
                else:
                    os.unlink(candidate["name"], dir_fd=capture_fd)
            finally:
                candidate["deletion_seconds"] = round(time.monotonic() - delete_started, 3)
            require(candidate["name"] not in os.listdir(capture_fd), "sdk_child_remains")
            candidate["status"] = "removed"
            cap["removed_children"] += 1
            checkpoint()
        cap.update(operation="finalize")
        cap.pop("active_candidate", None)
        rebind_capture()
        os.rmdir(capture_name, dir_fd=sdk_fd)
        cap["capture_removed"] = True
        check_fd, _ = storage.literal_directory_fd(SDK_ROOT, ancestors)
        os.close(check_fd)
        namespace()
        cap["remaining_children"] = sum(row["status"] != "removed" for row in candidates)
        cap["remaining_namespace_verified"] = True
        cap["root_preserved"] = True
        require(shutil.disk_usage("/").free >= CAPACITY_TARGET, "sdk_reclaim_readback_insufficient")
    finally:
        cap["elapsed_seconds"] = round(time.monotonic() - started, 3)
        if capture_fd is not None:
            os.close(capture_fd)
        os.close(sdk_fd)


def capacity_evidence(private, public):
    """Bounded read-only finalization; no cleanup/resume and no leaf manifest."""
    path = public / "summary.json"
    if not path.exists():
        return 0
    require(not path.is_symlink() and path.stat().st_size <= PUBLIC_LIMIT, "sdk_receipt_bound")
    record = json.loads(path.read_bytes())
    cap = record.get("capacity_preparation", {})
    if cap.get("schema") != "costflow.ten_cloud_sdk_capacity.v2":
        return 0
    cap["root_final_bytes"] = shutil.disk_usage("/").free
    capture_absent, namespace_verified = "capture_name" not in cap, "root_ancestor_identities" not in cap
    if "root_ancestor_identities" in cap:
        descriptor = None
        try:
            descriptor, _ = storage.literal_directory_fd(SDK_ROOT, cap["root_ancestor_identities"])
            cap["root_preserved"] = True
            with os.scandir(descriptor) as iterator:
                names = {entry.name for entry in islice(iterator, SDK_TOP_ENTRIES + 2)}
            require(len(names) <= SDK_TOP_ENTRIES + 1, "sdk_metadata_bound")
            capture_absent = cap.get("capture_name") not in names
            remaining = [row for row in cap.get("candidates", []) if row["status"] != "removed"]
            namespace_verified = set(names) == {row["name"] for row in remaining}
            for row in remaining:
                observed = storage.literal_stat("", os.stat(row["name"], dir_fd=descriptor, follow_symlinks=False))
                namespace_verified &= observed[:7] == row.get("identity") and observed[9] == row.get("links")
            namespace_verified &= not any(mount == SDK_ROOT or SDK_ROOT in mount.parents for mount in storage.literal_mounts())
        except (OSError, ValueError):
            if descriptor is None:
                cap["root_preserved"] = False
            namespace_verified = False
        finally:
            if descriptor is not None:
                os.close(descriptor)
    cap["pending_children"] = sum(row["status"] in {"capture_pending", "removal_pending"} for row in cap.get("candidates", []))
    complete = capture_absent and namespace_verified and cap["pending_children"] == 0
    cap["sdk_cleanup"] = {"complete": complete, "status": "complete" if complete else "cleanup_incomplete",
        "scope": "selected SDK candidates and owned capture; unselected direct identities preserved",
        "capture_absent": capture_absent, "remaining_namespace_verified": namespace_verified,
        "pending_children": cap["pending_children"], "recovery_boundary": "read_only_report_no_resume_or_unverified_deletion"}
    public_receipt(path, record)
    return 0


def early_docker_info(config, observation):
    """Bounded read-only CLI entry; expose fixed diagnostics, never raw stderr."""
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    observation.update(address_space_soft_bytes=None if soft == resource.RLIM_INFINITY else soft,
        address_space_hard_bytes=None if hard == resource.RLIM_INFINITY else hard,
        timeout_seconds=10, output_limit_bytes=PUBLIC_LIMIT)
    def limits():
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_FSIZE, (PUBLIC_LIMIT, PUBLIC_LIMIT))
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as error_output:
        try:
            result = subprocess.run(["docker", "--config", str(config), "--host", "unix:///var/run/docker.sock",
                "info", "--format", "{{json .}}"], stdin=subprocess.DEVNULL, stdout=output, stderr=error_output,
                timeout=10, env={"PATH": "/usr/local/bin:/usr/bin:/bin"}, preexec_fn=limits)
        except (OSError, subprocess.TimeoutExpired) as error:
            observation["exec_errno"] = error.errno if isinstance(error, OSError) else None
            raise Blocked("early_docker_info_timeout" if isinstance(error, subprocess.TimeoutExpired) else
                "early_docker_cli_missing" if isinstance(error, FileNotFoundError) else
                "early_docker_exec_permission_denied" if isinstance(error, PermissionError) else "early_docker_exec_failed") from None
        output.seek(0)
        raw = output.read(PUBLIC_LIMIT)
        error_output.seek(0)
        diagnostic = error_output.read(PUBLIC_LIMIT).lower()
        observation.update(returncode=result.returncode, stdout_bytes=len(raw), stderr_bytes=len(diagnostic))
        require(len(raw) < PUBLIC_LIMIT and len(diagnostic) < PUBLIC_LIMIT and result.returncode != -signal.SIGXFSZ,
            "early_docker_info_output_bound")
        if result.returncode:
            raise Blocked("early_docker_cli_address_space_failed" if b"failed to reserve page summary memory" in diagnostic else
                "early_docker_socket_permission_denied" if b"permission denied" in diagnostic and b"docker.sock" in diagnostic else
                "early_docker_daemon_unavailable" if (b"cannot connect to the docker daemon" in diagnostic
                    or b"failed to connect to the docker api" in diagnostic) else "early_docker_info_failed")
        try:
            info = json.loads(raw)
        except (ValueError, UnicodeError):
            raise Blocked("early_docker_info_json_invalid") from None
        require(type(info) is dict and type(info.get("Driver")) is str and type(info.get("DockerRootDir")) is str
            and all(type(info.get(key)) is int and info[key] > 0 for key in ("NCPU", "MemTotal")), "early_docker_info_schema_invalid")
        observation["json_object_verified"] = True
        return info


def prepare_capacity(source, private, public, review):
    """Post-bootstrap capacity preparation; unprivileged fixed SDK contents only."""
    capacity_started = time.monotonic()
    require(os.environ.get("CF_BOOTSTRAP_COMPLETED") == "true" and sys.version.split()[0] == "3.13.7",
        "post_bootstrap_capacity_required")
    verify_source(source, review["CF_SOURCE_SHA"], review["CF_SOURCE_TREE"])
    require(os.geteuid() != 0, "nonroot_hosted_capacity_required")
    control = Path(__file__).resolve().parents[1]
    require(control == Path(os.environ["GITHUB_WORKSPACE"]) / "control", "capacity_control_path_rejected")
    tree = subprocess.check_output(["git", "-C", str(control), "rev-parse", "HEAD^{tree}"], text=True, timeout=10).strip()
    verify_source(control, review["CF_CONSTRUCTION_SHA"], tree)
    end = min(capacity_started + 110, float(os.environ["CF_TEN_ABSOLUTE_DEADLINE"]) - 1170 - 10)
    record = {"schema": "costflow.ten_cloud_public.v1", "status": "blocked", "failed_stage": "capacity_preparation",
        "native_ten_service_qualified": False, "production_recovery_qualified": False, "production_calls": 0,
        "source_commit": review["CF_SOURCE_SHA"], "source_tree": review["CF_SOURCE_TREE"],
        "construction_commit": review["CF_CONSTRUCTION_SHA"], "github_run_id": os.environ["GITHUB_RUN_ID"],
        "capacity_preparation": {"schema": "costflow.ten_cloud_sdk_capacity.v2", "planning_target_bytes": CAPACITY_TARGET,
            "candidates": [], "selected": [], "removed_children": 0, "bootstrap_completed": True,
            "effective_memory_cpu_admission": "deferred_to_retained_gate"}}
    config = private / "early-docker-config"
    try:
        record["capacity_preparation"]["sdk_preparation_budget_seconds"] = max(0, math.floor(end - time.monotonic()))
        record["capacity_observations"] = {"entry": {"root_available_bytes": shutil.disk_usage("/").free,
            "root_required_bytes": CAPACITY_TARGET,
            "seconds_remaining": math.floor(float(os.environ["CF_TEN_ABSOLUTE_DEADLINE"]) - time.monotonic()), "seconds_required": 1170}}
        require(time.monotonic() + 5 < end, "early_capacity_time_insufficient")
        config.mkdir(mode=0o700)
        info = early_docker_info(config, record["capacity_preparation"].setdefault("docker_info", {}))
        # Docker's Go runtime reserves virtual address space before any daemon read.
        # Keep the SDK controller's hard256MiB bound, applied after this read-only
        # CLI exits and before all inventory/planning/deletion; no later child CLI.
        resource.setrlimit(resource.RLIMIT_AS, (256 * MIB, 256 * MIB))
        record["capacity_preparation"]["controller_address_space_bytes"] = 256 * MIB
        require(info["Driver"] == "overlay2" or (info["Driver"] == "overlayfs"
            and dict(info.get("DriverStatus", [])).get("driver-type") == "io.containerd.snapshotter.v1"), "cow_driver_required")
        device = Path("/").stat().st_dev
        for path in (private, public, source, Path("/srv"), Path(info["DockerRootDir"])):
            require(path.resolve() == path and path.stat().st_dev == device, "early_same_filesystem_required")
        auxiliary = Path("/mnt")
        if auxiliary.is_dir() and auxiliary.resolve() == auxiliary:
            record["capacity_preparation"]["existing_mnt"] = {"same_root_device": auxiliary.stat().st_dev == device,
                "available_bytes": shutil.disk_usage(auxiliary).free, "used_for_root_admission": False}
        # These are cheap host upper bounds, not effective cgroup admission.
        host_memory = next(int(line.split()[1]) * 1024 for line in Path("/proc/meminfo").read_text().splitlines()
            if line.startswith("MemAvailable:"))
        record["capacity_observations"]["entry"].update(available_memory_bytes=min(host_memory, info["MemTotal"]),
            required_memory_bytes=4544 * MIB)
        require(min(host_memory, info["MemTotal"]) >= 4544 * MIB, "early_host_memory_insufficient")
        host_cpu = min(len(os.sched_getaffinity(0)), info["NCPU"])
        record["capacity_observations"]["entry"].update(host_cpu_millicores=host_cpu * 1000, host_cpu_required_millicores=2000)
        require(host_cpu >= 2, "early_host_cpu_insufficient")
        before = shutil.disk_usage("/").free
        record["capacity_observations"]["entry"].update(root_available_bytes=before,
            root_deficit_bytes=max(0, CAPACITY_TARGET - before),
            seconds_remaining=math.floor(float(os.environ["CF_TEN_ABSOLUTE_DEADLINE"]) - time.monotonic()))
        cap = record["capacity_preparation"]
        cap.update(root_before_bytes=before, host_memory_upper_bound_bytes=host_memory,
            effective_memory_cpu_admission="deferred_to_retained_gate", reclamation_required=before < CAPACITY_TARGET,
            reclamation_reason="measured_entry_deficit" if before < CAPACITY_TARGET else "entry_capacity_sufficient")
        require(before >= 8 * GIB, "early_root_reserve_insufficient")
        if before < CAPACITY_TARGET:
            require((review["CF_SOURCE_SHA"], review["CF_SOURCE_TREE"]) == SDK_UNUSED_SOURCE, "sdk_unused_source_unverified")
            require(os.environ.get("ImageOS") == "ubuntu24" and re.fullmatch(r"[0-9]{8}\.[0-9]+\.[0-9]+", os.environ.get("ImageVersion", "")),
                "official_ubuntu_image_identity_required")
            cap.update(image_os=os.environ["ImageOS"], image_version=os.environ["ImageVersion"])
            require(signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0), "sdk_cleanup_timer_already_active")
            old_handler = signal.getsignal(signal.SIGALRM)
            def timed_out(*_):
                raise TimeoutError("bounded SDK contents cleanup")
            signal.signal(signal.SIGALRM, timed_out)
            signal.setitimer(signal.ITIMER_REAL, max(0.001, end - time.monotonic()))
            try:
                reclaim_sdk_contents(cap, end, (source, control, private, public, Path(sys.executable).resolve(), Path(info["DockerRootDir"])),
                    lambda: public_receipt(public / "summary.json", record))
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, old_handler)
        cap["root_after_bytes"] = shutil.disk_usage("/").free
        require(cap["root_after_bytes"] >= CAPACITY_TARGET, "complete_chain_preparation_insufficient")
        record["capacity_observations"]["entry"].update(root_available_bytes=cap["root_after_bytes"], root_deficit_bytes=0)
        record["status"] = "prepared"
    except BaseException as error:
        record["capacity_preparation"]["failed_operation"] = record["capacity_preparation"].get("operation", "entry")
        record["capacity_preparation"]["error_class"] = type(error).__name__
        record["capacity_preparation"]["errno"] = error.errno if isinstance(error, OSError) else None
        record["failure"] = str(error) if isinstance(error, Blocked) else (
            "early_capacity_permission_denied" if isinstance(error, PermissionError) else
            "early_capacity_inventory_deadline" if isinstance(error, TimeoutError) else
            "early_capacity_literal_missing" if isinstance(error, FileNotFoundError) else
            "early_capacity_io_failed" if isinstance(error, OSError) else
            {"literal inventory entry bound": "sdk_inventory_entry_bound",
             "literal inventory descriptor bound": "sdk_inventory_descriptor_bound",
             "literal inventory device or type rejected": "sdk_inventory_device_or_type_rejected",
             "literal inventory root rejected": "sdk_inventory_root_rejected",
             "literal inventory mount rejected": "sdk_inventory_mount_rejected",
             "literal inventory directory changed": "sdk_inventory_directory_changed",
             "literal ancestor identity changed": "sdk_ancestor_identity_changed",
             "literal directory path rejected": "sdk_literal_path_rejected"}.get(str(error), "early_capacity_inventory_unverified")
            if isinstance(error, ValueError) else "early_capacity_failed")
    finally:
        if config.exists():
            config.rmdir()
        cap = record["capacity_preparation"]
        if cap.get("capture_name") and not cap.get("capture_removed"):
            cap["sdk_cleanup"] = {"complete": False, "status": "cleanup_incomplete",
                "scope": "owned SDK capture awaiting read-only final report", "capture_absent": False}
        record["cleanup"] = {"complete": True, "status": "complete", "scope": "no image or container mutation admitted"}
        record["capacity_preparation"]["root_final_bytes"] = shutil.disk_usage("/").free
        public_receipt(public / "summary.json", record)
        capacity_evidence(private, public)
    final = json.loads((public / "summary.json").read_bytes())
    return 0 if final["status"] == "prepared" and final["capacity_preparation"]["sdk_cleanup"]["complete"] else 1


def load_runtime(source):
    sys.path[:0] = [str(source), str(source / "scripts")]
    runtime = importlib.import_module("scripts.phase9_synthetic_api_rehearsal")
    require(runtime.ROOT == source and hasattr(runtime, "ten_service_execute"), "source_executor_missing")
    require(callable(getattr(runtime, "ten_service_cpu_headroom", None)), "source_cpu_hierarchy_gate_missing")
    require(callable(getattr(runtime, "_ten_failure", None)) and hasattr(runtime, "TEN_RUNTIME_STAGES"),
            "source_runtime_diagnostics_required")
    recovery = importlib.import_module("scripts.real_auth_recovery")
    owner_module = importlib.import_module("scripts.real_auth_stack")
    return runtime, recovery, owner_module


class Samples:
    def __init__(self, recovery, *, peak, floor=8 * GIB, continue_after_fault=False):
        self.recovery, self.peak, self.floor = recovery, peak, floor
        self.continue_after_fault = continue_after_fault
        self.started = datetime.now(UTC)
        self.values, self.errors, self.stop = [], [], threading.Event()
        try:
            self.root_baseline = shutil.disk_usage("/").free
        except OSError:
            self.root_baseline = None
            self.errors.append("resource_readback_unverified")
        self.thread = threading.Thread(target=self.watch, daemon=True)

    def sample(self):
        value = {"elapsed_seconds": (datetime.now(UTC) - self.started).total_seconds(),
                 "root_available_bytes": None, "available_memory_bytes": None}
        faults = []
        for key, read in (("root_available_bytes", lambda: shutil.disk_usage("/").free),
                          ("available_memory_bytes", lambda: self.recovery.memory_headroom()["effective_available_bytes"])):
            try:
                value[key] = read()
                require(type(value[key]) is int and value[key] >= 0, "resource_readback_unverified")
            except Exception:
                value[key] = None
                faults.append("resource_readback_unverified")
        self.values.append(value)
        if value["root_available_bytes"] is not None:
            if value["root_available_bytes"] < self.floor:
                faults.append("root_reserve_breached")
            if self.root_baseline is None:
                faults.append("resource_readback_unverified")
            elif self.root_baseline - value["root_available_bytes"] > self.peak:
                faults.append("disk_growth_breached")
        if value["available_memory_bytes"] is not None and value["available_memory_bytes"] < GIB:
            faults.append("memory_reserve_breached")
        self.errors.extend(code for code in faults if code not in self.errors)
        require(not faults, "live_reserve_breached" if "resource_readback_unverified" not in faults else "live_sampler_readback_failed")

    def watch(self):
        while not self.stop.wait(0.5):
            try:
                self.sample()
            except BaseException:
                if not self.errors:
                    self.errors.append("live_sampler_or_reserve_failed")
                if not self.continue_after_fault:
                    return

    def begin(self):
        try:
            self.sample()
        except Blocked:
            if not self.continue_after_fault:
                raise
        self.thread.start()
        return self

    def check(self):
        require(not self.errors, "live_sampler_or_reserve_failed")

    def end(self):
        self.stop.set()
        self.thread.join(timeout=2)
        try:
            self.sample()
        finally:
            self.check()
        require(not self.thread.is_alive(), "sampler_not_reaped")


REVIEWED_SERVICE_BASES = service_inputs.REVIEWED_BASES


def recipe(raw, base, run_id, *, base_lock=None, base_manifest=None):
    lines = raw.splitlines(keepends=True)
    first = next((index for index, line in enumerate(lines) if line.strip() and not line.lstrip().startswith("#")), len(lines))
    prefix, tail = "".join(lines[:first]), "".join(lines[first + 1:])
    logical_tail = re.sub(r"(?<!\\)\\[ \t]*\r?\n", "", "\n".join(
        line for line in tail.split("\n") if line.strip() and not line.lstrip().startswith("#")))
    header = lines[first] if first < len(lines) else ""
    header_ok = re.fullmatch(r"FROM python:[A-Za-z0-9_.-]+\r?\n", header)
    pinned = re.fullmatch(r"FROM python:([A-Za-z0-9_.-]+)@(sha256:[0-9a-f]{64})\r?\n", header)
    if pinned:
        require(isinstance(base_lock, dict) and isinstance(base_manifest, bytes),
                "reviewed_base_manifest_required")
        image = base_lock.get("base_image")
        require(isinstance(image, dict), "reviewed_base_manifest_binding_required")
        tag, from_digest = pinned.groups()
        expected = REVIEWED_SERVICE_BASES.get(tag)
        require(expected is not None and from_digest == expected and base == "python@" + expected
                and image.get("tag") == tag and image.get("digest") == expected
                and image.get("url") == "https://registry-1.docker.io/v2/library/python/manifests/" + tag
                and image.get("manifest_file") == "base-image.manifest.json"
                and base_lock.get("python_minor") == tag.removesuffix("-slim")
                and "sha256:" + digest(base_manifest) == expected,
                "reviewed_base_manifest_binding_required")
        header_ok = True
    require(header_ok
            and len(re.findall(r"(?im)^[ \t]*FROM(?:[ \t]|$)", raw)) == 1
            and re.fullmatch(r"python@sha256:[0-9a-f]{64}", base)
            and not re.search(r"(?im)^\s*FROM(?:\s|$)", logical_tail)
            and not re.search(r"(?im)^[ \t]*#[ \t]*(?:syntax|escape|check)[ \t]*=", prefix),
            "reviewed_single_stage_recipe_required")
    return (prefix + f"FROM {base}\nLABEL {LABEL}=\"{run_id}\"\n"
            "ENV PIP_INDEX_URL=https://pypi.org/simple PIP_EXTRA_INDEX_URL=\"\" "
            "PIP_ONLY_BINARY=:all: PIP_RETRIES=0 PIP_DEFAULT_TIMEOUT=15 PIP_DISABLE_PIP_VERSION_CHECK=1\n" + tail)


def image_removal_order(images, baseline):
    """Children before parents; reject unbound parents/cycles rather than prune."""
    pending, result = dict(images), []
    require(not set(pending) & set(baseline), "baseline_image_deletion_refused")
    require(all(row.get("Parent") in {"", None, *images, *baseline} for row in images.values()),
            "owned_image_parent_unbound")
    while pending:
        parents = {row.get("Parent") for row in pending.values()}
        leaves = sorted(identity for identity in pending if identity not in parents)
        require(leaves, "owned_image_graph_cycle")
        for identity in leaves:
            result.append(identity)
            pending.pop(identity)
    return result


def image_cleanup_plan(images, baseline, pulls, run_id, container_images=()):
    """Include registered new bases; preserve foreign references and their ancestors."""
    require(len(images) <= 256 and all(re.fullmatch(r"sha256:[0-9a-f]{64}", i) for i in images), "image_inventory_bound")
    require(all(type(entry["reference"]) is str and 0 < len(entry["reference"]) < 512
                and re.fullmatch(r"sha256:[0-9a-f]{64}", entry["image_id"])
                and type(entry["completed"]) is bool for entry in pulls), "pull_manifest_unverified")
    labeled = {i for i, row in images.items() if (row.get("Config", {}).get("Labels") or {}).get(LABEL) == run_id}
    require(not labeled & baseline, "baseline_image_deletion_refused")
    acquired = {entry["image_id"] for entry in pulls}
    require(not acquired & baseline, "baseline_image_deletion_refused")
    candidates = labeled | (acquired & images.keys())
    allowed_refs = {i: {entry["reference"] for entry in pulls if entry["image_id"] == i} for i in candidates}
    tags = {"costflow-ten-" + run_id + "-" + service + ":synthetic" for service in ("business_api", "admin_service", "ai_gateway")}
    for identity in labeled:
        allowed_refs[identity].update(tags)
    shared = set(container_images) | (images.keys() - candidates)
    for identity in candidates:
        row = images[identity]
        refs = set(row.get("RepoTags") or []) | set(row.get("RepoDigests") or [])
        if refs - allowed_refs[identity]:
            shared.add(identity)
    protected = set()
    for identity in shared:
        seen = set()
        while identity in images:
            require(identity not in seen, "owned_image_graph_cycle")
            seen.add(identity)
            if identity in candidates:
                protected.add(identity)
            identity = images[identity].get("Parent")
    removable = candidates - protected
    order = image_removal_order({i: images[i] for i in removable}, set(images) - removable | baseline)
    return {"order": order, "protected": sorted(protected), "allowed_refs": allowed_refs}


class Acquisition:
    def __init__(self, runtime, recovery, owners, source, private, deadline, review):
        self.rt, self.recovery, self.owners, self.source = runtime, recovery, owners, source
        self.private, self.deadline, self.review = private, deadline, review
        self.run_id, self.phase, self.stage = uuid.uuid4().hex, None, "preflight"
        self.files, self.dirs, self.pulls, self.active = [], [], [], None
        self.active_created = None
        self.baseline, self.baseline_images, self.runtime_result = None, set(), None
        self.observations = {}
        self.substage = "runner_admission"
        self.cleanup_monitor, self.image_plan = None, None
        self.owner = owners.OwnedStack({}, runner=self.command)
        self.owner.run_id = self.run_id
        self.owner.on_change = self.journal
        if callable(getattr(self.rt, "_ten_failure", None)):
            self.owner.on_cleanup_failure = lambda error: self.rt._ten_failure(error, "helper_cleanup")
        self.owner.private = self.mkdir(private / "inputs")
        self.docker_config = self.mkdir(private / "docker-config")
        self.journal_index = 0
        self.started = time.monotonic()

    def mkdir(self, path):
        path.mkdir(mode=0o700)
        self.dirs.append(path)
        return path

    def file(self, path, raw):
        with path.open("xb") as stream:
            path.chmod(0o600)
            self.files.append(path)
            stream.write(raw)
        return path

    def journal(self):
        value = {"schema": "costflow.ten_cloud_owned.v1", "run_id": self.run_id,
            "github_run_id": os.environ["GITHUB_RUN_ID"], "review": self.review, "stage": self.stage,
            "baseline": self.baseline, "baseline_images": sorted(self.baseline_images), "pulls": self.pulls,
            "owned": self.owner.snapshot(), "files": [str(p) for p in self.files],
            "dirs": [str(p) for p in self.dirs],
            "active": None if self.active is None else {"pid": self.active.pid, "args": self.active.args,
                "created": self.active_created},
            "runtime_result": self.runtime_result}
        value["image_cleanup_plan"] = getattr(self, "image_plan", None)
        require(self.journal_index < 512, "journal_bound")
        path = self.private / f"state-{self.journal_index:03d}.json"
        self.journal_index += 1
        self.file(path, (json.dumps(value, sort_keys=True) + "\n").encode())

    def check(self):
        require(time.monotonic() < self.deadline, "cloud_phase_deadline")
        if self.phase is not None:
            self.phase.check()

    def command(self, argv, **kwargs):
        """Fixed Docker/Git argv, private bounded output, cancellable owned child."""
        cleanup = self.owner.cleanup_mode
        if not cleanup:
            self.check()
        else:
            require(time.monotonic() + 4 < self.deadline, "cleanup_deadline")
        docker = argv[0] == "docker"
        if docker:
            argv = ["docker", "--config", str(self.docker_config), "--host", "unix:///var/run/docker.sock",
                    *argv[3:]] if argv[1:3] == ["--host", "unix:///var/run/docker.sock"] else [
                        "docker", "--config", str(self.docker_config), "--host", "unix:///var/run/docker.sock", *argv[1:]]
        require(argv[0] in {"docker", "git"}, "command_scope_rejected")
        if cleanup:
            tail = argv[5:]
            operations = {"image": {"ls", "inspect", "rm"}, "container": {"ls", "inspect"},
                          "network": {"ls", "inspect", "rm"}, "volume": {"ls"}}
            require(docker and (tail[:1] == ["rm"] or (len(tail) >= 2 and tail[1] in operations.get(tail[0], set()))),
                    "cleanup_command_scope_rejected")
        env = self.owners.clean_env() | {"COSTFLOW_AUTH_RUN_ID": self.run_id}
        if docker and "build" in argv:
            env["DOCKER_BUILDKIT"] = "0"  # Classic builder honors the explicit memory/CPU flags.
        def limits():
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            file_limit = 64 * MIB if argv[0] == "git" else (2 * MIB if docker and argv[5:6] == ["cp"] else 64 * 1024)
            resource.setrlimit(resource.RLIMIT_FSIZE, (file_limit, file_limit))
            signal.pthread_sigmask(signal.SIG_SETMASK, set())
        finish = min(self.deadline - 4, time.monotonic() + kwargs.get("timeout", 30))
        self.owner.deadline = self.deadline
        operation = argv[5] if docker else "archive"
        operation = operation if operation in {"info", "pull", "build", "cp", "create", "start", "wait", "rm", "exec",
            "image", "container", "network", "volume", "archive", "top"} else "operation"
        slot = "cleanup_command_failure" if cleanup else "acquisition_command_failure"
        metadata = {"operation": ("docker_" if docker else "git_") + operation,
            "output_limit_bytes": 64 * MIB if argv[0] == "git" else 64 * 1024}
        with tempfile.TemporaryFile() as capture:
            with self.owners.deferred_signals():
                try:
                    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=capture, stderr=capture,
                        env=env, start_new_session=True, preexec_fn=limits)
                except OSError as error:
                    self.observations[slot] = dict(metadata, errno=error.errno)
                    raise
                self.owner.processes.append((proc, None))
                self.active = proc
                self.active_created = None
            try:
                try:
                    created = self.owners.psutil.Process(proc.pid).create_time()
                except self.owners.psutil.NoSuchProcess:
                    created = None
                self.owner.processes[-1] = (proc, created)
                self.active_created = created
                self.journal()
                while proc.poll() is None:
                    require(time.monotonic() < finish, "cleanup_command_timeout" if cleanup else "acquisition_command_timeout")
                    if not cleanup:
                        self.check()
                    time.sleep(0.1)
                capture.seek(0)
                raw = capture.read(64 * MIB + 1 if argv[0] == "git" else 64 * 1024 + 1)
                if proc.returncode or len(raw) >= metadata["output_limit_bytes"]:
                    self.observations[slot] = dict(metadata, returncode=proc.returncode, captured_bytes=len(raw))
                require(len(raw) < (64 * MIB if argv[0] == "git" else 64 * 1024), "acquisition_output_bound")
                output = raw if argv[0] == "git" else raw.decode("utf-8", errors="replace")
                error = "" if proc.returncode == 0 else output
                if docker and proc.returncode and isinstance(output, str):
                    error = output.removeprefix("[]\n").strip()
                result = subprocess.CompletedProcess(argv, proc.returncode, output, error)
                result.costflow_combined_output = True  # One capture, not two copies of the failed output.
                return result
            finally:
                self.owner.stop_native(proc, self.active_created)
                self.active = None

    def docker(self, *args, seconds=30, absent=False):
        result = self.command(["docker", *args], timeout=seconds)
        if result.returncode:
            expected = {"Error: No such object: " + args[-1], "Error: No such container: " + args[-1],
                        "Error response from daemon: No such image: " + args[-1],
                        "Error response from daemon: No such container: " + args[-1]}
            if absent and result.stderr in expected:
                return None
            raise Blocked("docker_" + args[0] + "_failed")
        return result.stdout.strip()

    def inspect(self, kind, identity, absent=False):
        text = self.docker(kind, "inspect", identity, absent=absent)
        if text is None:
            return None
        rows = json.loads(text)
        require(len(rows) == 1, "inspect_shape")
        return rows[0]

    def inventory(self):
        return {"containers": sorted(self.docker("container", "ls", "-aq", "--no-trunc").splitlines()),
            "volumes": sorted(self.docker("volume", "ls", "-q").splitlines()),
            "images": sorted(set(self.docker("image", "ls", "-aq", "--no-trunc").splitlines())),
            "networks": sorted(self.docker("network", "ls", "--format", "{{.ID}} {{.Name}}").splitlines())}

    def pull(self, reference, identity):
        before = self.inspect("image", reference, absent=True)
        if before is not None:
            require(before["Id"] == identity, "cached_image_identity_changed")
            return
        require(identity not in self.baseline_images, "existing_image_alias_would_change")
        entry = {"reference": reference, "image_id": identity, "completed": False}
        self.pulls.append(entry)
        self.journal()
        self.docker("pull", "--quiet", "--platform", "linux/amd64", reference, seconds=180)
        info = self.inspect("image", reference)
        require(info["Id"] == identity and (info["Os"], info["Architecture"]) == ("linux", "amd64"),
                "pulled_image_identity_changed")
        entry["completed"] = True
        self.journal()

    def helper(self, name, image, argv, *, start=False):
        require(self.inspect("container", name, absent=True) is None, "helper_collision")
        self.owner.containers.append((name, image))
        self.journal()  # Register before create can ambiguously succeed.
        cid = self.docker("create", "--pull=never", "--name", name, "--label", self.owners.LABEL + "=" + self.run_id,
            "--label", LABEL + "=" + self.run_id, "--network", "none", "--read-only", "--user", "1000:1000",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--memory", "128m", "--memory-swap", "128m",
            "--cpus", "0.25", "--pids-limit", "32", "--restart", "no", "--log-driver", "none",
            "--entrypoint", argv[0], image, *argv[1:])
        require(re.fullmatch(r"[0-9a-f]{64}", cid), "helper_identity")
        if start:
            return cid, self.docker("start", "--attach", cid, seconds=35)
        return cid, None

    def remove_helper(self, name, image, cid):
        info = self.inspect("container", cid)
        require(info["Image"] == image and info["Config"]["Labels"].get(self.owners.LABEL) == self.run_id,
                "helper_owner_changed")
        self.docker("rm", "--force", "--volumes", cid)
        require(self.inspect("container", name, absent=True) is None, "helper_remains")
        self.owner.containers.remove((name, image))
        self.journal()

    def helpers(self):
        image = self.rt.TEN_VENDOR_IDS["auth"]
        name = "cf-ten-copy-" + self.run_id
        cid, _ = self.helper(name, image, ["/bin/true"])
        descriptors = {}
        for leaf, source in (("busybox", "/bin/busybox"), ("ld-musl-x86_64.so.1", "/lib/ld-musl-x86_64.so.1")):
            path = self.owner.private / leaf
            self.owner.files.append(path)  # Literal copy destination registered before Docker cp.
            self.journal()
            self.docker("cp", cid + ":" + source, str(path))
            path.chmod(0o600)
            raw = path.read_bytes()
            require(0 < len(raw) <= 2 * MIB and digest(raw) == self.rt.TEN_HELPERS[leaf], "helper_bytes_changed")
            descriptors[leaf] = {"path": str(path), "sha256": digest(raw), "bytes": len(raw)}
        self.remove_helper(name, image, cid)
        return descriptors

    def context(self, directory, paths):
        result = self.command(["git", "-C", str(self.source), "archive", "--format=tar", "HEAD", *paths], timeout=20)
        require(result.returncode == 0, "source_archive_failed")
        archive = self.file(self.private / (directory + ".tar"), result.stdout)
        target = self.mkdir(self.private / directory)
        with tarfile.open(archive) as tar:
            for member in tar:
                relative = Path(member.name)
                require(not relative.is_absolute() and ".." not in relative.parts and not member.issym()
                        and not member.islnk() and (member.isdir() or member.isfile()), "tracked_context_path_rejected")
                path = target / relative
                missing = [p for p in (path.parent, *path.parent.parents) if p != target and target in p.parents and not p.exists()]
                for parent in reversed(missing):
                    self.mkdir(parent)
                if member.isdir():
                    if not path.exists():
                        self.mkdir(path)
                    path.chmod(0o755)  # Shipping nonroot processes must traverse COPY output.
                else:
                    require(member.size <= 64 * MIB, "context_file_bound")
                    self.file(path, tar.extractfile(member).read())
                    path.chmod(0o755 if member.mode & 0o111 else 0o644)
        require(sum(p.stat().st_size for p in self.files if p.exists()) <= 128 * MIB, "context_total_bound")
        return target

    def build(self, service, base, archive_hash):
        self.stage = "build_" + service
        paths = ["business_api", "costflow"] if service == "business_api" else [service]
        raw = (self.source / service / "Dockerfile").read_text()
        base_lock, base_manifest = None, None
        if (self.source / service / "build-lock.json").exists() or re.search(r"(?m)^FROM python:[^\s]+@sha256:", raw):
            try:
                identity = service_inputs.verified_inputs(self.source / service)
                require(base == identity["immutable_ref"], "reviewed_base_manifest_binding_required")
                base_lock = json.loads((self.source / service / "build-lock.json").read_bytes())
                base_manifest = (self.source / service / "base-image.manifest.json").read_bytes()
            except (OSError, ValueError, KeyError, TypeError, StopIteration) as error:
                raise Blocked("reviewed_base_manifest_required") from error
        adapted = recipe(raw, base, self.run_id, base_lock=base_lock, base_manifest=base_manifest).encode()
        context = self.context(service, paths)
        cwd = context if service == "business_api" else context / service
        dockerfile = self.file(context / "Dockerfile.bound", adapted)
        tag = "costflow-ten-" + self.run_id + "-" + service + ":synthetic"
        require(self.inspect("image", tag, absent=True) is None, "build_tag_collision")
        self.docker("build", "--quiet", "--no-cache", "--rm", "--force-rm", "--pull=false", "--platform", "linux/amd64",
            "--memory", "1024m", "--memory-swap", "1024m", "--cpu-period", "100000", "--cpu-quota", "100000",
            "--build-arg", "COSTFLOW_SOURCE_COMMIT=" + self.review["CF_SOURCE_SHA"],
            "--build-arg", "COSTFLOW_SOURCE_TREE=" + self.review["CF_SOURCE_TREE"],
            "--build-arg", "COSTFLOW_SOURCE_ARCHIVE_SHA256=" + archive_hash,
            "--file", str(dockerfile), "--tag", tag, str(cwd), seconds=180)
        info = self.inspect("image", tag)
        require(info["Config"]["Labels"].get(LABEL) == self.run_id and info["Size"] <= 512 * MIB, "built_image_bound")
        helper_name = "cf-ten-inventory-" + self.run_id + "-" + service
        code = "import importlib.metadata as m,json;print(json.dumps(sorted((d.metadata['Name'],d.version) for d in m.distributions())))"
        cid, inventory = self.helper(helper_name, info["Id"], ["/usr/bin/timeout", "-s", "TERM", "-k", "2", "30",
                                                                "python", "-I", "-B", "-c", code], start=True)
        state = self.inspect("container", cid)["State"]
        require(state["Running"] is False and state["ExitCode"] == 0 and state["OOMKilled"] is False,
                "dependency_inventory_failed")
        dependencies = json.loads(inventory)
        require(type(dependencies) is list and dependencies and len(dependencies) < 512
                and all(type(row) is list and len(row) == 2 and all(type(v) is str and len(v) < 128 for v in row)
                        for row in dependencies), "dependency_inventory_shape")
        self.remove_helper(helper_name, info["Id"], cid)
        metadata = {"source_commit": self.review["CF_SOURCE_SHA"], "source_tree": self.review["CF_SOURCE_TREE"],
            "source_archive_sha256": archive_hash, "build_recipe_sha256": digest(adapted),
            "dependency_inventory_sha256": self.rt.smoke.digest(dependencies)}
        label_recipe = f"FROM {info['Id']}\n" + "".join(
            f'LABEL com.costflow.synthetic.{key.replace("_", "-")}="{value}"\n' for key, value in metadata.items())
        final_recipe = self.file(context / "Dockerfile.identity", label_recipe.encode())
        self.docker("build", "--quiet", "--rm", "--force-rm", "--pull=false", "--file", str(final_recipe),
                    "--memory", "1024m", "--memory-swap", "1024m", "--cpu-period", "100000", "--cpu-quota", "100000",
                    "--tag", tag, str(context), seconds=30)
        final = self.inspect("image", tag)
        require(final["Config"]["Labels"].get(LABEL) == self.run_id, "final_image_owner_changed")
        return {"id": final["Id"], "platform": "linux/amd64", "cache_readback": True,
            "declared_volumes": sorted((final["Config"].get("Volumes") or {}).keys()), "size_bytes": final["Size"], **metadata}

    def cost(self):
        left = self.deadline - time.monotonic()
        return {"observed_at": datetime.now(UTC).isoformat(), "owner_evidence_sha256": self.review["CF_ZERO_SPEND_EVIDENCE_SHA256"],
            "repository_visibility": "private", "existing_authorized_job": True, "standard_runner": True,
            "github_run_id": os.environ["GITHUB_RUN_ID"], "github_job": "postgres-linux", "max_incremental_usd": 0,
            "included_minutes_remaining": min(int(self.review["CF_INCLUDED_MINUTES"]), math.floor(left / 60)),
            "job_seconds_remaining": int(left) - 90}

    def python_bases(self, metadata):
        """Use candidate OCI/config bindings; retain historical floating recipes."""
        bases = {}
        for service in ("business_api", "admin_service", "ai_gateway"):
            raw = (self.source / service / "Dockerfile").read_text()
            if (self.source / service / "build-lock.json").exists() or re.search(r"(?m)^FROM python:[^\s]+@sha256:", raw):
                try:
                    bases[service] = service_inputs.verified_inputs(self.source / service)
                except (OSError, ValueError, KeyError, TypeError, StopIteration) as error:
                    raise Blocked("reviewed_base_identity_required") from error
            else:
                bases[service] = metadata["python_base_images"][0 if service == "business_api" else 1]
        return bases

    def execute(self):
        # Resolve all candidate identities before any acquisition side effects.
        metadata = json.loads((self.source / "docs/rehearsal/ten-service-runner-admission-20261005/image-metadata.json").read_text())
        bases = self.python_bases(metadata)
        info = json.loads(self.docker("info", "--format", "{{json .}}"))
        root_free = shutil.disk_usage("/").free
        remaining = math.floor(self.deadline - time.monotonic())
        self.observations["entry"] = {"storage_driver": info["Driver"],
            "snapshotter_type": dict(info.get("DriverStatus", [])).get("driver-type"),
            "root_available_bytes": root_free, "root_required_bytes": 20 * GIB,
            "root_deficit_bytes": max(0, 20 * GIB - root_free),
            "seconds_remaining": remaining, "seconds_required": 1170}
        require(info["Driver"] == "overlay2" or (info["Driver"] == "overlayfs" and
                dict(info.get("DriverStatus", [])).get("driver-type") == "io.containerd.snapshotter.v1"), "cow_driver_required")
        require(root_free >= 13 * GIB, "initial_root_disk_insufficient")
        require(root_free >= 20 * GIB, "complete_chain_root_disk_insufficient")
        require(remaining >= 1170, "initial_time_budget_insufficient")
        memory = self.recovery.memory_headroom()["effective_available_bytes"]
        self.observations["entry"].update(available_memory_bytes=memory, required_memory_bytes=4544 * MIB)
        require(memory >= 4544 * MIB, "initial_memory_insufficient")
        cpu = self.rt.ten_service_cpu_headroom(docker_cpu_count=info["NCPU"])
        required_cpu = sum(n for _, n in self.rt.TEN_LIMITS.values())
        self.observations["entry"].update(cpu_hierarchy=cpu, cpu_millicores=cpu["effective_millicores"],
            required_cpu_millicores=required_cpu)
        require(cpu["hierarchy_complete"], "initial_cpu_hierarchy_unverified")
        require(cpu["effective_millicores"] >= required_cpu, "initial_cpu_insufficient")
        self.baseline = self.inventory()
        self.baseline_images = set(self.baseline["images"])
        self.journal()
        self.stage = "exact_pg_acquisition"
        self.substage = "postgres_pull_and_identity"
        self.phase = Samples(self.recovery, peak=5 * GIB).begin()
        self.pull(self.rt.TEN_PG_REF, self.rt.TEN_PG_ID)
        self.phase.end()
        self.observations["pg_acquisition"] = self.sample_metadata(self.phase.values)
        self.substage = "postgres_observation_and_plan"
        initial = self.rt.ten_service_observation(expected_commit=self.review["CF_SOURCE_SHA"], expected_tree=self.review["CF_SOURCE_TREE"])
        acquired = {"schema": "costflow.ten-service.admission.v1", "phase": "acquisition", "observation": initial,
            "cost": self.cost(), "run_id": self.run_id, "target_root": "/srv/costflow-staging/costflow-staging-gh-" + self.run_id}
        acquisition_plan = self.rt.ten_service_plan(acquired, expected_commit=self.review["CF_SOURCE_SHA"],
                                                    expected_tree=self.review["CF_SOURCE_TREE"])
        self.stage = "serial_images"
        self.deadline = min(self.deadline, time.monotonic() + 210)
        self.phase = Samples(self.recovery, peak=5 * GIB)
        self.phase.started = datetime.fromisoformat(initial["observed_at"])
        self.phase.root_baseline = initial["root_available_bytes"]
        self.phase.begin()
        for vendor in metadata["images"]:
            if vendor["service"] != "db":
                self.substage = "external_image_" + vendor["service"] if vendor["service"] in self.rt.TEN_VENDOR_IDS else "external_image"
                self.pull(vendor["frozen_ref"], "sha256:" + vendor["config_sha256"])
        for base in {row["immutable_ref"]: row for row in bases.values()}.values():
            self.substage = "python_base_pull_and_identity"
            self.pull(base["immutable_ref"], base["image_id"])
        self.substage = "copy_helper_bytes"
        helpers = self.helpers()
        self.substage = "source_archive"
        archive = self.command(["git", "-C", str(self.source), "archive", "--format=tar", "HEAD"], timeout=20)
        require(archive.returncode == 0, "source_archive_failed")
        archive_path = self.file(self.private / "source.tar", archive.stdout)
        images = {name: {"id": identity, "platform": "linux/amd64", "cache_readback": True,
            "declared_volumes": []} for name, identity in self.rt.TEN_VENDOR_IDS.items()}
        for service in ("business_api", "admin_service", "ai_gateway"):
            self.substage = "build_" + service
            images[service] = self.build(service, bases[service]["immutable_ref"],
                                         digest(archive_path.read_bytes()))
        for service in ("projection_job_executor", "diagnostics_retention"):
            images[service] = dict(images["business_api"])
        self.substage = "runtime_observation_and_plan"
        observed = self.rt.ten_service_observation(expected_commit=self.review["CF_SOURCE_SHA"], expected_tree=self.review["CF_SOURCE_TREE"])
        self.phase.end()
        self.observations["serial_acquisition"] = self.sample_metadata(self.phase.values)
        acquisition = {"admission": acquired, "plan_sha256": self.rt.smoke.digest(acquisition_plan),
                       "readback_sha256": self.rt.smoke.digest(images), "resource_samples": self.phase.values}
        # The runtime executor repeats the claimed deadline behavior using these exact copied bytes.
        argv = dict(self.rt.TEN_COMMANDS)
        argv["diagnostics_retention"] = ["python", "-m", "business_api.diagnostics_retention_scheduler",
            "--apply", "--loop", "--target", "staging"]
        self.deadline = float(os.environ["CF_TEN_ABSOLUTE_DEADLINE"])
        admission = dict(acquired, phase="runtime", observation=observed, cost=self.cost(), images=images,
            shipping_argv=argv, acquisition=acquisition, lifetime_proof={"wrapper_sha256": self.rt.smoke.digest(self.rt.TEN_HELPERS),
                "pid1_is_supervising_parent": True, "ordinary_child_term_exit": 143, "ignoring_child_kill_exit": 137,
                "detached_probe_absence_verified": True})
        self.stage = "current_ten_service_runtime"
        self.substage = "frozen_executor"
        self.phase = None
        self.journal()
        self.runtime_result = self.rt.ten_service_execute({"admission": admission, "deadline_helpers": helpers},
            self.private / "runtime", expected_commit=self.review["CF_SOURCE_SHA"], expected_tree=self.review["CF_SOURCE_TREE"])
        self.journal()
        require(self.runtime_result["status"] == "passed" and self.runtime_result.get("ten_service_qualified") is True,
                "ten_service_runtime_failed")

    @staticmethod
    def sample_metadata(samples):
        def minimum(key):
            values = [s[key] for s in samples if type(s[key]) is int]
            return min(values) if values else None
        gaps = [b["elapsed_seconds"] - a["elapsed_seconds"] for a, b in zip(samples, samples[1:], strict=False)]
        return {"count": len(samples), "elapsed_seconds": samples[-1]["elapsed_seconds"] if samples else 0,
            "minimum_root_available_bytes": minimum("root_available_bytes"),
            "minimum_available_memory_bytes": minimum("available_memory_bytes"),
            "maximum_sample_gap_seconds": max(gaps, default=0),
            "sample_clock_order_valid": all(s["elapsed_seconds"] >= 0 for s in samples) and all(g >= 0 for g in gaps),
            "sample_readbacks_complete": bool(samples) and all(type(s[k]) is int for s in samples for k in
                ("root_available_bytes", "available_memory_bytes"))}

    def runtime_metadata(self):
        path = self.private / "runtime/receipt.json"
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 512 * 1024:
            return None
        record = json.loads(path.read_bytes())
        value = {"status": record["status"], "receipt_sha256": digest(path.read_bytes()),
                 "elapsed_seconds": record.get("elapsed_seconds"), "cleanup_complete": record["cleanup"]["complete"]}
        value.update(runtime_evidence_diagnostics(self.source, record))
        acceptance = record.get("acceptance")
        if acceptance is not None:
            keys = ("postgres_version_num", "auth_migrations", "pooler_tenants", "pooler_metadata_tables",
                    "migration_ledger_rows", "session_column_type", "ai_table_count", "ai_provider_secret_rows",
                    "health_statuses", "native_health_exit_codes", "admin_boundary", "admin_workflow", "ai_workers",
                    "auth_session_cases", "session_sql_readbacks", "session_rows", "session_revoked", "tls_versions",
                    "session_scope", "seed_session_rows", "seed_sessions_unchanged", "session_acl_verified",
                    "total_session_rows", "operator_users", "verified_totp_factors",
                    "project_sql_total", "project_provider_total", "protected_before_sha256", "protected_after_sha256",
                    "retention")
            readback = acceptance["readback"]
            value["oracles"] = {key: readback[key] for key in keys if key in readback}
            value["oracles"]["bootstrap_job_count"] = len(readback.get("bootstrap_jobs", []))
            value["oracles"]["expected_import_job_count"] = len(readback.get("expected_import_job_ids", []))
            value["snapshots"] = [{"elapsed_seconds": snap["elapsed_seconds"],
                "services": {name: {"id": info["Id"], "image": info["Image"], "started_at": info["State"]["StartedAt"],
                    "running": info["State"]["Running"], "oom_killed": info["State"]["OOMKilled"],
                    "restart_count": info["RestartCount"], "memory_bytes": info["HostConfig"]["Memory"],
                    "nano_cpus": info["HostConfig"]["NanoCpus"], "user": info["Config"]["User"]}
                    for name, info in snap["containers"].items()}} for snap in acceptance["snapshots"]]
            value["proof_sha256"] = {name: binding["record_sha256"] for name, binding in acceptance["proofs"].items()}
        samples = record.get("resource_samples") or []
        if samples:
            value["resource_sampling"] = self.sample_metadata(samples)
        return value

    def image_metadata(self, identity, *, absent=False):
        # Read only identity/ancestry/reference/owner metadata, never image Env.
        template = ('{"Id":{{json .Id}},"Parent":{{json .Parent}},"RepoTags":{{json .RepoTags}},'
            '"RepoDigests":{{json .RepoDigests}},"Config":{"Labels":{"' + LABEL + '":'
            '{{with .Config.Labels}}{{json (index . "' + LABEL + '")}}{{else}}null{{end}}}}}')
        raw = self.docker("image", "inspect", "--format", template, identity, absent=absent)
        if raw is None:
            return None
        row = json.loads(raw)
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", row["Id"]), "image_identity_unverified")
        require(not identity.startswith("sha256:") or row["Id"] == identity, "image_identity_changed")
        return row

    def cleanup_images(self):
        ids = set(self.docker("image", "ls", "-aq", "--no-trunc").splitlines())
        require(len(ids) <= 256, "image_inventory_bound")
        images = {i: self.image_metadata(i) for i in ids}
        containers = self.docker("container", "ls", "-aq", "--no-trunc").splitlines()
        require(len(containers) <= 32, "cleanup_container_inventory_bound")
        container_images = {self.docker("container", "inspect", "--format", "{{.Image}}", i) for i in containers}
        require(all(re.fullmatch(r"sha256:[0-9a-f]{64}", i) for i in container_images), "container_image_unverified")
        for entry in self.pulls:
            row = self.image_metadata(entry["reference"], absent=True)
            require(row is None or row["Id"] == entry["image_id"], "pull_owner_changed")
        plan = image_cleanup_plan(images, self.baseline_images, self.pulls, self.run_id, container_images)
        self.image_plan = {"order": plan["order"], "protected": plan["protected"],
            "parents": {i: row.get("Parent") for i, row in images.items()},
            "literal_refs": {i: sorted(refs) for i, refs in plan["allowed_refs"].items()}}
        self.journal()
        removed, errors = [], []
        for identity in plan["order"]:
            require(self.image_metadata(identity) == images[identity], "image_owner_or_reference_changed")
            # No force: a concurrent foreign container/child/reference must block deletion.
            self.docker("image", "rm", "--no-prune", identity, seconds=30)
            require(self.image_metadata(identity, absent=True) is None, "owned_image_remains")
            removed.append(identity)
        if plan["protected"]:
            errors.append("owned_images_shared_reference")
        for entry in self.pulls:
            if not entry["completed"]:
                errors.append("partial_pull_cleanup_unverifiable")
            if entry["image_id"] not in plan["protected"]:
                require(self.image_metadata(entry["reference"], absent=True) is None
                        and self.image_metadata(entry["image_id"], absent=True) is None, "pulled_image_remains")
        require(all(self.image_metadata(i, absent=True) is not None for i in self.baseline_images), "baseline_image_missing")
        return {"errors": errors, "removed_count": len(removed), "protected_shared_count": len(plan["protected"]),
            "baseline_preserved_count": len(self.baseline_images),
            "plan_sha256": digest(json.dumps(self.image_plan, sort_keys=True).encode())}

    def cleanup(self, *, core_owner=None):
        self.owner.cleanup_mode = True
        self.deadline = min(float(os.environ["CF_TEN_ABSOLUTE_DEADLINE"]), time.monotonic() + 90)
        self.owner.deadline = self.deadline
        errors, image_result, core_result, diagnostics = [], None, None, []
        def note(error, phase):
            callback = getattr(self.rt, "_ten_failure", None)
            if callable(callback) and len(diagnostics) < 16:
                try:
                    diagnostics.append(callback(error, phase))
                except BaseException:
                    diagnostics.append({"stage": phase, "exception_type": type(error).__name__
                        if type(error).__name__ in PUBLIC_EXCEPTION_TYPES else "exception_unavailable",
                        "reason": "runtime_diagnostic_unavailable"})
        monitor = Samples(self.recovery, peak=GIB, continue_after_fault=True)
        self.cleanup_monitor = monitor
        try:
            monitor.begin()  # Sampling survives faults; only bounded release/readback is permitted.
            if self.phase is not None:
                self.phase.stop.set()
                if self.phase.thread.is_alive():
                    self.phase.thread.join(timeout=2)
                if self.phase.errors or self.phase.thread.is_alive():
                    errors.append("previous_phase_resource_guard_failed")
            if core_owner is not None:
                core_owner.cleanup_mode, core_owner.deadline, core_owner.runner = True, self.deadline, self.command
                try:
                    core_result = core_owner.cleanup()
                except Exception as error:
                    note(error, "core_cleanup")
                    core_result = {"complete": False, "errors": ["runtime_retained_cleanup_unverified"]}
                errors.extend(core_result["errors"])
            try:
                self.owner.files = [path for path in self.owner.files if path.exists() or path.is_symlink()]
                result = self.owner.cleanup()
                errors.extend(result["errors"])
                diagnostics.extend(result.get("failure_diagnostics", [])[:max(0, 16 - len(diagnostics))])
            except Exception as error:
                note(error, "helper_cleanup")
                errors.append("retained_helper_cleanup_unverified")
            try:
                if self.baseline is None:
                    require(not self.pulls, "cleanup_baseline_missing")
                    image_result = {"errors": [], "removed_count": 0, "protected_shared_count": 0,
                        "baseline_preserved_count": None, "scope": "no image mutation admitted"}
                else:
                    image_result = self.cleanup_images()
                errors.extend(image_result["errors"])
            except Exception as error:
                note(error, "image_cleanup")
                errors.append(str(error) if isinstance(error, Blocked) else "owned_image_cleanup_unverified")
            # Only literal tracked files/dirs; private journals remain outside the public artifact.
            for path in reversed(self.files):
                require(time.monotonic() < self.deadline, "cleanup_deadline")
                if path.parent == self.private and re.fullmatch(r"state-[0-9]{3}\.json", path.name):
                    continue
                try:
                    path.unlink()
                except OSError:
                    errors.append("context_file_cleanup_unverified")
            for path in reversed(self.dirs):
                require(time.monotonic() < self.deadline, "cleanup_deadline")
                if path in {self.owner.private, self.docker_config}:
                    continue
                try:
                    path.rmdir()
                except OSError:
                    errors.append("context_directory_cleanup_unverified")
            restored = (self.inventory() == self.baseline) if self.baseline is not None else not self.pulls
            if not restored:
                errors.append("baseline_inventory_changed")
            self.docker_config.rmdir()
        except BaseException as error:
            note(error, "outer_cleanup")
            errors.append(str(error) if isinstance(error, Blocked) else "cleanup_controller_failed")
        finally:
            try:
                monitor.end()
            except Exception as error:
                note(error, "cleanup_monitor")
                errors.append("cleanup_resource_guard_failed")
            errors.extend("cleanup_" + code for code in monitor.errors)
            if monitor.thread.is_alive():
                errors.append("cleanup_sampler_not_reaped")
        resources = self.sample_metadata(monitor.values)
        if resources["maximum_sample_gap_seconds"] > 2.1 or not resources["sample_readbacks_complete"] or not resources["sample_clock_order_valid"]:
            errors.append("cleanup_resource_coverage_unverified")
        if time.monotonic() > self.deadline:
            errors.append("cleanup_deadline")
        return {"complete": not errors, "status": "cleanup_incomplete" if errors else "complete",
            "errors": sorted(set(errors)), "resource_sampling": resources, "images": image_result,
            "runtime_cleanup": core_result, "ephemeral_vm_teardown_observed": False,
            "failure_diagnostics": diagnostics}


def run(source, private, public, review):
    verify_source(source, review["CF_SOURCE_SHA"], review["CF_SOURCE_TREE"])
    require(sys.version.split()[0] == "3.13.7", "native_python_3137_required")
    rt, recovery, owners = load_runtime(source)
    owner = Acquisition(rt, recovery, owners, source, private, float(os.environ["CF_TEN_ABSOLUTE_DEADLINE"]), review)
    report = {"schema": "costflow.ten_cloud_public.v1", "status": "failed", "run_id": owner.run_id,
        "github_run_id": os.environ["GITHUB_RUN_ID"], "source_commit": review["CF_SOURCE_SHA"],
        "source_tree": review["CF_SOURCE_TREE"], "construction_commit": review["CF_CONSTRUCTION_SHA"],
        "native_ten_service_qualified": False, "production_recovery_qualified": False, "production_calls": 0,
        "max_incremental_usd": 0, "public_limit_bytes": PUBLIC_LIMIT, "artifact_retention_days": 1}
    def interrupted(signum, frame):
        raise Blocked("controller_interrupted")
    previous = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        owner.execute()
    except BaseException as error:
        if type(getattr(error, "costflow_ten_evidence", None)) is dict:
            report["runtime_evidence"] = runtime_evidence_diagnostics(source, error.costflow_ten_evidence)
        elif type(getattr(error, "costflow_ten_diagnostic", None)) is dict:
            report["runtime_evidence"] = {"failure_diagnostic": runtime_failure_metadata(source, error.costflow_ten_diagnostic)}
        report["failure"] = public_code(str(error), "cloud_contract_failure_unavailable") if isinstance(error, Blocked) else (
            source_reason_code(source, str(error), "cloud_contract_failure_unavailable")
            if isinstance(error, (rt.smoke.SmokeFailure, owners.contract.RehearsalBlocked)) else
            "cloud_permission_denied" if isinstance(error, PermissionError) else
            "cloud_literal_missing" if isinstance(error, FileNotFoundError) else
            "cloud_timeout" if isinstance(error, TimeoutError) else
            "cloud_io_failed" if isinstance(error, OSError) else "cloud_execution_failed")
        report["failed_stage"] = owner.stage
        report["failed_substage"] = public_code(getattr(owner, "substage", None), "controller_operation")
        report["exception_type"] = type(error).__name__
        report["errno"] = error.errno if isinstance(error, OSError) else None
    finally:
        with owners.deferred_signals():
            try:
                try:
                    report["cleanup"] = owner.cleanup()
                except BaseException as cleanup_error:
                    report["cleanup"] = {"complete": False, "status": "cleanup_incomplete",
                        "errors": ["cleanup_controller_failed"]}
                    report.setdefault("runtime_evidence", {})["outer_cleanup_diagnostic"] = rt._ten_failure(cleanup_error, "outer_cleanup")
                report["runtime"] = owner.runtime_result
                report["capacity_observations"] = getattr(owner, "observations", {})
                if getattr(owner, "phase", None) is not None:
                    report["capacity_observations"]["serial_acquisition" if owner.stage == "serial_images" else "pg_acquisition"] = owner.sample_metadata(owner.phase.values)
                try:
                    runtime_evidence = owner.runtime_metadata()
                    if runtime_evidence is not None:
                        report.setdefault("runtime_evidence", {}).update(runtime_evidence)
                except Exception as metadata_error:
                    report.setdefault("runtime_evidence", {})["metadata_diagnostic"] = rt._ten_failure(metadata_error, "runtime_metadata")
                    report.setdefault("failure", "runtime_evidence_readback_failed")
                    report.setdefault("failed_stage", "runtime_metadata")
                if signal.sigpending() & {signal.SIGINT, signal.SIGTERM, signal.SIGALRM}:
                    report["failure"] = "controller_interrupted"
                passed = ("failure" not in report and owner.runtime_result is not None and owner.runtime_result["status"] == "passed"
                          and owner.runtime_result.get("ten_service_qualified") is True and report["cleanup"]["complete"])
                report["status"] = "passed" if passed else "failed"
                if not passed and "failure" not in report:
                    report.update(failure="owned_cleanup_incomplete", failed_stage="owned_cleanup")
                report["native_ten_service_qualified"] = passed
                public_receipt(public / "summary.json", report)
                passed = report["status"] == "passed" and report["native_ten_service_qualified"] is True
            finally:
                for sig, handler in previous.items():
                    signal.signal(sig, handler)
    return 0 if passed else 1


def recover(source, private, public, review):
    """Always-step recovery of literal journals; no rerun, retry pull or prune."""
    summary = public / "summary.json"
    previous_record = {}
    if summary.exists():
        record = json.loads(summary.read_bytes())
        if record.get("cleanup", {}).get("complete") is True:
            public_diagnostic(record)
            return 0  # The executing controller already positively closed its owner.
        previous_record = record
    previous_errors = [*previous_record.get("cleanup", {}).get("errors", []),
                       *previous_record.get("previous_cleanup_errors", [])]
    previous_errors = sorted({code for code in previous_errors[:64]
        if type(code) is str and re.fullmatch(r"[a-z_]{1,80}", code)})
    previous_diagnostics = {key: public_code(previous_record[key]) for key in ("failure", "failed_stage", "failed_substage")
        if key in previous_record}
    previous_diagnostics["capacity_observations"] = {"entry": entry_numbers(previous_record)}
    previous_runtime = previous_record.get("runtime_evidence")
    if type(previous_runtime) is dict:
        previous_diagnostics["runtime_evidence"] = runtime_evidence_diagnostics(source, previous_runtime)
    paths = sorted(private.glob("state-*.json"))
    if not paths:
        public_receipt(summary, {"schema": "costflow.ten_cloud_public.v1", "status": "failed",
            "code": "no_acquisition_journal", "native_ten_service_qualified": False,
            "cleanup": {"complete": False, "status": "cleanup_incomplete", "errors": ["cleanup_journal_missing"],
                "scope": "no Docker mutation admitted before first journal; full owner closure unverified"},
            "previous_cleanup_errors": previous_errors, **previous_diagnostics})
        return 1
    verify_source(source, review["CF_SOURCE_SHA"], review["CF_SOURCE_TREE"])
    rt, recovery, owners = load_runtime(source)
    reference = importlib.import_module("scripts.server_rebuild_reference")
    def read(path):
        require(path.stat().st_size <= 512 * 1024, "private_journal_bound")
        return reference._private_record(path, digest(path.read_bytes()))
    state = read(paths[-1])
    run_id = state["run_id"]
    require(state["schema"] == "costflow.ten_cloud_owned.v1" and state["review"] == review
            and state["github_run_id"] == os.environ["GITHUB_RUN_ID"] and re.fullmatch(r"[0-9a-f]{32}", run_id),
            "recovery_journal_binding_changed")
    class Handle:
        def __init__(self, pid, created, args):
            self.pid, self.created, self.args, self.returncode = pid, created, args, None
        def poll(self):
            return None if owners.psutil.pid_exists(self.pid) else 0
        def terminate(self):
            owners.psutil.Process(self.pid).terminate()
        def kill(self):
            owners.psutil.Process(self.pid).kill()
        def wait(self, timeout):
            try:
                self.returncode = owners.psutil.Process(self.pid).wait(timeout=timeout)
            except owners.psutil.TimeoutExpired:
                raise subprocess.TimeoutExpired(self.args, timeout) from None
            except owners.psutil.NoSuchProcess:
                self.returncode = 0
            return self.returncode
    def restored(snapshot, expected_private, *, core=False):
        private_binding = snapshot["owned_private_directory"]
        require(snapshot["run_id"] == run_id and (private_binding == str(expected_private)
                or (private_binding is None and not expected_private.exists())),
                "recovery_private_binding_changed")
        owner = owners.OwnedStack({})
        owner.run_id, owner.cleanup_mode = run_id, True
        if callable(getattr(rt, "_ten_failure", None)):
            owner.on_cleanup_failure = lambda error: rt._ten_failure(error, "runtime_cleanup" if core else "helper_cleanup")
        owner.deadline = time.monotonic() + 60
        owner.network = snapshot["network"]
        owner.network_pending = snapshot["network_creation_attempted"]
        require(not owner.network_pending or (core and owner.network == "cf-ten-" + run_id), "recovery_network_rejected")
        prefix = "cf-ten-" + run_id + "-" if core else ("cf-ten-copy-" + run_id, "cf-ten-inventory-" + run_id + "-")
        for container in snapshot["containers"]:
            require(container["name"].startswith(prefix) and re.fullmatch(r"sha256:[0-9a-f]{64}", container["image_id"]),
                    "recovery_container_rejected")
            owner.containers.append((container["name"], container["image_id"]))
        owner.private = expected_private if expected_private.exists() else None
        for value in snapshot["owned_private_files"]:
            path = Path(value)
            require(path.parent == expected_private and not path.is_symlink(), "recovery_file_rejected")
            if path.exists():
                owner.files.append(path)
        owner.ports = [(row["service"], row["port"]) for row in snapshot["ports"]]
        for process in snapshot["processes"]:
            if owners.psutil.pid_exists(process["pid"]):
                require(core, "outer_process_requires_active_identity")
                args = [sys.executable, "-I", "-B", "-c", owners.LOOPBACK_RELAY_CHILD]
                owner.processes.append((Handle(process["pid"], process["create_time"], args), process["create_time"]))
        return owner
    core_owner = None
    runtime_journals = sorted((private / "runtime").glob("owned-*.json"))
    if runtime_journals:
        snapshot = read(runtime_journals[-1])
        expected = Path("/srv/costflow-staging/costflow-staging-gh-" + run_id)
        core_owner = restored(snapshot, expected, core=True)
    owner = Acquisition.__new__(Acquisition)
    owner.rt, owner.recovery, owner.owners, owner.source = rt, recovery, owners, source
    owner.private, owner.review, owner.run_id, owner.stage = private, review, run_id, "always_step_recovery"
    owner.substage, owner.observations = "owned_cleanup", previous_diagnostics["capacity_observations"]
    owner.deadline, owner.phase, owner.active = time.monotonic() + 90, None, None
    owner.active_created = None
    owner.baseline, owner.baseline_images, owner.pulls = state["baseline"], set(state["baseline_images"]), state["pulls"]
    owner.files, owner.dirs = [Path(p) for p in state["files"]], [Path(p) for p in state["dirs"]]
    require(all(p.is_relative_to(private) and ".." not in p.parts and p.resolve() == p and not p.is_symlink()
                for p in [*owner.files, *owner.dirs]), "recovery_context_path_rejected")
    # Skip already positively absent literal files/dirs on a partially completed cleanup.
    owner.files = [p for p in owner.files if p.exists()]
    owner.dirs = [p for p in owner.dirs if p.exists()]
    outer = dict(state["owned"], processes=[])
    owner.owner = restored(outer, private / "inputs")
    owner.owner.runner = owner.command
    owner.docker_config = private / "docker-config"
    if not owner.docker_config.exists():
        owner.docker_config.mkdir(mode=0o700)
    active = state["active"]
    if active is not None and owners.psutil.pid_exists(active["pid"]):
        require(type(active["args"]) is list and active["args"][0] in {"docker", "git"}, "recovery_active_args")
        owner.owner.processes.append((Handle(active["pid"], active["created"], active["args"]), active["created"]))
    owner.runtime_result = state["runtime_result"]
    owner.journal_index = int(paths[-1].stem.split("-")[1]) + 1
    owner.image_plan, owner.cleanup_monitor = None, None
    try:
        metadata = owner.runtime_metadata()
        if metadata is not None:
            previous_diagnostics.setdefault("runtime_evidence", {}).update(metadata)
    except Exception as error:
        previous_diagnostics.setdefault("runtime_evidence", {})["metadata_diagnostic"] = rt._ten_failure(error, "runtime_metadata")
    result = owner.cleanup(core_owner=core_owner) if core_owner is not None else owner.cleanup()
    public_receipt(summary, {"schema": "costflow.ten_cloud_public.v1", "status": "failed",
        "code": "always_step_owned_recovery", "native_ten_service_qualified": False,
        "run_id": run_id, "source_commit": review["CF_SOURCE_SHA"], "source_tree": review["CF_SOURCE_TREE"],
        "construction_commit": review["CF_CONSTRUCTION_SHA"], "cleanup": result,
        "previous_cleanup_errors": previous_errors, **previous_diagnostics})
    return 0 if result["complete"] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path)
    parser.add_argument("--private-dir", type=Path, required=True)
    parser.add_argument("--public-dir", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--prepare-capacity", action="store_true")
    parser.add_argument("--capacity-report", action="store_true")
    args = parser.parse_args(argv)
    stage = "controller_entry"
    try:
        review = inputs()
        require(args.private_dir.is_dir() and args.public_dir.is_dir(), "existing_private_directories_required")
        require(args.private_dir.resolve() == args.private_dir.absolute()
                and args.public_dir.resolve() == args.public_dir.absolute(), "private_or_public_symlink_rejected")
        require(args.private_dir.absolute() == Path("/srv/costflow-ten-ci-" + os.environ["GITHUB_RUN_ID"]),
                "hosted_private_root_required")
        require(sum((args.execute, args.recover, args.prepare_capacity, args.capacity_report)) <= 1, "cloud_mode_rejected")
        if args.prepare_capacity:
            stage = "capacity_preparation"
            require(args.source_dir is not None, "source_path_required")
            return prepare_capacity(args.source_dir.absolute(), args.private_dir.absolute(), args.public_dir.absolute(), review)
        if args.capacity_report:
            stage = "capacity_finalization"
            return capacity_evidence(args.private_dir.absolute(), args.public_dir.absolute())
        if args.recover:
            stage = "owned_recovery"
            require(not args.execute and args.source_dir is not None, "recovery_mode_rejected")
            return recover(args.source_dir.absolute(), args.private_dir.absolute(), args.public_dir.absolute(), review)
        if not args.execute:
            public_receipt(args.public_dir / "summary.json", {"schema": "costflow.ten_cloud_public.v1", "status": "blocked",
                "code": "explicit_execute_required", "failed_stage": stage, "native_ten_service_qualified": False})
            return 2
        require(args.source_dir is not None, "source_path_required")
        stage = "runtime_entry"
        return run(args.source_dir.absolute(), args.private_dir.absolute(), args.public_dir.absolute(), review)
    except Exception as error:
        retained = {}
        if stage == "owned_recovery" and args.source_dir is not None:
            previous = args.public_dir / "summary.json"
            try:
                require(not previous.is_symlink() and previous.resolve() == previous.absolute()
                        and previous.stat().st_size <= PUBLIC_LIMIT, "recovery_summary_unverified")
                record = json.loads(previous.read_bytes())
                runtime = record.get("runtime_evidence", {})
                if type(runtime) is dict:
                    retained["runtime_evidence"] = runtime_evidence_diagnostics(args.source_dir.absolute(), runtime)
                retained["previous_failure"] = public_code(record.get("failure"))
            except (OSError, ValueError, TypeError, Blocked):
                pass
            retained.setdefault("runtime_evidence", {})["recovery_diagnostic"] = runtime_failure_metadata(args.source_dir.absolute(), {
                "stage": "owned_recovery", "exception_type": type(error).__name__,
                "reason": str(error) if isinstance(error, Blocked) else "python_exception",
                "errno": getattr(error, "errno", None), "exit_code": getattr(error, "returncode", None)})
        public_receipt(args.public_dir / "summary.json", {"schema": "costflow.ten_cloud_public.v1", "status": "blocked",
            "code": public_code(str(error), "cloud_contract_failure_unavailable") if isinstance(error, Blocked) else (
                "cloud_prerequisite_permission_denied" if isinstance(error, PermissionError) else
                "cloud_prerequisite_literal_missing" if isinstance(error, FileNotFoundError) else
                "cloud_prerequisite_timeout" if isinstance(error, TimeoutError) else
                "cloud_prerequisite_io_failed" if isinstance(error, OSError) else
                "cloud_prerequisite_missing_field" if isinstance(error, KeyError) else
                "cloud_prerequisite_record_invalid" if isinstance(error, ValueError) else "cloud_prerequisite_failed"),
            "failed_stage": stage, "exception_type": type(error).__name__, "errno": error.errno if isinstance(error, OSError) else None,
            "native_ten_service_qualified": False, **retained})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
