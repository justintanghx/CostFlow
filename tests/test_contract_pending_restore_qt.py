"""Pending manual contracts cross real Qt editors, persistence and repaint.

Only offscreen widgets and a temporary database are used. The small surface
reuses the production edit dispatcher/save, matcher and presenter; app startup,
authentication, sync transport and background workers are deliberately absent.
"""

import json
import socket
from copy import deepcopy
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent, QModelIndex, QPoint, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtTest import QSignalSpy, QTest

from costflow import ui_colors
from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.app.controllers.editing import EditingMixin
from costflow.app.main_window import MainWindow
from costflow.db import ContractLedgerDAO, ContractRowOverrideDAO, SettingsDAO, open_db
from costflow.schema import Record
from costflow.services.i18n import current_language, set_language, t
from costflow.split_engine import SplitRow
from costflow.views.grid import FilterDropdownEditor, Grid
from costflow.views.grid_columns import ViewMode
from costflow.views.presenter import _populate

pytestmark = pytest.mark.gate_b

FIELD = "attributed_contract"
PENDING_REASON = "manual_contract_pending_restore:business_identity_incomplete"


@pytest.fixture(autouse=True)
def _forbid_network(monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("The isolated Qt regression must not connect to the network")

    monkeypatch.setattr(socket.socket, "connect", no_network)


class _Surface(EditingMixin):
    _v2_silent_undo = False
    _v2_undo_stack = None
    _v2_view_mode = ViewMode.FLOW
    _v2_compute_contract_match = MainWindow._v2_compute_contract_match

    def __init__(self, db):
        self._costflow_db = db
        self.record = Record(1, 1, {"amount": "125.25", "payee": "Vendor", "remark": "Keep note"},
                             {"amount": "125.25", "payee": "Vendor", "remark": "Keep note"})
        self._costflow_records = [self.record]
        self.leaf = SplitRow("leaf", 1, None, 0, 0, split_amount=125.25,
                             recognized_project_id="p1", recognized_project_name="p1",
                             recognized_project_state="user", recognized_cost_code="03-00-0000",
                             recognized_cost_code_state="user", warning_flags=["other_warning"])
        self._costflow_split_engine = SimpleNamespace(all_rows={"leaf": self.leaf})
        self._costflow_cost_codes = SimpleNamespace(by_code={"03-00-0000": None})
        self.enqueued = []
        self.audit = []
        self.guard_calls = []
        self.refresh_count = 0
        self._v2_dyn_grid = Grid(dropdown_provider=lambda *_: [
            label for label, _cid in self._v2_contract_options_for_project("p1")])
        self._v2_dyn_grid.cellEdited.connect(self._v2_on_cell_edited)

    def _v2_project_resolver(self):
        return None

    def _v2_row_id_to_record_id(self, row_id):
        assert row_id == "leaf"
        return 1

    def _v2_edit_scope_for_row(self, row_id, field):
        assert row_id == "leaf" and field == FIELD
        return "p1"

    def _v2_guard_edit(self, _label, *, scope, on_allowed):
        # Permission acquisition is outside this UI regression. The production
        # dispatcher must still call its scope gate before every write.
        self.guard_calls.append(scope)
        return scope == "p1"

    def _v2_edit_command_label(self, row_id, field):
        return f"{row_id}:{field}"

    def _v2_enqueue_sync(self, *args):
        self.enqueued.append(args)

    def _v2_log_field_edit(self, **kwargs):
        self.audit.append(kwargs)

    def _v2_refresh_grid(self):
        result = self._v2_compute_contract_match(self._costflow_split_engine)
        assert result is not None
        self.match = result
        row = _populate(self.record, self.leaf, result.contracts_by_row.get("leaf"), None)
        self._v2_dyn_grid.apply_state(rows=[row], mode=ViewMode.FLOW)
        self.refresh_count += 1


@pytest.fixture
def pending_surface(qapp, tmp_path, monkeypatch):
    assert qapp.platformName() == "offscreen"
    monkeypatch.setenv("COSTFLOW_PERF_LOG", "0")
    monkeypatch.setenv("COSTFLOW_CONTRACT_MATCH_CACHE", "0")
    monkeypatch.setenv("COSTFLOW_BUSINESS_API_READ_MODELS", "0")

    previous_language = current_language()
    set_language("en")
    db = open_db(str(tmp_path / "pending-ui.db"))
    SettingsDAO(db).set("cloud.business_api_read_models", "0")
    ledger = ContractLedgerDAO(db)
    for cid, name in [("old", "Unrelated reused ID"), ("new", "Current contract")]:
        ledger.upsert_contract("local", cid, contract_name=name, project_id="p1",
                               vendor_name="Vendor", contract_amount=500)
        ledger.upsert_line("local", cid, line_id=cid + "-line", project_id="p1",
                           scope_cost_code="03-00-0000", split_amount=500)
    ContractRowOverrideDAO(db).set("local", "leaf", ["old"])
    with db.transaction() as conn:
        conn.execute("UPDATE cloud_contract_row_overrides SET raw_json=? WHERE row_id='leaf'", (
            json.dumps({"preserved_note": "keep", "contract_rebuild": {
                "status": "pending_restore", "basis": "business_identity_incomplete",
                "old_contract_id": "old", "original_choice": {"contract_ids_json": '["old"]'}}}),))
    surface = _Surface(db)
    grid = surface._v2_dyn_grid
    surface._v2_refresh_grid()
    grid.resize(900, 300)
    for i, column in enumerate(grid.grid_model().columns()):
        grid.setColumnHidden(i, column.key not in {FIELD, "split_amount"})
    grid.show()  # Offscreen only; no desktop app/window is opened.
    qapp.processEvents()
    try:
        yield surface
    finally:
        grid.close()
        grid.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()
        db.close()
        set_language(previous_language)


def _contract_index(grid):
    model = grid.grid_model()
    col = next(i for i, column in enumerate(model.columns()) if column.key == FIELD)
    return model.index(0, col)


def _assert_warning_painted(grid, qapp):
    index = _contract_index(grid)
    assert index.data(Qt.ItemDataRole.DisplayRole) == "Pending restore: contract identity is incomplete"
    assert index.data(Qt.ItemDataRole.ToolTipRole) == t("grid.tooltip.contract.pending_restore")
    assert index.data(Qt.ItemDataRole.BackgroundRole).color() == QColor(ui_colors.WARN)
    grid.scrollTo(index)
    grid.clearSelection()
    grid.setCurrentIndex(QModelIndex())
    qapp.processEvents()
    grid.viewport().repaint()
    painted = grid.viewport().grab().toImage()
    rect = grid.visualRect(index).intersected(grid.viewport().rect())
    assert not painted.isNull() and not rect.isEmpty()
    # Confirm the actual offscreen paint contains the warning background, not
    # just that a helper returned the expected presentation dictionary.
    assert any(painted.pixelColor(x, y) == QColor(ui_colors.WARN)
               for x in range(rect.left() + 2, rect.right() - 2, 7)
               for y in range(rect.top() + 2, rect.bottom() - 2, 5))


@pytest.mark.parametrize("action", ["select", "clear_button", "delete_key"])
def test_pending_contract_real_qt_edit_persist_and_repaint(pending_surface, qapp, action):
    surface = pending_surface
    grid = surface._v2_dyn_grid
    db = surface._costflow_db
    _assert_warning_painted(grid, qapp)
    before = dict(db.fetchone("SELECT * FROM cloud_contract_row_overrides WHERE row_id='leaf'"))
    original = deepcopy((surface.record.raw, surface.record.effective))
    assert surface.match.contracts_by_row == {}
    assert json.loads(before["contract_ids_json"]) == ["old"]
    changes = QSignalSpy(grid.cellEdited)
    index = _contract_index(grid)
    assert index.flags() & Qt.ItemFlag.ItemIsEditable
    grid.setCurrentIndex(index)
    if action == "delete_key":
        QTest.keyClick(grid, Qt.Key.Key_Delete)
    else:
        grid.edit(index)
        qapp.processEvents()
        editor = next(editor for editor in grid.findChildren(FilterDropdownEditor) if editor.isVisible())
        if action == "clear_button":
            QTest.mouseClick(editor._clear_btn, Qt.MouseButton.LeftButton)
        else:
            selected = next(editor._list.item(i) for i in range(editor._list.count())
                            if "Current contract" in editor._list.item(i).text())
            editor._list.scrollToItem(selected)
            QTest.mouseClick(editor._list.viewport(), Qt.MouseButton.LeftButton,
                             pos=editor._list.visualItemRect(selected).center())
    qapp.processEvents()
    assert len(changes) == 1 and changes[0][:2] == ["leaf", FIELD]
    assert surface.guard_calls == ["p1"]
    assert surface.refresh_count == 2 and len(surface.audit) == 1 and len(surface.enqueued) == 1
    stored = dict(db.fetchone("SELECT * FROM cloud_contract_row_overrides WHERE row_id='leaf'"))
    assert json.loads(stored["contract_ids_json"]) == (["new"] if action == "select" else [])
    assert json.loads(stored["raw_json"]) == {"preserved_note": "keep"}
    assert stored["revision"] == before["revision"] + 1 and stored["is_deleted"] == 0
    assert (surface.record.raw, surface.record.effective) == original
    assert surface.leaf.split_amount == 125.25 and surface.leaf.recognized_project_id == "p1"
    assert surface.leaf.recognized_cost_code == "03-00-0000"
    assert surface.leaf.warning_flags == ["other_warning"]
    current = _contract_index(grid)
    assert current.data(Qt.ItemDataRole.DisplayRole) == ("Current contract" if action == "select" else "")
    assert current.data(Qt.ItemDataRole.ToolTipRole) != t("grid.tooltip.contract.pending_restore")
    assert current.data(Qt.ItemDataRole.BackgroundRole).color() != QColor(ui_colors.WARN)
    # Repeat refresh from persisted authority; no optimistic cell or editor
    # value may be the sole reason the diagnostic disappeared.
    expected_label = "Current contract" if action == "select" else ""
    surface._v2_refresh_grid()
    qapp.processEvents()
    grid.viewport().repaint()
    assert _contract_index(grid).data(Qt.ItemDataRole.DisplayRole) == expected_label
    assert json.loads(db.fetchone("SELECT contract_ids_json FROM cloud_contract_row_overrides WHERE row_id='leaf'")[0]) == (
        ["new"] if action == "select" else [])


@pytest.mark.parametrize("pending_ids", [["old"], [], ["old", "new"]])
def test_cloud_snapshot_pending_warning_is_painted_and_cleared_on_successor(qapp, monkeypatch, pending_ids):
    """Real cloud normalization/adapter/Qt repaint; HTTP/PG stay in their own lane."""
    from business_api.runtime_snapshots import normalize_runtime_snapshot
    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin

    assert qapp.platformName() == "offscreen"
    monkeypatch.setenv("COSTFLOW_PERF_LOG", "0")
    previous_language = current_language()
    set_language("en")
    grid = Grid()
    host = SimpleNamespace(_v2_hidden_keys=set(), _v2_is_admin_user=lambda: True)
    grid.resize(900, 300)
    try:
        for revision, ids, warnings, expected in [
            (1, pending_ids, [PENDING_REASON], "Pending restore: contract identity is incomplete"),
            (2, ["new"], [], "Current contract"),
            (3, [], [], ""),
        ]:
            values = {"row_id": "leaf", "record_id": 1, "level": 0,
                      "recognized_project_id": "p1", "recognized_project_state": "user",
                      "recognized_cost_code": "03-00-0000", "recognized_cost_code_state": "user",
                      "split_amount": 125.25, "include_in_dynamic": "no", "remark": "Keep note",
                      "contract_ids": ids, "warning_flags": warnings,
                      "attributed_contract_entries": [
                          {"id": "old", "name": "Unrelated reused ID", "resolved": True},
                          {"id": "new", "name": "Current contract", "resolved": True}]}
            payload = normalize_runtime_snapshot("flow", {"source_complete": True, "details": [values]})
            original = deepcopy(payload)
            snapshot = SimpleNamespace(rows=tuple(payload["rows"]), presentation=payload["presentation"],
                                       revision=str(revision), payload=payload)
            rows, flat, _metadata = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
                host, snapshot, ViewMode.FLOW)
            grid.apply_authoritative_rows(rows=rows, mode=ViewMode.FLOW, flat_layout=flat)
            for i, column in enumerate(grid.grid_model().columns()):
                grid.setColumnHidden(i, column.key not in {FIELD, "split_amount"})
            grid.show()
            qapp.processEvents()
            index = _contract_index(grid)
            displayed = index.data(Qt.ItemDataRole.DisplayRole)
            if revision == 1:
                _assert_warning_painted(grid, qapp)
            else:
                assert displayed.startswith(expected) if expected else displayed == ""
                assert index.data(Qt.ItemDataRole.BackgroundRole).color() != QColor(ui_colors.WARN)
                assert index.data(Qt.ItemDataRole.ToolTipRole) != t("grid.tooltip.contract.pending_restore")
                grid.viewport().repaint()
                assert not grid.viewport().grab().isNull()
            assert payload == original
            assert rows[0].raw_cells["split_amount"] == 125.25
            assert rows[0].raw_cells["remark"] == "Keep note"
            assert rows[0].raw_cells["contract_ids"] == ids
    finally:
        grid.close()
        grid.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()
        set_language(previous_language)


