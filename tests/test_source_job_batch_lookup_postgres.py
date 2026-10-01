"""Batched GIN lookup must preserve full latest-job authority, not only counts."""
from __future__ import annotations

import pytest

from business_api.postgres_repository import PostgresBusinessRepository
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_input_coverage_postgres import _coverage
from tests.test_projection_project_concurrency_postgres import _queue_job

postgres_dsn = _postgres_dsn


def _original_lookup(query):
    start = query.index(", record_batches as materialized (")
    end = query.index("\n              union all", start)
    return query[:start] + """, scoped_job_ids as materialized (
              select job_id from business_compute_jobs
              where job_type in ('fingerprint_source_rows','rebuild_split_rows',
                'rebuild_project_resolution','rebuild_vendor_resolution')
                and request_scope ? 'source_records'
                and business_source_job_record_tokens(request_scope) && array(
                  select jsonb_build_array(selected.source_key,selected.record_key)::text
                  from (select distinct source_key,record_key from records) selected
                )""" + query[end:]


def _latest_rows(query):
    # Expose identity alongside the production DISTINCT ON selection. Do not
    # change its ordering, matching, coalescing rules, or terminal-state predicate.
    projection = "job.status,job.cancel_requested_at,retained.status as retained_status,"
    assert query.count(projection) == 1
    query = query.replace(projection, """record.source_key,record.record_key,job.job_id,
                case when job.job_type='rebuild_project_resolution' then 'rebuild_split_rows'
                  else job.job_type end as category,
                """ + projection)
    terminal = ") select count(*) as pending_count from latest\n              where "
    assert query.count(terminal) == 1
    prefix, predicate = query.split(terminal)
    return prefix + ") select *, (" + predicate + ") as pending from latest order by source_key,record_key,category"


