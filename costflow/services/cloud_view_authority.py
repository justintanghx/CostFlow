"""Fail-closed desktop authority state for the fourteen business views.

This module deliberately knows nothing about HTTP, SQLite, or Qt.  The
``CloudRuntime`` adapter owns transport/cache validation; this state machine
adds the UI publication boundary: an active session, exact scope, revision and
content hash must all validate before a complete snapshot can replace the
currently displayed one.  A newer generation always wins.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from costflow.views.grid_columns import ViewMode

from .cloud_runtime import (
    SnapshotVerificationError,
    _validate_project_view_source,
    canonical_content_hash,
    canonical_flow_content_hash,
    canonical_preferences_hash,
    canonical_snapshot_content_hash,
)
from .flow_column_values import FlowColumnValues
from .flow_row_store import FlowRowStore, FlowValueDict, FlowValueList
from .runtime_presentation import (
    COST_CODE_DISPLAY_FIELDS,
    PRESENTATION_STRUCTURE_FIELDS,
    RUNTIME_PRESENTATION_STATES,
    SUPPORTED_PRESENTATION_CONTRACT_VERSIONS,
    VIEW_PRESENTATION_CONTRACTS,
    RuntimePresentationError,
    presentation_contract_payload,
    presentation_widget_fields,
    semantic_presentation_total_count,
    validate_runtime_presentation_rows,
)

CLOUD_VIEW_KEYS = tuple(mode.value for mode in ViewMode)
CLOUD_UI_SNAPSHOT_SCHEMA = "cloud_ui_snapshot.v1"
COMPOSITE_VIEW_KEYS = frozenset(
    view_key for view_key, contract in VIEW_PRESENTATION_CONTRACTS.items() if contract.widget_fields
)
COMPOSITE_WIDGET_FIELDS = {
    view_key: frozenset(VIEW_PRESENTATION_CONTRACTS[view_key].widget_fields)
    for view_key in COMPOSITE_VIEW_KEYS
}


class SnapshotValidationError(RuntimeError):
    """Raised when a cloud snapshot is not safe to publish to the UI."""


@dataclass(frozen=True)
class ValidatedViewSnapshot:
    scope: Any
    revision: str
    content_hash: str
    event_sequence: int
    projection_revision: str
    state: str
    presentation_contract_version: str
    missing_requirements: tuple[str, ...]
    payload: dict[str, Any]
    rows: Sequence[dict[str, Any]]
    presentation: dict[str, Any]
    preferences: dict[str, Any]
    preferences_revision: str
    page_cursor: str = ""
    next_cursor: str = ""
    has_more: bool = False
    total_count: int = 0
    logical_hash: str = ""
    base_total_count: int = 0
    base_logical_hash: str = ""
    query_hash: str = ""
    full_content_hash: str = ""
    result_content_hash: str = ""
    source_manifest: Any = None


def snapshot_presentation_identity(snapshot: ValidatedViewSnapshot) -> tuple:
    """Bind reusable display data to its validated scope, facts and preferences."""
    source = snapshot.source_manifest
    return (
        _scope_signature(snapshot.scope), snapshot.revision, snapshot.content_hash,
        snapshot.projection_revision,
        (_scope_signature(source.scope), str(source.revision), source.content_hash) if source is not None else None,
        canonical_preferences_hash(snapshot.payload.get("preferences") or {}),
    )


class CloudAuthorityState:
    """Generation-guarded atomic publication state for cloud business views."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._generation = 0
        self._active_scope_signature: tuple[str, str, str, str, tuple[str, ...]] | None = None
        self._snapshots: dict[
            tuple[str, str, str, str, tuple[str, ...]],
            ValidatedViewSnapshot,
        ] = {}

    def begin(self, scope: Any) -> int:
        signature = _scope_signature(scope)
        if signature[3] not in CLOUD_VIEW_KEYS:
            raise SnapshotValidationError(f"unsupported cloud view: {signature[3]}")
        with self._lock:
            self._generation += 1
            self._active_scope_signature = signature
            return self._generation

    def cancel(self) -> int:
        """Invalidate every in-flight load and return the new generation."""
        with self._lock:
            self._generation += 1
            self._active_scope_signature = None
            return self._generation

    def is_current(self, scope: Any, generation: int) -> bool:
        signature = _scope_signature(scope)
        with self._lock:
            return int(generation) == self._generation and signature == self._active_scope_signature

    def current(self, scope: Any) -> ValidatedViewSnapshot | None:
        with self._lock:
            return self._snapshots.get(_scope_signature(scope))

    def apply_preference_update(
        self,
        scope: Any,
        *,
        preferences: dict[str, Any],
        revision: str,
        event_sequence: int = 0,
    ) -> ValidatedViewSnapshot | None:
        """Update display preferences without invalidating business rows.

        ``user_column_pref`` is a presentation-only mutation.  Re-reading the
        complete business snapshot after it succeeds wastes bandwidth and can
        overwrite the local layout that initiated the mutation.  The mutation
        response already contains the saved preference revision, so update the
        verified in-memory snapshot in place while leaving rows, projection
        identity and business presentation untouched.
        """

        signature = _scope_signature(scope)
        clean_revision = str(revision or "").strip()
        if not clean_revision:
            raise SnapshotValidationError("cloud preference revision is missing")
        clean_preferences = dict(preferences or {})
        with self._lock:
            current = self._snapshots.get(signature)
            if current is None:
                return None
            preference_envelope = {
                "view_key": signature[3],
                "preferences": clean_preferences,
                "revision": clean_revision,
            }
            preference_envelope["content_hash"] = canonical_preferences_hash(
                preference_envelope
            )
            payload = dict(current.payload)
            payload["preferences"] = preference_envelope
            updated = replace(
                current,
                payload=payload,
                preferences=clean_preferences,
                preferences_revision=clean_revision,
                content_hash=(current.content_hash if current.content_hash ==
                    getattr(getattr(current.payload.get("rows"), "bucket_index", None), "root", None)
                    else canonical_snapshot_content_hash(payload)),
                event_sequence=max(current.event_sequence, int(event_sequence or 0)),
            )
            self._snapshots[signature] = updated
            return updated

    def current_generation(self, scope: Any) -> int | None:
        """Return the active generation only when ``scope`` still owns it."""
        signature = _scope_signature(scope)
        with self._lock:
            if signature != self._active_scope_signature:
                return None
            return self._generation

    def discard(self, scope: Any, generation: int) -> bool:
        """Discard a current transport-valid snapshot rejected by the UI schema."""
        signature = _scope_signature(scope)
        with self._lock:
            if int(generation) != self._generation or signature != self._active_scope_signature:
                return False
            self._snapshots.pop(signature, None)
            return True

    def invalidate(self, scope: Any) -> bool:
        """Forget a previously published scope before a mandatory server reload."""
        signature = _scope_signature(scope)
        with self._lock:
            removed = self._snapshots.pop(signature, None) is not None
            if signature == self._active_scope_signature:
                self._generation += 1
                self._active_scope_signature = None
            return removed

    def apply_flow_incremental(self, scope: Any, event: Any) -> ValidatedViewSnapshot:
        """Publish a runtime-verified FLOW row delta without revalidating 43k rows."""

        from .scalar_flow_delta import FlowDisplayDelta

        display_delta = getattr(event, "flow_display_delta", None)
        if isinstance(display_delta, FlowDisplayDelta):
            return self._apply_flow_display_delta(scope, event, display_delta)
        signature = _scope_signature(scope)
        payload = getattr(event, "payload", None)
        if not isinstance(payload, dict) or payload.get("incremental_verified") is not True:
            raise SnapshotValidationError("FLOW incremental payload is not runtime verified")
        changed = payload.get("incremental_rows")
        if not isinstance(changed, list) or not changed:
            raise SnapshotValidationError("FLOW incremental payload has no changed rows")
        with self._lock:
            current = self._snapshots.get(signature)
            if current is None or signature != self._active_scope_signature:
                raise SnapshotValidationError("FLOW incremental payload has no active authority")
            if current.query_hash or len(current.rows) != current.total_count:
                raise SnapshotValidationError("FLOW incremental source is not complete")
            rows = list(current.rows)
            positions = {str(row.get("row_key") or ""): index for index, row in enumerate(rows)}
            changed_keys: set[str] = set()
            for raw in changed:
                row = _validate_row(raw)
                row_key = str(row.get("row_key") or "")
                if not row_key or row_key in changed_keys or row_key not in positions:
                    raise SnapshotValidationError("FLOW incremental row identity is invalid")
                changed_keys.add(row_key)
                rows[positions[row_key]] = row
            paging = payload.get("paging")
            if not isinstance(paging, dict):
                raise SnapshotValidationError("FLOW incremental paging identity is missing")
            try:
                sequence = int(getattr(event, "sequence", 0) or 0)
                total_count = int(paging.get("total_count") or 0)
            except (TypeError, ValueError) as exc:
                raise SnapshotValidationError("FLOW incremental identity is malformed") from exc
            full_hash = str(paging.get("full_content_hash") or "")
            logical_hash = str(paging.get("logical_hash") or "")
            revision = str(getattr(event, "revision", "") or "")
            if (
                sequence <= current.event_sequence
                or total_count != current.total_count
                or not revision
                or not full_hash
                or not logical_hash
            ):
                raise SnapshotValidationError("FLOW incremental revision identity is invalid")
            updated_payload = dict(current.payload)
            updated_payload["rows"] = rows
            updated_payload["projection_revision"] = revision
            updated_payload["paging"] = dict(paging)
            presentation = payload.get("presentation")
            if not isinstance(presentation, dict):
                raise SnapshotValidationError("FLOW incremental presentation is missing")
            incremental_state = str(payload.get("state") or "")
            incremental_contract = str(payload.get("presentation_contract_version") or "")
            incremental_missing = payload.get("missing_requirements")
            if (
                incremental_state != "ready"
                or incremental_contract != current.presentation_contract_version
                or incremental_missing != []
                or presentation.get("contract")
                != presentation_contract_payload(scope.view_key, incremental_contract)
            ):
                raise SnapshotValidationError("FLOW incremental presentation state is invalid")
            updated_payload["presentation"] = dict(presentation)
            updated_payload["state"] = incremental_state
            updated_payload["presentation_contract_version"] = incremental_contract
            updated_payload["missing_requirements"] = []
            updated = replace(
                current,
                revision=revision,
                content_hash=str(getattr(event, "content_hash", "") or ""),
                event_sequence=sequence,
                projection_revision=revision,
                payload=updated_payload,
                rows=tuple(rows),
                presentation=dict(presentation),
                state=incremental_state,
                presentation_contract_version=incremental_contract,
                missing_requirements=(),
                page_cursor="",
                next_cursor="",
                has_more=False,
                total_count=total_count,
                logical_hash=logical_hash,
                base_total_count=total_count,
                base_logical_hash=logical_hash,
                query_hash="",
                full_content_hash=full_hash,
                result_content_hash=full_hash,
            )
            self._snapshots[signature] = updated
            return updated

    def _apply_flow_display_delta(self, scope, event, delta):
        from .cloud_runtime import _verify_snapshot
        from .flow_row_store import FlowRowStore

        envelope = delta.envelope
        manifest, payload = envelope.manifest, envelope.payload
        signature = _scope_signature(scope)
        with self._lock:
            current = self._snapshots.get(signature)
            if (current is None or signature != self._active_scope_signature
                    or _scope_signature(manifest.scope) != signature or current.query_hash
                    or len(current.rows) != current.total_count or current.content_hash != delta.base_root
                    or manifest.event_sequence <= current.event_sequence
                    or (event.revision, event.content_hash, event.sequence) !=
                       (manifest.revision, manifest.content_hash, manifest.event_sequence)):
                raise SnapshotValidationError("FLOW display delta differs from active authority")
            store = payload.get("rows")
            if (not isinstance(store, FlowRowStore) or (not delta.source_update and len(store) != current.total_count)
                    or payload.get("state") != "ready" or payload.get("missing_requirements") != []
                    or payload.get("presentation_contract_version") != current.presentation_contract_version
                    or payload.get("preferences") != current.payload.get("preferences")):
                raise SnapshotValidationError("FLOW display delta presentation differs from its baseline")
            _verify_snapshot(envelope, expected=manifest)
            for row in delta.upserts:
                _validate_row(row)
                if store.row(row["row_key"]) != row:
                    raise SnapshotValidationError("FLOW display row differs from verified store")
            if (not delta.source_update and (not delta.upserts or delta.deletes)
                    or len({row["row_key"] for row in delta.upserts}) != len(delta.upserts)):
                raise SnapshotValidationError("FLOW display rows are empty or duplicated")
            old_ids = current.rows.row_id_to_position
            removed = set(delta.deletes)
            upsert_ids = {row["row_key"] for row in delta.upserts}
            if (len(removed) != len(delta.deletes) or removed & upsert_ids
                    or any(identity not in old_ids or identity in store.row_id_to_position for identity in removed)
                    or len(store) != len(current.rows) - len(removed) + sum(identity not in old_ids for identity in upsert_ids)):
                raise SnapshotValidationError("FLOW display structural delta differs from its baseline")
            updated = replace(current, revision=manifest.revision, content_hash=manifest.content_hash,
                event_sequence=manifest.event_sequence, projection_revision=manifest.revision, payload=payload,
                rows=store, presentation=payload["presentation"], page_cursor="", next_cursor="", has_more=False,
                total_count=len(store), logical_hash=manifest.logical_hash, base_total_count=len(store),
                base_logical_hash=manifest.logical_hash, query_hash="", full_content_hash=manifest.full_content_hash,
                result_content_hash=manifest.full_content_hash)
            self._snapshots[signature] = updated
            return updated

    def restore(self, scope: Any, snapshot: ValidatedViewSnapshot, *, generation: int) -> None:
        """Restore an already verified page inside the unchanged authority generation."""
        signature = _scope_signature(scope)
        if _scope_signature(snapshot.scope) != signature:
            raise SnapshotValidationError("cloud snapshot restore scope mismatch")
        with self._lock:
            if int(generation) != self._generation or signature != self._active_scope_signature:
                raise SnapshotValidationError("stale generation cannot restore cloud view")
            self._snapshots[signature] = snapshot

    def load(
        self,
        runtime: Any,
        scope: Any,
        *,
        generation: int,
        expected_project_root: str = "",
    ) -> ValidatedViewSnapshot:
        """Load, verify, and atomically publish one complete authoritative snapshot."""
        if not self.is_current(scope, generation):
            raise SnapshotValidationError("stale generation cannot load cloud view")
        ready = runtime.ensure_session_ready()
        if not bool(getattr(ready, "active", False)):
            raise SnapshotValidationError("active cloud session is required")
        current = self.current(scope)
        revalidate = getattr(runtime, "revalidate_authoritative_snapshot", None)
        verified_reader = getattr(runtime, "load_validated_view_snapshot", None)
        prepared = None
        if callable(verified_reader):
            prepared = verified_reader(scope, revalidate=current is not None and not expected_project_root)
            if expected_project_root:
                source = getattr(prepared, "source_manifest", None)
                if (source is None or getattr(source, "content_hash_schema", "") != "project_bucket_root.v2"
                        or source.content_hash != expected_project_root):
                    raise SnapshotValidationError("committed project display root changed")
            if not isinstance(prepared, ValidatedViewSnapshot) or _scope_signature(prepared.scope) != _scope_signature(scope):
                raise SnapshotValidationError("verified runtime returned an invalid UI scope")
            envelope = None
            manifest = prepared
        else:
            if expected_project_root:
                raise SnapshotValidationError("committed project display requires the verified runtime reader")
            envelope = (
                revalidate(scope)
                if current is not None and callable(revalidate)
                else runtime.load_authoritative_snapshot(scope)
            )
            manifest = getattr(envelope, "manifest", None)
        if (
            manifest is not None
            and current is not None
            and current.revision == str(getattr(manifest, "revision", "") or "")
            and current.content_hash == str(getattr(manifest, "content_hash", "") or "")
            and current.event_sequence == int(getattr(manifest, "event_sequence", 0) or 0)
            and (prepared is None or (
                current.source_manifest == prepared.source_manifest
                and current.payload.get("preferences") == prepared.payload.get("preferences")
            ))
        ):
            with self._lock:
                if (
                    int(generation) != self._generation
                    or _scope_signature(scope) != self._active_scope_signature
                ):
                    raise SnapshotValidationError("stale generation cannot publish cloud view")
                self._snapshots[_scope_signature(scope)] = current
            return current
        try:
            snapshot = prepared if prepared is not None else validate_view_snapshot(envelope, expected_scope=scope)
        except SnapshotValidationError:
            discard = getattr(runtime, "discard_candidate", None)
            if callable(discard):
                discard(scope)
            raise
        with self._lock:
            if (
                int(generation) != self._generation
                or _scope_signature(scope) != self._active_scope_signature
            ):
                raise SnapshotValidationError("stale generation cannot publish cloud view")
            self._snapshots[_scope_signature(scope)] = snapshot
        return snapshot

    def load_page(
        self,
        runtime: Any,
        scope: Any,
        *,
        generation: int,
        cursor: str,
        expected_revision: str,
        expected_logical_hash: str,
    ) -> ValidatedViewSnapshot:
        """Validate one continuation page without replacing the published revision."""
        if not self.is_current(scope, generation):
            raise SnapshotValidationError("stale generation cannot load cloud view page")
        current = self.current(scope)
        if current is None:
            raise SnapshotValidationError("cloud view page has no published first page")
        envelope = runtime.load_authoritative_page(
            scope,
            cursor=cursor,
            expected_revision=expected_revision,
            expected_logical_hash=expected_logical_hash,
            expected_event_sequence=current.event_sequence,
        )
        page = validate_view_snapshot(envelope, expected_scope=scope)
        if (
            page.state != "ready"
            or page.presentation_contract_version != current.presentation_contract_version
            or page.missing_requirements
            or page.revision != current.revision
            or page.projection_revision != current.projection_revision
            or page.event_sequence != current.event_sequence
            or page.preferences_revision != current.preferences_revision
            or page.logical_hash != expected_logical_hash
            or page.total_count != current.total_count
            or page.base_total_count != current.base_total_count
            or page.base_logical_hash != current.base_logical_hash
            or page.query_hash != current.query_hash
            or page.full_content_hash != current.full_content_hash
            or page.result_content_hash != current.result_content_hash
            or page.page_cursor != str(cursor or "")
        ):
            raise SnapshotValidationError("cloud view page changed logical revision")
        if not self.is_current(scope, generation):
            raise SnapshotValidationError("stale generation cannot publish cloud view page")
        return page

    def load_query(
        self,
        runtime: Any,
        scope: Any,
        *,
        generation: int,
        cursor: str,
        expected_revision: str,
        expected_base_logical_hash: str,
        expected_event_sequence: int,
    ) -> ValidatedViewSnapshot:
        """Publish the first server-evaluated page for one base flow revision."""
        if not self.is_current(scope, generation):
            raise SnapshotValidationError("stale generation cannot load cloud flow query")
        envelope = runtime.load_authoritative_page(
            scope,
            cursor=cursor,
            expected_revision=expected_revision,
            expected_logical_hash=expected_base_logical_hash,
            expected_event_sequence=expected_event_sequence,
        )
        page = validate_view_snapshot(envelope, expected_scope=scope)
        if (
            page.state not in {"ready", "verified_empty"}
            or page.presentation_contract_version
            not in SUPPORTED_PRESENTATION_CONTRACT_VERSIONS
            or page.missing_requirements
            or page.revision != str(expected_revision or "")
            or page.event_sequence != int(expected_event_sequence)
            or page.base_logical_hash != str(expected_base_logical_hash or "")
            or not page.query_hash
            or not page.full_content_hash
            or not page.result_content_hash
            or page.page_cursor != str(cursor or "")
        ):
            raise SnapshotValidationError("cloud flow query changed base logical revision")
        with self._lock:
            if (
                int(generation) != self._generation
                or _scope_signature(scope) != self._active_scope_signature
            ):
                raise SnapshotValidationError("stale generation cannot publish cloud flow query")
            self._snapshots[_scope_signature(scope)] = page
        return page


