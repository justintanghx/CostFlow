"""第二侧边栏（大改造 Part1 Phase4）——动态成本级联的中间一级。

点了某项目类型(SFH)/成本经办人(汤怀鑫) → 从第一侧边栏右边伸出这块深色浮层:
第一行「{key}汇总」, 第二行起是该范围下的项目(按 project_id 排), 顶部带搜索框。
风格与第一侧边栏统一: 图标 + 左对齐文字 + 绿色激活药丸; 项目名过长省略(悬停看原文)。
点「汇总」或某项目 → 控制器弹「视角窄菜单(13 项)」。
"""

from __future__ import annotations

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import QFont, QFontMetrics
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from costflow.services.i18n import t as _ui_t
from costflow.views.shell.sidebar_icons import make_icon


def _t(key: str, default: str) -> str:
    try:
        from costflow.services.i18n import t

        return t(key, default)
    except Exception:
        return default


WIDTH = 186  # 逐级变窄: 第一(210) > 第二(186) > 窄菜单(164)
_ICON = "#8A94A6"
_AVAIL = WIDTH - 24 - 22 - 14  # 文字可用宽度(去内边距/图标)


class SecondarySidebar(QFrame):
    summarySelected = pyqtSignal()
    projectSelected = pyqtSignal(str)  # project_id
    collapseRequested = pyqtSignal()  # « 收起按钮 → 控制器关掉本级(及右侧窄菜单)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("SecondarySidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(WIDTH)
        self._scope_type = "project_type"
        self._scope_key = ""
        self._projects: list[tuple[str, str]] = []
        self._active = ""
        self._buttons: dict[str, QToolButton] = {}
        self._fm = QFontMetrics(QFont("Microsoft YaHei UI", 9))
        self._build()
        self._apply_style()

    def _build(self) -> None:
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 14, 12, 12)
        v.setSpacing(8)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        self.lbl_kind = QLabel(_t("nav.project_type", "项目类型"), self)
        self.lbl_kind.setObjectName("SecKind")
        top.addWidget(self.lbl_kind)
        top.addStretch(1)
        self.btn_collapse = QToolButton(self)
        self.btn_collapse.setObjectName("SecCollapse")
        self.btn_collapse.setText("«")
        self.btn_collapse.setToolTip(_t("nav.collapse", "收起"))
        self.btn_collapse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_collapse.setFixedSize(22, 22)
        self.btn_collapse.clicked.connect(self.collapseRequested.emit)
        top.addWidget(self.btn_collapse)
        v.addLayout(top)
        self.lbl_scope = QLabel("", self)
        self.lbl_scope.setObjectName("SecScope")
        v.addWidget(self.lbl_scope)
        self.search = QLineEdit(self)
        self.search.setObjectName("SecSearch")
        self.search.setPlaceholderText(_t("nav.search_project", "搜索项目…"))
        self.search.textChanged.connect(self._apply_filter)
        v.addWidget(self.search)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("background: transparent; border: none;")
        self.scroll.viewport().setStyleSheet("background: transparent;")
        self._list = QWidget()
        self._list.setStyleSheet("background: transparent;")
        self._lv = QVBoxLayout(self._list)
        self._lv.setContentsMargins(0, 0, 0, 0)
        self._lv.setSpacing(3)
        self._lv.addStretch(1)
        self.scroll.setWidget(self._list)
        v.addWidget(self.scroll, 1)

    def show_scope(self, scope_type: str, scope_key: str, projects: list[tuple[str, str]]) -> None:
        self._scope_type = scope_type
        self._scope_key = scope_key
        self._projects = list(projects)
        self.lbl_kind.setText(
            _t("nav.project_type", "项目类型")
            if scope_type == "project_type"
            else _t("nav.cost_owner", "成本经办人")
        )
        self.lbl_scope.setText(scope_key)
        self.search.clear()
        self._active = ""
        self._rebuild_list("")

    def retranslate(self) -> None:
        """Retranslate system chrome while preserving scope and project business values."""
        self.lbl_kind.setText(
            _t("nav.project_type", "项目类型")
            if self._scope_type == "project_type"
            else _t("nav.cost_owner", "成本经办人")
        )
        self.btn_collapse.setToolTip(_t("nav.collapse", "收起"))
        self.search.setPlaceholderText(_t("nav.search_project", "搜索项目…"))
        self._rebuild_list(self.search.text())

    def _rebuild_list(self, query: str) -> None:
        for b in self._buttons.values():
            b.setParent(None)
            b.deleteLater()
        self._buttons = {}
        while self._lv.count():
            it = self._lv.takeAt(0)
            w = it.widget()
            if w is not None:
                w.setParent(None)
        self._lv.addWidget(
            self._make_row(
                "__summary__",
                _ui_t("navigation.scope_summary", "{scope}汇总").format(
                    scope=self._scope_key
                ),
                "summary",
                summary=True,
            )
        )
        q = query.strip().casefold()
        for pid, name in self._projects:
            label = name or pid
            if q and q not in label.casefold() and q not in str(pid).casefold():
                continue
            self._lv.addWidget(self._make_row(pid, label, "project"))
        self._lv.addStretch(1)
        self._refresh_active()

    def _make_row(self, key: str, label: str, icon: str, *, summary: bool = False) -> QToolButton:
        btn = QToolButton(self._list)
        btn.setObjectName("SecSummary" if summary else "SecProject")
        btn.setProperty("active", "false")
        elided = self._fm.elidedText(label, Qt.TextElideMode.ElideRight, _AVAIL)
        btn.setText(elided)
        btn.setIcon(make_icon(icon, _ICON, 19))
        btn.setIconSize(QSize(19, 19))
        btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedHeight(36 if summary else 32)
        btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        btn.setToolTip(label)  # 悬停看原文(略缩展示)
        btn.clicked.connect(lambda _=False, k=key: self._on_row(k))
        self._buttons[key] = btn
        return btn

    def set_active_key(self, key: str) -> None:
        """恢复高亮(体验感#1: 展开侧边栏重开级联时, 高亮上次选中的汇总/项目行)。"""
        self._active = key
        self._refresh_active()

    def _on_row(self, key: str) -> None:
        self._active = key
        self._refresh_active()
        if key == "__summary__":
            self.summarySelected.emit()
        else:
            self.projectSelected.emit(key)

    def _refresh_active(self) -> None:
        for key, btn in self._buttons.items():
            btn.setProperty("active", "true" if key == self._active else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _apply_filter(self, text: str) -> None:
        self._rebuild_list(text)

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            #SecondarySidebar { background: #12151B; border: 1px solid #1F2533;
                                border-radius: 16px; }
            #SecondarySidebar QLabel { background: transparent; }
            #SecKind { color: #5C677A; font-size: 11px; font-weight: 600; letter-spacing: 1px; }
            #SecCollapse { border: none; background: transparent; color: #8A94A6;
                           font-size: 15px; border-radius: 11px; }
            #SecCollapse:hover { background: #20283A; color: #F4F7FB; }
            #SecScope { color: #F4F7FB; font-size: 17px; font-weight: 700; }
            #SecSearch { background: #1B2130; border: 1px solid #2A3346; border-radius: 9px;
                         padding: 6px 10px; color: #E7ECF3; font-size: 12.5px; }
            #SecSearch:focus { border: 1px solid #1FA052; }
            #SecSummary { border: none; background: transparent; color: #C3CCDA; text-align: left;
                          padding-left: 10px; border-radius: 10px; font-size: 13px; font-weight: 600; }
            #SecProject { border: none; background: transparent; color: #97A1B2; text-align: left;
                          padding-left: 10px; border-radius: 10px; font-size: 12.5px; }
            #SecSummary:hover, #SecProject:hover { background: #20283A; }
            #SecSummary[active="true"], #SecProject[active="true"] {
                          color: #FFFFFF; font-weight: 600;
                          background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #1FA052, stop:1 #16833E); }
            """
        )
