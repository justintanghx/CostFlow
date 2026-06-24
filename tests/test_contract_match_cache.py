"""修 #1 (卡顿·合同匹配缓存·2026-06-24): _v2_compute_contract_match 7段指纹缓存裁判。

owner line 2716 自己写过 TODO「如需更快再加按输入指纹的缓存」, 5-6 次都没做。每次刷新现算
match_contracts (owner 真库 25 秒/次)。本测试证明:
  (a) 缓存命中返回与未缓存逐字段相等的 ContractMatchResult
  (b) 7 个输入维度任一变, 缓存必失效 (含对抗审查 3 漏洞回归)

flag COSTFLOW_CONTRACT_MATCH_CACHE (默认 1)。
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest


def _has_contract_match(window):
    return hasattr(window, "_v2_compute_contract_match") and hasattr(
        window, "_costflow_split_engine"
    )


def test_cache_returns_identical_to_uncached(loaded_window, monkeypatch):
    """缓存 ON vs OFF, 同输入下 _v2_compute_contract_match 返回逐字段相等。"""
    window = loaded_window
    if not _has_contract_match(window):
        pytest.skip("window lacks contract match")
    engine = window._costflow_split_engine

    # 未缓存 (flag OFF)
    monkeypatch.setenv("COSTFLOW_CONTRACT_MATCH_CACHE", "0")
    window._v2_contract_match_cache = None
    r_off = window._v2_compute_contract_match(engine)

    # 缓存 ON, 第一次 (miss → 算) + 第二次 (hit → 缓存)
    monkeypatch.setenv("COSTFLOW_CONTRACT_MATCH_CACHE", "1")
    window._v2_contract_match_cache = None
    r_on1 = window._v2_compute_contract_match(engine)
    r_on2 = window._v2_compute_contract_match(engine)

    # 三者应逐字段相等 (ContractMatchResult 是 dataclass, == 比所有字段)
    assert r_off == r_on1, "缓存 miss 算的应与未缓存相等"
    assert r_on1 == r_on2, "缓存 hit 应与 miss 相等"


def test_cache_hit_skips_recompute(loaded_window, monkeypatch):
    """缓存命中时不应再调 match_contracts (省 25s)。"""
    window = loaded_window
    if not _has_contract_match(window):
        pytest.skip("window lacks contract match")
    engine = window._costflow_split_engine
    monkeypatch.setenv("COSTFLOW_CONTRACT_MATCH_CACHE", "1")
    window._v2_contract_match_cache = None

    # 第一次: miss
    window._v2_compute_contract_match(engine)

    # 第二次: 同输入, 应命中缓存, match_contracts 不再被调
    import costflow.services.contract_matching as cm

    with patch.object(cm, "match_contracts", wraps=cm.match_contracts) as spy:
        window._v2_compute_contract_match(engine)
        assert spy.call_count == 0, "缓存命中不应再调 match_contracts"


def test_cache_invalidates_on_db_generation_bump(loaded_window, monkeypatch):
    """★对抗审查漏洞#1/#2: _v2_db_generation 变 (别名/单格识别码编辑路径都 bump) → 缓存失效。"""
    window = loaded_window
    if not _has_contract_match(window):
        pytest.skip("window lacks contract match")
    engine = window._costflow_split_engine
    monkeypatch.setenv("COSTFLOW_CONTRACT_MATCH_CACHE", "1")
    window._v2_contract_match_cache = None

    window._v2_compute_contract_match(engine)  # 建缓存
    import costflow.services.contract_matching as cm

    # bump db_generation (模拟 _v2_bump_data_gen)
    window._v2_db_generation = int(getattr(window, "_v2_db_generation", 0)) + 1

    with patch.object(cm, "match_contracts", wraps=cm.match_contracts) as spy:
        window._v2_compute_contract_match(engine)
        assert spy.call_count == 1, "db_generation 变后缓存应失效, 重算"


def test_cache_invalidates_on_alias_version_bump(loaded_window, monkeypatch):
    """★对抗审查漏洞#1: 项目别名变 (_v2_project_alias_version) → 缓存失效。"""
    window = loaded_window
    if not _has_contract_match(window):
        pytest.skip("window lacks contract match")
    engine = window._costflow_split_engine
    monkeypatch.setenv("COSTFLOW_CONTRACT_MATCH_CACHE", "1")
    window._v2_contract_match_cache = None

    window._v2_compute_contract_match(engine)
    import costflow.services.contract_matching as cm

    window._v2_project_alias_version = int(getattr(window, "_v2_project_alias_version", 0)) + 1

    with patch.object(cm, "match_contracts", wraps=cm.match_contracts) as spy:
        window._v2_compute_contract_match(engine)
        assert spy.call_count == 1, "alias_version 变后缓存应失效"


def test_fingerprint_includes_all_7_segments(loaded_window):
    """指纹应有 7 段 (ledger/dict/master/override/db_gen/alias/grid_content)。"""
    window = loaded_window
    if not _has_contract_match(window):
        pytest.skip("window lacks contract match")
    fp = window._v2_contract_match_fingerprint(window._costflow_split_engine)
    assert isinstance(fp, tuple) and len(fp) == 7, f"指纹应 7 段, 实际 {len(fp)}"
    # 第 4 段 (override) 应含 SUM(revision) — 格式 n:mx:sr (对抗审查漏洞#3)
    override_seg = fp[3]
    assert override_seg.count(":") == 2, (
        f"override 指纹应 n:mx:sr 三段 (含 SUM(revision)), 实际 {override_seg!r}"
    )


def test_flag_off_always_recomputes(loaded_window, monkeypatch):
    """flag=0 时每次都现算 (不建/不读缓存)。"""
    window = loaded_window
    if not _has_contract_match(window):
        pytest.skip("window lacks contract match")
    engine = window._costflow_split_engine
    monkeypatch.setenv("COSTFLOW_CONTRACT_MATCH_CACHE", "0")
    window._v2_contract_match_cache = None
    import costflow.services.contract_matching as cm

    with patch.object(cm, "match_contracts", wraps=cm.match_contracts) as spy:
        window._v2_compute_contract_match(engine)
        window._v2_compute_contract_match(engine)
        assert spy.call_count == 2, "flag OFF 应每次现算"
