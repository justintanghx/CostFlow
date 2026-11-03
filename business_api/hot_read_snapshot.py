"""Pin the current relation generation before a repeatable-read snapshot.

ACCESS SHARE permits ordinary edits. It only prevents a candidate's brief DDL
promotion from crossing an existing reader; background promotion yields instead.
Keep the rollout flag enabled on every reader process once promotion is enabled.
"""

import os

from psycopg import sql

HOT_TABLES = (
    "source_transactions",
    "business_flow_projection_leaf_rows",
    "business_flow_leaf_financial_fingerprints",
    "business_source_content_fingerprints",
    "business_source_fingerprint_rows",
)
FEATURE = "BUSINESS_API_LARK_HOT_PROMOTION_ENABLED"


def require_hot_promotion():
    if os.environ.get(FEATURE, "0") != "1":
        raise ValueError("api_hot_promotion_disabled")


def _statement(schema):
    return sql.SQL("lock table {} in access share mode").format(
        sql.SQL(",").join(
            sql.SQL("only {}").format(
                sql.Identifier(schema, name) if schema else sql.Identifier(name)
            )
            for name in HOT_TABLES
        )
    )


def protect_hot_snapshot(cursor, *, schema=None):
    if os.environ.get(FEATURE, "0") == "1":
        cursor.execute(_statement(schema))


async def protect_hot_snapshot_async(cursor, *, schema=None):
    if os.environ.get(FEATURE, "0") == "1":
        await cursor.execute(_statement(schema))
