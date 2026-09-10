from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QTimer

from costflow.app.controllers.authority_access import AuthorityAccessMixin


class Window(AuthorityAccessMixin):
    def __init__(self):
        self.user = "alice"
        self.session_id = "session-1"
        self._v2_cloud_snapshot = object()
        self._v2_permission_snapshot_state = "loading"
        self.messages = []

    def _current_user_id(self):
        return self.user

    def _v2_scoped_cloud_session_id(self):
        return self.session_id

    def _v2_permission_decision(self, action, *, scope=None):
        return SimpleNamespace(allowed=self._v2_permission_snapshot_state == "ready")

    def _v2_publish_permission_status(self, text, *, error):
        self.messages.append((text, error))


@pytest.mark.parametrize("change", [None, "user", "session", "snapshot", "view", "selection"])
def test_edit_resumes_once_only_for_original_intent(monkeypatch, change):
    monkeypatch.setattr(QTimer, "singleShot", lambda delay, callback: callback())
    window = Window()
    cells = []
    window._v2_dyn_grid = SimpleNamespace(selectionModel=lambda: SimpleNamespace(selectedIndexes=lambda: cells))
    calls = []
    for _ in range(2):
        assert not window._v2_guard_edit("Edit", scope={"project_id": "p1"}, on_allowed=lambda: calls.append("write"))
    if change == "user":
        window.user = "bob"
    elif change == "session":
        window.session_id = "session-2"
    elif change == "snapshot":
        window._v2_cloud_snapshot = object()
    elif change == "view":
        window._v2_view_mode = "another"
    elif change == "selection":
        cells.append(SimpleNamespace(row=lambda: 1, column=lambda: 2))
    window._v2_permission_snapshot_state = "ready"
    window._v2_resume_pending_edit_authorization()
    window._v2_resume_pending_edit_authorization()
    assert calls == (["write"] if change is None else [])
    if change is not None:
        assert window.messages[-1][1] is True


def test_selection_away_and_back_cancels_waiting_edit(monkeypatch, qapp):
    from PyQt6.QtCore import QItemSelectionModel
    from PyQt6.QtGui import QStandardItemModel

    monkeypatch.setattr(QTimer, "singleShot", lambda delay, callback: callback())
    model = QStandardItemModel(2, 1)
    selection = QItemSelectionModel(model)
    window = Window()
    window._v2_dyn_grid = SimpleNamespace(selectionModel=lambda: selection)
    calls = []
    assert not window._v2_guard_edit("Edit", on_allowed=lambda: calls.append("write"))
    selection.select(model.index(1, 0), QItemSelectionModel.SelectionFlag.Select)
    selection.clearSelection()
    window._v2_permission_snapshot_state = "ready"
    window._v2_resume_pending_edit_authorization()
    assert calls == []


@pytest.mark.parametrize("allowed", [True, False])
def test_mapping_action_rechecks_original_permission_not_business_edit(monkeypatch, allowed):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.services.permission_contract import ACTION_EDIT_BUSINESS, ACTION_EDIT_MAPPING

    monkeypatch.setattr(QTimer, "singleShot", lambda delay, callback: callback())
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: None)
    window = Window()
    actions, calls = [], []

    def decide(action, *, scope=None):
        actions.append((action, scope))
        return SimpleNamespace(allowed=window._v2_permission_snapshot_state == "ready"
                               and (action == ACTION_EDIT_BUSINESS or allowed))

    window._v2_permission_decision = decide
    assert not window._v2_guard_edit("Mapping", action=ACTION_EDIT_MAPPING, scope={"project_id": "p1"},
                                     on_allowed=lambda: calls.append("write"))
    window._v2_permission_snapshot_state = "ready"
    window._v2_resume_pending_edit_authorization()
    window._v2_resume_pending_edit_authorization()
    assert actions == [(ACTION_EDIT_MAPPING, {"project_id": "p1"})] * 2
    assert calls == (["write"] if allowed else [])


def test_permission_loaded_repaint_preserves_valid_user_intent(monkeypatch, qapp):
    from costflow.views.grid import Grid
    from costflow.views.grid_columns import GridRow, ViewMode

    monkeypatch.setattr(QTimer, "singleShot", lambda delay, callback: callback())
    window = Window()
    grid = Grid()
    window._v2_dyn_grid = grid
    rows = [GridRow(row_id="a", record_id=1, level=0, cells={"request_no": "A"})]
    grid.set_view_mode(ViewMode.FLOW)
    grid.apply_authoritative_rows(rows=rows, mode=ViewMode.FLOW, flat_layout=True)
    grid.setCurrentIndex(grid.grid_model().index(0, 0))
    window._v2_repaint_current_authoritative_view = lambda: (
        grid.apply_authoritative_rows(rows=rows, mode=ViewMode.FLOW, flat_layout=True) or True)
    window._v2_permission_snapshot_guard = SimpleNamespace(is_current=lambda generation: True)
    request = window._v2_permission_request_identity("alice", ())
    window._v2_permission_snapshot_request = request
    result = SimpleNamespace(source="api_live", user_id="alice", project_uids=(),
                             snapshot_versions={"": "permission-v1"})
    calls = []
    assert not window._v2_guard_edit("Edit", on_allowed=lambda: calls.append("write"))
    window._v2_on_permission_snapshot_loaded(1, result)
    assert calls == ["write"]
    grid.deleteLater()
