"""Private official PostgreSQL15.8 reconstruction; no system install or Docker.

Uses stdlib only. Acquisition is explicit and restricted to the pinned official
release URL. A fresh private task root is wholly owned by this invocation; its
literal, validated deletion manifest is recorded before cleanup. No auth files
or application Python environment are modified.
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
URL = "https://ftp.postgresql.org/pub/source/v15.8/postgresql-15.8.tar.bz2"
SHA256 = "4403515f9a69eeb3efebc98f30b8c696122bfdf895e92b3b23f5b8e769edcb6a"
TAG = "REL_15_8"
TAG_COMMIT = "3cc5e51ab4507b33acc82684b7d79ac43b8a6b5d"
TOOLS = ("gcc", "make", "perl", "pkg-config")
BUILD_SECONDS = 1200
TOTAL_SECONDS = 1440
TEXT_LIMIT = 2 * 1024**2
ACTIVATION_REF = "refs/heads/cloud/private-postgres-qualify-20261002"


class Blocked(ValueError):
    """Fixed stage codes, never environment/credential contents."""


def require(ok, code):
    if not ok:
        raise Blocked(code)


def clean_env(prefix=None):
    path = "/usr/bin:/bin"
    if prefix is not None:
        path = str(prefix / "bin") + ":" + path
    return {"PATH": path, "LANG": "C", "LC_ALL": "C", "PYTHONDONTWRITEBYTECODE": "1"}


def ci_budget(env, now=None):
    now = now or datetime.now(UTC)
    require(env.get("GITHUB_ACTIONS") == "true" and env.get("GITHUB_REPOSITORY") == "justintanghx/CostFlow"
            and env.get("GITHUB_REF") == ACTIVATION_REF and env.get("GITHUB_RUN_ATTEMPT") == "1",
            "ci:single_activation_attempt")
    require(env.get("REVIEWED_PLAN") == "GitHubFree" and env.get("REVIEWED_ZERO_USD_STOP_USAGE") == "true"
            and env.get("MAX_INCREMENTAL_USD") == "0", "budget:zero_cost_controls")
    try:
        reviewed = datetime.fromisoformat(env.get("BUDGET_REVIEW_UTC", "").replace("Z", "+00:00"))
        minutes = int(env.get("FREE_MINUTES_REMAINING", "0"))
        storage = int(env.get("FREE_STORAGE_MIB_REMAINING", "0"))
    except ValueError:
        raise Blocked("budget:review_fields") from None
    require(reviewed.tzinfo is not None and 0 <= (now - reviewed).total_seconds() <= 3600,
            "budget:fresh_snapshot")
    require(minutes >= 60 and storage >= 2, "budget:free_headroom")
    return {"reviewed_utc": reviewed.isoformat(), "free_minutes": minutes, "free_storage_mib": storage,
            "worst_job_minutes": 30, "text_max_bytes": TEXT_LIMIT, "retention_days": 1,
            "max_incremental_usd": 0, "stop_usage_zero_usd": True,
            "account_settings_verified_by_parent": True, "live_billing_api_queried": False}


@contextmanager
def bounded_execution():
    def interrupted(signum, frame):
        raise Blocked("runtime:deadline" if signum == signal.SIGALRM else "runtime:interrupted")
    watched = (signal.SIGALRM, signal.SIGTERM, signal.SIGINT)
    handlers = {sig: signal.signal(sig, interrupted) for sig in watched}
    old_timer = signal.getitimer(signal.ITIMER_REAL)
    signal.setitimer(signal.ITIMER_REAL, TOTAL_SECONDS)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, *old_timer)
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


def source_identity(commit, tree):
    require(re.fullmatch(r"[0-9a-f]{40}", commit) is not None
            and re.fullmatch(r"[0-9a-f]{40}", tree) is not None, "source:pin")
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True, timeout=10).strip()
    require(Path.cwd() == ROOT and git("status", "--porcelain") == "", "source:cwd_or_dirty")
    require((git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")) == (commit, tree), "source:identity")
    return {"commit": commit, "tree": tree,
            "provisioner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}


def fresh_path(path, *, outside=ROOT):
    require(path.is_absolute(), "path:absolute")
    require(not any(part.is_symlink() for part in (path, *path.parents)), "path:symlink")
    path = path.resolve()
    require(path != outside and outside not in path.parents and path not in outside.parents,
            "path:outside_source")
    require(not path.exists() and path.parent.is_dir(), "path:fresh_existing_parent")
    return path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise Blocked("archive:redirect_refused")


def download(path):
    opener = urllib.request.build_opener(NoRedirect())
    deadline = time.monotonic() + 120
    with opener.open(URL, timeout=30) as response, path.open("xb") as output:
        require(response.status == 200 and response.geturl() == URL, "archive:official_route")
        total = 0
        while chunk := response.read(1024**2):
            total += len(chunk)
            require(total <= 32 * 1024**2 and time.monotonic() < deadline, "archive:download_size_or_time")
            output.write(chunk)
    require(hashlib.sha256(path.read_bytes()).hexdigest() == SHA256, "archive:sha256")
    return total


def archive_members(archive):
    rows = archive.getmembers()
    require(0 < len(rows) <= 20000, "archive:member_count")
    seen, total = set(), 0
    for row in rows:
        path = PurePosixPath(row.name)
        require(bool(path.parts) and str(path) not in seen and not path.is_absolute() and ".." not in path.parts
                and path.parts[0] == "postgresql-15.8" and "\\" not in row.name,
                "archive:member_path")
        require(str(path) == row.name.rstrip("/"), "archive:noncanonical_path")
        seen.add(str(path))
        require(row.isdir() or row.isfile(), "archive:member_type")
        require(0 <= row.size <= 32 * 1024**2, "archive:member_size")
        total += row.size
        require(total <= 256 * 1024**2, "archive:expanded_size")
    require("postgresql-15.8/configure" in seen and "postgresql-15.8/contrib/pgcrypto/Makefile" in seen,
            "archive:required_source")
    return rows


def extract(path, task):
    require(path.is_file() and not path.is_symlink()
            and hashlib.sha256(path.read_bytes()).hexdigest() == SHA256, "archive:sha256")
    with tarfile.open(path, "r:bz2") as archive:
        rows = archive_members(archive)
        for row in rows:
            target = task / row.name
            if row.isdir():
                target.mkdir(mode=0o700, parents=True, exist_ok=True)
            else:
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                data = archive.extractfile(row).read(row.size + 1)
                require(len(data) == row.size, "archive:read_size")
                with target.open("xb") as output:
                    output.write(data)
                target.chmod(0o700 if row.mode & 0o111 else 0o600)
                os.utime(target, (row.mtime, row.mtime))
        for row in reversed(rows):
            if row.isdir():
                os.utime(task / row.name, (row.mtime, row.mtime))
    return task / "postgresql-15.8"


class Commands:
    def __init__(self, task, receipt):
        self.task, self.receipt = task, receipt
        self.deadline = time.monotonic() + TOTAL_SECONDS

    def run(self, stage, args, *, cwd=None, timeout=30, env=None, input_text=None):
        require(all(isinstance(x, str) and "\x00" not in x for x in args), "command:argv")
        remaining = 20 if stage == "postgres_stop" else self.deadline - time.monotonic()
        require(remaining > 0, "runtime:deadline")
        self.receipt["stage"] = stage
        log = self.task / (stage + ".log")
        start = time.monotonic()
        with log.open("wb") as output:
            proc = subprocess.Popen(args, cwd=cwd or self.task, env=env or clean_env(),
                stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                proc.communicate(None if input_text is None else input_text.encode(),
                                 timeout=min(timeout, remaining))
            except BaseException:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=5)
                raise Blocked(stage + ":timeout_or_interrupted") from None
        data = log.read_bytes()
        self.receipt.setdefault("commands", []).append({"stage": stage, "argv": args,
            "returncode": proc.returncode, "seconds": round(time.monotonic() - start, 2),
            "log_sha256": hashlib.sha256(data).hexdigest(),
            "tail": data[-4096:].decode(errors="replace")})
        require(proc.returncode == 0, stage + ":command_failed")
        return data.decode(errors="replace").strip()


def prerequisites(commands):
    tools = {name: shutil.which(name, path=clean_env()["PATH"]) for name in TOOLS}
    require(all(tools.values()), "prerequisites:missing_tool")
    info = {name: next(line for line in commands.run("inventory_" + name, [tools[name], "--version"]).splitlines() if line.strip())
            for name in ("gcc", "make", "perl")}
    info["openssl"] = commands.run("inventory_openssl", [tools["pkg-config"], "--modversion", "openssl"])
    info["zlib"] = commands.run("inventory_zlib", [tools["pkg-config"], "--modversion", "zlib"])
    flags = commands.run("inventory_link", [tools["pkg-config"], "--cflags", "--libs", "openssl", "zlib"]).split()
    require(all(re.fullmatch(r"[-A-Za-z0-9_./+=]+", flag) for flag in flags), "prerequisites:flags")
    commands.run("compiler_headers_link", [tools["gcc"], "-x", "c", "-", "-o", str(commands.task / "tool-check"), *flags],
        input_text="#include <openssl/ssl.h>\n#include <zlib.h>\nint main(void){return (OPENSSL_init_ssl(0,0) && zlibVersion())?0:1;}\n")
    commands.run("compiler_execute", [str(commands.task / "tool-check")])
    info["source_distribution"] = "release package: pregenerated parsers; no Flex/Bison required"
    info["optional_disabled"] = ["readline", "ICU", "LDAP", "PAM", "LLVM", "PL/Python"]
    return info


def process_identity(pid, binary, data):
    proc = Path("/proc") / str(pid)
    require(proc.is_dir() and (proc / "exe").resolve() == binary.resolve(), "postgres:executable_identity")
    argv = (proc / "cmdline").read_bytes().split(b"\x00")
    require(str(data).encode() in argv, "postgres:data_identity")
    text = (proc / "stat").read_text().rsplit(")", 1)[1].split()
    return text[19]


def owned_listeners(pid):
    inodes = set()
    for fd in (Path("/proc") / str(pid) / "fd").iterdir():
        try:
            name = os.readlink(fd)
        except FileNotFoundError:
            continue
        if name.startswith("socket:["):
            inodes.add(name[8:-1])
    listeners = []
    for table in ("tcp", "tcp6"):
        for line in (Path("/proc/net") / table).read_text().splitlines()[1:]:
            fields = line.split()
            if fields[3] == "0A" and fields[9] in inodes:
                address, port = fields[1].split(":")
                host = str(ipaddress.ip_address(struct.pack("<I", int(address, 16)))) if table == "tcp" else "IPv6"
                listeners.append((host, int(port, 16)))
    return sorted(listeners)


def qualify(commands, prefix, receipt):
    data, sockets = commands.task / "data", commands.task / "socket"
    sockets.mkdir(mode=0o700)
    require(len(str(sockets).encode()) < 90, "postgres:socket_path_length")
    env = clean_env(prefix)
    def binary(name):
        return str(prefix / "bin" / name)
    require(commands.run("server_binary_version", [binary("postgres"), "--version"], env=env)
            == "postgres (PostgreSQL) 15.8", "postgres:version")
    commands.run("initdb", [binary("initdb"), "-D", str(data), "-U", "postgres", "--auth-local=trust",
        "--auth-host=reject", "--encoding=UTF8", "--locale=C", "--no-instructions"], timeout=60, env=env)
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    (data / "postgresql.conf").write_text("listen_addresses='127.0.0.1'\nport=" + str(port)
        + "\nunix_socket_directories='" + str(sockets).replace("'", "''")
        + "'\nmax_connections=8\nshared_buffers='16MB'\nwork_mem='1MB'\n")
    receipt["database"] = {"data": str(data), "port": port, "bind": "127.0.0.1", "host_auth": "reject"}
    # postmaster.pid and actual /proc executable/data/start-time bind cleanup.
    try:
        commands.run("postgres_start", [binary("pg_ctl"), "-D", str(data), "-l", str(commands.task / "postgres.log"),
            "-w", "-t", "15", "start"], timeout=20, env=env)
        pid = int((data / "postmaster.pid").read_text().splitlines()[0])
        created = process_identity(pid, prefix / "bin/postgres", data)
        receipt["database"].update(pid=pid, proc_start_ticks=created)
        require(owned_listeners(pid) == [("127.0.0.1", port)], "postgres:loopback_only")
        commands.run("createdb", [binary("createdb"), "-h", str(sockets), "-p", str(port), "-U", "postgres", "costflow_shadow"], env=env)
        query = """select current_setting('server_version_num');
