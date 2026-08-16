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
from .metrics_view import (
    G_FIXED,
    metric_column_title_for_language,
    metric_group_title_for_language,
    metric_mid_title_for_language,
)

_ROW_H = 26
_TOP_BG = "#DCE7F7"
_TOP_FG = "#1A3A6C"
_MID_BG = "#EAF1FB"
_MID_FG = "#2A4D7A"
_LEAF_BG = "#F5F8FC"
_LEAF_FG = "#263238"
_BORDER = "#B0BEC5"
_FROZEN_DIVIDER = "#107c41"  # 冻结区右缘竖线(与 grid.FROZEN_DIVIDER_COLOR 同值)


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
        # 单控件冻结(owner 2026-06-20): 要钉在最左、不随横滚的可见逻辑列(前 N 个)。
        self._frozen_cols: List[int] = []
        self.setSectionsClickable(True)
        self.setStretchLastSection(False)
        self.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMouseTracking(True)

    def set_frozen_cols(self, cols: Sequence[int]) -> None:
        """设要冻结的可见逻辑列(前 N 个), 表头在固定 x 原地重画这几列。空=取消。"""
        new = [int(c) for c in (cols or [])]
        if new != self._frozen_cols:
            self._frozen_cols = new
            self.viewport().update()

    def logicalIndexAt(self, *args) -> int:  # type: ignore[override]
        """命中测试: 固定冻结带内的点映射回对应冻结列(横滚后列菜单/筛选仍命中看到的那一列)。"""
        if args and self._frozen_cols:
            a = args[0]
            x = a.x() if hasattr(a, "x") else int(a)
            fw = sum(self.sectionSize(c) for c in self._frozen_cols)
            if 0 <= x < fw:
                xx = 0
                for c in self._frozen_cols:
                    w = self.sectionSize(c)
                    if xx <= x < xx + w:
                        return c
                    xx += w
        return super().logicalIndexAt(*args)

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
        from costflow.services.i18n import current_language

        language = current_language()
        col = self._cols[idx]
        if col.group_id == G_FIXED:
            return metric_column_title_for_language(col, language)
        if level == 0:
            return metric_group_title_for_language(
                col.group_id,
                str(self._group_labels.get(col.group_id, "")),
                language,
            )
        if level == 1 and self._levels == 3:
            spec = self._mid_labels.get(col.key)
            return metric_mid_title_for_language(spec, language) if spec else ""
        return metric_column_title_for_language(col, language)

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
                        self._draw_text(
                            painter,
                            full.adjusted(4, 0, -4, 0),
                            self._label(idx, level),
                        )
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
        self._paint_frozen_region(painter)
        painter.end()

    def _paint_frozen_region(self, painter: QPainter) -> None:
        """把冻结列表头在固定最左 x 原地重画(单控件冻结), 盖住横滚后滚走的表头, 与主体冻结列对齐。"""
        cols = self._frozen_cols
        if not cols:
            return
        total_h = _ROW_H * self._levels
        x_by: Dict[int, int] = {}
        x = 0
        for c in cols:
            x_by[c] = x
            x += self.sectionSize(c)
        frozen_w = x
        if frozen_w <= 0:
            return
        painter.fillRect(QRect(0, 0, frozen_w, total_h), QColor("#FAFBFC"))
        border = QPen(QColor(_BORDER))
        for level in range(self._levels):
            top = level * _ROW_H
            i = 0
            while i < len(cols):
                c0 = cols[i]
                if not (0 <= c0 < len(self._cols)):
                    i += 1
                    continue
                col = self._cols[c0]
                key = self._span_key(c0, level)
                j = i
                # ★冻结表头顺序错乱根治(同 grid.GroupedHeader._paint_frozen_region a67de51):
                #   合并段**只按 span_key**, 不要求逻辑列号连续。冻结带里相邻两列在视觉上就是挨着
                #   的(中间被列级别/折叠隐藏的列已被压掉), 故同段冻结列即便逻辑号有缺口也应连成
                #   **一条**band。旧代码加 `cols[j+1]==cols[j]+1` → 缺口处把一段(如「建筑面积」)
                #   劈成两条相邻同名 band(冻结列表头顺序错乱)。
                while (
                    j + 1 < len(cols)
                    and 0 <= cols[j + 1] < len(self._cols)
                    and self._span_key(cols[j + 1], level) == key
                ):
                    j += 1
                x0 = x_by[c0]
                w = sum(self.sectionSize(cols[k]) for k in range(i, j + 1))
                if col.group_id == G_FIXED:
                    if level == 0:
                        full = QRect(x0, 0, w, total_h)
                        painter.fillRect(full, QColor(_LEAF_BG))
                        painter.setPen(border)
                        painter.drawRect(full.adjusted(0, 0, -1, -1))
                        painter.setPen(QColor(_LEAF_FG))
                        self._draw_text(
                            painter,
                            full.adjusted(4, 0, -4, 0),
                            self._label(c0, level),
                        )
                    i = j + 1
                    continue
                bg, fg = self._level_colors(level)
                cell = QRect(x0, top, w, _ROW_H)
                painter.fillRect(cell, bg)
                painter.setPen(border)
                painter.drawRect(cell.adjusted(0, 0, -1, -1))
                painter.setPen(fg)
                self._draw_text(painter, cell.adjusted(4, 0, -4, 0), self._label(c0, level))
                i = j + 1
        painter.fillRect(QRect(frozen_w - 1, 0, 2, total_h), QColor(_FROZEN_DIVIDER))

    def _draw_text(self, painter: QPainter, rect: QRect, text: str) -> None:
        if not text:
            return
        fm = painter.fontMetrics()
        if fm.horizontalAdvance(text) > rect.width():
            text = fm.elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)
