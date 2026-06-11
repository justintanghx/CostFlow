"""Tests for scripts/gen_docs.py --check and write modes."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
GEN_DOCS = REPO_ROOT / "scripts" / "gen_docs.py"


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(GEN_DOCS), *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def test_gen_docs_check_passes_when_docs_current():
    # Read-only: --check never writes, so this test can never mutate the
    # committed docs (and so can never race with another test that reads them).
    # It still guards that the committed docs are current — the same contract as
    # CI's `gen_docs.py --check` step. The write path is covered hermetically,
    # against a throwaway copy, in test_gen_docs_check_fails_when_symbols_stale.
    check = _run("--check")
    assert check.returncode == 0, check.stderr or check.stdout
    assert "up to date" in check.stdout


def test_gen_docs_check_fails_when_symbols_stale(tmp_path):
    # Hermetic: redirect gen_docs's output / --check targets to throwaway copies
    # so we never mutate the committed docs/SYMBOLS.md. The old version corrupted
    # the committed file in place, which raced with other tests reading/regenerating
    # the same file under random/parallel ordering — the file could be made current
    # again mid-test, so --check returned 0 and this assertion flaked. The analysed
    # package (costflow/) is still the real one; only the doc target is redirected.
    dev_copy = tmp_path / "DEVELOPMENT.md"
    symbols_copy = tmp_path / "SYMBOLS.md"
    dev_copy.write_text(
        (REPO_ROOT / "docs" / "DEVELOPMENT.md").read_text(encoding="utf-8"),
        encoding="utf-8",
        newline="\n",
    )
    symbols_copy.write_text(
        (REPO_ROOT / "docs" / "SYMBOLS.md").read_text(encoding="utf-8"),
        encoding="utf-8",
        newline="\n",
    )
    env = {
        **os.environ,
        "GEN_DOCS_DEVELOPMENT_PATH": str(dev_copy),
        "GEN_DOCS_SYMBOLS_PATH": str(symbols_copy),
    }

    # Regenerate the throwaway copies against the real package so they are
    # current regardless of the committed docs' state; the only reason --check
    # fails below is then the corruption we inject.
    seed = _run(env=env)
    assert seed.returncode == 0, seed.stderr or seed.stdout

    # Corrupt the module count (robust to adding/removing modules).
    current = symbols_copy.read_text(encoding="utf-8")
    stale = re.sub(r"\| Modules \| \d+ \|", "| Modules | -1 |", current, count=1)
    assert stale != current, "module-count row not found in SYMBOLS.md"
    symbols_copy.write_text(stale, encoding="utf-8", newline="\n")

    check = _run("--check", env=env)
    assert check.returncode == 1
    assert "stale" in (check.stderr + check.stdout).lower()
    assert "SYMBOLS.md" in check.stderr + check.stdout
