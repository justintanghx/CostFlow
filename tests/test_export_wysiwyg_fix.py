"""导出「所见即所得」根治 (owner 2026-06-26 报障)。

两个独立根因, 各配守卫:

修复一 (#1/#2/#3 同一个): `_v2_export_project_hierarchy` 逐视角 `export_snapshot` 假定
`_v2_refresh_grid` 同步, 但 data-grid 分支(流程/科目/供应商/费用类别/工人名单)有异步快路径
(安装版默认开), 导出循环不 processEvents → 异步回调没机会跑 → 截图读到旧/空网格。
修法: 导出期间置 `_v2_export_in_progress` → `_v2_grid_should_async` 返回 False 强制同步。

修复二 (#4): 成本汇总导出泄漏全部项目的「未确认散名行」(filters.project_ids 只 scope 已确认行)。
修法: 导出期间对成本汇总行套用既有侧栏白名单闸 `_v2_filter_cost_summary_rows`(仅导出生效, 屏显不变)。

全 headless(offscreen Qt + 合成数据真 MainWindow)。
"""

from __future__ import annotations

import time

from costflow.views.grid import GridRow
from costflow.views.grid_columns import ViewMode

# ── 修复一: 导出闸强制同步 ─────────────────────────────────────────────


def test_export_flag_gates_async_off(loaded_window):
    """`_v2_grid_should_async`: 导出期间一律返回 False(强制同步), 不论缓存/视角。"""
    w = loaded_window
    ctx = {"cache_hit": False, "is_cost_summary": False}

    w._v2_export_in_progress = False
    assert w._v2_grid_should_async(ctx) is True  # 平时(缓存未命中)允许异步

    w._v2_export_in_progress = True
    assert w._v2_grid_should_async(ctx) is False  # 导出期间禁止异步


def test_export_forces_synchronous_grid_so_snapshot_not_empty(loaded_window, monkeypatch):
    """fast-path 开 + 导出闸开: compute 必须在界面线程同步跑完(阻塞), 截图读到已重建网格。

    把 compute 放慢 0.4s: 若仍走异步, `_v2_refresh_grid` 会立刻返回(<0.2s); 走同步则阻塞 ~0.4s。
    这正是 owner 报障「供应商/工人/费用类别 sheet 空」的根因守卫——异步时截图读的是旧/空网格。
    """
    w = loaded_window
    w._v2_view_mode = ViewMode.SUPPLIER
    records = list(w._costflow_records)  # 显式传, 绕开筛选态空集

    monkeypatch.setenv("COSTFLOW_FAST_PATH", "1")
    w._v2_fast_path_cache = None
    w._v2_export_in_progress = True

    orig_compute = w._v2_grid_compute_rows

    def _slow(ctx):
        time.sleep(0.4)
        return orig_compute(ctx)

    monkeypatch.setattr(w, "_v2_grid_compute_rows", _slow)

    w._v2_mark_db_dirty()
    t0 = time.perf_counter()
    w._v2_refresh_grid(records)
    elapsed = time.perf_counter() - t0

    assert elapsed >= 0.3, f"导出期间 compute 应同步阻塞(~0.4s), 实际 {elapsed:.3f}s 像是异步了"
    # 同步路径已把行贴进网格 → 截图非空(所见即所得), 无需 drain worker。
    snap = w._v2_dyn_grid.export_snapshot("供应商视角")
    assert len(snap.rows) > 0, "导出供应商视角 sheet 不应为空"


def test_non_export_refresh_still_async(loaded_window, monkeypatch):
    """对照: 不在导出期间, 平时刷新仍允许异步(没误伤卡顿根治的快路径)。"""
    w = loaded_window
    w._v2_view_mode = ViewMode.SUPPLIER
    records = list(w._costflow_records)

    monkeypatch.setenv("COSTFLOW_FAST_PATH", "1")
    w._v2_fast_path_cache = None
    w._v2_export_in_progress = False

    w._v2_mark_db_dirty()
    w._v2_refresh_grid(records)
    worker = getattr(w, "_v2_grid_build_worker", None)
    assert worker is not None, "平时(非导出)fast-path 下应起后台 worker"
    worker.wait(30000)


def test_cloud_export_waits_for_the_exact_authoritative_view_instead_of_async_refresh(
    loaded_window,
    monkeypatch,
):
    w = loaded_window
    loaded = []
    monkeypatch.setattr(w, "_v2_cloud_authority_active", lambda: True)
    monkeypatch.setattr(
        w,
        "_v2_load_authoritative_view_for_export",
        lambda mode: loaded.append(mode) or True,
    )
    monkeypatch.setattr(
        w,
        "_v2_refresh_grid",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud export must not start an asynchronous grid refresh")
        ),
    )

    w._v2_export_render_view(ViewMode.SUPPLIER, set())

    assert loaded == [ViewMode.SUPPLIER]


