"""Test-only Python CLI transport using hash-bound distlib console launchers."""

import hashlib
import os
import sys
from importlib.resources import files
from io import BytesIO
from struct import calcsize
from sysconfig import get_platform
from zipfile import ZipFile, ZipInfo

# Official resources from the existing hash-locked distlib==0.4.3 dependency.
# Layout/architecture selection follows pypa/distlib 0.4.3 distlib/scripts.py;
# PC/launcher.c forwards stdio/argv/exit status and owns the Python child job.
LAUNCHER_SHA256 = {
    "t32.exe": "6b4195e640a85ac32eb6f9628822a622057df1e459df7c17a12f97aeabc9415b",
    "t64.exe": "81a618f21cb87db9076134e70388b6e9cb7c2106739011b6a51772d22cae06b7",
    "t64-arm.exe": "ebc4c06b7d95e74e315419ee7e88e1d0f71e9e9477538c00a93a9ff8c66a6cfc",
}


def windows_cli_bytes(program):
    """Bind the installed base Python and fixed script to a verified native PE."""
    import distlib

    bits = "64" if calcsize("P") == 8 else "32"
    suffix = "-arm" if get_platform() == "win-arm64" else ""
    name = f"t{bits}{suffix}.exe"
    launcher = files("distlib").joinpath(name).read_bytes()
    if distlib.__version__ != "0.4.3" or hashlib.sha256(launcher).hexdigest() != LAUNCHER_SHA256[name]:
        raise RuntimeError("Synthetic CLI requires the locked official distlib launcher")
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr(ZipInfo("__main__.py", (1980, 1, 1, 0, 0, 0)), program.encode("utf-8"))
    shebang = ('#!"' + sys._base_executable + '"\n').encode("utf-8")
    return launcher + shebang + stream.getvalue()


def write_synthetic_cli(path, program):
    """Return an actual subprocess entry: POSIX script or Windows console PE."""
    if os.name == "nt":
        if not path.suffix:
            path = path.with_suffix(".exe")
        path.write_bytes(windows_cli_bytes(program))
    else:
        path.write_text("#!" + sys._base_executable + "\n" + program, encoding="utf-8")
        path.chmod(0o700)
    return path
