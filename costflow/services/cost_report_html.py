"""成本报告 HTML 渲染 —— 大改造III D。

单一来源 HTML(预览 = 导出零差异): app 内 QTextBrowser 预览, 后续(D-M3)同一 HTML → PDF/Word。
``render_snapshot_summary_html`` = D-M1c 基础单快照版; ``render_dynamic_report_html`` = D-M2d
完整企业版式(封面 + 多项目[汇总+各项目] × 五节[项目信息/成本总览/动态对比/上期对比/成本预警] +
关键明细 + 嵌饼图/三柱线图)。纯函数、可测、无 Qt 依赖; 图经 cost_report_charts 嵌 base64 PNG。
"""

from __future__ import annotations

from .cost_report_charts import (
    bar_budget_vs_dynamic_png,
    bar_current_vs_previous_png,
    history_png,
    pie_png,
)
from .cost_report_data import (
    _fmt_ts,
    aggregate_by_fee_category,
    aggregate_by_l1,
    large_deviation_rows,
    snapshot_history_series,
)
from .cost_snapshot import compare_snapshots, snapshot_overrun_rows

# 标准企业配色(决策20)。
_NAVY = "#1A3A6C"
_RED = "#C62828"
_GREEN = "#2e7d32"
_GREY = "#5f6368"
_HEAD_BG = "#DCE7F7"


def _money(x) -> str:
    try:
        return f"{float(x or 0.0):,.2f}"
    except (TypeError, ValueError):
        return "0.00"


def _esc(s) -> str:
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def render_snapshot_summary_html(snapshot: dict) -> str:
    """单快照「动态成本报告」基础版 HTML。

    含: 标题(项目/拍照时间/拍照人) + 合计(预算/已发生/动态) + 成本预警(动态>预算标红) + 逐码表。
    """
    snap = snapshot or {}
    totals = snap.get("totals") or {}
    codes = snap.get("codes") or []
    overruns = snapshot_overrun_rows(snap)
    over_codes = {r["code"] for r in overruns}

    head = f"""
    <h2 style="color:{_NAVY}; margin-bottom:2px;">成本报告 · {_esc(snap.get("project_name"))}</h2>
    <p style="color:{_GREY}; margin-top:0;">
      拍照人：{_esc(snap.get("author")) or "—"}　预算版本：{_esc(snap.get("budget_version_id")) or "—"}
    </p>
    <table cellspacing="0" cellpadding="6" style="border-collapse:collapse; margin:8px 0;">
      <tr style="background:{_NAVY}; color:#fff;">
        <th align="left">合计</th><th align="right">预算</th><th align="right">已发生</th><th align="right">动态成本</th>
      </tr>
      <tr>
        <td>项目合计</td>
        <td align="right">{_money(totals.get("budget"))}</td>
        <td align="right">{_money(totals.get("incurred"))}</td>
        <td align="right">{_money(totals.get("dynamic"))}</td>
      </tr>
    </table>
    """

    if overruns:
        rows = "".join(
            f"<tr><td>{_esc(r['code'])}</td><td>{_esc(r['desc'])}</td>"
            f"<td align='right'>{_money(r['budget'])}</td>"
            f"<td align='right'>{_money(r['dynamic'])}</td>"
            f"<td align='right' style='color:{_RED};'>{_money(r['overrun'])}</td></tr>"
            for r in overruns
        )
        warn = f"""
        <h3 style="color:{_RED};">⚠ 成本预警（动态成本超预算 {len(overruns)} 项）</h3>
        <table cellspacing="0" cellpadding="6" style="border-collapse:collapse; margin:6px 0;">
          <tr style="background:#FDECEA; color:{_RED};">
            <th align="left">Cost Code</th><th align="left">科目</th>
            <th align="right">预算</th><th align="right">动态成本</th><th align="right">超支</th>
          </tr>{rows}
        </table>
        """
    else:
        warn = "<p style='color:#2e7d32;'>✓ 无科目超预算。</p>"

    code_rows = "".join(
        f'<tr style="{"background:#FDECEA;" if c.get("code") in over_codes else ""}">'
        f"<td>{_esc(c.get('code'))}</td><td>{_esc(c.get('desc'))}</td>"
        f"<td align='right'>{_money(c.get('budget'))}</td>"
        f"<td align='right'>{_money(c.get('incurred'))}</td>"
        f"<td align='right'>{_money(c.get('dynamic'))}</td></tr>"
        for c in codes
    )
    detail = f"""
    <h3 style="color:{_NAVY};">逐科目明细</h3>
    <table cellspacing="0" cellpadding="5" style="border-collapse:collapse; margin:6px 0;">
      <tr style="background:#DCE7F7; color:{_NAVY};">
        <th align="left">Cost Code</th><th align="left">科目中文描述</th>
        <th align="right">预算</th><th align="right">已发生</th><th align="right">动态成本</th>
      </tr>{code_rows}
    </table>
    """
    return f"<div style='font-family:Microsoft YaHei, sans-serif;'>{head}{warn}{detail}</div>"


