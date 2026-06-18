"""CostFlow — desktop application launcher (thin entry point).

The application itself lives in the :mod:`costflow` package. This file stays
intentionally small so the familiar ``python CostFlow.py`` keeps working:

1. bootstrap optional runtime dependencies (pip + Playwright kernel on first run);
2. hand off to :mod:`costflow.app.main_window`.

``MainWindow`` is re-exported for backward compatibility (tests and any external
scripts that referenced ``CostFlow.MainWindow``).
"""

from costflow.app.bootstrap import install_requirements

install_requirements()

# Imported after bootstrap so a fresh machine installs deps before the heavy
# GUI/automation modules load.
from costflow.app.main_window import MainWindow, main  # noqa: E402

__all__ = ["MainWindow", "main"]


def _run_self_test(out_path: str) -> int:
    """冒烟自检(发布构建用): 在离屏模式下加载重模块 + 建 QApplication, 把结果写到 out_path。

    打包后的 EXE 是窗口程序(无控制台 stdout), 故把自检结论写文件, 让构建方据此确认「打包产物
    能完整 import + Qt 平台插件就绪」——不弹窗、不联网、不碰用户数据。正常 ``main()`` 不受影响。
    """
    import os
    import traceback

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    lines = []
    ok = True
    try:
        import sys as _sys

        lines.append(f"python={_sys.version.split()[0]} frozen={getattr(_sys, 'frozen', False)}")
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
            "costflow.services.uitext",
        ):
            __import__(mod)
            lines.append(f"import ok: {mod}")
        # Qt 平台插件就绪性: 离屏建 QApplication(缺平台插件会在此抛错)。
        from PyQt6.QtWidgets import QApplication

        _app = QApplication.instance() or QApplication([])
        lines.append("QApplication: ok")
        # 全局英译挂钩可安装。
        from costflow.services.uitext import install_global_ui_translation

        lines.append(f"i18n hook installed: {install_global_ui_translation()}")
        # 确认自动更新地址已烤进这个打包件(分发件应能自查 COS 有没有新版)。
        from costflow.services.update_checker import resolve_manifest_url

        lines.append(f"manifest_url={resolve_manifest_url(None)}")
        lines.append("SELFTEST_OK")
    except Exception:  # noqa: BLE001
        ok = False
        lines.append("SELFTEST_FAILED")
        lines.append(traceback.format_exc())
    try:
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
    except Exception:  # noqa: BLE001
        pass
    return 0 if ok else 1


if __name__ == "__main__":
    import sys as _sys

    if "--self-test" in _sys.argv:
        idx = _sys.argv.index("--self-test")
        out = _sys.argv[idx + 1] if idx + 1 < len(_sys.argv) else "costflow_selftest.txt"
        raise SystemExit(_run_self_test(out))
    main()
