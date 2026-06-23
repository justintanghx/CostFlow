"""成本拍照(snapshot)装配 —— 大改造III D-M1a。

把某项目某时点的成本汇总(逐码 预算/已发生/动态)+ 项目信息 + 预算版本 装成**完整定格**的快照
dict(owner 决策 24: 改主数据不影响已生成的旧快照)。纯函数、可单测; 控制器在「拍照」时收集
``code_amounts``(= ``subject_amounts_by_code`` 该项目输出)、``project_info``(project_info_values)、
当前预算版本号、拍照人、时间戳后调用本函数, 把结果 JSON 序列化交 ``CostSnapshotDAO.create_snapshot``。
"""

from __future__ import annotations

SNAPSHOT_SCHEMA = 2  # v2: 每码增 fee_category(费用类别, 供报告饼图; 大改造III D 复核修)


def _f(x) -> float:
    try:
        return round(float(x or 0.0), 2)
    except (TypeError, ValueError):
        return 0.0


def build_cost_snapshot(
    project_id: str,
    project_name: str,
    code_amounts: dict,
    project_info: dict | None = None,
    budget_version_id: str = "",
    author: str = "",
    captured_at: str = "",
) -> dict:
    """组装一条完整定格的成本快照 dict。

    ``code_amounts`` = ``{code: {budget, incurred, unincurred, dynamic, has_budget, desc}}``
    (``presenter.subject_amounts_by_code`` 该项目输出)。返回:
    ``{schema, project_id, project_name, captured_at, author, budget_version_id, project_info,
    codes:[{code, desc, budget, incurred, dynamic, has_budget}], totals:{budget, incurred, dynamic}}``。
    codes 按 Cost Code 升序稳定; totals 为各码合计(叶子码口径, 与科目视角一致)。
    """
    codes: list = []
    tot_budget = tot_incurred = 0.0
    for code in sorted((code_amounts or {}).keys()):
        a = code_amounts[code] or {}
        budget = _f(a.get("budget"))
        incurred = _f(a.get("incurred"))
        dynamic = _f(a.get("dynamic"))
        codes.append(
            {
                "code": code,
                "desc": str(a.get("desc") or ""),
                "budget": budget,
                "incurred": incurred,
                "dynamic": dynamic,
                "has_budget": bool(a.get("has_budget")),
                # 费用类别(科目口径冻结, 供报告饼图; subject_amounts_by_code 已算好)。
                "fee_category": str(a.get("fee_category") or ""),
            }
        )
        tot_budget += budget
        tot_incurred += incurred
    return {
        "schema": SNAPSHOT_SCHEMA,
        "project_id": str(project_id or ""),
        "project_name": str(project_name or ""),
        "captured_at": str(captured_at or ""),
        "author": str(author or ""),
        "budget_version_id": str(budget_version_id or ""),
        "project_info": dict(project_info or {}),
        "codes": codes,
        "totals": {
            "budget": round(tot_budget, 2),
            "incurred": round(tot_incurred, 2),
            # 总动态 = 科目视角合计口径: 已发生 + max(0,预算−已发生)。**不是**各码 own 动态之和(那样未超支码
            # 的待发生会被逐个累加 → 总额虚高, 与科目视角合计/状态栏不一致)。报告 total_dynamic 同此口径。
            "dynamic": round(tot_incurred + max(0.0, tot_budget - tot_incurred), 2),
        },
    }