# ---------------------------------------------------------------------------
# D-M2d 完整企业版式报告
# ---------------------------------------------------------------------------

_AREA_FIELDS = [
    ("building_area", "建筑面积"),
    ("living_area", "生活面积"),
    ("main_floor_1_area", "一层建筑面积"),
    ("exterior_wall_area", "外墙面积"),
    ("plot_area", "地块面积"),
]


def _img(uri: str, alt: str = "") -> str:
    return (
        f'<img src="{uri}" alt="{_esc(alt)}" style="max-width:680px; margin:8px 0;"/>'
        if uri
        else ""
    )


def _h3(text: str, color: str = _NAVY) -> str:
    return f"<h3 style='color:{color}; border-left:4px solid {color}; padding-left:8px; margin:14px 0 4px;'>{_esc(text)}</h3>"


def _info_section(snap: dict) -> str:
    info = snap.get("project_info") or {}
    rows = [
        ("拍照人", _esc(snap.get("author")) or "—"),
        ("拍照时间", _esc(_fmt_ts(snap.get("captured_at"))) or "—"),
        ("预算版本", _esc(snap.get("budget_version_id")) or "—"),
    ]
    for field, label in _AREA_FIELDS:
        if info.get(field):
            rows.append((label, _money(info.get(field))))
    cells = "".join(
        f"<tr><td style='color:{_GREY};'>{k}</td><td align='right'>{v}</td></tr>" for k, v in rows
    )
    return _h3("项目信息") + (
        f"<table cellspacing='0' cellpadding='5' style='border-collapse:collapse;'>{cells}</table>"
    )


def _overview_section(totals: dict, pie_uri: str) -> str:
    table = f"""
    <table cellspacing="0" cellpadding="6" style="border-collapse:collapse; margin:6px 0;">
      <tr style="background:{_NAVY}; color:#fff;">
        <th align="left">合计</th><th align="right">预算</th><th align="right">已发生</th><th align="right">动态成本</th>
      </tr>
      <tr><td>项目合计</td>
        <td align="right">{_money(totals.get("budget"))}</td>
        <td align="right">{_money(totals.get("incurred"))}</td>
        <td align="right"><b>{_money(totals.get("dynamic"))}</b></td>
      </tr>
    </table>"""
    return _h3("成本总览") + table + _img(pie_uri, "费用类别构成")


def _l1_table(l1_agg: dict) -> str:
    rows = ""
    for k in sorted(l1_agg or {}):
        rec = l1_agg[k]
        dev = round((rec.get("dynamic", 0.0) or 0.0) - (rec.get("budget", 0.0) or 0.0), 2)
        color = _RED if dev > 0 else (_GREEN if dev < 0 else "#000")
        rows += (
            f"<tr><td>{_esc(rec.get('desc') or k)}</td>"
            f"<td align='right'>{_money(rec.get('budget'))}</td>"
            f"<td align='right'>{_money(rec.get('dynamic'))}</td>"
            f"<td align='right' style='color:{color};'>{_money(dev)}</td></tr>"
        )
    return f"""
    <table cellspacing="0" cellpadding="5" style="border-collapse:collapse; margin:6px 0;">
      <tr style="background:{_HEAD_BG}; color:{_NAVY};">
        <th align="left">一级科目</th><th align="right">预算</th>
        <th align="right">动态成本</th><th align="right">偏差</th>
      </tr>{rows}
    </table>"""


def _dynamic_section(l1_agg: dict, bar_uri: str) -> str:
    return _h3("动态成本 vs 预算（一级科目）") + _l1_table(l1_agg) + _img(bar_uri, "动态vs预算")


