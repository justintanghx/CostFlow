"""Cached-only AI lifespan rehearsal, separate from the network=none lane.

The same file is the mounted, standard-library-only process observer. SQL and
Docker execution require the explicit cloud_dev switch, never plan construction.
"""
from __future__ import annotations

import base64
import importlib.metadata
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path, PurePosixPath

if __package__:
    from scripts import service_component_validation as component
else:
    import service_component_validation as component

require = component.require
TOTAL_SECONDS, CLEANUP_SECONDS = 240, 60
AI_CPUS = 1  # Disposable functional mode only; input-only checks retain their existing 0.2CPU profile.
MEMORY_MIB = 2432
PG_REF = "registry-1.docker.io/library/postgres@sha256:2c0d947901cfeaee8121e4f2f60fc55a4d1d6835708a21c9c70fec8eaf3f3dcb"
PG_ID = "sha256:f5d14bcd5e0c590ecdb08b07284fb9470d3b94df5ee55da61964c3e88068fd1d"
AI_COMMAND = ["uvicorn", "ai_gateway.app:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "2"]
TABLES = ("provider_secrets", "result_cache", "runtime_config", "usage_daily", "user_quota")
INDEXES = tuple(sorted([name + "_pkey" for name in TABLES] + ["result_cache_last_hit_idx"]))
MANIFEST = "docs/rehearsal/container-auth-qualified-20261002/full-manifest.json"
PROVIDER_KEYS = ("ZHIPU_API_KEY", "DASHSCOPE_API_KEY", "DEEPSEEK_API_KEY", "TENCENT_SECRET_ID", "TENCENT_SECRET_KEY")
BUILD_ENV = {"PIP_INDEX_URL": "https://pypi.org/simple", "PIP_EXTRA_INDEX_URL": "",
             "PIP_ONLY_BINARY": ":all:", "PIP_RETRIES": "0", "PIP_DEFAULT_TIMEOUT": "15",
             "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
DIAGNOSTIC_MODULES = (
    "ai_gateway.app", "ai_gateway.store", "ai_gateway.config", "ai_gateway.auth", "ai_gateway.providers",
    "uvicorn.server", "uvicorn.config", "uvicorn.importer", "uvicorn.lifespan.on", "uvicorn.supervisors.multiprocess",
    "starlette.routing", "starlette.applications", "fastapi.applications", "psycopg.connection",
    "psycopg.connection_async", "psycopg.cursor", "psycopg.cursor_async", "psycopg._cursor_base",
    "psycopg._connection_base", "psycopg_pool.pool_async", "psycopg_pool.base", "asyncio.base_events",
    "asyncio.runners", "multiprocessing.spawn", "multiprocessing.process", "threading",
)
DIAGNOSTIC_EXCEPTIONS = frozenset((
    "PermissionError", "OSError", "RuntimeError", "ValueError", "TimeoutError", "MemoryError", "ImportError",
    "ModuleNotFoundError", "psycopg.OperationalError", "psycopg.InterfaceError", "psycopg.errors.InsufficientPrivilege",
    "psycopg.errors.DuplicateTable", "psycopg.errors.UndefinedTable", "psycopg.errors.DeadlockDetected",
    "psycopg.errors.SerializationFailure", "psycopg_pool.PoolTimeout", "asyncio.exceptions.CancelledError",
))
DIAGNOSTIC_EVENTS = (
    (r"Started parent process \[(\d{1,10})\]", "parent_started", None),
    (r"Stopping parent process \[(\d{1,10})\]", "parent_finished", None),
    (r"Started server process \[(\d{1,10})\]", "worker_started", None),
    (r"Finished server process \[(\d{1,10})\]", "worker_finished", None),
    (r"Waiting for child process \[(\d{1,10})\]", "child_wait", None),
    (r"Terminated child process \[(\d{1,10})\]", "child_terminated", None),
    (r"Child process \[(\d{1,10})\] died", "worker_died", "worker_died"),
    (r"Waiting for application startup\.", "startup_wait", None),
    (r"Application startup complete\.", "startup_complete", None),
    (r"Waiting for application shutdown\.", "shutdown_wait", None),
    (r"Application shutdown complete\.", "shutdown_complete", None),
    (r"Application startup failed\. Exiting\.", "startup_failed", "startup_failed"),
    (r"Application shutdown failed\. Exiting\.", "shutdown_failed", "shutdown_failed"),
    (r"ASGI 'lifespan' protocol appears unsupported\.", "lifespan_unsupported", "lifespan_unsupported"),
    (r"Received SIGTERM, exiting\.", "term_received", None),
    (r"Cancel \d{1,10} running task\(s\), timeout graceful shutdown exceeded",
     "graceful_shutdown_timeout", "graceful_shutdown_timeout"),
)


def observer_counters(controls=Path("/sys/fs/cgroup")):
    """Fixed integer fields only; unavailable counters never grant capacity."""
    fields = {"cpu.stat": ("usage_usec", "user_usec", "system_usec", "nr_periods", "nr_throttled", "throttled_usec"),
              "memory.events": ("low", "high", "max", "oom", "oom_kill", "oom_group_kill"), "pids.events": ("max",)}
    result = {}
    for name, allowed in fields.items():
        row = result[name] = {"status": "unavailable", "values": {}}
        try:
            with (controls / name).open("rb") as stream:
                raw = stream.read(4097)
            if len(raw) > 4096:
                row["status"] = "size_limit"
                continue
            values = {}
            for line in raw.splitlines():
                parts = line.split()
                if parts and parts[0].decode("ascii") in allowed:
                    key = parts[0].decode("ascii")
                    if len(parts) != 2 or key in values or not parts[1].isdigit() or len(parts[1]) > 20:
                        raise ValueError
                    number = int(parts[1])
                    if number > 2**64 - 1:
                        raise ValueError
                    values[key] = number
            row.update(status="observed", values=values)
        except (OSError, ValueError, UnicodeError):
            row.update(status="unavailable", values={})
    return result


def log_diagnostics(raw, elapsed, previous=None):
    """Classify in memory; arbitrary text is never a diagnostic output field."""
    previous = previous or {}
    text = re.sub(r"\x1b\[[0-9;]{0,32}m", "", raw[:component.SERVER_CAPTURE_BYTES].decode("utf-8", errors="replace"))
    lines = text.splitlines()
    prior_times = {(e["line"], e["event"], e["pid"]): e["observed_seconds"] for e in previous.get("events", [])}
    frames, exceptions, events = [], [], []
    first = previous.get("first_error")
    unknown, unknown_frames, truncated, traceback = 0, 0, len(raw) > component.SERVER_CAPTURE_BYTES or len(lines) > 512, False
    files = {}
    for module in DIAGNOSTIC_MODULES:
        prefix = ("/app/" if module.startswith("ai_gateway.") else "/usr/local/lib/python3.12/"
                  + ("" if module.split(".")[0] in {"asyncio", "multiprocessing", "threading"} else "site-packages/"))
        files[prefix + module.replace(".", "/") + ".py"] = module
    for number, line in enumerate(lines[:512]):
        prefix = re.match(r"^(INFO|WARNING|ERROR|CRITICAL|DEBUG):\s+(.*)$", line)
        message = prefix[2] if prefix else line
        category = None
        for pattern, event, failure in DIAGNOSTIC_EVENTS:
            match = re.fullmatch(pattern, message)
            if match and (not match.groups() or 0 < int(match[1]) <= 2**31 - 1):
                pid = int(match[1]) if match.groups() else None
                if len(events) < 64:
                    events.append({"line": number, "event": event, "pid": pid,
                                   "observed_seconds": prior_times.get((number, event, pid), elapsed)})
                else:
                    truncated = True
                category = failure
                break
        frame = re.fullmatch(r'\s*File "([^"\r\n]{1,512})", line (\d{1,7})(?:, in [^\r\n]{0,512})?', line)
        if frame:
            module = files.get(frame[1])
            if module and 0 < int(frame[2]) and len(frames) < 32:
                frames.append({"module": module, "line": int(frame[2])})
            else:
                unknown_frames += 1
                truncated |= len(frames) >= 32
        name = message.partition(":")[0]
        if ":" in message and name in DIAGNOSTIC_EXCEPTIONS:
            if name not in exceptions:
                if len(exceptions) < 8:
                    exceptions.append(name)
                else:
                    truncated = True
            category = category or "exception"
        elif traceback and not prefix and re.match(r"^[A-Za-z_][A-Za-z0-9_.]{0,127}:", message):
            category = category or "unknown"
        if message == "Traceback (most recent call last):":
            traceback, category = True, category or "traceback"
        if prefix and prefix[1] in {"ERROR", "CRITICAL"}:
            category = category or "unknown"
        if category == "unknown":
            unknown += 1
        if category and first is None:
            first = {"category": category, "observed_seconds": elapsed,
                     "capture_sha256": component.sha256(raw[:component.SERVER_CAPTURE_BYTES + 1])}
    # Preserve unidentified broad gate triggers without echoing their text or relaxing the gate.
    if first is None and any(marker in text for marker in
            ("ERROR", "Traceback", "Application startup failed", "Application shutdown failed",
             "lifespan' protocol appears unsupported", "timeout graceful shutdown exceeded", "died", "respawn")):
        first = {"category": "unknown", "observed_seconds": elapsed,
                 "capture_sha256": component.sha256(raw[:component.SERVER_CAPTURE_BYTES + 1])}
        unknown += 1
    return {"first_error": first, "events": events, "frames": frames, "exception_types": exceptions,
            "unknown_errors": unknown, "unknown_frames": unknown_frames, "truncated": truncated}


def plan(args, root):
    require(all(re.fullmatch(r"[0-9a-f]{40}", value or "")
                for value in (args.expected_commit, args.expected_tree)), "source_pin_format")
    require(not args.execute or args.output is not None, "execute_fresh_output_required")
    require(not any(getattr(args, key, None) for key in ("trust_existing_proxy_ca", "ca_file", "ca_sha256",
            "ca_der_sha256", "ca_authorization", "build_proxy_config")), "ai_database_ca_or_proxy_refused")
    image = getattr(args, "ai_image_id", None)
    require(image is None or re.fullmatch(r"sha256:[0-9a-f]{64}", image), "ai_cached_image_id_format")
    require(not args.execute or image is not None, "ai_cached_image_id_required")
    pg = json.loads((root / MANIFEST).read_bytes())["images"]["postgres"]
    require(pg["repository"] + "@" + pg["digest"] == PG_REF and pg["local_image_id"] == PG_ID
            and pg["observed_server_version_num"] == 150008, "postgres_reviewed_manifest_drift")
    pins = component.active_service_pins(root, "ai_gateway")
    require(pins.get("uvicorn") == "0.32.1", "ai_uvicorn_pin_drift")
    return {"schema": "costflow.ai_database_components.v1", "status": "planned",
            "source": {"commit": args.expected_commit, "tree": args.expected_tree, "verified": False},
            "execution": "explicit_execute_required", "plan_network_calls": 0,
            "images": {"policy": "cached-only; missing_or_mismatched_fails; no_pull_or_build",
                       "ai_image_id": image, "postgres_reference": PG_REF, "postgres_image_id": PG_ID},
            "ai": {"command": AI_COMMAND, "uvicorn": "0.32.1", "active_pins": len(pins)},
            "runtime_network": "unique_owned_internal_only", "host_ports": 0, "relay": False,
            "database": {"disposable": True, "server_version_num": 150008, "role": "ai_gw",
                         "schema": "ai_gateway", "initial_tables": [], "expected_tables": list(TABLES),
                         "role_sql_sha256": component.sha256((root / "admin_service/ai_gateway_role.sql").read_bytes())},
            "limits": {"total_seconds": TOTAL_SECONDS, "cleanup_reserved_seconds": CLEANUP_SECONDS,
                       "postgres_memory_mib": 768, "postgres_cpus": 1, "ai_memory_mib": 384, "ai_cpus": AI_CPUS,
                       "minimum_available_memory_mib": MEMORY_MIB, "disk_reserve_gib": 8,
                       "memory_admission": "observed visible headroom snapshot; hidden ancestors unknown; no guarantee",
                       "cpu_capacity": "unknown; visible upper bounds are diagnostics, not reservations",
                       "measured_minimum": False, "command_capture_bytes_per_stream": component.CAPTURE_BYTES},
            "qualification": {"native_chain": False, "windows": False, "release": False,
                              "ai_database_live_acceptance": False}}


def check_cached_images(ai, pg, args, archive_sha, root):
    # The caller inspects the full immutable reference. Docker may normalize
    # RepoDigests to 'postgres@...'; the fixed amd64 ID is the byte identity.
    require(pg.get("Id") == PG_ID and pg.get("Os") == "linux" and pg.get("Architecture") == "amd64", "postgres_cached_image_identity")
    require(ai.get("Id") == args.ai_image_id and ai.get("Os") == "linux" and ai.get("Architecture") == "amd64"
            and type(ai.get("Size")) is int and 0 < ai["Size"] <= 512 * 1024**2, "ai_cached_image_identity")
    config = ai.get("Config") or {}
    labels = config.get("Labels") or {}
    require(all(labels.get(component.SOURCE_LABEL + key) == value for key, value in
                (("commit", args.expected_commit), ("tree", args.expected_tree), ("archive-sha256", archive_sha))),
            "ai_cached_source_identity")
    require(config.get("Cmd") == AI_COMMAND and config.get("WorkingDir") == "/app"
            and not config.get("Entrypoint"), "ai_shipping_command_identity")
    from scripts import service_build_inputs

    service_build_inputs.verified_inputs(root / "ai_gateway")
    # Exact pinned OCI base + shipping ENV + maintained builder ENV. Reject
    # duplicates, missing fields, alternate values and all other PIP/proxy/secret
    # variables rather than granting a prefix-wide environment exception.
    expected = dict(row.split("=", 1) for row in json.loads(
        (root / "ai_gateway/base-image.amd64.config.json").read_bytes())["config"]["Env"])
    expected.update(BUILD_ENV)
    expected.update(PYTHONUNBUFFERED="1", PIP_NO_CACHE_DIR="1",
                    COSTFLOW_IMAGE_SOURCE_COMMIT=args.expected_commit,
                    COSTFLOW_IMAGE_SOURCE_TREE=args.expected_tree,
                    COSTFLOW_IMAGE_SOURCE_ARCHIVE_SHA256=archive_sha)
    rows = config.get("Env")
    require(isinstance(rows, list) and all(isinstance(row, str) and "=" in row for row in rows)
            and len(rows) == len(expected) and dict(row.split("=", 1) for row in rows) == expected,
            "ai_image_environment_scope")


def check_isolation(info, run, *, postgres, mounts=()):
    from scripts.real_auth_stack import LABEL

    host = info["HostConfig"]
    expected_tmpfs = ({"/tmp", "/var/lib/postgresql/data", "/var/run/postgresql"} if postgres else {"/tmp"})
    require(info["Image"] == (PG_ID if postgres else run.ai_image_id)
            and re.fullmatch(r"[0-9a-f]{64}", info["Id"]) and info["Name"] == "/" + run.owner.network + ("-postgres" if postgres else "-ai")
            and info["Config"]["Labels"].get(LABEL) == run.run_id
            and info["Config"]["User"] == ("999:999" if postgres else "1000:1000")
            and host["NetworkMode"] == run.owner.network
            and set(info["NetworkSettings"]["Networks"]) == {run.owner.network}
            and not host.get("PortBindings") and not any(info["NetworkSettings"].get("Ports", {}).values())
            and host["Memory"] == host["MemorySwap"] == (768 if postgres else 384) * 1024**2
            and host["NanoCpus"] == (1000000000 if postgres else AI_CPUS * 10**9)
            and host["PidsLimit"] == (128 if postgres else 64)
            and host["ReadonlyRootfs"] is True and host["CapDrop"] == ["ALL"] and not host.get("CapAdd")
            and host.get("Privileged") is False and "no-new-privileges" in host["SecurityOpt"]
            and host["LogConfig"]["Type"] == "none" and host["RestartPolicy"]["Name"] == "no"
            and set(host.get("Tmpfs") or {}) == expected_tmpfs, "ai_database_runtime_isolation")
    observed = [(row["Source"], row["Destination"]) for row in info["Mounts"] if row["Type"] == "bind" and row["RW"] is False]
    require(sorted(observed) == sorted(mounts) and all(row["Type"] in {"bind", "tmpfs"} for row in info["Mounts"])
            and sum(row["Type"] == "bind" for row in info["Mounts"]) == len(mounts), "ai_database_mount_isolation")


def health_response(status, raw):
    require(status == 200 and len(raw) <= 4096, "ai_health_response")
    body = json.loads(raw)
    require(isinstance(body, dict) and set(body) == {"ok"} and body["ok"] is True, "ai_health_response")


def check_runtime_limits(raw, *, postgres, inputs_only=False):
    require(type(inputs_only) is bool and (not inputs_only or not postgres), "ai_database_effective_limits")
    ai_cpus = 0.2 if inputs_only else AI_CPUS
    lines = raw.splitlines()
    require(len(lines) == 3 and len(lines[2].split()) == 2, "ai_database_effective_limits")
    memory, swap, cpu = lines
    quota, period = cpu.split()
    require(memory.isdigit() and int(memory) == (768 if postgres else 384) * 1024**2
            and swap == "0" and quota.isdigit() and period.isdigit() and int(period) > 0
            and int(quota) * 1000 == int(period) * (1000 if postgres else int(ai_cpus * 1000)),
            "ai_database_effective_limits")
    return {"memory_max_bytes": int(memory), "memory_swap_max_bytes": 0,
            "cpu_quota_us": int(quota), "cpu_period_us": int(period)}


def lifecycle_logs(raw, supervisor_pid):
    text = raw.decode("utf-8", errors="replace")
    started = [int(pid) for pid in re.findall(r"Started server process \[(\d+)\]", text)]
    finished = [int(pid) for pid in re.findall(r"Finished server process \[(\d+)\]", text)]
    return {"started_workers": started, "finished_workers": finished,
            "parent_started": text.count(f"Started parent process [{supervisor_pid}]") == 1,
            "parent_finished": text.count(f"Stopping parent process [{supervisor_pid}]") == 1,
            "startup_count": text.count("Application startup complete."),
            "shutdown_count": text.count("Application shutdown complete."),
            "startup_or_shutdown_error": any(marker in text for marker in
                ("ERROR", "Traceback", "Application startup failed", "Application shutdown failed",
                 "lifespan' protocol appears unsupported", "timeout graceful shutdown exceeded", "died", "respawn")),
            "logs_sha256": component.sha256(raw)}


def worker_snapshot(pids, parent):
    rows = [component.proc_identity(pid) for pid in pids]
    require(len(pids) == 2 and len(set(pids)) == 2 and all(row and row["pgrp"] == parent for row in rows),
            "ai_worker_identity")
    require(all(int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1]) == parent for pid in pids),
            "ai_worker_parent_identity")
    return rows


