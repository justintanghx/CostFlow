import subprocess

from scripts import check_touched_ruff


def _include_frozen_archives(repo):
    for name in check_touched_ruff.FROZEN_EVIDENCE_PYTHON:
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((check_touched_ruff.ROOT / name).read_bytes())


def test_staged_lint_uses_index_and_rejects_new_errors(tmp_path, monkeypatch):
    _include_frozen_archives(tmp_path)
    monkeypatch.setattr(check_touched_ruff, "ROOT", tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "pyproject.toml").write_text('[tool.ruff.lint]\nselect = ["F"]\n')
    original_line_map = check_touched_ruff._unchanged_line_map
    mapped_files = []

    def track_line_map(current, baseline):
        mapped_files.append(current.name)
        return original_line_map(current, baseline)

    monkeypatch.setattr(check_touched_ruff, "_unchanged_line_map", track_line_map)
    source = tmp_path / "app.py"
    source.write_text("import os\nvalue = 1\n")  # Unchanged historical source debt.

    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("add", ".")
    git(
        "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "baseline"
    )
    source.write_text("import os\nvalue = 2\n")
    git("add", "app.py")
    assert check_touched_ruff._check_staged() == 0
    source.write_text("import os\nvalue = missing_name\n")
    git("add", "app.py")
    source.write_text("import os\nvalue = 3\n")  # Unstaged repair must not hide index failure.
    assert check_touched_ruff._check_staged() == 1
    # One comparison per file per run, even when a file has multiple diagnostics.
    assert mapped_files == ["app.py", "app.py"]


def test_staged_tests_never_inherit_legacy_lint_waiver(tmp_path, monkeypatch):
    _include_frozen_archives(tmp_path)
    monkeypatch.setattr(check_touched_ruff, "ROOT", tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "pyproject.toml").write_text('[tool.ruff.lint]\nselect = ["F"]\n')
    (tmp_path / "tests").mkdir()
    path = tmp_path / "tests" / "test_example.py"
    path.write_text("import os\nvalue = 1\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "baseline",
        ],
        check=True,
    )
    path.write_text("import os\nvalue = 2\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    assert check_touched_ruff._check_staged() == 1
