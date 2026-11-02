"""#15 导出项目层级表: 接进现有「导出」菜单 + 所见即所得(驱动 live grid export_snapshot)+ 文件名净化。

owner 2026-06-19: 导出必须与「导出当前显示页」一模一样(真实合并单元格/样式), 不要全项目汇总,
导出前可按视角取消勾选列。导出 = 把 live grid scope 到每个项目逐视角渲染再 export_snapshot, 完后
**还原原视角/范围**(本测试锁还原)。
"""

from __future__ import annotations

from costflow.services.project_export import safe_filename


def test_safe_filename_strips_illegal_and_truncates():
    assert safe_filename('a/b:c*d?e"f<g>h|i') == "a_b_c_d_e_f_g_h_i"
    assert safe_filename("") == "project"
    assert safe_filename("", fallback="项目") == "项目"
    assert len(safe_filename("x" * 200)) == 80


def test_export_menu_routes_to_hierarchy_not_new_button(main_window, monkeypatch):
    # owner 2026-06-19: 复用现有「导出」菜单(导出选择项目/所有项目), 不新建按钮。
    # 锁: 选择/所有 项目(Excel)→ 层级导出; 当前显示页 → 原 export_data; 选择项目 CSV → 只提示不导。
    import costflow.app.controllers.analysis as analysis_mod

    win = main_window
    calls = {"hier": [], "data": []}
    monkeypatch.setattr(win, "_v2_export_project_hierarchy", lambda m: calls["hier"].append(m))
    monkeypatch.setattr(win, "export_data", lambda m: calls["data"].append(m))
    monkeypatch.setattr(analysis_mod.QMessageBox, "information", lambda *a, **k: None)

    win._v2_on_toolbar_action("export.selected.xlsx", {})
    win._v2_on_toolbar_action("export.all.xlsx", {})
    win._v2_on_toolbar_action("export.current.xlsx", {})
    win._v2_on_toolbar_action("export.selected.csv", {})  # CSV 多 sheet 不支持 → 只提示

    assert calls["hier"] == ["selected", "all"]
    assert calls["data"] == ["excel"]  # 仅「当前显示页」走原导出; CSV 选择项目不导


def test_export_grid_view_specs_are_grid_views_in_owner_order(loaded_window, request):
    # 导出的 9 个 grid 视角（含成本汇总明细）必须都走主 grid(可 export_snapshot), 不混入栈页视图。
    from costflow.services.i18n import current_language, set_language
    from costflow.views.grid_columns import ViewMode

    previous = current_language()
    set_language("zh")
    request.addfinalizer(lambda: set_language(previous))
    win = loaded_window
    specs = win._v2_export_grid_view_specs()
    names = [n for _vm, n in specs]
    assert names == [
        "成本汇总",
        "成本汇总明细",
        "项目信息",
        "科目视角",
        "合同台账",
        "流程视角",
        "无流程成本",
        "供应商视角",
        "费用类别视角",
    ]
    # 每个都用主 grid(否则 export_snapshot 取不到) —— 复用控制器的 _v2_freeze_target 判据。
    saved = win._v2_view_mode
    for vm, _n in specs:
        win._v2_view_mode = vm
        assert win._v2_view_uses_main_grid(), vm
    win._v2_view_mode = saved
    # ★所见即所得导出会临时切视角/范围渲染; 完后必须把 live 状态完整还原(否则导出后界面错乱)。
    win._v2_view_mode = ViewMode.FLOW
    saved = win._v2_export_capture_state()
    assert saved["view"] == ViewMode.FLOW

    # 模拟导出中途把状态切到别的项目/视角。
    win._v2_view_mode = ViewMode.COST_CODE
    win._nav_scope = object()
    win._v2_export_restore_state(saved)

    assert win._v2_view_mode == ViewMode.FLOW  # 视角还原
    assert win._nav_scope == saved["nav_scope"]  # 范围还原


def test_export_write_retries_when_file_locked(main_window, monkeypatch, tmp_path):
    # owner 2026-06-19 实测根因: 目标 Excel 被占用(在 Excel 里开着)→ PermissionError。
    # 锁: 同名被占用时自动加 (1) 后缀写出, 不让一个锁住的文件毁掉整次导出。
    import costflow.services.excel_workbook_export as ewe

    win = main_window
    calls = []

    def fake_export_views(sheets, path):
        import os

        calls.append(os.path.basename(path))
        if os.path.basename(path) == "P_proj.xlsx":  # 首个名字「被占用」
            raise PermissionError(13, "Permission denied")
        # 换名后成功

    monkeypatch.setattr(ewe, "export_views", fake_export_views)
    fname = win._v2_export_write_workbook([], str(tmp_path), "P_proj")
    assert fname == "P_proj(1).xlsx"  # 占用 → 换 (1)
    assert calls == ["P_proj.xlsx", "P_proj(1).xlsx"]
