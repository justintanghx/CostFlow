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
import math
import sqlite3
import threading
import time
import uuid
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from costflow.paths import state_dir

from .business_api_read_cache import DpapiPayloadProtector, PayloadProtector

CLOUD_UI_SNAPSHOT_SCHEMA = "cloud_ui_snapshot.v1"
CLOUD_UI_VIEW_KEYS = frozenset(
    {
        "cost_summary",
        "project_info",
        "cost_code",
        "flow",
        "supplier",
        "metrics",
        "fee_category",
        "cost_code_dict",
        "project_budget",
        "contract_ledger",
        "worker_roster",
        "payment",
        "cost_report",
        "off_process_cost",
    }
)
CLOUD_INTERNAL_SNAPSHOT_KEYS = frozenset({"ai_cost_analysis"})
CLOUD_AUTHORITY_SNAPSHOT_KEYS = CLOUD_UI_VIEW_KEYS | CLOUD_INTERNAL_SNAPSHOT_KEYS
COMPOSITE_WIDGET_VIEW_KEYS = frozenset({"payment", "project_budget", "metrics", "cost_report"})
CLOUD_JOB_STATUSES = frozenset(
    {"queued", "leased", "running", "failed", "succeeded", "dead", "cancelled"}
)
_SSE_HEARTBEAT_SAFE_READ_TIMEOUT_SECONDS = 20.0
_SNAPSHOT_CACHE_ZLIB_PREFIX = b"costflow.snapshot.zlib.v1\0"
_FLOW_PAGE_LIMIT = 200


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
    project_ids: tuple[str, ...] = ()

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
    progress_stage: str = "queued"
    progress_updated_at: str = ""
    cancel_requested_at: str = ""


@dataclass(frozen=True)
class ChangeEvent:
    sequence: int
    scope: CloudScope
    revision: str
    content_hash: str
    event_type: str
    payload: Any = field(default_factory=dict)
    previous_content_hash: str = ""
    event_id: str = ""
    scope_key: str = ""
    audit_id: str = ""
    operation_id: str = ""
    diagnostics_id: str = ""
    client_mutation_id: str = ""
    operation: str = ""
    entity_type: str = ""
    entity_id: str = ""
    field_key: str = ""
    revision_scope: str = ""
    actor_id: str = ""
    actor_display_name: str = ""
    is_deleted: bool = False
    created_at: str = ""


class CloudRuntime(Protocol):
    """The only shared-business cloud boundary exposed to desktop UI code."""

    def ensure_session_ready(self) -> SessionReady: ...

    def load_authoritative_snapshot(self, scope: CloudScope) -> SnapshotEnvelope: ...

    def submit_mutation(self, command: MutationCommand) -> MutationResult: ...

    def start_job(self, command: JobCommand) -> JobStatus: ...

    def observe_job(self, job_id: str) -> JobStatus: ...

    def cancel_job(self, job_id: str) -> JobStatus: ...

    def subscribe_scope_changes(
        self,
        scope: CloudScope,
        *,
        last_event_id: int = 0,
        stop_event: threading.Event | None = None,
        admission_event: threading.Event | None = None,
    ) -> Iterator[ChangeEvent]: ...


class CloudRuntimeAdapter(Protocol):
    def ensure_session_ready(self) -> SessionReady: ...

    def fetch_snapshot_manifest(self, scope: CloudScope) -> SnapshotManifest: ...

    def fetch_snapshot(self, manifest: SnapshotManifest) -> SnapshotEnvelope: ...

    def submit_mutation(self, command: MutationCommand) -> MutationResult: ...

    def start_job(self, command: JobCommand) -> JobStatus: ...

    def observe_job(self, job_id: str) -> JobStatus: ...

    def cancel_job(self, job_id: str) -> JobStatus: ...

    def stream_scope_changes(
        self,
        scope: CloudScope,
        *,
        last_event_id: int,
        stop_event: threading.Event | None = None,
        admission_event: threading.Event | None = None,
    ) -> Iterable[ChangeEvent]: ...


