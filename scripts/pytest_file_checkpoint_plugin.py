from __future__ import annotations

import json
import os
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


CHECKPOINT_LOG_ENV = "COSTFLOW_PYTEST_CHECKPOINT_LOG"
MANIFEST_ENV = "COSTFLOW_PYTEST_MANIFEST"
RUN_LABEL_ENV = "COSTFLOW_PYTEST_RUN_LABEL"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json_line(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=True) + "\n")


class FileCheckpointPlugin:
    def __init__(self) -> None:
        checkpoint_log = os.environ.get(CHECKPOINT_LOG_ENV, "").strip()
        manifest_path = os.environ.get(MANIFEST_ENV, "").strip()
        self._checkpoint_log = Path(checkpoint_log) if checkpoint_log else None
        self._manifest_path = Path(manifest_path) if manifest_path else None
        self._run_label = os.environ.get(RUN_LABEL_ENV, "").strip()
        self._started_files: set[str] = set()
        self._completed_files: set[str] = set()
        self._last_nodeid_by_file: dict[str, str] = {}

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
        self._log("SESSION_START", cwd=str(Path.cwd()))

    def pytest_collection_modifyitems(self, session, config, items) -> None:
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
        file_path = self._file_for_nodeid(nodeid)
        if file_path in self._started_files:
            return
        self._started_files.add(file_path)
        self._log("FILE_START", file=file_path, nodeid=nodeid)

    def pytest_runtest_logreport(self, report) -> None:
        if report.when != "teardown":
            return
        file_path = self._file_for_nodeid(report.nodeid)
        if file_path in self._completed_files:
            return
        if self._last_nodeid_by_file.get(file_path) != report.nodeid:
            return
        self._completed_files.add(file_path)
        self._log("FILE_DONE", file=file_path, nodeid=report.nodeid)

    def pytest_internalerror(self, excrepr, excinfo) -> None:
        self._log("PYTEST_INTERNALERROR", details=str(excrepr))

    def pytest_sessionfinish(self, session, exitstatus) -> None:
        self._log("SESSION_FINISH", exitstatus=exitstatus)


def pytest_configure(config) -> None:
    config.pluginmanager.register(FileCheckpointPlugin(), "costflow-file-checkpoint")
