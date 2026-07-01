"""Phase 4 M4.4 同步驱动单测: 触发 sync / 重入护栏 / 关机有界 push(网络卡死不拖住退出)。

驱动是 QObject(持 QTimer), 故用 ``qapp`` fixture 提供 QApplication。这里不去泵事件循环驱动
定时器(那会引入计时抖动), 而是直接调 ``sync_async`` / ``_safe_sync`` / ``push_now_bounded``
固化各自的逻辑契约。
"""

from __future__ import annotations

import time

from costflow.services.sync_driver import SyncDriverService


class _FakeEngine:
    def __init__(self):
        self.sync_calls = 0
        self.push_calls = 0
        self.converge_calls = 0

    def sync(self):
        self.sync_calls += 1
        return {"push": {}, "pull": {}}

    def push(self):
        self.push_calls += 1
        return {}

    def converge_if_needed(self):
        self.converge_calls += 1
        return {"status": "aligned", "pull": {}}


def test_safe_converge_emits_started_before_finished(qapp):
    """A2: 开机对齐(converge)开始先发 syncStarted(UI 据此显示「正在从云端同步…」), 完成发 syncFinished。"""
    eng = _FakeEngine()
    drv = SyncDriverService(eng, interval_ms=100_000)
    events: list = []
    drv.syncStarted.connect(lambda: events.append("started"))
    drv.syncFinished.connect(lambda _res: events.append("finished"))
    drv._safe_converge()  # 同步直跑便于断言
    assert eng.converge_calls == 1
    assert events == ["started", "finished"]  # started 必须在 finished 之前
    assert drv._running is False


def test_safe_sync_does_not_emit_started(qapp):
    """A2: 每 20 秒的普通增量 sync 不发 syncStarted(避免状态栏每 20 秒闪一下)。"""
    eng = _FakeEngine()
    drv = SyncDriverService(eng, interval_ms=100_000)
    started: list = []
    drv.syncStarted.connect(lambda: started.append(1))
    drv._safe_sync()
    assert started == []


def test_safe_sync_invokes_engine_and_resets_running(qapp):
    eng = _FakeEngine()
    drv = SyncDriverService(eng, interval_ms=100_000)
    drv._safe_sync()  # 同步直跑(不开线程)便于断言
    assert eng.sync_calls == 1
    assert drv._running is False


def test_safe_sync_perf_log_includes_cell_state_count(qapp, monkeypatch):
    from costflow.services import perf_log

    class _CellStateEngine(_FakeEngine):
        def sync(self):
            self.sync_calls += 1
            return {
                "pull": {"idle_skipped": True, "applied": 0, "cell_state": 2, "source_applied": []}
            }

    lines: list[str] = []
    monkeypatch.setattr(perf_log, "write", lines.append)

    drv = SyncDriverService(_CellStateEngine(), interval_ms=100_000)
    drv._safe_sync()

    assert any("cell_state=2" in line for line in lines)


def test_sync_async_guard_skips_when_already_running(qapp):
    """上一次还在跑(``_running=True``)→ 再触发直接跳过, 不堆积(慢网下不雪崩)。"""
    eng = _FakeEngine()
    drv = SyncDriverService(eng, interval_ms=100_000)
    drv._running = True
    drv.sync_async()
    time.sleep(0.05)
    assert eng.sync_calls == 0  # 被护栏挡住, 没开新线程


def test_sync_async_runs_one_sync_in_worker_thread(qapp):
    eng = _FakeEngine()
    drv = SyncDriverService(eng, interval_ms=100_000)
    drv.sync_async()
    for _ in range(200):  # 等工作线程跑完(最多 2 秒)
        if eng.sync_calls >= 1 and drv._running is False:
            break
        time.sleep(0.01)
    assert eng.sync_calls == 1
    assert drv._running is False


def test_push_now_bounded_calls_push(qapp):
    eng = _FakeEngine()
    drv = SyncDriverService(eng, interval_ms=100_000)
    drv.push_now_bounded(timeout=1.0)
    for _ in range(200):
        if eng.push_calls >= 1:
            break
        time.sleep(0.01)
    assert eng.push_calls == 1


def test_push_now_bounded_returns_within_timeout_when_push_hangs(qapp):
    """push 卡死(网络挂了)→ push_now_bounded 最多等 timeout 就返回, 绝不无限卡退出(R5)。"""

    class _HangEngine:
        def push(self):
            time.sleep(5.0)

    drv = SyncDriverService(_HangEngine(), interval_ms=100_000)
    start = time.perf_counter()
    drv.push_now_bounded(timeout=0.2)
    elapsed = time.perf_counter() - start
    assert elapsed < 1.0  # 有界返回, 没干等满 5 秒
