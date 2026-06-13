"""大改造III F-M0c: AI 对话框(结构化数据问答) + model_caller(provider 包装)。provider 注入/mock。"""

import unittest

from costflow.services.ai_chat import answer, build_facts_context, build_messages


class _FakeProvider:
    def __init__(self, reply="好的", record=None):
        self._reply = reply
        self._record = record

    def analyze(self, messages):
        if self._record is not None:
            self._record.append(messages)
        return self._reply


class FactsContextTest(unittest.TestCase):
    def test_dict_to_json(self):
        text = build_facts_context({"动态成本": 1000, "预算": 1200})
        self.assertIn("动态成本", text)
        self.assertIn("1200", text)

    def test_string_passthrough(self):
        self.assertEqual(build_facts_context("现成事实"), "现成事实")

    def test_none_empty(self):
        self.assertEqual(build_facts_context(None), "")

    def test_truncates_long(self):
        text = build_facts_context("x" * 20000)
        self.assertLess(len(text), 13000)
        self.assertIn("截断", text)


class MessagesTest(unittest.TestCase):
    def test_system_facts_and_question(self):
        msgs = build_messages("总额多少？", {"total": 500})
        self.assertEqual(msgs[0]["role"], "system")
        self.assertIn("不要自己重新计算", msgs[0]["content"])
        self.assertTrue(any("500" in m["content"] for m in msgs if m["role"] == "system"))
        self.assertEqual(msgs[-1], {"role": "user", "content": "总额多少？"})

    def test_history_included(self):
        msgs = build_messages(
            "再问",
            {"a": 1},
            history=[{"role": "user", "content": "前问"}, {"role": "assistant", "content": "前答"}],
        )
        roles = [m["role"] for m in msgs]
        self.assertIn("assistant", roles)


class AnswerTest(unittest.TestCase):
    def test_answer_via_provider(self):
        rec = []
        p = _FakeProvider(reply="动态成本是 1000。", record=rec)
        # local_first=False: 显式测「走 provider」这条路(F-M7 本地速答已在 test_local_query_kb 覆盖)。
        out = answer("动态成本多少？", {"动态成本": 1000}, provider=p, local_first=False)
        self.assertEqual(out, "动态成本是 1000。")
        # 事实进了消息。
        flat = " ".join(m["content"] for m in rec[0])
        self.assertIn("1000", flat)

    def test_no_provider_degrades(self):
        out = answer("x", {"a": 1})
        self.assertIn("未启用", out)

    def test_provider_exception_degrades(self):
        class Boom:
            def analyze(self, messages):
                raise RuntimeError("connection refused")

        out = answer("x", {"a": 1}, provider=Boom())
        self.assertIn("失败", out)
        self.assertIn("Ollama", out)


class ModelCallerTest(unittest.TestCase):
    def test_text_message(self):
        from costflow.services.local_ai import make_model_caller

        rec = []
        caller = make_model_caller(_FakeProvider(reply="JSON", record=rec))
        out = caller("抽取这段", None)
        self.assertEqual(out, "JSON")
        self.assertEqual(rec[0][0]["content"], "抽取这段")

    def test_image_message_builds_vision_content(self):
        import base64
        import tempfile

        from costflow.services.local_ai import make_model_caller

        with tempfile.NamedTemporaryFile("wb", suffix=".png", delete=False) as f:
            f.write(b"\x89PNG\r\n\x1a\nfakebytes")
            path = f.name
        rec = []
        caller = make_model_caller(_FakeProvider(reply="{}", record=rec))
        caller("看图", path)
        content = rec[0][0]["content"]
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(content[1]["type"], "image_url")
        uri = content[1]["image_url"]["url"]
        self.assertTrue(uri.startswith("data:image/png;base64,"))
        # base64 部分可解码。
        b64 = uri.split(",", 1)[1]
        self.assertEqual(base64.b64decode(b64)[:4], b"\x89PNG")


if __name__ == "__main__":
    unittest.main()
