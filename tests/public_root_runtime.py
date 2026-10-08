"""Offline public Root test runner; no native Windows store calls."""
import json
import os
import shutil
import subprocess

import pytest


def run_pwsh(script, tmp_path):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    if not pwsh:
        pytest.skip("PowerShell is needed to compile the actual public intake parser")
    path = tmp_path / "offline.ps1"
    path.write_text(script)
    env = os.environ.copy()
    for name in ("COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD", "GH_TOKEN", "GITHUB_TOKEN"):
        env.pop(name, None)
    for name, child in (("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data")):
        env[name] = str(tmp_path / child)
    result = subprocess.run([pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(path)],
                            capture_output=True, text=True, timeout=40, env=env, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)
