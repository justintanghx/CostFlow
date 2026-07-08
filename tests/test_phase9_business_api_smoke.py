from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_business_api_smoke as mod  # noqa: E402


def test_base_url_defaults_to_supabase_business_api_suffix() -> None:
    assert (
        mod._base_url({"PHASE9_SUPABASE_URL": "https://127.0.0.1:8443"}, "")
        == "https://127.0.0.1:8443/business-api"
    )


def test_build_smoke_report_covers_public_security_and_credentialed_checks(monkeypatch) -> None:
    responses: dict[tuple[str, str], list[mod.HttpResult]] = {
        ("GET", "https://srv/business-api/health"): [
            mod.HttpResult(200, '{"ok":true}', {}),
        ],
        ("GET", "https://srv/business-api/meta/version"): [
            mod.HttpResult(200, '{"min_client_version":"2.2.0"}', {}),
        ],
        ("GET", "https://srv/business-api/docs"): [
            mod.HttpResult(404, "", {}),
        ],
        ("GET", "https://srv/business-api/openapi.json"): [
            mod.HttpResult(404, "", {}),
        ],
        ("GET", "https://srv/business-api/impact/manifest"): [
            mod.HttpResult(426, '{"code":"client_version_unsupported"}', {}),
            mod.HttpResult(426, '{"code":"client_version_required"}', {}),
            mod.HttpResult(200, '{"rules":[]}', {}),
        ],
        ("GET", "https://srv/business-api/auth/me"): [
            mod.HttpResult(401, '{"code":"missing_bearer_token"}', {}),
            mod.HttpResult(200, '{"user_id":"admin-1"}', {}),
            mod.HttpResult(200, '{"user_id":"editor-1"}', {}),
        ],
        ("POST", "https://srv/business-api/auth/login"): [
            mod.HttpResult(401, '{"code":"login_rejected"}', {}),
            mod.HttpResult(401, '{"code":"login_rejected"}', {}),
            mod.HttpResult(429, '{"code":"login_temporarily_locked"}', {}),
            mod.HttpResult(200, '{"access_token":"admin-token"}', {}),
            mod.HttpResult(200, '{"access_token":"editor-token"}', {}),
        ],
        ("POST", "https://srv/business-api/mutations/validate"): [
            mod.HttpResult(200, '{"accepted":false}', {}),
        ],
        ("GET", "https://srv/business-api/read-models/permissions/self"): [
            mod.HttpResult(200, '{"read_model":"permission_self","payload":{}}', {}),
        ],
        ("GET", "https://srv/business-api/read-models/projects"): [
            mod.HttpResult(200, '{"read_model":"project_master","payload":[]}', {}),
        ],
        ("GET", "https://srv/business-api/read-models/vendors"): [
            mod.HttpResult(200, '{"read_model":"vendor_master","payload":[]}', {}),
        ],
        ("GET", "https://srv/business-api/read-models/project-info"): [
            mod.HttpResult(200, '{"read_model":"project_info","payload":{"rows":[]}}', {}),
        ],
        ("GET", "https://srv/business-api/read-models/cost-summary"): [
            mod.HttpResult(200, '{"read_model":"cost_summary","payload":{"rows":[]}}', {}),
        ],
        (
            "GET",
            "https://srv/business-api/read-models/external-costs?source_key=scope.dynamic_cost",
        ): [
            mod.HttpResult(
                200, '{"read_model":"external_costs","payload":{"rows_by_cost_code":{}}}', {}
            ),
        ],
        ("GET", "https://srv/business-api/read-models/off-process-costs"): [
            mod.HttpResult(200, '{"read_model":"off_process_costs","payload":{"rows":[]}}', {}),
        ],
        ("POST", "https://srv/business-api/diagnostics/client-errors"): [
            mod.HttpResult(200, '{"diagnostics_id":"diag-1"}', {}),
        ],
    }

    def fake_request(method: str, url: str, **kwargs):
        queue = responses[(method, url)]
        return queue.pop(0)

    monkeypatch.setattr(mod, "_request", fake_request)

    report = mod.build_smoke_report(
        base_url="https://srv/business-api",
        target="staging",
        admin_username="admin",
        admin_password="admin-pass",
        editor_username="editor",
        editor_password="editor-pass",
        client_version="2.2.0",
        invalid_login_limit=3,
        ssl_context=None,
    )

    assert report.ready is True
    assert report.blocking_failures == ()
    names = {check.name: check for check in report.checks}
    assert names["public:health"].status == "pass"
    assert names["security:invalid_login_attempt_3"].status_code == 429
    assert names["login:admin"].status == "pass"
    assert names["read:projects"].status == "pass"
    assert names["read:vendors"].status == "pass"
    assert names["read:project_info"].status == "pass"
    assert names["read:cost_summary"].status == "pass"
    assert names["read:external_costs"].status == "pass"
    assert names["read:off_process_costs"].status == "pass"
    assert names["write:diagnostics"].status == "pass"
    assert names["write:mutation_validate"].status == "pass"


