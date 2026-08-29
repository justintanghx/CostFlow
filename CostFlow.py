"""CostFlow — desktop application launcher (thin entry point).

The application itself lives in the :mod:`costflow` package. This file stays
intentionally small so the familiar ``python CostFlow.py`` keeps working:

1. bootstrap optional runtime dependencies (pip + Playwright kernel on first run);
2. acquire the lightweight single-instance guard;
3. hand off to :mod:`costflow.app.main_window`.

``MainWindow`` is re-exported for backward compatibility (tests and any external
scripts that referenced ``CostFlow.MainWindow``).
"""

import os
import sys
from datetime import datetime

_VELOPACK_HOOK_PREFIX = "--veloapp-"


def _is_velopack_lifecycle_hook(argv: list[str]) -> bool:
    """Return true for Velopack lifecycle hooks that must not boot the app."""

    return any(str(arg).startswith(_VELOPACK_HOOK_PREFIX) for arg in argv)


def _append_early_update_log(msg: str) -> None:
    """Write to the existing update log without importing the costflow package."""

    try:
        appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
        log_dir = os.path.join(appdata, "CostFlow")
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "update.log")
        line = f"{datetime.now().isoformat(timespec='seconds')} pid={os.getpid()} {msg}\n"
        with open(log_path, "a", encoding="utf-8", errors="replace") as fh:
            fh.write(line)
    except Exception:  # noqa: BLE001 - logging must never block an installer hook.
        pass


def _run_velopack_lifecycle_hook(argv: list[str]) -> int:
    hook_args = [str(arg) for arg in argv if str(arg).startswith(_VELOPACK_HOOK_PREFIX)]
    _append_early_update_log(f"velopack_hook ignored args={' '.join(hook_args)}")
    return 0


if __name__ == "__main__" and _is_velopack_lifecycle_hook(sys.argv[1:]):
    raise SystemExit(_run_velopack_lifecycle_hook(sys.argv[1:]))

from costflow.app.bootstrap import dispatch_packaged_mode, install_requirements  # noqa: E402

install_requirements()

if __name__ == "__main__":
    _packaged_mode_exit = dispatch_packaged_mode(sys.argv[1:])
    if _packaged_mode_exit is not None:
        raise SystemExit(_packaged_mode_exit)


def _run_single_instance_preflight() -> None:
    """Activate an existing window before importing the heavy desktop module."""

    if "--self-test" in sys.argv or sys.platform != "win32":
        return
    try:
        from costflow.services.single_instance import (
            activate_existing_window,
            preacquire_single_instance,
            set_process_app_user_model_id,
            show_existing_instance_message,
        )

        set_process_app_user_model_id()
        acquired, holder_pid = preacquire_single_instance("CostFlow")
    except Exception:  # noqa: BLE001 - a guard failure must not block startup
        _append_early_update_log("single_instance_preflight unavailable")
        return
    if acquired:
        return
    try:
        import pyi_splash

        pyi_splash.close()
    except Exception:
        pass
    activated = activate_existing_window(holder_pid)
    if not activated:
        show_existing_instance_message()
    raise SystemExit(0)


if __name__ == "__main__":
    _run_single_instance_preflight()


def _run_self_test(out_path: str) -> int:
    """冒烟自检(发布构建用): 在离屏模式下加载重模块 + 建 QApplication, 把结果写到 out_path。

    打包后的 EXE 是窗口程序(无控制台 stdout), 故把自检结论写文件, 让构建方据此确认「打包产物
    能完整 import + Qt 平台插件就绪」——不弹窗、不联网、不碰用户数据。正常 ``main()`` 不受影响。
    """
    import traceback

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        import pyi_splash

        pyi_splash.close()
    except Exception:
        pass

    lines = ["self-test: started"]

    def persist() -> None:
        try:
            with open(out_path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines))
        except Exception:  # noqa: BLE001 - diagnostics must not mask the tested import.
            pass

    persist()
    ok = True
    try:
        import sys as _sys

        lines.append(f"python={_sys.version.split()[0]} frozen={getattr(_sys, 'frozen', False)}")
        persist()
        # 重型 / 原生依赖(打包易漏): 逐个 import 验证。
        for mod in (
            "PyQt6.QtWidgets",
            "pandas",
            "numpy",
            "openpyxl",
            "keyring",
            "httpx",
            "xlwings",
            "playwright.sync_api",
            "costflow.app.main_window",
            "costflow.integrations.lark_refresh",
            "costflow.integrations.ramp_refresh",
            "costflow.integrations.download",
        ):
            __import__(mod)
            lines.append(f"import ok: {mod}")
            persist()
        # Qt 平台插件就绪性: 离屏建 QApplication(缺平台插件会在此抛错)。
        from PyQt6.QtWidgets import QApplication

        _app = QApplication.instance() or QApplication([])
        lines.append("QApplication: ok")
        persist()
        # Explicit key registry is available without installing a global Qt text hook.
        from costflow.services.i18n import t_for_language

        if t_for_language("view.cost_summary", "en") != "Cost Summary":
            raise RuntimeError("explicit i18n registry is unavailable")
        lines.append("explicit i18n registry: ok")
        persist()
        # 确认自动更新地址已烤进这个打包件(分发件应能自查 COS 有没有新版)。
        from costflow.services.update_checker import resolve_manifest_url

        lines.append(f"manifest_url={resolve_manifest_url(None)}")
        lines.append("SELFTEST_OK")
    except Exception:  # noqa: BLE001
        ok = False
        lines.append("SELFTEST_FAILED")
        lines.append(traceback.format_exc())
    persist()
    return 0 if ok else 1


if __name__ == "__main__" and "--self-test" in sys.argv:
    idx = sys.argv.index("--self-test")
    out = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else "costflow_selftest.txt"
    raise SystemExit(_run_self_test(out))


# Imported after lifecycle/self-test dispatch so non-interactive packaged modes
# never wait on the ordinary desktop splash or import path.
from costflow.app.main_window import MainWindow, main  # noqa: E402

__all__ = ["MainWindow", "main"]


if __name__ == "__main__":
    main()
