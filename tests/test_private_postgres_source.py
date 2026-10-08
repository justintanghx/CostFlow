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

if sys.platform != "linux":
    pytest.skip("private source PostgreSQL owner requires Linux pidfds and rlimits", allow_module_level=True)

from scripts import private_postgres_source as pg  # noqa: E402 -- Linux-only owner APIs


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
    code = ("import os,time,pathlib,socket,sys,signal; signal.signal(signal.SIGINT,lambda *a:sys.exit(0)); pathlib.Path(sys.argv[1],'signal.ready').write_text('ready'); time.sleep(float(sys.argv[3])); "
            "p=pathlib.Path(sys.argv[1],'postmaster.pid'); p.write_text(''); time.sleep(0.02); "
            "p.write_text(str(os.getpid())+'\\n'+'synthetic\\n'*6+'starting\\n'); "
            "time.sleep(float(sys.argv[4])); s=socket.socket(); s.bind(('127.0.0.1',int(sys.argv[2]))); "
            "s.listen(); time.sleep(float(sys.argv[5])); "
            "p.write_text(str(os.getpid())+'\\n'+'synthetic\\n'*6+'ready\\n'); time.sleep(30)")
    cmd = pg.Commands(task, {})
    with (task / "foreground.log").open("wb") as output:
        proc = cmd.spawn("postgres_foreground", ["/usr/bin/python3", "-c", code,
            str(data), str(port), str(pid_delay), str(listen_delay), str(ready_delay)], output=output)
    ready_deadline = time.monotonic() + 5
    while not (data / "signal.ready").is_file():
        if proc.poll() is not None or time.monotonic() >= ready_deadline:
            cmd.cleanup_processes()
            raise AssertionError("synthetic signal handler did not become ready")
        time.sleep(0.01)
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


@pytest.mark.parametrize("ref", ["refs/heads/main", "refs/heads/cloud/X", "refs/heads/cloud/", "*"])
def test_reusable_budget_requires_explicit_cloud_ref(ref):
    with pytest.raises(pg.Blocked, match="reviewed_cloud_ref"):
        pg.ci_budget(budget(), datetime(2026, 10, 2, 15, 30, tzinfo=UTC), expected_ref=ref)


def test_reusable_budget_does_not_derive_branch_from_environment():
    env = budget()
    env["GITHUB_REF"] = "refs/heads/cloud/coordinated-qualified-example"
    with pytest.raises(pg.Blocked, match="single_activation_attempt"):
        pg.ci_budget(env, datetime(2026, 10, 2, 15, 30, tzinfo=UTC))
    assert pg.ci_budget(env, datetime(2026, 10, 2, 15, 30, tzinfo=UTC),
        expected_ref=env["GITHUB_REF"])["approved_ci_ref"] == env["GITHUB_REF"]


def fake_endpoint(tmp_path, monkeypatch):
    proc = Namespace(pid=12345, poll=lambda: None)
    cmd = Namespace(task=tmp_path, birth={proc.pid: "42"})
    endpoint = pg.PostgresEndpoint("127.0.0.1", 42424, tmp_path / "private socket", tmp_path / "prefix",
        proc.pid, {"commit": "a" * 40}, "loopback-scram", work_deadline=time.monotonic() + 30,
        cleanup_deadline=time.monotonic() + 150, proc_start_ticks="42", _commands=cmd, _proc=proc)
    monkeypatch.setattr(pg, "process_identity", lambda *a: "42")
    monkeypatch.setattr(pg, "owned_listeners", lambda *a: [("127.0.0.1", 42424)])
    return endpoint


def test_endpoint_snapshot_has_ownership_deadlines_without_dsn(tmp_path, monkeypatch):
    endpoint = fake_endpoint(tmp_path, monkeypatch)
    snapshot = endpoint.as_dict()
    assert snapshot["ownership"]["proc_start_ticks"] == "42"
    assert snapshot["ownership"]["listeners"] == [["127.0.0.1", 42424]]
    assert snapshot["cleanup_deadline"] > snapshot["work_deadline"]
    assert "dsn" not in json.dumps(snapshot) and "password" not in json.dumps(snapshot)
    from urllib.parse import parse_qs, urlparse
    assert parse_qs(urlparse(endpoint.admin_dsn).query)["host"] == [str(endpoint.socket_dir)]


