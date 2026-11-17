"""Contract attribution crosses the cloud snapshot and Qt editor boundary."""

import asyncio
from types import MethodType, SimpleNamespace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QStyleOptionViewItem

from business_api.analysis_projections import read_analysis_projection
from business_api.runtime_snapshot_builder import _runtime_dropdown_candidate_source
from business_api.runtime_snapshots import normalize_runtime_snapshot
from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.views.grid import Grid
from costflow.views.grid_columns import ViewMode
from tests.test_analysis_projection_read_model import _AnalysisRunner


@pytest.mark.parametrize("exact", [False, True])
@pytest.mark.parametrize("kind", ["detail", "group"])
@pytest.mark.parametrize("cleared", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
def test_flow_display_subset_matches_complete_cost_code_contract(exact, kind, cleared, legacy):
    from costflow.services.runtime_presentation import (
        COST_CODE_DISPLAY_FIELDS,
        LEGACY_PRESENTATION_CONTRACT_VERSION,
        PRESENTATION_CONTRACT_VERSION,
        cost_code_display_aliases,
        flow_display_aliases,
    )

    values = {"_exact_p1_display": exact, "row_kind": kind, "level": 1,
        "scope_cost_code": "01-01-0000", "cost_code_description": "General",
        "sw_cost_code": "original", "recognized_cost_code": "" if cleared else "01-01-0000",
        "recognized_cost_code_state": "user", "recognized_cost_code_description": "General",
        "flow_reason": "Reason", "flow_details": "Details", "flow_project": "Project",
        "flow_amount": 10000, "split_amount": 3500, "has_attachment": True, "attachment_count": 2,
        "include_in_dynamic": "yes", "_include_in_dynamic_resolved": True,
        "contract_ids": [], "remark": "note"}
    version = LEGACY_PRESENTATION_CONTRACT_VERSION if legacy else PRESENTATION_CONTRACT_VERSION
    full = cost_code_display_aliases(values, presentation_contract_version=version)
    expected = {key: full[key] for key in COST_CODE_DISPLAY_FIELDS[17:] if key != "flow_ledger_comparison"}

    class CheckedValues(dict):
        def get(self, key, default=None):
            if not legacy and key in COST_CODE_DISPLAY_FIELDS[:17]:
                raise AssertionError("FLOW read unrelated subject display field")
            return super().get(key, default)

    assert flow_display_aliases(CheckedValues(values), presentation_contract_version=version) == expected


class ContractProvider:
    def contract_ledger(self, *, project_ids, limit, cursor=""):
        assert project_ids == ()
        return {
            "contracts": [
                {
                    "id": "contract-a",
                    "project_id": "project-a",
                    "contract_name": "Plumbing",
                    "vendor_name": "Plumber",
                    "contract_amount": 1000,
                },
                {
                    "id": "contract-b",
                    "project_id": "project-b",
                    "contract_name": "Electrical",
                    "vendor_name": "Electrician",
                    "contract_amount": 2000,
                },
            ],
            "lines": [
                {
                    "id": "line-a",
                    "contract_id": "contract-a",
                    "project_id": "project-a",
                    "scope_cost_code": "22-11-0000",
                    "split_amount": 1000,
                },
                {
                    "id": "line-b",
                    "contract_id": "contract-b",
                    "project_id": "project-b",
                    "scope_cost_code": "26-01-0010",
                    "split_amount": 2000,
                },
            ],
            "has_more": False,
            "source_complete": True,
            "projection_revision": "7",
        }


def test_consumed_flow_normalization_releases_processed_rows_and_matches_reference(monkeypatch):
    import weakref
    from copy import deepcopy

    import business_api.runtime_snapshots as runtime

    class RawRow(dict):
        pass

    native = {"source_complete": True, "project_ids": ["project-a", "project-empty"],
        "total_count": 3, "details": [
        RawRow(row_id=f"leaf-{index}", record_id=index + 1, level=0,
               recognized_project_id="project-a", remark="原文") for index in range(3)]}
    expected = normalize_runtime_snapshot("flow", deepcopy(native))
    assert expected["presentation"]["authority_evidence"]["project_row_counts"] == {
        "project-a": 3, "project-empty": 0,
    }
    first = weakref.ref(native["details"][0])
    storage = native["details"]
    normalize_row = runtime._normalize_row

    def checked(view, row, metadata, **kwargs):
        if row["row_id"] == "leaf-2":
            assert first() is None, "already processed raw rows remain retained"
        return normalize_row(view, row, metadata, **kwargs)

    monkeypatch.setattr(runtime, "_normalize_row", checked)
    def full_route_intermediate(*args, **kwargs):
        raise AssertionError("owned FLOW normalization constructed per-row full route dictionaries")

    monkeypatch.setattr(runtime, "_flow_mutations", full_route_intermediate)
    result = normalize_runtime_snapshot("flow", native, consume_flow_rows=True)
    assert result == expected
    assert result["rows"] is storage
    from business_api.change_events import canonical_content_hash
    from costflow.services.flow_row_store import FlowEditBindings

    assert canonical_content_hash(result) == canonical_content_hash(expected)
    routes = [row["field_mutations"] for row in result["rows"]]
    assert all(isinstance(route, FlowEditBindings) for route in routes)
    assert dict.__getitem__(routes[0], "remark")[0] is dict.__getitem__(routes[1], "remark")[0]
    assert result["rows"][0]["editable_fields"] is result["rows"][1]["editable_fields"]
    assert result["rows"][0]["field_revisions"] is result["rows"][1]["field_revisions"]


def test_owned_flow_profiles_preserve_json_distinct_tooltip_scalars():
    from copy import deepcopy

    from business_api.change_events import canonical_content_hash
    from business_api.runtime_snapshots import normalize_runtime_snapshot

    native = {"source_complete": True, "details": [
        {"row_id": f"row-{index}", "record_id": index + 1, "level": 0,
         "tooltips": {"remark": {"message_key": "test", "params": {"value": value}}}}
        for index, value in enumerate((1, 1.0, True, 0.0, -0.0))]}
    expected = normalize_runtime_snapshot("flow", deepcopy(native))
    actual = normalize_runtime_snapshot("flow", native, consume_flow_rows=True)
    assert canonical_content_hash(actual) == canonical_content_hash(expected)
    assert len({canonical_content_hash(row["tooltips"]) for row in actual["rows"]}) == 5


def test_owned_flow_style_matches_uncached_states_and_explicit_overrides():
    import random
    from copy import deepcopy

    from business_api.change_events import canonical_content_hash
    from business_api.runtime_snapshots import normalize_runtime_snapshot

    randomizer = random.Random(8841)
    rows = []
    for index in range(400):
        row = {"level": randomizer.choice([0, 1, 2, 3]),
               "recognized_project_state": randomizer.choice(["", "user", "ambiguous", "confirmed"]),
               "recognized_project_id": randomizer.choice(["", "A", "B"]),
               "recognized_project_name": randomizer.choice(["", "Project"]),
               "recognized_cost_code_state": randomizer.choice(["", "user", "unmatched"]),
               "recognized_cost_code_key": f"01-{index:02d}-0010",
               "recognized_cost_code_description": randomizer.choice(["", "Concrete"]),
               "flow_cost_code": randomizer.choice(["", "01-01-0010"]),
               "vendor_state": randomizer.choice(["", "user", "confirmed"]),
               "vendor_id": randomizer.choice(["", "vendor"]),
               "recognized_vendor_name": randomizer.choice(["", "Vendor"]),
               "payee": randomizer.choice(["", "Payee"]),
               "warning_flags": randomizer.choice([[], ["unknown_cost_code"], "amount_needs_user"])}
        if index % 7 == 0:
            row.update(cell_backgrounds={"recognized_cost_code": "#112233"},
                       tooltips={"remark": {"message_key": "custom", "params": {"n": index}}})
        for _ in range(2):
            rows.append({**deepcopy(row), "row_id": f"leaf-{len(rows)}", "record_id": len(rows) + 1})
    native = {"source_complete": True, "details": rows}
    expected = normalize_runtime_snapshot("flow", deepcopy(native))
    actual = normalize_runtime_snapshot("flow", native, consume_flow_rows=True)
    assert canonical_content_hash(actual) == canonical_content_hash(expected)


@pytest.mark.parametrize("allocation", [False, True])
@pytest.mark.parametrize("options", ["", "contract_lines:project-a"])
def test_direct_flow_authority_preserves_routes_and_builds_only_unique_templates(monkeypatch, allocation, options):
    from business_api import runtime_snapshots as runtime
    from business_api.change_events import canonical_content_hash

    templates = {}
    build = runtime._descriptor
    constructed = []

    def counted(**kwargs):
        constructed.append(kwargs)
        return build(**kwargs)

    for index in range(3):
        row = {"row_id": f"leaf-{index}", "revision": index + 2}
        values = {**row, "recognized_project_id": f"project-{index}",
                  "contract_override_revision": index + 10,
                  "_contract_allocation_selection": allocation,
                  "allocation_assignment_revision": index + 20,
                  "_contract_options_source": options}
        expected = runtime.runtime_row_authority("flow", row, values, {}, row_key=row["row_id"])
        monkeypatch.setattr(runtime, "_descriptor", counted)
        actual = runtime.runtime_row_authority("flow", row, values, {}, row_key=row["row_id"],
                                               flow_edit_templates=templates)
        monkeypatch.setattr(runtime, "_descriptor", build)
        assert actual == expected
        assert canonical_content_hash(actual) == canonical_content_hash(expected)
        assert "flow_amount" not in actual["field_mutations"]
    assert len(constructed) == len(templates) == 7


@pytest.mark.parametrize("invalid", [False, True])
def test_aliased_structure_is_validated_once_and_still_rejects_malformed_values(monkeypatch, invalid):
    import business_api.runtime_snapshots as runtime
    from costflow.services import runtime_presentation as presentation

    native = {"source_complete": True, "details": [
        {"row_id": "leaf", "record_id": 1, "level": 0, "recognized_project_id": "project-a"}]}
    rows = runtime.normalize_runtime_snapshot("flow", native)["rows"]
    shared = [""] if invalid else ["remark"]
    rows[0]["shared_columns"] = rows[0]["values"]["shared_columns"] = shared
    original = presentation._canonical_structure_value
    calls = []

    def counted(field, value):
        if field == "shared_columns":
            calls.append(value)
        return original(field, value)

    monkeypatch.setattr(presentation, "_canonical_structure_value", counted)
    if invalid:
        with pytest.raises(presentation.RuntimePresentationError, match="shared_columns is malformed"):
            presentation.validate_runtime_presentation_rows("flow", rows, copy_rows=False)
    else:
        assert presentation.validate_runtime_presentation_rows("flow", rows, copy_rows=False) is rows
    assert len(calls) == 1 and calls[0] is shared


@pytest.mark.parametrize("details", [(), [None], [{"row_id": "same"}, {"row_id": "same"}]])
def test_consumed_flow_normalization_does_not_accept_invalid_candidates(details):
    with pytest.raises(ValueError):
        normalize_runtime_snapshot("flow", {"details": details}, consume_flow_rows=True)


@pytest.mark.parametrize("copy_rows", [True, False])
@pytest.mark.parametrize("corruption", [None, "duplicate", "parent", "structure", "schema"])
def test_owned_presentation_validation_keeps_all_checks(copy_rows, corruption):
    from copy import deepcopy

    from costflow.services.runtime_presentation import (
        RuntimePresentationError,
        validate_runtime_presentation_rows,
    )

    native = {"source_complete": True, "details": [
        {"row_id": "leaf", "record_id": 1, "level": 0,
         "recognized_project_id": "project-a", "remark": "original"}]}
    original = deepcopy(native)
    rows = normalize_runtime_snapshot("flow", native)["rows"]
    assert native == original
    if corruption == "duplicate":
        rows.append(deepcopy(rows[0]))
    elif corruption == "parent":
        rows[0]["parent_row_key"] = rows[0]["values"]["parent_row_key"] = "absent"
    elif corruption == "structure":
        rows[0]["values"]["row_id"] = "other"
    elif corruption == "schema":
        rows[0]["presentation_schema_version"] = "unsupported"
    before = deepcopy(rows)
    if corruption:
        with pytest.raises(RuntimePresentationError):
            validate_runtime_presentation_rows("flow", rows, copy_rows=copy_rows)
    else:
        validated = validate_runtime_presentation_rows("flow", rows, copy_rows=copy_rows)
        assert list(validated) == rows
        if copy_rows:
            assert validated[0] is not rows[0]
            assert validated[0]["values"] is not rows[0]["values"]
        else:
            assert validated is rows
    assert rows == before


def test_contract_ledger_is_cloud_dropdown_authority():
    source = asyncio.run(_runtime_dropdown_candidate_source(ContractProvider(), "contract_ledger"))
    assert source["state"] == "ready"
    assert {item["value"] for item in source["options"]} == {"contract-a", "contract-b"}
    assert "Plumbing" in source["options"][0]["label"]


def test_flow_hash_binds_allocation_identity_and_retains_legacy_empty_identity():
    from business_api.postgres_read_models import _decode_flow_inventory_values
    from costflow.services.cloud_runtime import (
        _canonical_flow_row_bytes,
        canonical_flow_content_hash,
    )

    row = {"row_id": "leaf", "record_id": 1, "attributed_contract": "contract"}
    assert canonical_flow_content_hash([row]) == canonical_flow_content_hash([{**row, "allocation_line_id": ""}])
    assert canonical_flow_content_hash([{**row, "allocation_line_id": "a"}]) != canonical_flow_content_hash([
        {**row, "allocation_line_id": "b"}])
    encoded = _canonical_flow_row_bytes({**row, "allocation_line_id": "行:a"}).decode()
    assert _decode_flow_inventory_values(encoded)["allocation_line_id"] == "行:a"
    assert _decode_flow_inventory_values(encoded + "x") == {}


@pytest.mark.parametrize("allocations", [False, True])
def test_contract_candidate_scope_work_is_shared_only_within_one_binding(monkeypatch, allocations):
    import copy
    import hashlib
    import json

    from costflow.services import cloud_dropdown_candidates as candidates

    rows = [{"values": {"project_id": project, "recognized_cost_code": "01-01-0010 Labor"}}
            for project in ("p1", "p2") for _ in range(100)]
    original = copy.deepcopy(rows)
    hashes = []
    normalizations = []
    normalize = candidates._contract_cost_code

    def hash_scope(value):
        hashes.append(value)
        return hashlib.sha256(value)

    def normalize_code(value):
        normalizations.append(value)
        return normalize(value)

    monkeypatch.setattr(candidates, "sha256", hash_scope)
    monkeypatch.setattr(candidates, "_contract_cost_code", normalize_code)
    for revision in ("first", "second"):
        sources = {"contract_ledger": {"state": "ready_empty", "revision": revision, "entries": []}}
        bound = candidates.bind_contract_candidates(rows, sources, allocation_lines=allocations)
        for raw, row in zip(rows, bound, strict=True):
            scope = [raw["values"]["project_id"], "allocation_lines" if allocations else "01-01-0010"]
            expected = "contract_ledger:" + hashlib.sha256(json.dumps(scope).encode()).hexdigest()[:20]
            assert row["values"]["_contract_options_source"] == expected
            assert sources[expected] == {"state": "ready_empty", "revision": revision, "message_key": "", "options": []}
        assert rows == original
    assert len(hashes) == 4
    assert len(normalizations) == (0 if allocations else 2)


def test_allocation_candidates_use_project_wide_line_identity_and_full_difference():
    from business_api.contract_candidates import contract_candidate_catalog
    from costflow.services.cloud_dropdown_candidates import bind_contract_candidates

    catalog = contract_candidate_catalog({
        "source_complete": True, "projection_revision": "7",
        "contracts": [{"id": "contract", "project_id": "p1", "contract_amount": 10000, "contract_name": "Work"}],
        "lines": [
            {"id": "a", "contract_id": "contract", "project_id": "p1", "scope_cost_code": "02", "split_amount": 3000},
            {"id": "b", "contract_id": "contract", "project_id": "p2", "scope_cost_code": "03", "split_amount": 5000},
            {"id": "c", "contract_id": "contract", "project_id": "p1", "scope_cost_code": "", "split_amount": 0},
            {"id": "placeholder", "contract_id": "contract", "project_id": "p1", "scope_cost_code": "", "split_amount": None},
        ]}, project_ids={"p1"})
    assert catalog["entries"][0]["allocation_total"] == "8000"
    assert catalog["entries"][0]["allocation_difference"] == "2000"
    sources = {"contract_ledger": catalog}
    rows = bind_contract_candidates([{"values": {"project_id": "p1", "recognized_cost_code": "99"}},
                                     {"values": {"project_id": "p1", "recognized_cost_code": "01"}}],
                                    sources, allocation_lines=True)
    key = rows[0]["values"]["_contract_options_source"]
    assert rows[1]["values"]["_contract_options_source"] == key
    options = sources[key]["options"]
    assert [option["value"] for option in options] == ["a", "c"]
    assert all("10,000.00" in option["label"] and "2,000.00" in option["label"] for option in options)
    assert "3,000.00" in options[0]["label"]


@pytest.mark.parametrize(
    "selected_code,expected", [("01-00-0010", ["a"]), ("01-00-0020", ["a"])]
)
def test_contract_choice_uses_project_allocation_line_and_qt_submit(qapp, selected_code, expected):
    from business_api.contract_candidates import contract_candidate_catalog

    runner = _AnalysisRunner()
    runner.flow_rows[0]["recognized_cost_code"] = selected_code
    native = read_analysis_projection(
        runner,
        org_id="local",
        view_key="cost_code",
        project_ids=("project-1",),
        limit=250,
        cursor="",
    )
    catalog = contract_candidate_catalog(
        {
            "source_complete": True,
            "projection_revision": "7",
            "contracts": [
                {
                    "id": "contract-child",
                    "project_id": "other-project",
                    "contract_name": "Framing labor",
                    "contract_amount": 1000,
                },
                {
                    "id": "foreign",
                    "project_id": "project-2",
                    "contract_name": "Foreign",
                    "contract_amount": 2000,
                },
            ],
            "lines": [
                {
                    "id": "a",
                    "contract_id": "contract-child",
                    "project_id": "project-1",
                    "scope_cost_code": "01-00-0010",
                },
                {
                    "id": "b",
                    "contract_id": "foreign",
                    "project_id": "project-2",
                    "scope_cost_code": "01-00-0010",
                },
            ],
        }
    )
    runtime = normalize_runtime_snapshot(
        "cost_code", native, candidate_sources={"contract_ledger": catalog}
    )
    snapshot = SimpleNamespace(
        rows=tuple(runtime["rows"]),
        presentation=runtime["presentation"],
        revision="7",
        payload=runtime,
    )
    host = SimpleNamespace(_v2_hidden_keys=set(), _v2_is_admin_user=lambda: True)
    # Use the actual failed-leaf target fence; commands_out does not dispatch.
    for name in ("_v2_isolated_failed_leaf_contexts", "_v2_isolated_failed_leaf_cells"):
        setattr(host, name, MethodType(getattr(CloudAuthorityMixin, name), host))
    rows, _, metadata = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
        host, snapshot, ViewMode.COST_CODE
    )
    row = next(row for row in rows if row.source_row_id == "leaf-labor-1")
    source = row.raw_cells["__cloud_dropdown_sources"]["attributed_contract"]
    assert [option["value"] for option in source["options"]] == expected
    assert (
        metadata[row.row_id]["field_mutations"]["attributed_contract"]["payload"]["row_id"]
        == "leaf-labor-1"
    )
    grid = Grid(dropdown_provider=lambda *_: [])
    grid.apply_state(rows=[row], mode=ViewMode.COST_CODE)
    try:
        model = grid.grid_model()
        index = model.index(
            0,
            next(
                i for i, column in enumerate(model.columns()) if column.key == "attributed_contract"
            ),
        )
        editor = grid.itemDelegate().createEditor(grid, QStyleOptionViewItem(), index)
        if expected:
            labels = [editor._list.item(i).text() for i in range(editor._list.count())]
            assert len(labels) == 1 and "Framing labor" in labels[0]
            emitted = []
            grid.cellEdited.connect(lambda *args: emitted.append(args))
            editor.set_value(labels[0])
            grid.itemDelegate().setModelData(editor, model, index)
            assert emitted[-1][-1] == "a"
            assert model.data(index, Qt.ItemDataRole.DisplayRole) == labels[0]
            host._v2_cloud_runtime_instance = lambda: object()
            host._v2_dyn_grid = grid
            commands = []
            assert CloudAuthorityMixin._v2_submit_authoritative_cell_edit(
                host, row.row_id, "attributed_contract", "", "a", authority_snapshot=snapshot,
                authority_meta=metadata[row.row_id], authority_mode=ViewMode.COST_CODE, commands_out=commands)
            assert len(commands) == 1
            assert commands[0].entity_type == "split_row" and commands[0].entity_id == "leaf-labor-1"
            assert commands[0].payload["expected_allocation_revision"] == 0
            assert commands[0].payload["expected_assignment_revision"] == 0
            # A separate editor owns its grid and candidate revisions even
            # when the main window displays an entirely different scope.
            empty_main = Grid()
            dialog_errors = []
            dialog = SimpleNamespace(grid=grid, set_authority_unavailable=dialog_errors.append)
            host._v2_dyn_grid = empty_main
            commands.clear()
            try:
                assert CloudAuthorityMixin._v2_submit_authoritative_cell_edit(
                    host, row.row_id, "attributed_contract", "", "a", authority_snapshot=snapshot,
                    authority_meta=metadata[row.row_id], authority_mode=ViewMode.COST_CODE,
                    refresh_dialog=dialog, commands_out=commands)
                assert len(commands) == 1 and commands[0].payload["expected_allocation_revision"] == 0
                assert CloudAuthorityMixin._v2_submit_authoritative_cell_edit(
                    host, row.row_id, "attributed_contract", "", "missing", authority_snapshot=snapshot,
                    authority_meta=metadata[row.row_id], authority_mode=ViewMode.COST_CODE, refresh_dialog=dialog)
                assert dialog_errors == [{"message_key": "status.cloud.mutation_contract_invalid"}]
                assert empty_main.grid_model().rowCount() == 0
            finally:
                empty_main.deleteLater()
        else:
            assert source["state"] == "ready_empty"
    finally:
        grid.deleteLater()
        qapp.processEvents()


