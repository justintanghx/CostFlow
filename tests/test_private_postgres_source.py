"""Offline source, archive, process and CI boundary contracts; no downloads."""
import hashlib
import io
import json
import os
import signal
import socket
import subprocess
import sys
import tarfile
import time
from argparse import Namespace
from datetime import UTC, datetime
from pathlib import Path
from textwrap import dedent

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


def isolated(body, tmp_path, interpreter=sys.executable):
    # Fresh stdlib-only process avoids pytest's Qt/BLAS background threads.
    code = "import sys;sys.path.insert(0,sys.argv[1]);\n" + dedent(body)
    subprocess.run([interpreter, "-I", "-B", "-c", code, str(pg.ROOT), str(tmp_path)],
                   env=pg.clean_env(), check=True, timeout=20, capture_output=True)


def test_actual_signal_during_spawn_registration_stops_registered_child(tmp_path):
    isolated("""
        import os,signal,subprocess
        from pathlib import Path
        from scripts import private_postgres_source as pg
        assert len(list(Path('/proc/self/task').iterdir())) == 1
        cmd = pg.Commands(Path(sys.argv[2]), {})
        popen, launched = subprocess.Popen, []
        def interrupt_before_return(*args, **kwargs):
            proc = popen(*args, **kwargs)
            launched.append(proc)
            os.kill(os.getpid(), signal.SIGTERM)
            assert signal.SIGTERM in signal.sigpending()
            return proc
        subprocess.Popen = interrupt_before_return
        try:
            with pg.bounded_execution():
                cmd.run('registration', ['/usr/bin/python3','-c','import time;time.sleep(30)'])
        except pg.Blocked:
            pass
        else:
            raise AssertionError('signal did not interrupt')
        cmd.cleanup_processes()
        assert launched and cmd.processes[0][0] is launched[0]
        assert launched[0].returncode is not None and cmd.group_absent(launched[0].pid)
        assert not Path('/proc',str(launched[0].pid)).exists()
    """, tmp_path)


def test_registration_exception_terminates_known_child_but_retains_uncertainty(tmp_path, monkeypatch):
    cmd = pg.Commands(tmp_path, {})
    launched = []
    popen = subprocess.Popen

    def capture(*args, **kwargs):
        proc = popen(*args, **kwargs)
        launched.append(proc)
        return proc

    def broken_register(*args):
        raise RuntimeError("synthetic registration failure")

    monkeypatch.setattr(subprocess, "Popen", capture)
    monkeypatch.setattr(cmd, "_register", broken_register)
    with pytest.raises(pg.Blocked):
        cmd.run("registration", ["/usr/bin/python3", "-c", "import time; time.sleep(30)"])
    assert launched[0].returncode is not None and cmd.group_absent(launched[0].pid)
    with pytest.raises(pg.Blocked, match="absence_unproven"):
        cmd.cleanup_processes()


def foreground_fixture(tmp_path, pid_delay, listen_delay, ready_delay=0):
    task = tmp_path / "owned"
    task.mkdir()
    (task / ".owner").write_text("nonce")
    data = task / "data"
    data.mkdir()
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    code = ("import os,time,pathlib,socket,sys,signal; signal.signal(signal.SIGINT,lambda *a:sys.exit(0)); time.sleep(float(sys.argv[3])); "
            "p=pathlib.Path(sys.argv[1],'postmaster.pid'); p.write_text(''); time.sleep(0.02); "
            "p.write_text(str(os.getpid())+'\\n'+'synthetic\\n'*6+'starting\\n'); "
            "time.sleep(float(sys.argv[4])); s=socket.socket(); s.bind(('127.0.0.1',int(sys.argv[2]))); "
            "s.listen(); time.sleep(float(sys.argv[5])); "
            "p.write_text(str(os.getpid())+'\\n'+'synthetic\\n'*6+'ready\\n'); time.sleep(30)")
    cmd = pg.Commands(task, {})
    with (task / "foreground.log").open("wb") as output:
        proc = cmd.spawn("postgres_foreground", ["/usr/bin/python3", "-c", code,
            str(data), str(port), str(pid_delay), str(listen_delay), str(ready_delay)], output=output)
    return cmd, proc, data, port


@pytest.mark.parametrize("pid_delay,listen_delay", [(0.5, 0), (0, 0.5)])
def test_startup_cancellation_before_pidfile_or_delayed_listener_is_safe(tmp_path, pid_delay, listen_delay):
    cmd, proc, data, port = foreground_fixture(tmp_path, pid_delay, listen_delay)
    try:
        with pg.bounded_execution(), pytest.raises(pg.Blocked, match="deadline"):
            signal.setitimer(signal.ITIMER_REAL, 0.15)
            pg.wait_postgres(cmd, proc, Path("/usr/bin/python3"), data, port)
    finally:
        cmd.cleanup_processes()
    assert proc.returncode is not None and not Path("/proc", str(proc.pid)).exists()
    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", port)) == pg.errno.ECONNREFUSED
    pg.cleanup_owned(cmd.task, "nonce")
    assert not cmd.task.exists()


