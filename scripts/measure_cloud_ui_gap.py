"""Measure local Qt event-loop gaps during authoritative grid publication.

This is a reproducible local-machine workload, not a network or 3 Mbps test.
The JSON output states that boundary explicitly so it cannot be mistaken for
the separate live release-gate evidence.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEventLoop, QTimer  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from costflow.services.ui_responsiveness import UiEventLoopGapProbe  # noqa: E402
from costflow.views.grid import Grid, GridRow  # noqa: E402
from costflow.views.grid_columns import ViewMode  # noqa: E402


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("value must be greater than zero")
    return parsed


def _nonnegative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("value must not be negative")
    return parsed


def _publication_rows(count: int, marker: str) -> tuple[GridRow, ...]:
    return tuple(
        GridRow(
            row_id=f"cloud-gap-{index}",
            record_id=index,
            level=0,
            cells={
                "request_no": f"REQ-{index:06d}",
                "desc_project": "Local UI gap measurement",
                "desc_details": marker,
                "amount": f"{index + 0.5:.2f}",
            },
            raw_cells={
                "request_no": f"REQ-{index:06d}",
                "desc_project": "Local UI gap measurement",
                "desc_details": marker,
                "amount": index + 0.5,
            },
        )
        for index in range(count)
    )


def _measure(args: argparse.Namespace) -> dict[str, object]:
    app = QApplication.instance() or QApplication([])
    grid = Grid()
    grid.resize(1280, 720)
    row_sets = (
        _publication_rows(args.rows, "revision-a"),
        _publication_rows(args.rows, "revision-b"),
    )
    for index in range(args.warmup):
        grid.apply_authoritative_rows(
            rows=row_sets[index % 2],
            mode=ViewMode.FLOW,
            flat_layout=True,
        )
        app.processEvents()
    grid.show()
    app.processEvents()

    probe = UiEventLoopGapProbe(
        p95_limit_ms=args.p95_limit_ms,
        maximum_limit_ms=args.maximum_limit_ms,
    )
    sample_timer = QTimer()
    sample_timer.setInterval(args.sample_interval_ms)
    sample_timer.timeout.connect(probe.record)
    probe.record()
    sample_timer.start()

    event_loop = QEventLoop()
    work_timer = QTimer()
    work_timer.setInterval(args.work_interval_ms)
    completed = 0

    def publish() -> None:
        nonlocal completed
        grid.apply_authoritative_rows(
            rows=row_sets[completed % 2],
            mode=ViewMode.FLOW,
            flat_layout=True,
        )
        completed += 1
        if completed >= args.iterations:
            work_timer.stop()
            QTimer.singleShot(args.settle_ms, event_loop.quit)

    work_timer.timeout.connect(publish)
    started = time.perf_counter()
    QTimer.singleShot(max(20, args.sample_interval_ms * 2), work_timer.start)
    event_loop.exec()
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    sample_timer.stop()
    stats = probe.snapshot()
    grid.close()
    grid.deleteLater()
    app.processEvents()

    return {
        "schema_version": "costflow.cloud_ui_gap_measurement.v1",
        "measurement_kind": "local_qt_authoritative_grid_publication",
        "claim_scope": "local_machine_only",
        "network_profile": "not_measured",
        "three_mbps_measured": False,
        "rows_per_publication": args.rows,
        "iterations": args.iterations,
        "warmup": args.warmup,
        "sample_interval_ms": args.sample_interval_ms,
        "work_interval_ms": args.work_interval_ms,
        "elapsed_ms": elapsed_ms,
        "stats": asdict(stats),
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=_positive_int, default=501)
    parser.add_argument("--iterations", type=_positive_int, default=20)
    parser.add_argument("--warmup", type=_nonnegative_int, default=2)
    parser.add_argument("--sample-interval-ms", type=_positive_int, default=5)
    parser.add_argument(
        "--work-interval-ms",
        type=_positive_int,
        default=250,
        help=(
            "interval between confirmed revision publications; the 250 ms "
            "default is the 4 Hz gate profile (use 25 for explicit stress)"
        ),
    )
    parser.add_argument("--settle-ms", type=_positive_int, default=250)
    parser.add_argument("--p95-limit-ms", type=float, default=50.0)
    parser.add_argument("--maximum-limit-ms", type=float, default=150.0)
    parser.add_argument(
        "--no-enforce",
        action="store_true",
        help="always exit zero while retaining the measured within_budget verdict",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    result = _measure(args)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    within_budget = bool(result["stats"]["within_budget"])
    return 0 if args.no_enforce or within_budget else 2


if __name__ == "__main__":
    raise SystemExit(main())
