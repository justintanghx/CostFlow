"""Phase 9A final pre-release sanity gate.

This is intentionally small. It is not a full security scan; it checks only the
Phase 9A release-blocking constraints and evidence boundaries agreed for the
cloud cutover.
"""

from __future__ import annotations

import argparse
import json
import re
import ssl
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import phase9_encoding_guard  # noqa: E402
from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env  # noqa: E402
from phase9_release_reproducibility import collect_reproducibility_evidence  # noqa: E402

from costflow import __version__  # noqa: E402
from costflow.services.cloud import _cloud_ssl_context  # noqa: E402

DEFAULT_PLAN_DIR = ROOT / ".planning" / "2026-07-07-cloud-deploy-cutover"
DEFAULT_ARTIFACT_DIR = DEFAULT_PLAN_DIR / "artifacts"


@dataclass(frozen=True)
class GateCheck:
    id: int
    name: str
    status: str
    detail: str
    evidence: str = ""
    expected: str = ""
    observed: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class GateReport:
    generated_at: str
    plan_dir: str
    business_api_base_url: str
    admin_api_base_url: str
    checks: tuple[GateCheck, ...]
    blocking_failures: tuple[str, ...]
    ready: bool

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["checks"] = [check.to_dict() for check in self.checks]
        return payload


@dataclass(frozen=True)
class HttpResult:
    status_code: int | None
    body: str = ""
    error: str = ""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _read_text(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        text = path.read_text(encoding="utf-8-sig")
    return text.lstrip("\ufeff")


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(_read_text(path))


def _latest_file(artifact_dir: Path, pattern: str) -> Path | None:
    files = sorted(artifact_dir.glob(pattern), key=lambda item: item.stat().st_mtime, reverse=True)
    return files[0] if files else None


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
    request = urllib.request.Request(url, data=payload, headers=request_headers, method=method)
    try:
        with urllib.request.urlopen(request, context=ssl_context, timeout=timeout) as response:
            return HttpResult(
                status_code=getattr(response, "status", 200),
                body=response.read().decode("utf-8", errors="replace"),
            )
    except urllib.error.HTTPError as exc:
        return HttpResult(
            status_code=exc.code,
            body=exc.read().decode("utf-8", errors="replace"),
            error=f"HTTP {exc.code}",
        )
    except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError) as exc:
        return HttpResult(status_code=None, error=str(exc))


def _pass(check_id: int, name: str, detail: str, *, evidence: str = "") -> GateCheck:
    return GateCheck(check_id, name, "pass", detail, evidence=evidence)


def _fail(
    check_id: int,
    name: str,
    detail: str,
    *,
    evidence: str = "",
    expected: str = "",
    observed: str = "",
) -> GateCheck:
    return GateCheck(
        check_id,
        name,
        "fail",
        detail,
        evidence=evidence,
        expected=expected,
        observed=observed,
    )


def _waiver(check_id: int, name: str, detail: str, *, evidence: str = "") -> GateCheck:
    return GateCheck(check_id, name, "waiver", detail, evidence=evidence)


def _status_check(
    check_id: int,
    name: str,
    result: HttpResult,
    *,
    allowed: tuple[int, ...],
    detail_ok: str,
    detail_fail: str,
    evidence: str = "",
) -> GateCheck:
    if result.status_code in allowed:
        return _pass(check_id, name, detail_ok, evidence=evidence)
    observed = str(result.status_code) if result.status_code is not None else result.error
    return _fail(
        check_id,
        name,
        detail_fail,
        evidence=evidence,
        expected="/".join(str(item) for item in allowed),
        observed=observed,
    )


def _login(
    base_url: str,
    *,
    username: str,
    password: str,
    ssl_context: ssl.SSLContext | None,
) -> tuple[GateCheck | None, str]:
    if not username or not password:
        return (
            _fail(
                8,
                "ordinary_user_admin_api_denied",
                "ordinary-user credentials are missing from the local secret env",
                expected="PHASE9_TEST_EDITOR_USERNAME and PHASE9_TEST_EDITOR_PASSWORD",
            ),
            "",
        )
    result = _request(
        "POST",
        f"{base_url}/auth/login",
        headers={"X-CostFlow-Client-Version": __version__},
        json_body={"username": username, "password": password},
        ssl_context=ssl_context,
    )
    if result.status_code != 200:
        return (
            _fail(
                8,
                "ordinary_user_admin_api_denied",
                "ordinary user login failed, so admin API denial could not be verified",
                expected="login 200",
                observed=str(result.status_code)
                if result.status_code is not None
                else result.error,
            ),
            "",
        )
    try:
        token = str(json.loads(result.body).get("access_token") or "").strip()
    except json.JSONDecodeError:
        token = ""
    if not token:
        return (
            _fail(
                8,
                "ordinary_user_admin_api_denied",
                "ordinary user login did not return an access token",
                expected="access_token",
            ),
            "",
        )
    return None, token


def _business_api_base(values: dict[str, str], explicit: str) -> str:
    if explicit.strip():
        return explicit.strip().rstrip("/")
    supabase_url = str(values.get("PHASE9_SUPABASE_URL") or "").strip().rstrip("/")
    return f"{supabase_url}/business-api" if supabase_url else ""


def _admin_api_base(values: dict[str, str], explicit: str) -> str:
    if explicit.strip():
        return explicit.strip().rstrip("/")
    supabase_url = str(values.get("PHASE9_SUPABASE_URL") or "").strip().rstrip("/")
    return f"{supabase_url}/admin-api" if supabase_url else ""


def _check_login_has_no_registration_entry() -> GateCheck:
    path = ROOT / "costflow" / "views" / "cloud_login_dialog.py"
    text = _read_text(path)
    forbidden = [
        "btn_signup",
        "_signup_stub",
        "_build_signup_page",
        "_on_signup",
        "submit_account_request(",
    ]
    hits = [item for item in forbidden if item in text]
    if hits:
        return _fail(
            1,
            "client_login_no_registration_entry",
            "client login code still exposes or wires a registration/account request path",
            evidence=str(path),
            expected="no login-page registration/account-request entry",
            observed=", ".join(hits),
        )
    return _pass(
        1,
        "client_login_no_registration_entry",
        "client login code has no registration/account request UI wiring",
        evidence=str(path),
    )


def _check_source_encoding_compile_guard() -> GateCheck:
    paths = phase9_encoding_guard.discover_all_text_files(ROOT)
    issues = phase9_encoding_guard.check_paths(ROOT, paths)
    evidence = f"source_text_files={len(paths)}"
    if issues:
        observed = "; ".join(
            f"{issue.path.relative_to(ROOT).as_posix()} [{issue.kind}]: {issue.detail}"
            if issue.path.is_relative_to(ROOT)
            else f"{issue.path} [{issue.kind}]: {issue.detail}"
            for issue in issues[:10]
        )
        if len(issues) > 10:
            observed += f"; ... and {len(issues) - 10} more"
        return _fail(
            29,
            "source_encoding_compile_guard",
            "source/text files are not all UTF-8 readable, mojibake-free, and Python-compilable",
            evidence=evidence,
            expected="phase9_encoding_guard OK",
            observed=observed,
        )
    return _pass(
        29,
        "source_encoding_compile_guard",
        "source/text files are UTF-8 readable, mojibake-free, and Python files compile",
        evidence=evidence,
    )


def _check_release_baseline_reproducible(artifact_dir: Path) -> GateCheck:
    try:
        payload = collect_reproducibility_evidence(artifact_dir)
    except Exception as exc:  # noqa: BLE001 - release gate must fail closed on evidence errors.
        return _fail(
            0,
            "release_baseline_reproducible",
            f"release reproducibility evidence could not be evaluated: {exc}",
            expected="clean Git commit, release tag, provenance artifact and official package hash match",
        )
    if payload.get("ready") is True:
        provenance = payload.get("provenance") or {}
        return _pass(
            0,
            "release_baseline_reproducible",
            "official release package is tied to a clean Git commit, tag and matching package hash",
            evidence=str(provenance.get("path") or ""),
        )
    return _fail(
        0,
        "release_baseline_reproducible",
        "official release package is not reproducibly tied to the current Git baseline",
        expected="clean Git commit, release tag, provenance artifact and official package hash match",
        observed=", ".join(payload.get("blocking_failures") or []),
        evidence=str((payload.get("provenance") or {}).get("path") or ""),
    )


def _check_public_account_requests_default_closed(
    admin_base_url: str,
    ssl_context: ssl.SSLContext | None,
) -> GateCheck:
    app_path = ROOT / "admin_service" / "app.py"
    text = _read_text(app_path)
    if (
        'ALLOW_PUBLIC_ACCOUNT_REQUESTS = _bool_env("ALLOW_PUBLIC_ACCOUNT_REQUESTS", False)'
        not in text
    ):
        return _fail(
            2,
            "public_account_requests_default_closed",
            "server default for public account requests is not visibly closed",
            evidence=str(app_path),
            expected="ALLOW_PUBLIC_ACCOUNT_REQUESTS default False",
        )
    if not admin_base_url:
        return _fail(
            2,
            "public_account_requests_default_closed",
            "admin API base URL is missing, runtime 404/disabled check could not run",
            evidence=str(app_path),
            expected="PHASE9_SUPABASE_URL or --admin-base-url",
        )
    result = _request(
        "POST",
        f"{admin_base_url}/account-requests",
        json_body={"username": "phase9-release-gate"},
        ssl_context=ssl_context,
    )
    return _status_check(
        2,
        "public_account_requests_default_closed",
        result,
        allowed=(404,),
        detail_ok="public account request submit is disabled by default",
        detail_fail="public account request submit is not disabled",
        evidence=f"{app_path}; {admin_base_url}/account-requests",
    )


