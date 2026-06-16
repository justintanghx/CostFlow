"""大改造III F·req1/5: 客户端→AI网关 调用层(假传输, 不需真网关)。

验: 带 Bearer token 调对端点 / 401·429·没网关·没登录 的类型化错误与优雅降级 / 视觉结果→ExtractedDocument。
"""

import json
import unittest

from costflow.services.cloud_ai import (
    GatewayAuthError,
    GatewayClient,
    GatewayQuotaError,
    GatewayUnavailable,
    gateway_advice,
    gateway_vision_to_document,
)


class FakeTransport:
    """记录请求 + 回固定 (status, text)。签名同 GatewayClient 的 transport 注入点。"""

    def __init__(self, status=200, text="{}"):
        self.status = status
        self.text = text
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        return self.status, self.text


class GatewayClientTest(unittest.TestCase):
    def test_vision_sends_bearer_and_returns_json(self):
        payload = {
            "result": {"vendor": "Home Depot", "total": 945.18, "line_items": []},
            "providers_used": ["glm"],
            "cached": False,
        }
        t = FakeTransport(200, json.dumps(payload))
        c = GatewayClient("https://gw.example", lambda: "tok123", transport=t)
        resp = c.vision(b"\x89PNGfake")
        self.assertEqual(resp["result"]["vendor"], "Home Depot")
        method, url, headers, _body = t.calls[0]
        self.assertEqual(method, "POST")
        self.assertTrue(url.endswith("/ai/vision"))
        self.assertEqual(headers.get("Authorization"), "Bearer tok123")

    def test_translate_and_chat_hit_right_paths(self):
        t = FakeTransport(200, json.dumps({"translated": "你好", "provider": "tencent"}))
        c = GatewayClient("https://gw.example", lambda: "tok", transport=t)
        out = c.translate("hello", "zh")
        self.assertEqual(out["translated"], "你好")
        self.assertTrue(t.calls[-1][1].endswith("/ai/translate"))
        c.chat([{"role": "user", "content": "hi"}])
        self.assertTrue(t.calls[-1][1].endswith("/ai/chat"))

    def test_401_raises_auth_error(self):
        t = FakeTransport(401, '{"detail":"token rejected"}')
        c = GatewayClient("https://gw.example", lambda: "tok", transport=t)
        with self.assertRaises(GatewayAuthError):
            c.translate("x")

    def test_429_raises_quota_error_with_message(self):
        t = FakeTransport(429, '{"detail":"daily vision quota exceeded (101/100)"}')
        c = GatewayClient("https://gw.example", lambda: "tok", transport=t)
        with self.assertRaises(GatewayQuotaError) as cm:
            c.vision(b"x")
        self.assertIn("额度", str(cm.exception))

    def test_no_url_unavailable_and_not_available(self):
        c = GatewayClient("", lambda: "tok")
        self.assertFalse(c.is_available())
        with self.assertRaises(GatewayUnavailable):
            c.translate("x")

    def test_no_token_not_available_and_auth_error(self):
        c = GatewayClient("https://gw.example", lambda: None, transport=FakeTransport())
        self.assertFalse(c.is_available())  # 没登录 → 不可用 → 调用方退回本地
        with self.assertRaises(GatewayAuthError):
            c.translate("x")

    def test_available_when_url_and_token(self):
        c = GatewayClient("https://gw.example", lambda: "tok", transport=FakeTransport())
        self.assertTrue(c.is_available())

    def test_token_provider_raising_is_treated_as_logged_out(self):
        def boom():
            raise RuntimeError("session blew up")

        c = GatewayClient("https://gw.example", boom, transport=FakeTransport())
        self.assertFalse(c.is_available())  # 取 token 抛错也按未登录, 绝不崩


