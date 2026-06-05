"""项目筛选 WPS 式操作: 仅筛选此项 / 反选 (便于一键只看某项目, 如"未识别")。"""

from PyQt6.QtCore import Qt


def _widget(qapp, names):
    from costflow.views.project_filter import ProjectFilterWidget

    w = ProjectFilterWidget()
    w.set_project_names(names)
    return w


def _checked(w):
    return {
        w.list_widget.item(i).data(Qt.ItemDataRole.UserRole)
        for i in range(w.list_widget.count())
        if w.list_widget.item(i).checkState() == Qt.CheckState.Checked
    }


def _item_for(w, name):
    for i in range(w.list_widget.count()):
        it = w.list_widget.item(i)
        if it.data(Qt.ItemDataRole.UserRole) == name:
            return it
    return None


def test_select_only_this_keeps_one_unchecks_rest(qapp):
    w = _widget(qapp, ["A Project", "B Project", "(未识别/空)"])
    target = _item_for(w, "(未识别/空)")
    assert target is not None
    w._select_only_visible(target)
    assert _checked(w) == {"(未识别/空)"}  # 一键只看未识别


def test_invert_visible(qapp):
    w = _widget(qapp, ["A Project", "B Project"])
    only_a = _item_for(w, "A Project")
    w._select_only_visible(only_a)  # now only A checked
    assert _checked(w) == {"A Project"}
    w._invert_visible()  # → only B checked
    assert _checked(w) == {"B Project"}
