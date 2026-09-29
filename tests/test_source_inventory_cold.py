"""Cold/stale fingerprint caches must not turn unchanged sources into uploads."""

import pytest

from business_api.models import SourceInventoryRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.source_import_changes import FLOW_TRANSACTION_COLUMNS, source_content_hash
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("cache", ["missing", "stale"])
def test_inventory_compares_uncached_business_content_without_writes(postgres_dsn, cache):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                await conn.execute("insert into source_transactions(source_key,record_key,amount,raw_json) "
                    "values ('speed_lark','same','10','{}'),('speed_lark','changed','20','{}'),"
                    "('speed_lark','removed','30','{}'),('payment_lark','peer','40','{}')")
                rows = await (await conn.execute(f"select {', '.join(FLOW_TRANSACTION_COLUMNS)} "
                    "from source_transactions where source_key='speed_lark' order by record_key")).fetchall()
                if cache != "missing":
                    await conn.execute("insert into business_source_content_fingerprints "
                        "(org_id,source_key,record_key,schema_version,content_hash,source_xmin) "
                        "select org_id,source_key,record_key,'source.content.v1',repeat('a',64),'0' "
                        "from source_transactions")
            items = [{"record_key": row["record_key"],
                      "content_hash": source_content_hash(dict(row), "speed_lark")}
                     for row in rows if row["record_key"] != "removed"]
            for item in items:
                if item["record_key"] == "changed":
                    item["content_hash"] = "b" * 64
            items.append({"record_key": "new", "content_hash": "c" * 64})
            body = SourceInventoryRequest(source_key="speed_lark", base_revision=0,
                import_mode="snapshot", items=items)
            # The repository executes this in a real read-only repeatable-read
            # transaction: comparing cold rows cannot silently backfill caches.
            result = await repository.compare_source_inventory(body,
                user=UserContext(user_id="cold-cache", role="super_admin"))
            assert result.upload_record_keys == ["changed", "new"]
            assert result.unchanged_count == 1
            assert result.removed_record_keys == ["removed"]
            async with repository._pool.connection() as conn:
                count = await (await conn.execute("select count(*) as n from business_source_content_fingerprints")).fetchone()
                assert count["n"] == (0 if cache == "missing" else 4)
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("source", ["speed_lark", "payment_lark", "ramp"])
def test_target_scale_cold_inventory_uploads_only_200_changes(postgres_dsn, source, record_property):
    import json

    from costflow.services.source_delta import encode_source_delta_request

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                await conn.execute("insert into source_transactions(source_key,record_key,amount,raw_json) "
                    "select %s,'target-'||lpad(n::text,5,'0'),'10.2500',"
                    "jsonb_build_object('details',repeat('original text ',80)) "
                    "from generate_series(1,40000) n", (source,))
                rows = [dict(row) for row in await (await conn.execute(
                    f"select {', '.join(FLOW_TRANSACTION_COLUMNS)} from source_transactions "
                    "where source_key=%s order by record_key", (source,))).fetchall()]
            for row in rows[:200]:
                row["amount"] = "11.2500"
            items = [{"record_key": row["record_key"], "content_hash": source_content_hash(row, source)} for row in rows]
            inventory = SourceInventoryRequest(source_key=source, base_revision=0, import_mode="snapshot", items=items)
            result = await repository.compare_source_inventory(inventory,
                user=UserContext(user_id="scale", role="super_admin"))
            assert result.unchanged_count == 39800
            assert result.upload_record_keys == [row["record_key"] for row in rows[:200]]
            assert result.removed_record_keys == []
            if source != "ramp":  # Ramp uses the existing raw-file lifecycle.
                body = {"inventory": inventory.model_dump(), "rows": rows[:200]}
                encoded = encode_source_delta_request(body)
                record_property("delta_bytes", len(encoded))
                assert len(encoded) < 8 * 1024 * 1024
                assert json.loads(encoded)["rows"] == rows[:200]
            async with repository._pool.connection() as conn:
                assert (await (await conn.execute("select count(*) as n from business_source_content_fingerprints")).fetchone())["n"] == 0
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("source", ["speed_lark", "payment_lark"])
def test_large_compressed_delta_real_commit_replay_and_tamper_rejection(postgres_dsn, source):
    import asyncio
    import json
    import selectors

    from fastapi.testclient import TestClient
    from psycopg import Connection

    from business_api.app import create_app
    from business_api.config import Settings
    from costflow.services.raw_file_import_client import RawImportFailed
    from costflow.services.source_delta import (
        build_source_inventory,
        encode_source_delta_request,
        normalized_source_row,
    )
    from costflow.services.source_delta_wire import encode_compressed_source_delta
    from tests.test_business_api_runtime_events import _Auth

    class Auth(_Auth):
        async def user_from_bearer(self, token):
            return UserContext(user_id="large-source", role="super_admin" if token == "admin" else "viewer")

    # Original field bytes exceed 8 MiB before transport, independent of the
    # identity inventory. Keep amount spelling and every raw byte in storage.
    original = "original source detail " * 400000
    row = normalized_source_row({"record_key": f"{source}:request:large", "amount": "10.2500",
                                 "raw_json": {"detail": original}})
    inventory = build_source_inventory([row], source_key=source, base_revision=0, import_mode="incremental")
    repository = PostgresBusinessRepository(postgres_dsn)
    headers = {"Authorization": "Bearer admin", "X-CostFlow-Client-Version": "2.4.3",
               "X-CostFlow-Actor-Session-Id": "large-session", "Idempotency-Key": "large-commit",
               "Content-Type": "application/json"}
    with TestClient(create_app(Settings(), auth_backend=Auth(), repository=repository),
                    backend_options={"loop_factory": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}) as client:
        checked = client.post("/source/inventory", json=inventory, headers=headers)
        assert checked.status_code == 200
        assert checked.json()["commit_encoding"] == "source.delta.gzip.v1"
        body = {"source_kind": "source_rows", "source_key": source, "base_revision": 0,
                "import_mode": "incremental", "actor_session_id": "large-session", "idempotency_key": "large-commit",
                "client_import_id": "large-commit", "rows": [row], "inventory": inventory,
                "inventory_hash": checked.json()["inventory_hash"], "removed_record_keys": []}
        with pytest.raises(RawImportFailed):
            encode_source_delta_request(body)
        def encode(value):
            return encode_compressed_source_delta(value, wire_limit=8 * 1024 * 1024)
        encoded = encode(body)
        denied = client.post("/source/delta", content=encoded, headers={**headers, "Authorization": "Bearer viewer"})
        assert denied.status_code == 403
        bad = {**body, "rows": [{**row, "amount": "999"}]}
        assert client.post("/source/delta", content=encode(bad), headers=headers).status_code == 400
        committed = client.post("/source/delta", content=encoded, headers=headers)
        assert committed.status_code == 200, committed.text
        assert committed.json()["revision"] == 1
        assert client.post("/source/delta", content=encoded, headers=headers).json() == committed.json()
        altered = {**body, "inventory": {**inventory, "items": []}}
        assert client.post("/source/delta", content=encode(altered), headers=headers).status_code == 409
        stale = {**body, "client_import_id": "next", "idempotency_key": "next"}
        assert client.post("/source/delta", content=encode(stale), headers={**headers, "Idempotency-Key": "next"}).status_code == 409
        with Connection.connect(postgres_dsn) as conn:
            saved = conn.execute("select amount,raw_json from source_transactions where source_key=%s and record_key=%s",
                                 (source, row["record_key"])).fetchone()
            assert saved[0] == "10.2500"
            raw = json.loads(saved[1]) if isinstance(saved[1], str) else saved[1]
            assert raw["detail"] == original
            assert conn.execute("select count(*) from business_mutations where entity_type='source_rows'").fetchone()[0] == 1