class VisionAdapterTest(unittest.TestCase):
    def test_maps_vendor_total_items_and_filters_empty(self):
        resp = {
            "result": {
                "vendor": "Home Depot",
                "total": "945.18",
                "line_items": [
                    {"desc": "BREAKER 20A", "amount": 12.5},
                    {"description": "PVC PIPE", "amount": "8.0"},
                    {"desc": "", "amount": 1.0},  # 空描述 → 丢
                    "not-a-dict",  # 脏数据 → 丢
                ],
                "note": "卷边处看不清",
            }
        }
        doc = gateway_vision_to_document(resp, source_path="x.png")
        self.assertEqual(doc.vendor, "Home Depot")
        self.assertEqual(doc.total, 945.18)
        self.assertEqual(doc.doc_type, "采购小票")  # 缺 doc_type → 缺省采购小票(中文)
        self.assertEqual(doc.source_path, "x.png")
        self.assertEqual([li.description for li in doc.line_items], ["BREAKER 20A", "PVC PIPE"])
        self.assertEqual(doc.line_items[1].amount, 8.0)
        self.assertEqual(doc.raw_text, "卷边处看不清")

    def test_accepts_result_at_top_level(self):
        # 防御: 万一网关直接回 result(无外层包裹)也能解析。
        doc = gateway_vision_to_document({"vendor": "X", "total": 10, "line_items": []})
        self.assertEqual(doc.vendor, "X")
        self.assertEqual(doc.total, 10.0)

    def test_filters_noise_lines(self):
        # 零售小票的退款追踪/会员价行不是采购明细 → 不计入(与本地 OCR 同口径)。
        resp = {
            "result": {
                "vendor": "Home Depot",
                "total": 945.18,
                "line_items": [
                    {"desc": "OUTLET 10PK", "amount": 52.96},
                    {"desc": "MAX REFUND VALUE $16.24", "amount": -3.72},
                    {"desc": "PRO XTRA PREFERRED Pricing", "amount": -8.33},
                    {"desc": "GFCI 4PK", "amount": 59.98},
                ],
            }
        }
        doc = gateway_vision_to_document(resp)
        descs = [li.description for li in doc.line_items]
        self.assertEqual(descs, ["OUTLET 10PK", "GFCI 4PK"])
        self.assertFalse(any("REFUND" in d or "XTRA" in d for d in descs))

    def test_carries_ai_trade_per_line(self):
        # AI 逐行判的工种(中文)随明细带回 → 下游 split_by_trade 优先用它配码。
        resp = {
            "result": {
                "vendor": "HD",
                "total": 60.0,
                "line_items": [{"desc": "OUTLET", "amount": 52.96, "trade": "电气"}],
            }
        }
        doc = gateway_vision_to_document(resp)
        self.assertEqual(doc.line_items[0].trade, "电气")

    def test_carries_receipt_count_type_project(self):
        # ★(7) 识别小票数量 + 每张金额 + 文件类型 + 项目 随结果带回(照妖镜)。
        resp = {
            "result": {
                "doc_type": "采购小票",
                "vendor": "HD",
                "project": "560 Madrone",
                "total": 945.18,
                "receipt_count": 14,
                "receipts": [49.97, "143.58", 199.94],  # 含字符串数字 → 归一
                "line_items": [],
            }
        }
        doc = gateway_vision_to_document(resp)
        self.assertEqual(doc.doc_type, "采购小票")
        self.assertEqual(doc.project, "560 Madrone")
        self.assertEqual(doc.receipt_count, 14)
        self.assertEqual(doc.receipts, [49.97, 143.58, 199.94])

    def test_receipt_count_defaults_to_len(self):
        doc = gateway_vision_to_document({"result": {"vendor": "X", "receipts": [10.0, 20.0]}})
        self.assertEqual(doc.receipt_count, 2)


class GatewayTlsHealthUrlTest(unittest.TestCase):
    """网关上线接入: 探活(免 token) + 钉死自签证书 + owner 默认地址。"""

    def test_health_true_token_free(self):
        tr = FakeTransport(200, '{"ok":true}')
        c = GatewayClient("https://x:8443", token_provider=lambda: None, transport=tr)
        self.assertTrue(c.health())  # 未登录也能探活
        _m, _u, headers, _b = tr.calls[-1]
        self.assertNotIn("Authorization", headers)  # health 不带 token 头

    def test_health_false_when_unreachable(self):
        def boom(method, url, headers, body):
            raise GatewayUnavailable("down")

        self.assertFalse(GatewayClient("https://x:8443", transport=boom).health())

    def test_health_false_when_no_url(self):
        self.assertFalse(GatewayClient("", transport=FakeTransport()).health())

    def test_constructor_stores_ca_cert(self):
        c = GatewayClient("https://x:8443", ca_cert="/path/ca.pem")
        self.assertEqual(c._ca_cert, "/path/ca.pem")

    def test_build_defaults_owner_url_and_pinned_cert(self):
        from costflow.services.cloud_ai import (
            DEFAULT_GATEWAY_URL,
            _gateway_ca_pem,
            build_gateway_client,
        )

        c = build_gateway_client(None)
        self.assertEqual(c._url, DEFAULT_GATEWAY_URL)  # 缺省指 owner 服务器
        self.assertIn("BEGIN CERTIFICATE", _gateway_ca_pem() or "")  # 自签证书 PEM 随包
        self.assertEqual(c._ca_cert, _gateway_ca_pem())  # 默认钉死它


class GatewayAdviceTest(unittest.TestCase):
    """(6) AI 管理建议: 接网关 /ai/chat; 未登录/出错 → 静默留空(不阻断核对)。"""

    def test_returns_reply_when_available(self):
        t = FakeTransport(200, json.dumps({"reply": "建议：核对合同台账。", "provider": "glm"}))
        c = GatewayClient("https://gw.example", lambda: "tok", transport=t)
        self.assertEqual(gateway_advice(c, "事实…"), "建议：核对合同台账。")
        self.assertTrue(t.calls[-1][1].endswith("/ai/chat"))

    def test_blank_when_not_logged_in(self):
        c = GatewayClient("https://gw.example", lambda: None, transport=FakeTransport())
        self.assertEqual(gateway_advice(c, "事实…"), "")  # 没 token → 不可用 → 空

    def test_blank_on_error(self):
        t = FakeTransport(500, '{"detail":"boom"}')
        c = GatewayClient("https://gw.example", lambda: "tok", transport=t)
        self.assertEqual(gateway_advice(c, "事实…"), "")  # 网关炸 → 吞掉 → 空

    def test_blank_on_empty_prompt_or_no_client(self):
        self.assertEqual(gateway_advice(None, "x"), "")
        c = GatewayClient("https://gw.example", lambda: "tok", transport=FakeTransport())
        self.assertEqual(gateway_advice(c, "  "), "")  # 空提示 → 不调网关


if __name__ == "__main__":
    unittest.main()
