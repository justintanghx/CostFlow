"""Run Phase 9 business_api smoke checks against the current deployment route.

This script is intentionally safe by default:

- it never mutates business rows
- the only default write smoke is a redacted diagnostics POST
- login lockout checks use a synthetic invalid username
- optional admin dry-run mutation validation exercises auth + routing without
  committing any business mutation
"""

# ruff: noqa: E402, I001

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import ssl
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from costflow import __version__  # noqa: E402
from costflow.services.cloud import _cloud_ssl_context  # noqa: E402
from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env  # noqa: E402
import release_226_tail  # noqa: E402
from scripts import cloud_dev, release_signing_preflight as signing  # noqa: E402
from release_promotion_manifest import _normalized_release_binding  # noqa: E402

DEFAULT_PLAN_DIR = ROOT / ".planning" / "2026-07-07-cloud-deploy-cutover"
DEFAULT_ARTIFACT_DIR = DEFAULT_PLAN_DIR / "artifacts"
DEFAULT_CLIENT_VERSION = __version__
DOMAIN_HEALTH_PATHS = {
    "supabase_auth": "/auth/v1/health",
    "business_api": "/business-api/health",
    "admin_api": "/admin-api/health",
    "ai_gateway": "/ai/health",
}
DOMAIN_HEALTH_URLS = {
    name: f"https://api.costflowx.com{path}" for name, path in DOMAIN_HEALTH_PATHS.items()
}
FORMAL_SMOKE_REQUIRED_STATIC_CHECKS = frozenset(
    {
        *(f"entry:{name}" for name in DOMAIN_HEALTH_PATHS),
        "public:health",
        "tls:system_public_ca",
        "tls:hostname_verified",
        "public:version",
        "security:docs_disabled",
        "security:openapi_disabled",
        "security:old_client_rejected",
        "security:missing_version_rejected",
        "security:missing_bearer_rejected",
        "security:invalid_login_lockout",
        "auth:admin_me",
        "session:admin_start",
        "session:admin_end",
        "read:impact_manifest",
        "write:mutation_validate",
        "auth:editor_me",
        "session:editor_start",
        "session:editor_end",
        "read:permissions_self",
        "read:projects",
        "read:vendors",
        "read:project_info",
        "read:cost_summary",
        "read:off_process_costs",
        "write:diagnostics",
    }
)
_INVALID_LOGIN_ATTEMPT_PREFIX = "security:invalid_login_attempt_"


@dataclass(frozen=True)
class SmokeCheck:
    name: str
    status: str
    detail: str
    status_code: int | None = None
    expected: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SmokeReport:
    generated_at: str
    target: str
    base_url: str
    checks: tuple[SmokeCheck, ...]
    blocking_failures: tuple[str, ...]
    ready: bool
    admin_username: str
    editor_username: str
    full_entry_smoke: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["checks"] = [item.to_dict() for item in self.checks]
        return payload


@dataclass(frozen=True)
class HttpResult:
    status_code: int | None
    body: str
    headers: dict[str, str]
    error: str = ""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    ssl_context: ssl.SSLContext | None = None,
    timeout: int = 15,
) -> HttpResult:
    payload = None
    request_headers = dict(headers or {})
    if json_body is not None:
        payload = json.dumps(json_body).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(
        url, data=payload, headers=request_headers, method=method.upper()
    )
    try:
        with urllib.request.urlopen(request, context=ssl_context, timeout=timeout) as response:
            return HttpResult(
                status_code=response.status,
                body=response.read().decode("utf-8", errors="replace"),
                headers=dict(response.headers.items()),
            )
    except urllib.error.HTTPError as exc:
        return HttpResult(
            status_code=exc.code,
            body=exc.read().decode("utf-8", errors="replace"),
            headers=dict(exc.headers.items()),
            error=f"HTTP {exc.code}",
        )
    except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError) as exc:
        return HttpResult(status_code=None, body="", headers={}, error=str(exc))


def _check(
    name: str,
    result: HttpResult,
    *,
    expect_status: int | tuple[int, ...],
    detail_ok: str,
    detail_fail: str,
) -> SmokeCheck:
    allowed = (expect_status,) if isinstance(expect_status, int) else expect_status
    ok = result.status_code in allowed
    detail = detail_ok if ok else f"{detail_fail}: observed {result.status_code or result.error}"
    return SmokeCheck(
        name=name,
        status="pass" if ok else "fail",
        detail=detail,
        status_code=result.status_code,
        expected="/".join(str(item) for item in allowed),
    )


def _skip(name: str, detail: str) -> SmokeCheck:
    return SmokeCheck(name=name, status="skip", detail=detail)


def _read_model_check(name: str, result: HttpResult, *, expected_read_model: str) -> SmokeCheck:
    if result.status_code != 200:
        return SmokeCheck(
            name=name,
            status="fail",
            detail=f"read model failed: observed {result.status_code or result.error}",
            status_code=result.status_code,
            expected="200",
        )
    try:
        payload = json.loads(result.body)
    except json.JSONDecodeError:
        return SmokeCheck(
            name=name,
            status="fail",
            detail="read model returned non-JSON body",
            status_code=result.status_code,
            expected="JSON envelope",
        )
    observed = str(payload.get("read_model") or "").strip()
    if observed != expected_read_model:
        return SmokeCheck(
            name=name,
            status="fail",
            detail=f"read model envelope mismatch: observed {observed or '<missing>'}",
            status_code=result.status_code,
            expected=expected_read_model,
        )
    if "payload" not in payload:
        return SmokeCheck(
            name=name,
            status="fail",
            detail="read model envelope is missing payload",
            status_code=result.status_code,
            expected="payload",
        )
    return SmokeCheck(
        name=name,
        status="pass",
        detail=f"{expected_read_model} read succeeded",
        status_code=result.status_code,
        expected=expected_read_model,
    )


def _base_url(values: dict[str, str], explicit_base_url: str) -> str:
    if explicit_base_url.strip():
        return explicit_base_url.strip().rstrip("/")
    supabase_url = str(values.get("PHASE9_SUPABASE_URL") or "").strip().rstrip("/")
    if not supabase_url:
        raise RuntimeError("PHASE9_SUPABASE_URL is missing and --base-url was not provided")
    return f"{supabase_url}/business-api"


