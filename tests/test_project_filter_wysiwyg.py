"""④ 项目筛选所见即所得(WYSIWYG)：只认「勾选」，高亮选中不算勾选。

旧 bug：列表是 ExtendedSelection，`_on_selection_changed` 把高亮选中的行自动勾选，
且筛选成员取「勾选 ∪ 选中」——于是"高亮3行"被算成已选，"已勾选N项"与实际勾选对不上。
修复后：勾选(checkbox)是唯一筛选口径，高亮/选中不影响勾选与筛选。
"""

from PyQt6.QtCore import Qt


def _widget(qapp, names):
    from costflow.views.project_filter import ProjectFilterWidget

    w = ProjectFilterWidget()
    w.set_project_names(names)
    return w


def _item_for(w, name):
    for i in range(w.list_widget.count()):
        it = w.list_widget.item(i)
        if it.data(Qt.ItemDataRole.UserRole) == name:
            return it
    return None


def _checked(w):
    return {
        w.list_widget.item(i).data(Qt.ItemDataRole.UserRole)
        for i in range(w.list_widget.count())
        if w.list_widget.item(i).checkState() == Qt.CheckState.Checked
    }


def test_highlight_select_does_not_check(qapp):
    w = _widget(qapp, ["A Project", "B Project", "C Project"])
    w._select_none_visible()  # 先全不选
    assert _checked(w) == set()

    # 高亮选中 B、C（在 Excel/WPS 里这不等于勾选）。
    _item_for(w, "B Project").setSelected(True)
    _item_for(w, "C Project").setSelected(True)

    # 不应因高亮而被勾选。
    assert _checked(w) == set()


def test_filter_membership_only_counts_checked(qapp):
    w = _widget(qapp, ["A Project", "B Project", "C Project"])
    w._select_none_visible()
    # 只勾选 A；高亮(但不勾)B、C。
    _item_for(w, "A Project").setCheckState(Qt.CheckState.Checked)
    _item_for(w, "B Project").setSelected(True)
    _item_for(w, "C Project").setSelected(True)
    # 高亮没有偷偷勾上 B/C（冻结前的勾选集合只含 A）。
    assert _checked(w) == {"A Project"}

    w.add_current_term()  # 冻结当前勾选为一个分组

    members = set()
    for g in w._pending_groups:
        members |= set(g.members)
    # 分组成员只取勾选项，高亮的 B/C 不计入。
    assert "A Project" in members
    assert "B Project" not in members
    assert "C Project" not in members


def test_list_uses_no_selection_mode(qapp):
    from PyQt6.QtWidgets import QAbstractItemView

    w = _widget(qapp, ["A Project", "B Project"])
    # 取消多选高亮，避免"高亮 ≠ 勾选"的视觉误导（只剩 checkbox 一种状态）。
    assert w.list_widget.selectionMode() == QAbstractItemView.SelectionMode.NoSelection


def test_click_row_toggles_checkbox(qapp):
    """④ 点行(不只是点 checkbox)也能切换勾选 —— Excel/WPS 式，单次切换。"""
    from PyQt6.QtCore import QEvent, QPointF
    from PyQt6.QtGui import QMouseEvent

    w = _widget(qapp, ["A Project", "B Project"])
    w._select_none_visible()
    w.list_widget.show()
    qapp.processEvents()
    item = _item_for(w, "A Project")
    assert item.checkState() == Qt.CheckState.Unchecked

    def _click(it):
        rect = w.list_widget.visualItemRect(it)
        ev = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(rect.center()),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        w.list_widget.mouseReleaseEvent(ev)

    _click(item)
    assert item.checkState() == Qt.CheckState.Checked  # 点行→勾上
    assert "a project" not in w._user_unchecked  # 下游状态联动
    _click(item)
    assert item.checkState() == Qt.CheckState.Unchecked  # 再点→取消
