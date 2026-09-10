"""Excel 365 style ribbon container used by the main workbench."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QPropertyAnimation, Qt
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QSizePolicy,
    QStackedWidget,
    QTabBar,
    QVBoxLayout,
    QWidget,
)


class ExcelRibbon(QWidget):
    """Compact multi-tab ribbon with animated command-band switching.

    Top-level actions select a page group. Outside clicks and Escape hide the
    whole command host; hiding never destroys pages or their running tasks.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("excelRibbon")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._expanded_height = 180
        self._collapsed = True
        self._tab_keys: list[str] = []
        self._animation: QPropertyAnimation | None = None
        # body 高度上限: 让 ribbon 保持窄带(项目筛选候选区改用独立浮层下拉, 不再撑 ribbon)。
        self._compact_cap = 360
        # 项目筛选浮层打开时置真: 抑制"点 ribbon 外部自动收起", 否则点浮层会收起 ribbon、
        # 连带隐藏内联搜索框。由主窗口在浮层开/关时切换。
        self._autocollapse_suppressed = False
        self._command_host = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.tab_bar = QTabBar(self)
        self.tab_bar.setObjectName("excelRibbonTabs")
        self.tab_bar.setExpanding(False)
        self.tab_bar.setDrawBase(False)
        self.tab_bar.currentChanged.connect(self._on_tab_changed)
        self.tab_bar.tabBarClicked.connect(self._on_tab_clicked)
        layout.addWidget(self.tab_bar)

        self.body = QFrame(self)
        self.body.setObjectName("excelRibbonBody")
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(8, 6, 8, 8)
        body_layout.setSpacing(0)
        self.pages = QStackedWidget(self.body)
        body_layout.addWidget(self.pages)
        self.body.setMaximumHeight(0)
        self.body.setVisible(False)
        layout.addWidget(self.body)

        self.setStyleSheet(
            """
            #excelRibbon {
                background: #f3f3f3;
                border: 1px solid #d0d7de;
                border-radius: 6px;
            }
            #excelRibbonTabs {
                background: #f3f3f3;
            }
            #excelRibbonTabs::tab {
                color: #24292f;
                padding: 7px 16px 6px 16px;
                margin: 0 1px;
                border: none;
                background: transparent;
            }
            #excelRibbonTabs::tab:hover {
                background: #e9eef6;
                border-radius: 4px;
            }
            #excelRibbonTabs::tab:selected {
                color: #107c41;
                background: #ffffff;
                border-bottom: 2px solid #107c41;
                font-weight: 600;
            }
            #excelRibbonBody {
                background: #ffffff;
                border-top: 1px solid #d0d7de;
            }
            #excelRibbonBody QGroupBox {
                border: 1px solid #d0d7de;
                border-radius: 4px;
                margin-top: 4px;
                padding: 8px 8px 6px 8px;
                background: #ffffff;
            }
            #excelRibbonBody QToolButton, #excelRibbonBody QPushButton {
                padding: 4px 10px;
                min-height: 22px;
                border: 1px solid transparent;
                border-radius: 4px;
                background: transparent;
            }
            #excelRibbonBody QToolButton:hover, #excelRibbonBody QPushButton:hover {
                background: #e9eef6;
                border-color: #d0d7de;
            }
            #excelRibbonBody QToolButton:pressed, #excelRibbonBody QPushButton:pressed {
                background: #d9e8fb;
            }
            """
        )

        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def add_page(self, title_key: str, widget: QWidget) -> None:
        from costflow.services.i18n import t

        first = self.pages.count() == 0
        self.tab_bar.blockSignals(True)
        self.pages.addWidget(widget)
        self.tab_bar.addTab(t(title_key))
        self._tab_keys.append(title_key)
        self.tab_bar.blockSignals(False)
        if first:
            self.tab_bar.setCurrentIndex(0)
            self.pages.setCurrentIndex(0)
        self._recompute_body_height()

    def retranslate(self) -> None:
        """条4: 语言切换后重译各标签页名(开始/数据源/组合筛选/下载)。"""
        from costflow.services.i18n import t

        for i, title_key in enumerate(self._tab_keys):
            if i < self.tab_bar.count():
                self.tab_bar.setTabText(i, t(title_key))

    def collapse(self) -> None:
        self._collapsed = True
        if self._animation is not None:
            self._animation.stop()
        self.body.hide()
        self.hide()
        if self._command_host is not None:
            self._command_host.hide()

    def set_command_host(self, host: QWidget) -> None:
        self._command_host = host

    def show_page(self, page: QWidget) -> None:
        index = self.pages.indexOf(page)
        if index < 0:
            return
        download = self._tab_keys[index] == "ribbon.tab.download"
        self.tab_bar.blockSignals(True)
        for i, key in enumerate(self._tab_keys):
            self.tab_bar.setTabVisible(i, (key == "ribbon.tab.download") == download)
        self.tab_bar.setCurrentIndex(index)
        self.tab_bar.blockSignals(False)
        self.tab_bar.setVisible(not download)
        self.pages.setCurrentIndex(index)
        self.expand()

    def expand(self) -> None:
        if self._command_host is not None:
            self._command_host.show()
        self.show()
        self._recompute_body_height()
        if not self.body.isVisible():
            self.body.setVisible(True)
        self._collapsed = False
        self._animate_body(self.body.maximumHeight(), self._expanded_height)

    def eventFilter(self, watched, event):  # type: ignore[override]
        # 本控件作为 app 级事件过滤器(见 __init__ 的 installEventFilter)。若控件的
        # C++ 对象已被销毁(测试间拆窗、或父窗关闭后过滤器尚未移除)，访问 self 的任何
        # Qt 成员会抛 RuntimeError("wrapped C/C++ object ... has been deleted")，导致
        # 后续事件循环崩溃。捕获它并停止过滤(返回 False=不拦截，等价默认行为)。
        try:
            # Python cyclic GC may clear the wrapper before the parent-owned
            # C++ filter is removed. A partially retired ribbon is inactive.
            if self.__dict__.get("_collapsed", True) or self.__dict__.get("_autocollapse_suppressed", True):
                return False
            # Qt popups are separate windows; ownership, not screen position,
            # keeps dropdowns and command dialogs inside the active band.
            owned = watched if isinstance(watched, QWidget) else None
            while owned is not None:
                if owned is self:
                    break
                owned = owned.parentWidget()
            popup = QApplication.activePopupWidget() or QApplication.activeModalWidget()
            if popup is not None or (owned is self and watched.window() is not self.window()):
                return False
            if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self.collapse()
                return True
            if (
                event.type() == QEvent.Type.MouseButtonPress
            ):
                pos = event.globalPosition().toPoint()
                local = self.mapFromGlobal(pos)
                if not self.rect().contains(local):
                    self.collapse()
        except RuntimeError:
            return False
        return False

    def set_autocollapse_suppressed(self, suppressed: bool) -> None:
        """开关"点 ribbon 外部自动收起"。项目筛选浮层打开期间应抑制。"""
        self._autocollapse_suppressed = bool(suppressed)

    def _on_tab_changed(self, index: int) -> None:
        if index < 0:
            return
        self.pages.setCurrentIndex(index)
        self.expand()

    def _on_tab_clicked(self, index: int) -> None:
        if index < 0:
            return
        self.pages.setCurrentIndex(index)
        self.expand()

    def _recompute_body_height(self) -> None:
        cur = self.pages.currentWidget()
        hint = cur.sizeHint().height() if cur is not None else 160
        self._expanded_height = max(110, min(self._compact_cap, hint + 18))

    def _animate_body(self, start: int, end: int) -> None:
        if self._animation is not None:
            self._animation.stop()
        self._animation = QPropertyAnimation(self.body, b"maximumHeight", self)
        self._animation.setDuration(160)
        self._animation.setStartValue(max(0, start))
        self._animation.setEndValue(max(0, end))
        if end <= 0:
            self._animation.finished.connect(self.body.hide)
        else:
            self.body.setVisible(True)
        self._animation.start()
