from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = REPO_ROOT / "tests"


@dataclass(frozen=True)
class FileRow:
    file: str
    start_item_index: int
    end_item_index: int
    item_count: int


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def decode_output(data: bytes) -> str:
    for encoding in ("utf-8", "utf-16", "utf-16-le", sys.getdefaultencoding()):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def run_command(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        command,
        cwd=cwd,
        env=env,
        capture_output=True,
        check=False,
    )


def version_key(path: Path) -> tuple[int, ...]:
    name = path.parent.name
    try:
        version_text = name.split("pythoncore-", 1)[1].rsplit("-", 1)[0]
    except IndexError:
        return (0,)
    return tuple(int(part) for part in version_text.split(".") if part.isdigit())


def resolve_real_python() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe" and "windowsapps" not in str(exe).lower():
        return str(exe)

    local_python_root = Path(os.environ["LOCALAPPDATA"]) / "Python"
    candidates = sorted(
        local_python_root.glob("pythoncore-*/python.exe"),
        key=version_key,
        reverse=True,
    )
    if candidates:
        return str(candidates[0])

    py_result = run_command(
        ["py", "-3", "-c", "import sys; print(sys.executable)"],
        cwd=REPO_ROOT,
    )
    if py_result.returncode == 0:
        resolved = decode_output(py_result.stdout).strip()
        if resolved:
            return resolved

    raise RuntimeError("Unable to resolve a non-WindowsApps Python interpreter.")


def resolve_runner(args: argparse.Namespace, real_python: str) -> str:
    if args.runner == "real":
        return real_python
    return "python"


def collect_nodeids(python_exe: str) -> tuple[list[str], dict[str, Any]]:
    command = [python_exe, "-m", "pytest", "--collect-only", "-q"]
    result = run_command(command, cwd=REPO_ROOT)
    stdout_text = decode_output(result.stdout)
    stderr_text = decode_output(result.stderr)

    nodeids: list[str] = []
    for raw_line in stdout_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        normalized = line.replace("\\", "/")
        if normalized.startswith("tests/") and ".py" in normalized:
            nodeids.append(normalized)

    if result.returncode != 0:
        raise RuntimeError(
            "pytest collect failed with exit code {code}\nSTDOUT:\n{stdout}\nSTDERR:\n{stderr}".format(
                code=result.returncode,
                stdout=stdout_text,
                stderr=stderr_text,
            )
        )

    if not nodeids:
        raise RuntimeError("pytest collect returned no nodeids to analyze.")

    return nodeids, {
        "command": command,
        "returncode": result.returncode,
        "stdout": stdout_text,
        "stderr": stderr_text,
    }


def build_file_rows(nodeids: list[str]) -> list[FileRow]:
    grouped: "OrderedDict[str, list[str]]" = OrderedDict()
    for index, nodeid in enumerate(nodeids):
        file_path = nodeid.split("::", 1)[0].replace("\\", "/")
        grouped.setdefault(file_path, []).append(nodeid)

    rows: list[FileRow] = []
    item_offset = 0
    for file_path, file_nodeids in grouped.items():
        item_count = len(file_nodeids)
        rows.append(
            FileRow(
                file=file_path,
                start_item_index=item_offset,
                end_item_index=item_offset + item_count - 1,
                item_count=item_count,
            )
        )
        item_offset += item_count
    return rows


def clamp_percent(percent: float) -> float:
    return max(0.0, min(100.0, percent))


def item_index_from_percent(percent: float, total_items: int, *, is_end: bool) -> int:
    bounded = clamp_percent(percent)
    if is_end:
        if bounded <= 0.0:
            return 0
        return max(0, min(total_items - 1, math.floor(total_items * bounded / 100.0) - 1))
    return max(0, min(total_items - 1, math.floor(total_items * bounded / 100.0)))


def resolve_slice(
    args: argparse.Namespace,
    file_rows: list[FileRow],
    total_items: int,
) -> tuple[list[FileRow], dict[str, Any]]:
    if args.start_file_index is not None or args.end_file_index is not None:
        if args.mode == "prefix":
            start_file_index = 0
        else:
            start_file_index = args.start_file_index or 0
        end_file_index = args.end_file_index if args.end_file_index is not None else len(file_rows) - 1
        if start_file_index < 0 or end_file_index < start_file_index or end_file_index >= len(file_rows):
            raise RuntimeError("Requested file index range is out of bounds.")
        selected_rows = file_rows[start_file_index : end_file_index + 1]
        return selected_rows, {
            "selection_kind": "file-index",
            "start_file_index": start_file_index,
            "end_file_index": end_file_index,
        }

    if args.mode == "prefix":
        start_item_index = 0
    else:
        start_item_index = item_index_from_percent(args.start_percent, total_items, is_end=False)
    end_item_index = item_index_from_percent(args.end_percent, total_items, is_end=True)
    if end_item_index < start_item_index:
        raise RuntimeError("Requested item window is empty.")

    selected_rows = [
        row
        for row in file_rows
        if row.end_item_index >= start_item_index and row.start_item_index <= end_item_index
    ]
    if not selected_rows:
        raise RuntimeError("No test files intersect the requested item window.")

    return selected_rows, {
        "selection_kind": "percent-window",
        "start_percent": clamp_percent(args.start_percent if args.mode == "slice" else 0.0),
        "end_percent": clamp_percent(args.end_percent),
        "start_item_index_zero_based": start_item_index,
        "end_item_index_zero_based": end_item_index,
        "start_item_index_one_based": start_item_index + 1,
        "end_item_index_one_based": end_item_index + 1,
    }


