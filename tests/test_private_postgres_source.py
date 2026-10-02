"""Offline source, archive, process and CI boundary contracts; no downloads."""
import hashlib
import io
import json
import subprocess
import tarfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scripts import private_postgres_source as pg


def budget():
    return dict(GITHUB_ACTIONS="true", GITHUB_REPOSITORY="justintanghx/CostFlow",
                GITHUB_REF=pg.ACTIVATION_REF, GITHUB_RUN_ATTEMPT="1", REVIEWED_PLAN="GitHubFree",
                REVIEWED_ZERO_USD_STOP_USAGE="true", MAX_INCREMENTAL_USD="0",
                BUDGET_REVIEW_UTC="2026-10-02T15:00:00Z", FREE_MINUTES_REMAINING="60",
                FREE_STORAGE_MIB_REMAINING="2")


def test_budget_accepts_only_reviewed_headroom():
    result = pg.ci_budget(budget(), datetime(2026, 10, 2, 15, 30, tzinfo=UTC))
    assert result["max_incremental_usd"] == 0 and not result["live_billing_api_queried"]


@pytest.mark.parametrize("key,value", [
    ("GITHUB_REPOSITORY", "another/repo"), ("GITHUB_REF", "refs/heads/main"),
    ("GITHUB_RUN_ATTEMPT", "2"), ("REVIEWED_PLAN", "paid"),
    ("REVIEWED_ZERO_USD_STOP_USAGE", "false"), ("MAX_INCREMENTAL_USD", "1"),
    ("BUDGET_REVIEW_UTC", "2026-10-02T13:00:00Z"),
    ("BUDGET_REVIEW_UTC", "2026-10-02T16:00:00Z"),
    ("BUDGET_REVIEW_UTC", "2026-10-02T15:00:00"),
    ("FREE_MINUTES_REMAINING", "59"), ("FREE_STORAGE_MIB_REMAINING", "1"),
])
def test_budget_fails_closed(key, value):
    env = budget()
    env[key] = value
    with pytest.raises(pg.Blocked):
        pg.ci_budget(env, datetime(2026, 10, 2, 15, 30, tzinfo=UTC))


def archive_bytes(extra=None):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:bz2") as archive:
        for name in ("configure", "contrib/pgcrypto/Makefile"):
            row = tarfile.TarInfo("postgresql-15.8/" + name)
            row.size, row.mode, row.mtime = 4, 0o755, 1234567890
            archive.addfile(row, io.BytesIO(b"test"))
        if extra is not None:
            archive.addfile(extra, io.BytesIO(b"x" * extra.size) if extra.isfile() else None)
    return output.getvalue()


@pytest.mark.parametrize("kind", ["escape", "absolute", "symlink", "hardlink", "duplicate", "dot"])
def test_archive_rejects_before_extract(kind, tmp_path, monkeypatch):
    names = {"escape": "postgresql-15.8/../../escape", "absolute": "/escape",
             "duplicate": "postgresql-15.8/configure", "dot": "postgresql-15.8/./file"}
    row = tarfile.TarInfo(names.get(kind, "postgresql-15.8/link"))
    if kind in ("symlink", "hardlink"):
        row.type = tarfile.SYMTYPE if kind == "symlink" else tarfile.LNKTYPE
        row.linkname = "/outside"
    data = archive_bytes(row)
    source = tmp_path / "source.tar.bz2"
    source.write_bytes(data)
    monkeypatch.setattr(pg, "SHA256", hashlib.sha256(data).hexdigest())
    task = tmp_path / "task"
    task.mkdir()
    with pytest.raises(pg.Blocked):
        pg.extract(source, task)
    assert list(task.iterdir()) == []


def test_extract_checks_digest_and_preserves_release_mtime(tmp_path, monkeypatch):
    data = archive_bytes()
    source = tmp_path / "source.tar.bz2"
    source.write_bytes(data)
    task = tmp_path / "task"
    task.mkdir()
    with pytest.raises(pg.Blocked, match="sha256"):
        pg.extract(source, task)
    monkeypatch.setattr(pg, "SHA256", hashlib.sha256(data).hexdigest())
    result = pg.extract(source, task)
    assert (result / "configure").stat().st_mtime == 1234567890
    assert (result / "configure").stat().st_mode & 0o777 == 0o700


