"""动态成本大改造 M9 / D10 (需求9): 底部合计行不遮挡数据与横向滚动条。

合计行(footer)必须放进 setViewportMargins 在数据区底部预留的专属空白带里:
顶边紧贴 viewport 底(不盖最后一行数据),底边不越过横向滚动条顶(不盖滚动条),
左/宽与 viewport 对齐(不伸进纵向滚动条)。回归 owner 报障的“合计行挡住数据”。
"""

from PyQt6.QtCore import Qt

from costflow.views.grid import Grid, GridRow
from costflow.views.grid_columns import ViewMode


def _make_grid_with_footer(qapp, *, rows: int = 40, width: int = 360, height: int = 240):
    grid = Grid()
    grid.set_view_mode(ViewMode.FLOW)
    data = []
    for k in range(rows):
        r = GridRow(row_id=f"r{k}", record_id=k, level=0)
        r.cells["flow_type"] = f"flow-{k}"
        r.cells["amount"] = "100"
        data.append(r)
    grid.set_rows(data)
    # 窄尺寸 + 多行 → 强制横向与纵向滚动条都出现, 复现 owner 的遮挡场景。
    grid.resize(width, height)
    grid.show()
    qapp.processEvents()
    footer = GridRow(row_id="__footer__", record_id=-1, level=0)
    footer.cells["flow_type"] = "合计（当前筛选）"
    footer.cells["amount"] = "4000"
    grid.set_footer_row(footer)
    qapp.processEvents()
    return grid


def test_footer_sits_below_viewport_not_over_data(qapp):
    grid = _make_grid_with_footer(qapp)
    fg = grid._footer_view.geometry()
    vp = grid.viewport().geometry()
    assert grid._footer_view.isVisible()
    # footer 顶边 = viewport 底边(数据区之下), 决不上探进数据区盖住最后一行。
    assert fg.y() >= vp.y() + vp.height() - 1
    # 高度 = 预留带高度(footer_total_height)。
    assert fg.height() == grid._footer_total_height()


def test_footer_does_not_cover_horizontal_scrollbar(qapp):
    grid = _make_grid_with_footer(qapp)
    hbar = grid.horizontalScrollBar()
    if not hbar.isVisible():
        # 没出现横向滚动条就无可遮挡; 该用例只在滚动条可见时有意义。
        return
    fg = grid._footer_view.geometry()
    # 横向滚动条占据控件底部 hbar.height() 这一条; footer 整体必须落在它之上。
    # (offscreen 平台 hbar.y() 不可靠, 故用控件高度减去滚动条高来推算滚动条顶边。)
    scrollbar_top = grid.height() - grid.frameWidth() - hbar.height()
    assert fg.y() + fg.height() <= scrollbar_top + 3


def test_last_row_reachable_above_footer(qapp):
    """滚到底时最后一行必须完整落在合计行之上, 不被裁切(D10 核心: 不遮挡数据)。"""
    grid = _make_grid_with_footer(qapp, rows=60)
    vbar = grid.verticalScrollBar()
    vbar.setValue(vbar.maximum())
    qapp.processEvents()
    last = grid.model().rowCount() - 1
    rect = grid.visualRect(grid.model().index(last, 0))
    vp_h = grid.viewport().geometry().height()
    # 最后一行底边在 viewport 之内 → 完全显示在数据区(合计行之上), 没被预留带裁掉。
    assert 0 <= rect.top()
    assert rect.bottom() <= vp_h + 1


def test_freezing_from_last_visible_column_keeps_a_scrollable_pane(qapp):
    """The freeze split must never consume every visible data column.

    With no scrollable column left, the painted frozen strip and Qt's native
    scroll ranges fight each other.  The footer then grows the vertical range
    after Qt has already clamped the current value, leaving the final detail
    row below the viewport.  Selecting the last column therefore freezes up to
    the penultimate visible column and keeps one real pane on the right.
    """

    grid = _make_grid_with_footer(qapp, rows=60, width=620, height=240)
    visible = grid._visible_logical_columns()
    assert len(visible) > 1
    grid.setCurrentIndex(grid.model().index(0, visible[-1]))

    frozen = grid.freeze_at_current()
    qapp.processEvents()

    assert frozen == len(visible) - 1
    assert len(grid._frozen_logical_columns()) < len(visible)

    vbar = grid.verticalScrollBar()
    vbar.setValue(vbar.maximum())
    qapp.processEvents()
    qapp.processEvents()
    last = grid.model().rowCount() - 1
    rect = grid.visualRect(grid.model().index(last, 0))
    vp_h = grid.viewport().geometry().height()
    assert vbar.value() == vbar.maximum()
    assert 0 <= rect.top()
    assert rect.bottom() <= vp_h + 1


def test_footer_aligns_with_viewport_columns(qapp):
    grid = _make_grid_with_footer(qapp)
    fg = grid._footer_view.geometry()
    vp = grid.viewport().geometry()
    # 与数据区左对齐、等宽 → 列对齐且不伸进纵向滚动条。
    assert fg.x() == vp.x()
    assert fg.width() == vp.width()


def test_footer_hidden_clears_viewport_margin(qapp):
    grid = _make_grid_with_footer(qapp)
    assert grid.viewportMargins().bottom() == grid._footer_total_height()
    grid.set_footer_row(None)
    qapp.processEvents()
    assert not grid._footer_view.isVisible()
    # 撤掉合计行后, 底部预留带归零, 数据区收回该空间。
    assert grid.viewportMargins().bottom() == 0


