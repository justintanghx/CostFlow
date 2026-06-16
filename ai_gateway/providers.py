"""供应商适配器 + 路由 —— 多家 AI 故障切换 / 视觉"两家对答案"。

铁律: 模型只"看图读字 / 组织语言"; 金额求和=总额、配 Cost Code 等算术由**客户端代码**做(网关不算)。
key 从 config(env) 读, 绝不硬编码、绝不进日志。每家一个适配器, 加/换供应商 = 改 config 不改这里。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from collections.abc import Callable

import httpx

from . import config

# 小票结构化抽取提示词(严格 JSON, 编排一致 —— 对应 owner 需求"每次返回编排一致")。
VISION_PROMPT = (
    "你是工程造价助手。这是采购小票/发票/合同/报价单等文件照片。仔细看图读出, 只输出 JSON(不要解释文字):\n"
    '{"doc_type":"采购小票/发票/合同/报价单/其他","vendor":"收款单位","project":"项目名称(看到才填,没有留空)",'
    '"receipt_count":图中小票或发票张数(整数),"receipts":[每张的总金额数字],'
    '"total":所有票面合计数字,'
    '"line_items":[{"desc":"商品原文","amount":金额数字,"trade":"工种"}],'
    '"by_trade":{"工种":该工种金额合计},"note":"读不清/不确定处"}\n'
    "工种从这些选: 电气/水暖/瓷砖/油漆涂料/砌体/木作框架/抹灰/屋面/保温/门窗/五金杂项/非材料(水工具袋)/不确定。\n"
    "★多张小票时: receipt_count 写张数, receipts 列每张总金额(几张列几个), total=所有票合计; 单张则 receipt_count=1。\n"
    "要求: 金额准确; 看不清就在 note 说明, 别瞎编。"
)


class ProviderError(Exception):
    """某供应商失败(网络/限流/格式) → 路由切下一家。"""


def _extract_json(text: str) -> dict:
    """从模型输出里抠出 JSON(去 ```json 围栏 / 截首个 {...})。截断或非 JSON 抛 ProviderError。"""
    t = (text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```(?:json)?", "", t).strip()
        t = re.sub(r"```$", "", t).strip()
    try:
        return json.loads(t)
    except Exception:  # noqa: BLE001
        m = re.search(r"\{.*\}", text or "", re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception as e:  # noqa: BLE001 — 截断/坏 JSON
                raise ProviderError(f"bad json: {e}") from e
        raise ProviderError("model did not return JSON") from None


async def _openai_chat(
    url: str,
    key: str,
    model: str,
    messages: list,
    *,
    timeout: float = 120.0,
    max_tokens: int = 3000,
) -> tuple[str, dict]:
    """OpenAI 兼容 /chat/completions(智谱/通义/DeepSeek 都走这个)。返回 (文本, usage)。"""
    if not key:
        raise ProviderError("missing api key")
    async with httpx.AsyncClient(timeout=timeout) as c:
        r = await c.post(
            url,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={"model": model, "messages": messages, "stream": False, "max_tokens": max_tokens},
        )
    if r.status_code != 200:
        raise ProviderError(f"http {r.status_code}: {r.text[:200]}")
    d = r.json()
    return d["choices"][0]["message"]["content"], d.get("usage", {})


# --------------------------------------------------------------------------- #
# 视觉适配器(读小票) —— 注意各家 image_url 格式不同(实测)
# --------------------------------------------------------------------------- #
async def _vision_glm(image_b64: str) -> dict:
    """智谱 GLM-4V-Flash(免费)。image_url.url = 纯 base64(无 data: 前缀)。"""
    txt, _ = await _openai_chat(
        "https://open.bigmodel.cn/api/paas/v4/chat/completions",
        config.ZHIPU_API_KEY,
        "glm-4v-flash",
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": VISION_PROMPT},
                    {"type": "image_url", "image_url": {"url": image_b64}},
                ],
            }
        ],
    )
    return _extract_json(txt)


async def _vision_qwen(image_b64: str) -> dict:
    """阿里 Qwen-VL-Max(百炼免费额度)。image_url.url = data URI。"""
    txt, _ = await _openai_chat(
        "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        config.DASHSCOPE_API_KEY,
        "qwen-vl-max",
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": VISION_PROMPT},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{image_b64}"},
                    },
                ],
            }
        ],
    )
    return _extract_json(txt)


_VISION: dict[str, Callable] = {"glm": _vision_glm, "qwen": _vision_qwen}


# --------------------------------------------------------------------------- #
# 对话 / 文本翻译 适配器
# --------------------------------------------------------------------------- #
async def _chat_call(provider: str, messages: list) -> str:
    if provider == "deepseek":
        txt, _ = await _openai_chat(
            "https://api.deepseek.com/v1/chat/completions",
            config.DEEPSEEK_API_KEY,
            "deepseek-v4-flash",
            messages,
        )
    elif provider == "glm":
        txt, _ = await _openai_chat(
            "https://open.bigmodel.cn/api/paas/v4/chat/completions",
            config.ZHIPU_API_KEY,
            "glm-4-flash",
            messages,
        )
    elif provider == "qwen":
        txt, _ = await _openai_chat(
            "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
            config.DASHSCOPE_API_KEY,
            "qwen-plus",
            messages,
        )
    else:
        raise ProviderError(f"unknown chat provider {provider}")
    return txt


