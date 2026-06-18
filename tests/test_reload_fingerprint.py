"""C0(owner 2026-06-18「软件频繁后台导入卡顿, 云端/别人数据都没变」)回归测试。

后台同步完成后, 旧逻辑只要 pull 报 ``source_applied``/``split_applied`` 非空就 ``load_default_excel``
全量重导(开机 converge 全量重拉/别机 ping-pong 会反复触发)→ 频繁「正在后台导入」卡 UI。
C0 加「派生源数据内容指纹」闸: 指纹没变 = 跳过重导(不卡); 一变(真有新增/改/删)立即重导(正确>快)。
"""

from __future__ import annotations


def _insert_manual_split(db, row_id: str, updated_at: float) -> None:
    db.execute(
        "INSERT INTO split_rows(row_id, record_id, level, sort_order, updated_at, is_user_modified) "
        "VALUES(?,1,1,0,?,1)",
        (row_id, updated_at),
    )


def test_c0_fingerprint_changes_only_on_content_change(main_window):
    """指纹: 内容不变 → 稳定; 新增手动拆分行(真变化)→ 必变。这是「正确>快」的根本保证。"""
    win = main_window
    fp0 = win._v2_source_data_fingerprint()
    assert win._v2_source_data_fingerprint() == fp0  # 反复调用稳定
    _insert_manual_split(win._costflow_db, "r-c0-1", 100.0)
    fp1 = win._v2_source_data_fingerprint()
    assert fp1 != fp0  # 内容变了 → 指纹变
    assert win._v2_source_data_fingerprint() == fp1  # 再调又稳定


def test_c0_skips_redundant_reload_when_unchanged(main_window, monkeypatch):
    """同步报「应用了行」但派生源数据指纹未变 → 不重导(杀掉「云端没变也频繁后台导入」)。"""
    win = main_window
    calls: list = []
    monkeypatch.setattr(
        type(win), "load_default_excel", lambda self, **k: calls.append(1), raising=False
    )
    # 模拟「已加载」指纹 = 当前 DB 状态。
    win._v2_loaded_source_fingerprint = win._v2_source_data_fingerprint()
    # 同步报 source_applied 非空(开机 converge 全量重拉把同样的行又写了一遍), 但内容没变。
    win._v2_on_background_sync_finished({"pull": {"source_applied": ["speed"], "split_applied": 0}})
    assert calls == []  # ★没变 → 不重导


def test_c0_reloads_once_when_content_actually_changes(main_window, monkeypatch):
    """对照: 真有新数据(指纹变)→ 恰好重导一次, 显示最新(正确>快, 绝不漏更新)。"""
    win = main_window
    calls: list = []
    monkeypatch.setattr(
        type(win), "load_default_excel", lambda self, **k: calls.append(1), raising=False
    )
    win._v2_loaded_source_fingerprint = win._v2_source_data_fingerprint()
    # 别机改动落库 → 多一条手动拆分行 → 指纹变。
    _insert_manual_split(win._costflow_db, "r-c0-2", 222.0)
    win._v2_on_background_sync_finished({"pull": {"source_applied": [], "split_applied": 1}})
    assert calls == [1]  # ★真变化 → 重导一次
