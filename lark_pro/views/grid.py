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

import webbrowser
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from PyQt6.QtCore import (
    QAbstractTableModel, QEvent, QModelIndex, QPoint, QRect, QSize, Qt,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QAction, QBrush, QColor, QFont, QKeySequence, QPainter, QPen, QShortcut,
    QStandardItem, QStandardItemModel,
)
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QCompleter, QHeaderView,
    QMenu, QStyle, QStyleOptionHeader, QStyleOptionViewItem, QStyledItemDelegate,
    QTableView, QToolTip, QWidget,
)

from .grid_columns import (
    COLUMN_BY_KEY, COLUMNS, GROUPS, GROUP_BY_ID, GridColumn, GridGroup,
    ViewMode, visible_columns, visible_groups,
)


# ---------------------------------------------------------------------------
# Row payload schema (built by presenter)
# ---------------------------------------------------------------------------

@dataclass
class GridRow:
    row_id: str
    record_id: int
    level: int                        # 0 = no split, 1/2/3 = 一/二/三级
    is_group: bool = False            # cost-code or contract grouping row
    background: Optional[str] = None  # cell background override
    cells: Dict[str, str] = field(default_factory=dict)         # rendered text
    raw_cells: Dict[str, Any] = field(default_factory=dict)     # underlying typed value
    editable_override: Set[str] = field(default_factory=set)    # additional editable keys
    cell_backgrounds: Dict[str, str] = field(default_factory=dict)  # per-cell color
    cell_fg: Dict[str, str] = field(default_factory=dict)
    cell_bold: Set[str] = field(default_factory=set)
    tooltips: Dict[str, str] = field(default_factory=dict)
    # for cell merging: rows that should be considered "same" for these keys.
    merge_group: Optional[str] = None  # rows with same merge_group merge in shared columns
    shared_columns: Set[str] = field(default_factory=set)  # which columns are inherited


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

    def __init__(self, columns: Sequence[GridColumn], orientation=Qt.Orientation.Horizontal, parent=None):
        super().__init__(orientation, parent)
        self._columns: List[GridColumn] = list(columns)
        self._marked_keys: Set[str] = set()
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

    def sizeHint(self) -> QSize:
        s = super().sizeHint()
        # 2 rows total + a tiny pad so descenders aren't clipped.
        return QSize(s.width(), HEADER_ROW_HEIGHT * 2 + 4)

    def paintSection(self, painter: QPainter, rect: QRect, logical_index: int) -> None:
        # Override entirely so we can draw three rows.
        if logical_index < 0 or logical_index >= len(self._columns):
            super().paintSection(painter, rect, logical_index)
            return
        col = self._columns[logical_index]
        group = GROUP_BY_ID.get(col.group_id)
        # 项目 6 — 在新的扁平 group 结构中，top == sub == 该列所属 group。
        # 旧 parent_group 嵌套已废除；两行都画同一组的浅色背景，
        # 第二行留空以保持信息层次。
        top = group
        sub = group
        if group and group.parent_group:
            top = GROUP_BY_ID.get(group.parent_group) or group

        row_h = rect.height() // 2
        leaf_rect = QRect(rect.x(), rect.y() + row_h, rect.width(), rect.height() - row_h)
        top_rect = QRect(rect.x(), rect.y(), rect.width(), row_h)

        painter.save()
        # 项目 6 — 整体背景换成接近白色的留白底，把彩色 band 限制在 group 行。
        painter.fillRect(rect, QColor("#FAFBFC"))
        painter.setPen(QPen(QColor("#B0BEC5")))
        painter.drawRect(rect.adjusted(0, 0, -1, -1))

        # 项目 6 — 浅色商务配色：每个 group 在 GROUPS 里都已经定义浅 bg + 深 fg；
        # 兜底色也调到浅色，避免出现「深底看不到字」。
        top_bg = QColor(top.bg) if top and getattr(top, "bg", "") else QColor("#DCE7F7")
        top_fg = QColor(top.fg) if top and getattr(top, "fg", "") else QColor("#1A3A6C")
        sub_bg = QColor(sub.bg) if sub and getattr(sub, "bg", "") else top_bg
        sub_fg = QColor(sub.fg) if sub and getattr(sub, "fg", "") else top_fg

        # 顶层 group 行 — 在所属 group 的最左列绘制 label。
        if top and self._is_left_edge_of_group(logical_index, top.group_id):
            run_rect = self._merged_rect_for_group(logical_index, top.group_id, top_rect)
            painter.fillRect(run_rect, top_bg)
            painter.setPen(top_fg)
            painter.setFont(_bold_font(painter.font(), 10))
            self._draw_label(painter, run_rect.adjusted(4, 0, -4, 0), top.label)
        else:
            painter.fillRect(top_rect, top_bg)

        # 第二行：已筛选/排序列用浅黄色标注，其他列白底。
        marked = col.key in self._marked_keys
        painter.fillRect(leaf_rect, QColor("#FFF2CC") if marked else QColor("#FFFFFF"))
        painter.setPen(QColor("#7A4F00") if marked else QColor("#263238"))
        painter.setFont(_bold_font(painter.font(), 9))
        self._draw_label(painter, leaf_rect.adjusted(4, 0, -4, 0), col.label)
        if marked:
            painter.setPen(QPen(QColor("#D6A300"), 2))
        else:
            painter.setPen(QPen(QColor("#B0BEC5")))
        painter.drawRect(leaf_rect.adjusted(0, 0, -1, -1))
        painter.restore()

    def _draw_label(self, painter: QPainter, rect: QRect, text: str) -> None:
        """Draw text centred; wrap or elide as needed so long Chinese labels
        like "主合同/变更合同金额" don't get cut off mid-character."""
        if not text:
            return
        fm = painter.fontMetrics()
        if fm.horizontalAdvance(text) <= rect.width():
            painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)
            return
        # Try wrap if the row is tall enough for two lines.
        flags = int(
            Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap
        )
        bounding = painter.boundingRect(rect, flags, text)
        if bounding.height() <= rect.height():
            painter.drawText(rect, flags, text)
            return
        # Last resort: elide.
        elided = fm.elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), elided)

    # ---- tooltip support --------------------------------------------------
    def viewportEvent(self, event):  # type: ignore[override]
        if event.type() == QEvent.Type.ToolTip:
            pos = event.pos()
            section = self.logicalIndexAt(pos)
            if 0 <= section < len(self._columns):
                col = self._columns[section]
                group = GROUP_BY_ID.get(col.group_id)
                top = group
                if group and group.parent_group:
                    top = GROUP_BY_ID.get(group.parent_group) or group
                parts = []
                if top:
                    parts.append(top.label)
                if group and group.parent_group:
                    parts.append(group.label)
                parts.append(col.label)
                if col.key in self._marked_keys:
                    parts.append("已筛选/排序")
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
        ) or (
            curr_col.group_id == group_id and prev_col.group_id != group_id
        )

    def _is_inside_group_run(self, logical_index: int, group_id: str) -> bool:
        return self._top_group_id(logical_index) == group_id or self._columns[logical_index].group_id == group_id

    def _top_group_id(self, logical_index: int) -> str:
        c = self._columns[logical_index]
        g = GROUP_BY_ID.get(c.group_id)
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
        x = self.sectionViewportPosition(i_left)
        w = sum(self.sectionSize(j) for j in range(i_left, i_right + 1))
        return QRect(x, base_rect.y(), w, base_rect.height())

    def _belongs(self, logical_index: int, group_id: str) -> bool:
        c = self._columns[logical_index]
        if c.group_id == group_id:
            return True
        g = GROUP_BY_ID.get(c.group_id)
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

