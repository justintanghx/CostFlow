"""合同口径(owner 2026-06-20): 合同台账 → 识别索引(叶子码 + 识别收款单位 + 承诺额)。纯函数, 无 Qt。

供两处:
- **视角承诺口径**: ``commitment_for_project(project)`` → 每叶子码承诺额(仅**已签**=已中标), 喂
  ``cost_rollup.contract_incurred_amount`` 的 ``commitment_by_code``(无流程合同也计 → Stucco 显示)。
- **流程向合同对齐(R3)**: ``align(project, section, vendor_key)`` 按(项目, 二级 section, **识别收款单位**)
  找唯一已签合同; 收款单位是硬前提(不匹配/多张/无→None=各算各的)。

★合同与流程的「识别收款单位」必须经**同一 VendorResolver** 解析(同基准, 同别名), 否则比不上。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from ..cost_code import CostCodeIndex
from .budget_recognition import classify_contracting_method, recognize_contract_leaf_code
from .contract_matching import LedgerContract, _norm


def _is_signed(award_status) -> bool:
    """owner 2026-06-20: 仅「已中标」计已发生;「在投标中」/空 不计。"""
    s = str(award_status or "")
    return ("中标" in s) and ("投标中" not in s)


def _section_of(code: str) -> str:
    """叶子码 → 其二级 section ``aa-bb-0000``。"""
    p = str(code or "").split("-")
    return f"{p[0]}-{p[1]}-0000" if len(p) == 3 else ""


def vendor_key(resolver, raw_name) -> Tuple[str, str]:
    """``(key, 标准名)``: 解析到标准供应商 → key=vendor_id; 否则 key=归一原名(同基准兜底)。

    流程侧对齐时用同款 key(识别 vendor_id 优先, 缺则归一名), 保证合同↔流程同基准比对。"""
    raw = str(raw_name or "").strip()
    if not raw or resolver is None:
        return ("", raw)
    try:
        res = resolver.resolve(raw)
    except Exception:  # noqa: BLE001 — 解析失败退回归一原名, 不崩
        return (_norm(raw), raw)
    if getattr(res, "state", "") in ("confirmed", "suggested") and getattr(res, "vendor_id", ""):
        return (str(res.vendor_id), str(getattr(res, "vendor_name", "") or raw))
    return (_norm(raw), raw)


@dataclass(frozen=True)
class RecognizedContract:
    contract_id: str
    project: str  # 规范项目名(同 SplitRow.recognized_project_name 键空间)
    leaf_code: str  # R1 识别叶子码
    section: str  # leaf_code 的二级 section(aa-bb-0000), R3 对齐键
    vendor_key: str  # R2 识别收款单位键(标准供应商 id, 解析不出则归一原名)
    vendor_name: str
    commitment: float
    signed: bool
    name: str
    method_suffix: str = "0030"  # 承包方式分类(0010人工/0020材料/0030分包); division 合同归集 20 的判据


class ContractIndex:
    def __init__(self, recognized: List[RecognizedContract]):
        self.recognized = recognized
        self.commitment_by_project_code: Dict[Tuple[str, str], float] = {}
        self.names_by_project_code: Dict[Tuple[str, str], List[str]] = {}
        self._by_project_section: Dict[Tuple[str, str], List[RecognizedContract]] = {}
        for rc in recognized:
            if not rc.signed or not rc.leaf_code:
                continue  # 仅已签计入承诺/对齐
            pk = (_norm(rc.project), rc.leaf_code)
            self.commitment_by_project_code[pk] = round(
                self.commitment_by_project_code.get(pk, 0.0) + rc.commitment, 2
            )
            nm = self.names_by_project_code.setdefault(pk, [])
            if rc.name and rc.name not in nm:
                nm.append(rc.name)
            self._by_project_section.setdefault((_norm(rc.project), rc.section), []).append(rc)
        for lst in self._by_project_section.values():
            lst.sort(key=lambda r: r.contract_id)  # 确定性

    def commitment_for_project(self, project) -> Dict[str, float]:
        """某项目 ``{叶子码: 承诺额}``(仅已签)。供视角承诺口径 commitment_by_code。"""
        key = _norm(project)
        return {
            code: amt
            for (proj, code), amt in self.commitment_by_project_code.items()
            if proj == key
        }

    def align(self, project, flow_code, vk) -> Optional[RecognizedContract]:
        """R3: 把流程(``flow_code``)按「识别收款单位 ``vk``」归到唯一已签合同; 无匹配/歧义/无 vk → None。

        owner 2026-06-20:
        ① **二级码(section)合同**: 流程在同二级 ``aa-bb`` + vendor → 归(含材料 20)。
        ② **一级码(division)合同**: 流程在同大类 ``aa-**`` + vendor, 尾段 ∈ {0000,0010,0030} → 归;
           尾段 **0020(材料)→ 不归**(独立材料采购), **除非该合同承包方式=材料(method_suffix==0020)**。
        先试二级桶(流程自身 section), 命中即返回; 否则(流程比 division 细)试一级桶(带材料排除)。"""
        vk = str(vk or "").strip()
        if not vk:
            return None
        p = str(flow_code or "").split("-")
        if len(p) != 3:
            return None
        aa, bb, ss = p
        pn = _norm(project)

        def _pick(bucket_key, division):
            hits = []
            for rc in self._by_project_section.get((pn, bucket_key), []):
                if rc.vendor_key != vk:
                    continue
                if division and ss == "0020" and rc.method_suffix != "0020":
                    continue  # 一级码合同: 材料流程不归(除非合同本身是材料合同)
                hits.append(rc)
            return hits[0] if len(hits) == 1 else None

        # ① 流程自身二级(或正好在某 division 上)的合同。bb=='00' 时这就是一级桶(带材料排除)。
        hit = _pick(f"{aa}-{bb}-0000", division=(bb == "00"))
        if hit is not None:
            return hit
        # ② 流程比 division 细(bb!='00') → 看其一级 division 合同(带材料排除)。
        if bb != "00":
            return _pick(f"{aa}-00-0000", division=True)
        return None

    @classmethod
    def build(
        cls,
        contracts: Sequence[LedgerContract],
        cost_code_index: CostCodeIndex,
        vendor_resolver,
    ) -> "ContractIndex":
        recognized: List[RecognizedContract] = []
        for c in contracts:
            signed = _is_signed(getattr(c, "award_status", ""))
            vk, vname = vendor_key(vendor_resolver, getattr(c, "vendor", ""))
            method = getattr(c, "contract_method", "")
            msuffix = classify_contracting_method(method)
            name = getattr(c, "name", "")
            lines = list(getattr(c, "lines", []) or []) or [("", getattr(c, "amount", 0.0))]
            for scc, amt in lines:
                leaf, _d = recognize_contract_leaf_code(scc, method, name, cost_code_index)
                if not leaf:
                    continue  # 识别不出 → 列清单由 owner 处理, 不瞎猜
                recognized.append(
                    RecognizedContract(
                        contract_id=str(getattr(c, "contract_id", "")),
                        project=str(getattr(c, "project", "")),
                        leaf_code=leaf,
                        section=_section_of(leaf),
                        vendor_key=vk,
                        vendor_name=vname,
                        commitment=float(amt or 0.0),
                        signed=signed,
                        name=name,
                        method_suffix=msuffix,
                    )
                )
        return cls(recognized)


def build_contract_index(
    db, org_id, cost_code_index, vendor_resolver, project_canon=None
) -> ContractIndex:
    """从 ``ContractLedgerDAO`` 读台账 → ``ContractIndex``。

    ``project_canon(token)->规范项目名``(与流程 recognized_project_name 同键空间; 缺省原样)。
    顺带统一台账 → LedgerContract 装配(此前散在主窗/project_views/diag 三处复制)。"""
    from ..db import ContractLedgerDAO

    contracts: List[LedgerContract] = []
    for c, lines in ContractLedgerDAO(db).list_with_lines(org_id):
        proj_raw = str(c["project_id"] or "")
        proj = project_canon(proj_raw) if project_canon else proj_raw
        keys = c.keys()
        contracts.append(
            LedgerContract(
                contract_id=str(c["id"]),
                name=str(c["contract_name"] or ""),
                vendor=str(c["vendor_name"] or ""),
                project=proj,
                amount=float(c["contract_amount"] or 0.0),
                signed_date=str(c["signed_date"] or ""),
                contract_method=str(
                    (c["contracting_method"] if "contracting_method" in keys else "") or ""
                ),
                award_status=str((c["award_status"] if "award_status" in keys else "") or ""),
                lines=[
                    (str(ln["scope_cost_code"] or ""), float(ln["split_amount"] or 0.0))
                    for ln in lines
                ],
            )
        )
    return ContractIndex.build(contracts, cost_code_index, vendor_resolver)
