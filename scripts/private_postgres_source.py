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
import math
import os
import re
import resource
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from urllib.parse import urlencode
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
URL = "https://ftp.postgresql.org/pub/source/v15.8/postgresql-15.8.tar.bz2"
SHA256 = "4403515f9a69eeb3efebc98f30b8c696122bfdf895e92b3b23f5b8e769edcb6a"
TAG = "REL_15_8"
TAG_COMMIT = "3cc5e51ab4507b33acc82684b7d79ac43b8a6b5d"
TOOLS = ("gcc", "make", "perl", "pkg-config")
BUILD_SECONDS = 1200
TOTAL_SECONDS = 1440
CLEANUP_RESERVE_SECONDS = 30
TEXT_LIMIT = 2 * 1024**2
ACTIVATION_REF = "refs/heads/cloud/private-postgres-qualify-20261002"
CANCEL_SIGNALS = (signal.SIGALRM, signal.SIGTERM, signal.SIGINT)
CHILD_EXEC = ("import os,signal,sys; "
              "signal.pthread_sigmask(signal.SIG_SETMASK,{int(x) for x in sys.argv[1].split(',') if x}); "
              "os.execvpe(sys.argv[2],sys.argv[2:],os.environ)")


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


def ci_budget(env, now=None, *, expected_ref=ACTIVATION_REF):
    now = now or datetime.now(UTC)
    require(re.fullmatch(r"refs/heads/cloud/[a-z0-9][a-z0-9/_-]*", expected_ref) is not None,
            "ci:reviewed_cloud_ref")
    require(env.get("GITHUB_ACTIONS") == "true" and env.get("GITHUB_REPOSITORY") == "justintanghx/CostFlow"
            and env.get("GITHUB_REF") == expected_ref and env.get("GITHUB_RUN_ATTEMPT") == "1",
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
    return {"reviewed_utc": reviewed.isoformat(), "approved_ci_ref": expected_ref,
            "free_minutes": minutes, "free_storage_mib": storage,
            "worst_job_minutes": 30, "text_max_bytes": TEXT_LIMIT, "retention_days": 1,
            "max_incremental_usd": 0, "stop_usage_zero_usd": True,
            "account_settings_verified_by_parent": True, "live_billing_api_queried": False}


@contextmanager
def defer_cancellation(*, on_cancel=None):
    """Defer cancellation; an observer also protects against unmasked threads.

    The opt-in observer runs without raising and records cancellation before
    receipt persistence. Existing mask-only callers still receive the prior
    mask for child exec. Python handlers are replayed after the protected work.
    """
    if on_cancel is None:
        previous = signal.pthread_sigmask(signal.SIG_BLOCK, CANCEL_SIGNALS)
        try:
            yield previous
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous)
        return
    require(threading.current_thread() is threading.main_thread(), "runtime:cancellation_main_thread_required")
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, CANCEL_SIGNALS)
    handlers, delivered = {}, set()
    active_error = None
    def deferred(signum, _frame):
        delivered.add(signum)
        on_cancel(signum)
    try:
        for sig in CANCEL_SIGNALS:
            handler = signal.getsignal(sig)
            if callable(handler):
                handlers[sig] = handler
                signal.signal(sig, deferred)
        yield previous
    except BaseException as error:
        active_error = error
        raise
    finally:
        delivery_error = None
        try:
            try:
                for sig in sorted(signal.sigpending().intersection(CANCEL_SIGNALS)):
                    on_cancel(sig)
            except BaseException as error:
                delivery_error = error
            finally:
                for sig, handler in handlers.items():
                    # A signal can raise during signal.signal after some
                    # handlers were restored. Always finish the other slots;
                    # retry a slot only if readback still shows it changed.
                    for _attempt in range(2):
                        try:
                            signal.signal(sig, handler)
                            break
                        except BaseException as error:
                            if delivery_error is None:
                                delivery_error = error
                            if signal.getsignal(sig) is handler:
                                break
        finally:
            try:
                signal.pthread_sigmask(signal.SIG_SETMASK, previous)
            except BaseException as error:
                if delivery_error is None:
                    delivery_error = error
        try:
            # Another thread can consume the process-pending signal even while
            # this thread masks it. sigpending alone cannot detect that request.
            for sig in sorted(delivered):
                handlers[sig](sig, None)
        except BaseException as error:
            if delivery_error is None:
                delivery_error = error
        if delivery_error is not None:
            if active_error is not None:
                # Cancellation delivery must not conceal a receipt/cleanup
                # failure already raised by the protected work.
                raise active_error from None
            raise delivery_error from None


