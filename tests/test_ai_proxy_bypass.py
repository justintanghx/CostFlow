"""大改造III F(本地 AI 代理绕过): 本地 Ollama 调用绕过系统代理 / 云端仍尊重代理。

owner 机器把 HTTP_PROXY 设成 Clash(127.0.0.1:7890)且未排除 localhost。实测: 不绕过则本地 AI
(Ollama localhost:11434)调用被路由进代理、连不上自己而卡死。云端 API 反而需要代理 → 二者区别对待。
"""

from __future__ import annotations

import io
import json

import costflow.services.ai as ai


def test_is_local_host_true_for_loopback():
    assert ai._is_local_host("http://localhost:11434/v1/chat/completions")
    assert ai._is_local_host("http://127.0.0.1:11434/api/generate")
    assert ai._is_local_host("http://0.0.0.0:11434/")


def test_is_local_host_false_for_cloud():
    assert not ai._is_local_host("https://api.openai.com/v1/chat/completions")
    assert not ai._is_local_host("https://api.deepseek.com/v1/chat/completions")
    assert not ai._is_local_host("https://generativelanguage.googleapis.com/v1/x")


class _FakeOpener:
    def open(self, req, timeout=None):
        return io.BytesIO(json.dumps({"ok": True}).encode("utf-8"))


def _patch_build_opener(monkeypatch, captured):
    def fake_build_opener(*handlers):
        captured["handlers"] = handlers
        return _FakeOpener()

    monkeypatch.setattr(ai.urllib.request, "build_opener", fake_build_opener)


def test_post_json_localhost_bypasses_proxy(monkeypatch):
    captured: dict = {}
    _patch_build_opener(monkeypatch, captured)
    out = ai._post_json("http://127.0.0.1:11434/v1/chat/completions", {"x": 1})
    assert out == {"ok": True}
    # 本地: 传了一个空 ProxyHandler → 绕过系统代理。
    assert len(captured["handlers"]) == 1
    ph = captured["handlers"][0]
    assert isinstance(ph, ai.urllib.request.ProxyHandler)
    assert ph.proxies == {}


def test_post_json_remote_uses_default_opener(monkeypatch):
    captured: dict = {}
    _patch_build_opener(monkeypatch, captured)
    out = ai._post_json("https://api.openai.com/v1/chat/completions", {"x": 1})
    assert out == {"ok": True}
    # 云端(国外): 默认 opener(无显式 ProxyHandler → 尊重系统代理)。
    assert captured["handlers"] == ()


def test_is_domestic_api():
    # 国内 AI/翻译 API → 直连(绕过翻墙代理, owner 机器 Clash 实测会掐国内域名)。
    assert ai._is_domestic_api("https://open.bigmodel.cn/api/paas/v4/chat/completions")  # 智谱
    assert ai._is_domestic_api("https://dashscope.aliyuncs.com/compatible-mode/v1/x")  # 百炼
    assert ai._is_domestic_api("https://tmt.tencentcloudapi.com/")  # 腾讯翻译
    assert ai._is_domestic_api("https://api.deepseek.com/v1/chat/completions")  # DeepSeek
    # 国外 API → 不直连(可能需代理翻墙)。
    assert not ai._is_domestic_api("https://api.openai.com/v1/chat/completions")
    assert not ai._is_domestic_api("https://api.anthropic.com/v1/messages")


def test_post_json_domestic_bypasses_proxy(monkeypatch):
    captured: dict = {}
    _patch_build_opener(monkeypatch, captured)
    out = ai._post_json("https://open.bigmodel.cn/api/paas/v4/chat/completions", {"x": 1})
    assert out == {"ok": True}
    # 国内 API: 空 ProxyHandler → 绕过系统代理(否则智谱被 Clash 掐 RemoteDisconnected)。
    assert len(captured["handlers"]) == 1
    assert isinstance(captured["handlers"][0], ai.urllib.request.ProxyHandler)
    assert captured["handlers"][0].proxies == {}
