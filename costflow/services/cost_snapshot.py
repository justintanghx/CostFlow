"""成本拍照(snapshot)装配 —— 大改造III D-M1a。

把某项目某时点的成本汇总(逐码 预算/已发生/动态)+ 项目信息 + 预算版本 装成**完整定格**的快照
dict(owner 决策 24: 改主数据不影响已生成的旧快照)。纯函数、可单测; 控制器在「拍照」时收集
``code_amounts``(= ``subject_amounts_by_code`` 该项目输出)、``project_info``(project_info_values)、
当前预算版本号、拍照人、时间戳后调用本函数, 把结果 JSON 序列化交 ``CostSnapshotDAO.create_snapshot``。
"""

from __future__ import annotations

from copy import deepcopy

SNAPSHOT_SCHEMA = 4  # v4: pending/overrun/surplus totals have one L1 owner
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


def _ensure_hierarchy_rows(codes: list[dict]) -> list[dict]:
    """Ensure every standard cost-code branch has its L1/L2 display rows."""

    from costflow.cost_rollup import code_ancestors

    by_code = {
        str(row.get("code") or ""): row
        for row in codes
        if str(row.get("code") or "")
    }
    for code in tuple(by_code):
        for ancestor in code_ancestors(code):
            if ancestor in by_code:
                continue
            row = {
                "code": ancestor,
                "desc": "",
                "budget": 0.0,
                "incurred": 0.0,
                "dynamic": 0.0,
                "has_budget": False,
                "fee_category": "",
            }
            by_code[ancestor] = row
            codes.append(row)
    codes.sort(key=lambda row: str(row.get("code") or ""))
    return codes


def _snapshot_rollup(codes: list[dict]):
    """Return bottom-up budget/incurred displays and the L1 financial tuple."""

    from costflow.cost_rollup import (
        budget_leaf_codes,
        hierarchy_rollup,
        three_cols_by_level,
    )

    targets = {
        str(row.get("code") or "")
        for row in codes
        if str(row.get("code") or "")
    }
    own_budget = {
        str(row.get("code") or ""): _f(row.get("budget"))
        for row in codes
        if str(row.get("code") or "")
    }
    declared_budget_codes = {
        str(row.get("code") or "")
        for row in codes
        if str(row.get("code") or "") and bool(row.get("has_budget"))
    }
    budget_leaves = budget_leaf_codes(
        own_budget,
        declared_codes=declared_budget_codes,
    )
    rolled_budget = hierarchy_rollup(
        {code: {"budget": own_budget.get(code, 0.0)} for code in budget_leaves},
        target_codes=targets,
    )
    rolled_presence = hierarchy_rollup(
        {code: {"present": 1.0} for code in budget_leaves},
        target_codes=targets,
    )
    rolled_incurred = hierarchy_rollup(
        {
            str(row.get("code") or ""): {"incurred": _f(row.get("incurred"))}
            for row in codes
            if str(row.get("code") or "")
        },
        target_codes=targets,
    )
    budget_display = {
        code: _f(values.get("budget"))
        for code, values in rolled_budget.items()
    }
    incurred_display = {
        code: _f(values.get("incurred"))
        for code, values in rolled_incurred.items()
    }
    budget_presence = {
        code: bool(values.get("present"))
        for code, values in rolled_presence.items()
    }
    three = three_cols_by_level(
        incurred_display,
        budget_display,
        budget_presence_by_code=budget_presence,
        target_codes=targets,
    )
    return (
        budget_leaves,
        budget_display,
        budget_presence,
        three,
    )


