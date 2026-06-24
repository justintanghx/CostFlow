"""修 #6 (卡顿·用户逃生舱·2026-06-24): 「暂停重算」行为裁判测试。

owner 要求的保底逃生舱: 即使所有提速修都失效, 用户点「暂停重算」界面立刻不卡。暂停**只停界面
重算/重画**(_v2_refresh_grid / _v2_refresh_all_views / 同步重导 三处短路), 编辑写库 + sync_queue
入队 + 推拉云端 + 审计 **全照常**(那些路径压根不查暂停标志)。恢复(再点 / 立即重算 / 切视角)
把暂停期间积累的同步重导 + 视图刷新**一次性算清**。数据 100% 安全 —— 暂停的只有显示层。

数据安全的结构性论证: 本修只在三个**纯显示**入口加 `if _v2_recompute_paused: return` 守卫
(_v2_refresh_grid / _v2_refresh_all_views / _v2_on_background_sync_finished 的重导段); 编辑写库
(_v2_write_cell)、sync_queue 入队(outbox 触发器)、SyncDriver 推拉 全不含暂停判断 → 不受影响。
故下面只需守卫住「暂停时不重算 + 恢复时算清」即证明全部行为正确。

这里用轻量 stub 调用 GridMixin / MainWindow 上的**真实方法**验证守卫逻辑, 不起整个 Qt 应用。

flag COSTFLOW_PAUSE_RECOMPUTE_BUTTON (默认 1, =0 隐藏按钮退回零按钮老行为)。
"""

from __future__ import annotations

import types

from costflow.app.controllers.grid_controller import GridMixin
from costflow.app.main_window import MainWindow


def _bind_pause_ui(stub):
    """把真实 _v2_update_pause_ui 绑到 stub(btn=None + statusBar 缺失都被其内部 try/except 吞掉)。"""
    stub._v2_update_pause_ui = types.MethodType(MainWindow._v2_update_pause_ui, stub)


def test_refresh_all_views_blocked_when_paused():
    """暂停时 _v2_refresh_all_views 不调 _v2_refresh_grid, 只记 pending。"""
    calls = []
    stub = types.SimpleNamespace(
        _v2_recompute_paused=True,
        _v2_pending_refresh=False,
        _v2_refresh_grid=lambda records=None: calls.append("grid"),
    )
    GridMixin._v2_refresh_all_views(stub, records=[1, 2, 3])
    assert calls == [], "暂停时不应重建网格"
    assert stub._v2_pending_refresh is True


def test_refresh_all_views_runs_when_not_paused():
    """未暂停时 _v2_refresh_all_views 正常调 _v2_refresh_grid(老行为完全保留)。"""
    calls = []
    stub = types.SimpleNamespace(
        _v2_recompute_paused=False,
        _v2_pending_refresh=False,
        _v2_refresh_grid=lambda records=None: calls.append("grid"),
        _v2_parent_row_dialogs=[],
        _v2_split_parent_dialogs=[],
        _v2_scoped_dialogs=[],
    )
    GridMixin._v2_refresh_all_views(stub, records=[1])
    assert calls == ["grid"], "未暂停应正常重建网格"


def test_refresh_grid_blocked_when_paused():
    """暂停时 _v2_refresh_grid 在 dyn_grid 检查之后立即 return, 只记 pending(不碰下游)。"""
    sentinel = object()  # _v2_dyn_grid 非 None 才会走到 pause 守卫
    hit = {"strip": False}

    class _Strip:
        def setVisible(self, *_):
            hit["strip"] = True

    stub = types.SimpleNamespace(
        _v2_dyn_grid=sentinel,
        _v2_recompute_paused=True,
        _v2_pending_refresh=False,
        _v2_metric_strip=_Strip(),  # 守卫若失效会被 setVisible(False) 命中
    )
    GridMixin._v2_refresh_grid(stub, records=None)
    assert stub._v2_pending_refresh is True
    assert hit["strip"] is False, "暂停应在碰 metric_strip 之前就 return"


def test_refresh_grid_dyn_grid_none_is_noop():
    """无网格(_v2_dyn_grid is None)时直接 return, 不误置 pending(老行为)。"""
    stub = types.SimpleNamespace(
        _v2_dyn_grid=None,
        _v2_recompute_paused=True,
        _v2_pending_refresh=False,
    )
    GridMixin._v2_refresh_grid(stub, records=None)
    assert stub._v2_pending_refresh is False


