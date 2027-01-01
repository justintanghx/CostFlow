"""Excel-like grid for the dynamic-cost workbench (item 8).

This is the Plan-B implementation per the project plan: a ``QTableView`` with
a custom three-row ``GroupedHeader`` and ``QTableView.setSpan`` for vertical
merges. It supports:

  * Multi-row column header (group / leaf)
  * Per-row coloring for split levels (一/二/三级) and cost-code levels
  * Editable cells with combo-box dropdowns (cost code, project, units, etc.)
  * Right-click context menu (delegated to the parent widget via signal)
  * Double-click handler for URL columns (流程附件及数量)
  * Copy / paste support including dropdown cells
  * Public ``apply_rows(rows)`` API — rows are flat dicts produced by the
    presentation layer (``presenter.py``).

The grid is data-source agnostic: the presenter (a separate module) builds
the row payloads from records + split rows + contracts. This separation
keeps the widget code light enough to embed in the existing MainWindow.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from costflow.services.cloud_dropdown_candidates import (
    parse_candidate_source,
    source_key_for_field,
)
from costflow.services.contract_override_state import contract_restore_reason
from costflow.services.download_selection import (
    DOWNLOAD_CHECK_KEY,
    DownloadSelection,
    visible_download_rows,
)
from costflow.services.flow_ready_grid import FlowGroupedRows
from costflow.services.i18n import t as _ui_t
from costflow.services.i18n import t_for_language as _ui_t_for_language

# 修#10 (卡顿·2026-06-24): 自 2026-06-20 单控件 frozen-column refactor 后, self._frozen_view
# 是一个**永久隐藏**的 QTableView (init 后 hide(), 从未 show()); frozen columns 现在通过
# Grid.paintEvent → paint_frozen_columns 原地画。但代码仍把每次 setSpan/setRowHidden/
# setColumnHidden/setColumnWidth 镜像到这个死视角 — 40k 行折叠时 40k × 2 次 setRowHidden
# 是纯浪费。本 flag = "1" 跳过镜像调用 (默认 ON), = "0" 退回老镜像行为 (回退用)。
# 已 audit: 没有任何代码读 _frozen_view 的几何/列宽/隐藏状态 (grep 0 个 .columnWidth/.isHidden/
# .geometry 调用), 故跳过镜像零功能影响。
_FROZEN_VIEW_MIRROR_OFF = os.environ.get("COSTFLOW_DROP_FROZEN_VIEW_MIRROR", "1") != "0"

from PyQt6.QtCore import (
    QAbstractTableModel,
    QEvent,
    QItemSelection,
    QMimeData,
    QModelIndex,
    QPoint,
    QRect,
    QSize,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QKeySequence,
    QPainter,
    QPen,
    QShortcut,
    QStandardItem,
    QStandardItemModel,
)
from PyQt6.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
    QApplication,
    QComboBox,
    QCompleter,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from costflow.services.outline import compute_outline_groups
from costflow.ui_colors import HIGHLIGHT_JUMP

from .grid_columns import (
    ADMIN_EDITABLE_KEYS,
    COLUMNS,
    GROUP_BY_ID,
    GridColumn,
    GridGroup,
    GridRow,
    ViewMode,
    collapsed_total_label,
    visible_columns,
)
from .outline_corner import OutlineCornerControl
from .outline_header import OutlineHeader

# 运行时矩阵组覆盖:GroupedHeader / GridModel 在画 group band 时优先看这个
# 字典,再回退到 GROUP_BY_ID。Grid.set_matrix_columns() 会写入这里;
# Grid.clear_matrix_columns() 清空回静态结构。
_GROUP_OVERRIDES: Dict[str, GridGroup] = {}


def _resolve_group(group_id: str) -> Optional[GridGroup]:
    grp = _GROUP_OVERRIDES.get(group_id)
    if grp is not None:
        return grp
    return GROUP_BY_ID.get(group_id)


# ---------------------------------------------------------------------------
# Multi-row header
# ---------------------------------------------------------------------------

HEADER_ROW_HEIGHT = 28  # px per row (group + leaf)


class GroupedHeader(QHeaderView):
    """Header with one group row above the leaf-column labels.

    The top row paints the group ("合同栏" / "付款信息栏" / …); the bottom row
    is the regular leaf column label.

    Columns are queried from the table model via ``columns()`` so the layout
    stays in lock-step with view mode changes.
    """

    # 用户点击 group band 上的 +/- 图标时发出，由上层在 _collapsed_groups
    # 中切换该 group_id 的折叠/展开状态，再回写给所有 GroupedHeader。
    groupToggleRequested = pyqtSignal(str)

    # +/- 图标边长（含内边距）。R5: 调大更易发现/点击(Excel 式列组折叠)。
    GROUP_ICON_SIZE = 18

    def __init__(
        self, columns: Sequence[GridColumn], orientation=Qt.Orientation.Horizontal, parent=None
    ):
        super().__init__(orientation, parent)
        self._columns: List[GridColumn] = list(columns)
        self._marked_keys: Set[str] = set()
        self._collapsed_groups: Set[str] = set()
        # 单控件冻结(owner 2026-06-20): 要钉在最左、不随横滚的可见逻辑列索引(前 N 个)。空=未冻结。
        # paintEvent 末尾在固定 x 把这几列表头原地重画; logicalIndexAt 把冻结带内的点击映射回这几列。
        self._frozen_cols: List[int] = []
        self._zoom: float = 1.0  # 视角内缩放(owner 2026-06-20): 表头字号/高度按此倍率
        self.setSectionsClickable(True)
        self.setStretchLastSection(False)
        self.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSectionSize(48)
        # Enable tooltips so the full group/leaf label is visible even when
        # the painted text is elided.
        self.setMouseTracking(True)

    def set_columns(self, cols: Sequence[GridColumn]) -> None:
        self._columns = list(cols)
        self.updateGeometries()
        self.viewport().update()

    def set_marked_keys(self, keys: Set[str]) -> None:
        self._marked_keys = set(keys or ())
        self.viewport().update()

    def set_collapsed_groups(self, group_ids: Set[str]) -> None:
        self._collapsed_groups = set(group_ids or ())
        self.viewport().update()

    def set_frozen_cols(self, cols: Sequence[int]) -> None:
        """设要冻结的可见逻辑列(前 N 个), 表头在固定 x 原地重画这几列。空=取消冻结。"""
        new = [int(c) for c in (cols or [])]
        if new != self._frozen_cols:
            self._frozen_cols = new
            self.viewport().update()

    def _frozen_x_by_col(self) -> Dict[int, int]:
        """冻结列 → 其在冻结带内的固定 x(从 0 累加 sectionSize)。"""
        out: Dict[int, int] = {}
        x = 0
        for c in self._frozen_cols:
            out[c] = x
            x += self.sectionSize(c)
        return out

    def _frozen_width(self) -> int:
        return sum(self.sectionSize(c) for c in self._frozen_cols)

    def logicalIndexAt(self, *args) -> int:  # type: ignore[override]
        """命中测试: 落在冻结带(固定最左 N 列)内的点映射回对应冻结列, 而非下方滚走的列。

        这样横滚后点冻结列表头(列菜单 / 组折叠)仍命中用户看到的那一列(否则命中被滚到该位置的别列)。"""
        if args and self._frozen_cols and self.orientation() == Qt.Orientation.Horizontal:
            arg0 = args[0]
            x = arg0.x() if hasattr(arg0, "x") else int(arg0)
            fw = self._frozen_width()
            if 0 <= x < fw:
                x_by = self._frozen_x_by_col()
                for c in self._frozen_cols:
                    if x_by[c] <= x < x_by[c] + self.sectionSize(c):
                        return c
        return super().logicalIndexAt(*args)

    def set_zoom(self, z: float) -> None:
        """视角内缩放: 表头两行高度 + 类别名/列名字号按 ``z`` 倍率(1.0=原始)。"""
        z = float(z or 1.0)
        if abs(z - self._zoom) > 1e-6:
            self._zoom = z
            self.updateGeometry()
            self.viewport().update()

    def _zoomed_pt(self, pt: int) -> int:
        return max(6, round(pt * self._zoom))

    def sizeHint(self) -> QSize:
        s = super().sizeHint()
        # 2 rows total + a tiny pad so descenders aren't clipped(按缩放倍率放大)。
        return QSize(s.width(), round(HEADER_ROW_HEIGHT * 2 * self._zoom) + 4)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        """★整张表头一次性绘制(替代逐 section 的 paintSection)。

        旧 paintSection 逐列绘制: group band 由该组最左列把「类别名」画在跨列合并矩形里, 但右侧
        各列随后 ``fillRect`` 自己的 band 格 → 把那条居中的类别名盖掉。窄类别(成本科目 2 列)的字
        恰好落在最左列还能survive, 宽类别(预算/动态成本/付款信息… 多列)的居中字落在被覆盖区 →
        顶部 band 渲染成空白。owner 2026-06-12 反馈「合并表头空白」且「其它视角都有此问题」, 已用
        真实渲染 PNG 确认根因。改为单次整体绘制: 每个合并跨度只填一次底、画一次边框、写一次类别名+
        折叠图标, 之后无任何覆盖 → 类别名必显; 合并格内无内部竖线, 干净如 mockup。"""
        cols = self._columns
        if not cols:
            super().paintEvent(event)
            return
        painter = QPainter(self.viewport())
        n = len(cols)
        h = self.height()
        row_h = h // 2
        base_font = self.font()
        painter.fillRect(self.viewport().rect(), QColor("#F4F6F9"))

        dirty = event.rect().adjusted(-2, -2, 2, 2)

        # ---- 第二行(leaf 列名): 逐列独立, 无合并 → 不存在覆盖问题。
        painter.setFont(_bold_font(base_font, self._zoomed_pt(9)))
        for idx in range(n):
            col = cols[idx]
            x = self.sectionViewportPosition(idx)
            w = self.sectionSize(idx)
            if w <= 0:
                continue
            leaf_rect = QRect(x, row_h, w, h - row_h)
            if not dirty.intersects(leaf_rect):
                continue
            marked = col.key in self._marked_keys
            painter.fillRect(leaf_rect, QColor("#FFF2CC") if marked else QColor("#F4F6F9"))
            painter.setPen(QColor("#7A4F00") if marked else QColor("#475467"))
            # item4: 该列是已折叠类别的「代表列」时, 第二行列名改显「合计」(横向折叠收成合计列)。
            self._draw_label(
                painter,
                leaf_rect.adjusted(4, 0, -4, 0),
                self._leaf_label_for(col),
                translation_key=self._leaf_translation_key_for(col),
            )
            painter.setPen(QPen(QColor("#D6A300"), 2) if marked else QPen(QColor("#E6E8EE")))
            painter.drawRect(leaf_rect.adjusted(0, 0, -1, -1))

        # ---- 第一行(group band): 按 top-group 合并跨度, 每段只画一次类别名 + 折叠图标。
        painter.setFont(_bold_font(base_font, self._zoomed_pt(11)))  # R5: 类别名加大加粗(Excel 式)
        frozen_group_ids = {
            self._top_group_id(column)
            for column in self._frozen_cols
            if 0 <= column < n
        }
        idx = 0
        while idx < n:
            gid = self._top_group_id(idx)
            end = idx
            while end + 1 < n and self._top_group_id(end + 1) == gid:
                end += 1
            x = self.sectionViewportPosition(idx)
            w = sum(self.sectionSize(j) for j in range(idx, end + 1))
            run_rect = QRect(x, 0, w, row_h)
            top = _resolve_group(gid)
            top_bg = QColor(top.bg) if top and getattr(top, "bg", "") else QColor("#DCE7F7")
            top_fg = QColor(top.fg) if top and getattr(top, "fg", "") else QColor("#1A3A6C")
            painter.fillRect(run_rect, top_bg)
            painter.setPen(QPen(QColor("#B0BEC5")))
            painter.drawRect(run_rect.adjusted(0, 0, -1, -1))
            # A group that touches the frozen strip is presented by the fixed
            # repaint below.  Painting its label/icon here as well makes a
            # group crossing the split look like two separate groups.
            if top and gid not in frozen_group_ids:
                painter.setPen(top_fg)
                icon_rect = self._group_icon_rect(run_rect)
                label_rect = run_rect.adjusted(icon_rect.width() + 6, 0, -4, 0)
                self._draw_label(
                    painter,
                    label_rect,
                    top.label,
                    translation_key=f"grid.group.{top.group_id}",
                )
                self._draw_group_toggle_icon(
                    painter, icon_rect, gid in self._collapsed_groups, top_fg
                )
            idx = end + 1
        self._paint_frozen_region(painter)
        painter.end()

    def _paint_frozen_region(self, painter: QPainter) -> None:
        """把冻结列表头在固定最左 x 原地重画(单控件冻结): 盖住横滚后滚走的表头, 与主体冻结列对齐。"""
        cols = self._frozen_cols
        if not cols:
            return
        h = self.height()
        row_h = h // 2
        base_font = self.font()
        x_by = self._frozen_x_by_col()
        frozen_w = self._frozen_width()
        if frozen_w <= 0:
            return
        painter.fillRect(QRect(0, 0, frozen_w, h), QColor("#F4F6F9"))
        # 第二行(leaf 列名)。
        painter.setFont(_bold_font(base_font, self._zoomed_pt(9)))
        for c in cols:
            if not (0 <= c < len(self._columns)):
                continue
            w = self.sectionSize(c)
            if w <= 0:
                continue
            col = self._columns[c]
            leaf_rect = QRect(x_by[c], row_h, w, h - row_h)
            marked = col.key in self._marked_keys
            painter.fillRect(leaf_rect, QColor("#FFF2CC") if marked else QColor("#F4F6F9"))
            painter.setPen(QColor("#7A4F00") if marked else QColor("#475467"))
            self._draw_label(
                painter,
                leaf_rect.adjusted(4, 0, -4, 0),
                self._leaf_label_for(col),
                translation_key=self._leaf_translation_key_for(col),
            )
            painter.setPen(QPen(QColor("#D6A300"), 2) if marked else QPen(QColor("#E6E8EE")))
            painter.drawRect(leaf_rect.adjusted(0, 0, -1, -1))
        # 第一行(group band): 冻结列内按 top-group 合并, 每段画一次。
        # ★表头顺序错乱根治(owner 2026-06-22): 合并段**只按 top-group**, 不要求逻辑列号连续。
        #   冻结带里相邻两列在视觉上就是挨着的(中间被隐藏的列——列级别/折叠——已被压掉, 与主体逐格
        #   重画一致), 故同组冻结列即便逻辑号有缺口(如 动态成本 取到 9,10,11,13 而 12 被列级别隐藏)
        #   也应连成**一条**band。旧代码加了 `cols[j+1]==cols[j]+1` 连续性判据 → 缺口处把一个组的
        #   band 劈成两条相邻同名 band(owner 报「冻结列表头顺序又错乱」)。冻结列恒为升序、各组在
        #   COST_CODE_LAYOUT 里成块, 故"列表里相邻 + 同组"即可安全合并, 无交错风险。
        painter.setFont(_bold_font(base_font, self._zoomed_pt(11)))
        i = 0
        while i < len(cols):
            c0 = cols[i]
            if not (0 <= c0 < len(self._columns)):
                i += 1
                continue
            gid = self._top_group_id(c0)
            j = i
            while (
                j + 1 < len(cols)
                and 0 <= cols[j + 1] < len(self._columns)
                and self._top_group_id(cols[j + 1]) == gid
            ):
                j += 1
            x0 = x_by[c0]
            w = sum(self.sectionSize(cols[k]) for k in range(i, j + 1))
            run_rect = QRect(x0, 0, w, row_h)
            top = _resolve_group(gid)
            top_bg = QColor(top.bg) if top and getattr(top, "bg", "") else QColor("#DCE7F7")
            top_fg = QColor(top.fg) if top and getattr(top, "fg", "") else QColor("#1A3A6C")
            painter.fillRect(run_rect, top_bg)
            painter.setPen(QPen(QColor("#B0BEC5")))
            painter.drawRect(run_rect.adjusted(0, 0, -1, -1))
            if top:
                painter.setPen(top_fg)
                icon_rect = self._group_icon_rect(run_rect)
                label_rect = run_rect.adjusted(icon_rect.width() + 6, 0, -4, 0)
                self._draw_label(
                    painter,
                    label_rect,
                    top.label,
                    translation_key=f"grid.group.{top.group_id}",
                )
                self._draw_group_toggle_icon(
                    painter, icon_rect, gid in self._collapsed_groups, top_fg
                )
            i = j + 1
        painter.fillRect(QRect(frozen_w - 1, 0, 2, h), QColor(FROZEN_DIVIDER_COLOR))

    def _section_viewport_x(self, section: int) -> int:
        """该 section 在 viewport 中的左 x: 冻结列用固定 x(不随横滚), 其余用 sectionViewportPosition。"""
        if section in self._frozen_cols:
            return self._frozen_x_by_col().get(section, self.sectionViewportPosition(section))
        return self.sectionViewportPosition(section)

    def _leaf_label_for(self, col: GridColumn) -> str:
        """item4: 折叠态下该组「代表列」的第二行列名改显「合计」, 其余原样。"""
        return collapsed_total_label(col.group_id, col.key, self._collapsed_groups, col.label)

    def _leaf_translation_key_for(self, col: GridColumn) -> str:
        if self._leaf_label_for(col) != col.label:
            return "grid.column.collapsed_total"
        if col.key == "split_amount" and col.label == "流程拆分金额":
            return "grid.column.supplier_split_amount"
        return f"grid.column.{col.key}"

    def _leaf_label_for_language(self, col: GridColumn, language: str) -> str:
        from costflow.services.i18n import t_for_language

        raw = self._leaf_label_for(col)
        return t_for_language(self._leaf_translation_key_for(col), language, raw)

    def _draw_label(
        self,
        painter: QPainter,
        rect: QRect,
        text: str,
        *,
        translation_key: str | None = None,
    ) -> None:
        """Draw text centred; wrap or elide as needed so long Chinese labels
        like "主合同/变更合同金额" don't get cut off mid-character.

        Fourteen-view column/group headers resolve stable translation keys.
        Text without a key is treated as business data and remains unchanged."""
        if not text:
            return
        try:
            from costflow.services.i18n import current_language, t_for_language

            language = current_language()
            if translation_key:
                text = t_for_language(translation_key, language, text)
        except Exception:  # noqa: BLE001 — 翻译失败按原文画, 不影响渲染
            pass
        fm = painter.fontMetrics()
        if fm.horizontalAdvance(text) <= rect.width():
            painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)
            return
        # Try wrap if the row is tall enough for two lines.
        flags = int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap)
        bounding = painter.boundingRect(rect, flags, text)
        if bounding.height() <= rect.height():
            painter.drawText(rect, flags, text)
            return
        # Last resort: elide.
        elided = fm.elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), elided)

    # ---- group collapse/expand icon ---------------------------------------
    def _group_icon_rect(self, run_rect: QRect) -> QRect:
        """返回 group band 内 +/- 图标所占矩形（紧贴左侧）。"""
        size = self.GROUP_ICON_SIZE
        x = run_rect.x() + 4
        y = run_rect.y() + (run_rect.height() - size) // 2
        return QRect(x, y, size, size)

    def _draw_group_toggle_icon(
        self, painter: QPainter, rect: QRect, collapsed: bool, fg: QColor
    ) -> None:
        painter.save()
        pen = QPen(fg, 1.5)
        painter.setPen(pen)
        painter.setBrush(QBrush(QColor("#FFFFFF")))
        painter.drawRect(rect.adjusted(0, 0, -1, -1))
        cx = rect.center().x()
        cy = rect.center().y()
        pad = 3
        painter.drawLine(rect.x() + pad, cy, rect.right() - pad, cy)
        if collapsed:
            painter.drawLine(cx, rect.y() + pad, cx, rect.bottom() - pad)
        painter.restore()

    def mousePressEvent(self, event):  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.pos()
            section = self.logicalIndexAt(pos)
            if 0 <= section < len(self._columns):
                col = self._columns[section]
                group = _resolve_group(col.group_id)
                top = group
                if group and group.parent_group:
                    top = _resolve_group(group.parent_group) or group
                if top is not None and pos.y() < self.height() // 2:
                    section_x = self._section_viewport_x(section)
                    section_w = self.sectionSize(section)
                    section_rect = QRect(section_x, 0, section_w, self.height())
                    top_rect = QRect(section_rect.x(), 0, section_rect.width(), self.height() // 2)
                    if self._is_left_edge_of_group(section, top.group_id):
                        run_rect = self._merged_rect_for_group(section, top.group_id, top_rect)
                        icon_rect = self._group_icon_rect(run_rect)
                        if icon_rect.contains(pos):
                            self.groupToggleRequested.emit(top.group_id)
                            return
        super().mousePressEvent(event)

    # ---- tooltip support --------------------------------------------------
    def viewportEvent(self, event):  # type: ignore[override]
        if event.type() == QEvent.Type.ToolTip:
            pos = event.pos()
            section = self.logicalIndexAt(pos)
            if 0 <= section < len(self._columns):
                from costflow.services.i18n import current_language, t_for_language

                col = self._columns[section]
                group = _resolve_group(col.group_id)
                top = group
                if group and group.parent_group:
                    top = _resolve_group(group.parent_group) or group
                parts = []
                if top:
                    parts.append(
                        t_for_language(
                            f"grid.group.{top.group_id}", current_language(), top.label
                        )
                    )
                if group and group.parent_group:
                    parts.append(
                        t_for_language(
                            f"grid.group.{group.group_id}", current_language(), group.label
                        )
                    )
                parts.append(self._leaf_label_for_language(col, current_language()))
                if col.key in self._marked_keys:
                    parts.append(t_for_language("grid.header.filtered_sorted", current_language()))
                QToolTip.showText(event.globalPos(), " / ".join(p for p in parts if p))
                return True
        return super().viewportEvent(event)

    # ---- helpers -----------------------------------------------------------
    def _is_left_edge_of_group(self, logical_index: int, group_id: str) -> bool:
        if logical_index == 0:
            return self._columns[0].group_id == group_id or self._top_group_id(0) == group_id
        prev_col = self._columns[logical_index - 1]
        curr_col = self._columns[logical_index]
        return (
            self._top_group_id(logical_index) == group_id
            and self._top_group_id(logical_index - 1) != group_id
        ) or (curr_col.group_id == group_id and prev_col.group_id != group_id)

    def _is_inside_group_run(self, logical_index: int, group_id: str) -> bool:
        return (
            self._top_group_id(logical_index) == group_id
            or self._columns[logical_index].group_id == group_id
        )

    def _top_group_id(self, logical_index: int) -> str:
        c = self._columns[logical_index]
        g = _resolve_group(c.group_id)
        if g and g.parent_group:
            return g.parent_group
        return c.group_id

    def _merged_rect_for_group(self, logical_index: int, group_id: str, base_rect: QRect) -> QRect:
        # Walk left and right to find contiguous columns whose top-group == group_id (or themselves)
        i_left = logical_index
        while i_left > 0:
            if not self._belongs(i_left - 1, group_id):
                break
            i_left -= 1
        i_right = logical_index
        while i_right + 1 < len(self._columns):
            if not self._belongs(i_right + 1, group_id):
                break
            i_right += 1
        x = self._section_viewport_x(i_left)
        w = sum(self.sectionSize(j) for j in range(i_left, i_right + 1))
        return QRect(x, base_rect.y(), w, base_rect.height())

    def _belongs(self, logical_index: int, group_id: str) -> bool:
        c = self._columns[logical_index]
        if c.group_id == group_id:
            return True
        g = _resolve_group(c.group_id)
        if g and g.parent_group == group_id:
            return True
        return False


def _bold_font(base: QFont, point_size: int) -> QFont:
    f = QFont(base)
    f.setBold(True)
    f.setPointSize(point_size)
    return f


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GridChoice:
    """One translated dropdown label bound to a language-neutral edit value."""

    label: str
    semantic_value: str


def _cloud_dropdown_contract(
    row: GridRow,
    field_key: str,
) -> tuple[list[GridChoice], str, str] | None:
    raw_cells = getattr(row, "raw_cells", None) or {}
    sources = raw_cells.get("__cloud_dropdown_sources")
    source_key = source_key_for_field(field_key)
    if not source_key:
        return None
    cloud_authoritative = raw_cells.get("__cloud_authoritative") is True
    if not isinstance(sources, dict) or field_key not in sources:
        if not cloud_authoritative:
            return None
        source = None
    else:
        source = sources.get(field_key)
    parsed = parse_candidate_source({source_key: source}, source_key)
    choices = [
        GridChoice(option.label, option.value)
        for option in parsed.options
    ]
    message = _ui_t(parsed.message_key) if parsed.message_key else ""
    return choices, parsed.state, message


class GridModel(QAbstractTableModel):
    BG_ROLE = Qt.ItemDataRole.BackgroundRole
    FG_ROLE = Qt.ItemDataRole.ForegroundRole
    FONT_ROLE = Qt.ItemDataRole.FontRole
    ALIGN_ROLE = Qt.ItemDataRole.TextAlignmentRole
    TOOL_ROLE = Qt.ItemDataRole.ToolTipRole
    SEMANTIC_EDIT_ROLE = int(Qt.ItemDataRole.UserRole) + 1
    # Exact notification for edit eligibility only, never display content.
    EDIT_ELIGIBILITY_ROLE = int(Qt.ItemDataRole.UserRole) + 2
    # QAbstractTableModel's fixed valid-item flags, including its leaf marker.
    # These are immutable enum combinations, not cached edit permissions.
    _BASE_ITEM_FLAGS = (Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
                        | Qt.ItemFlag.ItemNeverHasChildren)
    _EDITABLE_ITEM_FLAGS = _BASE_ITEM_FLAGS | Qt.ItemFlag.ItemIsEditable
    _CHECKABLE_ITEM_FLAGS = _BASE_ITEM_FLAGS | Qt.ItemFlag.ItemIsUserCheckable

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: List[GridRow] = []
        self._flat_row_positions: dict[str, int] | None = {}
        self._cols: List[GridColumn] = list(COLUMNS)
        self._mode: ViewMode = ViewMode.COST_SUMMARY  # placeholder; set_view_mode 启动即覆盖
        self._hidden_keys: Set[str] = set()
        self._retry_rows: Set[str] = set()  # yellow highlight (item 16)
        # WPS 式撤销/重做定位: 撤销或重做到某步后高亮被改的那一格(瞬时, ~1.8s 后清)。
        # (row_id, col_key) or None; data() 的 BG_ROLE 命中即上 HIGHLIGHT_JUMP 亮琥珀。
        self._highlight_cell: Optional[Tuple[str, str]] = None
        # 多项目矩阵模式开关:为真时 columns() 来自外部注入而非 visible_columns()。
        self._matrix_mode: bool = False
        # ② 管理员放开数据列编辑：为真时 ADMIN_EDITABLE_KEYS 里的数据列在真实数据行
        # （record_id>=0、非分组行）上也可编辑。计算/派生/合成列不在白名单内，保持只读。
        self._admin_edit_all: bool = False
        self._business_read_only: bool = False
        self._pending_editable_cells: set[tuple[str, str]] = set()
        self._pending_leaf_edit_busy = False
        self._pending_retry_cells: set[tuple[str, str]] = set()
        self._pending_blocked_cells: set[tuple[str, str]] = set()
        # 大改造III B1b: Excel 式行折叠(按科目层级)。_levels/_groups 由 _recompute_outline 据
        # 各行 cost_code_level 维护; OutlineHeader 经 getattr 读 _groups/_collapsed/_summary_row。
        # 无任何层级行时 _groups 为空 → 不折叠, 纵向表头退化为纯行号(对旧视图零影响)。
        self._levels: list = []
        self._groups: dict = {}
        self._collapsed: set = set()
        # Presentation state must survive the fail-closed loading publication
        # (non-empty -> empty -> non-empty). Row indexes cannot survive a
        # model reset, so remember collapsed groups by stable row identity and
        # keep the sets separate for each view mode.
        self._collapsed_row_ids_by_mode: dict[str, set[str]] = {}
        # ``default_collapsed`` is only the initial state.  Remembering just
        # the collapsed IDs loses the equally important user action of
        # explicitly expanding one of those groups: the next local repaint
        # would otherwise apply the default again and make the row appear to
        # spring closed by itself.
        self._expanded_row_ids_by_mode: dict[str, set[str]] = {}
        self._summary_row: int = -1  # 主网格合计走 footer 浮层, 无单一汇总体行
        self.download_selection = DownloadSelection()

    def _sync_download_column(self) -> None:
        self._cols = [column for column in self._cols if column.key != DOWNLOAD_CHECK_KEY]
        if self.download_selection.enabled and self._mode in {ViewMode.FLOW, ViewMode.COST_CODE}:
            self._cols.append(GridColumn(
                DOWNLOAD_CHECK_KEY, _ui_t("download.selection.column"), "download_band",
                width=100, align="center", visible_modes={ViewMode.FLOW, ViewMode.COST_CODE},
            ))

    def set_admin_edit_all(self, enabled: bool) -> None:
        self._admin_edit_all = bool(enabled)

    def set_business_read_only(self, enabled: bool) -> None:
        """Fence business edits without changing row metadata or local selection."""
        enabled = bool(enabled)
        if enabled == self._business_read_only:
            return
        self._business_read_only = enabled
        if self._rows and self._cols:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, len(self._cols) - 1), [self.EDIT_ELIGIBILITY_ROLE])

    def set_pending_editable_cells(self, cells, *, leaf_busy=False, retry_cells=(), blocked_cells=()) -> None:
        """Apply the controller's exact ACK-bound exceptions to the busy fence."""
        cells = set(cells)
        retry_cells = set(retry_cells)
        blocked_cells = set(blocked_cells)
        if (cells == self._pending_editable_cells and bool(leaf_busy) == self._pending_leaf_edit_busy
                and retry_cells == self._pending_retry_cells
                and blocked_cells == getattr(self, "_pending_blocked_cells", set())):
            return
        self._pending_editable_cells = cells
        self._pending_leaf_edit_busy = bool(leaf_busy)
        self._pending_retry_cells = retry_cells
        self._pending_blocked_cells = blocked_cells
        if self._rows and self._cols:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, len(self._cols) - 1), [self.EDIT_ELIGIBILITY_ROLE])

    def _cell_editable(self, col: GridColumn, row: GridRow) -> bool:
        if (row.row_id, col.key) in getattr(self, "_pending_blocked_cells", ()):
            return False
        if (self._pending_leaf_edit_busy and col.key in {"recognized_cost_code", "remark"}
                and (row.row_id, col.key) not in self._pending_editable_cells):
            return False
        if self._business_read_only and (row.row_id, col.key) not in self._pending_editable_cells:
            return False
        # 条7: 内嵌固定合计行(row_id="__totals__")整行只读, 即便所在视图某列可编辑也不让改。
        if str(getattr(row, "row_id", "")) == "__totals__":
            return False
        # 两层: 识别项目名称在 无需拆分行/流程行/拆分科目行(叶子各带识别) 均可编辑;
        # 成本码在 无需拆分行/拆分科目行 编辑, 流程行(L1)是聚合、只读。
        _lvl = getattr(row, "level", None)
        if col.key in ("sw_cost_code", "recognized_cost_code", "attributed_contract") and _lvl == 1:
            return False
        # 强制只读列胜过列级 editable；流程/拆分明细的待发生属于汇总事实，
        # 不能成为独立编辑目标。L1/L2/L3 科目头由 editable_override 放行。
        if col.key in getattr(row, "readonly_override", ()):
            return False
        if col.editable or col.key in row.editable_override:
            return True
        if (
            self._admin_edit_all
            and col.key in ADMIN_EDITABLE_KEYS
            and getattr(row, "record_id", -1) >= 0
            and not getattr(row, "is_group", False)
        ):
            return True
        return False

    # ---- row + column updates --------------------------------------------
    def set_view_mode(self, mode: ViewMode, hidden_keys: Optional[Set[str]] = None) -> None:
        self.beginResetModel()
        self._mode = mode
        self._hidden_keys = set(hidden_keys or ())
        self._cols = visible_columns(mode, self._hidden_keys)
        self._matrix_mode = False
        self._sync_download_column()
        self.endResetModel()

    def set_hidden(self, hidden_keys: Set[str]) -> None:
        if self._matrix_mode:
            # 矩阵模式下不允许通过 hidden_keys 控制列;调用方应改走
            # set_runtime_columns() 重新生成。
            return
        self.set_view_mode(self._mode, hidden_keys)

    def set_runtime_columns(self, cols: Sequence[GridColumn]) -> None:
        """注入运行时列(矩阵模式)。Grid.set_matrix_columns() 会调用。"""
        self.beginResetModel()
        self._cols = list(cols)
        self._matrix_mode = True
        self._sync_download_column()
        self.endResetModel()

    def matrix_mode(self) -> bool:
        return self._matrix_mode

    def set_state(
        self,
        *,
        rows: Sequence[GridRow],
        mode: Optional[ViewMode] = None,
        hidden_keys: Optional[Set[str]] = None,
        runtime_columns: Optional[Sequence[GridColumn]] = None,
        authoritative_columns: Sequence[GridColumn] | None = None,
    ) -> None:
        """Apply columns and rows in one reset to avoid Qt relayout storms."""
        self._remember_collapsed_row_ids()
        target_mode = mode if mode is not None else self._mode
        preserve_collapsed = self._saved_collapsed_row_ids(target_mode)
        preserve_expanded = self._saved_expanded_row_ids(target_mode)
        self.beginResetModel()
        if runtime_columns is not None:
            self._cols = list(runtime_columns)
            self._matrix_mode = True
        elif mode is not None:
            self._mode = mode
            self._hidden_keys = set(hidden_keys or ())
            self._cols = (list(authoritative_columns) if authoritative_columns is not None
                          else visible_columns(mode, self._hidden_keys))
            self._matrix_mode = False
        self._rows = rows if isinstance(rows, FlowGroupedRows) else list(rows)
        self._reindex_flat_rows()
        self._recompute_outline(
            preserve_collapsed_row_ids=preserve_collapsed,
            preserve_expanded_row_ids=preserve_expanded,
        )
        self._sync_download_column()
        self.endResetModel()
        self._remember_collapsed_row_ids()

    def set_rows(self, rows: Sequence[GridRow]) -> None:
        self._remember_collapsed_row_ids()
        preserve_collapsed = self._saved_collapsed_row_ids()
        preserve_expanded = self._saved_expanded_row_ids()
        self.beginResetModel()
        self._rows = rows if isinstance(rows, FlowGroupedRows) else list(rows)
        self._reindex_flat_rows()
        self._recompute_outline(
            preserve_collapsed_row_ids=preserve_collapsed,
            preserve_expanded_row_ids=preserve_expanded,
        )
        self._sync_download_column()
        self.endResetModel()
        self._remember_collapsed_row_ids()

    def replace_flat_rows(self, rows: Sequence[GridRow]) -> None:
        """Replace an equal-shape flat snapshot without invalidating model indexes.

        The caller must prove that the schema and row count are unchanged and
        that neither snapshot carries spans or outline state. Existing model
        indexes then remain valid while the view remaps its current row by
        identity; a complete reset would only cause a synchronous QTableView
        layout/repaint storm.
        """
        self._rows = list(rows)
        self._reindex_flat_rows()
        self._levels = [0] * len(self._rows)
        self._groups = {}
        self._collapsed = set()
        self._summary_row = -1

    def _reindex_flat_rows(self) -> None:
        """Build identity lookup during structural publication, not each edit."""
        positions = (self._rows.identity_positions() if isinstance(self._rows, FlowGroupedRows)
                     else {row.row_id: index for index, row in enumerate(self._rows)})
        # Legacy views may carry repeated synthetic identities. Retain their
        # loading behavior, but never admit an ambiguous identity delta.
        self._flat_row_positions = positions if len(positions) == len(self._rows) else None

    def append_flat_rows(self, rows: Sequence[GridRow]) -> None:
        """Append verified flat rows without resetting already published indexes."""
        incoming = list(rows)
        if not incoming:
            return
        if isinstance(self._rows, FlowGroupedRows):
            self._rows = list(self._rows)
        first = len(self._rows)
        self.beginInsertRows(QModelIndex(), first, first + len(incoming) - 1)
        self._rows.extend(incoming)
        if self._flat_row_positions is not None:
            for offset, row in enumerate(incoming, first):
                if row.row_id in self._flat_row_positions:
                    self._flat_row_positions = None
                    break
                self._flat_row_positions[row.row_id] = offset
        self._levels.extend([0] * len(incoming))
        self.endInsertRows()

    def replace_flat_rows_by_id(self, rows: Sequence[GridRow]) -> None:
        """Replace verified flat rows by stable identity and repaint only those rows."""

        incoming = list(rows)
        if not incoming:
            return
        positions = self._flat_row_positions
        if positions is None or len(positions) != len(self._rows):
            raise ValueError("authoritative grid row identity is duplicated")
        changed_indexes: list[int] = []
        seen: set[str] = set()
        for row in incoming:
            if (not isinstance(row, GridRow) or not row.row_id or row.row_id in seen
                    or row.row_id not in positions):
                raise ValueError("authoritative grid delta row identity is invalid")
            seen.add(row.row_id)
            index = positions[row.row_id]
            if self._rows[index].row_id != row.row_id:
                raise ValueError("authoritative grid delta identity changed outside publication")
            changed_indexes.append(index)
        # No model state or Qt signal changes until every input is admitted.
        if isinstance(self._rows, FlowGroupedRows):
            self._rows = list(self._rows)
        for index, row in zip(changed_indexes, incoming, strict=True):
            self._rows[index] = row
        if not self._cols:
            return
        last_column = len(self._cols) - 1
        for index in changed_indexes:
            self.dataChanged.emit(
                self.index(index, 0),
                self.index(index, last_column),
                [],
            )

    def reconcile_authoritative_rows(self, rows: Sequence[GridRow]) -> None:
        """Reconcile a verified ordered row set without resetting stable indexes.

        The caller supplies the final display order, including outline headers.
        This does not compute financial values or invent grouping authority.
        """
        incoming = list(rows)
        if any(not isinstance(row, GridRow) for row in incoming):
            raise ValueError("authoritative grid reconciliation requires grid rows")
        # Validate outline input before publishing any Qt structural signal.
        for row in incoming:
            int(row.cost_code_level or 0)
        old_ids = [row.row_id for row in self._rows]
        new_ids = [row.row_id for row in incoming]
        if (any(not isinstance(identity, str) or not identity for identity in (*old_ids, *new_ids))
                or len(set(old_ids)) != len(old_ids) or len(set(new_ids)) != len(new_ids)):
            raise ValueError("authoritative grid reconciliation requires unique row identities")
        self._remember_collapsed_row_ids()
        collapsed, expanded = self._saved_collapsed_row_ids(), self._saved_expanded_row_ids()

        def outline():
            self._recompute_outline(preserve_collapsed_row_ids=collapsed, preserve_expanded_row_ids=expanded)

        if isinstance(self._rows, FlowGroupedRows):
            self._rows = list(self._rows)
        self._flat_row_positions = None
        wanted = set(new_ids)
        for index in range(len(self._rows) - 1, -1, -1):
            if self._rows[index].row_id not in wanted:
                self.beginRemoveRows(QModelIndex(), index, index)
                self._rows.pop(index)
                outline()
                self.endRemoveRows()
        current_ids = [row.row_id for row in self._rows]
        present = set(current_ids)
        target_positions = {identity: position for position, identity in enumerate(new_ids)}
        for index, row in enumerate(incoming):
            if row.row_id not in present:
                self.beginInsertRows(QModelIndex(), index, index)
                self._rows.insert(index, row)
                current_ids.insert(index, row.row_id)
                present.add(row.row_id)
                outline()
                self.endInsertRows()
                continue
            if current_ids[index] != row.row_id:
                destination = target_positions[current_ids[index]]
                if (index < destination < len(current_ids)
                        and current_ids[index + 1:destination + 1] == new_ids[index:destination]):
                    # A leaf moving down should move once, not move every
                    # intervening header/leaf upward in separate Qt operations.
                    self.beginMoveRows(QModelIndex(), index, index, QModelIndex(), destination + 1)
                    self._rows.insert(destination, self._rows.pop(index))
                    current_ids.insert(destination, current_ids.pop(index))
                    outline()
                    self.endMoveRows()
            position = current_ids.index(row.row_id, index)
            if position != index:
                self.beginMoveRows(QModelIndex(), position, position, QModelIndex(), index)
                self._rows.insert(index, self._rows.pop(position))
                current_ids.insert(index, current_ids.pop(position))
                outline()
                self.endMoveRows()
            if self._rows[index] != row:
                outline_changed = (self._rows[index].cost_code_level != row.cost_code_level
                                   or self._rows[index].default_collapsed != row.default_collapsed)
                self._rows[index] = row
                if outline_changed:
                    outline()
                if self._cols:
                    self.dataChanged.emit(self.index(index, 0), self.index(index, len(self._cols) - 1), [])
        self._flat_row_positions = target_positions
        self._remember_collapsed_row_ids()

    def _collapsed_row_ids(self) -> set[str]:
        return {
            str(self._rows[index].row_id)
            for index in self._collapsed
            if 0 <= index < len(self._rows) and str(self._rows[index].row_id or "")
        }

    @staticmethod
    def _outline_mode_key(mode: ViewMode) -> str:
        return str(getattr(mode, "value", mode))

    def _saved_collapsed_row_ids(self, mode: ViewMode | None = None) -> set[str]:
        key = self._outline_mode_key(mode if mode is not None else self._mode)
        return set(self._collapsed_row_ids_by_mode.get(key, set()))

    def _saved_expanded_row_ids(self, mode: ViewMode | None = None) -> set[str]:
        key = self._outline_mode_key(mode if mode is not None else self._mode)
        return set(self._expanded_row_ids_by_mode.get(key, set()))

    def _remember_collapsed_row_ids(self) -> None:
        # An empty publication is a transient loading/error surface, not a
        # user request to expand every row. Do not overwrite the saved set
        # until a real row collection is present again.
        if not self._rows:
            return
        key = self._outline_mode_key(self._mode)
        present_group_ids = {
            str(self._rows[index].row_id)
            for index in self._groups
            if 0 <= index < len(self._rows) and str(self._rows[index].row_id or "")
        }
        # A local presentation can temporarily remove every synthetic outline
        # header (for example, disabling FLOW grouping). That is not an expand
        # command. Keep absent group identities, while replacing the state of
        # groups that are actually present so a deliberate user expansion is
        # still remembered.
        if not present_group_ids:
            return
        remembered = set(self._collapsed_row_ids_by_mode.get(key, set()))
        remembered.difference_update(present_group_ids)
        current_collapsed = self._collapsed_row_ids()
        remembered.update(current_collapsed)
        self._collapsed_row_ids_by_mode[key] = remembered
        expanded = set(self._expanded_row_ids_by_mode.get(key, set()))
        expanded.difference_update(present_group_ids)
        expanded.update(present_group_ids - current_collapsed)
        expanded.difference_update(remembered)
        self._expanded_row_ids_by_mode[key] = expanded

    def _recompute_outline(
        self,
        *,
        preserve_collapsed_row_ids: set[str] | None = None,
        preserve_expanded_row_ids: set[str] | None = None,
    ) -> None:
        """据各行 ``cost_code_level`` 重算折叠层级/分组(大改造III B1b)。
        无任何层级行 → 空分组(不折叠), 纵向表头退化为纯行号, 对旧视图零影响。
        行集变化时按稳定 row_id 保留用户折叠态。"""
        self._levels = (self._rows.outline_levels() if isinstance(self._rows, FlowGroupedRows)
                        else [int(getattr(r, "cost_code_level", 0) or 0) for r in self._rows])
        self._groups = compute_outline_groups(self._levels) if any(self._levels) else {}
        # Step B: 标了 default_collapsed 的开关行默认收起(如预算明细子节); 其余默认展开。
        # 不设该标记的行集合 → 空集(与旧行为完全一致, 零回归)。
        expanded = set(preserve_expanded_row_ids or ())
        self._collapsed = {
            tr
            for tr in self._groups
            if 0 <= tr < len(self._rows)
            and getattr(self._rows[tr], "default_collapsed", False)
            and str(self._rows[tr].row_id or "") not in expanded
        }
        preserved = set(preserve_collapsed_row_ids or ())
        if preserved:
            self._collapsed.update(
                index
                for index in self._groups
                if str(self._rows[index].row_id or "") in preserved
            )

    def toggle_group(self, row: int) -> bool:
        """切换某折叠开关行的折叠态; 返回切换后是否折叠。非开关行返回 False 不动。"""
        if row not in self._groups:
            return False
        if row in self._collapsed:
            self._collapsed.discard(row)
            collapsed = False
        else:
            self._collapsed.add(row)
            collapsed = True
        self._remember_collapsed_row_ids()
        self.headerDataChanged.emit(Qt.Orientation.Vertical, row, row)
        return collapsed

    def outline_groups(self) -> dict:
        """{开关行: (start, end)} 当前可折叠分组(供 Grid 控件做行隐藏)。"""
        return dict(self._groups)

    def row_snapshot(self):
        """Retain this row order across model resets without opening untouched grouped leaves."""
        return self._rows if isinstance(self._rows, FlowGroupedRows) else self.rows()

    def has_row_sequence(self, rows) -> bool:
        if rows is self._rows:
            return True
        return len(self._rows) == len(rows) and all(
            current is row for current, row in zip(self._rows, rows, strict=True)
        )

    def rows(self) -> List[GridRow]:
        return list(self._rows)

    def columns(self) -> List[GridColumn]:
        return list(self._cols)

    def patch_cells(self, updates: dict[str, dict[str, str]]) -> None:
        """Patch cells by stable row id and emit the smallest repaint signal.

        ``GridRow`` is a mutable dataclass and therefore deliberately
        unhashable; accepting row objects as dictionary keys made the former
        optimistic edit path fail before it could repaint anything.  Stable
        row ids also survive callers rebuilding their own row references.
        """
        if not self._rows or not self._cols:
            return
        ncol = len(self._cols) - 1
        row_index = {
            str(getattr(row, "row_id", "")): (index, row)
            for index, row in enumerate(self._rows)
        }
        for row_id, cells in (updates or {}).items():
            found = row_index.get(str(row_id))
            if found is None:
                continue
            ri, row = found
            row.cells.update(cells)
            self.dataChanged.emit(
                self.index(ri, 0),
                self.index(ri, ncol),
                [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole],
            )

    def mark_retry(self, row_ids: Set[str]) -> None:
        self._retry_rows = set(row_ids)
        if self._rows:
            self.dataChanged.emit(
                self.index(0, 0), self.index(len(self._rows) - 1, len(self._cols) - 1)
            )

    def set_highlight_cell(self, row_id: str, col_key: str) -> None:
        """WPS 式撤销/重做定位: 高亮被改的那一格(亮琥珀, 瞬时)。重画该行即可。"""
        self._highlight_cell = (str(row_id), str(col_key))
        self._emit_row_changed(str(row_id))

    def clear_highlight_cell(self, row_id: Optional[str] = None, col_key: Optional[str] = None) -> None:
        """清掉定位高亮。给了 (row_id,col_key) 只在仍是该格时清(防清掉后续新的高亮);
        不给参数则无条件清(视图重置/切换时兜底)。"""
        if self._highlight_cell is None:
            return
        if row_id is not None and self._highlight_cell != (str(row_id), str(col_key)):
            return
        prev_row = self._highlight_cell[0]
        self._highlight_cell = None
        self._emit_row_changed(prev_row)

    def _emit_row_changed(self, row_id: str) -> None:
        i = self.row_for_id(row_id)
        if i is not None and self._cols:
            self.dataChanged.emit(self.index(i, 0), self.index(i, len(self._cols) - 1))

    # ---- QAbstractTableModel API -----------------------------------------
    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._cols)

    def flags(self, index: QModelIndex):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        col = self._cols[index.column()]
        row = self._rows[index.row()]
        if col.key == DOWNLOAD_CHECK_KEY:
            return (self._CHECKABLE_ITEM_FLAGS if row.row_id in self.download_selection.visible
                    else self._BASE_ITEM_FLAGS)
        return (self._EDITABLE_ITEM_FLAGS if self._cell_editable(col, row)
                else self._BASE_ITEM_FLAGS)

    def headerData(self, section: int, orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal:
            if not 0 <= section < len(self._cols):
                return None
            if role == Qt.ItemDataRole.DisplayRole:
                from costflow.services.i18n import current_language, t_for_language

                col = self._cols[section]
                key = (
                    "grid.column.supplier_split_amount"
                    if col.key == "split_amount" and col.label == "流程拆分金额"
                    else f"grid.column.{col.key}"
                )
                return t_for_language(key, current_language(), col.label)
            return None
        if orientation == Qt.Orientation.Vertical:
            if not 0 <= section < len(self._rows):
                return None
            if role in (Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.DecorationRole):
                row = self._rows[section]
                comparison = row.raw_cells.get("ledger_comparison")
                if comparison and comparison.get("status") != "matched":
                    if role == Qt.ItemDataRole.DecorationRole:
                        return QColor("#d97706")
                    from costflow.services.financial_ledger import persisted_comparison_display
                    from costflow.services.i18n import current_language

                    return persisted_comparison_display(comparison, language=current_language())[1]
            if role == Qt.ItemDataRole.DisplayRole:
                return str(section + 1)
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        r = self._rows[index.row()]
        c = self._cols[index.column()]
        if c.key == "flow_ledger_comparison" and role == Qt.ItemDataRole.ToolTipRole:
            from costflow.services.financial_ledger import persisted_comparison_display
            from costflow.services.i18n import current_language

            return persisted_comparison_display(r.raw_cells.get("ledger_comparison"), language=current_language())[1]
        if c.key == DOWNLOAD_CHECK_KEY:
            if role == Qt.ItemDataRole.CheckStateRole and r.row_id in self.download_selection.visible:
                return (Qt.CheckState.Checked if r.row_id in self.download_selection.checked
                        else Qt.CheckState.Unchecked)
            return None
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            val = (
                r.semantic_edit_values.get(c.key, r.cells.get(c.key, ""))
                if role == Qt.ItemDataRole.EditRole
                else r.cells.get(c.key, "")
            )
            # 科目视角缩进树(Step B): Cost Code 列按层级缩进(L1 不缩进, L2/L3 递进)。只在显示态
            # (DisplayRole)加缩进——编辑/筛选/裸值(raw_cells)/导出都不受影响; 其它视角的行
            # cost_code_level=0, 不缩进。明细行(level 4)的 cc_code 由小计行 span 覆盖, 不在此缩。
            lvl = int(getattr(r, "cost_code_level", 0) or 0)
            if role == Qt.ItemDataRole.DisplayRole and c.key == "cc_code" and val and 1 < lvl <= 3:
                val = "　　" * (lvl - 1) + val
            return val
        if role == self.SEMANTIC_EDIT_ROLE:
            if c.key in r.semantic_edit_values:
                return r.semantic_edit_values[c.key]
            return r.raw_cells.get(c.key, r.cells.get(c.key, ""))
        if role == self.BG_ROLE:
            # WPS 式撤销/重做定位高亮: 命中那一格时最高优先级(盖过 retry / 行底色), 瞬时。
            if self._highlight_cell is not None and (r.row_id, c.key) == self._highlight_cell:
                return QBrush(QColor(HIGHLIGHT_JUMP))
            if r.row_id in self._retry_rows:
                return QBrush(QColor("#FFF59D"))
            bg = r.cell_backgrounds.get(c.key) or r.background
            if bg:
                return QBrush(QColor(bg))
        if role == self.FG_ROLE:
            fg = r.cell_fg.get(c.key)
            if fg:
                return QBrush(QColor(fg))
        if role == self.FONT_ROLE and c.key in r.cell_bold:
            f = QFont()
            f.setBold(True)
            return f
        if role == self.ALIGN_ROLE:
            if c.align == "right":
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if c.align == "center":
                return int(Qt.AlignmentFlag.AlignCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if role == self.TOOL_ROLE:
            # Phase 8.4 — explicit tooltip wins, but always fall back to the
            # raw cell text so long elided values are inspectable on hover.
            tip = r.tooltips.get(c.key)
            if tip:
                if isinstance(tip, dict):
                    message_key = str(tip.get("message_key") or "")
                    params = tip.get("params")
                    if message_key:
                        try:
                            render_params = {}
                            for name, value in (
                                dict(params).items() if isinstance(params, dict) else ()
                            ):
                                if name.endswith("_key"):
                                    render_params[name.removesuffix("_key")] = _ui_t(
                                        str(value)
                                    )
                                else:
                                    render_params[name] = value
                            rendered = _ui_t(message_key).format(**render_params)
                            if message_key == "grid.tooltip.split.flow_total_mismatch" and "difference" in render_params:
                                rendered += "\n" + _ui_t("grid.tooltip.split.preserved_difference").format(**render_params)
                            elif render_params.get("legacy_amount_origin"):
                                rendered += "\n" + _ui_t("grid.tooltip.split.legacy_amount_origin")
                            return rendered
                        except (KeyError, ValueError):
                            return _ui_t("grid.tooltip.unavailable")
                return tip
            text = r.cells.get(c.key, "")
            # Skip tooltips for trivially short values to avoid hover noise.
            return text if isinstance(text, str) and len(text) > 24 else ""
        return None

    def setData(self, index: QModelIndex, value, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if index.isValid() and role == Qt.ItemDataRole.CheckStateRole:
            row = self._rows[index.row()]
            if self._cols[index.column()].key != DOWNLOAD_CHECK_KEY:
                return False
            checked = value in (Qt.CheckState.Checked, Qt.CheckState.Checked.value)
            if not self.download_selection.toggle(row.row_id, checked):
                return False
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
            return True
        if not index.isValid() or role != Qt.ItemDataRole.EditRole:
            return False
        r = self._rows[index.row()]
        c = self._cols[index.column()]
        if not self._cell_editable(c, r):
            return False
        old_display = r.cells.get(c.key, "")
        if isinstance(value, GridChoice):
            old = str(
                r.semantic_edit_values.get(
                    c.key,
                    r.raw_cells.get(c.key, old_display),
                )
                or ""
            )
            new = str(value.semantic_value or "")
            new_display = str(value.label or "")
        else:
            old = str(r.semantic_edit_values.get(c.key, old_display) or "")
            new = str(value if value is not None else "")
            new_display = new
            source = (r.raw_cells.get("__cloud_dropdown_sources") or {}).get(c.key)
            display_label = getattr(source, "display_label", None)
            if callable(display_label):
                new_display = display_label(new)
        # An explicit choice/clear resolves pending restore even when its
        # effective contract token is unchanged (commonly an empty token).
        pending_contract_choice = (
            c.key == "attributed_contract"
            and contract_restore_reason(r.raw_cells.get("warning_flags")) is not None
        )
        if old == new and not pending_contract_choice and not ((r.row_id, c.key) in self._pending_retry_cells and old_display != new_display):
            return True
        r.cells[c.key] = new_display
        r.semantic_edit_values[c.key] = new
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole])
        # Bubble up via the parent grid via cellEdited signal — the parent is the
        # Grid widget which holds this model; we use a Qt parent walk.
        parent = self.parent()
        if isinstance(parent, Grid):
            parent.cellEdited.emit(r.row_id, c.key, old, new)
        return True

    # ---- helpers used by Grid ---------------------------------------------
    def row_for_id(self, row_id: str) -> Optional[int]:
        if self._flat_row_positions is not None:
            return self._flat_row_positions.get(row_id)
        for i, r in enumerate(self._rows):
            if r.row_id == row_id:
                return i
        return None


# ---------------------------------------------------------------------------
# Editing delegate (provides combo-box editors for dropdown columns)
# ---------------------------------------------------------------------------

DropdownProvider = Callable[[str, GridRow], list[str | GridChoice]]


# WPS/Excel 式下拉编辑器: 顶部搜索输入 + 下方可横向滚动的选项列表。
# 替代普通 QComboBox, 解决两个痛点:
#   (A) 用户不知道 setEditable 的输入框是搜索框 → 独立标注了 placeholder
#   (B) 弹出宽度由列宽决定(很窄) → 自动按内容宽度撑开, 加横向滚动条
_POPUP_LIST_MAX_W = 700  # 最宽不超过 700px
_POPUP_LIST_MIN_W = 260  # 最窄保底 260px
_POPUP_LIST_ROWS = 9  # 列表可见行数(影响弹出高度)
# bug4(owner 2026-06-23): 单元格输入/下拉框字号太小看不清打字 → 编辑器统一用较大可读字号。
_EDITOR_FONT_PT = 11
_EDITOR_MIN_H = 30  # 输入框/普通文本编辑器最小高度(打字看得清)


def _readable(widget, pt: int = _EDITOR_FONT_PT):
    """把控件字号撑到至少 ``pt`` 磅(bug4: 默认 ~9pt 太小看不清打字)。返回该控件便于链式。"""
    f = widget.font()
    if f.pointSize() < pt:
        f.setPointSize(pt)
        widget.setFont(f)
    return widget


def _selected_first(options: "Sequence[str]", chosen: "Set[str]") -> "List[str]":
    """把已选/已勾选项排到列表最前(bug3: 一眼看到当前值, 不用翻半天找), 其余保持原序。

    匹配既认完整显示串, 也认其首段裸码(如 "06-11-0010 Framing" 的 "06-11-0010")。"""
    head: List[str] = []
    tail: List[str] = []
    for o in options:
        token = str(o).split(" ", 1)[0].strip()
        (head if (o in chosen or token in chosen) else tail).append(o)
    return head + tail


class FilterDropdownEditor(QFrame):
    """WPS 式下拉编辑器: 顶部搜索行 + 下方宽列表 + 横向滚动条。"""

    list_item_clicked = pyqtSignal()  # 通知 delegate 立即提交

    def __init__(
        self, options: Sequence[str], current_value: str = "", parent=None,
        *, allow_custom: bool = False,
    ):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.Box)
        self.setFrameShadow(QFrame.Shadow.Raised)
        self.setLineWidth(1)
        self.setStyleSheet(
            "FilterDropdownEditor{background:#FFFFFF;border:1px solid #BDBDBD;border-radius:2px;}"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(3)

        self._value = current_value
        self._allow_custom = allow_custom

        # bug3(owner 2026-06-23): 顶部「已选: … + 清空选项」行 —— 一眼看到当前值, 一键清空。
        header = _build_dropdown_header(self)
        self._summary = header.summary
        self._clear_btn = header.clear_btn
        layout.addLayout(header.layout)

        # 顶部搜索输入行 (WPS 式 "第一行是搜索框"; bug4: 字号/高度调大看得清打字)
        self._search = QLineEdit(self)
        self._search.setPlaceholderText(_ui_t("ui.chrome.enter_keyword_to_filter_options"))
        if allow_custom:
            self._search.setPlaceholderText(_ui_t("grid.contract_scope.custom_hint"))
            self._search.setToolTip(_ui_t("grid.contract_scope.custom_hint"))
        self._search.setStyleSheet(
            "QLineEdit{border:1px solid #90A4AE;border-radius:2px;padding:4px 6px;}"
        )
        self._search.setMinimumHeight(_EDITOR_MIN_H)
        _readable(self._search)
        layout.addWidget(self._search)

        # 选项列表 (已选项置顶 + 横向滚动条; bug4: 字号调大)
        self._list = QListWidget(self)
        _readable(self._list)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        ordered = _selected_first(options, {str(current_value or "").strip()})
        # 自动宽度: 按所有选项中最长文字确定, 夹在 [MIN_W, MAX_W] 之间
        fm = self._list.fontMetrics()
        max_text_w = max((fm.horizontalAdvance(o) for o in ordered), default=_POPUP_LIST_MIN_W)
        popup_w = min(max(max_text_w + 50, _POPUP_LIST_MIN_W), _POPUP_LIST_MAX_W)
        self._list.setMinimumWidth(popup_w)
        row_h = max(fm.height() + 10, 26)
        self._list.setFixedHeight(min(len(ordered), _POPUP_LIST_ROWS) * row_h + 6)
        for opt in ordered:
            self._list.addItem(QListWidgetItem(opt))
        layout.addWidget(self._list)

        self._select_value(current_value)
        self._update_summary()

        self._search.textChanged.connect(self._filter)
        self._list.itemClicked.connect(self._on_item_click)
        self._search.returnPressed.connect(self._accept_first_visible)
        self._clear_btn.clicked.connect(self._clear)
        # Qt installs the delegate editor after ``createEditor`` returns.
        # Focusing synchronously here can re-enter ``createEditor`` through the
        # application event guard and recurse until the process stack overflows.
        QTimer.singleShot(0, self._search.setFocus)

    # ---- public API (delegate 调用) ----------------------------------------
    def set_value(self, value: str) -> None:
        self._value = value
        self._select_value(value)
        self._update_summary()

    def currentText(self) -> str:
        si = self._list.currentItem()
        if si is not None and not si.isHidden():
            return si.text()
        # 如果搜索框里的文本能精确匹配某选项则用那个
        t = self._search.text().strip()
        for i in range(self._list.count()):
            it = self._list.item(i)
            if it.text() == t:
                return t
        return self._value  # 原值兜底

    # ---- internal ----------------------------------------------------------
    def _update_summary(self) -> None:
        cur = str(self._value or "").strip()
        self._summary.setText(_ui_t('grid.selection.single').format(value=cur) if cur else _ui_t('grid.selection.none'))
        self._summary.setToolTip(cur)

    def _clear(self) -> None:
        # bug3: 清空选项 —— 单选格清空 = 该格变空, 立即提交关闭。
        self._value = ""
        self._search.clear()
        self._list.setCurrentItem(None)
        self._update_summary()
        self.list_item_clicked.emit()

    def _select_value(self, value: str) -> None:
        for i in range(self._list.count()):
            if self._list.item(i).text() == value:
                self._list.setCurrentRow(i)
                self._list.scrollToItem(self._list.currentItem())
                return

    def _filter(self, text: str) -> None:
        # R14: 中文输入同时按中文+英文同义词匹配; 英文按英文。
        from costflow.services.filter_synonyms import matches as _syn_matches

        raw = (text or "").strip()
        for i in range(self._list.count()):
            it = self._list.item(i)
            it.setHidden(bool(raw) and not _syn_matches(it.text(), raw))
        # 滚到第一个可见项
        if raw:
            for i in range(self._list.count()):
                it = self._list.item(i)
                if not it.isHidden():
                    self._list.scrollToItem(it)
                    break

    def _on_item_click(self, item: QListWidgetItem) -> None:
        self._value = item.text()
        self._update_summary()
        self.list_item_clicked.emit()

    def _accept_first_visible(self) -> None:
        for i in range(self._list.count()):
            it = self._list.item(i)
            if not it.isHidden():
                self._value = it.text()
                self._list.setCurrentItem(it)
                self._update_summary()
                self.list_item_clicked.emit()
                return
        # Contract allocations may explicitly name an unknown dictionary code.
        # Typing only filters; Enter confirms it when no candidate matches.
        if self._allow_custom and self._search.text().strip():
            self._value = self._search.text().strip()
            self._list.setCurrentItem(None)
            self._update_summary()
            self.list_item_clicked.emit()


class _DropdownHeader:
    """下拉编辑器顶栏(bug3): 「已选」摘要 QLabel + 「清空选项」按钮。两种编辑器共用。"""

    def __init__(self, layout: "QHBoxLayout", summary: QLabel, clear_btn: QToolButton):
        self.layout = layout
        self.summary = summary
        self.clear_btn = clear_btn


def _build_dropdown_header(parent: QWidget) -> "_DropdownHeader":
    row = QHBoxLayout()
    row.setSpacing(4)
    row.setContentsMargins(0, 0, 0, 0)
    summary = QLabel(parent)
    summary.setStyleSheet("QLabel{color:#1A3A6C;}")
    summary.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
    _readable(summary, 10)
    row.addWidget(summary, 1)
    clear_btn = QToolButton(parent)
    clear_btn.setText(_ui_t("ui.view.grid.build_dropdown_header.text"))
    clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    clear_btn.setStyleSheet(
        "QToolButton{border:1px solid #BDBDBD;border-radius:3px;padding:2px 8px;"
        "background:#F4F6F9;color:#B00020;}"
        "QToolButton:hover{background:#FBE9E7;}"
    )
    _readable(clear_btn, 10)
    row.addWidget(clear_btn, 0)
    return _DropdownHeader(row, summary, clear_btn)


class MultiFilterDropdownEditor(QFrame):
    """WPS 式多选下拉编辑器(适用于 multi_select=True 的列, 例如 sw_cost_code)。

    与 FilterDropdownEditor 对称: 顶部搜索行 + 宽列表 + 横向滚动条。
    列表里的每一行都有 checkbox——勾选多项后提交时 " | ".join(checked items)。
    """

    def __init__(self, options: Sequence[str], current_value: str = "", parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.Box)
        self.setFrameShadow(QFrame.Shadow.Raised)
        self.setLineWidth(1)
        self.setStyleSheet(
            "MultiFilterDropdownEditor{background:#FFFFFF;border:1px solid #BDBDBD;"
            "border-radius:2px;}"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(3)

        # bug3: 顶部「已选: … + 清空选项」行 —— 实时显示已勾选项, 一键全部取消勾选。
        header = _build_dropdown_header(self)
        self._summary = header.summary
        self._clear_btn = header.clear_btn
        layout.addLayout(header.layout)

        self._search = QLineEdit(self)
        self._search.setPlaceholderText(_ui_t("ui.chrome.enter_keyword_to_filter_options"))
        self._search.setStyleSheet(
            "QLineEdit{border:1px solid #90A4AE;border-radius:2px;padding:4px 6px;}"
        )
        self._search.setMinimumHeight(_EDITOR_MIN_H)
        _readable(self._search)
        layout.addWidget(self._search)

        self._list = QListWidget(self)
        _readable(self._list)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        # bug3: 已勾选项置顶, 不用翻半天找当前值。
        wanted0 = {tok.strip() for tok in str(current_value or "").split("|") if tok.strip()}
        ordered = _selected_first(options, wanted0)
        fm = self._list.fontMetrics()
        max_text_w = max((fm.horizontalAdvance(o) for o in ordered), default=_POPUP_LIST_MIN_W)
        popup_w = min(max(max_text_w + 50, _POPUP_LIST_MIN_W), _POPUP_LIST_MAX_W)
        self._list.setMinimumWidth(popup_w)
        row_h = max(fm.height() + 10, 26)
        self._list.setFixedHeight(min(len(ordered), _POPUP_LIST_ROWS) * row_h + 6)
        for opt in ordered:
            it = QListWidgetItem(opt)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            it.setCheckState(Qt.CheckState.Unchecked)
            self._list.addItem(it)
        layout.addWidget(self._list)

        self.set_value(current_value)
        self._search.textChanged.connect(self._filter)
        # 点击行切换 checkbox (like CheckListWidget)
        self._list.pressed.connect(self._on_item_pressed)
        self._clear_btn.clicked.connect(self._clear)
        # The delegate has not installed this editor in the view yet.  A
        # synchronous focus dispatch can re-enter createEditor recursively.
        QTimer.singleShot(0, self._search.setFocus)

    # ---- public API --------------------------------------------------------
    def set_value(self, value: str) -> None:
        wanted = {tok.strip() for tok in str(value or "").split("|") if tok.strip()}
        for i in range(self._list.count()):
            it = self._list.item(i)
            text = it.text()
            checked = text in wanted or text.split(" ", 1)[0].strip() in wanted
            it.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self._update_summary()

    def currentText(self) -> str:
        return " | ".join(self._checked_texts())

    # ---- internal ----------------------------------------------------------
    def _checked_texts(self) -> List[str]:
        return [
            self._list.item(i).text()
            for i in range(self._list.count())
            if self._list.item(i).checkState() == Qt.CheckState.Checked
        ]

    def _update_summary(self) -> None:
        checked = self._checked_texts()
        text = " | ".join(checked)
        self._summary.setText(_ui_t('grid.selection.multiple').format(count=len(checked), values=text) if checked else _ui_t('grid.selection.none'))
        self._summary.setToolTip(text)

    def _clear(self) -> None:
        # bug3: 清空选项 —— 取消全部勾选(弹框保持打开, 便于接着重新挑); 关闭即提交为空/新选。
        for i in range(self._list.count()):
            self._list.item(i).setCheckState(Qt.CheckState.Unchecked)
        self._update_summary()

    def _filter(self, text: str) -> None:
        # R14: 中文输入同时按中文+英文同义词匹配; 英文按英文。
        from costflow.services.filter_synonyms import matches as _syn_matches

        raw = (text or "").strip()
        for i in range(self._list.count()):
            it = self._list.item(i)
            it.setHidden(bool(raw) and not _syn_matches(it.text(), raw))

    def _on_item_pressed(self, index) -> None:
        it = self._list.itemFromIndex(index)
        if it is None:
            return
        now = it.checkState() == Qt.CheckState.Checked
        it.setCheckState(Qt.CheckState.Unchecked if now else Qt.CheckState.Checked)
        self._update_summary()


class MultiSelectComboBox(QComboBox):
    """Editable checkable combo used for Cost Code multi-selection."""

    def __init__(self, options: Sequence[str], parent=None):
        super().__init__(parent)
        self._keep_popup_open = False
        self.setEditable(True)
        model = QStandardItemModel(self)
        for option in options:
            item = QStandardItem(option)
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsSelectable
            )
            item.setData(Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
            model.appendRow(item)
        self.setModel(model)
        comp = QCompleter(list(options), self)
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        comp.setFilterMode(Qt.MatchFlag.MatchContains)
        self.setCompleter(comp)
        self.view().pressed.connect(self._toggle_index)

    def hidePopup(self) -> None:
        self._sync_text()
        if self._keep_popup_open:
            self._keep_popup_open = False
            return
        super().hidePopup()

    def set_value(self, value: str) -> None:
        wanted = {tok.strip() for tok in str(value or "").split("|") if tok.strip()}
        model = self.model()
        for row in range(model.rowCount()):
            item = model.item(row)
            text = item.text()
            checked = text in wanted
            if not checked:
                code = text.split(" ", 1)[0].strip()
                checked = code in wanted
            item.setData(
                Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked,
                Qt.ItemDataRole.CheckStateRole,
            )
        self.setEditText(str(value or ""))

    def selected_text(self) -> str:
        selected: List[str] = []
        model = self.model()
        for row in range(model.rowCount()):
            item = model.item(row)
            if item.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked:
                selected.append(item.text())
        if selected:
            return " | ".join(selected)
        return self.currentText().strip()

    def _toggle_index(self, index: QModelIndex) -> None:
        item = self.model().itemFromIndex(index)
        if item is None:
            return
        state = item.data(Qt.ItemDataRole.CheckStateRole)
        item.setData(
            Qt.CheckState.Unchecked if state == Qt.CheckState.Checked else Qt.CheckState.Checked,
            Qt.ItemDataRole.CheckStateRole,
        )
        self._keep_popup_open = True
        self._sync_text()

    def _sync_text(self) -> None:
        self.setEditText(self.selected_text())


def _apply_dropdown_candidate_state(editor: QWidget, state: str, message: str) -> None:
    if state == "ready":
        return
    visible_message = str(
        message or _ui_t("grid.dropdown.candidates.unavailable")
    ).strip()
    editor.setToolTip(visible_message)
    editor._summary.setText(visible_message)
    editor._summary.setToolTip(visible_message)
    editor._search.setPlaceholderText(visible_message)
    editor._search.setEnabled(False)
    editor._list.setEnabled(False)
    editor._clear_btn.setEnabled(False)


class GridDelegate(QStyledItemDelegate):
    def __init__(self, provider: Optional[DropdownProvider] = None, parent=None):
        super().__init__(parent)
        self._provider = provider or (lambda key, row: [])
        # 视角内缩放(owner 2026-06-20): Grid._apply_zoom 把当前倍率写到这里, 单元格字号据此放缩。
        # 1.0 时 initStyleOption 直接 return → 与原渲染**逐像素一致**(默认零改变)。
        self._zoom: float = 1.0
        self._base_pt: float = 9.0  # 粗体格(FontRole 未设磅值)缩放时的基准磅值

    def initStyleOption(self, option, index) -> None:  # type: ignore[override]
        super().initStyleOption(option, index)
        z = self._zoom
        if z == 1.0:
            return  # 默认倍率: 不动字体, 与原渲染完全一致
        f = QFont(option.font)
        pt = f.pointSizeF()
        if pt <= 0:  # FontRole 粗体格未设磅值 → 用基准磅值, 否则缩放后还是默认大小不跟随
            pt = self._base_pt
        f.setPointSizeF(max(1.0, pt * z))
        option.font = f

    def paint(self, painter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        """大改造 Part1 Phase6: 指定只读列把文本渲染成 状态徽章 / 进度条(premium)。

        铁律: 单元格有语义背景色(紫/黄/红/金…)或选中态时, 一律走默认绘制——语义/选区永远优先,
        徽章/进度条只在「干净」的指定列上画。
        """
        try:
            from costflow.views import grid_delegates as _gd

            model = index.model()
            cols = getattr(model, "_cols", None)
            rows_ = getattr(model, "_rows", None)
            if (
                cols is not None
                and rows_ is not None
                and 0 <= index.column() < len(cols)
                and 0 <= index.row() < len(rows_)
            ):
                key = cols[index.column()].key
                if key in _gd.BADGE_KEYS or key in _gd.PROGRESS_KEYS:
                    r = rows_[index.row()]
                    selected = bool(option.state & QStyle.StateFlag.State_Selected)
                    # 铁律: 仅当该格有【单元格级】语义色(紫=人工改 / 黄=识别误…)或选中/重试时
                    # 才让默认绘制接管; 行级底色(白/层级色)不算语义, 徽章画在其上即可。
                    per_cell = bool(r.cell_backgrounds.get(key))
                    retry = r.row_id in getattr(model, "_retry_rows", set())
                    if not selected and not per_cell and not retry:
                        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
                        if self._paint_premium(painter, option, index, key, text, _gd):
                            return
        except Exception:
            pass  # 任何异常都退回默认绘制, 绝不影响表格可用
        super().paint(painter, option, index)

    def _paint_premium(self, painter, option, index, key, text, gd) -> bool:
        """画徽章/进度条; 返回是否已画(False=走默认)。先用 style 画底(去文字), 再画图元。"""
        if key in gd.PROGRESS_KEYS:
            frac = gd.parse_ratio(text)
            if frac is None:
                return False
        else:
            if gd.badge_palette_for(key, text) is None:
                return False
        # 用 style 画单元格底(含交替行底), 但清掉默认文字, 再画图元。
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)
        from PyQt6.QtCore import QRectF

        rect = QRectF(option.rect)
        if key in gd.PROGRESS_KEYS:
            gd.draw_progress(painter, rect, gd.parse_ratio(text), text)
        else:
            bg, fg = gd.badge_palette_for(key, text)
            gd.draw_badge(painter, rect, text, bg, fg)
        return True

    def createEditor(self, parent, option: QStyleOptionViewItem, index: QModelIndex):
        model: GridModel = index.model()  # type: ignore
        col = model._cols[index.column()]
        row = model._rows[index.row()]
        if col.dropdown:
            cloud_contract = _cloud_dropdown_contract(row, col.key)
            candidate_state = "ready"
            candidate_message = ""
            if cloud_contract is None:
                supplied = self._provider(col.dropdown, row) or []
            else:
                supplied, candidate_state, candidate_message = cloud_contract
            typed_choices = {
                option.label: option for option in supplied if isinstance(option, GridChoice)
            }
            options = [
                option.label if isinstance(option, GridChoice) else str(option)
                for option in supplied
            ]
            current = str(index.model().data(index, Qt.ItemDataRole.EditRole) or "")
            if typed_choices:
                semantic_current = str(
                    index.model().data(index, GridModel.SEMANTIC_EDIT_ROLE) or ""
                )
                labels_by_semantic = {
                    choice.semantic_value: choice.label for choice in typed_choices.values()
                }
                semantic_tokens = [
                    token.strip() for token in semantic_current.split("|") if token.strip()
                ]
                if semantic_tokens:
                    current = " | ".join(
                        labels_by_semantic.get(token, token) for token in semantic_tokens
                    )
            want_multi = getattr(col, "multi_select", False)
            # 两层: 按行层级选单/多选下拉。
            #  识别项目名称: 无需拆分行(0)/流程行(1) 多选(可重构), 拆分科目行(3叶子) 单选(改本行项目)。
            #  流程Cost Code: 无需拆分行(0)/拆分科目行(3叶子) 多选(单选改码/多选拆该项目), 流程行(1)只读。
            #  (level 2 兼容遗留拆分项目行。)
            _lvl = getattr(row, "level", 0)
            cloud_authoritative = bool(
                (getattr(row, "raw_cells", None) or {}).get("__cloud_authoritative")
            )
            if cloud_authoritative and col.key in {
                "recognized_project_name",
                "recognized_cost_code",
            }:
                # A cloud split-row mutation updates one leaf atomically.  The
                # legacy local multi-select value (``A | B``) is not a valid
                # structural split command, so presenting it would guarantee a
                # server rejection and mislead the user.  Cloud auto-splitting
                # remains owned by the Total Flow projection pipeline.
                want_multi = False
            elif col.key == "recognized_project_name":
                want_multi = _lvl in (0, 1)
            elif col.key in ("sw_cost_code", "recognized_cost_code"):
                want_multi = _lvl in (0, 2, 3)
            if want_multi:
                ed = MultiFilterDropdownEditor(options, current, parent)
                ed._grid_choices = typed_choices
                ed._grid_choice_mode = bool(typed_choices) or cloud_contract is not None
                _apply_dropdown_candidate_state(ed, candidate_state, candidate_message)
                return ed
            ed = FilterDropdownEditor(
                options, current, parent, allow_custom=col.key == "led_scope_code",
            )
            ed._grid_choices = typed_choices
            ed._grid_choice_mode = bool(typed_choices) or cloud_contract is not None
            _apply_dropdown_candidate_state(ed, candidate_state, candidate_message)
            if (col.key == "attributed_contract"
                    and contract_restore_reason(row.raw_cells.get("warning_flags")) is not None):
                # Opening a pending dropdown and leaving it is not confirmation.
                # The single-choice signal covers item click, Enter and clear.
                ed._grid_pending_restore_choice = False
                ed.list_item_clicked.connect(lambda: setattr(ed, "_grid_pending_restore_choice", True))
            # 点击列表项 → 立即提交(WPS 式: 选中即完成)
            ed.list_item_clicked.connect(lambda: self.commitData.emit(ed))
            return ed
        # bug4(owner 2026-06-23): 普通文本格的默认编辑器(QLineEdit)字号/高度太小看不清打字 →
        # 返回放大字号 + 加高的输入框(几何在 updateEditorGeometry 同步加高)。
        ed = QLineEdit(parent)
        _readable(ed)
        ed.setMinimumHeight(_EDITOR_MIN_H)
        ed.setStyleSheet("QLineEdit{padding:2px 5px;}")
        ed.setFrame(True)
        return ed

    def eventFilter(self, editor, event):
        # Qt normally queues the Enter commit. A pending cloud refresh can
        # repaint the editor as read-only before that queued call runs.
        if (
            event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and isinstance(editor, QLineEdit)
            and hasattr(editor, "_grid_edit_cell")
            and editor.isModified()
            and editor.hasAcceptableInput()
        ):
            # Use the view's normal commit path, including GridModel's write guard.
            self.commitData.emit(editor)
            self.closeEditor.emit(editor, QAbstractItemDelegate.EndEditHint.SubmitModelCache)
            return True
        return super().eventFilter(editor, event)

    def setEditorData(self, editor, index: QModelIndex) -> None:
        if isinstance(editor, QLineEdit):
            model = index.model()
            cell = (model._mode, model._rows[index.row()].row_id, model._cols[index.column()].key)
            # An authoritative row repaint also refreshes its open Qt editor.
            # Keep the user's input until submission while the same cell is editable.
            if (editor.isModified() and getattr(editor, "_grid_edit_cell", None) == cell
                    and model.flags(index) & Qt.ItemFlag.ItemIsEditable):
                return
            editor._grid_edit_cell = cell
        if isinstance(editor, MultiSelectComboBox):
            value = index.model().data(index, Qt.ItemDataRole.EditRole) or ""
            editor.set_value(str(value))
            return
        if isinstance(editor, (FilterDropdownEditor, MultiFilterDropdownEditor)):
            value = str(index.model().data(index, Qt.ItemDataRole.EditRole) or "")
            choices = getattr(editor, "_grid_choices", {})
            if choices:
                semantic_value = str(index.model().data(index, GridModel.SEMANTIC_EDIT_ROLE) or "")
                labels_by_semantic = {
                    choice.semantic_value: choice.label for choice in choices.values()
                }
                semantic_tokens = [
                    token.strip() for token in semantic_value.split("|") if token.strip()
                ]
                if semantic_tokens:
                    value = " | ".join(
                        labels_by_semantic.get(token, token) for token in semantic_tokens
                    )
            editor.set_value(value)
            return
        if isinstance(editor, QComboBox):
            value = index.model().data(index, Qt.ItemDataRole.EditRole) or ""
            editor.setEditText(str(value))
            return
        super().setEditorData(editor, index)

    def setModelData(self, editor, model, index: QModelIndex) -> None:
        if isinstance(editor, QLineEdit):
            editor.setModified(False)
        if isinstance(editor, MultiSelectComboBox):
            model.setData(index, editor.selected_text(), Qt.ItemDataRole.EditRole)
            return
        if isinstance(editor, (FilterDropdownEditor, MultiFilterDropdownEditor)):
            if hasattr(editor, "_grid_pending_restore_choice"):
                if not editor._grid_pending_restore_choice:
                    return
                # Consume the intent so a later focus-loss commit cannot repeat it.
                editor._grid_pending_restore_choice = False
            text = editor.currentText()
            choices = getattr(editor, "_grid_choices", {})
            if text in choices:
                value = choices[text]
            elif choices and text:
                labels = [token.strip() for token in text.split("|") if token.strip()]
                semantic_values = [
                    choices[label].semantic_value if label in choices else label for label in labels
                ]
                value = GridChoice(text, " | ".join(semantic_values))
            elif getattr(editor, "_grid_choice_mode", False) and not text:
                value = GridChoice("", "")
            else:
                value = text
            model.setData(index, value, Qt.ItemDataRole.EditRole)
            return
        if isinstance(editor, QComboBox):
            model.setData(index, editor.currentText(), Qt.ItemDataRole.EditRole)
            return
        super().setModelData(editor, model, index)

    def updateEditorGeometry(
        self, editor, option: QStyleOptionViewItem, index: QModelIndex
    ) -> None:
        # 单控件冻结: 编辑冻结列时, 单元格的"自然" rect 已随横滚移到左侧屏外 → 改用固定冻结 rect,
        # 让编辑器落在用户看到的固定冻结位置上(与原地绘制对齐)。
        view = self.parent()
        fr = getattr(view, "frozen_cell_rect", None)
        if callable(fr):
            try:
                fixed = fr(index)
            except Exception:
                fixed = None
            if fixed is not None:
                option = QStyleOptionViewItem(option)
                option.rect = fixed
        if isinstance(editor, (FilterDropdownEditor, MultiFilterDropdownEditor)):
            r = option.rect
            w = max(editor._list.minimumWidth() + 8, r.width())
            h = editor.sizeHint().height()
            if not h:
                h = 36 + editor._list.height() + 10
            self._place_editor(editor, view, r, w, r.height() + h)
            return
        if isinstance(editor, QLineEdit):
            # bug4: 普通输入框加高(看得清打字), 至少 _EDITOR_MIN_H; 宽度沿用单元格(够则不撑)。
            r = option.rect
            self._place_editor(editor, view, r, r.width(), max(r.height(), _EDITOR_MIN_H))
            return
        super().updateEditorGeometry(editor, option, index)

    def _place_editor(self, editor, view, r, w: int, total_h: int) -> None:
        """放置编辑器: 默认从单元格顶向下展开; 若底部超出可视区(最下面几行/下拉很高)→ **翻转向上**
        展开(底边贴单元格底缘), 保证下拉框/输入框始终看得见(bug A1: 最下面一行点开看不见下拉)。"""
        top = r.top()
        vp = view.viewport() if (view is not None and hasattr(view, "viewport")) else None
        vp_h = vp.height() if vp is not None else (top + total_h)
        if top + total_h > vp_h:  # 下方放不下 → 向上弹
            top = max(0, r.bottom() - total_h)
        editor.setGeometry(r.left(), top, w, total_h)


# ---------------------------------------------------------------------------
# 科目视角左上角 Excel 式双向大纲级别控件: 抽到 views/outline_corner.py 与独立表格共用。
# ---------------------------------------------------------------------------
_OutlineCornerControl = OutlineCornerControl  # 兼容别名(主网格内部仍用此名)


# ---------------------------------------------------------------------------
# 冻结列 —— 单控件「原地绘制」(owner 2026-06-20, 替代历代「双表叠加」)
# ---------------------------------------------------------------------------
# 旧方案: 在主表上叠一个第二个 QTableView 显示冻结列, 靠手工同步两者的列宽/行高/表头高/横滚/
# z-order。两套独立几何只要任一环节 1px 对不齐就露出「白裂缝」(已反复 7-8 次)。
# 新方案(AG Grid 同款思路): 只有**一个**表格。横滚后, 在**同一个 viewport** 上把最左 N 个冻结列
# 用表格自己的 delegate **原地重画一遍**(固定 x, 不随横滚移动), 盖住下方滚走的内容。只有一套坐标系
# → 接缝由构造消除, 不可能再裂。命中测试/编辑器几何另行映射到固定位置(见 Grid.indexAt/scrollTo +
# GridDelegate.updateEditorGeometry)。

FROZEN_DIVIDER_COLOR = "#107c41"  # 冻结区右缘竖线(品牌绿, 与旧 overlay 同色)


def _frozen_scroll_plan(
    view: QTableView,
    frozen_cols: Sequence[int],
    visible_cols: Sequence[int],
) -> tuple[tuple[int, ...], int, int]:
    """Return the exact pixel range beside the fixed frozen strip."""

    visible = [int(column) for column in visible_cols]
    frozen = [int(column) for column in frozen_cols]
    non_frozen = visible[len(frozen) :]
    frozen_width = sum(max(0, int(view.columnWidth(column))) for column in frozen)
    pane_width = max(1, int(view.viewport().width()) - frozen_width)
    if not non_frozen:
        return (0,), 0, pane_width

    total_width = sum(max(0, int(view.columnWidth(column))) for column in non_frozen)
    maximum = max(0, total_width - pane_width)
    boundaries = (0, maximum) if maximum else (0,)
    return boundaries, maximum, pane_width


def _table_span_origin(view: QTableView, index, rect: QRect | None = None):
    """Resolve a covered index to its merged cell without scanning every row."""
    row, column = index.row(), index.column()
    rs, cs = max(1, view.rowSpan(row, column)), max(1, view.columnSpan(row, column))
    if rs == cs == 1:
        return index
    rect = view.visualRect(index) if rect is None else rect
    model = view.model()
    low, high = max(0, row - rs + 1), row
    while low < high:
        middle = (low + high) // 2
        if view.visualRect(model.index(middle, column)) == rect:
            high = middle
        else:
            low = middle + 1
    origin_row = low
    low, high = max(0, column - cs + 1), column
    while low < high:
        middle = (low + high) // 2
        if view.visualRect(model.index(origin_row, middle)) == rect:
            high = middle
        else:
            low = middle + 1
    return model.index(origin_row, low)


def _fixed_frozen_cell_rect(view: QTableView, index, columns: Sequence[int]) -> QRect:
    index = _table_span_origin(view, index)
    rect = view.visualRect(index)
    x = sum(view.columnWidth(column) for column in columns if column < index.column())
    rect.moveLeft(x)
    # A merged cell may start above the viewport. Keep the editor in its
    # visible portion instead of placing it on an offscreen covered row.
    return rect.intersected(QRect(0, 0, sum(view.columnWidth(column) for column in columns), view.viewport().height()))


def paint_frozen_columns(
    view: QTableView,
    frozen_cols: Sequence[int],
    x_start: int,
    *,
    draw_divider: bool = True,
    exposed: QRect | None = None,
) -> None:
    """在 ``view`` 的 viewport 上把 ``frozen_cols``(可见逻辑列索引)**原地**(固定 x, 不随横滚)重画。

    复用 ``view.itemDelegate()`` 逐格绘制, 故底色/语义色/选中态/合并块与主体完全一致。竖向合并(科目
    块)用 ``visualRect`` 取整块矩形, 仅在「块顶行」绘制、被合并覆盖的行跳过。横向合并按 visualRect 宽度,
    跨出冻结区则裁到冻结右缘。绘制前先用底色铺满冻结带, 盖住下方滚走的内容(消除裂缝)。"""
    model = view.model()
    if model is None:
        return
    cols = [c for c in frozen_cols if c is not None and c >= 0]
    if not cols:
        return
    widths = [max(0, view.columnWidth(c)) for c in cols]
    total_w = sum(widths)
    if total_w <= 0:
        return
    vp = view.viewport()
    dirty = vp.rect() if exposed is None else exposed.intersected(vp.rect())
    if dirty.isEmpty() or dirty.left() >= x_start + total_w + 1 or dirty.right() < x_start:
        return
    painter = QPainter(vp)
    # 1) 先用控件底色铺满冻结带 → 盖住下方已滚走的内容(白裂缝的"裂"就在这条带上, 这里整条盖死)。
    painter.fillRect(QRect(x_start, 0, total_w, vp.height()), view.palette().base())
    row_count = model.rowCount()
    if row_count > 0:
        sel = view.selectionModel()
        cur = view.currentIndex()
        active = view.hasFocus()
        alt = view.alternatingRowColors()
        # x 偏移(逻辑列 → 冻结带内固定 x)。
        x_by_col = {}
        _x = x_start
        for ci, c in enumerate(cols):
            x_by_col[c] = _x
            _x += widths[ci]
        painted_spans: set[tuple[int, int]] = set()
        span_origins: dict[tuple[int, int, int, int], tuple[int, int]] = {}

        def span_origin(row: int, column: int, rect: QRect) -> tuple[int, int]:
            rectangle = (rect.x(), rect.y(), rect.width(), rect.height())
            cached = span_origins.get(rectangle)
            if cached is None:
                origin = _table_span_origin(view, model.index(row, column), rect)
                cached = (origin.row(), origin.column())
                span_origins[rectangle] = cached
            return cached

        y = dirty.top()
        while y <= dirty.bottom():
            r = view.rowAt(y)
            if r < 0:
                break
            row_top = view.rowViewportPosition(r)
            row_h = view.rowHeight(r)
            y = max(y + 1, row_top + row_h)
            for ci, c in enumerate(cols):
                idx = model.index(r, c)
                vr = view.visualRect(idx)
                origin_row, origin_column = span_origin(r, c, vr)
                span_key = (origin_row, origin_column)
                is_span = view.rowSpan(r, c) > 1 or view.columnSpan(r, c) > 1
                if is_span and span_key in painted_spans:
                    continue
                if is_span:
                    painted_spans.add(span_key)
                    idx = model.index(origin_row, origin_column)
                delegate = view.itemDelegateForColumn(idx.column()) or view.itemDelegate()
                cell_top = vr.top() if is_span else row_top
                cell_h = vr.height() if vr.height() > 0 else row_h
                # 横向合并(罕见于冻结列): 用 visualRect 宽度, 但裁到冻结右缘不外溢。
                cell_w = vr.width() if vr.width() > 0 else widths[ci]
                max_w = (x_start + total_w) - x_by_col[c]
                if cell_w > max_w:
                    cell_w = max_w
                opt = QStyleOptionViewItem()
                opt.initFrom(view)
                opt.rect = QRect(x_by_col[c], cell_top, cell_w, cell_h)
                state = QStyle.StateFlag.State_Enabled
                if active:
                    state |= QStyle.StateFlag.State_Active
                if alt and (r % 2 == 1):
                    opt.features |= QStyleOptionViewItem.ViewItemFeature.Alternate
                if sel is not None and sel.isSelected(idx):
                    state |= QStyle.StateFlag.State_Selected
                if active and cur.isValid() and cur.row() == r and cur.column() == c:
                    state |= QStyle.StateFlag.State_HasFocus
                opt.state = state
                # delegate.paint 内部 initStyleOption 会按 index 填 文本/底色/对齐/字体, 只保留我们设的
                # rect/state → 冻结格与主体逐像素一致。
                delegate.paint(painter, opt, idx)
    if draw_divider:
        painter.fillRect(
            QRect(x_start + total_w - 1, 0, 2, vp.height()), QColor(FROZEN_DIVIDER_COLOR)
        )
    painter.end()


class FreezeAwareHeaderView(QHeaderView):
    """普通(非合并)表头的单控件冻结: 横滚后把最左 N 个冻结 section 在固定 x 用默认绘制重画。

    供指标分析「合同单方」等普通表头的子标签复用(建面/基准用 MetricsHeaderView 自带冻结)。"""

    def __init__(self, orientation=Qt.Orientation.Horizontal, parent=None):
        super().__init__(orientation, parent)
        self._frozen_cols: List[int] = []
        self.setSectionsClickable(True)

    def set_frozen_cols(self, cols: Sequence[int]) -> None:
        new = [int(c) for c in (cols or [])]
        if new != self._frozen_cols:
            self._frozen_cols = new
            self.viewport().update()

    def paintEvent(self, event):  # type: ignore[override]
        super().paintEvent(event)
        if not self._frozen_cols or self.orientation() != Qt.Orientation.Horizontal:
            return
        painter = QPainter(self.viewport())
        x = 0
        for c in self._frozen_cols:
            w = self.sectionSize(c)
            if w <= 0:
                continue
            self.paintSection(painter, QRect(x, 0, w, self.height()), c)  # 默认绘制, 固定 x
            x += w
        if x > 0:
            painter.fillRect(QRect(x - 1, 0, 2, self.height()), QColor(FROZEN_DIVIDER_COLOR))
        painter.end()

    def logicalIndexAt(self, *args) -> int:  # type: ignore[override]
        if args and self._frozen_cols and self.orientation() == Qt.Orientation.Horizontal:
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


class _FrozenPaintTableView(QTableView):
    """单控件「原地绘制」冻结列的可复用 QTableView(owner 2026-06-20, 替代 FrozenColumns 叠加)。

    两种用法:
    - **count 模式**(指标分析): ``set_frozen_count(n)``/``freeze_at_current()`` 自管冻结数, 冻结列=最左 N
      个可见列;
    - **provider 模式**(主网格合计行): ``set_frozen_provider(fn)``, 冻结列由外部(主网格)给定。
    paintEvent 把冻结列在固定 x 原地重画; indexAt/scrollTo/frozen_cell_rect 把命中/编辑器映射到固定位置;
    表头若带 ``set_frozen_cols``(MetricsHeaderView / FreezeAwareHeaderView)则同步冻结段。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._frozen_provider: Optional[Callable[[], Sequence[int]]] = None
        self._frozen_n: int = 0
        self._frozen_scroll_guard = False
        self._frozen_scroll_boundaries: tuple[int, ...] = (0,)
        self._frozen_scroll_value = 0
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.horizontalScrollBar().valueChanged.connect(self._on_frozen_hscroll)

    def set_frozen_provider(self, fn: Optional[Callable[[], Sequence[int]]]) -> None:
        self._frozen_provider = fn

    def _visible_cols(self) -> List[int]:
        m = self.model()
        n = m.columnCount() if m is not None else 0
        return [c for c in range(n) if not self.isColumnHidden(c)]

    def _frozen_cols(self) -> List[int]:
        if self._frozen_provider is not None:
            try:
                return [int(c) for c in (self._frozen_provider() or []) if c is not None and c >= 0]
            except Exception:
                return []
        vis = self._visible_cols()
        n = max(0, min(self._frozen_n, max(len(vis) - 1, 0)))
        return vis[:n]

    def frozen_count(self) -> int:
        return self._frozen_n

    def set_frozen_count(self, n: int) -> None:
        vis = self._visible_cols()
        self._frozen_n = max(0, min(int(n or 0), max(len(vis) - 1, 0)))
        if self._frozen_n > 0:
            self._frozen_scroll_value = 0
            self._set_hscroll_value(0)
        self._sync_header_frozen()
        self._rebuild_frozen_scroll_plan()
        self.viewport().update()

    def freeze_at_current(self) -> int:
        idx = self.currentIndex()
        if not idx.isValid():
            self.set_frozen_count(1)
            return self._frozen_n
        cur = idx.column()
        self.set_frozen_count(sum(1 for c in self._visible_cols() if c <= cur))
        return self._frozen_n

    def refresh(self) -> None:
        self._sync_header_frozen()
        self._rebuild_frozen_scroll_plan()
        self.viewport().update()

    def _set_hscroll_value(self, value: int) -> None:
        self._frozen_scroll_guard = True
        try:
            self.horizontalScrollBar().setValue(int(value))
        finally:
            self._frozen_scroll_guard = False

    def _rebuild_frozen_scroll_plan(self) -> None:
        """Keep count-mode frozen scrolling continuous within the exact pixel range.

        Provider-mode is controlled by the owning :class:`Grid`; it mirrors
        that grid's range/value and must never normalize independently.
        """

        if self._frozen_provider is not None:
            return
        bar = self.horizontalScrollBar()
        current = int(bar.value())
        self._frozen_scroll_guard = True
        try:
            if self._frozen_n <= 0:
                natural = max(
                    0,
                    sum(max(0, int(self.columnWidth(column))) for column in self._visible_cols())
                    - max(1, int(self.viewport().width())),
                )
                self._frozen_scroll_boundaries = (0, natural) if natural else (0,)
                bar.setRange(0, natural)
                bar.setPageStep(max(1, int(self.viewport().width())))
                target = max(0, min(current, natural))
            else:
                boundaries, maximum, page_step = _frozen_scroll_plan(
                    self, self._frozen_cols(), self._visible_cols()
                )
                self._frozen_scroll_boundaries = boundaries
                bar.setRange(0, maximum)
                bar.setPageStep(page_step)
                target = max(0, min(current, maximum))
            bar.setValue(target)
            self._frozen_scroll_value = target
        finally:
            self._frozen_scroll_guard = False

    def _on_frozen_hscroll(self, raw_value: int) -> None:
        if self._frozen_scroll_guard or self._frozen_provider is not None:
            return
        if self._frozen_n <= 0:
            self._frozen_scroll_value = int(raw_value)
            return
        self._frozen_scroll_value = int(raw_value)
        self.viewport().update()
        self.horizontalHeader().viewport().update()

    def updateGeometries(self):  # type: ignore[override]
        super().updateGeometries()
        if hasattr(self, "_frozen_scroll_guard"):
            self._rebuild_frozen_scroll_plan()

    def resizeEvent(self, event):  # type: ignore[override]
        super().resizeEvent(event)
        if hasattr(self, "_frozen_scroll_guard"):
            self._rebuild_frozen_scroll_plan()

    def _sync_header_frozen(self) -> None:
        if self._frozen_provider is not None:
            return  # provider 模式表头由外部管(或隐藏)
        h = self.horizontalHeader()
        if hasattr(h, "set_frozen_cols"):
            try:
                h.set_frozen_cols(self._frozen_cols())
            except Exception:
                pass

    def paintEvent(self, event):  # type: ignore[override]
        super().paintEvent(event)
        cols = self._frozen_cols()
        if cols and len(cols) < len(self._visible_cols()):
            # 画在 viewport 上 → 列 0 起点恒为 viewport-local x=0。
            paint_frozen_columns(self, cols, 0, exposed=event.rect())

    def scrollContentsBy(self, dx, dy):  # type: ignore[override]
        super().scrollContentsBy(dx, dy)
        if dx and self._frozen_cols():
            self.viewport().update()  # 横滚后整刷, 冻结带重画在固定位置。
            # ★同 Grid.scrollContentsBy: Qt QHeaderView 横滚用位拷贝不重画固定 x 那段, 冻结表头
            #   会陈旧 → 强制整刷头部 viewport, 让 set_frozen_cols 类表头(MetricsHeaderView /
            #   FreezeAwareHeaderView)在 paintEvent 中重画 _paint_frozen_region。
            self.horizontalHeader().viewport().update()

    def indexAt(self, point):  # type: ignore[override]
        cols = self._frozen_cols()
        if cols and len(cols) < len(self._visible_cols()):
            fw = sum(self.columnWidth(c) for c in cols)
            if 0 <= point.x() < fw:
                r = self.rowAt(point.y())
                if r >= 0:
                    x = 0
                    for c in cols:
                        w = self.columnWidth(c)
                        if x <= point.x() < x + w:
                            return _table_span_origin(self, self.model().index(r, c))
                        x += w
        return super().indexAt(point)

    def scrollTo(self, index, hint=QAbstractItemView.ScrollHint.EnsureVisible):  # type: ignore[override]
        cols = self._frozen_cols()
        if (
            index.isValid()
            and cols
            and index.column() in cols
            and len(cols) < len(self._visible_cols())
        ):
            h = self.horizontalScrollBar().value()
            super().scrollTo(index, hint)
            self.horizontalScrollBar().setValue(h)
            return
        super().scrollTo(index, hint)

    def frozen_cell_rect(self, index) -> Optional[QRect]:
        cols = self._frozen_cols()
        if (
            not index.isValid()
            or index.column() not in cols
            or len(cols) >= len(self._visible_cols())
        ):
            return None
        return _fixed_frozen_cell_rect(self, index, cols)



# ---------------------------------------------------------------------------
# Grid widget
# ---------------------------------------------------------------------------


class _GridSelectionView(QTableView):
    def selectionChanged(self, selected, deselected):  # noqa: N802 - Qt virtual
        # GridModel makes every valid index selectable and enabled. For large
        # changes Qt's table accessibility event uses only the first selected
        # and first deselected index. Supply those cells directly and repaint
        # the viewport from the unchanged, complete selection model.
        if type(self.model()) is GridModel and sum(
            area.width() * area.height() for change in (selected, deselected) for area in change
        ) > 256:
            def first_cell(change):
                if not change:
                    return QItemSelection()
                index = QModelIndex(change[0].topLeft())
                return QItemSelection(index, index)

            super().selectionChanged(first_cell(selected), first_cell(deselected))
            self.viewport().update()
            return
        super().selectionChanged(selected, deselected)


class Grid(_GridSelectionView):
    downloadSelectionChanged = pyqtSignal()
    cellEdited = pyqtSignal(str, str, str, str)  # row_id, col_key, old, new
    cellsEdited = pyqtSignal(object)  # one complete cloud paste/replace action
    rowClicked = pyqtSignal(str, str)  # row_id, col_key
    rowDoubleClicked = pyqtSignal(str, str)  # row_id, col_key
    contextRequest = pyqtSignal(str, str, QPoint)  # row_id, col_key, global_pos
    headerMenuRequested = pyqtSignal(str, QPoint)  # col_key, global_pos (Phase 8.2)
    groupToggleRequested = pyqtSignal(str)  # group_id; Excel 风格列组 +/- 触发
    zoomChanged = pyqtSignal(float)  # 视角内缩放倍率变化(供状态栏显示缩放 % + 让其它视角同步)

    def __init__(self, dropdown_provider: Optional[DropdownProvider] = None, parent=None):
        super().__init__(parent)
        self._may_have_spans = False
        self._model = GridModel(self)
        self._model.dataChanged.connect(self._on_download_check_changed)
        self.setModel(self._model)
        self._header = GroupedHeader(self._model.columns(), Qt.Orientation.Horizontal, self)
        self.setHorizontalHeader(self._header)
        # 大改造III B1b: 纵向表头换成 Excel/WPS 式 +/- 大纲表头(无折叠分组时退化为纯行号)。
        self.setVerticalHeader(OutlineHeader(self))
        self._outline_was_active = False  # 上次刷新是否处于折叠态(快路径: 稳定无折叠不逐行处理)
        self.setItemDelegate(GridDelegate(dropdown_provider, self))

        self.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setAlternatingRowColors(True)
        self.setShowGrid(True)
        # 大改造 Part1 Phase1: 网格样式集中到 shell.theme（值与原内联等价 + 现代滚动条）。
        from costflow.views.shell import theme as _shell_theme

        self.setStyleSheet(_shell_theme.grid_qss())
        # The grid stylesheet supplies an opaque base across the viewport.
        # Let Qt move its existing pixels on a wheel event and paint only the exposed strip.
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setSortingEnabled(False)
        self.verticalHeader().setDefaultSectionSize(22)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        # 视角内缩放(owner 2026-06-20): Ctrl+滚轮 放大/缩小本视角(Excel 式)。1.0=原始, 区间[0.6,2.5]。
        self._zoom: float = 1.0
        _bp = self.font().pointSizeF()
        self._base_font_pt: float = _bp if _bp > 0 else 9.0
        _d0 = self.itemDelegate()
        if isinstance(_d0, GridDelegate):
            _d0._base_pt = self._base_font_pt

        self.doubleClicked.connect(self._on_double_click)
        self.clicked.connect(self._on_click)
        self.customContextMenuRequested.connect(self._on_context)
        # Phase 8.2 — clicking a column header opens the Excel-like menu.
        self.horizontalHeader().sectionClicked.connect(self._on_header_clicked)
        # Excel 风格的 +/- 折叠：两个 header 共用同一上层折叠状态，统一上抛信号。
        self._header.groupToggleRequested.connect(self.groupToggleRequested)

        # Keep large grids responsive: long text is elided and available via tooltip.
        self.setWordWrap(False)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setMouseTracking(True)

        # Ctrl+C / Ctrl+V shortcuts
        QShortcut(QKeySequence.StandardKey.Copy, self, activated=self.copy_selection)
        QShortcut(QKeySequence.StandardKey.Paste, self, activated=self.paste_clipboard)
        # 视角内缩放快捷键(Excel 式): Ctrl++ 放大 / Ctrl+- 缩小 / Ctrl+0 复位(另支持 Ctrl+滚轮)。
        QShortcut(
            QKeySequence.StandardKey.ZoomIn, self, activated=lambda: self.set_zoom(self._zoom * 1.1)
        )
        QShortcut(
            QKeySequence.StandardKey.ZoomOut,
            self,
            activated=lambda: self.set_zoom(self._zoom / 1.1),
        )
        QShortcut(QKeySequence("Ctrl+0"), self, activated=self.reset_zoom)

        # ---- Frozen column overlay (Qt's standard pattern) ---------------
        # An identical QTableView sits on top of the main view, sharing the
        # same model. We hide all columns past ``_frozen_count`` and keep its
        # vertical scroll in lockstep with the main view. The user activates
        # this via Grid.set_frozen_count() from the toolbar.
        self._frozen_count: int = 0
        self._frozen_scroll_guard = False
        self._frozen_scroll_boundaries: tuple[int, ...] = (0,)
        self._frozen_scroll_value = 0
        # 冻结 overlay 「延后核对」去重标志: 切视角/换列集/列宽批量变化后, 把核对推迟到本轮 Qt
        # 布局结束再做一次, 避免读到尚未定型的列宽 → overlay 错位(owner 报「偶尔错乱」的时序根因)。
        self._frozen_reconcile_pending = False
        self._frozen_view = _GridSelectionView(self)
        self._frozen_view.setModel(self._model)
        self._frozen_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._frozen_view.setItemDelegate(GridDelegate(dropdown_provider, self._frozen_view))
        self._frozen_view.setSelectionModel(self.selectionModel())
        self._frozen_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self._frozen_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._frozen_view.setAlternatingRowColors(True)
        self._frozen_view.setEditTriggers(self.editTriggers())
        self._frozen_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._frozen_view.doubleClicked.connect(self._on_double_click)
        self._frozen_view.clicked.connect(self._on_click)
        self._frozen_view.customContextMenuRequested.connect(self._on_frozen_context)
        self._frozen_view.verticalHeader().hide()
        # ★冻结列错乱根治(2026-06-18, 多代理调查): 冻结 overlay 纵向表头从未设默认行高, 停在 Qt
        # 默认 30px, 而主视图是 22px(上方 1127)。平时靠 _sync_frozen_view 逐行强制对齐, 但它的
        # 行高镜像循环带 `if not hidden:` 守卫 → 在 sync 时处于隐藏态的行(科目视角 default_collapsed
        # 子节首屏即隐藏 / 先冻结后展开)展开后回落到 30 而非 22 → 每行差 8px 累计纵向漂移 → 冻结的
        # 前 2 列(恰是竖向合并列)整体下移、行对不齐、合并块文字串位。设默认 22 与主视图一致, 任何
        # 「未显式定高」的冻结行都回落到 22, 漂移根除。只动 overlay 默认值, 别视角零变化。
        self._frozen_view.verticalHeader().setDefaultSectionSize(22)
        self._frozen_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._frozen_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._frozen_view.setStyleSheet(
            "QTableView { border: none; border-right: 3px solid #107c41;"
            " background: #FFFFFF; gridline-color: #d9d9d9; }"
        )
        frozen_header = GroupedHeader(
            self._model.columns(), Qt.Orientation.Horizontal, self._frozen_view
        )
        self._frozen_view.setHorizontalHeader(frozen_header)
        self._frozen_header = frozen_header
        self._frozen_header.groupToggleRequested.connect(self.groupToggleRequested)
        self._frozen_view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        # ★冻结列「空的断开列」根治(2026-06-18, owner 报「切视角/横滚时冻结列旁冒出空的断开列、
        # 与旁边内容割裂」, 普通 opus 修 3-4 次未中——历次都在改列宽/几何, 真凶是横滚【模式】):
        # 横向原为默认 ScrollPerItem(整列跳)→ 横滚后某列正好半压在冻结 overlay 右缘下 → 露出半截
        # 空列、分组带糊成空白。改 per-pixel(与纵向一致、与 Qt 官方冻结列范式一致)→ 主内容平滑
        # 滑动, overlay 右缘永远接续完整列, 断开列消失。合计 overlay 横滚按主视图 px 跟随, 故 footer
        # 也必须 per-pixel(见下方 _footer_view), 否则 setValue(px) 会被当 item 过滚错位。
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._frozen_view.hide()
        # Keep vertical scroll, sort indicator, and section resize in sync.
        self.verticalScrollBar().valueChanged.connect(
            self._frozen_view.verticalScrollBar().setValue
        )
        self._frozen_view.verticalScrollBar().valueChanged.connect(
            self.verticalScrollBar().setValue
        )
        self.horizontalHeader().sectionResized.connect(self._on_section_resized)
        # 用户拖「冻结区(overlay)」的列分隔线 → 同步回主视图列宽, 两边永远一致(Excel 式)。
        # (否则只改 overlay 列宽、主视图不变 → overlay 与主视图错位 = owner 报的「冻结列错乱」。)
        frozen_header.sectionResized.connect(self._on_frozen_section_resized)
        self.verticalHeader().sectionResized.connect(self._on_row_resized)
        # 大改造III B1b: 点纵向表头 +/- 开关行 → 折叠/展开该组子行。
        self.verticalHeader().sectionClicked.connect(self._on_outline_toggle)
        # 大改造III Step4/5: 科目视角左上角 Excel 式双向大纲控件(行横排 + 列竖排)。
        # 自托管在表头左上角格子里, 只在含层级行(科目视角)时显示; 不动 viewport 边距/滚动几何。
        self.setCornerButtonEnabled(False)  # 去掉 Qt 自带左上角全选按钮(给角落格子让位)
        self._cc_row_level = 4  # 当前视图纵向层级(默认 4 = 全展开, owner: 树默认全部展开)
        self._cc_col_level = 4  # 当前视图横向列集(默认 4 = 全部列)
        # 大改造III(owner 2026-06-13 推广多视图): 行/列级别 与 自定义列集 都按视图(ViewMode)记。
        self._levels_by_mode: Dict[Any, Tuple[int, int]] = {}  # {mode: (row_level, col_level)}
        self._col_sets_by_mode: Dict[Any, Dict[int, List[str]]] = {}  # {mode: 自定义列集覆盖}
        self._cc_level_persist: Optional[Callable] = None  # 控制器持久化钩子
        self._corner = _OutlineCornerControl(self)
        self._corner.rowLevelClicked.connect(self._on_corner_row_level)
        self._corner.colLevelClicked.connect(self._on_corner_col_level)
        self._corner.configRequested.connect(self._on_corner_config)
        self._corner.hide()

        # Fixed one-row footer. It uses its own model so the totals stay pinned
        # while the main table scrolls vertically.
        self._footer_height = 26
        self._base_footer_height = 26  # 缩放基准(_apply_zoom 据此放缩合计行高)
        # M9/D10: 合计行启用时, 数据区底部要长期保留一条 footer_total_height 高的
        # 专属空白带(setViewportMargins bottom)。麻烦在于 QTableView.updateGeometries()
        # 每次重排都会把 bottom 边距重置回 0(它只用边距摆自己的行/列头), 把我们留的
        # 带子吃掉, 于是数据区铺满全高、合计行盖住最后一行(owner 报障根因)。下面用
        # _footer_active 记录“是否需要保留带子”, 并在 updateGeometries 里重新补上;
        # _in_update_geometries 防止补边距时再次触发 updateGeometries 造成递归。
        self._footer_active = False
        self._in_update_geometries = False
        self._footer_model = GridModel(self)
        self._footer_model.set_view_mode(self._model._mode, self._model._hidden_keys)
        # 单控件冻结(owner 2026-06-20): 合计行条用会「原地绘制冻结列」的子类, 退役 _frozen_footer_view 叠加。
        self._footer_view = _FrozenPaintTableView(self)
        self._footer_view.set_frozen_provider(
            lambda: self._frozen_logical_columns() if self._frozen_count > 0 else []
        )
        self._footer_view.setModel(self._footer_model)
        self._footer_view.verticalHeader().hide()
        self._footer_view.horizontalHeader().hide()
        # 合计带横滚值跟随主视图(px)→ 必须同为 per-pixel, 否则按 item 过滚, 合计列与主列错位。
        self._footer_view.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._footer_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._footer_view.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._footer_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._footer_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._footer_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._footer_view.setStyleSheet(
            "QTableView { border-top: 2px solid #d6a300; background: #FFF8E1;"
            " gridline-color: #d9d9d9; }"
        )
        self._footer_view.hide()
        # ★冻结列横滚自愈(owner 报「横滚时偶尔错乱」): 横滚不改列宽, 但主视图重绘后冻结 overlay
        # 可能被盖住/层级丢失。每次横滚把冻结 overlay(及合计冻结 overlay)重新提到最上, 永远盖住
        # 主视图最左列。只重提层级, 不重建列(省 per-pixel 开销)。
        self.horizontalScrollBar().valueChanged.connect(self._on_hscroll)
        self.verticalScrollBar().rangeChanged.connect(lambda *_: self._update_footer_geometry())

        # footer 本身已经是 _FrozenPaintTableView，并通过 provider 取得主表当前冻结列。
        # 旧实现曾在这里再叠一张 QTableView；它与 footer 各自维护列宽、隐藏态和横滚位置，
        # 会在 _update_footer_geometry 中重新 show，覆盖单控件 footer，造成金额空白/列错位。
        # 保留显式 None 供旧的防御式 getattr 调用兼容，但不再创建第二个渲染面。
        self._frozen_footer_view = None

        self._apply_column_widths()
        self._model.modelReset.connect(self._queue_download_rebind)
        self._model.rowsInserted.connect(self._queue_download_rebind)

    # ---- public API -------------------------------------------------------
    def set_download_scope(self, token, *, complete: bool, authority_token=None, query_token=None) -> None:
        self._download_scope_token = token
        self._download_authority_token = token if authority_token is None else authority_token
        self._download_query_token = query_token
        self._download_scope_complete = bool(complete)
        self._queue_download_rebind()

    def _on_download_check_changed(self, _top, _bottom, roles) -> None:
        if Qt.ItemDataRole.CheckStateRole in roles:
            self.downloadSelectionChanged.emit()

    def set_download_mode(self, enabled: bool) -> None:
        for model in (self._model, self._footer_model):
            model.beginResetModel()
            model.download_selection.enabled = bool(enabled)
            model.download_selection.binding = None
            model.download_selection.authority_binding = None
            model.download_selection.query_binding = None
            model.download_selection.needs_reselection = False
            model.download_selection.visible = frozenset()
            model.download_selection.checked.clear()
            model.download_selection.explicit_checked.clear()
            model._sync_download_column()
            model.endResetModel()
        self._header.set_columns(self._model.columns())
        self._frozen_header.set_columns(self._model.columns())
        self._apply_column_widths()
        self._apply_spans()
        self._update_footer_geometry()
        self._rebind_download_rows()
        if enabled and self._model.columnCount():
            self.setColumnHidden(self._model.columnCount() - 1, False)
        self.downloadSelectionChanged.emit()

    def _queue_download_rebind(self, *_args) -> None:
        if not self._model.download_selection.enabled or getattr(self, "_download_rebind_pending", False):
            return
        self._download_rebind_pending = True
        QTimer.singleShot(0, self._rebind_download_rows)

    def _rebind_download_rows(self) -> None:
        self._download_rebind_pending = False
        selection = self._model.download_selection
        if not selection.enabled:
            return
        rows = visible_download_rows(self._model.rows(), self.isRowHidden)
        changed = selection.rebind(
            (row.row_id for row in rows),
            (self._model._mode, getattr(self, "_download_scope_token", None)),
            authority_binding=(self._model._mode, getattr(self, "_download_authority_token", None)),
            query_binding=getattr(self, "_download_query_token", None),
            complete=getattr(self, "_download_scope_complete", True),
        )
        if changed and self._model.rowCount() and self._model.columnCount():
            column = self._model.columnCount() - 1
            self._model.dataChanged.emit(
                self._model.index(0, column), self._model.index(self._model.rowCount() - 1, column),
                [Qt.ItemDataRole.CheckStateRole],
            )
        elif changed:
            self.downloadSelectionChanged.emit()

    def invert_download_selection(self) -> None:
        self._rebind_download_rows()
        self._model.download_selection.invert()
        self.viewport().update()
        self.downloadSelectionChanged.emit()

    def select_all_download_rows(self, checked: bool) -> None:
        self._rebind_download_rows()
        self._model.download_selection.select_all(checked)
        self.viewport().update()
        self.downloadSelectionChanged.emit()

    def checked_download_rows(self) -> list[GridRow]:
        self._rebind_download_rows()
        checked = self._model.download_selection.checked
        return [row for row in visible_download_rows(self._model.rows(), self.isRowHidden)
                if row.row_id in checked]

    def setRowHidden(self, row: int, hide: bool) -> None:
        if self.isRowHidden(row) == bool(hide):
            return
        super().setRowHidden(row, hide)
        self._queue_download_rebind()

    def set_view_mode(self, mode: ViewMode, hidden_keys: Optional[Set[str]] = None) -> None:
        # 视角切换时清理旧 overlay 状态：不同视角的列结构不同，沿用旧 _frozen_count
        # 会让另一视角的冻结列“漏”到当前视角里。调用方（MainWindow._v2_apply_frozen_count_for_mode）
        # 会在 set_view_mode 之后按当前视角恢复正确的冻结数量。
        self._frozen_count = 0
        self._frozen_scroll_value = 0
        self._frozen_view.hide()
        # 切换视角时退出矩阵模式,确保后续 set_rows 走静态 schema。
        self.clear_matrix_columns(refresh=False)
        self._model.set_view_mode(mode, hidden_keys)
        self._footer_model.set_view_mode(mode, hidden_keys)
        self._header.set_columns(self._model.columns())
        self._frozen_header.set_columns(self._model.columns())
        total = len(self._model.columns())
        for i in range(total):
            self.setColumnHidden(i, False)
            self._frozen_view.setColumnHidden(i, False)
        self._apply_column_widths()
        self._rebuild_frozen_scroll_plan()
        self._apply_spans()
        self._sync_frozen_view()
        self._update_footer_geometry()
        self._schedule_frozen_reconcile()  # 新视角列宽定型后再核对一次冻结区

    def set_matrix_columns(
        self,
        cols: Sequence[GridColumn],
        groups: Optional[Dict[str, GridGroup]] = None,
    ) -> None:
        """切换到多项目矩阵列结构。

        ``cols`` 由 grid_columns.build_matrix_columns() 产出;``groups`` 是矩阵
        专属的运行时组,会写入模块级 _GROUP_OVERRIDES,让 GroupedHeader 能绘
        制项目 band。Footer 也会跟着重置(矩阵模式下脚部行另行管理或留空)。
        """
        _GROUP_OVERRIDES.clear()
        if groups:
            _GROUP_OVERRIDES.update(groups)
        self._frozen_count = 0
        self._frozen_scroll_value = 0
        self._frozen_view.hide()
        self._model.set_runtime_columns(cols)
        self._footer_model.set_runtime_columns(cols)
        self._header.set_columns(self._model.columns())
        self._frozen_header.set_columns(self._model.columns())
        total = len(self._model.columns())
        for i in range(total):
            self.setColumnHidden(i, False)
            self._frozen_view.setColumnHidden(i, False)
        self._apply_column_widths()
        self._rebuild_frozen_scroll_plan()
        self._apply_spans()
        self._sync_frozen_view()
        self._update_footer_geometry()

    def clear_matrix_columns(self, *, refresh: bool = True) -> None:
        """退出矩阵模式。``refresh=False`` 仅清理 overrides,不重建模型,
        留给上层调用者再调用 set_view_mode() 一次性切回静态 schema。"""
        if not _GROUP_OVERRIDES and not self._model.matrix_mode():
            return
        _GROUP_OVERRIDES.clear()
        if refresh and self._model.matrix_mode():
            self._model.set_view_mode(self._model._mode, self._model._hidden_keys)
            self._footer_model.set_view_mode(self._model._mode, self._model._hidden_keys)
            self._header.set_columns(self._model.columns())
            self._frozen_header.set_columns(self._model.columns())
            self._apply_column_widths()

    def set_rows(self, rows: Sequence[GridRow]) -> None:
        start = time.perf_counter()
        self._model.set_rows(rows)
        self._apply_spans()
        self._sync_frozen_view()
        self._update_footer_geometry()
        self._apply_outline_visibility()
        self._schedule_frozen_reconcile()  # 行/行高定型后再核对一次冻结区
        try:
            from costflow.services import perf_log

            perf_log.write(
                f"[perf] grid.set_rows {(time.perf_counter() - start) * 1000.0:.1f}ms rows={len(rows)}"
            )
        except Exception:
            pass

    def _apply_outline_visibility(self) -> None:
        """据模型 _collapsed/_groups 算每行是否被折叠隐藏, 同步主视图+冻结列视图, 并给行号列定宽。

        快路径: 稳定无折叠态(本次/上次都无分组)直接返回, 对无折叠视图零额外开销、保持原生外观。
        大改造III B1b。"""
        self._update_corner_geometry()  # Step4/5: 据视图是否含层级行 显/隐左上角格子控件
        groups = self._model.outline_groups()
        active = bool(groups)
        if not active and not self._outline_was_active:
            return
        collapsed = getattr(self._model, "_collapsed", set()) or set()
        total = self._model.rowCount()
        hidden: Set[int] = set()
        for t in collapsed:
            rng = groups.get(t)
            if rng:
                s, e = rng
                hidden.update(range(s, e + 1))
        # 修#10 hot loop: 40k 行 × 1 = 40k 次 setRowHidden 镜像到死视角是纯浪费
        if _FROZEN_VIEW_MIRROR_OFF:
            for r in range(total):
                self.setRowHidden(r, r in hidden)
        else:
            for r in range(total):
                h = r in hidden
                self.setRowHidden(r, h)
                self._frozen_view.setRowHidden(r, h)
        self.verticalHeader().setFixedWidth(self._cc_corner_width())
        self._outline_was_active = active

    def _on_outline_toggle(self, row: int) -> None:
        """点纵向表头某行: 若是折叠开关行则切换折叠态并重算可见性; 非开关行忽略。"""
        if row not in self._model.outline_groups():
            return
        self._model.toggle_group(row)
        self._cc_row_level = 0  # 逐组手动折叠 → 非统一级别, 行级别按钮不高亮
        self._levels_by_mode[self._mode_key(self._model._mode)] = (
            0,
            self._cc_col_level,
        )
        self._persist_cc_levels()
        self._apply_outline_visibility()
        self._update_footer_geometry()
        self._update_frozen_geometry()

    def _corner_has_rows(self) -> bool:
        """该视图是否有可折叠行层级(任一行 cost_code_level>0) → 显示横排「行」按钮。"""
        return bool(any(getattr(self._model, "_levels", []) or []))

    def _corner_has_cols(self) -> bool:
        """该视图是否启用列级别(COLUMN_LEVELS_BY_MODE) → 显示竖排「列」按钮。"""
        from .grid_columns import view_has_column_levels

        return view_has_column_levels(self._model._mode)

    def _corner_active(self) -> bool:
        """左上角格子是否出现: 该视图有 行层级 或 列级别 之一即显示(否则隐藏, 别视图零变化)。"""
        return self._corner_has_rows() or self._corner_has_cols()

    def _cc_corner_width(self) -> int:
        """行号列(=左上角格子)宽度: 普通 = 大纲带+行号+留白; 科目视角下至少 ``MIN_W`` 容纳角落控件。

        ★根因根治: collapse_to_level/_apply_outline_visibility 都经此取宽, 折叠后不会把行号列
        重置回比角落格子还窄 → 竖排「列」号永远在竖线左边、不溢出到 Cost Code 列。"""
        vh = self.verticalHeader()
        strip = vh.strip_width() if hasattr(vh, "strip_width") else 0
        num_w = self.fontMetrics().horizontalAdvance(str(max(self._model.rowCount(), 1)))
        base = strip + num_w + 16
        return max(_OutlineCornerControl.MIN_W, base) if self._corner_active() else base

    def _update_corner_geometry(self) -> None:
        """科目视角(含层级行)显示左上角 Excel 式格子控件并钉在表头左上角; 其余视图隐藏。

        自托管: 加宽行号列到 ``_cc_corner_width`` 后把格子盖在行号列上方的表头角区,
        只 move/show, 不碰 viewport 边距与滚动范围 → 对其它视角零影响、对折叠滚动零副作用。
        大改造III Step4/5。"""
        corner = getattr(self, "_corner", None)
        if corner is None:
            return
        if not self._corner_active():
            corner.hide()
            return
        w = self._cc_corner_width()
        self.verticalHeader().setFixedWidth(w)  # 确保行号列 ≥ 格子宽(根因根治)
        h = self.horizontalHeader().height()
        fw = self.frameWidth()
        corner.set_axes(
            self._corner_has_rows(), self._corner_has_cols()
        )  # 多视图: 哪根轴有就显哪根
        corner.relayout(w, h)
        corner.move(fw, fw)
        corner.set_active(self._cc_row_level, self._cc_col_level)
        corner.show()
        corner.raise_()

    def collapse_to_level(self, n: int) -> None:
        """折叠到第 n 级(类 Excel 顶部 1/2/3 级别按钮): 显示 ≤n 级行、隐藏 >n 级行; n≤0=全展开。

        这是"科目层级"折叠级别按钮的底层逻辑(左上角格子横排「行」)。无任何层级行时
        为安全空操作。大改造III B1b / Step4。"""
        model = self._model
        levels = getattr(model, "_levels", []) or []
        if not any(levels):
            return
        # Step4: 记录当前折叠级别供左上角行按钮高亮(n≤0=全展开等同到最深级), 并随刷新保持。
        self._cc_row_level = int(n) if int(n) >= 1 else max(levels, default=4)
        self._levels_by_mode[self._mode_key(self._model._mode)] = (
            self._cc_row_level,
            self._cc_col_level,
        )
        groups = model.outline_groups()
        total = model.rowCount()
        n = int(n)
        # 折叠态(供 +/- 盒渲染): 层级 ≥ n 的开关行视为已折叠(其更深子行被隐藏)。
        model._collapsed = {
            t for t in groups if n >= 1 and (levels[t] if t < len(levels) else 0) >= n
        }
        model._remember_collapsed_row_ids()
        # 修#10 hot loop: 40k 行折叠时镜像调用是纯浪费
        if _FROZEN_VIEW_MIRROR_OFF:
            already_visible = self.verticalHeader().hiddenSectionCount() == 0
            for r in range(total):
                lvl = levels[r] if r < len(levels) else 0
                hide = n >= 1 and lvl > n
                if hide or not already_visible:
                    self.setRowHidden(r, hide)
        else:
            for r in range(total):
                lvl = levels[r] if r < len(levels) else 0
                h = n >= 1 and lvl > n
                self.setRowHidden(r, h)
                self._frozen_view.setRowHidden(r, h)
        model.headerDataChanged.emit(Qt.Orientation.Vertical, 0, max(0, total - 1))
        self.verticalHeader().setFixedWidth(self._cc_corner_width())
        self._outline_was_active = bool(groups)
        self._update_footer_geometry()
        self._update_frozen_geometry()
        self._update_corner_geometry()  # Step4: 同步左上角格子高亮

    @staticmethod
    def _mode_key(mode) -> str:
        """ViewMode → 稳定字符串键(供按视图记级别/列集 + JSON 持久化)。"""
        return getattr(mode, "value", str(mode))

    def apply_column_level(self, n: int) -> None:
        """横向 outline(左上角格子竖排「列」): 按第 n 级列集显示列。

        仅对「启用了列级别」的视图(科目/科目释义/费用类别…见 COLUMN_LEVELS_BY_MODE)生效, 其它视图
        空操作。n≥4 或无该级定义 = 显示全部列。按视图记忆, 随刷新由 apply_state 重套。
        大改造III Step5 + owner 2026-06-13 推广多视图。"""
        self._cc_col_level = int(n)
        from .grid_columns import column_level_keys, view_has_column_levels

        mode = self._model._mode
        self._levels_by_mode[self._mode_key(mode)] = (self._cc_row_level, self._cc_col_level)
        if not view_has_column_levels(mode):
            return
        custom = self._col_sets_by_mode.get(self._mode_key(mode)) or None
        keys = column_level_keys(mode, n, custom)
        cols = self._model.columns()
        for i, c in enumerate(cols):
            hide = keys is not None and c.key not in keys and c.key != DOWNLOAD_CHECK_KEY
            self.setColumnHidden(i, hide)
            self._footer_view.setColumnHidden(i, hide)
        visible_count = len(self._visible_logical_columns())
        self._frozen_count = max(
            0,
            min(self._frozen_count, max(visible_count - 1, 0)),
        )
        # 冻结 overlay 的列可见性完全由 _sync_frozen_view 据「最左 N 可见列」管理(不在此直接动它,
        # 否则会与冻结逻辑打架——旧 bug: overlay 冒出中间列)。
        self._update_corner_geometry()
        self._update_footer_geometry()
        self._sync_frozen_view()
        self._schedule_frozen_reconcile()  # 换列集后列宽重排 → 延后核对冻结区贴合

    # ---- 左上角格子: 行/列 级别 用户交互 + 持久化 (按视图记) -----------------------
    def _on_corner_row_level(self, n: int) -> None:
        self.collapse_to_level(n)
        self._persist_cc_levels()

    def _on_corner_col_level(self, n: int) -> None:
        self.apply_column_level(n)
        self._persist_cc_levels()

    def set_levels_state(self, levels_by_mode=None, col_sets_by_mode=None) -> None:
        """控制器恢复上次各视图的 行/列 级别 + 自定义列集(刷新前注入, 由 apply_state 套用)。

        键 = 视图字符串(ViewMode.value), 兼容 JSON 持久化。"""
        if levels_by_mode:
            out = {}
            for k, v in levels_by_mode.items():
                try:
                    out[str(k)] = (int(v[0]), int(v[1]))
                except Exception:
                    continue
            self._levels_by_mode = out
        if col_sets_by_mode:
            out2 = {}
            for k, s in col_sets_by_mode.items():
                out2[str(k)] = {int(lv): list(keys) for lv, keys in (s or {}).items() if keys}
            self._col_sets_by_mode = out2

    def set_level_persist_callback(self, cb) -> None:
        """控制器注入持久化钩子 cb(levels_by_mode, col_sets_by_mode) → 存 user_pref。"""
        self._cc_level_persist = cb

    def _persist_cc_levels(self) -> None:
        cb = getattr(self, "_cc_level_persist", None)
        if cb is None:
            return
        try:
            cb(
                {k: [r, c] for k, (r, c) in self._levels_by_mode.items()},
                {
                    k: {str(lv): keys for lv, keys in s.items()}
                    for k, s in self._col_sets_by_mode.items()
                },
            )
        except Exception:
            pass

    def _on_corner_config(self) -> None:
        """右键左上角格子 → 配置当前视图每个「列」级别(1/2/3)显示哪些列; 改完即生效 + 持久化。"""
        try:
            from .cost_code_column_level_dialog import CostCodeColumnLevelDialog
        except Exception:
            return
        mode = self._model._mode
        cur = self._col_sets_by_mode.get(self._mode_key(mode)) or {}
        dlg = CostCodeColumnLevelDialog(cur, self, mode=mode)
        if dlg.exec():
            self._col_sets_by_mode[self._mode_key(mode)] = dlg.result_sets()
            self.apply_column_level(self._cc_col_level)
            self._persist_cc_levels()

    def setSpan(self, row, column, rowSpanCount, columnSpanCount):
        super().setSpan(row, column, rowSpanCount, columnSpanCount)
        if rowSpanCount > 1 or columnSpanCount > 1:
            self._may_have_spans = True

    def clearSpans(self):
        super().clearSpans()
        self._may_have_spans = False

    def span_origin_map(self) -> dict:
        """{(r,c): (r0,c0)} —— 把被合并覆盖的格映到其合并块左上角(值所在处)。

        条10: 无合并概念的导出(CSV)逐格读 model 时, 被覆盖格底层为空 → 导出空白; 用本图把覆盖格
        取成左上角(界面靠合并显示的那个值), 实现所见即所得。Excel 导出走真合并(export_snapshot)不需此。"""
        if not self._may_have_spans:
            return {}
        origin: dict = {}
        covered: set = set()
        nrows = self._model.rowCount()
        ncols = len(self._model.columns())
        # 注意 Qt 的 rowSpan/columnSpan 对合并块内**任意**格都返回整块尺寸(覆盖格非 1)。
        # 故按从上到下、从左到右扫描: 左上角必先于其覆盖格被访问 → 已归属的覆盖格直接跳过, 不当新块。
        for r in range(nrows):
            for c in range(ncols):
                if (r, c) in covered:
                    continue
                rs = self.rowSpan(r, c)
                cs = self.columnSpan(r, c)
                if rs > 1 or cs > 1:
                    for rr in range(r, min(r + rs, nrows)):
                        for cc in range(c, min(c + cs, ncols)):
                            if (rr, cc) != (r, c):
                                origin[(rr, cc)] = (r, c)
                                covered.add((rr, cc))
        return origin

    def export_snapshot(
        self,
        sheet_name: str = "",
        language: str | None = None,
        *,
        sheet_name_key: str | None = None,
    ):
        """把当前视图渲染态整理成 ExportSheet(所见即所得): 可见列/行 + 文字/背景/前景/粗体 +
        合并(读视图实际 span) + 折叠层级(cost_code_level)/折叠隐藏(isRowHidden) + http 单元格超链接
        (流程视角原始网址)。供 services.excel_workbook_export.export_views 写出带样式 xlsx。大改造III B2b。"""
        from costflow.services.excel_workbook_export import ExportCell, ExportColumn, ExportSheet
        from costflow.services.i18n import current_language, t_for_language

        lang = language or current_language()

        def _brush_hex(v):
            if v is None:
                return None
            try:
                return v.color().name()  # QBrush → QColor → #rrggbb
            except AttributeError:
                try:
                    return v.name()  # 已是 QColor
                except AttributeError:
                    return None

        model = self._model
        cols = [column for column in model.columns() if column.key != DOWNLOAD_CHECK_KEY]
        ncols = len(cols)
        nrows = model.rowCount()
        grows = model.rows()
        out_cols = [
            ExportColumn(
                key=col.key,
                label=self._header._leaf_label_for_language(col, lang),
                width_chars=max(4.0, round((self.columnWidth(c) or col.width or 90) / 7.0, 1)),
                align=getattr(col, "align", "left"),
                group_id=str(getattr(col, "group_id", "") or ""),  # F1: 列 +/- 伸缩分组
            )
            for c, col in enumerate(cols)
        ]
        # 条10: Qt 的 rowSpan/columnSpan 对合并块内**任意**格都返回整块尺寸(非左上角也 >1) →
        # 旧版每格都 append 合并 → 重叠/越界的合并(多被 _write_sheet 的 try/except 吞掉, 脆弱)。
        # 改用 span_origin_map: 覆盖格在图里, 跳过; 只在真左上角记一次合并(并钳到表范围内)。
        covered = self.span_origin_map()
        rows_out, outline_levels, collapsed_rows, merges = [], [], [], []
        for r in range(nrows):
            grow = grows[r] if r < len(grows) else None
            cells = []
            for c in range(ncols):
                idx = model.index(r, c)
                val = model.data(idx, Qt.ItemDataRole.DisplayRole)
                val = "" if val is None else val
                font = model.data(idx, GridModel.FONT_ROLE)
                bold = bool(font.bold()) if font is not None else False
                link = (
                    val
                    if isinstance(val, str) and val.startswith(("http://", "https://"))
                    else None
                )
                cells.append(
                    ExportCell(
                        value=val,
                        bg=_brush_hex(model.data(idx, GridModel.BG_ROLE)),
                        fg=_brush_hex(model.data(idx, GridModel.FG_ROLE)),
                        bold=bold,
                        hyperlink=link,
                    )
                )
                if (r, c) not in covered:  # 只在真左上角记合并
                    rs, cs = self.rowSpan(r, c), self.columnSpan(r, c)
                    if rs > 1 or cs > 1:
                        merges.append(
                            (r, c, min(r + rs - 1, nrows - 1), min(c + cs - 1, ncols - 1))
                        )
            rows_out.append(cells)
            outline_levels.append(int(getattr(grow, "cost_code_level", 0) or 0) if grow else 0)
            collapsed_rows.append(bool(self.isRowHidden(r)))
        # 条7: 固定合计行也导出(所见即所得) —— 追加为最后一行, 列序与上表一致(按 key 取值)。
        frows = self._footer_model.rows() if self._footer_model.rowCount() else []
        if frows:
            fr = frows[0]
            fbg = getattr(fr, "background", "") or None
            fbold = getattr(fr, "cell_bold", set()) or set()
            ffg = getattr(fr, "cell_fg", {}) or {}
            fcells = []
            for c in range(ncols):
                key = cols[c].key
                v = fr.cells.get(key, "")
                if c == 0 and str(getattr(fr, "row_id", "")) == "__totals__":
                    v = t_for_language(
                        "status.current_filter_total", lang, str(v or "")
                    )
                fcells.append(
                    ExportCell(
                        value="" if v is None else v,
                        bg=fbg,
                        fg=ffg.get(key),
                        bold=key in fbold,
                    )
                )
            rows_out.append(fcells)
            outline_levels.append(0)
            collapsed_rows.append(False)
        resolved_sheet_name = (
            t_for_language(sheet_name_key, lang, sheet_name or "Sheet")
            if sheet_name_key
            else (sheet_name or "Sheet")
        )
        return ExportSheet(
            name=resolved_sheet_name,
            columns=out_cols,
            rows=rows_out,
            freeze_header_rows=1,
            merges=merges,
            outline_levels=outline_levels,
            collapsed_rows=collapsed_rows,
        )

    def set_footer_row(self, row: Optional[GridRow]) -> None:
        if row is None:
            self._footer_active = False
            self._footer_model.set_rows([])
            self._footer_view.hide()
            self._reserve_footer_band()
            self._update_frozen_geometry()
            return
        self._footer_active = True
        self._footer_model.set_rows([row])
        self._reserve_footer_band()
        self._footer_view.show()
        self._footer_view.raise_()
        self._apply_column_widths()
        self._update_footer_geometry()
        self._update_frozen_geometry()

    def _reserve_footer_band(self) -> None:
        """重设数据区底部边距: 启用合计行时保留一条 footer_total_height 的专属带,
        否则归零。只动 bottom, 保留 QTableView 为左/上行列头设置的 left/top 边距,
        避免把行号列/列头挤掉。"""
        m = self.viewportMargins()
        bottom = self._footer_total_height() if self._footer_active else 0
        if m.bottom() == bottom:
            return
        self.setViewportMargins(m.left(), m.top(), m.right(), bottom)

    def updateGeometries(self):  # type: ignore[override]
        # QTableView.updateGeometries() 会用 setViewportMargins 摆放自己的行/列头,
        # 并把 bottom 边距重置为 0 —— 这会吃掉我们为合计行预留的底部带。super() 之后
        # 立刻把带子补回, 再校正合计行几何。_in_update_geometries 防止 _reserve_footer_band
        # 内部的 setViewportMargins 再次回调本函数导致无限递归。
        if getattr(self, "_in_update_geometries", False):
            # 再入: 我们在外层补底边距时, setViewportMargins 会同步重排并回调本函数。
            # 此处什么都不做(尤其不能再调 super, 否则它又把 bottom 清零, 把刚补上的
            # 预留带吃掉)。外层已经把 super 的版面算好了, 这里直接返回即可。
            return
        # 构造期 QTableView.__init__ 会调本函数, 此时自定义 overlay(_footer_view/
        # _frozen_view)尚未建好, 直接走原生逻辑即可。
        if getattr(self, "_footer_view", None) is None:
            super().updateGeometries()
            return
        vertical_bar = self.verticalScrollBar()
        was_at_bottom = vertical_bar.maximum() > 0 and vertical_bar.value() == vertical_bar.maximum()
        self._in_update_geometries = True
        try:
            super().updateGeometries()
            if self._footer_active:
                self._reserve_footer_band()
                # super 用“满高 viewport”(bottom=0)算了纵向滚动范围, 补上底边距后
                # viewport 矮了 footer_total_height, 范围会少一截、最后一行被裁在
                # 预留带边缘。改用按像素滚动并把范围补足这段高度, 保证最后一行能
                # 完整滚到合计行之上(D10 不遮挡最后一行)。
                self._compensate_vertical_range()
                if was_at_bottom:
                    vertical_bar.setValue(vertical_bar.maximum())
        finally:
            self._in_update_geometries = False
        self._rebuild_frozen_scroll_plan()
        self._update_footer_geometry()
        self._update_frozen_geometry()

    def _compensate_vertical_range(self) -> None:
        """补足纵向滚动条范围, 抵消底部预留带导致的 viewport 变矮。

        QTableView.updateGeometries 以满高 viewport 计算纵向范围, 而我们随后用
        setViewportMargins 在底部留出 footer_total_height。按像素滚动模式下, 范围
        = 内容总高 − viewport 高; 这里把范围下限按预留带高度补足, 使滚到底时最后
        一行完整落在合计行之上, 而非被裁在预留带边缘。"""
        if self.verticalScrollMode() != QAbstractItemView.ScrollMode.ScrollPerPixel:
            return
        vbar = self.verticalScrollBar()
        extra = self._footer_total_height()
        # rangeChanged 会回调 _update_footer_geometry, 但我们已在再入保护内, 安全。
        if extra > 0 and vbar.maximum() > 0:
            vbar.setMaximum(vbar.maximum() + extra)

    def apply_state(
        self,
        *,
        rows: Sequence[GridRow],
        footer: Optional[GridRow] = None,
        mode: Optional[ViewMode] = None,
        hidden_keys: Optional[Set[str]] = None,
        matrix_columns: Optional[Sequence[GridColumn]] = None,
        matrix_groups: Optional[Dict[str, GridGroup]] = None,
        frozen_count: Optional[int] = None,
        collapsed_groups: Optional[Set[str]] = None,
    ) -> None:
        """Batch a full grid refresh into the minimum number of model resets."""
        start = time.perf_counter()
        frozen_scroll_anchor = self._capture_frozen_scroll_anchor()
        # 条7(owner): 合计行要「钉住」(不滚到底也一直可见)→ 用底部 pinned 浮层 _footer_view(M9 预留带
        # 机制), 不内嵌为末行(末行得滚到底才看见)。对齐靠 _update_footer_geometry 里的自愈: 合计带各列
        # 宽/隐藏每次都镜像主视图真实值, 与主表严丝合缝(同冻结 overlay 做法), 杜绝之前的列错位。
        if matrix_columns is not None:
            _GROUP_OVERRIDES.clear()
            if matrix_groups:
                _GROUP_OVERRIDES.update(matrix_groups)
            self._frozen_count = 0
            self._frozen_view.hide()
            self._model.set_state(rows=rows, runtime_columns=matrix_columns)
            self._footer_model.set_runtime_columns(matrix_columns)
        else:
            if mode is None:
                mode = self._model._mode
            self._frozen_count = 0
            self._frozen_view.hide()
            self.clear_matrix_columns(refresh=False)
            self._model.set_state(rows=rows, mode=mode, hidden_keys=hidden_keys)
            self._footer_model.set_view_mode(mode, hidden_keys)
        self._header.set_columns(self._model.columns())
        self._frozen_header.set_columns(self._model.columns())
        if collapsed_groups is not None:
            self.set_collapsed_groups(collapsed_groups)
        total = len(self._model.columns())
        for i in range(total):
            self.setColumnHidden(i, False)
            self._frozen_view.setColumnHidden(i, False)
        if frozen_count is not None:
            self._frozen_count = max(0, min(int(frozen_count), max(total - 1, 0)))
        self.set_footer_row(footer)  # 条7: 钉住的底部合计浮层(自愈对齐, 不滚到底也可见)
        self._apply_column_widths()
        self._apply_spans()
        self._sync_frozen_view()
        self._update_footer_geometry()
        self._apply_outline_visibility()
        # Step4/5 + 多视图(owner 2026-06-13): 按视图恢复上次的 行/列 级别(刷新会重置行列可见性,
        # 这里重套; 不持久化)。仅对启用了 行层级 或 列级别 的视图生效, 别视图零变化。
        if not self._model.matrix_mode():
            row_lv, col_lv = self._levels_by_mode.get(self._mode_key(self._model._mode), (4, 4))
            self._cc_row_level, self._cc_col_level = row_lv, col_lv
            if self._corner_has_cols():
                self.apply_column_level(col_lv)
            if self._corner_has_rows() and 1 <= int(row_lv or 0) <= 4:
                self.collapse_to_level(row_lv)
        self._restore_frozen_scroll_anchor(frozen_scroll_anchor)
        try:
            from costflow.services import perf_log

            perf_log.write(
                f"[perf] grid.apply_state {(time.perf_counter() - start) * 1000.0:.1f}ms rows={len(rows)}"
            )
        except Exception:
            pass

    def apply_authoritative_rows(
        self,
        *,
        rows: Sequence[GridRow],
        mode: ViewMode,
        hidden_keys: set[str] | None = None,
        flat_layout: bool = False,
        footer: GridRow | None = None,
        frozen_count: int | None = None,
        collapsed_groups: set[str] | None = None,
        columns: Sequence[GridColumn] | None = None,
    ) -> None:
        """Atomically publish a cloud snapshot without legacy layout storms.

        ``footer`` is already derived from the verified authoritative rows by
        the cloud controller.  The grid only pins and exports that exact row;
        it never computes a second financial total.
        """
        frozen_scroll_anchor = self._capture_frozen_scroll_anchor()
        target_columns = list(columns) if columns is not None else visible_columns(mode, set(hidden_keys or ()))
        target_frozen_count = (
            self._frozen_count if frozen_count is None else int(frozen_count)
        )
        target_frozen_count = max(
            0,
            min(target_frozen_count, max(len(target_columns) - 1, 0)),
        )
        target_keys = [column.key for column in target_columns]
        current_keys = [column.key for column in self._model._cols]
        footer_keys = [column.key for column in self._footer_model._cols]
        if (self._footer_model._mode != mode or footer_keys != target_keys
                or columns is not None and self._footer_model._cols != target_columns):
            # The pinned footer is a second model over the same presentation
            # contract.  Switching only the main model leaves the footer on
            # the previous view's keys, so verified totals exist in GridRow
            # but render as an empty/misaligned band (and frozen painting then
            # repeats that stale schema).  Rebind the footer before publishing
            # its row so both surfaces resolve identical canonical keys.
            if columns is None:
                self._footer_model.set_view_mode(mode, set(hidden_keys or ()))
            else:
                self._footer_model.set_state(rows=self._footer_model.rows(), mode=mode,
                    hidden_keys=set(hidden_keys or ()), authoritative_columns=columns)
        same_schema = (
            not self._model.matrix_mode()
            and self._model._mode == mode
            and current_keys == target_keys
            and (columns is None or self._model._cols == target_columns)
        )
        current_rows = self._model._rows
        same_flat_rows = (
            same_schema
            and flat_layout
            and bool(getattr(self, "_authoritative_flat_layout", False))
            and target_frozen_count == 0
            and len(current_rows) == len(rows)
        )
        if same_flat_rows:
            current_index = self.currentIndex()
            current_row_id = ""
            current_column = -1
            if current_index.isValid() and current_index.row() < len(current_rows):
                current_row_id = current_rows[current_index.row()].row_id
                current_column = current_index.column()
            self._model.replace_flat_rows(rows)
            if current_row_id:
                self.clearSelection()
                replacement_row = next(
                    (
                        index
                        for index, row in enumerate(rows)
                        if row.row_id == current_row_id
                    ),
                    -1,
                )
                if replacement_row >= 0:
                    self.setCurrentIndex(
                        self._model.index(
                            replacement_row,
                            min(current_column, len(self._model._cols) - 1),
                        )
                    )
                else:
                    self.setCurrentIndex(QModelIndex())
            if rows and self._model._cols:
                first_visible = self.rowAt(0)
                last_visible = self.rowAt(max(0, self.viewport().height() - 1))
                first_visible = max(0, first_visible)
                if last_visible < first_visible:
                    visible_rows = max(
                        1,
                        self.viewport().height()
                        // max(1, self.verticalHeader().defaultSectionSize()),
                    )
                    last_visible = min(len(rows) - 1, first_visible + visible_rows)
                self._model.dataChanged.emit(
                    self._model.index(first_visible, 0),
                    self._model.index(last_visible, len(self._model._cols) - 1),
                )
            self.viewport().update()
            self._outline_was_active = False
            if collapsed_groups is not None:
                self.set_collapsed_groups(collapsed_groups)
            self.set_footer_row(footer)
            return
        self.setUpdatesEnabled(False)
        try:
            self._frozen_view.hide()
            if same_schema:
                self._model.set_rows(rows)
            else:
                _GROUP_OVERRIDES.clear()
                self._model.set_state(
                    rows=rows,
                    mode=mode,
                    hidden_keys=set(hidden_keys or ()),
                    authoritative_columns=columns,
                )
                self._header.set_columns(self._model.columns())
                self._frozen_header.set_columns(self._model.columns())
                zoom = getattr(self, "_zoom", 1.0)
                for index, column in enumerate(self._model._cols):
                    if self.isColumnHidden(index):
                        self.setColumnHidden(index, False)
                    width = (
                        column.width
                        if zoom == 1.0
                        else max(1, round(column.width * zoom))
                    )
                    if self.columnWidth(index) != width:
                        self.setColumnWidth(index, width)
            self._frozen_count = target_frozen_count
            if collapsed_groups is not None:
                self.set_collapsed_groups(collapsed_groups)
            self.set_footer_row(footer)
            # The span pass clears the previous layout and reads per-row
            # overrides only inside a contiguous, nonempty merge group.
            self._apply_spans()
            mode_key = self._mode_key(mode)
            row_level, column_level = self._levels_by_mode.get(mode_key, (4, 4))
            self._cc_row_level = row_level
            self._cc_col_level = column_level
            has_outline = self._corner_has_rows()
            restore_level = has_outline and 1 <= int(row_level or 0) <= 4
            if has_outline and not restore_level:
                # Manual folds use the retained identity-bound collapsed set.
                # A saved level below applies its final visibility itself; do
                # not walk every row once here and then immediately overwrite it.
                self._apply_outline_visibility()
            elif not has_outline:
                self._outline_was_active = False
            if self._corner_has_cols():
                self.apply_column_level(column_level)
            if restore_level:
                self.collapse_to_level(row_level)
            self._sync_frozen_view()
            self._update_footer_geometry()
            self._restore_frozen_scroll_anchor(frozen_scroll_anchor)
        finally:
            self.setUpdatesEnabled(True)
        self._authoritative_flat_layout = bool(flat_layout)

    def append_authoritative_rows(
        self,
        *,
        rows: Sequence[GridRow],
        footer: GridRow | None = None,
    ) -> None:
        """Append one verified flat authority page without a full-grid recompute."""
        if not bool(getattr(self, "_authoritative_flat_layout", False)):
            raise ValueError("authoritative row paging requires a flat grid layout")
        if any(
            row.merge_group
            or row.shared_columns
            or row.span_overrides
            or int(getattr(row, "cost_code_level", 0) or 0)
            for row in rows
        ):
            raise ValueError("authoritative row page is not flat")
        self._model.append_flat_rows(rows)
        self.set_footer_row(footer)
        self._update_footer_geometry()

    def patch_authoritative_rows(self, *, rows: Sequence[GridRow]) -> None:
        """Apply a verified same-shape authority delta without a full repaint."""

        if not bool(getattr(self, "_authoritative_flat_layout", False)):
            raise ValueError("authoritative row delta requires a flat grid layout")
        if any(
            row.merge_group
            or row.shared_columns
            or row.span_overrides
            or int(getattr(row, "cost_code_level", 0) or 0)
            for row in rows
        ):
            raise ValueError("authoritative row delta is not flat")
        self._model.replace_flat_rows_by_id(rows)

    def reconcile_authoritative_rows(self, *, rows: Sequence[GridRow], footer: GridRow | None = None) -> None:
        """Apply verified ordering/roles while retaining the current column schema."""
        incoming = list(rows)
        anchor = self._capture_frozen_scroll_anchor()
        vertical = self.verticalScrollBar().value()
        self.setUpdatesEnabled(False)
        try:
            self._model.reconcile_authoritative_rows(incoming)
            self._apply_spans()
            self._apply_outline_visibility()
            self.set_footer_row(footer)
            self._update_footer_geometry()
            self._restore_frozen_scroll_anchor(anchor)
            self.verticalScrollBar().setValue(vertical)
        finally:
            self.setUpdatesEnabled(True)

    def set_marked_header_keys(self, keys: Set[str]) -> None:
        self._header.set_marked_keys(set(keys or ()))
        self._frozen_header.set_marked_keys(set(keys or ()))

    def set_collapsed_groups(self, group_ids: Set[str]) -> None:
        """同步两个表头的折叠状态，仅影响 +/- 图标显示；
        真正的列可见性由调用方更新 hidden_keys 并触发 set_view_mode/set_rows。"""
        self._header.set_collapsed_groups(set(group_ids or ()))
        self._frozen_header.set_collapsed_groups(set(group_ids or ()))

    def mark_retry(self, row_ids: Set[str]) -> None:
        self._model.mark_retry(row_ids)

    def grid_model(self) -> GridModel:
        return self._model

    def commit_active_editor(self) -> None:
        """Submit an open editor before navigation discards its model/index."""
        if self.state() != QAbstractItemView.State.EditingState:
            return
        editor = self.indexWidget(self.currentIndex())
        if editor is None:
            return
        # Use the delegate and normal cellEdited path while the old view's
        # authority metadata is still current. This does not bypass validation
        # or treat the local text as a successful server write.
        self.commitData(editor)
        if (self.state() == QAbstractItemView.State.EditingState
                and self.indexWidget(self.currentIndex()) is editor):
            self.closeEditor(editor, QAbstractItemDelegate.EndEditHint.NoHint)

    def retranslate_headers(self) -> None:
        """Redraw stable key-based grid headers after a language change."""
        try:
            from costflow.services.i18n import current_language

            frows = self._footer_model.rows() if self._footer_model.rowCount() else []
            fcols = self._footer_model.columns() if self._footer_model.rowCount() else []
            if frows and fcols:
                first_key = getattr(fcols[0], "key", "")
                if first_key:
                    frows[0].cells[first_key] = _ui_t_for_language(
                        "status.current_filter_total", current_language()
                    )
                    self._footer_model.dataChanged.emit(
                        self._footer_model.index(0, 0),
                        self._footer_model.index(0, 0),
                        [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole],
                    )
        except Exception:
            pass
        try:
            corner = getattr(self, "_corner", None)
            if corner is not None and hasattr(corner, "retranslate"):
                corner.retranslate()
        except Exception:
            pass
        for view in (self, self._frozen_view):
            try:
                view.horizontalHeader().viewport().update()
                view.viewport().update()
            except Exception:  # noqa: BLE001
                pass

    def set_admin_edit_all(self, enabled: bool) -> None:
        """② 管理员放开数据列编辑（转发给内部 model）。"""
        self._model.set_admin_edit_all(enabled)

    # ---- freeze API -------------------------------------------------------
    def set_frozen_count(self, n: int) -> None:
        """Freeze the first ``n`` visible leaf columns on the left. Pass 0 to unfreeze.

        单控件原地绘制(owner 2026-06-20): 不再有第二个 overlay 表格——冻结列在 paintEvent 里以固定 x
        重画。本方法只更新冻结数 + 表头冻结列 + 触发重绘, 无几何同步, 故再无「白裂缝」。"""
        visible_count = len(self._visible_logical_columns())
        n = max(0, min(int(n), max(visible_count - 1, 0)))
        self._frozen_count = n
        if n > 0:
            # A horizontal offset from the pre-freeze/pre-view layout leaves
            # the first scrollable column underneath the painted frozen strip;
            # only its tail remains visible and the group header looks shifted.
            # Start the scrollable pane at its first column.  This is local
            # presentation geometry only and performs no cloud read or write.
            self._frozen_scroll_value = 0
            self._set_hscroll_value(0)
        self._refresh_frozen()

    def _refresh_frozen(self) -> None:
        """按当前冻结数 + 可见列, 更新表头冻结列并触发主体/合计行重绘。退役的旧 overlay 永久隐藏。"""
        cols = self._frozen_logical_columns() if self._frozen_count > 0 else []
        try:
            self._header.set_frozen_cols(cols)
        except RuntimeError:
            return
        # 退役旧叠加层(单控件方案不用): 永久隐藏, 残留连接因隐藏而无害(安全回退留存)。
        try:
            self._frozen_view.hide()
            ffv = getattr(self, "_frozen_footer_view", None)
            if ffv is not None:
                ffv.hide()
        except RuntimeError:
            pass
        self._rebuild_frozen_scroll_plan()
        self.viewport().update()
        fv = getattr(self, "_footer_view", None)
        if fv is not None:
            try:
                fv.viewport().update()
            except RuntimeError:
                pass

    def paintEvent(self, event):  # type: ignore[override]
        super().paintEvent(event)
        # 单控件冻结: 主体绘制后, 把最左 N 个冻结列在固定 x 原地重画(盖住横滚后滚走的内容, 无裂缝)。
        if self._frozen_count > 0:
            cols = self._frozen_logical_columns()
            if cols and len(cols) < len(self._visible_logical_columns()):
                paint_frozen_columns(self, cols, 0, exposed=event.rect())

    def keyPressEvent(self, event):  # type: ignore[override]
        # bug2(owner 2026-06-23): Excel 式 —— 选中单元格按 Delete/Backspace 清空该格。
        # 清空走与编辑同一条链路(setData→cellEdited→控制器), 故各列各自正确处理"置空"
        # (如「归属合同」置空 = 强制无合同, 软件不再自动识别填回; 见 _v2_save_attributed_contract)。
        # 只清**当前格**(单格): 每次编辑会触发全量重算刷新、替换行集, 多格循环会读到陈旧 index → 不安全。
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            ix = self.currentIndex()
            if ix.isValid() and self._model.setData(ix, "", Qt.ItemDataRole.EditRole):
                event.accept()
                return
        super().keyPressEvent(event)

    def scrollContentsBy(self, dx, dy):  # type: ignore[override]
        super().scrollContentsBy(dx, dy)
        if dx and self._frozen_count > 0:
            self.viewport().update()  # 横滚后整刷, 冻结列重画在固定位置(否则随内容滚走)。
            # ★横滚后表头错乱根治: Qt `QHeaderView::setOffset` 用 `viewport->scroll(dx,0)` 位拷贝
            #   平移已绘像素, 只对新暴露的右缘条发 paintEvent → 固定 x=[0, frozen_w) 那段冻结表头
            #   像素被位拷走、不在重画区里, 显成 "陈旧滚走的内容"(owner 报「横向拖拽时候表头出现
            #   错乱」)。强制整刷头部 viewport, 让 GroupedHeader.paintEvent → _paint_frozen_region
            #   在固定 x 整段重画(与主体冻结带同口径, 横滚也不再错位)。
            self.horizontalHeader().viewport().update()

    def indexAt(self, point):  # type: ignore[override]
        """命中测试: 落在固定冻结带内的点映射回对应冻结单元格(否则会命中被滚到该位置的别列)。"""
        if self._frozen_count > 0:
            cols = self._frozen_logical_columns()
            if cols and len(cols) < len(self._visible_logical_columns()):
                x = 0
                fw = sum(self.columnWidth(c) for c in cols)
                if 0 <= point.x() < fw:
                    r = self.rowAt(point.y())
                    if r >= 0:
                        for c in cols:
                            w = self.columnWidth(c)
                            if x <= point.x() < x + w:
                                return _table_span_origin(self, self._model.index(r, c))
                            x += w
        return super().indexAt(point)

    def frozen_cell_rect(self, index) -> Optional[QRect]:
        """冻结列单元格的**固定**(viewport 坐标, 不随横滚)矩形; 非冻结列返回 ``None``。供编辑器定位。"""
        if self._frozen_count <= 0 or not index.isValid():
            return None
        cols = self._frozen_logical_columns()
        c = index.column()
        if c not in cols or len(cols) >= len(self._visible_logical_columns()):
            return None
        return _fixed_frozen_cell_rect(self, index, cols)

    def frozen_count(self) -> int:
        return self._frozen_count

    def freeze_at_current(self) -> int:
        """冻结到当前列(Excel「冻结到所选列」): 冻结当前列及其左侧所有「可见」列。返回冻结列数。

        ★按可见列计数(非逻辑列), 故有隐藏列/列集时, 冻结数 = 用户实际看到的列数, 不会偏。"""
        ix = self.currentIndex()
        if not ix.isValid():
            self.set_frozen_count(0)
            return 0
        cur = ix.column()
        n = sum(1 for i in self._visible_logical_columns() if i <= cur)
        self.set_frozen_count(n)
        return self._frozen_count

    def _set_hscroll_value(self, value: int) -> None:
        self._frozen_scroll_guard = True
        try:
            self.horizontalScrollBar().setValue(int(value))
        finally:
            self._frozen_scroll_guard = False

    def _capture_frozen_scroll_anchor(self) -> dict[str, object] | None:
        """Capture the frozen pane by column identity before a local repaint.

        A model reset can clamp Qt's pixel scrollbar to zero even when the view,
        schema, and freeze identity are unchanged.  Keeping the first visible
        scrollable column (plus an offset for an over-wide final column) makes
        filter/sort/outline/column-layout repaints presentation-only instead of
        appearing to undo the user's layout.
        """

        columns = self._model.columns()
        visible = self._visible_logical_columns()
        frozen = visible[: max(0, self._frozen_count)]
        scrollable = visible[len(frozen) :]
        if self._frozen_count <= 0 or not scrollable:
            return None
        value = max(0, int(self.horizontalScrollBar().value()))
        offset = 0
        anchor_position = 0
        intra_column_offset = 0
        for position, column in enumerate(scrollable):
            width = max(1, int(self.columnWidth(column)))
            if value < offset + width or position == len(scrollable) - 1:
                anchor_position = position
                intra_column_offset = max(0, value - offset)
                break
            offset += width
        return {
            "mode": self._mode_key(self._model._mode),
            "schema": tuple(column.key for column in columns),
            "frozen_keys": tuple(columns[column].key for column in frozen),
            "scrollable_keys": tuple(columns[column].key for column in scrollable),
            "anchor_key": columns[scrollable[anchor_position]].key,
            "anchor_position": anchor_position,
            "intra_column_offset": intra_column_offset,
        }

    def _restore_frozen_scroll_anchor(self, anchor: dict[str, object] | None) -> None:
        """Restore a same-view frozen scroll anchor after rows/layout repaint."""

        self._rebuild_frozen_scroll_plan()
        if self._frozen_count <= 0:
            return
        columns = self._model.columns()
        visible = self._visible_logical_columns()
        frozen = visible[: max(0, self._frozen_count)]
        scrollable = visible[len(frozen) :]
        same_identity = bool(anchor) and (
            anchor.get("mode") == self._mode_key(self._model._mode)
            and anchor.get("frozen_keys") == tuple(columns[column].key for column in frozen)
        )
        if not same_identity or not scrollable:
            self._frozen_scroll_value = 0
            self._set_hscroll_value(0)
            self._sync_footer_hscroll()
            return

        current_by_key = {columns[column].key: column for column in scrollable}
        anchor_key = str(anchor.get("anchor_key") or "")
        chosen_key = anchor_key if anchor_key in current_by_key else ""
        if not chosen_key:
            old_keys = tuple(str(key) for key in anchor.get("scrollable_keys", ()))
            old_position = max(0, int(anchor.get("anchor_position") or 0))
            candidates = old_keys[old_position:] + tuple(reversed(old_keys[:old_position]))
            chosen_key = next((key for key in candidates if key in current_by_key), "")
        if not chosen_key:
            self._frozen_scroll_value = 0
            self._set_hscroll_value(0)
            self._sync_footer_hscroll()
            return

        chosen_column = current_by_key[chosen_key]
        target = 0
        for column in scrollable:
            if column == chosen_column:
                break
            target += max(0, int(self.columnWidth(column)))
        if chosen_key == anchor_key:
            target += min(
                max(0, int(anchor.get("intra_column_offset") or 0)),
                max(0, int(self.columnWidth(chosen_column)) - 1),
            )
        maximum = int(self.horizontalScrollBar().maximum())
        target = max(0, min(target, maximum))
        self._frozen_scroll_value = target
        self._set_hscroll_value(target)
        self._sync_footer_hscroll()

    def _sync_footer_hscroll(self) -> None:
        footer = getattr(self, "_footer_view", None)
        if footer is None:
            return
        source = self.horizontalScrollBar()
        target = footer.horizontalScrollBar()
        footer._frozen_scroll_guard = True
        try:
            target.setRange(source.minimum(), source.maximum())
            target.setPageStep(source.pageStep())
            target.setSingleStep(source.singleStep())
            target.setValue(source.value())
            footer._frozen_scroll_value = source.value()
            footer._frozen_scroll_boundaries = self._frozen_scroll_boundaries
        finally:
            footer._frozen_scroll_guard = False

    def _rebuild_frozen_scroll_plan(self) -> None:
        if not hasattr(self, "_frozen_scroll_guard"):
            return
        bar = self.horizontalScrollBar()
        current = int(bar.value())
        self._frozen_scroll_guard = True
        try:
            if self._frozen_count <= 0:
                natural = max(
                    0,
                    sum(
                        max(0, int(self.columnWidth(column)))
                        for column in self._visible_logical_columns()
                    )
                    - max(1, int(self.viewport().width())),
                )
                self._frozen_scroll_boundaries = (0, natural) if natural else (0,)
                bar.setRange(0, natural)
                bar.setPageStep(max(1, int(self.viewport().width())))
                target = max(0, min(current, natural))
            else:
                boundaries, maximum, page_step = _frozen_scroll_plan(
                    self,
                    self._frozen_logical_columns(),
                    self._visible_logical_columns(),
                )
                self._frozen_scroll_boundaries = boundaries
                bar.setRange(0, maximum)
                bar.setPageStep(page_step)
                target = max(0, min(current, maximum))
            bar.setValue(target)
            self._frozen_scroll_value = target
        finally:
            self._frozen_scroll_guard = False
        self._sync_footer_hscroll()

    def _on_hscroll(self, raw_value: int) -> None:
        """Preserve continuous pixel scrolling beside the fixed frozen strip."""

        if self._frozen_scroll_guard:
            return
        value = int(raw_value)
        self._frozen_scroll_value = value
        self._sync_footer_hscroll()
        self.viewport().update()
        self.horizontalHeader().viewport().update()
        footer = getattr(self, "_footer_view", None)
        if footer is not None:
            footer.viewport().update()

    def _schedule_frozen_reconcile(self) -> None:
        """把冻结 overlay 的完整核对推迟到本轮 Qt 布局结束后再做一次(去重避免重复排队)。

        ★切视角 / 换列集 / 列宽批量变化(自动调宽、伸缩)时, 立即核对会读到「尚未定型」的列宽,
        overlay 就按错的宽度摆 → 直到下次交互才纠正(owner 报「切视角/调列宽偶尔错乱」的时序根因)。
        延后到事件循环空闲(singleShot 0)再核对, 此时 Qt 已完成布局, 列宽是最终值, 一次摆正。"""
        if self._frozen_reconcile_pending:
            return
        self._frozen_reconcile_pending = True
        QTimer.singleShot(0, self._reconcile_frozen_overlays)

    def _reconcile_frozen_overlays(self) -> None:
        """延后核对的落地: 用主视图当前**真实**列宽/行高重新对齐冻结 overlay 与合计带。"""
        self._frozen_reconcile_pending = False
        try:
            if self._frozen_count > 0:
                self._sync_frozen_view()
            self._rebuild_frozen_scroll_plan()
            self._update_footer_geometry()
        except RuntimeError:
            # 延后回调可能在控件已销毁后才触发(测试/关闭期), 底层 C++ 对象没了 → 安全忽略。
            pass

    # ---- copy / paste ----------------------------------------------------
    def copy_selection(self) -> None:
        sel = self.selectionModel().selectedIndexes()
        if not sel:
            return
        from costflow.services.grid_clipboard import build_clipboard_payload

        selected = {
            (ix.row(), ix.column()): str(
                self._model.data(ix, Qt.ItemDataRole.DisplayRole) or ""
            )
            for ix in sel
        }
        payload = build_clipboard_payload(
            selected=selected,
            rows=sorted({row for row, _column in selected}),
            columns=sorted({column for _row, column in selected}),
            span_origins=self.span_origin_map(),
        )
        mime = QMimeData()
        mime.setText(payload.text)
        mime.setHtml(payload.html)
        QApplication.clipboard().setMimeData(mime)

    def paste_clipboard(self) -> None:
        ix = self.currentIndex()
        if not ix.isValid():
            return
        text = QApplication.clipboard().text() or ""
        rows = [line.split("\t") for line in text.splitlines()]
        if not rows:
            return
        if self._model._cols[ix.column()].key == "recognized_cost_code":
            self._paste_cost_codes(ix, rows)
            return
        edits = []
        for dr, line in enumerate(rows):
            for dc, val in enumerate(line):
                tgt = self._model.index(ix.row() + dr, ix.column() + dc)
                if not tgt.isValid():
                    continue
                if self._model.flags(tgt) & Qt.ItemFlag.ItemIsEditable:
                    edits.append((tgt, val))
        self.apply_cell_edits(edits)

    def _paste_cost_codes(self, anchor, rows) -> None:
        """Keep Excel's row order within the visible surface and commit once."""
        from PyQt6.QtWidgets import QMessageBox

        from costflow.services.cost_code_utils import explicit_cost_code

        visible = [row for row in range(anchor.row(), self._model.rowCount()) if not self.isRowHidden(row)]
        targets = [self._model.index(row, anchor.column()) for row in visible[:len(rows)]]
        if any(len(row) != 1 for row in rows) or len(targets) != len(rows) or any(
            not self._model.flags(index) & Qt.ItemFlag.ItemIsEditable for index in targets
        ):
            QMessageBox.warning(self, _ui_t("grid.paste_codes.title"), _ui_t("grid.paste_codes.range_invalid"))
            return
        self.apply_cell_edits([(index, explicit_cost_code(row[0]) or row[0].strip())
                               for index, row in zip(targets, rows, strict=True)])

    def apply_cell_edits(self, edits) -> int:
        """Collect a user action before any cloud write or optimistic repaint."""
        editable = [(index, value) for index, value in edits
                    if index.isValid() and self._model.flags(index) & Qt.ItemFlag.ItemIsEditable]
        cloud = any(self._model._rows[index.row()].raw_cells.get("__cloud_authoritative")
                    for index, _value in editable)
        if not cloud:
            return sum(bool(self._model.setData(index, value, Qt.ItemDataRole.EditRole)) for index, value in editable)
        changes = []
        for index, value in editable:
            row, column = self._model._rows[index.row()], self._model._cols[index.column()]
            old = str(row.semantic_edit_values.get(column.key, row.cells.get(column.key, "")) or "")
            new = str(value.semantic_value or "") if isinstance(value, GridChoice) else str(value if value is not None else "")
            if old != new:
                changes.append((row.row_id, column.key, old, new))
        if changes:
            if not self.receivers(self.cellsEdited):
                from PyQt6.QtWidgets import QMessageBox

                QMessageBox.warning(self, _ui_t("undo_history.title"), _ui_t("status.cloud.mutation_contract_missing"))
                return 0
            self.cellsEdited.emit(tuple(changes))
        return len(changes)

    # ---- internals --------------------------------------------------------
    def _apply_column_widths(self) -> None:
        z = getattr(self, "_zoom", 1.0)
        # 修#10: 用 _cols 直接引用替 columns() 的 list() 拷贝
        cols = self._model._cols  # type: ignore[attr-defined]
        skip_frozen = _FROZEN_VIEW_MIRROR_OFF
        for i, c in enumerate(cols):
            w = c.width if z == 1.0 else max(1, round(c.width * z))  # 缩放只在渲染期, 不改列谱
            self.setColumnWidth(i, w)
            if not skip_frozen:
                self._frozen_view.setColumnWidth(i, w)  # 修#10: 死视角, 默认跳过
            self._footer_view.setColumnWidth(i, w)
        if self._footer_model.rowCount():
            self._footer_view.setRowHeight(0, self._footer_height)

    def _footer_total_height(self) -> int:
        return self._footer_height + 3

    def _apply_spans(self) -> None:
        # Clear all spans first
        self.clearSpans()
        # 修#10: _frozen_view 死视角, 跳过镜像 (flag=0 退回老行为)
        if not _FROZEN_VIEW_MIRROR_OFF:
            self._frozen_view.clearSpans()
        # 修#10: 用 _model._rows / ._cols 直接引用替 rows()/columns() 的 list() 拷贝
        # 跨私有边界优化 — Grid 拥有 self._model, 这里只读不写, 不会破坏 model 封装
        cols = self._model._cols  # type: ignore[attr-defined]
        rows = self._model._rows  # type: ignore[attr-defined]
        if not rows or not cols or (isinstance(rows, FlowGroupedRows) and not rows.has_merge_groups()):
            return
        # 竖向合并: 同 merge_group 的连续行为一"块"。
        #  * shared_columns 里的列 → 跨整块合并(原行为);
        #  * 动态成本大改造 M6/D9: 不在 shared_columns、但出现在块内某行 span_overrides 的列 →
        #    按 span_overrides[key] 的子组 id 把块内"连续同 id"行各自合并。
        i = 0
        while i < len(rows):
            base = rows[i]
            mg = base.merge_group
            if not mg:
                i += 1
                continue
            j = i + 1
            while j < len(rows) and rows[j].merge_group == mg:
                j += 1
            if j - i > 1:
                shared = base.shared_columns or set()
                override_keys: Set[str] = set()
                for r in rows[i:j]:
                    override_keys.update(getattr(r, "span_overrides", None) or {})
                for col_idx, c in enumerate(cols):
                    if c.key in shared:
                        self.setSpan(i, col_idx, j - i, 1)
                        # 修#10: 死视角不镜像 setSpan
                        if not _FROZEN_VIEW_MIRROR_OFF:
                            self._frozen_view.setSpan(i, col_idx, j - i, 1)
                    elif c.key in override_keys:
                        self._apply_sub_spans(rows, i, j, col_idx, c.key)
            i = j

    def _apply_sub_spans(self, rows, lo: int, hi: int, col_idx: int, key: str) -> None:
        """块 [lo,hi) 内按各行 ``span_overrides[key]`` 的子组 id 把"连续同 id"行各自合并(M6/D9)。"""
        k = lo
        while k < hi:
            sub = (getattr(rows[k], "span_overrides", None) or {}).get(key)
            if not sub:
                k += 1
                continue
            m = k + 1
            while m < hi and (getattr(rows[m], "span_overrides", None) or {}).get(key) == sub:
                m += 1
            if m - k > 1:
                self.setSpan(k, col_idx, m - k, 1)
                # 修#10: 死视角不镜像 setSpan
                if not _FROZEN_VIEW_MIRROR_OFF:
                    self._frozen_view.setSpan(k, col_idx, m - k, 1)
            k = m

    def _visible_logical_columns(self) -> List[int]:
        """主视图当前「看得见」(未被 setColumnHidden)的列逻辑索引, 按显示顺序。

        注: 手动「隐藏非关键列」(hidden_keys)的列根本不在 model.columns() 里(见
        grid_columns.visible_columns), 故此处只剩 列集(apply_column_level)/折叠 隐藏的列被排除。"""
        return [i for i in range(len(self._model.columns())) if not self.isColumnHidden(i)]

    def _frozen_logical_columns(self) -> List[int]:
        """要冻结的列 = 前 ``frozen_count`` 个「可见」列(Excel 语义: 冻结左侧 N 列 = 前 N 个看得见的列)。

        ★这是冻结 bug 根治的核心: 按「可见列」而非「逻辑列 0..n-1」取, 故隐藏/列集切换后,
        冻结的永远是用户看到的最左 N 列, 不会冒出中间的列。"""
        return self._visible_logical_columns()[: max(0, self._frozen_count)]

    def _sync_frozen_view(self) -> None:
        """单控件冻结(owner 2026-06-20): 旧「同步第二个 overlay」改为更新表头冻结列 + 触发原地重绘。

        历代 callers(set_view_mode 后恢复 / showEvent 总保险 / 延后核对)继续调本名, 行为换成单控件刷新。"""
        self._refresh_frozen()

    def _update_frozen_geometry(self) -> None:
        # 单控件: 无第二个 overlay 的几何可摆。仅确保表头冻结列与当前可见列一致 + 触发重绘
        # (列宽/列集/折叠变化后自愈), 由 paintEvent 原地把冻结列画在固定位置。
        if self._frozen_count <= 0:
            return
        try:
            self._header.set_frozen_cols(self._frozen_logical_columns())
        except RuntimeError:
            return
        self.viewport().update()

    def _on_section_resized(self, logical_index: int, _old: int, new_size: int) -> None:
        # Mirror column widths into the frozen view and refresh its width.
        self._frozen_view.setColumnWidth(logical_index, new_size)
        self._footer_view.setColumnWidth(logical_index, new_size)
        self._update_frozen_geometry()
        self._update_footer_geometry()
        # 自动调宽/伸缩会连发多列 resize 信号, 单次立即核对可能落在中途态; 延后一次最终核对兜底。
        self._schedule_frozen_reconcile()

    def _on_frozen_section_resized(self, logical_index: int, _old: int, new_size: int) -> None:
        """用户在冻结区(overlay)拖动列分隔线时, 把列宽同步回主视图(及 footer), 保持三视图一致。

        ★只镜像「冻结(可见)列」且新宽>0 的拖动。**绝不镜像 new_size==0**: overlay 隐藏非冻结列
        (_sync_frozen_view 的 setColumnHidden)在 Qt 里会发 sectionResized(idx, old, 0), 若把这个 0
        回写主视图, 会把所有非冻结列宽清零 → 右侧整片空白(owner 报「冻结后右边空白」的真因, 本函数
        引入的回归, 在此堵死)。非冻结列的 resize 也一律不镜像。
        防递归: 仅当主视图该列宽与新值不同才回写。"""
        if new_size <= 0:
            return
        if logical_index not in set(self._frozen_logical_columns()):
            return
        if self.columnWidth(logical_index) != new_size:
            self.setColumnWidth(logical_index, new_size)

    def _on_row_resized(self, logical_index: int, _old: int, new_size: int) -> None:
        self._frozen_view.setRowHeight(logical_index, new_size)

    def resizeEvent(self, event):  # type: ignore[override]
        super().resizeEvent(event)
        self._update_frozen_geometry()
        self._update_footer_geometry()
        self._update_corner_geometry()  # Step4/5: 重定位左上角格子控件

    # ---- 视角内缩放(owner 2026-06-20): Ctrl+滚轮 Excel 式放大/缩小本视角 ----------------
    def wheelEvent(self, event):  # type: ignore[override]
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            d = event.angleDelta().y()
            if d != 0:
                self.set_zoom(self._zoom * (1.1 if d > 0 else 1 / 1.1))
                event.accept()
                return
        # Qt can move the existing pixels only for integral device-pixel offsets.
        # Keep precise touchpad input and the first/last scrollbar positions exact.
        quantum = self.viewport().devicePixelRatioF().as_integer_ratio()[1]
        if (self._model._mode == ViewMode.FLOW and 1 < quantum <= 8 and event.pixelDelta().isNull()
                and event.angleDelta().y() and not event.angleDelta().x()
                and not event.modifiers()):
            bar = self.verticalScrollBar()
            start = bar.value()

            def align_move(_action):
                position = bar.sliderPosition()
                if bar.minimum() < position < bar.maximum():
                    distance = round((position - start) / quantum) * quantum
                    if distance:
                        bar.setSliderPosition(start + distance)

            bar.actionTriggered.connect(align_move)
            try:
                super().wheelEvent(event)
            finally:
                bar.actionTriggered.disconnect(align_move)
        else:
            super().wheelEvent(event)

    def zoom_level(self) -> float:
        return self._zoom

    def reset_zoom(self) -> None:
        self.set_zoom(1.0)

    def set_zoom(self, factor: float) -> None:
        """设本视角缩放倍率(Excel 式), 钳到 [0.6, 2.5]; 1.0=原始。放缩字号/行高/列宽/表头, 冻结区随动。
        只在渲染期放缩, 绝不改列谱(GridColumn.width)/数据。"""
        z = round(max(0.6, min(2.5, float(factor or 1.0))), 3)
        if abs(z - self._zoom) < 1e-6:
            return
        self._zoom = z
        self._apply_zoom()
        self.zoomChanged.emit(z)

    def _apply_zoom(self) -> None:
        z = self._zoom
        rh = max(12, round(22 * z))
        self.verticalHeader().setDefaultSectionSize(rh)
        self._frozen_view.verticalHeader().setDefaultSectionSize(rh)
        self._footer_height = max(14, round(self._base_footer_height * z))
        # 主 + 冻结视图的 delegate 带上倍率(单元格字号据此放缩; 冻结区原地绘制复用主 delegate)。
        for _v in (self, self._frozen_view):
            _d = _v.itemDelegate()
            if isinstance(_d, GridDelegate):
                _d._zoom = z
                _d._base_pt = self._base_font_pt
        # 合计行(默认 delegate)直接缩放其字体。
        _ff = QFont(self._footer_view.font())
        _ff.setPointSizeF(max(1.0, self._base_font_pt * z))
        self._footer_view.setFont(_ff)
        self._header.set_zoom(z)
        self._apply_column_widths()
        self.updateGeometries()
        self._update_frozen_geometry()
        self._update_footer_geometry()
        self.viewport().update()
        self._header.viewport().update()

    def showEvent(self, event):  # type: ignore[override]
        super().showEvent(event)
        # ★冻结列总保险(owner 2026-06-19, 反复白裂缝): 每次本表格重新显示都**立即**强制重对齐冻结叠加层。
        # 任何代码路径(栈页来回切 / 导出驱动 / 隐藏期被改动)若漏了同步、留下白裂缝, 一回到本表格即纠正。
        if self._frozen_count > 0:
            try:
                self._sync_frozen_view()
            except RuntimeError:
                pass
        # 窗口/分隔条拖动后, Qt 可能继续微调列宽(伸缩列); 延后核对兜底, 冻结区始终贴合。
        self._schedule_frozen_reconcile()

    def _update_footer_geometry(self) -> None:
        if not getattr(self, "_footer_view", None) or not self._footer_model.rowCount():
            return
        # ★条7 自愈对齐(owner 报「合计金额跑偏到别的列」根因): 合计带各列宽/隐藏每次重定位都强制
        # 镜像主视图当前**真实**值。旧版合计带用列的 declared c.width, 主视图实际宽常不同(交互拖宽/
        # 内容/伸缩)→ 合计带内容总宽 ≠ 主视图 → 同一横滚值下逐列累计偏移 → 合计数字落到别的列。
        # 与冻结 overlay 完全同款自愈, 杜绝错位。
        for i in range(len(self._model.columns())):
            if self._footer_view.isColumnHidden(i) != self.isColumnHidden(i):
                self._footer_view.setColumnHidden(i, self.isColumnHidden(i))
            if self._footer_view.columnWidth(i) != self.columnWidth(i):
                self._footer_view.setColumnWidth(i, self.columnWidth(i))
        # 动态成本大改造 M9 / D10 (需求9): 合计行不再遮挡数据与横向滚动条。
        # set_footer_row 通过 setViewportMargins(0,0,0,footer_total) 在数据区底部
        # 预留一条专属空白带; Qt 的布局顺序是“数据区 → 预留带 → 横向滚动条”。
        # 这里直接取 Qt 已算好的 viewport 实际几何(它已正确扣除列头、左侧行号列
        # 以及横向/纵向滚动条),把 footer 紧贴 viewport 底边放进预留带:
        #   * footer 顶 = viewport 底 → 永远在最后一行数据“之下”,不盖数据;
        #   * footer 底 = viewport 底 + footer_total ≤ 横向滚动条顶 → 不盖滚动条;
        #   * x/宽 跟随 viewport → 与数据列对齐、不伸进纵向滚动条。
        # 旧实现用 self.height() 手工减 frameWidth/滚动条高,并靠
        # horizontalScrollBar().isVisible() 猜测滚动条是否存在——该猜测在刷新
        # 期常读到 False,使 footer 下移 hscroll_h 而盖住滚动条/最后一行
        # (owner 报障的根因)。改用 viewport 几何后不再需要任何猜测。
        geo = self.viewport().geometry()
        h = self._footer_total_height()
        x = geo.x()
        w = geo.width()
        y = geo.y() + geo.height()
        self._footer_view.setGeometry(x, y, w, h)
        self._sync_footer_hscroll()
        self._footer_view.raise_()

    def scrollTo(self, index, hint=QAbstractItemView.ScrollHint.EnsureVisible):  # type: ignore[override]
        # 冻结列恒在最左可见 → 定位到冻结列时只纵向滚动, 横向保持不动(避免把主体横滚到冻结列"之下",
        # 也让方向键能在冻结列上正常上下翻行)。
        if (
            self._frozen_count > 0
            and index.isValid()
            and index.column() in self._frozen_logical_columns()
        ):
            h = self.horizontalScrollBar().value()
            super().scrollTo(index, hint)
            self.horizontalScrollBar().setValue(h)
            return
        super().scrollTo(index, hint)

    def _on_double_click(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        col = self._model.columns()[index.column()]
        row = self._model.rows()[index.row()]
        self.rowDoubleClicked.emit(row.row_id, col.key)

    def _on_click(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        col = self._model.columns()[index.column()]
        row = self._model.rows()[index.row()]
        self.rowClicked.emit(row.row_id, col.key)

    def _on_context(self, pos: QPoint) -> None:
        ix = self.indexAt(pos)
        if not ix.isValid():
            return
        row = self._model.rows()[ix.row()]
        col = self._model.columns()[ix.column()]
        self.contextRequest.emit(row.row_id, col.key, self.viewport().mapToGlobal(pos))

    def _on_frozen_context(self, pos: QPoint) -> None:
        ix = self._frozen_view.indexAt(pos)
        if not ix.isValid():
            return
        row = self._model.rows()[ix.row()]
        col = self._model.columns()[ix.column()]
        self.contextRequest.emit(
            row.row_id,
            col.key,
            self._frozen_view.viewport().mapToGlobal(pos),
        )

    def _on_header_clicked(self, section: int) -> None:
        """Phase 8.2 — bubble up so the main window can build the menu with
        knowledge of the currently visible candidate values."""
        cols = self._model.columns()
        if section < 0 or section >= len(cols):
            return
        header = self.horizontalHeader()
        rect = header.geometry()
        # Place the menu right under the clicked section.
        pos = self.viewport().mapToGlobal(
            QPoint(header.sectionViewportPosition(section), rect.height())
        )
        self.headerMenuRequested.emit(cols[section].key, pos)
