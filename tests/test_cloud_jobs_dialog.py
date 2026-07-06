from __future__ import annotations

from costflow.services.business_api_client import BusinessApiUnavailable
from costflow.services.i18n import set_language
from costflow.views.cloud_jobs_dialog import CloudJobsDialog


def test_cloud_jobs_dialog_refreshes_rows_loads_detail_and_filters_source_scope(qtbot) -> None:
    seen = []
    items = [
        {
            "job_id": "job-1",
            "job_type": "recalculate_project_rollups",
            "status": "queued",
            "cache_scopes": ["project"],
            "diagnostics_id": "diag-1",
            "created_at": "2026-07-05T00:00:00+00:00",
            "source_key": "scope.dynamic_cost",
            "source_batch_id": "batch-1",
            "rows_imported": 2,
        },
        {
            "job_id": "job-2",
            "job_type": "recalculate_contract_rollups",
            "status": "failed",
            "cache_scopes": ["contract", "project"],
            "diagnostics_id": "diag-2",
            "created_at": "2026-07-05T00:01:00+00:00",
            "source_key": "",
            "source_batch_id": "",
            "rows_imported": 0,
        },
    ]

    class _Client:
        def list_jobs(
            self,
            *,
            limit=50,
            offset=0,
            status="",
            job_type="",
            source_key="",
            source_batch_id="",
        ):
            seen.append(("list", limit, offset, status, job_type, source_key, source_batch_id))
            filtered = list(items)
            if source_key:
                filtered = [item for item in filtered if item["source_key"] == source_key]
            if source_batch_id:
                filtered = [item for item in filtered if item["source_batch_id"] == source_batch_id]
            return {"items": filtered}

        def read_job(self, job_id: str):
            seen.append(("read", job_id))
            return {
                "job_id": job_id,
                "job_type": (
                    "recalculate_contract_rollups"
                    if job_id == "job-2"
                    else "recalculate_project_rollups"
                ),
                "status": "failed" if job_id == "job-2" else "queued",
                "diagnostics_id": "diag-2" if job_id == "job-2" else "diag-1",
                "cache_scopes": (["contract", "project"] if job_id == "job-2" else ["project"]),
                "source_key": "" if job_id == "job-2" else "scope.dynamic_cost",
                "source_batch_id": "" if job_id == "job-2" else "batch-1",
                "source_detail": "" if job_id == "job-2" else "dynamic.xlsx",
                "rows_imported": 0 if job_id == "job-2" else 2,
                "rows_skipped": 0 if job_id == "job-2" else 1,
                "created_at": "2026-07-05T00:01:00+00:00",
            }

    set_language("en")
    try:
        dlg = CloudJobsDialog(None, client=_Client())
        qtbot.addWidget(dlg)
        dlg._timer.stop()

        assert dlg.windowTitle() == "Cloud Jobs"
        assert dlg.btn_refresh.text() == "Refresh"
        assert dlg.table.rowCount() == 2
        assert "Total 2" in dlg.lbl_status.text()
        assert '"job_id": "job-1"' in dlg.detail.toPlainText()
        assert dlg.table.item(0, 3).text() == "scope.dynamic_cost"
        assert dlg.table.item(0, 4).text() == "batch-1"
        assert dlg.table.item(0, 5).text() == "2"

        dlg.table.selectRow(1)
        dlg._load_selected_detail()
        assert '"job_id": "job-2"' in dlg.detail.toPlainText()

        dlg.input_source_key.setText("scope.dynamic_cost")
        dlg.input_source_batch_id.setText("batch-1")
        dlg.refresh()

        assert dlg.table.rowCount() == 1
        assert "source=scope.dynamic_cost" in dlg.lbl_status.text()
        assert "batch=batch-1" in dlg.lbl_status.text()
        assert seen[0][0] == "list"
        assert ("read", "job-1") in seen
        assert ("read", "job-2") in seen
        assert ("list", 100, 0, "", "", "scope.dynamic_cost", "batch-1") in seen
    finally:
        set_language("zh")


def test_cloud_jobs_dialog_surfaces_api_errors(qtbot) -> None:
    class _Client:
        def list_jobs(
            self,
            *,
            limit=50,
            offset=0,
            status="",
            job_type="",
            source_key="",
            source_batch_id="",
        ):
            raise BusinessApiUnavailable("business api unavailable")

    set_language("en")
    try:
        dlg = CloudJobsDialog(None, client=_Client())
        qtbot.addWidget(dlg)
        dlg._timer.stop()

        assert dlg.table.rowCount() == 0
        assert "business api unavailable" in dlg.lbl_status.text()
        assert "business api unavailable" in dlg.detail.toPlainText()
    finally:
        set_language("zh")
