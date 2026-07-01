"""F2改(#18, owner 2026-06-18): 底部「当前展示」状态栏加 预算/已发生/待发生/动态 4 个范围汇总数。"""

from __future__ import annotations


def test_cost_totals_note_format(main_window, monkeypatch):
    win = main_window
    monkeypatch.setattr(
        type(win),
        "_v2_scope_cost_totals",
        lambda self: (284606.0, 174052.0, 110554.0, 284606.0),
        raising=False,
    )
    note = win._v2_cost_totals_note()
    assert "预算 284,606.00" in note
    assert "已发生 174,052.00" in note
    assert "待发生 110,554.00" in note
    assert "动态 284,606.00" in note


def test_cost_totals_note_empty_when_none(main_window, monkeypatch):
    win = main_window
    monkeypatch.setattr(type(win), "_v2_scope_cost_totals", lambda self: None, raising=False)
    assert win._v2_cost_totals_note() == ""


def test_scope_cost_totals_sums_project_pending_cost(main_window, monkeypatch):
    # 2026-06-26 口径: 状态栏待发生直接汇总成本汇总行的 summary_pending_cost,
    # 与科目视角/成本汇总已算好的 Σ二级待发生保持一致。
    import costflow.services.project_views as pv

    class _Row:
        def __init__(self, pid, b, i, p):
            self.row_key = pid
            self.values = {
                "summary_budget_amount": b,
                "summary_incurred_cost": i,
                "summary_pending_cost": p,
            }

    class _View:
        rows = [_Row("P1", 100.0, 30.0, 70.0), _Row("P2", 50.0, 80.0, 0.0)]

    monkeypatch.setattr(pv.CostSummaryPresenter, "build_view", lambda self, **k: _View())
    win = main_window
    win._nav_scope = None  # 全局 = 全部项目
    b, i, u, d = win._v2_scope_cost_totals()
    assert (b, i) == (150.0, 110.0)
    assert u == 70.0
    assert d == 180.0  # 已发生 + 待发生