def _public_health_urls(base_url: str, explicit_public_origin: str = "") -> dict[str, str]:
    if explicit_public_origin.strip():
        origin = explicit_public_origin.strip().rstrip("/")
    else:
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("business_api base URL must include an HTTP(S) origin")
        origin = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
    return {name: f"{origin}{path}" for name, path in DOMAIN_HEALTH_PATHS.items()}


def _version_headers(version: str, *, token: str = "", session_id: str = "") -> dict[str, str]:
    headers = {"X-CostFlow-Client-Version": version}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if session_id:
        headers["X-CostFlow-Actor-Session-Id"] = session_id
    return headers


def _session_check(
    admin_base_url: str, *, role: str, token: str, session_id: str,
    version: str, start: bool, ssl_context: ssl.SSLContext | None,
) -> SmokeCheck:
    """Use the same session registration/end routes as the shipping client."""
    body = {"session_id": session_id}
    if start:
        body.update(device_name="CostFlow release smoke", machine_id=session_id, app_version=version)
    result = _request(
        "POST", f"{admin_base_url}/sessions/{'heartbeat' if start else 'end'}",
        headers=_version_headers(version, token=token), json_body=body, ssl_context=ssl_context,
    )
    check = _check(
        f"session:{role}_{'start' if start else 'end'}", result, expect_status=200,
        detail_ok="smoke session registered" if start else "smoke session ended",
        detail_fail="smoke session lifecycle failed",
    )
    if check.status == "pass":
        try:
            payload = json.loads(result.body)
        except (ValueError, TypeError):
            payload = {}
        if not isinstance(payload, dict) or payload.get("ok") is not True or (start and payload.get("active") is not True):
            return SmokeCheck(check.name, "fail", "session response did not confirm authority", 200, "active session")
    return check


def _login(
    base_url: str,
    *,
    username: str,
    password: str,
    version: str,
    ssl_context: ssl.SSLContext | None,
) -> tuple[SmokeCheck, str]:
    result = _request(
        "POST",
        f"{base_url}/auth/login",
        headers=_version_headers(version),
        json_body={"username": username, "password": password},
        ssl_context=ssl_context,
    )
    if result.status_code != 200:
        return (
            SmokeCheck(
                name=f"login:{username}",
                status="fail",
                detail=f"login failed: observed {result.status_code or result.error}",
                status_code=result.status_code,
                expected="200",
            ),
            "",
        )
    try:
        payload = json.loads(result.body)
    except json.JSONDecodeError:
        return (
            SmokeCheck(
                name=f"login:{username}",
                status="fail",
                detail="login returned non-JSON body",
                status_code=result.status_code,
                expected="200",
            ),
            "",
        )
    token = str(payload.get("access_token") or "").strip()
    if not token:
        return (
            SmokeCheck(
                name=f"login:{username}",
                status="fail",
                detail="login response missing access_token",
                status_code=result.status_code,
                expected="200",
            ),
            "",
        )
    return (
        SmokeCheck(
            name=f"login:{username}",
            status="pass",
            detail="login succeeded",
            status_code=200,
            expected="200",
        ),
        token,
    )