def validate_view_snapshot(
    envelope: Any,
    *,
    expected_scope: Any,
) -> ValidatedViewSnapshot:
    manifest = getattr(envelope, "manifest", None)
    payload = getattr(envelope, "payload", None)
    if manifest is None or not isinstance(payload, dict):
        raise SnapshotValidationError("cloud snapshot envelope is malformed")
    scope = getattr(manifest, "scope", None)
    if _scope_signature(scope) != _scope_signature(expected_scope):
        raise SnapshotValidationError("cloud snapshot scope mismatch")
    _required_revision(
        getattr(manifest, "revision", None),
        "cloud snapshot revision is missing",
    )
    content_hash = str(getattr(manifest, "content_hash", "") or "")
    root_flow = getattr(manifest, "content_hash_schema", "") == "flow_bucket_root.v1"
    if root_flow:
        from .cloud_runtime import _verify_snapshot

        try:
            _verify_snapshot(envelope, expected=manifest)
        except (SnapshotVerificationError, ValueError, KeyError, TypeError) as exc:
            raise SnapshotValidationError("cloud FLOW root identity mismatch") from exc
    else:
        actual_hash = canonical_snapshot_content_hash(payload)
        if not content_hash or content_hash != actual_hash:
            raise SnapshotValidationError("cloud snapshot content hash mismatch")
    return _validate_view_snapshot_structure(envelope, expected_scope=expected_scope)