def test_parent_contract_scope_accepts_only_its_project_descendants():
    from business_api.contract_candidates import applicable_contract

    entry = {
        "project_id": "other-project",
        "lines": [
            {"project_id": "project-a", "scope_cost_code": "22-00-0000"},
            {"project_id": "project-b", "scope_cost_code": "26-01-0000"},
        ],
    }
    assert applicable_contract(entry, "project-a", "22-11-0010")
    assert not applicable_contract(entry, "project-a", "26-01-0010")
    assert not applicable_contract(entry, "project-b", "22-11-0010")


def test_readable_attribution_does_not_change_flow_identity_hash():
    from costflow.services.cloud_runtime import canonical_flow_content_hash
    from costflow.services.runtime_presentation import normalize_runtime_presentation_row

    values = {
        "row_id": "leaf-a",
        "record_id": 1,
        "project_id": "project-a",
        "level": 0,
        "contract_ids": ["internal-contract-id"],
        "attributed_contract": "internal-contract-id",
        "attributed_contract_entries": [
            {"id": "internal-contract-id", "name": "Plumbing", "total_amount": 1000}
        ],
    }
    before = canonical_flow_content_hash([values])
    presentation, normalized = normalize_runtime_presentation_row(
        "flow", row_key="leaf-a", raw=values, values=values
    )
    assert "Plumbing" in normalized["attributed_contract"]
    assert "internal-contract-id" not in normalized["attributed_contract"]
    assert canonical_flow_content_hash([{**presentation, "values": normalized}]) == before


