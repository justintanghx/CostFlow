"""Bounded read-only shape census; its results can never qualify acceptance.

ALL is scoped to the returned PID set and top-level input-Default HWND set.
Only targeted private process identities and executable basenames are retained;
no full paths, commandlines, captions or profiles. Anomalies remain blocking.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import ntpath
import os
import re
import stat
import sys
import tempfile
import time
import unicodedata
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts import cloud_windows_historical_diagnostic as strict  # noqa: E402
from scripts import cloud_windows_passive as passive  # noqa: E402

SCHEMA = "costflow.windows_diagnostic_census.v2"
MAX_PROCESSES, MAX_WINDOWS, MAX_BYTES, TEXT_SCAN = 1024, 256, 1048576, 65536
WORKER_SECONDS, INTERNAL_SECONDS, UIA_SECONDS = 90, 24, 3
COLLECTOR_SECONDS = 45
IDENTITY_LIMIT, RECONCILE_RETRIES, IMAGE_CAPACITY = 64, 2, 1024
IMAGE_QUERIES = {"win32-image", "native-image", "device-image"}
PSEUDO_BASENAMES = {
    "System",
    "System Idle Process",
    "Secure System",
    "Secure System Process",
    "Registry",
    "MemCompression",
}
PROCESS_FIELDS = ("name", "image", "birth", "status", "alive")
WINDOW_FIELDS = ("alive", "visible", "thread_process", "class", "owner", "parent", "root_owner")
CONTEXT_FIELDS = (
    "session",
    "active",
    "station",
    "thread_desktop",
    "input_desktop",
    "passive_context",
)
GEOMETRY_FIELDS = ("rect", "cloaked", "screen_intersects", "dpi_awareness", "foreground")
KINDS = {
    "NoneType",
    "str",
    "str-subclass",
    "bytes",
    "bytearray",
    "bool",
    "int",
    "float",
    "list",
    "dict",
    "tuple",
    "other",
}
ERROR_KINDS = {
    "AccessDenied",
    "NoSuchProcess",
    "ZombieProcess",
    "PermissionError",
    "FileNotFoundError",
    "OSError",
    "TimeoutExpired",
    "RuntimeError",
    "ValueError",
    "TypeError",
    "AttributeError",
    "other",
}
STATUSES = {
    "running",
    "sleeping",
    "disk-sleep",
    "stopped",
    "tracing-stop",
    "zombie",
    "dead",
    "wake-kill",
    "waking",
    "idle",
    "locked",
    "waiting",
    "parked",
}
CODES = {
    "budget.deadline",
    "output.bytes",
    "process.limit",
    "window.limit",
    "process.enumerate",
    "process.enumerate_readback",
    "window.enumerate",
    "window.enumerate_readback",
    "process.enumeration.invalid",
    "process.enumeration.duplicate",
    "process.enumeration.changed",
    "window.enumeration.invalid",
    "window.enumeration.duplicate",
    "window.enumeration.changed",
    "window.backend",
    "window.desktop_unavailable",
    "window.close",
    "source.before",
    "source.after",
    "worker.unavailable",
    "worker.output",
    "worker.lifecycle",
    "uia.lifecycle",
    "uia.output",
    "uia.unavailable",
    "geometry.unavailable",
    "process.identity.limit",
    "process.identity.unavailable",
    "process.identity.changed",
    "process.reconciliation.incomplete",
}
CODES.update(
    f"process.{phase}.{field}"
    for phase in ("first", "readback")
    for field in ("construct", *PROCESS_FIELDS)
)
CODES.update(
    f"process.{field}.{suffix}"
    for field in PROCESS_FIELDS
    for suffix in ("shape", "changed", "not_comparable")
)
CODES.update(
    f"window.{phase}.{field}" for phase in ("first", "readback") for field in WINDOW_FIELDS
)
CODES.update(
    f"window.{field}.{suffix}"
    for field in WINDOW_FIELDS
    for suffix in ("shape", "changed", "not_comparable")
)
CODES.update(f"context.{field}" for field in CONTEXT_FIELDS)
CODES.update(
    {
        "context.active.shape",
        "context.active.ineligible",
        "context.session.shape",
        "context.station.ineligible",
        "context.thread_desktop.ineligible",
        "context.input_desktop.ineligible",
        "context.passive_context.shape",
    }
)
CODES.update(strict.OBSERVER_PRIMITIVES)
CODES.update(passive.PREDICATES)
CODES.update(
    {
        "uia.identity",
        "uia.identity.changed",
        "uia.context",
        "uia.plan",
        "uia.plan.missing",
        "uia.pid.mismatch",
        "uia.native_hwnd.mismatch",
        "uia.is_dialog.present",
        "uia.is_modal.present",
        "uia.plan.cleanup",
    }
)


def python_type(value):
    if isinstance(value, str) and type(value) is not str:
        return "str-subclass"
    name = type(value).__name__
    return name if name in KINDS else "other"


def executable_basename(value):
    # Only a bounded OS executable basename crosses the private diagnostic
    # boundary. Never a full path, arbitrary name, caption or reversible digest.
    return (
        value
        if type(value) is str
        and (
            value in PSEUDO_BASENAMES
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,249}\.exe", value, re.IGNORECASE)
        )
        else None
    )


def native_result(success, error, error_kind=None):
    return {"success": success, "win_error": error, "error_kind": error_kind}


def native_exception(exc):
    shape = error_shape(exc)
    return native_result(None, shape["os_error"], shape["error_kind"])


def image_query_result():
    return {
        "success": None,
        "win_error": None,
        "error_kind": None,
        "copied_count": None,
        "capacity": IMAGE_CAPACITY,
        "path_kind": "unknown",
        "basename": None,
    }


def empty_native_identity(pid):
    return {
        "pid": pid,
        "ppid": None,
        "basename": None,
        "snapshot_handle_bound": False,
        "identity_error": None,
        "snapshot": native_result(None, None),
        "snapshot_close": native_result(None, None),
        "open": native_result(None, None),
        "close": native_result(None, None),
        "creation_before": None,
        "creation_after": None,
        "times_before": native_result(None, None),
        "times_after": native_result(None, None),
        "queries": {key: image_query_result() for key in IMAGE_QUERIES},
    }


def private_fields_measured(report):
    # Recompute from the retained field outcomes after UIA enrichment. The
    # collector's overall flag is deliberately false before UIA is attempted.
    return all(
        record["state"] == "measured" and record["facts"]["available"] is True
        for record in report.get("snapshot_reads", [])
    ) and all(
        phase["identity_error"] is None
        and phase["ppid"] is not None
        and phase["basename"] is not None
        and all(
            phase[field]["success"] is True
            for field in (
                "open",
                "close",
                "snapshot",
                "snapshot_close",
                "times_before",
                "times_after",
            )
        )
        and all(
            query["success"] is True
            and query["path_kind"] != "unknown"
            and type(query["copied_count"]) is int
            and 0 <= query["copied_count"] < query["capacity"]
            for query in phase["queries"].values()
        )
        for row in report["private_processes"]
        for phase in (row["first"], row["readback"])
    )


def text_shape(value):
    result = {
        "python_type": python_type(value),
        "length": None,
        "utf16_units": None,
        "utf16_units_complete": False,
        "empty": None,
        "non_ascii": None,
        "control": None,
        "format": None,
        "nul": None,
        "surrogate": None,
        "flags_complete": False,
        "current_name_shape": False,
        "asset_filename_grammar": False,
    }
    if not isinstance(value, str):
        return result
    measured = value[:TEXT_SCAN]
    result.update(
        length=len(value),
        empty=len(value) == 0,
        non_ascii=any(ord(c) > 127 for c in measured),
        control=any(unicodedata.category(c) == "Cc" for c in measured),
        format=any(unicodedata.category(c) == "Cf" for c in measured),
        nul="\0" in measured,
        surrogate=any(0xD800 <= ord(c) <= 0xDFFF for c in measured),
        flags_complete=len(value) <= TEXT_SCAN,
        utf16_units_complete=len(value) <= TEXT_SCAN,
        utf16_units=sum(2 if ord(c) > 0xFFFF else 1 for c in measured),
        current_name_shape=0 < len(value) <= 256,
        asset_filename_grammar=bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", value)),
    )
    return result


def image_shape(value):
    shape = text_shape(value)
    kind = "wrong-type"
    if isinstance(value, str):
        kind = (
            "empty"
            if not value
            else "extended"
            if value.startswith("\\\\?\\")
            else "unc"
            if value.startswith("\\\\")
            else "nt-device"
            if value.startswith("\\Device\\")
            else "drive-absolute"
            if re.match(r"^[A-Za-z]:[\\/]", value)
            else "root-relative"
            if ntpath.isabs(value)
            else "relative-or-pseudo"
        )
    return {
        "text": shape,
        "path_kind": kind,
        "available": isinstance(value, str) and bool(value),
        "current_drive_predicate": isinstance(value, str)
        and bool(re.match(r"^[A-Za-z]:[\\/]", value)),
        "current_length_predicate": isinstance(value, str) and 0 < len(value) <= 1024,
    }


def birth_shape(value, category):
    kind = strict.birth_value_kind(value)
    expected = (
        kind == "finite-zero"
        if category == "windows-idle-placeholder"
        else kind in {"finite-zero", "finite-positive"}
        if category == "windows-system-placeholder"
        else kind == "finite-positive"
    )
    return {
        "python_type": python_type(value),
        "validity": kind,
        "current_birth_predicate": expected,
    }


def error_shape(exc):
    original = exc.original if isinstance(exc, passive.PassivePredicateFailure) else exc
    number = getattr(original, "winerror", None)
    if type(number) is not int:
        number = getattr(original, "errno", None)
    kind = type(original).__name__
    if isinstance(exc, strict.ObserverPrimitiveFailure):
        kind, number = exc.kind, exc.os_error
    result = {
        "error_kind": kind if isinstance(kind, str) and kind in ERROR_KINDS else "other",
        "os_error": number if type(number) is int and -(2**31) <= number < 2**32 else None,
    }
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code in CODES:
        result["predicate"] = code
    cleanup = getattr(exc, "cleanup", [])
    result["cleanup"] = (
        [code for code in cleanup if isinstance(code, str) and code in CODES]
        if isinstance(cleanup, list)
        else []
    )
    return result


def scalar_shape(value):
    return {
        "python_type": python_type(value),
        "value": value
        if type(value) is bool
        else value
        if type(value) is int and -(2**31) <= value < 2**32
        else None,
    }


def boolean_shape(value):
    return {"python_type": python_type(value), "value": value if type(value) is bool else None}


def session_shape(value):
    return {
        "python_type": python_type(value),
        "positive": type(value) is int and 0 < value < 2**32,
        "zero": type(value) is int and value == 0,
    }


def missing(reason):
    return {"state": "not-attempted", "reason": reason}


def category(pid):
    return (
        "windows-idle-placeholder"
        if pid == 0
        else "windows-system-placeholder"
        if pid == 4
        else "ordinary"
    )


def passive_errors(value):
    if not isinstance(value, dict):
        return []
    found = []
    for key, item in value.items():
        if key == "predicate" and isinstance(item, str) and item in CODES:
            found.append(item)
        elif key == "cleanup" and isinstance(item, list):
            found.extend(code for code in item if isinstance(code, str) and code in CODES)
        elif isinstance(item, dict):
            found.extend(passive_errors(item))
    return sorted(set(found))


class Census:
    def __init__(
        self, psutil, backend, source, *, checkpoint=lambda value: None, now=time.monotonic
    ):
        self.psutil, self.backend, self.checkpoint, self.now = psutil, backend, checkpoint, now
        self.deadline = now() + INTERNAL_SECONDS
        self.pid_slots, self.hwnd_slots = {}, {}
        self.raw_processes, self.raw_windows = {}, {}
        self.raw_context = {}
        self.native_identities = {}
        self.report = {
            "schema": SCHEMA,
            "source": source,
            "diagnostic_only": True,
            "strict_acceptance_qualified": False,
            "release_qualified": False,
            "product_executed": False,
            "profile_accessed": False,
            "trust_store_changed": False,
            "private_key_used": False,
            "stage": "initial",
            "caps": {
                "processes": MAX_PROCESSES,
                "windows": MAX_WINDOWS,
                "bytes": MAX_BYTES,
                "internal_seconds": INTERNAL_SECONDS,
                "collector_seconds": COLLECTOR_SECONDS,
                "owned_seconds": WORKER_SECONDS,
                "uia_seconds": UIA_SECONDS,
            },
            "context": {},
            "processes": [],
            "windows": [],
            "private_processes": [],
            "reconciliation": [],
            "anomaly_counts": {},
            "caps_hit": [],
            "coverage": {},
            "source_before": False,
            "source_after": False,
        }

    def note(self, code):
        assert code in CODES
        counts = self.report["anomaly_counts"]
        counts[code] = counts.get(code, 0) + 1

    def budget(self):
        if "output.bytes" in self.report["caps_hit"]:
            return False
        if self.now() < self.deadline:
            return True
        if "budget.deadline" not in self.report["caps_hit"]:
            self.report["caps_hit"].append("budget.deadline")
            self.note("budget.deadline")
        return False

    def read(self, code, action, project):
        if not self.budget():
            return None, missing(
                "output.bytes" if "output.bytes" in self.report["caps_hit"] else "budget.deadline"
            )
        try:
            value = action()
            return value, {"state": "measured", "facts": project(value)}
        except Exception as exc:
            self.note(code)
            shape = error_shape(exc)
            if "predicate" in shape:
                self.note(shape["predicate"])
            for cleanup in shape["cleanup"]:
                self.note(cleanup)
            return None, {"state": "error", **shape}

    def save(self, stage):
        self.report["stage"] = stage
        # Keep earlier observations and aggregate every known anomaly on overflow.
        while len(json.dumps(self.report, ensure_ascii=True).encode()) > MAX_BYTES - 16384:
            if "output.bytes" not in self.report["caps_hit"]:
                self.report["caps_hit"].append("output.bytes")
                self.note("output.bytes")
            field = "windows" if self.report["windows"] else "processes"
            if not self.report[field]:
                raise RuntimeError("Bounded fixed census header required")
            self.report[field].pop()
            key = field + "_details_unretained"
            self.report["coverage"][key] = self.report["coverage"].get(key, 0) + 1
            self.report["coverage"].update(
                all_rows_attempted=False,
                all_requested_fields_measured=False,
                readbacks_stable=False,
            )
        self.checkpoint(self.report)

    def enumeration(self, kind, action, *, readback=False):
        code = kind + (".enumerate_readback" if readback else ".enumerate")
        value, measured = self.read(
            code,
            action,
            lambda v: {
                "python_type": python_type(v),
                "count": len(v) if isinstance(v, list) else None,
            },
        )
        valid, invalid, duplicate = [], 0, 0
        if measured["state"] == "measured" and isinstance(value, list):
            seen = set()
            for item in value:
                if type(item) is not int or not (
                    0 <= item < 2**32 if kind == "process" else 0 < item < 2**64
                ):
                    invalid += 1
                elif item in seen:
                    duplicate += 1
                else:
                    valid.append(item)
                    seen.add(item)
        elif measured["state"] == "measured":
            invalid = 1
        if invalid:
            self.note(kind + ".enumeration.invalid")
        if duplicate:
            self.note(kind + ".enumeration.duplicate")
        measured.update(valid_count=len(valid), invalid_count=invalid, duplicate_count=duplicate)
        native_complete = not (
            kind == "window" and getattr(self.backend, "window_limit_hit", False)
        )
        measured["native_complete"] = native_complete
        self.report["coverage"][kind + ("_after" if readback else "_before")] = measured
        return valid, measured[
            "state"
        ] == "measured" and not invalid and not duplicate and native_complete

    def process_sample(self, pid, phase):
        cat = category(pid)
        proc, construction = self.read(
            f"process.{phase}.construct",
            lambda: self.psutil.Process(pid),
            lambda value: {"available": True},
        )
        raw, sample = {}, {"construct": construction}
        projects = {
            "name": text_shape,
            "image": image_shape,
            "birth": lambda v: birth_shape(v, cat),
            "status": lambda v: {
                "python_type": python_type(v),
                "status": v if isinstance(v, str) and v in STATUSES else "unknown",
            },
            "alive": boolean_shape,
        }
        methods = {
            "name": "name",
            "image": "exe",
            "birth": "create_time",
            "status": "status",
            "alive": "is_running",
        }
        for field in PROCESS_FIELDS:
            if construction["state"] != "measured":
                sample[field] = missing(f"process.{phase}.construct")
                continue
            value, record = self.read(
                f"process.{phase}.{field}",
                lambda field=field: getattr(proc, methods[field])(),
                projects[field],
            )
            sample[field] = record
            if record["state"] == "measured":
                raw[field] = value
                valid = (
                    record["facts"]["current_name_shape"]
                    if field == "name"
                    else record["facts"]["available"]
                    if field == "image"
                    else record["facts"]["current_birth_predicate"]
                    if field == "birth"
                    else record["facts"]["status"] != "unknown"
                    if field == "status"
                    else type(value) is bool and value
                )
                if not valid:
                    self.note(f"process.{field}.shape")
        return raw, sample

    def compare(self, left, right, fields, kind):
        result = {}
        for field in fields:
            a, b = left.get(field), right.get(field)
            comparable = (
                field in left
                and field in right
                and type(a) is type(b)
                and type(a) in (str, int, float, bool, tuple)
            )
            stable = a == b if comparable else None
            result[field] = stable
            if stable is not True:
                self.note(
                    f"{kind}.{field}.changed"
                    if stable is False
                    else f"{kind}.{field}.not_comparable"
                )
        return result

    def process_rows(self, pids):
        self.pid_slots = {pid: i for i, pid in enumerate(pids[:MAX_PROCESSES])}
        if len(pids) > MAX_PROCESSES:
            self.report["caps_hit"].append("process.limit")
            self.note("process.limit")
        attempted = 0
        for pid, slot in self.pid_slots.items():
            if not self.budget():
                break
            first, first_facts = self.process_sample(pid, "first")
            second, second_facts = self.process_sample(pid, "readback")
            row = {
                "slot": slot,
                "pid_category": category(pid),
                "first": first_facts,
                "readback": second_facts,
                "stable": self.compare(first, second, PROCESS_FIELDS, "process"),
                "warning_role": first.get("name", "").casefold()
                if isinstance(first.get("name"), str)
                and first["name"].casefold() in strict.SECURITY_PROCESSES
                else "none",
                "name_matches_image_basename": ntpath.basename(first["image"]).casefold()
                == first["name"].casefold()
                if isinstance(first.get("image"), str) and isinstance(first.get("name"), str)
                else None,
            }
            self.report["processes"].append(row)
            attempted += 1
            self.raw_processes[pid] = first
            # Cache initial OS identity before a later disappearing PID becomes
            # unqueryable. Only targeted/changed identities cross the checkpoint.
            if hasattr(self.backend, "process_identity") and self.budget():
                self.native_identities[pid] = self.identity(pid)
                if category(pid) == "ordinary" and (
                    first.get("name") == "" or second.get("name") == ""
                ):
                    self.retain_identity(pid, "empty-name", 0)
            self.report["coverage"]["process_rows_attempted"] = attempted
            self.save("processes")

    def snapshot(self):
        _, record = self.read(
            "process.identity.unavailable",
            lambda: self.backend.process_snapshot(self.budget),
            lambda _: {
                "available": getattr(self.backend, "snapshot_result", {}).get("success") is True
                and getattr(self.backend, "snapshot_close", {}).get("success") is True
            },
        )
        self.report.setdefault("snapshot_reads", []).append(record)

    def identity(self, pid):
        value, record = self.read(
            "process.identity.unavailable",
            lambda: self.backend.process_identity(pid),
            lambda _: {"available": True},
        )
        if record["state"] != "measured":
            value = empty_native_identity(pid)
            value["identity_error"] = (
                {key: item for key, item in record.items() if key != "state"}
                if record["state"] == "error"
                else error_shape(RuntimeError())
            )
        return value

    def retain_identity(self, pid, reason, attempt):
        if len(self.report["private_processes"]) >= IDENTITY_LIMIT:
            if "process.identity.limit" not in self.report["caps_hit"]:
                self.report["caps_hit"].append("process.identity.limit")
                self.note("process.identity.limit")
            return
        if not self.budget():
            return
        first = self.native_identities.get(pid)
        if first is None:
            first = self.identity(pid)
            self.native_identities[pid] = first
        readback = self.identity(pid)
        comparable = all(
            type(item[field]) is int
            for item in (first, readback)
            for field in ("creation_before", "creation_after")
        )
        matches = (
            (
                first["creation_before"]
                == first["creation_after"]
                == readback["creation_before"]
                == readback["creation_after"]
            )
            if comparable
            else None
        )
        if matches is not True:
            self.note(
                "process.identity.changed" if matches is False else "process.identity.unavailable"
            )
        self.report["private_processes"].append(
            {
                "reason": reason,
                "attempt": attempt,
                "first": first,
                "readback": readback,
                "creation_matches": matches,
            }
        )

    def reconcile(self, before, after, eligible):
        # Diagnostic reconciliation never replaces the initial stability failure.
        if not hasattr(self.backend, "process_identity"):
            return
        for attempt in range(1, RECONCILE_RETRIES + 2):
            if not self.budget():
                self.note("process.reconciliation.incomplete")
                break
            self.snapshot()
            added, removed = sorted(set(after) - set(before)), sorted(set(before) - set(after))
            self.report["reconciliation"].append(
                {
                    "attempt": attempt,
                    "added": len(added),
                    "removed": len(removed),
                    "set_stable": eligible and not added and not removed,
                }
            )
            for reason, pids in (("added", added), ("removed", removed)):
                for pid in pids:
                    self.retain_identity(pid, reason, attempt)
            if eligible and not added and not removed:
                break
            if attempt == RECONCILE_RETRIES + 1:
                self.note("process.reconciliation.incomplete")
                break
            before = after
            # Preserve the original coverage enumeration; retries have their own
            # explicit counts and invalid/error status.
            prior = self.report["coverage"]["process_after"]
            after, next_valid = self.enumeration("process", self.psutil.pids, readback=True)
            eligible = eligible and next_valid
            self.report["coverage"]["process_after"] = prior

    def window_sample(self, hwnd, phase):
        raw, sample = {}, {}
        for field in WINDOW_FIELDS:
            if field == "class":
                project = self.class_shape
            elif field == "thread_process":
                project = self.owner_shape
            elif field in {"owner", "parent", "root_owner"}:

                def project(value):
                    return {"python_type": python_type(value), "null": value == 0}
            else:
                project = boolean_shape
            value, sample[field] = self.read(
                f"window.{phase}.{field}",
                lambda field=field: self.backend.window(hwnd, field),
                project,
            )
            if sample[field]["state"] == "measured":
                raw[field] = value
                if field == "alive" and value is not True:
                    self.note("window.alive.shape")
                if (
                    field == "visible"
                    and type(value) is not bool
                    or field == "class"
                    and not sample[field]["facts"]["current_class_count_predicate"]
                ):
                    self.note(f"window.{field}.shape")
                if field == "thread_process" and (
                    not sample[field]["facts"].get("tid_positive")
                    or not sample[field]["facts"].get("pid_positive")
                ):
                    self.note("window.thread_process.shape")
        return raw, sample

    def owner_shape(self, value):
        if not isinstance(value, tuple) or len(value) != 2:
            return {
                "python_type": python_type(value),
                "pid_category": "unknown",
                "owner_process_slot": None,
                "tid_positive": False,
                "pid_positive": False,
            }
        pid, tid = value
        return {
            "python_type": "tuple",
            "pid_category": category(pid),
            "owner_process_slot": self.pid_slots.get(pid),
            "tid_positive": type(tid) is int and tid > 0,
            "pid_positive": type(pid) is int and pid > 0,
        }

    @staticmethod
    def class_shape(value):
        text, count, capacity = value
        shape = text_shape(text)
        shape.update(
            copied_count=count,
            capacity=capacity,
            truncated_or_at_capacity=count >= capacity - 1,
            current_class_count_predicate=0 < count < 255,
            known_class=text if text in passive.CLASSES else "other",
        )
        return shape

    def window_rows(self, hwnds):
        self.hwnd_slots = {hwnd: i for i, hwnd in enumerate(hwnds[:MAX_WINDOWS])}
        if len(hwnds) > MAX_WINDOWS:
            self.report["caps_hit"].append("window.limit")
            self.note("window.limit")
        for hwnd, slot in self.hwnd_slots.items():
            if not self.budget():
                break
            raw, facts = self.window_sample(hwnd, "first")
            self.raw_windows[hwnd] = raw
            self.report["windows"].append(
                {
                    "slot": slot,
                    "first": facts,
                    "readback": {},
                    "stable": {},
                    "geometry": missing("geometry.unavailable"),
                    "uia": missing("uia.unavailable"),
                }
            )
            self.report["coverage"]["window_rows_attempted"] = len(self.report["windows"])
            self.save("windows")
        for row in list(self.report["windows"]):
            hwnd = hwnds[row["slot"]]
            raw, facts = self.window_sample(hwnd, "readback")
            row["readback"] = facts
            row["stable"] = self.compare(self.raw_windows[hwnd], raw, WINDOW_FIELDS, "window")
            _, row["geometry"] = self.read(
                "geometry.unavailable",
                lambda hwnd=hwnd: self.backend.geometry(hwnd),
                geometry_shape,
            )
            if row["geometry"]["state"] == "measured":
                for code in row["geometry"]["facts"]["anomaly_codes"]:
                    self.note(code)
            self.save("geometry")
        # No UIA subprocess can be a descendant of the collector. The top-level
        # controller owns them after this collector is terminal and reaped.

    def run(self):
        # Context/window enumeration is independent of the full process scan.
        if self.backend is not None:
            for field in CONTEXT_FIELDS:
                value, self.report["context"][field] = self.read(
                    f"context.{field}",
                    lambda field=field: self.backend.context(field),
                    session_shape
                    if field == "session"
                    else boolean_shape
                    if field == "active"
                    else lambda value, field=field: context_shape(
                        value, passive_context=field == "passive_context"
                    ),
                )
                if self.report["context"][field]["state"] == "measured":
                    self.raw_context[field] = value
                    if field == "session" and not session_shape(value)["positive"]:
                        self.note("context.session.shape")
                    if field == "active" and type(value) is not bool:
                        self.note("context.active.shape")
                    if field == "passive_context" and not isinstance(value, dict):
                        self.note("context.passive_context.shape")
                    if field in {"station", "thread_desktop", "input_desktop"} and value != (
                        "WinSta0" if field == "station" else "Default"
                    ):
                        self.note(f"context.{field}.ineligible")
                    if field == "active" and value is not True:
                        self.note("context.active.ineligible")
            hwnds, windows_ok = self.enumeration("window", self.backend.windows)
        else:
            self.note("window.backend")
            hwnds, windows_ok = [], False
        pids, pids_ok = self.enumeration("process", self.psutil.pids)
        if hasattr(self.backend, "process_snapshot"):
            self.snapshot()
        self.process_rows(pids)
        if self.backend is not None:
            self.window_rows(hwnds)
        after_pids, after_pids_ok = self.enumeration("process", self.psutil.pids, readback=True)
        after_hwnds, after_windows_ok = (
            self.enumeration("window", self.backend.windows, readback=True)
            if self.backend is not None
            else ([], False)
        )
        for kind, before, after in (("process", pids, after_pids), ("window", hwnds, after_hwnds)):
            eligible = (
                pids_ok and after_pids_ok if kind == "process" else windows_ok and after_windows_ok
            )
            stable = eligible and set(before) == set(after)
            self.report["coverage"].update(
                {
                    kind + "_set_stable": stable,
                    kind + "_added": len(set(after) - set(before)),
                    kind + "_removed": len(set(before) - set(after)),
                }
            )
            if not stable:
                self.note(kind + ".enumeration.changed")
        self.reconcile(pids, after_pids, pids_ok and after_pids_ok)
        rows = [*self.report["processes"], *self.report["windows"]]
        identities_measured = private_fields_measured(self.report)
        if not identities_measured:
            self.note("process.identity.unavailable")
        measured = all(
            row.get(phase) and all(field["state"] == "measured" for field in row[phase].values())
            for row in rows
            for phase in ("first", "readback")
        )
        all_rows = (
            pids_ok
            and windows_ok
            and len(self.report["processes"]) == len(pids)
            and len(self.report["windows"]) == len(hwnds)
            and not self.report["caps_hit"]
        )
        self.report["coverage"].update(
            process_enumeration_complete=pids_ok and after_pids_ok,
            window_enumeration_complete=windows_ok and after_windows_ok,
            all_rows_attempted=all_rows,
            all_requested_fields_measured=all_rows
            and after_pids_ok
            and after_windows_ok
            and measured
            and identities_measured
            and set(self.report["context"]) == set(CONTEXT_FIELDS)
            and all(v["state"] == "measured" for v in self.report["context"].values())
            and all(
                row["geometry"]["state"] == row["uia"]["state"] == "measured"
                and all(
                    p["state"] == "measured" for p in row["uia"]["facts"]["properties"].values()
                )
                and not row["geometry"]["facts"]["anomaly_codes"]
                for row in self.report["windows"]
            ),
            readbacks_stable=all_rows
            and all(row["creation_matches"] is True for row in self.report["private_processes"])
            and after_pids_ok
            and after_windows_ok
            and all(
                row["stable"] and all(value is True for value in row["stable"].values())
                for row in rows
            )
            and set(pids) == set(after_pids)
            and set(hwnds) == set(after_hwnds),
            anomalies_present=bool(self.report["anomaly_counts"]),
        )
        self.save("collected")
        return self.report


def geometry_shape(value):
    result = {
        key: (boolean_shape if key in {"foreground", "screen_intersects"} else scalar_shape)(
            value.get(key)
        )
        for key in GEOMETRY_FIELDS
        if key != "rect"
    }
    rect = value.get("rect")
    valid = (
        isinstance(rect, list)
        and len(rect) == 4
        and all(type(v) is int and -(2**31) <= v < 2**31 for v in rect)
    )
    result["rect"] = {
        "python_type": python_type(rect),
        "valid": valid,
        "ordered": rect[2] >= rect[0] and rect[3] >= rect[1] if valid else None,
        "empty": rect[2] == rect[0] or rect[3] == rect[1] if valid else None,
        "negative_coordinates": any(v < 0 for v in rect) if valid else None,
    }
    result["anomaly_codes"] = passive_errors(value)
    result["foreground_null"] = value.get("foreground_null")
    result["monitor_count"] = value.get("monitor_count")
    result["monitor_invalid_count"] = value.get("monitor_invalid_count")
    return result


def independent_geometry(native, hwnd):
    """A rectangle/DWM/DPI failure cannot prevent the other read-only fields."""

    class Rect(ctypes.Structure):
        _fields_ = [(key, ctypes.c_int32) for key in ("left", "top", "right", "bottom")]

    result = {key: None for key in GEOMETRY_FIELDS}
    result.update(
        geometry_errors={}, foreground_null=None, monitor_count=None, monitor_invalid_count=None
    )
    errors = result["geometry_errors"]

    def attempt(key, code, action):
        try:
            return action()
        except Exception as exc:
            errors[key] = passive.failure(
                exc
                if isinstance(exc, passive.PassivePredicateFailure)
                else passive.PassivePredicateFailure(code, exc=exc)
            )
            return None

    def foreground():
        value = native.invoke(native.api, "GetForegroundWindow", ctypes.c_void_p, [])
        result["foreground_null"] = not bool(value)
        return value == hwnd

    result["foreground"] = attempt("foreground", "passive.geometry.GetForegroundWindow", foreground)

    def rectangle():
        bounds = Rect()
        if not native.invoke(
            native.api,
            "GetWindowRect",
            ctypes.c_int32,
            [ctypes.c_void_p, ctypes.POINTER(Rect)],
            hwnd,
            ctypes.byref(bounds),
        ):
            raise OSError(strict.win32_error(), "Rectangle unavailable")
        if bounds.right < bounds.left or bounds.bottom < bounds.top:
            raise passive.PassivePredicateFailure("passive.geometry.rect_order")
        return [bounds.left, bounds.top, bounds.right, bounds.bottom]

    result["rect"] = attempt("rect", "passive.geometry.rect_api", rectangle)

    def cloaking():
        dll = ctypes.WinDLL("dwmapi", use_last_error=True, winmode=0x800)
        value = ctypes.c_uint32()
        hr = native.invoke(
            dll,
            "DwmGetWindowAttribute",
            ctypes.c_int32,
            [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32],
            hwnd,
            14,
            ctypes.byref(value),
            ctypes.sizeof(value),
        )
        if hr < 0:
            raise OSError(hr & 0xFFFFFFFF, "DWM status unavailable")
        if value.value & ~7:
            raise passive.PassivePredicateFailure("passive.geometry.cloak_bits")
        return int(value.value)

    result["cloaked"] = attempt("cloaked", "passive.geometry.cloak_status", cloaking)

    def monitors():
        bounds, failures = [], []
        callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(Rect), ctypes.c_ssize_t
        )

        @callback_type
        def collect(_monitor, _dc, pointer, _data):
            try:
                if len(bounds) + len(failures) >= 128:
                    failures.append("passive.geometry.monitor_limit")
                    return 0
                if not pointer:
                    failures.append("passive.geometry.monitor_pointer")
                else:
                    value = pointer.contents
                    if value.right <= value.left or value.bottom <= value.top:
                        failures.append("passive.geometry.monitor_order")
                    else:
                        bounds.append((value.left, value.top, value.right, value.bottom))
                return 1
            except Exception:
                failures.append("passive.geometry.monitor_callback")
                return 1

        complete = native.invoke(
            native.api,
            "EnumDisplayMonitors",
            ctypes.c_int32,
            [ctypes.c_void_p, ctypes.c_void_p, callback_type, ctypes.c_ssize_t],
            None,
            None,
            collect,
            0,
        )
        result.update(monitor_count=len(bounds), monitor_invalid_count=len(failures))
        for index, code in enumerate(sorted(set(failures))):
            errors["monitor-" + str(index)] = passive.failure(passive.PassivePredicateFailure(code))
        if not complete:
            raise passive.PassivePredicateFailure("passive.geometry.monitor_api")
        if not bounds:
            raise passive.PassivePredicateFailure("passive.geometry.monitor_empty")
        rect = result["rect"]
        if rect is None or failures:
            raise passive.PassivePredicateFailure("passive.geometry.monitor_rect")
        return any(
            max(rect[0], a) < min(rect[2], right) and max(rect[1], b) < min(rect[3], bottom)
            for a, b, right, bottom in bounds
        )

    result["screen_intersects"] = attempt(
        "screen_intersects", "passive.geometry.EnumDisplayMonitors", monitors
    )

    def awareness():
        context = native.invoke(native.api, "GetThreadDpiAwarenessContext", ctypes.c_void_p, [])
        value = native.invoke(
            native.api,
            "GetAwarenessFromDpiAwarenessContext",
            ctypes.c_int32,
            [ctypes.c_void_p],
            context,
        )
        if value not in (0, 1, 2):
            raise passive.PassivePredicateFailure("passive.geometry.dpi_value")
        return value

    result["dpi_awareness"] = attempt(
        "dpi_awareness", "passive.geometry.GetAwarenessFromDpiAwarenessContext", awareness
    )
    return result


def uia_shape(value):
    # UIA's worker already projects root properties; never pass through arbitrary content.
    if not isinstance(value, dict) or set(value) != {
        "properties",
        "anomaly_codes",
        "lifecycle",
        "context",
        "identity",
        "backend_closed",
        "variant_facts",
    }:
        raise ValueError("Fixed UIA census envelope required")
    validate_safe(value)
    validate_uia(value)
    return value


def context_shape(value, *, passive_context=False):
    if not passive_context:
        return {
            "text": text_shape(value),
            "expected_default": value == "Default",
            "expected_winsta0": value == "WinSta0",
        }
    else:
        value = value if isinstance(value, dict) else {}
        return {
            "shell_null": value.get("shell_hwnd") == 0,
            "console_null": value.get("console_hwnd") == 0,
            "windows_directory": image_shape(value.get("windows_directory")),
            "program_files": image_shape(value.get("program_files")),
        }


class NativeBackend:
    """Each read is independent; no desktop switching, input, captions or tree walking."""

    def __init__(self, source):
        self.source = source
        self.api = ctypes.WinDLL("user32", use_last_error=True, winmode=0x800)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True, winmode=0x800)
        self.desktop_handle = None
        self.input_default = False
        self.window_limit_hit = False
        self.snapshot_rows, self.snapshot_result = {}, native_result(None, None)

    @staticmethod
    def invoke(dll, name, result, arguments, *values):
        method = getattr(dll, name)
        method.restype, method.argtypes = result, arguments
        ctypes.set_last_error(0)
        return method(*values)

    def process_snapshot(self, budget):
        # PROCESSENTRY32W uses 32-bit DWORD/LONG and pointer-sized heap ID.
        u32, ptr = ctypes.c_uint32, ctypes.c_void_p

        class Entry(ctypes.Structure):
            _fields_ = [
                ("size", u32),
                ("usage", u32),
                ("pid", u32),
                ("heap", ctypes.c_size_t),
                ("module", u32),
                ("threads", u32),
                ("ppid", u32),
                ("priority", ctypes.c_int32),
                ("flags", u32),
                ("name", ctypes.c_uint16 * 260),
            ]

        rows, result = {}, native_result(False, None)
        self.snapshot_close = native_result(None, None)
        try:
            handle = self.invoke(self.kernel, "CreateToolhelp32Snapshot", ptr, [u32, u32], 2, 0)
        except Exception as exc:
            self.snapshot_rows, self.snapshot_result = {}, native_exception(exc)
            return
        if handle == ctypes.c_void_p(-1).value or not handle:
            self.snapshot_rows = rows
            self.snapshot_result = native_result(False, ctypes.get_last_error())
            return
        try:
            entry = Entry()
            entry.size = ctypes.sizeof(Entry)
            for index in range(MAX_PROCESSES + 1):
                if not budget():
                    break
                success = self.invoke(
                    self.kernel,
                    "Process32FirstW" if index == 0 else "Process32NextW",
                    ctypes.c_int32,
                    [ptr, ctypes.POINTER(Entry)],
                    handle,
                    ctypes.byref(entry),
                )
                error = ctypes.get_last_error() if not success else None
                if not success:
                    result = native_result(error == 18, error)  # ERROR_NO_MORE_FILES
                    break
                if index == MAX_PROCESSES:
                    break  # Explicit partial snapshot, never silently call it complete.
                raw = (
                    bytes(entry.name).decode("utf-16-le", errors="surrogatepass").split("\0", 1)[0]
                )
                rows[int(entry.pid)] = (int(entry.ppid), executable_basename(raw))
        except Exception as exc:
            result = native_exception(exc)
        finally:
            try:
                success = self.invoke(self.kernel, "CloseHandle", ctypes.c_int32, [ptr], handle)
                close = native_result(
                    bool(success), ctypes.get_last_error() if not success else None
                )
            except Exception as exc:
                close = native_exception(exc)
            self.snapshot_rows, self.snapshot_result = rows, result
            self.snapshot_close = close

    def process_identity(self, pid):
        u32, ptr = ctypes.c_uint32, ctypes.c_void_p

        class FileTime(ctypes.Structure):
            _fields_ = [("low", u32), ("high", u32)]

        ppid, basename = self.snapshot_rows.get(pid, (None, None))
        result = empty_native_identity(pid)
        result.update(
            ppid=ppid,
            basename=basename,
            snapshot=self.snapshot_result.copy(),
            snapshot_close=getattr(self, "snapshot_close", native_result(None, None)).copy(),
        )
        try:
            handle = self.invoke(
                self.kernel, "OpenProcess", ptr, [u32, ctypes.c_int32, u32], 0x1000, False, pid
            )
        except Exception as exc:
            result["open"] = native_exception(exc)
            return result
        result["open"] = native_result(
            bool(handle), ctypes.get_last_error() if not handle else None
        )
        if not handle:
            return result

        def read_times(phase):
            creation, exit_time, kernel, user = FileTime(), FileTime(), FileTime(), FileTime()
            success = self.invoke(
                self.kernel,
                "GetProcessTimes",
                ctypes.c_int32,
                [ptr] + [ctypes.POINTER(FileTime)] * 4,
                handle,
                ctypes.byref(creation),
                ctypes.byref(exit_time),
                ctypes.byref(kernel),
                ctypes.byref(user),
            )
            result["times_" + phase] = native_result(
                bool(success), ctypes.get_last_error() if not success else None
            )
            if success:
                result["creation_" + phase] = (int(creation.high) << 32) | int(creation.low)

        def times(phase):
            try:
                read_times(phase)
            except Exception as exc:
                result["times_" + phase] = native_exception(exc)

        def image_query(key):
            buffer, count = ctypes.create_unicode_buffer(IMAGE_CAPACITY), u32(IMAGE_CAPACITY)
            if key == "device-image":
                copied = self.invoke(
                    self.kernel,
                    "K32GetProcessImageFileNameW",
                    u32,
                    [ptr, ctypes.c_wchar_p, u32],
                    handle,
                    buffer,
                    IMAGE_CAPACITY,
                )
                success, length = bool(copied), int(copied)
            else:
                copied = self.invoke(
                    self.kernel,
                    "QueryFullProcessImageNameW",
                    ctypes.c_int32,
                    [ptr, u32, ctypes.c_wchar_p, ctypes.POINTER(u32)],
                    handle,
                    int(key == "native-image"),
                    buffer,
                    ctypes.byref(count),
                )
                success, length = bool(copied), int(count.value)
            error = ctypes.get_last_error() if not success else None
            query = image_query_result()
            query.update(success=success, win_error=error, copied_count=length)
            if success and 0 <= length < IMAGE_CAPACITY:
                text = buffer[:length]
                query.update(
                    path_kind=image_shape(text)["path_kind"],
                    basename=executable_basename(ntpath.basename(text)),
                )
            return query

        try:
            times("before")
            for key in sorted(IMAGE_QUERIES):
                try:
                    result["queries"][key] = image_query(key)
                except Exception as exc:
                    result["queries"][key].update(native_exception(exc))
            times("after")
        finally:
            try:
                success = self.invoke(self.kernel, "CloseHandle", ctypes.c_int32, [ptr], handle)
                result["close"] = native_result(
                    bool(success), ctypes.get_last_error() if not success else None
                )
            except Exception as exc:
                result["close"] = native_exception(exc)
        return result

    def user_object_name(self, handle):
        from ctypes import wintypes as w

        if not handle:
            raise OSError(strict.win32_error(), "Borrowed object unavailable")
        buffer, needed = ctypes.create_unicode_buffer(512), w.DWORD()
        if not self.invoke(
            self.api,
            "GetUserObjectInformationW",
            w.BOOL,
            [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)],
            handle,
            2,
            buffer,
            ctypes.sizeof(buffer),
            ctypes.byref(needed),
        ):
            raise OSError(strict.win32_error(), "Object name unavailable")
        return buffer.value

    def context(self, field):
        from ctypes import wintypes as w

        if field == "session":
            return strict.local_process_session(os.getpid())
        if field == "active":
            return strict.local_session_active(strict.local_process_session(os.getpid()))
        if field == "station":
            handle = self.invoke(self.api, "GetProcessWindowStation", w.HANDLE, [])
            return self.user_object_name(handle)
        if field == "thread_desktop":
            thread = self.invoke(self.kernel, "GetCurrentThreadId", w.DWORD, [])
            handle = self.invoke(self.api, "GetThreadDesktop", w.HANDLE, [w.DWORD], thread)
            return self.user_object_name(handle)
        if field == "input_desktop":
            self.desktop_handle = self.invoke(
                self.api, "OpenInputDesktop", w.HANDLE, [w.DWORD, w.BOOL, w.DWORD], 0, False, 1
            )
            name = self.user_object_name(self.desktop_handle)
            self.input_default = name == "Default"
            return name
        return passive.native_context()

    def windows(self):
        from ctypes import wintypes as w

        if not self.desktop_handle or not self.input_default:
            raise RuntimeError("window.desktop_unavailable")
        handles, callback_error = [], []
        self.window_limit_hit = False
        callback_type = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

        @callback_type
        def collect(hwnd, _):
            try:
                # No field reads or policy predicates inside enumeration.
                # Keep one extra handle to expose overflow instead of a false ALL claim.
                handles.append(int(hwnd))
                if len(handles) > MAX_WINDOWS:
                    self.window_limit_hit = True
                    return False
                return True
            except Exception:
                callback_error.append(True)
                return False

        complete = self.invoke(
            self.api,
            "EnumDesktopWindows",
            w.BOOL,
            [w.HANDLE, callback_type, w.LPARAM],
            self.desktop_handle,
            collect,
            0,
        )
        if callback_error:
            raise RuntimeError("window.enumeration.invalid")
        if not complete and not self.window_limit_hit:
            raise OSError(strict.win32_error(), "Desktop enumeration unavailable")
        return handles

    def window(self, hwnd, field):
        from ctypes import wintypes as w

        if field in {"alive", "visible"}:
            return bool(
                self.invoke(
                    self.api,
                    "IsWindow" if field == "alive" else "IsWindowVisible",
                    w.BOOL,
                    [w.HWND],
                    hwnd,
                )
            )
        if field == "thread_process":
            pid = w.DWORD()
            tid = self.invoke(
                self.api,
                "GetWindowThreadProcessId",
                w.DWORD,
                [w.HWND, ctypes.POINTER(w.DWORD)],
                hwnd,
                ctypes.byref(pid),
            )
            if not tid:
                raise OSError(strict.win32_error(), "Window owner unavailable")
            return int(pid.value), int(tid)
        if field == "class":
            buffer = ctypes.create_unicode_buffer(512)
            count = self.invoke(
                self.api,
                "GetClassNameW",
                ctypes.c_int,
                [w.HWND, w.LPWSTR, ctypes.c_int],
                hwnd,
                buffer,
                len(buffer),
            )
            if not count:
                raise OSError(strict.win32_error(), "Window class unavailable")
            return buffer.value, count, len(buffer)
        if field == "parent":
            value = self.invoke(self.api, "GetParent", w.HWND, [w.HWND], hwnd)
        else:
            value = self.invoke(
                self.api,
                "GetWindow" if field == "owner" else "GetAncestor",
                w.HWND,
                [w.HWND, w.UINT],
                hwnd,
                4 if field == "owner" else 3,
            )
        error = strict.win32_error()
        if not value and error:
            raise OSError(error, "Window relationship unavailable")
        return int(value or 0)

    def geometry(self, hwnd):
        return independent_geometry(self, hwnd)

    def close(self):
        from ctypes import wintypes as w

        if self.desktop_handle:
            handle, self.desktop_handle = self.desktop_handle, None
            if not self.invoke(self.api, "CloseDesktop", w.BOOL, [w.HANDLE], handle):
                raise OSError(strict.win32_error(), "Owned desktop close unavailable")


LIFECYCLE_KEYS = {
    "direct_worker",
    "worker_ready",
    "image_same",
    "hash_same",
    "parent_same",
    "argv0_path_same",
    "argv_tail_same",
    "birth_stable",
    "worker_reaped",
    "worker_terminated",
    "timed_out",
    "exit_code",
    "stdout_bytes",
    "stderr_bytes",
    "output_measured",
    "observer_primitive",
    "observer_cleanup_primitive",
    "barrier_cleanup_primitive",
    "output_measurement_primitive",
}


def qualified_lifecycle(value):
    return (
        all(
            value.get(key) is True
            for key in (
                "direct_worker",
                "worker_ready",
                "image_same",
                "hash_same",
                "parent_same",
                "argv0_path_same",
                "argv_tail_same",
                "birth_stable",
                "worker_reaped",
                "output_measured",
            )
        )
        and value.get("timed_out") is False
        and value.get("worker_terminated") is False
        and value.get("exit_code") == 0
        and type(value.get("stdout_bytes")) is int
        and 0 <= value["stdout_bytes"] <= 32768
        and type(value.get("stderr_bytes")) is int
        and 0 <= value["stderr_bytes"] <= 262144
        and not any(
            key in value
            for key in (
                "observer_cleanup_primitive",
                "barrier_cleanup_primitive",
                "output_measurement_primitive",
            )
        )
    )


def lifecycle_shape(metadata):
    return {
        key: value
        for key, value in metadata.items()
        if key in LIFECYCLE_KEYS
        and (
            value is None
            or type(value) is bool
            or type(value) is int
            or isinstance(value, str)
            and value in CODES
        )
    }


def census_command(source, mode, *tail):
    # Reuse the exact qualified interpreter/site/bootstrap and image/path policy.
    command = list(strict.observation_command(source))
    command[7] = str(strict.local_image_path(str(Path(__file__).resolve())))
    command[8] = mode
    return tuple(command) + tuple(tail)


def owned(command, timeout):
    metadata = {
        "timeout_seconds": timeout,
        "timed_out": False,
        "output_measured": False,
        "exit_code": None,
        "stdout_bytes": 0,
        "stderr_bytes": 0,
    }
    problem = None
    with tempfile.TemporaryFile() as outgoing, tempfile.TemporaryFile() as errors:
        try:
            strict.observation_process(command, metadata, outgoing, errors)
        except Exception as exc:
            problem = error_shape(exc)
        finally:
            try:
                strict.measure_observer_output(metadata, outgoing, errors)
            except Exception as exc:
                problem = problem or error_shape(exc)
        outgoing.seek(0)
        raw = outgoing.read(32769)
    return raw, lifecycle_shape(metadata), problem


def run_uia(source, hwnd, deadline, expected_owner, expected_session):
    # The same proven handle owner/reap/identity launcher isolates each root provider.
    timeout = min(UIA_SECONDS, max(0, deadline - time.monotonic() - 5))
    if timeout <= 0:
        return {
            "properties": {key: missing("budget.deadline") for key in passive.PROPERTIES},
            "anomaly_codes": ["budget.deadline"],
            "lifecycle": {},
            "variant_facts": {},
            "context": {},
            "identity": {},
            "backend_closed": False,
        }
    raw, lifecycle, problem = owned(
        census_command(
            source,
            "--uia-worker",
            "--hwnd",
            str(hwnd),
            "--pid",
            str(expected_owner[0]),
            "--tid",
            str(expected_owner[1]),
            "--session",
            str(expected_session),
        ),
        timeout,
    )
    failures = []
    if problem or not qualified_lifecycle(lifecycle):
        failures.append("uia.lifecycle")
        if problem and problem.get("predicate") in CODES:
            failures.append(problem["predicate"])
    try:
        result = json.loads(raw)
        validate_safe(result)
        validate_uia(result)
        if set(result) != {
            "properties",
            "anomaly_codes",
            "lifecycle",
            "context",
            "identity",
            "backend_closed",
            "variant_facts",
        }:
            raise ValueError("Fixed UIA envelope required")
    except (ValueError, TypeError):
        result = {
            "properties": {key: missing("uia.output") for key in passive.PROPERTIES},
            "anomaly_codes": [],
            "lifecycle": {},
            "variant_facts": {},
            "context": {},
            "identity": {},
            "backend_closed": False,
        }
        failures.append("uia.output")
    result["lifecycle"] = lifecycle
    result["anomaly_codes"] = sorted(set(result["anomaly_codes"] + failures))
    return result


def project_uia(value, hwnd, owner_pid=None):
    properties = {}
    anomalies = passive_errors(value)
    for key, (_, kind) in passive.PROPERTIES.items():
        item = value.get(key)
        errors = value.get("property_errors", {})
        if key in errors:
            properties[key] = {"state": "error", "anomaly_codes": passive_errors(errors[key])}
        elif type(item) is kind:
            facts = scalar_shape(item)
            if key in {"pid", "native_hwnd"}:
                # Avoid persisting ephemeral native identities.
                facts.pop("value")
                facts.update(
                    zero=item == 0,
                    matches_expected=item == (owner_pid if key == "pid" else hwnd)
                    if key != "pid" or owner_pid is not None
                    else None,
                )
            properties[key] = {"state": "measured", "facts": facts}
            if key in {"pid", "native_hwnd"} and facts["matches_expected"] is False:
                anomalies.append(f"uia.{key}.mismatch")
            if key in {"is_dialog", "is_modal"} and item is True:
                anomalies.append(f"uia.{key}.present")
        else:
            properties[key] = missing("uia.unavailable")
    return {
        "properties": properties,
        "anomaly_codes": sorted(set(anomalies)),
        "lifecycle": {},
        "context": {},
        "identity": {},
        "backend_closed": False,
        "variant_facts": value.get("variant_facts", {}),
    }


# No free text or dynamic keys cross the checkpoint/subworker boundary.
SAFE_KEYS = set(
    "schema source commit tree diagnostic_only strict_acceptance_qualified release_qualified product_executed profile_accessed trust_store_changed private_key_used stage caps processes windows bytes internal_seconds owned_seconds uia_seconds context anomaly_counts caps_hit coverage source_before source_after slot pid_category first readback stable warning_role name_matches_image_basename construct state facts reason name image birth status alive python_type length utf16_units empty non_ascii control format nul surrogate flags_complete current_name_shape asset_filename_grammar text path_kind available current_drive_predicate current_length_predicate validity current_birth_predicate error_kind os_error predicate cleanup value thread_process class owner parent root_owner geometry uia owner_process_slot tid_positive pid_positive null copied_count capacity truncated_or_at_capacity current_class_count_predicate known_class rect cloaked screen_intersects dpi_awareness foreground valid ordered negative_coordinates anomaly_codes properties lifecycle session active station thread_desktop input_desktop passive_context expected_default expected_winsta0 shell_null console_null windows_directory program_files process_rows_attempted window_rows_attempted process_details_unretained windows_details_unretained process_enumeration_complete window_enumeration_complete all_rows_attempted all_requested_fields_measured readbacks_stable anomalies_present process_set_stable window_set_stable process_added process_removed window_added window_removed process_before process_after window_before window_after valid_count invalid_count duplicate_count count backend_closed source_verified_after collection_complete".split()
)
SAFE_KEYS.update({"zero", "matches_expected", "utf16_units_complete"})
SAFE_KEYS.add("processes_details_unretained")
SAFE_KEYS.update({"native_complete", "worker_error", "backend_error"})
SAFE_KEYS.update(
    {"positive", "collector_seconds", "controller_context", "controller_backend_closed"}
)
SAFE_KEYS.update({"foreground_null", "monitor_count", "monitor_invalid_count", "identity"})
SAFE_KEYS.update(PROCESS_FIELDS)
SAFE_KEYS.update(WINDOW_FIELDS)
SAFE_KEYS.update(passive.PROPERTIES)
SAFE_KEYS.update(
    {
        "variant_facts",
        "variant_tag",
        "read_hresult",
        "check_hresult",
        "check_bool",
        "not_supported",
        "type_matches",
        "bool_valid",
        "typed_value",
        "clear_hresult",
        "semantic",
    }
)
SAFE_KEYS.update(LIFECYCLE_KEYS)
SAFE_KEYS.update(
    {
        "private_processes",
        "reconciliation",
        "attempt",
        "added",
        "removed",
        "set_stable",
        "ppid",
        "basename",
        "snapshot",
        "snapshot_close",
        "open",
        "close",
        "success",
        "win_error",
        "creation_before",
        "creation_after",
        "times_before",
        "times_after",
        "queries",
    }
)
SAFE_KEYS.update(IMAGE_QUERIES)
SAFE_KEYS.update({"snapshot_reads", "snapshot_handle_bound", "identity_error", "creation_matches"})
SAFE_KEYS.update(CODES)
SAFE_VALUES = (
    set(CODES)
    | KINDS
    | ERROR_KINDS
    | STATUSES
    | strict.BIRTH_VALUE_KINDS
    | strict.NAME_SCAN_CATEGORIES
    | strict.SECURITY_PROCESSES
    | passive.CLASSES
)
SAFE_VALUES.update(
    {
        SCHEMA,
        "initial",
        "processes",
        "windows",
        "geometry",
        "uia",
        "finished",
        "collected",
        "measured",
        "error",
        "not-attempted",
        "none",
        "unknown",
        "empty",
        "extended",
        "unc",
        "nt-device",
        "drive-absolute",
        "root-relative",
        "relative-or-pseudo",
        "wrong-type",
        "typed",
        "unsupported",
        "unread",
        "read-failed",
        "check-failed",
        "empty-name",
        "added",
        "removed",
    }
)


def validate_safe(value, path=(), depth=0):
    if depth > 16:
        raise ValueError("Bounded checkpoint depth required")
    if value is None or type(value) is bool or type(value) is int and -(2**63) <= value < 2**64:
        return
    if isinstance(value, str):
        if (
            value in SAFE_VALUES
            or path in {("source", "commit"), ("source", "tree")}
            and re.fullmatch(r"[0-9a-f]{40}", value)
            or path
            in {("private_processes", phase, "basename") for phase in ("first", "readback")}
            | {
                ("private_processes", phase, "queries", query, "basename")
                for phase in ("first", "readback")
                for query in IMAGE_QUERIES
            }
            and executable_basename(value) == value
        ):
            return
    elif isinstance(value, dict) and len(value) <= len(SAFE_KEYS):
        for key, item in value.items():
            if key not in SAFE_KEYS:
                raise ValueError("Fixed checkpoint keys required")
            validate_safe(item, (*path, key), depth + 1)
        return
    elif isinstance(value, list) and len(value) <= MAX_PROCESSES:
        for item in value:
            validate_safe(item, path, depth + 1)
        return
    raise ValueError("Fixed sanitized checkpoint values required")


TEXT_FIELDS = set(text_shape(None))


def exact(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError("Exact diagnostic field map required")


def boolean(value, *, nullable=False):
    if type(value) is not bool and not (nullable and value is None):
        raise ValueError("Measured boolean required")


def integer(value, low=0, high=2**32, *, nullable=False):
    if nullable and value is None:
        return
    if type(value) is not int or not low <= value < high:
        raise ValueError("Bounded measured integer required")


def enum(value, choices):
    if not isinstance(value, str) or value not in choices:
        raise ValueError("Fixed diagnostic enum required")


def code_list(value):
    if not isinstance(value, list) or len(value) > len(CODES):
        raise ValueError("Bounded fixed anomaly list required")
    for code in value:
        enum(code, CODES)


def validate_error(value):
    if (
        not isinstance(value, dict)
        or not {"error_kind", "os_error", "cleanup"} <= set(value)
        or set(value) - {"error_kind", "os_error", "cleanup", "predicate"}
    ):
        raise ValueError("Fixed causal error required")
    enum(value["error_kind"], ERROR_KINDS)
    integer(value["os_error"], -(2**31), 2**32, nullable=True)
    code_list(value["cleanup"])
    if "predicate" in value:
        enum(value["predicate"], CODES)


def validate_text(value):
    exact(value, TEXT_FIELDS)
    enum(value["python_type"], KINDS)
    for key in ("length", "utf16_units"):
        integer(value[key], nullable=True)
    for key in TEXT_FIELDS - {"python_type", "length", "utf16_units"}:
        boolean(
            value[key],
            nullable=key
            not in {
                "flags_complete",
                "utf16_units_complete",
                "current_name_shape",
                "asset_filename_grammar",
            },
        )


def validate_facts(kind, value):
    if kind == "text":
        validate_text(value)
    elif kind == "image":
        exact(
            value,
            {
                "text",
                "path_kind",
                "available",
                "current_drive_predicate",
                "current_length_predicate",
            },
        )
        validate_text(value["text"])
        enum(
            value["path_kind"],
            {
                "wrong-type",
                "empty",
                "extended",
                "unc",
                "nt-device",
                "drive-absolute",
                "root-relative",
                "relative-or-pseudo",
            },
        )
        for key in {"available", "current_drive_predicate", "current_length_predicate"}:
            boolean(value[key])
    elif kind == "birth":
        exact(value, {"python_type", "validity", "current_birth_predicate"})
        enum(value["python_type"], KINDS)
        enum(value["validity"], strict.BIRTH_VALUE_KINDS)
        boolean(value["current_birth_predicate"])
    elif kind in {"bool", "scalar"}:
        exact(value, {"python_type", "value"})
        enum(value["python_type"], KINDS)
        if kind == "bool":
            boolean(value["value"], nullable=True)
        elif value["value"] is not None and type(value["value"]) is not bool:
            integer(value["value"], -(2**31), 2**32)
    elif kind == "session":
        exact(value, {"python_type", "positive", "zero"})
        enum(value["python_type"], KINDS)
        boolean(value["positive"])
        boolean(value["zero"])
    elif kind == "construct":
        exact(value, {"available"})
        boolean(value["available"])
    elif kind == "status":
        exact(value, {"python_type", "status"})
        enum(value["python_type"], KINDS)
        enum(value["status"], STATUSES | {"unknown"})
    elif kind == "owner":
        exact(
            value,
            {"python_type", "pid_category", "owner_process_slot", "tid_positive", "pid_positive"},
        )
        enum(value["python_type"], KINDS)
        enum(value["pid_category"], strict.NAME_SCAN_CATEGORIES | {"unknown"})
        integer(value["owner_process_slot"], high=MAX_PROCESSES, nullable=True)
        boolean(value["tid_positive"])
        boolean(value["pid_positive"])
    elif kind == "handle":
        exact(value, {"python_type", "null"})
        enum(value["python_type"], KINDS)
        boolean(value["null"])
    elif kind == "class":
        extra = {
            "copied_count",
            "capacity",
            "truncated_or_at_capacity",
            "current_class_count_predicate",
            "known_class",
        }
        exact(value, TEXT_FIELDS | extra)
        validate_text({key: value[key] for key in TEXT_FIELDS})
        integer(value["copied_count"], -(2**31), 513)
        integer(value["capacity"], 1, 513)
        boolean(value["truncated_or_at_capacity"])
        boolean(value["current_class_count_predicate"])
        enum(value["known_class"], passive.CLASSES | {"other"})
    elif kind == "context-name":
        exact(value, {"text", "expected_default", "expected_winsta0"})
        validate_text(value["text"])
        boolean(value["expected_default"])
        boolean(value["expected_winsta0"])
    elif kind == "passive-context":
        exact(value, {"shell_null", "console_null", "windows_directory", "program_files"})
        boolean(value["shell_null"])
        boolean(value["console_null"])
        validate_facts("image", value["windows_directory"])
        validate_facts("image", value["program_files"])
    elif kind == "geometry":
        exact(
            value,
            {
                *GEOMETRY_FIELDS,
                "anomaly_codes",
                "foreground_null",
                "monitor_count",
                "monitor_invalid_count",
            },
        )
        for key in GEOMETRY_FIELDS:
            if key != "rect":
                validate_facts(
                    "bool" if key in {"screen_intersects", "foreground"} else "scalar", value[key]
                )
        exact(value["rect"], {"python_type", "valid", "ordered", "empty", "negative_coordinates"})
        enum(value["rect"]["python_type"], KINDS)
        boolean(value["rect"]["valid"])
        for key in ("ordered", "empty", "negative_coordinates"):
            boolean(value["rect"][key], nullable=True)
        code_list(value["anomaly_codes"])
        boolean(value["foreground_null"], nullable=True)
        integer(value["monitor_count"], high=129, nullable=True)
        integer(value["monitor_invalid_count"], high=130, nullable=True)
    elif kind == "uia":
        validate_uia(value)
    elif kind == "uia-identity":
        exact(value, {"python_type", "zero", "matches_expected"})
        enum(value["python_type"], KINDS)
        boolean(value["zero"])
        boolean(value["matches_expected"], nullable=True)
    elif kind == "enumeration":
        exact(value, {"python_type", "count"})
        enum(value["python_type"], KINDS)
        integer(value["count"], nullable=True)
    else:
        raise ValueError("Known diagnostic fact schema required")


def validate_record(value, kind):
    if not isinstance(value, dict):
        raise ValueError("Typed observation record required")
    state = value.get("state")
    if state == "not-attempted":
        exact(value, {"state", "reason"})
        enum(value["reason"], CODES)
    elif state == "error":
        validate_error({key: item for key, item in value.items() if key != "state"})
    elif state == "measured":
        exact(value, {"state", "facts"})
        validate_facts(kind, value["facts"])
    else:
        raise ValueError("Fixed observation state required")


def validate_lifecycle(value):
    if not isinstance(value, dict) or set(value) - LIFECYCLE_KEYS:
        raise ValueError("Fixed owned lifecycle required")
    for key, item in value.items():
        if key.endswith("primitive"):
            enum(item, CODES)
        elif key in {"exit_code", "stdout_bytes", "stderr_bytes"}:
            integer(
                item,
                -(2**31) if key == "exit_code" else 0,
                2**32 if key == "exit_code" else 2**63,
                nullable=True,
            )
        else:
            boolean(item)


def validate_uia(value):
    exact(
        value,
        {
            "properties",
            "anomaly_codes",
            "lifecycle",
            "context",
            "identity",
            "backend_closed",
            "variant_facts",
        },
    )
    if not isinstance(value["variant_facts"], dict) or set(value["variant_facts"]) - set(
        passive.PROPERTIES
    ):
        raise ValueError("Exact private VARIANT facts required")
    for property_name, facts in value["variant_facts"].items():
        exact(
            facts,
            {
                "variant_tag",
                "read_hresult",
                "check_hresult",
                "check_bool",
                "not_supported",
                "type_matches",
                "bool_valid",
                "typed_value",
                "clear_hresult",
                "semantic",
            },
        )
        integer(facts["variant_tag"], high=65536, nullable=True)
        for key in ("read_hresult", "check_hresult", "check_bool", "clear_hresult"):
            integer(facts[key], -(2**31), 2**31, nullable=True)
        boolean(facts["not_supported"], nullable=True)
        boolean(facts["type_matches"])
        boolean(facts["bool_valid"], nullable=True)
        if property_name in {"pid", "native_hwnd"}:
            if facts["typed_value"] is not None:
                raise ValueError("No raw UIA identity values required")
        elif facts["typed_value"] is not None and type(facts["typed_value"]) is not bool:
            integer(facts["typed_value"], -(2**31), 2**31)
        enum(
            facts["semantic"],
            {"unread", "read-failed", "check-failed", "typed", "unsupported", "wrong-type"},
        )
    exact(value["properties"], passive.PROPERTIES)
    for key, (_, kind) in passive.PROPERTIES.items():
        record = value["properties"][key]
        if isinstance(record, dict) and record.get("state") == "error":
            exact(record, {"state", "anomaly_codes"})
            code_list(record["anomaly_codes"])
        else:
            validate_record(
                record,
                "uia-identity"
                if key in {"pid", "native_hwnd"}
                else "bool"
                if kind is bool
                else "scalar",
            )
    if not isinstance(value["context"], dict) or set(value["context"]) - set(CONTEXT_FIELDS):
        raise ValueError("Exact owned-child context required")
    for field, record in value["context"].items():
        validate_record(
            record,
            "session"
            if field == "session"
            else "bool"
            if field == "active"
            else "passive-context"
            if field == "passive_context"
            else "context-name",
        )
    if not isinstance(value["identity"], dict) or set(value["identity"]) - {
        "alive",
        "thread_process",
    }:
        raise ValueError("Exact owned-child identity required")
    for field, record in value["identity"].items():
        validate_record(record, "bool" if field == "alive" else "owner")
    boolean(value["backend_closed"])
    code_list(value["anomaly_codes"])
    validate_lifecycle(value["lifecycle"])


def validate_private_processes(rows, reconciliation):
    def status(value):
        exact(value, {"success", "win_error", "error_kind"})
        boolean(value["success"], nullable=True)
        integer(value["win_error"], -(2**31), 2**32, nullable=True)
        if value["error_kind"] is not None:
            enum(value["error_kind"], ERROR_KINDS)

    def basename(value):
        if value is not None and executable_basename(value) != value:
            raise ValueError("Bounded executable basename required")

    if not isinstance(rows, list) or len(rows) > IDENTITY_LIMIT:
        raise ValueError("Bounded private process identities required")
    for row in rows:
        exact(row, {"reason", "attempt", "first", "readback", "creation_matches"})
        boolean(row["creation_matches"], nullable=True)
        enum(row["reason"], {"empty-name", "added", "removed"})
        integer(row["attempt"], high=RECONCILE_RETRIES + 2)
        for phase in ("first", "readback"):
            item = row[phase]
            exact(
                item,
                {
                    "pid",
                    "ppid",
                    "basename",
                    "snapshot",
                    "snapshot_close",
                    "open",
                    "close",
                    "creation_before",
                    "creation_after",
                    "times_before",
                    "times_after",
                    "queries",
                    "snapshot_handle_bound",
                    "identity_error",
                },
            )
            integer(item["pid"], high=2**32)
            integer(item["ppid"], high=2**32, nullable=True)
            basename(item["basename"])
            if item["snapshot_handle_bound"] is not False:
                raise ValueError("Toolhelp labels remain unbound to later process handle")
            if item["identity_error"] is not None:
                validate_error(item["identity_error"])
            for field in (
                "snapshot",
                "snapshot_close",
                "open",
                "close",
                "times_before",
                "times_after",
            ):
                status(item[field])
            for field in ("creation_before", "creation_after"):
                integer(item[field], high=2**64, nullable=True)
            exact(item["queries"], IMAGE_QUERIES)
            for query in item["queries"].values():
                exact(
                    query,
                    {
                        "success",
                        "win_error",
                        "error_kind",
                        "copied_count",
                        "capacity",
                        "path_kind",
                        "basename",
                    },
                )
                status({field: query[field] for field in ("success", "win_error", "error_kind")})
                integer(query["copied_count"], high=2**32, nullable=True)
                if type(query["capacity"]) is not int or query["capacity"] != IMAGE_CAPACITY:
                    raise ValueError("Exact image query cap required")
                enum(
                    query["path_kind"],
                    {
                        "unknown",
                        "empty",
                        "extended",
                        "unc",
                        "nt-device",
                        "drive-absolute",
                        "root-relative",
                        "relative-or-pseudo",
                        "wrong-type",
                    },
                )
                basename(query["basename"])
        if row["first"]["pid"] != row["readback"]["pid"]:
            raise ValueError("Exact target PID association required")
        times = [
            row[phase][field]
            for phase in ("first", "readback")
            for field in ("creation_before", "creation_after")
        ]
        expected_match = len(set(times)) == 1 if all(type(item) is int for item in times) else None
        if row["creation_matches"] is not expected_match:
            raise ValueError("Exact observed creation-time comparison required")
    if not isinstance(reconciliation, list) or len(reconciliation) > RECONCILE_RETRIES + 1:
        raise ValueError("Bounded reconciliation required")
    for attempt, item in enumerate(reconciliation, 1):
        exact(item, {"attempt", "added", "removed", "set_stable"})
        if type(item["attempt"]) is not int or item["attempt"] != attempt:
            raise ValueError("Sequential reconciliation attempts required")
        integer(item["added"])
        integer(item["removed"])
        boolean(item["set_stable"])
        if item["set_stable"] and (item["added"] or item["removed"]):
            raise ValueError("Unchanged reconciliation sets required")


def validate_census(value):
    required = {
        "schema",
        "source",
        "diagnostic_only",
        "strict_acceptance_qualified",
        "release_qualified",
        "product_executed",
        "profile_accessed",
        "trust_store_changed",
        "private_key_used",
        "stage",
        "caps",
        "context",
        "processes",
        "windows",
        "private_processes",
        "reconciliation",
        "anomaly_counts",
        "caps_hit",
        "coverage",
        "source_before",
        "source_after",
    }
    optional = {
        "backend_error",
        "worker_error",
        "lifecycle",
        "backend_closed",
        "controller_context",
        "controller_backend_closed",
        "source_verified_after",
        "collection_complete",
        "snapshot_reads",
    }
    if (
        not isinstance(value, dict)
        or not required <= set(value)
        or set(value) - required - optional
    ):
        raise ValueError("Exact outer census schema required")
    exact(value["source"], {"commit", "tree"})
    for sha in value["source"].values():
        if not isinstance(sha, str) or re.fullmatch(r"[0-9a-f]{40}", sha) is None:
            raise ValueError("Exact source pins required")
    if (
        value["schema"] != SCHEMA
        or value["diagnostic_only"] is not True
        or any(
            value[key] is not False
            for key in (
                "strict_acceptance_qualified",
                "release_qualified",
                "product_executed",
                "profile_accessed",
                "trust_store_changed",
                "private_key_used",
            )
        )
    ):
        raise ValueError("Immutable diagnostic-only boundary required")
    exact(
        value["caps"],
        {
            "processes",
            "windows",
            "bytes",
            "internal_seconds",
            "owned_seconds",
            "uia_seconds",
            "collector_seconds",
        },
    )
    expected = {
        "processes": MAX_PROCESSES,
        "windows": MAX_WINDOWS,
        "bytes": MAX_BYTES,
        "internal_seconds": INTERNAL_SECONDS,
        "owned_seconds": WORKER_SECONDS,
        "uia_seconds": UIA_SECONDS,
        "collector_seconds": COLLECTOR_SECONDS,
    }
    if value["caps"] != expected or any(type(item) is not int for item in value["caps"].values()):
        raise ValueError("Exact resource caps required")
    validate_private_processes(value["private_processes"], value["reconciliation"])
    snapshots = value.get("snapshot_reads", [])
    if not isinstance(snapshots, list) or len(snapshots) > RECONCILE_RETRIES + 2:
        raise ValueError("Bounded snapshot outcomes required")
    for snapshot in snapshots:
        validate_record(snapshot, "construct")
    enum(
        value["stage"],
        {"initial", "processes", "windows", "geometry", "uia", "collected", "finished"},
    )
    for field in ("context", "controller_context"):
        context = value.get(field, {})
        if not isinstance(context, dict) or set(context) - set(CONTEXT_FIELDS):
            raise ValueError("Exact context maps required")
        for key, record in context.items():
            validate_record(
                record,
                "session"
                if key == "session"
                else "bool"
                if key == "active"
                else "passive-context"
                if key == "passive_context"
                else "context-name",
            )
    process_kinds = {
        "construct": "construct",
        "name": "text",
        "image": "image",
        "birth": "birth",
        "status": "status",
        "alive": "bool",
    }
    window_kinds = {
        "alive": "bool",
        "visible": "bool",
        "thread_process": "owner",
        "class": "class",
        "owner": "handle",
        "parent": "handle",
        "root_owner": "handle",
    }
    for group, bound, kinds in (
        ("processes", MAX_PROCESSES, process_kinds),
        ("windows", MAX_WINDOWS, window_kinds),
    ):
        if not isinstance(value[group], list) or len(value[group]) > bound:
            raise ValueError("Bounded row maps required")
        slots = set()
        for row in value[group]:
            extra = (
                {"pid_category", "warning_role", "name_matches_image_basename"}
                if group == "processes"
                else {"geometry", "uia"}
            )
            exact(row, {"slot", "first", "readback", "stable"} | extra)
            integer(row["slot"], high=bound)
            if row["slot"] in slots:
                raise ValueError("Unique observed slots required")
            slots.add(row["slot"])
            for phase in ("first", "readback"):
                sample = row[phase]
                if phase == "readback" and group == "windows" and sample == {}:
                    continue  # A checkpoint before this phase is explicitly partial.
                exact(sample, kinds)
                for key, record in sample.items():
                    validate_record(record, kinds[key])
            stable_fields = set(PROCESS_FIELDS if group == "processes" else WINDOW_FIELDS)
            if row["stable"] != {}:
                exact(row["stable"], stable_fields)
                for stable in row["stable"].values():
                    boolean(stable, nullable=True)
            if group == "processes":
                enum(row["pid_category"], strict.NAME_SCAN_CATEGORIES - {"enumeration"})
                enum(row["warning_role"], strict.SECURITY_PROCESSES | {"none"})
                boolean(row["name_matches_image_basename"], nullable=True)
            else:
                validate_record(row["geometry"], "geometry")
                validate_record(row["uia"], "uia")
    if not isinstance(value["anomaly_counts"], dict) or len(value["anomaly_counts"]) > len(CODES):
        raise ValueError("Bounded aggregate anomalies required")
    for code, count in value["anomaly_counts"].items():
        enum(code, CODES)
        integer(count, 1)
    code_list(value["caps_hit"])
    coverage = value["coverage"]
    if not isinstance(coverage, dict):
        raise ValueError("Typed coverage map required")
    bool_keys = {
        "process_enumeration_complete",
        "window_enumeration_complete",
        "all_rows_attempted",
        "all_requested_fields_measured",
        "readbacks_stable",
        "anomalies_present",
        "process_set_stable",
        "window_set_stable",
    }
    int_keys = {
        "process_rows_attempted",
        "window_rows_attempted",
        "processes_details_unretained",
        "windows_details_unretained",
        "process_added",
        "process_removed",
        "window_added",
        "window_removed",
    }
    enum_keys = {"process_before", "process_after", "window_before", "window_after"}
    if set(coverage) - bool_keys - int_keys - enum_keys:
        raise ValueError("Fixed coverage fields required")
    for key, item in coverage.items():
        if key in bool_keys:
            boolean(item)
        elif key in int_keys:
            integer(item)
        else:
            extra = {"valid_count", "invalid_count", "duplicate_count", "native_complete"}
            if not isinstance(item, dict) or not extra <= set(item):
                raise ValueError("Exact enumeration counters required")
            validate_record({k: v for k, v in item.items() if k not in extra}, "enumeration")
            for counter in extra - {"native_complete"}:
                integer(item[counter])
            boolean(item["native_complete"])
    for key in (
        "source_before",
        "source_after",
        "backend_closed",
        "controller_backend_closed",
        "source_verified_after",
        "collection_complete",
    ):
        if key in value:
            boolean(value[key])
    for key in ("backend_error", "worker_error"):
        if key in value:
            validate_error(value[key])
    if "lifecycle" in value:
        validate_lifecycle(value["lifecycle"])


def write_checkpoint(path, value):
    validate_safe(value)
    validate_census(value)
    raw = (json.dumps(value, ensure_ascii=True, separators=(",", ":")) + "\n").encode()
    if len(raw) > MAX_BYTES:
        raise ValueError("Bounded census checkpoint required")
    temporary = path.with_suffix(".writing")
    with temporary.open("xb") as stream:
        stream.write(raw)
    os.replace(temporary, path)


def read_checkpoint(path, source):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_BYTES:
        raise ValueError("Bounded regular census checkpoint required")
    with path.open("rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Regular checkpoint required")
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Bounded checkpoint required")
    value = json.loads(raw)
    validate_safe(value)
    validate_census(value)
    if (
        value.get("schema") != SCHEMA
        or value.get("source") != source
        or value.get("diagnostic_only") is not True
        or any(
            value.get(key) is not False
            for key in (
                "strict_acceptance_qualified",
                "release_qualified",
                "product_executed",
                "profile_accessed",
                "trust_store_changed",
                "private_key_used",
            )
        )
    ):
        raise ValueError("Exact diagnostic-only checkpoint required")
    return value


def make_plan(census, source, nonce):
    windows = []
    for row in census.report["windows"]:
        hwnd = next((h for h, slot in census.hwnd_slots.items() if slot == row["slot"]), None)
        raw = census.raw_windows.get(hwnd, {})
        owner = raw.get("thread_process")
        if (
            hwnd is not None
            and isinstance(owner, tuple)
            and len(owner) == 2
            and all(type(value) is int and 0 < value < 2**32 for value in owner)
            and raw.get("alive") is True
            and row["stable"].get("thread_process") is True
            and row["stable"].get("alive") is True
        ):
            windows.append({"slot": row["slot"], "hwnd": hwnd, "pid": owner[0], "tid": owner[1]})
    session = census.raw_context.get("session")
    return {
        "schema": "costflow.census_uia_plan.v1",
        "source": source,
        "nonce": nonce,
        "session": session if type(session) is int and 0 < session < 2**32 else None,
        "windows": windows,
    }


def write_plan(path, value):
    # Internal numeric association only; not part of the uploaded evidence.
    raw = json.dumps(value, separators=(",", ":")).encode()
    if len(raw) > 32768:
        raise ValueError("Bounded private target plan required")
    temporary = path.with_suffix(".writing")
    with temporary.open("xb") as stream:
        stream.write(raw)
    os.replace(temporary, path)


def read_plan(path, source, nonce, report):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 32768:
        raise ValueError("Regular private plan required")
    with path.open("rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Regular private plan handle required")
        raw = stream.read(32769)
    if len(raw) > 32768:
        raise ValueError("Bounded private plan required")
    value = json.loads(raw)
    if (
        not isinstance(value, dict)
        or set(value) != {"schema", "source", "nonce", "session", "windows"}
        or value["schema"] != "costflow.census_uia_plan.v1"
        or value["source"] != source
        or value["nonce"] != nonce
        or not isinstance(nonce, str)
        or re.fullmatch(r"[0-9a-f]{32}", nonce) is None
        or value["session"] is not None
        and (type(value["session"]) is not int or not 0 < value["session"] < 2**32)
        or not isinstance(value["windows"], list)
        or len(value["windows"]) > MAX_WINDOWS
    ):
        raise ValueError("Exact private target plan required")
    slots, handles = set(), set()
    retained = {row["slot"] for row in report["windows"]}
    associations = {row["slot"]: row for row in report["windows"]}
    for row in value["windows"]:
        if (
            not isinstance(row, dict)
            or set(row) != {"slot", "hwnd", "pid", "tid"}
            or any(type(row[key]) is not int or not 0 < row[key] < 2**32 for key in ("pid", "tid"))
            or type(row["hwnd"]) is not int
            or not 0 < row["hwnd"] < 2**64
            or type(row["slot"]) is not int
            or row["slot"] not in retained
            or row["slot"] in slots
            or row["hwnd"] in handles
        ):
            raise ValueError("Unique exact observed target slots required")
        observed = associations[row["slot"]]
        if (
            observed["stable"].get("alive") is not True
            or observed["stable"].get("thread_process") is not True
        ):
            raise ValueError("Stable collected association required")
        slots.add(row["slot"])
        handles.add(row["hwnd"])
    return value


def enrich_uia(
    report,
    plan,
    source,
    deadline,
    *,
    checkpoint=None,
    reader=None,
    now=time.monotonic,
):
    engine = Census(None, None, source, now=now)
    engine.report, engine.deadline = report, deadline
    engine.checkpoint = (
        checkpoint
        if callable(checkpoint)
        else (lambda value: write_checkpoint(checkpoint, value))
        if checkpoint is not None
        else lambda value: None
    )
    targets = {row["slot"]: row for row in plan["windows"]}
    for row in list(report["windows"]):
        target = targets.get(row["slot"])
        reason = (
            "uia.plan.missing"
            if target is None
            else "uia.context"
            if plan["session"] is None
            else None
        )
        if not engine.budget():
            reason = "output.bytes" if "output.bytes" in report["caps_hit"] else "budget.deadline"
        if reason is not None:
            engine.note(reason)
            facts = project_uia({}, 0)
            facts["properties"] = {key: missing(reason) for key in passive.PROPERTIES}
            facts["anomaly_codes"] = [reason]
            row["uia"] = {"state": "measured", "facts": facts}
        else:

            def action(target=target):
                return (
                    reader(target["hwnd"], (target["pid"], target["tid"]), deadline)
                    if reader
                    else run_uia(
                        source,
                        target["hwnd"],
                        deadline,
                        (target["pid"], target["tid"]),
                        plan["session"],
                    )
                )

            _, row["uia"] = engine.read("uia.unavailable", action, uia_shape)
            if row["uia"]["state"] == "measured":
                for code in row["uia"]["facts"]["anomaly_codes"]:
                    engine.note(code)
        engine.save("uia")
    rows = [*report["processes"], *report["windows"]]
    report["coverage"]["all_requested_fields_measured"] = (
        not report["caps_hit"]
        and private_fields_measured(report)
        and report["coverage"].get("all_rows_attempted") is True
        and all(
            report["coverage"].get(k) is True
            for k in ("process_enumeration_complete", "window_enumeration_complete")
        )
        and set(report["context"]) == set(CONTEXT_FIELDS)
        and all(record["state"] == "measured" for record in report["context"].values())
        and all(
            all(field["state"] == "measured" for field in row[phase].values())
            for row in rows
            for phase in ("first", "readback")
        )
        and all(
            row["geometry"]["state"] == row["uia"]["state"] == "measured"
            and not row["geometry"]["facts"]["anomaly_codes"]
            and all(p["state"] == "measured" for p in row["uia"]["facts"]["properties"].values())
            and set(row["uia"]["facts"]["context"]) == set(CONTEXT_FIELDS)
            and all(
                record["state"] == "measured" for record in row["uia"]["facts"]["context"].values()
            )
            and set(row["uia"]["facts"]["identity"]) == {"alive", "thread_process"}
            and all(
                record["state"] == "measured" for record in row["uia"]["facts"]["identity"].values()
            )
            and row["uia"]["facts"]["backend_closed"] is True
            for row in report["windows"]
        )
    )
    report["coverage"]["anomalies_present"] = bool(report["anomaly_counts"])
    engine.save("finished")


def uia_probe(
    source,
    hwnd,
    expected_owner,
    expected_session,
    *,
    backend=None,
    root_reader=None,
    now=time.monotonic,
):
    engine = Census(None, None, source, now=now)
    engine.deadline = now() + UIA_SECONDS
    native, value = backend, project_uia({}, hwnd, expected_owner[0])
    raw_context, context, identity = {}, {}, {}
    reason = None
    try:
        if native is None:
            native = NativeBackend(source)
        for field in CONTEXT_FIELDS:
            raw_context[field], context[field] = engine.read(
                f"context.{field}",
                lambda field=field: native.context(field),
                session_shape
                if field == "session"
                else boolean_shape
                if field == "active"
                else lambda v, field=field: context_shape(
                    v, passive_context=field == "passive_context"
                ),
            )
        supported = (
            type(raw_context.get("session")) is int
            and raw_context["session"] == expected_session
            and expected_session > 0
            and raw_context.get("active") is True
            and raw_context.get("station") == "WinSta0"
            and raw_context.get("thread_desktop") == "Default"
            and raw_context.get("input_desktop") == "Default"
        )
        alive, identity["alive"] = engine.read(
            "uia.identity", lambda: native.window(hwnd, "alive"), boolean_shape
        )
        owner, identity["thread_process"] = engine.read(
            "uia.identity", lambda: native.window(hwnd, "thread_process"), engine.owner_shape
        )
        if not supported:
            reason = "uia.context"
        if alive is not True or owner != expected_owner:
            engine.note("uia.identity.changed")
            reason = reason or "uia.identity.changed"
        if reason is None and engine.budget():
            value = project_uia(
                (
                    root_reader(hwnd)
                    if root_reader
                    else passive.root_uia(hwnd, diagnostic_details=True)
                ),
                hwnd,
                expected_owner[0],
            )
        else:
            reason = reason or "budget.deadline"
    except Exception as exc:
        reason = reason or "uia.unavailable"
        shape = error_shape(exc)
        engine.note(shape.get("predicate", reason))
        for code in shape["cleanup"]:
            engine.note(code)
    finally:
        if native is not None:
            try:
                native.close()
                value["backend_closed"] = True
            except Exception:
                engine.note("window.close")
    if reason:
        engine.note(reason)
        value["properties"] = {key: missing(reason) for key in passive.PROPERTIES}
    value["context"], value["identity"] = context, identity
    value["anomaly_codes"] = sorted(
        set(value["anomaly_codes"]) | set(engine.report["anomaly_counts"])
    )
    return value


def worker(source, checkpoint, plan_path, nonce):
    census = Census(
        None,
        None,
        source,
        checkpoint=lambda value: (
            write_checkpoint(checkpoint, value),
            write_plan(plan_path, make_plan(census, source, nonce)),
        ),
    )
    census.save("initial")
    try:
        import psutil

        strict.cloud_dev.check_python()
        strict.cloud_dev.check_locks()
        strict.selfcheck_source(source)
    except Exception as exc:
        census.report["worker_error"] = error_shape(exc)
        census.note("source.before")
        census.save("initial")
        return False
    backend, backend_error = None, None
    try:
        backend = NativeBackend(source)
    except Exception as exc:
        backend_error = error_shape(exc)
    census.psutil, census.backend = psutil, backend
    census.report["source_before"] = True
    if backend_error is not None:
        census.report["backend_error"] = backend_error
    census.save("initial")
    try:
        census.run()
    except Exception as exc:
        census.report["worker_error"] = error_shape(exc)
        census.note("worker.unavailable")
    finally:
        if backend is not None:
            try:
                backend.close()
                census.report["backend_closed"] = True
            except Exception as exc:
                census.note("window.close")
                census.report["backend_closed"] = False
                for code in error_shape(exc).get("cleanup", []):
                    census.note(code)
        else:
            census.report["backend_closed"] = False
        try:
            strict.selfcheck_source(source)
            census.report["source_after"] = True
        except Exception:
            census.note("source.after")
        census.save(census.report["stage"])
    return "worker_error" not in census.report


def capture(source, output):
    deadline = time.monotonic() + WORKER_SECONDS
    strict.cloud_dev.check_python()
    strict.cloud_dev.check_locks()
    strict.selfcheck_source(source)
    destination = strict.cloud_dev.fresh_output(output)
    checkpoint = destination / "worker.json"
    plan_path, nonce = destination / "uia-plan.json", uuid.uuid4().hex
    initial = Census(None, None, source).report
    write_checkpoint(checkpoint, initial)
    lifecycle, problem, report = {}, None, initial
    try:
        write_plan(
            plan_path,
            {
                "schema": "costflow.census_uia_plan.v1",
                "source": source,
                "nonce": nonce,
                "session": None,
                "windows": [],
            },
        )
        _, lifecycle, problem = owned(
            census_command(
                source,
                "--worker",
                "--checkpoint",
                str(checkpoint),
                "--plan",
                str(plan_path),
                "--plan-nonce",
                nonce,
            ),
            COLLECTOR_SECONDS,
        )
        try:
            report = read_checkpoint(checkpoint, source)
        except (OSError, ValueError, TypeError):
            report = initial
            report["anomaly_counts"]["worker.output"] = 1
        report["lifecycle"] = lifecycle
        if problem:
            report["worker_error"] = problem
        if problem or not qualified_lifecycle(lifecycle):
            report["anomaly_counts"]["worker.lifecycle"] = 1
        try:
            if not (
                qualified_lifecycle(lifecycle)
                and report["source_before"] is True
                and report["source_after"] is True
                and report.get("backend_closed") is True
            ):
                report["anomaly_counts"]["uia.lifecycle"] = 1
            else:
                plan = read_plan(plan_path, source, nonce, report)
                enrich_uia(
                    report, plan, source, deadline - 10, checkpoint=destination / "receipt.json"
                )
        except (OSError, ValueError, TypeError):
            report["anomaly_counts"]["uia.plan"] = 1
    except Exception as exc:
        report["worker_error"] = error_shape(exc)
        report["anomaly_counts"]["worker.unavailable"] = 1
    finally:
        for private_path in (plan_path, plan_path.with_suffix(".writing")):
            try:
                private_path.unlink(missing_ok=True)
            except Exception:
                report["anomaly_counts"]["uia.plan.cleanup"] = (
                    report["anomaly_counts"].get("uia.plan.cleanup", 0) + 1
                )
    try:
        strict.selfcheck_source(source)
        report["source_verified_after"] = True
    except Exception:
        report["source_verified_after"] = False
        report["anomaly_counts"]["source.after"] = 1
    coverage = report["coverage"]
    report["collection_complete"] = (
        report["stage"] == "finished"
        and not report["caps_hit"]
        and all(
            coverage.get(key) is True
            for key in (
                "process_enumeration_complete",
                "window_enumeration_complete",
                "all_rows_attempted",
            )
        )
        and report["source_before"]
        and report["source_after"]
        and report["source_verified_after"]
        and report.get("backend_closed") is True
        and "uia.plan.cleanup" not in report["anomaly_counts"]
        and not problem
        and qualified_lifecycle(lifecycle)
    )
    coverage["anomalies_present"] = bool(report["anomaly_counts"])
    write_checkpoint(destination / "receipt.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--capture", action="store_true")
    modes.add_argument("--worker", action="store_true")
    modes.add_argument("--uia-worker", action="store_true")
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--source-tree", required=True)
    parser.add_argument("--output")
    parser.add_argument("--checkpoint", type=Path)
    parser.add_argument("--hwnd", type=int)
    parser.add_argument("--pid", type=int)
    parser.add_argument("--tid", type=int)
    parser.add_argument("--session", type=int)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--plan-nonce")
    args = parser.parse_args()
    if (
        os.name != "nt"
        or os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_OS") != "Windows"
        or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"
    ):
        parser.error("One read-only hosted Windows diagnostic boundary required")
    source = {"commit": args.source_commit, "tree": args.source_tree}
    if args.capture:
        if not args.output or any(
            value is not None
            for value in (
                args.checkpoint,
                args.hwnd,
                args.pid,
                args.tid,
                args.session,
                args.plan,
                args.plan_nonce,
            )
        ):
            parser.error("Capture accepts only a fresh output and exact source")
        value = capture(source, args.output)
        print(
            json.dumps(
                {
                    "collection_complete": value["collection_complete"],
                    "anomaly_count": sum(value["anomaly_counts"].values()),
                    "diagnostic_only": True,
                    "strict_acceptance_qualified": False,
                    "release_qualified": False,
                }
            )
        )
        return 0 if value["collection_complete"] else 1
    if (
        args.output
        or args.worker
        and (
            args.checkpoint is None
            or args.plan is None
            or not isinstance(args.plan_nonce, str)
            or re.fullmatch(r"[0-9a-f]{32}", args.plan_nonce) is None
            or any(value is not None for value in (args.hwnd, args.pid, args.tid, args.session))
        )
        or args.uia_worker
        and (
            args.checkpoint is not None
            or args.plan is not None
            or args.plan_nonce is not None
            or args.hwnd is None
            or not 0 < args.hwnd < 2**64
            or type(args.pid) is not int
            or not 0 < args.pid < 2**32
            or type(args.tid) is not int
            or not 0 < args.tid < 2**32
            or type(args.session) is not int
            or not 0 < args.session < 2**32
        )
    ):
        parser.error("Fixed census worker arguments required")
    if args.worker:
        return 0 if worker(source, args.checkpoint, args.plan, args.plan_nonce) else 1
    else:
        strict.cloud_dev.check_python()
        strict.cloud_dev.check_locks()
        strict.selfcheck_source(source)
        value = uia_probe(source, args.hwnd, (args.pid, args.tid), args.session)
        validate_safe(value)
        validate_uia(value)
        print(json.dumps(value, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit("Read-only diagnostic census failed; no acceptance qualified") from None
