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


def test_ramp_caption_in_cost_detail_retains_secondary_address() -> None:
    import sqlite3

    from business_api.canonical_cost_facts import flow_original_project_sql

    caption = "128 Cherry Rd (112 Lot 3)"
    expression = flow_original_project_sql()
    assert expression + " as flow_project" in canonical_flow_cost_facts_cte()
    with sqlite3.connect(":memory:") as db:
        query = (f"select {expression} from (select ? as source_key, ? as desc_project, "
                 "'128 Cherry Rd | 112' as sw_project_addr, '' as desc_project_addr) source")
        assert db.execute(query, ("ramp", caption)).fetchone()[0] == caption
        assert db.execute(query, ("ramp", "")).fetchone()[0] == "128 Cherry Rd | 112"
        assert db.execute(query, ("speed_lark", caption)).fetchone()[0] == "128 Cherry Rd | 112"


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


def test_original_name_financial_group_keeps_manual_leaf_and_standard_identity_separate():
    from business_api.project_grouping import project_directory_sql, project_group_sql
    from costflow.project_map import ProjectResolution

    assert ProjectResolution(raw_token="345 Morse").key == "raw:345 Morse"
    sql = _normalized(canonical_flow_cost_facts_cte(project_scoped=True))
    assert _normalized(project_group_sql()) + " as project_id" in sql
    assert "'raw:' || btrim(leaf.recognized_project_name)" in sql
    assert "leaf.recognized_project_id,leaf.recognized_project_name" in sql
    assert "leaf.is_user_modified" in sql
    assert "source.desc_project" not in project_group_sql()
    assert "recognized_project_state,'')<>'ignored'" in sql
    directory = _normalized(project_directory_sql())
    assert "union all" in directory and "original_name_group" in directory
    assert "source.org_id=leaf.org_id" in directory
    assert "source.record_key=leaf.record_key" in directory
    assert "coalesce(source.is_deleted,0)=0" in directory
    assert "insert" not in directory and "update" not in directory


def test_raw_summary_visibility_does_not_change_standard_project_visibility():
    from business_api.postgres_read_models import (
        NO_VALUE,
        YES_VALUE,
        _effective_show_in_cost_summary,
    )

    assert _effective_show_in_cost_summary({}) == NO_VALUE
    assert _effective_show_in_cost_summary({"project_raw_json": {"original_name_group": True}}) == YES_VALUE
    assert _effective_show_in_cost_summary({"project_raw_json": {"original_name_group": True},
                                            "show_in_cost_summary": "no"}) == NO_VALUE


def test_project_directory_json_literal_preserves_native_storage_type():
    from business_api.postgres_read_models import _json_dict
    from business_api.project_grouping import project_directory_sql

    sql = _normalized(project_directory_sql())
    assert "'{\"original_name_group\":true}' as raw_json" in sql
    assert "raw_json,revision,is_deleted" in sql
    assert "::jsonb as raw_json" not in sql
    assert "raw_json::" not in sql
    for raw in (None, "", "not json", "null", "[]"):
        assert _json_dict(raw) == {}
    for raw in ({"original_name_group": True}, '{"original_name_group":true}'):
        assert _json_dict(raw) == {"original_name_group": True}
