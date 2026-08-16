"""Fail when a candidate introduces Ruff diagnostics in touched Python files.

CostFlow still carries historical lint debt.  Candidate validation therefore
compares Ruff's structured diagnostics for the previous release bytes and the
current candidate using the same current ``pyproject.toml`` configuration.  A
diagnostic that already existed remains debt; any additional diagnostic is a
gating failure, including an F401 exposed by deleting the last use of an old
import on an otherwise unchanged line.
"""

from __future__ import annotations

import argparse
import difflib
import json
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _run(args: list[str], *, text: bool = True) -> subprocess.CompletedProcess[Any]:
    return subprocess.run(
        args,
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=text,
        encoding="utf-8" if text else None,
        errors="replace" if text else None,
    )


def _git_text(*args: str) -> str:
    completed = _run(["git", *args])
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout).strip())
    return completed.stdout.strip()


def _resolve_commit(value: str) -> str:
    commit = _git_text("rev-parse", f"{value}^{{commit}}").lower()
    if len(commit) != 40 or any(char not in "0123456789abcdef" for char in commit):
        raise ValueError(f"invalid Git commit: {value}")
    return commit


def _changed_python_files(base: str, head: str) -> list[str]:
    output = _git_text(
        "diff",
        "--name-only",
        "--diff-filter=ACMR",
        f"{base}...{head}",
        "--",
        "*.py",
    )
    return sorted(
        path.replace("\\", "/")
        for path in output.splitlines()
        if path.strip() and not path.replace("\\", "/").startswith("tests/")
    )


def _ruff(paths: list[Path]) -> list[dict[str, Any]]:
    if not paths:
        return []
    completed = _run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--output-format",
            "json",
            "--config",
            str(ROOT / "pyproject.toml"),
            *map(str, paths),
        ]
    )
    if completed.returncode not in {0, 1}:
        raise RuntimeError((completed.stderr or completed.stdout).strip())
    try:
        payload = json.loads(completed.stdout or "[]")
    except json.JSONDecodeError as exc:
        raise RuntimeError("Ruff did not return valid JSON") from exc
    if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
        raise RuntimeError("Ruff JSON result must be an array of diagnostics")
    return payload


def _relative_path(item: dict[str, Any], *, root: Path) -> str:
    filename = Path(str(item.get("filename") or "")).resolve()
    try:
        return filename.relative_to(root.resolve()).as_posix()
    except ValueError as exc:
        raise RuntimeError(f"Ruff diagnostic escaped its source root: {filename}") from exc


def _diagnostic_span(item: dict[str, Any]) -> tuple[int, int, int, int]:
    location = item.get("location") if isinstance(item.get("location"), dict) else {}
    end_location = (
        item.get("end_location")
        if isinstance(item.get("end_location"), dict)
        else {}
    )
    return (
        int(location.get("row") or 0),
        int(location.get("column") or 0),
        int(end_location.get("row") or location.get("row") or 0),
        int(end_location.get("column") or location.get("column") or 0),
    )


def _unchanged_line_map(current: Path, baseline: Path) -> dict[int, int]:
    """Map current one-based rows to baseline rows only for unchanged lines."""

    if not current.is_file() or not baseline.is_file():
        return {}
    current_lines = current.read_text(encoding="utf-8", errors="replace").splitlines()
    baseline_lines = baseline.read_text(encoding="utf-8", errors="replace").splitlines()
    matcher = difflib.SequenceMatcher(
        None,
        baseline_lines,
        current_lines,
        autojunk=False,
    )
    mapped: dict[int, int] = {}
    for baseline_start, current_start, size in matcher.get_matching_blocks():
        for offset in range(size):
            mapped[current_start + offset + 1] = baseline_start + offset + 1
    return mapped


