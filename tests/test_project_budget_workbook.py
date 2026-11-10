"""Tests for the 项目预算 工作簿 (Feature 2): recognition, version DAO, render (M3)."""

import re

import pytest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.db import Database, MasterDataMirrorDAO, ProjectBudgetVersionDAO
from costflow.master_data_sync import LOCAL_ORG_ID
from costflow.services.budget_recognition import recognize_budget_row

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / "t.db"))
    yield d
    d.close()


def _index():
    return CostCodeIndex(
        [
            CostCodeEntry(
                code="04-42-0010",
                description="Concrete Labor",
                desc_zh="混凝土人工",
                level=3,
                sort_index=0,
            ),
            CostCodeEntry(
                code="06-11-0000",
                description="Wood Framing",
                desc_zh="木结构框架",
                level=2,
                sort_index=1,
            ),
        ]
    )


def _sample_grid():
    """Rich grid: row0 = header, rows 1-2 = details, row3 = TOTAL; 4 cols."""
    return {
        "values": [
            ["Cost Code", "Item", "Qty", "Amount"],
            ["04-42-0010", "conc", "10", "1000"],
            ["06-11-0000", "wood", "5", "2000"],
            ["", "TOTAL", "", "3000"],
        ],
        "styles": {"0,0": {"b": 1}},
        "merges": [],
        "col_widths": [12.0, 20.0, 8.0, 12.0],
        "freeze_row": 1,
        "freeze_col": 0,
        "outline": [0, 0, 0, 0],
        "n_rows": 4,
        "n_cols": 4,
    }


def _sample_version(vid="v1", amount=3000.0, summary_idx=3):
    return {
        "version_id": vid,
        "imported_at": "100",
        "imported_by": "t",
        "budget_amount": amount,
        "source_file_name": "b.xlsx",
        "source_sheet_name": "A",
        "header_row_number": 1,
        "summary_row_index": summary_idx,
        "original_columns": ["Cost Code", "Item", "Qty", "Amount"],
        "snapshot": _sample_grid(),
        "column_label_map": {"0": "cost_code", "1": "item", "2": "quantity", "3": "budget"},
        "recognized": {
            "1": {"cost_code": "04-42-0010 Concrete", "desc_zh": "混凝土人工"},
            "2": {"cost_code": "06-11-0000 Wood", "desc_zh": "木结构框架"},
        },
        "tab_alias": "Proj A",
    }


def test_budget_sheet_main_and_frozen_selection_update_shared_sum(loaded_window):
    from PyQt6.QtCore import QItemSelectionModel

    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    window = loaded_window
    workbook = ProjectBudgetWorkbookWidget(window=window, autoload=False)
    version = _sample_version()
    version["snapshot"]["values"][0][3] = "4000"
    for key in ("snapshot", "original_columns", "column_label_map", "recognized"):
        version[f"{key}_json"] = version.pop(key)
    sheet = workbook._build_authoritative_sheet(version)
    sheet.table.selectionModel().select(sheet.model.index(1, 5), QItemSelectionModel.SelectionFlag.ClearAndSelect)
    assert "1,000" in window.lbl_selection_stats.text()
    sheet._frozen_top.selectionModel().select(sheet.model.index(0, 5), QItemSelectionModel.SelectionFlag.ClearAndSelect)
    assert "4,000" in window.lbl_selection_stats.text()
    workbook.close()
    workbook.deleteLater()


def test_budget_diagnostics_activation_locates_original_amount_cell(loaded_window):
    from costflow.views.budget_diagnostics import BudgetDiagnosticsDialog
    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    workbook = ProjectBudgetWorkbookWidget(window=loaded_window, autoload=False)
    version = _sample_version()
    source = {"version_id": "v1", "sheet_name": "A", "row_index": 2,
              "cost_code": "06-11-0000", "amount": 2000, "contributes": True}
    version["budget_contribution_diagnostics"] = {
        "version_id": "v1", "rows": [source], "parent_differences": [],
        "source_declared_total": 3000, "calculated_total": 3000, "difference": 0,
    }
    for key in ("snapshot", "original_columns", "column_label_map", "recognized"):
        version[f"{key}_json"] = version.pop(key)
    sheet = workbook._build_authoritative_sheet(version)
    dialog = BudgetDiagnosticsDialog(sheet._parsed["budget_contribution_diagnostics"], sheet)
    dialog.sourceRequested.connect(sheet._jump_to_budget_source)
    sheet.table.setRowHidden(2, True)
    dialog._activate(dialog.tree.topLevelItem(1).child(0), 0)
    assert sheet.table.currentIndex() == sheet.model.index(2, 5)
    assert not sheet.table.isRowHidden(2)
    prior = sheet.table.currentIndex()
    sheet._jump_to_budget_source("other-version", 1)
    assert sheet.table.currentIndex() == prior
    dialog.deleteLater()
    workbook.close()
    workbook.deleteLater()


def test_recognition_code_first_fuzzy_blank():
    idx = _index()
    # ① exact / normalised code
    assert recognize_budget_row("04-42-0010", "", "", idx) == ("04-42-0010", "混凝土人工")
    # ① "<code> <desc>" combined form
    assert recognize_budget_row("06-11-0000 Wood Framing", "", "", idx) == (
        "06-11-0000",
        "木结构框架",
    )
    # ② fuzzy on name/description
    assert recognize_budget_row("", "wood framing", "rough carpentry", idx)[0] == "06-11-0000"
    # ③ blank: unknown code and unmatchable text → 留空(无词汇重叠不乱配)。
    assert recognize_budget_row("99-99-9999", "zzz qqq nothing", "", idx) == ("", "")
    # item4(复核2/owner): 数字码不在字典但**描述相同/意思相同** → 按描述匹配(借鉴流程识别)。
    # "01-30-0000"(不在字典) + "Wood Framing"(字典 06-11-0000 描述) → 06-11-0000。
    assert recognize_budget_row("01-30-0000", "Wood Framing", "", idx)[0] == "06-11-0000"
    # 但描述毫无词汇重叠 → 留空(防 Regulatory Requirements→Fire Suppression 那类乱配)。
    assert recognize_budget_row("01-41-0000", "Regulatory Requirements", "", idx) == ("", "")
    # 无明确码、描述匹配 → 仍命中。
    assert recognize_budget_row("", "Wood Framing", "", idx)[0] == "06-11-0000"


def test_v2_recognize_all_budgets_reapplies_dict(db):
    # item5c: _v2_recognize_all_budgets 用当前字典重识别所有 current 预算, 让 item4 修复
    # (字典没有的明确码留空)落到 existing 预算(否则识别冻结在导入时, 重算不动它)。
    import copy
    import json

    from costflow.app.main_window import MainWindow

    dao = ProjectBudgetVersionDAO(db)
    v = _sample_version("v1", 1100.0, summary_idx=3)
    v["snapshot"] = copy.deepcopy(v["snapshot"])
    # 第1行: 明确码 01-30-0000(字典没有), 但描述 "wood framing" 与字典 06-11-0000 相同 → 应按描述配。
    v["snapshot"]["values"][1] = ["01-30-0000", "wood framing", "", "100"]
    # prior 存了「错码」(模拟旧 bug); 重识别应纠正成描述匹配的 06-11-0000。
    v["recognized"] = {
        "1": {"cost_code": "99-99-9999 Wrong", "desc_zh": "旧错码"},
        "2": {"cost_code": "06-11-0000 Wood", "desc_zh": "木结构框架"},
    }
    dao.add_version(LOCAL_ORG_ID, "P1", v)

    w = MainWindow.__new__(MainWindow)
    w._costflow_db = db
    w._costflow_cost_codes = _index()  # 无 01-30-0000; 有 06-11-0000 Wood Framing
    n = w._v2_recognize_all_budgets()
    assert n >= 1
    rec = json.loads(dao.current_for_project(LOCAL_ORG_ID, "P1")["recognized_json"])
    # row1: 旧错码 99-99-9999 → 重识别按描述纠正为 06-11-0000(数字码不同但描述相同)。
    assert (rec.get("1") or {}).get("cost_code", "").startswith("06-11-0000")
    # row2 (06-11-0000 在字典) → 仍正确识别。
    assert (rec.get("2") or {}).get("cost_code", "").startswith("06-11-0000")