class VerifiedSnapshotStore:
    """Encrypted current-snapshot store with an atomic per-scope switch.

    Scope and cache identities are SHA-256 digests.  Canonical JSON payloads are
    protected by the same DPAPI boundary used by the existing API read cache.
    A row can only be read by presenting the online manifest that names its
    exact revision and content hash.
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
                payload = self._decode_payload(bytes(row["payload"]))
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

    def load_current(self, scope: CloudScope) -> SnapshotEnvelope | None:
        """Return the self-verified active snapshot before consulting online metadata."""
        scope_key = _scope_key(scope)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT cache_key, payload, revision, content_hash, event_sequence "
                "FROM verified_snapshots WHERE scope_key=?",
                (scope_key,),
            ).fetchone()
            if row is None:
                return None
            manifest = SnapshotManifest(
                scope=scope,
                revision=str(row["revision"]),
                content_hash=str(row["content_hash"]),
                event_sequence=int(row["event_sequence"]),
            )
            try:
                payload = self._decode_payload(bytes(row["payload"]))
                envelope = SnapshotEnvelope(manifest=manifest, payload=payload)
                _verify_snapshot(envelope, expected=manifest)
                return envelope
            except Exception:
                conn.execute(
                    "DELETE FROM verified_snapshots WHERE cache_key=?",
                    (str(row["cache_key"]),),
                )
                return None

    def activate(self, envelope: SnapshotEnvelope) -> SnapshotEnvelope:
        _verify_snapshot(envelope, expected=envelope.manifest)
        return self._activate_verified_envelope(envelope)

    def _activate_verified_envelope(self, envelope: SnapshotEnvelope) -> SnapshotEnvelope:
        """Persist an envelope already verified and validated by ``HttpCloudRuntime``."""
        manifest = envelope.manifest
        cache_key = _cache_key(manifest)
        scope_key = _scope_key(manifest.scope)
        canonical = _canonical_json(envelope.payload).encode("utf-8")
        encoded = _SNAPSHOT_CACHE_ZLIB_PREFIX + zlib.compress(canonical, level=1)
        protected = self._protector.protect(encoded)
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

    def _decode_payload(self, protected: bytes) -> Any:
        encoded = self._protector.unprotect(protected)
        if encoded.startswith(_SNAPSHOT_CACHE_ZLIB_PREFIX):
            encoded = zlib.decompress(encoded[len(_SNAPSHOT_CACHE_ZLIB_PREFIX) :])
        return json.loads(encoded.decode("utf-8"))

    def clear_scope(self, scope: CloudScope) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "DELETE FROM verified_snapshots WHERE scope_key=?",
                (_scope_key(scope),),
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()


class HttpCloudRuntime:
    """Cloud authority coordinator over one production or test adapter."""

    def __init__(
        self,
        adapter: CloudRuntimeAdapter,
        *,
        cache: VerifiedSnapshotStore | None = None,
        authorized_project_ids: Iterable[str] | None = None,
        reconnect_delay_seconds: float = 0.25,
        max_reconnect_attempts: int | None = None,
    ) -> None:
        self._adapter = adapter
        self._cache = cache or VerifiedSnapshotStore()
        self._authorized_project_ids = (
            None
            if authorized_project_ids is None
            else tuple(
                dict.fromkeys(
                    str(project_id or "").strip()
                    for project_id in authorized_project_ids
                    if str(project_id or "").strip()
                )
            )
        )
        self._reconnect_delay_seconds = max(0.0, float(reconnect_delay_seconds))
        self._max_reconnect_attempts = (
            None if max_reconnect_attempts is None else max(0, int(max_reconnect_attempts))
        )
        self._known_hashes: dict[str, str] = {}
        self._authority_lock = threading.RLock()
        self._authority_epoch = 0
        self._scope_validation_versions: dict[str, int] = {}
        self._memory_snapshots: dict[str, SnapshotEnvelope] = {}
        self._memory_snapshot_pages: dict[
            tuple[str, str, str, str, int], SnapshotEnvelope
        ] = {}

    def _mark_scope_invalidated(self, scope: CloudScope) -> int:
        """Invalidate every dependent view before the next publication."""

        del scope
        with self._authority_lock:
            self._authority_epoch += 1
            return self._authority_epoch

    def _mark_all_scopes_invalidated(self) -> int:
        with self._authority_lock:
            self._authority_epoch += 1
            return self._authority_epoch

    def _scope_versions(self, scope: CloudScope) -> tuple[int, int]:
        key = _scope_key(scope)
        with self._authority_lock:
            return (
                self._authority_epoch,
                self._scope_validation_versions.get(key, 0),
            )

    def _mark_scope_validated(self, scope: CloudScope, invalidation_version: int) -> None:
        key = _scope_key(scope)
        with self._authority_lock:
            if self._authority_epoch == int(invalidation_version):
                self._scope_validation_versions[key] = int(invalidation_version)

    def _require_authority_epoch(self, expected: int) -> None:
        with self._authority_lock:
            if self._authority_epoch != int(expected):
                raise SnapshotVerificationError(
                    "cloud authority changed while the snapshot was loading"
                )

    def set_session_boundary_callback(
        self,
        callback: Callable[[SessionReady], None] | None,
    ) -> None:
        setter = getattr(self._adapter, "set_session_boundary_callback", None)
        if callable(setter):
            def publish_boundary(ready: SessionReady) -> None:
                self._mark_all_scopes_invalidated()
                if callable(callback):
                    callback(ready)

            setter(publish_boundary)

    def ensure_session_ready(self) -> SessionReady:
        ready = self._adapter.ensure_session_ready()
        if not ready.active:
            raise CloudRuntimeAuthError(
                "active cloud session was not established",
                code="session_not_active",
            )
        return ready

    def load_authoritative_snapshot(self, scope: CloudScope) -> SnapshotEnvelope:
        ready = self.ensure_session_ready()
        _validate_requested_scope(
            scope,
            ready_user_id=ready.user_id,
            authorized_project_ids=self._authorized_project_ids,
        )
        invalidation_version, validation_version = self._scope_versions(scope)
        if invalidation_version == validation_version:
            scope_key = _scope_key(scope)
            cached = self._memory_snapshots.get(scope_key)
            if cached is not None:
                self._known_hashes[scope_key] = cached.manifest.content_hash
                return cached
            cached = self._cache.load_current(scope)
            if cached is not None:
                try:
                    _validate_authoritative_snapshot_payload(
                        cached,
                        expected_scope=scope,
                        authorized_project_ids=self._authorized_project_ids,
                    )
                except SnapshotVerificationError:
                    self._cache.clear_scope(scope)
                    self._memory_snapshots.pop(scope_key, None)
                    raise
                self._memory_snapshots[scope_key] = cached
                self._known_hashes[scope_key] = cached.manifest.content_hash
                return cached
        fetch_complete = getattr(self._adapter, "fetch_authoritative_snapshot", None)
        if callable(fetch_complete):
            downloaded = fetch_complete(scope)
            manifest = downloaded.manifest
            _validate_manifest(manifest)
            if manifest.scope != scope:
                raise SnapshotVerificationError("snapshot manifest scope mismatch")
            _verify_snapshot(downloaded, expected=manifest)
            _validate_authoritative_snapshot_payload(
                downloaded,
                expected_scope=scope,
                authorized_project_ids=self._authorized_project_ids,
            )
            self._require_authority_epoch(invalidation_version)
            activated = self._cache._activate_verified_envelope(downloaded)
            self._memory_snapshots[_scope_key(scope)] = activated
            self._known_hashes[_scope_key(scope)] = manifest.content_hash
            self._mark_scope_validated(scope, invalidation_version)
            return activated
        manifest = self._adapter.fetch_snapshot_manifest(scope)
        _validate_manifest(manifest)
        if manifest.scope != scope:
            raise SnapshotVerificationError("snapshot manifest scope mismatch")
        cached = self._cache.load(manifest)
        if cached is not None:
            try:
                _validate_authoritative_snapshot_payload(
                    cached,
                    expected_scope=scope,
                    authorized_project_ids=self._authorized_project_ids,
                )
            except SnapshotVerificationError:
                self._cache.clear_scope(scope)
                raise
            self._require_authority_epoch(invalidation_version)
            self._memory_snapshots[_scope_key(scope)] = cached
            self._known_hashes[_scope_key(scope)] = manifest.content_hash
            self._mark_scope_validated(scope, invalidation_version)
            return cached
        downloaded = self._adapter.fetch_snapshot(manifest)
        _verify_snapshot(downloaded, expected=manifest)
        _validate_authoritative_snapshot_payload(
            downloaded,
            expected_scope=scope,
            authorized_project_ids=self._authorized_project_ids,
        )
        self._require_authority_epoch(invalidation_version)
        activated = self._cache._activate_verified_envelope(downloaded)
        self._memory_snapshots[_scope_key(scope)] = activated
        self._known_hashes[_scope_key(scope)] = manifest.content_hash
        self._mark_scope_validated(scope, invalidation_version)
        return activated

    def load_authoritative_page(
        self,
        scope: CloudScope,
        *,
        cursor: str,
        expected_revision: str,
        expected_logical_hash: str,
        expected_event_sequence: int,
    ) -> SnapshotEnvelope:
        """Load one verified continuation page from the same logical revision."""
        ready = self.ensure_session_ready()
        _validate_requested_scope(
            scope,
            ready_user_id=ready.user_id,
            authorized_project_ids=self._authorized_project_ids,
        )
        clean_cursor = str(cursor or "").strip()
        clean_revision = str(expected_revision or "").strip()
        clean_logical_hash = str(expected_logical_hash or "").strip()
        clean_event_sequence = int(expected_event_sequence)
        if (
            not clean_cursor
            or not clean_revision
            or not clean_logical_hash
            or clean_event_sequence < 0
        ):
            raise SnapshotVerificationError("flow continuation identity is incomplete")
        invalidation_version, _validation_version = self._scope_versions(scope)
        cache_key = (
            _scope_key(scope),
            clean_cursor,
            clean_revision,
            clean_logical_hash,
            clean_event_sequence,
        )
        cached = self._memory_snapshot_pages.get(cache_key)
        if cached is not None:
            self._require_authority_epoch(invalidation_version)
            return cached
        fetch_page = getattr(self._adapter, "fetch_authoritative_page", None)
        if not callable(fetch_page):
            raise CloudRuntimeError("cloud runtime does not support snapshot continuation pages")
        downloaded = fetch_page(scope, cursor=clean_cursor)
        manifest = downloaded.manifest
        _validate_manifest(manifest)
        if manifest.scope != scope:
            raise SnapshotVerificationError("snapshot page scope mismatch")
        if manifest.revision != clean_revision:
            raise SnapshotVerificationError("snapshot page revision changed during pagination")
        if manifest.event_sequence != clean_event_sequence:
            raise SnapshotVerificationError(
                "snapshot page event sequence changed during pagination"
            )
        _verify_snapshot(downloaded, expected=manifest)
        _validate_authoritative_snapshot_payload(
            downloaded,
            expected_scope=scope,
            authorized_project_ids=self._authorized_project_ids,
        )
        paging = downloaded.payload.get("paging")
        page_logical_hash = (
            str(paging.get("base_logical_hash") or "")
            if clean_cursor.startswith("fq1.") and isinstance(paging, dict)
            else str(paging.get("logical_hash") or "")
            if isinstance(paging, dict)
            else ""
        )
        if (
            not isinstance(paging, dict)
            or str(paging.get("cursor") or "") != clean_cursor
            or page_logical_hash != clean_logical_hash
        ):
            raise SnapshotVerificationError("snapshot page logical identity mismatch")
        self._require_authority_epoch(invalidation_version)
        self._memory_snapshot_pages[cache_key] = downloaded
        return downloaded

    def submit_mutation(self, command: MutationCommand) -> MutationResult:
        self.ensure_session_ready()
        _validate_mutation(command)
        result = self._adapter.submit_mutation(command)
        _validate_mutation_result(result)
        self._mark_all_scopes_invalidated()
        return result

    def start_job(self, command: JobCommand) -> JobStatus:
        ready = self.ensure_session_ready()
        _validate_requested_scope(
            command.scope,
            ready_user_id=ready.user_id,
            authorized_project_ids=self._authorized_project_ids,
        )
        if not command.job_type or not command.idempotency_key or not command.client_job_id:
            raise ValueError("job type, idempotency key and client job id are required")
        status = self._adapter.start_job(command)
        _validate_job_status(status)
        return status

    def observe_job(self, job_id: str) -> JobStatus:
        self.ensure_session_ready()
        clean_job_id = str(job_id or "").strip()
        if not clean_job_id:
            raise ValueError("job_id is required")
        status = self._adapter.observe_job(clean_job_id)
        _validate_job_status(status, expected_job_id=clean_job_id)
        if status.status in {"succeeded", "failed", "cancelled"}:
            self._mark_all_scopes_invalidated()
        return status

    def cancel_job(self, job_id: str) -> JobStatus:
        self.ensure_session_ready()
        clean_job_id = str(job_id or "").strip()
        if not clean_job_id:
            raise ValueError("job_id is required")
        status = self._adapter.cancel_job(clean_job_id)
        _validate_job_status(status, expected_job_id=clean_job_id)
        self._mark_all_scopes_invalidated()
        return status

    def subscribe_scope_changes(
        self,
        scope: CloudScope,
        *,
        last_event_id: int = 0,
        stop_event: threading.Event | None = None,
        admission_event: threading.Event | None = None,
    ) -> Iterator[ChangeEvent]:
        ready = self.ensure_session_ready()
        _validate_requested_scope(
            scope,
            ready_user_id=ready.user_id,
            authorized_project_ids=self._authorized_project_ids,
        )
        last_sequence = max(0, int(last_event_id or 0))
        reconnect_attempts = 0
        revalidate_after_reconnect = False
        disconnection_announced = False
        while stop_event is None or not stop_event.is_set():
            try:
                if revalidate_after_reconnect:
                    known_hash = self._known_hashes.get(_scope_key(scope), "")
                    snapshot = self.load_authoritative_snapshot(scope)
                    last_sequence = snapshot.manifest.event_sequence
                    reconnect_attempts = 0
                    revalidate_after_reconnect = False
                    disconnection_announced = False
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
                if admission_event is not None:
                    admission_event.clear()
                stream_kwargs = {
                    "last_event_id": last_sequence,
                    "stop_event": stop_event,
                }
                if admission_event is not None:
                    stream_kwargs["admission_event"] = admission_event
                for event in self._adapter.stream_scope_changes(scope, **stream_kwargs):
                    reconnect_attempts = 0
                    _validate_change_event(event)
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
                        self._mark_scope_invalidated(scope)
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
                    self._mark_scope_invalidated(scope)
                    self._known_hashes[_scope_key(scope)] = event.content_hash
                    yield event
                if stop_event is not None and stop_event.is_set():
                    return
                raise CloudRuntimeError("SSE stream closed before cancellation")
            except SnapshotVerificationError:
                if admission_event is not None:
                    admission_event.clear()
                known_hash = self._known_hashes.get(_scope_key(scope), "")
                self._mark_scope_invalidated(scope)
                snapshot = self.load_authoritative_snapshot(scope)
                last_sequence = snapshot.manifest.event_sequence
                reconnect_attempts = 0
                yield ChangeEvent(
                    sequence=last_sequence,
                    scope=scope,
                    revision=snapshot.manifest.revision,
                    content_hash=snapshot.manifest.content_hash,
                    event_type="snapshot_reloaded",
                    payload=snapshot.payload,
                    previous_content_hash=known_hash,
                )
            except CloudRuntimeAuthError:
                if admission_event is not None:
                    admission_event.clear()
                raise
            except CloudRuntimeError:
                if admission_event is not None:
                    admission_event.clear()
                reconnect_attempts += 1
                revalidate_after_reconnect = True
                if not disconnection_announced:
                    known_hash = self._known_hashes.get(_scope_key(scope), "")
                    disconnection_announced = True
                    self._mark_scope_invalidated(scope)
                    yield ChangeEvent(
                        sequence=last_sequence,
                        scope=scope,
                        revision="",
                        content_hash="",
                        event_type="stream_disconnected",
                        payload={"reconnect_attempt": reconnect_attempts},
                        previous_content_hash=known_hash,
                    )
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
        session_boundary_callback: Callable[[SessionReady], None] | None = None,
        client=None,
        verify: bool | Any = True,
        timeout_seconds: float = 30.0,
        sse_read_timeout_seconds: float = _SSE_HEARTBEAT_SAFE_READ_TIMEOUT_SECONDS,
    ) -> None:
        self._base_url = str(base_url or "").rstrip("/")
        self._token_provider = token_provider
        self._session_id_provider = session_id_provider
        self._session_registrar = session_registrar
        self._session_ready_provider = session_ready_provider or session_registrar
        self._session_boundary_callback = session_boundary_callback
        # The Business API sends an idle-stream heartbeat every 15 seconds.
        # Never let a configured read timeout expire before that heartbeat.
        self._sse_read_timeout_seconds = max(
            _SSE_HEARTBEAT_SAFE_READ_TIMEOUT_SECONDS,
            float(sse_read_timeout_seconds),
        )
        self._sse_session_retry_pending = False
        if client is None:
            import httpx

            client = httpx.Client(
                verify=verify,
                timeout=timeout_seconds,
                headers={"Accept-Encoding": "gzip"},
            )
        self._client = client

    def set_session_boundary_callback(
        self,
        callback: Callable[[SessionReady], None] | None,
    ) -> None:
        self._session_boundary_callback = callback

    def _notify_session_boundary(self, ready: SessionReady) -> None:
        callback = self._session_boundary_callback
        if callable(callback):
            callback(ready)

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
            params=_snapshot_scope_params(scope),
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
                    if isinstance(item, dict) and str(item.get("view_key") or "") == scope.view_key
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
            params=_snapshot_scope_params(manifest.scope),
        )
        _validate_snapshot_response_scope(payload, manifest.scope)
        server_manifest = _manifest_from_payload(
            manifest.scope,
            dict(payload.get("manifest") or payload),
        )
        if "payload" not in payload:
            raise SnapshotVerificationError("snapshot response omitted payload")
        return SnapshotEnvelope(manifest=server_manifest, payload=payload.get("payload"))

    def fetch_authoritative_snapshot(self, scope: CloudScope) -> SnapshotEnvelope:
        """Fetch one response whose embedded manifest binds its complete payload."""
        payload = self._request(
            "GET",
            "/runtime/snapshots",
            params=_snapshot_scope_params(scope),
        )
        _validate_snapshot_response_scope(payload, scope)
        server_manifest = _manifest_from_payload(
            scope,
            dict(payload.get("manifest") or payload),
        )
        if "payload" not in payload:
            raise SnapshotVerificationError("snapshot response omitted payload")
        return SnapshotEnvelope(manifest=server_manifest, payload=payload.get("payload"))

    def fetch_authoritative_page(self, scope: CloudScope, *, cursor: str) -> SnapshotEnvelope:
        """Fetch one revision-bound continuation page for a large flow view."""
        payload = self._request(
            "GET",
            "/runtime/snapshots",
            params=_page_scope_params(scope, cursor=cursor),
        )
        _validate_snapshot_response_scope(payload, scope)
        server_manifest = _manifest_from_payload(
            scope,
            dict(payload.get("manifest") or payload),
        )
        if "payload" not in payload:
            raise SnapshotVerificationError("snapshot page response omitted payload")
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
        if "payload" in payload:
            authoritative = payload["payload"]
        elif "authoritative" in payload:
            authoritative = payload["authoritative"]
        else:
            raise SnapshotVerificationError("mutation response omitted authoritative payload")
        if not isinstance(authoritative, dict):
            raise SnapshotVerificationError("mutation response authoritative payload is invalid")
        result = MutationResult(
            revision=str(payload.get("revision") or ""),
            content_hash=str(payload.get("content_hash") or ""),
            event_sequence=int(payload.get("event_sequence") or 0),
            payload=dict(authoritative),
        )
        _validate_mutation_result(result)
        return result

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

        return _job_from_payload(
            self._request("GET", f"/jobs/{quote(job_id, safe='')}"),
            expected_job_id=job_id,
        )

    def cancel_job(self, job_id: str) -> JobStatus:
        from urllib.parse import quote

        return _job_from_payload(
            self._request("POST", f"/jobs/{quote(job_id, safe='')}/cancel", json_body={}),
            expected_job_id=job_id,
        )

    def stream_scope_changes(
        self,
        scope: CloudScope,
        *,
        last_event_id: int,
        stop_event: threading.Event | None = None,
        admission_event: threading.Event | None = None,
    ) -> Iterable[ChangeEvent]:
        yield from self._stream_scope_changes(
            scope,
            last_event_id=last_event_id,
            stop_event=stop_event,
            admission_event=admission_event,
            session_retry=True,
        )

    def _stream_scope_changes(
        self,
        scope: CloudScope,
        *,
        last_event_id: int,
        stop_event: threading.Event | None,
        admission_event: threading.Event | None,
        session_retry: bool,
    ) -> Iterable[ChangeEvent]:
        if stop_event is not None and stop_event.is_set():
            if admission_event is not None:
                admission_event.clear()
            return
        headers = self._headers()
        headers["Accept"] = "text/event-stream"
        headers["Cache-Control"] = "no-cache"
        if last_event_id:
            headers["Last-Event-ID"] = str(last_event_id)
        stream = getattr(self._client, "stream", None)
        if not callable(stream):
            raise CloudRuntimeError("HTTP client does not support SSE streaming")
        try:
            with stream(
                "GET",
                self._base_url + "/events",
                headers=headers,
                params=_scope_params(scope),
                timeout=self._sse_read_timeout_seconds,
            ) as response:
                status = int(response.status_code)
                if status >= 400:
                    payload = _response_payload(response)
                    code = str(payload.get("code") or "http_error")
                    if (
                        status == 401
                        and code == "session_unknown"
                        and session_retry
                        and not self._sse_session_retry_pending
                    ):
                        self._sse_session_retry_pending = True
                        ready = self._session_registrar()
                        if not ready.active:
                            raise CloudRuntimeAuthError(
                                "active cloud session was not re-established",
                                code="session_not_active",
                                diagnostics_id=str(payload.get("diagnostics_id") or ""),
                            )
                        self._notify_session_boundary(ready)
                        raise CloudRuntimeError(
                            "cloud session was re-established; "
                            "SSE revalidation is required"
                        )
                    self._sse_session_retry_pending = False
                    raise self._error_from_response(status, payload)
                self._sse_session_retry_pending = False
                if admission_event is not None:
                    admission_event.set()
                yield from _iter_sse_events(
                    response.iter_lines(),
                    scope,
                    stop_event=stop_event,
                )
        except CloudRuntimeError:
            raise
        except Exception as exc:
            raise CloudRuntimeError(f"SSE stream unavailable: {exc}") from exc
        finally:
            if admission_event is not None:
                admission_event.clear()

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | Iterable[tuple[str, str]] | None = None,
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
                params=params if params is not None else {},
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
            self._notify_session_boundary(ready)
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
        from costflow import __version__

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
            "X-CostFlow-Client-Version": str(__version__),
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
                modified_by=str(payload.get("modified_by") or current.get("modified_by") or ""),
                modified_at=str(payload.get("modified_at") or current.get("modified_at") or ""),
                diagnostics_id=diagnostics_id,
            )
        suffix = f" [diagnostics_id={diagnostics_id}]" if diagnostics_id else ""
        return CloudRuntimeError(message + suffix)


class MemoryCloudRuntime:
    """In-memory implementation for UI tests; it shares the production contract."""

    def __init__(
        self,
        snapshots: Iterable[SnapshotEnvelope] = (),
        *,
        authorized_project_ids: Iterable[str] | None = None,
    ) -> None:
        snapshot_items = list(snapshots)
        self._snapshots = {_scope_key(item.manifest.scope): item for item in snapshot_items}
        self._jobs: dict[str, JobStatus] = {}
        self._events: list[ChangeEvent] = []
        user_id = (
            str(snapshot_items[0].manifest.scope.account_id or "")
            if snapshot_items
            else "memory-user"
        )
        self._session = SessionReady(user_id=user_id, session_id="memory-session", active=True)
        self._authorized_project_ids = (
            None
            if authorized_project_ids is None
            else tuple(
                dict.fromkeys(
                    str(project_id or "").strip()
                    for project_id in authorized_project_ids
                    if str(project_id or "").strip()
                )
            )
        )

    def ensure_session_ready(self) -> SessionReady:
        return self._session

    def load_authoritative_snapshot(self, scope: CloudScope) -> SnapshotEnvelope:
        try:
            envelope = self._snapshots[_scope_key(scope)]
        except KeyError as exc:
            raise CloudRuntimeError("memory snapshot is unavailable") from exc
        _validate_requested_scope(
            scope,
            ready_user_id=self._session.user_id,
            authorized_project_ids=self._authorized_project_ids,
        )
        _verify_snapshot(envelope, expected=envelope.manifest)
        _validate_authoritative_snapshot_payload(
            envelope,
            expected_scope=scope,
            authorized_project_ids=self._authorized_project_ids,
        )
        return envelope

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

    def cancel_job(self, job_id: str) -> JobStatus:
        try:
            existing = self._jobs[job_id]
        except KeyError as exc:
            raise CloudRuntimeError("memory job is unavailable") from exc
        if existing.status not in {"queued", "failed", "leased", "running", "cancelled"}:
            raise CloudRuntimeError("memory job is already terminal")
        cancelled = JobStatus(
            job_id=existing.job_id,
            status="cancelled",
            progress=existing.progress,
            output_revision=existing.output_revision,
            diagnostics_id=existing.diagnostics_id,
            progress_stage="cancelled",
        )
        self._jobs[job_id] = cancelled
        return cancelled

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
    from .business_api_client import load_business_api_url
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
        try:
            result = cloud.ensure_active_session(force=True)
        except Exception as exc:
            raise CloudRuntimeAuthError(
                str(exc) or "active cloud session was not re-established",
                code=str(getattr(exc, "code", "") or "session_registration_failed"),
                diagnostics_id=str(getattr(exc, "diagnostics_id", "") or ""),
            ) from exc
        return SessionReady(
            user_id=str(cloud.current_user_id() or ""),
            session_id=str(result.get("session_id") or cloud.session_id() or ""),
            active=result.get("active") is True,
        )

    adapter = HttpxCloudRuntimeAdapter(
        base_url=base_url or load_business_api_url(db),
        token_provider=lambda: str(cloud._access_token() if cloud is not None else ""),
        session_id_provider=lambda: str(cloud.session_id() if cloud is not None else ""),
        session_registrar=reregister,
        session_ready_provider=current_ready,
        verify=_httpx_verify_value() if verify is None else verify,
    )
    return HttpCloudRuntime(
        adapter,
        cache=cache,
        # Project ids embedded in legacy JWT metadata are edit-scope hints, not
        # read grants.  The authenticated server returns the complete non-hidden
        # project scope and validates organization identity.
        authorized_project_ids=None,
    )


def canonical_content_hash(payload: Any) -> str:
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def canonical_snapshot_content_hash(payload: Any) -> str:
    """Hash only shared business snapshot content, never user preferences."""
    if not isinstance(payload, dict):
        return canonical_content_hash(payload)
    business_payload = dict(payload)
    business_payload.pop("preferences", None)
    return canonical_content_hash(business_payload)


def canonical_preferences_hash(payload: Any) -> str:
    """Hash one account's preference envelope independently of business data."""
    if not isinstance(payload, dict):
        return canonical_content_hash(payload)
    preference_payload = dict(payload)
    preference_payload.pop("content_hash", None)
    return canonical_content_hash(preference_payload)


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
    if str(manifest.scope.view_key or "").strip() not in CLOUD_AUTHORITY_SNAPSHOT_KEYS:
        raise SnapshotVerificationError("snapshot view key is not a supported cloud authority key")


