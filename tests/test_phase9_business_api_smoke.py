from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_business_api_smoke as mod  # noqa: E402

from costflow import __version__  # noqa: E402


def _formal_report(*, ready: bool = True) -> mod.SmokeReport:
    checks = [
        mod.SmokeCheck(name=name, status="pass", detail="ok")
        for name in sorted(mod.FORMAL_SMOKE_REQUIRED_STATIC_CHECKS)
    ]
    checks.extend(
        [
            mod.SmokeCheck(name="login:admin", status="pass", detail="ok"),
            mod.SmokeCheck(name="login:editor", status="pass", detail="ok"),
            mod.SmokeCheck(
                name="security:invalid_login_attempt_1",
                status="pass",
                detail="lockout observed",
                status_code=429,
            ),
        ]
    )
    return mod.SmokeReport(
        generated_at="2026-07-07T00:00:00+00:00",
        target="prod",
        base_url="https://api.costflowx.com/business-api",
        checks=tuple(checks),
        blocking_failures=() if ready else ("write:diagnostics",),
        ready=ready,
        admin_username="admin",
        editor_username="editor",
        full_entry_smoke={
            "urls": mod.DOMAIN_HEALTH_URLS,
            "results": {
                name: {"url": url, "status_code": 200, "passed": True}
                for name, url in mod.DOMAIN_HEALTH_URLS.items()
            },
            "observed_at": "2026-07-07T00:00:00+00:00",
            "system_public_ca": True,
            "hostname_verified": True,
        },
    )


def test_default_smoke_client_version_matches_committed_release() -> None:
    assert __version__ == "2.2.2"
    assert mod.DEFAULT_CLIENT_VERSION == __version__


def test_base_url_defaults_to_supabase_business_api_suffix() -> None:
    assert (
        mod._base_url({"PHASE9_SUPABASE_URL": "https://127.0.0.1:8443"}, "")
        == "https://127.0.0.1:8443/business-api"
    )


def test_build_smoke_report_covers_public_security_and_credentialed_checks(monkeypatch) -> None:
    responses: dict[tuple[str, str], list[mod.HttpResult]] = {
        ("GET", "https://srv/auth/v1/health"): [
            mod.HttpResult(200, '{"ok":true}', {}),
        ],
        ("GET", "https://srv/business-api/health"): [
            mod.HttpResult(200, '{"ok":true}', {}),
        ],
        ("GET", "https://srv/admin-api/health"): [
            mod.HttpResult(200, '{"ok":true}', {}),
        ],
        ("GET", "https://srv/ai/health"): [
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
    assert names["entry:supabase_auth"].status == "pass"
    assert names["entry:business_api"].status == "pass"
    assert names["entry:admin_api"].status == "pass"
    assert names["entry:ai_gateway"].status == "pass"
    assert names["security:invalid_login_attempt_3"].status_code == 429
    assert names["security:invalid_login_lockout"].status == "pass"
    assert names["login:admin"].status == "pass"
    assert names["read:projects"].status == "pass"
    assert names["read:vendors"].status == "pass"
    assert names["read:project_info"].status == "pass"
    assert names["read:cost_summary"].status == "pass"
    assert names["read:off_process_costs"].status == "pass"
    assert names["write:diagnostics"].status == "pass"
    assert names["write:mutation_validate"].status == "pass"
    assert set(report.full_entry_smoke["results"]) == {
        "supabase_auth",
        "business_api",
        "admin_api",
        "ai_gateway",
    }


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
        full_entry_smoke={
            "urls": {},
            "results": {},
            "observed_at": "2026-07-07T00:00:00+00:00",
            "system_public_ca": True,
            "hostname_verified": True,
        },
    )

    output = mod.write_report(report, output_path=tmp_path / "smoke.json")

    assert output.is_file()
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["target"] == "staging"
    assert payload["checks"][0]["name"] == "public:health"


def test_write_release_report_binds_complete_business_identity(tmp_path: Path) -> None:
    archive = tmp_path / "source.tar"
    archive.write_bytes(b"source")
    binding = {
        "release_version": "2.2.2",
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": str(archive.resolve()),
        "source_archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "migration_ledger_hash": "c" * 64,
        "canonical_snapshot_sha256": "d" * 64,
        "fixture_manifest_sha256": "e" * 64,
        "runtime_manifest_sha256": "f" * 64,
        "oracle_profile_hash": "1" * 64,
        "database_fingerprint": "2" * 64,
    }
    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps({"release_identity": binding}), encoding="utf-8")
    report = _formal_report()

    output = mod.write_release_report(
        report,
        output_path=tmp_path / "production-smoke.json",
        business_scenario_path=scenario,
    )

    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["binding"] == binding
    assert payload["evidence_type"] == "production_smoke"
    assert payload["ready"] is True
    assert payload["artifacts"][0]["label"] == "production_smoke_machine_result"
    machine = json.loads(
        Path(payload["artifacts"][0]["path"]).read_text(encoding="utf-8")
    )
    assert machine["formal_validation"]["passed"] is True


