"""Desktop client for the CostFlow business API."""

from __future__ import annotations

import gzip
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from typing import Any

from costflow.constants import COMPUTE_JOB_RUN_TIMEOUT_SECONDS
from costflow.deployment import BUSINESS_API_URL

from .cloud import CloudClient, is_temporary_session_failure
from .request_deadline import RequestDeadlineExceeded, run_with_deadline

SETTING_BUSINESS_API_URL = "cloud.business_api_url"
DEFAULT_BUSINESS_API_URL = BUSINESS_API_URL
WRITE_CONTRACT_PATHS = {
    "/mutations",
    "/financial-ledgers/commit",
    "/imports/files",
    "/reports/generate-snapshot",
}
ANALYSIS_PROJECTION_VIEW_KEYS = frozenset({"cost_code", "fee_category", "metrics", "payment"})

TransportResponse = tuple[int, str] | tuple[int, str, dict[str, str]]
Transport = Callable[[str, str, dict[str, str], bytes | None], TransportResponse]


_cloud_tls_owner_lock = Lock()


class _TLSContextCache:
    """One trust snapshot per client owner; never retain requests or credentials.

    SSLContext supports concurrent use once configured. Openers do not have that
    contract, so each request still owns its opener and closes its response.
    Trust configuration changes replace this single entry, bounding retention.
    System trust-store changes take effect when a new CloudClient is created.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._key: tuple | None = None
        self._context: ssl.SSLContext | None = None

    def get(self, *, verify_tls: bool, ca_cert: str | None) -> ssl.SSLContext:
        key = (
            verify_tls, ca_cert,
            os.environ.get("SSL_CERT_FILE"), os.environ.get("SSL_CERT_DIR"),
            os.environ.get("SSLKEYLOGFILE"),
        )
        with self._lock:
            if self._context is not None and self._key == key:
                return self._context
            if ca_cert:
                context = ssl.create_default_context(cadata=ca_cert)
                context.check_hostname = True
            elif not verify_tls:
                context = ssl._create_unverified_context()
            else:
                context = ssl.create_default_context()
                # Match urllib's default HTTP/1.1 context configuration.
                context.set_alpn_protocols(["http/1.1"])
                if context.post_handshake_auth is not None:
                    context.post_handshake_auth = True
            # Publish only after every configuration step succeeds. A failure
            # never falls back to the previous trust configuration.
            self._key, self._context = key, context
            return context


class _LazyHTTPSHandler(urllib.request.BaseHandler):
    """Defer platform TLS initialization until an HTTPS URL is actually opened."""

    def https_open(self, request):
        return urllib.request.HTTPSHandler().https_open(request)


def _plain_http_opener() -> urllib.request.OpenerDirector:
    """Build an HTTP-only opener without touching the platform TLS store."""
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler({}),
        urllib.request.UnknownHandler(),
        urllib.request.HTTPHandler(),
        _LazyHTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPRedirectHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


@dataclass(frozen=True)
class RawHttpResponse:
    status: int
    text: str
    headers: dict[str, str]


@dataclass(frozen=True)
class ConditionalReadResult:
    envelope: dict[str, Any] | None
    status: int
    etag: str
    not_modified: bool


class BusinessApiError(Exception):
    """Base error for business API requests."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "business_api_error",
        diagnostics_id: str = "",
    ) -> None:
        super().__init__(message)
        self.code = str(code or "business_api_error")
        self.diagnostics_id = str(diagnostics_id or "")


class BusinessApiUnavailable(BusinessApiError):
    """Raised when the business API cannot be reached."""


