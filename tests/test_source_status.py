from types import SimpleNamespace

from PyQt6.QtWidgets import QLabel, QWidget

from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.app.controllers.refresh import RefreshMixin
from costflow.app.controllers.source_status import SOURCE_STATUS_LABELS
from costflow.constants import SOURCE_RAMP


class StatusWindow(QWidget, RefreshMixin):
    _v2_snapshot_is_locally_complete = staticmethod(
        CloudAuthorityMixin._v2_snapshot_is_locally_complete
    )

    def __init__(self):
        super().__init__()
        for _, _, attr in SOURCE_STATUS_LABELS:
            setattr(self, attr, QLabel(self))
        self._v2_cloud_account_id = "user-1"
        self._v2_cloud_org_id = "org-1"
        self._v2_cloud_transport_epoch = 1
        self._v2_cloud_runtime = object()
        self._v2_reset_source_status()


def test_source_times_converge_without_local_clock_or_progress_overwrite(qapp):
    clients = [StatusWindow(), StatusWindow()]
    meta = {"source_key": SOURCE_RAMP, "status": "success", "updated_at": 1788656400.0}
    for client in clients:
        client._v2_accept_source_meta(meta)
        client._set_source_meta(SOURCE_RAMP, status="failed")
        client._set_source_meta(SOURCE_RAMP, status="cancelled")
        client._v2_accept_source_meta({**meta, "updated_at": 1})
        client._v2_render_source_refresh_statuses()
        assert client.source_meta[SOURCE_RAMP]["updated_at"] == meta["updated_at"]
        text = client._format_source_meta_text()
        assert text.startswith("Speed Lark: -- | Payment Lark: -- | Ramp: 2026-")
        assert client.lbl_ramp_refresh_status.text().startswith("Ramp: 09-")
        assert "Ramp: 2026-" in client.lbl_ramp_refresh_status.toolTip()
        assert not hasattr(client, "lbl_lark_refresh_status")
        assert not hasattr(client, "lbl_source_meta_status")
    assert clients[0]._format_source_meta_text() == clients[1]._format_source_meta_text()
    for client in clients:
        client.close()


def test_source_status_old_account_or_partial_results_never_publish(qapp):
    client = StatusWindow()
    generation = client._v2_source_status_generation
    identity = client._v2_source_status_identity()
    row = {"source_key": SOURCE_RAMP, "status": "success", "updated_at": 1788656400}
    snapshot = SimpleNamespace(rows=(row,), has_more=False, total_count=1)
    result = {"session_identity": (identity[0], "session-1"), "snapshots": (snapshot,)}
    client._v2_cloud_transport_epoch += 1
    client._v2_on_source_status_loaded(generation, identity, result)
    assert client.source_meta == {}
    identity = client._v2_source_status_identity()
    snapshot.has_more = True
    client._v2_on_source_status_loaded(generation, identity, result)
    assert client.source_meta == {}
    snapshot.has_more = False
    client._v2_on_source_status_loaded(generation, identity, result)
    assert client.source_meta[SOURCE_RAMP]["updated_at"] == row["updated_at"]
    client.close()


def test_main_window_source_status_has_three_permanent_timestamps(main_window):
    assert not hasattr(main_window, "lbl_lark_refresh_status")
    assert not hasattr(main_window, "lbl_source_meta_status")
    main_window._v2_accept_source_meta(
        {"source_key": SOURCE_RAMP, "status": "success", "updated_at": 1788656400}
    )
    main_window._v2_render_source_refresh_statuses()
    for _, name, attr in SOURCE_STATUS_LABELS:
        label = getattr(main_window, attr)
        assert label.parentWidget() is main_window._v2_status_bar
        assert label.text().startswith(f"{name}: ")
        assert "空闲" not in label.text()
        assert "暂无记录" not in label.text()
