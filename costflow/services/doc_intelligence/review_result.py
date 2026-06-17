"""核对结果重做(owner 2026-06-15 详规) —— 数据层(纯逻辑, 可单测, 与 Qt 无关)。

弹窗结构:
  一、文件分析结果(每个附件文件一块): (1)项目 (2)收款单位 (3)文件类型 (4)文件金额
       (5)成本科目及拆分金额(按额排序) (6)AI管理建议 (7)识别小票数量+每张金额+一致性校验
  二、与流程信息比对: 逐项 文件 vs 流程 一致性
  三、9 列表格(方案A·按 文件×CostCode): 文件名称 | 文件费用项 | AI码 | AI拆分额 | AI文件总额
       | 流程码 | 流程金额 | 流程文件总额 | 采纳?
  四、应用(按勾选写回 —— 在控制层做)

★分工(owner 2026-06-16 锁定):
  - AI 只"读字 + 判工种"; **成本科目码与释义一律取自软件的「科目释义」字典(CostCodeIndex)**,
    本模块显示用 ``_dict_label`` 现查字典, 查不到就明确标注, 绝不用代码编的名字。
  - 金额求和由代码做。
  - (6) 管理建议由 ``advice_provider`` 注入(控制层接网关 /ai/chat 真生成; 未登录→空, 不崩)。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, List, Optional


def _num(x) -> Optional[float]:
    if x is None or x == "":
        return None
    try:
        return float(str(x).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


def _same(a, b) -> bool:
    """两个文本是否"算一致"(去空格、忽略大小写、子串互含)。"""
    sa = " ".join(str(a or "").split()).casefold()
    sb = " ".join(str(b or "").split()).casefold()
    if not sa or not sb:
        return False
    return sa == sb or sa in sb or sb in sa


def _dict_label(index, code, fallback_desc: str = "") -> str:
    """显示用标签 "code 英文名" —— 名字铁保证取自科目释义字典(``index.get(code)``)。

    owner 2026-06-16: AI 成本科目必须来源于软件的科目释义, **显示用英文 Description 列**
    (如 ``12-30-0030 Cabinet Subcontractors``, 不是中文)。所以这里**现查字典**:
      - 字典有此码 → ``code + 英文 description``(英文缺才退中文 desc_zh);
      - 字典无此码 → ``code（字典无此码）`` 明确标注(绝不冒充);
      - 没传字典又有上游名字 → 退回 ``fallback_desc``;
      - 都没有 → 只显码, 不编名字。
    """
    code = str(code or "").strip()
    if not code:
        return ""
    ent = index.get(code) if index is not None else None
    if ent is not None:
        desc = (getattr(ent, "description", "") or getattr(ent, "desc_zh", "") or "").strip()
        return f"{code} {desc}".strip()
    if index is not None:
        return f"{code}（字典无此码）"
    if fallback_desc:
        return f"{code} {fallback_desc}".strip()
    return code


@dataclass
class FileAnalysis:
    """一. 单个附件文件的 AI 分析结果。"""

    file_name: str = ""
    project: str = ""  # (1)
    payee: str = ""  # (2)
    doc_type: str = ""  # (3)
    total: Optional[float] = None  # (4)
    cost_splits: List[tuple] = field(
        default_factory=list
    )  # (5) [(code_with_desc, amount)] 按额降序
    advice: str = ""  # (6) 网关 /ai/chat 真生成(注入); 空=未登录或未接
    receipt_count: Optional[int] = None  # (7)
    receipt_amounts: List[float] = field(default_factory=list)  # (7)
    read_source: str = (
        ""  # 本次读取方式(云端 AI/本地+原因) —— 给用户看的铁证, owner 屡问"走没走云端"
    )
    # (8) AI 原样读到的明细行(透视, owner 2026-06-18 要"看清它到底读出了啥"):
    #     [(描述, 金额, 配到的码+释义 or "", 来源: "AI 对释义"/"本地匹配"/"未识别"/"非材料")]
    raw_lines: List[tuple] = field(default_factory=list)

    @property
    def receipts_sum(self) -> float:
        """(7) 各张小票金额合计(校验识别可信度用)。"""
        return round(sum(self.receipt_amounts or []), 2)

    @property
    def receipts_consistent(self) -> Optional[bool]:
        """(7) 各张小票合计是否≈文件金额。None=无小票/无总额, 无法判断。

        不一致(差额超 1% 或 5 分)→ 识别大概率有误, 上层标黄提示人工复核。
        """
        if not self.receipt_amounts or self.total is None:
            return None
        return abs(self.receipts_sum - self.total) <= max(0.05, 0.01 * abs(self.total))


@dataclass
class CompareRow:
    """三. 表格一行(按 文件 × Cost Code)。第 9 列 adopt 在弹窗里是勾选框。"""

    file_name: str = ""  # 列1
    expense_names: str = ""  # 列2 该码下的文件费用项
    ai_code: str = ""  # 列3 AI 成本科目(码 + 字典释义)
    ai_amount: Optional[float] = None  # 列4
    ai_total: Optional[float] = None  # 列5 AI 文件总额
    flow_code: str = ""  # 列6 流程(原软件)拆分码
    flow_amount: Optional[float] = None  # 列7 流程识别金额
    flow_total: Optional[float] = None  # 列8 流程文件总额
    adopt: bool = False  # 列9 默认是否勾(AI≠流程 / 流程缺 → 勾)


@dataclass
class ConsistencyRow:
    """二. 一致性比对一项。"""

    field_name: str = ""
    file_value: str = ""
    flow_value: str = ""
    ok: bool = True


@dataclass
class ReviewResult:
    record_id: int = -1
    files: List[FileAnalysis] = field(default_factory=list)  # 一
    consistency: List[ConsistencyRow] = field(default_factory=list)  # 二
    table: List[CompareRow] = field(default_factory=list)  # 三


# 拆分依据(split line 的 basis) → 给人看的"来源"标签(透视用)。
_SOURCE_LABEL = {
    "ai_dict": "AI 对释义",
    "misc": "非材料",
    "unmatched": "未识别",
}


def _source_label(basis: str) -> str:
    b = str(basis or "").strip()
    if b in _SOURCE_LABEL:
        return _SOURCE_LABEL[b]
    return "本地匹配" if b else ""


def _raw_lines(ts, doc, index) -> List[tuple]:
    """(8) AI 原样读到的明细行透视: [(描述, 金额, 码+释义 or "", 来源)]。

    优先用拆分结果的逐行 ``lines``(含最终码 + basis); 缺则退回文档 ``line_items``(只有描述/金额)。
    """
    out: List[tuple] = []
    lines = getattr(ts, "lines", None) if ts is not None else None
    if lines:
        for desc, amt, basis, code in lines:
            label = _dict_label(index, code) if code else ""
            out.append((str(desc), amt, label, _source_label(basis)))
        return out
    for it in getattr(doc, "line_items", None) or []:
        code = str(getattr(it, "cost_code", "") or "").strip()
        label = _dict_label(index, code) if code else ""
        src = _source_label(getattr(it, "code_source", "")) if code else ""
        out.append((str(getattr(it, "description", "") or ""), getattr(it, "amount", None), label, src))
    return out


def _file_splits(doc, mapper, index):
    """一个文件 → (cost_splits[(dict_label, amt)], names_by_code{code: [费用名]}, by_code{code: (label, amt)}, raw_lines)。

    码经 AI 对释义/本地匹配得出, 但**显示释义一律现查科目释义字典**(``index``), 与字典对齐。
    """
    mapping = None
    if doc is not None and mapper is not None:
        try:
            mapping = mapper.map_document(doc)
        except Exception:  # noqa: BLE001 — 映射失败不阻断
            mapping = None
    # 优先叶子码拆分(owner: 细码); 缺则退大类拆分(也兼容旧的假 mapper 单测)。
    ts = getattr(mapping, "leaf_split", None) or getattr(mapping, "trade_split", None)
    splits, names_by_code, by_code = [], {}, {}
    if ts is not None and getattr(ts, "by_code", None):
        alloc = ts.allocated_by_code()
        code_desc = getattr(ts, "code_desc", {}) or {}
        for code, amt in sorted(alloc.items(), key=lambda kv: -(kv[1] or 0)):
            label = _dict_label(index, code, code_desc.get(code, ""))
            splits.append((label, amt))
            by_code[code] = (label, amt)
        for desc, amt, _basis, code in getattr(ts, "lines", []) or []:
            if code:
                names_by_code.setdefault(code, []).append(str(desc))
    return splits, names_by_code, by_code, _raw_lines(ts, doc, index)


def advice_prompt(fa: FileAnalysis) -> str:
    """(6) 给网关 chat 的提示词(纯函数)。喂"代码已算好的事实", 让模型只组织语言、不算数。"""
    lines = [
        f"项目名称：{fa.project or '未知'}",
        f"收款单位：{fa.payee or '未知'}",
        f"文件类型：{fa.doc_type or '未知'}",
        f"文件金额：{fa.total if fa.total is not None else '未知'}",
        "成本科目拆分（码与释义来自本软件科目释义字典）：",
    ]
    if fa.cost_splits:
        for label, amt in fa.cost_splits:
            lines.append(f"  - {label}：{amt}")
    else:
        lines.append("  （未识别出成本科目，需人工填写）")
    if fa.receipts_consistent is False:
        lines.append(
            f"提示：识别到 {fa.receipt_count} 张小票合计 {fa.receipts_sum}，与文件金额 {fa.total} 不一致。"
        )
    facts = "\n".join(lines)
    return (
        "你是资深建筑造价管理助手。基于以下文件分析事实，用 2-4 句简洁、专业的中文给出管理建议"
        "（例如：该成本是否应在合同台账登记、是否属某分包归属、金额或拆分是否异常需复核）。"
        "只给可执行的提醒，不要复述事实、不要编造数字。\n\n" + facts
    )


def build_review_result(
    record_id,
    *,
    files,
    flow=None,
    mapper=None,
    index=None,
    advice_provider: Optional[Callable[[FileAnalysis], str]] = None,
) -> ReviewResult:
    """组装核对结果。

    ``files``: ``[(file_name, ExtractedDocument)]`` —— 该流程的各附件文件 + AI 读出的文档。
    ``flow``: ``{"payee","project","total":float|None,"splits":[(code,amount)]}`` —— 流程侧(原软件识别)。
    ``index``: CostCodeIndex(科目释义字典) —— 成本科目码的释义现查它(owner: 码必须来自科目释义)。
    ``advice_provider``: ``(FileAnalysis)->str`` —— (6) 管理建议生成器(控制层接网关; 缺=不生成)。
    """
    flow = flow or {}
    flow_splits = {str(c): _num(a) for c, a in (flow.get("splits") or [])}
    flow_total = _num(flow.get("total"))

    analyses: List[FileAnalysis] = []
    table: List[CompareRow] = []
    for fname, doc in files or []:
        splits, names_by_code, by_code, raw_lines = _file_splits(doc, mapper, index)
        ai_total = _num(getattr(doc, "total", None))
        fa = FileAnalysis(
            file_name=fname,
            project=str(getattr(doc, "project", "") or ""),
            payee=str(getattr(doc, "vendor", "") or ""),
            doc_type=str(getattr(doc, "doc_type", "") or ""),
            total=ai_total,
            cost_splits=splits,
            receipt_count=getattr(doc, "receipt_count", None),
            receipt_amounts=list(getattr(doc, "receipts", []) or []),
            advice="",
            read_source=str(getattr(doc, "read_source", "") or ""),
            raw_lines=raw_lines,
        )
        if advice_provider is not None:
            try:
                fa.advice = str(advice_provider(fa) or "")
            except Exception:  # noqa: BLE001 — 建议生成失败(断网/未登录)不阻断核对
                fa.advice = ""
        analyses.append(fa)
        ai_codes = set(by_code.keys())
        for code, (label, amt) in by_code.items():
            names = "、".join(dict.fromkeys(names_by_code.get(code, []))) or label
            famt = flow_splits.get(code)
            adopt = famt is None or abs((famt or 0.0) - (amt or 0.0)) > 0.05
            table.append(
                CompareRow(
                    file_name=fname,
                    expense_names=names[:80],
                    ai_code=label,
                    ai_amount=amt,
                    ai_total=ai_total,
                    flow_code=code if code in flow_splits else "",
                    flow_amount=famt,
                    flow_total=flow_total,
                    adopt=adopt,
                )
            )
        # 流程有、AI 没有的码 → 也列(AI 侧空, 提示流程可能多算了)
        for fcode, famt in flow_splits.items():
            if fcode not in ai_codes:
                table.append(
                    CompareRow(
                        file_name=fname,
                        expense_names="（AI 未识别此码）",
                        ai_code="",
                        ai_amount=None,
                        ai_total=ai_total,
                        flow_code=_dict_label(index, fcode) if index is not None else fcode,
                        flow_amount=famt,
                        flow_total=flow_total,
                        adopt=False,
                    )
                )

    consistency: List[ConsistencyRow] = []
    if analyses:
        f0 = analyses[0]
        consistency.append(
            ConsistencyRow(
                "收款单位",
                f0.payee,
                str(flow.get("payee") or ""),
                _same(f0.payee, flow.get("payee")),
            )
        )
        consistency.append(
            ConsistencyRow(
                "项目",
                f0.project,
                str(flow.get("project") or ""),
                _same(f0.project, flow.get("project")),
            )
        )
        files_total = round(sum((fa.total or 0.0) for fa in analyses), 2)
        consistency.append(
            ConsistencyRow(
                "文件总金额",
                f"{files_total:,.2f}",
                f"{flow_total:,.2f}" if flow_total is not None else "（流程无）",
                flow_total is not None and abs(files_total - flow_total) <= 0.05,
            )
        )
    return ReviewResult(
        record_id=int(record_id), files=analyses, consistency=consistency, table=table
    )
