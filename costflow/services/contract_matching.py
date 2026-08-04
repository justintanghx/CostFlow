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

import os
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

# 修#8.5 (卡顿·2026-06-24): _contract_dict 原 `splits: list(c.lines)` 每命中 leaf 都拷贝一份 list
# (40k leaves × ~30 splits = 1.2M list-copy ops)。c.lines 是 List[Tuple] 不可变元组, 全部
# downstream (presenter.py 6 处) 只读迭代 → 直接共享引用零风险。flag=0 退回老拷贝行为。
_DEAD_CODE_CLEANUP = os.environ.get("COSTFLOW_DEAD_CODE_CLEANUP", "1") != "0"


def _norm(value) -> str:
    return str(value or "").strip().casefold()


def _vendor_norm(value) -> str:
    text = _norm(value).replace("_", " ")
    if text.startswith("ven-"):
        parts = text.split()
        if parts and parts[0].startswith("ven-"):
            text = " ".join(parts[1:])
    return " ".join(text.split())


def _same_vendor(flow_vendor, contract_vendor) -> bool:
    flow = _vendor_norm(flow_vendor)
    contract = _vendor_norm(contract_vendor)
    return _same_normalized_vendor(flow, contract)


def _same_normalized_vendor(flow: str, contract: str) -> bool:
    if not flow or not contract:
        return False
    return flow == contract or flow in contract or contract in flow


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
    amount: float = 0.0  # contract_amount(合同总金额)
    signed_date: str = ""
    contract_method: str = ""  # contracting_method 承包方式(Task#45 owner: 科目视角合同范围列显示)
    award_status: str = ""  # 投标状态(owner 2026-06-20 承诺口径: 仅「已中标」计已发生)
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
    # ★Owner 2026-06-24 科目视角合同范围列 metadata 补漏: names_by_project_code 只存 name, 无 vendor/
    # method/total_amount, 致 _g_contract_names 走 Branch B(无流程合同) 时 metadata 全空。这里加一份
    # 同 key 下的**完整合同 dict 列表**(_contract_dict 形状), 供 presenter Branch B 走与 Branch A 同款
    # formatter。一个 contract_id 在同一 (proj, code) 只入一次。
    dicts_by_project_code: Dict[Tuple[str, str], List[dict]] = field(default_factory=dict)


def _contract_dict(c: LedgerContract, code: str = "", amount_override=None) -> dict:
    """presenter / cost_rollup 兼容形状。``amount`` 取该 Cost Code 在本合同的明细拆分(按码口径);
    无 code 命中时退回合同总额。

    ``amount_override`` 用于**层级(section)归属**(本批6): 叶子码(如 06-11-0010)归到合同的
    上级 section 码(06-11-0000)时, 该合同的承诺额是 section 整体、不是该叶子的, 故传 0.0 让
    ``cost_rollup.contract_incurred_amount`` 不在叶子级强加"合同义务"(已发生仍按实际流程算, 与
    归属前一致), 只把"归属合同名"显示出来——纯展示, 不动财务口径(承诺额另见科目视角合同金额列)。"""
    if amount_override is not None:
        amount = amount_override
    else:
        split = None
        for ln_code, ln_amt in c.lines:
            if code and str(ln_code).strip() == code:
                split = ln_amt
                break
        amount = split if split is not None else c.amount
    return {
        "contract_id": c.contract_id,
        "name": c.name,
        "amount": amount,
        "total_amount": c.amount,  # 合同总金额(Task#45: 科目视角合同范围列显示「合同金额」)
        "vendor": c.vendor,
        "contract_method": c.contract_method,
        # 修#8.5: 共享 c.lines 引用 (不可变元组列表, downstream 只读), 省 1.2M list-copy。
        "splits": c.lines if _DEAD_CODE_CLEANUP else list(c.lines),
        "cost_code": code,
    }