@pytest.mark.parametrize("next_project,next_code,expected_contract", [
    ("project-a", "22-11-0010", ["line-a", "line-b"]), ("project-a", "26-01-0010", ["line-a", "line-b"]),
    ("project-b", "26-01-0010", ["line-b"]),
])
def test_continuation_inherits_candidates_for_existing_and_new_code_scope(tmp_path, next_project, next_code, expected_contract):
    """Continuation carries no catalogs; its actual Qt row must inherit page one."""
    from business_api.contract_candidates import contract_candidate_catalog
    from costflow.services import cloud_runtime as cache

    catalog_payload = ContractProvider().contract_ledger(project_ids=(), limit=1000)
    catalog_payload["contracts"][1]["project_id"] = next_project
    catalog_payload["lines"][1]["project_id"] = next_project
    sources = {"contract_ledger": contract_candidate_catalog(catalog_payload)}
    for name in ("project_info", "cost_code_dict", "vendor_master"):
        sources[name] = {"state": "ready", "revision": "r1", "message_key": "",
                         "options": [{"label": "Valid choice", "value": "valid"}]}

    def page(project, code, *, candidate_sources, position):
        native = {"source_complete": True, "details": [{
            "row_id": "leaf-" + position, "record_id": 1 if position == "first" else 2, "level": 0,
            "project_id": project, "recognized_project_id": project,
            "recognized_cost_code": code, "cost_code": code,
            "contract_ids": ["contract-a" if code == "22-11-0010" else "contract-b"],
        }]}
        payload = normalize_runtime_snapshot("flow", native, candidate_sources=candidate_sources)
        return SimpleNamespace(rows=tuple(payload["rows"]), presentation=payload["presentation"],
                               revision="r1", payload=payload)

    first = page("project-a", "22-11-0010", candidate_sources=sources, position="first")
    continuation = page(next_project, next_code, candidate_sources=None, position="second")
    before = cache.canonical_snapshot_content_hash(continuation.payload)
    flow_hash = cache.canonical_flow_content_hash(continuation.rows)
    host = SimpleNamespace(_v2_hidden_keys=set(), _v2_is_admin_user=lambda: True,
                           _v2_cloud_snapshot=first)
    rows, _, _ = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(host, continuation, ViewMode.FLOW)
    candidates = rows[0].raw_cells["__cloud_dropdown_sources"]
    assert candidates["recognized_project_name"]["state"] == "ready"
    assert candidates["recognized_vendor_name"]["state"] == "ready"
    assert candidates["recognized_cost_code"]["state"] == "ready"
    assert candidates["attributed_contract"]["state"] == "ready"
    assert [item["value"] for item in candidates["attributed_contract"]["options"]] == expected_contract
    expected_label = "Plumbing" if next_code == "22-11-0010" else "Electrical"
    assert expected_label in rows[0].cells["attributed_contract"]
    assert cache.canonical_snapshot_content_hash(continuation.payload) == before
    assert cache.canonical_flow_content_hash([rows[0].raw_cells]) == flow_hash
    # Execute the retained store's verified cursor-chain assembly, including hash closure.
    store = cache.VerifiedSnapshotStore(tmp_path / "pages.sqlite", protector=SimpleNamespace(
        protect=lambda value: value, unprotect=lambda value: value))
    full_hash = cache.canonical_flow_content_hash(first.rows + continuation.rows)
    manifests = []
    for source, cursor, next_cursor in ((first, "", "page-2"), (continuation, "page-2", "")):
        payload = {**source.payload, "total_count": 2, "paging": {
            "cursor": cursor, "next_cursor": next_cursor, "has_more": bool(next_cursor),
            "page_count": 1, "total_count": 2, "logical_hash": "logical-r1", "full_content_hash": full_hash}}
        manifest = cache.SnapshotManifest(
            cache.CloudScope("account", "org", "__org__", "flow"), "r1",
            cache.canonical_snapshot_content_hash(payload), 1, total_count=2,
            full_content_hash=full_hash, logical_hash="logical-r1", next_cursor=next_cursor,
            authoritative_footer={"row_count": 2}, state=payload["state"],
            presentation_contract_version=payload["presentation_contract_version"],
            missing_requirements=tuple(payload["missing_requirements"]))
        store.activate_page(cache.SnapshotEnvelope(manifest, payload))
        manifests.append(manifest)
    assembled = store.load_complete_flow(manifests[0])
    assert assembled is not None and cache.canonical_flow_content_hash(assembled.payload["rows"]) == full_hash
    complete = SimpleNamespace(rows=tuple(assembled.payload["rows"]), presentation=first.presentation,
                               revision="r1", payload=assembled.payload)
    full_rows, _, _ = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(host, complete, ViewMode.FLOW)
    assert [item["value"] for item in full_rows[-1].raw_cells["__cloud_dropdown_sources"]["attributed_contract"]["options"]] == expected_contract


