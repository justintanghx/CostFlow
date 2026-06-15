"""大改造III F·req1: 云视觉"眼睛"(直连 owner key / 走网关)+ extract 接入(图片优先云视觉、失败退本地)。

全部用假 poster/假 client/假 OCR, 不打真网络、不写 keyring。
"""

import json
import os
import tempfile
import unittest
from unittest import mock

from costflow.services.doc_intelligence import extract_document
from costflow.services.doc_intelligence.vision_eye import (
    DirectVisionEye,
    GatewayVisionEye,
    _parse_vision_content,
    select_vision_eye,
)

_GLM_REPLY = {
    "choices": [
        {
            "message": {
                "content": json.dumps(
                    {
                        "vendor": "Home Depot",
                        "total": 945.18,
                        "line_items": [
                            {"desc": "20A BREAKER", "amount": 12.5, "trade": "电气"},
                            {"desc": "PVC PIPE", "amount": 8.0, "trade": "水暖"},
                        ],
                        "by_trade": {"电气": 12.5, "水暖": 8.0},
                        "note": "",
                    }
                )
            }
        }
    ]
}


def _tmp_png(data=b"\x89PNG\r\n\x1a\nfake") -> str:
    f = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    f.write(data)
    f.close()
    return f.name


class DirectVisionEyeTest(unittest.TestCase):
    def test_available_only_with_key(self):
        self.assertTrue(DirectVisionEye("k").is_available())
        self.assertFalse(DirectVisionEye("").is_available())
        self.assertFalse(DirectVisionEye(None).is_available())

    def test_read_document_parses_glm_reply(self):
        captured = {}

        def poster(url, payload, headers, timeout):
            captured["url"] = url
            captured["headers"] = headers
            captured["img"] = payload["messages"][0]["content"][1]["image_url"]["url"]
            return _GLM_REPLY

        path = _tmp_png()
        try:
            eye = DirectVisionEye("secret", poster=poster)
            doc = eye.read_document(path)
        finally:
            os.remove(path)
        self.assertEqual(doc.vendor, "Home Depot")
        self.assertEqual(doc.total, 945.18)
        self.assertEqual([li.description for li in doc.line_items], ["20A BREAKER", "PVC PIPE"])
        self.assertEqual(captured["headers"].get("Authorization"), "Bearer secret")
        self.assertIn("bigmodel.cn", captured["url"])
        # ★GLM 要纯 base64(无 data: 前缀)
        self.assertFalse(captured["img"].startswith("data:"))

    def test_payload_sets_max_tokens(self):
        captured = {}

        def poster(url, payload, headers, timeout):
            captured["payload"] = payload
            return _GLM_REPLY

        path = _tmp_png()
        try:
            DirectVisionEye("k", poster=poster).read_document(path)
        finally:
            os.remove(path)
        # glm-4v-flash 输出上限 1024(不设会被默认截断 / 设 4096 报 400)。
        self.assertEqual(captured["payload"].get("max_tokens"), 1024)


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
    def test_off_returns_none(self):
        with mock.patch(
            "costflow.services.doc_intelligence.vision_eye.load_vision_source", return_value="off"
        ):
            self.assertIsNone(select_vision_eye(None))

    def test_direct_picks_direct_eye_when_key(self):
        with (
            mock.patch(
                "costflow.services.doc_intelligence.vision_eye.load_vision_source",
                return_value="direct",
            ),
            mock.patch("costflow.services.ai.load_api_key", return_value="zk"),
        ):
            eye = select_vision_eye(None)
        self.assertIsInstance(eye, DirectVisionEye)

    def test_direct_without_key_returns_none(self):
        with (
            mock.patch(
                "costflow.services.doc_intelligence.vision_eye.load_vision_source",
                return_value="direct",
            ),
            mock.patch("costflow.services.ai.load_api_key", return_value=None),
        ):
            self.assertIsNone(select_vision_eye(None))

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

    def test_auto_falls_back_to_direct_when_gateway_down(self):
        with (
            mock.patch(
                "costflow.services.doc_intelligence.vision_eye.load_vision_source",
                return_value="auto",
            ),
            mock.patch(
                "costflow.services.cloud_ai.build_gateway_client",
                return_value=_FakeGatewayClient(False),
            ),
            mock.patch("costflow.services.ai.load_api_key", return_value="zk"),
        ):
            eye = select_vision_eye(None)
        self.assertIsInstance(eye, DirectVisionEye)


class _FakeEye:
    def __init__(self, doc=None, boom=False):
        self._doc = doc
        self._boom = boom

    def is_available(self):
        return True

    def read_document(self, path):
        if self._boom:
            raise RuntimeError("vision API down")
        return self._doc


class _FakeOcr:
    """假本地 OCR: ocr_image(path) -> 带 .text 的对象。"""

    def ocr_image(self, path):
        return type("R", (), {"text": "Local OCR fallback text TOTAL 5.00"})()


class ExtractWithVisionEyeTest(unittest.TestCase):
    def test_image_prefers_vision_eye(self):
        from costflow.services.doc_intelligence.schema import ExtractedDocument

        path = _tmp_png()
        eye = _FakeEye(ExtractedDocument(vendor="VisionVendor", total=99.0))
        try:
            res = extract_document(path, ocr_provider=_FakeOcr(), vision_eye=eye)
        finally:
            os.remove(path)
        self.assertIsNotNone(res.document)
        self.assertEqual(res.document.vendor, "VisionVendor")  # 用了云视觉, 没走 OCR

    def test_vision_failure_falls_back_to_ocr(self):
        path = _tmp_png()
        try:
            res = extract_document(path, ocr_provider=_FakeOcr(), vision_eye=_FakeEye(boom=True))
        finally:
            os.remove(path)
        self.assertIsNotNone(res.document)
        # 退回本地 OCR → 文档来自 OCR 文本(规则抽取出 total 5.0)
        self.assertEqual(res.document.total, 5.0)


if __name__ == "__main__":
    unittest.main()
