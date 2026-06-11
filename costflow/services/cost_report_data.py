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
            l1, {"desc": str(desc_by_code.get(l1, "") or ""), "budget": 0.0, "dynamic": 0.0}
        )
        o["budget"] += _f(c.get("budget"))
        o["dynamic"] += _f(c.get("dynamic"))
    for o in out.values():
        o["budget"] = round(o["budget"], 2)
        o["dynamic"] = round(o["dynamic"], 2)
    return out


def aggregate_by_fee_category(snapshot: dict) -> dict:
    """动态成本按费用类别合计 → ``{费用类别: dynamic}``(含全部 FEE_CATEGORIES, 缺省 0)。

    费用类别用快照**冻结的** ``fee_category``(拍照时 subject_amounts_by_code 已按合同台账拆分额
    判分包商/否则按码判人工材料其他, 与费用类别视角同口径)。旧快照无 fee_category 时退回按码/描述
    分类(此时不据 incurred 判分包商——incurred 含无合同付款, 据它判会把直付码误判分包商)。
    """
    out = {cat: 0.0 for cat in FEE_CATEGORIES}
    for c in (snapshot or {}).get("codes", []) or []:
        cat = str(c.get("fee_category") or "") or classify_fee_category(
            str(c.get("code") or ""), str(c.get("desc") or ""), 0.0
        )
        out[cat] = out.get(cat, 0.0) + _f(c.get("dynamic"))
    return {k: round(v, 2) for k, v in out.items()}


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