@contextmanager
def bounded_resources():
    # Soft limits inherit through the exec wrapper and compiler descendants.
    bounds = {resource.RLIMIT_AS: 2 * 1024**3, resource.RLIMIT_CPU: BUILD_SECONDS,
              resource.RLIMIT_CORE: 0}
    previous = {key: resource.getrlimit(key) for key in bounds}
    affinity = os.sched_getaffinity(0)
    try:
        for key, maximum in bounds.items():
            soft, hard = previous[key]
            cap = min(maximum, hard) if hard != resource.RLIM_INFINITY else maximum
            cap = min(cap, soft) if soft != resource.RLIM_INFINITY else cap
            resource.setrlimit(key, (cap, hard))
        os.sched_setaffinity(0, sorted(affinity)[:2])
        yield {"per_process_address_space_bytes": resource.getrlimit(resource.RLIMIT_AS)[0],
               "per_process_cpu_seconds": resource.getrlimit(resource.RLIMIT_CPU)[0],
               "core_dump_bytes": 0, "cpu_affinity_count": len(os.sched_getaffinity(0)),
               "aggregate_memory_limit": False}
    finally:
        for key, pair in previous.items():
            resource.setrlimit(key, pair)
        os.sched_setaffinity(0, affinity)


@contextmanager
def bounded_execution(work_deadline=None):
    def interrupted(signum, frame):
        raise Blocked("runtime:deadline" if signum == signal.SIGALRM else "runtime:interrupted")
    watched = CANCEL_SIGNALS
    old_timer = signal.getitimer(signal.ITIMER_REAL)
    started = time.monotonic()
    delay = (TOTAL_SECONDS - CLEANUP_RESERVE_SECONDS if work_deadline is None
             else work_deadline - started)
    require(delay > 0, "runtime:deadline")
    handlers = {sig: signal.signal(sig, interrupted) for sig in watched}
    signal.setitimer(signal.ITIMER_REAL, min(delay, old_timer[0]) if old_timer[0] > 0 else delay)
    try:
        yield
    finally:
        with defer_cancellation():
            signal.setitimer(signal.ITIMER_REAL, 0)
            elapsed = time.monotonic() - started
            if old_timer[0] == 0 or elapsed < old_timer[0]:
                # A source alarm that expires during masked cleanup must not
                # be delivered to an unrelated restored/default outer handler.
                while signal.sigtimedwait({signal.SIGALRM}, 0) is not None:
                    pass
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
            remaining = max(0.000001, old_timer[0] - elapsed) if old_timer[0] > 0 else 0
            signal.setitimer(signal.ITIMER_REAL, remaining, old_timer[1])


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
        self.work_deadline = self.deadline - CLEANUP_RESERVE_SECONDS
        self.processes = []
        self.birth = {}
        self.descendants = {}
        # The fresh task root cannot be used by a process born before this invocation.
        self.invocation_ticks = int(time.clock_gettime(time.CLOCK_BOOTTIME) * os.sysconf("SC_CLK_TCK"))
        self.spawn_uncertain = False
        self.cleanup_failed = False

    def _register(self, proc, stage):
        self.processes.append((proc, stage))
        fields = (Path("/proc") / str(proc.pid) / "stat").read_text().rsplit(")", 1)[1].split()
        require(fields[2:4] == [str(proc.pid), str(proc.pid)], "spawn:private_session")
        self.birth[proc.pid] = fields[19]

    def spawn(self, stage, args, *, output, cwd=None, env=None, input_text=None):
        require(bool(args) and all(isinstance(x, str) and "\x00" not in x for x in args), "command:argv")
        require(not self.spawn_uncertain, "spawn:previous_uncertainty")
        proc = None
        try:
            with defer_cancellation() as previous:
                # If Popen itself fails ambiguously, owned files must be kept.
                self.spawn_uncertain = True
                mask = ",".join(str(int(sig)) for sig in sorted(previous))
                proc = subprocess.Popen([sys.executable, "-I", "-B", "-c", CHILD_EXEC, mask, *args],
                    cwd=cwd or self.task, env=env or clean_env(),
                    stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
                    stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
                self._register(proc, stage)
                self.spawn_uncertain = False
            return proc
        except BaseException:
            # Includes a pending signal raised while the old mask is restored.
            if proc is not None:
                self.stop(proc, stage)
            raise

    @staticmethod
    def group_absent(pid):
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return True
        return False

    def remember_owned_processes(self):
        """Private executable/cwd scope, including PG workers in other sessions.

        Do not inspect unrelated argv or signal unrelated PostgreSQL processes.
        Known identities remain tracked after exit, including orphaned zombies.
        """
        found = {}
        for proc in Path("/proc").iterdir():
            require(time.monotonic() < self.deadline, "cleanup:deadline")
            if not proc.name.isdigit() or int(proc.name) == os.getpid():
                continue
            try:
                if proc.stat().st_uid != os.geteuid():
                    continue
                ticks = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
                if int(ticks) < self.invocation_ticks:
                    continue
                pid = int(proc.name)
                if pid in self.birth:
                    require(self.birth[pid] == ticks, "cleanup:pid_reused")
                    self.descendants[pid] = ticks
                    found[pid] = ticks
                    continue
                try:
                    executable = (proc / "exe").resolve(strict=True)
                    cwd = (proc / "cwd").resolve(strict=True)
                except FileNotFoundError:
                    # Dead/zombie identities already recorded remain in descendants.
                    continue
                if not (executable.is_relative_to(self.task) or cwd.is_relative_to(self.task)):
                    continue
                require(pid not in self.descendants or self.descendants[pid] == ticks, "cleanup:descendant_pid_reused")
                self.descendants[pid] = ticks
                found[pid] = ticks
            except (FileNotFoundError, ProcessLookupError):
                continue
        return found

    @staticmethod
    def signal_owned_pid(pid, ticks, sig):
        require(hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"), "cleanup:pidfd_unavailable")
        try:
            descriptor = os.pidfd_open(pid, 0)
        except ProcessLookupError:
            return
        try:
            # Identity is checked after opening the stable process handle.
            current = (Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[19]
            require(current == ticks, "cleanup:descendant_pid_reused")
            signal.pidfd_send_signal(descriptor, sig)
        except (FileNotFoundError, ProcessLookupError):
            pass
        finally:
            os.close(descriptor)

    def stop_descendants(self):
        # A foreground postmaster creates separate sessions for its workers.
        # Kill only individually verified task-owned identities; never a global PG group.
        self.remember_owned_processes()
        for sig in (signal.SIGTERM, signal.SIGKILL):
            self.remember_owned_processes()
            for pid, ticks in self.descendants.copy().items():
                proc = Path("/proc") / str(pid)
                if not proc.exists():
                    continue
                self.signal_owned_pid(pid, ticks, sig)
            deadline = min(self.deadline, time.monotonic() + 5)
            while time.monotonic() < deadline:
                remaining = self.remember_owned_processes()
                if not remaining and all(not (Path("/proc") / str(pid)).exists() for pid in self.descendants):
                    return
                time.sleep(0.05)
        raise Blocked("cleanup:detached_process_absence_unproven")

    def stop(self, proc, stage):
        with defer_cancellation():
            try:
                try:
                    self.remember_owned_processes()
                except BaseException as error:
                    self.cleanup_failed = True
                    self.receipt.setdefault("cleanup_errors", []).append({"stage": "owned_inventory",
                        "type": type(error).__name__, "errno": getattr(error, "errno", None)})
                def send(sig):
                    current = Path("/proc") / str(proc.pid) / "stat"
                    if current.exists() and proc.pid in self.birth:
                        require(current.read_text().rsplit(")", 1)[1].split()[19] == self.birth[proc.pid],
                                "cleanup:pid_reused")
                    try:
                        os.killpg(proc.pid, sig)
                    except ProcessLookupError:
                        pass
                if not self.group_absent(proc.pid):
                    send(signal.SIGINT if stage == "postgres_foreground" else signal.SIGTERM)
                try:
                    proc.wait(timeout=self.remaining_cleanup(5))
                except subprocess.TimeoutExpired:
                    if not self.group_absent(proc.pid):
                        send(signal.SIGKILL)
                    proc.wait(timeout=self.remaining_cleanup(5))
                if not self.group_absent(proc.pid):
                    send(signal.SIGKILL)
                deadline = min(self.deadline, time.monotonic() + 5)
                while not self.group_absent(proc.pid) and time.monotonic() < deadline:
                    time.sleep(0.05)
                require(proc.returncode is not None and not (Path("/proc") / str(proc.pid)).exists()
                        and self.group_absent(proc.pid), "cleanup:process_or_group_remains")
                # Postmaster workers use separate sessions. An abnormal exit
                # cannot prove that every forked worker was reaped: keep files.
                require(stage != "postgres_foreground" or proc.returncode == 0,
                        "cleanup:postmaster_abnormal_exit")
            except BaseException:
                self.cleanup_failed = True
                # Even after the proof/wait budget is exhausted, attempt the
                # already-owned group's termination; do not delete its files.
                try:
                    if not self.group_absent(proc.pid):
                        send(signal.SIGKILL)
                except BaseException:
                    pass
                raise

    def remaining_cleanup(self, maximum):
        remaining = self.deadline - time.monotonic()
        require(remaining > 0, "cleanup:deadline")
        return min(maximum, remaining)

    def cleanup_processes(self):
        with defer_cancellation():
            for proc, stage in reversed(self.processes):
                try:
                    self.stop(proc, stage)
                except BaseException as error:
                    self.cleanup_failed = True
                    self.receipt.setdefault("cleanup_errors", []).append({"stage": "stop_registered",
                        "type": type(error).__name__, "code": str(error) if isinstance(error, Blocked) else None})
            try:
                self.stop_descendants()
            except BaseException as error:
                self.cleanup_failed = True
                self.receipt.setdefault("cleanup_errors", []).append({"stage": "stop_detached",
                    "type": type(error).__name__, "code": str(error) if isinstance(error, Blocked) else None})
            require(not self.spawn_uncertain and not self.cleanup_failed, "cleanup:process_absence_unproven")
            require(all(proc.returncode is not None and not (Path("/proc") / str(proc.pid)).exists()
                        and self.group_absent(proc.pid) for proc, _ in self.processes),
                    "cleanup:process_absence_unproven")
            self.receipt["owned_processes_absent"] = True
            self.receipt["owned_process_groups_absent"] = True
            self.receipt["owned_detached_processes_absent"] = True
            self.receipt["observed_owned_process_count"] = len(self.descendants)

    def run(self, stage, args, *, cwd=None, timeout=30, env=None, input_text=None):
        require(all(isinstance(x, str) and "\x00" not in x for x in args), "command:argv")
        remaining = self.work_deadline - time.monotonic()
        require(remaining > 0, "runtime:deadline")
        self.receipt["stage"] = stage
        log = self.task / (stage + ".log")
        start = time.monotonic()
        with log.open("wb") as output:
            proc = None
            try:
                proc = self.spawn(stage, args, output=output, cwd=cwd, env=env, input_text=input_text)
                proc.communicate(None if input_text is None else input_text.encode(),
                                 timeout=min(timeout, remaining))
            except BaseException:
                raise Blocked(stage + ":timeout_or_interrupted") from None
            finally:
                if proc is not None:
                    self.stop(proc, stage)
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


def wait_postgres(commands, proc, binary, data, port, *, timeout=15):
    deadline = min(commands.work_deadline, time.monotonic() + timeout)
    while time.monotonic() < deadline:
        require(proc.poll() is None, "postgres:foreground_exited")
        pidfile = data / "postmaster.pid"
        if pidfile.exists():
            rows = pidfile.read_text().splitlines()
            if len(rows) < 8 or not rows[0].isdigit() or rows[7].strip() != "ready":
                time.sleep(0.05)
                continue
            require(int(rows[0]) == proc.pid, "postgres:pidfile_identity")
            created = process_identity(proc.pid, binary, data)
            require(created == commands.birth[proc.pid], "postgres:start_identity")
            listeners = owned_listeners(proc.pid)
            require(not listeners or listeners == [("127.0.0.1", port)], "postgres:loopback_only")
            if listeners:
                return created
        time.sleep(0.05)
    raise Blocked("postgres:startup_timeout")


@dataclass(frozen=True)
class PostgresEndpoint:
    """No passwords, auth roles/schemas or provider behavior belong to this API."""

    host: str
    port: int
    socket_dir: Path
    prefix: Path
    postgres_pid: int
    source: dict
    host_auth: str
    database: str = "costflow_shadow"
    admin_user: str = "postgres"
    work_deadline: float = 0
    cleanup_deadline: float = 0
    proc_start_ticks: str = ""
    provenance: dict = field(default_factory=dict)
    _commands: object = field(default=None, repr=False, compare=False)
    _proc: object = field(default=None, repr=False, compare=False)

    def verify_live(self):
        require(self._proc is not None and self._proc.poll() is None, "postgres:foreground_exited")
        require(time.monotonic() < self.work_deadline, "runtime:deadline")
        data = self._commands.task / "data"
        ticks = process_identity(self.postgres_pid, self.prefix / "bin/postgres", data)
        require(ticks == self.proc_start_ticks == self._commands.birth[self.postgres_pid],
                "postgres:start_identity")
        require(owned_listeners(self.postgres_pid) == [(self.host, self.port)], "postgres:loopback_only")
        return {"pid": self.postgres_pid, "proc_start_ticks": ticks,
                "executable": str(self.prefix / "bin/postgres"), "data": str(data),
                "listeners": [[self.host, self.port]], "server_version_num": 150008}

    @property
    def admin_dsn(self):
        query = urlencode({"host": str(self.socket_dir), "port": self.port,
                           "user": self.admin_user, "connect_timeout": 3})
        return "postgresql:///" + self.database + "?" + query

    def as_dict(self):
        return {"schema": "costflow.private_postgres_endpoint.v1", "host": self.host,
                "port": self.port, "socket_dir": str(self.socket_dir), "prefix": str(self.prefix),
                "postgres_pid": self.postgres_pid, "source": self.source.copy(),
                "host_auth": self.host_auth, "database": self.database,
                "admin_user": self.admin_user, "work_deadline": self.work_deadline,
                "cleanup_deadline": self.cleanup_deadline, "ownership": self.verify_live(),
                "fresh_database_verified": True, "provenance": self.provenance.copy()}


@contextmanager
def running_postgres(commands, prefix, receipt, *, host_auth="reject"):
    """Owned foreground lifetime; consumer shuts providers down before exit."""
    require(host_auth in ("reject", "loopback-scram"), "postgres:host_auth_profile")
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
        + "'\nmax_connections=16\nshared_buffers='16MB'\nwork_mem='1MB'\npassword_encryption='scram-sha-256'\n")
    if host_auth == "loopback-scram":
        hba = data / "pg_hba.conf"
        hba.write_text("host costflow_shadow all 127.0.0.1/32 scram-sha-256\n" + hba.read_text())
    receipt["database"] = {"data": str(data), "port": port, "bind": "127.0.0.1", "host_auth": host_auth}
    # Foreground ownership exists before any pidfile/listener can appear.
    proc = None
    try:
        with (commands.task / "postgres.log").open("wb") as output:
            proc = commands.spawn("postgres_foreground", [binary("postgres"), "-D", str(data)], output=output, env=env)
        receipt["database"].update(pid=proc.pid, foreground=True)
        created = wait_postgres(commands, proc, prefix / "bin/postgres", data, port)
        receipt["database"]["proc_start_ticks"] = created
        commands.run("createdb", [binary("createdb"), "-h", str(sockets), "-p", str(port), "-U", "postgres", "costflow_shadow"], env=env)
        output = commands.run("fresh_database_identity", [binary("psql"), "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1",
            "-h", str(sockets), "-p", str(port), "-U", "postgres", "-d", "costflow_shadow"], env=env,
            input_text="select current_setting('server_version_num');\nselect current_database()||'|'||current_user;\n"
            "select count(*) from pg_tables where schemaname in ('public','auth');\n"
            "select count(*) from pg_extension where extname='pgcrypto';\n")
        require(output.splitlines() == ["150008", "costflow_shadow|postgres", "0", "0"], "postgres:fresh_database")
        with socket.socket() as probe:
            probe.settimeout(2)
            require(probe.connect_ex(("127.0.0.1", port)) == 0, "postgres:loopback_reachable")
        receipt["fresh_database_verified"] = True
        yield PostgresEndpoint("127.0.0.1", port, sockets, prefix, proc.pid,
                               receipt["source"].copy(), host_auth, work_deadline=commands.work_deadline,
                               cleanup_deadline=commands.deadline, proc_start_ticks=created,
                               provenance={key: receipt[key] for key in ("official_source",
                                   "binary_sha256", "configure_flags", "resource_limits", "prerequisites") if key in receipt},
                               _commands=commands, _proc=proc)
    finally:
        if proc is not None:
            commands.stop(proc, "postgres_foreground")
        with socket.socket() as probe:
            probe.settimeout(1)
            require(probe.connect_ex(("127.0.0.1", port)) == errno.ECONNREFUSED,
                    "cleanup:listener_not_proven_absent")
        receipt["postgres_stopped"] = True


def qualify(commands, prefix, receipt):
    with running_postgres(commands, prefix, receipt) as endpoint:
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
        output = commands.run("synthetic_sql", [str(prefix / "bin/psql"), "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1",
            "-h", str(endpoint.socket_dir), "-p", str(endpoint.port), "-U", "postgres", "-d", "costflow_shadow"],
            env=clean_env(prefix), input_text=query)
        require(output.splitlines() == ["150008", "costflow_shadow|postgres",
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", "t", "synthetic", "t"], "postgres:sql_readback")
        receipt["runtime_checks"] = ["exact_pg15_8_binary", "synthetic_initdb", "owned_pid_executable_data",
            "sole_ipv4_loopback_listener", "server_version_num_150008", "synthetic_database_identity",
            "pgcrypto_sha256", "builtin_uuid", "auth_schema_sql_persistence", "auth_role_no_elevated_flags"]


def cleanup_owned(task, nonce, *, deadline=None):
    def within_deadline():
        require(deadline is None or time.monotonic() < deadline, "cleanup:deadline")
    within_deadline()
    require(task.is_dir() and not task.is_symlink()
            and (task / ".owner").is_file() and not (task / ".owner").is_symlink()
            and (task / ".owner").read_text() == nonce, "cleanup:owner")
    files, dirs = [], []
    for root, names, filenames in os.walk(task, followlinks=False):
        within_deadline()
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
        within_deadline()
        path.unlink()
    for path in sorted(dirs, key=lambda x: len(x.parts), reverse=True):
        within_deadline()
        path.rmdir()
    within_deadline()
    task.rmdir()
    require(not task.exists(), "cleanup:task_remains")
    return {"complete": True, "files": len(files), "directories": len(dirs) + 1,
            "literal_deletion_manifest_sha256": digest, "task_absent": True}


@contextmanager
def provisioned_source(args, receipt):
    """Shared acquisition/build/cleanup boundary for CLI and leased runtime."""
    identity = source_identity(args.source_commit, args.source_tree)
    require(sys.platform == "linux" and os.geteuid() != 0, "runtime:unprivileged_linux")
    require(len(list(Path("/proc/self/task").iterdir())) == 1, "runtime:single_thread_required")
    require(hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"), "runtime:pidfd_required")
    budget = ci_budget(os.environ, expected_ref=getattr(args, "ci_budget_ref", ACTIVATION_REF)) if args.ci_budget_check else None
    task = fresh_path(args.task_root)
    receipt_path = fresh_path(args.receipt)
    require(task not in receipt_path.parents and receipt_path not in task.parents, "path:separate_receipt")
    nonce = uuid4().hex
    receipt.update({"schema": "costflow.private_postgres_source.v1", "mode": "official-source-runtime",
        "source": identity, "official_source": {"url": URL, "sha256": SHA256, "tag": TAG, "tag_commit_metadata": TAG_COMMIT},
        "supabase_image_parity": False, "production_parity": False, "auth_integration_qualified": False,
        "status": "running", "task_nonce": nonce, "jobs": 2, "max_incremental_usd": 0})
    receipt["ci_budget"] = budget
    commands = Commands(task, receipt)
    reserve = getattr(args, "cleanup_reserve_seconds", CLEANUP_RESERVE_SECONDS)
    deadline = getattr(args, "absolute_deadline", None)
    require(isinstance(reserve, (int, float)) and math.isfinite(reserve)
            and CLEANUP_RESERVE_SECONDS <= reserve <= 300, "runtime:cleanup_reserve")
    if deadline is not None:
        require(isinstance(deadline, (int, float)) and math.isfinite(deadline)
                and time.monotonic() < deadline <= commands.deadline, "runtime:absolute_deadline")
        commands.deadline = deadline
    commands.work_deadline = commands.deadline - reserve
    require(time.monotonic() < commands.work_deadline, "runtime:deadline")
    receipt["deadlines"] = {"work_monotonic": commands.work_deadline,
                            "cleanup_monotonic": commands.deadline, "cleanup_reserve_seconds": reserve}
    task.mkdir(mode=0o700)
    (task / ".owner").write_text(nonce)
    started = time.monotonic()
    with bounded_execution(commands.work_deadline):
        try:
            with bounded_resources() as limits:
                receipt["resource_limits"] = limits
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
                yield commands, prefix
                if receipt["status"] == "running":
                    receipt["status"] = "source_context_completed"
        except BaseException as error:
            receipt["status"] = "failed"
            receipt["error_code"] = str(error) if isinstance(error, Blocked) else "runtime:execution_failed"
            receipt["error_type"] = type(error).__name__
            if isinstance(error, urllib.error.HTTPError):
                receipt["http_status"] = error.code
            if isinstance(error, urllib.error.URLError):
                receipt["network_reason_type"] = type(error.reason).__name__
                receipt["network_errno"] = getattr(error.reason, "errno", None)
            raise
        finally:
            # A missing pidfile/closed port never authorizes directory deletion.
            # Mask repeated cancellation through termination, proof and receipt.
            with defer_cancellation():
                # Cleanup has its own absolute total-deadline checks. A work
                # alarm must not interrupt its reserved window after receipt.
                signal.setitimer(signal.ITIMER_REAL, 0)
                while signal.sigtimedwait({signal.SIGALRM}, 0) is not None:
                    pass
                try:
                    commands.cleanup_processes()
                except BaseException:
                    receipt["cleanup"] = {"complete": False, "error_code": "cleanup:owned_resources_unproven",
                                          "owned_files_preserved": True}
                else:
                    try:
                        receipt["cleanup"] = cleanup_owned(task, nonce, deadline=commands.deadline)
                    except BaseException:
                        receipt["cleanup"] = {"complete": False, "error_code": "cleanup:owned_files_failed",
                                              "partial_deletion_possible": True}
                if not receipt["cleanup"]["complete"]:
                    receipt["status"] = "cleanup_incomplete"
                receipt["seconds"] = round(time.monotonic() - started, 2)
                if time.monotonic() > commands.deadline and receipt["status"] != "cleanup_incomplete":
                    receipt["status"] = "failed"
                    receipt["error_code"] = "runtime:deadline"
                payload = (json.dumps(receipt, indent=2) + "\n").encode()
                require(len(payload) <= TEXT_LIMIT, "evidence:size")
                with receipt_path.open("xb") as output:
                    output.write(payload)
                require(receipt["cleanup"]["complete"], "cleanup:owned_resources_unproven")
                require(time.monotonic() <= commands.deadline, "runtime:deadline")


@contextmanager
def owned_source_postgres(args, *, host_auth="loopback-scram"):
    """Build and lease an empty synthetic database; receipt is written on exit.

    Required args: source_commit/tree, fresh outside-source task_root/receipt,
    download_official, ci_budget_check, optional explicitly reviewed ci_budget_ref.
    Runs in a standalone Linux interpreter with pidfd bindings, remaining
    single-threaded throughout the lease. Use --serve for threaded/async clients.
    Auth providers/roles/passwords/schemas are entirely owned by the caller.
    """
    require(getattr(args, "cleanup_reserve_seconds", 120) >= 120, "runtime:lease_cleanup_reserve")
    if not hasattr(args, "cleanup_reserve_seconds"):
        args.cleanup_reserve_seconds = 120
    receipt = {}
    with provisioned_source(args, receipt) as (commands, prefix):
        receipt["mode"] = "official-source-owned-context"
        with running_postgres(commands, prefix, receipt, host_auth=host_auth) as endpoint:
            receipt["endpoint_ready"] = True
            yield endpoint


def execute(args):
    receipt = {}
    try:
        with provisioned_source(args, receipt) as (commands, prefix):
            qualify(commands, prefix, receipt)
            receipt["status"] = "source_runtime_passed"
    except BaseException:
        # Preflight/receipt failures still propagate; an already recorded failed
        # qualification retains the CLI's unambiguous nonzero result contract.
        if not receipt or not args.receipt.is_file() or receipt["status"] not in ("failed", "cleanup_incomplete"):
            raise
    return receipt


def serve(args, *, input_stream=None, output_stream=None):
    """Bounded ready/stop JSON over caller-owned pipes; no auth harness logic."""
    input_stream = input_stream if input_stream is not None else sys.stdin.buffer
    output_stream = output_stream if output_stream is not None else sys.stdout
    def emit(payload):
        encoded = json.dumps(payload)
        require(len(encoded.encode()) <= 4096, "supervisor:reply_size")
        output_stream.write(encoded + "\n")
        output_stream.flush()
    with owned_source_postgres(args, host_auth=args.host_auth) as endpoint:
        emit({"schema": "costflow.private_postgres_control.v1", "status": "ready",
              "endpoint": endpoint.as_dict()})
        for _ in range(128):
            line = input_stream.readline(257)
            require(bool(line), "supervisor:parent_eof")
            require(len(line) <= 256 and line.endswith(b"\n"), "supervisor:control_size")
            try:
                command = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                raise Blocked("supervisor:invalid_control") from None
            require(command in ({"command": "stop"}, {"command": "verify"}), "supervisor:invalid_control")
            if command == {"command": "stop"}:
                break
            emit({"schema": "costflow.private_postgres_control.v1",
                  "status": "verified", "ownership": endpoint.verify_live()})
        else:
            raise Blocked("supervisor:control_count")
    emit({"schema": "costflow.private_postgres_control.v1", "status": "stopped",
          "cleanup_complete": True, "receipt": str(args.receipt)})
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--source-tree", required=True)
    parser.add_argument("--task-root", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--download-official", action="store_true")
    parser.add_argument("--ci-budget-check", action="store_true")
    parser.add_argument("--ci-budget-ref", default=ACTIVATION_REF,
                        help="Explicit reviewed cloud activation ref; defaults to historical PG-only ref.")
    parser.add_argument("--absolute-deadline", type=float, help="Caller monotonic deadline; may only shorten 24 minutes.")
    parser.add_argument("--cleanup-reserve-seconds", type=float, default=None)
    parser.add_argument("--serve", action="store_true", help="Hold empty owned PG for caller's native auth adapter.")
    parser.add_argument("--host-auth", choices=("reject", "loopback-scram"), default="loopback-scram")
    try:
        args = parser.parse_args()
        if args.cleanup_reserve_seconds is None:
            args.cleanup_reserve_seconds = 120 if args.serve else CLEANUP_RESERVE_SECONDS
        if args.serve:
            return serve(args)
        result = execute(args)
        print(json.dumps({"status": result["status"], "production_parity": False}))
        return 0 if result["status"] == "source_runtime_passed" else 2
    except Exception as error:
        print(json.dumps({"status": "blocked", "error_code": str(error)
              if isinstance(error, Blocked) else "preflight:failed", "error_type": type(error).__name__}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
