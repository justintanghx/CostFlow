"""#2 Excel 式"按颜色筛选"——HeaderFilterSpec 颜色匹配 + 应用 + 菜单颜色页。"""

from costflow.services.grid_filter_sort import apply_header_state_to_rows
from costflow.views.excel_header_menu import HeaderFilterSpec


class _Row:
    def __init__(self, val, color):
        self.cells = {"k": val}
        self.cell_backgrounds = {"k": color}


def test_color_spec_matches_and_round_trips():
    spec = HeaderFilterSpec(column_key="k", selected_colors={"#FFF59D"})
    assert spec.matches("anything", "#FFF59D")
    assert spec.matches("anything", "#fff59d")  # case-insensitive
    assert not spec.matches("anything", "#FFCDD2")
    assert not spec.matches("anything", "")  # 无填充 excluded
    # no color filter → everything passes
    assert HeaderFilterSpec(column_key="k").matches("x", "#FFF59D")
    # persistence round-trip
    restored = HeaderFilterSpec.from_dict(spec.to_dict())
    assert restored.selected_colors == {"#FFF59D"}


def test_apply_filters_filters_by_color():
    rows = [_Row("a", "#FFF59D"), _Row("b", ""), _Row("c", "#FFCDD2")]
    filters = {"k": HeaderFilterSpec(column_key="k", selected_colors={"#FFF59D"})}
    out = apply_header_state_to_rows(rows, filters, {})
    assert [r.cells["k"] for r in out] == ["a"]


def test_menu_color_tab(qapp):
    """③ 修复后: 颜色筛选默认全不选; 勾选目标颜色 → 只显示该颜色行(不需要先反选其他)。"""
    from PyQt6.QtCore import Qt

    from costflow.views.excel_header_menu import ExcelHeaderMenu

    dlg = ExcelHeaderMenu("k", "L", ["a", "b"], candidate_colors=["#FFF59D", "", "#FFCDD2"])
    assert dlg.color_list is not None
    assert dlg.color_list.count() == 3
    # 新默认：全不勾 = 不筛。直接检查空选时无颜色筛选。
    assert dlg.result_spec().selected_colors is None
    # 勾选想显示的颜色（WPS/Excel 式：勾哪个看哪个）
    for i in range(dlg.color_list.count()):
        it = dlg.color_list.item(i)
        if it.data(Qt.ItemDataRole.UserRole) == "#FFF59D":
            it.setCheckState(Qt.CheckState.Checked)
    spec = dlg.result_spec()
    assert spec.selected_colors == {"#FFF59D"}


def test_menu_no_color_tab_when_single_color(qapp):
    from costflow.views.excel_header_menu import ExcelHeaderMenu

    dlg = ExcelHeaderMenu("k", "L", ["a"], candidate_colors=["#FFF59D"])
    assert dlg.color_list is None  # 颜色少于 2 种 → 不显示颜色筛选页


def test_color_labels_translate_without_changing_color_identity(qapp):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    from PyQt6.QtCore import Qt

    from costflow.services.i18n import set_language
    from costflow.views.excel_header_menu import ExcelHeaderMenu

    try:
        set_language("zh")
        zh = ExcelHeaderMenu("k", "L", ["a"], candidate_colors=["", "#FFF59D"])
        zh_labels = [zh.color_list.item(i).text() for i in range(zh.color_list.count())]
        zh_ids = [
            zh.color_list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(zh.color_list.count())
        ]

        set_language("en")
        en = ExcelHeaderMenu("k", "L", ["a"], candidate_colors=["", "#FFF59D"])
        en_labels = [en.color_list.item(i).text() for i in range(en.color_list.count())]
        en_ids = [
            en.color_list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(en.color_list.count())
        ]

        assert zh_labels != en_labels
        assert zh_ids == en_ids == ["", "#FFF59D"]
    finally:
        set_language(previous_language)
