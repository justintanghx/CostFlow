"""第三轮(2026-06-21)确认并修的合计行去重/口径 bug 守卫:
- B1: 指标视角合计行「动态成本」(::dynamic 列卷出父级层级小计)只加叶子, 跳父级 → 不再 2~3 倍虚高;
      预算列(::budget, own 不卷)照常全加。
- B2: 工人名单合计行「已申请支付金额」按识别名/匹配键去重 → 两个工人名归一同一标准供应商不再双计。
"""

from costflow.views.grid import GridRow
from costflow.views.grid_columns import GridColumn, ViewMode
from costflow.views.presenter import build_footer_row


def _amt_col(key):
    return GridColumn(key, key, "g", is_amount=True, align="right", no_footer_sum=False)


def _num(s):
    return float(str(s or "0").replace(",", "").strip() or 0.0)


def test_b1_metrics_footer_dynamic_sums_only_leaves_budget_sums_all():
    cols = [GridColumn("mx_code", "Code", "g"), _amt_col("P1::budget"), _amt_col("P1::dynamic")]

    def _r(code, lvl, dyn, bud):
        return GridRow(
            row_id=f"mx-build-{code}",
            record_id=-1,
            level=0,
            cells={"P1::dynamic": dyn, "P1::budget": bud},
            raw_cells={"cost_code": code},
            cost_code_level=lvl,
        )

    rows = [
        _r("06-00-0000", 1, "60000", "0"),  # 父级(L1, hierarchy_rollup 卷出, dynamic 非0)
        _r("06-11-0000", 2, "60000", "0"),  # 父级(L2, 卷出)
        _r("06-11-0010", 3, "40000", "25000"),  # 叶子
        _r("06-11-0020", 3, "20000", "15000"),  # 叶子
    ]
    footer = build_footer_row(rows, cols, ViewMode.METRICS)
    assert footer is not None
    # dynamic = 仅叶子 40000+20000 = 60000(不是 父级+叶子 = 180000 的 3 倍虚高)。
    assert _num(footer.cells["P1::dynamic"]) == 60000.0
    # budget = own 全加(父级 own=0)25000+15000 = 40000。
    assert _num(footer.cells["P1::budget"]) == 40000.0


def test_b1_metrics_footer_no_hierarchy_unchanged():
    # 无层级(全是互不为祖先的叶子)→ 全加, 行为不变(防误伤)。
    cols = [GridColumn("mx_code", "Code", "g"), _amt_col("P1::dynamic")]

    def _r(code, dyn):
        return GridRow(
            row_id=f"mx-build-{code}",
            record_id=-1,
            level=0,
            cells={"P1::dynamic": dyn},
            raw_cells={"cost_code": code},
            cost_code_level=3,
        )

    rows = [_r("06-11-0010", "40000"), _r("07-21-0030", "20000")]  # 不同 division, 无父子
    footer = build_footer_row(rows, cols, ViewMode.METRICS)
    assert _num(footer.cells["P1::dynamic"]) == 60000.0


def test_b2_worker_footer_applied_deduped_by_match_key():
    cols = [GridColumn("wk_name", "Name", "g"), _amt_col("wk_applied_amount")]

    def _wr(rid, mk):
        return GridRow(
            row_id=rid,
            record_id=-1,
            level=0,
            cells={"wk_applied_amount": "1,000.00"},
            raw_cells={"_wk_match_key": mk},
        )

    # 两个不同工人行归一到同一标准供应商(同 match_key)→ 合计只计一次。
    rows = [_wr("worker-1", "quy nguyen"), _wr("worker-2", "quy nguyen")]
    footer = build_footer_row(rows, cols, ViewMode.WORKER_ROSTER)
    assert _num(footer.cells["wk_applied_amount"]) == 1000.0, "同标准供应商应只计一次(B2)"

    # 不同 match_key → 各计(防过度去重)。
    rows2 = [_wr("worker-1", "quy nguyen"), _wr("worker-3", "hugo gomez")]
    footer2 = build_footer_row(rows2, cols, ViewMode.WORKER_ROSTER)
    assert _num(footer2.cells["wk_applied_amount"]) == 2000.0
