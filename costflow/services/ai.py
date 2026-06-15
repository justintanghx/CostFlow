"""Pluggable AI provider façade (item 12).

Design:

  * Every provider implements a single ``analyze(messages: List[Dict]) -> str``
    method, returning the model's response text.
  * API keys live in the OS keyring (via ``keyring``) — never in SQLite.
  * The grid never auto-writes AI suggestions; the UI must show them in a
    review dock and require explicit Accept / Edit / Reject per item.
  * ``analyze_row`` is a convenience wrapper that builds a JSON-shaped
    suggestion for "fix this row's cost code / project / amount split".

Network calls are kept synchronous here; the caller wraps the entry points
in a ``QThread`` so the UI thread never blocks.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence

log = logging.getLogger(__name__)

KEYRING_SERVICE = "costflow.ai"


# ---------------------------------------------------------------------------
# Suggestion schema (what the dock pane displays)
# ---------------------------------------------------------------------------

@dataclass
class Suggestion:
    row_id: str
    column: str            # one of EDITABLE_KEYS (sw_cost_code / sw_project_addr / etc.)
    old_value: str
    new_value: str
    reasoning: str
    confidence: float = 0.0


AI_TASKS: Dict[str, str] = {
    "cost_code_check": "Cost Code 判断",
    "split_amount_check": "拆分金额判断",
    "subject_amount_check": "科目金额判断",
    "cost_breakdown": "费用组成分析",
    "reasonableness": "费用合理性分析",
    "attachment_summary": "附件摘要",
    "cost_tips": "其他造价提示",
    "edit_suggestions": "可一键应用的修改建议",
}


AI_PRESETS: Dict[str, Dict[str, object]] = {
    "quick_check": {
        "label": "快速检查",
        "tasks": ["cost_code_check", "split_amount_check", "edit_suggestions"],
        "include_attachments": False,
    },
    "standard_cost": {
        "label": "标准造价分析",
        "tasks": [
            "cost_code_check",
            "split_amount_check",
            "subject_amount_check",
            "cost_breakdown",
            "reasonableness",
            "cost_tips",
            "edit_suggestions",
        ],
        "include_attachments": False,
    },
    "full_audit": {
        "label": "完整审计",
        "tasks": list(AI_TASKS.keys()),
        "include_attachments": True,
    },
    "attachments_only": {
        "label": "仅附件分析",
        "tasks": ["attachment_summary", "cost_breakdown", "reasonableness", "cost_tips"],
        "include_attachments": True,
    },
    "custom": {
        "label": "自定义",
        "tasks": ["cost_code_check", "split_amount_check", "edit_suggestions"],
        "include_attachments": False,
    },
}


@dataclass
class AIAnalysisOptions:
    tasks: List[str]
    preset: str = "quick_check"
    batch_enabled: bool = False
    batch_mode: str = "auto"
    include_attachments: bool = False
    max_rows: int = 200

    def selected_labels(self) -> List[str]:
        return [AI_TASKS.get(t, t) for t in self.tasks if t in AI_TASKS]


# ---------------------------------------------------------------------------
# Provider interface + implementations
# ---------------------------------------------------------------------------

def _is_local_host(url: str) -> bool:
    """本地回环地址?(Ollama 默认 localhost:11434)。这些地址要**绕过系统代理**。

    owner 机器把 HTTP_PROXY 设成 Clash(127.0.0.1:7890)且未排除 localhost → 不绕过的话, 本地
    AI 调用会被路由进代理、连不上自己而卡死/失败(实测)。云端 API 仍走系统代理(可能需要它)。
    """
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "0.0.0.0", "::1")


# 国内 AI/翻译 API 域名: 应**直连**。owner 机器 Clash(翻墙)代理把国内域名也代理 → 连接被掐
# (实测智谱 bigmodel.cn RemoteDisconnected)。这些走空代理直连; 国外 API(OpenAI/Anthropic 等)
# 仍走系统代理(可能需翻墙)。
_DOMESTIC_API_HOSTS = (
    "bigmodel.cn",  # 智谱 GLM / GLM-4V 视觉
    "aliyuncs.com",  # 阿里百炼 DashScope(dashscope.aliyuncs.com)
    "tencentcloudapi.com",  # 腾讯云(机器翻译)
    "deepseek.com",  # DeepSeek
)


def _is_domestic_api(url: str) -> bool:
    """国内 AI/翻译 API?(应直连、绕过翻墙代理, 否则被 Clash 掐断)。"""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in _DOMESTIC_API_HOSTS)


def _post_json(
    url: str,
    payload: Dict[str, Any],
    headers: Optional[Dict[str, str]] = None,
    timeout: Optional[int] = None,
) -> Dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            **(headers or {}),
        },
        method="POST",
    )
    # 本地 Ollama + 国内 AI/翻译 API 用空代理 opener(绕过系统代理: 国内域名走翻墙代理会被掐);
    # 国外云端用默认 opener(尊重系统代理, 可能需翻墙)。
    if _is_local_host(url) or _is_domestic_api(url):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    else:
        opener = urllib.request.build_opener()
    try:
        with opener.open(req, timeout=timeout or 120) as rsp:
            text = rsp.read().decode("utf-8", errors="replace")
            return json.loads(text) if text else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"AI API HTTP {e.code}: {detail[:1000]}") from e


def _openai_chat_completion(
    *,
    api_key: str,
    model: str,
    messages: Sequence[Dict[str, str]],
    base_url: str,
    timeout: Optional[int] = None,
) -> str:
    root = (base_url or "").rstrip("/")
    if not root.endswith("/v1"):
        root = root + "/v1"
    data = _post_json(
        root + "/chat/completions",
        {
            "model": model,
            "messages": list(messages),
            "temperature": 0.2,
        },
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=timeout,
    )
    choices = data.get("choices") or []
    if not choices:
        return ""
    msg = choices[0].get("message") or {}
    return str(msg.get("content") or "")

class AIProvider:
    name: str = "base"

    def __init__(
        self,
        api_key: str,
        model: str,
        base_url: Optional[str] = None,
        timeout: Optional[int] = None,
    ):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url or ""
        self.timeout = timeout

    def analyze(self, messages: Sequence[Dict[str, str]]) -> str:
        raise NotImplementedError


class OpenAIProvider(AIProvider):
    name = "openai"

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        base_url: Optional[str] = None,
        timeout: Optional[int] = None,
    ):
        super().__init__(api_key, model, base_url=base_url, timeout=timeout)

    def analyze(self, messages: Sequence[Dict[str, str]]) -> str:
        return _openai_chat_completion(
            api_key=self.api_key,
            model=self.model,
            messages=list(messages),
            base_url=self.base_url or "https://api.openai.com/v1",
            timeout=self.timeout,
        )


class AnthropicProvider(AIProvider):
    name = "anthropic"

    def __init__(
        self,
        api_key: str,
        model: str = "claude-sonnet-4-5",
        base_url: Optional[str] = None,
        timeout: Optional[int] = None,
    ):
        super().__init__(api_key, model, base_url=base_url, timeout=timeout)

    def analyze(self, messages: Sequence[Dict[str, str]]) -> str:
        # Anthropic API requires the system message to be passed separately.
        system_msgs = [m for m in messages if m.get("role") == "system"]
        other_msgs = [m for m in messages if m.get("role") != "system"]
        payload = {
            "model": self.model,
            "max_tokens": 2048,
            "messages": [{"role": m["role"], "content": m["content"]} for m in other_msgs],
        }
        system_text = "\n\n".join(m["content"] for m in system_msgs)
        if system_text:
            payload["system"] = system_text
        data = _post_json(
            (self.base_url or "https://api.anthropic.com").rstrip("/") + "/v1/messages",
            payload,
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
            },
            timeout=self.timeout,
        )
        return "".join(str(block.get("text") or "") for block in data.get("content", []))


class GoogleProvider(AIProvider):
    name = "google"

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-1.5-flash",
        base_url: Optional[str] = None,
        timeout: Optional[int] = None,
    ):
        super().__init__(api_key, model, base_url=base_url, timeout=timeout)

    def analyze(self, messages: Sequence[Dict[str, str]]) -> str:
        joined = "\n\n".join(f"{m.get('role','user').upper()}: {m['content']}" for m in messages)
        root = (self.base_url or "https://generativelanguage.googleapis.com").rstrip("/")
        url = f"{root}/v1beta/models/{self.model}:generateContent?key={self.api_key}"
        data = _post_json(
            url,
            {"contents": [{"parts": [{"text": joined}]}]},
            timeout=self.timeout,
        )
        try:
            parts = data["candidates"][0]["content"]["parts"]
            return "".join(str(p.get("text") or "") for p in parts)
        except (KeyError, IndexError, TypeError):
            return ""


class DeepSeekProvider(AIProvider):
    name = "deepseek"

    def __init__(
        self,
        api_key: str,
        model: str = "deepseek-chat",
        base_url: Optional[str] = None,
        timeout: Optional[int] = None,
    ):
        super().__init__(api_key, model, base_url=base_url, timeout=timeout)

    def analyze(self, messages: Sequence[Dict[str, str]]) -> str:
        # DeepSeek uses the OpenAI SDK pattern with a base URL override.
        return _openai_chat_completion(
            api_key=self.api_key,
            model=self.model,
            messages=list(messages),
            base_url=self.base_url or "https://api.deepseek.com/v1",
            timeout=self.timeout,
        )


class OpenAICompatibleProvider(OpenAIProvider):
    name = "openai_compatible"

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        base_url: Optional[str] = None,
        timeout: Optional[int] = None,
    ):
        super().__init__(api_key, model, base_url=base_url, timeout=timeout)

    def analyze(self, messages: Sequence[Dict[str, str]]) -> str:
        if not self.base_url:
            raise RuntimeError("OpenAI-compatible provider requires a Base URL.")
        return _openai_chat_completion(
            api_key=self.api_key,
            model=self.model,
            messages=list(messages),
            base_url=self.base_url,
            timeout=self.timeout,
        )


PROVIDER_REGISTRY: Dict[str, type] = {
    "openai":    OpenAIProvider,
    "anthropic": AnthropicProvider,
    "google":    GoogleProvider,
    "deepseek":  DeepSeekProvider,
    "openai_compatible": OpenAICompatibleProvider,
}


# ---------------------------------------------------------------------------
# Key storage
# ---------------------------------------------------------------------------

def store_api_key(provider: str, key: str) -> None:
    try:
        import keyring
        keyring.set_password(KEYRING_SERVICE, provider, key)
    except Exception as e:
        log.warning("keyring write failed for %s: %s", provider, e)


def load_api_key(provider: str) -> Optional[str]:
    try:
        import keyring
        return keyring.get_password(KEYRING_SERVICE, provider)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Convenience wrapper
# ---------------------------------------------------------------------------

def build_provider(
    name: str,
    model: Optional[str] = None,
    base_url: Optional[str] = None,
    timeout: Optional[int] = None,
) -> Optional[AIProvider]:
    cls = PROVIDER_REGISTRY.get(name.lower())
    if not cls:
        return None
    key = load_api_key(name)
    if not key:
        return None
    if model:
        return cls(api_key=key, model=model, base_url=base_url, timeout=timeout)
    return cls(api_key=key, base_url=base_url, timeout=timeout)


TASK_INSTRUCTIONS: Dict[str, str] = {
    "cost_code_check": "判断软件分析 COST CODE 是否准确；如错误，建议 sw_cost_code 新值。",
    "split_amount_check": "判断软件拆分 Amount 是否与流程金额、多项目归属匹配；如错误，建议 sw_split_amount 新值。",
    "subject_amount_check": "检查科目金额/拆分金额是否存在明显不一致或重复计入风险。",
    "cost_breakdown": "分析该费用可能包含的组成部分，例如材料、人工、管理费、税费、变更等。",
    "reasonableness": "判断费用在项目、金额、付款对象、说明语境下是否合理，并说明疑点。",
    "attachment_summary": "结合已下载附件摘要或文件名，提炼和付款相关的证据。",
    "cost_tips": "给出其他造价管理提示，例如合同归属、预算科目、后续核查建议。",
    "edit_suggestions": "只在有把握时输出可一键应用的字段修改建议。",
}


TASK_FIELDS: Dict[str, List[str]] = {
    "cost_code_check": ["desc_reason", "desc_details", "desc_cost_code", "sw_cost_code", "amount", "payee"],
    "split_amount_check": ["desc_reason", "desc_details", "amount", "flow_split_amount", "sw_split_amount", "sw_project_addr"],
    "subject_amount_check": ["desc_reason", "desc_details", "amount", "sw_split_amount", "sw_cost_code"],
    "cost_breakdown": ["desc_reason", "desc_details", "amount", "payee", "payer", "sw_cost_code"],
    "reasonableness": ["flow_type", "status", "desc_project", "desc_reason", "desc_details", "amount", "payee", "payer"],
    "attachment_summary": ["request_no", "has_attachment", "attachment_count", "url"],
    "cost_tips": ["desc_project", "desc_reason", "desc_details", "amount", "sw_cost_code", "sw_project_addr"],
    "edit_suggestions": ["desc_reason", "desc_details", "desc_cost_code", "sw_cost_code", "amount", "sw_split_amount", "sw_project_addr", "payee", "remark"],
}


def _extract_json_object(text: str) -> Dict[str, Any]:
    """Parse model JSON even if it is wrapped in a fenced markdown block."""
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            try:
                data = json.loads(raw[start:end + 1])
                return data if isinstance(data, dict) else {}
            except json.JSONDecodeError:
                return {}
        return {}


def _safe_confidence(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def build_row_messages(
    row_payload: Dict[str, Any],
    *,
    options: Optional[AIAnalysisOptions] = None,
    cost_code_reference: str = "",
    project_reference: str = "",
) -> List[Dict[str, str]]:
    opts = options or AIAnalysisOptions(tasks=["cost_code_check", "split_amount_check", "edit_suggestions"])
    tasks = [t for t in opts.tasks if t in AI_TASKS]
    if not tasks:
        tasks = ["cost_code_check"]

    selected_fields = {
        "row_id",
        "record_key",
        "request_no",
    }
    for task in tasks:
        selected_fields.update(TASK_FIELDS.get(task, []))
    if opts.include_attachments:
        selected_fields.update({"attachment_summary", "downloaded_files"})

    compact_row = {
        key: row_payload.get(key, "")
        for key in sorted(selected_fields)
        if row_payload.get(key, "") not in (None, "")
    }
    task_lines = "\n".join(f"- {AI_TASKS.get(t, t)}：{TASK_INSTRUCTIONS.get(t, '')}" for t in tasks)
    system_parts = [
        "你是建筑工程付款和动态成本校审助手。",
        "只基于用户提供的数据判断，不要编造附件内容或合同事实。",
        "如果证据不足，请在 analysis 中说明需要人工核查，不要强行建议修改。",
    ]
    if cost_code_reference and any(t in tasks for t in ("cost_code_check", "subject_amount_check", "cost_tips")):
        system_parts.append("Cost Code 参考：\n" + cost_code_reference[:12000])
    if project_reference and any(t in tasks for t in ("split_amount_check", "reasonableness", "edit_suggestions")):
        system_parts.append("项目参考：\n" + project_reference[:8000])

    user = (
        "请按以下事项分析这一行付款数据：\n"
        f"{task_lines}\n\n"
        "返回严格 JSON，不要返回 markdown：\n"
        "{\n"
        '  "analysis": "费用组成、合理性、疑点和造价提示的简要说明",\n'
        '  "suggestions": [\n'
        '    {"column": "sw_cost_code", "new_value": "...", "reason": "...", "confidence": 0.0}\n'
        "  ]\n"
        "}\n\n"
        "suggestions 只能使用这些 column：sw_cost_code, sw_project_addr, sw_split_amount, payee, remark。\n"
        "只有用户勾选了“可一键应用的修改建议”或确实发现明显错误时才给 suggestions。\n\n"
        "行数据 JSON：\n"
        + json.dumps(compact_row, ensure_ascii=False, indent=2)
    )
    return [
        {"role": "system", "content": "\n\n".join(system_parts)},
        {"role": "user", "content": user},
    ]


def analyze_row(
    provider: AIProvider,
    row_payload: Dict[str, Any],
    cost_code_reference: str = "",
    project_reference: str = "",
    options: Optional[AIAnalysisOptions] = None,
) -> List[Suggestion]:
    response_text = analyze_row_text(
        provider,
        row_payload,
        cost_code_reference=cost_code_reference,
        project_reference=project_reference,
        options=options,
    )
    data = _extract_json_object(response_text)
    out: List[Suggestion] = []
    for s in data.get("suggestions") or []:
        if not isinstance(s, dict):
            continue
        out.append(Suggestion(
            row_id=str(row_payload.get("row_id", "")),
            column=str(s.get("column") or ""),
            old_value=str(row_payload.get(s.get("column"), "") or ""),
            new_value=str(s.get("new_value") or ""),
            reasoning=str(s.get("reason") or ""),
            confidence=_safe_confidence(s.get("confidence")),
        ))
    return out


def analyze_row_text(
    provider: AIProvider,
    row_payload: Dict[str, Any],
    cost_code_reference: str = "",
    project_reference: str = "",
    options: Optional[AIAnalysisOptions] = None,
) -> str:
    return provider.analyze(build_row_messages(
        row_payload,
        options=options,
        cost_code_reference=cost_code_reference,
        project_reference=project_reference,
    ))


def parse_analysis_response(response_text: str, row_payload: Dict[str, Any]) -> Dict[str, Any]:
    data = _extract_json_object(response_text)
    suggestions: List[Suggestion] = []
    for s in data.get("suggestions") or []:
        if not isinstance(s, dict):
            continue
        suggestions.append(Suggestion(
            row_id=str(row_payload.get("row_id", "")),
            column=str(s.get("column") or ""),
            old_value=str(row_payload.get(s.get("column"), "") or ""),
            new_value=str(s.get("new_value") or ""),
            reasoning=str(s.get("reason") or ""),
            confidence=_safe_confidence(s.get("confidence")),
        ))
    return {
        "row_id": str(row_payload.get("row_id", "")),
        "record_key": str(row_payload.get("record_key", "")),
        "analysis": str(data.get("analysis") or response_text or ""),
        "suggestions": suggestions,
        "raw": response_text or "",
    }
