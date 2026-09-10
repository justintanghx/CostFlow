"""Successful zero-leaf publications retain source coverage without inventing a leaf.

These small proofs belong to durable business job outputs, not diagnostic logs.
Job retention must preserve a source's current proof just as it preserves its
other authoritative publication outputs.
"""

from .authority_jobs import _hash
from .source_identity import record_id_for_key
from .split_edit_inputs import retired_automatic_alias

SOURCE_FINGERPRINT_FIELDS = (
    "source_key record_key flow_type request_no status desc_project has_attachment url attachment_count "
    "desc_reason desc_details desc_cost_code sw_cost_code payer payee amount flow_split_amount sw_split_amount "
    "d_door_numbers fg_door_numbers desc_project_addr sw_project_addr split_row_type split_basis remark "
    "source_sheet source_row source_record_id raw_json"
).split()


def _candidate_query(org_id, source_records=None, source_key=""):
    scope = ""
    prefix = ""
    params = [org_id]
    if source_records is not None:
        prefix = "with selected(source_key,record_key) as (select * from unnest(%s::text[], %s::text[])) "
        scope = "and (source.source_key,source.record_key) in (select * from selected)"
        params = [[item[0] for item in source_records], [item[1] for item in source_records], org_id]
    elif source_key:
        scope = "and source.source_key=%s"
        params.append(source_key)
    return (prefix + """/* empty_flow_candidates */ select to_jsonb(source) as source_row,fingerprint.row_fingerprint
        from source_transactions source left join business_source_fingerprint_rows fingerprint
          on fingerprint.org_id=source.org_id and fingerprint.source_key=source.source_key
            and fingerprint.record_key=source.record_key
        where source.org_id=%s and coalesce(source.is_deleted,0)=0 """ + scope + """
          and not exists(select 1 from business_flow_projection_leaf_rows leaf
            where leaf.org_id=source.org_id and leaf.source_key=source.source_key
              and leaf.record_key=source.record_key and leaf.is_leaf)
          and exists(select 1 from split_rows deleted where deleted.org_id=source.org_id
            and deleted.record_key=source.record_key and coalesce(deleted.is_deleted,0)=1)
        order by source.source_key,source.record_key""", tuple(params))


def _input_query(candidates, org_id):
    keys = [row["source_row"]["record_key"] for row in candidates]
    return ("""with selected(record_key,record_id) as (select * from unnest(%s::text[],%s::bigint[]))
        select selected.record_key,coalesce(jsonb_agg(to_jsonb(input) order by input.row_id)
            filter(where input.row_id is not null),'[]'::jsonb) as input_rows,
            coalesce(max(structure.revision),0) as structure_revision
        from selected left join split_rows input on input.org_id=%s
          and (input.record_key=selected.record_key or input.record_id=selected.record_id)
        left join business_revisions structure
          on structure.entity_key='split_structure:'||%s||':'||selected.record_id::text
        group by selected.record_key""", (keys, [record_id_for_key(key) for key in keys], org_id, org_id))


def _proofs(candidates, inputs, org_id):
    by_key = {row["record_key"]: row for row in inputs}
    result = {}
    for candidate in candidates:
        source = candidate["source_row"]
        input_state = by_key.get(source["record_key"], {})
        rows = input_state.get("input_rows") or []
        if not any(row.get("is_deleted") and not retired_automatic_alias(row)
                   and row.get("record_key") == source["record_key"]
                   and row.get("record_id") == record_id_for_key(source["record_key"]) for row in rows):
            continue
        fingerprint = _hash({key: source.get(key) for key in SOURCE_FINGERPRINT_FIELDS})
        if candidate.get("row_fingerprint") != fingerprint:
            continue
        result[(source["source_key"], source["record_key"])] = {
            "version": 1, "org_id": org_id, "source_key": source["source_key"],
            "record_key": source["record_key"], "source_batch_id": source.get("source_batch_id"),
            "source_revision": source.get("revision"), "source_fingerprint": fingerprint,
            "source_hash": _hash(source), "input_hash": _hash(rows),
            "structure_revision": input_state.get("structure_revision", 0),
            "project_ids": sorted({row["recognized_project_id"] for row in rows
                                   if row.get("recognized_project_id") and not retired_automatic_alias(row)}),
        }
    return result


async def capture_empty_sources(cur, job):
    """Called after real reconstruction, under its existing publication guard."""
    from .flow_leaf_projection import source_record_scope

    records = source_record_scope(job)
    if records == ():
        return ()
    await cur.execute(*_candidate_query("local", records, str(job.get("source_key") or "")))
    candidates = [dict(row) for row in await cur.fetchall()]
    if not candidates:
        return ()
    await cur.execute(*_input_query(candidates, "local"))
    return tuple(_proofs(candidates, [dict(row) for row in await cur.fetchall()], "local").values())


def proven_empty_sources(fetchall, *, org_id, source_records=None):
    """A tombstone alone never replaces missing or stale projection evidence."""
    if org_id != "local" or source_records == ():
        return {}
    candidates = fetchall(*_candidate_query(org_id, source_records))
    if not candidates:
        return {}
    current = _proofs(candidates, fetchall(*_input_query(candidates, org_id)), org_id)
    if not current:
        return {}
    published = fetchall("""select proof from business_compute_jobs job
        join business_flow_projection_outputs output on output.output_revision=job.output_revision
        cross join lateral jsonb_array_elements(case
          when jsonb_typeof(job.output_detail->'empty_source_records')='array'
          then job.output_detail->'empty_source_records' else '[]'::jsonb end) proof
        where job.job_type='rebuild_split_rows' and job.status in ('succeeded','done')
          and job.cancel_requested_at is null and job.output_revision>0
          and proof->>'org_id'=%s
          and (proof->>'source_key',proof->>'record_key') in
            (select * from unnest(%s::text[],%s::text[]))""",
        (org_id, [key[0] for key in current], [key[1] for key in current]))
    return {key: current[key] for row in published if isinstance(row.get("proof"), dict)
            and (key := (row["proof"].get("source_key"), row["proof"].get("record_key"))) in current
            and row["proof"] == current[key]}
