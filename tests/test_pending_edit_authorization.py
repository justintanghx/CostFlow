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
