from __future__ import annotations

import threading
import time

import pytest

from costflow.db import SettingsDAO
from costflow.services import business_api_read_models as read_models
from costflow.services.business_api_read_models import AnalysisProjectionReadResult
from costflow.services.i18n import t
from costflow.views.grid_columns import ViewMode


def _wait_until(qapp, predicate, timeout: float = 3) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    qapp.processEvents()
    return bool(predicate())


def _row(view_key: str) -> dict:
    if view_key == "cost_code":
        return {
            "row_key": "scope:01-00-0010",
            "section": "confirmed",
            "group_key": "01-00-0010",
            "values": {
                "row_kind": "header",
                "parent_row_key": "",
                "cost_code_level": 3,
                "is_group": True,
                "merge_group": "cc-01-00-0010",
                "scope_cost_code": "01-00-0010",
                "cc_code": "01-00-0010",
                "subject_dynamic_cost": "30.00",
                "footer_own": {"subject_dynamic_cost": 30.0},
                "flow_count": 2,
                "split_amount": "30.00",
                "flow_cost_codes": "01-00-0010 | 01-00-0011",
            },
        }
    if view_key == "fee_category":
        return {
            "row_key": "fee:Material",
            "section": "confirmed",
            "group_key": "Material",
            "values": {
                "row_kind": "header",
                "parent_row_key": "",
                "cost_code_level": 1,
                "is_group": True,
                "merge_group": "fee-Material",
                "fee_category": "Material",
                "fee_incurred_dynamic_cost": "45.00",
                "fee_unincurred_dynamic_cost": "",
                "fee_dynamic_cost": "",
                "fee_budget_overrun": "",
                "fee_budget_surplus": "",
                "footer_own": {"fee_incurred_dynamic_cost": 45.0},
                "flow_count": 3,
                "split_amount": "45.00",
            },
        }
    return {
        "row_key": "metrics:P-1",
        "section": "confirmed",
        "group_key": "P-1",
        "values": {
            "project_id": "P-1",
            "project_name": "Project One",
            "area": 120.0,
            "budget_amount": 1000.0,
            "dynamic_cost": 400.0,
            "budget_unit_metric": 8.33,
            "dynamic_unit_metric": 3.33,
        },
    }


def _result(view_key: str, source: str = "api_live") -> AnalysisProjectionReadResult:
    unavailable = source == read_models.API_UNAVAILABLE_SOURCE
    return AnalysisProjectionReadResult(
        rows=() if unavailable else (_row(view_key),),
        source=source,
        view_key=view_key,
        projection_revision="projection-7",
        component_revisions={"flow": 7},
        project_ids=("P-1",),
        generated_at="2026-07-11T12:00:00+00:00",
        canonical_hashes=("page-hash-7",),
        aggregate_hash="aggregate-hash-7",
        etag='"page-hash-7"',
        stale=source == "api_cache_stale",
        diagnostic="network offline" if unavailable else "",
    )


def _forbid_local_analysis(monkeypatch, window) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("cloud analysis UI entry reached local analysis runtime")

    monkeypatch.setattr("costflow.views.presenter.build_rows", forbidden)
    monkeypatch.setattr("costflow.db.FlowTransactionDAO.all_rows", forbidden)
    monkeypatch.setattr("costflow.split_engine.SplitEngine.auto_split", forbidden)
    monkeypatch.setattr(
        "costflow.services.project_views.CostSummaryPresenter.build_view",
        forbidden,
    )
    monkeypatch.setattr("costflow.services.sync_engine.SyncEngine.__init__", forbidden)
    monkeypatch.setattr(window, "_v2_load_metrics_view", forbidden)


