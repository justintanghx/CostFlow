"""Widget, dialog and table-model classes used by the CostFlow app shell.

Extracted verbatim from ``CostFlow.py`` (behavior preserved). These are PyQt
view-layer classes; any reference to the main window is via the ``parent`` /
``parent_window`` passed in at runtime, so there is no import dependency back
into the monolith.
"""

from __future__ import annotations

import time
from datetime import datetime

from PyQt6.QtCore import (
    QAbstractTableModel,
    QDate,
    QEvent,
    QModelIndex,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QKeySequence,
    QShortcut,
    QStandardItem,
    QStandardItemModel,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStyle,
    QTableView,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from costflow.services.error_guard import safe_error_message as _ui_error_message
from costflow.services.i18n import t as _ui_t
from costflow.text_utils import (
    attachment_display,
    clean_text,
    normalize_for_search,
    split_filter_terms,
)
from costflow.views.grid_columns import column_title
from costflow.views.search_result_list import CellMatches, SearchResultList


def _attachment_display(record: dict) -> str:
    return attachment_display(record.get("has_attachment"), record.get("attachment_count"))


class CheckableComboBox(QComboBox):
    checkedChanged = pyqtSignal()

    def __init__(self, placeholder="请选择", parent=None, line_edit_read_only=True):
        super().__init__(parent)
        self.placeholder = placeholder
        self._keep_popup_open = False
        self.setModel(QStandardItemModel(self))
        self.view().pressed.connect(self.toggle_item)
        self.setEditable(True)
        self.lineEdit().setReadOnly(line_edit_read_only)
        self.lineEdit().setPlaceholderText(placeholder)
        # #20(owner 2026-06-18): 下拉筛选框「一键清空」——已选时行尾出现 ✕, 点一下清掉全部勾选,
        # 不用再展开逐个取消。已选项本就显示在框里(refresh_text)。
        clear_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_LineEditClearButton)
        self._clear_action = self.lineEdit().addAction(
            clear_icon, QLineEdit.ActionPosition.TrailingPosition
        )
        self._clear_action.setToolTip(_ui_t("ui.chrome.clear_selected"))
        self._clear_action.triggered.connect(self._on_clear_all)
        self._clear_action.setVisible(False)

    def _on_clear_all(self):
        self.set_all_checked(False)

    def add_check_item(self, text, data=None, checked=False):
        item = QStandardItem(text)
        item.setData(data if data is not None else text)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
        item.setData(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
        self.model().appendRow(item)
        self.refresh_text()

    def clear_items(self):
        self.model().clear()
        self.refresh_text()

    def toggle_item(self, index):
        item = self.model().itemFromIndex(index)
        if not item:
            return
        checked = item.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
        item.setData(Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        self.refresh_text()
        self._keep_popup_open = True
        self.checkedChanged.emit()

    def hidePopup(self):
        if self._keep_popup_open:
            self._keep_popup_open = False
            return
        super().hidePopup()

    def checked_data(self):
        data = []
        for row in range(self.model().rowCount()):
            item = self.model().item(row)
            if item.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked:
                data.append(item.data())
        return data

    def checked_texts(self):
        texts = []
        for row in range(self.model().rowCount()):
            item = self.model().item(row)
            if item.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked:
                texts.append(item.text())
        return texts

    def items_data(self):
        items = []
        for row in range(self.model().rowCount()):
            item = self.model().item(row)
            items.append((item.text(), item.data()))
        return items

    def set_checked_data(self, values):
        values = set(values)
        for row in range(self.model().rowCount()):
            item = self.model().item(row)
            state = Qt.CheckState.Checked if item.data() in values else Qt.CheckState.Unchecked
            item.setData(state, Qt.ItemDataRole.CheckStateRole)
        self.refresh_text()
        self.checkedChanged.emit()

    def set_all_checked(self, checked):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.model().rowCount()):
            self.model().item(row).setData(state, Qt.ItemDataRole.CheckStateRole)
        self.refresh_text()
        self.checkedChanged.emit()

    def refresh_text(self):
        texts = self.checked_texts()
        if not texts:
            display = ""
        elif len(texts) <= 3:
            display = "、".join(texts)
        else:
            display = _ui_t("ui.view.app_widgets.refresh_text.text").format(count=len(texts))
        self.lineEdit().setText(display)
        # #20: 有勾选才显示「清空」✕(setup 阶段 add_check_item 也会调到这里, 故 guard)。
        if getattr(self, "_clear_action", None) is not None:
            self._clear_action.setVisible(bool(texts))


class CheckListWidget(QListWidget):
    """带 checkbox 的筛选列表，统一的「所见即所得」勾选机制 (owner ROUND4 ④, Excel/WPS 式)。

    - 点行 **或** 点 checkbox 都切换勾选，且整行**只切换一次**：覆写 mouseReleaseEvent
      自己切换并吞掉事件，绕开 Qt 默认委托在点 indicator 时再切一次导致的「双触发抵消」。
    - SelectionMode = NoSelection：去掉「多选高亮」这个独立状态，杜绝「高亮 ≠ 勾选」的
      口径错位（旧 bug：高亮 3 行被算成已选）。勾选(CheckState)是唯一筛选口径。
    - setCheckState 会照常发 itemChanged，下游统计/写回逻辑无需改动。
    - show_only_btn=True：鼠标悬停在某行时，该行右侧出现「仅选此项」悬浮按钮
      (WPS 式, 不需右键)；点击后只勾选该行, 其余全不选。
    """

    def __init__(self, parent=None, *, show_only_btn: bool = False, only_callback=None):
        super().__init__(parent)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._hover_item = None
        self._only_btn = None
        self._only_callback = only_callback
        if show_only_btn:
            self.viewport().setMouseTracking(True)
            self.viewport().installEventFilter(self)
            self._only_btn = QPushButton(_ui_t("ui.chrome.only_this"), self.viewport())
            self._only_btn.setFixedHeight(20)
            self._only_btn.setStyleSheet(
                "QPushButton{background:#1A73E8;color:white;border:none;"
                "border-radius:3px;padding:0 6px;font-size:11px;}"
                "QPushButton:hover{background:#1557B0;}"
            )
            self._only_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._only_btn.hide()
            self._only_btn.clicked.connect(self._on_only_btn_clicked)

    def _on_only_btn_clicked(self) -> None:
        item = self._hover_item
        if item is None:
            return
        if self._only_callback is not None:
            self._only_callback(item)
            return
        # Default: 仅勾选该行, 其余全不选(结束时 emit itemChanged 一次)。
        self.blockSignals(True)
        try:
            for i in range(self.count()):
                it = self.item(i)
                if it is not item:
                    it.setCheckState(Qt.CheckState.Unchecked)
        finally:
            self.blockSignals(False)
        item.setCheckState(Qt.CheckState.Checked)  # 最后这次 setCheckState 正常发信号

    def eventFilter(self, obj, event):
        if self._only_btn is not None and obj is self.viewport():
            etype = event.type()
            if etype == QEvent.Type.MouseMove:
                item = self.itemAt(event.position().toPoint())
                if item is not None:
                    self._hover_item = item
                    rect = self.visualItemRect(item)
                    bw = 62
                    bh = min(rect.height() - 2, 20)
                    bx = self.viewport().width() - bw - 4
                    by = rect.top() + (rect.height() - bh) // 2
                    self._only_btn.setFixedSize(bw, bh)
                    self._only_btn.move(bx, by)
                    self._only_btn.show()
                    self._only_btn.raise_()
                else:
                    self._hover_item = None
                    self._only_btn.hide()
            elif etype == QEvent.Type.Leave:
                self._hover_item = None
                self._only_btn.hide()
        return super().eventFilter(obj, event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            item = self.itemAt(event.position().toPoint())
            if item is not None and (item.flags() & Qt.ItemFlag.ItemIsEnabled):
                checked = item.checkState() == Qt.CheckState.Checked
                item.setCheckState(
                    Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked
                )
                event.accept()
                return
        super().mouseReleaseEvent(event)


class RecordTableModel(QAbstractTableModel):
    COLUMNS = [
        ("display_type", "类型"),
        ("status_text", "流程状态"),
        ("process_id", "编号/支付时间"),
        ("name", "项目/费用名称"),
        ("door_numbers", "门牌号"),
        ("reason", "支付原因"),
        ("detail", "支付明细"),
        ("cost_code", "成本代码"),
        ("payer", "付款人"),
        ("payee", "收款人"),
        ("amount", "流程金额"),
        ("attachment_display", "附件及数量"),
        ("web_count_text", "网页识别数量"),
        ("actual_count_text", "实际下载数量"),
        ("validation_text", "数量校验"),
        ("progress_text", "下载进度"),
        ("task_status_text", "下载状态"),
        ("link_action", "链接"),
        ("folder_action", "文件夹"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.records = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.records)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.COLUMNS)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        record = self.records[index.row()]
        key = self.COLUMNS[index.column()][0]
        is_subtotal = record.get("_row_type") == "cost_subtotal"
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            if key == "attachment_display":
                if is_subtotal:
                    return record.get("attachment_display", "")
                return _attachment_display(record)
            if key == "link_action":
                if is_subtotal:
                    return ""
                return (
                    _ui_t("record_table.action.double_click_open")
                    if record.get("link")
                    else ""
                )
            if key == "folder_action":
                if is_subtotal:
                    return ""
                return _ui_t("record_table.action.double_click_open")
            return clean_text(record.get(key, ""))
        if role == Qt.ItemDataRole.ToolTipRole:
            if is_subtotal:
                return clean_text(
                    record.get("_tooltip", _ui_t("record_table.subtotal.tooltip"))
                )
            if key == "link_action":
                return _ui_t("record_table.action.open_link_tooltip")
            return clean_text(record.get(key, ""))
        if is_subtotal and role == Qt.ItemDataRole.BackgroundRole:
            return QBrush(QColor("#e8f0fe"))
        if is_subtotal and role == Qt.ItemDataRole.FontRole:
            font = QFont()
            font.setBold(True)
            return font
        if role == Qt.ItemDataRole.ForegroundRole:
            if is_subtotal:
                return QBrush(QColor("#174ea6"))
            status_state = record.get("_download_status_state") or {}
            event_key = {
                "task_status_text": "status_event",
                "validation_text": "validation_event",
            }.get(key)
            event = status_state.get(event_key) if event_key else None
            event = event if isinstance(event, dict) else {}
            severity = str(event.get("severity") or "").strip().casefold()
            message_key = str(event.get("message_key") or "").strip()
            if severity == "error":
                return QBrush(QColor("#d93025"))
            if severity == "success" or message_key in {
                "download.task.complete",
                "download.validation.match",
            }:
                return QBrush(QColor("#188038"))
            if key == "link_action" and record.get("link"):
                return QBrush(QColor("#1a73e8"))
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if key in {"display_type", "source_type", "status_text", "web_count_text", "actual_count_text", "progress_text", "link_action", "folder_action"}:
                return Qt.AlignmentFlag.AlignCenter
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal:
            key, _label = self.COLUMNS[section]
            label = self.column_label(section)
            parent = self.parent()
            is_filtered = bool(getattr(parent, "column_filters", {}).get(key))
            sort_columns = getattr(parent, "sort_columns", [])
            sort_index = next((idx for idx, item in enumerate(sort_columns) if item[0] == key), -1)
            is_sorted = sort_index >= 0
            if role == Qt.ItemDataRole.DisplayRole:
                if is_sorted:
                    arrow = "▲" if sort_columns[sort_index][1] == Qt.SortOrder.AscendingOrder else "▼"
                    return f"{label} {arrow}{sort_index + 1}"
                return label
            if role == Qt.ItemDataRole.BackgroundRole and is_sorted:
                return QBrush(QColor("#d2e3fc"))
            if is_filtered and role == Qt.ItemDataRole.BackgroundRole:
                return QBrush(QColor("#fbbc04"))
            if (is_filtered or is_sorted) and role == Qt.ItemDataRole.ForegroundRole:
                return QBrush(QColor("#202124"))
            if role == Qt.ItemDataRole.ToolTipRole and (is_filtered or is_sorted):
                parts = []
                if is_filtered:
                    parts.append(_ui_t("record_table.header.filter_active"))
                if is_sorted:
                    direction = _ui_t(
                        "column_filter.sort.ascending"
                        if sort_columns[sort_index][1] == Qt.SortOrder.AscendingOrder
                        else "column_filter.sort.descending"
                    )
                    parts.append(
                        _ui_t("record_table.header.sort_state").format(
                            position=sort_index + 1,
                            direction=direction,
                        )
                    )
                return f"{label} " + "; ".join(parts)
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return section + 1
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def set_records(self, records):
        self.beginResetModel()
        self.records = records
        self.endResetModel()

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        if not (0 <= column < len(self.COLUMNS)):
            return
        key = self.COLUMNS[column][0]
        reverse = order == Qt.SortOrder.DescendingOrder

        def sort_key(record):
            if record.get("_row_type") == "cost_subtotal":
                return (1, "")
            if key == "amount":
                return (0, record.get("amount_value", 0.0))
            if key == "process_id":
                payment_date = record.get("payment_date")
                return (0, payment_date or datetime.min.date(), clean_text(record.get(key, "")))
            return (0, clean_text(record.get(key, "")).casefold())

        self.layoutAboutToBeChanged.emit()
        self.records.sort(key=sort_key, reverse=reverse)
        self.layoutChanged.emit()

    def update_record(self, row, updates):
        if 0 <= row < len(self.records):
            self.records[row].update(updates)
            top_left = self.index(row, 0)
            bottom_right = self.index(row, self.columnCount() - 1)
            self.dataChanged.emit(top_left, bottom_right, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ForegroundRole])

    def column_key(self, col):
        return self.COLUMNS[col][0]

    def column_label(self, col, *, language=None):
        from costflow.services.i18n import current_language, t_for_language

        key, fallback = self.COLUMNS[col]
        return t_for_language(
            f"record_table.column.{key}",
            language or current_language(),
            fallback,
        )

    def retranslate(self) -> None:
        """Refresh owned system chrome without changing record business values."""
        if self.columnCount() > 0:
            self.headerDataChanged.emit(
                Qt.Orientation.Horizontal,
                0,
                self.columnCount() - 1,
            )
        if self.rowCount() > 0 and self.columnCount() > 0:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(self.rowCount() - 1, self.columnCount() - 1),
                [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole],
            )


