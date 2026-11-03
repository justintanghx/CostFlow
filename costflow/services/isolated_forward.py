"""Read-only attestation of the specifically installed Windows SSH forward."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import socket
import subprocess
import time
from pathlib import Path

SSH = Path(r"C:\Windows\System32\OpenSSH\ssh.exe")
POWERSHELL = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
FORWARD = "127.0.0.1:18089:/home/ubuntu/costflow-api-shadow/task-5/fixed8-http/api.sock"
ARGS = [
    "-N",
    "-T",
    "-o",
    "BatchMode=yes",
    "-o",
    "ExitOnForwardFailure=yes",
    "-L",
    FORWARD,
    "costflow-prod",
]
PREFIX = "COSTFLOW_FIXED8_FORWARD_"


class ForwardIdentityError(RuntimeError):
    """Compatible exception with an explicit safe diagnostic projection."""

    CODES = frozenset({
        "isolated_forward_identity_verification_failed",
        "isolated_forward_binding_missing", "isolated_forward_binding_invalid",
        "isolated_forward_snapshot_timeout", "isolated_forward_metadata_unavailable",
        "isolated_forward_metadata_invalid", "isolated_forward_identity_mismatch",
        "isolated_forward_windows_attestation_required",
    })
    FIELDS = frozenset({"pid", "start_ticks", "owner", "exe", "argv", "listeners", "ssh_sha256"})
    ERROR_CLASSES = frozenset({
        "TimeoutExpired", "KeyError", "ValueError", "TypeError", "OSError",
        "PermissionError", "FileNotFoundError", "JSONDecodeError",
        "ForwardIdentityError", "OtherError",
    })

    def __init__(self, *args, code="isolated_forward_identity_verification_failed",
                 matches=None, elapsed_ms=None, error_class="ForwardIdentityError"):
        super().__init__(*args)
        self.code = code if type(code) is str and code in self.CODES else (
            "isolated_forward_identity_verification_failed")
        self.matches = {key: value for key, value in (matches or {}).items()
                        if key in self.FIELDS and type(value) is bool}
        self.elapsed_ms = (elapsed_ms if type(elapsed_ms) is int and elapsed_ms >= 0 else None)
        self.error_class = error_class if type(error_class) is str and (
            error_class in self.ERROR_CLASSES) else "OtherError"

    def diagnostics(self):
        """Return only fixed codes/classes, comparison booleans and elapsed time."""
        result = {"code": self.code, "error_class": self.error_class,
                  "matches": dict(self.matches)}
        if self.elapsed_ms is not None:
            result["elapsed_ms"] = self.elapsed_ms
        return result


def _windows_argv(command_line):
    from ctypes import wintypes

    argc = ctypes.c_int()
    split = ctypes.windll.shell32.CommandLineToArgvW
    split.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int))
    split.restype = ctypes.POINTER(wintypes.LPWSTR)
    args = split(command_line, ctypes.byref(argc))
    if not args:
        raise ForwardIdentityError("isolated_forward_command_unreadable",
                                   code="isolated_forward_metadata_invalid")
    try:
        return [args[index] for index in range(argc.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(args, wintypes.HLOCAL))


# Windows IP Helper listener metadata only; no process memory or credentials.
_DWORD = ctypes.c_uint32


class _Tcp4Listener(ctypes.Structure):
    _fields_ = [(name, _DWORD) for name in (
        'state', 'address', 'port', 'remote_address', 'remote_port', 'pid')]


class _Tcp6Listener(ctypes.Structure):
    _fields_ = [('address', ctypes.c_ubyte * 16), ('scope', _DWORD),
                ('port', _DWORD), ('remote_address', ctypes.c_ubyte * 16),
                ('remote_scope', _DWORD), ('remote_port', _DWORD),
                ('state', _DWORD), ('pid', _DWORD)]


def _decode_listener_table(raw, family):
    row_type = {2: _Tcp4Listener, 23: _Tcp6Listener}.get(family)
    if row_type is None:
        raise ValueError('isolated_forward_listener_family_invalid')
    class Header(ctypes.Structure):
        _fields_ = [('count', _DWORD), ('rows', row_type * 1)]
    offset = Header.rows.offset
    if len(raw) < offset:
        raise ValueError('isolated_forward_listener_table_invalid')
    count = _DWORD.from_buffer_copy(raw[:4]).value
    stride = ctypes.sizeof(row_type)
    if count > 65536 or offset + count * stride > len(raw):
        raise ValueError('isolated_forward_listener_table_invalid')
    rows = []
    for index in range(count):
        start = offset + index * stride
        row = row_type.from_buffer_copy(raw[start:start + stride])
        if row.state != 2:
            raise ValueError('isolated_forward_listener_state_invalid')
        if socket.ntohs(row.port & 0xffff) != 18089:
            continue
        if family == 2:
            address = socket.inet_ntop(socket.AF_INET, row.address.to_bytes(4, 'little'))
        else:
            address = socket.inet_ntop(socket.AF_INET6, bytes(row.address))
            if row.scope:
                address += '%' + str(row.scope)
        rows.append({'pid': int(row.pid), 'address': address})
    return rows


def _read_listener_table(query, family):
    size = _DWORD(0)
    status = query(None, ctypes.byref(size), False, family, 3, 0)
    if status not in (0, 122):
        raise OSError('isolated_forward_listener_table_unavailable')
    for _ in range(3):
        if not 4 <= size.value <= 4 * 1024 * 1024:
            raise ValueError('isolated_forward_listener_table_invalid')
        allocation = size.value
        buffer = ctypes.create_string_buffer(allocation)
        status = query(buffer, ctypes.byref(size), False, family, 3, 0)
        if status == 122:
            continue
        if status != 0:
            raise OSError('isolated_forward_listener_table_unavailable')
        if not 4 <= size.value <= allocation:
            raise ValueError('isolated_forward_listener_table_invalid')
        return _decode_listener_table(buffer.raw[:size.value], family)
    raise OSError('isolated_forward_listener_table_unstable')


def _windows_listeners():
    # Both address families matter: an extra wildcard/IPv6/PID must still reject.
    library = ctypes.WinDLL('iphlpapi.dll', winmode=0x800)
    query = library.GetExtendedTcpTable
    query.argtypes = (ctypes.c_void_p, ctypes.POINTER(_DWORD), ctypes.c_int,
                      _DWORD, ctypes.c_int, _DWORD)
    query.restype = _DWORD
    return _read_listener_table(query, 2) + _read_listener_table(query, 23)



def _windows_snapshot(pid):
    if os.name != "nt":
        raise ForwardIdentityError("isolated_forward_windows_attestation_required",
                                   code="isolated_forward_windows_attestation_required")
    # Only the fixed listener and its expected process are queried. No passwords,
    # tokens, environment blocks, unrelated process argv or network changes.
    script = r"""
