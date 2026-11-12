"""Stable leaf identities can cross independently rebuilt project batches."""

import json

import pytest

from business_api.authority_jobs import _rebuild_contract_attributions
from business_api.postgres_repository import PostgresBusinessRepository
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_source_contract_financial_allocations_postgres import seed
from tests.test_source_contract_multi_project_entries import rows

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("order", [("P2", "P1"), ("P1", "P2")])
@pytest.mark.parametrize("choice", ["automatic", "manual", "cleared", "ineligible"])
def test_scoped_attribution_moves_without_stale_or_duplicate_amounts(postgres_dsn, order, choice):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    contracts = rows()
                    await seed(cur, contracts, project="P1", code="06-11-0030", vendor="V1", amount=10)
                    await _rebuild_contract_attributions(cur, project_ids=("P1",), output_revision=1)
                    await cur.execute("select * from business_contract_attribution_rows where row_id='manual-leaf'")
                    assert (await cur.fetchone())["project_id"] == "P1"
                    # Neither another project's row nor another tenant's same
                    # row identity belongs to either scoped rebuild.
                    await cur.execute("""insert into business_contract_attribution_rows
                        (org_id,row_id,project_id,contract_ids_json,allocations_json,output_revision)
                        values ('local','peer-leaf','P3','["peer"]','[]',1),
                               ('peer-org','manual-leaf','P1','["private"]','[]',1)""")
                    await cur.execute("select * from business_contract_attribution_rows where row_id='peer-leaf' or org_id='peer-org' order by org_id")
                    peers = await cur.fetchall()
                    await cur.execute("""update business_flow_projection_leaf_rows
                        set recognized_project_id='P2',recognized_project_name='P2'
                        where org_id='local' and row_id='manual-leaf'""")
                    if choice in {"manual", "cleared"}:
                        ids = [contracts[0]["contract_id"]] if choice == "manual" else []
                        await cur.execute("""insert into cloud_contract_row_overrides
                            (org_id,row_id,contract_ids_json,raw_json)
                            values('local','manual-leaf',%s,'{}')""", (json.dumps(ids),))
                    if choice == "ineligible":
                        await cur.execute("update source_transactions set is_deleted=1 where record_key='retained-manual-source'")
                    await cur.execute("select * from cloud_contract_row_overrides order by row_id")
                    overrides = await cur.fetchall()
                    for revision, project in enumerate(order, start=2):
                        await _rebuild_contract_attributions(cur, project_ids=(project,), output_revision=revision)
                        if project == "P2":
                            await cur.execute("select * from business_contract_attribution_rows where org_id='local' and row_id='manual-leaf'")
                            moved = await cur.fetchone()
                            if choice == "ineligible":
                                assert moved is None
                            else:
                                assert moved["project_id"] == "P2"
                                allocations = json.loads(moved["allocations_json"])
                                assert sum(item["amount_minor"] for item in allocations) == 1000
                                expected_ids = [] if choice == "cleared" else [contracts[0]["contract_id"]]
                                assert json.loads(moved["contract_ids_json"]) == expected_ids
                                if choice == "cleared":
                                    assert all(item["basis"] == "manual_contract_cleared" for item in allocations)
                    await cur.execute("select * from business_contract_attribution_rows where org_id='local' and project_id='P1'")
                    assert await cur.fetchall() == []
                    await cur.execute("select * from business_contract_attribution_rows where row_id='peer-leaf' or org_id='peer-org' order by org_id")
                    assert await cur.fetchall() == peers
                    await cur.execute("select * from cloud_contract_row_overrides order by row_id")
                    assert await cur.fetchall() == overrides
                    await cur.execute("select count(*) as n from business_contract_attribution_rows where org_id='local' and row_id='manual-leaf'")
                    assert (await cur.fetchone())["n"] == (0 if choice == "ineligible" else 1)
        finally:
            await repository._pool.close()

    _run_async(scenario())
