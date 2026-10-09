"""单元格历史查看对话框 (右键 →「查看单元格历史」)。

adjustment_log 表已在每次单元格编辑时记录 old→new + 用户 + 时间，本对话框只读地
按 (record_id, column_key) 展示该单元格的全部修改时间线。
"""

from __future__ import annotations

from collections.abc import Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from costflow.services.i18n import t
from costflow.views.grid_columns import column_title

_COLUMN_KEYS = (
    "dlg.cell_history.col.time",
    "dlg.cell_history.col.user",
    "dlg.cell_history.col.old",
    "dlg.cell_history.col.new",
)


def _format_time(row) -> str:
    # prefer the pre-formatted date; fall back to the raw epoch.
    try:
        date = row["adjusted_date"]
    except (KeyError, IndexError, TypeError):
        date = ""
    if date:
        return str(date)
    try:
        return str(row["adjusted_at"] or "")
    except (KeyError, IndexError, TypeError):
        return ""


class CellHistoryDialog(QDialog):
    """Read-only timeline of one cell's edits (oldest → newest)."""

    def __init__(
        self,
        history: Sequence,
        *,
        column_key: str = "",
        column_label: str = "",
        details_text: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("cell_history_dialog")
        self.setWindowTitle(t("dlg.cell_history.title"))
        self.resize(760, 560)

        layout = QVBoxLayout(self)
        # #9(owner 2026-06-18): 单元格点开内容「挤成一坨」→ 加大窗口/留白, 详情框自动换行、够高、可读。
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        display_column = (
            column_title(column_key, column_label) if column_key else str(column_label or "")
        )
        title = (
            t("dlg.cell_history.heading_named").format(column=display_column)
            if column_label
            else t("dlg.cell_history.heading")
        )
        layout.addWidget(QLabel(title))

        # 条 6: 原「查看修改详情 / 公式来源」已并入本弹窗——顶部展示 公式来源 / 覆盖 / 冲突。
        if details_text:
            layout.addWidget(QLabel(t("dlg.cell_history.details")))
            detail_box = QPlainTextEdit(self)
            detail_box.setObjectName("cell_history_details")
            detail_box.setReadOnly(True)
            detail_box.setPlainText(details_text)
            # #9: 自动按宽换行 + 充裕高度 + 内边距, 长文本不再挤成一坨(原 150px 限死)。
            detail_box.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
            detail_box.setMinimumHeight(120)
            detail_box.setMaximumHeight(280)
            detail_box.setStyleSheet(
                "QPlainTextEdit#cell_history_details { padding: 10px; }"
            )
            layout.addWidget(detail_box)

        table = QTableWidget(0, len(_COLUMN_KEYS), self)
        table.setObjectName("cell_history_table")
        table.setHorizontalHeaderLabels([t(key) for key in _COLUMN_KEYS])
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table = table
        self._fill(history)
        layout.addWidget(table, 1)

        if not history:
            layout.addWidget(QLabel(t("dlg.cell_history.empty")))

    def _fill(self, history: Sequence) -> None:
        def _get(row, key):
            try:
                return row[key]
            except (KeyError, IndexError, TypeError):
                return ""

        for r in history:
            i = self.table.rowCount()
            self.table.insertRow(i)
            values = (
                _format_time(r),
                str(_get(r, "user_name") or t("dlg.cell_history.unknown_user")),
                str(_get(r, "original_value") or ""),
                str(_get(r, "new_value") or ""),
            )
            for col, val in enumerate(values):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(i, col, item)
