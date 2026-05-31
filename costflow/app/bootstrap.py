"""Dependency bootstrap for the CostFlow desktop app.

``install_requirements`` is invoked by the thin ``CostFlow.py`` launcher *before*
the heavy GUI/automation modules are imported, so a fresh machine can pip-install
the runtime dependencies (and the Playwright Chromium kernel) on first run.

Extracted verbatim from ``CostFlow.py``; only ``sys``/``subprocess`` are needed.
"""

import subprocess
import sys


def install_requirements():
    print("正在进行环境自检...")
    required_packages = {
        "PyQt6": "PyQt6",
        "playwright": "playwright",
        "pandas": "pandas",
        "openpyxl": "openpyxl",
        "xlwings": "xlwings",
        "translators": "translators",
        "keyring": "keyring",
    }

    needs_playwright_install = False

    for module_name, pip_name in required_packages.items():
        try:
            __import__(module_name)
        except ImportError:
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
