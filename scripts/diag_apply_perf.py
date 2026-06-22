"""READ-ONLY 基准: 量 Grid.apply_state 在不同行数下的耗时, 定位异步后残留卡顿在 Qt 重置还是别处。

无界面(offscreen)。构造 N 行合成 GridRow, 跑 apply_state(FLOW 无折叠 / COST_CODE 带折叠层级),
打印各自耗时。用法: python scripts/diag_apply_perf.py
"""

from __future__ import annotations

import os
import sys
import time

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
except Exception:
    pass


def main():
    from PyQt6.QtWidgets import QApplication

    from costflow.views.grid import Grid, GridRow
    from costflow.views.grid_columns import ViewMode

    app = QApplication.instance() or QApplication(sys.argv[:1])  # noqa: F841
    grid = Grid()
    grid.resize(1400, 800)

    def flow_rows(n):
        out = []
        for i in range(n):
            out.append(
                GridRow(
                    row_id=f"r{i}",
                    record_id=i,
                    level=0,
                    cells={
                        "request_no": str(i),
                        "flow_amount": f"{i * 1.5:.2f}",
                        "split_amount": f"{i * 1.5:.2f}",
                        "desc_project_addr": "Project Addr",
                        "recognized_cost_code": "01-00-0000 Something",
                    },
                )
            )
        return out

    def costcode_rows(n):
        # 带 cost_code_level → 触发 outline 折叠分组(走 setRowHidden 循环路径)
        out = []
        for i in range(n):
            lvl = 1 if i % 50 == 0 else (2 if i % 10 == 0 else 3)
            out.append(
                GridRow(
                    row_id=f"c{i}",
                    record_id=i,
                    level=3,
                    is_group=(lvl < 3),
                    cells={"cc_code": "01-00-0000", "split_amount": f"{i * 1.5:.2f}"},
                    cost_code_level=lvl,
                )
            )
        return out

    print("=== apply_state 耗时(ms) vs 行数 ===")
    for n in (1000, 10000, 40000):
        rows = flow_rows(n)
        t0 = time.perf_counter()
        grid.apply_state(rows=rows, mode=ViewMode.FLOW)
        print(f"  FLOW       n={n:>6}: {(time.perf_counter() - t0) * 1000:>8.1f} ms")
    for n in (1000, 10000, 40000):
        rows = costcode_rows(n)
        t0 = time.perf_counter()
        grid.apply_state(rows=rows, mode=ViewMode.COST_CODE)
        print(f"  COST_CODE  n={n:>6}: {(time.perf_counter() - t0) * 1000:>8.1f} ms")

    # 第二次重复 FLOW 40k(看 reset 是否随重复变化 / 缓存效应)
    rows = flow_rows(40000)
    t0 = time.perf_counter()
    grid.apply_state(rows=rows, mode=ViewMode.FLOW)
    print(f"  FLOW 40k (重复): {(time.perf_counter() - t0) * 1000:.1f} ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
