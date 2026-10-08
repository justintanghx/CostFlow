"""Offline adapter contracts. No PostgreSQL/provider qualification is simulated."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import subprocess
import sys
import time
from argparse import Namespace
from urllib.parse import urlsplit

import psutil
import pytest
import yaml

if sys.platform != "linux":
    pytest.skip("source PostgreSQL supervisor requires Linux pipes and signals", allow_module_level=True)

from scripts import native_auth_source_postgres as mod  # noqa: E402 -- Linux-only owner APIs


def arguments(tmp_path):
    return Namespace(source_commit="a" * 40, source_tree="b" * 40,
        pg_root=tmp_path / "pg", artifact_root=tmp_path / "artifacts", output=tmp_path / "output",
        download_official=True, ci_budget_check=False)


def test_dsn_port_preserves_docker_and_query_free_gotrue():
    for port in (5432, 55439):
        dsn = mod.native.private_dsn("127.0.0.1", "postgres", "a/b@c", port=port)
        assert urlsplit(dsn).port == port and "hostaddr=127.0.0.1" in dsn
        assert "?" not in dsn.split("?")[0] and "a%2Fb%40c" in dsn
    assert urlsplit(mod.native.private_dsn("127.0.0.1", "postgres", "secret")).port == 5432


@pytest.mark.parametrize("url", ["http://release-assets.githubusercontent.com/blob",
    "https://example.com/blob", "https://release-assets.githubusercontent.com:444/blob",
    "https://credential@release-assets.githubusercontent.com/blob", "https://github.com/arbitrary"])
def test_artifact_redirect_is_restricted(url):
    with pytest.raises(mod.native.retained.contract.RehearsalBlocked, match="artifact:redirect_boundary"):
        mod.OfficialRedirect().redirect_request(None, None, 302, "Found", {}, url)


def pipe_supervisor(tmp_path, child):
    supervisor = mod.Supervisor(arguments(tmp_path), time.monotonic() + 3, "offline")
    supervisor.process = subprocess.Popen([sys.executable, "-c", child], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    supervisor.created = psutil.Process(supervisor.process.pid).create_time()
    return supervisor


@pytest.mark.parametrize("wire,code", [
    ("x" * 4097, "supervisor:reply_size"), ("not-json\n", "supervisor:reply_json"),
    ("{}\n{}\n", "supervisor:reply_frame"), ("[]\n", "supervisor:reply_object"),
    ('{"schema":"other"}\n', "supervisor:reply_schema"),
    ('{"status":"blocked","error_code":"postgres:startup_timeout"}\n', "postgres:startup_timeout"),
    ('{"status":"blocked","error_code":"secret password"}\n', "supervisor:invalid_error"),
])
def test_real_pipe_rejects_invalid_or_unbounded_replies(tmp_path, wire, code):
    supervisor = pipe_supervisor(tmp_path, "import os; os.write(1," + repr(wire.encode()) + ")")
    try:
        with pytest.raises(mod.native.retained.contract.RehearsalBlocked, match=code):
            supervisor.read_reply(supervisor.deadline)
    finally:
        supervisor.process.wait(timeout=3)
        supervisor.process.stdin.close()
        supervisor.process.stdout.close()


def test_real_pipe_timeout_and_owned_child_reap(tmp_path):
    supervisor = pipe_supervisor(tmp_path, "import time; time.sleep(10)")
    try:
        with pytest.raises(mod.native.retained.contract.RehearsalBlocked, match="supervisor:reply_timeout"):
            supervisor.read_reply(time.monotonic() + 0.05)
    finally:
        supervisor.process.terminate()
        supervisor.process.wait(timeout=3)
        supervisor.process.stdin.close()
        supervisor.process.stdout.close()
    assert not psutil.pid_exists(supervisor.process.pid)
    assert mod.pg.Commands.group_absent(supervisor.process.pid)


def endpoint(supervisor):
    return {"schema": "costflow.private_postgres_endpoint.v1", "host": "127.0.0.1", "port": 55439,
        "database": "costflow_shadow", "admin_user": "postgres", "host_auth": "loopback-scram",
        "fresh_database_verified": True, "socket_dir": str(supervisor.args.pg_root / "socket"),
        "prefix": str(supervisor.args.pg_root / "prefix"), "postgres_pid": 123,
        "source": {"commit": "a" * 40, "tree": "b" * 40,
            "provisioner_sha256": hashlib.sha256((mod.ROOT / "scripts/private_postgres_source.py").read_bytes()).hexdigest()},
        "work_deadline": supervisor.deadline - mod.PG_CLEANUP_SECONDS,
        "cleanup_deadline": supervisor.deadline,
        "ownership": {"pid": 123, "proc_start_ticks": "456", "server_version_num": 150008,
            "executable": str(supervisor.args.pg_root / "prefix/bin/postgres"),
            "data": str(supervisor.args.pg_root / "data"), "listeners": [["127.0.0.1", 55439]]}}


@pytest.mark.parametrize("mutation", ["public", "port", "dirty", "deadline", "wrong_source", "changed_pid", "changed_listener"])
def test_endpoint_failures_are_not_ready(tmp_path, monkeypatch, mutation):
    supervisor = mod.Supervisor(arguments(tmp_path), time.monotonic() + 500, "offline")
    monkeypatch.setattr(supervisor, "identity", lambda: None)
    candidate = endpoint(supervisor)
    if mutation == "public":
        candidate["host"] = "0.0.0.0"
    elif mutation == "port":
        candidate["port"] = True
    elif mutation == "dirty":
        candidate["fresh_database_verified"] = False
    elif mutation == "deadline":
        candidate["work_deadline"] += 20
    elif mutation == "wrong_source":
        candidate["source"]["tree"] = "c" * 40
    elif mutation == "changed_pid":
        candidate["postgres_pid"] += 1
    elif mutation == "changed_listener":
        candidate["ownership"]["listeners"] = [["0.0.0.0", 55439]]
    with pytest.raises(mod.native.retained.contract.RehearsalBlocked):
        supervisor.validate_endpoint(candidate)


def test_interpreter_supervisor_deadline_leaves_native_shutdown_window():
    assert mod.CLEANUP_SECONDS - mod.PG_CLEANUP_SECONDS >= 5 * 15 + 15
    assert mod.PG_CLEANUP_SECONDS >= 120


def test_shared_exercise_uses_endpoint_port_before_provider_start(monkeypatch):
    events = []
    monkeypatch.setattr(mod.native, "initialize", lambda *args: events.append("initialize"))
    def provider(stack, name, command, env, **kwargs):
        assert name == "gotrue"
        assert urlsplit(env["GOTRUE_DB_DATABASE_URL"]).port == 55439
        assert "?" not in env["GOTRUE_DB_DATABASE_URL"]
        events.append("provider")
        raise ValueError("offline_stop")
    monkeypatch.setattr(mod.native, "start_binary", provider)
    stack = Namespace(set_stage=lambda value: None)
    passwords = {role: "synthetic" for role in ("supabase_auth_admin", "authenticator", "costflow_business")}
    with pytest.raises(ValueError, match="offline_stop"):
        asyncio.run(mod.native.exercise_database(stack, mod.ROOT, mod.ROOT, {}, "offline",
            passwords, "secret", "anon", "service", "127.0.0.1", port=55439,
            verify_database=lambda: events.append("verify"), on_initialized=lambda: events.append("crypto")))
    assert events == ["verify", "initialize", "crypto", "provider"]


def test_acquisition_failure_removes_only_owned_artifact_root(tmp_path, monkeypatch):
    args = arguments(tmp_path)
    preserved = tmp_path / "unowned.txt"
    preserved.write_text("keep")
    monkeypatch.setattr(mod.native.retained, "verify_source", lambda value: {"head": "a" * 40, "tree": "b" * 40})
    def fail(*args):
        raise mod.native.retained.contract.RehearsalBlocked("artifact:download_status")
    monkeypatch.setattr(mod, "acquire", fail)
    result = mod.execute(args)
    assert result["status"] == "failed" and result["error_code"] == "artifact:download_status"
    assert result["cleanup"]["complete"] and result["cleanup"]["postgres"]["started"] is False
    assert not args.artifact_root.exists() and not args.pg_root.exists()
    assert preserved.read_text() == "keep"
    assert json.loads((args.output / "result.json").read_text())["status"] == "failed"


def test_existing_artifact_root_refused_before_acquisition(tmp_path, monkeypatch):
    args = arguments(tmp_path)
    args.artifact_root.mkdir()
    (args.artifact_root / "unknown").write_text("keep")
    monkeypatch.setattr(mod.native.retained, "verify_source", lambda value: {})
    monkeypatch.setattr(mod, "acquire", lambda *args: pytest.fail("must not acquire"))
    with pytest.raises(mod.pg.Blocked, match="path:fresh_existing_parent"):
        mod.execute(args)
    assert not args.output.exists() and (args.artifact_root / "unknown").read_text() == "keep"


def test_workflow_inactive_single_job_and_explicit_text_uploads():
    path = mod.ROOT / ".github/workflows/native-source-auth.yml"
    document = yaml.safe_load(path.read_text())
    trigger = document.get("on", document.get(True))
    assert set(trigger) == {"push"}
    assert trigger["push"]["branches"] == [mod.ACTIVATION_REF.removeprefix("refs/heads/")]
    assert set(document["jobs"]) == {"linux"}
    job = document["jobs"]["linux"]
    assert job["if"].startswith("false &&") and "github.run_attempt == 1" in job["if"]
    assert "github.event.created == true" in job["if"] and "0000000000000000000000000000000000000000" in job["if"]
    assert job["runs-on"] == "ubuntu-24.04" and job["timeout-minutes"] == 30
    assert job["env"]["MAX_INCREMENTAL_USD"] == "0"
    for key in ("FROZEN_SOURCE_SHA", "FROZEN_SOURCE_TREE"):
        assert job["env"][key] == "" or re.fullmatch(r"[0-9a-f]{40}", job["env"][key])
    assert "CF_NATIVE_ABSOLUTE_DEADLINE" in path.read_text() and "26 * 60" in path.read_text()
    upload = job["steps"][-1]
    assert upload["with"]["retention-days"] == 1
    assert [row.rsplit("/", 1)[-1] for row in upload["with"]["path"].splitlines()] == ["result.json", "owned-resources.json", "postgres.json"]
    for step in job["steps"]:
        if "uses" in step:
            assert len(step["uses"].split("@")[1]) == 40
            assert "cache" not in step.get("with", {})
    assert "Docker" not in path.read_text() and "sudo" not in path.read_text()


def test_signal_timer_restoration_accounts_for_elapsed():
    # Use a fresh child to keep pytest/Qt threads and its signal state untouched.
    child = """
