from types import SimpleNamespace

import pytest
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


def test_source_conflicts_keep_last_success_and_cannot_be_cleared_by_cached_success(qapp):
    from costflow.services.i18n import t

    clients = [StatusWindow(), StatusWindow()]
    meta = {"source_key": "speed_lark", "status": "success", "updated_at": 1788656400}
    try:
        for client in clients:
            client._v2_accept_source_meta({**meta, "status": "conflict", "updated_at": 0})
            assert client.source_meta["speed_lark"]["status"] == "conflict"
            client._v2_accept_source_meta(meta)
            client._v2_accept_source_meta({**meta, "status": "conflict"})
            client._v2_accept_source_meta(meta)
            assert client.source_meta["speed_lark"] == {**meta, "status": "conflict"}
            label = getattr(client, next(attr for key, _, attr in SOURCE_STATUS_LABELS if key == "speed_lark"))
            assert t("status.source.conflict") in label.text()
            assert t("status.source.conflict") in label.toolTip()
            client._v2_accept_source_meta({**meta, "updated_at": meta["updated_at"] + 1})
            assert client.source_meta["speed_lark"]["status"] == "success"
            assert t("status.source.conflict") not in label.text()
        assert clients[0].source_meta == clients[1].source_meta
    finally:
        for client in clients:
            client.close()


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


def test_source_status_accepts_verified_runtime_row_values(qapp):
    client = StatusWindow()
    meta = {"source_key": SOURCE_RAMP, "status": "success", "updated_at": 1788656400}
    snapshot = SimpleNamespace(rows=({"row_key": SOURCE_RAMP, "values": meta},),
        has_more=False, total_count=1)
    identity = client._v2_source_status_identity()
    client._v2_on_source_status_loaded(client._v2_source_status_generation, identity,
        {"session_identity": (identity[0], "session"), "snapshots": (snapshot,)})
    assert client.source_meta[SOURCE_RAMP]["updated_at"] == meta["updated_at"]
    client._v2_on_source_status_failed(client._v2_source_status_generation, identity, RuntimeError("offline"))
    assert client.source_meta[SOURCE_RAMP]["updated_at"] == meta["updated_at"]
    client.close()


def test_source_status_consumes_server_normalized_metadata(qapp):
    from business_api.runtime_snapshots import normalize_runtime_snapshot

    client = StatusWindow()
    meta = {"source_key": SOURCE_RAMP, "status": "success", "updated_at": 1788656400,
            "revision": 1, "cursor_key": SOURCE_RAMP}
    payload = normalize_runtime_snapshot("source_metadata", {"rows": [meta],
        "complete": True, "revision": "1", "has_more": False, "total_count": 1})
    assert payload["state"] == "ready"
    assert len(payload["rows"]) == 1
    client._v2_accept_source_meta(payload["rows"][0])
    assert client.source_meta[SOURCE_RAMP]["updated_at"] == meta["updated_at"]
    client.close()


def test_forced_timestamp_refresh_keeps_verified_value_when_offline(qapp):
    from business_api.runtime_snapshots import normalize_runtime_snapshot
    from costflow.services.cloud_runtime import CloudScope, canonical_snapshot_content_hash
    from tests.test_cloud_view_authority import _Envelope, _Manifest, _wait_until

    client = StatusWindow()
    scope = CloudScope("user-1", "org-1", "__org__", "source_metadata")
    meta = {"source_key": SOURCE_RAMP, "status": "success", "updated_at": 1788656400,
            "revision": 1, "cursor_key": SOURCE_RAMP}
    payload = normalize_runtime_snapshot("source_metadata", {"rows": [meta],
        "complete": True, "revision": "1", "has_more": False, "total_count": 1})
    envelope = _Envelope(_Manifest(scope, "1", canonical_snapshot_content_hash(payload), 1), payload)
    invalidations, workers = [], []

    def offline(_scope):
        raise OSError("offline")

    client._v2_cloud_runtime = SimpleNamespace(
        peek_verified_snapshot=lambda requested: envelope if requested == scope else None,
        invalidate_snapshot=invalidations.append,
        ensure_session_ready=lambda: SimpleNamespace(active=True, user_id="user-1", session_id="session"),
        load_authoritative_snapshot=offline)
    client._v2_retain_cloud_worker = workers.append
    try:
        client._v2_request_source_status(force=True)
        assert client.source_meta[SOURCE_RAMP]["updated_at"] == meta["updated_at"]
        assert _wait_until(qapp, lambda: client._v2_source_status_worker is None)
        assert client.source_meta[SOURCE_RAMP]["updated_at"] == meta["updated_at"]
        assert invalidations == [scope]
    finally:
        for worker in workers:
            worker.cancel()
            assert worker.wait(3000)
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


