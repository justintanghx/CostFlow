"""Emit fail-closed evidence before normalizing off-process payment details."""

from __future__ import annotations

import argparse
import hashlib
import json
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row


def collect_off_process_preflight(dsn: str) -> dict[str, Any]:
    with Connection.connect(dsn, row_factory=dict_row) as conn:
        rows = conn.execute(
            """select id,coalesce(is_deleted,0) as is_deleted,
                      coalesce(raw_json::jsonb->>'source_batch_id','') as source_batch_id
               from cloud_off_process_cost order by id"""
        ).fetchall()
    identity = [
        {
            "id": str(row.get("id") or ""),
            "is_deleted": int(row.get("is_deleted") or 0),
            "source_batch_id": str(row.get("source_batch_id") or ""),
        }
        for row in rows
    ]
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    return {
        "schema_version": "off_process_preflight.v1",
        "total": len(identity),
        "active": sum(item["is_deleted"] == 0 for item in identity),
        "deleted": sum(item["is_deleted"] != 0 for item in identity),
        "batch_ids": sorted(
            {item["source_batch_id"] for item in identity if item["source_batch_id"]}
        ),
        "identity_sha256": hashlib.sha256(encoded).hexdigest(),
        "ready": not identity,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn", required=True)
    args = parser.parse_args()
    evidence = collect_off_process_preflight(args.dsn)
    print(json.dumps(evidence, ensure_ascii=False, sort_keys=True))
    return 0 if evidence["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
