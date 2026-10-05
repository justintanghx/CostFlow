"""Read back a bounded IPv4 loopback refusal; every other result stays unverified."""

from __future__ import annotations

import errno
import socket
import time
from datetime import UTC, datetime
from pathlib import Path


def probe_loopback_refusal(port: int, *, timeout_seconds: float = 10.0) -> dict:
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid loopback port")
    if type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds <= 15:
        raise ValueError("Invalid bounded observation timeout")
    started = time.monotonic()
    record = {
        "host": "127.0.0.1", "port": port, "timeout_seconds": timeout_seconds,
        "started_at": datetime.now(UTC).isoformat(),
        "expected_refusal_errno": errno.ECONNREFUSED,
        "would_block_errno": errno.EWOULDBLOCK, "timed_out_errno": errno.ETIMEDOUT,
        "connect_ex_return": None, "positive_refusal": False,
    }
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout_seconds)
            code = connection.connect_ex(("127.0.0.1", port))
        record["connect_ex_return"] = code
        record["positive_refusal"] = type(code) is int and code == errno.ECONNREFUSED
        record["outcome"] = (
            "refused" if record["positive_refusal"] else
            "connected" if code == 0 else
            "timeout_or_would_block" if code in {errno.EWOULDBLOCK, errno.EAGAIN, errno.ETIMEDOUT} else
            "other_error"
        )
    except OSError as error:
        record["outcome"] = "probe_exception"
        record["exception_type"] = type(error).__name__
        record["exception_errno"] = error.errno
        record["exception_winerror"] = getattr(error, "winerror", None)
    record["elapsed_seconds"] = time.monotonic() - started
    record["completed_at"] = datetime.now(UTC).isoformat()
    return record


def postgres_cleanup_readback(pid_file: Path, *, stop_exit_code: int, port: int = 55439) -> dict:
    """Return evidence before callers assert; a missing PID alone never proves closure."""
    pid_absent = not pid_file.exists() and not pid_file.is_symlink()
    probe = probe_loopback_refusal(port) if pid_absent else None
    return {
        "schema": "costflow.native_postgres_cleanup.v1",
        "pg_ctl_exit_code": stop_exit_code, "owned_pid_file_absent": pid_absent,
        "probe": probe,
        "complete": type(stop_exit_code) is int and stop_exit_code == 0 and pid_absent
        and probe is not None and probe["positive_refusal"] is True,
    }
