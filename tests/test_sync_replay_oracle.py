"""修 #4 (卡顿·窄化重拆安全·2026-06-24): 窄化重拆 == 全量重拆 的裁判测试。

窄化重拆只对「变化来源」的记录重新 auto_split, 其余记录保留缓存行不动。安全的根 = ``auto_split``
**逐记录上下文无关**(只看记录自身 + 全局 项目/科目, 不看别的记录的拆分状态), 故「子集重拆」与
「全量重拆」对同一记录拆出来的行逐字节相同。

- ``test_subset_resplit_equals_full_*``: 合成多条不同形态记录, 断言任意子集重拆 == 全量重拆(逐 row)。
  无需真实库, CI 必跑。
- ``test_real_db_sync_replay``: 显式设置 COSTFLOW_RUN_REAL_DB_ORACLE=1 时跑
  scripts/diag_sync_replay.run() 断言退出码 0(行级证明); 默认 skip, 避免本机测试套件自动扫描真实用户库。
"""

from __future__ import annotations

import os

import pytest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import ProjectIndex
from costflow.schema import Record
from costflow.split_engine import SplitEngine

pytestmark = pytest.mark.slow


def _rec(record_id, **values):
    raw = {k: str(v) for k, v in values.items()}
    return Record(record_id=record_id, excel_row=record_id + 1, raw=dict(raw), effective=dict(raw))


def _entries():
    return CostCodeIndex(
        [
            CostCodeEntry(code="01-00-0000", description="A"),
            CostCodeEntry(code="02-00-0000", description="B"),
            CostCodeEntry(code="03-00-0000", description="C"),
        ]
    )


def _make_records():
    """多种形态: 单项目单码 / 多项目 / 多码带金额 / 空金额。"""
    return [
        _rec(1, sw_project_addr="P1", sw_cost_code="01-00-0000", amount="100"),
        _rec(
            2,
            sw_project_addr="P1 | P2",
            sw_cost_code="01-00-0000",
            amount="200",
            flow_split_amount="120|80",
        ),
        _rec(
            3,
            sw_project_addr="P3",
            sw_cost_code="01-00-0000 | 02-00-0000",
            amount="300",
            flow_split_amount="100|200",
        ),
        _rec(4, sw_project_addr="P2", sw_cost_code="03-00-0000", amount=""),
        _rec(
            5,
            sw_project_addr="P1 | P2 | P3",
            sw_cost_code="02-00-0000",
            amount="600",
            flow_split_amount="100|200|300",
        ),
    ]


def _split_map(records):
    """新引擎逐条 auto_split → {record_id: [(row_id, code, amount), ...]}。"""
    engine = SplitEngine(ProjectIndex([]), _entries())
    out = {}
    for rec in records:
        rows = engine.auto_split(rec)
        out[rec.record_id] = [
            (
                str(r.row_id),
                str(getattr(r, "recognized_cost_code", "") or getattr(r, "cost_code", "") or ""),
                round(float(getattr(r, "split_amount", 0.0) or 0.0), 4),
            )
            for r in rows
        ]
    return out


def test_subset_resplit_equals_full_each_record():
    """每个单记录子集重拆, 与全量重拆里同一记录的行逐项相同(上下文无关)。"""
    records = _make_records()
    full = _split_map(records)
    for rec in records:
        sub = _split_map([rec])
        assert sub[rec.record_id] == full[rec.record_id], f"记录 {rec.record_id} 子集重拆 != 全量"


def test_subset_resplit_equals_full_various_subsets():
    """各种子集(每2取1 / 后半 / 乱序)重拆 == 全量重拆。"""
    records = _make_records()
    full = _split_map(records)
    subsets = [
        records[::2],
        records[len(records) // 2 :],
        list(reversed(records)),
        records[1:4],
    ]
    for subset in subsets:
        sub = _split_map(subset)
        for rec in subset:
            assert sub[rec.record_id] == full[rec.record_id], (
                f"子集重拆记录 {rec.record_id} != 全量重拆"
            )


def test_resplit_is_deterministic():
    """同一组记录两次全量重拆结果完全相同(无非确定性)。"""
    records = _make_records()
    assert _split_map(records) == _split_map(records)


def test_real_db_sync_replay():
    """显式启用时: 行级证明窄化重拆 == 全量重拆(diag_sync_replay.run() 退出码 0)。"""
    import importlib.util

    if os.environ.get("COSTFLOW_RUN_REAL_DB_ORACLE") != "1":
        pytest.skip("set COSTFLOW_RUN_REAL_DB_ORACLE=1 to run the real DB sync replay oracle")

    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        "diag_sync_replay", os.path.join(here, "scripts", "diag_sync_replay.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if mod.resolve_db_path() is None:
        pytest.skip("无真实库(CI 正常); 真机上 owner 跑 python scripts/diag_sync_replay.py")
    rc = mod.run()
    assert rc == 0, "真实库行级证明: 窄化重拆应 == 全量重拆"
