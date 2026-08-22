"""合同台账两层嵌套拆分（动态成本大改造 II, R1）— 纯函数, 无 Qt / 无 DB。

一份合同 → 多选「项目名称」→ 每个项目一个拆分项目组 → 每组按「合同范围」识别出的
Cost Code 各一行。金额自动分摊: 单叶子=全额, 多叶子=先平均预填, 用户可逐格手改。

核心规则(owner 锁定)：
  * **结构**: 拆分叶子 = 选中项目 × 识别码。无识别码时, 每个项目仍出一行(空码),
    满足「项目名称3个就拆3行」。
  * **金额预填**: 默认按叶子总数平均(末叶吸收四舍五入余数, 全新合同时合计==合同金额)。
    传入 ``area_by_project``(owner 反馈4 决策①)则改为「先按各项目建筑面积占比分到项目, 再项目内
    按码均分」; 面积缺失/全 0 退回平均。
  * **保留用户编辑**: ``user_edited`` 行(用户改过金额/码, 或手动插入)原样保留——只要其项目
    仍在选中项目里; 取消某项目则连带其全部行(自动+手动)一起移除(=「项目少了行就少」)。
  * **自动行**: 覆盖 desired 里未被用户行占用的叶子; 复用既有自动明细 id(按 (项目,码) 配对)。

调用方(editing 控制器)拿到 ``rebuild_contract_lines`` 的目标 spec 列表后, 与 DB 现有明细
做差异: 结果里带 id 的→ upsert(更新); 不在结果 id 集合里的 DB 行→ soft_delete; id 为空的→ 新建。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass
class LedgerLineSpec:
    """一条目标明细行。``line_id`` 空=新建; 非空=复用既有明细 id(更新)。"""

    project_id: str
    scope_cost_code: str
    split_amount: float | None
    user_edited: bool
    line_id: str = ""


def equal_split(amount: float | None, n: int) -> list[float | None]:
    """把 ``amount`` 平均成 ``n`` 份(各两位小数, 末份吸收余数使合计精确等于 amount)。

    ``amount`` 为 None 或 ``n<=0`` → 返回 ``[None]*n``。"""
    if n <= 0:
        return []
    if amount is None:
        return [None] * n
    base = round(float(amount) / n, 2)
    out: list[float | None] = [base] * n
    out[-1] = round(float(amount) - base * (n - 1), 2)
    return out


def area_weighted_amounts(
    amount: float | None,
    projects: Sequence[str],
    area_by_project: dict[str, float] | None,
) -> dict[str, float | None]:
    """按建筑面积占比把合同金额分到各项目(owner 反馈4 决策① + item23)。

    ``amount`` 为 None → 各项目 None(无金额可分)。**owner 决策(item23): 只要有任一项目缺面积(=0)
    就整体改平均分**(不让缺面积项目按比例分到 0, 避免误差与「大海捞针」); 全部项目都有面积时才按
    建筑面积占比分。末项吸收四舍五入余数, 使各项目分摊额合计精确等于 ``amount``。返回
    ``{project_id: 该项目分摊额}``。
    """
    plist = list(projects or [])
    n = len(plist)
    if n == 0:
        return {}
    if amount is None:
        return {p: None for p in plist}
    areas = [max(0.0, float((area_by_project or {}).get(p) or 0.0)) for p in plist]
    if any(a <= 0 for a in areas):  # item23: 任一项目缺面积 → 整体平均分
        shares = equal_split(amount, n)
        return {p: shares[i] for i, p in enumerate(plist)}
    total = sum(areas)
    out: dict[str, float | None] = {}
    acc = 0.0
    for i, p in enumerate(plist):
        if i < n - 1:
            v = round(float(amount) * areas[i] / total, 2)
            out[p] = v
            acc += v
        else:
            out[p] = round(float(amount) - acc, 2)  # 末项吸收余数
    return out


def _norm(value) -> str:
    return str(value or "").strip()


def _user_edited(value: Any) -> bool:
    if isinstance(value, Mapping):
        return bool(value.get("user_edited"))
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        import json

        payload = json.loads(value)
    except (TypeError, ValueError):
        return False
    return bool(payload.get("user_edited")) if isinstance(payload, dict) else False


def reconcile_effective_contract_line_amounts(
    rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Return contract lines with automatic amounts limited to the residual.

    Historical clients could preserve a manually edited line and then generate
    automatic lines from the *full* contract amount again.  That made the
    contract commitment exceed its header even though the user had not entered
    an over-allocation.  Manual rows remain authoritative.  Automatic rows only
    share the non-negative residual, preserving their existing proportions and
    leaving the source amount observable as ``source_split_amount``.

    The input is the joined header/line shape used by server projections.  Rows
    without a line are copied unchanged.  A genuine manual over-allocation is
    not hidden: manual values remain untouched and automatic values become 0.
    """

    copied = [dict(row) for row in rows]
    by_contract: dict[str, list[dict[str, Any]]] = {}
    for row in copied:
        contract_id = _norm(row.get("contract_id") or row.get("id"))
        if contract_id and _norm(row.get("line_id")):
            by_contract.setdefault(contract_id, []).append(row)

    for lines in by_contract.values():
        amount_raw = lines[0].get("contract_amount")
        if amount_raw in (None, ""):
            continue
        contract_amount = round(float(amount_raw), 2)
        manual = [line for line in lines if _user_edited(line.get("line_raw_json"))]
        automatic = [line for line in lines if line not in manual]
        # A purely automatic partial allocation can be an intentional staged
        # contract.  Reconciliation is only needed for the historical mixed
        # state that preserved manual rows and regenerated automatic rows.
        if not manual or not automatic:
            continue
        manual_total = round(sum(float(line.get("split_amount") or 0) for line in manual), 2)
        residual = max(round(contract_amount - manual_total, 2), 0.0)
        weights = [max(float(line.get("split_amount") or 0), 0.0) for line in automatic]
        weight_total = sum(weights)
        assigned = 0.0
        for index, line in enumerate(automatic):
            source_amount = line.get("split_amount")
            if index == len(automatic) - 1:
                effective = round(residual - assigned, 2)
            elif weight_total > 0:
                effective = round(residual * weights[index] / weight_total, 2)
                assigned = round(assigned + effective, 2)
            else:
                effective = round(residual / len(automatic), 2)
                assigned = round(assigned + effective, 2)
            line["source_split_amount"] = source_amount
            line["split_amount"] = effective
            line["split_amount_reconciled"] = (
                round(float(source_amount or 0), 2) != effective
            )
    return copied


