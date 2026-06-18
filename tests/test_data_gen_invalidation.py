"""C1 防滞后: 数据改动后 data_gen 提升 → 按 gen 缓存的派生输入(预算/合同/手改单元格)必须重读。

owner 铁律: 正确(永远显示最新)> 快。编辑/同步/导入/重载字典后, 切视角绝不能用旧缓存显示旧数。
本测试锁住「数据改动 → data_gen +1 → refresh_input 缓存失效重读 → cost_summary 缓存清空」这条链。
"""

from __future__ import annotations


def test_bump_data_gen_forces_refresh_input_reload(main_window):
    """bump 后 _v2_cached_refresh_input 必须重新跑 loader(不返回旧 gen 的陈旧值)。"""
    w = main_window
    calls = []

    def loader():
        calls.append(1)
        return len(calls)

    # 首次计算并缓存; 第二次命中缓存(不重算)。
    assert w._v2_cached_refresh_input("k", loader) == 1
    assert w._v2_cached_refresh_input("k", loader) == 1
    assert len(calls) == 1

    # 数据改动 → bump data_gen → 缓存失效。
    gen0 = int(getattr(w, "_v2_db_generation", 0))
    w._v2_cost_summary_cache = {"key": (), "rows": [object()]}
    w._v2_contracts_by_row_cache = {"r1": {}}
    w._v2_bump_data_gen()

    assert int(w._v2_db_generation) == gen0 + 1
    # refresh_input 重读(返回新值 2, 不是旧的 1)。
    assert w._v2_cached_refresh_input("k", loader) == 2
    assert len(calls) == 2
    # 派生缓存全清。
    assert w._v2_cost_summary_cache is None
    assert w._v2_contracts_by_row_cache is None


def test_load_workbook_bumps_data_gen(loaded_window):
    """载入数据(含云端同步真有变更后的重载)走 _on_v2_loaded → 必须 bump data_gen,
    否则载入/同步后按 gen 缓存的预算/合同仍是旧值 → 切视角显示旧数(违反「同步绝不滞后」)。"""
    assert int(getattr(loaded_window, "_v2_db_generation", 0)) >= 1
