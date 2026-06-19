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


@dataclass
class ExportCell:
    value: object = ""
    bg: str | None = None  # 背景填充, #RRGGBB
    fg: str | None = None  # 字体色, #RRGGBB
    bold: bool = False
    hyperlink: str | None = None  # 流程原始网址(Lark/Ramp)等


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
    # 嵌入图片: [(png_bytes, anchor_cell)], 如付款视角的柱状+折线图(渲染成 PNG 钉在表下方)。
    images: list[tuple[bytes, str]] = field(default_factory=list)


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

    # 嵌入图片(付款柱状+折线图等): 钉在指定锚点单元格。
    for png_bytes, anchor in getattr(sheet, "images", None) or []:
        if not png_bytes:
            continue
        try:
            import io

            from openpyxl.drawing.image import Image as _XLImage

            ws.add_image(_XLImage(io.BytesIO(png_bytes)), anchor)
        except Exception:
            continue  # openpyxl/Pillow 缺失或图片异常 → 跳过图片, 不毁整表

    # 冻结表头。
    fr = max(0, int(sheet.freeze_header_rows or 0))
    if fr > 0:
        ws.freeze_panes = f"A{fr + 1}"
    # 大纲方框显示在上方(与界面"开关行在父级"一致)。
    ws.sheet_properties.outlinePr.summaryBelow = False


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
