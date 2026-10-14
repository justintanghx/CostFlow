#!/usr/bin/env python3
"""Capture frozen expected facts for the application-level restore gate.

The capture connects only through an explicitly supplied authority DSN and
uses one ``REPEATABLE READ READ ONLY`` transaction.  It never writes raw
database identity, row data, account UUIDs, MFA identities, or policy text to
the sanitized evidence artifact.  The expected business-table set is derived
from the frozen baseline plus the complete migration catalog through 042 and
is itself hash-bound into the sanitized evidence.

An optional ``--snapshot-id`` imports that database's exported PostgreSQL
snapshot before the first query.  Its exporter must remain live through import.

``--generate-dump`` creates a new single-database custom dump using this
capture's own live exported snapshot. Explicit time, size and disk-reserve
budgets are required. It does not qualify cluster globals or external files.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlsplit

EXPECTED_MANIFEST_TYPE = "costflow.business_restore_expected.v1"
CAPTURE_EVIDENCE_TYPE = "costflow.business_restore_expected_capture.v1"
EXPECTED_ACTIVE_SOURCE_COUNT = 30_685
_SNAPSHOT_ID_RE = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{8}-[1-9][0-9]{0,9}\Z")
ROOT = Path(__file__).resolve().parents[1]
EXPECTED_MIGRATION_VERSION = "042"
BASELINE_BUSINESS_TABLES = (
    "ai_cost_analysis",
    "business_compute_jobs",
    "business_diagnostics",
    "business_mutations",
    "business_report_snapshots",
    "business_revisions",
    "cell_state",
    "cloud_account_requests",
    "cloud_audit_log",
    "cloud_budget_import_batches",
    "cloud_budget_rows",
    "cloud_contract_ledger",
    "cloud_contract_ledger_lines",
    "cloud_contract_row_overrides",
    "cloud_cost_code_dict",
    "cloud_cost_code_overrides",
    "cloud_cost_snapshots",
    "cloud_custom_cell_values",
    "cloud_custom_columns",
    "cloud_filter_synonyms",
    "cloud_off_process_cost",
    "cloud_permission_rules",
    "cloud_project_budget_tabs",
    "cloud_project_budget_versions",
    "cloud_project_cost_overrides",
    "cloud_project_mapping",
    "cloud_project_master",
    "cloud_project_profile",
    "cloud_report_versions",
    "cloud_rescue_requests",
    "cloud_sessions",
    "cloud_source_batches",
    "cloud_source_rows",
    "cloud_user_column_preferences",
    "cloud_user_project_permissions",
    "cloud_vendor_mapping",
    "cloud_vendor_master",
    "cloud_worker_master",
    "data_source_meta",
    "external_cost_snapshots",
    "source_import_batches",
    "source_transactions",
    "split_rows",
)

_HEX64_RE = re.compile(r"[0-9a-f]{64}")
_HEX40_RE = re.compile(r"[0-9a-f]{40}")
_IDENTIFIER_RE = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_MIGRATION_FILE_RE = re.compile(r"(?P<version>[0-9]{3})_.+[.]sql")
_CREATE_TABLE_RE = re.compile(
    r"\bcreate\s+table\s+(?:if\s+not\s+exists\s+)?"
    r"(?:(?:public)\.)?\"?(?P<table>[a-z_][a-z0-9_]*)\"?",
    re.IGNORECASE,
)
_DROP_TABLE_RE = re.compile(
    r"\bdrop\s+table\s+(?:if\s+exists\s+)?"
    r"(?:(?:public)\.)?\"?(?P<table>[a-z_][a-z0-9_]*)\"?",
    re.IGNORECASE,
)
_RENAME_TABLE_RE = re.compile(
    r'\balter\s+table\s+(?:public\.)?"?(?P<old>[a-z_][a-z0-9_]*)"?'
    r'\s+rename\s+to\s+"?(?P<new>[a-z_][a-z0-9_]*)"?', re.IGNORECASE,
)
_FUNCTION_RE = re.compile(r"[a-z_][a-z0-9_]*(\([^;]*\))?")
_SSH_USER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")
_SSH_HOST_LABEL_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_SQLSTATE_RE = re.compile(r"(?<![A-Z0-9])([0-9A-Z]{5})(?![A-Z0-9])")
_SSH_ADMIN_MODE = "ssh_admin"
_DSN_MODE = "dsn"
_SSH_ADMIN_CONTAINER = "supabase-db"
_SSH_ADMIN_ROLE = "postgres"
_SSH_ADMIN_DATABASE = "postgres"
_FRAME_PREFIX = "__COSTFLOW_CAPTURE"
_SSH_ADMIN_CSV_FIELD_LIMIT = 64 * 1024 * 1024
_SENSITIVE_ENV_NAME_RE = re.compile(
    r"(?:PASSWORD|PASSFILE|SECRET|TOKEN|DSN|PRIVATE_KEY)",
    re.IGNORECASE,
)
_SSH_ADMIN_QUERY_MARKERS = frozenset(
    {
        "costflow:capture_account_uuids",
        "costflow:capture_database_identity",
        "costflow:capture_mfa_identities",
        "costflow:capture_permission_probe",
        "costflow:capture_policies",
        "costflow:capture_role_memberships",
        "costflow:capture_roles",
        "costflow:capture_row_security",
        "costflow:capture_table_inventory",
        "costflow:capture_table_rows",
        "costflow:capture_transaction",
    }
)
_ROLE_FIELDS = (
    "name",
    "can_login",
    "is_superuser",
    "inherits",
    "can_create_role",
    "can_create_database",
    "can_replicate",
    "bypasses_rls",
)
_ROLE_BOOL_FIELDS = _ROLE_FIELDS[1:]
_PERMISSION_PRIVILEGES = {
    "function": frozenset({"EXECUTE"}),
    "schema": frozenset({"CREATE", "USAGE"}),
    "sequence": frozenset({"SELECT", "UPDATE", "USAGE"}),
    "table": frozenset(
        {
            "DELETE",
            "INSERT",
            "REFERENCES",
            "SELECT",
            "TRIGGER",
            "TRUNCATE",
            "UPDATE",
        }
    ),
}
_PRIVILEGE_FUNCTIONS = {
    "function": "has_function_privilege",
    "schema": "has_schema_privilege",
    "sequence": "has_sequence_privilege",
    "table": "has_table_privilege",
}


class CaptureInputError(ValueError):
    """Raised before connecting when an input or immutable spec is unsafe."""


class CaptureRuntimeError(RuntimeError):
    """Raised after connecting without exposing database exception details."""

    def __init__(self, error_code: str, *, exit_code: int = 3) -> None:
        super().__init__(error_code)
        self.error_code = error_code
        self.exit_code = exit_code


def _manifest_contract_sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _canonical_table_manifest_payload(
    *,
    migration_last: str,
    migration_catalog_sha256: str,
    business_tables: Sequence[str],
) -> dict[str, Any]:
    table_names = list(business_tables)
    return {
        "migration_last": migration_last,
        "migration_catalog_sha256": migration_catalog_sha256,
        "business_table_count": len(table_names),
        "table_names_sha256": _manifest_contract_sha256(table_names),
    }


def discover_business_table_manifest(
    root: Path = ROOT,
    *,
    baseline_tables: Sequence[str] = BASELINE_BUSINESS_TABLES,
    migration_last: str = EXPECTED_MIGRATION_VERSION,
) -> tuple[tuple[str, ...], dict[str, Any]]:
    """Derive one explicit historical/current catalog, including table renames."""

    if migration_last not in {"042", "086"}:
        raise CaptureInputError("migration_table_manifest_invalid")

    normalized_baseline = tuple(sorted({str(item) for item in baseline_tables}))
    if (
        not normalized_baseline
        or len(normalized_baseline) != len(tuple(baseline_tables))
        or any(_IDENTIFIER_RE.fullmatch(name) is None for name in normalized_baseline)
    ):
        raise CaptureInputError("migration_table_manifest_invalid")

    sql_dir = root / "business_api" / "sql"
    migration_files: list[tuple[str, Path]] = []
    for path in sorted(sql_dir.glob("*.sql"), key=lambda item: item.name):
        match = _MIGRATION_FILE_RE.fullmatch(path.name)
        if match is None:
            continue
        version = match.group("version")
        if version <= migration_last:
            migration_files.append((version, path))
    expected_versions = tuple(f"{number:03d}" for number in range(1, int(migration_last) + 1))
    actual_versions = tuple(version for version, _path in migration_files)
    if actual_versions != expected_versions:
        raise CaptureInputError("migration_table_manifest_invalid")

    tables = set(normalized_baseline)
    catalog: list[dict[str, Any]] = []
    for version, path in migration_files:
        try:
            raw = path.read_bytes()
            sql = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        except (OSError, UnicodeError) as exc:
            raise CaptureInputError("migration_table_manifest_invalid") from exc
        creates = sorted(match.group("table").lower() for match in _CREATE_TABLE_RE.finditer(sql))
        drops = sorted(match.group("table").lower() for match in _DROP_TABLE_RE.finditer(sql))
        tables.update(creates)
        tables.difference_update(drops)
        renames = [(match.group("old").lower(), match.group("new").lower())
                   for match in _RENAME_TABLE_RE.finditer(sql)]
        for old, new in renames:
            if old not in tables or new in tables:
                raise CaptureInputError("migration_table_manifest_invalid")
            tables.remove(old)
            tables.add(new)
        catalog.append(
            {
                "version": version,
                "filename": path.name,
                "sha256": hashlib.sha256(sql.encode("utf-8")).hexdigest(),
                "creates": creates,
                "drops": drops,
            }
        )
        if migration_last == "086":
            catalog[-1]["renames"] = renames

    table_names = tuple(sorted(tables))
    if not table_names or any(_IDENTIFIER_RE.fullmatch(name) is None for name in table_names):
        raise CaptureInputError("migration_table_manifest_invalid")
    migration_catalog_sha256 = _manifest_contract_sha256(catalog)
    contract = _canonical_table_manifest_payload(
        migration_last=migration_last,
        migration_catalog_sha256=migration_catalog_sha256,
        business_tables=table_names,
    )
    return table_names, {
        **contract,
        "sha256": _manifest_contract_sha256(contract),
    }


EXPECTED_BUSINESS_TABLES, EXPECTED_BUSINESS_TABLE_MANIFEST = (
    discover_business_table_manifest()
)


CURRENT_RESTORE_VERSIONS = ("2.4.6", "2.4.7-rc.1")
# Reviewed 001–086 SQL is identical in public 2.4.6 and product b882265a.
# This pin covers filenames and every normalized SQL byte, including new files.
CURRENT_RESTORE_SQL_SHA256 = "7beea7fa219d5940093107c84c90adfffa92db58681279fc1e6b3712c4c90077"


def restore_contract(
    release_version: str = "2.2.2", *, root: Path = ROOT,
) -> tuple[tuple[str, ...], dict[str, Any]]:
    """Select the recovered product's schema, independently of installer baselines."""
    if release_version == "2.2.2":
        return EXPECTED_BUSINESS_TABLES, dict(EXPECTED_BUSINESS_TABLE_MANIFEST)
    if release_version in CURRENT_RESTORE_VERSIONS:
        if release_version == "2.4.7-rc.1":
            catalog = []
            try:
                for path in sorted((root / "business_api/sql").glob("*.sql")):
                    sql = path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
                    catalog.append({"filename": path.name, "sha256": hashlib.sha256(sql.encode()).hexdigest()})
            except (OSError, UnicodeError) as exc:
                raise CaptureInputError("restore_migration_catalog_changed") from exc
            if _manifest_contract_sha256(catalog) != CURRENT_RESTORE_SQL_SHA256:
                raise CaptureInputError("restore_migration_catalog_changed")
        return discover_business_table_manifest(root, migration_last="086")
    raise CaptureInputError("restore_release_version_unsupported")