async def _translate_glm(text: str, target: str) -> str:
    """LLM 兜底翻译(GLM/Qwen 文本)。腾讯翻译君不可用时走这条。"""
    lang = "中文" if target == "zh" else "英文"
    txt = await _chat_call(
        "glm",
        [{"role": "user", "content": f"把下面内容翻成{lang},只输出译文、不要解释:\n{text}"}],
    )
    return txt.strip()


def _tc3_headers(
    action: str, payload: str, *, service="tmt", host="tmt.tencentcloudapi.com"
) -> dict:
    """腾讯云 TC3-HMAC-SHA256 签名(机器翻译用)。"""
    sid, skey = config.TENCENT_SECRET_ID, config.TENCENT_SECRET_KEY
    if not sid or not skey:
        raise ProviderError("missing tencent tmt key")
    ts = int(time.time())
    date = time.strftime("%Y-%m-%d", time.gmtime(ts))
    ct = "application/json; charset=utf-8"
    canonical_headers = f"content-type:{ct}\nhost:{host}\nx-tc-action:{action.lower()}\n"
    signed_headers = "content-type;host;x-tc-action"
    hashed_payload = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    canonical_request = "\n".join(
        ["POST", "/", "", canonical_headers, signed_headers, hashed_payload]
    )
    scope = f"{date}/{service}/tc3_request"
    s2s = "\n".join(
        [
            "TC3-HMAC-SHA256",
            str(ts),
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    def _h(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    sk = _h(_h(_h(("TC3" + skey).encode("utf-8"), date), service), "tc3_request")
    sig = hmac.new(sk, s2s.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "Authorization": (
            f"TC3-HMAC-SHA256 Credential={sid}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={sig}"
        ),
        "Content-Type": ct,
        "Host": host,
        "X-TC-Action": action,
        "X-TC-Timestamp": str(ts),
        "X-TC-Version": "2018-03-21",
        "X-TC-Region": config.TENCENT_TMT_REGION,
    }


async def _translate_tencent(text: str, target: str) -> str:
    """腾讯翻译君 TextTranslate(每月 500 万字符免费)。"""
    payload = json.dumps(
        {"SourceText": text, "Source": "auto", "Target": target, "ProjectId": 0},
        ensure_ascii=False,
    )
    headers = _tc3_headers("TextTranslate", payload)
    async with httpx.AsyncClient(timeout=20.0) as c:
        r = await c.post(
            "https://tmt.tencentcloudapi.com/", headers=headers, content=payload.encode("utf-8")
        )
    if r.status_code != 200:
        raise ProviderError(f"tmt http {r.status_code}")
    body = (r.json() or {}).get("Response") or {}
    if "Error" in body:
        raise ProviderError(f"tmt {body['Error'].get('Code')}")
    out = body.get("TargetText")
    if not out:
        raise ProviderError("tmt empty")
    return out


# --------------------------------------------------------------------------- #
# 路由(按 config 顺序故障切换; 视觉可"两家对答案")
# --------------------------------------------------------------------------- #
async def route_vision(image_b64: str) -> dict:
    """读小票 → {result, providers_used, agreement}。先按优先级试; 开 CROSS_CHECK 则两家比总额。"""
    order = [p for p in config.VISION_PROVIDERS if p in _VISION]
    errors = []
    if config.VISION_CROSS_CHECK and len(order) >= 2:
        results = []
        for p in order[:2]:
            try:
                results.append((p, await _VISION[p](image_b64)))
            except Exception as e:  # noqa: BLE001
                errors.append(f"{p}:{e}")
        if results:
            primary = results[0][1]
            totals = {round(float(r.get("total") or 0), 2) for _, r in results if r.get("total")}
            agreement = len(results) >= 2 and len(totals) == 1
            return {
                "result": primary,
                "providers_used": [p for p, _ in results],
                "agreement": agreement,
            }
    else:
        for p in order:
            try:
                return {
                    "result": await _VISION[p](image_b64),
                    "providers_used": [p],
                    "agreement": None,
                }
            except Exception as e:  # noqa: BLE001 — 切下一家
                errors.append(f"{p}:{e}")
    raise ProviderError("all vision providers failed: " + "; ".join(errors))


async def route_chat(messages: list) -> dict:
    errors = []
    for p in config.CHAT_PROVIDERS:
        try:
            return {"reply": await _chat_call(p, messages), "provider": p}
        except Exception as e:  # noqa: BLE001
            errors.append(f"{p}:{e}")
    raise ProviderError("all chat providers failed: " + "; ".join(errors))


_TRANSLATE: dict[str, Callable] = {"tencent": _translate_tencent, "glm": _translate_glm}


async def route_translate(text: str, target: str) -> dict:
    errors = []
    for p in config.TRANSLATE_PROVIDERS:
        fn = _TRANSLATE.get(p)
        if fn is None:
            continue
        try:
            return {"translated": await fn(text, target), "provider": p}
        except Exception as e:  # noqa: BLE001
            errors.append(f"{p}:{e}")
    raise ProviderError("all translate providers failed: " + "; ".join(errors))
