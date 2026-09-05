"""Excel/WPS 式 +/- 纵向大纲表头 (大改造III B1, 从 budget_sheet 抽出复用)。

在行号左侧画带边框的 [+]/[−] 方框 + 组内竖向连线([+]=已折叠可展开, [−]=已展开可折叠),
行号右对齐在方框右边。点击沿用既有 ``sectionClicked``。

**模型契约**: 宿主 model 需暴露三个属性(都用 getattr 容错读取):
- ``_groups``: ``{toggle_row: (start, end)}`` 可折叠分组(见 services.outline.compute_outline_groups)
- ``_collapsed``: ``set[int]`` 已折叠的开关行
- ``_summary_row``: ``int`` 汇总行(加粗显示, 无则 -1)

供「项目预算表 (budget_sheet)」与「主网格各视角 (grid.py, 大改造III B1b)」共用。
"""

from __future__ import annotations

from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QHeaderView


class OutlineHeader(QHeaderView):
    """纵向表头: 行号左侧画 Excel/WPS 式 +/- 方框与竖向连线。"""

    STRIP_W = 20  # 左侧大纲区宽度(放方框/连线)
    _BOX = 11  # +/- 方框边长

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Vertical, parent)
        self.setSectionsClickable(True)
        self.setHighlightSections(False)

    def _groups_collapsed(self):
        m = self.model()
        return (getattr(m, "_groups", {}) or {}, getattr(m, "_collapsed", set()) or set())

    def strip_width(self) -> int:
        """左侧大纲带宽度: 有可折叠分组=STRIP_W, 否则 0(宿主据此给行号列定宽)。"""
        return self.STRIP_W if self._groups_collapsed()[0] else 0

    def paintSection(self, painter, rect, idx):  # type: ignore[override]
        groups, collapsed = self._groups_collapsed()
        m = self.model()
        # 无任何折叠分组时不占左侧大纲带 → 纵向表头退化为普通行号(对无折叠视图零视觉变化)。
        strip = self.STRIP_W if groups else 0
        painter.save()
        painter.fillRect(rect, QColor("#f3f4f6"))
        painter.setPen(QColor("#d9dde3"))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        painter.drawLine(rect.topRight(), rect.bottomRight())
        is_toggle = idx in groups
        in_group = is_toggle or any(s <= idx <= e for (s, e) in groups.values())
        line_x = rect.left() + strip // 2
        if in_group:  # 竖向连线(把组连成括号)
            painter.setPen(QColor("#9aa3af"))
            painter.drawLine(line_x, rect.top(), line_x, rect.bottom())
        if is_toggle:  # [+]/[−] 方框
            cy = rect.center().y()
            box = QRect(line_x - self._BOX // 2, cy - self._BOX // 2, self._BOX, self._BOX)
            painter.fillRect(box, QColor("#ffffff"))
            painter.setPen(QColor("#6b7280"))
            painter.drawRect(box)
            painter.drawLine(box.left() + 2, box.center().y(), box.right() - 2, box.center().y())
            if idx in collapsed:  # 折叠态 → 竖杠组成 +
                painter.drawLine(
                    box.center().x(), box.top() + 2, box.center().x(), box.bottom() - 2
                )
        # 行号(汇总行加粗), 右对齐在大纲区右侧
        painter.setPen(QColor("#374151"))
        f = painter.font()
        f.setBold(idx == getattr(m, "_summary_row", -1))
        painter.setFont(f)
        num_rect = QRect(
            rect.left() + strip,
            rect.top(),
            rect.width() - strip - 4,
            rect.height(),
        )
        painter.drawText(
            num_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, str(idx + 1)
        )
        marker = m.headerData(idx, Qt.Orientation.Vertical, Qt.ItemDataRole.DecorationRole) if m is not None else None
        if isinstance(marker, QColor):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(marker)
            painter.drawEllipse(QRect(rect.left() + strip + 1, rect.center().y() - 3, 6, 6))
        painter.restore()
