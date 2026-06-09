"""Per-project budget sheet widget for the 项目预算 工作簿 (Feature 2).

Renders one budget version **as faithfully to the source Excel as practical**:
the full original sheet (every row incl. the top totals block, section-header and
subtotal rows), original cell values, background/font color, bold, alignment,
number formats, merged cells and column widths — with Excel-style row numbers and
column letters. Two software helper columns are prepended:

* col 0 = ``科目释义Cost Code + 空格 + 科目释义Description`` (recognized, combined)
* col 1 = ``科目释义中文描述``

filled only on the recognized detail rows. (Frozen panes and outline grouping are
captured in the snapshot and rendered in a later milestone; cell editing + the
column-label/summary-row pickers are M5.)
"""

from __future__ import annotations

import json
import re
from typing import Any

from openpyxl.utils import get_column_letter
from PyQt6.QtCore import QAbstractTableModel, QModelIndex, QRect, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QCompleter,
    QHeaderView,
    QLabel,
    QMenu,
    QStyledItemDelegate,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from costflow.services.cost_code_utils import normalise_cost_code

_RECOG_HEADERS = ("Cost Code", "科目释义中文描述")
_RECOG_BG = QColor("#EAF3FF")  # 浅蓝: 标记这两列是软件识别列
_SUMMARY_BG = QColor("#FFF3C4")  # 金色: 汇总行(权威预算金额行)整行高亮

# 列标签确认行可选的业务字段(值=识别/求和用的字段键, 与 budget_import 一致)。
COLUMN_FIELD_CHOICES = (
    ("", "（不识别）"),
    ("cost_code", "Cost Code 列"),
    ("item", "名称/项目 列"),
    ("description", "描述 列"),
    ("unit", "单位 列"),
    ("quantity", "数量 列"),
    ("unit_price", "单价 列"),
    ("budget", "预算金额 列"),
    ("remark", "备注 列"),
)
# Freeze at most this many top rows. We freeze through the detected column-header row
# (metadata + header) — NOT the source file's freeze_panes, which can be excessive
# (e.g. A23 = 22 rows) and leave nothing to scroll.
MAX_FROZEN_ROWS = 12
_ALIGN = {
    "l": Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
    "r": Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
    "c": Qt.AlignmentFlag.AlignCenter,
}


def _empty_grid() -> dict:
    return {"values": [], "styles": {}, "merges": [], "col_widths": [],
            "freeze_row": 0, "freeze_col": 0, "outline": [], "n_rows": 0, "n_cols": 0}


def parse_version_row(row) -> dict[str, Any]:
    """Parse a ``cloud_project_budget_versions`` row (sqlite3.Row) → plain dict with
    JSON fields decoded. ``snapshot`` is the rich grid dict. Returns {} for None."""
    if row is None:
        return {}

    def _col(name, default=None):
        try:
            return row[name]
        except (KeyError, IndexError, TypeError):
            return default

    def _loads(name, default):
        raw = _col(name, None)
        if raw in (None, ""):
            return default
        if isinstance(raw, (list, dict)):
            return raw
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return default

    grid = _loads("snapshot_json", None)
    if not isinstance(grid, dict):
        grid = _empty_grid()
    return {
        "project_id": _col("project_id", ""),
        "version_id": _col("version_id", ""),
        "imported_at": _col("imported_at", ""),
        "imported_by": _col("imported_by", ""),
        "budget_amount": _col("budget_amount", None),
        "is_current": int(_col("is_current", 0) or 0),
        "header_row_number": int(_col("header_row_number", 0) or 0),
        "summary_row_index": int(_col("summary_row_index", -1) or -1),
        "original_columns": _loads("original_columns_json", []),
        "snapshot": grid,
        "column_label_map": _loads("column_label_map_json", {}),
        "recognized": _loads("recognized_json", {}),
    }


def _looks_numeric(text: str) -> bool:
    s = str(text or "").strip().replace(",", "").replace("$", "").replace("%", "")
    if not s:
        return False
    if s.startswith("(") and s.endswith(")"):
        s = s[1:-1]
    try:
        float(s)
        return True
    except ValueError:
        return False


