"""Release the reviewed historical choices from their original rebuild journal.

The digest for each row covers the old choice, the journaled pending choice and
the complete split row including revisions and other cells. No customer values
or generic administrative reset are exposed by this procedure.
"""

import json

from .dependency_scopes import _expand_scope, acquire_scope
from .source_contract_import import digest
from .source_contract_rebuild import publish_recovery_input_revisions

PROTOCOL = "source-contract-release-prior-choices.v1"
REBUILD_ID = "a50245f86b2d6e2c2a4845e66600b798c2d55a1188c9fa4808636f1badbd9c5e"
_REVIEWED = frozenset(
    {
        "bc6dd20641ba4c57ac69829aea9aa846dea4a34a305800e2f93240bba73ef2c6",
        "a09f60da922ffaeab33a3a4969f22768340c4964204e1a4922d7fc5e25b5414e",
        "ee5648240f3a141fd7bb9a77808cbaf800dda2eb38dd3ba72688c26962f80ac8",
        "381a70bbb43d6ca00561382b231ea92ce86108b023c0a28dbce855ee8151fb1f",
        "10870cb759c9496d301659ac4a86e469406abde3163c753e383898b84f851d51",
        "d141a2115c9f58a94aed021baef8a244113f41606407289617488feae2cd0fe6",
        "3ea449d7e94b4deabc7f72f07c909024ec0e162757d17c16b8bcb63dd05748d5",
        "a3b6b8da1be80883086171a2ed2aa10ede2f92f8c88671b14cb41391927c5be9",
        "647f6d1c6bc93bef37d7d5e4da71d98508419d2fdf70b307e614ceedfa77b75f",
        "ffac84503fee7fbc23002572705471c4299c5dbd7a326f1030f3e0946f4cf58d",
        "2616d8f2d1512b13d1c9d6cf431508fcaeabbc69f765e9715ee4b0475e6a5acc",
        "fea64f5b38311288bdc65055292e00d681912a296f37db2c1b3f7caefa8cbb83",
    }
)


def _object(value):
    return json.loads(value or "{}") if isinstance(value, str) else dict(value or {})


def approved_choices(rows):
    found = {}
    seen = set()
    for item in rows:
        before, after, split = (item[key] for key in ("prior", "pending", "split"))
        evidence = digest([before, after, split])
        if evidence not in _REVIEWED:
            continue
        row_id = after["row_id"]
        state = _object(after["raw_json"]).get("contract_rebuild", {})
        if (
            row_id in found
            or row_id != before["row_id"]
            or row_id != split["row_id"]
            or after["is_deleted"]
            or split["is_deleted"]
            or state.get("status") != "pending_restore"
            or state.get("rebuild_id") != REBUILD_ID
            or "attributed_contract" not in _object(split["leaf_overrides_json"])
        ):
            raise ValueError("historical_choice_evidence_invalid")
        found[row_id] = (after, split)
        seen.add(evidence)
    if seen != _REVIEWED or len(found) != len(_REVIEWED):
        raise ValueError("historical_choice_evidence_invalid")
    return found


async def release_choices(cur, rebuild_id, org_id):
    if rebuild_id != REBUILD_ID or org_id != "local":
        raise ValueError("historical_choice_evidence_invalid")
    # Project just the two journal sections used for this repair.
    await cur.execute(
        """select b as prior,a as pending,s as split
        from business_source_contract_rebuilds j
        cross join lateral jsonb_array_elements(j.before_snapshot->'cloud_contract_row_overrides') b
        join lateral jsonb_array_elements(j.after_snapshot->'cloud_contract_row_overrides') a
          on a->>'row_id'=b->>'row_id'
        join lateral jsonb_array_elements(j.after_snapshot->'split_rows') s
          on s->>'row_id'=a->>'row_id'
        where j.org_id=%s and j.rebuild_id=%s and j.status='applied'""",
        (org_id, rebuild_id),
    )
    choices = approved_choices(await cur.fetchall())
    keys = sorted(choices)
    # The recovery service holds the same org input fence as ordinary edits.
    # Row locks also protect against physical changes outside that fence.
    await cur.execute(
        """select a.row_id,to_jsonb(a) as pending,to_jsonb(s) as split,
        src.source_key,src.record_key
        from cloud_contract_row_overrides a join split_rows s using(org_id,row_id)
        join source_transactions src on src.org_id=s.org_id
          and src.record_key=s.record_key and src.is_deleted=0
        where a.org_id=%s and a.row_id=any(%s::text[]) order by a.row_id for update of a,s""",
        (org_id, keys),
    )
    current = await cur.fetchall()
    if (
        len(current) != len(keys)
        or [row["row_id"] for row in current] != keys
        or any((row["pending"], row["split"]) != choices[row["row_id"]] for row in current)
    ):
        raise ValueError("historical_choice_inputs_changed")
    records = tuple(sorted({(r["source_key"], r["record_key"]) for r in current}))
    if len(records) != len(keys):
        raise ValueError("historical_choice_inputs_changed")
    scope = await _expand_scope(cur, org_id=org_id, records=records, expand_ledgers=True)
    if not scope.project_ids:
        raise ValueError("historical_choice_inputs_changed")
    await acquire_scope(cur, scope)
    await cur.execute(
        """update cloud_contract_row_overrides a
        set is_deleted=1,deleted_at=now(),updated_at=now(),revision=a.revision+1
        where org_id=%s and row_id=any(%s::text[]) returning to_jsonb(a) as saved""",
        (org_id, keys),
    )
    retired = [r["saved"] for r in await cur.fetchall()]
    await cur.execute(
        """update split_rows s
        set leaf_overrides_json=(coalesce(nullif(leaf_overrides_json,''),'{}')::jsonb
             - 'attributed_contract')::text,
            raw_json=((coalesce(nullif(raw_json,''),'{}')::jsonb-'contract_allocation')
              || '{"contract_attribution_origin":"automatic"}'::jsonb)::text,
            updated_at=extract(epoch from now()),revision=s.revision+1
        where org_id=%s and row_id=any(%s::text[]) returning to_jsonb(s) as saved""",
        (org_id, keys),
    )
    released = [r["saved"] for r in await cur.fetchall()]
    hashes = {}
    for table, rows in (("cloud_contract_row_overrides", retired), ("split_rows", released)):
        if sorted(r["row_id"] for r in rows) != keys:
            raise ValueError("historical_choice_inputs_changed")
        await publish_recovery_input_revisions(cur, table, rows)
        hashes[table] = {r["row_id"]: digest(r) for r in rows}
    return scope, records, hashes


