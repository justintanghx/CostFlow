"""Source money must not be silently redistributed when entry identity is lost."""

import pytest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import ProjectIndex
from costflow.schema import Record
from costflow.split_engine import SplitEngine


def engine():
    return SplitEngine(ProjectIndex([]), CostCodeIndex([
        CostCodeEntry(code="01-00-0000", description="General Conditions"),
        CostCodeEntry(code="02-00-0000", description="Site Construction"),
        CostCodeEntry(code="03-00-0000", description="Concrete"),
    ]))


def record(**overrides):
    values = dict(sw_project_addr="Project A", sw_cost_code="01-00-0000|02-00-0000",
                  flow_split_amount="40|60", amount="100")
    values.update(overrides)
    return Record(record_id=1, excel_row=2, raw=dict(values), effective=dict(values))


@pytest.mark.parametrize("overrides", [
    {"sw_cost_code": "01-00-0000|02-00-0000|03-00-0000"},
    {"flow_split_amount": "40||60"},
    {"flow_split_amount": "40|invalid"},
    {"flow_split_amount": "40|NaN"},
    {"flow_split_amount": "40|Infinity"},
    {"sw_project_addr": "A|B|C"},
    {"flow_split_amount": "100"},
    {"sw_cost_code": "01-00-0000 | General Conditions|99-99-9999 | Unknown"},
])
def test_unpairable_source_amounts_preserve_total_without_cost_allocation(overrides):
    source = record(**overrides)
    before = dict(source.raw)
    splitter = engine()
    rows = splitter.auto_split(source)
    assert len(rows) == 1
    row = rows[0]
    assert row.split_amount == 100
    assert row.recognized_cost_code == ""
    assert "split_amount_mapping_unresolved" in row.warning_flags
    assert "amount_assumed_average" not in row.warning_flags
    assert source.raw == before == source.effective
    splitter.re_recognize_flows({1: source})
    assert row.recognized_cost_code == ""


def test_repeated_codes_zero_and_negative_amounts_are_distinct_source_entries():
    rows = engine().auto_split(record(sw_cost_code="01-00-0000|01-00-0000|01-00-0000",
                                     flow_split_amount="120|0|-20"))
    leaves = [row for row in rows if row.level == 3]
    assert [row.split_amount for row in leaves] == [120, 0, -20]
    assert len({row.row_id for row in leaves}) == 3


@pytest.mark.parametrize("code", ["01-00-0000", "01-00-0000 | General Conditions"])
@pytest.mark.parametrize("total", ["", "100"])
def test_one_explicit_amount_is_a_valid_single_code_entry(code, total):
    rows = engine().auto_split(record(sw_cost_code=code, flow_split_amount="100", amount=total))
    assert len(rows) == 1
    assert rows[0].split_amount == 100
    assert rows[0].recognized_cost_code == "01-00-0000"
    assert "split_amount_mapping_unresolved" not in rows[0].warning_flags


def test_explicit_source_total_mismatch_is_retained_and_visible():
    rows = engine().auto_split(record(flow_split_amount="40|50"))
    leaves = [row for row in rows if row.level == 3]
    assert [row.split_amount for row in leaves] == [40, 50]
    assert all("split_amount_total_mismatch" in row.warning_flags for row in leaves)


def test_unsplit_explicit_amount_mismatch_preserves_flow_total_and_warns():
    rows = engine().auto_split(record(sw_cost_code="01-00-0000", flow_split_amount="90"))
    assert rows[0].split_amount == 100
    assert "split_amount_total_mismatch" in rows[0].warning_flags


def test_shared_cost_code_preserves_repeated_project_entries():
    rows = engine().auto_split(record(sw_project_addr="A|A|B", sw_cost_code="01-00-0000",
                                     flow_split_amount="40|0|60"))
    leaves = [row for row in rows if row.level == 3]
    assert [(row.project_name, row.split_amount) for row in leaves] == [("A", 40), ("A", 0), ("B", 60)]


def test_unresolved_amount_is_not_reclassified_by_retained_projection_pin():
    from business_api.flow_leaf_projection import _automatic_projection_rows
    from costflow.services.retained_recognition import (
        apply_retained_recognition,
        recognition_input_hash,
    )

    source = record(flow_split_amount="40||60")
    splitter = engine()
    data = dict(source.raw, source_key="speed_lark", record_key="example")
    rows = _automatic_projection_rows(data, splitter.auto_split(source), output_revision=1,
                                      project_identities={})
    data["_retained_recognition"] = {rows[0].row_id: {
        "input_hash": recognition_input_hash(data), "project_id": rows[0].recognized_project_id,
        "cost_code": "01-00-0000",
    }}
    result = apply_retained_recognition(data, rows, cost_code_index=splitter.cost_code_index)
    assert result[0].recognized_cost_code == ""
    assert result[0].split_amount == 100
    assert "split_amount_mapping_unresolved" in result[0].warning_flags


