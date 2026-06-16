"""登录窗右侧「仿真数据看板 + 轻动效」装饰面板（大改造 Part1 Phase2）。

纯装饰：深色底（黑）+ 绿/白点缀（与「绿+黑+白」一致），漂浮几张仿真图表卡片，
轻微动效（折线/柱子随时间起伏、卡片缓慢浮动）。不含任何真实数据。

* 动效用单个 ``QTimer`` 以低频驱动一个相位值，``paintEvent`` 里按相位重算图形。
* ``PYTEST_CURRENT_TEST`` 下不启动定时器（测试零动画、零抖动）。
"""

from __future__ import annotations

import math
import os

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PyQt6.QtWidgets import QWidget

# 深色面板上的配色（黑底 + 绿/白点缀）。
_BG_TOP = QColor("#0B1220")
_BG_BOTTOM = QColor("#0A1A12")  # 底部带一点绿黑
_CARD = QColor(13, 21, 34, 170)  # 深色玻璃卡片（半透明，白字在任何背景上都可读）
_CARD_BORDER = QColor(255, 255, 255, 34)
_GREEN = QColor("#2FBF71")  # 深底上更亮的绿（点缀）
_GREEN_SOFT = QColor(47, 191, 113, 70)
_WHITE = QColor("#F4F7FB")
_MUTED = QColor(244, 247, 251, 150)


