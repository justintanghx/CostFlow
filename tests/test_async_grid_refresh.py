"""卡顿根治 P1 异步网格重建 —— 全 headless 验证(无需看前台 GUI)。

验证三件事(对应 owner 红线):
1. **正确性**: 异步路径(COSTFLOW_FAST_PATH=1)算出并贴上的行, 与同步路径(默认)逐项相同。
2. **真·不冻屏**: 把后台计算人为放慢, 断言 `_v2_refresh_grid()` 在界面线程**立刻返回**(没被重活堵住),
   此刻后台 worker 仍在跑 → 重活确实在后台线程。
3. **线程安全/不崩**: done 回调经绑定方法走 QueuedConnection 在界面线程贴 Qt; 若误在后台线程改控件,
   离屏 Qt 进程会崩 → 测试通过即证明线程安全。

离屏(QT_QPA_PLATFORM=offscreen, conftest 已设)+ 合成数据的真 MainWindow(loaded_window 夹具)。
"""

from __future__ import annotations

import time

from PyQt6.QtWidgets import QApplication

from costflow.views.grid_columns import ViewMode


def _row_projection(rows):
    """把行投影成可比较结构(row_id + 单元格), 用于逐项比对同步 vs 异步。"""
    return [(getattr(r, "row_id", ""), dict(getattr(r, "cells", {}) or {})) for r in rows]


def _drain_worker(window, timeout_ms=30000):
    """等后台 worker 跑完, 并泵事件循环把 done 排队信号投递到界面线程(触发 apply)。"""
    worker = getattr(window, "_v2_grid_build_worker", None)
    if worker is not None:
        worker.wait(timeout_ms)
    # 投递 worker.done 的排队槽(在界面线程跑 apply)
    for _ in range(10):
        QApplication.processEvents()
        time.sleep(0.01)


def test_async_grid_rows_match_sync(loaded_window, monkeypatch):
    """异步算出的网格行 == 同步算出的(分毫不差); 且过程不崩。"""
    w = loaded_window
    w._v2_view_mode = ViewMode.FLOW
    records = list(w._costflow_records)  # 显式传, 绕开筛选态空集

    # 同步基线(flag 关)
    monkeypatch.delenv("COSTFLOW_FAST_PATH", raising=False)
    w._v2_mark_db_dirty()
    w._v2_refresh_grid(records)
    sync_proj = _row_projection(w._v2_base_grid_rows)
    sync_anchor = getattr(w, "_v2_footer_anchor", None)
    assert len(sync_proj) > 0, "同步基线应有行(合成数据非空)"

    # 异步(flag 开)
    monkeypatch.setenv("COSTFLOW_FAST_PATH", "1")
    w._v2_mark_db_dirty()  # 让缓存失效 → 真走重建(异步)
    w._v2_refresh_grid(records)
    _drain_worker(w)
    async_proj = _row_projection(w._v2_base_grid_rows)
    async_anchor = getattr(w, "_v2_footer_anchor", None)

    assert async_proj == sync_proj, "异步路径的网格行与同步不一致——绝不允许"
    # footer 锚值(合计行的预算/已发生总额, 后台算)也必须与同步一致
    assert async_anchor == sync_anchor, (
        f"footer 锚值不一致: sync={sync_anchor} async={async_anchor}"
    )


def test_async_does_not_block_ui_thread(loaded_window, monkeypatch):
    """把后台计算放慢 0.4s, 证明 `_v2_refresh_grid()` 在界面线程立刻返回(重活在后台)。"""
    w = loaded_window
    w._v2_view_mode = ViewMode.FLOW
    records = list(w._costflow_records)
    monkeypatch.setenv("COSTFLOW_FAST_PATH", "1")

    prepared_ctx = w._v2_grid_gather_ctx(records)
    assert prepared_ctx is not None
    monkeypatch.setattr(w, "_v2_grid_gather_ctx", lambda _records: dict(prepared_ctx))

    orig_compute = w._v2_grid_compute_rows

    def _slow_compute(ctx):
        time.sleep(0.4)  # 模拟真库 build_rows 的 1.3-2.3s
        return orig_compute(ctx)

    monkeypatch.setattr(w, "_v2_grid_compute_rows", _slow_compute)

    w._v2_mark_db_dirty()
    t0 = time.perf_counter()
    w._v2_refresh_grid(records)
    ui_elapsed = time.perf_counter() - t0

    worker = getattr(w, "_v2_grid_build_worker", None)
    assert worker is not None, "异步路径应已起后台 worker"
    # 界面线程那段必须远快于后台的 0.4s(没被重活堵住); 给足余量判 < 0.2s。
    assert ui_elapsed < 0.2, f"界面线程被堵了 {ui_elapsed:.3f}s(应立刻返回)"

    _drain_worker(w)
    # 后台跑完后, 行应已贴上(done 回调在界面线程执行了 apply, 没崩)
    assert len(w._v2_base_grid_rows) > 0


def test_fast_path_flag_resolution(loaded_window, monkeypatch):
    """开关优先级: 环境变量 > 软件内设置 perf.fast_path > 出厂(frozen)默认。"""
    import sys

    from costflow.db import SettingsDAO

    w = loaded_window
    dao = SettingsDAO(w._costflow_db)

    # 1) env 显式覆盖最高优先(每次现读, 不缓存)
    monkeypatch.setenv("COSTFLOW_FAST_PATH", "1")
    assert w._v2_fast_path_enabled() is True
    monkeypatch.setenv("COSTFLOW_FAST_PATH", "0")
    assert w._v2_fast_path_enabled() is False

    # 2) env 未设: 软件内设置覆盖默认
    monkeypatch.delenv("COSTFLOW_FAST_PATH", raising=False)
    dao.set("perf.fast_path", "1")
    w._v2_fast_path_cache = None
    assert w._v2_fast_path_enabled() is True
    dao.set("perf.fast_path", "0")
    w._v2_fast_path_cache = None
    assert w._v2_fast_path_enabled() is False

    # 3) env 未设 + 无软件设置: 默认按 sys.frozen(源码/测试=关, 安装版=开)
    dao.set("perf.fast_path", "")
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    w._v2_fast_path_cache = None
    assert w._v2_fast_path_enabled() is False  # 源码默认关 → 测试同步, 逐字节不变
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    w._v2_fast_path_cache = None
    assert w._v2_fast_path_enabled() is True  # 出厂安装版默认开

    # 4) 软件内开关切换即时生效
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    dao.set("perf.fast_path", "1")
    w._v2_fast_path_cache = None
    assert w._v2_fast_path_enabled() is True
    dao.set("perf.fast_path", "0")
    w._v2_fast_path_cache = None
    assert w._v2_fast_path_enabled() is False