class GridModel(QAbstractTableModel):
    BG_ROLE = Qt.ItemDataRole.BackgroundRole
    FG_ROLE = Qt.ItemDataRole.ForegroundRole
    FONT_ROLE = Qt.ItemDataRole.FontRole
    ALIGN_ROLE = Qt.ItemDataRole.TextAlignmentRole
    TOOL_ROLE = Qt.ItemDataRole.ToolTipRole

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: List[GridRow] = []
        self._cols: List[GridColumn] = list(COLUMNS)
        self._mode: ViewMode = ViewMode.CONTRACT
        self._hidden_keys: Set[str] = set()
        self._retry_rows: Set[str] = set()  # yellow highlight (item 16)

    # ---- row + column updates --------------------------------------------
    def set_view_mode(self, mode: ViewMode, hidden_keys: Optional[Set[str]] = None) -> None:
        self.beginResetModel()
        self._mode = mode
        self._hidden_keys = set(hidden_keys or ())
        self._cols = visible_columns(mode, self._hidden_keys)
        self.endResetModel()

    def set_hidden(self, hidden_keys: Set[str]) -> None:
        self.set_view_mode(self._mode, hidden_keys)

    def set_rows(self, rows: Sequence[GridRow]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def rows(self) -> List[GridRow]:
        return list(self._rows)

    def columns(self) -> List[GridColumn]:
        return list(self._cols)

    def mark_retry(self, row_ids: Set[str]) -> None:
        self._retry_rows = set(row_ids)
        if self._rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, len(self._cols) - 1))

    # ---- QAbstractTableModel API -----------------------------------------
    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._cols)

    def flags(self, index: QModelIndex):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        base = super().flags(index)
        col = self._cols[index.column()]
        row = self._rows[index.row()]
        if col.editable or col.key in row.editable_override:
            base |= Qt.ItemFlag.ItemIsEditable
        return base

    def headerData(self, section: int, orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal:
            if role == Qt.ItemDataRole.DisplayRole:
                return self._cols[section].label
            return None
        if orientation == Qt.Orientation.Vertical:
            if role == Qt.ItemDataRole.DisplayRole:
                return str(section + 1)
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        r = self._rows[index.row()]
        c = self._cols[index.column()]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            return r.cells.get(c.key, "")
        if role == self.BG_ROLE:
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
                return tip
            text = r.cells.get(c.key, "")
            # Skip tooltips for trivially short values to avoid hover noise.
            return text if isinstance(text, str) and len(text) > 24 else ""
        return None

    def setData(self, index: QModelIndex, value, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if not index.isValid() or role != Qt.ItemDataRole.EditRole:
            return False
        r = self._rows[index.row()]
        c = self._cols[index.column()]
        if not (c.editable or c.key in r.editable_override):
            return False
        old = r.cells.get(c.key, "")
        new = str(value if value is not None else "")
        if old == new:
            return True
        r.cells[c.key] = new
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole])
        # Bubble up via the parent grid via cellEdited signal — the parent is the
        # Grid widget which holds this model; we use a Qt parent walk.
        parent = self.parent()
        if isinstance(parent, Grid):
            parent.cellEdited.emit(r.row_id, c.key, old, new)
        return True

    # ---- helpers used by Grid ---------------------------------------------
    def row_for_id(self, row_id: str) -> Optional[int]:
        for i, r in enumerate(self._rows):
            if r.row_id == row_id:
                return i
        return None


