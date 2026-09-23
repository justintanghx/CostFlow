"""所见即所得带样式工作簿导出 (大改造III B2a)。

一个**与 Qt 无关、纯数据**的导出层: 调用方(B2b 的 ``Grid.export_snapshot``)把当前视图渲染态
整理成 ``ExportSheet`` 列表(列/行/样式/合并/折叠层级/超链接), 这里用 openpyxl 写成带样式的
``.xlsx`` —— 背景填充、字体粗体/颜色、列宽、冻结表头、合并单元格、Excel 行大纲(折叠)、流程
原始网址超链接, 力求与界面所见一致。

设计为纯函数 + 普通 dataclass, 便于单测(写出后用 openpyxl 读回断言), 不引入 Qt 依赖。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

_ALIGN = {
    "left": "left",
    "right": "right",
    "center": "center",
}


def _argb(hex_color: str | None) -> str | None:
    """``#RRGGBB`` / ``RRGGBB`` → openpyxl 的 ``RRGGBB``(去掉 #)。无效返回 None。"""
    if not hex_color:
        return None
    s = str(hex_color).strip().lstrip("#")
    if len(s) == 8:  # 已是 ARGB
        return s.upper()
    if len(s) == 6 and all(c in "0123456789abcdefABCDEF" for c in s):
        return s.upper()
    return None


@dataclass
class ExportColumn:
    key: str
    label: str
    width_chars: float = 13.0  # openpyxl 列宽按字符算(调用方把 px≈px/7 折算)
    align: str = "left"
    group_id: str = ""  # F1: 所属列分组(界面 GroupedHeader band) → 导出列 +/- 伸缩分组


@dataclass
class ExportCell:
    value: object = ""
    bg: str | None = None  # 背景填充, #RRGGBB
    fg: str | None = None  # 字体色, #RRGGBB
    bold: bool = False
    hyperlink: str | None = None  # 流程原始网址(Lark/Ramp)等
    number_format: str | None = None
    literal: bool = False


@dataclass
class ExportChart:
    """原生 Excel 柱状+折线组合图(从写入工作表的数据块生成, 非图片——Excel 里可编辑/缩放)。

    付款视角的「每月支付额」就用它: ``categories``=期间(月/周/季), ``values``=每期总额; 柱显量、线显势。"""

    title: str
    categories: list  # X 轴(期间)
    values: list  # 每期数值(柱与线同源, 与界面 matplotlib 图同口径)
    value_title: str = "每期支付额"  # 数值列标题(图例/数据块表头)


@dataclass
class ExportSheet:
    name: str
    columns: list[ExportColumn]
    rows: list[list[ExportCell]]  # 每行 = 与 columns 等长的单元格列表
    freeze_header_rows: int = 1  # 冻结顶部 N 行(表头)
    # 数据区合并(0 基, 不含表头行): (r1, c1, r2, c2) 闭区间; 行/列号相对数据行/列。
    merges: list[tuple[int, int, int, int]] = field(default_factory=list)
    # 每个数据行的 Excel 大纲层级(0=无, 1/2/3=科目层级) 与是否折叠隐藏。
    outline_levels: list[int] = field(default_factory=list)
    collapsed_rows: list[bool] = field(default_factory=list)
    # 原生 Excel 图(柱状+折线), 如付款视角的每月支付额图。从写入表的数据块生成, 非图片。
    charts: list = field(default_factory=list)  # list[ExportChart]
    auto_filter: bool = False


_HEADER_FILL = "DCE7F7"
_HEADER_FONT = "1A3A6C"
_MAX_OUTLINE = 7  # Excel 大纲层级上限


def _sanitize_sheet_title(name: str, used: set[str]) -> str:
    """Excel sheet 名 ≤31 字符且不含 ``[]:*?/\\``; 去重。"""
    bad = set("[]:*?/\\")
    clean = "".join("_" if ch in bad else ch for ch in str(name or "Sheet")).strip() or "Sheet"
    clean = clean[:31]
    base = clean
    n = 2
    while clean in used:
        suffix = f"_{n}"
        clean = (base[: 31 - len(suffix)]) + suffix
        n += 1
    used.add(clean)
    return clean


