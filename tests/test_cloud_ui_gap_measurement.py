from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def test_local_cloud_ui_gap_measurement_emits_honest_machine_readable_evidence() -> None:
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.setdefault("QT_QPA_PLATFORM", "offscreen")

    completed = subprocess.run(
        [
            sys.executable,
            str(root / "scripts" / "measure_cloud_ui_gap.py"),
            "--rows",
            "5",
            "--iterations",
            "2",
            "--warmup",
            "1",
            "--settle-ms",
            "50",
            "--no-enforce",
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["schema_version"] == "costflow.cloud_ui_gap_measurement.v1"
    assert payload["measurement_kind"] == "local_qt_authoritative_grid_publication"
    assert payload["network_profile"] == "not_measured"
    assert payload["three_mbps_measured"] is False
    assert payload["rows_per_publication"] == 5
    assert payload["iterations"] == 2
    assert payload["work_interval_ms"] == 250
    assert payload["stats"]["sample_count"] > 0
    assert set(payload["stats"]) == {
        "sample_count",
        "p95_ms",
        "maximum_ms",
        "p95_limit_ms",
        "maximum_limit_ms",
        "within_budget",
    }