def _prev_section(cmp: dict, bar_uri: str) -> str:
    if not cmp.get("has_previous"):
        return _h3("上期对比") + "<p style='color:#9aa0a6;'>本次为首次拍照，暂无上期对比。</p>"
    t = cmp.get("totals") or {}
    delta = t.get("delta", 0.0) or 0.0
    color = _RED if delta > 0 else (_GREEN if delta < 0 else "#000")
    table = f"""
    <table cellspacing="0" cellpadding="6" style="border-collapse:collapse; margin:6px 0;">
      <tr style="background:{_HEAD_BG}; color:{_NAVY};">
        <th align="left">动态成本</th><th align="right">上次拍照</th>
        <th align="right">本次拍照</th><th align="right">增减</th>
      </tr>
      <tr><td>合计</td>
        <td align="right">{_money(t.get("dynamic_prev"))}</td>
        <td align="right">{_money(t.get("dynamic_now"))}</td>
        <td align="right" style="color:{color};">{_money(delta)}</td>
      </tr>
    </table>"""
    return _h3("上期对比") + table + _img(bar_uri, "本次vs上次")


def _warn_section(overruns: list) -> str:
    if not overruns:
        return _h3("成本预警", _GREEN) + "<p style='color:#2e7d32;'>✓ 无科目超预算。</p>"
    rows = "".join(
        f"<tr><td>{_esc(r['code'])}</td><td>{_esc(r['desc'])}</td>"
        f"<td align='right'>{_money(r['budget'])}</td>"
        f"<td align='right'>{_money(r['dynamic'])}</td>"
        f"<td align='right' style='color:{_RED};'><b>{_money(r['overrun'])}</b></td></tr>"
        for r in overruns
    )
    return _h3(f"⚠ 成本预警（超预算 {len(overruns)} 项）", _RED) + (
        f"<table cellspacing='0' cellpadding='5' style='border-collapse:collapse; margin:6px 0;'>"
        f"<tr style='background:#FDECEA; color:{_RED};'>"
        f"<th align='left'>Cost Code</th><th align='left'>科目</th>"
        f"<th align='right'>预算</th><th align='right'>动态成本</th><th align='right'>超支</th>"
        f"</tr>{rows}</table>"
    )


def _detail_section(devs: list) -> str:
    if not devs:
        return ""
    rows = ""
    for r in devs:
        dev = r["deviation"]
        color = _RED if dev > 0 else _GREEN
        rows += (
            f"<tr><td>{_esc(r['code'])}</td><td>{_esc(r['desc'])}</td>"
            f"<td align='right'>{_money(r['budget'])}</td>"
            f"<td align='right'>{_money(r['dynamic'])}</td>"
            f"<td align='right' style='color:{color};'>{_money(dev)}</td></tr>"
        )
    return _h3("关键明细（偏差最大）") + (
        f"<table cellspacing='0' cellpadding='5' style='border-collapse:collapse; margin:6px 0;'>"
        f"<tr style='background:{_HEAD_BG}; color:{_NAVY};'>"
        f"<th align='left'>Cost Code</th><th align='left'>科目</th>"
        f"<th align='right'>预算</th><th align='right'>动态成本</th><th align='right'>偏差</th>"
        f"</tr>{rows}</table>"
    )


def _project_block(proj: dict) -> str:
    snap = proj.get("snapshot") or {}
    prev = proj.get("previous")
    desc_by_l1 = proj.get("desc_by_l1") or {}
    l1_now = aggregate_by_l1(snap, desc_by_l1)
    l1_prev = aggregate_by_l1(prev, desc_by_l1) if prev else {}
    cmp = compare_snapshots(snap, prev)
    series = snapshot_history_series(proj.get("history") or [])
    header = (
        f"<h2 style='color:{_NAVY}; border-bottom:2px solid {_NAVY}; padding-bottom:3px;'>"
        f"项目报告 · {_esc(snap.get('project_name'))}</h2>"
    )
    return (
        header
        + _info_section(snap)
        + _overview_section(snap.get("totals") or {}, pie_png(aggregate_by_fee_category(snap)))
        + _dynamic_section(l1_now, bar_budget_vs_dynamic_png(l1_now))
        + _prev_section(cmp, bar_current_vs_previous_png(l1_now, l1_prev))
        + _warn_section(snapshot_overrun_rows(snap))
        + _detail_section(large_deviation_rows(snap, top_n=10))
        + _h3("历次拍照趋势")
        + (
            _img(history_png(series), "历次趋势")
            or "<p style='color:#9aa0a6;'>仅一次拍照，暂无趋势。</p>"
        )
    )