def test_cloud_presentation_explains_unresolved_amount():
    from costflow import ui_colors
    from costflow.services.runtime_presentation import _runtime_style_defaults

    _background, backgrounds, _fg, _bold, tips = _runtime_style_defaults(
        "flow", raw={"warning_flags": ["split_amount_mapping_unresolved"]}, values={},
        background="", cell_backgrounds={}, cell_fg={}, cell_bold=[], tooltips={},
    )
    for field in ("split_amount", "recognized_cost_code"):
        assert backgrounds[field] == ui_colors.WARN
        assert tips[field]["message_key"] == "grid.tooltip.split.mapping_unresolved"


def test_desktop_presentation_explains_unresolved_amount_without_allocating_code():
    from costflow import ui_colors
    from costflow.services.i18n import t
    from costflow.views.presenter import _populate

    source = record(flow_split_amount="40||60")
    split_row = engine().auto_split(source)[0]
    shown = _populate(source, split_row, None, None)
    assert shown.cells["split_amount"] == "100.00"
    assert shown.cells["recognized_cost_code"] == ""
    for field in ("split_amount", "recognized_cost_code"):
        assert shown.cell_backgrounds[field] == ui_colors.WARN
        assert shown.tooltips[field] == {
            "message_key": "grid.tooltip.split.mapping_unresolved", "params": {},
        }
    assert t("grid.tooltip.split.mapping_unresolved") != "grid.tooltip.split.mapping_unresolved"


@pytest.mark.parametrize("state", ["user", "manual_override"])
@pytest.mark.parametrize("code", ["", "03-00-0000"])
def test_unresolved_desktop_display_preserves_manual_code_and_source(state, code):
    from dataclasses import replace

    from costflow.views.presenter import _populate

    source = record(flow_split_amount="40||60")
    row = replace(engine().auto_split(source)[0], recognized_cost_code_state=state,
                  recognized_cost_code=code)
    shown = _populate(source, row, None, None)
    assert shown.raw_cells["recognized_cost_code"] == code
    if code:
        assert shown.cells["recognized_cost_code"].startswith(code)
    else:
        assert shown.cells["recognized_cost_code"] == ""
    assert shown.cells["sw_cost_code"] == source.get("sw_cost_code")
    assert shown.cells["split_amount"] == "100.00"


@pytest.mark.parametrize("version", [
    "costflow.view_presentation.v1", "costflow.view_presentation.v2", "costflow.view_presentation.v4",
])
@pytest.mark.parametrize("exact", [False, True])
@pytest.mark.parametrize(("state", "authority", "expected"), [
    ("unmatched", "", ""),
    ("confirmed", "01-00-0000", ""),
    ("user", "", ""),
    ("manual_override", "", ""),
    ("user", "03-00-0000", "03-00-0000"),
    ("manual_override", "03-00-0000", "03-00-0000"),
])
def test_unresolved_cloud_alias_never_substitutes_source_for_recognized_code(version, exact, state, authority, expected):
    from costflow.services.runtime_presentation import cost_code_display_aliases

    raw_code = "01-00-0000 | 02-00-0000"
    values = {"row_kind": "detail", "level": 0, "_exact_p1_display": exact,
              "flow_cost_code": raw_code, "sw_cost_code": raw_code,
              "recognized_cost_code_key": authority, "recognized_cost_code": raw_code,
              "recognized_cost_code_state": state, "split_amount": 100,
              "warning_flags": ["split_amount_mapping_unresolved"]}
    shown = cost_code_display_aliases(values, presentation_contract_version=version)
    assert shown["recognized_cost_code"] == expected
    assert shown["sw_cost_code"] == raw_code
    assert shown["split_amount"] == 100


@pytest.mark.parametrize("view", ["flow", "cost_code"])
@pytest.mark.parametrize("state", ["user", "manual_override"])
@pytest.mark.parametrize("code", ["", "03-00-0000"])
@pytest.mark.parametrize("with_authority_key", [False, True])
def test_cloud_normalization_preserves_explicit_manual_code_before_aliases(view, state, code, with_authority_key):
    from costflow.services.runtime_presentation import normalize_runtime_presentation_row

    raw_code = "01-00-0000 | 02-00-0000"
    values = {"row_kind": "detail", "level": 0, "_exact_p1_display": True,
              "flow_cost_code": raw_code, "sw_cost_code": raw_code,
              "recognized_cost_code": code, "recognized_cost_code_state": state,
              "split_amount": 100, "warning_flags": ["split_amount_mapping_unresolved"]}
    values.update(cost_code_level=0, default_collapsed=False, footer_own={},
                  is_group=False, merge_group="", parent_row_key="", record_id=1,
                  record_key="request:202611040001", row_id="source-1", shared_columns=[],
                  source_key="speed_lark", span_overrides={})
    if with_authority_key:
        values["recognized_cost_code_key"] = code
    _, shown = normalize_runtime_presentation_row(view, row_key="source-1", raw={}, values=values)
    assert shown["recognized_cost_code"] == code
    assert shown["_source_recognized_cost_code"] == code
    assert shown["sw_cost_code"] == raw_code
    assert shown["split_amount"] == 100
