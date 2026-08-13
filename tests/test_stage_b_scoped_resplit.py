"""C3+ Stage B(信息数据网络): 源流程同步只重拆「变化来源」的记录。

owner #3 红线 = 正确(永远最新)> 快。Stage B 的优化**必须**逐字节等价全量重拆: 当同步只改了某几个
源、且识别输入(项目/供应商/科目字典)与拆分算法版本都没变时, 未变来源的流程内容逐字节未变, 其拆分
(及烘焙其中的识别)与全量重拆完全相同 → 只重拆变化来源, 跳过其余, 结果不变、不滞后。

本测试锁:
  ① ``record_ids_for_sources`` 精确返回「变化来源」现有行的 record_id(不含其它源)。
  ② ``staleness_is_source_content_only`` 仅在算法版本+字典指纹都相同(过期纯来自源内容)时放行;
     版本升级 / 字典变更 / 非 sqlite 形态 → 一律 False(退回全量, 绝不漏算)。
  ③ 同步钩子仅在「源内容变 + 未改识别输入主数据 + 已有主数据基线」时才设窄化提示, 否则全量。
  ④ ``_v2_scope_resplit_to_synced_sources`` 只重拆变化来源记录, 一次性消费提示, 安全条件不满足退回全量。
"""

from __future__ import annotations

import types

from costflow.db import SettingsDAO
from costflow.schema import record_id_for_key
from costflow.services import business_api_read_models as read_models
from costflow.services.split_cache import (
    record_ids_for_sources,
    staleness_is_recognition_only,
    staleness_is_source_content_only,
)


def _insert_flow(db, record_key: str, source_key: str, ts: float = 1.0) -> None:
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "0")
    db.execute(
        "INSERT INTO flow_transactions(record_key, source_key, imported_at, updated_at) "
        "VALUES(?,?,?,?)",
        (record_key, source_key, ts, ts),
    )


# ── ① record_ids_for_sources: 精确范围 ──────────────────────────────────────
def test_record_ids_for_sources_scopes_to_changed_sources(main_window):
    db = main_window._costflow_db
    _insert_flow(db, "speed::1", "speed")
    _insert_flow(db, "speed::2", "speed")
    _insert_flow(db, "ramp::1", "ramp")

    ids = record_ids_for_sources(db, ["speed"])
    assert ids == {record_id_for_key("speed::1"), record_id_for_key("speed::2")}
    assert record_id_for_key("ramp::1") not in ids  # 没变的源不在范围内

    both = record_ids_for_sources(db, ["speed", "ramp"])
    assert record_id_for_key("ramp::1") in both
    assert record_ids_for_sources(db, []) == set()  # 空 → 空


# ── ② staleness_is_source_content_only: 安全闸 ──────────────────────────────
def test_staleness_source_content_only_guard():
    # 7 段: version|sqlite|flow_count|imported_mx|fp_hash|dict_fp|ledger_fp
    base = "split-rules-v17|sqlite|100|5.0|10|3:9|L1"
    # 只有源字段(行数/导入时间/源指纹)不同, 版本+字典+台账相同 → 纯源内容变化 → 放行窄化。
    src_only = "split-rules-v17|sqlite|120|7.0|12|3:9|L1"
    assert staleness_is_source_content_only(base, src_only) is True

    # 算法版本变(app 升级换了拆分规则)→ 任意记录都可能变 → 必须全量。
    assert (
        staleness_is_source_content_only(base, "split-rules-v18|sqlite|100|5.0|10|3:9|L1") is False
    )
    # 科目字典指纹变(Cost Code 识别输入变)→ 任意记录识别都可能变 → 必须全量。
    assert (
        staleness_is_source_content_only(base, "split-rules-v17|sqlite|100|5.0|10|4:11|L1") is False
    )
    # ★审计 A2: 合同台账指纹(idx6 ledger_fp)变 → 向合同对齐目标可能变 → 必须全量(否则双计)。
    assert (
        staleness_is_source_content_only(base, "split-rules-v17|sqlite|100|5.0|10|3:9|L2") is False
    )
    # 旧 6 段指纹(无 ledger_fp)→ 不能证明安全 → False(保守)。
    assert staleness_is_source_content_only(base, "split-rules-v17|sqlite|100|5.0|10|3:9") is False
    # 非 sqlite 形态(文件指纹)/ 空 → 不能证明安全 → False。
    assert staleness_is_source_content_only(base, "split-rules-v17|123|456|abcdef") is False
    assert staleness_is_source_content_only("", base) is False