def _check_business_api_mode_static() -> GateCheck:
    required = {
        "costflow/services/business_api_client.py": [
            "DEFAULT_BUSINESS_API_URL",
            "X-CostFlow-Client-Version",
            "Authorization",
        ],
        "costflow/services/business_api_master_mutations.py": [
            "build_business_api_client_from_cloud",
            "commit_mutation",
        ],
        "costflow/services/business_api_source_imports.py": [
            "build_business_api_client_from_cloud",
            "import_file",
            "SOURCE_FILE_IMPORT_TYPES",
            "BUSINESS_FILE_IMPORT_TYPES",
        ],
        "costflow/services/business_api_read_models.py": [
            "business_api_read_models_enabled",
            "build_business_api_client_from_cloud",
        ],
    }
    missing: list[str] = []
    for rel, needles in required.items():
        text = _read_text(ROOT / rel)
        for needle in needles:
            if needle not in text:
                missing.append(f"{rel}:{needle}")
    if missing:
        return _fail(
            3,
            "business_reads_writes_route_through_business_api",
            "business API client/read/mutation adapters are not visibly wired",
            expected="business API read/write adapters present",
            observed=", ".join(missing),
        )
    return _pass(
        3,
        "business_reads_writes_route_through_business_api",
        "business API client/read/mutation/import adapters are present",
        evidence="costflow/services/business_api_*",
    )


def _check_cloud_file_import_surface_static() -> GateCheck:
    app = _read_text(ROOT / "business_api" / "app.py")
    router = _read_text(ROOT / "business_api" / "secure_file_import_router.py")
    imports = _read_text(ROOT / "business_api" / "file_imports.py")
    desktop = _read_text(ROOT / "costflow" / "services" / "business_api_source_imports.py")
    refresh = _read_text(ROOT / "costflow" / "app" / "controllers" / "refresh.py")
    tests = _read_text(ROOT / "tests" / "test_business_api_contracts.py") + _read_text(
        ROOT / "tests" / "test_workers.py"
    )
    required = [
        ("business_api/app.py", "create_secure_file_import_router", app),
        ("business_api/app.py", "apply_secure_file_import", app),
        ("business_api/secure_file_import_router.py", '@router.post("/imports/files")', router),
        ("business_api/secure_file_import_router.py", "_import_request_from_headers", router),
        ("business_api/secure_file_import_router.py", "require_session", router),
        ("business_api/secure_file_import_router.py", "preview_async_stream", router),
        ("business_api/secure_file_import_router.py", "ImportAuthorizationError", router),
        ("business_api/app.py", "_apply_source_import_write_contract", app),
        ("business_api/app.py", "_permission_for_import_type", app),
        ("business_api/file_imports.py", "MAX_IMPORT_FILE_BYTES = 50 * 1024 * 1024", imports),
        ("business_api/file_imports.py", '"source_speed_lark"', imports),
        ("business_api/file_imports.py", '"source_payment_lark"', imports),
        ("business_api/file_imports.py", '"source_ramp"', imports),
        ("business_api/file_imports.py", '"project_budget"', imports),
        ("business_api/file_imports.py", '"off_process_cost"', imports),
        ("business_api/file_imports.py", '"project_master"', imports),
        ("business_api/file_imports.py", '"vendor_master"', imports),
        ("business_api/file_imports.py", '"project_area"', imports),
        ("business_api/file_imports.py", '"contract_ledger"', imports),
        ("business_api/file_imports.py", '"worker_roster"', imports),
        ("business_api/file_imports.py", '"cost_code_dict"', imports),
        ("business_api/file_imports.py", "transform_artifact_to_flow_rows", imports),
        ("business_api/file_imports.py", "BUSINESS_IMPORT_ENTITY_TYPES", imports),
        ("business_api_source_imports.py", "SOURCE_FILE_IMPORT_TYPES", desktop),
        ("business_api_source_imports.py", "BUSINESS_FILE_IMPORT_TYPES", desktop),
        ("business_api_source_imports.py", "client.import_file", desktop),
        ("refresh.py", "BusinessApiFlowSourceImportAdapter", refresh),
        ("refresh.py", "begin_import", refresh),
        ("tests", "test_business_api_file_import_is_idempotent_and_advances_revision", tests),
        ("tests", "test_business_api_source_import_service_uploads_raw_file", tests),
        ("tests", "test_business_api_source_import_service_has_no_prepared_row_method", tests),
    ]
    missing = [f"{name}:{needle}" for name, needle, text in required if needle not in text]
    forbidden = []
    if '@app.post("/source/import")' in app or '@app.post("/source/import/' in app:
        forbidden.append("business_api/app.py:/source/import route")
    if "import_rows" in desktop:
        forbidden.append("business_api_source_imports.py:import_rows")
    if missing or forbidden:
        return _fail(
            33,
            "cloud_file_import_surface_ready",
            "file imports are not fully unified through business_api /imports/files",
            expected="all production import types upload raw files to /imports/files and desktop has no prepared-row import path",
            observed=", ".join([*missing, *forbidden]),
        )
    return _pass(
        33,
        "cloud_file_import_surface_ready",
        "all production file import types route through business_api /imports/files with server-side parsing",
        evidence="business_api/app.py; business_api/file_imports.py; costflow/services/business_api_source_imports.py; tests/test_business_api_contracts.py; tests/test_workers.py",
    )


def _check_legacy_sync_disabled_static() -> GateCheck:
    workbook = _read_text(ROOT / "costflow" / "app" / "controllers" / "workbook.py")
    persistence = _read_text(ROOT / "costflow" / "app" / "controllers" / "persistence.py")
    tests = _read_text(ROOT / "tests" / "test_login_gate.py")
    required = [
        ("workbook.py", "business_api_read_models_enabled", workbook),
        ("workbook.py", "set_outbox_enabled(False)", workbook),
        ("workbook.py", "_costflow_sync_driver = None", workbook),
        (
            "persistence.py",
            "Business API mode is enabled; legacy mirror sync is disabled.",
            persistence,
        ),
        (
            "test_login_gate.py",
            "test_ensure_costflow_business_api_mode_disables_legacy_sync",
            tests,
        ),
        ("test_login_gate.py", "test_manual_cloud_sync_business_api_mode_is_noop", tests),
    ]
    missing = [f"{name}:{needle}" for name, needle, text in required if needle not in text]
    if missing:
        return _fail(
            4,
            "legacy_sync_outbox_disabled_in_business_api_mode",
            "legacy sync/outbox disablement is not fully evidenced in code/tests",
            expected="disable sync driver, disable outbox, manual sync noop, tests",
            observed=", ".join(missing),
        )
    return _pass(
        4,
        "legacy_sync_outbox_disabled_in_business_api_mode",
        "business API mode disables legacy sync driver/outbox and has regression tests",
        evidence="costflow/app/controllers/workbook.py; costflow/app/controllers/persistence.py; tests/test_login_gate.py",
    )


def _check_legacy_local_ui_not_wired_static() -> GateCheck:
    main_window = _read_text(ROOT / "costflow" / "app" / "main_window.py")
    grid_controller = _read_text(ROOT / "costflow" / "app" / "controllers" / "grid_controller.py")
    tests = _read_text(ROOT / "tests" / "test_login_gate.py")
    forbidden = [
        "self._v2_pause_btn = QToolButton(self)",
        "self._v2_pause_btn.clicked.connect",
        '_t("account.sync_conflicts"), self._v2_show_conflict_inbox',
        '_t("account.sync_failed"), self._v2_show_dead_queue',
        '_lbl("本地数据救援…"), self._v2_show_local_rescue',
        '_lbl("数据对账…"), self._v2_show_reconcile',
        '_lbl("数据恢复…"), self._v2_show_restore_preview',
    ]
    extra_forbidden = [
        ("main_window.py", "_v2_toggle_recompute_pause", main_window),
        ("main_window.py", "_v2_force_recompute_now", main_window),
        ("main_window.py", "_v2_unpause_recompute", main_window),
        ("main_window.py", "_v2_update_pause_ui", main_window),
        ("main_window.py", "_v2_recompute_paused", main_window),
        ("main_window.py", "COSTFLOW_PAUSE_RECOMPUTE_BUTTON", main_window),
        ("main_window.py", "暂停重算", main_window),
        ("main_window.py", "立即重算", main_window),
        ("grid_controller.py", "_v2_recompute_paused", grid_controller),
        ("grid_controller.py", "_v2_unpause_recompute", grid_controller),
    ]
    present = [f"main_window.py:{needle}" for needle in forbidden if needle in main_window]
    present.extend(f"{name}:{needle}" for name, needle, text in extra_forbidden if needle in text)
    missing_required = []
    if "_v2_business_api_mode" not in main_window:
        missing_required.append("main_window.py:_v2_business_api_mode")
    if "test_business_api_cloud_client_does_not_wire_legacy_local_ui" not in tests:
        missing_required.append("test_login_gate.py:cloud legacy UI regression")
    if present or missing_required:
        return _fail(
            14,
            "legacy_local_ui_not_wired_in_cloud_client",
            "legacy local sync/rescue/restore/recompute UI wiring is still reachable",
            evidence=(
                "costflow/app/main_window.py; "
                "costflow/app/controllers/grid_controller.py; "
                "tests/test_login_gate.py"
            ),
            expected=(
                "no legacy local UI addAction/button wiring, no pause-recompute runtime path, "
                "and regression test present"
            ),
            observed="; ".join([*present, *missing_required]),
        )
    return _pass(
        14,
        "legacy_local_ui_not_wired_in_cloud_client",
        "cloud client no longer wires legacy local sync/rescue/restore/recompute UI entries",
        evidence=(
            "costflow/app/main_window.py; "
            "costflow/app/controllers/grid_controller.py; "
            "tests/test_login_gate.py"
        ),
    )