def test_version_dao_add_reimport_history(db):
    import copy

    dao = ProjectBudgetVersionDAO(db)
    dao.add_version(LOCAL_ORG_ID, "P1", _sample_version("v1", 3000.0))
    assert dao.current_for_project(LOCAL_ORG_ID, "P1")["version_id"] == "v1"
    assert len(dao.list_tabs(LOCAL_ORG_ID)) == 1
    # CHANGED budget (different snapshot) → new current, old → history, NO new tab
    v2 = _sample_version("v2", 9999.0)
    v2["snapshot"] = copy.deepcopy(v2["snapshot"])
    v2["snapshot"]["values"][1][3] = "8888"  # change a cell → different content
    dao.add_version(LOCAL_ORG_ID, "P1", v2)
    assert dao.current_for_project(LOCAL_ORG_ID, "P1")["version_id"] == "v2"
    assert [r["version_id"] for r in dao.history_for_project(LOCAL_ORG_ID, "P1")] == ["v2", "v1"]
    assert len(dao.list_tabs(LOCAL_ORG_ID)) == 1
    # IDENTICAL re-import → deduped, NO new version (owner requirement)
    v2_again = _sample_version("v2dup", 9999.0)
    v2_again["snapshot"] = copy.deepcopy(v2["snapshot"])
    dao.add_version(LOCAL_ORG_ID, "P1", v2_again)
    assert dao.current_for_project(LOCAL_ORG_ID, "P1")["version_id"] == "v2"  # unchanged
    assert len(dao.history_for_project(LOCAL_ORG_ID, "P1")) == 2  # still v2, v1
    # update_current edits in place (no new version)
    dao.update_current(LOCAL_ORG_ID, "P1", budget_amount=3200.0, summary_row_index=1)
    cur = dao.current_for_project(LOCAL_ORG_ID, "P1")
    assert cur["budget_amount"] == 3200.0 and cur["summary_row_index"] == 1
    # soft-delete hides the tab but keeps history (recoverable)
    dao.soft_delete_tab(LOCAL_ORG_ID, "P1")
    assert dao.list_tabs(LOCAL_ORG_ID) == []
    assert len(dao.history_for_project(LOCAL_ORG_ID, "P1")) == 2


def test_version_dao_hard_delete_removes_everything(db):
    """owner 需求#4: 真删除 = 标签 + 全部版本物理移除, 不可恢复(不进 deleted_tabs)。"""
    dao = ProjectBudgetVersionDAO(db)
    dao.add_version(LOCAL_ORG_ID, "P1", _sample_version("v1", 3000.0))
    assert len(dao.list_tabs(LOCAL_ORG_ID)) == 1
    dao.hard_delete_tab(LOCAL_ORG_ID, "P1")
    assert dao.list_tabs(LOCAL_ORG_ID) == []
    assert dao.history_for_project(LOCAL_ORG_ID, "P1") == []
    assert dao.current_for_project(LOCAL_ORG_ID, "P1") is None
    assert dao.deleted_tabs(LOCAL_ORG_ID) == []  # 区别软删除: 不可恢复


def test_budget_sheet_model_render(qapp, db):
    from costflow.views.budget_sheet import BudgetSheetModel, BudgetSheetWidget, parse_version_row

    dao = ProjectBudgetVersionDAO(db)
    dao.add_version(LOCAL_ORG_ID, "P1", _sample_version())
    parsed = parse_version_row(dao.current_for_project(LOCAL_ORG_ID, "P1"))
    model = BudgetSheetModel(parsed)
    assert model.columnCount() == 6  # 2 recognition + 4 original
    assert model.rowCount() == 4  # full sheet incl. header + TOTAL rows
    # recognition cols (combined code + 中文描述) on detail row 1
    assert model.data(model.index(1, 0)) == "04-42-0010 Concrete"
    assert model.data(model.index(1, 1)) == "混凝土人工"
    # original cells verbatim (col 2 = original col 0, col 3 = original col 1)
    assert model.data(model.index(1, 2)) == "04-42-0010"
    assert model.data(model.index(1, 3)) == "conc"
    # footer detail sum excludes the summary row (3): 1000 + 2000
    widget = BudgetSheetWidget(parsed)
    try:
        assert abs(widget._detail_sum() - 3000.0) < 0.01
    finally:
        widget.deleteLater()


def test_workbook_widget_builds(qapp, db):
    import types

    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    MasterDataMirrorDAO(db).upsert_project(LOCAL_ORG_ID, "P1", "100 Main St")
    ProjectBudgetVersionDAO(db).add_version(LOCAL_ORG_ID, "P1", _sample_version())
    window = types.SimpleNamespace(_costflow_db=db)
    wb = ProjectBudgetWorkbookWidget(window=window)
    try:
        assert wb.tabs.count() == 2  # 预算汇总表 + 1 project
        from costflow.services.i18n import t

        assert wb.tabs.tabText(0) == t("wd.budget.summary_tab")
        assert wb.select_project_tab("P1") is True
    finally:
        wb.deleteLater()


def test_authoritative_org_workbook_renders_each_project_current_budget(qapp, db):
    import types

    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    versions = [
        {
            "project_id": project_id,
            "version_id": f"{project_id}-v1",
            "is_current": 1,
            "revision": 1,
            "authoritative_budget_amount": amount,
        }
        for project_id, amount in (("P1", 100.0), ("P2", 200.0))
    ]
    payload = {
        "schema_version": "project_budget_widget.v1",
        "project_id": "__org__",
        "project_ids": ["P1", "P2"],
        "versions": versions,
        "tabs": [
            {"project_id": "P1", "tab_alias": "100 Main St"},
            {"project_id": "P2", "tab_alias": "200 Oak Ave"},
        ],
        "current_version_id": "",
        "current_version": None,
        "current_versions": versions,
        "summary": {"budget_amount": 0.0},
    }
    actions = {
        version["version_id"]: {
            "entity_type": "project_budget_version",
            "entity_id": version["project_id"],
            "expected_revision": 1,
            "operations": ["update_current"],
            "payload": {
                "project_id": version["project_id"],
                "version_id": version["version_id"],
            },
        }
        for version in versions
    }
    wb = ProjectBudgetWorkbookWidget(window=types.SimpleNamespace(_costflow_db=db))
    try:
        wb.load_authoritative(payload, action_descriptors=actions, submit_action=lambda *_: None)
        assert wb.tabs.count() == 3
        assert wb.tabs.isTabVisible(0)
        assert [wb.tabs.widget(index).property("project_id") for index in (1, 2)] == [
            "P1",
            "P2",
        ]
        assert [
            wb.tabs.widget(index).property("costflow_authoritative_version_id")
            for index in (1, 2)
        ] == ["P1-v1", "P2-v1"]
        assert [wb.tabs.tabToolTip(index) for index in (1, 2)] == [
            "100 Main St",
            "200 Oak Ave",
        ]
        summary = wb.tabs.widget(0)
        assert summary.src.rowCount() == 2
        assert [summary.src.item(row, 0).text() for row in range(2)] == ["P1", "P2"]
        assert [summary.src.item(row, 1).text() for row in range(2)] == [
            "100 Main St",
            "200 Oak Ave",
        ]
        assert [summary.src.item(row, 7).text() for row in range(2)] == [
            "100.00",
            "200.00",
        ]
        assert wb.locate_authoritative_version("", "P2-v1")
        assert not wb.locate_authoritative_version("P2", "deleted-version")
        assert wb.locate_authoritative_version("P2", "P2-v1")
        qapp.processEvents()
        assert wb.tabs.widget(2).__class__.__name__ == "BudgetSheetWidget"
        assert wb.tabs.widget(1).__class__.__name__ == "QWidget"
    finally:
        wb.deleteLater()


