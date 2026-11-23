"""Single-instance guard — at most one CostFlow process per machine + user.

Why this exists (2026-06-23 真实事故):
    The app had no single-instance protection. When startup is briefly slow
    (e.g. a one-time re-split after a split-algorithm version bump), the user
    double-clicks the icon again — and again — because the window looks frozen.
    Each click spawns ANOTHER process. All of them open the SAME SQLite database
    and immediately start syncing + re-splitting concurrently: they fight over
    the single write lock, balloon the WAL, mutually invalidate each other's
    caches, and the whole machine grinds for minutes. The owner saw "一直导入、
    一直卡、settle 不下来" — that was 3 instances launched within 6 minutes.

What this does:
    The first instance grabs a machine-wide lock. The 2nd+ launch sees the lock
    is held and exits — instead of joining the fight — after bringing the
    already-open window to the foreground (like WeChat/Chrome). This NEVER
    touches data, sync, or any computed value — it is a pure pre-flight gate.

Implementation — Windows **named mutex** (the canonical Win32 single-instance
mechanism), via ctypes (stdlib, zero packaging risk):
    A named kernel mutex exists as long as ANY process holds an open handle to
    it. The first instance creates it and keeps the handle for its whole life;
    the 2nd instance's ``CreateMutexW`` returns ``ERROR_ALREADY_EXISTS``. When
    the holder dies/crashes, the OS closes its handle and the mutex vanishes —
    so there is NO stale-lock heuristic to get wrong.

    (We previously tried ``QLockFile``; its stale-lock detection compares the
    holder process *name*, which misfires inside the PyInstaller-frozen exe and
    let a 2nd instance wrongly "steal" a live lock. The kernel mutex has no such
    heuristic, so it is reliable in the packaged build.)

A tiny side PID file records the holder's PID so the 2nd instance can find and
raise the existing window. Non-Windows (dev on other OSes / safety) falls back
to ``QLockFile``; tests never call ``main()`` so they are unaffected.

Escape hatch: set ``COSTFLOW_ALLOW_MULTI_INSTANCE=1`` to bypass the gate.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

_ERROR_ALREADY_EXISTS = 183
_VELOPACK_APP_USER_MODEL_ID = "velopack.CostFlow"


def _user() -> str:
    try:
        return os.getlogin()
    except Exception:  # noqa: BLE001 - getlogin can fail with no controlling tty
        return os.environ.get("USERNAME") or os.environ.get("USER") or "user"


def _safe_id(app_id: str) -> str:
    return "".join(c for c in f"{app_id}.{_user()}" if c.isalnum() or c in "._-")


def _pid_path(app_id: str) -> str:
    return os.path.join(tempfile.gettempdir(), f"{_safe_id(app_id)}.instance.pid")


def instance_app_id(app_id: str = "CostFlow") -> str:
    """Keep a portable Velopack extraction independent from installed CostFlow."""

    from costflow.deployment import IS_VALIDATION

    if IS_VALIDATION:
        app_id += ".Validation"
    if not getattr(sys, "frozen", False):
        return app_id
    executable = Path(sys.executable).resolve()
    if executable.parent.name.lower() != "current":
        return app_id
    if (executable.parent.parent / ".portable").is_file():
        return f"{app_id}.Portable"
    return app_id


class SingleInstanceGuard:
    """Hold a machine-wide lock for the life of the process.

    Keep the instance alive (e.g. attach it to the QApplication) for the whole
    process lifetime — on Windows the mutex handle is released when the process
    exits; elsewhere the QLockFile is released on destruction or ``release()``.
    """

    def __init__(self, app_id: str = "CostFlow"):
        self._app_id = app_id
        self._pid_file = _pid_path(app_id)
        self._held = False
        # Windows named mutex handle (kept open while we hold the instance).
        self._mutex_handle = None
        # Non-Windows fallback.
        self._qlock = None

    # ---- acquisition --------------------------------------------------------
    def try_acquire(self) -> bool:
        """Return True if we now hold the only-instance lock (or bypass is set)."""
        if os.environ.get("COSTFLOW_ALLOW_MULTI_INSTANCE"):
            self._held = True
            return True
        if sys.platform == "win32":
            ok = self._acquire_mutex()
        else:
            ok = self._acquire_qlock()
        if ok:
            self._held = True
            self._write_pid()
        return ok

    def _acquire_mutex(self) -> bool:
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.restype = wintypes.HANDLE
            k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
            k32.CloseHandle.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]

            # Session-local namespace: one instance per login session (per-user).
            name = f"Local\\{_safe_id(self._app_id)}.singleinstance"
            handle = k32.CreateMutexW(None, True, name)
            err = ctypes.get_last_error()
            if not handle:
                # Can't create the mutex at all — fail OPEN (never block a real
                # startup over a guard hiccup); worst case = no single-instance.
                return True
            if err == _ERROR_ALREADY_EXISTS:
                k32.CloseHandle(handle)  # another instance owns it; we don't.
                return False
            self._mutex_handle = handle
            self._k32 = k32
            return True
        except Exception:  # noqa: BLE001 - guard must never block legit startup
            return True

    def _acquire_qlock(self) -> bool:
        try:
            from PyQt6.QtCore import QLockFile

            path = os.path.join(tempfile.gettempdir(), f"{_safe_id(self._app_id)}.lock")
            self._qlock = QLockFile(path)
            self._qlock.setStaleLockTime(30_000)
            return bool(self._qlock.tryLock(200))
        except Exception:  # noqa: BLE001
            return True

    # ---- helpers ------------------------------------------------------------
    def _write_pid(self) -> None:
        try:
            with open(self._pid_file, "w", encoding="utf-8") as fh:
                fh.write(str(os.getpid()))
        except Exception:  # noqa: BLE001
            pass

    def holder_pid(self) -> int | None:
        """PID of the instance currently holding the lock (from the side file)."""
        try:
            with open(self._pid_file, encoding="utf-8") as fh:
                pid = int((fh.read() or "").strip())
            return pid if pid > 0 else None
        except Exception:  # noqa: BLE001
            return None

    def release(self) -> None:
        if not self._held:
            return
        self._held = False
        if self._mutex_handle is not None:
            try:
                self._k32.CloseHandle(self._mutex_handle)
            except Exception:  # noqa: BLE001
                pass
            self._mutex_handle = None
        if self._qlock is not None:
            try:
                self._qlock.unlock()
            except Exception:  # noqa: BLE001
                pass


_preacquired_guard: SingleInstanceGuard | None = None


def preacquire_single_instance(app_id: str = "CostFlow") -> tuple[bool, int | None]:
    """Acquire the guard before importing the heavy desktop module."""

    global _preacquired_guard
    guard = SingleInstanceGuard(instance_app_id(app_id))
    if guard.try_acquire():
        _preacquired_guard = guard
        return True, None
    return False, guard.holder_pid()


def take_preacquired_guard() -> SingleInstanceGuard | None:
    """Transfer launcher ownership of the acquired guard to QApplication."""

    global _preacquired_guard
    guard = _preacquired_guard
    _preacquired_guard = None
    return guard


def show_existing_instance_message() -> None:
    """Show a taskbar-independent Win32 fallback when activation is denied."""

    if sys.platform != "win32":
        return
    try:
        import ctypes

        flags = 0x00010000 | 0x00040000  # MB_SETFOREGROUND | MB_TOPMOST
        ctypes.windll.user32.MessageBoxW(
            None,
            "CostFlow is already running. Please use the existing window.",
            "CostFlow",
            flags,
        )
    except Exception:  # noqa: BLE001 - last-resort notification only
        pass


def set_process_app_user_model_id() -> bool:
    """Bind frozen windows to the declared Velopack taskbar identity."""

    if sys.platform != "win32":
        return False
    try:
        import ctypes

        setter = ctypes.WinDLL("shell32", use_last_error=True).SetCurrentProcessExplicitAppUserModelID
        setter.argtypes = [ctypes.c_wchar_p]
        setter.restype = ctypes.c_long
        return int(setter(_VELOPACK_APP_USER_MODEL_ID)) >= 0
    except Exception:  # noqa: BLE001 - taskbar identity must not block startup
        return False


def _configure_activation_api(user32, kernel32, callback_type) -> None:
    """Declare pointer-sized Win32 signatures used by foreground activation."""

    import ctypes
    from ctypes import wintypes

    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.SetActiveWindow.argtypes = [wintypes.HWND]
    user32.SetActiveWindow.restype = wintypes.HWND
    user32.SetFocus.argtypes = [wintypes.HWND]
    user32.SetFocus.restype = wintypes.HWND
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD


def _same_hwnd(first, second) -> bool:
    """Compare HWND values without narrowing 64-bit handles."""

    return int(first or 0) == int(second or 0)


def _is_eligible_window(user32, hwnd, expected_pid: int) -> bool:
    """Accept only an ownerless, visible, titled top-level window for the holder."""

    import ctypes
    from ctypes import wintypes

    if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) <= 0:
        return False
    window_pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(window_pid))
    return window_pid.value == int(expected_pid) and not user32.GetWindow(hwnd, 4)


def _activate_window_handle(user32, kernel32, hwnd) -> bool:
    """Restore one eligible HWND and return true only after foreground verification."""

    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)

    foreground = user32.GetForegroundWindow()
    current_thread = kernel32.GetCurrentThreadId()
    foreground_thread = user32.GetWindowThreadProcessId(foreground, None)
    target_thread = user32.GetWindowThreadProcessId(hwnd, None)
    attached: list[int] = []
    for thread_id in {foreground_thread, target_thread}:
        if thread_id and thread_id != current_thread:
            if user32.AttachThreadInput(current_thread, thread_id, True):
                attached.append(thread_id)
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetActiveWindow(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SetFocus(hwnd)
        return _same_hwnd(user32.GetForegroundWindow(), hwnd)
    finally:
        for thread_id in reversed(attached):
            user32.AttachThreadInput(current_thread, thread_id, False)


def activate_existing_window(pid: int | None) -> bool:
    """Bring the already-running instance's main window to the foreground.

    像微信/Chrome: 第 2 次启动时, 不再弹"已在运行"对话框, 而是把老实例的窗口拉到最前
    (最小化则还原)。用 Windows 自带 user32(ctypes, 标准库, 零打包风险), 按持锁进程的 PID
    精确定位它的顶层可见窗口 —— 不依赖窗口标题文字, 改名/多语言都不受影响。

    返回 True 表示找到并尝试激活了至少一个窗口(调用方据此跳过提示框直接退出); 找不到
    (极端情况, 老实例正好没有可见窗口)返回 False, 调用方回退到提示框。
    """
    if not pid or sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        _configure_activation_api(user32, kernel32, callback_type)
        SW_RESTORE = 9

        hwnds: list[int] = []

        @callback_type
        def _enum(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            wpid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            # 只认目标进程、且有标题的顶层窗口(过滤掉无标题的辅助/隐藏窗口)。
            if _is_eligible_window(user32, hwnd, int(pid)):
                hwnds.append(hwnd)
            return True

        user32.EnumWindows(_enum, 0)
        if not hwnds:
            return False

        for hwnd in hwnds:
            if _activate_window_handle(user32, kernel32, hwnd):
                return True
            if user32.IsIconic(hwnd):  # 最小化 → 还原
                user32.ShowWindow(hwnd, SW_RESTORE)
            # 绕过 Windows 的"前台锁": 把当前前台线程的输入临时附加到本线程, 再 SetForegroundWindow,
            # 否则刚启动的新进程不一定能把别的进程窗口提到前台(只会闪任务栏)。
            fg = user32.GetForegroundWindow()
            fg_thread = user32.GetWindowThreadProcessId(fg, None)
            our_thread = kernel32.GetCurrentThreadId()
            attached = False
            if fg_thread and fg_thread != our_thread:
                attached = bool(user32.AttachThreadInput(our_thread, fg_thread, True))
            try:
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
            finally:
                if attached:
                    user32.AttachThreadInput(our_thread, fg_thread, False)
            if user32.GetForegroundWindow() == hwnd:
                return True
        return False
    except Exception:  # noqa: BLE001 - activation is best-effort; caller falls back
        return False