# ---------------------------------------------------------------------------
# Editing delegate (provides combo-box editors for dropdown columns)
# ---------------------------------------------------------------------------

DropdownProvider = Callable[[str, GridRow], List[str]]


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


class GridDelegate(QStyledItemDelegate):
    def __init__(self, provider: Optional[DropdownProvider] = None, parent=None):
        super().__init__(parent)
        self._provider = provider or (lambda key, row: [])

    def createEditor(self, parent, option: QStyleOptionViewItem, index: QModelIndex):
        model: GridModel = index.model()  # type: ignore
        col = model._cols[index.column()]
        row = model._rows[index.row()]
        if col.dropdown:
            if getattr(col, "multi_select", False):
                options = self._provider(col.dropdown, row) or []
                return MultiSelectComboBox(options, parent)
            cb = QComboBox(parent)
            cb.setEditable(True)
            options = self._provider(col.dropdown, row) or []
            cb.addItems(options)
            comp = QCompleter(options, cb)
            comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            comp.setFilterMode(Qt.MatchFlag.MatchContains)
            cb.setCompleter(comp)
            return cb
        return super().createEditor(parent, option, index)

    def setEditorData(self, editor, index: QModelIndex) -> None:
        if isinstance(editor, MultiSelectComboBox):
            value = index.model().data(index, Qt.ItemDataRole.EditRole) or ""
            editor.set_value(str(value))
            return
        if isinstance(editor, QComboBox):
            value = index.model().data(index, Qt.ItemDataRole.EditRole) or ""
            editor.setEditText(str(value))
            return
        super().setEditorData(editor, index)

    def setModelData(self, editor, model, index: QModelIndex) -> None:
        if isinstance(editor, MultiSelectComboBox):
            model.setData(index, editor.selected_text(), Qt.ItemDataRole.EditRole)
            return
        if isinstance(editor, QComboBox):
            model.setData(index, editor.currentText(), Qt.ItemDataRole.EditRole)
            return
        super().setModelData(editor, model, index)


# ---------------------------------------------------------------------------
# Grid widget
# ---------------------------------------------------------------------------

