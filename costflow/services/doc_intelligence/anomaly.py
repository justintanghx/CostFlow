"""规则异常检测(大改造III F-M5, 纯代码零模型): 扫描成本行标可疑项, 只提示交人看, 不自动改。

owner 拓展("把本机能做到的压榨到极致"): 用纯规则给一份"体检清单"——重复付款 / 凑整大额 /
拆分不平 / 缺附件大额 / 超预算。**只提示、不自动改**(财务铁律: 准确优先, 人来定夺)。
纯函数(吃 record dict 列表 + 可选预算/已发生映射), 不依赖 Qt/DB, 便于只读真实库单测。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

# 凑整大额阈值 / 缺附件大额阈值。
_ROUND_MIN = 5000.0
_MISSING_ATT_MIN = 1000.0
_TOL = 0.05


def _num(x) -> Optional[float]:
    if x is None or x == "":
        return None
    try:
        return float(str(x).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


@dataclass
class Finding:
    # kind ∈ duplicate_payment / round_amount / split_imbalance / missing_attachment / over_budget
    kind: str
    severity: str  # high / medium / low
    message: str = ""
    record_ids: List[int] = field(default_factory=list)
    code: str = ""


def scan_anomalies(
    records: List[dict],
    *,
    budget_by_code: Optional[Dict[str, float]] = None,
    occurred_by_code: Optional[Dict[str, float]] = None,
) -> List[Finding]:
    """扫描成本行返回异常清单(只读, 不改数据)。

    ``records`` 每项可含: record_id, payee, amount, split_amounts(list), attachment_count。
    ``budget_by_code`` / ``occurred_by_code``: 各 Cost Code 的预算 / 已发生(给则查超预算)。
    """
    findings: List[Finding] = []
    recs = list(records or [])

    # 1) 重复付款: 同 收款单位 + 同 金额 出现在 ≥2 个不同 record。
    seen: Dict[tuple, List[int]] = {}
    for r in recs:
        payee = str(r.get("payee") or "").strip().lower()
        amt = _num(r.get("amount"))
        rid = int(r.get("record_id", -1))
        if payee and amt and rid >= 0:
            seen.setdefault((payee, round(amt, 2)), []).append(rid)
    for (payee, amt), ids in seen.items():
        uniq = list(dict.fromkeys(ids))
        if len(uniq) >= 2:
            findings.append(
                Finding(
                    "duplicate_payment",
                    "high",
                    f"疑似重复付款: 「{payee}」× {amt:,.2f} 共 {len(uniq)} 笔",
                    uniq,
                )
            )

    # 2) 凑整大额: 金额是整千且 ≥ 阈值(留意是否估算/凑整)。
    for r in recs:
        amt = _num(r.get("amount"))
        rid = int(r.get("record_id", -1))
        if amt and amt >= _ROUND_MIN and abs(amt - round(amt / 1000.0) * 1000.0) < _TOL:
            findings.append(
                Finding("round_amount", "low", f"整千金额 {amt:,.0f}(留意是否估算/凑整)", [rid])
            )

    # 3) 拆分不平: 金额 ≠ Σ拆分额。
    for r in recs:
        amt = _num(r.get("amount"))
        rid = int(r.get("record_id", -1))
        splits = [s for s in (_num(x) for x in (r.get("split_amounts") or [])) if s is not None]
        if amt and splits and abs(round(sum(splits), 2) - amt) > _TOL:
            findings.append(
                Finding(
                    "split_imbalance",
                    "high",
                    f"拆分额合计 {sum(splits):,.2f} ≠ 金额 {amt:,.2f}",
                    [rid],
                )
            )

    # 4) 缺附件大额: 明确无附件(attachment_count==0)且金额大。
    for r in recs:
        amt = _num(r.get("amount"))
        rid = int(r.get("record_id", -1))
        cnt = r.get("attachment_count")
        if amt and amt >= _MISSING_ATT_MIN and cnt is not None and str(cnt).strip() in ("0", "0.0"):
            findings.append(
                Finding("missing_attachment", "medium", f"大额 {amt:,.2f} 无附件", [rid])
            )

    # 5) 超预算: 某 Cost Code 已发生 > 预算。
    if budget_by_code and occurred_by_code:
        for code, occ in occurred_by_code.items():
            bud = _num(budget_by_code.get(code))
            occ = _num(occ)
            if bud and occ and occ > bud + _TOL:
                findings.append(
                    Finding(
                        "over_budget",
                        "high",
                        f"{code} 已发生 {occ:,.2f} 超预算 {bud:,.2f}（超 {occ - bud:,.2f}）",
                        [],
                        code,
                    )
                )
    return findings


_SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def sort_findings(findings: List[Finding]) -> List[Finding]:
    """按严重度排序(high→low), 同级保持稳定。"""
    return sorted(findings or [], key=lambda f: _SEVERITY_ORDER.get(f.severity, 9))
