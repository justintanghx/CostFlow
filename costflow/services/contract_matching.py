"""动态成本大改造 M4: 合同匹配引擎（纯函数, 无 Qt / 无 DB）。

把每条取数叶子(流程拆分行)按 **项目 + 供应商 + 识别Cost Code** 匹配到合同台账的合同, 算出:

  * ``incurred_by_code`` 已签订合同金额: 各 Cost Code 下合同台账明细拆分之和(承诺额, 与流程无关);
  * ``uncontracted_by_code`` 无合同付款金额: 没匹配到任何合同的叶子拆分之和;
  * ``contracts_by_row`` 每条流程的归属合同(形状兼容旧 presenter / cost_rollup 入参);
  * ``contract_names_by_code`` 各 Cost Code 的有序合同名(需求 5);
  * ``ambiguous_row_ids`` 多候选无法唯一判定的歧义行(需求 6, 交用户人工指定)。

匹配键=项目+供应商+识别Cost Code；多候选时按「流程详情含合同名」兜底, 仍不唯一→歧义(不计无合同,
因其确在某合同下, 只是归属未定)；人工覆盖(``overrides``)优先、跳过自动打分。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple


def _norm(value) -> str:
    return str(value or "").strip().casefold()


@dataclass
class LeafKey:
    """一条取数叶子的匹配输入(由控制层从 Record/SplitRow 提取, 保持引擎纯净)。"""

    row_id: str
    code: str = ""  # 裸识别Cost Code(未识别时兜底原码)
    project: str = ""  # 识别项目名称
    vendor: str = ""  # 识别收款单位名称
    amount: float = 0.0  # split_amount
    detail: str = ""  # 流程详情文本(多候选兜底)


@dataclass
class LedgerContract:
    """一份合同台账合同 + 其 Cost Code 拆分明细。"""

    contract_id: str
    name: str = ""
    vendor: str = ""  # vendor_name
    project: str = ""  # project_id(M3c 存所选项目文本/名)
    amount: float = 0.0  # contract_amount
    signed_date: str = ""
    lines: List[Tuple[str, float]] = field(default_factory=list)  # (裸 scope_cost_code, split_amount)

    def codes(self) -> Set[str]:
        return {str(c).strip() for c, _ in self.lines if str(c).strip()}


@dataclass
class ContractMatchResult:
    contracts_by_row: Dict[str, dict]
    incurred_by_code: Dict[str, float]
    uncontracted_by_code: Dict[str, float]
    contract_names_by_code: Dict[str, List[str]]
    ambiguous_row_ids: Set[str]
    # 第二验收批·本批5: 同一聚合再按「项目」分桶, 供科目视角按当前在册项目 scoped 取合同范围/
    # 合同金额, 避免全局聚合把别项目的合同(如 560 没有的 SWPPP)算进来 + 金额离谱。
    # key=(归一化项目, 裸 Cost Code)。项目取合同台账 project_id 文本(控制层已规范成主数据项目名)。
    incurred_by_project_code: Dict[Tuple[str, str], float] = field(default_factory=dict)
    names_by_project_code: Dict[Tuple[str, str], List[str]] = field(default_factory=dict)


def _contract_dict(c: LedgerContract, code: str = "") -> dict:
    """presenter / cost_rollup 兼容形状。``amount`` 取该 Cost Code 在本合同的明细拆分(按码口径);
    无 code 命中时退回合同总额。"""
    split = None
    for ln_code, ln_amt in c.lines:
        if code and str(ln_code).strip() == code:
            split = ln_amt
            break
    return {
        "contract_id": c.contract_id,
        "name": c.name,
        "amount": (split if split is not None else c.amount),
        "total_amount": c.amount,
        "splits": list(c.lines),
        "cost_code": code,
    }


def match_contracts(
    leaves: Sequence[LeafKey],
    contracts: Sequence[LedgerContract],
    overrides: Optional[Dict[str, List[str]]] = None,
) -> ContractMatchResult:
    overrides = overrides or {}
    by_id = {c.contract_id: c for c in contracts}
    # 预计算: 每合同的码集 + 按(归一化项目,归一化供应商)建索引。避免对每条叶子线性扫描全部
    # 合同(O(叶子×合同)) —— 大台账(数千合同)× 数万叶子下那正是 owner 报障「切换/刷新卡 73 秒」
    # 的根因(每条叶子都重算 _norm 两次 + 重建 c.codes() 集)。索引后每条叶子≈O(候选数)。
    codes_by_id: Dict[str, Set[str]] = {c.contract_id: c.codes() for c in contracts}
    by_pv: Dict[Tuple[str, str], List[LedgerContract]] = defaultdict(list)
    for c in contracts:
        by_pv[(_norm(c.project), _norm(c.vendor))].append(c)

    # 已签订金额 + 各码合同名: 纯台账聚合, 与流程匹配无关。
    incurred_by_code: Dict[str, float] = defaultdict(float)
    contract_names_by_code: Dict[str, List[str]] = defaultdict(list)
    # 本批5: 同一聚合按项目分桶。
    incurred_by_project_code: Dict[Tuple[str, str], float] = defaultdict(float)
    names_by_project_code: Dict[Tuple[str, str], List[str]] = defaultdict(list)
    for c in contracts:
        proj = _norm(c.project)
        for code, amt in c.lines:
            code = str(code or "").strip()
            if not code:
                continue
            incurred_by_code[code] += float(amt or 0.0)
            if c.name and c.name not in contract_names_by_code[code]:
                contract_names_by_code[code].append(c.name)
            pkey = (proj, code)
            incurred_by_project_code[pkey] += float(amt or 0.0)
            if c.name and c.name not in names_by_project_code[pkey]:
                names_by_project_code[pkey].append(c.name)

    contracts_by_row: Dict[str, dict] = {}
    uncontracted_by_code: Dict[str, float] = defaultdict(float)
    ambiguous: Set[str] = set()

    for leaf in leaves:
        code = str(leaf.code or "").strip()
        rid = leaf.row_id
        # ① 人工覆盖优先, 跳过自动打分。
        ov = overrides.get(rid)
        if ov:
            cid = next((c for c in ov if c in by_id), "")
            if cid:
                contracts_by_row[rid] = _contract_dict(by_id[cid], code)
                continue
        # ② 三键候选: 项目 + 供应商(O(1) 索引取候选) + 识别码(预算码集判定)。
        cands = [
            c
            for c in by_pv.get((_norm(leaf.project), _norm(leaf.vendor)), ())
            if code in codes_by_id[c.contract_id]
        ]
        if len(cands) == 1:
            contracts_by_row[rid] = _contract_dict(cands[0], code)
        elif len(cands) >= 2:
            # ③ 兜底: 流程详情含合同名 → 唯一则取之, 否则歧义(交用户; 不计无合同)。
            detail = _norm(leaf.detail)
            named = [c for c in cands if c.name and _norm(c.name) in detail]
            if len(named) == 1:
                contracts_by_row[rid] = _contract_dict(named[0], code)
            else:
                ambiguous.add(rid)
        else:
            # ④ 无候选 → 无合同付款。
            uncontracted_by_code[code] += float(leaf.amount or 0.0)

    return ContractMatchResult(
        contracts_by_row=contracts_by_row,
        incurred_by_code={k: round(v, 2) for k, v in incurred_by_code.items()},
        uncontracted_by_code={k: round(v, 2) for k, v in uncontracted_by_code.items()},
        contract_names_by_code=dict(contract_names_by_code),
        ambiguous_row_ids=ambiguous,
        incurred_by_project_code={k: round(v, 2) for k, v in incurred_by_project_code.items()},
        names_by_project_code=dict(names_by_project_code),
    )
