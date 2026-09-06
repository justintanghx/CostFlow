"""Regenerate auto-managed documentation for the CostFlow package.

Walks ``costflow/`` with ``ast`` and updates:

* ``docs/DEVELOPMENT.md`` — structure inventory block (§8)
* ``docs/SYMBOLS.md`` — full class / function / method index

Usage::

    python scripts/gen_docs.py          # write updates
    python scripts/gen_docs.py --check  # exit 1 if docs are stale (CI / pre-commit)

Deterministic and idempotent: running without code changes leaves both files
byte-for-byte identical.
"""

from __future__ import annotations

import argparse
import ast
import os
import sys
from dataclasses import dataclass, field

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGE = "costflow"
# Output / --check targets. Default to the committed docs; overridable via
# environment so a test can run --check against a throwaway copy instead of
# mutating the committed files in place (keeps the suite hermetic under random
# / parallel test ordering). The package analysed (costflow/) is always the
# real one. Unset in normal use, so default behaviour is byte-for-byte unchanged.
DOC_PATH = os.environ.get("GEN_DOCS_DEVELOPMENT_PATH") or os.path.join(
    REPO_ROOT, "docs", "DEVELOPMENT.md"
)
SYMBOLS_PATH = os.environ.get("GEN_DOCS_SYMBOLS_PATH") or os.path.join(
    REPO_ROOT, "docs", "SYMBOLS.md"
)

STRUCTURE_BEGIN = "<!-- BEGIN AUTOGEN: structure -->"
STRUCTURE_END = "<!-- END AUTOGEN: structure -->"
SYMBOLS_BEGIN = "<!-- BEGIN AUTOGEN: symbols -->"
SYMBOLS_END = "<!-- END AUTOGEN: symbols -->"

CLUSTER_LABELS = {
    ".": "Foundation / domain modules (package root)",
    "app": "Application shell: window wiring, bootstrap, legacy adapter",
    "app/controllers": "MainWindow controller mixins (one responsibility each)",
    "integrations": "Browser-automation workers (Lark / Ramp / downloads)",
    "workers": "Background QThread workers (load / split / AI / ledger / recalc)",
    "services": "Service layer (verified cache, AI, cloud, ledger, local preferences)",
    "views": "Reusable PyQt widgets, dialogs and the data grid",
    "assets": "Bundled static assets (icons)",
}


@dataclass
class SymbolInfo:
    kind: str  # class | function | method
    name: str
    qualified_name: str
    line: int
    summary: str
    is_private: bool


@dataclass
class ModuleInfo:
    rel_path: str
    cluster: str
    classes: int = 0
    functions: int = 0
    methods: int = 0
    summary: str = ""
    symbols: list[SymbolInfo] = field(default_factory=list)


@dataclass
class Totals:
    packages: int = 0
    modules: int = 0
    classes: int = 0
    functions: int = 0
    methods: int = 0
    clusters: int = 0
    modules_by_cluster: dict = field(default_factory=dict)


def _summary(node: ast.AST) -> str:
    doc = ast.get_docstring(node) or ""
    first = doc.strip().splitlines()[0].strip() if doc.strip() else ""
    return first


def _cluster_of(rel_dir: str) -> str:
    rel_dir = rel_dir.replace(os.sep, "/")
    if rel_dir in ("", "."):
        return "."
    if rel_dir.startswith("app/controllers"):
        return "app/controllers"
    if rel_dir.startswith("app"):
        return "app"
    return rel_dir.split("/")[0]


def _collect_symbols(tree: ast.Module, rel_path: str) -> list[SymbolInfo]:
    symbols: list[SymbolInfo] = []

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            symbols.append(
                SymbolInfo(
                    kind="class",
                    name=node.name,
                    qualified_name=node.name,
                    line=node.lineno,
                    summary=_summary(node),
                    is_private=node.name.startswith("_"),
                )
            )
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    symbols.append(
                        SymbolInfo(
                            kind="method",
                            name=sub.name,
                            qualified_name=f"{node.name}.{sub.name}",
                            line=sub.lineno,
                            summary=_summary(sub),
                            is_private=sub.name.startswith("_"),
                        )
                    )
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.append(
                SymbolInfo(
                    kind="function",
                    name=node.name,
                    qualified_name=node.name,
                    line=node.lineno,
                    summary=_summary(node),
                    is_private=node.name.startswith("_"),
                )
            )

    return symbols


