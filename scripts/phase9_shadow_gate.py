#!/usr/bin/env python3
"""Plan or run the bounded Phase 9 PostgreSQL shadow gate."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from phase9_postgres_prepare import DEFAULT_SHADOW_DB, DEFAULT_STAGING_DB  # noqa: E402

DEFAULT_RUNTIME_DSN_ENV = "PHASE9_SHADOW_DB_DSN"
DEFAULT_MIGRATION_DSN_ENV = "PHASE9_SHADOW_MIGRATION_DSN"
TEST_DSN_ENV = "COSTFLOW_TEST_POSTGRES_DSN"
TEST_ADMIN_DSN_ENV = "COSTFLOW_TEST_POSTGRES_ADMIN_DSN"
TEST_TARGET_ENV = "COSTFLOW_TEST_POSTGRES_TARGET"
TARGET_DATABASES = {"shadow": DEFAULT_SHADOW_DB, "staging": DEFAULT_STAGING_DB}
# Recovery input generations are independent of the intervening migrations.
# Admit the independent recovery and source-evidence additions explicitly;
# do not implicitly expand this catalog to 087-089.
MIGRATION_VERSIONS = tuple(f"{number:03d}" for number in range(13, 87)) + ("090", "091", "092", "093")
LEGACY_LINE_ENDING_CHECKSUM_VERSIONS = frozenset(
    f"{number:03d}" for number in range(13, 36)
)
DEPLOYED_COMPATIBLE_SHA256 = {
    "031_cloud_runtime_authority.sql": frozenset(
        {"4855a3afc8ec386f9641668316169ba22c5454023da1dd31d9839922f8c82fec"}
    ),
    "036_project_rollup_snapshots.sql": frozenset(
        {"57df20f215b92c3b23e596190089e7123ef27b165a727b7abdddb374558d08dc"}
    ),
    "037_off_process_parent_payments.sql": frozenset(
        {"84bfc039192a1dc6ea95d9d6a3cc3f50e4960b4aef67ee01a712867004249c4c"}
    ),
    "038_source_fingerprint_output_identity.sql": frozenset(
        {"ce501d0ed58f290a134bbc4a5d62a383f10903ea4e7396d911548a74b2d5048c"}
    ),
    "039_contract_attribution_projection.sql": frozenset(
        {"a935b97161389e00959f8eec82ca95460e73fb29148ebdb0ea9e07467825879c"}
    ),
    "040_flow_leaf_semantic_metadata.sql": frozenset(
        {"91ad02221ad1a60cced4fd3f90efa20d9f2d60ae951eb2d50e3cd2260f3627de"}
    ),
    "041_contract_project_identity_normalization.sql": frozenset(
        {"6973247643950ee96f4f8a504fbe512bd148861e5efd28da063fcb87c300a074"}
    ),
}
MIGRATION_NAME_RE = re.compile(rf"^(?P<version>{'|'.join(MIGRATION_VERSIONS)})_.+[.]sql$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SQLSTATE_RE = re.compile(r"^[A-Za-z0-9]{5}$")
SAFE_BASENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
SAFE_CLASS_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
UNAVAILABLE = "unavailable_not_recovered"
OPERATION_CATEGORIES = frozenset(
    {
        "transaction_entry",
        "database_identity_check",
        "migration_role_classification",
        "advisory_lock_setup",
        "set_local_setup",
        "ledger_initialization",
        "ledger_inventory_read",
        "migration_sql_apply",
        "migration_ledger_record",
    }
)
# Keep this namespace stable so pre-031 and 031-aware gate binaries still
# contend for the same transaction-scoped advisory lock.
MIGRATION_LOCK_KEY = int.from_bytes(
    hashlib.sha256(b"costflow-phase9-shadow-migrations-013-030").digest()[:8],
    byteorder="big",
    signed=True,
)

REAL_POSTGRES_TESTS = (
    "tests/test_business_api_postgres_roundtrip.py",
    "tests/test_phase9_shadow_postgres_gate.py",
)
LOCAL_CONTRACT_TESTS = (
    "tests/test_flow_projection_jobs.py",
    "tests/test_postgres_import_lifecycle.py",
    "tests/test_postgres_diagnostics_store.py",
    "tests/test_phase9_durable_delta.py",
    "tests/test_durable_history.py",
    "tests/test_project_mapping_postgres_contract.py",
)

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_LOCKED = 3
EXIT_MIGRATION = 4
EXIT_TESTS = 5

LEDGER_SQL = """
create table if not exists public.phase9_shadow_migrations (
  migration_version text primary key,
  filename text not null,
  sha256 text not null,
  applied_at timestamptz not null default now()
)
"""


@dataclass(frozen=True)
class Migration:
    version: str
    filename: str
    sha256: str
    sql: str
    compatible_sha256: tuple[str, ...] = ()

    def public_dict(self) -> dict[str, str]:
        return {
            "version": self.version,
            "filename": self.filename,
            "sha256": self.sha256,
        }

    def accepts_checksum(self, value: str) -> bool:
        return value == self.sha256 or value in self.compatible_sha256


class GateFailure(RuntimeError):
    def __init__(
        self,
        error_code: str,
        exit_code: int,
        *,
        context: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(error_code)
        self.error_code = error_code
        self.exit_code = int(exit_code)
        self.context = dict(context or {})


def _canonical_sql_text(sql: str) -> str:
    """Return one logical SQL identity across LF/CRLF worktrees."""

    return sql.replace("\r\n", "\n").replace("\r", "\n")


def discover_migrations(root: Path = ROOT) -> tuple[Migration, ...]:
    sql_dir = root / "business_api" / "sql"
    found: dict[str, Migration] = {}
    for path in sorted(sql_dir.glob("*.sql"), key=lambda item: item.name):
        match = MIGRATION_NAME_RE.fullmatch(path.name)
        if match is None:
            continue
        version = match.group("version")
        if version in found:
            raise GateFailure(
                "migration_catalog_invalid",
                EXIT_CONFIG,
                context={"version": version},
            )
        payload = path.read_bytes()
        try:
            sql = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GateFailure(
                "migration_encoding_invalid",
                EXIT_CONFIG,
                context={"version": version},
            ) from exc
        sql = _canonical_sql_text(sql)
        canonical_payload = sql.encode("utf-8")
        crlf_payload = sql.replace("\n", "\r\n").encode("utf-8")
        compatible_checksums = set(DEPLOYED_COMPATIBLE_SHA256.get(path.name, ()))
        if version in LEGACY_LINE_ENDING_CHECKSUM_VERSIONS:
            compatible_checksums.update(
                {
                    hashlib.sha256(payload).hexdigest(),
                    hashlib.sha256(crlf_payload).hexdigest(),
                }
            )
        compatible_checksums.discard(hashlib.sha256(canonical_payload).hexdigest())
        found[version] = Migration(
            version=version,
            filename=path.name,
            sha256=hashlib.sha256(canonical_payload).hexdigest(),
            sql=sql,
            compatible_sha256=tuple(sorted(compatible_checksums)),
        )
    missing = [version for version in MIGRATION_VERSIONS if version not in found]
    if missing:
        raise GateFailure(
            "migration_catalog_incomplete",
            EXIT_CONFIG,
            context={"version": missing[0]},
        )
    return tuple(found[version] for version in MIGRATION_VERSIONS)


def validate_target_dsn(dsn: str, *, database: str) -> None:
    try:
        parsed = urlsplit(str(dsn or "").strip())
    except ValueError as exc:
        raise GateFailure("invalid_shadow_dsn", EXIT_CONFIG) from exc
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise GateFailure("invalid_shadow_dsn", EXIT_CONFIG)
    if unquote(parsed.path) != f"/{database}":
        raise GateFailure("invalid_shadow_dsn", EXIT_CONFIG)


def validate_shadow_dsn(dsn: str) -> None:
    """Preserve the shadow-only validator for legacy callers."""
    validate_target_dsn(dsn, database=DEFAULT_SHADOW_DB)


def _row_value(row: Any, key: str, index: int) -> Any:
    if isinstance(row, Mapping):
        return row.get(key)
    return row[index]


def _validate_migration_identity(connection: Any) -> None:
    row = connection.execute(
        """
        select
          current_user = 'costflow_business' as restricted_role,
          coalesce(
            (
              select rolsuper or rolcreaterole or rolcreatedb
              from pg_roles
              where rolname = current_user
            ),
            false
          ) as migration_capable
        """
    ).fetchone()
    if not row:
        raise GateFailure("migration_identity_unavailable", EXIT_CONFIG)
    if bool(_row_value(row, "restricted_role", 0)) or not bool(
        _row_value(row, "migration_capable", 1)
    ):
        raise GateFailure("migration_role_rejected", EXIT_CONFIG)


def _safe_failure(
    exc: Exception,
    *,
    operation_category: str,
    migration: Migration | None = None,
) -> dict[str, str]:
    version = str(migration.version) if migration is not None else ""
    basename = Path(str(migration.filename)).name if migration is not None else ""
    sqlstate = str(getattr(exc, "sqlstate", "") or "")
    exception_class = type(exc).__name__
    return {
        "migration_version": version if version.isdigit() else UNAVAILABLE,
        "migration_basename": basename if SAFE_BASENAME_RE.fullmatch(basename) else UNAVAILABLE,
        "sqlstate": sqlstate if SQLSTATE_RE.fullmatch(sqlstate) else UNAVAILABLE,
        "exception_class": (
            exception_class if SAFE_CLASS_NAME_RE.fullmatch(exception_class) else UNAVAILABLE
        ),
        "operation_category": (
            operation_category if operation_category in OPERATION_CATEGORIES else UNAVAILABLE
        ),
    }


def _apply_migrations(
    connection: Any,
    migrations: tuple[Migration, ...],
    *,
    database: str = DEFAULT_SHADOW_DB,
    migration_failure: dict[str, str] | None = None,
) -> dict[str, Any]:
    def capture(exc: Exception, *, operation_category: str, migration: Migration | None = None) -> None:
        if migration_failure is not None:
            migration_failure.update(
                _safe_failure(exc, operation_category=operation_category, migration=migration)
            )

    try:
        with connection.transaction():
            try:
                database_row = connection.execute(
                    "select current_database() as database_name"
                ).fetchone()
                if not database_row or str(_row_value(database_row, "database_name", 0)) != database:
                    raise GateFailure("connected_database_rejected", EXIT_CONFIG)
            except Exception as exc:
                capture(exc, operation_category="database_identity_check")
                raise
            try:
                _validate_migration_identity(connection)
            except Exception as exc:
                capture(exc, operation_category="migration_role_classification")
                raise
            try:
                lock_row = connection.execute(
                    "select pg_try_advisory_xact_lock(%s) as acquired",
                    (MIGRATION_LOCK_KEY,),
                ).fetchone()
                if not lock_row or not bool(_row_value(lock_row, "acquired", 0)):
                    raise GateFailure("concurrent_gate", EXIT_LOCKED)
            except Exception as exc:
                capture(exc, operation_category="advisory_lock_setup")
                raise
            try:
                connection.execute("set local lock_timeout = '2s'")
                connection.execute("set local statement_timeout = '120s'")
                connection.execute("set local application_name = 'costflow-phase9-shadow-gate'")
            except Exception as exc:
                capture(exc, operation_category="set_local_setup")
                raise
            try:
                connection.execute(LEDGER_SQL)
            except Exception as exc:
                capture(exc, operation_category="ledger_initialization")
                raise
            try:
                rows = connection.execute(
                    """
                    select migration_version, filename, sha256
                    from public.phase9_shadow_migrations
                    order by migration_version
                    """
                ).fetchall()
                existing = {
                    str(_row_value(row, "migration_version", 0)): (
                        str(_row_value(row, "filename", 1)),
                        str(_row_value(row, "sha256", 2)),
                    )
                    for row in rows
                }
            except Exception as exc:
                capture(exc, operation_category="ledger_inventory_read")
                raise

            for migration in migrations:
                recorded = existing.get(migration.version)
                if recorded is not None and (
                    recorded[0] != migration.filename
                    or not migration.accepts_checksum(recorded[1])
                ):
                    failure = GateFailure(
                        "migration_checksum_drift",
                        EXIT_MIGRATION,
                        context={"version": migration.version},
                    )
                    capture(failure, operation_category="ledger_inventory_read", migration=migration)
                    raise failure

            applied: list[str] = []
            already_applied: list[str] = []
            for migration in migrations:
                if migration.version in existing:
                    already_applied.append(migration.version)
                    continue
                try:
                    connection.execute(migration.sql)
                except Exception as exc:
                    capture(exc, operation_category="migration_sql_apply", migration=migration)
                    raise
                try:
                    connection.execute(
                        """
                        insert into public.phase9_shadow_migrations(
                          migration_version, filename, sha256
                        ) values (%s, %s, %s)
                        """,
                        (migration.version, migration.filename, migration.sha256),
                    )
                except Exception as exc:
                    capture(exc, operation_category="migration_ledger_record", migration=migration)
                    raise
                applied.append(migration.version)
            return {"applied": applied, "already_applied": already_applied}
    except Exception as exc:
        if migration_failure is not None and not migration_failure:
            capture(exc, operation_category="transaction_entry")
        raise


def _default_connector(dsn: str):
    from psycopg import Connection

    return Connection.connect(dsn)


def _default_test_runner(command: list[str], *, env: dict[str, str], cwd: Path):
    return subprocess.run(
        command,
        cwd=cwd,
        env=env,
        check=False,
        capture_output=True,
        timeout=900,
    )


def _stream_summary(payload: bytes | str | None) -> tuple[int, str]:
    if payload is None:
        raw = b""
    elif isinstance(payload, bytes):
        raw = payload
    else:
        raw = payload.encode("utf-8", errors="replace")
    return len(raw), hashlib.sha256(raw).hexdigest()


def _run_tests(
    *,
    runtime_dsn: str,
    admin_dsn: str,
    runtime_dsn_env: str,
    migration_dsn_env: str,
    target: str,
    environ: Mapping[str, str],
    root: Path,
    test_runner: Callable[..., Any],
) -> dict[str, Any]:
    child_env = {str(key): str(value) for key, value in environ.items()}
    for name in (
        DEFAULT_RUNTIME_DSN_ENV,
        DEFAULT_MIGRATION_DSN_ENV,
        "PHASE9_STAGING_DB_DSN",
        "PHASE9_PROD_DB_DSN",
        TEST_DSN_ENV,
        TEST_ADMIN_DSN_ENV,
        runtime_dsn_env,
        migration_dsn_env,
    ):
        child_env.pop(name, None)
    child_env[TEST_DSN_ENV] = runtime_dsn
    child_env[TEST_ADMIN_DSN_ENV] = admin_dsn
    child_env[TEST_TARGET_ENV] = target
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        *REAL_POSTGRES_TESTS,
        *LOCAL_CONTRACT_TESTS,
    ]
    try:
        completed = test_runner(command, env=child_env, cwd=root)
    except subprocess.TimeoutExpired as exc:
        raise GateFailure("tests_timed_out", EXIT_TESTS) from exc
    except Exception as exc:
        raise GateFailure("tests_execution_failed", EXIT_TESTS) from exc
    stdout_bytes, stdout_sha256 = _stream_summary(completed.stdout)
    stderr_bytes, stderr_sha256 = _stream_summary(completed.stderr)
    return {
        "exit_code": int(completed.returncode),
        "stdout_bytes": stdout_bytes,
        "stdout_sha256": stdout_sha256,
        "stderr_bytes": stderr_bytes,
        "stderr_sha256": stderr_sha256,
    }


def _base_manifest(
    *,
    mode: str,
    target: str,
    database: str,
    runtime_dsn_env: str,
    migration_dsn_env: str,
    migrations: tuple[Migration, ...],
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "mode": mode,
        "target": target,
        "database": database,
        "runtime_dsn_env": runtime_dsn_env,
        "migration_dsn_env": migration_dsn_env,
        "status": "planned" if mode == "plan" else "running",
        "connection_opened": False,
        "migrations": [migration.public_dict() for migration in migrations],
        "tests": {
            "real_postgres": list(REAL_POSTGRES_TESTS),
            "local_contract": list(LOCAL_CONTRACT_TESTS),
        },
    }


def _emit(manifest: dict[str, Any], json_out: Path | None) -> None:
    rendered = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    if json_out is not None:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(rendered, encoding="utf-8", newline="\n")
    print(rendered, end="")


def main(
    argv: list[str] | None = None,
    *,
    root: Path = ROOT,
    environ: Mapping[str, str] | None = None,
    connector: Callable[[str], Any] | None = None,
    test_runner: Callable[..., Any] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--target", default="shadow")
    parser.add_argument("--runtime-dsn-env", "--dsn-env", dest="runtime_dsn_env", default=DEFAULT_RUNTIME_DSN_ENV)
    parser.add_argument("--migration-dsn-env", default=DEFAULT_MIGRATION_DSN_ENV)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)

    migrations = discover_migrations(root)
    mode = "apply" if args.apply else "plan"
    target = str(args.target or "").strip().lower()
    database = TARGET_DATABASES.get(target, "")
    runtime_dsn_env = str(args.runtime_dsn_env or "").strip()
    migration_dsn_env = str(args.migration_dsn_env or "").strip()
    manifest = _base_manifest(
        mode=mode,
        target=target,
        database=database,
        runtime_dsn_env=runtime_dsn_env,
        migration_dsn_env=migration_dsn_env,
        migrations=migrations,
    )

    def fail(
        failure: GateFailure, *, migration_failure: Mapping[str, str] | None = None
    ) -> int:
        manifest["status"] = "failed"
        manifest["error_code"] = failure.error_code
        if failure.context:
            manifest["error_context"] = failure.context
        if migration_failure:
            manifest["migration_failure"] = dict(migration_failure)
        _emit(manifest, args.json_out)
        return failure.exit_code

    if not database:
        return fail(GateFailure("target_rejected", EXIT_CONFIG))
    if not args.apply:
        _emit(manifest, args.json_out)
        return EXIT_OK
    if not ENV_NAME_RE.fullmatch(runtime_dsn_env):
        return fail(GateFailure("invalid_runtime_dsn_env_reference", EXIT_CONFIG))
    if not ENV_NAME_RE.fullmatch(migration_dsn_env) or migration_dsn_env == runtime_dsn_env:
        return fail(GateFailure("invalid_migration_dsn_env_reference", EXIT_CONFIG))

    current_env = os.environ if environ is None else environ
    runtime_dsn = str(current_env.get(runtime_dsn_env) or "").strip()
    if not runtime_dsn:
        return fail(GateFailure("runtime_dsn_env_missing", EXIT_CONFIG))
    migration_dsn = str(current_env.get(migration_dsn_env) or "").strip()
    if not migration_dsn:
        return fail(GateFailure("migration_dsn_env_missing", EXIT_CONFIG))
    if runtime_dsn == migration_dsn:
        return fail(GateFailure("dual_role_dsn_identity_rejected", EXIT_CONFIG))
    try:
        validate_target_dsn(runtime_dsn, database=database)
        validate_target_dsn(migration_dsn, database=database)
    except GateFailure as failure:
        return fail(failure)

    connection = None
    migration_failure: dict[str, str] = {}
    try:
        try:
            connection = (connector or _default_connector)(migration_dsn)
            manifest["connection_opened"] = True
        except Exception as exc:
            raise GateFailure("connection_failed", EXIT_CONFIG) from exc
        manifest["migration_result"] = _apply_migrations(
            connection, migrations, database=database, migration_failure=migration_failure
        )
    except GateFailure as failure:
        return fail(failure, migration_failure=migration_failure)
    except Exception:
        return fail(
            GateFailure("migration_apply_failed", EXIT_MIGRATION),
            migration_failure=migration_failure,
        )
    finally:
        if connection is not None:
            connection.close()

    try:
        test_result = _run_tests(
            runtime_dsn=runtime_dsn,
            admin_dsn=migration_dsn,
            runtime_dsn_env=runtime_dsn_env,
            migration_dsn_env=migration_dsn_env,
            target=target,
            environ=current_env,
            root=root,
            test_runner=test_runner or _default_test_runner,
        )
    except GateFailure as failure:
        return fail(failure)
    manifest["test_result"] = test_result
    if test_result["exit_code"] != 0:
        manifest["status"] = "failed"
        manifest["error_code"] = "tests_failed"
        _emit(manifest, args.json_out)
        child_exit = int(test_result["exit_code"])
        return child_exit if 1 <= child_exit <= 125 else EXIT_TESTS

    manifest["status"] = "passed"
    _emit(manifest, args.json_out)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