def _verify_snapshot(envelope: SnapshotEnvelope, *, expected: SnapshotManifest) -> None:
    _validate_manifest(envelope.manifest)
    if envelope.manifest != expected:
        raise SnapshotVerificationError("downloaded snapshot manifest mismatch")
    actual_hash = canonical_snapshot_content_hash(envelope.payload)
    if actual_hash != expected.content_hash:
        raise SnapshotVerificationError("downloaded snapshot content hash mismatch")


def _validate_requested_scope(
    scope: CloudScope,
    *,
    ready_user_id: str,
    authorized_project_ids: tuple[str, ...] | None,
) -> None:
    account_id = str(scope.account_id or "").strip()
    org_id = str(scope.org_id or "").strip()
    project_id = str(scope.project_id or "").strip()
    view_key = str(scope.view_key or "").strip()
    requested_project_ids = tuple(
        dict.fromkeys(
            str(value or "").strip()
            for value in scope.project_ids
            if str(value or "").strip()
        )
    )
    if requested_project_ids != tuple(scope.project_ids):
        raise SnapshotVerificationError(
            "snapshot project selection must be non-empty, unique and canonical"
        )
    if not account_id or not org_id or not project_id or not view_key:
        raise SnapshotVerificationError("snapshot scope identity is incomplete")
    if view_key not in CLOUD_AUTHORITY_SNAPSHOT_KEYS:
        raise SnapshotVerificationError("snapshot view key is not a supported cloud authority key")
    if not str(ready_user_id or "").strip() or account_id != str(ready_user_id).strip():
        raise SnapshotVerificationError("snapshot account identity is not the active session")
    if project_id != "__org__" and requested_project_ids and requested_project_ids != (
        project_id,
    ):
        raise SnapshotVerificationError(
            "single-project snapshot selection does not match its authority scope"
        )
    if authorized_project_ids is None:
        return
    authorized = set(authorized_project_ids)
    if project_id == "__org__":
        if not authorized:
            raise SnapshotVerificationError("snapshot project identity is empty")
        if requested_project_ids and not set(requested_project_ids).issubset(authorized):
            raise SnapshotVerificationError(
                "snapshot project selection contains an unauthorized identity"
            )
        return
    if project_id not in authorized:
        raise SnapshotVerificationError("snapshot project identity is unauthorized")