def patch_snapshot_budget(snapshot: dict, budget_amounts: dict) -> dict:
    """成本后评估「独立选预算版本」(全量上云批 2026-06-17): 用所选预算版本的逐码预算替换快照里
    定格的预算, **动态成本侧(已发生/动态/费用类别)仍取快照本身**。返回新 dict(不改原快照)。

    ``budget_amounts`` = ``{code: {budget, has_budget, desc, fee_category}}``——即
    ``presenter.subject_amounts_by_code`` 对「所选预算版本 + 空 flat」的输出(仅取预算侧, 与科目视角
    同口径含父子去重)。codes = 快照码 ∪ 预算码: 预算侧取 budget_amounts, 已发生/动态取快照(缺则 0)。"""
    snap = dict(snapshot or {})
    by_code = {c.get("code"): dict(c) for c in (snapshot or {}).get("codes", []) or []}
    bmap = budget_amounts or {}
    codes_out: list = []
    tot_budget = tot_incurred = 0.0
    for code in sorted(set(by_code) | set(bmap)):
        c = dict(by_code.get(code) or {"code": code, "incurred": 0.0, "dynamic": 0.0})
        b = bmap.get(code) or {}
        c["code"] = code
        c["budget"] = _f(b.get("budget"))
        c["has_budget"] = bool(b.get("has_budget")) if code in bmap else False
        if not c.get("desc"):
            c["desc"] = str(b.get("desc") or "")
        if not c.get("fee_category"):
            c["fee_category"] = str(b.get("fee_category") or "")
        codes_out.append(c)
        tot_budget += _f(c.get("budget"))
        tot_incurred += _f(c.get("incurred"))
    snap["codes"] = codes_out
    snap["totals"] = {
        "budget": round(tot_budget, 2),
        "incurred": round(tot_incurred, 2),
        # 总动态 = 科目视角合计口径(已发生 + max(0,预算−已发生)), 非各码动态之和。
        "dynamic": round(tot_incurred + max(0.0, tot_budget - tot_incurred), 2),
    }
    return snap


def snapshot_overrun_rows(snapshot: dict) -> list:
    """成本预警(决策 21): 返回快照里 动态成本 > 预算 的码行(超支), 按超支额降序。

    每行 ``{code, desc, budget, dynamic, overrun}``(overrun = dynamic - budget > 0)。报告「成本预警」节
    据此标红。无预算(has_budget=False)的码不预警(无对比基准)。"""
    rows: list = []
    for c in (snapshot or {}).get("codes", []) or []:
        if not c.get("has_budget"):
            continue
        budget = _f(c.get("budget"))
        dynamic = _f(c.get("dynamic"))
        if dynamic > budget:
            rows.append(
                {
                    "code": c.get("code", ""),
                    "desc": c.get("desc", ""),
                    "budget": budget,
                    "dynamic": dynamic,
                    "overrun": round(dynamic - budget, 2),
                }
            )
    rows.sort(key=lambda r: r["overrun"], reverse=True)
    return rows


def compare_snapshots(current: dict, previous: dict | None) -> dict:
    """对比 本次 vs 上次拍照(同项目)的动态成本 —— 报告「上期对比」节数据层(大改造III D-M2a)。

    返回 ``{by_code:[{code, desc, dynamic_now, dynamic_prev, delta}], totals:{dynamic_now,
    dynamic_prev, delta}, has_previous}``。``by_code`` 含两侧出现过的全部码(升序); 新增码
    prev=0、消失码 now=0; delta = now - prev(正=增, 负=减)。无上次拍照时 has_previous=False
    且各 prev=0(delta=now)。纯函数、可单测。"""
    cur_codes = {c.get("code"): c for c in (current or {}).get("codes", []) or []}
    prev_codes = (
        {c.get("code"): c for c in (previous or {}).get("codes", []) or []} if previous else {}
    )
    by_code: list = []
    tot_now = tot_prev = 0.0
    for code in sorted(set(cur_codes) | set(prev_codes)):
        cur = cur_codes.get(code) or {}
        prev = prev_codes.get(code) or {}
        dyn_now = _f(cur.get("dynamic"))
        dyn_prev = _f(prev.get("dynamic"))
        by_code.append(
            {
                "code": code,
                "desc": str(cur.get("desc") or prev.get("desc") or ""),
                "dynamic_now": dyn_now,
                "dynamic_prev": dyn_prev,
                "delta": round(dyn_now - dyn_prev, 2),
            }
        )
        tot_now += dyn_now
        tot_prev += dyn_prev
    return {
        "by_code": by_code,
        "totals": {
            "dynamic_now": round(tot_now, 2),
            "dynamic_prev": round(tot_prev, 2),
            "delta": round(tot_now - tot_prev, 2),
        },
        "has_previous": bool(previous),
    }
