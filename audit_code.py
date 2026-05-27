from __future__ import annotations

import ast
import collections
import os
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set


ROOT = "."
REPORT_PATH = "code_audit_report.txt"
SKIP_DIRS = {".git", ".venv", "__pycache__", ".codegraph", ".mypy_cache", ".pytest_cache"}


@dataclass
class Symbol:
    kind: str
    name: str
    qualified_name: str
    file_path: str
    start_line: int
    end_line: int
    parent: str = ""
    calls: Set[str] = field(default_factory=set)

    @property
    def line_count(self) -> int:
        return self.end_line - self.start_line + 1


class CallCollector(ast.NodeVisitor):
    def __init__(self) -> None:
        self.calls: Set[str] = set()

    def visit_Call(self, node: ast.Call) -> None:
        name = call_name(node.func)
        if name:
            self.calls.add(name)
        self.generic_visit(node)


class SymbolCollector(ast.NodeVisitor):
    def __init__(self, file_path: str) -> None:
        self.file_path = file_path
        self.stack: List[str] = []
        self.symbols: List[Symbol] = []

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._add_symbol("class", node)
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._add_symbol("function", node)
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)

    def _add_symbol(self, kind: str, node: ast.AST) -> None:
        name = getattr(node, "name", "")
        parent = ".".join(self.stack)
        qualified = ".".join([*self.stack, name]) if self.stack else name
        collector = CallCollector()
        collector.visit(node)
        self.symbols.append(Symbol(
            kind=kind,
            name=name,
            qualified_name=qualified,
            file_path=self.file_path,
            start_line=getattr(node, "lineno", 0),
            end_line=getattr(node, "end_lineno", getattr(node, "lineno", 0)),
            parent=parent,
            calls=collector.calls,
        ))


def call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = call_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def iter_python_files(root: str = ROOT) -> Iterable[str]:
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for file_name in files:
            if file_name.endswith(".py"):
                yield os.path.normpath(os.path.join(dirpath, file_name))


def parse_file(path: str) -> tuple[Optional[ast.Module], Optional[str]]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return ast.parse(handle.read()), None
    except Exception as exc:  # pragma: no cover - audit diagnostics only
        return None, str(exc)


def collect_imports(tree: ast.Module) -> List[str]:
    imports: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            imports.append(module)
    return sorted(set(imports))


def collect_symbols() -> tuple[List[Symbol], Dict[str, List[str]], Dict[str, str]]:
    all_symbols: List[Symbol] = []
    imports_by_file: Dict[str, List[str]] = {}
    errors: Dict[str, str] = {}
    for path in sorted(iter_python_files()):
        tree, error = parse_file(path)
        if error or tree is None:
            errors[path] = error or "unknown parse error"
            continue
        collector = SymbolCollector(path)
        collector.visit(tree)
        all_symbols.extend(collector.symbols)
        imports_by_file[path] = collect_imports(tree)
    return all_symbols, imports_by_file, errors


def build_call_index(symbols: List[Symbol]) -> Dict[str, List[Symbol]]:
    by_simple_name: Dict[str, List[Symbol]] = collections.defaultdict(list)
    for symbol in symbols:
        by_simple_name[symbol.name].append(symbol)

    callers: Dict[str, List[Symbol]] = collections.defaultdict(list)
    for symbol in symbols:
        for called in symbol.calls:
            simple = called.split(".")[-1]
            for target in by_simple_name.get(simple, []):
                if target is not symbol:
                    callers[target.qualified_name].append(symbol)
    return callers


