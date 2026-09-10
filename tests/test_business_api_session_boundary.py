from __future__ import annotations

import json

import pytest

from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.db import SettingsDAO, open_db
from costflow.services import business_api_read_models as read_models
from costflow.services.business_api_client import (
    BusinessApiAuthError,
    BusinessApiClient,
    build_business_api_client_from_cloud,
)
from costflow.services.cloud import CloudSessionReadyError
from costflow.workers.business_api_read_worker import ReadGenerationGuard


@pytest.mark.parametrize("code,terminal", [("auth_backend_unavailable", False),
                                           ("session_revoked", True)])
def test_heartbeat_registration_failure_distinguishes_transient_from_revoked(monkeypatch, code, terminal):
    import threading
    from types import SimpleNamespace

    from PyQt6.QtCore import QTimer

    class ImmediateThread:
        def __init__(self, *, target, daemon):
            self.target = target

        def start(self):
            self.target()

    def heartbeat():
        raise CloudSessionReadyError("missing", code="session_unknown")

    def register(**kwargs):
        raise CloudSessionReadyError("registration failure", code=code)

    losses = []
    window = SimpleNamespace(
        _costflow_cloud=SimpleNamespace(session_heartbeat=heartbeat, ensure_active_session=register),
        _v2_flush_presence_warning=lambda: None,
        _v2_record_session_loss=lambda cloud, error: losses.append(error.code),
    )
    monkeypatch.setattr(threading, "Thread", ImmediateThread)
    monkeypatch.setattr(QTimer, "singleShot", lambda *args: None)
    CloudAuthorityMixin._v2_heartbeat_tick(window)
    assert losses == ([code] if terminal else [])
    if not terminal:
        assert window._v2_pending_presence_warning["reason_code"] == code


def test_business_api_reregistration_announces_boundary_before_retry() -> None:
    tokens = ["token-before"]
    events: list[object] = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        del method, url, body
        events.append(("request", headers["Authorization"]))
        if headers["Authorization"] == "Bearer token-before":
            return 401, json.dumps({"code": "session_unknown"})
        return 200, json.dumps({"payload": []})

    def register() -> dict[str, object]:
        events.append("register")
        tokens[0] = "token-after"
        return {
            "active": True,
            "user_id": "user-1",
            "session_id": "session-1",
        }

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: tokens[0],
        session_registrar=register,
        session_boundary_callback=lambda ready: events.append(
            ("boundary", ready["user_id"], ready["session_id"])
        ),
        transport=transport,
    )

    assert client.read_projects()["payload"] == []
    assert events == [
        ("request", "Bearer token-before"),
        "register",
        ("boundary", "user-1", "session-1"),
        ("request", "Bearer token-after"),
    ]


def test_business_api_terminal_auth_error_announces_session_loss_once() -> None:
    failures: list[BusinessApiAuthError] = []

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token",
        auth_failure_callback=failures.append,
        transport=lambda *_args: (
            401,
            json.dumps(
                {
                    "code": "token_expired",
                    "message": "expired",
                    "diagnostics_id": "diag-auth",
                }
            ),
        ),
    )

    with pytest.raises(BusinessApiAuthError) as caught:
        client.read_projects()

    assert failures == [caught.value]
    assert caught.value.code == "token_expired"
    assert caught.value.diagnostics_id == "diag-auth"


@pytest.mark.parametrize(
    "invoke",
    [
        lambda db, cloud: read_models.load_business_permission_snapshot_for_desktop(
            db,
            cloud,
            user_id="user-1",
            project_uids=("project-1",),
        ),
        lambda db, cloud: read_models.load_project_mapping_snapshot_for_desktop(
            db,
            cloud,
            source_project_tokens=("source-project",),
        ),
    ],
)
def test_read_model_auth_error_is_preserved_for_global_session_handling(
    tmp_path,
    monkeypatch,
    invoke,
) -> None:
    database = open_db(str(tmp_path / "authority.db"))
    SettingsDAO(database).set("cloud.business_api_read_models", "1")
    failure = BusinessApiAuthError(
        "expired",
        code="token_expired",
        diagnostics_id="diag-read",
    )

    class _Client:
        @staticmethod
        def is_available() -> bool:
            return True

        @staticmethod
        def read_self_permissions(*, project_uid: str):
            del project_uid
            raise failure

        @staticmethod
        def read_project_mappings(_tokens):
            raise failure

    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: _Client(),
    )

    with pytest.raises(BusinessApiAuthError) as caught:
        invoke(database, object())

    assert caught.value is failure


def test_cloud_authority_binds_business_api_session_callbacks() -> None:
    boundaries: list[dict[str, object]] = []
    losses: list[Exception] = []

    class _Cloud:
        token = "token-before"

        def _access_token(self):
            return self.token

        @staticmethod
        def session_id():
            return "session-1"

        def ensure_active_session(self, *, force):
            assert force is True
            self.token = "token-after"
            return {
                "active": True,
                "user_id": "user-1",
                "session_id": "session-1",
            }

    class _Window:
        _costflow_cloud = _Cloud()

        @staticmethod
        def _v2_queue_cloud_session_boundary(ready):
            boundaries.append(ready)

        @staticmethod
        def _v2_queue_business_api_session_lost(error):
            losses.append(error)

    window = _Window()
    CloudAuthorityMixin._v2_bind_business_api_session_callbacks(window)
    calls = 0

    def transport(*_args):
        nonlocal calls
        calls += 1
        if calls == 1:
            return 401, '{"code":"session_unknown"}'
        return 200, '{"payload":[]}'

    client = build_business_api_client_from_cloud(
        None,
        window._costflow_cloud,
        transport=transport,
    )
    assert client.read_projects()["payload"] == []

    assert len(boundaries) == 1
    assert boundaries[0]["user_id"] == "user-1"
    assert losses == []


