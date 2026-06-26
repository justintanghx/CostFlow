"""★Bug5 卡顿(owner 2026-06-26): 「一键全量补齐」进度回调每条都 processEvents → 频繁切上下文更卡。
_ProgressThrottle 把文案每次更新, processEvents 按 interval 节流。纯逻辑(假时钟), 不需真 Qt 事件循环。
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_progress_throttle_updates_text_every_time_but_pumps_throttled():
    from costflow.views.reconcile_dialog import _ProgressThrottle

    texts: list[str] = []
    pumps: list[int] = []
    clock = [10.0]  # 起始 > interval, 模拟 time.monotonic 的大值
    thr = _ProgressThrottle(
        texts.append, lambda: pumps.append(1), interval=0.3, clock=lambda: clock[0]
    )
    # 同一时刻连发 10 条 → 文案每条更新, processEvents 只第一条泵一次。
    for i in range(10):
        thr(f"msg{i}")
    assert texts == [f"msg{i}" for i in range(10)]
    assert len(pumps) == 1
    # 时间过了 >0.3s 再来一条 → 再泵一次。
    clock[0] += 0.31
    thr("later")
    assert len(pumps) == 2
    assert texts[-1] == "later"
