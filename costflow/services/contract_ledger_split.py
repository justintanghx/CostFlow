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

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple


@dataclass
class LedgerLineSpec:
    """一条目标明细行。``line_id`` 空=新建; 非空=复用既有明细 id(更新)。"""

    project_id: str
    scope_cost_code: str
    split_amount: Optional[float]
    user_edited: bool
    line_id: str = ""


def equal_split(amount: Optional[float], n: int) -> List[Optional[float]]:
    """把 ``amount`` 平均成 ``n`` 份(各两位小数, 末份吸收余数使合计精确等于 amount)。

    ``amount`` 为 None 或 ``n<=0`` → 返回 ``[None]*n``。"""
    if n <= 0:
        return []
    if amount is None:
        return [None] * n
    base = round(float(amount) / n, 2)
    out: List[Optional[float]] = [base] * n
    out[-1] = round(float(amount) - base * (n - 1), 2)
    return out


def area_weighted_amounts(
    amount: Optional[float],
    projects: Sequence[str],
    area_by_project: Optional[Dict[str, float]],
) -> Dict[str, Optional[float]]:
    """按建筑面积占比把合同金额分到各项目(owner 反馈4 决策①)。

    面积**全部**缺失/为 0 → 退回平均; ``amount`` 为 None → 各项目 None(无金额可分)。末项吸收四舍五入
    余数, 使各项目分摊额合计精确等于 ``amount``。返回 ``{project_id: 该项目分摊额}``。

    ★边角(待 owner 确认): 若**部分**项目有面积、部分缺(=0), 缺面积项目按比例得 0。这是「严格按
    面积比例」的直读; owner 决策含「拆完仍可手动改」可兜底。若 owner 希望「只要有项目缺面积就整体改平均」,
    在此把 ``total<=0`` 的判定改为「任一面积为 0 即平均」即可——现按严格比例(不擅自改, 等 owner 拍板)。
    """
    plist = list(projects or [])
    n = len(plist)
    if n == 0:
        return {}
    if amount is None:
        return {p: None for p in plist}
    areas = [max(0.0, float((area_by_project or {}).get(p) or 0.0)) for p in plist]
    total = sum(areas)
    if total <= 0:  # 面积缺失/全 0 → 平均
        shares = equal_split(amount, n)
        return {p: shares[i] for i, p in enumerate(plist)}
    out: Dict[str, Optional[float]] = {}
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


def rebuild_contract_lines(
    project_ids: Sequence[str],
    codes: Sequence[str],
    contract_amount: Optional[float],
    existing: Sequence[Dict],
    area_by_project: Optional[Dict[str, float]] = None,
) -> List[LedgerLineSpec]:
    """重建一份合同的目标明细行集合。见模块 docstring 的规则。

    ``existing``: 现有明细 dict 列表, 每条含 ``id / project_id / scope_cost_code /
    split_amount / user_edited``。返回目标 :class:`LedgerLineSpec` 列表(用户行在前, 自动行在后)。"""
    projects: List[str] = []
    for p in project_ids or ():
        p = _norm(p)
        if p and p not in projects:
            projects.append(p)
    code_list: List[str] = []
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
    auto_by_key: Dict[Tuple[str, str], Dict] = {
        (_norm(e.get("project_id")), _norm(e.get("scope_cost_code"))): e
        for e in existing
        if not e.get("user_edited")
    }

    result: List[LedgerLineSpec] = []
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

    if code_list:
        # 有识别码: 叶子 = 项目 × 码; 已被用户行(项目,码)占用的不再自动生成。
        desired: List[Tuple[str, str]] = [(p, c) for p in projects for c in code_list]
        covered = {
            (_norm(e.get("project_id")), _norm(e.get("scope_cost_code"))) for e in kept
        }
    else:
        # 无识别码: 每个项目一行(空码); 已有用户行的项目不再补空行(避免空行累积)。
        kept_projects = {_norm(e.get("project_id")) for e in kept}
        desired = [(p, "") for p in projects]
        covered = {(p, "") for p in projects if p in kept_projects}

    # 份额预填: 默认按全部 desired 叶子平均(全新合同合计==合同金额)。
    # 提供 area_by_project(反馈4 决策①)时: 先按建筑面积占比把金额分到各项目, 再在项目内按码均分。
    if area_by_project is not None:
        proj_amt = area_weighted_amounts(contract_amount, projects, area_by_project)
        leaves_by_proj: Dict[str, List[Tuple[str, str]]] = {}
        for leaf in desired:
            leaves_by_proj.setdefault(leaf[0], []).append(leaf)
        share_by_leaf = {}
        for p, leaves in leaves_by_proj.items():
            sub = equal_split(proj_amt.get(p), len(leaves))
            for leaf, s in zip(leaves, sub):
                share_by_leaf[leaf] = s
    else:
        shares = equal_split(contract_amount, len(desired))
        share_by_leaf = {leaf: shares[i] for i, leaf in enumerate(desired)}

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