def test_source_metadata_provider_merge_and_runtime_keep_identity_and_hash_guards(tmp_path):
    from copy import deepcopy
    from dataclasses import replace

    from business_api.runtime_snapshots import merge_runtime_pages, normalize_runtime_snapshot
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )
    from tests.test_cloud_runtime import _Adapter, _envelope, _manifest, _Protector, _scope

    page = {"rows": [{"source_key": SOURCE_RAMP, "status": "success", "updated_at": 1788656400,
        "revision": 1, "cursor_key": SOURCE_RAMP}], "complete": True, "revision": "1", "has_more": False, "total_count": 1, "project_ids": ["p1"]}
    payload = normalize_runtime_snapshot("source_metadata", merge_runtime_pages("source_metadata", [page]))
    scope = _scope(project_id="__org__", view_key="source_metadata")
    manifest = _manifest("1", payload, 1, scope=scope)
    def runtime(body, name):
        return HttpCloudRuntime(_Adapter([manifest], [_envelope(manifest, body)]),
            cache=VerifiedSnapshotStore(tmp_path / name, protector=_Protector()))
    valid = runtime(payload, "valid.sqlite")
    try:
        assert valid.load_authoritative_snapshot(scope).payload["rows"][0]["values"]["source_key"] == SOURCE_RAMP
        with pytest.raises(SnapshotVerificationError, match="account identity"):
            valid.load_authoritative_snapshot(replace(scope, account_id="other"))
        with pytest.raises(SnapshotVerificationError, match="supported cloud authority"):
            valid.load_authoritative_snapshot(replace(scope, view_key="unapproved_metadata"))
    finally:
        valid.close()
    altered = deepcopy(payload)
    altered["rows"][0]["values"]["updated_at"] += 1
    invalid = runtime(altered, "invalid.sqlite")
    try:
        with pytest.raises(SnapshotVerificationError, match="content hash"):
            invalid.load_authoritative_snapshot(scope)
    finally:
        invalid.close()
    with pytest.raises(ValueError, match="duplicate identity"):
        merge_runtime_pages("source_metadata", [{**page, "rows": page["rows"] * 2}])
    with pytest.raises(ValueError, match="no stable identity"):
        merge_runtime_pages("source_metadata", [{**page, "rows": [{"status": "success"}]}])


def test_session_revocation_clears_source_timestamps_and_rejects_late_reply(loaded_window):
    w = loaded_window
    w._v2_cloud_account_id, w._v2_cloud_org_id = "revoked-user", "org"
    w._v2_cloud_runtime = object()
    w._v2_reset_source_status()
    identity, generation = w._v2_source_status_identity(), w._v2_source_status_generation
    meta = {"source_key": SOURCE_RAMP, "status": "success", "updated_at": 1788656400}
    w._v2_accept_source_meta(meta)
    assert w.source_meta
    w._v2_on_cloud_session_lost("session_revoked")
    assert w.source_meta == {}
    w._v2_on_source_status_loaded(generation, identity, {
        "session_identity": (identity[0], "old-session"),
        "snapshots": (SimpleNamespace(rows=(meta,), has_more=False, total_count=1),)})
    assert w.source_meta == {}


def test_finished_old_worker_cannot_publish_queued_source_status_after_account_switch(qapp):
    from business_api.runtime_snapshots import normalize_runtime_snapshot
    from costflow.services.cloud_runtime import canonical_snapshot_content_hash
    from tests.test_cloud_view_authority import _Envelope, _Manifest, _wait_until

    w = StatusWindow()
    workers = []
    w._v2_retain_cloud_worker = workers.append
    def read(scope):
        timestamp = 1788656400 if scope.account_id == "user-1" else 1700000000
        payload = normalize_runtime_snapshot("source_metadata", {"rows": [{"source_key": SOURCE_RAMP,
            "status": "success", "updated_at": timestamp, "revision": 1}], "complete": True})
        return _Envelope(_Manifest(scope, "1", canonical_snapshot_content_hash(payload), 1), payload)
    w._v2_cloud_runtime = SimpleNamespace(load_authoritative_snapshot=read,
        ensure_session_ready=lambda: SimpleNamespace(active=True, user_id=w._v2_cloud_account_id, session_id="session"))
    try:
        w._v2_request_source_status()
        assert workers[0].wait(3000)  # Its loaded signal is queued, not yet consumed by Qt.
        w._v2_reset_source_status()
        w._v2_cloud_account_id = "user-2"
        w._v2_cloud_transport_epoch += 1
        w._v2_request_source_status()
        assert _wait_until(qapp, lambda: bool(w.source_meta))
        assert w.source_meta[SOURCE_RAMP]["updated_at"] == 1700000000
    finally:
        for worker in workers:
            worker.cancel()
            assert worker.wait(3000)
        w.close()