def observe_supervisor(argv, *, cwd=None, env=None, port=8080, startup_seconds=40, shutdown_seconds=15):
    """Observe real child/group identities and complete logs, never supervisor exit alone."""
    import tempfile

    require(sys.platform == "linux" and 0 < startup_seconds <= 40 and 0 < shutdown_seconds <= 15, "ai_observer_bounds")
    began = time.monotonic()
    diagnostic = {"schema": "costflow.ai_observer_diagnostics.v1", "term_sent_seconds": None,
                  "resource_counters": {"before": observer_counters()}, "logs": log_diagnostics(b"", 0)}
    record = {"requested_signal": "SIGTERM", "health_passed": False, "stable_workers": False, "startup_timeout": False,
              "signal_sent": False, "forced_kill": False, "shutdown_timeout": False, "child_reaped": False}
    record["diagnostics"] = diagnostic
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with tempfile.TemporaryFile() as capture:
        process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=capture,
            stderr=subprocess.STDOUT, start_new_session=True, preexec_fn=component.server_file_limit)
        identity = component.proc_identity(process.pid)
        workers = []
        try:
            require(identity and identity["pgrp"] == process.pid, "ai_supervisor_identity")
            record["supervisor_identity"] = identity
            end, previous, stable_since = time.monotonic() + startup_seconds, None, None
            while process.poll() is None and time.monotonic() < end:
                raw = os.pread(capture.fileno(), component.SERVER_CAPTURE_BYTES, 0)
                elapsed = round(time.monotonic() - began, 6)
                diagnostic["logs"] = log_diagnostics(raw, elapsed, diagnostic["logs"])
                logs = lifecycle_logs(raw, process.pid)
                if len(logs["started_workers"]) > 2 and diagnostic["logs"]["first_error"] is None:
                    diagnostic["logs"]["first_error"] = {"category": "additional_worker_start",
                        "observed_seconds": elapsed, "capture_sha256": component.sha256(raw)}
                require(not logs["startup_or_shutdown_error"] and len(logs["started_workers"]) <= 2, "ai_startup_error_or_respawn")
                if len(logs["started_workers"]) == 2 and logs["startup_count"] == 2:
                    workers = worker_snapshot(logs["started_workers"], process.pid)
                    try:
                        with opener.open(f"http://127.0.0.1:{port}/ai/health", timeout=0.5) as response:
                            health_response(response.status, response.read(4097))
                        record["health_passed"] = True
                        if workers != previous:
                            previous, stable_since = workers, time.monotonic()
                        elif time.monotonic() - stable_since >= 1:
                            record.update(stable_workers=True, worker_identities=workers)
                            break
                    except (OSError, TimeoutError):
                        pass
                time.sleep(0.05)
            if not record["stable_workers"] and process.poll() is None:
                record["startup_timeout"] = True
        except (Exception, KeyboardInterrupt) as error:
            code = str(error) if isinstance(error, component.ComponentBlocked) else None
            record["observer_error"] = code if code in {"ai_supervisor_identity", "ai_startup_error_or_respawn",
                "ai_worker_identity", "ai_worker_parent_identity", "ai_health_response"} else "unknown"
            if diagnostic["logs"]["first_error"] is None:
                diagnostic["logs"]["first_error"] = {"category": "unknown",
                    "observed_seconds": round(time.monotonic() - began, 6),
                    "exception_type_sha256": component.sha256(type(error).__name__.encode())}
        finally:
            if process.poll() is None:
                require(component.proc_identity(process.pid) == identity, "ai_supervisor_identity_changed")
                process.send_signal(signal.SIGTERM)
                record["signal_sent"] = True
                diagnostic["term_sent_seconds"] = round(time.monotonic() - began, 6)
            try:
                process.wait(timeout=shutdown_seconds)
                record["child_reaped"] = True
            except subprocess.TimeoutExpired:
                record.update(shutdown_timeout=True, forced_kill=True)
                require(component.proc_identity(process.pid) == identity, "ai_supervisor_identity_changed_before_kill")
                os.killpg(identity["pgrp"], signal.SIGKILL)
                process.wait(timeout=2)
                record["child_reaped"] = True
            record["child_returncode"] = process.returncode
            record["supervisor_identity_gone"] = component.proc_identity(process.pid) != identity
            record["worker_identities_gone"] = len(workers) == 2 and all(component.proc_identity(row["pid"]) != row for row in workers)
            remaining, errors = component.observe_group(process.pid)
            settle = time.monotonic() + 2
            while remaining and not errors and time.monotonic() < settle:
                time.sleep(0.05)
                remaining, errors = component.observe_group(process.pid)
            record.update(process_group_remaining=remaining, process_group_read_errors=errors)
            if remaining and not errors and all(component.proc_identity(row["pid"]) == row for row in remaining):
                record["forced_kill"] = True
                os.killpg(process.pid, signal.SIGKILL)
            size = os.fstat(capture.fileno()).st_size
            raw = os.pread(capture.fileno(), component.SERVER_CAPTURE_BYTES + 1, 0)
            diagnostic["logs"] = log_diagnostics(raw, round(time.monotonic() - began, 6), diagnostic["logs"])
            diagnostic["resource_counters"]["after"] = observer_counters()
            try:
                record.update(lifecycle_logs(raw, process.pid))
            except ValueError:
                record["observer_error"] = "unknown"  # Malformed PID text fails, but safe diagnostics still leave the payload.
            record.update(captured_bytes=size, capture_complete=len(raw) == size,
                          capture_limit_reached=size >= component.SERVER_CAPTURE_BYTES)
    return record


