from copy import deepcopy

import pytest

from business_api.models import UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.runtime_snapshots import normalize_runtime_snapshot
from costflow.services.project_views import PresentedRow, PresentedView
from costflow.views.presenter import build_cost_summary_rows


def native_summary():
    original = {
        "summary_project_id": "opaque-uuid",
        "summary_project_name": "Old snapshot name",
        "summary_project_type": "Spec",
        "summary_cost_owner": "Owner",
        "summary_latest_progress": "",
        "summary_area_type": "building_area",
        "summary_budget_amount": 100,
        "summary_dynamic_cost": 80,
    }
    persisted = deepcopy(original)
    provider = PostgresReadModelProvider("unused", query_runner=lambda *_: [])
    provider._project_rollup_snapshot = lambda: {
        "output_revision": 7,
        "rows": [{"project_id": "opaque-uuid", "values": persisted}],
        "content_hash": "financial-hash",
        "generated_at": "2026-11-05T00:00:00Z",
    }
    queries = []

    def fetch(query, params):
        queries.append((query, params))
        return [
            {
                "project_id": "opaque-uuid",
                "revision": 9,
                "project_type": "Spec",
                "cost_owner": "Owner",
                "display_project_uid": "opaque-uuid",
                "display_project_number": "S0038",
                "display_project_name": "Current Project Info name",
            }
        ]

    provider._fetchall = fetch
    provider._custom_columns = lambda *_a, **_k: []
    provider._custom_cell_values = lambda *_a, **_k: {}
    provider._revision_map = lambda *_a, **_k: {}
    provider._hidden_columns = lambda *_a: []
    result = provider.cost_summary(
        user=UserContext(
            user_id="alice",
            role="editor",
            display_name="Alice",
            project_ids=["opaque-uuid"],
        )
    )
    assert persisted == original, (
        "display overlays must not mutate the persisted financial authority"
    )
    return result


def test_current_master_number_and_name_overlay_keeps_financial_identity():
    result = native_summary()
    row = result["rows"][0]
    values = row["values"]
    assert row["row_key"] == "opaque-uuid" and row["profile_revision"] == 9
    assert values["summary_project_id"] == "opaque-uuid"
    assert values["summary_project_number"] == "S0038"
    assert values["summary_project_name"] == "Current Project Info name"
    assert (
        values["summary_budget_amount"] == 100 and values["summary_dynamic_cost"] == 80
    )
    assert (
        result["projection_revision"] == "cost_summary:7"
        and result["content_hash"] == "financial-hash"
    )
    wire = normalize_runtime_snapshot("cost_summary", result)
    row = wire["rows"][0]
    assert row["values"]["summary_project_number"] == "S0038"
    assert row["row_key"] == "opaque-uuid" and row["entity_id"] == "opaque-uuid"
    assert "summary_project_number" not in row["editable_fields"]
    from costflow.services.business_api_read_models import _presented_view_from_payload

    display = build_cost_summary_rows(
        None, presented_view=_presented_view_from_payload(wire)
    )[0]
    assert display.cells["summary_project_id"] == "S0038"
    assert display.cells["summary_project_name"] == "Current Project Info name"
    assert display.raw_cells["project_id"] == "opaque-uuid"
    assert all(
        m["entity_id"] == "opaque-uuid"
        or m["payload"].get("project_id") == "opaque-uuid"
        for m in row["field_mutations"].values()
    )


def test_grid_displays_and_sorts_number_without_rebinding_identity():
    rows = (
        PresentedRow(
            "uuid-a",
            "confirmed",
            {
                "summary_project_id": "uuid-a",
                "summary_project_number": "S0038",
                "summary_project_name": "Project 38",
            },
        ),
        PresentedRow(
            "uuid-z",
            "confirmed",
            {
                "summary_project_id": "uuid-z",
                "summary_project_number": "S0002",
                "summary_project_name": "Project 2",
            },
        ),
    )
    result = build_cost_summary_rows(
        None, presented_view=PresentedView("cost_summary", rows)
    )
    assert [r.cells["summary_project_id"] for r in result] == ["S0002", "S0038"]
    assert [r.row_id for r in result] == ["summary-uuid-z", "summary-uuid-a"]
    assert result[0].raw_cells["project_id"] == "uuid-z"
    assert result[0].raw_cells["summary_project_id"] == "uuid-z"
    assert result[0].raw_cells["row_key"] == "uuid-z"
    assert "summary_project_id" not in result[0].editable_override


@pytest.mark.parametrize(
    "values,expected",
    [
        ({"summary_project_id": "legacy-id"}, "legacy-id"),
        ({"summary_project_id": "opaque-uuid", "summary_project_number": ""}, ""),
        ({"summary_project_id": "opaque-uuid", "summary_project_number": None}, ""),
    ],
)
def test_missing_old_wire_field_is_compatible_and_known_empty_does_not_invent_number(
    values, expected
):
    row = build_cost_summary_rows(
        None,
        presented_view=PresentedView(
            "cost_summary", (PresentedRow("stable", "confirmed", values),)
        ),
    )[0]
    assert row.cells["summary_project_id"] == expected
    assert row.raw_cells["project_id"] == values["summary_project_id"]


def test_actual_cloud_grid_uses_display_number_and_preserves_edit_metadata(
    loaded_window, qapp
):
    from costflow.services.cloud_runtime import MutationCommand
    from costflow.views.grid_columns import ViewMode
    from tests.test_cloud_view_authority import (
        _Envelope,
        _hash,
        _Manifest,
        _payload,
        _row,
        _Runtime,
        _Scope,
        _wait_until,
    )

    scope = _Scope("acct", "org", "__org__", "cost_summary")
    payload = _payload(
        scope,
        rows=[
            _row(
                uid,
                entity_type="project_profile",
                entity_id=uid,
                values={
                    "summary_project_id": uid,
                    "summary_project_number": number,
                    "summary_project_name": name,
                    "summary_cost_owner": "Owner",
                    "summary_project_type": "Spec",
                },
            )
            for uid, number, name in [
                ("uuid-a", "S0038", "Project 38"),
                ("uuid-z", "S0002", "Project 2"),
            ]
        ],
    )
    runtime = _Runtime(
        {"cost_summary": _Envelope(_Manifest(scope, "r1", _hash(payload), 7), payload)}
    )
    window = loaded_window
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="__org__",
        authorized_project_ids=("uuid-a", "uuid-z"),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.COST_SUMMARY
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None), (
        window.lbl_table_hint.text()
    )
    rows = window._v2_dyn_grid.grid_model().rows()
    assert [row.cells["summary_project_id"] for row in rows] == ["S0002", "S0038"]
    assert [row.row_id for row in rows] == ["uuid-z", "uuid-a"]
    assert rows[0].raw_cells["summary_project_id"] == "uuid-z"
    assert window._v2_cloud_row_metadata["uuid-z"]["entity_id"] == "uuid-z"
    assert runtime.mutations == []