def _check_desktop_cloud_authority_fail_closed_static() -> GateCheck:
    cloud = _read_text(ROOT / "costflow" / "services" / "cloud.py")
    read_models = _read_text(ROOT / "costflow" / "services" / "business_api_read_models.py")
    login_tests = _read_text(ROOT / "tests" / "test_login_gate.py")
    read_tests = _read_text(ROOT / "tests" / "test_business_api_read_path.py")
    required = [
        (
            "cloud.py",
            "SETTING_BUSINESS_API_URL",
            cloud,
        ),
        (
            "cloud.py",
            'self._save_setting(SETTING_BUSINESS_API_READ_MODELS, "1")',
            cloud,
        ),
        (
            "cloud.py",
            'self._save_setting(SETTING_BUSINESS_API_ALLOW_LOCAL_FALLBACK, "0")',
            cloud,
        ),
        (
            "business_api_read_models.py",
            "SETTING_BUSINESS_API_ALLOW_LOCAL_FALLBACK",
            read_models,
        ),
        (
            "business_api_read_models.py",
            "API_UNAVAILABLE_SOURCE",
            read_models,
        ),
        (
            "business_api_read_models.py",
            "_empty_presented_view",
            read_models,
        ),
        (
            "test_login_gate.py",
            "test_ensure_default_config_enforces_business_api_cloud_authority",
            login_tests,
        ),
        (
            "test_business_api_read_path.py",
            "test_business_api_read_models_fail_closed_without_local_master_fallback",
            read_tests,
        ),
        (
            "test_business_api_read_path.py",
            "test_business_api_presented_views_fail_closed_without_local_fallback",
            read_tests,
        ),
    ]
    missing = [f"{name}:{needle}" for name, needle, text in required if needle not in text]
    if missing:
        return _fail(
            15,
            "desktop_cloud_authority_fail_closed",
            "desktop cloud authority is not fully enforced by config/read-model fallback/tests",
            expected="default business API config, read-models enabled, local fallback disabled, fail-closed tests",
            observed=", ".join(missing),
        )
    return _pass(
        15,
        "desktop_cloud_authority_fail_closed",
        "desktop production config enables business API authority and API/cache reads fail closed",
        evidence="costflow/services/cloud.py; costflow/services/business_api_read_models.py; tests/test_login_gate.py; tests/test_business_api_read_path.py",
    )


def _check_docs_disabled(
    business_base_url: str,
    admin_base_url: str,
    ssl_context: ssl.SSLContext | None,
) -> GateCheck:
    if not business_base_url:
        return _fail(5, "production_docs_openapi_unavailable", "business API URL is missing")
    urls = [
        f"{business_base_url}/docs",
        f"{business_base_url}/openapi.json",
    ]
    if admin_base_url:
        urls.extend([f"{admin_base_url}/docs", f"{admin_base_url}/openapi.json"])
    observed: list[str] = []
    exposed: list[str] = []
    for url in urls:
        result = _request("GET", url, ssl_context=ssl_context)
        status = result.status_code
        observed.append(f"{url}={status if status is not None else result.error}")
        if status == 200:
            exposed.append(url)
    if exposed:
        return _fail(
            5,
            "production_docs_openapi_unavailable",
            "production docs/openapi endpoint is exposed",
            expected="not 200",
            observed="; ".join(observed),
        )
    return _pass(
        5,
        "production_docs_openapi_unavailable",
        "production docs/openapi endpoints are unavailable",
        evidence="; ".join(observed),
    )


def _check_missing_client_version_426(
    business_base_url: str,
    ssl_context: ssl.SSLContext | None,
) -> GateCheck:
    if not business_base_url:
        return _fail(
            6, "business_api_missing_client_version_rejected", "business API URL is missing"
        )
    result = _request("GET", f"{business_base_url}/version", ssl_context=ssl_context)
    return _status_check(
        6,
        "business_api_missing_client_version_rejected",
        result,
        allowed=(426,),
        detail_ok="missing client version header is rejected before route handling",
        detail_fail="missing client version header was not rejected",
        evidence=f"{business_base_url}/version",
    )


def _check_unauth_admin_api_fails(
    admin_base_url: str,
    ssl_context: ssl.SSLContext | None,
) -> GateCheck:
    if not admin_base_url:
        return _fail(7, "unauth_admin_api_denied", "admin API URL is missing")
    result = _request("GET", f"{admin_base_url}/admin/users", ssl_context=ssl_context)
    return _status_check(
        7,
        "unauth_admin_api_denied",
        result,
        allowed=(401, 403),
        detail_ok="admin API rejects unauthenticated access",
        detail_fail="admin API did not reject unauthenticated access",
        evidence=f"{admin_base_url}/admin/users",
    )


def _check_ordinary_user_admin_api_fails(
    business_base_url: str,
    admin_base_url: str,
    values: dict[str, str],
    ssl_context: ssl.SSLContext | None,
) -> GateCheck:
    if not business_base_url or not admin_base_url:
        return _fail(8, "ordinary_user_admin_api_denied", "business/admin API URL is missing")
    login_check, token = _login(
        business_base_url,
        username=str(values.get("PHASE9_TEST_EDITOR_USERNAME") or "").strip(),
        password=str(values.get("PHASE9_TEST_EDITOR_PASSWORD") or "").strip(),
        ssl_context=ssl_context,
    )
    if login_check is not None:
        return login_check
    result = _request(
        "GET",
        f"{admin_base_url}/admin/users",
        headers={"Authorization": f"Bearer {token}"},
        ssl_context=ssl_context,
    )
    return _status_check(
        8,
        "ordinary_user_admin_api_denied",
        result,
        allowed=(403,),
        detail_ok="ordinary user token is denied by admin API",
        detail_fail="ordinary user token was not denied by admin API",
        evidence=f"{admin_base_url}/admin/users",
    )


def _check_admin_mfa_evidence(artifact_dir: Path) -> GateCheck:
    prompt = _latest_file(
        artifact_dir, "phase9_local_fixed_220_admin_mfa_bind_prompt_redacted_*.png"
    )
    success = _latest_file(
        artifact_dir, "phase9_local_fixed_220_admin_after_mfa_bind_redacted_*.png"
    )
    if prompt is None or success is None:
        return _fail(
            9,
            "admin_mfa_evidence_exists",
            "admin MFA evidence is missing",
            expected="redacted MFA prompt and success evidence",
            observed=f"prompt={bool(prompt)} success={bool(success)}",
        )
    matches = [prompt, success]
    return _pass(
        9,
        "admin_mfa_evidence_exists",
        "admin MFA evidence exists and is redacted",
        evidence="; ".join(str(path) for path in matches),
    )


def _check_final_data_invariant(artifact_dir: Path) -> GateCheck:
    path = _latest_file(artifact_dir, "phase9_final_data_invariant_after_split_hash_repair_*.json")
    if path is None:
        return _fail(10, "final_data_invariant_ready", "final data invariant evidence is missing")
    try:
        payload = _read_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        return _fail(
            10,
            "final_data_invariant_ready",
            f"final data invariant evidence is unreadable: {exc}",
            evidence=str(path),
        )
    required_views = (
        "project_costs",
        "payments",
        "indicators",
        "budgets",
        "contracts",
        "report_snapshots",
    )
    business_view_invariants = payload.get("business_view_invariants")
    coverage = payload.get("coverage")
    covered: set[str] = set()
    if isinstance(business_view_invariants, dict):
        for key in required_views:
            value = business_view_invariants.get(key)
            if value is True or (isinstance(value, dict) and value.get("ok") is True):
                covered.add(key)
    if isinstance(coverage, list):
        covered.update(str(item) for item in coverage)
    missing_views = [key for key in required_views if key not in covered]
    if payload.get("ready") is True and not missing_views:
        return _pass(
            10,
            "final_data_invariant_ready",
            "final data invariant evidence covers the required business views",
            evidence=str(path),
        )
    if missing_views:
        return _fail(
            10,
            "final_data_invariant_ready",
            "final data invariant evidence is too narrow for Phase 9A",
            evidence=str(path),
            expected="business-view invariants for project costs, payments, indicators, budgets, contracts and report snapshots",
            observed=f"missing={', '.join(missing_views)} ready={payload.get('ready')}",
        )
    return _fail(
        10,
        "final_data_invariant_ready",
        "final data invariant evidence is not ready",
        evidence=str(path),
        expected="ready=true",
        observed=str(payload.get("ready")),
    )


def _check_fixed_package_hash(artifact_dir: Path) -> GateCheck:
    path = _latest_file(artifact_dir, "phase9_local_fixed_220_installed_hash_vs_nupkg_*.json")
    if path is None:
        return _fail(11, "fixed_staging_hash_matches_installed_exe", "hash evidence is missing")
    try:
        payload = _read_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        return _fail(
            11,
            "fixed_staging_hash_matches_installed_exe",
            f"hash evidence is unreadable: {exc}",
            evidence=str(path),
        )
    installed = str(payload.get("installed_sha256") or "").strip().upper()
    nupkg_hashes = [
        str(item.get("sha256") or "").strip().upper()
        for item in payload.get("nupkg_costflow_exe", [])
        if isinstance(item, dict)
    ]
    if installed and installed in nupkg_hashes:
        return _pass(
            11,
            "fixed_staging_hash_matches_installed_exe",
            "installed executable hash matches the fixed staging nupkg executable",
            evidence=str(path),
        )
    return _fail(
        11,
        "fixed_staging_hash_matches_installed_exe",
        "installed executable hash does not match fixed staging nupkg evidence",
        evidence=str(path),
        expected="installed_sha256 in nupkg_costflow_exe[*].sha256",
        observed=f"installed={installed or '<missing>'}",
    )


