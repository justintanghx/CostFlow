"""Cumulative ten-step menus for personal cloud history and local drafts.

The provider keeps the cursor unchanged until its authoritative move completes.
"""

from __future__ import annotations

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from costflow.services.i18n import current_language, t

#: 下拉最多显示的步骤数(与 QUndoStack.setUndoLimit 一致, 控制内存)。
MAX_STEPS = 10

_HOVER_BG = "#E8F0FE"  # 累积高亮底色(浅蓝, 同应用其它悬停态)


class _UndoHistoryContent(QWidget):
    """菜单里的内容控件: 步骤列表 + 底部计数。悬停累积高亮, 点击发 ``stepChosen(target_index)``。"""

    stepChosen = pyqtSignal(int)

    def __init__(self, direction: str, parent=None):
        super().__init__(parent)
        self._direction = direction  # "undo" | "redo"
        self._targets: list[int] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        self._list = QListWidget(self)
        self._list.setMouseTracking(True)
        self._list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self._list.setMinimumWidth(420)
        self._list.setMaximumWidth(720)
        self._list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.itemEntered.connect(self._on_hover)
        self._list.itemClicked.connect(self._on_click)
        lay.addWidget(self._list)
        self._footer = QLabel("", self)
        self._footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._footer.setStyleSheet("color:#174ea6; font-weight:bold; padding:3px;")
        lay.addWidget(self._footer)

    def set_items(self, items: list[tuple], direction: str) -> None:
        """``items`` = [(label, target_index), ...] 最新在上。target_index 传给 setIndex。"""
        self._direction = direction
        self._list.clear()
        self._targets = []
        row_height = max(24, self._list.fontMetrics().height() + 8)
        for label, target in items:
            item = QListWidgetItem(str(label))
            item.setSizeHint(QSize(0, row_height))
            item.setToolTip(str(label))
            self._list.addItem(item)
            self._targets.append(int(target))
        if items:
            self._apply_highlight(0)  # 默认高亮首项 = 撤/重做 1 步
            rows = min(len(items), MAX_STEPS)
            self._list.setFixedHeight(rows * row_height + 2 * self._list.frameWidth())
        else:
            self._footer.setText(t(f"undo_history.empty.{direction}"))
            self._list.setFixedHeight(28)

    def _apply_highlight(self, upto_row: int) -> None:
        for r in range(self._list.count()):
            it = self._list.item(r)
            it.setBackground(QColor(_HOVER_BG) if r <= upto_row else QColor(Qt.GlobalColor.transparent))
        self._footer.setText(
            t(f"undo_history.steps.{self._direction}").format(count=upto_row + 1)
        )

    def _on_hover(self, item: QListWidgetItem) -> None:
        self._apply_highlight(self._list.row(item))

    def _on_click(self, item: QListWidgetItem) -> None:
        r = self._list.row(item)
        if 0 <= r < len(self._targets):
            self.stepChosen.emit(self._targets[r])


class UndoHistoryMenu(QMenu):
    """撤销或重做的历史下拉。``direction`` ∈ {"undo","redo"}。``stack`` = QUndoStack。"""

    def __init__(self, stack, direction: str, parent=None):
        super().__init__(parent)
        self._stack = stack
        self._direction = direction
        self._content = _UndoHistoryContent(direction, self)
        self._content.stepChosen.connect(self._on_step_chosen)
        act = QWidgetAction(self)
        act.setDefaultWidget(self._content)
        self.addAction(act)
        show_drafts = getattr(stack, "show_drafts", None)
        if callable(show_drafts):
            self.addAction(t("drafts.title"), show_drafts)
        self._location_menu = self.addMenu(t("undo_history.locate")) if callable(getattr(stack, "locate_action", None)) else None
        self.aboutToShow.connect(self._populate)
        refresh = getattr(stack, "refresh", None)
        if callable(refresh):
            self.aboutToShow.connect(refresh)
        changed = getattr(stack, "changed", None)
        if changed is not None:
            changed.connect(lambda: self._populate() if self.isVisible() else None)

    def _populate(self) -> None:
        stack = self._stack
        if self._location_menu is not None:
            self._location_menu.clear()
            self._location_menu.setTitle(t("undo_history.locate"))
            for item in stack.history[self._direction]:
                action = self._location_menu.addAction(item["description"].get(current_language(), t("undo_history.fallback_edit")))
                action.setEnabled(bool(item.get("location")) and stack._available() and not stack.pending)
                action.triggered.connect(lambda _checked=False, identity=item["action_id"]: stack.locate_action(identity))
        if stack is None:
            self._content.set_items([], self._direction)
            return
        history_items = getattr(stack, "history_items", None)
        if callable(history_items):
            items = history_items(self._direction)
            if items is not None:
                self._content.set_items(items, self._direction)
                return
        idx = stack.index()
        count = stack.count()
        items: list[tuple] = []
        if self._direction == "undo":
            # 已做命令, 最新在上: command i in [idx-1 .. idx-MAX]; 选它 → setIndex(i)(撤到该步前)。
            i = idx - 1
            while i >= 0 and len(items) < MAX_STEPS:
                items.append((stack.text(i) or t("undo_history.fallback_edit"), i))
                i -= 1
        else:
            # 已撤销命令, 下一个在上: command i in [idx .. idx+MAX]; 选它 → setIndex(i+1)(重做到含该步)。
            i = idx
            while i < count and len(items) < MAX_STEPS:
                items.append((stack.text(i) or t("undo_history.fallback_edit"), i + 1))
                i += 1
        self._content.set_items(items, self._direction)

    def _on_step_chosen(self, target_index: int) -> None:
        self.close()
        try:
            self._stack.setIndex(int(target_index))
        except Exception as e:  # pragma: no cover - defensive
            report = getattr(self._stack, "_show_error", None)
            if callable(report):
                report(e)
            else:
                QMessageBox.warning(self.parentWidget(), t("undo_history.title"), t("undo_history.retry_required"))