def _multi_summary(projects: list) -> str:
    rows = ""
    tot_b = tot_d = 0.0
    for proj in projects:
        snap = proj.get("snapshot") or {}
        t = snap.get("totals") or {}
        b = t.get("budget", 0.0) or 0.0
        d = t.get("dynamic", 0.0) or 0.0
        tot_b += b
        tot_d += d
        over = f"color:{_RED};" if d > b else ""
        rows += (
            f"<tr><td>{_esc(snap.get('project_name'))}</td>"
            f"<td align='right'>{_money(b)}</td>"
            f"<td align='right' style='{over}'>{_money(d)}</td></tr>"
        )
    over_t = f"color:{_RED};" if tot_d > tot_b else ""
    return _h3("多项目汇总") + (
        f"<table cellspacing='0' cellpadding='6' style='border-collapse:collapse; margin:6px 0;'>"
        f"<tr style='background:{_NAVY}; color:#fff;'>"
        f"<th align='left'>项目</th><th align='right'>预算</th><th align='right'>动态成本</th></tr>"
        f"{rows}"
        f"<tr style='font-weight:bold; border-top:2px solid {_NAVY};'><td>合计</td>"
        f"<td align='right'>{_money(tot_b)}</td>"
        f"<td align='right' style='{over_t}'>{_money(tot_d)}</td></tr>"
        f"</table>"
    )


def render_dynamic_report_html(report: dict) -> str:
    """完整动态成本报告 HTML（决策 26–29）。

    ``report`` = ``{title, generated_by, generated_at, projects:[{snapshot, previous, history,
    desc_by_l1}]}``。单项目 = projects 长度 1; 多项目自动加「多项目汇总」节(决策 29)。每项目含
    项目信息/成本总览(饼图)/动态对比(图a)/上期对比(图b)/成本预警/关键明细/历次趋势(图c)。
    """
    report = report or {}
    projects = report.get("projects") or []
    cover = (
        f"<h1 style='color:{_NAVY}; margin-bottom:2px;'>{_esc(report.get('title') or '成本报告')}</h1>"
        f"<p style='color:{_GREY}; margin-top:0;'>编制人：{_esc(report.get('generated_by')) or '—'}　"
        f"生成时间：{_esc(report.get('generated_at')) or '—'}</p>"
    )
    body = [cover]
    if len(projects) > 1:
        body.append(_multi_summary(projects))
    for proj in projects:
        body.append(_project_block(proj))
    if not projects:
        body.append("<p style='color:#9aa0a6;'>没有可生成报告的项目。</p>")
    return (
        "<div style='font-family:Microsoft YaHei, sans-serif; color:#202124; max-width:720px;'>"
        + "".join(body)
        + "</div>"
    )


# ---------------------------------------------------------------------------
# D-M4 成本后评估（预算 + 历次拍照全程演变，决策 31）
# ---------------------------------------------------------------------------


def _settle_table(l1_agg: dict) -> str:
    """决算对比表: 逐一级科目 预算/实际(最新动态)/偏差/偏差率 + 合计行。"""
    rows = ""
    tot_b = tot_d = 0.0
    for k in sorted(l1_agg or {}):
        rec = l1_agg[k]
        b = rec.get("budget", 0.0) or 0.0
        d = rec.get("dynamic", 0.0) or 0.0
        tot_b += b
        tot_d += d
        dev = round(d - b, 2)
        rate = f"{(dev / b * 100):+.1f}%" if b else "—"
        color = _RED if dev > 0 else (_GREEN if dev < 0 else "#000")
        rows += (
            f"<tr><td>{_esc(rec.get('desc') or k)}</td>"
            f"<td align='right'>{_money(b)}</td><td align='right'>{_money(d)}</td>"
            f"<td align='right' style='color:{color};'>{_money(dev)}</td>"
            f"<td align='right' style='color:{color};'>{rate}</td></tr>"
        )
    tot_dev = round(tot_d - tot_b, 2)
    tot_rate = f"{(tot_dev / tot_b * 100):+.1f}%" if tot_b else "—"
    tot_color = _RED if tot_dev > 0 else (_GREEN if tot_dev < 0 else "#000")
    return (
        f"<table cellspacing='0' cellpadding='5' style='border-collapse:collapse; margin:6px 0;'>"
        f"<tr style='background:{_HEAD_BG}; color:{_NAVY};'>"
        f"<th align='left'>一级科目</th><th align='right'>预算</th><th align='right'>实际（动态）</th>"
        f"<th align='right'>偏差</th><th align='right'>偏差率</th></tr>{rows}"
        f"<tr style='font-weight:bold; border-top:2px solid {_NAVY};'><td>合计</td>"
        f"<td align='right'>{_money(tot_b)}</td><td align='right'>{_money(tot_d)}</td>"
        f"<td align='right' style='color:{tot_color};'>{_money(tot_dev)}</td>"
        f"<td align='right' style='color:{tot_color};'>{tot_rate}</td></tr></table>"
    )


