"""客户端 → AI 网关 调用层(大改造III F·req1/5)。

owner 安全铁律: **API key 永不进客户端、永不进代码、永不进日志**。所以客户端**不持有任何 AI key**,
只带自己的**登录 token**(Supabase access_token)去调服务器上的网关(`ai_gateway/`),网关在服务器
env 里拿 key、按用户每日限额、缓存、多供应商故障切换。本模块就是那根"带 token 调 /ai/* 的线"。

**网关没建好/没登录 时优雅降级**: `is_available()` 为假 → 调用方自动退回本地(本地 OCR / 现有翻译),
**绝不崩**。所以本文件可在网关上线前先写好、用假传输单测;上线后只是配上网关地址 + 登录即生效。

设计:
  * `GatewayClient(gateway_url, token_provider, transport=...)` —— token_provider 是个 `()->token|None`
    回调(由控制器注入, 从登录态 CloudClient 取),**本模块不碰登录细节**(那是登录窗口的活)。
  * `vision / translate / chat / usage` —— 对应网关四个端点, 返回网关 JSON。
  * 类型化错误 `GatewayAuthError(401)/GatewayQuotaError(429)/GatewayUnavailable(没网关/没网络)/
    GatewayError(其它)` —— 调用方据此提示"请重新登录/今日额度用完/退回本地"。
  * `gateway_vision_to_document` —— 把网关视觉结果映射成 doc_intelligence 的 `ExtractedDocument`,
    接进既有"配 Cost Code + 求和=总额"代码流水线(**算术仍代码做**, owner 铁律)。

铁律: 模型只"读字/判类/组织语言"; 求和=总额、配 Cost Code 由**客户端代码**做(见 receipt_classify/
semantic_map/split_engine)。本层只负责"把文件交给云端读、把读出来的东西拿回来"。
"""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request
from typing import Callable, Optional

from .doc_intelligence.schema import ExtractedDocument, LineItem

# SettingsDAO 配置键(本窗口自管, 不碰 cloud.py 的 supabase 配置键)。
SETTING_GATEWAY_URL = "ai.gateway_url"


class GatewayError(Exception):
    """网关调用失败(默认基类)。"""


class GatewayUnavailable(GatewayError):
    """没配网关地址 / 没网络 / 网关不可达 → 调用方退回本地。"""


class GatewayAuthError(GatewayError):
    """401: 未登录 / token 失效 → 调用方提示重新登录。"""


class GatewayQuotaError(GatewayError):
    """429: 今日该任务额度用完 → 调用方提示明日再用 / 退回本地。"""


class GatewayForbidden(GatewayError):
    """403: 非超级管理员调了 /ai/admin/* → 调用方提示需要超管权限。"""