def analyze() -> tuple[list[ModuleInfo], Totals]:
    pkg_dir = os.path.join(REPO_ROOT, PACKAGE)
    modules: list[ModuleInfo] = []
    totals = Totals()
    package_dirs: set[str] = set()

    for dirpath, _dirnames, filenames in os.walk(pkg_dir):
        if "__pycache__" in dirpath:
            continue
        py_files = [f for f in filenames if f.endswith(".py")]
        if "__init__.py" in py_files:
            package_dirs.add(dirpath)
        for fname in sorted(py_files):
            full = os.path.join(dirpath, fname)
            rel = os.path.relpath(full, pkg_dir).replace(os.sep, "/")
            rel_dir = os.path.dirname(rel)
            with open(full, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=full)
            info = ModuleInfo(
                rel_path=f"{PACKAGE}/{rel}",
                cluster=_cluster_of(rel_dir),
                summary=_summary(tree),
                symbols=_collect_symbols(tree, rel),
            )
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    info.classes += 1
                    for sub in node.body:
                        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            info.methods += 1
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    info.functions += 1
            modules.append(info)

    modules.sort(key=lambda m: (m.cluster != ".", m.cluster, m.rel_path))
    totals.modules = len(modules)
    totals.packages = len(package_dirs)
    totals.classes = sum(m.classes for m in modules)
    totals.functions = sum(m.functions for m in modules)
    totals.methods = sum(m.methods for m in modules)
    by_cluster: dict[str, list[ModuleInfo]] = {}
    for m in modules:
        by_cluster.setdefault(m.cluster, []).append(m)
    totals.clusters = len(by_cluster)
    totals.modules_by_cluster = by_cluster
    return modules, totals


def _escape_cell(text: str) -> str:
    return text.replace("|", "\\|") if text else ""


def render_structure(totals: Totals) -> str:
    lines: list[str] = []
    lines.append(STRUCTURE_BEGIN)
    lines.append("")
    lines.append(
        "_Auto-generated by `scripts/gen_docs.py`. Do not edit this block by hand; "
        "re-run the script after code changes._"
    )
    lines.append("")
    lines.append("### Totals")
    lines.append("")
    lines.append("| Metric | Count |")
    lines.append("| --- | --- |")
    lines.append(f"| Clusters (top-level areas) | {totals.clusters} |")
    lines.append(f"| Packages (dirs with `__init__.py`) | {totals.packages} |")
    lines.append(f"| Modules (`.py` files) | {totals.modules} |")
    lines.append(f"| Classes | {totals.classes} |")
    lines.append(f"| Module-level functions | {totals.functions} |")
    lines.append(f"| Methods (functions inside classes) | {totals.methods} |")
    lines.append("")

    ordered = [c for c in CLUSTER_LABELS if c in totals.modules_by_cluster]
    ordered += [c for c in totals.modules_by_cluster if c not in CLUSTER_LABELS]

    for cluster in ordered:
        mods = totals.modules_by_cluster[cluster]
        label = CLUSTER_LABELS.get(cluster, "")
        title = "costflow (root)" if cluster == "." else f"costflow/{cluster}"
        lines.append(f"### Cluster: `{title}`")
        if label:
            lines.append("")
            lines.append(f"_{label}._")
        lines.append("")
        lines.append("| Module | Classes | Funcs | Methods | Summary |")
        lines.append("| --- | --- | --- | --- | --- |")
        for m in mods:
            summary = _escape_cell(m.summary)
            lines.append(
                f"| `{m.rel_path}` | {m.classes} | {m.functions} | {m.methods} | {summary} |"
            )
        lines.append("")

    lines.append(STRUCTURE_END)
    return "\n".join(lines)


def render_symbols(modules: list[ModuleInfo], totals: Totals) -> str:
    lines: list[str] = []
    lines.append(SYMBOLS_BEGIN)
    lines.append("")
    lines.append(
        "_Auto-generated by `scripts/gen_docs.py`. Do not edit this block by hand; "
        "re-run the script after code changes._"
    )
    lines.append("")
    lines.append("### Totals")
    lines.append("")
    lines.append("| Metric | Count |")
    lines.append("| --- | --- |")
    lines.append(f"| Modules | {totals.modules} |")
    lines.append(f"| Classes | {totals.classes} |")
    lines.append(f"| Module-level functions | {totals.functions} |")
    lines.append(f"| Methods | {totals.methods} |")
    lines.append("")
    lines.append("### Cluster index")
    lines.append("")

    by_cluster: dict[str, list[ModuleInfo]] = {}
    for m in modules:
        by_cluster.setdefault(m.cluster, []).append(m)

    ordered = [c for c in CLUSTER_LABELS if c in by_cluster]
    ordered += [c for c in by_cluster if c not in CLUSTER_LABELS]

    for cluster in ordered:
        title = "costflow (root)" if cluster == "." else f"costflow/{cluster}"
        anchor = title.replace(" ", "-").replace("/", "-").replace("(", "").replace(")", "")
        lines.append(f"- [{title}](#cluster-{anchor.lower()})")

    lines.append("")
    lines.append("---")
    lines.append("")

    for cluster in ordered:
        mods = by_cluster[cluster]
        label = CLUSTER_LABELS.get(cluster, "")
        title = "costflow (root)" if cluster == "." else f"costflow/{cluster}"
        anchor = title.replace(" ", "-").replace("/", "-").replace("(", "").replace(")", "")
        lines.append(f"## Cluster: `{title}` {{#cluster-{anchor.lower()}}}")
        if label:
            lines.append("")
            lines.append(f"_{label}._")
        lines.append("")

        for mod in mods:
            lines.append(f"### `{mod.rel_path}`")
            if mod.summary:
                lines.append("")
                lines.append(f"_{_escape_cell(mod.summary)}._")
            lines.append("")
            if not mod.symbols:
                lines.append("_No top-level symbols._")
                lines.append("")
                continue
            lines.append("| Kind | Name | Line | Summary |")
            lines.append("| --- | --- | --- | --- |")
            for sym in mod.symbols:
                name = sym.qualified_name
                if sym.is_private:
                    name = f"{name} `(private)`"
                summary = _escape_cell(sym.summary)
                lines.append(f"| {sym.kind} | `{name}` | {sym.line} | {summary} |")
            lines.append("")

    lines.append(SYMBOLS_END)
    return "\n".join(lines)


