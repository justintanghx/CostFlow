"""自定义深色「磨玻璃」顶栏（大改造 Part1 Phase6 视觉统一）。

owner 反馈: 原白色 ``QMenuBar`` 与深色侧边栏「一下子白」很割裂、不高级。改成与侧边栏同系的
**深色顶栏**: 每个菜单做成「图标 + 文字」按钮, 鼠标滑过有「药丸高亮淡入 + 内容轻微放大上浮」
的 Apple-dock 式动效; 右侧放语言切换 + 账户 + 软件信息。动作与 :func:`top_menu_bar.build_menus`
完全一致(同 action_id), 只是换了更克制高级的外观。

经 ``QMainWindow.setMenuWidget`` 装进主窗口顶部(替代 QMenuBar)。
"""

from __future__ import annotations

from PyQt6.QtCore import QEasingCurve, QRectF, QSize, Qt, QVariantAnimation
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter
from PyQt6.QtWidgets import QHBoxLayout, QMenu, QToolButton, QWidget

from costflow.views.shell import theme
from costflow.views.shell.sidebar_icons import avatar_icon_pixmap, make_icon
from costflow.views.shell.top_menu_bar import build_menus

# 与第一侧边栏同系的深色(见 primary_sidebar._Palette.dark)。
_BAR_BG = "#0F1115"
_BAR_BORDER = "#1B1F27"
_TXT = QColor("#C3CCDA")
_TXT_HOT = QColor("#FFFFFF")
_ICON = "#9AA6B8"
_ICON_HOT = "#FFFFFF"


def _t(key: str, default: str) -> str:
    try:
        from costflow.services.i18n import t

        return t(key, default)
    except Exception:
        return default


class _TopBarButton(QToolButton):
    """深色顶栏菜单按钮: 图标+文字, 悬停时药丸高亮淡入 + 内容放大上浮(自绘动效)。"""

    def __init__(self, label: str, icon_kind: str, parent=None):
        super().__init__(parent)
        self._label = label
        self._icon = make_icon(icon_kind, _ICON, 20).pixmap(QSize(20, 20))
        self._icon_hot = make_icon(icon_kind, _ICON_HOT, 20).pixmap(QSize(20, 20))
        self._hover = 0.0
        self._open = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        fm = QFontMetrics(QFont(theme.FONT_STACK.split(",")[0].strip('"'), 10))
        self.setFixedHeight(38)
        self.setMinimumWidth(20 + 8 + fm.horizontalAdvance(label) + 30)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)

    def _sync_width(self) -> None:
        fm = QFontMetrics(QFont(theme.FONT_STACK.split(",")[0].strip('"'), 10))
        self.setMinimumWidth(20 + 8 + fm.horizontalAdvance(self._label) + 30)

    def label(self) -> str:
        return self._label

    def set_label(self, label: str) -> None:
        self._label = label
        self._sync_width()
        self.update()

    def setMenu(self, menu: QMenu) -> None:  # type: ignore[override]
        super().setMenu(menu)
        menu.aboutToShow.connect(self._on_menu_show)
        menu.aboutToHide.connect(self._on_menu_hide)

    def _on_menu_show(self):
        self._open = True
        self.update()

    def _on_menu_hide(self):
        self._open = False
        self.update()

    def _on_anim(self, v):
        self._hover = float(v)
        self.update()

    def _animate_to(self, target: float):
        self._anim.stop()
        self._anim.setStartValue(self._hover)
        self._anim.setEndValue(target)
        self._anim.start()

    def enterEvent(self, e):  # type: ignore[override]
        self._animate_to(1.0)
        super().enterEvent(e)

    def leaveEvent(self, e):  # type: ignore[override]
        self._animate_to(0.0)
        super().leaveEvent(e)

    def paintEvent(self, e):  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        hov = self._hover
        lit = max(hov, 0.62 if self._open else 0.0)
        # 药丸高亮(磨玻璃感: 半透明白)
        if lit > 0.01:
            pill = QRectF(self.rect()).adjusted(3, 5, -3, -5)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, int(30 * lit)))
            p.drawRoundedRect(pill, 9, 9)
        # 内容(图标+文字)随悬停放大 + 轻微上浮(dock 感)
        icon = self._icon_hot if lit > 0.5 else self._icon
        txt_color = QColor(_TXT)
        txt_color.setRgbF(
            _TXT.redF() + (_TXT_HOT.redF() - _TXT.redF()) * lit,
            _TXT.greenF() + (_TXT_HOT.greenF() - _TXT.greenF()) * lit,
            _TXT.blueF() + (_TXT_HOT.blueF() - _TXT.blueF()) * lit,
        )
        fm = p.fontMetrics()
        font = QFont(theme.FONT_STACK.split(",")[0].strip('"'), 10)
        font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)
        fm = QFontMetrics(font)
        tw = fm.horizontalAdvance(self._label)
        gap = 7
        total = 20 + gap + tw
        cx, cy = self.width() / 2.0, self.height() / 2.0
        p.save()
        sc = 1.0 + 0.09 * hov
        p.translate(cx, cy - 2.0 * hov)
        p.scale(sc, sc)
        p.translate(-cx, -cy)
        x0 = cx - total / 2.0
        p.drawPixmap(int(x0), int(cy - 10), icon)
        p.setPen(txt_color)
        p.drawText(QRectF(x0 + 20 + gap, 0, tw + 4, self.height()), Qt.AlignmentFlag.AlignVCenter, self._label)
        p.restore()
        p.end()