@dataclass(frozen=True)
class SshAdminConfig:
    """Validated transport inputs for fixed production-admin capture."""

    host: str
    port: int
    user: str
    key_path: Path


@dataclass(frozen=True)
class _AuthorityTransport:
    mode: str
    dsn: str | None = None
    ssh_admin: SshAdminConfig | None = None


@dataclass(frozen=True)
class PermissionProbe:
    """One immutable object privilege to freeze into the expected manifest."""

    role: str
    object_type: str
    schema: str | None
    object_name: str
    privilege: str


@dataclass(frozen=True)
class CaptureSpec:
    """Immutable authority-capture boundary independent of captured values."""

    business_tables: tuple[str, ...]
    business_table_manifest: Mapping[str, Any]
    role: str
    table_privileges: tuple[str, ...]
    schema_privileges: tuple[str, ...]


CAPTURE_SPEC = CaptureSpec(
    business_tables=EXPECTED_BUSINESS_TABLES,
    business_table_manifest=EXPECTED_BUSINESS_TABLE_MANIFEST,
    role="costflow_business",
    table_privileges=tuple(sorted(_PERMISSION_PRIVILEGES["table"])),
    schema_privileges=tuple(sorted(_PERMISSION_PRIVILEGES["schema"])),
)


class _SshResult:
    def __init__(self, rows: Sequence[tuple[Any, ...]]) -> None:
        self._rows = list(rows)

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)


_ProcessFactory = Callable[..., Any]


