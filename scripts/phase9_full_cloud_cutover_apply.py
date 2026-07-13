#!/usr/bin/env python3
"""Plan or apply the journaled 2.2.2 SQLite-to-PostgreSQL authority cutover."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from costflow.services.full_cloud_cutover import (  # noqa: E402
    TablePolicy,
    cutover_policy_sha256,
    load_table_policy,
    verify_cutover_bundle,
)
from costflow.services.full_cloud_cutover_apply import (  # noqa: E402
    CutoverApplyPlan,
    CutoverTargetAdapter,
    TargetTableSchema,
    apply_cutover_plan,
    build_cutover_apply_plan,
)
from costflow.services.postgres_cutover_target import (  # noqa: E402
    PostgresCutoverTargetAdapter,
    load_target_schemas,
)

TARGET_DSN_ENV = {
    "shadow": "PHASE9_SHADOW_DB_DSN",
    "staging": "PHASE9_STAGING_DB_DSN",
    "prod": "PHASE9_PROD_DB_DSN",
}


def _target_tables(manifest_path: Path) -> tuple[str, ...]:
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    tables = payload.get("tables") if isinstance(payload, dict) else None
    if not isinstance(tables, list):
        raise ValueError("cutover manifest tables must be an array")
    result: list[str] = []
    for entry in tables:
        if not isinstance(entry, dict) or entry.get("upload") is not True:
            continue
        target_table = str(entry.get("target_table") or "").strip()
        if not target_table:
            raise ValueError("uploadable cutover table has no target_table")
        result.append(target_table)
    if len(result) != len(set(result)):
        raise ValueError("cutover manifest contains duplicate target tables")
    return tuple(result)


def _write_report(
    path: Path,
    *,
    target: str,
    plan: CutoverApplyPlan,
    result: dict[str, Any] | None = None,
) -> None:
    payload: dict[str, Any] = {
        "target": target,
        "plan": plan.to_dict(),
        "applied": result is not None,
    }
    if result is not None:
        payload["result"] = result
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _open_target_connection(target: str) -> Any:
    dsn_env = TARGET_DSN_ENV[target]
    dsn = str(os.environ.get(dsn_env) or "").strip()
    if not dsn:
        raise SystemExit(f"{dsn_env} is missing")
    from psycopg import connect
    from psycopg.rows import dict_row

    return connect(dsn, row_factory=dict_row)


def _verified_policy(
    *,
    manifest_path: Path,
    source_sha256: str,
    policy_path: Path,
) -> dict[str, TablePolicy]:
    policy = load_table_policy(policy_path)
    verification = verify_cutover_bundle(
        manifest_path,
        expected_source_sha256=source_sha256,
        expected_policy_sha256=cutover_policy_sha256(policy),
        expected_policy=policy,
    )
    if not verification.ok:
        raise ValueError(
            "cutover bundle verification failed before target connection: "
            + "; ".join(verification.issues)
        )
    return policy


def main(
    argv: list[str] | None = None,
    *,
    target_connection: Any | None = None,
    target_adapter: CutoverTargetAdapter | None = None,
    target_schemas: dict[str, TargetTableSchema] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--source-sha256", required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--authoritative-org-id", required=True)
    parser.add_argument("--target", choices=tuple(TARGET_DSN_ENV), default="shadow")
    parser.add_argument("--json-out", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--cutover-run-id")
    parser.add_argument("--operator-identity")
    parser.add_argument("--i-understand-production", action="store_true")
    args = parser.parse_args(argv)

    source_sha256 = str(args.source_sha256 or "").strip().lower()
    policy = _verified_policy(
        manifest_path=args.manifest,
        source_sha256=source_sha256,
        policy_path=args.policy,
    )
    if args.target == "prod" and args.apply and not args.i_understand_production:
        raise SystemExit("production cutover requires --i-understand-production")
    if args.apply and (not args.cutover_run_id or not args.operator_identity):
        raise SystemExit("--apply requires --cutover-run-id and --operator-identity")
    if target_adapter is not None and not args.apply:
        raise ValueError("target_adapter is valid only with --apply")

    owned_connection = False
    connection = target_connection
    try:
        if target_schemas is None:
            if connection is None:
                connection = _open_target_connection(args.target)
                owned_connection = True
            target_schemas = load_target_schemas(connection, _target_tables(args.manifest))
        plan = build_cutover_apply_plan(
            args.manifest,
            expected_source_sha256=source_sha256,
            expected_policy=policy,
            target_schemas=target_schemas,
            authoritative_org_id=args.authoritative_org_id,
        )
        _write_report(args.json_out, target=args.target, plan=plan)
        if not plan.ready:
            for issue in plan.issues:
                print(f"BLOCKED: {issue}", file=sys.stderr)
            return 2
        if not args.apply:
            print(
                f"READY: target={args.target} tables={len(plan.tables)}; "
                "no target rows were changed"
            )
            return 0

        if target_adapter is None:
            if connection is None:
                connection = _open_target_connection(args.target)
                owned_connection = True
            target_adapter = PostgresCutoverTargetAdapter(
                connection,
                authoritative_org_id=args.authoritative_org_id,
            )
        result = apply_cutover_plan(
            plan,
            target_adapter,
            cutover_run_id=args.cutover_run_id,
            operator_identity=args.operator_identity,
        )
        result_payload = asdict(result)
        _write_report(
            args.json_out,
            target=args.target,
            plan=plan,
            result=result_payload,
        )
        print(
            f"COMMITTED: target={args.target} run={result.cutover_run_id} "
            f"tables={len(result.tables)}"
        )
        return 0
    finally:
        if owned_connection:
            connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
