"""#2 列筛选文本筛选——「开头是/结尾是」操作符 + 自定义筛选(两条件 与/或)。

仿 test_color_filter 的三层范式：HeaderFilterSpec.matches() 单测 + 持久化 round-trip
+ apply_header_state_to_rows 集成 + qapp 无头对话框测 result_spec()。
"""

from costflow.services.grid_filter_sort import apply_header_state_to_rows
from costflow.views.excel_header_menu import (
    TEXT_CONTAINS,
    TEXT_ENDS,
    TEXT_EQUALS,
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
