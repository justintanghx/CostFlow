"""动态成本大改造 M9 / D10 (需求9): 底部合计行不遮挡数据与横向滚动条。

合计行(footer)必须放进 setViewportMargins 在数据区底部预留的专属空白带里:
顶边紧贴 viewport 底(不盖最后一行数据),底边不越过横向滚动条顶(不盖滚动条),
左/宽与 viewport 对齐(不伸进纵向滚动条)。回归 owner 报障的“合计行挡住数据”。
"""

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
