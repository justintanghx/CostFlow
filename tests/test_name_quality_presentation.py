"""Candidate confidence and original-name fallback must reach visible cells."""

import copy

import pytest

from costflow import ui_colors
from costflow.services.runtime_presentation import _runtime_style_defaults, flow_display_aliases


@pytest.mark.parametrize("field,state", [("recognized_vendor_name", "recognized_vendor_state"),
                                         ("recognized_project_name", "recognized_project_state")])
def test_runtime_candidate_has_a_visible_review_hint_without_mutating_facts(field, state):
    values = {"level": 0, "project_name": "Oak", "payee": "Original Payee", field: "Candidate", state: "suggested",
              field.replace("name", "id"): "candidate-id"}
    original = copy.deepcopy(values)
    _, backgrounds, _, _, tips = _runtime_style_defaults("flow", raw={}, values=values, background="",
        cell_backgrounds={}, cell_fg={}, cell_bold=[], tooltips={})
    assert backgrounds[field] == ui_colors.RECOGNITION_UNMATCHED
    assert tips[field]["message_key"].endswith(".suggested")
    assert values == original


@pytest.mark.parametrize("raw", ["125", "１２５", "125A", "１２５Ａ"])
def test_unique_door_only_project_keeps_its_existing_settled_style(raw):
    _, backgrounds, _, _, _ = _runtime_style_defaults("flow", raw={}, values={"level": 0, "project_name": raw,
        "recognized_project_name": "125 Example Ave", "recognized_project_id": "one", "recognized_project_state": "suggested"},
        background="", cell_backgrounds={}, cell_fg={}, cell_bold=[], tooltips={})
    assert "recognized_project_name" not in backgrounds


@pytest.mark.parametrize("residual", ["a", "c", "n", "nan", "Unrelated Residual Label"])
def test_unmatched_runtime_display_uses_the_actual_original_without_a_letter_blocklist(residual):
    values = {"level": 0, "payee": "Actual Original", "vendor_state": "unmatched", "vendor_id": "",
              "vendor_name": residual, "recognized_vendor_name": residual}
    assert flow_display_aliases(values)["recognized_vendor_name"] == "Actual Original"
    values["vendor_state"] = "user"
    assert flow_display_aliases(values)["recognized_vendor_name"] == residual


def test_an_envelope_without_an_original_field_does_not_invent_or_erase_a_name():
    assert flow_display_aliases({"level": 0, "vendor_name": "Preserved Name"})["recognized_vendor_name"] == "Preserved Name"


@pytest.mark.parametrize("case", ["confirmed", "suggested", "ambiguous", "user"])
def test_actual_client_grid_displays_match_confidence_and_preserves_manual_name(
    loaded_window, sample_projects, case,
):
    """Read the real Qt model after the normal local-client refresh entry."""
    from PyQt6.QtCore import Qt

    from costflow.project_map import Vendor, VendorIndex, VendorResolver
    from costflow.services.i18n import t

    window = loaded_window
    vendors = [Vendor("standard", "Cedar Supply LLC")]
    if case == "ambiguous":
        vendors.append(Vendor("distinct", "Cedar  Supply LLC"))
    window._costflow_vendors = VendorIndex(vendors)
    window._v2_project_filter.set_confirmed_names(sample_projects, emit=False)
    window._v2_apply_filters(immediate=True)
    target = next(row for row in window._v2_dyn_grid.grid_model().rows() if row.record_id >= 0)
    record = window._record_by_id(target.record_id)
    original_amount = record.get("amount")
    original_project = record.get("sw_project_addr")
    raw_name = "Cedar Suply LLC" if case in {"suggested", "user"} else "CEDAR SUPPLY LLC"
    record.effective["payee"] = raw_name
    resolution = VendorResolver(window._costflow_vendors).resolve(raw_name)
    assert resolution.state == ("suggested" if case == "user" else case)
    # Simulate only the recognition fields received with the source record;
    # the readback below uses the actual client presenter and Qt model.
    record.derived.update({
        "recognized_vendor_id": resolution.vendor_id,
        "recognized_vendor_name": resolution.vendor_name,
        "recognized_vendor_state": resolution.state,
        "recognized_vendor_method": resolution.method,
        "recognized_vendor_score": resolution.score,
    })
    if case == "user":
        window._v2_on_cell_edited(target.row_id, "recognized_vendor_name", "", "Manual Chosen Company")
        assert record.derived["recognized_vendor_state"] == "user"
    window._v2_grid_rows_cache = {}
    window._v2_refresh_all_views()

    model = window._v2_dyn_grid.grid_model()
    row_number, row = next((i, row) for i, row in enumerate(model.rows()) if row.row_id == target.row_id)
    column = next(i for i, col in enumerate(model.columns()) if col.key == "recognized_vendor_name")
    index = model.index(row_number, column)
    expected = ("Manual Chosen Company" if case == "user" else
                "Cedar Supply LLC" if case == "confirmed" else raw_name)
    assert model.data(index, Qt.ItemDataRole.DisplayRole) == expected
    if case in {"suggested", "ambiguous"}:
        assert not resolution.vendor_id
        assert model.data(index, Qt.ItemDataRole.BackgroundRole).color().name() == ui_colors.RECOGNITION_UNMATCHED.lower()
        key = "grid.tooltip.vendor.suggested" if case == "suggested" else "grid.tooltip.vendor.unmatched"
        assert t(key) in model.data(index, Qt.ItemDataRole.ToolTipRole)
    elif case == "user":
        assert model.data(index, Qt.ItemDataRole.BackgroundRole).color().name() == ui_colors.USER_MODIFIED.lower()
        assert t("grid.tooltip.vendor.user_confirmed") in model.data(index, Qt.ItemDataRole.ToolTipRole)
    assert record.get("amount") == original_amount
    assert record.get("sw_project_addr") == original_project
    print("QT_CLIENT_READBACK", case, repr(expected), "amount/project unchanged")
