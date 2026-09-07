from __future__ import annotations

from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt

from costflow import ui_colors
from costflow.app.controllers.grid_controller import GridMixin
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.cost_code_display import format_cost_code_display
from costflow.db import CostCodeDictDAO, Database
from costflow.project_map import ProjectIndex
from costflow.schema import Record
from costflow.services.analysis_views import AnalysisRow
from costflow.services.indicator_views import contract_unit_rates
from costflow.services.runtime_presentation import normalize_runtime_presentation_row
from costflow.split_engine import SplitEngine, SplitRow
from costflow.views.grid import Grid
from costflow.views.grid_columns import ViewMode
from costflow.views.metrics_view import build_building_matrix
from costflow.views.presenter import (
    build_cost_code_dict_rows,
    build_off_process_rows_from_source,
    build_rows,
)
from costflow.views.scoped_workbench_dialog import _analysis_to_grid_row


def _cost_codes() -> CostCodeIndex:
    return CostCodeIndex(
        [
            CostCodeEntry("06-11-0010", "Framing Labor"),
            CostCodeEntry("09-91-0010", ""),
        ]
    )


def test_shared_cost_code_display_combines_one_code_with_english_description() -> None:
    display = format_cost_code_display("06-11-0010", "Framing Labor")

    assert display.text == "06-11-0010 Framing Labor"
    assert display.matched is True
    assert display.unmatched is False


@pytest.mark.parametrize(
    "legacy_value",
    [
        "001-2100 预留金",
        "01-21-0000 预留金",
        "01-21-0000 Stale wording",
    ],
)
def test_shared_cost_code_display_replaces_legacy_suffix_with_authoritative_identity(
    legacy_value: str,
) -> None:
    display = format_cost_code_display(
        legacy_value,
        descriptions_by_code={"01-21-0000": "Allowances"},
    )

    assert display.text == "01-21-0000 Allowances"
    assert display.matched is True


def test_shared_cost_code_display_preserves_unknown_source_text_for_yellow_review() -> None:
    display = format_cost_code_display(
        "ABC 原始值",
        descriptions_by_code={"01-21-0000": "Allowances"},
    )

    assert display.text == "ABC 原始值"
    assert display.unmatched is True


@pytest.mark.parametrize(
    ("code", "description", "expected_text", "expected_matched"),
    [
        (
            "06-11-0010 | 09-10-0010",
            "Framing Labor | Gypsum Board",
            "06-11-0010 Framing Labor | 09-10-0010 Gypsum Board",
            True,
        ),
        ("99-99-9999", "", "99-99-9999", False),
        ("09-91-0010", "   ", "09-91-0010", False),
        (
            "06-11-0010|09-10-0010",
            "Framing Labor|Gypsum Board",
            "06-11-0010 Framing Labor | 09-10-0010 Gypsum Board",
            True,
        ),
        (
            "06-11-0010|99-99-9999|09-10-0010",
            "Framing Labor||Gypsum Board",
            "06-11-0010 Framing Labor | 99-99-9999 | 09-10-0010 Gypsum Board",
            False,
        ),
    ],
)
def test_shared_cost_code_display_pairs_each_delimited_token(
    code: str,
    description: str,
    expected_text: str,
    expected_matched: bool,
) -> None:
    display = format_cost_code_display(code, description)

    assert display.text == expected_text
    assert display.matched is expected_matched
    assert display.unmatched is (bool(code) and not expected_matched)


