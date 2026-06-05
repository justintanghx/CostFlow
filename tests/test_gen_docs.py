"""Tests for scripts/gen_docs.py --check and write modes."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
GEN_DOCS = REPO_ROOT / "scripts" / "gen_docs.py"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(GEN_DOCS), *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_gen_docs_check_passes_when_docs_current():
    write = _run()
    assert write.returncode == 0, write.stderr or write.stdout

    check = _run("--check")
    assert check.returncode == 0, check.stderr or check.stdout
    assert "up to date" in check.stdout


def test_gen_docs_check_fails_when_symbols_stale(tmp_path, monkeypatch):
    symbols = REPO_ROOT / "docs" / "SYMBOLS.md"
    original = symbols.read_text(encoding="utf-8")
    try:
        # Corrupt the module count regardless of its current value (robust to
        # adding/removing modules).
        stale = re.sub(r"\| Modules \| \d+ \|", "| Modules | -1 |", original, count=1)
        assert stale != original, "module-count row not found in SYMBOLS.md"
        symbols.write_text(stale, encoding="utf-8", newline="\n")

        check = _run("--check")
        assert check.returncode == 1
        assert "stale" in (check.stderr + check.stdout).lower()
        assert "SYMBOLS.md" in check.stderr + check.stdout
    finally:
        symbols.write_text(original, encoding="utf-8", newline="\n")