def test_fresh_path_rejects_existing_source_and_symlink(tmp_path):
    assert pg.fresh_path(tmp_path / "fresh") == tmp_path / "fresh"
    with pytest.raises(pg.Blocked):
        pg.fresh_path(tmp_path)
    with pytest.raises(pg.Blocked):
        pg.fresh_path(pg.ROOT / "invented-task")
    (tmp_path / "link").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(pg.Blocked, match="symlink"):
        pg.fresh_path(tmp_path / "link" / "child")


def test_command_argv_is_literal_and_drops_caller_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("PGHOST", "production.invalid")
    monkeypatch.setenv("LD_PRELOAD", "unapproved.so")
    cmd = pg.Commands(tmp_path, {})
    text = cmd.run("literal", ["/usr/bin/python3", "-c",
        "import os,sys,json; print(json.dumps([sys.argv[1:],sorted(os.environ)]))",
        "$(touch should-not-exist)", "; echo injected"])
    argv, env = json.loads(text)
    assert argv == ["$(touch should-not-exist)", "; echo injected"]
    assert "PGHOST" not in env and "LD_PRELOAD" not in env
    assert not (tmp_path / "should-not-exist").exists()


def test_command_timeout_terminates_own_process_group(tmp_path):
    pidfile = tmp_path / "child.pid"
    cmd = pg.Commands(tmp_path, {})
    with pytest.raises(pg.Blocked, match="timeout"):
        cmd.run("bounded", ["/usr/bin/python3", "-c",
            "import os,time,pathlib; pathlib.Path('child.pid').write_text(str(os.getpid())); time.sleep(30)"],
            timeout=0.3)
    pid = int(pidfile.read_text())
    assert not Path("/proc", str(pid)).exists()


def test_cleanup_requires_owner_and_does_not_follow_external_symlinks(tmp_path):
    task = tmp_path / "owned"
    task.mkdir()
    (task / ".owner").write_text("nonce")
    keep = tmp_path / "keep"
    keep.write_text("preserve")
    (task / "external").symlink_to(keep)
    (task / "dir").mkdir()
    (task / "dir" / "data").write_text("synthetic")
    with pytest.raises(pg.Blocked, match="owner"):
        pg.cleanup_owned(task, "wrong")
    result = pg.cleanup_owned(task, "nonce")
    assert result["complete"] and not task.exists() and keep.read_text() == "preserve"
    assert len(result["literal_deletion_manifest_sha256"]) == 64


def test_source_pins_and_dirty_checkout_fail_closed(monkeypatch):
    with pytest.raises(pg.Blocked, match="pin"):
        pg.source_identity("main", "a" * 40)
    monkeypatch.chdir(pg.ROOT)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: " M changed\n")
    with pytest.raises(pg.Blocked, match="dirty"):
        pg.source_identity("a" * 40, "b" * 40)


def test_workflow_stays_inactive_and_single_bounded_job():
    import yaml
    # BaseLoader deliberately preserves YAML's `on` and scalar expressions.
    doc = yaml.load((pg.ROOT / ".github/workflows/private-postgres-source.yml").read_text(), Loader=yaml.BaseLoader)
    assert list(doc["on"]) == ["push"]
    assert doc["on"]["push"]["branches"] == [pg.ACTIVATION_REF.removeprefix("refs/heads/")]
    assert doc["on"]["push"]["paths"] == [".github/workflows/private-postgres-source.yml"]
    assert list(doc["jobs"]) == ["reconstruct"]
    job = doc["jobs"]["reconstruct"]
    assert job["if"].startswith("false &&") and "github.event.created == true" in job["if"]
    assert "github.run_attempt == 1" in job["if"] and "0000000000000000000000000000000000000000" in job["if"]
    assert job["timeout-minutes"] == "30" and job["runs-on"] == "ubuntu-24.04"
    assert not job["env"]["FROZEN_SOURCE_SHA"] and not job["env"]["BUDGET_REVIEW_UTC"]
    assert job["env"]["MAX_INCREMENTAL_USD"] == "0"
    uses = [step["uses"] for step in job["steps"] if "uses" in step]
    assert len(uses) == 2 and all(len(action.split("@")[-1]) == 40 for action in uses)
    upload = job["steps"][-1]["with"]
    assert upload["retention-days"] == "1" and upload["path"].endswith(".json")
    text = (pg.ROOT / ".github/workflows/private-postgres-source.yml").read_text()
    assert "2 * 1024**2" in text and "persist-credentials: false" in text
    assert "set-safe-directory: false" in text
    assert "sudo" not in text and "docker" not in text and "actions/cache" not in text