def _validate_view_snapshot_structure(
    envelope: Any,
    *,
    expected_scope: Any,
    _complete_flow_checksum=None,
) -> ValidatedViewSnapshot:
    """Validate UI structure after content verification in the same owned read.

    The public validator always verifies content first. The only other caller
    consumes a fresh, verified legacy cache payload before its envelope escapes.
    This function does not establish reusable trust for an arbitrary envelope.
    """
    manifest = getattr(envelope, "manifest", None)
    payload = getattr(envelope, "payload", None)
    if manifest is None or not isinstance(payload, dict):
        raise SnapshotValidationError("cloud snapshot envelope is malformed")
    scope = getattr(manifest, "scope", None)
    if _scope_signature(scope) != _scope_signature(expected_scope):
        raise SnapshotValidationError("cloud snapshot scope mismatch")
    revision = _required_revision(
        getattr(manifest, "revision", None),
        "cloud snapshot revision is missing",
    )
    content_hash = str(getattr(manifest, "content_hash", "") or "")
    root_flow = getattr(manifest, "content_hash_schema", "") == "flow_bucket_root.v1"
    try:
        _validate_project_view_source(envelope)
    except SnapshotVerificationError as exc:
        raise SnapshotValidationError(str(exc)) from exc
    try:
        event_sequence = int(getattr(manifest, "event_sequence", -1))
    except (TypeError, ValueError) as exc:
        raise SnapshotValidationError("cloud snapshot event sequence is malformed") from exc
    if event_sequence < 0:
        raise SnapshotValidationError("cloud snapshot event sequence is missing")
    if payload.get("schema_version") != CLOUD_UI_SNAPSHOT_SCHEMA:
        raise SnapshotValidationError("cloud snapshot schema is unsupported")
    expected_view_key = _scope_signature(expected_scope)[3]
    if str(payload.get("view_key") or "") != expected_view_key:
        raise SnapshotValidationError("cloud snapshot view key mismatch")
    contract_version = str(payload.get("presentation_contract_version") or "")
    if contract_version not in SUPPORTED_PRESENTATION_CONTRACT_VERSIONS:
        raise SnapshotValidationError("cloud snapshot presentation contract is unsupported")
    snapshot_state = str(payload.get("state") or "")
    if snapshot_state not in RUNTIME_PRESENTATION_STATES:
        raise SnapshotValidationError("cloud snapshot state is invalid")
    raw_missing = payload.get("missing_requirements")
    if not isinstance(raw_missing, list) or any(
        not isinstance(value, str) or not value.strip() for value in raw_missing
    ):
        raise SnapshotValidationError("cloud snapshot missing requirements are malformed")
    missing_requirements = tuple(raw_missing)
    if missing_requirements != tuple(sorted(set(missing_requirements))):
        raise SnapshotValidationError("cloud snapshot missing requirements are unstable")
    publishable = snapshot_state in {"ready", "verified_empty"}
    if publishable and payload.get("complete") is not True:
        raise SnapshotValidationError("cloud snapshot transport is incomplete")
    if publishable and missing_requirements:
        raise SnapshotValidationError("complete cloud snapshot has missing requirements")
    if not publishable and not missing_requirements:
        raise SnapshotValidationError("nonterminal cloud snapshot omitted its reason")
    if str(getattr(manifest, "state", snapshot_state) or "") != snapshot_state:
        raise SnapshotValidationError("cloud snapshot manifest state mismatch")
    if (
        str(getattr(manifest, "presentation_contract_version", contract_version) or "")
        != contract_version
    ):
        raise SnapshotValidationError("cloud snapshot manifest contract mismatch")
    if tuple(getattr(manifest, "missing_requirements", missing_requirements)) != (
        missing_requirements
    ):
        raise SnapshotValidationError("cloud snapshot manifest requirements mismatch")
    projection_revision = _required_revision(
        payload.get("projection_revision") if "projection_revision" in payload else None,
        "cloud snapshot projection revision is missing",
    )
    rows = payload.get("rows")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise SnapshotValidationError("cloud snapshot rows are malformed")
    wire_shape = str(payload.get("wire_shape") or "")
    expected_wire_shape = {
        "cost_code": "cost_code_sparse_display.v1",
        "payment": "payment_identity_widget.v1",
    }.get(expected_view_key, "")
    if wire_shape and wire_shape != expected_wire_shape:
        raise SnapshotValidationError("cloud snapshot wire shape is unsupported for this view")
    if wire_shape == "cost_code_sparse_display.v1":
        expanded_rows = []
        for raw_row in rows:
            row = dict(raw_row)
            values = dict(row.get("values") or {})
            for field in PRESENTATION_STRUCTURE_FIELDS:
                if field not in row:
                    raise SnapshotValidationError(
                        "cloud snapshot sparse presentation is incomplete"
                    )
                values[field] = row[field]
            if expected_view_key == "cost_code":
                for field in COST_CODE_DISPLAY_FIELDS:
                    values.setdefault(field, "")
            row["values"] = values
            expanded_rows.append(row)
        rows = expanded_rows
    # Storage representation is independent of the wire hash schema. Keep
    # legacy canonical snapshots compact too, after the same hash verification.
    retain_flow = expected_view_key == "flow" and isinstance(rows, FlowRowStore)
    if root_flow or retain_flow:
        for row in rows:
            _validate_row(row, preserve_verified=True)
        validated_rows = rows
    else:
        validated_rows = tuple(_validate_row(row) for row in rows)
    if wire_shape == "payment_identity_widget.v1":
        row_keys = {row["row_key"] for row in validated_rows}
        entities = {(row["entity_type"], row["entity_id"]) for row in validated_rows}
        if len(row_keys) != len(validated_rows) or len(entities) != len(validated_rows):
            raise SnapshotValidationError("cloud payment identity index is duplicated")
    else:
        try:
            validated_rows = validate_runtime_presentation_rows(
                expected_view_key,
                validated_rows,
                preserve_verified=root_flow or retain_flow,
                allow_external_parents=(
                    expected_view_key == ViewMode.FLOW.value
                    and bool((payload.get("paging") or {}).get("cursor"))
                ),
            )
        except RuntimePresentationError as exc:
            raise SnapshotValidationError(str(exc)) from exc
    presentation = payload.get("presentation")
    if not isinstance(presentation, dict):
        raise SnapshotValidationError("cloud snapshot presentation is malformed")
    if str(presentation.get("kind") or "") != expected_view_key:
        raise SnapshotValidationError("cloud snapshot presentation kind mismatch")
    if presentation.get("contract") != presentation_contract_payload(
        expected_view_key, contract_version
    ):
        raise SnapshotValidationError("cloud snapshot presentation fields do not match contract")
    authority_evidence = presentation.get("authority_evidence")
    if not isinstance(authority_evidence, dict):
        raise SnapshotValidationError("cloud snapshot source completion evidence is missing")
    if publishable and authority_evidence.get("source_complete") is not True:
        raise SnapshotValidationError("cloud snapshot source completion evidence is missing")
    if snapshot_state == "verified_empty" and authority_evidence.get(
        "empty_query_complete"
    ) is not True:
        raise SnapshotValidationError("cloud snapshot empty-state evidence is missing")
    if not str(presentation.get("source_schema_version") or ""):
        raise SnapshotValidationError("cloud snapshot source schema version is missing")
    if not isinstance(presentation.get("metadata"), dict):
        raise SnapshotValidationError("cloud snapshot presentation metadata is malformed")
    _validate_presentation_scope(
        presentation["metadata"],
        expected_project_id=_scope_signature(expected_scope)[2],
    )
    widget_payload = presentation.get("widget_payload")
    if expected_view_key in COMPOSITE_VIEW_KEYS:
        if not isinstance(widget_payload, dict) or not widget_payload:
            raise SnapshotValidationError("cloud composite widget payload is malformed")
        expected_fields = frozenset(
            presentation_widget_fields(expected_view_key, contract_version)
        )
        actual_fields = frozenset(str(field) for field in widget_payload)
        if actual_fields != expected_fields:
            raise SnapshotValidationError("cloud composite widget payload schema is invalid")
    elif "widget_payload" in presentation:
        raise SnapshotValidationError("cloud grid view must not contain a widget payload")
    preferences = payload.get("preferences")
    if not isinstance(preferences, dict):
        raise SnapshotValidationError("cloud snapshot preferences are malformed")
    if str(preferences.get("view_key") or "") != expected_view_key:
        raise SnapshotValidationError("cloud snapshot preference view key mismatch")
    preference_values = preferences.get("preferences")
    if not isinstance(preference_values, dict):
        raise SnapshotValidationError("cloud snapshot preference values are malformed")
    preference_hash = str(preferences.get("content_hash") or "").strip()
    if not preference_hash or preference_hash != canonical_preferences_hash(preferences):
        raise SnapshotValidationError("cloud snapshot preference hash is invalid")
    preferences_revision = _required_revision(
        preferences.get("revision") if "revision" in preferences else None,
        "cloud snapshot preference revision is missing",
    )
    paging = payload.get("paging")
    page_cursor = ""
    next_cursor = ""
    has_more = False
    try:
        total_count = int(payload.get("total_count"))
    except (TypeError, ValueError) as exc:
        raise SnapshotValidationError("cloud snapshot total count is invalid") from exc
    if total_count < 0:
        raise SnapshotValidationError("cloud snapshot total count is invalid")
    if snapshot_state == "ready" and total_count == 0:
        raise SnapshotValidationError("ready cloud snapshot is empty")
    if snapshot_state == "verified_empty" and total_count != 0:
        raise SnapshotValidationError("verified-empty cloud snapshot is not empty")
    logical_hash = content_hash
    base_total_count = total_count
    base_logical_hash = logical_hash
    query_hash = ""
    full_content_hash = content_hash
    result_content_hash = content_hash
    if paging is not None:
        if expected_view_key != ViewMode.FLOW.value or not isinstance(paging, dict):
            raise SnapshotValidationError("cloud snapshot paging contract is invalid")
        try:
            page_count = int(paging.get("page_count"))
            total_count = int(paging.get("total_count"))
            base_total_count = int(paging.get("base_total_count", total_count))
        except (TypeError, ValueError) as exc:
            raise SnapshotValidationError("cloud snapshot paging counts are invalid") from exc
        page_cursor = str(paging.get("cursor") or "")
        next_cursor = str(paging.get("next_cursor") or "")
        has_more = bool(paging.get("has_more"))
        logical_hash = str(paging.get("logical_hash") or "").strip()
        base_logical_hash = str(paging.get("base_logical_hash") or logical_hash).strip()
        query_hash = str(paging.get("query_hash") or "").strip()
        full_content_hash = str(paging.get("full_content_hash") or "").strip()
        result_content_hash = str(paging.get("result_content_hash") or "").strip()
        if (
            page_count != len(validated_rows)
            or total_count < page_count
            or base_total_count < total_count
            or not logical_hash
            or not base_logical_hash
            or not full_content_hash
            or not result_content_hash
            or total_count != int(getattr(manifest, "total_count", total_count) or 0)
            or full_content_hash
            != str(getattr(manifest, "full_content_hash", full_content_hash) or "")
            or logical_hash != str(getattr(manifest, "logical_hash", logical_hash) or "")
            or has_more != bool(next_cursor)
            or (query_hash and not page_cursor.startswith("fq"))
            or (not query_hash and base_logical_hash != logical_hash)
            or (not query_hash and base_total_count != total_count)
        ):
            raise SnapshotValidationError("cloud snapshot paging identity is invalid")
        if not page_cursor and not has_more:
            if len(validated_rows) != total_count:
                raise SnapshotValidationError("complete cloud flow row count is invalid")
            if not root_flow:
                checksum = (_complete_flow_checksum(envelope, validated_rows, canonical_flow_content_hash)
                            if _complete_flow_checksum is not None else canonical_flow_content_hash(validated_rows))
                if checksum != result_content_hash:
                    raise SnapshotValidationError("complete cloud flow content hash is invalid")
        elif (
            not page_cursor
            and snapshot_state == "ready"
            and total_count > 0
            and not validated_rows
        ):
            raise SnapshotValidationError("ready cloud flow first page is empty")
    elif expected_view_key in COMPOSITE_VIEW_KEYS and total_count != (
        semantic_presentation_total_count(
            expected_view_key,
            validated_rows,
            presentation,
        )
    ):
        raise SnapshotValidationError("cloud composite semantic row count is invalid")
    elif expected_view_key not in COMPOSITE_VIEW_KEYS and total_count != len(validated_rows):
        raise SnapshotValidationError("cloud snapshot row count is invalid")
    elif total_count != int(getattr(manifest, "total_count", total_count) or 0):
        raise SnapshotValidationError("cloud snapshot manifest row count is invalid")
    if root_flow or retain_flow:
        # Both validators retain the exact immutable verified store.
        validated_rows = rows
    return ValidatedViewSnapshot(
        scope=scope,
        revision=revision,
        content_hash=content_hash,
        event_sequence=event_sequence,
        projection_revision=projection_revision,
        state=snapshot_state,
        presentation_contract_version=contract_version,
        missing_requirements=missing_requirements,
        payload=dict(payload),
        rows=validated_rows,
        presentation=dict(presentation),
        preferences=dict(preference_values),
        preferences_revision=preferences_revision,
        page_cursor=page_cursor,
        next_cursor=next_cursor,
        has_more=has_more,
        total_count=total_count,
        logical_hash=logical_hash,
        base_total_count=base_total_count,
        base_logical_hash=base_logical_hash,
        query_hash=query_hash,
        full_content_hash=full_content_hash,
        result_content_hash=result_content_hash,
        source_manifest=getattr(envelope, "source_manifest", None),
    )


