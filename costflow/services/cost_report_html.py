"""成本报告 HTML 渲染 —— 大改造III D。

单一来源 HTML(预览 = 导出零差异): app 内 QTextBrowser 预览, 后续(D-M3)同一 HTML → PDF/Word。
本步(D-M1c)先出**基础版**单快照报告(项目信息/合计/成本预警/逐码表); D-M2 升级为完整企业版式
(封面/预算/动态对比上期/饼图柱线图)并加「成本后评估」。纯函数、可测、无 Qt 依赖。
"""

from __future__ import annotations

from .cost_snapshot import snapshot_overrun_rows

# 标准企业配色(决策20)。
_NAVY = "#1A3A6C"
_RED = "#C62828"
_GREY = "#5f6368"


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
