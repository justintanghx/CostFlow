"""修 #2 (卡顿·worker 协作取消·2026-06-24): GridBuildWorker 合作式取消裁判测试。

owner 真库 16 分钟内观察 8 个 worker 叠加并行 (token=3..10), 旧 worker 没取消机制跑到底,
跑期间消耗 CPU + 抢 DB 写锁 (db.lock_wait 11650ms)。加合作式 cancel: cancel() 只置标志,
fn 在检查点查 is_cancelled() → True 返回 None 提前退。取消只短路被 token check 已判定要丢弃
的结果, 永不写半套。

flag COSTFLOW_GRID_WORKER_CANCEL (默认 1)。
"""

from __future__ import annotations

import threading

from costflow.workers.grid_build_worker import GridBuildWorker


def _drain(qapp, worker, ms=3000):
    """等 worker 结束 + 泵 Qt 事件循环让 queued done/failed 信号送达。"""
    worker.wait(ms)
    for _ in range(20):
        qapp.processEvents()


def test_cancel_before_fn_runs_returns_none(qapp):
    """worker 起跑前 cancel → fn 在第一个检查点退, 不发 done。"""
    done_payloads = []
    started = threading.Event()
    proceed = threading.Event()

    def fn(cancel_check=None):
        started.set()
        proceed.wait(2.0)  # 等主线程 cancel
        if cancel_check and cancel_check():
            return None
        return {"rows": [1, 2, 3]}

    worker = GridBuildWorker(1, fn, label="test")
    worker.done.connect(lambda tok, p: done_payloads.append(p))
    worker.start()
    started.wait(2.0)
    worker.cancel()  # 请求取消
    proceed.set()  # 放行 fn
    _drain(qapp, worker)
    # fn 检查点见 cancel → 返回 None → 不发 done
    assert done_payloads == [], "取消后不应发 done"


def test_uncancelled_returns_payload(qapp):
    """不取消的 worker 正常发 done 带 payload。"""
    done_payloads = []

    def fn(cancel_check=None):
        return {"rows": [1, 2, 3]}

    worker = GridBuildWorker(2, fn, label="test")
    worker.done.connect(lambda tok, p: done_payloads.append(p))
    worker.start()
    _drain(qapp, worker)
    assert done_payloads == [{"rows": [1, 2, 3]}], "未取消应正常发 done"


def test_fn_returning_none_suppresses_done(qapp):
    """fn 返回 None (检查点取消) → 不发 done。"""
    done_payloads = []

    def fn(cancel_check=None):
        return None

    worker = GridBuildWorker(3, fn, label="test")
    worker.done.connect(lambda tok, p: done_payloads.append(p))
    worker.start()
    _drain(qapp, worker)
    assert done_payloads == [], "fn 返回 None 不应发 done"


def test_legacy_fn_without_cancel_arg_still_works(qapp):
    """兼容: 不接收 cancel_check 的旧式 fn 仍能跑 (TypeError 兜底)。"""
    done_payloads = []

    def fn():  # 无参旧 fn
        return {"rows": [9]}

    worker = GridBuildWorker(4, fn, label="test")
    worker.done.connect(lambda tok, p: done_payloads.append(p))
    worker.start()
    _drain(qapp, worker)
    assert done_payloads == [{"rows": [9]}], "旧式无参 fn 应兼容"


def test_is_cancelled_reflects_cancel(qapp):
    """is_cancelled() 正确反映 cancel() 状态。"""
    worker = GridBuildWorker(5, lambda cc=None: {"x": 1})
    assert worker.is_cancelled() is False
    worker.cancel()
    assert worker.is_cancelled() is True
