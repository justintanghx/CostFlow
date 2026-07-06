"""大改造III F·本地翻译: 造价词表(精确命中/术语注入) + Hy-MT2 本地 provider(mock Ollama, 不需真模型)。"""

import unittest
from unittest import mock

import pytest

from costflow.services import construction_glossary as gl
from costflow.services import translate

pytestmark = pytest.mark.io


class GlossaryTest(unittest.TestCase):
    def test_exact_en_to_zh_ci_and_spaces(self):
        self.assertEqual(gl.lookup_exact("mortar", to_zh=True), "砂浆")
        self.assertEqual(gl.lookup_exact("  MORTAR ", to_zh=True), "砂浆")  # 大小写 + 多余空格
        self.assertIsNone(gl.lookup_exact("xyzzy nonsense", to_zh=True))

    def test_exact_zh_to_en(self):
        self.assertEqual(gl.lookup_exact("变更单", to_zh=False), "change order")
        self.assertEqual(gl.lookup_exact("砂浆", to_zh=False), "mortar")

    def test_hint_pins_mortar(self):
        hint = gl.glossary_hint("VERSABOND BONDING MORTAR WHITE 50LB", to_zh=True)
        self.assertIn("砂浆", hint)  # mortar→砂浆 命中
        self.assertIn("mortar", hint.lower())

    def test_hint_word_boundary_no_partial(self):
        # "stud" 不该在 "student" 里命中(词边界); 但 "lumber" 该命中。
        self.assertNotIn("stud=", gl.glossary_hint("student housing project", to_zh=True))
        self.assertIn("木材", gl.glossary_hint("rough lumber delivery", to_zh=True))

    def test_hint_longest_first(self):
        # "rough plumbing" 该作为整体命中(给排水粗装), 而非只命中 "plumbing"。
        hint = gl.glossary_hint("rough plumbing rough-in", to_zh=True)
        self.assertIn("给排水粗装", hint)


def _fake_post(content):
    def post(url, payload, headers=None, timeout=None):
        post.url = url
        post.payload = payload
        return {"message": {"content": content}}

    return post


class LocalProviderTest(unittest.TestCase):
    def test_exact_hit_skips_model(self):
        with mock.patch("costflow.services.ai._post_json") as m:
            out = translate.translate_text("mortar", db=None, dst="zh")
        self.assertEqual(out.text, "砂浆")
        self.assertEqual(out.provider, "hymt2-local")
        m.assert_not_called()  # 精确命中不调模型

    def test_non_exact_calls_model_with_glossary_hint(self):
        post = _fake_post("维萨邦德粘合砂浆")
        with mock.patch("costflow.services.ai._post_json", side_effect=post):
            out = translate.translate_text("VERSABOND MORTAR 50LB", db=None, dst="zh")
        self.assertEqual(out.text, "维萨邦德粘合砂浆")
        self.assertIn("/api/chat", post.url)
        prompt = post.payload["messages"][0]["content"]
        self.assertIn("砂浆", prompt)  # 术语对照注入了
        self.assertEqual(post.payload["model"], translate.DEFAULT_LOCAL_TRANSLATION_MODEL)

    def test_zh_to_en_direction(self):
        post = _fake_post("Reinforced concrete strip foundation")
        with mock.patch("costflow.services.ai._post_json", side_effect=post):
            out = translate.translate_text("这是钢筋混凝土条形基础大样", db=None, dst="en")
        self.assertEqual(out.text, "Reinforced concrete strip foundation")
        self.assertIn("into English", post.payload["messages"][0]["content"])

    def test_ollama_down_raises_unavailable(self):
        with mock.patch(
            "costflow.services.ai._post_json", side_effect=OSError("connection refused")
        ):
            with self.assertRaises(translate.TranslationUnavailable):
                translate.translate_text("rough plumbing scope of work", db=None, dst="zh")


if __name__ == "__main__":
    unittest.main()
