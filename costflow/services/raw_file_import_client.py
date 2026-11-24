"""Streaming raw-body client for the authorization-first import endpoint."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import urllib.parse
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from .source_import_contract import validate_source_import_contract

_BUDGET_PREVIEW_WAIT_SECONDS = 60.0
_BUDGET_PREVIEW_POLL_SECONDS = 1.0


class RawImportTransport(Protocol):
    def __call__(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body_chunks: Iterable[bytes],
        timeout_seconds: float,
    ) -> tuple[int, bytes]: ...


class HttpxRawImportTransport:
    """Stream raw request chunks through the desktop's HTTPX runtime."""

    def __init__(self, *, verify: Any = True) -> None:
        self._verify = verify
        self._active_lock = threading.Lock()
        self._active_client = None

    def __call__(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body_chunks: Iterable[bytes],
        timeout_seconds: float,
    ) -> tuple[int, bytes]:
        import httpx

        # Use the same first-party direct route as login, heartbeat and the
        # business API. Machine proxies must not redirect a raw import upload.
        with httpx.Client(verify=self._verify, timeout=timeout_seconds, trust_env=False) as client:
            with self._active_lock:
                self._active_client = client
            try:
                response = client.request(
                    method,
                    url,
                    headers=headers,
                    content=body_chunks,
                )
            finally:
                with self._active_lock:
                    if self._active_client is client:
                        self._active_client = None
        return int(response.status_code), bytes(response.content)

    def cancel_active(self) -> None:
        """Interrupt the current socket wait without retrying the preview POST."""

        with self._active_lock:
            client = self._active_client
        if client is not None:
            client.close()


class ImportCancelled(RuntimeError):
    pass


class _BudgetPreviewWaitCancelled(ImportCancelled):
    retryable = True


class RawImportFailed(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status: int = 0,
        code: str = "",
        operation_id: str = "",
        diagnostics_id: str = "",
        retryable: bool = False,
        file_hash: str = "",
        file_bytes: int = 0,
    ) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)
        self.operation_id = str(operation_id)
        self.diagnostics_id = str(diagnostics_id)
        self.retryable = bool(retryable)
        self.file_hash = str(file_hash)
        self.file_bytes = int(file_bytes)


@dataclass(frozen=True)
class RawImportRequest:
    import_type: str
    file_path: str
    org_id: str
    actor_session_id: str
    idempotency_key: str
    project_ids: tuple[str, ...] = ()
    base_revision: int = 0
    client_version: str = ""
    import_mode: str = "incremental"
    form_key: str = ""
    snapshot_mode: str = ""
    identity_version: str = ""
    column_mapping: dict | None = None
    capture: object | None = None
    lark_import_intent: str = ""


