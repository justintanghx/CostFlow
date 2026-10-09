"""成本报告图表渲染 —— 大改造III D-M2c。

把聚合数据画成图, 用 matplotlib **Agg**(无界面)后端存成 PNG → base64 data URI 字符串, 直接嵌进
报告 HTML 的 ``<img src="data:image/png;base64,...">``。这样**单一来源 HTML** = app 内预览 = PDF =
Word 三处零差异(决策 7)。缺 matplotlib 时各函数返回空串(报告优雅省略该图, 绝不崩)。

四图(决策 27/28):
- ``pie_png``                    费用类别构成(预算或已发生饼图)
- ``bar_budget_vs_dynamic_png``  本次 动态 vs 预算(一级科目, 双柱)
- ``bar_current_vs_previous_png`` 本次 vs 上次拍照 动态(一级科目, 双柱)
- ``history_png``                历次拍照 动态柱 + 折线 + 预算横线(柱超线 = 超预算)
"""

from __future__ import annotations

import base64
import io
import logging

from costflow.services.i18n import current_language, t_for_language

log = logging.getLogger(__name__)

_BUDGET = "#4472C4"  # 预算蓝
_DYNAMIC = "#ED7D31"  # 动态橙
_PREV = "#A5A5A5"  # 上次灰
_OVER = "#C62828"  # 超预算红
_PIE = ["#4472C4", "#ED7D31", "#70AD47", "#FFC000", "#9E480E", "#636363"]


def _new_figure(figsize):
    """配置好中文字体的 Agg Figure; 缺 matplotlib 返回 None(调用方降级为空串)。"""
    try:
        import matplotlib

        matplotlib.use("Agg")
        from matplotlib.figure import Figure

        matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
        matplotlib.rcParams["axes.unicode_minus"] = False
        return Figure(figsize=figsize, dpi=96)
    except Exception as e:  # pragma: no cover - 仅未装 matplotlib 时
        log.info("matplotlib 不可用, 报告图表降级: %s", e)
        return None


def _to_data_uri(fig) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    buf.seek(0)
    return "data:image/png;base64," + base64.b64encode(buf.read()).decode("ascii")


def _label(l1_agg: dict, l1: str) -> str:
    rec = (l1_agg or {}).get(l1) or {}
    return str(rec.get("desc") or l1)


def _fmt_amount(v: float) -> str:
    """柱顶金额标注: 美元紧凑式(K/M/B), 短不挡图(条17; 全美制单位·美元)。"""
    v = float(v or 0.0)
    a = abs(v)
    if a >= 1e9:
        return f"${v / 1e9:.2f}B"
    if a >= 1e6:
        return f"${v / 1e6:.2f}M"
    if a >= 1e3:
        return f"${v / 1e3:.1f}K"
    return f"${v:.0f}"


def _lang(language: str | None) -> str:
    return language or current_language()


def _tr(key: str, language: str | None, default: str) -> str:
    return t_for_language(key, _lang(language), default)


def _bar_value_labels(ax, xs, values, *, color="#202124") -> None:
    """在每根柱顶标注金额(条17: 让看报告的人一眼知道每期金额)。"""
    vals = [float(v or 0.0) for v in (values or [])]
    if not vals:
        return
    off = (max(vals) or 0.0) * 0.02
    for x, v in zip(xs, vals, strict=False):
        ax.text(x, v + off, _fmt_amount(v), ha="center", va="bottom", fontsize=7, color=color)


def pie_png(
    category_amounts: dict, title: str | None = None, *, language: str | None = None
) -> str:
    """按费用类别饼图; 全 0/空 → 空串。条9: 标题可定制(预算饼传"预算按费用类别构成")。"""
    items = [
        (k, float(v or 0.0)) for k, v in (category_amounts or {}).items() if float(v or 0.0) > 0
    ]
    if not items:
        return ""
    fig = _new_figure((4.2, 3.2))
    if fig is None:
        return ""
    ax = fig.add_subplot(111)
    labels = [k for k, _ in items]
    values = [v for _, v in items]
    ax.pie(
        values,
        labels=labels,
        autopct="%1.1f%%",
        colors=_PIE[: len(items)],
        textprops={"fontsize": 8},
    )
    ax.set_title(title or _tr('report.text.fee_category_composition', language, '费用类别构成'), fontsize=10)
    return _to_data_uri(fig)


