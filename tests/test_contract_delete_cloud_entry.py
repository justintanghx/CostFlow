"""Contract delete must send the selected header's identity and revision."""

from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QMessageBox, QWidget

from costflow.app.controllers.analysis import AnalysisMixin
from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.services.cloud_runtime import MutationCommand
from costflow.views.grid import Grid, GridRow
from costflow.views.grid_columns import ViewMode


class _Surface(AnalysisMixin, CloudAuthorityMixin, QWidget):
    def __init__(self):
        super().__init__()
        self._costflow_db = object()
        self._v2_cloud_runtime = object()
        self._v2_cloud_snapshot = SimpleNamespace()
        self._v2_cloud_mutation_factory = MutationCommand
        self._v2_view_mode = ViewMode.CONTRACT_LEDGER
        self._v2_dyn_grid = Grid()
        self._v2_dyn_grid.set_view_mode(ViewMode.CONTRACT_LEDGER)
        self.commands = []
        self.dispatch_allowed = True

    def _v2_dispatch_authoritative_mutation(self, commands):
        self.commands.extend(commands if isinstance(commands, tuple) else (commands,))
        return self.dispatch_allowed


@pytest.mark.parametrize("selected_row", [0, 1])
def test_contract_delete_uses_header_identity_and_occ_for_header_or_detail(
    qapp, monkeypatch, selected_row,
):
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Yes)
    notices = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: notices.append(args))
    surface = _Surface()
    try:
        surface._v2_dyn_grid.set_rows([
            GridRow(
                row_id="contract-a", record_id=-1, level=0, is_group=False,
                cells={"contract_name": "Synthetic contract"},
                raw_cells={"id": "contract-a", "row_key": "contract-a",
                           "row_kind": "contract", "project_id": "project-1"},
            ),
            GridRow(
                row_id="line-a", record_id=-1, level=1, is_group=False,
                cells={"contract_name": "Synthetic line"},
                raw_cells={"id": "line-a", "row_key": "line-a",
                           "row_kind": "line", "contract_id": "contract-a",
                           "project_id": "project-1"},
            ),
        ])
        surface._v2_cloud_row_metadata = {
            "contract-a": {"row_revision": "17"},
            "line-a": {"row_revision": "4"},
        }
        surface._v2_dyn_grid.selectRow(selected_row)

        surface._v2_ledger_delete_selected()

        assert notices == []
        assert len(surface.commands) == 1
        command = surface.commands[0]
        assert command.operation == "delete"
        assert command.entity_type == "contract_ledger"
        assert command.entity_id == "contract-a"
        assert command.expected_revision == "17"
        assert command.payload["id"] == "contract-a"
    finally:
        surface._v2_dyn_grid.close()
        surface.close()
        qapp.processEvents()


def test_contract_delete_pre_dispatch_rejection_is_visible(qapp, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Yes)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))
    surface = _Surface()
    try:
        surface.dispatch_allowed = False
        surface._v2_dyn_grid.set_rows([
            GridRow(
                row_id="contract-a", record_id=-1, level=0, is_group=False,
                cells={"contract_name": "Synthetic contract"},
                raw_cells={"id": "contract-a", "row_kind": "contract"},
            ),
        ])
        surface._v2_cloud_row_metadata = {"contract-a": {"row_revision": "17"}}
        surface._v2_dyn_grid.selectRow(0)

        surface._v2_ledger_delete_selected()

        assert len(surface.commands) == 1
        assert len(warnings) == 1
    finally:
        surface._v2_dyn_grid.close()
        surface.close()
        qapp.processEvents()


@pytest.mark.parametrize("row_metadata", [{}, {"contract-a": {"row_revision": ""}}])
def test_action_batch_does_not_report_success_without_source_revision(qapp, row_metadata):
    surface = _Surface()
    try:
        notices = []
        surface._v2_publish_cloud_empty_state = lambda *args: pytest.fail("must retain verified grid")
        surface._v2_set_data_state_banner = lambda *args, **kwargs: notices.append((args, kwargs))
        surface._v2_cloud_row_metadata = row_metadata
        accepted = surface._v2_submit_authoritative_action_batch([
            {"operation": "delete", "entity_type": "contract_ledger",
             "entity_id": "contract-a", "metadata_row_id": "contract-a",
             "payload": {"id": "contract-a"}},
        ])
        assert accepted is False
        assert notices
        assert surface.commands == []
    finally:
        surface._v2_dyn_grid.close()
        surface.close()
        qapp.processEvents()


@pytest.mark.parametrize("row_metadata", [{}, {"contract-a": {"row_revision": ""}}])
def test_single_action_keeps_verified_rows_when_version_is_missing(qapp, row_metadata):
    surface = _Surface()
    try:
        surface._v2_publish_cloud_empty_state = lambda *args: pytest.fail("must retain verified grid")
        surface._v2_cloud_row_metadata = row_metadata
        assert surface._v2_submit_authoritative_action(
            operation="delete", entity_type="contract_ledger", entity_id="contract-a",
            payload={"id": "contract-a"},
        ) is False
        assert surface.commands == []
        assert surface._v2_cloud_last_mutation_error == {
            "message_key": "status.cloud.selected_row_version_missing"
        }
    finally:
        surface._v2_dyn_grid.close()
        surface.close()
        qapp.processEvents()


def test_single_action_propagates_queue_rejection(qapp):
    surface = _Surface()
    try:
        surface.dispatch_allowed = False
        surface._v2_cloud_row_metadata = {"contract-a": {"row_revision": "17"}}
        assert surface._v2_submit_authoritative_action(
            operation="delete", entity_type="contract_ledger", entity_id="contract-a",
            payload={"id": "contract-a"},
        ) is False
        assert len(surface.commands) == 1
    finally:
        surface._v2_dyn_grid.close()
        surface.close()
        qapp.processEvents()
