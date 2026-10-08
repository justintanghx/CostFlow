"""A leaf value edit must not acquire an unrelated amount override."""
import asyncio
import json
from dataclasses import replace
from decimal import Decimal

import pytest

from business_api.flow_leaf_projection import (
    _manual_projection_rows,
    _merge_manual_projection_rows,
    _pack_manual_projection_rows,
)
from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_mutations import apply_split_row_mutation


class InputCursor:
    """Exercise mutation SQL arguments, not PostgreSQL transaction semantics."""

    def __init__(self, row):
        self.row = dict(row)
        self.result = None

    async def execute(self, sql, params):
        if "select * from split_rows" in sql:
            self.result = dict(self.row)
        elif "select is_leaf" in sql:
            self.result = {"is_leaf": True}
        elif "update split_rows set leaf_overrides_json=" in sql:
            self.row["leaf_overrides_json"] = params[0]
            if "is_user_modified=1" in sql:
                self.row["is_user_modified"] = 1
        elif "update split_rows set split_amount=" in sql:
            self.row.update(split_amount=params[0], is_user_modified=1)
        else:
            raise AssertionError(sql)

    async def fetchone(self):
        return self.result


def input_row():
    return dict(row_id="1-L1", record_id=1, record_key="source:a", level=1,
                sort_order=0, split_amount="100.12", is_user_modified=0, is_deleted=0,
                raw_json='{"materialized_from":"flow_projection"}', leaf_overrides_json="{}")


def projected(row):
    return _manual_projection_rows({"source_key": "speed_lark", "record_key": "source:a"},
                                  record_id=1, manual_rows=_pack_manual_projection_rows([row]),
                                  output_revision=2)[0]


def edit(row, field, value):
    cur = InputCursor(row)
    body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="1-L1",
                                 client_mutation_id="diagnostic-edit", payload={"field_key": field, "new_value": value})
    asyncio.run(apply_split_row_mutation(cur, body, UserContext(user_id="test", role="super_admin")))
    return cur.row


@pytest.mark.parametrize("field,value", [("remark", ""), ("remark", "note"),
                                         ("include_in_dynamic", "no"), ("recognized_vendor_name", "")])
def test_value_edit_allows_new_automatic_amount(field, value):
    manual = projected(edit(input_row(), field, value))
    automatic = replace(manual, split_amount=Decimal("200.37"), is_user_modified=False)
    sibling = replace(automatic, row_id="1-L2", split_amount=Decimal("33.33"))
    merged = {r.row_id: r for r in _merge_manual_projection_rows([automatic, sibling], [manual])}
    assert merged[manual.row_id].split_amount == Decimal("200.37")
    assert merged[sibling.row_id].split_amount == Decimal("33.33")
    assert merged[manual.row_id].is_user_modified  # topology/other edits remain protected


def test_explicit_amount_after_remark_is_preserved():
    row = edit(edit(input_row(), "remark", "note"), "split_amount", "55.55")
    manual = projected(row)
    automatic = replace(manual, split_amount=200)
    assert _merge_manual_projection_rows([automatic], [manual])[0].split_amount == 55.55


def test_legacy_unknown_amount_intent_is_preserved():
    row = {**input_row(), "is_user_modified": 1}
    manual = projected(edit(row, "remark", "note"))
    automatic = replace(manual, split_amount=200)
    assert _merge_manual_projection_rows([automatic], [manual])[0].split_amount == 100.12


def test_receipt_partial_summary_does_not_claim_everything_failed():
    from costflow.app.controllers.refresh import format_source_import_receipt

    text = format_source_import_receipt({"business_changed": True, "rows_imported": 7,
        "source_conflicts": [{"reason": "stale_or_unordered_source_version", "request_no": "a"}],
        "queued_jobs": [{"status": "queued"}]})
    assert "7" in text and "stale_or_unordered_source_version" in text
    assert "部分" in text or "Partial" in text


