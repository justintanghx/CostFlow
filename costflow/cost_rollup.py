"""Shared cost rollup helpers for all v2 grid views.

The functions in this module operate on presenter buckets of
``(Record, SplitRow)`` pairs and intentionally avoid any Qt dependency. Views
should format the returned numbers, not recalculate them independently.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

_CODE_RE = re.compile(r"^\s*(\d+)-(\d+)-(\d+)\s*$")

#: bug#4 场景2(owner 铁律「用户改过的单元格永不被重算覆盖」): 用户把"待发生"清空(override_value='')是
#: **用户值**(=该码无待发生), 必须当覆盖 honored、绝不当"无覆盖"去重 derive b-i(否则删了过会又被重算补回
#: =还原)。纯函数判定改动、**零额外查询/循环**(O(1) 比较, 不增任何卡顿)。默认开; 置
#: ``COSTFLOW_HONOR_EMPTY_OVERRIDE=0`` 回退旧"空串=无覆盖"语义。
_HONOR_EMPTY_OVERRIDE = os.environ.get("COSTFLOW_HONOR_EMPTY_OVERRIDE", "1") != "0"


def to_float(value) -> float:
    try:
        return float(str(value or "0").replace(",", "").strip() or 0.0)
    except (TypeError, ValueError):
        return 0.0


def leaf_items(bucket: Sequence[Tuple[object, object]]) -> List[Tuple[object, object]]:
    """Return leaf split rows from a bucket, excluding visible parents."""
    child_parent_ids = {
        getattr(sr, "parent_row_id", None)
        for _rec, sr in bucket
        if getattr(sr, "parent_row_id", None)
    }
    seen_rows: Set[str] = set()
    out: List[Tuple[object, object]] = []
    for rec, sr in bucket:
        row_id = str(getattr(sr, "row_id", "") or "")
        if not row_id or row_id in seen_rows or row_id in child_parent_ids:
            continue
        seen_rows.add(row_id)
        out.append((rec, sr))
    return out


def project_recognition_row(leaf, engine):
    """两层: 项目识别落在取数叶子(无需拆分行 L0 / 拆分科目行 L3)自身。
    兼容遗留三层(L3 自身无识别、父拆分项目行 L2 有识别) → 叶子自身无识别 id/state 时爬到父行。
    ``engine`` 提供 all_rows 查父(无则原样返回)。"""
    level = getattr(leaf, "level", None)
    if level in (0, 2):
        return leaf
    if level == 3 and (
        getattr(leaf, "recognized_project_id", "") or getattr(leaf, "recognized_project_state", "")
    ):
        return leaf
    parent_id = getattr(leaf, "parent_row_id", None)
    if parent_id and engine is not None:
        parent = getattr(engine, "all_rows", {}).get(parent_id)
        if parent is not None:
            return parent
    return leaf


def flow_amount(bucket: Sequence[Tuple[object, object]]) -> float:
    """Sum source flow Amount once per record."""
    seen: Set[int] = set()
    total = 0.0
    for rec, _sr in bucket:
        record_id = int(getattr(rec, "record_id", -1))
        if record_id in seen:
            continue
        seen.add(record_id)
        getter = getattr(rec, "get", None)
        total += to_float(getter("amount") if getter else "")
    return round(total, 2)


def split_amount(bucket: Sequence[Tuple[object, object]]) -> float:
    """Sum leaf split amounts once."""
    return round(
        sum(to_float(getattr(sr, "split_amount", 0.0)) for _rec, sr in leaf_items(bucket)), 2
    )


def contract_incurred_amount(
    bucket: Sequence[Tuple[object, object]],
    contracts_by_row: Dict[str, dict],
    commitment_by_code: Optional[Dict[str, float]] = None,
) -> float:
    """已发生成本（动态成本大改造 II, R16; 承诺口径统一 owner 2026-06-20）。

    ★``commitment_by_code`` 不为 ``None``(合同口径批起): 改用**每叶子码** ``max(合同承诺额, 该码实付)``
    口径 —— ``{code: 已签合同承诺额}`` 与 bucket 内各码实付(按 ``recognized_cost_code`` 归集)逐码取大
    求和。**已签未付的码(实付 0)计全额承诺**(无流程合同也计, 如 Stucco)。各码独立加性 → 明细==合计、
    确定不浮。承诺码 = 合同台账**登记码**本身(owner 2026-06-21「显性所算」: 不按承包方式换码), 流程经
    ContractIndex / split 引擎「向合同对齐」到同一登记码, 故此处流程已与合同同码, 取大不双计; 没合同没
    流程的码两边皆无 → 0。

    ★退款口径(审计 #2, owner 2026-06-21「无合同付款」含退款负数): **有承诺的码**用 ``max(承诺,实付)``
    (已签合同的「已发生」以承诺额为底, 一笔退款不把它拉到承诺以下——合同义务未减); **无承诺的码**(commit
    ≤0)用**实付净额本身**(含退款负数), 绝不 ``max(0,…)`` 夹成 0——否则退款被悄悄吞掉, 与「已发生=已签
    合同+无合同付款」口径相违(无合同付款本就可为负)。真实库 19 个无承诺退款码此前被吞 ~$10,920。

    ``commitment_by_code`` 为 ``None``(本批落地前 / 旧调用): 维持原**逐(合同,码)** 口径不变 ——
    每 ``(contract_id, code)`` = ``max(台账拆分额, Σ归属流程额)`` + 无合同付款(``contracts_by_row``
    把叶子映射到归属合同, ``amount``=该码台账拆分额, ``cost_code``=叶子码)。"""
    if commitment_by_code is not None:
        paid_by_code: Dict[str, float] = {}
        for _rec, sr in leaf_items(bucket):
            code = str(
                getattr(sr, "recognized_cost_code", "") or getattr(sr, "cost_code", "") or ""
            )
            paid_by_code[code] = paid_by_code.get(code, 0.0) + to_float(
                getattr(sr, "split_amount", 0.0)
            )
        codes = set(paid_by_code) | set(commitment_by_code)
        total = 0.0
        for c in codes:
            commit = to_float(commitment_by_code.get(c, 0.0))
            paid = paid_by_code.get(c, 0.0)
            # 有承诺码: 承诺为底取大(退款不抵消合同义务); 无承诺码: 实付净额(退款负数照实减, 不夹 0)。
            total += max(commit, paid) if commit > 0 else paid
        return round(total, 2)
    ledger_by_key: Dict[Tuple[str, str], float] = {}
    flow_by_key: Dict[Tuple[str, str], float] = {}
    uncontracted = 0.0
    for _rec, sr in leaf_items(bucket):
        split = to_float(getattr(sr, "split_amount", 0.0))
        contract = contracts_by_row.get(getattr(sr, "row_id", ""))
        cid = str(contract.get("contract_id") or "") if contract else ""
        if contract and cid:
            key = (cid, str(contract.get("cost_code") or ""))
            # 台账拆分额对同一 (合同,码) 恒定; 流程额按叶子累加。
            ledger_by_key[key] = to_float(contract.get("amount"))
            flow_by_key[key] = flow_by_key.get(key, 0.0) + split
        else:
            uncontracted += split
    total = uncontracted
    for key, ledger in ledger_by_key.items():
        total += max(ledger, flow_by_key.get(key, 0.0))
    return round(total, 2)


def paid_amount(
    bucket: Sequence[Tuple[object, object]], contracts_by_row: Dict[str, dict]
) -> float:
    """Payment total uses the actual leaf split rows."""
    return split_amount(bucket)


@dataclass
class DynamicCost:
    incurred: float
    unincurred: float
    dynamic: float


# ---------------------------------------------------------------------------
# Cost Code hierarchy rollup (owner 2026-06-12: 一级=Σ二级, 二级=Σ三级,
# 三级=自己的取数行; 父级直接挂的数据也算进它那一级; 各成本列独立纯求和)
# ---------------------------------------------------------------------------


def code_ancestors(code: str) -> List[str]:
    """该 Cost Code 的上级码（不含自身）: 三级 ``aa-bb-cccc`` → [``aa-bb-0000``, ``aa-00-0000``];
    二级 ``aa-bb-0000`` → [``aa-00-0000``]; 一级 ``aa-00-0000`` → []。

    非 ``aa-bb-cccc`` 形（未识别/自由文本码）→ []（自成一档, 不并入任何层级）。位数原样保留。"""
    m = _CODE_RE.match(str(code or ""))
    if not m:
        return []
    aa, bb, cc = m.group(1), m.group(2), m.group(3)
    l1 = f"{aa}-00-0000"
    l2 = f"{aa}-{bb}-0000"
    anc: List[str] = []
    if int(cc) != 0 and code != l2:  # 三级 → 上挂二级
        anc.append(l2)
    if int(bb) != 0 and code != l1:  # 二级/三级 → 上挂一级
        anc.append(l1)
    return anc


def hierarchy_rollup(
    own_by_code: Dict[str, Dict[str, float]],
    target_codes: Optional[Iterable[str]] = None,
    columns: Optional[Iterable[str]] = None,
) -> Dict[str, Dict[str, float]]:
    """把「每个码自己的金额」按 Cost Code 层级**纯求和**卷成「每个码的汇总金额」。

    ``own_by_code[code][col]`` = 该码**自己的**某成本列金额（只来自直接识别在该码上的取数行,
    各码互不重叠——每行只计在它的识别码上一次）。返回 ``rolled[code][col]`` =
    ``Σ own[d][col]``，d 取遍 {该码自身 + 其全部下级码}。即 一级=Σ二级=Σ三级、二级=Σ三级、
    三级=自己；直接挂在父级（一/二级）的数据也算进该父级。**每个成本列独立求和、互不影响。**

    ``target_codes`` 额外要出现在结果里的码（如字典里存在但本期无数据的父级码, 用于科目视角
    显示其层级小计行）; 结果码集合 = ``own_by_code`` 的码 ∪ ``target_codes``。
    ``columns`` 限定参与求和的列; 省略则取 ``own_by_code`` 中出现过的全部列。
    **纯函数, 无 Qt 依赖。预算金额不要传进来——owner: 预算不参与层级汇总。**"""
    if columns is None:
        cols: Set[str] = set()
        for vals in own_by_code.values():
            cols.update(vals.keys())
    else:
        cols = set(columns)
    targets: Set[str] = set(target_codes or ()) | set(own_by_code.keys())
    # 有数据的码, 其上级码自动成为结果行(科目视角要显示该父级的层级小计), 即便父级本身无数据。
    for code in list(own_by_code.keys()):
        targets.update(code_ancestors(code))
    rolled: Dict[str, Dict[str, float]] = {c: {k: 0.0 for k in cols} for c in targets}
    for code, vals in own_by_code.items():
        nodes = [code] + code_ancestors(code)
        for node in nodes:
            bucket = rolled.get(node)
            if bucket is None:
                continue
            for k in cols:
                bucket[k] += to_float(vals.get(k, 0.0))
    for c in rolled:
        for k in cols:
            rolled[c][k] = round(rolled[c][k], 2)
    return rolled


def budget_leaf_codes(
    budget_by_code: Dict[str, float],
    *,
    declared_codes: Iterable[str] | None = None,
) -> Set[str]:
    """返回「应计入预算合计的码」——每条预算只在其**最细层级**算一次, 防小计行与明细行预算翻倍。

    owner 2026-06-12: 各项目预算编制标准不一(预算可能只挂在叶子、或挂在父级独立一笔、或父级是
    下级明细的小计行)。为对各种结构都不重复计, 规则 = 一个有预算的码被计入 **iff 它没有任何
    「也有预算的下级码」**; 若有(说明它更可能是这些下级明细的小计/上卷), 则跳过它、只算下级。

    例: {09-02-0000:150, 09-02-0010:100, 09-02-0020:50} → {09-02-0010, 09-02-0020}(父级被当小计跳过);
    {09-05-0000:150}(无下级预算) → {09-05-0000}(独立, 计入)。**预算不参与层级求和(owner), 本函数
    只服务于「合计/分类汇总」时的去重, 不改各码并排展示的 own 预算。** 纯函数。"""
    coded = (
        {str(code) for code in declared_codes if str(code)}
        if declared_codes is not None
        else {str(c) for c, b in (budget_by_code or {}).items() if to_float(b)}
    )
    out: Set[str] = set()
    for code in coded:
        anc_is_self = code  # 若存在 d!=code 且 code 是 d 的祖先(d 是 code 的下级)且 d 有预算 → 跳过
        has_budgeted_descendant = any(
            d != anc_is_self and code in set(code_ancestors(d)) for d in coded
        )
        if not has_budgeted_descendant:
            out.add(code)
    return out


def dynamic_cost(incurred: float, budget: float = 0.0, override_unincurred=None) -> DynamicCost:
    """动态成本 = 已发生 + 待发生(纯数值, 不返 None)。

    数值口径(与显示口径区分): 此函数永远返浮点 ``unincurred``, 供 dynamic = incurred + unincurred
    上层进一步求和、与 budget 对账。**显示层的「严格 > 时空白」**由 ``compute_three_cols`` 单独
    处理 —— 两者数学等价(数值上 budget==incurred 时 unincurred=0, 显示上空白), 互不冲突。

    owner 2026-06-24 大改造起, 公式从 ``max(0, budget-incurred)`` 改为「budget > incurred 严格判断」,
    数学结果一致(>0 时取差, 否则 0)。``override_unincurred`` 非空时直接覆盖, dynamic 也含覆盖值。
    """
    if override_unincurred not in (None, ""):
        unincurred = to_float(override_unincurred)
    else:
        b = to_float(budget)
        i = to_float(incurred)
        unincurred = (b - i) if b > i else 0.0
    incurred_value = round(to_float(incurred), 2)
    unincurred_value = round(unincurred, 2)
    return DynamicCost(
        incurred=incurred_value,
        unincurred=unincurred_value,
        dynamic=round(incurred_value + unincurred_value, 2),
    )


def compute_three_cols(
    incurred,
    budget,
    override_unincurred=None,
    *,
    has_budget: Optional[bool] = None,
) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """owner 2026-06-24 大改造统一公式: 返叶子的 (待发生, 预算超支, 预算结余) 三元组。

    显示层口径(与数值层 ``dynamic_cost`` 区分):
      * **待发生** = ``budget - incurred`` 当且仅当 ``budget > incurred``(严格 >), 否则 ``None``(空白)
        ——除非 override 非空, 则待发生 = 用户手改值(允许 0、负数也按字面值)。
      * **预算超支** = ``dynamic - budget`` 当且仅当 ``dynamic > budget`` 严格 >, 否则 ``None``;
        ``dynamic`` = ``incurred + (unincurred or 0)``。覆盖 unincurred 后, 超支按新 dynamic 算
        (owner 第3条「超支不允许改」: 用户改的是待发生, 超支永远跟随重算)。
      * **预算结余** = ``budget - dynamic`` 当且仅当 ``budget > dynamic`` 严格 >, 否则 ``None``。
      * **超支 / 结余 严格互斥**: ``budget == dynamic`` 时两者都 ``None``(空白)。

    ``has_budget`` 为 False(明确传入)且无 override → 三列全 ``None``(无预算的码不显示这些列, 防
    噪音)。``has_budget=None`` 时自动按 ``budget > 0`` 推断, 与旧逻辑兼容。

    None 语义 ≠ 0: presenter 用 None 显空白, 父级求和把 None 当 0 加但若全 None 父级保 None
    (见 ``sum_three_cols`` / ``rollup_three_cols_by_level``)。纯函数, 无 Qt 依赖, 无副作用。
    """
    i = round(to_float(incurred), 2)
    b = round(to_float(budget), 2)
    if has_budget is None:
        has_budget = bool(b)
    # bug#4 场景2: 用户清空待发生(override='')= 用户值(空), honored、不重 derive(见 _HONOR_EMPTY_OVERRIDE)。
    if _HONOR_EMPTY_OVERRIDE:
        has_override = override_unincurred is not None
    else:
        has_override = override_unincurred not in (None, "")

    if has_override and str(override_unincurred).strip() == "":
        un_val: Optional[float] = None  # 用户显式清空待发生 → 空白, 绝不回退 b-i 重算
    elif has_override:
        un_val = round(to_float(override_unincurred), 2)
    elif not has_budget:
        un_val = None
    elif b > i:
        un_val = round(b - i, 2)
    else:
        un_val = None  # budget <= incurred → 待发生空白(严格 >)

    dyn = round(i + (un_val if un_val is not None else 0.0), 2)

    # 无预算且待发生空(无覆盖 or 用户清空)→ 三列全空。``un_val is None`` 在旧逻辑下恒等于 ``not has_override``
    # (旧非空覆盖 un_val 必为 float), 仅在"用户清空覆盖"时额外命中 → 防 honor-empty 给无预算码造出假超支。
    if not has_budget and un_val is None:
        return (un_val, None, None)

    overrun: Optional[float] = round(dyn - b, 2) if dyn > b else None
    surplus: Optional[float] = round(b - dyn, 2) if b > dyn else None
    return (un_val, overrun, surplus)


def code_level(code: str) -> int:
    """Cost Code 层级: 一级 ``aa-00-0000`` → 1; 二级 ``aa-bb-0000`` → 2; 三级 ``aa-bb-cccc`` → 3;
    非标准/未识别码(非 aa-bb-cccc 形) → 0(不并入层级, 三列空白)。与 ``code_ancestors`` 同
    ``_CODE_RE`` 口径。"""
    m = _CODE_RE.match(str(code or ""))
    if not m:
        return 0
    _aa, bb, cc = m.group(1), m.group(2), m.group(3)
    if int(bb) == 0 and int(cc) == 0:
        return 1
    if int(cc) == 0:
        return 2
    return 3


def sum_three_cols(
    triples: Iterable[Tuple[Optional[float], Optional[float], Optional[float]]],
) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """None-aware 求和三元组 (待发生, 超支, 结余): None 当 0 加, 但某列**全** None → 该列保 None(空白)。

    供「一级 = Σ 二级」「合计 = Σ 二级」「状态栏/成本汇总 = Σ 项目」复用。纯函数, 无副作用。"""
    accs: List[List[float]] = [[0.0, False], [0.0, False], [0.0, False]]  # type: ignore[list-item]
    for triple in triples:
        if not triple:
            continue
        for j in range(3):
            v = triple[j] if j < len(triple) else None
            if v is not None:
                accs[j][0] += float(v)
                accs[j][1] = True
    return tuple(round(a[0], 2) if a[1] else None for a in accs)  # type: ignore[return-value]


def _overrun_surplus_from_dynamic(
    budget: float,
    dynamic: float,
    *,
    has_budget: bool,
) -> Tuple[Optional[float], Optional[float]]:
    if not has_budget:
        return (None, None)
    overrun = round(dynamic - budget, 2) if dynamic > budget else None
    surplus = round(budget - dynamic, 2) if budget > dynamic else None
    return (overrun, surplus)


def three_cols_by_level(
    rolled_incurred_by_code: Dict[str, float],
    rolled_budget_by_code: Dict[str, float],
    *,
    budget_presence_by_code: Optional[Dict[str, object]] = None,
    unincurred_override_by_code: Optional[Dict[str, object]] = None,
    target_codes: Optional[Iterable[str]] = None,
) -> Dict[str, Tuple[Optional[float], Optional[float], Optional[float], float]]:
    """Return pending at L2 and overrun/surplus only at L1.

    替代旧的「叶子(三级)各自算 → 父级 Σ 叶子」(``rollup_three_cols_from_leaves`` 已退役) —— 真实库
    实测旧法对「已发生挂二级、预算挂三级(或反之)」的科目算错(虚高待发生、漏报超支): 同一二级下
    「超支的三级」与「省钱的三级」各算各不对冲、且已发生挂二级时三级看到 ``预算−0=全额预算``。

    **输入为已卷好(rolled, 与科目视角逐行显示完全同口径)的每码已发生与预算**(已发生 override 由调用方
    预先应用进 ``rolled_incurred_by_code``)。本函数只做层级逻辑, **不再内部卷动/去重** —— 预算与
    已发生口径全由调用方提供, 从根上杜绝「待发生 ≠ 显示预算 − 显示已发生」的视觉错位(owner: 别动预算/
    已发生逻辑)。

      * **二级**: 计算待发生供一级汇总；超支/结余不展示；动态 = 已发生 + (待发生 or 0)。
      * **三级 / 非标准码**: 待发生/超支/结余 恒 None(空白); 动态 = 该行已发生(待发生空=0)。
      * **一级**: 待发生 = Σ 其下二级；超支/结余只按一级预算与一级动态成本计算；
        动态 = 已发生(L1)+ (待发生_L1 or 0)。项目合计分别汇总各一级的超支与结余，
        因而两列可以同时非零。
        - 一级自身被手改待发生(override) → 用一级预算 + override 算, 且**其下二级三列清空**(三态: 父改→子空)。
        - **Bug1 兜底**: 一级有预算但其下无任何参与计算的二级(极少见) → 退回用一级自己预算−已发生 算
          (honor「预算直接写父级行则父级行运算」)。

    返回 ``{code: (待发生, 超支, 结余, 动态)}``: 前三 ``Optional[float]``(None=空白); **动态恒为浮点**。
    ``budget_presence_by_code`` preserves the difference between an explicit
    zero budget and a missing budget.  When omitted, legacy callers keep the
    old non-zero inference until they can provide the authoritative presence
    map. ``unincurred_override_by_code`` = 用户手改待发生(键 = 去 ``cc-`` 前缀后的码; 空串/None 视为无)。
    ``target_codes`` 让无数据的父级码也出现(科目视角显小计行)。纯函数, 无 Qt 依赖。
    """
    un_ov = unincurred_override_by_code or {}
    budget_presence = budget_presence_by_code
    codes: Set[str] = (
        set(rolled_incurred_by_code)
        | set(rolled_budget_by_code)
        | set(budget_presence or {})
        | set(un_ov)
        | set(target_codes or ())
    )
    for c in list(codes):
        codes.update(code_ancestors(c))

    def _inc(c: str) -> float:
        return to_float(rolled_incurred_by_code.get(c, 0.0))

    def _bud(c: str) -> float:
        return to_float(rolled_budget_by_code.get(c, 0.0))

    def _has_budget(c: str) -> bool:
        if budget_presence is None:
            return bool(_bud(c))
        return bool(budget_presence.get(c, False))

    l1_override = {c for c in codes if code_level(c) == 1 and un_ov.get(c) not in (None, "")}

    # ① 二级三列 + 收集二级到其一级(被一级 override 清空的二级不参与一级求和)。
    l2_three: Dict[str, Tuple[Optional[float], Optional[float], Optional[float]]] = {}
    l1_children: Dict[str, List[str]] = {}
    for c in codes:
        if code_level(c) != 2:
            continue
        anc = code_ancestors(c)
        l1 = anc[0] if anc else None
        if l1 is not None and l1 in l1_override:
            l2_three[c] = (None, None, None)  # 父级一级被手改 → 二级三列清空(三态)
            continue
        b = _bud(c)
        has_budget = _has_budget(c)
        l2_three[c] = compute_three_cols(
            _inc(c),
            b,
            un_ov.get(c),
            has_budget=has_budget,
        )
        if l1 is not None and (has_budget or c in un_ov):
            l1_children.setdefault(l1, []).append(c)

    # ② 逐码出结果。
    out: Dict[str, Tuple[Optional[float], Optional[float], Optional[float], float]] = {}
    for c in codes:
        lvl = code_level(c)
        inc = _inc(c)
        if lvl == 2:
            un, _over, _sur = l2_three.get(c, (None, None, None))
            over, sur = (None, None)
        elif lvl == 1:
            b = _bud(c)
            if c in l1_override:
                un, over, sur = compute_three_cols(
                    inc,
                    b,
                    un_ov.get(c),
                    has_budget=_has_budget(c),
                )
            else:
                kids = l1_children.get(c, [])
                if not kids:
                    # Direct L1 authority (including explicit zero) compares
                    # the rolled L1 incurred amount against that L1 budget.
                    # With no budget authority, the row remains unbudgeted and
                    # must not manufacture overrun/surplus from incurred data.
                    un, over, sur = compute_three_cols(
                        inc,
                        b,
                        None,
                        has_budget=_has_budget(c),
                    )
                else:
                    un, _child_over, _child_sur = sum_three_cols(l2_three[k] for k in kids)
                    dyn = round(inc + (un if un is not None else 0.0), 2)
                    over, sur = _overrun_surplus_from_dynamic(
                        b,
                        dyn,
                        has_budget=_has_budget(c),
                    )
                    out[c] = (un, over, sur, dyn)
                    continue
        else:  # 三级 / 非标准码
            un, over, sur = (None, None, None)
        dyn = round(inc + (un if un is not None else 0.0), 2)
        out[c] = (un, over, sur, dyn)
    return out
