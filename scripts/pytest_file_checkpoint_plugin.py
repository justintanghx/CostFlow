from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CHECKPOINT_LOG_ENV = "COSTFLOW_PYTEST_CHECKPOINT_LOG"
MANIFEST_ENV = "COSTFLOW_PYTEST_MANIFEST"
RUN_LABEL_ENV = "COSTFLOW_PYTEST_RUN_LABEL"
PROGRESS_ENV = "COSTFLOW_PYTEST_PROGRESS_DIR"
PROGRESS_LIMIT = 32768
RECENT_EVENTS = 64


def write_progress(path: Path, payload: dict[str, Any]) -> None:
    """Atomically publish a bounded snapshot; a hard stop keeps the last full one."""
    raw = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
    if len(raw) > PROGRESS_LIMIT:
        raise ValueError("Progress snapshot exceeds cap")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".pending")
    for candidate in (path, temporary, *path.parents):
        if candidate.is_symlink() or candidate.is_junction():
            raise ValueError("Aliased progress path")
    with temporary.open("wb") as stream:
        stream.write(raw)
        stream.flush()
    # Windows can briefly deny replacement while a live reader holds the file.
    # Retry only this operation within 20ms; persistent refusal remains a failure.
    for attempt in range(3):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            if attempt == 2:
                raise ValueError("Progress snapshot replacement failed") from None
            time.sleep(0.01)


def read_progress(directory: Path) -> dict[str, Any]:
    """Merge only fixed fields from up to eight workers, without trusting file text."""
    result: dict[str, Any] = {"workers": [], "completed": 0, "started": 0,
                              "recent": [], "read_errors": 0}
    if not directory.exists():
        return result
    if any(p.is_symlink() or p.is_junction() for p in (directory, *directory.parents)):
        result["read_errors"] = 1
        return result
    for worker in ("master", *(f"gw{i}" for i in range(8))):
        path = directory / f"progress-{worker}.json"
        if not path.exists() and not path.is_symlink():
            continue
        try:
            if path.is_symlink() or path.is_junction() or not path.is_file():
                raise ValueError
            with path.open("rb") as stream:
                raw = stream.read(PROGRESS_LIMIT + 1)
            if len(raw) > PROGRESS_LIMIT:
                raise ValueError
            row = json.loads(raw)
            if row["schema"] != "costflow.pytest_progress.v1" or row["worker"] != worker:
                raise ValueError
            counters = {key: row[key] for key in ("started", "completed", "dropped_events")}
            if any(type(value) is not int or value < 0 for value in counters.values()):
                raise ValueError
            if counters["completed"] > counters["started"]:
                raise ValueError
            active = row["active"]
            events = row["recent"]
            if not isinstance(events, list) or len(events) > RECENT_EVENTS:
                raise ValueError

            def event(value):
                if (not isinstance(value, dict)
                        or value["event"] not in {"start", "end"}
                        or not re.fullmatch(r"[0-9a-f]{64}", value["node_sha256"])
                        or type(value["monotonic"]) not in (float, int)
                        or not math.isfinite(value["monotonic"]) or value["monotonic"] < 0):
                    raise ValueError
                return {key: value[key] for key in ("event", "node_sha256", "monotonic")}

            recent = [event(value) for value in events]
            active = event(active) if active is not None else None
            if active is not None and active["event"] != "start":
                raise ValueError
            result["workers"].append({"worker": worker, **counters, "active": active})
            result["completed"] += counters["completed"]
            result["started"] += counters["started"]
            result["recent"].extend({**value, "worker": worker} for value in recent)
        except (OSError, ValueError, KeyError, TypeError):
            result["read_errors"] += 1
    result["recent"] = sorted(result["recent"], key=lambda event: event["monotonic"])[-RECENT_EVENTS:]
    return result


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json_line(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=True) + "\n")


