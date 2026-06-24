"""HTTP 工具层：国内 AI/翻译 API 直连 + 本地回环绕代理的 JSON POST。

(2026-06-24 大改造) 原"多供应商 AI 框架"(OpenAI/Anthropic/Google/DeepSeek + 单行分析)已整体
退役清洗。本模块**只保留单元格本地翻译(``services.translate``)仍依赖的纯 HTTP 工具**：
``_post_json`` + 代理判定 ``_is_local_host``/``_is_domestic_api``。**不含任何 AI key / 供应商 /
分析逻辑**(那些已删)。

owner 机器跑 Clash 翻墙代理：国内域名(智谱 bigmodel.cn / 百炼 aliyuncs.com / 腾讯 / DeepSeek)与
本地回环(Ollama localhost:11434)必须**绕过系统代理直连**，否则被代理掐断 / 路由错(实测);
国外域名仍走系统代理(可能需翻墙)。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional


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