def test_build_smoke_report_skips_credentialed_checks_when_credentials_missing(monkeypatch) -> None:
    def fake_request(method: str, url: str, **kwargs):
        if url.endswith("/health") or url.endswith("/meta/version"):
            return mod.HttpResult(200, "{}", {})
        if url.endswith("/docs") or url.endswith("/openapi.json"):
            return mod.HttpResult(404, "", {})
        if url.endswith("/impact/manifest"):
            return mod.HttpResult(426, "", {})
        if url.endswith("/auth/me"):
            return mod.HttpResult(401, "", {})
        if url.endswith("/auth/login"):
            return mod.HttpResult(
                429
                if str(kwargs["json_body"]["username"]).startswith("phase9-smoke-invalid")
                else 401,
                "",
                {},
            )
        raise AssertionError(url)

    monkeypatch.setattr(mod, "_request", fake_request)

    report = mod.build_smoke_report(
        base_url="https://srv/business-api",
        target="prod",
        admin_username="",
        admin_password="",
        editor_username="",
        editor_password="",
        client_version="2.2.0",
        invalid_login_limit=1,
        ssl_context=None,
    )

    names = {check.name: check for check in report.checks}
    assert names["login:admin"].status == "skip"
    assert names["login:editor"].status == "skip"
    assert names["write:diagnostics"].status == "skip"


def test_build_smoke_report_can_skip_credentialed_checks_even_when_credentials_exist(
    monkeypatch,
) -> None:
    login_bodies: list[dict[str, object]] = []

    def fake_request(method: str, url: str, **kwargs):
        if url.endswith("/health") or url.endswith("/meta/version"):
            return mod.HttpResult(200, "{}", {})
        if url.endswith("/docs") or url.endswith("/openapi.json"):
            return mod.HttpResult(404, "", {})
        if url.endswith("/impact/manifest"):
            return mod.HttpResult(426, "", {})
        if url.endswith("/auth/me"):
            return mod.HttpResult(401, "", {})
        if url.endswith("/auth/login"):
            login_bodies.append(dict(kwargs["json_body"]))
            return mod.HttpResult(429, "", {})
        raise AssertionError(url)

    monkeypatch.setattr(mod, "_request", fake_request)

    report = mod.build_smoke_report(
        base_url="https://srv/business-api",
        target="prod",
        admin_username="admin",
        admin_password="admin-pass",
        editor_username="editor",
        editor_password="editor-pass",
        client_version="2.2.0",
        invalid_login_limit=1,
        ssl_context=None,
        skip_credentialed=True,
    )

    names = {check.name: check for check in report.checks}
    assert len(login_bodies) == 1
    assert str(login_bodies[0]["username"]).startswith("phase9-smoke-invalid")
    assert login_bodies[0]["password"] == "bad-password"
    assert names["login:admin"].status == "skip"
    assert names["login:editor"].status == "skip"


def test_build_smoke_report_can_skip_lockout_check(monkeypatch) -> None:
    login_bodies: list[dict[str, object]] = []

    def fake_request(method: str, url: str, **kwargs):
        if url.endswith("/health") or url.endswith("/meta/version"):
            return mod.HttpResult(200, "{}", {})
        if url.endswith("/docs") or url.endswith("/openapi.json"):
            return mod.HttpResult(404, "", {})
        if url.endswith("/impact/manifest"):
            return mod.HttpResult(426, "", {})
        if url.endswith("/auth/me"):
            return mod.HttpResult(401, "", {})
        if url.endswith("/auth/login"):
            login_bodies.append(dict(kwargs["json_body"]))
            return mod.HttpResult(200, '{"access_token":"token"}', {})
        raise AssertionError(url)

    monkeypatch.setattr(mod, "_request", fake_request)

    report = mod.build_smoke_report(
        base_url="https://srv/business-api",
        target="prod",
        admin_username="",
        admin_password="",
        editor_username="",
        editor_password="",
        client_version="2.2.0",
        invalid_login_limit=1,
        ssl_context=None,
        skip_lockout_check=True,
    )

    names = {check.name: check for check in report.checks}
    assert login_bodies == []
    assert names["security:invalid_login_lockout"].status == "skip"


def test_write_report_outputs_json(tmp_path: Path) -> None:
    report = mod.SmokeReport(
        generated_at="2026-07-07T00:00:00+00:00",
        target="staging",
        base_url="https://srv/business-api",
        checks=(mod.SmokeCheck(name="public:health", status="pass", detail="ok"),),
        blocking_failures=(),
        ready=True,
        admin_username="admin",
        editor_username="editor",
    )

    output = mod.write_report(report, output_path=tmp_path / "smoke.json")

    assert output.is_file()
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["target"] == "staging"
    assert payload["checks"][0]["name"] == "public:health"