def test_readiness_waits_for_actual_delayed_listener(tmp_path):
    cmd, proc, data, port = foreground_fixture(tmp_path, 0, 0.2)
    try:
        created = pg.wait_postgres(cmd, proc, Path("/usr/bin/python3"), data, port)
        assert created == cmd.birth[proc.pid]
        assert pg.owned_listeners(proc.pid) == [("127.0.0.1", port)]
    finally:
        cmd.cleanup_processes()
    pg.cleanup_owned(cmd.task, "nonce")


def test_listener_before_database_ready_does_not_complete_readiness(tmp_path):
    cmd, proc, data, port = foreground_fixture(tmp_path, 0, 0, ready_delay=0.5)
    try:
        with pytest.raises(pg.Blocked, match="startup_timeout"):
            pg.wait_postgres(cmd, proc, Path("/usr/bin/python3"), data, port, timeout=0.2)
        assert pg.owned_listeners(proc.pid) == [("127.0.0.1", port)]
        assert (data / "postmaster.pid").read_text().splitlines()[7] == "starting"
        assert pg.wait_postgres(cmd, proc, Path("/usr/bin/python3"), data, port) == cmd.birth[proc.pid]
    finally:
        cmd.cleanup_processes()
    pg.cleanup_owned(cmd.task, "nonce")


def test_owned_worker_in_separate_session_is_stopped_and_proven_absent(tmp_path):
    isolated("""
        import os,subprocess,threading,time
        from pathlib import Path
        from scripts import private_postgres_source as pg
        task = Path(sys.argv[2])
        cmd = pg.Commands(task,{})
        with (task/'server.log').open('wb') as output:
            proc = cmd.spawn('postgres_foreground',['/usr/bin/python3','-c',
                "import signal,sys,time,pathlib;signal.signal(signal.SIGINT,lambda *a:sys.exit(0));pathlib.Path('server-ready').write_text('synthetic');time.sleep(30)"],output=output)
        worker = subprocess.Popen(['/usr/bin/python3','-c',
            "import pathlib,time;pathlib.Path('worker-ready').write_text('synthetic');time.sleep(30)"],
            cwd=task,env=pg.clean_env(),start_new_session=True)
        reaper = threading.Thread(target=worker.wait)
        try:
            deadline = time.monotonic()+2
            while not ((task/'server-ready').exists() and (task/'worker-ready').exists()) and time.monotonic()<deadline:
                time.sleep(.01)
            assert (task/'server-ready').exists() and (task/'worker-ready').exists()
            assert os.getsid(worker.pid)==worker.pid and worker.pid!=os.getsid(proc.pid)
            reaper.start()
            cmd.cleanup_processes()
            reaper.join(timeout=2)
            assert not reaper.is_alive() and worker.returncode is not None
            assert worker.pid in cmd.descendants
            assert cmd.receipt['owned_detached_processes_absent']
            assert not Path('/proc',str(worker.pid)).exists()
        finally:
            if worker.poll() is None: worker.kill()
            worker.wait(timeout=5)
            if reaper.ident is not None: reaper.join(timeout=2)
            if proc.poll() is None: cmd.stop(proc,'postgres_foreground')
    """, tmp_path, interpreter="/usr/bin/python3")


def test_abnormal_foreground_exit_preserves_cleanup_uncertainty(tmp_path):
    cmd = pg.Commands(tmp_path, {})
    with (tmp_path / "server.log").open("wb") as output:
        proc = cmd.spawn("postgres_foreground", ["/usr/bin/python3", "-c", "raise SystemExit(9)"], output=output)
    proc.wait(timeout=5)
    with pytest.raises(pg.Blocked, match="absence_unproven"):
        cmd.cleanup_processes()
    assert cmd.cleanup_failed and proc.returncode == 9
    assert (tmp_path / "server.log").exists()


def test_pidfd_identity_mismatch_refuses_to_signal(tmp_path):
    isolated("""
        import signal
        from pathlib import Path
        from scripts import private_postgres_source as pg
        cmd = pg.Commands(Path(sys.argv[2]),{})
        with (cmd.task/'child.log').open('wb') as output:
            proc = cmd.spawn('child',['/usr/bin/python3','-c','import time;time.sleep(30)'],output=output)
        try:
            try: cmd.signal_owned_pid(proc.pid,'wrong-start-ticks',signal.SIGTERM)
            except pg.Blocked as e: assert str(e)=='cleanup:descendant_pid_reused'
            else: raise AssertionError('identity mismatch signaled')
            assert proc.poll() is None
        finally: cmd.cleanup_processes()
    """, tmp_path, interpreter="/usr/bin/python3")


