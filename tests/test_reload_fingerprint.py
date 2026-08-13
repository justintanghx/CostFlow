"""Cloud-authority refresh regressions.

The former tests in this module exercised the retired SQLite sync callback.
Business-API mode intentionally has no local sync driver: flow refreshes start
from the read-model projection and must never derive authority from local flow
or split rows.
"""

from __future__ import annotations


def _accept_confirmed_source_import(win, monkeypatch):
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        win,
        "_import_source_artifact_manual",
        lambda source_key, *, artifact_path, refresh_after: (
            calls.append((source_key, artifact_path)) or True
        ),
    )
    return calls


def _insert_manual_split(db, row_id: str, updated_at: float) -> None:
    db.execute(
        "INSERT INTO split_rows(row_id, record_id, level, sort_order, updated_at, is_user_modified) "
        "VALUES(?,1,1,0,?,1)",
        (row_id, updated_at),
    )


def test_c0_reloads_once_when_content_actually_changes(main_window):
    """Cloud mode never turns a local split-row write into source authority."""
    win = main_window

    assert win._v2_source_data_fingerprint() == ""
    _insert_manual_split(win._costflow_db, "r-c0-local-only", 100.0)
    assert win._v2_source_data_fingerprint() == ""


def test_aux_refresh_is_not_blocked_by_removed_pause_state(main_window, monkeypatch):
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


def test_c0_skips_redundant_reload_when_unchanged(main_window):
    """No legacy background callback may reintroduce local sync authority."""
    win = main_window

    assert win._costflow_sync_driver is None
    assert not hasattr(win, "_v2_on_background_sync_finished")


def test_aux_refresh_on_cost_code_override_pull(main_window, monkeypatch):
    win = main_window
    calls: list[str] = []
    import_calls = _accept_confirmed_source_import(win, monkeypatch)
    monkeypatch.setattr(
        win, "_start_business_api_flow_projection_refresh", lambda: calls.append("projection")
    )
    monkeypatch.setattr(win, "schedule_refresh_reload", lambda: calls.append("reload"))
    monkeypatch.setattr(win, "finish_combined_refresh_if_ready", lambda: calls.append("finish"))

    win.on_source_refresh_succeeded("lark", "source.xlsx", "artifact.xlsx")

    assert import_calls == [("lark", "artifact.xlsx")]
    assert calls == ["projection", "reload", "finish"]


def test_aux_refresh_on_off_process_pull(main_window, monkeypatch):
    win = main_window
    calls: list[str] = []
    import_calls = _accept_confirmed_source_import(win, monkeypatch)
    monkeypatch.setattr(
        win, "_start_business_api_flow_projection_refresh", lambda: calls.append("projection")
    )
    monkeypatch.setattr(win, "schedule_refresh_reload", lambda: calls.append("reload"))
    monkeypatch.setattr(win, "finish_combined_refresh_if_ready", lambda: calls.append("finish"))

    win.on_source_refresh_succeeded("ramp", "source.xlsx", "artifact.xlsx")

    assert import_calls == [("ramp", "artifact.xlsx")]
    assert calls == ["projection", "reload", "finish"]


def test_no_aux_refresh_for_irrelevant_entity(main_window, monkeypatch):
    from costflow.services import business_api_read_models as read_models

    win = main_window
    cache_calls: list[str] = []
    monkeypatch.setattr(
        read_models, "invalidate_read_model_cache", lambda _db, key: cache_calls.append(key)
    )

    read_models.invalidate_read_model_caches_for_refresh_hint(
        win._costflow_db, "status_only", changed=True
    )

    assert cache_calls == []


def test_no_double_refresh_when_source_also_reloads(main_window, monkeypatch):
    win = main_window
    calls: list[str] = []
    import_calls = _accept_confirmed_source_import(win, monkeypatch)
    monkeypatch.setattr(
        win, "_start_business_api_flow_projection_refresh", lambda: calls.append("projection")
    )
    monkeypatch.setattr(win, "schedule_refresh_reload", lambda: calls.append("reload"))
    monkeypatch.setattr(win, "finish_combined_refresh_if_ready", lambda: calls.append("finish"))

    win.on_source_refresh_succeeded("lark", "source.xlsx", "artifact.xlsx")

    assert import_calls == [("lark", "artifact.xlsx")]
    assert calls.count("projection") == 1
    assert calls.count("reload") == 1