class RawFileImportClient:
    """Send an import file as chunks without buffering or multipart encoding."""

    def __init__(
        self,
        *,
        base_url: str,
        token_provider: Callable[[], str],
        token_refresher: Callable[[str], str] | None = None,
        session_registrar: Callable[[], dict[str, Any]] | None = None,
        session_boundary_callback: Callable[[dict[str, Any]], None] | None = None,
        auth_failure_callback: Callable[[RawImportFailed], None] | None = None,
        transport: RawImportTransport,
        chunk_bytes: int = 64 * 1024,
        timeout_seconds: float = 30.0,
        confirm_timeout_seconds: float | None = None,
        retries: int = 1,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token_provider = token_provider
        self._token_refresher = token_refresher
        self._session_registrar = session_registrar
        self._session_boundary_callback = session_boundary_callback
        self._auth_failure_callback = auth_failure_callback
        self._transport = transport
        self._chunk_bytes = max(1, int(chunk_bytes))
        self._timeout_seconds = float(timeout_seconds)
        self._confirm_timeout_seconds = (
            self._timeout_seconds
            if confirm_timeout_seconds is None
            else float(confirm_timeout_seconds)
        )
        self._retries = max(0, int(retries))

    def upload(
        self,
        request: RawImportRequest,
        *,
        cancelled: Callable[[], bool] | None = None,
        progress: Callable[[int, int], None] | None = None,
    ) -> dict[str, Any]:
        if not os.path.isfile(request.file_path):
            raise FileNotFoundError(request.file_path)
        self._validate_request(request)
        total = os.path.getsize(request.file_path)
        operation_id, diagnostics_id = _request_ids()
        headers = self._headers(
            request,
            content_type="application/octet-stream",
            operation_id=operation_id,
            diagnostics_id=diagnostics_id,
        )
        response = self._send(
            method="POST",
            path="/imports/files",
            headers=headers,
            body_chunks=lambda: self._chunks(
                request.file_path, total, cancelled, progress
            ),
            retry_limit=0,
            allow_session_retry=False,
            cancelled=cancelled,
        )
        if request.import_type == "project_budget" and response.get("status") == "validating":
            raise RawImportFailed(
                "import preview is still validating", code="preview_validating",
                operation_id=operation_id, diagnostics_id=diagnostics_id, retryable=True,
            )
        return _validate_preview(response, operation_id=operation_id, diagnostics_id=diagnostics_id)

    def resume(
        self,
        request: RawImportRequest,
        *,
        cancelled: Callable[[], bool] | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Recover one existing preview identity without uploading its file again."""

        self._validate_request(request)
        operation_id, diagnostics_id = _request_ids()
        headers = self._headers(
            request,
            content_type="application/json",
            operation_id=operation_id,
            diagnostics_id=diagnostics_id,
        )
        response = self._send(
            method="POST",
            path="/imports/files/resume",
            headers=headers,
            body_chunks=lambda: (b"{}",),
            retry_limit=0,
            allow_session_retry=False,
            cancelled=cancelled,
            timeout_seconds=(None if timeout_seconds is None else
                             min(self._timeout_seconds, timeout_seconds)),
        )
        status = str(response.get("status") or "").strip()
        if status == "validating":
            if request.import_type == "project_budget" and response.get("recovery") == "file_required":
                digest = str(response.get("file_hash") or "")
                size = response.get("file_bytes")
                if (len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)
                        or type(size) is not int or size < 1):
                    raise RawImportFailed("invalid budget recovery binding", code="invalid_preview")
                raise RawImportFailed(
                    "The interrupted budget preview needs the original file",
                    code="preview_file_required", retryable=True,
                    operation_id=operation_id, diagnostics_id=diagnostics_id,
                    file_hash=digest, file_bytes=size,
                )
            raise RawImportFailed(
                "import preview is still validating",
                code="preview_validating",
                operation_id=operation_id,
                diagnostics_id=diagnostics_id,
                retryable=True,
            )
        if status in {"failed", "cancelled"}:
            raise RawImportFailed(
                str(response.get("error") or f"import preview is {status}"),
                code=f"preview_{status}",
            )
        if status == "succeeded":
            return response
        if status == "recovery_confirmation_required" and _native_contract_file(request):
            if (not response.get("run_id") or not response.get("preview_token")
                    or response.get("recovery") != {
                        "kind": "expired_contract_apply", "persisted_status": "applying",
                        "requires_confirmation": True,
                    }):
                raise RawImportFailed("invalid contract recovery preview",
                                      code="invalid_preview", retryable=True)
            return response
        return _validate_preview(
            response,
            operation_id=operation_id,
            diagnostics_id=diagnostics_id,
            allow_contract_recovery=request.import_type == "contract_ledger",
        )

    def cancel_active(self) -> None:
        cancel = getattr(self._transport, "cancel_active", None)
        if callable(cancel):
            cancel()

    def cancel_identity(self, request: RawImportRequest) -> dict[str, Any]:
        self._validate_request(request)
        return self._send_json(
            request,
            path="/imports/files/cancel-by-idempotency",
            body=_json_body({"idempotency_key": request.idempotency_key}),
        )

    def confirm(
        self,
        request: RawImportRequest,
        *,
        run_id: str,
        preview_token: str,
        ramp_resolutions: list[dict[str, Any]] | None = None,
        source_contract_replacement: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._validate_request(request)
        clean_run_id = _required_value(run_id, "run_id")
        clean_token = _required_value(preview_token, "preview_token")
        body = _json_body(
            {
                "preview_token": clean_token,
                "base_revision": request.base_revision,
                **({"source_contract_replacement": source_contract_replacement}
                   if source_contract_replacement is not None else {}),
                **(
                    {"ramp_resolutions": list(ramp_resolutions)}
                    if ramp_resolutions
                    else {}
                ),
            }
        )
        return self._send_json(
            request,
            path=(
                f"/imports/files/{urllib.parse.quote(clean_run_id, safe='')}/confirm"
            ),
            body=body,
            timeout_seconds=self._confirm_timeout_seconds,
            **({"retry_limit": 0} if _native_contract_file(request) else {}),
        )

    def cancel(self, request: RawImportRequest, *, run_id: str) -> dict[str, Any]:
        self._validate_request(request)
        clean_run_id = _required_value(run_id, "run_id")
        response = self._send_json(
            request,
            path=f"/imports/files/{urllib.parse.quote(clean_run_id, safe='')}/cancel",
            body=_json_body(
                {
                    "base_revision": request.base_revision,
                    "idempotency_key": request.idempotency_key,
                }
            ),
        )
        if (
            str(response.get("run_id") or "") != clean_run_id
            or response.get("status") != "cancelled"
        ):
            raise RawImportFailed(
                "secure import cancel returned an invalid lifecycle response",
                status=200,
                code="invalid_cancel",
            )
        return response

    def _send_json(
        self,
        request: RawImportRequest,
        *,
        path: str,
        body: bytes,
        timeout_seconds: float | None = None,
        retry_limit: int | None = None,
    ) -> dict[str, Any]:
        operation_id, diagnostics_id = _request_ids()
        headers = self._headers(
            request,
            content_type="application/json",
            operation_id=operation_id,
            diagnostics_id=diagnostics_id,
        )
        return self._send(
            method="POST",
            path=path,
            headers=headers,
            body_chunks=lambda: (body,),
            timeout_seconds=timeout_seconds,
            retry_limit=retry_limit,
        )

    def _send(
        self,
        *,
        method: str,
        path: str,
        headers: dict[str, str],
        body_chunks: Callable[[], Iterable[bytes]],
        timeout_seconds: float | None = None,
        retry_limit: int | None = None,
        allow_session_retry: bool = True,
        cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        attempt = 0
        session_retried = False
        token_retried = False
        effective_retries = (
            self._retries
            if retry_limit is None
            else max(0, int(retry_limit))
        )
        effective_timeout = (
            self._timeout_seconds
            if timeout_seconds is None
            else float(timeout_seconds)
        )
        while attempt <= effective_retries:
            if cancelled and cancelled():
                raise ImportCancelled("file import cancelled")
            try:
                status, body = self._transport(
                    method,
                    self._base_url + path,
                    headers,
                    body_chunks(),
                    effective_timeout,
                )
            except ImportCancelled:
                raise
            except Exception as exc:
                if cancelled and cancelled():
                    raise ImportCancelled("file import cancelled") from exc
                if attempt < effective_retries:
                    attempt += 1
                    continue
                raise RawImportFailed(
                    (
                        "secure import network failed after "
                        f"{effective_retries + 1} attempt(s): {exc}"
                    ),
                    code="network_error",
                    operation_id=headers["X-CostFlow-Operation-Id"],
                    diagnostics_id=headers["X-CostFlow-Diagnostics-Id"],
                    retryable=True,
                ) from exc
            if 200 <= status < 300:
                return _decode_response(body)
            failure = _response_failure(status, body, headers=headers)
            if (status == 401 and failure.code in {"invalid_token", "token_expired"}
                    and not token_retried and self._token_refresher is not None):
                from .cloud import is_temporary_session_failure

                rejected = headers.get("Authorization", "").removeprefix("Bearer ")
                try:
                    token = self._token_refresher(rejected)
                except Exception as exc:
                    temporary = is_temporary_session_failure(exc)
                    error = RawImportFailed(
                        "secure import access token renewal failed",
                        status=503 if temporary else 401,
                        code=str(getattr(exc, "code", "") or "session_refresh_unavailable"),
                        operation_id=headers["X-CostFlow-Operation-Id"],
                        diagnostics_id=str(getattr(exc, "diagnostics_id", "")
                                           or headers["X-CostFlow-Diagnostics-Id"]),
                        retryable=temporary,
                    )
                    raise (error if temporary else self._auth_failure(error)) from exc
                if token and token != rejected:
                    headers = {**headers, "Authorization": f"Bearer {token}"}
                    token_retried = True
                    continue
            if (
                status == 401
                and failure.code == "session_unknown"
                and allow_session_retry
                and not session_retried
                and self._session_registrar is not None
            ):
                try:
                    registered = self._session_registrar()
                except Exception as exc:
                    raise self._auth_failure(
                        RawImportFailed(
                            str(exc) or "secure import active session re-registration failed",
                            status=401,
                            code=str(
                                getattr(exc, "code", "")
                                or "session_reregistration_failed"
                            ),
                            operation_id=headers["X-CostFlow-Operation-Id"],
                            diagnostics_id=str(
                                getattr(exc, "diagnostics_id", "")
                                or headers["X-CostFlow-Diagnostics-Id"]
                            ),
                        )
                    ) from exc
                if not isinstance(registered, dict) or registered.get("active") is not True:
                    raise self._auth_failure(
                        RawImportFailed(
                            "secure import active session re-registration failed",
                            status=401,
                            code="session_not_active",
                            operation_id=headers["X-CostFlow-Operation-Id"],
                            diagnostics_id=headers["X-CostFlow-Diagnostics-Id"],
                        )
                    )
                token = str(self._token_provider() or "").strip()
                if not token:
                    raise self._auth_failure(
                        RawImportFailed(
                            "secure import session re-registration returned no token",
                            status=401,
                            code="authentication_required",
                            operation_id=headers["X-CostFlow-Operation-Id"],
                            diagnostics_id=headers["X-CostFlow-Diagnostics-Id"],
                        )
                    )
                self._notify_session_boundary(registered, headers=headers)
                headers["Authorization"] = f"Bearer {token}"
                session_retried = True
                continue
            if attempt < effective_retries and _retryable_status(status):
                attempt += 1
                continue
            if status == 401:
                failure = self._auth_failure(failure)
            raise failure
        raise AssertionError("secure import retry loop exited unexpectedly")

    @staticmethod
    def _validate_request(request: RawImportRequest) -> None:
        if not request.idempotency_key or not request.actor_session_id or not request.org_id:
            raise ValueError("org_id, actor_session_id, and idempotency_key are required")
        validate_source_import_contract(
            import_type=request.import_type,
            import_mode=request.import_mode,
            form_key=request.form_key,
            snapshot_mode=request.snapshot_mode,
            identity_version=request.identity_version,
        )

    def _headers(
        self,
        request: RawImportRequest,
        *,
        content_type: str,
        operation_id: str,
        diagnostics_id: str,
    ) -> dict[str, str]:
        token = str(self._token_provider() or "").strip()
        if not token:
            raise self._auth_failure(
                RawImportFailed(
                    "file import requires an Authorization token",
                    code="authentication_required",
                    operation_id=operation_id,
                    diagnostics_id=diagnostics_id,
                )
            )
        headers = {
            "Content-Type": content_type,
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": request.idempotency_key,
            "X-CostFlow-Actor-Session-Id": request.actor_session_id,
            "X-CostFlow-Org-Id": request.org_id,
            "X-CostFlow-Import-Type": request.import_type,
            "X-CostFlow-Filename": urllib.parse.quote(os.path.basename(request.file_path), safe=""),
            "X-CostFlow-Filename-Encoding": "percent-utf-8",
            "X-CostFlow-Project-Ids": ",".join(request.project_ids),
            "X-CostFlow-Base-Revision": str(request.base_revision),
            "X-CostFlow-Client-Version": request.client_version,
            "X-CostFlow-Import-Mode": str(request.import_mode or "incremental").strip().casefold(),
            "X-CostFlow-Operation-Id": operation_id,
            "X-CostFlow-Diagnostics-Id": diagnostics_id,
        }
        if request.form_key:
            headers["X-CostFlow-Form-Key"] = request.form_key
        if request.snapshot_mode:
            headers["X-CostFlow-Snapshot-Mode"] = request.snapshot_mode
        if request.identity_version:
            headers["X-CostFlow-Identity-Version"] = request.identity_version
        if request.column_mapping is not None:
            headers["X-CostFlow-Column-Mapping"] = json.dumps(request.column_mapping, ensure_ascii=True, separators=(",", ":"))
        if request.lark_import_intent:
            headers["X-CostFlow-Lark-Import-Intent"] = request.lark_import_intent
        return headers

    def _notify_session_boundary(
        self,
        registered: dict[str, Any],
        *,
        headers: dict[str, str],
    ) -> None:
        callback = self._session_boundary_callback
        if not callable(callback):
            return
        try:
            callback(dict(registered))
        except Exception as exc:
            raise self._auth_failure(
                RawImportFailed(
                    "secure import active session boundary could not be published",
                    status=401,
                    code="session_boundary_unavailable",
                    operation_id=headers["X-CostFlow-Operation-Id"],
                    diagnostics_id=headers["X-CostFlow-Diagnostics-Id"],
                )
            ) from exc

    def _auth_failure(self, failure: RawImportFailed) -> RawImportFailed:
        callback = self._auth_failure_callback
        if callable(callback):
            try:
                callback(failure)
            except Exception as exc:
                print(f"secure import auth-failure callback warning: {exc}")
        return failure

    def _chunks(
        self,
        path: str,
        total: int,
        cancelled: Callable[[], bool] | None,
        progress: Callable[[int, int], None] | None,
    ) -> Iterable[bytes]:
        sent = 0
        with open(path, "rb") as source:
            while True:
                if cancelled and cancelled():
                    raise ImportCancelled("file import cancelled")
                chunk = source.read(self._chunk_bytes)
                if not chunk:
                    break
                sent += len(chunk)
                if progress:
                    progress(sent, total)
                yield chunk


def build_raw_file_import_client_from_cloud(
    db,
    cloud,
    *,
    transport: RawImportTransport | None = None,
    timeout_seconds: float = 30.0,
    confirm_timeout_seconds: float | None = None,
    retries: int = 1,
) -> RawFileImportClient:
    """Build the accepted raw lifecycle client from desktop cloud context."""
    from .business_api_client import load_business_api_url
    from .cloud import _httpx_verify_value

    token_provider = (lambda: cloud._access_token()) if cloud is not None else (lambda: "")
    session_registrar = (
        (lambda: cloud.ensure_active_session(force=True)) if cloud is not None else None
    )
    session_boundary_callback = (
        getattr(
            cloud,
            "_costflow_business_api_session_boundary_callback",
            None,
        )
        if cloud is not None
        else None
    )
    auth_failure_callback = (
        getattr(
            cloud,
            "_costflow_business_api_auth_failure_callback",
            None,
        )
        if cloud is not None
        else None
    )
    bound_base_url = str(
        getattr(cloud, "_costflow_verified_business_api_url", "") or ""
    ).strip()
    return RawFileImportClient(
        base_url=bound_base_url or load_business_api_url(db),
        token_provider=token_provider,
        token_refresher=getattr(cloud, "refresh_access_token", None),
        session_registrar=session_registrar,
        session_boundary_callback=session_boundary_callback,
        auth_failure_callback=auth_failure_callback,
        transport=transport or HttpxRawImportTransport(verify=_httpx_verify_value()),
        timeout_seconds=timeout_seconds,
        confirm_timeout_seconds=confirm_timeout_seconds,
        retries=retries,
    )


class RawFileImportWorker:
    """Cooperative worker facade for callers that need cancel/progress state."""

    def __init__(
        self,
        client: RawFileImportClient,
        request: RawImportRequest,
        *,
        resume_existing: bool = False,
        resume_only: bool = False,
    ) -> None:
        self._client = client
        self._request = request
        self._cancelled = threading.Event()
        self._preview: dict[str, Any] | None = None
        self._resume_existing = bool(resume_existing)
        self._resume_only = bool(resume_only)
        self._preview_outcome_unknown = False

    @property
    def preview_outcome_unknown(self) -> bool:
        return self._preview_outcome_unknown

    def cancel(self) -> None:
        self._cancelled.set()
        self._client.cancel_active()

    def run(self, *, progress: Callable[[int, int], None] | None = None) -> dict[str, Any]:
        return self.preview(progress=progress)

    def preview(
        self, *, progress: Callable[[int, int], None] | None = None
    ) -> dict[str, Any]:
        budget = self._request.import_type == "project_budget"
        if budget:
            # A resumed identity already has an uncertain prior outcome. A
            # fresh request can still fail locally or be explicitly rejected.
            self._preview_outcome_unknown = self._resume_existing
        if self._resume_existing:
            try:
                self._preview = self._client.resume(
                    self._request,
                    cancelled=self._cancelled.is_set,
                )
                if self._resume_only and self._preview.get("status") != "succeeded":
                    # Retire a known uncommitted legacy preview, never mutate
                    # an uncertain/in-flight operation or upload/confirm again.
                    try:
                        self.cancel_preview()
                    except Exception as exc:
                        raise RawImportFailed("Legacy Lark operation outcome is uncertain; retry its result lookup",
                            code="legacy_lark_result_pending", retryable=True) from exc
                    raise RawImportFailed("Legacy Lark preview cancelled; select the file again to start a new delta import",
                        code="legacy_lark_restart_required")
            except ImportCancelled as exc:
                if budget:
                    raise _BudgetPreviewWaitCancelled(
                        "Budget preview lookup cancelled; the original request is retained") from exc
                if _native_contract_file(self._request):
                    raise RawImportFailed("Contract result lookup cancelled; original request retained",
                                          code="contract_import_result_pending", retryable=True) from exc
                try:
                    self._client.cancel_identity(self._request)
                except RawImportFailed:
                    pass
                raise
            except RawImportFailed as exc:
                if budget:
                    if exc.code in {"preview_validating", "network_error"}:
                        return self._wait_budget_preview(exc)
                    if exc.code == "preview_file_required" and not self._resume_only:
                        # This is an explicit durable missing-body response,
                        # not a 404 or an uncertain/active validation result.
                        path = self._request.file_path
                        if not os.path.isfile(path):
                            raise
                        digest = hashlib.sha256()
                        size = 0
                        with open(path, "rb") as source:
                            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                                if self._cancelled.is_set():
                                    raise _BudgetPreviewWaitCancelled(
                                        "Budget preview recovery cancelled; the original request is retained") from exc
                                digest.update(chunk)
                                size += len(chunk)
                        if size != exc.file_bytes or digest.hexdigest() != exc.file_hash:
                            raise RawImportFailed(
                                "Select the original budget file to recover its preview",
                                code="preview_file_mismatch", retryable=True,
                                operation_id=exc.operation_id, diagnostics_id=exc.diagnostics_id,
                            ) from exc
                        try:
                            self._preview = self._client.upload(
                                self._request, cancelled=self._cancelled.is_set, progress=progress)
                        except ImportCancelled as cancelled:
                            raise _BudgetPreviewWaitCancelled(
                                "Budget preview recovery cancelled; the original request is retained") from cancelled
                        except RawImportFailed as recovered:
                            if recovered.code in {"preview_validating", "network_error"}:
                                return self._wait_budget_preview(recovered)
                            raise
                        if self._cancelled.is_set():
                            raise _BudgetPreviewWaitCancelled(
                                "Budget preview recovery cancelled; the original request is retained") from exc
                        self._preview_outcome_unknown = False
                        return dict(self._preview)
                    self._preview_outcome_unknown = exc.code not in {"preview_failed", "preview_cancelled"}
                    raise
                if _native_contract_file(self._request):
                    if exc.code in {"preview_failed", "preview_cancelled"}:
                        raise
                    raise RawImportFailed("Original contract import outcome is not verified; no new upload was sent",
                                          code="contract_import_result_pending", retryable=True) from exc
                if exc.status != 404 or exc.code != "import_not_found":
                    raise
                if self._resume_only:
                    raise RawImportFailed("Legacy Lark import was not found; select the file again to start a new delta import",
                        code="legacy_lark_restart_required") from exc
                self._resume_existing = False
                self._preview = self._client.upload(
                    self._request,
                    cancelled=self._cancelled.is_set,
                    progress=progress,
                )
        else:
            if self._resume_only:
                raise RawImportFailed("Legacy Lark recovery cannot create an upload", code="legacy_lark_restart_required")
            try:
                if budget:
                    # Even a cancelled upload may have reached the server.
                    self._resume_existing = True
                self._preview = self._client.upload(
                    self._request,
                    cancelled=self._cancelled.is_set,
                    progress=progress,
                )
            except ImportCancelled as exc:
                if budget:
                    self._preview_outcome_unknown = True
                    raise _BudgetPreviewWaitCancelled(
                        "Budget preview upload cancelled; the original request is retained") from exc
                try:
                    self._client.cancel_identity(self._request)
                except RawImportFailed:
                    pass
                raise
            except RawImportFailed as exc:
                if _native_contract_file(self._request) and (exc.retryable or exc.status == 200):
                    raise RawImportFailed("Contract preview outcome is not verified; original request retained",
                                          code="contract_import_result_pending", retryable=True) from exc
                if budget:
                    # Only the first upload can establish rejection of a new
                    # identity. The same error on resume proves nothing about
                    # the original run. Retryable errors stay uncertain.
                    rejected = not exc.retryable and (
                        exc.status in {400, 403, 413, 422}
                        or exc.code == "authentication_required"
                    )
                    self._preview_outcome_unknown = not rejected
                    if rejected:
                        self._resume_existing = False
                    if exc.code in {"preview_validating", "network_error"}:
                        return self._wait_budget_preview(exc)
                raise
            except (OSError, ValueError):
                if budget:
                    # RawFileImportClient wraps transport errors; these direct
                    # errors come from its local file/request preflight.
                    self._resume_existing = False
                    self._preview_outcome_unknown = False
                raise
        if budget and self._cancelled.is_set():
            raise _BudgetPreviewWaitCancelled(
                "Budget preview wait cancelled; the original request is retained")
        self._preview_outcome_unknown = False
        if _native_contract_file(self._request) and self._preview.get("status") != "succeeded":
            binding = _native_contract_preview_binding(self._request, self._preview)
            if binding is None:
                report = {**self._preview["report"], "import_mode": "contract_capture_upsert"}
                return {**self._preview, "report": report}
        return dict(self._preview)

    def _wait_budget_preview(self, last_error: RawImportFailed) -> dict[str, Any]:
        """Only look up this request; waiting cannot upload, confirm or cancel it."""
        deadline = time.monotonic() + _BUDGET_PREVIEW_WAIT_SECONDS
        while True:
            remaining = deadline - time.monotonic()
            if self._cancelled.is_set() or (
                remaining > 0 and self._cancelled.wait(min(_BUDGET_PREVIEW_POLL_SECONDS, remaining))
            ):
                raise _BudgetPreviewWaitCancelled(
                    "Budget preview wait cancelled; the original request is retained")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RawImportFailed(
                    "Budget preview result is not yet verified; resume the original request",
                    code=("preview_validating" if last_error.code == "preview_validating"
                          else "preview_result_pending"), retryable=True,
                    operation_id=last_error.operation_id, diagnostics_id=last_error.diagnostics_id,
                ) from last_error
            try:
                self._preview = self._client.resume(
                    self._request, cancelled=self._cancelled.is_set, timeout_seconds=remaining)
            except ImportCancelled as exc:
                raise _BudgetPreviewWaitCancelled(
                    "Budget preview lookup cancelled; the original request is retained") from exc
            except RawImportFailed as exc:
                if exc.code not in {"preview_validating", "network_error"}:
                    self._preview_outcome_unknown = exc.code not in {"preview_failed", "preview_cancelled"}
                    raise
                last_error = exc
            else:
                if self._cancelled.is_set():
                    raise _BudgetPreviewWaitCancelled(
                        "Budget preview wait cancelled; the original request is retained")
                self._preview_outcome_unknown = False
                return dict(self._preview)

    def confirm(
        self,
        *,
        ramp_resolutions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        preview = self._require_preview()
        kwargs = {
            "run_id": str(preview["run_id"]),
            "preview_token": str(preview["preview_token"]),
        }
        if _native_contract_file(self._request):
            if ramp_resolutions:
                raise ValueError("native contract imports do not accept Ramp resolutions")
            binding = _native_contract_preview_binding(self._request, preview)
            if binding is not None:
                kwargs["source_contract_replacement"] = binding
        if ramp_resolutions:
            kwargs["ramp_resolutions"] = ramp_resolutions
        response = self._client.confirm(self._request, **kwargs)
        if (_native_contract_file(self._request) and response.get("status") != "succeeded"
                and not (response.get("ok") is True and response.get("preview_token") is None)):
            raise RawImportFailed("Contract confirmation result is not verified; original request retained",
                                  code="contract_import_result_pending", retryable=True)
        if (
            response.get("status") == "awaiting_confirmation"
            and response.get("preview_token")
        ):
            self._preview = dict(response)
        return response

    def cancel_preview(self) -> dict[str, Any]:
        preview = self._require_preview()
        if (_native_contract_file(self._request)
                and preview.get("status") == "recovery_confirmation_required"):
            # Closing a recovery prompt leaves the original uncertain operation
            # intact and its idempotency identity available for another lookup.
            raise RawImportFailed("Interrupted contract import was not reconfirmed; original request retained",
                                  code="contract_import_result_pending", retryable=True)
        if preview.get("status") == "recovery_confirmation_required":
            return {"run_id": preview["run_id"], "status": "recovery_deferred",
                    "persisted_status": "applying"}
        return self._client.cancel(self._request, run_id=str(preview["run_id"]))

    def _require_preview(self) -> dict[str, Any]:
        if self._preview is None:
            raise RawImportFailed(
                "file import preview must complete before confirm or cancel",
                code="preview_required",
            )
        return self._preview


def _native_contract_file(request: RawImportRequest) -> bool:
    return (request.import_type == "contract_ledger"
            and os.path.splitext(request.file_path)[1].casefold() == ".json")


def _native_contract_preview_binding(request, preview):
    """Require authoritative mode and exact uploaded bytes before showing Yes."""
    def fail():
        return RawImportFailed("Contract snapshot did not match the verified import preview; nothing confirmed",
                               code="contract_import_preview_mismatch", retryable=True)

    report = preview.get("report")
    if not isinstance(report, dict):
        raise fail()
    try:
        with open(request.file_path, "rb") as source:
            payload = source.read(50 * 1024 * 1024 + 1)
        if len(payload) > 50 * 1024 * 1024 or hashlib.sha256(payload).hexdigest() != report.get("sha256"):
            raise fail()
        manifest = json.loads(payload)
    except (OSError, ValueError, UnicodeError) as exc:
        raise fail() from exc
    if (not isinstance(manifest, dict) or manifest.get("schema") != "costflow.source-contract-import.v1"
            or "historical_contract_reset" in manifest):
        raise fail()
    mode = manifest.get("mode", "upsert")
    ack = report.get("source_contract_replacement")
    if mode == "upsert" and ack is None and report.get("import_mode") == "incremental":
        return None
    if mode != "replace_all_recoverable" or report.get("import_mode") != mode:
        raise fail()
    if type(ack) is not dict or type(ack.get("base_revision")) is not int:
        raise fail()
    expected_hash = manifest.get("expected_ledger_hash")
    source_hash = ack.get("source_hash")
    if (manifest.get("operation_scope") != "organization" or
            not all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
                    for value in (source_hash, expected_hash))):
        raise fail()
    expected = {"mode": mode, "operation_scope": "organization",
                "source_kind": "verified_lark_contract_capture", "source_key": "sfh_contracts",
                "source_hash": source_hash, "expected_ledger_hash": expected_hash,
                "base_revision": request.base_revision}
    if ack != expected:
        raise fail()
    return expected


def _decode_response(body: bytes) -> dict[str, Any]:
    try:
        value = json.loads(body.decode("utf-8")) if body else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RawImportFailed("secure import returned invalid JSON") from exc
    if not isinstance(value, dict):
        raise RawImportFailed("secure import returned a non-object response")
    return value


def _validate_preview(
    value: dict[str, Any], *, operation_id: str, diagnostics_id: str,
    allow_contract_recovery: bool = False,
) -> dict[str, Any]:
    recovery = value.get("recovery")
    valid_recovery = (
        allow_contract_recovery
        and value.get("status") == "recovery_confirmation_required"
        and isinstance(recovery, dict)
        and recovery == {
            "kind": "expired_contract_apply",
            "persisted_status": "applying",
            "requires_confirmation": True,
        }
        and recovery.get("requires_confirmation") is True
        and isinstance(value.get("report"), dict)
        and isinstance(value.get("run_id"), str)
        and isinstance(value.get("preview_token"), str)
    )
    if (
        not str(value.get("run_id") or "").strip()
        or not str(value.get("preview_token") or "").strip()
        or (value.get("status") != "awaiting_confirmation" and not valid_recovery)
    ):
        raise RawImportFailed(
            "secure import did not return a durable confirmation preview",
            status=200,
            code="invalid_preview",
            operation_id=operation_id,
            diagnostics_id=diagnostics_id,
        )
    return value


def _response_failure(
    status: int, body: bytes, *, headers: dict[str, str]
) -> RawImportFailed:
    payload = _error_payload(body)
    message = str(payload.get("message") or "").strip() or body.decode(
        "utf-8", errors="replace"
    )[:300]
    return RawImportFailed(
        f"secure import failed with HTTP {status}: {message}",
        status=status,
        code=str(payload.get("code") or f"http_{status}"),
        operation_id=str(
            payload.get("operation_id") or headers["X-CostFlow-Operation-Id"]
        ),
        diagnostics_id=str(
            payload.get("diagnostics_id") or headers["X-CostFlow-Diagnostics-Id"]
        ),
        retryable=bool(payload.get("retryable") or status >= 500),
    )


def _error_payload(body: bytes) -> dict[str, Any]:
    try:
        value = json.loads(body.decode("utf-8")) if body else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    if not isinstance(value, dict):
        return {}
    detail = value.get("detail")
    if isinstance(detail, dict):
        return {**value, **detail}
    if detail and not value.get("message"):
        return {**value, "message": str(detail)}
    return value


def _request_ids() -> tuple[str, str]:
    return uuid.uuid4().hex, uuid.uuid4().hex


def _json_body(value: dict[str, Any]) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _required_value(value: str, field: str) -> str:
    clean = str(value or "").strip()
    if not clean:
        raise ValueError(f"{field} is required")
    return clean


def _retryable_status(status: int) -> bool:
    return status == 429 or status >= 500
