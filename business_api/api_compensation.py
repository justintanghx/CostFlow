"""Prepare a retained source version against current inputs, never restore a DB.

No live source or financial head is changed here. A future complete-batch
publisher must validate the new generation and current manual-input fence.
"""

from psycopg.types.json import Jsonb

from .api_leaf_preparation import prepare_leaves
from .api_source_staging import _authorize, digest, require_enabled


async def prepare_compensation(
    stage,
    *,
    original_run_id,
    source_key,
    begin_key,
    mapper,
    mapper_version,
    user,
    session_id,
    prepare_projection=True,
    progress=None,
    source_set=None,
    source_set_revision=None,
    retained_sources=0,
):
    require_enabled()
    _authorize(user)
    if retained_sources and source_set is None:
        raise ValueError("api_compensation_legacy_retained_set_unproven")
    async with stage.pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "select definition,manifest,state,result from business_api_capture_runs "
                "where run_id=%s and org_id=%s",
                (original_run_id, user.org_id),
            )
            original = await cur.fetchone()
            if not original or original["state"] != "source_committed" or not original["result"]:
                raise ValueError("api_compensation_requires_committed_source")
            if original["definition"]["mapper_version"] != mapper_version:
                raise ValueError("api_compensation_mapper_changed")
            definition = original["definition"]
            origin_hash = digest({"definition": definition, "manifest": original["manifest"]})
    run = await stage.begin(
        user=user,
        session_id=session_id,
        source_key=source_key,
        begin_key=begin_key,
        mapper_version=mapper_version,
        schema_hashes=definition["schema_hashes"],
    )
    async with stage.pool.connection() as conn:
        async with conn.cursor() as cur:
            current, _ = await stage._load(cur, run, user=user, session_id=session_id, active=True)
            if current["definition"] != definition:
                raise ValueError("api_compensation_registry_changed")
            origin = {
                "kind": "retained_source_compensation",
                "run_id": str(original_run_id),
                "capture_hash": origin_hash,
                "original_manifest": original["manifest"],
                "source_set": source_set,
                "source_set_revision": source_set_revision,
            }
            if current["replay_origin"] not in (None, origin):
                raise ValueError("api_compensation_origin_changed")
            if current["replay_origin"] is None:
                await cur.execute(
                    "select exists(select 1 from business_api_capture_pages where run_id=%s) as present",
                    (run["run_id"],),
                )
                if (
                    current["state"] != "collecting"
                    or current["manifest"]
                    or (await cur.fetchone())["present"]
                ):
                    raise ValueError("api_compensation_requires_empty_capture")
            await cur.execute(
                "update business_api_capture_runs set replay_origin=%s where run_id=%s",
                (Jsonb(origin), run["run_id"]),
            )
    for source_id in definition["targets"]:
        page_no = 0

        async def replay(_url, *, params, body, source_id=source_id):
            nonlocal page_no
            page_no += 1
            if progress is not None:
                await progress()
            async with stage.pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "select request_cursor,envelope,content_hash from business_api_capture_pages "
                        "where run_id=%s and source_id=%s and page_no=%s",
                        (original_run_id, source_id, page_no),
                    )
                    page = await cur.fetchone()
            if (
                not page
                or page["request_cursor"] != params.get("page_token")
                or digest({"cursor": page["request_cursor"], "envelope": page["envelope"]})
                != page["content_hash"]
            ):
                raise ValueError("api_compensation_retained_page_changed")
            return page["envelope"]

        async def retained_schema(source_id=source_id):
            return definition["schema_hashes"][source_id]
        if source_set is not None:
            from .api_source_set_replay import composed_search

            replay = await composed_search(
                stage.pool, source_id=source_id, revision=source_set_revision,
                proof=source_set, definition=definition,
            )

        async with stage.pool.connection() as conn:
            current = (
                await (
                    await conn.execute(
                        "select manifest from business_api_capture_runs where run_id=%s",
                        (run["run_id"],),
                    )
                ).fetchone()
            )["manifest"]
        if source_id not in current:
            await stage.capture(
                run,
                source_id,
                search=replay,
                read_schema_hash=retained_schema,
                user=user,
                session_id=session_id,
            )
        # A previous attempt may have durably captured a receipt before failing
        # this comparison. Verify it on EVERY retry, not just after new I/O.
        async with stage.pool.connection() as conn:
            receipt = (
                await (
                    await conn.execute(
                        "select manifest from business_api_capture_runs where run_id=%s",
                        (run["run_id"],),
                    )
                ).fetchone()
            )["manifest"][source_id]

        def content(value):
            return {
                key: item for key, item in value.items() if key not in {"started_at", "finished_at"}
            }

        if source_set is None and content(receipt) != content(original["manifest"][source_id]):
            raise ValueError("api_compensation_source_manifest_changed")
    mapped = await stage.prepare_pages(
        run,
        mapper=mapper,
        mapper_version=mapper_version,
        user=user,
        session_id=session_id,
        progress=progress,
    )
    if source_set is not None:
        async with stage.pool.connection() as conn:
            row = await (await conn.execute(
                "with expected as (select m.provider_key,s.mapped_hash as hash "
                "from business_api_source_set_members s join business_api_mapped_rows m "
                "on m.run_id=s.origin_run_id and m.record_key=s.mapped_key where s.candidate_revision=%s), "
                "actual as (select provider_key,content_hash as hash from business_api_mapped_rows where run_id=%s), "
                "different as ((select * from expected except select * from actual) "
                "union all (select * from actual except select * from expected)) "
                "select exists(select 1 from different) as changed", (source_set_revision, run["run_id"]),
            )).fetchone()
            if mapped["count"] != source_set["count"] or row["changed"]:
                raise ValueError("api_compensation_source_set_mapping_changed")
    candidate = (
        await prepare_leaves(stage, run, user=user, session_id=session_id)
        if prepare_projection
        else None
    )
    return {"run": run, "candidate": candidate, "replay_origin": origin, "published": False}