def parse_checkpoint_log(path: Path) -> dict[str, Any]:
    last_started_file = None
    last_completed_file = None
    events: list[dict[str, Any]] = []
    if path.exists():
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            payload = json.loads(line)
            events.append(payload)
            if payload.get("event") == "FILE_START":
                last_started_file = payload.get("file")
            elif payload.get("event") == "FILE_DONE":
                last_completed_file = payload.get("file")
    return {
        "last_started_file": last_started_file,
        "last_completed_file": last_completed_file,
        "event_count": len(events),
    }


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Diagnose pytest early exits with per-file checkpoints.")
    parser.add_argument("--mode", choices=("prefix", "slice"), required=True)
    parser.add_argument("--runner", choices=("real", "launcher"), default="real")
    parser.add_argument("--start-percent", type=float, default=0.0)
    parser.add_argument("--end-percent", type=float, required=True)
    parser.add_argument("--start-file-index", type=int)
    parser.add_argument("--end-file-index", type=int)
    parser.add_argument("--out-dir", default="")
    args = parser.parse_args()

    real_python = resolve_real_python()
    collect_python = real_python
    runner_python = resolve_runner(args, real_python)

    nodeids, collect_meta = collect_nodeids(collect_python)
    file_rows = build_file_rows(nodeids)
    selected_rows, selection_meta = resolve_slice(args, file_rows, len(nodeids))

    stamp = utc_now()
    if args.out_dir:
        out_dir = Path(args.out_dir).expanduser().resolve()
    else:
        out_dir = Path(tempfile.gettempdir()) / "costflow-pytest-exit" / f"{stamp}_{args.mode}_{args.runner}"
    out_dir.mkdir(parents=True, exist_ok=True)

    collect_path = out_dir / "collect.txt"
    collect_err_path = out_dir / "collect.stderr.txt"
    write_text(collect_path, collect_meta["stdout"])
    write_text(collect_err_path, collect_meta["stderr"])

    selection_manifest = {
        "generated_at_utc": stamp,
        "mode": args.mode,
        "runner": args.runner,
        "real_python": real_python,
        "runner_python": runner_python,
        "selection": selection_meta,
        "total_items": len(nodeids),
        "total_files": len(file_rows),
        "selected_files": [
            {
                "file_index_zero_based": file_rows.index(row),
                "file": row.file,
                "start_item_index_one_based": row.start_item_index + 1,
                "end_item_index_one_based": row.end_item_index + 1,
                "item_count": row.item_count,
            }
            for row in selected_rows
        ],
    }
    write_text(out_dir / "selection.json", json.dumps(selection_manifest, indent=2) + "\n")

    checkpoint_log = out_dir / "checkpoints.jsonl"
    plugin_manifest = out_dir / "plugin-manifest.json"
    junit_xml = out_dir / "junit.xml"
    stdout_log = out_dir / "stdout.log"
    stderr_log = out_dir / "stderr.log"

    env = os.environ.copy()
    env["PYTHONFAULTHANDLER"] = "1"
    env["COSTFLOW_PYTEST_CHECKPOINT_LOG"] = str(checkpoint_log)
    env["COSTFLOW_PYTEST_MANIFEST"] = str(plugin_manifest)
    env["COSTFLOW_PYTEST_RUN_LABEL"] = f"{args.mode}-{args.runner}-{stamp}"

    command = [
        runner_python,
        "-X",
        "faulthandler",
        "-m",
        "pytest",
        "-q",
        f"--junit-xml={junit_xml}",
        "-p",
        "scripts.pytest_file_checkpoint_plugin",
        *[row.file for row in selected_rows],
    ]
    result = run_command(command, cwd=REPO_ROOT, env=env)
    stdout_text = decode_output(result.stdout)
    stderr_text = decode_output(result.stderr)
    write_text(stdout_log, stdout_text)
    write_text(stderr_log, stderr_text)

    checkpoint_meta = parse_checkpoint_log(checkpoint_log)
    xml_exists = junit_xml.exists()
    xml_size = junit_xml.stat().st_size if xml_exists else 0

    summary = {
        "generated_at_utc": stamp,
        "mode": args.mode,
        "runner": args.runner,
        "real_python": real_python,
        "runner_python": runner_python,
        "command": command,
        "returncode": result.returncode,
        "xml_exists": xml_exists,
        "xml_size": xml_size,
        "last_started_file": checkpoint_meta["last_started_file"],
        "last_completed_file": checkpoint_meta["last_completed_file"],
        "checkpoint_event_count": checkpoint_meta["event_count"],
        "out_dir": str(out_dir),
        "stdout_log": str(stdout_log),
        "stderr_log": str(stderr_log),
        "junit_xml": str(junit_xml),
        "checkpoint_log": str(checkpoint_log),
        "selection_json": str(out_dir / "selection.json"),
    }
    write_text(out_dir / "summary.json", json.dumps(summary, indent=2) + "\n")

    print(f"Artifacts: {out_dir}")
    print(f"Runner: {args.runner} -> {runner_python}")
    print(f"Return code: {result.returncode}")
    print(f"XML written: {xml_exists} ({xml_size} bytes)")
    print(f"Last started file: {summary['last_started_file']}")
    print(f"Last completed file: {summary['last_completed_file']}")

    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