class FileCheckpointPlugin:
    def __init__(self, config=None) -> None:
        checkpoint_log = os.environ.get(CHECKPOINT_LOG_ENV, "").strip()
        manifest_path = os.environ.get(MANIFEST_ENV, "").strip()
        self._checkpoint_log = Path(checkpoint_log) if checkpoint_log else None
        self._manifest_path = Path(manifest_path) if manifest_path else None
        self._run_label = os.environ.get(RUN_LABEL_ENV, "").strip()
        self._started_files: set[str] = set()
        self._completed_files: set[str] = set()
        self._last_nodeid_by_file: dict[str, str] = {}
        progress = os.environ.get(PROGRESS_ENV, "").strip()
        worker = getattr(config, "workerinput", {}).get("workerid", "master")
        if worker not in {"master", *(f"gw{i}" for i in range(8))}:
            raise ValueError("Unknown progress worker")
        # The xdist controller forwards worker reports; do not count them twice.
        controller = worker == "master" and bool(getattr(getattr(config, "option", None), "numprocesses", 0))
        self._progress = Path(progress) / f"progress-{worker}.json" if progress and not controller else None
        self._bounded = bool(progress)
        self._worker = worker
        self._recent: deque = deque(maxlen=RECENT_EVENTS)
        self._active = None
        self._started = self._completed = self._events = 0

    def _publish_progress(self) -> None:
        if self._progress is not None:
            write_progress(self._progress, {
                "schema": "costflow.pytest_progress.v1", "worker": self._worker,
                "started": self._started, "completed": self._completed,
                "active": self._active, "recent": list(self._recent),
                "dropped_events": max(0, self._events - RECENT_EVENTS),
            })

    def _log(self, event: str, **extra: Any) -> None:
        if self._checkpoint_log is None:
            return
        payload = {
            "event": event,
            "timestamp_utc": _utc_now(),
            "pid": os.getpid(),
            "run_label": self._run_label,
        }
        payload.update(extra)
        _write_json_line(self._checkpoint_log, payload)

    @staticmethod
    def _file_for_nodeid(nodeid: str) -> str:
        return nodeid.split("::", 1)[0].replace("\\", "/")

    def pytest_sessionstart(self, session) -> None:
        if self._bounded:
            self._publish_progress()
            return
        self._log("SESSION_START", cwd=str(Path.cwd()))

    def pytest_collection_modifyitems(self, session, config, items) -> None:
        if self._bounded:
            return
        file_rows: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
        for item in items:
            file_path = self._file_for_nodeid(item.nodeid)
            row = file_rows.setdefault(
                file_path,
                {
                    "file": file_path,
                    "item_count": 0,
                    "first_nodeid": item.nodeid,
                    "last_nodeid": item.nodeid,
                },
            )
            row["item_count"] += 1
            row["last_nodeid"] = item.nodeid
            self._last_nodeid_by_file[file_path] = item.nodeid

        if self._manifest_path is not None:
            self._manifest_path.parent.mkdir(parents=True, exist_ok=True)
            manifest = {
                "run_label": self._run_label,
                "generated_at_utc": _utc_now(),
                "files": list(file_rows.values()),
            }
            self._manifest_path.write_text(
                json.dumps(manifest, indent=2, ensure_ascii=True) + "\n",
                encoding="utf-8",
            )

        self._log(
            "COLLECTION_READY",
            file_count=len(file_rows),
            item_count=len(items),
        )

    def pytest_runtest_logstart(self, nodeid, location) -> None:
        if self._bounded:
            self._active = {"event": "start", "node_sha256": hashlib.sha256(nodeid.encode("utf-8")).hexdigest(),
                            "monotonic": time.monotonic()}
            self._started += 1
            self._events += 1
            self._recent.append(self._active)
            self._publish_progress()
            return
        file_path = self._file_for_nodeid(nodeid)
        if file_path in self._started_files:
            return
        self._started_files.add(file_path)
        self._log("FILE_START", file=file_path, nodeid=nodeid)

    def pytest_runtest_logreport(self, report) -> None:
        if self._bounded:
            return
        if report.when != "teardown":
            return
        file_path = self._file_for_nodeid(report.nodeid)
        if file_path in self._completed_files:
            return
        if self._last_nodeid_by_file.get(file_path) != report.nodeid:
            return
        self._completed_files.add(file_path)
        self._log("FILE_DONE", file=file_path, nodeid=report.nodeid)

    def pytest_runtest_logfinish(self, nodeid, location) -> None:
        if self._bounded:
            self._recent.append({"event": "end", "node_sha256": hashlib.sha256(nodeid.encode("utf-8")).hexdigest(),
                                 "monotonic": time.monotonic()})
            self._completed += 1
            self._events += 1
            self._active = None
            self._publish_progress()

    def pytest_internalerror(self, excrepr, excinfo) -> None:
        if self._bounded:
            self._publish_progress()
            return
        self._log("PYTEST_INTERNALERROR", details=str(excrepr))

    def pytest_sessionfinish(self, session, exitstatus) -> None:
        if self._bounded:
            self._publish_progress()
            return
        self._log("SESSION_FINISH", exitstatus=exitstatus)


def pytest_configure(config) -> None:
    config.pluginmanager.register(FileCheckpointPlugin(config), "costflow-file-checkpoint")
