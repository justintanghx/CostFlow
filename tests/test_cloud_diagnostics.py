from __future__ import annotations

import json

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
    assert stored["payload"]["context"]["token"] == "[redacted]"

    client = _RecordingClient()
    sent = cloud_diagnostics.flush_pending(client)

    assert sent == 1
    assert not queue.exists()
    assert client.payloads[0]["component"] == "desktop.test"
