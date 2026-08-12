from __future__ import annotations

from datetime import UTC, datetime, timedelta

from business_api.diagnostics_events import (
    DiagnosticsEventStore,
    run_diagnostics_retention,
    sanitize_event,
    sanitize_exception_message,
)


def test_server_sanitizes_client_claims_and_bounds_values() -> None:
    event = sanitize_event(
        diagnostics_id="d1",
        event_type="import",
        severity="error",
        message="x" * 2000,
        context={"token": "secret", "nested": {"password": "secret"}, "safe": "v" * 400},
    )
    assert event.context["token"] == "[redacted]"
    assert event.context["nested"]["password"] == "[redacted]"
    assert len(event.message) == 1000
    assert len(event.context["safe"]) == 300


def test_exception_message_keeps_type_and_redacts_credentials() -> None:
    message = sanitize_exception_message(
        RuntimeError("parse failed password=hunter2 token:abc123 row 7")
    )

    assert message == ("RuntimeError: parse failed password=[redacted] token:[redacted] row 7")

    complex_message = sanitize_exception_message(
        RuntimeError(
            "request failed Authorization: Bearer super-secret-token "
            "postgresql://alice:hunter2@db/prod row 7"
        )
    )
    assert complex_message == (
        "RuntimeError: request failed Authorization: [redacted] "
        "postgresql://[redacted]@db/prod row 7"
    )
    assert "super-secret-token" not in complex_message
    assert "hunter2" not in complex_message

    boundary_message = sanitize_exception_message(
        RuntimeError("x" * 275 + " postgresql://alice:hunter2@db/prod")
    )
    assert "hunter2" not in boundary_message
    assert "postgresql://[redacted]@" in boundary_message


def test_correlation_admin_audit_and_retention() -> None:
    store = DiagnosticsEventStore()
    old = sanitize_event(diagnostics_id="d1", event_type="import", severity="info", message="old")
    object.__setattr__(old, "created_at", datetime.now(UTC) - timedelta(days=181))
    store.record(old)
    store.record(
        sanitize_event(diagnostics_id="d1", event_type="job", severity="info", message="job")
    )
    store.audit_admin(
        diagnostics_id="d1",
        actor_id="admin-1",
        action="password_reset",
        target="user-2",
        context={"password": "never-store"},
    )
    assert [event.event_type for event in store.related("d1")] == ["import", "job", "security"]
    assert store.related("d1")[-1].context["password"] == "[redacted]"
    assert run_diagnostics_retention(store) == 1
    assert [event.event_type for event in store.related("d1")] == ["job", "security"]