class SearchDialog(QDialog):
    def __init__(
        self,
        parent,
        target_grid=None,
        *,
        authority_owner=None,
        target_refresh=None,
    ):
        super().__init__(parent)
        self.parent_window = parent
        # 当 target_grid 不为 None 时，搜索/跳转/替换都绑定在该 Grid 上；
        # 否则回落到主窗口的 _v2_dyn_grid，保持旧行为。
        self._target_grid = target_grid
        self._authority_owner = (
            authority_owner
            if authority_owner is not None
            else (parent if target_grid is None else None)
        )
        self._target_refresh = target_refresh
        self.matches = []
        self.match_index = -1
        self._matches_context = None
        self._replacement_pending = False
        self._replacement_generation = 0
        self._replacement_committed = False
        self._replacement_refresh_timer = QTimer(self)
        self._replacement_refresh_timer.setInterval(100)
        self._replacement_refresh_timer.timeout.connect(self._refresh_replacement_results)
        self._local_search = None
        self._local_search_timer = QTimer(self)
        # A zero timer yields to pending GUI events without adding Windows'
        # timer-resolution delay after every already bounded slice.
        self._local_search_timer.setInterval(0)
        self._local_search_timer.timeout.connect(self._continue_local_search)
        self.finished.connect(self._cancel_local_search)
        self.setWindowTitle(_ui_t("tb.search_window"))
        self.resize(520, 360)
        self.setWindowModality(Qt.WindowModality.NonModal)

        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.txt_query = QLineEdit()
        self.txt_query.setPlaceholderText(_ui_t("ui.chrome.enter_keyword_to_search_current_results"))
        self.btn_search = QPushButton(_ui_t("ui.chrome.search_all"))
        self.btn_prev = QPushButton(_ui_t("ui.chrome.previous"))
        self.btn_next = QPushButton(_ui_t("ui.chrome.next"))
        controls.addWidget(self.txt_query)
        controls.addWidget(self.btn_search)
        controls.addWidget(self.btn_prev)
        controls.addWidget(self.btn_next)
        layout.addLayout(controls)
        replace_controls = QHBoxLayout()
        self.txt_replace = QLineEdit()
        self.txt_replace.setPlaceholderText(_ui_t("ui.chrome.replace_with"))
        self.btn_replace = QPushButton(_ui_t("ui.chrome.replace"))
        self.btn_replace_all = QPushButton(_ui_t("ui.chrome.replace_all"))
        replace_controls.addWidget(self.txt_replace)
        replace_controls.addWidget(self.btn_replace)
        replace_controls.addWidget(self.btn_replace_all)
        layout.addLayout(replace_controls)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.lst_results = SearchResultList()
        layout.addWidget(self.lst_results)

        self.btn_search.clicked.connect(self.search_all)
        self.btn_prev.clicked.connect(lambda: self.jump(-1))
        self.btn_next.clicked.connect(lambda: self.jump(1))
        self.btn_replace.clicked.connect(self.replace_current)
        self.btn_replace_all.clicked.connect(self.replace_all)
        self.lst_results.clicked.connect(self.jump_to_item)
        self.txt_query.returnPressed.connect(self.search_all)
        self.txt_query.textChanged.connect(self._cancel_local_search)

    def retranslate(self) -> None:
        """Refresh dialog chrome without changing query or business results."""

        self.setWindowTitle(_ui_t("tb.search_window"))
        self.txt_query.setPlaceholderText(
            _ui_t("ui.chrome.enter_keyword_to_search_current_results")
        )
        self.btn_search.setText(_ui_t("ui.chrome.search_all"))
        self.btn_prev.setText(_ui_t("ui.chrome.previous"))
        self.btn_next.setText(_ui_t("ui.chrome.next"))
        self.txt_replace.setPlaceholderText(_ui_t("ui.chrome.replace_with"))
        self.btn_replace.setText(_ui_t("ui.chrome.replace"))
        self.btn_replace_all.setText(_ui_t("ui.chrome.replace_all"))

    def _resolve_target_grid(self):
        """优先使用构造时绑定的 Grid（如拆分行独立窗口的 grid），
        否则回落到主窗口的 v2 主 Grid。"""
        if self._target_grid is not None:
            return self._target_grid
        return getattr(self.parent_window, "_v2_dyn_grid", None)

    def _current_result_context(self, *, include_rows=True):
        """Identify the exact displayed rows searched by the current results.

        The main window deliberately reuses one non-modal search dialog across
        views.  Row ids and the authoritative revision are part of the result
        identity; without them a result from one view can scroll a later view
        to an unrelated row that happens to occupy the same visual position.
        """

        grid = self._resolve_target_grid()
        if grid is None:
            model = getattr(self.parent_window, "table_model", None)
            return ("legacy", id(model), len(getattr(model, "records", ()) or ()))
        model = grid.grid_model()
        rows = ()
        if include_rows:
            visible = model.row_snapshot() if hasattr(model, "row_snapshot") else model.rows()
            rows = visible.ordered_ids() if hasattr(visible, "ordered_ids") else tuple(str(row.row_id or "") for row in visible)
        columns = tuple(str(column.key or "") for column in model.columns())
        mode = str(
            getattr(getattr(self.parent_window, "_v2_view_mode", None), "value", "")
            or ""
        )
        snapshot = getattr(self.parent_window, "_v2_cloud_snapshot", None)
        scope = getattr(snapshot, "scope", None)
        authority = (
            str(getattr(scope, "account_id", "") or ""),
            str(getattr(scope, "org_id", "") or ""),
            str(getattr(scope, "project_id", "") or ""),
            str(getattr(scope, "view_key", "") or ""),
            tuple(str(value) for value in (getattr(scope, "project_ids", ()) or ())),
            str(getattr(snapshot, "revision", "") or ""),
            str(getattr(snapshot, "content_hash", "") or ""),
            int(getattr(snapshot, "event_sequence", 0) or 0),
        )
        return ("v2", id(model), mode, authority, columns, rows)

    def rebind_to_current_grid(self) -> None:
        """Keep query text, but never retain results from another grid state."""

        current = self._current_result_context()
        if current == self._matches_context:
            return
        if self.txt_query.text().strip():
            self.search_all()
            return
        self.lst_results.clear()
        self.matches = []
        self.match_index = -1
        self._matches_context = current

    def _scroll_grid_to(self, grid, row_id, col_key):
        try:
            model = grid.grid_model()
        except Exception:
            return
        row_idx = model.row_for_id(row_id)
        if row_idx is None:
            return
        cols = model.columns()
        try:
            col_idx = next(i for i, c in enumerate(cols) if c.key == col_key)
        except StopIteration:
            col_idx = 0
        index = model.index(row_idx, col_idx)
        grid.setCurrentIndex(index)
        grid.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
        grid.setFocus(Qt.FocusReason.OtherFocusReason)

    def search_all(self):
        self._cancel_local_search()
        self.status_label.clear()
        query = normalize_for_search(self.txt_query.text())
        self.lst_results.clear()
        self.matches = []
        self.match_index = -1
        if not query:
            self._matches_context = self._current_result_context()
            return
        ready_query = str(
            getattr(self, "_authoritative_search_ready_query", "") or ""
        )
        if ready_query == query:
            self._authoritative_search_ready_query = ""
        elif self._authority_owner is not None:
            self.btn_replace_all.setEnabled(True)
            self.btn_replace_all.setToolTip("")
            prepare = getattr(self._authority_owner, "_v2_prepare_search_rows", None)
            if callable(prepare) and prepare(query, self):
                self.lst_results.addItem(_ui_t("ui.view.app_widgets.search_all.item_3"))
                return
        refresh_target = self._target_refresh
        if callable(refresh_target):
            refresh_target()
        grid = self._resolve_target_grid()
        if grid is not None:
            model = grid.grid_model()
            rows = model.row_snapshot() if hasattr(model, "row_snapshot") else model.rows()
            cols = model.columns()
            if len(rows) > 1000:
                self._start_local_search(grid, rows, cols, query)
                return
            for row_idx, row in enumerate(rows):
                if getattr(row, "is_group", False):
                    continue
                for col in cols:
                    display = row.cells.get(col.key, "")
                    if query in normalize_for_search(display):
                        pos = ("v2", row.row_id, col.key)
                        self.matches.append(pos)
                        item = QListWidgetItem(
                            _ui_t("search.result.row").format(
                                row_number=row_idx + 1,
                                column=column_title(col.key, col.label),
                                value=clean_text(display)[:120],
                            )
                        )
                        item.setData(Qt.ItemDataRole.UserRole, pos)
                        self.lst_results.addItem(item)
            if not self.matches:
                self._matches_context = self._current_result_context()
                self.lst_results.addItem(_ui_t("search.no_matches"))
            else:
                self._matches_context = self._current_result_context()
                self.jump(1)
            return
        model = self.parent_window.table_model
        for row in range(len(model.records)):
            for col, (key, label) in enumerate(model.COLUMNS):
                if key in {"link_action", "folder_action"}:
                    continue
                display = model.data(model.index(row, col), Qt.ItemDataRole.DisplayRole)
                if query in normalize_for_search(display):
                    self.matches.append((row, col))
                    item = QListWidgetItem(
                        _ui_t("search.result.row").format(
                            row_number=row + 1,
                            column=column_title(key, label),
                            value=clean_text(display)[:120],
                        )
                    )
                    item.setData(Qt.ItemDataRole.UserRole, (row, col))
                    self.lst_results.addItem(item)
        if not self.matches:
            self._matches_context = self._current_result_context()
            self.lst_results.addItem(_ui_t("search.no_matches"))
        else:
            self._matches_context = self._current_result_context()
            self.jump(1)

    def _start_local_search(self, grid, rows, cols, query):
        """Yield between bounded display scans; pending results are not actionable."""
        model = grid.grid_model()
        signals = ((model.modelReset, self._cancel_local_search),
                   (model.dataChanged, self._on_local_search_data_changed),
                   (model.rowsInserted, self._cancel_local_search),
                   (model.rowsRemoved, self._cancel_local_search),
                   (model.layoutChanged, self._cancel_local_search))
        controls = (self.lst_results, self.btn_prev, self.btn_next,
                    self.btn_replace, self.btn_replace_all)
        from costflow.services.flow_ready_grid import FlowGroupedRows

        directory = rows if isinstance(rows, FlowGroupedRows) else None
        self._local_search = {
            "grid": grid, "query": query, "query_utf8": query.encode("utf-8"),
            "rows": directory.search_entries() if directory is not None else enumerate(rows),
            "directory": directory, "keys": tuple(col.key for col in cols),
            "context": self._current_result_context(), "matches": CellMatches(rows, cols), "signals": signals,
            "controls": [(control, control.isEnabled()) for control in controls],
        }
        self._matches_context = None
        for signal, slot in signals:
            signal.connect(slot)
        for control in controls:
            control.setEnabled(False)
        self.status_label.setText(_ui_t("ui.view.app_widgets.search_all.item_3"))
        self._local_search_timer.start()

    def _release_local_search(self):
        state, self._local_search = self._local_search, None
        self._local_search_timer.stop()
        if state is not None:
            for signal, slot in state["signals"]:
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass  # The source model may have been destroyed by navigation.
            for control, enabled in state["controls"]:
                control.setEnabled(enabled)
        return state

    def _on_local_search_data_changed(self, _top_left, _bottom_right, roles=()):
        # Only the real GridModel's explicit permission-only notification is
        # exempt. Empty, unknown and mixed roles still invalidate the scan.
        from costflow.views.grid import GridModel
        state = self._local_search
        if (state is not None
                and isinstance(state["grid"].grid_model(), GridModel)
                and list(roles) == [GridModel.EDIT_ELIGIBILITY_ROLE]):
            return
        self._cancel_local_search()

    def _cancel_local_search(self, *_):
        if self._release_local_search() is not None:
            self.matches = []
            self.match_index = -1
            self._matches_context = None
            self.lst_results.clear()
            self.status_label.setText(_ui_t("search.cancelled"))

    def _continue_local_search(self):
        state = self._local_search
        if state is None:
            return
        if (self._resolve_target_grid() is not state["grid"]
                or self._current_result_context(include_rows=False)[:-1] != state["context"][:-1]
                or normalize_for_search(self.txt_query.text()) != state["query"]):
            self._cancel_local_search()
            return
        deadline = time.perf_counter() + 0.012
        query, keys = state["query"], state["keys"]
        width = len(keys)
        positions = state["matches"].positions
        try:
            directory = state["directory"]
            binding = directory.ready.queries if directory is not None else None
            indexed_match = getattr(binding[1], "append_matches", None) if binding is not None and keys == binding[0] else None
            query_utf8 = state["query_utf8"]
            while time.perf_counter() < deadline:
                entry = next(state["rows"], None)
                if entry is None:
                    if state["context"] != self._current_result_context():
                        self._cancel_local_search()
                        return
                    self._release_local_search()
                    self.matches = state["matches"]
                    self._matches_context = state["context"]
                    self.status_label.clear()
                    if self.matches:
                        self.lst_results.set_matches(self.matches, self.matches.label)
                        self.jump(1)
                    else:
                        self.lst_results.addItem(_ui_t("search.no_matches"))
                    if state.get("completion_message"):
                        self.status_label.setText(_ui_t(state["completion_message"]))
                    return
                row_idx, row = entry
                if type(row) is int and directory is not None:
                    if indexed_match is not None:
                        indexed_match(row, query_utf8, positions, row_idx * width)
                        continue
                    row = directory[row_idx]
                if row.is_group:
                    continue
                offset = row_idx * width
                direct = getattr(row, "append_search_matches", None)
                if direct is not None and direct(keys, query_utf8, positions, offset):
                    continue
                cells = row.cells
                search_text = getattr(cells, "search_text", None)
                packed = search_text(keys) if search_text is not None else None
                if packed is None:
                    positions.extend(offset + i for i, key in enumerate(keys)
                                     if query in normalize_for_search(cells.get(key, "")))
                    continue
                # A normalized query never contains the NUL separating cells.
                # Jump from one matching field to the next and emit each once.
                hit = packed.find(query)
                start = column = 0
                while hit >= 0:
                    column += packed.count("\0", start, hit)
                    positions.append(offset + column)
                    end = packed.find("\0", hit)
                    if end < 0:
                        break
                    column += 1
                    start = end + 1
                    hit = packed.find(query, start)
        except Exception as error:
            self._cancel_local_search()
            self.status_label.setText(_ui_error_message(
                "status.cloud.flow_query_unavailable", error, context="search.local_display_scan"))

    def jump_to_item(self, item):
        if self._local_search is not None:
            return
        if self._matches_context != self._current_result_context():
            self.search_all()
            return
        pos = item.data(Qt.ItemDataRole.UserRole)
        if not pos:
            return
        if isinstance(pos, tuple) and pos and pos[0] == "v2":
            grid = self._resolve_target_grid()
            if grid is not None:
                _, row_id, col_key = pos
                self._scroll_grid_to(grid, row_id, col_key)
            else:
                self.parent_window.jump_to_cell(pos)
        else:
            self.parent_window.jump_to_cell(*pos)

    def jump(self, step):
        if self._local_search is not None:
            return
        if self._matches_context != self._current_result_context():
            self.search_all()
            return
        if not self.matches:
            self.search_all()
            if not self.matches:
                return
        self.match_index = (self.match_index + step) % len(self.matches)
        pos = self.matches[self.match_index]
        if isinstance(pos, tuple) and pos and pos[0] == "v2":
            grid = self._resolve_target_grid()
            if grid is not None:
                _, row_id, col_key = pos
                self._scroll_grid_to(grid, row_id, col_key)
            else:
                self.parent_window.jump_to_cell(pos)
        else:
            row, col = pos
            self.parent_window.jump_to_cell(row, col)
        self.lst_results.setCurrentRow(self.match_index)

    def replace_current(self):
        if self._replacement_pending or self._local_search is not None:
            return
        if self._matches_context != self._current_result_context():
            self.search_all()
            self.status_label.setText(_ui_t("status.cloud.snapshot_edit_rejected"))
            return
        if not self.matches:
            self.search_all()
        if not self.matches:
            return
        if self.match_index < 0:
            self.match_index = 0
        pos = self.matches[self.match_index]
        if isinstance(pos, tuple) and pos and pos[0] == "v2":
            self._replace_grid_matches([pos])
        elif self._replace_match(pos):
            self.search_all()

    def replace_all(self):
        if self._replacement_pending or self._local_search is not None:
            return
        if self._matches_context != self._current_result_context():
            self.search_all()
            self.status_label.setText(_ui_t("status.cloud.snapshot_edit_rejected"))
            return
        if not self.matches:
            self.search_all()
        if self._local_search is not None:
            return
        if self._resolve_target_grid() is not None:
            self._replace_grid_matches(list(self.matches))
            return
        count = 0
        for pos in list(self.matches):
            if self._replace_match(pos):
                count += 1
        QMessageBox.information(self, _ui_t("ui.chrome.replacement_complete"), _ui_t("ui.view.app_widgets.replace_all.message").format(count=count))
        self.search_all()

    def _replace_grid_matches(self, positions):
        """Use the same validated, atomic write boundary as grid paste."""
        grid = self._resolve_target_grid()
        model = grid.grid_model()
        columns = {column.key: index for index, column in enumerate(model.columns())}
        rows = {row.row_id: (index, row) for index, row in enumerate(model.rows())}
        edits, changes = [], []
        query, replacement = self.txt_query.text(), self.txt_replace.text()
        if not query:
            return
        for kind, row_id, key in positions:
            if kind != "v2" or row_id not in rows or key not in columns:
                continue
            row_index, row = rows[row_id]
            index = model.index(row_index, columns[key])
            if not model.flags(index) & Qt.ItemFlag.ItemIsEditable:
                continue
            old = str(row.cells.get(key, ""))
            new = old.replace(query, replacement)
            if new != old:
                edits.append((index, new))
                changes.append((row_id, key, old, new))
        owner = self._authority_owner
        cloud = callable(getattr(owner, "_v2_cloud_authority_active", None)) and owner._v2_cloud_authority_active()
        if cloud:
            if not changes:
                self.status_label.setText(_ui_t("search.replace.no_editable_matches"))
                return
            self._replacement_snapshot = getattr(owner, "_v2_cloud_snapshot", None)
            self._replacement_values = tuple(changes)
            self._replacement_generation += 1
            self._replacement_pending = True
            self._replacement_committed = False
            source_model = owner._v2_dyn_grid.grid_model()
            if getattr(self, "_replacement_source_model", None) is not source_model:
                source_model.modelReset.connect(self._schedule_replacement_refresh)
                source_model.dataChanged.connect(self._schedule_replacement_refresh)
                self._replacement_source_model = source_model
            self.mutation_state_changed("waiting")
            if not owner._v2_submit_authoritative_cell_edits(changes, mutation_dialog=self):
                error = getattr(owner, "_v2_cloud_last_mutation_error", None)
                message_key = error.get("message_key") if isinstance(error, dict) else None
                self.mutation_state_changed("failed", _ui_t(message_key or "status.cloud.snapshot_edit_rejected"))
            return
        # A cloud row can never fall back to a disconnected local writer.
        if any(rows[row_id][1].raw_cells.get("__cloud_authoritative") for row_id, *_ in changes):
            self.status_label.setText(_ui_t("status.cloud.snapshot_edit_rejected"))
            return
        count = grid.apply_cell_edits(edits)
        QMessageBox.information(self, _ui_t("ui.chrome.replacement_complete"),
            _ui_t("ui.view.app_widgets.replace_all.message").format(count=count))
        self.search_all()

    def mutation_state_changed(self, state, message=""):
        """A dispatched or uncertain request is never a replacement success."""
        failed = state in {"failed", "conflict", "pending"}
        if state == "completed":
            self._replacement_pending = True
            self._replacement_committed = True
            self._replacement_refresh_timer.start()
            message = _ui_t("status.cloud.saved_awaiting_results")
            self._schedule_replacement_refresh()
        elif failed:
            self._replacement_pending = False
            self._replacement_refresh_timer.stop()
            if state == "pending":
                message = _ui_t("search.replace.unconfirmed")
        else:
            message = _ui_t("search.replace.awaiting_save")
        self.status_label.setText(message)
        self.btn_replace.setEnabled(failed)
        self.btn_replace_all.setEnabled(failed)

    def _schedule_replacement_refresh(self, *_args):
        if self._replacement_pending and self._replacement_committed:
            QTimer.singleShot(0, self._refresh_replacement_results)

    def _refresh_replacement_results(self):
        owner = self._authority_owner
        snapshot = getattr(owner, "_v2_cloud_snapshot", None)
        if (not self._replacement_pending or not self._replacement_committed
                or snapshot is self._replacement_snapshot
                or getattr(owner, "_v2_cloud_loading_scope", None) is not None
                or getattr(owner, "_v2_cloud_showing_last_known", False)
                or getattr(owner, "_v2_cloud_publication_error", None)):
            return
        if getattr(snapshot, "scope", None) != getattr(self._replacement_snapshot, "scope", None):
            self.mutation_state_changed("failed", _ui_t("status.cloud.snapshot_edit_rejected"))
            self.rebind_to_current_grid()
            return
        source_rows = {row.row_id: row for row in owner._v2_dyn_grid.grid_model().rows()}
        if any(row_id not in source_rows or str(source_rows[row_id].cells.get(key, "")) != new
               for row_id, key, _old, new in self._replacement_values):
            return
        self._replacement_pending = False
        self._replacement_refresh_timer.stop()
        self.btn_replace.setEnabled(True)
        self.btn_replace_all.setEnabled(True)
        self.search_all()
        if self._local_search is not None:
            self._local_search["completion_message"] = "search.replace.results_refreshed"
        else:
            self.status_label.setText(_ui_t("search.replace.results_refreshed"))

    def _replace_match(self, pos) -> bool:
        query = self.txt_query.text()
        replacement = self.txt_replace.text()
        if not query:
            return False
        if isinstance(pos, tuple) and pos and pos[0] == "v2":
            self._replace_grid_matches([pos])
            return False
        row, col = pos
        model = self.parent_window.table_model
        if not (0 <= row < len(model.records)):
            return False
        key = model.column_key(col)
        old = clean_text(model.data(model.index(row, col), Qt.ItemDataRole.DisplayRole))
        new = old.replace(query, replacement)
        if new == old:
            return False
        model.records[row][key] = new
        model.update_record(row, {key: new})
        return True


