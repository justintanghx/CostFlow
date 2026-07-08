"""Best-effort cloud diagnostics for the Phase 9 business API client."""

from __future__ import annotations

import json
import os
import platform
import re
import threading
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

SENSITIVE_KEY_PARTS = (
    "authorization",
    "cookie",
    "dsn",
    "jwt",
    "key",
    "password",
    "pfx",
    "refresh_token",
    "secret",
    "service_role",
    "token",
)
MAX_STRING_LENGTH = 300
MAX_QUEUE_BYTES = 2 * 1024 * 1024

_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"']+")
_POSIX_PATH_RE = re.compile(r"(?<!https:)(?<!http:)/(?:Users|home|root|tmp)/[^\s\"']+")
_MACHINE_ID: str | None = None
_QUEUE_LOCK = threading.Lock()
_ACTIVE_CLIENT: Any | None = None


def set_active_client(client: Any | None) -> None:
    global _ACTIVE_CLIENT
    _ACTIVE_CLIENT = client


def active_client() -> Any | None:
    return _ACTIVE_CLIENT


def machine_id() -> str:
    """Return a stable per-install diagnostic machine id."""
    global _MACHINE_ID
    if _MACHINE_ID:
        return _MACHINE_ID
    path = _machine_id_path()
    try:
        if os.path.exists(path):
            value = open(path, encoding="utf-8").read().strip()
            if value:
                _MACHINE_ID = value
                return value
        os.makedirs(os.path.dirname(path), exist_ok=True)
        value = uuid.uuid4().hex
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(value)
        _MACHINE_ID = value
        return value
    except Exception:
        _MACHINE_ID = uuid.uuid4().hex
        return _MACHINE_ID


def base_context(extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    context: dict[str, Any] = {
        "machine_id": machine_id(),
        "hostname": _safe_hostname(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "app_version": _app_version(),
    }
    if extra:
        context.update(dict(extra))
    return sanitize_context(context)


def sanitize_context(value: Any) -> Any:
    if isinstance(value, Mapping):
        clean: dict[str, Any] = {}
        for key, raw in value.items():
            clean_key = str(key)
            if _is_sensitive_key(clean_key):
                clean[clean_key] = "[redacted]"
            else:
                clean[clean_key] = sanitize_context(raw)
        return clean
    if isinstance(value, (list, tuple)):
        return [sanitize_context(item) for item in list(value)[:50]]
    if isinstance(value, str):
        return _sanitize_string(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _sanitize_string(str(value))


def upload_event_async(
    client: Any,
    *,
    severity: str,
    component: str,
    message: str,
    context: Mapping[str, Any] | None = None,
) -> None:
    payload = {
        "severity": severity,
        "component": str(component or "desktop"),
        "message": _sanitize_string(str(message or "client event")),
        "context": base_context(context),
        "redacted": True,
    }
    thread = threading.Thread(
        target=_upload_or_queue,
        args=(client, payload),
        name="CostFlowCloudDiagnostics",
        daemon=True,
    )
    thread.start()


def flush_pending(client: Any, *, limit: int = 20) -> int:
    path = _queue_path()
    with _QUEUE_LOCK:
        events = _read_queue(path)
        if not events:
            return 0
        sent = 0
        remaining: list[dict[str, Any]] = []
        for event in events:
            if sent >= limit:
                remaining.append(event)
                continue
            try:
                client.record_client_diagnostic(event)
                sent += 1
            except Exception:
                remaining.append(event)
        _write_queue(path, remaining)
        return sent


def queue_path() -> str:
    return _queue_path()


def _upload_or_queue(client: Any, payload: dict[str, Any]) -> None:
    try:
        flush_pending(client, limit=5)
        client.record_client_diagnostic(payload)
    except Exception:
        _append_queue(payload)


def _append_queue(payload: dict[str, Any]) -> None:
    path = _queue_path()
    event = {
        "queued_at": datetime.now(UTC).isoformat(),
        "payload": sanitize_context(payload),
    }
    line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
    with _QUEUE_LOCK:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if os.path.exists(path) and os.path.getsize(path) > MAX_QUEUE_BYTES:
                os.replace(path, path + ".1")
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line)
        except Exception:
            pass


def _read_queue(path: str) -> list[dict[str, Any]]:
    try:
        with open(path, encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
    except Exception:
        return []
    events: list[dict[str, Any]] = []
    for row in rows:
        payload = row.get("payload") if isinstance(row, dict) else None
        if isinstance(payload, dict):
            events.append(payload)
    return events


def _write_queue(path: str, events: list[dict[str, Any]]) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not events:
            if os.path.exists(path):
                os.remove(path)
            return
        with open(path, "w", encoding="utf-8") as fh:
            for payload in events:
                fh.write(json.dumps({"payload": payload}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _queue_path() -> str:
    try:
        from ..paths import diagnostics_dir

        return os.path.join(diagnostics_dir(), "cloud_diagnostics_queue.jsonl")
    except Exception:
        return os.path.join(os.path.expanduser("~"), ".costflow_cloud_diagnostics_queue.jsonl")


def _machine_id_path() -> str:
    try:
        from ..paths import state_dir

        return os.path.join(state_dir(), "cloud_diagnostics_machine_id.txt")
    except Exception:
        return os.path.join(os.path.expanduser("~"), ".costflow_machine_id")


def _app_version() -> str:
    try:
        from costflow import __version__

        return str(__version__)
    except Exception:
        return "0.0.0"


def _safe_hostname() -> str:
    try:
        return _sanitize_string(platform.node())
    except Exception:
        return ""


def _is_sensitive_key(key: str) -> bool:
    clean = key.lower()
    return any(part in clean for part in SENSITIVE_KEY_PARTS)


def _sanitize_string(value: str) -> str:
    text = _WIN_PATH_RE.sub("[path]", value)
    text = _POSIX_PATH_RE.sub("[path]", text)
    if len(text) > MAX_STRING_LENGTH:
        return text[:MAX_STRING_LENGTH] + "...[truncated]"
    return text
