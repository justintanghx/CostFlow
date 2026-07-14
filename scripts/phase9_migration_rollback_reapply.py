#!/usr/bin/env python3
"""Prove disposable Phase 9 migrations roll back and reapply identically."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from phase9_postgres_prepare import (  # noqa: E402
    DEFAULT_ISOLATED_PROD_DB,
    DEFAULT_SHADOW_DB,
    DEFAULT_STAGING_DB,
)
from phase9_shadow_gate import (  # noqa: E402
    MIGRATION_VERSIONS,
    Migration,
    _apply_migrations,
    discover_migrations,
)

EVIDENCE_TYPE = "costflow.migration_rollback_reapply.v1"
DEFAULT_DSN_ENV = "COSTFLOW_MIGRATION_ROLLBACK_DSN"
EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_DATABASE = 3
EXIT_MIGRATION = 4
EXIT_ROLLBACK = 5
EXIT_REAPPLY = 6

_HEX40_RE = re.compile(r"[0-9a-f]{40}")
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
_ENV_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DATABASE_RE = re.compile(r"[a-z][a-z0-9_]{0,62}")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_PROTECTED_DATABASES = frozenset(
    {
        "postgres",
        "template0",
        "template1",
        DEFAULT_ISOLATED_PROD_DB,
        DEFAULT_STAGING_DB,
        DEFAULT_SHADOW_DB,
    }
)
_STATE_NAMES = ("pre_apply", "pre_rollback", "post_rollback", "post_reapply")

SCHEMA_CONTRACT_SQL = r"""
with schema_objects as (
  select
    'schema'::text as object_type,
    n.nspname::text as object_identity,
    jsonb_build_object('acl', coalesce(n.nspacl::text, '')) as payload
  from pg_namespace n
  where n.nspname not in ('information_schema', 'pg_catalog')
    and n.nspname not like 'pg_toast%'
    and n.nspname not like 'pg_temp_%'

  union all

  select
    'relation',
    format('%I.%I', n.nspname, c.relname),
    jsonb_build_object(
      'kind', c.relkind,
      'persistence', c.relpersistence,
      'row_security', c.relrowsecurity,
      'force_row_security', c.relforcerowsecurity,
      'acl', coalesce(c.relacl::text, ''),
      'view_definition', case
        when c.relkind in ('v', 'm') then pg_get_viewdef(c.oid, true)
        else null
      end
    )
  from pg_class c
  join pg_namespace n on n.oid = c.relnamespace
  where n.nspname not in ('information_schema', 'pg_catalog')
    and n.nspname not like 'pg_toast%'
    and n.nspname not like 'pg_temp_%'
    and c.relkind in ('r', 'p', 'v', 'm', 'S', 'f')

  union all

  select
    'column',
    format('%I.%I.%I', n.nspname, c.relname, a.attname),
    jsonb_build_object(
      'position', a.attnum,
      'type', format_type(a.atttypid, a.atttypmod),
      'not_null', a.attnotnull,
      'identity', a.attidentity,
      'generated', a.attgenerated,
      'default', pg_get_expr(d.adbin, d.adrelid),
      'acl', coalesce(a.attacl::text, '')
    )
  from pg_attribute a
  join pg_class c on c.oid = a.attrelid
  join pg_namespace n on n.oid = c.relnamespace
  left join pg_attrdef d on d.adrelid = a.attrelid and d.adnum = a.attnum
  where a.attnum > 0
    and not a.attisdropped
    and n.nspname not in ('information_schema', 'pg_catalog')
    and n.nspname not like 'pg_toast%'
    and n.nspname not like 'pg_temp_%'
    and c.relkind in ('r', 'p', 'v', 'm', 'S', 'f')

  union all

  select
    'constraint',
    format('%I.%I.%I', n.nspname, c.relname, con.conname),
    jsonb_build_object(
      'type', con.contype,
      'definition', pg_get_constraintdef(con.oid, true),
      'deferrable', con.condeferrable,
      'deferred', con.condeferred,
      'validated', con.convalidated
    )
  from pg_constraint con
  join pg_class c on c.oid = con.conrelid
  join pg_namespace n on n.oid = c.relnamespace
  where n.nspname not in ('information_schema', 'pg_catalog')
    and n.nspname not like 'pg_toast%'
    and n.nspname not like 'pg_temp_%'

  union all

  select
    'index',
    format('%I.%I', n.nspname, i.relname),
    jsonb_build_object('definition', pg_get_indexdef(i.oid))
  from pg_class i
  join pg_namespace n on n.oid = i.relnamespace
  where i.relkind = 'i'
    and n.nspname not in ('information_schema', 'pg_catalog')
    and n.nspname not like 'pg_toast%'
    and n.nspname not like 'pg_temp_%'

  union all

  select
    'function',
    format('%I.%I(%s)', n.nspname, p.proname, pg_get_function_identity_arguments(p.oid)),
    jsonb_build_object(
      'kind', p.prokind,
      'definition', case
        when p.prokind = 'a' then null
        else pg_get_functiondef(p.oid)
      end,
      'acl', coalesce(p.proacl::text, '')
    )
  from pg_proc p
  join pg_namespace n on n.oid = p.pronamespace
  where n.nspname not in ('information_schema', 'pg_catalog')
    and n.nspname not like 'pg_toast%'
    and n.nspname not like 'pg_temp_%'

  union all

  select
    'trigger',
    format('%I.%I.%I', n.nspname, c.relname, t.tgname),
    jsonb_build_object('definition', pg_get_triggerdef(t.oid, true))
  from pg_trigger t
  join pg_class c on c.oid = t.tgrelid
  join pg_namespace n on n.oid = c.relnamespace
  where not t.tgisinternal
    and n.nspname not in ('information_schema', 'pg_catalog')
    and n.nspname not like 'pg_toast%'
    and n.nspname not like 'pg_temp_%'

  union all

  select
    'policy',
    format('%I.%I.%I', schemaname, tablename, policyname),
    jsonb_build_object(
      'permissive', permissive,
      'roles', roles,
      'command', cmd,
      'using', qual,
      'check', with_check
    )
  from pg_policies
  where schemaname not in ('information_schema', 'pg_catalog')

  union all

  select
    'type',
    format('%I.%I', n.nspname, t.typname),
    jsonb_build_object(
      'kind', t.typtype,
      'category', t.typcategory,
      'acl', coalesce(t.typacl::text, ''),
      'enum_labels', coalesce(
        (
          select jsonb_agg(e.enumlabel order by e.enumsortorder)
          from pg_enum e
          where e.enumtypid = t.oid
        ),
        '[]'::jsonb
      )
    )
  from pg_type t
  join pg_namespace n on n.oid = t.typnamespace
  where t.typtype in ('d', 'e')
    and n.nspname not in ('information_schema', 'pg_catalog')
    and n.nspname not like 'pg_toast%'
    and n.nspname not like 'pg_temp_%'

  union all

  select
    'extension',
    e.extname,
    jsonb_build_object('version', e.extversion, 'schema', n.nspname)
  from pg_extension e
  join pg_namespace n on n.oid = e.extnamespace
)
select object_type, object_identity, payload::text
from schema_objects
order by object_type, object_identity, payload::text
/* costflow:migration_schema_contract */
"""

LEDGER_EXISTS_SQL = """
select to_regclass('public.phase9_shadow_migrations')::text
/* costflow:migration_ledger_exists */
"""

LEDGER_CONTRACT_SQL = """
select migration_version, filename, sha256
from public.phase9_shadow_migrations
order by migration_version
/* costflow:migration_ledger_contract */
"""

DATABASE_SQL = """
select current_database()::text
/* costflow:migration_target_database */
"""


class _RollbackProbe(RuntimeError):
    """Private sentinel used solely to force the outer transaction rollback."""


class GateFailure(RuntimeError):
    def __init__(self, error_code: str, exit_code: int) -> None:
        super().__init__(error_code)
        self.error_code = error_code
        self.exit_code = exit_code


def _default_connector(dsn: str):
    import psycopg

    return psycopg.connect(dsn)


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _contract_sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _normalize_rows(rows: Sequence[Any]) -> list[list[Any]]:
    normalized: list[list[Any]] = []
    for row in rows:
        if isinstance(row, Mapping):
            values = [row[key] for key in sorted(row)]
        else:
            values = list(row)
        normalized.append(values)
    return sorted(normalized, key=_canonical_json)


def _ledger_rows(connection: Any) -> list[list[Any]]:
    exists = connection.execute(LEDGER_EXISTS_SQL).fetchone()
    if not exists or not exists[0]:
        return []
    return _normalize_rows(connection.execute(LEDGER_CONTRACT_SQL).fetchall())


def _capture_state(connection: Any) -> dict[str, str]:
    schema_rows = _normalize_rows(connection.execute(SCHEMA_CONTRACT_SQL).fetchall())
    ledger_rows = _ledger_rows(connection)
    schema_sha256 = _contract_sha256(schema_rows)
    ledger_sha256 = _contract_sha256(ledger_rows)
    return {
        "schema_sha256": schema_sha256,
        "ledger_sha256": ledger_sha256,
        "contract_sha256": _contract_sha256(
            {"schema_sha256": schema_sha256, "ledger_sha256": ledger_sha256}
        ),
    }


def _expected_ledger(migrations: Sequence[Migration]) -> list[list[str]]:
    return [
        [migration.version, migration.filename, migration.sha256]
        for migration in migrations
    ]


def _ledger_matches(connection: Any, migrations: Sequence[Migration]) -> bool:
    rows = _ledger_rows(connection)
    if len(rows) != len(migrations):
        return False
    by_version = {
        str(row[0]): (str(row[1]), str(row[2]))
        for row in rows
        if len(row) == 3
    }
    if len(by_version) != len(migrations):
        return False
    return all(
        (recorded := by_version.get(migration.version)) is not None
        and recorded[0] == migration.filename
        and migration.accepts_checksum(recorded[1])
        for migration in migrations
    )


def _validate_binding(commit: str, tree: str, archive_sha256: str) -> dict[str, str]:
    clean_commit = str(commit or "").strip().lower()
    clean_tree = str(tree or "").strip().lower()
    clean_archive = str(archive_sha256 or "").strip().lower()
    if _HEX40_RE.fullmatch(clean_commit) is None:
        raise GateFailure("binding_commit_invalid", EXIT_CONFIG)
    if _HEX40_RE.fullmatch(clean_tree) is None:
        raise GateFailure("binding_tree_invalid", EXIT_CONFIG)
    if _HEX64_RE.fullmatch(clean_archive) is None:
        raise GateFailure("binding_source_archive_invalid", EXIT_CONFIG)
    return {
        "commit": clean_commit,
        "tree": clean_tree,
        "source_archive_sha256": clean_archive,
    }


def _validate_target(dsn: str, expected_database: str) -> None:
    database = str(expected_database or "").strip()
    if _DATABASE_RE.fullmatch(database) is None:
        raise GateFailure("expected_database_invalid", EXIT_CONFIG)
    if database in _PROTECTED_DATABASES:
        raise GateFailure("protected_database_rejected", EXIT_CONFIG)
    try:
        parsed = urlsplit(str(dsn or "").strip())
        host = str(parsed.hostname or "").lower()
        port = parsed.port
    except ValueError as exc:
        raise GateFailure("target_dsn_invalid", EXIT_CONFIG) from exc
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.username:
        raise GateFailure("target_dsn_invalid", EXIT_CONFIG)
    if host not in _LOOPBACK_HOSTS or port is None:
        raise GateFailure("target_not_loopback", EXIT_CONFIG)
    if unquote(parsed.path) != f"/{database}":
        raise GateFailure("dsn_database_mismatch", EXIT_CONFIG)


def _catalog_contract(migrations: Sequence[Migration]) -> dict[str, Any]:
    versions = tuple(migration.version for migration in migrations)
    if versions != MIGRATION_VERSIONS:
        raise GateFailure("migration_catalog_incomplete", EXIT_CONFIG)
    public = [migration.public_dict() for migration in migrations]
    return {
        "versions": {"first": MIGRATION_VERSIONS[0], "last": MIGRATION_VERSIONS[-1]},
        "count": len(migrations),
        "sha256": _contract_sha256(public),
    }


def _base_evidence(
    *,
    binding: Mapping[str, str],
    database: str,
    catalog: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "evidence_type": EVIDENCE_TYPE,
        "status": "running",
        "binding": dict(binding),
        "target": {
            "transport": "loopback",
            "database": database,
            "database_exact_match": False,
        },
        "migration_catalog": dict(catalog),
        "contract_sha256": {},
        "rollback_succeeded": False,
        "reapply_succeeded": False,
        "ledger_verified": False,
    }


def _emit(payload: Mapping[str, Any], *, stdout: TextIO, json_out: Path | None) -> None:
    rendered = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    if json_out is not None:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(rendered, encoding="utf-8", newline="\n")
    stdout.write(rendered)


def _fail(
    evidence: dict[str, Any],
    failure: GateFailure,
    *,
    stdout: TextIO,
    json_out: Path | None,
) -> int:
    evidence["status"] = "failed"
    evidence["error_code"] = failure.error_code
    _emit(evidence, stdout=stdout, json_out=json_out)
    return failure.exit_code


def main(
    argv: list[str] | None = None,
    *,
    root: Path = ROOT,
    environ: Mapping[str, str] | None = None,
    connector: Callable[[str], Any] | None = None,
    stdout: TextIO | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--dsn-env", default=DEFAULT_DSN_ENV)
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--expected-tree", required=True)
    parser.add_argument("--expected-source-archive-sha256", required=True)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    output = sys.stdout if stdout is None else stdout

    try:
        binding = _validate_binding(
            args.expected_commit,
            args.expected_tree,
            args.expected_source_archive_sha256,
        )
        dsn_env = str(args.dsn_env or "").strip()
        if _ENV_RE.fullmatch(dsn_env) is None:
            raise GateFailure("dsn_env_invalid", EXIT_CONFIG)
        if not args.apply:
            raise GateFailure("apply_confirmation_required", EXIT_CONFIG)
        current_env = os.environ if environ is None else environ
        dsn = str(current_env.get(dsn_env) or "").strip()
        if not dsn:
            raise GateFailure("dsn_env_missing", EXIT_CONFIG)
        database = str(args.expected_database or "").strip()
        _validate_target(dsn, database)
        migrations = discover_migrations(root)
        catalog = _catalog_contract(migrations)
    except GateFailure as failure:
        minimal = {
            "schema_version": 1,
            "evidence_type": EVIDENCE_TYPE,
            "status": "failed",
            "error_code": failure.error_code,
        }
        _emit(minimal, stdout=output, json_out=args.json_out)
        return failure.exit_code
    except Exception:
        minimal = {
            "schema_version": 1,
            "evidence_type": EVIDENCE_TYPE,
            "status": "failed",
            "error_code": "migration_catalog_invalid",
        }
        _emit(minimal, stdout=output, json_out=args.json_out)
        return EXIT_CONFIG

    evidence = _base_evidence(binding=binding, database=database, catalog=catalog)
    connection = None
    migration_failure: dict[str, str] = {}
    try:
        try:
            connection = (connector or _default_connector)(dsn)
            connection.autocommit = True
        except Exception as exc:
            raise GateFailure("connection_failed", EXIT_DATABASE) from exc

        database_row = connection.execute(DATABASE_SQL).fetchone()
        if not database_row or str(database_row[0]) != database:
            raise GateFailure("connected_database_mismatch", EXIT_DATABASE)
        evidence["target"]["database_exact_match"] = True

        states: dict[str, dict[str, str]] = {}
        first_result: dict[str, Any] = {}
        try:
            with connection.transaction():
                states["pre_apply"] = _capture_state(connection)
                first_result = _apply_migrations(
                    connection,
                    migrations,
                    database=database,
                    migration_failure=migration_failure,
                )
                if not list(first_result.get("applied") or []):
                    raise GateFailure("first_apply_noop", EXIT_MIGRATION)
                states["pre_rollback"] = _capture_state(connection)
                if not _ledger_matches(connection, migrations):
                    raise GateFailure("first_apply_ledger_mismatch", EXIT_MIGRATION)
                raise _RollbackProbe
        except _RollbackProbe:
            pass

        states["post_rollback"] = _capture_state(connection)
        evidence["contract_sha256"] = {
            name: states[name]["contract_sha256"]
            for name in ("pre_apply", "pre_rollback", "post_rollback")
        }
        if states["pre_apply"] != states["post_rollback"]:
            raise GateFailure("rollback_state_mismatch", EXIT_ROLLBACK)
        evidence["rollback_succeeded"] = True

        migration_failure.clear()
        second_result = _apply_migrations(
            connection,
            migrations,
            database=database,
            migration_failure=migration_failure,
        )
        states["post_reapply"] = _capture_state(connection)
        evidence["contract_sha256"]["post_reapply"] = states["post_reapply"][
            "contract_sha256"
        ]
        ledger_verified = _ledger_matches(connection, migrations)
        evidence["ledger_verified"] = ledger_verified
        if (
            states["pre_rollback"] != states["post_reapply"]
            or second_result != first_result
            or not ledger_verified
        ):
            raise GateFailure("reapply_state_mismatch", EXIT_REAPPLY)
        evidence["reapply_succeeded"] = True
        evidence["status"] = "passed"
        _emit(evidence, stdout=output, json_out=args.json_out)
        return EXIT_OK
    except GateFailure as failure:
        if migration_failure:
            evidence["migration_failure"] = dict(migration_failure)
        return _fail(evidence, failure, stdout=output, json_out=args.json_out)
    except Exception:
        if migration_failure:
            evidence["migration_failure"] = dict(migration_failure)
        return _fail(
            evidence,
            GateFailure("migration_apply_failed", EXIT_MIGRATION),
            stdout=output,
            json_out=args.json_out,
        )
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
