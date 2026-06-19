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
_BAR_HOVER_COLOR = "#2E5597"  # 鼠标悬停柱高亮(req#17)
_LINE_COLOR = "#ED7D31"


def _bar_index_at(xdata, n_bars: int, width: float = 0.6):
    """鼠标 x(数据坐标)落在第几根柱上 → 返回索引, 不在任何柱上返回 None(req#17 hover 命中)。

    柱画在整数位 i, 宽 ``width`` → 柱 i 覆盖 ``[i-width/2, i+width/2]``。纯函数, 可单测。"""
    if xdata is None or n_bars <= 0:
        return None
    half = width / 2.0
    i = int(round(xdata))
    if 0 <= i < n_bars and abs(xdata - i) <= half:
        return i
    return None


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


def _build_payment_figure(timeline: MonthlyPaymentTimeline, granularity: str):
    """构建付款柱状+折线 matplotlib Figure(与界面同款绘图; 供 Qt 控件与导出 PNG 共用)。

    返回 ``(fig, ax, bars, months, totals)``; 缺 matplotlib → ``(None, None, None, [], [])``。
    本函数**只造 Figure、不绑后端**(Qt 控件与离屏 PNG 各自装自己的画布)。"""
    from ..services.i18n import t

    months, totals = monthly_totals(timeline)
    period_label = t(f"gran.{granularity}", GRANULARITY_LABELS.get(granularity, "月"))
    try:
        import matplotlib
        from matplotlib.figure import Figure
    except Exception as e:  # pragma: no cover - 仅在未装 matplotlib 时
        log.info("matplotlib 不可用, 付款视角图表降级: %s", e)
        return None, None, None, [], []
    matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    matplotlib.rcParams["axes.unicode_minus"] = False
    fig = Figure(figsize=(7, 2.6), dpi=96)
    ax = fig.add_subplot(111)
    x = list(range(len(months)))
    bars = None
    if months:
        bars = ax.bar(
            x,
            totals,
            color=_BAR_COLOR,
            width=0.6,
            label=t("wd.payment.chart_legend_bar").format(p=period_label),
        )
        ax.plot(
            x,
            totals,
            color=_LINE_COLOR,
            marker="o",
            linewidth=1.6,
            label=t("wd.payment.chart_legend_line"),
        )
        ax.set_xticks(x)
        ax.set_xticklabels(months, rotation=45, ha="right", fontsize=8)
        ax.legend(fontsize=8, loc="upper left")
    ax.set_title(t("wd.payment.chart_title").format(p=period_label), fontsize=10)
    ax.grid(axis="y", linestyle=":", alpha=0.4)
    fig.tight_layout()
    return fig, ax, bars, months, totals


def payment_chart_png(
    timeline: MonthlyPaymentTimeline, granularity: str = "month", dpi: int = 150
) -> bytes | None:
    """把付款柱状+折线图渲染成 **PNG bytes**(供导出嵌入 Excel, 所见即所得同款图)。

    离屏(Agg 画布), 不依赖 Qt; 缺 matplotlib / 无月份数据 → ``None``。owner 2026-06-19: 付款视角
    的图是「重中之重」, 导出必须带上。"""
    fig, _ax, _bars, months, _totals = _build_payment_figure(timeline, granularity)
    if fig is None or not months:
        return None
    try:
        import io

        from matplotlib.backends.backend_agg import FigureCanvasAgg

        FigureCanvasAgg(fig)  # 给离屏 figure 装 Agg 画布(不动全局后端, 不影响界面的 QtAgg 图)
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=dpi, bbox_inches="tight")
        return buf.getvalue()
    except Exception as e:  # noqa: BLE001 — 渲染失败不应毁掉整个导出
        log.info("付款图表导出 PNG 失败: %s", e)
        return None


def payment_chart_widget(
    timeline: MonthlyPaymentTimeline,
    parent: QWidget | None = None,
    granularity: str = "month",
) -> QWidget:
    """柱状+折线图控件; 缺 matplotlib 时降级为提示标签。

    ``granularity`` 决定标题/图例文案(按月/周/半月/季度支付额), 切粒度时图随表一起更新。
    """
    try:
        import matplotlib

        matplotlib.use("QtAgg")
        from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
    except Exception as e:  # pragma: no cover - 仅在未装 matplotlib 时走到
        log.info("matplotlib 不可用, 付款视角图表降级: %s", e)
        lbl = QLabel("图表需要 matplotlib —— 请运行: pip install matplotlib", parent)
        lbl.setStyleSheet("color:#9aa0a6; padding:12px;")
        return lbl

    fig, ax, bars, months, totals = _build_payment_figure(timeline, granularity)
    if fig is None:
        lbl = QLabel("图表需要 matplotlib —— 请运行: pip install matplotlib", parent)
        lbl.setStyleSheet("color:#9aa0a6; padding:12px;")
        return lbl
    canvas = FigureCanvasQTAgg(fig)

    # req#17: 鼠标悬停柱状高亮 + 浮标显示该周期金额(纯展示, 失败不崩)。
    if bars is not None:
        annot = ax.annotate(
            "",
            xy=(0, 0),
            xytext=(0, 12),
            textcoords="offset points",
            ha="center",
            fontsize=8,
            bbox={"boxstyle": "round,pad=0.3", "fc": "#FFF6D5", "ec": "#C9A227", "alpha": 0.95},
        )
        annot.set_visible(False)
        state = {"hot": None}

        def _on_move(event):
            try:
                if event.inaxes is not ax:
                    idx = None
                else:
                    idx = _bar_index_at(event.xdata, len(months))
                if idx == state["hot"]:
                    return
                # 复位旧高亮。
                if state["hot"] is not None:
                    bars[state["hot"]].set_color(_BAR_COLOR)
                state["hot"] = idx
                if idx is None:
                    annot.set_visible(False)
                else:
                    bars[idx].set_color(_BAR_HOVER_COLOR)
                    annot.xy = (idx, totals[idx])
                    annot.set_text(f"{months[idx]}\n${totals[idx]:,.2f}")
                    annot.set_visible(True)
                canvas.draw_idle()
            except Exception:  # pragma: no cover — 交互异常不应影响展示
                pass

        canvas.mpl_connect("motion_notify_event", _on_move)
    return canvas