def shutdown_verdict(record):
    workers = [row.get("pid") for row in record.get("worker_identities", [])]
    return bool(record.get("uvicorn_version") == "0.32.1" and record.get("requested_signal") == "SIGTERM"
        and record.get("child_returncode") == 0 and len(workers) == len(set(workers)) == 2
        and record.get("started_workers") == workers and sorted(record.get("finished_workers", [])) == sorted(workers)
        and record.get("startup_count") == record.get("shutdown_count") == 2
        and all(record.get(key) is True for key in ("health_passed", "stable_workers", "signal_sent", "child_reaped",
            "supervisor_identity_gone", "worker_identities_gone", "parent_started", "parent_finished", "capture_complete"))
        and all(record.get(key) is False for key in ("forced_kill", "startup_timeout", "shutdown_timeout", "startup_or_shutdown_error", "capture_limit_reached"))
        and record.get("process_group_remaining") == [] and record.get("process_group_read_errors") == 0
        and "observer_error" not in record)


def payload_result(raw):
    rows = [json.loads(line) for line in raw.splitlines() if line.startswith("{")]
    require(1 <= len(rows) <= 2 and all(isinstance(row, dict) for row in rows), "ai_payload_record")
    observations = [row for row in rows if set(row) == {"lifecycle", "application_bytes", "active_pins", "runtime_limits"}]
    errors = [row for row in rows if set(row) == {"status", "error"} and row["status"] == "failed"
              and isinstance(row["error"], str) and re.fullmatch(r"[A-Za-z_]{1,80}", row["error"])]
    require(len(observations) <= 1 and len(observations) + len(errors) == len(rows), "ai_payload_record")
    # Preserve the observer's classified terminal even when it is followed by
    # the payload's coded failure. Raw application/server logs never leave it.
    return (observations[0] if observations else errors[0]), len(rows) == 1 and bool(observations)


