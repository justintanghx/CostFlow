"""文档智能 —— AI 按「科目释义」逐行配 Cost Code(owner 2026-06-18 拍板)。

owner 一针见血: 建筑材料词汇上万, 手列工种关键词永远列不全(死路)。改为把**整本科目释义字典**
交给云端 AI 让它逐行对号入座 —— 这才是模型的强项(读懂 "CEM-TECH CONCRETE"≈03 混凝土),
不靠代码枚举关键词。本库字典就 277 码, code+名称+释义一次塞进提示词绰绰有余。

★铁律不破(读数字=AI, 算数字=代码), 两道闸锁死:
  ① AI 只能从字典**已有的码**里挑(挑不准留空); 返回的每个码, 代码逐一核验"是不是真在字典里"
     (``index.get(code)``), 不在 → 丢弃当未识别 —— **模型编不出假码**。
  ② 本配码步**只配码、不报金额**: 金额是视觉步(``vision_eye``)读图认出来的, 本步只拿"明细描述"
     交 AI 对码(连图都不发, 自然不重报金额); **按码求和/对账由代码做**(``receipt_classify``)。
     = AI 读字+对释义, 代码加和+把关; 有出入(各行之和≠总额)代码标黄报警(见 ``schema.validate_document``)。

未登录 / 断网 / 额度满 / 出错 → 返回空 → 上层自动退回本地 TF-IDF/嵌入匹配(优雅降级, 绝不阻断核对)。
本模块**纯逻辑**(吃 index + 文本 + 一个 ``chat_fn``), 可单测(不必真连网关)。
"""

from __future__ import annotations

import json
import re
from typing import Callable, Dict, List, Optional, Tuple

# 每个码释义在提示词里最多带多少字(释义平均 ~175 字, 留点余量即可; 太长则截断省 token)。
_MAX_SCOPE_CHARS = 220
# 一次最多把多少行交给 AI 配(防超长; 真实小票十几行, 远不到)。
_MAX_LINES = 80


def _clean(s) -> str:
    return " ".join(str(s or "").split()).strip()


def _entry_line(entry, *, max_scope: int = _MAX_SCOPE_CHARS) -> str:
    """字典一个码 → 提示词里的一行: ``03-30-0010 | Concrete Slab On Grade | 释义...``。

    带上**释义**(scope, owner 的原话"按照科目释义对应")是配准的关键 —— 释义里写明了这个码
    包含哪些材料(如石材饰面释义含 grout/backer/mortar), 模型据此对号比只看名称强得多。
    """
    code = _clean(getattr(entry, "code", ""))
    desc = _clean(getattr(entry, "description", "") or getattr(entry, "desc_zh", ""))
    scope = _clean(getattr(entry, "scope_en", "") or getattr(entry, "scope_zh", ""))
    if len(scope) > max_scope:
        scope = scope[:max_scope].rstrip() + "…"
    parts = [code]
    if desc:
        parts.append(desc)
    if scope:
        parts.append(scope)
    return " | ".join(parts)


def build_dict_block(index, *, max_scope: int = _MAX_SCOPE_CHARS) -> str:
    """整本科目释义 → 提示词文本块(每码一行)。空字典 → 空串。"""
    lines = []
    for e in getattr(index, "ordered", []) or []:
        if _clean(getattr(e, "code", "")):
            lines.append(_entry_line(e, max_scope=max_scope))
    return "\n".join(lines)


def build_match_messages(index, descs: List[str], *, doc_type: str = "") -> List[dict]:
    """组 /ai/chat 的 messages: 系统设定 + (字典释义 + 编号明细行) + 严格 JSON 输出约束。"""
    dict_block = build_dict_block(index)
    numbered = "\n".join(f"{i}. {_clean(d)}" for i, d in enumerate(descs))
    hint = "（采购小票一般是材料，优先配材料类细码）" if doc_type in ("", "采购小票") else ""
    user = (
        "下面是【科目释义字典】，每行格式 `Cost Code | 名称 | 释义`：\n"
        f"{dict_block}\n\n"
        "下面是一份采购票/发票上 AI 读出的【明细行】（每行前是编号）：\n"
        f"{numbered}\n\n"
        "请你**逐行**判断它最匹配字典里的哪个 Cost Code（按释义对应）。"
        f"{hint}\n"
        "硬性要求：\n"
        "- 只能从上面字典里**已有的 Cost Code** 选，原样照抄（如 03-30-0010），不要自创、不要改格式；\n"
        "- 拿不准 / 字典里没有合适的 → code 留空字符串 \"\"（交人工，别硬凑）；\n"
        "- **不要输出金额、不要做加减**，只配码；\n"
        '- 只输出 JSON 数组，每个明细行一项：[{"i":0,"code":"03-30-0010"},{"i":1,"code":""}]，不要解释。'
    )
    return [
        {
            "role": "system",
            "content": (
                "你是资深建筑造价工程师。任务：把采购票明细行对应到给定的成本科目（Cost Code）字典。"
                "严格只从给定字典里选码，拿不准就留空。只输出 JSON，不要任何解释文字。"
            ),
        },
        {"role": "user", "content": user},
    ]


