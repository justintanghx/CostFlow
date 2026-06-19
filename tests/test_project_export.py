"""#15 导出项目层级表(增量1): GridRow→ExportSheet 转换器 + 汇总/项目信息 sheet 装配 + 文件名净化。"""

from __future__ import annotations

from costflow.services.project_export import (
    build_all_projects_summary_sheet,
    build_project_cost_summary_sheet,
    build_project_info_sheet,
    grid_rows_to_export_sheet,
    safe_filename,
)
from costflow.views.grid import GridRow
from costflow.views.grid_columns import GridColumn


def _col(key, label, **kw):
    return GridColumn(key=key, label=label, group_id="g", **kw)


def test_converter_maps_cells_styles_outline():
    cols = [_col("a", "科目", width=140), _col("b", "金额", width=120, align="right")]
    row = GridRow(row_id="r1", record_id=-1, level=0, background="#EEEEEE", cost_code_level=2)
    row.cells["a"] = "06-00-0000"
    row.cells["b"] = "1,234.50"
    row.cell_backgrounds["b"] = "#FFF8E1"  # 单元格级背景覆盖整行
    row.cell_fg["b"] = "#C62828"
    row.cell_bold.add("a")

    sheet = grid_rows_to_export_sheet([row], cols, "测试sheet")
    assert sheet.name == "测试sheet"
    assert [c.key for c in sheet.columns] == ["a", "b"]
    assert sheet.columns[1].align == "right"
    assert sheet.freeze_header_rows == 1
    assert sheet.outline_levels == [2]

    cell_a, cell_b = sheet.rows[0]
    assert cell_a.value == "06-00-0000"
    assert cell_a.bold is True
    assert cell_a.bg == "#EEEEEE"  # 无单元格级 → 用整行背景
    assert cell_b.value == "1,234.50"
    assert cell_b.bg == "#FFF8E1"  # 单元格级覆盖
    assert cell_b.fg == "#C62828"
    assert cell_b.bold is False


def test_converter_handles_missing_cells_and_none():
    cols = [_col("a", "A"), _col("missing", "缺")]
    row = GridRow(row_id="r", record_id=-1, level=0)
    row.cells["a"] = None  # None → 空串
    sheet = grid_rows_to_export_sheet([row], cols, "s")
    assert sheet.rows[0][0].value == ""  # None 归一空串
    assert sheet.rows[0][1].value == ""  # 缺列 → 空串
    assert sheet.outline_levels == [0]


def test_safe_filename_sanitizes():
    assert safe_filename("S0042/560:Madrone*?") == "S0042_560_Madrone_"  # 连续非法字符合一
    assert safe_filename("") == "项目"
    assert len(safe_filename("x" * 200)) == 80


def test_summary_and_info_sheets_smoke(loaded_window):
    # 装配不崩 + 列齐(真实数据由 owner 目视验收; 这里只锁结构)。
    db = loaded_window._costflow_db
    summary = build_all_projects_summary_sheet(db, ["S0042", "S0010"])
    assert summary.name == "全项目汇总"
    assert len(summary.columns) > 0
    assert summary.freeze_header_rows == 1

    cs = build_project_cost_summary_sheet(db, "S0042")
    assert cs.name == "成本汇总"
    assert len(cs.columns) > 0

    info = build_project_info_sheet(db, "S0042")
    assert info.name == "项目信息"
    assert len(info.columns) > 0


def test_export_writes_multisheet_workbook(loaded_window, tmp_path):
    # 端到端: 装配 sheet → export_views 写 xlsx → openpyxl 读回, 确认多 sheet + 汇总在最前。
    import os

    from openpyxl import load_workbook

    from costflow.services.excel_workbook_export import export_views
    from costflow.services.project_export import (
        build_all_projects_summary_sheet,
        build_project_sheets,
    )

    db = loaded_window._costflow_db
    summary = build_all_projects_summary_sheet(db, ["S0042"])
    sheets = build_project_sheets(db, "S0042", summary)
    assert [s.name for s in sheets] == ["全项目汇总", "成本汇总", "项目信息"]  # 汇总加在最前

    path = os.path.join(str(tmp_path), "S0042.xlsx")
    export_views(sheets, path)
    wb = load_workbook(path)
    assert wb.sheetnames[0] == "全项目汇总"  # 第一个 sheet = 全项目汇总
    assert "成本汇总" in wb.sheetnames
    assert "项目信息" in wb.sheetnames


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


def _any_recognized_pid(window):
    eng = window._costflow_split_engine
    for rows in (getattr(eng, "rows_by_record", {}) or {}).values():
        for sr in rows:
            pid = str(getattr(sr, "recognized_project_id", "") or "")
            if pid:
                return pid
    return "NO_SUCH_PID"


def test_financial_view_export_scopes_and_restores_view_mode(loaded_window):
    # #15 增量2: 单项目财务视角导出——离屏装配不改 live view_mode, 产出 4 张 ExportSheet。
    from costflow.services.excel_workbook_export import ExportSheet
    from costflow.views.grid_columns import ViewMode

    win = loaded_window
    pid = _any_recognized_pid(win)
    saved = win._v2_view_mode

    rows = win._v2_build_rows_for_export(ViewMode.COST_CODE, pid)
    assert win._v2_view_mode == saved  # ★离屏装配后 live 视角必须还原
    assert isinstance(rows, list)

    sheets = win._v2_export_project_view_sheets(pid, "测试项目")
    # owner 2026-06-19 顺序(增量4 的 项目预算/付款/成本报告 暂缺)。
    assert [s.name for s in sheets] == [
        "科目视角",
        "合同台账",
        "流程视角",
        "无流程付款",
        "供应商视角",
        "费用类别视角",
        "工人名单",
    ]
    assert all(isinstance(s, ExportSheet) for s in sheets)
    assert win._v2_view_mode == saved  # 主数据视角的 _nav_scope 临时切也须还原


def test_export_hide_ids_keeps_only_target_project_leaves(loaded_window):
    # scope 正确性: hide_ids 恰好隐藏「别项目叶子」, 留下的叶子识别项目全 == 目标 pid。
    win = loaded_window
    eng = win._costflow_split_engine
    pid = _any_recognized_pid(win)
    if pid == "NO_SUCH_PID":
        return  # 合成库无识别项目 → 跳过(真实库验)
    records = [
        r
        for r in (win._costflow_records or [])
        if any(
            str(getattr(sr, "recognized_project_id", "") or "") == pid
            for sr in eng.rows_by_record.get(r.record_id, []) or []
        )
    ]
    hide = win._v2_export_hide_ids_for_project(records, pid)
    # 所有「未隐藏的取数叶子」识别项目都应是目标 pid(别项目叶子已进 hide)。
    for rec in records:
        for sr in eng.rows_by_record.get(rec.record_id, []) or []:
            rpid = str(getattr(sr, "recognized_project_id", "") or "")
            if rpid and rpid != pid and getattr(sr, "row_id", None) is not None:
                assert sr.row_id in hide, f"别项目叶子 {sr.row_id}({rpid}) 应被隐藏"
