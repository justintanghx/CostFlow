"""PyQt workbench for UI redesign plan consistency acceptance."""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from costflow.services.plan_acceptance import (
    STATUS_LABELS,
    AcceptanceItem,
    AcceptanceStatus,
    PlanAcceptanceService,
)

_STATUS_COLORS = {
    AcceptanceStatus.UI_READY: QColor("#1b5e20"),
    AcceptanceStatus.SERVICE_ONLY: QColor("#e65100"),
    AcceptanceStatus.MISSING: QColor("#b71c1c"),
}


class PlanAcceptanceDialog(QDialog):
    """Non-modal-friendly dialog listing plan requirements and live UI probe results."""

    def __init__(
        self,
        *,
        evaluate_fn: Callable[[], list[AcceptanceItem]],
        open_action_fn: Callable[[str], None] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._evaluate_fn = evaluate_fn
        self._open_action_fn = open_action_fn
        self._service = PlanAcceptanceService()
        self._items: list[AcceptanceItem] = []
        self.setWindowTitle("计划一致性验收")
        self.resize(1080, 640)
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        self._summary_label = QLabel(self)
        self._summary_label.setWordWrap(True)
        layout.addWidget(self._summary_label)

        hint = QLabel(
            "判定规则：只有用户能在 PyQt 界面中看到并操作才算「已有 UI 且可操作」。"
            "仅 Service/Repository/Test 不算完成。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #555; font-size: 11px;")
        layout.addWidget(hint)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("状态筛选："))
        self._status_filter = QComboBox(self)
        self._status_filter.addItem("全部", "")
        for status in AcceptanceStatus:
            self._status_filter.addItem(STATUS_LABELS[status], status.value)
        self._status_filter.currentIndexChanged.connect(self._apply_filters)
        filter_row.addWidget(self._status_filter)

        filter_row.addWidget(QLabel("类别："))
        self._category_filter = QComboBox(self)
        self._category_filter.addItem("全部", "")
        self._category_filter.currentIndexChanged.connect(self._apply_filters)
        filter_row.addWidget(self._category_filter)
        filter_row.addStretch()
        layout.addLayout(filter_row)

        self._table = QTableWidget(0, 5, self)
        self._table.setHorizontalHeaderLabels(
            ["类别", "要求", "计划引用", "状态", "检测说明"]
        )
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self._table.verticalHeader().setVisible(False)
        layout.addWidget(self._table)

        actions = QHBoxLayout()
        self._btn_refresh = QPushButton("刷新检测", self)
        self._btn_refresh.clicked.connect(self.refresh)
        actions.addWidget(self._btn_refresh)

        self._btn_copy = QPushButton("复制清单", self)
        self._btn_copy.clicked.connect(self._copy_checklist)
        actions.addWidget(self._btn_copy)

        self._btn_open = QPushButton("打开相关界面", self)
        self._btn_open.clicked.connect(self._open_selected)
        actions.addWidget(self._btn_open)

        close_btn = QPushButton("关闭", self)
        close_btn.clicked.connect(self.close)
        actions.addStretch()
        actions.addWidget(close_btn)
        layout.addLayout(actions)

    def refresh(self) -> None:
        self._items = self._evaluate_fn()
        categories = sorted({item.category for item in self._items})
        current = self._category_filter.currentData()
        self._category_filter.blockSignals(True)
        self._category_filter.clear()
        self._category_filter.addItem("全部", "")
        for category in categories:
            self._category_filter.addItem(category, category)
        if current:
            index = self._category_filter.findData(current)
            if index >= 0:
                self._category_filter.setCurrentIndex(index)
        self._category_filter.blockSignals(False)
        self._update_summary()
        self._apply_filters()

    def _update_summary(self) -> None:
        counts = PlanAcceptanceService.summarize(self._items)
        self._summary_label.setText(
            f"共 {counts['total']} 项 · "
            f"UI 可操作 {counts.get(AcceptanceStatus.UI_READY.value, 0)} · "
            f"仅 Service {counts.get(AcceptanceStatus.SERVICE_ONLY.value, 0)} · "
            f"未实现 {counts.get(AcceptanceStatus.MISSING.value, 0)} · "
            f"UI 通过率 {counts.get('ui_ready_rate', 0)}%"
        )

    def _apply_filters(self) -> None:
        status_value = self._status_filter.currentData()
        category_value = self._category_filter.currentData() or ""
        status = AcceptanceStatus(status_value) if status_value else None
        visible = self._service.filter_items(
            self._items, status=status, category=category_value
        )
        self._table.setRowCount(len(visible))
        for row_index, item in enumerate(visible):
            cells = (
                item.category,
                item.title,
                item.plan_ref,
                STATUS_LABELS[item.status],
                item.evidence,
            )
            for col_index, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                if col_index == 3:
                    color = _STATUS_COLORS.get(item.status)
                    if color is not None:
                        cell.setForeground(color)
                self._table.setItem(row_index, col_index, cell)
            self._table.item(row_index, 0).setData(Qt.ItemDataRole.UserRole, item.id)

    def _selected_item(self) -> AcceptanceItem | None:
        row = self._table.currentRow()
        if row < 0:
            return None
        item_id = self._table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        for item in self._items:
            if item.id == item_id:
                return item
        return None

    def _open_selected(self) -> None:
        item = self._selected_item()
        if item is None:
            QMessageBox.information(self, "打开界面", "请先选择一行验收项。")
            return
        if item.status != AcceptanceStatus.UI_READY:
            QMessageBox.information(
                self,
                "打开界面",
                f"「{item.title}」当前为 {STATUS_LABELS[item.status]}，无已接 UI 入口可打开。",
            )
            return
        if not item.open_action_id:
            QMessageBox.information(
                self,
                "打开界面",
                f"「{item.title}」已接 UI，但未配置快捷打开动作。",
            )
            return
        if self._open_action_fn is None:
            QMessageBox.warning(self, "打开界面", "未配置 open_action 回调。")
            return
        if item.open_action_id == "acceptance.open":
            return
        try:
            self._open_action_fn(item.open_action_id)
        except Exception as exc:
            QMessageBox.warning(self, "打开界面", f"无法打开：\n{exc}")

    def _copy_checklist(self) -> None:
        lines = ["# CostFlow 计划一致性验收清单", ""]
        for item in self._items:
            lines.append(
                f"- [{STATUS_LABELS[item.status]}] {item.category} / {item.title} "
                f"({item.plan_ref}) — {item.evidence}"
            )
        text = "\n".join(lines)
        self._copy_to_clipboard(text)
        QMessageBox.information(self, "复制清单", "验收清单已复制到剪贴板。")

    def _copy_to_clipboard(self, text: str) -> None:
        from PyQt6.QtWidgets import QApplication

        QApplication.clipboard().setText(text)