def _check_waiver_not_counted_as_pass(artifact_dir: Path) -> GateCheck:
    packet = _latest_file(artifact_dir, "phase9_cutover_packet_*.json")
    waiver_file = _latest_file(artifact_dir, "phase9_clean_vm_sandbox_hyperv_skip_decision_*.md")
    if packet is None:
        return _fail(12, "cutover_packet_waiver_not_pass", "cutover packet is missing")
    try:
        payload = _read_json(packet)
    except (OSError, json.JSONDecodeError) as exc:
        return _fail(
            12,
            "cutover_packet_waiver_not_pass",
            f"cutover packet is unreadable: {exc}",
            evidence=str(packet),
        )
    if waiver_file is None:
        return _fail(
            12,
            "cutover_packet_waiver_not_pass",
            "Sandbox/Hyper-V waiver artifact is missing",
            evidence=str(packet),
        )
    if payload.get("packet_ready") is True or payload.get("acceptance_ready") is True:
        return _fail(
            12,
            "cutover_packet_waiver_not_pass",
            "cutover packet appears to count incomplete clean-machine/acceptance evidence as ready",
            evidence=f"{packet}; {waiver_file}",
            expected="packet_ready=false and acceptance_ready=false while waiver is active",
            observed=f"packet_ready={payload.get('packet_ready')} acceptance_ready={payload.get('acceptance_ready')}",
        )
    return _waiver(
        12,
        "cutover_packet_waiver_not_pass",
        "clean VM/Sandbox/Hyper-V is recorded as an explicit waiver and packet is not ready",
        evidence=f"{packet}; {waiver_file}",
    )


def _check_legacy_accounts_force_password_change(artifact_dir: Path) -> GateCheck:
    path = _latest_file(artifact_dir, "phase9_force_password_change_post_verify_*.json")
    if path is None:
        return _fail(
            13,
            "legacy_accounts_force_password_change_verified",
            "legacy-account forced password-change post-verify evidence is missing",
            expected="phase9_force_password_change_post_verify_*.json",
        )
    try:
        payload = _read_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        return _fail(
            13,
            "legacy_accounts_force_password_change_verified",
            f"legacy-account forced password-change evidence is unreadable: {exc}",
            evidence=str(path),
        )
    summary = (
        payload.get("status_summary") if isinstance(payload.get("status_summary"), dict) else {}
    )
    target_count = payload.get("target_count")
    legacy_clear = summary.get("legacy_clear_without_force_change")
    if target_count == 0 and legacy_clear == 0:
        return _pass(
            13,
            "legacy_accounts_force_password_change_verified",
            "legacy accounts are covered by the current password policy or forced-change gate",
            evidence=str(path),
        )
    return _fail(
        13,
        "legacy_accounts_force_password_change_verified",
        "legacy accounts remain outside the forced password-change gate",
        evidence=str(path),
        expected="target_count=0 and legacy_clear_without_force_change=0",
        observed=f"target_count={target_count} legacy_clear_without_force_change={legacy_clear}",
    )


def _check_cloud_diagnostics_ingestion_static() -> GateCheck:
    client = _read_text(ROOT / "costflow" / "services" / "business_api_client.py")
    diagnostics = _read_text(ROOT / "costflow" / "services" / "cloud_diagnostics.py")
    app = _read_text(ROOT / "business_api" / "app.py")
    models = _read_text(ROOT / "business_api" / "models.py")
    error_guard = _read_text(ROOT / "costflow" / "services" / "error_guard.py")
    perf_log = _read_text(ROOT / "costflow" / "services" / "perf_log.py")
    client_tests = _read_text(ROOT / "tests" / "test_business_api_client.py")
    api_tests = _read_text(ROOT / "tests" / "test_business_api_contracts.py")
    diagnostics_tests = _read_text(ROOT / "tests" / "test_cloud_diagnostics.py")
    required = [
        (
            "business_api_client.py",
            "def record_client_diagnostic",
            client,
        ),
        (
            "business_api_client.py",
            "def list_client_diagnostics",
            client,
        ),
        (
            "business_api_client.py",
            "upload_event_async",
            client,
        ),
        (
            "cloud_diagnostics.py",
            "SENSITIVE_KEY_PARTS",
            diagnostics,
        ),
        (
            "cloud_diagnostics.py",
            "cloud_diagnostics_queue.jsonl",
            diagnostics,
        ),
        (
            "app.py",
            "async def _record_auth_diagnostic",
            app,
        ),
        (
            "app.py",
            '@app.get("/diagnostics/client-events"',
            app,
        ),
        (
            "models.py",
            "ClientDiagnosticListResponse",
            models,
        ),
        (
            "error_guard.py",
            'component="desktop.exception"',
            error_guard,
        ),
        (
            "perf_log.py",
            'component="desktop.performance"',
            perf_log,
        ),
        (
            "test_business_api_client.py",
            "test_business_api_client_uploads_api_request_diagnostics",
            client_tests,
        ),
        (
            "test_business_api_contracts.py",
            "test_business_api_records_login_failures_as_diagnostics",
            api_tests,
        ),
        (
            "test_cloud_diagnostics.py",
            "test_cloud_diagnostics_redacts_sensitive_context",
            diagnostics_tests,
        ),
    ]
    missing = [f"{name}:{needle}" for name, needle, text in required if needle not in text]
    if missing:
        return _fail(
            16,
            "cloud_diagnostics_ingestion_ready",
            "cloud diagnostics/log ingestion is not fully wired for release",
            expected="client upload, auth diagnostics, admin query, redaction, local queue and tests",
            observed=", ".join(missing),
        )
    return _pass(
        16,
        "cloud_diagnostics_ingestion_ready",
        "client/API/login/error/performance diagnostics have cloud ingestion wiring and tests",
        evidence="business_api/app.py; costflow/services/business_api_client.py; costflow/services/cloud_diagnostics.py; tests/test_cloud_diagnostics.py",
    )


def _check_desktop_login_routes_through_business_api_static() -> GateCheck:
    cloud = _read_text(ROOT / "costflow" / "services" / "cloud.py")
    login_view = _read_text(ROOT / "costflow" / "views" / "cloud_login_dialog.py")
    client = _read_text(ROOT / "costflow" / "services" / "business_api_client.py")
    login_tests = _read_text(ROOT / "tests" / "test_login_gate.py")
    api_tests = _read_text(ROOT / "tests" / "test_business_api_contracts.py")
    client_tests = _read_text(ROOT / "tests" / "test_business_api_client.py")

    missing: list[str] = []
    required = [
        ("cloud.py", "def _business_api_auth_login", cloud),
        ("cloud.py", "client.auth_login(username, password)", cloud),
        ("cloud.py", "def login_with_username", cloud),
        ("business_api_client.py", "def auth_login", client),
        ("business_api_client.py", "def auth_logout", client),
        ("cloud_login_dialog.py", "login_with_username", login_view),
        ("test_login_gate.py", "_patch_business_api_login", login_tests),
        (
            "test_login_gate.py",
            "test_login_with_username_maps_and_remembers",
            login_tests,
        ),
        (
            "test_business_api_contracts.py",
            "test_business_api_login_uses_injected_auth_backend",
            api_tests,
        ),
        (
            "test_business_api_contracts.py",
            "test_business_api_logout_records_auth_diagnostic",
            api_tests,
        ),
        (
            "test_business_api_client.py",
            "test_business_api_client_auth_facade_uses_public_login_and_token_logout",
            client_tests,
        ),
    ]
    missing.extend(f"{name}:{needle}" for name, needle, text in required if needle not in text)
    login_body = re.search(
        r"(?s)def login\(self, email: str, password: str\) -> bool:.*?"
        r"\n    def login_with_username",
        cloud,
    )
    if login_body is None:
        missing.append("cloud.py:def login body")
    elif "sign_in_with_password" in login_body.group(0):
        missing.append("cloud.py:def login still calls GoTrue")
    if "self._client.login(" in login_view:
        missing.append("cloud_login_dialog.py:self._client.login(")
    if missing:
        return _fail(
            17,
            "desktop_login_routes_through_business_api",
            "desktop login is not fully routed through the business API auth facade",
            expected="UI login -> CloudClient.login_with_username -> BusinessApiClient.auth_login",
            observed=", ".join(missing),
        )
    return _pass(
        17,
        "desktop_login_routes_through_business_api",
        "desktop login entrypoints route through the business API auth facade with regression coverage",
        evidence="costflow/services/cloud.py; costflow/views/cloud_login_dialog.py; tests/test_login_gate.py; tests/test_business_api_contracts.py",
    )


def _check_sensitive_admin_operations_require_recent_mfa_static() -> GateCheck:
    admin_app = _read_text(ROOT / "admin_service" / "app.py")
    login_tests = _read_text(ROOT / "tests" / "test_login_gate.py")
    admin_tests = _read_text(ROOT / "tests" / "test_admin_service_security.py")
    required = [
        ("admin_service/app.py", "SENSITIVE_OPERATION_MAX_AGE_SECONDS", admin_app),
        ("admin_service/app.py", "def _validate_recent_aal2", admin_app),
        ("admin_service/app.py", "async def require_sensitive_admin", admin_app),
        ("admin_service/app.py", 'claims.get("aal") != "aal2"', admin_app),
        ("admin_service/app.py", "current - issued_at", admin_app),
        (
            "admin_service/app.py",
            "Depends(require_sensitive_admin)",
            admin_app,
        ),
        (
            "test_admin_service_security.py",
            "test_admin_service_sensitive_step_up_accepts_recent_aal2",
            admin_tests,
        ),
        (
            "test_admin_service_security.py",
            "test_admin_service_sensitive_write_routes_require_recent_mfa",
            admin_tests,
        ),
        (
            "test_login_gate.py",
            "test_mfa_verify_totp_code_updates_live_user_state",
            login_tests,
        ),
        ("test_login_gate.py", 'client._access_token() == "token"', login_tests),
    ]
    missing = [f"{name}:{needle}" for name, needle, text in required if needle not in text]
    if missing:
        return _fail(
            18,
            "sensitive_admin_operations_require_recent_mfa",
            "sensitive admin operations are not fully protected by recent aal2 MFA evidence",
            expected="server-side recent aal2 gate on admin write routes and client token refresh after TOTP",
            observed=", ".join(missing),
        )
    return _pass(
        18,
        "sensitive_admin_operations_require_recent_mfa",
        "admin write routes require a recently issued aal2 token and the client keeps the TOTP-upgraded token",
        evidence="admin_service/app.py; tests/test_admin_service_security.py; tests/test_login_gate.py",
    )