class Grid(QTableView):
    cellEdited = pyqtSignal(str, str, str, str)         # row_id, col_key, old, new
    rowClicked = pyqtSignal(str, str)                   # row_id, col_key
    rowDoubleClicked = pyqtSignal(str, str)             # row_id, col_key
    contextRequest = pyqtSignal(str, str, QPoint)       # row_id, col_key, global_pos
    headerMenuRequested = pyqtSignal(str, QPoint)       # col_key, global_pos (Phase 8.2)

    def __init__(self, dropdown_provider: Optional[DropdownProvider] = None, parent=None):
        super().__init__(parent)
        self._model = GridModel(self)
        self.setModel(self._model)
        self._header = GroupedHeader(self._model.columns(), Qt.Orientation.Horizontal, self)
        self.setHorizontalHeader(self._header)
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
        self.setStyleSheet(
            """
            Grid {
                background: #ffffff;
                alternate-background-color: #fbfbfb;
                gridline-color: #d9d9d9;
                selection-background-color: #c6e0b4;
                selection-color: #111111;
                border: 1px solid #d0d7de;
            }
            Grid::item {
                padding: 2px 4px;
            }
            Grid::item:hover {
                background: #eef6ee;
            }
            Grid::item:selected {
                background: #c6e0b4;
                color: #111111;
                border: 1px solid #107c41;
            }
            QHeaderView::section {
                background: #f8f9fa;
                border: 1px solid #d9d9d9;
                padding: 3px 6px;
            }
            """
        )
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setSortingEnabled(False)
        self.verticalHeader().setDefaultSectionSize(22)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)

        self.doubleClicked.connect(self._on_double_click)
        self.clicked.connect(self._on_click)
        self.customContextMenuRequested.connect(self._on_context)
        # Phase 8.2 — clicking a column header opens the Excel-like menu.
        self.horizontalHeader().sectionClicked.connect(self._on_header_clicked)

        # Phase 3.3 + 8.4 — long text wraps inside its cell, full text shows
        # in the tooltip when the row is shorter than the wrapped content.
        self.setWordWrap(True)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setMouseTracking(True)

        # Ctrl+C / Ctrl+V shortcuts
        QShortcut(QKeySequence.StandardKey.Copy, self, activated=self.copy_selection)
        QShortcut(QKeySequence.StandardKey.Paste, self, activated=self.paste_clipboard)

        # ---- Frozen column overlay (Qt's standard pattern) ---------------
        # An identical QTableView sits on top of the main view, sharing the
        # same model. We hide all columns past ``_frozen_count`` and keep its
        # vertical scroll in lockstep with the main view. The user activates
        # this via Grid.set_frozen_count() from the toolbar.
        self._frozen_count: int = 0
        self._frozen_view = QTableView(self)
        self._frozen_view.setModel(self._model)
        self._frozen_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._frozen_view.setItemDelegate(GridDelegate(dropdown_provider, self._frozen_view))
        self._frozen_view.setSelectionModel(self.selectionModel())
        self._frozen_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self._frozen_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._frozen_view.setAlternatingRowColors(True)
        self._frozen_view.setEditTriggers(self.editTriggers())
        self._frozen_view.verticalHeader().hide()
        self._frozen_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._frozen_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._frozen_view.setStyleSheet(
            "QTableView { border: none; border-right: 3px solid #107c41;"
            " background: #FFFFFF; gridline-color: #d9d9d9; }"
        )
        frozen_header = GroupedHeader(self._model.columns(), Qt.Orientation.Horizontal, self._frozen_view)
        self._frozen_view.setHorizontalHeader(frozen_header)
        self._frozen_header = frozen_header
        self._frozen_view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._frozen_view.hide()
        # Keep vertical scroll, sort indicator, and section resize in sync.
        self.verticalScrollBar().valueChanged.connect(self._frozen_view.verticalScrollBar().setValue)
        self._frozen_view.verticalScrollBar().valueChanged.connect(self.verticalScrollBar().setValue)
        self.horizontalHeader().sectionResized.connect(self._on_section_resized)
        self.verticalHeader().sectionResized.connect(self._on_row_resized)

        # Fixed one-row footer. It uses its own model so the totals stay pinned
        # while the main table scrolls vertically.
        self._footer_height = 26
        self._footer_model = GridModel(self)
        self._footer_model.set_view_mode(self._model._mode, self._model._hidden_keys)
        self._footer_view = QTableView(self)
        self._footer_view.setModel(self._footer_model)
        self._footer_view.verticalHeader().hide()
        self._footer_view.horizontalHeader().hide()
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
        self.horizontalScrollBar().valueChanged.connect(self._footer_view.horizontalScrollBar().setValue)
        self.verticalScrollBar().rangeChanged.connect(lambda *_: self._update_footer_geometry())

        self._apply_column_widths()

    # ---- public API -------------------------------------------------------
    def set_view_mode(self, mode: ViewMode, hidden_keys: Optional[Set[str]] = None) -> None:
        self._model.set_view_mode(mode, hidden_keys)
        self._footer_model.set_view_mode(mode, hidden_keys)
        self._header.set_columns(self._model.columns())
        self._frozen_header.set_columns(self._model.columns())
        self._apply_column_widths()
        self._apply_spans()
        self._sync_frozen_view()
        self._update_footer_geometry()

    def set_rows(self, rows: Sequence[GridRow]) -> None:
        self._model.set_rows(rows)
        self._apply_spans()
        self._sync_frozen_view()
        self._update_footer_geometry()

    def set_footer_row(self, row: Optional[GridRow]) -> None:
        if row is None:
            self._footer_model.set_rows([])
            self._footer_view.hide()
            self.setViewportMargins(0, 0, 0, 0)
            self._update_frozen_geometry()
            return
        self._footer_model.set_rows([row])
        self.setViewportMargins(0, 0, 0, self._footer_total_height())
        self._footer_view.show()
        self._footer_view.raise_()
        self._apply_column_widths()
        self._update_footer_geometry()
        self._update_frozen_geometry()

    def set_marked_header_keys(self, keys: Set[str]) -> None:
        self._header.set_marked_keys(set(keys or ()))
        self._frozen_header.set_marked_keys(set(keys or ()))

    def mark_retry(self, row_ids: Set[str]) -> None:
        self._model.mark_retry(row_ids)

    def grid_model(self) -> GridModel:
        return self._model

    # ---- freeze API -------------------------------------------------------
    def set_frozen_count(self, n: int) -> None:
        """Freeze the first ``n`` leaf columns on the left. Pass 0 to unfreeze."""
        total = len(self._model.columns())
        n = max(0, min(n, total))
        if n == self._frozen_count:
            return
        self._frozen_count = n
        self._sync_frozen_view()

    def frozen_count(self) -> int:
        return self._frozen_count

    def freeze_at_current(self) -> int:
        """Freeze through the column currently under the cursor / selection.
        Returns the new frozen_count."""
        ix = self.currentIndex()
        col = ix.column() + 1 if ix.isValid() else 0
        self.set_frozen_count(col)
        return self._frozen_count

    # ---- copy / paste ----------------------------------------------------
    def copy_selection(self) -> None:
        sel = self.selectionModel().selectedIndexes()
        if not sel:
            return
        sel.sort(key=lambda ix: (ix.row(), ix.column()))
        rows: List[List[str]] = []
        cur_row = sel[0].row()
        line: List[str] = []
        for ix in sel:
            if ix.row() != cur_row:
                rows.append(line)
                line = []
                cur_row = ix.row()
            line.append(str(self._model.data(ix, Qt.ItemDataRole.DisplayRole) or ""))
        rows.append(line)
        text = "\n".join("\t".join(r) for r in rows)
        QApplication.clipboard().setText(text)

    def paste_clipboard(self) -> None:
        ix = self.currentIndex()
        if not ix.isValid():
            return
        text = QApplication.clipboard().text() or ""
        rows = [line.split("\t") for line in text.splitlines()]
        for dr, line in enumerate(rows):
            for dc, val in enumerate(line):
                tgt = self._model.index(ix.row() + dr, ix.column() + dc)
                if not tgt.isValid():
                    continue
                if self._model.flags(tgt) & Qt.ItemFlag.ItemIsEditable:
                    self._model.setData(tgt, val, Qt.ItemDataRole.EditRole)

    # ---- internals --------------------------------------------------------
    def _apply_column_widths(self) -> None:
        for i, c in enumerate(self._model.columns()):
            self.setColumnWidth(i, c.width)
            self._frozen_view.setColumnWidth(i, c.width)
            self._footer_view.setColumnWidth(i, c.width)
        if self._footer_model.rowCount():
            self._footer_view.setRowHeight(0, self._footer_height)

    def _footer_total_height(self) -> int:
        return self._footer_height + 3

    def _apply_spans(self) -> None:
        # Clear all spans first
        self.clearSpans()
        self._frozen_view.clearSpans()
        cols = self._model.columns()
        rows = self._model.rows()
        if not rows or not cols:
            return
        # Vertical merges based on shared_columns: scan downward for consecutive
        # rows with same merge_group whose `shared_columns` include the column key.
        i = 0
        while i < len(rows):
            base = rows[i]
            if not base.merge_group or not base.shared_columns:
                i += 1
                continue
            # find run
            j = i + 1
            while j < len(rows) and rows[j].merge_group == base.merge_group:
                j += 1
            if j - i > 1:
                for col_idx, c in enumerate(cols):
                    if c.key in base.shared_columns:
                        self.setSpan(i, col_idx, j - i, 1)
                        self._frozen_view.setSpan(i, col_idx, j - i, 1)
            i = j

    def _sync_frozen_view(self) -> None:
        """Sync column visibility, geometry, and row heights between the main
        view and the frozen overlay."""
        total = len(self._model.columns())
        n = self._frozen_count
        if n <= 0 or n >= total:
            self._frozen_view.hide()
            # Make sure all columns are visible in the main view.
            for i in range(total):
                self.setColumnHidden(i, False)
            return
        # Show first n columns in the overlay. Keep the main view columns
        # visible underneath the opaque overlay; this avoids the user-facing
        # "freeze acted like hide columns" failure if overlay geometry changes.
        for i in range(total):
            self._frozen_view.setColumnHidden(i, i >= n)
            self.setColumnHidden(i, False)
            self._frozen_view.setColumnWidth(i, self.columnWidth(i))
        for row in range(self._model.rowCount()):
            self._frozen_view.setRowHeight(row, self.rowHeight(row))
        # Position the frozen view: same top as main view's data area, width
        # equals sum of first n column widths.
        self._update_frozen_geometry()
        if self._frozen_view.width() <= 0:
            self._frozen_view.hide()
            return
        self._frozen_view.show()
        self._frozen_view.raise_()

    def _update_frozen_geometry(self) -> None:
        if not self._frozen_view.isVisible() and self._frozen_count <= 0:
            return
        n = self._frozen_count
        if n <= 0:
            return
        width = sum(self.columnWidth(i) for i in range(n))
        if width <= 0:
            return
        # Account for vertical header on the left of the main view.
        x = self.verticalHeader().width() + self.frameWidth()
        y = self.frameWidth()
        h = self.viewport().height() + self.horizontalHeader().height()
        self._frozen_view.setGeometry(x, y, width, h)

    def _on_section_resized(self, logical_index: int, _old: int, new_size: int) -> None:
        # Mirror column widths into the frozen view and refresh its width.
        self._frozen_view.setColumnWidth(logical_index, new_size)
        self._footer_view.setColumnWidth(logical_index, new_size)
        self._update_frozen_geometry()
        self._update_footer_geometry()

    def _on_row_resized(self, logical_index: int, _old: int, new_size: int) -> None:
        self._frozen_view.setRowHeight(logical_index, new_size)

    def resizeEvent(self, event):  # type: ignore[override]
        super().resizeEvent(event)
        self._update_frozen_geometry()
        self._update_footer_geometry()

    def _update_footer_geometry(self) -> None:
        if not getattr(self, "_footer_view", None) or not self._footer_model.rowCount():
            return
        h = self._footer_total_height()
        x = self.verticalHeader().width() + self.frameWidth()
        hscroll_h = self.horizontalScrollBar().sizeHint().height() if self.horizontalScrollBar().isVisible() else 0
        y = max(self.horizontalHeader().height(), self.height() - hscroll_h - h - self.frameWidth())
        w = max(0, self.width() - x - self.frameWidth())
        self._footer_view.setGeometry(x, y, w, h)
        self._footer_view.horizontalScrollBar().setValue(self.horizontalScrollBar().value())
        self._footer_view.raise_()

    def scrollTo(self, index, hint=QAbstractItemView.ScrollHint.EnsureVisible):  # type: ignore[override]
        # When the user navigates with arrow keys past frozen columns, avoid
        # scrolling the main view "under" the frozen overlay.
        if self._frozen_count > 0 and index.column() < self._frozen_count:
            return
        super().scrollTo(index, hint)

    def _on_double_click(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        col = self._model.columns()[index.column()]
        row = self._model.rows()[index.row()]
        # Open URL for attachment columns
        if col.key == "attachment":
            link = row.raw_cells.get("url") or row.raw_cells.get("link") or ""
            if link:
                webbrowser.open(link)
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