def test_contract_catalog_is_restricted_to_scope_but_keeps_authorized_split_line():
    class Provider(ContractProvider):
        def contract_ledger(self, *, project_ids, limit, cursor=""):
            assert project_ids == ("project-a",)
            payload = super().contract_ledger(project_ids=(), limit=limit, cursor=cursor)
            payload["contracts"][0]["project_id"] = "header-project"
            payload["contracts"].append({"id": "contract-c", "project_id": "project-a",
                                         "project_ids": ["project-a", "private-project"],
                                         "contract_name": "Only foreign split lines"})
            payload["lines"].append({"id": "private-line", "contract_id": "contract-a",
                                      "project_id": "private-project", "scope_cost_code": "99-00-0000"})
            return payload

    source = asyncio.run(_runtime_dropdown_candidate_source(Provider(), "contract_ledger", project_ids=("project-a",)))
    assert [entry["id"] for entry in source["entries"]] == ["contract-a"]
    assert source["entries"][0]["lines"] == [{"id": "line-a", "project_id": "project-a",
                                             "scope_cost_code": "22-11-0000", "split_amount": 1000, "revision": 0}]
    assert "private-project" not in str(source) and "contract-b" not in str(source) and "contract-c" not in str(source)
    empty = asyncio.run(_runtime_dropdown_candidate_source(Provider(), "contract_ledger", project_ids=()))
    assert empty["state"] == "ready_empty" and not empty["entries"]