def _check_security_baseline_closure_static() -> GateCheck:
    app = _read_text(ROOT / "business_api" / "app.py")
    config = _read_text(ROOT / "business_api" / "config.py")
    security = _read_text(ROOT / "business_api" / "security.py")
    login_tests = _read_text(ROOT / "tests" / "test_login_gate.py")
    api_tests = _read_text(ROOT / "tests" / "test_business_api_contracts.py")
    admin_tests = _read_text(ROOT / "tests" / "test_admin_service_security.py")

    required = [
        ("business_api/app.py", "@app.exception_handler(Exception)", app),
        ("business_api/app.py", 'code="internal_error"', app),
        ("business_api/app.py", "message=\"internal server error\"", app),
        ("business_api/app.py", "project_ids = list(_job_project_ids(body))", app),
        ("business_api/app.py", "_require_project_access(project_ids, user)", app),
        ("business_api/config.py", "audit_retention_days: int = 3650", config),
        ("business_api/config.py", "enable_docs: bool = False", config),
        ("business_api/config.py", "login_failure_limit: int = 5", config),
        ("business_api/config.py", "login_lockout_seconds: int = 15 * 60", config),
        ("business_api/config.py", "login_lockout_escalation_seconds: int = 60 * 60", config),
        ("business_api/security.py", "class LoginLockoutStore", security),
        ("business_api/security.py", "self._escalation_seconds", security),
        (
            "tests/test_login_gate.py",
            "test_login_gate_offline_expired_sets_session_readonly",
            login_tests,
        ),
        (
            "tests/test_login_gate.py",
            "test_login_gate_online_clears_session_readonly",
            login_tests,
        ),
        (
            "tests/test_admin_service_security.py",
            "test_admin_service_sensitive_step_up_accepts_recent_aal2",
            admin_tests,
        ),
        (
            "tests/test_business_api_contracts.py",
            "test_business_api_login_failures_are_generic_and_temporarily_locked",
            api_tests,
        ),
        (
            "tests/test_business_api_contracts.py",
            "test_business_api_login_lockout_escalates_repeated_failures",
            api_tests,
        ),
        (
            "tests/test_business_api_contracts.py",
            "test_business_api_commit_mutation_rejects_forbidden_project_idor",
            api_tests,
        ),
        (
            "tests/test_business_api_contracts.py",
            "test_business_api_report_snapshot_enforces_project_access",
            api_tests,
        ),
        (
            "tests/test_business_api_contracts.py",
            "test_business_api_unhandled_errors_use_uniform_redacted_response",
            api_tests,
        ),
        (
            "tests/test_business_api_contracts.py",
            "test_business_api_docs_are_disabled_by_default",
            api_tests,
        ),
    ]
    missing = [f"{name}:{needle}" for name, needle, text in required if needle not in text]
    if missing:
        return _fail(
            20,
            "phase9s_security_baseline_closure",
            "Phase 9S security baseline release blockers are not fully mapped to code/tests",
            expected="session expiry, recent MFA, login lockout escalation, IDOR, uniform redacted errors, docs disabled and audit retention evidence",
            observed=", ".join(missing),
        )
    return _pass(
        20,
        "phase9s_security_baseline_closure",
        "Phase 9S release-blocking security baseline has code-level gates and regression coverage",
        evidence="business_api/app.py; business_api/config.py; business_api/security.py; tests/test_login_gate.py; tests/test_business_api_contracts.py; tests/test_admin_service_security.py",
    )


def _check_server_side_permission_model_static() -> GateCheck:
    permissions = _read_text(ROOT / "business_api" / "permissions.py")
    app = _read_text(ROOT / "business_api" / "app.py")
    repository = _read_text(ROOT / "business_api" / "repository.py")
    sqlite = _read_text(ROOT / "business_api" / "sqlite_repository.py")
    postgres = _read_text(ROOT / "business_api" / "postgres_repository.py")
    tests = _read_text(ROOT / "tests" / "test_business_api_contracts.py")
    required = [
        ("permissions.py", "ACTION_EDIT_SCOPE", permissions),
        ("permissions.py", "ACTION_IMPORT_SOURCE_DATA", permissions),
        ("permissions.py", "async def check_business_permission", permissions),
        ("permissions.py", "def mutation_action", permissions),
        ("permissions.py", "SCOPED_EDIT_ACTIONS", permissions),
        ("permissions.py", "IMPORT_ACTIONS", permissions),
        ("permissions.py", "project_cost_owner", permissions),
        ("permissions.py", 'row.scope_type == "cost_owner"', permissions),
        ("app.py", "async def _require_business_permission", app),
        ("app.py", "mutation_action(body.operation, body.entity_type)", app),
        ("app.py", "ACTION_IMPORT_SOURCE_DATA", app),
        ("repository.py", "async def permission_rules", repository),
        ("repository.py", "async def project_type", repository),
        ("repository.py", "async def project_cost_owner", repository),
        ("sqlite_repository.py", "async def permission_rules", sqlite),
        ("sqlite_repository.py", "async def project_type", sqlite),
        ("sqlite_repository.py", "async def project_cost_owner", sqlite),
        ("postgres_repository.py", "async def permission_rules", postgres),
        ("postgres_repository.py", "async def project_type", postgres),
        ("postgres_repository.py", "async def project_cost_owner", postgres),
        (
            "test_business_api_contracts.py",
            "test_business_api_commit_mutation_respects_editor_edit_scope",
            tests,
        ),
        (
            "test_business_api_contracts.py",
            "test_business_api_commit_mutation_respects_project_type_edit_scope_allow",
            tests,
        ),
        (
            "test_business_api_contracts.py",
            "test_business_api_commit_mutation_respects_cost_owner_edit_scope_allow",
            tests,
        ),
        (
            "test_business_api_contracts.py",
            "test_business_api_permission_model_denies_editor_management_actions",
            tests,
        ),
        (
            "test_business_api_contracts.py",
            "test_business_api_file_import_respects_import_deny_rule",
            tests,
        ),
        (
            "test_business_api_contracts.py",
            "test_business_api_file_import_allows_editor_by_default",
            tests,
        ),
    ]
    missing = [f"{name}:{needle}" for name, needle, text in required if needle not in text]
    if missing:
        return _fail(
            21,
            "server_side_permission_model_ready",
            "server-side permission model is not fully enforced or covered",
            expected="roles, edit_scope, project_type scope, import deny, repository rules and API route gates",
            observed=", ".join(missing),
        )
    return _pass(
        21,
        "server_side_permission_model_ready",
        "business API enforces role/edit_scope/import-deny permission semantics server-side",
        evidence="business_api/permissions.py; business_api/app.py; business_api/*repository.py; tests/test_business_api_contracts.py",
    )


def _latest_cloud_job_scope_exception(artifact_dir: Path | None) -> Path | None:
    if artifact_dir is None:
        return None
    return _latest_file(artifact_dir, "phase9_p0_10_cloud_job_scope_exception_*.json")


def _cloud_job_scope_exception_is_valid(path: Path) -> tuple[bool, str]:
    try:
        payload = _read_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        return False, f"{path.name}: invalid JSON: {exc}"
    if payload.get("approved") is not True:
        return False, f"{path.name}: approved is not true"
    required_fields = (
        "scope",
        "first_principles_reason",
        "risk",
        "mitigation",
        "owner",
        "follow_up_version",
    )
    missing = [field for field in required_fields if not str(payload.get(field) or "").strip()]
    if missing:
        return False, f"{path.name}: missing {', '.join(missing)}"
    return True, path.name


def _latest_approved_exception(artifact_dir: Path, pattern: str) -> tuple[Path | None, str]:
    path = _latest_file(artifact_dir, pattern)
    if path is None:
        return None, "missing"
    try:
        payload = _read_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        return path, f"invalid JSON: {exc}"
    if payload.get("approved") is not True:
        return path, "approved is not true"
    missing = [
        field
        for field in ("scope", "first_principles_reason", "risk", "mitigation", "owner")
        if not str(payload.get(field) or "").strip()
    ]
    if missing:
        return path, f"missing {', '.join(missing)}"
    return path, ""


def _resolve_acceptance_evidence_ref(ref: str, *, artifact_path: Path) -> Path:
    path = Path(ref)
    if path.is_absolute():
        return path
    direct = path
    if direct.exists():
        return direct
    return artifact_path.parent / path


def _missing_acceptance_evidence_refs(
    payload: dict[str, Any], *, artifact_path: Path, required: tuple[str, ...]
) -> list[str]:
    refs = payload.get("evidence_refs")
    if not isinstance(refs, dict):
        return [f"{key}:missing evidence_refs" for key in required]
    missing: list[str] = []
    for key in required:
        raw_items = refs.get(key)
        if not isinstance(raw_items, list) or not raw_items:
            missing.append(f"{key}:missing evidence file")
            continue
        for raw in raw_items:
            ref = str(raw or "").strip()
            if not ref:
                missing.append(f"{key}:blank evidence file")
                continue
            resolved = _resolve_acceptance_evidence_ref(ref, artifact_path=artifact_path)
            if not resolved.is_file():
                missing.append(f"{key}:{resolved}")
    return missing


