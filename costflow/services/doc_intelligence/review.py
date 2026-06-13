"""文档智能 —— 单行复核组装(大改造III F-M4): OCR/抽取 + 对账 + 语义映射 → 一行的复核包。

req1: 右键"本地核对所选行" → 读附件(OCR)+ 本行字段 → 输出固定 **6 段**:
  ① 项目 + 收款单位识别对否; ② 属什么 Cost Code(文件明细推断); ③ 文件金额 / 各拆分对否;
  ④ 造价指标(单方); ⑤ 管理建议(成本/合同/现场/项目管理 —— 需强脑, 本地仅给数据核对提示);
  ⑥ 左=系统识别值 / 中=AI分析值 / 右=勾选(由弹窗据 items 渲染, 勾选写回)。

本模块纯逻辑(吃 system dict + ExtractedDocument + SemanticMapper), 产 ``RecordReview`` 供弹窗
渲染 + 勾选写回; 与 Qt/DB 无关, 便于单测。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

from .reconcile import reconcile
from .schema import (
    VERDICT_MISMATCH,
    VERDICT_MISSING,
    VERDICT_OK,
    VERDICT_WARN,
    ReconItem,
    recon_status,
)
from .semantic_map import MappingResult


@dataclass
class RecordReview:
    record_id: int = -1
    items: List[ReconItem] = field(default_factory=list)  # 逐字段对账(含 Cost Code 提议)
    mapping: Optional[MappingResult] = None  # 明细→Code 提议拆分
    status: str = VERDICT_OK
    sections: dict = field(
        default_factory=dict
    )  # 6 段文字(identity/cost_code/amount/metric/advice)


def _cost_code_items(system: dict, mapping: MappingResult) -> List[ReconItem]:
    """据文件明细的提议拆分(by_code)给一个"识别 Cost Code(主)"复核项(主码=金额最大那个)。"""
    if not mapping or not mapping.by_code:
        return []
    sys_code = str(system.get("cost_code") or "").strip()
    dom_code, dom_amt = max(mapping.by_code.items(), key=lambda kv: kv[1])
    dom_desc = next(
        (ln.desc_zh for ln in (mapping.lines or []) if ln.code == dom_code and ln.desc_zh), ""
    )
    combined = f"{dom_code} {dom_desc}".strip()
    sys_bare = sys_code.split()[0] if sys_code else ""
    if not sys_code:
        verdict = VERDICT_MISSING
    elif sys_bare == dom_code:
        verdict = VERDICT_OK
    else:
        verdict = VERDICT_MISMATCH
    return [
        ReconItem(
            field="sw_cost_code",
            label="识别 Cost Code(主)",
            system_value=sys_code,
            ai_value=combined,
            verdict=verdict,
            confidence=0.7,
            reason=""
            if verdict == VERDICT_OK
            else f"文件明细推断主码 {dom_code}（${dom_amt:,.2f}）",
            writable=True,
            checked=verdict in (VERDICT_MISMATCH, VERDICT_MISSING),
        )
    ]


def _sections(
    system: dict, document, items: List[ReconItem], mapping: Optional[MappingResult]
) -> dict:
    def find(f):
        return next((it for it in items if it.field == f), None)

    s: dict = {}
    proj, pay = find("project"), find("payee")
    s["identity"] = (
        "；".join(
            x
            for x in [
                f"项目: {proj.system_value}（{'文件有佐证' if proj.verdict == VERDICT_OK else '文件未佐证, 请核对归属'}）"
                if proj
                else "",
                f"收款单位: 系统[{pay.system_value or '空'}] / 文件[{pay.ai_value}]（{'一致' if pay.verdict == VERDICT_OK else '存疑, 请核对'}）"
                if pay
                else "",
            ]
            if x
        )
        or "（无项目/收款单位可比对）"
    )
    if mapping and mapping.by_code:
        parts = [
            f"{c}=${a:,.2f}" for c, a in sorted(mapping.by_code.items(), key=lambda kv: -kv[1])
        ]
        if mapping.unmatched_amount:
            parts.append(f"未识别=${mapping.unmatched_amount:,.2f}（需人工）")
        s["cost_code"] = "文件明细推断涉及: " + ", ".join(parts)
    else:
        s["cost_code"] = "（无文件明细可推断 Cost Code; 一口价无明细则需人工填）"
    amt, ss = find("amount"), find("split_sum")
    s["amount"] = (
        "；".join(
            x
            for x in [
                f"文件总额/录入金额: {amt.ai_value} / {amt.system_value}（{'一致' if amt.verdict == VERDICT_OK else '不符'}）"
                if amt
                else "",
                f"各拆分额合计/录入: {ss.ai_value} / {ss.system_value}（{'平' if ss.verdict == VERDICT_OK else '不平!'}）"
                if ss
                else "",
            ]
            if x
        )
        or "（无金额可核对）"
    )
    m = find("area_metric")
    s["metric"] = (
        f"造价指标(单方): {m.system_value}（合理性需基准对比, 后续强脑）"
        if m
        else "（无面积, 无法算单方指标）"
    )
    flags = [
        it.reason for it in items if it.verdict in (VERDICT_MISMATCH, VERDICT_WARN) and it.reason
    ]
    s["advice"] = ("数据核对提示: " + "; ".join(flags)) if flags else "数据核对未见明显异常。"
    s["advice"] += "\n（成本/合同/现场/项目管理等专业建议需云端强脑或更强本地模型, 暂未启用。）"
    return s


def build_record_review(record_id, system: dict, document=None, mapper=None) -> RecordReview:
    """组装一行的复核包。``document`` 缺(无附件)→ 只做系统内部数学体检; ``mapper`` 缺→ 无语义拆分。"""
    items = reconcile(system, document)
    mapping = None
    if document is not None and mapper is not None:
        try:
            mapping = mapper.map_document(document)
        except Exception:  # noqa: BLE001 — 语义映射失败不阻断对账
            mapping = None
    if mapping is not None:
        items = items + _cost_code_items(system, mapping)
    return RecordReview(
        record_id=int(record_id) if record_id is not None else -1,
        items=items,
        mapping=mapping,
        status=recon_status(items),
        sections=_sections(system, document, items, mapping),
    )
