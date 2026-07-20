"""已退休的 ``SyncEngine`` 驱动，仅供迁移、回滚和历史测试。

CostFlow 2.2.2 shipping runtime 不得构造本驱动；共享业务 SQLite、queue、
pull/push fallback 的静态可达性和运行时计数必须为零。以下内容描述旧架构。

# 旧架构说明
软件起来后, 每隔 ~20 秒自动「把我改的推上去 + 把别人改的拉下来」一次(离线优先底座 + 准实时, D6);
关软件时再有界地推一把收尾。本地编辑始终瞬时生效, 这个间隔只影响「多久看到别人的改动」。

# 设计要点
- **仿 ``AutoCacheService``**: QTimer + 重入护栏(``_running``) + daemon 线程。
- **工作线程跑同步, 绝不在 UI 线程**: 网络 I/O(PostgREST 推/拉)可能几百毫秒~数秒, 放 UI 线程会卡死界面。
  ``Database`` 自带 ``RLock`` 线程安全(``check_same_thread=False``), 故工作线程里 SyncEngine 的读写与
  UI 线程**串行化**, 无并发风险。
- **关软件 = 有界 best-effort push(只推不拉)**: 在子线程跑并最多等 ``timeout`` 秒, 网络卡住也不拖住退出
  (R5: 关机 push 卡死)。超时未完的 daemon 线程随进程退出被回收。
- **未配置 / 未登录不建驱动**(由调用方 ``ensure_costflow`` 把关): 单机/离线/测试零影响。
"""

from __future__ import annotations

import threading

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

#: 默认同步间隔(毫秒)。~20 秒 = D6 准实时底座(可调; 太短徒增服务器压力, 太长延迟大)。
DEFAULT_INTERVAL_MS = 20_000

#: 关软件收尾 push 的最长等待(秒)。超过即放手退出, 余下改动下次开机补传(队列幂等)。
SHUTDOWN_PUSH_TIMEOUT_S = 3.0


class SyncDriverService(QObject):
    """定时 / 手动 / 关机 触发 ``SyncEngine.sync()`` 的后台驱动(工作线程执行)。"""

    syncStarted = (
        pyqtSignal()
    )  # 开机自动对齐(converge)开始 —— 供 UI 显示「正在从云端同步…」提示(A2)
    syncFinished = pyqtSignal(dict)  # 一次 sync() 的结果小结({"push": {...}, "pull": {...}})
    syncFailed = pyqtSignal(str)  # 后台同步异常(只通知, 不弹错)

    def __init__(self, engine, parent=None, *, interval_ms: int = DEFAULT_INTERVAL_MS):
        super().__init__(parent)
        self.engine = engine
        self._lock = threading.RLock()
        self._running = False
        self._timer = QTimer(self)
        self._timer.setInterval(int(interval_ms))
        self._timer.timeout.connect(self.sync_async)

    # ---- lifecycle ----
    def start(self) -> None:
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    # ---- periodic / manual ----
    def sync_async(self) -> None:
        """非阻塞触发一次同步; 上一次还在跑就跳过(防重入堆积, 慢网下不雪崩)。"""
        with self._lock:
            if self._running:
                return
            self._running = True
        threading.Thread(target=self._safe_sync, daemon=True).start()

    def _safe_sync(self) -> None:
        # Wave7 instrument B (卡顿诊断·2026-06-24): 记同步 tick 起止 + push/pull 计数, 让用户
        # perf.log 能区分「23s lock_wait 里多少是同步真干活 vs 真锁等待」, 并确认「无人编辑也频繁
        # 后台导入」的真实机制 (源/拆分 applied 各几条)。0 行为变化, 只多日志。
        import time as _t

        _t0 = _t.perf_counter()
        try:
            from costflow.services import perf_log as _pl

            _pl.write("[perf] sync.tick.start")
        except Exception:
            _pl = None
        try:
            res = self.engine.sync()
            if _pl is not None:
                try:
                    _r = res if isinstance(res, dict) else {}
                    _pull = _r.get("pull") or {}
                    _pl.write(
                        f"[perf] sync.tick.end {(_t.perf_counter() - _t0) * 1000:.0f}ms "
                        # idle_skipped only means the MIRROR_ENTITIES pull loop was skipped; side lanes still run.
                        # P1 可见标记(发版验证用): idle_skipped=True = 本 tick 服务器答"无变化"、
                        # 跳过了 27 表逐表 pull。空转时该值应频繁为 True 且 tick 总耗时从 ~1.4s 掉到几十 ms。
                        f"idle_skipped={bool(_pull.get('idle_skipped'))} "
                        f"applied={_pull.get('applied', 0)} "
                        f"cell_state={_pull.get('cell_state', 0)} "
                        f"source_applied={len(_pull.get('source_applied') or [])} "
                        f"split_applied={_pull.get('split_applied', 0)} "
                        f"enqueued_missing={_r.get('enqueued_missing', 0)}"
                    )
                except Exception:
                    pass
            self.syncFinished.emit(res if isinstance(res, dict) else {})
        except Exception as e:  # noqa: BLE001 — 后台尽力而为, 失败不连累 UI
            if _pl is not None:
                try:
                    _pl.write(f"[perf] sync.tick.fail {(_t.perf_counter() - _t0) * 1000:.0f}ms")
                except Exception:
                    pass
            self.syncFailed.emit(str(e))
        finally:
            with self._lock:
                self._running = False

    def converge_async(self) -> None:
        """非阻塞触发一次「开机自动对齐」(对账 + 按需安全补齐, 见 ``SyncEngine.converge_if_needed``)。
        用于开机/登录后让数据自动与云端对齐, 不用人点按钮。与 ``sync_async`` 共用重入护栏, 上次没跑完就跳过。"""
        with self._lock:
            if self._running:
                return
            self._running = True
        threading.Thread(target=self._safe_converge, daemon=True).start()

    def _safe_converge(self) -> None:
        # A2(#11/#12): 开机对齐是「拉全套」的重活(新机首次可能拉 3 万流程+4 万拆分, 要时间),
        # 先发 syncStarted 让 UI 显示「正在从云端同步数据…」, 用户不会误以为没数据。
        self.syncStarted.emit()
        try:
            res = self.engine.converge_if_needed()
            self.syncFinished.emit(res if isinstance(res, dict) else {})
        except Exception as e:  # noqa: BLE001 — 后台尽力而为, 失败不连累 UI
            self.syncFailed.emit(str(e))
        finally:
            with self._lock:
                self._running = False

    # ---- shutdown ----
    def push_now_bounded(self, timeout: float = SHUTDOWN_PUSH_TIMEOUT_S) -> None:
        """关软件收尾: 有界 best-effort push(只推不拉)。子线程跑, 最多等 ``timeout`` 秒,
        网络卡住也不拖住退出(R5)。"""
        t = threading.Thread(target=self._safe_push, daemon=True)
        t.start()
        t.join(max(0.0, float(timeout)))

    def _safe_push(self) -> None:
        try:
            self.engine.push()
        except Exception:  # noqa: BLE001 — 关机收尾, 吞掉一切异常
            pass