@pytest.mark.parametrize(
    ("code", "description", "entries", "expected_text", "expected_matched"),
    [
        (
            "06-11-0010",
            "Framing Labor",
            (("06-11-0010", "Framing Labor"),),
            "06-11-0010 Framing Labor",
            True,
        ),
        (
            "06-11-0010 | 09-10-0010",
            "Framing Labor | Gypsum Board",
            (
                ("06-11-0010", "Framing Labor"),
                ("09-10-0010", "Gypsum Board"),
            ),
            "06-11-0010 Framing Labor | 09-10-0010 Gypsum Board",
            True,
        ),
        ("99-99-9999", "", (), "99-99-9999", False),
        (
            "09-91-0010",
            "   ",
            (("09-91-0010", "   "),),
            "09-91-0010",
            False,
        ),
        (
            "06-11-0010|99-99-9999|09-10-0010",
            "Framing Labor||Gypsum Board",
            (
                ("06-11-0010", "Framing Labor"),
                ("09-10-0010", "Gypsum Board"),
            ),
            "06-11-0010 Framing Labor | 99-99-9999 | 09-10-0010 Gypsum Board",
            False,
        ),
    ],
    ids=("single", "compound", "unknown", "blank-description", "delimiter"),
)
def test_cost_code_display_is_identical_across_actual_presentation_paths(
    code: str,
    description: str,
    entries: tuple[tuple[str, str], ...],
    expected_text: str,
    expected_matched: bool,
) -> None:
    cost_codes = CostCodeIndex(
        [CostCodeEntry(entry_code, entry_description) for entry_code, entry_description in entries]
    )
    combined_by_code = {entry.code: entry.combined for entry in cost_codes.ordered}

    indicator = contract_unit_rates(
        [
            {
                "id": "contract-1",
                "fallback_project_id": "P-1",
                "lines": [{"project_id": "P-1", "code": code, "amount": 10}],
            }
        ],
        {"P-1": {}},
        combined_by_code=combined_by_code,
    )[0]

    metric_table = build_building_matrix(
        {"P-1": {code: {"budget": 10, "dynamic": 10}}},
        ["P-1"],
        code_list=[(code, 3)],
        combined_by_code=combined_by_code,
    )
    metric = next(
        row for row in metric_table.rows if row.raw_cells.get("cost_code") == code
    )

    engine = SplitEngine(ProjectIndex([]), cost_codes)
    raw = {
        "amount": "10",
        "status": "Approved",
        "flow_type": "Speed Lark",
        "sw_cost_code": code,
    }
    record = Record(record_id=1, excel_row=1, raw=raw, effective=dict(raw), derived={})
    engine.rows_by_record[1] = [
        SplitRow(
            row_id="1-L0",
            record_id=1,
            parent_row_id=None,
            level=0,
            sort_order=0,
            cost_code=code,
            recognized_cost_code=code,
            split_amount=10,
        )
    ]
    presenter = build_rows(
        [record],
        engine,
        cost_codes,
        view_mode=ViewMode.FLOW,
    )[0]

    scoped = _analysis_to_grid_row(
        AnalysisRow(
            row_key="scope-row",
            section="confirmed",
            group_key=code,
            values={"scope_cost_code": code, "flow_cost_code": code},
        ),
        ViewMode.COST_CODE,
        cost_codes,
    )

    runtime_values = {
        "row_key": "runtime-row",
        "row_id": "runtime-row",
        "record_id": 1,
        "row_kind": "detail",
        "is_group": False,
        "level": 3,
        "flow_cost_code": code,
        "flow_cost_code_description": description,
        "flow_cost_code_all_matched": expected_matched,
        "recognized_cost_code": code,
        "recognized_cost_code_description": description,
        "recognized_project_id": "P-1",
        "recognized_project_name": "Alpha",
    }
    runtime_presentation, runtime = normalize_runtime_presentation_row(
        "flow",
        row_key="runtime-row",
        raw=runtime_values,
        values=runtime_values,
    )

    assert {
        indicator["cost_code_label"],
        metric.cells["mx_code"],
    } == {expected_text}
    # Source process columns are not recognized fields. Dictionary changes
    # must not relabel or mark the source text in any display path.
    assert presenter.cells["sw_cost_code"] == code
    assert scoped.cells["sw_cost_code"] == code
    assert runtime["sw_cost_code"] == code
    assert indicator["cost_code_matched"] is expected_matched

    expected_yellow = not expected_matched
    assert ("mx_code" in metric.cell_backgrounds) is expected_yellow
    assert "sw_cost_code" not in presenter.cell_backgrounds
    assert "sw_cost_code" not in scoped.cell_backgrounds
    assert "sw_cost_code" not in runtime_presentation["cell_backgrounds"]
    assert "sw_cost_code" not in presenter.tooltips
    assert "sw_cost_code" not in scoped.tooltips
    assert "sw_cost_code" not in runtime_presentation["tooltips"]

    assert indicator["cost_code"] == code
    assert metric.raw_cells["cost_code"] == code
    assert presenter.raw_cells["sw_cost_code"] == code
    assert scoped.raw_cells["flow_cost_code"] == code
    assert runtime["flow_cost_code"] == code


