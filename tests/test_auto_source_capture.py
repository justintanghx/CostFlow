"""The collector may import only its own successful download."""
from pathlib import Path

import pytest

from costflow.services.source_refresh import AutomaticSourceCapture, CaptureLost


class Transport:
    def __init__(self):
        self.calls = []

    def meta_version(self):
        return {"features": ["lark_refresh_generation_v1"]}

    def _request(self, method, path, *, payload=None):
        self.calls.append((method, path, payload))
        return {"run_id": "11111111-1111-1111-1111-111111111111", "generation": 1,
                "source_key": "speed_lark", "base_revision": 3, "session_id": "session",
                "status": "collecting", "heartbeat_seconds": 30,
                "export_scope_id": "speed.all-tables.v1",
                "commit_idempotency_key": "lark-refresh:11111111-1111-1111-1111-111111111111"}


def test_old_file_cannot_be_promoted_into_a_new_collection(tmp_path):
    old = tmp_path / "old.xlsx"
    old.write_bytes(b"last week's export")
    transport = Transport()
    capture = AutomaticSourceCapture(transport, source_key="speed_lark", session_id="session",
                                     download_root=str(tmp_path), heartbeat=False)
    capture.start()
    try:
        with pytest.raises(CaptureLost):
            capture.bind_file(str(old))
        current = Path(capture.download_dir) / "download.xlsx"
        current.write_bytes(b"this attempt's download")
        capture.bind_file(str(current))
        assert capture.binding["artifact_bytes"] == 23
        current.write_bytes(b"changed input")
        with pytest.raises(CaptureLost):
            capture.verify_file(str(current))
    finally:
        capture.close("failed")
    assert transport.calls[-1][2]["action"] == "failed"


@pytest.mark.parametrize("state", ["succeeded", "preview", "missing", "validating", "cancel_uncertain"])
def test_legacy_raw_lark_recovery_never_reuploads_or_confirms(tmp_path, state):
    from costflow.services.business_api_source_imports import BusinessApiSourceImportLifecycle
    from costflow.services.raw_file_import_client import (
        RawFileImportWorker,
        RawImportFailed,
        RawImportRequest,
    )

    calls = []

    class Client:
        def resume(self, *args, **kwargs):
            calls.append("read")
            if state == "missing":
                raise RawImportFailed("missing", status=404, code="import_not_found")
            if state == "validating":
                raise RawImportFailed("pending", code="preview_validating", retryable=True)
            return {"status": "succeeded"} if state == "succeeded" else {
                "status": "awaiting_confirmation", "run_id": "old", "preview_token": "token"}

        def cancel(self, *args, **kwargs):
            calls.append("cancel")
            if state == "cancel_uncertain":
                raise RawImportFailed("lost cancellation response", retryable=True)
            return {"status": "cancelled", "run_id": "old"}

        def upload(self, *args, **kwargs):
            pytest.fail("legacy recovery must never upload")

        def confirm(self, *args, **kwargs):
            pytest.fail("legacy recovery must never confirm")

    request = RawImportRequest(import_type="source_speed_lark", file_path=str(tmp_path / "old.xlsx"),
        org_id="local", actor_session_id="a", idempotency_key="old")
    worker = RawFileImportWorker(Client(), request, resume_existing=True, resume_only=True)
    lifecycle = BusinessApiSourceImportLifecycle(worker, invalidate_caches=lambda: calls.append("invalidate"),
        clear_pending_identity=lambda: calls.append("clear"))
    if state == "succeeded":
        assert lifecycle.preview()["status"] == "succeeded"
        assert calls == ["read", "invalidate", "clear"]
    else:
        with pytest.raises(RawImportFailed) as error:
            lifecycle.preview()
        uncertain = state in {"validating", "cancel_uncertain"}
        assert error.value.retryable == uncertain
        assert ("clear" in calls) != uncertain
        assert ("cancel" in calls) == (state in {"preview", "cancel_uncertain"})


def test_capture_bound_delta_retries_reuse_one_commit_and_reject_changed_artifact(monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace

    from costflow.services.source_delta import SourceDeltaWorker

    capture = AutomaticSourceCapture(Transport(), source_key="speed_lark", session_id="session",
                                     download_root=str(tmp_path), heartbeat=False).start()
    path = Path(capture.download_dir) / "new.xlsx"
    path.write_bytes(b"new export")
    capture.bind_file(str(path))
    rows = [{"source_key": "speed_lark", "record_key": "speed_lark:request:42",
             "request_no": "42", "amount": "10000", "raw_json": {}}]
    monkeypatch.setattr("costflow.integrations.source_ingestion.transform_artifact_to_flow_rows", lambda *_: rows)
    calls = []

    class DeltaTransport:
        def _send_json(self, request, *, path, body):
            payload = json.loads(body)
            calls.append(path)
            assert payload.get("capture", payload.get("inventory", {}).get("capture")) == capture.binding
            if path == "/source/inventory":
                return dict(upload_record_keys=[rows[0]["record_key"]], removed_record_keys=[],
                            inventory_hash="c" * 64, unchanged_count=0, preview_supported=True)
            if path.endswith("preview=true"):
                return dict(status="awaiting_confirmation", source_key="speed_lark", base_revision=3,
                    preview_hash="b" * 64, source_conflicts=[], counts=dict(added_rows=0, restored_rows=0,
                    content_changed_rows=1, provenance_only_rows=0, removed_rows=0, unchanged_rows=0))
            return {"business_changed": True, "source_conflicts": []}

    request = SimpleNamespace(file_path=str(path), base_revision=3, import_mode="incremental",
        idempotency_key=capture.info["commit_idempotency_key"], actor_session_id="session", capture=capture)
    worker = SourceDeltaWorker(DeltaTransport(), request, source_key="speed_lark")
    assert worker.preview()["status"] == "awaiting_confirmation"
    assert worker.confirm() == worker.confirm()
    assert calls.count("/source/delta") == 1
    path.write_bytes(b"substituted old data")
    with pytest.raises(CaptureLost):
        capture.verify_file(str(path))
    capture.close("failed")


def test_real_collector_failure_cannot_fall_back_to_old_download(monkeypatch, tmp_path):
    from contextlib import nullcontext

    from costflow.integrations import lark_refresh

    old = tmp_path / "last-export.xlsx"
    old.write_bytes(b"old artifact")
    transport = Transport()
    capture = AutomaticSourceCapture(transport, source_key="speed_lark", session_id="session",
                                     download_root=str(tmp_path), heartbeat=False)
    monkeypatch.setattr(lark_refresh, "sync_playwright", lambda: nullcontext(object()))
    for name in ("chrome_profile_dir", "downloads_dir", "backups_dir"):
        monkeypatch.setattr(lark_refresh, name, lambda _root, n=name: str(tmp_path / n))
    worker = lark_refresh.SpeedLarkRefreshWorker(str(tmp_path), defer_import=True,
                                                capture_factory=capture.start)
    failed, succeeded = [], []
    worker.failed.connect(lambda *args: failed.append(args))
    worker.succeeded.connect(lambda *args: succeeded.append(args))

    def fail_export(*args, **kwargs):
        assert capture.info["generation"] == 1
        raise RuntimeError("synthetic export failure")

    monkeypatch.setattr(worker, "export_lark_excel_with_source_browser", fail_export)
    worker.run()
    assert succeeded == []
    assert failed[0][1] == "synthetic export failure"
    assert capture.binding is None
    assert old.read_bytes() == b"old artifact"
    assert transport.calls[-1][2]["action"] == "failed"
