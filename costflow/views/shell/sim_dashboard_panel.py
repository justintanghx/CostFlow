"""登录窗右侧「仿真数据看板 + 轻动效」装饰面板（大改造 Part1 Phase2 / Phase6 提速+轮播）。

纯装饰：深色底（黑）+ 绿/白点缀（与「绿+黑+白」一致）。右侧是一叠**自动轮播的仿真卡片**：
前排卡片每隔几秒滑出并退到后面，后面的卡片依次顶上来（景深堆叠 carousel），每张卡里有一个
随时间流动的迷你图（折线/柱/环形/进度）。数字随同一相位流动，和动效节奏匹配。

* 动效用单个 ``QTimer``（~30fps）驱动两个相位：``_phase`` 给迷你图流动、``_rot`` 给轮播推进。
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

from costflow.services.i18n import add_listener, remove_listener, t

# 深色面板上的配色（黑底 + 绿/白点缀）。
_BG_TOP = QColor("#0B1220")
_BG_BOTTOM = QColor("#0A1A12")  # 底部带一点绿黑
_CARD = QColor(15, 24, 38, 235)  # 深色玻璃卡片（近不透明，叠放时不互相透字）
_CARD_BORDER = QColor(255, 255, 255, 38)
_GREEN = QColor("#2FBF71")  # 深底上更亮的绿（点缀）
_GREEN_SOFT = QColor(47, 191, 113, 70)
_WHITE = QColor("#F4F7FB")
_MUTED = QColor(244, 247, 251, 150)

# 轮播卡片（标题翻译键 / 基准值 / 迷你图类型）。值在绘制时随相位轻微流动。
_CARDS = (
    ("login.dashboard.card.dynamic", 9_212_323, 5400, "$", "spark"),
    ("login.dashboard.card.monthly_payment", 1_284_500, 2300, "$", "bars"),
    ("login.dashboard.card.contracts", 128, 6, "", "progress"),
    ("login.dashboard.card.unit_cost", 421, 9, "$", "donut"),
    ("login.dashboard.card.cost_codes", 86, 4, "%", "dots"),
)

# 景深槽位 (dy, scale, opacity, dx)：0=前排(最大最实最低)，往后逐渐缩小/上移/变淡/右移。
_SLOTS = (
    (0.0, 1.00, 1.00, 0.0),
    (-36.0, 0.93, 0.52, 34.0),
    (-64.0, 0.86, 0.26, 58.0),
    (-86.0, 0.80, 0.0, 74.0),  # 最后一槽不可见 → 后排卡片由此淡入
)
_EXIT = (96.0, 0.98, 0.0, -18.0)  # 前排卡片滑出：下移 + 淡出


def _lerp(a, b, t: float):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(4))


class SimulatedDashboardPanel(QWidget):
    """整屏登录窗的右半边：仿真数据看板 + 自动轮播卡片（装饰用）。"""

    def __init__(self, parent=None, *, brand: str = "CostFlow_X"):
        super().__init__(parent)
        self._brand = brand
        self._tagline_key = "login.dashboard.tagline"
        self._phase = 0.0  # 迷你图流动相位
        self._rot = 0.0  # 轮播推进(整数部分=当前前排卡, 小数=过渡进度)
        self._i18n_listener = self.update
        self.destroyed.connect(lambda *_: remove_listener(self._i18n_listener))
        add_listener(self._i18n_listener)
        self.setMinimumWidth(420)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self._timer: QTimer | None = None
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            self._timer = QTimer(self)
            self._timer.setInterval(33)  # ~30fps，比之前(14fps)明显更顺滑(owner: 别墨迹)
            self._timer.timeout.connect(self._tick)
            self._timer.start()

    def _tick(self) -> None:
        self._phase += 0.085  # 迷你图/数字流动更快(owner: 提速 + 与动效匹配)
        self._rot += 1.0 / 88.0  # 每 ~2.9s 前排卡片轮换一张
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
        glow = QRadialGradient(w * 0.72, h * 0.24, max(w, h) * 0.55)
        glow.setColorAt(0.0, QColor(47, 191, 113, 64))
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
            t(self._tagline_key),
        )

        self._draw_carousel(p, w, h)
        self._draw_dots(p, w, h)
        p.end()

    # ---- 轮播 -------------------------------------------------------------
    def _draw_carousel(self, p: QPainter, w: int, h: int) -> None:
        n = len(_CARDS)
        front = int(math.floor(self._rot)) % n
        frac = self._rot - math.floor(self._rot)
        # 基准卡片矩形（居中偏下，给景深上移留空间）。
        cw = min(w - 130, 330)
        ch = 188
        base = QRectF((w - cw) / 2 + 20, h * 0.40, cw, ch)
        k = len(_SLOTS)
        for d in range(k - 1, -1, -1):  # 从后往前画(前排最后画=在最上层)
            ci = (front + d) % n
            if d == 0:
                dy, sc, op, dx = _lerp(_SLOTS[0], _EXIT, frac)
            else:
                dy, sc, op, dx = _lerp(_SLOTS[d], _SLOTS[d - 1], frac)
            if op <= 0.02:
                continue
            self._draw_card_at(p, base, dx, dy, sc, op, _CARDS[ci])

    def _draw_card_at(self, p, base: QRectF, dx, dy, scale, opacity, card) -> None:
        cx, cy = base.center().x(), base.center().y()
        p.save()
        p.setOpacity(max(0.0, min(1.0, opacity)))
        p.translate(cx + dx, cy + dy)
        p.scale(scale, scale)
        p.translate(-cx, -cy)
        r = QRectF(base)
        self._draw_card(p, r)
        title_key, baseval, amp, prefix, kind = card
        wobble = math.sin(self._phase) * amp
        val = int(baseval + wobble)
        if prefix == "$":
            big = f"${val:,}"
        elif prefix == "%":
            big = f"{val}.{abs(int(wobble)) % 10}%"
        else:
            big = f"{val:,}"
        delta = 4.0 + math.sin(self._phase * 0.7) * 1.6
        self._draw_card_title(p, r, t(title_key), big, f"{delta:.1f}%")
        viz = QRectF(r.x() + 18, r.y() + 96, r.width() - 36, 64)
        if kind == "spark":
            self._draw_sparkline(p, viz)
        elif kind == "bars":
            self._draw_bars(p, viz)
        elif kind == "progress":
            self._draw_progress(p, viz)
        elif kind == "donut":
            self._draw_donut(p, QRectF(r.right() - 92, r.y() + 92, 66, 66))
            self._draw_bars(p, QRectF(r.x() + 18, r.y() + 110, r.width() - 130, 50))
        elif kind == "dots":
            self._draw_dot_grid(p, viz)
        p.restore()

    def _draw_dots(self, p: QPainter, w: int, h: int) -> None:
        """底部页码小点（哪张卡在前排）。"""
        n = len(_CARDS)
        front = int(math.floor(self._rot)) % n
        total_w = n * 16
        x0 = (w - total_w) / 2 + 20
        y = h * 0.40 + 188 + 30
        for i in range(n):
            on = i == front
            p.setBrush(QBrush(_GREEN if on else QColor(255, 255, 255, 55)))
            p.setPen(Qt.PenStyle.NoPen)
            rr = 4.5 if on else 3.0
            p.drawEllipse(QPointF(x0 + i * 16, y), rr, rr)

    # ---- 卡片基元 ---------------------------------------------------------
    def _draw_card(self, p: QPainter, r: QRectF) -> None:
        path = QPainterPath()
        path.addRoundedRect(r, 16, 16)
        p.fillPath(path, QBrush(_CARD))
        # 用 strokePath 只描边、不填充——drawPath 会用「当前画刷」回填。
        p.strokePath(path, QPen(_CARD_BORDER, 1))

    def _draw_card_title(self, p: QPainter, r: QRectF, title: str, big: str, delta: str) -> None:
        p.setPen(_MUTED)
        p.setFont(QFont("Microsoft YaHei UI", 10))
        p.drawText(QRectF(r.x() + 18, r.y() + 14, r.width() - 36, 18), Qt.AlignmentFlag.AlignLeft, title)
        p.setPen(_WHITE)
        p.setFont(QFont("Segoe UI", 20, QFont.Weight.Bold))
        p.drawText(QRectF(r.x() + 18, r.y() + 36, r.width() - 36, 30), Qt.AlignmentFlag.AlignLeft, big)
        if delta:
            p.setPen(_GREEN)
            p.setFont(QFont("Segoe UI", 10, QFont.Weight.DemiBold))
            p.drawText(
                QRectF(r.x() + 18, r.y() + 66, r.width() - 36, 16),
                Qt.AlignmentFlag.AlignLeft,
                t("login.dashboard.delta_month").format(delta=delta),
            )

    def _draw_sparkline(self, p: QPainter, r: QRectF) -> None:
        n = 36
        pts = []
        for i in range(n):
            x = r.x() + r.width() * i / (n - 1)
            wave = 0.5 + 0.5 * math.sin(i * 0.5 + self._phase)
            trend = i / (n - 1) * 0.35
            y = r.bottom() - (0.18 + 0.55 * wave + trend) / 1.5 * r.height()
            pts.append(QPointF(x, y))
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
        line = QPainterPath()
        line.moveTo(pts[0])
        for pt in pts[1:]:
            line.lineTo(pt)
        p.setPen(QPen(_GREEN, 2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(line)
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

    def _draw_progress(self, p: QPainter, r: QRectF) -> None:
        """三条进度条（合同已签/在途/草拟随相位起伏）。"""
        label_keys = (
            "login.dashboard.contract.signed",
            "login.dashboard.contract.in_progress",
            "login.dashboard.contract.draft",
        )
        bar_h = 9
        gap = (r.height() - bar_h * 3) / 2
        for i in range(3):
            y = r.y() + i * (bar_h + gap)
            track = QRectF(r.x(), y, r.width(), bar_h)
            tp = QPainterPath()
            tp.addRoundedRect(track, bar_h / 2, bar_h / 2)
            p.fillPath(tp, QBrush(QColor(255, 255, 255, 28)))
            frac = 0.4 + 0.5 * (0.5 + 0.5 * math.sin(self._phase * 1.1 + i * 1.4))
            fillp = QPainterPath()
            fillp.addRoundedRect(QRectF(r.x(), y, r.width() * frac, bar_h), bar_h / 2, bar_h / 2)
            p.fillPath(fillp, QBrush(_GREEN if i == 0 else _GREEN_SOFT))
            p.setPen(_MUTED)
            p.setFont(QFont("Microsoft YaHei UI", 8))
            p.drawText(
                QRectF(r.x(), y - 12, 60, 12),
                Qt.AlignmentFlag.AlignLeft,
                t(label_keys[i]),
            )

    def _draw_donut(self, p: QPainter, r: QRectF) -> None:
        """环形进度（随相位填充）。"""
        p.setPen(QPen(QColor(255, 255, 255, 30), 7))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(r, 0, 360 * 16)
        frac = 0.55 + 0.35 * (0.5 + 0.5 * math.sin(self._phase * 0.9))
        p.setPen(QPen(_GREEN, 7))
        p.drawArc(r, 90 * 16, -int(360 * frac) * 16)
        p.setPen(_WHITE)
        p.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, f"{int(frac * 100)}%")

    def _draw_dot_grid(self, p: QPainter, r: QRectF) -> None:
        """小方块网格（科目占比热力，随相位明暗）。"""
        cols, rows = 12, 3
        cellw = r.width() / cols
        cellh = r.height() / rows
        for ry in range(rows):
            for cx in range(cols):
                t = 0.5 + 0.5 * math.sin(self._phase + cx * 0.5 + ry * 1.1)
                alpha = int(40 + 180 * t)
                sq = QRectF(
                    r.x() + cx * cellw + 1, r.y() + ry * cellh + 1, cellw - 3, cellh - 3
                )
                path = QPainterPath()
                path.addRoundedRect(sq, 2, 2)
                p.fillPath(path, QBrush(QColor(47, 191, 113, alpha)))
