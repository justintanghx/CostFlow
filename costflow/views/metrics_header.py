"""指标分析 建面/基准单方 的 Excel 式合并多级表头(大改造III owner 验收④ M2)。

owner 要项目并排按组展示, 表头分级合并:
  * 建面单方(三级): 行1 项目名(横跨该项目全部列, 合并) / 行2 建筑面积·生活面积 + 面积值(从项目信息
    抓, 各横跨3列合并) / 行3 列名(预算金额/各单方…)。
  * 基准单方(两级): 行1 项目名(合并) / 行2 列名。
  * 固定列(Cost Code/科目中文描述/基准指标)纵向合并、跨满所有表头行。

参数化自 ``MetricTable``(columns/group_labels/mid_labels), 与列宽/横向滚动联动(QHeaderView 原生)。
列组 +/- 折叠为后续 M2b(与现有按列筛选的 sectionClicked 有交互冲突, 单独做)。
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QHeaderView

from .grid_columns import GridColumn
from .metrics_view import G_FIXED

_ROW_H = 26
_TOP_BG = "#DCE7F7"
_TOP_FG = "#1A3A6C"
_MID_BG = "#EAF1FB"
_MID_FG = "#2A4D7A"
_LEAF_BG = "#F5F8FC"
_LEAF_FG = "#263238"
_BORDER = "#B0BEC5"


class MetricsHeaderView(QHeaderView):
    """建面/基准单方的多级合并表头。"""

    def __init__(
        self,
        columns: Sequence[GridColumn],
        group_labels: Dict[str, str],
        mid_labels: Optional[Dict[str, Tuple[str, str]]] = None,
        parent=None,
    ):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._cols: List[GridColumn] = list(columns)
        self._group_labels = dict(group_labels or {})
        self._mid_labels = dict(mid_labels or {})
        self._levels = 3 if self._mid_labels else 2
        self.setSectionsClickable(True)
        self.setStretchLastSection(False)
        self.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMouseTracking(True)

    def sizeHint(self):
        s = super().sizeHint()
        s.setHeight(_ROW_H * self._levels + 4)
        return s

    # ---- 跨度计算 ----
    def _span_key(self, idx: int, level: int) -> str:
        if idx < 0 or idx >= len(self._cols):
            return ""
        col = self._cols[idx]
        if col.group_id == G_FIXED:
            return f"fix::{col.key}"  # 固定列各自纵向合并(不与邻列横向并)
        if level == 0:
            return f"grp::{col.group_id}"
        if level == 1 and self._levels == 3:
            spec = self._mid_labels.get(col.key)
            return spec[1] if spec else f"mid::{col.key}"
        return f"leaf::{col.key}"  # 列名行: 各列独立

    def _label(self, idx: int, level: int) -> str:
        col = self._cols[idx]
        if col.group_id == G_FIXED:
            return col.label  # 固定列: 纵向合并显示列名
        if level == 0:
            return str(self._group_labels.get(col.group_id, ""))
        if level == 1 and self._levels == 3:
            spec = self._mid_labels.get(col.key)
            return spec[0] if spec else ""
        return col.label

    def _level_colors(self, level: int) -> Tuple[QColor, QColor]:
        if level == 0:
            return QColor(_TOP_BG), QColor(_TOP_FG)
        if level == 1 and self._levels == 3:
            return QColor(_MID_BG), QColor(_MID_FG)
        return QColor(_LEAF_BG), QColor(_LEAF_FG)

    def _span_run(self, idx: int, level: int) -> Tuple[int, int]:
        """该列在某层所属合并跨度的 [起列, 止列](含)。"""
        key = self._span_key(idx, level)
        start = idx
        while start > 0 and self._span_key(start - 1, level) == key:
            start -= 1
        end = idx
        while end + 1 < len(self._cols) and self._span_key(end + 1, level) == key:
            end += 1
        return start, end

    def paintEvent(self, event) -> None:
        """★整张表头一次性绘制(不再逐 section): 每个合并跨度只填一次底、画一次边框、写一次居中
        文字。旧的 paintSection 逐列绘制会让右侧列的填充把左缘列画的跨列合并文字盖掉 → 顶部
        合并行渲染成空白(owner 2026-06-12 反馈, 已用真实渲染 PNG 确认)。单次绘制后无任何后续
        填充覆盖, 文字必显; 且跨度内无内部竖线 → 干净合并格, 与 mockup 一致。"""
        if not self._cols:
            super().paintEvent(event)
            return
        painter = QPainter(self.viewport())
        n = len(self._cols)
        total_h = _ROW_H * self._levels
        painter.fillRect(self.viewport().rect(), QColor("#FAFBFC"))
        border = QPen(QColor(_BORDER))
        for level in range(self._levels):
            top = level * _ROW_H
            idx = 0
            while idx < n:
                col = self._cols[idx]
                start, end = self._span_run(idx, level)
                x = self.sectionViewportPosition(start)
                w = sum(self.sectionSize(i) for i in range(start, end + 1))
                if col.group_id == G_FIXED:
                    # 固定列: 一个跨满全部表头行的合并格, 只在 level 0 画一次。
                    if level == 0:
                        full = QRect(x, 0, w, total_h)
                        painter.fillRect(full, QColor(_LEAF_BG))
                        painter.setPen(border)
                        painter.drawRect(full.adjusted(0, 0, -1, -1))
                        painter.setPen(QColor(_LEAF_FG))
                        self._draw_text(painter, full.adjusted(4, 0, -4, 0), col.label)
                    idx = end + 1
                    continue
                bg, fg = self._level_colors(level)
                cell = QRect(x, top, w, _ROW_H)
                painter.fillRect(cell, bg)
                painter.setPen(border)
                painter.drawRect(cell.adjusted(0, 0, -1, -1))
                painter.setPen(fg)
                self._draw_text(painter, cell.adjusted(4, 0, -4, 0), self._label(start, level))
                idx = end + 1
        painter.end()

    def _draw_text(self, painter: QPainter, rect: QRect, text: str) -> None:
        if not text:
            return
        # 条28: 列名/固定列/面积词随语言翻译(项目名等未登记串原样返回)。中间行「建筑面积 1234」
        # 整串不命中 → 拆「词 + 数值」单独翻词。
        from costflow.services.i18n import label as _lbl

        translated = _lbl(text)
        if translated == text and " " in text:
            head, _, tail = text.partition(" ")
            head2 = _lbl(head)
            if head2 != head:
                translated = f"{head2} {tail}"
        text = translated
        fm = painter.fontMetrics()
        if fm.horizontalAdvance(text) > rect.width():
            text = fm.elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)