def _mapped_baseline_span(
    item: dict[str, Any],
    *,
    line_map: dict[int, int],
) -> tuple[int, int, int, int] | None:
    start_row, start_column, end_row, end_column = _diagnostic_span(item)
    if start_row <= 0 or end_row < start_row:
        return None
    mapped_rows = [line_map.get(row) for row in range(start_row, end_row + 1)]
    if any(row is None for row in mapped_rows):
        return None
    baseline_rows = [int(row) for row in mapped_rows if row is not None]
    expected = list(range(baseline_rows[0], baseline_rows[0] + len(baseline_rows)))
    if baseline_rows != expected:
        return None
    return baseline_rows[0], start_column, baseline_rows[-1], end_column


def _baseline_identity(
    item: dict[str, Any],
    *,
    root: Path,
) -> tuple[object, ...]:
    return (
        _relative_path(item, root=root),
        str(item.get("code") or ""),
        str(item.get("message") or ""),
        *_diagnostic_span(item),
    )


def _new_diagnostics(
    current: list[dict[str, Any]],
    baseline: list[dict[str, Any]],
    *,
    current_root: Path,
    baseline_root: Path,
) -> list[dict[str, object]]:
    baseline_counts = Counter(
        _baseline_identity(item, root=baseline_root) for item in baseline
    )
    line_maps: dict[str, dict[int, int]] = {}
    new_items: list[dict[str, object]] = []
    for item in current:
        relative = _relative_path(item, root=current_root)
        line_map = line_maps.setdefault(
            relative,
            _unchanged_line_map(current_root / relative, baseline_root / relative),
        )
        mapped_span = _mapped_baseline_span(item, line_map=line_map)
        identity = (
            relative,
            str(item.get("code") or ""),
            str(item.get("message") or ""),
            *(mapped_span or (-1, -1, -1, -1)),
        )
        if mapped_span is not None and baseline_counts[identity] > 0:
            baseline_counts[identity] -= 1
            continue
        location = item.get("location") if isinstance(item.get("location"), dict) else {}
        new_items.append(
            {
                "path": relative,
                "code": str(item.get("code") or ""),
                "message": str(item.get("message") or ""),
                "row": int(location.get("row") or 0),
                "column": int(location.get("column") or 0),
            }
        )
    return sorted(
        new_items,
        key=lambda item: (str(item["path"]), int(item["row"]), str(item["code"])),
    )


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(f"Ruff evidence already exists: {path}")
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    base = _resolve_commit(args.base)
    head = _resolve_commit(args.head)
    touched = _changed_python_files(base, head)
    current_paths = [ROOT / path for path in touched]
    missing = [str(path) for path in current_paths if not path.is_file()]
    if missing:
        raise RuntimeError(f"touched Python files are missing: {missing}")

    current = _ruff(current_paths)
    with tempfile.TemporaryDirectory(prefix="costflow-ruff-base-") as raw_temp:
        baseline_root = Path(raw_temp)
        baseline_paths: list[Path] = []
        for relative in touched:
            exists = _run(["git", "cat-file", "-e", f"{base}:{relative}"])
            if exists.returncode != 0:
                continue
            content = _run(["git", "show", f"{base}:{relative}"], text=False)
            if content.returncode != 0:
                raise RuntimeError(content.stderr.decode("utf-8", errors="replace"))
            target = baseline_root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.stdout)
            baseline_paths.append(target)
        baseline = _ruff(baseline_paths)
        introduced = _new_diagnostics(
            current,
            baseline,
            current_root=ROOT,
            baseline_root=baseline_root,
        )

    payload: dict[str, object] = {
        "schema": "costflow.touched_ruff.v1",
        "ready": not introduced,
        "base_commit": base,
        "head_commit": head,
        "touched_python_files": touched,
        "baseline_diagnostic_count": len(baseline),
        "current_diagnostic_count": len(current),
        "new_diagnostic_count": len(introduced),
        "new_diagnostics": introduced,
    }
    _write_json(args.output.resolve(), payload)
    if introduced:
        for item in introduced:
            print(
                f"{item['path']}:{item['row']}:{item['column']} "
                f"{item['code']} {item['message']}",
                file=sys.stderr,
            )
        return 1
    print(f"Touched-source Ruff GREEN: files={len(touched)} diagnostics_added=0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
