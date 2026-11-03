"""Best-effort, bounded, payload-free diagnostics for the source nightly worker."""

from __future__ import annotations

import json
import os
import re
import stat
import uuid
from datetime import date, datetime, timezone

FAILURE_PATH = "/var/lib/costflow-live/nightly-failures.jsonl"
MAX_FILE_BYTES = 1024 * 1024
MAX_RECORD_BYTES = 4096
SOURCES = frozenset({
    "speed_lark", "payment", "budget_directory", "sfh_budget", "sfh_contracts",
    "adu_contracts", "project_master", "vendor_master",
})
SAFE_CODES = frozenset({
    "capture_failed", "inputs_changed", "publication_failed", "qualification_failed",
    "unexpected_failure", "api_source_nightly_deadline",
    "api_master_inputs_changed", "api_master_source_head_changed",
    "api_interactive_inputs_busy", "api_source_capture_incomplete",
    "api_source_capture_scope_changed", "api_source_schedule_claim_changed",
    "api_source_schedule_disabled",
})
# Values are static labels. Unknown types never contribute their names or repr.
EXCEPTION_CLASSES = {
    ("builtins", name): name for name in (
        "ValueError", "RuntimeError", "TypeError", "KeyError", "AttributeError",
        "TimeoutError", "OSError", "PermissionError", "FileNotFoundError",
        "ConnectionError", "AssertionError", "ImportError", "ModuleNotFoundError",
    )
}
EXCEPTION_CLASSES.update({
    ("psycopg.errors", "LockNotAvailable"): "LockNotAvailable",
    ("psycopg.errors", "QueryCanceled"): "QueryCanceled",
    ("psycopg", "OperationalError"): "OperationalError",
    ("psycopg", "InterfaceError"): "InterfaceError",
    ("business_api.api_source_nightly_worker", "SourceQualificationError"):
        "SourceQualificationError",
    ("business_api.api_source_nightly_worker", "SourceRetryableError"):
        "SourceRetryableError",
})
EXCEPTION_CLASSES.update({("psycopg.errors", name): name for name in (
    "UniqueViolation", "ForeignKeyViolation", "NotNullViolation", "CheckViolation",
    "UndefinedTable", "UndefinedColumn", "InsufficientPrivilege", "DeadlockDetected",
    "SerializationFailure", "InvalidTextRepresentation", "NumericValueOutOfRange",
)})


def _record(exc, claim, phase, stage):
    """Only typed claim IDs and static exception metadata cross this boundary."""
    result = {
        "schema": 1, "at": datetime.now(timezone.utc).isoformat(),
        "phase": phase if phase in {"capture", "publication"} else "unknown",
        "stage": stage if stage in {"primary", "readback", "schedule_fail"} else "unknown",
        "exception_class": EXCEPTION_CLASSES.get(
            (type(exc).__module__, type(exc).__name__), "OtherException"),
    }
    claim_id = claim.claim_id
    if type(claim_id) is str:
        try:
            result["claim_id"] = str(uuid.UUID(claim_id))
        except ValueError:
            pass
    source = claim.source_id
    if type(source) is str and source in SOURCES:
        result["source_id"] = source
    if type(claim.generation) is int and 0 <= claim.generation <= 2**63 - 1:
        result["generation"] = claim.generation
    if type(claim.slot_date) is date:
        result["slot_date"] = claim.slot_date.isoformat()
    code = getattr(exc, "code", None)
    if type(code) is str and code in SAFE_CODES:
        result["safe_code"] = code
    sqlstate = getattr(exc, "sqlstate", None)
    if type(sqlstate) is str and re.fullmatch(r"[0-9A-Z]{5}", sqlstate):
        result["sqlstate"] = sqlstate
    frames = []
    tb = exc.__traceback__
    while tb is not None:
        frame = tb.tb_frame
        module = frame.f_globals.get("__name__")
        filename = frame.f_code.co_filename.replace("\\", "/").rsplit("/", 1)[-1]
        function = frame.f_code.co_name
        if (type(module) is str and re.fullmatch(
                r"(?:business_api|costflow)(?:\.[A-Za-z_][A-Za-z_0-9]*)+", module)
                and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,99}\.py", filename)
                and filename[:-3] == module.rsplit(".", 1)[-1]
                and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,99}", function)):
            frames.append({"module": module, "file": filename,
                           "line": tb.tb_lineno, "function": function})
        tb = tb.tb_next
    result["frames"] = frames[-8:]
    return result


def persist_nightly_failure(exc, claim, *, phase, stage):
    """Never affect scheduling. No exception text, args, locals or source lines."""
    fd = None
    try:
        # Linux runtime only: unavailable primitives fail closed on other hosts.
        import fcntl

        payload = (json.dumps(_record(exc, claim, phase, stage),
                              ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")
        if len(payload) > MAX_RECORD_BYTES:
            return False
        fd = os.open(FAILURE_PATH, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_size + len(payload) > MAX_FILE_BYTES):
            return False
        if os.write(fd, payload) != len(payload):
            return False
        os.fsync(fd)
        return True
    except Exception:
        return False
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