@pytest.mark.parametrize("fault", ["exited", "reused", "external_listener", "deadline"])
def test_live_endpoint_verification_fails_closed(tmp_path, monkeypatch, fault):
    endpoint = fake_endpoint(tmp_path, monkeypatch)
    if fault == "exited":
        endpoint._proc.poll = lambda: 1
    elif fault == "reused":
        monkeypatch.setattr(pg, "process_identity", lambda *a: "43")
    elif fault == "external_listener":
        monkeypatch.setattr(pg, "owned_listeners", lambda *a: [("0.0.0.0", 42424)])
    else:
        monkeypatch.setattr(pg.time, "monotonic", lambda: endpoint.work_deadline + 1)
    with pytest.raises(pg.Blocked):
        endpoint.verify_live()


@pytest.mark.parametrize("control,code", [
    (b"", "parent_eof"), (b"x" * 257, "control_size"),
    (b"{}\n", "invalid_control"), (b'{"command":"stop","sql":"secret"}\n', "invalid_control"),
    (b"\xff\n", "invalid_control"), (b'{"command":"verify"}\n' * 128, "control_count"),
])
def test_supervisor_bad_control_closes_lease_without_stopped_claim(tmp_path, monkeypatch, control, code):
    from contextlib import contextmanager
    events = []
    endpoint = fake_endpoint(tmp_path, monkeypatch)
    @contextmanager
    def lease(*a, **kw):
        events.append("entered")
        try:
            yield endpoint
        finally:
            events.append("closed")
    monkeypatch.setattr(pg, "owned_source_postgres", lease)
    output = io.StringIO()
    with pytest.raises(pg.Blocked, match=code):
        pg.serve(Namespace(host_auth="loopback-scram", receipt=tmp_path / "receipt"),
                 input_stream=io.BytesIO(control), output_stream=output)
    assert events == ["entered", "closed"]
    rows = [json.loads(line) for line in output.getvalue().splitlines()]
    assert rows[0]["status"] == "ready" and all(row["status"] != "stopped" for row in rows)
    assert len(output.getvalue().splitlines()[0].encode()) <= 4096


def test_supervisor_verify_then_stop_requires_successful_cleanup(tmp_path, monkeypatch):
    from contextlib import contextmanager
    endpoint = fake_endpoint(tmp_path, monkeypatch)
    events = []
    @contextmanager
    def lease(*a, **kw):
        yield endpoint
        events.append("cleanup_complete")
    monkeypatch.setattr(pg, "owned_source_postgres", lease)
    output = io.StringIO()
    assert pg.serve(Namespace(host_auth="loopback-scram", receipt=tmp_path / "receipt"),
        input_stream=io.BytesIO(b'{"command":"verify"}\n{"command":"stop"}\n'), output_stream=output) == 0
    assert events == ["cleanup_complete"]
    assert [json.loads(line)["status"] for line in output.getvalue().splitlines()] == ["ready", "verified", "stopped"]
    @contextmanager
    def failed_cleanup(*a, **kw):
        yield endpoint
        raise pg.Blocked("cleanup:owned_resources_unproven")
    monkeypatch.setattr(pg, "owned_source_postgres", failed_cleanup)
    output = io.StringIO()
    with pytest.raises(pg.Blocked, match="cleanup"):
        pg.serve(Namespace(host_auth="loopback-scram", receipt=tmp_path / "receipt"),
                 input_stream=io.BytesIO(b'{"command":"stop"}\n'), output_stream=output)
    assert len(output.getvalue().splitlines()) == 1