def _validate_row(row: dict[str, Any], *, preserve_verified: bool = False) -> dict[str, Any]:
    if preserve_verified and not isinstance(row, FlowValueDict):
        raise SnapshotValidationError("retained FLOW validation requires immutable rows")
    row_key = str(row.get("row_key") or "")
    entity_type = str(row.get("entity_type") or "")
    entity_id = str(row.get("entity_id") or "")
    row_revision = _required_revision(
        row.get("row_revision") if "row_revision" in row else None,
        "cloud snapshot row identity is malformed",
    )
    values = row.get("values")
    field_revisions = row.get("field_revisions")
    editable_fields = row.get("editable_fields")
    field_mutations = row.get("field_mutations")
    row_actions = row.get("row_actions", {})
    if not row_key or not entity_type or not entity_id:
        raise SnapshotValidationError("cloud snapshot row identity is malformed")
    if not isinstance(values, (dict, FlowColumnValues)):
        raise SnapshotValidationError("cloud snapshot row values are malformed")
    if not isinstance(field_revisions, dict):
        raise SnapshotValidationError("cloud snapshot field revisions are malformed")
    if not isinstance(editable_fields, list) or any(
        not isinstance(field, str) or not field for field in editable_fields
    ):
        raise SnapshotValidationError("cloud snapshot editable fields are malformed")
    if not isinstance(field_mutations, dict):
        raise SnapshotValidationError("cloud snapshot field mutations are malformed")
    if not isinstance(row_actions, dict):
        raise SnapshotValidationError("cloud snapshot row actions are malformed")
    for field in editable_fields:
        if field not in values:
            raise SnapshotValidationError("editable field has no authoritative value")
        if field not in field_revisions:
            raise SnapshotValidationError("editable field revision is missing")
        _required_revision(
            field_revisions[field],
            "editable field revision is missing",
        )
        descriptor = field_mutations.get(field)
        if not isinstance(descriptor, dict):
            raise SnapshotValidationError("editable field mutation descriptor is missing")
        operation = str(descriptor.get("operation") or "")
        if not operation or operation == "field.update":
            raise SnapshotValidationError("editable field mutation operation is unsupported")
        if not str(descriptor.get("entity_type") or ""):
            raise SnapshotValidationError("editable field mutation entity type is missing")
        if not str(descriptor.get("entity_id") or ""):
            raise SnapshotValidationError("editable field mutation entity id is missing")
        descriptor_field = str(descriptor.get("field_key") or "")
        typed_alias = (
            field,
            str(descriptor.get("entity_type") or ""),
            descriptor_field,
        ) == ("flow_amount", "flow_amount_override", "amount")
        if descriptor_field != field and not typed_alias:
            raise SnapshotValidationError("editable field mutation key mismatch")
        if not isinstance(descriptor.get("payload"), dict):
            raise SnapshotValidationError("editable field mutation payload is malformed")
    if preserve_verified:
        for action, descriptor in row_actions.items():
            _validate_row_action(str(action), descriptor, preserve_verified=True)
        return row
    normalized = dict(row)
    normalized["row_key"] = row_key
    normalized["entity_type"] = entity_type
    normalized["entity_id"] = entity_id
    normalized["row_revision"] = row_revision
    normalized["values"] = values if isinstance(values, (FlowValueDict, FlowColumnValues)) else dict(values)
    normalized["field_revisions"] = field_revisions if isinstance(field_revisions, FlowValueDict) else dict(field_revisions)
    normalized["editable_fields"] = editable_fields if isinstance(editable_fields, FlowValueList) else list(editable_fields)
    normalized["field_mutations"] = {
        str(field): dict(descriptor)
        for field, descriptor in field_mutations.items()
        if isinstance(descriptor, dict)
    }
    normalized["row_actions"] = {
        str(action): _validate_row_action(str(action), descriptor)
        for action, descriptor in row_actions.items()
    }
    return normalized