# 项目 3: ComboConditionRow 类已移除（旧组合条件检索栏 UI）。
# 真实的组合筛选 UI 改为 costflow.views.combo_filter.ComboFilterPanel。


class ColumnFilterDialog(QDialog):
    def __init__(self, title, values, selected_values, field=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(500, 680)
        self.check_state_changed = False
        self.field = field
        self.current_filter = self.normalize_filter(selected_values, values)
        layout = QVBoxLayout(self)
        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText(_ui_t("ui.chrome.search_values_separate_keywords_with_comma_semicolon_newline"))
        layout.addWidget(self.txt_search)

        keyword_layout = QGridLayout()
        self.txt_include = QLineEdit()
        self.txt_include.setPlaceholderText(_ui_t("ui.chrome.include_keyword_spaces_and_any_chars_allowed"))
        self.txt_exclude = QLineEdit()
        self.txt_exclude.setPlaceholderText(_ui_t("ui.chrome.exclude_keyword_one_or_more_chars"))
        self.txt_include.setText(", ".join(self.current_filter.get("include_terms", [])))
        self.txt_exclude.setText(", ".join(self.current_filter.get("exclude_terms", [])))
        keyword_layout.addWidget(QLabel(_ui_t("ui.chrome.include")), 0, 0)
        keyword_layout.addWidget(self.txt_include, 0, 1)
        keyword_layout.addWidget(QLabel(_ui_t("ui.chrome.exclude")), 1, 0)
        keyword_layout.addWidget(self.txt_exclude, 1, 1)
        layout.addLayout(keyword_layout)

        self.date_box = QWidget()
        date_layout = QHBoxLayout(self.date_box)
        date_layout.setContentsMargins(0, 0, 0, 0)
        self.cmb_date_mode = QComboBox()
        self.cmb_date_mode.addItem(_ui_t("ui.chrome.no_date_filter"), "none")
        self.cmb_date_mode.addItem(_ui_t("ui.chrome.by_year"), "year")
        self.cmb_date_mode.addItem(_ui_t("ui.chrome.by_month"), "month")
        self.cmb_date_mode.addItem(_ui_t("ui.chrome.by_day"), "day")
        self.cmb_date_mode.addItem(_ui_t("ui.chrome.by_range"), "range")
        default_date = QDate.currentDate()
        self.date_from = QDateEdit(default_date)
        self.date_from.setCalendarPopup(True)
        self.date_from.setDisplayFormat("yyyy-MM-dd")
        self.date_to = QDateEdit(default_date)
        self.date_to.setCalendarPopup(True)
        self.date_to.setDisplayFormat("yyyy-MM-dd")
        date_layout.addWidget(QLabel(_ui_t("ui.chrome.date_filter")))
        date_layout.addWidget(self.cmb_date_mode)
        date_layout.addWidget(self.date_from)
        date_layout.addWidget(QLabel(_ui_t("ui.chrome.to")))
        date_layout.addWidget(self.date_to)
        layout.addWidget(self.date_box)
        self.date_box.setVisible(field == "process_id")
        self.restore_date_filter()

        search_btns = QHBoxLayout()
        self.btn_match = QPushButton(_ui_t("ui.chrome.keep_matches_only"))
        self.btn_clear_search = QPushButton(_ui_t("ui.chrome.clear_input"))
        search_btns.addWidget(self.btn_match)
        search_btns.addWidget(self.btn_clear_search)
        search_btns.addStretch()
        layout.addLayout(search_btns)
        btns = QHBoxLayout()
        self.btn_all = QPushButton(_ui_t("dlg.restore.select_all"))
        self.btn_none = QPushButton(_ui_t("ui.chrome.deselect_all"))
        self.btn_invert = QPushButton(_ui_t("ui.chrome.invert"))
        self.btn_ok = QPushButton(_ui_t("ui.chrome.apply_filter"))
        self.btn_cancel = QPushButton(_ui_t("common.cancel"))
        btns.addWidget(self.btn_all)
        btns.addWidget(self.btn_none)
        btns.addWidget(self.btn_invert)
        btns.addStretch()
        btns.addWidget(self.btn_ok)
        btns.addWidget(self.btn_cancel)
        # ④ 点行或点 checkbox 都切换勾选(Excel/WPS 式)；勾选是唯一筛选口径。
        self.lst_values = CheckListWidget()
        layout.addWidget(self.lst_values, 1)
        layout.addLayout(btns)
        resolved_values = [self._resolve_value_entry(value) for value in values]
        payload_values = {payload_value for _, payload_value in resolved_values}
        allowed_values = self.current_filter.get("allowed")
        selected_values = payload_values if allowed_values is None else set(allowed_values)
        for display_text, payload_value in resolved_values:
            item = QListWidgetItem(display_text)
            item.setData(Qt.ItemDataRole.UserRole, payload_value)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if payload_value in selected_values else Qt.CheckState.Unchecked
            )
            self.lst_values.addItem(item)
        self.lst_values.itemChanged.connect(self.mark_check_state_changed)
        self.txt_search.textChanged.connect(self.filter_values)
        self.btn_match.clicked.connect(self.keep_search_matches_checked)
        self.btn_clear_search.clicked.connect(self.txt_search.clear)
        self.btn_all.clicked.connect(lambda: self.set_visible_checked(True))
        self.btn_none.clicked.connect(lambda: self.set_visible_checked(False))
        self.btn_invert.clicked.connect(self.invert_visible_checked)
        self.btn_ok.clicked.connect(self.accept)
        self.btn_cancel.clicked.connect(self.reject)

    @staticmethod
    def _resolve_value_entry(value):
        if isinstance(value, tuple) and len(value) == 2:
            display_text, payload_value = value
            return str(display_text), payload_value
        return str(value), value

    def normalize_filter(self, selected_values, values):
        if isinstance(selected_values, dict):
            data = selected_values.copy()
            if data.get("allowed") is not None:
                data["allowed"] = set(data["allowed"])
            return data
        return {
            "allowed": None if selected_values is None else set(selected_values),
            "include_terms": [],
            "exclude_terms": [],
            "date_mode": "none",
            "date_from": None,
            "date_to": None,
        }

    def restore_date_filter(self):
        mode = self.current_filter.get("date_mode", "none")
        idx = self.cmb_date_mode.findData(mode)
        if idx >= 0:
            self.cmb_date_mode.setCurrentIndex(idx)
        for attr, widget in (("date_from", self.date_from), ("date_to", self.date_to)):
            value = self.current_filter.get(attr)
            if value:
                widget.setDate(QDate(value.year, value.month, value.day))

    def mark_check_state_changed(self, item):
        self.check_state_changed = True

    def search_terms(self):
        return [term.casefold() for term in split_filter_terms(self.txt_search.text()) if term]

    def item_matches_terms(self, item, terms):
        if not terms:
            return True
        from costflow.services.filter_synonyms import expand_query

        value = item.text().casefold()
        # R14: 中文输入按中文+英文同义词一起匹配。
        return any(t in value for term in terms for t in expand_query(term))

    def filter_values(self, text):
        terms = self.search_terms()
        for row in range(self.lst_values.count()):
            item = self.lst_values.item(row)
            item.setHidden(not self.item_matches_terms(item, terms))

    def set_visible_checked(self, checked):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.lst_values.count()):
            item = self.lst_values.item(row)
            if not item.isHidden():
                item.setCheckState(state)

    def invert_visible_checked(self):
        for row in range(self.lst_values.count()):
            item = self.lst_values.item(row)
            if item.isHidden():
                continue
            state = Qt.CheckState.Unchecked if item.checkState() == Qt.CheckState.Checked else Qt.CheckState.Checked
            item.setCheckState(state)

    def keep_search_matches_checked(self):
        terms = self.search_terms()
        if not terms:
            return
        for row in range(self.lst_values.count()):
            item = self.lst_values.item(row)
            state = Qt.CheckState.Checked if self.item_matches_terms(item, terms) else Qt.CheckState.Unchecked
            item.setCheckState(state)

    def selected_values(self):
        terms = self.search_terms()
        if terms and not self.check_state_changed:
            values = set()
            for row in range(self.lst_values.count()):
                item = self.lst_values.item(row)
                if self.item_matches_terms(item, terms):
                    values.add(item.data(Qt.ItemDataRole.UserRole))
        else:
            values = set()
            for row in range(self.lst_values.count()):
                item = self.lst_values.item(row)
                if item.checkState() == Qt.CheckState.Checked:
                    values.add(item.data(Qt.ItemDataRole.UserRole))
        return {
            "allowed": values,
            "include_terms": split_filter_terms(self.txt_include.text()),
            "exclude_terms": split_filter_terms(self.txt_exclude.text()),
            "date_mode": self.cmb_date_mode.currentData() if self.field == "process_id" else "none",
            "date_from": self.date_from.date().toPyDate(),
            "date_to": self.date_to.date().toPyDate(),
        }


