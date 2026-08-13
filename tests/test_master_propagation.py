"""Cloud source-completion regression coverage for master-change refreshes."""

from __future__ import annotations


def _arm_cloud_completion(window, monkeypatch):
    calls = []
    import_calls: list[tuple[str, str]] = []
    window.refresh_pending = {"speed"}
    window.refresh_successes = []
    window.refresh_results = {}
    for name in (
        "_set_source_meta",
        "update_lark_refresh_stage",
        "set_source_refresh_progress",
        "_start_next_lark_source_refresh",
        "finish_combined_refresh_if_ready",
    ):
        monkeypatch.setattr(window, name, lambda *a, **k: None)
    monkeypatch.setattr(
        window, "_start_business_api_flow_projection_refresh", lambda: calls.append("projection")
    )
    monkeypatch.setattr(window, "schedule_refresh_reload", lambda: calls.append("reload"))
    monkeypatch.setattr(
        window,
        "_import_source_artifact_manual",
        lambda source_key, *, artifact_path, refresh_after: (
            import_calls.append((source_key, artifact_path)) or True
        ),
    )
    return calls, import_calls


def test_master_fingerprints_cover_all_types(loaded_window):
    fp = loaded_window._v2_master_data_fingerprints()
    assert set(fp.keys()) == {"project", "vendor", "cost_code_dict", "contract", "budget", "worker"}


def test_sync_down_master_change_propagates_only_changed_types(loaded_window, monkeypatch):
    calls, import_calls = _arm_cloud_completion(loaded_window, monkeypatch)
    loaded_window.on_source_refresh_succeeded("speed", "", "")
    assert import_calls == [("speed", "")]
    assert calls == ["projection", "reload"]
    assert not hasattr(loaded_window, "_v2_on_background_sync_finished")


def test_first_sync_records_baseline_without_propagating(loaded_window, monkeypatch):
    calls, import_calls = _arm_cloud_completion(loaded_window, monkeypatch)
    loaded_window._v2_loaded_master_fingerprints = None
    loaded_window.on_source_refresh_succeeded("speed", "", "")
    assert import_calls == [("speed", "")]
    assert calls == ["projection", "reload"]
    assert not hasattr(loaded_window, "_v2_on_background_sync_finished")


def test_propagation_dispatch_reuses_full_recompute_functions(loaded_window, monkeypatch):
    window = loaded_window
    calls = []
    monkeypatch.setattr(window, "_v2_reload_cost_code_index", lambda: calls.append("dict"))
    monkeypatch.setattr(window, "_v2_rerecognize_after_master_change", lambda: calls.append("pv"))
    monkeypatch.setattr(window, "_v2_recalc_and_refresh", lambda *a, **k: calls.append("recalc"))
    monkeypatch.setattr(window, "_v2_refresh_grid", lambda *a, **k: None)
    window._v2_pending_master_propagation = {"cost_code_dict", "vendor", "contract"}
    window._v2_run_master_propagation()
    assert {"dict", "pv", "recalc"} <= set(calls)
