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
    The first instance grabs an advisory lock. The 2nd+ launch sees the lock is
    held by a *live* process and exits instead of joining the fight (the caller
    shows a short "已经在运行" notice). This NEVER touches data, sync, or any
    computed value — it is a pure pre-flight gate.

Implementation: ``QLockFile`` (Qt's cross-process advisory lock) lives in
``QtCore``, so it is always present in the PyInstaller bundle (no QtNetwork
dependency to risk the build). It is stale-safe: the lock file records the
holder PID + host + app name, and a new process automatically reclaims the lock
if the previous holder has died or crashed without unlocking.

Escape hatch: set ``COSTFLOW_ALLOW_MULTI_INSTANCE=1`` to bypass the gate (e.g.
to intentionally run two builds side by side). Tests never call ``main()`` so
they are unaffected.
"""

from __future__ import annotations

import os
import sys
import tempfile

from PyQt6.QtCore import QLockFile


def _lock_path(app_id: str) -> str:
    """Per-user lock path in the temp dir (distinct Windows users each get one)."""
    try:
        user = os.getlogin()
    except Exception:  # noqa: BLE001 - getlogin can fail under services/no-tty
        user = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    safe = "".join(c for c in f"{app_id}.{user}" if c.isalnum() or c in "._-")
    return os.path.join(tempfile.gettempdir(), f"{safe}.singleinstance.lock")


class SingleInstanceGuard:
    """Hold a machine-wide advisory lock for the life of the process.

    Keep the instance alive (e.g. attach it to the QApplication) for the whole
    process lifetime — the lock is released when this object is destroyed, when
    ``release()`` is called, or when the process exits.
    """

    def __init__(self, app_id: str = "CostFlow"):
        self._lock = QLockFile(_lock_path(app_id))
        # If a holder crashed without unlocking and PID-liveness can't be checked,
        # reclaim after this long. 30s is ample; same-host PID checks usually
        # reclaim a dead holder's lock instantly regardless of this value.
        self._lock.setStaleLockTime(30_000)
        self._held = False

    def try_acquire(self) -> bool:
        """Return True if we now hold the only instance lock (or bypass is set)."""
        if os.environ.get("COSTFLOW_ALLOW_MULTI_INSTANCE"):
            self._held = True
            return True
        # tryLock(timeout_ms): brief wait so a just-exiting previous instance can
        # release first; returns False only if a *live* process still holds it.
        self._held = bool(self._lock.tryLock(200))
        return self._held

    def holder_pid(self) -> int | None:
        """PID of the live process currently holding the lock, if discoverable."""
        try:
            ok, pid, _host, _app = self._lock.getLockInfo()
        except Exception:  # noqa: BLE001
            return None
        return int(pid) if ok and pid else None

    def release(self) -> None:
        if self._held:
            try:
                self._lock.unlock()
            except Exception:  # noqa: BLE001
                pass
            self._held = False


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

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        SW_RESTORE = 9

        hwnds: list[int] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _enum(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            wpid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            # 只认目标进程、且有标题的顶层窗口(过滤掉无标题的辅助/隐藏窗口)。
            if wpid.value == int(pid) and user32.GetWindowTextLengthW(hwnd) > 0:
                hwnds.append(hwnd)
            return True

        user32.EnumWindows(_enum, 0)
        if not hwnds:
            return False

        for hwnd in hwnds:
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
        return True
    except Exception:  # noqa: BLE001 - activation is best-effort; caller falls back
        return False
