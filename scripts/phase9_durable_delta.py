#!/usr/bin/env python3
"""Apply the Phase 9 missing-only durable-history delta through injected adapters."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from business_api.durable_history import (  # noqa: E402
    DurableSourceAdapter,
    DurableTargetAdapter,
    PostgresDurableTargetAdapter,
    SQLiteDurableSourceAdapter,
    run_durable_delta,
)

TARGET_DSN_ENV = {
    "shadow": "PHASE9_SHADOW_DB_DSN",
    "staging": "PHASE9_STAGING_DB_DSN",
    "prod": "PHASE9_PROD_DB_DSN",
}


def _load_necessary_conflicts(path: Path | None) -> list[dict[str, Any]]:
    if path is None:
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list) or not all(isinstance(row, dict) for row in payload):
        raise ValueError("necessary conflict fixture must be a JSON array of objects")
    return [dict(row) for row in payload]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _validate_nonproduction_baseline(
    path: Path,
    *,
    source_sqlite: Path | None,
    necessary_conflicts: Path | None,
    target: str,
) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("baseline manifest must be a JSON object")
    source = payload.get("durable_source")
    conflicts = payload.get("necessary_conflicts")
    if not isinstance(source, dict) or not isinstance(conflicts, dict):
        raise ValueError("baseline manifest must declare durable_source and necessary_conflicts")
    if str(source.get("target") or "").strip() != target:
        raise ValueError("baseline target does not match requested durable delta target")
    if source_sqlite is None or necessary_conflicts is None:
        raise ValueError("baseline durable delta requires source SQLite and necessary-conflicts paths")
    source_path = Path(str(source.get("path") or ""))
    conflicts_path = Path(str(conflicts.get("path") or ""))
    if source_path.is_absolute() or conflicts_path.is_absolute():
        raise ValueError("baseline fixture paths must be repository-relative")
    if source_sqlite.resolve() != (ROOT / source_path).resolve():
        raise ValueError("source SQLite path does not match the frozen baseline fixture")
    if necessary_conflicts.resolve() != (ROOT / conflicts_path).resolve():
        raise ValueError("necessary-conflicts path does not match the frozen baseline fixture")
    if _sha256(source_sqlite) != str(source.get("sha256") or "").strip().lower():
        raise ValueError("source SQLite does not match the frozen baseline hash")
    if _sha256(necessary_conflicts) != str(conflicts.get("sha256") or "").strip().lower():
        raise ValueError("necessary-conflicts file does not match the frozen baseline hash")


def main(
    argv: list[str] | None = None,
    *,
    source_adapter: DurableSourceAdapter | None = None,
    target_adapter: DurableTargetAdapter | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-sqlite", type=Path)
    parser.add_argument("--necessary-conflicts-json", type=Path)
    parser.add_argument("--target", choices=tuple(TARGET_DSN_ENV), default="shadow")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--i-understand-production", action="store_true")
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--baseline-manifest", type=Path)
    args = parser.parse_args(argv)

    if not args.apply:
        print("phase9 durable delta: dry-run only; no source or target was opened")
        return 0
    if args.target == "prod" and not args.i_understand_production:
        raise SystemExit("production durable delta requires --i-understand-production")
    if args.baseline_manifest is not None:
        _validate_nonproduction_baseline(
            args.baseline_manifest,
            source_sqlite=args.source_sqlite,
            necessary_conflicts=args.necessary_conflicts_json,
            target=args.target,
        )
    if (source_adapter is None) != (target_adapter is None):
        raise ValueError("source_adapter and target_adapter must be injected together")

    owned_connections: list[Any] = []
    if source_adapter is None or target_adapter is None:
        if args.source_sqlite is None:
            raise SystemExit("--source-sqlite is required with --apply")
        dsn_env = TARGET_DSN_ENV[args.target]
        dsn = str(os.environ.get(dsn_env) or "").strip()
        if not dsn:
            raise SystemExit(f"{dsn_env} is missing")
        source_connection = sqlite3.connect(
            f"file:{args.source_sqlite.resolve().as_posix()}?mode=ro",
            uri=True,
        )
        source_connection.row_factory = sqlite3.Row
        from psycopg import connect
        from psycopg.rows import dict_row

        target_connection = connect(dsn, row_factory=dict_row)
        owned_connections.extend([source_connection, target_connection])
        source_adapter = SQLiteDurableSourceAdapter(
            source_connection,
            necessary_conflicts=_load_necessary_conflicts(args.necessary_conflicts_json),
        )
        target_adapter = PostgresDurableTargetAdapter(target_connection)

    try:
        result = run_durable_delta(source_adapter, target_adapter)
        report = asdict(result)
        if args.json_out is not None:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        print(
            "phase9 durable delta "
            f"target={args.target} applied_rows={result.applied_rows} "
            f"manifest_writes={result.manifest_writes} total_writes={result.total_writes}"
        )
        return 0
    finally:
        for connection in reversed(owned_connections):
            connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