def build_smoke_report(
    *,
    base_url: str,
    target: str,
    admin_username: str,
    admin_password: str,
    editor_username: str,
    editor_password: str,
    client_version: str,
    invalid_login_limit: int,
    public_origin: str = "",
    auth_anon_key: str = "",
    system_public_ca: bool = True,
    hostname_verified: bool = True,
    ssl_context: ssl.SSLContext | None = None,
    skip_credentialed: bool = False,
    skip_lockout_check: bool = False,
) -> SmokeReport:
    checks: list[SmokeCheck] = []
    public_urls = _public_health_urls(base_url, public_origin)
    public_results: dict[str, HttpResult] = {}
    observed_at = _utc_now().isoformat()
    for entry_name, url in public_urls.items():
        # The existing Supabase gateway requires the application's public anon
        # key even for Auth health. Do not change gateway policy or accept 401.
        headers = {"apikey": auth_anon_key} if entry_name == "supabase_auth" and auth_anon_key else None
        result = _request("GET", url, headers=headers, ssl_context=ssl_context)
        public_results[entry_name] = result
        checks.append(
            _check(
                f"entry:{entry_name}",
                result,
                expect_status=200,
                detail_ok=f"{entry_name} public entry is healthy",
                detail_fail=f"{entry_name} public entry is not healthy",
            )
        )
    checks.append(
        _check(
            "public:health",
            public_results["business_api"],
            expect_status=200,
            detail_ok="health endpoint is public",
            detail_fail="health endpoint is not public",
        )
    )
    checks.append(
        SmokeCheck(
            name="tls:system_public_ca",
            status="pass" if system_public_ca else "fail",
            detail=(
                "public smoke uses the system public CA store"
                if system_public_ca
                else "public smoke did not prove use of the system public CA store"
            ),
            expected="true",
        )
    )
    checks.append(
        SmokeCheck(
            name="tls:hostname_verified",
            status="pass" if hostname_verified else "fail",
            detail=(
                "public smoke verifies the requested hostname"
                if hostname_verified
                else "public smoke did not enable hostname verification"
            ),
            expected="true",
        )
    )
    checks.append(
        _check(
            "public:version",
            _request("GET", f"{base_url}/meta/version", ssl_context=ssl_context),
            expect_status=200,
            detail_ok="version endpoint is public",
            detail_fail="version endpoint is not public",
        )
    )
    checks.append(
        _check(
            "security:docs_disabled",
            _request("GET", f"{base_url}/docs", ssl_context=ssl_context),
            expect_status=404,
            detail_ok="docs endpoint is disabled",
            detail_fail="docs endpoint is unexpectedly exposed",
        )
    )
    checks.append(
        _check(
            "security:openapi_disabled",
            _request("GET", f"{base_url}/openapi.json", ssl_context=ssl_context),
            expect_status=404,
            detail_ok="openapi endpoint is disabled",
            detail_fail="openapi endpoint is unexpectedly exposed",
        )
    )
    checks.append(
        _check(
            "security:old_client_rejected",
            _request(
                "GET",
                f"{base_url}/impact/manifest",
                headers=_version_headers("2.1.99"),
                ssl_context=ssl_context,
            ),
            expect_status=426,
            detail_ok="old client version is rejected",
            detail_fail="old client version gate did not trigger",
        )
    )
    checks.append(
        _check(
            "security:missing_version_rejected",
            _request("GET", f"{base_url}/impact/manifest", ssl_context=ssl_context),
            expect_status=426,
            detail_ok="missing client version is rejected",
            detail_fail="missing client version gate did not trigger",
        )
    )
    checks.append(
        _check(
            "security:missing_bearer_rejected",
            _request(
                "GET",
                f"{base_url}/auth/me",
                headers=_version_headers(client_version),
                ssl_context=ssl_context,
            ),
            expect_status=401,
            detail_ok="protected endpoint rejects missing bearer token",
            detail_fail="protected endpoint did not reject missing bearer token",
        )
    )

    admin_token = ""
    if skip_credentialed:
        checks.extend(
            [
                _skip("login:admin", "credentialed checks skipped by request"),
                _skip("auth:admin_me", "credentialed checks skipped by request"),
                _skip("read:impact_manifest", "credentialed checks skipped by request"),
                _skip("write:mutation_validate", "credentialed checks skipped by request"),
            ]
        )
    elif admin_username and admin_password:
        login_check, admin_token = _login(
            base_url,
            username=admin_username,
            password=admin_password,
            version=client_version,
            ssl_context=ssl_context,
        )
        checks.append(login_check)
        if admin_token:
            admin_session_id = str(uuid.uuid4())
            checks.append(_session_check(
                public_urls["admin_api"].removesuffix("/health"), role="admin", token=admin_token,
                session_id=admin_session_id, version=client_version, start=True, ssl_context=ssl_context,
            ))
            checks.append(
                _check(
                    "auth:admin_me",
                    _request(
                        "GET",
                        f"{base_url}/auth/me",
                        headers=_version_headers(client_version, token=admin_token, session_id=admin_session_id),
                        ssl_context=ssl_context,
                    ),
                    expect_status=200,
                    detail_ok="admin /auth/me succeeded",
                    detail_fail="admin /auth/me failed",
                )
            )
            checks.append(
                _check(
                    "read:impact_manifest",
                    _request(
                        "GET",
                        f"{base_url}/impact/manifest",
                        headers=_version_headers(client_version, token=admin_token, session_id=admin_session_id),
                        ssl_context=ssl_context,
                    ),
                    expect_status=200,
                    detail_ok="impact manifest is readable with admin token",
                    detail_fail="impact manifest read failed",
                )
            )
            checks.append(
                _check(
                    "write:mutation_validate",
                    _request(
                        "POST",
                        f"{base_url}/mutations/validate",
                        headers=_version_headers(client_version, token=admin_token, session_id=admin_session_id),
                        json_body={
                            "operation": "delete",
                            "entity_type": "unknown",
                            "base_revision": 0,
                            "payload": {},
                            "client_mutation_id": "phase9-smoke-unknown",
                        },
                        ssl_context=ssl_context,
                    ),
                    expect_status=200,
                    detail_ok="mutation validate route is reachable with admin token",
                    detail_fail="mutation validate route failed",
                )
            )
            checks.append(_session_check(
                public_urls["admin_api"].removesuffix("/health"), role="admin", token=admin_token,
                session_id=admin_session_id, version=client_version, start=False, ssl_context=ssl_context,
            ))
        else:
            checks.extend(
                [
                    _skip("auth:admin_me", "admin login did not succeed"),
                    _skip("read:impact_manifest", "admin login did not succeed"),
                    _skip("write:mutation_validate", "admin login did not succeed"),
                ]
            )
    else:
        checks.extend(
            [
                _skip("login:admin", "admin credentials are missing"),
                _skip("auth:admin_me", "admin credentials are missing"),
                _skip("read:impact_manifest", "admin credentials are missing"),
                _skip("write:mutation_validate", "admin credentials are missing"),
            ]
        )

    editor_token = ""
    if skip_credentialed:
        checks.extend(
            [
                _skip("login:editor", "credentialed checks skipped by request"),
                _skip("auth:editor_me", "credentialed checks skipped by request"),
                _skip("read:permissions_self", "credentialed checks skipped by request"),
                _skip("read:projects", "credentialed checks skipped by request"),
                _skip("read:vendors", "credentialed checks skipped by request"),
                _skip("read:project_info", "credentialed checks skipped by request"),
                _skip("read:cost_summary", "credentialed checks skipped by request"),
                _skip("read:off_process_costs", "credentialed checks skipped by request"),
                _skip("write:diagnostics", "credentialed checks skipped by request"),
            ]
        )
    elif editor_username and editor_password:
        login_check, editor_token = _login(
            base_url,
            username=editor_username,
            password=editor_password,
            version=client_version,
            ssl_context=ssl_context,
        )
        checks.append(login_check)
        if editor_token:
            editor_session_id = str(uuid.uuid4())
            checks.append(_session_check(
                public_urls["admin_api"].removesuffix("/health"), role="editor", token=editor_token,
                session_id=editor_session_id, version=client_version, start=True, ssl_context=ssl_context,
            ))
            checks.append(
                _check(
                    "auth:editor_me",
                    _request(
                        "GET",
                        f"{base_url}/auth/me",
                        headers=_version_headers(client_version, token=editor_token, session_id=editor_session_id),
                        ssl_context=ssl_context,
                    ),
                    expect_status=200,
                    detail_ok="editor /auth/me succeeded",
                    detail_fail="editor /auth/me failed",
                )
            )
            checks.append(
                _read_model_check(
                    "read:permissions_self",
                    _request(
                        "GET",
                        f"{base_url}/read-models/permissions/self",
                        headers=_version_headers(client_version, token=editor_token, session_id=editor_session_id),
                        ssl_context=ssl_context,
                    ),
                    expected_read_model="permission_self",
                )
            )
            read_model_endpoints = (
                ("read:projects", "/read-models/projects", "project_master"),
                ("read:vendors", "/read-models/vendors", "vendor_master"),
                ("read:project_info", "/read-models/project-info", "project_info"),
                ("read:cost_summary", "/read-models/cost-summary", "cost_summary"),
                ("read:off_process_costs", "/read-models/off-process-costs", "off_process_costs"),
            )
            for check_name, path, expected_read_model in read_model_endpoints:
                checks.append(
                    _read_model_check(
                        check_name,
                        _request(
                            "GET",
                            f"{base_url}{path}",
                            headers=_version_headers(client_version, token=editor_token, session_id=editor_session_id),
                            ssl_context=ssl_context,
                        ),
                        expected_read_model=expected_read_model,
                    )
                )
            checks.append(
                _check(
                    "write:diagnostics",
                    _request(
                        "POST",
                        f"{base_url}/diagnostics/client-errors",
                        headers=_version_headers(client_version, token=editor_token, session_id=editor_session_id),
                        json_body={
                            "severity": "info",
                            "component": "phase9-smoke",
                            "message": "phase9 smoke diagnostics write",
                            "context": {"surface": "phase9_business_api_smoke.py"},
                            "redacted": True,
                        },
                        ssl_context=ssl_context,
                    ),
                    expect_status=200,
                    detail_ok="diagnostics write succeeded",
                    detail_fail="diagnostics write failed",
                )
            )
            checks.append(_session_check(
                public_urls["admin_api"].removesuffix("/health"), role="editor", token=editor_token,
                session_id=editor_session_id, version=client_version, start=False, ssl_context=ssl_context,
            ))
        else:
            checks.extend(
                [
                    _skip("auth:editor_me", "editor login did not succeed"),
                    _skip("read:permissions_self", "editor login did not succeed"),
                    _skip("read:projects", "editor login did not succeed"),
                    _skip("read:vendors", "editor login did not succeed"),
                    _skip("read:project_info", "editor login did not succeed"),
                    _skip("read:cost_summary", "editor login did not succeed"),
                    _skip("read:off_process_costs", "editor login did not succeed"),
                    _skip("write:diagnostics", "editor login did not succeed"),
                ]
            )
    else:
        checks.extend(
            [
                _skip("login:editor", "editor credentials are missing"),
                _skip("auth:editor_me", "editor credentials are missing"),
                _skip("read:permissions_self", "editor credentials are missing"),
                _skip("read:projects", "editor credentials are missing"),
                _skip("read:vendors", "editor credentials are missing"),
                _skip("read:project_info", "editor credentials are missing"),
                _skip("read:cost_summary", "editor credentials are missing"),
                _skip("read:off_process_costs", "editor credentials are missing"),
                _skip("write:diagnostics", "editor credentials are missing"),
            ]
        )

    # Run the synthetic lockout burst last. Production limits may aggregate by
    # source IP, so exercising it first can make valid admin/editor logins
    # return a false 429 and invalidate the release smoke itself.
    if skip_lockout_check:
        checks.append(_skip("security:invalid_login_lockout", "lockout check skipped by request"))
    else:
        invalid_username = f"phase9-smoke-invalid-{target}"
        invalid_password = "bad-password"
        lock_observed = False
        invalid_attempts = max(1, invalid_login_limit) + 2
        for attempt in range(1, invalid_attempts + 1):
            result = _request(
                "POST",
                f"{base_url}/auth/login",
                headers=_version_headers(client_version),
                json_body={"username": invalid_username, "password": invalid_password},
                ssl_context=ssl_context,
            )
            if result.status_code == 429:
                lock_observed = True
                checks.append(
                    SmokeCheck(
                        name=f"security:invalid_login_attempt_{attempt}",
                        status="pass",
                        detail=f"login lockout observed on attempt {attempt}",
                        status_code=result.status_code,
                        expected=f"429 within {invalid_attempts} attempts",
                    )
                )
                checks.append(
                    SmokeCheck(
                        name="security:invalid_login_lockout",
                        status="pass",
                        detail=f"login lockout was observed on attempt {attempt}",
                        status_code=result.status_code,
                        expected=f"429 within {invalid_attempts} attempts",
                    )
                )
                break
            checks.append(
                _check(
                    f"security:invalid_login_attempt_{attempt}",
                    result,
                    expect_status=401,
                    detail_ok=f"invalid login attempt {attempt} returned pre-lock rejection",
                    detail_fail=f"invalid login attempt {attempt} returned unexpected status",
                )
            )
        if not lock_observed:
            checks.append(
                SmokeCheck(
                    name="security:invalid_login_lockout",
                    status="fail",
                    detail=f"lockout was not observed within {invalid_attempts} invalid attempts",
                    expected=f"429 within {invalid_attempts} attempts",
                )
            )

    blocking = tuple(check.name for check in checks if check.status == "fail")
    full_entry_smoke = {
        "urls": public_urls,
        "system_public_ca": system_public_ca,
        "hostname_verified": hostname_verified,
        "observed_at": observed_at,
        "results": {
            name: {
                "url": public_urls[name],
                "status_code": result.status_code,
                "passed": result.status_code == 200,
            }
            for name, result in public_results.items()
        },
    }
    return SmokeReport(
        generated_at=_utc_now().isoformat(),
        target=target,
        base_url=base_url,
        checks=tuple(checks),
        blocking_failures=blocking,
        ready=not blocking,
        admin_username=admin_username,
        editor_username=editor_username,
        full_entry_smoke=full_entry_smoke,
    )