def bar_budget_vs_dynamic_png(l1_agg: dict, *, language: str | None = None) -> str:
    """本次 动态 vs 预算(一级科目双柱); 空 → 空串。"""
    keys = sorted(l1_agg or {})
    if not keys:
        return ""
    fig = _new_figure((6.6, 3.0))
    if fig is None:
        return ""
    ax = fig.add_subplot(111)
    budgets = [float((l1_agg[k] or {}).get("budget", 0.0) or 0.0) for k in keys]
    dynamics = [float((l1_agg[k] or {}).get("dynamic", 0.0) or 0.0) for k in keys]
    x = list(range(len(keys)))
    w = 0.38
    ax.bar([i - w / 2 for i in x], budgets, width=w, color=_BUDGET, label=_tr('report.text.budget', language, '预算'))
    ax.bar(
        [i + w / 2 for i in x],
        dynamics,
        width=w,
        color=_DYNAMIC,
        label=_tr('report.text.dynamic_cost', language, '动态成本'),
    )
    ax.set_xticks(x)
    ax.set_xticklabels([_label(l1_agg, k) for k in keys], rotation=45, ha="right", fontsize=8)
    ax.legend(fontsize=8)
    ax.set_title(_tr('report.text.current_dynamic_cost_vs_budget_l1_subjects', language, '本次动态成本 vs 预算（一级科目）'), fontsize=10)
    ax.grid(axis="y", linestyle=":", alpha=0.4)
    return _to_data_uri(fig)


def bar_current_vs_previous_png(
    l1_now: dict, l1_prev: dict, *, language: str | None = None
) -> str:
    """本次 vs 上次拍照 动态(一级科目双柱); 两侧并集; 空 → 空串。"""
    keys = sorted(set(l1_now or {}) | set(l1_prev or {}))
    if not keys:
        return ""
    fig = _new_figure((6.6, 3.0))
    if fig is None:
        return ""
    ax = fig.add_subplot(111)

    def _dyn(agg, k):
        return float((agg or {}).get(k, {}).get("dynamic", 0.0) or 0.0)

    now = [_dyn(l1_now, k) for k in keys]
    prev = [_dyn(l1_prev, k) for k in keys]
    x = list(range(len(keys)))
    w = 0.38
    ax.bar(
        [i - w / 2 for i in x],
        prev,
        width=w,
        color=_PREV,
        label=_tr('report.text.previous_snapshot', language, '上次拍照'),
    )
    ax.bar(
        [i + w / 2 for i in x],
        now,
        width=w,
        color=_DYNAMIC,
        label=_tr('report.text.current_snapshot', language, '本次拍照'),
    )
    labels = [_label(l1_now, k) if k in (l1_now or {}) else _label(l1_prev, k) for k in keys]
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=45, ha="right", fontsize=8)
    ax.legend(fontsize=8)
    ax.set_title(_tr('report.text.current_vs_previous_snapshot_dynamic_cost_l1_subjects', language, '本次 vs 上次拍照 动态成本（一级科目）'), fontsize=10)
    ax.grid(axis="y", linestyle=":", alpha=0.4)
    return _to_data_uri(fig)


def history_png(series: dict, *, language: str | None = None) -> str:
    """历次拍照动态柱 + 折线 + 预算横线; 柱超线标红(超预算)。空 → 空串。"""
    labels = list((series or {}).get("labels") or [])
    dynamics = list((series or {}).get("dynamics") or [])
    if not labels or not dynamics:
        return ""
    budget_line = float((series or {}).get("budget_line", 0.0) or 0.0)
    fig = _new_figure((6.6, 3.0))
    if fig is None:
        return ""
    ax = fig.add_subplot(111)
    x = list(range(len(labels)))
    colors = [_OVER if (budget_line and d > budget_line) else _DYNAMIC for d in dynamics]
    ax.bar(x, dynamics, color=colors, width=0.6, label=_tr('report.text.dynamic_cost', language, '动态成本'))
    ax.plot(
        x,
        dynamics,
        color="#264478",
        marker="o",
        linewidth=1.6,
        label=_tr('report.text.dynamic_trend', language, '动态趋势'),
    )
    if budget_line:
        ax.axhline(
            budget_line,
            color=_BUDGET,
            linestyle="--",
            linewidth=1.6,
            label=_tr('report.text.budget', language, '预算'),
        )
    # 条17: 留出柱顶空间再标金额, 避免数字被画布上沿裁掉。
    ymax = max(dynamics + ([budget_line] if budget_line else [])) or 1.0
    ax.set_ylim(0, ymax * 1.22)
    _bar_value_labels(ax, x, dynamics)
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=45, ha="right", fontsize=8)
    ax.legend(fontsize=8, loc="upper left")
    ax.set_title(_tr('report.text.dynamic_cost_across_snapshots_bars_above_the_budget_line_are_over_budget', language, '历次拍照动态成本（柱超预算线 = 超支）'), fontsize=10)
    ax.grid(axis="y", linestyle=":", alpha=0.4)
    return _to_data_uri(fig)
