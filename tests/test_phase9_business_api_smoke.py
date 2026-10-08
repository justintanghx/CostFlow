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

SUCCESSOR_ASSET_SET_SHA256 = "8" * 64
RECOVERY_RELEASE_VERSION = mod.release_226_tail.RELEASE_VERSION
PREVIOUS_VERSION = mod.release_226_tail.PREVIOUS_VERSION


def _recovery_release_binding(tmp_path: Path) -> dict[str, str]:
    """Synthetic source identity for the frozen recovery release, not this checkout."""
    archive = tmp_path / f"CostFlow-{RECOVERY_RELEASE_VERSION}-source.zip"
    if not archive.exists():
        archive.write_bytes(f"exact {RECOVERY_RELEASE_VERSION} source".encode())
    return {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": str(archive.resolve()),
        "source_archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
    }


def _release_feed_row(
    *, version: str, package_type: str, name: str, content: bytes
) -> dict[str, object]:
    return {
        "PackageId": "CostFlow",
        "Version": version,
        "Type": package_type,
        "FileName": name,
        "SHA1": hashlib.sha1(content).hexdigest().upper(),  # noqa: S324
        "SHA256": hashlib.sha256(content).hexdigest().upper(),
        "Size": len(content),
    }


def _strict_signed_build_and_deploy(tmp_path: Path) -> dict[str, object]:
    """Exercise the retained 2.4.5 -> 2.4.6 signing/deploy contract."""
    binding = _recovery_release_binding(tmp_path)
    gate = tmp_path / "full-gate.json"
    gate.write_text('{"terminal_status":"passed"}\n', encoding="utf-8")
    baseline_bytes = f"baseline-full-{PREVIOUS_VERSION}".encode()
    full_bytes = f"full-package-{RECOVERY_RELEASE_VERSION}".encode()
    delta_bytes = f"delta-package-{RECOVERY_RELEASE_VERSION}".encode()
    baseline_remote_name = (
        f"CostFlow-{PREVIOUS_VERSION}-{hashlib.sha256(baseline_bytes).hexdigest()[:12]}-full.nupkg"
    )
    full_name = (
        f"CostFlow-{RECOVERY_RELEASE_VERSION}-{hashlib.sha256(full_bytes).hexdigest()[:12]}-full.nupkg"
    )
    delta_name = (
        f"CostFlow-{RECOVERY_RELEASE_VERSION}-{hashlib.sha256(delta_bytes).hexdigest()[:12]}-delta.nupkg"
    )
    previous_rows = [
        _release_feed_row(
            version=PREVIOUS_VERSION,
            package_type="Full",
            name=baseline_remote_name,
            content=baseline_bytes,
        )
    ]
    previous_feed = tmp_path / "releases.win.previous.json"
    previous_feed.write_text(
        json.dumps({"Assets": previous_rows}, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    feed_rows = [
        _release_feed_row(
            version=RECOVERY_RELEASE_VERSION,
            package_type="Full",
            name=full_name,
            content=full_bytes,
        ),
        _release_feed_row(
            version=RECOVERY_RELEASE_VERSION,
            package_type="Delta",
            name=delta_name,
            content=delta_bytes,
        ),
        *previous_rows,
    ]
    feed_bytes = (json.dumps({"Assets": feed_rows}, separators=(",", ":")) + "\n").encode()
    asset_specs = [
        ("setup", f"CostFlow-win-Setup-{RECOVERY_RELEASE_VERSION}.exe", f"setup-{RECOVERY_RELEASE_VERSION}".encode()),
        ("portable", f"CostFlow-win-Portable-{RECOVERY_RELEASE_VERSION}.zip", f"portable-{RECOVERY_RELEASE_VERSION}".encode()),
        ("full_setup", f"CostFlow-Full-Setup-{RECOVERY_RELEASE_VERSION}.exe", f"full-setup-{RECOVERY_RELEASE_VERSION}".encode()),
        ("baseline_full_nupkg", f"CostFlow-{PREVIOUS_VERSION}-full.nupkg", baseline_bytes),
        ("full_nupkg", full_name, full_bytes),
        ("delta_nupkg", delta_name, delta_bytes),
        ("feed", "releases.win.json", feed_bytes),
    ]
    assets = []
    for label, name, content in asset_specs:
        path = tmp_path / name
        path.write_bytes(content)
        assets.append(
            {
                "label": label,
                "path": str(path.resolve()),
                "bytes": path.stat().st_size,
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        )
    signed_path = tmp_path / f"signed-build-{RECOVERY_RELEASE_VERSION}.json"
    signed_path.write_text(
        json.dumps(
            {
                "schema": "costflow.product_recovery_signed_build.v1",
                "ready": True,
                "release_version": RECOVERY_RELEASE_VERSION,
                "binding": binding,
                "signer_thumbprint": "c" * 40,
                "full_gate": {
                    "status": "passed",
                    "path": str(gate.resolve()),
                    "sha256": hashlib.sha256(gate.read_bytes()).hexdigest(),
                },
                "previous_feed": {
                    "path": str(previous_feed.resolve()),
                    "bytes": previous_feed.stat().st_size,
                    "sha256": hashlib.sha256(previous_feed.read_bytes()).hexdigest(),
                },
                "assets": assets,
                "remote_writes": False,
                "pfx_used": False,
            }
        ),
        encoding="utf-8",
    )
    _signed, normalized_binding, _assets, asset_set_sha256 = (
        mod.release_226_tail._validate_signed_build(signed_path)
    )
    deploy_path = tmp_path / f"deploy-{RECOVERY_RELEASE_VERSION}.json"
    deploy_path.write_text(
        json.dumps(
            {
                "schema": "costflow.product_recovery_deploy.v1",
                "ready": True,
                "terminal_status": "passed",
                "release_version": RECOVERY_RELEASE_VERSION,
                "binding": normalized_binding,
                "asset_set_sha256": asset_set_sha256,
            }
        ),
        encoding="utf-8",
    )
    return {
        "signed": signed_path,
        "deploy": deploy_path,
        "binding": normalized_binding,
        "asset_set_sha256": asset_set_sha256,
    }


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


def test_default_smoke_client_version_matches_application_runtime() -> None:
    assert mod.DEFAULT_CLIENT_VERSION == __version__


def test_recovery_release_contract_keeps_its_historical_versions() -> None:
    assert RECOVERY_RELEASE_VERSION == "2.4.6"
    assert PREVIOUS_VERSION == "2.4.5"


@pytest.mark.parametrize("start,status,body", [
    (True, 401, '{"code":"invalid_token"}'),
    (True, 200, '{"ok":true,"active":false}'),
    (True, 200, '[]'),
    (True, 200, 'not-json'),
    (False, 503, '{}'),
    (False, 200, '{"ok":false}'),
])
def test_smoke_session_lifecycle_rejects_unconfirmed_authority(monkeypatch, start, status, body):
    monkeypatch.setattr(mod, "_request", lambda *args, **kwargs: mod.HttpResult(status, body, {}))
    result = mod._session_check(
        "https://srv/admin-api", role="editor", token="secret-token",
        session_id="owned-session", version=__version__, start=start, ssl_context=None,
    )
    assert result.status == "fail"
    assert "secret-token" not in json.dumps(result.to_dict())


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
            mod.HttpResult(200, '{"access_token":"admin-token"}', {}),
            mod.HttpResult(200, '{"access_token":"editor-token"}', {}),
            mod.HttpResult(401, '{"code":"login_rejected"}', {}),
            mod.HttpResult(401, '{"code":"login_rejected"}', {}),
            mod.HttpResult(429, '{"code":"login_temporarily_locked"}', {}),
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

    login_order: list[str] = []
    sessions: dict[str, str] = {}
    ended: set[str] = set()

    def fake_request(method: str, url: str, **kwargs):
        headers = kwargs.get("headers") or {}
        bearer = headers.get("Authorization", "")
        if url.endswith("/sessions/heartbeat"):
            assert url == "https://srv/admin-api/sessions/heartbeat"
            session_id = kwargs["json_body"]["session_id"]
            assert session_id and session_id not in sessions.values()
            sessions[bearer] = session_id
            return mod.HttpResult(200, '{"ok":true,"active":true}', {})
        if url.endswith("/sessions/end"):
            assert kwargs["json_body"]["session_id"] == sessions[bearer]
            ended.add(bearer)
            return mod.HttpResult(200, '{"ok":true}', {})
        if bearer:
            assert bearer in sessions, "protected call before session registration"
            assert headers.get("X-CostFlow-Actor-Session-Id") == sessions[bearer]
            assert bearer not in ended
        if url.endswith("/auth/v1/health"):
            assert kwargs["headers"] == {"apikey": "public-anon-fixture"}
        else:
            assert "apikey" not in (kwargs.get("headers") or {})
        if method == "POST" and url.endswith("/auth/login"):
            login_order.append(str(kwargs["json_body"]["username"]))
        queue = responses[(method, url)]
        return queue.pop(0)

    monkeypatch.setattr(mod, "_request", fake_request)

    report = mod.build_smoke_report(
        base_url="https://srv/business-api",
        target="staging",
        auth_anon_key="public-anon-fixture",
        admin_username="admin",
        admin_password="admin-pass",
        editor_username="editor",
        editor_password="editor-pass",
        client_version="2.2.0",
        invalid_login_limit=3,
        ssl_context=None,
    )

    assert report.ready is True
    assert ended == {"Bearer admin-token", "Bearer editor-token"}
    assert "public-anon-fixture" not in json.dumps(report.to_dict())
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
    assert login_order[:2] == ["admin", "editor"]
    assert all(name.startswith("phase9-smoke-invalid-") for name in login_order[2:])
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
    machine = json.loads(Path(payload["artifacts"][0]["path"]).read_text(encoding="utf-8"))
    assert machine["formal_validation"]["passed"] is True


def test_successor_smoke_inputs_are_validated_by_release_tail(
    tmp_path: Path,
) -> None:
    files = _strict_signed_build_and_deploy(tmp_path)

    loaded = mod._load_product_recovery_inputs(
        signed_build_manifest_path=files["signed"],
        deploy_receipt_path=files["deploy"],
    )

    assert loaded["binding"] == files["binding"]
    assert loaded["asset_set_sha256"] == files["asset_set_sha256"]
    assert loaded["signed_build"]["release_version"] == RECOVERY_RELEASE_VERSION
    assert loaded["signed_build"]["previous_feed"]["bytes"] > 0
    assert loaded["deploy"]["schema"] == "costflow.product_recovery_deploy.v1"
    archive = Path(loaded["binding"]["source_archive_path"])
    assert archive.name == f"CostFlow-{RECOVERY_RELEASE_VERSION}-source.zip"
    assert archive.read_bytes() == f"exact {RECOVERY_RELEASE_VERSION} source".encode()


@pytest.mark.parametrize("role", ["signed", "deploy"])
@pytest.mark.parametrize("version", ["2.4.7-rc.1", "2.4.5", "99.0.0"],
                         ids=["current-candidate", "rollback", "unselected-release"])
def test_recovery_inputs_reject_a_version_outside_the_selected_release(tmp_path, role, version):
    files = _strict_signed_build_and_deploy(tmp_path)
    path = files[role]
    payload = json.loads(path.read_text())
    payload["release_version"] = version
    path.write_text(json.dumps(payload), encoding="utf-8")
    label = "signed build" if role == "signed" else "deploy evidence"
    with pytest.raises(ValueError, match=rf"^{label} release_version must equal 2\.4\.6$"):
        mod._load_product_recovery_inputs(
            signed_build_manifest_path=files["signed"],
            deploy_receipt_path=files["deploy"],
        )


@pytest.mark.parametrize("version", ["2.4.7-rc.1", "2.4.5", "99.0.0"],
                         ids=["current-candidate", "rollback", "unselected-release"])
def test_recovery_cli_rejects_unselected_versions_before_inputs_or_network(
        tmp_path, monkeypatch, capsys, version):
    monkeypatch.setattr(mod, "_parse_env", lambda _path: pytest.fail("Unselected release read env"))
    monkeypatch.setattr(mod, "_load_product_recovery_inputs",
                        lambda **_kwargs: pytest.fail("Unselected release loaded signing inputs"))
    monkeypatch.setattr(mod, "_cloud_ssl_context", lambda: pytest.fail("Unselected release set up TLS"))
    output = tmp_path / "smoke.json"
    with pytest.raises(SystemExit) as raised:
        mod.main(["--release-version", version, "--json-out", str(output)])
    assert raised.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
    assert not output.exists()


def test_product_recovery_smoke_report_is_tail_compatible(
    tmp_path: Path,
) -> None:
    files = _strict_signed_build_and_deploy(tmp_path)
    output = mod.write_product_recovery_report(
        _formal_report(),
        output_path=tmp_path / f"production-smoke-{RECOVERY_RELEASE_VERSION}.json",
        signed_build_manifest_path=files["signed"],
        deploy_receipt_path=files["deploy"],
    )

    payload = json.loads(output.read_text(encoding="utf-8"))
    descriptor = mod.release_226_tail._validate_phase(
        output,
        phase="smoke",
        binding=files["binding"],
        asset_set_sha256=files["asset_set_sha256"],
    )
    assert descriptor["schema"] == "costflow.product_recovery_smoke.v1"
    assert payload["release_version"] == descriptor["release_version"] == RECOVERY_RELEASE_VERSION
    assert payload["machine_artifact"]["bytes"] > 0
    assert payload["full_entry_smoke"]["hostname_verified"] is True


def test_successor_main_requires_signed_build_and_deploy_before_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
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
                "--release-version",
                RECOVERY_RELEASE_VERSION,
                "--target",
                "prod",
                "--base-url",
                "https://api.costflowx.com/business-api",
                "--json-out",
                str(tmp_path / "smoke.json"),
            ]
        )

    assert raised.value.code == 2
    assert (
        f"release {RECOVERY_RELEASE_VERSION} requires --signed-build-manifest and --deploy-receipt"
        in capsys.readouterr().err
    )
    assert not (tmp_path / "smoke.json").exists()


def test_successor_main_validates_release_chain_before_smoke_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signed = tmp_path / "signed.json"
    deploy_receipt = tmp_path / "deploy.json"
    signed.write_text("{}\n", encoding="utf-8")
    deploy_receipt.write_text("{}\n", encoding="utf-8")
    inputs = {
        "signed_build": {"path": str(signed.resolve())},
        "deploy": {"path": str(deploy_receipt.resolve())},
        "binding": _recovery_release_binding(tmp_path),
        "asset_set_sha256": SUCCESSOR_ASSET_SET_SHA256,
    }
    events: list[str] = []
    client_versions: list[str] = []
    monkeypatch.setattr(
        mod,
        "_parse_env",
        lambda _path: {
            "PHASE9_ADMIN_USERNAME": "admin",
            "PHASE9_ADMIN_RESET_PASSWORD": "admin-password",
            "PHASE9_TEST_EDITOR_USERNAME": "editor",
            "PHASE9_TEST_EDITOR_PASSWORD": "editor-password",
        },
    )
    monkeypatch.setattr(
        mod,
        "_load_product_recovery_inputs",
        lambda **_kwargs: events.append("validate") or inputs,
    )

    class Context:
        check_hostname = True

    monkeypatch.setattr(
        mod,
        "_cloud_ssl_context",
        lambda: events.append("ssl") or Context(),
    )
    def smoke(**kwargs):
        events.append("smoke")
        client_versions.append(kwargs["client_version"])
        return _formal_report()

    monkeypatch.setattr(mod, "build_smoke_report", smoke)
    output = tmp_path / "smoke-226.json"

    assert (
        mod.main(
            [
                "--release-version",
                RECOVERY_RELEASE_VERSION,
                "--target",
                "prod",
                "--base-url",
                "https://api.costflowx.com/business-api",
                "--signed-build-manifest",
                str(signed),
                "--deploy-receipt",
                str(deploy_receipt),
                "--json-out",
                str(output),
            ]
        )
        == 0
    )
    assert events[:3] == ["validate", "ssl", "smoke"]
    assert events[-1] == "validate"
    assert client_versions == [__version__]
    assert json.loads(output.read_text(encoding="utf-8"))["release_version"] == RECOVERY_RELEASE_VERSION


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
    index = next(index for index, check in enumerate(checks) if check.name == "write:diagnostics")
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