def _validate_row_action(action: str, descriptor: Any, *, preserve_verified: bool = False) -> dict[str, Any]:
    if not action or not isinstance(descriptor, dict):
        raise SnapshotValidationError("cloud snapshot row action is malformed")
    entity_type = str(descriptor.get("entity_type") or "")
    entity_id = str(descriptor.get("entity_id") or "")
    expected_revision = _required_revision(
        descriptor.get("expected_revision") if "expected_revision" in descriptor else None,
        "cloud snapshot row action revision is missing",
    )
    operations = descriptor.get("operations")
    payload = descriptor.get("payload")
    if not entity_type or not entity_id:
        raise SnapshotValidationError("cloud snapshot row action identity is malformed")
    if (
        not isinstance(operations, list)
        or not operations
        or any(not isinstance(operation, str) or not operation for operation in operations)
    ):
        raise SnapshotValidationError("cloud snapshot row action operations are malformed")
    if not isinstance(payload, dict):
        raise SnapshotValidationError("cloud snapshot row action payload is malformed")
    if preserve_verified:
        if not isinstance(descriptor, FlowValueDict):
            raise SnapshotValidationError("retained FLOW action validation requires immutable descriptors")
        return descriptor
    normalized = dict(descriptor)
    normalized["entity_type"] = entity_type
    normalized["entity_id"] = entity_id
    normalized["expected_revision"] = expected_revision
    normalized["operations"] = list(operations)
    normalized["payload"] = dict(payload)
    return normalized


