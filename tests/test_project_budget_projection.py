from __future__ import annotations

from costflow.services.project_budget_projection import (
    budget_contribution_rows,
    budget_rows_by_project_and_code,
    code_budget_amount,
)


def _version(*, budget_amount: float = 7378.82) -> dict:
    return {
        "project_id": "P1",
        "budget_amount": budget_amount,
        "summary_row_index": 3,
        "summary_row_manual": 1,
        "is_deleted": 0,
        "snapshot_json": {
            "values": [
                ["Cost Code", "Item", "Qty", "Unit", "Price", "Budget", "Remark"],
                ["12-30-0020", "Cabinet Materials", "", "", "", "7378.82", ""],
                ["", "Material", "1", "SET", "7201.09", "7201.09", ""],
                ["", "Hardware", "65", "SET", "2.50", "177.73", ""],
                ["99-99-9999", "Below manual total", "1", "EA", "500", "500", ""],
            ]
        },
        "column_label_map_json": {
            "0": "cost_code",
            "1": "item",
            "2": "quantity",
            "3": "unit",
            "4": "unit_price",
            "5": "budget",
            "6": "remark",
        },
        "recognized_json": {
            "1": {"cost_code": "12-30-0020 Cabinet Materials"},
            "2": {"cost_code": "12-30-0020 Cabinet Materials"},
            "3": {"cost_code": "12-30-0020 Cabinet Materials"},
            "4": {"cost_code": "99-99-9999 Excluded"},
        },
    }


def test_normalizes_actual_version_snapshot_and_preserves_manual_cutoff() -> None:
    by_project = budget_rows_by_project_and_code(
        [_version()],
        resolve_cost_code=lambda value: value.split()[0],
    )

    rows = by_project["P1"]["12-30-0020"]
    assert [row["is_breakdown"] for row in rows] == [False, True, True]
    assert "99-99-9999" not in by_project["P1"]
    assert code_budget_amount(rows) == 7378.82
    assert len(budget_contribution_rows(rows)) == 1


def test_rolled_rows_do_not_double_count_an_existing_own_total() -> None:
    rows = [
        {"budget": "1000", "is_breakdown": False, "is_rolled": False},
        {"budget": "600", "is_breakdown": False, "is_rolled": True},
    ]

    assert code_budget_amount(rows) == 1000.0
