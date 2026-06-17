"""成本汇总 顶部「指标卡条」（大改造 Part1 Phase6，参考 owner 给的 FreshCart 顶部卡片）。

一排等宽白色圆角卡片，每张：左侧一道彩色强调条 + 小标题(柔和灰) + 大数值(墨黑粗体)。
数值由控制器从 **合计行(footer) 口径** 取（单一可信来源，和表格底部合计一致，不另算财务）。
纯展示 widget，只负责「怎么显示」；取什么数在 ``_v2_update_metric_strip``。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from costflow.views.shell import theme


class _Card(QFrame):
    def __init__(self, label: str, value: str, accent: str, parent=None):
        super().__init__(parent)
        self.setObjectName("MetricCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            f"""
            #MetricCard {{ background: {theme.SURFACE}; border: 1px solid {theme.LINE};
                           border-radius: 12px; }}
            #MetricCard #MCAccent {{ background: {accent}; border-radius: 2px; }}
            #MetricCard #MCLabel {{ color: {theme.INK_MUTED}; font-size: 12px; background: transparent; }}
            #MetricCard #MCValue {{ color: {theme.INK}; font-size: 19px; font-weight: 700;
                                    background: transparent; }}
            """
        )
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 10, 14, 10)
        h.setSpacing(11)
        accent_bar = QWidget(self)
        accent_bar.setObjectName("MCAccent")
        accent_bar.setFixedWidth(4)
        h.addWidget(accent_bar)
        box = QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(3)
        self.lbl = QLabel(label, self)
        self.lbl.setObjectName("MCLabel")
        self.val = QLabel(value, self)
        self.val.setObjectName("MCValue")
        box.addWidget(self.lbl)
        box.addWidget(self.val)
        h.addLayout(box, 1)


class MetricCardStrip(QWidget):
    """一排指标卡。``set_cards([(label, value, accent), ...])`` 重建。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("MetricCardStrip")
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(0, 0, 0, 2)
        self._row.setSpacing(10)
        self._cards: list[_Card] = []

    def set_cards(self, cards) -> None:
        while self._row.count():
            it = self._row.takeAt(0)
            w = it.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._cards = []
        for label, value, accent in cards:
            c = _Card(str(label), str(value), str(accent), self)
            self._row.addWidget(c, 1)
            self._cards.append(c)
