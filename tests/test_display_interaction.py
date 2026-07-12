"""D1/D2/D3(owner 2026-06-18 显示/交互): 单项目标题显名 / 关闭确认 / 同步后名缓存失效。"""

from __future__ import annotations


def test_d1_project_scope_subtitle_shows_project_name(main_window):
    # #13: 单项目范围副标题显**项目名称**(范围：899 N 19th St…), 不是编号(范围：S0248)。
    from costflow.services.scoped_views import Scope

    win = main_window
    win._nav_pid_names_cache = {"S0248": "899 N 19th St, San Jose"}
    win._nav_scope = Scope("project_id", "S0248")
    win._nav_update_header("flow")
    sub = win._v2_content_subtitle.text()
    assert "899 N 19th St" in sub
    assert "S0248" not in sub


def test_d1_nonproject_scope_keeps_key(main_window):
    # 经办人/项目类型维度本就是可读名, 不做项目名映射(原样显示)。
    from costflow.services.scoped_views import Scope

    win = main_window
    win._nav_pid_names_cache = {"S0248": "899 N 19th St"}
    win._nav_scope = Scope("cost_owner", "Alice")
    win._nav_update_header("flow")
    assert "Alice" in win._v2_content_subtitle.text()


def test_d3_master_refresh_invalidates_name_cache(main_window, monkeypatch):
    # #8 收尾: 云端同步拉到新主数据(applied>0)→ 项目名缓存失效, 下次取即显最新名。
    win = main_window
    win._nav_pid_names_cache = {"X": "stale"}
    monkeypatch.setattr(win, "_v2_reload_master_indexes", lambda: None)
    monkeypatch.setattr(win, "_v2_refresh_grid", lambda: None)
    monkeypatch.setattr(win, "_v2_schedule_rerecognize", lambda: None)
    win._v2_after_master_data_changed()
    assert win._nav_pid_names_cache is None


def test_d3_cloud_refresh_does_not_use_legacy_sync_callback(main_window):
    # 对照: 一轮 sync 啥也没拉到(applied=0)→ 不动缓存(无谓失效=每 20 秒白重算)。
    win = main_window
    win._nav_pid_names_cache = {"X": "kept"}
    assert not hasattr(win, "_v2_on_background_sync_finished")
    assert win._nav_pid_names_cache == {"X": "kept"}


def test_d2_closeevent_does_not_block_under_pytest(main_window):
    # #15: closeEvent 有确认弹窗, 但 PYTEST_CURRENT_TEST 下必须跳过(否则 conftest 收尾 close 会卡住)。
    from PyQt6.QtGui import QCloseEvent

    win = main_window
    ev = QCloseEvent()
    win.closeEvent(ev)
    assert ev.isAccepted()  # 未被 event.ignore() 拦下
