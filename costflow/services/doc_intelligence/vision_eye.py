"""云视觉"眼睛"(大改造III F·req1): 读小票/发票照片 → ``ExtractedDocument``。

owner 拍板: 读小票用**云端 AI 视觉**比本地 OCR 准(卷边/拍歪的照片本地 OCR 不稳)。两种来源、同一接口、
同一返回, 下游(配 Cost Code + 求和=总额)代码完全一样:

  * **DirectVisionEye** —— 用 **owner 自己的 key**(存本机 keyring, **单人测试用**; 不塞进分发的软件、
    不进客户端二进制), 直连智谱 GLM-4V-Flash(免费)。让 owner"今天就能看效果"。
  * **GatewayVisionEye** —— 走 AI 网关(`cloud_ai.GatewayClient`), 给团队分发用(key 在服务器 env、
    每日限额、多供应商切换)。

两者都 → `gateway_vision_to_document` → 既有 receipt_classify/semantic_map/split_engine 流水线。
★铁律不变: 云端只"读字 + 判工种"; 求和=总额、配 Cost Code 由**代码**做。

`select_vision_eye(db, token_provider)`: 据本地配置(`ai.vision_source`)选眼睛 ——
  off → None(用本地 OCR); gateway → 走网关; direct → 走 owner key; auto → 网关优先, 否则 direct。
选不出(没配/不可用)→ None → 调用方(extract_document)自动退回本地 OCR, **绝不崩**。
"""

from __future__ import annotations

import base64
import json
import re
from typing import Callable, Optional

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

# 智谱 GLM-4V(OpenAI 兼容端点)。★GLM 的 image_url.url 要**纯 base64**(无 data: 前缀), 与 Qwen 不同(实测)。
GLM_ENDPOINT = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
GLM_VISION_MODEL = "glm-4v-flash"  # 免费多模态; owner 可在设置改

# 小票结构化抽取提示词(与网关 providers.VISION_PROMPT 同口径: 只输出 JSON, 含逐行工种)。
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

# SettingsDAO 键: 云视觉来源(off/direct/gateway/auto)。缺省 off = 维持本地 OCR, 零回归。
SETTING_VISION_SOURCE = "ai.vision_source"
# owner 自测 key 在 keyring 的 provider 名(复用 services.ai 的 store/load_api_key)。
ZHIPU_KEY_NAME = "zhipu"


def _default_poster(url: str, payload: dict, headers: dict, timeout: int) -> dict:
    """默认 HTTP POST(复用 services.ai 的 _post_json: 含云端走系统代理/本地绕代理逻辑)。"""
    from costflow.services.ai import _post_json

    return _post_json(url, payload, headers, timeout)


def _read_b64(image_path: str) -> str:
    with open(image_path, "rb") as f:
        return base64.b64encode(f.read()).decode("ascii")


class DirectVisionEye:
    """owner 自测: 直连智谱 GLM-4V(key 存本机 keyring)。``poster`` 可注入便于单测。"""

    def __init__(
        self,
        api_key: Optional[str],
        *,
        model: str = GLM_VISION_MODEL,
        endpoint: str = GLM_ENDPOINT,
        poster: Optional[Callable[[str, dict, dict, int], dict]] = None,
        timeout: int = 60,
    ):
        self._key = str(api_key or "")
        self._model = model
        self._endpoint = endpoint
        self._poster = poster or _default_poster
        self._timeout = timeout

    def is_available(self) -> bool:
        return bool(self._key)

    def read_document(self, image_path: str) -> ExtractedDocument:
        payload = {
            "model": self._model,
            "stream": False,
            # glm-4v-flash 输出上限 = 1024 token(实测 4096 报 400)。长票仍可能截断, 故下面
            # 用 _parse_vision_content 抢救 vendor/total + 截断前的完整明细(不返回空)。
            "max_tokens": 1024,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": VISION_PROMPT},
                        # GLM-4V: image_url.url = 纯 base64(无 data: 前缀)。
                        {"type": "image_url", "image_url": {"url": _read_b64(image_path)}},
                    ],
                }
            ],
        }
        resp = self._poster(
            self._endpoint, payload, {"Authorization": f"Bearer {self._key}"}, self._timeout
        )
        content = (((resp or {}).get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        parsed = _parse_vision_content(content)
        return gateway_vision_to_document({"result": parsed}, source_path=image_path)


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
    """读小票用哪只眼睛。缺省 **auto** = 全自动、无需开关(owner 2026-06-15): 登录→走网关(团队中心
    key), 否则→本机直连(zhipu key, 若配)→本地 OCR。没设置项的旧库也走 auto。"""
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
    if val not in ("off", "direct", "gateway", "auto"):
        val = "off"
    SettingsDAO(db).set(SETTING_VISION_SOURCE, val)


def select_vision_eye(db, *, token_provider=None):
    """据本地配置选云视觉眼睛; 选不出/不可用 → None(调用方退回本地 OCR)。"""
    mode = load_vision_source(db)
    if mode == "off":
        return None
    if mode in ("gateway", "auto"):
        from costflow.services.cloud_ai import build_gateway_client

        eye = GatewayVisionEye(build_gateway_client(db, token_provider))
        if eye.is_available():
            return eye
        if mode == "gateway":
            return None  # 指定网关但没就绪 → 退回本地(不偷偷走 direct)
    if mode in ("direct", "auto"):
        from costflow.services.ai import load_api_key

        eye = DirectVisionEye(load_api_key(ZHIPU_KEY_NAME))
        if eye.is_available():
            return eye
    return None