def _check_cloud_compute_job_execution_static(artifact_dir: Path | None = None) -> GateCheck:
    jobs = _read_text(ROOT / "business_api" / "compute_projection_jobs.py")
    models = _read_text(ROOT / "business_api" / "models.py")
    app = _read_text(ROOT / "business_api" / "app.py")
    repository = _read_text(ROOT / "business_api" / "repository.py")
    sqlite = _read_text(ROOT / "business_api" / "sqlite_repository.py")
    postgres = _read_text(ROOT / "business_api" / "postgres_repository.py")
    tests = _read_text(ROOT / "tests" / "test_business_api_contracts.py")
    desktop_workers = _read_text(ROOT / "costflow" / "workers" / "import_worker.py") + _read_text(
        ROOT / "costflow" / "workers" / "recalc_worker.py"
    )
    required = [
        ("compute_projection_jobs.py", "PERSISTED_OUTPUT_HANDLERS", jobs),
        ("compute_projection_jobs.py", "async def run_compute_projection_jobs", jobs),
        ("compute_projection_jobs.py", "for update skip locked", jobs),
        ("models.py", "class ComputeJobRunResponse", models),
        ("app.py", '@app.post("/jobs/run-once"', app),
        ("app.py", 'feature="compute job runner"', app),
        ("repository.py", "async def run_queued_compute_jobs", repository),
        ("sqlite_repository.py", "async def run_queued_compute_jobs", sqlite),
        ("sqlite_repository.py", "UPDATE business_compute_jobs", sqlite),
        ("postgres_repository.py", "async def run_queued_compute_jobs", postgres),
        ("postgres_repository.py", "run_compute_projection_jobs", postgres),
        (
            "test_business_api_contracts.py",
            "test_business_api_compute_job_run_once_requires_admin",
            tests,
        ),
        (
            "test_business_api_contracts.py",
            "test_business_api_compute_job_run_once_marks_known_jobs_done",
            tests,
        ),
    ]
    missing = [f"{name}:{needle}" for name, needle, text in required if needle not in text]
    if missing:
        return _fail(
            22,
            "cloud_compute_job_execution_ready",
            "cloud compute jobs do not have a server-side execution lifecycle",
            expected="server-side job runner, admin-only trigger, repository status updates and tests",
            observed=", ".join(missing),
        )
    residual_local_job_markers = [
        marker
        for marker in (
            "class DataSourceImportWorker(QThread)",
            "class WorkbookRecalculateWorker(QThread)",
        )
        if marker in desktop_workers
    ]
    if residual_local_job_markers:
        exception = _latest_cloud_job_scope_exception(artifact_dir)
        if exception is not None:
            valid, detail = _cloud_job_scope_exception_is_valid(exception)
            if valid:
                return _waiver(
                    22,
                    "cloud_compute_job_execution_ready",
                    (
                        "Business API queued jobs have a server-side runner, but broader "
                        "desktop long-running job migration is explicitly approved as a "
                        "Phase 9A exception"
                    ),
                    evidence=str(exception),
                )
            return _fail(
                22,
                "cloud_compute_job_execution_ready",
                "P0-10 exception evidence is present but incomplete",
                expected="approved exception with scope, reason, risk, mitigation, owner and follow-up version",
                observed=detail,
            )
        return _fail(
            22,
            "cloud_compute_job_execution_ready",
            "P0-10 cloud job cutover is only partially complete",
            expected=(
                "all import/refresh/report/recompute long-running production paths are "
                "server-side cloud jobs, or an explicit approved Phase 9A exception exists"
            ),
            observed=", ".join(residual_local_job_markers),
            evidence="costflow/workers/import_worker.py; costflow/workers/recalc_worker.py; business_api/jobs.py",
        )
    return _pass(
        22,
        "cloud_compute_job_execution_ready",
        "business API queued compute jobs and long-running production paths are cloud-job ready",
        evidence="business_api/jobs.py; business_api/app.py; business_api/*repository.py; tests/test_business_api_contracts.py",
    )


def _check_multi_machine_acceptance(artifact_dir: Path) -> GateCheck:
    path = _latest_file(artifact_dir, "phase9_multi_machine_acceptance_*.json")
    incomplete_detail = ""
    incomplete_observed = ""
    if path is not None:
        try:
            payload = _read_json(path)
        except (OSError, json.JSONDecodeError) as exc:
            incomplete_detail = f"multi-machine acceptance evidence is unreadable: {exc}"
            incomplete_observed = f"unreadable={path.name}"
        else:
            required = (
                "two_real_machines",
                "two_users",
                "same_project_refresh_consistent",
                "permission_denial_verified",
                "cloud_diagnostics_visible",
            )
            missing = [key for key in required if payload.get(key) is not True]
            missing_evidence = _missing_acceptance_evidence_refs(
                payload, artifact_path=path, required=required
            )
            if payload.get("ready") is True and not missing and not missing_evidence:
                return _pass(
                    23,
                    "real_multi_machine_acceptance_ready",
                    "real multi-machine acceptance evidence is ready",
                    evidence=str(path),
                )
            incomplete_detail = "multi-machine acceptance evidence is incomplete"
            incomplete_observed = (
                f"ready={payload.get('ready')} missing={', '.join(missing)} "
                f"missing_evidence={'; '.join(missing_evidence)}"
            )
    exception, reason = _latest_approved_exception(
        artifact_dir, "phase9_p1_12_multi_machine_acceptance_exception_*.json"
    )
    if exception is not None and not reason:
        return _waiver(
            23,
            "real_multi_machine_acceptance_ready",
            "real multi-machine acceptance is explicitly waived for Phase 9A",
            evidence=str(exception),
        )
    if path is not None:
        return _fail(
            23,
            "real_multi_machine_acceptance_ready",
            incomplete_detail,
            evidence=str(path),
            expected=(
                "ready=true, all multi-machine checks true, and each check has "
                "an existing evidence file reference"
            ),
            observed=incomplete_observed,
        )
    return _fail(
        23,
        "real_multi_machine_acceptance_ready",
        "real two-machine/two-user acceptance evidence is missing",
        expected="phase9_multi_machine_acceptance_*.json ready=true or approved exception",
        observed=reason if exception is not None else "missing",
    )


def _check_admin_workflow_acceptance(artifact_dir: Path) -> GateCheck:
    path = _latest_file(artifact_dir, "phase9_admin_workflow_acceptance_*.json")
    if path is None:
        return _fail(
            24,
            "admin_workflow_acceptance_ready",
            "administrator workflow acceptance evidence is missing",
            expected="create/disable user, permission edit, force-offline, step-up, import and offline read-only evidence",
        )
    try:
        payload = _read_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        return _fail(
            24,
            "admin_workflow_acceptance_ready",
            f"administrator workflow evidence is unreadable: {exc}",
            evidence=str(path),
        )
    required = (
        "create_user",
        "disable_user",
        "edit_permissions",
        "force_offline",
        "sensitive_step_up",
        "import_flow",
        "offline_readonly",
        "server_audit_visible",
    )
    missing = [key for key in required if payload.get(key) is not True]
    missing_evidence = _missing_acceptance_evidence_refs(
        payload, artifact_path=path, required=required
    )
    if payload.get("ready") is True and not missing and not missing_evidence:
        return _pass(
            24,
            "admin_workflow_acceptance_ready",
            "administrator workflow acceptance evidence is ready",
            evidence=str(path),
        )
    return _fail(
        24,
        "admin_workflow_acceptance_ready",
        "administrator workflow acceptance evidence is incomplete",
        evidence=str(path),
        expected=(
            "ready=true, all admin workflow checks true, and each check has "
            "an existing evidence file reference"
        ),
        observed=(
            f"ready={payload.get('ready')} missing={', '.join(missing)} "
            f"missing_evidence={'; '.join(missing_evidence)}"
        ),
    )


def _check_same_version_update_strategy(artifact_dir: Path) -> GateCheck:
    path = _latest_file(artifact_dir, "phase9_same_version_update_strategy_*.json")
    if path is None:
        return _fail(
            25,
            "same_version_update_strategy_verified",
            "same-version 2.2.0 update/overwrite strategy evidence is missing",
            expected="old-version upgrade and installed-2.2.0 overwrite hash verification",
        )
    try:
        payload = _read_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        return _fail(
            25,
            "same_version_update_strategy_verified",
            f"same-version update strategy evidence is unreadable: {exc}",
            evidence=str(path),
        )
    required = (
        "old_version_upgrade_verified",
        "same_version_overwrite_verified",
        "fixed_hash_visible_or_diagnostic",
    )
    missing = [key for key in required if payload.get(key) is not True]
    if payload.get("ready") is True and not missing:
        return _pass(
            25,
            "same_version_update_strategy_verified",
            "same-version update/overwrite strategy is verified",
            evidence=str(path),
        )
    return _fail(
        25,
        "same_version_update_strategy_verified",
        "same-version update/overwrite strategy evidence is incomplete",
        evidence=str(path),
        expected=", ".join(required),
        observed=f"ready={payload.get('ready')} missing={', '.join(missing)}",
    )


def _check_phase9_truth_documents_current(artifact_dir: Path) -> GateCheck:
    doc = ROOT / "docs" / "PHASE9_PLAN_COMPLIANCE_REPAIR.md"
    text = _read_text(doc)
    latest_gate = _latest_file(artifact_dir, "phase9_release_sanity_gate_latest.json")
    required = (
        "Current Truth Boundary",
        "P0-10 Cloud Compute Job Lifecycle",
        "P1-15 Release Sanity Gate Coverage",
        "Phase 9A must not be",
    )
    missing = [item for item in required if item not in text]
    if latest_gate is None:
        missing.append("phase9_release_sanity_gate_latest.json")
    if missing:
        return _fail(
            26,
            "phase9_truth_documents_current",
            "Phase 9A truth documentation is not current enough for handoff",
            evidence=str(doc),
            expected="truth boundary, P0-10/P1-15 status, latest gate reference",
            observed=", ".join(missing),
        )
    return _pass(
        26,
        "phase9_truth_documents_current",
        "Phase 9A truth documentation records the current incomplete boundary",
        evidence=f"{doc}; {latest_gate}",
    )


