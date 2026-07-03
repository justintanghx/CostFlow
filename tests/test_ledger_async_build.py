"""perf bug#1: 合同台账后台异步 build 的 worker 生命周期闸(令牌弃陈旧 / 取消 / 子窗口同步)。

异步路径本身需 Qt 事件循环, 此处只钉死最易错的纯逻辑: ①should_async 门控(导出/子窗口→同步)
②done 槽令牌不匹配/None 取消→不贴, 匹配→贴。APPLY 段是从原同步分支**逐字抽出**(行为不变),
其正确性由 build_contract_ledger_rows 既有测 + 同步 fallback 保证; EXE 异步路径 owner 真机验收。
"""

from __future__ import annotations

from costflow.services.scoped_views import Scope


def _stub():
    from costflow.app.controllers.grid_controller import GridMixin

    class _LedgerStub(GridMixin):
        pass

    return _LedgerStub()


def test_ledger_should_async_gates():
    w = _stub()
    # 显式置全部依赖属性(避免未初始化 MainWindow 存根上 getattr-miss 触发 Qt 报错; 生产已 init 无此问题)。
    w._v2_export_in_progress = False
    w._v2_parent_row_dialogs = None
    w._v2_split_parent_dialogs = None
    w._v2_scoped_dialogs = None
    assert w._v2_ledger_should_async() is True  # 无导出、无子窗口 → 异步
    w._v2_export_in_progress = True
    assert w._v2_ledger_should_async() is False  # 导出期间一律同步(防截图读空网格)
    w._v2_export_in_progress = False
    w._v2_parent_row_dialogs = ["dlg"]
    assert w._v2_ledger_should_async() is False  # 有子窗口 → 同步(防回调时机错位)


def test_ledger_done_discards_stale_and_cancelled():
    w = _stub()
    applied = []
    w._v2_apply_contract_ledger_rows = lambda rows, recs: applied.append(rows)
    w._v2_refresh_token = 7
    w._v2_ledger_build_records = []
    # 陈旧令牌(用户又改/又切)→ 丢弃, 不贴。
    w._v2_on_contract_ledger_build_done(5, ["stale"])
    assert applied == []
    # None(worker 被取消)→ 不贴。
    w._v2_on_contract_ledger_build_done(7, None)
    assert applied == []
    # 令牌匹配 + 有结果 → 贴。
    w._v2_on_contract_ledger_build_done(7, ["fresh"])
    assert applied == [["fresh"]]


def test_ledger_done_discards_scope_changed_result():
    w = _stub()
    applied = []
    w._v2_apply_contract_ledger_rows = lambda rows, recs: applied.append(rows)
    w._v2_refresh_token = 7
    w._v2_ledger_build_records = []
    w._nav_scope = Scope("project_id", "P2")
    w._v2_ledger_build_scope_sig = ("project_id", ("P1",))

    w._v2_on_contract_ledger_build_done(7, ["old-scope"])

    assert applied == []
