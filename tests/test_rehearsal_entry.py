"""No WSL or Docker invocation; fixtures test real probe output validation."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from rehearsal_entry import DESKTOP_STORAGE_READ, RehearsalBackend, desktop_storage


@pytest.mark.parametrize("fault", ["none", "inode", "mount", "temp", "daemon", "negative-host"])
def test_fresh_namespace_and_host_cap_are_both_required(fault):
    info = {"ID": "real-observed-daemon", "DockerRootDir": "/var/lib/docker"}
    fixture = (
        "PID 150\nNS mnt:[123]\nDAEMON 2096 24\nHOST 2096 24\n"
        "MOUNT 276 275 8:48 /data /var/lib rw,relatime shared:30 - ext4 /dev/sdd rw\n"
        "ROOT 707e 4096 263940717 245057754 231631886\n"
        "TEMP 707e 4096 263940717 245057754 231631886\nIMPORTS 0\n"
    )
    if fault == "inode":
        fixture = fixture.replace("HOST 2096 24", "HOST 2096 25")
    if fault == "mount":
        fixture = fixture.replace("ext4", "tmpfs")
    if fault == "temp":
        fixture = fixture.replace("TEMP 707e", "TEMP other")
    calls = []

    def docker(*args):
        calls.append(args)
        result = dict(info)
        if fault == "daemon" and len(calls) > 1:
            result["ID"] = "changed"
        return json.dumps(result).encode()

    def run(args, *, input):
        if args[0] == "wsl.exe":
            assert args == ["wsl.exe", "-d", "docker-desktop", "--exec", "sh", "-s"]
            assert input == DESKTOP_STORAGE_READ.encode()
            return fixture.encode()
        assert args == ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "-"]
        assert input.startswith(b"[Console]::WriteLine") and input.endswith(b"\n")
        return str(-1 if fault == "negative-host" else 270884864000).encode()

    target = SimpleNamespace(cfg={"daemon_id": info["ID"]}, docker=docker, run=run)
    if fault == "none":
        value = desktop_storage(target)
        assert value["usable_available"] == 270884864000
        assert value["backing"]["available"] == 948764205056
        assert len(calls) == 2
    else:
        with pytest.raises(RuntimeError):
            desktop_storage(target)


def test_rehearsal_cannot_target_production_database():
    plan = {
        "io": {
            "scope": "isolated-rehearsal",
            "engine_mode": "oci",
            "database": {"container": "supabase-db"},
        },
        "target_kind": "isolated-local-rehearsal",
    }
    with pytest.raises(RuntimeError, match="Production database"):
        RehearsalBackend(plan, object())
