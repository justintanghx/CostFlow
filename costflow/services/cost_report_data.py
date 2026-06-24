"""成本报告聚合数据层 —— 大改造III D-M2b。

把成本快照(``build_cost_snapshot`` 输出)聚合成报告各节/图表需要的形状, 纯函数、可测、无 Qt 依赖:
- ``aggregate_by_l1``         一级科目(L1=aa-00-0000)预算/动态(决策 26 汇总粒度; 柱线图 a/b 源)
- ``aggregate_by_fee_category`` 动态成本按费用类别(人工/材料/分包/其他, 决策 27 饼图源)
- ``large_deviation_rows``    关键明细: 预算-动态 绝对偏差最大的码(决策 26 关键明细)
- ``snapshot_history_series`` 历次拍照 总动态序列 + 预算横线(决策 28 图 c 源)
金额一律来自快照(完整定格, 决策 24); 费用类别报告时分类不改快照 schema。
"""

from __future__ import annotations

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


def level_dynamic(incurred, budget) -> float:
    """某层级(总额/一级/二级/费用类别)的动态成本 = 已发生 + 待发生; 待发生 = max(0, 预算 − 已发生)。

    ★owner 2026-06-23 铁律: 动态成本一律**以科目视角口径为准**, 成本报告只取数汇总、绝不自创算法。
    科目视角在**每一级**都按「该级预算 − 该级已发生」算待发生(presenter._build_cost_code_view 父级行同此),
    **不是**把各叶子码的待发生逐个相加(那样未超支码的剩余预算会被累加 → 总额虚高, 与科目视角合计/状态栏
    对不上)。本函数即该级口径, 供报告各级(总额/一级/费用类别/后评估层级)统一调用, 保证报告数字==科目视角。"""
    inc = _f(incurred)
    return round(inc + max(0.0, _f(budget) - inc), 2)


def total_dynamic(totals: dict) -> float:
    """报告总动态成本(=科目视角合计行/状态栏口径): 总已发生 + max(0, 总预算 − 总已发生)。

    **不取** ``totals['dynamic']``(那是各码 own 动态之和=逐叶子待发生相加, 与科目视角合计不一致)。"""
    t = totals or {}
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
    """预算按费用类别合计 → ``{费用类别: budget}``(同 aggregate_by_fee_category 口径, 取 budget)。"""
    out = {cat: 0.0 for cat in FEE_CATEGORIES}
    for c in (snapshot or {}).get("codes", []) or []:
        cat = str(c.get("fee_category") or "") or classify_fee_category(
            str(c.get("code") or ""), str(c.get("desc") or ""), 0.0
        )
        out[cat] = out.get(cat, 0.0) + _f(c.get("budget"))
    return {k: round(v, 2) for k, v in out.items()}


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


def code_hierarchy_rows(snapshot: dict, desc_by_code: dict | None = None, area: float = 0.0) -> list:
    """逐 一级/二级/三级 科目明细(后评估§三): L1 汇总行 → 其 L2 汇总行 → 其 L3 叶子行。

    每行 ``{level(1/2/3), code, desc, budget, budget_per_area, dynamic, dynamic_per_area,
    deviation, reason, analysis}``。L1/L2 行金额 = 其下叶子求和; L3 = 叶子本身。按码升序。
    """
    desc_by_code = desc_by_code or {}
    leaves = list((snapshot or {}).get("codes", []) or [])
    # 分组: L1 -> L2 -> [leaf]
    tree: dict = {}
    for c in leaves:
        code = str(c.get("code") or "")
        l1 = l1_of(code)
        l2 = l2_of(code)
        if not l1:
            continue
        tree.setdefault(l1, {}).setdefault(l2, []).append(c)

    def _row(level, code, desc, b, d):
        # owner 2026-06-24 大改造规则 7: 报告同 加「预算结余」列, 与「预算超支」严格 > 互斥。
        # 严格 > 显, 否则 None (报告渲染层把 None 渲染成"—"或空)。
        overrun = round(d - b, 2) if b > 0 and d > b else None
        surplus = round(b - d, 2) if b > 0 and b > d else None
        return {
            "level": level,
            "code": code,
            "desc": desc or code,
            "budget": round(b, 2),
            "budget_per_area": _ratio(b, area),
            "dynamic": round(d, 2),
            "dynamic_per_area": _ratio(d, area),
            "deviation": round(d - b, 2),  # 保留旧字段 (向后兼容; 带符号 = 动态-预算)
            "overrun": overrun,  # 新 (严格 > 显, 否则 None)
            "surplus": surplus,  # 新
            "reason": deviation_reason(b, d, has_budget=b > 0),
            "analysis": summary_analysis(b, d, has_budget=b > 0),
        }

    out: list = []
    for l1 in sorted(tree):
        leaves1 = [c for l2 in tree[l1].values() for c in l2]
        l1_b = sum(_f(c.get("budget")) for c in leaves1)
        l1_inc = sum(_f(c.get("incurred")) for c in leaves1)
        # L1/L2 动态 = 该级「已发生 + max(0,预算−已发生)」(科目视角逐级口径), 非子级动态之和。
        out.append(_row(1, l1, desc_by_code.get(l1, "") or l1, l1_b, level_dynamic(l1_inc, l1_b)))
        for l2 in sorted(tree[l1]):
            leaves2 = tree[l1][l2]
            l2_b = sum(_f(c.get("budget")) for c in leaves2)
            l2_inc = sum(_f(c.get("incurred")) for c in leaves2)
            out.append(_row(2, l2, desc_by_code.get(l2, "") or l2, l2_b, level_dynamic(l2_inc, l2_b)))
            for c in sorted(leaves2, key=lambda x: str(x.get("code") or "")):
                out.append(
                    _row(
                        3,
                        str(c.get("code") or ""),
                        str(c.get("desc") or ""),
                        _f(c.get("budget")),
                        _f(c.get("dynamic")),
                    )
                )
    return out