def rebuild_contract_lines(
    project_ids: Sequence[str],
    codes: Sequence[str],
    contract_amount: float | None,
    existing: Sequence[dict],
    area_by_project: dict[str, float] | None = None,
    allow_auto: bool = True,
) -> list[LedgerLineSpec]:
    """重建一份合同的目标明细行集合。见模块 docstring 的规则。

    ``existing``: 现有明细 dict 列表, 每条含 ``id / project_id / scope_cost_code /
    split_amount / user_edited``。返回目标 :class:`LedgerLineSpec` 列表(用户行在前, 自动行在后)。"""
    projects: list[str] = []
    for p in project_ids or ():
        p = _norm(p)
        if p and p not in projects:
            projects.append(p)
    code_list: list[str] = []
    for c in codes or ():
        c = _norm(c)
        if c and c not in code_list:
            code_list.append(c)

    project_set = set(projects)
    existing = list(existing or [])
    # 用户行: 改过/手插的行, 仅当其项目仍被选中时保留(取消项目 → 连带移除)。
    kept = [
        e
        for e in existing
        if e.get("user_edited") and _norm(e.get("project_id")) in project_set
    ]
    auto_by_key: dict[tuple[str, str], dict] = {
        (_norm(e.get("project_id")), _norm(e.get("scope_cost_code"))): e
        for e in existing
        if not e.get("user_edited")
    }

    result: list[LedgerLineSpec] = []
    for e in kept:
        result.append(
            LedgerLineSpec(
                project_id=_norm(e.get("project_id")),
                scope_cost_code=_norm(e.get("scope_cost_code")),
                split_amount=e.get("split_amount"),
                user_edited=True,
                line_id=str(e.get("id") or ""),
            )
        )

    if not projects:
        return result  # 没选项目 → 不自动生成, 只留用户行。

    if not allow_auto:
        return result

    if code_list:
        # 有识别码: 叶子 = 项目 × 码; 已被用户行(项目,码)占用的不再自动生成。
        desired: list[tuple[str, str]] = [(p, c) for p in projects for c in code_list]
        covered = {
            (_norm(e.get("project_id")), _norm(e.get("scope_cost_code"))) for e in kept
        }
    else:
        # 无识别码: 每个项目一行(空码); 已有用户行的项目不再补空行(避免空行累积)。
        kept_projects = {_norm(e.get("project_id")) for e in kept}
        desired = [(p, "") for p in projects]
        covered = {(p, "") for p in projects if p in kept_projects}

    # 份额预填: 用户行先占用合同金额，自动行只分剩余额。这防止用户改码/改额后
    # 系统又按整份合同补自动行，造成合同金额重复。用户行本身超额仍原样保留，
    # 由既有不匹配提示暴露；自动行不再扩大超额。
    manual_total = round(
        sum(float(e.get("split_amount") or 0) for e in kept),
        2,
    )
    residual_total = (
        None
        if contract_amount is None
        else max(round(float(contract_amount) - manual_total, 2), 0.0)
    )

    # 提供 area_by_project(反馈4 决策①)时: 先按建筑面积占比得到项目目标额，
    # 再扣除该项目已有用户行，只将项目剩余额分给未覆盖的自动叶子。
    if area_by_project is not None:
        proj_amt = area_weighted_amounts(contract_amount, projects, area_by_project)
        leaves_by_proj: dict[str, list[tuple[str, str]]] = {}
        for leaf in desired:
            if leaf in covered:
                continue
            leaves_by_proj.setdefault(leaf[0], []).append(leaf)
        share_by_leaf = {}
        for p, leaves in leaves_by_proj.items():
            manual_project_total = round(
                sum(
                    float(e.get("split_amount") or 0)
                    for e in kept
                    if _norm(e.get("project_id")) == p
                ),
                2,
            )
            project_target = proj_amt.get(p)
            project_residual = (
                None
                if project_target is None
                else max(round(float(project_target) - manual_project_total, 2), 0.0)
            )
            sub = equal_split(project_residual, len(leaves))
            for leaf, s in zip(leaves, sub, strict=True):
                share_by_leaf[leaf] = s
    else:
        uncovered = [leaf for leaf in desired if leaf not in covered]
        shares = equal_split(residual_total, len(uncovered))
        share_by_leaf = {leaf: shares[i] for i, leaf in enumerate(uncovered)}

    for leaf in desired:
        if leaf in covered:
            continue
        pid, code = leaf
        old = auto_by_key.get(leaf)
        result.append(
            LedgerLineSpec(
                project_id=pid,
                scope_cost_code=code,
                split_amount=share_by_leaf[leaf],
                user_edited=False,
                line_id=str(old.get("id")) if old else "",
            )
        )
    return result
