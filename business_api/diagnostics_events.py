"""Unified, server-side sanitized diagnostics and administrative audit model."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

MAX_MESSAGE_LENGTH = 1000
MAX_CONTEXT_VALUE_LENGTH = 300
MAX_CONTEXT_ITEMS = 50
SENSITIVE_KEY_PARTS = ("authorization", "cookie", "dsn", "jwt", "key", "password", "secret", "token")
SENSITIVE_MESSAGE_PATTERN = re.compile(
    r"(?i)(dsn|jwt|key|password|passwd|secret|token)"
    r"(\s*[:=]\s*)([^\s;,]+)"
)
AUTHORIZATION_PATTERN = re.compile(
    r"(?i)(\bauthorization\s*[:=]\s*)(?:(?:bearer|basic)\s+)?[^\s,;]+"
)
COOKIE_PATTERN = re.compile(r"(?i)(\bcookie\s*[:=]\s*)[^,]+")
URI_USERINFO_PATTERN = re.compile(
    r"(?i)\b((?:postgres(?:ql)?|https?|redis|amqps?)://)[^/@\s]+@"
)


@dataclass(frozen=True)
class DiagnosticsEvent:
    diagnostics_id: str
    event_type: str
    severity: str
    message: str
    context: dict[str, Any]
    request_id: str = ""
    operation_id: str = ""
    user_id: str = ""
    session_id: str = ""
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


def sanitize_event(*, diagnostics_id: str, event_type: str, severity: str, message: str, context: dict[str, Any] | None = None, request_id: str = "", operation_id: str = "", user_id: str = "", session_id: str = "") -> DiagnosticsEvent:
    return DiagnosticsEvent(diagnostics_id=str(diagnostics_id or uuid.uuid4().hex), event_type=str(event_type or "error")[:80], severity=str(severity or "error")[:20], message=_short(message, MAX_MESSAGE_LENGTH), context=_sanitize(context or {}), request_id=_short(request_id, 120), operation_id=_short(operation_id, 120), user_id=_short(user_id, 120), session_id=_short(session_id, 120))


class DiagnosticsEventStore:
    """Local contract model; W-I wires it to existing Postgres ingestion/query."""

    def __init__(self) -> None:
        self.events: list[DiagnosticsEvent] = []

    def record(self, event: DiagnosticsEvent) -> DiagnosticsEvent:
        self.events.append(event)
        return event

    def audit_admin(self, *, diagnostics_id: str, actor_id: str, action: str, target: str, context: dict[str, Any] | None = None) -> DiagnosticsEvent:
        return self.record(sanitize_event(diagnostics_id=diagnostics_id, event_type="security", severity="info", message=f"admin.{action}", user_id=actor_id, context={"audit_category": "admin", "target": target, **(context or {})}))

    def related(self, diagnostics_id: str) -> list[DiagnosticsEvent]:
        return [event for event in self.events if event.diagnostics_id == diagnostics_id]

    def prune(self, *, now: datetime | None = None, retention_days: int = 180) -> int:
        cutoff = (now or datetime.now(UTC)) - timedelta(days=retention_days)
        before = len(self.events)
        self.events[:] = [event for event in self.events if event.created_at >= cutoff]
        return before - len(self.events)


def run_diagnostics_retention(store: DiagnosticsEventStore, *, now: datetime | None = None) -> int:
    """Scheduler/worker callable entry point for the 180-day prune contract."""
    return store.prune(now=now, retention_days=180)


def sanitize_exception_message(error: BaseException) -> str:
    """Return diagnosable exception evidence without persisting credential values."""

    message = re.sub(r"\s+", " ", str(error or "")).strip()
    clean = AUTHORIZATION_PATTERN.sub(r"\1[redacted]", message)
    clean = COOKIE_PATTERN.sub(r"\1[redacted]", clean)
    clean = URI_USERINFO_PATTERN.sub(r"\1[redacted]@", clean)
    clean = SENSITIVE_MESSAGE_PATTERN.sub(
        lambda match: f"{match.group(1)}{match.group(2)}[redacted]",
        clean,
    )
    bounded = clean[:MAX_CONTEXT_VALUE_LENGTH]
    return f"{type(error).__name__}: {bounded or '[empty exception message]'}"


def _sanitize(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): "[redacted]" if _sensitive(str(key)) else _sanitize(raw) for key, raw in list(value.items())[:MAX_CONTEXT_ITEMS]}
    if isinstance(value, (list, tuple)):
        return [_sanitize(item) for item in list(value)[:MAX_CONTEXT_ITEMS]]
    return _short(value, MAX_CONTEXT_VALUE_LENGTH)


def _sensitive(key: str) -> bool:
    return any(part in key.casefold() for part in SENSITIVE_KEY_PARTS)


def _short(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]
