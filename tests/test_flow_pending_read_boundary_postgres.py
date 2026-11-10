"""Real FLOW reader preserves pending identity and current projection warnings."""

import json

import pytest

from business_api.postgres_repository import PostgresBusinessRepository
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_real_flow_read_pending_clear_and_current_warning_authority(postgres_dsn):
    from business_api.flow_leaf_projection import _insert_leaf_rows
    from business_api.postgres_read_models import PostgresReadModelProvider, _flow_query_cell_sql
    from business_api.project_analysis_outputs import _build_with_transaction_reader
    from tests.test_contract_projection_protection import leaf

    pending = "manual_contract_pending_restore:business_identity_incomplete"
    currency = "source_currency_unsupported_or_ambiguous"

    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into source_transactions(record_key,source_key,amount,raw_json) "
                        "values('pending-display','speed_lark','40','{}')")
                    await cur.execute("insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,split_amount,"
                        "is_user_modified,warning_flags,raw_json,leaf_overrides_json) "
                        "values('local','pending-leaf',1,'pending-display',0,0,40,1,'[]','{}','{}')")
                    await cur.execute("insert into cloud_contract_ledger(org_id,id,project_id,contract_name,contract_amount) "
                        "values('local','still-active','p1','Existing contract',100)")
                    metadata = json.dumps({"unrelated": "keep", "contract_rebuild": {
                        "status": "pending_restore", "basis": "business_identity_incomplete"}})
                    await cur.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json,raw_json) "
                        "values('local','pending-leaf','[\"still-active\"]',%s)", (metadata,))
                    await cur.execute("insert into business_contract_attribution_rows(org_id,row_id,project_id,"
                        "contract_ids_json,allocations_json,output_revision) "
                        "values('local','pending-leaf','p1','[\"still-active\"]','[]',1)")
                    await _insert_leaf_rows(cur, [leaf(record_key="pending-display", row_id="pending-leaf", level=0,
                        split_amount=40, warning_flags=(pending, currency))])

                    def read(fetch):
                        provider = PostgresReadModelProvider("", query_runner=fetch)
                        detail = provider.flow_patch_rows(project_ids=(), row_ids=("pending-leaf",))[0]
                        expression = _flow_query_cell_sql("attributed_contract")
                        filtered = fetch(f"select {expression} as effective from cloud_contract_row_overrides override "
                            "left join business_contract_attribution_rows attribution on attribution.org_id=override.org_id "
                            "and attribution.row_id=override.row_id where override.row_id='pending-leaf'", ())
                        return detail, filtered[0]["effective"]

                    detail, filtered = await _build_with_transaction_reader(cur, read)
                    assert detail["warning_flags"] == [pending, currency]
                    assert detail["contract_ids"] == detail["attributed_contract_entries"] == []
                    assert detail["attributed_contract"] == filtered == ""
                    await cur.execute("select contract_ids_json,raw_json from cloud_contract_row_overrides where row_id='pending-leaf'")
                    retained = await cur.fetchone()
                    assert retained == {"contract_ids_json": '["still-active"]', "raw_json": metadata}

                    # Fresh projection clears obsolete generated warnings even
                    # while the unchanged saved manual row retains their history.
                    await cur.execute("update split_rows set warning_flags=%s where row_id='pending-leaf'", (json.dumps([pending, currency]),))
                    await cur.execute("update business_flow_projection_leaf_rows set warning_flags='[]'::jsonb where row_id='pending-leaf'")
                    refreshed, filtered = await _build_with_transaction_reader(cur, read)
                    assert refreshed["warning_flags"] == []
                    assert refreshed["contract_ids"] == [] and filtered == ""
                    await cur.execute("select warning_flags from split_rows where row_id='pending-leaf'")
                    assert json.loads((await cur.fetchone())["warning_flags"]) == [pending, currency]
                    await cur.execute("select contract_ids_json,raw_json from cloud_contract_row_overrides where row_id='pending-leaf'")
                    assert await cur.fetchone() == retained

                    # An explicit clear is still authoritative despite a stored
                    # automatic assignment. A genuine new manual choice restores
                    # the selected contract consistently in display and filters.
                    for selected_ids in ([], ["still-active"]):
                        await cur.execute("update cloud_contract_row_overrides set contract_ids_json=%s,raw_json='{}' "
                            "where row_id='pending-leaf'", (json.dumps(selected_ids),))
                        current, filtered = await _build_with_transaction_reader(cur, read)
                        assert current["contract_ids"] == selected_ids
                        assert [entry["id"] for entry in current["attributed_contract_entries"]] == selected_ids
                        assert current["attributed_contract"] == filtered == " | ".join(selected_ids)
        finally:
            await repo._pool.close()

    _run_async(work())
