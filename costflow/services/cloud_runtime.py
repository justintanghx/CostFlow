"""Single cloud-authority runtime used by every desktop business view.

The module deliberately exposes only five business capabilities: establish an
active session, load one authoritative snapshot, submit one mutation, start or
observe a server job, and subscribe to scoped change events.  HTTP details,
session recovery, revision/hash verification and the encrypted read cache stay
behind that boundary.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from costflow.paths import state_dir

from .business_api_read_cache import DpapiPayloadProtector, PayloadProtector


class CloudRuntimeError(RuntimeError):
    """Base error for fail-closed cloud-runtime operations."""


class CloudRuntimeAuthError(CloudRuntimeError):
    """Structured authentication/session failure with a supportable identity."""

    def __init__(self, message: str, *, code: str, diagnostics_id: str = "") -> None:
        super().__init__(message)
        self.code = str(code or "authentication_failed")
        self.diagnostics_id = str(diagnostics_id or "")


class CloudRuntimeConflictError(CloudRuntimeError):
    """Authoritative revision conflict that the UI must resolve explicitly."""

    def __init__(
        self,
        message: str,
        *,
        current_value: Any,
        current_revision: str,
        modified_by: str = "",
        modified_at: str = "",
        diagnostics_id: str = "",
    ) -> None:
        super().__init__(message)
        self.current_value = current_value
        self.current_revision = str(current_revision or "")
        self.modified_by = str(modified_by or "")
        self.modified_at = str(modified_at or "")
        self.diagnostics_id = str(diagnostics_id or "")


class SnapshotVerificationError(CloudRuntimeError):
    """A manifest, cached envelope or downloaded snapshot failed verification."""


@dataclass(frozen=True)
class CloudScope:
    account_id: str
    org_id: str
    project_id: str
    view_key: str

    def canonical(self) -> str:
        return _canonical_json(asdict(self))


@dataclass(frozen=True)
class SessionReady:
    user_id: str
    session_id: str
    active: bool


@dataclass(frozen=True)
class SnapshotManifest:
    scope: CloudScope
    revision: str
    content_hash: str
    event_sequence: int


@dataclass(frozen=True)
class SnapshotEnvelope:
    manifest: SnapshotManifest
    payload: Any


@dataclass(frozen=True)
class MutationCommand:
    operation: str
    entity_type: str
    entity_id: str
    field_key: str = ""
    expected_revision: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    idempotency_key: str = ""
    client_mutation_id: str = ""


@dataclass(frozen=True)
class MutationResult:
    revision: str
    content_hash: str
    event_sequence: int
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class JobCommand:
    job_type: str
    scope: CloudScope
    payload: dict[str, Any] = field(default_factory=dict)
    idempotency_key: str = ""
    client_job_id: str = ""


@dataclass(frozen=True)
class JobStatus:
    job_id: str
    status: str
    progress: float = 0.0
    output_revision: str = ""
    diagnostics_id: str = ""


@dataclass(frozen=True)
class ChangeEvent:
    sequence: int
    scope: CloudScope
    revision: str
    content_hash: str
    event_type: str
    payload: Any = field(default_factory=dict)
    previous_content_hash: str = ""


class CloudRuntime(Protocol):
    """The only shared-business cloud boundary exposed to desktop UI code."""

    def ensure_session_ready(self) -> SessionReady: ...

    def load_authoritative_snapshot(self, scope: CloudScope) -> SnapshotEnvelope: ...

    def submit_mutation(self, command: MutationCommand) -> MutationResult: ...

    def start_job(self, command: JobCommand) -> JobStatus: ...

    def observe_job(self, job_id: str) -> JobStatus: ...

    def subscribe_scope_changes(
        self,
        scope: CloudScope,
        *,
        last_event_id: int = 0,
        stop_event: threading.Event | None = None,
    ) -> Iterator[ChangeEvent]: ...


class CloudRuntimeAdapter(Protocol):
    def ensure_session_ready(self) -> SessionReady: ...

    def fetch_snapshot_manifest(self, scope: CloudScope) -> SnapshotManifest: ...

    def fetch_snapshot(self, manifest: SnapshotManifest) -> SnapshotEnvelope: ...

    def submit_mutation(self, command: MutationCommand) -> MutationResult: ...

    def start_job(self, command: JobCommand) -> JobStatus: ...

    def observe_job(self, job_id: str) -> JobStatus: ...

    def stream_scope_changes(
        self,
        scope: CloudScope,
        *,
        last_event_id: int,
        stop_event: threading.Event | None = None,
    ) -> Iterable[ChangeEvent]: ...


class VerifiedSnapshotStore:
    """Encrypted current-snapshot store with an atomic per-scope switch.

    Scope and cache identities are SHA-256 digests.  Business payloads are
    compressed/protected by the same DPAPI boundary used by the existing API
    read cache.  A row can only be read by presenting the online manifest that
    names its exact revision and content hash.
    """

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        protector: PayloadProtector | None = None,
    ) -> None:
        self.path = str(path or Path(state_dir()) / "verified_cloud_snapshots.sqlite")
        self._protector = protector or DpapiPayloadProtector()
        self._lock = threading.RLock()
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS verified_snapshots (
                    cache_key TEXT PRIMARY KEY,
                    scope_key TEXT NOT NULL,
                    revision TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    event_sequence INTEGER NOT NULL,
                    payload BLOB NOT NULL,
                    activated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_verified_snapshot_scope "
                "ON verified_snapshots(scope_key)"
            )

    def load(self, manifest: SnapshotManifest) -> SnapshotEnvelope | None:
        _validate_manifest(manifest)
        cache_key = _cache_key(manifest)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT payload, revision, content_hash, event_sequence "
                "FROM verified_snapshots WHERE cache_key=?",
                (cache_key,),
            ).fetchone()
            if row is None:
                return None
            try:
                payload = json.loads(
                    self._protector.unprotect(bytes(row["payload"])).decode("utf-8")
                )
                envelope = SnapshotEnvelope(
                    manifest=SnapshotManifest(
                        scope=manifest.scope,
                        revision=str(row["revision"]),
                        content_hash=str(row["content_hash"]),
                        event_sequence=int(row["event_sequence"]),
                    ),
                    payload=payload,
                )
                _verify_snapshot(envelope, expected=manifest)
                return envelope
            except Exception:
                conn.execute("DELETE FROM verified_snapshots WHERE cache_key=?", (cache_key,))
                return None

    def activate(self, envelope: SnapshotEnvelope) -> SnapshotEnvelope:
        _verify_snapshot(envelope, expected=envelope.manifest)
        manifest = envelope.manifest
        cache_key = _cache_key(manifest)
        scope_key = _scope_key(manifest.scope)
        protected = self._protector.protect(
            _canonical_json(envelope.payload).encode("utf-8")
        )
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT OR REPLACE INTO verified_snapshots(
                    cache_key, scope_key, revision, content_hash,
                    event_sequence, payload, activated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cache_key,
                    scope_key,
                    manifest.revision,
                    manifest.content_hash,
                    manifest.event_sequence,
                    protected,
                    time.time(),
                ),
            )
            conn.execute(
                "DELETE FROM verified_snapshots WHERE scope_key=? AND cache_key<>?",
                (scope_key, cache_key),
            )
            conn.commit()
        return envelope

    def clear_scope(self, scope: CloudScope) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "DELETE FROM verified_snapshots WHERE scope_key=?",
                (_scope_key(scope),),
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn


class HttpCloudRuntime:
    """Cloud authority coordinator over one production or test adapter."""

    def __init__(
        self,
        adapter: CloudRuntimeAdapter,
        *,
        cache: VerifiedSnapshotStore | None = None,
        reconnect_delay_seconds: float = 0.25,
        max_reconnect_attempts: int | None = None,
    ) -> None:
        self._adapter = adapter
        self._cache = cache or VerifiedSnapshotStore()
        self._reconnect_delay_seconds = max(0.0, float(reconnect_delay_seconds))
        self._max_reconnect_attempts = (
            None if max_reconnect_attempts is None else max(0, int(max_reconnect_attempts))
        )
        self._known_hashes: dict[str, str] = {}

    def ensure_session_ready(self) -> SessionReady:
        ready = self._adapter.ensure_session_ready()
        if not ready.active:
            raise CloudRuntimeAuthError(
                "active cloud session was not established",
                code="session_not_active",
            )
        return ready

    def load_authoritative_snapshot(self, scope: CloudScope) -> SnapshotEnvelope:
        self.ensure_session_ready()
        manifest = self._adapter.fetch_snapshot_manifest(scope)
        _validate_manifest(manifest)
        if manifest.scope != scope:
            raise SnapshotVerificationError("snapshot manifest scope mismatch")
        cached = self._cache.load(manifest)
        if cached is not None:
            self._known_hashes[_scope_key(scope)] = manifest.content_hash
            return cached
        downloaded = self._adapter.fetch_snapshot(manifest)
        _verify_snapshot(downloaded, expected=manifest)
        activated = self._cache.activate(downloaded)
        self._known_hashes[_scope_key(scope)] = manifest.content_hash
        return activated

    def submit_mutation(self, command: MutationCommand) -> MutationResult:
        self.ensure_session_ready()
        _validate_mutation(command)
        result = self._adapter.submit_mutation(command)
        if not result.revision:
            raise CloudRuntimeError("mutation response omitted authoritative revision")
        return result

    def start_job(self, command: JobCommand) -> JobStatus:
        self.ensure_session_ready()
        if not command.job_type or not command.idempotency_key or not command.client_job_id:
            raise ValueError("job type, idempotency key and client job id are required")
        return self._adapter.start_job(command)

    def observe_job(self, job_id: str) -> JobStatus:
        self.ensure_session_ready()
        clean_job_id = str(job_id or "").strip()
        if not clean_job_id:
            raise ValueError("job_id is required")
        return self._adapter.observe_job(clean_job_id)

    def subscribe_scope_changes(
        self,
        scope: CloudScope,
        *,
        last_event_id: int = 0,
        stop_event: threading.Event | None = None,
    ) -> Iterator[ChangeEvent]:
        self.ensure_session_ready()
        last_sequence = max(0, int(last_event_id or 0))
        reconnect_attempts = 0
        while stop_event is None or not stop_event.is_set():
            try:
                for event in self._adapter.stream_scope_changes(
                    scope,
                    last_event_id=last_sequence,
                    stop_event=stop_event,
                ):
                    reconnect_attempts = 0
                    if event.scope != scope:
                        raise SnapshotVerificationError("change event scope mismatch")
                    if event.sequence <= last_sequence:
                        continue
                    known_hash = self._known_hashes.get(_scope_key(scope), "")
                    gap = event.sequence != last_sequence + 1
                    hash_mismatch = bool(
                        known_hash
                        and event.previous_content_hash
                        and event.previous_content_hash != known_hash
                    )
                    if gap or hash_mismatch:
                        snapshot = self.load_authoritative_snapshot(scope)
                        last_sequence = snapshot.manifest.event_sequence
                        yield ChangeEvent(
                            sequence=last_sequence,
                            scope=scope,
                            revision=snapshot.manifest.revision,
                            content_hash=snapshot.manifest.content_hash,
                            event_type="snapshot_reloaded",
                            payload=snapshot.payload,
                            previous_content_hash=known_hash,
                        )
                        continue
                    last_sequence = event.sequence
                    self._known_hashes[_scope_key(scope)] = event.content_hash
                    yield event
                if stop_event is not None and stop_event.is_set():
                    return
            except CloudRuntimeAuthError:
                raise
            except CloudRuntimeError:
                reconnect_attempts += 1
                if (
                    self._max_reconnect_attempts is not None
                    and reconnect_attempts > self._max_reconnect_attempts
                ):
                    raise
            if stop_event is not None:
                if stop_event.wait(self._reconnect_delay_seconds):
                    return
            elif self._reconnect_delay_seconds:
                time.sleep(self._reconnect_delay_seconds)


class HttpxCloudRuntimeAdapter:
    """Persistent HTTP/SSE adapter for the production Business API."""

    def __init__(
        self,
        *,
        base_url: str,
        token_provider: Callable[[], str],
        session_id_provider: Callable[[], str],
        session_registrar: Callable[[], SessionReady],
        session_ready_provider: Callable[[], SessionReady] | None = None,
        client=None,
        verify: bool | Any = True,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._base_url = str(base_url or "").rstrip("/")
        self._token_provider = token_provider
        self._session_id_provider = session_id_provider
        self._session_registrar = session_registrar
        self._session_ready_provider = session_ready_provider or session_registrar
        if client is None:
            import httpx

            client = httpx.Client(
                verify=verify,
                timeout=timeout_seconds,
                headers={"Accept-Encoding": "gzip"},
            )
        self._client = client

    def close(self) -> None:
        close = getattr(self._client, "close", None)
        if callable(close):
            close()

    def ensure_session_ready(self) -> SessionReady:
        ready = self._session_ready_provider()
        if not ready.active:
            raise CloudRuntimeAuthError(
                "active cloud session was not established",
                code="session_not_active",
            )
        return ready

    def fetch_snapshot_manifest(self, scope: CloudScope) -> SnapshotManifest:
        payload = self._request(
            "GET",
            "/runtime/snapshots/manifest",
            params=_scope_params(scope),
        )
        response_scope = str(payload.get("scope_key") or "")
        if response_scope and response_scope != scope.project_id:
            raise SnapshotVerificationError("snapshot manifest scope_key mismatch")
        projections = list(payload.get("projections") or [])
        if projections:
            selected = next(
                (
                    item
                    for item in projections
                    if isinstance(item, dict)
                    and str(item.get("view_key") or "") == scope.view_key
                ),
                None,
            )
            if selected is None:
                raise SnapshotVerificationError(
                    "snapshot manifest omitted the requested projection"
                )
        else:
            selected = payload
        return _manifest_from_payload(scope, selected)

    def fetch_snapshot(self, manifest: SnapshotManifest) -> SnapshotEnvelope:
        payload = self._request(
            "GET",
            "/runtime/snapshots",
            params=_scope_params(manifest.scope),
        )
        server_manifest = _manifest_from_payload(
            manifest.scope,
            dict(payload.get("manifest") or payload),
        )
        if "payload" not in payload:
            raise SnapshotVerificationError("snapshot response omitted payload")
        return SnapshotEnvelope(manifest=server_manifest, payload=payload.get("payload"))

    def submit_mutation(self, command: MutationCommand) -> MutationResult:
        payload = self._request(
            "POST",
            "/mutations",
            json_body={
                "operation": command.operation,
                "entity_type": command.entity_type,
                "entity_id": command.entity_id,
                "field_key": command.field_key,
                "expected_revision": command.expected_revision,
                "payload": command.payload,
                "idempotency_key": command.idempotency_key,
                "client_mutation_id": command.client_mutation_id,
            },
            idempotency_key=command.idempotency_key,
        )
        return MutationResult(
            revision=str(payload.get("revision") or payload.get("current_revision") or ""),
            content_hash=str(payload.get("content_hash") or ""),
            event_sequence=int(payload.get("event_sequence") or 0),
            payload=dict(payload.get("payload") or payload.get("authoritative") or {}),
        )

    def start_job(self, command: JobCommand) -> JobStatus:
        payload = self._request(
            "POST",
            "/jobs",
            json_body={
                "job_type": command.job_type,
                "scope": asdict(command.scope),
                "payload": command.payload,
                "idempotency_key": command.idempotency_key,
                "client_job_id": command.client_job_id,
            },
            idempotency_key=command.idempotency_key,
        )
        return _job_from_payload(payload)

    def observe_job(self, job_id: str) -> JobStatus:
        from urllib.parse import quote

        return _job_from_payload(self._request("GET", f"/jobs/{quote(job_id, safe='')}"))

    def stream_scope_changes(
        self,
        scope: CloudScope,
        *,
        last_event_id: int,
        stop_event: threading.Event | None = None,
    ) -> Iterable[ChangeEvent]:
        headers = self._headers()
        headers["Accept"] = "text/event-stream"
        headers["Cache-Control"] = "no-cache"
        if last_event_id:
            headers["Last-Event-ID"] = str(last_event_id)
        stream = getattr(self._client, "stream", None)
        if not callable(stream):
            raise CloudRuntimeError("HTTP client does not support SSE streaming")
        with stream(
            "GET",
            self._base_url + "/events",
            headers=headers,
            params=_scope_params(scope),
        ) as response:
            if int(response.status_code) >= 400:
                payload = _response_payload(response)
                raise self._error_from_response(int(response.status_code), payload)
            yield from _iter_sse_events(response.iter_lines(), scope, stop_event=stop_event)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str = "",
        _session_retry: bool = True,
    ) -> dict[str, Any]:
        headers = self._headers()
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        try:
            response = self._client.request(
                method,
                self._base_url + path,
                headers=headers,
                params=dict(params or {}),
                json=json_body,
            )
        except Exception as exc:
            raise CloudRuntimeError(f"cloud runtime unavailable: {exc}") from exc
        payload = _response_payload(response)
        status = int(response.status_code)
        if status < 400:
            return payload
        code = str(payload.get("code") or "http_error")
        if status == 401 and code == "session_unknown" and _session_retry:
            ready = self._session_registrar()
            if not ready.active:
                raise CloudRuntimeAuthError(
                    "active cloud session was not re-established",
                    code="session_not_active",
                    diagnostics_id=str(payload.get("diagnostics_id") or ""),
                )
            return self._request(
                method,
                path,
                params=params,
                json_body=json_body,
                idempotency_key=idempotency_key,
                _session_retry=False,
            )
        raise self._error_from_response(status, payload)

    def _headers(self) -> dict[str, str]:
        token = str(self._token_provider() or "").strip()
        session_id = str(self._session_id_provider() or "").strip()
        if not token or not session_id:
            raise CloudRuntimeAuthError(
                "active cloud credentials are unavailable",
                code="session_not_ready",
            )
        return {
            "Authorization": f"Bearer {token}",
            "X-CostFlow-Actor-Session-Id": session_id,
            "X-CostFlow-Operation-Id": uuid.uuid4().hex,
            "X-CostFlow-Diagnostics-Id": uuid.uuid4().hex,
        }

    @staticmethod
    def _error_from_response(status: int, payload: dict[str, Any]) -> CloudRuntimeError:
        message = str(payload.get("message") or payload.get("detail") or f"HTTP {status}")
        code = str(payload.get("code") or "http_error")
        diagnostics_id = str(payload.get("diagnostics_id") or "")
        if status == 401:
            return CloudRuntimeAuthError(
                message,
                code=code,
                diagnostics_id=diagnostics_id,
            )
        if status == 409 and code in {"revision_conflict", "stale_revision", "conflict"}:
            current = payload.get("current") or payload.get("authoritative") or {}
            current = current if isinstance(current, dict) else {}
            return CloudRuntimeConflictError(
                message,
                current_value=payload.get(
                    "current_value",
                    current.get("value", current.get("payload")),
                ),
                current_revision=str(
                    payload.get("current_revision") or current.get("revision") or ""
                ),
                modified_by=str(
                    payload.get("modified_by") or current.get("modified_by") or ""
                ),
                modified_at=str(
                    payload.get("modified_at") or current.get("modified_at") or ""
                ),
                diagnostics_id=diagnostics_id,
            )
        suffix = f" [diagnostics_id={diagnostics_id}]" if diagnostics_id else ""
        return CloudRuntimeError(message + suffix)


class MemoryCloudRuntime:
    """In-memory implementation for UI tests; it shares the production contract."""

    def __init__(self, snapshots: Iterable[SnapshotEnvelope] = ()) -> None:
        self._snapshots = {_scope_key(item.manifest.scope): item for item in snapshots}
        self._jobs: dict[str, JobStatus] = {}
        self._events: list[ChangeEvent] = []
        self._session = SessionReady(user_id="memory-user", session_id="memory-session", active=True)

    def ensure_session_ready(self) -> SessionReady:
        return self._session

    def load_authoritative_snapshot(self, scope: CloudScope) -> SnapshotEnvelope:
        try:
            return self._snapshots[_scope_key(scope)]
        except KeyError as exc:
            raise CloudRuntimeError("memory snapshot is unavailable") from exc

    def submit_mutation(self, command: MutationCommand) -> MutationResult:
        _validate_mutation(command)
        sequence = len(self._events) + 1
        revision = f"memory-r{sequence}"
        content_hash = canonical_content_hash(command.payload)
        return MutationResult(
            revision=revision,
            content_hash=content_hash,
            event_sequence=sequence,
            payload=dict(command.payload),
        )

    def start_job(self, command: JobCommand) -> JobStatus:
        job_id = command.client_job_id or f"memory-job-{len(self._jobs) + 1}"
        status = JobStatus(job_id=job_id, status="queued")
        self._jobs[job_id] = status
        return status

    def observe_job(self, job_id: str) -> JobStatus:
        try:
            return self._jobs[job_id]
        except KeyError as exc:
            raise CloudRuntimeError("memory job is unavailable") from exc

    def subscribe_scope_changes(
        self,
        scope: CloudScope,
        *,
        last_event_id: int = 0,
        stop_event: threading.Event | None = None,
    ) -> Iterator[ChangeEvent]:
        del stop_event
        for event in self._events:
            if event.scope == scope and event.sequence > last_event_id:
                yield event

    def append_event(self, event: ChangeEvent) -> None:
        self._events.append(event)


def build_cloud_runtime(
    db,
    cloud,
    *,
    cache: VerifiedSnapshotStore | None = None,
    base_url: str | None = None,
    verify: bool | Any | None = None,
) -> HttpCloudRuntime:
    """Build production runtime; endpoint/CA overrides are explicit test/dev inputs."""
    del db  # retained in the factory signature for existing desktop composition
    from .business_api_client import DEFAULT_BUSINESS_API_URL
    from .cloud import _httpx_verify_value

    def current_ready() -> SessionReady:
        if cloud is None or not bool(getattr(cloud, "is_session_ready", False)):
            raise CloudRuntimeAuthError(
                "active cloud session is not ready",
                code="session_not_ready",
            )
        return SessionReady(
            user_id=str(cloud.current_user_id() or ""),
            session_id=str(cloud.session_id() or ""),
            active=True,
        )

    def reregister() -> SessionReady:
        if cloud is None:
            raise CloudRuntimeAuthError("cloud client is unavailable", code="session_not_ready")
        result = cloud.ensure_active_session(force=True)
        return SessionReady(
            user_id=str(cloud.current_user_id() or ""),
            session_id=str(result.get("session_id") or cloud.session_id() or ""),
            active=result.get("active") is True,
        )

    adapter = HttpxCloudRuntimeAdapter(
        base_url=base_url or DEFAULT_BUSINESS_API_URL,
        token_provider=lambda: str(cloud._access_token() if cloud is not None else ""),
        session_id_provider=lambda: str(cloud.session_id() if cloud is not None else ""),
        session_registrar=reregister,
        session_ready_provider=current_ready,
        verify=_httpx_verify_value() if verify is None else verify,
    )
    return HttpCloudRuntime(adapter, cache=cache)


def canonical_content_hash(payload: Any) -> str:
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _scope_key(scope: CloudScope) -> str:
    return hashlib.sha256(scope.canonical().encode("utf-8")).hexdigest()


def _cache_key(manifest: SnapshotManifest) -> str:
    return hashlib.sha256(
        f"{_scope_key(manifest.scope)}\n{manifest.revision}\n{manifest.content_hash}".encode()
    ).hexdigest()


def _validate_manifest(manifest: SnapshotManifest) -> None:
    if not all(
        (
            manifest.scope.account_id,
            manifest.scope.org_id,
            manifest.scope.project_id,
            manifest.scope.view_key,
            manifest.revision,
            manifest.content_hash,
        )
    ):
        raise SnapshotVerificationError("snapshot manifest is incomplete")
    if manifest.event_sequence < 0:
        raise SnapshotVerificationError("snapshot event sequence is invalid")


def _verify_snapshot(envelope: SnapshotEnvelope, *, expected: SnapshotManifest) -> None:
    _validate_manifest(envelope.manifest)
    if envelope.manifest != expected:
        raise SnapshotVerificationError("downloaded snapshot manifest mismatch")
    actual_hash = canonical_content_hash(envelope.payload)
    if actual_hash != expected.content_hash:
        raise SnapshotVerificationError("downloaded snapshot content hash mismatch")


def _validate_mutation(command: MutationCommand) -> None:
    if not command.operation or not command.entity_type or not command.entity_id:
        raise ValueError("mutation operation, entity type and entity id are required")
    if not command.expected_revision:
        raise ValueError("mutation expected revision is required")
    if not command.idempotency_key or not command.client_mutation_id:
        raise ValueError("mutation idempotency key and client mutation id are required")


def _scope_params(scope: CloudScope) -> dict[str, str]:
    return {
        "scope_key": scope.project_id,
        "view_key": scope.view_key,
    }


def _manifest_from_payload(scope: CloudScope, payload: Mapping[str, Any]) -> SnapshotManifest:
    return SnapshotManifest(
        scope=scope,
        revision=str(payload.get("revision") or ""),
        content_hash=str(payload.get("content_hash") or ""),
        event_sequence=int(payload.get("event_sequence") or 0),
    )


def _job_from_payload(payload: Mapping[str, Any]) -> JobStatus:
    return JobStatus(
        job_id=str(payload.get("job_id") or ""),
        status=str(payload.get("status") or ""),
        progress=float(payload.get("progress") or 0.0),
        output_revision=str(payload.get("output_revision") or ""),
        diagnostics_id=str(payload.get("diagnostics_id") or ""),
    )


def _response_payload(response) -> dict[str, Any]:
    try:
        payload = response.json()
    except Exception:
        try:
            payload = json.loads(str(getattr(response, "text", "") or "{}"))
        except Exception:
            payload = {"message": str(getattr(response, "text", "") or "")}
    result = dict(payload) if isinstance(payload, dict) else {"payload": payload}
    headers = getattr(response, "headers", {}) or {}
    diagnostics_id = str(
        headers.get("X-CostFlow-Diagnostics-Id")
        or headers.get("x-costflow-diagnostics-id")
        or ""
    )
    if diagnostics_id and not result.get("diagnostics_id"):
        result["diagnostics_id"] = diagnostics_id
    return result


def _iter_sse_events(
    lines: Iterable[str | bytes],
    scope: CloudScope,
    *,
    stop_event: threading.Event | None,
) -> Iterator[ChangeEvent]:
    event_id = ""
    event_name = "message"
    data_lines: list[str] = []
    for raw in lines:
        if stop_event is not None and stop_event.is_set():
            return
        line = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        if not line:
            if data_lines:
                payload = json.loads("\n".join(data_lines))
                sequence = int(payload.get("sequence") or event_id or 0)
                yield ChangeEvent(
                    sequence=sequence,
                    scope=scope,
                    revision=str(payload.get("revision") or ""),
                    content_hash=str(payload.get("content_hash") or ""),
                    event_type=str(payload.get("event_type") or event_name),
                    payload=payload.get("payload") if "payload" in payload else {},
                    previous_content_hash=str(payload.get("previous_content_hash") or ""),
                )
            event_id = ""
            event_name = "message"
            data_lines = []
            continue
        if line.startswith(":"):
            continue
        field_name, _, value = line.partition(":")
        value = value.lstrip()
        if field_name == "id":
            event_id = value
        elif field_name == "event":
            event_name = value
        elif field_name == "data":
            data_lines.append(value)
