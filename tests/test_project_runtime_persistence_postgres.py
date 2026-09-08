"""Persist exactly the publication JSON without a second object-tree encoding."""

import gzip
import json
import uuid

from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import rebuild_project_analysis
from costflow.services.project_facts import project_facts_content_hash
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


def test_persisted_json_and_gzip_share_the_encoded_publication(postgres_dsn, monkeypatch):
    from psycopg.types.json import Jsonb, _JsonDumper

    original = _JsonDumper.dump
    publications = []

    def guarded_dump(dumper, value):
        if (
            isinstance(value, Jsonb)
            and isinstance(value.obj, dict)
            and value.obj.get("schema_version") == "project_facts.v1"
            and "leaves" in value.obj
        ):
            assert value.dumps is not None, (
                "publication traversed its complete facts again for PostgreSQL"
            )
            publications.append(value.obj["project_id"])
        return original(dumper, value)

    monkeypatch.setattr(_JsonDumper, "dump", guarded_dump)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await rebuild_project_analysis(
                        cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]}
                    )
                rows = await (
                    await conn.execute(
                        "select payload,payload_gzip,content_hash from business_project_runtime_snapshots "
                        "where project_id='project-1' and view_key='project_facts'"
                    )
                ).fetchall()
            assert len(rows) == 1 and publications == ["project-1"]
            row = rows[0]
            assert json.loads(gzip.decompress(row["payload_gzip"])) == row["payload"]
            assert project_facts_content_hash(row["payload"]) == row["content_hash"]
        finally:
            await repository._pool.close()

    _run_async(scenario())