def _formal_smoke_failures(report: SmokeReport, *, target: str = "prod") -> tuple[str, ...]:
    failures: list[str] = []
    if report.target != target:
        failures.append(f"formal smoke target must equal {target}")
    if not report.admin_username or not report.editor_username:
        failures.append("formal smoke must identify both credentialed accounts")
    required = {
        *FORMAL_SMOKE_REQUIRED_STATIC_CHECKS,
        f"login:{report.admin_username}",
        f"login:{report.editor_username}",
    }
    by_name: dict[str, SmokeCheck] = {}
    duplicates: set[str] = set()
    invalid_attempts = 0
    for check in report.checks:
        if check.name in by_name:
            duplicates.add(check.name)
        by_name[check.name] = check
        if check.name.startswith(_INVALID_LOGIN_ATTEMPT_PREFIX):
            suffix = check.name.removeprefix(_INVALID_LOGIN_ATTEMPT_PREFIX)
            if suffix.isdigit() and int(suffix) >= 1:
                invalid_attempts += 1
            else:
                failures.append(f"formal smoke has invalid lockout attempt name: {check.name}")
        elif check.name not in required:
            failures.append(f"formal smoke has unexpected check: {check.name}")
    if duplicates:
        failures.append(
            "formal smoke has duplicate checks: " + ",".join(sorted(duplicates))
        )
    missing = required - set(by_name)
    if missing:
        failures.append("formal smoke is missing checks: " + ",".join(sorted(missing)))
    if invalid_attempts < 1:
        failures.append("formal smoke has no invalid-login attempt evidence")
    for name, check in sorted(by_name.items()):
        if check.status != "pass":
            failures.append(f"formal smoke check is not pass: {name}")
    if report.blocking_failures:
        failures.append("formal smoke report contains blocking failures")
    if report.ready is not True:
        failures.append("formal smoke report is not ready")
    return tuple(dict.fromkeys(failures))


