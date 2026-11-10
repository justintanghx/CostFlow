"""Seed an empty loopback costflow_shadow for the retained public-schema probes."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import psycopg
from psycopg.conninfo import conninfo_to_dict

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.phase9_shadow_gate import (  # noqa: E402
    LEDGER_SQL,
    _apply_migrations,
    discover_migrations,
)
from tests import test_business_api_postgres_roundtrip as seed  # noqa: E402


def main():
    runtime = os.environ["COSTFLOW_TEST_POSTGRES_DSN"]
    admin = os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"]
    runtime_parts, admin_parts = map(conninfo_to_dict, (runtime, admin))
    if os.environ.get("PGSERVICE") or os.environ.get("PGHOSTADDR", "") not in ("", "127.0.0.1"):
        raise RuntimeError("CI preparation refuses alternate libpq environment routing")
    for parts in (runtime_parts, admin_parts):
        if parts.get("host") != "127.0.0.1" or parts.get("dbname") != "costflow_shadow":
            raise RuntimeError("CI preparation requires the empty loopback shadow database")
        if parts.get("options") or parts.get("service"):
            raise RuntimeError("CI preparation does not accept alternate schema or service routing")
        if parts.get("hostaddr", "") not in ("", "127.0.0.1"):
            raise RuntimeError("CI preparation refuses a non-loopback host address")
    if (runtime_parts.get("port") != admin_parts.get("port")
            or runtime_parts.get("user") != "costflow_business"
            or admin_parts.get("user") != "postgres"):
        raise RuntimeError("CI database roles or ports do not match")
    with psycopg.connect(runtime) as connection:
        if any(connection.execute(
            "select rolsuper,rolbypassrls from pg_roles where rolname=current_user"
        ).fetchone()):
            raise RuntimeError("CI runtime role must remain unprivileged")
    with psycopg.connect(admin) as connection:
        if connection.execute("select current_database(),current_user").fetchone() != (
            "costflow_shadow", "postgres"
        ):
            raise RuntimeError("CI database identity mismatch")
        if connection.execute("select count(*) from pg_tables where schemaname='public'").fetchone()[0]:
            raise RuntimeError("CI preparation refuses an existing public dataset")
        for role in ("anon", "authenticated"):
            if not connection.execute("select 1 from pg_roles where rolname=%s", (role,)).fetchone():
                connection.execute(psycopg.sql.SQL(
                    "create role {} nologin nosuperuser nobypassrls"
                ).format(psycopg.sql.Identifier(role)))

    # Reuse the retained synthetic seed DDL and actual migration execution.
    # Only its schema destination changes: public probes need public, while
    # individual tests keep their existing random-schema isolation and checks.
    with patch.object(seed, "_postgres_test_target", return_value=("public", True)):
        lifecycle = seed.postgres_dsn.__wrapped__(SimpleNamespace(param="060"))
        next(lifecycle)
        try:
            with psycopg.connect(admin) as connection:
                migrations = discover_migrations()
                executed_by_seed = {
                    "001", "003", "007", "009", "010", "013", "015", "016",
                    "017", "019", "025", "026", "027", "028",
                    *[f"{version:03d}" for version in range(31, 61)],
                    "090", "091",  # Independent recovery/input and source-evidence columns.
                }
                connection.execute(LEDGER_SQL)
                for migration in migrations:
                    if migration.version in executed_by_seed:
                        connection.execute(
                            "insert into public.phase9_shadow_migrations"
                            "(migration_version,filename,sha256) values (%s,%s,%s)",
                            (migration.version, migration.filename, migration.sha256),
                        )
                _apply_migrations(connection, migrations, database="costflow_shadow")
        finally:
            lifecycle.close()
    print("Empty loopback shadow prepared with retained synthetic DDL and migrations through 060")


if __name__ == "__main__":
    main()
