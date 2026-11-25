from __future__ import annotations

import time
from types import MappingProxyType, SimpleNamespace

import pytest

from costflow.app.controllers.authority_access import AuthorityAccessMixin
from costflow.app.controllers.project_mapping import ProjectMappingMixin
from costflow.app.main_window import MainWindow


class _PermissionHarness(AuthorityAccessMixin):
    def __init__(self) -> None:
        self._v2_cloud_transport_epoch = 7
        self._costflow_cloud = SimpleNamespace(session_id=lambda: "session-7")

    def _current_user_id(self) -> str:
        return "user-7"

    def _v2_business_api_mode(self) -> bool:
        return True


def _permission_snapshot(*, allowed: bool = True):
    decision = SimpleNamespace(allowed=allowed, reason="server decision")
    return SimpleNamespace(
        user_id="user-7",
        project_uids=("project-7",),
        decisions={("project-7", "edit_business"): decision},
        source="api_live",
        snapshot_versions=MappingProxyType(
            {
                "": "permission_self:global:1",
                "project-7": "permission_self:project-7:1",
            }
        ),
    )


def _bind_permission_snapshot(harness, snapshot, *, expires_at: float) -> None:
    request = harness._v2_permission_request_identity(
        "user-7",
        ("project-7",),
    )
    harness._v2_permission_snapshot = snapshot
    harness._v2_permission_snapshot_state = "ready"
    harness._v2_permission_snapshot_request = request
    harness._v2_permission_snapshot_binding = {
        "request_identity": request,
        "permission_revision": tuple(
            sorted((str(key), str(value)) for key, value in snapshot.snapshot_versions.items())
        ),
        "loaded_at": time.monotonic(),
        "expires_at": expires_at,
    }


def test_permission_snapshot_requires_session_epoch_and_freshness() -> None:
    harness = _PermissionHarness()
    snapshot = _permission_snapshot()
    _bind_permission_snapshot(
        harness,
        snapshot,
        expires_at=time.monotonic() + 30,
    )

    assert harness._v2_permission_snapshot_is_current(
        snapshot,
        user_id="user-7",
        project_uids=("project-7",),
    )

    harness._v2_cloud_transport_epoch += 1
    assert not harness._v2_permission_snapshot_is_current(
        snapshot,
        user_id="user-7",
        project_uids=("project-7",),
    )

    harness._v2_cloud_transport_epoch -= 1
    harness._v2_permission_snapshot_binding["expires_at"] = time.monotonic() - 1
    assert not harness._v2_permission_snapshot_is_current(
        snapshot,
        user_id="user-7",
        project_uids=("project-7",),
    )


def test_expired_permission_allow_fails_closed_and_forces_prefetch() -> None:
    harness = _PermissionHarness()
    snapshot = _permission_snapshot(allowed=True)
    _bind_permission_snapshot(
        harness,
        snapshot,
        expires_at=time.monotonic() - 1,
    )
    prefetches = []
    harness._v2_prefetch_business_permissions = lambda project_uids=(), **kwargs: (
        prefetches.append((tuple(project_uids), dict(kwargs))) or True
    )

    decision = harness._v2_permission_decision(
        "edit_business",
        scope={"project_id": "project-7"},
    )

    assert not decision.allowed
    assert prefetches == [
        (("project-7",), {"force": True}),
    ]


def test_permission_worker_preserves_auth_error_for_global_session_loss(
    monkeypatch,
) -> None:
    from costflow.services import business_api_read_models as read_models
    from costflow.services.business_api_client import BusinessApiAuthError
    from costflow.workers.business_api_read_worker import (
        FlowProjectionReadWorker,
        ReadGenerationGuard,
    )

    guard = ReadGenerationGuard()
    generation = guard.begin()
    expected = BusinessApiAuthError("expired permission session")
    failures = []

    class _Client:
        def is_available(self):
            return True

        def read_self_permissions(self, *, project_uid):
            assert project_uid in {"", "project-7"}
            raise expected

    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: _Client(),
    )

    def _load():
        return read_models.load_business_permission_snapshot_for_desktop(
            object(),
            None,
            user_id="user-7",
            project_uids=("project-7",),
        )

    worker = FlowProjectionReadWorker(
        generation=generation,
        guard=guard,
        load=_load,
    )
    worker.failed.connect(lambda _generation, error: failures.append(error))
    worker.run()

    assert failures == [expected]
    harness = _PermissionHarness()
    harness._v2_permission_snapshot_guard = guard
    lost = []
    harness._v2_on_cloud_session_lost = lost.append
    harness._v2_on_permission_snapshot_failed(generation, failures[0])
    assert lost == ["expired permission session"]


