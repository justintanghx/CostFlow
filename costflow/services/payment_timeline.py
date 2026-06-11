"""付款视角(需求1)按月支付金额聚合 —— 大改造III Batch C 数据层。

口径(与成本汇总一致): 只统计「计入动态成本」的取数叶子(level0 无需拆分行 + level3 拆分科目行,
即无子行的 split_row)的 ``split_amount``, 按其所属流程的支付日期(从 ``request_no`` 前 8 位解析)
归到月份桶, 按 (项目, 识别 Cost Code, 月份) 求和。月份标签形如 ``24M4``。

时间轴 = 该项目第一个计入动态的流程月 至 最后一个流程月(中间无支付的月补 0)。纯数据、可单测;
UI(视角列 + 柱线图)在后续步骤接入。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

from ..db import Database, FlowTransactionDAO
from ..dynamic_cost import effective_in_dynamic
from .project_views import _to_float

UNRECOGNIZED_CODE = "(未识别)"


def parse_payment_date(request_no: object) -> date | None:
    """流程支付日期 = ``request_no`` 前 8 位数字按 YYYYMMDD 解析(与 loader._parse_payment_date 同口径)。"""
    digits = re.sub(r"\D", "", str(request_no or ""))
    if len(digits) < 8:
        return None
    try:
        return datetime.strptime(digits[:8], "%Y%m%d").date()
    except ValueError:
        return None


def month_key(d: date) -> str:
    """``date`` → ``24M4`` 形式(年取后两位 + M + 月)。"""
    return f"{d.year % 100}M{d.month}"


def month_range(first: date, last: date) -> list[str]:
    """从 first 的月到 last 的月(闭区间)逐月生成标签, 中间月份不缺(补 0 用)。"""
    out: list[str] = []
    y, m = first.year, first.month
    while (y, m) <= (last.year, last.month):
        out.append(f"{y % 100}M{m}")
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return out


@dataclass
class MonthlyPaymentTimeline:
    """单项目的按月支付时间轴。"""

    project_id: str
    months: list[str] = field(default_factory=list)  # 有序月份标签(完整时间轴)
    by_code: dict[str, dict[str, float]] = field(default_factory=dict)  # code -> {month: amount}
    code_total: dict[str, float] = field(default_factory=dict)  # code -> 累计已付款


def aggregate_monthly_payments(
    db: Database,
    *,
    project_ids: set[str] | None = None,
    record_keys: set[str] | None = None,
) -> dict[str, MonthlyPaymentTimeline]:
    """按 (项目, Cost Code, 月份) 聚合计入动态成本的叶子支付额。返回 {project_id: 时间轴}。

    ``project_ids`` 限定项目; ``record_keys`` 限定流程(用当前筛选的流程 record_key 集合, 让付款
    视角随项目筛选缩小范围)。两者皆 None = 全部。
    """
    flows = {str(r.get("record_key") or ""): r for r in FlowTransactionDAO(db).all_rows()}
    split_rows = db.fetchall(
        "SELECT row_id, parent_row_id, recognized_cost_code, recognized_project_id, "
        "split_amount, record_key FROM split_rows"
    )
    parent_ids = {str(r["parent_row_id"]) for r in split_rows if r["parent_row_id"]}

    acc: dict[str, dict[str, dict[str, float]]] = {}  # pid -> code -> month -> amount
    proj_dates: dict[str, set[date]] = {}
    for r in split_rows:
        if str(r["row_id"]) in parent_ids:
            continue  # 非叶子(流程行/中间行)不取数
        rk = str(r["record_key"] or "")
        if record_keys is not None and rk not in record_keys:
            continue
        pid = str(r["recognized_project_id"] or "")
        if not pid or (project_ids is not None and pid not in project_ids):
            continue
        flow = flows.get(rk)
        if flow is None or not effective_in_dynamic(flow.get("flow_type"), flow.get("status")):
            continue
        d = parse_payment_date(flow.get("request_no", ""))
        if d is None:
            continue
        code = str(r["recognized_cost_code"] or "").strip() or UNRECOGNIZED_CODE
        mk = month_key(d)
        acc.setdefault(pid, {}).setdefault(code, {})
        acc[pid][code][mk] = acc[pid][code].get(mk, 0.0) + _to_float(r["split_amount"])
        proj_dates.setdefault(pid, set()).add(d)

    out: dict[str, MonthlyPaymentTimeline] = {}
    for pid, codes in acc.items():
        months = month_range(min(proj_dates[pid]), max(proj_dates[pid]))
        tl = MonthlyPaymentTimeline(project_id=pid, months=months)
        for code, mmap in codes.items():
            tl.by_code[code] = {m: round(mmap.get(m, 0.0), 2) for m in months}
            tl.code_total[code] = round(sum(mmap.values()), 2)
        out[pid] = tl
    return out


def _parse_month_key(mk: str) -> tuple[int, int]:
    """``24M4`` → ``(2024, 4)``(年取 2000+两位)。"""
    yy, mm = str(mk).split("M")
    return (2000 + int(yy), int(mm))


def merge_timelines(
    timelines: dict[str, MonthlyPaymentTimeline], *, project_id: str = "(汇总)"
) -> MonthlyPaymentTimeline:
    """把多项目时间轴并成一张「汇总」时间轴: 月份取全体并集(连续), 各 Cost Code 跨项目逐月相加。"""
    pairs = [_parse_month_key(mk) for tl in timelines.values() for mk in tl.months]
    if not pairs:
        return MonthlyPaymentTimeline(project_id=project_id)
    first, last = min(pairs), max(pairs)
    months = month_range(date(first[0], first[1], 1), date(last[0], last[1], 1))
    by_code: dict[str, dict[str, float]] = {}
    code_total: dict[str, float] = {}
    for tl in timelines.values():
        for code, mmap in tl.by_code.items():
            bc = by_code.setdefault(code, {})
            for m, amt in mmap.items():
                bc[m] = round(bc.get(m, 0.0) + (amt or 0.0), 2)
            code_total[code] = round(code_total.get(code, 0.0) + tl.code_total.get(code, 0.0), 2)
    for code in by_code:
        by_code[code] = {m: round(by_code[code].get(m, 0.0), 2) for m in months}
    return MonthlyPaymentTimeline(
        project_id=project_id, months=months, by_code=by_code, code_total=code_total
    )
