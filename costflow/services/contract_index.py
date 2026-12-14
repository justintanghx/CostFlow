"""合同口径(owner 2026-06-20): 合同台账 → 识别索引(叶子码 + 识别供应商名称 + 承诺额)。纯函数, 无 Qt。

供两处:
- **视角承诺口径**: ``commitment_for_project(project)`` → 每叶子码承诺额(仅**已签**=已中标), 喂
  ``cost_rollup.contract_incurred_amount`` 的 ``commitment_by_code``(无流程合同也计 → Stucco 显示)。
- **流程向合同对齐(R3)**: ``align(project, section, vendor_key)`` 按(项目, 二级 section, **识别供应商名称**)
  找唯一已签合同; 收款单位是硬前提(不匹配/多张/无→None=各算各的)。

★合同与流程的「识别供应商名称」必须经**同一 VendorResolver** 解析(同基准, 同别名), 否则比不上。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from ..cost_code import CostCodeIndex
from .budget_recognition import classify_contracting_method, recognize_contract_leaf_code
from .contract_award_status import is_awarded
from .contract_matching import LedgerContract, _norm, ordinary_vendor_ambiguity

_is_signed = is_awarded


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
    if getattr(res, "state", "") == "ambiguous":
        return ("", raw)
    if getattr(res, "state", "") == "confirmed" and getattr(res, "vendor_id", ""):
        return (str(res.vendor_id), str(getattr(res, "vendor_name", "") or raw))
    caption = getattr(res, "unlisted_name", "") or raw
    return (_norm(caption), caption)


@dataclass(frozen=True)
class RecognizedContract:
    contract_id: str
    project: str  # 规范项目名(同 SplitRow.recognized_project_name 键空间)
    leaf_code: str  # R1 识别叶子码
    section: str  # leaf_code 的二级 section(aa-bb-0000), R3 对齐键
    vendor_key: str  # R2 识别供应商键(标准供应商 id, 解析不出则归一原名)
    vendor_name: str
    commitment: float
    signed: bool
    name: str
    method_suffix: str = (
        "0030"  # 承包方式分类(0010人工/0020材料/0030分包); division 合同归集 20 的判据
    )
    source_bound: bool = False


class ContractIndex:
    def __init__(self, recognized: List[RecognizedContract]):
        self.vendor_resolver = None
        self.source_mode = False
        self.source_eligibilities = ()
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
            if not rc.source_bound:
                self._by_project_section.setdefault((_norm(rc.project), rc.section), []).append(rc)
        for lst in self._by_project_section.values():
            lst.sort(key=lambda r: r.contract_id)  # 确定性

    def allocate_source_detail(self, detail):
        from .contract_source_allocation import allocate_source_detail
        return allocate_source_detail(detail, self.source_eligibilities)

    def commitment_for_project(self, project) -> Dict[str, float]:
        """某项目 ``{叶子码: 承诺额}``(仅已签)。供视角承诺口径 commitment_by_code。"""
        key = _norm(project)
        return {
            code: amt
            for (proj, code), amt in self.commitment_by_project_code.items()
            if proj == key
        }

    def align(self, project, flow_code, vk) -> Optional[RecognizedContract]:
        """R3: 把流程(``flow_code``)按「识别供应商名称 ``vk``」归到唯一已签合同; 无匹配/歧义/无 vk → None。

        owner 2026-06-20(统一规则, section 与 division 一致): 收款单位匹配的流程 ——
        - 尾段 ∈ {0000,0010,0030} → 归该合同;
        - 尾段 **0020(材料)→ 只归承包方式=材料的合同(method_suffix=='0020')**, 否则各算各的
          (材料码=独立材料采购标志; 买材料的流程通常选分包码 0030, 除非真有材料采购合同)。
        先试流程自身二级桶 ``aa-bb-0000``, 命中即返回; 否则(流程比 division 细)试一级桶 ``aa-00-0000``。"""
        vk = str(vk or "").strip()
        if not vk:
            return None
        p = str(flow_code or "").split("-")
        if len(p) != 3:
            return None
        aa, bb, ss = p
        pn = _norm(project)
        material_flow = ss == "0020"

        def _pick(bucket_key):
            hits = []
            for rc in self._by_project_section.get((pn, bucket_key), []):
                if rc.vendor_key != vk:
                    continue
                if material_flow and rc.method_suffix != "0020":
                    continue  # 材料流程只归材料合同(section/division 统一)
                hits.append(rc)
            if not hits:
                return None
            # 唯一性按【目标叶子码】判, 非按【命中合同行数】(审计 A3): 同(项目,section,供应商)下重复录入/
            # 同供应商多份已签合同, 只要它们 leaf_code 相同→对齐目标唯一→照常归该统一码(否则 len(hits)>1
            # 伪歧义返 None, 流程停在兄弟码上, 承诺与实付落两键被 max 各算一次=双计)。仅 ≥2 个**不同**目标码
            # 才是真歧义→不对齐各算各的。
            if len({rc.leaf_code for rc in hits}) == 1:
                return hits[0]
            return None

        hit = _pick(f"{aa}-{bb}-0000")  # 流程自身二级(bb=='00' 时即其一级)的合同
        if hit is not None:
            return hit
        if bb != "00":
            return _pick(f"{aa}-00-0000")  # 流程比 division 细 → 看其一级 division 合同
        return None

    @classmethod
    def build(
        cls,
        contracts: Sequence[LedgerContract],
        cost_code_index: CostCodeIndex,
        vendor_resolver,
    ) -> "ContractIndex":
        recognized: List[RecognizedContract] = []
        assessments = {}
        source_displays = {}
        project_displays = {c.project_id: c.project for c in contracts if c.source_packet is not None and c.project_id and c.project}
        from .contract_matching import assess_ledger_source_contract
        for c in contracts:
            if c.source_packet is not None:
                assessed = assess_ledger_source_contract(c, cost_code_index.by_code)
                previous = assessments.get(c.contract_id)
                if previous is not None and previous != assessed:
                    raise ValueError("source_contract_duplicate_conflict")
                assessments[c.contract_id] = assessed
                source_displays[c.contract_id] = c
                continue

            signed = c.ordinary_cost_eligible()
            if c.vendor_id:
                vk, vname = c.vendor_id, c.vendor
            elif c.vendor_name_ambiguous or ordinary_vendor_ambiguity(c.raw):
                vk, vname = "", c.vendor
            else:
                vk, vname = vendor_key(vendor_resolver, c.vendor)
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
        for cid, assessed in assessments.items():
            if not assessed.eligible:
                continue
            c = source_displays[cid]
            display = c.source_packet.get("display", {})
            for line in assessed.contract.details:
                recognized.append(RecognizedContract(
                    contract_id=cid,
                    project=project_displays.get(line.project_id, line.project_id),
                    leaf_code=line.code, section=_section_of(line.code),
                    vendor_key=assessed.contract.supplier_key,
                    vendor_name=display.get("vendor_name", c.vendor),
                    commitment=line.amount_minor / 100, signed=True,
                    name=c.name or assessed.contract.scope, source_bound=True,
                    method_suffix=line.code.rsplit("-", 1)[-1]))
        index = cls(recognized)
        index.vendor_resolver = vendor_resolver
        index.source_mode = bool(assessments)
        index.source_eligibilities = tuple(assessments.values())
        return index


def _dedup_ledger_contracts(contracts: List[LedgerContract]) -> List[LedgerContract]:
    """owner 2026-06-21「项目名称是唯一索引」: 同一合同因【项目名两种拼写】被录多份 → 承诺翻倍。

    按 ``(规范项目名, 合同名, 供应商, 金额)`` 签名去重 —— 项目名须先经 ``project_canon`` 归一为标准名
    再比(把当初存了原文的行也"认回"标准名), 同签名只留一份(确定性: ``contract_id`` 最小者), 杜绝重复
    台账行把承诺/已发生算两遍。**不同真实项目**(不同地址, 归一后规范名不同)签名不同 → 绝不误并(守住
    Valnor 63 vs 61 Irving Ave 这类同名同额不同房的合法两份合同)。与既有 ``contract_stable_id`` 同四元组
    口径一致(仅项目名由原文换成归一标准名)。"""
    seen: Dict[Tuple[str, str, str, float], LedgerContract] = {}
    # 决胜偏好(审计 B3, 2026-06-21): 同签名重复时优先保留**有明细行**的那份, 其次明细带**非空登记码**的那份,
    # 末位仍 min(contract_id) 保确定性/同步幂等。否则可能留「空明细孪生」(重导入残留)→ ContractIndex.build
    # 空 lines 回退按合同名模糊取码 → 承诺落到**错误 Cost Code**(违反「按登记码入账」铁律)。仅改决胜挑选,
    # 不动去重签名/集合 → 承诺总额逐字不变(只把落码挪回登记码)。
    def _prefer(x):
        lines = list(getattr(x, "lines", None) or [])
        return (
            0 if lines else 1,
            0 if any(code for code, _ in lines) else 1,
            str(getattr(x, "contract_id", "")),
        )

    source_seen = {}
    for c in sorted(contracts, key=_prefer):
        if c.source_packet is not None:
            identity = tuple(c.source_packet.get("source_identity", ()))
            key = (identity, c.project_id)
            previous = source_seen.get(key)
            if previous is not None and previous.source_packet != c.source_packet:
                raise ValueError("source_contract_duplicate_conflict")
            source_seen.setdefault(key, c)
            continue
        sig = (
            _norm(getattr(c, "project", "")),
            _norm(getattr(c, "name", "")),
            _norm(getattr(c, "vendor", "")),
            round(float(getattr(c, "amount", 0.0) or 0.0), 2),
        )
        if sig not in seen:
            seen[sig] = c
    return list(source_seen.values()) + list(seen.values())


def _default_project_canon(db, org_id):
    """用项目主数据自建 ``token->规范项目名`` 归一器(owner 2026-06-21「每次都先归一再比」)。

    调用方没传 ``project_canon`` 时兜底, 保证**所有**统计路径(科目视角/成本汇总/状态栏)都先把台账
    project_id 归一成标准项目名再分组去重 —— 否则某路径漏归一会让"项目名两种拼写"双计或漏计。
    建不出(无项目主数据等)→ 恒等函数(不崩, 行为同改前)。"""
    try:
        from ..master_data_sync import load_projects_from_db
        from ..project_map import ProjectResolver

        pr = ProjectResolver(load_projects_from_db(db, org_id))

        def _canon(tok):
            try:
                token = str(tok or "")
                master = pr.index.by_id.get(token.upper())
                if master:
                    return pr.index.accounting_project(master).name
                caption = token.removeprefix("raw:")
                matches = pr.field_projects(caption, project_field=True)
                return (matches[0].project_name or matches[0].original_name) if len(matches) == 1 else caption
            except Exception:
                return str(tok or "")

        return _canon
    except Exception:
        return lambda t: str(t or "")


def _h1_recanon_ambiguous(db, org_id, contracts: List[LedgerContract]) -> List[LedgerContract]:
    """审计 H1 安全修: 同一物理项目以两种原文拼写录入, 其一 resolve 成 **ambiguous/unmatched** 时 canon 退回
    原文 → 与 confirmed 标准名签名不同 → 去重不并 → 承诺按项目视角被算两次(真实库 S0120「1059 Ernst Way」歧义
    拼写 vs「…Concord CA 94518」确认拼写, 同 4 份合同 $66,360 双算成 $132,720)。

    **resolver 感知、严防误并**: 仅当一份合同的项目 token 解析为 ambiguous, 且存在另一份 (合同名,供应商,金额)
    **完全相同**的合同、其项目是**已确认**标准名、且该确认项目**在这个歧义 token 的候选集里**时, 才把歧义这份
    认回该确认项目(去重并掉)。否则保留 —— 绝不把 ADU(S0341)的独立合同误并进主屋(S0120)(误并之害甚于双计)。"""
    try:
        from ..master_data_sync import load_projects_from_db
        from ..project_map import ProjectResolver

        pr = ProjectResolver(load_projects_from_db(db, org_id))
    except Exception:  # noqa: BLE001 — 无项目主数据 → 不动(行为同改前)
        return contracts

    def _sig3(c):
        return (
            _norm(getattr(c, "name", "")),
            _norm(getattr(c, "vendor", "")),
            round(float(getattr(c, "amount", 0.0) or 0.0), 2),
        )

    # 已确认拼写的 (名,供应商,金额) → 标准项目名。
    confirmed: Dict[Tuple[str, str, float], str] = {}
    for c in contracts:
        if c.source_packet is not None:
            continue
        try:
            r = pr.resolve_token(str(getattr(c, "project", "") or ""))
        except Exception:  # noqa: BLE001
            r = None
        if r is not None and getattr(r, "state", "") in ("confirmed", "suggested"):
            nm = getattr(r, "project_name", "") or ""
            if nm:
                confirmed.setdefault(_sig3(c), nm)
    if not confirmed:
        return contracts

    for c in contracts:
        if c.source_packet is not None:
            continue
        try:
            r = pr.resolve_token(str(getattr(c, "project", "") or ""))
        except Exception:  # noqa: BLE001
            r = None
        if r is None or getattr(r, "state", "") not in ("ambiguous", "unmatched"):
            continue
        target = confirmed.get(_sig3(c))
        if not target:
            continue
        cand_names = {str(getattr(p, "name", "") or "") for p in (getattr(r, "candidates", []) or [])}
        if target in cand_names:  # 确认项目须在歧义候选里 → 才认回(防误并 ADU)
            c.project = target
    return contracts


def load_ledger_contracts(db, org_id, project_canon=None, *, vendor_resolver=None) -> list[LedgerContract]:
    """读合同台账 → **去重后**的 ``LedgerContract`` 列表(承诺索引/合同匹配/成本汇总 三处共用)。

    ``project_canon(token)->规范项目名``; 缺省 ``None`` → :func:`_default_project_canon` 按项目主数据
    自建(owner 2026-06-21: 每路径都先把项目名归一成标准名再比)。去重见 :func:`_dedup_ledger_contracts`
    (防同一合同因项目名两种拼写被录多份而承诺/合同金额算两遍)。统一此前散在主窗/project_views/diag/
    本模块四处的台账→LedgerContract 装配。"""
    from ..db import ContractLedgerDAO, MasterDataMirrorDAO

    if project_canon is None:
        project_canon = _default_project_canon(db, org_id)
    ledger_dao = ContractLedgerDAO(db)
    vendor_names_by_id = {
        str(row["vendor_id"] or "").strip(): str(row["vendor_name"] or "").strip()
        for row in MasterDataMirrorDAO(db).list_vendors(org_id)
        if str(row["vendor_id"] or "").strip() and str(row["vendor_name"] or "").strip()
    }
    from .supplier_directory import contract_supplier, supplier_resolver_from_index

    vendor_name_counts: dict[str, int] = {}
    for name in vendor_names_by_id.values():
        key = _norm(name)
        vendor_name_counts[key] = vendor_name_counts.get(key, 0) + 1
    override_vendor_ids = ledger_dao.recognized_vendor_overrides(org_id)
    if vendor_resolver is None:
        from ..master_data_sync import load_vendors_from_db

        vendor_resolver = supplier_resolver_from_index(load_vendors_from_db(db, org_id))
    contracts: List[LedgerContract] = []
    for c, lines in ledger_dao.list_with_lines(org_id):
        keys = c.keys()
        raw = c["raw_json"] if "raw_json" in keys else {}
        from .contract_source_records import source_contract_packet_from_raw
        source_packet = source_contract_packet_from_raw(raw)
        if source_packet is not None:
            from .supplier_directory import source_contract_supplier

            name, uid = str(c["vendor_name"] or ""), str(c["vendor_id"] or "")
            if str(c["id"]) not in override_vendor_ids:
                name, uid, source_packet = source_contract_supplier(c, source_packet, vendor_resolver)
            contracts.append(LedgerContract(
                contract_id=str(c["id"]), name=str(c["contract_name"] or ""),
                vendor=name, project=project_canon(str(c["project_id"] or "")),
                project_id=str(c["project_id"] or ""), vendor_id=uid,
                amount=c["contract_amount"], award_status=c["award_status"] if "award_status" in keys else None,
                source_packet=source_packet,
                physical_lines=[{"line_id": str(ln["id"]),
                    "line_project_id": str(ln["project_id"] or ""),
                    "scope_cost_code": str(ln["scope_cost_code"] or ""),
                    "split_amount": ln["split_amount"]} for ln in lines]))
            continue
        head_proj = project_canon(str(c["project_id"] or ""))
        # owner 2026-06-21: 一个合同可涉及**多项目**(每条明细行带自己的 project_id)。按明细行各自项目(归一)
        # 分组, **每个项目出一份** LedgerContract(同 contract_id 不同 project)→ 承诺/合同金额/归属按项目
        # 分别归集。配套 match_contracts 索引按 (contract_id, 项目) 建键避免撞键。明细行无 project_id(旧行)
        # → 落合同头项目。单项目合同(全部明细同项目)→ 仍只一份, 与单项目时行为完全一致。
        by_proj: Dict[str, list] = {}
        for ln in lines:
            lkeys = ln.keys()
            lp = (
                project_canon(str(ln["project_id"]))
                if ("project_id" in lkeys and ln["project_id"])
                else head_proj
            )
            by_proj.setdefault(lp, []).append(
                (str(ln["scope_cost_code"] or ""), float(ln["split_amount"] or 0.0))
            )
        if not by_proj:  # 无明细行 → 合同头一份(空 lines, 承诺退合同金额)
            by_proj[head_proj] = []
        contract_id = str(c["id"])
        effective_vendor_name, identity, _ = contract_supplier(
            c, vendor_resolver, vendor_names_by_id, override_vendor_ids
        )
        common = dict(
            contract_id=contract_id,
            name=str(c["contract_name"] or ""),
            vendor=effective_vendor_name, vendor_id=identity,
            amount=float(c["contract_amount"] or 0.0),
            signed_date=str(c["signed_date"] or ""),
            contract_method=str(
                (c["contracting_method"] if "contracting_method" in keys else "") or ""
            ),
            award_status=c["award_status"] if "award_status" in keys else "",
            raw=raw,
            physical_lines=[{"contract_amount": c["contract_amount"], "split_amount": line["split_amount"]}
                            for line in lines],
            vendor_name_ambiguous=vendor_name_counts.get(_norm(effective_vendor_name), 0) > 1,
        )
        for proj, plines in by_proj.items():
            contracts.append(LedgerContract(project=proj, lines=plines, **common))
    contracts = _h1_recanon_ambiguous(db, org_id, contracts)  # H1: 歧义拼写认回已确认项目(防双计)
    return _dedup_ledger_contracts(contracts)


def build_contract_index(
    db, org_id, cost_code_index, vendor_resolver, project_canon=None
) -> ContractIndex:
    """从 ``ContractLedgerDAO`` 读台账 → ``ContractIndex``(承诺口径)。台账装配+归一+去重见
    :func:`load_ledger_contracts`(owner 2026-06-21 项目名唯一索引去重)。"""
    return ContractIndex.build(
        load_ledger_contracts(db, org_id, project_canon, vendor_resolver=vendor_resolver), cost_code_index, vendor_resolver
    )