@pytest.mark.parametrize(
    ("action_id", "mode", "view_key", "expected_cells"),
    [
        (
            "view.cost_code",
            ViewMode.COST_CODE,
            "cost_code",
            {"cc_code": "01-00-0010", "subject_dynamic_cost": "30.00"},
        ),
        (
            "view.fee_category",
            ViewMode.FEE_CATEGORY,
            "fee_category",
            {
                "fee_category": "Material",
                "fee_incurred_dynamic_cost": "45.00",
                "fee_dynamic_cost": "",
            },
        ),
        (
            "view.metrics",
            ViewMode.METRICS,
            "metrics",
            {
                # This projection is project-scoped and carries no Cost Code
                # identity.  Project fields must not masquerade as code fields.
                "metric_cc_code": "",
                "metric_cc_desc": "",
                "metric_budget_amount": "1,000.00",
                "metric_dynamic_cost": "400.00",
            },
        ),
    ],
)
def test_normal_cloud_analysis_actions_load_off_thread_and_repaint_without_local_fallback(
    main_window,
    monkeypatch,
    qapp,
    action_id,
    mode,
    view_key,
    expected_cells,
) -> None:
    window = main_window
    SettingsDAO(window._costflow_db).set(
        read_models.SETTING_BUSINESS_API_READ_MODELS,
        "1",
    )
    window.excel_path = "business-api://source-transactions"
    if mode == ViewMode.METRICS:
        window._v2_metrics_scope_pids = {"P-1"}
    calls = []
    ui_thread = threading.get_ident()

    def load(_db, _cloud, **kwargs):
        calls.append((threading.get_ident(), dict(kwargs)))
        return _result(view_key)

    monkeypatch.setattr(read_models, "load_analysis_projection_for_desktop", load)
    _forbid_local_analysis(monkeypatch, window)

    window._v2_on_toolbar_action(action_id, {})

    assert _wait_until(
        qapp,
        lambda: getattr(window, "_business_api_analysis_projection_state", "") == "api_live",
    )
    worker = window._business_api_analysis_projection_worker
    assert _wait_until(qapp, lambda: worker is None or worker.isFinished())
    assert calls == [
        (
            calls[0][0],
            {
                "view_key": view_key,
                "project_ids": ("P-1",) if mode == ViewMode.METRICS else (),
                "read_models_enabled": True,
            },
        )
    ]
    assert calls[0][0] != ui_thread
    assert window._v2_view_mode == mode
    assert window._v2_center_stack.currentWidget() is window._v2_dyn_grid
    rows = window._v2_dyn_grid.grid_model().rows()
    assert len(rows) == 1
    assert rows[0].raw_cells["analysis_projection_view_key"] == view_key
    assert rows[0].raw_cells["group_key"] == _row(view_key)["group_key"]
    assert rows[0].readonly_override
    for key, value in expected_cells.items():
        assert rows[0].cells[key] == value


@pytest.mark.parametrize(
    ("source", "expected_state", "expected_text_key", "expect_rows"),
    [
        ("api_cache", "api_cache", "status.cloud.analysis_cache", True),
        (
            "api_cache_stale",
            read_models.API_UNAVAILABLE_SOURCE,
            "status.cloud.analysis_unavailable",
            False,
        ),
        (
            read_models.API_UNAVAILABLE_SOURCE,
            read_models.API_UNAVAILABLE_SOURCE,
            "status.cloud.analysis_unavailable",
            False,
        ),
    ],
)
def test_cloud_analysis_ui_states_are_explicit_and_never_fall_back_locally(
    main_window,
    monkeypatch,
    qapp,
    source,
    expected_state,
    expected_text_key,
    expect_rows,
) -> None:
    window = main_window
    SettingsDAO(window._costflow_db).set(
        read_models.SETTING_BUSINESS_API_READ_MODELS,
        "1",
    )
    window.excel_path = "business-api://source-transactions"
    monkeypatch.setattr(
        read_models,
        "load_analysis_projection_for_desktop",
        lambda _db, _cloud, **_kwargs: _result("cost_code", source),
    )
    _forbid_local_analysis(monkeypatch, window)

    window._v2_on_toolbar_action("view.cost_code", {})

    assert _wait_until(
        qapp,
        lambda: getattr(window, "_business_api_analysis_projection_state", "") == expected_state,
    )
    rows = window._v2_dyn_grid.grid_model().rows()
    assert bool(rows) is expect_rows
    expected_text = t(expected_text_key)
    if "{count" in expected_text:
        expected_text = expected_text.format(count=len(rows))
    assert window.lbl_table_hint.text() == expected_text
    assert "local" not in " ".join(row.row_id for row in rows).casefold()
