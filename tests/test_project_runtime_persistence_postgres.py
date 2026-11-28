"""Persist one canonical body without a second JSONB representation."""

import gzip
import json
import uuid

import pytest

from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import rebuild_project_analysis
from costflow.services.project_facts import project_facts_content_hash
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import (
    _seed,
    _show_fixture_projects_in_cost_summary,
)

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("legacy", [False, True])
def test_canonical_storage_and_legacy_reader(postgres_dsn, monkeypatch, legacy):
    from psycopg import AsyncCursor
    from psycopg.types.json import Jsonb, _JsonDumper

    original = _JsonDumper.dump
    publications = []

    def guarded_dump(dumper, value):
        if (
            isinstance(value, Jsonb)
            and isinstance(value.obj, dict)
            and value.obj.get("schema_version") == "project_facts.v2"
            and "leaves" in value.obj
        ):
            assert legacy, (
                "publication traversed its complete facts again for PostgreSQL"
            )
            publications.append(value.obj["project_id"])
        return original(dumper, value)

    monkeypatch.setattr(_JsonDumper, "dump", guarded_dump)

    execute = AsyncCursor.execute

    async def legacy_insert(cur, query, params=None, **kwargs):
        if legacy and str(query).startswith("insert into business_project_runtime_snapshots"):
            params = list(params)
            params[4] = Jsonb(json.loads(gzip.decompress(params[8])))
        return await execute(cur, query, params, **kwargs)

    monkeypatch.setattr(AsyncCursor, "execute", legacy_insert)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                      "values('local','peer-project','Peer')")
                    await _show_fixture_projects_in_cost_summary(cur)
                    await rebuild_project_analysis(
                        cur, {"job_id": uuid.uuid4().hex, "project_ids": []}
                    )
                rows = await (
                    await conn.execute(
                        "select payload,payload_gzip,content_hash from business_project_runtime_snapshots "
                        "where project_id='project-1' and view_key='project_facts'"
                    )
                ).fetchall()
            assert len(rows) == 1 and sorted(publications) == (["peer-project", "project-1"] if legacy else [])
            row = rows[0]
            facts = json.loads(gzip.decompress(row["payload_gzip"]))
            assert row["payload"] == (facts if legacy else None)
            assert project_facts_content_hash(facts) == row["content_hash"]
            from tests.test_project_facts_publication_postgres import _http_fact_reads
            await __import__("asyncio").to_thread(_http_fact_reads, postgres_dsn)
        finally:
            await repository._pool.close()

    _run_async(scenario())
