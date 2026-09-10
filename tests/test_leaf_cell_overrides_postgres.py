"""Selected-leaf input overrides retain sibling values and precise undo."""

import pytest

from business_api.canonical_cost_facts import canonical_flow_cost_facts_cte
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move
from tests.test_master_edit_history_postgres import _commit
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


def test_leaf_false_and_empty_override_do_not_change_siblings(postgres_dsn):
    _run_async(_scenario(postgres_dsn))


def test_explicit_empty_leaf_vendor_stays_empty_in_organization_supplier_view(postgres_dsn):
    async def scenario():
        from business_api.analysis_projections import _load_supplier_rows
        from business_api.postgres_read_models import PostgresReadModelProvider

        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            await _commit(repository, UserContext(user_id="editor", role="super_admin"),
                          "split_row", "published-1-0", operation="update", revision=1, payload={
                              "project_id": "project-1", "field_key": "recognized_vendor_name", "new_value": ""})

            def read():
                provider = PostgresReadModelProvider(postgres_dsn)
                try:
                    return _load_supplier_rows(provider._fetchall, org_id="local", project_ids=())
                finally:
                    provider.close()

            rows = await __import__("asyncio").to_thread(read)
            empty = [row for row in rows if row["values"]["vendor_name"] == ""]
            assert len(empty) == 1 and empty[0]["values"]["flow_count"] == 1
            assert float(empty[0]["values"]["split_amount"]) == 25
            sibling = next(row for row in rows if row["values"].get("vendor_id") == "A")
            assert sibling["values"]["flow_count"] == 1
        finally:
            await repository._pool.close()
    _run_async(scenario())


def test_flow_amount_requires_exact_reviewed_leaf_set_and_preserves_raw_source(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="amount-editor", role="super_admin", project_ids=["project-1"])
        try:
            await _seed(repository)
            payload = {"record_id": 901, "source_key": "ramp", "record_key": "published-1",
                       "project_ids": ["project-1"], "field_key": "amount", "new_value": "123.45"}
            for extra in ({}, {"operation_scope": "flow", "affected_row_ids": ["published-1-0"]}):
                with pytest.raises(MutationRejected) as rejected:
                    await _commit(repository, user, "flow_amount_override", "901", revision=0,
                                  payload={**payload, **extra})
                assert rejected.value.code == "flow_scope_confirmation_required"
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select amount from source_transactions where record_key='published-1'")
                    original = (await cur.fetchone())["amount"]
            await _commit(repository, user, "flow_amount_override", "901", revision=0,
                payload={**payload, "operation_scope": "flow",
                         "affected_row_ids": ["published-1-0", "published-1-1"]})
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select amount from source_transactions where record_key='published-1'")
                    assert (await cur.fetchone())["amount"] == original
                    await cur.execute("select value from cell_state where record_id=901 and \"column\"='amount'")
                    assert (await cur.fetchone())["value"] == "123.45"
        finally:
            await repository._pool.close()
    _run_async(scenario())


async def _scenario(dsn):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="leaf-editor", role="super_admin", project_ids=["project-1"])
    try:
        await _seed(repository)
        async with repository._pool.connection() as connection:
            async with connection.cursor() as cur:
                await cur.execute("update source_transactions set remark='source note' where record_key='published-1'")
                await cur.execute("insert into cell_state(org_id,record_id,\"column\",value,updated_at) values"
                                  "('local',901,'remark','legacy note',0),('local',901,'include_in_dynamic','yes',0)")
        with pytest.raises(MutationRejected) as rejected:
            await _commit(repository, user, "cell_state", "901:remark", revision=1, payload={
                "project_id": "project-1", "record_id": 901, "column": "remark", "new_value": "unsafe broad edit"})
        assert rejected.value.code == "flow_scope_confirmation_required"
        with pytest.raises(MutationRejected) as rejected_vendor:
            await _commit(repository, user, "vendor_resolution_override", "901", revision=0, payload={
                "project_id": "project-1", "project_ids": ["project-1"], "field_key": "recognized_vendor_name",
                "new_value": "Recipient B"})
        assert rejected_vendor.value.code == "flow_scope_confirmation_required"
        await _commit(repository, user, "split_row", "published-1-0", operation="update", revision=1,
                      payload={"project_id": "project-1", "field_key": "include_in_dynamic", "new_value": False})
        await _commit(repository, user, "split_row", "published-1-0", operation="update", revision=2,
                      payload={"project_id": "project-1", "field_key": "remark", "new_value": ""})
        async with repository._pool.connection() as connection:
            async with connection.cursor() as cur:
                await cur.execute("with " + canonical_flow_cost_facts_cte() +
                                  " select row_id,include_in_dynamic,remark from canonical_flow_cost_facts"
                                  " where record_key='published-1' order by row_id", ("local",))
                rows = [dict(row) for row in await cur.fetchall()]
                assert rows == [
                    {"row_id": "published-1-0", "include_in_dynamic": "no", "remark": ""},
                    {"row_id": "published-1-1", "include_in_dynamic": "yes", "remark": "legacy note"},
                ]
                await cur.execute("select remark,amount from source_transactions where record_key='published-1'")
                assert (await cur.fetchone())["remark"] == "source note"
        history = await repository.edit_history(user=user)
        assert "Automatic" in history["undo"][-1]["description"]["en"]
        undone = await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"],
                             revision=history["revision"])
        async with repository._pool.connection() as connection:
            async with connection.cursor() as cur:
                await cur.execute("select leaf_overrides_json from split_rows where row_id='published-1-0'")
                assert (await cur.fetchone())["leaf_overrides_json"] == "{}"
        await _move(repository, user, direction="redo", target=undone["history"]["redo"][-1]["action_id"],
                    revision=undone["history"]["revision"])
        async with repository._pool.connection() as connection:
            async with connection.cursor() as cur:
                await cur.execute("with " + canonical_flow_cost_facts_cte() +
                                  " select include_in_dynamic,remark from canonical_flow_cost_facts"
                                  " where row_id='published-1-0'", ("local",))
                assert dict(await cur.fetchone()) == {"include_in_dynamic": "no", "remark": ""}
    finally:
        await repository._pool.close()
