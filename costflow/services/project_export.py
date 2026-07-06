"""#15 导出项目层级表(owner 2026-06-19): 每个选中项目 → 一个多-sheet Excel。

**所见即所得**: 导出与「导出当前显示页」完全同一路径——把 live grid scope 到每个项目、逐视角渲染,
再 ``Grid.export_snapshot()``(真实合并单元格/样式/折叠全保留)。该编排在 ``main_window`` 控制器侧
(``_v2_export_project_hierarchy`` + 辅助), 因为要驱动 live grid。本模块只留与 grid 无关的纯工具。

历史: 早先用过「headless GridRow→ExportSheet 转换器」, 但它丢失了合并单元格(合并由 live grid 的
apply_state/setSpan 计算, 不在 GridRow 上)→ 导出与软件不一致。owner 2026-06-19 要求所见即所得后,
改为驱动 live grid + export_snapshot, 该转换器与按 db 装配的 sheet 构造器已退役。
"""

from __future__ import annotations

import re


def safe_filename(name: str) -> str:
    """项目名 → 安全文件名片段(去 Windows 非法字符, 截断)。"""
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", str(name or "").strip())
    return (cleaned or "项目")[:80]


def qtableview_to_export_sheet(view, name: str, language: str | None = None):
    """通用「任意 QTableView 当前所见 → ExportSheet」(含真实合并)。用于项目预算等非主-grid 的表格视图,
    取得与 ``Grid.export_snapshot`` 同样的所见即所得效果(读 model.data 各 role + view 的实际 span)。"""
    from PyQt6.QtCore import Qt

    from .excel_workbook_export import ExportCell, ExportColumn, ExportSheet
    from .i18n import current_language, label_for_language

    model = view.model() if view is not None else None
    if model is None:
        return None
    lang = language or current_language()
    nrows, ncols = model.rowCount(), model.columnCount()
    if ncols == 0:
        return None

    def _hex(brush):
        if brush is None:
            return None
        try:
            return brush.color().name()
        except AttributeError:
            try:
                return brush.name()
            except AttributeError:
                return None

    out_cols = []
    for c in range(ncols):
        label = model.headerData(c, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole)
        width = view.columnWidth(c) or 90
        out_cols.append(
            ExportColumn(
                key=f"c{c}",
                label="" if label is None else label_for_language(str(label), lang),
                width_chars=max(4.0, round(width / 7.0, 1)),
                align="left",
            )
        )
    out_rows, merges, covered = [], [], set()
    for r in range(nrows):
        cells = []
        for c in range(ncols):
            idx = model.index(r, c)
            val = model.data(idx, Qt.ItemDataRole.DisplayRole)
            font = model.data(idx, Qt.ItemDataRole.FontRole)
            cells.append(
                ExportCell(
                    value="" if val is None else val,
                    bg=_hex(model.data(idx, Qt.ItemDataRole.BackgroundRole)),
                    fg=_hex(model.data(idx, Qt.ItemDataRole.ForegroundRole)),
                    bold=bool(font.bold()) if font is not None else False,
                )
            )
            if (r, c) not in covered:  # 只在真左上角记一次合并(钳到表范围)
                rs, cs = view.rowSpan(r, c), view.columnSpan(r, c)
                if rs > 1 or cs > 1:
                    merges.append((r, c, min(r + rs - 1, nrows - 1), min(c + cs - 1, ncols - 1)))
                    for rr in range(r, r + rs):
                        for cc in range(c, c + cs):
                            if (rr, cc) != (r, c):
                                covered.add((rr, cc))
        out_rows.append(cells)
    return ExportSheet(
        name=label_for_language(name, lang),
        columns=out_cols,
        rows=out_rows,
        freeze_header_rows=1,
        merges=merges,
    )