def _merged_content(path: str, begin: str, end: str, block: str) -> str:
    if not os.path.isfile(path):
        raise SystemExit(f"{path} not found.")
    with open(path, encoding="utf-8") as fh:
        content = fh.read()
    if begin not in content or end not in content:
        raise SystemExit(
            f"AUTOGEN markers not found in {path}. "
            f"Add a block delimited by:\n  {begin}\n  {end}"
        )
    pre = content.split(begin)[0]
    post = content.split(end, 1)[1]
    return f"{pre}{block}{post}"


def _block_is_stale(path: str, begin: str, end: str, block: str) -> bool:
    current = _merged_content(path, begin, end, block)
    with open(path, encoding="utf-8") as fh:
        return fh.read() != current


def check_docs(structure_block: str, symbols_block: str) -> int:
    stale: list[str] = []
    if _block_is_stale(DOC_PATH, STRUCTURE_BEGIN, STRUCTURE_END, structure_block):
        stale.append("docs/DEVELOPMENT.md (§8 autogen block)")
    if _block_is_stale(SYMBOLS_PATH, SYMBOLS_BEGIN, SYMBOLS_END, symbols_block):
        stale.append("docs/SYMBOLS.md (autogen block)")

    if stale:
        print("Auto-generated documentation is stale:", file=sys.stderr)
        for item in stale:
            print(f"  - {item}", file=sys.stderr)
        print("", file=sys.stderr)
        print("Fix:", file=sys.stderr)
        print("  python scripts/gen_docs.py", file=sys.stderr)
        print("  git add docs/DEVELOPMENT.md docs/SYMBOLS.md", file=sys.stderr)
        return 1

    print("Auto-generated documentation is up to date.")
    return 0


def write_docs(structure_block: str, symbols_block: str) -> None:
    changed = False

    new_dev = _merged_content(DOC_PATH, STRUCTURE_BEGIN, STRUCTURE_END, structure_block)
    with open(DOC_PATH, encoding="utf-8") as fh:
        if fh.read() != new_dev:
            with open(DOC_PATH, "w", encoding="utf-8", newline="\n") as out:
                out.write(new_dev)
            print("docs/DEVELOPMENT.md structure section updated.")
            changed = True
        else:
            print("docs/DEVELOPMENT.md structure section already up to date.")

    new_symbols = _merged_content(SYMBOLS_PATH, SYMBOLS_BEGIN, SYMBOLS_END, symbols_block)
    with open(SYMBOLS_PATH, encoding="utf-8") as fh:
        if fh.read() != new_symbols:
            with open(SYMBOLS_PATH, "w", encoding="utf-8", newline="\n") as out:
                out.write(new_symbols)
            print("docs/SYMBOLS.md updated.")
            changed = True
        else:
            print("docs/SYMBOLS.md already up to date.")

    if not changed:
        print("No documentation changes needed.")


def _print_totals(totals: Totals) -> None:
    print(
        f"clusters={totals.clusters} packages={totals.packages} modules={totals.modules} "
        f"classes={totals.classes} functions={totals.functions} methods={totals.methods}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Regenerate or verify auto-managed docs.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if docs/DEVELOPMENT.md §8 or docs/SYMBOLS.md is stale (no writes)",
    )
    args = parser.parse_args(argv)

    modules, totals = analyze()
    structure_block = render_structure(totals)
    symbols_block = render_symbols(modules, totals)

    if args.check:
        rc = check_docs(structure_block, symbols_block)
        _print_totals(totals)
        return rc

    write_docs(structure_block, symbols_block)
    _print_totals(totals)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
