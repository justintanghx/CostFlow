from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from costflow.db import SettingsDAO
from costflow.schema import Record, record_id_for_key
from costflow.services import business_api_read_models as read_models
from costflow.services.i18n import t
from costflow.services.scoped_views import Scope


def _record(record_key: str, *, project: str = "") -> Record:
    values = {
        "request_no": f"REQ-{record_key}",
        "amount": "125.50",
        "desc_project_addr": project,
        "sw_project_addr": project,
        "desc_project": project,
    }
    return Record(
        record_id=record_id_for_key(record_key),
        excel_row=1,
        raw=dict(values),
        effective=dict(values),
        record_key=record_key,
    )


def _forbid_local_flow_authority(window, monkeypatch) -> list[str]:
    attempts: list[str] = []
    original_fetchall = window._costflow_db.fetchall

    def guarded_fetchall(sql, *args, **kwargs):
        if "flow_transactions" in str(sql).casefold():
            attempts.append("flow_transactions SQL")
            raise AssertionError("cloud controller reached local flow_transactions")
        return original_fetchall(sql, *args, **kwargs)

    def forbidden_dao(*_args, **_kwargs):
        attempts.append("FlowTransactionDAO")
        raise AssertionError("cloud controller reached local recognition DAO")

    monkeypatch.setattr(window._costflow_db, "fetchall", guarded_fetchall)
    monkeypatch.setattr("costflow.db.FlowTransactionDAO.__init__", forbidden_dao)
    return attempts


def _enable_cloud(window) -> None:
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")


def test_refresh_summary_hides_unvalidated_cloud_source_snapshot_without_local_sql(
    loaded_window, monkeypatch
) -> None:
    window = loaded_window
    _enable_cloud(window)
    attempts = _forbid_local_flow_authority(window, monkeypatch)
    window._business_api_source_runtime_state = "api_cache_stale"
    window._business_api_source_read_only = True
    window._costflow_records = [
        _record("existing", project="Existing Project"),
        _record("new-cloud", project="Cloud Project Alpha"),
    ]
    window._r13_keys_before = {"existing"}
    window.refresh_failures = []
    window.refresh_successes = ["Cloud source"]
    flashed: list[set[str]] = []
    monkeypatch.setattr(window, "refresh_active", lambda: False)
    monkeypatch.setattr(window, "restore_after_refresh", lambda: None)
    monkeypatch.setattr(window, "_v2_set_import_flash", lambda keys: flashed.append(set(keys)))

    window.finish_combined_refresh_if_ready()

    assert attempts == []
    assert flashed == []
    assert window._costflow_records == []
    assert window._business_api_source_runtime_state == "unavailable"
    assert window.lbl_excel_status.text() == t("ui.workbook.source_unavailable.status")
    assert window.lbl_excel_status.toolTip() == t("ui.workbook.source_unavailable.tooltip")


def test_scoped_workbench_entry_hides_stale_projection_without_local_authority(
    loaded_window, monkeypatch
) -> None:
    window = loaded_window
    _enable_cloud(window)
    attempts = _forbid_local_flow_authority(window, monkeypatch)
    record_key = "cloud-scoped-record"
    window._business_api_flow_projection_result = SimpleNamespace(
        detail_rows=(
            {
                "record_key": record_key,
                "recognized_project_id": "P-CLOUD",
                "amount": 125.5,
            },
        ),
        source="api_cache_stale",
        stale=True,
        diagnostic="offline cache",
    )
    window._business_api_flow_projection_state = "api_cache_stale"
    window._business_api_flow_projection_read_only = True
    window.lbl_excel_status.setText("Business API flow projection stale (read-only)")

    class FakeScopedDialog:
        def __init__(self, *_args, **_kwargs):
            self.shown = False

        def show(self) -> None:
            self.shown = True

    monkeypatch.setattr(
        "costflow.views.scoped_workbench_dialog.ScopedWorkbenchDialog",
        FakeScopedDialog,
    )

    dialog = window._v2_open_scoped_cost_summary_window("project_id", "P-CLOUD")

    assert dialog is None
    assert attempts == []
    assert window._business_api_flow_projection_read_only is True
    assert window.lbl_table_hint.text() == t("scope.cloud_unavailable.snapshot_required_message")


def test_affected_preview_hides_stale_source_snapshot(loaded_window, monkeypatch) -> None:
    window = loaded_window
    _enable_cloud(window)
    attempts = _forbid_local_flow_authority(window, monkeypatch)
    window._costflow_records = [_record("affected-cloud", project="Alpha Site")]
    window._business_api_source_runtime_state = "api_cache_stale"
    window._business_api_source_read_only = True
    window._business_api_flow_projection_result = SimpleNamespace(
        detail_rows=(
            {
                "record_key": "affected-cloud",
                "recognized_project_id": "P-ALPHA",
                "amount": 125.5,
            },
        ),
        source="api_cache_stale",
        stale=True,
        diagnostic="offline cache",
    )
    window._business_api_flow_projection_state = "api_cache_stale"
    window._business_api_flow_projection_read_only = True
    window.lbl_excel_status.setText("Business API flow projection stale (read-only)")

    rows, state = window._v2_affected_flow_preview_rows(["alpha"])

    assert attempts == []
    assert state == "api_unavailable"
    assert rows == []
    assert window._costflow_records == []
    assert window._business_api_flow_projection_read_only is True
    assert window.lbl_excel_status.text() == t("ui.workbook.source_unavailable.status")
    assert window.lbl_excel_status.toolTip() == t("ui.workbook.source_unavailable.tooltip")


def test_unavailable_cloud_runtime_is_visible_read_only_without_local_fallback(
    loaded_window, monkeypatch
) -> None:
    window = loaded_window
    _enable_cloud(window)
    attempts = _forbid_local_flow_authority(window, monkeypatch)
    window._costflow_records = []
    window._business_api_source_runtime_state = "unavailable"
    window._business_api_source_read_only = False
    window._business_api_flow_projection_state = read_models.API_UNAVAILABLE_SOURCE
    window._business_api_flow_projection_result = None
    window._business_api_flow_projection_read_only = False
    window._r13_keys_before = set()
    window.refresh_failures = []
    window.refresh_successes = ["Cloud source"]
    monkeypatch.setattr(window, "refresh_active", lambda: False)
    monkeypatch.setattr(window, "restore_after_refresh", lambda: None)

    assert window._r13_all_flow_keys() == set()
    assert window._v2_record_ids_matching_scope(Scope("project_id", "P-CLOUD")) == set()
    window.finish_combined_refresh_if_ready()

    assert attempts == []
    assert window._business_api_source_read_only is True
    assert window._business_api_flow_projection_read_only is True
    assert window.lbl_excel_status.text() == t("ui.workbook.source_unavailable.status")
    assert window.lbl_excel_status.toolTip() == t("ui.workbook.source_unavailable.tooltip")


def test_b5b3_removes_main_refresh_normal_authority_findings() -> None:
    from scripts.phase9_runtime_authority_audit import build_runtime_authority_report

    root = Path(__file__).resolve().parents[1]
    report = build_runtime_authority_report(root)
    targeted = {
        finding.path
        for finding in report.local_raw_source_findings
        if finding.path
        in {
            "costflow/app/main_window.py",
            "costflow/app/controllers/refresh.py",
        }
    }

    assert report.ready is True
    assert targeted == set()
    assert report.local_raw_source_findings == ()
