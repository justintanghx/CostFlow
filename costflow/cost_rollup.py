"""Shared cost rollup helpers for all v2 grid views.

The functions in this module operate on presenter buckets of
``(Record, SplitRow)`` pairs and intentionally avoid any Qt dependency. Views
should format the returned numbers, not recalculate them independently.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from math import isfinite
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

_CODE_RE = re.compile(r"^\s*(\d+)-(\d+)-(\d+)\s*$")

def to_float(value) -> float:
    try:
        return float(str(value or "0").replace(",", "").strip() or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _strict_pending_decimal(value: object) -> Decimal:
    """Parse one persisted pending value into its authoritative cent amount."""
    try:
        text = str(value).strip()
        if "," in text:
            # Older desktop edits persisted display-formatted amounts. Accept
            # their thousands groups without masking malformed numeric data.
            if re.fullmatch(r"[+-]?[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?", text) is None:
                raise InvalidOperation
            text = text.replace(",", "")
        amount = Decimal(text)
        if not amount.is_finite():
            raise InvalidOperation
        amount = amount.quantize(Decimal("0.01"))
        number = float(amount)
        if not isfinite(number):
            raise InvalidOperation
    except (InvalidOperation, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("pending override must be a finite number") from exc
    return amount


def _strict_pending_override(value: object) -> float:
    """Parse persisted manual pending data without turning corruption into zero."""

    return float(_strict_pending_decimal(value))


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
        sum(to_float(getattr(sr, "split_amount", 0.0)) for _rec, sr in _usd_cost_leaf_items(bucket)), 2
    )


def _usd_cost_leaf_items(bucket):
    """Exclude proven currency blockers from USD sums, not from visible rows."""
    return [(record, row) for record, row in leaf_items(bucket)
            if "source_currency_unsupported_or_ambiguous" not in (getattr(row, "warning_flags", None) or [])]


def effective_leaf_amount(
    raw_amount: object,
    leaf_split_amount: object,
    *,
    admin_amount_override: object = None,
    is_split_child: bool = False,
) -> float:
    """Return authoritative effective leaf amount without mutating raw source amount.

    For an unsplit leaf (``is_split_child=False``), a present ``admin_amount_override``
    supersedes both ``raw_amount`` and stale ``leaf_split_amount``. For a split child
    row, the explicit child ``leaf_split_amount`` applies.
    """
    if (
        not is_split_child
        and admin_amount_override is not None
        and str(admin_amount_override).strip() != ""
    ):
        return round(to_float(admin_amount_override), 2)
    if is_split_child:
        return round(to_float(leaf_split_amount), 2)
    if leaf_split_amount is not None and str(leaf_split_amount).strip() != "":
        return round(to_float(leaf_split_amount), 2)
    return round(to_float(raw_amount), 2)


def resolve_contract_attribution_id(
    contract_id: object,
    known_contract_ids: Iterable[str],
) -> str | None:
    """Resolve contract attribution strictly by stable contract_id, never display text."""
    candidate = str(contract_id or "").strip()
    if not candidate:
        return None
    known = {str(cid or "").strip() for cid in known_contract_ids if str(cid or "").strip()}
    return candidate if candidate in known else None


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
        for _rec, sr in _usd_cost_leaf_items(bucket):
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
    for _rec, sr in _usd_cost_leaf_items(bucket):
        split = to_float(getattr(sr, "split_amount", 0.0))
        contract = contracts_by_row.get(getattr(sr, "row_id", ""))
        cid = str(contract.get("contract_id") or "") if contract else ""
        if contract and cid and contract.get("cost_eligible") is not False:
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
    **纯函数, 无 Qt 依赖。只能卷互不重叠的贡献；来源预算显示应使用
    ``budget_scope_values``，不能用本函数的子项和覆盖来源父项。**"""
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


