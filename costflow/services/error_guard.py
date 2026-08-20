"""Global exception guard for the PyQt application."""

from __future__ import annotations

import os
import sys
import threading
import traceback
import uuid
from datetime import datetime

from costflow.services.i18n import t as _ui_t

_showing_error = False
_log_dir = ""
_crash_fh = None  # 保持 crash.log 句柄进程级存活, faulthandler 直接写其 fd(崩溃时不经 Python 缓冲)


def install_global_exception_guard(log_dir: str = "") -> None:
    """Install Python and thread exception hooks."""
    global _log_dir
    _log_dir = log_dir or os.path.join(os.getcwd(), "logs")
    os.makedirs(_log_dir, exist_ok=True)
    sys.excepthook = _handle_excepthook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _handle_thread_excepthook


def install_crash_forensics(log_dir: str = "") -> None:
    """捕获**原生层致命崩溃**(C/C++ abort、段错误)到 ``crash.log`` + 路由 Qt 自身的
    warning/critical/fatal 消息。

    ★为何需要(2026-06-28 实测): owner 报"筛选列时软件突然自动关闭、不是第一次"。Windows
    应用程序错误日志确认 CostFlow.exe 在 ``Qt6Core.dll`` 崩溃、异常码 ``0xc0000409``
    (=``__fastfail``, C++ 级致命)。这种崩溃**绕过** ``sys.excepthook`` 与
    ``SafeApplication.notify`` 的 try/except(它们只接得住 Python 异常)→ 无声退出、零日志。
    ``faulthandler`` 在 fault 时直接往 fd 写**原生 + Python 全线程栈**, 让下次崩溃可定位
    (死在哪个槽/控件/线程); ``qInstallMessageHandler`` 把 Qt 的 qFatal/qCritical 落盘
    (qFatal 写完即 abort)。两者都不改任何行为, 纯取证。
    """
    global _crash_fh
    try:
        import faulthandler

        d = log_dir or _log_dir or os.path.join(os.getcwd(), "logs")
        os.makedirs(d, exist_ok=True)
        # 行缓冲 + 进程级保活; faulthandler 用 fileno() 直写, 崩溃时不依赖 Python 刷新。
        _crash_fh = open(  # noqa: SIM115 — 故意进程级常开, 不能 with 关掉
            os.path.join(d, "crash.log"), "a", encoding="utf-8", buffering=1
        )
        _crash_fh.write(
            f"\n===== session start {datetime.now():%Y-%m-%d %H:%M:%S} pid={os.getpid()} =====\n"
        )
        _crash_fh.flush()
        faulthandler.enable(file=_crash_fh, all_threads=True)
    except Exception:  # noqa: BLE001 — 取证装不上也绝不能拦启动
        pass
    try:
        from PyQt6.QtCore import QtMsgType, qInstallMessageHandler

        _serious = {QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg}
        _tag = {
            QtMsgType.QtDebugMsg: "QtDebug",
            QtMsgType.QtInfoMsg: "QtInfo",
            QtMsgType.QtWarningMsg: "QtWarning",
            QtMsgType.QtCriticalMsg: "QtCritical",
            QtMsgType.QtFatalMsg: "QtFatal",
        }

        def _qt_message_handler(mode, context, message):  # pragma: no cover - GUI 运行期
            try:
                if mode not in _serious:
                    return
                loc = ""
                try:
                    if context is not None and getattr(context, "file", None):
                        loc = f" ({context.file}:{context.line})"
                except Exception:
                    loc = ""
                line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] [{_tag.get(mode, 'Qt')}]{loc} {message}\n"
                if _crash_fh is not None:
                    _crash_fh.write(line)
                    _crash_fh.flush()
            except Exception:
                pass

        qInstallMessageHandler(_qt_message_handler)
    except Exception:  # noqa: BLE001
        pass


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
    try:
        from . import cloud_diagnostics

        client = cloud_diagnostics.active_client()
        if client is not None:
            cloud_diagnostics.upload_event_async(
                client,
                severity="error",
                component="desktop.exception",
                message=type(exc).__name__,
                context={
                    "event_type": "exception",
                    "context": context,
                    "local_log": os.path.basename(path),
                },
            )
    except Exception:
        pass
    return path


def safe_error_detail(
    error: object,
    *,
    context: str,
    correlation_id: str = "",
) -> str:
    """Log raw failure detail and return only a stable localized diagnostic reference.

    Normal UI must never interpolate backend responses, paths, exception strings, or
    permission-engine wording.  The local diagnostic log retains the original detail;
    the user receives a one-use correlation id that support can search for.
    """
    diagnostics_id = record_error_diagnostic(
        error,
        context=context,
        correlation_id=correlation_id,
    )
    return _ui_t("error.detail.diagnostics_reference").format(
        diagnostics_id=diagnostics_id
    )


def record_error_diagnostic(
    error: object,
    *,
    context: str,
    correlation_id: str = "",
) -> str:
    """Log raw failure detail and return only its correlation identity."""

    exc = error if isinstance(error, BaseException) else RuntimeError(str(error or ""))
    diagnostics_id = str(
        correlation_id or getattr(error, "diagnostics_id", "") or uuid.uuid4().hex
    )
    log_exception(exc, context=f"{context} [diagnostics_id={diagnostics_id}]")
    try:
        from . import cloud_diagnostics

        event = {
            "severity": "error",
            "component": "desktop.error_guard",
            "message": type(exc).__name__,
            "context": {
                "event_type": "user_visible_error",
                "diagnostics_id": diagnostics_id,
                "operation_context": context,
            },
            "diagnostics_id": diagnostics_id,
        }
        client = cloud_diagnostics.active_client()
        if client is None:
            cloud_diagnostics.queue_local_event(**event)
        else:
            cloud_diagnostics.upload_event_async(client, **event)
    except Exception:
        pass
    return diagnostics_id


def safe_error_message(
    message_key: str,
    error: object,
    *,
    context: str,
    correlation_id: str = "",
    **message_params: object,
) -> str:
    """Render operation-specific copy plus a sanitized diagnostic reference."""
    diagnostics = safe_error_detail(
        error,
        context=context,
        correlation_id=correlation_id,
    )
    params = dict(message_params)
    # Older explicit keys used ``error``/``reason``/``detail`` placeholders.
    # Keep those keys usable while replacing the raw value with the safe
    # diagnostic reference.  New keys omit these placeholders and receive the
    # same reference through the common wrapper below.
    for name in ("error", "errors", "reason", "detail", "message"):
        params.setdefault(name, diagnostics)
    message = _ui_t(message_key).format(**params)
    if diagnostics in message:
        return message
    return _ui_t("error.message.with_diagnostics").format(
        message=message,
        diagnostics=diagnostics,
    )


def safe_permission_detail(reason: object, *, context: str) -> str:
    """Keep internal permission reasoning in diagnostics, not normal UI."""
    detail = str(reason or "permission denied")
    diagnostics = safe_error_detail(PermissionError(detail), context=context)
    return _ui_t("error.permission.denied_with_diagnostics").format(
        diagnostics=diagnostics
    )


def show_exception_message(exc: BaseException, context: str = "") -> None:
    global _showing_error
    detail = safe_error_detail(exc, context=context or "unhandled desktop exception")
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
            _ui_t("ui.service.error_guard.show_exception_message.title"),
            _ui_t("error.unhandled.message").format(diagnostics=detail),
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
