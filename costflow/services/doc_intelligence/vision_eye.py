"""云视觉"眼睛"(大改造III F·req1; 2026-06-24 瘦身)。

2026-06-24 大改造: 删 ``DirectVisionEye``(owner 自测直连智谱, 依赖已退役的 ``services.ai`` key
存取)。只保留走 AI 网关的 ``GatewayVisionEye``(团队分发: key 在服务器 env、每日限额、多供应商
切换)。截断抢救 ``_parse_vision_content`` 保留(glm-4v-flash 输出上限 1024 token, 长票会截)。
新「云端 AI 造价分析」读附件见 ``services.ai_cost_analysis``(自带 prompt)。
"""

from __future__ import annotations

import json
import re

from ..cloud_ai import gateway_vision_to_document
from .extract import _extract_json_object
from .schema import ExtractedDocument

# 截断抢救用: 匹配一条完整明细对象 {"desc":...,"amount":...,"trade":...}(无嵌套花括号)。
_LINE_ITEM_RE = re.compile(r'\{[^{}]*?"amount"\s*:[^{}]*?\}')
_VENDOR_RE = re.compile(r'"vendor"\s*:\s*"([^"]*)"')
_TOTAL_RE = re.compile(r'"total"\s*:\s*"?\$?\s*([\d,]+(?:\.\d+)?)')


def _parse_vision_content(content: str) -> dict:
    """解析 GLM 视觉返回 JSON; **容忍截断**(glm-4v-flash 输出上限 1024 token, 长票会截)。

    完整能解析就整解析; 截断了(JSON 不闭合)就抢救: vendor/total(在头部, 总在)+ 截断前每条
    完整明细对象。这样长票也能给出"总额 + 已读到的明细", 余下进"待核对余额"行, 不返回空。
    """
    obj = _extract_json_object(content)
    if obj.get("line_items") or obj.get("total") is not None or obj.get("vendor"):
        return obj
    text = content or ""
    out: dict = {}
    mv = _VENDOR_RE.search(text)
    if mv:
        out["vendor"] = mv.group(1)
    mt = _TOTAL_RE.search(text)
    if mt:
        out["total"] = mt.group(1)
    items = []
    for m in _LINE_ITEM_RE.finditer(text):
        try:
            items.append(json.loads(m.group(0)))
        except (ValueError, TypeError):
            pass
    if items:
        out["line_items"] = items
    return out


# SettingsDAO 键: 云视觉来源(off/gateway/auto)。缺省 auto = 登录走网关, 否则无云视觉。
SETTING_VISION_SOURCE = "ai.vision_source"


class GatewayVisionEye:
    """团队分发: 走 AI 网关(cloud_ai.GatewayClient, 带登录 token; key 在服务器)。"""

    def __init__(self, client):
        self._client = client

    def is_available(self) -> bool:
        return bool(self._client) and self._client.is_available()

    def read_document(self, image_path: str) -> ExtractedDocument:
        with open(image_path, "rb") as f:
            data = f.read()
        resp = self._client.vision(data)
        return gateway_vision_to_document(resp, source_path=image_path)


# ---- 配置存取 ----
def load_vision_source(db) -> str:
    """读小票用哪只眼睛。缺省 **auto** = 登录→走网关, 否则→None(无云视觉)。"""
    if db is None:
        return "auto"
    try:
        from costflow.db import SettingsDAO

        return str(SettingsDAO(db).get(SETTING_VISION_SOURCE, "auto") or "auto")
    except Exception:  # noqa: BLE001
        return "auto"


def save_vision_source(db, source: str) -> None:
    if db is None:
        return
    from costflow.db import SettingsDAO

    val = str(source or "off").strip().lower()
    if val not in ("off", "gateway", "auto"):
        val = "off"
    SettingsDAO(db).set(SETTING_VISION_SOURCE, val)


def select_vision_eye(db, *, token_provider=None):
    """据本地配置选云视觉眼睛(只走网关); 选不出/不可用 → None(调用方退回本地)。"""
    mode = load_vision_source(db)
    if mode == "off":
        return None
    if mode in ("gateway", "auto"):
        from costflow.services.cloud_ai import build_gateway_client

        eye = GatewayVisionEye(build_gateway_client(db, token_provider))
        if eye.is_available():
            return eye
    return None
