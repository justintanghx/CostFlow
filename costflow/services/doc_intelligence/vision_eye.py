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
from typing import Callable, Optional

from ..cloud_ai import gateway_vision_to_document
from .extract import _extract_json_object
from .schema import ExtractedDocument

# 智谱 GLM-4V(OpenAI 兼容端点)。★GLM 的 image_url.url 要**纯 base64**(无 data: 前缀), 与 Qwen 不同(实测)。
GLM_ENDPOINT = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
GLM_VISION_MODEL = "glm-4v-flash"  # 免费多模态; owner 可在设置改

# 小票结构化抽取提示词(与网关 providers.VISION_PROMPT 同口径: 只输出 JSON, 含逐行工种)。
VISION_PROMPT = (
    "你是工程造价助手。这是一张采购小票/发票。仔细看图读出票面, 只输出 JSON(不要解释文字):\n"
    '{"vendor":"收款单位","total":票面总额数字,'
    '"line_items":[{"desc":"商品原文","amount":金额数字,"trade":"工种"}],'
    '"by_trade":{"工种":该工种金额合计},"note":"读不清/不确定处"}\n'
    "工种从这些选: 电气/水暖/瓷砖/油漆涂料/砌体/木作框架/抹灰/屋面/保温/门窗/五金杂项/非材料(水工具袋)/不确定。\n"
    "要求: 金额准确; 各 amount 之和应≈total(差额=税费); 看不清就在 note 说明, 别瞎编。"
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
        parsed = _extract_json_object(content)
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
    if db is None:
        return "off"
    try:
        from costflow.db import SettingsDAO

        return str(SettingsDAO(db).get(SETTING_VISION_SOURCE, "off") or "off")
    except Exception:  # noqa: BLE001
        return "off"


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
