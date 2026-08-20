from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from costflow.services import cloud_diagnostics
from costflow.workers import cloud_runtime_worker


class _FailingClient:
    def record_client_diagnostic(self, payload):
        raise RuntimeError("network down")


class _RecordingClient:
    def __init__(self) -> None:
        self.payloads = []

    def record_client_diagnostic(self, payload):
        self.payloads.append(payload)
        return {"ok": True, "diagnostics_id": "diag-1"}


def test_cloud_diagnostics_redacts_sensitive_context(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(cloud_diagnostics, "_machine_id_path", lambda: str(tmp_path / "mid.txt"))
    context = cloud_diagnostics.base_context(
        {
            "password": "Secret1!",
            "Authorization": "Bearer abc",
            "path": r"C:\Users\thuai\AppData\CostFlow\costflow.db",
            "safe": "value",
        }
    )

    assert context["password"] == "[redacted]"
    assert context["Authorization"] == "[redacted]"
    assert context["path"] == "[path]"
    assert context["safe"] == "value"
    assert context["machine_id"]


def test_cloud_diagnostics_queues_failed_upload_and_flushes(monkeypatch, tmp_path) -> None:
    queue = tmp_path / "queue.jsonl"
    monkeypatch.setattr(cloud_diagnostics, "_queue_path", lambda: str(queue))
    monkeypatch.setattr(cloud_diagnostics, "_machine_id_path", lambda: str(tmp_path / "mid.txt"))
    monkeypatch.setattr(cloud_diagnostics, "_PROTECTOR", lambda value: b"encrypted:" + value)
    monkeypatch.setattr(
        cloud_diagnostics, "_UNPROTECTOR", lambda value: value.removeprefix(b"encrypted:")
    )
    original_append = cloud_diagnostics._append_queue
    monkeypatch.setattr(
        cloud_diagnostics,
        "_append_queue",
        lambda payload: (
            original_append(payload)
            if payload.get("component") == "desktop.test"
            else None
        ),
    )

    cloud_diagnostics._upload_or_queue(
        _FailingClient(),
        {
            "severity": "error",
            "component": "desktop.test",
            "message": "failed",
            "context": {"token": "secret", "machine_id": "m1"},
            "redacted": True,
        },
    )

    stored = json.loads(queue.read_text(encoding="utf-8").splitlines()[0])
    assert "payload" not in stored
    assert "secret" not in queue.read_text(encoding="utf-8")
    assert stored["v"] == 1

    client = _RecordingClient()
    sent = cloud_diagnostics.flush_pending(client)

    assert sent == 1
    assert not queue.exists()
    assert client.payloads[0]["component"] == "desktop.test"


@pytest.mark.parametrize("existing_count", [0, 400, 4000])
def test_cloud_diagnostics_appends_without_rewriting_bounded_spool(
    monkeypatch, tmp_path, existing_count
) -> None:
    queue = tmp_path / "queue.jsonl"
    monkeypatch.setattr(cloud_diagnostics, "_queue_path", lambda: str(queue))
    monkeypatch.setattr(cloud_diagnostics, "_PROTECTOR", lambda value: value)
    monkeypatch.setattr(cloud_diagnostics, "_UNPROTECTOR", lambda value: value)

    baseline = {
        "queued_at": datetime.now(UTC).isoformat(),
        "payload": {
            "severity": "info",
            "component": "desktop.test",
            "message": "existing",
        },
    }
    if existing_count:
        encoded = cloud_diagnostics._encode_spool_line(baseline) + "\n"
        queue.write_text(encoded * existing_count, encoding="utf-8")
    monkeypatch.setattr(
        cloud_diagnostics,
        "_read_queue",
        lambda _path: (_ for _ in ()).throw(
            AssertionError("bounded append decoded the complete diagnostics spool")
        ),
    )

    cloud_diagnostics.queue_local_event(
        severity="info",
        component="desktop.test",
        message="second",
    )

    events = [
        cloud_diagnostics._decode_spool_line(line)
        for line in queue.read_text(encoding="utf-8").splitlines()
    ]
    assert len(events) == existing_count + 1
    assert events[-1]["payload"]["message"] == "second"


def test_cloud_diagnostics_prunes_expired_and_capacity_events(monkeypatch) -> None:
    monkeypatch.setattr(cloud_diagnostics, "_PROTECTOR", lambda value: value)
    monkeypatch.setattr(cloud_diagnostics, "_UNPROTECTOR", lambda value: value)
    monkeypatch.setattr(cloud_diagnostics, "MAX_QUEUE_BYTES", 450)
    now = datetime.now(UTC)
    events = [
        {"queued_at": (now - timedelta(days=8)).isoformat(), "payload": {"message": "expired"}},
        {"queued_at": now.isoformat(), "payload": {"message": "old" * 50}},
        {"queued_at": now.isoformat(), "payload": {"message": "new" * 50}},
    ]

    retained = cloud_diagnostics._prune_events(events)

    assert all(event["payload"]["message"] != "expired" for event in retained)
    assert retained[-1]["payload"]["message"] == "new" * 50
    assert cloud_diagnostics._encoded_size(retained) <= cloud_diagnostics.MAX_QUEUE_BYTES


def test_cloud_diagnostics_skips_corrupt_spool_record(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(cloud_diagnostics, "_PROTECTOR", lambda value: value)
    monkeypatch.setattr(cloud_diagnostics, "_UNPROTECTOR", lambda value: value)
    valid = {
        "queued_at": datetime.now(UTC).isoformat(),
        "payload": {"message": "valid"},
    }
    queue = tmp_path / "queue.jsonl"
    queue.write_text(
        "not-json\n" + cloud_diagnostics._encode_spool_line(valid) + "\n", encoding="utf-8"
    )

    assert cloud_diagnostics._read_queue(str(queue)) == [valid]


def test_perf_log_uses_encrypted_diagnostics_spool_without_active_client(monkeypatch) -> None:
    from costflow.services import perf_log

    queued = []
    monkeypatch.setattr(cloud_diagnostics, "_ACTIVE_CLIENT", None)
    monkeypatch.setattr(
        cloud_diagnostics, "queue_local_event", lambda **event: queued.append(event)
    )

    perf_log.write("[perf] grid.build 12ms")

    assert queued[0]["component"] == "desktop.performance"
    assert queued[0]["context"]["event_type"] == "performance"


def test_user_visible_error_queues_its_exact_diagnostics_identity(monkeypatch) -> None:
    from costflow.services.error_guard import record_error_diagnostic

    queued = []
    monkeypatch.setattr(cloud_diagnostics, "_ACTIVE_CLIENT", None)
    monkeypatch.setattr(
        cloud_diagnostics, "queue_local_event", lambda **event: queued.append(event)
    )
    monkeypatch.setattr(
        "costflow.services.error_guard.log_exception", lambda *_args, **_kwargs: ""
    )

    diagnostics_id = record_error_diagnostic(
        RuntimeError("backend detail"),
        context="cloud_authority.snapshot",
        correlation_id="visible-diagnostic-1",
    )

    assert diagnostics_id == "visible-diagnostic-1"
    assert queued == [
        {
            "severity": "error",
            "component": "desktop.error_guard",
            "message": "RuntimeError",
            "context": {
                "event_type": "user_visible_error",
                "diagnostics_id": "visible-diagnostic-1",
                "operation_context": "cloud_authority.snapshot",
            },
            "diagnostics_id": "visible-diagnostic-1",
        }
    ]


def test_snapshot_publication_precedes_slow_diagnostics(monkeypatch, qapp) -> None:
    loaded = threading.Event()
    diagnostics_started = threading.Event()
    release_diagnostics = threading.Event()

    class _State:
        @staticmethod
        def load(runtime, scope, *, generation):
            del runtime, scope, generation
            return type("Snapshot", (), {"revision": "r1", "rows": ()})()

    def _blocking_mark(*_args, **_kwargs):
        diagnostics_started.set()
        assert release_diagnostics.wait(2.0)

    monkeypatch.setattr(cloud_runtime_worker, "_mark_perf", _blocking_mark)
    worker = cloud_runtime_worker.CloudSnapshotWorker(
        state=_State(),
        runtime=object(),
        scope=object(),
        generation=1,
    )
    worker.loaded.connect(lambda *_args: loaded.set())

    worker.start()
    try:
        deadline = time.monotonic() + 0.5
        while not loaded.is_set() and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.005)
        assert loaded.is_set()
        assert diagnostics_started.wait(0.5)
        assert worker.isRunning()
    finally:
        release_diagnostics.set()
        assert worker.wait(2000)
