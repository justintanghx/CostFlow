"""Directed synthetic probes of the retained helper; no database/container/image.

Called by native_same_host_supabase_recovery.py --batch-controls. The parent
stays outside the owned groups. Only test observation and shorter work_deadline
are supplied to the real envelope; its limits/watch/kill/release remain intact.
"""

import fcntl
import json
import os
import re
import resource
import signal
import stat
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from tests import native_same_host_supabase_recovery as base

restore = base.restore
ROOT = base.ROOT
CASES = {"limits": 35, "controller-loss": 15, "short-deadline": 8, "worker-oom": 20}
CHECKS = ("native_limit_readback", "go_startup_in_worker", "cpu_throttled", "pids_exhausted",
          "native_sparse_file_limit", "controller_sigkill", "lock_held_through_controller_loss",
          "short_deadline_expired", "worker_group_oom", "watchdog_survived",
          "owned_groups_processes_absent", "owned_fixture_absent")
REPORT_MAX = 16 * 1024
ENV = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}


def plan():
    return {"schema": "costflow.native_batch_controls_plan.v1", "manual_only": True,
            "job_minutes": 10, "case_work_seconds": CASES, "cleanup_seconds": 90,
            "helper_memory_bytes": restore.HELPER_MEMORY_BYTES, "worker_memory_bytes": restore.HELPER_WORKER_BYTES,
            "watchdog_memory_bytes": restore.HELPER_WATCHDOG_BYTES, "helper_cpu": "100000 100000",
            "helper_pids": 64, "worker_pids": 56, "watchdog_pids": 8, "swap_bytes": 0,
            "memory_floor_bytes": 2560 * base.MIB, "root_floor_bytes": 12 * base.GIB + 256 * base.MIB,
            "swap_floor_bytes": 32 * base.MIB, "fixture_file_limit_bytes": 16 * base.MIB,
            "fixture_allocated_bytes_ceiling": base.MIB, "anonymous_spool_ceiling_bytes": 32 * base.MIB,
            "coordinator_address_space_bytes": restore.HELPER_WORKER_BYTES, "report_bytes": REPORT_MAX,
            "total_coordinator_and_helper_reserve_bytes": restore.HELPER_RESERVE_BYTES + restore.HELPER_WORKER_BYTES,
            "artifact_reservation_bytes": base.MIB, "retention_days": 1,
            "image_pulls": 0, "containers": 0, "databases": 0,
            "real_900second_elapsed_verified": False, "production_restore_accepted": False}


def reviewed(environment, now=None):
    now = now or datetime.now(UTC)
    base.require(all(environment.get(k) == v for k, v in {
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "justintanghx/CostFlow",
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx",
        "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64",
        "CF_ZERO_INCREMENTAL_SPEND": "true"}.items()), "controls_reviewed_manual_host_required")
    for key, length in (("CF_SOURCE_SHA", 40), ("CF_SOURCE_TREE", 40), ("CF_ENTRY_SHA", 40),
                        ("CF_ZERO_SPEND_EVIDENCE_SHA256", 64)):
        base.require(re.fullmatch("[0-9a-f]{" + str(length) + "}", environment.get(key, "")),
                     "controls_full_identity_required")
    base.require(environment.get("GITHUB_WORKFLOW_SHA") == environment["CF_ENTRY_SHA"]
                 and environment.get("GITHUB_SHA") == environment["CF_ENTRY_SHA"]
                 and environment.get("GITHUB_REF", "").startswith("refs/heads/prep/"), "controls_entry_identity")
    stamp = datetime.fromisoformat(environment.get("CF_BUDGET_REVIEWED_AT", "").replace("Z", "+00:00"))
    base.require(stamp.tzinfo is not None and 0 <= (now - stamp).total_seconds() <= 3600,
                 "controls_fresh_budget_required")
    for key, floor in (("CF_INCLUDED_MINUTES", 10), ("CF_INCLUDED_ARTIFACT_BYTES", base.MIB)):
        value = environment.get(key, "")
        base.require(re.fullmatch("[0-9]{1,18}", value) and floor <= int(value) <= 2**60,
                     "controls_included_allowance_required")
    base.require(re.fullmatch("[1-9][0-9]{0,19}", environment.get("GITHUB_RUN_ID", "")),
                 "controls_run_identity_required")
    return {"reviewed_at": stamp.isoformat(), "zero_spend_evidence_sha256": environment["CF_ZERO_SPEND_EVIDENCE_SHA256"],
            "included_minutes": int(environment["CF_INCLUDED_MINUTES"]),
            "included_artifact_bytes": int(environment["CF_INCLUDED_ARTIFACT_BYTES"]),
            "fresh_billing_read_performed_by_runner": False, "max_incremental_usd": 0}