async def pending_original_jobs(cur, records):
    """Reuse the original jobs only while their full dependency chain can still see this edit."""
    await cur.execute(
        """select job_id,job_type,status,request_scope from business_compute_jobs
        where operation_id=%s and request_scope->>'source_contract_rebuild'='true'
        for share""",
        ("993b6213908d4cb592368e6f2fedb42b",),
    )
    rows = await cur.fetchall()
    required = set(records)
    job_ids = []
    for kind in ("rebuild_split_rows", "rebuild_vendor_resolution"):
        covered = set()
        for job in rows:
            if job["job_type"] != kind or job["status"] != "queued":
                continue
            overlap = required & {
                (r["source_key"], r["record_key"])
                for r in job["request_scope"].get("source_records", ())
            }
            if overlap:
                covered.update(overlap)
                job_ids.append(job["job_id"])
        if covered != required:
            return []
    for kind in (
        "recalculate_contract_rollups",
        "recalculate_supplier_rollups",
        "recalculate_project_rollups",
    ):
        matches = [
            job["job_id"]
            for job in rows
            if job["job_type"] == kind
            and job["status"] == "queued"
            and job["request_scope"].get("scope_kind") == "global"
        ]
        if len(matches) != 1:
            return []
        job_ids.extend(matches)
    return job_ids


async def queue_choice_refresh(cur, impact, scope, records, **audit):
    from .file_imports import _queue_jobs

    projects = sorted(scope.project_ids)
    request = {
        "scope_version": 2,
        "scope_kind": "records",
        "write_project_ids": projects,
        "comparison_project_ids": projects,
        "source_contract_rebuild": True,
        "candidate_change": True,
        "source_records": [{"source_key": s, "record_key": r} for s, r in records],
    }
    impact = impact.model_copy(
        update={
            "compute_jobs": [
                "rebuild_split_rows",
                "rebuild_vendor_resolution",
                "recalculate_contract_rollups",
                "recalculate_supplier_rollups",
                "recalculate_project_rollups",
            ]
        }
    )
    return await _queue_jobs(
        cur,
        impact,
        **audit,
        source_detail="historical_choice_release",
        rows_imported=0,
        rows_skipped=0,
        project_ids=projects,
        request_scope=request,
    )


async def matches_released_snapshot(cur, rebuild_id, current, original):
    """Accept only our measured post-edit rows when checking the original rollback."""
    if rebuild_id != REBUILD_ID:
        return False
    await cur.execute(
        """select authoritative_result->'released_hashes' as hashes
        from business_mutations where entity_key='file_import:contract_ledger'
          and entity_id=%s and operation='restore' and entity_type='contract_ledger'
          and authoritative_result->>'protocol'=%s""",
        (rebuild_id, PROTOCOL),
    )
    saved = await cur.fetchall()
    if len(saved) != 1 or not isinstance(saved[0]["hashes"], dict):
        return False
    hashes = saved[0]["hashes"]
    if set(hashes) != {"cloud_contract_row_overrides", "split_rows"}:
        return False
    keys = set(hashes["split_rows"])
    if len(keys) != len(_REVIEWED) or keys != set(hashes["cloud_contract_row_overrides"]):
        return False
    for table, expect in original.items():
        actual = current[table]
        if table not in hashes:
            if actual != expect:
                return False
            continue
        if [r["row_id"] for r in actual] != [r["row_id"] for r in expect]:
            return False
        for row, prior in zip(actual, expect, strict=True):
            key = row["row_id"]
            if key in hashes[table]:
                if digest(row) != hashes[table][key]:
                    return False
            elif row != prior:
                return False
    return True
