"""整屏左右分栏登录窗（大改造 Part1 Phase2）。

左 = 复用的 :class:`costflow.views.cloud_login_dialog.LoginForm`（登录表单，
认证逻辑全在 form 里）；右 = :class:`SimulatedDashboardPanel`（仿真看板 + 轻动效）。

是一个 ``QDialog``，由 :func:`costflow.views.cloud_login_dialog.run_login_gate`
``exec()`` 弹出；登录成功 / 离线进入时 form 发 ``submitted`` → 本窗 ``accept()``。
``offline_login`` 转发自 form，供 ``run_login_gate`` 判断走在线还是离线会话。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QGuiApplication
from PyQt6.QtWidgets import (
    QDialog,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)

from costflow.views.cloud_login_dialog import LoginForm
from costflow.views.shell.sim_dashboard_panel import SimulatedDashboardPanel


class LoginWindow(QDialog):
    """整屏登录窗：左 = 登录表单，右 = 仿真数据看板（同 app 大小、左右分栏）。"""

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self.setObjectName("LoginWindow")
        self.setWindowTitle("CostFlow_X")
        # 左白右深: 左侧白底承托漂浮的白色表单卡片, 与右侧深色看板形成对比(owner 要的「对比感」)。
        self.setStyleSheet("#LoginWindow, #LoginLeft { background: #FFFFFF; }")
        self.setMinimumSize(900, 560)
        self._resize_to_screen()

        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)

        # 左：白底面板，表单垂直水平居中
        left = QWidget(self)
        left.setObjectName("LoginLeft")
        left.setMinimumWidth(440)
        left.setMaximumWidth(560)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(24, 24, 24, 24)
        lv.addStretch(1)
        self.form = LoginForm(client, left)
        self.form.submitted.connect(self.accept)
        # 卡片柔和投影 → 白底上漂浮的高级感（浅色阴影）
        shadow = QGraphicsDropShadowEffect(self.form)
        shadow.setBlurRadius(40)
        shadow.setColor(QColor(20, 30, 50, 60))
        shadow.setOffset(0, 10)
        self.form.setGraphicsEffect(shadow)
        lv.addWidget(self.form, 0, Qt.AlignmentFlag.AlignHCenter)
        lv.addStretch(1)
        h.addWidget(left, 0)

        # 右：仿真看板（占满剩余宽度）
        brand, tagline = _brand_and_tagline()
        self._panel = SimulatedDashboardPanel(self, brand=brand, tagline=tagline)
        h.addWidget(self._panel, 1)

    @property
    def offline_login(self) -> bool:
        return self.form.offline_login

    @property
    def session_result(self) -> dict[str, object] | None:
        return self.form.session_result

    def reject(self) -> None:
        self.form.cancel_login()
        super().reject()

    def closeEvent(self, event) -> None:
        self.form.cancel_login()
        super().closeEvent(event)

    def _resize_to_screen(self) -> None:
        """开成与软件界面相称的大尺寸，并居中（不超过当前屏幕可用区）。"""
        try:
            scr = QGuiApplication.primaryScreen()
            avail = scr.availableGeometry() if scr is not None else None
            if avail is not None:
                w = min(1160, int(avail.width() * 0.82))
                ht = min(720, int(avail.height() * 0.86))
                self.resize(w, ht)
                self.move(
                    avail.x() + (avail.width() - w) // 2,
                    avail.y() + (avail.height() - ht) // 2,
                )
                return
        except Exception:
            pass
        self.resize(1160, 720)


def _brand_and_tagline() -> tuple[str, str]:
    """品牌名 + 当前语言的标语（取自 about_content；失败给安全默认）。"""
    brand, tagline = "CostFlow_X", ""
    try:
        from costflow import about_content as ac

        brand = getattr(ac, "APP_NAME", brand)
        zh = getattr(ac, "ZH", {}) or {}
        en = getattr(ac, "EN", {}) or {}
        is_en = False
        try:
            from costflow.services import i18n

            is_en = bool(i18n.is_english())
        except Exception:
            is_en = False
        tagline = (en.get("tagline") if is_en else zh.get("tagline")) or ""
    except Exception:
        pass
    return brand, tagline
