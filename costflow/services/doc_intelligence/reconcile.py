"""文档智能 —— 代码对账引擎(大改造III F-M2, 纯代码零模型)。

req1 ③: "文件金额 / 各拆分 Cost Code 拆分额对否 / 识别拆分金额准否"。本模块把**系统识别值**
(收款单位/项目/Cost Code/金额/拆分)与**文件抽取值**(OCR 出的 ``ExtractedDocument``)逐项比对,
再加纯数学校验(各拆分额合计 == 录入金额)和造价指标(单方)。

铁律: **算术由代码做**(求和、相等容差), 模型/OCR 只提供"读出的值"; 比不上的标⚠️/❌交人勾选确认。
本模块纯函数(吃 dict + ExtractedDocument), 不依赖 Qt/DB, 便于只读真实库单测。
"""

from __future__ import annotations

import re
from typing import List, Optional

from .schema import (
    VERDICT_MISMATCH,
    VERDICT_MISSING,
    VERDICT_OK,
    VERDICT_WARN,
    ExtractedDocument,
    ReconItem,
    recon_status,
)

_ABS_TOL = 0.05
_REL_TOL = 0.005


def _num(x) -> Optional[float]:
    if x is None or x == "":
        return None
    try:
        return float(str(x).replace(",", "").replace("$", "").replace("¥", "").strip())
    except (TypeError, ValueError):
        return None


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(_ABS_TOL, _REL_TOL * max(abs(a), abs(b)))


def _fmt(x: Optional[float]) -> str:
    return "" if x is None else f"{x:,.2f}"


def _similar(a: str, b: str) -> float:
    """两段文字相似度 0..1(rapidfuzz token_set_ratio; 缺库降级到子串/相等)。"""
    a, b = str(a or "").strip(), str(b or "").strip()
    if not a or not b:
        return 0.0
    try:
        from rapidfuzz import fuzz

        return fuzz.token_set_ratio(a.lower(), b.lower()) / 100.0
    except Exception:  # noqa: BLE001 — 缺库降级到朴素子串/相等判断
        al, bl = a.lower(), b.lower()
        if al == bl:
            return 1.0
        return 0.6 if (al in bl or bl in al) else 0.0


def _tokens_present(needle: str, haystack: str) -> float:
    """needle 的关键词(长度≥2)有多少比例出现在 haystack 里(项目名/地址 evidence 用)。"""
    toks = [t for t in re.split(r"[\s,./\-#]+", str(needle or "").lower()) if len(t) >= 2]
    if not toks:
        return 0.0
    hay = str(haystack or "").lower()
    return sum(1 for t in toks if t in hay) / len(toks)


def reconcile(
    system: dict,
    document: Optional[ExtractedDocument] = None,
    *,
    fuzzy_threshold: float = 0.6,
) -> List[ReconItem]:
    """系统识别值 vs 文件抽取值 → ``List[ReconItem]``(左=系统/中=AI/右=勾选 的数据源)。

    ``system`` 键(均可缺): amount, payee, project_name, project_addr, cost_code,
        split_amounts(list[float]), area, area_type。
    ``document``: 文件 OCR 抽取的 ``ExtractedDocument``(有 total/vendor/raw_text); None=无附件,
        只做系统内部数学体检(拆分额合计 vs 录入金额)。
    """
    items: List[ReconItem] = []
    amount = _num(system.get("amount"))
    splits = [s for s in (_num(x) for x in (system.get("split_amounts") or [])) if s is not None]

    # 1) 纯数学: 各拆分额合计 == 录入金额(split invariant; 无附件也做 → 可对全库体检)。
    if amount is not None and splits:
        ssum = round(sum(splits), 2)
        ok = _close(ssum, amount)
        items.append(
            ReconItem(
                field="split_sum",
                label="拆分金额合计",
                system_value=_fmt(amount),
                ai_value=_fmt(ssum),
                verdict=VERDICT_OK if ok else VERDICT_MISMATCH,
                confidence=1.0 if ok else 0.2,
                reason=""
                if ok
                else f"{len(splits)} 笔拆分额合计 {_fmt(ssum)} ≠ 录入金额 {_fmt(amount)}",
                writable=False,
            )
        )

    if document is not None:
        # 2) 文件总额 vs 录入金额(OCR 可能不准 → 不符标 warn 非 mismatch)。
        dt = _num(document.total)
        if dt is not None and amount is not None:
            ok = _close(dt, amount)
            items.append(
                ReconItem(
                    field="amount",
                    label="金额(对文件总额)",
                    system_value=_fmt(amount),
                    ai_value=_fmt(dt),
                    verdict=VERDICT_OK if ok else VERDICT_WARN,
                    confidence=0.9 if ok else 0.5,
                    reason=""
                    if ok
                    else f"文件总额 {_fmt(dt)} 与录入金额 {_fmt(amount)} 不符, 请核对",
                    writable=False,
                )
            )
        # 3) 收款单位 vs 文件供应商(rapidfuzz)。
        vendor = str(getattr(document, "vendor", "") or "").strip()
        if vendor:
            sys_payee = str(system.get("payee") or "").strip()
            sim = _similar(sys_payee, vendor)
            if not sys_payee:
                verdict, conf = VERDICT_MISSING, 0.5
            elif sim >= fuzzy_threshold:
                verdict, conf = VERDICT_OK, sim
            else:
                verdict, conf = VERDICT_WARN, sim
            items.append(
                ReconItem(
                    field="payee",
                    label="收款单位",
                    system_value=sys_payee,
                    ai_value=vendor,
                    verdict=verdict,
                    confidence=round(conf, 2),
                    reason=""
                    if verdict == VERDICT_OK
                    else f"文件供应商与系统收款单位相似度 {sim:.0%}",
                    writable=True,
                )
            )
        # 4) 项目 evidence: 系统项目名/地址是否出现在文件文字里(归属佐证)。
        proj = str(system.get("project_name") or system.get("project_addr") or "").strip()
        raw = str(getattr(document, "raw_text", "") or "")
        if proj and raw:
            cover = max(
                _tokens_present(system.get("project_name") or "", raw),
                _tokens_present(system.get("project_addr") or "", raw),
            )
            ok = cover >= 0.5
            items.append(
                ReconItem(
                    field="project",
                    label="项目(文件佐证)",
                    system_value=proj,
                    ai_value=f"文件中关键词覆盖 {cover:.0%}",
                    verdict=VERDICT_OK if ok else VERDICT_WARN,
                    confidence=round(0.5 + 0.5 * cover, 2) if ok else 0.4,
                    reason="" if ok else "文件文字里没找到项目名/地址关键词, 请核对归属",
                    writable=False,
                )
            )

    # 5) 造价指标(单方): 仅计算数值; "是否合理"需基准/强脑 → 延后。
    area = _num(system.get("area"))
    if amount is not None and area:
        from costflow.cost_logic import compute_area_metric

        m = compute_area_metric(amount, area)
        if m.value is not None:
            items.append(
                ReconItem(
                    field="area_metric",
                    label="造价指标(单方)",
                    system_value=f"{m.value:,.2f} / {system.get('area_type') or '面积'}",
                    ai_value="",
                    verdict=VERDICT_OK,
                    confidence=1.0,
                    reason="仅计算数值; 是否合理需基准对比(后续强脑)",
                    writable=False,
                )
            )
    return items


def reconcile_status(items: List[ReconItem]) -> str:
    """整体状态(ok/warn/mismatch), 复用 ``schema.recon_status``。"""
    return recon_status(items)