class SshAdminPsqlConnection:
    """One persistent, read-only-capable psql session over fixed SSH argv.

    Query results cross the process boundary only as framed CSV and remain in
    this process.  Remote stderr is consumed without being logged; only a
    SQLSTATE token, when present, is retained for a sanitized failure code.
    """

    def __init__(
        self,
        config: SshAdminConfig,
        *,
        process_factory: _ProcessFactory = subprocess.Popen,
        nonce_factory: Callable[[], str] | None = None,
    ) -> None:
        self._nonce_factory = nonce_factory or (lambda: secrets.token_hex(16))
        self._sqlstates: set[str] = set()
        self._closed = False
        try:
            self._process = process_factory(
                _ssh_admin_command(config),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                shell=False,
                env=_ssh_process_environment(),
            )
        except (OSError, ValueError) as exc:
            raise CaptureRuntimeError("ssh_admin_transport_start_failed") from exc
        if (
            self._process.stdin is None
            or self._process.stdout is None
            or self._process.stderr is None
        ):
            self.close()
            raise CaptureRuntimeError("ssh_admin_transport_start_failed")
        self._stderr_thread = threading.Thread(
            target=self._consume_stderr,
            name="costflow-capture-ssh-stderr",
            daemon=True,
        )
        self._stderr_thread.start()

    def _consume_stderr(self) -> None:
        try:
            for line in self._process.stderr:
                self._sqlstates.update(_SQLSTATE_RE.findall(line.upper()))
        except (OSError, ValueError):
            pass

    def _failure(self) -> CaptureRuntimeError:
        self._stderr_thread.join(timeout=0.25)
        if self._sqlstates:
            sqlstate = sorted(self._sqlstates)[0].lower()
            return CaptureRuntimeError(f"ssh_admin_psql_sqlstate_{sqlstate}")
        return CaptureRuntimeError("ssh_admin_transport_failed")

    def _write(self, payload: str) -> None:
        if self._closed or self._process.poll() is not None:
            raise self._failure()
        try:
            self._process.stdin.write(payload)
            self._process.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise self._failure() from exc

    def _wait_for_marker(self, marker: str) -> None:
        skipped = 0
        while True:
            line = self._process.stdout.readline()
            if line == "":
                raise self._failure()
            if line.rstrip("\r\n") == marker:
                return
            skipped += len(line)
            if skipped > 64 * 1024:
                raise CaptureRuntimeError("ssh_admin_frame_invalid")

    def _frame_lines(self, end_marker: str):
        while True:
            line = self._process.stdout.readline()
            if line == "":
                raise self._failure()
            if line.rstrip("\r\n") == end_marker:
                return
            yield line

    def _run_statement(self, sql: str) -> _SshResult:
        nonce = _require_frame_nonce(self._nonce_factory())
        begin_marker = f"{_FRAME_PREFIX}_BEGIN_{nonce}__"
        end_marker = f"{_FRAME_PREFIX}_END_{nonce}__"
        self._write(
            f"\\echo {begin_marker}\n"
            f"{sql.rstrip().rstrip(';')};\n"
            f"\\echo {end_marker}\n"
        )
        self._wait_for_marker(begin_marker)
        for _line in self._frame_lines(end_marker):
            raise CaptureRuntimeError("ssh_admin_statement_output_unexpected")
        return _SshResult([])

    def _run_query(self, sql: str) -> _SshResult:
        nonce = _require_frame_nonce(self._nonce_factory())
        begin_marker = f"{_FRAME_PREFIX}_BEGIN_{nonce}__"
        end_marker = f"{_FRAME_PREFIX}_END_{nonce}__"
        null_marker = f"{_FRAME_PREFIX}_NULL_{nonce}__"
        self._write(
            f"\\echo {begin_marker}\n"
            "COPY (\n"
            f"{sql.rstrip().rstrip(';')}\n"
            ") TO STDOUT WITH (FORMAT CSV, HEADER FALSE, "
            f"NULL '{null_marker}');\n"
            f"\\echo {end_marker}\n"
        )
        self._wait_for_marker(begin_marker)
        previous_field_limit = csv.field_size_limit()
        try:
            csv.field_size_limit(_SSH_ADMIN_CSV_FIELD_LIMIT)
            rows = [
                tuple(None if value == null_marker else value for value in row)
                for row in csv.reader(self._frame_lines(end_marker))
            ]
        finally:
            csv.field_size_limit(previous_field_limit)
        return _SshResult(_decode_ssh_rows(sql, rows))

    def execute(
        self,
        sql: str,
        params: Sequence[Any] | None = None,
    ) -> _SshResult:
        rendered = _bind_sql_params(sql, params)
        statement_type = _validate_ssh_capture_sql(rendered)
        if statement_type == "statement":
            return self._run_statement(rendered)
        return self._run_query(rendered)

    def rollback(self) -> None:
        self._run_statement("rollback")

    def commit(self) -> None:
        raise CaptureRuntimeError("ssh_admin_commit_forbidden")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        process = getattr(self, "_process", None)
        if process is None:
            return
        try:
            if process.poll() is None and process.stdin is not None:
                process.stdin.write("\\q\n")
                process.stdin.flush()
                process.stdin.close()
            process.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired, ValueError):
            try:
                process.terminate()
                process.wait(timeout=2)
            except Exception:
                pass
        thread = getattr(self, "_stderr_thread", None)
        if thread is not None:
            thread.join(timeout=0.25)


@dataclass(frozen=True)
class _Inputs:
    transport: _AuthorityTransport
    dump_path: Path
    dump_sha256: str
    expected_identity_sha256: str
    source_commit: str
    source_tree: str
    source_archive_sha256: str
    canonical_snapshot_sha256: str
    active_source_count: int
    manifest_out: Path
    evidence_out: Path
    snapshot_id: str | None = None


def _default_connector(dsn: str):
    import psycopg

    # The first execute is our explicit BEGIN; psycopg must not implicitly
    # begin a default READ COMMITTED transaction ahead of it.
    return psycopg.connect(dsn, autocommit=True)


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _contract_sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _canonical_row(value: Any) -> str:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            pass
    return _canonical_json(value)


def _rows_sha256(values: Sequence[Any]) -> str:
    lines = sorted(_canonical_row(value) for value in values)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _require_sha256(value: Any, error_code: str) -> str:
    text = str(value or "").strip().lower()
    if _HEX64_RE.fullmatch(text) is None:
        raise CaptureInputError(error_code)
    return text


def _require_git_oid(value: Any, error_code: str) -> str:
    text = str(value or "").strip().lower()
    if _HEX40_RE.fullmatch(text) is None:
        raise CaptureInputError(error_code)
    return text


def _require_identifier(value: Any, error_code: str) -> str:
    text = str(value or "")
    if _IDENTIFIER_RE.fullmatch(text) is None:
        raise CaptureInputError(error_code)
    return text


def _validate_dsn(value: Any) -> str:
    dsn = str(value or "").strip()
    try:
        parsed = urlsplit(dsn)
        valid = (
            parsed.scheme in {"postgres", "postgresql"}
            and parsed.hostname is not None
            and parsed.port is not None
            and bool(parsed.path.strip("/"))
        )
    except ValueError:
        valid = False
    if not valid:
        raise CaptureInputError("authority_dsn_invalid")
    return dsn


def _validate_ssh_host(value: Any) -> str:
    host = str(value or "").strip()
    if not host or len(host) > 253 or any(char.isspace() for char in host):
        raise CaptureInputError("ssh_admin_host_invalid")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        labels = host.rstrip(".").split(".")
        if not labels or any(_SSH_HOST_LABEL_RE.fullmatch(label) is None for label in labels):
            raise CaptureInputError("ssh_admin_host_invalid") from None
    return host


def _load_ssh_admin_config(environment: Mapping[str, str]) -> SshAdminConfig:
    host = _validate_ssh_host(environment.get("PHASE9_SSH_HOST"))
    port_text = str(environment.get("PHASE9_SSH_PORT") or "").strip()
    try:
        port = int(port_text, 10)
    except ValueError as exc:
        raise CaptureInputError("ssh_admin_port_invalid") from exc
    if not 1 <= port <= 65535:
        raise CaptureInputError("ssh_admin_port_invalid")
    user = str(environment.get("PHASE9_SSH_USER") or "").strip()
    if _SSH_USER_RE.fullmatch(user) is None:
        raise CaptureInputError("ssh_admin_user_invalid")
    key_text = str(environment.get("PHASE9_SSH_KEY_PATH") or "").strip()
    try:
        key_path = Path(key_text).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise CaptureInputError("ssh_admin_key_invalid") from exc
    if not key_path.is_file():
        raise CaptureInputError("ssh_admin_key_invalid")
    return SshAdminConfig(host=host, port=port, user=user, key_path=key_path)


def _load_authority_transport(environment: Mapping[str, str]) -> _AuthorityTransport:
    mode = str(environment.get("COSTFLOW_AUTHORITY_CAPTURE_MODE") or _DSN_MODE).strip()
    if mode == _DSN_MODE:
        return _AuthorityTransport(
            mode=mode,
            dsn=_validate_dsn(environment.get("COSTFLOW_AUTHORITY_DSN")),
        )
    if mode == _SSH_ADMIN_MODE:
        return _AuthorityTransport(
            mode=mode,
            ssh_admin=_load_ssh_admin_config(environment),
        )
    raise CaptureInputError("authority_capture_mode_invalid")


def _ssh_admin_command(config: SshAdminConfig) -> list[str]:
    return [
        "ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=15",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=2",
        "-p",
        str(config.port),
        "-i",
        str(config.key_path),
        f"{config.user}@{config.host}",
        "sudo",
        "-n",
        "docker",
        "exec",
        "-i",
        _SSH_ADMIN_CONTAINER,
        "psql",
        "--no-psqlrc",
        "--no-password",
        "--quiet",
        "--tuples-only",
        "--set=ON_ERROR_STOP=1",
        "--set=VERBOSITY=sqlstate",
        f"--username={_SSH_ADMIN_ROLE}",
        f"--dbname={_SSH_ADMIN_DATABASE}",
    ]


def _ssh_process_environment() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if _SENSITIVE_ENV_NAME_RE.search(key) is None
    }


