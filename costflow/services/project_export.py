"""#15 导出项目层级表(owner 2026-06-19): 每个选中项目 → 一个多-sheet Excel。

每个项目文件的 sheet 顺序: **全项目汇总**(所有选中项目每项一行, 加在最前) + 该项目各视角 sheet。
本模块是**纯数据装配**(无 widget): 用现成 presenter 的 ``build_*_rows`` 按单项目取 ``GridRow``, 经
``grid_rows_to_export_sheet`` 转成 ``ExportSheet``(参照 Grid.export_snapshot 的字段读法, 但脱离 widget),
再交 ``excel_workbook_export.export_views`` 写出。可离屏冒烟测试。

增量交付(见 plans/ui-1-5-export-blueprint.md):
* 增量1(本文件起步): 转换器 + 全项目汇总 + 成本汇总 + 项目信息(scope 干净, db 过滤)。
* 增量2: 科目/流程/供应商/费用类别(build_rows + recognized_project_id 行级 scope, 经控制器助手)。
* 增量3: 付款 / 项目预算 / 工人名单(bespoke)。 增量4: 成本报告。
"""

from __future__ import annotations

from collections.abc import Sequence

from .excel_workbook_export import ExportCell, ExportColumn, ExportSheet


def grid_rows_to_export_sheet(rows: Sequence, columns: Sequence, sheet_name: str) -> ExportSheet:
    """把一组 ``GridRow`` + 视图列(``GridColumn``)转成带样式的 ``ExportSheet``(所见即所得)。

    取值 = ``row.cells[col.key]``; 背景 = 单元格级 ``cell_backgrounds`` 优先, 否则整行 ``background``;
    前景 = ``cell_fg``; 粗体 = ``col.key in cell_bold``; 折叠层级 = ``cost_code_level``(科目层级树)。
    """
    out_cols = [
        ExportColumn(
            key=str(getattr(c, "key", "")),
            label=str(getattr(c, "label", "") or getattr(c, "key", "")),
            width_chars=max(4.0, round((getattr(c, "width", 90) or 90) / 7.0, 1)),
            align=getattr(c, "align", "left"),
        )
        for c in columns
    ]
    out_rows: list[list[ExportCell]] = []
    outline_levels: list[int] = []
    for row in rows:
        cells = getattr(row, "cells", {}) or {}
        cell_bg = getattr(row, "cell_backgrounds", {}) or {}
        cell_fg = getattr(row, "cell_fg", {}) or {}
        cell_bold = getattr(row, "cell_bold", set()) or set()
        row_bg = getattr(row, "background", "") or None
        out_cells: list[ExportCell] = []
        for c in columns:
            key = str(getattr(c, "key", ""))
            v = cells.get(key, "")
            out_cells.append(
                ExportCell(
                    value="" if v is None else v,
                    bg=cell_bg.get(key) or row_bg,
                    fg=cell_fg.get(key),
                    bold=key in cell_bold,
                )
            )
        out_rows.append(out_cells)
        outline_levels.append(int(getattr(row, "cost_code_level", 0) or 0))
    return ExportSheet(
        name=sheet_name,
        columns=out_cols,
        rows=out_rows,
        freeze_header_rows=1,
        outline_levels=outline_levels,
    )


def _cost_summary_rows(db, project_ids):
    from costflow.services.project_views import CostSummaryFilter
    from costflow.views.presenter import build_cost_summary_rows

    flt = CostSummaryFilter(project_ids=frozenset(str(p) for p in project_ids if str(p).strip()))
    # include_unconfirmed=False: 只要选中项目(均为已确认项目)的汇总行, 不带未确认散区。
    return build_cost_summary_rows(db, filters=flt, include_unconfirmed=False)


def build_all_projects_summary_sheet(db, project_ids, sheet_name: str = "全项目汇总") -> ExportSheet:
    """「全项目汇总」sheet: 所有选中项目每项一行(预算/已发生/待发生/动态/超支), 加在每个文件最前。"""
    from costflow.views.grid_columns import ViewMode, visible_columns

    rows = _cost_summary_rows(db, project_ids)
    return grid_rows_to_export_sheet(rows, visible_columns(ViewMode.COST_SUMMARY), sheet_name)


def build_project_cost_summary_sheet(db, project_id: str, sheet_name: str = "成本汇总") -> ExportSheet:
    """单项目「成本汇总」sheet(该项目一行)。"""
    from costflow.views.grid_columns import ViewMode, visible_columns

    rows = _cost_summary_rows(db, [project_id])
    return grid_rows_to_export_sheet(rows, visible_columns(ViewMode.COST_SUMMARY), sheet_name)


def build_project_info_sheet(db, project_id: str, sheet_name: str = "项目信息") -> ExportSheet:
    """单项目「项目信息」sheet(按 row.raw_cells['project_id'] 过滤到该项目)。"""
    from costflow.views.grid_columns import ViewMode, visible_columns
    from costflow.views.presenter import build_project_info_rows

    pid = str(project_id)
    rows = [
        r
        for r in build_project_info_rows(db)
        if str((getattr(r, "raw_cells", {}) or {}).get("project_id") or "") == pid
    ]
    return grid_rows_to_export_sheet(rows, visible_columns(ViewMode.PROJECT_INFO), sheet_name)


def build_project_sheets(db, project_id: str, summary_sheet: ExportSheet) -> list[ExportSheet]:
    """一个项目文件的全部 sheet: [全项目汇总(共享)] + 该项目各视角 sheet。

    ``summary_sheet`` 由调用方对整批选中项目算一次后传入(每个文件第一个 sheet 都是它, owner: 加在最前)。
    增量1 含: 全项目汇总 / 成本汇总 / 项目信息。增量2+ 追加 科目/流程/供应商/费用类别/合同/无流程/付款/预算/工人/报告。
    """
    sheets: list[ExportSheet] = [summary_sheet]
    try:
        sheets.append(build_project_cost_summary_sheet(db, project_id))
    except Exception as e:  # noqa: BLE001 — 单 sheet 失败不连累整本导出
        print(f"export 成本汇总 sheet warning ({project_id}): {e}")
    try:
        sheets.append(build_project_info_sheet(db, project_id))
    except Exception as e:  # noqa: BLE001
        print(f"export 项目信息 sheet warning ({project_id}): {e}")
    return sheets


def safe_filename(name: str) -> str:
    """项目名 → 安全文件名片段(去 Windows 非法字符, 截断)。"""
    import re

    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", str(name or "").strip())
    return (cleaned or "项目")[:80]