def test_explicit_unavailable_first_page_catalog_never_borrows_old_candidates():
    from costflow.services.cloud_dropdown_candidates import (
        bind_contract_candidates,
        unavailable_source_payload,
    )

    sources = {"contract_ledger": unavailable_source_payload("contract_ledger")}
    rows = bind_contract_candidates([{"values": {"project_id": "project-a", "recognized_cost_code": "22-11-0010"}}], sources)
    assert sources[rows[0]["values"]["_contract_options_source"]]["state"] == "unavailable"


def test_cloud_budget_context_action_opens_transported_detail(qapp, monkeypatch):
    from PyQt6.QtWidgets import QWidget

    from costflow.app.controllers.grid_interaction import GridInteractionMixin
    from costflow.app.main_window import MainWindow
    from costflow.views.budget_detail_dialog import BudgetDetailDialog
    from costflow.views.grid_columns import GridRow

    host = QWidget()
    grid = Grid()
    row = GridRow(
        row_id="scope:01-11-0010",
        record_id=-1,
        level=0,
        is_group=True,
        cells={"cc_code": "01-11-0010 Labor"},
        raw_cells={
            "cc_code": "01-11-0010",
            "__budget_detail": [
                {
                    "item": "Budget item",
                    "quantity": 4,
                    "unit": "SF",
                    "unit_price": 25,
                    "budget": 100,
                }
            ],
        },
    )
    grid.apply_state(rows=[row], mode=ViewMode.COST_CODE)
    host._v2_cloud_authority_active = lambda: True
    host._v2_view_mode = ViewMode.COST_CODE
    host._v2_grid_row_values_for_context = lambda *_args, **_kwargs: row.raw_cells
    host._v2_show_budget_detail_for_code = lambda selected_grid, row_id: (
        MainWindow._v2_show_budget_detail_for_code(host, selected_grid, row_id)
    )
    opened = []
    monkeypatch.setattr(
        BudgetDetailDialog,
        "exec",
        lambda dialog: opened.append(
            [
                [dialog._table.item(r, c).text() for c in range(dialog._table.columnCount())]
                for r in range(dialog._table.rowCount())
            ]
        ),
    )
    try:
        sections = GridInteractionMixin._v2_build_grid_context_extra_sections(
            host, row.row_id, "bg_qty", grid=grid
        )
        action = next(
            action
            for section in sections
            for action in section.actions
            if len(action) > 3 and action[3] == "budget.view_detail"
        )
        action[1]()
        assert len(opened) == 1 and len(opened[0]) == 1
        assert "Budget item" in opened[0][0] and "25.00" in opened[0][0]
    finally:
        grid.deleteLater()
        host.deleteLater()
        qapp.processEvents()


