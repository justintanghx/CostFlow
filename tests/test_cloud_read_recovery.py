"""A temporary snapshot timeout must recover without another user click."""

import pytest

from costflow.views.grid_columns import ViewMode
from tests.test_cloud_view_authority import _envelope, _Runtime, _Scope, _wait_until


def test_cached_view_recovers_without_another_user_action(loaded_window, qapp):
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="last-known")})
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
                                     authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    calls = []

    def recover(_scope):
        calls.append(_scope)
        if len(calls) == 1:
            raise TimeoutError("same timeout as the reported cached manifest failure")
        return _envelope(scope, marker="fresh-after-reconnect")

    runtime.load_authoritative_snapshot = recover
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_showing_last_known)
    assert window._v2_cloud_publication_error
    assert not window._v2_dispatch_authoritative_mutation(object())
    assert _wait_until(qapp, lambda: len(calls) == 2 and not window._v2_cloud_showing_last_known)
    assert not window._v2_cloud_publication_error
    assert any(row.raw_cells.get("flow_detail") == "fresh-after-reconnect"
               for row in window._v2_dyn_grid.grid_model().rows())


@pytest.mark.parametrize("boundary", ["close", "scope", "session"])
def test_pending_recovery_cannot_restart_after_boundary(loaded_window, qapp, boundary):
    from tests.test_cached_readonly_editing import _stale_window

    window = loaded_window
    runtime, _snapshot = _stale_window(window, qapp)
    retry = window._v2_cloud_read_recovery_timer
    calls = []
    runtime.load_authoritative_snapshot = lambda scope: calls.append(scope)
    if boundary == "close":
        window._v2_close_confirmation_granted = True
    elif boundary == "scope":
        window._v2_cloud_project_id = "another-project"
        window._v2_cloud_selected_project_ids = ("another-project",)
    else:
        window._v2_cloud_fail_closed_reason = "session_changed"
    retry.stop()
    retry.timeout.emit()
    qapp.processEvents()
    assert calls == []
    assert window._v2_cloud_showing_last_known