def _validate_authoritative_snapshot_payload(
    envelope: SnapshotEnvelope,
    *,
    expected_scope: CloudScope,
    authorized_project_ids: tuple[str, ...] | None,
) -> None:
    """Reject incomplete normalized UI snapshots before cache/UI publication."""
    if envelope.manifest.scope != expected_scope:
        raise SnapshotVerificationError("snapshot authority scope mismatch")
    view_key = str(expected_scope.view_key or "").strip()
    if view_key not in CLOUD_AUTHORITY_SNAPSHOT_KEYS:
        raise SnapshotVerificationError("snapshot view key is not a supported cloud authority key")
    payload = envelope.payload
    if not isinstance(payload, dict):
        raise SnapshotVerificationError("cloud UI snapshot payload is malformed")
    if payload.get("schema_version") != CLOUD_UI_SNAPSHOT_SCHEMA:
        raise SnapshotVerificationError("cloud UI snapshot schema is unsupported")
    if str(payload.get("view_key") or "") != view_key:
        raise SnapshotVerificationError("cloud UI snapshot view key mismatch")
    if payload.get("complete") is not True:
        raise SnapshotVerificationError("cloud UI snapshot is incomplete")
    if not str(payload.get("projection_revision") or "").strip():
        raise SnapshotVerificationError("cloud UI snapshot projection revision is missing")
    rows = payload.get("rows")
    if not isinstance(rows, list):
        raise SnapshotVerificationError("cloud UI snapshot rows are malformed")
    for row in rows:
        _validate_cloud_ui_row(row)
    presentation = payload.get("presentation")
    if not isinstance(presentation, dict):
        raise SnapshotVerificationError("cloud UI snapshot presentation is malformed")
    if str(presentation.get("kind") or "") != view_key:
        raise SnapshotVerificationError("cloud UI snapshot presentation kind mismatch")
    if not str(presentation.get("source_schema_version") or "").strip():
        raise SnapshotVerificationError("cloud UI snapshot presentation source schema is missing")
    metadata = presentation.get("metadata")
    if not isinstance(metadata, dict):
        raise SnapshotVerificationError("cloud UI snapshot authority metadata is malformed")
    _validate_presentation_project_identity(
        expected_scope,
        metadata,
        authorized_project_ids=authorized_project_ids,
    )
    if view_key in COMPOSITE_WIDGET_VIEW_KEYS:
        widget_payload = presentation.get("widget_payload")
        if not isinstance(widget_payload, dict) or not widget_payload:
            raise SnapshotVerificationError(
                "cloud UI snapshot widget payload is missing or malformed"
            )
    elif "widget_payload" in presentation:
        raise SnapshotVerificationError(
            "cloud UI snapshot grid presentation must not include widget payload"
        )
    preferences = payload.get("preferences")
    if not isinstance(preferences, dict):
        raise SnapshotVerificationError("cloud UI snapshot preferences are malformed")
    if str(preferences.get("view_key") or "") != view_key:
        raise SnapshotVerificationError("cloud UI snapshot preference view key mismatch")
    if not isinstance(preferences.get("preferences"), dict):
        raise SnapshotVerificationError("cloud UI snapshot preference values are malformed")
    paging = payload.get("paging")
    if paging is not None:
        if view_key != "flow" or not isinstance(paging, dict):
            raise SnapshotVerificationError("cloud UI snapshot paging contract is invalid")
        try:
            page_count = int(paging.get("page_count"))
            total_count = int(paging.get("total_count"))
        except (TypeError, ValueError) as exc:
            raise SnapshotVerificationError("cloud UI snapshot paging counts are invalid") from exc
        has_more = bool(paging.get("has_more"))
        next_cursor = str(paging.get("next_cursor") or "")
        if (
            page_count != len(rows)
            or total_count < page_count
            or not str(paging.get("logical_hash") or "").strip()
            or has_more != bool(next_cursor)
        ):
            raise SnapshotVerificationError("cloud UI snapshot paging identity is invalid")
    preference_hash = str(preferences.get("content_hash") or "").strip()
    if not preference_hash or preference_hash != canonical_preferences_hash(preferences):
        raise SnapshotVerificationError("cloud UI snapshot preference hash is invalid")
    preference_revision = preferences.get("revision")
    revision_is_valid = (
        isinstance(preference_revision, int)
        and not isinstance(preference_revision, bool)
        and preference_revision >= 0
    ) or (isinstance(preference_revision, str) and bool(preference_revision.strip()))
    if not revision_is_valid:
        raise SnapshotVerificationError("cloud UI snapshot preference revision is missing")