def test_scoped_workbench_cost_code_cells_use_dictionary_display_and_raw_identity() -> None:
    row = AnalysisRow(
        row_key="scope:06-11-0010",
        section="confirmed",
        group_key="06-11-0010",
        values={
            "scope_cost_code": "06-11-0010",
            "flow_cost_code": "06-11-0010",
        },
    )

    displayed = _analysis_to_grid_row(row, ViewMode.COST_CODE, _cost_codes())

    assert displayed.cells["cc_code"] == "06-11-0010 Framing Labor"
    assert displayed.cells["sw_cost_code"] == "06-11-0010"
    assert displayed.raw_cells["scope_cost_code"] == "06-11-0010"
    assert displayed.raw_cells["flow_cost_code"] == "06-11-0010"
    assert "cc_code" not in displayed.cell_backgrounds


def test_flow_process_columns_stay_record_level_when_split_leaf_has_allocations() -> None:
    cost_codes = CostCodeIndex(
        [
            CostCodeEntry("06-11-0010", "Framing Labor"),
            CostCodeEntry("09-10-0010", "Gypsum Board"),
        ]
    )
    source = {
        "amount": "200",
        "status": "Approved",
        "flow_type": "Speed Lark",
        "sw_project_addr": "Source Project A | Source Project B",
        "sw_cost_code": "06-11-0010 | 09-10-0010",
    }
    record = Record(
        record_id=33,
        excel_row=33,
        raw=dict(source),
        effective=dict(source),
        derived={},
    )
    engine = SplitEngine(ProjectIndex([]), cost_codes)
    engine.rows_by_record[33] = [
        SplitRow(
            row_id="33-L3-0",
            record_id=33,
            parent_row_id="33-L1",
            level=3,
            sort_order=1,
            project_name="Allocated Project A",
            cost_code="06-11-0010",
            recognized_project_name="Allocated Project A",
            recognized_cost_code="06-11-0010",
            split_amount=100,
        ),
        SplitRow(
            row_id="33-L3-1",
            record_id=33,
            parent_row_id="33-L1",
            level=3,
            sort_order=2,
            project_name="Allocated Project B",
            cost_code="09-10-0010",
            recognized_project_name="Allocated Project B",
            recognized_cost_code="09-10-0010",
            split_amount=100,
        ),
    ]
    engine.all_rows.update({row.row_id: row for row in engine.rows_by_record[33]})

    rows = build_rows([record], engine, cost_codes, view_mode=ViewMode.FLOW)

    assert len(rows) == 2
    assert {row.cells["project_name"] for row in rows} == {
        "Source Project A | Source Project B"
    }
    assert {row.cells["sw_cost_code"] for row in rows} == {
        "06-11-0010 | 09-10-0010"
    }
    assert {row.raw_cells["sw_cost_code"] for row in rows} == {
        "06-11-0010 | 09-10-0010"
    }


def test_scoped_workbench_unmatched_cost_code_keeps_source_and_is_yellow() -> None:
    row = AnalysisRow(
        row_key="scope:99-99-9999",
        section="confirmed",
        group_key="99-99-9999",
        values={
            "scope_cost_code": "99-99-9999",
            "flow_cost_code": "99-99-9999",
            "cost_code_description": "Stale Snapshot Description",
            "flow_cost_code_description": "Stale Flow Snapshot Description",
        },
    )

    displayed = _analysis_to_grid_row(row, ViewMode.FEE_CATEGORY, _cost_codes())

    assert displayed.cells["fee_cc_code"] == "99-99-9999"
    assert displayed.cells["sw_cost_code"] == "99-99-9999"
    assert displayed.raw_cells["scope_cost_code"] == "99-99-9999"
    assert displayed.cell_backgrounds["fee_cc_code"] == ui_colors.RECOGNITION_UNMATCHED
    assert "sw_cost_code" not in displayed.cell_backgrounds