def _require_frame_nonce(value: Any) -> str:
    nonce = str(value or "")
    if re.fullmatch(r"[A-Za-z0-9]{1,64}", nonce) is None:
        raise CaptureRuntimeError("ssh_admin_frame_nonce_invalid")
    return nonce


def _sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if type(value) is bool:
        return "TRUE" if value else "FALSE"
    if type(value) is int:
        return str(value)
    if isinstance(value, str):
        if "\x00" in value:
            raise CaptureInputError("capture_query_parameter_invalid")
        return "'" + value.replace("'", "''") + "'"
    if isinstance(value, (list, tuple)):
        if any(not isinstance(item, str) for item in value):
            raise CaptureInputError("capture_query_parameter_invalid")
        return "ARRAY[" + ",".join(_sql_literal(item) for item in value) + "]::text[]"
    raise CaptureInputError("capture_query_parameter_invalid")


def _bind_sql_params(sql: str, params: Sequence[Any] | None) -> str:
    values = tuple(params or ())
    parts = sql.split("%s")
    if len(parts) - 1 != len(values):
        raise CaptureInputError("capture_query_parameter_invalid")
    rendered = [parts[0]]
    for value, suffix in zip(values, parts[1:], strict=True):
        rendered.extend((_sql_literal(value), suffix))
    return "".join(rendered)


def _validate_ssh_capture_sql(sql: str) -> str:
    stripped = sql.strip()
    lowered = stripped.lower()
    if ";" in stripped:
        raise CaptureRuntimeError("ssh_admin_query_not_allowed")
    if lowered == "rollback":
        return "statement"
    if re.fullmatch(
        r"set transaction snapshot '[0-9a-f]{8}-[0-9a-f]{8}-[1-9][0-9]{0,9}'"
        r"\s*/\* costflow:capture_snapshot_import \*/",
        lowered,
    ):
        return "statement"
    if lowered.startswith("begin isolation level repeatable read read only"):
        if "costflow:capture_begin" not in lowered:
            raise CaptureRuntimeError("ssh_admin_query_not_allowed")
        return "statement"
    if not lowered.startswith("select "):
        raise CaptureRuntimeError("ssh_admin_query_not_allowed")
    markers = {marker for marker in _SSH_ADMIN_QUERY_MARKERS if marker in lowered}
    if len(markers) != 1:
        raise CaptureRuntimeError("ssh_admin_query_not_allowed")
    return "query"


def _parse_copy_bool(value: Any) -> bool:
    if type(value) is bool:
        return value
    normalized = str(value).lower()
    if normalized == "t":
        return True
    if normalized == "f":
        return False
    raise CaptureRuntimeError("ssh_admin_result_type_invalid")


def _decode_ssh_rows(
    sql: str,
    rows: Sequence[tuple[Any, ...]],
) -> list[tuple[Any, ...]]:
    bool_columns: tuple[int, ...] = ()
    if "costflow:capture_row_security" in sql:
        bool_columns = (1, 2)
    elif "costflow:capture_role_memberships" in sql:
        bool_columns = (2,)
    elif "costflow:capture_roles" in sql:
        bool_columns = (1, 2, 3, 4, 5, 6, 7)
    elif "costflow:capture_permission_probe" in sql:
        bool_columns = (0,)
    decoded = []
    for row in rows:
        values = list(row)
        try:
            for index in bool_columns:
                values[index] = _parse_copy_bool(values[index])
        except IndexError as exc:
            raise CaptureRuntimeError("ssh_admin_result_shape_invalid") from exc
        decoded.append(tuple(values))
    return decoded


def _new_output_path(value: Any, error_code: str) -> Path:
    text = str(value or "").strip()
    if not text:
        raise CaptureInputError(error_code)
    try:
        path = Path(text).expanduser().resolve()
    except OSError as exc:
        raise CaptureInputError(error_code) from exc
    if path.exists() or not path.parent.is_dir():
        raise CaptureInputError(error_code)
    return path


def _validate_spec(spec: CaptureSpec, release_version: str = "2.2.2") -> dict[str, Any]:
    expected_tables, expected_manifest = restore_contract(release_version)
    business_tables = tuple(str(item) for item in spec.business_tables)
    if (
        business_tables != expected_tables
        or tuple(sorted(set(business_tables))) != business_tables
        or any(_IDENTIFIER_RE.fullmatch(name) is None for name in business_tables)
    ):
        raise CaptureInputError("capture_spec_invalid")
    table_manifest = dict(spec.business_table_manifest)
    if table_manifest != expected_manifest:
        raise CaptureInputError("capture_spec_invalid")
    manifest_contract = {
        key: table_manifest.get(key)
        for key in (
            "migration_last",
            "migration_catalog_sha256",
            "business_table_count",
            "table_names_sha256",
        )
    }
    if (
        table_manifest.get("sha256") != _contract_sha256(manifest_contract)
        or manifest_contract
        != _canonical_table_manifest_payload(
            migration_last=expected_manifest["migration_last"],
            migration_catalog_sha256=expected_manifest[
                "migration_catalog_sha256"
            ],
            business_tables=business_tables,
        )
    ):
        raise CaptureInputError("capture_spec_invalid")
    role = _require_identifier(spec.role, "capture_spec_invalid")
    if role != "costflow_business":
        raise CaptureInputError("capture_spec_invalid")
    table_privileges = tuple(str(item).upper() for item in spec.table_privileges)
    schema_privileges = tuple(str(item).upper() for item in spec.schema_privileges)
    if (
        table_privileges != tuple(sorted(_PERMISSION_PRIVILEGES["table"]))
        or schema_privileges != tuple(sorted(_PERMISSION_PRIVILEGES["schema"]))
    ):
        raise CaptureInputError("capture_spec_invalid")
    return {
        "business_tables": list(business_tables),
        "business_table_manifest": table_manifest,
        "role": role,
        "table_privileges": list(table_privileges),
        "schema_privileges": list(schema_privileges),
    }


def _require_snapshot_id(value: object) -> str:
    if not isinstance(value, str) or _SNAPSHOT_ID_RE.fullmatch(value) is None:
        raise CaptureInputError("snapshot_id_invalid")
    return value


def _load_inputs(
    environment: Mapping[str, str], snapshot_id: str | None = None, *, generating: bool = False,
) -> _Inputs:
    if snapshot_id is not None:
        snapshot_id = _require_snapshot_id(snapshot_id)
    transport = _load_authority_transport(environment)
    dump_text = str(environment.get("COSTFLOW_AUTHORITY_DUMP") or "").strip()
    if generating:
        if environment.get("COSTFLOW_AUTHORITY_DUMP_SHA256"):
            raise CaptureInputError("generation_stale_dump_hash")
        if transport.mode != _DSN_MODE:
            raise CaptureInputError("generation_direct_transport_required")
        dump_path = _new_output_path(dump_text, "authority_dump_output_invalid")
        dump_sha256 = ""  # Replaced only with the newly generated bytes' hash.
    else:
        dump_sha256 = _require_sha256(
            environment.get("COSTFLOW_AUTHORITY_DUMP_SHA256"),
            "authority_dump_sha256_invalid",
        )
        try:
            dump_path = Path(dump_text).expanduser().resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise CaptureInputError("authority_dump_invalid") from exc
        if not dump_path.is_file():
            raise CaptureInputError("authority_dump_invalid")
        if _file_sha256(dump_path) != dump_sha256:
            raise CaptureInputError("dump_sha256_mismatch")
    expected_identity_sha256 = _require_sha256(
        environment.get("COSTFLOW_EXPECTED_PRODUCTION_DB_IDENTITY_SHA256"),
        "expected_production_database_identity_sha256_invalid",
    )
    source_commit = _require_git_oid(
        environment.get("COSTFLOW_SOURCE_COMMIT"),
        "source_commit_invalid",
    )
    source_tree = _require_git_oid(
        environment.get("COSTFLOW_SOURCE_TREE"),
        "source_tree_invalid",
    )
    source_archive_sha256 = _require_sha256(
        environment.get("COSTFLOW_SOURCE_ARCHIVE_SHA256"),
        "source_archive_sha256_invalid",
    )
    canonical_snapshot_sha256 = _require_sha256(
        environment.get("COSTFLOW_CANONICAL_SNAPSHOT_SHA256"),
        "canonical_snapshot_sha256_invalid",
    )
    active_source_count_text = str(
        environment.get("COSTFLOW_EXPECTED_ACTIVE_SOURCE_COUNT") or ""
    ).strip()
    try:
        active_source_count = int(active_source_count_text, 10)
    except ValueError as exc:
        raise CaptureInputError("expected_active_source_count_invalid") from exc
    if active_source_count != EXPECTED_ACTIVE_SOURCE_COUNT:
        raise CaptureInputError("expected_active_source_count_invalid")
    manifest_out = _new_output_path(
        environment.get("COSTFLOW_BUSINESS_RESTORE_EXPECTED_OUT"),
        "expected_manifest_output_invalid",
    )
    evidence_out = _new_output_path(
        environment.get("COSTFLOW_BUSINESS_RESTORE_CAPTURE_EVIDENCE_OUT"),
        "capture_evidence_output_invalid",
    )
    if len({dump_path, manifest_out, evidence_out}) != 3:
        raise CaptureInputError("capture_output_identity_invalid")
    return _Inputs(
        transport=transport,
        dump_path=dump_path,
        dump_sha256=dump_sha256,
        expected_identity_sha256=expected_identity_sha256,
        source_commit=source_commit,
        source_tree=source_tree,
        source_archive_sha256=source_archive_sha256,
        canonical_snapshot_sha256=canonical_snapshot_sha256,
        active_source_count=active_source_count,
        manifest_out=manifest_out,
        evidence_out=evidence_out,
        snapshot_id=snapshot_id,
    )