# ── P3 staleness_is_recognition_only: 仅识别输入(字典/台账)变 → 可增量重识别 ──────
def test_staleness_recognition_only_guard():
    # 7 段: version|sqlite|flow_count|imported_mx|fp_hash|dict_fp|ledger_fp
    base = "split-rules-v19|sqlite|100|5.0|10|3:9|3:9,2:8"
    # 仅 dict_fp(idx5)变, 版本+源三段+ledger 同 → 识别输入变 → True(可秒级增量重识别)。
    assert (
        staleness_is_recognition_only(base, "split-rules-v19|sqlite|100|5.0|10|4:11|3:9,2:8")
        is True
    )
    # 仅 ledger_fp(idx6)变 → True。
    assert (
        staleness_is_recognition_only(base, "split-rules-v19|sqlite|100|5.0|10|3:9|4:11,2:8")
        is True
    )
    # dict_fp + ledger_fp 同帧都变(一次同步同时改字典+台账)→ 仍 True(hole#6: 必须判 True 走增量)。
    assert (
        staleness_is_recognition_only(base, "split-rules-v19|sqlite|100|5.0|10|4:11|4:11,2:8")
        is True
    )

    # 算法版本变(app 升级)→ 结构可能变 → False(必全量, 危险方向绝不能放行)。
    assert (
        staleness_is_recognition_only(base, "split-rules-v20|sqlite|100|5.0|10|4:11|3:9,2:8")
        is False
    )
    # 源内容三段任一变(flow_count / imported_mx / fp_hash)→ 结构可能变 → False。
    assert (
        staleness_is_recognition_only(base, "split-rules-v19|sqlite|120|5.0|10|4:11|3:9,2:8")
        is False
    )
    assert (
        staleness_is_recognition_only(base, "split-rules-v19|sqlite|100|7.0|10|4:11|3:9,2:8")
        is False
    )
    assert (
        staleness_is_recognition_only(base, "split-rules-v19|sqlite|100|5.0|12|4:11|3:9,2:8")
        is False
    )

    # 指纹完全相同(没过期)→ False(无需任何动作, 由 status.fresh 处理)。
    assert staleness_is_recognition_only(base, base) is False
    # 纯源内容变(dict/ledger 同)→ 这是 source_content_only 的活, recognition_only 应 False(互斥)。
    assert (
        staleness_is_recognition_only(base, "split-rules-v19|sqlite|120|7.0|12|3:9|3:9,2:8")
        is False
    )
    # 非 sqlite / 段数<7 / 空 → False。
    assert staleness_is_recognition_only(base, "split-rules-v19|123|456|abcdef") is False
    assert staleness_is_recognition_only(base, "split-rules-v19|sqlite|100|5.0|10|4:11") is False
    assert staleness_is_recognition_only("", base) is False