class CollapsiblePanel(QWidget):
    toggled = pyqtSignal()

    def __init__(self, title, content, parent=None, expanded=True):
        super().__init__(parent)
        self.content = content
        self.title = title
        self.expanded = bool(expanded)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.header_widget = QWidget()
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        self.btn_toggle = QToolButton()
        self.btn_toggle.setText("-" if self.expanded else "+")
        self.btn_toggle.setFixedWidth(28)
        self.lbl_title = QLabel(title)
        self.lbl_title.setStyleSheet("font-size: 13px; font-weight: bold; color: #174ea6;")
        header.addWidget(self.btn_toggle)
        header.addWidget(self.lbl_title)
        header.addStretch()
        self.header_widget.setLayout(header)
        layout.addWidget(self.header_widget)
        layout.addWidget(content)
        self.btn_toggle.clicked.connect(self.toggle_content)
        self.content.setVisible(self.expanded)
        if self.expanded:
            self.setMaximumHeight(16777215)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        else:
            self.setMaximumHeight(self.header_widget.sizeHint().height() + 4)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def toggle_content(self):
        visible = not self.content.isVisible()
        self.content.setVisible(visible)
        self.expanded = visible
        self.btn_toggle.setText("-" if visible else "+")
        if visible:
            self.setMaximumHeight(16777215)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        else:
            self.setMaximumHeight(self.header_widget.sizeHint().height() + 4)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.updateGeometry()
        self.toggled.emit()