def test_empty_runtime_scram_profile_and_caller_shutdown_order(tmp_path, monkeypatch):
    """Offline command/profile contract; no real PostgreSQL is started here."""
    events, queries = [], []
    prefix = tmp_path / "prefix"
    receipt = {"source": {"commit": "a" * 40}}
    proc = Namespace(pid=12345)
    class FakeCommands:
        task = tmp_path
        work_deadline = time.monotonic() + 30
        deadline = time.monotonic() + 150
        def run(self, stage, args, **kw):
            if stage == "server_binary_version":
                return "postgres (PostgreSQL) 15.8"
            if stage == "initdb":
                assert "--auth-host=reject" in args and "--auth-local=trust" in args
                data = tmp_path / "data"
                data.mkdir()
                (data / "pg_hba.conf").write_text("host all all 127.0.0.1/32 reject\n")
            if stage == "fresh_database_identity":
                queries.append(kw["input_text"])
                return "150008\ncostflow_shadow|postgres\n0\n0"
            return ""
        def spawn(self, *a, **kw):
            events.append("start")
            return proc
        def stop(self, *a):
            events.append("stop_pg")
    class FakeSocket:
        count = 0
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass
        def bind(self, *a):
            pass
        def getsockname(self):
            return "127.0.0.1", 42424
        def settimeout(self, *a):
            pass
        def connect_ex(self, *a):
            FakeSocket.count += 1
            return 0 if FakeSocket.count == 1 else pg.errno.ECONNREFUSED
    monkeypatch.setattr(pg.socket, "socket", FakeSocket)
    monkeypatch.setattr(pg, "wait_postgres", lambda *a: "42")
    with pg.running_postgres(FakeCommands(), prefix, receipt, host_auth="loopback-scram") as endpoint:
        assert endpoint.database == "costflow_shadow" and receipt["fresh_database_verified"]
        assert "max_connections=16" in (tmp_path / "data/postgresql.conf").read_text()
        assert (tmp_path / "data/pg_hba.conf").read_text().splitlines() == [
            "host costflow_shadow all 127.0.0.1/32 scram-sha-256", "host all all 127.0.0.1/32 reject"]
        assert queries and all("create " not in sql.lower() and "alter " not in sql.lower() for sql in queries)
        events.append("caller_stops_providers")
    assert events == ["start", "caller_stops_providers", "stop_pg"] and receipt["postgres_stopped"]


def test_lease_rejects_short_cleanup_reserve_before_provisioning(tmp_path):
    with pytest.raises(pg.Blocked, match="lease_cleanup_reserve"):
        with pg.owned_source_postgres(Namespace(cleanup_reserve_seconds=30)):
            pytest.fail("lease opened")


