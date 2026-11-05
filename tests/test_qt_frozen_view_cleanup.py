"""修 #10 (卡顿·2026-06-24): grid._frozen_view 死视角的镜像调用不再触发, _apply_spans 不再做 40k list 拷贝。

owner Round 4 验证后发现: self._frozen_view 自 2026-06-20 单控件 frozen-column refactor 后
永久隐藏 (init 后 hide(), 从无 show()), 但代码仍把 setSpan/setRowHidden/setColumnHidden/
setColumnWidth 镜像到它身上 — 40k 行折叠时 40k 次 setRowHidden 是纯浪费。

flag COSTFLOW_DROP_FROZEN_VIEW_MIRROR (默认 1) 跳过镜像, =0 退回老镜像行为。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock


def _flag_in_fresh_process(value):
    """Exercise startup configuration without replacing collected Qt class identities."""
    environment = dict(os.environ)
    if value is None:
        environment.pop("COSTFLOW_DROP_FROZEN_VIEW_MIRROR", None)
    else:
        environment["COSTFLOW_DROP_FROZEN_VIEW_MIRROR"] = value
    result = subprocess.run(
        [sys.executable, "-c", "from costflow.views.grid import _FROZEN_VIEW_MIRROR_OFF; print(_FROZEN_VIEW_MIRROR_OFF)"],
        cwd=Path(__file__).resolve().parents[1], env=environment,
        capture_output=True, text=True, check=True, timeout=60,
    )
    return result.stdout.strip()


def test_flag_on_by_default():
    """默认 (无 env var) flag 是 ON (跳过镜像)。"""
    assert _flag_in_fresh_process(None) == "True"


def test_flag_off_when_env_zero():
    """COSTFLOW_DROP_FROZEN_VIEW_MIRROR=0 退回老镜像行为。"""
    assert _flag_in_fresh_process("0") == "False"


def _make_test_grid():
    """Build minimal Grid + 3 rows + 2 cols with merge_group on shared col 'a'."""
    from costflow.views.grid import Grid, GridRow
    from costflow.views.grid_columns import GridColumn

    grid = Grid()
    cols = [
        GridColumn(key="a", label="A", group_id="g", width=50),
        GridColumn(key="b", label="B", group_id="g", width=50),
    ]
    rows = [
        GridRow(
            row_id="r0",
            record_id=0,
            level=0,
            merge_group="g1",
            shared_columns={"a"},
        ),
        GridRow(
            row_id="r1",
            record_id=1,
            level=0,
            merge_group="g1",
            shared_columns={"a"},
        ),
        GridRow(row_id="r2", record_id=2, level=0),
    ]
    # 用正经 API 通知 model 列+行变更 (避免 Qt headerData IndexError)
    grid._model.set_runtime_columns(cols)
    grid._model.set_rows(rows)
    return grid


def test_apply_spans_skips_frozen_mirror_when_flag_on(qapp, monkeypatch):
    """flag ON 时 _apply_spans 不调 _frozen_view.clearSpans / setSpan; flag OFF 时调。"""
    monkeypatch.setattr("costflow.views.grid._FROZEN_VIEW_MIRROR_OFF", True)
    grid = _make_test_grid()
    # Spy on _frozen_view.clearSpans + setSpan
    grid._frozen_view.clearSpans = MagicMock()
    grid._frozen_view.setSpan = MagicMock()

    grid._apply_spans()

    # flag ON (default) → 0 frozen mirror calls
    assert grid._frozen_view.clearSpans.call_count == 0, "flag ON 应跳过 _frozen_view.clearSpans"
    assert grid._frozen_view.setSpan.call_count == 0, "flag ON 应跳过 _frozen_view.setSpan"


def test_apply_spans_mirrors_frozen_when_flag_off(qapp, monkeypatch):
    """flag=0 时 _apply_spans 仍调 _frozen_view.clearSpans + setSpan (老行为完整保留)。"""
    monkeypatch.setattr("costflow.views.grid._FROZEN_VIEW_MIRROR_OFF", False)
    grid = _make_test_grid()
    grid._frozen_view.clearSpans = MagicMock()
    grid._frozen_view.setSpan = MagicMock()

    grid._apply_spans()

    # flag OFF → 老行为应仍调镜像
    assert grid._frozen_view.clearSpans.call_count >= 1
    assert grid._frozen_view.setSpan.call_count >= 1


def test_apply_spans_main_view_still_gets_spans(qapp, monkeypatch):
    """无论 flag 状态, 主视图的 setSpan 都应正常调用 (修复不能影响主视图行为)。"""
    monkeypatch.setattr("costflow.views.grid._FROZEN_VIEW_MIRROR_OFF", True)
    grid = _make_test_grid()

    # Spy on main view's setSpan
    real_setSpan = grid.setSpan
    spy = MagicMock(side_effect=real_setSpan)
    grid.setSpan = spy
    real_clearSpans = grid.clearSpans
    grid.clearSpans = MagicMock(side_effect=real_clearSpans)

    grid._apply_spans()

    # Main view should still get span calls (merge_group g1 across r0+r1 on col 'a')
    assert grid.clearSpans.call_count == 1, "主视图 clearSpans 应调用 1 次"
    assert spy.call_count >= 1, "主视图 setSpan 应至少调一次 (合并 g1 跨 r0+r1 col a)"