class _CloudSurface(CloudAuthorityMixin, EditingMixin):
    """Real dispatch up to the transport boundary, never an HTTP/PG substitute."""

    _v2_silent_undo = False
    _v2_undo_stack = None
    _v2_view_mode = ViewMode.FLOW

    def __init__(self):
        self._v2_cloud_runtime = object()
        self._v2_dyn_grid = Grid()
        self._v2_hidden_keys = set()
        self.requests = []
        self._v2_dyn_grid.cellEdited.connect(self._v2_on_cell_edited)

    def _v2_is_admin_user(self):
        return True

    def _v2_start_next_authoritative_mutation(self):
        # Replace only worker startup. Everything through command validation,
        # scope/revision construction and admission to its queue is production.
        self.requests.extend(self._v2_cloud_mutation_queue)
        self._v2_cloud_mutation_queue = []

    def show_snapshot(self, *, pending, selected, revision):
        from business_api.contract_candidates import contract_candidate_catalog
        from business_api.runtime_snapshots import normalize_runtime_snapshot
        from costflow.services.cloud_runtime import CloudScope

        catalog = contract_candidate_catalog({"source_complete": True, "projection_revision": "9",
            "contracts": [{"id": cid, "project_id": "p1", "contract_name": name, "contract_amount": 500}
                          for cid, name in [("old", "Unrelated reused ID"), ("new", "Current contract")]],
            "lines": [{"id": cid + "-line", "contract_id": cid, "project_id": "p1",
                       "scope_cost_code": "03-00-0000", "revision": 3} for cid in ("old", "new")]})
        values = {"row_id": "leaf", "record_id": 1, "level": 0, "revision": revision,
                  "recognized_project_id": "p1", "recognized_project_state": "user",
                  "recognized_cost_code": "03-00-0000", "recognized_cost_code_state": "user",
                  "split_amount": 125.25, "include_in_dynamic": "no", "remark": "Keep note",
                  "contract_ids": [selected] if selected else [],
                  "allocation_line_id": selected + "-line" if selected else "",
                  "allocation_assignment_revision": 7, "_contract_allocation_selection": True,
                  "warning_flags": [PENDING_REASON] if pending else [],
                  "attributed_contract_entries": [
                      {"id": "old", "name": "Unrelated reused ID", "resolved": True},
                      {"id": "new", "name": "Current contract", "resolved": True}]}
        payload = normalize_runtime_snapshot("flow", {"source_complete": True, "details": [values]},
                                             candidate_sources={"contract_ledger": catalog})
        self._v2_cloud_snapshot = SimpleNamespace(rows=tuple(payload["rows"]), presentation=payload["presentation"],
            revision=str(revision), payload=payload, scope=CloudScope("account", "local", "p1", "flow"))
        rows, flat, self._v2_cloud_row_metadata = self._v2_cloud_grid_rows_with_metadata(
            self._v2_cloud_snapshot, ViewMode.FLOW)
        self._v2_dyn_grid.apply_authoritative_rows(rows=rows, mode=ViewMode.FLOW, flat_layout=flat)
        for i, column in enumerate(self._v2_dyn_grid.grid_model().columns()):
            self._v2_dyn_grid.setColumnHidden(i, column.key not in {FIELD, "split_amount"})


