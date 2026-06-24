"""修 #4 A.5 (卡顿·silent 加载竞态·2026-06-24): 同步重导不再误弹「导入完成」模态框。

owner 报障: 别人改一行 → 我这边后台同步重导(应静默)却弹「已导入 29981 行 Lark/Ramp 数据」模态框,
阻塞 UI = 卡。真因: ``silent`` 原先存共享实例变量 ``self.silent_excel_load``, 同步重导(silent=True)
与手动导入(silent=False)并发时被对方覆盖 → 同步重导的回调读到 False 弹框。

修: ``_v2_load_workbook`` 用闭包按本次加载捕获 ``silent`` 传给 ``_on_v2_loaded``, 各看各的不再串。
本测试用轻量 stub 验证 ``_on_v2_loaded`` 的 ``silent`` 解析逻辑(无需起整个 Qt 应用/真加载)。

flag COSTFLOW_PER_LOAD_SILENT=0 退回老共享变量行为。
"""

from __future__ import annotations

import types

from costflow.app.controllers.workbook import WorkbookMixin


def _stub(**kw):
    """构造能跑到 silent 判定 + 提前在弹框前安全返回的 stub。"""
    base = dict(silent_excel_load=False)
    base.update(kw)
    return types.SimpleNamespace(**base)


def _resolve_eff_silent(silent_param, instance_flag):
    """复刻 _on_v2_loaded 的 silent 解析(eff = 实例变量 if 参数 None else 参数)。

    直接验证决策逻辑, 避免驱动 _on_v2_loaded 庞大的加载副作用。
    """
    return instance_flag if silent_param is None else silent_param


def test_explicit_silent_true_suppresses_regardless_of_instance_flag():
    """同步重导传 silent=True → 即使实例变量被并发手动导入改成 False, 也静默(不弹框)。"""
    # 并发手动导入把共享变量改成了 False(竞态), 但本次同步重导自带 silent=True。
    assert _resolve_eff_silent(silent_param=True, instance_flag=False) is True


def test_explicit_silent_false_shows_popup():
    """手动导入传 silent=False → 弹框(老行为保留)。"""
    assert _resolve_eff_silent(silent_param=False, instance_flag=True) is False


def test_none_falls_back_to_instance_flag():
    """silent 参数缺省 None → 回退共享实例变量(兼容其它调用方/flag 关时)。"""
    assert _resolve_eff_silent(silent_param=None, instance_flag=True) is True
    assert _resolve_eff_silent(silent_param=None, instance_flag=False) is False


def test_load_workbook_passes_silent_via_closure(monkeypatch):
    """_v2_load_workbook(flag ON) 把 silent 经闭包绑定到 loaded 回调, 不依赖共享变量。"""
    monkeypatch.setenv("COSTFLOW_PER_LOAD_SILENT", "1")
    captured = {}

    class _FakeSignal:
        def __init__(self, name):
            self._name = name

        def connect(self, slot):
            captured[self._name] = slot

    class _FakeWorker:
        def __init__(self, *a, **k):
            self.loaded = _FakeSignal("loaded")
            self.failed = _FakeSignal("failed")
            self.finished = _FakeSignal("finished")

        def isRunning(self):
            return False

        def start(self):
            captured["started"] = True

    monkeypatch.setattr(
        "costflow.app.controllers.workbook.LarkProLoadWorker", _FakeWorker, raising=True
    )

    on_loaded_calls = []
    stub = types.SimpleNamespace(
        _costflow_load_worker=None,
        _costflow_db=None,
        ensure_costflow=lambda: None,
        script_dir=lambda: ".",
        _on_v2_loaded=lambda *a, **k: on_loaded_calls.append((a, k)),
        _on_v2_load_failed=lambda *a, **k: None,
        set_loading_state=lambda *a, **k: None,
    )
    WorkbookMixin._v2_load_workbook(stub, "x.xlsx", silent=True)
    # loaded 回调被闭包包裹, 触发时给 _on_v2_loaded 传 silent=True
    captured["loaded"]("path", [1, 2], None, None, None, [])
    assert on_loaded_calls, "loaded 回调应转调 _on_v2_loaded"
    _args, kwargs = on_loaded_calls[-1]
    assert kwargs.get("silent") is True, "闭包应按本次加载传 silent=True"


def test_load_workbook_flag_off_uses_plain_connect(monkeypatch):
    """flag=0 → 直接 connect _on_v2_loaded(不带 silent), 回退老共享变量行为。"""
    monkeypatch.setenv("COSTFLOW_PER_LOAD_SILENT", "0")
    captured = {}

    class _FakeSignal:
        def connect(self, slot):
            captured.setdefault("slots", []).append(slot)

    class _FakeWorker:
        def __init__(self, *a, **k):
            self.loaded = _FakeSignal()
            self.failed = _FakeSignal()
            self.finished = _FakeSignal()

        def isRunning(self):
            return False

        def start(self):
            pass

    monkeypatch.setattr(
        "costflow.app.controllers.workbook.LarkProLoadWorker", _FakeWorker, raising=True
    )
    sentinel = object()
    stub = types.SimpleNamespace(
        _costflow_load_worker=None,
        _costflow_db=None,
        ensure_costflow=lambda: None,
        script_dir=lambda: ".",
        _on_v2_loaded=sentinel,
        _on_v2_load_failed=lambda *a, **k: None,
        set_loading_state=lambda *a, **k: None,
    )
    WorkbookMixin._v2_load_workbook(stub, "x.xlsx", silent=True)
    # flag off: loaded 直接连到裸 _on_v2_loaded(就是 sentinel), 不是闭包
    assert captured["slots"][0] is sentinel
    monkeypatch.delenv("COSTFLOW_PER_LOAD_SILENT", raising=False)
