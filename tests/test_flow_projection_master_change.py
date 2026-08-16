from __future__ import annotations

from pathlib import Path

from costflow.db import SettingsDAO
from costflow.services import business_api_read_models as read_models
from costflow.services.i18n import t


def _forbid_local_runtime(monkeypatch) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("cloud master change reached legacy local flow runtime")

    monkeypatch.setattr("costflow.db.FlowTransactionDAO.__init__", forbidden)
    monkeypatch.setattr("costflow.split_engine.SplitEngine.rerecognize_unmatched", forbidden)
    monkeypatch.setattr("costflow.master_data_sync.rerecognize_unmatched_vendors", forbidden)
    monkeypatch.setattr("costflow.services.sync_engine.SyncEngine.__init__", forbidden)


def test_cloud_master_change_debounces_then_schedules_projection_without_blocking(
    loaded_window, monkeypatch, qapp
) -> None:
    window = loaded_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    _forbid_local_runtime(monkeypatch)
    starts = []
    repaints = []
    monkeypatch.setattr(window, "_v2_reload_master_indexes", lambda: None)
    monkeypatch.setattr(window, "_v2_refresh_grid", lambda *args: repaints.append("repaint"))
    monkeypatch.setattr(
        window,
        "_start_business_api_flow_projection_refresh",
        lambda: starts.append("projection"),
    )

    window._v2_after_master_data_changed()

    assert starts == []
    window._v2_run_scheduled_rerecognize()
    assert starts == [], "projection start must be queued, not block the master-edit callback"
    assert window._business_api_flow_projection_state == "loading"
    assert window._business_api_flow_projection_read_only is True
    assert window.lbl_excel_status.text() == t("flow.projection.pending_readonly.status")
    assert window.lbl_excel_status.toolTip() == t("flow.projection.queued_readonly.tooltip")
    qapp.processEvents()
    assert starts == ["projection"]
    assert repaints


def test_cloud_master_projection_start_failure_is_visible_unavailable(
    loaded_window, monkeypatch, qapp
) -> None:
    window = loaded_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    _forbid_local_runtime(monkeypatch)
    monkeypatch.setattr(
        window,
        "_start_business_api_flow_projection_refresh",
        lambda: (_ for _ in ()).throw(RuntimeError("projection transport failed")),
    )

    window._v2_rerecognize_after_master_change()
    qapp.processEvents()

    assert window._business_api_flow_projection_state == read_models.API_UNAVAILABLE_SOURCE
    assert window._business_api_flow_projection_read_only is True
    assert window._business_api_flow_projection_error == "projection transport failed"
    assert window.lbl_excel_status.text() == t("ui.workbook.projection_unavailable.status")
    assert window.lbl_excel_status.toolTip() == t("ui.workbook.projection_unavailable.tooltip")
    assert "projection transport failed" not in window.lbl_excel_status.text()
    assert "projection transport failed" not in window.lbl_excel_status.toolTip()


def test_analysis_normal_runtime_has_no_legacy_flow_authority_tokens() -> None:
    import costflow.app.controllers.analysis as analysis

    source = Path(analysis.__file__).read_text(encoding="utf-8")

    assert "FlowTransactionDAO" not in source
    assert "load_flow_transactions" not in source