def _validate_cloud_ui_row(row: Any) -> None:
    if not isinstance(row, dict):
        raise SnapshotVerificationError("cloud UI snapshot row is malformed")
    identity_keys = ("row_key", "entity_type", "entity_id")
    if not all(str(row.get(key) or "").strip() for key in identity_keys):
        raise SnapshotVerificationError("cloud UI snapshot row identity is malformed")
    revision = row.get("row_revision")
    if revision is None or isinstance(revision, bool) or not str(revision).strip():
        raise SnapshotVerificationError("cloud UI snapshot row revision is missing")
    values = row.get("values")
    field_revisions = row.get("field_revisions")
    editable_fields = row.get("editable_fields")
    field_mutations = row.get("field_mutations")
    if not isinstance(values, dict) or not isinstance(field_revisions, dict):
        raise SnapshotVerificationError("cloud UI snapshot row values are malformed")
    if not isinstance(editable_fields, list) or any(
        not isinstance(field, str) or not field for field in editable_fields
    ):
        raise SnapshotVerificationError("cloud UI snapshot editable fields are malformed")
    if not isinstance(field_mutations, dict):
        raise SnapshotVerificationError("cloud UI snapshot field mutations are malformed")
    for field_key in editable_fields:
        descriptor = field_mutations.get(field_key)
        if (
            field_key not in values
            or field_key not in field_revisions
            or not isinstance(descriptor, dict)
        ):
            raise SnapshotVerificationError(
                "cloud UI snapshot editable field authority is incomplete"
            )
        if (
            not str(descriptor.get("operation") or "").strip()
            or not str(descriptor.get("entity_type") or "").strip()
            or not str(descriptor.get("entity_id") or "").strip()
            or str(descriptor.get("field_key") or "") != field_key
            or not isinstance(descriptor.get("payload"), dict)
        ):
            raise SnapshotVerificationError(
                "cloud UI snapshot field mutation descriptor is malformed"
            )


