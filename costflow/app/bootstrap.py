"""Dependency bootstrap for the CostFlow desktop app.

``install_requirements`` is invoked by the thin ``CostFlow.py`` launcher *before*
the heavy GUI/automation modules are imported, so a fresh machine can pip-install
the runtime dependencies (and the Playwright Chromium kernel) on first run.

Presence is checked with :func:`importlib.util.find_spec` (which only locates a
module, never executes its top-level code) instead of ``__import__``. Importing
some dependencies — notably ``translators`` — performs blocking network requests
at import time, which on a restricted/slow network could hang the self-check for
many minutes *before the GUI ever appears*. ``find_spec`` makes the check
near-instant and side-effect free.

Extracted from ``CostFlow.py``; only ``importlib.util``/``subprocess``/``sys``
are needed.
"""

import importlib.util
import subprocess
import sys
from collections.abc import Sequence


def _is_installed(module_name: str) -> bool:
    """Return True if ``module_name`` is importable, without importing it.

    ``find_spec`` may raise (e.g. a broken parent package) — treat any failure
    as "not installed" so the caller can attempt a reinstall.
    """
    try:
        return importlib.util.find_spec(module_name) is not None
    except Exception:
        return False


def install_requirements():
    # 打包成 EXE(PyInstaller)后依赖已随包: ``sys.executable`` 是 EXE 不是 python 解释器,
    # 再走 ``-m pip install`` 会失败/卡住。冻结态直接跳过自检(发布 EXE 不联网装依赖)。
    if getattr(sys, "frozen", False):
        return
    print("正在进行环境自检...")
    required_packages = {
        "PyQt6": "PyQt6",
        "playwright": "playwright",
        "pandas": "pandas",
        "openpyxl": "openpyxl",
        "xlwings": "xlwings",
        "keyring": "keyring",
    }

    needs_playwright_install = False

    for module_name, pip_name in required_packages.items():
        if not _is_installed(module_name):
            print(f"检测到未安装 {pip_name}，正在自动为您安装，请稍候...")
            subprocess.check_call(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    pip_name,
                    "-i",
                    "https://pypi.tuna.tsinghua.edu.cn/simple",
                ]
            )
            if pip_name == "playwright":
                needs_playwright_install = True

    if needs_playwright_install:
        print("正在初始化 Playwright 浏览器内核 (仅首次需要，时间较长)...")
        subprocess.check_call([sys.executable, "-m", "playwright", "install", "chromium"])
        print("环境初始化完成！")


def dispatch_packaged_mode(argv: Sequence[str]) -> int | None:
    """Dispatch a release-only packaged mode before normal app startup.

    The import stays lazy so ordinary desktop startup does not import QtTest or
    the signed-acceptance driver.  Returning ``None`` means that no packaged
    mode was requested.
    """

    arguments = [str(value) for value in argv]
    if "--signed-gui-acceptance" not in arguments:
        return None
    from costflow.app.signed_gui_acceptance import run_cli

    return int(run_cli(arguments))