def test_workbook_retranslate_updates_summary_labels(qapp, db, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    import types

    from costflow.services import business_api_read_models as read_models
    from costflow.services.project_views import PresentedRow, PresentedView
    from costflow.views.budget_workbook import BudgetSummaryWidget, ProjectBudgetWorkbookWidget

    MasterDataMirrorDAO(db).upsert_project(LOCAL_ORG_ID, "P1", "100 Main St")
    ProjectBudgetVersionDAO(db).add_version(LOCAL_ORG_ID, "P1", _sample_version())
    api_view = PresentedView(
        view_key="project_info",
        rows=(
            PresentedRow(
                row_key="P1",
                section="confirmed",
                values={"project_id": "P1", "project_number": "P1", "project_name": "Main"},
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_project_info_view_for_desktop",
        lambda db, cloud, fallback_view=None: read_models.ReadModelViewResult(
            view=api_view, source="api_live", snapshot_version="project_info:budget-retranslate"
        ),
    )
    window = types.SimpleNamespace(_costflow_db=db, _costflow_cloud=object())
    wb = ProjectBudgetWorkbookWidget(window=window)
    try:
        set_language("en")
        wb.retranslate()
        summary = wb.tabs.widget(0)
        assert isinstance(summary, BudgetSummaryWidget)
        assert wb.tabs.tabText(0) == "Budget Summary"
        assert wb.btn_import.toolTip() == "Batch import one or more budget Excel files"
        assert wb.btn_summary.toolTip() == "Quickly return to Budget Summary (always the first tab)"
        assert (
            wb.btn_jump.toolTip()
            == "When there are many projects, quickly search and jump to a project budget tab"
        )
        assert wb.btn_restore.toolTip() == "Restore previously soft-deleted project budget tabs"
        assert summary._budget_cb.itemText(1) == "Has Budget"
        assert summary._budget_cb.itemText(2) == "No Budget"
        assert summary.src.item(0, 8).text() == "View Version"
    finally:
        set_language(previous_language)
        wb.deleteLater()


def test_workbook_action_prompts_retranslate_to_english(qapp, db, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    import types

    from PyQt6.QtWidgets import QInputDialog, QMessageBox

    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    MasterDataMirrorDAO(db).upsert_project(LOCAL_ORG_ID, "P1", "100 Main St")
    MasterDataMirrorDAO(db).upsert_project(LOCAL_ORG_ID, "P2", "200 Oak Ave")
    MasterDataMirrorDAO(db).upsert_project(LOCAL_ORG_ID, "P3", "300 Pine Rd")
    ProjectBudgetVersionDAO(db).add_version(LOCAL_ORG_ID, "P3", _sample_version())
    ProjectBudgetVersionDAO(db).soft_delete_tab(LOCAL_ORG_ID, "P3")

    infos: list[tuple[str, str]] = []
    warnings: list[tuple[str, str]] = []
    questions: list[tuple[str, str]] = []
    pickers: list[tuple[str, str]] = []

    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _parent, title, text: infos.append((title, text))),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _parent, title, text: warnings.append((title, text))),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(
            lambda _parent, title, text, *args, **kwargs: (
                questions.append((title, text)) or QMessageBox.StandardButton.No
            )
        ),
    )
    monkeypatch.setattr(
        QInputDialog,
        "getItem",
        staticmethod(
            lambda _parent, title, label, *_args, **_kwargs: (
                pickers.append((title, label)) or ("", False)
            )
        ),
    )

    window = types.SimpleNamespace(_costflow_db=db)
    wb = ProjectBudgetWorkbookWidget(window=window)
    try:
        set_language("en")
        wb.retranslate()
        wb._on_jump_clicked()
        wb.open_version_history("P1")
        wb._rename_tab("P1")
        wb._soft_delete_tab("P1")
        wb._hard_delete_tab("P1")
        wb._on_restore_clicked()
    finally:
        set_language(previous_language)
        wb.deleteLater()

    for title, text in infos + warnings + questions + pickers:
        assert not CJK_RE.search(title), f"dialog title still contains Chinese: {title!r}"
        assert not CJK_RE.search(text), f"dialog text still contains Chinese: {text!r}"


def test_freeze_panes_splits_frozen_rows(qapp):
    from costflow.views.budget_sheet import BudgetSheetWidget

    grid = _sample_grid()  # freeze_row = 1, 4 rows
    parsed = {
        "snapshot": grid,
        "column_label_map": {"3": "budget"},
        "header_row_number": 1,
        "summary_row_index": 3,
        "budget_amount": 3000.0,
        "recognized": {},
    }
    w = BudgetSheetWidget(parsed)
    try:
        assert w._frozen_top is not None  # freeze_row>0 → frozen top view
        assert not w._frozen_top.isRowHidden(0)  # frozen view shows row 0
        assert w._frozen_top.isRowHidden(1)  # ...hides the rest
        assert w.table.isRowHidden(0)  # main view hides the frozen row
        assert not w.table.isRowHidden(1)
    finally:
        w.deleteLater()


def test_no_freeze_when_no_header(qapp):
    from costflow.views.budget_sheet import BudgetSheetWidget

    grid = _sample_grid()
    # header_row_number = 0 → no header detected → nothing to freeze → single view
    parsed = {
        "snapshot": grid,
        "column_label_map": {},
        "header_row_number": 0,
        "summary_row_index": -1,
        "budget_amount": None,
        "recognized": {},
    }
    w = BudgetSheetWidget(parsed)
    try:
        assert w._frozen_top is None
    finally:
        w.deleteLater()


def test_outline_grouping_toggle(qapp):
    from costflow.views.budget_sheet import BudgetSheetModel, BudgetSheetWidget

    grid = {
        "values": [
            ["Cost Codes", "Description", "Budget"],  # 0 header
            ["01-00-0000", "Section", "100"],  # 1 — toggle for rows 2-4
            ["01-21-0010", "a", "10"],  # 2 (deeper)
            ["01-21-0011", "b", "20"],  # 3
            ["01-21-0012", "c", "70"],  # 4
            ["02-00-0000", "Section2", "5"],  # 5
        ],
        "outline": [0, 0, 1, 1, 1, 0],
        "freeze_row": 0,
        "n_rows": 6,
        "n_cols": 3,
        "merges": [],
        "col_widths": [],
        "recog_merges": [],
    }
    parsed = {
        "snapshot": grid,
        "column_label_map": {"2": "budget"},
        "header_row_number": 1,
        "summary_row_index": -1,
        "recognized": {},
        "budget_amount": None,
    }
    assert BudgetSheetModel(parsed)._groups == {1: (2, 4)}
    w = BudgetSheetWidget(parsed)
    try:
        assert not w.table.isRowHidden(2)  # expanded initially
        w._toggle_group(1)  # collapse
        assert w.table.isRowHidden(2) and w.table.isRowHidden(4)
        w._toggle_group(1)  # expand
        assert not w.table.isRowHidden(2)
    finally:
        w.deleteLater()


def test_cost_code_based_grouping(qapp):
    from costflow.views.budget_sheet import BudgetSheetModel

    grid = {
        "values": [
            ["Cost Codes", "Description", "Budget"],  # 0 header
            ["01-00-0000", "Sec", "100"],  # 1 L1 → has deeper below
            ["01-21-0000", "Sub", "30"],  # 2 L2 → has deeper below
            ["01-21-0016", "leaf", "30"],  # 3 L3
            ["02-00-0000", "Sec2", "5"],  # 4 L1
        ],
        "outline": [],
        "freeze_row": 0,
        "n_rows": 5,
        "n_cols": 3,
        "merges": [],
        "col_widths": [],
        "recog_merges": [],
    }
    parsed = {
        "snapshot": grid,
        "column_label_map": {"0": "cost_code", "2": "budget"},
        "header_row_number": 1,
        "summary_row_index": -1,
        "recognized": {},
        "budget_amount": None,
    }
    m = BudgetSheetModel(parsed)
    # every section with children is collapsible (not just Excel's outline groups)
    assert m._groups[1] == (2, 3)  # 01-00-0000 collapses its whole section
    assert m._groups[2] == (3, 3)  # 01-21-0000 collapses just its items


def test_unmerge_recognition_group(qapp):
    # H1(owner 2026-06-23): 识别把不属于同一科目的行(子科目码不在标准库→继承上一行)错并了 →
    # 「取消识别合并单元格」把该组除首行外置空 override, 合并打散, 首行保留码、其余留空。
    from costflow.views.budget_sheet import BudgetSheetModel

    idx = CostCodeIndex(
        [CostCodeEntry("33-80-0000", "Communications Utilities", desc_zh="通信设施", level=2)]
    )
    code = "33-80-0000 Communications Utilities"
    grid = {
        "values": [
            ["Cost Codes", "Description", "Budget"],
            ["33-80-0000", "Communications Utilities", "100"],  # 1 有码
            ["", "Construction Contingency", "50"],  # 2 无码→被错并
            ["", "Construction Admin", "30"],  # 3
            ["", "Other", "20"],  # 4
        ],
        "outline": [],
        "freeze_row": 0,
        "n_rows": 5,
        "n_cols": 3,
        "merges": [],
        "col_widths": [],
        "recog_merges": [[1, 4]],
    }
    parsed = {
        "snapshot": grid,
        "column_label_map": {"0": "cost_code", "1": "description", "2": "budget"},
        "header_row_number": 1,
        "summary_row_index": -1,
        "recognized": {str(r): {"cost_code": code, "desc_zh": "通信设施"} for r in (1, 2, 3, 4)},
        "budget_amount": None,
    }
    m = BudgetSheetModel(parsed, index=idx)
    assert m.recog_merge_group_for_row(2) == (1, 4)  # 错误合并存在
    assert m.unmerge_recognition_group(2) is True
    assert m.recog_merge_group_for_row(2) is None  # 合并被打散
    for r in (2, 3, 4):
        assert m._recognized[str(r)] == {"cost_code": "", "desc_zh": "", "override": True}
    assert m._recognized["1"].get("cost_code")  # 首行仍保留识别码


def test_eventfilter_delete_clears_recognized_cost_code(qapp):
    # D2(owner 2026-06-23): 项目预算视角按 Delete 清空当前格 —— 识别 Cost Code(col0)置空 override,
    # 不再被重识别填回。eventFilter 把视图上的 Delete 路由到 model.setData(ix, "")。
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent

    from costflow.views.budget_sheet import BudgetSheetWidget

    idx = _index()
    w = BudgetSheetWidget(_parsed_from_grid(idx), index=idx, editable=True)
    # 先给第 1 行手动识别一个码(确保有码可删)。
    w.model.setData(w.model.index(1, 0), "06-11-0000 Wood Framing")
    assert w.model.data(w.model.index(1, 0)) == "06-11-0000 Wood Framing"
    view = w.table
    view.setCurrentIndex(w.model.index(1, 0))
    ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
    assert w.eventFilter(view, ev) is True  # Delete 被拦截处理
    assert w.model.recognized_dict()["1"] == {"cost_code": "", "desc_zh": "", "override": True}
    w.deleteLater()


def test_cost_code_dropdown_flips_up_at_bottom(qapp):
    # bug(owner 2026-06-24): 项目预算视角最下面几行点开「识别 Cost Code」下拉, 默认向下展开会被可视区底
    # 裁掉、看不见选项 → 底部放不下时应**向上弹**(与主网格同口径)。
    from PyQt6.QtCore import QModelIndex, QRect
    from PyQt6.QtWidgets import QStyleOptionViewItem, QWidget

    from costflow.views.budget_sheet import CostCodeComboDelegate
    from costflow.views.grid import FilterDropdownEditor

    opts = ["", "06-11-0010 Framing Labor", "07-21-0010 Insulation"]
    deleg = CostCodeComboDelegate(opts, QWidget())
    # 底行: 单元格顶接近 viewport 底缘(viewport 高 300, 单元格在 290)。
    host = QWidget()
    host.resize(400, 300)
    ed = FilterDropdownEditor(opts, "", host)
    opt = QStyleOptionViewItem()
    opt.rect = QRect(0, 290, 170, 20)
    deleg.updateEditorGeometry(ed, opt, QModelIndex())
    assert ed.geometry().top() < 290  # 向上弹了(没贴在 290 向下)

    # 顶行 + 足够高的 viewport → 不翻转, 正常向下。
    host2 = QWidget()
    host2.resize(400, 2000)
    ed2 = FilterDropdownEditor(opts, "", host2)
    opt2 = QStyleOptionViewItem()
    opt2.rect = QRect(0, 5, 170, 20)
    deleg.updateEditorGeometry(ed2, opt2, QModelIndex())
    assert ed2.geometry().top() == 5  # 顶行不翻转


def test_copy_paste_value_cells(qapp):
    # bug(owner 2026-06-24): 项目预算视角支持 Ctrl+C/Ctrl+V 复制粘贴(Excel 式)。
    from PyQt6.QtCore import QItemSelectionModel, Qt
    from PyQt6.QtWidgets import QApplication

    from costflow.views.budget_sheet import BudgetSheetWidget

    idx = _index()
    w = BudgetSheetWidget(_parsed_from_grid(idx), index=idx, editable=True)
    view, m = w.table, w.model
    # 粘贴: 从 (row1, col3=Item) 起写一行两格 → (1,3)=AA, (1,4)=BB。
    view.setCurrentIndex(m.index(1, 3))
    QApplication.clipboard().setText("AA\tBB")
    w._paste_clipboard(view)
    assert m.data(m.index(1, 3), Qt.ItemDataRole.DisplayRole) == "AA"
    assert m.data(m.index(1, 4), Qt.ItemDataRole.DisplayRole) == "BB"
    # 复制: 选 (1,3)+(1,4) → 剪贴板 "AA\tBB"。
    sm = view.selectionModel()
    sm.clearSelection()
    sm.select(m.index(1, 3), QItemSelectionModel.SelectionFlag.Select)
    sm.select(m.index(1, 4), QItemSelectionModel.SelectionFlag.Select)
    QApplication.clipboard().setText("")
    w._copy_selection(view)
    assert QApplication.clipboard().text() == "AA\tBB"
    w.deleteLater()


def test_paste_skips_readonly_desc_column(qapp):
    # col1(识别中文描述)只读 → 粘贴跳过, 不写脏值。
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication

    from costflow.views.budget_sheet import BudgetSheetWidget

    idx = _index()
    w = BudgetSheetWidget(_parsed_from_grid(idx), index=idx, editable=True)
    view, m = w.table, w.model
    before = m.data(m.index(1, 1), Qt.ItemDataRole.DisplayRole)
    view.setCurrentIndex(m.index(1, 1))
    QApplication.clipboard().setText("HACK")
    w._paste_clipboard(view)
    assert m.data(m.index(1, 1), Qt.ItemDataRole.DisplayRole) == before  # 只读列未被改写
    w.deleteLater()


def test_frozen_and_main_headers_aligned(qapp):
    from costflow.views.budget_sheet import BudgetSheetWidget

    parsed = {
        "snapshot": _sample_grid(),
        "column_label_map": {"3": "budget"},
        "header_row_number": 1,
        "summary_row_index": 3,
        "recognized": {},
        "budget_amount": 3000.0,
    }
    w = BudgetSheetWidget(parsed)
    try:
        assert w._frozen_top is not None
        # both row-number gutters forced to the same fixed width → columns line up
        assert (
            w._frozen_top.verticalHeader().minimumWidth() == w.table.verticalHeader().minimumWidth()
        )
    finally:
        w.deleteLater()


def _write_budget_xlsx(folder) -> str:
    """A budget workbook with the header on ROW 7 and owner-style headers
    (Name/UoM/Amount) + a TOTAL row whose amount = sum of the details."""
    import os

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "100 Main St"
    for _ in range(6):  # 6 junk rows before the header (header is NOT on row 1)
        ws.append(["项目预算表", "", "", "", "", "", "", ""])
    ws.append(
        ["Cost Code", "Name", "Description", "Quantity", "UoM", "Unit Price", "Amount", "Remark"]
    )
    ws.append(["04-42-0010", "Concrete labor", "conc", "10", "ea", "100", "1000", "n1"])
    ws.append(["06-11-0000", "Wood framing", "framing", "5", "ea", "400", "2000", "n2"])
    ws.append(["", "TOTAL", "", "", "", "", "3000", ""])
    path = os.path.join(str(folder), "budget.xlsx")
    wb.save(path)
    return path


def test_scan_and_build_version_payload(db, tmp_path):
    from costflow.services.project_budget_workbook import build_version_payload, scan_budget_files

    MasterDataMirrorDAO(db).upsert_project(LOCAL_ORG_ID, "P1", "100 Main St")
    path = _write_budget_xlsx(tmp_path)

    scans = scan_budget_files(db, [path], None)
    assert len(scans) == 1
    scan = scans[0]
    assert scan["header_row_number"] == 7  # header detected on row 7, not row 1
    # owner-style headers auto-mapped via the extended aliases
    fields = set(scan["column_label_map"].values())
    assert {
        "cost_code",
        "item",
        "description",
        "quantity",
        "unit",
        "unit_price",
        "budget",
    } <= fields
    assert scan["suggested_project_id"] == "P1"  # sheet name == project name (exact match)
    # rich grid captured: full sheet (6 junk + header + 2 details + total = 10 rows)
    assert scan["grid"]["n_rows"] == 10

    payload = build_version_payload(scan, "P1", "100 Main St", _index(), imported_by="tester")
    # full-sheet indices: header row 7 (idx 6), details idx 7/8, TOTAL idx 9
    assert payload["summary_row_index"] == 9
    assert abs(payload["budget_amount"] - 3000.0) < 0.01
    assert payload["recognized"]["7"]["cost_code"] == "04-42-0010 Concrete Labor"
    assert payload["recognized"]["8"]["cost_code"] == "06-11-0000 Wood Framing"
    assert "9" not in payload["recognized"]  # summary row excluded from recognition


def test_cloud_budget_footer_uses_authoritative_detail_and_preserves_source_total() -> None:
    from costflow.views.budget_sheet import _budget_footer_text, parse_version_row

    parsed = parse_version_row(
        {
            "budget_amount": 1000.0,
            "source_declared_budget_amount": 1000.0,
            "authoritative_budget_amount": 1200.0,
            "budget_total_difference": 200.0,
        }
    )
    assert parsed["budget_amount"] == 1000.0
    assert parsed["source_declared_budget_amount"] == 1000.0
    assert parsed["authoritative_budget_amount"] == 1200.0
    text = _budget_footer_text(
        parsed["source_declared_budget_amount"],
        parsed["authoritative_budget_amount"],
    )
    assert "1,000.00" in text
    assert "1,200.00" in text


def test_match_dialog_selections(qapp, db, tmp_path):
    from costflow.services.project_budget_workbook import scan_budget_files
    from costflow.views.budget_workbook import BudgetProjectMatchDialog

    MasterDataMirrorDAO(db).upsert_project(LOCAL_ORG_ID, "P1", "100 Main St")
    scans = scan_budget_files(db, [_write_budget_xlsx(tmp_path)], None)
    dlg = BudgetProjectMatchDialog(scans, [("P1", "100 Main St"), ("P2", "200 Oak Ave")])
    try:
        sel = dlg.selections()  # suggested P1 preselected, not excluded → included
        assert len(sel) == 1
        assert sel[0][1] == "P1"
    finally:
        dlg.deleteLater()


def test_match_dialog_dedups_same_project(qapp, db, tmp_path):
    import os

    from costflow.services.project_budget_workbook import scan_budget_files
    from costflow.views.budget_workbook import BudgetProjectMatchDialog

    MasterDataMirrorDAO(db).upsert_project(LOCAL_ORG_ID, "P1", "100 Main St")
    p1 = _write_budget_xlsx(tmp_path)
    sub = tmp_path / "sub"
    os.makedirs(sub, exist_ok=True)
    p2 = _write_budget_xlsx(sub)  # second file, same sheet name "100 Main St" → same project
    scans = scan_budget_files(db, [p1, p2], None)
    assert len(scans) == 2 and all(s["suggested_project_id"] == "P1" for s in scans)
    dlg = BudgetProjectMatchDialog(scans, [("P1", "100 Main St")])
    try:
        # both map to P1 → only the LAST kept (ticked 导入), the earlier auto-unticked
        assert len(dlg.selections()) == 1
        # 全部导入 / 全部不导入 (勾=导入)
        dlg._set_all_imported(False)
        assert dlg.selections() == []
        dlg._set_all_imported(True)
        assert len(dlg.selections()) == 2
    finally:
        dlg.deleteLater()


def test_match_dialog_search_filters_rows(qapp, db, tmp_path):
    from costflow.services.project_budget_workbook import scan_budget_files
    from costflow.views.budget_workbook import BudgetProjectMatchDialog, ProjectPickerButton

    MasterDataMirrorDAO(db).upsert_project(LOCAL_ORG_ID, "P1", "100 Main St")
    scans = scan_budget_files(db, [_write_budget_xlsx(tmp_path)], None)
    dlg = BudgetProjectMatchDialog(scans, [("P1", "100 Main St"), ("P2", "200 Oak Ave")])
    try:
        assert isinstance(dlg._pickers[0], ProjectPickerButton)
        assert dlg._pickers[0].current_pid() == "P1"  # suggested, preselected
        dlg._filter_rows("zzz-nope")  # matches nothing → row hidden
        assert dlg.table.isRowHidden(0) is True
        dlg._filter_rows("100 main")  # matches the sheet name "100 Main St"
        assert dlg.table.isRowHidden(0) is False
        dlg._filter_rows("")  # cleared → all shown
        assert dlg.table.isRowHidden(0) is False
        # hidden rows still count toward import (search is locate-only)
        dlg._filter_rows("zzz-nope")
        assert len(dlg.selections()) == 1
    finally:
        dlg.deleteLater()


def test_project_picker_single_select_maps_to_pid(qapp):
    from costflow.views.budget_workbook import ProjectPickerButton
    from costflow.views.grid import FilterDropdownEditor

    picker = ProjectPickerButton([("P1", "Alpha"), ("P2", "Beta")])
    assert picker.current_pid() == ""
    fired = []
    picker.picked.connect(lambda: fired.append(1))
    ed = FilterDropdownEditor(picker._options, "", picker)  # 同款单选下拉
    ed.set_value("Beta  (P2)")  # 用户选了 Beta
    picker._on_pick(ed)
    assert picker.current_pid() == "P2"  # 文本→pid 映射正确
    assert fired == [1]  # 选中即发 picked(宿主据此取消「不导入」)


def _write_formula_xlsx(folder) -> str:
    """Header on row 1; Amount + TOTAL are FORMULAS (openpyxl writes no cache →
    exercises the dependency-free evaluator)."""
    import os

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(
        ["Cost Code", "Name", "Description", "Quantity", "UoM", "Unit Price", "Amount", "Remark"]
    )
    ws["A2"], ws["B2"], ws["D2"], ws["F2"], ws["G2"] = "04-42-0010", "conc", 10, 100, "=D2*F2"
    ws["A3"], ws["B3"], ws["D3"], ws["F3"], ws["G3"] = "06-11-0000", "wood", 5, 400, "=D3*F3"
    ws["B4"], ws["G4"] = "TOTAL", "=SUM(G2:G3)"
    path = os.path.join(str(folder), "f.xlsx")
    wb.save(path)
    return path


def test_formula_cells_are_computed_not_blank(db, tmp_path):
    from costflow.services.project_budget_workbook import (
        _to_float,
        build_version_payload,
        scan_budget_files,
    )

    scans = scan_budget_files(db, [_write_formula_xlsx(tmp_path)], None)
    # 修复#1: 扫描只读值(openpyxl 生成的公式无缓存→预览空, 加速); 导入时 build 重读完整样式
    # 并用 _SheetFormulaCalc 计算公式 → 富快照里公式值正确(D*F / SUM)。
    payload = build_version_payload(scans[0], "P1", "P", _index())
    grid = payload["snapshot"]
    assert _to_float(grid["values"][1][6]) == 1000.0  # 10 * 100
    assert _to_float(grid["values"][2][6]) == 2000.0  # 5 * 400
    assert _to_float(grid["values"][3][6]) == 3000.0  # SUM(G2:G3)
    assert abs(payload["budget_amount"] - 3000.0) < 0.01  # summary (TOTAL) row


def _write_inherit_xlsx(folder) -> str:
    """A code on one row, then rows that OMIT the code (belong to the row above).
    No Amount column → no summary row interferes."""
    import os

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "100 Main St"
    ws.append(["Cost Code", "Name", "Description"])
    ws.append(["11-31-0020", "Appliances Materials", ""])
    ws.append(["", "Range", ""])  # omitted code → inherit
    ws.append(["", "Hood", ""])  # omitted code → inherit
    ws.append(["12-30-0000", "Cabinet", ""])  # new code
    path = os.path.join(str(folder), "inherit.xlsx")
    wb.save(path)
    return path


def test_cost_code_inheritance_and_merge(db, tmp_path):
    from costflow.cost_code import CostCodeEntry, CostCodeIndex
    from costflow.services.project_budget_workbook import build_version_payload, scan_budget_files

    idx = CostCodeIndex(
        [
            CostCodeEntry(
                code="11-31-0020",
                description="Appliances Materials",
                desc_zh="家用电器材料",
                level=3,
                sort_index=0,
            ),
            CostCodeEntry(
                code="12-30-0000", description="Cabinet", desc_zh="橱柜", level=2, sort_index=1
            ),
        ]
    )
    MasterDataMirrorDAO(db).upsert_project(LOCAL_ORG_ID, "P1", "100 Main St")
    scans = scan_budget_files(db, [_write_inherit_xlsx(tmp_path)], None)
    payload = build_version_payload(scans[0], "P1", "100 Main St", idx)
    rec = payload["recognized"]
    # rows 2,3 (Range/Hood) omit the code → inherit 11-31-0020 from row 1 (#6)
    assert rec["1"]["cost_code"] == "11-31-0020 Appliances Materials"
    assert rec["2"]["cost_code"] == "11-31-0020 Appliances Materials"
    assert rec["3"]["cost_code"] == "11-31-0020 Appliances Materials"
    assert rec["4"]["cost_code"] == "12-30-0000 Cabinet"
    # recognition cols merged across the inherited group rows 1-3 (#5)
    assert [1, 3] in payload["snapshot"]["recog_merges"]


def test_leaf_detail_sum_excludes_subtotals():
    from costflow.services.project_budget_workbook import leaf_detail_sum

    grid = {
        "values": [
            ["Cost Codes", "Description", "Budget"],  # header (idx 0)
            ["01-00-0000", "General Requirement", "3000"],  # L1 rollup (= grand total)
            ["01-51-0000", "Temp Utilities", "1000"],  # L2 rollup
            ["01-51-0013", "Temp Power", "1000"],  # L3 leaf
            ["01-54-0000", "Construction Aids", "2000"],  # L2 leaf (no L3 amounts)
            ["01-54-0031", "OSHA item", ""],  # empty child
        ]
    }
    lm = {"0": "cost_code", "1": "description", "2": "budget"}
    # sections roll up → cross-check = sum of L1 sections (3000), NOT 3000+1000+1000+2000
    assert leaf_detail_sum(grid, lm, 1, -1) == 3000.0


def test_leaf_detail_sum_flat_budget():
    from costflow.services.project_budget_workbook import leaf_detail_sum

    grid = {
        "values": [
            ["Cost Codes", "Description", "Budget"],
            ["04-42-0010", "A", "1000"],  # L3 leaf
            ["06-11-0000", "B", "2000"],  # L2 leaf (no children) → counted
        ]
    }
    lm = {"0": "cost_code", "1": "description", "2": "budget"}
    assert leaf_detail_sum(grid, lm, 1, -1) == 3000.0  # no L1 → leaf-tree sum


def test_leaf_detail_sum_tail_markups_after_total_row():
    # item#6 真实布局(61 Irving / S0054): L1 段码 rollup 求和 = 裸标签「Total」小计, 其下又有
    # Contractor Overhead / Construction Contingency(项目级加价, 不在任何 L1 内) + grand total。
    # 修前 cross-check 取 l1_sum 漏掉尾部加价 → 误报「与分项合计不一致」。修后应 = grand total。
    from costflow.services.project_budget_workbook import leaf_detail_sum

    grid = {
        "values": [
            ["Cost Codes", "Description", "Budget"],  # 0 header
            ["01-00-0000", "Division 1", "1000"],  # 1 L1 rollup
            ["03-00-0000", "Division 3", "2000"],  # 2 L1 rollup  → l1_sum = 3000
            ["", "Total", "3000"],  # 3 裸标签 Total(= l1_sum)
            ["01-21-0016", "Contractor Overhead", "0"],  # 4 尾部加价(L3, Total 之下)
            ["01-21-0017", "Construction Contingency", "500"],  # 5 尾部加价 → +500
            ["", "", "3500"],  # 6 grand total 行(summary)
        ]
    }
    lm = {"0": "cost_code", "1": "description", "2": "budget"}
    # summary_row_index = 6 (grand total), 不计入; 修后 = 3000 + 500 = 3500 = 权威总额。
    assert leaf_detail_sum(grid, lm, 1, 6) == 3500.0


def test_leaf_detail_sum_no_total_row_keeps_l1_sum():
    # 没有「= l1_sum 的裸标签 Total 行」(加价在顶部已并入 L1, 如 560 Madrone) → 不加尾部, 保持 l1_sum。
    from costflow.services.project_budget_workbook import leaf_detail_sum

    grid = {
        "values": [
            ["Cost Codes", "Description", "Budget"],
            ["01-00-0000", "Division 1 (含 overhead)", "1500"],  # L1 已含加价
            ["03-00-0000", "Division 3", "2000"],  # → l1_sum = 3500
            ["01-21-0017", "Contingency 明细", "500"],  # L1 之内的明细(在 Total 行之前)
        ]
    }
    lm = {"0": "cost_code", "1": "description", "2": "budget"}
    assert leaf_detail_sum(grid, lm, 1, -1) == 3500.0  # 无 Total 标签行 → 仅 l1_sum


def test_filename_project_match_for_default_sheet(db, tmp_path):
    import os

    from openpyxl import Workbook

    from costflow.services.project_budget_workbook import scan_budget_files

    MasterDataMirrorDAO(db).upsert_project(LOCAL_ORG_ID, "S1", "718 Belden Dr")
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"  # default/blank sheet name → match by file name instead
    ws.append(["Cost Code", "Name", "Amount"])
    ws.append(["04-42-0010", "x", "100"])
    path = os.path.join(str(tmp_path), "718 Belden Dr.xlsx")
    wb.save(path)
    scans = scan_budget_files(db, [path], None)
    assert scans[0]["suggested_project_id"] == "S1"  # matched via the file name


# ---------------------------------------------------------------------------
# M5: editing — cell edit, Cost Code override, summary-row pick, column labels
# ---------------------------------------------------------------------------


def _parsed_from_grid(idx, grid=None):
    """Build a model-ready ``parsed`` dict (via the real import path) for a sample grid."""
    from costflow.services.project_budget_workbook import build_version_payload

    scan = {
        "grid": grid or _sample_grid(),
        "header_row_number": 1,
        "column_label_map": {"0": "cost_code", "1": "item", "2": "quantity", "3": "budget"},
        "file_name": "b.xlsx",
        "sheet_name": "A",
        "original_columns": ["Cost Code", "Item", "Qty", "Amount"],
    }
    parsed = build_version_payload(scan, "P1", "P", idx)
    parsed["project_id"] = "P1"
    return parsed


def test_recompute_recognition_matches_build_payload(db):
    from costflow.services.project_budget_workbook import recompute_recognition

    idx = _index()
    parsed = _parsed_from_grid(idx)
    rec, merges = recompute_recognition(
        parsed["snapshot"],
        parsed["column_label_map"],
        parsed["header_row_number"],
        parsed["summary_row_index"],
        idx,
    )
    assert rec == parsed["recognized"]
    assert merges == parsed["snapshot"]["recog_merges"]


def test_model_edit_data_cell_resignals_and_rerecognizes(qapp):
    from costflow.views.budget_sheet import BudgetSheetModel

    idx = _index()
    m = BudgetSheetModel(_parsed_from_grid(idx), index=idx, editable=True)
    seen = []
    m.edited.connect(lambda rc: seen.append(rc))
    # Quantity also participates in footer/breakdown classification.
    assert m.setData(m.index(1, 4), "99") is True
    assert m.data(m.index(1, 4)) == "99"
    assert seen[-1] is True
    # edit the Cost Code source column (original col 0 = model col 2) on row 2 → re-recognise
    assert m.setData(m.index(2, 2), "04-42-0010") is True
    assert seen[-1] is True
    assert m.data(m.index(2, 0)) == "04-42-0010 Concrete Labor"
    assert m.data(m.index(2, 1)) == "混凝土人工"


def test_model_cost_code_manual_override_sticks(qapp):
    from costflow.views.budget_sheet import BudgetSheetModel

    idx = _index()
    m = BudgetSheetModel(_parsed_from_grid(idx), index=idx, editable=True)
    # manually override row 1's Cost Code via the combined dropdown string
    assert m.setData(m.index(1, 0), "06-11-0000 Wood Framing") is True
    assert m.data(m.index(1, 0)) == "06-11-0000 Wood Framing"
    assert m.data(m.index(1, 1)) == "木结构框架"
    assert m.recognized_dict()["1"].get("override") is True
    # editing the underlying Cost Code cell must NOT clobber the manual override
    m.setData(m.index(1, 2), "04-42-0010")
    assert m.recognized_dict()["1"]["cost_code"] == "06-11-0000 Wood Framing"


def test_model_summary_row_toggle_updates_amount(qapp):
    from costflow.views.budget_sheet import BudgetSheetModel

    idx = _index()
    m = BudgetSheetModel(_parsed_from_grid(idx), index=idx, editable=True)
    assert m.summary_row_index() == 3  # auto-picked the TOTAL row (3000)
    assert abs(m.summary_budget_amount() - 3000.0) < 1e-6
    assert m.set_summary_row(1) == 1  # move to row 1 (amount 1000)
    assert abs(m.summary_budget_amount() - 1000.0) < 1e-6
    assert m.set_summary_row(1) == -1  # click same row again → clear
    assert m.summary_budget_amount() is None


def test_model_set_column_label_reassigns_budget(qapp):
    from costflow.views.budget_sheet import BudgetSheetModel

    idx = _index()
    m = BudgetSheetModel(_parsed_from_grid(idx), index=idx, editable=True)
    assert abs(m.summary_budget_amount() - 3000.0) < 1e-6  # budget = original col 3
    cleared = m.set_column_label(2, "budget")  # relabel col 2 → uniqueness clears col 3
    assert 3 in cleared
    assert abs(m.summary_budget_amount() - 0.0) < 1e-6  # row3 col2 is empty
    m.set_summary_row(1)
    assert abs(m.summary_budget_amount() - 10.0) < 1e-6  # row1 col2 (Qty) = 10


def test_widget_edit_persists_to_current_version(qapp, db):
    import json

    from costflow.views.budget_sheet import BudgetSheetWidget, parse_version_row

    idx = _index()
    dao = ProjectBudgetVersionDAO(db)
    dao.add_version(LOCAL_ORG_ID, "P1", _sample_version())
    parsed = parse_version_row(dao.current_for_project(LOCAL_ORG_ID, "P1"))
    w = BudgetSheetWidget(parsed, dao=dao, index=idx, org_id=LOCAL_ORG_ID, editable=True)
    try:
        assert w.model.setData(w.model.index(1, 3), "EDITED") is True  # orig col 1, row 1
        w.model.set_summary_row(1)  # authoritative amount → row 1 (1000)
        cur = dao.current_for_project(LOCAL_ORG_ID, "P1")
        snap = json.loads(cur["snapshot_json"])
        assert snap["values"][1][1] == "EDITED"
        assert cur["summary_row_index"] == 1
        assert abs(float(cur["budget_amount"]) - 1000.0) < 1e-6
        assert len(dao.history_for_project(LOCAL_ORG_ID, "P1")) == 1  # edits ≠ new version
    finally:
        w.deleteLater()


def test_update_current_can_clear_budget_amount(db):
    dao = ProjectBudgetVersionDAO(db)
    dao.add_version(LOCAL_ORG_ID, "P1", _sample_version(amount=3000.0))
    assert dao.current_for_project(LOCAL_ORG_ID, "P1")["budget_amount"] == 3000.0
    dao.update_current(LOCAL_ORG_ID, "P1", budget_amount=None)  # explicit None → NULL
    assert dao.current_for_project(LOCAL_ORG_ID, "P1")["budget_amount"] is None
    dao.update_current(LOCAL_ORG_ID, "P1", budget_amount=500.0)
    dao.update_current(LOCAL_ORG_ID, "P1", summary_row_index=2)  # omitted → unchanged
    cur = dao.current_for_project(LOCAL_ORG_ID, "P1")
    assert cur["budget_amount"] == 500.0 and cur["summary_row_index"] == 2


def test_widget_label_strip_relabels_and_persists(qapp, db):
    import json

    from costflow.views.budget_sheet import BudgetSheetWidget, parse_version_row

    idx = _index()
    dao = ProjectBudgetVersionDAO(db)
    dao.add_version(LOCAL_ORG_ID, "P1", _sample_version())
    parsed = parse_version_row(dao.current_for_project(LOCAL_ORG_ID, "P1"))
    w = BudgetSheetWidget(parsed, dao=dao, index=idx, org_id=LOCAL_ORG_ID, editable=True)
    try:
        assert w._label_strip is not None
        assert len(w._label_combos) == 4  # one dropdown per original column
        assert w._label_combos[0].currentData() == "cost_code"  # auto-detected label
        # relabel original col 2 (Qty) → budget; uniqueness must clear col 3's budget combo
        combo2 = w._label_combos[2]
        combo2.setCurrentIndex(combo2.findData("budget"))
        assert w._label_combos[3].currentData() == ""
        lm = json.loads(dao.current_for_project(LOCAL_ORG_ID, "P1")["column_label_map_json"])
        assert lm.get("2") == "budget" and "3" not in lm  # persisted
    finally:
        w.deleteLater()


# ---------------------------------------------------------------------------
# M6: version history + tab management (rename / soft-delete / restore)
# ---------------------------------------------------------------------------


def test_rename_tab_moves_to_empty_project(db):
    dao = ProjectBudgetVersionDAO(db)
    dao.add_version(LOCAL_ORG_ID, "P1", _sample_version("v1", 3000.0))
    assert dao.rename_tab(LOCAL_ORG_ID, "P1", "P2", new_alias="Proj Two") is True
    assert dao.current_for_project(LOCAL_ORG_ID, "P1") is None  # emptied
    assert dao.current_for_project(LOCAL_ORG_ID, "P2")["version_id"] == "v1"  # moved
    assert {str(t["project_id"]) for t in dao.list_tabs(LOCAL_ORG_ID)} == {"P2"}


def test_rename_tab_refuses_when_target_has_budget(db):
    dao = ProjectBudgetVersionDAO(db)
    dao.add_version(LOCAL_ORG_ID, "P1", _sample_version("v1", 3000.0))
    dao.add_version(LOCAL_ORG_ID, "P2", _sample_version("v2", 5000.0))
    assert dao.rename_tab(LOCAL_ORG_ID, "P1", "P2") is False  # target not empty → refuse
    assert dao.current_for_project(LOCAL_ORG_ID, "P1")["version_id"] == "v1"  # unchanged
    assert dao.current_for_project(LOCAL_ORG_ID, "P2")["version_id"] == "v2"


def test_soft_delete_restore_and_deleted_tabs(db):
    dao = ProjectBudgetVersionDAO(db)
    dao.add_version(LOCAL_ORG_ID, "P1", _sample_version("v1"))
    dao.soft_delete_tab(LOCAL_ORG_ID, "P1")
    assert dao.list_tabs(LOCAL_ORG_ID) == []
    assert [str(t["project_id"]) for t in dao.deleted_tabs(LOCAL_ORG_ID)] == ["P1"]
    assert len(dao.history_for_project(LOCAL_ORG_ID, "P1")) == 1  # history kept
    dao.restore_tab(LOCAL_ORG_ID, "P1")
    assert [str(t["project_id"]) for t in dao.list_tabs(LOCAL_ORG_ID)] == ["P1"]
    assert dao.deleted_tabs(LOCAL_ORG_ID) == []


def test_version_history_dialog_lists_and_marks_current(qapp, db, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    import copy

    from costflow.views.budget_sheet import parse_version_row
    from costflow.views.budget_workbook import BudgetVersionHistoryDialog

    dao = ProjectBudgetVersionDAO(db)
    dao.add_version(LOCAL_ORG_ID, "P1", _sample_version("v1", 3000.0))
    v2 = _sample_version("v2", 9999.0)
    v2["snapshot"] = copy.deepcopy(v2["snapshot"])
    v2["snapshot"]["values"][1][3] = "8888"  # different content → real new version
    dao.add_version(LOCAL_ORG_ID, "P1", v2)
    parsed = [parse_version_row(r) for r in dao.history_for_project(LOCAL_ORG_ID, "P1")]
    dlg = BudgetVersionHistoryDialog(parsed, "Proj A", parent=None)
    try:
        assert dlg.table.rowCount() == 2
        states = {dlg.table.item(r, 4).text() for r in range(2)}
        assert states == {"当前", "历史"}
    finally:
        dlg.deleteLater()


def test_readonly_history_sheet_not_editable(qapp, db):
    from PyQt6.QtCore import Qt as _Qt

    from costflow.views.budget_sheet import BudgetSheetWidget, parse_version_row

    dao = ProjectBudgetVersionDAO(db)
    dao.add_version(LOCAL_ORG_ID, "P1", _sample_version())
    parsed = parse_version_row(dao.current_for_project(LOCAL_ORG_ID, "P1"))
    w = BudgetSheetWidget(parsed, editable=False)
    try:
        flags = w.model.flags(w.model.index(1, 2))  # a data cell
        assert not bool(flags & _Qt.ItemFlag.ItemIsEditable)  # read-only
        assert w._label_strip is None  # no label strip in read-only mode
    finally:
        w.deleteLater()


# ---------------------------------------------------------------------------
# 预算汇总表 排序 / 筛选 (#4)
# ---------------------------------------------------------------------------


def _build_summary_model(rows):
    """rows = [(pid, name, type, owner, budget_text)] → a 9-col QStandardItemModel
    shaped like BudgetSummaryWidget's source (budget col gets a numeric sort key)."""
    from PyQt6.QtGui import QStandardItem, QStandardItemModel

    from costflow.views.budget_workbook import _SORT_ROLE, _summary_num

    m = QStandardItemModel(0, 9)
    for pid, name, typ, owner, budget in rows:
        items = [QStandardItem("") for _ in range(9)]
        items[0] = QStandardItem(pid)
        items[1] = QStandardItem(name)
        items[2] = QStandardItem(typ)
        items[3] = QStandardItem(owner)
        items[7] = QStandardItem(budget)
        items[7].setData(_summary_num(budget, -1.0), _SORT_ROLE)
        for it in items:
            it.setData(
                it.data(_SORT_ROLE) if it.data(_SORT_ROLE) is not None else it.text().casefold(),
                _SORT_ROLE,
            )
        m.appendRow(items)
    return m


def test_summary_filter_proxy_combines(qapp):
    from costflow.views.budget_workbook import _SummaryFilterProxy

    m = _build_summary_model(
        [
            ("P1", "Alpha", "住宅", "张三", "1,000.00"),
            ("P2", "Beta", "商业", "李四", ""),
            ("P3", "Gamma", "住宅", "王五", "2,000.00"),
        ]
    )
    proxy = _SummaryFilterProxy()
    proxy.setSourceModel(m)
    assert proxy.rowCount() == 3
    proxy.set_filters(type_="住宅")
    assert proxy.rowCount() == 2
    proxy.set_filters(type_="", owner="李四")
    assert proxy.rowCount() == 1
    proxy.set_filters(owner="", budget="has")
    assert proxy.rowCount() == 2
    proxy.set_filters(budget="none")
    assert proxy.rowCount() == 1
    proxy.set_filters(budget="", search="gamma")  # case-insensitive, any column
    assert proxy.rowCount() == 1


def test_summary_proxy_numeric_sort(qapp):
    from PyQt6.QtCore import Qt as _Qt

    from costflow.views.budget_workbook import _SummaryFilterProxy

    m = _build_summary_model(
        [
            ("P1", "A", "", "", "100.00"),
            ("P2", "B", "", "", "2,000.00"),
            ("P3", "C", "", "", "30.00"),
        ]
    )
    proxy = _SummaryFilterProxy()
    proxy.setSourceModel(m)
    proxy.sort(7, _Qt.SortOrder.DescendingOrder)  # 预算金额 desc
    names = [proxy.index(r, 1).data() for r in range(proxy.rowCount())]
    assert names == ["B", "A", "C"]  # 2000 > 100 > 30 (numeric, not string "30">"2000")


def test_summary_widget_reload_populates(qapp, db, monkeypatch):
    import types

    from costflow.services import business_api_read_models as read_models
    from costflow.services.project_views import PresentedRow, PresentedView
    from costflow.views.budget_workbook import BudgetSummaryWidget

    MasterDataMirrorDAO(db).upsert_project(LOCAL_ORG_ID, "P1", "100 Main St")
    ProjectBudgetVersionDAO(db).add_version(LOCAL_ORG_ID, "P1", _sample_version())
    api_view = PresentedView(
        view_key="project_info",
        rows=(
            PresentedRow(
                row_key="P1",
                section="confirmed",
                values={"project_id": "P1", "project_number": "P1", "project_name": "Main"},
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_project_info_view_for_desktop",
        lambda db, cloud, fallback_view=None: read_models.ReadModelViewResult(
            view=api_view, source="api_live", snapshot_version="project_info:budget-reload"
        ),
    )
    workbook = types.SimpleNamespace(_scope_pids=set())
    w = BudgetSummaryWidget(
        window=types.SimpleNamespace(_costflow_db=db, _costflow_cloud=object()),
        workbook=workbook,
    )
    try:
        assert w.src.rowCount() == 0
        assert w.proxy.rowCount() == 0
        workbook._scope_pids = {"P1"}
        w.reload()
        assert w.src.rowCount() == 1
        assert w.proxy.rowCount() == 1  # no filter → all rows visible
        workbook._scope_pids = None
        w.reload()
        assert w.src.rowCount() == 1
    finally:
        w.deleteLater()


def test_summary_widget_prefers_business_api_project_info_when_flag_enabled(qapp, db, monkeypatch):
    import types

    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models
    from costflow.services.project_views import PresentedRow, PresentedView
    from costflow.views.budget_workbook import BudgetSummaryWidget

    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    api_view = PresentedView(
        view_key="project_info",
        rows=(
            PresentedRow(
                row_key="P-API-BUDGET",
                section="confirmed",
                values={
                    "project_id": "P-API-BUDGET",
                    "project_number": "P-API-BUDGET-001",
                    "project_name": "API Budget Project",
                    "project_type": "Townhome",
                    "cost_owner": "Owner API",
                    "building_area": 4321.0,
                },
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_project_info_view_for_desktop",
        lambda db, cloud, fallback_view=None: read_models.ReadModelViewResult(
            view=api_view,
            source="api_live",
            snapshot_version="project_info:snap-budget",
        ),
    )

    w = BudgetSummaryWidget(window=types.SimpleNamespace(_costflow_db=db, _costflow_cloud=object()))
    try:
        assert w.src.rowCount() == 1
        assert w.src.item(0, 0).text() == "P-API-BUDGET-001"
        assert w.src.item(0, 1).text() == "API Budget Project"
        assert w.src.item(0, 2).text() == "Townhome"
    finally:
        w.deleteLater()


def test_summary_widget_footer_totals(qapp, db, monkeypatch):
    # 条7(owner): 汇总表底部固定合计行, 预算金额按可见行求和(此处 1 项目=3000)。
    import types

    from costflow.services import business_api_read_models as read_models
    from costflow.services.project_views import PresentedRow, PresentedView
    from costflow.views.budget_workbook import BudgetSummaryWidget, _summary_num

    MasterDataMirrorDAO(db).upsert_project(LOCAL_ORG_ID, "P1", "100 Main St")
    ProjectBudgetVersionDAO(db).add_version(LOCAL_ORG_ID, "P1", _sample_version())  # amount 3000
    api_view = PresentedView(
        view_key="project_info",
        rows=(
            PresentedRow(
                row_key="P1",
                section="confirmed",
                values={"project_id": "P1", "project_number": "P1", "project_name": "Main"},
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_project_info_view_for_desktop",
        lambda db, cloud, fallback_view=None: read_models.ReadModelViewResult(
            view=api_view, source="api_live", snapshot_version="project_info:budget-footer"
        ),
    )
    w = BudgetSummaryWidget(window=types.SimpleNamespace(_costflow_db=db, _costflow_cloud=object()))
    try:
        assert w.footer_model.item(0, 0).text()  # 合计标签非空
        assert _summary_num(w.footer_model.item(0, 7).text()) == 3000.0  # 预算金额合计
    finally:
        w.deleteLater()