def test_authoritative_footer_switches_to_the_same_column_contract_as_the_grid(qapp):
    """A view switch must not leave the pinned footer on the previous schema."""

    grid = Grid()
    grid.apply_authoritative_rows(
        rows=[],
        mode=ViewMode.COST_SUMMARY,
        footer=GridRow(
            row_id="__totals__",
            record_id=-1,
            level=0,
            cells={
                "summary_project_id": "Total",
                "summary_dynamic_cost": "10.00",
            },
        ),
    )
    cost_code_row = GridRow(
        row_id="cc-row",
        record_id=-1,
        level=0,
        cells={"cc_code": "01-00-0000", "bg_amount": "1,800.00"},
    )
    grid.apply_authoritative_rows(
        rows=[cost_code_row],
        mode=ViewMode.COST_CODE,
        footer=GridRow(
            row_id="__totals__",
            record_id=-1,
            level=0,
            cells={
                "cc_code": "Total",
                "bg_amount": "1,800.00",
                "subject_dynamic_cost": "24,811.28",
            },
        ),
    )

    main_keys = [column.key for column in grid.grid_model().columns()]
    footer_keys = [column.key for column in grid._footer_model.columns()]
    assert footer_keys == main_keys
    for key, expected in {
        "cc_code": "Total",
        "bg_amount": "1,800.00",
        "subject_dynamic_cost": "24,811.28",
    }.items():
        column = main_keys.index(key)
        assert grid._footer_model.data(
            grid._footer_model.index(0, column), Qt.ItemDataRole.DisplayRole
        ) == expected

    grid.set_frozen_count(2)
    grid.resize(620, 240)
    grid.show()
    qapp.processEvents()
    grid.horizontalScrollBar().setValue(grid.horizontalScrollBar().maximum())
    qapp.processEvents()
    for column in grid._frozen_logical_columns():
        main_rect = grid.frozen_cell_rect(grid.model().index(0, column))
        footer_rect = grid._footer_view.frozen_cell_rect(
            grid._footer_model.index(0, column)
        )
        assert main_rect is not None and footer_rect is not None
        assert (footer_rect.left(), footer_rect.width()) == (
            main_rect.left(),
            main_rect.width(),
        )

    grid.close()
    grid.deleteLater()
    qapp.processEvents()


def test_footer_values_follow_canonical_columns_through_freeze_hide_and_scroll(qapp):
    """主表、固定合计行和冻结绘制必须共享同一列 key、宽度、隐藏态与横滚坐标。"""
    grid = Grid()
    row = GridRow(
        row_id="cc-01-00-0000",
        record_id=-1,
        level=0,
        is_group=True,
        cells={
            "cc_code": "01-00-0000",
            "bg_amount": "1,800.00",
            "subject_dynamic_cost": "24,811.28",
        },
    )
    footer = GridRow(
        row_id="__totals__",
        record_id=-1,
        level=0,
        is_group=True,
        cells={
            "cc_code": "合计",
            "bg_amount": "1,800.00",
            "subject_dynamic_cost": "24,811.28",
        },
    )
    grid.apply_state(
        rows=[row],
        footer=footer,
        mode=ViewMode.COST_CODE,
        frozen_count=2,
    )
    grid.apply_column_level(3)
    for column in grid._visible_logical_columns():
        grid.setColumnWidth(column, 150)
    grid.resize(620, 240)
    grid.show()
    qapp.processEvents()
    grid.horizontalScrollBar().setValue(grid.horizontalScrollBar().maximum())
    qapp.processEvents()

    columns = grid.grid_model().columns()
    by_key = {column.key: index for index, column in enumerate(columns)}
    for key, expected in {
        "bg_amount": "1,800.00",
        "subject_dynamic_cost": "24,811.28",
    }.items():
        column = by_key[key]
        assert grid._footer_model.data(
            grid._footer_model.index(0, column), Qt.ItemDataRole.DisplayRole
        ) == expected

    assert grid._footer_view.horizontalScrollBar().value() == grid.horizontalScrollBar().value()
    assert grid._footer_view.horizontalScrollBar().maximum() == grid.horizontalScrollBar().maximum()
    assert grid._footer_view.horizontalScrollBar().pageStep() == grid.horizontalScrollBar().pageStep()
    for column in range(len(columns)):
        assert grid._footer_view.isColumnHidden(column) == grid.isColumnHidden(column)
        assert grid._footer_view.columnWidth(column) == grid.columnWidth(column)
        if grid.isColumnHidden(column) or column in grid._frozen_logical_columns():
            continue
        main_rect = grid.visualRect(grid.model().index(0, column))
        footer_rect = grid._footer_view.visualRect(grid._footer_model.index(0, column))
        assert footer_rect.left() == main_rect.left()

    for column in grid._frozen_logical_columns():
        main_rect = grid.frozen_cell_rect(grid.model().index(0, column))
        footer_rect = grid._footer_view.frozen_cell_rect(grid._footer_model.index(0, column))
        assert main_rect is not None and footer_rect is not None
        assert (footer_rect.left(), footer_rect.width()) == (main_rect.left(), main_rect.width())

    grid.close()
    grid.deleteLater()
    qapp.processEvents()
