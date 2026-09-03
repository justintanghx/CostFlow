"""成本报告 HTML 渲染 —— 大改造III D。

单一来源 HTML(预览 = 导出零差异): app 内 QTextBrowser 预览, 后续(D-M3)同一 HTML → PDF/Word。
``render_snapshot_summary_html`` = D-M1c 基础单快照版; ``render_dynamic_report_html`` = D-M2d
完整企业版式(封面 + 多项目[汇总+各项目] × 五节[项目信息/成本总览/动态对比/上期对比/成本预警] +
关键明细 + 嵌饼图/三柱线图)。纯函数、可测、无 Qt 依赖; 图经 cost_report_charts 嵌 base64 PNG。
"""

from __future__ import annotations

from costflow import ui_colors
from costflow.services.i18n import current_language, t_for_language

from ..cost_logic import FEE_CATEGORIES, fee_category_translation_key
from .cost_report_charts import (
    bar_budget_vs_dynamic_png,
    bar_current_vs_previous_png,
    history_png,
    pie_png,
)
from .cost_report_data import (
    _f,
    _fmt_ts,
    aggregate_budget_by_fee_category,
    aggregate_by_l1,
    aggregate_incurred_by_fee_category,
    budget_exec_ratio,
    code_hierarchy_rows,
    l1_detail_rows,
    large_deviation_rows,
    snapshot_history_series,
    total_dynamic,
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


def _lang(language: str | None) -> str:
    return language or current_language()


def _tr(key: str, language: str | None, default: str) -> str:
    return t_for_language(key, _lang(language), default)


def _txt(key: str, language: str | None, default: str | None = None) -> str:
    return t_for_language(key, _lang(language), default)


def _cost_code_html(
    code: object,
    combined_by_code: dict | None = None,
    fallback_description: object = "",
) -> str:
    """Render one visible Cost Code with its English description or yellow fallback."""

    raw = str(code or "").strip()
    if not raw:
        return ""
    candidate = str(
        (combined_by_code or {}).get(raw) or fallback_description or ""
    ).strip()
    english = (
        candidate[len(raw) :].strip()
        if candidate and (candidate == raw or candidate.startswith(f"{raw} "))
        else candidate
    )
    matched = bool(english and any(ch.isascii() and ch.isalpha() for ch in english))
    display = f"{raw} {english}" if matched else raw
    escaped = _esc(display)
    if matched:
        return escaped
    return (
        f"<span style='background:{ui_colors.RECOGNITION_UNMATCHED};'>"
        f"{escaped}</span>"
    )


def render_snapshot_summary_html(
    snapshot: dict,
    *,
    language: str | None = None,
    combined_by_code: dict | None = None,
) -> str:
    """单快照「动态成本报告」基础版 HTML。

    含: 标题(项目/拍照时间/拍照人) + 合计(预算/已发生/动态) + 成本预警(动态>预算标红) + 逐码表。
    """
    lang = _lang(language)
    snap = snapshot or {}
    combined_by_code = combined_by_code or snap.get("combined_by_code") or {}
    totals = snap.get("totals") or {}
    codes = snap.get("codes") or []
    overruns = snapshot_overrun_rows(snap)
    over_codes = {r["code"] for r in overruns}

    head = f"""
    <h2 style="color:{_NAVY}; margin-bottom:2px;">{_tr('report.text.cost_report', lang, '成本报告')} · {_esc(snap.get("project_name"))}</h2>
    <p style="color:{_GREY}; margin-top:0;">
      {_tr('report.text.snapshot_author', lang, '拍照人')}：{_esc(snap.get("author")) or "—"}　{_tr('report.text.budget_version', lang, '预算版本')}：{_esc(snap.get("budget_version_id")) or "—"}
    </p>
    <table cellspacing="0" cellpadding="6" style="border-collapse:collapse; margin:8px 0;">
      <tr style="background:{_NAVY}; color:#fff;">
        <th align="left">{_tr('report.text.total', lang, '合计')}</th><th align="right">{_tr('report.text.budget', lang, '预算')}</th><th align="right">{_tr('report.text.incurred_cost', lang, '已发生')}</th><th align="right">{_tr('report.text.dynamic_cost', lang, '动态成本')}</th>
      </tr>
      <tr>
        <td>{_tr('report.text.project_total', lang, '项目合计')}</td>
        <td align="right">{_money(totals.get("budget"))}</td>
        <td align="right">{_money(totals.get("incurred"))}</td>
        <td align="right">{_money(total_dynamic(totals))}</td>
      </tr>
    </table>
    """

    if overruns:
        rows = "".join(
            f"<tr><td>{_cost_code_html(r['code'], combined_by_code, r.get('desc'))}</td><td>{_esc(r['desc'])}</td>"
            f"<td align='right'>{_money(r['budget'])}</td>"
            f"<td align='right'>{_money(r['dynamic'])}</td>"
            f"<td align='right' style='color:{_RED};'>{_money(r['overrun'])}</td></tr>"
            for r in overruns
        )
        warn = f"""
        <h3 style="color:{_RED};">{_txt("report.html.warn_over_budget", lang).format(count=len(overruns))}</h3>
        <table cellspacing="0" cellpadding="6" style="border-collapse:collapse; margin:6px 0;">
          <tr style="background:#FDECEA; color:{_RED};">
            <th align="left">Cost Code</th><th align="left">{_tr('report.text.cost_subject', lang, '科目')}</th>
            <th align="right">{_tr('report.text.budget', lang, '预算')}</th><th align="right">{_tr('report.text.dynamic_cost', lang, '动态成本')}</th><th align="right">{_tr('report.text.overrun', lang, '超支')}</th>
          </tr>{rows}
        </table>
        """
    else:
        warn = f"<p style='color:#2e7d32;'>✓ {_tr('report.text.no_cost_subject_over_budget', lang, '无科目超预算。')}</p>"

    code_rows = "".join(
        f'<tr style="{"background:#FDECEA;" if c.get("code") in over_codes else ""}">'
        f"<td>{_cost_code_html(c.get('code'), combined_by_code, c.get('desc'))}</td><td>{_esc(c.get('desc'))}</td>"
        f"<td align='right'>{_money(c.get('budget'))}</td>"
        f"<td align='right'>{_money(c.get('incurred'))}</td>"
        f"<td align='right'>{_money(c.get('dynamic'))}</td></tr>"
        for c in codes
    )
    detail = f"""
    <h3 style="color:{_NAVY};">{_tr('report.text.subject_details', lang, '逐科目明细')}</h3>
    <table cellspacing="0" cellpadding="5" style="border-collapse:collapse; margin:6px 0;">
      <tr style="background:#DCE7F7; color:{_NAVY};">
        <th align="left">Cost Code</th><th align="left">{_tr('report.text.cost_code_description_cn', lang, '科目中文描述')}</th>
        <th align="right">{_tr('report.text.budget', lang, '预算')}</th><th align="right">{_tr('report.text.incurred_cost', lang, '已发生')}</th><th align="right">{_tr('report.text.dynamic_cost', lang, '动态成本')}</th>
      </tr>{code_rows}
    </table>
    """
    return f"<div style='font-family:Microsoft YaHei, sans-serif;'>{head}{warn}{detail}</div>"


# ---------------------------------------------------------------------------
# D-M2d 完整企业版式报告
# ---------------------------------------------------------------------------

_AREA_FIELDS = [
    ("building_area", "report.text.building_area", "建筑面积"),
    ("living_area", "report.text.living_area", "生活面积"),
    ("main_floor_1_area", "report.text.first_floor_building_area", "一层建筑面积"),
    ("exterior_wall_area", "report.text.exterior_wall_area", "外墙面积"),
    ("plot_area", "report.text.lot_area", "地块面积"),
]


def _img(uri: str, alt: str = "") -> str:
    return (
        f'<img src="{uri}" alt="{_esc(alt)}" style="max-width:680px; margin:8px 0;"/>'
        if uri
        else ""
    )


def _h3(text: str, color: str = _NAVY) -> str:
    return f"<h3 style='color:{color}; border-left:4px solid {color}; padding-left:8px; margin:14px 0 4px;'>{_esc(text)}</h3>"


def _pct(x, total) -> str:
    t = _f(total)
    return f"{_f(x) / t * 100:.1f}%" if t else "—"


def _area(info: dict, key: str) -> float:
    return _f((info or {}).get(key))


def _snapshot_meta_line(report: dict, *, language: str | None = None) -> str:
    lang = _lang(language)
    meta = dict((report or {}).get("report_snapshot_meta") or {})
    report_id = str(meta.get("report_id") or "").strip()
    if not report_id:
        return ""
    return (
        f"<p style='color:{_GREY}; margin:2px 0 0; font-size:12px;'>"
        f"{_tr('report.text.report_id', lang, '报告ID')}: {_esc(report_id)}</p>"
    )


def _info_section(snap: dict, *, language: str | None = None) -> str:
    """§一 项目信息: 项目名称/建筑面积/生活面积/层数/施工进展 + 拍照人/时间/预算版本(表格)。"""
    lang = _lang(language)
    info = snap.get("project_info") or {}
    rows = [
        (_tr('report.text.project_name', lang, '项目名称'), _esc(snap.get("project_name")) or "—"),
        (
            _tr('report.text.building_area', lang, '建筑面积'),
            _money(info.get("building_area")) if info.get("building_area") else "—",
        ),
        (
            _tr('report.text.living_area', lang, '生活面积'),
            _money(info.get("living_area")) if info.get("living_area") else "—",
        ),
        (_tr('report.text.floors', lang, '层数'), _esc(info.get("floor_count")) or "—"),
        (_tr('report.text.construction_progress', lang, '施工进展'), _esc(info.get("project_latest_progress")) or "—"),
        (_tr('report.text.snapshot_author', lang, '拍照人'), _esc(snap.get("author")) or "—"),
        (_tr('report.text.snapshot_time', lang, '拍照时间'), _esc(_fmt_ts(snap.get("captured_at"))) or "—"),
        (_tr('report.text.budget_version', lang, '预算版本'), _esc(snap.get("budget_version_id")) or "—"),
    ]
    # 其余面积口径(若有)补充展示。
    for field, label_key, label in _AREA_FIELDS:
        if field in ("building_area", "living_area"):
            continue
        if info.get(field):
            rows.append((_tr(label_key, lang, label), _money(info.get(field))))
    cells = "".join(
        f"<tr><td style='color:{_GREY}; padding-right:18px;'>{k}</td>"
        f"<td align='right'>{v}</td></tr>"
        for k, v in rows
    )
    return _h3(_tr('report.text.project_info', lang, '一、项目信息')) + (
        f"<table cellspacing='0' cellpadding='5' style='border-collapse:collapse;'>{cells}</table>"
    )


def _combined_fee_category_table(
    budget_cat: dict, incurred_cat: dict, *, language: str | None = None
) -> str:
    """费用类别表只对照可直接归类的 own 预算与 own 已发生。

    合计占比: total>0 → 100.0%; total=0 → 「—」(与各行一致, 不硬编码 100% 自相矛盾)。
    待发生、动态、超支和结余没有权威费用类别分配依据，不在此表伪造。
    """
    lang = _lang(language)
    bt = sum(_f(budget_cat.get(c)) for c in FEE_CATEGORIES)
    it = sum(_f(incurred_cat.get(c)) for c in FEE_CATEGORIES)
    body = ""
    for cat in FEE_CATEGORIES:
        bv = _f(budget_cat.get(cat))
        iv = _f(incurred_cat.get(cat))
        body += (
            f"<tr><td>{_tr(fee_category_translation_key(cat), lang, cat)}</td>"
            f"<td align='right'>{_money(bv)}</td><td align='right'>{_pct(bv, bt)}</td>"
            f"<td align='right'>{_money(iv)}</td><td align='right'>{_pct(iv, it)}</td></tr>"
        )
    table = (
        f"<table cellspacing='0' cellpadding='5' style='border-collapse:collapse; margin:6px 0;'>"
        f"<tr style='background:{_HEAD_BG}; color:{_NAVY};'>"
        f"<th align='left'>{_tr('report.text.fee_category', lang, '费用类别')}</th>"
        f"<th align='right'>{_tr('report.text.budget_amount', lang, '预算金额')}</th><th align='right'>{_tr('report.text.budget_share', lang, '预算占比')}</th>"
        f"<th align='right'>{_tr('report.text.incurred_cost', lang, '已发生')}</th><th align='right'>{_tr('report.text.incurred_cost_share', lang, '已发生占比')}</th></tr>{body}"
        f"<tr style='font-weight:bold; border-top:1px solid {_NAVY};'><td>{_tr('report.text.total', lang, '合计')}</td>"
        f"<td align='right'>{_money(bt)}</td><td align='right'>{_pct(bt, bt)}</td>"
        f"<td align='right'>{_money(it)}</td><td align='right'>{_pct(it, it)}</td></tr></table>"
    )
    unavailable = _esc(
        _tr(
            "report.text.fee_category_forecast_unavailable",
            lang,
            "费用类别没有权威分配依据，待发生、动态成本、超支和结余不可用。",
        )
    )
    return table + f"<div style='color:{_GREY}; font-size:12px;'>{unavailable}</div>"


def _pies_side_by_side(
    budget_cat: dict, incurred_cat: dict, *, language: str | None = None
) -> str:
    """预算饼 + 已发生饼并排；不绘制无权威分配依据的类别动态。

    每张饼宽度收到 330px(报告容器 720px), 让两张并排不溢出/不换行。
    """
    lang = _lang(language)
    bu = pie_png(
        budget_cat,
        title=_tr('report.text.budget_composition', lang, '预算构成'),
        language=lang,
    )
    du = pie_png(
        incurred_cat,
        title=_tr('report.text.incurred_cost_composition', lang, '已发生构成'),
        language=lang,
    )
    if not bu and not du:
        return ""

    def _cell(uri: str, cap: str) -> str:
        img = f'<img src="{uri}" alt="{_esc(cap)}" style="max-width:330px;"/>' if uri else ""
        return (
            f"<td align='center' valign='top' style='width:50%; padding:0 6px;'>"
            f"<div style='color:{_GREY}; font-size:12px;'>{_esc(cap)}</div>{img}</td>"
        )

    return (
        f"<table cellspacing='0' cellpadding='0' style='border-collapse:collapse; width:100%; margin:6px 0;'>"
        f"<tr>{_cell(bu, _tr('report.text.budget_composition', lang, '预算构成'))}{_cell(du, _tr('report.text.incurred_cost_composition', lang, '已发生构成'))}</tr></table>"
    )


def _budget_vs_dynamic_section(
    snap: dict, *, title: str, detail_html: str = "", language: str | None = None
) -> str:
    """§二 预算与动态成本对比(合并原「二预算」+「三动态对比」, 条20/21)。

    含: 预算金额/建面单方/生活面积单方/总动态/执行比例(一行汇总) + 合并费用类别表(预算|已发生)
    + 并排饼图(预算|已发生) + 各报告自带明细 ``detail_html``(动态报告=逐L1+柱图; 后评估=逐一二三级)。
    """
    lang = _lang(language)
    totals = snap.get("totals") or {}
    info = snap.get("project_info") or {}
    budget = _f(totals.get("budget"))
    dynamic = total_dynamic(totals)  # 科目视角合计口径: 已发生 + max(0,预算−已发生), 非各码动态之和
    ba = _area(info, "building_area")
    la = _area(info, "living_area")
    ratio = budget_exec_ratio(totals)
    ratio_txt = f"{ratio * 100:.1f}%" if ratio is not None else "—"
    over = dynamic > budget
    summary = f"""
    <table cellspacing="0" cellpadding="6" style="border-collapse:collapse; margin:6px 0;">
      <tr style="background:{_NAVY}; color:#fff;">
        <th align="left">{_tr('report.text.budget_amount', lang, '预算金额')}</th><th align="right">{_tr('report.text.cost_per_building_area', lang, '建筑面积单方')}</th><th align="right">{_tr('report.text.per_living_area', lang, '生活面积单方')}</th>
        <th align="right">{_tr('report.text.total_dynamic_cost', lang, '总动态成本')}</th><th align="right">{_tr('report.text.budget_utilization', lang, '预算执行比例')}</th>
      </tr>
      <tr><td align="right"><b>{_money(budget)}</b></td>
        <td align="right">{_money(budget / ba) if ba else "—"}</td>
        <td align="right">{_money(budget / la) if la else "—"}</td>
        <td align="right"><b style="color:{_RED if over else _NAVY};">{_money(dynamic)}</b></td>
        <td align="right">{ratio_txt}</td></tr>
    </table>"""
    bcat = aggregate_budget_by_fee_category(snap)
    icat = aggregate_incurred_by_fee_category(snap)
    return (
        _h3(title)
        + summary
        + _combined_fee_category_table(bcat, icat, language=lang)
        + _pies_side_by_side(bcat, icat, language=lang)
        + detail_html
    )


def _l1_detail_table(
    snap: dict, desc_by_l1: dict, area: float, *, language: str | None = None
) -> str:
    """逐一级科目 预算/预算建面单方/本期动态/动态建面单方/差异/差异原因(动态报告§三)。"""
    lang = _lang(language)
    detail = list(l1_detail_rows(snap, desc_by_l1, area))
    rows = ""
    for r in detail:
        dev = r["deviation"]
        color = _RED if dev > 0 else (_GREEN if dev < 0 else "#000")
        rows += (
            f"<tr><td>{_esc(r['desc'])}</td>"
            f"<td align='right'>{_money(r['budget'])}</td>"
            f"<td align='right'>{_money(r['budget_per_area']) if r['budget_per_area'] is not None else '—'}</td>"
            f"<td align='right'>{_money(r['dynamic'])}</td>"
            f"<td align='right'>{_money(r['dynamic_per_area']) if r['dynamic_per_area'] is not None else '—'}</td>"
            f"<td align='right' style='color:{color};'>{_money(dev)}</td>"
            f"<td style='color:{_GREY};'>{_esc(r['reason'])}</td></tr>"
        )
    # 条9: 表底汇总行(预算/动态/差异 求和; 单方列不求和留「—」)。
    tb = sum(_f(r["budget"]) for r in detail)
    td = sum(_f(r["dynamic"]) for r in detail)
    tdev = round(td - tb, 2)
    tcolor = _RED if tdev > 0 else (_GREEN if tdev < 0 else "#000")
    foot = (
        f"<tr style='font-weight:bold; border-top:1px solid {_NAVY};'><td>{_tr('report.text.total', lang, '合计')}</td>"
        f"<td align='right'>{_money(tb)}</td><td align='right'>—</td>"
        f"<td align='right'>{_money(td)}</td><td align='right'>—</td>"
        f"<td align='right' style='color:{tcolor};'>{_money(tdev)}</td><td></td></tr>"
    )
    return (
        f"<table cellspacing='0' cellpadding='5' style='border-collapse:collapse; margin:6px 0; font-size:13px;'>"
        f"<tr style='background:{_HEAD_BG}; color:{_NAVY};'>"
        f"<th align='left'>{_tr('report.text.level_1_cost_subject', lang, '一级科目')}</th><th align='right'>{_tr('report.text.budget_amount', lang, '预算金额')}</th><th align='right'>{_tr('report.text.budget_per_building_area', lang, '预算建面单方')}</th>"
        f"<th align='right'>{_tr('report.text.current_period_dynamic_cost', lang, '本期动态')}</th><th align='right'>{_tr('report.text.dynamic_per_building_area', lang, '动态建面单方')}</th>"
        f"<th align='right'>{_tr('report.text.variance_amount', lang, '差异金额')}</th><th align='left'>{_tr('report.text.variance_reason', lang, '差异原因')}</th></tr>{rows}{foot}</table>"
    )


def _prev_compare_section(
    cmp: dict,
    l1_now: dict,
    l1_prev: dict,
    bar_uri: str,
    hist_uri: str,
    *,
    language: str | None = None,
) -> str:
    """§四 与上期动态成本对比: 上期总动态 + 逐L1差异表(本次vs上次+原因) + 历次柱线图。"""
    lang = _lang(language)
    if not cmp.get("has_previous"):
        return _h3(_tr('report.text.compare_with_previous_snapshot', lang, '三、与上期动态成本对比')) + (
            f"<p style='color:#9aa0a6;'>{_tr('report.text.first_snapshot_no_previous_comparison', lang, '本次为首次拍照，暂无上期对比。')}</p>"
            + (
                _img(hist_uri, _tr('report.text.historical_trend', lang, '历次趋势'))
                if hist_uri
                else f"<p style='color:#9aa0a6;'>{_tr('report.text.no_historical_trend', lang, '暂无历次趋势。')}</p>"
            )
        )
    t = cmp.get("totals") or {}
    delta = _f(t.get("delta"))
    color = _RED if delta > 0 else (_GREEN if delta < 0 else "#000")
    head = f"""
    <table cellspacing="0" cellpadding="6" style="border-collapse:collapse; margin:6px 0;">
      <tr style="background:{_HEAD_BG}; color:{_NAVY};">
        <th align="left">{_tr('report.text.dynamic_cost', lang, '动态成本')}</th>
        <th align="right">{_tr('report.text.previous_snapshot', lang, '上次拍照')}</th>
        <th align="right">{_tr('report.text.current_snapshot', lang, '本次拍照')}</th>
        <th align="right">{_tr('report.text.change', lang, '增减')}</th></tr>
      <tr><td>{_tr('report.text.total', lang, '合计')}</td>
        <td align="right">{_money(t.get("dynamic_prev"))}</td>
        <td align="right">{_money(t.get("dynamic_now"))}</td>
        <td align="right" style="color:{color};">{_money(delta)}</td></tr>
    </table>"""
    # 逐 L1 本次 vs 上次 差异。
    keys = sorted(set(l1_now) | set(l1_prev))
    rows = ""
    tprev = tnow = 0.0
    for k in keys:
        now = _f((l1_now.get(k) or {}).get("dynamic"))
        prev = _f((l1_prev.get(k) or {}).get("dynamic"))
        tprev += prev
        tnow += now
        d = round(now - prev, 2)
        c = _RED if d > 0 else (_GREEN if d < 0 else "#000")
        desc = (l1_now.get(k) or l1_prev.get(k) or {}).get("desc") or k
        reason = (
            _tr('report.text.current_period_new_dynamic_cost', lang, '本期新增动态')
            if prev == 0 and now
            else (
                _tr('report.text.dynamic_cost_decreased', lang, '动态回落')
                if d < 0
                else _tr('report.text.dynamic_cost_increased', lang, '动态上升') if d > 0 else _tr('report.text.no_change', lang, '无变化')
            )
        )
        rows += (
            f"<tr><td>{_esc(desc)}</td><td align='right'>{_money(prev)}</td>"
            f"<td align='right'>{_money(now)}</td>"
            f"<td align='right' style='color:{c};'>{_money(d)}</td>"
            f"<td style='color:{_GREY};'>{reason}</td></tr>"
        )
    # 条9: 表底汇总行。
    tdelta = round(tnow - tprev, 2)
    tc = _RED if tdelta > 0 else (_GREEN if tdelta < 0 else "#000")
    foot = (
        f"<tr style='font-weight:bold; border-top:1px solid {_NAVY};'><td>{_tr('report.text.total', lang, '合计')}</td>"
        f"<td align='right'>{_money(tprev)}</td><td align='right'>{_money(tnow)}</td>"
        f"<td align='right' style='color:{tc};'>{_money(tdelta)}</td><td></td></tr>"
    )
    table = (
        f"<table cellspacing='0' cellpadding='5' style='border-collapse:collapse; margin:6px 0; font-size:13px;'>"
        f"<tr style='background:{_HEAD_BG}; color:{_NAVY};'>"
        f"<th align='left'>{_tr('report.text.level_1_cost_subject', lang, '一级科目')}</th><th align='right'>{_tr('report.text.previous_dynamic_cost', lang, '上次动态')}</th><th align='right'>{_tr('report.text.current_dynamic_cost', lang, '本次动态')}</th>"
        f"<th align='right'>{_tr('report.text.change', lang, '增减')}</th><th align='left'>{_tr('report.text.reason', lang, '原因')}</th></tr>{rows}{foot}</table>"
    )
    return (
        _h3(_tr('report.text.compare_with_previous_snapshot', lang, '三、与上期动态成本对比'))
        + head
        + table
        + _img(bar_uri, f"{_tr('report.text.current_snapshot', lang, '本次拍照')} vs {_tr('report.text.previous_snapshot', lang, '上次拍照')}")
        + _img(hist_uri, _tr('report.text.historical_trend', lang, '历次趋势'))
    )


def _warn_section(
    overruns: list,
    *,
    language: str | None = None,
    combined_by_code: dict | None = None,
) -> str:
    lang = _lang(language)
    if not overruns:
        return _h3(_tr('report.text.cost_warning', lang, '四、成本预警'), _GREEN) + (
            f"<p style='color:#2e7d32;'>✓ {_tr('report.text.no_cost_subject_over_budget_healthy', lang, '无科目超预算，成本执行健康。')}</p>"
        )
    rows = "".join(
        f"<tr><td>{_cost_code_html(r['code'], combined_by_code, r.get('desc'))}</td><td>{_esc(r['desc'])}</td>"
        f"<td align='right'>{_money(r['budget'])}</td>"
        f"<td align='right'>{_money(r['dynamic'])}</td>"
        f"<td align='right' style='color:{_RED};'><b>{_money(r['overrun'])}</b></td></tr>"
        for r in overruns
    )
    return _h3(
        _txt("report.html.section.warn_over_budget", lang).format(count=len(overruns)), _RED
    ) + (
        f"<table cellspacing='0' cellpadding='5' style='border-collapse:collapse; margin:6px 0;'>"
        f"<tr style='background:#FDECEA; color:{_RED};'>"
        f"<th align='left'>Cost Code</th><th align='left'>{_tr('report.text.cost_subject', lang, '科目')}</th>"
        f"<th align='right'>{_tr('report.text.budget', lang, '预算')}</th><th align='right'>{_tr('report.text.dynamic_cost', lang, '动态成本')}</th><th align='right'>{_tr('report.text.overrun', lang, '超支')}</th>"
        f"</tr>{rows}</table>"
    )


def _detail_section(
    devs: list,
    *,
    language: str | None = None,
    combined_by_code: dict | None = None,
) -> str:
    if not devs:
        return ""
    lang = _lang(language)
    rows = ""
    for r in devs:
        dev = r["deviation"]
        color = _RED if dev > 0 else _GREEN
        rows += (
            f"<tr><td>{_cost_code_html(r['code'], combined_by_code, r.get('desc'))}</td><td>{_esc(r['desc'])}</td>"
            f"<td align='right'>{_money(r['budget'])}</td>"
            f"<td align='right'>{_money(r['dynamic'])}</td>"
            f"<td align='right' style='color:{color};'>{_money(dev)}</td></tr>"
        )
    return _h3(_tr('report.text.key_details_largest_variance', lang, '关键明细（偏差最大）')) + (
        f"<table cellspacing='0' cellpadding='5' style='border-collapse:collapse; margin:6px 0;'>"
        f"<tr style='background:{_HEAD_BG}; color:{_NAVY};'>"
        f"<th align='left'>Cost Code</th><th align='left'>{_tr('report.text.cost_subject', lang, '科目')}</th>"
        f"<th align='right'>{_tr('report.text.budget', lang, '预算')}</th><th align='right'>{_tr('report.text.dynamic_cost', lang, '动态成本')}</th><th align='right'>{_tr('report.text.variance', lang, '偏差')}</th>"
        f"</tr>{rows}</table>"
    )


def _project_block(
    proj: dict,
    *,
    language: str | None = None,
    combined_by_code: dict | None = None,
) -> str:
    lang = _lang(language)
    snap = proj.get("snapshot") or {}
    combined_by_code = (
        proj.get("combined_by_code")
        or snap.get("combined_by_code")
        or combined_by_code
        or {}
    )
    prev = proj.get("previous")
    desc_by_l1 = proj.get("desc_by_l1") or {}
    l1_now = aggregate_by_l1(snap, desc_by_l1)
    l1_prev = aggregate_by_l1(prev, desc_by_l1) if prev else {}
    cmp = compare_snapshots(snap, prev)
    series = snapshot_history_series(proj.get("history") or [])
    area = _area(snap.get("project_info") or {}, "building_area")
    header = (
        f"<h2 style='color:{_NAVY}; border-bottom:2px solid {_NAVY}; padding-bottom:3px;'>"
        f"{_tr('report.text.project_report', lang, '项目报告')} · {_esc(snap.get('project_name'))}</h2>"
    )
    # 条20: 合并为一节；费用类别只展示预算|已发生，L1 明细继续展示权威动态。
    detail = (
        f"<p style='margin:8px 0 2px; font-weight:bold;'>{_tr('report.text.budget_dynamic_details_level_1', lang, '预算与动态对比明细（一级科目）')}</p>"
        + _l1_detail_table(snap, desc_by_l1, area, language=lang)
        + _img(
            bar_budget_vs_dynamic_png(l1_now, language=lang),
            _tr('report.text.dynamic_vs_budget', lang, '动态vs预算'),
        )
    )
    return (
        header
        + _info_section(snap, language=lang)
        + _budget_vs_dynamic_section(
            snap,
            title=_tr('report.text.budget_vs_dynamic_cost', lang, '二、预算与动态成本对比'),
            detail_html=detail,
            language=lang,
        )
        + _detail_section(
            large_deviation_rows(snap, top_n=10),
            language=lang,
            combined_by_code=combined_by_code,
        )
        + _prev_compare_section(
            cmp,
            l1_now,
            l1_prev,
            bar_current_vs_previous_png(l1_now, l1_prev, language=lang),
            history_png(series, language=lang),
            language=lang,
        )
        + _warn_section(
            snapshot_overrun_rows(snap),
            language=lang,
            combined_by_code=combined_by_code,
        )
    )


def _multi_summary(projects: list, *, language: str | None = None) -> str:
    lang = _lang(language)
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
    return _h3(_tr('report.text.multi_project_summary', lang, '多项目汇总')) + (
        f"<table cellspacing='0' cellpadding='6' style='border-collapse:collapse; margin:6px 0;'>"
        f"<tr style='background:{_NAVY}; color:#fff;'>"
        f"<th align='left'>{_tr('report.text.project', lang, '项目')}</th><th align='right'>{_tr('report.text.budget', lang, '预算')}</th><th align='right'>{_tr('report.text.dynamic_cost', lang, '动态成本')}</th></tr>"
        f"{rows}"
        f"<tr style='font-weight:bold; border-top:2px solid {_NAVY};'><td>{_tr('report.text.total', lang, '合计')}</td>"
        f"<td align='right'>{_money(tot_b)}</td>"
        f"<td align='right' style='{over_t}'>{_money(tot_d)}</td></tr>"
        f"</table>"
    )


def render_dynamic_report_html(report: dict, *, language: str | None = None) -> str:
    """完整动态成本报告 HTML（决策 26–29）。

    ``report`` = ``{title, generated_by, generated_at, projects:[{snapshot, previous, history,
    desc_by_l1}]}``。单项目 = projects 长度 1; 多项目自动加「多项目汇总」节(决策 29)。每项目含
    项目信息/成本总览(饼图)/动态对比(图a)/上期对比(图b)/成本预警/关键明细/历次趋势(图c)。
    """
    lang = _lang(language)
    report = report or {}
    combined_by_code = report.get("combined_by_code") or {}
    projects = report.get("projects") or []
    cover = (
        f"<h1 style='color:{_NAVY}; margin-bottom:2px;'>{_esc(report.get('title') or _tr('report.text.cost_report', lang, '成本报告'))}</h1>"
        f"<p style='color:{_GREY}; margin-top:0;'>{_tr('report.text.prepared_by', lang, '编制人')}: {_esc(report.get('generated_by')) or '—'} · "
        f"{_tr('report.text.generated_at', lang, '生成时间')}: {_esc(report.get('generated_at')) or '—'}</p>"
        f"{_snapshot_meta_line(report, language=lang)}"
    )
    body = [cover]
    if len(projects) > 1:
        body.append(_multi_summary(projects, language=lang))
    for proj in projects:
        body.append(
            _project_block(
                proj,
                language=lang,
                combined_by_code=combined_by_code,
            )
        )
    if not projects:
        body.append(f"<p style='color:#9aa0a6;'>{_tr('report.text.no_projects_for_report', lang, '没有可生成报告的项目。')}</p>")
    return (
        "<div style='font-family:Microsoft YaHei, sans-serif; color:#202124; max-width:720px;'>"
        + "".join(body)
        + "</div>"
    )


# ---------------------------------------------------------------------------
# D-M4 成本后评估（预算 + 历次拍照全程演变，决策 31）
# ---------------------------------------------------------------------------


def _auto_comment(
    snap: dict,
    series: dict,
    *,
    language: str | None = None,
    combined_by_code: dict | None = None,
) -> str:
    """规则化自动点评(无 AI, 决策 22/31): 总体超支/结余% + 最大超支科目 + 历次趋势。"""
    lang = _lang(language)
    totals = snap.get("totals") or {}
    budget = totals.get("budget", 0.0) or 0.0
    dynamic = total_dynamic(totals)  # 科目视角合计口径(非各码动态之和)
    parts = []
    if budget:
        dev = dynamic - budget
        pct = abs(dev / budget * 100)
        verb = _tr('report.text.overrun', lang, '超支') if dev > 0 else (_tr('report.text.surplus', lang, '结余') if dev < 0 else _tr('report.text.on_budget', lang, '持平'))
        parts.append(
            _txt("report.html.auto_comment.compare", lang).format(
                dynamic=_money(dynamic),
                budget=_money(budget),
                verb=verb,
                amount=_money(abs(dev)),
                pct=pct,
            )
        )
    else:
        parts.append(_txt("report.html.auto_comment.no_budget", lang).format(dynamic=_money(dynamic)))
    overruns = snapshot_overrun_rows(snap)
    if overruns:
        t = overruns[0]
        parts.append(
            _txt("report.html.auto_comment.top_overrun", lang).format(
                code=_cost_code_html(t["code"], combined_by_code, t.get("desc")),
                desc=_esc(t["desc"]),
                amount=_money(t["overrun"]),
            )
        )
    dyns = series.get("dynamics") or []
    if len(dyns) >= 2:
        first, last = dyns[0], dyns[-1]
        if last > first:
            parts.append(
                _txt("report.html.auto_comment.history.up", lang).format(
                    first=_money(first), last=_money(last), count=len(dyns)
                )
            )
        elif last < first:
            parts.append(
                _txt("report.html.auto_comment.history.down", lang).format(
                    first=_money(first), last=_money(last), count=len(dyns)
                )
            )
        else:
            parts.append(
                _txt("report.html.auto_comment.history.flat", lang).format(
                    first=_money(first), count=len(dyns)
                )
            )
    return " ".join(parts)


def _hierarchy_table(
    snap: dict, desc_by_l1: dict, area: float, *, language: str | None = None
) -> str:
    """逐 一级/二级/三级 科目对比表(后评估§三): 科目(缩进) / 预算 / 预算建面单方 / 总动态 /
    动态建面单方 / 差异金额 / **预算超支 / 预算结余** / 差异原因 / 总结分析。
    owner 2026-06-24 大改造规则 7: 加超支/结余两列(与原差异列并存; 严格 > 显, 否则 —)。
    L1 加粗深底, L2 次底, L3 普通。"""
    lang = _lang(language)
    rows = ""
    tb = td = 0.0
    tovr = tsur = 0.0
    for r in code_hierarchy_rows(snap, desc_by_l1, area):
        # 条9: 预算、动态都为空(0)的行隐藏(否则空行太多)。
        if _f(r["budget"]) == 0 and _f(r["dynamic"]) == 0:
            continue
        lvl = r["level"]
        if lvl == 1:  # 合计只累 L1, 避免一/二/三级重复计。
            tb += _f(r["budget"])
            td += _f(r["dynamic"])
            if r.get("overrun") is not None:
                tovr += float(r["overrun"])
            if r.get("surplus") is not None:
                tsur += float(r["surplus"])
        indent = (lvl - 1) * 16
        bg = _HEAD_BG if lvl == 1 else ("#EEF3FB" if lvl == 2 else "#FFFFFF")
        weight = "bold" if lvl == 1 else ("600" if lvl == 2 else "normal")
        dev = r["deviation"]
        color = _RED if dev > 0 else (_GREEN if dev < 0 else "#000")
        bpa = _money(r["budget_per_area"]) if r["budget_per_area"] is not None else "—"
        dpa = _money(r["dynamic_per_area"]) if r["dynamic_per_area"] is not None else "—"
        ovr_txt = (
            f"<span style='color:{_RED};'>{_money(r['overrun'])}</span>"
            if r.get("overrun") is not None
            else "—"
        )
        sur_txt = (
            f"<span style='color:{_GREEN};'>{_money(r['surplus'])}</span>"
            if r.get("surplus") is not None
            else "—"
        )
        rows += (
            f"<tr style='background:{bg};'>"
            f"<td style='padding-left:{indent}px; font-weight:{weight};'>{_esc(r['desc'])}</td>"
            f"<td align='right'>{_money(r['budget'])}</td><td align='right'>{bpa}</td>"
            f"<td align='right'>{_money(r['dynamic'])}</td><td align='right'>{dpa}</td>"
            f"<td align='right' style='color:{color};'>{_money(dev)}</td>"
            f"<td align='right'>{ovr_txt}</td><td align='right'>{sur_txt}</td>"
            f"<td style='color:{_GREY};'>{_esc(r['reason'])}</td>"
            f"<td style='color:{_GREY};'>{_esc(r['analysis']) if lvl <= 2 else ''}</td></tr>"
        )
    # 条9: 表底汇总行(按 L1 求和=权威合计; 单方列不求和)。
    tdev = round(td - tb, 2)
    tcolor = _RED if tdev > 0 else (_GREEN if tdev < 0 else "#000")
    tovr_txt = f"<span style='color:{_RED};'>{_money(tovr)}</span>" if tovr > 0 else "—"
    tsur_txt = f"<span style='color:{_GREEN};'>{_money(tsur)}</span>" if tsur > 0 else "—"
    foot = (
        f"<tr style='font-weight:bold; border-top:2px solid {_NAVY};'><td>{_tr('report.text.total', lang, '合计')}</td>"
        f"<td align='right'>{_money(tb)}</td><td align='right'>—</td>"
        f"<td align='right'>{_money(td)}</td><td align='right'>—</td>"
        f"<td align='right' style='color:{tcolor};'>{_money(tdev)}</td>"
        f"<td align='right'>{tovr_txt}</td><td align='right'>{tsur_txt}</td>"
        f"<td></td><td></td></tr>"
    )
    return (
        f"<table cellspacing='0' cellpadding='4' style='border-collapse:collapse; margin:6px 0; font-size:12px;'>"
        f"<tr style='background:{_NAVY}; color:#fff;'>"
        f"<th align='left'>{_tr('report.text.cost_subject_levels_1_2_3', lang, '科目（一/二/三级）')}</th><th align='right'>{_tr('report.text.budget_amount', lang, '预算金额')}</th>"
        f"<th align='right'>{_tr('report.text.budget_per_building_area', lang, '预算建面单方')}</th><th align='right'>{_tr('report.text.total_dynamic_cost', lang, '总动态成本')}</th>"
        f"<th align='right'>{_tr('report.text.dynamic_per_building_area', lang, '动态建面单方')}</th><th align='right'>{_tr('report.text.variance_amount', lang, '差异金额')}</th>"
        f"<th align='right'>{_tr('report.text.budget_overrun', lang, '预算超支')}</th><th align='right'>{_tr('report.text.budget_surplus', lang, '预算结余')}</th>"
        f"<th align='left'>{_tr('report.text.variance_reason', lang, '差异原因')}</th><th align='left'>{_tr('report.text.summary_analysis', lang, '总结分析')}</th></tr>{rows}{foot}</table>"
    )


def _post_project_block(
    proj: dict,
    *,
    language: str | None = None,
    combined_by_code: dict | None = None,
) -> str:
    lang = _lang(language)
    snap = proj.get("snapshot") or {}
    combined_by_code = (
        proj.get("combined_by_code")
        or snap.get("combined_by_code")
        or combined_by_code
        or {}
    )
    desc_by_l1 = proj.get("desc_by_l1") or {}
    series = snapshot_history_series(proj.get("history") or [])
    area = _area(snap.get("project_info") or {}, "building_area")
    header = (
        f"<h2 style='color:{_NAVY}; border-bottom:2px solid {_NAVY}; padding-bottom:3px;'>"
        f"{_tr('report.text.cost_post_evaluation', lang, '成本后评估')} · {_esc(snap.get('project_name'))}</h2>"
    )
    # 条21: 合并为一节；费用类别只展示预算|已发生，科目明细继续展示权威动态。
    detail = (
        f"<p style='margin:8px 0 2px; font-weight:bold;'>{_tr('report.text.budget_dynamic_details_levels_1_2_3', lang, '预算与动态对比明细（一级 / 二级 / 三级科目）')}</p>"
        + _hierarchy_table(snap, desc_by_l1, area, language=lang)
    )
    return (
        header
        + _info_section(snap, language=lang)
        + _budget_vs_dynamic_section(
            snap,
            title=_tr('report.text.budget_vs_dynamic_cost_final', lang, '二、预算与动态成本对比（决算）'),
            detail_html=detail,
            language=lang,
        )
        + _h3(_tr('report.text.cost_evolution_across_snapshots', lang, '历次拍照成本演变'))
        + (
            _img(history_png(series, language=lang), _tr('report.text.snapshot_evolution', lang, '历次演变'))
            or f"<p style='color:#9aa0a6;'>{_tr('report.text.single_snapshot_no_trend', lang, '仅一次拍照，暂无演变趋势。')}</p>"
        )
        + _h3(_tr('report.text.evaluation_summary', lang, '评估总结'))
        + f"<p style='line-height:1.7;'>{_auto_comment(snap, series, language=lang, combined_by_code=combined_by_code)}</p>"
    )


def render_post_eval_html(report: dict, *, language: str | None = None) -> str:
    """成本后评估 HTML（决策 31）：预算 vs 最新动态决算对比 + 历次拍照全程演变 + 自动点评。

    入参同 ``render_dynamic_report_html``（共用 ``report`` 结构）。多项目自动加汇总节。
    """
    lang = _lang(language)
    report = report or {}
    combined_by_code = report.get("combined_by_code") or {}
    projects = report.get("projects") or []
    cover = (
        f"<h1 style='color:{_NAVY}; margin-bottom:2px;'>{_esc(report.get('title') or _tr('report.text.cost_post_evaluation', lang, '成本后评估'))}</h1>"
        f"<p style='color:{_GREY}; margin-top:0;'>{_tr('report.text.prepared_by', lang, '编制人')}: {_esc(report.get('generated_by')) or '—'} · "
        f"{_tr('report.text.generated_at', lang, '生成时间')}: {_esc(report.get('generated_at')) or '—'}</p>"
        f"{_snapshot_meta_line(report, language=lang)}"
    )
    body = [cover]
    if len(projects) > 1:
        body.append(_multi_summary(projects, language=lang))
    for proj in projects:
        body.append(
            _post_project_block(
                proj,
                language=lang,
                combined_by_code=combined_by_code,
            )
        )
    if not projects:
        body.append(f"<p style='color:#9aa0a6;'>{_tr('report.text.no_projects_for_evaluation', lang, '没有可评估的项目。')}</p>")
    return (
        "<div style='font-family:Microsoft YaHei, sans-serif; color:#202124; max-width:720px;'>"
        + "".join(body)
        + "</div>"
    )
