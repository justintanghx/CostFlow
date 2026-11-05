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
from typing import Any

from openpyxl.utils import get_column_letter
from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QStyledItemDelegate,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)
from costflow.services.i18n import t as _ui_t
from costflow.services.outline import classify_cost_code_level, compute_outline_groups
from costflow.views.outline_header import OutlineHeader

_RECOG_HEADERS = (
    ("wd.budget.recognition.cost_code", "Cost Code"),
    ("wd.budget.recognition.description_zh", "科目释义中文描述"),
)
_RECOG_BG = QColor("#EAF3FF")  # 浅蓝: 标记这两列是软件识别列
_SUMMARY_BG = QColor("#FFF3C4")  # 金色: 汇总行(权威预算金额行)整行高亮

# 列标签确认行可选的业务字段(值=识别/求和用的字段键, 与 budget_import 一致)。
COLUMN_FIELD_CHOICES = (
    ("", "wd.budget.field.none"),
    ("cost_code", "wd.budget.field.cost_code"),
    ("item", "wd.budget.field.item"),
    ("description", "wd.budget.field.description"),
    ("unit", "wd.budget.field.unit"),
    ("quantity", "wd.budget.field.quantity"),
    ("unit_price", "wd.budget.field.unit_price"),
    ("budget", "wd.budget.field.budget"),
    ("remark", "wd.budget.field.remark"),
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
    return {
        "values": [],
        "styles": {},
        "merges": [],
        "col_widths": [],
        "freeze_row": 0,
        "freeze_col": 0,
        "outline": [],
        "n_rows": 0,
        "n_cols": 0,
    }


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
        "source_declared_budget_amount": _col(
            "source_declared_budget_amount", _col("budget_amount", None)
        ),
        "authoritative_budget_amount": _col("authoritative_budget_amount", None),
        "budget_total_difference": _col("budget_total_difference", None),
        "budget_contribution_diagnostics": _col("budget_contribution_diagnostics", {}),
        "is_current": int(_col("is_current", 0) or 0),
        "header_row_number": int(_col("header_row_number", 0) or 0),
        "summary_row_index": int(_col("summary_row_index", -1) or -1),
        "summary_row_manual": int(_col("summary_row_manual", 0) or 0),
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
    # ★Bug1 修改记录补漏(owner 2026-06-24): 单元格编辑 (row, col, old, new) 信号 → 上层 widget 接到后
    # 写「修改记录」(audit_log, entity_type='budget')。col=0 是识别 Cost Code 覆盖, col≥2 是 Excel 数据列。
    cellEdited = pyqtSignal(int, int, str, str)

    def __init__(
        self,
        parsed: dict[str, Any] | None = None,
        parent=None,
        *,
        index=None,
        editable: bool = False,
    ):
        super().__init__(parent)
        self._index = index  # live CostCodeIndex (recognition + dropdown)
        self._editable = bool(editable)
        self.set_parsed(parsed or {})

    def set_parsed(self, parsed: dict[str, Any]) -> None:
        self.beginResetModel()
        grid = parsed.get("snapshot") if isinstance(parsed.get("snapshot"), dict) else _empty_grid()
        self._grid = grid  # keep the source dict (styles/merges/widths) for persistence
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
        # 汇总行是否「用户手动指定」(vs 导入时自动检测)。手动 → 科目视角预算只统计该行及以上
        # (owner Q2, Step 1b)。自动 / 旧库 → 0, 其下明细照计(向后兼容)。
        self._summary_manual = bool(parsed.get("summary_row_manual", 0))
        self._label_map = {str(k): v for k, v in (parsed.get("column_label_map") or {}).items()}
        self._current_version = bool(parsed.get("is_current"))
        self._refresh_recognition_layout()
        self._collapsed: set[int] = set()
        self.endResetModel()

    def _refresh_recognition_layout(self) -> None:
        """Rebuild current derived roles/groups after any classification edit."""
        self._footer_roles = {}
        if self._current_version:
            from costflow.services.project_budget_projection import (
                budget_footer_row_roles,
                field_index_map,
            )

            self._footer_roles = budget_footer_row_roles(
                self._values, field_index_map(self._label_map), self._header_row, self._summary_row,
            )
            self._recognized = {k: v for k, v in self._recognized.items()
                                if not (str(k).isdigit() and int(k) in self._footer_roles)
                                or v.get("override")}
            self.recog_merges = [span for span in self.recog_merges
                                 if not any(r in self._footer_roles for r in range(span[0], span[1] + 1))]
        self._levels = self._compute_levels()
        # 折叠分组优先按"科目层级"(每个有子项的分节都可折叠, 像预算大纲); 无科目码时回退 Excel 大纲。
        self._groups = self._compute_groups(self._levels) or self._compute_groups(self._outline)
        self._collapsed = set(getattr(self, "_collapsed", ())) & set(self._groups)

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
            if r in self._footer_roles:
                levels[r] = 0
                last = prev = 0
                continue
            row = self._values[r] if r < len(self._values) else []
            raw = row[cc_i] if (cc_i is not None and cc_i < len(row)) else ""
            lvl_code = classify_cost_code_level(raw)
            if lvl_code:
                lvl = lvl_code
                last = lvl
            elif any(str(x).strip() for x in row):
                lvl = (last + 1) if last else 1
            else:
                lvl = prev  # blank row inherits previous level (transparent to grouping)
            levels[r] = lvl
            prev = lvl
        return levels

    def _compute_groups(self, levels: list[int]) -> dict[int, tuple[int, int]]:
        """某行下一行更深=可折叠组开关; 组=后续更深行连续段(支持嵌套)。
        逻辑抽到 ``services.outline.compute_outline_groups`` 与主网格(大改造III B1)共用。"""
        return compute_outline_groups(levels)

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
                key, default = _RECOG_HEADERS[section]
                return _ui_t(key, default)
            return get_column_letter(section - 1)  # original col 0 → 'A'
        if role == Qt.ItemDataRole.DisplayRole:
            # 行号(折叠/展开状态改由 _OutlineHeader 在左侧画 Excel 式 +/- 方框, 见 bug4)。
            return str(section + 1)
        if role == Qt.ItemDataRole.ToolTipRole and section in self._groups:
            return _ui_t("wd.budget.outline_toggle_tip")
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
        # ★Bug1 修改记录补漏(owner 2026-06-24): 抓旧值, 发 cellEdited 信号供上层写审计。
        _old_text = str(row[oc] or "")
        row[oc] = text
        self.dataChanged.emit(index, index)
        recog_changed = False
        if oc in self._recog_source_cols():
            self._recompute()  # 改了 Cost Code/名称/描述 列 → 该行重识别
            recog_changed = True
        self.cellEdited.emit(r, c, _old_text, text)
        self.edited.emit(recog_changed)
        return True

    # ---- editing helpers ----
    def _field_index_map(self) -> dict[str, int]:
        from costflow.services.project_budget_workbook import field_index_map

        return field_index_map(self._label_map)

    def _recog_source_cols(self) -> set[int]:
        f2i = self._field_index_map()
        return {f2i[k] for k in ("cost_code", "item", "description", "quantity", "unit", "unit_price", "budget") if k in f2i}

    def _recompute(self) -> None:
        """Full recognition re-run (manual overrides kept); repaint the recognition cols."""
        from costflow.services.project_budget_workbook import recompute_recognition

        recognized, recog_merges = recompute_recognition(
            self.current_snapshot(),
            self._label_map,
            self._header_row,
            self._summary_row,
            self._index,
            prior=self._recognized,
        )
        self._recognized = recognized
        self.recog_merges = recog_merges
        self._refresh_recognition_layout()
        if self._n_rows:
            self.dataChanged.emit(self.index(0, 0), self.index(self._n_rows - 1, 1))

    def _set_cost_code_override(self, r: int, text: str) -> bool:
        text = (text or "").strip()
        # ★Bug1 修改记录补漏(owner 2026-06-24): 抓旧识别码用于审计。
        _old_cc = ""
        try:
            _old_cc = str((self._recognized.get(str(r)) or {}).get("cost_code") or "")
        except Exception:
            _old_cc = ""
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
        self.cellEdited.emit(r, 0, _old_cc, cc)
        self.edited.emit(True)
        return True

    def recog_merge_group_for_row(self, row: int):
        """H1: 返回包含 ``row`` 的识别合并组 ``(r1, r2)``(r2>r1); 不在任何多行合并组里返回 None。"""
        for g in self.recog_merges or []:
            try:
                r1, r2 = g
            except (TypeError, ValueError):
                continue
            if r2 > r1 and r1 <= row <= r2:
                return (r1, r2)
        return None

    def unmerge_recognition_group(self, row: int) -> bool:
        """H1(owner 2026-06-23): 取消「识别合并单元格」。识别把不属于同一科目的连续行(子科目码不在
        标准库→继承上一行的码)合并了 → 该组除**首行**外其余行置空 override(不再继承同码), 合并即被
        打散: 首行保留识别码, 其余行留空(用户可改其码或留空)。空 override 会被 recompute 保留(不重识别)。"""
        grp = self.recog_merge_group_for_row(row)
        if grp is None:
            return False
        r1, r2 = grp
        for r in range(r1 + 1, r2 + 1):
            self._recognized[str(r)] = {"cost_code": "", "desc_zh": "", "override": True}
        self._recompute()
        self.edited.emit(True)
        return True

    def set_summary_row(self, r: int) -> int:
        """Toggle the 汇总行 (click the same row again to clear). Returns new index (-1)."""
        r = int(r)
        new = -1 if r == self._summary_row else r
        old = self._summary_row
        self._summary_row = new
        # 右键设/清汇总行 = 用户手动操作: 设到某行→手动(其下明细不计入); 再点同行清除→回到「无手动汇总行」。
        self._summary_manual = new != -1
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

    def summary_row_manual(self) -> bool:
        """True 当汇总行由用户手动指定(非导入自动检测)。Step 1b: 科目视角据此裁剪其下明细。"""
        return bool(self._summary_manual)

    def summary_budget_amount(self):
        from costflow.services.project_budget_workbook import summary_amount

        return summary_amount(self.current_snapshot(), self._label_map, self._summary_row)


class CostCodeComboDelegate(QStyledItemDelegate):
    """识别 Cost Code 列(col 0)编辑器 —— 与流程视角「识别Cost Code」单元格**一模一样**的搜索浮层
    下拉(``grid.FilterDropdownEditor``: 顶部搜索框 + 宽列表 + 中英同义词过滤), 但**单选**
    (一行预算只对一个科目)。owner 2026-06-13。选项 = 字典 ``dropdown_options()``(combined "code 描述")。"""

    def __init__(self, options, parent=None):
        super().__init__(parent)
        # 首位空串 = 允许清空(与旧 combo 一致); 去重保序。
        self._options = [""] + [o for o in (options or []) if o]

    def createEditor(self, parent, option, index):
        from .grid import FilterDropdownEditor

        current = str(index.data(Qt.ItemDataRole.EditRole) or "")
        ed = FilterDropdownEditor(self._options, current, parent)
        ed.list_item_clicked.connect(lambda: self.commitData.emit(ed))
        return ed

    def setEditorData(self, editor, index):
        from .grid import FilterDropdownEditor

        if isinstance(editor, FilterDropdownEditor):
            editor.set_value(str(index.data(Qt.ItemDataRole.EditRole) or ""))
            return
        super().setEditorData(editor, index)

    def setModelData(self, editor, model, index):
        from .grid import FilterDropdownEditor

        if isinstance(editor, FilterDropdownEditor):
            model.setData(index, editor.currentText(), Qt.ItemDataRole.EditRole)
            return
        super().setModelData(editor, model, index)

    def updateEditorGeometry(self, editor, option, index):
        from .grid import FilterDropdownEditor

        if isinstance(editor, FilterDropdownEditor):
            r = option.rect
            w = max(editor._list.minimumWidth() + 8, r.width())
            h = editor.sizeHint().height() or (36 + editor._list.height() + 10)
            total_h = r.height() + h
            # bug(owner 2026-06-24): 最下面几行点开下拉, 默认向下展开会被可视区底缘裁掉、看不见选项 →
            # 底部放不下就**向上弹**(底边贴单元格底缘), 与主网格 grid.GridDelegate._place_editor 同口径。
            # 编辑器父 = 视图 viewport, 其高 = 可视区高。
            top = r.top()
            vp = editor.parentWidget()
            vp_h = vp.height() if vp is not None else (top + total_h)
            if top + total_h > vp_h:
                top = max(0, r.bottom() - total_h)
            editor.setGeometry(r.left(), top, w, total_h)
            return
        super().updateEditorGeometry(editor, option, index)


# bug4 的 +/- 大纲表头已抽到 ``views/outline_header.py`` 与主网格(大改造III B1)共用;
# 保留别名兼容既有引用(_init_view / _apply_layout)与测试(test_budget_outline_header)。
_OutlineHeader = OutlineHeader


class BudgetSheetWidget(QWidget):
    """A single project's budget sheet, rendered ~1:1 with the source Excel.

    When ``editable`` (current version): data cells + the Cost Code column accept edits,
    right-clicking a row number picks the 汇总行, and every change persists to the current
    version via ``dao.update_current`` (no new version). ``editable=False`` (history
    snapshot) renders read-only.
    """

    def __init__(
        self,
        parsed: dict[str, Any] | None = None,
        parent=None,
        *,
        dao=None,
        index=None,
        org_id: str = "local",
        editable: bool = True,
    ):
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
        # B-3: Ctrl+滚轮 视角内缩放(行高基准 20); 冻结表头 _frozen_top 联动同步缩放, 不错位。
        from costflow.views.shell.view_zoom import install_table_zoom

        install_table_zoom(self.table, base_row_height=20, linked=[self._frozen_top])

        self.footer = QLabel(self)
        self.footer.setStyleSheet("padding:2px 6px; font-weight:bold; color:#1f2937;")
        layout.addWidget(self.footer)
        self.diagnostics_button = QPushButton(_ui_t("budget.diagnostics.title"), self)
        self.diagnostics_button.clicked.connect(self._show_budget_diagnostics)
        layout.addWidget(self.diagnostics_button)

        self._apply_layout()
        self._setup_freeze_sync()
        self._setup_grouping()
        self._setup_outline_corner()  # 大改造III Stage2: 左上角 Excel 行列 outline 格子
        self._update_footer()
        if self._editable:
            self.model.edited.connect(self._on_model_edited)
            # ★Bug1 修改记录补漏(owner 2026-06-24): 项目预算单元格编辑写「修改记录」(audit_log)。
            self.model.cellEdited.connect(self._log_cell_edit)
            self._install_editing()
            self._setup_label_strip()

    # 大改造III Stage2(owner 2026-06-13): 项目预算视角左上角 Excel 行列 outline 格子。
    # 行 = 按 Cost Code 层级折叠(复用 model._levels); 列 = 列集切换(按字段)。
    # 新导入预算 tab 复用上次级别(类级 _shared_level)。
    _shared_level = (4, 4)  # (row_level, col_level), 会话内各预算 tab 共享
    # 条1(owner): 列签1=最简(只 Cost Code + 预算金额); 列签2及以上=还原全部列(级别未定义即"全部")。
    # 旧版定义了 2/3 两个中间集 → owner「点列签2只显示部分列没有还原」。现只留 1, 2+ 自动=全部。
    _BUDGET_COL_SETS = {1: ["recog_cost_code", "budget"]}
    _shared_col_sets = None  # 右键自定义「最简列」后会话内各预算 tab 共享(None=出厂默认)

    def _budget_col_field(self, c: int):
        """模型列 c → 字段键(供列集切换)。c0/c1=识别列; c≥2=Excel 列按 label_map 取字段。"""
        if c == 0:
            return "recog_cost_code"
        if c == 1:
            return "recog_desc_zh"
        return self.model._label_map.get(str(c - 2))

    def _col_sets(self) -> dict:
        """当前生效列集: 右键自定义(会话级)优先, 否则出厂默认(仅列签1=最简)。"""
        src = BudgetSheetWidget._shared_col_sets or BudgetSheetWidget._BUDGET_COL_SETS
        return {int(k): list(v) for k, v in src.items() if v}

    def _setup_outline_corner(self) -> None:
        from .outline_corner import TableOutlineCorner

        self._outline_corner = TableOutlineCorner(
            self.table,
            levels_provider=lambda: getattr(self.model, "_levels", []) or [],
            col_field=self._budget_col_field,
            column_sets=self._col_sets(),
            mandatory=("recog_cost_code",),
            extra_views=([self._frozen_top] if self._frozen_top is not None else []),
            base_hidden=lambda r: r < self._freeze_n,  # 主表本就隐藏冻结表头行, 折叠不可反隐藏
            # 冻结表头在上 → 角落格子钉在冻结视图左上角(整张表最顶), 而非线项表中部。
            position_view=(self._frozen_top if self._frozen_top is not None else self.table),
            on_change=self._on_budget_outline_change,
            on_config=self._on_budget_outline_config,  # 条1: 右键配置「最简」列(原来漏接 → 右键无反应)
        )
        r, c = BudgetSheetWidget._shared_level
        self._outline_corner.set_levels(r, c)
        self._outline_corner.reapply()

    def _on_budget_outline_change(self, row_lv: int, col_lv: int) -> None:
        BudgetSheetWidget._shared_level = (row_lv, col_lv)  # 新预算 tab 自动复用(owner)

    def _budget_column_options(self) -> list:
        """当前预算表的可配置列 [(字段键, 列名)](去重, 按列序)。供右键配置「最简」列。"""
        from PyQt6.QtCore import Qt

        out: list = []
        seen: set = set()
        for c in range(self.model.columnCount()):
            field = self._budget_col_field(c)
            if not field or field in seen:
                continue
            seen.add(field)
            label = self.model.headerData(c, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole)
            out.append((field, str(label or field)))
        return out

    def _on_budget_outline_config(self) -> None:
        """条1: 右键左上角格子 → 配置「列签1(最简)」保留哪些列(列签2+ 恒为全部, 不可配)。"""
        from PyQt6.QtWidgets import QDialog

        from .cost_code_column_level_dialog import CostCodeColumnLevelDialog

        cur = self._col_sets()
        dlg = CostCodeColumnLevelDialog(
            options=self._budget_column_options(),
            mandatory=["recog_cost_code"],
            defaults={1: list(cur.get(1) or ["recog_cost_code", "budget"])},
            levels=(1,),
            title="配置「最简」列（折叠时保留哪些列）",
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        res = dlg.result_sets()
        BudgetSheetWidget._shared_col_sets = {1: res.get(1) or ["recog_cost_code", "budget"]}
        self._outline_corner.set_column_sets(self._col_sets())
        self._outline_corner.reapply()

    def project_id(self) -> str:
        return str(self._parsed.get("project_id") or "")

    def _all_views(self) -> list:
        return [self.table] + ([self._frozen_top] if self._frozen_top is not None else [])

    def _init_view(self, view: QTableView, *, frozen: bool) -> None:
        view.setModel(self.model)
        view.span_origin_map = self._selection_span_origins
        view.setVerticalHeader(_OutlineHeader(view))  # bug4: Excel/WPS 式 +/- 大纲表头
        view.setAlternatingRowColors(False)
        view.setShowGrid(True)
        view.setWordWrap(False)
        view.verticalHeader().setDefaultSectionSize(20)
        hh = view.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setDefaultSectionSize(90)
        # bug(owner 2026-06-24): 支持 Excel 式区域选择 → Ctrl+C/Ctrl+V 复制粘贴整块(见 eventFilter)。
        view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        fr = self._freeze_n
        if frozen:
            view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            for r in range(self.model.rowCount()):
                view.setRowHidden(r, r >= fr)  # frozen view = only the top rows
        elif self._frozen_top is not None:
            view.horizontalHeader().hide()  # the frozen-top view shows the column letters
            for r in range(fr):
                view.setRowHidden(r, True)  # the frozen rows live in the top view only

    def _selection_span_origins(self):
        origins = {}
        spans = [(r1, c1 + 2, r2, c2 + 2) for r1, c1, r2, c2 in self.model.merges or ()]
        spans.extend((r1, column, r2, column)
                     for r1, r2 in self.model.recog_merges or () for column in (0, 1))
        for r1, c1, r2, c2 in spans:
            for row in range(max(0, r1), min(self.model.rowCount(), r2 + 1)):
                for column in range(max(0, c1), min(self.model.columnCount(), c2 + 1)):
                    origins[row, column] = (r1, c1)
        return origins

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
            (g[0], g[1]) for g in (self.model.recog_merges or []) if len(g) == 2 and g[1] > g[0]
        ]

    def _size_frozen_top(self) -> None:
        fr = self._freeze_n
        row_h = self._frozen_top.verticalHeader().defaultSectionSize() or 20
        header_h = self._frozen_top.horizontalHeader().height() or 28
        # 条24: 按「当前可见」的冻结行算高度 —— 折叠掉冻结 band 内的组后冻结区收缩、不留空隙。
        visible_fr = sum(1 for r in range(fr) if not self._frozen_top.isRowHidden(r))
        needed = header_h + visible_fr * row_h + 4
        cap = 360  # 别让冻结区吃掉整屏; 超过则给冻结区自己的竖向滚动条
        if needed > cap:
            self._frozen_top.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            self._frozen_top.setFixedHeight(cap)
        else:
            self._frozen_top.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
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
        touched_frozen = False
        for r in range(start, end + 1):
            # hide/show each row in the view that owns it (frozen rows < fr live in the top view)
            if self._frozen_top is not None and r < fr:
                self._frozen_top.setRowHidden(r, collapsed)
                touched_frozen = True
            else:
                self.table.setRowHidden(r, collapsed)
        if touched_frozen:
            self._size_frozen_top()  # 条24: 冻结 band 内折叠/展开后收缩/恢复冻结区高度, 不留空隙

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
            view.installEventFilter(self)  # bug D2: 捕获 Delete 清空当前格(识别 Cost Code 等)
            vh = view.verticalHeader()
            vh.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            vh.customContextMenuRequested.connect(lambda pos, v=view: self._on_vheader_menu(v, pos))

    def eventFilter(self, obj, event):  # type: ignore[override]
        """项目预算视角键盘处理(编辑器打开时焦点在编辑器上、不进这里, 故只作用于"选中单元格"态):
        - bug D2(2026-06-23): Delete/Backspace 清空当前格(识别 Cost Code 置空 override / 数值列清空)。
        - bug(2026-06-24): Ctrl+C 复制选区、Ctrl+V 从当前格起粘贴(Excel 式, 解决"没法复制粘贴")。
        """
        from PyQt6.QtCore import QEvent
        from PyQt6.QtGui import QKeySequence

        if event.type() == QEvent.Type.KeyPress and obj in self._all_views():
            if event.matches(QKeySequence.StandardKey.Copy):  # 复制(只读也允许, 方便看/导出)
                self._copy_selection(obj)
                return True
            if self._editable and event.matches(QKeySequence.StandardKey.Paste):
                self._paste_clipboard(obj)
                return True
            if self._editable and event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                ix = obj.currentIndex()
                if ix.isValid() and self.model.setData(ix, "", Qt.ItemDataRole.EditRole):
                    return True
        return super().eventFilter(obj, event)

    def _copy_selection(self, view) -> None:
        """选中单元格 → 制表符/换行分隔文本 → 剪贴板(可直接粘进 Excel)。无选区取当前格。"""
        from PyQt6.QtWidgets import QApplication

        sm = view.selectionModel()
        sel = list(sm.selectedIndexes()) if sm is not None else []
        if not sel:
            ix = view.currentIndex()
            if not ix.isValid():
                return
            sel = [ix]
        sel.sort(key=lambda ix: (ix.row(), ix.column()))
        rows: list[list[str]] = []
        line: list[str] = []
        cur = sel[0].row()
        for ix in sel:
            if ix.row() != cur:
                rows.append(line)
                line = []
                cur = ix.row()
            line.append(str(self.model.data(ix, Qt.ItemDataRole.DisplayRole) or ""))
        rows.append(line)
        QApplication.clipboard().setText("\n".join("\t".join(r) for r in rows))

    def _paste_clipboard(self, view) -> None:
        """剪贴板(制表符=列, 换行=行)→ 从当前格起逐格写入; 只写可编辑格(中文描述列/只读格自动跳过),
        经模型 setData → 改识别码/数值并触发重识别, 与手动编辑同路径。"""
        from PyQt6.QtWidgets import QApplication

        ix = view.currentIndex()
        if not ix.isValid():
            return
        text = QApplication.clipboard().text() or ""
        if not text:
            return
        rows = [ln.split("\t") for ln in text.splitlines()]
        for dr, line in enumerate(rows):
            for dc, val in enumerate(line):
                tgt = self.model.index(ix.row() + dr, ix.column() + dc)
                if tgt.isValid() and (self.model.flags(tgt) & Qt.ItemFlag.ItemIsEditable):
                    self.model.setData(tgt, val, Qt.ItemDataRole.EditRole)

    def _on_vheader_menu(self, view, pos) -> None:
        row = view.verticalHeader().logicalIndexAt(pos)
        if row < 0:
            return
        menu = QMenu(self)
        if row == self.model.summary_row_index():
            act = menu.addAction(_ui_t("ui.view.budget_sheet.on_vheader_menu.action"))
        else:
            act = menu.addAction(_ui_t("ui.view.budget_sheet.on_vheader_menu.action_2"))
        # H1(owner 2026-06-23): 该行处于「识别合并」组(识别把不同科目的行错并了)→ 提供取消合并。
        act_unmerge = (
            menu.addAction(_ui_t("ui.view.budget_sheet.on_vheader_menu.action_3"))
            if self.model.recog_merge_group_for_row(row) is not None
            else None
        )
        chosen = menu.exec(view.verticalHeader().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen is act:
            self.model.set_summary_row(row)
        elif chosen is act_unmerge:
            self.model.unmerge_recognition_group(row)  # edited 信号 → _on_model_edited 重贴合并+持久化

    def _setup_label_strip(self) -> None:
        """Pin a single-row「列标签确认行」above the sheet: one dropdown per ORIGINAL column
        (col 0/1 are the static recognition cols), aligned to the data columns and synced on
        width + horizontal scroll. Changing a label re-runs recognition + persists (#4 确认行)."""
        n = self.model.columnCount()
        strip = QTableWidget(1, n, self)
        strip.horizontalHeader().setVisible(False)
        strip.setVerticalHeaderLabels([_ui_t("ui.chrome.label")])
        strip.verticalHeader().setFixedWidth(self.table.verticalHeader().width())
        strip.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        strip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        strip.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        strip.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        strip.setToolTip(_ui_t("ui.chrome.column_label_confirmation_row_select_the_business_meaning_of_each_column_cost_code_name_budget_amount_recognition_updates_immediately_after_changing"))
        for c, (key, default) in enumerate(_RECOG_HEADERS):  # 静态识别列
            it = QTableWidgetItem(_ui_t(key, default))
            it.setFlags(Qt.ItemFlag.ItemIsEnabled)
            it.setBackground(QBrush(_RECOG_BG))
            it.setToolTip(_ui_t("ui.chrome.software_recognition_column_auto_recognized_can_manually_edit_in_cell"))
            strip.setItem(0, c, it)
        field_at = {v: k for k, v in self.model._field_index_map().items()}  # original_col → field
        for c in range(2, n):
            oc = c - 2
            combo = QComboBox(strip)
            for value, key in COLUMN_FIELD_CHOICES:
                combo.addItem(_ui_t(key), value)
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
        self.table.horizontalScrollBar().valueChanged.connect(strip.horizontalScrollBar().setValue)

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

    def _log_cell_edit(self, row: int, col: int, old_text: str, new_text: str) -> None:
        """★Bug1 修改记录补漏(owner 2026-06-24): 项目预算单元格编辑 → audit_log(entity_type='budget')。

        - ``field_key`` 给可读名: col=0 → 「识别 Cost Code」; col≥2 → 该 Excel 列的 label_map 字段名;
        - ``entity_key`` = project_id + 行号(``{pid}::r{row}``), 让单格历史可聚合;
        - ``project_id/name`` 跟随当前预算所在项目, 让按项目筛能见。
        失败只打印不阻断编辑。"""
        if self._dao is None or getattr(self._dao, "api_authoritative", False):
            return
        db = getattr(self._dao, "db", None)
        if db is None:
            return
        try:
            from costflow.db import ChangeLogDAO

            pid = self.project_id()
            pname = str(self._parsed.get("project_name") or "")
            if col == 0:
                field = "识别 Cost Code"
            else:
                oc = col - 2
                field = str(self.model._label_map.get(str(oc)) or f"col{oc}")
            # 登录用户: 顶层窗口(MainWindow) 已混入 _v2_current_user_name; 取不到则留空。
            user = ""
            try:
                wnd = self.window()
                if wnd is not None and hasattr(wnd, "_v2_current_user_name"):
                    user = str(wnd._v2_current_user_name() or "")
            except Exception:
                user = ""
            ChangeLogDAO(db).log_modify(
                entity_type="budget",
                entity_key=f"{pid}::r{int(row)}",
                field_key=field,
                old_value=str(old_text or ""),
                new_value=str(new_text or ""),
                project_id=str(pid or ""),
                project_name=pname,
                created_by=user,
                source_window="项目预算工作簿",
            )
        except Exception as e:
            print(f"budget cell audit warning: {e}")

    def retranslate(self) -> None:
        if self.model.columnCount() > 0:
            self.model.headerDataChanged.emit(
                Qt.Orientation.Horizontal,
                0,
                self.model.columnCount() - 1,
            )
        if self._label_strip is not None:
            self._label_strip.setVerticalHeaderLabels([_ui_t("ui.chrome.label")])
            self._label_strip.setToolTip(
                _ui_t("ui.chrome.column_label_confirmation_row_select_the_business_meaning_of_each_column_cost_code_name_budget_amount_recognition_updates_immediately_after_changing")
            )
            for c, (key, default) in enumerate(_RECOG_HEADERS):
                item = self._label_strip.item(0, c)
                if item is not None:
                    item.setText(_ui_t(key, default))
                    item.setToolTip(_ui_t("ui.chrome.software_recognition_column_auto_recognized_can_manually_edit_in_cell"))
            for _oc, combo in self._label_combos.items():
                current = combo.currentData()
                combo.blockSignals(True)
                combo.clear()
                for value, key in COLUMN_FIELD_CHOICES:
                    combo.addItem(_ui_t(key), value)
                idx = combo.findData(current)
                combo.setCurrentIndex(idx if idx >= 0 else 0)
                combo.blockSignals(False)
        self._update_footer()

    def _refresh_parsed_from_model(self) -> None:
        """Keep ``self._parsed`` in step with live edits so the footer / detail-sum recompute
        against fresh state (and a later reload re-reads identical DB content)."""
        self._parsed["snapshot"] = self.model.current_snapshot()
        self._parsed["column_label_map"] = self.model.label_map()
        self._parsed["summary_row_index"] = self.model.summary_row_index()
        self._parsed["summary_row_manual"] = int(self.model.summary_row_manual())
        self._parsed["budget_amount"] = self.model.summary_budget_amount()
        self._parsed.pop("budget_contribution_diagnostics", None)

    def _apply_recog_merges(self) -> None:
        """Re-apply recognition-column merge spans after recognition changed: reset the
        previously-spanned rows, then set the new groups (cols 0 + 1)."""
        for view in self._all_views():
            for r1, _r2 in self._applied_recog:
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
            (g[0], g[1]) for g in (self.model.recog_merges or []) if len(g) == 2 and g[1] > g[0]
        ]

    def _restore_persisted_current(self, project_id: str) -> None:
        db = getattr(self._dao, "db", None)
        if db is None:
            return
        try:
            from costflow.db import ProjectBudgetVersionDAO

            current = ProjectBudgetVersionDAO(db).current_for_project(self._org_id, project_id)
            if current is None:
                return
            self._parsed = parse_version_row(current)
            self.model.set_parsed(self._parsed)
            self._apply_layout()
            self._apply_recog_merges()
            self._update_footer()
            if self._label_strip is None:
                return
            for oc, combo in self._label_combos.items():
                target = self.model._label_map.get(str(oc), "")
                idx = combo.findData(target)
                if idx < 0:
                    idx = 0
                combo.blockSignals(True)
                combo.setCurrentIndex(idx)
                combo.blockSignals(False)
        except Exception as restore_exc:  # noqa: BLE001
            print(f"budget persist restore warning: {restore_exc}")

    def _persist(self) -> None:
        """Save the current edited state into the CURRENT version (no new version)."""
        if not self._editable or self._dao is None:
            return
        pid = self.project_id()
        if not pid:
            return
        try:
            self._dao.update_current(
                self._org_id,
                pid,
                snapshot=self.model.current_snapshot(),
                recognized=self.model.recognized_dict(),
                column_label_map=self.model.label_map(),
                summary_row_index=self.model.summary_row_index(),
                summary_row_manual=self.model.summary_row_manual(),
                budget_amount=self.model.summary_budget_amount(),
            )
        except Exception as e:  # noqa: BLE001
            print(f"budget persist warning: {e}")
            QMessageBox.warning(self, _ui_t("ui.view.budget_sheet.persist.title"), _ui_error_message('ui.view.budget_sheet.persist.message', e, context='budget_sheet._persist'))
            self._restore_persisted_current(pid)

    def _detail_sum(self) -> float:
        authoritative = self._parsed.get("authoritative_budget_amount")
        if authoritative is not None:
            return float(authoritative)
        from costflow.services.project_budget_workbook import leaf_detail_sum

        return leaf_detail_sum(
            self._parsed.get("snapshot") or {},
            self._parsed.get("column_label_map") or {},
            int(self._parsed.get("header_row_number") or 1),
            int(self._parsed.get("summary_row_index", -1)),
        )

    def _update_footer(self) -> None:
        self.diagnostics_button.setVisible(bool(self._parsed.get("budget_contribution_diagnostics")))
        self.footer.setText(
            _budget_footer_text(
                self._parsed.get(
                    "source_declared_budget_amount",
                    self._parsed.get("budget_amount"),
                ),
                self._detail_sum(),
            )
        )

    def _show_budget_diagnostics(self) -> None:
        from costflow.views.budget_diagnostics import BudgetDiagnosticsDialog

        dialog = BudgetDiagnosticsDialog(self._parsed.get("budget_contribution_diagnostics") or {}, self)
        dialog.sourceRequested.connect(self._jump_to_budget_source)
        dialog.exec()

    def _jump_to_budget_source(self, version_id: str, row: int) -> None:
        if version_id != str(self._parsed.get("version_id") or "") or not 0 <= row < self.model.rowCount():
            return
        for parent_row in sorted(tuple(self.model._collapsed)):
            start, end = self.model._groups[parent_row]
            if start <= row <= end:
                self._toggle_group(parent_row)
        view = self._frozen_top if self._frozen_top is not None and row < self._freeze_n else self.table
        view.setRowHidden(row, False)
        column = next((int(key) + 2 for key, value in self.model.label_map().items() if value == "budget"), 0)
        index = self.model.index(row, column)
        view.setCurrentIndex(index)
        view.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
        view.setFocus()


def _budget_footer_text(amount: object, detail: float) -> str:
    from costflow.services.i18n import t as _t

    amount_text = "—" if amount is None else f"{float(amount):,.2f}"
    detail_text = f"{float(detail):,.2f}"
    warning = ""
    if amount is not None and abs(float(amount) - float(detail)) > 0.5:
        warning = _t("wd.budget.footer_warn")
    return _t("wd.budget.footer").format(
        amount=amount_text,
        detail=detail_text,
        warn=warning,
    )
