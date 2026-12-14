"""Upgrade persisted vendor match keys with Python's exact casefold semantics."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from typing import Any

from .vendor_supplier_jobs import (
    VENDOR_RESOLUTION_COVERAGE_SQL,
    _effective_vendor_match_key,
    validate_vendor_resolution_coverage,
)

RECEIPT_SCHEMA = "costflow.vendor_match_key_upgrade.v1"
MATCH_KEY_ALGORITHM = "python.str.casefold.v1"


def _match_key_updates(
    rows: list[dict[str, Any]],
) -> list[tuple[str, str, str, str]]:
    return [
        (
            _effective_vendor_match_key(
                row.get("recognized_vendor_name"),
                row.get("raw_payee"),
                row.get("recognition_schema_version"),
            ),
            str(row["org_id"]),
            str(row["source_key"]),
            str(row["record_key"]),
        )
        for row in rows
    ]


def upgrade_vendor_match_keys(
    dsn: str,
    *,
    batch_size: int = 1000,
) -> dict[str, Any]:
    """Backfill and verify every persisted key under one table-write lock."""
    clean_dsn = str(dsn or "").strip()
    if not clean_dsn:
        raise ValueError("BUSINESS_DB_DSN is required")
    clean_batch_size = max(1, min(int(batch_size), 5000))

    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(clean_dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "lock table business_vendor_resolution_rows in share row exclusive mode"
            )
            updated_count = 0
            while True:
                cur.execute(
                    """
                    select org_id,source_key,record_key,recognized_vendor_name,raw_payee,recognition_schema_version
                    from business_vendor_resolution_rows
                    where effective_match_key is null
                    order by org_id,source_key,record_key
                    limit %s
                    """,
                    (clean_batch_size,),
                )
                batch = [dict(row) for row in cur.fetchall()]
                if not batch:
                    break
                updates = _match_key_updates(batch)
                cur.executemany(
                    """
                    update business_vendor_resolution_rows
                    set effective_match_key=%s,updated_at=now()
                    where org_id=%s and source_key=%s and record_key=%s
                      and effective_match_key is null
                    """,
                    updates,
                )
                updated_count += len(updates)

            digest = hashlib.sha256()
            mismatch_count = 0
            null_count = 0
            verified_row_count = 0
            last_identity: tuple[str, str, str] | None = None
            while True:
                if last_identity is None:
                    cur.execute(
                        """
                        select org_id,source_key,record_key,recognized_vendor_name,
                               raw_payee,recognition_schema_version,effective_match_key
                        from business_vendor_resolution_rows
                        order by org_id,source_key,record_key
                        limit %s
                        """,
                        (clean_batch_size,),
                    )
                else:
                    cur.execute(
                        """
                        select org_id,source_key,record_key,recognized_vendor_name,
                               raw_payee,recognition_schema_version,effective_match_key
                        from business_vendor_resolution_rows
                        where (org_id,source_key,record_key)>(%s,%s,%s)
                        order by org_id,source_key,record_key
                        limit %s
                        """,
                        (*last_identity, clean_batch_size),
                    )
                batch = [dict(row) for row in cur.fetchall()]
                if not batch:
                    break
                for row in batch:
                    expected = _effective_vendor_match_key(
                        row.get("recognized_vendor_name"),
                        row.get("raw_payee"),
                        row.get("recognition_schema_version"),
                    )
                    observed = row.get("effective_match_key")
                    if observed is None:
                        null_count += 1
                    if observed != expected:
                        mismatch_count += 1
                    digest.update(
                        json.dumps(
                            [
                                row.get("org_id"),
                                row.get("source_key"),
                                row.get("record_key"),
                                expected,
                                observed,
                            ],
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ).encode("utf-8")
                    )
                    digest.update(b"\n")
                verified_row_count += len(batch)
                tail = batch[-1]
                last_identity = (
                    str(tail["org_id"]),
                    str(tail["source_key"]),
                    str(tail["record_key"]),
                )
            if null_count or mismatch_count:
                raise RuntimeError(
                    "vendor match-key upgrade verification failed: "
                    f"null_count={null_count}, mismatch_count={mismatch_count}"
                )
            cur.execute(VENDOR_RESOLUTION_COVERAGE_SQL, ("local",))
            coverage_row = cur.fetchone()
            if coverage_row is None:
                raise RuntimeError("vendor resolution coverage readback is unavailable")
            resolution_coverage = validate_vendor_resolution_coverage(
                dict(coverage_row)
            )

    return {
        "schema": RECEIPT_SCHEMA,
        "algorithm": MATCH_KEY_ALGORITHM,
        "batch_size": clean_batch_size,
        "legacy_null_count": updated_count,
        "updated_count": updated_count,
        "verified_row_count": verified_row_count,
        "remaining_null_count": null_count,
        "mismatch_count": mismatch_count,
        "verification_sha256": digest.hexdigest(),
        "resolution_coverage": {
            **resolution_coverage,
            "authority": "active_leaf_source_identity",
            "verified": True,
        },
        "verified": True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=os.environ.get("BUSINESS_DB_DSN", ""))
    parser.add_argument("--batch-size", type=int, default=1000)
    args = parser.parse_args(argv)
    receipt = upgrade_vendor_match_keys(args.dsn, batch_size=args.batch_size)
    print(json.dumps(receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