def _validate_presentation_project_identity(
    scope: CloudScope,
    metadata: dict[str, Any],
    *,
    authorized_project_ids: tuple[str, ...] | None,
) -> None:
    project_id = str(scope.project_id or "").strip()
    if project_id != "__org__":
        if str(metadata.get("project_id") or "").strip() != project_id:
            raise SnapshotVerificationError(
                "cloud UI snapshot project identity does not match authority scope"
            )
        return
    expected_project_ids = {
        str(item or "").strip()
        for item in scope.project_ids
        if str(item or "").strip()
    }
    if not expected_project_ids and authorized_project_ids is not None:
        expected_project_ids = {
            str(item or "").strip()
            for item in authorized_project_ids
            if str(item or "").strip()
        }
    raw_project_ids = metadata.get("project_ids")
    if not isinstance(raw_project_ids, list):
        raise SnapshotVerificationError("cloud UI snapshot project identity is malformed")
    project_ids = {str(item or "").strip() for item in raw_project_ids if str(item or "").strip()}
    if not project_ids:
        raise SnapshotVerificationError("cloud UI snapshot project identity is empty")
    if expected_project_ids and project_ids != expected_project_ids:
        raise SnapshotVerificationError(
            "cloud UI snapshot project identity does not match requested scope"
        )
    if authorized_project_ids is not None and not project_ids.issubset(
        set(authorized_project_ids)
    ):
        raise SnapshotVerificationError(
            "cloud UI snapshot project identity does not match authorized scope"
        )


