from __future__ import annotations

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import ProjectIndex
from costflow.schema import Record
from costflow.split_engine import SplitEngine, SplitRow
from costflow.views.grid_columns import ViewMode
from costflow.views.presenter import build_rows


def _fixture():
    codes = CostCodeIndex(
        [
            CostCodeEntry("01-00-0000", "Root", "Root", "一级", 1),
            CostCodeEntry("01-10-0000", "Group", "Group", "二级", 2),
            CostCodeEntry("01-10-0010", "Leaf", "Leaf", "三级", 3),
        ]
    )
    engine = SplitEngine(ProjectIndex([]), codes)
    records = []
    for record_id, code, amount in (
        (1, "01-10-0010", 1200.0),
        (2, "01-10-0000", 300.0),
        (3, "01-00-0000", 400.0),
    ):
        record = Record(
            record_id=record_id,
            excel_row=record_id + 1,
            raw={},
            effective={
                "flow_type": "Speed Lark",
                "status": "Approved",
                "amount": str(amount),
            },
        )
        row = SplitRow(
            row_id=f"{record_id}-leaf",
            record_id=record_id,
            parent_row_id=f"{record_id}-parent",
            level=2,
            sort_order=0,
            project_name="Alpha",
            cost_code=code,
            split_amount=amount,
            recognized_project_id="P1",
            recognized_project_name="Alpha",
            recognized_project_state="confirmed",
            recognized_cost_code=code,
            recognized_cost_code_state="confirmed",
        )
        engine.rows_by_record[record_id] = [row]
        engine.all_rows[row.row_id] = row
        records.append(record)
    budgets = {
        ("P1", code): {"budget": 2000.0}
        for code in ("01-00-0000", "01-10-0000", "01-10-0010")
    }
    return records, engine, codes, budgets


def _summary(overrides=None):
    records, engine, codes, budgets = _fixture()
    rows = build_rows(
        records,
        engine,
        codes,
        view_mode=ViewMode.COST_SUMMARY,
        budgets=budgets,
        analysis_overrides=overrides or {},
    )
    assert len(rows) == 1
    return rows[0]


def test_legacy_cost_summary_consumes_l1_scope_instead_of_project_total_recalc():
    row = _summary()

    assert row.cells["summary_budget_amount"] == "2,000.00"
    assert row.cells["summary_incurred_cost"] == "1,900.00"
    assert row.cells["summary_pending_cost"] == "100.00"
    assert row.cells["summary_dynamic_cost"] == "2,000.00"
    assert row.cells["summary_budget_overrun"] == ""


def test_legacy_cost_summary_honors_manual_lock_and_upward_only_cascade():
    row = _summary(
        {
            "cc-01-10-0010": {"subject_unincurred_dynamic_cost": "900"},
            "cc-01-10-0000": {"subject_unincurred_dynamic_cost": "700"},
            "cc-01-00-0000": {"subject_unincurred_dynamic_cost": "150"},
        }
    )

    assert row.cells["summary_pending_cost"] == "150.00"
    assert row.cells["summary_dynamic_cost"] == "2,050.00"
    assert row.cells["summary_budget_overrun"] == "50.00"
    assert row.cells["summary_budget_surplus"] == ""