def _check_ops_backup_restore_monitoring(artifact_dir: Path) -> GateCheck:
    path = _latest_file(artifact_dir, "phase9_ops_backup_restore_monitoring_*.json")
    if path is None:
        return _fail(
            27,
            "ops_backup_restore_monitoring_ready",
            "backup/restore/monitoring acceptance evidence is missing",
            expected="backup schedule, restore drill, health monitor, alerting and audit-retention evidence",
        )
    try:
        payload = _read_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        return _fail(
            27,
            "ops_backup_restore_monitoring_ready",
            f"backup/restore/monitoring evidence is unreadable: {exc}",
            evidence=str(path),
        )
    required = (
        "backup_schedule_configured",
        "restore_drill_passed",
        "business_api_health_monitor",
        "postgres_health_monitor",
        "alerting_configured",
        "audit_retention_180_days",
    )
    missing = [key for key in required if payload.get(key) is not True]
    if payload.get("ready") is True and not missing:
        return _pass(
            27,
            "ops_backup_restore_monitoring_ready",
            "backup/restore/monitoring acceptance evidence is ready",
            evidence=str(path),
        )
    return _fail(
        27,
        "ops_backup_restore_monitoring_ready",
        "backup/restore/monitoring evidence is incomplete",
        evidence=str(path),
        expected=", ".join(required),
        observed=f"ready={payload.get('ready')} missing={', '.join(missing)}",
    )


def _check_final_quality_gate(artifact_dir: Path) -> GateCheck:
    result_files = [
        item
        for item in sorted(
            artifact_dir.glob("phase9_final_quality_gate_*.json"),
            key=lambda candidate: candidate.stat().st_mtime,
            reverse=True,
        )
        if "_exception_" not in item.name
    ]
    path = result_files[0] if result_files else None
    if path is not None:
        try:
            payload = _read_json(path)
        except (OSError, json.JSONDecodeError) as exc:
            return _fail(
                28,
                "final_quality_gate_ready",
                f"final quality gate evidence is unreadable: {exc}",
                evidence=str(path),
            )
        if payload.get("ready") is True and payload.get("scripts_check_ps1_passed") is True:
            return _pass(
                28,
                "final_quality_gate_ready",
                "final quality gate evidence is ready",
                evidence=str(path),
            )
        return _fail(
            28,
            "final_quality_gate_ready",
            "final quality gate evidence is incomplete",
            evidence=str(path),
            expected="ready=true and scripts_check_ps1_passed=true",
            observed=f"ready={payload.get('ready')} scripts_check_ps1_passed={payload.get('scripts_check_ps1_passed')}",
        )
    exception, reason = _latest_approved_exception(
        artifact_dir, "phase9_final_quality_gate_exception_*.json"
    )
    if exception is not None and not reason:
        return _waiver(
            28,
            "final_quality_gate_ready",
            "final scripts/check.ps1 rerun is explicitly waived with risk acceptance",
            evidence=str(exception),
        )
    return _fail(
        28,
        "final_quality_gate_ready",
        "final scripts/check.ps1 quality gate evidence is missing",
        expected="phase9_final_quality_gate_*.json ready=true or approved exception",
        observed=reason if exception is not None else "missing",
    )


def _check_mutation_write_contract_static() -> GateCheck:
    app = _read_text(ROOT / "business_api" / "app.py")
    models = _read_text(ROOT / "business_api" / "models.py")
    repository = _read_text(ROOT / "business_api" / "repository.py")
    postgres = _read_text(ROOT / "business_api" / "postgres_repository.py")
    sqlite = _read_text(ROOT / "business_api" / "sqlite_repository.py")
    client = _read_text(ROOT / "costflow" / "services" / "business_api_client.py")
    sql = _read_text(ROOT / "business_api" / "sql" / "010_business_mutation_write_contract.sql")
    report_sql = _read_text(
        ROOT / "business_api" / "sql" / "011_report_snapshot_write_contract.sql"
    )
    tests = _read_text(ROOT / "tests" / "test_business_api_contracts.py")
    client_tests = _read_text(ROOT / "tests" / "test_business_api_client.py")
    required = [
        ("models.py", "actor_session_id", models),
        ("models.py", "idempotency_key", models),
        ("app.py", "def _apply_mutation_write_contract", app),
        ("app.py", "def _apply_source_import_write_contract", app),
        ("app.py", "def _apply_report_snapshot_write_contract", app),
        ("app.py", '@app.get("/source/revisions"', app),
        ("app.py", "Idempotency-Key", app),
        ("app.py", "X-CostFlow-Actor-Session-Id", app),
        ("repository.py", "_mutation_responses_by_idempotency_key", repository),
        ("repository.py", "_source_import_responses_by_idempotency_key", repository),
        ("repository.py", "_report_responses_by_idempotency_key", repository),
        ("repository.py", "async def source_revision", repository),
        ("postgres_repository.py", "async def _mutation_by_idempotency_key", postgres),
        ("postgres_repository.py", "async def _source_import_response_from_row", postgres),
        ("postgres_repository.py", "async def _report_by_idempotency_key", postgres),
        ("postgres_repository.py", "async def source_revision", postgres),
        ("postgres_repository.py", "async def queue_counts", postgres),
        ("sqlite_repository.py", "def _mutation_by_idempotency_key", sqlite),
        ("sqlite_repository.py", "def _source_import_response_from_row", sqlite),
        ("sqlite_repository.py", "def _report_by_idempotency_key", sqlite),
        ("sqlite_repository.py", "async def source_revision", sqlite),
        ("business_api_client.py", 'headers["Idempotency-Key"]', client),
        ("business_api_client.py", "def source_revision", client),
        ("business_api_client.py", "self._actor_session_id", client),
        ("010_business_mutation_write_contract.sql", "idx_business_mutations_idempotency_key", sql),
        (
            "011_report_snapshot_write_contract.sql",
            "idx_business_report_snapshots_idempotency_key",
            report_sql,
        ),
        (
            "test_business_api_contracts.py",
            "test_business_api_commit_mutation_is_idempotent_for_duplicate_submit",
            tests,
        ),
        (
            "test_business_api_contracts.py",
            "test_postgres_business_repository_implements_production_contract_methods",
            tests,
        ),
        (
            "test_business_api_contracts.py",
            "test_business_api_file_import_is_idempotent_and_advances_revision",
            tests,
        ),
        (
            "test_business_api_contracts.py",
            'duplicate.json()["report_id"] == body["report_id"]',
            tests,
        ),
        ("test_business_api_client.py", 'seen[1][2]["Idempotency-Key"]', client_tests),
        ("test_business_api_client.py", "test_business_api_client_reads_source_revision", client_tests),
        (
            "test_business_api_client.py",
            'seen[0][2]["Idempotency-Key"] == report_body["client_snapshot_id"]',
            client_tests,
        ),
    ]
    missing = [f"{name}:{needle}" for name, needle, text in required if needle not in text]
    if missing:
        return _fail(
            19,
            "mutation_write_contract_ready",
            "business mutation/source-import/report-snapshot write contract is not fully enforced or covered",
            expected="actor_session_id, Idempotency-Key, source base_revision, repository idempotency, Postgres methods, SQL migrations, tests",
            observed=", ".join(missing),
        )
    return _pass(
        19,
        "mutation_write_contract_ready",
        "business mutations, source imports and report snapshots require actor/idempotency contract and repositories preserve idempotent writes",
        evidence="business_api/app.py; business_api/*repository.py; costflow/services/business_api_source_imports.py; business_api/sql/010_business_mutation_write_contract.sql; business_api/sql/011_report_snapshot_write_contract.sql; tests/test_business_api_contracts.py",
    )


def _check_session_revocation_ready_static() -> GateCheck:
    business_app = _read_text(ROOT / "business_api" / "app.py")
    sessions = _read_text(ROOT / "business_api" / "sessions.py")
    client = _read_text(ROOT / "costflow" / "services" / "business_api_client.py")
    admin_app = _read_text(ROOT / "admin_service" / "app.py")
    schema = _read_text(ROOT / "admin_service" / "schema.sql")
    migration = _read_text(ROOT / "admin_service" / "session_revocation.sql")
    api_tests = _read_text(ROOT / "tests" / "test_business_api_contracts.py")
    client_tests = _read_text(ROOT / "tests" / "test_business_api_client.py")
    admin_tests = _read_text(ROOT / "tests" / "test_admin_service_security.py")
    required = [
        ("business_api/app.py", "session_checker", business_app),
        ("business_api/app.py", "PostgresSessionChecker", business_app),
        ("business_api/app.py", "X-CostFlow-Actor-Session-Id", business_app),
        ("business_api/sessions.py", "class PostgresSessionChecker", sessions),
        ("business_api/sessions.py", "session_revoked", sessions),
        ("business_api/sessions.py", "select revoked_at", sessions),
        ("business_api_client.py", "X-CostFlow-Actor-Session-Id", client),
        ("business_api_client.py", "actor_session_id_provider", client),
        ("admin_service/app.py", "async def force_offline", admin_app),
        ("admin_service/app.py", "revoked_at", admin_app),
        ("admin_service/app.py", "revoked_reason", admin_app),
        ("admin_service/app.py", "admin_force_offline", admin_app),
        ("admin_service/schema.sql", "revoked_at   timestamptz", schema),
        ("admin_service/schema.sql", "idx_cloud_sessions_revoked", schema),
        ("admin_service/session_revocation.sql", "add column if not exists revoked_at", migration),
        ("admin_service/session_revocation.sql", "idx_cloud_sessions_revoked", migration),
        (
            "test_business_api_contracts.py",
            "test_business_api_rejects_revoked_actor_session_for_reads",
            api_tests,
        ),
        ("test_business_api_client.py", "X-CostFlow-Actor-Session-Id", client_tests),
        (
            "test_admin_service_security.py",
            "test_session_heartbeat_rejects_revoked_session",
            admin_tests,
        ),
        (
            "test_admin_service_security.py",
            "test_force_offline_revokes_session_instead_of_deleting",
            admin_tests,
        ),
    ]
    missing = [f"{name}:{needle}" for name, needle, text in required if needle not in text]
    if missing:
        return _fail(
            31,
            "session_revocation_force_offline_ready",
            "admin force-offline is not fully enforced by business_api session revocation",
            expected="business_api checks actor session id against cloud_sessions.revoked_at; admin force-offline marks revoked; SQL migration and tests exist",
            observed=", ".join(missing),
        )
    return _pass(
        31,
        "session_revocation_force_offline_ready",
        "admin force-offline revokes sessions server-side and business_api rejects revoked actor sessions",
        evidence="business_api/app.py; business_api/sessions.py; costflow/services/business_api_client.py; admin_service/app.py; admin_service/session_revocation.sql; tests/test_business_api_contracts.py; tests/test_admin_service_security.py",
    )


