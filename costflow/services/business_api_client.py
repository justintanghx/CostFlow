"""Desktop client for the CostFlow business API."""

from __future__ import annotations

import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from typing import Any

from .cloud import CloudClient, _cloud_tls_ca_pem

SETTING_BUSINESS_API_URL = "cloud.business_api_url"
DEFAULT_BUSINESS_API_URL = "https://124.223.205.189:8443/business-api"
WRITE_CONTRACT_PATHS = {
    "/mutations",
    "/source/import",
    "/reports/generate-snapshot",
}

Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, str]]


class BusinessApiError(Exception):
    """Base error for business API requests."""


class BusinessApiUnavailable(BusinessApiError):
    """Raised when the business API cannot be reached."""


class BusinessApiAuthError(BusinessApiError):
    """Raised when the caller is unauthenticated or the token expired."""


class BusinessApiClientVersionError(BusinessApiError):
    """Raised when the desktop client is older than the API minimum version."""


def load_business_api_url(db) -> str:
    try:
        from ..db import SettingsDAO

        configured = str(SettingsDAO(db).get(SETTING_BUSINESS_API_URL) or "").strip()
        return configured or DEFAULT_BUSINESS_API_URL
    except Exception:
        return DEFAULT_BUSINESS_API_URL


class BusinessApiClient:
    def __init__(
        self,
        *,
        base_url: str,
        token_provider: Callable[[], str | None] | None = None,
        version_provider: Callable[[], str] | None = None,
        transport: Transport | None = None,
        timeout: int = 30,
        verify_tls: bool = True,
        ca_cert: str | None = None,
        diagnostics_enabled: bool | None = None,
    ) -> None:
        self._base_url = str(base_url or "").rstrip("/")
        self._token_provider = token_provider or (lambda: None)
        self._version_provider = version_provider or _default_version
        self._transport = transport
        self._timeout = timeout
        self._verify_tls = verify_tls
        self._ca_cert = ca_cert
        self._diagnostics_enabled = (
            transport is None if diagnostics_enabled is None else diagnostics_enabled
        )
        self._actor_session_id = uuid.uuid4().hex

    def is_available(self) -> bool:
        return bool(self._base_url and self._token())

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health", auth_required=False)

    def meta_version(self) -> dict[str, Any]:
        return self._request("GET", "/meta/version", auth_required=False)

    def auth_login(self, username: str, password: str) -> dict[str, Any]:
        return self._request(
            "POST",
            "/auth/login",
            payload={"username": username, "password": password},
            auth_required=False,
        )

    def auth_me(self) -> dict[str, Any]:
        return self._request("GET", "/auth/me")

    def auth_logout(self) -> dict[str, Any]:
        return self._request("POST", "/auth/logout")

    def read_projects(self) -> dict[str, Any]:
        return self._request("GET", "/read-models/projects")

    def read_vendors(self) -> dict[str, Any]:
        return self._request("GET", "/read-models/vendors")

    def read_self_permissions(self, *, project_uid: str = "") -> dict[str, Any]:
        params = {"project_uid": project_uid} if project_uid else None
        return self._request("GET", "/read-models/permissions/self", params=params)

    def read_project_info(self) -> dict[str, Any]:
        return self._request("GET", "/read-models/project-info")

    def read_cost_summary(
        self,
        *,
        project_ids: tuple[str, ...] = (),
        project_types: tuple[str, ...] = (),
        cost_owners: tuple[str, ...] = (),
        include_unconfirmed: bool = True,
        cached_only: bool = False,
    ) -> dict[str, Any]:
        params: list[tuple[str, str]] = []
        params.extend(("project_ids", value) for value in project_ids if value)
        params.extend(("project_types", value) for value in project_types if value)
        params.extend(("cost_owners", value) for value in cost_owners if value)
        params.append(("include_unconfirmed", "true" if include_unconfirmed else "false"))
        params.append(("cached_only", "true" if cached_only else "false"))
        return self._request("GET", "/read-models/cost-summary", params=params)

    def read_external_costs(self, *, source_key: str = "scope.dynamic_cost") -> dict[str, Any]:
        params = {"source_key": str(source_key or "").strip()}
        return self._request("GET", "/read-models/external-costs", params=params)

    def read_off_process_costs(self) -> dict[str, Any]:
        return self._request("GET", "/read-models/off-process-costs")

    def validate_mutation(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/mutations/validate", payload=payload)

    def commit_mutation(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/mutations", payload=payload)

    def import_source(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/source/import", payload=payload)

    def source_revision(self, *, source_kind: str, source_key: str) -> int:
        params = {
            "source_kind": str(source_kind or "").strip(),
            "source_key": str(source_key or "").strip(),
        }
        response = self._request("GET", "/source/revisions", params=params)
        return int(response.get("revision") or 0)

    def list_jobs(
        self,
        *,
        project_ids: tuple[str, ...] = (),
        status: str = "",
        job_type: str = "",
        source_key: str = "",
        source_batch_id: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        params: list[tuple[str, str]] = []
        params.extend(("project_ids", value) for value in project_ids if value)
        if status:
            params.append(("status", str(status)))
        if job_type:
            params.append(("job_type", str(job_type)))
        if source_key:
            params.append(("source_key", str(source_key)))
        if source_batch_id:
            params.append(("source_batch_id", str(source_batch_id)))
        params.append(("limit", str(limit)))
        params.append(("offset", str(offset)))
        return self._request("GET", "/jobs", params=params)

    def read_job(self, job_id: str) -> dict[str, Any]:
        encoded = urllib.parse.quote(str(job_id or "").strip(), safe="")
        return self._request("GET", f"/jobs/{encoded}")

    def generate_report_snapshot(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/reports/generate-snapshot", payload=payload)

    def list_report_snapshots(
        self,
        *,
        report_type: str = "",
        project_ids: tuple[str, ...] = (),
        scope_type: str = "",
        scope_key: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        params: list[tuple[str, str]] = []
        if report_type:
            params.append(("report_type", str(report_type)))
        params.extend(("project_ids", value) for value in project_ids if value)
        if scope_type:
            params.append(("scope_type", str(scope_type)))
        if scope_key:
            params.append(("scope_key", str(scope_key)))
        params.append(("limit", str(limit)))
        params.append(("offset", str(offset)))
        return self._request("GET", "/reports", params=params)

    def read_report_snapshot(self, report_id: str) -> dict[str, Any]:
        encoded = urllib.parse.quote(str(report_id or "").strip(), safe="")
        return self._request("GET", f"/reports/{encoded}")

    def record_client_diagnostic(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/diagnostics/client-errors", payload=payload)

    def list_client_diagnostics(
        self,
        *,
        user_id: str = "",
        component: str = "",
        severity: str = "",
        machine_id: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        params: list[tuple[str, str]] = []
        if user_id:
            params.append(("user_id", str(user_id)))
        if component:
            params.append(("component", str(component)))
        if severity:
            params.append(("severity", str(severity)))
        if machine_id:
            params.append(("machine_id", str(machine_id)))
        params.append(("limit", str(limit)))
        params.append(("offset", str(offset)))
        return self._request("GET", "/diagnostics/client-events", params=params)

    def _token(self) -> str:
        try:
            return str(self._token_provider() or "")
        except Exception:
            return ""

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | list[tuple[str, str]] | None = None,
        payload: dict[str, Any] | None = None,
        auth_required: bool = True,
    ) -> dict[str, Any]:
        if not self._base_url:
            raise BusinessApiUnavailable("business api url is not configured")
        token = self._token()
        if auth_required and not token:
            raise BusinessApiAuthError("missing business api token")
        url = self._base_url + path
        if params:
            query = urllib.parse.urlencode(params, doseq=True)
            url = f"{url}?{query}"
        clean_payload = dict(payload) if isinstance(payload, dict) else payload
        headers = {
            "X-CostFlow-Client-Version": self._version_provider(),
            "X-CostFlow-Operation-Id": uuid.uuid4().hex,
            "X-CostFlow-Diagnostics-Id": uuid.uuid4().hex,
            "Content-Type": "application/json",
        }
        if (
            path in WRITE_CONTRACT_PATHS
            and method.upper() in {"POST", "PUT", "PATCH", "DELETE"}
            and isinstance(clean_payload, dict)
        ):
            clean_payload.setdefault("actor_session_id", self._actor_session_id)
            client_mutation_id = str(clean_payload.get("client_mutation_id") or "").strip()
            if path == "/mutations" and client_mutation_id:
                clean_payload.setdefault("idempotency_key", client_mutation_id)
                headers["Idempotency-Key"] = client_mutation_id
            if path == "/source/import":
                client_import_id = str(clean_payload.get("client_import_id") or "").strip()
                if not client_import_id:
                    client_import_id = f"source-import-{uuid.uuid4().hex}"
                    clean_payload["client_import_id"] = client_import_id
                clean_payload.setdefault("idempotency_key", client_import_id)
                headers["Idempotency-Key"] = client_import_id
            if path == "/reports/generate-snapshot":
                client_snapshot_id = str(clean_payload.get("client_snapshot_id") or "").strip()
                if not client_snapshot_id:
                    client_snapshot_id = f"report-snapshot-{uuid.uuid4().hex}"
                    clean_payload["client_snapshot_id"] = client_snapshot_id
                clean_payload.setdefault("idempotency_key", client_snapshot_id)
                headers["Idempotency-Key"] = client_snapshot_id
            headers["X-CostFlow-Actor-Session-Id"] = self._actor_session_id
        if auth_required and token:
            headers["Authorization"] = f"Bearer {token}"
        body = (
            json.dumps(clean_payload, ensure_ascii=False).encode("utf-8")
            if clean_payload is not None
            else None
        )
        started = time.perf_counter()
        status = 0
        try:
            status, text = self._raw_request(method, url, headers=headers, body=body)
        except Exception as exc:
            self._record_api_event(
                method=method,
                path=path,
                status=0,
                elapsed_ms=(time.perf_counter() - started) * 1000,
                operation_id=headers["X-CostFlow-Operation-Id"],
                diagnostics_id=headers["X-CostFlow-Diagnostics-Id"],
                error=type(exc).__name__,
            )
            raise
        self._record_api_event(
            method=method,
            path=path,
            status=status,
            elapsed_ms=(time.perf_counter() - started) * 1000,
            operation_id=headers["X-CostFlow-Operation-Id"],
            diagnostics_id=headers["X-CostFlow-Diagnostics-Id"],
        )
        return self._handle(status, text)

    def _raw_request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | None,
    ) -> tuple[int, str]:
        if self._transport is not None:
            return self._transport(method, url, headers, body)
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        context = None
        if url.lower().startswith("https"):
            if self._ca_cert:
                context = ssl.create_default_context(cadata=self._ca_cert)
                context.check_hostname = False
            elif not self._verify_tls:
                context = ssl._create_unverified_context()
        handlers = [urllib.request.HTTPSHandler(context=context)] if context is not None else []
        opener = urllib.request.build_opener(*handlers)
        try:
            with opener.open(request, timeout=self._timeout) as response:
                return getattr(response, "status", 200), response.read().decode(
                    "utf-8", errors="replace"
                )
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise BusinessApiUnavailable(f"business api unavailable: {exc}") from exc

    @staticmethod
    def _handle(status: int, text: str) -> dict[str, Any]:
        if status == 200:
            return json.loads(text) if text else {}
        detail = _detail_message(text)
        if status == 401:
            raise BusinessApiAuthError(detail or "business api authentication failed")
        if status == 426:
            raise BusinessApiClientVersionError(detail or "desktop client version is unsupported")
        if status == 503:
            raise BusinessApiUnavailable(detail or "business api read model is unavailable")
        raise BusinessApiError(detail or f"business api returned HTTP {status}")

    def _record_api_event(
        self,
        *,
        method: str,
        path: str,
        status: int,
        elapsed_ms: float,
        operation_id: str,
        diagnostics_id: str,
        error: str = "",
    ) -> None:
        if path.startswith("/diagnostics/") or path == "/auth/login":
            return
        if not self._diagnostics_enabled:
            return
        try:
            from . import cloud_diagnostics

            severity = "info"
            if error or status >= 500 or status == 0:
                severity = "error"
            elif status >= 400:
                severity = "warning"
            cloud_diagnostics.upload_event_async(
                self,
                severity=severity,
                component="desktop.business_api",
                message="business api request",
                context={
                    "event_type": "api_request",
                    "method": method,
                    "path": path,
                    "status": status,
                    "elapsed_ms": round(elapsed_ms, 2),
                    "operation_id": operation_id,
                    "diagnostics_id": diagnostics_id,
                    "error": error,
                },
            )
        except Exception:
            pass


def build_business_api_client(
    db,
    token_provider: Callable[[], str | None] | None = None,
    *,
    version_provider: Callable[[], str] | None = None,
    transport: Transport | None = None,
    timeout: int = 30,
    verify_tls: bool = True,
    ca_cert: str | None = None,
) -> BusinessApiClient:
    if ca_cert is None:
        ca_cert = _cloud_tls_ca_pem()
    return BusinessApiClient(
        base_url=load_business_api_url(db),
        token_provider=token_provider,
        version_provider=version_provider,
        transport=transport,
        timeout=timeout,
        verify_tls=verify_tls,
        ca_cert=ca_cert,
    )


def build_business_api_client_from_cloud(
    db,
    cloud: CloudClient | None,
    *,
    version_provider: Callable[[], str] | None = None,
    transport: Transport | None = None,
    timeout: int = 30,
    verify_tls: bool = True,
    ca_cert: str | None = None,
) -> BusinessApiClient:
    token_provider = (lambda: cloud._access_token()) if cloud is not None else None
    return build_business_api_client(
        db,
        token_provider,
        version_provider=version_provider,
        transport=transport,
        timeout=timeout,
        verify_tls=verify_tls,
        ca_cert=ca_cert,
    )


def _default_version() -> str:
    try:
        from costflow import __version__

        return str(__version__)
    except Exception:
        return "0.0.0"


def _detail_message(text: str) -> str:
    try:
        payload = json.loads(text) if text else {}
    except Exception:
        payload = {}
    if isinstance(payload, dict):
        if payload.get("message"):
            return str(payload["message"])
        if payload.get("detail"):
            return str(payload["detail"])
    return str(text or "").strip()