def parse_match_reply(reply: str, index, n_lines: int) -> Dict[int, str]:
    """解析模型回复 → ``{行号: 已核验的 code}``。**逐码核验必在字典**, 不在则丢弃(防幻觉假码)。

    宽松抠 JSON(容 ```json 围栏 / 前后废话); 坏 JSON / 非数组 → 返回空(上层退本地)。
    """
    t = (reply or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```(?:json)?", "", t).strip()
        t = re.sub(r"```$", "", t).strip()
    data = None
    try:
        data = json.loads(t)
    except Exception:  # noqa: BLE001 — 退回正则抠数组
        m = re.search(r"\[.*\]", t, re.S)
        if m:
            try:
                data = json.loads(m.group(0))
            except Exception:  # noqa: BLE001
                data = None
    if not isinstance(data, list):
        return {}
    out: Dict[int, str] = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            i = int(item.get("i"))
        except (TypeError, ValueError):
            continue
        if not (0 <= i < n_lines):
            continue
        code = _clean(item.get("code"))
        if not code:
            continue
        # ★核验闸: 必须真在科目释义字典里(index.get 也认 "code 描述" 形式 → 取回纯码)。
        ent = index.get(code) if index is not None else None
        if ent is not None and _clean(getattr(ent, "code", "")):
            out[i] = _clean(ent.code)
    return out


def match_line_codes(
    chat_fn: Callable[[List[dict]], str],
    index,
    descs: List[str],
    *,
    doc_type: str = "",
) -> Dict[int, str]:
    """把明细行交 AI 按释义配码 → ``{行号: 核验后的 code}``。任何异常/空回复 → {}(退本地)。

    ``chat_fn``: ``(messages)->reply_text`` —— 控制层把它接到网关 ``GatewayClient.chat``。
    """
    cleaned = [_clean(d) for d in (descs or [])]
    if not any(cleaned) or index is None or chat_fn is None:
        return {}
    if not getattr(index, "ordered", None):
        return {}
    if len(cleaned) > _MAX_LINES:
        cleaned = cleaned[:_MAX_LINES]
    try:
        reply = chat_fn(build_match_messages(index, cleaned, doc_type=doc_type))
    except Exception:  # noqa: BLE001 — 断网/未登录/额度满 → 静默退本地
        return {}
    return parse_match_reply(reply or "", index, len(cleaned))


def annotate_document_codes(
    document, index, chat_fn: Callable[[List[dict]], str]
) -> Tuple[int, int]:
    """就地把 ``document.line_items[*].cost_code`` 填上 AI 配的码(已核验)。返回 (配中行数, 总行数)。

    只填**有金额或有描述**的行; 配中的行打 ``code_source="ai_dict"``。配不中的行保持空 →
    下游 ``split_by_leaf`` 退回本地 TF-IDF 匹配。整体失败(返回 {})→ 一行不动, 全走本地。
    """
    items = list(getattr(document, "line_items", None) or [])
    if not items:
        return (0, 0)
    descs = [str(getattr(it, "description", "") or "") for it in items]
    doc_type = str(getattr(document, "doc_type", "") or "").strip()
    matched = match_line_codes(chat_fn, index, descs, doc_type=doc_type)
    n = 0
    for i, it in enumerate(items):
        code = matched.get(i, "")
        if code:
            it.cost_code = code
            it.code_source = "ai_dict"
            n += 1
    return (n, len(items))


def make_gateway_chat_fn(client) -> Optional[Callable[[List[dict]], str]]:
    """把网关客户端包成 ``(messages)->reply`` 的 ``chat_fn``; 客户端不可用 → None(上层走本地)。

    控制层用法::

        from costflow.services.cloud_ai import build_gateway_client
        client = build_gateway_client(db, token_provider)
        chat_fn = make_gateway_chat_fn(client)
        if chat_fn:
            annotate_document_codes(doc, index, chat_fn)
    """
    if client is None:
        return None
    try:
        if not client.is_available():
            return None
    except Exception:  # noqa: BLE001
        return None

    def _chat(messages: List[dict]) -> str:
        resp = client.chat(messages)
        return str((resp or {}).get("reply") or "")

    return _chat