def _apply_menu_style(menu: QMenu) -> None:
    menu.setObjectName("TopBarMenu")
    menu.setStyleSheet(
        f"""QMenu {{ background: {theme.SURFACE}; border: 1px solid {theme.LINE_STRONG};
             border-radius: 8px; padding: 5px; }}
            QMenu::item {{ padding: 6px 28px 6px 22px; border-radius: 5px; color: {theme.INK_BODY}; }}
            QMenu::item:selected {{ background: {theme.ACCENT_SOFT}; color: {theme.ACCENT}; }}
            QMenu::separator {{ height: 1px; background: {theme.LINE}; margin: 4px 6px; }}"""
    )


def _lang_toggle_label() -> str:
    from costflow.services.i18n import is_english

    return _t("common.lang_toggle_to_zh", "Chinese") if is_english() else _t(
        "common.lang_toggle_to_en", "EN"
    )


def build_top_bar(window) -> QWidget:
    """构建并返回主窗口顶部自定义深色顶栏(经 ``setMenuWidget`` 装入)。"""
    bar = QWidget(window)
    bar.setObjectName("ShellTopBar")
    bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    bar.setFixedHeight(48)
    # 磨玻璃感(owner): 顶部高光 + 竖向渐变 + 轻微半透明(Qt 无原生背景模糊, 用渐变+透明近似)。
    bar.setStyleSheet(
        f"""
        #ShellTopBar {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba(31,36,46,0.92), stop:0.5 rgba(20,24,31,0.90),
            stop:1 rgba(15,17,21,0.92));
            border-bottom: 1px solid {_BAR_BORDER}; }}
        #ShellTopBar QToolButton {{ border: none; background: transparent; color: #C3CCDA; }}
        #ShellTopBar #TopBarMenu {{ background: {theme.SURFACE}; }}
        """
    )
    h = QHBoxLayout(bar)
    h.setContentsMargins(10, 4, 10, 4)
    h.setSpacing(2)

    menu_buttons: list[_TopBarButton] = []
    for label, icon_kind, menu in build_menus(window, bar):
        btn = _TopBarButton(label, icon_kind, bar)
        if isinstance(menu, QMenu):
            _apply_menu_style(menu)
            btn.setMenu(menu)
        else:
            btn.setDefaultAction(menu)
        h.addWidget(btn)
        menu_buttons.append(btn)

    h.addStretch(1)

    # 语言切换(地球图标 + 目标语言)
    lang = _TopBarButton(_lang_toggle_label(), "globe", bar)
    lang.setProperty("costflow_action_id", "language.toggle")
    fn_lang = getattr(window, "_v2_toggle_language", None)
    if fn_lang is not None:
        lang.clicked.connect(lambda _=False, f=fn_lang: f())
    h.addWidget(lang)

    # 软件信息(复用已建按钮; 深色化以融入顶栏)
    info = getattr(window, "btn_info", None)
    if info is not None:
        info.setParent(bar)
        info.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,0.06); color: #E7ECF3; border: 1px solid "
            "rgba(255,255,255,0.10); border-radius: 9px; padding: 5px 12px; } "
            "QPushButton:hover { background: rgba(255,255,255,0.14); }"
        )
        info.setCursor(Qt.CursorShape.PointingHandCursor)
        h.addWidget(info)

    # 账户 → 圆形头像图标(owner: 右上角账户改头像); 点击仍弹账户菜单(InstantPopup)。
    acct = getattr(window, "_v2_account_btn", None)
    if acct is not None:
        acct.setParent(bar)
        acct.setText("")
        acct.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        acct.setIcon(QIcon(avatar_icon_pixmap(32)))
        acct.setIconSize(QSize(32, 32))
        acct.setFixedHeight(40)
        acct.setMinimumWidth(40)
        acct.setMaximumWidth(180)
        acct.setCursor(Qt.CursorShape.PointingHandCursor)
        acct.setStyleSheet(
            "QToolButton { border: none; background: transparent; color: #E7ECF3; border-radius: 20px; } "
            "QToolButton:hover { background: rgba(255,255,255,0.12); } "
            "QToolButton::menu-indicator { width: 0px; image: none; }"
        )
        h.addWidget(acct)

    def _retranslate() -> None:
        for btn, (label, _icon_kind, menu) in zip(
            menu_buttons,
            build_menus(window, bar),
            strict=True,
        ):
            old_menu = btn.menu() or btn.defaultAction()
            btn.set_label(label)
            if isinstance(menu, QMenu):
                _apply_menu_style(menu)
                btn.setMenu(menu)
            else:
                btn.setDefaultAction(menu)
            if old_menu is not None and old_menu is not menu:
                old_menu.deleteLater()
        lang.set_label(_lang_toggle_label())

    refresh_user = getattr(window, "_nav_refresh_user", None)
    if callable(refresh_user):
        refresh_user()

    bar._menu_buttons = menu_buttons  # type: ignore[attr-defined]
    bar._lang_button = lang  # type: ignore[attr-defined]
    bar.retranslate = _retranslate  # type: ignore[attr-defined]
    return bar
