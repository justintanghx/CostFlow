"""Playwright 浏览器内核解析 —— 让 Lark/Ramp 抓取在「打包件没带 chromium」时也能跑。

owner 2026-06-23 报障(铁证): 打包件 D:\\Program Files (x86)\\CostFlow\\_internal\\playwright\\...\\
chrome-headless-shell.exe 不存在 → 用户点「更新数据源」**下一秒**就报 "Executable doesn't exist"
(根本没到联网那一步, 故昨日「网络问题」判断错了)。真因 = PyInstaller 的 playwright hook 只收驱动、
不收浏览器二进制, 而 owner 的 .spec 也没单独打包浏览器内核。

解法(零额外安装, 与 owner「用户啥都不用装」一致): 优先用 Playwright 自带 chromium(若在); 不在则
**回退系统 Edge**(Windows 10/11 必装 Edge, 同为 Chromium 内核, 自动化/选择器完全一致), 再退 Chrome。
都没有才让其抛原始错误。比打包 ~150MB chromium 更小更稳。Ramp 历史上本就用 channel='chrome' 成功,
本模块把 Lark/下载 也对齐到「系统浏览器」口径。
"""

from __future__ import annotations

import os

# Windows 标准安装路径(用于判断系统浏览器是否存在; channel 启动仍由 Playwright 自己定位)。
_EDGE_PATHS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)
_CHROME_PATHS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)


def _bundled_chromium_ok(playwright) -> bool:
    """Playwright 自带 chromium 二进制是否真实存在(打包件常缺)。"""
    try:
        exe = playwright.chromium.executable_path
    except Exception:
        return False
    return bool(exe) and os.path.exists(exe)


def _any_exists(paths) -> bool:
    return any(os.path.exists(p) for p in paths)


def resolve_chromium_channel(playwright):
    """决定 launch_persistent_context 的 ``channel``:

    - 自带 chromium 在 → ``None``(用自带, 行为不变)。
    - 自带缺失 → 系统 **Edge**(优先, Windows 必有)→ ``"msedge"``; 再退 **Chrome** → ``"chrome"``;
      都没有 → ``None``(让 Playwright 抛原始「Executable doesn't exist」, 至少真因可见)。
    """
    if _bundled_chromium_ok(playwright):
        return None
    if _any_exists(_EDGE_PATHS):
        return "msedge"
    if _any_exists(_CHROME_PATHS):
        return "chrome"
    return None


def launch_persistent(playwright, *args, **kwargs):
    """``playwright.chromium.launch_persistent_context`` 的薄封装: 自带 chromium 缺失时自动注入系统
    浏览器 channel。调用方已显式传 ``channel`` 的(如 Ramp 的 'chrome')保持不动。"""
    if "channel" not in kwargs:
        channel = resolve_chromium_channel(playwright)
        if channel:
            kwargs["channel"] = channel
    return playwright.chromium.launch_persistent_context(*args, **kwargs)