def test_scoped_fee_category_never_republishes_legacy_forecast_values() -> None:
    row = AnalysisRow(
        row_key="scope:06-11-0010",
        section="confirmed",
        group_key="06-11-0010",
        values={
            "scope_cost_code": "06-11-0010",
            "fee_budget_amount": 100,
            "fee_incurred_dynamic_cost": 25,
            "fee_unincurred_dynamic_cost": 75,
            "fee_dynamic_cost": 100,
            "fee_budget_overrun": 5,
            "fee_budget_surplus": 10,
        },
    )

    displayed = _analysis_to_grid_row(row, ViewMode.FEE_CATEGORY, _cost_codes())

    assert displayed.cells["fee_budget_amount"] == "100.00"
    assert displayed.cells["fee_incurred_dynamic_cost"] == "25.00"
    assert displayed.cells["fee_unincurred_dynamic_cost"] == ""
    assert displayed.cells["fee_dynamic_cost"] == ""
    assert displayed.cells["fee_budget_overrun"] == ""
    assert displayed.cells["fee_budget_surplus"] == ""


def test_scoped_project_metrics_never_publish_project_id_as_cost_code() -> None:
    row = AnalysisRow(
        row_key="metrics:P-1",
        section="confirmed",
        group_key="P-1",
        values={"project_id": "P-1", "project_name": "Alpha"},
    )

    displayed = _analysis_to_grid_row(row, ViewMode.METRICS, _cost_codes())

    assert displayed.cells["metric_cc_code"] == ""
    assert displayed.raw_cells["project_id"] == "P-1"


def test_cost_code_dictionary_cell_combines_english_but_keeps_edit_identity(tmp_path) -> None:
    db = Database(str(tmp_path / "cost-code-display.db"))
    try:
        dao = CostCodeDictDAO(db)
        dao.upsert("local", "06-11-0010", description="Framing Labor")
        dao.upsert("local", "09-91-0010", description="")

        by_code = {
            row.raw_cells.get("code"): row
            for row in build_cost_code_dict_rows(db)
            if row.raw_cells.get("code")
        }

        assert by_code["06-11-0010"].cells["ccd_code"] == "06-11-0010 Framing Labor"
        assert by_code["06-11-0010"].raw_cells["code"] == "06-11-0010"
        assert by_code["09-91-0010"].cells["ccd_code"] == "09-91-0010"
        assert (
            by_code["09-91-0010"].cell_backgrounds["ccd_code"]
            == ui_colors.RECOGNITION_UNMATCHED
        )
    finally:
        db.close()


def test_cost_code_dictionary_editor_receives_bare_code_and_emits_bare_old_value(
    tmp_path,
    qapp,
) -> None:
    db = Database(str(tmp_path / "cost-code-edit.db"))
    grid = Grid()
    try:
        CostCodeDictDAO(db).upsert(
            "local",
            "06-11-0010",
            description="Framing Labor",
        )
        row = build_cost_code_dict_rows(db)[0]
        grid.apply_state(rows=[row], mode=ViewMode.COST_CODE_DICT)
        model = grid.grid_model()
        column = next(
            index for index, item in enumerate(model.columns()) if item.key == "ccd_code"
        )
        index = model.index(0, column)
        emitted: list[tuple[str, str, str, str]] = []
        grid.cellEdited.connect(lambda *args: emitted.append(args))

        assert model.data(index, Qt.ItemDataRole.DisplayRole) == (
            "06-11-0010 Framing Labor"
        )
        assert model.data(index, Qt.ItemDataRole.EditRole) == "06-11-0010"
        assert model.setData(index, "06-11-0010", Qt.ItemDataRole.EditRole)
        assert emitted == []
        assert model.data(index, Qt.ItemDataRole.DisplayRole) == (
            "06-11-0010 Framing Labor"
        )

        assert model.setData(index, "06-11-0020", Qt.ItemDataRole.EditRole)
        assert emitted == [
            ("cost-code-dict-06-11-0010", "ccd_code", "06-11-0010", "06-11-0020")
        ]
    finally:
        grid.deleteLater()
        db.close()