def aggregate_by_l1(snapshot: dict, desc_by_code: dict | None = None) -> dict:
    """逐码预算/动态按一级科目合并 → ``{l1_code: {desc, budget, dynamic}}``。

    ``desc_by_code`` 可给 L1 中文名(当前字典, 仅标签非金额, 不破坏定格); 缺省用 L1 码本身。
    """
    desc_by_code = desc_by_code or {}
    out: dict = {}
    for c in (snapshot or {}).get("codes", []) or []:
        l1 = l1_of(c.get("code"))
        if not l1:
            continue
        o = out.setdefault(
            l1,
            {"desc": str(desc_by_code.get(l1, "") or ""), "budget": 0.0, "incurred": 0.0},
        )
        o["budget"] += _f(c.get("budget"))
        o["incurred"] += _f(c.get("incurred"))
    for o in out.values():
        o["budget"] = round(o["budget"], 2)
        o["incurred"] = round(o["incurred"], 2)
        # 动态 = 该一级「已发生 + max(0,预算−已发生)」(科目视角逐级口径), 非各码动态之和。
        o["dynamic"] = level_dynamic(o["incurred"], o["budget"])
    return out


def aggregate_by_fee_category(snapshot: dict) -> dict:
    """动态成本按费用类别合计 → ``{费用类别: dynamic}``(含全部 FEE_CATEGORIES, 缺省 0)。

    费用类别用快照**冻结的** ``fee_category``(拍照时 subject_amounts_by_code 已按合同台账拆分额
    判分包商/否则按码判人工材料其他, 与费用类别视角同口径)。旧快照无 fee_category 时退回按码/描述
    分类(此时不据 incurred 判分包商——incurred 含无合同付款, 据它判会把直付码误判分包商)。
    """
    inc = {cat: 0.0 for cat in FEE_CATEGORIES}
    bud = {cat: 0.0 for cat in FEE_CATEGORIES}
    for c in (snapshot or {}).get("codes", []) or []:
        cat = str(c.get("fee_category") or "") or classify_fee_category(
            str(c.get("code") or ""), str(c.get("desc") or ""), 0.0
        )
        inc[cat] = inc.get(cat, 0.0) + _f(c.get("incurred"))
        bud[cat] = bud.get(cat, 0.0) + _f(c.get("budget"))
    # 动态 = 每类「该类已发生 + max(0,该类预算−该类已发生)」(科目视角逐级口径), 非各码动态之和。
    return {k: level_dynamic(inc[k], bud.get(k, 0.0)) for k in inc}


def large_deviation_rows(snapshot: dict, top_n: int = 10) -> list:
    """关键明细: 有预算且 动态≠预算 的码, 按 |动态-预算| 降序取前 ``top_n``。

    每行 ``{code, desc, budget, dynamic, deviation}``(deviation = dynamic - budget, 正=超/负=省)。
    ``top_n<=0`` 返回全部。无预算码不计(无对比基准)。
    """
    rows: list = []
    for c in (snapshot or {}).get("codes", []) or []:
        if not c.get("has_budget"):
            continue
        budget = _f(c.get("budget"))
        dynamic = _f(c.get("dynamic"))
        dev = round(dynamic - budget, 2)
        if dev == 0:
            continue
        rows.append(
            {
                "code": c.get("code", ""),
                "desc": c.get("desc", ""),
                "budget": budget,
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