class SimulatedDashboardPanel(QWidget):
    """整屏登录窗的右半边：仿真数据看板 + 轻动效（装饰用）。"""

    def __init__(self, parent=None, *, brand: str = "CostFlow_X", tagline: str = ""):
        super().__init__(parent)
        self._brand = brand
        self._tagline = tagline or "全过程成本数据整理分析 · 全视角动态成本展示"
        self._phase = 0.0
        self.setMinimumWidth(420)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self._timer: QTimer | None = None
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            self._timer = QTimer(self)
            self._timer.setInterval(70)  # ~14fps，慢一些更沉稳（owner 要更慢）
            self._timer.timeout.connect(self._tick)
            self._timer.start()

    def _tick(self) -> None:
        self._phase += 0.020  # 步进减半 → 数字/折线/柱子流动更慢更优雅
        self.update()

    def closeEvent(self, event):  # type: ignore[override]
        if self._timer is not None:
            self._timer.stop()
        super().closeEvent(event)

    # ---- 绘制 -------------------------------------------------------------
    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()

        # 背景渐变 + 一团绿色辉光
        grad = QLinearGradient(0, 0, 0, h)
        grad.setColorAt(0.0, _BG_TOP)
        grad.setColorAt(1.0, _BG_BOTTOM)
        p.fillRect(self.rect(), QBrush(grad))
        glow = QRadialGradient(w * 0.72, h * 0.26, max(w, h) * 0.55)
        glow.setColorAt(0.0, QColor(47, 191, 113, 60))
        glow.setColorAt(1.0, QColor(47, 191, 113, 0))
        p.fillRect(self.rect(), QBrush(glow))

        # 品牌 + 标语（左上）
        p.setPen(_GREEN)
        p.setFont(QFont("Segoe UI", 11, QFont.Weight.DemiBold))
        p.drawText(QRectF(48, 44, w - 96, 22), Qt.AlignmentFlag.AlignLeft, "● COSTFLOW")
        p.setPen(_WHITE)
        p.setFont(QFont("Microsoft YaHei UI", 26, QFont.Weight.Bold))
        p.drawText(QRectF(46, 66, w - 92, 44), Qt.AlignmentFlag.AlignLeft, self._brand)
        p.setPen(_MUTED)
        p.setFont(QFont("Microsoft YaHei UI", 11))
        p.drawText(
            QRectF(48, 112, min(w - 96, 360), 48),
            int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap),
            self._tagline,
        )

        # 卡片随相位轻微上下浮动
        float1 = math.sin(self._phase) * 5
        float2 = math.sin(self._phase + 1.3) * 6

        # 动态数字：随相位轻微流动(看起来像实时跳动)
        dyn = 9_212_323 + int(math.sin(self._phase) * 5400)
        paid = 1_284_500 + int(math.sin(self._phase * 1.25 + 0.7) * 2300)
        delta = 6.2 + math.sin(self._phase * 0.7) * 0.4

        # 大卡片：动态成本 + 折线
        big = QRectF(48, h * 0.34 + float1, min(w - 130, 360), 168)
        self._draw_card(p, big)
        self._draw_card_title(p, big, "动态成本 · Dynamic Cost", f"${dyn:,}", f"{delta:.1f}%")
        self._draw_sparkline(p, QRectF(big.x() + 18, big.y() + 92, big.width() - 36, 58))

        # 小卡片：本月付款 + 柱子（与大卡片右下叠放）
        small = QRectF(big.right() - 96, big.bottom() - 40 + float2, 210, 150)
        if small.right() > w - 24:
            small.moveRight(w - 24)
        self._draw_card(p, small)
        self._draw_card_title(p, small, "本月付款 · Paid", f"${paid:,}", "")
        self._draw_bars(p, QRectF(small.x() + 16, small.y() + 78, small.width() - 32, 52))
        p.end()

    def _draw_card(self, p: QPainter, r: QRectF) -> None:
        path = QPainterPath()
        path.addRoundedRect(r, 16, 16)
        p.fillPath(path, QBrush(_CARD))
        # 用 strokePath 只描边、不填充——drawPath 会用「当前画刷」回填，易被上一步残留的
        # 白色画刷(折线末端亮点)误填成白卡片。
        p.strokePath(path, QPen(_CARD_BORDER, 1))

    def _draw_card_title(self, p: QPainter, r: QRectF, title: str, big: str, delta: str) -> None:
        p.setPen(_MUTED)
        p.setFont(QFont("Microsoft YaHei UI", 10))
        p.drawText(QRectF(r.x() + 18, r.y() + 14, r.width() - 36, 18), Qt.AlignmentFlag.AlignLeft, title)
        p.setPen(_WHITE)
        p.setFont(QFont("Segoe UI", 20, QFont.Weight.Bold))
        p.drawText(QRectF(r.x() + 18, r.y() + 34, r.width() - 36, 30), Qt.AlignmentFlag.AlignLeft, big)
        if delta:
            p.setPen(_GREEN)
            p.setFont(QFont("Segoe UI", 10, QFont.Weight.DemiBold))
            p.drawText(
                QRectF(r.x() + 18, r.y() + 64, r.width() - 36, 16),
                Qt.AlignmentFlag.AlignLeft,
                f"↑ {delta} 较上月",
            )

    def _draw_sparkline(self, p: QPainter, r: QRectF) -> None:
        n = 36
        pts = []
        for i in range(n):
            x = r.x() + r.width() * i / (n - 1)
            wave = 0.5 + 0.5 * math.sin(i * 0.5 + self._phase)
            trend = i / (n - 1) * 0.35  # 缓慢上升趋势
            y = r.bottom() - (0.18 + 0.55 * wave + trend) / 1.5 * r.height()
            pts.append(QPointF(x, y))
        # 填充区域
        area = QPainterPath()
        area.moveTo(QPointF(r.x(), r.bottom()))
        for pt in pts:
            area.lineTo(pt)
        area.lineTo(QPointF(r.right(), r.bottom()))
        area.closeSubpath()
        fill = QLinearGradient(0, r.y(), 0, r.bottom())
        fill.setColorAt(0.0, QColor(47, 191, 113, 90))
        fill.setColorAt(1.0, QColor(47, 191, 113, 0))
        p.fillPath(area, QBrush(fill))
        # 折线
        line = QPainterPath()
        line.moveTo(pts[0])
        for pt in pts[1:]:
            line.lineTo(pt)
        p.setPen(QPen(_GREEN, 2))
        p.drawPath(line)
        # 末端亮点
        p.setBrush(QBrush(_WHITE))
        p.setPen(QPen(_GREEN, 2))
        p.drawEllipse(pts[-1], 3.2, 3.2)

    def _draw_bars(self, p: QPainter, r: QRectF) -> None:
        m = 7
        gap = 7
        bw = (r.width() - gap * (m - 1)) / m
        for i in range(m):
            frac = 0.35 + 0.6 * (0.5 + 0.5 * math.sin(i * 0.9 + self._phase * 1.2))
            bh = r.height() * frac
            x = r.x() + i * (bw + gap)
            bar = QRectF(x, r.bottom() - bh, bw, bh)
            path = QPainterPath()
            path.addRoundedRect(bar, 3, 3)
            p.fillPath(path, QBrush(_GREEN_SOFT if i % 2 else _GREEN))