def test_unpause_drains_pending_reload_then_no_double_refresh():
    """恢复时若有待办同步重导 → 先补做(内部已刷新), 不再额外 refresh_all_views(防双刷)。"""
    events = []
    stub = types.SimpleNamespace(
        _v2_recompute_paused=True,
        _v2_pending_refresh=True,
        _v2_source_reload_pending=True,
        filtered_records=[],
        _v2_pause_btn=None,
        _v2_run_pending_source_reload=lambda: events.append("reload"),
        _v2_refresh_all_views=lambda records=None: events.append("refresh"),
    )
    _bind_pause_ui(stub)
    MainWindow._v2_unpause_recompute(stub, do_refresh=True)
    assert stub._v2_recompute_paused is False
    assert events == ["reload"], "有待办重导时只补重导(它自己刷新), 不再多刷一次"
    assert stub._v2_pending_refresh is False


def test_unpause_refreshes_when_no_pending_reload():
    """恢复时无待办重导 → 做一次完整 refresh_all_views 把积累的编辑算清(带当前 filtered_records)。"""
    events = []
    stub = types.SimpleNamespace(
        _v2_recompute_paused=True,
        _v2_pending_refresh=True,
        _v2_source_reload_pending=False,
        filtered_records=[7, 8],
        _v2_pause_btn=None,
        _v2_refresh_all_views=lambda records=None: events.append(("refresh", records)),
    )
    _bind_pause_ui(stub)
    MainWindow._v2_unpause_recompute(stub, do_refresh=True)
    assert stub._v2_recompute_paused is False
    # 无参刷新(records=None): 与所有正常编辑路径同款, 让 _v2_refresh_grid 用当前 v2 记录源重建;
    # 不传 filtered_records(v1 旧属性 v2 下为空, 会清空主网格)。
    assert events == [("refresh", None)]
    assert stub._v2_pending_refresh is False


def test_unpause_no_refresh_when_nothing_pending():
    """恢复时既无待办重导也无积累刷新 → 不做无谓 refresh。"""
    events = []
    stub = types.SimpleNamespace(
        _v2_recompute_paused=True,
        _v2_pending_refresh=False,
        _v2_source_reload_pending=False,
        filtered_records=[],
        _v2_pause_btn=None,
        _v2_refresh_all_views=lambda records=None: events.append("refresh"),
    )
    _bind_pause_ui(stub)
    MainWindow._v2_unpause_recompute(stub, do_refresh=True)
    assert events == []


def test_view_switch_do_refresh_false_skips_extra_refresh():
    """切视角恢复用 do_refresh=False: 即便有 pending 也不在这里多刷(切换流程随后刷新新视角)。"""
    events = []
    stub = types.SimpleNamespace(
        _v2_recompute_paused=True,
        _v2_pending_refresh=True,
        _v2_source_reload_pending=False,
        filtered_records=[1],
        _v2_pause_btn=None,
        _v2_refresh_all_views=lambda records=None: events.append("refresh"),
    )
    _bind_pause_ui(stub)
    MainWindow._v2_unpause_recompute(stub, do_refresh=False)
    assert stub._v2_recompute_paused is False
    assert events == [], "do_refresh=False 不应触发刷新"
    assert stub._v2_pending_refresh is False


def test_toggle_pauses_then_unpauses():
    """_v2_toggle_recompute_pause: 第一次进入暂停(不刷新), 第二次走恢复路径。"""
    events = []
    stub = types.SimpleNamespace(
        _v2_recompute_paused=False,
        _v2_pending_refresh=False,
        _v2_source_reload_pending=False,
        filtered_records=[],
        _v2_pause_btn=None,
        _v2_refresh_all_views=lambda records=None: events.append("refresh"),
    )
    _bind_pause_ui(stub)
    stub._v2_unpause_recompute = types.MethodType(MainWindow._v2_unpause_recompute, stub)
    # 第一次点击 → 暂停
    MainWindow._v2_toggle_recompute_pause(stub)
    assert stub._v2_recompute_paused is True
    assert events == []
    # 第二次点击 → 恢复(无 pending → 不刷)
    MainWindow._v2_toggle_recompute_pause(stub)
    assert stub._v2_recompute_paused is False