@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
def test_batched_lookup_preserves_latest_states_across_scopes_and_history(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        captured = []
        records = [("ramp", f"batch-{i:03}") for i in range(140)] + [("speed_lark", "batch-000")]

        class CaptureCursor:
            def __init__(self, cursor):
                self.cursor = cursor

            def __getattr__(self, name):
                return getattr(self.cursor, name)

            async def execute(self, query, params=None):
                if isinstance(query, str) and "record_batches as materialized" in query:
                    captured.append((query, params))
                return await self.cursor.execute(query, params)

        def refs(items):
            return [{"source_key": source, "record_key": key} for source, key in items]

        try:
            async with repository._pool.connection() as conn:
                for index, (source, key) in enumerate(records):
                    await conn.execute("insert into source_transactions(source_key,record_key) values(%s,%s)", (source, key))
                    await conn.execute("""insert into business_flow_projection_leaf_rows(
                        org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,
                        recognized_project_id,output_revision)
                        values('local',%s,%s,%s,%s,0,0,true,'project-1',1)""",
                        (source, key, 8000 + index, f"lookup-{index}"))

                async def job(identity, *, selected=None, status="succeeded", rank=0,
                              kind="rebuild_split_rows", scope=None, projects=None, source="",
                              retained=None, operation=None, cancel=False):
                    if scope is None:
                        scope = {"source_records": refs(selected or [])}
                    if retained:
                        scope = {**scope, "_coalesced_into_job_id": retained}
                    await _queue_job(conn, identity, ["project-1"] if projects is None else projects,
                                     status=status, job_type=kind, request_scope=scope)
                    await conn.execute("""update business_compute_jobs set
                        created_at=timestamptz '2026-01-01 00:00:00+00' + (%s * interval '1 second'),
                        source_key=%s,operation_id=%s,cancel_requested_at=case when %s then now() else null end
                        where job_id=%s""", (rank, source, operation or identity, cancel, identity))

                await job("bulk-fingerprint", selected=records + records[:3], kind="fingerprint_source_rows")
                # Legacy project/source scope remains distinct from explicit [] or malformed scopes.
                await job("legacy-vendor", scope={}, source="ramp", kind="rebuild_vendor_resolution")
                await job("foreign-vendor", scope={}, projects=["foreign"], status="dead", rank=100,
                          kind="rebuild_vendor_resolution")
                for name, scope in (("empty", {"source_records": []}),
                                    ("malformed-array", {"source_records": {"record_key": "batch-000"}}),
                                    ("malformed-ref", {"source_records": [{"source_key": 5, "record_key": "batch-000"}]})):
                    await job(name, scope=scope, status="dead", rank=100, kind="fingerprint_source_rows")
                await job("unrelated", selected=[("ramp", "not-selected")], status="dead", rank=100)
                for identity, number, status, rank, kind in (
                    ("old-fail", 0, "dead", 1, "rebuild_split_rows"),
                    ("new-success", 0, "succeeded", 2, "rebuild_split_rows"),
                    ("old-success", 1, "succeeded", 1, "rebuild_split_rows"),
                    ("new-fail", 1, "dead", 2, "rebuild_split_rows"),
                    ("tie-a", 2, "succeeded", 3, "rebuild_split_rows"),
                    ("tie-z", 2, "dead", 3, "rebuild_split_rows"),
                    ("old-split", 3, "dead", 1, "rebuild_split_rows"),
                    ("new-resolution", 3, "succeeded", 2, "rebuild_project_resolution"),
                ):
                    await job(identity, selected=[records[number]], status=status, rank=rank, kind=kind)
                await job("cross-source-fail", selected=[records[-1]], status="dead", rank=5)
                for number, label, valid, cancel in ((4, "valid", True, False),
                                                     (5, "foreign-operation", False, False),
                                                     (6, "explicit-cancel", True, True)):
                    retained = f"retained-{label}"
                    await job(retained, operation="shared-" + label)
                    await job(f"cancelled-{label}", selected=[records[number]], status="cancelled", rank=5,
                              retained=retained, operation="shared-" + label if valid else "other-operation",
                              cancel=cancel)

                async with conn.cursor() as cur:
                    # Exercise both actual provider scope builders in the same fixture.
                    for explicit in (False, True):
                        captured.clear()
                        kwargs = {"source_records": tuple(records)} if explicit else {}
                        coverage = await _coverage(CaptureCursor(cur), **kwargs)
                        assert len(captured) == 1
                        query, params = captured[0]
                        await cur.execute(_latest_rows(query), params)
                        candidate = [dict(row) for row in await cur.fetchall()]
                        await cur.execute(_latest_rows(_original_lookup(query)), params)
                        original = [dict(row) for row in await cur.fetchall()]
                        assert candidate == original
                        selected = {(row["source_key"], row["record_key"], row["category"]): row for row in candidate}
                        assert len(candidate) == len(selected) == 289  # 141 fingerprint + 140 vendor + 8 split.
                        for source, key in records:
                            assert selected[source, key, "fingerprint_source_rows"]["job_id"] == "bulk-fingerprint"
                        assert not any(row["source_key"] == "speed_lark" and row["category"] == "rebuild_vendor_resolution"
                                       for row in candidate)
                        for index, identity, pending in (
                            (0, "new-success", False), (1, "new-fail", True), (2, "tie-z", True),
                            (3, "new-resolution", False), (4, "cancelled-valid", False),
                            (5, "cancelled-foreign-operation", True), (6, "cancelled-explicit-cancel", True),
                        ):
                            row = selected["ramp", f"batch-{index:03}", "rebuild_split_rows"]
                            assert (row["job_id"], row["pending"]) == (identity, pending)
                        assert selected["speed_lark", "batch-000", "rebuild_split_rows"]["job_id"] == "cross-source-fail"
                        assert sum(row["pending"] for row in candidate) == 5
                        assert coverage["missing_counts"]["source.project_jobs_pending"] == 5
        finally:
            await repository._pool.close()

    _run_async(scenario())