@pytest.mark.parametrize("action", ["clear_button", "delete_key", "same_id", "new_id"])
def test_cloud_pending_real_qt_dispatch_and_successor_repaint(qapp, monkeypatch, tmp_path, action):
    """Pending same-value intent must reach the real mutation dispatch queue."""
    assert qapp.platformName() == "offscreen"
    monkeypatch.setenv("COSTFLOW_PERF_LOG", "0")
    previous_language = current_language()
    set_language("en")
    host = _CloudSurface()
    from costflow.services.edit_history_pending import PendingHistoryStore

    # Real dispatch now requires durable local acceptance before queueing.
    # Keep this fixture at the transport boundary, not before persistence.
    host._v2_cloud_org_id = "local"
    host._v2_cloud_account_id = "account"
    host._v2_undo_stack = SimpleNamespace(store=PendingHistoryStore(tmp_path))
    grid = host._v2_dyn_grid
    grid.resize(900, 300)
    old = "old" if action == "same_id" else ""
    selected = {"same_id": "old", "new_id": "new"}.get(action, "")
    try:
        host.show_snapshot(pending=True, selected=old, revision=11)
        grid.show()
        qapp.processEvents()
        _assert_warning_painted(grid, qapp)
        changes = QSignalSpy(grid.cellEdited)
        # The pending flag belongs only to contract confirmation, not other
        # manual fields. A repeated amount remains an ordinary no-op.
        model = grid.grid_model()
        amount_index = model.index(0, next(i for i, col in enumerate(model.columns()) if col.key == "split_amount"))
        assert model.setData(amount_index, amount_index.data(Qt.ItemDataRole.EditRole))
        commands = []
        assert host._v2_submit_authoritative_cell_edit(model.rows()[0].row_id, "split_amount", "125.25", "125.25", commands_out=commands)
        assert len(changes) == 0 and commands == [] and host.requests == []
        index = _contract_index(grid)
        grid.setCurrentIndex(index)
        if action == "delete_key":
            QTest.keyClick(grid, Qt.Key.Key_Delete)
        else:
            grid.edit(index)
            qapp.processEvents()
            editor = next(editor for editor in grid.findChildren(FilterDropdownEditor) if editor.isVisible())
            if action == "clear_button":
                QTest.mouseClick(editor._clear_btn, Qt.MouseButton.LeftButton)
            else:
                label = "Unrelated reused ID" if action == "same_id" else "Current contract"
                item = next(editor._list.item(i) for i in range(editor._list.count())
                            if label in editor._list.item(i).text())
                editor._list.scrollToItem(item)
                QTest.mouseClick(editor._list.viewport(), Qt.MouseButton.LeftButton,
                                 pos=editor._list.visualItemRect(item).center())
        qapp.processEvents()
        assert len(changes) == 1
        assert len(host.requests) == 1
        command = host.requests[0]["command"]
        drafts = host._v2_undo_stack.store.drafts(("local", "account"))
        assert len(drafts) == 1 and drafts[0]["status"] == "queued"
        assert drafts[0]["commands"][0]["idempotency_key"] == command.idempotency_key
        assert command.entity_type == "split_row" and command.entity_id == "leaf"
        assert command.field_key == FIELD and command.operation == "update"
        assert command.payload["new_value"] == (selected + "-line" if selected else "")
        assert command.payload["project_id"] == "p1"
        assert command.payload["expected_assignment_revision"] == 7
        assert command.payload["expected_allocation_revision"] == (3 if selected else 0)
        assert command.expected_revision == "11"
        assert command.idempotency_key == command.client_mutation_id
        # No server response has arrived. Retained authority still carries the
        # diagnostic; optimistic setData alone must not erase the saved state.
        row = grid.grid_model().rows()[0]
        assert row.raw_cells["warning_flags"] == [PENDING_REASON]
        assert row.raw_cells["split_amount"] == 125.25 and row.raw_cells["remark"] == "Keep note"

        # Feed an authoritative successor through production normalization and
        # Qt adaptation. This checks repaint, not a claim of actual PG writes.
        host.show_snapshot(pending=False, selected=selected, revision=12)
        qapp.processEvents()
        grid.viewport().repaint()
        expected = {"old": "Unrelated reused ID", "new": "Current contract"}.get(selected, "")
        index = _contract_index(grid)
        assert index.data(Qt.ItemDataRole.DisplayRole).startswith(expected) if expected else index.data() == ""
        assert index.data(Qt.ItemDataRole.ToolTipRole) != t("grid.tooltip.contract.pending_restore")
        assert index.data(Qt.ItemDataRole.BackgroundRole).color() != QColor(ui_colors.WARN)
        assert not grid.viewport().grab().isNull()
        # A normal same-value cell remains a no-op after restoration.
        from costflow.views.grid import GridChoice
        before = len(changes)
        token = selected + "-line" if selected else ""
        assert grid.grid_model().setData(index, GridChoice(index.data(), token))
        assert len(changes) == before and len(host.requests) == 1
        commands = []
        assert host._v2_submit_authoritative_cell_edit(
            row.row_id, FIELD, token, token, commands_out=commands)
        assert commands == []
    finally:
        grid.close()
        grid.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()
        set_language(previous_language)


