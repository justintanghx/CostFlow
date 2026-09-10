from __future__ import annotations

from typing import Any

from business_api.analysis_projections import _load_payment_rows, _load_supplier_rows
from business_api.canonical_cost_facts import canonical_flow_cost_facts_cte
from business_api.widget_projections import _dynamic_events


def _normalized(value: str) -> str:
    return " ".join(value.casefold().split())


def test_canonical_flow_cost_fact_interface_owns_lineage_and_manual_overlays() -> None:
    sql = _normalized(canonical_flow_cost_facts_cte())

    assert "canonical_flow_cost_facts.v1" in sql
    assert "canonical_flow_cost_facts as not materialized" in sql
    assert "leaf.row_id" in sql
    assert "leaf.recognized_project_name" in sql
    assert "as flow_project" in sql
    assert "leaf.recognized_cost_code" in sql
    assert "as flow_cost_code" in sql
    assert "leaf.split_amount" in sql
    assert "as flow_amount" in sql
    assert "as include_in_dynamic" in sql
    assert "include_state.column='include_in_dynamic'" in sql
    assert "amount_state.column='amount'" in sql
    assert "remark_state.column='remark'" in sql
    assert "coalesce(nullif(amount_state.value,''),source.amount)" in sql
    assert "manual.leaf_overrides_json::jsonb ? 'remark'" in sql
    assert "else coalesce(remark_state.value,source.remark,'') end as remark" in sql


def test_supplier_and_payment_read_the_same_canonical_cost_fact_interface() -> None:
    supplier_calls: list[str] = []
    payment_calls: list[str] = []

    def supplier_fetchall(query: str, _params: tuple[Any, ...]) -> list[dict[str, Any]]:
        supplier_calls.append(_normalized(query))
        return []

    def payment_fetchall(query: str, _params: tuple[Any, ...]) -> list[dict[str, Any]]:
        payment_calls.append(_normalized(query))
        return []

    assert _load_supplier_rows(
        supplier_fetchall,
        org_id="local",
        project_ids=("project-1",),
    ) == []
    assert _load_payment_rows(
        payment_fetchall,
        org_id="local",
        project_ids=("project-1",),
        record_keys=(),
        granularity="month",
    ) == []
    assert _dynamic_events(
        payment_fetchall,
        org_id="local",
        project_ids=("project-1",),
    ) == []

    supplier_sql = next(sql for sql in supplier_calls if "leaf_groups as" in sql)
    payment_sql = next(sql for sql in payment_calls if "group by fact.project_id" in sql)
    timeline_sql = next(sql for sql in payment_calls if "source.request_no" in sql)
    for sql in (supplier_sql, payment_sql, timeline_sql):
        assert "canonical_flow_cost_facts.v1" in sql
        assert "fact.include_in_dynamic='yes'" in sql
    assert "p1_effective_in_dynamic" not in supplier_sql
    assert "dynamic.column='include_in_dynamic'" not in supplier_sql
    supplier_eligible_sql = supplier_sql.split("eligible as (", 1)[1]
    assert "source.payee" not in supplier_eligible_sql
    assert "fact.payee" in supplier_eligible_sql
    assert "cell.column='include_in_dynamic'" not in payment_sql
    assert "cell.column='include_in_dynamic'" not in timeline_sql
