"""修 #12 (UX·2026-06-24): 拆分金额合计超过被拆分金额时只警告不阻断。

owner 报障: "上级完整行"弹窗里改"识别拆分金额"列, 软件硬校验"明细行求和不能大于合计行" →
挡住用户输入中间值。owner 要求改成 warn-only。flag COSTFLOW_ENFORCE_SPLIT_AMOUNT_LIMIT=1
退回原硬阻断行为。
"""

from __future__ import annotations

import pytest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import ProjectIndex
from costflow.schema import Record
from costflow.split_engine import SplitEngine


def make_record(record_id=1, **values):
    raw = {key: str(value) for key, value in values.items()}
    return Record(record_id=record_id, excel_row=record_id + 1, raw=dict(raw), effective=dict(raw))


def make_engine_with_two_leaves(code="01-00-0000", total=100.0, first_amount=50.0):
    """Build engine with a record having flow level=1 + 2 leaf split rows.

    L1 parent split_amount = total, L3 leaves: first=first_amount, second=total-first_amount.
    Returns (engine, leaf1, leaf2).
    """
    record = make_record(
        sw_project_addr="A | B",
        sw_cost_code=code,
        amount=str(total),
        flow_split_amount=f"{first_amount}|{total - first_amount}",
    )
    entries = [CostCodeEntry(code=code, description=code)]
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex(entries))
    rows = engine.auto_split(record)
    # rows: [L1, L3-A, L3-B]
    assert rows[0].level == 1
    leaves = [r for r in rows if r.level == 3]
    assert len(leaves) == 2
    # ensure rows are registered
    for r in rows:
        engine.all_rows[r.row_id] = r
    engine.rows_by_record[record.record_id] = rows
    return engine, leaves[0], leaves[1]


def test_over_limit_does_not_block(monkeypatch):
    """默认行为 (flag off): 改一个 leaf 的 split_amount 超过 limit 应写入成功 (warn 但不阻断)。"""
    monkeypatch.delenv("COSTFLOW_ENFORCE_SPLIT_AMOUNT_LIMIT", raising=False)
    engine, leaf1, leaf2 = make_engine_with_two_leaves(total=100.0, first_amount=50.0)
    # leaf1=50, leaf2=50, limit=100。改 leaf1 → 80 (sibling 50 + 80 = 130 > 100 + 0.01)
    out = engine.on_cell_changed(leaf1.row_id, "split_amount", "50", "80")
    # 应该有 warn 消息但**leaf1.split_amount 已经被写成 80**
    warn_msgs = [p for p in out if p.op == "warn"]
    assert any("提示" in (p.message or "") for p in warn_msgs), "应有警告"
    assert [p.message_key for p in warn_msgs] == ["ui.edit.split.amount_over_limit"]
    assert warn_msgs[0].message_params == {"total": "130.00", "limit": "100.00"}
    assert leaf1.split_amount == pytest.approx(80.0), (
        f"split_amount 应写入 80, 实际 {leaf1.split_amount}"
    )


def test_under_limit_no_warn(monkeypatch):
    """正常范围内改 (不超 limit): 无 warn, 正常写入。"""
    monkeypatch.delenv("COSTFLOW_ENFORCE_SPLIT_AMOUNT_LIMIT", raising=False)
    engine, leaf1, leaf2 = make_engine_with_two_leaves(total=100.0, first_amount=50.0)
    # leaf1: 50→30 (sibling 50 + 30 = 80 ≤ 100, OK)
    out = engine.on_cell_changed(leaf1.row_id, "split_amount", "50", "30")
    assert not any(
        "提示" in (p.message or "") or "不能大于" in (p.message or "")
        for p in out
        if p.op == "warn"
    )
    assert leaf1.split_amount == pytest.approx(30.0)


def test_flag_on_restores_old_block(monkeypatch):
    """flag=1 时退回原硬阻断行为: 超 limit 的输入应被拒绝 (split_amount 不变)。"""
    monkeypatch.setenv("COSTFLOW_ENFORCE_SPLIT_AMOUNT_LIMIT", "1")
    engine, leaf1, leaf2 = make_engine_with_two_leaves(total=100.0, first_amount=50.0)
    original = leaf1.split_amount  # 50.0
    out = engine.on_cell_changed(leaf1.row_id, "split_amount", "50", "80")
    # 老行为: warn + 不写入
    warn_msgs = [p for p in out if p.op == "warn"]
    assert any("不能大于" in (p.message or "") or "已超过" in (p.message or "") for p in warn_msgs)
    assert [p.message_key for p in warn_msgs] == ["ui.edit.split.amount_over_limit"]
    assert leaf1.split_amount == pytest.approx(original), (
        f"flag=1 应阻断, split_amount 不变 (still {original}), 实际 {leaf1.split_amount}"
    )
