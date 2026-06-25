"""云视觉"眼睛"(只走 AI 网关)的客户端测试 + glm-4v 截断 JSON 抢救。

AI 大清洗(2026-06-24): ``DirectVisionEye``(owner 直连智谱)及 ``extract_document``
图片分流已退役, 故对应用例删除; 仅保留 ``GatewayVisionEye`` + ``_parse_vision_content``
+ ``select_vision_eye`` 的网关路径。全部用假 client, 不打真网络。
"""

import os
import tempfile
import unittest
from unittest import mock

from costflow.services.doc_intelligence.vision_eye import (
    GatewayVisionEye,
    _parse_vision_content,
    select_vision_eye,
)


def _tmp_png(data=b"\x89PNG\r\n\x1a\nfake") -> str:
    f = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    f.write(data)
    f.close()
    return f.name


class ParseVisionContentTest(unittest.TestCase):
    def test_full_json_parses(self):
        content = (
            '```json\n{"vendor":"HD","total":"$945.18",'
            '"line_items":[{"desc":"OUTLET","amount":52.96,"trade":"电气"}]}\n```'
        )
        obj = _parse_vision_content(content)
        self.assertEqual(obj["vendor"], "HD")
        self.assertEqual(len(obj["line_items"]), 1)

    def test_truncated_json_salvaged(self):
        # 长票被 1024 token 截断: 顶层 JSON 不闭合, 第 3 条明细中途切断。
        content = (
            '{"vendor":"THE HOME DEPOT","total":"$945.18","line_items":['
            '{"desc":"OUTLET","amount":52.96,"trade":"电气"},'
            '{"desc":"GFCI","amount":59.98,"trade":"电气"},'
            '{"desc":"DIMMER","amount":'
        )
        obj = _parse_vision_content(content)
        self.assertEqual(obj.get("vendor"), "THE HOME DEPOT")
        self.assertEqual(obj.get("total"), "945.18")  # 总额在头部, 截断也抢救得到
        # 截断前 2 条完整明细抢救出来, 不完整的第 3 条丢弃。
        items = obj.get("line_items") or []
        self.assertEqual(len(items), 2)
        self.assertEqual({i["desc"] for i in items}, {"OUTLET", "GFCI"})


class _FakeGatewayClient:
    def __init__(self, available=True):
        self._a = available

    def is_available(self):
        return self._a

    def vision(self, image_bytes):
        return {"result": {"vendor": "Lowes", "total": 50.0, "line_items": []}}


class GatewayVisionEyeTest(unittest.TestCase):
    def test_available_follows_client(self):
        self.assertTrue(GatewayVisionEye(_FakeGatewayClient(True)).is_available())
        self.assertFalse(GatewayVisionEye(_FakeGatewayClient(False)).is_available())
        self.assertFalse(GatewayVisionEye(None).is_available())

    def test_read_document_via_client(self):
        path = _tmp_png()
        try:
            doc = GatewayVisionEye(_FakeGatewayClient()).read_document(path)
        finally:
            os.remove(path)
        self.assertEqual(doc.vendor, "Lowes")
        self.assertEqual(doc.total, 50.0)


class SelectVisionEyeTest(unittest.TestCase):
    """AI 大清洗后只剩网关路径: off → None; gateway/auto → 可用才返回 GatewayVisionEye。"""

    def test_off_returns_none(self):
        with mock.patch(
            "costflow.services.doc_intelligence.vision_eye.load_vision_source", return_value="off"
        ):
            self.assertIsNone(select_vision_eye(None))

    def test_gateway_picks_eye_when_available(self):
        with (
            mock.patch(
                "costflow.services.doc_intelligence.vision_eye.load_vision_source",
                return_value="gateway",
            ),
            mock.patch(
                "costflow.services.cloud_ai.build_gateway_client",
                return_value=_FakeGatewayClient(True),
            ),
        ):
            eye = select_vision_eye(None)
        self.assertIsInstance(eye, GatewayVisionEye)

    def test_gateway_unavailable_returns_none(self):
        with (
            mock.patch(
                "costflow.services.doc_intelligence.vision_eye.load_vision_source",
                return_value="gateway",
            ),
            mock.patch(
                "costflow.services.cloud_ai.build_gateway_client",
                return_value=_FakeGatewayClient(False),
            ),
        ):
            self.assertIsNone(select_vision_eye(None))

    def test_auto_returns_none_when_gateway_down(self):
        with (
            mock.patch(
                "costflow.services.doc_intelligence.vision_eye.load_vision_source",
                return_value="auto",
            ),
            mock.patch(
                "costflow.services.cloud_ai.build_gateway_client",
                return_value=_FakeGatewayClient(False),
            ),
        ):
            self.assertIsNone(select_vision_eye(None))


if __name__ == "__main__":
    unittest.main()
