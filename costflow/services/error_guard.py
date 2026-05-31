"""Global exception guard for the PyQt application."""

from __future__ import annotations

import os
import sys
import threading
import traceback
from datetime import datetime
from typing import Optional

_showing_error = False
_log_dir = ""


def install_global_exception_guard(log_dir: str = "") -> None:
    """Install Python and thread exception hooks."""
    global _log_dir
    _log_dir = log_dir or os.path.join(os.getcwd(), "logs")
    os.makedirs(_log_dir, exist_ok=True)
    sys.excepthook = _handle_excepthook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _handle_thread_excepthook


class SafeWorkerMixin:
    """Mixin for QThread workers that emit ``failed(str)`` on exceptions."""

    def emit_failure(self, exc: BaseException) -> None:
        log_exception(exc)
        failed = getattr(self, "failed", None)
        if failed is not None:
            failed.emit(str(exc))


def log_exception(exc: BaseException, context: str = "") -> str:
    os.makedirs(_log_dir or "logs", exist_ok=True)
    path = os.path.join(_log_dir or "logs", f"error_{datetime.now():%Y%m%d}.log")
    text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}] {context}\n{text}\n")
    return path


def show_exception_message(exc: BaseException, context: str = "") -> None:
    global _showing_error
    path = log_exception(exc, context=context)
    if _showing_error:
        return
    _showing_error = True
    try:
        from PyQt6.QtWidgets import QApplication, QMessageBox

        app = QApplication.instance()
        if app is None:
            return
        QMessageBox.warning(
            None,
            "程序异常",
            f"{context or '功能模块执行失败'}：\n{exc}\n\n软件已阻止崩溃，详细日志已记录到：\n{path}",
        )
    except Exception:
        traceback.print_exc()
    finally:
        _showing_error = False


def _handle_excepthook(exc_type, exc, tb) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    exc.__traceback__ = tb
    show_exception_message(exc, "主线程未捕获异常")


def _handle_thread_excepthook(args) -> None:
    exc = args.exc_value
    if exc is None:
        return
    show_exception_message(exc, f"线程 {getattr(args.thread, 'name', '')} 未捕获异常")


def build_safe_application_class(base_cls):
    class SafeApplication(base_cls):
        def notify(self, receiver, event):
            try:
                return super().notify(receiver, event)
            except BaseException as exc:
                show_exception_message(exc, "Qt 事件处理异常")
                return False

    return SafeApplication