class V2GridDetachedDialog(QDialog):
    """Phase 12 — pop-out window mirroring the main v2 grid's authority.

    Selection stays local to this dialog. Searches first use the main window's
    complete-cache authority, then refresh the detached grid from the exact
    authoritative result before scanning or reporting no matches.
    """

    def __init__(self, parent_window):
        super().__init__(parent_window)
        self.parent_window = parent_window
        self.setWindowTitle(_ui_t("ui.chrome.dynamic_cost_data_standalone_window"))
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.resize(1400, 820)
        self.setMinimumSize(900, 560)
        self.setWindowModality(Qt.WindowModality.NonModal)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(4)

        self.lbl_hint = QLabel(_ui_t("ui.view.app_widgets.init.text"))
        self.lbl_hint.setStyleSheet(
            "color:#5f6368;background:#f1f3f4;border-radius:4px;padding:4px 8px;"
        )
        layout.addWidget(self.lbl_hint)

        try:
            from costflow.views.grid import Grid
            self.grid = Grid(
                dropdown_provider=getattr(parent_window, "_dropdown_options", None),
                parent=self,
            )
            # Reuse the current row/column payload through Grid's public API so
            # headers, spans, hidden columns, and frozen panes stay aligned.
            self._sync_grid_from_authority()
            try:
                self.grid.set_frozen_count(parent_window._v2_dyn_grid.frozen_count())
            except Exception:
                pass
            try:
                self.grid.contextRequest.connect(
                    lambda row_id, col_key, global_pos: parent_window._v2_grid_context_stub(
                        row_id,
                        col_key,
                        global_pos,
                        grid=self.grid,
                    )
                )
            except Exception:
                pass
            try:
                self.grid.headerMenuRequested.connect(
                    lambda col_key, pos: parent_window._v2_show_grid_header_menu(
                        col_key,
                        pos,
                        grid=self.grid,
                    )
                )
            except Exception:
                pass
            try:
                self.grid.rowDoubleClicked.connect(lambda row_id, key: parent_window._v2_on_row_double_clicked(row_id, key, grid=self.grid))
            except Exception:
                pass
            layout.addWidget(self.grid, 1)

            def _open_local_search(self=self):
                sd = getattr(self, "_search_dialog", None)
                if sd is None:
                    sd = SearchDialog(
                        self,
                        target_grid=self.grid,
                        authority_owner=self.parent_window,
                        target_refresh=self._sync_grid_from_authority,
                    )
                    self._search_dialog = sd
                sd.show()
                sd.raise_()
                sd.activateWindow()

            QShortcut(QKeySequence("Ctrl+F"), self, _open_local_search)
        except Exception as e:
            err = QLabel(_ui_error_message('ui.view.app_widgets.init.text_5', e, context='app_widgets.__init__'))
            err.setStyleSheet("color:#d93025;")
            layout.addWidget(err)

    def _sync_grid_from_authority(self) -> None:
        """Refresh this detached presentation from the current main-grid authority."""

        source_grid = getattr(self.parent_window, "_v2_dyn_grid", None)
        target_grid = getattr(self, "grid", None)
        mode = getattr(self.parent_window, "_v2_view_mode", None)
        if source_grid is None or target_grid is None or mode is None:
            return
        source_model = source_grid.grid_model()
        target_grid.set_view_mode(
            mode,
            hidden_keys=getattr(self.parent_window, "_v2_hidden_keys", set()),
        )
        target_grid.set_rows(source_model.rows())
        footer_model = getattr(source_grid, "_footer_model", None)
        footer_rows = footer_model.rows() if footer_model is not None else []
        target_grid.set_footer_row(footer_rows[0] if footer_rows else None)
        try:
            target_grid.set_frozen_count(source_grid.frozen_count())
        except Exception:
            pass

    def retranslate(self) -> None:
        """Refresh detached system chrome while preserving shared row data."""

        self.setWindowTitle(_ui_t("ui.chrome.dynamic_cost_data_standalone_window"))
        self.lbl_hint.setText(_ui_t("ui.view.app_widgets.init.text"))
        grid = getattr(self, "grid", None)
        if grid is not None:
            grid.retranslate_headers()
        search = getattr(self, "_search_dialog", None)
        if search is not None:
            search.retranslate()