def test_source_lease_consumer_failure_preserves_code_and_cleans_literal_files(tmp_path, monkeypatch):
    from contextlib import nullcontext
    monkeypatch.setattr(pg, "source_identity", lambda *a: {"commit": "a" * 40, "tree": "b" * 40})
    monkeypatch.setattr(pg.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(pg.os, "pidfd_open", lambda *a: None, raising=False)
    monkeypatch.setattr(pg.signal, "pidfd_send_signal", lambda *a: None, raising=False)
    original_iterdir = Path.iterdir
    monkeypatch.setattr(Path, "iterdir", lambda self: iter([Path("1")])
        if str(self) == "/proc/self/task" else original_iterdir(self))
    monkeypatch.setattr(pg, "bounded_execution", lambda *a: nullcontext())
    monkeypatch.setattr(pg, "bounded_resources", lambda: nullcontext({}))
    monkeypatch.setattr(pg, "prerequisites", lambda *a: {})
    monkeypatch.setattr(pg, "download", lambda path: path.write_bytes(b"offline"))
    def fake_extract(archive, task):
        source = task / "source"
        (source / "contrib/pgcrypto").mkdir(parents=True)
        return source
    monkeypatch.setattr(pg, "extract", fake_extract)
    def fake_run(self, stage, *a, **kw):
        if stage == "install_private":
            binary = self.task / "prefix/bin"
            binary.mkdir(parents=True)
            for name in ("postgres", "initdb", "pg_ctl", "psql"):
                (binary / name).write_text("offline placeholder")
        return ""
    monkeypatch.setattr(pg.Commands, "run", fake_run)
    monkeypatch.setattr(pg.Commands, "cleanup_processes", lambda self: self.receipt.update(owned_processes_absent=True))
    args = Namespace(source_commit="a" * 40, source_tree="b" * 40,
        task_root=tmp_path / "owned", receipt=tmp_path / "receipt.json", ci_budget_check=False,
        download_official=True, cleanup_reserve_seconds=120, absolute_deadline=time.monotonic() + 240)
    receipt = {}
    with pytest.raises(pg.Blocked, match="caller:provider_failure"):
        with pg.provisioned_source(args, receipt) as (commands, prefix):
            assert commands.deadline == args.absolute_deadline
            assert commands.work_deadline == args.absolute_deadline - 120
            assert prefix == args.task_root / "prefix"
            raise pg.Blocked("caller:provider_failure")
    saved = json.loads(args.receipt.read_text())
    assert saved["status"] == "failed" and saved["error_code"] == "caller:provider_failure"
    assert saved["cleanup"]["complete"] and saved["cleanup"]["task_absent"]
    assert not args.task_root.exists() and not saved["auth_integration_qualified"]


def test_nested_timer_restoration_subtracts_elapsed_time(tmp_path):
    isolated("""
        import signal,time
        from scripts import private_postgres_source as pg
        previous=signal.getsignal(signal.SIGALRM)
        signal.setitimer(signal.ITIMER_REAL,5)
        with pg.bounded_execution(time.monotonic()+10):
            assert 0 < signal.getitimer(signal.ITIMER_REAL)[0] <= 5
            time.sleep(.15)
        remaining=signal.getitimer(signal.ITIMER_REAL)[0]
        signal.setitimer(signal.ITIMER_REAL,0)
        assert 0 < remaining < 4.9
        assert signal.getsignal(signal.SIGALRM)==previous
    """, tmp_path)


@pytest.mark.parametrize("outer_seconds", [0, 5])
def test_pending_source_alarm_does_not_reach_restored_outer_handler(tmp_path, outer_seconds):
    isolated(f"""
        import signal,time
        from scripts import private_postgres_source as pg
        signal.signal(signal.SIGALRM,signal.SIG_DFL)
        signal.setitimer(signal.ITIMER_REAL,{outer_seconds})
        # Matches cancellation remaining masked across final cleanup/restoration.
        with pg.defer_cancellation():
            with pg.bounded_execution(time.monotonic()+.05):
                time.sleep(.1)
        remaining=signal.getitimer(signal.ITIMER_REAL)[0]
        signal.setitimer(signal.ITIMER_REAL,0)
        assert signal.getsignal(signal.SIGALRM)==signal.SIG_DFL
        assert (remaining==0) if {outer_seconds}==0 else (0 < remaining < 4.95)
        assert signal.SIGALRM not in signal.sigpending()
    """, tmp_path)


def test_reserved_cleanup_crosses_work_alarm_without_contradictory_receipt(tmp_path):
    isolated("""
        import json,os,signal,sys,time
        from pathlib import Path
        from argparse import Namespace
        from contextlib import nullcontext
        from unittest.mock import patch
        from scripts import private_postgres_source as pg
        root=Path(sys.argv[2]); original_bound=pg.bounded_execution
        def run(self,stage,*a,**kw):
            if stage=='install_private':
                binary=self.task/'prefix/bin';binary.mkdir(parents=True)
                for name in ('postgres','initdb','pg_ctl','psql'):
                    (binary/name).write_text('offline placeholder')
            return ''
        def extract(archive,task):
            source=task/'source';(source/'contrib/pgcrypto').mkdir(parents=True)
            return source
        def cleanup(self):
            assert signal.getitimer(signal.ITIMER_REAL)[0]==0
            time.sleep(.1)
            self.receipt['owned_processes_absent']=True
        args=Namespace(source_commit='a'*40,source_tree='b'*40,task_root=root/'owned',
            receipt=root/'receipt.json',ci_budget_check=False,download_official=True,
            cleanup_reserve_seconds=120,absolute_deadline=time.monotonic()+240)
        with patch.object(pg,'source_identity',lambda *a:{}),patch.object(pg.os,'geteuid',lambda:1000), \\
             patch.object(pg.os,'pidfd_open',lambda *a:None,create=True), \\
             patch.object(pg.signal,'pidfd_send_signal',lambda *a:None,create=True), \\
             patch.object(pg,'bounded_resources',lambda:nullcontext({})), \\
             patch.object(pg,'prerequisites',lambda *a:{}), \\
             patch.object(pg,'download',lambda path:path.write_bytes(b'offline')), \\
             patch.object(pg,'extract',extract),patch.object(pg.Commands,'run',run), \\
             patch.object(pg.Commands,'cleanup_processes',cleanup), \\
             patch.object(pg,'bounded_execution',lambda deadline:original_bound(time.monotonic()+.05)):
            receipt={}
            with pg.provisioned_source(args,receipt):
                pass
        saved=json.loads(args.receipt.read_text())
        assert saved['status']=='source_context_completed'
        assert saved['cleanup']['complete'] and not args.task_root.exists()
        assert signal.SIGALRM not in signal.sigpending()
    """, tmp_path)
