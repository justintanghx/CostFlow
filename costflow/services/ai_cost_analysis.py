"""云端 AI 造价分析 —— 后端纯逻辑(owner 大改造III, 2026-06-24)。

owner 铁律(钉死, 见 MEMORY「feedback-never-trade-correctness-for-speed」/「所见即所算」):

  * AI 只做**逻辑分析/计算/统计**(分类、小计、求和、税费/运费分摊)——这是模型的强项。
  * 但它配的成本科目**必须落在「科目释义字典」范围内**: 字典外的码一律不回填、置空交人工
    (前端标黄)。模型编不出假码——代码逐码 ``index.get(code)`` 核验, 不在就丢。
  * 金额由 **AI 自洽**(它报的 total = ∑各笔拆分; 它做税费分摊)。代码**不改 AI 的金额**,
    只校验"码合不合法"。**不锚流程额、不补余额行**——该附件可能只是该流程的一笔款,
    强行配平会造出假数(与小票一键拆分 ``apply_receipt_split`` 的"锚流程额"口径**不同**,
    那是零售小票场景, 这里是发票/合同/报价的造价分析场景)。

两段式(owner 流水线图):
  段一 = 把附件(图/文)交 AI **逐笔列费用**(desc/division/category/location/含税金额 + total)。
  段二 = 把段一的费用归集匹配到**候选成本科目**(按章节窄化的字典子集)+ 给合理性建议。

本模块**纯逻辑**: 吃 ``index`` + 文件路径/文本 + 注入的 ``vision_fn``/``chat_fn``, 不碰 Qt/DB-session,
可单测(假 fn 不连网关)。任何异常/空 → 返回带 ``error`` 的 dict, **绝不抛**(上层优雅降级)。

复用现有件:
  * ``cost_code.CostCodeIndex`` —— ``.ordered`` 列表 + ``.get(code)`` 核验闸(``narrow_candidates``
    构造同型子 index)。
  * ``doc_intelligence.dispatch.classify_source`` / ``extract.read_digital_text``/``read_structured``/
    ``_extract_json_object`` —— 读附件 + 抠 JSON。
  * ``doc_intelligence.ai_cost_match.build_dict_block``/``_entry_line``/``_clean`` —— 候选块文本。
  * ``pdf_render.rasterize_pdf`` —— 扫描 PDF → 图片。
  * ``split_engine.SplitEngine.rebuild_record_structure``/``_restamp_recognized_after_restructure`` ——
    把用户确认后的 ``(code, amount, location)`` 落成拆分行。
"""

from __future__ import annotations

from dataclasses import dataclass

from .doc_intelligence.ai_cost_match import _clean, build_dict_block
from .doc_intelligence.dispatch import SourceKind, classify_source
from .doc_intelligence.extract import (
    _extract_json_object,
    read_digital_text,
    read_structured,
)

# ---------------------------------------------------------------------------
# 段一数据结构
# ---------------------------------------------------------------------------


@dataclass
class CostItem:
    """段一里 AI 读出的一笔费用(逐笔)。"""

    desc: str = ""
    division: str = ""  # MasterFormat 2020 一级章节号(两位, 如 "03"/"06"/"26")
    category: str = ""  # 费用类别(简短中文)
    location: str = ""  # 使用部位: 室内 / 室外红线场内 / 室外红线场外
    amount_incl_tax: float | None = None  # 该笔含税金额(税费/运费已分摊)