def check_application_inputs(expected, application_root=Path("/app")):
    root = application_root / "ai_gateway"
    require(root.is_dir() and root == root.resolve() and all(not path.is_symlink() for path in root.rglob("*")), "ai_application_layout")
    files = {str(path.relative_to(root)): component.sha256(path.read_bytes()) for path in root.rglob("*")
             if path.is_file() and "__pycache__" not in path.parts}
    require(files == expected["files"], "ai_application_bytes")
    actual = {re.sub(r"[-_.]+", "-", d.metadata["Name"]).lower(): d.version for d in importlib.metadata.distributions()}
    require(all(actual.get(name) == version for name, version in expected["pins"].items()), "ai_active_pin_inventory")
    require(actual.get("uvicorn") == "0.32.1", "ai_uvicorn_version_drift")
    return actual


def container_check(expected_file):
    expected = json.loads(Path(expected_file).read_bytes())
    actual = check_application_inputs(expected)
    controls = Path("/sys/fs/cgroup")
    limits = check_runtime_limits("\n".join((controls / name).read_text().strip()
        for name in ("memory.max", "memory.swap.max", "cpu.max")), postgres=False)
    component.import_component_app("ai_gateway")
    record = observe_supervisor(AI_COMMAND)
    record["uvicorn_version"] = actual["uvicorn"]
    print(json.dumps({"lifecycle": record, "application_bytes": "passed", "active_pins": len(expected["pins"]),
                      "runtime_limits": limits}), flush=True)
    require(shutdown_verdict(record), "ai_worker_lifecycle_failed")


