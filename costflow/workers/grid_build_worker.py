"""网格行后台构建 worker(卡顿根治 P1·异步)。

# 大白话
编辑一个单元格后, 重建整张网格的两步重活(合同匹配 ~0.4s + build_rows 1.3-2.3s)原先在界面线程同步跑,
界面冻 2-3.5 秒。本 worker 把这两步**纯只读**计算挪到后台线程, 算完用信号把结果(行)送回界面线程贴上去
→ 界面不再冻。

# 为什么安全
- presenter 的合同/识别「全局便签」已改 thread-local(见 presenter._TLS): worker 线程有自己一份, 与界面
  线程不抢 → 不会数字错/崩溃。
- worker 只**读** split_engine 的行(CPython GIL 下读 dict/list 原子; 与既有 SplitPrecomputeWorker 同款),
  **不写**任何共享状态(收集输入这步有副作用, 留在界面线程; worker 只跑纯计算 fn)。
- **刷新令牌**: 每次编辑令牌+1; worker 回来时若令牌已变(用户又改了)→ 界面丢弃这个陈旧结果, 只贴最新的。
  故"最新一次"永远胜出且正确(裁判核: 落定后 == 从头全量算)。
- 计算 fn 抛错 → 发 failed 信号, 界面回退同步重建(绝不把坏结果贴上去)。
"""

from __future__ import annotations

import threading
import time
import traceback

from PyQt6.QtCore import QThread, pyqtSignal


class GridBuildWorker(QThread):
    """在后台线程跑一个无参可调用 ``fn``(纯计算: 合同匹配 + build_rows), 把返回值连同令牌送回。

    Signals:
        done(token, payload)   — 计算成功; payload 是 fn 的返回值(界面线程据此 apply)
        failed(token, error)   — 计算抛错; 界面线程据此回退同步重建

    修#2 (卡顿·worker 协作取消·2026-06-24): owner 真库 16 分钟内观察 8 个 worker 叠加并行
    (token=3..10), 旧 worker 没取消机制跑到底虽然结果被 token 失配丢弃, 但跑期间消耗 CPU +
    跟最新 worker 抢 DB 写锁 (实测 db.lock_wait 11650ms)。加**合作式**取消: ``cancel()`` 只置标志,
    不调 ``QThread.terminate`` (强杀会泄漏 GIL/presenter._TLS, 必崩)。``fn`` 在固定检查点查
    ``is_cancelled()`` → True 时返回 None 提前退出。取消只短路被 token check 已判定要丢弃的结果,
    永不写半套 (整个 compute 是纯只读)。
    """

    done = pyqtSignal(int, object)
    failed = pyqtSignal(int, str)

    def __init__(self, token, fn, *, label="grid_build", parent=None):
        super().__init__(parent)
        self._token = int(token)
        self._fn = fn
        self._label = str(label)
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        """请求合作式取消 (只置标志, fn 在检查点自行提前退)。"""
        self._cancelled.set()

    def is_cancelled(self) -> bool:
        return self._cancelled.is_set()

    def run(self):  # 在后台线程执行
        t0 = time.perf_counter()
        try:
            # fn 可选接收一个 cancel-check 回调; 不接收的旧 fn 也兼容 (TypeError 兜底)。
            try:
                payload = self._fn(self.is_cancelled)
            except TypeError:
                payload = self._fn()
        except Exception as e:  # noqa: BLE001 — 任何计算异常都转成 failed, 界面回退同步路径
            traceback.print_exc()
            self.failed.emit(self._token, str(e))
            return
        if self._cancelled.is_set() or payload is None:
            # 被取消 (或 fn 在检查点返回 None) → 不发 done, 界面据令牌/None 丢弃。
            return
        try:
            from costflow.services import perf_log

            perf_log.write(
                f"[perf] grid_build_worker.{self._label} "
                f"{(time.perf_counter() - t0) * 1000:.0f}ms token={self._token}"
            )
        except Exception:
            pass
        self.done.emit(self._token, payload)