def budget_scope_values(
    budget_by_code: dict[str, float],
    *,
    declared_codes: Iterable[str] | None = None,
    target_codes: Iterable[str] = (),
) -> dict[str, dict[str, float]]:
    """Preserve each entered scope; derive only scopes without a source amount.

    Descendant values never replace an entered parent (zero included). For a
    missing scope, sum the nearest entered descendants once, stopping at each
    entered parent. ``source_present`` distinguishes these derived displays
    from source values. This function does not determine a project total.
    """
    declared = set(budget_by_code if declared_codes is None else declared_codes)
    declared = {str(code) for code in declared if str(code)}
    targets = set(target_codes) | set(budget_by_code) | declared
    for code in tuple(targets):
        targets.update(code_ancestors(code))
    result = {}
    for code in targets:
        if code in declared:
            result[code] = {"budget": round(to_float(budget_by_code.get(code)), 2),
                            "present": 1.0, "source_present": 1.0}
            continue
        descendants = {
            child for child in declared if code in code_ancestors(child)
        }
        frontier = {
            child for child in descendants
            if not (set(code_ancestors(child)) & descendants)
        }
        result[code] = {
            "budget": round(sum(to_float(budget_by_code.get(child)) for child in frontier), 2),
            "present": float(bool(frontier)), "source_present": 0.0,
        }
    return result


def budget_frontier_codes(declared_codes: Iterable[str]) -> set[str]:
    """Return nearest entered scopes for a non-overlapping derived aggregate.

    This is not a replacement for a workbook's explicit project summary.
    """
    declared = {str(code) for code in declared_codes if str(code)}
    return {code for code in declared if not (set(code_ancestors(code)) & declared)}


def budget_leaf_codes(
    budget_by_code: dict[str, float],
    *,
    declared_codes: Iterable[str] | None = None,
) -> set[str]:
    """返回最细明细检查码；仅用于差异诊断及冻结历史兼容，不决定当前来源预算。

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
    """Return a subject's ``(pending, overrun, surplus)`` formula result.

    Pending defaults to ``max(budget - incurred, 0)`` and therefore remains a
    numeric value for equal, over-budget, and zero-budget cases.  A non-blank
    manual value replaces the default; a blank value means the override was
    cleared and restores the formula.  Numeric zero is a valid override.

    Overrun and surplus are immutable formula outputs derived from
    ``dynamic = incurred + pending`` and the same budget.  ``has_budget`` is
    retained only for call compatibility; a missing allocation is represented
    by numeric budget zero under the current financial contract.
    """
    i = round(to_float(incurred), 2)
    b = round(to_float(budget), 2)
    del has_budget
    has_override = (
        override_unincurred is not None
        and str(override_unincurred).strip() != ""
    )
    un_val = (
        round(to_float(override_unincurred), 2)
        if has_override
        else round(max(b - i, 0.0), 2)
    )
    dyn = round(i + un_val, 2)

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

    供「项目合计 = Σ 一级权威值」等**互不重叠范围**的 None-aware
    汇总复用。不得用它把同一棵树的父子完整范围相加。纯函数, 无副作用。"""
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


