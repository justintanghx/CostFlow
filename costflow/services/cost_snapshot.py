"""成本拍照(snapshot)装配 —— 大改造III D-M1a。

把某项目某时点的成本汇总(逐码 预算/已发生/动态)+ 项目信息 + 预算版本 装成**完整定格**的快照
dict(owner 决策 24: 改主数据不影响已生成的旧快照)。纯函数、可单测; 控制器在「拍照」时收集
``code_amounts``(= ``subject_amounts_by_code`` 该项目输出)、``project_info``(project_info_values)、
当前预算版本号、拍照人、时间戳后调用本函数, 把结果 JSON 序列化交 ``CostSnapshotDAO.create_snapshot``。
"""

from __future__ import annotations

SNAPSHOT_SCHEMA = 3  # v3: owner 2026-06-24 大改造, 每码增 unincurred/overrun/surplus 三个 display
# 旧 v2 schema 读取时回填(_legacy_backfill): unincurred=max(0,budget-incurred), surplus=max(0,budget-dynamic)


def _f(x) -> float:
    try:
        return round(float(x or 0.0), 2)
    except (TypeError, ValueError):
        return 0.0


def _backfill_three_cols_legacy(code_dict: dict) -> None:
    """v2 schema 老快照读取兜底: 按 budget/incurred/dynamic 反推 unincurred/overrun/surplus 三列。

    严格 > 规则 (owner 2026-06-24): >0 显, 否则 None(显示空白)。原地修改 code_dict, 加缺失键。
    """
    budget = _f(code_dict.get("budget"))
    incurred = _f(code_dict.get("incurred"))
    dynamic = _f(code_dict.get("dynamic"))
    has_budget = bool(code_dict.get("has_budget"))
    if "unincurred" not in code_dict:
        code_dict["unincurred"] = (
            round(budget - incurred, 2) if has_budget and budget > incurred else None
        )
    if "overrun" not in code_dict:
        code_dict["overrun"] = (
            round(dynamic - budget, 2) if has_budget and dynamic > budget else None
        )
    if "surplus" not in code_dict:
        code_dict["surplus"] = (
            round(budget - dynamic, 2) if has_budget and budget > dynamic else None
        )


def build_cost_snapshot(
    project_id: str,
    project_name: str,
    code_amounts: dict,
    project_info: dict | None = None,
    budget_version_id: str = "",
    author: str = "",
    captured_at: str = "",
) -> dict:
    """组装一条完整定格的成本快照 dict (v3, owner 2026-06-24 大改造)。

    ``code_amounts`` = ``{code: {budget, incurred, unincurred, dynamic, has_budget, desc,
    unincurred_display, overrun_display, surplus_display}}`` (``presenter.subject_amounts_by_code``
    该项目输出, 含三列 display 字段)。返回:
    ``{schema=3, project_id, project_name, captured_at, author, budget_version_id, project_info,
    codes:[{code, desc, budget, incurred, dynamic, unincurred, overrun, surplus, has_budget,
    fee_category}], totals:{budget, incurred, dynamic, unincurred, overrun, surplus}}``。
    codes 按 Cost Code 升序; totals = Σ 叶子 own (None 当 0 加)。
    """
    from costflow.cost_rollup import code_level

    codes: list = []
    tot_budget = tot_incurred = 0.0
    tot_un = 0.0
    tot_ovr = 0.0
    tot_sur = 0.0
    for code in sorted((code_amounts or {}).keys()):
        a = code_amounts[code] or {}
        budget = _f(a.get("budget"))  # own (各码不重叠, 供 Σ 合计 + 报告按 L1/费用类别聚合)
        incurred = _f(a.get("incurred"))  # own
        dynamic = _f(a.get("dynamic"))  # own (报告 large_deviation/aggregate 用; 不重叠可加)
        # owner 2026-06-26 (560 报障): 三列 display = 层级口径(二级算·一级汇总二级·三级空, None=空白)
        un_disp = a.get("unincurred_display")
        ovr_disp = a.get("overrun_display")
        sur_disp = a.get("surplus_display")
        codes.append(
            {
                "code": code,
                "desc": str(a.get("desc") or ""),
                "budget": budget,
                "incurred": incurred,
                "dynamic": dynamic,
                "unincurred": un_disp,  # None=空白 (层级口径)
                "overrun": ovr_disp,
                "surplus": sur_disp,
                "has_budget": bool(a.get("has_budget")),
                # 费用类别(科目口径冻结, 供报告饼图; subject_amounts_by_code 已算好)。
                "fee_category": str(a.get("fee_category") or ""),
            }
        )
        tot_budget += budget
        tot_incurred += incurred
        # owner 2026-06-26: 合计三列 = Σ 二级(层级口径)。只累加二级码(一级=Σ二级 不重复加) + 被手改的
        # 一级(其下二级已清空, 由一级承载)。三级为 None 自然不计。动态合计 = 已发生合计 + 待发生合计。
        _lvl = code_level(code)
        _is_l1_ov = _lvl == 1 and a.get("override") not in (None, "")
        if _lvl == 2 or _is_l1_ov:
            if un_disp is not None:
                tot_un += float(un_disp)
            if ovr_disp is not None:
                tot_ovr += float(ovr_disp)
            if sur_disp is not None:
                tot_sur += float(sur_disp)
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
            # owner 2026-06-26 大改造(560): 合计 = Σ 二级(退役旧 Σ叶子); 动态 = 已发生 + 待发生(Σ二级)。
            "dynamic": round(tot_incurred + tot_un, 2),
            "unincurred": round(tot_un, 2),
            "overrun": round(tot_ovr, 2),
            "surplus": round(tot_sur, 2),
        },
    }


