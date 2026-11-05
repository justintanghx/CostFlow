"""成本拍照(snapshot)装配 —— 大改造III D-M1a。

把某项目某时点的成本汇总(逐码 预算/已发生/动态)+ 项目信息 + 预算版本 装成**完整定格**的快照
dict(owner 决策 24: 改主数据不影响已生成的旧快照)。纯函数、可单测; 控制器在「拍照」时收集
``code_amounts``(= ``subject_amounts_by_code`` 该项目输出)、``project_info``(project_info_values)、
当前预算版本号、拍照人、时间戳后调用本函数, 把结果 JSON 序列化交 ``CostSnapshotDAO.create_snapshot``。
"""

from __future__ import annotations

from copy import deepcopy

SNAPSHOT_SCHEMA = 7  # v7: forecast/variance active only on L1/L2; history remains frozen
# 旧 v2 schema 读取时回填(_legacy_backfill): unincurred=max(0,budget-incurred), surplus=max(0,budget-dynamic)


def _f(x) -> float:
    try:
        return round(float(x or 0.0), 2)
    except (TypeError, ValueError):
        return 0.0


def _nonblank(value) -> bool:
    """Return True for an explicit value, including numeric zero."""

    return value is not None and str(value).strip() != ""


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


def _snapshot_rollup(codes: list[dict], *, source_preserved: bool = True):
    """Return source-preserving budget displays and incurred scope forecasts."""

    from costflow.cost_rollup import (
        budget_frontier_codes,
        budget_leaf_codes,
        budget_scope_values,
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
    budget_leaves = budget_frontier_codes(declared_budget_codes)
    rolled_budget = budget_scope_values(
        own_budget, declared_codes=declared_budget_codes,
        target_codes=targets,
    )
    if not source_preserved:
        # Compatibility only for pre-v4 frozen report normalization. Live
        # ingestion and new snapshots always use source authority.
        budget_leaves = budget_leaf_codes(own_budget, declared_codes=declared_budget_codes)
        rolled_budget = hierarchy_rollup(
            {code: {"budget": own_budget.get(code, 0.0), "present": 1.0}
             for code in budget_leaves}, target_codes=targets,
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
        for code, values in rolled_budget.items()
    }
    pending_overrides = {
        str(row.get("code") or ""): row.get("pending_override")
        for row in codes
        if str(row.get("code") or "")
        and _nonblank(row.get("pending_override"))
    }
    three = three_cols_by_level(
        incurred_display,
        budget_display,
        budget_presence_by_code=budget_presence,
        unincurred_override_by_code=pending_overrides,
        target_codes=targets,
        legacy_third_level=not source_preserved,
    )
    return (
        budget_leaves,
        budget_display,
        budget_presence,
        three,
    )


def _apply_current_financial_contract(codes: list[dict], *, source_preserved: bool = True) -> set[str]:
    """Rebuild every derived financial field from frozen raw facts.

    ``budget`` retains entered source scopes; ``incurred`` is non-overlapping. Pending and
    ``dynamic_display`` are overlapping scope facts on every standard level;
    explicit pending overrides are sticky locks whose deltas cascade through
    unlocked ancestors.  Raw ``dynamic`` keeps only the L1 pending ownership
    needed for additive project totals.
    """

    from costflow.cost_rollup import code_level

    _ensure_hierarchy_rows(codes)
    budget_leaves, budget_display, budget_presence, three = _snapshot_rollup(
        codes, source_preserved=source_preserved,
    )
    for row in codes:
        code = str(row.get("code") or "")
        level = code_level(code)
        pending, overrun, surplus, dynamic_display = three.get(
            code,
            (None, None, None, _f(row.get("incurred"))),
        )
        row["budget"] = _f(row.get("budget"))
        row["incurred"] = _f(row.get("incurred"))
        row["has_budget"] = bool(row.get("has_budget"))
        row["budget_display"] = budget_display.get(code, 0.0)
        row["has_budget_display"] = budget_presence.get(code, False)
        row["dynamic_display"] = _f(dynamic_display)
        row["unincurred"] = pending
        variance_levels = {1, 2} if source_preserved else {1}
        row["overrun"] = overrun if level in variance_levels else None
        row["surplus"] = surplus if level in variance_levels else None

        # Scope-level pending values overlap across the hierarchy.  Only L1 is
        # the project-total owner for the additive raw dynamic value; summing
        # descendant scope values would double-count the same budget envelope.
        own_pending = _f(pending) if level == 1 else 0.0
        row["dynamic"] = round(row["incurred"] + own_pending, 2)

        if level == 0 or not _nonblank(row.get("pending_override")):
            row.pop("pending_override", None)

    return budget_leaves


def _snapshot_totals(codes: list[dict], budget_leaves: set[str], source_budget_total=None) -> dict:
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
    if source_budget_total is not None:
        budget = _f(source_budget_total)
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
    *,
    source_budget_total: float | None = None,
) -> dict:
    """组装一条完整定格的成本快照 dict。

    ``code_amounts`` = ``presenter.subject_amounts_by_code`` 的输出。只冻结每码来源
    预算/已发生、各标准层级明确的待发生覆盖与标签；待发生/动态/超支/结余统一重建，
    不信任调用方传入的旧公式字段。返回:
    ``{schema=7, project_id, project_name, captured_at, author, budget_version_id, project_info,
    codes:[{code, desc, budget, incurred, dynamic, unincurred, overrun, surplus, has_budget,
    fee_category}], totals:{budget, incurred, dynamic, unincurred, overrun, surplus}}``。
    codes 按 Cost Code 升序；预算合计优先 source_budget_total，无来源总额时才显示非重叠范围检查和。
    """
    codes: list = []
    for code in sorted((code_amounts or {}).keys()):
        a = code_amounts[code] or {}
        budget = _f(a.get("budget"))  # own (各码不重叠, 供 Σ 合计 + 报告按 L1/费用类别聚合)
        incurred = _f(a.get("incurred"))  # own
        row = {
                "code": code,
                "desc": str(a.get("desc") or ""),
                "budget": budget,
                "incurred": incurred,
                "has_budget": bool(a.get("has_budget")),
                # 费用类别(科目口径冻结, 供报告饼图; subject_amounts_by_code 已算好)。
                "fee_category": str(a.get("fee_category") or ""),
        }
        if _nonblank(a.get("override")):
            row["pending_override"] = _f(a.get("override"))
        codes.append(row)
    budget_leaves = _apply_current_financial_contract(codes)
    totals = _snapshot_totals(codes, budget_leaves, source_budget_total)
    snapshot = {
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
    if source_budget_total is not None:
        snapshot["source_budget_total"] = _f(source_budget_total)
    return snapshot


def upgrade_snapshot_in_place(snapshot: dict) -> dict:
    """Normalize pre-v4 with its old rule; freeze v4/v5 history byte-for-byte.

    Schema 4 encoded the former forecast formula but did not distinguish a
    manual pending override from a derived value.  Recomputing it at read time
    would rewrite historical business evidence, so v4 remains frozen.  New
    snapshots and newly patched budget comparisons use schema 7.
    """
    if not isinstance(snapshot, dict):
        return snapshot
    schema = int(snapshot.get("schema") or 0)
    if schema >= 4:
        return snapshot
    codes = list(snapshot.get("codes") or [])
    for c in codes:
        if schema < 3:
            _backfill_three_cols_legacy(c)
    budget_leaves = _apply_current_financial_contract(codes, source_preserved=False)
    snapshot["codes"] = codes
    snapshot["totals"] = _snapshot_totals(codes, budget_leaves)
    snapshot["schema"] = 5  # Historical normalizer retains its former formula.
    snapshot["schema_upgraded_at_read"] = True
    return snapshot


def patch_snapshot_budget(snapshot: dict, budget_amounts: dict, *, source_budget_total=None) -> dict:
    """成本后评估「独立选预算版本」(全量上云批 2026-06-17): 用所选预算版本的逐码预算替换快照里
    定格的预算。已发生保持拍照时金额；各标准层级待发生/动态成本和一级超支/结余按所选预算重新计算。
    返回新 dict(不改原快照)。

    ``budget_amounts`` = ``{code: {budget, has_budget, desc, fee_category}}``——即
    ``presenter.subject_amounts_by_code`` 对「所选预算版本 + 空 flat」的输出(仅取预算侧, 与科目视角
    同口径含父子去重)。codes = 快照码 ∪ 预算码及其父级；预算侧取 budget_amounts，已发生取快照。"""
    source_schema = int((snapshot or {}).get("schema") or 0)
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
        c["incurred"] = _f(c.get("incurred"))
        # v4 did not identify which pending value was manually entered.  Do
        # not reinterpret a historical formula as an override when producing
        # a new-budget comparison.
        if source_schema < 5:
            c.pop("pending_override", None)
        codes_out.append(c)
    budget_leaves = _apply_current_financial_contract(codes_out)
    snap["codes"] = codes_out
    snap["totals"] = _snapshot_totals(codes_out, budget_leaves, source_budget_total)
    if source_budget_total is None:
        snap.pop("source_budget_total", None)
    else:
        snap["source_budget_total"] = _f(source_budget_total)
    snap["schema"] = SNAPSHOT_SCHEMA
    snap.pop("schema_upgraded_at_read", None)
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
        # Per-code comparison is a row-scope projection, so use the same
        # frozen display fact shown by Cost Code.  Raw ``dynamic`` is an
        # additive ownership value and intentionally omits descendant pending.
        dyn_now = _f(cur.get("dynamic_display", cur.get("dynamic")))
        dyn_prev = _f(prev.get("dynamic_display", prev.get("dynamic")))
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
