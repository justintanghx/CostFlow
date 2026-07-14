#!/usr/bin/env python3
"""Verify the bounded public-business restore without exposing its DSN."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Mapping
from typing import Any, TextIO

EXPECTED_BUSINESS_TABLE_COUNT = 43
TABLE_COUNT_SQL = """
select count(*)
  from pg_class c
  join pg_namespace n on n.oid = c.relnamespace
 where c.relkind in ('r', 'p')
   and n.nspname = 'public'
""".strip()


def _default_connector(dsn: str):
    import psycopg

    return psycopg.connect(dsn)


def main(
    *,
    environ: Mapping[str, str] | None = None,
    connector: Callable[[str], Any] | None = None,
    stdout: TextIO | None = None,
) -> int:
    environment = os.environ if environ is None else environ
    output = sys.stdout if stdout is None else stdout
    dsn = str(environment.get("COSTFLOW_RESTORE_DSN") or "").strip()
    if not dsn:
        output.write('{"status":"failed","error_code":"restore_dsn_missing"}\n')
        return 2
    try:
        connection = (connector or _default_connector)(dsn)
        with connection:
            row = connection.execute(TABLE_COUNT_SQL).fetchone()
    except Exception:
        output.write('{"status":"failed","error_code":"restore_query_failed"}\n')
        return 3
    try:
        table_count = int(row[0])
    except (IndexError, TypeError, ValueError):
        output.write('{"status":"failed","error_code":"restore_result_invalid"}\n')
        return 4
    result = {
        "schema_version": 1,
        "evidence_type": "costflow.business_restore_verify.v1",
        "status": "passed" if table_count == EXPECTED_BUSINESS_TABLE_COUNT else "failed",
        "schema": "public",
        "business_table_count": table_count,
        "expected_business_table_count": EXPECTED_BUSINESS_TABLE_COUNT,
    }
    output.write(json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n")
    return 0 if result["status"] == "passed" else 5


if __name__ == "__main__":
    raise SystemExit(main())
