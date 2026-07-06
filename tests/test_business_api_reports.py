from __future__ import annotations

from costflow.db import SettingsDAO, open_db
from costflow.services import business_api_reports
from costflow.services.business_api_read_models import SETTING_BUSINESS_API_READ_MODELS


def test_collect_report_source_snapshot_versions_uses_snapshot_meta() -> None:
    report = {
        "projects": [
            {
                "snapshot": {"project_id": "project-1"},
                "snapshot_meta": {
                    "current_snapshot_id": "snap-current",
                    "previous_snapshot_id": "snap-prev",
                    "budget_version_id": "budget-a",
                    "budget_version_override_id": "budget-b",
                },
            }
        ]
    }

    versions = business_api_reports.collect_report_source_snapshot_versions(report)

    assert versions == {
        "cost_snapshot:project-1:current": "snap-current",
        "cost_snapshot:project-1:previous": "snap-prev",
        "budget_version:project-1:captured": "budget-a",
        "budget_version:project-1:override": "budget-b",
    }


def test_push_report_snapshot_to_business_api_builds_request(tmp_path, monkeypatch) -> None:
    db = open_db(str(tmp_path / "costflow.db"))
    SettingsDAO(db).set(SETTING_BUSINESS_API_READ_MODELS, "1")

    seen: dict[str, object] = {}

    class FakeClient:
        def is_available(self) -> bool:
            return True

        def generate_report_snapshot(self, payload):
            seen["payload"] = payload
            return {
                "report_id": "report-1",
                "report_type": "dynamic",
                "title": payload["title"],
                "snapshot_version": "report_snapshot:abc",
                "generated_at": "2026-07-05 10:30",
                "generated_by": "Tester",
                "scope_type": payload["scope_type"],
                "scope_key": payload["scope_key"],
                "project_ids": payload["project_ids"],
                "source_snapshot_versions": payload["source_snapshot_versions"],
                "payload": payload["payload"],
            }

    monkeypatch.setattr(
        business_api_reports,
        "build_business_api_client_from_cloud",
        lambda db, cloud: FakeClient(),
    )

    result = business_api_reports.push_report_snapshot_to_business_api(
        db,
        None,
        report_type="dynamic",
        title="Dynamic Report",
        project_ids=["project-1"],
        report={
            "title": "Dynamic Report",
            "generated_at": "2026-07-05 10:30",
            "projects": [
                {
                    "snapshot": {"project_id": "project-1"},
                    "snapshot_meta": {"current_snapshot_id": "snap-current"},
                }
            ],
        },
    )

    assert result is not None
    assert result.report_id == "report-1"
    assert result.snapshot_version == "report_snapshot:abc"
    assert result.payload["report_snapshot_meta"]["report_id"] == "report-1"
    assert seen["payload"] == {
        "report_type": "dynamic",
        "title": "Dynamic Report",
        "scope_type": "project",
        "scope_key": "project-1",
        "project_ids": ["project-1"],
        "generated_at": "2026-07-05 10:30",
        "source_snapshot_versions": {"cost_snapshot:project-1:current": "snap-current"},
        "payload": {
            "title": "Dynamic Report",
            "generated_at": "2026-07-05 10:30",
            "projects": [
                {
                    "snapshot": {"project_id": "project-1"},
                    "snapshot_meta": {"current_snapshot_id": "snap-current"},
                }
            ],
        },
    }


def test_load_report_snapshot_from_business_api_reads_payload(tmp_path, monkeypatch) -> None:
    db = open_db(str(tmp_path / "costflow.db"))
    SettingsDAO(db).set(SETTING_BUSINESS_API_READ_MODELS, "1")

    class FakeClient:
        def is_available(self) -> bool:
            return True

        def read_report_snapshot(self, report_id: str):
            assert report_id == "report-1"
            return {
                "report_id": "report-1",
                "report_type": "post_eval",
                "title": "Post Report",
                "snapshot_version": "report_snapshot:def",
                "generated_at": "2026-07-05 11:00",
                "generated_by": "Tester",
                "scope_type": "project",
                "scope_key": "project-1",
                "project_ids": ["project-1"],
                "source_snapshot_versions": {"cost_snapshot:project-1:current": "snap-current"},
                "payload": {"title": "Post Report"},
            }

    monkeypatch.setattr(
        business_api_reports,
        "build_business_api_client_from_cloud",
        lambda db, cloud: FakeClient(),
    )

    result = business_api_reports.load_report_snapshot_from_business_api(
        db,
        None,
        report_id="report-1",
    )

    assert result is not None
    assert result.report_type == "post_eval"
    assert result.payload["title"] == "Post Report"
    assert result.payload["report_snapshot_meta"]["snapshot_version"] == "report_snapshot:def"


def test_load_report_snapshot_history_from_business_api_reads_list(tmp_path, monkeypatch) -> None:
    db = open_db(str(tmp_path / "costflow.db"))
    SettingsDAO(db).set(SETTING_BUSINESS_API_READ_MODELS, "1")

    class FakeClient:
        def is_available(self) -> bool:
            return True

        def list_report_snapshots(self, **kwargs):
            assert kwargs["report_type"] == "dynamic"
            assert kwargs["project_ids"] == ("project-1",)
            return {
                "items": [
                    {
                        "report_id": "report-1",
                        "report_type": "dynamic",
                        "title": "Dynamic Report",
                        "snapshot_version": "report_snapshot:abc",
                        "generated_at": "2026-07-05 10:30",
                        "generated_by": "Tester",
                        "scope_type": "project",
                        "scope_key": "project-1",
                        "project_ids": ["project-1"],
                        "source_snapshot_versions": {
                            "cost_snapshot:project-1:current": "snap-current"
                        },
                    }
                ],
                "limit": 25,
                "offset": 0,
                "has_more": False,
            }

    monkeypatch.setattr(
        business_api_reports,
        "build_business_api_client_from_cloud",
        lambda db, cloud: FakeClient(),
    )

    result = business_api_reports.load_report_snapshot_history_from_business_api(
        db,
        None,
        report_type="dynamic",
        project_ids=["project-1"],
        limit=25,
    )

    assert result is not None
    assert result.items[0].report_id == "report-1"
    assert result.items[0].snapshot_version == "report_snapshot:abc"
    assert result.limit == 25
    assert result.has_more is False