def test_presence_heartbeat_reregistration_queues_global_boundary(monkeypatch) -> None:
    import threading

    class _ImmediateThread:
        def __init__(self, *, target, daemon):
            assert daemon is True
            self._target = target

        def start(self):
            self._target()

    class _Cloud:
        @staticmethod
        def session_heartbeat():
            raise CloudSessionReadyError("missing", code="session_unknown")

        @staticmethod
        def ensure_active_session(*, force):
            assert force is True
            return {
                "active": True,
                "user_id": "user-1",
                "session_id": "session-1",
                "others_online": 0,
            }

    class _Window:
        _costflow_cloud = _Cloud()
        _v2_presence_warned = False
        _v2_pending_session_loss = None
        boundaries: list[dict[str, object]] = []

        @staticmethod
        def _v2_flush_presence_warning():
            return None

        def _v2_queue_cloud_session_boundary(self, ready):
            self.boundaries.append(ready)

        def _v2_record_session_loss(self, cloud, exc):
            raise AssertionError(f"unexpected session loss: {cloud} {exc}")

    monkeypatch.setattr(threading, "Thread", _ImmediateThread)
    window = _Window()

    CloudAuthorityMixin._v2_heartbeat_tick(window)

    assert len(window.boundaries) == 1
    assert window.boundaries[0]["session_id"] == "session-1"


def test_repeated_terminal_auth_callbacks_queue_one_global_session_loss() -> None:
    emitted: list[str] = []

    class _Signal:
        @staticmethod
        def emit():
            emitted.append("loss")

    class _Cloud:
        clear_calls = 0

        def clear_live_session(self, *, revoke_remote):
            assert revoke_remote is False
            self.clear_calls += 1

    class _Window:
        _v2_pending_session_loss = None
        _v2_session_loss_signal = _Signal()

    cloud = _Cloud()
    window = _Window()
    error = BusinessApiAuthError("expired", code="token_expired")

    CloudAuthorityMixin._v2_record_session_loss(window, cloud, error)
    CloudAuthorityMixin._v2_record_session_loss(window, cloud, error)

    assert cloud.clear_calls == 1
    assert emitted == ["loss"]


def test_global_session_loss_transition_is_idempotent() -> None:
    class _Window:
        _v2_cloud_transport_epoch = 7
        _v2_cloud_workers = []
        _v2_cloud_job_workers_by_scope = {}
        _v2_cloud_authority_state = None
        cleared = 0
        catalog_cancellations = 0

        @staticmethod
        def _v2_cancel_cloud_change_listener():
            return None

        def _v2_cancel_navigation_project_catalog(self):
            self.catalog_cancellations += 1

        def _v2_clear_cloud_publication_state(self, _mode):
            self.cleared += 1

    window = _Window()
    window._v2_cloud_transport_epoch = 7

    CloudAuthorityMixin._v2_on_cloud_session_lost(window, "expired")
    first_clear_count = window.cleared
    CloudAuthorityMixin._v2_on_cloud_session_lost(window, "expired again")

    assert window._v2_cloud_transport_epoch == 8
    assert window.catalog_cancellations == 1
    assert first_clear_count > 0
    assert window.cleared == first_clear_count


@pytest.mark.parametrize(
    ("mixin_path", "guard_name", "handler_name"),
    [
        (
            "costflow.app.controllers.workbook.WorkbookMixin",
            "_business_api_flow_projection_guard",
            "_on_business_api_flow_projection_failed",
        ),
        (
            "costflow.app.controllers.analysis.AnalysisMixin",
            "_business_api_analysis_projection_guard",
            "_on_business_api_analysis_projection_failed",
        ),
    ],
)
def test_projection_auth_failure_reaches_global_session_handler(
    mixin_path,
    guard_name,
    handler_name,
) -> None:
    module_name, class_name = mixin_path.rsplit(".", 1)
    module = __import__(module_name, fromlist=[class_name])
    mixin = getattr(module, class_name)
    guard = ReadGenerationGuard()
    generation = guard.begin()
    losses: list[BusinessApiAuthError] = []

    class _Window:
        def _v2_queue_business_api_session_lost(self, error):
            losses.append(error)

        @staticmethod
        def _set_business_api_flow_projection_unavailable(_error):
            raise AssertionError("terminal auth must not become ordinary unavailable")

        @staticmethod
        def _v2_analysis_projection_view_key():
            return "cost_code"

        @staticmethod
        def _set_business_api_analysis_projection_unavailable(_view_key, _error):
            raise AssertionError("terminal auth must not become ordinary unavailable")

        @staticmethod
        def _v2_refresh_grid():
            raise AssertionError("terminal auth must not repaint an unavailable projection")

    window = _Window()
    setattr(window, guard_name, guard)
    error = BusinessApiAuthError("expired projection", code="token_expired")

    getattr(mixin, handler_name)(window, generation, error)

    assert losses == [error]