def test_off_process_cost_code_display_does_not_replace_stored_code() -> None:
    source = {
        "id": "off-1",
        "project_name": "Alpha",
        "cost_code": "06-11-0010",
        "amount": "25",
        "cost_item": "",
        "cost_desc": "",
        "payee": "",
        "pay_date": "",
        "include_in_dynamic": "yes",
    }

    row = build_off_process_rows_from_source([source], _cost_codes())[0]

    assert row.cells["op_cost_code"] == "06-11-0010 Framing Labor"
    assert row.raw_cells["cost_code"] == "06-11-0010"


def test_presenter_cost_code_columns_combine_english_and_yellow_missing_description() -> None:
    cost_codes = _cost_codes()
    engine = SplitEngine(ProjectIndex([]), cost_codes)
    budgets = {
        ("*", "06-11-0010"): {"budget": "100", "quantity": "10"},
        ("*", "09-91-0010"): {"budget": "50", "quantity": "5"},
    }

    subject = build_rows(
        [],
        engine,
        cost_codes,
        view_mode=ViewMode.COST_CODE,
        budgets=budgets,
    )
    metrics = build_rows(
        [],
        engine,
        cost_codes,
        view_mode=ViewMode.METRICS,
        budgets=budgets,
    )
    fees = build_rows(
        [],
        engine,
        cost_codes,
        view_mode=ViewMode.FEE_CATEGORY,
        budgets=budgets,
    )

    subject_known = next(row for row in subject if row.raw_cells.get("cc_code") == "06-11-0010")
    subject_blank = next(row for row in subject if row.raw_cells.get("cc_code") == "09-91-0010")
    metric_known = next(
        row for row in metrics if row.raw_cells.get("metric_cc_code") == "06-11-0010"
    )
    metric_blank = next(
        row for row in metrics if row.raw_cells.get("metric_cc_code") == "09-91-0010"
    )
    fee_known = next(row for row in fees if row.raw_cells.get("fee_cc_code") == "06-11-0010")
    fee_blank = next(row for row in fees if row.raw_cells.get("fee_cc_code") == "09-91-0010")

    assert subject_known.cells["cc_code"] == "06-11-0010 Framing Labor"
    assert metric_known.cells["metric_cc_code"] == "06-11-0010 Framing Labor"
    assert fee_known.cells["fee_cc_code"] == "06-11-0010 Framing Labor"
    for row, key in (
        (subject_blank, "cc_code"),
        (metric_blank, "metric_cc_code"),
        (fee_blank, "fee_cc_code"),
    ):
        assert row.cells[key] == "09-91-0010"
        assert row.cell_backgrounds[key] == ui_colors.RECOGNITION_UNMATCHED


def test_flow_source_code_with_missing_english_description_is_yellow() -> None:
    cost_codes = _cost_codes()
    engine = SplitEngine(ProjectIndex([]), cost_codes)
    raw = {
        "amount": "10",
        "status": "Approved",
        "flow_type": "Speed Lark",
        "sw_cost_code": "09-91-0010",
    }
    record = Record(record_id=1, excel_row=1, raw=raw, effective=dict(raw), derived={})
    engine.rows_by_record[1] = [
        SplitRow(
            row_id="1-L0",
            record_id=1,
            parent_row_id=None,
            level=0,
            sort_order=0,
            cost_code="09-91-0010",
            recognized_cost_code="09-91-0010",
            split_amount=10,
        )
    ]

    row = build_rows(
        [record],
        engine,
        cost_codes,
        view_mode=ViewMode.FLOW,
    )[0]

    assert row.cells["sw_cost_code"] == "09-91-0010"
    assert row.raw_cells["sw_cost_code"] == "09-91-0010"
    assert "sw_cost_code" not in row.cell_backgrounds

    subject_rows = build_rows(
        [record],
        engine,
        cost_codes,
        view_mode=ViewMode.COST_CODE,
    )
    code_rows = [
        item for item in subject_rows if item.raw_cells.get("cc_code") == "09-91-0010"
    ]
    assert len(code_rows) == 2
    assert all(item.cells["cc_code"] == "09-91-0010" for item in code_rows)
    assert all(
        item.cell_backgrounds["cc_code"] == ui_colors.RECOGNITION_UNMATCHED
        for item in code_rows
    )


