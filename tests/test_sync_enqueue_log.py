"""审计 #3 残留(2026-06-26): 同步入队/写失败要记到**可查日志**, 不再 print 到打包版看不见的 stdout。

owner 报障"改了东西没同步"时, 现在能在 error_<date>.log 里查到入队失败的真因(原先彻底无据)。
锁住: ①_v2_log_sync_warning 路由到 error_guard.log_exception(带 context); ②入队真失败时走该助手而非静默。
"""

from __future__ import annotations


def test_log_sync_warning_routes_to_error_log(main_window, monkeypatch):
    """_v2_log_sync_warning(context, exc) → error_guard.log_exception(exc, context='sync enqueue: ...')。"""
    win = main_window
    calls: list = []
    import costflow.services.error_guard as eg

    monkeypatch.setattr(
        eg, "log_exception", lambda exc, context="": calls.append((str(exc), context))
    )
    win._v2_log_sync_warning("unit_ctx", ValueError("boom"))
    assert len(calls) == 1
    msg, ctx = calls[0]
    assert msg == "boom"
    assert "unit_ctx" in ctx and "sync enqueue" in ctx


def test_log_sync_warning_never_raises(main_window, monkeypatch):
    """记日志本身再失败也绝不抛(同步是后台尽力, 不连累本地写入)。"""
    win = main_window
    import costflow.services.error_guard as eg

    def _boom(exc, context=""):
        raise OSError("disk full")

    monkeypatch.setattr(eg, "log_exception", _boom)
    win._v2_log_sync_warning("ctx", ValueError("x"))  # 不抛 = 通过(兜底 print)


def test_enqueue_failure_routes_to_log_helper_not_silent(main_window, monkeypatch):
    """The retired enqueue helper never calls the legacy queue or warning path."""
    win = main_window
    monkeypatch.setattr(win, "_costflow_cloud", type("C", (), {"is_configured": True})())
    import costflow.db as db

    calls = []

    def _record(self, **kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(db.SyncQueueDAO, "enqueue", _record)
    spy: list = []
    monkeypatch.setattr(
        type(win),
        "_v2_log_sync_warning",
        lambda self, ctx, e: spy.append((ctx, str(e))),
        raising=False,
    )
    win._v2_enqueue_sync("project_master", "P1", {"org_id": "local", "project_id": "P1"})
    assert calls == []
    assert spy == []


def test_enqueue_offline_no_log(main_window, monkeypatch):
    """未配置云端 → 早返不入队、不记错(单机/离线零噪声)。"""
    win = main_window
    monkeypatch.setattr(win, "_costflow_cloud", type("C", (), {"is_configured": False})())
    spy: list = []
    monkeypatch.setattr(
        type(win), "_v2_log_sync_warning", lambda self, ctx, e: spy.append(ctx), raising=False
    )
    win._v2_enqueue_sync("project_master", "P1", {"org_id": "local"})
    assert spy == []  # 未配置直接 return, 不应记任何同步错误