def test_current_cloud_export_stops_when_complete_authority_cannot_be_loaded(
    loaded_window,
    monkeypatch,
    request,
):
    from costflow.services import i18n

    previous_language = i18n.current_language()
    request.addfinalizer(lambda: i18n.set_language(previous_language))
    i18n.set_language("zh")
    w = loaded_window
    messages = []
    monkeypatch.setattr(w, "_v2_cloud_authority_active", lambda: True)
    monkeypatch.setattr(w, "_v2_load_authoritative_view_for_export", lambda _mode: False)
    monkeypatch.setattr(
        "costflow.app.main_window.QMessageBox.warning",
        lambda _parent, title, message: messages.append((title, message)),
    )
    monkeypatch.setattr(
        "costflow.app.main_window.QFileDialog.getSaveFileName",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("incomplete cloud authority must not open a save dialog")
        ),
    )

    w.export_data("csv")

    assert messages
    assert "没有使用过期数据" in messages[0][1]


def test_verified_empty_cloud_export_never_falls_back_to_legacy_rows(
    loaded_window,
    monkeypatch,
    request,
):
    from costflow.services import i18n

    previous_language = i18n.current_language()
    request.addfinalizer(lambda: i18n.set_language(previous_language))
    i18n.set_language("zh")
    w = loaded_window
    messages = []
    w.filtered_records = [{"legacy": "must-not-export"}]
    monkeypatch.setattr(w, "_v2_cloud_authority_active", lambda: True)
    monkeypatch.setattr(w, "_v2_load_authoritative_view_for_export", lambda _mode: True)
    monkeypatch.setattr(w, "_v2_grid_export_rows", lambda: [])
    monkeypatch.setattr(
        "costflow.app.main_window.QMessageBox.information",
        lambda _parent, title, message: messages.append((title, message)),
    )
    monkeypatch.setattr(
        "costflow.app.main_window.QFileDialog.getSaveFileName",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("verified empty cloud data must not export legacy rows")
        ),
    )

    w.export_data("csv")

    assert messages == [("导出", "当前没有可导出的数据。")]


def test_csv_rows_use_the_current_ui_language_for_system_headers(loaded_window):
    from costflow.services.i18n import set_language
    from costflow.views.grid import GridRow

    window = loaded_window
    window._v2_view_mode = ViewMode.FLOW
    window._v2_dyn_grid.apply_state(
        rows=[
            GridRow(
                row_id="flow-1",
                record_id=1,
                level=0,
                cells={"flow_type": "Expense", "flow_amount": "1.00"},
            )
        ],
        mode=ViewMode.FLOW,
    )
    try:
        set_language("en")
        rows = window._v2_grid_export_rows()
    finally:
        set_language("zh")

    assert rows
    headers = set(rows[0])
    assert "Flow Type" in headers
    assert "流程类型" not in headers


# ── 修复二: 成本汇总导出 scope ─────────────────────────────────────────


def test_cost_summary_filter_drops_cross_project_unconfirmed(loaded_window):
    """`_v2_filter_cost_summary_rows`: 按侧栏白名单(=所选项目名)剔除跨项目散名 token 行, 保留本项目行。"""
    w = loaded_window
    w._v2_project_filter.set_confirmed_names(["100 Main St"], emit=False)

    keep = GridRow(row_id="summary-100", record_id=-1, level=0)
    keep.cells["summary_project_name"] = "100 Main St"
    keep.raw_cells["filter_names"] = ["100 Main St"]

    drop = GridRow(row_id="summary-token", record_id=-1, level=0)
    drop.cells["summary_project_name"] = "999 Other Rd"  # 别项目的未确认散名 token
    drop.raw_cells["filter_names"] = ["999 Other Rd"]

    out_ids = [r.row_id for r in w._v2_filter_cost_summary_rows([keep, drop])]
    assert "summary-100" in out_ids
    assert "summary-token" not in out_ids


def test_cost_summary_block_scopes_only_during_export(loaded_window, monkeypatch):
    """成本汇总块: 仅导出期间(`_v2_export_in_progress`)套用 scope 闸; 平时屏显不调用(逐字节不变)。"""
    w = loaded_window
    w._v2_view_mode = ViewMode.COST_SUMMARY

    calls = []
    orig = w._v2_filter_cost_summary_rows
    monkeypatch.setattr(
        w,
        "_v2_filter_cost_summary_rows",
        lambda rows: (calls.append(len(rows)), orig(rows))[1],
    )

    w._v2_export_in_progress = False
    w._v2_refresh_grid()
    assert calls == [], "非导出(屏显)不应改动成本汇总行集"

    w._v2_export_in_progress = True
    w._v2_refresh_grid()
    assert len(calls) >= 1, "导出期间成本汇总应套用项目 scope 闸"
