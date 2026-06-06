"""⑦ 项目筛选「已添加」: 一个项目名一个 chip(不再合并"N项"), × 单击即删该名。"""

from PyQt6.QtCore import Qt


def _w(qapp, names):
    from costflow.views.project_filter import ProjectFilterWidget

    w = ProjectFilterWidget()
    w.set_project_names(names)
    return w


def _item(w, name):
    for i in range(w.list_widget.count()):
        it = w.list_widget.item(i)
        if it.data(Qt.ItemDataRole.UserRole) == name:
            return it
    return None


def _check(w, *names):
    w._select_none_visible()
    for n in names:
        _item(w, n).setCheckState(Qt.CheckState.Checked)
    w.add_current_term()  # 固化为一个分组


def test_chips_one_per_name(qapp):
    w = _w(qapp, ["A Proj", "B Proj", "C Proj"])
    _check(w, "A Proj", "B Proj")
    # 两个项目名 → 两个 chip(而非 "X·2项" 一个)。
    assert w._chip_names() == ["A Proj", "B Proj"]


def test_remove_chip_removes_single_name(qapp):
    w = _w(qapp, ["A Proj", "B Proj"])
    _check(w, "A Proj", "B Proj")
    w._remove_chip_name("A Proj")
    assert w._chip_names() == ["B Proj"]  # 只删 A, 保留 B
    assert _item(w, "A Proj").checkState() == Qt.CheckState.Unchecked  # 同步取消勾选
