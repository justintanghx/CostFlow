"""左侧主导航侧边栏（大改造 Part1 Phase3）。

可收起的图标栏（默认收起=只显图标；展开=图标+文字）。6 个主项：
成本汇总 / 项目信息 / 项目预算 / 动态成本 / 指标分析 / 科目释义。

* 5 个直达项点击 → ``primaryActivated(view_mode)``（控制器据此走全局视角）。
* 「动态成本」是可展开分支 → 内联露出「项目类型 / 成本经办人」；点其一发
  ``dynamicBranchRequested(scope_type)``（Phase4 接二级侧边栏 + 窄菜单）。

纯视图，不含业务逻辑。配色走 :mod:`costflow.views.shell.theme` 令牌；支持
浅色 / 深色两版（owner 在 Phase3 二选一）。
"""

from __future__ import annotations

from PyQt6.QtCore import QEasingCurve, QVariantAnimation, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from costflow.views.shell import theme
from costflow.views.shell.sidebar_icons import chevron, make_icon

COLLAPSED_W = 60
EXPANDED_W = 212
_ROW_H = 42

# (mode_value, 中文默认label, icon_kind, i18n_key)
PRIMARY_ITEMS = (
    ("cost_summary", "成本汇总", "summary", "view.cost_summary"),
    ("project_info", "项目信息", "project", "view.project_info"),
    ("project_budget", "项目预算", "budget", "view.project_budget"),
    ("__dynamic__", "动态成本", "dynamic", "nav.dynamic_cost"),
    ("metrics", "指标分析", "metrics", "view.metrics"),
    ("cost_code_dict", "科目释义", "dict", "view.cost_code_dict"),
)
DYNAMIC_CHILDREN = (
    ("project_type", "项目类型", "type", "nav.project_type"),
    ("cost_owner", "成本经办人", "owner", "nav.cost_owner"),
)


def _t(key: str, default: str) -> str:
    try:
        from costflow.services.i18n import t

        return t(key, default)
    except Exception:
        return default


class _Palette:
    """浅色 / 深色两版侧边栏配色（均在「绿+黑+白」体系内）。"""

    def __init__(self, dark: bool):
        if dark:
            self.bg = "#131C2E"
            self.border = "#1F2B43"
            self.text = "#C7D2E0"
            self.text_muted = "#8293A8"
            self.icon = "#8293A8"
            self.hover = "#1C2841"
            self.active_bg = "#16351F"
            self.active_text = "#34D27B"
            self.active_icon = "#34D27B"
        else:
            self.bg = theme.SURFACE
            self.border = theme.LINE
            self.text = theme.INK_BODY
            self.text_muted = theme.INK_MUTED
            self.icon = "#6B7888"
            self.hover = theme.HOVER
            self.active_bg = theme.ACCENT_SOFT
            self.active_text = theme.ACCENT
            self.active_icon = theme.ACCENT