class BudgetSheetModel(QAbstractTableModel):
    """Excel-faithful model over a rich budget-version grid (+2 recognition cols).

    When ``editable`` (the current version, not a read-only history snapshot), data
    cells and the recognition Cost Code column (col 0, manual override) accept edits;
    each commit re-runs recognition where relevant and emits :attr:`edited` so the
    owning widget can re-apply merge spans, refresh the footer and persist to the DB.
    """

    edited = pyqtSignal(bool)  # after an in-place edit; arg = recognition/merges changed

    def __init__(self, parsed: dict[str, Any] | None = None, parent=None, *,
                 index=None, editable: bool = False):
        super().__init__(parent)
        self._index = index            # live CostCodeIndex (recognition + dropdown)
        self._editable = bool(editable)
        self.set_parsed(parsed or {})

    def set_parsed(self, parsed: dict[str, Any]) -> None:
        self.beginResetModel()
        grid = parsed.get("snapshot") if isinstance(parsed.get("snapshot"), dict) else _empty_grid()
        self._grid = grid              # keep the source dict (styles/merges/widths) for persistence
        self._header_row = int(parsed.get("header_row_number") or 0)
        self._values = grid.get("values") or []
        self._styles = grid.get("styles") or {}
        self.merges = grid.get("merges") or []
        self.recog_merges = grid.get("recog_merges") or []
        self.col_widths = grid.get("col_widths") or []
        self.freeze_row = int(grid.get("freeze_row") or 0)
        self._outline = list(grid.get("outline") or [])
        self._n_rows = int(grid.get("n_rows") or len(self._values))
        self._n_cols = int(grid.get("n_cols") or (max((len(r) for r in self._values), default=0)))
        self._recognized = {str(k): v for k, v in (parsed.get("recognized") or {}).items()}
        self._summary_row = int(parsed.get("summary_row_index", -1))
        self._label_map = {str(k): v for k, v in (parsed.get("column_label_map") or {}).items()}
        self._levels = self._compute_levels()
        # 折叠分组优先按"科目层级"(每个有子项的分节都可折叠, 像预算大纲); 无科目码时回退 Excel 大纲。
        self._groups = self._compute_groups(self._levels) or self._compute_groups(self._outline)
        self._collapsed: set[int] = set()
        self.endResetModel()

    def _cost_code_col(self) -> int | None:
        for k, f in self._label_map.items():
            if f == "cost_code":
                try:
                    return int(k)
                except (TypeError, ValueError):
                    return None
        return None

    def _compute_levels(self) -> list[int]:
        """Per-row hierarchy level from the Cost Code (L1 ``aa-00-0000`` / L2 ``aa-bb-0000`` /
        L3 ``aa-bb-cccc``); rows that omit the code inherit one level deeper than the coded
        row above (sub-items); blank rows = 0."""
        cc_i = self._cost_code_col()
        levels = [0] * self._n_rows
        last = 0
        prev = 0
        for r in range(self._n_rows):
            row = self._values[r] if r < len(self._values) else []
            code = normalise_cost_code(row[cc_i]) if (cc_i is not None and cc_i < len(row)) else ""
            m = re.match(r"^(\d+)-(\d+)-(\d+)$", code)
            if m:
                _, b, i = int(m.group(1)), int(m.group(2)), int(m.group(3))
                lvl = 1 if (b == 0 and i == 0) else (2 if i == 0 else 3)
                last = lvl
            elif any(str(x).strip() for x in row):
                lvl = (last + 1) if last else 1
            else:
                lvl = prev  # blank row inherits previous level (transparent to grouping)
            levels[r] = lvl
            prev = lvl
        return levels

    def _compute_groups(self, levels: list[int]) -> dict[int, tuple[int, int]]:
        """A row whose next row is deeper is a collapsible group's toggle; the group is the
        run of following rows with a deeper level (handles nesting)."""
        o = levels
        n = len(o)
        groups: dict[int, tuple[int, int]] = {}
        for i in range(n - 1):
            if o[i + 1] > o[i]:
                base = o[i]
                j = i + 1
                while j < n and o[j] > base:
                    j += 1
                groups[i] = (i + 1, j - 1)
        return groups

    def toggle_group(self, row: int) -> bool:
        """Flip a group's collapsed state; return True if it is now collapsed."""
        if row not in self._groups:
            return False
        if row in self._collapsed:
            self._collapsed.discard(row)
            collapsed = False
        else:
            self._collapsed.add(row)
            collapsed = True
        self.headerDataChanged.emit(Qt.Orientation.Vertical, row, row)
        return collapsed

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self._n_rows

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self._n_cols + 2

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal:
            if role != Qt.ItemDataRole.DisplayRole:
                return None
            if section < 2:
                return _RECOG_HEADERS[section]
            return get_column_letter(section - 1)  # original col 0 → 'A'
        if role == Qt.ItemDataRole.DisplayRole:
            # 行号(折叠/展开状态改由 _OutlineHeader 在左侧画 Excel 式 +/- 方框, 见 bug4)。
            return str(section + 1)
        if role == Qt.ItemDataRole.ToolTipRole and section in self._groups:
            return "点击 +/- 方框或行号，折叠 / 展开该分组"
        if role == Qt.ItemDataRole.FontRole and section == self._summary_row:
            f = QFont()
            f.setBold(True)
            return f
        return None

    def _cell(self, r, c):
        row = self._values[r] if 0 <= r < len(self._values) else []
        return str(row[c]) if 0 <= c < len(row) else ""

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        r, c = index.row(), index.column()
        if role == Qt.ItemDataRole.BackgroundRole and r == self._summary_row:
            return QBrush(_SUMMARY_BG)  # 汇总行整行高亮(覆盖识别色/单元格底色)
        if c < 2:  # recognition columns
            rec = self._recognized.get(str(r), {}) or {}
            if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
                return str(rec.get("cost_code" if c == 0 else "desc_zh", "") or "")
            if role == Qt.ItemDataRole.BackgroundRole:
                return QBrush(_RECOG_BG)
            return None
        oc = c - 2
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            return self._cell(r, oc)
        st = self._styles.get(f"{r},{oc}")
        if role == Qt.ItemDataRole.BackgroundRole:
            if st and st.get("bg"):
                return QBrush(QColor(st["bg"]))
            return None
        if role == Qt.ItemDataRole.ForegroundRole:
            if st and st.get("fg"):
                return QBrush(QColor(st["fg"]))
            return None
        if role == Qt.ItemDataRole.FontRole:
            if st and st.get("b"):
                f = QFont()
                f.setBold(True)
                return f
            return None
        if role == Qt.ItemDataRole.TextAlignmentRole:
            a = st.get("a") if st else None
            if a in _ALIGN:
                return _ALIGN[a]
            return _ALIGN["r"] if _looks_numeric(self._cell(r, oc)) else _ALIGN["l"]
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if not self._editable or index.column() == 1:
            return base  # col 1 (中文描述) 跟随 Cost Code → 只读
        return base | Qt.ItemFlag.ItemIsEditable

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.EditRole or not index.isValid() or not self._editable:
            return False
        r, c = index.row(), index.column()
        if not (0 <= r < self._n_rows):
            return False
        text = "" if value is None else str(value)
        if c == 0:  # 手动改/清 识别 Cost Code → override
            return self._set_cost_code_override(r, text)
        if c == 1:
            return False
        oc = c - 2
        while r >= len(self._values):
            self._values.append([])
        row = self._values[r]
        while len(row) <= oc:
            row.append("")
        if str(row[oc]) == text:
            return True
        row[oc] = text
        self.dataChanged.emit(index, index)
        recog_changed = False
        overridden = bool((self._recognized.get(str(r)) or {}).get("override"))
        if not overridden and oc in self._recog_source_cols():
            self._recompute()  # 改了 Cost Code/名称/描述 列 → 该行重识别
            recog_changed = True
        self.edited.emit(recog_changed)
        return True

    # ---- editing helpers ----
    def _field_index_map(self) -> dict[str, int]:
        from costflow.services.project_budget_workbook import field_index_map

        return field_index_map(self._label_map)

    def _recog_source_cols(self) -> set[int]:
        f2i = self._field_index_map()
        return {f2i[k] for k in ("cost_code", "item", "description") if k in f2i}

    def _recompute(self) -> None:
        """Full recognition re-run (manual overrides kept); repaint the recognition cols."""
        from costflow.services.project_budget_workbook import recompute_recognition

        recognized, recog_merges = recompute_recognition(
            self.current_snapshot(), self._label_map, self._header_row,
            self._summary_row, self._index, prior=self._recognized,
        )
        self._recognized = recognized
        self.recog_merges = recog_merges
        if self._n_rows:
            self.dataChanged.emit(self.index(0, 0), self.index(self._n_rows - 1, 1))

    def _set_cost_code_override(self, r: int, text: str) -> bool:
        text = (text or "").strip()
        cc, dz = "", ""
        if text:
            entry = self._index.get(text) if self._index is not None else None
            if entry is not None:
                cc, dz = entry.combined, entry.desc_zh
            else:
                cc = text  # 字典里没有 → 原样保留用户输入
        self._recognized[str(r)] = {"cost_code": cc, "desc_zh": dz, "override": True}
        self.dataChanged.emit(self.index(r, 0), self.index(r, 1))
        self._recompute()  # 继承/合并随之更新; 本行 override 被保留
        self.edited.emit(True)
        return True

    def set_summary_row(self, r: int) -> int:
        """Toggle the 汇总行 (click the same row again to clear). Returns new index (-1)."""
        r = int(r)
        new = -1 if r == self._summary_row else r
        old = self._summary_row
        self._summary_row = new
        for rr in {old, new}:
            if 0 <= rr < self._n_rows:
                self.headerDataChanged.emit(Qt.Orientation.Vertical, rr, rr)
                self.dataChanged.emit(self.index(rr, 0), self.index(rr, self.columnCount() - 1))
        self._recompute()  # 汇总行不参与识别
        self.edited.emit(True)
        return new

    def set_column_label(self, original_col: int, field: str) -> list[int]:
        """Assign / clear a column's 业务标签 (cost_code/item/description/unit/quantity/
        unit_price/budget/remark, or "" to clear). A field maps to at most one column:
        assigning one already used elsewhere clears the other. Returns the OTHER original
        columns whose label got cleared (so the label strip can reset their combo)."""
        key = str(int(original_col))
        cleared: list[int] = []
        if field:
            for k in [k for k, f in list(self._label_map.items()) if f == field and k != key]:
                self._label_map.pop(k, None)
                try:
                    cleared.append(int(k))
                except (TypeError, ValueError):
                    pass
            self._label_map[key] = field
        else:
            self._label_map.pop(key, None)
        self._recompute()
        self.edited.emit(True)
        return cleared

    # ---- accessors for persistence ----
    def current_snapshot(self) -> dict:
        g = dict(self._grid)
        g["values"] = self._values
        g["recog_merges"] = self.recog_merges
        g["n_rows"] = self._n_rows
        g["n_cols"] = self._n_cols
        return g

    def recognized_dict(self) -> dict:
        return dict(self._recognized)

    def label_map(self) -> dict:
        return dict(self._label_map)

    def summary_row_index(self) -> int:
        return self._summary_row

    def summary_budget_amount(self):
        from costflow.services.project_budget_workbook import summary_amount

        return summary_amount(self.current_snapshot(), self._label_map, self._summary_row)