def _auto_comment(snap: dict, series: dict) -> str:
    """规则化自动点评(无 AI, 决策 22/31): 总体超支/结余% + 最大超支科目 + 历次趋势。"""
    totals = snap.get("totals") or {}
    budget = totals.get("budget", 0.0) or 0.0
    dynamic = totals.get("dynamic", 0.0) or 0.0
    parts = []
    if budget:
        dev = dynamic - budget
        pct = abs(dev / budget * 100)
        verb = "超支" if dev > 0 else ("结余" if dev < 0 else "持平")
        parts.append(
            f"项目动态成本 {_money(dynamic)}，较预算 {_money(budget)} {verb} {_money(abs(dev))}（{pct:.1f}%）。"
        )
    else:
        parts.append(f"项目动态成本 {_money(dynamic)}（暂无预算对比基准）。")
    overruns = snapshot_overrun_rows(snap)
    if overruns:
        t = overruns[0]
        parts.append(
            f"超支最大科目：{_esc(t['code'])} {_esc(t['desc'])}（超支 {_money(t['overrun'])}）。"
        )
    dyns = series.get("dynamics") or []
    if len(dyns) >= 2:
        first, last = dyns[0], dyns[-1]
        tr = "上升" if last > first else ("下降" if last < first else "持平")
        parts.append(
            f"历次拍照动态成本从 {_money(first)} {tr}到 {_money(last)}（共 {len(dyns)} 次拍照）。"
        )
    return " ".join(parts)


def _post_project_block(proj: dict) -> str:
    snap = proj.get("snapshot") or {}
    l1 = aggregate_by_l1(snap, proj.get("desc_by_l1") or {})
    series = snapshot_history_series(proj.get("history") or [])
    header = (
        f"<h2 style='color:{_NAVY}; border-bottom:2px solid {_NAVY}; padding-bottom:3px;'>"
        f"成本后评估 · {_esc(snap.get('project_name'))}</h2>"
    )
    return (
        header
        + _h3("决算对比（预算 vs 最新动态）")
        + _settle_table(l1)
        + _h3("历次拍照成本演变")
        + (
            _img(history_png(series), "历次演变")
            or "<p style='color:#9aa0a6;'>仅一次拍照，暂无演变趋势。</p>"
        )
        + _h3("评估点评")
        + f"<p style='line-height:1.7;'>{_esc(_auto_comment(snap, series))}</p>"
    )


def render_post_eval_html(report: dict) -> str:
    """成本后评估 HTML（决策 31）：预算 vs 最新动态决算对比 + 历次拍照全程演变 + 自动点评。

    入参同 ``render_dynamic_report_html``（共用 ``report`` 结构）。多项目自动加汇总节。
    """
    report = report or {}
    projects = report.get("projects") or []
    cover = (
        f"<h1 style='color:{_NAVY}; margin-bottom:2px;'>成本后评估</h1>"
        f"<p style='color:{_GREY}; margin-top:0;'>编制人：{_esc(report.get('generated_by')) or '—'}　"
        f"生成时间：{_esc(report.get('generated_at')) or '—'}</p>"
    )
    body = [cover]
    if len(projects) > 1:
        body.append(_multi_summary(projects))
    for proj in projects:
        body.append(_post_project_block(proj))
    if not projects:
        body.append("<p style='color:#9aa0a6;'>没有可评估的项目。</p>")
    return (
        "<div style='font-family:Microsoft YaHei, sans-serif; color:#202124; max-width:720px;'>"
        + "".join(body)
        + "</div>"
    )
