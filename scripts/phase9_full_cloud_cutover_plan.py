#!/usr/bin/env python3
"""Build a hash-bound, read-only 2.2.2 full-cloud cutover plan."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from costflow.services.full_cloud_cutover import (  # noqa: E402
    build_cutover_plan,
    load_table_policy,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-sqlite", type=Path, required=True)
    parser.add_argument("--source-sha256", required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--json-out", type=Path, required=True)
    args = parser.parse_args(argv)

    plan = build_cutover_plan(
        args.source_sqlite,
        expected_sha256=args.source_sha256,
        policy=load_table_policy(args.policy),
    )
    args.json_out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.write_text(
        json.dumps(plan.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(args.json_out)
    if not plan.ready:
        for issue in plan.blocking_issues:
            print(f"BLOCKED: {issue}", file=sys.stderr)
        return 2
    print(
        f"READY: {plan.table_count} local tables classified; target actions remain operator-gated"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
