"""数据区画布（大改造 Part1 Phase3c premium）。

承载浮起白卡片的浅灰画布。**在自身 paintEvent 里手绘卡片柔和阴影**（多层渐隐圆角矩形），
不对网格用 QGraphicsDropShadowEffect（那会把表格 viewport 渲成位图、破坏冻结列）。
卡片(子控件)随后在阴影之上正常渲染。
"""

from __future__ import annotations

from math import ceil

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPixmap
from PyQt6.QtWidgets import QWidget

from costflow.views.shell import theme


class CanvasArea(QWidget):
    """浅灰画布 + 卡片柔和阴影。``set_card`` 指定要在其后绘阴影的卡片子控件。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("DataColCanvas")
        self._card: QWidget | None = None
        self._backdrop = None
        self._backdrop_key = None
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)

    def set_card(self, card: QWidget) -> None:
        self._card = card
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        card = self._card
        target = QPainter(self)
        if card is None or not card.isVisible():
            target.fillRect(self.rect(), QColor(theme.CANVAS))
            target.end()
            return
        g = card.geometry()
        ratio = self.devicePixelRatioF()
        key = (self.size(), g, ratio, theme.CANVAS, theme.CARD_RADIUS)
        if key != self._backdrop_key:
            backdrop = QPixmap(ceil(self.width() * ratio), ceil(self.height() * ratio))
            backdrop.setDevicePixelRatio(ratio)
            backdrop.fill(QColor(theme.CANVAS))
            p = QPainter(backdrop)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setPen(Qt.PenStyle.NoPen)
            layers = 16
            for i in range(1, layers + 1):
                alpha = int(16 * (1 - i / (layers + 1)) ** 1.4)
                if alpha <= 0:
                    continue
                col = QColor(18, 26, 44, alpha)
                p.setBrush(col)
                r = QRectF(
                    g.x() - i,
                    g.y() - i + 4,  # 略向下偏, 阴影落在卡片下方更自然
                    g.width() + 2 * i,
                    g.height() + 2 * i,
                )
                p.drawRoundedRect(r, theme.CARD_RADIUS + i, theme.CARD_RADIUS + i)
            p.end()
            self._backdrop, self._backdrop_key = backdrop, key
        target.drawPixmap(0, 0, self._backdrop)
        target.end()