class CostCodeComboDelegate(QStyledItemDelegate):
    """Editor for the recognition Cost Code column (col 0): a searchable dropdown of
    dictionary 科目 (combined ``"code description"``), with free-text / clear support."""

    def __init__(self, options, parent=None):
        super().__init__(parent)
        self._options = list(options or [])

    def createEditor(self, parent, option, index):
        combo = QComboBox(parent)
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        combo.setMaxVisibleItems(18)
        combo.setStyleSheet("QComboBox { combobox-popup: 0; }")
        combo.addItem("")  # 允许清空
        combo.addItems(self._options)
        comp = combo.completer()
        if comp is not None:
            comp.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
            comp.setFilterMode(Qt.MatchFlag.MatchContains)
            comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        return combo

    def setEditorData(self, editor, index):
        editor.setEditText(str(index.data(Qt.ItemDataRole.EditRole) or ""))

    def setModelData(self, editor, model, index):
        model.setData(index, editor.currentText(), Qt.ItemDataRole.EditRole)


class _OutlineHeader(QHeaderView):
    """预算大纲的纵向表头: 在行号左侧画 Excel/WPS 式的 +/- 方框与竖向连线(bug4)。

    旧版把折叠开关画成行号后面一个很小的 ⊟/⊞, owner "看半天没发现、不好用"。这里
    像 Excel 那样: 每个可折叠组的开关行画一个带边框的 [+]/[−] 方框([+]=已折叠可展开,
    [−]=已展开可折叠), 组内各行在左侧画一条竖向连线连成"括号", 行号右对齐在方框右边。
    点击仍沿用既有 sectionClicked→_toggle_group(点方框或整列行号都可), 右键菜单不变。
    """

    STRIP_W = 20  # 左侧大纲区宽度(放方框/连线)
    _BOX = 11  # +/- 方框边长

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Vertical, parent)
        self.setSectionsClickable(True)
        self.setHighlightSections(False)

    def _groups_collapsed(self):
        m = self.model()
        return (getattr(m, "_groups", {}) or {}, getattr(m, "_collapsed", set()) or set())

    def paintSection(self, painter, rect, idx):  # type: ignore[override]
        groups, collapsed = self._groups_collapsed()
        m = self.model()
        painter.save()
        painter.fillRect(rect, QColor("#f3f4f6"))
        painter.setPen(QColor("#d9dde3"))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        painter.drawLine(rect.topRight(), rect.bottomRight())
        is_toggle = idx in groups
        in_group = is_toggle or any(s <= idx <= e for (s, e) in groups.values())
        line_x = rect.left() + self.STRIP_W // 2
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
                painter.drawLine(box.center().x(), box.top() + 2, box.center().x(), box.bottom() - 2)
        # 行号(汇总行加粗), 右对齐在大纲区右侧
        painter.setPen(QColor("#374151"))
        f = painter.font()
        f.setBold(idx == getattr(m, "_summary_row", -1))
        painter.setFont(f)
        num_rect = QRect(
            rect.left() + self.STRIP_W, rect.top(),
            rect.width() - self.STRIP_W - 4, rect.height(),
        )
        painter.drawText(
            num_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, str(idx + 1)
        )
        painter.restore()


