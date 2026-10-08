"""Stdlib native root/Python3.10 synthetic fixtures; never use on a real host.

Run only in a disposable, network-none container with an owned /opt tmpfs.
The helper and shell packet are supplied read-only at /helper and /packet.
"""

import errno
import hashlib
import json
import os
import runpy
import subprocess
from datetime import datetime, timezone
from pathlib import Path


def main():
    assert os.getuid() == os.getgid() == 0
    assert Path("/synthetic-fixture-only").is_file()
    namespace = runpy.run_path("/helper", run_name="synthetic_fixture")
    now = datetime.now(timezone.utc)  # noqa: UP017 -- target Python3.10.
    today, previous, _ = namespace["allowed_names"](now)
    payload = b"\x28\xb5\x2f\xfd-synthetic-no-production-data"
    results = []
    for scenario in ("stable", "previous", "missing", "unsafe", "hardlink", "symlink", "incomplete", "overflow", "race", "permission_errno"):
        directory = Path("/opt") / scenario
        directory.mkdir()
        namespace["diagnose"].__globals__["COMPONENTS"] = tuple(directory.parts[1:])
        selected = directory / (previous if scenario == "previous" else today)
        if scenario != "missing":
            selected.write_bytes(payload)
        if scenario == "unsafe":
            selected.chmod(0o664)
        elif scenario == "hardlink":
            os.link(selected, directory / "PRIVATE-UNRECOGNIZED")
        elif scenario == "symlink":
            selected.unlink()
            selected.symlink_to("/PRIVATE-UNRECOGNIZED")
        elif scenario == "incomplete":
            (directory / (today + ".tmp")).write_bytes(b"unfinished")
        elif scenario == "overflow":
            for index in range(17):
                (directory / f"PRIVATE-UNRECOGNIZED-{index}").write_bytes(b"x")
        original_read, original_open = os.read, os.open
        if scenario == "race":
            changed = False

            def read(fd, limit, original_read=original_read, directory=directory):
                nonlocal changed
                data = original_read(fd, limit)
                if data and not changed:
                    changed = True
                    (directory / (today + ".partial")).write_bytes(b"unfinished")
                return data

            os.read = read
        elif scenario == "permission_errno":
            def open_file(name, *args, original_open=original_open, **kwargs):
                if name == today:
                    raise OSError(errno.EACCES, "PRIVATE-RAW-ERROR")
                return original_open(name, *args, **kwargs)

            os.open = open_file
        try:
            observed = namespace["diagnose"](now)
        finally:
            os.read, os.open = original_read, original_open
        passed = scenario in ("stable", "previous")
        assert observed["status"] == ("diagnostic_observation" if passed else "partial_observation"), observed
        if passed:
            assert observed["selected"]["sha256"] == hashlib.sha256(payload).hexdigest()
        else:
            assert "selected" not in observed
        if scenario == "permission_errno":
            assert observed["failure"]["errno"] == errno.EACCES
            assert observed["failure"]["phase"] == "leaf_open"
        assert "PRIVATE" not in json.dumps(observed)
        results.append({"scenario": scenario, "passed": True,
                        "phase": observed.get("failure", {}).get("phase")})

    daily = Path("/opt/costflow/backups/daily")
    daily.mkdir(parents=True)
    (daily / today).write_bytes(payload)
    actual = subprocess.run(["/bin/bash", "/packet"], capture_output=True, timeout=50,
                            env={"LANG": "C", "LC_ALL": "C"})
    assert actual.returncode == 0 and not actual.stderr and len(actual.stdout) <= 8192, actual.returncode
    report = json.loads(actual.stdout)
    assert report["daily"]["selected"]["sha256"] == hashlib.sha256(payload).hexdigest()
    assert report["daily"]["selected"]["name"] == today
    assert report["restore_admitted"] is False
    print(json.dumps({"schema": "costflow.native_daily_diagnostic_fixture.v1", "scenarios": results,
                      "root_identity": True, "actual_eof_shell_packet_passed": True,
                      "wire_output_bytes": len(actual.stdout), "production_data_used": False,
                      "production_restore_qualified": False}, sort_keys=True))


if __name__ == "__main__":
    main()