def _write_sheet(ws, sheet: ExportSheet) -> None:
    ncols = len(sheet.columns)
    # 列宽 + 表头。
    for ci, col in enumerate(sheet.columns, start=1):
        letter = get_column_letter(ci)
        ws.column_dimensions[letter].width = max(4.0, float(col.width_chars or 13.0))
        cell = ws.cell(row=1, column=ci, value=col.label)
        cell.font = Font(bold=True, color=_HEADER_FONT)
        cell.fill = PatternFill(start_color=_HEADER_FILL, end_color=_HEADER_FILL, fill_type="solid")
        cell.alignment = Alignment(horizontal=_ALIGN.get(col.align, "left"), vertical="center")

    # 数据行(Excel 行号 = 数据行序 + 2, 因表头占第 1 行)。
    for ri, row in enumerate(sheet.rows):
        excel_row = ri + 2
        for ci in range(ncols):
            ec = row[ci] if ci < len(row) else ExportCell()
            cell = ws.cell(row=excel_row, column=ci + 1, value=ec.value)
            if ec.literal and isinstance(ec.value, str):
                cell.data_type = "s"
            if ec.number_format:
                cell.number_format = ec.number_format
            align = _ALIGN.get(sheet.columns[ci].align, "left") if ci < ncols else "left"
            cell.alignment = Alignment(horizontal=align, vertical="center")
            fg = _argb(ec.fg)
            if ec.bold or fg:
                cell.font = Font(bold=bool(ec.bold), color=fg)
            bg = _argb(ec.bg)
            if bg:
                cell.fill = PatternFill(start_color=bg, end_color=bg, fill_type="solid")
            if ec.hyperlink:
                cell.hyperlink = ec.hyperlink
        # 行大纲层级 + 折叠。
        if ri < len(sheet.outline_levels):
            lvl = max(0, min(int(sheet.outline_levels[ri] or 0), _MAX_OUTLINE))
            if lvl:
                ws.row_dimensions[excel_row].outline_level = lvl
        if ri < len(sheet.collapsed_rows) and sheet.collapsed_rows[ri]:
            ws.row_dimensions[excel_row].hidden = True

    # 合并单元格(数据坐标 → Excel 坐标: +2 行偏移, +1 列偏移)。
    for r1, c1, r2, c2 in sheet.merges:
        try:
            ws.merge_cells(start_row=r1 + 2, start_column=c1 + 1, end_row=r2 + 2, end_column=c2 + 1)
        except Exception:
            continue

    # 原生 Excel 柱状+折线图(付款视角每月支付额): 在表下方写数据块, 再据其生成 Excel 自带的图(可编辑)。
    _write_native_charts(ws, sheet, ncols)

    # 列大纲分组(F1, owner 2026-06-23): 同 group_id 的连续列归一个可折叠组 —— 每组**首列**留
    # level0 作锚(它也分隔相邻组, 否则两组连续 level1 列会被 Excel 并成一个组), 其余列 level1,
    # → Excel 列头出 +/- 可折叠伸缩, 与界面分组带(成本科目/预算/动态成本/…)对应。summaryRight=False:
    # +/- 按钮落在组左侧(锚列侧), 与界面「折叠开关在组首」观感一致。
    gi = 0
    while gi < ncols:
        gid = str(sheet.columns[gi].group_id or "")
        gj = gi
        while gj + 1 < ncols and str(sheet.columns[gj + 1].group_id or "") == gid:
            gj += 1
        if gid and gj > gi:  # 多列组: 首列锚不分级, 其余列入折叠组
            for c in range(gi + 1, gj + 1):
                ws.column_dimensions[get_column_letter(c + 1)].outline_level = 1
        gi = gj + 1
    ws.sheet_properties.outlinePr.summaryRight = False

    # 冻结表头。
    fr = max(0, int(sheet.freeze_header_rows or 0))
    if fr > 0:
        ws.freeze_panes = f"A{fr + 1}"
    if sheet.auto_filter and ncols:
        ws.auto_filter.ref = f"A1:{get_column_letter(ncols)}{len(sheet.rows) + 1}"
    # 大纲方框显示在上方(与界面"开关行在父级"一致)。
    ws.sheet_properties.outlinePr.summaryBelow = False


def _write_native_charts(ws, sheet: ExportSheet, ncols: int) -> None:
    """据 ``sheet.charts`` 在表右侧写「期间|数值」数据块, 再生成**原生 Excel 柱状+折线组合图**(钉在表
    下方)。是 Excel 自带的图(可在 Excel 里编辑/改样式/缩放), 不是图片。"""
    charts = getattr(sheet, "charts", None) or []
    if not charts:
        return
    try:
        from openpyxl.chart import BarChart, LineChart, Reference
    except Exception:
        return
    data_col0 = ncols + 2  # 数据块放主表右侧(隔一列), 不挤主表
    chart_row = 1 + len(sheet.rows) + 3  # 图锚在表下方
    for ci, ch in enumerate(charts):
        cats = list(getattr(ch, "categories", None) or [])
        vals = list(getattr(ch, "values", None) or [])
        if not cats:
            continue
        cat_col = data_col0 + ci * 3  # 多图各占一组数据列
        val_col = cat_col + 1
        ws.cell(row=1, column=cat_col, value="期间")
        ws.cell(row=1, column=val_col, value=getattr(ch, "value_title", "") or "金额")
        for i in range(len(cats)):
            ws.cell(row=2 + i, column=cat_col, value=cats[i])
            ws.cell(row=2 + i, column=val_col, value=(vals[i] if i < len(vals) else None))
        last = 1 + len(cats)
        data = Reference(ws, min_col=val_col, min_row=1, max_row=last)
        cref = Reference(ws, min_col=cat_col, min_row=2, max_row=last)
        bar = BarChart()
        bar.type = "col"
        bar.title = getattr(ch, "title", "") or ""
        bar.add_data(data, titles_from_data=True)
        bar.set_categories(cref)
        line = LineChart()
        line.add_data(data, titles_from_data=True)
        line.set_categories(cref)
        try:
            bar += line  # 折线叠加到柱状(组合图: 柱显量、线显势, 同界面)
        except Exception:
            pass
        bar.height = 7.5
        bar.width = 16
        try:
            ws.add_chart(bar, f"A{chart_row}")
        except Exception:
            continue
        chart_row += 16  # 下一个图在更下方


def export_views(sheets: list[ExportSheet], path: str) -> str:
    """把多个 ``ExportSheet`` 写成一个带样式的 ``.xlsx``(每个 sheet 一个视角/项目)。返回 path。"""
    wb = Workbook()
    wb.remove(wb.active)  # 去掉默认空表
    used: set[str] = set()
    if not sheets:
        wb.create_sheet("Empty")
    for sheet in sheets:
        ws = wb.create_sheet(_sanitize_sheet_title(sheet.name, used))
        _write_sheet(ws, sheet)
    wb.save(path)
    return path