def test_missing_pidfd_capability_fails_closed(monkeypatch):
    monkeypatch.delattr(pg.os, "pidfd_open", raising=False)
    with pytest.raises(pg.Blocked, match="pidfd_unavailable"):
        pg.Commands.signal_owned_pid(123, "synthetic", signal.SIGTERM)


def test_cleanup_wait_is_clamped_to_deadline_and_files_are_retained(tmp_path):
    cmd = pg.Commands(tmp_path, {})
    with (tmp_path / "child.log").open("wb") as output:
        proc = cmd.spawn("child", ["/usr/bin/python3", "-c",
            "import signal,pathlib,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);pathlib.Path('ready').write_text('synthetic');time.sleep(30)"],
            output=output)
    deadline = time.monotonic() + 2
    while not (tmp_path / "ready").exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert (tmp_path / "ready").exists()
    cmd.deadline = time.monotonic() + 0.1
    started = time.monotonic()
    try:
        with pytest.raises(pg.Blocked, match="deadline"):
            cmd.stop(proc, "child")
        assert time.monotonic() - started < 1 and cmd.cleanup_failed
        assert (tmp_path / "ready").exists()
    finally:
        proc.wait(timeout=5)
    assert not Path("/proc", str(proc.pid)).exists()


def test_expired_deletion_deadline_preserves_all_files(tmp_path):
    task = tmp_path / "owned"
    task.mkdir()
    (task / ".owner").write_text("nonce")
    (task / "synthetic").write_text("preserve")
    with pytest.raises(pg.Blocked, match="deadline"):
        pg.cleanup_owned(task, "nonce", deadline=time.monotonic() - 1)
    assert (task / "synthetic").read_text() == "preserve"
    pg.cleanup_owned(task, "nonce")


def test_cleanup_failure_preserves_files_without_pidfile(tmp_path, monkeypatch):
    launched = []
    monkeypatch.setattr(pg, "source_identity", lambda *args: {"commit": "a" * 40, "tree": "b" * 40})
    monkeypatch.setattr(pg.os, "geteuid", lambda: 1000)
    # This contract substitutes only capability preflight; the denial occurs
    # after a real owned launch and must prevent every file deletion.
    monkeypatch.setattr(pg.os, "pidfd_open", lambda *a: None, raising=False)
    monkeypatch.setattr(pg.signal, "pidfd_send_signal", lambda *a: None, raising=False)
    original_iterdir = Path.iterdir
    monkeypatch.setattr(Path, "iterdir", lambda self: iter([Path("1")])
        if str(self) == "/proc/self/task" else original_iterdir(self))

    def fail_after_launch(cmd):
        with (cmd.task / "foreground.log").open("wb") as output:
            proc = cmd.spawn("postgres_foreground", ["/usr/bin/python3", "-c", "import time; time.sleep(30)"], output=output)
        launched.append(proc)
        def cannot_stop(*args):
            raise PermissionError("synthetic cleanup denial")
        cmd.stop = cannot_stop
        cmd.stop_descendants = cannot_stop
        raise pg.Blocked("synthetic:startup_cancel")

    monkeypatch.setattr(pg, "prerequisites", fail_after_launch)
    args = Namespace(source_commit="a" * 40, source_tree="b" * 40,
        task_root=tmp_path / "owned", receipt=tmp_path / "receipt.json", ci_budget_check=False,
        download_official=False)
    try:
        receipt = pg.execute(args)
        assert receipt["status"] == "cleanup_incomplete"
        assert receipt["cleanup"]["owned_files_preserved"] and not receipt["cleanup"]["complete"]
        assert args.task_root.is_dir() and not (args.task_root / "data/postmaster.pid").exists()
        assert "owned_processes_absent" not in receipt
    finally:
        for proc in launched:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
    pg.cleanup_owned(args.task_root, (args.task_root / ".owner").read_text())


def test_limits_are_bounded_and_restored_in_isolated_process(tmp_path):
    cmd = pg.Commands(tmp_path, {})
    output = cmd.run("limits", [sys.executable, "-B", "-c",
        "import sys,json;sys.path.insert(0,sys.argv[1]);from scripts.private_postgres_source import bounded_resources;"
        "import resource,os; old=(resource.getrlimit(resource.RLIMIT_AS),os.sched_getaffinity(0));"
        "\nwith bounded_resources() as x: print(json.dumps(x))"
        "\nassert old==(resource.getrlimit(resource.RLIMIT_AS),os.sched_getaffinity(0))", str(pg.ROOT)])
    limits = json.loads(output)
    assert limits["per_process_address_space_bytes"] <= 2 * 1024**3
    assert limits["per_process_cpu_seconds"] <= pg.BUILD_SECONDS
    assert limits["core_dump_bytes"] == 0 and limits["cpu_affinity_count"] <= 2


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
