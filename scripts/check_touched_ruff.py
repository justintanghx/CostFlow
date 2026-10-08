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
import ast
import difflib
import hashlib
import json
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

# These reproductions are immutable archived evidence, not maintained entrypoints.
# Their original archive manifests bind these exact paths, sizes and bytes.
FROZEN_EVIDENCE_PYTHON = {
    "docs/rehearsal/daily-file-diagnostic-preparation-20261003/daily-diagnostic.standalone.py":
        (20323, "0df2519d02b9ee7c0072174ad2b9617d29c4058e31734c780715c93596a26a53"),
    "docs/rehearsal/ten-service-relay-exec-metadata-20261006/native-relay-repeat.py":
        (492, "9021727b0c1a5a657dac53751a1cfe87a8cf3ee336649670b258925bb8b7cf47"),
    "docs/rehearsal/ten-service-session-scope-20261006/costflow-admin-sql-control-20261006.py":
        (13268, "aa79da360693c4199aaf86f238c72a0d245139bdfd04c3f0cabb26b425d96e38"),
    "docs/rehearsal/ten-service-session-scope-20261006/native-session-scope-reproduction.py":
        (21453, "3ab1c820d31064673f1d6ee1e326dea8875e7f2049555b75fa67fd4d2a1018c4"),
}


def _frozen_evidence(relative: str, content: bytes) -> bool:
    expected = FROZEN_EVIDENCE_PYTHON.get(relative)
    if expected is None:
        return False
    if (len(content), hashlib.sha256(content).hexdigest()) != expected:
        raise RuntimeError(f"Frozen archived evidence bytes changed: {relative}")
    return True


def _check_frozen_snapshot(revision: str | None, *, worktree: bool = False) -> None:
    """Validate every archive even when it predates neither diff endpoint."""
    for relative in FROZEN_EVIDENCE_PYTHON:
        selected = f"{revision}:{relative}" if revision is not None else f":{relative}"
        content = _run(["git", "show", selected], text=False)
        if content.returncode:
            raise RuntimeError(f"Frozen archived evidence missing from selected snapshot: {relative}")
        _frozen_evidence(relative, content.stdout)
        if worktree:
            path = ROOT / relative
            if not path.is_file() or path.is_symlink():
                raise RuntimeError(f"Frozen archived evidence missing or aliased in worktree: {relative}")
            _frozen_evidence(relative, path.read_bytes())


def _reject_deleted_evidence(*diff_args: str) -> None:
    # Restrict the diff to original paths so a move outside the archive is also
    # observed as removal, rather than inheriting debt at an unrelated new path.
    deleted = _git_text("diff", "--name-only", "--diff-filter=D", *diff_args,
                        "--", *FROZEN_EVIDENCE_PYTHON)
    for relative in deleted.splitlines():
        if relative in FROZEN_EVIDENCE_PYTHON:
            raise RuntimeError(f"Frozen archived evidence deleted: {relative}")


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


def _source_line(path: Path, row: int) -> str:
    if row <= 0 or not path.is_file():
        return ""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return lines[row - 1] if row <= len(lines) else ""


def _import_debt_identity(
    item: dict[str, Any],
    *,
    root: Path,
) -> tuple[object, ...] | None:
    """Identify an existing import diagnostic even when its import moved.

    Explicit-key migrations legitimately move or trim import statements.  A
    line-number-only comparison then relabels the same historical UP035/E402
    debt as new.  The fallback is deliberately import-only and count-aware:
    it matches the same path/code/message plus the imported symbol or module.
    Changed executable/type-annotation lines remain new diagnostics.
    """

    relative = _relative_path(item, root=root)
    code = str(item.get("code") or "")
    message = str(item.get("message") or "")
    row, _column, _end_row, _end_column = _diagnostic_span(item)
    line = _source_line(root / relative, row).strip()
    if not line or "import" not in line:
        return None

    if code == "UP035":
        quoted = [part for index, part in enumerate(message.split("`")) if index % 2]
        if not quoted:
            return None
        marker_part = quoted[-1] if message.startswith("Import from ") else quoted[0]
        marker = marker_part.rsplit(".", 1)[-1]
        if marker and marker in line:
            return relative, code, message, "symbol", marker
        return None

    if code == "E402":
        if line.startswith("from ") and " import" in line:
            return relative, code, message, "module", line[5:].split(" import", 1)[0]
        try:
            node = ast.parse(line).body[0]
        except (SyntaxError, IndexError):
            return None
        if isinstance(node, ast.ImportFrom):
            return relative, code, message, "module", node.module or ""
        if isinstance(node, ast.Import):
            return relative, code, message, "module", ",".join(
                alias.name for alias in node.names
            )
    return None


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
    import_debt_counts = Counter(
        marker
        for item in baseline
        if (marker := _import_debt_identity(item, root=baseline_root)) is not None
    )
    line_maps: dict[str, dict[int, int]] = {}
    unmatched: list[tuple[dict[str, Any], str]] = []
    for item in current:
        relative = _relative_path(item, root=current_root)
        if relative not in line_maps:
            line_maps[relative] = _unchanged_line_map(
                current_root / relative, baseline_root / relative,
            )
        line_map = line_maps[relative]
        mapped_span = _mapped_baseline_span(item, line_map=line_map)
        identity = (
            relative,
            str(item.get("code") or ""),
            str(item.get("message") or ""),
            *(mapped_span or (-1, -1, -1, -1)),
        )
        if mapped_span is not None and baseline_counts[identity] > 0:
            baseline_counts[identity] -= 1
            marker = _import_debt_identity(item, root=current_root)
            if marker is not None and import_debt_counts[marker] > 0:
                import_debt_counts[marker] -= 1
            continue
        unmatched.append((item, relative))

    new_items: list[dict[str, object]] = []
    for item, relative in unmatched:
        marker = _import_debt_identity(item, root=current_root)
        if marker is not None and import_debt_counts[marker] > 0:
            import_debt_counts[marker] -= 1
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


