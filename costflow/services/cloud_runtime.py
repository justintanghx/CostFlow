"""Single cloud-authority runtime used by every desktop business view.

The module deliberately exposes only five business capabilities: establish an
active session, load one authoritative snapshot, submit one mutation, start or
observe a server job, and subscribe to scoped change events.  HTTP details,
session recovery, revision/hash verification and the encrypted read cache stay
behind that boundary.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import sqlite3
import threading
import time
import uuid
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

from costflow.dynamic_cost import effective_in_dynamic
from costflow.paths import state_dir
from costflow.services.scalar_edit_delta import FinancialCandidate
from costflow.services.scalar_flow_delta import FlowDisplayDelta

from .business_api_read_cache import (
    DpapiPayloadProtector,
    PayloadProtector,
    ReadCacheProtectionError,
)
from .off_process_cost import normalised_in_dynamic
from .runtime_presentation import (
    DISPLAY_DERIVATION_VERSION,
    LEGACY_PRESENTATION_CONTRACT_VERSION,
    PRESENTATION_CONTRACT_VERSION,
    RUNTIME_PRESENTATION_STATES,
    SUPPORTED_PRESENTATION_CONTRACT_VERSIONS,
    presentation_contract_payload,
    semantic_presentation_total_count,
)

CLOUD_UI_SNAPSHOT_SCHEMA = "cloud_ui_snapshot.v1"
CLOUD_UI_VIEW_KEYS = frozenset(
    {
        "cost_summary",
        "cost_summary_detail",
        "project_info",
        "cost_code",
        "flow",
        "supplier",
        "metrics",
        "fee_category",
        "cost_code_dict",
        "project_budget",
        "contract_ledger",
        "payment",
        "cost_report",
        "off_process_cost",
    }
)
CLOUD_INTERNAL_SNAPSHOT_KEYS = frozenset({"ai_cost_analysis", "project_facts", "source_metadata"})
PROJECT_FACT_VIEW_KEYS = frozenset({"cost_code", "fee_category", "supplier", "cost_summary_detail", "payment"})
ORIGINAL_GROUP_AGGREGATES = frozenset({"cost_code", "cost_summary", "metrics", "supplier", "fee_category", "payment"})
_PROJECT_VIEW_CACHE_MAX_ENTRIES = 4 * len(PROJECT_FACT_VIEW_KEYS)
_PROJECT_VIEW_CACHE_MAX_BYTES = 128 * 1024 * 1024
CLOUD_AUTHORITY_SNAPSHOT_KEYS = CLOUD_UI_VIEW_KEYS | CLOUD_INTERNAL_SNAPSHOT_KEYS
COMPOSITE_WIDGET_VIEW_KEYS = frozenset({"payment", "project_budget", "metrics", "cost_report"})
CLOUD_JOB_STATUSES = frozenset(
    {"queued", "leased", "running", "failed", "succeeded", "dead", "cancelled"}
)
_SSE_HEARTBEAT_SAFE_READ_TIMEOUT_SECONDS = 20.0
_SNAPSHOT_CACHE_ZLIB_PREFIX = b"costflow.snapshot.zlib.v1\0"
_FLOW_PAGE_LIMIT = 200
FLOW_CANONICAL_CONTENT_FIELDS = (
    "row_key",
    "source_key",
    "record_key",
    "row_id",
    "record_id",
    "parent_row_key",
    "level",
    "sort_order",
    "is_group",
    "entity_type",
    "entity_id",
    "recognized_project_id",
    "attributed_contract",
    "sw_cost_code",
    "recognized_cost_code",
    "flow_detail",
    "flow_amount",
    "split_amount",
    "include_in_dynamic",
    "payer",
    "payee",
    "recognized_vendor_name",
    "project_name",
    "recognized_project_name",
    "flow_type",
    "request_no",
    "flow_status",
    "attachment",
    "split_row_type",
    "split_basis",
    "remark",
    "adjustment_log",
    "download_info",
)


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

    status_code = 409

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


def uses_original_group_rows(project: str, view: str) -> bool:
    """Original-name buckets share source projections and have no native facts head."""
    if project == "__org__":
        return view in ORIGINAL_GROUP_AGGREGATES
    return project.startswith("raw:") and view in CLOUD_UI_VIEW_KEYS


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
    total_count: int = 0
    full_content_hash: str = ""
    logical_hash: str = ""
    next_cursor: str = ""
    authoritative_footer: dict[str, Any] = field(default_factory=dict)
    state: str = "incomplete"
    presentation_contract_version: str = ""
    missing_requirements: tuple[str, ...] = ()
    preferences: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)
    content_hash_schema: str = "snapshot_canonical.v1"


@dataclass(frozen=True)
class SnapshotEnvelope:
    manifest: SnapshotManifest
    payload: Any
    source_manifest: SnapshotManifest | None = None


@dataclass(frozen=True)
class _LastKnownSnapshotLoad:
    envelope: SnapshotEnvelope
    authority_epoch: int
    validated_view: Any = None


@dataclass(frozen=True)
class _CachedProjectView:
    identity: tuple[str, ...]
    manifest: SnapshotManifest
    payload: bytes
    validated_template: Any = None


@dataclass(frozen=True)
class MutationCommand:
    operation: str
    entity_type: str
    entity_id: str
    field_key: str = ""
    expected_revision: str = ""
    revision_scope: str = "row"
    payload: dict[str, Any] = field(default_factory=dict)
    idempotency_key: str = ""
    client_mutation_id: str = ""


@dataclass(frozen=True)
class MutationScopeEvent:
    scope_key: str
    event_sequence: int
    previous_scope_sequence: int | None = None


@dataclass(frozen=True)
class MutationResult:
    revision: str
    content_hash: str
    event_sequence: int
    payload: dict[str, Any] = field(default_factory=dict)
    financial_candidates: tuple[FinancialCandidate, ...] = field(default=(), compare=False, repr=False)
    scope_events: tuple[MutationScopeEvent, ...] = ()
    flow_display_deltas: tuple[FlowDisplayDelta, ...] = field(default=(), compare=False, repr=False)


@dataclass(frozen=True)
class MutationConfirmation:
    """A committed revision, never an authoritative snapshot or delivery cursor."""

    revision: str


@dataclass(frozen=True)
class RecoverableMutation:
    audit_id: str
    operation_id: str
    diagnostics_id: str
    user_id: str
    entity_key: str
    entity_type: str
    entity_id: str
    expected_revision: str
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""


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
    invalidation: dict[str, Any] | None = None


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
    previous_scope_sequence: int | None = None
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
    source_status_refresh: bool = False
    previous_visible_sequence: int | None = None
    # Local listener state only. The wire decoder never accepts this marker.
    publication_pending_code: str = ""
    financial_candidates: tuple[FinancialCandidate, ...] = field(default=(), compare=False, repr=False)
    project_delta_applied: bool = False
    flow_display_delta: FlowDisplayDelta | None = field(default=None, compare=False, repr=False)


class CloudRuntime(Protocol):
    """The only shared-business cloud boundary exposed to desktop UI code."""

    def ensure_session_ready(self) -> SessionReady: ...

    def load_authoritative_snapshot(self, scope: CloudScope) -> SnapshotEnvelope: ...

    def submit_mutation(self, command: MutationCommand, *, expected_user_id: str = "") -> MutationResult: ...

    def submit_mutations(self, commands: tuple[MutationCommand, ...], *, expected_user_id: str = "") -> tuple[MutationResult, ...]: ...

    def get_edit_history(self, *, expected_user_id: str = "") -> dict[str, Any]: ...

    def get_mutation_receipt(self, request: dict[str, Any], *, expected_user_id: str = "") -> dict[str, Any]: ...

    def move_edit_history(self, request: dict[str, Any], *, expected_user_id: str = "") -> dict[str, Any]: ...

    def list_recoverable_mutations(
        self, *, limit: int = 100
    ) -> tuple[RecoverableMutation, ...]: ...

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

    def submit_mutation(self, command: MutationCommand, *, expected_user_id: str = "") -> MutationResult: ...

    def submit_mutations(self, commands: tuple[MutationCommand, ...], *, expected_user_id: str = "") -> tuple[MutationResult, ...]: ...

    def get_edit_history(self, *, expected_user_id: str = "") -> dict[str, Any]: ...

    def get_mutation_receipt(self, request: dict[str, Any], *, expected_user_id: str = "") -> dict[str, Any]: ...

    def move_edit_history(self, request: dict[str, Any], *, expected_user_id: str = "") -> dict[str, Any]: ...

    def list_recoverable_mutations(
        self, *, limit: int = 100
    ) -> tuple[RecoverableMutation, ...]: ...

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


_UNCONDITIONAL_WRITE = object()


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
            from .flow_block_cache import initialize
            from .project_block_cache import initialize as initialize_projects

            initialize(conn)
            initialize_projects(conn)
            from .flow_cache_frame import StartupFrames

            self._flow_startup_frames = StartupFrames(conn)

            schema_upgraded = False
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS verified_snapshots (
                    cache_key TEXT PRIMARY KEY,
                    scope_key TEXT NOT NULL,
                    revision TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    content_hash_schema TEXT NOT NULL DEFAULT 'snapshot_canonical.v1',
                    event_sequence INTEGER NOT NULL,
                    state TEXT NOT NULL DEFAULT 'incomplete',
                    presentation_contract_version TEXT NOT NULL DEFAULT '',
                    missing_requirements TEXT NOT NULL DEFAULT '[]',
                    total_count INTEGER NOT NULL DEFAULT 0,
                    full_content_hash TEXT NOT NULL DEFAULT '',
                    logical_hash TEXT NOT NULL DEFAULT '',
                    authoritative_footer TEXT NOT NULL DEFAULT '{}',
                    payload BLOB NOT NULL,
                    activated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_verified_snapshot_scope "
                "ON verified_snapshots(scope_key)"
            )
            snapshot_columns = {
                str(row[1]) for row in conn.execute("PRAGMA table_info(verified_snapshots)")
            }
            if "content_hash_schema" not in snapshot_columns:
                conn.execute("ALTER TABLE verified_snapshots ADD COLUMN content_hash_schema TEXT NOT NULL DEFAULT 'snapshot_canonical.v1'")
            for column, ddl in (
                ("total_count", "INTEGER NOT NULL DEFAULT 0"),
                ("full_content_hash", "TEXT NOT NULL DEFAULT ''"),
                ("logical_hash", "TEXT NOT NULL DEFAULT ''"),
                ("authoritative_footer", "TEXT NOT NULL DEFAULT '{}'"),
                ("state", "TEXT NOT NULL DEFAULT 'incomplete'"),
                ("presentation_contract_version", "TEXT NOT NULL DEFAULT ''"),
                ("missing_requirements", "TEXT NOT NULL DEFAULT '[]'"),
            ):
                if column not in snapshot_columns:
                    conn.execute(f"ALTER TABLE verified_snapshots ADD COLUMN {column} {ddl}")
                    schema_upgraded = True
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS verified_snapshot_pages (
                    page_key TEXT PRIMARY KEY,
                    scope_key TEXT NOT NULL,
                    cursor TEXT NOT NULL,
                    revision TEXT NOT NULL,
                    logical_hash TEXT NOT NULL,
                    full_content_hash TEXT NOT NULL,
                    total_count INTEGER NOT NULL,
                    event_sequence INTEGER NOT NULL,
                    state TEXT NOT NULL DEFAULT 'incomplete',
                    presentation_contract_version TEXT NOT NULL DEFAULT '',
                    missing_requirements TEXT NOT NULL DEFAULT '[]',
                    content_hash TEXT NOT NULL,
                    authoritative_footer TEXT NOT NULL DEFAULT '{}',
                    payload BLOB NOT NULL,
                    activated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_verified_snapshot_page_scope "
                "ON verified_snapshot_pages(scope_key, revision, logical_hash, event_sequence)"
            )
            page_columns = {
                str(row[1]) for row in conn.execute("PRAGMA table_info(verified_snapshot_pages)")
            }
            for column, ddl in (
                ("state", "TEXT NOT NULL DEFAULT 'incomplete'"),
                ("presentation_contract_version", "TEXT NOT NULL DEFAULT ''"),
                ("missing_requirements", "TEXT NOT NULL DEFAULT '[]'"),
                ("authoritative_footer", "TEXT NOT NULL DEFAULT '{}'"),
            ):
                if column not in page_columns:
                    conn.execute(f"ALTER TABLE verified_snapshot_pages ADD COLUMN {column} {ddl}")
                    schema_upgraded = True
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS verified_snapshot_row_owners (
                    scope_key TEXT NOT NULL,
                    revision TEXT NOT NULL,
                    event_sequence INTEGER NOT NULL,
                    row_key TEXT NOT NULL,
                    page_key TEXT NOT NULL,
                    PRIMARY KEY(scope_key,revision,event_sequence,row_key)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_verified_snapshot_row_owner_page "
                "ON verified_snapshot_row_owners(page_key)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS verified_snapshot_deltas (
                    scope_key TEXT PRIMARY KEY,
                    base_cache_key TEXT NOT NULL,
                    base_revision TEXT NOT NULL,
                    base_event_sequence INTEGER NOT NULL,
                    base_total_count INTEGER NOT NULL,
                    base_full_content_hash TEXT NOT NULL,
                    revision TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    event_sequence INTEGER NOT NULL,
                    total_count INTEGER NOT NULL,
                    full_content_hash TEXT NOT NULL,
                    logical_hash TEXT NOT NULL,
                    next_cursor TEXT NOT NULL,
                    payload BLOB NOT NULL,
                    activated_at REAL NOT NULL
                )
                """
            )
            if schema_upgraded:
                for table in (
                    "verified_project_blocks",
                    "verified_project_layout",
                    "verified_flow_blocks",
                    "verified_flow_block_checks",
                    "verified_flow_page_heads",
                    "flow_display_search",
                    "flow_display_layout",
                    "flow_display_fast_search",
                    "flow_display_head_parts",
                    "flow_prepared_metadata",
                    "flow_display_columns",
                    "flow_prepared_blocks",
                    "flow_validated_views",
                    "verified_flow_order",
                    "verified_flow_content_checks",
                    "verified_snapshot_deltas",
                    "verified_snapshot_row_owners",
                    "verified_snapshot_pages",
                    "verified_snapshots",
                ):
                    conn.execute(f"DELETE FROM {table}")

    def load(self, manifest: SnapshotManifest) -> SnapshotEnvelope | None:
        _validate_manifest(manifest)
        cache_key = _cache_key(manifest)
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN")
            row = conn.execute(
                "SELECT payload, revision, content_hash, content_hash_schema, event_sequence, "
                "state,presentation_contract_version,missing_requirements,"
                "total_count,full_content_hash,logical_hash,authoritative_footer "
                "FROM verified_snapshots WHERE cache_key=?",
                (cache_key,),
            ).fetchone()
            if row is None:
                return None
            try:
                # The same content key survives metadata-only cursor advances.
                # An older request is a cache miss, not proof the newer payload
                # is corrupt; do not decrypt or evict that active snapshot.
                if (int(row["event_sequence"]) != manifest.event_sequence
                        or str(row["content_hash_schema"]) != manifest.content_hash_schema):
                    return None
                payload = self._decode_stored_payload(conn, bytes(row["payload"]), _scope_key(manifest.scope))
                envelope = SnapshotEnvelope(
                    manifest=SnapshotManifest(
                        scope=manifest.scope,
                        revision=str(row["revision"]),
                        content_hash=str(row["content_hash"]),
                        content_hash_schema=str(row["content_hash_schema"]),
                        event_sequence=int(row["event_sequence"]),
                        state=str(row["state"]),
                        presentation_contract_version=str(
                            row["presentation_contract_version"]
                        ),
                        missing_requirements=_stored_missing_requirements(
                            row["missing_requirements"]
                        ),
                        total_count=int(row["total_count"] or manifest.total_count),
                        full_content_hash=str(
                            row["full_content_hash"] or manifest.full_content_hash
                        ),
                        logical_hash=str(row["logical_hash"] or manifest.logical_hash),
                        next_cursor=manifest.next_cursor,
                        authoritative_footer=_stored_authoritative_footer(
                            row["authoritative_footer"]
                        ),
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
        return self._load_current(scope)

    def _load_current(self, scope: CloudScope, *, consume_fresh=None) -> SnapshotEnvelope | None:
        """Consume this read's owned payload before exposing its mutable envelope."""
        scope_key = _scope_key(scope)
        with self._lock, self._connect() as conn:
            if consume_fresh is not None and scope.view_key == "flow":
                # Map existing pages read-only through SQLite's pager. The
                # transaction and per-record content checks remain identical.
                conn.execute("PRAGMA mmap_size=268435456")
            conn.execute("BEGIN")
            row = conn.execute(
                "SELECT cache_key, payload, revision, content_hash, content_hash_schema, event_sequence, "
                "state,presentation_contract_version,missing_requirements,"
                "total_count,full_content_hash,logical_hash,authoritative_footer "
                "FROM verified_snapshots WHERE scope_key=?",
                (scope_key,),
            ).fetchone()
            if row is None:
                return None
            manifest = SnapshotManifest(
                scope=scope,
                revision=str(row["revision"]),
                content_hash=str(row["content_hash"]),
                        content_hash_schema=str(row["content_hash_schema"]),
                event_sequence=int(row["event_sequence"]),
                state=str(row["state"]),
                presentation_contract_version=str(row["presentation_contract_version"]),
                missing_requirements=_stored_missing_requirements(
                    row["missing_requirements"]
                ),
                total_count=int(row["total_count"]),
                full_content_hash=str(row["full_content_hash"]),
                logical_hash=str(row["logical_hash"]),
                authoritative_footer=_stored_authoritative_footer(
                    row["authoritative_footer"]
                ),
            )
            try:
                protected = bytes(row["payload"])
                head_digest = hashlib.sha256(protected).hexdigest()
                payload = None
                if (consume_fresh is not None and scope.view_key == "flow"
                        and manifest.content_hash_schema in {"snapshot_canonical.v1", "flow_bucket_root.v1"}
                        and type(self) is VerifiedSnapshotStore
                        and not {"_decode_stored_payload", "_decode_payload", "_connect"}.intersection(vars(self))
                        and conn.execute("SELECT 1 FROM flow_display_layout WHERE scope_key=?", (scope_key,)).fetchone()):
                    from .flow_block_cache import read_ready_facts
                    from .flow_prepared_metadata import read_head

                    def recover_original(number):
                        with self._connect() as recovery:
                            row = recovery.execute("SELECT payload FROM verified_flow_blocks "
                                                   "WHERE scope_key=? AND bucket_id=?", (scope_key, number)).fetchone()
                            return None if row is None else row[0]

                    try:
                        payload = read_ready_facts(
                            conn, scope_key,
                            lambda: read_head(conn, scope_key, protected, head_digest, self._decode_payload, self._protector),
                            self._decode_payload,
                            lambda data: self._decode_payload(data, parsed_floats=True),
                            head_digest, recover_original=recover_original,
                            encode_proof=lambda value: self._protector.protect(_compressed_snapshot_payload(value)),
                        )
                    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError,
                            ReadCacheProtectionError, zlib.error):
                        payload = None
                ready_facts = payload is not None
                if payload is None:
                    payload = self._decode_stored_payload(conn, protected, scope_key)
                envelope = SnapshotEnvelope(manifest=manifest, payload=payload)
                # A digest of the head bytes actually decoded in this transaction
                # binds every non-row field. The block reader separately proves
                # the contents and order of the facts to their canonical root.
                self._verify_restored_flow(conn, envelope, head_digest=head_digest)
                if ready_facts:
                    self._flow_startup_frames.prepare(self, conn, scope_key, protected, head_digest)
            except Exception:
                conn.execute(
                    "DELETE FROM verified_snapshots WHERE cache_key=?",
                    (str(row["cache_key"]),),
                )
                return None
        # A UI/authority failure is not cache corruption. Keep the consumer out
        # of the eviction handler and release SQLite before walking UI rows.
        if consume_fresh is not None:
            consume_fresh(envelope, head_digest)
        return envelope

    def _verify_restored_flow(self, conn, envelope, *, head_digest=None):
        """Bind the legacy canonical verification to facts recomputed on this read."""
        from .flow_row_store import FlowRowStore, _PagedFlowRows

        manifest = envelope.manifest
        payload = envelope.payload
        rows = payload.get("rows") if isinstance(payload, dict) else None
        if (type(self) is not VerifiedSnapshotStore or type(rows) not in (FlowRowStore, _PagedFlowRows)
                or manifest.scope.view_key != "flow" or manifest.content_hash_schema != "snapshot_canonical.v1"
                or rows.bucket_index.row_hash_schema
                or any(name in vars(self) for name in ("_decode_stored_payload", "_decode_payload", "_connect"))):
            _verify_snapshot(envelope, expected=manifest)
            return

        # The block reader checked the actual encrypted bytes against the verified
        # bucket commitments, and reconstructed the order from actual identities.
        # Include every other payload field (even preferences), and the complete
        # manifest including account, project grants, footer, revision and cursor.
        scope_key = _scope_key(manifest.scope)
        def proof_digest(*, actual_head=None):
            return b"CostFlow verified FLOW canonical v1:" + canonical_content_hash({
                "domain": ("costflow.local.checked-flow-head.v1" if actual_head is not None
                           else "costflow.local.verified-flow-canonical.v1"),
                "manifest": asdict(manifest),
                "metadata": actual_head if actual_head is not None else {k: v for k, v in payload.items() if k != "rows"},
                "actual_bucket_root": rows.bucket_index.root,
                "actual_order_hash": rows.order_hash,
            }).encode("ascii")

        digest = proof_digest(actual_head=head_digest)
        try:
            record = conn.execute(
                "SELECT protected_digest FROM verified_flow_content_checks WHERE scope_key=?",
                (scope_key,),
            ).fetchone()
            previous = self._protector.unprotect(record[0]) if record and isinstance(record[0], bytes) else None
        except (sqlite3.DatabaseError, OSError, ValueError, ReadCacheProtectionError):
            previous = None
        if previous == digest:
            return
        if head_digest is None or previous is None or previous != proof_digest():
            _verify_snapshot(envelope, expected=manifest)
        # A failed optional cache fill must never evict the verified snapshot.
        try:
            protected = self._protector.protect(digest)
            conn.execute("INSERT OR REPLACE INTO verified_flow_content_checks(scope_key,protected_digest) "
                         "VALUES (?,?)", (scope_key, protected))
        except (sqlite3.DatabaseError, OSError, ValueError, ReadCacheProtectionError):
            return

    def activate(self, envelope: SnapshotEnvelope) -> SnapshotEnvelope:
        _verify_snapshot(envelope, expected=envelope.manifest)
        return self._activate_verified_envelope(envelope)

    def load_page(
        self,
        scope: CloudScope,
        *,
        cursor: str,
        revision: str,
        logical_hash: str,
        event_sequence: int,
    ) -> SnapshotEnvelope | None:
        requested_page_key = _page_cache_key(
            scope,
            cursor=cursor,
            revision=revision,
            logical_hash=logical_hash,
            event_sequence=event_sequence,
        )
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT page_key,payload,content_hash,full_content_hash,total_count,logical_hash,"
                "state,presentation_contract_version,missing_requirements,authoritative_footer "
                "FROM verified_snapshot_pages WHERE page_key=?",
                (requested_page_key,),
            ).fetchone()
            if row is None and str(cursor).startswith("fq1."):
                row = conn.execute(
                    """SELECT page_key,payload,content_hash,full_content_hash,
                              total_count,logical_hash,state,
                              presentation_contract_version,missing_requirements,
                              authoritative_footer
                       FROM verified_snapshot_pages
                       WHERE scope_key=? AND cursor=? AND revision=? AND event_sequence=?
                       ORDER BY activated_at DESC LIMIT 1""",
                    (_scope_key(scope), cursor, revision, int(event_sequence)),
                ).fetchone()
            if row is None:
                return None

            stored_logical_hash = str(row["logical_hash"])
            manifest = SnapshotManifest(
                scope=scope,
                revision=str(revision),
                content_hash=str(row["content_hash"]),
                event_sequence=int(event_sequence),
                state=str(row["state"]),
                presentation_contract_version=str(row["presentation_contract_version"]),
                missing_requirements=_stored_missing_requirements(
                    row["missing_requirements"]
                ),
                total_count=int(row["total_count"]),
                full_content_hash=str(row["full_content_hash"]),
                logical_hash=stored_logical_hash,
                authoritative_footer=_stored_authoritative_footer(
                    row["authoritative_footer"]
                ),
            )
            try:
                payload = self._expand_page_payload(
                    conn,
                    payload=self._decode_payload(bytes(row["payload"])),
                    scope_key=_scope_key(scope),
                    revision=str(revision),
                    event_sequence=int(event_sequence),
                )
                envelope = SnapshotEnvelope(
                    manifest=manifest,
                    payload=payload,
                )
                _verify_snapshot(envelope, expected=manifest)
                paging = _validate_flow_page_identity(
                    envelope,
                    cursor=cursor,
                    logical_hash=stored_logical_hash,
                )
                if stored_logical_hash != str(logical_hash):
                    if not str(cursor).startswith("fq1.") or str(
                        paging.get("base_logical_hash") or ""
                    ) != str(logical_hash):
                        raise SnapshotVerificationError("cached FLOW query base is stale")
                return envelope
            except Exception:
                page_key = str(row["page_key"])
                conn.execute(
                    "DELETE FROM verified_snapshot_row_owners WHERE page_key=?",
                    (page_key,),
                )
                conn.execute("DELETE FROM verified_snapshot_pages WHERE page_key=?", (page_key,))
                return None

    def current_manifest(self, scope: CloudScope) -> SnapshotManifest | None:
        """Read active cache metadata without decrypting its business payload."""

        with self._lock, self._connect() as conn:
            row = conn.execute(
                """SELECT revision,content_hash,content_hash_schema,event_sequence,total_count,
                          full_content_hash,logical_hash,state,
                          presentation_contract_version,missing_requirements,
                          authoritative_footer
                   FROM verified_snapshots WHERE scope_key=?""",
                (_scope_key(scope),),
            ).fetchone()
        if row is None:
            return None
        return SnapshotManifest(
            scope=scope,
            revision=str(row["revision"]),
            content_hash=str(row["content_hash"]),
            content_hash_schema=str(row["content_hash_schema"]),
            event_sequence=int(row["event_sequence"]),
            state=str(row["state"]),
            presentation_contract_version=str(row["presentation_contract_version"]),
            missing_requirements=_stored_missing_requirements(row["missing_requirements"]),
            total_count=int(row["total_count"]),
            full_content_hash=str(row["full_content_hash"]),
            logical_hash=str(row["logical_hash"]),
            authoritative_footer=_stored_authoritative_footer(row["authoritative_footer"]),
        )

    def activate_page(self, envelope: SnapshotEnvelope) -> SnapshotEnvelope:
        from .flow_row_store import FlowRowStore

        manifest = envelope.manifest
        paging = _validate_flow_page_identity(
            envelope,
            cursor=str((envelope.payload.get("paging") or {}).get("cursor") or ""),
            logical_hash=str((envelope.payload.get("paging") or {}).get("logical_hash") or ""),
        )
        cursor = str(paging.get("cursor") or "")
        logical_hash = str(paging.get("logical_hash") or "")
        if isinstance(envelope.payload.get("rows"), FlowRowStore):
            if cursor or paging.get("has_more") or paging.get("next_cursor"):
                raise SnapshotVerificationError("FLOW block cache requires a complete snapshot")
            return self._activate_verified_envelope(envelope)
        page_key = _page_cache_key(
            manifest.scope,
            cursor=cursor,
            revision=manifest.revision,
            logical_hash=logical_hash,
            event_sequence=manifest.event_sequence,
        )
        with self._lock, self._connect() as conn:
            stored_payload = self._compact_page_payload(
                conn,
                payload=envelope.payload,
                page_key=page_key,
                scope_key=_scope_key(manifest.scope),
                revision=manifest.revision,
                event_sequence=manifest.event_sequence,
            )
            protected = self._protector.protect(_compressed_snapshot_payload(stored_payload))
            conn.execute(
                """INSERT OR REPLACE INTO verified_snapshot_pages(
                       page_key,scope_key,cursor,revision,logical_hash,
                       full_content_hash,total_count,event_sequence,state,
                       presentation_contract_version,missing_requirements,content_hash,
                       authoritative_footer,payload,activated_at
                   ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    page_key,
                    _scope_key(manifest.scope),
                    cursor,
                    manifest.revision,
                    logical_hash,
                    manifest.full_content_hash,
                    manifest.total_count,
                    manifest.event_sequence,
                    manifest.state,
                    manifest.presentation_contract_version,
                    _canonical_json(list(manifest.missing_requirements)),
                    manifest.content_hash,
                    _canonical_json(manifest.authoritative_footer),
                    protected,
                    time.time(),
                ),
            )
        return envelope

    def _compact_page_payload(
        self,
        conn: sqlite3.Connection,
        *,
        payload: Mapping[str, Any],
        page_key: str,
        scope_key: str,
        revision: str,
        event_sequence: int,
    ) -> dict[str, Any]:
        stored = dict(payload)
        rows = [dict(row) for row in payload.get("rows") or ()]
        row_order = [str(row.get("row_key") or "") for row in rows]
        if any(not row_key for row_key in row_order):
            raise SnapshotVerificationError("cached FLOW page row identity is missing")
        owned_rows = []
        for row, row_key in zip(rows, row_order, strict=True):
            conn.execute(
                """INSERT OR IGNORE INTO verified_snapshot_row_owners(
                       scope_key,revision,event_sequence,row_key,page_key
                   ) VALUES (?,?,?,?,?)""",
                (scope_key, revision, int(event_sequence), row_key, page_key),
            )
            owner = conn.execute(
                """SELECT page_key FROM verified_snapshot_row_owners
                   WHERE scope_key=? AND revision=? AND event_sequence=? AND row_key=?""",
                (scope_key, revision, int(event_sequence), row_key),
            ).fetchone()
            if owner is not None and str(owner["page_key"]) == page_key:
                owned_rows.append(row)
        stored["rows"] = owned_rows
        stored["_verified_row_order"] = row_order
        return stored

    def _expand_page_payload(
        self,
        conn: sqlite3.Connection,
        *,
        payload: Any,
        scope_key: str,
        revision: str,
        event_sequence: int,
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise SnapshotVerificationError("cached FLOW page payload is malformed")
        row_order = payload.get("_verified_row_order")
        if row_order is None:
            return dict(payload)
        if not isinstance(row_order, list) or any(not str(key) for key in row_order):
            raise SnapshotVerificationError("cached FLOW row references are malformed")
        resolved = {
            str(row.get("row_key") or ""): dict(row)
            for row in payload.get("rows") or ()
            if isinstance(row, Mapping) and str(row.get("row_key") or "")
        }
        missing = [str(key) for key in row_order if str(key) not in resolved]
        if missing:
            placeholders = ",".join("?" for _ in missing)
            owners = conn.execute(
                f"""SELECT row_key,page_key FROM verified_snapshot_row_owners
                    WHERE scope_key=? AND revision=? AND event_sequence=?
                      AND row_key IN ({placeholders})""",
                (scope_key, revision, int(event_sequence), *missing),
            ).fetchall()
            owner_keys = {str(row["page_key"]) for row in owners}
            for owner_key in owner_keys:
                owner = conn.execute(
                    "SELECT payload FROM verified_snapshot_pages WHERE page_key=?",
                    (owner_key,),
                ).fetchone()
                if owner is None:
                    continue
                owner_payload = self._decode_payload(bytes(owner["payload"]))
                if not isinstance(owner_payload, dict):
                    continue
                for raw in owner_payload.get("rows") or ():
                    if isinstance(raw, Mapping):
                        row_key = str(raw.get("row_key") or "")
                        if row_key in missing:
                            resolved[row_key] = dict(raw)
        if any(str(key) not in resolved for key in row_order):
            raise SnapshotVerificationError("cached FLOW row reference is unavailable")
        expanded = dict(payload)
        expanded.pop("_verified_row_order", None)
        expanded["rows"] = [resolved[str(key)] for key in row_order]
        return expanded

    def activate_flow_delta(
        self,
        *,
        base_manifest: SnapshotManifest,
        manifest: SnapshotManifest,
        changed_rows: Mapping[str, Mapping[str, Any]],
        authoritative_footer: Mapping[str, Any],
    ) -> None:
        """Persist only revision metadata and changed verified FLOW rows."""

        _validate_manifest(base_manifest)
        _validate_manifest(manifest)
        if (
            base_manifest.scope != manifest.scope
            or manifest.scope.view_key != "flow"
            or manifest.total_count != base_manifest.total_count
            or not changed_rows
        ):
            raise SnapshotVerificationError("incremental FLOW cache identity is invalid")
        clean_rows = {
            str(row_key): dict(row)
            for row_key, row in changed_rows.items()
            if str(row_key) and isinstance(row, Mapping)
        }
        if len(clean_rows) != len(changed_rows):
            raise SnapshotVerificationError("incremental FLOW cache rows are malformed")
        if not isinstance(authoritative_footer, Mapping):
            raise SnapshotVerificationError("incremental FLOW footer is missing")
        encoded = _compressed_snapshot_payload(
            {
                "rows": clean_rows,
                "authoritative_footer": dict(authoritative_footer),
            }
        )
        protected = self._protector.protect(encoded)
        with self._lock, self._connect() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO verified_snapshot_deltas(
                       scope_key,base_cache_key,base_revision,base_event_sequence,
                       base_total_count,base_full_content_hash,revision,content_hash,
                       event_sequence,total_count,full_content_hash,logical_hash,
                       next_cursor,payload,activated_at
                   ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    _scope_key(manifest.scope),
                    _cache_key(base_manifest),
                    base_manifest.revision,
                    base_manifest.event_sequence,
                    base_manifest.total_count,
                    base_manifest.full_content_hash,
                    manifest.revision,
                    manifest.content_hash,
                    manifest.event_sequence,
                    manifest.total_count,
                    manifest.full_content_hash,
                    manifest.logical_hash,
                    manifest.next_cursor,
                    protected,
                    time.time(),
                ),
            )

    def load_flow_delta_page(self, manifest: SnapshotManifest) -> SnapshotEnvelope | None:
        """Rebuild only the cached first page from a protected complete base plus delta."""

        loaded = self._load_flow_delta(manifest, first_page=True)
        if loaded is None:
            return None
        base_payload, changed_rows, authoritative_footer = loaded
        rows = list(base_payload.get("rows") or ())
        if len(rows) != min(_FLOW_PAGE_LIMIT, manifest.total_count):
            return None
        changed_keys = set(changed_rows)
        if not changed_keys:
            return None
        first_rows = [dict(row) for row in rows[:_FLOW_PAGE_LIMIT]]
        for index, row in enumerate(first_rows):
            replacement = changed_rows.get(str(row.get("row_key") or ""))
            if replacement is not None:
                first_rows[index] = dict(replacement)
        payload = self._flow_delta_payload(
            base_payload,
            manifest=manifest,
            rows=first_rows,
            complete=False,
            authoritative_footer=authoritative_footer,
        )
        if canonical_snapshot_content_hash(payload) != manifest.content_hash:
            return None
        return SnapshotEnvelope(manifest=manifest, payload=payload)

    def load_complete_flow_delta(self, manifest: SnapshotManifest) -> SnapshotEnvelope | None:
        """Materialize a complete cached FLOW only for an explicit complete-data action."""
        if manifest.content_hash_schema == "flow_bucket_root.v1":
            # Root candidates live in the verified block store; this table is
            # the legacy flat-checksum delta format and cannot certify them.
            return None

        loaded = self._load_flow_delta(manifest)
        if loaded is None:
            return None
        base_payload, changed_rows, authoritative_footer = loaded
        rows = [dict(row) for row in base_payload.get("rows") or ()]
        positions = {str(row.get("row_key") or ""): index for index, row in enumerate(rows)}
        if len(rows) != manifest.total_count or not set(changed_rows).issubset(positions):
            return None
        for row_key, row in changed_rows.items():
            rows[positions[row_key]] = dict(row)
        if canonical_flow_content_hash(rows) != manifest.full_content_hash:
            return None
        payload = self._flow_delta_payload(
            base_payload,
            manifest=manifest,
            rows=rows,
            complete=True,
            authoritative_footer=authoritative_footer,
        )
        merged_manifest = replace(
            manifest,
            content_hash=canonical_snapshot_content_hash(payload),
            next_cursor="",
        )
        return SnapshotEnvelope(manifest=merged_manifest, payload=payload)

    def _load_flow_delta(
        self,
        manifest: SnapshotManifest,
        *,
        first_page: bool = False,
    ) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, Any]] | None:
        if manifest.scope.view_key != "flow":
            return None
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN")
            row = conn.execute(
                """SELECT base_cache_key,base_revision,base_event_sequence,
                          base_total_count,base_full_content_hash,revision,
                          content_hash,event_sequence,total_count,full_content_hash,
                          logical_hash,next_cursor,payload
                   FROM verified_snapshot_deltas WHERE scope_key=?""",
                (_scope_key(manifest.scope),),
            ).fetchone()
            if row is None or (
                str(row["revision"]) != manifest.revision
                or int(row["event_sequence"]) != manifest.event_sequence
                or int(row["total_count"]) != manifest.total_count
                or str(row["full_content_hash"]) != manifest.full_content_hash
                or str(row["logical_hash"]) != manifest.logical_hash
                or str(row["next_cursor"]) != manifest.next_cursor
            ):
                return None
            if first_page:
                base = conn.execute(
                    """SELECT payload,revision,event_sequence,total_count,full_content_hash
                       FROM verified_snapshot_pages
                       WHERE scope_key=? AND cursor='' AND revision=?
                         AND event_sequence=? AND full_content_hash=?""",
                    (
                        _scope_key(manifest.scope),
                        str(row["base_revision"]),
                        int(row["base_event_sequence"]),
                        str(row["base_full_content_hash"]),
                    ),
                ).fetchone()
            else:
                base = conn.execute(
                    """SELECT payload,revision,event_sequence,total_count,full_content_hash
                       FROM verified_snapshots WHERE cache_key=?""",
                    (str(row["base_cache_key"]),),
                ).fetchone()
            if base is None or (
                str(base["revision"]) != str(row["base_revision"])
                or int(base["event_sequence"]) != int(row["base_event_sequence"])
                or int(base["total_count"]) != int(row["base_total_count"])
                or str(base["full_content_hash"]) != str(row["base_full_content_hash"])
            ):
                return None
            try:
                base_payload = self._decode_stored_payload(conn, bytes(base["payload"]), _scope_key(manifest.scope))
                if first_page:
                    base_payload = self._expand_page_payload(
                        conn,
                        payload=base_payload,
                        scope_key=_scope_key(manifest.scope),
                        revision=str(row["base_revision"]),
                        event_sequence=int(row["base_event_sequence"]),
                    )
                delta_payload = self._decode_payload(bytes(row["payload"]))
            except Exception:
                return None
        if not isinstance(base_payload, dict) or not bool(base_payload.get("complete")):
            return None
        raw_changed = delta_payload.get("rows") if isinstance(delta_payload, dict) else None
        if not isinstance(raw_changed, dict):
            return None
        changed = {
            str(row_key): dict(value)
            for row_key, value in raw_changed.items()
            if str(row_key) and isinstance(value, dict)
        }
        authoritative_footer = delta_payload.get("authoritative_footer")
        if not isinstance(authoritative_footer, dict):
            return None
        return base_payload, changed, dict(authoritative_footer)

    @staticmethod
    def _flow_delta_payload(
        base_payload: Mapping[str, Any],
        *,
        manifest: SnapshotManifest,
        rows: list[dict[str, Any]],
        complete: bool,
        authoritative_footer: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = dict(base_payload)
        payload.pop("incremental_rows", None)
        payload["rows"] = rows
        payload["complete"] = True
        payload["projection_revision"] = manifest.revision
        presentation = dict(payload.get("presentation") or {})
        metadata = dict(presentation.get("metadata") or {})
        metadata.update(
            {
                "base_logical_hash": manifest.logical_hash,
                "base_total_count": manifest.total_count,
                "full_content_hash": manifest.full_content_hash,
                "query_hash": "",
                "result_content_hash": manifest.full_content_hash,
            }
        )
        if authoritative_footer is not None:
            metadata["authoritative_footer"] = dict(authoritative_footer)
        presentation["metadata"] = metadata
        payload["presentation"] = presentation
        payload["paging"] = {
            **dict(payload.get("paging") or {}),
            "cursor": "",
            "next_cursor": "" if complete else manifest.next_cursor,
            "has_more": False if complete else bool(manifest.next_cursor),
            "page_count": len(rows),
            "total_count": manifest.total_count,
            "base_total_count": manifest.total_count,
            "logical_hash": manifest.logical_hash,
            "base_logical_hash": manifest.logical_hash,
            "query_hash": "",
            "full_content_hash": manifest.full_content_hash,
            "result_content_hash": manifest.full_content_hash,
        }
        return payload

    def load_complete_flow(self, manifest: SnapshotManifest) -> SnapshotEnvelope | None:
        if manifest.content_hash_schema == "flow_bucket_root.v1":
            return self.load(manifest)
        """Assemble an exact verified cursor chain only when its full hash closes."""

        if manifest.scope.view_key != "flow":
            return None
        current = self.load_current(manifest.scope)
        if (
            current is not None
            and current.manifest.revision == manifest.revision
            and current.manifest.event_sequence == manifest.event_sequence
            and current.manifest.total_count == manifest.total_count
            and current.manifest.full_content_hash == manifest.full_content_hash
            and bool(current.payload.get("complete"))
        ):
            rows = list(current.payload.get("rows") or ())
            if (
                len(rows) == manifest.total_count
                and len({str(row.get("row_key") or "") for row in rows}) == len(rows)
                and canonical_flow_content_hash(rows) == manifest.full_content_hash
            ):
                if current.manifest.logical_hash == manifest.logical_hash:
                    return current
                payload = self._flow_delta_payload(
                    current.payload,
                    manifest=manifest,
                    rows=rows,
                    complete=True,
                )
                return SnapshotEnvelope(
                    manifest=replace(
                        manifest,
                        content_hash=canonical_snapshot_content_hash(payload),
                        next_cursor="",
                    ),
                    payload=payload,
                )
        first = self.load(manifest)
        if first is None:
            first = self.load_page(
                manifest.scope,
                cursor="",
                revision=manifest.revision,
                logical_hash=manifest.logical_hash,
                event_sequence=manifest.event_sequence,
            )
        if first is None:
            return None
        pages = [first]
        paging = _validate_flow_page_identity(first, cursor="", logical_hash=manifest.logical_hash)
        cursor = str(paging.get("next_cursor") or "")
        seen_cursors = {""}
        while cursor:
            if cursor in seen_cursors:
                return None
            seen_cursors.add(cursor)
            page = self.load_page(
                manifest.scope,
                cursor=cursor,
                revision=manifest.revision,
                logical_hash=manifest.logical_hash,
                event_sequence=manifest.event_sequence,
            )
            if page is None:
                return None
            pages.append(page)
            page_paging = _validate_flow_page_identity(
                page,
                cursor=cursor,
                logical_hash=manifest.logical_hash,
            )
            cursor = str(page_paging.get("next_cursor") or "")
        rows: list[dict[str, Any]] = []
        seen_rows: set[str] = set()
        for page in pages:
            for raw in page.payload.get("rows") or ():
                row = dict(raw)
                row_key = str(row.get("row_key") or "")
                if not row_key or row_key in seen_rows:
                    return None
                seen_rows.add(row_key)
                rows.append(row)
        if len(rows) != manifest.total_count:
            return None
        if canonical_flow_content_hash(rows) != manifest.full_content_hash:
            return None
        payload = dict(first.payload)
        payload["rows"] = rows
        payload["complete"] = True
        payload["paging"] = {
            **dict(payload.get("paging") or {}),
            "cursor": "",
            "next_cursor": "",
            "has_more": False,
            "page_count": len(rows),
            "total_count": len(rows),
            "full_content_hash": manifest.full_content_hash,
            "result_content_hash": manifest.full_content_hash,
        }
        merged_manifest = replace(
            manifest,
            content_hash=canonical_snapshot_content_hash(payload),
            next_cursor="",
        )
        return self._activate_verified_envelope(
            SnapshotEnvelope(manifest=merged_manifest, payload=payload)
        )

    def commit_project_candidate(self, envelope: SnapshotEnvelope, *, base: SnapshotEnvelope) -> SnapshotEnvelope:
        """Commit a verified scalar successor only against its active disk base."""
        from .project_fact_store import ProjectFactStore

        before, after = base.payload, envelope.payload
        if (not isinstance(before, ProjectFactStore) or not isinstance(after, ProjectFactStore)
                or envelope.manifest.scope != base.manifest.scope
                or envelope.manifest.content_hash_schema != "project_bucket_root.v2"
                or after.publication_revision != before.publication_revision
                or after.delta_sequence != before.delta_sequence + 1
                or envelope.manifest.event_sequence <= base.manifest.event_sequence):
            raise SnapshotVerificationError("project candidate lacks a consecutive verified base")
        _verify_snapshot(envelope, expected=envelope.manifest)
        return self._activate_verified_envelope(envelope, expected_project_base=base)

    def commit_flow_candidate(self, envelope: SnapshotEnvelope, *, base: SnapshotEnvelope) -> SnapshotEnvelope:
        """Persist a verified FLOW successor using only changed encrypted buckets."""
        if (envelope.manifest.scope != base.manifest.scope
                or envelope.manifest.content_hash_schema != "flow_bucket_root.v1"
                or base.manifest.content_hash_schema != "flow_bucket_root.v1"
                or envelope.manifest.event_sequence <= base.manifest.event_sequence):
            raise SnapshotVerificationError("FLOW candidate lacks a consecutive verified base")
        return self._activate_verified_envelope(envelope, expected_flow_base_root=base.manifest.content_hash,
                                               expected_flow_base=base)

    def advance_metadata_cursor(self, envelope: SnapshotEnvelope, *, sequence: int) -> SnapshotEnvelope:
        """Retain verified content when the caller consumed a metadata-only event."""
        if type(sequence) is not int or sequence <= envelope.manifest.event_sequence:
            raise SnapshotVerificationError("metadata cursor must advance its verified base")
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            changed = conn.execute(
                "UPDATE verified_snapshots SET event_sequence=? WHERE cache_key=? AND scope_key=? AND event_sequence=?",
                (sequence, _cache_key(envelope.manifest), _scope_key(envelope.manifest.scope),
                 envelope.manifest.event_sequence))
            if changed.rowcount != 1:
                raise SnapshotVerificationError("metadata cache base changed before commit")
        return replace(envelope, manifest=replace(envelope.manifest, event_sequence=sequence))

    def _activate_verified_envelope(self, envelope: SnapshotEnvelope, *, expected_flow_base_root=None, expected_project_base=None, expected_flow_base=None, if_current=_UNCONDITIONAL_WRITE) -> SnapshotEnvelope:
        """Persist an envelope already verified and validated by ``HttpCloudRuntime``."""
        if (envelope.manifest.content_hash_schema == "flow_bucket_root.v1" or
                envelope.manifest.content_hash_schema == "project_bucket_root.v2" and if_current is not _UNCONDITIONAL_WRITE):
            _verify_snapshot(envelope, expected=envelope.manifest)
        elif envelope.manifest.content_hash_schema != "snapshot_canonical.v1" and expected_project_base is None:
            raise SnapshotVerificationError("project root cache persistence is not yet supported without its verified base")
        if (envelope.manifest.scope.view_key == "project_facts"
                and envelope.payload.get("schema_version") == "project_facts.v3"
                and "bucket_manifest" in envelope.payload):
            from .project_fact_store import ProjectFactStore

            if not isinstance(envelope.payload, ProjectFactStore):
                envelope = replace(envelope, payload=ProjectFactStore(envelope.payload))
        manifest = envelope.manifest
        cache_key = _cache_key(manifest)
        scope_key = _scope_key(manifest.scope)
        from .flow_block_cache import REFERENCE, clear, write
        from .flow_row_store import FlowRowStore
        from .project_block_cache import clear as clear_project
        from .project_block_cache import write as write_project
        from .project_bucket_hash import ProjectBucketIndex
        from .project_fact_store import ProjectFactStore

        block_store = isinstance(envelope.payload.get("rows"), FlowRowStore)
        project_store = (isinstance(envelope.payload, ProjectFactStore)
                         and envelope.payload.bucket_index.schema == ProjectBucketIndex.schema)
        protected = None if block_store or project_store else self._protector.protect(_compressed_snapshot_payload(envelope.payload))
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if if_current is not _UNCONDITIONAL_WRITE:
                row = conn.execute("SELECT cache_key,event_sequence FROM verified_snapshots WHERE scope_key=?",
                                   (scope_key,)).fetchone()
                previous = tuple(row) if row is not None else None
                expected = (_cache_key(if_current), if_current.event_sequence) if if_current is not None else None
                if previous != expected:
                    raise SnapshotVerificationError("local publication changed during incremental read")
            if project_store:
                previous = None
                if expected_project_base is not None:
                    current = conn.execute("SELECT cache_key,payload,event_sequence FROM verified_snapshots WHERE scope_key=?",
                                           (scope_key,)).fetchone()
                    previous = self._decode_payload(bytes(current["payload"])).get("_verified_project_blocks_v1") if current else None
                    base_manifest, base_store = expected_project_base.manifest, expected_project_base.payload
                    if (current is None or current["cache_key"] != _cache_key(base_manifest)
                            or current["event_sequence"] != base_manifest.event_sequence or not previous
                            or previous.get("publication_revision") != base_store.publication_revision
                            or previous.get("delta_sequence") != base_store.delta_sequence
                            or previous.get("manifest", {}).get("root") != base_store.bucket_index.root):
                        raise SnapshotVerificationError("project cache base changed before commit")
                head = write_project(conn, scope_key, envelope.payload,
                    lambda value: self._protector.protect(_compressed_snapshot_payload(value)), previous=previous)
                stub = {"_verified_project_blocks_v1": head}
                if "preferences" in envelope.payload:
                    stub["preferences"] = envelope.payload["preferences"]
                protected = self._protector.protect(_compressed_snapshot_payload(stub))
            else:
                clear_project(conn, scope_key)
            if not block_store:
                if expected_flow_base_root is not None:
                    raise SnapshotVerificationError("FLOW delta commit requires a verified row store")
                clear(conn, scope_key)
            if block_store:
                previous = None
                if expected_flow_base_root is not None:
                    current = conn.execute("SELECT payload,cache_key,event_sequence FROM verified_snapshots WHERE scope_key=?", (scope_key,)).fetchone()
                    previous = self._decode_payload(bytes(current["payload"])).get(REFERENCE) if current else None
                    if not previous or previous.get("manifest", {}).get("root") != expected_flow_base_root:
                        raise SnapshotVerificationError("FLOW cache base root changed before commit")
                    if expected_flow_base is not None and (
                            current["cache_key"] != _cache_key(expected_flow_base.manifest)
                            or current["event_sequence"] != expected_flow_base.manifest.event_sequence):
                        raise SnapshotVerificationError("FLOW cache event base changed before commit")
                elif if_current is not _UNCONDITIONAL_WRITE and if_current is not None:
                    if if_current.content_hash_schema == "flow_bucket_root.v1":
                        current = conn.execute("SELECT payload FROM verified_snapshots WHERE scope_key=?", (scope_key,)).fetchone()
                        previous = self._decode_payload(bytes(current["payload"])).get(REFERENCE)
                        if not previous or previous.get("manifest", {}).get("root") != if_current.content_hash:
                            raise SnapshotVerificationError("FLOW incremental read base root differs")
                stub = write(conn, scope_key, envelope.payload,
                    lambda value: self._protector.protect(_compressed_snapshot_payload(value)), previous=previous)
                protected = self._protector.protect(_compressed_snapshot_payload(stub))
            conn.execute(
                """
                INSERT OR REPLACE INTO verified_snapshots(
                    cache_key, scope_key, revision, content_hash, content_hash_schema,
                    event_sequence,state,presentation_contract_version,
                    missing_requirements,total_count,full_content_hash,logical_hash,
                    authoritative_footer,payload, activated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cache_key,
                    scope_key,
                    manifest.revision,
                    manifest.content_hash,
                    manifest.content_hash_schema,
                    manifest.event_sequence,
                    manifest.state,
                    manifest.presentation_contract_version,
                    _canonical_json(list(manifest.missing_requirements)),
                    manifest.total_count,
                    manifest.full_content_hash,
                    manifest.logical_hash,
                    _canonical_json(manifest.authoritative_footer),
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

    def _validated_flow_view(self, envelope, grants, validate, *, head_digest=None):
        """Restore the result of validation for an identical, freshly authenticated block set."""
        from dataclasses import fields

        from .cloud_view_authority import ValidatedViewSnapshot
        from .flow_row_store import FlowRowStore, _PagedFlowRows

        payload = envelope.payload
        rows = payload["rows"]
        if type(rows) not in (FlowRowStore, _PagedFlowRows):
            return validate()
        manifest = envelope.manifest
        scope = manifest.scope
        scope_key = _scope_key(scope)
        # Changes to the validator semantics require a new cache schema. The
        # current permission grant and every non-row field (including the
        # normally independent preferences and financial footer) participate.
        def validation_binding(actual_head):
            return canonical_content_hash({
                "schema": ("costflow.local.checked-flow-view.v1" if actual_head is None
                           else "costflow.local.checked-flow-view-head.v1"),
                "contract": presentation_contract_payload("flow", manifest.presentation_contract_version),
                "derivation": DISPLAY_DERIVATION_VERSION,
                "fields": FLOW_CANONICAL_CONTENT_FIELDS,
                "manifest": asdict(manifest), "grants": grants,
                "metadata": actual_head if actual_head is not None else {k: v for k, v in payload.items() if k != "rows"},
                "actual_root": rows.bucket_index.root, "actual_order": rows.order_hash,
            })

        binding = validation_binding(head_digest)
        restored = None
        containers = {"scope", "rows", "payload", "presentation", "preferences", "source_manifest"}
        scalar_fields = {field.name for field in fields(ValidatedViewSnapshot)} - containers
        try:
            with self._connect() as conn:
                record = conn.execute("SELECT payload FROM flow_validated_views WHERE scope_key=?",
                                      (scope_key,)).fetchone()
            if record:
                saved_binding, scalars = json.loads(self._protector.unprotect(record[0]))
                if (isinstance(scalars, dict) and scalars.keys() == scalar_fields
                        and (saved_binding == binding or head_digest is not None and saved_binding == validation_binding(None))):
                    scalars["missing_requirements"] = tuple(scalars["missing_requirements"])
                    restored = ValidatedViewSnapshot(
                        scope=scope, rows=rows, payload=dict(payload), presentation=dict(payload["presentation"]),
                        preferences=dict(payload["preferences"]["preferences"]), source_manifest=None, **scalars,
                    )
                    if saved_binding == binding:
                        return restored
        except (sqlite3.Error, ValueError, TypeError, OSError, ReadCacheProtectionError):
            pass
        view = restored if restored is not None else validate()
        if view.rows is rows:
            scalars = {key: getattr(view, key) for key in scalar_fields}
            try:
                packed = self._protector.protect(json.dumps([binding, scalars]).encode("utf-8"))
                with self._connect() as conn:
                    conn.execute("INSERT OR REPLACE INTO flow_validated_views VALUES (?,?)", (scope_key, packed))
            except (sqlite3.Error, OSError, ReadCacheProtectionError):
                pass
        return view

    def _read_grouped_flow_projection(self, scope):
        """Read a single scoped display generation while verifying the facts."""
        from concurrent.futures import ThreadPoolExecutor

        from .flow_search_projection import PreparedFlowLayout

        scope_key = _scope_key(scope)
        try:
            with self._connect() as conn:
                record = conn.execute("SELECT l.binding,l.payload,s.total_count FROM flow_display_layout l "
                                      "JOIN verified_snapshots s ON s.scope_key=l.scope_key WHERE l.scope_key=?",
                                      (scope_key,)).fetchone()
            if record is None:
                return None
            binding, payload, count = record
            identity, layout = self._decode_payload(payload)
            if identity != [1, scope_key, binding]:
                return None
            columns = self.read_flow_display_columns(scope, binding, first_viewport=True)
            if columns is None:
                return None
            read, names = columns
            if not {"head", "style", "search"} <= names:
                return None
            fields = [name for name in ("search", "head", "style", "viewport") if name in names]
            with ThreadPoolExecutor(max_workers=3, thread_name_prefix="flow-display") as pool:
                grouping = pool.submit(PreparedFlowLayout, layout, count)
                decoded = dict(zip(fields, pool.map(read, fields), strict=True))

            def read_field(name):
                return decoded.pop(name) if name in decoded else read(name)

            return binding, grouping.result(), (read_field, names)
        except (sqlite3.Error, OSError, TypeError, ValueError, KeyError, zlib.error, ReadCacheProtectionError):
            return None

    def read_flow_display_columns(self, scope, binding, *, first_viewport=False):
        """Pin a scoped digest directory and verify the actual bytes used by the view."""
        scope_key = _scope_key(scope)
        try:
            with self._connect() as conn:
                conn.execute("PRAGMA mmap_size=268435456")
                conn.execute("BEGIN")
                record = conn.execute("SELECT payload FROM flow_display_columns WHERE scope_key=? AND field='' "
                                      "AND binding=?", (scope_key, binding)).fetchone()
                if record is None:
                    return None
                identity, digests = self._decode_payload(bytes(record[0]))
                if identity != ["flow.columns.v4", scope_key, binding] or not isinstance(digests, dict):
                    return None
                blobs = {}
                query = "SELECT field,payload FROM flow_display_columns WHERE scope_key=? AND field<>''"
                if first_viewport:
                    # Query and geometry are complete at publication. The other cell
                    # vectors have independently verified business facts as their fallback.
                    query += " AND field IN ('head','style','viewport','raw/row_kind','raw/ledger_comparison')"
                for name, data in conn.execute(query, (scope_key,)):
                    if hashlib.sha256(data).hexdigest() != digests.get(name):
                        return None
                    blobs[name] = data
                if not {"head", "style"} <= blobs.keys() or (not first_viewport and blobs.keys() != digests.keys()):
                    return None
                if first_viewport and "viewport" in digests and "viewport" not in blobs:
                    return None
        except (sqlite3.Error, ValueError, TypeError, KeyError, OSError, ReadCacheProtectionError, zlib.error) as exc:
            logging.getLogger(__name__).warning("FLOW display columns rejected (%s)", type(exc).__name__)
            return None

        def read(name):
            if name == "search":
                return self._read_packed_flow_search(scope_key, binding, record[0], blobs.get(name), digests[name])
            data = blobs.get(name)
            if data is None:
                # The digest is from the authenticated directory pinned on this open.
                # A new generation can reuse a field only if its actual bytes match.
                try:
                    with self._connect() as conn:
                        conn.execute("BEGIN")
                        field = conn.execute("SELECT payload FROM flow_display_columns WHERE scope_key=? AND field=?",
                                             (scope_key, name)).fetchone()
                        if field is None or hashlib.sha256(field[0]).hexdigest() != digests[name]:
                            retired = conn.execute("DELETE FROM flow_display_columns WHERE scope_key=? AND field='' "
                                                   "AND binding=? AND payload=?", (scope_key, binding, record[0]))
                            if retired.rowcount:
                                logging.getLogger(__name__).warning("FLOW display column invalidated; using verified facts")
                            return None
                        data = field[0]
                except sqlite3.Error as exc:
                    logging.getLogger(__name__).warning("FLOW display column unavailable (%s); using verified facts",
                                                        type(exc).__name__)
                    return None
            def decode_column(blob):
                header, value = self._decode_payload(blob)
                if header != ["flow.column.v4", scope_key, name]:
                    raise ValueError("FLOW display column binding changed")
                return value

            if first_viewport and name == "head" and len(data) >= 262144:
                from .flow_prepared_metadata import read_display_head

                return read_display_head(self, scope_key, digests[name], data, decode_column)
            value = decode_column(data)
            if name == "style":
                from .flow_ready_grid import compact_legacy_editor_styles

                compact = compact_legacy_editor_styles(value)
                if compact is not None:
                    self._compact_flow_style(scope_key, binding, record[0], digests, blobs[name], compact)
                    return compact
            return value

        return read, digests.keys()

    def _read_packed_flow_search(self, scope_key, binding, previous_head, original, digest):
        prefix = ("flow.search.utf8.v1/" + scope_key + "\n").encode("ascii")
        try:
            from compression import zstd
        except ImportError:  # Older Python runtimes still use the original protected column.
            zstd = None

        # The authenticated directory pins the source ciphertext for this scope.
        # The protected derivative binds that exact source to a verified frame.
        source_id = b"CostFlow search frame v3\0" + scope_key.encode("ascii") + bytes.fromhex(digest)
        if zstd is not None:
            try:
                from .flow_cache_frame import open_frame

                with self._connect() as conn:
                    row = conn.execute("SELECT payload FROM flow_display_fast_search "
                                       "WHERE scope_key=? AND source_digest=?", (scope_key, digest)).fetchone()
                if row is not None:
                    frame = open_frame(row[0], source_id, self._protector)
                    return zstd.decompress(frame)
            except (ImportError, sqlite3.Error, ReadCacheProtectionError, zstd.ZstdError, ValueError, OSError):
                pass

        if original is None:
            with self._connect() as conn:
                row = conn.execute("SELECT payload FROM flow_display_columns WHERE scope_key=? AND field='search'",
                                   (scope_key,)).fetchone()
            if row is None or hashlib.sha256(row[0]).hexdigest() != digest:
                raise ValueError("FLOW query recovery column changed")
            original = row[0]
        encoded = self._protector.unprotect(original)
        if not encoded.startswith(_SNAPSHOT_CACHE_ZLIB_PREFIX):
            raise ValueError("FLOW query encoding changed")
        data = zlib.decompress(encoded[len(_SNAPSHOT_CACHE_ZLIB_PREFIX):])
        if not data.startswith(prefix):
            raise ValueError("FLOW query column binding changed")
        query = data[len(prefix):]
        if zstd is not None and len(original) >= 262144:
            try:
                frame = zstd.compress(query, level=8)
                if zstd.decompress(frame) != query:
                    raise ValueError("FLOW query frame differs from verified source")
                from .flow_cache_frame import protect_frame

                packed = protect_frame(frame, source_id, self._protector)
                with self._connect() as conn:
                    conn.execute(
                        "INSERT OR REPLACE INTO flow_display_fast_search "
                        "SELECT ?,?,? WHERE EXISTS (SELECT 1 FROM flow_display_columns "
                        "WHERE scope_key=? AND field='' AND binding=? AND payload=?)",
                        (scope_key, digest, packed, scope_key, binding, previous_head),
                    )
            except (ImportError, sqlite3.Error, ReadCacheProtectionError, zstd.ZstdError, ValueError, OSError):
                pass
        return query

    def _compact_flow_style(self, scope_key, binding, previous_head, digests, previous_style, style):
        """Replace just the verified style column within its original display generation."""
        try:
            raw = json.dumps([["flow.column.v4", scope_key, "style"], style], ensure_ascii=False,
                             allow_nan=False, separators=(",", ":")).encode()
            blob = self._protector.protect(_SNAPSHOT_CACHE_ZLIB_PREFIX + zlib.compress(raw, 1))
            updated = dict(digests, style=hashlib.sha256(blob).hexdigest())
            head = self._protector.protect(_compressed_snapshot_payload([["flow.columns.v4", scope_key, binding], updated]))
            with self._lock, self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                current = conn.execute("SELECT payload FROM flow_display_columns WHERE scope_key=? AND field='' "
                                       "AND binding=?", (scope_key, binding)).fetchone()
                if current is None or current[0] != previous_head:
                    return
                written = conn.execute("UPDATE flow_display_columns SET binding=?,payload=? WHERE scope_key=? "
                                       "AND field='style' AND payload=?",
                                       (hashlib.sha256(raw).hexdigest(), blob, scope_key, previous_style))
                if written.rowcount:
                    conn.execute("UPDATE flow_display_columns SET payload=? WHERE scope_key=? AND field=''",
                                 (head, scope_key))
        except (sqlite3.Error, OSError, ReadCacheProtectionError):
            pass  # The pinned, verified representation can still serve this open.

    def write_flow_display_columns(self, scope, binding, columns, *, revision, content_hash):
        scope_key = _scope_key(scope)
        try:
            # Generate and protect each column outside the database writer lock.
            # The authenticated head binds every actual ciphertext to the verified
            # display. Identical columns may retain their previous encrypted bytes.
            with self._connect() as conn:
                previous = {name: value for name, value in conn.execute(
                    "SELECT field,binding FROM flow_display_columns WHERE scope_key=? AND field<>''", (scope_key,))}
            changed, hashes, verified_blobs = {}, {}, {}
            for name, column in columns:
                if name == "search":
                    raw = ("flow.search.utf8.v1/" + scope_key + "\n").encode("ascii") + column
                else:
                    raw = json.dumps([["flow.column.v4", scope_key, name], column], ensure_ascii=False,
                                     allow_nan=False, separators=(",", ":")).encode()
                digest = hashlib.sha256(raw).hexdigest()
                hashes[name] = digest
                if previous.get(name) == digest:
                    with self._connect() as conn:
                        saved = conn.execute("SELECT payload FROM flow_display_columns WHERE scope_key=? AND field=?",
                                             (scope_key, name)).fetchone()
                    if saved is not None:
                        try:
                            encoded = self._protector.unprotect(saved[0])
                            if (encoded.startswith(_SNAPSHOT_CACHE_ZLIB_PREFIX)
                                    and zlib.decompress(encoded[len(_SNAPSHOT_CACHE_ZLIB_PREFIX):]) == raw):
                                verified_blobs[name] = hashlib.sha256(saved[0]).hexdigest()
                                continue
                        except (ValueError, OSError, ReadCacheProtectionError, zlib.error):
                            pass
                changed[name] = self._protector.protect(_SNAPSHOT_CACHE_ZLIB_PREFIX + zlib.compress(raw, 1))
                verified_blobs[name] = hashlib.sha256(changed[name]).hexdigest()
            with self._lock, self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                head = conn.execute("SELECT revision,content_hash FROM verified_snapshots WHERE scope_key=?",
                                    (scope_key,)).fetchone()
                if head is None or tuple(head) != (str(revision), content_hash):
                    return
                current = {name: value for name, value in conn.execute(
                    "SELECT field,binding FROM flow_display_columns WHERE scope_key=? AND field<>''", (scope_key,))}
                if previous != current:
                    return
                for name, data in changed.items():
                    conn.execute("INSERT OR REPLACE INTO flow_display_columns VALUES (?,?,?,?)",
                                 (scope_key, name, hashes[name], data))
                for name in previous.keys() - hashes.keys():
                    conn.execute("DELETE FROM flow_display_columns WHERE scope_key=? AND field=?", (scope_key, name))
                digests = {name: hashlib.sha256(data).hexdigest() for name, data in conn.execute(
                    "SELECT field,payload FROM flow_display_columns WHERE scope_key=? AND field<>''", (scope_key,))}
                if digests != verified_blobs:
                    raise ValueError("FLOW display columns changed during preparation")
                raw = json.dumps([["flow.columns.v4", scope_key, binding], digests], separators=(",", ":")).encode()
                conn.execute("INSERT OR REPLACE INTO flow_display_columns VALUES (?,?,?,?)",
                             (scope_key, "", binding, self._protector.protect(raw)))
        except (sqlite3.Error, OSError, ValueError, TypeError, ReadCacheProtectionError) as exc:
            logging.getLogger(__name__).warning("FLOW display cache write failed (%s)", type(exc).__name__)

    def read_flow_layout(self, scope, binding):
        """Read the grouped row order and totals independently of the business rows."""
        try:
            with self._connect() as conn:
                record = conn.execute("SELECT payload FROM flow_display_layout WHERE scope_key=? AND binding=?",
                                      (_scope_key(scope), binding)).fetchone()
            if record is not None:
                identity, groups = self._decode_payload(bytes(record[0]))
                if identity == [1, _scope_key(scope), binding]:
                    return groups
        except (sqlite3.Error, OSError, ValueError, TypeError, ReadCacheProtectionError, zlib.error) as exc:
            logging.getLogger(__name__).warning("FLOW layout cache read failed (%s)", type(exc).__name__)
        return None

    def write_flow_layout(self, scope, binding, groups, *, revision, content_hash):
        scope_key = _scope_key(scope)
        try:
            raw = json.dumps([[1, scope_key, binding], groups], ensure_ascii=False, separators=(",", ":")).encode()
            protected = self._protector.protect(_SNAPSHOT_CACHE_ZLIB_PREFIX + zlib.compress(raw, level=1))
            with self._connect() as conn:
                conn.execute("INSERT OR REPLACE INTO flow_display_layout SELECT ?,?,? WHERE EXISTS "
                             "(SELECT 1 FROM verified_snapshots WHERE scope_key=? AND revision=? AND content_hash=?)",
                             (scope_key, binding, protected, scope_key, str(revision), content_hash))
        except (sqlite3.Error, OSError, ReadCacheProtectionError) as exc:
            logging.getLogger(__name__).warning("FLOW layout cache write failed (%s)", type(exc).__name__)

    def read_flow_search(self, scope, binding):
        """Read only the protected index for this scope and presentation version."""
        import gzip
        import io
        import logging

        try:
            with self._connect() as conn:
                record = conn.execute("SELECT payload FROM flow_display_search WHERE scope_key=? AND binding=?",
                                      (_scope_key(scope), binding)).fetchone()
            if record:
                protected = self._protector.unprotect(record[0])
                with gzip.GzipFile(fileobj=io.BytesIO(protected)) as stream:
                    if stream.readline() != binding.encode("ascii") + b"\n":
                        return None
                    return [pair for line in stream for pair in json.loads(line)]
        except (sqlite3.Error, ValueError, TypeError, OSError, EOFError, ReadCacheProtectionError, zlib.error) as exc:
            logging.getLogger(__name__).warning("FLOW search cache read failed (%s)", type(exc).__name__)
        return None

    def write_flow_search(self, scope, binding, rows, *, revision=None, content_hash=None):
        import gzip
        import io
        import logging

        try:
            output = io.BytesIO()
            with gzip.GzipFile(fileobj=output, mode="wb", compresslevel=1) as stream:
                stream.write(binding.encode("ascii") + b"\n")
                for start in range(0, len(rows), 256):
                    chunk = json.dumps(rows[start:start + 256], ensure_ascii=False, separators=(",", ":"))
                    stream.write(chunk.encode("utf8") + b"\n")
            protected = self._protector.protect(output.getvalue())
            with self._connect() as conn:
                scope_key = _scope_key(scope)
                conn.execute("INSERT OR REPLACE INTO flow_display_search SELECT ?,?,? WHERE ? IS NULL OR EXISTS "
                             "(SELECT 1 FROM verified_snapshots WHERE scope_key=? AND revision=? AND content_hash=?)",
                             (scope_key, binding, protected, revision, scope_key, str(revision), content_hash))
        except (sqlite3.Error, ReadCacheProtectionError) as exc:
            logging.getLogger(__name__).warning("FLOW search cache write failed (%s)", type(exc).__name__)

    def _decode_payload(self, protected: bytes, *, parsed_floats=False) -> Any:
        if not parsed_floats and (frames := getattr(self, "_flow_startup_frames", None)) is not None:
            restored = frames.read(self, protected)
            if restored is not None:
                return restored
        encoded = self._protector.unprotect(protected)
        if encoded.startswith(_SNAPSHOT_CACHE_ZLIB_PREFIX):
            encoded = zlib.decompress(encoded[len(_SNAPSHOT_CACHE_ZLIB_PREFIX) :])
        if parsed_floats:
            from .bounded_json import CanonicalJsonFloat

            return json.loads(encoded.decode("utf-8"), parse_float=CanonicalJsonFloat)
        return json.loads(encoded.decode("utf-8"))

    def _decode_stored_payload(self, conn, protected, scope_key):
        from .flow_block_cache import REFERENCE, read

        payload = self._decode_payload(protected)
        if isinstance(payload, dict) and "_verified_project_blocks_v1" in payload:
            from .project_block_cache import read as read_project
            from .project_fact_store import ProjectFactStore

            head = payload["_verified_project_blocks_v1"]
            facts = read_project(conn, scope_key, head, self._decode_payload,
                                 org_id=head.get("org_id"), project_id=head.get("project_id"))
            if "preferences" in payload:
                facts["preferences"] = payload["preferences"]
            store = ProjectFactStore(facts)
            if (type(head.get("publication_revision")) is not int or head["publication_revision"] < 1
                    or type(head.get("delta_sequence")) is not int or head["delta_sequence"] < 0
                    or (head["delta_sequence"] == 0 and store.publication_revision != head["publication_revision"])):
                raise SnapshotVerificationError("project cache publication anchor mismatch")
            object.__setattr__(store, "publication_revision", head["publication_revision"])
            object.__setattr__(store, "delta_sequence", head["delta_sequence"])
            return store
        if isinstance(payload, dict) and REFERENCE in payload:
            # As in the strict wire bundle parser, mark floats at JSON decode
            # time so the native row encoder can preserve Python's exact bytes.
            # No storage format, manifest or verification requirement changes.
            trusted_reader = (type(self) is VerifiedSnapshotStore and
                              not {"_decode_stored_payload", "_decode_payload", "_connect"}.intersection(vars(self)))
            def protect_proof(proof):
                return self._protector.protect(_compressed_snapshot_payload(proof))
            def protect_prepared(record):
                data = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf8")
                return self._protector.protect(_SNAPSHOT_CACHE_ZLIB_PREFIX + zlib.compress(data, level=1))

            return read(conn, scope_key, payload,
                        lambda block: self._decode_payload(block, parsed_floats=True), parsed_floats=True,
                        encode_proof=protect_proof if trusted_reader else None,
                        encode_prepared=protect_prepared if trusted_reader else None,
                        parallel_decode=trusted_reader and type(self._protector) is DpapiPayloadProtector,
                        head_digest=hashlib.sha256(protected).hexdigest() if trusted_reader else None)
        return payload

    def clear_scope(self, scope: CloudScope) -> None:
        with self._lock, self._connect() as conn:
            from .flow_block_cache import clear
            from .project_block_cache import clear as clear_project

            clear(conn, _scope_key(scope))
            clear_project(conn, _scope_key(scope))
            conn.execute(
                "DELETE FROM verified_snapshots WHERE scope_key=?",
                (_scope_key(scope),),
            )
            conn.execute(
                "DELETE FROM verified_snapshot_pages WHERE scope_key=?",
                (_scope_key(scope),),
            )
            conn.execute(
                "DELETE FROM verified_snapshot_row_owners WHERE scope_key=?",
                (_scope_key(scope),),
            )
            conn.execute(
                "DELETE FROM verified_snapshot_deltas WHERE scope_key=?",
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
        packaged_org_provider=None,
        edition_keys=None,
        record_sync=None,
        authorized_project_ids: Iterable[str] | None = None,
        reconnect_delay_seconds: float = 0.25,
        max_reconnect_attempts: int | None = None,
    ) -> None:
        self._adapter = adapter
        self._packaged_org_provider = packaged_org_provider
        self._edition_keys = edition_keys
        self._record_sync = record_sync
        if record_sync is not None:
            record_sync.refresh_view = self._refresh_local_business_view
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
        self._closed = False
        self._authority_epoch = 0
        self._source_metadata_epoch = 0
        self._global_authority_epoch = 0
        self._project_authority_epochs: dict[tuple[str, str, str], int] = {}
        self._project_change_epochs: dict[str, int] = {}
        self._project_fact_load_locks: dict[tuple[str, str, str, bool], threading.RLock] = {}
        self._scope_validation_versions: dict[str, int] = {}
        self._memory_snapshots: dict[str, SnapshotEnvelope] = {}
        self._snapshot_load_local = threading.local()
        # Immutable derived bytes are separate from freshness. Last-known reads
        # may populate these candidates without authorizing an edit or a peek.
        self._project_view_cache: dict[str, _CachedProjectView] = {}
        self._memory_snapshot_pages: dict[
            tuple[str, str, str, str, int], SnapshotEnvelope
        ] = {}
        self._flow_content_inventories: dict[str, dict[str, Any]] = {}
        self._flow_delta_bases: dict[str, SnapshotManifest] = {}
        self._flow_delta_rows: dict[str, dict[str, dict[str, Any]]] = {}

    @contextmanager
    def snapshot_load_cycle(self):
        """Bound a worker's read-only preview to its ensuing online check.

        This slot never grants freshness and cannot be supplied by a caller.
        Each worker has a separate slot, released on completion or cancellation.
        """
        previous = getattr(self._snapshot_load_local, "cycle", None)
        self._snapshot_load_local.cycle = {}
        try:
            yield
        finally:
            self._snapshot_load_local.cycle = previous

    def snapshot_transfer_progress(self, callback):
        """Observe only this worker's transport; never grant snapshot authority."""
        observe = getattr(self._adapter, "snapshot_transfer_progress", None)
        return observe(callback) if callable(observe) else nullcontext()

    def close(self) -> None:
        """Interrupt in-flight transport work during final application shutdown."""

        with self._authority_lock:
            self._closed = True
            self._mark_all_scopes_invalidated()
            self._project_view_cache.clear()
        if self._record_sync is not None:
            self._record_sync.close()
        close = getattr(self._adapter, "close", None)
        if callable(close):
            close()

    def _mark_scope_invalidated(self, scope: CloudScope) -> int:
        """Revalidate a known scope without expiring unrelated project views."""
        with self._authority_lock:
            if scope.view_key == "source_metadata":
                # Timestamp refreshes must fence their own in-flight reads,
                # without expiring the business result that triggered them.
                self._source_metadata_epoch += 1
                return self._scope_epoch(scope)
            self._authority_epoch += 1
            if scope.project_id == "__org__":
                self._global_authority_epoch = self._authority_epoch
            else:
                self._project_authority_epochs[(scope.account_id, scope.org_id, scope.project_id)] = self._authority_epoch
            return self._authority_epoch

    def _mark_all_scopes_invalidated(self) -> int:
        with self._authority_lock:
            self._authority_epoch += 1
            self._global_authority_epoch = self._authority_epoch
            return self._authority_epoch

    def _scope_epoch(self, scope: CloudScope) -> int:
        if scope.view_key == "source_metadata":
            return self._authority_epoch + self._source_metadata_epoch
        if scope.project_id == "__org__":
            return self._authority_epoch
        return max(self._global_authority_epoch,
                   self._project_change_epochs.get(scope.project_id, 0),
                   self._project_authority_epochs.get(
                       (scope.account_id, scope.org_id, scope.project_id), 0))

    def _invalidate_authoritative_dependencies(self, payload: Any) -> int:
        """Use only the server's complete edit footprint, never the active view.

        Older servers, shared master edits and unknown jobs retain the safe
        global fallback. A cross-project move includes both old and new IDs.
        """
        descriptor = payload.get("invalidation") if isinstance(payload, dict) else None
        if not isinstance(descriptor, dict) or descriptor.get("global") is not False:
            return self._mark_all_scopes_invalidated()
        projects = descriptor.get("project_ids")
        if (not isinstance(projects, list) or not projects
                or any(not isinstance(p, str) or not p.strip() or p != p.strip()
                       or p == "__org__" for p in projects)):
            return self._mark_all_scopes_invalidated()
        with self._authority_lock:
            self._authority_epoch += 1
            for project in projects:
                self._project_change_epochs[project] = self._authority_epoch
            return self._authority_epoch

    def _scope_versions(self, scope: CloudScope) -> tuple[int, int]:
        key = _scope_key(scope)
        with self._authority_lock:
            return (
                self._scope_epoch(scope),
                self._scope_validation_versions.get(key, 0),
            )

    def _mark_scope_validated(self, scope: CloudScope, invalidation_version: int) -> None:
        key = _scope_key(scope)
        with self._authority_lock:
            if self._scope_epoch(scope) == int(invalidation_version):
                self._scope_validation_versions[key] = int(invalidation_version)

    def _require_authority_epoch(self, expected: int, scope: CloudScope) -> None:
        with self._authority_lock:
            if self._closed or self._scope_epoch(scope) != int(expected):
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
                with self._authority_lock:
                    self._project_view_cache.clear()
                if callable(callback):
                    callback(ready)

            setter(publish_boundary)

    def ensure_session_ready(self) -> SessionReady:
        with self._authority_lock:
            if self._closed:
                raise CloudRuntimeAuthError("cloud runtime is closed", code="session_not_active")
        ready = self._adapter.ensure_session_ready()
        with self._authority_lock:
            if self._closed:
                raise CloudRuntimeAuthError("cloud runtime is closed", code="session_not_active")
        if not ready.active:
            raise CloudRuntimeAuthError(
                "active cloud session was not established",
                code="session_not_active",
            )
        return ready

    def invalidate_snapshot(self, scope: CloudScope) -> None:
        """Require a fresh manifest while retaining last-known verified bytes."""
        self._mark_scope_invalidated(scope)

    def discard_candidate(self, scope: CloudScope) -> None:
        """Forget a rejected/nonterminal candidate so Retry must revalidate online."""

        self._mark_scope_invalidated(scope)
        scope_key = _scope_key(scope)
        self._memory_snapshots.pop(scope_key, None)
        with self._authority_lock:
            for key, item in tuple(self._project_view_cache.items()):
                cached_scope = item.manifest.scope
                if (cached_scope.account_id, cached_scope.org_id, cached_scope.project_id) == (
                        scope.account_id, scope.org_id, scope.project_id):
                    self._project_view_cache.pop(key)
        self._known_hashes.pop(scope_key, None)
        self._cache.clear_scope(scope)
        if self._uses_project_facts(scope):
            facts_scope = self._project_facts_scope(scope)
            self._memory_snapshots.pop(_scope_key(facts_scope), None)
            self._cache.clear_scope(facts_scope)

    def revalidate_authoritative_snapshot(self, scope: CloudScope) -> SnapshotEnvelope:
        """Check the online manifest while retaining matching verified payload bytes.

        A view revisit must not trust one process-lifetime validation forever: a
        deployment/backfill can publish a newer revision without an SSE event
        reaching this client.  Advancing the authority epoch bypasses only the
        warm-memory shortcut.  ``load_authoritative_snapshot`` then fetches the
        small manifest and reuses the exact memory/disk payload when revision,
        content hash and event sequence still match.
        """

        with self._authority_lock:
            previous_epoch = self._scope_epoch(scope)
            next_epoch = self._mark_scope_invalidated(scope)
            cycle = getattr(self._snapshot_load_local, "cycle", None)
            preview = cycle.get("preview") if cycle is not None else None
            if (preview is not None and preview[0] == previous_epoch
                    and preview[3].manifest.scope == scope):
                # Carry only this worker's unchanged candidate across the fence
                # created by this explicit online recheck. An earlier event
                # makes previous_epoch differ; a later event still fails the
                # normal epoch checks around the online manifest request.
                cycle["preview"] = (next_epoch, *preview[1:])
        return self.load_authoritative_snapshot(scope)

    def _read_packaged_edition(self, scope, *, cached_only=False):
        if self._packaged_org_provider is None or self._packaged_org_provider() != scope.org_id:
            return None
        from .packaged_business_database import (
            activated_database_path,
            read_packaged_snapshot,
            read_prepared_flow,
        )

        cycle = getattr(self._snapshot_load_local, "cycle", None)
        base = cycle.get("edition_base") if cycle is not None else None
        if base is not None and base.manifest.scope == scope:
            return base
        path = activated_database_path()
        prepared = read_prepared_flow(path, scope, self._edition_keys)
        if prepared is not None:
            return prepared[0]
        return read_packaged_snapshot(path, scope, keys=self._edition_keys, records=self._record_sync, cached_only=cached_only)

    @property
    def business_record_update_deferred(self):
        return self._record_sync is not None and self._record_sync.status == "deferred"

    def _schedule_business_records(self, scope, *, changed=False):
        if (self._record_sync is not None and not self._closed
                and self._packaged_org_provider and self._packaged_org_provider() == scope.org_id):
            from .packaged_business_database import activated_database_path

            self._record_sync.schedule(activated_database_path(), scope, changed=changed)

    def _refresh_local_business_view(self, scope):
        """Persist a changed scope even if the user never opened its tab."""
        ready = self.ensure_session_ready()
        _validate_requested_scope(scope, ready_user_id=ready.user_id,
                                  authorized_project_ids=self._authorized_project_ids)
        if self._closed or not self._packaged_org_provider or self._packaged_org_provider() != scope.org_id:
            raise CloudRuntimeAuthError("local display session changed", code="session_not_active")
        return self._read_cloud_changes(scope, None, self._scope_epoch(scope), background=True)

    def read_business_record(self, scope, table, identity):
        """Read the most recently committed row under this window's identity."""
        if (self._record_sync is None or self._closed or not self._packaged_org_provider
                or self._packaged_org_provider() != scope.org_id):
            return None
        session = self.ensure_session_ready()
        if session.user_id != scope.account_id:
            raise CloudRuntimeAuthError("business record reader changed", code="session_not_active")
        from .packaged_business_database import activated_database_path

        seed = activated_database_path()
        return self._record_sync.read_row(seed, scope, table, identity) if seed.is_file() else None

    def read_installed_report(self, report_id=None):
        """Read report history or a single report under the window's current identity."""
        from .packaged_business_database import activated_database_path, read_packaged_report

        seed = activated_database_path()
        if not seed.is_file() or not self._edition_keys or not self._packaged_org_provider or self._closed:
            return None
        account, org = self.ensure_session_ready().user_id, self._packaged_org_provider()
        if not org:
            return None
        self._schedule_business_records(CloudScope(account, org, "__org__", "cost_report"))
        return read_packaged_report(seed, org, account, self._edition_keys, report_id, records=self._record_sync)

    def _packaged_scope_cursor(self, scope):
        if (self._packaged_org_provider is None
                or self._packaged_org_provider() != scope.org_id):
            return None
        from .packaged_business_database import activated_database_path, scope_cursor

        path = activated_database_path()
        return scope_cursor(path, scope, self._edition_keys, records=self._record_sync)

    def _uses_packaged_database(self, scope):
        if (self._packaged_org_provider is None or self._packaged_org_provider() != scope.org_id
                or scope.view_key not in CLOUD_AUTHORITY_SNAPSHOT_KEYS):
            return False
        from .packaged_business_database import activated_database_path, has_organization_edition

        return has_organization_edition(activated_database_path(), scope, self._edition_keys)

    def load_authoritative_snapshot(self, scope: CloudScope) -> SnapshotEnvelope:
        if self._uses_project_facts(scope):
            # Independent windows can request different views concurrently. Share
            # one project fetch; never hold the authority lock across network I/O,
            # so incoming changes can still invalidate an in-flight generation.
            with self._project_fact_lock(scope):
                facts = self.load_authoritative_snapshot(self._project_facts_scope(scope))
                return self._materialize_project_facts(scope, facts, remember=True)
        ready = self.ensure_session_ready()
        _validate_requested_scope(
            scope,
            ready_user_id=ready.user_id,
            authorized_project_ids=self._authorized_project_ids,
        )
        try:
            return self._load_authorized_view(scope, ready)
        finally:
            # Let the visible read have the connection first. An unsuccessful
            # foreground read still schedules the ordinary record catch-up.
            if scope.view_key != "source_metadata":
                self._schedule_business_records(scope)

    def _load_authorized_view(self, scope: CloudScope, ready: SessionReady) -> SnapshotEnvelope:
        invalidation_version, validation_version = self._scope_versions(scope)
        if (
            invalidation_version == validation_version
            and _scope_key(scope) in self._scope_validation_versions
        ):
            scope_key = _scope_key(scope)
            cached = self._memory_snapshots.get(scope_key)
            if cached is not None:
                if cached.manifest.state not in {"ready", "verified_empty"}:
                    self.discard_candidate(scope)
                else:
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
                if cached.manifest.state not in {"ready", "verified_empty"}:
                    self._cache.clear_scope(scope)
                    self._memory_snapshots.pop(scope_key, None)
                else:
                    self._memory_snapshots[scope_key] = cached
                    self._known_hashes[scope_key] = cached.manifest.content_hash
                    return cached
        # Original-name groups have scoped source/financial rows rather than a
        # project-master facts head. The parts reader confirms the same scoped
        # publication that was prepared for the installed database.
        if uses_original_group_rows(scope.project_id, scope.view_key) and self._uses_packaged_database(scope):
            return self._read_cloud_changes(scope, None, invalidation_version)
        try:
            manifest = self._adapter.fetch_snapshot_manifest(scope)
        except CloudRuntimeError as exc:
            atomic_fetch = getattr(self._adapter, "fetch_authoritative_snapshot", None)
            if (scope.view_key != "flow" or getattr(exc, "status_code", None) != 404
                    or getattr(exc, "code", None) != "runtime_flow_manifest_missing"
                    or not callable(atomic_fetch)):
                raise
            if self._uses_packaged_database(scope):
                return self._read_cloud_changes(scope, None, invalidation_version)
            downloaded = atomic_fetch(scope)
            if downloaded.manifest.content_hash_schema != "flow_bucket_root.v1":
                raise SnapshotVerificationError("FLOW bootstrap requires complete root authority") from exc
            _verify_snapshot(downloaded, expected=downloaded.manifest)
            return self._activate_downloaded_snapshot(scope, downloaded, downloaded.manifest, invalidation_version)
        _validate_manifest(manifest)
        if manifest.scope != scope:
            raise SnapshotVerificationError("snapshot manifest scope mismatch")
        if manifest.state in {"building", "incomplete", "failed"}:
            previous = self._cache.current_manifest(scope)
            if ((previous is not None and previous.state in {"ready", "verified_empty"})
                    or self._packaged_scope_cursor(scope) is not None):
                # A status transition carries no replacement business content.
                # Do not fetch the partial payload or evict the durable edition.
                error = CloudRuntimeError("new snapshot is not ready for publication")
                error.code = ("runtime_snapshot_unavailable" if manifest.state == "failed"
                              else "runtime_snapshot_pending")
                error.status_code = 503
                raise error
        scope_key = _scope_key(scope)
        memory_candidate = self._memory_snapshots.get(scope_key)
        if (
            memory_candidate is not None
            and memory_candidate.manifest.state not in {"ready", "verified_empty"}
            and memory_candidate.manifest.revision == manifest.revision
            and memory_candidate.manifest.content_hash == manifest.content_hash
            and memory_candidate.manifest.event_sequence == manifest.event_sequence
            and memory_candidate.manifest.state == manifest.state
            and memory_candidate.manifest.missing_requirements
            == manifest.missing_requirements
        ):
            candidate = SnapshotEnvelope(
                manifest=manifest,
                payload=memory_candidate.payload,
            )
            _verify_snapshot(candidate, expected=manifest)
            candidate = _bind_authoritative_footer(candidate, manifest)
            _validate_authoritative_snapshot_payload(
                candidate,
                expected_scope=scope,
                authorized_project_ids=self._authorized_project_ids,
            )
            self._require_authority_epoch(invalidation_version, scope)
            self._known_hashes[scope_key] = manifest.content_hash
            return candidate
        cached = None
        cycle = getattr(self._snapshot_load_local, "cycle", None)
        preview = cycle.pop("preview", None) if cycle is not None else None
        if preview is not None:
            epoch, session, permissions, envelope = preview
            if (scope.view_key == "flow" and epoch == invalidation_version
                    and session == ready and permissions == self._authorized_project_ids
                    and _canonical_json(asdict(envelope.manifest)) == _canonical_json(asdict(manifest))):
                # Full manifest equality includes scope, revision, cursor, footer
                # and presentation contract. Root verification also binds all
                # payload metadata; row equality alone is never sufficient.
                owned = cycle.pop("owned_flow_view", None)
                if owned is not None and owned.envelope is envelope and "confirm_view" in cycle:
                    # The worker owns this decode. The UI received separate metadata
                    # dictionaries and shares only the immutable verified row store.
                    # The remote manifest comparison above includes preferences.
                    if self.ensure_session_ready() != session:
                        raise SnapshotVerificationError("cloud session changed while the snapshot was loading")
                    with self._authority_lock:
                        self._require_authority_epoch(epoch, scope)
                        if permissions != self._authorized_project_ids:
                            raise SnapshotVerificationError("cloud project access changed while the snapshot was loading")
                        self._memory_snapshots[scope_key] = envelope
                        self._known_hashes[scope_key] = manifest.content_hash
                        self._mark_scope_validated(scope, epoch)
                        cycle["confirm_view"] = replace(owned, authority_epoch=epoch)
                    return envelope
                _verify_snapshot(envelope, expected=manifest)
                self._require_authority_epoch(epoch, scope)
                if self.ensure_session_ready() != session:
                    raise SnapshotVerificationError("cloud session changed while the snapshot was loading")
                cached = envelope
        if cached is None and scope.view_key != "project_facts":
            cached = self._cache.load(manifest)
        if scope.view_key == "project_facts":
            current = self._memory_snapshots.get(scope_key) or self._cache.load_current(scope)
            if (current is not None and current.manifest.revision == manifest.revision
                    and current.manifest.content_hash == manifest.content_hash):
                # Only a small manifest/preferences overlay changed. Its new
                # sequence does not require redownloading identical facts.
                payload = dict(current.payload)
                if manifest.preferences:
                    payload["preferences"] = deepcopy(manifest.preferences)
                cached = SnapshotEnvelope(manifest=manifest, payload=payload)
                _verify_snapshot(cached, expected=manifest)
        complete_cached_flow = False
        if cached is not None and scope.view_key == "flow":
            from .flow_row_store import FlowRowStore

            paging = cached.payload.get("paging") or {}
            rows = cached.payload.get("rows")
            complete_cached_flow = (
                isinstance(rows, FlowRowStore) and cached.payload.get("complete") is True
                and len(rows) == manifest.total_count and not paging.get("cursor")
                and not paging.get("has_more") and not paging.get("next_cursor")
                and not cached.payload.get("query_hash") and not paging.get("query_hash")
            )
            if (complete_cached_flow and manifest.content_hash_schema != "flow_bucket_root.v1"
                    and canonical_flow_content_hash(rows) != manifest.full_content_hash):
                raise SnapshotVerificationError("complete FLOW content hash is invalid")
        if (scope.view_key == "flow" and manifest.content_hash_schema != "flow_bucket_root.v1"
                and not complete_cached_flow):
            cached_page = self._cache.load_page(
                scope,
                cursor="",
                revision=manifest.revision,
                logical_hash=manifest.logical_hash,
                event_sequence=manifest.event_sequence,
            )
            if cached_page is not None:
                candidate = SnapshotEnvelope(manifest=manifest, payload=cached_page.payload)
                try:
                    _verify_snapshot(candidate, expected=manifest)
                    cached = candidate
                except SnapshotVerificationError:
                    cached = None
            cached = cached or self._cache.load_flow_delta_page(manifest)
        if cached is not None:
            cached = _bind_authoritative_footer(cached, manifest)
            if scope.view_key != "project_facts" and cached.payload.get("complete") is not True:
                self._cache.clear_scope(scope)
                raise SnapshotVerificationError("cloud UI snapshot is incomplete")
            if (scope.view_key == "flow" and manifest.content_hash_schema != "flow_bucket_root.v1"
                    and not complete_cached_flow):
                complete = self._cache.load_complete_flow_delta(
                    manifest
                ) or self._cache.load_complete_flow(manifest)
                if complete is not None:
                    cached = _bind_authoritative_footer(complete, manifest)
            try:
                _validate_authoritative_snapshot_payload(
                    cached,
                    expected_scope=scope,
                    authorized_project_ids=self._authorized_project_ids,
                )
            except SnapshotVerificationError:
                if scope.view_key != "project_facts":
                    self._cache.clear_scope(scope)
                raise
            self._require_authority_epoch(invalidation_version, scope)
            if scope.view_key == "project_facts":
                cached = self._cache._activate_verified_envelope(cached)
            self._memory_snapshots[_scope_key(scope)] = cached
            self._known_hashes[_scope_key(scope)] = manifest.content_hash
            self._mark_scope_validated(scope, invalidation_version)
            return cached
        cycle = getattr(self._snapshot_load_local, "cycle", None)
        packaged = cycle.get("edition_base") if cycle is not None else None
        if scope.view_key == "source_metadata":
            # The status labels have a small certified snapshot of their own.
            # Fetch a changed label set directly without indexing business rows.
            packaged = None
        elif packaged is None or packaged.manifest.scope != scope:
            packaged = self._read_packaged_edition(scope)
        if packaged is not None:
            # A complete local edition is the baseline. Revalidate it against
            # the authenticated live manifest before declaring the result current.
            payload = packaged.payload
            if manifest.preferences and scope.view_key == "project_facts":
                payload = {**payload, "preferences": deepcopy(manifest.preferences)}
            if packaged.manifest.revision == manifest.revision:
                try:
                    if scope.view_key == "project_facts" and manifest.content_hash_schema == "project_bucket_root.v2":
                        from .project_fact_store import ProjectFactStore

                        payload = ProjectFactStore(payload)
                    bound = SnapshotEnvelope(manifest, payload)
                    _verify_snapshot(bound, expected=manifest)
                except (ValueError, SnapshotVerificationError):
                    pass
                else:
                    return self._activate_downloaded_snapshot(scope, bound, manifest, invalidation_version)
            return self._read_cloud_changes(scope, packaged, invalidation_version)
        if scope.view_key != "source_metadata" and self._uses_packaged_database(scope):
            return self._read_cloud_changes(scope, None, invalidation_version)
        profile_fetch = getattr(self._adapter, "fetch_profile_snapshot", None)
        if scope.view_key in {"project_info", "cost_summary"} and callable(profile_fetch):
            base = self._memory_snapshots.get(scope_key) or self._cache.load_current(scope)
            if base is not None:
                _verify_snapshot(base, expected=base.manifest)
                if base.manifest.scope != scope or base.manifest.state not in {"ready", "verified_empty"}:
                    base = None
            downloaded = profile_fetch(manifest, base)
        else:
            downloaded = self._adapter.fetch_snapshot(manifest)
        try:
            _verify_snapshot(downloaded, expected=manifest)
        except SnapshotVerificationError as exc:
            # Manifest and payload are separate HTTP requests. A projection/event
            # may publish between them, so recover only that precise race through
            # the adapter's atomic snapshot endpoint. All other verification
            # failures remain fail-closed.
            atomic_fetch = getattr(self._adapter, "fetch_authoritative_snapshot", None)
            if (
                str(exc) != "downloaded snapshot manifest mismatch"
                or not callable(atomic_fetch)
            ):
                raise
            downloaded = atomic_fetch(scope)
            _verify_snapshot(downloaded, expected=downloaded.manifest)
            manifest = downloaded.manifest
        return self._activate_downloaded_snapshot(scope, downloaded, manifest, invalidation_version)

    def _activate_downloaded_snapshot(self, scope, downloaded, manifest, invalidation_version):
        downloaded = _bind_authoritative_footer(downloaded, manifest)
        _validate_authoritative_snapshot_payload(
            downloaded,
            expected_scope=scope,
            authorized_project_ids=self._authorized_project_ids,
        )
        self._require_authority_epoch(invalidation_version, scope)
        if downloaded.manifest.state not in {"ready", "verified_empty"}:
            # The pending candidate is process-local. A restart must still read
            # the last complete publication until its successor is ready.
            self._memory_snapshots[_scope_key(scope)] = downloaded
            self._known_hashes[_scope_key(scope)] = manifest.content_hash
            return downloaded
        if scope.view_key == "flow" and isinstance(downloaded.payload, dict) and isinstance(
            downloaded.payload.get("paging"), dict
        ):
            activated = self._cache.activate_page(downloaded)
        else:
            activated = self._cache._activate_verified_envelope(downloaded)
        self._memory_snapshots[_scope_key(scope)] = activated
        self._known_hashes[_scope_key(scope)] = manifest.content_hash
        self._mark_scope_validated(scope, invalidation_version)
        return activated

    def _read_cloud_changes(self, scope, base, epoch, *, background=False):
        read = getattr(self._adapter, "fetch_changed_snapshot", None)
        if not callable(read):
            pending = CloudRuntimeError("verified cloud changes are unavailable")
            pending.code, pending.status_code = "runtime_snapshot_pending", 503
            raise pending
        disk_before = self._cache.current_manifest(scope)
        current = self._memory_snapshots.get(_scope_key(scope))
        if current is not None and current.manifest.state in {"ready", "verified_empty"} and (
                base is None or current.manifest.event_sequence >= base.manifest.event_sequence):
            base = current
        if (disk_before is not None and disk_before.state in {"ready", "verified_empty"}
                and (base is None or disk_before != base.manifest
                     and disk_before.event_sequence >= base.manifest.event_sequence)):
            current = self._cache.load_current(scope)
            if current is not None and current.manifest == disk_before:
                base = current
        if base is None and (background or self._uses_packaged_database(scope) or uses_original_group_rows(scope.project_id, scope.view_key)):
            base = self._read_packaged_edition(scope)
        try:
            downloaded = read(scope, base)
            if downloaded.manifest.scope != scope:
                raise SnapshotVerificationError("incremental cloud read returned an unrelated scope")
            _verify_snapshot(downloaded, expected=downloaded.manifest)
        except CloudRuntimeError as exc:
            if (base is None or isinstance(exc, CloudRuntimeAuthError) or
                    not isinstance(exc, SnapshotVerificationError) and getattr(exc, "status_code", None) not in (404, 409)):
                raise
            # The rejected successor has never owned the visible model. Keep
            # its failure visible and preserve the independently verified base.
            failure = CloudRuntimeError("current cloud update could not be verified")
            failure.code, failure.status_code = "runtime_incremental_read_unavailable", 502
            failure.diagnostics_id = getattr(exc, "diagnostics_id", "")
            raise failure from exc
        if disk_before is not None and downloaded.manifest.event_sequence < disk_before.event_sequence:
            raise SnapshotVerificationError("incremental cloud read predates the current local publication")
        verified_base = base is not None and downloaded.payload is base.payload
        downloaded = _bind_authoritative_footer(downloaded, downloaded.manifest)
        _validate_authoritative_snapshot_payload(downloaded, expected_scope=scope,
                                                authorized_project_ids=self._authorized_project_ids)
        self._require_authority_epoch(epoch, scope)
        if (verified_base and disk_before == base.manifest
                and downloaded.manifest.event_sequence > base.manifest.event_sequence
                and replace(downloaded.manifest, event_sequence=base.manifest.event_sequence) == base.manifest):
            base = self._cache.advance_metadata_cursor(base, sequence=downloaded.manifest.event_sequence)
            disk_before = base.manifest
        if (verified_base and base.manifest == downloaded.manifest
                and base.payload.get("preferences") == downloaded.payload.get("preferences")
                and self._cache.current_manifest(scope) == disk_before):
            # The actual local content and the online binding were both verified.
            # A successful revisit can authorize the in-memory view without a
            # second write of the installed or already-current table.
            with self._authority_lock:
                self._require_authority_epoch(epoch, scope)
                if not background:
                    self._memory_snapshots[_scope_key(scope)] = base
                    self._known_hashes[_scope_key(scope)] = base.manifest.content_hash
                    self._mark_scope_validated(scope, epoch)
            return base
        activated = self._cache._activate_verified_envelope(downloaded, if_current=disk_before)
        with self._authority_lock:
            self._require_authority_epoch(epoch, scope)
            if background:
                # An unopened view stays on disk without granting edit freshness.
                self._memory_snapshots.pop(_scope_key(scope), None)
                self._scope_validation_versions.pop(_scope_key(scope), None)
                return activated
            self._memory_snapshots[_scope_key(scope)] = activated
            self._known_hashes[_scope_key(scope)] = activated.manifest.content_hash
            self._mark_scope_validated(scope, epoch)
        return activated

    def _uses_project_facts(self, scope: CloudScope) -> bool:
        return (scope.view_key in PROJECT_FACT_VIEW_KEYS and scope.project_id != "__org__"
                and not scope.project_id.startswith("raw:")
                and bool(getattr(self._adapter, "supports_project_facts", False)))

    def _project_fact_lock(self, scope: CloudScope, *, local_read=False):
        with self._authority_lock:
            return self._project_fact_load_locks.setdefault(
                (scope.account_id, scope.org_id, scope.project_id, local_read), threading.RLock())

    @staticmethod
    def _project_facts_scope(scope: CloudScope) -> CloudScope:
        if scope.project_ids and scope.project_ids != (scope.project_id,):
            raise SnapshotVerificationError("single-project facts selection does not match its authority scope")
        return replace(scope, view_key="project_facts", project_ids=())

    def _materialize_project_facts(self, scope: CloudScope, facts: SnapshotEnvelope, *, remember: bool) -> SnapshotEnvelope:
        from .project_fact_snapshot import materialize_project_view
        from .project_facts import ASSEMBLER_VERSION, ReadModelUnavailable

        key = _scope_key(replace(scope, project_ids=()))
        try:
            ready = self.ensure_session_ready()
            _validate_requested_scope(scope, ready_user_id=ready.user_id,
                                      authorized_project_ids=self._authorized_project_ids)
            if facts.manifest.scope != self._project_facts_scope(scope):
                raise SnapshotVerificationError("project facts authority scope mismatch")
        except (CloudRuntimeAuthError, SnapshotVerificationError):
            with self._authority_lock:
                self._project_view_cache.pop(key, None)
            raise
        version, validated = self._scope_versions(facts.manifest.scope)
        if remember and version != validated:
            raise SnapshotVerificationError("cloud authority changed before the project view was assembled")
        preferences = (facts.payload.get("preferences") or {}).get(scope.view_key) or {}
        preference_hash = canonical_preferences_hash(preferences)
        if preferences and (preferences.get("view_key") != scope.view_key or
                            preferences.get("content_hash") != preference_hash):
            raise SnapshotVerificationError("project facts preferences failed independent verification")
        preference_hash = canonical_preferences_hash({"view_key": scope.view_key,
            "preferences": dict(preferences.get("preferences") or {}), "revision": int(preferences.get("revision") or 0)})
        identity = (facts.manifest.content_hash, str(facts.manifest.revision),
                    str(facts.payload.get("schema_version") or ""),
                    str(facts.payload.get("assembler_version") or ""), ASSEMBLER_VERSION,
                    DISPLAY_DERIVATION_VERSION, preference_hash)
        with self._authority_lock:
            cached = self._project_view_cache.get(key)
        if cached is not None and cached.identity == identity:
            # Facts are mutable at the public runtime boundary. Verify them
            # again before reusing the immutable, already validated view bytes.
            _verify_snapshot(facts, expected=facts.manifest)
            result = SnapshotEnvelope(
                manifest=replace(cached.manifest, scope=scope, event_sequence=facts.manifest.event_sequence),
                payload=json.loads(cached.payload), source_manifest=facts.manifest)
            _validate_project_view_source(result)
            self._require_authority_epoch(version, scope)
            with self._authority_lock:
                if self._project_view_cache.get(key) is cached:
                    self._project_view_cache.pop(key)
                    self._project_view_cache[key] = cached
            if remember:
                self._known_hashes[_scope_key(scope)] = result.manifest.content_hash
                self._mark_scope_validated(scope, version)
            return result
        try:
            payload = materialize_project_view(facts.payload, scope.view_key,
                expected_hash=facts.manifest.content_hash, content_hash_schema=facts.manifest.content_hash_schema, expected_org_id=scope.org_id,
                expected_project_id=scope.project_id)
        except (ReadModelUnavailable, TypeError, ValueError, KeyError) as exc:
            raise SnapshotVerificationError("project facts cannot produce a complete view: " + str(exc)) from exc
        manifest = SnapshotManifest(
            scope=scope, revision=facts.manifest.revision, content_hash=canonical_snapshot_content_hash(payload),
            event_sequence=facts.manifest.event_sequence, total_count=int(payload["total_count"]),
            state=str(payload["state"]), presentation_contract_version=str(payload["presentation_contract_version"]),
            missing_requirements=tuple(payload["missing_requirements"]),
        )
        result = SnapshotEnvelope(manifest=manifest, payload=payload, source_manifest=facts.manifest)
        _validate_authoritative_snapshot_payload(result, expected_scope=scope,
                                                authorized_project_ids=self._authorized_project_ids)
        from .cloud_view_authority import validate_view_snapshot

        validated_view = validate_view_snapshot(result, expected_scope=scope)
        # The UI validator currently only changes row_revision's representation
        # on these normalized project grids. Prove that before saving a reusable
        # template; a future/different normalization keeps the complete validator.
        template = None
        if len(validated_view.rows) == len(payload["rows"]) and all(
            checked == {**raw, "row_revision": str(raw["row_revision"])}
            for raw, checked in zip(payload["rows"], validated_view.rows, strict=True)
        ):
            template = replace(validated_view, scope=None, payload={}, rows=(),
                               presentation={}, preferences={}, source_manifest=None)
        self._require_authority_epoch(version, scope)
        encoded = _canonical_json(payload).encode("utf-8")
        with self._authority_lock:
            self._require_authority_epoch(version, scope)
            self._project_view_cache.pop(key, None)
            if len(encoded) <= _PROJECT_VIEW_CACHE_MAX_BYTES:
                self._project_view_cache[key] = _CachedProjectView(identity, manifest, encoded, template)
                while (len(self._project_view_cache) > _PROJECT_VIEW_CACHE_MAX_ENTRIES or
                       sum(len(item.payload) for item in self._project_view_cache.values()) >
                       _PROJECT_VIEW_CACHE_MAX_BYTES):
                    self._project_view_cache.pop(next(iter(self._project_view_cache)))
        if remember:
            # Only facts are persisted. Windows own independent decoded views;
            # retaining another mutable full view here would duplicate memory.
            self._known_hashes[_scope_key(scope)] = manifest.content_hash
            self._mark_scope_validated(scope, version)
        return result

    def prepare_project_views(self, scope: CloudScope, source_manifest: SnapshotManifest, *,
                              cancelled: Callable[[], bool], progress: Callable[[int, int], None]) -> bool:
        """Prepare sibling views from the installed verified facts, without fetching data.

        Release the project lock between views so a user navigation can take
        priority. Every step remains bound to the same facts and authority epoch.
        """
        if not self._uses_project_facts(scope):
            return False
        facts_scope = self._project_facts_scope(scope)
        version, validated = self._scope_versions(facts_scope)
        if version != validated:
            raise SnapshotVerificationError("project facts are no longer current for preparation")
        views = [scope.view_key, *sorted(PROJECT_FACT_VIEW_KEYS - {scope.view_key})]
        for count, view in enumerate(views, 1):
            if cancelled():
                return False
            with self._project_fact_lock(scope):
                self._require_authority_epoch(version, facts_scope)
                facts = self._memory_snapshots.get(_scope_key(facts_scope))
                if facts is None or facts.manifest != source_manifest:
                    raise SnapshotVerificationError("project facts changed during view preparation")
                self._materialize_project_facts(replace(scope, view_key=view), facts, remember=True)
            if cancelled():
                return False
            self._require_authority_epoch(version, facts_scope)
            if count == len(views):
                with self._authority_lock:
                    if any(_scope_key(replace(scope, view_key=key, project_ids=()))
                           not in self._project_view_cache for key in views):
                        raise SnapshotVerificationError("project views exceed the bounded preparation cache")
            progress(count, len(views))
        return True

    def load_grouped_flow_preview(self, scope):
        return self.load_validated_view_snapshot(scope, last_known=True, prepare_grouped_display=True)

    def load_validated_view_snapshot(self, scope: CloudScope, *, last_known: bool = False,
                                     revalidate: bool = False, prepare_grouped_display: bool = False, cached_key_only: bool = False):
        """Return a UI snapshot through this runtime's private verification path.

        This accepts a scope, never caller-provided bytes or a wire trust flag.
        External envelopes still enter the complete public UI validator.
        """
        from .cloud_view_authority import (
            _validate_row,
            _validate_view_snapshot_structure,
            validate_view_snapshot,
        )

        def consume_fresh(envelope, head_digest=None):
            payload = envelope.payload
            if (scope.view_key != "flow" or envelope.source_manifest is not None
                    or envelope.manifest.content_hash_schema != "snapshot_canonical.v1"
                    or envelope.manifest.state not in {"ready", "verified_empty"}
                    or not isinstance(payload, dict) or payload.get("complete") is not True
                    or payload.get("query_hash")):
                return None
            rows, paging = payload.get("rows"), payload.get("paging")
            if (not isinstance(rows, list) or len(rows) != envelope.manifest.total_count
                    or not isinstance(paging, dict) or paging.get("query_hash")
                    or paging.get("cursor") or paging.get("next_cursor") or paging.get("has_more")):
                return None
            # Only the cache's fresh decode can enter this consumer. No memory,
            # root, assembled-page or caller-provided envelope inherits proof.
            grants = self._authorized_project_ids

            def validate():
                _validate_authoritative_snapshot_payload(
                    envelope, expected_scope=scope, authorized_project_ids=grants,
                )
                return _validate_view_snapshot_structure(envelope, expected_scope=scope)

            return self._cache._validated_flow_view(envelope, grants, validate, head_digest=head_digest)

        with self._project_fact_lock(scope, local_read=last_known) if self._uses_project_facts(scope) else nullcontext():
            preview = confirmed = None
            cycle = getattr(self._snapshot_load_local, "cycle", None)
            if last_known:
                preview = self._load_last_known_snapshot(scope, consume_fresh=consume_fresh,
                                                         prepare_grouped_display=prepare_grouped_display, cached_key_only=cached_key_only)
                envelope = None if preview is None else preview.envelope
            else:
                load = self.revalidate_authoritative_snapshot if revalidate else self.load_authoritative_snapshot
                if cycle is not None:
                    cycle["confirm_view"] = None
                try:
                    envelope = load(scope)
                finally:
                    if cycle is not None:
                        confirmed = cycle.pop("confirm_view", None)
            if envelope is None:
                return None
            version, validated = self._scope_versions(scope)
            if preview is not None:
                version = preview.authority_epoch
            if not last_known and version != validated:
                raise SnapshotVerificationError("cloud authority changed before UI validation")
            key = _scope_key(replace(scope, project_ids=()))
            with self._authority_lock:
                cached = self._project_view_cache.get(key) if self._uses_project_facts(scope) else None
            if preview is not None and preview.validated_view is not None:
                result = preview.validated_view
            elif confirmed is not None and confirmed.envelope is envelope:
                self._require_authority_epoch(confirmed.authority_epoch, scope)
                result = confirmed.validated_view
            elif (cached is not None and cached.validated_template is not None
                    and envelope.source_manifest is not None
                    and cached.manifest.content_hash == envelope.manifest.content_hash
                    and cached.identity[:2] == (envelope.source_manifest.content_hash,
                                               str(envelope.source_manifest.revision))
                    and cached.identity[-1] == envelope.payload["preferences"]["content_hash"]):
                payload = envelope.payload
                result = replace(cached.validated_template, scope=scope, payload=payload,
                    rows=tuple(_validate_row(row) for row in payload["rows"]),
                    presentation=dict(payload["presentation"]),
                    preferences=dict(payload["preferences"]["preferences"]),
                    event_sequence=envelope.manifest.event_sequence, source_manifest=envelope.source_manifest)
            else:
                result = validate_view_snapshot(envelope, expected_scope=scope)
            self._require_authority_epoch(version, scope)
            return result

    def peek_verified_snapshot(self, scope: CloudScope) -> SnapshotEnvelope | None:
        """Read an already verified complete scope locally, without transport I/O.

        A draft may use this as a version-bound comparison baseline. Missing or
        invalidated authority returns None and never implies global absence.
        """
        if self._uses_project_facts(scope):
            with self._project_fact_lock(scope):
                facts_scope = self._project_facts_scope(scope)
                invalidation, validated = self._scope_versions(facts_scope)
                facts = self._memory_snapshots.get(_scope_key(facts_scope))
                if facts is None or invalidation != validated:
                    return None
                return self._materialize_project_facts(scope, facts, remember=False)
        invalidation, validated = self._scope_versions(scope)
        if invalidation != validated:
            return None
        current = self._memory_snapshots.get(_scope_key(scope))
        if current is None or not isinstance(current.payload, dict):
            return None
        paging = current.payload.get("paging") or {}
        if current.payload.get("query_hash") or paging.get("query_hash"):
            return None
        complete = current
        if len(current.payload.get("rows") or ()) != current.manifest.total_count:
            if scope.view_key != "flow":
                return None
            complete = self._cache.load_complete_flow_delta(current.manifest) or self._cache.load_complete_flow(current.manifest)
        if complete is None:
            return None
        _validate_authoritative_snapshot_payload(
            complete, expected_scope=scope, authorized_project_ids=self._authorized_project_ids,
        )
        self._require_authority_epoch(invalidation, scope)
        return complete

    def is_view_snapshot_current(self, snapshot) -> bool:
        """Check a retained UI generation locally without reading or hashing rows."""
        manifest = getattr(snapshot, "source_manifest", None) or snapshot
        scope = manifest.scope
        key = _scope_key(scope)
        with self._authority_lock:
            current = self._memory_snapshots.get(key)
            return bool(not self._closed and current is not None
                        and self._scope_epoch(scope) == self._scope_validation_versions.get(key, 0)
                        and str(current.manifest.revision) == str(manifest.revision)
                        and current.manifest.content_hash == manifest.content_hash)

    def ensure_cached_view_authorized(self, snapshot) -> SessionReady:
        """Check cache-use authority on a worker; this does not grant freshness."""
        ready = self.ensure_session_ready()
        _validate_requested_scope(
            snapshot.scope, ready_user_id=ready.user_id,
            authorized_project_ids=self._authorized_project_ids,
        )
        metadata = snapshot.presentation.get("metadata")
        if not isinstance(metadata, dict):
            raise SnapshotVerificationError("cloud UI snapshot authority metadata is malformed")
        _validate_presentation_project_identity(
            snapshot.scope, metadata, authorized_project_ids=self._authorized_project_ids,
        )
        if not self.is_view_snapshot_current(snapshot):
            raise SnapshotVerificationError("cached view authority is no longer current")
        return ready

    def load_last_known_snapshot(self, scope: CloudScope) -> SnapshotEnvelope | None:
        """Read complete verified bytes for display only, without granting freshness.

        The current authenticated session and requested scope are still required.
        This never fills the writable runtime cache or validates its authority epoch.
        """
        loaded = self._load_last_known_snapshot(scope)
        return None if loaded is None else loaded.envelope

    def _load_last_known_snapshot(self, scope: CloudScope, *, consume_fresh=None,
                                  prepare_grouped_display=False, cached_key_only=False) -> _LastKnownSnapshotLoad | None:
        if self._uses_project_facts(scope):
            # A slow online confirmation can own the download lock for the
            # entire network timeout. Local previews have their own lock and
            # still verify the content, account, scope and authority epoch.
            with self._project_fact_lock(scope, local_read=True):
                facts = self._load_last_known_snapshot(self._project_facts_scope(scope), cached_key_only=cached_key_only)
                if facts is None:
                    return None
                envelope = self._materialize_project_facts(scope, facts.envelope, remember=False)
                self._require_authority_epoch(facts.authority_epoch, scope)
                return _LastKnownSnapshotLoad(envelope, facts.authority_epoch)
        ready = self.ensure_session_ready()
        if self._packaged_org_provider and self._packaged_org_provider() != scope.org_id:
            raise CloudRuntimeAuthError("local reader organization changed", code="session_not_active")
        _validate_requested_scope(
            scope, ready_user_id=ready.user_id,
            authorized_project_ids=self._authorized_project_ids,
        )
        preview_epoch = self._scope_epoch(scope)
        envelope = None
        cursor = self._packaged_scope_cursor(scope)
        if cursor is not None:
            memory = self._memory_snapshots.get(_scope_key(scope))
            disk = self._cache.current_manifest(scope)
            latest = max((m.event_sequence for m in (memory.manifest if memory else None, disk) if m), default=-1)
            if cursor >= latest and scope.view_key == "flow" and scope.project_id == "__org__":
                from .packaged_business_database import activated_database_path, read_prepared_flow
                prepared = read_prepared_flow(activated_database_path(), scope, self._edition_keys)
                if prepared is not None:
                    envelope, view = prepared
                    current_heads = (memory.manifest if memory else None, disk)
                    same_generation = all(
                        m is None or m.event_sequence < cursor or
                        (m == envelope.manifest and m.preferences == envelope.manifest.preferences)
                        for m in current_heads
                    )
                    if envelope.manifest.event_sequence == cursor and same_generation:
                        _validate_presentation_project_identity(
                            scope, view.presentation["metadata"], authorized_project_ids=self._authorized_project_ids,
                        )
                        self._require_authority_epoch(preview_epoch, scope)
                        cycle = getattr(self._snapshot_load_local, "cycle", None)
                        if cycle is not None:
                            cycle["edition_base"] = envelope
                            cycle["preview"] = (preview_epoch, ready, self._authorized_project_ids, envelope)
                            # The released pages are immutable. Keep UI-owned metadata separate
                            # from this worker's local copy for the subsequent live manifest check.
                            cycle["owned_flow_view"] = _LastKnownSnapshotLoad(envelope, preview_epoch, view)
                            view = deepcopy(view)
                        return _LastKnownSnapshotLoad(envelope, preview_epoch, view)
            if cursor > latest:
                envelope = self._read_packaged_edition(scope, cached_only=cached_key_only)
                if envelope is not None and envelope.manifest.event_sequence > latest:
                    _validate_authoritative_snapshot_payload(envelope, expected_scope=scope,
                                                            authorized_project_ids=self._authorized_project_ids)
                    self._require_authority_epoch(preview_epoch, scope)
                    cycle = getattr(self._snapshot_load_local, "cycle", None)
                    if cycle is not None:
                        cycle["edition_base"] = envelope
                    return _LastKnownSnapshotLoad(envelope, preview_epoch)
                envelope = None
        if scope.view_key == "project_facts":
            candidate = self._memory_snapshots.get(_scope_key(scope))
            if candidate is not None and candidate.manifest.state in {"ready", "verified_empty"}:
                try:
                    _verify_snapshot(candidate, expected=candidate.manifest)
                    _validate_project_fact_preferences(candidate.payload)
                    # An invalidated memory generation is still only last-known;
                    # this path deliberately does not restore its freshness epoch.
                except SnapshotVerificationError:
                    self.discard_candidate(scope)
                    raise
                self._require_authority_epoch(preview_epoch, scope)
                return _LastKnownSnapshotLoad(candidate, preview_epoch)
        if scope.view_key == "flow":
            from .flow_row_store import FlowRowStore

            key = _scope_key(scope)
            with self._authority_lock:
                candidate = self._memory_snapshots.get(key)
                candidate_epoch = self._scope_validation_versions.get(key)
            if (candidate is not None and candidate_epoch == preview_epoch
                    and candidate.manifest.state in {"ready", "verified_empty"}
                    and isinstance(candidate.payload.get("rows"), FlowRowStore)):
                # This remains a read-only preview. Only the subsequent exact
                # online manifest comparison can validate the new load cycle.
                _verify_snapshot(candidate, expected=candidate.manifest)
                envelope = candidate
        prepared = None
        if envelope is None:
            owned_reader = getattr(self._cache, "_load_current", None)
            if (consume_fresh is None
                    or any(getattr(getattr(self._cache, name, None), "__func__", None)
                           is not getattr(VerifiedSnapshotStore, name)
                           for name in ("load_current", "_load_current", "_decode_payload", "_decode_stored_payload",
                                        "_verify_restored_flow", "_validated_flow_view"))):
                # Custom cache loaders retain their public behavior and cannot
                # turn externally supplied envelopes into owned decode results.
                # Decoder overrides can retain aliases even with standard readers.
                envelope = self._cache.load_current(scope)
            else:
                def consume_current(fresh, head_digest=None):
                    nonlocal prepared
                    view = consume_fresh(fresh, head_digest)
                    if view is not None:
                        prepared = _LastKnownSnapshotLoad(fresh, preview_epoch, view)

                if prepare_grouped_display and scope.view_key == "flow" and type(self._cache) is VerifiedSnapshotStore:
                    from concurrent.futures import ThreadPoolExecutor

                    # Session and scope checks precede either read. Both must
                    # finish before a verified view leaves this method.
                    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="flow-preview") as pool:
                        projection = pool.submit(self._cache._read_grouped_flow_projection, scope)
                        envelope = owned_reader(scope, consume_fresh=consume_current)
                        if prepared is not None and isinstance(prepared.validated_view.rows, FlowRowStore):
                            prepared.validated_view.rows._prepared_display_read = projection.result()
                else:
                    envelope = owned_reader(scope, consume_fresh=consume_current)
        if envelope is None:
            envelope = self._read_packaged_edition(scope, cached_only=cached_key_only)
            cycle = getattr(self._snapshot_load_local, "cycle", None)
            if cycle is not None and envelope is not None:
                cycle["edition_base"] = envelope
        if envelope is None:
            return None
        paging = envelope.payload.get("paging") or {}
        if envelope.payload.get("query_hash") or paging.get("query_hash"):
            return None
        if scope.view_key == "flow" and (
            len(envelope.payload.get("rows") or ()) != envelope.manifest.total_count
            or paging.get("has_more")
        ):
            envelope = self._cache.load_complete_flow_delta(envelope.manifest) or self._cache.load_complete_flow(envelope.manifest)
        if envelope is None or envelope.manifest.state not in {"ready", "verified_empty"}:
            return None
        if prepared is None or prepared.envelope is not envelope:
            _validate_authoritative_snapshot_payload(
                envelope, expected_scope=scope,
                authorized_project_ids=self._authorized_project_ids,
            )
        self._require_authority_epoch(preview_epoch, scope)
        cycle = getattr(self._snapshot_load_local, "cycle", None)
        if cycle is not None and scope.view_key == "flow":
            from .flow_row_store import FlowRowStore

            if isinstance(envelope.payload.get("rows"), FlowRowStore):
                self._require_authority_epoch(preview_epoch, scope)
                cycle["preview"] = (preview_epoch, ready, self._authorized_project_ids, envelope)
                if prepared is not None and prepared.envelope is envelope:
                    view = prepared.validated_view
                    footer = view.presentation["metadata"].get("authoritative_footer")
                    if (view.result_content_hash == envelope.manifest.full_content_hash
                            and footer == envelope.manifest.authoritative_footer):
                        # The standard block reader freezes all nested metadata and
                        # rows. Keep private copies of the view's mutable containers.
                        cycle["owned_flow_view"] = replace(prepared, validated_view=deepcopy(view))
        if prepared is not None and prepared.envelope is envelope:
            return prepared
        return _LastKnownSnapshotLoad(envelope, preview_epoch)

    def load_cached_complete_snapshot(self, scope: CloudScope) -> SnapshotEnvelope | None:
        """Return a fully closed FLOW cursor chain without any network request."""

        if scope.view_key != "flow":
            return None
        current = self._memory_snapshots.get(_scope_key(scope))
        if current is None:
            return None
        online_manifest = current.manifest
        if bool(current.payload.get("complete")) and len(
            current.payload.get("rows") or ()
        ) == current.manifest.total_count:
            complete = current
        else:
            online_manifest = self._adapter.fetch_snapshot_manifest(scope)
            _validate_manifest(online_manifest)
            complete = self._cache.load_complete_flow_delta(
                online_manifest
            ) or self._cache.load_complete_flow(online_manifest)
        if complete is None:
            return None
        complete = _bind_authoritative_footer(complete, online_manifest)
        _validate_authoritative_snapshot_payload(
            complete,
            expected_scope=scope,
            authorized_project_ids=self._authorized_project_ids,
        )
        # Legacy delta application builds its byte inventory only when needed.
        # Opening an already verified complete snapshot must not retain another
        # whole-table encoded representation beside the immutable row store.
        scope_key = _scope_key(scope)
        self._memory_snapshots[scope_key] = complete
        cache_base = self._cache.current_manifest(scope)
        if cache_base is not None:
            self._flow_delta_bases.setdefault(scope_key, cache_base)
        self._flow_delta_rows.setdefault(scope_key, {})
        return complete

    def _ensure_flow_content_inventory(self, envelope: SnapshotEnvelope) -> dict[str, Any]:
        scope_key = _scope_key(envelope.manifest.scope)
        existing = self._flow_content_inventories.get(scope_key)
        if (
            existing is not None
            and existing.get("revision") == envelope.manifest.revision
            and existing.get("event_sequence") == envelope.manifest.event_sequence
            and existing.get("full_content_hash") == envelope.manifest.full_content_hash
        ):
            return existing
        rows = list(envelope.payload.get("rows") or ())
        if len(rows) != envelope.manifest.total_count:
            raise SnapshotVerificationError("complete FLOW inventory count is invalid")
        content_parts: list[bytes] = []
        content_ranges: list[tuple[int, int]] = []
        content_offset = 0
        record_positions: dict[int, list[int]] = {}
        row_positions: dict[str, int] = {}
        for index, row in enumerate(rows):
            encoded = base64.b64encode(_canonical_flow_row_bytes(row)) + b"\n"
            content_parts.append(encoded)
            content_ranges.append((content_offset, content_offset + len(encoded)))
            content_offset += len(encoded)
            row_key = str(row.get("row_key") or "")
            if not row_key or row_key in row_positions:
                raise SnapshotVerificationError("complete FLOW inventory identity is duplicated")
            row_positions[row_key] = index
            values = row.get("values")
            values = values if isinstance(values, Mapping) else {}
            try:
                record_id = int(values.get("record_id") or row.get("record_id") or 0)
            except (TypeError, ValueError):
                record_id = 0
            if record_id > 0:
                record_positions.setdefault(record_id, []).append(index)
        content_blob = b"".join(content_parts)
        actual_hash = hashlib.sha256(content_blob).hexdigest()
        if actual_hash != envelope.manifest.full_content_hash:
            raise SnapshotVerificationError("complete FLOW inventory hash is invalid")
        inventory = {
            "revision": envelope.manifest.revision,
            "event_sequence": envelope.manifest.event_sequence,
            "full_content_hash": actual_hash,
            "content_blob": content_blob,
            "content_ranges": tuple(content_ranges),
            "record_positions": record_positions,
            "row_positions": row_positions,
        }
        self._flow_content_inventories[scope_key] = inventory
        return inventory

    def _try_apply_complete_flow_event(
        self,
        scope: CloudScope,
        event: ChangeEvent,
        *,
        invalidation_version: int,
        publication_pending: bool = False,
    ) -> SnapshotEnvelope | None:
        if scope.view_key != "flow":
            return None
        scalar_legacy_event = (event.entity_type, event.field_key) in {
            ("cell_state", "include_in_dynamic"), ("flow_amount_override", "amount"),
            ("flow_amount_override", "flow_amount"), ("split_row", "split_amount"),
        }
        deferred_code_event = (event.entity_type, event.field_key) == ("split_row", "recognized_cost_code")
        deferred_job_event = (event.entity_type == "compute_job" and isinstance(event.payload, Mapping)
                              and not event.payload.get("source_key"))
        if deferred_code_event and publication_pending:
            # Another unapplied edit cannot attest completion of the pending
            # publication. Keep observing it without consuming a recovery read.
            return None
        if not scalar_legacy_event and not deferred_code_event and not deferred_job_event:
            return None  # Reject before manifest I/O or a complete-row inventory.
        current = self._memory_snapshots.get(_scope_key(scope))
        if current is None or not bool(current.payload.get("complete")):
            return None
        if not isinstance(current.payload.get("paging"), Mapping):
            return None
        event_payload = dict(event.payload) if isinstance(event.payload, Mapping) else {}
        embedded_manifest = event_payload.get("_snapshot_manifest")
        manifest = (
            _manifest_from_payload(scope, embedded_manifest)
            if isinstance(embedded_manifest, Mapping)
            else self._adapter.fetch_snapshot_manifest(scope)
        )
        _validate_manifest(manifest)
        if manifest.scope != scope or manifest.event_sequence < int(event.sequence):
            raise SnapshotVerificationError("incremental FLOW manifest identity is stale")
        if not scalar_legacy_event:
            # Deferred code edits and their jobs can still be awaiting financial
            # publication. Observe that rejection before advancing the cursor;
            # an ACK/event hash is not a verified complete snapshot. Current
            # atomic edits consume their committed_delta before this fallback.
            return None
        inventory = self._ensure_flow_content_inventory(current)
        source_rows = list(current.payload.get("rows") or ())
        rows = list(source_rows)
        if manifest.total_count != current.manifest.total_count:
            return None
        authoritative_footer = (
            dict(embedded_manifest.get("authoritative_footer") or {})
            if isinstance(embedded_manifest, Mapping)
            else {}
        )
        if not authoritative_footer:
            return None
        changed_rows: dict[str, dict[str, Any]] = {}
        replacement_lines: dict[int, bytes] = {}

        def register_replacement(position: int, row: dict[str, Any]) -> None:
            rows[position] = row
            replacement_lines[position] = (
                base64.b64encode(_canonical_flow_row_bytes(row)) + b"\n"
            )
            changed_rows[str(row.get("row_key") or "")] = row

        if event.entity_type == "cell_state" and event.field_key == "include_in_dynamic":
            authoritative = event_payload
            try:
                record_id = int(authoritative.get("record_id") or 0)
            except (TypeError, ValueError):
                return None
            if record_id <= 0 or str(authoritative.get("column") or "") != "include_in_dynamic":
                return None
            positions = list(inventory["record_positions"].get(record_id) or ())
            if not positions:
                return None
            raw_override = str(authoritative.get("value") or "").strip()
            revision = int(authoritative.get("revision") or event.revision or 0)
            for position in positions:
                row = dict(source_rows[position])
                values = dict(row.get("values") or {})
                values["_source_include_in_dynamic"] = raw_override
                effective_token = (
                    "yes"
                    if effective_in_dynamic(
                        values.get("flow_type"),
                        values.get("flow_status") or values.get("status"),
                        raw_override,
                    )
                    else "no"
                )
                values["include_in_dynamic"] = (
                    normalised_in_dynamic(effective_token)
                    if manifest.presentation_contract_version
                    == LEGACY_PRESENTATION_CONTRACT_VERSION
                    else effective_token
                )
                values["cell_state_revision"] = revision
                row["values"] = values
                field_revisions = dict(row.get("field_revisions") or {})
                field_revisions["include_in_dynamic"] = revision
                row["field_revisions"] = field_revisions
                mutations = dict(row.get("field_mutations") or {})
                descriptor = dict(mutations.get("include_in_dynamic") or {})
                if descriptor:
                    descriptor["expected_revision"] = revision
                    mutations["include_in_dynamic"] = descriptor
                    row["field_mutations"] = mutations
                register_replacement(position, row)
        elif event.entity_type == "flow_amount_override" and event.field_key in {
            "amount",
            "flow_amount",
        }:
            authoritative = event_payload
            try:
                record_id = int(authoritative.get("record_id") or 0)
                revision = int(
                    authoritative.get("authoritative_revision")
                    or event.revision
                    or 0
                )
            except (TypeError, ValueError):
                return None
            if record_id <= 0 or revision <= 0 or authoritative.get("flow_amount") is None:
                return None
            positions = list(inventory["record_positions"].get(record_id) or ())
            if not positions:
                return None
            for position in positions:
                row = dict(source_rows[position])
                values = dict(row.get("values") or {})
                values["flow_amount"] = authoritative["flow_amount"]
                values["flow_amount_override_revision"] = revision
                row["values"] = values
                field_revisions = dict(row.get("field_revisions") or {})
                field_revisions["flow_amount"] = revision
                row["field_revisions"] = field_revisions
                mutations = dict(row.get("field_mutations") or {})
                descriptor = dict(mutations.get("flow_amount") or {})
                if descriptor:
                    descriptor["expected_revision"] = revision
                    mutations["flow_amount"] = descriptor
                    row["field_mutations"] = mutations
                register_replacement(position, row)
        elif event.entity_type == "split_row" and event.field_key == "split_amount":
            authoritative = event_payload
            row_id = str(authoritative.get("row_id") or event.entity_id or "").strip()
            if not row_id or (
                str(event.entity_id or "").strip()
                and str(event.entity_id).strip() != row_id
            ):
                return None
            position = inventory["row_positions"].get(row_id)
            try:
                revision = int(authoritative.get("revision") or event.revision or 0)
            except (TypeError, ValueError):
                return None
            if position is None or revision <= 0 or authoritative.get("split_amount") is None:
                return None
            row = dict(source_rows[position])
            values = dict(row.get("values") or {})
            values["split_amount"] = authoritative["split_amount"]
            row["values"] = values
            row["row_revision"] = revision
            field_revisions = dict(row.get("field_revisions") or {})
            mutations = dict(row.get("field_mutations") or {})
            for field_name, raw_descriptor in tuple(mutations.items()):
                descriptor = dict(raw_descriptor) if isinstance(raw_descriptor, Mapping) else {}
                if (
                    str(descriptor.get("entity_type") or "") == "split_row"
                    and str(descriptor.get("entity_id") or "") == row_id
                    and str(descriptor.get("revision_scope") or "row").casefold()
                    == "row"
                ):
                    descriptor["expected_revision"] = revision
                    mutations[field_name] = descriptor
                    field_revisions[field_name] = revision
            field_revisions["split_amount"] = revision
            row["field_revisions"] = field_revisions
            row["field_mutations"] = mutations
            register_replacement(position, row)
        else:
            return None
        content_blob = bytes(inventory["content_blob"])
        content_ranges = list(inventory["content_ranges"])
        parts: list[bytes] = []
        previous_end = 0
        for position in sorted(replacement_lines):
            start, end = content_ranges[position]
            parts.extend((content_blob[previous_end:start], replacement_lines[position]))
            previous_end = end
        parts.append(content_blob[previous_end:])
        updated_content_blob = b"".join(parts)
        if hashlib.sha256(updated_content_blob).hexdigest() != manifest.full_content_hash:
            return None
        line_lengths = [end - start for start, end in content_ranges]
        for position, encoded in replacement_lines.items():
            line_lengths[position] = len(encoded)
        content_ranges = []
        content_offset = 0
        for line_length in line_lengths:
            content_ranges.append((content_offset, content_offset + line_length))
            content_offset += line_length
        payload = dict(current.payload)
        payload["rows"] = rows
        payload["complete"] = True
        payload["incremental_rows"] = list(changed_rows.values())
        payload["incremental_verified"] = True
        payload["projection_revision"] = manifest.revision
        payload["state"] = manifest.state
        payload["presentation_contract_version"] = manifest.presentation_contract_version
        payload["missing_requirements"] = list(manifest.missing_requirements)
        presentation = dict(payload.get("presentation") or {})
        metadata = dict(presentation.get("metadata") or {})
        metadata["authoritative_footer"] = authoritative_footer
        presentation["metadata"] = metadata
        payload["presentation"] = presentation
        payload["paging"] = {
            **dict(payload.get("paging") or {}),
            "cursor": "",
            "next_cursor": "",
            "has_more": False,
            "page_count": len(rows),
            "total_count": manifest.total_count,
            "base_total_count": manifest.total_count,
            "logical_hash": manifest.logical_hash,
            "base_logical_hash": manifest.logical_hash,
            "query_hash": "",
            "full_content_hash": manifest.full_content_hash,
            "result_content_hash": manifest.full_content_hash,
        }
        merged_manifest = manifest
        activated = SnapshotEnvelope(manifest=merged_manifest, payload=payload)
        scope_key = _scope_key(scope)
        base_manifest = self._flow_delta_bases.setdefault(scope_key, current.manifest)
        cumulative_rows = self._flow_delta_rows.setdefault(scope_key, {})
        cumulative_rows.update(changed_rows)
        self._cache.activate_flow_delta(
            base_manifest=base_manifest,
            manifest=manifest,
            changed_rows=cumulative_rows,
            authoritative_footer=authoritative_footer,
        )
        self._memory_snapshots[scope_key] = activated
        self._memory_snapshot_pages = {
            key: page
            for key, page in self._memory_snapshot_pages.items()
            if key[0] != scope_key
        }
        self._known_hashes[scope_key] = manifest.content_hash
        self._flow_content_inventories[scope_key] = {
            **inventory,
            "revision": manifest.revision,
            "event_sequence": manifest.event_sequence,
            "full_content_hash": manifest.full_content_hash,
            "content_blob": updated_content_blob,
            "content_ranges": tuple(content_ranges),
        }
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
            self._require_authority_epoch(invalidation_version, scope)
            return cached
        cached = self._cache.load_page(
            scope,
            cursor=clean_cursor,
            revision=clean_revision,
            logical_hash=clean_logical_hash,
            event_sequence=clean_event_sequence,
        )
        if cached is not None:
            self._require_authority_epoch(invalidation_version, scope)
            self._memory_snapshot_pages[cache_key] = cached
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
        page_logical_hashes = (
            {
                str(paging.get("logical_hash") or ""),
                str(paging.get("base_logical_hash") or ""),
            }
            if clean_cursor.startswith("fq1.") and isinstance(paging, dict)
            else {str(paging.get("logical_hash") or "")}
            if isinstance(paging, dict)
            else set()
        )
        if (
            not isinstance(paging, dict)
            or str(paging.get("cursor") or "") != clean_cursor
            or clean_logical_hash not in page_logical_hashes
        ):
            raise SnapshotVerificationError("snapshot page logical identity mismatch")
        self._require_authority_epoch(invalidation_version, scope)
        activated = self._cache.activate_page(downloaded)
        self._memory_snapshot_pages[cache_key] = activated
        return activated

    def submit_mutation(self, command: MutationCommand, *, expected_user_id: str = "") -> MutationResult:
        ready = self.ensure_session_ready()
        _require_edit_user(ready, expected_user_id)
        _validate_mutation(command)
        result = self._adapter.submit_mutation(command, expected_user_id=ready.user_id)
        if self.ensure_session_ready().user_id != ready.user_id:
            raise CloudRuntimeAuthError("account changed while submitting the edit", code="account_changed")
        _validate_mutation_result(result)
        with self._authority_lock:
            previously_valid = tuple(snapshot for key, snapshot in self._memory_snapshots.items()
                if self._scope_epoch(snapshot.manifest.scope) == self._scope_validation_versions.get(key, 0))
            invalidation_version = self._invalidate_authoritative_dependencies(result.payload)
            # ACK and SSE carry the same committed generation. Serialize their
            # local invalidation/activation so neither can fence out the other
            # halfway through verification and spuriously require a full read.
            # The HTTP request and session checks above remain outside this lock.
            result = self._prepare_committed_financial_candidates(result, command, ready.user_id,
                                                                  invalidation_version=invalidation_version)
            flow_candidates = self._prepare_committed_flow_candidates(result, command, ready.user_id,
                invalidation_version=invalidation_version, previously_valid=previously_valid)
        from .scalar_flow_delta import scalar_flow_display_delta

        return replace(result, flow_display_deltas=tuple(scalar_flow_display_delta(envelope,
            result.payload["committed_delta"]) for envelope in flow_candidates))

    def _prepare_committed_flow_candidates(self, result, command, account_id, *, invalidation_version, previously_valid=()):
        from .scalar_edit_delta import verified_scalar_delta
        from .scalar_flow_delta import prepare_scalar_flow_candidate

        try:
            delta = verified_scalar_delta(result.payload, result.content_hash, client_mutation_id=command.client_mutation_id)
            if delta is None:
                return ()
            with self._authority_lock:
                snapshots = tuple(self._memory_snapshots.values())
            activated = []
            for project, item in delta["projects"].items():
                if not item.get("flow_scope_patches"):
                    continue
                identities = [leaf["row_id"] for leaf in item["upserted_leaves"]] + item["deleted_leaf_ids"]
                if (command.entity_type != "split_row" or identities != [command.entity_id]
                        or item["edited_field"] != (command.field_key or command.payload.get("field_key"))):
                    raise ValueError("scalar FLOW commit differs from submitted edit")
                for snapshot in snapshots:
                    scope = snapshot.manifest.scope
                    if (scope.account_id != account_id or scope.project_id not in {project, "__org__"} or scope.view_key != "flow"
                            or not any(patch.get("scope_key", project) == scope.project_id for patch in item["flow_scope_patches"])):
                        continue
                    events = [event for event in result.scope_events if event.scope_key == project]
                    if len(events) != 1:
                        continue
                    # An SSE may have installed this exact target before its
                    # ACK arrived. Only a still-current, previously valid scope
                    # may retain authority; a stale matching root is insufficient.
                    if (any(snapshot is value for value in previously_valid)
                            and snapshot.manifest.event_sequence >= events[0].event_sequence
                            and any(patch["receipt"]["target_root"] == snapshot.manifest.content_hash
                                    and patch["receipt"]["target_revision"] == snapshot.manifest.revision
                                    and tuple(patch["project_ids"]) == scope.project_ids for patch in item["flow_scope_patches"])):
                        with self._authority_lock:
                            if (not self._closed and self._scope_epoch(scope) == invalidation_version
                                    and self._memory_snapshots.get(_scope_key(scope)) is snapshot):
                                self._mark_scope_validated(scope, invalidation_version)
                                activated.append(snapshot)
                        continue
                    target = prepare_scalar_flow_candidate(snapshot, item, operation_id=delta["operation_id"],
                        publication=delta["flow_publication"], event=events[0])
                    if target is None:
                        continue
                    with self._authority_lock:
                        key = _scope_key(scope)
                        if (self._closed or self._scope_epoch(scope) != invalidation_version
                                or self._memory_snapshots.get(key) is not snapshot):
                            continue
                        target = self._cache.commit_flow_candidate(target, base=snapshot)
                        self._memory_snapshots[key] = target
                        self._known_hashes[key] = target.manifest.content_hash
                        self._mark_scope_validated(scope, invalidation_version)
                        activated.append(target)
            return tuple(activated)
        except (ValueError, TypeError, KeyError) as exc:
            raise SnapshotVerificationError("committed scalar FLOW verification failed") from exc

    def _prepare_committed_financial_candidates(self, result, command, account_id, *, invalidation_version=None):
        from .project_facts import CANONICAL_FINANCIAL_SCHEMA
        from .scalar_edit_delta import (
            ScalarDeltaBaseMismatch,
            apply_financial_values,
            apply_scalar_project_leaves,
            assemble_scalar_project_candidate,
            attach_scalar_flow_identity,
            attach_scalar_presentation,
            attach_scalar_project_authority,
            attach_scalar_supplier_masters,
            require_scalar_leaf_base,
            retain_financial_values,
            verified_scalar_delta,
            verify_scalar_candidate_content,
        )

        try:
            delta = verified_scalar_delta(result.payload, result.content_hash, client_mutation_id=command.client_mutation_id)
            if delta is None:
                return result
            expected_field = command.field_key or command.payload.get("field_key")
            candidates = []
            with self._authority_lock:
                snapshots = tuple(self._memory_snapshots.values())
            for project, item in delta["projects"].items():
                identities = [leaf["row_id"] for leaf in item["upserted_leaves"]] + item["deleted_leaf_ids"]
                if (command.entity_type != "split_row" or identities != [command.entity_id]
                        or item["edited_field"] != expected_field):
                    raise ValueError("scalar commit does not match the submitted edit")
                if "financial" not in item and "unchanged_financial_ref" not in item:
                    continue
                matches = [snapshot for snapshot in snapshots
                    if snapshot.manifest.scope.account_id == account_id
                    and snapshot.manifest.scope.view_key == "project_facts"
                    and snapshot.manifest.scope.project_id == project
                    and snapshot.payload.get("schema_version") == CANONICAL_FINANCIAL_SCHEMA]
                if len(matches) != 1:
                    continue  # Complete authority is still required when no unique base is cached.
                snapshot = matches[0]
                scope_events = [event for event in result.scope_events if event.scope_key == project]
                if len(scope_events) != 1:
                    continue  # Legacy/unbound receipts cannot advance a complete project generation.
                event = scope_events[0]
                if (event.previous_scope_sequence is None
                        or snapshot.manifest.event_sequence >= event.event_sequence):
                    continue  # Legacy or already-covered receipts cannot advance this generation.
                sequence_gap = snapshot.manifest.event_sequence < event.previous_scope_sequence
                if sequence_gap and "content_delta" not in item:
                    continue  # Legacy receipts still require the preceding events.
                if "dictionary_refs" in item and item["dictionary_refs"] != snapshot.payload.get("dictionary_refs"):
                    continue  # A valid ACK can depend on a newer dictionary than this cached generation.
                if "display_context_refs" in item and item["display_context_refs"] != snapshot.payload.get("display_context_refs"):
                    continue  # Contract context cannot be borrowed from another committed generation.
                rows = snapshot.payload.get("scope", {}).get("project_financial_rows", ())
                if len(rows) != 1 or rows[0].get("project_id") != project:
                    raise ValueError("cached scalar financial scope is invalid")
                try:
                    require_scalar_leaf_base(snapshot.payload, item)
                    if "financial" in item:
                        candidate = apply_financial_values(rows[0]["values"], item["financial"],
                            org_id=snapshot.manifest.scope.org_id, project_id=project)
                    else:
                        candidate = retain_financial_values(rows[0]["values"], item["unchanged_financial_ref"],
                            org_id=snapshot.manifest.scope.org_id, project_id=project)
                    candidate = attach_scalar_presentation(candidate, item, snapshot.payload["scope"])
                    candidate = apply_scalar_project_leaves(candidate, item, snapshot.payload)
                    candidate = attach_scalar_flow_identity(candidate, item, snapshot.payload)
                    candidate = attach_scalar_supplier_masters(candidate, item, snapshot.payload)
                    candidate = attach_scalar_project_authority(candidate, item, snapshot.payload)
                    candidate = assemble_scalar_project_candidate(candidate, item, snapshot.payload)
                    candidate = verify_scalar_candidate_content(candidate, item, snapshot.payload, operation_id=delta["operation_id"])
                except ScalarDeltaBaseMismatch:
                    continue  # ACK/SSE may arrive after a newer independently verified generation.
                if sequence_gap and candidate.project_store is None:
                    continue  # Only exact base-root/publication/delta verification can bridge metadata.
                if candidate.project_store is not None and invalidation_version is not None:
                    target = SnapshotEnvelope(replace(snapshot.manifest,
                        revision=candidate.project_store["revision"], content_hash_schema="project_bucket_root.v2",
                        content_hash=candidate.project_store.bucket_index.root, event_sequence=event.event_sequence),
                        candidate.project_store)
                    with self._authority_lock:
                        key = _scope_key(snapshot.manifest.scope)
                        if (self._closed or self._scope_epoch(snapshot.manifest.scope) != invalidation_version
                                or self._memory_snapshots.get(key) is not snapshot):
                            continue
                        activated = self._cache.commit_project_candidate(target, base=snapshot)
                        self._memory_snapshots[key] = activated
                        self._known_hashes[key] = activated.manifest.content_hash
                        self._mark_scope_validated(activated.manifest.scope, invalidation_version)
                candidates.append(candidate)
            return replace(result, financial_candidates=tuple(candidates))
        except (ValueError, TypeError, KeyError) as exc:
            raise SnapshotVerificationError("committed scalar delta verification failed") from exc

    def get_edit_history(self, *, expected_user_id: str = "") -> dict[str, Any]:
        ready = self.ensure_session_ready()
        _require_edit_user(ready, expected_user_id)
        from costflow.services.edit_history_protocol import verified_history

        result = verified_history(self._adapter.get_edit_history(expected_user_id=ready.user_id))
        if self.ensure_session_ready().user_id != ready.user_id:
            raise CloudRuntimeAuthError("account changed while loading personal history", code="account_changed")
        return result

    def get_mutation_receipt(self, request: dict[str, Any], *, expected_user_id: str = "") -> dict[str, Any]:
        ready = self.ensure_session_ready()
        _require_edit_user(ready, expected_user_id)
        from .pending_edit import edit_commands

        edit_commands(request)
        result = self._adapter.get_mutation_receipt(request, expected_user_id=ready.user_id)
        if self.ensure_session_ready().user_id != ready.user_id:
            raise CloudRuntimeAuthError("account changed while confirming an edit", code="account_changed")
        if result["state"] == "committed":
            self._mark_all_scopes_invalidated()
        return result

    def submit_mutations(self, commands: tuple[MutationCommand, ...], *, expected_user_id: str = "") -> tuple[MutationResult, ...]:
        ready = self.ensure_session_ready()
        _require_edit_user(ready, expected_user_id)
        if not commands:
            raise ValueError("an atomic edit batch cannot be empty")
        for command in commands:
            _validate_mutation(command)
        results = tuple(self._adapter.submit_mutations(commands, expected_user_id=ready.user_id))
        if self.ensure_session_ready().user_id != ready.user_id:
            raise CloudRuntimeAuthError("account changed while submitting the edit batch", code="account_changed")
        if len(results) != len(commands):
            raise SnapshotVerificationError("atomic edit response omitted a result")
        for result in results:
            _validate_mutation_result(result)
        for result in results:
            self._invalidate_authoritative_dependencies(result.payload)
        return results

    def move_edit_history(self, request: dict[str, Any], *, expected_user_id: str = "") -> dict[str, Any]:
        ready = self.ensure_session_ready()
        _require_edit_user(ready, expected_user_id)
        from costflow.services.edit_history_protocol import verified_history

        result = self._adapter.move_edit_history(request, expected_user_id=ready.user_id)
        if self.ensure_session_ready().user_id != ready.user_id:
            raise CloudRuntimeAuthError("account changed while restoring personal history", code="account_changed")
        verified = verified_history(result.get("history"))
        if result.get("direction") != request.get("direction") or verified["revision"] != request["expected_revision"] + 1:
            raise SnapshotVerificationError("history move response does not match the request")
        self._mark_all_scopes_invalidated()
        return {**result, "history": verified}

    def list_recoverable_mutations(
        self,
        *,
        limit: int = 100,
    ) -> tuple[RecoverableMutation, ...]:
        self.ensure_session_ready()
        items = self._adapter.list_recoverable_mutations(limit=limit)
        for item in items:
            _validate_recoverable_mutation(item)
        return tuple(items)

    def _try_apply_source_flow_event(self, scope, event):
        """Activate an authenticated source successor over its exact cached root."""
        from .source_flow_delta import prepare_source_flow_candidate, source_flow_event_patch

        try:
            patch = source_flow_event_patch(scope, event)
            if patch is None:
                return None
            key = _scope_key(scope)
            with self._authority_lock:
                current = self._memory_snapshots.get(key)
                if self._closed or current is None:
                    return None
                epoch = self._scope_epoch(scope)
                if (epoch == self._scope_validation_versions.get(key, 0)
                        and current.manifest.event_sequence >= event.sequence):
                    return ()
            target = prepare_source_flow_candidate(current, patch,
                operation_id=event.operation_id, event_sequence=event.sequence)
            if target is None:
                return None
            with self._authority_lock:
                if (self._closed or self._scope_epoch(scope) != epoch
                        or self._memory_snapshots.get(key) is not current):
                    return None
                target = self._cache.commit_flow_candidate(target, base=current)
                self._memory_snapshots[key] = target
                self._known_hashes[key] = target.manifest.content_hash
                self._mark_scope_validated(scope, epoch)
                return (target,)
        except (ValueError, TypeError, KeyError) as exc:
            raise SnapshotVerificationError("source FLOW event verification failed") from exc

    def _try_apply_scalar_flow_event(self, scope, event):
        """Consume the same complete-root receipt over ACK or scoped SSE."""
        from .scalar_edit_delta import verified_scalar_delta

        if (scope.view_key != "flow" or event.entity_type != "split_row"
                or not event.client_mutation_id or not isinstance(event.payload, dict)
                or "committed_delta" not in event.payload):
            return None
        try:
            delta = verified_scalar_delta(event.payload, event.content_hash, client_mutation_id=event.client_mutation_id)
            if delta is None or not any(item.get("flow_scope_patches") for item in delta["projects"].values()):
                return None
            if scope.project_id == "__org__" and not any(
                    patch.get("scope_key") == "__org__" for item in delta["projects"].values() for patch in item.get("flow_scope_patches", [])):
                return None  # No admitted complete organization baseline: reconcile normally.
            if ((scope.project_id != "__org__" and set(delta["projects"]) != {scope.project_id})
                    or delta["operation_id"] != event.operation_id):
                raise ValueError("scalar FLOW event authority mismatch")
        except (ValueError, TypeError, KeyError) as exc:
            raise SnapshotVerificationError("scalar FLOW event verification failed") from exc
        result = MutationResult(event.revision, event.content_hash, event.sequence, event.payload,
            scope_events=(MutationScopeEvent(event.scope_key or scope.project_id, event.sequence, event.previous_scope_sequence),))
        command = MutationCommand(event.operation, event.entity_type, event.entity_id, field_key=event.field_key,
            expected_revision=event.revision, client_mutation_id=event.client_mutation_id)
        _validate_mutation_result(result)
        key = _scope_key(scope)
        with self._authority_lock:
            current = self._memory_snapshots.get(key)
            if self._closed or current is None:
                return None
            if (self._scope_epoch(scope) == self._scope_validation_versions.get(key, 0)
                    and current.manifest.event_sequence >= event.sequence):
                return ()
            epoch = self._invalidate_authoritative_dependencies(event.payload)
            return self._prepare_committed_flow_candidates(result, command, scope.account_id,
                                                           invalidation_version=epoch) or None

    def _try_apply_project_event(self, scope, event):
        """Use the scalar ACK verifier for a scope-bound server notification."""
        from .project_fact_store import ProjectFactStore
        from .scalar_edit_delta import verified_scalar_delta

        if (event.entity_type != "split_row" or not event.client_mutation_id
                or not isinstance(event.payload, dict) or "committed_delta" not in event.payload):
            return None
        facts_scope = self._project_facts_scope(scope) if self._uses_project_facts(scope) else scope
        if facts_scope.view_key != "project_facts":
            return None
        try:
            delta = verified_scalar_delta(event.payload, event.content_hash, client_mutation_id=event.client_mutation_id)
        except (ValueError, TypeError, KeyError) as exc:
            raise SnapshotVerificationError("project event delta verification failed") from exc
        if delta is None or set(delta["projects"]) != {facts_scope.project_id}:
            raise SnapshotVerificationError("project event has a different authority scope")
        if delta["operation_id"] != event.operation_id:
            raise SnapshotVerificationError("project event operation binding mismatch")
        key = _scope_key(facts_scope)
        with self._authority_lock:
            current = self._memory_snapshots.get(key)
            if self._closed or current is None or not isinstance(current.payload, ProjectFactStore):
                return None
            if (self._scope_epoch(facts_scope) == self._scope_validation_versions.get(key, 0)
                    and current.manifest.event_sequence >= event.sequence):
                return ()  # ACK or a later verified event already covers this sequence.
        command = MutationCommand(event.operation, event.entity_type, event.entity_id,
            field_key=event.field_key, expected_revision=event.revision,
            client_mutation_id=event.client_mutation_id)
        result = MutationResult(event.revision, event.content_hash, event.sequence, event.payload,
            scope_events=(MutationScopeEvent(facts_scope.project_id, event.sequence, event.previous_scope_sequence),))
        _validate_mutation_result(result)
        invalidation_version = self._invalidate_authoritative_dependencies(event.payload)
        prepared = self._prepare_committed_financial_candidates(result, command, scope.account_id,
                                                               invalidation_version=invalidation_version)
        applied = tuple(candidate for candidate in prepared.financial_candidates if candidate.project_store is not None)
        return applied or None

    def _retain_metadata_cursor(self, scope, event, observed_sequence):
        """Bridge consumed metadata without blessing an unresolved business gap."""
        from .flow_row_store import FlowRowStore
        from .project_fact_store import ProjectFactStore

        target_scope = self._project_facts_scope(scope) if self._uses_project_facts(scope) else scope
        key = _scope_key(target_scope)
        with self._authority_lock:
            current = self._memory_snapshots.get(key)
            if self._closed or current is None:
                return
            root_flow = (target_scope.view_key == "flow"
                         and current.manifest.content_hash_schema == "flow_bucket_root.v1"
                         and current.payload.get("complete") is True
                         and isinstance(current.payload.get("rows"), FlowRowStore))
            if (not (isinstance(current.payload, ProjectFactStore) or root_flow)
                    or self._scope_epoch(target_scope) != self._scope_validation_versions.get(key, 0)
                    or not observed_sequence <= current.manifest.event_sequence < event.sequence):
                return
            updated = self._cache.advance_metadata_cursor(current, sequence=event.sequence)
            self._memory_snapshots[key] = updated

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
            self._invalidate_authoritative_dependencies({"invalidation": status.invalidation})
        return status

    def cancel_job(self, job_id: str) -> JobStatus:
        self.ensure_session_ready()
        clean_job_id = str(job_id or "").strip()
        if not clean_job_id:
            raise ValueError("job_id is required")
        status = self._adapter.cancel_job(clean_job_id)
        _validate_job_status(status, expected_job_id=clean_job_id)
        self._invalidate_authoritative_dependencies({"invalidation": status.invalidation})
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
        observed_sequence = last_sequence
        publication_observation_pending = False
        source_wait = None
        reconnect_attempts = 0
        revalidate_after_reconnect = False
        failure_announced = ""
        publication_wait_announced = False
        while stop_event is None or not stop_event.is_set():
            try:
                if revalidate_after_reconnect:
                    # Preparation only admits contiguous events on the original
                    # stream. A verified replacement does not renew that wait.
                    source_wait = None
                    known_hash = self._known_hashes.get(_scope_key(scope), "")
                    snapshot = self.load_authoritative_snapshot(scope)
                    last_sequence = snapshot.manifest.event_sequence
                    observed_sequence = last_sequence
                    publication_observation_pending = False
                    reconnect_attempts = 0
                    revalidate_after_reconnect = False
                    failure_announced = ""
                    publication_wait_announced = False
                    yield ChangeEvent(
                        sequence=last_sequence,
                        scope=scope,
                        revision=snapshot.manifest.revision,
                        content_hash=snapshot.manifest.content_hash,
                        event_type="snapshot_reloaded",
                        payload=snapshot.payload,
                        source_status_refresh=True,
                        previous_content_hash=known_hash,
                    )
                    continue
                if admission_event is not None:
                    admission_event.clear()
                observed_sequence = last_sequence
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
                    if event.sequence <= observed_sequence:
                        continue
                    self._schedule_business_records(scope, changed=True)
                    known_hash = self._known_hashes.get(_scope_key(scope), "")
                    gap = (event.sequence != observed_sequence + 1
                           and event.previous_visible_sequence != observed_sequence)
                    from .source_flow_delta import source_flow_preparation

                    try:
                        with self._authority_lock:
                            current = self._memory_snapshots.get(_scope_key(scope))
                        preparation = source_flow_preparation(scope, event, current)
                    except (ValueError, TypeError, KeyError) as exc:
                        raise SnapshotVerificationError("source FLOW preparation verification failed") from exc
                    if preparation is not None and not gap:
                        source_wait = (preparation, time.monotonic() + 5.0)
                        self._mark_scope_invalidated(scope)
                    waiting = source_wait is not None and not gap
                    if waiting:
                        pending = source_wait[0]
                        waiting = (event.operation_id == pending["operation_id"] and (
                            preparation is not None
                            or event.operation == "import" and event.entity_type == "source_rows" and event.entity_id == pending["source_key"]
                            or event.operation == "projection_job_completed" and event.entity_type == "compute_job"
                                and isinstance(event.payload, dict) and event.payload.get("source_key") == pending["source_key"]))
                    if waiting:
                        observed_sequence = event.sequence
                        publication_observation_pending = True
                        # Expiry changes visible availability, not the causal
                        # identity of this still-contiguous source operation.
                        # Never race its verified final delta with a full read.
                        expired = time.monotonic() >= source_wait[1]
                        yield replace(event, event_type="snapshot_unavailable" if expired else "snapshot_pending",
                            publication_pending_code="source_flow_timeout" if expired else "source_flow_preparing")
                        continue
                    source_wait = None
                    if event.entity_type in {"source_metadata", "edit_history"}:
                        # Metadata notifications are not business-view hashes. A
                        # missing sequence still requires normal reconciliation.
                        if gap:
                            self._mark_all_scopes_invalidated()
                            snapshot = self.load_authoritative_snapshot(scope)
                            last_sequence = snapshot.manifest.event_sequence
                            observed_sequence = last_sequence
                            publication_observation_pending = False
                            yield ChangeEvent(
                                sequence=last_sequence,
                                scope=scope,
                                revision=snapshot.manifest.revision,
                                content_hash=snapshot.manifest.content_hash,
                                event_type="snapshot_reloaded",
                                payload=snapshot.payload,
                                source_status_refresh=True,
                                previous_content_hash=known_hash,
                            )
                        else:
                            if not publication_observation_pending:
                                self._retain_metadata_cursor(scope, event, observed_sequence)
                            observed_sequence = event.sequence
                            if not publication_observation_pending:
                                last_sequence = observed_sequence
                        yield event
                        continue
                    source_candidates = self._try_apply_source_flow_event(scope, event)
                    if source_candidates is not None:
                        last_sequence = observed_sequence = event.sequence
                        publication_observation_pending = False
                        if source_candidates:
                            snapshot, = source_candidates
                            patch, = event.payload["source_flow_delta"]["patches"]
                            yield replace(event, revision=snapshot.manifest.revision,
                                content_hash=snapshot.manifest.content_hash, event_type="snapshot_reloaded",
                                payload=snapshot.payload, previous_content_hash=known_hash, source_status_refresh=True,
                                flow_display_delta=FlowDisplayDelta(patch["receipt"]["base_root"], snapshot,
                                    tuple(patch["upserts"]), tuple(patch["deletes"]), source_update=True))
                        continue
                    flow_candidates = self._try_apply_scalar_flow_event(scope, event)
                    if flow_candidates is not None:
                        last_sequence = observed_sequence = event.sequence
                        publication_observation_pending = False
                        if flow_candidates:
                            snapshot = next(item for item in flow_candidates if item.manifest.scope == scope)
                            from .scalar_flow_delta import scalar_flow_display_delta

                            yield replace(event, revision=snapshot.manifest.revision, content_hash=snapshot.manifest.content_hash,
                                event_type="snapshot_reloaded", payload=snapshot.payload, previous_content_hash=known_hash,
                                flow_display_delta=scalar_flow_display_delta(snapshot, event.payload["committed_delta"]))
                        continue
                    project_candidates = self._try_apply_project_event(scope, event)
                    if project_candidates is not None:
                        last_sequence = observed_sequence = event.sequence
                        publication_observation_pending = False
                        yield replace(event, project_delta_applied=True, financial_candidates=project_candidates)
                        continue
                    hash_mismatch = bool(
                        known_hash
                        and event.previous_content_hash
                        and event.previous_content_hash != known_hash
                    )
                    if gap or hash_mismatch:
                        self._mark_all_scopes_invalidated()
                        snapshot = self.load_authoritative_snapshot(scope)
                        last_sequence = snapshot.manifest.event_sequence
                        observed_sequence = last_sequence
                        publication_observation_pending = False
                        yield ChangeEvent(
                            sequence=last_sequence,
                            scope=scope,
                            revision=snapshot.manifest.revision,
                            content_hash=snapshot.manifest.content_hash,
                            event_type="snapshot_reloaded",
                            payload=snapshot.payload,
                            source_status_refresh=True,
                            previous_content_hash=known_hash,
                        )
                        continue
                    self._invalidate_authoritative_dependencies(event.payload)
                    invalidation_version, _ = self._scope_versions(scope)
                    try:
                        incremental = self._try_apply_complete_flow_event(
                            scope,
                            event,
                            invalidation_version=invalidation_version,
                            publication_pending=publication_observation_pending,
                        )
                    except CloudRuntimeError as error:
                        if (getattr(error, "status_code", 0) != 503
                                or getattr(error, "code", "") not in {"runtime_snapshot_pending", "runtime_transfer_pending"}):
                            raise
                        # Keep consuming this live stream so a foreign event or
                        # gap can revoke an own-ACK edit allowance. This cursor
                        # is observation only: no cache/hash/snapshot is updated.
                        observed_sequence = event.sequence
                        publication_observation_pending = True
                        yield replace(event, event_type="snapshot_pending", publication_pending_code=error.code)
                        continue
                    if incremental is not None:
                        last_sequence = incremental.manifest.event_sequence
                        observed_sequence = last_sequence
                        publication_observation_pending = False
                        delta_payload = {
                            "incremental_verified": True,
                            "incremental_rows": list(
                                incremental.payload.get("incremental_rows") or ()
                            ),
                            "paging": dict(incremental.payload.get("paging") or {}),
                            "state": str(incremental.payload.get("state") or ""),
                            "presentation_contract_version": str(
                                incremental.payload.get("presentation_contract_version") or ""
                            ),
                            "missing_requirements": list(
                                incremental.payload.get("missing_requirements") or ()
                            ),
                            "presentation": dict(
                                incremental.payload.get("presentation") or {}
                            ),
                        }
                        yield ChangeEvent(
                            sequence=last_sequence,
                            scope=scope,
                            revision=incremental.manifest.revision,
                            content_hash=incremental.manifest.content_hash,
                            event_type="snapshot_reloaded",
                            payload=delta_payload,
                            previous_content_hash=known_hash,
                        )
                        continue
                    observed_sequence = event.sequence
                    if not publication_observation_pending:
                        last_sequence = observed_sequence
                        self._known_hashes[_scope_key(scope)] = event.content_hash
                    yield event
                if stop_event is not None and stop_event.is_set():
                    return
                raise CloudRuntimeError("SSE stream closed before cancellation")
            except SnapshotVerificationError:
                if admission_event is not None:
                    admission_event.clear()
                if revalidate_after_reconnect:
                    raise  # A replacement snapshot must itself pass verification.
                self._mark_all_scopes_invalidated()
                # Reconcile inside the try block so normal publication waits
                # cannot escape from this exception handler and kill the listener.
                revalidate_after_reconnect = True
                continue
            except CloudRuntimeAuthError:
                if admission_event is not None:
                    admission_event.clear()
                raise
            except CloudRuntimeError as error:
                if admission_event is not None:
                    admission_event.clear()
                revalidate_after_reconnect = True
                pending = (
                    getattr(error, "status_code", 0) == 503
                    and getattr(error, "code", "") in {"runtime_snapshot_pending", "runtime_transfer_pending"}
                )
                if pending:
                    failure_announced = ""
                    if not publication_wait_announced:
                        publication_wait_announced = True
                        self._mark_all_scopes_invalidated()
                        yield ChangeEvent(
                            sequence=last_sequence, scope=scope, revision="", content_hash="",
                            event_type="snapshot_pending", payload={"code": error.code},
                        )
                else:
                    publication_wait_announced = False
                    reconnect_attempts += 1
                    event_type = ("snapshot_unavailable" if getattr(error, "status_code", 0) > 0
                                  else "stream_disconnected")
                    if failure_announced != event_type:
                        known_hash = self._known_hashes.get(_scope_key(scope), "")
                        failure_announced = event_type
                        self._mark_all_scopes_invalidated()
                        yield ChangeEvent(
                            sequence=last_sequence,
                            scope=scope,
                            revision="",
                            content_hash="",
                            event_type=event_type,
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

    supports_project_facts = True

    def __init__(
        self,
        *,
        base_url: str,
        token_provider: Callable[[], str],
        token_refresher: Callable[[str], str] | None = None,
        session_id_provider: Callable[[], str],
        session_registrar: Callable[[], SessionReady],
        session_ready_provider: Callable[[], SessionReady] | None = None,
        session_boundary_callback: Callable[[SessionReady], None] | None = None,
        client=None,
        verify: bool | Any = True,
        timeout_seconds: float = 30.0,
        flow_bundle_enabled: bool = False,
        flow_root_enabled: bool = False,
        flow_bucket_rows_enabled: bool = False,
        compact_receipts_enabled: bool = True,
        flow_row_hash_schema: str = "flow_row_buckets.v1",
        flow_row_profiles_enabled: bool = False,
        flow_edit_groups_enabled: bool = False,
        flow_structure_aliases_enabled: bool = False,
        project_facts_schema: str = "project_facts.v2",
        sse_read_timeout_seconds: float = _SSE_HEARTBEAT_SAFE_READ_TIMEOUT_SECONDS,
    ) -> None:
        self._transfer_local = threading.local()
        self._flow_bundle_enabled = bool(flow_bundle_enabled)
        self._flow_root_enabled = bool(flow_root_enabled)
        self._flow_bucket_rows_enabled = bool(flow_bucket_rows_enabled)
        self._compact_receipts_enabled = compact_receipts_enabled
        if flow_row_hash_schema not in {"flow_row_buckets.v1", "flow_template_row_buckets.v1"}:
            raise ValueError("unsupported FLOW row checksum schema")
        if flow_row_hash_schema != "flow_row_buckets.v1" and not self._flow_bucket_rows_enabled:
            raise ValueError("versioned FLOW rows require bucket row negotiation")
        self._flow_row_hash_schema = flow_row_hash_schema
        self._flow_row_profiles_enabled = bool(flow_row_profiles_enabled)
        if flow_edit_groups_enabled and not self._flow_row_profiles_enabled:
            raise ValueError("FLOW edit groups require row profiles")
        if flow_structure_aliases_enabled and not flow_edit_groups_enabled:
            raise ValueError("FLOW structure aliases require edit groups")
        self._flow_row_encoding = ("normalized-row-arrays.v6" if flow_structure_aliases_enabled
                                   else "normalized-row-arrays.v5" if flow_edit_groups_enabled
                                   else "normalized-row-arrays.v4")
        if self._flow_row_profiles_enabled and not self._flow_bundle_enabled:
            raise ValueError("FLOW row profiles require complete bundle transport")
        if self._flow_bucket_rows_enabled and not self._flow_root_enabled:
            raise ValueError("bucket row checksums require FLOW root support")
        if self._flow_root_enabled and not self._flow_bundle_enabled:
            raise ValueError("FLOW root negotiation requires complete bundle transport")
        if project_facts_schema not in {"project_facts.v2", "project_facts.v3"}:
            raise ValueError("unsupported project facts client schema")
        self._project_facts_schema = project_facts_schema
        self._base_url = str(base_url or "").rstrip("/")
        self._token_provider = token_provider
        self._token_refresher = token_refresher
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
                # CostFlow first-party API traffic must not be redirected through
                # machine/user proxy settings.  Besides leaking loopback traffic,
                # inherited proxies can leave snapshot and SSE workers waiting on
                # an unrelated endpoint indefinitely.
                trust_env=False,
            )
        self._client = client
        self._publication_stop = threading.Event()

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
        self._publication_stop.set()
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

    @contextmanager
    def snapshot_transfer_progress(self, callback):
        previous = getattr(self._transfer_local, "callback", None)
        self._transfer_local.callback = callback
        try:
            yield
        finally:
            self._transfer_local.callback = previous

    def _stream_snapshot_response(self, path, headers, params):
        from types import SimpleNamespace

        callback = self._transfer_local.callback
        callback("request", 0, 0)
        with self._client.stream("GET", self._base_url + path, headers=headers, params=params) as response:
            raw_total = response.headers.get("Content-Length", "")
            total = int(raw_total) if str(raw_total).isdecimal() else 0
            body = bytearray()
            reported_at = 0.0
            for chunk in response.iter_bytes(chunk_size=65536):
                if self._publication_stop.is_set():
                    raise CloudRuntimeError("snapshot transfer cancelled")
                body.extend(chunk)
                now = time.monotonic()
                if now - reported_at >= 0.1:
                    # num_bytes_downloaded counts compressed wire bytes, unlike
                    # iter_bytes. Never compare decoded bytes to Content-Length.
                    callback("download", response.num_bytes_downloaded, total)
                    reported_at = now
            callback("verify", 0, 0)
            return int(response.status_code), _response_payload(SimpleNamespace(
                status_code=response.status_code, headers=response.headers,
                json=lambda: json.loads(body)))

    def _request_published_snapshot(self, scope, path, *, params):
        """Wait only for shared transfer preparation, without changing page identity."""
        deadline = time.monotonic() + 90
        while True:
            if self._publication_stop.is_set():
                raise CloudRuntimeError("snapshot preparation cancelled")
            try:
                bundle = self._flow_bundle_enabled and scope.view_key == "flow" and path == "/runtime/snapshots"
                result = self._request("GET", path, params=params, expected_user_id=scope.account_id,
                    _stream_flow_bundle=bundle,
                    _flow_bundle_manifest=self._flow_bundle_enabled and scope.view_key == "flow"
                    and path == "/runtime/snapshots/manifest",
                    _flow_root=self._flow_root_enabled and scope.view_key == "flow",
                    _flow_bucket_rows=self._flow_bucket_rows_enabled and scope.view_key == "flow"
                    and path in {"/runtime/snapshots", "/runtime/snapshots/manifest"})
                if bundle:
                    preferences = self._request("GET", "/runtime/flow/preferences", params=params,
                        expected_user_id=scope.account_id)
                    if preferences.get("scope_key") != (scope.project_id or "__org__") or preferences.get("view_key") != "flow":
                        raise SnapshotVerificationError("FLOW preference scope mismatch")
                    result["payload"]["preferences"] = preferences.get("preferences") or {}
                return result
            except CloudRuntimeError as exc:
                if getattr(exc, "code", "") != "runtime_transfer_pending" or time.monotonic() >= deadline:
                    raise
                if self._publication_stop.wait(1.0):
                    raise CloudRuntimeError("snapshot preparation cancelled") from exc

    def fetch_business_records(self, scope, body):
        return self._request("POST", "/runtime/business-edition/records", json_body=body,
                             expected_user_id=scope.account_id)

    def fetch_business_edition_key(self, account, expected):
        return self._request("GET", "/runtime/business-edition/key", params={"key_id": expected},
                             expected_user_id=account)

    def fetch_snapshot_manifest(self, scope: CloudScope) -> SnapshotManifest:
        payload = self._request_published_snapshot(
            scope,
            "/runtime/snapshots/manifest",
            params=_snapshot_scope_params(scope, complete_flow=True),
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
            if str(payload.get("view_key") or "") != scope.view_key:
                raise SnapshotVerificationError(
                    "snapshot manifest omitted the requested projection identity"
                )
            selected = payload
        return _manifest_from_payload(scope, selected)

    def fetch_snapshot(self, manifest: SnapshotManifest) -> SnapshotEnvelope:
        payload = self._request_published_snapshot(
            manifest.scope,
            "/runtime/snapshots",
            params=_snapshot_scope_params(manifest.scope, complete_flow=True),
        )
        _validate_snapshot_response_scope(payload, manifest.scope)
        server_manifest = _manifest_from_payload(
            manifest.scope,
            dict(payload.get("manifest") or payload),
        )
        if "payload" not in payload:
            raise SnapshotVerificationError("snapshot response omitted payload")
        return SnapshotEnvelope(manifest=server_manifest, payload=payload.get("payload"))

    def fetch_profile_snapshot(self, manifest: SnapshotManifest, base: SnapshotEnvelope | None) -> SnapshotEnvelope:
        """Read a committed display-only delta, or the ordinary complete response."""
        from .profile_snapshot_delta import PROFILE_DELTA_VIEWS, apply_profile_delta

        scope = manifest.scope
        if scope.view_key not in PROFILE_DELTA_VIEWS:
            raise SnapshotVerificationError("profile delta requested for an unsupported view")
        if base is not None:
            _verify_snapshot(base, expected=base.manifest)
            if base.manifest.scope != scope:
                raise SnapshotVerificationError("profile delta baseline scope mismatch")
        params = _snapshot_scope_params(scope, complete_flow=True)
        extra = ("profile_delta_base", base.manifest.content_hash if base is not None else "bootstrap")
        params = {**params, extra[0]: extra[1]} if isinstance(params, dict) else [*params, extra]
        response = self._request_published_snapshot(scope, "/runtime/snapshots", params=params)
        _validate_snapshot_response_scope(response, scope)
        target = _manifest_from_payload(scope, dict(response.get("manifest") or response))
        if "payload_delta" in response:
            if base is None or "payload" in response or target.event_sequence < base.manifest.event_sequence:
                raise SnapshotVerificationError("profile delta response has no compatible baseline")
            try:
                payload = apply_profile_delta(base.payload, response["payload_delta"],
                    base_hash=base.manifest.content_hash, target_hash=target.content_hash)
            except (TypeError, ValueError, KeyError) as exc:
                raise SnapshotVerificationError("profile delta verification failed") from exc
        elif "payload" in response:
            payload = response["payload"]
        else:
            raise SnapshotVerificationError("profile response omitted its complete content")
        result = SnapshotEnvelope(manifest=target, payload=payload)
        _verify_snapshot(result, expected=target)
        return result

    def fetch_changed_snapshot(self, scope, base):
        from .snapshot_parts import read_changed_payload

        if base is not None and base.manifest.scope != scope:
            raise SnapshotVerificationError("incremental read base scope differs")
        if (base is None and scope.view_key == "flow" and not scope.project_id.startswith("raw:")
                and self._flow_bucket_rows_enabled):
            # With no reusable rows every byte must arrive. The existing compressed,
            # authenticated bundle verifies the full root in one streamed response.
            complete = self.fetch_authoritative_snapshot(scope)
            if (complete.manifest.content_hash_schema != "flow_bucket_root.v1"
                    or complete.manifest.authoritative_footer.get("row_content_hash_schema") != self._flow_row_hash_schema):
                raise SnapshotVerificationError("FLOW bootstrap checksum differs from the negotiated schema")
            _verify_snapshot(complete, expected=complete.manifest)
            return complete
        if (base is not None and scope.view_key == "flow"
                and not scope.project_id.startswith("raw:") and self._flow_bucket_rows_enabled
                and base.manifest.content_hash_schema == "flow_bucket_root.v1"):
            # Background refreshes also have a verified baseline. Ask for the live,
            # input-fenced head before building a transfer index for unchanged rows.
            try:
                head = self.fetch_snapshot_manifest(scope)
            except CloudRuntimeError as exc:
                if getattr(exc, "status_code", None) != 404 or getattr(exc, "code", "") != "runtime_flow_manifest_missing":
                    raise
            else:
                if (head.content_hash != base.manifest.content_hash
                        and 0 < head.event_sequence - base.manifest.event_sequence <= 200):
                    replay = self._stream_scope_changes(scope, last_event_id=base.manifest.event_sequence,
                        through_event_id=head.event_sequence, stop_event=None, admission_event=None, session_retry=True)
                    from .source_flow_delta import replay_flow_snapshot

                    try:
                        successor = replay_flow_snapshot(base, head, replay)
                    finally:
                        replay.close()
                    if successor is not None:
                        base = successor
                if (head.event_sequence >= base.manifest.event_sequence
                        and replace(head, event_sequence=base.manifest.event_sequence) == base.manifest
                        and head.authoritative_footer.get("row_content_hash_schema") == self._flow_row_hash_schema):
                    response = self._request("GET", "/runtime/flow/preferences",
                        params=_snapshot_scope_params(scope, complete_flow=True), expected_user_id=scope.account_id)
                    if response.get("scope_key") != scope.project_id or response.get("view_key") != "flow":
                        raise SnapshotVerificationError("FLOW preference scope mismatch")
                    preferences = response.get("preferences") or {}
                    payload = base.payload
                    if preferences != payload.get("preferences", {}):
                        payload = {**payload, "preferences": preferences}
                    envelope = SnapshotEnvelope(replace(head, preferences=preferences), payload)
                    _verify_snapshot(envelope, expected=envelope.manifest)
                    return envelope
        params = _snapshot_scope_params(scope, complete_flow=True)
        items = params.items() if isinstance(params, dict) else params
        params = [*items, ("part_encoding", "row_blocks.v2")]
        if scope.view_key == "flow":
            params.append(("flow_row_hash_schema", self._flow_row_hash_schema))

        def request(body):
            return self._request("POST", "/runtime/snapshots/parts", params=params, json_body=body,
                expected_user_id=scope.account_id)

        first = request({"wait_seconds": 5} if base is not None
                        and uses_original_group_rows(scope.project_id, scope.view_key) else {})
        _validate_snapshot_response_scope(first.get("manifest") or {}, scope)
        manifest = _manifest_from_payload(scope, first["manifest"])
        _validate_manifest(manifest)
        if scope.view_key == "flow" and (
                manifest.content_hash_schema != "flow_bucket_root.v1"
                or manifest.authoritative_footer.get("schema_version") != "flow_footer.bucket.v1"
                or manifest.authoritative_footer.get("row_content_hash_schema") != self._flow_row_hash_schema):
            raise SnapshotVerificationError("incremental FLOW response lacks the negotiated row checksum")
        if (base is not None and base.manifest == manifest
                and manifest.preferences == base.payload.get("preferences", {})):
            # This base was just read from the protected local store or the
            # installed edition. Verify its actual content against the cloud hash.
            _verify_snapshot(base, expected=manifest)
            return SnapshotEnvelope(manifest, base.payload)
        root = first.get("root")

        def fetch(keys):
            response = request({"root": root, "parts": keys})
            if response.get("root") != root:
                raise SnapshotVerificationError("cloud publication changed during incremental read")
            return response.get("parts")

        try:
            payload = read_changed_payload(base.payload if base else None, root, fetch,
                                           blocks=first.get("part_encoding") == "row_blocks.v2")
            if manifest.content_hash_schema == "flow_bucket_root.v1":
                from .flow_bucket_hash import bundle_root_context
                from .flow_row_store import FlowRowStore

                binding = dict(scope_key=scope.project_id, view_key=scope.view_key, revision=manifest.revision)
                payload["rows"] = FlowRowStore(bundle_root_context(binding, payload), payload["rows"])
            elif manifest.content_hash_schema == "project_bucket_root.v2":
                from .project_fact_store import ProjectFactStore

                payload = ProjectFactStore(payload)
        except (KeyError, ValueError, TypeError) as exc:
            raise SnapshotVerificationError("incremental snapshot content is invalid") from exc
        return SnapshotEnvelope(manifest, payload)

    def fetch_authoritative_snapshot(self, scope: CloudScope) -> SnapshotEnvelope:
        """Fetch one response whose embedded manifest binds its complete payload."""
        payload = self._request_published_snapshot(
            scope,
            "/runtime/snapshots",
            params=_snapshot_scope_params(scope, complete_flow=True),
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
        payload = self._request_published_snapshot(
            scope,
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

    def get_edit_history(self, *, expected_user_id: str = "") -> dict[str, Any]:
        return self._request("GET", "/edit-history", expected_user_id=expected_user_id)

    def get_mutation_receipt(self, request: dict[str, Any], *, expected_user_id: str = "") -> dict[str, Any]:
        from .mutation_receipt_query import compact_receipt_query
        from .pending_edit import edit_commands

        commands = edit_commands(request)
        if self._compact_receipts_enabled:
            path = "/mutations/receipt/compact"
            body = compact_receipt_query(request)
        else:
            path = "/mutations/receipt"
            body = dict(request)
        payload = self._request("POST", path, json_body=body, expected_user_id=expected_user_id)
        if payload.get("idempotency_key") != request["idempotency_key"]:
            raise SnapshotVerificationError("mutation receipt identity mismatch")
        confirmations = payload.get("confirmations")
        if payload.get("state") == "unknown" and confirmations == []:
            return {"state": "unknown", "results": ()}
        if payload.get("state") != "committed" or not isinstance(confirmations, list) or len(confirmations) != len(commands):
            raise SnapshotVerificationError("mutation receipt omitted exact confirmations")
        results = []
        for command, item in zip(commands, confirmations, strict=True):
            if (not isinstance(item, dict) or item.get("idempotency_key") != command.idempotency_key
                    or item.get("client_mutation_id") != command.client_mutation_id
                    or not str(item.get("revision") or "").isdecimal() or int(item["revision"]) < 1):
                raise SnapshotVerificationError("mutation receipt command identity mismatch")
            results.append(MutationConfirmation(revision=str(item["revision"])))
        return {"state": "committed", "results": tuple(results)}

    def move_edit_history(self, request: dict[str, Any], *, expected_user_id: str = "") -> dict[str, Any]:
        return self._request("POST", "/edit-history/move", json_body=dict(request),
                             idempotency_key=str(request["idempotency_key"]), expected_user_id=expected_user_id)

    def submit_mutation(self, command: MutationCommand, *, expected_user_id: str = "") -> MutationResult:
        payload = self._request(
            "POST",
            "/mutations",
            json_body={
                "operation": command.operation,
                "entity_type": command.entity_type,
                "entity_id": command.entity_id,
                "field_key": command.field_key,
                "expected_revision": command.expected_revision,
                "revision_scope": command.revision_scope,
                "payload": command.payload,
                "idempotency_key": command.idempotency_key,
                "client_mutation_id": command.client_mutation_id,
            },
            idempotency_key=command.idempotency_key,
            expected_user_id=expected_user_id,
        )
        return self._mutation_result(payload)

    def submit_mutations(self, commands: tuple[MutationCommand, ...], *, expected_user_id: str = "") -> tuple[MutationResult, ...]:
        batch_id = "batch-" + canonical_content_hash([command.idempotency_key for command in commands])
        response = self._request(
            "POST", "/mutations/batch", idempotency_key=batch_id,
            expected_user_id=expected_user_id,
            json_body={"idempotency_key": batch_id, "commands": [asdict(command) for command in commands]},
        )
        if response.get("batch_id") != batch_id or not isinstance(response.get("mutations"), list):
            raise SnapshotVerificationError("atomic edit response identity mismatch")
        if len(response["mutations"]) != len(commands):
            raise SnapshotVerificationError("atomic edit response omitted a result")
        return tuple(self._mutation_result(item) for item in response["mutations"])

    @staticmethod
    def _mutation_result(payload) -> MutationResult:
        if "payload" in payload:
            authoritative = payload["payload"]
        elif "authoritative" in payload:
            authoritative = payload["authoritative"]
        else:
            raise SnapshotVerificationError("mutation response omitted authoritative payload")
        if not isinstance(authoritative, dict):
            raise SnapshotVerificationError("mutation response authoritative payload is invalid")
        raw_scope_events = payload.get("scope_events", [])
        if not isinstance(raw_scope_events, list) or any(not isinstance(item, dict) for item in raw_scope_events):
            raise SnapshotVerificationError("mutation response scope events are invalid")
        result = MutationResult(
            revision=str(payload.get("revision") or ""),
            content_hash=str(payload.get("content_hash") or ""),
            event_sequence=int(payload.get("event_sequence") or 0),
            payload=dict(authoritative),
            scope_events=tuple(MutationScopeEvent(item.get("scope_key"), item.get("event_sequence"),
                item.get("previous_scope_sequence")) for item in raw_scope_events),
        )
        _validate_mutation_result(result)
        return result

    def list_recoverable_mutations(
        self,
        *,
        limit: int = 100,
    ) -> tuple[RecoverableMutation, ...]:
        payload = self._request(
            "GET",
            "/mutations/recoverable",
            params={"limit": str(max(1, min(int(limit), 500))), "offset": "0"},
        )
        raw_items = payload.get("items")
        if not isinstance(raw_items, list):
            raise SnapshotVerificationError("recoverable mutation response omitted items")
        items = tuple(_recoverable_mutation_from_payload(item) for item in raw_items)
        for item in items:
            _validate_recoverable_mutation(item)
        return items

    def start_job(self, command: JobCommand) -> JobStatus:
        scope = asdict(command.scope)
        project_ids = scope.pop("project_ids")
        payload = self._request(
            "POST",
            "/jobs",
            json_body={
                "job_type": command.job_type,
                "scope": scope,
                "project_ids": list(project_ids),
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
        token_retry: bool = True,
        through_event_id: int | None = None,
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
        params = _scope_params(scope)
        if through_event_id is not None:
            items = params.items() if isinstance(params, dict) else params
            params = [*items, ("through_event_id", str(through_event_id))]
        try:
            with stream(
                "GET",
                self._base_url + "/events",
                headers=headers,
                params=params,
                timeout=self._sse_read_timeout_seconds,
            ) as response:
                status = int(response.status_code)
                if status >= 400:
                    payload = _response_payload(response)
                    code = str(payload.get("code") or "http_error")
                    if (status == 401 and code in {"invalid_token", "token_expired"}
                            and token_retry and self._token_refresher is not None):
                        rejected = headers["Authorization"].removeprefix("Bearer ")
                        token = self._token(rejected)
                        if token and token != rejected:
                            response.close()
                            yield from self._stream_scope_changes(
                                scope, last_event_id=last_event_id, stop_event=stop_event,
                                admission_event=admission_event, session_retry=session_retry,
                                token_retry=False, through_event_id=through_event_id,
                            )
                            return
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
                if through_event_id is not None and response.headers.get("X-CostFlow-Event-Replay") != "range.v1":
                    return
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

    def _stream_flow_response(self, path, headers, params):
        from .flow_bundle import FlowBundleError, read_flow_bundle

        headers = {**headers, "Accept-Encoding": "gzip", "X-CostFlow-Flow-Bundle": "flow_bundle.v1"}
        expected_encoding = None
        if self._flow_row_profiles_enabled:
            expected_encoding = self._flow_row_encoding
            headers["X-CostFlow-Flow-Row-Encoding"] = expected_encoding
        with self._client.stream("GET", self._base_url + path, headers=headers, params=params) as response:
            status = int(response.status_code)
            if status < 400:
                if (response.headers.get("X-CostFlow-Flow-Bundle") != "flow_bundle.v1"
                        or response.headers.get("Content-Encoding", "").lower() != "gzip"
                        or response.headers.get("Content-Type", "").split(";", 1)[0] != "application/x-costflow-flow-bundle+ndjson"):
                    raise SnapshotVerificationError("FLOW bundle negotiation failed")

                callback = getattr(self._transfer_local, "callback", None)
                raw_total = response.headers.get("Content-Length", "")
                total = int(raw_total) if str(raw_total).isdecimal() else 0

                def chunks():
                    received, reported_at = 0, 0.0
                    for chunk in response.iter_raw():
                        if self._publication_stop.is_set():
                            raise CloudRuntimeError("snapshot transfer cancelled")
                        received += len(chunk)
                        now = time.monotonic()
                        if callable(callback) and now - reported_at >= 0.1:
                            callback("download", received, total)
                            reported_at = now
                        yield chunk

                try:
                    payload = read_flow_bundle(chunks(), expected_row_encoding=expected_encoding)
                    if callable(callback):
                        callback("verify", 0, 0)
                    return status, payload
                except FlowBundleError as exc:
                    raise SnapshotVerificationError(str(exc)) from exc
            import httpx

            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                body.extend(chunk[:65536 - len(body)])
                if len(body) >= 65536:
                    break
            error_response = httpx.Response(status, content=bytes(body), headers={
                "X-CostFlow-Diagnostics-Id": response.headers.get("X-CostFlow-Diagnostics-Id", "")})
            return status, _response_payload(error_response)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | Iterable[tuple[str, str]] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str = "",
        expected_user_id: str = "",
        _session_retry: bool = True,
        _stream_flow_bundle: bool = False,
        _flow_bundle_manifest: bool = False,
        _flow_root: bool = False,
        _flow_bucket_rows: bool = False,
        _transport_retry: bool = True,
        _token_retry: bool = True,
        _retry_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        headers = dict(_retry_headers) if _retry_headers is not None else self._headers()
        if _flow_bundle_manifest:
            headers["X-CostFlow-Flow-Bundle"] = "flow_bundle.v1"
            if self._flow_row_profiles_enabled:
                headers["X-CostFlow-Flow-Row-Encoding"] = self._flow_row_encoding
        if _flow_root:
            headers["X-CostFlow-Flow-Root"] = "flow_bucket_root.v1"
        if _flow_bucket_rows:
            headers["X-CostFlow-Flow-Row-Hash"] = self._flow_row_hash_schema
        if expected_user_id:
            headers["X-CostFlow-Expected-User-Id"] = expected_user_id
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        try:
            if _stream_flow_bundle:
                status, payload = self._stream_flow_response(path, headers, params)
            elif (method.upper() == "GET" and path == "/runtime/snapshots"
                  and callable(getattr(self._transfer_local, "callback", None))):
                status, payload = self._stream_snapshot_response(path, headers, params)
            else:
                response = self._client.request(
                    method, self._base_url + path, headers=headers,
                    params=params if params is not None else {}, json=json_body,
                )
                payload = _response_payload(response)
                status = int(response.status_code)
        except (CloudRuntimeError, MemoryError):
            raise
        except Exception as exc:
            import httpx

            # Only repeat safe reads, once. A failed socket is discarded by
            # httpx; writes remain single-attempt because their result may be
            # committed even when the response was lost.
            if (
                method.upper() == "GET"
                and _transport_retry
                and isinstance(exc, httpx.TransportError)
                and not self._publication_stop.wait(0.2)
            ):
                return self._request(
                    method, path, params=params, json_body=json_body,
                    idempotency_key=idempotency_key, expected_user_id=expected_user_id,
                    _session_retry=_session_retry, _transport_retry=False, _stream_flow_bundle=_stream_flow_bundle,
                    _flow_bundle_manifest=_flow_bundle_manifest,
                    _flow_root=_flow_root, _flow_bucket_rows=_flow_bucket_rows,
                    _token_retry=_token_retry, _retry_headers=headers,
                )
            error = CloudRuntimeError(f"cloud runtime unavailable: {exc}")
            error.code = "transport_unavailable"
            error.status_code = 0
            error.diagnostics_id = ""
            raise error from exc
        if status < 400:
            if _flow_bucket_rows and (
                payload.get("content_hash_schema") != "flow_bucket_root.v1"
                or (payload.get("authoritative_footer") or {}).get("row_content_hash_schema") != self._flow_row_hash_schema
                or (payload.get("authoritative_footer") or {}).get("schema_version") != "flow_footer.bucket.v1"
            ):
                raise SnapshotVerificationError("server did not honor the negotiated FLOW row checksum")
            return payload
        code = str(payload.get("code") or "http_error")
        if (status == 401 and code in {"invalid_token", "token_expired"}
                and _token_retry and self._token_refresher is not None):
            rejected = headers["Authorization"].removeprefix("Bearer ")
            token = self._token(rejected)
            if token and token != rejected:
                return self._request(
                    method, path, params=params, json_body=json_body,
                    idempotency_key=idempotency_key, expected_user_id=expected_user_id,
                    _session_retry=_session_retry, _transport_retry=_transport_retry,
                    _stream_flow_bundle=_stream_flow_bundle, _flow_bundle_manifest=_flow_bundle_manifest,
                    _flow_root=_flow_root, _flow_bucket_rows=_flow_bucket_rows,
                    _token_retry=False,
                    _retry_headers={**headers, "Authorization": f"Bearer {token}"},
                )
        if status == 401 and code == "session_unknown" and _session_retry:
            ready = self._session_registrar()
            _require_edit_user(ready, expected_user_id)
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
                expected_user_id=expected_user_id,
                _session_retry=False,
                _stream_flow_bundle=_stream_flow_bundle,
                _flow_bundle_manifest=_flow_bundle_manifest,
                _flow_root=_flow_root, _flow_bucket_rows=_flow_bucket_rows,
                _transport_retry=_transport_retry,
                _token_retry=_token_retry,
            )
        raise self._error_from_response(status, payload)

    def _token(self, rejected_access_token: str = "") -> str:
        try:
            if rejected_access_token and self._token_refresher is not None:
                return str(self._token_refresher(rejected_access_token) or "").strip()
            return str(self._token_provider() or "").strip()
        except Exception as exc:
            if str(getattr(exc, "code", "") or "") in {"session_revoked", "session_expired", "invalid_token", "token_expired"}:
                raise CloudRuntimeAuthError(
                    "cloud session refresh was rejected", code=exc.code,
                    diagnostics_id=str(getattr(exc, "diagnostics_id", "") or ""),
                ) from exc
            if str(getattr(exc, "code", "") or "") != "session_refresh_unavailable":
                raise
            error = CloudRuntimeError("cloud session refresh is temporarily unavailable")
            error.code = "session_refresh_unavailable"
            error.status_code = 0
            error.diagnostics_id = str(getattr(exc, "diagnostics_id", "") or "")
            raise error from exc

    def _headers(self) -> dict[str, str]:
        from costflow import __version__

        token = self._token()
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
            "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION,
            "X-CostFlow-Project-Facts": self._project_facts_schema,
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
        error = CloudRuntimeError(message + suffix)
        error.code = code
        error.status_code = int(status)
        error.diagnostics_id = diagnostics_id
        return error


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
        self._recoverable_mutations: dict[str, RecoverableMutation] = {}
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

    def submit_mutation(self, command: MutationCommand, *, expected_user_id: str = "") -> MutationResult:
        _require_edit_user(self._session, expected_user_id)
        _validate_mutation(command)
        sequence = len(self._events) + 1
        revision = f"memory-r{sequence}"
        content_hash = canonical_content_hash(command.payload)
        if command.operation == "delete":
            self._recoverable_mutations[command.entity_id] = RecoverableMutation(
                audit_id=f"memory-audit-{sequence}",
                operation_id=command.client_mutation_id,
                diagnostics_id=f"memory-diagnostic-{sequence}",
                user_id=self._session.user_id,
                entity_key=f"{command.entity_type}:{command.entity_id}",
                entity_type=command.entity_type,
                entity_id=command.entity_id,
                expected_revision=revision.removeprefix("memory-r"),
                payload=dict(command.payload),
            )
        elif command.operation == "restore":
            self._recoverable_mutations.pop(command.entity_id, None)
        return MutationResult(
            revision=revision,
            content_hash=content_hash,
            event_sequence=sequence,
            payload=dict(command.payload),
        )

    def submit_mutations(self, commands: tuple[MutationCommand, ...], *, expected_user_id: str = "") -> tuple[MutationResult, ...]:
        _require_edit_user(self._session, expected_user_id)
        for command in commands:
            _validate_mutation(command)
        before = dict(self._recoverable_mutations)
        try:
            return tuple(self.submit_mutation(command) for command in commands)
        except Exception:
            self._recoverable_mutations = before
            raise

    def list_recoverable_mutations(
        self,
        *,
        limit: int = 100,
    ) -> tuple[RecoverableMutation, ...]:
        return tuple(list(self._recoverable_mutations.values())[:limit])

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
    from .cloud import _httpx_verify_value, is_temporary_session_failure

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
            if is_temporary_session_failure(exc):
                error = CloudRuntimeError("active cloud session re-registration is temporarily unavailable")
                error.code = str(getattr(exc, "code", "") or "session_backend_unavailable")
                error.status_code = int(getattr(exc, "status_code", 0) or 0)
                error.diagnostics_id = str(getattr(exc, "diagnostics_id", "") or "")
                raise error from exc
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

    bound_base_url = str(
        getattr(cloud, "_costflow_verified_business_api_url", "") or ""
    ).strip()
    adapter = HttpxCloudRuntimeAdapter(
        base_url=base_url or bound_base_url or load_business_api_url(db),
        token_provider=lambda: str(cloud._access_token() if cloud is not None else ""),
        token_refresher=getattr(cloud, "refresh_access_token", None),
        session_id_provider=lambda: str(cloud.session_id() if cloud is not None else ""),
        session_registrar=reregister,
        session_ready_provider=current_ready,
        verify=_httpx_verify_value() if verify is None else verify,
        # The matching server must be deployed before this client. Keep the
        # complete-response integrity contract; never fall back to paging.
        flow_bundle_enabled=True,
        flow_root_enabled=True,
        compact_receipts_enabled=True,
        flow_bucket_rows_enabled=True,
        project_facts_schema="project_facts.v3",
        flow_row_profiles_enabled=True,
        flow_edit_groups_enabled=True,
        flow_structure_aliases_enabled=True,
    )
    from .business_record_sync import BusinessRecordSync
    from .packaged_business_database import EditionKeyCache

    keys = EditionKeyCache(adapter.fetch_business_edition_key, DpapiPayloadProtector())

    return HttpCloudRuntime(
        adapter,
        cache=cache,
        packaged_org_provider=getattr(cloud, "current_org_id", None),
        edition_keys=keys,
        record_sync=BusinessRecordSync(adapter.fetch_business_records, keys),
        # Project ids embedded in legacy JWT metadata are edit-scope hints, not
        # read grants.  The authenticated server returns the complete non-hidden
        # project scope and validates organization identity.
        authorized_project_ids=None,
    )


def canonical_content_hash(payload: Any) -> str:
    digest = hashlib.sha256()
    for chunk in _canonical_json_bytes(payload):
        digest.update(chunk)
    return digest.hexdigest()


def _canonical_json_bytes(payload: Any) -> Iterator[bytes]:
    """Keep the existing JSON contract while bounding temporary encoded buffers."""
    from .bounded_json import canonical_json_parts

    parts: list[bytes] = []
    length = 0
    for part in canonical_json_parts(payload):
        parts.append(part)
        length += len(part)
        if length >= 65536:
            yield b"".join(parts)
            parts.clear()
            length = 0
    if parts:
        yield b"".join(parts)


def _compressed_snapshot_payload(payload: Any) -> bytes:
    compressor = zlib.compressobj(level=1)
    encoded = bytearray(_SNAPSHOT_CACHE_ZLIB_PREFIX)
    for chunk in _canonical_json_bytes(payload):
        encoded.extend(compressor.compress(chunk))
    encoded.extend(compressor.flush())
    return bytes(encoded)


def canonical_flow_content_hash(rows: Iterable[Mapping[str, Any]]) -> str:
    """Hash the ordered 33-field FLOW business surface, including stable identity."""

    digest = hashlib.sha256()
    for raw in rows:
        digest.update(base64.b64encode(_canonical_flow_row_bytes(raw)))
        digest.update(b"\n")
    return digest.hexdigest()


def _canonical_flow_row_bytes(raw: Mapping[str, Any]) -> bytes:
    from .flow_column_values import FlowColumnValues

    row = dict(raw)
    values = row.get("values")
    # The canonical surface reads a fixed set of fields. A verified column
    # vector already supplies direct lookups; copying all unrelated cells for
    # every row is unnecessary. Preserve legacy/custom mapping copy semantics.
    if type(values) is not FlowColumnValues:
        values = dict(values) if isinstance(values, Mapping) else row
    row_id = str(row.get("row_id") or values.get("row_id") or "")
    level = int(row.get("level", values.get("level", 0)) or 0)

    def source_value(field_name: str) -> Any:
        private_name = f"_source_{field_name}"
        if private_name in values:
            return values.get(private_name)
        return row.get(field_name, values.get(field_name))

    def cost_code_display(code_value: Any, description_value: Any) -> str:
        code = str(code_value or "").strip()
        description = str(description_value or "").strip()
        if not code or not description or code.endswith(f" {description}"):
            return code
        return f"{code} {description}"

    serialized = bytearray()
    for field_name in FLOW_CANONICAL_CONTENT_FIELDS:
        if field_name == "row_key":
            value = row.get(field_name) or row_id
        elif field_name == "parent_row_key":
            value = (
                row.get(field_name)
                or values.get(field_name)
                or values.get("parent_row_id")
                or ""
            )
        elif field_name == "entity_type":
            value = row.get(field_name) or "split_row"
        elif field_name == "entity_id":
            value = row.get(field_name) or row_id
        elif field_name == "is_group":
            value = bool(row.get(field_name, values.get(field_name, False)))
        elif field_name == "attributed_contract":
            value = values["contract_ids"] if "contract_ids" in values else source_value("attributed_contract")
            if isinstance(value, (list, tuple)):
                value = " | ".join(str(item).strip() for item in value if str(item).strip())
        elif field_name == "sw_cost_code":
            code = (
                source_value("sw_cost_code")
                or values.get("flow_cost_code")
                or values.get("cost_code")
                or ""
            )
            # PostgreSQL has already paired each token with its dictionary
            # description. A compound display cannot append the joined
            # description list again without changing the canonical hash.
            value = values.get("flow_cost_code_display") or cost_code_display(
                code,
                values.get("flow_cost_code_description"),
            )
        elif field_name == "recognized_cost_code":
            explicitly_cleared = (
                values.get("recognized_cost_code_state") in {"user", "manual_override"}
                and not str(
                    values.get("recognized_cost_code_key", source_value("recognized_cost_code")) or ""
                ).strip()
            )
            recognized_code = (
                source_value("recognized_cost_code")
                or values.get("recognized_cost_code_key")
                or values.get("cost_code")
                or source_value("sw_cost_code")
                or ""
            )
            has_recognized_code = bool(
                str(
                    source_value("recognized_cost_code")
                    or values.get("recognized_cost_code_key")
                    or ""
                ).strip()
            )
            description = (
                values.get("recognized_cost_code_description")
                if has_recognized_code
                else values.get("flow_cost_code_description")
            )
            # Runtime pages from an already deployed compatible server may
            # contain the visible ``code + description`` alias without the
            # additive private source key.  Do not append the description a
            # second time; native pages and upgraded runtime pages still use
            # the exact raw source value.
            value = "" if explicitly_cleared else cost_code_display(recognized_code, description)
        elif field_name == "flow_detail":
            value = "\n".join(
                str(values.get(part) or "").strip()
                for part in ("desc_reason", "desc_details", "desc_project")
                if str(values.get(part) or "").strip()
            )
        elif field_name == "include_in_dynamic":
            raw_value = str(
                row.get(field_name, values.get(field_name, "")) or ""
            ).strip().casefold()
            value = "no" if raw_value in {"否", "no", "false", "0"} else "yes"
        elif field_name in {"payee", "recognized_vendor_name"} and values.get("vendor_recognition_schema_version") in ("vendor_names.v8", "vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16"):
            value = source_value(field_name) or ""
        elif field_name == "payee":
            value = source_value("payee") or source_value("recognized_vendor_name") or ""
        elif field_name == "recognized_vendor_name":
            value = source_value("recognized_vendor_name") or source_value("payee") or ""
        elif field_name == "project_name":
            value = source_value("project_name") or ""
        elif field_name == "recognized_project_name":
            value = source_value("recognized_project_name") or source_value("project_name") or ""
        elif field_name == "attachment":
            count_text = str(values.get("attachment_count") or "")
            digits = "".join(character for character in count_text if character.isdigit())
            count = int(digits) if digits else 0
            hint = str(values.get("has_attachment") or "").strip().casefold()
            source_url = str(
                values.get("flow_url")
                or values.get("_source_attachment")
                or values.get("url")
                or values.get("attachment")
                or ""
            ).strip()
            value = (
                "yes"
                if count > 0
                or hint in {"yes", "y", "是", "有", "true", "1"}
                or (not hint and source_url.startswith(("http://", "https://")))
                else "no"
            )
        elif field_name == "split_row_type":
            value = {
                0: "split.row_type.none",
                1: "split.row_type.flow",
                2: "split.row_type.project",
                3: "split.row_type.cost_code",
            }.get(level, row.get(field_name, values.get(field_name, "")))
        elif field_name == "download_info":
            value = "0 / —"
        else:
            value = row.get(field_name, values.get(field_name))
        if isinstance(value, bool):
            canonical = "true" if value else "false"
        elif value is None:
            canonical = ""
        elif isinstance(value, (list, tuple)):
            canonical = " | ".join(str(item) for item in value)
        else:
            canonical = str(value)
        encoded = canonical.encode("utf-8")
        serialized.extend(str(len(encoded)).encode("ascii"))
        serialized.extend(b":")
        serialized.extend(encoded)
    # v1 rows without an explicit allocation retain their exact byte identity.
    # Two allocations under the same contract/code are different leaf inputs.
    allocation = str(values.get("allocation_line_id") or "")
    if allocation:
        encoded = allocation.encode("utf-8")
        serialized.extend(b"allocation_line_id:" + str(len(encoded)).encode("ascii") + b":" + encoded)
    return bytes(serialized)


def canonical_snapshot_content_hash(payload: Any) -> str:
    """Hash only shared business snapshot content, never user preferences."""
    if not isinstance(payload, dict):
        return canonical_content_hash(payload)
    business_payload = dict(payload)
    business_payload.pop("preferences", None)
    presentation = business_payload.get("presentation")
    if isinstance(presentation, dict):
        presentation = dict(presentation)
        metadata = presentation.get("metadata")
        if isinstance(metadata, dict) and "authoritative_footer" in metadata:
            metadata = dict(metadata)
            metadata.pop("authoritative_footer", None)
            presentation["metadata"] = metadata
            business_payload["presentation"] = presentation
    return canonical_content_hash(business_payload)


def _bind_authoritative_footer(
    envelope: SnapshotEnvelope,
    manifest: SnapshotManifest,
) -> SnapshotEnvelope:
    footer = dict(manifest.authoritative_footer or {})
    if manifest.scope.view_key != "flow":
        return envelope
    if not footer:
        raise SnapshotVerificationError("flow manifest authoritative footer is missing")
    payload = envelope.payload
    if not isinstance(payload, dict):
        return envelope
    payload = dict(payload)
    presentation = dict(payload.get("presentation") or {})
    metadata = dict(presentation.get("metadata") or {})
    metadata["authoritative_footer"] = footer
    presentation["metadata"] = metadata
    payload["presentation"] = presentation
    return SnapshotEnvelope(
        manifest=replace(envelope.manifest, authoritative_footer=footer),
        payload=payload,
    )


def canonical_preferences_hash(payload: Any) -> str:
    """Hash one account's preference envelope independently of business data."""
    if not isinstance(payload, dict):
        return canonical_content_hash(payload)
    preference_payload = dict(payload)
    preference_payload.pop("content_hash", None)
    return canonical_content_hash(preference_payload)


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _stored_missing_requirements(value: Any) -> tuple[str, ...]:
    try:
        decoded = json.loads(str(value or "[]"))
    except (TypeError, ValueError, json.JSONDecodeError):
        return ("cache.missing_requirements_malformed",)
    if not isinstance(decoded, list):
        return ("cache.missing_requirements_malformed",)
    return tuple(str(item) for item in decoded)


def _stored_authoritative_footer(value: Any) -> dict[str, Any]:
    try:
        decoded = json.loads(str(value or "{}"))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return dict(decoded) if isinstance(decoded, dict) else {}


def _scope_key(scope: CloudScope) -> str:
    return hashlib.sha256(scope.canonical().encode("utf-8")).hexdigest()


def _cache_key(manifest: SnapshotManifest) -> str:
    return hashlib.sha256(
        f"{_scope_key(manifest.scope)}\n{manifest.revision}\n{manifest.content_hash}".encode()
    ).hexdigest()


def _page_cache_key(
    scope: CloudScope,
    *,
    cursor: str,
    revision: str,
    logical_hash: str,
    event_sequence: int,
) -> str:
    return hashlib.sha256(
        (
            f"{_scope_key(scope)}\n{cursor}\n{revision}\n"
            f"{logical_hash}\n{int(event_sequence)}"
        ).encode()
    ).hexdigest()


def _validate_flow_page_identity(
    envelope: SnapshotEnvelope,
    *,
    cursor: str,
    logical_hash: str,
) -> dict[str, Any]:
    _verify_snapshot(envelope, expected=envelope.manifest)
    payload = envelope.payload
    paging = payload.get("paging") if isinstance(payload, dict) else None
    if not isinstance(paging, dict):
        raise SnapshotVerificationError("flow page paging identity is missing")
    if (
        str(paging.get("cursor") or "") != str(cursor or "")
        or str(paging.get("logical_hash") or "") != str(logical_hash or "")
        or int(paging.get("total_count") or 0) != envelope.manifest.total_count
        or str(paging.get("full_content_hash") or "")
        != envelope.manifest.full_content_hash
    ):
        raise SnapshotVerificationError("flow page full-content identity mismatch")
    return dict(paging)


def _validate_manifest(manifest: SnapshotManifest) -> None:
    if (not isinstance(manifest.content_hash_schema, str)
            or manifest.content_hash_schema not in {"snapshot_canonical.v1", "project_bucket_root.v2", "flow_bucket_root.v1"}):
        raise SnapshotVerificationError("snapshot content hash schema is unsupported")
    if manifest.content_hash_schema == "project_bucket_root.v2" and manifest.scope.view_key != "project_facts":
        raise SnapshotVerificationError("project root authority requires complete project facts")
    if manifest.content_hash_schema == "flow_bucket_root.v1" and (manifest.scope.view_key != "flow" or manifest.next_cursor):
        raise SnapshotVerificationError("FLOW root authority requires complete FLOW")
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
    if manifest.scope.view_key in CLOUD_UI_VIEW_KEYS:
        if manifest.state not in RUNTIME_PRESENTATION_STATES:
            raise SnapshotVerificationError("snapshot presentation state is invalid")
        if (
            manifest.presentation_contract_version
            not in SUPPORTED_PRESENTATION_CONTRACT_VERSIONS
        ):
            raise SnapshotVerificationError("snapshot presentation contract is unsupported")
        if manifest.missing_requirements != tuple(
            sorted(set(manifest.missing_requirements))
        ):
            raise SnapshotVerificationError("snapshot missing requirements are unstable")
    if manifest.scope.view_key == "flow" and (
        manifest.total_count < 0
        or not manifest.full_content_hash
        or not manifest.logical_hash
        or not manifest.authoritative_footer
    ):
        raise SnapshotVerificationError("flow manifest full-content identity is incomplete")


def _verify_snapshot(envelope: SnapshotEnvelope, *, expected: SnapshotManifest) -> None:
    _validate_manifest(envelope.manifest)
    if envelope.manifest != expected:
        raise SnapshotVerificationError("downloaded snapshot manifest mismatch")
    if envelope.manifest.scope.view_key == "flow":
        payload = envelope.payload if isinstance(envelope.payload, dict) else {}
        if payload.get("row_hash_schema") and expected.content_hash_schema != "flow_bucket_root.v1":
            raise SnapshotVerificationError("versioned FLOW rows require root authority")
        presentation = payload.get("presentation")
        metadata = presentation.get("metadata") if isinstance(presentation, dict) else None
        embedded_footer = (
            metadata.get("authoritative_footer") if isinstance(metadata, dict) else None
        )
        if embedded_footer is not None and (
            not isinstance(embedded_footer, dict)
            or embedded_footer != envelope.manifest.authoritative_footer
        ):
            raise SnapshotVerificationError("downloaded snapshot footer binding mismatch")
    if expected.content_hash_schema == "flow_bucket_root.v1":
        from .flow_bucket_hash import bundle_root_context
        from .flow_row_store import FlowRowStore

        payload = envelope.payload if isinstance(envelope.payload, dict) else {}
        store = payload.get("rows")
        paging = payload.get("paging")
        if not isinstance(paging, dict) or not isinstance(payload.get("missing_requirements"), (list, tuple)):
            raise SnapshotVerificationError("FLOW root envelope identity is malformed")
        context = bundle_root_context({"scope_key": expected.scope.project_id,
            "view_key": expected.scope.view_key, "revision": expected.revision}, payload)
        if (not isinstance(store, FlowRowStore) or store.bucket_index.schema != expected.content_hash_schema
                or store.context != context or payload.get("complete") is not True
                or payload.get("view_key") != "flow" or payload.get("projection_revision") != expected.revision
                or type(payload.get("total_count")) is not int or payload["total_count"] != expected.total_count
                or len(store) != expected.total_count or store.bucket_index.row_count != expected.total_count
                or payload.get("state") != expected.state
                or payload.get("presentation_contract_version") != expected.presentation_contract_version
                or tuple(payload.get("missing_requirements") or ()) != expected.missing_requirements):
            raise SnapshotVerificationError("FLOW root envelope lacks its verified content binding")
        if (not isinstance(paging, dict) or paging.get("cursor") or paging.get("next_cursor") or paging.get("has_more")
                or paging.get("total_count") != expected.total_count
                or paging.get("full_content_hash") != expected.full_content_hash
                or paging.get("logical_hash") != expected.logical_hash
                or embedded_footer != expected.authoritative_footer):
            raise SnapshotVerificationError("FLOW root envelope full-content identity mismatch")
        actual_hash = store.bucket_index.root
        if context.get("row_hash_schema") and expected.authoritative_footer.get("schema_version") != "flow_footer.bucket.v1":
            raise SnapshotVerificationError("versioned FLOW rows require bucket checksum authority")
        if expected.authoritative_footer.get("schema_version") == "flow_footer.bucket.v1":
            from .flow_bucket_hash import row_checksum_schema

            if (expected.authoritative_footer.get("row_content_hash_schema") != row_checksum_schema(context)
                    or expected.full_content_hash != store.bucket_index.row_content_hash
                    or paging.get("result_content_hash") != expected.full_content_hash
                    or expected.authoritative_footer.get("result_content_hash") != expected.full_content_hash):
                raise SnapshotVerificationError("FLOW bucket row checksum mismatch")
    elif expected.content_hash_schema == "project_bucket_root.v2":
        from .project_fact_store import ProjectFactStore

        store = envelope.payload
        if (not isinstance(store, ProjectFactStore) or store.bucket_index.schema != expected.content_hash_schema
                or store["org_id"] != expected.scope.org_id or store["project_id"] != expected.scope.project_id
                or store.get("revision") != expected.revision):
            raise SnapshotVerificationError("project root envelope lacks its verified content binding")
        actual_hash = store.bucket_index.root
    else:
        actual_hash = canonical_snapshot_content_hash(envelope.payload)
    if actual_hash != expected.content_hash:
        raise SnapshotVerificationError("downloaded snapshot content hash mismatch")


def _validate_project_view_source(envelope: SnapshotEnvelope) -> None:
    """Bind a locally assembled view to its separately verified server facts."""
    source = getattr(envelope, "source_manifest", None)
    payload = envelope.payload if isinstance(envelope.payload, dict) else {}
    authority = payload.get("source_authority")
    if source is None and authority is None:
        return
    from .project_facts import ASSEMBLER_VERSION, CANONICAL_FINANCIAL_SCHEMA, SCHEMA_VERSION

    if source is None or not isinstance(authority, dict):
        raise SnapshotVerificationError("local view source manifest is missing")
    if authority.get("schema_version") not in {SCHEMA_VERSION, CANONICAL_FINANCIAL_SCHEMA}:
        raise SnapshotVerificationError("local view source schema is unsupported")
    scope = envelope.manifest.scope
    expected = {
        "schema_version": authority["schema_version"], "content_hash": source.content_hash,
        "org_id": scope.org_id, "project_id": scope.project_id,
        "revision": source.revision, "assembler_version": ASSEMBLER_VERSION,
    }
    source_hash_schema = getattr(source, "content_hash_schema", "snapshot_canonical.v1")
    if source_hash_schema not in ("snapshot_canonical.v1", "project_bucket_root.v2"):
        raise SnapshotVerificationError("local view source hash schema is unsupported")
    if source_hash_schema != "snapshot_canonical.v1":
        expected["content_hash_schema"] = source_hash_schema
    if (source.scope.view_key != "project_facts" or source.scope.account_id != scope.account_id
            or source.scope.org_id != scope.org_id or source.scope.project_id != scope.project_id
            or source.revision != envelope.manifest.revision or source.event_sequence != envelope.manifest.event_sequence
            or authority != expected):
        raise SnapshotVerificationError("local view source authority does not match its manifest")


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
        if not authorized and requested_project_ids:
            raise SnapshotVerificationError("snapshot project identity is empty")
        if requested_project_ids and not set(requested_project_ids).issubset(authorized):
            raise SnapshotVerificationError(
                "snapshot project selection contains an unauthorized identity"
            )
        return
    if project_id not in authorized:
        raise SnapshotVerificationError("snapshot project identity is unauthorized")


def _validate_project_fact_preferences(payload: dict[str, Any]) -> None:
    preferences = payload.get("preferences") or {}
    if not isinstance(preferences, dict):
        raise SnapshotVerificationError("project facts preferences are malformed")
    for key, pref in preferences.items():
        if (key not in PROJECT_FACT_VIEW_KEYS or not isinstance(pref, dict) or pref.get("view_key") != key
                or not isinstance(pref.get("preferences"), dict)
                or pref.get("content_hash") != canonical_preferences_hash(pref)):
            raise SnapshotVerificationError("project facts preferences failed independent verification")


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
    if view_key == "project_facts":
        from .project_facts import ReadModelUnavailable, unpack_project_facts

        if expected_scope.project_id == "__org__":
            raise SnapshotVerificationError("project facts require one authorized project")
        try:
            unpack_project_facts(payload, expected_hash=envelope.manifest.content_hash,
                                 content_hash_schema=envelope.manifest.content_hash_schema,
                                 expected_org_id=expected_scope.org_id, expected_project_id=expected_scope.project_id)
        except (ReadModelUnavailable, TypeError, ValueError, KeyError) as exc:
            raise SnapshotVerificationError("project facts verification failed: " + str(exc)) from exc
        if str(payload.get("revision")) != envelope.manifest.revision or envelope.manifest.state not in {"ready", "verified_empty"}:
            raise SnapshotVerificationError("project facts manifest generation is invalid")
        _validate_project_fact_preferences(payload)
        return
    _validate_project_view_source(envelope)
    if payload.get("schema_version") != CLOUD_UI_SNAPSHOT_SCHEMA:
        raise SnapshotVerificationError("cloud UI snapshot schema is unsupported")
    if str(payload.get("view_key") or "") != view_key:
        raise SnapshotVerificationError("cloud UI snapshot view key mismatch")
    state = str(payload.get("state") or "")
    contract_version = str(payload.get("presentation_contract_version") or "")
    raw_missing = payload.get("missing_requirements")
    if state not in RUNTIME_PRESENTATION_STATES:
        raise SnapshotVerificationError("cloud UI snapshot state is invalid")
    if state in {"ready", "verified_empty"} and payload.get("complete") is not True:
        raise SnapshotVerificationError("cloud UI snapshot is incomplete")
    if contract_version not in SUPPORTED_PRESENTATION_CONTRACT_VERSIONS:
        raise SnapshotVerificationError("cloud UI snapshot presentation contract is unsupported")
    if not isinstance(raw_missing, list) or any(
        not isinstance(value, str) or not value.strip() for value in raw_missing
    ):
        raise SnapshotVerificationError("cloud UI snapshot missing requirements are malformed")
    missing_requirements = tuple(raw_missing)
    if missing_requirements != tuple(sorted(set(missing_requirements))):
        raise SnapshotVerificationError("cloud UI snapshot missing requirements are unstable")
    if state in {"ready", "verified_empty"} and missing_requirements:
        raise SnapshotVerificationError("publishable cloud UI snapshot has missing requirements")
    if state not in {"ready", "verified_empty"} and not missing_requirements:
        raise SnapshotVerificationError("nonterminal cloud UI snapshot omitted its reason")
    if (
        envelope.manifest.state != state
        or envelope.manifest.presentation_contract_version != contract_version
        or envelope.manifest.missing_requirements != missing_requirements
    ):
        raise SnapshotVerificationError("cloud UI snapshot manifest state mismatch")
    if not str(payload.get("projection_revision") or "").strip():
        raise SnapshotVerificationError("cloud UI snapshot projection revision is missing")
    rows = payload.get("rows")
    if not isinstance(rows, list):
        raise SnapshotVerificationError("cloud UI snapshot rows are malformed")
    try:
        total_count = int(payload.get("total_count"))
    except (TypeError, ValueError) as exc:
        raise SnapshotVerificationError("cloud UI snapshot total count is invalid") from exc
    if total_count < 0 or total_count != envelope.manifest.total_count:
        raise SnapshotVerificationError("cloud UI snapshot total count is invalid")
    if state == "ready" and total_count == 0:
        raise SnapshotVerificationError("ready cloud UI snapshot is empty")
    if state == "verified_empty" and total_count != 0:
        raise SnapshotVerificationError("verified-empty cloud UI snapshot has rows")
    for row in rows:
        _validate_cloud_ui_row(row)
    presentation = payload.get("presentation")
    if not isinstance(presentation, dict):
        raise SnapshotVerificationError("cloud UI snapshot presentation is malformed")
    if str(presentation.get("kind") or "") != view_key:
        raise SnapshotVerificationError("cloud UI snapshot presentation kind mismatch")
    if presentation.get("contract") != presentation_contract_payload(
        view_key, contract_version
    ):
        raise SnapshotVerificationError("cloud UI snapshot presentation contract mismatch")
    authority_evidence = presentation.get("authority_evidence")
    if not isinstance(authority_evidence, dict):
        raise SnapshotVerificationError("cloud UI snapshot completion evidence is missing")
    source_complete = authority_evidence.get("source_complete") is True
    if state in {"ready", "verified_empty"} and not source_complete:
        raise SnapshotVerificationError("cloud UI snapshot completion evidence is missing")
    expected_projects = (
        tuple(expected_scope.project_ids)
        if expected_scope.project_id == "__org__"
        else (expected_scope.project_id,)
    )
    if expected_projects and source_complete:
        project_row_counts = authority_evidence.get("project_row_counts")
        if (
            not isinstance(project_row_counts, dict)
            or set(project_row_counts) != set(expected_projects)
            or any(
                isinstance(value, bool) or not isinstance(value, int) or value < 0
                for value in project_row_counts.values()
            )
        ):
            raise SnapshotVerificationError(
                "cloud UI snapshot project completion evidence is malformed"
            )
    if state == "verified_empty" and authority_evidence.get("empty_query_complete") is not True:
        raise SnapshotVerificationError("cloud UI snapshot empty-state evidence is missing")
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
            or (total_count > 0 and page_count == 0)
            or not str(paging.get("logical_hash") or "").strip()
            or not str(paging.get("full_content_hash") or "").strip()
            or not str(paging.get("result_content_hash") or "").strip()
            or total_count != envelope.manifest.total_count
            or str(paging.get("full_content_hash") or "")
            != envelope.manifest.full_content_hash
            or str(paging.get("logical_hash") or "") != envelope.manifest.logical_hash
            or has_more != bool(next_cursor)
        ):
            raise SnapshotVerificationError("cloud UI snapshot paging identity is invalid")
    elif view_key in COMPOSITE_WIDGET_VIEW_KEYS and total_count != (
        semantic_presentation_total_count(view_key, rows, presentation)
    ):
        raise SnapshotVerificationError("cloud UI snapshot composite row count is invalid")
    elif view_key not in COMPOSITE_WIDGET_VIEW_KEYS and total_count != len(rows):
        raise SnapshotVerificationError("cloud UI snapshot row count is invalid")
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
    from .flow_column_values import FlowColumnValues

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
    if not isinstance(values, (dict, FlowColumnValues)) or not isinstance(field_revisions, dict):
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
    del authorized_project_ids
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
    raw_project_ids = metadata.get("project_ids")
    if not isinstance(raw_project_ids, list):
        raise SnapshotVerificationError("cloud UI snapshot project identity is malformed")
    normalized_project_ids = tuple(str(item or "").strip() for item in raw_project_ids)
    project_ids = set(normalized_project_ids)
    if (
        any(not project_id for project_id in normalized_project_ids)
        or len(project_ids) != len(normalized_project_ids)
    ):
        raise SnapshotVerificationError("cloud UI snapshot project identity is empty")
    if not project_ids and metadata.get("scope_catalog_complete") is not True:
        raise SnapshotVerificationError("cloud UI snapshot empty project catalog is unverified")
    if expected_project_ids and project_ids != expected_project_ids:
        raise SnapshotVerificationError(
            "cloud UI snapshot project identity does not match requested scope"
        )


def _require_edit_user(ready: SessionReady, expected_user_id: str) -> None:
    if expected_user_id and ready.user_id != expected_user_id:
        raise CloudRuntimeAuthError("edit belongs to a different signed-in account", code="account_changed")


def _validate_mutation(command: MutationCommand) -> None:
    if not command.operation or not command.entity_type or not command.entity_id:
        raise ValueError("mutation operation, entity type and entity id are required")
    if not command.expected_revision:
        raise ValueError("mutation expected revision is required")
    if command.revision_scope not in {"field", "row", "collection"}:
        raise ValueError("mutation revision scope is invalid")
    if command.revision_scope == "field" and not command.field_key:
        raise ValueError("field-scoped mutation requires a field key")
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
    seen = set()
    for event in result.scope_events:
        if (not isinstance(event, MutationScopeEvent) or not isinstance(event.scope_key, str)
                or not event.scope_key or event.scope_key != event.scope_key.strip()
                or type(event.event_sequence) is not int or not 0 < event.event_sequence <= result.event_sequence
                or event.event_sequence in seen):
            raise SnapshotVerificationError("mutation response scope events are invalid")
        seen.add(event.event_sequence)
        previous = event.previous_scope_sequence
        if previous is not None and (type(previous) is not int or not 0 <= previous < event.event_sequence):
            raise SnapshotVerificationError("mutation response scope predecessor is invalid")
    from .scalar_edit_delta import verified_scalar_delta

    try:
        verified_scalar_delta(result.payload, result.content_hash)
    except (ValueError, TypeError, KeyError) as exc:
        raise SnapshotVerificationError("committed scalar response failed verification") from exc


def _recoverable_mutation_from_payload(value: Any) -> RecoverableMutation:
    if not isinstance(value, Mapping):
        raise SnapshotVerificationError("recoverable mutation item is invalid")
    return RecoverableMutation(
        audit_id=str(value.get("audit_id") or ""),
        operation_id=str(value.get("operation_id") or ""),
        diagnostics_id=str(value.get("diagnostics_id") or ""),
        user_id=str(value.get("user_id") or ""),
        entity_key=str(value.get("entity_key") or ""),
        entity_type=str(value.get("entity_type") or ""),
        entity_id=str(value.get("entity_id") or ""),
        expected_revision=str(value.get("expected_revision") or ""),
        payload=dict(value.get("payload") or {}),
        created_at=str(value.get("created_at") or ""),
    )


def _validate_recoverable_mutation(item: RecoverableMutation) -> None:
    if (
        not item.audit_id
        or not item.entity_key
        or not item.entity_type
        or not item.entity_id
        or not item.expected_revision
        or not isinstance(item.payload, dict)
    ):
        raise SnapshotVerificationError("recoverable mutation item omitted authority metadata")


def _validate_change_event(event: ChangeEvent) -> None:
    if event.sequence <= 0:
        raise SnapshotVerificationError("change event sequence is invalid")
    if not event.revision or not event.content_hash or not event.event_type:
        raise SnapshotVerificationError("change event omitted authoritative metadata")
    if event.payload is None:
        raise SnapshotVerificationError("change event omitted authoritative payload")
    previous = event.previous_scope_sequence
    if previous is not None and (type(previous) is not int or not 0 <= previous < event.sequence):
        raise SnapshotVerificationError("change event scope predecessor is invalid")
    previous = event.previous_visible_sequence
    if previous is not None and (type(previous) is not int or previous < 0
                                 or not 0 < event.sequence - previous - 1 <= 1000):
        raise SnapshotVerificationError("change event scope sequence proof is invalid")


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


def _snapshot_scope_params(scope: CloudScope, *, complete_flow: bool = False) -> dict[str, str] | list[tuple[str, str]]:
    params = _scope_params(scope)
    if scope.view_key != "flow":
        return params
    if isinstance(params, dict):
        return params | {"limit": str(_FLOW_PAGE_LIMIT), **({"complete_flow": "true"} if complete_flow else {})}
    return [*params, ("limit", str(_FLOW_PAGE_LIMIT)), *([("complete_flow", "true")] if complete_flow else [])]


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
        content_hash_schema=payload.get("content_hash_schema", "snapshot_canonical.v1"),
        event_sequence=int(payload.get("event_sequence") or 0),
        state=str(payload.get("state") or "incomplete"),
        presentation_contract_version=str(
            payload.get("presentation_contract_version") or ""
        ),
        missing_requirements=tuple(
            str(value or "").strip()
            for value in payload.get("missing_requirements") or ()
            if str(value or "").strip()
        ),
        total_count=int(payload.get("total_count") or 0),
        full_content_hash=str(payload.get("full_content_hash") or ""),
        logical_hash=str(payload.get("logical_hash") or ""),
        next_cursor=str(payload.get("next_cursor") or ""),
        authoritative_footer=dict(payload.get("authoritative_footer") or {}),
        preferences=dict(payload.get("preferences") or {}),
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
        invalidation=dict(payload["invalidation"]) if isinstance(payload.get("invalidation"), dict) else None,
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
    except (ValueError, UnicodeError) as exc:
        if 200 <= int(getattr(response, "status_code", 200)) < 300:
            raise SnapshotVerificationError("cloud response contains invalid JSON") from exc
        # Error responses are not business snapshots. Do not decode the entire
        # response a second time (or put an unbounded HTML body into diagnostics).
        payload = {"message": "cloud response contains invalid JSON"}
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
                    previous_scope_sequence=payload.get("previous_scope_sequence"),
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
                    previous_visible_sequence=payload.get("previous_visible_sequence"),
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
