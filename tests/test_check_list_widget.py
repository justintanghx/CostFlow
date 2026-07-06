"""④+ 统一勾选机制：CheckListWidget —— 点行或点 checkbox 都切换勾选(单次,不双触发)。

owner 要求：所有筛选都像 Excel/WPS，既能点行也能点 checkbox；点已勾选的行会取消勾选；
勾选(CheckState)是唯一口径，高亮选中不算勾选。
"""

import pytest
from PyQt6.QtCore import QEvent, QPointF, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QAbstractItemView, QListWidgetItem

pytestmark = pytest.mark.ui


def _make(qapp):
    from costflow.views.app_widgets import CheckListWidget

    w = CheckListWidget()
    for name, checked in [("A", False), ("B", True)]:
        it = QListWidgetItem(name)
        it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        it.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        w.addItem(it)
    w.resize(220, 120)
    w.show()
    qapp.processEvents()
    return w


def _left_click(w, item):
    rect = w.visualItemRect(item)
    pos = QPointF(rect.center())
    ev = QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        pos,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    w.mouseReleaseEvent(ev)


def test_no_selection_mode(qapp):
    w = _make(qapp)
    assert w.selectionMode() == QAbstractItemView.SelectionMode.NoSelection


def test_click_row_toggles_check_both_ways(qapp):
    w = _make(qapp)
    item = w.item(0)  # "A" 初始未勾
    assert item.checkState() == Qt.CheckState.Unchecked

    _left_click(w, item)  # 点行 → 勾上
    assert item.checkState() == Qt.CheckState.Checked

    _left_click(w, item)  # 再点已勾选行 → 取消（单次切换，不双触发抵消）
    assert item.checkState() == Qt.CheckState.Unchecked


def test_click_emits_itemChanged(qapp):
    w = _make(qapp)
    seen = []
    w.itemChanged.connect(lambda it: seen.append(it.checkState()))
    _left_click(w, w.item(0))
    # setCheckState 触发 itemChanged，下游(_on_item_changed/统计)才能联动。
    assert seen and seen[-1] == Qt.CheckState.Checked


def test_hover_only_btn_default_behavior(qapp):
    """show_only_btn=True: _on_only_btn_clicked 仅勾选 hover 项, 其余全不选。"""
    from costflow.views.app_widgets import CheckListWidget

    w = CheckListWidget(show_only_btn=True)
    items = []
    for name in ("X", "Y", "Z"):
        it = QListWidgetItem(name)
        it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        it.setCheckState(Qt.CheckState.Checked)
        w.addItem(it)
        items.append(it)
    w.resize(220, 120)
    w.show()
    qapp.processEvents()

    # 模拟 hover 在 Y
    w._hover_item = items[1]
    w._on_only_btn_clicked()

    assert items[0].checkState() == Qt.CheckState.Unchecked
    assert items[1].checkState() == Qt.CheckState.Checked
    assert items[2].checkState() == Qt.CheckState.Unchecked