def _check_external_cost_import_bridge_retired_static() -> GateCheck:
    forbidden = ("external_costs", "scope.dynamic_cost", "external_cost_snapshots")
    runtime_files = [
        *sorted((ROOT / "business_api").rglob("*.py")),
        *sorted((ROOT / "costflow").rglob("*.py")),
    ]
    allowed_runtime = {ROOT / "costflow" / "db.py"}
    offenders: list[str] = []
    for path in runtime_files:
        text = _read_text(path)
        if path in allowed_runtime:
            unexpected = [
                token
                for token in forbidden
                if token in text and "DROP TABLE IF EXISTS external_cost_snapshots" not in text
            ]
        else:
            unexpected = [token for token in forbidden if token in text]
        for token in unexpected:
            offenders.append(f"{path.relative_to(ROOT).as_posix()}:{token}")

    drop_sql_path = ROOT / "business_api" / "sql" / "012_drop_external_cost_snapshots.sql"
    drop_sql = _read_text(drop_sql_path) if drop_sql_path.exists() else ""
    if "drop table if exists external_cost_snapshots" not in drop_sql.casefold():
        offenders.append("business_api/sql/012_drop_external_cost_snapshots.sql:drop sql missing")

    invariant_tests = _read_text(ROOT / "tests" / "test_invariants.py")
    if "test_external_cost_import_bridge_stays_retired" not in invariant_tests:
        offenders.append("tests/test_invariants.py:test_external_cost_import_bridge_stays_retired missing")

    if offenders:
        return _fail(
            32,
            "external_cost_import_bridge_retired",
            "retired external_costs / scope.dynamic_cost import bridge is still present or not guarded",
            expected="no runtime external_costs/scope.dynamic_cost import bridge; only explicit drop migration remains",
            observed=", ".join(offenders),
        )
    return _pass(
        32,
        "external_cost_import_bridge_retired",
        "retired external_costs / scope.dynamic_cost import bridge is absent from runtime code and has a drop migration",
        evidence="business_api/sql/012_drop_external_cost_snapshots.sql; tests/test_invariants.py",
    )


def _check_strict_local_raw_source_code_removed_static() -> GateCheck:
    rel_paths = [
        "costflow/loader.py",
        "costflow/master_data_sync.py",
        "costflow/services/project_views.py",
        "costflow/services/payment_timeline.py",
        "costflow/services/split_cache.py",
        "costflow/services/correctness_oracle.py",
        "costflow/services/cloud_migration_readiness.py",
        "costflow/app/main_window.py",
        "costflow/app/controllers/analysis.py",
        "costflow/app/controllers/download_controller.py",
        "costflow/app/controllers/refresh.py",
        "costflow/app/controllers/grid_controller.py",
        "scripts/diag_lag_profile.py",
        "scripts/diag_view_consistency.py",
    ]
    forbidden = (
        "FlowTransactionDAO",
        "load_flow_transactions",
        "hydrate_recognition_from_db",
        "FROM flow_transactions",
        "from flow_transactions",
        "UPDATE flow_transactions",
        "INSERT INTO flow_transactions",
        "SQLite:flow_transactions",
    )
    offenders: list[str] = []
    for rel in rel_paths:
        path = ROOT / rel
        if not path.exists():
            continue
        text = _read_text(path)
        for token in forbidden:
            if token in text:
                offenders.append(f"{rel}:{token}")
                break
    if offenders:
        observed = ", ".join(offenders[:20])
        if len(offenders) > 20:
            observed += f", ... and {len(offenders) - 20} more"
        return _fail(
            34,
            "strict_local_raw_source_code_removed",
            "strict no-local-source requirement is not met; runtime still contains local flow_transactions readers/writers",
            expected="production runtime source reads/writes use business_api read models, source_transactions and cloud diagnostics only",
            observed=observed,
        )
    return _pass(
        34,
        "strict_local_raw_source_code_removed",
        "no local raw source flow_transactions runtime readers/writers remain in the audited production paths",
        evidence="phase9_release_sanity_gate.py static audit",
    )


def build_gate_report(
    *,
    plan_dir: Path,
    env_path: Path,
    business_base_url: str = "",
    admin_base_url: str = "",
    ssl_context: ssl.SSLContext | None = None,
) -> GateReport:
    artifact_dir = plan_dir / "artifacts"
    values = _parse_env(env_path)
    business_base = _business_api_base(values, business_base_url)
    admin_base = _admin_api_base(values, admin_base_url)
    checks = [
        _check_release_baseline_reproducible(artifact_dir),
        _check_source_encoding_compile_guard(),
        _check_login_has_no_registration_entry(),
        _check_public_account_requests_default_closed(admin_base, ssl_context),
        _check_business_api_mode_static(),
        _check_cloud_file_import_surface_static(),
        _check_legacy_sync_disabled_static(),
        _check_docs_disabled(business_base, admin_base, ssl_context),
        _check_missing_client_version_426(business_base, ssl_context),
        _check_unauth_admin_api_fails(admin_base, ssl_context),
        _check_ordinary_user_admin_api_fails(business_base, admin_base, values, ssl_context),
        _check_admin_mfa_evidence(artifact_dir),
        _check_final_data_invariant(artifact_dir),
        _check_fixed_package_hash(artifact_dir),
        _check_waiver_not_counted_as_pass(artifact_dir),
        _check_legacy_accounts_force_password_change(artifact_dir),
        _check_legacy_local_ui_not_wired_static(),
        _check_desktop_cloud_authority_fail_closed_static(),
        _check_cloud_diagnostics_ingestion_static(),
        _check_desktop_login_routes_through_business_api_static(),
        _check_sensitive_admin_operations_require_recent_mfa_static(),
        _check_mutation_write_contract_static(),
        _check_session_revocation_ready_static(),
        _check_external_cost_import_bridge_retired_static(),
        _check_strict_local_raw_source_code_removed_static(),
        _check_security_baseline_closure_static(),
        _check_server_side_permission_model_static(),
        _check_cloud_compute_job_execution_static(artifact_dir),
        _check_multi_machine_acceptance(artifact_dir),
        _check_admin_workflow_acceptance(artifact_dir),
        _check_same_version_update_strategy(artifact_dir),
        _check_phase9_truth_documents_current(artifact_dir),
        _check_ops_backup_restore_monitoring(artifact_dir),
        _check_final_quality_gate(artifact_dir),
    ]
    blocking = tuple(
        f"{check.id}. {check.name}: {check.detail}" for check in checks if check.status == "fail"
    )
    return GateReport(
        generated_at=_utc_now().isoformat(),
        plan_dir=str(plan_dir),
        business_api_base_url=business_base,
        admin_api_base_url=admin_base,
        checks=tuple(checks),
        blocking_failures=blocking,
        ready=not blocking,
    )


def render_markdown(report: GateReport) -> str:
    lines = [
        "# Phase 9A Release Sanity Gate",
        "",
        f"- Generated at: `{report.generated_at}`",
        f"- Ready: `{'yes' if report.ready else 'no'}`",
        f"- Business API: `{report.business_api_base_url or '-'}`",
        f"- Admin API: `{report.admin_api_base_url or '-'}`",
        "",
        "## Checks",
        "",
        "| ID | Status | Name | Detail | Evidence |",
        "| --- | --- | --- | --- | --- |",
    ]
    for check in report.checks:
        detail = check.detail.replace("|", "\\|")
        evidence = (check.evidence or "-").replace("|", "\\|")
        lines.append(
            f"| {check.id} | `{check.status}` | `{check.name}` | {detail} | `{evidence}` |"
        )
    if report.blocking_failures:
        lines.extend(["", "## Blocking Failures", ""])
        lines.extend(f"- {item}" for item in report.blocking_failures)
    return "\n".join(lines) + "\n"


def write_report(
    report: GateReport, *, output_dir: Path, timestamp: str | None = None
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = timestamp or _utc_now().strftime("%Y%m%dT%H%M%SZ")
    json_path = output_dir / f"phase9_release_sanity_gate_{stamp}.json"
    md_path = output_dir / f"phase9_release_sanity_gate_{stamp}.md"
    json_path.write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    md_path.write_text(render_markdown(report), encoding="utf-8")
    latest_json = output_dir / "phase9_release_sanity_gate_latest.json"
    latest_md = output_dir / "phase9_release_sanity_gate_latest.md"
    latest_json.write_text(json_path.read_text(encoding="utf-8"), encoding="utf-8")
    latest_md.write_text(md_path.read_text(encoding="utf-8"), encoding="utf-8")
    return json_path, md_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-dir", type=Path, default=DEFAULT_PLAN_DIR)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--business-base-url", default="")
    parser.add_argument("--admin-base-url", default="")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_ARTIFACT_DIR)
    parser.add_argument("--timestamp", default="")
    args = parser.parse_args(argv)

    report = build_gate_report(
        plan_dir=args.plan_dir,
        env_path=args.env_file,
        business_base_url=args.business_base_url,
        admin_base_url=args.admin_base_url,
        ssl_context=_cloud_ssl_context(),
    )
    json_path, md_path = write_report(
        report,
        output_dir=args.output_dir,
        timestamp=args.timestamp or None,
    )
    print(json_path)
    print(md_path)
    return 0 if report.ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