def _required_revision(value: Any, message: str) -> str:
    if value is None or isinstance(value, bool):
        raise SnapshotValidationError(message)
    revision = str(value).strip()
    if not revision:
        raise SnapshotValidationError(message)
    return revision


def _validate_presentation_scope(
    metadata: dict[str, Any],
    *,
    expected_project_id: str,
) -> None:
    if not expected_project_id or expected_project_id == "__org__":
        return
    if "project_id" in metadata and str(metadata.get("project_id") or "") != (expected_project_id):
        raise SnapshotValidationError("cloud snapshot presentation project mismatch")
    if "project_ids" in metadata:
        project_ids = metadata["project_ids"]
        if not isinstance(project_ids, list) or {
            str(project_id or "") for project_id in project_ids
        } != {expected_project_id}:
            raise SnapshotValidationError("cloud snapshot presentation projects mismatch")


def _scope_signature(
    scope: Any,
) -> tuple[str, str, str, str, tuple[str, ...]]:
    if scope is None:
        return ("", "", "", "", ())
    project_ids = tuple(
        sorted(
            {
                str(value or "").strip()
                for value in (getattr(scope, "project_ids", ()) or ())
                if str(value or "").strip()
            }
        )
    )
    return (
        str(getattr(scope, "account_id", "") or ""),
        str(getattr(scope, "org_id", "") or ""),
        str(getattr(scope, "project_id", "") or ""),
        str(getattr(scope, "view_key", "") or ""),
        project_ids,
    )


__all__ = [
    "CLOUD_UI_SNAPSHOT_SCHEMA",
    "COMPOSITE_VIEW_KEYS",
    "COMPOSITE_WIDGET_FIELDS",
    "CLOUD_VIEW_KEYS",
    "CloudAuthorityState",
    "SnapshotValidationError",
    "ValidatedViewSnapshot",
    "canonical_content_hash",
    "validate_view_snapshot",
]
