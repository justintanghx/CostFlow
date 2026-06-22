"""更新后强制完整重算的接线守卫(owner 2026-06-23)。

软件更新可能改了算法/代码; 若只更新不重算, 界面显示的还是旧逻辑算出的数(错的)。这些测试钉死:
①版本变化(或全新库)→ ensure_costflow 标记挂起重算; ②版本一致 → 不重算; ③挂起时数据加载完成 →
自动以 auto=True 调完整重拆并消费挂起标记; ④重算完成才记下当前版本号。
"""

from __future__ import annotations

from costflow import __version__
from costflow.db import SettingsDAO


def test_fresh_db_marks_recompute_pending(main_window):
    """全新库没存过 app.recompute_version → ensure_costflow 应标记挂起重算。"""
    assert main_window._v2_pending_version_recompute is True


def test_same_version_no_pending(qapp, tmp_path, monkeypatch):
    """已存的版本号 == 当前版本 → 不标记重算(避免每次启动都重算)。"""
    import CostFlow

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    window = CostFlow.MainWindow()
    window.ensure_db_only()  # 先开库
    SettingsDAO(window._costflow_db).set("app.recompute_version", __version__)
    window.ensure_costflow()  # 读到一致版本 → 不挂起
    try:
        assert window._v2_pending_version_recompute is False
    finally:
        window.close()


def test_old_version_marks_pending(qapp, tmp_path, monkeypatch):
    """已存的版本号 != 当前(=更新过)→ 标记挂起重算。"""
    import CostFlow

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    window = CostFlow.MainWindow()
    window.ensure_db_only()
    SettingsDAO(window._costflow_db).set("app.recompute_version", "0.0.0-old")
    window.ensure_costflow()
    try:
        assert window._v2_pending_version_recompute is True
    finally:
        window.close()


def test_pending_triggers_force_resplit_on_load(main_window, sample_workbook, monkeypatch):
    """挂起重算时, 数据加载完成(_on_v2_loaded)应以 auto=True 调 force_resplit, 并消费挂起标记。"""
    from costflow.workers.load_worker import load_workbook_bundle

    window = main_window
    assert window._v2_pending_version_recompute is True  # 全新库

    calls = []
    monkeypatch.setattr(window, "_v2_force_resplit", lambda auto=False: calls.append(auto))
    # 同时确认常规增量预计算被跳过(走了重算分支)。
    normal = []
    monkeypatch.setattr(
        window, "_maybe_start_split_precompute", lambda *a, **k: normal.append(a) or False
    )

    window.silent_excel_load = True
    window._costflow_split_cache = None
    bundle = load_workbook_bundle(sample_workbook, window.script_dir(), window._costflow_db)
    window._on_v2_loaded(
        bundle.path,
        bundle.records,
        bundle.cost_codes,
        bundle.projects,
        bundle.vendors,
        bundle.warnings,
        bundle.split_engine,
    )
    assert calls == [True]  # force_resplit 被以 auto=True 调了一次
    assert normal == []  # 常规增量预计算被跳过(没重复)
    assert window._v2_pending_version_recompute is False  # 挂起标记被消费


def test_not_pending_uses_normal_precompute(qapp, tmp_path, monkeypatch, sample_workbook):
    """版本一致(非挂起)时, 加载走常规增量预计算, 不调 force_resplit。"""
    import CostFlow
    from costflow.workers.load_worker import load_workbook_bundle

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    window = CostFlow.MainWindow()
    window.ensure_db_only()
    SettingsDAO(window._costflow_db).set("app.recompute_version", __version__)
    window.ensure_costflow()
    try:
        assert window._v2_pending_version_recompute is False
        forced = []
        normal = []
        monkeypatch.setattr(window, "_v2_force_resplit", lambda auto=False: forced.append(auto))
        monkeypatch.setattr(
            window, "_maybe_start_split_precompute", lambda *a, **k: normal.append(a) or False
        )
        window.silent_excel_load = True
        window._costflow_split_cache = None
        bundle = load_workbook_bundle(sample_workbook, window.script_dir(), window._costflow_db)
        window._on_v2_loaded(
            bundle.path,
            bundle.records,
            bundle.cost_codes,
            bundle.projects,
            bundle.vendors,
            bundle.warnings,
            bundle.split_engine,
        )
        assert forced == []  # 没触发强制重算
        assert len(normal) == 1  # 走了常规增量预计算
    finally:
        window.close()


def test_store_recompute_version(main_window):
    """_v2_store_recompute_version 把当前 __version__ 写入 app.recompute_version。"""
    window = main_window
    SettingsDAO(window._costflow_db).set("app.recompute_version", "0.0.0")
    window._v2_store_recompute_version()
    assert SettingsDAO(window._costflow_db).get("app.recompute_version") == __version__


# ---- 对抗审查(2026-06-23)红线守卫: 版本号只在「完整重算真正完成」时写, 失败/无关 worker 绝不写 ----


def test_finished_full_recompute_stores_version(main_window):
    """完整重算 worker 成功完成 → 记下当前版本号。"""
    window = main_window
    SettingsDAO(window._costflow_db).set("app.recompute_version", "0.0.0-old")
    window._v2_full_recompute_in_flight = True
    window._v2_recompute_kind = "version"
    window._on_split_precompute_finished(10, 20)
    assert window._v2_full_recompute_in_flight is False
    assert window._v2_recompute_kind is None
    assert SettingsDAO(window._costflow_db).get("app.recompute_version") == __version__


def test_failed_recompute_does_not_store_version(main_window):
    """完整重算 worker **失败** → 清 in_flight 标志且**绝不记版本**(让下次启动重试)。"""
    window = main_window
    SettingsDAO(window._costflow_db).set("app.recompute_version", "0.0.0-old")
    window._v2_full_recompute_in_flight = True
    window._v2_recompute_kind = "version"
    window._on_split_precompute_failed("boom")
    assert window._v2_full_recompute_in_flight is False
    assert window._v2_recompute_kind is None
    # 版本号必须保持旧值——失败不算重算完成
    assert SettingsDAO(window._costflow_db).get("app.recompute_version") == "0.0.0-old"


def test_unrelated_finished_after_failure_does_not_store(main_window):
    """失败清标志后, 随后一个普通(非完整重算)worker 完成不会误记版本(堵共享回调误消费)。"""
    window = main_window
    SettingsDAO(window._costflow_db).set("app.recompute_version", "0.0.0-old")
    window._v2_full_recompute_in_flight = True
    window._on_split_precompute_failed("boom")  # 清标志, in_flight→False
    window._on_split_precompute_finished(10, 20)  # 普通完成, in_flight 已 False
    assert SettingsDAO(window._costflow_db).get("app.recompute_version") == "0.0.0-old"


def test_concurrent_worker_guard_blocks_second(main_window):
    """已有重拆 worker 在跑时, _maybe_start_split_precompute 早退, 不另起第二个(防并发覆盖/误消费)。"""
    window = main_window

    class _Running:
        def isRunning(self):
            return True

    window._split_precompute_worker = _Running()
    window._costflow_split_cache = object()
    window._costflow_split_engine = object()
    window._costflow_records = [object()]
    started = window._maybe_start_split_precompute(
        "SQLite:flow_transactions", window._costflow_records
    )
    assert started is False
