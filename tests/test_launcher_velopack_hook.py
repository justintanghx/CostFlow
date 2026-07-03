from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def test_velopack_lifecycle_hook_exits_before_app_bootstrap(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    appdata = tmp_path / "appdata"
    env = os.environ.copy()
    env["APPDATA"] = str(appdata)

    proc = subprocess.run(
        [sys.executable, "CostFlow.py", "--veloapp-obsolete", "2.1.21"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr or proc.stdout
    log_text = (appdata / "CostFlow" / "update.log").read_text(encoding="utf-8")
    assert "velopack_hook ignored" in log_text
    assert "--veloapp-obsolete" in log_text