def upgrade_snapshot_in_place(snapshot: dict) -> dict:
    """读取兜底: 若 snapshot.schema < 3, 给每个 code 回填 unincurred/overrun/surplus 三列;
    顺手补 totals 三列(若缺)。原地修改 snapshot 并返回; 已是 v3 则不动。"""
    if not isinstance(snapshot, dict):
        return snapshot
    schema = int(snapshot.get("schema") or 0)
    if schema >= SNAPSHOT_SCHEMA:
        return snapshot
    codes = snapshot.get("codes") or []
    tot_un = tot_ovr = tot_sur = 0.0
    for c in codes:
        _backfill_three_cols_legacy(c)
        if c.get("unincurred") is not None:
            tot_un += float(c["unincurred"])
        if c.get("overrun") is not None:
            tot_ovr += float(c["overrun"])
        if c.get("surplus") is not None:
            tot_sur += float(c["surplus"])
    totals = snapshot.setdefault("totals", {})
    totals.setdefault("unincurred", round(tot_un, 2))
    totals.setdefault("overrun", round(tot_ovr, 2))
    totals.setdefault("surplus", round(tot_sur, 2))
    snapshot["schema_upgraded_at_read"] = True
    return snapshot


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
    tot_budget = tot_incurred = tot_dynamic = 0.0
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
        tot_dynamic += _f(c.get("dynamic"))
    # owner 2026-06-24 大改造: 换预算后, 三列 (unincurred/overrun/surplus) 必须按新预算重算
    # (旧值是按定格快照的预算算的, 换预算后已失效)。严格 > 规则: > 时显, 否则 None。
    tot_un = tot_ovr = tot_sur = 0.0
    for c in codes_out:
        bud = _f(c.get("budget"))
        inc = _f(c.get("incurred"))
        dyn = _f(c.get("dynamic"))
        has_b = bool(c.get("has_budget"))
        c["unincurred"] = round(bud - inc, 2) if has_b and bud > inc else None
        c["overrun"] = round(dyn - bud, 2) if has_b and dyn > bud else None
        c["surplus"] = round(bud - dyn, 2) if has_b and bud > dyn else None
        if c["unincurred"] is not None:
            tot_un += float(c["unincurred"])
        if c["overrun"] is not None:
            tot_ovr += float(c["overrun"])
        if c["surplus"] is not None:
            tot_sur += float(c["surplus"])
    snap["codes"] = codes_out
    snap["totals"] = {
        "budget": round(tot_budget, 2),
        "incurred": round(tot_incurred, 2),
        # owner 2026-06-24 大改造: totals = Σ 叶子 own (退役 e0a9982 逐级口径)
        "dynamic": round(tot_dynamic, 2),
        "unincurred": round(tot_un, 2),
        "overrun": round(tot_ovr, 2),
        "surplus": round(tot_sur, 2),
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