def _snapshot_totals(codes: list[dict], budget_leaves: set[str]) -> dict:
    """Calculate totals once, with L1 as the only pending/variance owner."""

    from costflow.cost_rollup import code_level

    budget = round(
        sum(
            _f(row.get("budget"))
            for row in codes
            if str(row.get("code") or "") in budget_leaves
        ),
        2,
    )
    incurred = round(sum(_f(row.get("incurred")) for row in codes), 2)
    l1_rows = [
        row
        for row in codes
        if code_level(str(row.get("code") or "")) == 1
    ]
    pending = round(sum(_f(row.get("unincurred")) for row in l1_rows), 2)
    overrun = round(sum(_f(row.get("overrun")) for row in l1_rows), 2)
    surplus = round(sum(_f(row.get("surplus")) for row in l1_rows), 2)
    return {
        "budget": budget,
        "incurred": incurred,
        "dynamic": round(incurred + pending, 2),
        "unincurred": pending,
        "overrun": overrun,
        "surplus": surplus,
    }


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

    ``code_amounts`` = ``{code: {budget, incurred, unincurred, dynamic, has_budget, desc,
    unincurred_display, overrun_display, surplus_display}}`` (``presenter.subject_amounts_by_code``
    该项目输出, 含三列 display 字段)。返回:
    ``{schema=4, project_id, project_name, captured_at, author, budget_version_id, project_info,
    codes:[{code, desc, budget, incurred, dynamic, unincurred, overrun, surplus, has_budget,
    fee_category}], totals:{budget, incurred, dynamic, unincurred, overrun, surplus}}``。
    codes 按 Cost Code 升序; totals = Σ 叶子 own (None 当 0 加)。
    """
    codes: list = []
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
                "budget_display": _f(a.get("budget_display", budget)),
                "incurred": incurred,
                "dynamic": dynamic,
                "dynamic_display": _f(a.get("dynamic_display", dynamic)),
                "unincurred": un_disp,  # None=空白 (层级口径)
                "overrun": ovr_disp,
                "surplus": sur_disp,
                "has_budget": bool(a.get("has_budget")),
                "has_budget_display": bool(
                    a.get("has_budget_display", a.get("has_budget"))
                ),
                # 费用类别(科目口径冻结, 供报告饼图; subject_amounts_by_code 已算好)。
                "fee_category": str(a.get("fee_category") or ""),
                "_provided_budget_display": "budget_display" in a,
                "_provided_has_budget_display": "has_budget_display" in a,
                "_provided_dynamic_display": "dynamic_display" in a,
                "_provided_unincurred": "unincurred_display" in a,
                "_provided_overrun": "overrun_display" in a,
                "_provided_surplus": "surplus_display" in a,
            }
        )
    _ensure_hierarchy_rows(codes)
    budget_leaves, budget_display, budget_presence, three = _snapshot_rollup(codes)
    from costflow.cost_rollup import code_level

    for row in codes:
        code = str(row.get("code") or "")
        pending, overrun, surplus, dynamic_display = three.get(
            code,
            (None, None, None, _f(row.get("dynamic"))),
        )
        if not row.pop("_provided_budget_display", False):
            row["budget_display"] = budget_display.get(code, 0.0)
        if not row.pop("_provided_dynamic_display", False):
            row["dynamic_display"] = dynamic_display
        if not row.pop("_provided_has_budget_display", False):
            row["has_budget_display"] = budget_presence.get(code, False)
        if not row.pop("_provided_unincurred", False):
            row["unincurred"] = pending
        if code_level(code) == 1:
            if not row.pop("_provided_overrun", False):
                row["overrun"] = overrun
            if not row.pop("_provided_surplus", False):
                row["surplus"] = surplus
        else:
            row.pop("_provided_overrun", None)
            row.pop("_provided_surplus", None)
            row["overrun"] = None
            row["surplus"] = None
    totals = _snapshot_totals(codes, budget_leaves)
    return {
        "schema": SNAPSHOT_SCHEMA,
        "project_id": str(project_id or ""),
        "project_name": str(project_name or ""),
        "captured_at": str(captured_at or ""),
        "author": str(author or ""),
        "budget_version_id": str(budget_version_id or ""),
        "project_info": dict(project_info or {}),
        "codes": codes,
        "totals": totals,
    }


def upgrade_snapshot_in_place(snapshot: dict) -> dict:
    """Normalize a legacy snapshot to the v4 single-L1 total contract."""
    if not isinstance(snapshot, dict):
        return snapshot
    schema = int(snapshot.get("schema") or 0)
    if schema >= SNAPSHOT_SCHEMA:
        return snapshot
    codes = list(snapshot.get("codes") or [])
    for c in codes:
        if schema < 3:
            _backfill_three_cols_legacy(c)
    _ensure_hierarchy_rows(codes)
    budget_leaves, budget_display, budget_presence, three = _snapshot_rollup(codes)
    for c in codes:
        code = str(c.get("code") or "")
        pending, overrun, surplus, dynamic_display = three.get(
            code,
            (None, None, None, _f(c.get("dynamic"))),
        )
        c["budget_display"] = budget_display.get(code, 0.0)
        c["has_budget_display"] = budget_presence.get(code, False)
        c["dynamic_display"] = dynamic_display
        c["unincurred"] = pending
        c["overrun"] = overrun
        c["surplus"] = surplus
    snapshot["codes"] = codes
    snapshot["totals"] = _snapshot_totals(codes, budget_leaves)
    snapshot["schema"] = SNAPSHOT_SCHEMA
    snapshot["schema_upgraded_at_read"] = True
    return snapshot


def patch_snapshot_budget(snapshot: dict, budget_amounts: dict) -> dict:
    """成本后评估「独立选预算版本」(全量上云批 2026-06-17): 用所选预算版本的逐码预算替换快照里
    定格的预算。已发生保持拍照时金额；待发生、动态成本和一级超支/结余按所选预算重新计算。
    返回新 dict(不改原快照)。

    ``budget_amounts`` = ``{code: {budget, has_budget, desc, fee_category}}``——即
    ``presenter.subject_amounts_by_code`` 对「所选预算版本 + 空 flat」的输出(仅取预算侧, 与科目视角
    同口径含父子去重)。codes = 快照码 ∪ 预算码及其父级；预算侧取 budget_amounts，已发生取快照。"""
    snap = upgrade_snapshot_in_place(deepcopy(snapshot or {}))
    by_code = {c.get("code"): dict(c) for c in snap.get("codes", []) or []}
    bmap = budget_amounts or {}
    codes_out: list = []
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
        incurred = _f(c.get("incurred"))
        budget = _f(c.get("budget"))
        pending = budget - incurred if c.get("has_budget") and budget > incurred else 0.0
        c["dynamic"] = round(incurred + pending, 2)
        codes_out.append(c)
    _ensure_hierarchy_rows(codes_out)
    budget_leaves, budget_display, budget_presence, three = _snapshot_rollup(codes_out)
    for c in codes_out:
        code = str(c.get("code") or "")
        pending, overrun, surplus, dynamic_display = three.get(
            code,
            (None, None, None, _f(c.get("dynamic"))),
        )
        c["budget_display"] = budget_display.get(code, 0.0)
        c["has_budget_display"] = budget_presence.get(code, False)
        c["dynamic_display"] = dynamic_display
        c["unincurred"] = pending
        c["overrun"] = overrun
        c["surplus"] = surplus
    snap["codes"] = codes_out
    snap["totals"] = _snapshot_totals(codes_out, budget_leaves)
    return snap


def snapshot_overrun_rows(snapshot: dict) -> list:
    """成本预警(决策 21): 返回快照里 动态成本 > 预算 的码行(超支), 按超支额降序。

    每行 ``{code, desc, budget, dynamic, overrun}``(overrun = dynamic - budget > 0)。报告「成本预警」节
    据此标红。无预算(has_budget=False)的码不预警(无对比基准)。"""
    from costflow.cost_rollup import code_level

    normalized = upgrade_snapshot_in_place(deepcopy(snapshot or {}))
    rows: list = []
    for c in normalized.get("codes", []) or []:
        if code_level(str(c.get("code") or "")) != 1:
            continue
        overrun = _f(c.get("overrun"))
        if overrun > 0:
            rows.append(
                {
                    "code": c.get("code", ""),
                    "desc": c.get("desc", ""),
                    "budget": _f(c.get("budget_display", c.get("budget"))),
                    "dynamic": _f(c.get("dynamic_display", c.get("dynamic"))),
                    "overrun": overrun,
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
    current_normalized = upgrade_snapshot_in_place(deepcopy(current or {}))
    previous_normalized = (
        upgrade_snapshot_in_place(deepcopy(previous or {})) if previous else {}
    )
    cur_codes = {c.get("code"): c for c in current_normalized.get("codes", []) or []}
    prev_codes = (
        {c.get("code"): c for c in previous_normalized.get("codes", []) or []}
        if previous
        else {}
    )
    by_code: list = []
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
    tot_now = _f((current_normalized.get("totals") or {}).get("dynamic"))
    tot_prev = _f((previous_normalized.get("totals") or {}).get("dynamic"))
    return {
        "by_code": by_code,
        "totals": {
            "dynamic_now": round(tot_now, 2),
            "dynamic_prev": round(tot_prev, 2),
            "delta": round(tot_now - tot_prev, 2),
        },
        "has_previous": bool(previous),
    }
