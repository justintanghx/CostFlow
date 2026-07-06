from __future__ import annotations

import argparse
import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
I18N_CALLS = {"t", "_t", "_lbl", "label", "label_for_language", "t_for_language"}
UI_CALLS = {
    "setText",
    "setWindowTitle",
    "setToolTip",
    "setPlaceholderText",
    "addAction",
    "addTab",
    "QAction",
    "QPushButton",
    "QLabel",
    "QCheckBox",
    "QGroupBox",
}
MESSAGE_BOX_CALLS = {"warning", "information", "critical", "question"}


@dataclass
class Candidate:
    path: Path
    line: int
    kind: str
    context: str
    text: str


def _call_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _classify(node: ast.Constant, parents: dict[ast.AST, ast.AST]) -> tuple[str, str]:
    parent = parents.get(node)
    while parent is not None:
        if isinstance(parent, ast.Call):
            func_name = _call_name(parent.func)
            if func_name in I18N_CALLS:
                return "wrapped_i18n", func_name
            if func_name in UI_CALLS:
                return "likely_ui", func_name
            if (
                isinstance(parent.func, ast.Attribute)
                and _call_name(parent.func.value) == "QMessageBox"
                and parent.func.attr in MESSAGE_BOX_CALLS
            ):
                return "likely_ui", f"QMessageBox.{parent.func.attr}"
        if isinstance(parent, ast.JoinedStr):
            return "dynamic_template", "f-string"
        parent = parents.get(parent)
    return "other", ""


def _iter_candidates(path: Path) -> list[Candidate]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        return []
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent

    out: list[Candidate] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        text = node.value.strip()
        if not text or not CJK_RE.search(text):
            continue
        kind, context = _classify(node, parents)
        out.append(
            Candidate(
                path=path.relative_to(ROOT),
                line=getattr(node, "lineno", -1),
                kind=kind,
                context=context,
                text=text.replace("\n", "\\n"),
            )
        )
    return out


def _iter_files(include_tests: bool) -> list[Path]:
    roots = [ROOT / "costflow"]
    if include_tests:
        roots.append(ROOT / "tests")
    files: list[Path] = []
    for root in roots:
        files.extend(root.rglob("*.py"))
    return sorted(files)


def _normalize_targets(raw_targets: list[str]) -> list[Path]:
    targets: list[Path] = []
    for raw in raw_targets:
        path = Path(raw)
        if not path.is_absolute():
            path = ROOT / path
        if path.exists():
            targets.append(path.resolve())
    return targets


def _iter_targeted_files(targets: list[Path], include_tests: bool) -> list[Path]:
    if not targets:
        return _iter_files(include_tests)
    files: list[Path] = []
    for target in targets:
        if target.is_file() and target.suffix == ".py":
            files.append(target)
            continue
        if target.is_dir():
            files.extend(sorted(target.rglob("*.py")))
    return sorted({path.resolve() for path in files})


def _emit(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        sys.stdout.buffer.write(text.encode("utf-8", errors="backslashreplace") + b"\n")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Find Chinese string literals and classify likely i18n candidates."
    )
    parser.add_argument("--include-tests", action="store_true", help="Include tests/")
    parser.add_argument(
        "--kind",
        choices=("all", "wrapped_i18n", "likely_ui", "dynamic_template", "other"),
        default="all",
        help="Filter by candidate kind.",
    )
    parser.add_argument(
        "--path",
        action="append",
        default=[],
        help="Restrict scan to a file or directory relative to repo root. Repeatable.",
    )
    args = parser.parse_args()

    candidates: list[Candidate] = []
    for path in _iter_targeted_files(_normalize_targets(args.path), args.include_tests):
        candidates.extend(_iter_candidates(path))

    if args.kind != "all":
        candidates = [c for c in candidates if c.kind == args.kind]

    for item in candidates:
        context = f" [{item.context}]" if item.context else ""
        _emit(f"{item.kind}\t{item.path}:{item.line}{context}\t{item.text}")

    summary: dict[str, int] = {}
    for item in candidates:
        summary[item.kind] = summary.get(item.kind, 0) + 1
    _emit("\nSummary:")
    for kind in ("wrapped_i18n", "likely_ui", "dynamic_template", "other"):
        _emit(f"  {kind}: {summary.get(kind, 0)}")
    _emit(f"  total: {len(candidates)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
