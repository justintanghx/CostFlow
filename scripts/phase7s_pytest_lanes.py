#!/usr/bin/env python3
"""Run CostFlow's product test lanes and emit JUnit plus a compact summary.

The filename is retained temporarily for compatibility with existing developer
commands.  The Phase 7S P/T identity and formal-receipt contract is retired.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

# Eight full test imports exhausted Windows commit memory on a 16 GiB desktop.
# Keep every test and isolation boundary; larger machines can opt in explicitly.
DEFAULT_WORKERS = 2 if os.name == "nt" else 8
LANE_PYTEST_ARGS = {
    "a": (
        "--strict-markers",
        "-n",
        str(DEFAULT_WORKERS),
        "--dist",
        "loadfile",
        "--max-worker-restart=0",
        "-m",
        "gate_a and not performance_experiment",
    ),
    "b": ("--strict-markers", "-m", "gate_b and not performance_experiment"),
    "c": ("--strict-markers", "-m", "gate_c and not performance_experiment"),
}
LANE_ORDER = ("a", "b", "c")
MODULE_ISOLATED_LANES = frozenset({"b"})
RUNTIME_DSN_ENV = "COSTFLOW_TEST_POSTGRES_DSN"
ADMIN_DSN_ENV = "COSTFLOW_TEST_POSTGRES_ADMIN_DSN"
_POSTGRES_USERINFO_RE = re.compile(
    r"(?P<scheme>postgres(?:ql)?://)[^/@\s\"'<>]+(?::[^@\s\"'<>]*)?@",
    re.IGNORECASE,
)
_LIBPQ_PASSWORD_RE = re.compile(
    r"(?P<key>\bpassword\s*=\s*)(?:"
    # Keep redacted parameter suffixes stable, without trusting a secret that
    # merely starts with the marker (for example '[redacted]]still-secret').
    r"\[redacted\](?=$|\s|[\]),;]+(?:$|\s))"
    r"|'(?:\\[\s\S]|[^'\\])*(?:'|\\?$)|\"(?:\\[\s\S]|[^\"\\])*(?:\"|\\?$)|[^\s\"'<>]+)",
    re.IGNORECASE,
)


class LaneConfigurationError(ValueError):
    """Raised when the real-PostgreSQL binding is incomplete or required."""


def collected_lane_modules(stdout: str) -> tuple[str, ...]:
    modules: list[str] = []
    for raw_line in stdout.splitlines():
        nodeid = raw_line.strip()
        if "::" not in nodeid:
            continue
        module = nodeid.split("::", 1)[0].replace("\\", "/")
        if not module.startswith("tests/") or not module.endswith(".py"):
            continue
        if module not in modules:
            modules.append(module)
    return tuple(modules)


def postgres_binding_mode(
    *, runtime_dsn: str, admin_dsn: str, require_postgres: bool = False
) -> str:
    runtime_present = bool(str(runtime_dsn or "").strip())
    admin_present = bool(str(admin_dsn or "").strip())
    if runtime_present != admin_present:
        raise LaneConfigurationError("both runtime and admin PostgreSQL DSNs are required")
    if require_postgres and not runtime_present:
        raise LaneConfigurationError(
            "real PostgreSQL is required; configure runtime and admin test DSNs"
        )
    return "explicit_dsn" if runtime_present else "missing_dsn"


def _junit_counts(path: Path) -> dict[str, int]:
    root = ET.parse(path).getroot()
    nodes = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    if not nodes:
        raise ValueError(f"JUnit report contains no test suite: {path}")
    return {
        name: sum(int(node.attrib.get(name, "0")) for node in nodes)
        for name in ("tests", "failures", "errors", "skipped")
    }


def split_pytest_nodeid(node: str) -> tuple[str, tuple[str, ...], str]:
    """Keep the parameter suffix intact when parsing a collected pytest node."""
    structural, bracket, parameters = node.partition("[")
    module, *classes, name = structural.split("::")
    return module.replace("\\", "/"), tuple(classes), name + bracket + parameters


def junit_node_identity(node: str) -> tuple[str, str]:
    """Match sanitized JUnit names without splitting separators in parameters."""
    module, classes, name = split_pytest_nodeid(node)
    return (
        redact_postgres_userinfo(".".join([module[:-3].replace("/", "."), *classes])),
        redact_postgres_userinfo(name),
    )


def junit_coverage_checks(path: Path, nodeids: list[str], *, subtests_passed: int = 0,
                          allowed_skips: frozenset[str] = frozenset()) -> dict[str, bool]:
    """Prove exact execution, including duplicate cases and child outcomes."""
    if (not path.is_file() or not nodeids or len(set(nodeids)) != len(nodeids)
            or type(subtests_passed) is not int or subtests_passed < 0):
        return {"valid_report_and_selection": False}
    root = ET.parse(path).getroot()
    cases = list(root.iter("testcase"))
    expected = set()
    permitted_skips = set()
    for node in nodeids:
        identity = junit_node_identity(node)
        expected.add(identity)
        if node in allowed_skips:
            permitted_skips.add(identity)
    actual = {(case.get("classname"), case.get("name")) for case in cases}
    counts = _junit_counts(path)
    return {
        "unique_expected_identities": len(expected) == len(nodeids),
        "complete_parent_count": len(nodeids) == len(cases),
        "suite_count_with_subtests": counts["tests"] == len(cases) + subtests_passed,
        "exact_node_identities": actual == expected,
        "no_suite_failures_or_errors": not any(counts[key] for key in ("failures", "errors")),
        "exact_skip_count": counts["skipped"] == sum(case.find("skipped") is not None for case in cases),
        "only_declared_optional_skips": all(case.find("skipped") is None
            or (case.get("classname"), case.get("name")) in permitted_skips for case in cases),
        "no_child_failures_or_errors": not any(case.find(tag) is not None for case in cases
            for tag in ("failure", "error")),
    }


def complete_junit(path: Path, nodeids: list[str], *, subtests_passed: int = 0,
                   allowed_skips: frozenset[str] = frozenset()) -> bool:
    """Require every exact coverage and outcome check, including alias rejection."""
    return all(junit_coverage_checks(path, nodeids, subtests_passed=subtests_passed,
                                    allowed_skips=allowed_skips).values())


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def redact_postgres_userinfo(text: str) -> str:
    """Remove PostgreSQL credentials from one captured text value, not XML markup."""

    sanitized = _POSTGRES_USERINFO_RE.sub(r"\g<scheme>[redacted]@", text)
    return _LIBPQ_PASSWORD_RE.sub(r"\g<key>[redacted]", sanitized)


class _JUnitTreeBuilder(ET.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise ValueError("JUnit document declarations are not permitted")


def _sanitize_evidence_file(path: Path) -> None:
    """Redact parsed JUnit values without consuming another case or outcome.

    Invalid input stays invalid and cannot become a successful replacement
    report. Withhold its content so the always-run artifact step cannot upload
    unparsed credentials; report only a fixed, safe diagnostic.
    """
    if not path.is_file():
        return
    parser = ET.XMLParser(target=_JUnitTreeBuilder(insert_comments=True, insert_pis=True))
    try:
        tree = ET.parse(path, parser=parser)
    except (ET.ParseError, ValueError, LookupError):
        path.write_text("Invalid JUnit report; content withheld.\n", encoding="utf-8")
        raise LaneConfigurationError("invalid JUnit report; content withheld") from None

    changed = False
    for element in tree.iter():
        for key, value in element.attrib.items():
            password_field = key.casefold() == "password" or (
                element.tag == "property" and key == "value"
                and element.get("name", "").casefold() == "password"
            )
            sanitized = "[redacted]" if password_field else redact_postgres_userinfo(value)
            if sanitized != value:
                element.set(key, sanitized)
                changed = True
        for field in ("text", "tail"):
            value = getattr(element, field)
            if value is not None:
                sanitized = redact_postgres_userinfo(value)
                if sanitized != value:
                    setattr(element, field, sanitized)
                    changed = True
    if changed:
        tree.write(path, encoding="utf-8", xml_declaration=True)


def _serialize_merged_junit(root: ET.Element) -> bytes:
    """Give generated merged reports the same UTF-8/LF bytes on every platform."""
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _merge_junit_reports(paths: list[Path], destination: Path) -> None:
    root = ET.Element("testsuites")
    totals = {name: 0 for name in ("tests", "failures", "errors", "skipped")}
    for path in paths:
        source = ET.parse(path).getroot()
        suites = [source] if source.tag == "testsuite" else list(source.findall("testsuite"))
        if not suites:
            raise ValueError(f"JUnit report contains no test suite: {path}")
        for suite in suites:
            root.append(suite)
            for name in totals:
                totals[name] += int(suite.attrib.get(name, "0"))
    for name, value in totals.items():
        root.set(name, str(value))
    destination.write_bytes(_serialize_merged_junit(root))


def _run_captured(command: list[str], repo: Path, *, timeout: float | None = None,
                  env: dict[str, str] | None = None, deadline: float | None = None,
                  diagnostics: Path | None = None, progress_dir: Path | None = None,
                  capture_limit: int = 2 * 1024 * 1024) -> subprocess.CompletedProcess[str]:
    if deadline is not None:
        if diagnostics is None:
            raise LaneConfigurationError("Bounded A execution requires diagnostics")
        return _run_progress_captured(command, repo, deadline=deadline, diagnostics=diagnostics,
                                      progress_dir=progress_dir, env=env, capture_limit=capture_limit)
    completed = subprocess.run(
        command,
        cwd=repo,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=timeout,
        env=env,
    )
    return subprocess.CompletedProcess(
        completed.args,
        completed.returncode,
        redact_postgres_userinfo(completed.stdout),
        redact_postgres_userinfo(completed.stderr),
    )


def _lane_process_identity(pid: int) -> dict[str, Any]:
    """Kernel identity only; never command lines, environment or test arguments."""
    value: dict[str, Any] = {"pid": pid}
    try:
        if sys.platform == "linux":
            value["boot_id"] = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            path = Path(f"/proc/{pid}")
            with (path / "stat").open() as stream:
                raw = stream.read(4096)
            fields = raw[raw.rfind(")") + 2:].split()
            value.update(ppid=int(fields[1]), pgid=int(fields[2]), sid=int(fields[3]),
                         state=fields[0], starttime_ticks=int(fields[19]), uid=path.stat().st_uid)
        else:
            import psutil
            try:
                value.update(creation_time=psutil.Process(pid).create_time(), pgid=None, sid=None,
                             starttime_ticks=None, boot_id=None, linux_identity_available=False)
            except psutil.Error as error:
                value.update(identity_error=type(error).__name__, errno=getattr(error, "errno", None))
    except (OSError, ValueError, IndexError) as error:
        value.update(identity_error=type(error).__name__, errno=getattr(error, "errno", None))
    return value


def _lane_group_observation(spawn: dict[str, Any]) -> dict[str, Any]:
    """Bounded same-session observations, not ancestry certification by image name."""
    result: dict[str, Any] = {"spawn_identity": spawn, "members": [], "truncated": False, "read_errors": 0}
    if sys.platform != "linux" or os.name == "nt" or "starttime_ticks" not in spawn or spawn.get("identity_error"):
        result["available"] = False
        return result
    stop = time.monotonic() + 0.05
    scanned = 0
    try:
        for path in Path("/proc").iterdir():
            if not path.name.isdigit():
                continue
            if scanned >= 512 or time.monotonic() >= stop:
                result["truncated"] = True
                break
            scanned += 1
            member = _lane_process_identity(int(path.name))
            if member.get("identity_error"):
                result["read_errors"] += 1
            elif member.get("pgid") == spawn["pgid"] and member.get("sid") == spawn["sid"]:
                if len(result["members"]) < 8:
                    result["members"].append(member)
                else:
                    result["truncated"] = True
    except OSError as error:
        # Observation failure must not prevent the owned process's cleanup.
        result.update(available=False, truncated=True, observation_error=type(error).__name__,
                      observation_errno=error.errno, read_errors=result["read_errors"] + 1)
    return result


def _lane_cleanup_call(process, operation, function, *args):
    """Retain bounded syscall/wait outcomes without exception text or argv."""
    calls = process._costflow_cleanup_calls
    event = {"operation": operation, "started_monotonic": time.monotonic(),
             "target_pid": process.pid, "errno": None}
    try:
        value = function(*args)
        event.update(outcome="ok", return_code=value.returncode if isinstance(value, subprocess.CompletedProcess)
                     else value if type(value) is int else None)
        return value
    except (OSError, subprocess.SubprocessError) as error:
        event.update(outcome="error", exception_type=type(error).__name__, errno=getattr(error, "errno", None))
        raise
    finally:
        event["finished_monotonic"] = time.monotonic()
        if len(calls) < 16:
            calls.append(event)
        else:
            process._costflow_cleanup_calls_dropped += 1


def _terminate_lane_process(process, *, grace: float = 3.0) -> dict[str, Any]:
    """Bound termination of this runner's owned pytest tree, never by image name."""
    result = {"tree_attempted": True, "tree_method": "taskkill_tree" if os.name == "nt" else "process_group",
              "tree_exit_code": None, "cleanup_complete": False}
    spawn = getattr(process, "_costflow_spawn_identity", None)
    if not hasattr(process, "_costflow_cleanup_calls"):
        process._costflow_cleanup_calls = []
        process._costflow_cleanup_calls_dropped = 0
    result["cleanup_calls"] = process._costflow_cleanup_calls
    result["spawn_identity"] = spawn
    current = _lane_process_identity(process.pid)
    result["cleanup_identity"] = current
    keys = ("pid", "pgid", "sid", "starttime_ticks", "boot_id") if sys.platform == "linux" else ("pid", "creation_time")
    matches = bool(spawn) and not spawn.get("identity_error") and (
        all(current.get(key) == spawn.get(key) for key in keys)
        or current.get("errno") == 2 and current.get("boot_id") == spawn.get("boot_id")
        and process.poll() is not None)
    result["cleanup_identity_verified"] = matches
    if not matches:
        result["cleanup_blocked"] = "spawn_identity_missing_or_mismatched"
        return result
    result["group_before_cleanup"] = _lane_group_observation(spawn)
    def call(operation, function, *args):
        return _lane_cleanup_call(process, operation, function, *args)
    try:
        if os.name == "nt":
            stopped = call("taskkill_tree", lambda: subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=5))
            result["tree_exit_code"] = stopped.returncode
            call("wait_direct", lambda: process.wait(timeout=3))
            result["cleanup_complete"] = stopped.returncode == 0
        else:
            try:
                # Pytest handles interrupt by shutting down and reaping xdist;
                # force killing the coordinator first can orphan worker zombies.
                call("group_interrupt", os.killpg, process.pid, signal.SIGINT)
            except ProcessLookupError:
                pass
            try:
                call("wait_grace", lambda: process.wait(timeout=grace))
            except subprocess.TimeoutExpired:
                pass
            try:
                call("group_kill", os.killpg, process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            call("wait_direct", lambda: process.wait(timeout=3))
            try:
                call("group_absence", os.killpg, process.pid, 0)
            except ProcessLookupError:
                result["cleanup_complete"] = True
                result["tree_exit_code"] = 0
    except (OSError, subprocess.SubprocessError):
        # A direct-child fallback never certifies successful tree cleanup.
        try:
            call("direct_fallback_kill", process.kill)
            call("direct_fallback_wait", lambda: process.wait(timeout=1))
        except (OSError, subprocess.SubprocessError):
            pass
    result["cleanup_calls_dropped"] = process._costflow_cleanup_calls_dropped
    result["group_after_cleanup"] = _lane_group_observation(spawn)
    return result


def _run_progress_captured(command, repo, *, deadline, diagnostics, progress_dir=None,
                           env=None, capture_limit=2 * 1024 * 1024):
    """The existing A capture with live receipts, bounded tails and a soft deadline."""
    from scripts.pytest_file_checkpoint_plugin import read_progress, write_progress

    if not 0 < capture_limit <= 4 * 1024 * 1024:
        raise LaneConfigurationError("Invalid A capture cap")
    record = {"schema": "costflow.pytest_process.v1", "state": "starting",
              "started_monotonic": time.monotonic(), "deadline_monotonic": deadline,
              "cancel_requests": 0, "child_started": False, "child_reaped": False,
              "cleanup_complete": False, "capture_complete": False,
              "capture_limit_per_stream": capture_limit, "progress": read_progress(progress_dir) if progress_dir else None}
    streams = [{"tail": bytearray(), "bytes": 0, "error": False, "closed": threading.Event(),
                "lock": threading.Lock()} for _ in range(2)]
    process = None
    readers = []
    handlers = {}

    def cancel(signum, frame):
        record["cancel_requests"] += 1

    def drain(pipe, target):
        try:
            while chunk := pipe.read1(8192):
                with target["lock"]:
                    target["bytes"] += len(chunk)
                    target["tail"].extend(chunk)
                    del target["tail"][:-capture_limit]
        except (OSError, ValueError):
            target["error"] = True
        finally:
            pipe.close()
            target["closed"].set()

    def publish():
        if progress_dir is not None:
            value = read_progress(progress_dir)
            # Retain the last valid activity if an interrupted/oversize file is seen.
            if not value["read_errors"]:
                record["progress"] = value
            record["progress_read_errors"] = value["read_errors"]
        record["observed_monotonic"] = time.monotonic()
        record["stream_bytes"] = [target["bytes"] for target in streams]
        record["stream_truncated_bytes"] = [max(0, target["bytes"] - capture_limit) for target in streams]
        write_progress(diagnostics, record)

    try:
        signals = (signal.SIGINT, signal.SIGTERM)
        if hasattr(signal, "SIGBREAK"):
            signals += (signal.SIGBREAK,)
        for signum in signals:
            handlers[signum] = signal.signal(signum, cancel)
        publish()
        if time.monotonic() < deadline and not record["cancel_requests"]:
            process = subprocess.Popen(command, cwd=repo, env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       start_new_session=os.name != "nt",
                                       creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
            process._costflow_spawn_identity = _lane_process_identity(process.pid)
            process._costflow_cleanup_calls = []
            process._costflow_cleanup_calls_dropped = 0
            record["spawn_identity"] = process._costflow_spawn_identity
            record["cleanup_calls"] = process._costflow_cleanup_calls
            record.update(child_started=True, state="running")
            for pipe, target in zip((process.stdout, process.stderr), streams, strict=True):
                reader = threading.Thread(target=drain, args=(pipe, target), daemon=True)
                reader.start()
                readers.append(reader)
            next_snapshot = next_console = 0.0
            while process.poll() is None and not record["cancel_requests"] and time.monotonic() < deadline:
                now = time.monotonic()
                if now >= next_snapshot:
                    publish()
                    next_snapshot = now + 1
                if now >= next_console:
                    print(json.dumps({"schema": "costflow.pytest_activity.v1", "state": record["state"],
                                      "monotonic": now, "remaining_seconds": round(max(0, deadline - now), 3),
                                      "progress": record["progress"]}), flush=True)
                    next_console = now + 30
                time.sleep(min(0.1, max(0, deadline - time.monotonic())))
            if record["cancel_requests"] or process.poll() is None:
                record["state"] = "cancelled" if record["cancel_requests"] else "timeout"
                publish()  # Save the reason and active node before attempting termination.
                record.update(_terminate_lane_process(process))
            else:
                record.update(state="finished", cleanup_complete=True, tree_attempted=False)
                if os.name != "nt":
                    try:
                        _lane_cleanup_call(process, "post_exit_group_probe", os.killpg, process.pid, 0)
                    except ProcessLookupError:
                        pass
                    else:
                        record["state"] = "cleanup_failed"
                        record.update(_terminate_lane_process(process))
            record["child_exit_code"] = process.poll()
            record["child_reaped"] = process.poll() is not None
            record["group_final_observation"] = _lane_group_observation(process._costflow_spawn_identity)
            for reader in readers:
                reader.join(timeout=1)
            if any(not target["closed"].is_set() for target in streams):
                if not record.get("tree_attempted"):
                    record.update(_terminate_lane_process(process))
                record["cleanup_complete"] = False
                record["state"] = "cleanup_failed"
        else:
            record.update(state="timeout", cleanup_complete=True)
        record["capture_complete"] = all(target["closed"].is_set() and not target["error"]
                                          and target["bytes"] <= capture_limit for target in streams) if process else True
        if record["state"] == "finished" and not record["capture_complete"]:
            record["state"] = "capture_incomplete"
    except Exception:
        record["state"] = "process_error"
        if process is not None:
            record.update(_terminate_lane_process(process))
            record["child_reaped"] = process.poll() is not None
    finally:
        record["finished_monotonic"] = time.monotonic()
        if record["cancel_requests"]:
            record["state"] = "cancelled"
        record["returned_exit_code"] = (
            process.returncode if process is not None and record["state"] == "finished"
            and record["cleanup_complete"] and record["capture_complete"] else
            130 if record["cancel_requests"] else 124 if record["state"] == "timeout" else 1)
        try:
            publish()
        finally:
            for signum, handler in handlers.items():
                signal.signal(signum, handler)
    output = []
    for target in streams:
        with target["lock"]:
            value = bytes(target["tail"]).decode("utf-8", errors="replace")
            if not record["capture_complete"]:
                value = "Captured output incomplete; content withheld.\n"
            # The existing partition collection needs exact node identities;
            # the separate progress/process receipts never contain this output.
            output.append(value if "--collect-only" in command and not output
                          else redact_postgres_userinfo(value))
    completed = subprocess.CompletedProcess(command, record["returned_exit_code"], *output)
    completed.execution = record
    return completed


def _lane_status(
    lane: str,
    *,
    exit_code: int,
    counts: dict[str, int] | None,
    postgres_mode: str,
) -> tuple[bool, str]:
    if counts is None or counts["tests"] <= 0:
        return False, "missing_or_empty_junit"
    if exit_code != 0 or counts["failures"] or counts["errors"]:
        return False, "test_failure"
    if lane != "c":
        return True, "executed"
    if postgres_mode == "missing_dsn":
        all_skipped = counts["skipped"] == counts["tests"]
        return all_skipped, "skipped_missing_dsn" if all_skipped else "unexpected_execution"
    no_skips = counts["skipped"] == 0
    return no_skips, "executed_explicit_dsn" if no_skips else "explicit_dsn_skip_forbidden"


def selected_nodeids(path: Path, universe: list[str]) -> list[str]:
    """Validate a reviewed subset; never silently remove stale or duplicate nodes."""
    nodes = path.read_text(encoding="utf-8").splitlines()
    if (not nodes or any(not node or node != node.strip() for node in nodes)
            or len(nodes) != len(set(nodes)) or not set(nodes).issubset(universe)):
        raise LaneConfigurationError("Node selection must be nonempty, unique and in the collected lane")
    return sorted(nodes)


def _run_lane(
    repo: Path,
    evidence_dir: Path,
    lane: str,
    *,
    postgres_mode: str,
    workers: int = DEFAULT_WORKERS,
    strict_coverage: bool = False,
    nodeids_file: Path | None = None,
    collected_universe: list[str] | None = None,
    allowed_skips: frozenset[str] = frozenset(),
    native_linux: bool = False,
    deadline: float | None = None,
) -> dict[str, Any]:
    if deadline is not None and (lane != "a" or native_linux or not strict_coverage or collected_universe is None):
        raise LaneConfigurationError("Bounded progress requires strict non-native A")
    if native_linux and (lane != 'a' or not strict_coverage or sys.platform != 'linux'):
        raise LaneConfigurationError('Native slices require strict Linux A coverage')
    if nodeids_file is not None and not strict_coverage:
        raise LaneConfigurationError("Node selection requires strict coverage")
    if strict_coverage and os.environ.get("PYTEST_ADDOPTS", "").strip():
        raise LaneConfigurationError("Remove PYTEST_ADDOPTS for complete qualification")
    pytest_args = list(LANE_PYTEST_ARGS[lane])
    if lane == "a":
        pytest_args[pytest_args.index("-n") + 1] = str(workers)
    pytest_args.extend(["--durations=10", "--durations-min=0.05"])
    lane_root = evidence_dir / f"lane-{lane}"
    lane_root.mkdir()
    junit = lane_root / "pytest.junit.xml"
    stdout_path = lane_root / "pytest.stdout.txt"
    stderr_path = lane_root / "pytest.stderr.txt"
    commands: list[list[str]] = []
    shards: list[dict[str, Any]] = []
    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []
    exit_code = 0
    nodeids: list[str] = []
    universe: list[str] = []
    selection_args: list[str] = []

    if strict_coverage:
        collection_exit = 0
        if collected_universe is None:
            collection = _run_captured([
                sys.executable, "-m", "pytest", "--collect-only", "-q", "--strict-markers",
                "-m", pytest_args[pytest_args.index("-m") + 1],
            ], repo)
            collection_exit = collection.returncode
            nodeids = [line.strip() for line in collection.stdout.splitlines()
                       if line.startswith("tests/") and "::" in line]
        else:
            # Hosted partition.json already retains this exact successful
            # collection. Reuse it without a second full import or duplicate file.
            nodeids = list(collected_universe)
        if collection_exit or not nodeids or len(nodeids) != len(set(nodeids)):
            raise LaneConfigurationError("Complete lane collection failed; execution refused")
        universe = list(nodeids)
        if nodeids_file is not None:
            nodeids = selected_nodeids(nodeids_file, universe)
            argument_file = lane_root / "selected-nodeids.txt"
            argument_file.write_text("\n".join(nodeids) + "\n", encoding="utf-8")
            selection_args = [f"@{argument_file.resolve()}"]
        _write_json(lane_root / "collected-nodeids.json", nodeids)
        if collected_universe is None:
            _write_json(lane_root / "lane-universe.json", universe)

    native_cleanup = True
    if native_linux:
        from scripts.ci_native_prerequisites import run_slices
        native = run_slices(repo, lane_root, nodeids, pytest_args, execute=_run_captured)
        commands.extend(native['commands'])
        shards.extend(native['shards'])
        stdout_chunks.extend(native['stdout'])
        stderr_chunks.extend(native['stderr'])
        exit_code, native_cleanup = native['exit_code'], native['cleanup_complete']
        for shard in native['junits']:
            _sanitize_evidence_file(shard)
        if len(native['junits']) == 3:
            _merge_junit_reports(native['junits'], junit)
    elif lane in MODULE_ISOLATED_LANES:
        collection_command = [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "--strict-markers",
            "-m",
            pytest_args[pytest_args.index("-m") + 1],
        ]
        collected = _run_captured(collection_command, repo)
        modules = (tuple(dict.fromkeys(node.split("::", 1)[0] for node in nodeids))
                   if nodeids_file is not None else collected_lane_modules(collected.stdout))
        stdout_chunks.append(collected.stdout)
        stderr_chunks.append(collected.stderr)
        if collected.returncode != 0 or not modules:
            exit_code = collected.returncode or 5
        else:
            shard_junits: list[Path] = []
            for index, module in enumerate(modules, start=1):
                shard_junit = lane_root / f"shard-{index:02d}-{Path(module).stem}.junit.xml"
                shard_args = [module]
                if nodeids_file is not None:
                    shard_selection = lane_root / f"shard-{index:02d}-nodeids.txt"
                    shard_selection.write_text("\n".join(
                        node for node in nodeids if node.split("::", 1)[0] == module
                    ) + "\n", encoding="utf-8")
                    shard_args = [f"@{shard_selection.resolve()}"]
                command = [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    *pytest_args,
                    *shard_args,
                    f"--junit-xml={shard_junit}",
                ]
                commands.append(command)
                started = time.monotonic()
                completed = _run_captured(command, repo)
                elapsed_seconds = time.monotonic() - started
                _sanitize_evidence_file(shard_junit)
                stdout_chunks.append(completed.stdout)
                stderr_chunks.append(completed.stderr)
                if completed.returncode != 0 and exit_code == 0:
                    exit_code = completed.returncode
                counts = _junit_counts(shard_junit) if shard_junit.is_file() else None
                if shard_junit.is_file():
                    shard_junits.append(shard_junit)
                shards.append(
                    {
                        "module": module,
                        "elapsed_seconds": round(elapsed_seconds, 3),
                        "exit_code": completed.returncode,
                        "counts": counts,
                    }
                )
            if len(shard_junits) == len(modules):
                _merge_junit_reports(shard_junits, junit)
            elif exit_code == 0:
                exit_code = 1
    else:
        command = [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            *pytest_args,
            *selection_args,
            f"--junit-xml={junit}",
        ]
        commands.append(command)
        bounded = {}
        if deadline is not None:
            from scripts.pytest_file_checkpoint_plugin import PROGRESS_ENV
            command[3:3] = ["-p", "scripts.pytest_file_checkpoint_plugin"]
            bounded = {"deadline": deadline, "diagnostics": lane_root / "process.json",
                       "progress_dir": lane_root / "progress",
                       "env": {**os.environ, PROGRESS_ENV: str((lane_root / "progress").resolve())}}
        completed = _run_captured(command, repo, **bounded)
        try:
            _sanitize_evidence_file(junit)
        except LaneConfigurationError:
            if deadline is None:
                raise
            junit = lane_root / "missing-valid-junit.xml"
        exit_code = completed.returncode
        stdout_chunks.append(completed.stdout)
        stderr_chunks.append(completed.stderr)

    stdout_text = "".join(stdout_chunks)
    stderr_text = "".join(stderr_chunks)
    stdout_path.write_text(stdout_text, encoding="utf-8", newline="\n")
    stderr_path.write_text(stderr_text, encoding="utf-8", newline="\n")
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    sys.stdout.write(stdout_text)
    sys.stderr.write(stderr_text)
    counts = _junit_counts(junit) if junit.is_file() else None
    ready, status = _lane_status(
        lane,
        exit_code=exit_code,
        counts=counts,
        postgres_mode=postgres_mode,
    )
    # Pytest 9 counts successful unittest subtests in the suite total while
    # retaining one XML testcase per collected parent node. Preserve both counts.
    subtests_passed = sum(int(value) for value in re.findall(
        r"\b([0-9]+) subtests passed\b", "\n".join(stdout_chunks)))
    coverage_checks = {}
    if strict_coverage:
        coverage_checks = junit_coverage_checks(junit, nodeids, subtests_passed=subtests_passed,
                                                allowed_skips=allowed_skips)
        if native_linux:
            coverage_checks['native_cleanup_complete'] = native_cleanup
        if deadline is not None:
            coverage_checks.update(managed_process_finished=completed.execution["state"] == "finished",
                                   managed_process_cleanup_complete=completed.execution["cleanup_complete"],
                                   managed_capture_complete=completed.execution["capture_complete"],
                                   managed_progress_readback=(completed.execution.get("progress_read_errors", 1) == 0
                                       and completed.execution["progress"]["completed"] == len(nodeids)
                                       and all(worker["active"] is None for worker in completed.execution["progress"]["workers"])))
        if not all(coverage_checks.values()):
            ready, status = False, "incomplete_node_coverage_or_outcome"
    skipped_optional = []
    if junit.is_file():
        skipped_cases = {(case.get("classname"), case.get("name"))
                         for case in ET.parse(junit).getroot().iter("testcase")
                         if case.find("skipped") is not None}
        for node in nodeids:
            if junit_node_identity(node) in skipped_cases:
                skipped_optional.append(node)
    return {
        "lane": lane.upper(),
        "commands": commands,
        "shards": shards,
        "exit_code": exit_code,
        "counts": counts,
        "status": status,
        "ready": ready,
        "strict_coverage": strict_coverage,
        "subtests_passed": subtests_passed,
        "coverage_checks": coverage_checks,
        "skipped_optional_nodeids": skipped_optional,
        "coverage_scope": "full_lane" if nodeids_file is None else "reviewed_node_selection",
        "full_lane": strict_coverage and set(nodeids) == set(universe),
        "lane_universe": universe,
        "unexecuted_nodeids": sorted(set(universe) - set(nodeids)),
        "collected_nodeids": nodeids,
        "junit": str(junit.resolve()) if junit.is_file() else "",
        "stdout": str(stdout_path.resolve()),
        "stderr": str(stderr_path.resolve()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lane", choices=(*LANE_ORDER, "all"), required=True)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--require-postgres", action="store_true")
    parser.add_argument("--strict-coverage", action="store_true",
                        help="Require exact collected JUnit nodes and no skips in every lane")
    parser.add_argument("--nodeids-file", type=Path,
                        help="Reviewed exact subset; requires one lane and --strict-coverage")
    parser.add_argument("--workers", type=int, choices=(2, 4, 8), default=DEFAULT_WORKERS)
    args = parser.parse_args()

    if args.nodeids_file and (args.lane == "all" or not args.strict_coverage):
        parser.error("--nodeids-file requires one lane and --strict-coverage")
    repo = Path(__file__).resolve().parents[1]
    evidence_dir = args.evidence_dir.resolve()
    if evidence_dir.exists():
        raise SystemExit(f"evidence directory must be new: {evidence_dir}")
    evidence_dir.mkdir(parents=True)
    postgres_mode = postgres_binding_mode(
        runtime_dsn=os.environ.get(RUNTIME_DSN_ENV, ""),
        admin_dsn=os.environ.get(ADMIN_DSN_ENV, ""),
        require_postgres=args.require_postgres,
    )
    selected = LANE_ORDER if args.lane == "all" else (args.lane,)
    lanes = [
        _run_lane(repo, evidence_dir, lane, postgres_mode=postgres_mode, workers=args.workers,
                  strict_coverage=args.strict_coverage, nodeids_file=args.nodeids_file)
        for lane in selected
    ]
    summary = {
        "schema": "costflow.pytest_lanes.v1",
        "selected": list(selected),
        "postgres_binding_mode": postgres_mode,
        "ready": all(lane["ready"] for lane in lanes),
        "lanes": lanes,
        "source_commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip(),
        "source_tree": subprocess.check_output(
            ["git", "rev-parse", "HEAD^{tree}"], cwd=repo, text=True).strip(),
        "source_dirty": bool(subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=repo)),
    }
    _write_json(evidence_dir / "pytest-lanes.json", summary)
    return 0 if summary["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
