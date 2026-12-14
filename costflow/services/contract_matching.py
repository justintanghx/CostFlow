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

import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .contract_award_status import is_awarded
from .contract_source_records import ordinary_file_amounts_match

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
    return flow == contract


def ordinary_vendor_ambiguity(raw) -> bool:
    """Read an ordinary import's unresolved supplier decision."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return False
    return isinstance(raw, dict) and raw.get("_ordinary_vendor_ambiguous") is True


@dataclass
class LeafKey:
    """一条取数叶子的匹配输入(由控制层从 Record/SplitRow 提取, 保持引擎纯净)。"""

    row_id: str
    code: str = ""  # 裸识别Cost Code(未识别时兜底原码)
    project: str = ""  # 识别项目名称
    vendor: str = ""  # 识别供应商名称
    amount: float = 0.0  # split_amount
    detail: str = ""  # 流程详情文本(多候选兜底)
    project_id: str = ""
    vendor_id: str = ""
    contract_allocation: dict | None = None
    vendor_is_manual: bool = False
    warning_flags: tuple[str, ...] = ()
    source_supplier_name: str = ""
    participates_in_cost: bool = True
    vendor_resolved: bool = False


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
    award_status: str | bool | None = None
    lines: List[Tuple[str, float]] = field(default_factory=list)  # (裸 scope_cost_code, split_amount)

    project_id: str = ""
    vendor_id: str = ""
    source_packet: dict | None = None
    physical_lines: list[dict] | None = None
    raw: dict | str | None = None
    vendor_name_ambiguous: bool = False

    def codes(self) -> Set[str]:
        return {str(c).strip() for c, _ in self.lines if str(c).strip()}

    def ordinary_cost_eligible(self) -> bool:
        return is_awarded(self.award_status, self.raw) and ordinary_file_amounts_match(
            self.raw, self.physical_lines,
        )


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
    allocations_by_row: dict[str, tuple] = field(default_factory=dict)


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
        splits = [float(ln_amt or 0) for ln_code, ln_amt in c.lines
                  if code and str(ln_code).strip() == code]
        amount = sum(splits) if splits else c.amount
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
    *, cost_code_dictionary=None,
) -> ContractMatchResult:
    if any(c.source_packet is not None for c in contracts):
        return _match_source_contracts(leaves, contracts, overrides or {}, cost_code_dictionary)
    overrides = overrides or {}
    eligible = [c for c in contracts if c.ordinary_cost_eligible()]
    eligible_keys = {(c.contract_id, _norm(c.project)) for c in eligible}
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
    ambiguous_vendor_keys = set()
    for c in eligible:
        project = _norm(c.project)
        by_project[project].append(c)
        key = (c.contract_id, project)
        normalized_vendor_by_key[key] = _vendor_norm(c.vendor)
        if c.vendor_name_ambiguous or ordinary_vendor_ambiguity(c.raw):
            ambiguous_vendor_keys.add(key)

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
    for c in eligible:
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
            uncontracted_by_code[code] += float(leaf.amount or 0.0)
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
                contract = by_key[key]
                if key in eligible_keys:
                    contracts_by_row[rid] = _attribute(contract, code, matched_code)
                else:
                    contracts_by_row[rid] = _contract_dict(contract, matched_code, amount_override=0.0)
                    contracts_by_row[rid]["cost_eligible"] = False
                    uncontracted_by_code[code] += float(leaf.amount or 0.0)
                continue
            uncontracted_by_code[code] += float(leaf.amount or 0.0)
            continue
        # ② 候选 = 同项目、且其台账码层级覆盖叶子码的合同(最具体优先)。
        cands = []  # (level, matched_code, contract)
        for c in by_project.get(project, ()):
            contract_key = (c.contract_id, project)
            if not (leaf.vendor_id == c.vendor_id if leaf.vendor_id and c.vendor_id else
                    contract_key not in ambiguous_vendor_keys
                    and _same_normalized_vendor(vendor, normalized_vendor_by_key[contract_key])):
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
        # Same-level candidates already share a supplier. Use the work description to disambiguate.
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


_SOURCE_LEDGER_NOT_AWARDED = "source_contract_ledger_not_awarded"


def assess_ledger_source_contract(contract, dictionary):
    """Source eligibility plus current physical ledger agreement, fail closed."""
    from dataclasses import replace

    from .contract_source_records import (
        assess_source_contract_packet,
        cost_eligible_contract_rows,
        source_contract_paused_payment_lines,
    )
    assessment = assess_source_contract_packet(contract.source_packet,
        contract_id=contract.contract_id, dictionary=frozenset(dictionary))
    if not assessment.eligible:
        return assessment
    # A persisted blank is inactive. Packet-only callers omit the header.
    paused = contract.award_status is not None and not is_awarded(
        contract.award_status, {"_source_contract": contract.source_packet})
    lines = contract.physical_lines
    expected = {d.line_id for d in assessment.contract.details}
    valid = (isinstance(lines, list) and bool(lines) and all(isinstance(line, dict) for line in lines)
             and (not contract.project_id or contract.project_id in assessment.contract.projects))
    if valid:
        expected_header_project = assessment.contract.projects[0] if len(assessment.contract.projects) == 1 else ""
        valid = all(str(line.get("contract_project_id", line.get("project_id", contract.project_id)) or "")
                    == expected_header_project for line in lines)
    if valid:
        rows = [{**line, "contract_id": contract.contract_id,
            "contract_project_id": line.get("contract_project_id", line.get("project_id", contract.project_id)),
            "contract_amount": contract.amount,
            "vendor_id": contract.vendor_id,
            "contract_raw_json": {"_source_contract": contract.source_packet}} for line in lines]
        if paused:
            # Validate the full physical contract for retained shares. A paused
            # header never qualifies this contract for commitments or matching.
            verified = source_contract_paused_payment_lines(
                [{**row, "award_status": contract.award_status} for row in rows], dictionary,
            )
        else:
            verified = cost_eligible_contract_rows(rows, dictionary)
        valid = ({str(r.get("line_id") or "") for r in rows} == expected
                 and len(rows) == len(expected) == len(verified))
    if not valid:
        return replace(assessment, reasons=assessment.reasons + ("source_contract_physical_ledger_mismatch",))
    if paused:
        return replace(assessment, reasons=(_SOURCE_LEDGER_NOT_AWARDED,))
    return assessment


PHYSICAL_SINGLETON_BASIS = "verified_physical_singleton_contract"


def verified_physical_singleton_candidates(contracts, dictionary, *, project_ids):
    """Resolve physical-only candidates without changing the source packet model."""
    from .contract_source_records import (
        strict_complete_physical_contract_lines,
        strict_physical_singleton_line,
    )

    result = defaultdict(dict)
    complex_scopes = set()
    for contract in contracts:
        if contract.source_packet is not None or contract.project_id not in project_ids:
            continue
        lines = strict_complete_physical_contract_lines(contract.physical_lines or (), dictionary)
        if not lines or any(row.get("active_vendor_id") != contract.vendor_id
                            or row.get("vendor_override_id") not in (None, "", contract.vendor_id)
                            or row.get("vendor_id") != contract.vendor_id for row in lines):
            continue
        scope = (contract.project_id, contract.vendor_id)
        row = strict_physical_singleton_line(lines, dictionary)
        if row is None or contract.project_id != row.get("project_id"):
            complex_scopes.add(scope)
            continue
        result[scope][contract.contract_id] = (contract, row)
    return result, complex_scopes


def physical_singleton_flow_choice(leaf, candidates, source_candidates, *, authoritative_vendor_id, competing_names=()):
    """A correction is allowed only with one current eligible contract across origins."""
    from .contract_source_allocation import (
        FlowAllocation,
        _source_contract_conflict,
        money_minor,
        source_supplier_name_key,
    )

    scope = (leaf.project_id, authoritative_vendor_id)
    metadata = leaf.contract_allocation or {}
    if leaf.vendor_is_manual or (metadata.get("contract_id") and metadata.get("basis") != PHYSICAL_SINGLETON_BASIS):
        return None
    pool = candidates.get(scope, {})
    if (not authoritative_vendor_id or len(pool) != 1 or scope in source_candidates
            or (leaf.project_id, source_supplier_name_key(leaf.vendor)) in competing_names):
        return None
    contract, row = next(iter(pool.values()))
    item = metadata.get("source_item_id") or leaf.row_id
    work = metadata.get("source_work")
    if isinstance(work, dict) and work.get("source_item_id") == item and isinstance(work.get("description"), str):
        if _source_contract_conflict(work["description"], (), source_item_id=item,
                invoice_components=work.get("invoice_components", ()),
                invoice_relation_state=work.get("invoice_relation_state", "")):
            return None
    elif _source_contract_conflict(leaf.detail, ()):
        return None
    try:
        cents = money_minor(leaf.amount)
    except ValueError:
        return None
    allocation = FlowAllocation(item, leaf.project_id,
        row["scope_cost_code"], cents, contract.contract_id,
        (row["line_id"],), PHYSICAL_SINGLETON_BASIS)
    return contract, allocation


def apply_physical_singleton_matches(matching, selected):
    for row_id, (contract, allocation) in selected.items():
        matching.allocations_by_row[row_id] = (allocation,)
        if contract is not None:
            matching.contracts_by_row[row_id] = _contract_dict(contract, allocation.code)
        else:
            matching.uncontracted_by_code[allocation.code] = (
                matching.uncontracted_by_code.get(allocation.code, 0) + allocation.amount_minor / 100)


def _match_source_contracts(leaves, contracts, overrides, dictionary):
    from .contract_source_allocation import (
        FlowAllocation,
        FlowDetail,
        _source_contract_conflict,
        allocate_source_detail,
        contract_supplier_pools,
        money_minor,
        source_supplier_candidates,
    )
    def decode(value):
        if not isinstance(value, dict):
            raise ValueError("allocation_invalid")
        allocation = FlowAllocation(**{key: item for key, item in value.items() if key not in {
            "supplier_key", "amount_origin", "observed_source_total_minor",
            "effective_source_total_minor", "manual_source_delta_minor", "source_work", "project_evidence", "pre_physical_code"}})
        if (type(allocation.amount_minor) is not int
                or not isinstance(allocation.contract_id, str)
                or not isinstance(allocation.source_item_id, str) or not allocation.source_item_id
                or not isinstance(allocation.contract_line_ids, (list, tuple))
                or any(not isinstance(line_id, str) for line_id in allocation.contract_line_ids)):
            raise ValueError("allocation_invalid")
        return allocation
    result = ContractMatchResult({}, {}, {}, {}, set())
    if dictionary is None:
        result.ambiguous_row_ids.update(leaf.row_id for leaf in leaves)
        return result
    assessed = {}
    by_id = {}
    for contract in contracts:
        if contract.source_packet is None:
            continue
        item = assess_ledger_source_contract(contract, dictionary)
        if contract.contract_id in assessed and assessed[contract.contract_id] != item:
            raise ValueError("source_contract_duplicate_conflict")
        assessed[contract.contract_id] = item
        by_id[contract.contract_id] = contract
    for item in assessed.values():
        if not item.eligible:
            continue
        for line in item.contract.details:
            key = (line.project_id, line.code)
            amount = line.amount_minor / 100
            result.incurred_by_code[line.code] = result.incurred_by_code.get(line.code, 0) + amount
            result.incurred_by_project_code[key] = result.incurred_by_project_code.get(key, 0) + amount
            contract = by_id[item.contract.contract_id]
            names = result.contract_names_by_code.setdefault(line.code, [])
            project_names = result.names_by_project_code.setdefault(key, [])
            if contract.name and contract.name not in names:
                names.append(contract.name)
            if contract.name and contract.name not in project_names:
                project_names.append(contract.name)
            metadata = result.dicts_by_project_code.setdefault(key, [])
            if not any(row["contract_id"] == contract.contract_id for row in metadata):
                total = sum(detail.amount_minor for detail in item.contract.details
                            if detail.project_id == line.project_id and detail.code == line.code) / 100
                metadata.append(_contract_dict(contract, line.code, amount_override=total))
    # Rows produced by the projector already carry their exact allocation. Resolve the
    # remaining legacy leaves together, reserving explicit matches before ambiguous ones.
    covered = defaultdict(int)
    candidates = contract_supplier_pools(assessed.values())
    initial, details = {}, {}
    fixed, deferred = [], []
    for leaf in sorted(leaves, key=lambda item: item.row_id):
        if leaf.row_id in overrides or leaf.contract_allocation:
            fixed.append(leaf)
            continue
        detail = FlowDetail(leaf.row_id, leaf.project_id, leaf.vendor_id, money_minor(leaf.amount),
                            leaf.code, leaf.detail, source_supplier_name=(
                                "" if leaf.vendor_is_manual else leaf.source_supplier_name))
        rows = allocate_source_detail(detail, candidates(detail.project_id, detail.supplier_key, detail.source_supplier_name))
        if any(row.basis.startswith("remaining_contract_amount:") for row in rows):
            details[leaf.row_id] = detail
            deferred.append(leaf)
        else:
            initial[leaf.row_id] = rows
            fixed.append(leaf)
    for leaf in (*fixed, *deferred):
        if leaf.row_id in overrides:
            chosen = overrides[leaf.row_id]
            if not isinstance(chosen, (list, tuple)) or any(not isinstance(cid, str) or not cid for cid in chosen):
                result.ambiguous_row_ids.add(leaf.row_id)
                continue
            chosen = tuple(dict.fromkeys(chosen))
            if not chosen:
                allocations = (FlowAllocation(leaf.row_id, leaf.project_id, leaf.code,
                    money_minor(leaf.amount), basis="manual_contract_cleared"),)
            else:
                lines_by_contract = {}
                for cid in chosen:
                    item = assessed.get(cid)
                    lines_by_contract[cid] = tuple(line.line_id for line in item.contract.details
                        if line.project_id == leaf.project_id and line.code == leaf.code) if item and (
                            item.eligible or item.reasons == (_SOURCE_LEDGER_NOT_AWARDED,)) else ()
                if any(not ids for ids in lines_by_contract.values()):
                    result.ambiguous_row_ids.add(leaf.row_id)
                    continue
                if len(chosen) == 1:
                    cid = chosen[0]
                    allocations = (FlowAllocation(leaf.row_id, leaf.project_id, leaf.code,
                        money_minor(leaf.amount), cid, lines_by_contract[cid], "manual_contract_selection"),)
                else:
                    # More than one manual choice needs observed persisted amounts.
                    # Never infer equal shares from a list of contract IDs.
                    saved = (leaf.contract_allocation or {}).get("allocations")
                    try:
                        allocations = tuple(decode(value) for value in saved) if isinstance(saved, list) else ()
                    except (TypeError, ValueError, AttributeError):
                        allocations = ()
                    if (not allocations or any(type(a.amount_minor) is not int or not a.source_item_id
                            or not isinstance(a.contract_line_ids, (list, tuple)) or a.assumed_average for a in allocations)
                            or {a.contract_id for a in allocations} != set(chosen)
                            or sum(a.amount_minor for a in allocations) != money_minor(leaf.amount)
                            or any(a.project_id != leaf.project_id or a.code != leaf.code
                                or not a.contract_line_ids or not set(a.contract_line_ids) <= set(lines_by_contract[a.contract_id])
                                for a in allocations)):
                        result.ambiguous_row_ids.add(leaf.row_id)
                        continue
        elif leaf.contract_allocation:
            try:
                metadata = dict(leaf.contract_allocation)
                supplier_key = metadata.pop("supplier_key", "")
                effective_supplier = leaf.vendor_id if leaf.vendor_is_manual or leaf.vendor_resolved else (leaf.vendor_id or supplier_key)
                allocation = decode(metadata)
            except (TypeError, ValueError, AttributeError):
                result.ambiguous_row_ids.add(leaf.row_id)
                continue
            assessment = assessed.get(allocation.contract_id)
            from .contract_source_allocation import selected_expense_work

            work = selected_expense_work(leaf.contract_allocation, leaf.code)
            # A source-selected expense can be covered by a contract recorded
            # at its ancestor. Keep line validation on the actual ledger code.
            covered_code = bool(work and allocation.contract_id and not work.get("original_code_description")
                                and _hier_match({allocation.code}, leaf.code))
            valid_line_ids = {line.line_id for line in assessment.contract.details
                              if line.project_id == leaf.project_id and line.code == allocation.code} if assessment else set()
            source_name_valid = False
            by_name = allocation.basis.removeprefix("remaining_contract_amount:") == "exact_source_supplier_name"
            if allocation.contract_id and by_name and not leaf.vendor_is_manual:
                matches, ambiguous = source_supplier_candidates(leaf.project_id, leaf.source_supplier_name,
                                                                 assessed.values())
                source_name_valid = not ambiguous and any(c.contract_id == allocation.contract_id
                    and (not leaf.vendor_id or c.supplier_key == leaf.vendor_id) for c in matches)
            supplier_valid = (source_name_valid if by_name
                              else bool(assessment and assessment.contract.supplier_key
                                        and assessment.contract.supplier_key == effective_supplier))
            if (allocation.amount_minor != money_minor(leaf.amount)
                    or allocation.project_id != leaf.project_id
                    or (allocation.code != leaf.code and not covered_code)
                    or (allocation.contract_id and (assessment is None or not assessment.eligible
                        or not supplier_valid
                        or not allocation.contract_line_ids
                        or not set(allocation.contract_line_ids) <= valid_line_ids))):
                result.ambiguous_row_ids.add(leaf.row_id)
                paused = assessment and assessment.reasons == (_SOURCE_LEDGER_NOT_AWARDED,)
                if paused or (allocation.contract_id and by_name):
                    basis = _SOURCE_LEDGER_NOT_AWARDED if paused else "source_supplier_name_ambiguous"
                    independent = FlowAllocation(leaf.row_id, leaf.project_id, leaf.code,
                        money_minor(leaf.amount), basis=basis)
                    result.allocations_by_row[leaf.row_id] = (independent,)
                    result.uncontracted_by_code[leaf.code] = (
                        result.uncontracted_by_code.get(leaf.code, 0) + independent.amount_minor / 100)
                continue
            reason = ""
            if allocation.contract_id:
                evidence = leaf.contract_allocation.get("source_work")
                if evidence is not None:
                    if (not isinstance(evidence, dict)
                            or evidence.get("source_item_id") != allocation.source_item_id
                            or not isinstance(evidence.get("description"), str)):
                        reason = "source_contract_source_item_review"
                    else:
                        reason = _source_contract_conflict(evidence["description"], (assessment.contract,),
                            source_item_id=allocation.source_item_id,
                            invoice_components=evidence.get("invoice_components", ()),
                            invoice_relation_state=evidence.get("invoice_relation_state", ""),
                            matched_details=tuple((allocation.contract_id, line)
                                for line in assessment.contract.details if line.line_id in allocation.contract_line_ids))
                # Whole-record text may describe sibling items. It cannot veto
                # a persisted allocation with valid project/supplier/line scope.
            if reason:
                allocations = (FlowAllocation(allocation.source_item_id, leaf.project_id,
                    leaf.code, money_minor(leaf.amount), basis=reason),)
                result.ambiguous_row_ids.add(leaf.row_id)
            else:
                allocations = (allocation,)
        else:
            allocations = (allocate_source_detail(details[leaf.row_id], candidates(leaf.project_id, leaf.vendor_id, leaf.source_supplier_name), covered=covered)
                           if leaf.row_id in details else initial[leaf.row_id])
            if any(row.project_id != leaf.project_id or row.code != leaf.code for row in allocations):
                # Original-form allocation may legitimately infer/split codes.
                # This matcher receives an already-persisted leaf, including
                # protected manual codes and explicit clears. It may not move
                # that cost into another scope without rebuilding the leaf.
                result.ambiguous_row_ids.add(leaf.row_id)
                allocations = (FlowAllocation(leaf.row_id, leaf.project_id, leaf.code,
                    money_minor(leaf.amount), basis="persisted_leaf_scope_conflict"),)
        if any(item.basis == "source_supplier_name_ambiguous" for item in allocations):
            result.ambiguous_row_ids.add(leaf.row_id)
        result.allocations_by_row[leaf.row_id] = allocations
        matched = []
        for row in allocations:
            if row.contract_id and assessed[row.contract_id].eligible:
                if leaf.participates_in_cost:
                    covered[row.project_id, row.contract_id, row.code] += row.amount_minor
                contract = by_id[row.contract_id]
                source = assessed[row.contract_id].contract
                line_amount = sum(line.amount_minor for line in source.details
                                  if line.project_id == row.project_id and line.code == row.code) / 100
                matched.append(_contract_dict(contract, row.code, amount_override=line_amount))
            else:
                result.uncontracted_by_code[row.code] = result.uncontracted_by_code.get(row.code, 0) + row.amount_minor / 100
        if len(matched) == 1:
            result.contracts_by_row[leaf.row_id] = matched[0]
        elif matched:
            result.contracts_by_row[leaf.row_id] = {"contracts": matched, "multiple": True}
    return result
