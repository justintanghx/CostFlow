"""Editable labor-analysis confirmation dialog."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from costflow.services.special_modules import LaborEntry

LABOR_ENTRY_COLUMNS = (
    ("trade", "工种"),
    ("worker_name", "工人姓名"),
    ("total_hours", "累计工时"),
    ("total_cost", "累计人工费"),
    ("project_name", "项目名称"),
    ("project_token", "项目 Token"),
    ("project_id", "Project ID"),
    ("date_range", "日期范围"),
    ("days", "天数"),
    ("hours", "小时数"),
    ("day_rate", "日薪"),
    ("hour_rate", "时薪"),
    ("scope_cost_code", "scope_cost_code"),
    ("flow_cost_code", "flow_cost_code"),
    ("source_request_no", "来源流程编号"),
    ("state", "识别状态"),
    ("confidence", "识别置信度"),
    ("remark", "备注"),
    ("raw_text", "原始文本"),
)

CONFIRMED_COLUMNS = (
    ("worker_name", "工人姓名"),
    ("labor_trade", "工种"),
    ("project_id", "Project ID"),
    ("project_name", "项目名称"),
    ("labor_total_hours", "累计工时"),
    ("labor_total_cost", "累计人工费"),
    ("scope_cost_code", "scope_cost_code"),
    ("flow_cost_code", "flow_cost_code"),
    ("source_request_no", "来源流程编号"),
    ("labor_state", "状态"),
    ("labor_confidence", "置信度"),
)


class LaborAnalysisDialog(QDialog):
    """Labor recognition workbench with editable confirmation rows."""

    def __init__(
        self,
        *,
        load_entries: Callable[[], Sequence[LaborEntry]],
        confirm_entries: Callable[[Sequence[LaborEntry]], int],
        load_confirmed_rows: Callable[[], Sequence[Mapping[str, object]]],
        parent=None,
    ):
        super().__init__(parent)
        self.setObjectName("labor_analysis_dialog")
        self.setWindowTitle("工时分析")
        self.resize(1280, 720)
        self._load_entries = load_entries
        self._confirm_entries = confirm_entries
        self._load_confirmed_rows = load_confirmed_rows
        self._entries: list[LaborEntry] = []
        self._build_ui()
        self.reload_entries()
        self.reload_confirmed_rows()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        toolbar = QHBoxLayout()
        self.btn_refresh = QPushButton("重新解析当前记录", self)
        self.btn_refresh.setObjectName("labor_analysis_refresh_btn")
        self.chk_pending = QCheckBox("只看待确认", self)
        self.chk_pending.setObjectName("labor_analysis_pending_only")
        self.chk_low_confidence = QCheckBox("只看低置信度", self)
        self.chk_low_confidence.setObjectName("labor_analysis_low_confidence_only")
        self.btn_confirm_selected = QPushButton("确认选中行", self)
        self.btn_confirm_selected.setObjectName("labor_analysis_confirm_selected_btn")
        self.btn_confirm_all = QPushButton("确认全部可见行", self)
        self.btn_confirm_all.setObjectName("labor_analysis_confirm_all_btn")
        self.btn_refresh_confirmed = QPushButton("刷新已确认记录", self)
        self.btn_refresh_confirmed.setObjectName("labor_analysis_refresh_confirmed_btn")
        for widget in (
            self.btn_refresh,
            self.chk_pending,
            self.chk_low_confidence,
            self.btn_confirm_selected,
            self.btn_confirm_all,
            self.btn_refresh_confirmed,
        ):
            toolbar.addWidget(widget)
        toolbar.addStretch(1)
        layout.addLayout(toolbar)

        layout.addWidget(QLabel("解析结果（可编辑后确认）", self))
        self.entries_table = QTableWidget(self)
        self.entries_table.setObjectName("labor_analysis_entries_table")
        self.entries_table.setColumnCount(len(LABOR_ENTRY_COLUMNS))
        self.entries_table.setHorizontalHeaderLabels([label for _key, label in LABOR_ENTRY_COLUMNS])
        self.entries_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.entries_table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        layout.addWidget(self.entries_table, 3)

        layout.addWidget(QLabel("已确认工时条目", self))
        self.confirmed_table = QTableWidget(self)
        self.confirmed_table.setObjectName("labor_analysis_confirmed_table")
        self.confirmed_table.setColumnCount(len(CONFIRMED_COLUMNS))
        self.confirmed_table.setHorizontalHeaderLabels([label for _key, label in CONFIRMED_COLUMNS])
        self.confirmed_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.confirmed_table, 2)

        self.btn_refresh.clicked.connect(self.reload_entries)
        self.chk_pending.toggled.connect(self._apply_filters)
        self.chk_low_confidence.toggled.connect(self._apply_filters)
        self.btn_confirm_selected.clicked.connect(self.confirm_selected_rows)
        self.btn_confirm_all.clicked.connect(self.confirm_visible_rows)
        self.btn_refresh_confirmed.clicked.connect(self.reload_confirmed_rows)

    def reload_entries(self) -> None:
        self._entries = list(self._load_entries())
        self._render_entries()

    def reload_confirmed_rows(self) -> None:
        rows = list(self._load_confirmed_rows())
        self.confirmed_table.setRowCount(len(rows))
        for row_idx, row in enumerate(rows):
            for col_idx, (key, _label) in enumerate(CONFIRMED_COLUMNS):
                self.confirmed_table.setItem(row_idx, col_idx, QTableWidgetItem(_display(row.get(key))))
        self.confirmed_table.resizeColumnsToContents()

    def confirm_selected_rows(self) -> None:
        rows = sorted({index.row() for index in self.entries_table.selectedIndexes()})
        if not rows and self.entries_table.currentRow() >= 0:
            rows = [self.entries_table.currentRow()]
        self._confirm_rows(rows)

    def confirm_visible_rows(self) -> None:
        self._confirm_rows(list(range(self.entries_table.rowCount())))

    def _confirm_rows(self, rows: Sequence[int]) -> None:
        entries = [self._entry_from_table_row(row) for row in rows if row >= 0]
        if not entries:
            QMessageBox.information(self, "工时确认", "请先选择要确认的工时行。")
            return
        count = self._confirm_entries(entries)
        QMessageBox.information(self, "工时确认", f"已写入 {count} 条工时记录。")
        self.reload_confirmed_rows()

    def _render_entries(self) -> None:
        filtered = [entry for entry in self._entries if self._passes_filters(entry)]
        self.entries_table.setRowCount(len(filtered))
        for row_idx, entry in enumerate(filtered):
            for col_idx, (key, _label) in enumerate(LABOR_ENTRY_COLUMNS):
                value = _entry_value(entry, key)
                item = QTableWidgetItem(_display(value))
                item.setData(Qt.ItemDataRole.UserRole, entry)
                if _needs_confirmation(entry):
                    item.setBackground(QColor("#FFF4CE"))
                self.entries_table.setItem(row_idx, col_idx, item)
        self.entries_table.resizeColumnsToContents()

    def _apply_filters(self) -> None:
        self._render_entries()

    def _passes_filters(self, entry: LaborEntry) -> bool:
        if self.chk_pending.isChecked() and entry.state != "pending":
            return False
        if self.chk_low_confidence.isChecked() and entry.confidence >= 0.7:
            return False
        return True

    def _entry_from_table_row(self, row: int) -> LaborEntry:
        first_item = self.entries_table.item(row, 0)
        original = first_item.data(Qt.ItemDataRole.UserRole) if first_item is not None else None
        original = original if isinstance(original, LaborEntry) else LaborEntry(worker_name="")

        values = {
            key: self.entries_table.item(row, col_idx).text().strip()
            if self.entries_table.item(row, col_idx) is not None
            else ""
            for col_idx, (key, _label) in enumerate(LABOR_ENTRY_COLUMNS)
        }
        return LaborEntry(
            worker_name=values["worker_name"],
            trade=values["trade"],
            project_token=values["project_token"],
            project_id=values["project_id"],
            project_name=values["project_name"],
            date_range=values["date_range"],
            days=_float_or_none(values["days"]),
            hours=_float_or_none(values["hours"]),
            day_rate=_float_or_none(values["day_rate"]),
            hour_rate=_float_or_none(values["hour_rate"]),
            total_cost=_float_or_none(values["total_cost"]),
            scope_cost_code=values["scope_cost_code"],
            flow_cost_code=values["flow_cost_code"],
            source_request_no=values["source_request_no"],
            state=values["state"] or original.state,
            confidence=_float_or_none(values["confidence"]) or original.confidence,
            raw_text=values["raw_text"] or original.raw_text,
            remark=values["remark"],
        )


def _entry_value(entry: LaborEntry, key: str) -> object:
    if key == "total_hours":
        if entry.hours is not None:
            return entry.hours
        if entry.days is not None:
            return entry.days * 8.0
        return ""
    return getattr(entry, key)


def _needs_confirmation(entry: LaborEntry) -> bool:
    return (
        entry.state == "pending"
        or entry.confidence < 0.7
        or not entry.worker_name
        or not entry.project_id
        or not entry.scope_cost_code
    )


def _display(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _float_or_none(value: str) -> float | None:
    if value == "":
        return None
    try:
        return float(value.replace(",", ""))
    except ValueError:
        return None