def write_report() -> None:
    symbols, imports_by_file, errors = collect_symbols()
    callers = build_call_index(symbols)
    by_file: Dict[str, List[Symbol]] = collections.defaultdict(list)
    by_name: Dict[str, List[Symbol]] = collections.defaultdict(list)
    for symbol in symbols:
        by_file[symbol.file_path].append(symbol)
        by_name[symbol.name].append(symbol)

    with open(REPORT_PATH, "w", encoding="utf-8") as report:
        report.write("# CostFlow Repeatable Code Audit\n\n")
        report.write("This report is generated by `python audit_code.py` using Python AST parsing.\n")
        report.write("It is a static baseline: dynamic Qt signals, string imports, and reflection may require manual verification.\n\n")

        report.write("## Summary\n\n")
        report.write(f"- Python files: {len(imports_by_file)}\n")
        report.write(f"- Classes: {sum(1 for s in symbols if s.kind == 'class')}\n")
        report.write(f"- Functions/methods: {sum(1 for s in symbols if s.kind == 'function')}\n")
        report.write(f"- Parse errors: {len(errors)}\n\n")

        if errors:
            report.write("## Parse Errors\n\n")
            for path, error in sorted(errors.items()):
                report.write(f"- `{path}`: {error}\n")
            report.write("\n")

        report.write("## Largest Classes\n\n")
        for symbol in sorted((s for s in symbols if s.kind == "class"), key=lambda s: s.line_count, reverse=True)[:30]:
            report.write(f"- `{symbol.qualified_name}` in `{symbol.file_path}:{symbol.start_line}-{symbol.end_line}` ({symbol.line_count} lines)\n")
        report.write("\n")

        report.write("## Longest Functions\n\n")
        for symbol in sorted((s for s in symbols if s.kind == "function"), key=lambda s: s.line_count, reverse=True)[:40]:
            report.write(f"- `{symbol.qualified_name}` in `{symbol.file_path}:{symbol.start_line}-{symbol.end_line}` ({symbol.line_count} lines)\n")
        report.write("\n")

        report.write("## Duplicate Function Names\n\n")
        duplicate_groups = [
            (name, group)
            for name, group in by_name.items()
            if len(group) >= 3 and name not in {"__init__", "run", "get", "set", "data", "ok"}
        ]
        for name, group in sorted(duplicate_groups, key=lambda item: len(item[1]), reverse=True):
            locations = ", ".join(f"`{s.file_path}:{s.start_line}`" for s in group[:12])
            report.write(f"- `{name}` ({len(group)} definitions): {locations}\n")
        report.write("\n")

        report.write("## Static No-Caller Candidates\n\n")
        ignored_names = {"__init__", "__enter__", "__exit__", "__repr__", "__str__", "run", "data", "flags", "headerData", "rowCount", "columnCount"}
        for symbol in sorted(symbols, key=lambda s: (s.file_path, s.start_line)):
            if symbol.name in ignored_names or symbol.name.startswith("test_"):
                continue
            if symbol.kind == "function" and not callers.get(symbol.qualified_name):
                report.write(f"- `{symbol.qualified_name}` in `{symbol.file_path}:{symbol.start_line}`\n")
        report.write("\n")

        report.write("## File Inventory\n\n")
        for path in sorted(by_file):
            file_symbols = sorted(by_file[path], key=lambda s: s.start_line)
            classes = [s for s in file_symbols if s.kind == "class"]
            functions = [s for s in file_symbols if s.kind == "function"]
            report.write(f"### `{path}`\n\n")
            report.write(f"- Imports: {', '.join(f'`{i}`' for i in imports_by_file.get(path, [])) or '(none)'}\n")
            report.write(f"- Classes: {len(classes)}; functions/methods: {len(functions)}\n\n")
            for symbol in file_symbols:
                indent = "  " if symbol.parent else ""
                caller_count = len(callers.get(symbol.qualified_name, []))
                calls = ", ".join(sorted(symbol.calls)[:12])
                report.write(
                    f"{indent}- [{symbol.kind}] `{symbol.qualified_name}` "
                    f"lines {symbol.start_line}-{symbol.end_line}; callers~{caller_count}; calls: {calls or '(none)'}\n"
                )
            report.write("\n")


if __name__ == "__main__":
    print("Generating repeatable AST code audit...")
    write_report()
    print(f"Audit written to {REPORT_PATH}")