def database_sql(run, database, sql, *, seed=False):
    if seed:
        # Suppress statement/error-context logging before substituting a password
        # in this one disposable admin session. psql reads its own environment;
        # neither shell expansion nor psql -v puts a password into process argv.
        sql = ("SET log_statement = 'none';\nSET log_min_error_statement = 'panic';\n"
               "SET log_min_duration_statement = -1;\nSET log_error_verbosity = 'terse';\n"
               "\\getenv role_password CF_AI_PASSWORD\n" + sql)
    encoded = base64.b64encode(sql.encode()).decode("ascii")
    command = ('printf %s "$1" | base64 -d | PGPASSWORD="$POSTGRES_PASSWORD" '
               'psql -X -qAt -v ON_ERROR_STOP=1 -h 127.0.0.1 -U postgres -d "$2"')
    if seed:
        # gexec/client failures can echo expanded SQL. Discard both raw streams
        # for the password-bearing session and export only a fixed failure code.
        command += " >/dev/null 2>&1 || { printf '%s\\n' 'ai_database_seed_failed' >&2; exit 1; }"
    return run.docker("exec", run.owner.network + "-postgres", "sh", "-c", command,
                      "cf-ai-sql", encoded, database).strip()


def wait_for_database(run, database):
    for _ in range(30):
        # Official entrypoint's temporary init server listens only on a Unix
        # socket. TCP admission must precede the actual target-database query.
        result = run.command(["docker", "exec", run.owner.network + "-postgres", "pg_isready",
                              "-h", "127.0.0.1", "-t", "1", "-U", "postgres", "-d", database], timeout=2)
        if result.returncode == 0:
            row = json.loads(database_sql(run, database, "SELECT json_build_object('database', current_database(), "
                                           "'version', current_setting('server_version_num')::int);"))
            require(isinstance(row, dict) and row.get("database") == database
                    and type(row.get("version")) is int and row["version"] == 150008, "postgres_target_database_identity")
            return row
        time.sleep(0.2)
    raise component.ComponentBlocked("postgres_readiness_timeout")