import signal,time
from scripts.native_auth_source_postgres import bounded_work
signal.setitimer(signal.ITIMER_REAL,10)
with bounded_work(time.monotonic()+5):
    time.sleep(0.1)
remaining=signal.getitimer(signal.ITIMER_REAL)[0]
signal.setitimer(signal.ITIMER_REAL,0)
assert 9 < remaining < 9.95,remaining
"""
    result = subprocess.run([sys.executable, "-B", "-c", child], cwd=mod.ROOT,
                            env=mod.native.retained.clean_env(), capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr.decode()


def test_supervisor_registration_is_journaled_before_readiness(tmp_path, monkeypatch):
    supervisor = mod.Supervisor(arguments(tmp_path), time.monotonic() + 500, "offline")
    events = []
    real_popen = subprocess.Popen
    def fake_owner(command, **kwargs):
        # Exercise real registration/signal boundary without downloading/building PG.
        return real_popen(command[:6] + ["/usr/bin/python3", "-I", "-B", "-c", "import time; time.sleep(10)"], **kwargs)
    monkeypatch.setattr(mod.subprocess, "Popen", fake_owner)
    supervisor.on_change = lambda: events.append(("registered", supervisor.process.pid))
    def interrupted(deadline):
        events.append(("readiness", supervisor.process.pid))
        raise mod.native.retained.contract.RehearsalBlocked("offline:interrupted")
    monkeypatch.setattr(supervisor, "read_reply", interrupted)
    try:
        with pytest.raises(mod.native.retained.contract.RehearsalBlocked, match="offline:interrupted"):
            supervisor.start()
    finally:
        supervisor.process.terminate()
        supervisor.process.wait(timeout=3)
        supervisor.process.stdin.close()
        supervisor.process.stdout.close()
    assert [row[0] for row in events] == ["registered", "readiness"]
    assert not psutil.pid_exists(supervisor.process.pid)


@pytest.mark.parametrize("native_cleanup_raises", [False, True])
def test_failure_after_pg_ready_attempts_native_then_pg_cleanup(tmp_path, monkeypatch, native_cleanup_raises):
    args = arguments(tmp_path)
    events = []
    monkeypatch.setattr(mod.native.retained, "verify_source", lambda value: {"head": "a" * 40, "tree": "b" * 40})
    monkeypatch.setattr(mod, "acquire", lambda service, root, deadline: (root / service, root, {}))
    monkeypatch.setattr(mod.native, "artifact", lambda *args: None)
    monkeypatch.setattr(mod.native.extraction, "verify_archive", lambda *args: None)
    monkeypatch.setattr(mod.native, "auth_migrations", lambda *args: "c" * 64)
    monkeypatch.setattr(mod, "password_ready", lambda *args: ("private-not-journaled", {}))
    class OfflineOwner:
        process = None
        def __init__(self, args, deadline, run_id):
            pass
        def start(self):
            events.append("pg_ready")
            return {"host": "127.0.0.1", "port": 55439}
        def verify(self):
            events.append("verify")
        def stop(self):
            events.append("pg_stop")
            return {"complete": True}
    monkeypatch.setattr(mod, "Supervisor", OfflineOwner)
    async def abort(*args, **kwargs):
        events.append("auth_failure")
        raise mod.native.retained.contract.RehearsalBlocked("provider:process_exited")
    monkeypatch.setattr(mod.native, "exercise_database", abort)
    def cleanup(stack):
        events.append("native_stop")
        if native_cleanup_raises:
            raise OSError("offline cleanup failure")
        return {"complete": True}
    monkeypatch.setattr(mod.native.retained.OwnedStack, "cleanup", cleanup)
    result = mod.execute(args)
    assert events.index("auth_failure") < events.index("native_stop") < events.index("pg_stop")
    assert result["error_code"] == "provider:process_exited"
    assert result["status"] == ("cleanup_incomplete" if native_cleanup_raises else "failed")
    assert args.artifact_root.exists() is native_cleanup_raises
    assert "private-not-journaled" not in (args.output / "result.json").read_text()


@pytest.mark.parametrize("deadline", [float("nan"), float("inf"), 0])
def test_invalid_job_deadline_refused_before_owned_resources(tmp_path, monkeypatch, deadline):
    args = arguments(tmp_path)
    args.absolute_deadline = deadline
    monkeypatch.setattr(mod.native.retained, "verify_source", lambda value: {})
    with pytest.raises(mod.native.retained.contract.RehearsalBlocked, match="runtime:absolute_deadline"):
        mod.execute(args)
    assert not args.output.exists() and not args.pg_root.exists() and not args.artifact_root.exists()


def test_existing_earlier_timer_remains_the_earlier_deadline():
    child = """
import signal,time
from scripts.native_auth_source_postgres import bounded_work
signal.setitimer(signal.ITIMER_REAL,2)
with bounded_work(time.monotonic()+5):
    assert signal.getitimer(signal.ITIMER_REAL)[0]<=2
signal.setitimer(signal.ITIMER_REAL,0)
"""
    result = subprocess.run([sys.executable, "-B", "-c", child], cwd=mod.ROOT,
                            env=mod.native.retained.clean_env(), capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr.decode()
