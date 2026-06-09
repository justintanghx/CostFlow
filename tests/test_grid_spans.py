"""动态成本大改造 M6a: grid ``_apply_spans`` 的 ``span_overrides`` 子组合并扩展(D9)。

Cost Code/动态列经 ``shared_columns`` 跨整块合并; 合同名列经 ``span_overrides`` 按合同各自
合并; 无两者的列(如预算明细)逐行不合并。``span_overrides`` 默认空 → 完全向后兼容。
"""

from costflow.views.grid import Grid, GridRow
from costflow.views.grid_columns import ViewMode


def _block_row(rid, sub, name):
    r = GridRow(row_id=rid, record_id=-1, level=0, merge_group="blk")
    r.shared_columns = {"cc_code"}
    r.cells["cc_code"] = "04-42-0010"
    r.span_overrides = {"subject_contract_names": sub}
    r.cells["subject_contract_names"] = name
    return r


def test_span_overrides_sub_split(qapp):
    grid = Grid()
    grid.set_view_mode(ViewMode.COST_CODE)
    cols = {c.key: i for i, c in enumerate(grid._model.columns())}
    rows = [
        _block_row("r1", "ctA", "甲合同"),
        _block_row("r2", "ctA", "甲合同"),
        _block_row("r3", "ctB", "乙合同"),
        _block_row("r4", "ctB", "乙合同"),
    ]
    grid.set_rows(rows)
    grid._apply_spans()
    # Cost Code 列(shared_columns) 跨整块 4 行
    assert grid.rowSpan(0, cols["cc_code"]) == 4
    # 合同名列(span_overrides) 按合同: 甲合同 跨 r1-r2, 乙合同 跨 r3-r4
    assert grid.rowSpan(0, cols["subject_contract_names"]) == 2
    assert grid.rowSpan(2, cols["subject_contract_names"]) == 2


def test_no_span_overrides_is_backward_compatible(qapp):
    grid = Grid()
    grid.set_view_mode(ViewMode.COST_CODE)
    cols = {c.key: i for i, c in enumerate(grid._model.columns())}
    rows = []
    for k in range(3):
        r = GridRow(row_id=f"r{k}", record_id=-1, level=0, merge_group="blk")
        r.shared_columns = {"cc_code"}
        r.cells["cc_code"] = "X"
        rows.append(r)
    grid.set_rows(rows)
    grid._apply_spans()
    assert grid.rowSpan(0, cols["cc_code"]) == 3  # 整块合并(原行为不变)
    # 未声明 span_overrides 的列不被子合并
    assert grid.rowSpan(0, cols["subject_contract_names"]) == 1