def catalog_sql():
    return """SELECT json_build_object(
      'version', current_setting('server_version_num')::int,
      'tables', (SELECT coalesce(json_agg(json_build_object('name',c.relname,'owner',pg_get_userbyid(c.relowner)) ORDER BY c.relname),'[]')
                 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='ai_gateway' AND c.relkind='r'),
      'indexes', (SELECT coalesce(json_agg(json_build_object('name',c.relname,'owner',pg_get_userbyid(c.relowner),
                    'valid',i.indisvalid,'ready',i.indisready) ORDER BY c.relname),'[]') FROM pg_class c
                 JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_index i ON i.indexrelid=c.oid WHERE n.nspname='ai_gateway'),
      'role_safe', (SELECT NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolreplication AND NOT rolbypassrls
                     AND NOT rolinherit AND rolcanlogin AND rolconfig=ARRAY['search_path=ai_gateway'] FROM pg_roles WHERE rolname='ai_gw'),
      'schema_create', has_schema_privilege('ai_gw','ai_gateway','CREATE'),
      'public_create', has_schema_privilege('ai_gw','public','CREATE'),
      'sessions', (SELECT count(*) FROM pg_stat_activity WHERE usename='ai_gw'));
    """


def check_catalog(row, *, initial):
    require(type(row.get("version")) is int and row["version"] == 150008 and row.get("role_safe") is True
            and row.get("schema_create") is True and row.get("public_create") is False
            and type(row.get("sessions")) is int and row["sessions"] == 0, "ai_database_role_or_connections")
    tables, indexes = row.get("tables"), row.get("indexes")
    require(tables == ([] if initial else [{"name": name, "owner": "ai_gw"} for name in TABLES]), "ai_database_tables")
    require(indexes == ([] if initial else [{"name": name, "owner": "ai_gw", "valid": True, "ready": True} for name in INDEXES]),
            "ai_database_indexes")


def visible_controls(*, proc, names):
    """Sample this namespace's visible ancestors; never infer hidden controls."""
    groups = [line.split(":", 2) for line in (proc / "self/cgroup").read_text().splitlines()]
    require(all(len(parts) == 3 for parts in groups)
            and not any("memory" in parts[1].split(",") for parts in groups), "visible_cgroup_layout")
    groups = [parts[2] for parts in groups if parts[:2] == ["0", ""]]
    mounts = [line.split(" - ", 1) for line in (proc / "self/mountinfo").read_text().splitlines()]
    mounts = [before.split() for before, after in mounts if after.split()[0] == "cgroup2"]
    require(len(groups) == len(mounts) == 1, "visible_cgroup_layout")
    def unescape(value):
        return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), value)
    group, mount_root = PurePosixPath(groups[0]), PurePosixPath(unescape(mounts[0][3]))
    base = Path(unescape(mounts[0][4]))
    require(group.is_absolute() and ".." not in group.parts and base.is_absolute()
            and base.resolve() == base, "visible_cgroup_layout")
    # /.. is read only as the visible namespace view, never a complete hierarchy.
    relative = group.relative_to("/" if str(mount_root) == "/.." else mount_root)
    path = base / relative
    row = {"mount_root": str(mount_root), "group": str(group), "visible_controls": []}
    while True:
        require(path.resolve() == path and path.is_relative_to(base), "visible_cgroup_layout")
        values = {"relative_path": str(path.relative_to(base))}
        for name in names:
            control = path / name
            require(not control.is_symlink(), "visible_cgroup_layout")
            values[name] = control.read_text().strip() if control.exists() else None
        row["visible_controls"].append(values)
        if path == base:
            return row
        path = path.parent


def cpu_diagnostics(info, *, proc=Path("/proc")):
    """Read visible controls without interpreting an upper bound as capacity."""
    row = {"capacity": "unknown", "admission_gate": False, "hierarchy_complete": False}
    try:
        from scripts import phase9_synthetic_api_rehearsal as runtime

        row["strict_reader"] = runtime.ten_service_cpu_headroom(docker_cpu_count=info.get("NCPU"), proc=proc)
        row["hierarchy_complete"] = row["strict_reader"]["hierarchy_complete"]
    except Exception:
        row["strict_reader"] = "unverified"
    try:
        row["affinity_cpus"] = sorted(os.sched_getaffinity(0))
        row.update(visible_controls(proc=proc, names=("cpu.max", "cpuset.cpus.effective")))
    except Exception:
        row["visible_controls_error"] = "unverified"
    row["ancestors_unverified"] = not row["hierarchy_complete"]
    return row