def _write_error(output: TextIO, error_code: str) -> None:
    output.write(
        json.dumps(
            {
                "schema_version": 1,
                "evidence_type": CAPTURE_EVIDENCE_TYPE,
                "status": "failed",
                "error_code": error_code,
            },
            separators=(",", ":"),
        )
        + "\n"
    )


def _query_rows(
    connection: Any,
    sql: str,
    params: Sequence[Any] | None = None,
) -> list[tuple[Any, ...]]:
    result = connection.execute(sql, tuple(params)) if params is not None else connection.execute(sql)
    return list(result)


def _policy_roles(value: Any) -> list[str]:
    if isinstance(value, list):
        return sorted(str(item) for item in value)
    text = str(value or "")
    if text.startswith("{") and text.endswith("}"):
        return sorted(part.strip('"') for part in text[1:-1].split(",") if part)
    return [text] if text else []


def _permission_identity(probe: PermissionProbe) -> str:
    if probe.object_type in {"table", "sequence", "function"}:
        return f"{probe.schema}.{probe.object_name}"
    return probe.object_name


def _build_permission_probes(
    table_names: Sequence[str],
    spec: CaptureSpec,
) -> tuple[PermissionProbe, ...]:
    probes = [
        PermissionProbe(
            role=spec.role,
            object_type="table",
            schema="public",
            object_name=table_name,
            privilege=privilege,
        )
        for table_name in table_names
        for privilege in spec.table_privileges
    ]
    probes.extend(
        PermissionProbe(
            role=spec.role,
            object_type="schema",
            schema=None,
            object_name="public",
            privilege=privilege,
        )
        for privilege in spec.schema_privileges
    )
    return tuple(probes)


def _capture_table_and_rls_facts(
    connection: Any,
    spec: CaptureSpec,
) -> tuple[list[dict[str, Any]], list[str]]:
    inventory_rows = _query_rows(
        connection,
        """
        select c.relname
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
         where c.relkind in ('r', 'p')
           and n.nspname = 'public'
           and c.relname = any(%s)
         order by c.relname
        /* costflow:capture_table_inventory */
        """,
        [list(spec.business_tables)],
    )
    table_names = sorted(str(row[0]) for row in inventory_rows)
    if tuple(table_names) != spec.business_tables:
        raise CaptureRuntimeError("business_table_inventory_mismatch", exit_code=5)
    row_security_rows = _query_rows(
        connection,
        """
        select c.relname, c.relrowsecurity, c.relforcerowsecurity
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
         where n.nspname = 'public' and c.relname = any(%s)
         order by c.relname
        /* costflow:capture_row_security */
        """,
        [table_names],
    )
    row_security = {
        str(row[0]): (bool(row[1]), bool(row[2])) for row in row_security_rows
    }
    if sorted(row_security) != table_names:
        raise CaptureRuntimeError("row_security_inventory_mismatch", exit_code=5)
    facts = []
    for name in table_names:
        rows = _query_rows(
            connection,
            f'''SELECT to_jsonb(t)::text
                  FROM "public"."{name}" AS t
                /* costflow:capture_table_rows */''',
        )
        values = [row[0] for row in rows]
        rls_enabled, rls_forced = row_security[name]
        facts.append(
            {
                "name": name,
                "row_count": len(values),
                "content_sha256": _rows_sha256(values),
                "rls_enabled": rls_enabled,
                "rls_forced": rls_forced,
            }
        )
    return facts, table_names