class BusinessApiAuthError(BusinessApiError):
    """Raised when the caller is unauthenticated or the token expired."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "authentication_failed",
        diagnostics_id: str = "",
    ) -> None:
        super().__init__(message)
        self.code = str(code or "authentication_failed")
        self.diagnostics_id = str(diagnostics_id or "")


class BusinessApiClientVersionError(BusinessApiError):
    """Raised when the desktop client is older than the API minimum version."""

    def __init__(self, message: str, *, diagnostics_id: str = "") -> None:
        super().__init__(message, code="client_version_unsupported", diagnostics_id=diagnostics_id)


def load_business_api_url(db) -> str:
    if db is None:
        return DEFAULT_BUSINESS_API_URL
    try:
        from ..db import SettingsDAO

        configured = str(SettingsDAO(db).get(SETTING_BUSINESS_API_URL) or "").strip()
    except Exception as exc:
        raise BusinessApiUnavailable("configured business API endpoint could not be read") from exc
    return configured or DEFAULT_BUSINESS_API_URL


class BusinessApiClient:
    def __init__(
        self,
        *,
        base_url: str,
        token_provider: Callable[[], str | None] | None = None,
        token_refresher: Callable[[str], str] | None = None,
        version_provider: Callable[[], str] | None = None,
        transport: Transport | None = None,
        timeout: int = 30,
        verify_tls: bool = True,
        ca_cert: str | None = None,
        diagnostics_enabled: bool | None = None,
        actor_session_id_provider: Callable[[], str] | None = None,
        session_registrar: Callable[[], dict[str, Any]] | None = None,
        session_boundary_callback: Callable[[dict[str, Any]], None] | None = None,
        auth_failure_callback: Callable[[BusinessApiAuthError], None] | None = None,
    ) -> None:
        self._base_url = str(base_url or "").rstrip("/")
        self._token_provider = token_provider or (lambda: None)
        self._token_refresher = token_refresher
        self._version_provider = version_provider or _default_version
        self._transport = transport
        self._timeout = timeout
        self._verify_tls = verify_tls
        self._ca_cert = ca_cert
        self._tls_context_cache = _TLSContextCache()
        self._diagnostics_enabled = (
            transport is None if diagnostics_enabled is None else diagnostics_enabled
        )
        self._actor_session_id_provider = actor_session_id_provider
        self._session_registrar = session_registrar
        self._session_boundary_callback = session_boundary_callback
        self._auth_failure_callback = auth_failure_callback
        self._actor_session_id = uuid.uuid4().hex

    def set_session_boundary_callback(
        self,
        callback: Callable[[dict[str, Any]], None] | None,
    ) -> None:
        self._session_boundary_callback = callback

    def set_auth_failure_callback(
        self,
        callback: Callable[[BusinessApiAuthError], None] | None,
    ) -> None:
        self._auth_failure_callback = callback

    def _actor_session(self) -> str:
        if self._actor_session_id_provider is not None:
            value = str(self._actor_session_id_provider() or "").strip()
            if value:
                return value
        return self._actor_session_id

    def is_available(self) -> bool:
        return bool(self._base_url and self._token())

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health", auth_required=False)

    def resolve_contract_proposals(self, contract_id: str) -> dict[str, Any]:
        from urllib.parse import quote
        return self._request("GET", f"/contracts/{quote(str(contract_id), safe='')}/proposals/resolve")

    def meta_version(self) -> dict[str, Any]:
        return self._request("GET", "/meta/version", auth_required=False)

    def auth_login(self, username: str, password: str) -> dict[str, Any]:
        return self._request(
            "POST",
            "/auth/login",
            payload={"username": username, "password": password},
            auth_required=False,
        )

    def auth_me(self, *, edition_key_id: str = "") -> dict[str, Any]:
        return self._request("GET", "/auth/me", params={"edition_key_id": edition_key_id} if edition_key_id else None)

    def business_edition_key(self, expected_key: str) -> dict[str, Any]:
        return self._request("GET", "/runtime/business-edition/key",
                             params={"key_id": expected_key}, timeout_seconds=5)

    def lark_login_start(self) -> dict[str, Any]:
        return self._request("POST", "/auth/lark/start", auth_required=False)

    def lark_login_poll(self, poll_secret: str) -> dict[str, Any]:
        return self._request("POST", "/auth/lark/poll", payload={"poll_secret": poll_secret}, auth_required=False)

    def auth_logout(self) -> dict[str, Any]:
        return self._request("POST", "/auth/logout")

    def auth_change_password(
        self,
        current_password: str,
        new_password: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/auth/password",
            payload={
                "current_password": current_password,
                "new_password": new_password,
            },
        )

    def read_projects(self) -> dict[str, Any]:
        return self._request("GET", "/read-models/projects")

    def read_project_directory_reviews(self) -> dict[str, Any]:
        return self._request("GET", "/api-sources/project-master/nightly")

    def preview_project_directory_review(self, origin_run_id: str, *,
                                         request_id: str, entries: list[dict]) -> dict[str, Any]:
        origin = urllib.parse.quote(str(origin_run_id), safe="")
        return self._request("POST", f"/api-sources/project-master/nightly/reviews/{origin}/preview",
                             payload={"request_id": request_id, "entries": entries})

    def confirm_project_directory_review(self, run_id: str, *, preview_token: str,
                                         base_revision: int) -> dict[str, Any]:
        run = urllib.parse.quote(str(run_id), safe="")
        return self._request("POST", f"/api-sources/project-master/nightly/reviews/{run}/confirm",
                             payload={"preview_token": preview_token, "base_revision": base_revision})

    def cancel_project_directory_review(self, run_id: str, *, request_id: str,
                                        base_revision: int) -> dict[str, Any]:
        run = urllib.parse.quote(str(run_id), safe="")
        return self._request("POST", f"/imports/files/{run}/cancel",
                             payload={"idempotency_key": request_id, "base_revision": base_revision})

    def read_vendors(self) -> dict[str, Any]:
        return self._request("GET", "/read-models/vendors")

    def read_self_permissions(self, *, project_uid: str = "") -> dict[str, Any]:
        params = {"project_uid": project_uid} if project_uid else None
        return self._request("GET", "/read-models/permissions/self", params=params)

    def read_project_info(self) -> dict[str, Any]:
        return self._request("GET", "/read-models/project-info")

    def read_project_mapping(
        self,
        source_project_token: str,
        *,
        etag: str = "",
    ) -> ConditionalReadResult:
        """Read one canonical project-mapping decision conditionally."""
        token = str(source_project_token or "").strip()
        if not token:
            raise ValueError("source_project_token is required")
        encoded = urllib.parse.quote(token, safe="")
        return self.read_model_conditional(
            f"/read-models/project-mappings/{encoded}",
            etag=etag,
        )

    def read_project_mappings(self, source_project_tokens: tuple[str, ...]) -> dict[str, Any]:
        """Read one authoritative metadata snapshot for the complete token scope."""
        tokens = tuple(str(token or "").strip() for token in source_project_tokens)
        if (
            not tokens
            or any(not token or ":" in token for token in tokens)
            or len(set(tokens)) != len(tokens)
            or len({token.casefold() for token in tokens}) != len(tokens)
        ):
            raise ValueError("source_project_tokens must be non-empty and unique")
        return self._request(
            "POST",
            "/read-models/project-mappings/batch",
            payload={"source_project_tokens": list(tokens)},
        )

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

    def read_off_process_costs(self) -> dict[str, Any]:
        return self._request("GET", "/read-models/off-process-costs")

    def read_source_transactions(
        self,
        *,
        source_keys: tuple[str, ...] = (),
        limit: int = 500,
        cursor: str = "",
    ) -> dict[str, Any]:
        params: list[tuple[str, str]] = []
        params.extend(("source_keys", value) for value in source_keys if value)
        params.append(("limit", str(max(1, min(int(limit or 500), 1000)))))
        if cursor:
            params.append(("cursor", str(cursor)))
        return self._request("GET", "/read-models/source-transactions", params=params)

    def read_flow_projection_page(
        self,
        *,
        project_ids: tuple[str, ...] = (),
        limit: int = 200,
        cursor: str = "",
        etag: str = "",
    ) -> ConditionalReadResult:
        """Read one authorized keyset page of the durable flow projection."""
        params: list[tuple[str, str]] = []
        params.extend(("project_ids", value) for value in project_ids if value)
        params.append(("limit", str(max(1, min(int(limit or 200), 500)))))
        if cursor:
            params.append(("cursor", str(cursor)))
        return self.read_model_conditional(
            "/read-models/flow-projection",
            params=params,
            etag=etag,
        )

    def read_analysis_projection_page(
        self,
        *,
        view_key: str,
        project_ids: tuple[str, ...] = (),
        limit: int = 100,
        cursor: str = "",
        etag: str = "",
    ) -> ConditionalReadResult:
        """Read one authorized keyset page of a supported analysis projection."""
        clean_view_key = str(view_key or "").strip()
        if clean_view_key not in ANALYSIS_PROJECTION_VIEW_KEYS:
            raise ValueError(f"unsupported analysis projection view: {clean_view_key}")
        params: list[tuple[str, str]] = []
        params.extend(("project_ids", value) for value in project_ids if value)
        params.append(("limit", str(max(1, min(int(limit or 100), 250)))))
        if cursor:
            params.append(("cursor", str(cursor)))
        return self.read_model_conditional(
            f"/read-models/analysis/{clean_view_key}",
            params=params,
            etag=etag,
        )

    def read_model_conditional(
        self,
        path: str,
        *,
        params: dict[str, str] | list[tuple[str, str]] | None = None,
        etag: str = "",
    ) -> ConditionalReadResult:
        """Read a scoped model using gzip and optional ``If-None-Match``."""
        if not str(path or "").startswith("/read-models/"):
            raise ValueError("conditional reads are limited to read-model routes")
        if not self._base_url:
            raise BusinessApiUnavailable("business api url is not configured")
        token = self._token()
        if not token:
            raise self._auth_error(
                "missing business api token",
                code="session_not_ready",
            )
        url = self._base_url + path
        if params:
            url = f"{url}?{urllib.parse.urlencode(params, doseq=True)}"
        headers = {
            "Accept-Encoding": "gzip",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "X-CostFlow-Actor-Session-Id": self._actor_session(),
            "X-CostFlow-Client-Version": self._version_provider(),
            "X-CostFlow-Diagnostics-Id": uuid.uuid4().hex,
            "X-CostFlow-Operation-Id": uuid.uuid4().hex,
        }
        if etag:
            headers["If-None-Match"] = str(etag)
        started = time.perf_counter()
        try:
            response = self._raw_request("GET", url, headers=headers, body=None)
            response = self._retry_session_unknown_once(
                "GET",
                url,
                headers=headers,
                body=None,
                response=response,
                auth_required=True,
            )
        except Exception as exc:
            self._record_api_event(
                method="GET",
                path=path,
                status=0,
                elapsed_ms=(time.perf_counter() - started) * 1000,
                operation_id=headers["X-CostFlow-Operation-Id"],
                diagnostics_id=headers["X-CostFlow-Diagnostics-Id"],
                error=type(exc).__name__,
            )
            raise
        self._record_api_event(
            method="GET",
            path=path,
            status=response.status,
            elapsed_ms=(time.perf_counter() - started) * 1000,
            operation_id=headers["X-CostFlow-Operation-Id"],
            diagnostics_id=headers["X-CostFlow-Diagnostics-Id"],
        )
        response_etag = str(response.headers.get("etag") or etag or "")
        if response.status == 304:
            return ConditionalReadResult(None, 304, response_etag, True)
        return ConditionalReadResult(
            self._handle(response.status, response.text),
            response.status,
            response_etag,
            False,
        )

    def validate_mutation(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/mutations/validate", payload=payload)

    def commit_mutation(self, payload: dict[str, Any]) -> dict[str, Any]:
        path = "/financial-ledgers/commit" if payload.get("entity_type") == "financial_ledger" else "/mutations"
        return self._request("POST", path, payload=payload)

    def read_financial_ledger_candidates(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Read complete authorized candidates without starting accounting."""
        return self._request("POST", "/financial-ledgers/candidates", payload=payload)

    def preview_financial_ledger(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Explicit accounting step after read-only comparison."""
        return self._request("POST", "/financial-ledgers/preview", payload=payload)

    def read_published_financial_ledger(self, project_id: str) -> dict[str, Any]:
        from .financial_ledger_candidates import candidate_hash

        value = self._request("POST", "/financial-ledgers/read", payload={"project_id": project_id})
        if (value.get("schema") != "published_ledger.v1" or value.get("project_id") != project_id
                or value.get("content_hash") != candidate_hash({k: v for k, v in value.items() if k != "content_hash"})):
            raise ValueError("Published ledger scope or content changed")
        return value

    def import_file(
        self,
        *,
        import_type: str,
        file_path: str,
        source_detail: str = "",
        client_import_id: str = "",
    ) -> dict[str, Any]:
        clean_import_type = str(import_type or "").strip()
        if not clean_import_type:
            raise ValueError("import_type is required")
        clean_file_path = str(file_path or "").strip()
        if not clean_file_path:
            raise ValueError("file_path is required")
        if not os.path.isfile(clean_file_path):
            raise FileNotFoundError(clean_file_path)
        clean_client_import_id = (
            str(client_import_id or "").strip() or f"file-import-{uuid.uuid4().hex}"
        )
        fields = {
            "import_type": clean_import_type,
            "client_import_id": clean_client_import_id,
            "source_detail": str(source_detail or os.path.basename(clean_file_path)).strip(),
        }
        return self._request_multipart(
            "POST",
            "/imports/files",
            fields=fields,
            file_field="file",
            file_path=clean_file_path,
            idempotency_key=clean_client_import_id,
        )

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

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        encoded = urllib.parse.quote(str(job_id or "").strip(), safe="")
        return self._request("POST", f"/jobs/{encoded}/cancel", payload={})

    def run_jobs_once(
        self,
        *,
        max_jobs: int = 50,
        target_job_ids: tuple[str, ...] = (),
        timeout_seconds: float = COMPUTE_JOB_RUN_TIMEOUT_SECONDS,
    ) -> dict[str, Any]:
        bounded = int(max_jobs)
        if bounded < 1 or bounded > 200:
            raise ValueError("max_jobs must be between 1 and 200")
        clean_targets = tuple(str(job_id or "").strip() for job_id in target_job_ids)
        if clean_targets and (
            any(not job_id for job_id in clean_targets)
            or len(set(clean_targets)) != len(clean_targets)
            or len(clean_targets) > bounded
        ):
            raise ValueError("target_job_ids must be unique, non-empty and within max_jobs")
        bounded_timeout = float(timeout_seconds)
        if bounded_timeout <= 0:
            raise ValueError("timeout_seconds must be positive")
        params = [("max_jobs", str(bounded))]
        params.extend(("job_ids", job_id) for job_id in clean_targets)
        return self._request(
            "POST",
            "/jobs/run-once",
            params=params,
            timeout_seconds=bounded_timeout,
        )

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
        clean_payload = dict(payload)
        diagnostics_id = str(clean_payload.pop("diagnostics_id", "") or "").strip()
        return self._request(
            "POST",
            "/diagnostics/client-errors",
            payload=clean_payload,
            diagnostics_id=diagnostics_id,
        )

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

    def _token(self, rejected_access_token: str = "") -> str:
        try:
            if rejected_access_token and self._token_refresher is not None:
                return str(self._token_refresher(rejected_access_token) or "")
            return str(self._token_provider() or "")
        except Exception as exc:
            if is_temporary_session_failure(exc):
                raise BusinessApiUnavailable(
                    "cloud session refresh is temporarily unavailable",
                    code=str(getattr(exc, "code", "") or "session_backend_unavailable"),
                    diagnostics_id=str(getattr(exc, "diagnostics_id", "") or ""),
                ) from exc
            if str(getattr(exc, "code", "") or "") in {"session_revoked", "session_expired", "invalid_token", "token_expired"}:
                raise self._auth_error(
                    "cloud session refresh was rejected", code=exc.code,
                    diagnostics_id=str(getattr(exc, "diagnostics_id", "") or ""),
                ) from exc
            return ""

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | list[tuple[str, str]] | None = None,
        payload: dict[str, Any] | None = None,
        auth_required: bool = True,
        timeout_seconds: float | None = None,
        diagnostics_id: str = "",
    ) -> dict[str, Any]:
        if not self._base_url:
            raise BusinessApiUnavailable("business api url is not configured")
        token = self._token()
        if auth_required and not token:
            raise self._auth_error(
                "missing business api token",
                code="session_not_ready",
            )
        url = self._base_url + path
        if params:
            query = urllib.parse.urlencode(params, doseq=True)
            url = f"{url}?{query}"
        clean_payload = dict(payload) if isinstance(payload, dict) else payload
        headers = {
            "Accept-Encoding": "gzip",
            "X-CostFlow-Client-Version": self._version_provider(),
            "X-CostFlow-Operation-Id": uuid.uuid4().hex,
            "X-CostFlow-Diagnostics-Id": str(diagnostics_id or uuid.uuid4().hex),
            "Content-Type": "application/json",
        }
        actor_session_id = self._actor_session()
        if auth_required:
            headers["X-CostFlow-Actor-Session-Id"] = actor_session_id
        if (
            path in WRITE_CONTRACT_PATHS
            and method.upper() in {"POST", "PUT", "PATCH", "DELETE"}
            and isinstance(clean_payload, dict)
        ):
            clean_payload.setdefault("actor_session_id", actor_session_id)
            client_mutation_id = str(clean_payload.get("client_mutation_id") or "").strip()
            if path in {"/mutations", "/financial-ledgers/commit"} and client_mutation_id:
                clean_payload.setdefault("idempotency_key", client_mutation_id)
                headers["Idempotency-Key"] = client_mutation_id
            if path == "/reports/generate-snapshot":
                client_snapshot_id = str(clean_payload.get("client_snapshot_id") or "").strip()
                if not client_snapshot_id:
                    client_snapshot_id = f"report-snapshot-{uuid.uuid4().hex}"
                    clean_payload["client_snapshot_id"] = client_snapshot_id
                clean_payload.setdefault("idempotency_key", client_snapshot_id)
                headers["Idempotency-Key"] = client_snapshot_id
        if auth_required and token:
            headers["Authorization"] = f"Bearer {token}"
        from .financial_ledger_limits import LEDGER_REQUEST_PATHS, encode_ledger_request

        body = encode_ledger_request(clean_payload) if path in LEDGER_REQUEST_PATHS else (
            json.dumps(clean_payload, ensure_ascii=False).encode("utf-8")
            if clean_payload is not None
            else None
        )
        request_timeout = self._timeout if timeout_seconds is None else float(timeout_seconds)
        if request_timeout <= 0:
            raise ValueError("timeout_seconds must be positive")
        started = time.perf_counter()
        try:
            response = self._raw_request(
                method,
                url,
                headers=headers,
                body=body,
                timeout_seconds=request_timeout,
            )
            response = self._retry_session_unknown_once(
                method,
                url,
                headers=headers,
                body=body,
                response=response,
                auth_required=auth_required,
                timeout_seconds=request_timeout,
            )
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
            status=response.status,
            elapsed_ms=(time.perf_counter() - started) * 1000,
            operation_id=headers["X-CostFlow-Operation-Id"],
            diagnostics_id=headers["X-CostFlow-Diagnostics-Id"],
        )
        return self._handle(response.status, response.text)

    def _request_multipart(
        self,
        method: str,
        path: str,
        *,
        fields: dict[str, str],
        file_field: str,
        file_path: str,
        idempotency_key: str,
        auth_required: bool = True,
    ) -> dict[str, Any]:
        if not self._base_url:
            raise BusinessApiUnavailable("business api url is not configured")
        token = self._token()
        if auth_required and not token:
            raise self._auth_error(
                "missing business api token",
                code="session_not_ready",
            )
        boundary = f"----CostFlow{uuid.uuid4().hex}"
        body_parts: list[bytes] = []
        for key, value in fields.items():
            body_parts.append(f"--{boundary}\r\n".encode())
            body_parts.append(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode())
            body_parts.append(str(value).encode("utf-8"))
            body_parts.append(b"\r\n")
        filename = os.path.basename(file_path)
        body_parts.append(f"--{boundary}\r\n".encode())
        body_parts.append(
            (
                f'Content-Disposition: form-data; name="{file_field}"; '
                f'filename="{filename}"\r\n'
                "Content-Type: application/octet-stream\r\n\r\n"
            ).encode()
        )
        with open(file_path, "rb") as fh:
            body_parts.append(fh.read())
        body_parts.append(b"\r\n")
        body_parts.append(f"--{boundary}--\r\n".encode())
        body = b"".join(body_parts)
        headers = {
            "X-CostFlow-Client-Version": self._version_provider(),
            "X-CostFlow-Operation-Id": uuid.uuid4().hex,
            "X-CostFlow-Diagnostics-Id": uuid.uuid4().hex,
            "X-CostFlow-Actor-Session-Id": self._actor_session(),
            "Idempotency-Key": str(idempotency_key or "").strip(),
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        }
        if auth_required and token:
            headers["Authorization"] = f"Bearer {token}"
        started = time.perf_counter()
        try:
            url = self._base_url + path
            response = self._raw_request(method, url, headers=headers, body=body)
            response = self._retry_session_unknown_once(
                method,
                url,
                headers=headers,
                body=body,
                response=response,
                auth_required=auth_required,
            )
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
            status=response.status,
            elapsed_ms=(time.perf_counter() - started) * 1000,
            operation_id=headers["X-CostFlow-Operation-Id"],
            diagnostics_id=headers["X-CostFlow-Diagnostics-Id"],
        )
        return self._handle(response.status, response.text)

    def _retry_session_unknown_once(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | None,
        response: RawHttpResponse,
        auth_required: bool,
        timeout_seconds: float | None = None,
    ) -> RawHttpResponse:
        """Renew rejected access or re-register a missing session, once per response."""
        if (auth_required and response.status == 401
                and _error_code(response.text) in {"invalid_token", "token_expired"}
                and self._token_refresher is not None):
            rejected = headers.get("Authorization", "").removeprefix("Bearer ")
            token = self._token(rejected)
            if token and token != rejected:
                return self._raw_request(
                    method, url, headers={**headers, "Authorization": f"Bearer {token}"},
                    body=body, timeout_seconds=timeout_seconds,
                )
            return response
        if (
            not auth_required
            or response.status != 401
            or _error_code(response.text) != "session_unknown"
            or self._session_registrar is None
        ):
            return response
        try:
            registered = self._session_registrar()
        except Exception as exc:
            if is_temporary_session_failure(exc):
                raise BusinessApiUnavailable(
                    "active session re-registration is temporarily unavailable",
                    code=str(getattr(exc, "code", "") or "session_backend_unavailable"),
                    diagnostics_id=str(getattr(exc, "diagnostics_id", "") or ""),
                ) from exc
            raise self._auth_error(
                str(exc) or "active session re-registration failed",
                code=str(getattr(exc, "code", "") or "session_reregistration_failed"),
                diagnostics_id=str(getattr(exc, "diagnostics_id", "") or ""),
            ) from exc
        if not isinstance(registered, dict) or registered.get("active") is not True:
            raise self._auth_error(
                "active session re-registration failed",
                code="session_not_active",
            )
        token = self._token()
        if not token:
            raise self._auth_error(
                "active session re-registration returned no token",
                code="session_not_ready",
            )
        self._notify_session_boundary(registered)
        retry_headers = dict(headers)
        retry_headers["Authorization"] = f"Bearer {token}"
        retry_headers["X-CostFlow-Actor-Session-Id"] = self._actor_session()
        return self._raw_request(
            method,
            url,
            headers=retry_headers,
            body=body,
            timeout_seconds=timeout_seconds,
        )

    def _raw_request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | None,
        timeout_seconds: float | None = None,
    ) -> RawHttpResponse:
        if self._transport is not None:
            result = self._transport(method, url, headers, body)
            if len(result) == 2:
                status, text = result
                return RawHttpResponse(int(status), str(text), {})
            status, text, response_headers = result
            return RawHttpResponse(
                int(status),
                str(text),
                {str(key).lower(): str(value) for key, value in dict(response_headers).items()},
            )
        request_timeout = self._timeout if timeout_seconds is None else float(timeout_seconds)
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        context = None
        # Lark sign-in uses the system HTTPS handler, as in 2.4.26.
        system_login_tls = self._verify_tls and not self._ca_cert and urllib.parse.urlsplit(url).path.endswith(
            ("/auth/lark/start", "/auth/lark/poll")
        )
        if url.lower().startswith("https") and not system_login_tls:
            context = self._tls_context_cache.get(verify_tls=self._verify_tls, ca_cert=self._ca_cert)
        if url.lower().startswith("http://"):
            opener = _plain_http_opener()
        else:
            # First-party login/mutations use the same direct network policy as
            # the runtime reader and session heartbeat. Preserve TLS validation.
            handlers = [urllib.request.ProxyHandler({})]
            if context is not None:
                handlers.append(urllib.request.HTTPSHandler(context=context))
            opener = urllib.request.build_opener(*handlers)
        response_lock = Lock()
        response_holder: list[Any] = []

        def capture_response(response) -> RawHttpResponse:
            with response_lock:
                response_holder.append(response)
            try:
                response_headers = {
                    str(key).lower(): str(value) for key, value in response.headers.items()
                }
                return RawHttpResponse(
                    int(getattr(response, "status", getattr(response, "code", 200))),
                    _decode_http_body(response.read(), response_headers),
                    response_headers,
                )
            finally:
                response.close()
                with response_lock:
                    response_holder.clear()

        def perform_request() -> RawHttpResponse:
            try:
                response = opener.open(request, timeout=request_timeout)
            except urllib.error.HTTPError as exc:
                return capture_response(exc)
            return capture_response(response)

        def cancel_request() -> None:
            with response_lock:
                response = response_holder[0] if response_holder else None
            if response is not None:
                response.close()

        try:
            return run_with_deadline(
                perform_request,
                timeout_seconds=request_timeout,
                label="business api request",
                cancel=cancel_request,
            )
        except RequestDeadlineExceeded as exc:
            raise BusinessApiUnavailable(f"business api unavailable: {exc}") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise BusinessApiUnavailable(f"business api unavailable: {exc}") from exc

    def _handle(self, status: int, text: str) -> dict[str, Any]:
        if status == 200:
            return json.loads(text) if text else {}
        detail = _detail_message(text)
        if status == 401:
            error = self._auth_error(
                detail or "business api authentication failed",
                code=_error_code(text) or "authentication_failed",
                diagnostics_id=_error_diagnostics_id(text),
            )
            error.login_status = _login_status(text)
            raise error
        if status == 426:
            raise BusinessApiClientVersionError(
                detail or "desktop client version is unsupported",
                diagnostics_id=_error_diagnostics_id(text),
            )
        if status == 503:
            raise BusinessApiUnavailable(
                detail or "business api read model is unavailable",
                code=_error_code(text) or "business_api_unavailable",
                diagnostics_id=_error_diagnostics_id(text),
            )
        error = BusinessApiError(
            detail or f"business api returned HTTP {status}",
            code=_error_code(text) or "business_api_error",
            diagnostics_id=_error_diagnostics_id(text),
        )
        error.login_status = _login_status(text)
        raise error

    def _notify_session_boundary(self, registered: dict[str, Any]) -> None:
        callback = self._session_boundary_callback
        if not callable(callback):
            return
        try:
            callback(dict(registered))
        except Exception as exc:
            raise self._auth_error(
                "active session boundary could not be published",
                code="session_boundary_unavailable",
            ) from exc

    def _auth_error(
        self,
        message: str,
        *,
        code: str,
        diagnostics_id: str = "",
    ) -> BusinessApiAuthError:
        error = BusinessApiAuthError(
            message,
            code=code,
            diagnostics_id=diagnostics_id,
        )
        callback = self._auth_failure_callback
        if callable(callback):
            try:
                callback(error)
            except Exception as exc:
                print(f"business api auth-failure callback warning: {exc}")
        return error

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
    base_url: str | None = None,
    token_refresher: Callable[[str], str] | None = None,
    version_provider: Callable[[], str] | None = None,
    transport: Transport | None = None,
    timeout: int = 30,
    verify_tls: bool = True,
    ca_cert: str | None = None,
    actor_session_id_provider: Callable[[], str] | None = None,
    session_registrar: Callable[[], dict[str, Any]] | None = None,
    session_boundary_callback: Callable[[dict[str, Any]], None] | None = None,
    auth_failure_callback: Callable[[BusinessApiAuthError], None] | None = None,
) -> BusinessApiClient:
    return BusinessApiClient(
        base_url=base_url or load_business_api_url(db),
        token_provider=token_provider,
        token_refresher=token_refresher,
        version_provider=version_provider,
        transport=transport,
        timeout=timeout,
        verify_tls=verify_tls,
        ca_cert=ca_cert,
        actor_session_id_provider=actor_session_id_provider,
        session_registrar=session_registrar,
        session_boundary_callback=session_boundary_callback,
        auth_failure_callback=auth_failure_callback,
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
    session_boundary_callback: Callable[[dict[str, Any]], None] | None = None,
    auth_failure_callback: Callable[[BusinessApiAuthError], None] | None = None,
) -> BusinessApiClient:
    token_provider = (lambda: cloud._access_token()) if cloud is not None else None
    actor_session_id_provider = (lambda: cloud.session_id()) if cloud is not None else None
    session_registrar = (
        (lambda: cloud.ensure_active_session(force=True)) if cloud is not None else None
    )
    if cloud is not None:
        if session_boundary_callback is None:
            session_boundary_callback = getattr(
                cloud,
                "_costflow_business_api_session_boundary_callback",
                None,
            )
        if auth_failure_callback is None:
            auth_failure_callback = getattr(
                cloud,
                "_costflow_business_api_auth_failure_callback",
                None,
            )
    bound_base_url = str(getattr(cloud, "_costflow_verified_business_api_url", "") or "").strip()
    client = build_business_api_client(
        db,
        token_provider,
        token_refresher=getattr(cloud, "refresh_access_token", None),
        base_url=bound_base_url or None,
        version_provider=version_provider,
        transport=transport,
        timeout=timeout,
        verify_tls=verify_tls,
        ca_cert=ca_cert,
        actor_session_id_provider=actor_session_id_provider,
        session_registrar=session_registrar,
        session_boundary_callback=session_boundary_callback,
        auth_failure_callback=auth_failure_callback,
    )
    if cloud is not None and transport is None:
        # Permission/diagnostic refreshes construct short-lived API clients.
        # Share only their TLS trust snapshot through the existing CloudClient
        # lifetime, not a process-global cache or an authenticated transport.
        with _cloud_tls_owner_lock:
            cache = getattr(cloud, "_costflow_business_api_tls_context_cache", None)
            if cache is None:
                cache = _TLSContextCache()
                cloud._costflow_business_api_tls_context_cache = cache
            client._tls_context_cache = cache
    return client


def bind_business_api_session_callbacks(
    cloud: CloudClient,
    *,
    session_boundary_callback: Callable[[dict[str, Any]], None],
    auth_failure_callback: Callable[[BusinessApiAuthError], None],
) -> None:
    """Bind every CloudClient-derived Business API client to one UI session boundary."""
    if cloud is None:
        raise ValueError("cloud client is required for business API session callbacks")
    if not callable(session_boundary_callback) or not callable(auth_failure_callback):
        raise ValueError("business API session callbacks must be callable")
    cloud._costflow_business_api_session_boundary_callback = session_boundary_callback
    cloud._costflow_business_api_auth_failure_callback = auth_failure_callback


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
        detail = payload.get("detail")
        if isinstance(detail, dict) and detail.get("message"):
            return str(detail["message"])
        if detail:
            return str(detail)
    return str(text or "").strip()


def _login_status(text: str) -> dict[str, int]:
    try:
        payload = json.loads(text)
        detail = payload.get("detail", payload)
        if not isinstance(detail, dict) or detail.get("code") not in {"login_rejected", "login_temporarily_locked"}:
            return {}
        status = detail.get("login_status") or {}
        return {key: status[key] for key in ("failure_count", "remaining_attempts", "retry_after_seconds")
                if isinstance(status, dict) and type(status.get(key)) is int and status[key] >= 0}
    except (TypeError, ValueError, AttributeError):
        return {}


def _error_code(text: str) -> str:
    try:
        payload = json.loads(text) if text else {}
    except Exception:
        return ""
    if not isinstance(payload, dict):
        return ""
    detail = payload.get("detail")
    if isinstance(detail, dict) and detail.get("code"):
        return str(detail["code"])
    return str(payload.get("code") or "")


def _error_diagnostics_id(text: str) -> str:
    try:
        payload = json.loads(text) if text else {}
    except Exception:
        return ""
    if not isinstance(payload, dict):
        return ""
    detail = payload.get("detail")
    if isinstance(detail, dict) and detail.get("diagnostics_id"):
        return str(detail["diagnostics_id"])
    return str(payload.get("diagnostics_id") or "")


def _decode_http_body(body: bytes, headers: dict[str, str]) -> str:
    if str(headers.get("content-encoding") or "").casefold() == "gzip":
        body = gzip.decompress(body)
    return bytes(body or b"").decode("utf-8", errors="replace")

