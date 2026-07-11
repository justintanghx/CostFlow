"""Phase 9 source encoding and compile guard.

This guard exists to prevent a repeated failure mode: shell text rewrites,
especially PowerShell default-encoding or large patches anchored on mojibake
Chinese context, can leave Python files syntactically broken or text files in a
non-UTF-8 encoding. The guard proves files are UTF-8-readable, Python files
compile, and common UTF-8/legacy-codepage mojibake markers are absent.
"""

from __future__ import annotations

import argparse
import os
import py_compile
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

TEXT_SUFFIXES = {
    ".cfg",
    ".css",
    ".env",
    ".html",
    ".ini",
    ".js",
    ".json",
    ".md",
    ".py",
    ".ps1",
    ".sql",
    ".toml",
    ".txt",
    ".wxs",
    ".xml",
    ".yaml",
    ".yml",
}

DEFAULT_ROOTS = ("admin_service", "business_api", "costflow", "scripts", "tests", "docs")

# Common markers produced when UTF-8 Chinese/punctuation is decoded or rewritten
# through a legacy Windows code page. Keep this list specific to avoid blocking
# valid Chinese prose.
MOJIBAKE_MARKERS = {
    "\ufffd": "Unicode replacement character",
    "\u9225?": "mojibake smart quote marker",
    "\u9225": "mojibake smart quote fragment",
    "\u9286": "mojibake CJK punctuation fragment",
    "\u8a6d": "mojibake Chinese fragment",
    "\u7d1d": "mojibake Chinese fragment",
}


@dataclass(frozen=True)
class GuardIssue:
    path: Path
    kind: str
    detail: str


def _run_git(root: Path, args: list[str]) -> list[str]:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=root,
            check=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except Exception:
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def repo_root(start: Path | None = None) -> Path:
    start = Path.cwd() if start is None else start
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=start,
            check=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        return Path(result.stdout.strip()).resolve()
    except Exception:
        return start.resolve()


def is_text_candidate(path: Path) -> bool:
    if path.name == "AGENTS.md":
        return True
    return path.suffix.lower() in TEXT_SUFFIXES


def discover_changed_files(root: Path) -> list[Path]:
    names: list[str] = []
    names.extend(_run_git(root, ["diff", "--name-only", "--diff-filter=ACMRTUXB", "HEAD", "--"]))
    names.extend(_run_git(root, ["ls-files", "--others", "--exclude-standard"]))
    seen: set[Path] = set()
    paths: list[Path] = []
    for name in names:
        path = (root / name).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            continue
        if path in seen or not path.is_file() or not is_text_candidate(path):
            continue
        seen.add(path)
        paths.append(path)
    return paths


def discover_all_text_files(root: Path) -> list[Path]:
    paths: list[Path] = []
    agents = (root / "AGENTS.md").resolve()
    if agents.exists() and agents.is_file():
        paths.append(agents)
    for rel in DEFAULT_ROOTS:
        base = root / rel
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if path.is_file() and is_text_candidate(path):
                paths.append(path.resolve())
    return paths


def _relative(root: Path, path: Path) -> str:
    try:
        return str(path.relative_to(root)).replace(os.sep, "/")
    except ValueError:
        return str(path)


def check_file(root: Path, path: Path) -> list[GuardIssue]:
    issues: list[GuardIssue] = []
    raw = path.read_bytes()
    if b"\x00" in raw[:4096]:
        issues.append(GuardIssue(path, "encoding", "NUL byte detected; likely UTF-16/binary text rewrite"))
        return issues
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        issues.append(GuardIssue(path, "encoding", f"not valid UTF-8: {exc}"))
        return issues
    for marker, description in MOJIBAKE_MARKERS.items():
        index = text.find(marker)
        if index == -1:
            continue
        line = text.count("\n", 0, index) + 1
        column = index - text.rfind("\n", 0, index)
        display = marker.encode("unicode_escape").decode("ascii")
        issues.append(
            GuardIssue(
                path,
                "mojibake",
                f"{description} {display} at line {line}, column {column}",
            )
        )
        break
    if path.suffix.lower() == ".py":
        try:
            py_compile.compile(str(path), doraise=True)
        except py_compile.PyCompileError as exc:
            issues.append(GuardIssue(path, "compile", str(exc)))
    return issues


def check_paths(root: Path, paths: list[Path]) -> list[GuardIssue]:
    issues: list[GuardIssue] = []
    for path in paths:
        if path.exists() and path.is_file():
            issues.extend(check_file(root, path.resolve()))
    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", help="Specific files to check")
    parser.add_argument("--all", action="store_true", help="Check default source/docs roots instead of changed files")
    args = parser.parse_args(argv)

    root = repo_root()
    if args.paths:
        paths = [(root / item).resolve() for item in args.paths]
    elif args.all:
        paths = discover_all_text_files(root)
    else:
        paths = discover_changed_files(root)

    issues = check_paths(root, paths)
    print(f"phase9_encoding_guard: root={root}")
    print(f"phase9_encoding_guard: checked={len(paths)}")
    if issues:
        print("phase9_encoding_guard: FAILED")
        for issue in issues:
            print(f"- {_relative(root, issue.path)} [{issue.kind}]: {issue.detail}")
        return 1
    print("phase9_encoding_guard: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
