"""Display preferences are device-local presentation state.

Freezing, hiding, grouping, and outline choices do not change business data.
They must neither enqueue a cloud mutation nor reload an authoritative view.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from costflow.app.controllers.grid_controller import GridMixin
from costflow.db import open_db
from costflow.services.project_views import ColumnPreferenceService
from costflow.views.grid_columns import ViewMode

_VIEW_KEY = "__display_prefs__"


class _FakeCache:
    def __init__(self):
        self.prefs = {}

    def get_user_pref(self, key, default=None):
        return self.prefs.get(key, default)

    def set_user_pref(self, key, value):
        self.prefs[key] = value


class _Ctrl(GridMixin):
    """只装两个助手需要的依赖, 不跑 GridMixin 其它初始化。"""

    def __init__(self, db, cache, script_dir=None):
        self._costflow_db = db
        self._costflow_cache = cache
        self._script_dir = str(script_dir or "")

    def script_dir(self):
        return self._script_dir


class _FreezeGrid:
    def __init__(self):
        self._frozen = 0

    def frozen_count(self):
        return self._frozen

    def freeze_at_current(self):
        self._frozen = 2
        return self._frozen

    def set_frozen_count(self, count):
        self._frozen = int(count)


def test_set_writes_local_cache_without_cloud_mirror(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cache = _FakeCache()
    ctrl = _Ctrl(db, cache)
    ctrl._v2_display_pref_set("frozen_columns_by_mode", {"flow": 2})
    assert cache.prefs["frozen_columns_by_mode"] == {"flow": 2}
    prefs = ColumnPreferenceService(db).view_preferences("local", _VIEW_KEY)
    assert "frozen_columns_by_mode" not in prefs
    db.close()


def test_set_does_not_enqueue_user_column_pref(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    ctrl = _Ctrl(db, _FakeCache())
    ctrl._v2_display_pref_set("outline_levels_by_view", {"cost_code": 3})
    rows = db.fetchall("SELECT entity_type, entity_key FROM sync_queue")
    assert rows == []
    db.close()


def test_get_ignores_stale_cloud_mirror(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cache = _FakeCache()
    ctrl = _Ctrl(db, cache)
    ColumnPreferenceService(db).set_view_preferences(
        "local", _VIEW_KEY, {"frozen_columns_by_mode": {"flow": 5}}
    )
    cache.prefs["frozen_columns_by_mode"] = {"flow": 1}
    assert ctrl._v2_display_pref_get("frozen_columns_by_mode") == {"flow": 1}
    db.close()


def test_get_reads_local_cache(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cache = _FakeCache()
    cache.prefs["frozen_columns_by_mode"] = {"flow": 7}
    ctrl = _Ctrl(db, cache)
    assert ctrl._v2_display_pref_get("frozen_columns_by_mode") == {"flow": 7}
    db.close()


def test_multiple_local_keys_coexist(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    ctrl = _Ctrl(db, _FakeCache())
    ctrl._v2_display_pref_set("frozen_columns_by_mode", {"flow": 2})
    ctrl._v2_display_pref_set("collapsed_groups_by_mode", {"subject": ["g1"]})
    ctrl._v2_display_pref_set("outline_col_sets_by_view", {"cost_code": {"set1": [1, 2]}})
    assert ctrl._v2_display_pref_get("frozen_columns_by_mode") == {"flow": 2}
    assert ctrl._v2_display_pref_get("collapsed_groups_by_mode") == {"subject": ["g1"]}
    assert ctrl._v2_display_pref_get("outline_col_sets_by_view") == {"cost_code": {"set1": [1, 2]}}
    assert db.fetchall("SELECT entity_type, entity_key FROM sync_queue") == []
    db.close()


def test_no_db_uses_local_cache_only(tmp_path):
    cache = _FakeCache()
    ctrl = _Ctrl(None, cache)
    ctrl._v2_display_pref_set("frozen_columns_by_mode", {"flow": 9})
    assert cache.prefs["frozen_columns_by_mode"] == {"flow": 9}
    assert ctrl._v2_display_pref_get("frozen_columns_by_mode") == {"flow": 9}


def test_frozen_columns_device_local_helpers_never_write_cloud_mirror(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cache = _FakeCache()
    ctrl = _Ctrl(db, cache)

    ctrl._v2_local_display_pref_set("frozen_columns_by_mode", {"flow": 2})

    assert ctrl._v2_local_display_pref_get("frozen_columns_by_mode") == {"flow": 2}
    assert (
        ColumnPreferenceService(db).view_preferences("local", _VIEW_KEY).get(
            "frozen_columns_by_mode"
        )
        is None
    )
    assert db.fetchall("SELECT entity_type FROM sync_queue") == []
    db.close()


def test_device_local_helpers_persist_when_cloud_authority_skips_legacy_cache(tmp_path):
    ctrl = _Ctrl(None, None, tmp_path)

    ctrl._v2_local_display_pref_set(
        "dismissed_data_state_warning_ids",
        {"qa-user": ["warning-identity"]},
    )

    restarted = _Ctrl(None, None, tmp_path)
    assert restarted._v2_local_display_pref_get(
        "dismissed_data_state_warning_ids"
    ) == {"qa-user": ["warning-identity"]}


def test_hidden_columns_for_every_view_stay_device_local(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cache = _FakeCache()
    ctrl = _Ctrl(db, cache)
    ctrl._v2_hidden_keys_by_mode = {}
    ctrl._v2_view_mode = ViewMode.COST_SUMMARY
    ctrl._v2_hidden_keys = {"summary_cost_owner"}

    ctrl._v2_persist_hidden_keys()

    assert cache.prefs["hidden_columns_by_mode"] == {
        "cost_summary": ["summary_cost_owner"]
    }
    assert db.fetchall("SELECT entity_type FROM sync_queue") == []
    assert not ColumnPreferenceService(db).hidden_columns("local", "cost_summary")
    db.close()


def test_hidden_columns_ignore_stale_service_mirror(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cache = _FakeCache()
    ctrl = _Ctrl(db, cache)
    ctrl._v2_hidden_keys_by_mode = {}
    ColumnPreferenceService(db).set_hidden_columns(
        "local",
        "cost_summary",
        {"summary_cost_owner"},
    )

    hidden = ctrl._v2_hidden_keys_for_mode(ViewMode.COST_SUMMARY)

    assert "summary_cost_owner" not in hidden
    db.close()


def test_freeze_and_unfreeze_only_write_device_local_preferences(tmp_path):
    cache = _FakeCache()
    ctrl = _Ctrl(None, cache, tmp_path)
    ctrl._v2_dyn_grid = _FreezeGrid()
    ctrl._v2_view_mode = ViewMode.COST_CODE
    ctrl._v2_frozen_count_by_mode = {}
    ctrl._v2_freeze_target = lambda: "grid"
    ctrl._v2_update_freeze_status = lambda _count: None

    ctrl._v2_toggle_freeze()
    assert ctrl._v2_dyn_grid.frozen_count() == 2
    assert cache.prefs["frozen_columns_by_mode"] == {"cost_code": 2}

    ctrl._v2_toggle_freeze()
    assert ctrl._v2_dyn_grid.frozen_count() == 0
    assert cache.prefs["frozen_columns_by_mode"] == {"cost_code": 0}


def test_pending_view_switch_saves_freeze_for_installed_grid(tmp_path):
    from types import SimpleNamespace

    ctrl = _Ctrl(None, _FakeCache(), tmp_path)
    ctrl._v2_dyn_grid = _FreezeGrid()
    ctrl._v2_dyn_grid.freeze_at_current()
    ctrl._v2_dyn_grid.grid_model = lambda: SimpleNamespace(_mode=ViewMode.COST_CODE)
    ctrl._v2_view_mode = ViewMode.SUPPLIER  # Requested view has not installed yet.
    ctrl._v2_frozen_count_by_mode = {"supplier": 4}
    ctrl._v2_remember_frozen_count_for_mode()
    assert ctrl._v2_frozen_count_by_mode == {"supplier": 4, "cost_code": 2}