$ErrorActionPreference='Stop'
$p=Get-CimInstance Win32_Process -Filter 'ProcessId=PID_VALUE'
if($null -eq $p){throw 'missing forward'}
$o=Invoke-CimMethod -InputObject $p -MethodName GetOwnerSid
if($o.ReturnValue -ne 0){throw 'owner unavailable'}
[ordered]@{pid=[int]$p.ProcessId;start_ticks=$p.CreationDate.ToUniversalTime().Ticks;exe=$p.ExecutablePath;command=$p.CommandLine;owner=$o.Sid;caller=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value}|ConvertTo-Json -Depth 4 -Compress
""".replace("PID_VALUE", str(pid))
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=8,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode != 0 or len(result.stdout) > 16384:
        raise ForwardIdentityError("isolated_forward_identity_unavailable",
                                   code="isolated_forward_metadata_unavailable")
    try:
        snapshot = json.loads(result.stdout)
        if not isinstance(snapshot, dict):
            raise ValueError("invalid snapshot shape")
        snapshot["argv"] = _windows_argv(snapshot.pop("command"))
        snapshot["listeners"] = _windows_listeners()
        return snapshot
    except (ValueError, TypeError, KeyError) as error:
        raise ForwardIdentityError("isolated_forward_identity_unavailable",
                                   code="isolated_forward_metadata_invalid",
                                   error_class=type(error).__name__) from None


def verify_installed_forward():
    """Require installer-bound PID/start/hash and exact live OS ownership."""
    started = time.perf_counter()
    stage = "binding"
    matches = {}
    try:
        pid = int(os.environ[PREFIX + "PID"])
        ticks = int(os.environ[PREFIX + "START_TICKS"])
        digest = os.environ[PREFIX + "SSH_SHA256"]
        if pid <= 0 or ticks <= 0 or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("invalid binding")
        stage = "snapshot"
        actual = _windows_snapshot(pid)
        stage = "metadata"
        matches = {
            "pid": actual["pid"] == pid,
            "start_ticks": actual["start_ticks"] == ticks,
            "owner": bool(actual["owner"]) and actual["owner"] == actual["caller"],
            "exe": Path(actual["exe"]) == SSH,
            "argv": (len(actual["argv"]) == len(ARGS) + 1
                     and Path(actual["argv"][0]) == SSH and actual["argv"][1:] == ARGS),
            "listeners": actual["listeners"] == [{"pid": pid, "address": "127.0.0.1"}],
        }
        stage = "executable"
        matches["ssh_sha256"] = hashlib.sha256(SSH.read_bytes()).hexdigest() == digest
        if not all(matches.values()):
            raise ForwardIdentityError("isolated_forward_identity_verification_failed",
                                       code="isolated_forward_identity_mismatch")
    except Exception as error:
        # Never propagate process argv, OS stderr or arbitrary installer values.
        if isinstance(error, ForwardIdentityError):
            code = error.code
            error_class = error.error_class
        elif stage == "binding":
            code = ("isolated_forward_binding_missing" if isinstance(error, KeyError)
                    else "isolated_forward_binding_invalid")
            error_class = type(error).__name__
        elif stage == "snapshot" and isinstance(error, subprocess.TimeoutExpired):
            code = "isolated_forward_snapshot_timeout"
            error_class = type(error).__name__
        else:
            code = ("isolated_forward_metadata_invalid" if stage == "metadata"
                    else "isolated_forward_metadata_unavailable")
            error_class = type(error).__name__
        raise ForwardIdentityError(
            "isolated_forward_identity_verification_failed", code=code,
            matches=matches, elapsed_ms=max(0, int((time.perf_counter() - started) * 1000)),
            error_class=error_class,
        ) from None
