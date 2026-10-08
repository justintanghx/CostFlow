"""Synthetic local Git/process regressions; no real remote or Windows executable."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psutil
import pytest

from scripts import cloud_dev


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "synthetic repo 空间"
    root.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args],
                                       stdin=subprocess.DEVNULL, timeout=5, text=True).strip()

    git("init", "-q")
    (root / ".gitattributes").write_text("*.txt text eol=crlf\n", encoding="utf-8")
    (root / "tracked.txt").write_bytes(b"synthetic\r\n")
    git("add", ".")
    git("-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
        "commit", "-qm", "Synthetic local source")
    return root, git, git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")


def test_real_source_crlf_spaces_and_unicode_remains_strict(repository, monkeypatch):
    root, _, commit, tree = repository
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    assert cloud_dev.check_source(commit, tree)["clean"] is True
    (root / "tracked.txt").write_bytes(b"changed\r\n")
    with pytest.raises(RuntimeError, match="clean checkout"):
        cloud_dev.check_source(commit, tree)


def test_real_untracked_temporary_file_cannot_be_ignored(repository, monkeypatch):
    root, _, commit, tree = repository
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    (root / "temporary.log").write_text("synthetic", encoding="utf-8")
    with pytest.raises(RuntimeError, match="clean checkout"):
        cloud_dev.check_source(commit, tree)


@pytest.mark.parametrize("args", [("rev-parse", "HEAD"), ("rev-parse", "HEAD^{tree}"),
                                  ("status", "--porcelain", "--untracked-files=all"),
                                  ("status", "--porcelain", "--untracked-files=normal"),
                                  ("status", "--porcelain"), ("rev-parse", "--show-toplevel"),
                                  ("rev-parse", "HEAD:tests/fixtures/inputs.zip"),
                                  ("ls-files", "--cached", "--others", "--exclude-standard", "-z")])
def test_every_source_git_call_closes_stdin_and_times_out(repository, monkeypatch, args):
    root = repository[0]
    real_run = subprocess.run

    def stalled(command, **kwargs):
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["timeout"] == 0.15
        assert stat.S_ISREG(os.fstat(kwargs["stdout"].fileno()).st_mode)
        assert stat.S_ISREG(os.fstat(kwargs["stderr"].fileno()).st_mode)
        return real_run([sys.executable, "-c", "import time; time.sleep(5)"], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", stalled)
    monkeypatch.setattr(cloud_dev, "GIT_PREFLIGHT_TIMEOUT", 0.15)
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="timed out"):
        cloud_dev.git_preflight(root, *args, phase="synthetic.timeout")
    assert time.monotonic() - started < 2


def test_descendant_inherited_output_does_not_extend_timeout(tmp_path, monkeypatch):
    child = tmp_path / "synthetic_child.py"
    child.write_text("import time\ntime.sleep(2)\n", encoding="utf-8")
    marker = tmp_path / "owned-child-pid"
    real_run = subprocess.run
    program = ("import pathlib, subprocess, sys, time; "
               "p=subprocess.Popen([sys.executable, sys.argv[1]]); "
               "pathlib.Path(sys.argv[2]).write_text(str(p.pid)); time.sleep(5)")

    def stalled(command, **kwargs):
        return real_run([sys.executable, "-c", program, str(child), str(marker)], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", stalled)
    monkeypatch.setattr(cloud_dev, "GIT_PREFLIGHT_TIMEOUT", 0.3)
    started = time.monotonic()
    try:
        with pytest.raises(RuntimeError, match="timed out"):
            cloud_dev.git_preflight(tmp_path, "status", phase="synthetic.descendant")
        assert time.monotonic() - started < 1.5
    finally:
        if marker.exists():
            pid = int(marker.read_text())
            deadline = time.monotonic() + 3
            while psutil.pid_exists(pid):
                process = psutil.Process(pid)
                if process.status() == psutil.STATUS_ZOMBIE:
                    break
                assert str(child) in process.cmdline()
                assert time.monotonic() < deadline
                time.sleep(0.02)


def test_crlf_output_and_windows_argument_are_not_rewritten(tmp_path, monkeypatch, capsys):
    windows_path = Path(r"C:\synthetic path\源代码")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    real_run = subprocess.run

    def echo(command, **kwargs):
        assert command[-3:] == [str(windows_path), "rev-parse", "HEAD"]
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert kwargs["env"]["GIT_NO_LAZY_FETCH"] == "1"
        assert kwargs["env"]["GIT_ALLOW_PROTOCOL"] == ""
        assert kwargs["env"]["GCM_INTERACTIVE"] == "never"
        assert "credential.helper=" in command and "core.fsmonitor=false" in command
        return real_run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'local\\r\\n')"], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", echo)
    assert cloud_dev.git_preflight(windows_path, "rev-parse", "HEAD", phase="synthetic.crlf") == "local\r\n"
    captured = capsys.readouterr()
    assert captured.out == "" and str(windows_path) not in captured.err
    assert all(set(json.loads(line)) == {"git_preflight", "state"} for line in captured.err.splitlines())


def test_git_errors_do_not_expose_child_output(tmp_path, monkeypatch, capsys):
    real_run = subprocess.run

    def failure(command, **kwargs):
        return real_run([sys.executable, "-c",
                         "import sys; print('synthetic-private', file=sys.stderr); sys.exit(1)"], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", failure)
    with pytest.raises(RuntimeError, match="preflight failed") as error:
        cloud_dev.git_preflight(tmp_path, "status", phase="synthetic.error")
    assert "synthetic-private" not in str(error.value) + capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="Synthetic shell remote-helper witness runs on Linux")
def test_missing_promisor_tree_can_fetch_but_preflight_forbids_it(repository, tmp_path, monkeypatch):
    root, git, commit, tree = repository
    marker = tmp_path / "synthetic-remote-called"
    helper = tmp_path / "git-remote-synthetic"
    helper.write_text("#!/bin/sh\nprintf invoked > '" + str(marker) + "'\nexit 1\n", encoding="utf-8")
    helper.chmod(0o700)
    git("config", "remote.origin.url", "synthetic::unused")
    git("config", "remote.origin.promisor", "true")
    git("config", "extensions.partialClone", "origin")
    # Remove only the known loose object created by this synthetic fixture.
    (root / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
    env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
           "GIT_ALLOW_PROTOCOL": "synthetic", "GIT_TERMINAL_PROMPT": "0"}
    env.pop("GIT_NO_LAZY_FETCH", None)
    native = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD^{tree}"], env=env,
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
    assert native.returncode != 0 and marker.exists()  # Local fake helper, no network.
    marker.unlink()
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    monkeypatch.setenv("PATH", env["PATH"])
    with pytest.raises(RuntimeError, match="preflight failed: source.tree"):
        cloud_dev.check_source(commit, tree)
    assert not marker.exists()


def test_preflight_output_cap_fails_closed(tmp_path, monkeypatch):
    real_run = subprocess.run

    def output(command, **kwargs):
        return real_run([sys.executable, "-c", "print('x' * 32)"], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", output)
    monkeypatch.setattr(cloud_dev, "GIT_PREFLIGHT_OUTPUT_LIMIT", 16)
    with pytest.raises(RuntimeError, match="output exceeds cap"):
        cloud_dev.git_preflight(tmp_path, "status", phase="synthetic.cap")


def test_nul_filename_output_is_preserved_exactly(tmp_path, monkeypatch):
    real_run = subprocess.run

    def output(command, **kwargs):
        return real_run([sys.executable, "-c",
                         "import sys; sys.stdout.buffer.write(b' spaced name\\n.txt\\x00')"], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", output)
    assert cloud_dev.git_preflight(tmp_path, "ls-files", "-z", phase="synthetic.names") == " spaced name\n.txt\0"


def test_source_status_whitespace_is_not_accepted_as_clean(monkeypatch):
    commit, tree = "a" * 40, "b" * 40

    def output(repository, *args, **kwargs):
        return " \r\n" if args[0] == "status" else (commit if args[-1] == "HEAD" else tree) + "\r\n"

    monkeypatch.setattr(cloud_dev, "git_preflight", output)
    with pytest.raises(RuntimeError, match="clean checkout"):
        cloud_dev.check_source(commit, tree)