class BudgetSheetWidget(QWidget):
    """A single project's budget sheet, rendered ~1:1 with the source Excel.

    When ``editable`` (current version): data cells + the Cost Code column accept edits,
    right-clicking a row number picks the 汇总行, and every change persists to the current
    version via ``dao.update_current`` (no new version). ``editable=False`` (history
    snapshot) renders read-only.
    """

    def __init__(self, parsed: dict[str, Any] | None = None, parent=None, *,
                 dao=None, index=None, org_id: str = "local", editable: bool = True):
        super().__init__(parent)
        self._parsed = parsed or {}
        self._dao = dao
        self._index = index
        self._org_id = org_id
        self._editable = bool(editable)
        self._applied_recog: list[tuple[int, int]] = []
        self._label_strip = None
        self._label_combos: dict[int, QComboBox] = {}
        self.model = BudgetSheetModel(self._parsed, self, index=index, editable=self._editable)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Freeze panes: keep the metadata + column-header band fixed at top (does NOT
        # scroll) while the main view scrolls the line items. Both share the model; column
        # widths + horizontal scroll stay in sync. We freeze THROUGH the detected header
        # row (capped), ignoring the file's freeze_panes when it's excessive (A23 → 22 rows
        # would leave nothing to scroll).
        header_row = int(self._parsed.get("header_row_number") or 0)
        self._freeze_n = max(0, min(header_row, MAX_FROZEN_ROWS, self.model.rowCount() - 1))
        self._frozen_top = None
        if self._freeze_n > 0:
            self._frozen_top = QTableView(self)
            self._init_view(self._frozen_top, frozen=True)
            layout.addWidget(self._frozen_top)

        self.table = QTableView(self)
        self._init_view(self.table, frozen=False)
        layout.addWidget(self.table, 1)

        self.footer = QLabel(self)
        self.footer.setStyleSheet("padding:2px 6px; font-weight:bold; color:#1f2937;")
        layout.addWidget(self.footer)

        self._apply_layout()
        self._setup_freeze_sync()
        self._setup_grouping()
        self._update_footer()
        if self._editable:
            self.model.edited.connect(self._on_model_edited)
            self._install_editing()
            self._setup_label_strip()

    def project_id(self) -> str:
        return str(self._parsed.get("project_id") or "")

    def _all_views(self) -> list:
        return [self.table] + ([self._frozen_top] if self._frozen_top is not None else [])

    def _init_view(self, view: QTableView, *, frozen: bool) -> None:
        view.setModel(self.model)
        view.setVerticalHeader(_OutlineHeader(view))  # bug4: Excel/WPS 式 +/- 大纲表头
        view.setAlternatingRowColors(False)
        view.setShowGrid(True)
        view.setWordWrap(False)
        view.verticalHeader().setDefaultSectionSize(20)
        hh = view.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setDefaultSectionSize(90)
        fr = self._freeze_n
        if frozen:
            view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            for r in range(self.model.rowCount()):
                view.setRowHidden(r, r >= fr)   # frozen view = only the top rows
        elif self._frozen_top is not None:
            view.horizontalHeader().hide()      # the frozen-top view shows the column letters
            for r in range(fr):
                view.setRowHidden(r, True)       # the frozen rows live in the top view only

    def _apply_layout(self) -> None:
        views = [self.table] + ([self._frozen_top] if self._frozen_top is not None else [])
        for view in views:
            view.setColumnWidth(0, 170)  # recognition: Cost Code
            view.setColumnWidth(1, 150)  # recognition: 中文描述
            for i, w in enumerate(self.model.col_widths or []):  # xlsx width ≈ chars → px
                px = int(round(float(w) * 7)) + 6 if w else 90
                view.setColumnWidth(i + 2, max(40, min(px, 600)))
            for rng in self.model.merges or []:  # merged cells (shift +2 for recognition cols)
                try:
                    r1, c1, r2, c2 = rng
                    if (r2 - r1 + 1) > 1 or (c2 - c1 + 1) > 1:
                        view.setSpan(r1, c1 + 2, r2 - r1 + 1, c2 - c1 + 1)
                except Exception:
                    continue
            for grp in self.model.recog_merges or []:  # recognition cols merged per group (#5/#6)
                try:
                    r1, r2 = grp
                    if r2 > r1:
                        view.setSpan(r1, 0, r2 - r1 + 1, 1)
                        view.setSpan(r1, 1, r2 - r1 + 1, 1)
                except Exception:
                    continue
        # equalise the row-number (vertical header) width across both views so the frozen
        # band and the scrolling body keep their columns aligned (fixes column drift).
        # 行号宽度 = 大纲区(放 +/- 方框/连线) + 最大行号文字 + 余量(bug4)。
        vh_w = (
            _OutlineHeader.STRIP_W
            + self.fontMetrics().horizontalAdvance(str(max(self.model.rowCount(), 1)))
            + 10
        )
        for view in views:
            view.verticalHeader().setFixedWidth(vh_w)
        if self._frozen_top is not None:
            self._size_frozen_top()
        self._applied_recog = [
            (g[0], g[1]) for g in (self.model.recog_merges or [])
            if len(g) == 2 and g[1] > g[0]
        ]

    def _size_frozen_top(self) -> None:
        fr = self._freeze_n
        row_h = self._frozen_top.verticalHeader().defaultSectionSize() or 20
        header_h = self._frozen_top.horizontalHeader().height() or 28
        needed = header_h + fr * row_h + 4
        cap = 360  # 别让冻结区吃掉整屏; 超过则给冻结区自己的竖向滚动条
        if needed > cap:
            self._frozen_top.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            self._frozen_top.setFixedHeight(cap)
        else:
            self._frozen_top.setFixedHeight(needed)

    def _setup_freeze_sync(self) -> None:
        if self._frozen_top is None:
            return
        self.table.horizontalHeader().sectionResized.connect(
            lambda i, _o, n: self._frozen_top.setColumnWidth(i, n)
        )
        self._frozen_top.horizontalHeader().sectionResized.connect(
            lambda i, _o, n: self.table.setColumnWidth(i, n)
        )
        self.table.horizontalScrollBar().valueChanged.connect(
            self._frozen_top.horizontalScrollBar().setValue
        )

    def _setup_grouping(self) -> None:
        """Click a row number with ＋/－ to collapse / expand its Excel outline group."""
        if not self.model._groups:
            return
        for view in [self.table] + ([self._frozen_top] if self._frozen_top is not None else []):
            vh = view.verticalHeader()
            vh.setSectionsClickable(True)
            vh.sectionClicked.connect(self._toggle_group)

    def _toggle_group(self, row: int) -> None:
        grp = self.model._groups.get(row)
        if not grp:
            return
        start, end = grp
        collapsed = self.model.toggle_group(row)
        fr = self._freeze_n
        for r in range(start, end + 1):
            # hide/show each row in the view that owns it (frozen rows < fr live in the top view)
            if self._frozen_top is not None and r < fr:
                self._frozen_top.setRowHidden(r, collapsed)
            else:
                self.table.setRowHidden(r, collapsed)

    # ---- editing (M5) ----
    def _install_editing(self) -> None:
        """Enable cell editing: Cost Code dropdown delegate on col 0, edit triggers, and a
        right-click「设为/取消 汇总行」menu on the row-number gutter (left-click stays grouping)."""
        opts = self._index.dropdown_options() if self._index is not None else []
        delegate = CostCodeComboDelegate(opts, self)
        triggers = (
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.SelectedClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        for view in self._all_views():
            view.setEditTriggers(triggers)
            view.setItemDelegateForColumn(0, delegate)
            vh = view.verticalHeader()
            vh.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            vh.customContextMenuRequested.connect(
                lambda pos, v=view: self._on_vheader_menu(v, pos)
            )

    def _on_vheader_menu(self, view, pos) -> None:
        row = view.verticalHeader().logicalIndexAt(pos)
        if row < 0:
            return
        menu = QMenu(self)
        if row == self.model.summary_row_index():
            act = menu.addAction("取消汇总行")
        else:
            act = menu.addAction("设为汇总行（权威预算金额）")
        chosen = menu.exec(view.verticalHeader().mapToGlobal(pos))
        if chosen is act and act is not None:
            self.model.set_summary_row(row)

    def _setup_label_strip(self) -> None:
        """Pin a single-row「列标签确认行」above the sheet: one dropdown per ORIGINAL column
        (col 0/1 are the static recognition cols), aligned to the data columns and synced on
        width + horizontal scroll. Changing a label re-runs recognition + persists (#4 确认行)."""
        n = self.model.columnCount()
        strip = QTableWidget(1, n, self)
        strip.horizontalHeader().setVisible(False)
        strip.setVerticalHeaderLabels(["标签"])
        strip.verticalHeader().setFixedWidth(self.table.verticalHeader().width())
        strip.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        strip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        strip.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        strip.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        strip.setToolTip("列标签确认行：选每列对应的业务含义（Cost Code/名称/预算金额…），改后立即重识别")
        for c, name in enumerate(_RECOG_HEADERS):  # 静态识别列
            it = QTableWidgetItem(name)
            it.setFlags(Qt.ItemFlag.ItemIsEnabled)
            it.setBackground(QBrush(_RECOG_BG))
            it.setToolTip("软件识别列（自动识别，可在单元格手动改）")
            strip.setItem(0, c, it)
        field_at = {v: k for k, v in self.model._field_index_map().items()}  # original_col → field
        for c in range(2, n):
            oc = c - 2
            combo = QComboBox(strip)
            for value, label in COLUMN_FIELD_CHOICES:
                combo.addItem(label, value)
            ix = combo.findData(field_at.get(oc, ""))
            combo.setCurrentIndex(ix if ix >= 0 else 0)
            combo.currentIndexChanged.connect(
                lambda _idx, oc=oc, cb=combo: self._on_label_changed(oc, cb)
            )
            strip.setCellWidget(0, c, combo)
            self._label_combos[oc] = combo
            strip.setColumnWidth(c, self.table.columnWidth(c))
        strip.setColumnWidth(0, self.table.columnWidth(0))
        strip.setColumnWidth(1, self.table.columnWidth(1))
        probe = strip.cellWidget(0, 2) if n > 2 else None
        row_h = max(28, probe.sizeHint().height() + 6) if probe is not None else 28
        strip.setRowHeight(0, row_h)
        strip.setFixedHeight(row_h + 2)
        self.layout().insertWidget(0, strip)
        self._label_strip = strip
        # keep widths + horizontal scroll in lockstep with the main table
        self.table.horizontalHeader().sectionResized.connect(
            lambda i, _o, nw: strip.setColumnWidth(i, nw)
        )
        self.table.horizontalScrollBar().valueChanged.connect(
            strip.horizontalScrollBar().setValue
        )

    def _on_label_changed(self, oc: int, combo) -> None:
        cleared = self.model.set_column_label(oc, combo.currentData() or "")
        for other_oc in cleared:  # uniqueness cleared another column → reset its combo
            other = self._label_combos.get(other_oc)
            if other is not None and other is not combo:
                other.blockSignals(True)
                ix = other.findData("")
                other.setCurrentIndex(ix if ix >= 0 else 0)
                other.blockSignals(False)

    def _on_model_edited(self, recog_changed: bool = False) -> None:
        if recog_changed:
            self._apply_recog_merges()
        self._refresh_parsed_from_model()
        self._update_footer()
        self._persist()

    def _refresh_parsed_from_model(self) -> None:
        """Keep ``self._parsed`` in step with live edits so the footer / detail-sum recompute
        against fresh state (and a later reload re-reads identical DB content)."""
        self._parsed["snapshot"] = self.model.current_snapshot()
        self._parsed["column_label_map"] = self.model.label_map()
        self._parsed["summary_row_index"] = self.model.summary_row_index()
        self._parsed["budget_amount"] = self.model.summary_budget_amount()

    def _apply_recog_merges(self) -> None:
        """Re-apply recognition-column merge spans after recognition changed: reset the
        previously-spanned rows, then set the new groups (cols 0 + 1)."""
        for view in self._all_views():
            for (r1, _r2) in self._applied_recog:
                view.setSpan(r1, 0, 1, 1)
                view.setSpan(r1, 1, 1, 1)
            for grp in self.model.recog_merges or []:
                try:
                    r1, r2 = grp
                except (TypeError, ValueError):
                    continue
                if r2 > r1:
                    view.setSpan(r1, 0, r2 - r1 + 1, 1)
                    view.setSpan(r1, 1, r2 - r1 + 1, 1)
        self._applied_recog = [
            (g[0], g[1]) for g in (self.model.recog_merges or [])
            if len(g) == 2 and g[1] > g[0]
        ]

    def _persist(self) -> None:
        """Save the current edited state into the CURRENT version (no new version)."""
        if not self._editable or self._dao is None:
            return
        pid = self.project_id()
        if not pid:
            return
        try:
            self._dao.update_current(
                self._org_id, pid,
                snapshot=self.model.current_snapshot(),
                recognized=self.model.recognized_dict(),
                column_label_map=self.model.label_map(),
                summary_row_index=self.model.summary_row_index(),
                budget_amount=self.model.summary_budget_amount(),
            )
        except Exception as e:  # noqa: BLE001
            print(f"budget persist warning: {e}")

    def _detail_sum(self) -> float:
        from costflow.services.project_budget_workbook import leaf_detail_sum

        return leaf_detail_sum(
            self._parsed.get("snapshot") or {},
            self._parsed.get("column_label_map") or {},
            int(self._parsed.get("header_row_number") or 1),
            int(self._parsed.get("summary_row_index", -1)),
        )

    def _update_footer(self) -> None:
        amt = self._parsed.get("budget_amount")
        detail = self._detail_sum()
        amt_txt = "—" if amt is None else f"{float(amt):,.2f}"
        warn = ""
        if amt is not None and abs(float(amt) - detail) > 0.5:
            warn = "   ⚠ 与分项合计不一致"
        self.footer.setText(f"汇总行金额(权威)：{amt_txt}    分项合计核对：{detail:,.2f}{warn}")
