"""Real PostgreSQL acceptance for unresolved source-money cost facts."""

from business_api.canonical_cost_facts import canonical_flow_cost_facts_cte
from business_api.postgres_repository import PostgresBusinessRepository
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


def test_canonical_facts_keep_unresolved_amount_unclassified_until_manual_choice(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("""update business_flow_projection_leaf_rows
                        set recognized_cost_code='',recognized_cost_code_state='unmatched',
                            cost_code='01-00-0000',
                            warning_flags='["split_amount_mapping_unresolved"]'::jsonb
                        where row_id='published-1-0'""")
                    query = ("with " + canonical_flow_cost_facts_cte()
                             + " select cost_code,split_amount from canonical_flow_cost_facts"
                               " where row_id='published-1-0'")
                    await cur.execute(query, ("local",))
                    row = await cur.fetchone()
                    assert row["cost_code"] == "(unrecognized)"
                    assert float(row["split_amount"]) == 25
                    for state in ("user", "manual_override"):
                        await cur.execute("""update business_flow_projection_leaf_rows
                            set recognized_cost_code='01-01-0010',recognized_cost_code_state=%s
                            where row_id='published-1-0'""", (state,))
                        await cur.execute(query, ("local",))
                        assert (await cur.fetchone())["cost_code"] == "01-01-0010"
        finally:
            await repository._pool.close()

    _run_async(scenario())