def three_cols_by_level(
    rolled_incurred_by_code: Dict[str, float],
    rolled_budget_by_code: Dict[str, float],
    *,
    budget_presence_by_code: dict[str, object] | None = None,
    unincurred_override_by_code: Optional[Dict[str, object]] = None,
    target_codes: Optional[Iterable[str]] = None,
    legacy_third_level: bool = False,
) -> Dict[str, Tuple[Optional[float], Optional[float], Optional[float], float]]:
    """Return the authoritative subject-level forecast and variance tuple.

    Inputs are already-rolled incurred and source-preserving budget values. L1
    and L2 each describe their *own complete scope*: pending is calculated from
    that row's rolled budget and rolled incurred, so direct costs attached at
    either parent level consume the same budget envelope.  Parent and child
    results overlap and must never be summed together; project/footer totals
    take L1 once. L3 returns null pending/overrun/surplus and never propagates
    historical pending locks. Its other financial fields retain their rules.
    ``legacy_third_level`` is only for frozen pre-v4 report normalization.

    Overrun and surplus use the net balance at each level. Manual pending values are
    sticky scope locks.  Their delta from the default scope formula propagates
    upward through unlocked parents; a manually locked parent ignores later
    descendant deltas.  Propagation is never pushed downward because a parent
    amount cannot be allocated among children without another business rule.
    """
    un_ov = unincurred_override_by_code or {}
    budget_presence = budget_presence_by_code

    def _nonblank(value: object) -> bool:
        return value is not None and str(value).strip() != ""

    codes: Set[str] = (
        set(rolled_incurred_by_code)
        | set(rolled_budget_by_code)
        | set(budget_presence or {})
        | {str(code) for code, value in un_ov.items() if _nonblank(value)}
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

    # Legacy L3 evaluation is used only when normalizing frozen pre-v4 reports.
    # Current calculations must not parse or cascade a historical L3 override.
    active_levels = {1, 2, 3} if legacy_third_level else {1, 2}
    standard_codes = {c for c in codes if code_level(c) in active_levels}
    children_by_code: dict[str, list[str]] = {c: [] for c in standard_codes}
    for child in standard_codes:
        ancestors = code_ancestors(child)
        if ancestors and ancestors[0] in children_by_code:
            children_by_code[ancestors[0]].append(child)

    base_pending: dict[str, float] = {}
    effective_pending: dict[str, float] = {}
    for c in standard_codes:
        base, _over, _sur = compute_three_cols(
            _inc(c),
            _bud(c),
            has_budget=_has_budget(c),
        )
        base_pending[c] = round(float(base or 0.0), 2)

    # Descendant overrides reach a parent as a delta against the descendant's
    # own automatic scope formula.  Processing deepest-first makes a manually
    # locked node a stable cascade boundary while keeping every default scope
    # calculation based on the same de-duplicated budget envelope.
    for lvl in (3, 2, 1):
        for c in sorted(code for code in standard_codes if code_level(code) == lvl):
            override = un_ov.get(c)
            if _nonblank(override):
                pending = _strict_pending_override(override)
            else:
                descendant_delta = sum(
                    effective_pending[child] - base_pending[child]
                    for child in children_by_code.get(c, ())
                )
                pending = round(max(base_pending[c] + descendant_delta, 0.0), 2)
            effective_pending[c] = pending

    out: Dict[str, Tuple[Optional[float], Optional[float], Optional[float], float]] = {}
    for c in codes:
        lvl = code_level(c)
        inc = _inc(c)
        if lvl in active_levels:
            un = effective_pending[c]
            _same_un, over, sur = compute_three_cols(
                inc,
                _bud(c),
                un,
                has_budget=_has_budget(c),
            )
        else:
            un, over, sur = None, None, None
        dyn = round(inc + (un if un is not None else 0.0), 2)
        out[c] = (un, over, sur, dyn)
    return out


def pending_override_mismatch_codes(
    pending_by_code: dict[str, object],
    unincurred_override_by_code: dict[str, object],
) -> set[str]:
    """Return manually locked L1/L2 codes that disagree with direct children.

    Direct active children are the non-overlapping comparison scope: L1 uses
    L2; L3 is inactive. Zero/blank child values do not participate, so an
    explicit zero lock remains distinct from a missing lock while still leaving
    an empty-looking row out of the comparison.
    """

    standard_codes = {
        str(code) for code in pending_by_code if code_level(str(code)) in {1, 2}
    }
    children_by_code: dict[str, list[str]] = {code: [] for code in standard_codes}
    for child in standard_codes:
        ancestors = code_ancestors(child)
        if ancestors and ancestors[0] in children_by_code:
            children_by_code[ancestors[0]].append(child)

    mismatches: set[str] = set()
    for parent, raw_override in unincurred_override_by_code.items():
        parent = str(parent)
        if code_level(parent) not in {1, 2} or raw_override is None:
            continue
        if not str(raw_override).strip():
            continue
        parent_amount = _strict_pending_decimal(raw_override)
        comparable_children: list[Decimal] = []
        for child in children_by_code.get(parent, ()):
            raw_child = pending_by_code.get(child)
            if raw_child is None:
                continue
            child_amount = _strict_pending_decimal(raw_child)
            if child_amount:
                comparable_children.append(child_amount)
        if comparable_children and sum(comparable_children, Decimal("0")) != parent_amount:
            mismatches.add(parent)
    return mismatches
