#!/usr/bin/env python3
"""Rollback one committed 2.2.2 authority cutover from its verified journal."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from costflow.services.postgres_cutover_target import (  # noqa: E402
    rollback_committed_cutover,
)

TARGET_DSN_ENV = {
    "shadow": "PHASE9_SHADOW_DB_DSN",
    "staging": "PHASE9_STAGING_DB_DSN",
    "prod": "PHASE9_PROD_DB_DSN",
}


def _open_target_connection(target: str) -> Any:
    dsn_env = TARGET_DSN_ENV[target]
    dsn = str(os.environ.get(dsn_env) or "").strip()
    if not dsn:
        raise SystemExit(f"{dsn_env} is missing")
    from psycopg import connect
    from psycopg.rows import dict_row

    return connect(dsn, row_factory=dict_row)


def main(
    argv: list[str] | None = None,
    *,
    target_connection: Any | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=tuple(TARGET_DSN_ENV), default="shadow")
    parser.add_argument("--cutover-run-id", required=True)
    parser.add_argument("--operator-identity", required=True)
    parser.add_argument("--json-out", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--i-understand-production", action="store_true")
    args = parser.parse_args(argv)

    if not args.execute:
        print("cutover rollback: dry-run only; no target connection was opened")
        return 0
    if args.target == "prod" and not args.i_understand_production:
        raise SystemExit("production rollback requires --i-understand-production")

    owned_connection = target_connection is None
    connection = target_connection or _open_target_connection(args.target)
    try:
        restored_rows = rollback_committed_cutover(
            connection,
            cutover_run_id=args.cutover_run_id,
            operator_identity=args.operator_identity,
        )
        payload = {
            "target": args.target,
            "cutover_run_id": args.cutover_run_id,
            "rolled_back": True,
            "restored_rows": restored_rows,
        }
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(
            f"ROLLED_BACK: target={args.target} run={args.cutover_run_id} "
            f"rows={restored_rows}"
        )
        return 0
    finally:
        if owned_connection:
            connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
