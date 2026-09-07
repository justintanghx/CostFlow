"""Payment facts stay sparse on the wire while the desktop matrix stays complete."""

import json
from copy import deepcopy
from datetime import date
from types import SimpleNamespace

from PyQt6.QtWidgets import QStackedWidget

from business_api import widget_projections
from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.views.payment_widget import PaymentViewWidget
from tests.test_business_api_widget_projections import _fetchall


def test_widget_period_values_scale_with_sourced_combinations():
    events = [("p1", f"01-01-{code:04}", paid, 1.0)
              for code in range(84) for paid in (date(2023, 1, 2), date(2026, 12, 31))]
    events[0] = (*events[0][:3], 0.0)
    events.append((*events[-1][:3], -1.0))
    timelines = widget_projections._timelines_by_granularity(events)
    dense = deepcopy(timelines)
    dense_counts = {"month": 4032, "week": 17556, "half_month": 8064, "quarter": 1344}
    for granularity, projects in timelines.items():
        timeline = projects["p1"]
        assert sum(map(len, timeline["by_code"].values())) == 168
        assert sum(value == 0 for values in timeline["by_code"].values()
                   for value in values.values()) == 2
        assert sum(timeline["code_total"].values()) == 166
        expanded = dense[granularity]["p1"]
        expanded["by_code"] = {code: {period: values.get(period, 0.0)
                                     for period in expanded["months"]}
                               for code, values in expanded["by_code"].items()}
        assert sum(map(len, expanded["by_code"].values())) == dense_counts[granularity]
    assert len(json.dumps(timelines)) < len(json.dumps(dense)) * .12


def _visible_exports(payload, qapp):
    stack = QStackedWidget()
    widget = PaymentViewWidget()
    stack.addWidget(widget)
    failures = []
    window = SimpleNamespace(_v2_payment_widget=widget, _v2_center_stack=stack,
                             _v2_publish_cloud_candidate_error=lambda *args, **kwargs: failures.append(args))
    snapshot = SimpleNamespace(presentation={"widget_payload": payload})
    exports = {}
    try:
        for granularity in widget_projections.GRANULARITIES:
            widget._granularity_combo.setCurrentIndex(widget._granularity_combo.findData(granularity))
            assert CloudAuthorityMixin._v2_publish_cloud_payment(window, snapshot)
            qapp.processEvents()
            assert stack.currentWidget() is widget
            exports[granularity] = [([column.key for column in sheet.columns],
                                     [[cell.value for cell in row] for row in sheet.rows])
                                    for sheet in widget.export_sheets(language="en")]
        assert not failures
        return exports
    finally:
        stack.close()
        stack.deleteLater()
        qapp.processEvents()


def test_sparse_widget_real_publish_and_export_matches_complete_zero_matrix(qapp, monkeypatch):
    events = [("p1", "01-01-0010", date(2023, 1, 2), 0),
              ("p1", "01-01-0010", date(2026, 12, 31), 10),
              ("p1", "01-01-0020", date(2024, 7, 1), 5),
              ("p1", "01-01-0020", date(2024, 7, 2), -5)]
    monkeypatch.setattr(widget_projections, "_dynamic_events", lambda *args, **kwargs: events)
    payload = widget_projections.payment_widget_payload(_fetchall, org_id="local", project_ids=("p1",))
    # Include dictionary-only, zero and net-zero leaves in the rendered hierarchy.
    payload["all_codes"] = ["01", "01-01", "01-01-0010", "01-01-0020", "01-01-0030"]
    payload["combined_by_code"] = {code: f"{code} Work" for code in payload["all_codes"]}
    dense = deepcopy(payload)
    for timeline in dense["timelines_by_granularity"].values():
        timeline["by_code"] = {code: {period: values.get(period, 0.0)
                                     for period in timeline["months"]}
                               for code, values in timeline["by_code"].items()}
    dense["timelines"] = dense["timelines_by_granularity"]["month"]
    actual = _visible_exports(payload, qapp)
    assert actual == _visible_exports(dense, qapp)
    columns, rows = actual["month"][0]
    assert len([key for key in columns if key.startswith("pay_m_")]) == 48
    code_column = columns.index("pay_code")
    assert all(any(code in str(row[code_column]) for row in rows)
               for code in ("01-01-0010", "01-01-0020", "01-01-0030"))


def test_prepared_payment_financials_do_not_read_previous_published_generation():
    from business_api.project_rollup_jobs import COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
    prepared = [{"project_id": "p1", "output_revision": 8, "values": {
        "financial_authority_profile": "calculation_2_2_0_p1",
        "financial_by_cost_code_schema_version": COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION,
        "summary_budget_amount": 100, "summary_incurred_cost": 45,
        "financial_by_cost_code": [{"cost_code": "01-100", "own_budget_amount": 100,
                                   "own_incurred_amount": 45, "dynamic_amount": 100}]}}]
    def fetchall(sql, params):
        assert "business_project_rollup_rows" not in sql, "publication must not mix old payment financials with new facts"
        return _fetchall(sql, params)
    payload = widget_projections.payment_fact_payload(fetchall, org_id="local", project_ids=("p1",),
                                                     prepared_financial_rows=prepared)
    assert payload["context"]["incurred_total_by_project"]["p1"] == 45
    assert payload["context"]["budget_total_by_project"]["p1"] == 100
    assert payload["context"]["amounts_by_project"]["p1"]["01-100"]["incurred"] == 45
