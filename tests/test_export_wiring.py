"""大改造III B2b-ii: 导出 Excel 走带样式路径(所见即所得)。"""

import re

from PyQt6.QtWidgets import QDialog, QFileDialog, QInputDialog, QLabel, QMessageBox, QPushButton

from costflow.services.excel_workbook_export import ExportCell, ExportColumn, ExportSheet
from costflow.views.grid_columns import ViewMode

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_no_cjk(texts, *, where):
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


def test_export_excel_uses_styled_path(loaded_window, monkeypatch, tmp_path):
    import costflow.services.excel_workbook_export as ewe

    win = loaded_window
    assert win._v2_dyn_grid is not None
    if not win._v2_grid_export_rows():
        return  # 该视图无可导出行 → 走不到带样式 v2 路径, 跳过
    out = tmp_path / "export.xlsx"
    captured = {}
    monkeypatch.setattr(win, "_v2_pick_export_language", lambda default=None: "en")
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *a, **k: (str(out), "Excel Files (*.xlsx)")),
    )

    def fake_export_views(sheets, path):
        captured["sheets"] = sheets
        captured["path"] = path

    monkeypatch.setattr(ewe, "export_views", fake_export_views)
    win.export_data("excel")

    assert captured["path"] == str(out)
    assert len(captured["sheets"]) == 1
    sheet = captured["sheets"][0]
    assert sheet.name == "Workflow"
    assert sheet.columns
    assert sheet.rows
    assert sheet.freeze_header_rows == 1  # 走 styled snapshot/export_snapshot 路径


def test_project_budget_current_csv_uses_its_visible_widget_not_hidden_grid(
    loaded_window,
    monkeypatch,
    tmp_path,
):
    window = loaded_window
    window._v2_view_mode = ViewMode.PROJECT_BUDGET
    output = tmp_path / "project-budget.csv"
    sheet = ExportSheet(
        name="Project Budget",
        columns=[ExportColumn(key="code", label="Cost Code")],
        rows=[[ExportCell(value="01-00")]],
    )
    monkeypatch.setattr(
        window,
        "_v2_current_project_budget_export_sheet",
        lambda _language=None: sheet,
        raising=False,
    )
    monkeypatch.setattr(
        window,
        "_v2_grid_export_rows",
        lambda: (_ for _ in ()).throw(
            AssertionError("project budget export must not read the hidden grid")
        ),
    )
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *_args, **_kwargs: (str(output), "CSV Files (*.csv)")),
    )
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *_args: None))

    window.export_data("csv")

    assert output.read_text(encoding="utf-8-sig").splitlines() == [
        "Cost Code",
        "01-00",
    ]


def test_cost_report_generic_export_never_falls_through_to_hidden_grid(
    loaded_window,
    monkeypatch,
):
    window = loaded_window
    window._v2_view_mode = ViewMode.COST_REPORT
    messages = []
    monkeypatch.setattr(
        window,
        "_v2_grid_export_rows",
        lambda: (_ for _ in ()).throw(
            AssertionError("cost report export must not read the hidden grid")
        ),
    )
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("generic Excel/CSV save dialog must not open")
            )
        ),
    )
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _parent, title, text: messages.append((title, text))),
    )

    window.export_data("excel")

    assert messages
    assert "Word/PDF" in messages[0][1]


def test_current_view_label_falls_back(request):
    # 取不到 mode 时回退"数据"(不抛)。
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    from costflow.app.main_window import MainWindow

    win = MainWindow.__new__(MainWindow)
    win._v2_dyn_grid = None
    assert win._v2_current_view_label() == "数据"


