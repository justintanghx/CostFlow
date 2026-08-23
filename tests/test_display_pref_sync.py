"""全量上云 Part3-B (2026-06-17): 视图显示偏好(冻结列/折叠/大纲级别/列集)上云同步。

owner 2026-06-17:「所有数据都要上云能多机同步」。这些「怎么看」的偏好原本只存本机 JSON
(AutoCacheService.set_user_pref), 换机看不到。本批复用既有 cloud_user_column_preferences 同步通路
(entity=user_column_pref), 用固定哨兵 view_key="__display_prefs__" + user_id="local"(与已同步的隐藏列
set_hidden_columns 同口径——org 内共享、不依赖登录态)存一份偏好 blob。

要点(契约): ① set 同时写本地缓存(离线兜底)+云端镜像; ② set 入队 user_column_pref(走既有 MIRROR 同步);
③ get 优先读云端镜像(别机改过先 pull 进本地镜像表), 取不到回退本地缓存; ④ 多个偏好键共存一个 blob
不互相覆盖; ⑤ 无 db 时纯本地缓存兜底。
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from costflow.app.controllers.grid_controller import GridMixin
from costflow.db import open_db
from costflow.services.project_views import ColumnPreferenceService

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


def test_set_writes_both_local_and_cloud_mirror(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cache = _FakeCache()
    ctrl = _Ctrl(db, cache)
    ctrl._v2_display_pref_set("frozen_columns_by_mode", {"flow": 2})
    # 本地缓存写到了(即时/离线)。
    assert cache.prefs["frozen_columns_by_mode"] == {"flow": 2}
    # 云端镜像也写到了(哨兵 view_key + user_id=local)。
    prefs = ColumnPreferenceService(db).view_preferences("local", _VIEW_KEY)
    assert prefs["frozen_columns_by_mode"] == {"flow": 2}
    db.close()


def test_set_enqueues_user_column_pref(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    ctrl = _Ctrl(db, _FakeCache())
    ctrl._v2_display_pref_set("outline_levels_by_view", {"cost_code": 3})
    rows = db.fetchall("SELECT entity_type, entity_key FROM sync_queue")
    assert any(
        r["entity_type"] == "user_column_pref" and r["entity_key"] == f"local:{_VIEW_KEY}"
        for r in rows
    )
    db.close()


def test_get_prefers_cloud_over_local(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cache = _FakeCache()
    ctrl = _Ctrl(db, cache)
    # 云端镜像有值(模拟别机 pull 来的); 本地缓存是另一个旧值 → get 应取云端。
    ColumnPreferenceService(db).set_view_preferences(
        "local", _VIEW_KEY, {"frozen_columns_by_mode": {"flow": 5}}
    )
    cache.prefs["frozen_columns_by_mode"] = {"flow": 1}
    assert ctrl._v2_display_pref_get("frozen_columns_by_mode") == {"flow": 5}
    db.close()


def test_get_falls_back_to_local_when_cloud_missing(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cache = _FakeCache()
    cache.prefs["frozen_columns_by_mode"] = {"flow": 7}
    ctrl = _Ctrl(db, cache)
    # 云端镜像没有该键 → 回退本地缓存。
    assert ctrl._v2_display_pref_get("frozen_columns_by_mode") == {"flow": 7}
    db.close()


def test_multiple_keys_coexist_in_one_blob(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    ctrl = _Ctrl(db, _FakeCache())
    ctrl._v2_display_pref_set("frozen_columns_by_mode", {"flow": 2})
    ctrl._v2_display_pref_set("collapsed_groups_by_mode", {"subject": ["g1"]})
    ctrl._v2_display_pref_set("outline_col_sets_by_view", {"cost_code": {"set1": [1, 2]}})
    # 后写不冲掉先写(同一 blob 里多键共存)。
    assert ctrl._v2_display_pref_get("frozen_columns_by_mode") == {"flow": 2}
    assert ctrl._v2_display_pref_get("collapsed_groups_by_mode") == {"subject": ["g1"]}
    assert ctrl._v2_display_pref_get("outline_col_sets_by_view") == {"cost_code": {"set1": [1, 2]}}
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
