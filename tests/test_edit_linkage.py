"""① 编辑联动地基 —「打开上级完整行」弹窗编辑要写回单一数据源并刷新所有窗口。

之前的 bug：该弹窗(_v2_show_parent_row_content)没接 grid.cellEdited，弹窗里改了
单元格主界面毫无反应。修复 = 弹窗接线 + 一个统一的全窗口广播刷新
(_v2_refresh_all_views)，写回中枢改用它。
"""

from __future__ import annotations


def _select_projects(window, projects):
    window._v2_project_filter.set_confirmed_names(projects, emit=False)
    window._v2_apply_filters(immediate=True)


def _grid_row(window, row_id):
    for r in window._v2_dyn_grid.grid_model().rows():
        if r.row_id == row_id:
            return r
    return None


def test_refresh_all_views_broadcasts_to_open_dialogs(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)

    calls = {"ok": 0}

    class _OkDialog:
        def _v2_refresh(self):
            calls["ok"] += 1

    class _DeletedDialog:
        def _v2_refresh(self):
            raise RuntimeError("wrapped C/C++ object deleted")

    window._v2_parent_row_dialogs = [_OkDialog(), _DeletedDialog()]

    # 不抛异常（已销毁窗口用 RuntimeError 兜底跳过），且正常窗口被刷新一次。
    window._v2_refresh_all_views()

    assert calls["ok"] == 1
    # 主网格仍然渲染出记录行（广播包含主网格刷新）。
    assert window._v2_dyn_grid.grid_model().rows()


def test_parent_row_popup_edit_propagates_to_main_grid(loaded_window):
    window = loaded_window
    _select_projects(window, ["100 Main St"])

    engine = window._costflow_split_engine
    record = next(r for r in window._costflow_records if r.get("request_no") == "REQ-001")
    l0 = engine.rows_by_record[record.record_id][0]

    # 造一个拆分：L0 → 升级为 L1 并加一个 L2 子行（带上级行）。
    child = engine.insert_child(l0.row_id)
    assert child is not None and child.parent_row_id == l0.row_id
    window._v2_refresh_all_views()

    # 打开「上级完整行」弹窗（针对 L2 子行）。
    window._v2_show_parent_row_content(child.row_id)
    dlg = window._v2_parent_row_dialogs[-1]
    assert hasattr(dlg, "_v2_refresh"), "弹窗应注册刷新回调以便被广播刷新"

    # 模拟用户在弹窗里改「备注」单元格（发 cellEdited 信号）。备注是流程级字段，
    # 不涉及拆分金额护栏，能干净地验证"弹窗编辑 → 写回单一数据源 → 刷新所有窗口"。
    old_remark = record.get("remark")
    dlg.grid.cellEdited.emit(child.row_id, "remark", old_remark, "弹窗联动测试")

    # ① 写回了单一数据源（流程记录）—— 修#11: 写库 / 入队 / 同步照常, 立即生效。
    assert record.get("remark") == "弹窗联动测试"

    # 修#11(「上级完整行」弹窗内自动批量编辑·owner 2026-06-24): 弹窗打开期间主网格**重算被推迟**
    # (只写不算, 防跨 10 项目连改时每格全量重算卡死), 关窗才一次性算清。故弹窗仍开着时主网格未更新。
    from PyQt6.QtWidgets import QApplication

    main_row = _grid_row(window, child.row_id)
    assert main_row is not None
    assert main_row.cells.get("remark") != "弹窗联动测试", "修#11: 弹窗开着时主网格应推迟刷新"

    # ② 关闭弹窗 → finished 触发一次性完整刷新 → 主界面网格同步更新（所见即所得, 最终一致）。
    dlg.finished.emit(0)
    QApplication.processEvents()
    main_row = _grid_row(window, child.row_id)
    assert main_row is not None
    assert main_row.cells.get("remark") == "弹窗联动测试"


def test_parent_row_popup_chrome_is_bilingual_without_translating_project(
    loaded_window, monkeypatch
):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()

    window = loaded_window
    _select_projects(window, ["100 Main St"])
    engine = window._costflow_split_engine
    record = next(r for r in window._costflow_records if r.get("request_no") == "REQ-001")
    parent = engine.rows_by_record[record.record_id][0]
    child = engine.insert_child(parent.row_id)
    captured = []
    monkeypatch.setattr(
        window,
        "_v2_open_rowset_dialog",
        lambda **kwargs: captured.append(kwargs),
    )

    try:
        set_language("zh")
        window._v2_show_parent_row_content(child.row_id)
        set_language("en")
        retranslated_title, retranslated_hint = captured[0]["chrome_text_factory"]()
        window._v2_show_parent_row_content(child.row_id)
    finally:
        set_language(previous_language)

    assert len(captured) == 2
    assert "100 Main St" in captured[0]["title"] and "100 Main St" in captured[1]["title"]
    assert "上级行完整内容" in captured[0]["title"]
    assert "Full Parent Row" in captured[1]["title"]
    assert "一级拆分" in captured[0]["hint_text"]
    assert "Level 1 Split" in captured[1]["hint_text"]
    assert "100 Main St" in retranslated_title
    assert "Full Parent Row" in retranslated_title
    assert "Level 1 Split" in retranslated_hint


def test_split_parent_popup_retranslates_persistent_chrome_without_business_values(
    loaded_window,
):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    from PyQt6.QtWidgets import QPushButton

    from costflow.services.i18n import set_language

    window = loaded_window
    _select_projects(window, ["100 Main St"])
    engine = window._costflow_split_engine
    record = next(r for r in window._costflow_records if r.get("request_no") == "REQ-001")
    parent = engine.rows_by_record[record.record_id][0]
    assert engine.insert_child(parent.row_id) is not None
    window._v2_refresh_all_views()
    window._v2_open_current_project_split_parents()
    dialog = window._v2_split_parent_dialogs[-1]

    try:
        set_language("en")
        dialog.retranslate()
        button_texts = [button.text() for button in dialog.findChildren(QPushButton)]
        business_values = [
            str(value)
            for row in dialog.grid.grid_model().rows()
            for value in row.cells.values()
        ]
        assert dialog.windowTitle() == "All Split Rows for Current Project"
        assert "Ctrl+F Find/Replace" in button_texts
        assert "Show/Hide Columns" in button_texts
        assert any("100 Main St" in value for value in business_values)
    finally:
        set_language(previous_language)
        dialog.close()
