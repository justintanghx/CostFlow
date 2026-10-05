"""Read back a bounded IPv4 loopback refusal; every other result stays unverified."""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import socket
import subprocess
import sys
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


def main() -> int:
    """Persist the shared readback before returning a strict cleanup exit code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid-file", type=Path, required=True)
    parser.add_argument("--stop-exit-code", type=int, required=True)
    parser.add_argument("--stop-attempted", choices=("true", "false"), required=True)
    parser.add_argument("--port", type=int, default=55439)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    # Read-only probe: stopping remains the caller's literal owned pg_ctl command.
    for path in (args.pid_file.parent, args.output.parent, *args.output.parents):
        if path.is_symlink() or path.is_junction():
            raise ValueError("Cleanup path is aliased")
    if args.output.exists() or args.output.is_symlink() or args.output.is_junction():
        raise ValueError("Cleanup output must be new")
    root = Path(__file__).resolve().parents[2]
    record = postgres_cleanup_readback(args.pid_file, stop_exit_code=args.stop_exit_code, port=args.port)
    record.update(
        run_id=os.environ.get("GITHUB_RUN_ID"), run_attempt=os.environ.get("GITHUB_RUN_ATTEMPT"),
        job=os.environ.get("GITHUB_JOB"), platform=sys.platform, python=sys.version.split()[0],
        pg_ctl_stop_attempted=args.stop_attempted == "true",
        owned_data_acquired=os.environ.get("CF_OWNED_PG_DATA") == "true",
        helper_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    )
    try:
        for key, command in (("source_commit", ("rev-parse", "HEAD")),
                             ("source_tree", ("rev-parse", "HEAD^{tree}")),
                             ("source_dirty", ("status", "--porcelain", "--untracked-files=all"))):
            value = subprocess.check_output(["git", "-C", str(root), *command], text=True, timeout=3).strip()
            record[key] = bool(value) if key == "source_dirty" else value
    except (OSError, subprocess.SubprocessError):
        record["complete"] = False
        record["source_binding_error"] = "source_readback_unverified"
    raw = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("utf-8")
    assert len(raw) <= 16384
    with args.output.open("xb") as stream:
        stream.write(raw)
    print(raw.decode("utf-8"), end="", flush=True)
    return 0 if record["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
