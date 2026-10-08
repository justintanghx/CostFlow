"""Editable split inputs and their automatic mode, separate from raw source fields."""

from __future__ import annotations

import json
import re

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


def retired_automatic_alias(row):
    from .source_identity import record_id_for_key

    raw = row.get("raw_json") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return False
    marker = raw.get("superseded_by_projection") if isinstance(raw, dict) else None
    row_id = str(row.get("row_id") or "")
    prefix, separator, suffix = row_id.partition("-")
    record_key = str(row.get("record_key") or "")
    overrides = row.get("leaf_overrides_json") or {}
    if isinstance(overrides, str):
        try:
            overrides = json.loads(overrides)
        except (TypeError, ValueError):
            return False
    return bool(row.get("is_deleted") and not row.get("is_user_modified")
        and overrides == {} and not row.get("has_manual_contract_override")
        and all(str(row.get(field) or "") not in {"user", "manual_override"}
                for field in ("recognized_project_state", "recognized_cost_code_state"))
        and isinstance(marker, dict) and marker.get("materialized_from") == "flow_projection"
        and marker.get("source_key") and marker.get("record_key") == record_key
        and record_key and record_id_for_key(record_key) == row.get("record_id")
        and isinstance(marker.get("output_revision"), int) and marker["output_revision"] > 0
        and separator and prefix.isdigit() and int(prefix) != row.get("record_id")
        and re.fullmatch(r"L[123](?:-\d+)*", suffix)
        and marker.get("row_id") == f"{row['record_id']}-{suffix}")


def superseded_legacy_automatic_rows(rows, sources):
    """Identify migrated automatic trees already replaced by a bound materialization.

    Identity migration retains historic row ids for audit. A first edit of the
    new automatic tree must not reactivate those dormant inputs. Require a full
    automatic component and an exact numeric-id/suffix/parentage counterpart;
    amount or display-label similarity never establishes replacement identity.
    Durable user topology, tombstones and row overrides remain untouched.
    """
    from .source_identity import record_id_for_key

    identities = {(record_id_for_key(str(source.get("record_key") or "")),
                   str(source.get("record_key") or "")): str(source.get("source_key") or "")
                  for source in sources}
    by_id = {str(row.get("row_id") or ""): row for row in rows}
    children = {}
    for row in rows:
        children.setdefault(str(row.get("parent_row_id") or ""), []).append(row)

    def mapping(value):
        try:
            return json.loads(value) if isinstance(value, str) else value or {}
        except (TypeError, ValueError):
            return None

    def replacement(row, prefix, record_id, record_key, source_key):
        row_id = str(row.get("row_id") or "")
        if (not row_id.startswith(prefix + "-")
                or not re.fullmatch(r"L[123](?:-\d+)*", row_id[len(prefix) + 1:])
                or row.get("is_user_modified") or row.get("is_deleted")
                or mapping(row.get("raw_json")) != {}
                or mapping(row.get("leaf_overrides_json")) != {}
                or row.get("has_manual_contract_override")
                or str(row.get("recognized_project_state") or "") in {"user", "manual_override"}
                or str(row.get("recognized_cost_code_state") or "") in {"user", "manual_override"}
                or int(row.get("record_id") or 0) != record_id
                or str(row.get("record_key") or "") != record_key):
            return None
        target_id = str(record_id) + row_id[len(prefix):]
        target = by_id.get(target_id)
        if target is None:
            return None
        provenance = mapping(target.get("raw_json"))
        if (not isinstance(provenance, dict) or provenance.get("materialized_from") != "flow_projection"
                or provenance.get("source_key") != source_key or provenance.get("record_key") != record_key
                or not isinstance(provenance.get("output_revision"), int) or provenance["output_revision"] <= 0
                or int(target.get("record_id") or 0) != record_id
                or str(target.get("record_key") or "") != record_key
                or any(row.get(field) != target.get(field) for field in
                       ("level", "sort_order", "project_name", "cost_code"))):
            return None
        parent = str(row.get("parent_row_id") or "")
        mapped_parent = str(record_id) + parent[len(prefix):] if parent.startswith(prefix + "-") else parent
        return target_id if mapped_parent == str(target.get("parent_row_id") or "") else None

    superseded = set()
    for root in children.get("", ()):
        record_id, record_key = int(root.get("record_id") or 0), str(root.get("record_key") or "")
        source_key = identities.get((record_id, record_key))
        prefix, separator, _suffix = str(root.get("row_id") or "").partition("-")
        if not source_key or not separator or not prefix.isdigit() or int(prefix) == record_id:
            continue
        component, pending = [], [root]
        seen = set()
        while pending:
            row = pending.pop()
            row_id = str(row.get("row_id") or "")
            if row_id in seen:
                break
            seen.add(row_id)
            component.append(row)
            pending.extend(children.get(row_id, ()))
        else:
            if all(replacement(row, prefix, record_id, record_key, source_key) is not None for row in component):
                superseded.update(str(row["row_id"]) for row in component)
    return superseded


