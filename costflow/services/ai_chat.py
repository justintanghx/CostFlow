"""软件内 AI 对话框(大改造III F, req#9, owner 决策13) —— 对**已结构化的软件数据**问答。

owner 决策13: chatbox 不是开放闲聊, 而是「代码先把数据整理成结构化事实 → 模型基于事实回答 →
**算术仍由代码做**(不信模型算数)」。本模块负责: 把事实序列化成给模型的上下文 + 组织消息 + 调用
provider。事实(成本汇总/预算/合同等)由控制层用既有口径算好后传入, 保证答案和各视角数字一致。

纯逻辑(provider 注入), 可单测。
"""

from __future__ import annotations

import json
from typing import Callable, List, Optional, Sequence

SYSTEM_PROMPT = (
    "你是 CostFlow 成本管理软件的数据助手。只能依据下面提供的「已核对结构化事实」回答用户问题；"
    "事实里的数字都是系统用代码算好的, 请直接引用, **不要自己重新计算或编造数字**。"
    "事实中没有的内容, 明确说「数据中没有」。回答简洁, 用中文(除非用户用英文问)。"
)

# 单次问答附带的事实文本上限(防超本地小模型上下文; 超出截断并提示)。
_MAX_FACTS_CHARS = 12000


def build_facts_context(facts) -> str:
    """把结构化事实(dict / list / 字符串)序列化成喂模型的紧凑文本块。

    dict/list → 漂亮 JSON(中文不转义); 字符串原样。超长截断(本地小模型上下文有限)。
    """
    if facts is None:
        return ""
    if isinstance(facts, str):
        text = facts
    else:
        try:
            text = json.dumps(facts, ensure_ascii=False, indent=2, default=str)
        except (TypeError, ValueError):
            text = str(facts)
    if len(text) > _MAX_FACTS_CHARS:
        text = text[:_MAX_FACTS_CHARS] + "\n…（事实过长已截断，请缩小提问范围或先筛选项目）"
    return text


def build_messages(question: str, facts, history: Optional[Sequence[dict]] = None) -> List[dict]:
    """组织 OpenAI 风格消息: system(规则) + 事实 + 历史(可选) + 本次提问。"""
    facts_text = build_facts_context(facts)
    messages: List[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    if facts_text:
        messages.append({"role": "system", "content": "已核对结构化事实：\n" + facts_text})
    for turn in history or []:
        role = turn.get("role")
        content = turn.get("content")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": str(content)})
    messages.append({"role": "user", "content": str(question or "")})
    return messages


def answer(
    question: str,
    facts,
    *,
    provider=None,
    model_caller: Optional[Callable[[List[dict]], str]] = None,
    history: Optional[Sequence[dict]] = None,
    local_first: bool = True,
) -> str:
    """据结构化事实回答问题。``provider`` 走 ``provider.analyze(messages)``; 或注入 ``model_caller``
    (messages->str)便于单测。两者皆无 → 返回提示(优雅降级, 不崩)。

    F-M7: ``local_first`` 时先用 ``local_query.answer_locally`` 纯代码答常见统计题(超预算/合计),
    答得了就直接返回(免 LLM、不需 Ollama、更快更准); 答不了再交模型。"""
    if local_first:
        try:
            from .local_query import answer_locally

            direct = answer_locally(question, facts)
            if direct:
                return direct
        except Exception:  # noqa: BLE001 — 本地速答失败就退回模型, 不影响
            pass
    messages = build_messages(question, facts, history)
    caller = model_caller or (provider.analyze if provider is not None else None)
    if caller is None:
        return "本地 AI 未启用：请在「设置 → 本地 AI」配置并检测 Ollama 后再使用对话框。"
    try:
        return str(caller(messages) or "").strip()
    except Exception as e:  # noqa: BLE001 — 模型/网络异常降级为可读提示, 不崩界面
        return f"本地 AI 调用失败：{e}\n（请确认 Ollama 正在运行且已拉取模型。）"