def check_memory_capacity(info, capacity, *, proc=Path("/proc")):
    """Require an observed visible snapshot, not full effective/guaranteed RAM."""
    row = {"scope": "observed_visible_headroom", "hierarchy_complete": False,
           "hidden_ancestors": "unknown", "guaranteed": False, "status": "unverified",
           "required_bytes": MEMORY_MIB * 1024**2}
    capacity["memory"] = row
    try:
        fields = [line.split() for line in (proc / "meminfo").read_text().splitlines()
                  if line.startswith("MemAvailable:")]
        require(len(fields) == 1 and len(fields[0]) == 3 and fields[0][2] == "kB"
                and re.fullmatch(r"[0-9]+", fields[0][1]) is not None
                and type(info.get("MemTotal")) is int and info["MemTotal"] > 0, "memory_snapshot_format")
        host = int(fields[0][1]) * 1024
        row.update(host_mem_available_bytes=host, docker_mem_total_bytes=info["MemTotal"])
        row.update(visible_controls(proc=proc, names=("memory.max", "memory.current")))
        bounds = [host, info["MemTotal"]]
        for level in row["visible_controls"]:
            limit, used = level["memory.max"], level["memory.current"]
            require(isinstance(limit, str) and (limit == "max" or re.fullmatch(r"[0-9]+", limit) is not None)
                    and isinstance(used, str) and re.fullmatch(r"[0-9]+", used) is not None, "memory_snapshot_format")
            level["usage_bytes"] = int(used)
            level["declared_unlimited"] = limit == "max"
            level["limit_bytes"] = None if limit == "max" else int(limit)
            level["headroom_bytes"] = None if limit == "max" else max(0, int(limit) - int(used))
            if limit != "max":
                bounds.append(level["headroom_bytes"])
        row["finite_visible_budget_count"] = len(bounds) - 2
    except (OSError, ValueError, IndexError, component.ComponentBlocked):
        raise component.ComponentBlocked("ai_database_memory_snapshot_unverified") from None
    if not row["finite_visible_budget_count"]:
        row.update(status="visible_finite_budget_missing", threshold_passed=False)
        raise component.ComponentBlocked("ai_database_visible_finite_memory_budget_missing")
    row.update(status="observed", observed_visible_headroom_bytes=min(bounds),
               threshold_passed=min(bounds) >= row["required_bytes"])
    require(row["observed_visible_headroom_bytes"] >= row["required_bytes"], "ai_database_memory_headroom")
    return row


def run_checks(run, args, root, report, *, proc=Path("/proc")):
    info = json.loads(run.docker("info", "--format", "{{json .}}"))
    report["capacity"] = component.check_docker_capacity(info)
    report["capacity"]["cpu"] = cpu_diagnostics(info, proc=proc)
    check_memory_capacity(info, report["capacity"], proc=proc)
    context = run.context("ai_gateway", ["ai_gateway"]) / "ai_gateway"
    archive_sha = component.sha256((run.private / "ai_gateway.tar").read_bytes())
    check_cached_images(run.inspect("image", args.ai_image_id), run.inspect("image", PG_REF), args, archive_sha, root)
    expected = run.file(run.private / "ai-expected.json", json.dumps({"pins": component.active_service_pins(root, "ai_gateway"),
        "files": {str(p.relative_to(context)): component.sha256(p.read_bytes()) for p in context.rglob("*") if p.is_file()}}).encode())
    payload = run.file(run.private / "ai_database_validation.py", Path(__file__).read_bytes())
    shared = run.file(run.private / "service_component_validation.py", Path(component.__file__).read_bytes())
    for path in (expected, payload, shared):
        path.chmod(0o644)
    run.ai_image_id = args.ai_image_id
    run.owner.image_ids = {"postgres": PG_ID}
    # ComponentRun replaces run_id; rebind the network before its first mutation.
    run.owner.network = "cf-ai-" + run.run_id
    run.owner.create_network()
    database = "cf_ai_" + run.run_id
    admin_password, ai_password = secrets.token_hex(24), secrets.token_hex(24)
    run.owner.create("postgres", PG_REF, {"POSTGRES_PASSWORD": admin_password, "CF_AI_PASSWORD": ai_password,
        "POSTGRES_DB": database, "POSTGRES_INITDB_ARGS": "--auth-host=scram-sha-256 --auth-local=trust"})
    pg_name = run.owner.network + "-postgres"
    pg_info = run.inspect("container", pg_name)
    check_isolation(pg_info, run, postgres=True)
    run.owner.containers[-1] = (pg_info["Id"], PG_ID)
    report["postgres_runtime_limits"] = check_runtime_limits(run.docker("exec", pg_info["Id"], "sh", "-c",
        "cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/memory.swap.max /sys/fs/cgroup/cpu.max").strip(), postgres=True)
    report["database_identity"] = wait_for_database(run, database)
    role_sql = (root / "admin_service/ai_gateway_role.sql").read_text()
    # The reviewed role script sees the already-created temporary role and keeps
    # its grants/revokes/search_path intact. No application DDL is seeded here.
    seed = "SELECT format('CREATE ROLE ai_gw LOGIN PASSWORD %L NOINHERIT', :'role_password') \\gexec\n" + role_sql
    database_sql(run, database, seed, seed=True)
    initial = json.loads(database_sql(run, database, catalog_sql()))
    check_catalog(initial, initial=True)
    report["initial_database"] = initial
    env_file = run.owner.private_file("ai.env", "AI_GW_DSN=postgresql://ai_gw:" + ai_password + "@postgres:5432/" + database
        + "?options=-c%20search_path%3Dai_gateway\nPYTHONDONTWRITEBYTECODE=1\nPYTHONPYCACHEPREFIX=/tmp/pycache\n"
        + "".join(key + "=\n" for key in (*PROVIDER_KEYS, "SUPABASE_ANON_KEY", "ADMIN_USER_IDS")))
    name = run.owner.network + "-ai"
    require(run.owner.inspect("container", name, absent_ok=True) is None, "ai_container_name_collision")
    run.owner.containers.append((name, args.ai_image_id))
    mounts = [(str(path), target) for path, target in ((expected, "/opt/ai-expected.json"),
        (payload, "/opt/ai_database_validation.py"), (shared, "/opt/service_component_validation.py"))]
    argv = ["create", "--name", name, "--label", "com.costflow.auth-rehearsal=" + run.run_id,
        "--pull=never", "--platform=linux/amd64", "--network=" + run.owner.network, "--user=1000:1000",
        "--env-file", str(env_file), "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--memory=384m", "--memory-swap=384m", f"--cpus={AI_CPUS}", "--pids-limit=64", "--restart=no", "--log-driver=none",
        "--tmpfs=/tmp:rw,noexec,nosuid,size=16m,uid=1000,gid=1000", "--entrypoint=/usr/bin/timeout"]
    for path, target in mounts:
        argv.extend(["--mount", f"type=bind,source={path},target={target},readonly"])
    cid = run.docker(*argv, args.ai_image_id, "-s", "TERM", "-k", "3", "75", "sh", "-c",
        "python -m pip --isolated check && python -B /opt/ai_database_validation.py --container-check /opt/ai-expected.json").strip()
    require(re.fullmatch(r"[0-9a-f]{64}", cid), "ai_container_id")
    run.owner.containers[-1] = (cid, args.ai_image_id)
    check_isolation(run.inspect("container", cid), run, postgres=False, mounts=mounts)
    result = run.command(["docker", "start", "--attach", cid], timeout=80)
    state = run.inspect("container", cid)
    terminal = state["State"]
    report["ai_container_terminal"] = {
        "running": terminal.get("Running") if type(terminal.get("Running")) is bool else None,
        "exit_code": terminal.get("ExitCode") if type(terminal.get("ExitCode")) is int
            and -2**31 <= terminal["ExitCode"] < 2**31 else None,
        "oom_killed": terminal.get("OOMKilled") if type(terminal.get("OOMKilled")) is bool else None,
        "restart_count": state.get("RestartCount") if type(state.get("RestartCount")) is int
            and 0 <= state["RestartCount"] < 2**31 else None,
    }
    (run.output / "ai-database.json").write_text(json.dumps(report, indent=2) + "\n")
    observed, complete = payload_result(result.stdout)
    report["ai_result"] = observed
    if complete:
        limits = observed.get("runtime_limits") or {}
        check_runtime_limits(f"{limits.get('memory_max_bytes')}\n{limits.get('memory_swap_max_bytes')}\n"
                             f"{limits.get('cpu_quota_us')} {limits.get('cpu_period_us')}", postgres=False)
    require(result.returncode == 0 and state["Id"] == cid and state["State"]["Running"] is False and state["State"]["ExitCode"] == 0
            and state["State"]["OOMKilled"] is False and state["RestartCount"] == 0
            and complete and observed.get("application_bytes") == "passed" and shutdown_verdict(observed.get("lifecycle", {})), "ai_runtime_terminal")
    final = json.loads(database_sql(run, database, catalog_sql()))
    check_catalog(final, initial=False)
    require(database_sql(run, database, "SELECT count(*) FROM ai_gateway.provider_secrets;") == "0", "ai_provider_secret_rows")
    pg_final = run.inspect("container", pg_info["Id"])
    require(pg_final["State"]["Running"] is True and pg_final["State"]["OOMKilled"] is False
            and pg_final["RestartCount"] == 0, "postgres_runtime_terminal")
    report.update(final_database=final, provider_secret_rows=0, ai_archive_sha256=archive_sha, status="passed")


