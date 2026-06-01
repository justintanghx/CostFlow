"""Embedded online tables (item 24).

Three QWebEngineView tabs sharing the Lark auth profile so the user is
already logged in:

  * Bid Table          (https://z1wxnr4c1l.sg.larksuite.com/base/...)
  * Bidding Management (https://z1wxnr4c1l.larksuite.com/base/...)
  * 合同台账           (https://z1wxnr4c1l.sg.larksuite.com/wiki/...)

The QWebEngineProfile uses the same persistent storage path that Playwright
uses for ``Lark_Auto_Profile``, sharing cookies and localStorage between the
two so login is seamless. (Note: Playwright and QtWebEngine use different
Chromium versions so the profile *files* are shared but the actual storage
sub-directories may need write coordination; we use a separate sub-folder
per tool to avoid lock conflicts.)
"""

from __future__ import annotations

import os
from typing import Dict, Tuple

from PyQt6.QtCore import QUrl
from PyQt6.QtWidgets import QTabWidget, QWidget, QVBoxLayout

ONLINE_LINKS: Dict[str, Tuple[str, str]] = {
    "online.bid_table": (
        "Bid Table",
        "https://z1wxnr4c1l.sg.larksuite.com/base/A5ttbJ5eQaQy2msgeWRuW0B0sDg?table=tbldCgvlbzMY0YRc&view=vewVxC0x1n",
    ),
    "online.bid_mgmt": (
        "Bidding Management",
        "https://z1wxnr4c1l.larksuite.com/base/V58pbeYEaahd9HsGjKdu1ifgsCc?table=tblFzApsj6DGcpo0&view=vewxycGIAm",
    ),
    "online.contract": (
        "在线合同台账",
        "https://z1wxnr4c1l.sg.larksuite.com/wiki/CiHIwskRPiLf6rkM67flpSsYgyh?table=tblvvNg3mDdwRi52&view=vewuCREkVn",
    ),
    "scope.budget_alhomes": (
        "AL Homes Budget",
        "https://z1wxnr4c1l.sg.larksuite.com/sheets/Qm6qsfHvbhUhR6tpHN8uBtlfsjf?sheet=xmx1Vp",
    ),
    "scope.budget_alera": (
        "Alera Home Budget",
        "https://z1wxnr4c1l.sg.larksuite.com/sheets/DwCjscL0ZhSqkBtnCbflN0VMg0c?sheet=0MzXBe",
    ),
    "scope.dynamic_cost": (
        "线上动态成本",
        "https://z1wxnr4c1l.sg.larksuite.com/wiki/QYb2wbE04igkHhkplqrlpkp0gqg?table=tblgPRgxFv8UiQQe&view=vew3ukw5NP",
    ),
}
ONLINE_TABLES: Dict[str, str] = {label: url for label, url in ONLINE_LINKS.values()}


def build_embedded_tables(home_profile_root: str, parent=None) -> QTabWidget:
    """Return a ``QTabWidget`` containing the three online tables.

    Falls back to a placeholder label if PyQt6-WebEngine isn't installed.
    """
    try:
        from PyQt6.QtWebEngineWidgets import QWebEngineView
        from PyQt6.QtWebEngineCore import QWebEngineProfile
    except ImportError:
        return _placeholder_widget(parent)

    tabs = QTabWidget(parent)
    profile_dir = os.path.join(home_profile_root, "qt_web_profile")
    os.makedirs(profile_dir, exist_ok=True)
    profile = QWebEngineProfile("LarkProEmbed", tabs)
    profile.setPersistentStoragePath(profile_dir)
    profile.setCachePath(os.path.join(profile_dir, "cache"))

    for title, url in ONLINE_TABLES.items():
        view = QWebEngineView(tabs)
        page_cls = view.page().__class__
        # Use the shared profile so cookies persist across tabs.
        from PyQt6.QtWebEngineCore import QWebEnginePage
        view.setPage(QWebEnginePage(profile, view))
        view.load(QUrl(url))
        tabs.addTab(view, title)
    return tabs


def _placeholder_widget(parent) -> QTabWidget:
    from PyQt6.QtWidgets import QLabel
    tabs = QTabWidget(parent)
    placeholder = QLabel(
        "PyQt6-WebEngine 未安装 — 在线表无法嵌入。\n请运行: pip install PyQt6-WebEngine"
    )
    placeholder.setStyleSheet("padding:20px;color:#B71C1C;")
    tabs.addTab(placeholder, "在线表 (未启用)")
    return tabs