async def retire_superseded_automatic_inputs(cur, *, org_id, record_id, record_key):
    """Retain proven obsolete automatic ids as audit-only rows in the edit transaction.

    Freeze the replacement while both topologies still match, so later user
    deletion, insertion or reordering cannot reactivate the historic alias.
    This is separate from a user tombstone and never changes raw source fields.
    """
    await cur.execute("""select source_key,record_key from source_transactions
        where org_id=%s and record_key=%s and coalesce(is_deleted,0)=0""", (org_id, record_key))
    sources = [dict(row) for row in await cur.fetchall()]
    if len(sources) != 1:
        return set()
    await cur.execute("""select selected.*,
        exists(select 1 from cloud_contract_row_overrides assignment
               where assignment.org_id=selected.org_id and assignment.row_id=selected.row_id
                 and coalesce(assignment.is_deleted,0)=0) as has_manual_contract_override
        from split_rows selected where selected.org_id=%s
          and (selected.record_id=%s or selected.record_key=%s)
        order by selected.row_id for update of selected""", (org_id, record_id, record_key))
    rows = [dict(row) for row in await cur.fetchall()]
    superseded = superseded_legacy_automatic_rows(rows, sources)
    by_id = {row["row_id"]: row for row in rows}
    for row_id in sorted(superseded):
        target_id = str(record_id) + row_id[row_id.index("-"):]
        provenance = by_id[target_id]["raw_json"]
        provenance = json.loads(provenance) if isinstance(provenance, str) else provenance
        marker = {"superseded_by_projection": {**provenance, "row_id": target_id}}
        await cur.execute("""update split_rows set is_deleted=1,deleted_at=now(),
            updated_at=extract(epoch from now()),revision=revision+1,raw_json=%s
            where org_id=%s and row_id=%s""", (json.dumps(marker), org_id, row_id))
    return superseded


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

    if body.entity_type in {"split_row", "contract_row_override"}:
        await cur.execute("select * from split_rows where org_id=%s and row_id=%s for update",
                          (user.org_id, body.entity_id))
        existing = dict(await cur.fetchone() or {})
        if retired_automatic_alias(existing):
            raise MutationRejected(409, "split_row_superseded", "this historic split was replaced; refresh before editing")
        if existing:
            await retire_superseded_automatic_inputs(cur, org_id=user.org_id,
                record_id=existing["record_id"], record_key=existing["record_key"])

    if body.entity_type == "split_row" and body.operation == "insert":
        from .split_creation import prepare_split_creation

        prepared = await prepare_split_creation(cur, body, user)
        await retire_superseded_automatic_inputs(cur, org_id=user.org_id,
            record_id=int(body.payload["record_id"]), record_key=prepared["record_key"])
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


AMOUNT_OVERRIDE_KEY = "__split_amount_manual_v1"

def amount_override_mode(row):
    """Unknown historical intent stays protected; only a boolean is authoritative."""
    if not row.get("is_user_modified"):
        return False
    overrides = row.get("leaf_overrides_json") or {}
    if isinstance(overrides, str):
        try:
            overrides = json.loads(overrides)
        except (TypeError, ValueError):
            return None
    if not isinstance(overrides, dict):
        return None
    mode = overrides.get(AMOUNT_OVERRIDE_KEY)
    return mode if type(mode) is bool else None

def record_amount_override_mode(row, field):
    """Initialize provenance only from a known automatic materialization."""
    overrides = json.loads(row.get("leaf_overrides_json") or "{}")
    if field == "split_amount":
        overrides[AMOUNT_OVERRIDE_KEY] = True
    elif automatic_materialization(row):
        overrides[AMOUNT_OVERRIDE_KEY] = False
    return json.dumps(overrides, ensure_ascii=False, sort_keys=True)
