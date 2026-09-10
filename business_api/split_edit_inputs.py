"""Editable split inputs and their automatic mode, separate from raw source fields."""

from __future__ import annotations

import json

from .leaf_cell_overrides import LEAF_EDIT_FIELDS
from .repository import MutationRejected

SPLIT_INPUT_FIELDS = (
    "recognized_project_id", "recognized_project_state", "recognized_project_name",
    "recognized_cost_code", "recognized_cost_code_state", "recognized_cost_code_desc",
    "split_amount", "is_user_modified", "is_deleted",
)
SPLIT_EDIT_FIELDS = {"recognized_project_name", "recognized_cost_code", "split_amount"} | LEAF_EDIT_FIELDS


def projection_materialization(row):
    raw = row.get("raw_json") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return False
    return isinstance(raw, dict) and raw.get("materialized_from") == "flow_projection"


def automatic_materialization(row):
    return not row.get("is_user_modified") and not row.get("is_deleted") and projection_materialization(row)


async def require_current_automatic_source(cur, rows, *, org_id):
    """Check automatic input while the mutation holds its source/record guards."""
    identities = {(row.get("source_key"), row.get("record_key")) for row in rows}
    if len(identities) != 1 or any(row.get("org_id") != org_id for row in rows):
        raise MutationRejected(409, "split_automatic_input_unavailable",
                               "the automatic split changed; refresh and retry")
    source_key, record_key = next(iter(identities))
    await cur.execute(
        """select source_batch_id from source_transactions
        where org_id=%s and source_key=%s and record_key=%s
          and coalesce(is_deleted,0)=0""", (org_id, source_key, record_key),
    )
    source = await cur.fetchone()
    if source is None:
        raise MutationRejected(404, "entity_not_found", "flow record is unavailable")
    # A source import commits before its flow job. Row OCC can still match the
    # old leaf, so never freeze that leaf's old amount into a manual input.
    # Match the existing NULL-safe coverage rule; no global job barrier is needed.
    if any(row.get("source_batch_id") != source["source_batch_id"] for row in rows):
        raise MutationRejected(409, "split_projection_pending",
                               "source projections are updating; refresh and retry")


async def automatic_input(cur, body, user):
    await cur.execute(
        """select * from business_flow_projection_leaf_rows
        where org_id=%s and row_id=%s and is_leaf""", (user.org_id, body.entity_id),
    )
    rows = [dict(row) for row in await cur.fetchall()]
    if len(rows) != 1:
        raise MutationRejected(409, "split_automatic_input_unavailable",
                               "the automatic split changed; refresh and retry")
    row = rows[0]
    if row.get("is_user_modified"):
        raise MutationRejected(409, "split_projection_pending",
                               "the restored automatic split is still being published; retry after refresh")
    await require_current_automatic_source(cur, rows, org_id=user.org_id)
    return {**{key: row.get(key) for key in SPLIT_INPUT_FIELDS},
            "is_user_modified": 0, "is_deleted": 0}


async def prepare_split_input(cur, body, user):
    """Refresh a dormant materialization before a new forward field edit.

    Revisions stay attached to the physical input row. Only the already
    published automatic input values are refreshed; source fields are untouched.
    History restoration deliberately bypasses this forward-only preparation.
    """
    from psycopg import sql

    from .postgres_mutations import _descriptor_field_key, _materialize_automatic_projection_tree

    if body.entity_type == "split_row" and body.operation == "insert":
        from .split_creation import prepare_split_creation

        prepared = await prepare_split_creation(cur, body, user)
        return prepared["materialized_ids"]
    if body.entity_type == "split_row" and body.operation == "delete":
        await cur.execute("select row_id from split_rows where org_id=%s and row_id=%s", (user.org_id, body.entity_id))
        if await cur.fetchone() is None:
            await _materialize_automatic_projection_tree(cur, body, row_id=body.entity_id, allow_parent=True)
            await cur.execute("select row_id from split_rows where org_id=%s and record_id=(select record_id from split_rows where org_id=%s and row_id=%s)",
                              (user.org_id, user.org_id, body.entity_id))
            return [row["row_id"] for row in await cur.fetchall()]
        return

    split_edit = body.entity_type == "split_row" and body.operation == "update" and _descriptor_field_key(body) in SPLIT_EDIT_FIELDS
    assignment = body.entity_type == "contract_row_override" and body.operation == "upsert"
    if not split_edit and not assignment:
        return
    await cur.execute("select * from split_rows where org_id=%s and row_id=%s for update",
                      (user.org_id, body.entity_id))
    row = dict(await cur.fetchone() or {})
    if not automatic_materialization(row):
        return
    values = await automatic_input(cur, body, user)
    await cur.execute(
        sql.SQL("update split_rows set {} where org_id=%s and row_id=%s").format(
            sql.SQL(",").join(sql.SQL("{}=%s").format(sql.Identifier(key)) for key in values),
        ), (*values.values(), user.org_id, body.entity_id),
    )