@pytest.mark.parametrize("receipt,required,absent", [
    ({"business_changed": False}, "no business changes", "pending"),
    ({"business_changed": True}, "not confirmed", "Accepted source records"),
    ({"rows_imported": True}, "Import committed", "Accepted source records"),
    ({"business_changed": False, "source_conflicts": [{"reason": "future_reason"}]},
     "future_reason", "Partial update committed"),
])
def test_receipt_unknown_counts_and_legacy_fields(receipt, required, absent):
    from costflow.services.i18n import current_language, set_language
    from costflow.services.source_import_outcome import format_source_import_receipt

    previous = current_language()
    try:
        set_language("en")
        text = format_source_import_receipt(receipt)
        assert required in text
        assert absent not in text
    finally:
        set_language(previous)


def test_amount_provenance_survives_repeat_edit_and_undo_snapshot():
    initial = edit(input_row(), "remark", "a")
    repeat = edit(initial, "remark", "b")
    assert json.loads(repeat["leaf_overrides_json"])["__split_amount_manual_v1"] is False
    amount = edit(repeat, "split_amount", "12.34")
    assert json.loads(amount["leaf_overrides_json"])["__split_amount_manual_v1"] is True
    # History restores exact input snapshots; verify the target includes provenance.
    from business_api.edit_history_effects import targets_for

    body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="1-L1",
                                 client_mutation_id="history", payload={"field_key": "split_amount", "new_value": "12.34"})
    assert "leaf_overrides_json" in targets_for(body)[0]["fields"]
    manual = projected(repeat)
    assert _merge_manual_projection_rows([replace(manual, split_amount=200)], [manual])[0].split_amount == 200


def test_partial_receipt_reaches_visible_refresh_terminal(qapp):
    from PyQt6.QtWidgets import QLabel

    from tests.test_source_status import StatusWindow

    window = StatusWindow()
    try:
        window.lbl_excel_status = QLabel(window)
        window.refresh_active = lambda: False
        window.restore_after_refresh = lambda: None
        window.refresh_failures = []
        window.refresh_successes = []
        window.refresh_results = {"speed_lark": ("retained", {})}
        window._source_import_receipts_by_source = {"speed_lark": {
            "business_changed": True, "rows_imported": 7,
            "source_conflicts": [{"request_no": "a", "reason": "source_version_ambiguous"}],
            "queued_jobs": [{"status": "queued"}],
        }}
        window.finish_combined_refresh_if_ready()
        assert window._v2_refresh_overall_ui_state["kind"] == "receipts"
        assert "7" in window.lbl_excel_status.toolTip()
        assert "source_version_ambiguous" in window.lbl_excel_status.toolTip()
        assert window.refresh_failures == []
    finally:
        window.close()


@pytest.mark.parametrize("tamper", ["keys", "fields", "value_field", "revision"])
def test_legacy_history_compatibility_does_not_relax_guards(tamper):
    from copy import deepcopy

    from business_api.edit_history_effects import check_effect_guards, history_targets, targets_for
    from business_api.repository import MutationRejected

    body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="1-L1",
        field_key="split_amount", client_mutation_id="legacy-guard", payload={"field_key": "split_amount", "new_value": "1"})
    expected = targets_for(body)
    legacy = deepcopy(expected)
    legacy[0]["fields"].remove("leaf_overrides_json")
    effect = {"target": legacy[0], "before": {"split_amount": "1"}, "guard_revision": 2, "related": []}
    assert history_targets(body, expected, [effect]) == legacy
    if tamper == "revision":
        current = [{"target": legacy[0], "state": effect["before"], "revision": 3, "related": []}]
        with pytest.raises(MutationRejected):
            check_effect_guards(current, [effect], side="before")
    else:
        if tamper == "keys":
            effect["target"]["keys"]["row_id"] = "other-row"
        elif tamper == "fields":
            effect["target"]["fields"].remove("split_amount")
        else:
            effect["target"]["value_field"] = "remark"
        with pytest.raises(MutationRejected):
            history_targets(body, expected, [effect])