# ── ③ 同步钩子: 只在识别输入未变时设窄化提示 ──────────────────────────────
def _arm_sync_window(window, monkeypatch):
    """让 _v2_on_background_sync_finished 走到源重拆分支而不真重载: 捕获 load_default_excel。"""
    calls: list = []
    import_calls: list[tuple[str, str]] = []
    from costflow.db import SettingsDAO

    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    window.refresh_pending = {"speed"}
    window.refresh_successes = []
    window.refresh_results = {}
    monkeypatch.setattr(window, "_set_source_meta", lambda *a, **k: None)
    monkeypatch.setattr(window, "update_lark_refresh_stage", lambda *a, **k: None)
    monkeypatch.setattr(window, "set_source_refresh_progress", lambda *a, **k: None)
    monkeypatch.setattr(window, "_start_next_lark_source_refresh", lambda *a, **k: None)
    monkeypatch.setattr(window, "finish_combined_refresh_if_ready", lambda *a, **k: None)
    monkeypatch.setattr(
        window, "_start_business_api_flow_projection_refresh", lambda: calls.append("projection")
    )
    monkeypatch.setattr(window, "schedule_refresh_reload", lambda: calls.append("reload"))
    monkeypatch.setattr(
        type(window), "load_default_excel", lambda self, **k: calls.append(1), raising=False
    )
    monkeypatch.setattr(window, "_v2_refresh_conflict_badge", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(window, "_v2_schedule_master_propagation", lambda *a, **k: None)
    monkeypatch.setattr(
        window,
        "_import_source_artifact_manual",
        lambda source_key, *, artifact_path, refresh_after: (
            import_calls.append((source_key, artifact_path)) or True
        ),
    )
    # 强制走重载路径(源指纹「未加载」→ 不提前 return)。
    window._v2_loaded_source_fingerprint = None
    return calls, import_calls


def _set_master_baseline(window):
    types_ = ("project", "vendor", "cost_code_dict", "contract", "budget", "worker")
    window._v2_loaded_master_fingerprints = {et: f"{et}0" for et in types_}


def test_sync_sets_hint_when_only_non_recognition_master_changed(main_window, monkeypatch):
    win = main_window
    calls, import_calls = _arm_sync_window(win, monkeypatch)
    _set_master_baseline(win)
    # 别机只改了「预算」(不是识别输入: budget 仅影响金额, 不影响识别码)+ 改了 speed 源数据。
    # (审计 A2: contract/worker 已纳入识别输入——它们影响向合同对齐/工种码——故不能再当非识别示例。)
    changed = dict(win._v2_loaded_master_fingerprints)
    changed["budget"] = "budgetX"
    monkeypatch.setattr(win, "_v2_master_data_fingerprints", lambda: changed)

    win.on_source_refresh_succeeded("speed", "", "")
    assert import_calls == [("speed", "")]
    assert calls == ["projection", "reload"]
    # 识别输入(项目/供应商/字典/合同/工人)没变 → 设窄化提示, 只重拆 speed。
    assert not hasattr(win, "_v2_on_background_sync_finished")


def test_sync_no_hint_when_recognition_input_master_changed(main_window, monkeypatch):
    win = main_window
    calls, import_calls = _arm_sync_window(win, monkeypatch)
    _set_master_baseline(win)
    # 别机改了「供应商」(识别输入)+ 改了 speed 源 → 未变来源的识别也可能变 → 必须全量。
    changed = dict(win._v2_loaded_master_fingerprints)
    changed["vendor"] = "vendorX"
    monkeypatch.setattr(win, "_v2_master_data_fingerprints", lambda: changed)

    win.on_source_refresh_succeeded("speed", "", "")
    assert import_calls == [("speed", "")]
    assert calls == ["projection", "reload"]
    assert not hasattr(win, "_v2_on_background_sync_finished")


def test_sync_no_hint_on_first_sync_without_baseline(main_window, monkeypatch):
    win = main_window
    calls, import_calls = _arm_sync_window(win, monkeypatch)
    win._v2_loaded_master_fingerprints = None  # 首次同步, 无基线
    monkeypatch.setattr(
        win,
        "_v2_master_data_fingerprints",
        lambda: {et: f"{et}0" for et in ("project", "vendor", "cost_code_dict")},
    )
    win.on_source_refresh_succeeded("speed", "", "")
    assert import_calls == [("speed", "")]
    assert calls == ["projection", "reload"]


# ── ④ _v2_scope_resplit_to_synced_sources: 窄化 + 一次性消费 + 安全退回 ──────
class _FakeCache:
    def __init__(self, cached_fp: str):
        self._fp = cached_fp

    def cached_fingerprint(self, _path: str) -> str:
        return self._fp


def _records(*record_keys):
    return [types.SimpleNamespace(record_id=record_id_for_key(rk)) for rk in record_keys]


def test_scope_resplit_narrows_to_changed_source_and_consumes_hint(main_window):
    win = main_window
    db = win._costflow_db
    _insert_flow(db, "speed::1", "speed")
    _insert_flow(db, "speed::2", "speed")
    _insert_flow(db, "ramp::1", "ramp")
    records = _records("speed::1", "speed::2", "ramp::1")

    # 当前与已落盘指纹只差源字段(纯源内容变化, 版本/字典/台账 idx6 相同)→ 允许窄化。
    win._costflow_split_fingerprint = "split-rules-v17|sqlite|3|9.0|9|0|L0"
    cache = _FakeCache("split-rules-v17|sqlite|2|5.0|7|0|L0")
    win._v2_sync_changed_sources = {"speed"}

    scoped = win._v2_scope_resplit_to_synced_sources(
        cache, "SQLite:flow_transactions", records, set()
    )
    rids = {r.record_id for r in scoped}
    assert rids == {record_id_for_key("speed::1"), record_id_for_key("speed::2")}
    assert record_id_for_key("ramp::1") not in rids  # 没变的源不重拆

    # 提示一次性消费: 第二次调用没有提示 → 返回 None(调用方退回全量)。
    assert win._v2_sync_changed_sources is None
    assert win._v2_scope_resplit_to_synced_sources(cache, "x", records, set()) is None


def test_scope_resplit_excludes_frozen_user_modified(main_window):
    win = main_window
    db = win._costflow_db
    _insert_flow(db, "speed::1", "speed")
    _insert_flow(db, "speed::2", "speed")
    records = _records("speed::1", "speed::2")
    win._costflow_split_fingerprint = "split-rules-v17|sqlite|2|9.0|9|0|L0"
    cache = _FakeCache("split-rules-v17|sqlite|2|5.0|7|0|L0")
    win._v2_sync_changed_sources = {"speed"}

    frozen = {record_id_for_key("speed::1")}  # 手改行整记录冻结, 绝不被自动重拆覆盖
    scoped = win._v2_scope_resplit_to_synced_sources(cache, "x", records, frozen)
    assert {r.record_id for r in scoped} == {record_id_for_key("speed::2")}


def test_scope_resplit_falls_back_to_full_on_version_bump(main_window):
    win = main_window
    db = win._costflow_db
    _insert_flow(db, "speed::1", "speed")
    records = _records("speed::1")
    # 算法版本变 → 不是纯源内容变化 → 必须全量(返回 None)。
    win._costflow_split_fingerprint = "split-rules-v18|sqlite|1|9.0|9|0"
    cache = _FakeCache("split-rules-v17|sqlite|1|5.0|7|0")
    win._v2_sync_changed_sources = {"speed"}
    assert win._v2_scope_resplit_to_synced_sources(cache, "x", records, set()) is None
    assert win._v2_sync_changed_sources is None  # 即便退回也已消费提示
