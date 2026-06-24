"""修 #8 (卡顿·死代码清理·2026-06-24): build_rows 里死代码/重复计算去除的裁判测试。

owner 反问"重算慢是不是因为死代码作祟" → 3 路 agent 找到 37 项浪费。本测试守卫 4 个已实施的
clean 子项 (8.5/8.6/8.7/8.9), 每个都证明:
  (a) 默认 flag ON 跳过浪费 (perf 改善)
  (b) 输出与 flag OFF (老路径) 完全等价 (正确性)

flag: COSTFLOW_DEAD_CODE_CLEANUP (默认 1)。

注: 8.1/8.3 (合同匹配缓存) 归入 修#1; 8.2 (budget DAO 批量) 归入 修#9;
8.4 (rollup 重复扫) / 8.8 (TLS map 缓存) 因触财务/staleness 风险, 待 Wave 7 oracle 验证后再启。
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import ProjectIndex
from costflow.schema import Record
from costflow.split_engine import SplitEngine
from costflow.views.grid_columns import ViewMode


def _make_records_and_engine(n_records=20, code="01-00-0000"):
    """造 n_records 条简单流程 + auto_split, 返回 (records, engine)。"""
    records = []
    for i in range(n_records):
        rec = Record(
            record_id=i,
            excel_row=i + 1,
            raw={"sw_project_addr": f"Project {i % 3}", "sw_cost_code": code, "amount": "100"},
            effective={
                "sw_project_addr": f"Project {i % 3}",
                "sw_cost_code": code,
                "amount": "100",
            },
        )
        records.append(rec)
    entries = [CostCodeEntry(code=code, description=code)]
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex(entries))
    for rec in records:
        engine.auto_split(rec)
    return records, engine, CostCodeIndex(entries)


def _build(records, engine, cost_codes, view_mode):
    from costflow.views.presenter import build_rows

    return build_rows(records, engine, cost_codes, view_mode=view_mode)


def test_dead_code_output_equals_old_path_all_views(monkeypatch):
    """8.6/8.7/8.9: flag ON (默认) vs flag OFF, 每个视角 build_rows 输出完全等价。"""
    records, engine, cost_codes = _make_records_and_engine()

    views = [
        ViewMode.FLOW,
        ViewMode.COST_CODE,
        ViewMode.SUPPLIER,
        ViewMode.FEE_CATEGORY,
        ViewMode.METRICS,
        ViewMode.COST_SUMMARY,
        ViewMode.CONTRACT,
    ]
    import importlib

    import costflow.views.presenter as pmod

    for vm in views:
        # 老路径 (flag OFF)
        monkeypatch.setenv("COSTFLOW_DEAD_CODE_CLEANUP", "0")
        importlib.reload(pmod)
        # rebuild engine each time (auto_split writeback may differ between flag states)
        records, engine, cost_codes = _make_records_and_engine()
        old_rows = pmod.build_rows(records, engine, cost_codes, view_mode=vm)
        old_cells = [(r.row_id, dict(r.cells)) for r in old_rows]

        # 新路径 (flag ON)
        monkeypatch.setenv("COSTFLOW_DEAD_CODE_CLEANUP", "1")
        importlib.reload(pmod)
        records, engine, cost_codes = _make_records_and_engine()
        new_rows = pmod.build_rows(records, engine, cost_codes, view_mode=vm)
        new_cells = [(r.row_id, dict(r.cells)) for r in new_rows]

        assert len(old_cells) == len(new_cells), f"{vm}: row count differs"
        assert old_cells == new_cells, f"{vm}: cell content differs between flag ON/OFF"

    # restore default
    monkeypatch.delenv("COSTFLOW_DEAD_CODE_CLEANUP", raising=False)
    importlib.reload(pmod)


def test_8_6_l1_map_only_built_in_flow_contract(monkeypatch):
    """8.6: _set_l1_recognized_map 在 FLOW/CONTRACT 视角才调用, 其他 6 视角跳过。"""
    import importlib

    import costflow.views.presenter as pmod

    monkeypatch.setenv("COSTFLOW_DEAD_CODE_CLEANUP", "1")
    importlib.reload(pmod)

    non_l1_views = [
        ViewMode.COST_CODE,
        ViewMode.SUPPLIER,
        ViewMode.FEE_CATEGORY,
        ViewMode.METRICS,
        ViewMode.COST_SUMMARY,
        ViewMode.WORKER_ROSTER,
    ]
    for vm in non_l1_views:
        records, engine, cost_codes = _make_records_and_engine()
        with patch.object(pmod, "_set_l1_recognized_map") as spy:
            pmod.build_rows(records, engine, cost_codes, view_mode=vm)
            assert spy.call_count == 0, f"{vm}: _set_l1_recognized_map 不该被调用 (死代码)"

    for vm in [ViewMode.FLOW, ViewMode.CONTRACT]:
        records, engine, cost_codes = _make_records_and_engine()
        with patch.object(pmod, "_set_l1_recognized_map") as spy:
            pmod.build_rows(records, engine, cost_codes, view_mode=vm)
            assert spy.call_count == 1, f"{vm}: _set_l1_recognized_map 应被调用 1 次"

    monkeypatch.delenv("COSTFLOW_DEAD_CODE_CLEANUP", raising=False)
    importlib.reload(pmod)


def test_8_9_auto_split_not_recomputed_for_zero_split_record(monkeypatch):
    """8.9: 已 split 的 record 再 build_rows 不应触发 auto_split (or-bug 修复)。"""
    import importlib

    import costflow.views.presenter as pmod

    monkeypatch.setenv("COSTFLOW_DEAD_CODE_CLEANUP", "1")
    importlib.reload(pmod)

    records, engine, cost_codes = _make_records_and_engine()
    # 第一次 build 已经 hydrate 了 rows_by_record
    pmod.build_rows(records, engine, cost_codes, view_mode=ViewMode.FLOW)

    # 第二次 build: auto_split 不应再被调用 (rows_by_record 已有, get 返回非 None)
    with patch.object(engine, "auto_split", wraps=engine.auto_split) as spy:
        pmod.build_rows(records, engine, cost_codes, view_mode=ViewMode.FLOW)
        assert spy.call_count == 0, "已 split 的 record 不该重新 auto_split"

    monkeypatch.delenv("COSTFLOW_DEAD_CODE_CLEANUP", raising=False)
    importlib.reload(pmod)


def test_8_5_contract_dict_shares_lines_reference(monkeypatch):
    """8.5: _contract_dict 的 splits 应共享 c.lines 引用 (不拷贝), flag OFF 时拷贝。"""
    import importlib

    import costflow.services.contract_matching as cm

    # flag ON: 共享引用
    monkeypatch.setenv("COSTFLOW_DEAD_CODE_CLEANUP", "1")
    importlib.reload(cm)
    c = cm.LedgerContract(
        contract_id="c1",
        name="Contract 1",
        project="P",
        vendor="V",
        amount=100.0,
        lines=[("01-00-0000", 60.0), ("02-00-0000", 40.0)],
    )
    d = cm._contract_dict(c, code="01-00-0000")
    assert d["splits"] is c.lines, "flag ON 应共享 c.lines 引用 (不拷贝)"

    # flag OFF: 拷贝 (老行为)
    monkeypatch.setenv("COSTFLOW_DEAD_CODE_CLEANUP", "0")
    importlib.reload(cm)
    c2 = cm.LedgerContract(
        contract_id="c1",
        name="Contract 1",
        project="P",
        vendor="V",
        amount=100.0,
        lines=[("01-00-0000", 60.0)],
    )
    d2 = cm._contract_dict(c2, code="01-00-0000")
    assert d2["splits"] is not c2.lines, "flag OFF 应拷贝 (老行为)"
    assert d2["splits"] == c2.lines, "拷贝内容应相等"

    monkeypatch.delenv("COSTFLOW_DEAD_CODE_CLEANUP", raising=False)
    importlib.reload(cm)