def _check_staged() -> int:
    """Apply the retained source-debt rule to exact index bytes at commit time."""
    _reject_deleted_evidence("--cached")
    _check_frozen_snapshot(None)
    touched = _git_text(
        "diff", "--cached", "--name-only", "--diff-filter=ACMR", "--", "*.py"
    ).splitlines()
    archived = []
    with tempfile.TemporaryDirectory(prefix="costflow-ruff-index-") as raw_temp:
        root = Path(raw_temp).resolve()
        current_root, baseline_root = root / "index", root / "base"
        current_paths, baseline_paths = [], []
        for relative in touched:
            path = Path(relative)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("staged source path escapes the repository")
            for ref, target_root, paths in (
                (f":{relative}", current_root, current_paths),
                (f"HEAD:{relative}", baseline_root, baseline_paths),
            ):
                content = _run(["git", "show", ref], text=False)
                if content.returncode:
                    if target_root == baseline_root:
                        continue
                    raise RuntimeError(f"unable to read staged Python file: {relative}")
                if target_root == current_root and _frozen_evidence(relative, content.stdout):
                    archived.append(relative)
                    break
                target = target_root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content.stdout)
                paths.append(target)
        current = _ruff(current_paths)
        # Maintained tests are always lint-clean, even if a warning predates
        # this commit. Only production source can carry unchanged legacy debt.
        baseline = [
            item for item in _ruff(baseline_paths)
            if not _relative_path(item, root=baseline_root).startswith("tests/")
        ]
        introduced = _new_diagnostics(
            current, baseline, current_root=current_root, baseline_root=baseline_root
        )
    for item in introduced:
        print(f"{item['path']}:{item['row']} {item['code']} {item['message']}")
    if introduced:
        return 1
    print(f"Staged Ruff GREEN: files={len(touched)} archived={len(archived)} diagnostics_added=0")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--staged", action="store_true")
    args = parser.parse_args()
    if args.staged:
        return _check_staged()
    if not args.base or args.output is None:
        parser.error("candidate validation requires --base and --output")

    base = _resolve_commit(args.base)
    head = _resolve_commit(args.head)
    _reject_deleted_evidence(f"{base}...{head}")
    _check_frozen_snapshot(head, worktree=True)
    touched = _changed_python_files(base, head)
    current_paths = [ROOT / path for path in touched]
    missing = [str(path) for path in current_paths if not path.is_file()]
    if missing:
        raise RuntimeError(f"touched Python files are missing: {missing}")

    archived = []
    for relative in touched:
        if relative not in FROZEN_EVIDENCE_PYTHON:
            continue
        committed = _run(["git", "show", f"{head}:{relative}"], text=False)
        if committed.returncode:
            raise RuntimeError(f"unable to read candidate archived evidence: {relative}")
        # A working-tree restoration must not hide drift in the selected commit.
        _frozen_evidence(relative, committed.stdout)
        _frozen_evidence(relative, (ROOT / relative).read_bytes())
        archived.append(relative)
    maintained = [relative for relative in touched if relative not in archived]
    current_paths = [ROOT / relative for relative in maintained]

    current = _ruff(current_paths)
    with tempfile.TemporaryDirectory(prefix="costflow-ruff-base-") as raw_temp:
        baseline_root = Path(raw_temp)
        baseline_paths: list[Path] = []
        for relative in maintained:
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
        "archived_evidence_files": [
            {"path": relative, "bytes": FROZEN_EVIDENCE_PYTHON[relative][0],
             "sha256": FROZEN_EVIDENCE_PYTHON[relative][1]} for relative in archived
        ],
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
