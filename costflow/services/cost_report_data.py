"""成本报告聚合数据层 —— 大改造III D-M2b。

把成本快照(``build_cost_snapshot`` 输出)聚合成报告各节/图表需要的形状, 纯函数、可测、无 Qt 依赖:
- ``aggregate_by_l1``         一级科目(L1=aa-00-0000)预算/动态(决策 26 汇总粒度; 柱线图 a/b 源)
- ``aggregate_incurred_by_fee_category`` 已发生按费用类别归集；类别动态无权威分配依据
- ``large_deviation_rows``    关键明细: 预算-动态 绝对偏差最大的码(决策 26 关键明细)
- ``snapshot_history_series`` 历次拍照 总动态序列 + 预算横线(决策 28 图 c 源)
金额一律来自快照(完整定格, 决策 24); 费用类别报告时分类不改快照 schema。
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime

from ..cost_logic import FEE_CATEGORIES, classify_fee_category


def _f(x) -> float:
    try:
        return round(float(x or 0.0), 2)
    except (TypeError, ValueError):
        return 0.0


def l1_of(code: str) -> str:
    """Cost Code → 一级科目键 ``aa-00-0000``(取首段); 空码返回空串。"""
    head = str(code or "").split("-")[0].strip()
    return f"{head}-00-0000" if head else ""


def l2_of(code: str) -> str:
    """Cost Code → 二级科目键 ``aa-bb-0000``(取前两段); 缺第二段补 00; 空码返回空串。"""
    parts = str(code or "").split("-")
    aa = parts[0].strip() if parts else ""
    if not aa:
        return ""
    bb = parts[1].strip() if len(parts) > 1 and parts[1].strip() else "00"
    return f"{aa}-{bb}-0000"


def _ratio(num: float, den: float):
    """num/den, den 为 0/缺失 → None(不可算单方)。"""
    return round(num / den, 2) if den else None


def _level_three_cols(snapshot: dict) -> dict:
    """读取快照中已冻结的科目层级金额，不在报告层重算。

    返回 ``{code: (待发生, 超支, 结余, 动态)}``。快照装配时已经使用与
    科目视角相同的单一计算规则；报告只做投影，避免同一科目在不同视角中得到
    不同结果。
    """
    from costflow.services.cost_snapshot import upgrade_snapshot_in_place

    normalized = upgrade_snapshot_in_place(deepcopy(snapshot or {}))
    return {
        str(c.get("code")): (
            c.get("unincurred"),
            c.get("overrun"),
            c.get("surplus"),
            _f(c.get("dynamic_display", c.get("dynamic"))),
        )
        for c in normalized.get("codes", []) or []
        if c.get("code")
    }


def level_dynamic(incurred, budget) -> float:
    """旧快照缺少待发生时，按科目层级回退计算动态成本。

    ★owner 2026-06-23 铁律: 动态成本一律**以科目视角口径为准**, 成本报告只取数汇总、绝不自创算法。
    科目视角在**每一级**都按「该级预算 − 该级已发生」算待发生(presenter._build_cost_code_view 父级行同此),
    **不是**把各叶子码的待发生逐个相加(那样未超支码的剩余预算会被累加 → 总额虚高, 与科目视角合计/状态栏
    对不上)。本函数仅用于没有冻结动态/待发生字段的历史科目快照兼容；费用类别没有待发生分配，
    不得调用本函数合成类别动态成本。"""
    inc = _f(incurred)
    return round(inc + max(0.0, _f(budget) - inc), 2)


def total_dynamic(totals: dict) -> float:
    """报告总动态成本(=科目视角合计行/状态栏口径)。

    优先使用快照冻结的 ``dynamic``。若早期快照只冻结了已发生与待发生，
    则使用恒等式 ``dynamic = incurred + pending``；只有连待发生都不存在的极早
    格式才使用兼容性回退公式。"""
    t = totals or {}
    if t.get("dynamic") is not None:
        return _f(t.get("dynamic"))
    if "unincurred" in t:
        return round(_f(t.get("incurred")) + _f(t.get("unincurred")), 2)
    if "pending" in t:
        return round(_f(t.get("incurred")) + _f(t.get("pending")), 2)
    return level_dynamic(t.get("incurred"), t.get("budget"))


def budget_exec_ratio(totals: dict):
    """预算执行比例 = 总动态 ÷ 总预算(科目视角口径, 见 total_dynamic); 无预算 → None。"""
    t = totals or {}
    b = _f(t.get("budget"))
    return round(total_dynamic(t) / b, 4) if b else None


def deviation_reason(budget: float, dynamic: float, *, has_budget: bool = True) -> str:
    """规则化「差异原因」一句话(科目视角口径, 无 AI): 超支/结余/未发生/无基准。"""
    b = _f(budget)
    d = _f(dynamic)
    if not has_budget or b == 0:
        if d > 0:
            return f"无预算基准，本期已发生动态成本 {d:,.0f}（建议补预算对比）"
        return "无预算、本期未发生"
    if d == 0:
        return f"本期尚未发生（预算 {b:,.0f}）"
    dev = d - b
    pct = dev / b * 100
    if dev > 0:
        return f"超预算 {dev:,.0f}（{pct:+.1f}%）"
    if dev < 0:
        return f"结余 {-dev:,.0f}（{pct:.1f}%）"
    return "与预算持平"


def summary_analysis(budget: float, dynamic: float, *, has_budget: bool = True) -> str:
    """规则化「总结分析」一句话(为什么超支/结余, 按偏差幅度分档; 后评估用)。"""
    b = _f(budget)
    d = _f(dynamic)
    if not has_budget or b == 0:
        return "缺预算基准，无法判断盈亏（建议补该科目预算）"
    if d == 0:
        return "本期未发生支出，预算尚未执行"
    pct = (d - b) / b * 100
    if pct > 20:
        return "显著超支：建议复核合同价/工程变更/现场签证，确认是否漏项或单价偏高"
    if pct > 5:
        return "轻度超支：在可控区间，关注后续是否继续扩大"
    if pct < -20:
        return "明显结余：预算可能偏高，或该范围尚未完工/未全部入账"
    if pct < -5:
        return "轻度结余：执行良好或部分范围未发生"
    return "基本符合预算，偏差在合理区间"


def aggregate_budget_by_fee_category(snapshot: dict) -> dict:
    """预算按冻结费用类别合计，只汇总不重叠的 own 预算事实。"""
    out = {cat: 0.0 for cat in FEE_CATEGORIES}
    from costflow.cost_rollup import budget_frontier_codes

    codes = (snapshot or {}).get("codes", []) or []
    frontier = (
        budget_frontier_codes(c.get("code") for c in codes if c.get("has_budget"))
        if int((snapshot or {}).get("schema") or 0) >= 6
        else {c.get("code") for c in codes}
    )
    for c in codes:
        cat = str(c.get("fee_category") or "") or classify_fee_category(
            str(c.get("code") or ""), str(c.get("desc") or ""), 0.0
        )
        if c.get("code") in frontier:
            out[cat] = out.get(cat, 0.0) + _f(c.get("budget"))
    return {k: round(v, 2) for k, v in out.items()}


def aggregate_incurred_by_fee_category(snapshot: dict) -> dict:
    """已发生按冻结费用类别合计，只汇总不重叠的 own 已发生事实。"""

    out = {cat: 0.0 for cat in FEE_CATEGORIES}
    for code in (snapshot or {}).get("codes", []) or []:
        category = str(code.get("fee_category") or "") or classify_fee_category(
            str(code.get("code") or ""), str(code.get("desc") or ""), 0.0
        )
        out[category] = out.get(category, 0.0) + _f(code.get("incurred"))
    return {category: round(value, 2) for category, value in out.items()}


def l1_detail_rows(snapshot: dict, desc_by_code: dict | None = None, area: float = 0.0) -> list:
    """逐一级科目明细行(动态报告§三): 预算/预算建面单方/动态/动态建面单方/差异/差异原因。

    ``area`` = 建筑面积(快照 project_info.building_area); 为 0 → 单方 None。按 L1 码升序。
    """
    agg = aggregate_by_l1(snapshot, desc_by_code)
    rows: list = []
    for k in sorted(agg):
        rec = agg[k]
        b = _f(rec.get("budget"))
        d = _f(rec.get("dynamic"))
        rows.append(
            {
                "code": k,
                "desc": rec.get("desc") or k,
                "budget": b,
                "budget_per_area": _ratio(b, area),
                "dynamic": d,
                "dynamic_per_area": _ratio(d, area),
                "deviation": round(d - b, 2),
                "reason": deviation_reason(b, d, has_budget=b > 0),
            }
        )
    return rows


def code_hierarchy_rows(
    snapshot: dict, desc_by_code: dict | None = None, area: float = 0.0
) -> list:
    """逐 一级/二级/三级 科目明细(后评估§三): L1 汇总行 → 其 L2 汇总行 → 其 L3 叶子行。

    每行 ``{level(1/2/3), code, desc, budget, budget_per_area, dynamic, dynamic_per_area,
    deviation, reason, analysis}``。金额直接取快照冻结的层级值；超支/结余及其
    原因文案只由 L1 行展示。按码升序。
    """
    from costflow.cost_rollup import code_level
    from costflow.services.cost_snapshot import upgrade_snapshot_in_place

    desc_by_code = desc_by_code or {}
    normalized = upgrade_snapshot_in_place(deepcopy(snapshot or {}))
    by_code = {
        str(item.get("code") or ""): item
        for item in normalized.get("codes", []) or []
        if str(item.get("code") or "")
    }
    three = _level_three_cols(normalized)
    tree: dict[str, dict[str, list[str]]] = {}
    for code in sorted(by_code):
        level = code_level(code)
        if level == 1:
            tree.setdefault(code, {})
        elif level == 2:
            tree.setdefault(l1_of(code), {}).setdefault(code, [])
        elif level == 3:
            tree.setdefault(l1_of(code), {}).setdefault(l2_of(code), []).append(code)

    def _row(level, code, desc):
        source = by_code.get(code, {})
        b = _f(
            source.get("budget")
            if level == 3
            else source.get("budget_display", source.get("budget"))
        )
        _un, overrun, surplus, d = three.get(code, (None, None, None, 0.0))
        show_variance = level in {1, 2}
        return {
            "level": level,
            "code": code,
            "desc": desc or code,
            "budget": round(b, 2),
            "budget_per_area": _ratio(b, area),
            "dynamic": round(_f(d), 2),
            "dynamic_per_area": _ratio(_f(d), area),
            "deviation": round(_f(d) - b, 2),  # 保留旧字段 (向后兼容; 带符号 = 动态-预算)
            "overrun": overrun if show_variance else None,
            "surplus": surplus if show_variance else None,
            "reason": (
                deviation_reason(b, _f(d), has_budget=b > 0)
                if show_variance
                else ""
            ),
            "analysis": (
                summary_analysis(b, _f(d), has_budget=b > 0)
                if show_variance
                else ""
            ),
        }

    out: list = []
    for l1 in sorted(tree):
        out.append(_row(1, l1, desc_by_code.get(l1, "") or by_code.get(l1, {}).get("desc") or l1))
        for l2 in sorted(tree[l1]):
            out.append(_row(2, l2, desc_by_code.get(l2, "") or by_code.get(l2, {}).get("desc") or l2))
            for code in sorted(tree[l1][l2]):
                out.append(_row(3, code, str(by_code.get(code, {}).get("desc") or "")))
    return out


def aggregate_by_l1(snapshot: dict, desc_by_code: dict | None = None) -> dict:
    """逐码预算/动态按一级科目合并 → ``{l1_code: {desc, budget, dynamic}}``。

    ``desc_by_code`` 可给 L1 中文名(当前字典, 仅标签非金额, 不破坏定格); 缺省用 L1 码本身。
    """
    desc_by_code = desc_by_code or {}
    # 一级动态取快照已冻结的层级口径，报告不另行重算。
    three = _level_three_cols(snapshot)
    from costflow.cost_rollup import budget_scope_values

    codes = (snapshot or {}).get("codes", []) or []
    budgets = budget_scope_values(
        {c["code"]: _f(c.get("budget")) for c in codes if c.get("code")},
        declared_codes=(c["code"] for c in codes if c.get("code") and c.get("has_budget")),
    )
    out: dict = {}
    for c in (snapshot or {}).get("codes", []) or []:
        l1 = l1_of(c.get("code"))
        if not l1:
            continue
        o = out.setdefault(
            l1,
            {"desc": str(desc_by_code.get(l1, "") or ""), "budget": 0.0, "incurred": 0.0},
        )
        if int((snapshot or {}).get("schema") or 0) >= 6:
            o["budget"] = budgets.get(l1, {}).get("budget", 0.0)
        else:
            o["budget"] += _f(c.get("budget"))
        o["incurred"] += _f(c.get("incurred"))
    for l1, o in out.items():
        o["budget"] = round(o["budget"], 2)
        o["incurred"] = round(o["incurred"], 2)
        o["dynamic"] = round(_f(three.get(l1, (None, None, None, o["incurred"]))[3]), 2)
    return out


def aggregate_by_fee_category(snapshot: dict) -> dict:
    """Return explicit unavailability for fee-category dynamic cost.

    Pending belongs to the Cost Code hierarchy and has no authoritative
    fee-category allocation. Dynamic, overrun and surplus therefore cannot be
    derived per category. This compatibility entry point fails closed instead
    of silently turning missing allocation into numeric zero.
    """

    del snapshot
    return {category: None for category in FEE_CATEGORIES}


def large_deviation_rows(snapshot: dict, top_n: int = 10) -> list:
    """关键明细: **一级科目**中有预算且 动态≠预算 的, 按 |动态-预算| 降序取前 ``top_n``。

    超支与结余的业务所有者只是 L1，因此报告的偏差明细也只读 L1，不再将
    L1/L2/L3 重叠列示。每行
    ``{code, desc, budget, dynamic, deviation}``(deviation = 动态-预算, 正=超/负=省)。``top_n<=0`` 全返。
    """
    from costflow.cost_rollup import code_level
    from costflow.services.cost_snapshot import upgrade_snapshot_in_place

    normalized = upgrade_snapshot_in_place(deepcopy(snapshot or {}))
    three = _level_three_cols(normalized)
    rows: list = []
    for c in normalized.get("codes", []) or []:
        code = str(c.get("code") or "")
        if code_level(code) != 1:
            continue
        b = _f(c.get("budget_display", c.get("budget")))
        if b <= 0:  # 无预算基准不计
            continue
        dynamic = round(_f(three.get(code, (None, None, None, 0.0))[3]), 2)
        dev = round(dynamic - b, 2)
        if dev == 0:
            continue
        rows.append(
            {
                "code": code,
                "desc": str(c.get("desc") or code),
                "budget": b,
                "dynamic": dynamic,
                "deviation": dev,
            }
        )
    rows.sort(key=lambda r: abs(r["deviation"]), reverse=True)
    return rows[:top_n] if top_n and top_n > 0 else rows


def _fmt_ts(ts) -> str:
    """unix 时间戳字符串 → ``YY-MM-DD HH:MM``(图轴/列表标签); 解析失败原样返回。"""
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return str(ts or "")


def snapshot_history_series(metas: list) -> dict:
    """历次拍照(同项目)→ 时间轴图 c 的序列。

    ``metas`` = ``[{captured_at, total_dynamic, total_budget}]``(任意顺序; 可直接喂
    CostSnapshotDAO 行 dict)。返回 ``{labels, dynamics, budget_line}``: 按 captured_at 升序;
    budget_line = 最新一次的 total_budget(决策 28「预算一条横线」)。
    """
    items = sorted(metas or [], key=lambda m: str(m.get("captured_at") or ""))
    labels = [_fmt_ts(m.get("captured_at")) for m in items]
    dynamics = [_f(m.get("total_dynamic")) for m in items]
    budgets = [_f(m.get("total_budget")) for m in items]
    return {
        "labels": labels,
        "dynamics": dynamics,
        "budget_line": budgets[-1] if budgets else 0.0,
    }