def _validate_mutation(command: MutationCommand) -> None:
    if not command.operation or not command.entity_type or not command.entity_id:
        raise ValueError("mutation operation, entity type and entity id are required")
    if not command.expected_revision:
        raise ValueError("mutation expected revision is required")
    if not command.idempotency_key or not command.client_mutation_id:
        raise ValueError("mutation idempotency key and client mutation id are required")


def _validate_mutation_result(result: MutationResult) -> None:
    if not result.revision:
        raise SnapshotVerificationError("mutation response omitted authoritative revision")
    if not result.content_hash:
        raise SnapshotVerificationError("mutation response omitted authoritative content hash")
    if result.event_sequence <= 0:
        raise SnapshotVerificationError("mutation response omitted authoritative event sequence")
    if not isinstance(result.payload, dict):
        raise SnapshotVerificationError("mutation response omitted authoritative payload")


def _validate_change_event(event: ChangeEvent) -> None:
    if event.sequence <= 0:
        raise SnapshotVerificationError("change event sequence is invalid")
    if not event.revision or not event.content_hash or not event.event_type:
        raise SnapshotVerificationError("change event omitted authoritative metadata")
    if event.payload is None:
        raise SnapshotVerificationError("change event omitted authoritative payload")


def _scope_params(scope: CloudScope) -> dict[str, str] | list[tuple[str, str]]:
    if not scope.project_ids:
        return {
            "scope_key": scope.project_id,
            "view_key": scope.view_key,
        }
    params = [("scope_key", scope.project_id), ("view_key", scope.view_key)]
    params.extend(
        ("project_ids", str(project_id))
        for project_id in scope.project_ids
        if str(project_id or "").strip()
    )
    return params


def _page_scope_params(scope: CloudScope, *, cursor: str) -> list[tuple[str, str]]:
    params = _snapshot_scope_params(scope)
    if isinstance(params, dict):
        pairs = list(params.items())
    else:
        pairs = list(params)
    pairs.append(("cursor", str(cursor or "")))
    return pairs


def _snapshot_scope_params(scope: CloudScope) -> dict[str, str] | list[tuple[str, str]]:
    params = _scope_params(scope)
    if scope.view_key != "flow":
        return params
    if isinstance(params, dict):
        return params | {"limit": str(_FLOW_PAGE_LIMIT)}
    return [*params, ("limit", str(_FLOW_PAGE_LIMIT))]


