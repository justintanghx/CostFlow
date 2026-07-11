from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from costflow.services import cloud_diagnostics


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
