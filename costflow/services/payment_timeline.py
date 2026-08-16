"""付款视角(需求1)按月支付金额聚合 —— 大改造III Batch C 数据层。

口径(与成本汇总一致): 只统计「计入动态成本」的取数叶子(level0 无需拆分行 + level3 拆分科目行,
即无子行的 split_row)的 ``split_amount``, 按其所属流程的支付日期(从 ``request_no`` 前 8 位解析)
归到月份桶, 按 (项目, 识别 Cost Code, 月份) 求和。月份标签形如 ``24M4``。

时间轴 = 该项目第一个计入动态的流程月 至 最后一个流程月(中间无支付的月补 0)。纯数据、可单测;
UI(视角列 + 柱线图)在后续步骤接入。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from ..constants import UNCATEGORIZED_COST_CODE_BUCKET_ID
from ..db import Database
from ..dynamic_cost import effective_in_dynamic, include_in_dynamic_overrides
from ..schema import record_id_for_key
from .project_views import _to_float

UNRECOGNIZED_CODE = UNCATEGORIZED_COST_CODE_BUCKET_ID

# 粒度(owner 决策: 付款视角可切 月/周/半月/季度)。
GRANULARITIES = ("month", "week", "half_month", "quarter")
GRANULARITY_LABELS = {"month": "月", "week": "周", "half_month": "半月", "quarter": "季度"}


def parse_payment_date(request_no: object) -> date | None:
    """流程支付日期 = ``request_no`` 前 8 位数字按 YYYYMMDD 解析(与 loader._parse_payment_date 同口径)。"""
    digits = re.sub(r"\D", "", str(request_no or ""))
    if len(digits) < 8:
        return None
    try:
        return datetime.strptime(digits[:8], "%Y%m%d").date()
    except ValueError:
        return None


def period_key(d: date, granularity: str = "month") -> str:
    """Return a language-neutral month/week/half-month/quarter identity."""
    if granularity == "quarter":
        return f"{d.year % 100}Q{(d.month - 1) // 3 + 1}"
    if granularity == "week":
        iso = d.isocalendar()
        return f"{iso[0] % 100}W{iso[1]:02d}"  # ISO 年/周(跨年边界按 ISO 年)
    if granularity == "half_month":
        return f"{d.year % 100}M{d.month}H{1 if d.day <= 15 else 2}"
    return f"{d.year % 100}M{d.month}"


def period_first_date(label: str, granularity: str = "month") -> date:
    """周期标签 → 该周期起始日(供跨项目汇总排序 + 连续区间重建)。"""
    s = str(label)
    if granularity == "quarter":
        yy, q = s.split("Q")
        return date(2000 + int(yy), (int(q) - 1) * 3 + 1, 1)
    if granularity == "week":
        yy, ww = s.split("W")
        return date.fromisocalendar(2000 + int(yy), int(ww), 1)
    if granularity == "half_month":
        match = re.fullmatch(r"(\d{2})M(\d+)(H[12]|[上下])", s)
        if match is None:
            raise ValueError("half-month period identity is invalid")
        yy, mm, half = match.groups()
        return date(2000 + int(yy), int(mm), 1 if half in {"H1", "上"} else 16)
    yy, mm = s.split("M")
    return date(2000 + int(yy), int(mm), 1)


def period_range(first: date, last: date, granularity: str = "month") -> list[str]:
    """first→last(闭区间)逐周期生成标签, 中间空周期补齐(补 0 用)。逐日去重, 保证连续有序。"""
    out: list[str] = []
    seen: set[str] = set()
    d = first
    while d <= last:
        k = period_key(d, granularity)
        if k not in seen:
            seen.add(k)
            out.append(k)
        d += timedelta(days=1)
    return out


def month_key(d: date) -> str:
    """``date`` → ``24M4``(向后兼容包装, = period_key month)。"""
    return period_key(d, "month")


def month_range(first: date, last: date) -> list[str]:
    """逐月标签(向后兼容包装, = period_range month)。"""
    return period_range(first, last, "month")


def period_label_for_language(label: str, granularity: str, language: str) -> str:
    """Render one stable period identity without changing its storage key."""

    value = str(label or "")
    if granularity != "half_month":
        return value
    match = re.fullmatch(r"(\d{2}M\d+)(H[12]|[上下])", value)
    if match is None:
        return value
    prefix, half = match.groups()
    half_number = 1 if half in {"H1", "上"} else 2
    return f"{prefix}{'上' if half_number == 1 else '下'}" if language == "zh" else f"{prefix} H{half_number}"


def _flow_value(row: object, key: str) -> object:
    if isinstance(row, dict):
        return row.get(key)
    if hasattr(row, "get"):
        value = row.get(key)
        if value not in (None, ""):
            return value
    effective = getattr(row, "effective", None)
    if isinstance(effective, dict) and key in effective:
        return effective.get(key)
    return getattr(row, key, "")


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
    granularity: str = "month",
    off_process_rows: list[dict] | None = None,
    flow_rows: Iterable[object] | None = None,
) -> dict[str, MonthlyPaymentTimeline]:
    """按 (项目, Cost Code, 周期) 聚合计入动态成本的叶子支付额。返回 {project_id: 时间轴}。

    ``project_ids`` 限定项目; ``record_keys`` 限定流程(用当前筛选的流程 record_key 集合, 让付款
    视角随项目筛选缩小范围)。两者皆 None = 全部。``granularity`` = 月/周/半月/季度(时间轴粒度)。

    ``off_process_rows``: 「无流程成本」行(dict: ``pid``/``code``/``amount``/``pay_date``, 调用方只传
    计入动态=是的)。它们不在 ``split_rows`` 表里(从不持久化), 故在此按支付时间(YYYYMMDD)同样分月计入,
    让付款视角把无流程成本算进对应月份。``record_keys`` 不作用于它们(显式补行); 但仍尊重 ``project_ids``。
    """
    flows = {str(_flow_value(r, "record_key") or ""): r for r in flow_rows or []}
    # owner 2026-06-25 口径统一: 取用户对各流程「是否计入动态」的手动覆盖(是/否), 与成本汇总同源。
    dyn_overrides = include_in_dynamic_overrides(db)
    # 逐视图体检(Phase 5): 排除软删 tombstone(is_deleted=1, 手动删除的拆分行), 与引擎 hydrate 同口径
    # (db.py SplitRowDAO), 否则被删的拆分行仍会被算进付款时间轴 → 月度金额虚高。
    split_rows = db.fetchall(
        "SELECT row_id, parent_row_id, recognized_cost_code, recognized_project_id, "
        "split_amount, record_key FROM split_rows WHERE COALESCE(is_deleted,0)=0"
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
        if flow is None:
            continue
        # owner 2026-06-25 口径统一: 尊重用户手动「是/否」覆盖(此前付款只看流程类型+状态自动判定, 漏读覆盖)。
        if not effective_in_dynamic(
            _flow_value(flow, "flow_type"),
            _flow_value(flow, "status"),
            dyn_overrides.get(record_id_for_key(rk)),
        ):
            continue
        d = parse_payment_date(_flow_value(flow, "request_no"))
        if d is None:
            continue
        code = str(r["recognized_cost_code"] or "").strip() or UNRECOGNIZED_CODE
        mk = period_key(d, granularity)
        acc.setdefault(pid, {}).setdefault(code, {})
        acc[pid][code][mk] = acc[pid][code].get(mk, 0.0) + _to_float(r["split_amount"])
        proj_dates.setdefault(pid, set()).add(d)

    # 无流程成本(off-process): 显式补行, 按支付时间同样分月计入(不受 record_keys 限制)。
    for opr in off_process_rows or []:
        pid = str(opr.get("pid") or "")
        if not pid or (project_ids is not None and pid not in project_ids):
            continue
        d = parse_payment_date(opr.get("pay_date", ""))
        if d is None:
            continue
        code = str(opr.get("code") or "").strip() or UNRECOGNIZED_CODE
        mk = period_key(d, granularity)
        acc.setdefault(pid, {}).setdefault(code, {})
        acc[pid][code][mk] = acc[pid][code].get(mk, 0.0) + _to_float(opr.get("amount"))
        proj_dates.setdefault(pid, set()).add(d)

    out: dict[str, MonthlyPaymentTimeline] = {}
    for pid, codes in acc.items():
        months = period_range(min(proj_dates[pid]), max(proj_dates[pid]), granularity)
        tl = MonthlyPaymentTimeline(project_id=pid, months=months)
        for code, mmap in codes.items():
            tl.by_code[code] = {m: round(mmap.get(m, 0.0), 2) for m in months}
            tl.code_total[code] = round(sum(mmap.values()), 2)
        out[pid] = tl
    return out


def merge_timelines(
    timelines: dict[str, MonthlyPaymentTimeline],
    *,
    project_id: str = "(汇总)",
    granularity: str = "month",
) -> MonthlyPaymentTimeline:
    """把多项目时间轴并成一张「汇总」时间轴: 周期取全体并集(连续), 各 Cost Code 跨项目逐周期相加。"""
    dates = [period_first_date(mk, granularity) for tl in timelines.values() for mk in tl.months]
    if not dates:
        return MonthlyPaymentTimeline(project_id=project_id)
    months = period_range(min(dates), max(dates), granularity)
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