class _FakeMappingDialog:
    def __init__(self) -> None:
        self.enabled = True
        self.rejected = False

    def setEnabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)

    def reject(self) -> None:
        self.rejected = True


class _FakeWorker:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class _MappingHarness(ProjectMappingMixin):
    def __init__(self) -> None:
        self.statuses = []
        self.signal_sender = None

    def _v2_publish_project_mapping_status(self, text: str, *, error: bool) -> None:
        self.statuses.append((text, error))


def test_mapping_session_boundary_aborts_and_invalidates_open_dialog() -> None:
    harness = _MappingHarness()
    dialog = _FakeMappingDialog()
    read_worker = _FakeWorker()
    mutation_worker = _FakeWorker()
    failed = []
    aborted = []
    harness._v2_project_mapping_dialogs = [dialog]
    harness._v2_project_mapping_read_worker = read_worker
    harness._v2_project_mapping_mutation_worker = mutation_worker
    harness._v2_project_mapping_mutation_context = {
        "failed": failed.append,
        "aborted": aborted.append,
    }

    harness._v2_clear_project_mapping_workers(
        reason="session boundary",
        notify=True,
    )

    assert failed == []
    assert aborted == ["session boundary"]
    assert dialog.rejected
    assert not dialog.enabled
    assert read_worker.cancelled
    assert mutation_worker.cancelled
    assert harness.statuses == [("session boundary", True)]


def test_mapping_loader_auth_error_reaches_global_session_loss(monkeypatch) -> None:
    from costflow.services import business_api_read_models as read_models
    from costflow.services.business_api_client import BusinessApiAuthError
    from costflow.workers.business_api_read_worker import (
        ProjectMappingReadWorker,
        ReadGenerationGuard,
    )

    expected = BusinessApiAuthError("expired mapping session")

    class _Client:
        def is_available(self):
            return True

        def read_project_mappings(self, _tokens):
            raise expected

    monkeypatch.setattr(read_models, "business_api_read_models_enabled", lambda _db: True)
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: _Client(),
    )
    harness = _MappingHarness()
    lost = []
    harness._v2_on_cloud_session_lost = lost.append
    guard = ReadGenerationGuard()
    generation = guard.begin()
    harness._v2_project_mapping_read_guard = guard
    worker = ProjectMappingReadWorker(
        generation=generation,
        guard=guard,
        load=lambda: read_models.load_project_mapping_snapshot_for_desktop(
            object(),
            None,
            source_project_tokens=("Project One",),
        ),
    )
    worker.failed.connect(harness._v2_on_project_mapping_snapshot_failed)

    worker.run()

    assert lost == [expected]


class _DoubleClickHarness:
    def __init__(self) -> None:
        self.opened = []
        self._v2_dyn_grid = object()

    def _v2_cloud_authority_active(self) -> bool:
        return True

    def _v2_grid_row_values_for_context(self, _row_id: str, *, grid=None) -> dict:
        assert grid is self._v2_dyn_grid
        return {
            "record_key": "cloud-row-1",
            "flow_url": "https://example.invalid/verified",
        }

    def _v2_open_authoritative_record_link(self, payload) -> None:
        self.opened.append(dict(payload))

    def _record_by_id(self, _record_id: int):
        raise AssertionError("cloud double-click consulted local business records")


@pytest.mark.parametrize("column_key", ["attachment", "request_no"])
def test_cloud_double_click_opens_only_verified_row_payload(column_key: str) -> None:
    harness = _DoubleClickHarness()

    MainWindow._v2_on_row_double_clicked(
        harness,
        "cloud-row-1",
        column_key,
    )

    assert harness.opened == [
        {
            "record_key": "cloud-row-1",
            "flow_url": "https://example.invalid/verified",
            "url": "https://example.invalid/verified",
        }
    ]


@pytest.mark.parametrize("column_key", ["attachment", "request_no"])
def test_cloud_double_click_missing_verified_link_is_visible_and_never_reads_local(
    monkeypatch,
    column_key: str,
    request,
) -> None:
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    harness = _DoubleClickHarness()
    harness._v2_grid_row_values_for_context = lambda _row_id, *, grid=None: {"record_key": "cloud-row-missing"}
    messages = []
    monkeypatch.setattr(
        "costflow.app.main_window.QMessageBox.information",
        lambda _parent, title, message: messages.append((title, message)),
    )

    MainWindow._v2_on_row_double_clicked(
        harness,
        "cloud-row-missing",
        column_key,
    )

    assert harness.opened == []
    assert messages == [("打开链接", "当前记录没有可打开的链接。")]


class _Signal:
    def __init__(self) -> None:
        self.connections = []

    def connect(self, callback) -> None:
        self.connections.append(callback)