def _to_num(x) -> float | None:
    """容忍 "$1,234.50" / "1234" / None / "" → float 或 None。"""
    if x is None or x == "":
        return None
    try:
        return float(str(x).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


def _division_of(code: str) -> str:
    """从 Cost Code 取一级章节号(前两位): "03-30-0010" → "03"; "6-11-0010" → "06"。

    宽容地补零到两位, 与段一 division(两位数字)对齐。无法取出 → 原始前导段。
    """
    s = str(code or "").strip()
    if not s:
        return ""
    head = s.split("-", 1)[0].strip()
    if head.isdigit():
        return head.zfill(2)
    return head


# ---------------------------------------------------------------------------
# 1) 读附件 → 统一 payload
# ---------------------------------------------------------------------------


def _rows_to_text(rows) -> str:
    """结构化文件(xlsx/csv)的行(list[list]) → 制表符分隔的纯文本块。"""
    out: list[str] = []
    for row in rows or []:
        cells = ["" if c is None else str(c) for c in (row or [])]
        if any(c.strip() for c in cells):
            out.append("\t".join(cells))
    return "\n".join(out)


def read_attachment_payload(path: str) -> dict:
    """按 ``classify_source`` 把附件读成统一 payload(供 ``analyze_one`` 串两段)。

    返回之一:
      * ``{"kind": "image", "images": [path, ...]}`` —— 图片 / 无文字层(扫描) PDF。
      * ``{"kind": "text",  "text": "..."}``          —— 数字 PDF / Word / txt / 结构化文件。
      * ``{"kind": "empty"}``                          —— 读不出内容(上层提示无法分析)。

    纯读取, 不连 AI; 缺库/读失败一律降级(图片化失败 → empty)。
    """
    p = str(path or "")
    if not p:
        return {"kind": "empty"}
    kind = classify_source(p)

    if kind == SourceKind.IMAGE:
        return {"kind": "image", "images": [p]}

    if kind == SourceKind.STRUCTURED:
        try:
            rows = read_structured(p)
        except Exception:  # noqa: BLE001 — 缺 openpyxl / 读失败 → 降级
            rows = []
        text = _rows_to_text(rows)
        return {"kind": "text", "text": text} if text.strip() else {"kind": "empty"}

    if kind == SourceKind.DIGITAL_DOC:
        text = read_digital_text(p)
        if text.strip():
            return {"kind": "text", "text": text}
        # 无文字层(扫描 PDF) → 栅格化成图片走视觉; 非 PDF(空 docx/txt) → empty。
        if p.lower().endswith(".pdf"):
            from .pdf_render import rasterize_pdf

            images = rasterize_pdf(p)
            return {"kind": "image", "images": images} if images else {"kind": "empty"}
        return {"kind": "empty"}

    # UNKNOWN 扩展名: 先当图片试(扫描件常无扩展名), 交上层视觉步处理。
    return {"kind": "image", "images": [p]}


# ---------------------------------------------------------------------------
# 2) 段一 prompt(system + user 同口径; 文本版拼末尾, 视觉版把文件当图)
# ---------------------------------------------------------------------------

_STAGE1_SYSTEM = (
    "你是美国加州房地产开发的资深成本造价专家，专精加州独栋住宅(single-family detached)项目。"
    "你可以对文件做分类、小计、求和、税费/运费分摊等逻辑分析与计算。只输出 JSON，不要任何解释。"
)

_STAGE1_USER_CORE = (
    "分析这份采购/发票/合同/报价文件，按加州独栋住宅造价惯例逐笔列出费用。每一笔给: "
    "desc(费用项原文描述) / division(所属MasterFormat 2020一级章节号,两位数字如03混凝土/06木作/"
    "09装饰/22水暖/26电气) / category(费用类别,简短中文) / location(使用部位,只能从"
    "【室内/室外红线场内/室外红线场外】三选一) / amount_incl_tax(该笔含税金额,把文件中的税金、"
    "消费税、运费按比例分摊计入各笔)。只输出JSON: "
    '{"total":文件含税合计,"items":[{"desc","division","category","location","amount_incl_tax"}],'
    '"note":"读不清处"}'
)

# 视觉版(传给 GatewayClient.vision 的纯 prompt 字符串): 文件本身就是图, prompt 直接给要求。
STAGE1_VISION_PROMPT = _STAGE1_SYSTEM + "\n\n" + _STAGE1_USER_CORE


def build_stage1_prompt_text(extracted_text: str = "") -> list[dict]:
    """段一·文本版 messages(把抽出的文字拼在要求末尾)。与 ``STAGE1_VISION_PROMPT`` 同口径。"""
    user = _STAGE1_USER_CORE
    body = str(extracted_text or "").strip()
    if body:
        user = f"{user}\n\n文件内容:\n{body}"
    return [
        {"role": "system", "content": _STAGE1_SYSTEM},
        {"role": "user", "content": user},
    ]


def parse_stage1(reply: str) -> tuple[list[CostItem], float | None]:
    """解析段一回复 → ``(items, total)``。坏 JSON / 非对象 → ``([], None)``。

    宽松抠第一个平衡 ``{...}``(容 ```json 围栏 + 前后废话, 复用 ``_extract_json_object``)。
    每笔金额走 ``_to_num`` 容错; ``total`` 同。
    """
    obj = _extract_json_object(reply or "")
    if not isinstance(obj, dict):
        return ([], None)
    items: list[CostItem] = []
    for it in obj.get("items") or []:
        if not isinstance(it, dict):
            continue
        items.append(
            CostItem(
                desc=_clean(it.get("desc") or it.get("description")),
                division=_division_norm(it.get("division")),
                category=_clean(it.get("category")),
                location=_clean(it.get("location")),
                amount_incl_tax=_to_num(it.get("amount_incl_tax") or it.get("amount")),
            )
        )
    return (items, _to_num(obj.get("total")))


def _division_norm(x) -> str:
    """division 归一: 取数字部分补零两位("3"→"03"); 非数字原样清洗("03 混凝土"→"03")。"""
    s = _clean(x)
    if not s:
        return ""
    head = s.split()[0].split("-")[0].strip()
    return head.zfill(2) if head.isdigit() else s


# ---------------------------------------------------------------------------
# 3) 章节窄化候选字典(命中 0 → 回退全量, 漏码兜底)
# ---------------------------------------------------------------------------


def narrow_candidates(index, divisions):
    """从 ``index.ordered`` 筛出 ``code`` 前两位章节 ∈ ``divisions`` 的码 → 同型子 ``CostCodeIndex``。

    ``divisions``: 段一各笔 division 的集合(两位章节号)。命中 0 个码 → **回退整本 index**
    (漏码兜底, 宁可候选多也不漏掉该配的码)。``index`` 为空/None → 原样返回。
    """
    ordered = list(getattr(index, "ordered", None) or [])
    if not ordered or index is None:
        return index
    wanted = {
        str(d).strip().zfill(2) if str(d).strip().isdigit() else str(d).strip()
        for d in (divisions or set())
        if str(d).strip()
    }
    if not wanted:
        return index
    picked = [e for e in ordered if _division_of(getattr(e, "code", "")) in wanted]
    if not picked:
        return index  # 一个都没命中 → 回退全量(别让附件配不上任何码)
    from ..cost_code import CostCodeIndex

    return CostCodeIndex(picked)


# ---------------------------------------------------------------------------
# 4) 段二 prompt + 解析(配码核验闸)
# ---------------------------------------------------------------------------

_STAGE2_SYSTEM = (
    "你是美国加州资深成本造价工程师。把已分类的费用归集匹配到给定的成本科目(Cost Code)，"
    "并评估价格与工程量合理性。你可以做小计、求和、统计等计算；但匹配的成本科目必须严格从"
    "给定候选里选，不得自创/改格式。只输出 JSON，不要解释。"
)


def _items_block(items: list[CostItem]) -> str:
    """段二里的编号明细块: 每行 ``i. desc | 章节 | 类别 | 部位 | 含税金额``。"""
    lines: list[str] = []
    for i, it in enumerate(items or []):
        amt = it.amount_incl_tax
        amt_s = f"{amt:.2f}" if isinstance(amt, (int, float)) else ""
        parts = [
            _clean(it.desc),
            f"章节{_clean(it.division)}" if it.division else "",
            _clean(it.category),
            _clean(it.location),
            f"含税金额{amt_s}" if amt_s else "",
        ]
        body = " | ".join(p for p in parts if p)
        lines.append(f"{i}. {body}")
    return "\n".join(lines)


def build_stage2_messages(candidate_index, items: list[CostItem]) -> list[dict]:
    """段二 messages: 系统设定 + 候选块(``build_dict_block``) + 编号明细 + 严格 JSON 约束。"""
    dict_block = build_dict_block(candidate_index)
    numbered = _items_block(items)
    user = (
        "下面是【候选成本科目字典】，每行格式 `Cost Code | 名称 | 中文名 | Scope | 释义`：\n"
        f"{dict_block}\n\n"
        "下面是这份文件里已分类的【费用明细】（每行前是编号，含所属章节/类别/部位/含税金额）：\n"
        f"{numbered}\n\n"
        "请把这些费用**归集匹配**到候选成本科目，并评估价格与工程量合理性。硬性要求：\n"
        "- 每笔只能从上面候选里**已有的 Cost Code** 选，原样照抄（如 03-30-0010），"
        "不要自创、不要改格式；\n"
        '- 没有合适的候选 → code 留空字符串 ""（交人工，别硬凑）；\n'
        "- 金额按所配的码**归集小计/求和**；各拆分金额之和必须等于这些费用的归集总额；\n"
        "- 在 advice 里给出价格与工程量的合理性建议（简短中文）；\n"
        '- 只输出 JSON: {"rows":[{"code":"03-30-0010","amount":1234.5,"location":"室内"}],'
        '"total":合计,"advice":"..."}，不要解释。'
    )
    return [
        {"role": "system", "content": _STAGE2_SYSTEM},
        {"role": "user", "content": user},
    ]


def parse_stage2(reply: str, candidate_index) -> dict:
    """解析段二回复 → ``{"rows":[{code,amount,location}], "total", "advice", "warnings"}``。

    ★配码核验闸(铁律): 每行 ``code`` 必须 ``candidate_index.get(code)`` 命中字典。不在 →
    **把 code 置空**(标待人工), **但保留该行金额**(不丢钱——金额是 AI 自洽的归集结果)。
    代码**不改 AI 金额**, 只把非法码挡掉。``warnings.out_of_dict`` 计字典外码个数。

    坏 JSON / 非对象 → 返回 rows=[] 但带 ``warnings.bad_json=True``(上层可提示)。
    """
    obj = _extract_json_object(reply or "")
    rows_out: list[dict] = []
    out_of_dict = 0
    # 抠不到 JSON 对象(``_extract_json_object`` 失败时返回空 {})→ 标 bad_json, 交上层提示。
    if not isinstance(obj, dict) or not obj:
        return {
            "rows": [],
            "total": None,
            "advice": "",
            "warnings": {"bad_json": True, "out_of_dict": 0},
        }
    for r in obj.get("rows") or []:
        if not isinstance(r, dict):
            continue
        raw_code = _clean(r.get("code"))
        amount = _to_num(r.get("amount"))
        location = _clean(r.get("location"))
        code = ""
        if raw_code:
            ent = candidate_index.get(raw_code) if candidate_index is not None else None
            if ent is not None and _clean(getattr(ent, "code", "")):
                code = _clean(ent.code)  # 命中 → 取回纯码(也容 "code 描述" 形)
            else:
                out_of_dict += 1  # 字典外码 → code 置空交人工, 金额保留
        rows_out.append({"code": code, "amount": amount, "location": location})
    return {
        "rows": rows_out,
        "total": _to_num(obj.get("total")),
        "advice": _clean(obj.get("advice")),
        "warnings": {"bad_json": False, "out_of_dict": out_of_dict},
    }


# ---------------------------------------------------------------------------
# 5) 串两段
# ---------------------------------------------------------------------------


def _run_stage1(payload: dict, vision_fn, chat_fn) -> tuple[list[CostItem], float | None]:
    """段一: image → ``vision_fn`` 逐张读(多张合并 items); text → ``chat_fn``。返回 (items, total)。"""
    kind = (payload or {}).get("kind")
    if kind == "image":
        if vision_fn is None:
            return ([], None)
        all_items: list[CostItem] = []
        totals: list[float] = []
        for img in payload.get("images") or []:
            data = _read_bytes(img)
            if data is None:
                continue
            reply = vision_fn(data, STAGE1_VISION_PROMPT)
            its, tot = parse_stage1(reply or "")
            all_items.extend(its)
            if tot is not None:
                totals.append(tot)
        # 多张图: total 累加(各页是同一文件的不同页, owner 口径"文件含税合计")。
        total = round(sum(totals), 2) if totals else None
        return (all_items, total)
    if kind == "text":
        if chat_fn is None:
            return ([], None)
        reply = chat_fn(build_stage1_prompt_text(payload.get("text") or ""))
        return parse_stage1(reply or "")
    return ([], None)


def _read_bytes(path: str) -> bytes | None:
    """读图片字节(给 vision_fn)。失败 → None(跳过该张)。"""
    try:
        with open(str(path), "rb") as f:
            return f.read()
    except Exception:  # noqa: BLE001
        return None


def analyze_one(payload: dict, index, vision_fn=None, chat_fn=None) -> dict:
    """串两段式造价分析 → ``{"items", "rows", "total", "advice", "warnings"}``(或带 ``error``)。

    ``payload``    : ``read_attachment_payload`` 的结果。
    ``index``      : 整本「科目释义」``CostCodeIndex``(段二配码的字典全集)。
    ``vision_fn``  : ``(image_bytes, prompt) -> reply_text``(注入, 接 ``GatewayClient.vision``)。
    ``chat_fn``    : ``(messages) -> reply_text``(注入, 接 ``GatewayClient.chat`` via make_gateway_chat_fn)。

    任何异常/空 → 返回带 ``error`` 的 dict, **不抛**(上层优雅降级)。
    """
    if not payload or payload.get("kind") == "empty":
        return _empty_result(error="附件无法读取或为空")
    try:
        items, stage1_total = _run_stage1(payload, vision_fn, chat_fn)
    except Exception as e:  # noqa: BLE001 — 段一异常(网关/解析) → 带 error 返回
        return _empty_result(error=f"段一分析失败: {e}")
    if not items:
        return _empty_result(total=stage1_total, error="未能从附件读出费用明细")
    try:
        divisions = {it.division for it in items if it.division}
        cand = narrow_candidates(index, divisions)
        if chat_fn is None:
            return {
                "items": items,
                "rows": [],
                "total": stage1_total,
                "advice": "",
                "warnings": {"bad_json": False, "out_of_dict": 0},
                "error": "未提供 chat_fn，无法归集配码",
            }
        reply2 = chat_fn(build_stage2_messages(cand, items))
        stage2 = parse_stage2(reply2 or "", cand)
    except Exception as e:  # noqa: BLE001 — 段二异常 → 仍带段一 items 返回(前端可只看明细)
        return {
            "items": items,
            "rows": [],
            "total": stage1_total,
            "advice": "",
            "warnings": {"bad_json": False, "out_of_dict": 0},
            "error": f"段二配码失败: {e}",
        }
    # 总额优先用段二归集合计(配码后的归集), 缺则退段一文件合计。
    total = stage2.get("total")
    if total is None:
        total = stage1_total
    return {
        "items": items,
        "rows": stage2.get("rows") or [],
        "total": total,
        "advice": stage2.get("advice") or "",
        "warnings": stage2.get("warnings") or {"bad_json": False, "out_of_dict": 0},
    }


def _empty_result(*, total: float | None = None, error: str = "") -> dict:
    out = {
        "items": [],
        "rows": [],
        "total": total,
        "advice": "",
        "warnings": {"bad_json": False, "out_of_dict": 0},
    }
    if error:
        out["error"] = error
    return out


# ---------------------------------------------------------------------------
# 6) 落地: 用户确认后的 (code, amount, location) → 拆分行
# ---------------------------------------------------------------------------


def apply_ai_cost_split(engine, record_id: int, rows: list[dict], record=None) -> dict:
    """把用户确认后的 AI 造价拆分 ``rows`` 落成该流程的拆分行(经 ``rebuild_record_structure``)。

    ``rows``: ``[{"code": "03-30-0010", "amount": 1234.5, "location": "室内"}, ...]``(用户在
    确认窗里审过的最终结果; 空码行已由用户处理/不传)。

    ★铁律: **不锚流程额、不补余额行**——该附件可能只是该流程的一笔款, 各码求和按 AI 自洽,
    引擎照单落账(与 ``apply_receipt_split`` 的"锚流程额+余额行"口径**不同**)。

    单项目(本流程叶子只涉 1 个项目 / 无叶子)→ 全归 record 的项目, 一键落账:
      * ≤1 码 → 无需拆分行(L0); 多码 → 流程行 + N 拆分科目行(L3)。
    跨多项目(本流程叶子涉 >1 项目)→ 返回 ``{"ok": False, "reason": ...}``(交人工手动拆),
    与 ``apply_receipt_split`` 同口径(用 ``_record_leaf_rows`` + ``_kid_key`` 判项目数)。

    返回 ``{"ok": True, "leaf_count": N}`` 或 ``{"ok": False, "reason": "..."}``。
    """
    rid = int(record_id)
    # 规整: 去空白、金额保 2 位、丢掉空码行(空码不落账)。
    pairs: list[tuple[str, float, str]] = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        code = str(r.get("code") or "").strip()
        if not code:
            continue
        amount = round(float(_to_num(r.get("amount")) or 0.0), 2)
        location = str(r.get("location") or "").strip()
        pairs.append((code, amount, location))
    if not pairs:
        return {"ok": False, "reason": "没有可落账的成本科目（全部为空码或金额）"}

    # 跨多项目判定(同 apply_receipt_split): 现有取数叶子涉及的项目数 > 1 → 不动。
    leaves = engine._record_leaf_rows(rid)
    proj_keys = list(dict.fromkeys(engine._kid_key(lf) for lf in leaves if lf.project_name))
    if len(proj_keys) > 1:
        return {"ok": False, "reason": "跨多项目需手动"}

    # 单项目: 项目名 + 识别串(pick) —— 取现有叶子, 缺则退回 record 的项目字段。
    if leaves:
        base = leaves[0]
        name = base.project_name or ""
        pick = base.recognized_project_id or base.project_name or ""
    elif record is not None:
        name = str(record.get("sw_project_addr") or record.get("desc_project_addr") or "")
        pick = name
    else:
        name = pick = ""

    # codes: 不锚、不补余额行——AI 金额原样落。basis 标 "AI造价分析", location 暂随明细(落到行)。
    codes = [(c, a, "AI造价分析", []) for c, a, _loc in pairs]
    engine.rebuild_record_structure(rid, [{"name": name, "pick": pick, "codes": codes}])
    # 给取数叶子(L0/L3)重贴识别 Cost Code(用户确认的码标 user 粘性)。
    engine._restamp_recognized_after_restructure(rid, [c for c, _a, _loc in pairs], record)
    return {"ok": True, "leaf_count": len(codes)}
