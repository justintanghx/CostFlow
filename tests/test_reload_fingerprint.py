"""Cloud-authority refresh regressions.

The former tests in this module exercised the retired SQLite sync callback.
Business-API mode intentionally has no local sync driver: flow refreshes start
from the read-model projection and must never derive authority from local flow
or split rows.
"""

from __future__ import annotations


def _insert_manual_split(db, row_id: str, updated_at: float) -> None:
    db.execute(
        "INSERT INTO split_rows(row_id, record_id, level, sort_order, updated_at, is_user_modified) "
        "VALUES(?,1,1,0,?,1)",
        (row_id, updated_at),
    )


def test_c0_fingerprint_changes_only_on_content_change(main_window):
    """Cloud mode never turns a local split-row write into source authority."""
    win = main_window

    assert win._v2_source_data_fingerprint() == ""
    _insert_manual_split(win._costflow_db, "r-c0-local-only", 100.0)
    assert win._v2_source_data_fingerprint() == ""


def test_c0_refresh_starts_from_business_api_projection(main_window, monkeypatch):
    """The normal refresh entry starts the cloud source and flow projections."""
    win = main_window
    calls: list[str] = []
    monkeypatch.setattr(
        win,
        "_load_business_api_default_source_snapshot",
        lambda: calls.append("source") or True,
    )
    monkeypatch.setattr(
        win,
        "_load_business_api_flow_projection_snapshot",
        lambda: calls.append("flow") or True,
    )

    win.load_default_excel()

    assert calls == ["source", "flow"]


def test_c0_cloud_mode_keeps_legacy_sync_driver_disabled(main_window):
    """No legacy background callback may reintroduce local sync authority."""
    win = main_window

    assert win._costflow_sync_driver is None
    assert not hasattr(win, "_v2_on_background_sync_finished")