def _capture_role_facts(
    connection: Any,
    role_name: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    membership_rows = _query_rows(
        connection,
        """
        select parent.rolname, child.rolname, membership.admin_option
          from pg_auth_members membership
          join pg_roles parent on parent.oid = membership.roleid
          join pg_roles child on child.oid = membership.member
         where parent.rolname = %s or child.rolname = %s
         order by parent.rolname, child.rolname
        /* costflow:capture_role_memberships */
        """,
        [role_name, role_name],
    )
    memberships = [
        {
            "role": str(row[0]),
            "member": str(row[1]),
            "admin_option": bool(row[2]),
        }
        for row in membership_rows
    ]
    relevant_names = sorted(
        {
            role_name,
            *(item["role"] for item in memberships),
            *(item["member"] for item in memberships),
        }
    )
    if any(_IDENTIFIER_RE.fullmatch(name) is None for name in relevant_names):
        raise CaptureRuntimeError("costflow_role_contract_invalid", exit_code=5)
    role_rows = _query_rows(
        connection,
        """
        select rolname, rolcanlogin, rolsuper, rolinherit, rolcreaterole,
               rolcreatedb, rolreplication, rolbypassrls
          from pg_roles
         where rolname = any(%s)
         order by rolname
        /* costflow:capture_roles */
        """,
        [relevant_names],
    )
    roles = [
        {
            "name": str(row[0]),
            **{
                field: bool(row[index])
                for index, field in enumerate(_ROLE_BOOL_FIELDS, 1)
            },
        }
        for row in role_rows
    ]
    if [item["name"] for item in roles] != relevant_names:
        raise CaptureRuntimeError("costflow_role_contract_invalid", exit_code=5)
    costflow_role = next(item for item in roles if item["name"] == role_name)
    if costflow_role["can_login"] is not True:
        raise CaptureRuntimeError("costflow_business_login_required", exit_code=5)
    forbidden_capabilities = {
        "is_superuser": "costflow_business_superuser_forbidden",
        "can_create_role": "costflow_business_createrole_forbidden",
        "can_create_database": "costflow_business_createdb_forbidden",
        "can_replicate": "costflow_business_replication_forbidden",
        "bypasses_rls": "costflow_business_bypassrls_forbidden",
    }
    for field, error_code in forbidden_capabilities.items():
        if costflow_role[field]:
            raise CaptureRuntimeError(error_code, exit_code=5)
    return roles, memberships


def _capture_policy_contract(connection: Any, table_names: Sequence[str]) -> dict[str, Any]:
    policy_rows = _query_rows(
        connection,
        """
        select schemaname, tablename, policyname, permissive, roles,
               cmd, qual, with_check
          from pg_policies
         where schemaname = 'public' and tablename = any(%s)
         order by tablename, policyname
        /* costflow:capture_policies */
        """,
        [list(table_names)],
    )
    policies = [
        {
            "schema": str(row[0]),
            "table": str(row[1]),
            "name": str(row[2]),
            "permissive": str(row[3]),
            "roles": _policy_roles(row[4]),
            "command": str(row[5]),
            "using": None if row[6] is None else str(row[6]),
            "check": None if row[7] is None else str(row[7]),
        }
        for row in policy_rows
    ]
    return {"count": len(policies), "contract_sha256": _contract_sha256(policies)}


def _validate_permission_probe(probe: PermissionProbe, table_names: set[str]) -> None:
    if probe.role != "costflow_business":
        raise CaptureInputError("capture_spec_invalid")
    allowed_privileges = _PERMISSION_PRIVILEGES.get(probe.object_type)
    if allowed_privileges is None or probe.privilege not in allowed_privileges:
        raise CaptureInputError("capture_spec_invalid")
    if probe.object_type == "table":
        if probe.schema != "public" or probe.object_name not in table_names:
            raise CaptureInputError("capture_spec_invalid")
    elif probe.object_type == "schema":
        if probe.schema is not None or probe.object_name != "public":
            raise CaptureInputError("capture_spec_invalid")
    elif probe.object_type == "function":
        if probe.schema != "public" or _FUNCTION_RE.fullmatch(probe.object_name) is None:
            raise CaptureInputError("capture_spec_invalid")
    elif probe.schema != "public" or _IDENTIFIER_RE.fullmatch(probe.object_name) is None:
        raise CaptureInputError("capture_spec_invalid")


def _capture_permission_contract(
    connection: Any,
    probes: Sequence[PermissionProbe],
    table_names: Sequence[str],
) -> list[dict[str, Any]]:
    table_set = set(table_names)
    output = []
    identities: set[tuple[str, str, str, str]] = set()
    for probe in probes:
        _validate_permission_probe(probe, table_set)
        identity = (
            probe.role,
            probe.object_type,
            _permission_identity(probe),
            probe.privilege,
        )
        if identity in identities:
            raise CaptureInputError("capture_spec_invalid")
        identities.add(identity)
        function = _PRIVILEGE_FUNCTIONS[probe.object_type]
        row = connection.execute(
            f"select {function}(%s, %s, %s) "
            "/* costflow:capture_permission_probe */",
            (probe.role, _permission_identity(probe), probe.privilege),
        ).fetchone()
        if row is None or type(row[0]) is not bool:
            raise CaptureRuntimeError("permission_probe_failed", exit_code=5)
        item = {
            "role": probe.role,
            "object_type": probe.object_type,
            "object": probe.object_name,
            "privilege": probe.privilege,
            "allowed": row[0],
        }
        if probe.schema is not None:
            item["schema"] = probe.schema
        output.append(item)
    return output


def _capture_accounts(connection: Any) -> dict[str, Any]:
    uuid_rows = _query_rows(
        connection,
        """
        select id::text from auth.users order by id::text
        /* costflow:capture_account_uuids */
        """,
    )
    mfa_rows = _query_rows(
        connection,
        """
        select user_id::text, id::text, factor_type::text, status::text
          from auth.mfa_factors
         order by user_id::text, id::text, factor_type::text, status::text
        /* costflow:capture_mfa_identities */
        """,
    )
    uuid_values = [row[0] for row in uuid_rows]
    mfa_values = [list(row) for row in mfa_rows]
    return {
        "uuid_count": len(uuid_values),
        "uuid_sha256": _rows_sha256(uuid_values),
        "mfa_count": len(mfa_values),
        "mfa_sha256": _rows_sha256(mfa_values),
    }


def _capture_manifest(
    connection: Any,
    spec: CaptureSpec,
) -> tuple[dict[str, Any], dict[str, int]]:
    business_tables, table_names = _capture_table_and_rls_facts(connection, spec)
    roles, memberships = _capture_role_facts(connection, spec.role)
    policies = _capture_policy_contract(connection, table_names)
    permission_probes = _capture_permission_contract(
        connection,
        _build_permission_probes(table_names, spec),
        table_names,
    )
    accounts = _capture_accounts(connection)
    return (
        {
            "schema_version": 1,
            "evidence_type": EXPECTED_MANIFEST_TYPE,
            "business_table_manifest": dict(spec.business_table_manifest),
            "business_tables": business_tables,
            "roles": roles,
            "role_memberships": memberships,
            "policies": policies,
            "permission_probes": permission_probes,
            "accounts": accounts,
        },
        {
            "business_table_count": len(table_names),
            "role_count": len(roles),
            "role_membership_count": len(memberships),
            "policy_count": policies["count"],
            "permission_probe_count": len(permission_probes),
            "account_uuid_count": accounts["uuid_count"],
            "mfa_identity_count": accounts["mfa_count"],
        },
    )


def _database_identity(connection: Any) -> tuple[str, dict[str, str]]:
    row = connection.execute(
        """
        select system_identifier::text, current_database(),
               current_setting('server_version')
          from pg_control_system()
        /* costflow:capture_database_identity */
        """
    ).fetchone()
    if row is None or len(row) != 3 or any(value is None for value in row):
        raise CaptureRuntimeError("production_database_identity_query_failed")
    contract = {
        "system_identifier": str(row[0]),
        "database": str(row[1]),
        "server_version": str(row[2]),
    }
    return _contract_sha256(contract), contract


def _begin_read_only_snapshot(connection: Any, snapshot_id: str | None = None) -> None:
    if snapshot_id is not None:
        snapshot_id = _require_snapshot_id(snapshot_id)
    connection.execute(
        """
        begin isolation level repeatable read read only
        /* costflow:capture_begin */
        """
    )
    if snapshot_id is not None:
        # SET TRANSACTION requires a literal; the validated exported-ID grammar
        # also lets the fixed SSH adapter use the same statement safely.
        connection.execute(
            f"set transaction snapshot '{snapshot_id}' "
            "/* costflow:capture_snapshot_import */"
        )
    row = connection.execute(
        """
        select current_setting('transaction_read_only'),
               current_setting('transaction_isolation')
        /* costflow:capture_transaction */
        """
    ).fetchone()
    if row is None or str(row[0]).lower() != "on" or str(row[1]).lower() != "repeatable read":
        raise CaptureRuntimeError("capture_transaction_not_read_only")


def _artifact_bytes(value: Mapping[str, Any]) -> bytes:
    return (_canonical_json(value) + "\n").encode("utf-8")


def _publish_immutable_pair(
    manifest_path: Path,
    manifest_bytes: bytes,
    evidence_path: Path,
    evidence_bytes: bytes,
    *, dump_source: Path | None = None, dump_path: Path | None = None,
) -> None:
    temporary: list[tuple[Path, tuple[int, int]]] = []
    published: list[tuple[Path, tuple[int, int]]] = []
    try:
        for path, payload in (
            (manifest_path, manifest_bytes),
            (evidence_path, evidence_bytes),
        ):
            temp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            with os.fdopen(os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
                facts = os.fstat(stream.fileno())
                temporary.append((temp_path, (facts.st_dev, facts.st_ino)))
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
        for (temp_path, identity), final_path in zip(
            temporary,
            (manifest_path, evidence_path),
            strict=True,
        ):
            published.append((final_path, identity))
            os.link(temp_path, final_path)
        if dump_source is not None:
            if dump_path is None:
                raise OSError("generation output missing")
            facts = dump_source.stat()
            published.append((dump_path, (facts.st_dev, facts.st_ino)))
            os.link(dump_source, dump_path)
            directory_fd = os.open(dump_path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    except BaseException:
        for path, identity in reversed(published):
            try:
                facts = path.lstat()
                if (facts.st_dev, facts.st_ino) == identity:
                    path.unlink()
            except OSError:
                pass
        raise
    finally:
        for path, identity in temporary:
            try:
                facts = path.lstat()
                if (facts.st_dev, facts.st_ino) == identity:
                    path.unlink()
            except OSError:
                pass


def _capture_artifacts(inputs, release_version, spec_contract, manifest, summary, actual_identity_sha256,
                       generation=None):
    manifest_bytes = _artifact_bytes(manifest)
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    capture_spec_sha256 = _contract_sha256(spec_contract)
    source = {
        "commit": inputs.source_commit,
        "tree": inputs.source_tree,
        "source_archive_sha256": inputs.source_archive_sha256,
        "canonical_snapshot_sha256": inputs.canonical_snapshot_sha256,
        "active_source_count": inputs.active_source_count,
    }
    binding_contract = {
        "dump_sha256": inputs.dump_sha256,
        "production_database_identity_sha256": inputs.expected_identity_sha256,
        "capture_spec_sha256": capture_spec_sha256,
        "expected_manifest_sha256": manifest_sha256,
        "source": source,
    }
    snapshot_import = None
    if inputs.snapshot_id is not None:
        snapshot_import = {
            "snapshot_id_sha256": hashlib.sha256(inputs.snapshot_id.encode("ascii")).hexdigest(),
            "imported_before_first_query": True,
        }
    if release_version in CURRENT_RESTORE_VERSIONS:
        source["release_version"] = release_version
    evidence = {
        "schema_version": 1,
        "evidence_type": CAPTURE_EVIDENCE_TYPE,
        "status": "passed",
        "dump": {"sha256": inputs.dump_sha256, "verified": True},
        "production_database_identity": {
            "expected_sha256": inputs.expected_identity_sha256,
            "actual_sha256": actual_identity_sha256,
            "verified": True,
        },
        "source": source,
        "authority_transport": {"mode": inputs.transport.mode},
        "capture_spec": {
            "sha256": capture_spec_sha256,
            "business_table_count": summary["business_table_count"],
            "business_table_manifest_sha256": spec_contract[
                "business_table_manifest"
            ]["sha256"],
            "migration_last": spec_contract["business_table_manifest"][
                "migration_last"
            ],
            "permission_probe_count": summary["permission_probe_count"],
        },
        "transaction": {
            "isolation": "repeatable read",
            "read_only": True,
            "rolled_back": True,
        },
        "expected_manifest": {
            "evidence_type": EXPECTED_MANIFEST_TYPE,
            "sha256": manifest_sha256,
        },
        "binding": {
            **binding_contract,
            "sha256": _contract_sha256(binding_contract),
        },
        "summary": summary,
    }
    if snapshot_import is not None:
        evidence["snapshot_import"] = snapshot_import
    if generation is not None:
        generation_contract = {
            **generation,
            "capture_binding_sha256": evidence["binding"]["sha256"],
            "dump_sha256": inputs.dump_sha256,
            "expected_manifest_sha256": manifest_sha256,
        }
        evidence["generation"] = {**generation_contract, "sha256": _contract_sha256(generation_contract)}
    evidence_bytes = _artifact_bytes(evidence)
    return manifest_bytes, evidence_bytes


@contextmanager
def _generation_deadline(seconds, monotonic=time.monotonic):
    """Bound connect, SQL, dump, hashing and publication on the Linux controller."""
    if (sys.platform != "linux" or threading.current_thread() is not threading.main_thread()
            or signal.getitimer(signal.ITIMER_REAL) != (0.0, 0.0)):
        raise CaptureInputError("generation_deadline_unavailable")
    previous = signal.getsignal(signal.SIGALRM)
    deadline = monotonic() + seconds

    def remaining():
        value = deadline - monotonic()
        if value <= 0:
            raise CaptureRuntimeError("generation_timed_out")
        return value

    def expired(_signum, _frame):
        raise CaptureRuntimeError("generation_timed_out")

    signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        yield remaining
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _generate_dump_capture(inputs, spec, spec_contract, release_version, output, *, timeout,
                           maximum_bytes, reserve_bytes, connector, runner, monotonic, disk_usage):
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from scripts.phase9_local_dump_restore import _diagnostic_run

    connection = None
    private = dump_source = None
    owned_identity = None
    rolled_back = closed = published = False
    evidence_bytes = None
    failure = None
    # All three outputs use one filesystem and the same explicit disk reserve.
    if len({inputs.dump_path.parent, inputs.manifest_out.parent, inputs.evidence_out.parent}) != 1:
        _write_error(output, "generation_output_directory_mismatch")
        return 2
    try:
        with _generation_deadline(timeout, monotonic) as remaining:
            if disk_usage(inputs.dump_path.parent).free < maximum_bytes + reserve_bytes:
                raise CaptureRuntimeError("generation_capacity_insufficient")
            private = Path(tempfile.mkdtemp(prefix=".costflow-dump-", dir=inputs.dump_path.parent))
            dump_source = private / "database.dump"
            fd = os.open(dump_source, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                facts = os.fstat(fd)
                owned_identity = (facts.st_dev, facts.st_ino)
            finally:
                os.close(fd)

            def check_capacity():
                remaining()
                facts = dump_source.lstat()
                if ((facts.st_dev, facts.st_ino) != owned_identity or not stat.S_ISREG(facts.st_mode)
                        or facts.st_uid != os.geteuid() or facts.st_mode & 0o077 or facts.st_nlink != 1):
                    raise CaptureRuntimeError("generation_dump_identity_changed")
                if facts.st_size > maximum_bytes:
                    raise CaptureRuntimeError("generation_dump_size_limit")
                if disk_usage(private).free < reserve_bytes:
                    raise CaptureRuntimeError("generation_capacity_insufficient")

            connection = connector(inputs.transport.dsn)
            remaining()
            _begin_read_only_snapshot(connection)
            actual_identity, _identity = _database_identity(connection)
            if actual_identity != inputs.expected_identity_sha256:
                raise CaptureRuntimeError("production_database_identity_mismatch")
            row = connection.execute("select pg_export_snapshot() /* costflow:capture_snapshot_export */").fetchone()
            if row is None or len(row) != 1:
                raise CaptureRuntimeError("generation_snapshot_export_failed")
            snapshot_id = _require_snapshot_id(row[0])
            check_capacity()
            # One fixed serial full-database command; no schema/owner/ACL filters.
            command = ["pg_dump", "--format=custom", "--compress=0", "--no-password",
                       "--snapshot=" + snapshot_id, "--file=" + str(dump_source),
                       "--lock-wait-timeout=" + str(max(1, int(remaining() * 1000)))]
            child_env = {"PATH": os.defpath, "LANG": "C", "LC_ALL": "C",
                         "PGDATABASE": inputs.transport.dsn, "PGPASSFILE": "/dev/null",
                         "PGCONNECT_TIMEOUT": str(max(1, int(remaining())))}
            result = (runner or _diagnostic_run)(
                command, private_dir=private, check_capacity=check_capacity,
                terminate_descendants=True, file_size_limit=maximum_bytes,
                timeout=remaining(), env=child_env,
            )
            check_capacity()
            if result.returncode != 0:
                raise CaptureRuntimeError("generation_dump_failed")
            if result.stdout or result.stderr:
                raise CaptureRuntimeError("generation_dump_reported_diagnostics")
            with dump_source.open("rb") as stream:
                if stream.read(5) != b"PGDMP":
                    raise CaptureRuntimeError("generation_dump_header_invalid")
                os.fsync(stream.fileno())
            dump_sha256 = _file_sha256(dump_source)
            check_capacity()
            # This is the exporting transaction itself, with no second BEGIN,
            # re-import or reconnect that could move the oracle to another epoch.
            manifest, summary = _capture_manifest(connection, spec)
            check_capacity()
            connection.rollback()
            rolled_back = True
            connection.close()
            closed = True
            remaining()
            generation = {
                "method": "pg_dump_snapshot_and_exporter_oracle",
                "snapshot_id_sha256": hashlib.sha256(snapshot_id.encode("ascii")).hexdigest(),
                "exporter_held_through_dump_and_oracle": True,
                "dump_exit_code": result.returncode, "dump_bytes": dump_source.stat().st_size,
                "dump_format": "custom", "dump_compression": "none",
                "timeout_seconds": timeout, "maximum_dump_bytes": maximum_bytes,
                "reserve_disk_bytes": reserve_bytes,
                "complete_recovery_qualified": False,
                "unqualified": ["other_databases", "cluster_globals", "external_attachments",
                                "non_mvcc_sequence_state", "production_equivalent_runtime"],
            }
            manifest_bytes, evidence_bytes = _capture_artifacts(
                replace(inputs, dump_sha256=dump_sha256), release_version, spec_contract,
                manifest, summary, actual_identity, generation,
            )
            remaining()
            _publish_immutable_pair(inputs.manifest_out, manifest_bytes, inputs.evidence_out, evidence_bytes,
                                    dump_source=dump_source, dump_path=inputs.dump_path)
            published = True
    except CaptureInputError:
        failure = "generation_input_invalid"
    except CaptureRuntimeError as exc:
        safe = {"generation_timed_out", "generation_capacity_insufficient", "generation_dump_identity_changed",
                "generation_dump_size_limit", "generation_snapshot_export_failed", "generation_dump_failed",
                "generation_dump_reported_diagnostics", "generation_dump_header_invalid",
                "production_database_identity_mismatch"}
        failure = exc.error_code if exc.error_code in safe else "generation_capture_failed"
    except (KeyboardInterrupt, SystemExit):
        failure = "generation_interrupted"
    except Exception:
        failure = "generation_failed"
    finally:
        cleanup_failed = False
        try:
            # Separate bounded cleanup allowance; no commit is ever issued.
            with _generation_deadline(5) as cleanup_remaining:
                def remove_dump():
                    facts = dump_source.lstat()
                    if (facts.st_dev, facts.st_ino) != owned_identity:
                        raise OSError("owned dump replaced")
                    dump_source.unlink()
                operations = []
                if connection is not None and not rolled_back:
                    operations.append(connection.rollback)
                if connection is not None and not closed:
                    operations.append(connection.close)
                if dump_source is not None and owned_identity is not None:
                    operations.append(remove_dump)
                if private is not None:
                    operations.append(private.rmdir)
                for operation in operations:
                    try:
                        cleanup_remaining()
                        operation()
                    except Exception:
                        cleanup_failed = True
        except Exception:
            cleanup_failed = True
        if cleanup_failed:
            failure = "generation_cleanup_failed"
    if failure is not None:
        # Publication itself rolls back only its own links on errors. A cleanup
        # failure after completed publication is visible and leaves those bytes
        # for explicit owner review; it cannot report generation success.
        _write_error(output, failure)
        return 3
    if not published or evidence_bytes is None:
        _write_error(output, "generation_failed")
        return 3
    output.write(evidence_bytes.decode("utf-8"))
    return 0


def main(
    *,
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
    connector: Callable[[str], Any] | None = None,
    ssh_connector: Callable[[SshAdminConfig], Any] | None = None,
    capture_spec: CaptureSpec | None = None,
    stdout: TextIO | None = None,
    dump_runner: Callable[..., Any] | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    disk_usage: Callable[..., Any] = shutil.disk_usage,
) -> int:
    environment = os.environ if environ is None else environ
    output = sys.stdout if stdout is None else stdout
    try:
        parser = argparse.ArgumentParser(
            description=__doc__, exit_on_error=False, allow_abbrev=False,
        )
        parser.add_argument(
            "--snapshot-id", "--snapshot", action="append", dest="snapshot_ids", metavar="ID",
            help="Import a live exported PostgreSQL snapshot before the first query.",
        )
        parser.add_argument("--generate-dump", action="store_true")
        parser.add_argument("--timeout-seconds", type=int)
        parser.add_argument("--max-dump-bytes", type=int)
        parser.add_argument("--reserve-disk-bytes", type=int)
        try:
            arguments, unknown = parser.parse_known_args([] if argv is None else argv)
        except argparse.ArgumentError as exc:
            raise CaptureInputError("capture_arguments_invalid") from exc
        if unknown or len(arguments.snapshot_ids or ()) > 1:
            raise CaptureInputError("capture_arguments_invalid")
        snapshot_id = (
            _require_snapshot_id(arguments.snapshot_ids[0]) if arguments.snapshot_ids else None
        )
        budgets = (arguments.timeout_seconds, arguments.max_dump_bytes, arguments.reserve_disk_bytes)
        if arguments.generate_dump:
            if (snapshot_id is not None or any(value is None for value in budgets)
                    or not 1 <= arguments.timeout_seconds <= 3600
                    or not 65536 <= arguments.max_dump_bytes <= 64 * 1024**3
                    or not 1024**2 <= arguments.reserve_disk_bytes <= 64 * 1024**3):
                raise CaptureInputError("generation_budget_invalid")
        elif any(value is not None for value in budgets):
            raise CaptureInputError("capture_arguments_invalid")
        release_version = str(environment.get("COSTFLOW_BUSINESS_RESTORE_RELEASE_VERSION") or "2.2.2")
        tables, table_manifest = restore_contract(release_version)
        if capture_spec is None:
            capture_spec = CaptureSpec(
                business_tables=tables, business_table_manifest=table_manifest,
                role=CAPTURE_SPEC.role, table_privileges=CAPTURE_SPEC.table_privileges,
                schema_privileges=CAPTURE_SPEC.schema_privileges,
            )
        spec_contract = _validate_spec(capture_spec, release_version)
        inputs = _load_inputs(environment, snapshot_id, generating=arguments.generate_dump)
    except CaptureInputError as exc:
        _write_error(output, str(exc))
        return 2

    if arguments.generate_dump:
        return _generate_dump_capture(
            inputs, capture_spec, spec_contract, release_version, output,
            timeout=arguments.timeout_seconds, maximum_bytes=arguments.max_dump_bytes,
            reserve_bytes=arguments.reserve_disk_bytes, connector=connector or _default_connector,
            runner=dump_runner, monotonic=monotonic, disk_usage=disk_usage,
        )

    connection = None
    rolled_back = False
    try:
        if inputs.transport.mode == _SSH_ADMIN_MODE:
            if inputs.transport.ssh_admin is None:
                raise CaptureRuntimeError("ssh_admin_transport_invalid")
            connection = (ssh_connector or SshAdminPsqlConnection)(
                inputs.transport.ssh_admin
            )
        else:
            if inputs.transport.dsn is None:
                raise CaptureRuntimeError("authority_dsn_invalid")
            connection = (connector or _default_connector)(inputs.transport.dsn)
        _begin_read_only_snapshot(connection, inputs.snapshot_id)
        actual_identity_sha256, _identity = _database_identity(connection)
        if actual_identity_sha256 != inputs.expected_identity_sha256:
            raise CaptureRuntimeError(
                "production_database_identity_mismatch",
                exit_code=5,
            )
        manifest, summary = _capture_manifest(connection, capture_spec)
        connection.rollback()
        rolled_back = True
    except CaptureRuntimeError as exc:
        if connection is not None and not rolled_back:
            try:
                connection.rollback()
            except Exception:
                pass
        _write_error(output, exc.error_code)
        return exc.exit_code
    except Exception:
        if connection is not None and not rolled_back:
            try:
                connection.rollback()
            except Exception:
                pass
        _write_error(output, "capture_query_failed")
        return 3
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass

    manifest_bytes, evidence_bytes = _capture_artifacts(
        inputs, release_version, spec_contract, manifest, summary, actual_identity_sha256,
    )
    try:
        _publish_immutable_pair(
            inputs.manifest_out,
            manifest_bytes,
            inputs.evidence_out,
            evidence_bytes,
        )
    except OSError:
        _write_error(output, "capture_artifact_write_failed")
        return 2
    output.write(evidence_bytes.decode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(argv=sys.argv[1:]))
