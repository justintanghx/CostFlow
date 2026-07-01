"""内置 Ollama 引擎(services/ollama_runtime)单测 —— 只测可离线、无副作用的部分。

定位附带件 / 模型命中判断 / 无附带时优雅回退 / stop 幂等。真正拉起 ollama serve 依赖打包产物,
端到端在本机已手测通过(CPU-only 70MB 子集翻 "Invoice Number"→"发票编号")。
"""

from __future__ import annotations

from costflow.services import ollama_runtime as ort


def _hide_bundled_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(ort, "_script_dir", lambda: str(tmp_path / "install"))
    monkeypatch.setattr(ort, "_bundles_appdata_dir", lambda: str(tmp_path / "bundles"))
    monkeypatch.setattr(ort, "_base", None)


def test_has_model_matches_name_and_stem():
    tags = {"models": [{"name": "maternion/hy-mt2:1.8b"}, {"name": "qwen2.5:3b"}]}
    assert ort._has_model(tags, "maternion/hy-mt2:1.8b")
    assert ort._has_model(tags, "maternion/hy-mt2")  # stem 命中
    assert not ort._has_model(tags, "llama3:8b")
    assert not ort._has_model({}, "x")
    assert not ort._has_model(None, "x")


def test_bundled_paths_none_when_absent(tmp_path, monkeypatch):
    _hide_bundled_runtime(tmp_path, monkeypatch)
    assert ort.bundled_ollama_exe() is None
    assert ort.bundled_models_dir() is None


def test_ensure_engine_falls_back_when_no_bundle(tmp_path, monkeypatch):
    # 无附带运行时 + 指向不可达地址 → 直接回退该地址(不抛、不 spawn)。
    _hide_bundled_runtime(tmp_path, monkeypatch)
    unreachable = "http://127.0.0.1:9"
    assert ort.ensure_engine(unreachable, "maternion/hy-mt2:1.8b") == unreachable


def test_warm_engine_async_noop_without_bundle(tmp_path, monkeypatch):
    _hide_bundled_runtime(tmp_path, monkeypatch)
    ort.warm_engine_async("http://127.0.0.1:9")  # 不应起线程/不应抛


def test_stop_engine_idempotent():
    ort.stop_engine()
    ort.stop_engine()  # 再调一次也不抛
