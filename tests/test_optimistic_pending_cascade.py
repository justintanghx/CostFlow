from __future__ import annotations

from costflow.app.controllers.editing import EditingMixin
from costflow.views.grid import GridModel
from costflow.views.grid_columns import GridRow, ViewMode


def _amount(value: object) -> float:
    return float(str(value or "0").replace(",", "") or 0.0)


def _header(code: str, *, budget: float, incurred: float, own_incurred: float) -> GridRow:
    row = GridRow(
        row_id=f"cc-{code}",
        record_id=-1,
        level=0,
        is_group=True,
    )
    row.raw_cells.update(
        {
            "cc_code": code,
            "pending_override_value": None,
            "__footer_own": {
                "bg_amount": budget if code.endswith("0010") else 0.0,
                "subject_incurred_dynamic_cost": own_incurred,
                "subject_unincurred_dynamic_cost": 0.0,
                "subject_dynamic_cost": own_incurred,
                "subject_budget_overrun": 0.0,
                "subject_budget_surplus": 0.0,
            },
        }
    )
    row.cells.update(
        {
            "bg_amount": f"{budget:,.2f}",
            "subject_incurred_dynamic_cost": f"{incurred:,.2f}",
        }
    )
    return row


class _Grid:
    def __init__(self, model: GridModel) -> None:
        self._model = model
        self.footer = None

    def grid_model(self) -> GridModel:
        return self._model

    def set_footer_row(self, footer) -> None:
        self.footer = footer


class _Window(EditingMixin):
    def __init__(self, grid: _Grid) -> None:
        self._v2_view_mode = ViewMode.COST_CODE
        self._v2_hidden_keys = set()
        self._v2_dyn_grid = grid
        self.summary_footer = None

    def _v2_update_grid_summary_bar(self, _records, _rows, *, footer=None) -> None:
        self.summary_footer = footer


def test_optimistic_pending_edit_cascades_up_until_a_manual_parent_lock(qapp) -> None:
    rows = [
        _header("01-00-0000", budget=2000, incurred=1900, own_incurred=400),
        _header("01-10-0000", budget=2000, incurred=1500, own_incurred=300),
        _header("01-10-0010", budget=2000, incurred=1200, own_incurred=1200),
    ]
    model = GridModel()
    model.set_view_mode(ViewMode.COST_CODE)
    model.set_rows(rows)
    grid = _Grid(model)
    window = _Window(grid)

    def pending(code: str) -> float:
        row = next(r for r in model.rows() if r.raw_cells.get("cc_code") == code)
        return _amount(row.cells.get("subject_unincurred_dynamic_cost"))

    window._v2_optimistic_three_cols_patch(
        "cc-01-10-0010", "subject_unincurred_dynamic_cost", "900"
    )
    assert [pending(code) for code in ("01-10-0010", "01-10-0000", "01-00-0000")] == [
        900,
        600,
        200,
    ]
    assert _amount(grid.footer.cells["subject_unincurred_dynamic_cost"]) == 200
    assert _amount(grid.footer.cells["subject_dynamic_cost"]) == 2100

    window._v2_optimistic_three_cols_patch(
        "cc-01-10-0000", "subject_unincurred_dynamic_cost", "700"
    )
    assert [pending(code) for code in ("01-10-0010", "01-10-0000", "01-00-0000")] == [
        900,
        700,
        300,
    ]

    window._v2_optimistic_three_cols_patch(
        "cc-01-00-0000", "subject_unincurred_dynamic_cost", "150"
    )
    window._v2_optimistic_three_cols_patch(
        "cc-01-10-0010", "subject_unincurred_dynamic_cost", "950"
    )
    assert [pending(code) for code in ("01-10-0010", "01-10-0000", "01-00-0000")] == [
        950,
        700,
        150,
    ]

    window._v2_optimistic_three_cols_patch(
        "cc-01-00-0000", "subject_unincurred_dynamic_cost", ""
    )
    assert pending("01-00-0000") == 0
    parent = next(
        row for row in model.rows() if row.raw_cells.get("cc_code") == "01-00-0000"
    )
    assert parent.raw_cells["pending_override_value"] == "0"
    assert _amount(grid.footer.cells["subject_dynamic_cost"]) == 1900
    assert window.summary_footer is grid.footer
