"""Real isolated script entry; no transport, hosted authority or native process."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path


def test_isolated_direct_script_imports_fixed_owned_modules_and_reaches_controls(tmp_path):
    root = Path(__file__).resolve().parents[1]
    script = root / "scripts/cloud_release_assets.py"
    manifest = tmp_path / "inert.json"
    manifest.write_bytes(b"{}\n")
    shadow = tmp_path / "scripts"
    shadow.mkdir()
    (shadow / "__init__.py").write_text("raise AssertionError('untrusted cwd import')\n")
    arguments = [
        str(script),
        "--owned-product",
        "--manifest",
        str(manifest),
        "--manifest-sha256",
        hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "--source-commit",
        "a" * 40,
        "--source-tree",
        "b" * 40,
    ]
    environment = {"PATH": os.defpath, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    # Actual direct invocation, even with caller cwd/PYTHONPATH excluded.
    direct = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "importtime", *arguments],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert direct.returncode == 2 and direct.stdout == ""
    assert "ModuleNotFoundError" not in direct.stderr and "Traceback" not in direct.stderr
    assert "scripts.cloud_windows_owned_product" in direct.stderr
    assert "scripts.cloud_windows_acceptance" in direct.stderr
    assert json.loads(direct.stderr.splitlines()[-1])["stage"] == "manifest-plan"
    # Non-mutating interpreter observation proves the real file entry reached
    # trusted_controls and installed no HTTP transport. No function is replaced.
    observation = """
import json,runpy,sys
seen=[]
def profile(frame,event,arg):
    if event=='call':
        name=frame.f_code.co_name; module=frame.f_globals.get('__name__')
        if module=='scripts.cloud_windows_owned_product' and name=='trusted_controls':seen.append('controls')
        if module=='__main__' and name=='__init__' and frame.f_locals.get('self').__class__.__name__=='HttpTransport':raise AssertionError('network transport started')
sys.argv=sys.argv[1:];sys.setprofile(profile)
try:runpy.run_path(sys.argv[0],run_name='__main__')
except SystemExit as exit:
    sys.setprofile(None)
    assert exit.code==2 and seen==['controls']
    print(json.dumps({'controls_reached':True,'network_transport_started':False}))
else:raise AssertionError('entry unexpectedly accepted')
"""
    observed = subprocess.run(
        [sys.executable, "-I", "-B", "-c", observation, *arguments],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert observed.returncode == 0, observed.stderr
    assert json.loads(observed.stdout) == {
        "controls_reached": True,
        "network_transport_started": False,
    }
    assert "Traceback" not in observed.stderr and "ModuleNotFoundError" not in observed.stderr
