"""付款视角柱状+折线图 —— 大改造III C1c。

横轴 = 项目按月时间轴, 纵轴 = 每月支付额(该月所有 Cost Code 计入动态的叶子之和); 柱状 = 每月额,
折线 = 月间波动。用 matplotlib 画到 Qt 控件; 若环境未装 matplotlib 则优雅降级为一行提示标签,
绝不崩。matplotlib 已列入 requirements.txt。
"""

from __future__ import annotations

import logging

from PyQt6.QtWidgets import QLabel, QWidget

from ..services.payment_timeline import GRANULARITY_LABELS, MonthlyPaymentTimeline

log = logging.getLogger(__name__)

_BAR_COLOR = "#4472C4"
_LINE_COLOR = "#ED7D31"


def monthly_totals(timeline: MonthlyPaymentTimeline) -> tuple[list[str], list[float]]:
    """每月支付总额(横轴月份 + 纵轴金额); 各月 = 该月所有 Cost Code 之和。"""
    months = list(timeline.months)
    totals = []
    for m in months:
        s = 0.0
        for mmap in timeline.by_code.values():
            s += float(mmap.get(m, 0.0) or 0.0)
        totals.append(round(s, 2))
    return months, totals


def payment_chart_widget(
    timeline: MonthlyPaymentTimeline,
    parent: QWidget | None = None,
    granularity: str = "month",
) -> QWidget:
    """柱状+折线图控件; 缺 matplotlib 时降级为提示标签。

    ``granularity`` 决定标题/图例文案(按月/周/半月/季度支付额), 切粒度时图随表一起更新。
    """
    months, totals = monthly_totals(timeline)
    period_label = GRANULARITY_LABELS.get(granularity, "月")
    try:
        import matplotlib

        matplotlib.use("QtAgg")
        from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
        from matplotlib.figure import Figure
    except Exception as e:  # pragma: no cover - 仅在未装 matplotlib 时走到
        log.info("matplotlib 不可用, 付款视角图表降级: %s", e)
        lbl = QLabel("图表需要 matplotlib —— 请运行: pip install matplotlib", parent)
        lbl.setStyleSheet("color:#9aa0a6; padding:12px;")
        return lbl

    matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    matplotlib.rcParams["axes.unicode_minus"] = False
    fig = Figure(figsize=(7, 2.6), dpi=96)
    ax = fig.add_subplot(111)
    x = list(range(len(months)))
    if months:
        ax.bar(x, totals, color=_BAR_COLOR, width=0.6, label=f"每{period_label}支付额")
        ax.plot(x, totals, color=_LINE_COLOR, marker="o", linewidth=1.6, label="波动")
        ax.set_xticks(x)
        ax.set_xticklabels(months, rotation=45, ha="right", fontsize=8)
        ax.legend(fontsize=8, loc="upper left")
    ax.set_title(f"按{period_label}支付额", fontsize=10)
    ax.grid(axis="y", linestyle=":", alpha=0.4)
    fig.tight_layout()
    return FigureCanvasQTAgg(fig)
