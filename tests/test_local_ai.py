"""大改造III F-M0a: 本地 AI 接入(Ollama 健康检查 + provider + 配置)。HTTP 注入, 纯单测。"""

import unittest

from costflow.services.local_ai import (
    DEFAULT_MODEL,
    OLLAMA_DEFAULT_BASE,
    LocalAIStatus,
    build_local_provider,
    check_ollama,
    load_config,
    model_present,
)


class ModelPresentTest(unittest.TestCase):
    def test_tag_prefix_match(self):
        self.assertTrue(model_present(["phi4:latest"], "phi4"))
        self.assertTrue(model_present(["phi4:latest"], "phi4:latest"))
        self.assertTrue(model_present(["llama3:8b", "phi4:latest"], "phi4"))

    def test_no_match(self):
        self.assertFalse(model_present(["llama3:8b"], "phi4"))
        self.assertFalse(model_present([], "phi4"))
        self.assertFalse(model_present(["phi4:latest"], ""))


class CheckOllamaTest(unittest.TestCase):
    def test_available_lists_models(self):
        def fake_get(url, timeout):
            assert url.endswith("/api/tags"), url
            return {"models": [{"name": "phi4:latest"}, {"name": "llama3:8b"}]}

        st = check_ollama("http://localhost:11434", _getter=fake_get)
        self.assertTrue(st.available)
        self.assertEqual(st.models, ["phi4:latest", "llama3:8b"])
        self.assertTrue(st.has_model("phi4"))
        self.assertFalse(st.has_model("mistral"))

    def test_connection_refused_degrades_not_raises(self):
        def boom(url, timeout):
            raise OSError("connection refused")

        st = check_ollama(_getter=boom)
        self.assertFalse(st.available)
        self.assertIn("refused", st.error)
        self.assertEqual(st.models, [])
        self.assertEqual(st.base_url, OLLAMA_DEFAULT_BASE)

    def test_bad_json_degrades(self):
        def bad(url, timeout):
            raise ValueError("not json")

        self.assertFalse(check_ollama(_getter=bad).available)

    def test_base_url_trailing_slash_normalised(self):
        st = check_ollama("http://host:11434/", _getter=lambda u, t: {"models": []})
        self.assertEqual(st.base_url, "http://host:11434")
        self.assertTrue(st.available)


class ProviderTest(unittest.TestCase):
    def test_build_local_provider_points_at_base(self):
        p = build_local_provider("http://localhost:11434", "phi4")
        self.assertEqual(p.base_url, "http://localhost:11434")
        self.assertEqual(p.model, "phi4")
        self.assertEqual(p.api_key, "ollama")  # 占位, Ollama 不校验

    def test_default_model_when_blank(self):
        p = build_local_provider("", "")
        self.assertEqual(p.model, DEFAULT_MODEL)
        self.assertEqual(p.base_url, OLLAMA_DEFAULT_BASE)


class ConfigTest(unittest.TestCase):
    def test_load_config_defaults_when_no_db(self):
        cfg = load_config(None)
        self.assertEqual(
            cfg, {"enabled": False, "base_url": OLLAMA_DEFAULT_BASE, "model": DEFAULT_MODEL}
        )

    def test_round_trip_with_db(self):
        from costflow.db import open_db
        from costflow.services.local_ai import save_config

        db = open_db(":memory:")
        save_config(db, enabled=True, base_url="http://x:1/", model="phi4-mini")
        cfg = load_config(db)
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["base_url"], "http://x:1/")
        self.assertEqual(cfg["model"], "phi4-mini")

    def test_status_dataclass(self):
        st = LocalAIStatus(available=True, base_url="b", models=["phi4:latest"])
        self.assertTrue(st.has_model("phi4"))


if __name__ == "__main__":
    unittest.main()
