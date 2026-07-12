"""正确性裁判自检 —— 证明裁判本身可靠 + 为后续提速修复钉基线。

真实库存在(本地 %APPDATA% 或 repo data/)则在真实库上跑; CI(Linux 无库)自动跳过。
本测试只验证**裁判本身**: ①能算出非空真值快照 ②同一库连算两次分毫相等(确定性, 否则裁判不可信)。
后续每个提速修复(缓存/增量/单格)会新增「快路径快照 == 全量真值快照」的断言, 复用本模块。
"""

from __future__ import annotations

import os

import pytest

from costflow.services.correctness_oracle import (
    load_headless,
    snapshot_equal,
    view_snapshot,
)

pytestmark = pytest.mark.slow


def _real_db_path():
    candidates = []
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        candidates.append(os.path.join(appdata, "CostFlow", "costflow.db"))
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates.append(os.path.join(repo_root, "data", "costflow.db"))
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


_DB = _real_db_path()


@pytest.mark.skipif(_DB is None, reason="无真实库(CI 跳过); 本地放 data/costflow.db 即跑")
def test_oracle_snapshot_nonempty_and_deterministic(monkeypatch):
    """裁判能算出真值, 且同一库连算两次分毫相等(确定性=裁判可信的前提)。"""
    monkeypatch.setenv("COSTFLOW_BUSINESS_API_READ_MODELS", "0")
    ctx = load_headless(_DB)
    assert ctx is not None, "加载真实库失败"
    assert len(ctx.records) > 0, "未加载到任何流程记录"

    snap1 = view_snapshot(ctx)
    snap2 = view_snapshot(ctx)

    # 非空: 至少抽到一批金额单元格(否则裁判没在比对任何东西)
    assert snap1.total_cell_count() > 0, "真值快照为空——裁判抽不到金额单元格"

    # 确定性: 同一上下文连算两次必须逐项相等
    equal, diffs = snapshot_equal(snap1, snap2)
    assert equal, "裁判不确定(同库两次结果不同), 不可信:\n" + "\n".join(diffs[:20])


@pytest.mark.skipif(_DB is None, reason="无真实库(CI 跳过)")
def test_oracle_detects_a_planted_difference():
    """裁判必须能**抓到**差异(否则它形同虚设): 人为改一个数, 断言裁判报不相等。"""
    ctx = load_headless(_DB)
    assert ctx is not None
    snap1 = view_snapshot(ctx)

    # 复制并篡改一个单元格, 裁判必须发现
    import copy

    snap2 = copy.deepcopy(snap1)
    planted = False
    for _view, cells in snap2.cells.items():
        if cells:
            k = next(iter(cells))
            cells[k] = cells[k] + 999.0
            planted = True
            break
    assert planted, "快照为空, 无法植入差异"

    equal, diffs = snapshot_equal(snap1, snap2)
    assert not equal, "裁判没抓到人为植入的差异——形同虚设"
    assert diffs, "应报出至少一条差异"
