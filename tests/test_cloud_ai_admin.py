"""AI 额度/配置 客户端层(GatewayClient 超级管理员方法) —— 用可注入 transport 固化契约。

验: 各 admin 方法打对路径/方法/JSON 体, 带登录 token; 403 → GatewayForbidden(非超管)。
"""

from __future__ import annotations

import json

import pytest

from costflow.services.cloud_ai import GatewayClient, GatewayForbidden


class _FakeTransport:
    """记录请求 + 按 responder 回 (status, text)。"""

    def __init__(self, responder):
        self.calls: list[dict] = []
        self._responder = responder

    def __call__(self, method, url, headers, body):
        payload = json.loads(body.decode("utf-8")) if body else None
        self.calls.append({"method": method, "url": url, "headers": headers, "payload": payload})
        return self._responder(method, url, payload)


def _client(responder, token: str | None = "tok"):
    ft = _FakeTransport(responder)
    return GatewayClient("https://gw.example/", lambda: token, transport=ft), ft


def test_admin_set_quota_posts_limits_with_token():
    c, ft = _client(lambda *_: (200, json.dumps({"ok": True})))
    c.admin_set_quota("u1", 10, 100)
    call = ft.calls[-1]
    assert call["method"] == "POST"
    assert call["url"].endswith("/ai/admin/quota/u1")
    assert call["payload"] == {"daily_limit": 10, "monthly_limit": 100}
    assert call["headers"]["Authorization"] == "Bearer tok"


def test_admin_set_quota_none_means_default():
    c, ft = _client(lambda *_: (200, json.dumps({"ok": True})))
    c.admin_set_quota("u1", None, None)
    assert ft.calls[-1]["payload"] == {"daily_limit": None, "monthly_limit": None}


def test_admin_get_quota_parses_usage():
    c, _ = _client(
        lambda *_: (
            200,
            json.dumps(
                {"daily_limit": 10, "monthly_limit": None, "daily_used": 3, "monthly_used": 20}
            ),
        )
    )
    out = c.admin_get_quota("u1")
    assert out["daily_used"] == 3
    assert out["daily_limit"] == 10


def test_admin_set_key_posts_provider_and_key():
    c, ft = _client(lambda *_: (200, json.dumps({"ok": True})))
    c.admin_set_key("glm", "sk-secret-xyz")
    call = ft.calls[-1]
    assert call["url"].endswith("/ai/admin/key")
    assert call["payload"] == {"provider": "glm", "api_key": "sk-secret-xyz"}


def test_admin_key_status_returns_masked_only():
    c, _ = _client(lambda *_: (200, json.dumps({"providers": {"glm": "****1234"}})))
    out = c.admin_key_status()
    assert out["providers"]["glm"] == "****1234"  # 客户端只见打码, 永无明文


def test_admin_set_config_posts_key_value():
    c, ft = _client(lambda *_: (200, json.dumps({"ok": True})))
    c.admin_set_config("vision_providers", "qwen,glm")
    assert ft.calls[-1]["payload"] == {"key": "vision_providers", "value": "qwen,glm"}


def test_admin_forbidden_maps_to_typed_error():
    c, _ = _client(lambda *_: (403, json.dumps({"detail": "super admin required"})))
    with pytest.raises(GatewayForbidden):
        c.admin_list_quota()