def execute(args, root, report):
    from scripts import cloud_dev, real_auth_stack

    require(sys.platform == "linux" and os.geteuid() != 0, "ordinary_linux_user_required")
    require(component.shutil.which("docker", path=real_auth_stack.clean_env()["PATH"]) is not None, "docker_missing")
    require(Path("/var/run/docker.sock").is_socket() and os.access("/var/run/docker.sock", os.R_OK | os.W_OK), "docker_socket_permission")
    require(root.resolve() == cloud_dev.ROOT.resolve(), "entry_source_root_mismatch")
    report["source"] = {**cloud_dev.check_source(args.expected_commit, args.expected_tree), "verified": True}
    output = cloud_dev.fresh_output(str(args.output))
    report.update(status="running", execution="linux_ai_disposable_database")
    run = None
    def interrupted(signum, frame):
        raise component.ComponentBlocked("ai_database_interrupted")
    handlers = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        (output / "ai-database.json").write_text(json.dumps(report, indent=2) + "\n")
        run = component.ComponentRun(root, output, time.monotonic() + TOTAL_SECONDS)
        run.prepare({})
        run_checks(run, args, root, report)
    except (Exception, KeyboardInterrupt) as error:
        report.update(status="failed", error=str(error) if isinstance(error, component.ComponentBlocked) else type(error).__name__)
    finally:
        try:
            with real_auth_stack.deferred_signals():
                report["cleanup"] = run.cleanup(discover_builds=False) if run else {"complete": True, "errors": []}
                report["command_diagnostics"] = run.diagnostics if run else []
                report["images_retained_local_cache"] = True
                try:
                    cloud_dev.check_source(args.expected_commit, args.expected_tree)
                    report["source_unchanged"] = True
                except Exception:
                    report.update(status="failed", source_unchanged=False)
                if not report["cleanup"]["complete"] or signal.sigpending() & {signal.SIGINT, signal.SIGTERM}:
                    report["status"] = "failed"
                report["qualification"]["ai_database_live_acceptance"] = report["status"] == "passed"
                (output / "ai-database.json").write_text(json.dumps(report, indent=2) + "\n")
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
    return report


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 3 and sys.argv[1] == "--container-check", "internal_ai_payload_only")
        container_check(sys.argv[2])
    except Exception as error:
        print(json.dumps({"status": "failed", "error": str(error) if isinstance(error, component.ComponentBlocked) else type(error).__name__}), flush=True)
        raise SystemExit(1) from None