class PrimarySidebar(QWidget):
    primaryActivated = pyqtSignal(str)  # view_mode
    dynamicBranchRequested = pyqtSignal(str)  # 'project_type' | 'cost_owner'
    collapsedChanged = pyqtSignal(bool)

    def __init__(self, parent=None, *, dark: bool = False, collapsed: bool = True):
        super().__init__(parent)
        self.setObjectName("PrimarySidebar")
        self._dark = dark
        self._pal = _Palette(dark)
        self._collapsed = collapsed
        self._active_key = ""  # 当前高亮的 mode/branch key
        self._dynamic_open = False
        self._buttons: dict[str, QToolButton] = {}
        self._icon_kind: dict[str, str] = {}
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.setFixedWidth(COLLAPSED_W if collapsed else EXPANDED_W)
        self._build()
        self._apply_style()
        self._sync_labels()

    # ---- 构建 -------------------------------------------------------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 10, 8, 10)
        root.setSpacing(4)

        # 顶部：折叠/展开按钮（汉堡）
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        self.btn_toggle = QToolButton(self)
        self.btn_toggle.setObjectName("NavToggle")
        self.btn_toggle.setText("☰")
        self.btn_toggle.setCursor(self.cursor())
        self.btn_toggle.clicked.connect(self.toggle)
        self.btn_toggle.setFixedHeight(_ROW_H - 6)
        top.addWidget(self.btn_toggle)
        top.addStretch(1)
        root.addLayout(top)

        sep = QFrame(self)
        sep.setObjectName("NavSep")
        sep.setFixedHeight(1)
        root.addWidget(sep)
        root.addSpacing(4)

        # 主项
        for mode_value, label, kind, key in PRIMARY_ITEMS:
            btn = self._make_item(mode_value, label, kind, key)
            root.addWidget(btn)
            if mode_value == "__dynamic__":
                # 动态成本的两个子项（项目类型 / 成本经办人），默认隐藏，缩进
                self._dynamic_child_btns = []
                for ck_mode, clabel, ckind, ckey in DYNAMIC_CHILDREN:
                    cbtn = self._make_item(f"branch:{ck_mode}", clabel, ckind, ckey, child=True)
                    cbtn.setVisible(False)
                    root.addWidget(cbtn)
                    self._dynamic_child_btns.append(cbtn)
        root.addStretch(1)

    def _make_item(
        self, key: str, label: str, kind: str, i18n_key: str, *, child: bool = False
    ) -> QToolButton:
        btn = QToolButton(self)
        btn.setObjectName("NavChild" if child else "NavItem")
        btn.setProperty("i18nKey", i18n_key)
        btn.setProperty("navKey", key)
        btn.setCheckable(False)
        btn.setFixedHeight(_ROW_H - (6 if child else 0))
        btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._icon_kind[key] = kind
        btn.clicked.connect(lambda _=False, k=key: self._on_item_clicked(k))
        self._buttons[key] = btn
        return btn

    # ---- 交互 -------------------------------------------------------------
    def _on_item_clicked(self, key: str) -> None:
        if key == "__dynamic__":
            if self._collapsed:
                self.set_collapsed(False)
            self._dynamic_open = not self._dynamic_open
            for b in getattr(self, "_dynamic_child_btns", []):
                b.setVisible(self._dynamic_open and not self._collapsed)
            self._refresh_active_styles()
            return
        if key.startswith("branch:"):
            scope_type = key.split(":", 1)[1]
            self.set_active(key)
            self.dynamicBranchRequested.emit(scope_type)
            return
        # 普通视角项（全局）
        self.set_active(key)
        self.primaryActivated.emit(key)

    def set_active(self, key: str) -> None:
        self._active_key = key
        self._refresh_active_styles()

    def toggle(self) -> None:
        self.set_collapsed(not self._collapsed)

    def set_collapsed(self, collapsed: bool) -> None:
        if collapsed == self._collapsed:
            return
        self._collapsed = collapsed
        if collapsed:
            self._dynamic_open = False
            for b in getattr(self, "_dynamic_child_btns", []):
                b.setVisible(False)
        self._animate_width(COLLAPSED_W if collapsed else EXPANDED_W)
        self._sync_labels()
        self.collapsedChanged.emit(collapsed)

    def _animate_width(self, target: int) -> None:
        anim = QVariantAnimation(self)
        anim.setStartValue(self.width())
        anim.setEndValue(target)
        anim.setDuration(150)
        anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        anim.valueChanged.connect(lambda v: self.setFixedWidth(int(v)))
        anim.start(QVariantAnimation.DeletionPolicy.DeleteWhenStopped)
        self._anim = anim

    # ---- 外观 -------------------------------------------------------------
    def _sync_labels(self) -> None:
        """收起=只显图标居中；展开=图标+文字。"""
        from PyQt6.QtCore import Qt

        style = (
            Qt.ToolButtonStyle.ToolButtonIconOnly
            if self._collapsed
            else Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        for key, btn in self._buttons.items():
            btn.setToolButtonStyle(style)
            full = self._default_label(key)  # 中文默认 + i18n
            btn.setText("" if self._collapsed else full)
            btn.setToolTip(full)  # 收起态悬停可见完整名
        self.btn_toggle.setToolTip(_t("nav.expand" if self._collapsed else "nav.collapse", "展开/收起"))
        self._refresh_icons()

    def _default_label(self, key: str) -> str:
        for mode_value, label, _kind, i18n_key in PRIMARY_ITEMS:
            if mode_value == key:
                return _t(i18n_key, label)
        for ck_mode, clabel, _ckind, ckey in DYNAMIC_CHILDREN:
            if f"branch:{ck_mode}" == key:
                return _t(ckey, clabel)
        return ""

    def _refresh_icons(self) -> None:
        for key, btn in self._buttons.items():
            kind = self._icon_kind.get(key, "")
            active = key == self._active_key
            color = self._pal.active_icon if active else self._pal.icon
            btn.setIcon(make_icon(kind, color, 22))
            from PyQt6.QtCore import QSize

            btn.setIconSize(QSize(22, 22))

    def _refresh_active_styles(self) -> None:
        for key, btn in self._buttons.items():
            active = key == self._active_key
            btn.setProperty("active", "true" if active else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self._refresh_icons()

    def _apply_style(self) -> None:
        pal = self._pal
        self.setStyleSheet(
            f"""
            #PrimarySidebar {{ background: {pal.bg}; border-right: 1px solid {pal.border}; }}
            #NavSep {{ background: {pal.border}; border: none; }}
            #NavToggle {{ border: none; background: transparent; color: {pal.text_muted};
                          font-size: 18px; border-radius: 8px; padding: 0 8px; }}
            #NavToggle:hover {{ background: {pal.hover}; color: {pal.text}; }}
            #NavItem, #NavChild {{ border: none; background: transparent; color: {pal.text};
                          text-align: left; padding-left: 10px; border-radius: 8px;
                          font-size: 13px; }}
            #NavChild {{ color: {pal.text_muted}; padding-left: 26px; font-size: 12px; }}
            #NavItem:hover, #NavChild:hover {{ background: {pal.hover}; }}
            #NavItem[active="true"], #NavChild[active="true"] {{
                          background: {pal.active_bg}; color: {pal.active_text};
                          border-left: 3px solid {pal.active_text}; font-weight: 600; }}
            """
        )

    # ---- 公开 -------------------------------------------------------------
    def set_dark(self, dark: bool) -> None:
        self._dark = dark
        self._pal = _Palette(dark)
        self._apply_style()
        self._refresh_active_styles()

    def is_collapsed(self) -> bool:
        return self._collapsed

    def retranslate(self) -> None:
        self._sync_labels()