def test_multi_source_codes_preserve_original_tokens_without_recognition_warnings() -> None:
    values = {
        "row_key": "flow-multi-code",
        "row_id": "flow-multi-code",
        "record_id": 1,
        "row_kind": "detail",
        "is_group": False,
        "level": 3,
        "flow_cost_code": "06-11-0010 | 99-99-9999 | 09-10-0010",
        "flow_cost_code_description": "Framing Labor |  | Gypsum Board",
        "flow_cost_code_all_matched": False,
        "recognized_cost_code": "06-11-0010",
        "recognized_cost_code_description": "Framing Labor",
        "recognized_project_id": "P-1",
        "recognized_project_name": "Alpha",
    }

    presentation, displayed = normalize_runtime_presentation_row(
        "flow",
        row_key="flow-multi-code",
        raw=values,
        values=values,
    )

    assert displayed["sw_cost_code"] == (
        "06-11-0010 | 99-99-9999 | 09-10-0010"
    )
    assert displayed["flow_cost_code"] == (
        "06-11-0010 | 99-99-9999 | 09-10-0010"
    )
    assert "sw_cost_code" not in presentation["cell_backgrounds"]
    assert "sw_cost_code" not in presentation["tooltips"]


def test_legacy_cloud_flow_fallback_uses_dictionary_display_only_at_cell_boundary() -> None:
    result = SimpleNamespace(
        detail_rows=(
            {
                "source_key": "speed_lark",
                "record_key": "known",
                "recognized_project_id": "P-1",
                "recognized_cost_code": "06-11-0010",
                "cost_code": "06-11-0010",
                "flow_cost_code": "06-11-0010",
                "split_amount": "10",
            },
            {
                "source_key": "ramp",
                "record_key": "unknown",
                "recognized_project_id": "P-1",
                "recognized_cost_code": "99-99-9999",
                "cost_code": "99-99-9999",
                "flow_cost_code": "99-99-9999",
                "recognized_cost_code_description": "Stale Snapshot Description",
                "flow_cost_code_description": "Stale Flow Snapshot Description",
                "split_amount": "20",
            },
        )
    )
    window = SimpleNamespace(
        _business_api_flow_projection_result=result,
        _business_api_flow_projection_state="api_live",
        _costflow_cost_codes=_cost_codes(),
    )

    rows = GridMixin._v2_cloud_flow_projection_rows(window)

    assert rows[0].cells["recognized_cost_code"] == "06-11-0010 Framing Labor"
    assert rows[0].cells["sw_cost_code"] == "06-11-0010"
    assert rows[0].raw_cells["recognized_cost_code"] == "06-11-0010"
    assert rows[1].cells["recognized_cost_code"] == "99-99-9999"
    assert (
        rows[1].cell_backgrounds["recognized_cost_code"]
        == ui_colors.RECOGNITION_UNMATCHED
    )
    assert "sw_cost_code" not in rows[1].cell_backgrounds


@pytest.mark.parametrize("source", ["  unknown source | raw note  ", ""])
@pytest.mark.parametrize("view", ["flow", "cost_code"])
def test_raw_process_code_keeps_whitespace_empty_and_old_warning_metadata(source, view):
    values = {
        "row_kind": "detail", "row_id": "leaf", "record_id": 1, "level": 3,
        "source_key": "speed_lark", "record_key": "process-1", "is_group": False,
        "cost_code_level": 4, "parent_row_key": "header", "merge_group": "",
        "shared_columns": [], "span_overrides": {}, "default_collapsed": False, "footer_own": {},
        "flow_cost_code": source, "sw_cost_code": "outdated enriched display",
        "recognized_cost_code": "99-99-9999", "recognized_cost_code_state": "unmatched",
        "cell_backgrounds": {"sw_cost_code": ui_colors.RECOGNITION_UNMATCHED},
        "tooltips": {"sw_cost_code": {"message_key": "grid.tooltip.cost_code.unmatched", "params": {}}},
    }
    presentation, displayed = normalize_runtime_presentation_row(view, row_key="leaf", raw=values, values=values)
    assert displayed["sw_cost_code"] == source
    assert "sw_cost_code" not in presentation["cell_backgrounds"]
    assert "sw_cost_code" not in presentation["tooltips"]
    assert presentation["cell_backgrounds"]["recognized_cost_code"] == ui_colors.RECOGNITION_UNMATCHED