def _validate_snapshot_response_scope(
    payload: Mapping[str, Any],
    scope: CloudScope,
) -> None:
    if str(payload.get("scope_key") or "") != scope.project_id:
        raise SnapshotVerificationError("snapshot response scope_key mismatch")
    if str(payload.get("view_key") or "") != scope.view_key:
        raise SnapshotVerificationError("snapshot response view_key mismatch")


def _manifest_from_payload(scope: CloudScope, payload: Mapping[str, Any]) -> SnapshotManifest:
    return SnapshotManifest(
        scope=scope,
        revision=str(payload.get("revision") or ""),
        content_hash=str(payload.get("content_hash") or ""),
        event_sequence=int(payload.get("event_sequence") or 0),
    )


def _job_from_payload(
    payload: Mapping[str, Any],
    *,
    expected_job_id: str = "",
) -> JobStatus:
    raw_job_id = payload.get("job_id")
    raw_status = payload.get("status")
    raw_progress = payload.get("progress")
    raw_output_revision = payload.get("output_revision", "")
    if not isinstance(raw_job_id, str):
        raise SnapshotVerificationError("job response job id is invalid")
    if not isinstance(raw_status, str):
        raise SnapshotVerificationError("job response status is invalid")
    if isinstance(raw_progress, bool) or not isinstance(raw_progress, (int, float)):
        raise SnapshotVerificationError("job progress is invalid")
    if (
        isinstance(raw_output_revision, bool)
        or raw_output_revision is not None
        and not isinstance(raw_output_revision, (str, int))
    ):
        raise SnapshotVerificationError("job output revision is invalid")
    status = JobStatus(
        job_id=raw_job_id,
        status=raw_status,
        progress=float(raw_progress),
        output_revision=("" if raw_output_revision in (None, "") else str(raw_output_revision)),
        diagnostics_id=str(payload.get("diagnostics_id") or ""),
        progress_stage=str(payload.get("progress_stage") or raw_status),
        progress_updated_at=str(payload.get("progress_updated_at") or ""),
        cancel_requested_at=str(payload.get("cancel_requested_at") or ""),
    )
    _validate_job_status(status, expected_job_id=expected_job_id)
    return status


def _validate_job_status(status: JobStatus, *, expected_job_id: str = "") -> None:
    raw_job_id = status.job_id
    raw_state = status.status
    if not isinstance(raw_job_id, str):
        raise SnapshotVerificationError("job response job id is invalid")
    if not isinstance(raw_state, str):
        raise SnapshotVerificationError("job response status is invalid")
    job_id = raw_job_id.strip()
    state = raw_state.strip()
    if not job_id or job_id != raw_job_id:
        raise SnapshotVerificationError("job response omitted job id")
    if expected_job_id and job_id != str(expected_job_id).strip():
        raise SnapshotVerificationError("job id mismatch")
    if not state or state != raw_state:
        raise SnapshotVerificationError("job response omitted status")
    if state not in CLOUD_JOB_STATUSES:
        raise SnapshotVerificationError("job response status is invalid")
    progress = status.progress
    if (
        isinstance(progress, bool)
        or not isinstance(progress, (int, float))
        or not math.isfinite(float(progress))
        or not 0.0 <= float(progress) <= 1.0
    ):
        raise SnapshotVerificationError("job progress is invalid")
    if not isinstance(status.output_revision, str):
        raise SnapshotVerificationError("job output revision is invalid")
    output_revision = status.output_revision.strip()
    if output_revision != status.output_revision:
        raise SnapshotVerificationError("job output revision is invalid")
    if state == "succeeded" and not output_revision:
        raise SnapshotVerificationError("terminal job omitted output revision")


def _response_payload(response) -> dict[str, Any]:
    try:
        payload = response.json()
    except Exception:
        try:
            payload = json.loads(str(getattr(response, "text", "") or "{}"))
        except Exception:
            payload = {"message": str(getattr(response, "text", "") or "")}
    result = dict(payload) if isinstance(payload, dict) else {"payload": payload}
    detail = result.get("detail")
    if isinstance(detail, dict):
        for key in ("code", "message", "diagnostics_id"):
            if detail.get(key) and not result.get(key):
                result[key] = detail[key]
    headers = getattr(response, "headers", {}) or {}
    diagnostics_id = str(
        headers.get("X-CostFlow-Diagnostics-Id") or headers.get("x-costflow-diagnostics-id") or ""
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
                try:
                    payload = json.loads("\n".join(data_lines))
                except (TypeError, ValueError) as exc:
                    raise SnapshotVerificationError("SSE event payload is invalid JSON") from exc
                if not isinstance(payload, dict):
                    raise SnapshotVerificationError("SSE event payload is not an object")
                if "payload" not in payload:
                    raise SnapshotVerificationError("SSE event omitted authoritative payload")
                try:
                    sequence = int(payload.get("sequence") or event_id or 0)
                except (TypeError, ValueError) as exc:
                    raise SnapshotVerificationError("SSE event sequence is invalid") from exc
                event = ChangeEvent(
                    sequence=sequence,
                    scope=scope,
                    revision=str(payload.get("revision") or ""),
                    content_hash=str(payload.get("content_hash") or ""),
                    event_type=str(payload.get("event_type") or event_name),
                    payload=payload["payload"],
                    previous_content_hash=str(payload.get("previous_content_hash") or ""),
                    event_id=str(payload.get("event_id") or ""),
                    scope_key=str(payload.get("scope_key") or ""),
                    audit_id=str(payload.get("audit_id") or ""),
                    operation_id=str(payload.get("operation_id") or ""),
                    diagnostics_id=str(payload.get("diagnostics_id") or ""),
                    client_mutation_id=str(payload.get("client_mutation_id") or ""),
                    operation=str(payload.get("operation") or ""),
                    entity_type=str(payload.get("entity_type") or ""),
                    entity_id=str(payload.get("entity_id") or ""),
                    field_key=str(payload.get("field_key") or ""),
                    revision_scope=str(payload.get("revision_scope") or ""),
                    actor_id=str(payload.get("actor_id") or ""),
                    actor_display_name=str(payload.get("actor_display_name") or ""),
                    is_deleted=bool(payload.get("is_deleted")),
                    created_at=str(payload.get("created_at") or ""),
                )
                _validate_change_event(event)
                yield event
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
