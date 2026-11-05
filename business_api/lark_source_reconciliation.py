"""Reconcile Lark versions inside the existing source transaction and write fence."""
from collections import defaultdict
from dataclasses import replace

from .lark_source_identity import (
    CONFLICT,
    LARK_SOURCES,
    TIMES,
    business_signature,
    coalesce_lark_parents,
    raw_values,
    request_number,
    select_version,
    source_versions,
)
from .source_identity import record_id_for_key
from .source_import_changes import _flow_raw_json_payload, plan_source_import_changes


async def protected_lark_keys(cur, rows, *, org_id):
    """Preserve decisions/references in place; never guess how to merge them."""
    if not rows:
        return set()
    by_id = {record_id_for_key(row["record_key"]): row["record_key"] for row in rows}
    keys, ids = list(by_id.values()), list(by_id)
    protected = set()
    await cur.execute('''select record_id from cell_state where org_id=%s
        and record_id=any(%s::bigint[]) and (coalesce(is_user_modified,0)=1 or coalesce(is_deleted,0)=1)
        union select record_id from split_rows where org_id=%s and record_id=any(%s::bigint[])
        and (coalesce(is_user_modified,0)=1 or coalesce(is_deleted,0)=1)
        union select record_id from business_financial_ledger_flags where org_id=%s
        and record_id=any(%s::bigint[])''', (org_id, ids, org_id, ids, org_id, ids))
    protected.update(by_id[row["record_id"]] for row in await cur.fetchall())
    await cur.execute('''select record_key from business_retained_flow_recognition
        where org_id=%s and record_key=any(%s::text[])''', (org_id, keys))
    protected.update(row["record_key"] for row in await cur.fetchall())
    references = {str(record_id): key for record_id, key in by_id.items()}
    references.update({key: key for key in keys})
    await cur.execute('''select record_key,row_id,record_id from split_rows where org_id=%s
        and (record_key=any(%s::text[]) or record_id=any(%s::bigint[]))
        union select record_key,row_id,record_id from business_flow_projection_leaf_rows
        where org_id=%s and record_key=any(%s::text[])''', (org_id, keys, ids, org_id, keys))
    for row in await cur.fetchall():
        key = row["record_key"] if row["record_key"] in references else by_id.get(row["record_id"])
        if key:
            references[row["row_id"]] = key
    # Persisted split IDs still own references when their projection is absent.
    await cur.execute('''select row_id from cloud_contract_row_overrides
        where org_id=%s and row_id=any(%s::text[])
        union select row_id from business_financial_ledger_comparisons
        where org_id=%s and row_kind='flow' and row_id=any(%s::text[]) and line_refs<>'[]'::jsonb''',
        (org_id, list(references), org_id, list(references)))
    protected.update(references[row["row_id"]] for row in await cur.fetchall())
    for table in ("business_audit_history", "business_adjustment_history", "business_conflict_history"):
        # These retained legacy tables belong to the fixed local organization.
        await cur.execute(f'''select reference_key,payload->>'record_key' as record_key,
            payload->>'record_id' as record_id,payload->>'row_id' as row_id from {table}
            where reference_key=any(%s::text[]) or payload->>'record_key'=any(%s::text[])
               or payload->>'record_id'=any(%s::text[]) or payload->>'row_id'=any(%s::text[])''',
            (list(references), keys, list(map(str, ids)), list(references)))
        for row in await cur.fetchall():
            protected.update(references[value] for value in row.values() if value in references)
    await cur.execute("select actions from business_edit_history where org_id=%s", (org_id,))
    for row in await cur.fetchall():
        pending = [row["actions"]]
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                pending.extend(value.values())
            elif isinstance(value, list):
                pending.extend(value)
            elif isinstance(value, (str, int)) and str(value) in references:
                protected.add(references[str(value)])
    return protected


