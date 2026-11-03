"""Best-effort cloud diagnostics for the Phase 9 business API client."""

from __future__ import annotations

import json
import os
import platform
import re
import threading
import uuid
from base64 import b64decode, b64encode
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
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
MAX_QUEUE_AGE = timedelta(days=7)

_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"']+")
_POSIX_PATH_RE = re.compile(r"(?<!https:)(?<!http:)/(?:Users|home|root|tmp)/[^\s\"']+")
_MACHINE_ID: str | None = None
_QUEUE_LOCK = threading.Lock()
_FLUSH_LOCK = threading.Lock()
_ACTIVE_CLIENT: Any | None = None
_PROTECTOR: Callable[[bytes], bytes] | None = None
_UNPROTECTOR: Callable[[bytes], bytes] | None = None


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
    diagnostics_id: str = "",
) -> None:
    payload = {
        "severity": severity,
        "component": str(component or "desktop"),
        "message": _sanitize_string(str(message or "client event")),
        "context": base_context(context),
        "redacted": True,
    }
    if diagnostics_id:
        payload["diagnostics_id"] = str(diagnostics_id)
    thread = threading.Thread(
        target=_upload_or_queue,
        args=(client, payload),
        name="CostFlowCloudDiagnostics",
        daemon=True,
    )
    thread.start()


def queue_local_event(
    *,
    severity: str,
    component: str,
    message: str,
    context: Mapping[str, Any] | None = None,
    diagnostics_id: str = "",
) -> None:
    """Persist one sanitized event in the encrypted offline spool."""
    payload = {
            "severity": severity,
            "component": str(component or "desktop"),
            "message": _sanitize_string(str(message or "client event")),
            "context": base_context(context),
            "redacted": True,
        }
    if diagnostics_id:
        payload["diagnostics_id"] = str(diagnostics_id)
    _append_queue(payload)


def flush_pending(client: Any, *, limit: int = 20) -> int:
    path = _queue_path()
    # Only one uploader owns a snapshot of the spool. Other callers must not
    # wait for its network request, especially error handling on the UI thread.
    if not _FLUSH_LOCK.acquire(blocking=False):
        return 0
    try:
        with _QUEUE_LOCK:
            events = _prune_events(_read_queue(path))
        if not events:
            return 0
        sent: Counter[str] = Counter()
        for event in events[:max(0, limit)]:
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            try:
                client.record_client_diagnostic(payload)
                sent[json.dumps(event, sort_keys=True)] += 1
            except Exception:
                # A disconnected backend should not consume one timeout per
                # queued event. Keep failed/unsent events for a later flush.
                break
        count = sum(sent.values())
        with _QUEUE_LOCK:
            # Re-read after I/O: queue_local_event may have appended while the
            # upload was pending. Remove only acknowledged occurrences.
            remaining = []
            for event in _prune_events(_read_queue(path)):
                identity = json.dumps(event, sort_keys=True)
                if sent[identity]:
                    sent[identity] -= 1
                else:
                    remaining.append(event)
            _write_queue(path, remaining)
        return count
    finally:
        _FLUSH_LOCK.release()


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
    encoded = _encode_spool_line(event) + "\n"
    encoded_bytes = len(encoded.encode("utf-8"))
    with _QUEUE_LOCK:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            try:
                current_bytes = os.path.getsize(path)
            except OSError:
                current_bytes = 0
            if current_bytes + encoded_bytes <= MAX_QUEUE_BYTES:
                # Spool records are independently encrypted envelopes, so the
                # common path can append one bounded record without decrypting
                # and re-encrypting the complete queue.  Full read/prune/rewrite
                # is reserved for capacity rotation (and flush_pending).
                with open(path, "a", encoding="utf-8", newline="\n") as fh:
                    fh.write(encoded)
                return
            events = _read_queue(path)
            events.append(event)
            _write_queue(path, _prune_events(events))
        except Exception:
            pass


def _read_queue(path: str) -> list[dict[str, Any]]:
    try:
        with open(path, encoding="utf-8") as fh:
            lines = [line for line in fh if line.strip()]
    except Exception:
        return []
    rows: list[dict[str, Any]] = []
    for line in lines:
        try:
            rows.append(_decode_spool_line(line))
        except Exception:
            continue
    return rows


def _write_queue(path: str, events: list[dict[str, Any]]) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not events:
            if os.path.exists(path):
                os.remove(path)
            return
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            for event in events:
                fh.write(_encode_spool_line(event) + "\n")
    except Exception:
        pass


def _prune_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cutoff = datetime.now(UTC) - MAX_QUEUE_AGE
    retained = [event for event in events if _event_time(event) >= cutoff]
    while retained and _encoded_size(retained) > MAX_QUEUE_BYTES:
        retained.pop(0)
    return retained


def _event_time(event: dict[str, Any]) -> datetime:
    try:
        value = datetime.fromisoformat(str(event.get("queued_at") or ""))
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=UTC)


def _encoded_size(events: list[dict[str, Any]]) -> int:
    return sum(len(_encode_spool_line(event).encode("utf-8")) + 1 for event in events)


def _encode_spool_line(event: dict[str, Any]) -> str:
    raw = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    protected = _protect(raw)
    return json.dumps(
        {"v": 1, "protected": b64encode(protected).decode("ascii")},
        separators=(",", ":"),
    )


def _decode_spool_line(line: str) -> dict[str, Any]:
    envelope = json.loads(line)
    if not isinstance(envelope, dict) or envelope.get("v") != 1:
        raise ValueError("unsupported diagnostics spool record")
    protected = b64decode(str(envelope["protected"]), validate=True)
    event = json.loads(_unprotect(protected).decode("utf-8"))
    if not isinstance(event, dict):
        raise ValueError("invalid diagnostics spool event")
    return event


def _protect(data: bytes) -> bytes:
    if _PROTECTOR is not None:
        return _PROTECTOR(data)
    return _crypt_protect_data(data)


def _unprotect(data: bytes) -> bytes:
    if _UNPROTECTOR is not None:
        return _UNPROTECTOR(data)
    return _crypt_unprotect_data(data)


def _crypt_protect_data(data: bytes) -> bytes:
    return _windows_dpapi(data, protect=True)


def _crypt_unprotect_data(data: bytes) -> bytes:
    return _windows_dpapi(data, protect=False)


def _windows_dpapi(data: bytes, *, protect: bool) -> bytes:
    if os.name != "nt":
        raise OSError("DPAPI diagnostics spool is only available on Windows")
    import ctypes
    from ctypes import wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    buffer = ctypes.create_string_buffer(data)
    source = DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    target = DataBlob()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    args = (ctypes.byref(source), None, None, None, None, 0, ctypes.byref(target))
    if not function(*args):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree(target.pbData)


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