def capacity():
    memory, root, swap = restore._diagnostic_capacity()
    base.require(memory >= 2560 * base.MIB and root >= 12 * base.GIB + 256 * base.MIB
                 and swap >= 32 * base.MIB, "controls_original_headroom_required")
    return {"memory_available_bytes": memory, "root_available_bytes": root, "swap_free_bytes": swap}


def start_ticks(pid):
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])
    except FileNotFoundError:
        return None


def stopped(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "T"
    except FileNotFoundError:
        return False


def counters(path):
    result = {}
    for row in restore._helper_read(path).splitlines():
        key, value = row.split()
        base.require(re.fullmatch("[a-z_][a-z_.]{0,39}", key) and value.isdecimal(), "controls_counter_shape")
        result[key] = int(value)
    return result


def snapshot(envelope):
    envelope.verify()
    return {name: {"controls": envelope.controls[path], "memory_peak_bytes": int(restore._helper_read(path / "memory.peak")),
                   "memory_events": counters(path / "memory.events"), "pids_events": counters(path / "pids.events"),
                   "cpu_stat": counters(path / "cpu.stat"), "populated": not restore._helper_empty(path)}
            for name, path in (("root", envelope.root), ("worker", envelope.root / "worker"),
                               ("watchdog", envelope.root / "watchdog"))}


def lock_blocked(path):
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def probe(envelope, state, program, timeout):
    # Same retained bounded launcher and exact CLI preexec: physical cgroup
    # unchanged, 8GiB virtual cap for clients, worker control FD closed at exec.
    result = restore._diagnostic_run([sys.executable, "-I", "-B", "-S", "-c", program],
        private_dir=state, check_capacity=envelope.check_work, helper_envelope=envelope,
        timeout=timeout, env=ENV)
    base.require(result.returncode == 0, "controls_probe_failed")
    return result


PID_PROBE = """import errno,os,signal
children=[]
try:
    for _ in range(64):
        try: pid=os.fork()
        except OSError as e:
            assert e.errno==errno.EAGAIN
            break
        if pid==0:
            signal.pause()
            os._exit(0)
        children.append(pid)
    else: raise RuntimeError('no pids limit')
finally:
    for pid in children: os.kill(pid,signal.SIGKILL)
    for pid in children: os.waitpid(pid,0)
"""
CPU_PROBE = """import os,time
children=[]
for _ in range(2):
    pid=os.fork()
    if pid==0:
        end=time.monotonic()+5
        while time.monotonic()<end: pass
        os._exit(0)
    children.append(pid)
for pid in children: os.waitpid(pid,0)
"""
OOM_PROBE = """import time
blocks=[]
for _ in range(384):
    blocks.append(bytearray(1024*1024))
    time.sleep(.002)
raise RuntimeError('worker did not OOM')
"""


def file_probe(path):
    return f"""import errno,os,resource,signal
signal.signal(signal.SIGXFSZ,signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE,({16 * base.MIB},{16 * base.MIB}))
fd=os.open({str(path)!r},os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
try:
    os.lseek(fd,{16 * base.MIB}-1,os.SEEK_SET)
    assert os.write(fd,b'x')==1
    try: os.write(fd,b'x')
    except OSError as e: assert e.errno==errno.EFBIG
    else: raise RuntimeError('file limit absent')
    info=os.fstat(fd)
    assert info.st_size=={16 * base.MIB} and info.st_blocks*512<=8192
    assert (info.st_dev,info.st_ino)==(os.lstat({str(path)!r}).st_dev,os.lstat({str(path)!r}).st_ino)
    os.unlink({str(path)!r})
finally: os.close(fd)
"""


def controller(paths_record, case, digest):
    paths = base.FixturePaths.attach(paths_record)
    with base.fixture_binding(paths):
        state = paths.state
        resource.setrlimit(resource.RLIMIT_FSIZE, (16 * base.MIB, 16 * base.MIB))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        lock = os.open(state / (case + "-lock"), os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        envelope = restore._DiagnosticHelperEnvelope(state / (case + "-budget.json"), digest,
                    work_deadline=time.monotonic() + CASES[case])
        original_release = envelope.release_groups

        def observe_release():
            # Observation only, immediately before retained exact release. The
            # watcher can persist native OOM events even after the worker dies.
            try:
                if len(envelope.groups) == 3 and all(path.exists() for path in envelope.groups):
                    base.write_private(state / (case + "-snapshot.json"), snapshot(envelope))
            finally:
                original_release()  # Measurement failure cannot suppress the retained owned cleanup.

        envelope.release_groups = observe_release
        descendant = None
        try:
            envelope.start()
            if case != "limits":
                descendant = subprocess.Popen([sys.executable, "-I", "-B", "-S", "-c", "import time;time.sleep(60)"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    env=ENV, preexec_fn=envelope.client_limits, pass_fds=(envelope.worker_fd,))
            ready = {"watchdog_pid": envelope.pid, "watchdog_start": start_ticks(envelope.pid),
                     "descendant_pid": descendant.pid if descendant else None,
                     "descendant_start": start_ticks(descendant.pid) if descendant else None,
                     "group_name": envelope.root.name, "initial": snapshot(envelope)}
            base.write_private(state / (case + "-ready.json"), ready)
            os.kill(os.getpid(), signal.SIGSTOP)
            if case == "limits":
                go = restore._diagnostic_run(["/usr/bin/docker", "--version"], private_dir=state,
                    check_capacity=envelope.check_work, helper_envelope=envelope, timeout=10, env=ENV)
                base.require(go.returncode == 0 and re.fullmatch(r"Docker version [^\n]{1,120}\n?", go.stdout),
                             "controls_go_startup_failed")
                probe(envelope, state, CPU_PROBE, 8)
                probe(envelope, state, PID_PROBE, 5)
                exec(file_probe(state / "limits-sparse"), {})  # Controller's real16MiB soft/hard limit; sparse4KiB allocation.
                base.write_private(state / "limits-result.json", {"go_startup": True, "sparse_file_limit": True})
                envelope.close()
                return 0
            if case == "worker-oom":
                probe(envelope, state, OOM_PROBE, 10)
                raise restore.RestoreFailure("controls_worker_oom_absent")
            while True:
                time.sleep(.1)  # Native retained watcher, not cooperative check_work, expires/kills this worker.
        finally:
            if descendant is not None and descendant.poll() is not None:
                descendant.wait()
            os.close(lock)


def evaluate(case, ready, terminal, measured, controller_exit, absence):
    base.require(terminal.get("status") == "passed" and terminal.get("helper_groups_absent") is True
                 and absence, "controls_cleanup_unverified")
    expected = {"limits": "normal_completion", "controller-loss": "controller_loss",
                "short-deadline": "helper_work_deadline", "worker-oom": "controller_loss"}[case]
    base.require(terminal.get("reason") == expected, "controls_wrong_terminal_reason")
    base.require(controller_exit == (0 if case == "limits" else -signal.SIGKILL), "controls_worker_exit")
    for name, maximum in (("root", restore.HELPER_MEMORY_BYTES), ("worker", restore.HELPER_WORKER_BYTES),
                          ("watchdog", restore.HELPER_WATCHDOG_BYTES)):
        base.require(measured[name]["memory_peak_bytes"] <= maximum and measured[name]["populated"] is False,
                     "controls_native_peak_or_absence")
        base.require(measured[name]["controls"] == ready["initial"][name]["controls"], "controls_limit_drift")
    root, worker = measured["root"], measured["worker"]
    if case == "limits":
        base.require(root["cpu_stat"].get("nr_throttled", 0) > ready["initial"]["root"]["cpu_stat"].get("nr_throttled", 0)
                     and worker["pids_events"].get("max", 0) > ready["initial"]["worker"]["pids_events"].get("max", 0),
                     "controls_native_cpu_or_pids_absent")
    if case == "worker-oom":
        base.require(worker["memory_events"].get("oom_kill", 0) > 0
                     and measured["watchdog"]["memory_events"].get("oom_kill", 0) == 0,
                     "controls_native_worker_oom_absent")
    return {"reason": expected, "controller_exit": controller_exit, "native": measured,
            "groups_processes_absent": True, "watchdog_survived": True}


def run_case(paths, case, deadline):
    paths.recheck()
    capacity()
    base.require(time.monotonic() + CASES[case] + 95 < deadline, "controls_case_cleanup_reserve")
    state = paths.state
    digest = base.write_private(state / (case + "-budget.json"), {"schema": "costflow.synthetic_controls_fixture.v1",
        "case": case, "fixture_name": paths.root.name, "run_id": os.environ["GITHUB_RUN_ID"],
        "source_commit": os.environ["CF_SOURCE_SHA"]})
    program = ("import sys,json;sys.path.insert(0," + repr(str(ROOT)) + ")\n"
               "from tests.native_same_host_batch_controls import controller,base\n"
               "try:\n code=controller(" + repr(paths.record()) + "," + repr(case) + "," + repr(digest) + ")\n"
               "except (Exception,KeyboardInterrupt) as error:\n print(json.dumps(base.error_facts(error)));code=2\n"
               "raise SystemExit(code)\n")
    child, out, err = base.spawn_controller(program, state, file_limit=16 * base.MIB)
    ready = None
    watch_paused = False
    case_deadline = min(deadline, time.monotonic() + CASES[case] + 95)
    lock_during_loss = False
    try:
        readiness_deadline = time.monotonic() + 5
        while not stopped(child.pid):
            base.require(child.poll() is None and time.monotonic() < readiness_deadline, "controls_controller_not_ready")
            time.sleep(.02)
        ready = base.read_private(state / (case + "-ready.json"), REPORT_MAX)
        base.require(ready["group_name"] == "costflow-recovery-" + digest
                     and lock_blocked(state / (case + "-lock")), "controls_initial_lock_or_group")
        if case == "controller-loss":
            base.require(start_ticks(ready["watchdog_pid"]) == ready["watchdog_start"], "controls_watchdog_identity")
            os.kill(ready["watchdog_pid"], signal.SIGSTOP)
            watch_paused = True
            pause_deadline = time.monotonic() + 2
            while not stopped(ready["watchdog_pid"]):
                base.require(time.monotonic() < pause_deadline, "controls_watchdog_pause_failed")
                time.sleep(.01)
            child.kill()
            child.wait(timeout=2)
            lock_during_loss = lock_blocked(state / (case + "-lock"))
            base.require(lock_during_loss, "controls_lock_lost_with_controller")
            os.kill(ready["watchdog_pid"], signal.SIGCONT)
            watch_paused = False
        else:
            os.kill(child.pid, signal.SIGCONT)
        terminal_path = state / ("helper-terminal-" + digest + ".json")
        while True:
            child.poll()
            absent = (not Path("/sys/fs/cgroup", ready["group_name"]).exists()
                      and start_ticks(ready["watchdog_pid"]) != ready["watchdog_start"]
                      and (ready["descendant_pid"] is None or start_ticks(ready["descendant_pid"]) != ready["descendant_start"]))
            if child.returncode is not None and absent and terminal_path.stat().st_size > 0:
                break
            base.require(time.monotonic() < case_deadline, "controls_owned_cleanup_deadline")
            time.sleep(.05)
        result = evaluate(case, ready, base.read_private(terminal_path, REPORT_MAX),
                          base.read_private(state / (case + "-snapshot.json"), REPORT_MAX), child.returncode, absent)
        base.require(not lock_blocked(state / (case + "-lock")), "controls_lock_not_released")
        result["lock_held_through_loss"] = lock_during_loss
        if case == "limits":
            result.update(base.read_private(state / "limits-result.json", REPORT_MAX))
            base.require(result.get("go_startup") is True and result.get("sparse_file_limit") is True,
                         "controls_startup_or_file_limit_missing")
        return result
    except Exception as error:
        error.native_case = case
        if child.poll() is not None and 0 < os.fstat(out.fileno()).st_size <= 4096:
            out.seek(0)
            try:
                facts = json.loads(out.read(4096))
                if (type(facts) is dict and set(facts) <= {"exception_type", "errno", "error_code", "exit_code"}
                        and re.fullmatch("[A-Za-z_]{1,64}", facts.get("exception_type", ""))
                        and (facts.get("errno") is None or type(facts["errno"]) is int)
                        and ("error_code" not in facts or re.fullmatch("[a-z_]{1,100}", facts["error_code"]))):
                    error.native_child_failure = facts
            except (TypeError, ValueError):
                pass
        raise
    finally:
        if child.poll() is None:
            child.kill()  # This exact unreaped Popen child; watcher owns subtree cleanup.
            child.wait(timeout=5)
        if watch_paused and start_ticks(ready["watchdog_pid"]) == ready["watchdog_start"]:
            os.kill(ready["watchdog_pid"], signal.SIGCONT)
        end = min(deadline, time.monotonic() + 90)
        while Path("/sys/fs/cgroup", "costflow-recovery-" + digest).exists() and time.monotonic() < end:
            time.sleep(.05)
        out.close()
        err.close()


def remove_fixture(paths):
    """Literal closed fixture names only. Unknown/replaced/nonordinary files block."""
    paths.recheck()
    allowed = {case + suffix for case in CASES for suffix in ("-budget.json", "-ready.json", "-snapshot.json", "-lock")}
    allowed.add("limits-result.json")
    for case in CASES:
        budget = paths.state / (case + "-budget.json")
        if budget.exists():
            digest = restore._sha256_file(budget)
            base.require(not Path("/sys/fs/cgroup", "costflow-recovery-" + digest).exists(),
                         "controls_active_fixture_preserved")
            ready_path = paths.state / (case + "-ready.json")
            if ready_path.exists():
                ready = base.read_private(ready_path, REPORT_MAX)
                base.require(start_ticks(ready["watchdog_pid"]) != ready["watchdog_start"]
                             and (ready["descendant_pid"] is None or start_ticks(ready["descendant_pid"]) != ready["descendant_start"]),
                             "controls_live_process_fixture_preserved")
            lock_path = paths.state / (case + "-lock")
            base.require(not lock_path.exists() or not lock_blocked(lock_path), "controls_locked_fixture_preserved")
            allowed.add("helper-terminal-" + digest + ".json")
    owned = {}
    for path in paths.state.iterdir():
        info = path.lstat()
        base.require(path.name in allowed and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                     and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o600 and info.st_size <= REPORT_MAX,
                     "controls_unknown_fixture_preserved")
        owned[path] = (info.st_dev, info.st_ino)
    base.require(sum(path.stat().st_blocks * 512 for path in owned) <= base.MIB
                 and not any(paths.source.iterdir()), "controls_fixture_bound")
    for path, identity in owned.items():
        paths.recheck()
        info = path.lstat()
        base.require((info.st_dev, info.st_ino) == identity, "controls_fixture_inode_changed")
        path.unlink()
    paths.state.rmdir()
    paths.source.rmdir()
    paths.root.rmdir()
    return not paths.root.exists()


def validate(record):
    base.require(type(record) is dict and set(record) <= {"schema", "status", "plan", "source_commit", "source_tree", "entry_commit",
        "run_id", "run_attempt", "allowance", "initial_resources", "final_resources", "cases", "checks", "failure",
        "real_900second_elapsed_verified", "production_restore_accepted", "production_data_used"}, "controls_closed_receipt")
    base.require(record.get("schema") == "costflow.native_batch_controls_receipt.v1"
                 and record.get("status") in {"blocked", "passed"}
                 and all(record.get(key) is False for key in ("real_900second_elapsed_verified", "production_restore_accepted", "production_data_used"))
                 and len(json.dumps(record).encode()) <= REPORT_MAX, "controls_receipt_scope")
    if record["status"] == "passed":
        base.require(set(record["cases"]) == set(CASES) and set(record["checks"]) == set(CHECKS)
                     and all(value is True for value in record["checks"].values()), "controls_receipt_complete")
        for case, item in record["cases"].items():
            base.require(set(item) == {"reason", "controller_exit", "native", "groups_processes_absent",
                "watchdog_survived", "lock_held_through_loss"} | ({"go_startup", "sparse_file_limit"} if case == "limits" else set())
                and item["groups_processes_absent"] is True and item["watchdog_survived"] is True
                and item["controller_exit"] == (0 if case == "limits" else -signal.SIGKILL)
                and item["reason"] == {"limits": "normal_completion", "controller-loss": "controller_loss",
                    "short-deadline": "helper_work_deadline", "worker-oom": "controller_loss"}[case], "controls_case_receipt")
            base.require(set(item["native"]) == {"root", "worker", "watchdog"}, "controls_native_receipt")
            for name, maximum in (("root", restore.HELPER_MEMORY_BYTES), ("worker", restore.HELPER_WORKER_BYTES),
                                  ("watchdog", restore.HELPER_WATCHDOG_BYTES)):
                value = item["native"][name]
                expected = {"memory.max": str(maximum), "memory.swap.max": "0", "pids.max":
                    {"root": "64", "worker": "56", "watchdog": "8"}[name], "memory.oom.group": "0" if name == "root" else "1"}
                if name == "root":
                    expected["cpu.max"] = "100000 100000"
                base.require(set(value) == {"controls", "memory_peak_bytes", "memory_events", "pids_events", "cpu_stat", "populated"}
                    and value["controls"] == expected and type(value["memory_peak_bytes"]) is int
                    and 0 <= value["memory_peak_bytes"] <= maximum and value["populated"] is False, "controls_native_receipt")
                for kind in ("memory_events", "pids_events", "cpu_stat"):
                    data = value[kind]
                    base.require(type(data) is dict and len(data) <= 16 and all(re.fullmatch("[a-z_][a-z_.]{0,39}", k)
                        and type(v) is int and v >= 0 for k, v in data.items()), "controls_native_counter_receipt")
        limits, loss, oom = (record["cases"][name] for name in ("limits", "controller-loss", "worker-oom"))
        base.require(limits["go_startup"] is True and limits["sparse_file_limit"] is True
            and limits["native"]["root"]["cpu_stat"].get("nr_throttled", 0) > 0
            and limits["native"]["worker"]["pids_events"].get("max", 0) > 0
            and loss["lock_held_through_loss"] is True
            and oom["native"]["worker"]["memory_events"].get("oom_kill", 0) > 0
            and oom["native"]["watchdog"]["memory_events"].get("oom_kill", 0) == 0, "controls_receipt_native_evidence")
    return record


def read_report(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        base.require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_uid in {0, os.geteuid()}
                     and 0 < before.st_size <= REPORT_MAX, "controls_report_identity")
        raw = os.read(fd, REPORT_MAX + 1)
        base.require(len(raw) == before.st_size and restore._diagnostic_file_identity(before)
                     == restore._diagnostic_file_identity(os.fstat(fd))
                     == restore._diagnostic_file_identity(path.lstat()), "controls_report_changed")
        return validate(json.loads(raw))
    finally:
        os.close(fd)


def run(args):
    output = args.output.absolute()
    base.require(output.resolve() == output and not output.exists() and not output.is_relative_to(ROOT), "controls_new_output")
    output.mkdir(mode=0o700)
    record = {"schema": "costflow.native_batch_controls_receipt.v1", "status": "blocked", "plan": plan(),
              "real_900second_elapsed_verified": False, "production_restore_accepted": False,
              "production_data_used": False, "cases": {}, "checks": {}}
    paths = None
    previous = signal.getsignal(signal.SIGTERM)
    def interrupted(_signum, _frame):
        raise restore.RestoreFailure("controls_interrupted")
    signal.signal(signal.SIGTERM, interrupted)
    try:
        record["allowance"] = reviewed(os.environ)
        base.require(os.getuid() == os.geteuid() == 0, "controls_native_root_required")
        git = ["git", "-c", "safe.directory=" + str(ROOT), "-C", str(ROOT)]
        base.require(args.source_commit == os.environ["CF_SOURCE_SHA"] and args.source_tree == os.environ["CF_SOURCE_TREE"]
                     and subprocess.check_output([*git, "rev-parse", "HEAD"], env=ENV, timeout=5).decode().strip() == args.source_commit
                     and subprocess.check_output([*git, "rev-parse", "HEAD^{tree}"], env=ENV, timeout=5).decode().strip() == args.source_tree
                     and not subprocess.check_output([*git, "status", "--porcelain", "--untracked-files=all"], env=ENV, timeout=5).strip(),
                     "controls_frozen_clean_source")
        record.update(source_commit=args.source_commit, source_tree=args.source_tree, entry_commit=os.environ["CF_ENTRY_SHA"],
                      run_id=os.environ["GITHUB_RUN_ID"], run_attempt=1)
        deadline = float(os.environ["CF_CONTROLS_DEADLINE"])
        base.require(time.monotonic() + 130 < deadline <= time.monotonic() + 540, "controls_absolute_deadline")
        restore._helper_cgroup_root()  # Read-only: never reconfigure an ancestor.
        base.require(len(os.sched_getaffinity(0)) >= 2 and Path("/usr/bin/docker").is_file(), "controls_native_tools")
        record["initial_resources"] = capacity()
        restore._helper_address_limit(restore.HELPER_WORKER_BYTES, allow_client=True)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        paths = base.FixturePaths.create(lambda *_: None)
        for case in CASES:
            record["cases"][case] = run_case(paths, case, deadline)
        record["checks"] = dict.fromkeys(CHECKS, True)
        base.require(remove_fixture(paths), "controls_owned_fixture_remains")
        paths = None
        record["final_resources"] = capacity()
        record["status"] = "passed"
    except (Exception, KeyboardInterrupt) as error:
        record["failure"] = base.error_facts(error)
        if getattr(error, "native_case", None) in CASES:
            record["failure"]["case"] = error.native_case
        if hasattr(error, "native_child_failure"):
            record["failure"]["child"] = error.native_child_failure
    finally:
        signal.signal(signal.SIGTERM, previous)
        if paths is not None:
            try:
                record["checks"]["owned_fixture_absent"] = remove_fixture(paths)
            except (OSError, restore.RestoreFailure, base.FixturePathRejected):
                record["checks"]["owned_fixture_absent"] = False
        validate(record)
        base.write_private(output / "receipt.json", record)
        os.chmod(output / "receipt.json", 0o644)
        os.chown(output / "receipt.json", ROOT.stat().st_uid, ROOT.stat().st_gid)
        os.chown(output, ROOT.stat().st_uid, ROOT.stat().st_gid)
    return 0 if record["status"] == "passed" else 2