def _hier_match(contract_codes: Set[str], leaf_code: str):
    """本批6: 叶子码 → 覆盖它的最具体合同码。返回 (level, matched_code) 或 None。

    合同台账常把范围记在 section 级码(06-11-0000), 而流程叶子识别到叶子码(06-11-0010);
    旧引擎要求码完全相等→几乎不命中(真实库 32864 叶子仅 70 命中), 归属合同列恒空(owner 本批6)。
    现按层级匹配: 叶子码本身命中=最具体(3), 否则其 section(aa-bb-0000)=2, division(aa-00-0000)=1。"""
    code = str(leaf_code or "").strip()
    if not code:
        return None
    if code in contract_codes:
        return (3, code)
    parts = code.split("-")
    if len(parts) == 3:
        section = f"{parts[0]}-{parts[1]}-0000"
        if section in contract_codes:
            return (2, section)
        division = f"{parts[0]}-00-0000"
        if division in contract_codes:
            return (1, division)
    return None


def match_contracts(
    leaves: Sequence[LeafKey],
    contracts: Sequence[LedgerContract],
    overrides: Optional[Dict[str, List[str]]] = None,
) -> ContractMatchResult:
    overrides = overrides or {}
    # 索引按 (合同号, 归一项目): 一个合同跨多项目时 load_ledger_contracts 拆成多份(同 contract_id 不同
    # project), 用元组键不撞(否则 by_id/codes_by_id 只剩最后一个项目, 别项目流程静默错配)。单项目合同
    # 每个 contract_id 只一份 → 键唯一, 行为不变。
    by_key = {(c.contract_id, _norm(c.project)): c for c in contracts}
    # 预计算: 每合同的码集 + 按(归一化项目,归一化供应商)建索引。避免对每条叶子线性扫描全部
    # 合同(O(叶子×合同)) —— 大台账(数千合同)× 数万叶子下那正是 owner 报障「切换/刷新卡 73 秒」
    # 的根因(每条叶子都重算 _norm 两次 + 重建 c.codes() 集)。索引后每条叶子≈O(候选数)。
    codes_by_key: Dict[Tuple[str, str], Set[str]] = {
        (c.contract_id, _norm(c.project)): c.codes() for c in contracts
    }
    # 本批6: 改为按「项目」索引(供应商不再是命中前提, 只在同项目同码多合同时做区分)。owner:
    # 归属合同应「据合同台账拆分 cost code 自动填」——台账某项目某码有合同, 该项目该码(含其叶子)
    # 的流程就归属它; 供应商识别不全不该让归属落空(真实库 560: 必带供应商→仅 4 命中, 放宽→57)。
    by_project: Dict[str, List[LedgerContract]] = defaultdict(list)
    normalized_vendor_by_key: dict[tuple[str, str], str] = {}
    for c in contracts:
        project = _norm(c.project)
        by_project[project].append(c)
        normalized_vendor_by_key[(c.contract_id, project)] = _vendor_norm(c.vendor)

    # 已签订金额 + 各码合同名: 纯台账聚合, 与流程匹配无关。
    incurred_by_code: Dict[str, float] = defaultdict(float)
    contract_names_by_code: Dict[str, List[str]] = defaultdict(list)
    # 本批5: 同一聚合按项目分桶。
    incurred_by_project_code: Dict[Tuple[str, str], float] = defaultdict(float)
    names_by_project_code: Dict[Tuple[str, str], List[str]] = defaultdict(list)
    # ★Owner 2026-06-24 合同范围列 metadata 补漏: 按 (proj, code) 索引一份**完整合同 dict 列表**,
    # 供 presenter 无流程合同分支显完整 metadata(合同金额/供应商/承包方式), 与有流程合同同款。
    dicts_by_project_code: Dict[Tuple[str, str], List[dict]] = defaultdict(list)
    _seen_cid_in_pkey: Dict[Tuple[str, str], Set[str]] = defaultdict(set)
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
            # 同合同 (contract_id) 在同 (proj, code) 只入一次完整 dict; 沿用 _contract_dict 形状。
            _cid = str(c.contract_id or "")
            if _cid and _cid not in _seen_cid_in_pkey[pkey]:
                _seen_cid_in_pkey[pkey].add(_cid)
                dicts_by_project_code[pkey].append(_contract_dict(c, code))

    contracts_by_row: Dict[str, dict] = {}
    uncontracted_by_code: Dict[str, float] = defaultdict(float)
    ambiguous: Set[str] = set()

    def _attribute(c: LedgerContract, code: str, matched_code: str) -> dict:
        # 叶子码本身命中合同码 → 按码取承诺额; 归到上级 section 码 → 0(纯展示, 不动已发生口径)。
        if matched_code == code:
            return _contract_dict(c, code)
        return _contract_dict(c, matched_code, amount_override=0.0)

    for leaf in leaves:
        code = str(leaf.code or "").strip()
        rid = leaf.row_id
        project = _norm(leaf.project)
        vendor = _vendor_norm(leaf.vendor)
        # ① 人工覆盖优先, 跳过自动打分。
        ov = overrides.get(rid)
        if ov is not None and not ov:
            # bug2(owner 2026-06-23): 「强制空」覆盖——用户删掉了软件的错误归属识别(Delete/清空选项)。
            # 空列表(``[]``)覆盖 = 该行明确**无**归属合同, 跳过自动打分, 不再被自动识别填回。
            # (注: ``overrides.get(rid)`` 缺键返回 None=无覆盖→照常自动匹配; 仅显式空列表才强制空。)
            continue
        if ov:
            pj = project  # 人工覆盖优先落到该行所在项目的那份(多项目合同各项目一份)
            key = next(((cc, pj) for cc in ov if (cc, pj) in by_key), None)
            if key is None:
                # 该行项目下没有这个合同的份(如用户把行项目改成了合同不涉及的项目)→ 退回该合同**任一份**,
                # 不静默丢(用户显式指定了合同; 单项目合同此分支即取其唯一份, 与改前行为一致)。
                key = next(((kc, kp) for (kc, kp) in by_key if kc in ov), None)
            if key is not None:
                m = _hier_match(codes_by_key[key], code)
                matched_code = m[1] if m is not None else code
                contracts_by_row[rid] = _attribute(by_key[key], code, matched_code)
                continue
        # ② 候选 = 同项目、且其台账码层级覆盖叶子码的合同(最具体优先)。
        cands = []  # (level, matched_code, contract)
        for c in by_project.get(project, ()):
            contract_key = (c.contract_id, project)
            if not _same_normalized_vendor(
                vendor,
                normalized_vendor_by_key[contract_key],
            ):
                continue
            m = _hier_match(codes_by_key[contract_key], code)
            if m is not None:
                cands.append((m[0], m[1], c))
        if not cands:
            # ④ 无候选 → 无合同付款。
            uncontracted_by_code[code] += float(leaf.amount or 0.0)
            continue
        best_level = max(lvl for lvl, _, _ in cands)
        best = [(mc, c) for lvl, mc, c in cands if lvl == best_level]
        if len(best) == 1:
            mc, c = best[0]
            contracts_by_row[rid] = _attribute(c, code, mc)
            continue
        # ③ 同层级多合同 → 先按供应商区分, 再按流程详情含合同名, 仍不唯一→歧义(交用户)。
        vmatch = [
            (mc, c)
            for mc, c in best
            if _same_normalized_vendor(
                vendor,
                normalized_vendor_by_key[(c.contract_id, project)],
            )
        ]
        if len(vmatch) == 1:
            mc, c = vmatch[0]
            contracts_by_row[rid] = _attribute(c, code, mc)
            continue
        detail = _norm(leaf.detail)
        named = [(mc, c) for mc, c in best if c.name and _norm(c.name) in detail]
        if len(named) == 1:
            mc, c = named[0]
            contracts_by_row[rid] = _attribute(c, code, mc)
        else:
            ambiguous.add(rid)

    return ContractMatchResult(
        contracts_by_row=contracts_by_row,
        incurred_by_code={k: round(v, 2) for k, v in incurred_by_code.items()},
        uncontracted_by_code={k: round(v, 2) for k, v in uncontracted_by_code.items()},
        contract_names_by_code=dict(contract_names_by_code),
        ambiguous_row_ids=ambiguous,
        incurred_by_project_code={k: round(v, 2) for k, v in incurred_by_project_code.items()},
        names_by_project_code=dict(names_by_project_code),
        dicts_by_project_code=dict(dicts_by_project_code),
    )