class _BlockingMappingWorker:
    instances = []

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.loaded = _Signal()
        self.completed = _Signal()
        self.failed = _Signal()
        self.finished = _Signal()
        self.started = False
        self.cancelled = False
        self.wait_calls = []
        self.instances.append(self)

    def start(self) -> None:
        self.started = True

    def cancel(self) -> None:
        self.cancelled = True

    def isRunning(self) -> bool:
        return self.started

    def wait(self, wait_ms: int) -> bool:
        self.wait_calls.append(int(wait_ms))
        return True


class _MappingLifecycleHarness(ProjectMappingMixin):
    def __init__(self) -> None:
        self._v2_cloud_workers = []
        self._v2_cloud_account_id = "account"
        self._v2_cloud_org_id = "org"
        self._v2_cloud_project_id = "project"
        self._v2_cloud_runtime = object()
        self._v2_cloud_transport_epoch = 7
        self.source_refresh_workers = {}
        self.waited_workers = []
        self.session_loss_reasons = []
        self.statuses = []

    def _v2_project_mapping_editor_context(self, _row_id: str):
        return "project", ("source token",)

    def _v2_cost_summary_mapping_allowed(self, _project_id: str) -> bool:
        return True

    def _current_user_id(self) -> str:
        return "user"

    def _v2_project_mapping_session_id(self) -> str:
        return "session"

    def _v2_load_project_mapping_snapshot(self, _source_project_tokens):
        raise AssertionError("blocking worker must not run inline")

    def _v2_publish_project_mapping_status(self, text: str, *, error: bool) -> None:
        self.statuses.append((text, error))

    def _v2_retain_cloud_worker(self, worker) -> None:
        MainWindow._v2_retain_cloud_worker(self, worker)

    def sender(self):
        return self.signal_sender

    def _v2_queue_finished_cloud_worker_release(self) -> None:
        MainWindow._v2_queue_finished_cloud_worker_release(self)

    def _v2_release_finished_cloud_worker(self, worker) -> None:
        MainWindow._v2_release_finished_cloud_worker(self, worker)

    def _v2_on_cloud_session_lost(self, reason: str) -> None:
        self.session_loss_reasons.append(str(reason))

    def _v2_stop_worker_for_update_apply(
        self,
        worker,
        _label: str,
        *,
        wait_ms: int = 1500,
    ) -> None:
        if worker is None:
            return
        worker.cancel()
        worker.wait(wait_ms)
        self.waited_workers.append(worker)

    def _v2_log_update_apply_shutdown(self, _message: str) -> None:
        return


def test_mapping_workers_remain_retained_when_read_is_replaced_then_window_closes(
    monkeypatch,
) -> None:
    _BlockingMappingWorker.instances = []
    monkeypatch.setattr(
        "costflow.workers.business_api_read_worker.ProjectMappingReadWorker",
        _BlockingMappingWorker,
    )
    monkeypatch.setattr(
        "costflow.workers.business_api_read_worker.ProjectMappingMutationWorker",
        _BlockingMappingWorker,
    )
    harness = _MappingLifecycleHarness()
    queued_releases = []
    monkeypatch.setattr(
        "PyQt6.QtCore.QTimer.singleShot",
        lambda delay, callback: queued_releases.append((delay, callback)),
    )

    assert harness._v2_start_project_mapping_mutation(
        lambda: None,
        pending_message="saving",
        completed=lambda _result: None,
        failed=lambda _error: None,
    )
    mutation_worker = harness._v2_project_mapping_mutation_worker
    harness._v2_open_mapping_editor("row-1")
    first_read_worker = harness._v2_project_mapping_read_worker
    first_read_worker.started = False
    harness._v2_open_mapping_editor("row-2")
    second_read_worker = harness._v2_project_mapping_read_worker

    assert first_read_worker.cancelled
    assert first_read_worker in harness._v2_cloud_workers
    harness.signal_sender = first_read_worker
    for callback in first_read_worker.finished.connections:
        callback()
    assert first_read_worker in harness._v2_cloud_workers
    assert queued_releases and queued_releases[0][0] == 0
    queued_releases.pop(0)[1]()
    assert first_read_worker not in harness._v2_cloud_workers
    harness._v2_clear_project_mapping_workers(
        reason="session boundary",
        notify=False,
    )
    assert all(
        worker.cancelled
        for worker in (
            mutation_worker,
            first_read_worker,
            second_read_worker,
        )
    )
    assert not first_read_worker.isRunning()
    assert mutation_worker.isRunning()
    assert second_read_worker.isRunning()

    MainWindow._v2_stop_running_qthreads_for_close(harness)

    assert set(harness.waited_workers) == {
        mutation_worker,
        second_read_worker,
    }
    assert all(worker.cancelled for worker in harness.waited_workers)
    assert all(worker.wait_calls == [3000] for worker in harness.waited_workers)
    assert harness.session_loss_reasons == ["Window closed"]


