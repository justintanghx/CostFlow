"""Project Info identities remain searchable independently of budget publication."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication

from costflow.services.project_directory import budget_directory_rows, current_project_directory
from costflow.views.budget_workbook import (
    _PID_ROLE,
    BudgetSummaryWidget,
    ProjectBudgetWorkbookWidget,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def directory():
    return {
        "opaque-6146": {"project_number": "S0038", "project_name": "6146 Mancuso St Lot 1",
                        "project_type": "Community", "cost_owner": "Owner", "building_area": 200},
        "no-budget": {"project_number": "S9999", "project_name": "Unbudgeted project"},
    }


def payload(*, include_current=True):
    version = {"project_id": "opaque-6146", "version_id": "v1", "is_current": 1,
               "budget_amount": 1323930.48, "authoritative_budget_amount": 1323930.48}
    return {"schema_version": "project_budget_widget.v1", "project_id": "__org__",
            "project_ids": ["opaque-6146"], "versions": [version] if include_current else [],
            "tabs": [{"project_id": "opaque-6146", "tab_alias": "Older manual tab label"}],
            "current_version_id": "", "current_version": None,
            "current_versions": [version] if include_current else [], "summary": {"budget_amount": 1323930.48}}


def test_directory_drives_rows_before_budget_version_exists(directory):
    rows = budget_directory_rows(payload(include_current=False), directory)
    assert [r["project_id"] for r in rows] == ["opaque-6146", "no-budget"]
    assert rows[0]["project_number"] == "S0038" and rows[0]["project_name"] == "6146 Mancuso St Lot 1"
    assert rows[0]["current_version"] is None and not rows[0]["has_history"]


def test_join_retains_exact_source_money_and_input_identity(directory):
    original = payload()
    before = deepcopy(original)
    rows = budget_directory_rows(original, directory)
    assert rows[0]["project_id"] == "opaque-6146"
    assert rows[0]["current_version"]["budget_amount"] == 1323930.48
    assert original == before
    rows[0]["current_version"]["budget_amount"] = 0
    assert original == before


def test_missing_master_labels_do_not_become_another_project_identity():
    rows = budget_directory_rows(payload(), {"opaque-6146": {"project_number": "", "project_name": ""}})
    assert rows[0]["project_id"] == "opaque-6146"
    assert rows[0]["project_number"] == rows[0]["project_name"] == ""


def test_historical_project_is_retained_without_becoming_a_new_master(directory):
    data = payload()
    historical = {"project_id": "retired-id", "version_id": "old", "is_current": 0, "budget_amount": 123}
    data["versions"].append(historical)
    rows = budget_directory_rows(data, directory)
    row = next(r for r in rows if r["project_id"] == "retired-id")
    assert row["outside_directory"] and row["has_history"] and row["current_version"] is None
    assert "retired-id" not in directory and data["versions"][-1] == historical


@pytest.mark.parametrize("key,value", [("_v2_cloud_account_id", "other"),
                                      ("_v2_cloud_org_id", "other"),
                                      ("_v2_cloud_transport_epoch", 2),
                                      ("_nav_cloud_project_catalog_revision", ""),
                                      ("_v2_cloud_session_loss_applied", True)])
def test_directory_requires_current_identity_context(directory, key, value):
    owner = SimpleNamespace(_v2_cloud_account_id="account", _v2_cloud_org_id="org",
                            _v2_cloud_transport_epoch=1,
                            _v2_cloud_project_owner_context=("account", "org", 1),
                            _nav_cloud_project_catalog_revision="r1", _nav_cloud_project_catalog=directory)
    assert current_project_directory(owner) == directory
    setattr(owner, key, value)
    assert current_project_directory(owner) is None


def test_verified_empty_directory_is_distinct_from_unavailable():
    owner = SimpleNamespace(_v2_cloud_account_id="a", _v2_cloud_org_id="o", _v2_cloud_transport_epoch=1,
                            _v2_cloud_project_owner_context=("a", "o", 1),
                            _nav_cloud_project_catalog_revision="r1", _nav_cloud_project_catalog={})
    assert current_project_directory(owner) == {}


def test_real_search_matches_project_name_number_and_keeps_opaque_action_id(app, directory):
    widget = BudgetSummaryWidget(autoload=False)
    try:
        widget.load_authoritative(payload(), project_directory=directory)
        for search in ("6146", "S0038"):
            widget._search.setText(search)
            assert widget.proxy.rowCount() == 1
            index = widget.proxy.mapToSource(widget.proxy.index(0, 1))
            assert widget.src.item(index.row(), 1).data(_PID_ROLE) == "opaque-6146"
            assert widget.src.item(index.row(), 7).text() == "1,323,930.48"
        widget._search.setText("Unbudgeted")
        assert widget.proxy.rowCount() == 1
        index = widget.proxy.mapToSource(widget.proxy.index(0, 1))
        assert widget.src.item(index.row(), 7).text() == ""
        assert widget.src.item(index.row(), 8).data(_PID_ROLE) is None
    finally:
        widget.deleteLater()


def test_waiting_snapshot_still_shows_searchable_project_without_fabricated_zero(app, directory):
    widget = BudgetSummaryWidget(autoload=False)
    try:
        widget.load_authoritative(payload(include_current=False), project_directory=directory)
        widget._search.setText("6146")
        assert widget.proxy.rowCount() == 1
        assert widget.src.item(0, 7).text() == ""
        assert not widget.src.item(0, 8).data(_PID_ROLE)
    finally:
        widget.deleteLater()


def test_cold_directory_arrival_populates_search_without_replacing_budget(app, directory):
    workbook = ProjectBudgetWorkbookWidget(autoload=False)
    data = payload(include_current=False)
    before = deepcopy(data)
    try:
        workbook.load_authoritative(data, action_descriptors={}, submit_action=lambda *_: None,
                                    project_directory=None, directory_revision="",
                                    directory_context=("a", "o", 1))
        workbook.set_project_directory(directory, "r1", context=("a", "o", 1))
        summary = workbook.tabs.widget(0)
        summary._search.setText("6146")
        assert summary.proxy.rowCount() == 1
        assert workbook._authoritative_payload == before
    finally:
        workbook.deleteLater()


def test_workbook_directory_updates_labels_not_financial_versions_or_descriptors(app, directory):
    workbook = ProjectBudgetWorkbookWidget(autoload=False)
    data = payload()
    before = deepcopy(data)
    try:
        workbook.load_authoritative(data, action_descriptors={}, submit_action=lambda *_: None,
                                    project_directory=directory, directory_revision="r1",
                                    directory_context=("a", "o", 1))
        assert workbook.tabs.tabToolTip(1) == "6146 Mancuso St Lot 1"
        assert workbook._authoritative_payload["tabs"] == before["tabs"]
        assert workbook._authoritative_payload["versions"] == before["versions"]
        assert workbook._authoritative_actions == {}
        renamed = deepcopy(directory)
        renamed["opaque-6146"]["project_name"] = "6146 corrected authoritative name"
        workbook.set_project_directory(renamed, "r2", context=("other", "o", 1))
        assert workbook.tabs.tabToolTip(1) == "6146 Mancuso St Lot 1"
        workbook.set_project_directory(renamed, "r2", context=("a", "o", 1))
        assert workbook.tabs.tabToolTip(1) == "6146 corrected authoritative name"
        assert workbook._authoritative_payload["versions"] == before["versions"]
        assert data == before
    finally:
        workbook.deleteLater()


def test_project_scope_does_not_expand_to_other_directory_projects(app, directory):
    workbook = ProjectBudgetWorkbookWidget(autoload=False)
    try:
        workbook.load_authoritative(payload(), action_descriptors={}, submit_action=lambda *_: None,
                                    project_directory=directory, directory_revision="r1",
                                    directory_project_ids=("opaque-6146",))
        summary = workbook.tabs.widget(0)
        assert summary.src.rowCount() == 1
        assert summary.src.item(0, 1).data(_PID_ROLE) == "opaque-6146"
    finally:
        workbook.deleteLater()
