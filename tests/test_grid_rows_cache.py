"""C1 切视角秒回: 每视角 base-rows 缓存。

铁律(owner 正确>快): 命中缓存只在「数据/范围/视角态确实全没变」时发生; 任何数据改动后必重建显示最新,
绝不命中陈旧。本测试锁住: ①数据没变切回该视角 → 命中、不重跑 build_rows; ②bump data_gen 后 → 必重建;
③不同视角各自缓存来回切都命中; ④内容指纹双保险(库变了指纹必变)。
"""

from __future__ import annotations


def _spy_build_rows(monkeypatch):
    from costflow.views import presenter

    calls = []
    orig = presenter.build_rows

    def spy(*a, **k):
        calls.append(1)
        return orig(*a, **k)

    # grid_controller 里是 `from costflow.views.presenter import build_rows`(调用时现取), 故 patch 模块属性即可。
    monkeypatch.setattr(presenter, "build_rows", spy)
    return calls


def test_grid_cache_hit_when_unchanged_then_rebuild_after_change(loaded_window, monkeypatch):
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    window._v2_grid_rows_cache = {}  # 清掉载入时的缓存, 从干净态测
    calls = _spy_build_rows(monkeypatch)
    window._v2_view_mode = ViewMode.FLOW

    window._v2_refresh_grid()  # 首次: build_rows
    n1 = len(calls)
    assert n1 >= 1

    window._v2_refresh_grid()  # 数据没变 → 命中缓存, 不再 build_rows(切视角秒回)
    assert len(calls) == n1, "切到未变视角应命中缓存, 不应重跑 build_rows"

    # 数据改动(bump data_gen)→ 必重建显示最新(绝不滞后)
    window._v2_bump_data_gen()
    window._v2_refresh_grid()
    assert len(calls) == n1 + 1, "数据改动后必须重建, 不能用陈旧缓存"


def test_grid_cache_per_view_independent(loaded_window, monkeypatch):
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    window._v2_grid_rows_cache = {}
    calls = _spy_build_rows(monkeypatch)

    window._v2_view_mode = ViewMode.FLOW
    window._v2_refresh_grid()
    window._v2_view_mode = ViewMode.COST_CODE
    window._v2_refresh_grid()
    n = len(calls)
    assert n >= 2  # 两个视角各建一次

    # 数据没变, 两视角间来回切 → 都命中各自缓存
    window._v2_view_mode = ViewMode.FLOW
    window._v2_refresh_grid()
    window._v2_view_mode = ViewMode.COST_CODE
    window._v2_refresh_grid()
    assert len(calls) == n, "两视角各自缓存, 数据没变来回切都应命中"


def _spy_build_footer(monkeypatch):
    from costflow.views import presenter

    calls = []
    orig = presenter.build_footer_row

    def spy(*a, **k):
        calls.append(1)
        return orig(*a, **k)

    monkeypatch.setattr(presenter, "build_footer_row", spy)
    return calls


def test_footer_rebuilt_from_cached_rows_on_every_apply(loaded_window, monkeypatch):
    """Rows stay cached, but footer totals are rebuilt from the current filtered rows every apply.

    This keeps switching views fast without allowing stale finance totals in the pinned footer.
    """
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    window._v2_grid_rows_cache = {}
    footer_calls = _spy_build_footer(monkeypatch)
    window._v2_view_mode = ViewMode.FLOW

    window._v2_refresh_grid()  # 首次: footer 求和
    n1 = len(footer_calls)
    assert n1 >= 1
    entry = window._v2_grid_rows_cache.get("flow")
    assert entry is not None and "rows" in entry, "base rows should still be cached"
    assert "footer" not in entry, "footer totals must be rebuilt from current visible rows"

    window._v2_refresh_grid()  # 数据没变 → 复用 rows, 但 footer 仍现场重算
    assert len(footer_calls) == n1 + 1, "cache hit should still rebuild the visible footer"

    window._v2_bump_data_gen()  # 数据改动 → footer 必重算显示最新
    window._v2_refresh_grid()
    assert len(footer_calls) == n1 + 2, "data changes should also rebuild the footer"


def test_lru_keeps_views_after_cycling_four(loaded_window, monkeypatch):
    """owner「来回切 7 个视角仍卡」根因之一=旧 LRU 上限 3。放大到 8 后, 切过 4 个视角回到第一个仍命中。"""
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    window._v2_grid_rows_cache = {}
    calls = _spy_build_rows(monkeypatch)
    for vm in (ViewMode.FLOW, ViewMode.COST_CODE, ViewMode.SUPPLIER, ViewMode.FEE_CATEGORY):
        window._v2_view_mode = vm
        window._v2_refresh_grid()
    n = len(calls)
    assert n >= 4  # 四视角各建一次

    window._v2_view_mode = ViewMode.FLOW  # 旧 LRU=3 此时 FLOW 已被淘汰会重建; 新 LRU=8 仍缓存
    window._v2_refresh_grid()
    assert len(calls) == n, "LRU 放大到 8 后切过 4 视角回第一个仍应命中, 不重建 build_rows"


def test_grid_content_fp_changes_when_flow_table_changes(loaded_window):
    """双保险: 直接改 flow_transactions(模拟某路径漏 bump data_gen)→ 内容指纹必变 → 缓存会失效。"""
    window = loaded_window
    fp0 = window._v2_grid_content_fp()
    db = window._costflow_db
    row = db.fetchone("SELECT record_key FROM flow_transactions LIMIT 1")
    if row is None:
        return  # 无流程数据则跳过(指纹机制由上面用例覆盖)
    db.execute(
        "UPDATE flow_transactions SET updated_at='99999999' WHERE record_key=?",
        (row["record_key"],),
    )
    assert window._v2_grid_content_fp() != fp0, "flow 表变了内容指纹必须变(否则缓存会显示陈旧)"