def _num(x) -> Optional[float]:
    if x is None or x == "":
        return None
    try:
        return float(str(x).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


# transport 注入签名: (method, url, headers, body_bytes) -> (status_code:int, text:str)。
Transport = Callable[[str, str, dict, Optional[bytes]], "tuple[int, str]"]


class GatewayClient:
    """带登录 token 调 AI 网关 /ai/* 的瘦客户端(同步, urllib; transport 可注入便于单测)。"""

    def __init__(
        self,
        gateway_url: Optional[str],
        token_provider: Optional[Callable[[], Optional[str]]] = None,
        *,
        transport: Optional[Transport] = None,
        timeout: int = 60,
        verify_tls: bool = True,
        ca_cert: Optional[str] = None,
    ):
        self._url = str(gateway_url or "").rstrip("/")
        self._token_provider = token_provider or (lambda: None)
        self._transport = transport
        self._timeout = timeout
        self._verify_tls = verify_tls
        self._ca_cert = (
            ca_cert  # 钉死的自签证书 PEM(cadata): 只认这张 + 关 check_hostname(安全替代自签)
        )

    # ---- 可用性 ----
    def _token(self) -> Optional[str]:
        try:
            tok = self._token_provider()
        except Exception:  # noqa: BLE001 — 取 token 失败按未登录处理, 绝不崩
            return None
        return str(tok) if tok else None

    def is_available(self) -> bool:
        """配了网关地址 **且** 拿得到登录 token 才算可用(否则调用方退回本地)。"""
        return bool(self._url) and bool(self._token())

    # ---- HTTP ----
    def _raw_request(
        self, method: str, url: str, *, headers: dict, body: Optional[bytes]
    ) -> "tuple[int, str]":
        if self._transport is not None:  # 单测/将来换实现
            return self._transport(method, url, headers, body)
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        # 网关是**远端**地址 → 尊重系统代理(与 services.ai 云端路径一致; 本地回环才绕过代理)。
        ctx = None
        if url.lower().startswith("https"):
            if self._ca_cert:
                # 钉死 owner 自签网关证书(安全): 只信这一张; 证书 CN=localhost 非 IP → 关 check_hostname。
                ctx = ssl.create_default_context(cadata=self._ca_cert)
                ctx.check_hostname = False
            elif not self._verify_tls:
                ctx = ssl._create_unverified_context()  # 跳过校验(不安全, 仅 dev 兜底)
        handlers = [urllib.request.HTTPSHandler(context=ctx)] if ctx is not None else []
        opener = urllib.request.build_opener(*handlers)
        try:
            with opener.open(req, timeout=self._timeout) as rsp:  # noqa: S310 — 远端 https 网关
                return getattr(rsp, "status", 200), rsp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            raise GatewayUnavailable(f"网关不可达: {e}") from e

    def _handle(self, status: int, text: str) -> dict:
        if status == 200:
            return json.loads(text) if text else {}
        if status == 401:
            raise GatewayAuthError("登录已失效，请重新登录后再用云端 AI。")
        if status == 403:
            raise GatewayForbidden("需要超级管理员权限才能管理 AI 设置。")
        if status == 429:
            raise GatewayQuotaError(_quota_message(text))
        raise GatewayError(f"网关返回 HTTP {status}: {text[:300]}")

    def _post(self, path: str, payload: dict) -> dict:
        if not self._url:
            raise GatewayUnavailable("未配置 AI 网关地址。")
        token = self._token()
        if not token:
            raise GatewayAuthError("未登录，无法调用云端 AI。")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
        status, text = self._raw_request("POST", self._url + path, headers=headers, body=body)
        return self._handle(status, text)

    def _get(self, path: str) -> dict:
        if not self._url:
            raise GatewayUnavailable("未配置 AI 网关地址。")
        token = self._token()
        if not token:
            raise GatewayAuthError("未登录，无法调用云端 AI。")
        headers = {"Authorization": f"Bearer {token}"}
        status, text = self._raw_request("GET", self._url + path, headers=headers, body=None)
        return self._handle(status, text)

    def health(self) -> bool:
        """网关探活(GET /ai/health, 无需登录)。可达且 200 → True; 否则 False。"""
        if not self._url:
            return False
        try:
            status, _ = self._raw_request("GET", self._url + "/ai/health", headers={}, body=None)
            return status == 200
        except GatewayUnavailable:
            return False

    # ---- 端点 ----
    def vision(self, image_bytes: bytes) -> dict:
        """读图(小票/发票照片)→ 网关视觉结果 {result:{vendor,total,line_items,by_trade,note},…}。"""
        import base64

        b64 = base64.b64encode(image_bytes or b"").decode("ascii")
        return self._post("/ai/vision", {"image_base64": b64})

    def translate(self, text: str, target: str = "zh") -> dict:
        """翻译一段文本 → {translated, provider, cached}。"""
        return self._post("/ai/translate", {"text": str(text or ""), "target": target})

    def chat(self, messages: list) -> dict:
        """对话 → {reply, provider}。messages = OpenAI 风格 [{'role','content'}]。"""
        return self._post("/ai/chat", {"messages": messages or []})

    def usage(self) -> dict:
        """今日各任务用量 / 上限 → {today:{...}, limits:{...}}(给"今日还剩多少"显示)。"""
        return self._get("/ai/usage")

    # ---- 超级管理员: 额度 / 模型配置 / key(全经网关 super-admin 端点; 非超管 → GatewayForbidden) ----
    def admin_list_quota(self) -> dict:
        """列出所有设过额度的用户 + 全员默认 → {users:[…], defaults:{daily,monthly,tasks}}。"""
        return self._get("/ai/admin/quota")

    def admin_get_quota(self, user_id: str) -> dict:
        """某用户额度 + 今日/本月已用 → {daily_limit,monthly_limit,daily_used,monthly_used,default_*}。"""
        return self._get(f"/ai/admin/quota/{user_id}")

    def admin_set_quota(
        self, user_id: str, daily_limit: Optional[int], monthly_limit: Optional[int]
    ) -> dict:
        """设某用户 日/月 上限(None=用全员默认 / 0=不限 / >0=上限)。"""
        return self._post(
            f"/ai/admin/quota/{user_id}",
            {"daily_limit": daily_limit, "monthly_limit": monthly_limit},
        )

    def admin_get_config(self) -> dict:
        """运行时配置(供应商/模型选择)+ env 默认 → {config:{…}, env_defaults:{…}}。"""
        return self._get("/ai/admin/config")

    def admin_set_config(self, key: str, value: str) -> dict:
        """设一项 供应商/模型 配置(如 vision_providers / chat_glm_model)。"""
        return self._post("/ai/admin/config", {"key": str(key or ""), "value": str(value or "")})

    def admin_key_status(self) -> dict:
        """各供应商 key 状态(**只回打码 ****后4位**, 绝无明文)→ {providers:{glm:'****1234',…}}。"""
        return self._get("/ai/admin/keys")

    def admin_set_key(self, provider: str, api_key: str) -> dict:
        """存某供应商 API key(走 HTTPS 只送服务器存; 网关不回显)。"""
        return self._post(
            "/ai/admin/key", {"provider": str(provider or ""), "api_key": str(api_key or "")}
        )

    def admin_usage(self, user_id: str) -> dict:
        """某用户今日各任务 + 日/月已用次数(给管理界面看)。"""
        return self._get(f"/ai/admin/usage/{user_id}")


def _quota_message(text: str) -> str:
    try:
        detail = (json.loads(text) or {}).get("detail") if text else ""
    except Exception:  # noqa: BLE001
        detail = ""
    return f"今日云端 AI 额度已用完，请明天再试或改用本地。{('（' + str(detail) + '）') if detail else ''}"


def gateway_vision_to_document(resp: dict, *, source_path: str = "") -> ExtractedDocument:
    """网关视觉结果 → doc_intelligence 的 ``ExtractedDocument``(接进既有代码流水线)。

    ★分工(owner 拍板): 云端 AI 只"读 + 判工种"; 配 Cost Code + 求和=总额 仍由**代码**做(下游
    receipt_classify/semantic_map/split_engine)。本适配器只搬 vendor/total/每行明细+金额, 不在
    这里算账。模型给的逐行 ``trade`` 暂随明细带回(供下游优先采用 AI 工种, 见后续接线)。
    """
    from .doc_intelligence.extract import (
        _NOISE_RE,
    )  # 退款追踪/会员价 等噪声行模式(与本地 OCR 同口径)

    result = (resp or {}).get("result") or resp or {}
    items: list[LineItem] = []
    for li in result.get("line_items") or []:
        if not isinstance(li, dict):
            continue
        desc = str(li.get("desc") or li.get("description") or "").strip()
        # 噪声行(MAX REFUND VALUE / PRO XTRA 会员价 等)不是采购明细 → 不计入。
        if not desc or _NOISE_RE.search(desc):
            continue
        # 带上 AI 逐行判的工种(中文): 下游 split_by_trade 优先用它配码(它语义比关键词强)。
        items.append(
            LineItem(
                description=desc,
                amount=_num(li.get("amount")),
                trade=str(li.get("trade") or "").strip(),
            )
        )
    receipts = [v for v in (_num(x) for x in (result.get("receipts") or [])) if v is not None]
    try:
        rc = result.get("receipt_count")
        receipt_count = int(rc) if rc not in (None, "") else (len(receipts) or None)
    except (TypeError, ValueError):
        receipt_count = len(receipts) or None
    return ExtractedDocument(
        doc_type=str(result.get("doc_type") or "采购小票").strip(),
        vendor=str(result.get("vendor") or "").strip(),
        project=str(result.get("project") or "").strip(),
        line_items=items,
        total=_num(result.get("total")),
        receipt_count=receipt_count,
        receipts=receipts,
        raw_text=str(result.get("note") or "").strip(),
        source_path=source_path,
    )


# ---- 配置存取(SettingsDAO; 本窗口自管的网关地址键) ----
# owner 部署: IP 访问 + 自签证书(不备案 → 长期自签)。默认指向 owner 服务器, 设置里可改。
DEFAULT_GATEWAY_URL = "https://124.223.205.189:8443"


def _gateway_ca_pem() -> Optional[str]:
    """钉死的网关自签证书 PEM(随包, 见 gateway_ca.py)。给 ssl cadata 用; 缺失则 None。"""
    try:
        from .gateway_ca import GATEWAY_CA_PEM

        return GATEWAY_CA_PEM or None
    except Exception:  # noqa: BLE001
        return None


def load_gateway_url(db) -> str:
    """网关地址: 设置里有就用设置, 否则用 owner 部署的默认服务器。"""
    if db is None:
        return DEFAULT_GATEWAY_URL
    try:
        from costflow.db import SettingsDAO

        return str(SettingsDAO(db).get(SETTING_GATEWAY_URL, "") or DEFAULT_GATEWAY_URL)
    except Exception:  # noqa: BLE001
        return DEFAULT_GATEWAY_URL


def save_gateway_url(db, url: str) -> None:
    if db is None:
        return
    from costflow.db import SettingsDAO

    SettingsDAO(db).set(SETTING_GATEWAY_URL, str(url or "").strip())


def build_gateway_client(
    db, token_provider: Optional[Callable[[], Optional[str]]] = None, **kwargs
) -> GatewayClient:
    """据本地配置(网关地址)+ token_provider 造客户端; 默认钉死自签证书。未登录 → 退回本地。"""
    kwargs.setdefault("ca_cert", _gateway_ca_pem())
    return GatewayClient(load_gateway_url(db), token_provider, **kwargs)


def gateway_advice(client, prompt: str) -> str:
    """(6) AI 管理建议: 调网关 ``/ai/chat`` 拿真建议(owner 2026-06-16 要真接入)。

    系统提示锁定"资深造价工程师 + 简洁专业中文"; 事实由 ``review_result.advice_prompt`` 组好
    (代码已算账, 模型只组织语言)。未登录 / 网关不可用 / 断网 / 额度满 / 出错 → 返回 ""
    (静默留空, 绝不阻断核对主流程; 上层据空判定"未生成")。
    """
    prompt = str(prompt or "").strip()
    if not prompt or client is None:
        return ""
    try:
        if not client.is_available():
            return ""
        resp = client.chat(
            [
                {
                    "role": "system",
                    "content": "你是资深建筑造价工程师，给简洁、专业、可执行的中文管理建议。",
                },
                {"role": "user", "content": prompt},
            ]
        )
    except Exception:  # noqa: BLE001 — 断网/未登录/额度满 → 静默留空, 不影响核对主流程
        return ""
    return str((resp or {}).get("reply") or "").strip()