def test_export_language_picker_is_english_in_english_mode(loaded_window, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    captured = {}

    def _fake_get_item(parent, title, prompt, items, current, editable):
        captured["title"] = title
        captured["prompt"] = prompt
        captured["items"] = list(items)
        captured["current"] = current
        captured["editable"] = editable
        return items[1], True

    monkeypatch.setattr(QInputDialog, "getItem", staticmethod(_fake_get_item))

    set_language("en")
    try:
        choice = loaded_window._v2_pick_export_language()
    finally:
        set_language(previous_language)

    assert choice == "en"
    _assert_no_cjk(
        [captured["title"], captured["prompt"], *captured["items"]],
        where="export language picker",
    )


def test_export_column_picker_dialog_is_english(loaded_window, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    captured = {}

    def _fake_exec(self, *args, **kwargs):
        captured["dialog"] = self
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", _fake_exec)

    set_language("en")
    try:
        result = loaded_window._v2_export_pick_columns(
            [(ViewMode.FLOW, "流程视角"), (ViewMode.COST_SUMMARY, "成本汇总")]
        )
    finally:
        set_language(previous_language)

    assert result is None
    dialog = captured["dialog"]
    texts = [dialog.windowTitle()]
    for widget in dialog.findChildren((QLabel, QPushButton)):
        text = getattr(widget, "text", lambda: "")()
        if text:
            texts.append(text)
    _assert_no_cjk(texts, where="export column picker")


def test_export_cancel_language_choice_keeps_language_and_skips_save_dialog(
    loaded_window, sample_projects, monkeypatch,
    request,
):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    win = loaded_window
    win._v2_project_filter.set_confirmed_names(sample_projects, emit=False)
    win._v2_apply_filters(immediate=True)
    assert win._v2_grid_export_rows()

    monkeypatch.setattr(win, "_v2_pick_export_language", lambda default=None: None)
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(
            lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("save dialog should not open")
            )
        ),
    )

    set_language("en")
    try:
        before = current_language()
        win.export_data("excel")
        after = current_language()
    finally:
        set_language(previous_language)

    assert before == "en"
    assert after == "en"


def test_hierarchy_export_failure_prompt_uses_current_ui_language_after_restore(
    loaded_window, monkeypatch, tmp_path,
    request,
):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    warnings = []
    win = loaded_window

    monkeypatch.setattr(win, "_nav_project_names", lambda: {"P1": "项目一"})
    monkeypatch.setattr(win, "_v2_export_resolve_pids", lambda mode, names: ["P1"])
    monkeypatch.setattr(win, "_v2_pick_export_language", lambda default=None: "zh")
    monkeypatch.setattr(win, "_v2_export_pick_columns", lambda grid_views: {})
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(tmp_path))
    )
    monkeypatch.setattr(win, "_v2_export_capture_state", lambda: {})
    monkeypatch.setattr(win, "_v2_export_restore_state", lambda saved: None)
    monkeypatch.setattr(win, "_v2_export_scope_to_project", lambda pid, name: None)
    raw_sentinel = "raw-export-secret"
    monkeypatch.setattr(win, "_V2_EXPORT_VIEWS", [("grid", "flow", "view.flow")])
    monkeypatch.setattr(
        win,
        "_v2_export_render_view",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError(raw_sentinel)),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda _parent, title, text: (
                warnings.append((title, text)) or QMessageBox.StandardButton.Ok
            )
        ),
    )

    set_language("en")
    try:
        win._v2_export_project_hierarchy("selected")
        assert current_language() == "en"
    finally:
        set_language(previous_language)

    assert warnings
    _assert_no_cjk([text for pair in warnings for text in pair], where="hierarchy export warning")
    assert raw_sentinel not in "\n".join(text for pair in warnings for text in pair)
    assert "diagnostic ID" in warnings[0][1]


def test_export_resolve_all_projects_prompt_is_english(loaded_window, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    questions = []

    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(
            lambda _parent, title, text, *args, **kwargs: (
                questions.append((title, text)) or QMessageBox.StandardButton.No
            )
        ),
    )

    set_language("en")
    try:
        loaded_window._v2_export_resolve_pids(
            "all",
            {f"P{i:02d}": f"项目{i:02d}" for i in range(21)},
        )
    finally:
        set_language(previous_language)

    assert questions
    _assert_no_cjk(
        [text for pair in questions for text in pair], where="export all projects prompt"
    )


def test_export_selected_projects_picker_title_is_english(loaded_window, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    import costflow.views.project_picker_dialog as project_picker_dialog

    seen = {}

    class _FakePicker:
        def __init__(self, projects, multi, title, parent=None):
            seen["title"] = title

        def exec(self):
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr(project_picker_dialog, "ProjectPickerDialog", _FakePicker)

    set_language("en")
    try:
        loaded_window._v2_export_resolve_pids("selected", {"P1": "项目一"})
    finally:
        set_language(previous_language)

    _assert_no_cjk([seen["title"]], where="export selected project picker title")
