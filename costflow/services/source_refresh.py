"""One automatic browser export, coordinated before collection through commit."""
from __future__ import annotations

import hashlib
import re
import threading
import uuid
from pathlib import Path

FEATURE = "lark_refresh_generation_v1"
SCOPES = {"speed_lark": "speed.all-tables.v1", "payment_lark": "payment.current-table.v1"}


class CaptureLost(RuntimeError):
    pass


def _file_hash(path):
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            size += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), size


class AutomaticSourceCapture:
    def __init__(self, client, *, source_key, session_id, download_root, heartbeat=True):
        self.client, self.source_key, self.session_id = client, source_key, session_id
        self.download_root = Path(download_root).resolve()
        self.begin_key = str(uuid.uuid4())
        self.info = {}
        self.binding = None
        self.file_path = ""
        self.download_dir = ""
        self._heartbeat_enabled = heartbeat
        self._stop = threading.Event()
        self._error = None

    def start(self):
        if FEATURE not in self.client.meta_version().get("features", []):
            raise CaptureLost("Automatic Lark refresh requires the collection-generation server update; manual import remains available")
        info = self.client._request("POST", "/source/refresh/begin",
                                    payload={"source_key": self.source_key, "begin_key": self.begin_key})
        run_id = str(info.get("run_id") or "")
        if (not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", run_id)
                or info.get("source_key") != self.source_key or info.get("session_id") != self.session_id
                or info.get("export_scope_id") != SCOPES.get(self.source_key)
                or type(info.get("generation")) is not int or info["generation"] < 1
                or type(info.get("base_revision")) is not int or info["base_revision"] < 0
                or info.get("status") != "collecting"
                or info.get("commit_idempotency_key") != f"lark-refresh:{run_id}"):
            raise CaptureLost("Invalid or terminated collection lease; start a fresh export")
        self.info = dict(info)
        directory = self.download_root / "captures" / run_id
        directory.mkdir(parents=True, exist_ok=False)
        self.download_dir = str(directory)
        if self._heartbeat_enabled:
            threading.Thread(target=self._heartbeat, daemon=True, name="lark-refresh-lease").start()
        return self

    def _operation(self, action):
        return self.client._request("POST", f"/source/refresh/{self.info['run_id']}",
                                    payload={"source_key": self.source_key, "action": action})

    def _heartbeat(self):
        while not self._stop.wait(30):
            try:
                result = self._operation("renew")
                if (result.get("run_id"), result.get("generation")) != (
                        self.info["run_id"], self.info["generation"]):
                    raise CaptureLost("Collection lease changed")
            except Exception as exc:
                self._error = exc
                self._stop.set()

    def check(self):
        if not self.info or self._error is not None or self._stop.is_set():
            raise CaptureLost("Collection lease lost; a new export is required") from self._error

    def bind_file(self, file_path):
        self.check()
        path = Path(file_path).resolve()
        if not path.is_file() or path.parent != Path(self.download_dir):
            raise CaptureLost("Only this collection's successful download may be imported")
        digest, size = _file_hash(path)
        if size <= 0 or size > 100 * 1024 * 1024:
            raise CaptureLost("Downloaded artifact is empty or too large")
        binding = {"run_id": self.info["run_id"], "generation": self.info["generation"],
                   "export_scope_id": self.info["export_scope_id"],
                   "artifact_sha256": digest, "artifact_bytes": size}
        if self.binding is not None and (binding != self.binding or str(path) != self.file_path):
            raise CaptureLost("Collection input cannot be replaced")
        self.file_path, self.binding = str(path), binding
        return dict(binding)

    def verify_file(self, file_path):
        self.check()
        if self.binding is None or str(Path(file_path).resolve()) != self.file_path:
            raise CaptureLost("Collection artifact has not been bound")
        if _file_hash(file_path) != (self.binding["artifact_sha256"], self.binding["artifact_bytes"]):
            raise CaptureLost("Collection artifact changed; export again")

    def stop_heartbeat(self):
        self._stop.set()

    def close(self, status):
        self.stop_heartbeat()
        if self.info and status in {"failed", "cancelled"}:
            self._operation(status)
