"""FLOW display and filter SQL consume effective assignments, not saved pending IDs."""

from business_api.canonical_cost_facts import effective_contract_ids_sql
from business_api.postgres_read_models import (
    PostgresReadModelProvider,
    _flow_canonical_row_sql,
    _flow_query_cell_sql,
)


def test_flow_detail_and_filter_share_effective_pending_contract_expression():
    calls = []

    def fetch(sql, params):
        calls.append(sql)
        return []

    provider = PostgresReadModelProvider("", query_runner=fetch)
    assert provider.flow_patch_rows(project_ids=(), row_ids=("retained-manual",)) == []
    detail_sql = next(sql for sql in calls if "as attributed_contract_entries" in sql)
    assert "coalesce(leaf.warning_flags::text, manual.warning_flags, '[]') as warning_flags" in detail_sql
    effective = effective_contract_ids_sql()
    assert effective + " as contract_ids_json" in detail_sql
    assert f"jsonb_array_elements_text(({effective})::jsonb)" in detail_sql
    assert effective in _flow_query_cell_sql("attributed_contract")
    assert effective in _flow_canonical_row_sql()