async def reconcile_lark_import(cur, body, changes, *, org_id, lock_rows=True, refresh_context=None):
    if body.source_key not in LARK_SOURCES:
        return changes, [], []
    # The retained source schema/RLS is explicitly single-organization. Never
    # let a foreign org context write the default-local collection.
    if org_id != "local":
        from .repository import MutationRejected
        raise MutationRejected(403, "source_organization_mismatch", "Source organization is not authorized")
    # Preserve the original fallback raw payload before binding the trusted
    # source key; otherwise unchanged legacy input gets a different hash.
    submitted = [{**row, "source_key": body.source_key,
        "raw_json": _flow_raw_json_payload(row.get("raw_json"), row)} for row in body.rows]
    from .currency import normalize_currency_mapping

    generation_ordered = refresh_context is not None
    if generation_ordered:
        from .source_refresh import ValidatedRefresh

        if (not isinstance(refresh_context, ValidatedRefresh)
                or refresh_context.lease.source_key != body.source_key
                or body.import_mode != "incremental"):
            raise ValueError("invalid internal collection context")
    for row in submitted:
        for version in source_versions(row, strict_batch=generation_ordered):
            normalize_currency_mapping(version)
    incoming = coalesce_lark_parents(submitted, canonical_keys=False, strict_batch=generation_ordered)
    numbers = sorted({request_number(row.get("request_no")) for row in incoming} - {""})
    incoming_keys = {str(row.get("record_key") or "").strip() for row in incoming} - {""}
    # Set subqueries keep large membership probes hashable under this OR,
    # avoiding per-row array scans without changing the locked source rows.
    await cur.execute('''select * from source_transactions where org_id=%s and (
          (source_key=any(%s::text[]) and lower(btrim(request_no)) in (select unnest(%s::text[])))
          or record_key in (select unnest(%s::text[]))
          or (source_key=%s and record_key in (select unnest(%s::text[]))))
        order by source_key,record_key''' + (" for update" if lock_rows else ""),
        (org_id, sorted(LARK_SOURCES), numbers, sorted(incoming_keys), body.source_key, changes.removed_keys))
    existing = [dict(row) for row in await cur.fetchall()]
    grouped = defaultdict(list)
    for row in existing:
        grouped[request_number(row.get("request_no"))].append(row)
    protected = await protected_lark_keys(cur, existing, org_id=org_id)
    owners = {row["record_key"]: row for row in existing if row["source_key"] == body.source_key}
    foreign_keys = {row["record_key"] for row in existing if row["source_key"] != body.source_key}
    key_numbers = defaultdict(set)
    for row in incoming:
        key_numbers[str(row.get("record_key") or "").strip()].add(request_number(row.get("request_no")))
    accepted, conflicts, mappings = [], [], []
    removed = set(changes.removed_keys)
    for candidate in incoming:
        number = request_number(candidate.get("request_no"))
        key = str(candidate.get("record_key") or "").strip()
        owner = owners.get(key)
        if key in foreign_keys or len(key_numbers[key]) > 1 or (owner is not None and request_number(owner.get("request_no")) != number):
            removed.discard(key)
            conflicts.append({"request_no": number, "reason": "physical_key_owned_by_another_parent", "record_keys": [key]})
            continue
        if not number:
            accepted.append(candidate)
            continue
        old = grouped[number]
        active = [row for row in old if not row.get("is_deleted")]
        old_keys = {row["record_key"] for row in old}
        live_keys = {row["record_key"] for row in active}
        reason = ""
        if CONFLICT in raw_values(candidate):
            reason = "source_version_ambiguous"
        elif any(row["source_key"] != body.source_key for row in old):
            reason = "cross_source_parent_requires_mapping"
        elif old and not active and old_keys & protected:
            reason = "deleted_parent_requires_review"
        elif len(live_keys & protected) > 1:
            reason = "multiple_protected_parents"
        elif generation_ordered and old and not active:
            reason = "deleted_parent_requires_review"
        elif generation_ordered and len(old) > 1:
            reason = "multiple_historical_parents_require_review"
        versions = source_versions(candidate, strict_batch=generation_ordered)
        evidence = {business_signature(row) for row in versions}
        if not reason and not generation_ordered:
            for prior in active or old:
                prior_times, next_times = raw_values(prior).get(TIMES, {}), raw_values(candidate).get(TIMES, {})
                if any(prior_times.values()) and any(next_times.values()):
                    temporal_winner = select_version([prior, candidate])
                    if temporal_winner is None or (temporal_winner is prior and prior_times != next_times):
                        reason = "stale_or_unordered_source_version"
                        break
                # An original row present in this export proves continuity even
                # when the old transformer discarded its timestamps.
                if business_signature(prior) in evidence:
                    continue
                winner = select_version([prior, candidate])
                if winner is None or business_signature(winner) != business_signature(candidate):
                    reason = "stale_or_unordered_source_version"
                    break
        if reason:
            removed.difference_update(old_keys)
            conflicts.append({"request_no": number, "reason": reason, "record_keys": sorted(old_keys)})
            continue
        if old:
            available = active or old
            survivors = [row for row in available if row["record_key"] in protected] or available
            survivor = min(survivors, key=lambda row: (row["record_key"] != candidate["record_key"], row["record_key"]))
            candidate = {**candidate, "record_key": survivor["record_key"],
                         "source_record_id": survivor["source_record_id"]}
            aliases = live_keys - {survivor["record_key"]}
            removed.difference_update(old_keys)
            removed.update(aliases)
            if aliases:
                mappings.append({"request_no": number, "retained_key": survivor["record_key"],
                    "retired_keys": sorted(aliases), "reason": "same_lark_parent_source_versions"})
        accepted.append(candidate)
    # Snapshot absence cannot silently erase an existing manual decision.
    held_removals = defaultdict(list)
    numbers_by_key = {row["record_key"]: request_number(row.get("request_no")) for row in existing}
    for key in sorted(removed & protected):
        removed.remove(key)
        held_removals[numbers_by_key.get(key, "")].append(key)
    for number, keys in held_removals.items():
        conflicts.append({"request_no": number, "reason": "protected_snapshot_removal", "record_keys": keys})
    # This same transaction already locked every submitted key and possible
    # surviving parent. Reuse those values, retaining the full content comparison.
    planned = await plan_source_import_changes(cur,
        body.model_copy(update={"rows": accepted, "import_mode": "incremental"}), existing_rows=existing)
    inventory = getattr(body, "inventory", None)
    unchanged = max(0, len(inventory.items) - len(body.rows)) if inventory is not None else 0
    return replace(planned, removed_keys=sorted(removed),
        accepted_count=unchanged + planned.accepted_count), conflicts, mappings
