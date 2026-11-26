"""Cancelable Qt workers for authoritative cloud snapshots, mutations and jobs."""

from __future__ import annotations

import threading
from contextlib import ExitStack, nullcontext
from typing import Any

from PyQt6.QtCore import QThread, pyqtSignal

from costflow.services.cloud_view_authority import SnapshotValidationError


class CloudSnapshotWorker(QThread):
    loaded = pyqtSignal(int, object, object)
    last_known = pyqtSignal(int, object, object)
    failed = pyqtSignal(int, object, object)
    prepared = pyqtSignal(int, object, object, object)
    project_preparation = pyqtSignal(int, object, object, object)
    load_progress = pyqtSignal(int, object, object)

    def __init__(
        self,
        *,
        state,
        runtime,
        scope,
        generation: int,
        cursor: str = "",
        expected_revision: str = "",
        expected_logical_hash: str = "",
        query_first_page: bool = False,
        expected_event_sequence: int = 0,
        prepare_snapshot=None,
        cached_snapshot=None,
        preview_snapshot=None,
        skip_last_known_preview: bool = False,
        grouped_flow_preview: bool = False,
        expected_project_root: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._state = state
        self._runtime = runtime
        self._scope = scope
        self._generation = int(generation)
        self._cursor = str(cursor or "")
        self._expected_revision = str(expected_revision or "")
        self._expected_logical_hash = str(expected_logical_hash or "")
        self._query_first_page = bool(query_first_page)
        self._expected_event_sequence = int(expected_event_sequence)
        self._cancelled = threading.Event()
        self._prepare_snapshot = prepare_snapshot
        self._cached_snapshot = cached_snapshot
        self._cached_only = cached_snapshot is not None
        self._preview_snapshot = preview_snapshot
        self._skip_last_known_preview = bool(skip_last_known_preview)
        self._grouped_flow_preview = grouped_flow_preview
        self._expected_project_root = expected_project_root
        self._prepared_identity = None
        self._prepared_rows = None

    def _prepare(self, snapshot) -> None:
        if not callable(self._prepare_snapshot):
            return
        from costflow.services.cloud_view_authority import snapshot_presentation_identity

        identity = snapshot_presentation_identity(snapshot)
        if self._prepared_identity != identity:
            self._prepared_rows = self._prepare_snapshot(snapshot, cancelled=self._cancelled)
            self._prepared_identity = identity
        if not self._cancelled.is_set():
            self.prepared.emit(self._generation, self._scope, snapshot, self._prepared_rows)

    def cancel(self) -> None:
        self._cancelled.set()

    def _cached_view_session(self, snapshot):
        validator = getattr(self._runtime, "ensure_cached_view_authorized", None)
        if callable(validator):
            return validator(snapshot)
        from costflow.services.cloud_runtime import (
            SnapshotVerificationError,
            _validate_presentation_project_identity,
            _validate_requested_scope,
        )

        # In-memory runtimes enforce the same account and scope boundary.
        ready = self._runtime.ensure_session_ready()
        if not bool(getattr(ready, "active", False)):
            raise SnapshotValidationError("active cloud session is required")
        user_id = str(getattr(ready, "user_id", "") or "")
        grants = getattr(self._runtime, "_authorized_project_ids", None)
        _validate_requested_scope(snapshot.scope, ready_user_id=user_id, authorized_project_ids=grants)
        metadata = snapshot.presentation.get("metadata")
        if not isinstance(metadata, dict):
            raise SnapshotVerificationError("cloud UI snapshot authority metadata is malformed")
        _validate_presentation_project_identity(snapshot.scope, metadata, authorized_project_ids=grants)
        is_current = getattr(self._runtime, "is_view_snapshot_current", None)
        if callable(is_current) and not is_current(snapshot):
            raise SnapshotValidationError("cached view authority is no longer current")
        return (user_id, str(getattr(ready, "session_id", "") or ""))

    def _prepare_cached_view(self, snapshot):
        ready = self._cached_view_session(snapshot)
        self._prepare(snapshot)
        if self._cached_view_session(snapshot) != ready:
            raise SnapshotValidationError("cloud session changed during display preparation")

    def run(self) -> None:
        if getattr(self._runtime, "offline_read_identity", None):
            try:
                view = self._runtime.load_validated_view_snapshot(self._scope, last_known=True)
                if view is None:
                    raise SnapshotValidationError("local edition has no complete publication for this view")
                self._prepare(view)
                if not self._cancelled.is_set():
                    self.last_known.emit(self._generation, self._scope, view)
            except Exception as exc:
                if not self._cancelled.is_set():
                    self.failed.emit(self._generation, self._scope, exc)
            return
        if self._cached_snapshot is not None:
            # Navigation already checked the retained authority. Only prepare
            # display data here; the GUI checks authority again before install.
            try:
                if not self._cancelled.is_set():
                    self._prepare_cached_view(self._cached_snapshot)
                if not self._cancelled.is_set():
                    self.loaded.emit(self._generation, self._scope, self._cached_snapshot)
            except Exception as exc:  # noqa: BLE001 - terminate failed preparation visibly
                if not self._cancelled.is_set():
                    self.failed.emit(self._generation, self._scope, exc)
            return
        cycle = getattr(self._runtime, "snapshot_load_cycle", nullcontext)
        observe = getattr(self._runtime, "snapshot_transfer_progress", None)
        def progress(stage, received, total):
            if not self._cancelled.is_set():
                self.load_progress.emit(self._generation, self._scope,
                    {"stage": stage, "received": received, "total": total})
        with cycle(), (observe(progress) if callable(observe) else nullcontext()), ExitStack() as pending:
            self._load(pending)

    def _load(self, pending) -> None:
        preview_task = None
        confirmed = threading.Event()

        def prepare_preview(cached):
            try:
                self._prepare(cached)
                if not confirmed.is_set() and not self._cancelled.is_set():
                    self.last_known.emit(self._generation, self._scope, cached)
            except Exception as exc:  # The ordinary online result remains authoritative.
                _mark_perf("CLOUD-CACHE-REJECTED", error=type(exc).__name__)

        if self._cancelled.is_set():
            return
        if (not self._skip_last_known_preview and not self._cursor
                and not self._query_first_page and not self._expected_project_root):
            load_cached = getattr(self._runtime, "load_last_known_snapshot", None)
            if callable(load_cached) or self._preview_snapshot is not None:
                try:
                    from costflow.services.cloud_view_authority import validate_view_snapshot

                    verified_reader = getattr(self._runtime, "load_validated_view_snapshot", None)
                    preview = self._preview_snapshot
                    is_current = getattr(self._runtime, "is_view_snapshot_current", None)
                    if preview is not None and (not callable(is_current) or is_current(preview)):
                        cached = preview
                    elif self._grouped_flow_preview and callable(grouped_reader := getattr(
                            self._runtime, "load_grouped_flow_preview", None)):
                        cached = grouped_reader(self._scope)
                    elif callable(verified_reader):
                        cached = verified_reader(self._scope, last_known=True)
                    else:
                        envelope = load_cached(self._scope)
                        cached = None if envelope is None else validate_view_snapshot(envelope, expected_scope=self._scope)
                    if cached is not None and not self._cancelled.is_set():
                        if (self._grouped_flow_preview and cached is not preview and callable(self._prepare_snapshot)
                                and getattr(cached.rows, "_prepared_display_read", None) is not None):
                            # Prepare the already scope-checked cache while the original
                            # worker independently asks for its current manifest. A slow
                            # connection still gets a read-only preview immediately.
                            from concurrent.futures import ThreadPoolExecutor

                            pool = pending.enter_context(ThreadPoolExecutor(max_workers=1, thread_name_prefix="flow-grid"))
                            preview_task = pool.submit(prepare_preview, cached)
                        else:
                            if cached is preview:
                                self._prepare_cached_view(cached)
                            else:
                                self._prepare(cached)
                            if self._cancelled.is_set():
                                return
                            self.last_known.emit(self._generation, self._scope, cached)
                except Exception as exc:  # noqa: BLE001 - a rejected cache never prevents online validation
                    _mark_perf("CLOUD-CACHE-REJECTED", error=type(exc).__name__)
        if self._cancelled.is_set():
            return
        self.load_progress.emit(self._generation, self._scope, {"stage": "request", "received": 0, "total": 0})
        try:
            if self._query_first_page:
                snapshot = self._state.load_query(
                    self._runtime,
                    self._scope,
                    generation=self._generation,
                    cursor=self._cursor,
                    expected_revision=self._expected_revision,
                    expected_base_logical_hash=self._expected_logical_hash,
                    expected_event_sequence=self._expected_event_sequence,
                )
            elif self._cursor:
                snapshot = self._state.load_page(
                    self._runtime,
                    self._scope,
                    generation=self._generation,
                    cursor=self._cursor,
                    expected_revision=self._expected_revision,
                    expected_logical_hash=self._expected_logical_hash,
                )
            else:
                snapshot = self._state.load(
                    self._runtime,
                    self._scope,
                    generation=self._generation,
                    **({"expected_project_root": self._expected_project_root} if self._expected_project_root else {}),
                )
        except Exception as exc:  # noqa: BLE001 - surface every authority failure
            if preview_task is not None:
                from costflow.services.cloud_runtime import CloudRuntimeAuthError

                if isinstance(exc, CloudRuntimeAuthError) or getattr(exc, "status_code", None) in (401, 403):
                    confirmed.set()
                preview_task.result()
            if not self._cancelled.is_set():
                self.failed.emit(self._generation, self._scope, exc)
                _mark_perf("CLOUD-VIEW-FAILED", error=str(exc)[:160])
            return
        if preview_task is not None:
            confirmed.set()
            preview_task.result()
        if not self._cancelled.is_set():
            self.load_progress.emit(self._generation, self._scope,
                {"stage": "prepare", "received": 0, "total": 0})
            try:
                self._prepare(snapshot)
            except Exception as exc:  # noqa: BLE001 - a failed display must not become a blank success
                if not self._cancelled.is_set():
                    self.failed.emit(self._generation, self._scope, exc)
                return
            if self._cancelled.is_set():
                return
            # Verified publication is the business-critical path.  Offline
            # diagnostics may rotate/encrypt their spool, so the GUI signal
            # must not wait for that ancillary work.
            self.loaded.emit(self._generation, self._scope, snapshot)
            _mark_perf(
                "CLOUD-VIEW-READY",
                view=str(getattr(self._scope, "view_key", "") or ""),
                revision=str(getattr(snapshot, "revision", "") or ""),
                rows=len(getattr(snapshot, "rows", ()) or ()),
            )
            prepare_views = getattr(self._runtime, "prepare_project_views", None)
            source = getattr(snapshot, "source_manifest", None)
            if source is not None and callable(prepare_views) and not self._cancelled.is_set() and not self._expected_project_root:
                try:
                    prepare_views(self._scope, source, cancelled=self._cancelled.is_set,
                        progress=lambda done, total: self.project_preparation.emit(
                            self._generation, self._scope, source,
                            {"state": "ready" if done == total else "preparing", "done": done, "total": total}))
                except Exception as exc:  # noqa: BLE001 - keep the already installed valid view
                    if not self._cancelled.is_set():
                        self.project_preparation.emit(self._generation, self._scope, source,
                            {"state": "failed", "error_type": type(exc).__name__})
                        _mark_perf("CLOUD-PROJECT-PREPARE-FAILED", error=type(exc).__name__)


class CloudScopeBundleWorker(QThread):
    """Load a complete set of verified scoped-workbench snapshots off the UI."""

    last_known = pyqtSignal(int, object, object)
    loaded = pyqtSignal(int, object, object)
    failed = pyqtSignal(int, object, object)

    def __init__(
        self,
        *,
        runtime,
        scopes,
        generation: int,
        request_identity,
        preview_directory=False,
        preview_workbench=False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._scopes = tuple(scopes)
        self._generation = int(generation)
        self._request_identity = request_identity
        self._preview_directory = preview_directory
        self._preview_workbench = preview_workbench
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        if self._cancelled.is_set():
            return
        try:
            if getattr(self._runtime, "offline_read_identity", None):
                snapshots = tuple(self._runtime.load_validated_view_snapshot(scope, last_known=True)
                                  for scope in self._scopes)
                if not all(snapshots):
                    raise SnapshotValidationError("local edition lacks a requested scope")
                if not self._cancelled.is_set():
                    self.loaded.emit(self._generation, self._request_identity, {
                        "session_identity": (self._runtime.offline_read_identity[0], ""),
                        "snapshots": snapshots, "read_only": True,
                    })
                return
            ready_before = self._runtime.ensure_session_ready()
            if not bool(getattr(ready_before, "active", False)):
                raise RuntimeError("active cloud session is required")
            if self._preview_workbench:
                try:
                    snapshots = tuple(self._runtime.load_validated_view_snapshot(scope, last_known=True)
                                      for scope in self._scopes)
                    if all(snapshots) and self._runtime.ensure_session_ready() == ready_before and not self._cancelled.is_set():
                        self.last_known.emit(self._generation, self._request_identity, {
                            "session_identity": (ready_before.user_id, ready_before.session_id),
                            "snapshots": snapshots, "read_only": True,
                        })
                except Exception as exc:
                    _mark_perf("CLOUD-CACHE-REJECTED", error=type(exc).__name__)
            if self._preview_directory and len(self._scopes) == 1:
                scope = self._scopes[0]
                read_local = getattr(self._runtime, "load_last_known_snapshot", None)
                if scope.view_key == "project_info" and callable(read_local):
                    try:
                        from costflow.services.cloud_view_authority import validate_view_snapshot

                        envelope = read_local(scope)
                        cached = (validate_view_snapshot(envelope, expected_scope=scope)
                                  if envelope is not None else None)
                        if (cached is not None and cached.state in {"ready", "verified_empty"}
                                and self._runtime.ensure_session_ready() == ready_before
                                and not self._cancelled.is_set()):
                            self.last_known.emit(self._generation, self._request_identity, {"snapshots": (cached,)})
                    except Exception as exc:
                        _mark_perf("CLOUD-CACHE-REJECTED", error=type(exc).__name__)
            snapshots = []
            for scope in self._scopes:
                if self._cancelled.is_set():
                    return
                envelope = self._runtime.load_authoritative_snapshot(scope)
                from costflow.services.cloud_view_authority import (
                    validate_view_snapshot,
                )

                snapshots.append(
                    validate_view_snapshot(envelope, expected_scope=scope)
                )
            ready_after = self._runtime.ensure_session_ready()
            before_identity = (
                str(getattr(ready_before, "user_id", "") or ""),
                str(getattr(ready_before, "session_id", "") or ""),
            )
            after_identity = (
                str(getattr(ready_after, "user_id", "") or ""),
                str(getattr(ready_after, "session_id", "") or ""),
            )
            if (
                not bool(getattr(ready_after, "active", False))
                or before_identity != after_identity
            ):
                raise RuntimeError(
                    "cloud session changed while scoped authority was loading"
                )
            result = {
                "session_identity": after_identity,
                "snapshots": tuple(snapshots),
            }
        except Exception as exc:  # noqa: BLE001 - fail closed on any partial bundle
            if not self._cancelled.is_set():
                self.failed.emit(
                    self._generation,
                    self._request_identity,
                    exc,
                )
            return
        if not self._cancelled.is_set():
            self.loaded.emit(
                self._generation,
                self._request_identity,
                result,
            )


class CloudFlowPrefetchWorker(QThread):
    """Fill and verify a FLOW cursor chain without repainting every page."""

    progress = pyqtSignal(int, object, int, int)
    loaded = pyqtSignal(int, object, object)
    failed = pyqtSignal(int, object, object)

    def __init__(
        self,
        *,
        state,
        runtime,
        scope,
        generation: int,
        base_snapshot,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._state = state
        self._runtime = runtime
        self._scope = scope
        self._generation = int(generation)
        self._base = base_snapshot
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def _current(self) -> bool:
        # A revision-bound server query advances the foreground authority
        # generation but must not abort this independent base-cache fill.  The
        # controller owns scope/session/base-identity admission for callbacks;
        # this worker only owns explicit cancellation while reading one exact
        # revision/hash cursor chain.
        return not self._cancelled.is_set()

    @staticmethod
    def _require_same_base(base, page, cursor: str) -> None:
        if (
            page.state != "ready"
            or page.missing_requirements
            or page.page_cursor != str(cursor or "")
            or page.revision != base.revision
            or page.projection_revision != base.projection_revision
            or page.event_sequence != base.event_sequence
            or page.preferences_revision != base.preferences_revision
            or page.presentation_contract_version
            != base.presentation_contract_version
            or page.total_count != base.total_count
            or page.base_total_count != base.base_total_count
            or page.logical_hash != base.logical_hash
            or page.base_logical_hash != base.base_logical_hash
            or page.query_hash
            or page.full_content_hash != base.full_content_hash
            or page.result_content_hash != base.result_content_hash
        ):
            raise SnapshotValidationError(
                "FLOW prefetch page changed logical revision"
            )

    @staticmethod
    def _require_complete_base(base, complete) -> None:
        if (
            complete.state not in {"ready", "verified_empty"}
            or complete.missing_requirements
            or complete.revision != base.revision
            or complete.projection_revision != base.projection_revision
            or complete.event_sequence != base.event_sequence
            or complete.preferences_revision != base.preferences_revision
            or complete.presentation_contract_version
            != base.presentation_contract_version
            or complete.total_count != base.total_count
            or complete.base_total_count != base.base_total_count
            or complete.logical_hash != base.logical_hash
            or complete.base_logical_hash != base.base_logical_hash
            or complete.query_hash
            or complete.full_content_hash != base.full_content_hash
            or complete.result_content_hash != base.result_content_hash
            or complete.page_cursor
            or complete.next_cursor
            or complete.has_more
            or len(complete.rows) != base.total_count
        ):
            raise SnapshotValidationError(
                "completed FLOW cache changed logical revision"
            )

    def run(self) -> None:
        if not self._current():
            return
        try:
            from costflow.services.cloud_view_authority import validate_view_snapshot

            base = self._base
            if base.query_hash or not base.next_cursor:
                return
            total = int(base.total_count)
            loaded_count = len(base.rows)
            seen_row_keys = {
                str(row.get("row_key") or "") for row in base.rows
            }
            if (
                not seen_row_keys
                or "" in seen_row_keys
                or len(seen_row_keys) != loaded_count
                or loaded_count >= total
            ):
                raise SnapshotValidationError(
                    "FLOW prefetch base page identity is invalid"
                )
            self.progress.emit(self._generation, self._scope, loaded_count, total)
            cursor = str(base.next_cursor or "")
            seen_cursors = {str(base.page_cursor or "")}
            while cursor:
                if not self._current():
                    return
                if cursor in seen_cursors:
                    raise SnapshotValidationError(
                        "FLOW prefetch cursor did not advance"
                    )
                seen_cursors.add(cursor)
                envelope = self._runtime.load_authoritative_page(
                    self._scope,
                    cursor=cursor,
                    expected_revision=base.revision,
                    expected_logical_hash=base.logical_hash,
                    expected_event_sequence=base.event_sequence,
                )
                page = validate_view_snapshot(envelope, expected_scope=self._scope)
                self._require_same_base(base, page, cursor)
                page_keys = [str(row.get("row_key") or "") for row in page.rows]
                if not page_keys:
                    raise SnapshotValidationError(
                        "FLOW prefetch continuation page is empty"
                    )
                if (
                    any(not key for key in page_keys)
                    or len(set(page_keys)) != len(page_keys)
                    or seen_row_keys.intersection(page_keys)
                ):
                    raise SnapshotValidationError(
                        "FLOW prefetch page identity is duplicated"
                    )
                seen_row_keys.update(page_keys)
                loaded_count += len(page.rows)
                if loaded_count > total or (not page.has_more and loaded_count != total):
                    raise SnapshotValidationError(
                        "FLOW prefetch row count does not close"
                    )
                self.progress.emit(
                    self._generation,
                    self._scope,
                    loaded_count,
                    total,
                )
                next_cursor = str(page.next_cursor or "")
                if bool(page.has_more) != bool(next_cursor):
                    raise SnapshotValidationError(
                        "FLOW prefetch continuation state is inconsistent"
                    )
                if page.has_more and loaded_count >= total:
                    raise SnapshotValidationError(
                        "FLOW prefetch continuation exceeds declared row count"
                    )
                cursor = next_cursor
            loader = getattr(self._runtime, "load_cached_complete_snapshot", None)
            if not callable(loader):
                raise RuntimeError("FLOW complete-cache loader is unavailable")
            complete_envelope = loader(self._scope)
            if complete_envelope is None:
                raise RuntimeError("FLOW cursor chain did not produce a complete cache")
            complete = validate_view_snapshot(
                complete_envelope,
                expected_scope=self._scope,
            )
            self._require_complete_base(base, complete)
        except Exception as exc:  # noqa: BLE001 - surface every authority failure
            if self._current():
                self.failed.emit(self._generation, self._scope, exc)
            return
        if self._current():
            self.loaded.emit(self._generation, self._scope, complete)


class CloudMutationWorker(QThread):
    completed = pyqtSignal(int, object)
    failed = pyqtSignal(int, object)

    def __init__(
        self,
        *,
        runtime,
        command,
        generation: int,
        pending_store=None,
        pending_identity=None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._command = command
        self._generation = int(generation)
        self._pending_store = pending_store
        self._pending_identity = pending_identity
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        if self._cancelled.is_set():
            return
        try:
            commands = (
                tuple(self._command)
                if isinstance(self._command, (list, tuple))
                else (self._command,)
            )
            ready = self._runtime.ensure_session_ready()
            if not bool(getattr(ready, "active", False)):
                raise RuntimeError("active cloud session is required")
            results = []
            for command in commands:
                if self._cancelled.is_set():
                    return
                _mark_perf(
                    "CLOUD-MUTATION-PENDING",
                    entity=str(getattr(command, "entity_type", "") or ""),
                    entity_id=str(getattr(command, "entity_id", "") or ""),
                    field=str(getattr(command, "field_key", "") or ""),
                )
            if commands and self._pending_store is not None:
                from costflow.services.pending_edit import pending_edit_request, submit_pending_edit

                results = list(submit_pending_edit(self._runtime, pending_edit_request(commands),
                                                    self._pending_store, self._pending_identity))
            elif len(commands) == 1:
                results = [self._runtime.submit_mutation(commands[0])]
            elif commands:
                submit_batch = getattr(self._runtime, "submit_mutations", None)
                if not callable(submit_batch):
                    raise RuntimeError("atomic cloud edits are unavailable; no edits were submitted")
                results = list(submit_batch(commands))
            else:
                raise ValueError("no cloud edits were selected")
            result = results[0] if len(results) == 1 else tuple(results)
        except Exception as exc:  # noqa: BLE001 - emit diagnosable cloud failure
            if not self._cancelled.is_set():
                self.failed.emit(self._generation, exc)
                _mark_perf("CLOUD-MUTATION-FAILED", error=str(exc)[:160])
            return
        if not self._cancelled.is_set():
            self.completed.emit(self._generation, result)
            _mark_perf(
                "CLOUD-MUTATION-CONFIRMED",
                revision=str(
                    getattr(results[-1], "revision", "") if results else ""
                ),
                count=len(results),
            )


class CloudChangeListenerWorker(QThread):
    """Bridge validated runtime scope events into Qt's queued signal boundary."""

    changed = pyqtSignal(int, object, object)
    failed = pyqtSignal(int, object, object)

    def __init__(
        self,
        *,
        runtime,
        scope,
        generation: int,
        last_event_id: int,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._scope = scope
        self._generation = int(generation)
        self._last_event_id = max(0, int(last_event_id or 0))
        self._cancelled = threading.Event()
        self.admission_event = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()
        self.admission_event.clear()

    def run(self) -> None:
        try:
            events = self._runtime.subscribe_scope_changes(
                self._scope,
                last_event_id=self._last_event_id,
                stop_event=self._cancelled,
                admission_event=self.admission_event,
            )
            for event in events:
                if self._cancelled.is_set():
                    return
                self.changed.emit(self._generation, self._scope, event)
        except Exception as exc:  # noqa: BLE001 - surface terminal listener failure
            if not self._cancelled.is_set():
                self.failed.emit(self._generation, self._scope, exc)
                _mark_perf("CLOUD-CHANGE-LISTENER-FAILED", error=str(exc)[:160])
        finally:
            self.admission_event.clear()


class CloudJobWorker(QThread):
    started = pyqtSignal(int, object)
    progress = pyqtSignal(int, object)
    completed = pyqtSignal(int, object)
    failed = pyqtSignal(int, object)

    TERMINAL = frozenset({"succeeded", "failed", "cancelled", "dead"})

    def __init__(
        self,
        *,
        runtime,
        command,
        generation: int,
        poll_interval_seconds: float = 0.1,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._command = command
        self._generation = int(generation)
        self._poll_interval = max(0.01, min(float(poll_interval_seconds), 0.5))
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        try:
            ready = self._runtime.ensure_session_ready()
            if not bool(getattr(ready, "active", False)):
                raise RuntimeError("active cloud session is required")
            status = self._runtime.start_job(self._command)
            self.started.emit(self._generation, status)
            while not self._cancelled.is_set():
                state = str(getattr(status, "status", "") or "").casefold()
                if state in self.TERMINAL:
                    if state == "succeeded":
                        self.completed.emit(self._generation, status)
                    else:
                        raise RuntimeError(
                            f"cloud job {getattr(status, 'job_id', '')} ended as {state}"
                        )
                    return
                if self._cancelled.wait(self._poll_interval):
                    return
                status = self._runtime.observe_job(getattr(status, "job_id", ""))
                self.progress.emit(self._generation, status)
        except Exception as exc:  # noqa: BLE001 - surface every terminal job failure
            if not self._cancelled.is_set():
                self.failed.emit(self._generation, exc)


def _mark_perf(event: str, **fields: Any) -> None:
    """Write diagnostics from a worker thread, never the Qt event loop."""
    try:
        from costflow.services import perf_log

        perf_log.mark(event, **fields)
    except Exception:
        pass


__all__ = [
    "CloudChangeListenerWorker",
    "CloudFlowPrefetchWorker",
    "CloudJobWorker",
    "CloudMutationWorker",
    "CloudScopeBundleWorker",
    "CloudSnapshotWorker",
]
