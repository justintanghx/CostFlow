param(
  [string]$Path = "tests",
  [string]$OutCsv = "",
  [string]$OutJson = "",
  [int]$Top = 15
)

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$inventoryPy = @'
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

IGNORED_MARKERS = {"parametrize"}


def dotted_name(node: ast.AST) -> str:
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    return ".".join(reversed(parts))


def marker_names(expr: ast.AST) -> set[str]:
    if isinstance(expr, ast.Call):
        return marker_names(expr.func)
    if isinstance(expr, ast.Attribute):
        name = dotted_name(expr)
        if name.startswith("pytest.mark."):
            marker = name.split(".", 2)[2]
            if marker and marker not in IGNORED_MARKERS:
                return {marker}
        return set()
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        found: set[str] = set()
        for item in expr.elts:
            found |= marker_names(item)
        return found
    return set()


def collect_markers(module: ast.Module) -> tuple[int, int, set[str], int]:
    test_defs = 0
    test_classes = 0
    markers: set[str] = set()
    loop_count = sum(isinstance(node, (ast.For, ast.AsyncFor, ast.While)) for node in ast.walk(module))

    for node in module.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "pytestmark":
                    markers |= marker_names(node.value)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            test_defs += 1
            for deco in node.decorator_list:
                markers |= marker_names(deco)
        elif isinstance(node, ast.ClassDef):
            if node.name.startswith("Test") or node.name.endswith("Test"):
                test_classes += 1
            class_markers: set[str] = set()
            for deco in node.decorator_list:
                class_markers |= marker_names(deco)
            markers |= class_markers
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_"):
                    test_defs += 1
                    for deco in child.decorator_list:
                        markers |= marker_names(deco)
    return test_defs, test_classes, markers, loop_count


def discover_files(raw_path: str) -> list[Path]:
    path = Path(raw_path)
    if path.is_file():
        return [path]
    if path.is_dir():
        return sorted(path.rglob("test_*.py"))
    return sorted(Path(".").glob(raw_path))


def compute_flags(text: str, markers: set[str], loop_count: int) -> list[str]:
    lower = text.lower()
    flags: set[str] = set()

    ui_tokens = (
        "pyqt6",
        "qapplication",
        "qwidget",
        "qdialog",
        "qmessagebox",
        "qtbot",
        "qapp",
        "mainwindow",
        "loaded_window",
    )
    db_tokens = (
        "database(",
        "open_db(",
        "sqlite3",
        "flowtransactiondao",
        "settingsdao",
        "workerrosterdao",
        "costflow.db",
    )
    io_tokens = (
        "tmp_path",
        "subprocess",
        "urllib",
        "requests",
        "zipfile",
        "pymupdf",
        "download",
        "workbook",
        "export",
        "browser",
        "tempfile",
    )
    sync_tokens = (
        "sync",
        "mirror",
        "outbox",
        "conflict",
        "reconcile",
        "watermark",
    )
    wait_tokens = (
        "sleep(",
        "waitsignal",
        "timeout(",
        "poll",
        "qwait",
        "monotonic(",
    )

    if any(token in lower for token in ui_tokens):
        flags.add("ui")
    if any(token in lower for token in db_tokens) or re.search(r"tmp_path\s*/\s*['\"][^'\"]+\.db", lower):
        flags.add("db")
    if any(token in lower for token in io_tokens):
        flags.add("io")
    if any(token in lower for token in sync_tokens):
        flags.add("sync")
    if any(token in lower for token in wait_tokens) or "timeout" in markers:
        flags.add("wait")
    if loop_count >= 4:
        flags.add("large_loop")
    if {"skip", "skipif", "xfail"} & markers or "pytest.skip" in lower or "pytest.xfail" in lower:
        flags.add("skip_or_xfail")
    if not (flags & {"ui", "db", "io", "sync", "wait"}):
        flags.add("pure_candidate")
    return sorted(flags)


def main() -> int:
    raw_path = sys.argv[1]
    files = discover_files(raw_path)
    rows: list[dict[str, object]] = []
    summary = {
        "files": 0,
        "total_test_defs": 0,
        "total_test_classes": 0,
        "flag_counts": {},
    }

    for file_path in files:
        try:
            text = file_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = file_path.read_text(encoding="utf-8-sig")
        module = ast.parse(text, filename=str(file_path))
        test_defs, test_classes, markers, loop_count = collect_markers(module)
        flags = compute_flags(text, markers, loop_count)
        row = {
            "Path": file_path.as_posix(),
            "Lines": len(text.splitlines()),
            "TestDefs": test_defs,
            "TestClasses": test_classes,
            "Markers": ";".join(sorted(markers)),
            "Flags": ";".join(flags),
        }
        rows.append(row)
        summary["files"] += 1
        summary["total_test_defs"] += test_defs
        summary["total_test_classes"] += test_classes
        for flag in flags:
            summary["flag_counts"][flag] = summary["flag_counts"].get(flag, 0) + 1

    payload = {
        "rows": rows,
        "summary": summary,
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'@

$json = $inventoryPy | python - $Path
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$data = $json | ConvertFrom-Json
$rows = @($data.rows)
$summary = $data.summary
$flagCounts = @($summary.flag_counts.PSObject.Properties | Sort-Object Name)

Write-Host "Inventory Summary" -ForegroundColor Cyan
Write-Host ("files={0}" -f $summary.files)
Write-Host ("total_test_defs={0}" -f $summary.total_test_defs)
Write-Host ("total_test_classes={0}" -f $summary.total_test_classes)
foreach ($entry in $flagCounts) {
  Write-Host ("{0}={1}" -f $entry.Name, $entry.Value)
}

Write-Host ""
Write-Host ("Top {0} files by test count" -f $Top) -ForegroundColor Cyan
$rows |
  Sort-Object -Property @{Expression = "TestDefs"; Descending = $true}, Path |
  Select-Object -First $Top Path, TestDefs, TestClasses, Markers, Flags |
  Format-Table -AutoSize

if ($OutCsv) {
  $outCsvDir = Split-Path -Parent $OutCsv
  if ($outCsvDir) {
    New-Item -ItemType Directory -Force -Path $outCsvDir | Out-Null
  }
  $rows | Export-Csv -NoTypeInformation -Encoding utf8 -Path $OutCsv
  Write-Host ("Wrote CSV: {0}" -f $OutCsv) -ForegroundColor Green
}

if ($OutJson) {
  $outJsonDir = Split-Path -Parent $OutJson
  if ($outJsonDir) {
    New-Item -ItemType Directory -Force -Path $outJsonDir | Out-Null
  }
  $json | Set-Content -Encoding utf8 -Path $OutJson
  Write-Host ("Wrote JSON: {0}" -f $OutJson) -ForegroundColor Green
}