def test_write_release_report_marks_skipped_formal_check_red(tmp_path: Path) -> None:
    archive = tmp_path / "source.tar"
    archive.write_bytes(b"source")
    binding = {
        "release_version": "2.2.2",
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": str(archive.resolve()),
        "source_archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "migration_ledger_hash": "c" * 64,
        "canonical_snapshot_sha256": "d" * 64,
        "fixture_manifest_sha256": "e" * 64,
        "runtime_manifest_sha256": "f" * 64,
        "oracle_profile_hash": "1" * 64,
        "database_fingerprint": "2" * 64,
    }
    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps({"release_identity": binding}), encoding="utf-8")
    report = _formal_report()
    checks = list(report.checks)
    index = next(
        index for index, check in enumerate(checks) if check.name == "write:diagnostics"
    )
    checks[index] = mod.SmokeCheck(
        name="write:diagnostics",
        status="skip",
        detail="skipped",
    )
    report = replace(report, checks=tuple(checks))

    output = mod.write_release_report(
        report,
        output_path=tmp_path / "production-smoke.json",
        business_scenario_path=scenario,
    )

    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["ready"] is False
    assert payload["terminal_status"] == "failed"
    assert any("write:diagnostics" in item for item in payload["blocking_failures"])


def test_formal_main_rejects_missing_credentials_before_network(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(mod, "_parse_env", lambda _path: {})
    monkeypatch.setattr(
        mod,
        "_cloud_ssl_context",
        lambda: (_ for _ in ()).throw(AssertionError("network setup must not run")),
    )

    with pytest.raises(SystemExit) as raised:
        mod.main(
            [
                "--target",
                "prod",
                "--base-url",
                "https://api.costflowx.com/business-api",
                "--business-scenario",
                str(tmp_path / "scenario.json"),
                "--json-out",
                str(tmp_path / "smoke.json"),
            ]
        )

    assert raised.value.code == 2
    assert not (tmp_path / "smoke.json").exists()


def test_main_returns_nonzero_when_any_blocking_smoke_check_fails(
    tmp_path: Path, monkeypatch
) -> None:
    report = mod.SmokeReport(
        generated_at="2026-07-07T00:00:00+00:00",
        target="prod",
        base_url="https://api.costflowx.com/business-api",
        checks=(
            mod.SmokeCheck(
                name="entry:ai_gateway",
                status="fail",
                detail="observed 503",
                status_code=503,
                expected="200",
            ),
        ),
        blocking_failures=("entry:ai_gateway",),
        ready=False,
        admin_username="",
        editor_username="",
        full_entry_smoke={
            "urls": mod.DOMAIN_HEALTH_URLS,
            "results": {
                name: {
                    "url": url,
                    "status_code": 503 if name == "ai_gateway" else 200,
                    "passed": name != "ai_gateway",
                }
                for name, url in mod.DOMAIN_HEALTH_URLS.items()
            },
            "observed_at": "2026-07-07T00:00:00+00:00",
            "system_public_ca": True,
            "hostname_verified": True,
        },
    )
    monkeypatch.setattr(mod, "_parse_env", lambda _path: {})
    monkeypatch.setattr(mod, "_cloud_ssl_context", lambda: None)
    monkeypatch.setattr(mod, "build_smoke_report", lambda **_kwargs: report)

    result = mod.main(
        [
            "--base-url",
            "https://api.costflowx.com/business-api",
            "--json-out",
            str(tmp_path / "smoke.json"),
        ]
    )

    assert result == 1
