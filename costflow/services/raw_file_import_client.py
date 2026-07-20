"""Streaming raw-body client for the authorization-first import endpoint."""

from __future__ import annotations

import json
import os
import threading
import urllib.parse
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from .source_import_contract import validate_source_import_contract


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

    def __call__(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body_chunks: Iterable[bytes],
        timeout_seconds: float,
    ) -> tuple[int, bytes]:
        import httpx

        with httpx.Client(verify=self._verify, timeout=timeout_seconds) as client:
            response = client.request(
                method,
                url,
                headers=headers,
                content=body_chunks,
            )
        return int(response.status_code), bytes(response.content)


class ImportCancelled(RuntimeError):
    pass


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
    ) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)
        self.operation_id = str(operation_id)
        self.diagnostics_id = str(diagnostics_id)
        self.retryable = bool(retryable)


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


class RawFileImportClient:
    """Send an import file as chunks without buffering or multipart encoding."""

    def __init__(
        self,
        *,
        base_url: str,
        token_provider: Callable[[], str],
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
        )
        return _validate_preview(response, operation_id=operation_id, diagnostics_id=diagnostics_id)

    def confirm(
        self,
        request: RawImportRequest,
        *,
        run_id: str,
        preview_token: str,
        ramp_resolutions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        self._validate_request(request)
        clean_run_id = _required_value(run_id, "run_id")
        clean_token = _required_value(preview_token, "preview_token")
        body = _json_body(
            {
                "preview_token": clean_token,
                "base_revision": request.base_revision,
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
        )

    def _send(
        self,
        *,
        method: str,
        path: str,
        headers: dict[str, str],
        body_chunks: Callable[[], Iterable[bytes]],
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        attempt = 0
        session_retried = False
        effective_timeout = (
            self._timeout_seconds
            if timeout_seconds is None
            else float(timeout_seconds)
        )
        while attempt <= self._retries:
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
                if attempt < self._retries:
                    attempt += 1
                    continue
                raise RawImportFailed(
                    (
                        "secure import network failed after "
                        f"{self._retries + 1} attempt(s): {exc}"
                    ),
                    code="network_error",
                    operation_id=headers["X-CostFlow-Operation-Id"],
                    diagnostics_id=headers["X-CostFlow-Diagnostics-Id"],
                    retryable=True,
                ) from exc
            if 200 <= status < 300:
                return _decode_response(body)
            failure = _response_failure(status, body, headers=headers)
            if (
                status == 401
                and failure.code == "session_unknown"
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
            if attempt < self._retries and _retryable_status(status):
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
            "X-CostFlow-Filename": os.path.basename(request.file_path),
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
    return RawFileImportClient(
        base_url=load_business_api_url(db),
        token_provider=token_provider,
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

    def __init__(self, client: RawFileImportClient, request: RawImportRequest) -> None:
        self._client = client
        self._request = request
        self._cancelled = threading.Event()
        self._preview: dict[str, Any] | None = None

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self, *, progress: Callable[[int, int], None] | None = None) -> dict[str, Any]:
        return self.preview(progress=progress)

    def preview(
        self, *, progress: Callable[[int, int], None] | None = None
    ) -> dict[str, Any]:
        self._preview = self._client.upload(
            self._request,
            cancelled=self._cancelled.is_set,
            progress=progress,
        )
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
        if ramp_resolutions:
            kwargs["ramp_resolutions"] = ramp_resolutions
        response = self._client.confirm(self._request, **kwargs)
        if (
            response.get("status") == "awaiting_confirmation"
            and response.get("preview_token")
        ):
            self._preview = dict(response)
        return response

    def cancel_preview(self) -> dict[str, Any]:
        preview = self._require_preview()
        return self._client.cancel(self._request, run_id=str(preview["run_id"]))

    def _require_preview(self) -> dict[str, Any]:
        if self._preview is None:
            raise RawImportFailed(
                "file import preview must complete before confirm or cancel",
                code="preview_required",
            )
        return self._preview


def _decode_response(body: bytes) -> dict[str, Any]:
    try:
        value = json.loads(body.decode("utf-8")) if body else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RawImportFailed("secure import returned invalid JSON") from exc
    if not isinstance(value, dict):
        raise RawImportFailed("secure import returned a non-object response")
    return value


def _validate_preview(
    value: dict[str, Any], *, operation_id: str, diagnostics_id: str
) -> dict[str, Any]:
    if (
        not str(value.get("run_id") or "").strip()
        or not str(value.get("preview_token") or "").strip()
        or value.get("status") != "awaiting_confirmation"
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