@pytest.mark.parametrize("selected", ["", "old"])
@pytest.mark.parametrize("action", ["escape", "focus_out"])
def test_cloud_pending_open_editor_without_choice_keeps_warning(qapp, monkeypatch, selected, action):
    assert qapp.platformName() == "offscreen"
    monkeypatch.setenv("COSTFLOW_PERF_LOG", "0")
    previous_language = current_language()
    set_language("en")
    host = _CloudSurface()
    grid = host._v2_dyn_grid
    grid.resize(900, 300)
    try:
        host.show_snapshot(pending=True, selected=selected, revision=11)
        grid.show()
        qapp.processEvents()
        changes = QSignalSpy(grid.cellEdited)
        index = _contract_index(grid)
        grid.setCurrentIndex(index)
        grid.edit(index)
        qapp.processEvents()
        editor = next(editor for editor in grid.findChildren(FilterDropdownEditor) if editor.isVisible())
        if action == "escape":
            QTest.keyClick(editor._search, Qt.Key.Key_Escape)
        else:
            QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(850, 250))
            # Exercise the delegate's focus-loss commit even on offscreen
            # platforms that do not transfer native focus for mouse events.
            grid.itemDelegate().setModelData(editor, grid.grid_model(), index)
            QTest.keyClick(editor._search, Qt.Key.Key_Escape)
        qapp.processEvents()
        assert len(changes) == 0 and host.requests == []
        _assert_warning_painted(grid, qapp)
    finally:
        grid.close()
        grid.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()
        set_language(previous_language)