def test_close_poll_treats_deleted_qthread_wrapper_as_stopped() -> None:
    class DeletedWorker:
        def isRunning(self) -> bool:
            raise RuntimeError("wrapped C/C++ object of type DeletedWorker has been deleted")

    logs = []
    harness = SimpleNamespace(_v2_log_update_apply_shutdown=lambda message: logs.append(message))

    assert MainWindow._v2_stop_worker_for_update_apply(
        harness,
        DeletedWorker(),
        "close.deleted",
        wait_ms=0,
    )
    assert logs[-1] == "update_shutdown close.deleted_already_deleted"


@pytest.mark.parametrize("worker_kind", ["qthread", "edit_history"])
def test_close_poll_handles_deleted_real_qthread_method_lookup(qapp, worker_kind) -> None:
    from PyQt6 import sip
    from PyQt6.QtCore import QThread

    from costflow.workers.edit_history_worker import EditHistoryWorker

    worker = QThread() if worker_kind == "qthread" else EditHistoryWorker(lambda: None)
    sip.delete(worker)
    assert sip.isdeleted(worker)
    logs = []
    harness = SimpleNamespace(_v2_log_update_apply_shutdown=logs.append)

    for _ in range(2):
        assert MainWindow._v2_stop_worker_for_update_apply(
            harness, worker, "close.deleted", wait_ms=0
        )
    assert logs == ["update_shutdown close.deleted_already_deleted"] * 2


class _ScopedWorker:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.last_known = _Signal()
        self.loaded = _Signal()
        self.failed = _Signal()
        self.started = False
        self.cancelled = False
        self.wait_calls = []

    def start(self) -> None:
        self.started = True

    def cancel(self) -> None:
        self.cancelled = True

    def isRunning(self) -> bool:
        return self.started

    def wait(self, wait_ms: int) -> bool:
        self.wait_calls.append(int(wait_ms))
        return True


class _ScopedHarness(AuthorityAccessMixin):
    def __init__(self) -> None:
        self._v2_cloud_account_id = "account"
        self._v2_cloud_org_id = "org"
        self._v2_cloud_transport_epoch = 3
        self._v2_scoped_bundle_generation = 0
        self.runtime = object()
        self._v2_cloud_workers = []
        self.waited_workers = []
        self.session_loss_reasons = []
        self.source_refresh_workers = {}

    def _v2_cloud_authority_active(self) -> bool:
        return True

    def _v2_cloud_runtime_instance(self):
        return self.runtime

    def _current_user_id(self) -> str:
        return "user"

    def _v2_scoped_cloud_session_id(self) -> str:
        return "session"

    def _v2_retain_cloud_worker(self, worker) -> None:
        MainWindow._v2_retain_cloud_worker(self, worker)

    def _v2_on_cloud_session_lost(self, reason: str) -> None:
        self.session_loss_reasons.append(str(reason))

    def _v2_stop_worker_for_update_apply(
        self,
        worker,
        _label: str,
        *,
        wait_ms: int = 1500,
    ) -> None:
        if worker is None:
            return
        worker.cancel()
        worker.wait(wait_ms)
        self.waited_workers.append(worker)

    def _v2_log_update_apply_shutdown(self, _message: str) -> None:
        return


def test_scoped_bundle_replacement_and_current_worker_are_drained_on_close(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "costflow.workers.cloud_runtime_worker.CloudScopeBundleWorker",
        _ScopedWorker,
    )
    harness = _ScopedHarness()
    dialog = SimpleNamespace(
        _project_ids=("project",),
        scope=SimpleNamespace(
            scope_type="project_id",
            keys=lambda: ("project",),
        ),
        set_authority_loading=lambda _message: None,
    )

    assert harness._v2_request_scoped_workbench_bundle(dialog)
    first = harness._v2_scoped_bundle_workers[id(dialog)]
    assert harness._v2_request_scoped_workbench_bundle(dialog)
    second = harness._v2_scoped_bundle_workers[id(dialog)]

    assert first is not second
    assert first.cancelled
    assert first in harness._v2_cloud_workers
    assert second in harness._v2_cloud_workers

    MainWindow._v2_stop_running_qthreads_for_close(harness)

    assert set(harness.waited_workers) == {first, second}
    assert first.wait_calls == [3000]
    assert second.wait_calls == [3000]


def test_scoped_workbench_orchestration_lives_in_controller() -> None:
    for method_name in (
        "_v2_open_scoped_project_window",
        "_v2_scoped_summary_rows",
        "_v2_open_scoped_cost_summary_window",
    ):
        assert method_name in AuthorityAccessMixin.__dict__
        assert method_name not in MainWindow.__dict__