def test_shared_candidate_index_preserves_first_match_and_empty_values():
    from costflow.app.controllers.cloud_authority import _SharedDropdownCandidatePayload

    options = [{"label": " Shared ", "value": "early"}, {"label": "Later", "value": "Shared"},
               {"label": "Shared", "value": "late"}, {"label": "Clear", "value": ""},
               {"label": "", "value": "empty-label"}]
    source = _SharedDropdownCandidatePayload(options=options)
    for display in ("Shared", "Later", "Clear", "", "absent"):
        for raw in ("Shared", "early", "late", "", "empty-label", "absent"):
            expected = next((str(option.get("value") or "").strip() for option in options
                if display == str(option.get("label") or "").strip()
                or raw in {str(option.get("label") or "").strip(), str(option.get("value") or "").strip()}), None)
            assert source.semantic_value(display, raw) == expected


@pytest.mark.parametrize("immutable_store", [False, True])
def test_grid_build_resolves_shared_candidates_without_per_row_option_scan(monkeypatch, immutable_store):
    from costflow.app.controllers.cloud_authority import _SharedDropdownCandidatePayload

    original_init = _SharedDropdownCandidatePayload.__init__
    indexed = []

    class NoRescan(list):
        def __iter__(self):
            raise AssertionError("Grid rescanned shared options after index construction")

    def guarded_init(self, **payload):
        original_init(self, **payload)
        indexed.append(self)
        self["options"] = NoRescan(self["options"])

    monkeypatch.setattr(_SharedDropdownCandidatePayload, "__init__", guarded_init)
    sources = {"vendor_master": {"state": "ready", "revision": "r1", "message_key": "",
               "options": [{"label": f"Supplier {i}", "value": f"vendor-{i}"} for i in range(1000)]}}
    native = {"source_complete": True, "details": [
        {"row_id": f"leaf-{i}", "record_id": i + 1, "level": 0, "recognized_project_id": "p1",
         "recognized_vendor_name": "Supplier 999", "vendor_name": "Supplier 999"} for i in range(250)]}
    payload = normalize_runtime_snapshot("flow", native, candidate_sources=sources)
    if immutable_store:
        from costflow.services.cloud_view_authority import _validate_row
        from costflow.services.flow_row_store import FlowRowStore
        from costflow.services.runtime_presentation import validate_runtime_presentation_rows

        payload["rows"] = FlowRowStore({"scope_key": "p1", "view_key": "flow"}, payload["rows"])
        validated = validate_runtime_presentation_rows("flow", tuple(_validate_row(row) for row in payload["rows"]))
        assert all(row["values"] is original["values"] for row, original in zip(validated, payload["rows"], strict=True))
    else:
        validated = tuple(payload["rows"])
    snapshot = SimpleNamespace(rows=validated, presentation=payload["presentation"],
                               revision="r1", payload=payload)
    host = SimpleNamespace(_v2_hidden_keys=set(), _v2_is_admin_user=lambda: True)
    rows, _, _ = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(host, snapshot, ViewMode.FLOW)
    assert len(rows) == 250
    vendor_source = rows[0].raw_cells["__cloud_dropdown_sources"]["recognized_vendor_name"]
    assert sum(source is vendor_source for source in indexed) == 1
    for row in rows:
        assert row.semantic_edit_values["recognized_vendor_name"] == "vendor-999"
        assert row.raw_cells["__cloud_dropdown_sources"]["recognized_vendor_name"] is vendor_source
