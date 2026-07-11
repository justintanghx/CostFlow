"""Streaming raw-body client for the authorization-first import endpoint."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol


class RawImportTransport(Protocol):
    def __call__(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body_chunks: Iterable[bytes],
        timeout_seconds: float,
    ) -> tuple[int, bytes]: ...


class ImportCancelled(RuntimeError):
    pass


class RawImportFailed(RuntimeError):
    pass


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


class RawFileImportClient:
    """Send an import file as chunks without buffering or multipart encoding."""

    def __init__(
        self,
        *,
        base_url: str,
        token_provider: Callable[[], str],
        transport: RawImportTransport,
        chunk_bytes: int = 64 * 1024,
        timeout_seconds: float = 30.0,
        retries: int = 1,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token_provider = token_provider
        self._transport = transport
        self._chunk_bytes = max(1, int(chunk_bytes))
        self._timeout_seconds = float(timeout_seconds)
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
        if not request.idempotency_key or not request.actor_session_id or not request.org_id:
            raise ValueError("org_id, actor_session_id, and idempotency_key are required")
        total = os.path.getsize(request.file_path)
        headers = self._headers(request)
        last_error: Exception | None = None
        for attempt in range(self._retries + 1):
            try:
                status, body = self._transport(
                    "POST",
                    f"{self._base_url}/imports/files",
                    headers,
                    self._chunks(request.file_path, total, cancelled, progress),
                    self._timeout_seconds,
                )
                if 200 <= status < 300:
                    return _decode_response(body)
                raise RawImportFailed(f"secure import failed with HTTP {status}: {_body_text(body)}")
            except ImportCancelled:
                raise
            except Exception as exc:
                last_error = exc
                if attempt >= self._retries:
                    break
        raise RawImportFailed(f"secure import failed after {self._retries + 1} attempt(s): {last_error}") from last_error

    def _headers(self, request: RawImportRequest) -> dict[str, str]:
        token = str(self._token_provider() or "").strip()
        if not token:
            raise RawImportFailed("file import requires an Authorization token")
        headers = {
            "Content-Type": "application/octet-stream",
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": request.idempotency_key,
            "X-CostFlow-Actor-Session-Id": request.actor_session_id,
            "X-CostFlow-Org-Id": request.org_id,
            "X-CostFlow-Import-Type": request.import_type,
            "X-CostFlow-Filename": os.path.basename(request.file_path),
            "X-CostFlow-Project-Ids": ",".join(request.project_ids),
            "X-CostFlow-Base-Revision": str(request.base_revision),
            "X-CostFlow-Client-Version": request.client_version,
        }
        return headers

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


class RawFileImportWorker:
    """Cooperative worker facade for callers that need cancel/progress state."""

    def __init__(self, client: RawFileImportClient, request: RawImportRequest) -> None:
        self._client = client
        self._request = request
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self, *, progress: Callable[[int, int], None] | None = None) -> dict[str, Any]:
        return self._client.upload(self._request, cancelled=self._cancelled.is_set, progress=progress)


def _decode_response(body: bytes) -> dict[str, Any]:
    try:
        value = json.loads(body.decode("utf-8")) if body else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RawImportFailed("secure import returned invalid JSON") from exc
    if not isinstance(value, dict):
        raise RawImportFailed("secure import returned a non-object response")
    return value


def _body_text(body: bytes) -> str:
    return body.decode("utf-8", errors="replace")[:300]
