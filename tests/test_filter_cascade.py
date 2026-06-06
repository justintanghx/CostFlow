"""Bug① 列筛选递进(cascading) —— 像 Excel/WPS：先筛 A 列，再开 B 列筛选菜单时，
B 的候选值只来自"已通过 A 列筛选"的行。否则用户会勾到当前视图里根本不存在的值，
两个筛选一 AND 就全空了。

cascading_rows(rows, filters, col_key) = 应用"除 col_key 自己以外"的所有列筛选后的行，
供 col_key 的筛选菜单收集候选值/颜色。
"""

from costflow.services.grid_filter_sort import apply_header_state_to_rows, cascading_rows
from costflow.views.excel_header_menu import HeaderFilterSpec
from costflow.views.grid import GridRow


def _rows():
    return [
        GridRow(
            row_id="1",
            record_id=1,
            level=2,
            cells={"recognized_project_name": "甲", "project_name": "P"},
            cell_backgrounds={"recognized_project_name": "#FFF59D"},
        ),
        GridRow(
            row_id="2",
            record_id=2,
            level=2,
            cells={"recognized_project_name": "乙", "project_name": "Q"},
            cell_backgrounds={"recognized_project_name": "#FFF59D"},
        ),
        GridRow(
            row_id="3",
            record_id=3,
            level=2,
            cells={"recognized_project_name": "丙", "project_name": "R"},
            cell_backgrounds={"recognized_project_name": ""},  # 无色
        ),
    ]


_COLS = {"recognized_project_name", "project_name"}


def test_cascading_rows_excludes_own_column_filter():
    rows = _rows()
    # 先按颜色筛 识别项目名称（只留黄色 #FFF59D）→ 命中 row 1、2。
    filters = {
        "recognized_project_name": HeaderFilterSpec(
            column_key="recognized_project_name", selected_colors={"#FFF59D"}
        )
    }
    # 打开 project_name 的筛选菜单：候选行 = 通过"颜色筛"后的行（递进）= 1、2，不含 3。
    cand = cascading_rows(rows, filters, "project_name", column_keys=_COLS)
    assert {r.row_id for r in cand} == {"1", "2"}
    # 即候选值只有 P、Q（不会出现 R）——用户勾了就一定筛得出，不会全空。
    vals = {r.cells["project_name"] for r in cand}
    assert vals == {"P", "Q"}


def test_cascading_rows_for_self_column_ignores_its_own_filter():
    rows = _rows()
    # 打开 识别项目名称 自己的菜单时，要忽略它自己的筛选，显示全部候选色/值。
    filters = {
        "recognized_project_name": HeaderFilterSpec(
            column_key="recognized_project_name", selected_colors={"#FFF59D"}
        )
    }
    cand = cascading_rows(rows, filters, "recognized_project_name", column_keys=_COLS)
    assert {r.row_id for r in cand} == {"1", "2", "3"}


def test_combined_filters_after_cascading_are_not_empty():
    rows = _rows()
    # 颜色筛(黄) + 在候选(P/Q)里勾 P → AND 后应留下 row 1，而不是全空。
    filters = {
        "recognized_project_name": HeaderFilterSpec(
            column_key="recognized_project_name", selected_colors={"#FFF59D"}
        ),
        "project_name": HeaderFilterSpec(column_key="project_name", selected_values={"P"}),
    }
    out = apply_header_state_to_rows(rows, filters, {}, column_keys=_COLS)
    assert [r.row_id for r in out] == ["1"]