def write_report(report: SmokeReport, *, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return output_path


def write_release_report(
    report: SmokeReport,
    *,
    output_path: Path,
    business_scenario_path: Path,
) -> Path:
    if report.target != "prod":
        raise ValueError("release smoke evidence requires target=prod")
    scenario = json.loads(business_scenario_path.resolve().read_text(encoding="utf-8"))
    binding = _normalized_release_binding(
        scenario.get("release_identity") if isinstance(scenario, dict) else None,
        label="production smoke BUSINESS scenario release_identity",
        require_archive_file=True,
    )
    output = output_path.resolve()
    machine = output.with_name(f"{output.stem}.machine.json")
    if output.exists() or machine.exists():
        raise ValueError("production smoke evidence outputs must not already exist")
    machine.parent.mkdir(parents=True, exist_ok=True)
    formal_failures = _formal_smoke_failures(report)
    machine_payload = report.to_dict()
    machine_payload["formal_validation"] = {
        "schema": "costflow.production_smoke_machine.v1",
        "required_static_checks": sorted(FORMAL_SMOKE_REQUIRED_STATIC_CHECKS),
        "passed": not formal_failures,
        "failures": list(formal_failures),
    }
    machine_payload["blocking_failures"] = list(
        dict.fromkeys((*report.blocking_failures, *formal_failures))
    )
    machine_payload["ready"] = not machine_payload["blocking_failures"]
    machine.write_text(
        json.dumps(machine_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    machine_sha = hashlib.sha256(machine.read_bytes()).hexdigest()
    payload = {
        "schema": "costflow.release_evidence.v1",
        "evidence_type": "production_smoke",
        "release_version": "2.2.2",
        "binding": binding,
        "terminal_status": "passed" if machine_payload["ready"] else "failed",
        "ready": machine_payload["ready"],
        "generated_at": report.generated_at,
        "full_entry_smoke": report.full_entry_smoke,
        "blocking_failures": machine_payload["blocking_failures"],
        "artifacts": [
            {
                "label": "production_smoke_machine_result",
                "path": str(machine),
                "size": machine.stat().st_size,
                "sha256": machine_sha,
            }
        ],
    }
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return output


def _load_product_recovery_inputs(
    *,
    signed_build_manifest_path: Path,
    deploy_receipt_path: Path,
    selected_handoff_path: Path | None = None,
    selected_handoff_sha256: str | None = None,
    selected_artifact_root: Path | None = None,
    target: str = "prod",
) -> dict[str, Any]:
    """Validate the signed current build and matching deploy terminal receipt."""

    selection = (selected_handoff_path, selected_handoff_sha256, selected_artifact_root)
    selected = any(value is not None for value in selection)
    if selected and not all(value is not None for value in selection):
        raise ValueError("selected handoff, SHA-256 and artifact root are all required")
    version_options = {}
    phase_options = {}
    if selected:
        context, loaded = signing.verify_prepared_handoff(*selection)
        source = loaded["policy"]["source"]
        version = source["release_version"]
        number = r"(?:0|[1-9][0-9]*)"
        if target not in {"prod", "staging"} or re.fullmatch(
            rf"{number}\.{number}\.{number}(?:-rc\.[1-9][0-9]*)?", version
        ) is None or (target == "prod" and "-rc." in version):
            raise ValueError("selected source requires a stable production version or staging stable/rc version")
        source_env = {**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"}
        actual_commit = cloud_dev.git_preflight(
            ROOT, "rev-parse", f'{source["commit"]}^{{commit}}', env=source_env,
            phase="smoke.source.commit").strip()
        if actual_commit != source["commit"]:
            raise ValueError("selected source requires an exact retained Git commit")
        actual_tree = cloud_dev.git_preflight(
            ROOT, "rev-parse", f'{source["commit"]}^{{tree}}', env=source_env, phase="smoke.source.tree").strip()
        if actual_tree != source["tree"]:
            raise ValueError("selected source tree differs from the retained Git commit")
        from costflow.services.package_content import package_content_digest

        inventory = cloud_dev.git_preflight(
            ROOT, "ls-tree", "-rl", "--full-tree", source["commit"], env=source_env,
            phase="smoke.source.inventory").splitlines()
        sizes = []
        for row in inventory:
            fields = row.partition("\t")[0].split()
            if len(fields) != 4 or fields[1] != "blob" or not fields[3].isdigit():
                raise ValueError("selected Git source contains an unsupported entry")
            sizes.append(int(fields[3]))
        if not 0 < len(sizes) <= signing.MAX_FILES or sum(sizes) > signing.MAX_BYTES:
            raise ValueError("selected Git source exceeds the archive bound")
        # Compare every archived source member; Git's ZIP compression may differ
        # between platforms, so its transport hash is not the content identity.
        with tempfile.TemporaryDirectory(prefix="costflow-smoke-source-") as directory:
            retained = Path(directory) / "source.zip"
            cloud_dev.git_preflight(ROOT, "archive", "--format=zip", f"--output={retained}",
                                    source["commit"], env=source_env, phase="smoke.source.archive")
            if package_content_digest(retained) != package_content_digest(Path(context["source_archive"]["path"])):
                raise ValueError("selected source archive differs from the retained Git commit")
        code = cloud_dev.git_preflight(ROOT, "show", f'{source["commit"]}:costflow/__init__.py',
                                      env=source_env, phase="smoke.source.version")
        matches = re.findall(r'^__version__\s*=\s*"([^"]+)"\s*$', code, re.MULTILINE)
        if matches != [version]:
            raise ValueError("selected source version differs from the retained Git commit")
        version = matches[0]
        signing._ordinary(signed_build_manifest_path)
        signing._ordinary(deploy_receipt_path)
        signed_pin = signing._sha256(signed_build_manifest_path)
        deploy_pin = signing._sha256(deploy_receipt_path)
        raw_signed = signing._json(signed_build_manifest_path, signed_pin)
        previous_path = signing._bound_public_file(raw_signed["previous_feed"])
        _, previous_rows = release_226_tail._load_feed_rows(previous_path, label="selected previous feed")
        previous = max(previous_rows, key=lambda row: release_226_tail._version_key(
            row["version"], label="selected baseline"))["version"]
        version_options = {"release_version": version, "previous_version": previous,
                           "candidate_prerelease": target == "staging"}
        phase_options = {"release_version": version, "target": target}
    signed, binding, assets, asset_set_sha256 = release_226_tail._validate_signed_build(
        signed_build_manifest_path, **version_options)
    deploy = release_226_tail._validate_phase(
        deploy_receipt_path,
        phase="deploy",
        binding=binding,
        asset_set_sha256=asset_set_sha256,
        **phase_options,
    )
    result = {
        "signed_build": signed,
        "deploy": deploy,
        "binding": binding,
        "asset_set_sha256": asset_set_sha256,
    }
    if selected:
        expected_binding = {key: source[key] for key in ("commit", "tree")}
        expected_binding.update(source_archive_path=str(Path(context["source_archive"]["path"]).resolve()),
                                source_archive_sha256=context["source_archive"]["sha256"])
        if binding != expected_binding or signed["signer_thumbprint"] != loaded["policy"]["signer"]["thumbprint"]:
            raise ValueError("selected source/archive/signer differs from the signed artifact")
        if signed["full_gate"]["status"] != "passed":
            raise ValueError("selected smoke requires a passed full gate")
        gate = signing._json(Path(signed["full_gate"]["path"]), signed["full_gate"]["sha256"])
        if (gate.get("schema") != "costflow.quality_gate.v2" or gate.get("terminal_status") != "passed"
                or gate.get("source_commit") != source["commit"] or gate.get("source_tree") != source["tree"]):
            raise ValueError("selected full gate source/terminal differs")
        by_label = {row["label"]: row for row in assets}
        full = Path(by_label["full_nupkg"]["path"])
        import xml.etree.ElementTree as ET

        package_content_digest(full)
        with zipfile.ZipFile(full) as archive:
            additions = []
            nuspecs = []
            for info in archive.infolist():
                if info.is_dir() or info.filename.startswith("lib/app/"):
                    continue
                if not 0 < info.file_size <= signing.MAX_JSON:
                    raise ValueError("selected package metadata exceeds its bound")
                raw = archive.read(info)
                additions.append({"path": info.filename, "bytes": len(raw),
                                  "sha256": hashlib.sha256(raw).hexdigest()})
                if "/" not in info.filename and info.filename.endswith(".nuspec"):
                    nuspecs.append(raw)
            if len(nuspecs) != 1 or archive.read("lib/app/_internal/_baked_version.txt").decode().strip() != version:
                raise ValueError("selected package baked version or NuGet identity differs")
            metadata = ET.fromstring(nuspecs[0]).find("{*}metadata")
            if metadata is None or [node.text for node in metadata.findall("{*}id")] != ["CostFlow"] or [
                node.text for node in metadata.findall("{*}version")
            ] != [version]:
                raise ValueError("selected package NuGet identity differs")
        receipt = loaded["readback"]
        full_readback = signing.verify_packaged_tree(receipt, full, "full_nupkg", additions)
        layout = "velopack_portable" if {"Squirrel.exe", "CostFlow_ExecutionStub.exe", "sq.version"} <= {
            row["path"] for row in receipt["files"]} else "portable"
        portable_readback = signing.verify_packaged_tree(
            receipt, Path(by_label["portable"]["path"]), layout)
        if (full_readback["sha256"] != by_label["full_nupkg"]["sha256"]
                or portable_readback["sha256"] != by_label["portable"]["sha256"]):
            raise ValueError("selected package bytes changed after manifest validation")
        signing._json(signed_build_manifest_path, signed_pin)
        signing._json(deploy_receipt_path, deploy_pin)
        signing.verify_prepared_handoff(*selection)
        result.update(release_version=version, previous_version=previous, target=target,
                      selected_source={"handoff_path": str(selected_handoff_path.resolve()),
                                       "handoff_sha256": selected_handoff_sha256,
                                       "artifact_root": str(selected_artifact_root.resolve())},
                      full_package=full_readback, portable_package=portable_readback)
    return result


def _validate_selected_smoke_route(report: SmokeReport) -> None:
    parsed = urllib.parse.urlsplit(report.base_url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.port == 0
            or parsed.username is not None or parsed.password is not None
            or parsed.path != "/business-api" or parsed.query or parsed.fragment):
        raise ValueError("selected smoke requires an explicit HTTPS business-api endpoint")
    if report.target == "prod":
        if report.base_url != "https://api.costflowx.com/business-api":
            raise ValueError("selected production smoke requires the production endpoint")
    elif parsed.hostname.casefold().rstrip(".") == "api.costflowx.com":
        raise ValueError("selected staging smoke must not use the production endpoint")
    entry = report.full_entry_smoke
    if (entry.get("urls") != _public_health_urls(report.base_url)
            or entry.get("system_public_ca") is not True or entry.get("hostname_verified") is not True):
        raise ValueError("selected smoke entry/TLS route differs")
    if not isinstance(entry.get("results", {}), dict):
        raise ValueError("selected smoke result route differs")
    if any(not isinstance(row, dict) or row.get("url") != entry["urls"].get(name)
           for name, row in entry.get("results", {}).items()):
        raise ValueError("selected smoke result route differs")


def write_product_recovery_report(
    report: SmokeReport,
    *,
    output_path: Path,
    signed_build_manifest_path: Path,
    deploy_receipt_path: Path,
    selected_handoff_path: Path | None = None,
    selected_handoff_sha256: str | None = None,
    selected_artifact_root: Path | None = None,
    expected_inputs: dict[str, Any] | None = None,
) -> Path:
    """Write a detailed smoke receipt accepted directly by the current release tail."""

    selected = selected_handoff_path is not None
    if not selected and report.target != "prod":
        raise ValueError("product recovery smoke evidence requires target=prod")
    release_inputs = _load_product_recovery_inputs(
        signed_build_manifest_path=signed_build_manifest_path,
        deploy_receipt_path=deploy_receipt_path,
        selected_handoff_path=selected_handoff_path,
        selected_handoff_sha256=selected_handoff_sha256,
        selected_artifact_root=selected_artifact_root,
        target=report.target,
    )
    if selected:
        _validate_selected_smoke_route(report)
        if expected_inputs is not None and release_inputs != expected_inputs:
            raise ValueError("selected smoke inputs changed after network checks")
    output = output_path.resolve()
    machine = output.with_name(f"{output.stem}.machine.json")
    if selected and output.is_relative_to(selected_artifact_root.resolve()):
        raise ValueError("selected smoke outputs must be outside the signed artifact root")
    if output.exists() or machine.exists():
        raise ValueError("production smoke evidence outputs must not already exist")
    machine.parent.mkdir(parents=True, exist_ok=True)
    formal_failures = _formal_smoke_failures(report, target=report.target if selected else "prod")
    machine_payload = report.to_dict()
    machine_payload["formal_validation"] = {
        "schema": "costflow.production_smoke_machine.v1",
        "required_static_checks": sorted(FORMAL_SMOKE_REQUIRED_STATIC_CHECKS),
        "passed": not formal_failures,
        "failures": list(formal_failures),
    }
    machine_payload["blocking_failures"] = list(
        dict.fromkeys((*report.blocking_failures, *formal_failures))
    )
    machine_payload["ready"] = not machine_payload["blocking_failures"]
    with machine.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(machine_payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    machine_descriptor = {
        "path": str(machine),
        "bytes": machine.stat().st_size,
        "sha256": hashlib.sha256(machine.read_bytes()).hexdigest(),
    }
    payload = {
        "schema": ("costflow.product_recovery_staging_smoke.v1"
                   if selected and report.target == "staging" else "costflow.product_recovery_smoke.v1"),
        "release_version": release_inputs.get("release_version", release_226_tail.RELEASE_VERSION),
        "binding": dict(release_inputs["binding"]),
        "asset_set_sha256": release_inputs["asset_set_sha256"],
        "terminal_status": "passed" if machine_payload["ready"] else "failed",
        "ready": machine_payload["ready"],
        "generated_at": report.generated_at,
        "signed_build": dict(release_inputs["signed_build"]),
        "deploy_receipt": dict(release_inputs["deploy"]),
        "full_entry_smoke": report.full_entry_smoke,
        "blocking_failures": machine_payload["blocking_failures"],
        "machine_artifact": machine_descriptor,
        "artifacts": [
            {
                "label": "production_smoke_machine_result",
                **machine_descriptor,
            }
        ],
    }
    if selected:
        payload.update(target=report.target,
                       claim_scope="staging_smoke" if report.target == "staging" else "production_smoke",
                       selected_source=release_inputs["selected_source"],
                       previous_version=release_inputs["previous_version"],
                       packaged_source_readback={key: release_inputs[key]
                                                for key in ("full_package", "portable_package")},
                       receipt_authenticated=False, native_signing_qualified=False)
    with output.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run safe smoke checks against business_api.")
    parser.add_argument(
        "--release-version",
        choices=("2.2.2", release_226_tail.RELEASE_VERSION),
        default=None,
    )
    parser.add_argument(
        "--target", default="current", help="Label for the current route under test."
    )
    parser.add_argument("--base-url", default="", help="Explicit business_api base URL.")
    parser.add_argument(
        "--public-origin",
        default="",
        help="Explicit shared public origin for Auth/Business/Admin/AI health checks.",
    )
    parser.add_argument(
        "--env-file",
        default=str(DEFAULT_ENV_PATH),
        help="Local env file used to resolve default usernames/passwords and base URL.",
    )
    parser.add_argument(
        "--client-version",
        default=None,
        help="Client version header used for smoke requests.",
    )
    parser.add_argument(
        "--invalid-login-limit",
        type=int,
        default=5,
        help="Expected login failure limit before the synthetic invalid user is locked.",
    )
    parser.add_argument("--admin-username", default="", help="Override admin username.")
    parser.add_argument("--admin-password", default="", help="Override admin password.")
    parser.add_argument("--editor-username", default="", help="Override editor username.")
    parser.add_argument("--editor-password", default="", help="Override editor password.")
    parser.add_argument(
        "--skip-credentialed",
        action="store_true",
        help="Skip real admin/editor login checks and run public/security checks only.",
    )
    parser.add_argument(
        "--skip-lockout-check",
        action="store_true",
        help="Skip synthetic invalid-login lockout checks.",
    )
    parser.add_argument(
        "--json-out",
        default="",
        help="Optional JSON output path. Defaults to the active plan artifacts directory.",
    )
    parser.add_argument(
        "--business-scenario",
        type=Path,
        default=None,
        help="Formal BUSINESS scenario whose complete release identity binds prod smoke.",
    )
    parser.add_argument("--signed-build-manifest", type=Path, default=None)
    parser.add_argument("--deploy-receipt", type=Path, default=None)
    parser.add_argument("--selected-handoff", type=Path, default=None)
    parser.add_argument("--selected-handoff-sha256", default=None)
    parser.add_argument("--selected-artifact-root", type=Path, default=None)
    args = parser.parse_args(argv)

    selection = (args.selected_handoff, args.selected_handoff_sha256, args.selected_artifact_root)
    selected = any(value is not None for value in selection)
    if selected and (not all(value is not None for value in selection)
                     or args.release_version is not None or args.business_scenario is not None):
        parser.error("selected handoff/hash/root are required together; release version derives from that source")
    client_version_override = args.client_version
    args.release_version = args.release_version or "2.2.2"
    args.client_version = args.client_version or DEFAULT_CLIENT_VERSION

    env_values = _parse_env(Path(args.env_file))
    base_url = _base_url(env_values, args.base_url)
    admin_username = args.admin_username or str(
        env_values.get("PHASE9_ADMIN_USERNAME") or ""
    ).strip()
    admin_password = args.admin_password or str(
        env_values.get("PHASE9_ADMIN_RESET_PASSWORD") or ""
    ).strip()
    editor_username = args.editor_username or str(
        env_values.get("PHASE9_TEST_EDITOR_USERNAME") or ""
    ).strip()
    editor_password = args.editor_password or str(
        env_values.get("PHASE9_TEST_EDITOR_PASSWORD") or ""
    ).strip()
    product_recovery_inputs: dict[str, Any] | None = None
    if selected:
        if args.signed_build_manifest is None or args.deploy_receipt is None:
            parser.error("selected smoke requires --signed-build-manifest and --deploy-receipt")
        product_recovery_inputs = _load_product_recovery_inputs(
            signed_build_manifest_path=args.signed_build_manifest, deploy_receipt_path=args.deploy_receipt,
            selected_handoff_path=args.selected_handoff, selected_handoff_sha256=args.selected_handoff_sha256,
            selected_artifact_root=args.selected_artifact_root, target=args.target)
        # A helper's own application version is not the selected deployed version.
        if client_version_override is not None and client_version_override != product_recovery_inputs["release_version"]:
            parser.error("client version must equal the selected source version")
        args.client_version = product_recovery_inputs["release_version"]
    elif args.release_version == release_226_tail.RELEASE_VERSION:
        if args.signed_build_manifest is None or args.deploy_receipt is None:
            parser.error(
                f"release {release_226_tail.RELEASE_VERSION} requires --signed-build-manifest and --deploy-receipt"
            )
        product_recovery_inputs = _load_product_recovery_inputs(
            signed_build_manifest_path=args.signed_build_manifest,
            deploy_receipt_path=args.deploy_receipt,
        )
    elif args.signed_build_manifest is not None or args.deploy_receipt is not None:
        parser.error(f"current release inputs require --release-version {release_226_tail.RELEASE_VERSION}")
    if args.business_scenario is not None or product_recovery_inputs is not None:
        formal_input_failures = []
        if args.target != "prod" and not (selected and args.target == "staging"):
            formal_input_failures.append("--target must equal prod")
        if args.skip_credentialed or args.skip_lockout_check:
            formal_input_failures.append("formal smoke does not allow skip flags")
        if not all((admin_username, admin_password, editor_username, editor_password)):
            formal_input_failures.append(
                "formal smoke requires admin/editor usernames and passwords"
            )
        if formal_input_failures:
            parser.error("; ".join(formal_input_failures))
    ssl_context = _cloud_ssl_context()
    if selected:
        _validate_selected_smoke_route(SmokeReport(
            generated_at="", target=args.target, base_url=base_url, checks=(), blocking_failures=(),
            ready=False, admin_username=admin_username, editor_username=editor_username,
            full_entry_smoke={"urls": _public_health_urls(base_url, args.public_origin),
                              "system_public_ca": True, "hostname_verified": bool(ssl_context.check_hostname)}))
    report = build_smoke_report(
        base_url=base_url,
        public_origin=args.public_origin,
        auth_anon_key=str(env_values.get("PHASE9_SUPABASE_ANON_KEY") or "").strip(),
        target=args.target,
        admin_username=admin_username,
        admin_password=admin_password,
        editor_username=editor_username,
        editor_password=editor_password,
        client_version=args.client_version,
        invalid_login_limit=args.invalid_login_limit,
        system_public_ca=True,
        hostname_verified=bool(getattr(ssl_context, "check_hostname", False)),
        ssl_context=ssl_context,
        skip_credentialed=args.skip_credentialed,
        skip_lockout_check=args.skip_lockout_check,
    )
    stamp = _utc_now().strftime("%Y%m%dT%H%M%SZ")
    output_path = (
        Path(args.json_out)
        if args.json_out
        else DEFAULT_ARTIFACT_DIR / f"phase9_business_api_smoke_{args.target}_{stamp}.json"
    )
    if product_recovery_inputs is not None:
        assert args.signed_build_manifest is not None
        assert args.deploy_receipt is not None
        selected_options = {}
        if selected:
            selected_options = {"selected_handoff_path": args.selected_handoff,
                                "selected_handoff_sha256": args.selected_handoff_sha256,
                                "selected_artifact_root": args.selected_artifact_root,
                                "expected_inputs": product_recovery_inputs}
        release_output = write_product_recovery_report(
            report,
            output_path=output_path,
            signed_build_manifest_path=args.signed_build_manifest,
            deploy_receipt_path=args.deploy_receipt,
            **selected_options,
        )
        release_payload = json.loads(release_output.read_text(encoding="utf-8"))
        ready = release_payload.get("ready") is True
    elif args.business_scenario is not None:
        release_output = write_release_report(
            report,
            output_path=output_path,
            business_scenario_path=args.business_scenario,
        )
        release_payload = json.loads(release_output.read_text(encoding="utf-8"))
        ready = release_payload.get("ready") is True
    else:
        write_report(report, output_path=output_path)
        ready = report.ready
    print(output_path)
    return 0 if ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
