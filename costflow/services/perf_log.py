"""性能日志落盘(卡顿根治·真实条件取证)。

owner 诉求(2026-06-22): 「在软件埋日志, 把每一步都自动生成日志, 看日志就知道问题」。
打包版(窗口程序)没有控制台, 现有的 ``print("[perf] ...")`` 探针输出全丢了。本模块把这些
逐步耗时**落盘到文件**, 真实运行条件下一操作就留痕, 据此精确定位卡顿(不靠猜)。

- 路径: ``<data_dir>/logs/perf.log``(冻结版 = ``%APPDATA%\\CostFlow\\logs``)。
- 线程安全(UI 线程 + 后台 worker 都会写)。带时间戳 + 线程名(区分主线程/后台)。
- 低开销、绝不抛错(任何异常吞掉, 不连累业务)。
- 文件超过 ~8MB 自动滚动一次(perf.log → perf.log.1), 防无限增长。
- 默认开(env ``COSTFLOW_PERF_LOG=0`` 可关)。
"""

from __future__ import annotations

import os
import threading
import time

_LOCK = threading.Lock()
_PATH: str | None = None
_MAX_BYTES = 8 * 1024 * 1024


def enabled() -> bool:
    return os.environ.get("COSTFLOW_PERF_LOG", "1") != "0"


def _resolve_path() -> str:
    global _PATH
    if _PATH is not None:
        return _PATH
    base = None
    try:
        from ..paths import data_dir

        base = data_dir()
    except Exception:
        base = None
    if not base:
        base = os.path.join(os.path.expanduser("~"), ".costflow")
    logs = os.path.join(base, "logs")
    try:
        os.makedirs(logs, exist_ok=True)
        _PATH = os.path.join(logs, "perf.log")
    except Exception:
        _PATH = os.path.join(os.path.expanduser("~"), "costflow_perf.log")
    return _PATH


def emit(label: str, ms: float | None = None, **fields) -> None:
    """记一条逐步耗时(同时也 print, 源码运行可见)。"""
    detail = " ".join(f"{k}={v}" for k, v in fields.items())
    line = f"[perf] {label}" + (f" {ms:.0f}ms" if ms is not None else "")
    if detail:
        line += f" {detail}"
    try:
        print(line)  # 源码运行/有控制台时仍可见
    except Exception:
        pass
    write(line)
    try:
        from . import cloud_diagnostics

        client = cloud_diagnostics.active_client()
        if client is not None:
            cloud_diagnostics.upload_event_async(
                client,
                severity="info",
                component="desktop.performance",
                message=str(label or "perf"),
                context={
                    "event_type": "performance",
                    "elapsed_ms": ms,
                    "fields": fields,
                },
            )
    except Exception:
        pass


def write(line: str) -> None:
    """把一行落盘(带时间戳 + 线程名)。绝不抛错。"""
    if not enabled():
        return
    try:
        th = threading.current_thread().name
        stamp = time.strftime("%H:%M:%S")
        out = f"{stamp} [{th}] {line}\n"
        path = _resolve_path()
        with _LOCK:
            try:
                if os.path.exists(path) and os.path.getsize(path) > _MAX_BYTES:
                    bak = path + ".1"
                    try:
                        if os.path.exists(bak):
                            os.remove(bak)
                        os.replace(path, bak)
                    except Exception:
                        pass
            except Exception:
                pass
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(out)
    except Exception:
        pass


def mark(label: str, **fields) -> None:
    """记一个无耗时的标记点(如编辑开始/结束/触发全量重拆)。"""
    detail = " ".join(f"{k}={v}" for k, v in fields.items())
    write(f"[mark] {label}" + (f" {detail}" if detail else ""))