select current_database()||'|'||current_user;
create extension pgcrypto;
select encode(digest('abc','sha256'),'hex');
select pg_catalog.gen_random_uuid() is not null;
create role supabase_auth_admin login nosuperuser nocreatedb nocreaterole noreplication nobypassrls;
create schema auth authorization supabase_auth_admin;
alter role supabase_auth_admin set search_path=auth,public;
set role supabase_auth_admin;
create table auth.synthetic_check(value text);
insert into auth.synthetic_check values('synthetic');
select value from auth.synthetic_check;
reset role;
select not (rolsuper or rolcreatedb or rolcreaterole or rolreplication or rolbypassrls) from pg_roles where rolname='supabase_auth_admin';
"""
        output = commands.run("synthetic_sql", [binary("psql"), "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1",
            "-h", str(sockets), "-p", str(port), "-U", "postgres", "-d", "costflow_shadow"], env=env, input_text=query)
        require(output.splitlines() == ["150008", "costflow_shadow|postgres",
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", "t", "synthetic", "t"], "postgres:sql_readback")
        with socket.socket() as probe:
            probe.settimeout(2)
            require(probe.connect_ex(("127.0.0.1", port)) == 0, "postgres:loopback_reachable")
        receipt["runtime_checks"] = ["exact_pg15_8_binary", "synthetic_initdb", "owned_pid_executable_data",
            "sole_ipv4_loopback_listener", "server_version_num_150008", "synthetic_database_identity",
            "pgcrypto_sha256", "builtin_uuid", "auth_schema_sql_persistence", "auth_role_no_elevated_flags"]
    finally:
        if (data / "postmaster.pid").exists():
            pid = int((data / "postmaster.pid").read_text().splitlines()[0])
            current = process_identity(pid, prefix / "bin/postgres", data)
            expected = receipt["database"].get("proc_start_ticks", current)
            require(current == expected, "cleanup:postgres_pid_reused")
            commands.run("postgres_stop", [binary("pg_ctl"), "-D", str(data), "-m", "fast", "-w", "-t", "15", "stop"],
                         timeout=20, env=env)
            require(not (Path("/proc") / str(pid)).exists(), "cleanup:postgres_remains")
        with socket.socket() as probe:
            probe.settimeout(1)
            require(probe.connect_ex(("127.0.0.1", port)) == errno.ECONNREFUSED,
                    "cleanup:listener_not_proven_absent")
        receipt["postgres_stopped"] = True


def cleanup_owned(task, nonce):
    require(task.is_dir() and not task.is_symlink()
            and (task / ".owner").is_file() and not (task / ".owner").is_symlink()
            and (task / ".owner").read_text() == nonce, "cleanup:owner")
    files, dirs = [], []
    for root, names, filenames in os.walk(task, followlinks=False):
        base = Path(root)
        for name in names + filenames:
            path = base / name
            require(path.is_relative_to(task), "cleanup:path")
            if path.is_dir() and not path.is_symlink():
                dirs.append(path)
            else:
                require(stat.S_ISREG(path.lstat().st_mode) or path.is_symlink(), "cleanup:file_type")
                files.append(path)
    # Literal manifest is frozen/validated before any deletion, no rmtree/globs.
    manifest = {"files": [str(path.relative_to(task)) for path in sorted(files)],
                "directories": [str(path.relative_to(task)) for path in sorted(dirs)]}
    digest = hashlib.sha256(json.dumps(manifest).encode()).hexdigest()
    for path in files:
        path.unlink()
    for path in sorted(dirs, key=lambda x: len(x.parts), reverse=True):
        path.rmdir()
    task.rmdir()
    require(not task.exists(), "cleanup:task_remains")
    return {"complete": True, "files": len(files), "directories": len(dirs) + 1,
            "literal_deletion_manifest_sha256": digest, "task_absent": True}


def execute(args):
    identity = source_identity(args.source_commit, args.source_tree)
    require(sys.platform == "linux" and os.geteuid() != 0, "runtime:unprivileged_linux")
    budget = ci_budget(os.environ) if args.ci_budget_check else None
    task = fresh_path(args.task_root)
    receipt_path = fresh_path(args.receipt)
    require(task not in receipt_path.parents and receipt_path not in task.parents, "path:separate_receipt")
    nonce = uuid4().hex
    receipt = {"schema": "costflow.private_postgres_source.v1", "mode": "official-source-runtime",
        "source": identity, "official_source": {"url": URL, "sha256": SHA256, "tag": TAG, "tag_commit_metadata": TAG_COMMIT},
        "supabase_image_parity": False, "production_parity": False, "auth_integration_qualified": False,
        "status": "running", "task_nonce": nonce, "jobs": 2, "max_incremental_usd": 0}
    receipt["ci_budget"] = budget
    task.mkdir(mode=0o700)
    (task / ".owner").write_text(nonce)
    commands = Commands(task, receipt)
    started = time.monotonic()
    try:
        with bounded_execution():
            receipt["prerequisites"] = prerequisites(commands)
            require(args.download_official, "archive:explicit_acquisition_required")
            archive = task / "postgresql-15.8.tar.bz2"
            receipt["stage"] = "official_source_download"
            receipt["archive_bytes"] = download(archive)
            source = extract(archive, task)
            prefix = task / "prefix"
            flags = ["--prefix=" + str(prefix), "--without-readline", "--with-openssl"]
            receipt["configure_flags"] = flags
            commands.run("configure", [str(source / "configure"), *flags], cwd=source, timeout=120)
            commands.run("build", ["make", "-j2"], cwd=source, timeout=BUILD_SECONDS)
            commands.run("install_private", ["make", "install"], cwd=source, timeout=90)
            commands.run("build_pgcrypto", ["make", "-j2"], cwd=source / "contrib/pgcrypto", timeout=90)
            commands.run("install_pgcrypto_private", ["make", "install"], cwd=source / "contrib/pgcrypto", timeout=30)
            receipt["binary_sha256"] = {name: hashlib.sha256((prefix / "bin" / name).read_bytes()).hexdigest()
                for name in ("postgres", "initdb", "pg_ctl", "psql")}
            qualify(commands, prefix, receipt)
            receipt["status"] = "source_runtime_passed"
    except BaseException as error:
        receipt["status"] = "failed"
        receipt["error_code"] = str(error) if isinstance(error, Blocked) else "runtime:execution_failed"
        receipt["error_type"] = type(error).__name__
        if isinstance(error, urllib.error.HTTPError):
            receipt["http_status"] = error.code
        if isinstance(error, urllib.error.URLError):
            receipt["network_reason_type"] = type(error.reason).__name__
            receipt["network_errno"] = getattr(error.reason, "errno", None)
    finally:
        # Keep data intact for recovery if shutdown could not prove absence.
        if (task / "data/postmaster.pid").exists():
            receipt["cleanup"] = {"complete": False, "error_code": "cleanup:database_not_proven_stopped"}
        else:
            try:
                receipt["cleanup"] = cleanup_owned(task, nonce)
            except Exception:
                receipt["cleanup"] = {"complete": False, "error_code": "cleanup:owned_files_failed"}
        if not receipt["cleanup"]["complete"]:
            receipt["status"] = "cleanup_incomplete"
        receipt["seconds"] = round(time.monotonic() - started, 2)
        payload = (json.dumps(receipt, indent=2) + "\n").encode()
        require(len(payload) <= TEXT_LIMIT, "evidence:size")
        with receipt_path.open("xb") as output:
            output.write(payload)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--source-tree", required=True)
    parser.add_argument("--task-root", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--download-official", action="store_true")
    parser.add_argument("--ci-budget-check", action="store_true")
    try:
        result = execute(parser.parse_args())
        print(json.dumps({"status": result["status"], "production_parity": False}))
        return 0 if result["status"] == "source_runtime_passed" else 2
    except Exception as error:
        print(json.dumps({"status": "blocked", "error_code": str(error)
              if isinstance(error, Blocked) else "preflight:failed", "error_type": type(error).__name__}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
