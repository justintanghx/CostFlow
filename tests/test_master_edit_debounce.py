"""C2 项目信息编辑卡: 主数据编辑后的重识别(重活)改为**防抖**, 连续编辑不再逐字同步卡顿。

铁律(owner): 编辑本身(单元格写库)在调 _v2_after_master_data_changed 前已即时持久化, 重识别只是派生
刷新, 防抖延后绝不丢数据。本测试锁: ①连续编辑只调度防抖、不每次同步跑重识别; ②停手(到点)只跑一次。
"""

from __future__ import annotations


def test_master_edit_debounces_rerecognize(loaded_window, monkeypatch):
    window = loaded_window
    calls = []
    monkeypatch.setattr(window, "_v2_rerecognize_after_master_change", lambda: calls.append(1))
    monkeypatch.setattr(window, "_v2_refresh_grid", lambda *a, **k: None)

    # 连续 3 次"主数据编辑" → 只(重)调度防抖定时器, 不同步跑重识别(逐字不卡)。
    window._v2_after_master_data_changed()
    window._v2_after_master_data_changed()
    window._v2_after_master_data_changed()
    assert calls == [], "主数据编辑应防抖, 不每次同步跑重识别(否则逐字卡)"

    # 每次编辑都已 bump data_gen(数据落盘, 切视角不滞后), 但重识别延后。
    assert int(getattr(window, "_v2_db_generation", 0)) >= 3

    # 防抖到点(模拟 350ms 定时器触发)→ 只跑一次重识别。
    window._v2_run_scheduled_rerecognize()
    assert calls == [1], "停手后只跑一次重识别"
