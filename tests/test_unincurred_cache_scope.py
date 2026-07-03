"""Regression tests for subject-view unincurred override cache scope."""

from __future__ import annotations


def test_analysis_overrides_cache_is_scoped_by_project(loaded_window, monkeypatch):
    """Subject unincurred overrides must reload when the current project scope changes."""
    window = loaded_window
    db = window._costflow_db
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_cost_code_overrides(
            org_id, project_id, cost_code, field_key, override_value,
            created_at, updated_at, revision, is_deleted, raw_json
        ) VALUES('local', ?, '01-51-0000', 'unincurred', ?, '1', ?, 1, 0, '{}')
        """,
        ("P_SCOPE_A", "", "1"),
    )
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_cost_code_overrides(
            org_id, project_id, cost_code, field_key, override_value,
            created_at, updated_at, revision, is_deleted, raw_json
        ) VALUES('local', ?, '01-51-0000', 'unincurred', ?, '2', ?, 1, 0, '{}')
        """,
        ("P_SCOPE_B", "123", "2"),
    )
    active = {"pid": "P_SCOPE_A"}
    monkeypatch.setattr(window, "_v2_active_scope_single_project_id", lambda: active["pid"])
    window._v2_refresh_input_cache = {}
    a = window._v2_analysis_overrides()

    active["pid"] = "P_SCOPE_B"
    b = window._v2_analysis_overrides()

    assert a["cc-01-51-0000"]["subject_unincurred_dynamic_cost"] == ""
    assert b["cc-01-51-0000"]["subject_unincurred_dynamic_cost"] == "123"


def test_cost_code_override_fingerprint_changes_on_override_write(loaded_window, monkeypatch):
    """Cost-code override changes must invalidate subject-view row cache signatures."""
    window = loaded_window
    db = window._costflow_db
    monkeypatch.setattr(window, "_v2_active_scope_single_project_id", lambda: "P_FP")

    fp0 = window._v2_cost_code_overrides_fp()
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_cost_code_overrides(
            org_id, project_id, cost_code, field_key, override_value,
            created_at, updated_at, revision, is_deleted, raw_json
        ) VALUES('local', 'P_FP', '09-90-0000', 'unincurred', '', '1', '1', 1, 0, '{}')
        """
    )
    fp1 = window._v2_cost_code_overrides_fp()
    assert fp1 != fp0

    db.execute(
        """
        UPDATE cloud_cost_code_overrides
        SET override_value='77', updated_at='2', revision=revision+1
        WHERE org_id='local' AND project_id='P_FP'
          AND cost_code='09-90-0000' AND field_key='unincurred'
        """
    )
    assert window._v2_cost_code_overrides_fp() != fp1
