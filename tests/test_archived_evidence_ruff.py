"""Real staged/candidate CLIs preserve the exact immutable archive boundary."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys

import pytest

from scripts import check_touched_ruff as lint


def _git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), "-c", "user.name=Contract fixture",
         "-c", "user.email=fixture@example.invalid", *args], text=True,
    ).strip()


def _fixture(repo):
    repo.mkdir()
    (repo / "scripts").mkdir()
    shutil.copyfile(lint.__file__, repo / "scripts/check_touched_ruff.py")
    (repo / "pyproject.toml").write_text('[tool.ruff.lint]\nselect = ["E4", "E7", "F"]\n')
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "baseline")
    base = _git(repo, "rev-parse", "HEAD")
    for name in lint.FROZEN_EVIDENCE_PYTHON:
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(lint.ROOT / name, target)
    return base


def _cli(repo, mode, base, output):
    arguments = ["--staged"] if mode == "staged" else [
        "--base", base, "--head", "HEAD", "--output", str(output),
    ]
    return subprocess.run(
        [sys.executable, "-B", str(repo / "scripts/check_touched_ruff.py"), *arguments],
        cwd=repo, capture_output=True, text=True, timeout=30, check=False,
    )


def _select(repo, mode):
    _git(repo, "add", ".")
    if mode == "candidate":
        _git(repo, "commit", "-qm", "candidate")


@pytest.mark.parametrize("mode", ["staged", "candidate"])
def test_original_archives_are_exempt_but_unknown_docs_python_is_maintained(tmp_path, mode):
    repo = tmp_path / "repo"
    base = _fixture(repo)
    _select(repo, mode)
    output = tmp_path / "original.json"
    result = _cli(repo, mode, base, output)
    assert result.returncode == 0, result.stderr
    if mode == "candidate":
        report = json.loads(output.read_text())
        assert report["ready"] is True and report["new_diagnostic_count"] == 0
        assert {row["path"] for row in report["archived_evidence_files"]} == set(lint.FROZEN_EVIDENCE_PYTHON)
    else:
        assert "archived=4" in result.stdout
    maintained = repo / "docs/rehearsal/maintained.py"
    maintained.write_text("value = missing_name\n")
    _select(repo, mode)
    result = _cli(repo, mode, base, tmp_path / "maintained.json")
    assert result.returncode == 1
    assert "docs/rehearsal/maintained.py" in result.stdout + result.stderr
    assert "F821" in result.stdout + result.stderr


@pytest.mark.parametrize("mode", ["staged", "candidate"])
@pytest.mark.parametrize("same_size", [True, False])
def test_selected_archive_drift_cannot_be_hidden_by_worktree_restoration(tmp_path, mode, same_size):
    repo = tmp_path / "repo"
    base = _fixture(repo)
    name = next(iter(lint.FROZEN_EVIDENCE_PYTHON))
    path = repo / name
    original = path.read_bytes()
    path.write_bytes(original[:-1] + b" " if same_size else original + b"\n")
    _select(repo, mode)
    path.write_bytes(original)
    result = _cli(repo, mode, base, tmp_path / "drift.json")
    assert result.returncode != 0
    assert f"Frozen archived evidence bytes changed: {name}" in result.stderr


@pytest.mark.parametrize("mode", ["staged", "candidate"])
@pytest.mark.parametrize("operation", ["delete", "rename"])
def test_archived_evidence_deletion_is_rejected(tmp_path, mode, operation):
    repo = tmp_path / "repo"
    _fixture(repo)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "original archives")
    base = _git(repo, "rev-parse", "HEAD")
    name = next(iter(lint.FROZEN_EVIDENCE_PYTHON))
    if operation == "delete":
        _git(repo, "rm", name)
    else:
        _git(repo, "mv", name, "docs/rehearsal/renamed.py")
    if mode == "candidate":
        _git(repo, "commit", "-qm", "deleted archive")
    result = _cli(repo, mode, base, tmp_path / "deleted.json")
    assert result.returncode != 0
    assert f"Frozen archived evidence deleted: {name}" in result.stderr


@pytest.mark.parametrize("mode", ["staged", "candidate"])
@pytest.mark.parametrize("operation", ["delete", "rename"])
def test_archive_removed_after_introduction_is_rejected_with_pre_archive_baseline(tmp_path, mode, operation):
    repo = tmp_path / "repo"
    base = _fixture(repo)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "introduce archives after selected base")
    name = next(iter(lint.FROZEN_EVIDENCE_PYTHON))
    if operation == "delete":
        _git(repo, "rm", name)
    else:
        _git(repo, "mv", name, "docs/rehearsal/renamed.py")
    _git(repo, "commit", "-qm", "remove archive after introduction")
    result = _cli(repo, mode, base, tmp_path / "removed-after-introduction.json")
    assert result.returncode != 0
    assert f"Frozen archived evidence missing from selected snapshot: {name}" in result.stderr


def test_original_archive_hashes_are_bound_by_their_historical_manifests():
    root = lint.ROOT / "docs/rehearsal"
    daily = json.loads((root / "daily-file-diagnostic-preparation-20261003/INDEX.json").read_text())
    rows = {row["path"]: row for row in daily["files"]}
    name = "docs/rehearsal/daily-file-diagnostic-preparation-20261003/daily-diagnostic.standalone.py"
    expected = rows[name]
    assert lint.FROZEN_EVIDENCE_PYTHON[name] == (expected["bytes"], expected["sha256"])
    relay = json.loads((root / "ten-service-relay-exec-metadata-20261006/validation.json").read_text())
    name = "docs/rehearsal/ten-service-relay-exec-metadata-20261006/native-relay-repeat.py"
    assert lint.FROZEN_EVIDENCE_PYTHON[name][1] == relay["evidence_sha256"]["native-relay-repeat.py"]
    session = json.loads((root / "ten-service-session-scope-20261006/review-handoff.json").read_text())
    for name in ("costflow-admin-sql-control-20261006.py", "native-session-scope-reproduction.py"):
        expected = session["evidence_files"][name]
        path = "docs/rehearsal/ten-service-session-scope-20261006/" + name
        assert lint.FROZEN_EVIDENCE_PYTHON[path] == (expected["bytes"], expected["sha256"])


def test_autocrlf_checkout_preserves_only_the_exact_frozen_archive_bytes(tmp_path):
    repo = tmp_path / "repo"
    _fixture(repo)
    shutil.copyfile(lint.ROOT / ".gitattributes", repo / ".gitattributes")
    (repo / "maintained-control.py").write_bytes(b"value = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "archive checkout attributes")
    checkout = tmp_path / "autocrlf-checkout"
    subprocess.run(["git", "-c", "core.autocrlf=true", "clone", "-q",
                    str(repo), str(checkout)], check=True, capture_output=True)
    # Real Git conversion on this host; no native Windows qualification claimed.
    assert (checkout / "maintained-control.py").read_bytes() == b"value = 1\r\n"
    for name in lint.FROZEN_EVIDENCE_PYTHON:
        assert lint._frozen_evidence(name, (checkout / name).read_bytes())
        assert _git(checkout, "check-attr", "text", "--", name).endswith(": text: unset")
