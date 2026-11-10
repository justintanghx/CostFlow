"""Actual source import transaction with an official-reader test double, no API calls."""
import pytest

from business_api.impact import ImpactGraph
from business_api.models import SourceImportRequest, SourceInventoryRequest, UserContext
from business_api.original_form_refresh import refresh_original_forms
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.source_import_changes import FLOW_TRANSACTION_COLUMNS, source_content_hash
from business_api.source_refresh import PostgresSourceRefresh
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_original_form_evidence_binding import group

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("changed_during_capture", [False, True])
def test_actual_original_form_refresh_transaction(postgres_dsn, monkeypatch, changed_during_capture):
    from business_api import original_form_refresh as refresh
    from tests.test_source_generation_lease_postgres import _install_refresh_schema

    _install_refresh_schema(postgres_dsn)

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        repo.source_refresh = PostgresSourceRefresh(repo._pool)
        user = UserContext(user_id="original-form-operator", role="super_admin")
        assert await repo.source_refresh.available()
        async def read():
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select amount,payee,raw_json,revision from source_transactions where record_key='speed:one'")
                    return dict(await cur.fetchone())
        class Collector:
            def __init__(self, *, sink, capture_unit):
                self.sink, self.sid = sink, capture_unit.split(":")[1]
            async def __call__(self, claim):
                self.sink.groups[self.sid] = group(self.sid, "R1" if self.sid == "speed_1" else self.sid)
                if changed_during_capture and self.sid == "speed_3":
                    # Simulate a writer not bumping collection revision: the
                    # transaction's independent full content check must catch it.
                    async with repo._pool.connection() as conn:
                        await conn.execute("update source_transactions set amount='124' where record_key='speed:one'")
        monkeypatch.setattr(refresh, "LarkNightlyCollector", Collector)
        try:
            async with repo._pool.connection() as conn:
                await conn.execute("insert into source_transactions(record_key,source_key,source_record_id,request_no,amount,payee,raw_json) "
                    "values('speed:one','speed_lark','stable','R1','123.45','Actual Payee','{\"kept\":\"yes\",\"currency\":\"USD\"}')")
            async def install():
                return await refresh_original_forms(repo, user=user, session_id="real-test-session",
                    source_key="speed_lark", record_keys=["speed:one"], begin_key="bounded-install",
                    impact=ImpactGraph().resolve("import", "source_rows"), operation_id="install", diagnostics_id="install")
            if changed_during_capture:
                with pytest.raises(ValueError, match="source_changed_retry"):
                    await install()
                row = await read()
                assert row["amount"] == "124" and "_original_form" not in row["raw_json"]
            else:
                response = await install()
                assert response["selected"] == 1 and response["pending_binding"] == 0
                row = await read()
                assert row["amount"] == "123.45" and row["payee"] == "Actual Payee"
                assert row["raw_json"]["kept"] == "yes"
                packet = row["raw_json"]["_original_form"]
                assert packet["source_identity"] == ["speed_lark", "stable"]
                assert packet["unique_request_match"] is True
                assert "Bank Secret" not in packet["record"]["fields"]
                # Real ordinary reconciliation/import after installation cannot
                # erase or replace the server cache. This is not only a planner test.
                async with repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute(f"select {', '.join(FLOW_TRANSACTION_COLUMNS)} from source_transactions where record_key='speed:one'")
                        ordinary = dict(await cur.fetchone())
                ordinary["raw_json"].pop("_original_form")
                revision = await repo.source_revision(source_kind="source_rows", source_key="speed_lark")
                inventory = SourceInventoryRequest(source_key="speed_lark", base_revision=revision,
                    import_mode="incremental", lark_import_intent="manual_file",
                    items=[{"record_key": "speed:one", "content_hash": source_content_hash(ordinary, "speed_lark")}])
                compared = await repo.compare_source_inventory(inventory, user=user)
                assert compared.upload_record_keys == [] and compared.unchanged_count == 1
                body = SourceImportRequest(source_kind="source_rows", source_key="speed_lark",
                    base_revision=revision, rows=[ordinary], lark_import_intent="manual_file",
                    actor_session_id="real-test-session", client_import_id="ordinary-refresh",
                    idempotency_key="ordinary-refresh")
                await repo.import_source(body, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
                    operation_id="ordinary-refresh", diagnostics_id="ordinary-refresh")
                after = await read()
                assert after["amount"] == "123.45" and after["payee"] == "Actual Payee"
                assert after["raw_json"]["_original_form"]["record"] == packet["record"]

                async with repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("select count(*) as n from business_mutations where operation_id='install'")
                        assert (await cur.fetchone())["n"] == 1
                        await cur.execute("select state from business_source_refresh_runs where user_id=%s", (user.user_id,))
                        assert (await cur.fetchone())["state"]["status"] == "succeeded"
        finally:
            await repo._pool.close()
    _run_async(scenario())
