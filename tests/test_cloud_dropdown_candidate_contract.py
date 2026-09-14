"""Cloud mutation dropdown candidates must survive the snapshot-to-Qt boundary.

The cloud-authoritative startup deliberately skips the legacy local master-data
caches.  A dropdown therefore cannot depend on those caches being populated:
its revision-bound mutation descriptor must carry (or resolve) the candidate
contract all the way to the editor.  Labels are presentation values; submitted
values remain the direct business name or bare Cost Code.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QStyleOptionViewItem

from business_api.app import _runtime_dropdown_candidate_source
from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.services.cloud_dropdown_candidates import source_key_for_field
from costflow.services.i18n import current_language, set_language, t
from costflow.views.grid import Grid, GridDelegate
from costflow.views.grid_columns import GridRow, ViewMode

_CASES = (
    (
        ViewMode.FLOW,
        "recognized_project_name",
        "project_info",
        "Alpha Project",
        "Alpha Project",
    ),
    (
        ViewMode.FLOW,
        "recognized_vendor_name",
        "vendor_master",
        "Cailong Li",
        "Cailong Li",
    ),
    (
        ViewMode.FLOW,
        "recognized_cost_code",
        "cost_code_dict",
        "06-11-0010 Framing Labor",
        "06-11-0010",
    ),
    (
        ViewMode.CONTRACT_LEDGER,
        "led_projects",
        "project_info",
        "Alpha Project",
        "Alpha Project",
    ),
    (
        ViewMode.CONTRACT_LEDGER,
        "led_vendor_name",
        "vendor_master",
        "Cailong Li",
        "Cailong Li",
    ),
    (
        ViewMode.CONTRACT_LEDGER,
        "led_recognized_vendor",
        "vendor_master",
        "Cailong Li",
        "Cailong Li",
    ),
    (
        ViewMode.CONTRACT_LEDGER,
        "led_split_project",
        "project_info",
        "Alpha Project",
        "Alpha Project",
    ),
    (
        ViewMode.CONTRACT_LEDGER,
        "led_scope_code",
        "cost_code_dict",
        "06-11-0010 Framing Labor",
        "06-11-0010",
    ),
    (
        ViewMode.OFF_PROCESS_COST,
        "op_project",
        "project_info",
        "Alpha Project",
        "Alpha Project",
    ),
    (
        ViewMode.OFF_PROCESS_COST,
        "op_cost_code",
        "cost_code_dict",
        "06-11-0010 Framing Labor",
        "06-11-0010",
    ),
    (
        ViewMode.OFF_PROCESS_COST,
        "op_payee",
        "vendor_master",
        "Cailong Li",
        "Cailong Li",
    ),
)


class _CandidateProvider:
    def __init__(
        self,
        *,
        source_key: str,
        label: str,
        semantic_value: str,
        state: str,
    ) -> None:
        self.source_key = source_key
        self.label = label
        self.semantic_value = semantic_value
        self.state = state

    def _rows_or_raise(self, row: dict) -> list[dict]:
        if self.state == "unavailable":
            raise RuntimeError("diagnostic candidate source failure")
        return [] if self.state == "ready_empty" else [row]

    def project_info(self) -> dict:
        rows = self._rows_or_raise(
            {"values": {"project_name": self.semantic_value, "is_sub_row": False}}
        )
        return {
            "rows": rows,
            "source_complete": True,
            "empty_authority_verified": not rows,
        }

    def vendor_master(self) -> list[dict]:
        return self._rows_or_raise({"vendor_name": self.semantic_value})

    def cost_code_dict(self, *, limit: int, cursor: str = "") -> dict:
        del limit, cursor
        description = self.label.removeprefix(self.semantic_value).strip()
        rows = self._rows_or_raise(
            {"code": self.semantic_value, "description": description}
        )
        return {
            "rows": rows,
            "has_more": False,
            "next_cursor": "",
            "projection_revision": 11,
            "source_complete": True,
            "empty_authority_verified": not rows,
        }


def _cloud_row(
    *,
    field_key: str,
    source_key: str,
    label: str,
    semantic_value: str,
    options_state: str = "ready",
):
    assert source_key_for_field(field_key) == source_key
    candidate_source = asyncio.run(
        _runtime_dropdown_candidate_source(
            _CandidateProvider(
                source_key=source_key,
                label=label,
                semantic_value=semantic_value,
                state=options_state,
            ),
            source_key,
        )
    )
    descriptor = {
        "operation": "upsert",
        "entity_type": "diagnostic_entity",
        "entity_id": "diagnostic-row",
        "field_key": field_key,
        "revision_scope": "row",
        "expected_revision": 7,
        "payload": {"field_key": field_key},
        "options_source": source_key,
    }
    return {
        "candidate_sources": {source_key: candidate_source},
        "row": {
        "row_key": "diagnostic-row",
        "entity_type": "diagnostic_entity",
        "entity_id": "diagnostic-row",
        "row_revision": 7,
        "values": {field_key: ""},
        "field_revisions": {field_key: 7},
        "editable_fields": [field_key],
        "field_mutations": {field_key: descriptor},
        "level": 1 if field_key == "led_scope_code" else 0,
        "parent_row_key": "contract-1" if field_key == "led_scope_code" else "",
        },
    }


def _editor_for_cloud_row(qapp, *, mode: ViewMode, contract: dict):
    raw_row = contract["row"]
    snapshot = SimpleNamespace(
        rows=(raw_row,),
        presentation={},
        revision="snapshot-r7",
        payload={"candidate_sources": contract["candidate_sources"]},
    )
    host = SimpleNamespace(_v2_hidden_keys=set(), _v2_is_admin_user=lambda: True)
    rows, _flat, metadata = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
        host,
        snapshot,
        mode,
    )
    field_key = raw_row["editable_fields"][0]
    assert metadata["diagnostic-row"]["field_mutations"][field_key][
        "options_source"
    ] == (
        raw_row["field_mutations"][field_key]["options_source"]
    )

    # This is the shipping cloud-startup condition: ensure_costflow() skips the
    # legacy local indexes, so the legacy provider has no candidates to offer.
    grid = Grid(dropdown_provider=lambda _dropdown_key, _row: [])
    grid.apply_state(rows=rows, mode=mode)
    model = grid.grid_model()
    column = next(
        index for index, item in enumerate(model.columns()) if item.key == field_key
    )
    index = model.index(0, column)
    delegate = grid.itemDelegate()
    assert isinstance(delegate, GridDelegate)
    editor = delegate.createEditor(grid, QStyleOptionViewItem(), index)
    qapp.processEvents()
    return grid, model, index, delegate, editor


@pytest.mark.parametrize(
    ("state", "expected_message_key"),
    (
        ("ready_empty", "grid.dropdown.candidates.project.empty"),
        ("unavailable", "grid.dropdown.candidates.project.unavailable"),
    ),
)
def test_cloud_candidate_failure_wire_uses_stable_message_key(
    state: str,
    expected_message_key: str,
) -> None:
    source = asyncio.run(
        _runtime_dropdown_candidate_source(
            _CandidateProvider(
                source_key="project_info",
                label="",
                semantic_value="",
                state=state,
            ),
            "project_info",
        )
    )

    assert source["state"] == state
    assert source["message_key"] == expected_message_key
    assert "message" not in source


@pytest.mark.parametrize(
    ("mode", "field_key", "source_key", "label", "semantic_value"),
    _CASES,
    ids=(
        "recognized-project",
        "recognized-supplier",
        "recognized-cost-code",
        "contract-projects",
        "contract-supplier-name",
        "contract-supplier",
        "contract-split-project",
        "contract-cost-code",
        "off-process-project",
        "off-process-cost-code",
        "off-process-payee",
    ),
)
def test_cloud_mutation_dropdown_options_reach_qt_editor_and_submit_value(
    qapp,
    mode: ViewMode,
    field_key: str,
    source_key: str,
    label: str,
    semantic_value: str,
) -> None:
    contract = _cloud_row(
        field_key=field_key,
        source_key=source_key,
        label=label,
        semantic_value=semantic_value,
    )
    grid, model, index, delegate, editor = _editor_for_cloud_row(
        qapp,
        mode=mode,
        contract=contract,
    )
    try:
        labels = [editor._list.item(i).text() for i in range(editor._list.count())]
        assert labels == [label]

        emitted: list[tuple[str, str, str, str]] = []
        grid.cellEdited.connect(lambda *args: emitted.append(args))
        editor.set_value(label)
        delegate.setModelData(editor, model, index)

        assert model.data(index, Qt.ItemDataRole.DisplayRole) == label
        assert model.data(index, model.SEMANTIC_EDIT_ROLE) == semantic_value
        assert emitted[-1][1:] == (field_key, "", semantic_value)
    finally:
        editor.deleteLater()
        grid.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("language", ("zh", "en"))
@pytest.mark.parametrize(
    ("state", "message_key"),
    (
        ("ready_empty", "grid.dropdown.candidates.project.empty"),
        ("unavailable", "grid.dropdown.candidates.project.unavailable"),
    ),
)
def test_cloud_dropdown_candidate_failure_is_localized_instead_of_silent_empty(
    qapp,
    language: str,
    state: str,
    message_key: str,
) -> None:
    previous = current_language()
    try:
        set_language(language)
        contract = _cloud_row(
            field_key="recognized_project_name",
            source_key="project_info",
            label="",
            semantic_value="",
            options_state=state,
        )
        grid, model, _index, _delegate, editor = _editor_for_cloud_row(
            qapp,
            mode=ViewMode.FLOW,
            contract=contract,
        )
        try:
            row_contract = model.rows()[0].raw_cells["__cloud_dropdown_sources"][
                "recognized_project_name"
            ]
            assert row_contract["message_key"] == message_key
            assert "message" not in row_contract
            visible_text = " ".join(
                [
                    editor.toolTip(),
                    editor._summary.text(),
                    *[
                        editor._list.item(i).text()
                        for i in range(editor._list.count())
                    ],
                ]
            )
            assert t(message_key) in visible_text
            assert message_key not in visible_text
            assert not editor._search.isEnabled()
            assert not editor._list.isEnabled()
        finally:
            editor.deleteLater()
            grid.deleteLater()
            qapp.processEvents()
    finally:
        set_language(previous)


def test_cloud_authoritative_dropdown_never_falls_back_to_device_candidates(qapp) -> None:
    row = GridRow(
        row_id="cloud-row",
        record_id=7,
        level=0,
        cells={"recognized_project_name": ""},
        raw_cells={"__cloud_authoritative": True},
        editable_override={"recognized_project_name"},
    )
    grid = Grid(dropdown_provider=lambda _key, _row: ["DEVICE LOCAL PROJECT"])
    grid.apply_state(rows=[row], mode=ViewMode.FLOW)
    model = grid.grid_model()
    column = next(
        index
        for index, item in enumerate(model.columns())
        if item.key == "recognized_project_name"
    )
    index = model.index(0, column)
    delegate = grid.itemDelegate()
    assert isinstance(delegate, GridDelegate)
    editor = delegate.createEditor(grid, QStyleOptionViewItem(), index)
    qapp.processEvents()
    try:
        visible_text = " ".join((editor.toolTip(), editor._summary.text()))
        assert "DEVICE LOCAL PROJECT" not in visible_text
        assert editor._list.count() == 0
        assert not editor._search.isEnabled()
        assert not editor._list.isEnabled()
        assert t("grid.dropdown.candidates.project.unavailable") in visible_text
    finally:
        editor.deleteLater()
        grid.deleteLater()
        qapp.processEvents()
def test_contract_candidate_stream_is_lazy_and_preserves_input():
    from copy import deepcopy

    from costflow.services.cloud_dropdown_candidates import (
        bind_contract_candidates,
        iter_bound_contract_candidates,
    )

    raw = [{"project_id": "p", "recognized_cost_code": "01"},
           {"values": {"project_id": "p", "recognized_cost_code": "02"}}]
    original = deepcopy(raw)
    consumed = []

    def source():
        for index, row in enumerate(raw):
            consumed.append(index)
            yield row

    sources = {"contract_ledger": {"state": "ready_empty", "entries": []}}
    expected_sources = deepcopy(sources)
    expected = bind_contract_candidates(raw, expected_sources, allocation_lines=True)
    stream = iter_bound_contract_candidates(source(), sources, allocation_lines=True)
    assert consumed == []
    first = next(stream)
    assert consumed == [0]
    assert [first, *stream] == expected
    assert sources == expected_sources
    assert raw == original
