"""C3+ Stage A(信息数据网络): 主数据变更沿依赖链传播。

最高价值 = 关闭真 bug「别机改主数据(供应商/项目/科目/合同/预算/工人)同步下来时, 本机流程仍显旧识别
直到重启」。本测试锁: ①每类主数据有独立指纹; ②同步带来主数据变更 → 只传播变化的那几类(防抖); ③首次
同步只记基线不传播; ④传播分发到与「重算」完全相同的现成重算函数(故传播结果==全量重算, 绝不滞后)。
"""

from __future__ import annotations


def test_master_fingerprints_cover_all_types(loaded_window):
    fp = loaded_window._v2_master_data_fingerprints()
    assert set(fp.keys()) == {"project", "vendor", "cost_code_dict", "contract", "budget", "worker"}
    assert all(isinstance(v, str) and v for v in fp.values())


def test_sync_down_master_change_propagates_only_changed_types(loaded_window, monkeypatch):
    window = loaded_window
    scheduled = []
    monkeypatch.setattr(
        window, "_v2_schedule_master_propagation", lambda types: scheduled.append(set(types))
    )
    monkeypatch.setattr(window, "_v2_refresh_conflict_badge", lambda *a, **k: None)
    # 基线
    window._v2_loaded_master_fingerprints = {
        et: f"{et}0"
        for et in ("project", "vendor", "cost_code_dict", "contract", "budget", "worker")
    }
    # 别机改了 供应商 + 科目字典 同步下来 → 这两类指纹变, 其余不变。
    changed_fp = dict(window._v2_loaded_master_fingerprints)
    changed_fp["vendor"] = "vendorX"
    changed_fp["cost_code_dict"] = "dictX"
    monkeypatch.setattr(window, "_v2_master_data_fingerprints", lambda: changed_fp)

    window._v2_on_background_sync_finished({"pull": {}})
    assert scheduled, "主数据同步下来必须触发传播(否则本机流程显旧识别——真 bug)"
    assert scheduled[0] == {"vendor", "cost_code_dict"}, "只传播变化的那几类, 不动没变的"


def test_first_sync_records_baseline_without_propagating(loaded_window, monkeypatch):
    window = loaded_window
    scheduled = []
    monkeypatch.setattr(
        window, "_v2_schedule_master_propagation", lambda types: scheduled.append(set(types))
    )
    monkeypatch.setattr(window, "_v2_refresh_conflict_badge", lambda *a, **k: None)
    window._v2_loaded_master_fingerprints = None  # 没基线
    window._v2_on_background_sync_finished({"pull": {}})
    assert scheduled == [], "首次同步(无基线)只记基线、不传播"
    assert window._v2_loaded_master_fingerprints is not None


def test_propagation_dispatch_reuses_full_recompute_functions(loaded_window, monkeypatch):
    """传播复用与「重算」完全相同的函数 → 传播结果 == 全量重算(对照校验等于, 绝不算错/滞后)。"""
    window = loaded_window
    calls = []
    monkeypatch.setattr(window, "_v2_reload_cost_code_index", lambda: calls.append("dict"))
    monkeypatch.setattr(window, "_v2_rerecognize_after_master_change", lambda: calls.append("pv"))
    monkeypatch.setattr(window, "_v2_recalc_and_refresh", lambda *a, **k: calls.append("recalc"))
    monkeypatch.setattr(window, "_v2_refresh_grid", lambda *a, **k: None)

    window._v2_pending_master_propagation = {"cost_code_dict", "vendor", "contract"}
    window._v2_run_master_propagation()
    assert "dict" in calls  # 科目字典 → 重识别码/合同/预算/工人
    assert "pv" in calls  # 供应商 → 重建索引 + 重识别未识别流程/供应商
    assert "recalc" in calls  # 合同 → 重算聚合
    # 跑完清空待传播集(防重复)。
    assert window._v2_pending_master_propagation == set()


# ---- bug#2(owner 2026-06-27「暂停重算也卡」): 主数据传播也必须受暂停闸 ----
def test_paused_master_change_accumulates_not_scheduled(loaded_window, monkeypatch):
    """暂停期间主数据变更同步下来 → 只累积待办、**不调度传播**(=暂停真停掉重识别/重对齐/重算)。"""
    window = loaded_window
    scheduled = []
    monkeypatch.setattr(
        window, "_v2_schedule_master_propagation", lambda types: scheduled.append(set(types))
    )
    monkeypatch.setattr(window, "_v2_refresh_conflict_badge", lambda *a, **k: None)
    window._v2_recompute_paused = True
    window._v2_pending_master_propagation = set()
    window._v2_loaded_master_fingerprints = {
        et: f"{et}0"
        for et in ("project", "vendor", "cost_code_dict", "contract", "budget", "worker")
    }
    changed_fp = dict(window._v2_loaded_master_fingerprints)
    changed_fp["vendor"] = "vendorX"
    monkeypatch.setattr(window, "_v2_master_data_fingerprints", lambda: changed_fp)

    window._v2_on_background_sync_finished({"pull": {}})
    assert scheduled == [], "★暂停期间不应调度主数据传播(否则暂停=没用, owner 报'暂停也卡')"
    assert window._v2_pending_master_propagation == {"vendor"}, "★暂停期间累积待办, 解除后补做"


def test_paused_run_master_propagation_early_returns(loaded_window, monkeypatch):
    """安全网: 防抖 timer 暂停前已起、到点触发 → 暂停态下不跑任何重活, 且保留待办。"""
    window = loaded_window
    calls = []
    monkeypatch.setattr(window, "_v2_reload_cost_code_index", lambda: calls.append("dict"))
    monkeypatch.setattr(window, "_v2_rerecognize_after_master_change", lambda: calls.append("pv"))
    monkeypatch.setattr(window, "_v2_recalc_and_refresh", lambda *a, **k: calls.append("recalc"))
    monkeypatch.setattr(window, "_v2_refresh_grid", lambda *a, **k: calls.append("grid"))
    window._v2_recompute_paused = True
    window._v2_pending_master_propagation = {"cost_code_dict", "vendor", "contract"}
    window._v2_run_master_propagation()
    assert calls == [], "★暂停态到点不应跑任何重活(重识别/重对齐/重算/重画)"
    assert window._v2_pending_master_propagation == {
        "cost_code_dict",
        "vendor",
        "contract",
    }, "★保留待办, 解除暂停补做(不丢变更)"


def test_unpause_drains_pending_master_propagation(loaded_window, monkeypatch):
    """解除暂停 → 把暂停期间累积的主数据传播一次性补做(复用 schedule, 结果与从不暂停一致)。"""
    window = loaded_window
    scheduled = []
    monkeypatch.setattr(
        window, "_v2_schedule_master_propagation", lambda types: scheduled.append(set(types))
    )
    monkeypatch.setattr(window, "_v2_update_pause_ui", lambda *a, **k: None)
    window._v2_recompute_paused = True
    window._v2_pending_master_propagation = {"vendor", "contract"}
    window._v2_source_reload_pending = False
    window._v2_pending_refresh = False
    window._v2_unpause_recompute(do_refresh=False)
    assert window._v2_recompute_paused is False
    assert scheduled and scheduled[0] == {"vendor", "contract"}, "★解除暂停应补做累积的主数据传播"
