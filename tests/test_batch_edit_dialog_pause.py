"""修 #11 (卡顿·弹窗内自动批量编辑·2026-06-24): 「上级完整行」弹窗批量编辑模式裁判测试。

owner 实测: 科目视角某拆分行右键「打开上级完整行」→ 弹窗显示该流程跨 10 个项目的所有拆分; 在弹窗里
改任何一格触发整 10 个项目重算 → 严重卡顿。修法: 弹窗打开期间(_v2_batch_edit_dialog_count>0),
编辑**正常写库 + 入 sync_queue + 推拉云端**, 但 _v2_refresh_all_views 短路只记 pending(不重算
主网格/其它弹窗/本弹窗); 全部弹窗关闭(计数归零)且期间有改动 → **一次性**完整刷新一次。

数据安全的结构性论证: 与修#6 同 —— 只在 _v2_refresh_all_views(纯显示编排)加 count>0 守卫; 编辑
写库 / sync_queue / SyncDriver 全不含批量判断 → 不受影响。故只需守卫住「开窗期间不重算 + 关窗算清」。

这里用轻量 stub + 假 finished 信号调用 MainWindow / GridMixin 上的**真实方法**验证, 不起 Qt 应用。

flag COSTFLOW_BATCH_EDIT_DIALOG_PAUSE (默认 1, =0 退回老行为: 每次编辑都全量 refresh)。
"""

from __future__ import annotations

import types

from costflow.app.controllers.grid_controller import GridMixin
from costflow.app.main_window import MainWindow


class _FakeSignal:
    """最小 Qt 信号替身: connect 收集槽, emit 依次调用。"""

    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *a):
        for s in list(self._slots):
            s(*a)


class _FakeDialog:
    def __init__(self):
        self.finished = _FakeSignal()


def _make_stub():
    """构造带真实 enter/exit/refresh_all_views 方法的轻量 stub。返回 (stub, calls)。"""
    calls = []
    stub = types.SimpleNamespace(
        _v2_recompute_paused=False,
        _v2_batch_edit_dialog_count=0,
        _v2_pending_refresh=False,
        filtered_records=[1, 2, 3],
        _v2_refresh_grid=lambda records=None: calls.append(("grid", records)),
        _v2_parent_row_dialogs=[],
        _v2_split_parent_dialogs=[],
        _v2_scoped_dialogs=[],
    )
    stub._v2_enter_batch_edit_dialog = types.MethodType(
        MainWindow._v2_enter_batch_edit_dialog, stub
    )
    stub._v2_exit_batch_edit_dialog = types.MethodType(MainWindow._v2_exit_batch_edit_dialog, stub)
    stub._v2_refresh_all_views = types.MethodType(GridMixin._v2_refresh_all_views, stub)
    return stub, calls


def test_open_dialog_blocks_refresh_during_edits(monkeypatch):
    """弹窗打开 → 期间改 5 格(5 次 refresh_all_views)主网格 0 次重建, 只记 pending。"""
    monkeypatch.delenv("COSTFLOW_BATCH_EDIT_DIALOG_PAUSE", raising=False)
    stub, calls = _make_stub()
    dlg = _FakeDialog()
    stub._v2_enter_batch_edit_dialog(dlg)
    assert stub._v2_batch_edit_dialog_count == 1
    for _ in range(5):
        stub._v2_refresh_all_views(stub.filtered_records)
    assert calls == [], "弹窗打开期间不应重建主网格"
    assert stub._v2_pending_refresh is True


def test_close_dialog_triggers_one_refresh(monkeypatch):
    """关窗(计数归零)→ 把这期间的改动一次性算清(refresh_grid 恰好 1 次, 带当前 filtered_records)。"""
    monkeypatch.delenv("COSTFLOW_BATCH_EDIT_DIALOG_PAUSE", raising=False)
    stub, calls = _make_stub()
    dlg = _FakeDialog()
    stub._v2_enter_batch_edit_dialog(dlg)
    for _ in range(5):
        stub._v2_refresh_all_views(stub.filtered_records)
    assert calls == []
    dlg.finished.emit(0)  # 关窗
    assert stub._v2_batch_edit_dialog_count == 0
    assert calls == [("grid", [1, 2, 3])], "关窗应只触发一次完整刷新"
    assert stub._v2_pending_refresh is False


def test_two_dialogs_count_and_flush(monkeypatch):
    """两个弹窗: 关第一个仍暂停, 关第二个(归零)才刷新。"""
    monkeypatch.delenv("COSTFLOW_BATCH_EDIT_DIALOG_PAUSE", raising=False)
    stub, calls = _make_stub()
    a, b = _FakeDialog(), _FakeDialog()
    stub._v2_enter_batch_edit_dialog(a)
    stub._v2_enter_batch_edit_dialog(b)
    assert stub._v2_batch_edit_dialog_count == 2
    stub._v2_refresh_all_views(stub.filtered_records)  # 改一格
    assert calls == []
    a.finished.emit(0)  # 关 A → 仍有 B 打开
    assert stub._v2_batch_edit_dialog_count == 1
    assert calls == [], "还有弹窗开着, 不应刷新"
    b.finished.emit(0)  # 关 B → 归零 → flush
    assert stub._v2_batch_edit_dialog_count == 0
    assert calls == [("grid", [1, 2, 3])]


def test_no_dialog_normal_refresh(monkeypatch):
    """没开弹窗时编辑应立即刷新(老行为完全保留)。"""
    monkeypatch.delenv("COSTFLOW_BATCH_EDIT_DIALOG_PAUSE", raising=False)
    stub, calls = _make_stub()
    stub._v2_refresh_all_views(stub.filtered_records)
    assert calls == [("grid", [1, 2, 3])], "没开弹窗时编辑应立即刷新"


def test_close_without_edits_no_refresh(monkeypatch):
    """开窗但没改任何格 → 关窗不做无谓刷新(pending 一直 False)。"""
    monkeypatch.delenv("COSTFLOW_BATCH_EDIT_DIALOG_PAUSE", raising=False)
    stub, calls = _make_stub()
    dlg = _FakeDialog()
    stub._v2_enter_batch_edit_dialog(dlg)
    dlg.finished.emit(0)
    assert stub._v2_batch_edit_dialog_count == 0
    assert calls == [], "没改东西关窗不该无谓刷新"


def test_flag_off_disables_batch_mode(monkeypatch):
    """flag=0 → enter 是 no-op, 不进批量模式, 编辑立即刷新(老行为)。"""
    monkeypatch.setenv("COSTFLOW_BATCH_EDIT_DIALOG_PAUSE", "0")
    stub, calls = _make_stub()
    dlg = _FakeDialog()
    stub._v2_enter_batch_edit_dialog(dlg)
    assert stub._v2_batch_edit_dialog_count == 0, "flag=0 时不进批量模式"
    stub._v2_refresh_all_views(stub.filtered_records)
    assert calls == [("grid", [1, 2, 3])], "flag=0 时编辑立即刷新"


def test_pause_and_batch_independent(monkeypatch):
    """修#6 暂停 与 修#11 批量 互不冲突: 暂停状态下即便 flag=0(批量关), refresh 仍被暂停拦。"""
    monkeypatch.setenv("COSTFLOW_BATCH_EDIT_DIALOG_PAUSE", "0")
    stub, calls = _make_stub()
    stub._v2_recompute_paused = True
    stub._v2_refresh_all_views(stub.filtered_records)
    assert calls == [], "暂停态下不论批量开关, 都不重算"
    assert stub._v2_pending_refresh is True
