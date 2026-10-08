"""Bounded official-native auth/session checks using the published source PG lease.

No Docker, system installation, production, or CI activation. Acquires only
pinned official artifacts when explicitly requested. PG runs in the owner's
single-threaded system-Python supervisor; shipping code uses the locked app Python.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import resource
import secrets
import select
import signal
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import psutil
import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import native_auth_integration as native  # noqa: E402
from scripts import private_postgres_source as pg  # noqa: E402

require = native.require
ACTIVATION_REF = "refs/heads/cloud/native-source-auth-qualify-20261002"
TOTAL_SECONDS = 1440
CLEANUP_SECONDS = 240
PG_CLEANUP_SECONDS = 150
AUTH_SECONDS = 300
TEXT_LIMIT = 2 * 1024**2
PG_OWNER_COMMIT = "2b9ede77c76ed8c859c45eb28535525fcdf16c69"


@contextmanager
def bounded_work(deadline):
    def interrupted(signum, frame):
        raise native.retained.contract.RehearsalBlocked(
            "runtime:deadline" if signum == signal.SIGALRM else "runtime:interrupted")
    old = {sig: signal.signal(sig, interrupted) for sig in pg.CANCEL_SIGNALS}
    previous_timer = signal.getitimer(signal.ITIMER_REAL)
    previous_core = resource.getrlimit(resource.RLIMIT_CORE)
    resource.setrlimit(resource.RLIMIT_CORE, (0, previous_core[1]))
    started = time.monotonic()
    delay = deadline - started
    if previous_timer[0]:
        delay = min(delay, previous_timer[0])
    signal.setitimer(signal.ITIMER_REAL, max(0.001, delay))
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        resource.setrlimit(resource.RLIMIT_CORE, previous_core)
        for sig, handler in old.items():
            signal.signal(sig, handler)
        remaining, interval = previous_timer
        if remaining:
            signal.setitimer(signal.ITIMER_REAL,
                             max(0.001, remaining - (time.monotonic() - started)), interval)


class OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self):
        self.count = 0

    def redirect_request(self, request, fp, code, message, headers, newurl):
        route = urlsplit(newurl)
        self.count += 1
        require(self.count <= 3 and route.scheme == "https"
                and route.hostname == "release-assets.githubusercontent.com"
                and route.port in (None, 443) and route.username is None and route.password is None,
                "artifact:redirect_boundary")
        return super().redirect_request(request, fp, code, message, headers, newurl)


def acquire(service, root, deadline):
    pin = native.extraction.ARCHIVES[service]
    path = root / (service + ".archive")
    # Use ordinary authorized transport; never expose signed redirect URLs.
    opener = urllib.request.build_opener(OfficialRedirect())
    deadline = min(deadline, time.monotonic() + 120)
    require(time.monotonic() < deadline, "artifact:deadline")
    with bounded_work(deadline):
        with opener.open(pin["url"], timeout=min(30, deadline - time.monotonic())) as response, path.open("xb") as out:
            require(response.status == 200, "artifact:download_status")
            total = 0
            while True:
                require(time.monotonic() < deadline, "artifact:deadline")
                chunk = response.read(1024**2)
                if not chunk:
                    break
                total += len(chunk)
                require(total <= pin["archive_bytes"], "artifact:download_size")
                out.write(chunk)
    path.chmod(0o600)
    native.extraction.verify_archive(path, service)
    destination = root / service
    provenance = native.extraction.extract(path, service, destination)
    return path, destination, provenance


class Supervisor:
    """Caller pipe/identity adapter; the PG owner retains every PG lifecycle step."""
    def __init__(self, args, deadline, run_id):
        self.args, self.deadline, self.run_id = args, deadline, run_id
        self.process = None
        self.created = None
        self.endpoint = None
        self.stop_requested = False
        self.on_change = lambda: None
        self.command = None

    def start(self):
        command = ["/usr/bin/python3", "-I", "-B", str(ROOT / "scripts/private_postgres_source.py"),
            "--serve", "--source-commit", self.args.source_commit,
            "--source-tree", self.args.source_tree, "--task-root", str(self.args.pg_root),
            "--receipt", str(self.args.output / "postgres.json"), "--download-official",
            "--host-auth", "loopback-scram", "--absolute-deadline", str(self.deadline),
            "--cleanup-reserve-seconds", str(PG_CLEANUP_SECONDS)]
        if self.args.ci_budget_check:
            command += ["--ci-budget-check", "--ci-budget-ref", ACTIVATION_REF]
        self.command = command
        env = native.retained.clean_env() | {"COSTFLOW_PG_SUPERVISOR_RUN_ID": self.run_id}
        if self.args.ci_budget_check:
            keys = ("GITHUB_ACTIONS", "GITHUB_REPOSITORY", "GITHUB_REF", "GITHUB_RUN_ATTEMPT",
                    "REVIEWED_PLAN", "REVIEWED_ZERO_USD_STOP_USAGE", "MAX_INCREMENTAL_USD",
                    "BUDGET_REVIEW_UTC", "FREE_MINUTES_REMAINING", "FREE_STORAGE_MIB_REMAINING")
            env.update({key: os.environ[key] for key in keys if key in os.environ})
        with native.retained.deferred_signals():
            # Popen inherits the registration block's pthread signal mask.
            # Reuse the owner's exec wrapper so the supervisor can receive its
            # own work alarm/cancellation; avoid preexec_fn in the app process.
            wrapped = ["/usr/bin/python3", "-I", "-B", "-c", pg.CHILD_EXEC, "", *command]
            self.process = subprocess.Popen(wrapped, cwd=ROOT, env=env, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
            self.created = psutil.Process(self.process.pid).create_time()
            self.on_change()
        reply = self.read_reply(self.deadline - CLEANUP_SECONDS)
        require(reply.get("status") == "ready", "supervisor:not_ready")
        endpoint = reply.get("endpoint", {})
        self.validate_endpoint(endpoint)
        self.endpoint = endpoint
        return endpoint

    def identity(self):
        require(self.process is not None and self.process.poll() is None, "supervisor:exited")
        process = psutil.Process(self.process.pid)
        allowed_commands = [self.command] if self.endpoint is not None else [self.command, self.process.args]
        require(self.created is not None and process.create_time() == self.created
                and process.cmdline() in allowed_commands
                and process.environ().get("COSTFLOW_PG_SUPERVISOR_RUN_ID") == self.run_id,
                "supervisor:ownership")

    def read_reply(self, deadline):
        require(self.process is not None, "supervisor:not_started")
        data = bytearray()
        while b"\n" not in data:
            remaining = deadline - time.monotonic()
            require(remaining > 0, "supervisor:reply_timeout")
            ready, _, _ = select.select([self.process.stdout], [], [], min(remaining, 0.5))
            if not ready:
                continue
            chunk = os.read(self.process.stdout.fileno(), 4097 - len(data))
            require(bool(chunk), "supervisor:reply_eof")
            data.extend(chunk)
            require(len(data) <= 4096 or (len(data) == 4097 and data.endswith(b"\n")), "supervisor:reply_size")
        require(data.endswith(b"\n") and data.count(b"\n") == 1, "supervisor:reply_frame")
        try:
            reply = json.loads(data)
        except (ValueError, UnicodeError):
            raise native.retained.contract.RehearsalBlocked("supervisor:reply_json") from None
        require(isinstance(reply, dict), "supervisor:reply_object")
        if reply.get("status") == "blocked":
            code = reply.get("error_code", "")
            require(isinstance(code, str) and re.fullmatch(r"[a-z_]+:[a-z0-9_]+", code) is not None,
                    "supervisor:invalid_error")
            raise native.retained.contract.RehearsalBlocked(code)
        require(reply.get("schema") == "costflow.private_postgres_control.v1", "supervisor:reply_schema")
        return reply

    def validate_ownership(self, owned, port):
        require(isinstance(owned, dict) and type(owned.get("pid")) is int and owned["pid"] > 0
                and re.fullmatch(r"[0-9]+", owned.get("proc_start_ticks", "")) is not None
                and owned.get("executable") == str(self.args.pg_root / "prefix/bin/postgres")
                and owned.get("data") == str(self.args.pg_root / "data")
                and owned.get("listeners") == [["127.0.0.1", port]]
                and owned.get("server_version_num") == 150008, "supervisor:pg_ownership")
        if self.endpoint is not None:
            require(owned == self.endpoint["ownership"], "supervisor:pg_identity_changed")

    def validate_endpoint(self, endpoint):
        require(isinstance(endpoint, dict) and endpoint.get("schema") == "costflow.private_postgres_endpoint.v1"
                and endpoint.get("host") == "127.0.0.1" and type(endpoint.get("port")) is int
                and 1024 <= endpoint["port"] <= 65535 and endpoint.get("database") == "costflow_shadow"
                and endpoint.get("admin_user") == "postgres" and endpoint.get("host_auth") == "loopback-scram"
                and endpoint.get("fresh_database_verified") is True
                and endpoint.get("socket_dir") == str(self.args.pg_root / "socket")
                and endpoint.get("prefix") == str(self.args.pg_root / "prefix"), "supervisor:endpoint")
        source = endpoint.get("source", {})
        require(source.get("commit") == self.args.source_commit and source.get("tree") == self.args.source_tree
                and source.get("provisioner_sha256") == hashlib.sha256((ROOT / "scripts/private_postgres_source.py").read_bytes()).hexdigest(),
                "supervisor:source")
        for key, expected in (("cleanup_deadline", self.deadline), ("work_deadline", self.deadline - PG_CLEANUP_SECONDS)):
            require(type(endpoint.get(key)) in (int, float) and math.isfinite(endpoint[key])
                    and abs(endpoint[key] - expected) < 0.001, "supervisor:deadline")
        self.validate_ownership(endpoint.get("ownership"), endpoint["port"])
        require(endpoint.get("postgres_pid") == endpoint["ownership"]["pid"], "supervisor:postgres_pid")
        self.identity()

    def verify(self):
        self.identity()
        require(self.endpoint is not None, "supervisor:not_ready")
        self.process.stdin.write(b'{"command":"verify"}\n')
        self.process.stdin.flush()
        reply = self.read_reply(min(self.deadline - CLEANUP_SECONDS, time.monotonic() + 5))
        require(reply.get("status") == "verified", "supervisor:not_verified")
        self.validate_ownership(reply.get("ownership"), self.endpoint["port"])
        return reply["ownership"]

    def stop(self):
        if self.process is None:
            return {"complete": True, "started": False}
        confirmed = False
        try:
            if self.process.poll() is None:
                self.identity()
                # The owner handles cancellation during build before readiness.
                if self.endpoint is None:
                    self.process.terminate()
                else:
                    self.process.stdin.write(b'{"command":"stop"}\n')
                    self.process.stdin.flush()
                    self.stop_requested = True
                    reply = self.read_reply(self.deadline)
                    confirmed = (reply.get("status") == "stopped" and reply.get("cleanup_complete") is True
                                 and reply.get("receipt") == str(self.args.output / "postgres.json"))
        finally:
            # Reap even on a malformed/failed acknowledgement. Never SIGKILL the
            # owner while it might still need to reap PG's separate-session workers.
            if self.process.poll() is None and not self.stop_requested:
                self.identity()
                self.process.terminate()
            self.process.wait(timeout=max(0.001, self.deadline - time.monotonic()))
            self.process.stdin.close()
            self.process.stdout.close()
        require(not psutil.pid_exists(self.process.pid) and pg.Commands.group_absent(self.process.pid),
                "supervisor:cleanup_process")
        path = self.args.output / "postgres.json"
        require(path.is_file() and not path.is_symlink() and path.stat().st_size <= TEXT_LIMIT,
                "supervisor:cleanup_receipt")
        receipt = json.loads(path.read_text())
        require(receipt.get("source", {}).get("commit") == self.args.source_commit
                and receipt.get("source", {}).get("tree") == self.args.source_tree
                and receipt.get("cleanup", {}).get("complete") is True
                and receipt.get("owned_processes_absent") is True
                and receipt.get("owned_process_groups_absent") is True
                and receipt.get("owned_detached_processes_absent") is True
                and not self.args.pg_root.exists(), "supervisor:cleanup_proof")
        if self.endpoint is not None:
            require(confirmed and self.process.returncode == 0 and receipt.get("postgres_stopped") is True
                    and native.retained.port_closed(self.endpoint["port"]), "supervisor:cleanup_ack")
        require(all(receipt.get(key) is False for key in
                    ("auth_integration_qualified", "supabase_image_parity", "production_parity")),
                "supervisor:component_scope")
        return {"complete": True, "pid": self.process.pid, "process_absent": True,
                "component_receipt": "postgres.json", "postgres_cleanup": receipt["cleanup"],
                "stop_acknowledged": confirmed}


def password_ready(endpoint, password):
    with psycopg.connect(host=endpoint["socket_dir"], port=endpoint["port"],
                         dbname="costflow_shadow", user="postgres", connect_timeout=3) as db:
        require(db.execute("select current_database(),current_user,current_setting('server_version_num')").fetchone()
                == ("costflow_shadow", "postgres", "150008"), "postgres:bootstrap_identity")
        require(db.execute("select count(*) from pg_tables where schemaname in ('public','auth')").fetchone() == (0,),
                "postgres:bootstrap_freshness")
        require(db.execute("show password_encryption").fetchone() == ("scram-sha-256",), "postgres:scram_setting")
        db.execute(sql.SQL("alter role postgres password {}").format(sql.Literal(password)))
    dsn = native.private_dsn("127.0.0.1", "postgres", password, port=endpoint["port"])
    with psycopg.connect(dsn) as db:
        require(db.execute("select current_database(),current_user,current_setting('server_version_num')").fetchone()
                == ("costflow_shadow", "postgres", "150008"), "postgres:scram_positive")
    try:
        with psycopg.connect(native.private_dsn("127.0.0.1", "postgres", secrets.token_hex(32), port=endpoint["port"])):
            pass
    except psycopg.OperationalError as error:
        # libpq connect failures do not always populate sqlstate; require its
        # fixed C-locale authentication message instead of accepting any error.
        require('password authentication failed for user "postgres"' in str(error), "postgres:scram_negative_reason")
    else:
        raise native.retained.contract.RehearsalBlocked("postgres:scram_wrong_password_accepted")
    return dsn, {"valid_password_sql_identity": True, "wrong_password_rejected": True}


def pgcrypto_ready(admin_dsn, receipt):
    with psycopg.connect(admin_dsn) as db:
        db.execute("set transaction read only")
        require(db.execute("select encode(digest('abc','sha256'),'hex'), pg_catalog.gen_random_uuid() is not null").fetchone()
                == ("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", True),
                "postgres:crypto_readback")
    receipt["source_postgres_checks"] = ["pinned_official_source_build", "exact_pg15_8_binary",
        "owned_pid_executable_data", "sole_ipv4_loopback_listener", "fresh_database_before_auth",
        "server_version_num_150008", "valid_password_sql_identity", "wrong_password_rejected",
        "pgcrypto_sha256", "builtin_uuid"]


def journal(args, receipt, stack, supervisor):
    payload = json.dumps(receipt, indent=2) + "\n"
    require(len(payload.encode()) <= TEXT_LIMIT, "evidence:size")
    temporary = args.output / "result.next.json"
    temporary.write_text(payload)
    temporary.replace(args.output / "result.json")
    snapshot = stack.snapshot() | {"pg_supervisor": None if supervisor.process is None else
        {"pid": supervisor.process.pid, "create_time": supervisor.created, "stop_requested": supervisor.stop_requested}}
    (args.output / "owned-resources.json").write_text(json.dumps(snapshot, indent=2) + "\n")


def execute(args):
    source = native.retained.verify_source({"approved_runtime_source": {"commit": args.source_commit, "tree": args.source_tree}})
    require(os.geteuid() != 0 and not any(value for key, value in os.environ.items() if key.startswith("PG")),
            "source:unprivileged_no_pg_environment")
    require(args.download_official, "artifact:explicit_acquisition_required")
    args.pg_root = pg.fresh_path(args.pg_root)
    args.artifact_root = pg.fresh_path(args.artifact_root)
    args.output = pg.fresh_path(args.output)
    require(len({args.pg_root, args.artifact_root, args.output}) == 3
            and args.pg_root.parent == args.artifact_root.parent == args.output.parent,
            "path:separate_sibling_roots")
    budget = pg.ci_budget(os.environ, expected_ref=ACTIVATION_REF) if args.ci_budget_check else None
    deadline = time.monotonic() + TOTAL_SECONDS
    supplied_deadline = getattr(args, "absolute_deadline", None)
    if supplied_deadline is not None:
        require(type(supplied_deadline) in (int, float) and math.isfinite(supplied_deadline)
                and time.monotonic() + CLEANUP_SECONDS < supplied_deadline,
                "runtime:absolute_deadline")
        deadline = min(deadline, supplied_deadline)
    args.output.mkdir(mode=0o700)
    stack = native.retained.OwnedStack({})
    supervisor = Supervisor(args, deadline, stack.run_id)
    receipt = {"schema": "costflow.native_auth_source_postgres.v1", "status": "running", "source": source,
        "mode": "official-native-auth-official-source-postgres", "run_id": stack.run_id,
        "pg_lifecycle_owner_commit": PG_OWNER_COMMIT, "ci_budget": budget,
        "deadlines": {"work_monotonic": deadline - CLEANUP_SECONDS, "cleanup_monotonic": deadline},
        "harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "shared_auth_harness_sha256": hashlib.sha256((ROOT / "scripts/native_auth_integration.py").read_bytes()).hexdigest(),
        "extraction_verifier_sha256": hashlib.sha256((ROOT / "scripts/native_auth_artifacts.py").read_bytes()).hexdigest(),
        "resource_limits": {"total_seconds": TOTAL_SECONDS, "cleanup_reserve_seconds": CLEANUP_SECONDS,
                            "pg_cleanup_reserve_seconds": PG_CLEANUP_SECONDS,
                            "auth_seconds": AUTH_SECONDS, "postgres_max_connections": 16},
        "exact_container_gate_qualified": False, "full_auth_stack_accepted": False,
        "production_parity": False, "kong_qualified": False, "supabase_image_parity": False,
        "release_qualified": False, "incremental_spending_usd": 0}
    stack.on_change = lambda: journal(args, receipt, stack, supervisor)
    supervisor.on_change = stack.on_change
    journal(args, receipt, stack, supervisor)
    started = time.monotonic()
    artifact_nonce = secrets.token_hex(16)
    artifacts_owned = False
    try:
        with bounded_work(deadline - CLEANUP_SECONDS):
            try:
                args.artifact_root.mkdir(mode=0o700)
                artifacts_owned = True
                (args.artifact_root / ".owner").write_text(artifact_nonce)
                stack.set_stage("official_native_acquisition")
                auth_archive, auth_dir, auth_provenance = acquire("gotrue", args.artifact_root, deadline - CLEANUP_SECONDS)
                rest_archive, rest_dir, rest_provenance = acquire("postgrest", args.artifact_root, deadline - CLEANUP_SECONDS)
                native.artifact(auth_dir / "auth", native.AUTH_SHA, ["version"], "v2.189.0")
                native.artifact(rest_dir / "postgrest", native.REST_SHA, ["--version"], "PostgREST 14.12")
                native.extraction.verify_archive(rest_archive, "postgrest")
                receipt["artifacts"] = {"gotrue": auth_provenance, "postgrest": rest_provenance}
                receipt["migration_manifest_sha256"] = native.auth_migrations(auth_dir, auth_archive)
                stack.set_stage("source_postgres_starting")
                endpoint = supervisor.start()
                receipt["postgres_endpoint"] = endpoint
                journal(args, receipt, stack, supervisor)
                supervisor.verify()
                passwords = {role: secrets.token_hex(32) for role in
                             ("postgres", "supabase_auth_admin", "authenticator", "costflow_business")}
                admin_dsn, receipt["password_readiness"] = password_ready(endpoint, passwords["postgres"])
                supervisor.verify()
                stack.set_stage("source_postgres_ready")
                secret = secrets.token_hex(32)
                anon, service = native.retained.jwt(secret, "anon"), native.retained.jwt(secret, "service_role")
                async def run_auth():
                    await asyncio.wait_for(native.exercise_database(stack, auth_dir, rest_dir / "postgrest", receipt,
                        admin_dsn, passwords, secret, anon, service, endpoint["host"], port=endpoint["port"],
                        verify_database=supervisor.verify, on_initialized=lambda: pgcrypto_ready(admin_dsn, receipt)),
                        min(AUTH_SECONDS, deadline - CLEANUP_SECONDS - time.monotonic()))
                asyncio.run(run_auth())
                receipt["status"] = "native_source_integration_passed"
            except BaseException as error:
                receipt["status"] = "failed"
                receipt["error_code"] = str(error) if isinstance(error, (pg.Blocked, native.retained.contract.RehearsalBlocked)) else "source_native:execution_failed"
            finally:
                with native.retained.deferred_signals():
                    signal.setitimer(signal.ITIMER_REAL, 0)
                    while signal.sigtimedwait({signal.SIGALRM}, 0) is not None:
                        pass
                    # PG must remain alive until all caller-owned services stop.
                    try:
                        native_cleanup = stack.cleanup()
                    except BaseException:
                        native_cleanup = {"complete": False, "errors": ["native:cleanup_unproven"]}
                    try:
                        pg_cleanup = supervisor.stop()
                    except BaseException:
                        pg_cleanup = {"complete": False, "error_code": "supervisor:cleanup_unproven", "owned_files_preserved": args.pg_root.exists()}
                    artifact_cleanup = {"complete": not artifacts_owned}
                    if artifacts_owned and native_cleanup["complete"]:
                        try:
                            artifact_cleanup = pg.cleanup_owned(args.artifact_root, artifact_nonce, deadline=deadline)
                        except BaseException:
                            artifact_cleanup = {"complete": False, "error_code": "artifact:cleanup_unproven"}
                    complete = all(row.get("complete") is True for row in (native_cleanup, pg_cleanup, artifact_cleanup))
                    receipt["cleanup"] = {"complete": complete, "native": native_cleanup,
                        "postgres": pg_cleanup, "artifacts": artifact_cleanup,
                        "order": ["native_services", "postgres_supervisor", "artifact_files"]}
                    if not complete:
                        receipt["status"] = "cleanup_incomplete"
                    receipt["last_stage"] = stack.stage
                    receipt["seconds"] = round(time.monotonic() - started, 2)
                    if time.monotonic() > deadline and complete:
                        receipt["status"] = "failed"
                        receipt["error_code"] = "runtime:deadline"
                    journal(args, receipt, stack, supervisor)
    except BaseException:
        receipt["status"] = "failed" if receipt.get("cleanup", {}).get("complete") else "cleanup_incomplete"
        receipt.setdefault("error_code", "runtime:interrupted")
        journal(args, receipt, stack, supervisor)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--source-tree", required=True)
    parser.add_argument("--pg-root", type=Path, required=True)
    parser.add_argument("--artifact-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--download-official", action="store_true")
    parser.add_argument("--ci-budget-check", action="store_true")
    parser.add_argument("--absolute-deadline", type=float, help="Job-wide monotonic ceiling; may only shorten runtime.")
    try:
        receipt = execute(parser.parse_args())
        print(json.dumps({"status": receipt["status"], "release_qualified": False}))
        return 0 if receipt["status"] == "native_source_integration_passed" else 2
    except Exception:
        print(json.dumps({"status": "blocked", "error_code": "source_native:preflight_failed"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
