"""#2 列筛选文本筛选——「开头是/结尾是」操作符 + 自定义筛选(两条件 与/或)。

仿 test_color_filter 的三层范式：HeaderFilterSpec.matches() 单测 + 持久化 round-trip
+ apply_header_state_to_rows 集成 + qapp 无头对话框测 result_spec()。
"""

from costflow.services.grid_filter_sort import apply_header_state_to_rows
from costflow.views.excel_header_menu import (
    TEXT_CONTAINS,
    TEXT_ENDS,
    TEXT_EQUALS,
    TEXT_JOIN_AND,
    TEXT_JOIN_OR,
    TEXT_NOT_CONTAINS,
    TEXT_NOT_EQUALS,
    TEXT_STARTS,
    HeaderFilterSpec,
)


class _Row:
    def __init__(self, val):
        self.cells = {"k": val}
        self.cell_backgrounds = {"k": ""}


# ---------------- 提交1: 开头是 / 结尾是 ----------------


def test_text_starts_with():
    spec = HeaderFilterSpec(column_key="k", text_mode=TEXT_STARTS, text_query="61")
    assert spec.matches("61 Irving Ave")
    assert spec.matches("61")
    assert not spec.matches("761 Pine")  # 不是以 61 开头
    assert not spec.matches("Ave 61")
    # 大小写不敏感
    assert HeaderFilterSpec(column_key="k", text_mode=TEXT_STARTS, text_query="ab").matches("ABcd")


def test_text_ends_with():
    spec = HeaderFilterSpec(column_key="k", text_mode=TEXT_ENDS, text_query="ave")
    assert spec.matches("61 Irving Ave")  # 大小写不敏感
    assert not spec.matches("Ave 61")
    assert HeaderFilterSpec(column_key="k", text_mode=TEXT_ENDS, text_query="3").matches("1343")


def test_existing_operators_no_regression():
    assert HeaderFilterSpec(column_key="k", text_mode=TEXT_CONTAINS, text_query="ir").matches(
        "61 Irving"
    )
    assert not HeaderFilterSpec(
        column_key="k", text_mode=TEXT_NOT_CONTAINS, text_query="ir"
    ).matches("61 Irving")
    assert HeaderFilterSpec(column_key="k", text_mode=TEXT_EQUALS, text_query="61").matches("61")
    assert not HeaderFilterSpec(column_key="k", text_mode=TEXT_EQUALS, text_query="61").matches(
        "611"
    )
    assert HeaderFilterSpec(column_key="k", text_mode=TEXT_NOT_EQUALS, text_query="61").matches(
        "611"
    )


def test_apply_filters_starts_with():
    rows = [_Row("61 Irving"), _Row("761 Pine"), _Row("61 Oak")]
    filters = {"k": HeaderFilterSpec(column_key="k", text_mode=TEXT_STARTS, text_query="61")}
    out = apply_header_state_to_rows(rows, filters, {})
    assert [r.cells["k"] for r in out] == ["61 Irving", "61 Oak"]


def test_menu_text_starts_ends(qapp):
    from costflow.views.excel_header_menu import ExcelHeaderMenu

    dlg = ExcelHeaderMenu("k", "L", ["a", "b"])
    # 下拉应含 6 个操作符
    items = [dlg.text_mode.itemText(i) for i in range(dlg.text_mode.count())]
    assert TEXT_STARTS in items and TEXT_ENDS in items
    # 选「开头是」+填值 → result_spec 得对
    dlg.text_mode.setCurrentText(TEXT_STARTS)
    dlg.text_input.setText("61")
    spec = dlg.result_spec()
    assert spec.text_mode == TEXT_STARTS
    assert spec.text_query == "61"


# ---------------- 提交2: 自定义筛选(条件2 + 与/或) ----------------


def _custom(join):
    """开头是 61 <join> 结尾是 ave。"""
    return HeaderFilterSpec(
        column_key="k",
        text_mode=TEXT_STARTS,
        text_query="61",
        text_mode2=TEXT_ENDS,
        text_query2="ave",
        text_join=join,
    )


def test_custom_and():
    spec = _custom(TEXT_JOIN_AND)
    assert spec.matches("61 Irving Ave")  # 两者都满足
    assert not spec.matches("61 Pine")  # 不以 ave 结尾
    assert not spec.matches("Other Ave")  # 不以 61 开头


def test_custom_or():
    spec = _custom(TEXT_JOIN_OR)
    assert spec.matches("61 Pine")  # 满足条件1
    assert spec.matches("Other Ave")  # 满足条件2
    assert not spec.matches("Other Pine")  # 都不满足


def test_only_second_condition_active():
    # 只填条件2 → 当作单条件，且不被 is_empty 判空丢弃
    spec = HeaderFilterSpec(column_key="k", text_mode2=TEXT_ENDS, text_query2="ave")
    assert not spec.is_empty()
    assert spec.matches("61 Ave")
    assert not spec.matches("61 Pine")


def test_custom_round_trips():
    spec = _custom(TEXT_JOIN_OR)
    restored = HeaderFilterSpec.from_dict(spec.to_dict())
    assert restored.text_mode2 == TEXT_ENDS
    assert restored.text_query2 == "ave"
    assert restored.text_join == TEXT_JOIN_OR
    # 旧持久化(无新字段) 仍能读, 取默认值
    legacy = HeaderFilterSpec.from_dict({"column_key": "k", "text_query": "x"})
    assert legacy.text_query2 == ""
    assert legacy.text_join == TEXT_JOIN_AND


def test_apply_filters_custom_or():
    rows = [_Row("61 Pine"), _Row("Other Ave"), _Row("Other Pine")]
    filters = {"k": _custom(TEXT_JOIN_OR)}
    out = apply_header_state_to_rows(rows, filters, {})
    assert [r.cells["k"] for r in out] == ["61 Pine", "Other Ave"]


def test_menu_custom(qapp):
    from costflow.views.excel_header_menu import ExcelHeaderMenu

    dlg = ExcelHeaderMenu("k", "L", ["a", "b"])
    dlg.text_mode.setCurrentText(TEXT_STARTS)
    dlg.text_input.setText("61")
    dlg.text_mode2.setCurrentText(TEXT_ENDS)
    dlg.text_input2.setText("ave")
    dlg.rb_join_or.setChecked(True)
    spec = dlg.result_spec()
    assert spec.text_mode == TEXT_STARTS and spec.text_query == "61"
    assert spec.text_mode2 == TEXT_ENDS and spec.text_query2 == "ave"
    assert spec.text_join == TEXT_JOIN_OR