class TableViewerDialog(QDialog):
    def __init__(self, parent_window):
        super().__init__(parent_window)
        self.parent_window = parent_window
        self.auto_row_height = False
        self.setWindowTitle(_ui_t("ui.chrome.data_panel_standalone_view"))
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.resize(1400, 820)
        self.setMinimumSize(900, 560)
        self.setWindowModality(Qt.WindowModality.NonModal)

        layout = QVBoxLayout(self)
        toolbar = QHBoxLayout()
        self.btn_auto_height = QPushButton(_ui_t("ui.chrome.auto_row_height"))
        self.btn_reset_height = QPushButton(_ui_t("ui.chrome.reset_row_height"))
        self.lbl_hint = QLabel(_ui_t("ui.view.app_widgets.init.text_2"))
        toolbar.addWidget(self.btn_auto_height)
        toolbar.addWidget(self.btn_reset_height)
        toolbar.addWidget(self.lbl_hint)
        toolbar.addStretch()
        layout.addLayout(toolbar)

        # Item 11: filter-status chip — keeps the detached window aware of
        # the current filter state even though the main window's combo
        # filter panel is hidden. Updated whenever the parent re-filters.
        self.lbl_filter_chip = QLabel(_ui_t("ui.view.app_widgets.init.text_3"))
        self.lbl_filter_chip.setWordWrap(True)
        self.lbl_filter_chip.setStyleSheet(
            "background:#fff8e1;border:1px solid #ffe082;border-radius:6px;"
            "padding:4px 8px;color:#bf360c;font-weight:bold;"
        )
        layout.addWidget(self.lbl_filter_chip)
        # Refresh the chip text now and again whenever the main window's
        # update_data_stats refreshes (it sets parent_window.lbl_summary).
        self._refresh_filter_chip()
        if hasattr(parent_window, "lbl_summary"):
            parent_window.lbl_summary.installEventFilter(self)

        self.table = QTableView()
        self.table.setModel(parent_window.table_model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setSortingEnabled(False)
        self.table.setAlternatingRowColors(True)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().sectionClicked.connect(lambda section: parent_window.show_header_menu(section, self.table))
        self.table.doubleClicked.connect(parent_window.handle_table_double_click)
        self.table.customContextMenuRequested.connect(lambda pos: parent_window.show_table_context_menu(pos, self.table))
        self.table.selectionModel().selectionChanged.connect(self.update_selection_stats)
        layout.addWidget(self.table, 1)
        self.lbl_selection_stats = QLabel(_ui_t("ui.view.app_widgets.init.text_4"))
        self.lbl_selection_stats.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.lbl_selection_stats.setStyleSheet("font-size: 13px; font-weight: bold; color: #188038; padding: 4px;")
        layout.addWidget(self.lbl_selection_stats)

        self.btn_auto_height.clicked.connect(self.apply_auto_row_height)
        self.btn_reset_height.clicked.connect(self.reset_row_height)
        QShortcut(QKeySequence.StandardKey.Copy, self.table, self.copy_selection)
        self.update_selection_stats()

    def retranslate(self) -> None:
        """Refresh detached table chrome without touching the shared model."""

        self.setWindowTitle(_ui_t("ui.chrome.data_panel_standalone_view"))
        self.btn_auto_height.setText(_ui_t("ui.chrome.auto_row_height"))
        self.btn_reset_height.setText(_ui_t("ui.chrome.reset_row_height"))
        self.lbl_hint.setText(_ui_t("ui.view.app_widgets.init.text_2"))
        self._refresh_filter_chip()
        self.update_selection_stats()

    def apply_auto_row_height(self):
        self.table.setWordWrap(True)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.resizeRowsToContents()
        self.auto_row_height = True

    def reset_row_height(self):
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.verticalHeader().setDefaultSectionSize(28)
        for row in range(self.table.model().rowCount()):
            self.table.setRowHeight(row, 28)
        self.auto_row_height = False

    def refresh_row_height(self):
        if self.auto_row_height:
            self.apply_auto_row_height()

    def copy_selection(self):
        self.parent_window.copy_selection_from_table(self.table)

    def update_selection_stats(self):
        self.lbl_selection_stats.setText(self.parent_window.selection_stats_text(self.table))

    def _refresh_filter_chip(self):
        try:
            txt = self.parent_window.lbl_summary.text()
        except Exception:
            txt = ""
        if txt:
            self.lbl_filter_chip.setText(_ui_t('filter.summary').format(summary=txt))

    def eventFilter(self, obj, event):
        try:
            if hasattr(self.parent_window, "lbl_summary") and obj is self.parent_window.lbl_summary:
                self._refresh_filter_chip()
        except Exception:
            pass
        return False
