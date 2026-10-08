#!/usr/bin/env python3
"""Run cached synthetic API fixtures or an explicitly admitted ten-service CI stack.

Dry-run by default. Ten-service execution uses real pinned providers and current
protocol/SQL/worker readbacks. No pulls, installs, production data or acceptance.
"""

import argparse
import asyncio
import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import time
import traceback
import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import httpx  # noqa: E402
import phase9_synthetic_migration_rehearsal as smoke  # noqa: E402
import psutil  # noqa: E402
import psycopg  # noqa: E402
from psycopg import sql  # noqa: E402
from psycopg.conninfo import conninfo_to_dict  # noqa: E402

from costflow.services.source_delta import (  # noqa: E402
    build_source_inventory,
    normalized_source_row,
)
from scripts import real_auth_stack as auth_stack  # noqa: E402

# A proposal for an existing two-CPU Linux CI job, not Lighthouse capacity.
TEN_GIB = 1024**3
TEN_PG_REF = "supabase/postgres@sha256:af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b"
TEN_PG_ID = "sha256:8613ba8eab946dff6674a2db6aab75b80aa101da39035fe20f62b0c7591ab35d"
TEN_LABEL = "com.costflow.synthetic.ten-service"
TEN_LIMITS = {
    "db": (512, 500), "auth": (256, 200), "kong": (256, 200),
    "rest": (128, 100), "supavisor": (512, 250), "business_api": (384, 200),
    "admin_service": (192, 100), "ai_gateway": (384, 200),
    "projection_job_executor": (512, 150), "diagnostics_retention": (128, 100),
}
TEN_VENDOR_IDS = {
    "db": TEN_PG_ID,
    "auth": "sha256:369913f15697d0b2f41fd556ce39f6f979512649f40c2e2e1abf4ed03b5591e7",
    "kong": "sha256:d2ccf3dc8b789c7afd999c1290e119a19a3ade5512586a6b1a83b2f0c4c6e62a",
    "rest": "sha256:f4cf0696ca63f31ea41adfe8f49fd2977ea8708a6153c218180713d64669586d",
    "supavisor": "sha256:992c366444f204bd97d05abbb0cc62d0c60bbe702dfeb2175e95cd2e46756b25",
}
TEN_COMMANDS = {
    "db": ["docker-entrypoint.sh", "postgres", "-D", "/etc/postgresql"],
    "auth": ["auth"], "rest": ["/bin/postgrest"],
    "kong": ["/entrypoint.sh", "kong", "docker-start"],
    "business_api": ["uvicorn", "business_api.app:app", "--host", "0.0.0.0", "--port", "8080"],
    "admin_service": ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"],
    "ai_gateway": ["uvicorn", "ai_gateway.app:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "2"],
    "projection_job_executor": ["python", "-m", "business_api.compute_projection_jobs", "--loop"],
    "supavisor": ["/usr/bin/tini", "-s", "-g", "--", "/app/limits.sh", "/bin/sh", "-c",
                  '/app/bin/migrate && /app/bin/supavisor eval "$(cat /etc/pooler/pooler.exs)" && /app/bin/server'],
}
TEN_HTTP_HEALTH = {
    "auth": ("auth", 9999, "/health", 200),
    "kong_auth": ("kong", 8000, "/auth/v1/health", 200),
    "business_ready": ("business_api", 8080, "/ready", 200),
    "admin_service": ("admin_service", 8080, "/health", 200),
    "ai_gateway": ("ai_gateway", 8080, "/ai/health", 200),
    "supavisor": ("supavisor", 4000, "/api/health", 204),
}
TEN_ENTRYPOINT = ["/deadline/ld-musl-x86_64.so.1", "/deadline/busybox", "sh", "-c",
    '/deadline/ld-musl-x86_64.so.1 /deadline/busybox timeout -s TERM -k 5 600 "$@"\n'
    'result=$?\nexit "$result"', "--"]
TEN_HELPERS = {"busybox": "f3547b3d78d08a028a4833ddb83b77cf012838c078bfd2b76355f53d1d8bba62",
               "ld-musl-x86_64.so.1": "99eab0629ed5e6bc258bea735a128d1de30c5a8b52f39eed4919452d03c6c4ee"}
TEN_RUNTIME_STAGES = (
    "runtime_admission", "runtime_observation", "runtime_evidence_directory", "runtime_owner", "resource_admission", "runtime_target",
    "image_inventory", "deadline_helpers", "deadline_probes", "private_network", "db_files", "db_create", "db_start",
    "db_relay", "db_ready", "db_bootstrap_identity", "db_login_roles", "db_owner_roles", "db_role_passwords",
    "db_shadow_create", "db_seed_schema", "db_auth_schema", "db_pooler_database", "db_pooler_schema", "db_initializer",
    "auth_create", "auth_start", "rest_create", "rest_start", "kong_create", "kong_start", "supavisor_create", "supavisor_start",
    "business_api_create", "business_api_start", "admin_service_create", "admin_service_start", "ai_gateway_create", "ai_gateway_start",
    "projection_job_executor_create", "projection_job_executor_start", "diagnostics_retention_create", "diagnostics_retention_start",
    "health_native", "health_http", "schema_sql", "pooler_sql", "ai_worker_count", "snapshot_first", "snapshot_second",
    "auth_relays", "auth_health", "admin_boundary", "auth_protocol", "auth_session_sql", "tls_material", "tls_relays",
    "tls_health", "tls_rejections", "tls_protocol", "admin_workflow", "admin_totp", "admin_sql", "worker_bootstrap",
    "worker_protected_before", "worker_import", "worker_jobs", "worker_sql", "worker_provider", "worker_protected_after",
    "retention_sql", "common_running_window", "runtime_cleanup", "cleanup_inventory", "cleanup_sampler",
    "cleanup_proof", "acceptance_check", "proof_readback", "receipt_write", "core_cleanup", "helper_cleanup",
    "image_cleanup", "outer_cleanup", "cleanup_monitor", "owned_recovery", "runtime_metadata")


def _ten_stage(owner, stage):
    smoke.require(stage in TEN_RUNTIME_STAGES, "ten_service_diagnostic_stage")
    owner.stage = stage


def _ten_failure(error, stage, owner=None):
    from scripts.ten_service_cloud_ci import runtime_failure_metadata
    value = {"stage": stage, "exception_type": type(error).__name__,
        "reason": str(error) if isinstance(error, (smoke.SmokeFailure, auth_stack.contract.RehearsalBlocked))
            else "ten_service_execution_failed",
        "errno": getattr(error, "errno", None), "exit_code": getattr(error, "returncode", None),
        "sqlstate": getattr(error, "sqlstate", None)}
    if isinstance(error, httpx.HTTPStatusError):
        value["http_status"] = error.response.status_code
    if owner is not None and stage == "health_http":
        value["http_probe"] = getattr(owner, "http_probe", None)
    if owner is not None and stage in {"db_seed_schema", "admin_sql"}:
        value["sql_probe"] = getattr(owner, "sql_probe", None)
    if isinstance(error, OSError) and type(error.filename) is str:
        path = Path(error.filename)
        if not path.is_absolute():
            value["source_path"] = path.as_posix()
        elif path.is_relative_to(ROOT):
            value["source_path"] = path.relative_to(ROOT).as_posix()
    if not isinstance(error, (smoke.SmokeFailure, auth_stack.contract.RehearsalBlocked)):
        value["reason"] = ("database_exception" if isinstance(error, psycopg.Error) else
            "http_exception" if isinstance(error, httpx.HTTPError) else
            "os_exception" if isinstance(error, OSError) else "python_exception")
    frames = traceback.extract_tb(error.__traceback__)
    value["source_frames"] = [{"file": Path(f.filename).resolve().relative_to(ROOT).as_posix(), "line": f.lineno}
        for f in frames if Path(f.filename).suffix == ".py" and Path(f.filename).resolve().is_relative_to(ROOT)][-4:]
    if owner is not None and isinstance(error, auth_stack.contract.RehearsalBlocked) and str(error) in {
            "docker:command_failed", "docker:command_rejected"}:
        value["command"] = getattr(owner, "last_command_failure", None)
    return runtime_failure_metadata(ROOT, value)


def _ten_digest(value):
    smoke.require(type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value), "ten_service_digest")
    return value


def _ten_age(value, *, now, maximum):
    try:
        observed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise smoke.SmokeFailure("ten_service_observation_time") from None
    smoke.require(observed.tzinfo is not None and -5 <= (now - observed).total_seconds() <= maximum,
                  "ten_service_stale_observation")


def ten_service_cpu_headroom(*, docker_cpu_count, proc=Path("/proc")):
    """Bound CPU by affinity and every visible v2 quota, including mount root.

    A quota at the visible root identifies a namespace/bind view with hidden
    ancestors. Its bound is still measured, but that view cannot admit a run.
    An initial hierarchy root has no cpu.max; verify its CPU controller instead.
    These are upper bounds, not reserved capacity or a host CPU-count fallback.
    """
    limits, levels, root_has_quota = [], 0, False
    try:
        smoke.require(type(docker_cpu_count) is int and docker_cpu_count > 0,
                      "ten_service_cpu_hierarchy_unverified")
        affinity = len(os.sched_getaffinity(0)) * 1000
        smoke.require(affinity > 0, "ten_service_cpu_hierarchy_unverified")
        groups = [line.split(":", 2) for line in (proc / "self/cgroup").read_text().splitlines()]
        smoke.require(all(len(row) == 3 for row in groups)
                      and not any("cpu" in row[1].split(",") for row in groups),
                      "ten_service_cpu_hierarchy_unverified")
        matches = [row[2] for row in groups if row[:2] == ["0", ""]]
        mounts = [line.split(" - ", 1) for line in (proc / "self/mountinfo").read_text().splitlines()]
        mounts = [before.split() for before, after in mounts if after.split()[0] == "cgroup2"]
        smoke.require(len(matches) == len(mounts) == 1, "ten_service_cpu_hierarchy_unverified")
        def unescape(value):
            return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), value)
        group, root = PurePosixPath(matches[0]), PurePosixPath(unescape(mounts[0][3]))
        base = Path(unescape(mounts[0][4]))
        smoke.require(root == PurePosixPath("/") and group.is_absolute() and ".." not in group.parts
                      and base.is_absolute() and base.resolve() == base,
                      "ten_service_cpu_hierarchy_unverified")
        path = base / group.relative_to(root)
        while True:
            smoke.require(path.resolve() == path, "ten_service_cpu_hierarchy_unverified")
            control = path / "cpu.max"
            smoke.require(not control.is_symlink(), "ten_service_cpu_hierarchy_unverified")
            try:
                raw = control.read_text()
            except FileNotFoundError:
                smoke.require(path == base and "cpu" in (base / "cgroup.controllers").read_text().split(),
                              "ten_service_cpu_hierarchy_unverified")
            else:
                quota, period = raw.split()
                smoke.require(re.fullmatch(r"[0-9]+", period) and int(period) > 0
                              and (quota == "max" or (re.fullmatch(r"[0-9]+", quota) and int(quota) > 0)),
                              "ten_service_cpu_hierarchy_unverified")
                levels += 1
                if quota != "max":
                    limits.append(int(quota) * 1000 // int(period))
                if path == base:
                    root_has_quota = True
            if path == base:
                break
            path = path.parent
    except (OSError, ValueError, IndexError, AttributeError):
        raise smoke.SmokeFailure("ten_service_cpu_hierarchy_unverified") from None
    return {"affinity_millicores": affinity, "docker_millicores": docker_cpu_count * 1000,
            "bounded_quota_millicores": limits, "quota_levels_read": levels,
            "visible_root_has_quota": root_has_quota, "hierarchy_complete": not root_has_quota,
            "effective_millicores": min([affinity, docker_cpu_count * 1000, *limits])}


def ten_service_observation(*, expected_commit, expected_tree, runner=smoke.docker_runner, environ=None):
    """Read only the already-authorized native CI job; never pull or alter Docker."""
    env = os.environ if environ is None else environ
    smoke.require(sys.platform == "linux" and env.get("GITHUB_ACTIONS") == "true"
                  and env.get("GITHUB_REPOSITORY") == "justintanghx/CostFlow"
                  and re.fullmatch(r"[0-9]+", env.get("GITHUB_RUN_ID", ""))
                  and env.get("GITHUB_JOB") == "postgres-linux", "ten_service_existing_ci_job")
    smoke.require(all(type(v) is str and re.fullmatch(r"[0-9a-f]{40}", v)
                      for v in (expected_commit, expected_tree)), "ten_service_source_identity")
    def read(command):
        done = runner(command, capture_output=True, text=True, timeout=20,
                      env={"PATH": "/usr/local/bin" + os.pathsep + os.defpath, "LANG": "C.UTF-8"})
        smoke.require(done.returncode == 0, "ten_service_read_command_failed")
        return done.stdout
    commit, tree, dirty = (read(["git", "-C", str(ROOT), *args]).strip()
                           for args in (("rev-parse", "HEAD"), ("rev-parse", "HEAD^{tree}"),
                                        ("status", "--porcelain", "--untracked-files=all")))
    smoke.require((commit, tree, dirty) == (expected_commit, expected_tree, ""), "ten_service_source_identity")
    info = json.loads(read(["docker", "info", "--format", "{{json .}}"] ))
    image = json.loads(read(["docker", "image", "inspect", TEN_PG_REF, "--format", "{{json .}}"] ))
    docker_root, scratch = Path(info["DockerRootDir"]), Path(env["RUNNER_TEMP"])
    smoke.require(docker_root.is_absolute() and scratch.is_absolute()
                  and docker_root.resolve() == docker_root and scratch.resolve() == scratch
                  and ROOT not in scratch.parents and scratch != ROOT, "ten_service_storage_paths")
    same_filesystem = os.stat(docker_root).st_dev == os.stat(scratch).st_dev == os.stat("/").st_dev
    # Reuse the retained fresh-cluster gate; a namespace root must not hide a
    # tighter ancestor or make host MemAvailable stand in for container limits.
    from scripts import real_auth_recovery as recovery
    try:
        available = min(recovery.memory_headroom()["effective_available_bytes"], int(info["MemTotal"]))
    except recovery.runtime.contract.RehearsalBlocked:
        raise smoke.SmokeFailure("ten_service_memory_hierarchy_unverified") from None
    cpu = ten_service_cpu_headroom(docker_cpu_count=info["NCPU"])
    smoke.require(cpu["hierarchy_complete"], "ten_service_cpu_hierarchy_unverified")
    return {"schema": "costflow.ten-service.observation.v1", "observed_at": datetime.now(UTC).isoformat(),
        "repository": env["GITHUB_REPOSITORY"], "github_run_id": env["GITHUB_RUN_ID"],
        "github_job": env["GITHUB_JOB"], "source_commit": commit, "source_tree": tree,
        "source_dirty": False, "storage_driver": info["Driver"],
        "snapshotter_type": dict(info.get("DriverStatus", [])).get("driver-type"),
        "same_filesystem": same_filesystem, "root_available_bytes": shutil.disk_usage(docker_root).free,
        "available_memory_bytes": available, "cpu_millicores": cpu["effective_millicores"], "cpu_hierarchy": cpu,
        "cached_pg": {"id": image["Id"], "repo_digests": image["RepoDigests"],
            "os": image["Os"], "architecture": image["Architecture"], "size_bytes": image["Size"],
            "declared_volumes": sorted((image.get("Config", {}).get("Volumes") or {}).keys())},
        "registry_requests": 0, "docker_mutations": 0}


def ten_service_plan(request, *, expected_commit, expected_tree, now=None):
    """Admit proposed bounds only; no acquisition, Compose generation or acceptance."""
    now = now or datetime.now(UTC)
    smoke.require(request.get("schema") == "costflow.ten-service.admission.v1"
                  and request.get("phase") in {"acquisition", "runtime"}, "ten_service_admission_schema")
    obs, cost = request["observation"], request["cost"]
    _ten_age(obs["observed_at"], now=now, maximum=120)
    smoke.require(obs.get("schema") == "costflow.ten-service.observation.v1"
                  and obs.get("repository") == "justintanghx/CostFlow"
                  and obs.get("github_job") == "postgres-linux"
                  and re.fullmatch(r"[0-9]+", obs.get("github_run_id", ""))
                  and obs.get("source_dirty") is False
                  and (obs.get("source_commit"), obs.get("source_tree")) == (expected_commit, expected_tree)
                  and all(type(v) is str and re.fullmatch(r"[0-9a-f]{40}", v)
                          for v in (expected_commit, expected_tree)), "ten_service_source_identity")
    smoke.require(obs.get("storage_driver") == "overlay2" or (obs.get("storage_driver") == "overlayfs"
                  and obs.get("snapshotter_type") == "io.containerd.snapshotter.v1"), "ten_service_cow_storage_required")
    smoke.require(obs.get("same_filesystem") is True, "ten_service_filesystem_budget")
    pg = obs["cached_pg"]
    smoke.require(pg.get("id") == TEN_PG_ID and TEN_PG_REF in pg.get("repo_digests", [])
                  and (pg.get("os"), pg.get("architecture")) == ("linux", "amd64"), "ten_service_exact_cached_pg")
    _ten_age(cost["observed_at"], now=now, maximum=120)
    _ten_digest(cost["owner_evidence_sha256"])
    remaining = 900 if request["phase"] == "acquisition" else 690
    smoke.require(cost.get("repository_visibility") == "private" and cost.get("existing_authorized_job") is True
                  and cost.get("standard_runner") is True and type(cost.get("max_incremental_usd")) is int
                  and cost.get("github_run_id") == obs["github_run_id"] and cost.get("github_job") == obs["github_job"]
                  and cost["max_incremental_usd"] == 0 and type(cost.get("included_minutes_remaining")) is int
                  and cost["included_minutes_remaining"] >= math.ceil(remaining / 60)
                  and type(cost.get("job_seconds_remaining")) is int and cost["job_seconds_remaining"] >= remaining,
                  "ten_service_zero_cost_job_margin")
    memory = sum(mib for mib, _ in TEN_LIMITS.values()) * 1024**2
    disk_peak = (5 if request["phase"] == "acquisition" else 1) * TEN_GIB
    smoke.require(all(type(obs.get(k)) is int for k in
                      ("root_available_bytes", "available_memory_bytes", "cpu_millicores"))
                  and obs["root_available_bytes"] >= 8 * TEN_GIB + disk_peak
                  and obs["available_memory_bytes"] >= memory + TEN_GIB + 256 * 1024**2
                  and obs["cpu_millicores"] >= sum(cpu for _, cpu in TEN_LIMITS.values()),
                  "ten_service_capacity_insufficient")
    images = request.get("images")
    run_id = request.get("run_id", "")
    smoke.require(re.fullmatch(r"[0-9a-f]{32}", run_id) is not None, "ten_service_run_binding")
    target_root = "/srv/costflow-staging/costflow-staging-gh-" + run_id
    smoke.require(request.get("target_root") == target_root, "ten_service_owned_target_root")
    if request["phase"] == "acquisition":
        smoke.require(all(request.get(field) is None for field in
                          ("images", "shipping_argv", "lifetime_proof", "acquisition")),
                      "ten_service_acquisition_metadata_only")
    if request["phase"] == "runtime":
        acquisition = request["acquisition"]
        smoke.require(acquisition["admission"].get("phase") == "acquisition", "ten_service_acquisition_binding")
        acquisition_start = datetime.fromisoformat(acquisition["admission"]["observation"]["observed_at"])
        acquired_plan = ten_service_plan(acquisition["admission"], expected_commit=expected_commit,
                                        expected_tree=expected_tree, now=acquisition_start)
        duration = (datetime.fromisoformat(obs["observed_at"]) - acquisition_start).total_seconds()
        smoke.require(acquired_plan["run_id"] == run_id and acquired_plan["github_run_id"] == obs["github_run_id"]
                      and acquisition.get("plan_sha256") == smoke.digest(acquired_plan)
                      and 0 <= duration <= 210, "ten_service_acquisition_binding")
        _ten_digest(acquisition.get("readback_sha256"))
        _ten_resource_samples(acquisition["resource_samples"], acquisition["admission"]["observation"],
                              peak=5 * TEN_GIB, last_second=duration)
        smoke.require(type(images) is dict and set(images) == set(TEN_LIMITS), "ten_service_complete_image_set")
        for name, image in images.items():
            fields = {"id", "platform", "cache_readback", "declared_volumes", "size_bytes"}
            if name not in TEN_VENDOR_IDS:
                fields |= {"source_commit", "source_tree", "source_archive_sha256", "build_recipe_sha256",
                           "dependency_inventory_sha256"}
            smoke.require(type(image) is dict and re.fullmatch(r"sha256:[0-9a-f]{64}", image.get("id", ""))
                          and set(image) <= fields and image.get("declared_volumes") == []
                          and image.get("platform") == "linux/amd64" and image.get("cache_readback") is True,
                          "ten_service_image_cache")
            if name in TEN_VENDOR_IDS:
                smoke.require(image["id"] == TEN_VENDOR_IDS[name], "ten_service_vendor_image_identity")
            else:
                smoke.require((image.get("source_commit"), image.get("source_tree")) == (expected_commit, expected_tree)
                              and type(image.get("size_bytes")) is int and 0 < image["size_bytes"] <= 512 * 1024**2,
                              "ten_service_local_build_identity")
                for field in ("source_archive_sha256", "build_recipe_sha256", "dependency_inventory_sha256"):
                    _ten_digest(image.get(field))
        smoke.require(images["business_api"] == images["projection_job_executor"] == images["diagnostics_retention"],
                      "ten_service_shared_business_image")
        argv = request["shipping_argv"]
        smoke.require(type(argv) is dict and set(argv) == set(TEN_LIMITS)
                      and all(type(v) is list and v and all(type(a) is str and a and "\x00" not in a for a in v)
                              for v in argv.values()), "ten_service_shipping_argv")
        smoke.require(all(argv[name] == command for name, command in TEN_COMMANDS.items()),
                      "ten_service_shipping_argv")
        retention = argv["diagnostics_retention"]
        smoke.require(retention[:3] == ["python", "-m", "business_api.diagnostics_retention_scheduler"]
                      and all(retention.count(flag) == 1 for flag in ("--apply", "--loop", "--target"))
                      and retention[retention.index("--target") + 1:retention.index("--target") + 2] == ["staging"]
                      and "--i-understand-production" not in retention
                      and not any(arg.startswith("--target=") for arg in retention), "ten_service_retention_scope")
        smoke.require(retention[:7] == ["python", "-m", "business_api.diagnostics_retention_scheduler",
                                      "--apply", "--loop", "--target", "staging"], "ten_service_retention_scope")
        extra = retention[7:]
        flags = {"--interval-seconds", "--retry-seconds", "--max-run-seconds", "--statement-timeout-ms"}
        smoke.require(len(extra) % 2 == 0 and len(set(extra[::2])) == len(extra[::2])
                      and all(flag in flags and value.isascii() and value.isdigit() and 0 < int(value) <= 55_000
                              for flag, value in zip(extra[::2], extra[1::2], strict=True)),
                      "ten_service_retention_scope")
        lifetime = request["lifetime_proof"]
        _ten_digest(lifetime.get("wrapper_sha256"))
        smoke.require(set(lifetime) == {"wrapper_sha256", "pid1_is_supervising_parent", "ordinary_child_term_exit",
                                       "ignoring_child_kill_exit", "detached_probe_absence_verified"}
                      and lifetime.get("pid1_is_supervising_parent") is True
                      and lifetime.get("ordinary_child_term_exit") == 143
                      and lifetime.get("ignoring_child_kill_exit") == 137
                      and lifetime.get("detached_probe_absence_verified") is True,
                      "ten_service_intrinsic_deadline_proof")
    return {"schema": "costflow.ten-service.plan.v1", "phase": request["phase"],
        "source_commit": expected_commit, "source_tree": expected_tree,
        "github_run_id": obs["github_run_id"], "github_job": obs["github_job"],
        "admission_observed_at": obs["observed_at"],
        "run_id": run_id, "target_root": target_root, "shipping_argv": request.get("shipping_argv"),
        "lifetime_proof": request.get("lifetime_proof"),
        "admission_sha256": smoke.digest(request), "observation_sha256": smoke.digest(obs),
        "services": {name: {"memory_mib": mib, "cpu_millicores": cpu, "pids": 128}
                     for name, (mib, cpu) in TEN_LIMITS.items()}, "images": images,
        "root_reserve_bytes": 8 * TEN_GIB, "added_disk_peak_bytes": disk_peak,
        "memory_reserve_bytes": TEN_GIB, "helper_reserve_bytes": 256 * 1024**2,
        "preparation_seconds": 210, "whole_stage_seconds": 600, "cleanup_reserve_seconds": 90,
        "builds_serial": True, "build_memory_mib": 1024, "build_cpu_millicores": 1000,
        "container_deadline_seconds": 600, "kill_grace_seconds": 5,
        "expected_canonical_service_count": 10, "new_spending": 0,
        "execution_performed": False, "ten_service_qualified": False, "production_parity": "unverified"}


def _ten_resource_samples(samples, observation, *, peak, last_second):
    """Require bounded sampling across the entire phase, including cleanup."""
    smoke.require(type(samples) is list and len(samples) >= 2, "ten_service_resource_reserve")
    previous = -1
    for sample in samples:
        second = sample.get("elapsed_seconds")
        smoke.require(type(second) in (int, float) and math.isfinite(second) and 0 <= second and previous < second
                      and second <= last_second + 2 and second - previous <= 2.1
                      and type(sample.get("root_available_bytes")) is int
                      and sample["root_available_bytes"] >= 8 * TEN_GIB
                      and type(sample.get("available_memory_bytes")) is int
                      and sample["available_memory_bytes"] >= TEN_GIB, "ten_service_resource_reserve")
        previous = second
    smoke.require(samples[0]["elapsed_seconds"] <= 1 and last_second - previous <= 2,
                  "ten_service_resource_sampling_gap")
    smoke.require(observation["root_available_bytes"] - min(s["root_available_bytes"] for s in samples) <= peak,
                  "ten_service_disk_growth_budget")


def _ten_container_constraints(containers, plan, network_id, *, complete=True):
    """Validate before serializing metadata; do not echo arbitrary command/error fields."""
    smoke.require(type(containers) is dict and (set(containers) == set(TEN_LIMITS) if complete else
                  bool(containers) and set(containers) <= set(TEN_LIMITS)), "ten_service_common_running_window")
    ids, starts = {}, {}
    for name, info in containers.items():
        config, host = info["Config"], info["HostConfig"]
        limits = plan["services"][name]
        identity = info.get("Id", "")
        smoke.require(re.fullmatch(r"[0-9a-f]{64}", identity) and identity not in ids.values()
                      and info.get("Image") == plan["images"][name]["id"]
                      and info.get("State", {}).get("Running") is True
                      and info["State"].get("Status") == "running" and info["State"].get("OOMKilled") is False
                      and info["State"].get("Error") == "" and info.get("RestartCount") == 0
                      and type(info["State"].get("StartedAt")) is str and bool(info["State"]["StartedAt"])
                      and config.get("Labels", {}).get(TEN_LABEL) == plan["run_id"],
                      "ten_service_container_identity")
        ids[name] = identity
        starts[name] = info["State"]["StartedAt"]
        started = datetime.fromisoformat(starts[name].replace("Z", "+00:00"))
        admitted = datetime.fromisoformat(plan["admission_observed_at"])
        smoke.require(started.tzinfo is not None and 0 <= (started - admitted).total_seconds() <= 600,
                      "ten_service_container_start_time")
        smoke.require(host.get("Memory") == host.get("MemorySwap") == limits["memory_mib"] * 1024**2
                      and host.get("NanoCpus") == limits["cpu_millicores"] * 1_000_000
                      and host.get("PidsLimit") == limits["pids"] and host.get("Privileged") is False
                      and host.get("ReadonlyRootfs") is True and "ALL" in host.get("CapDrop", [])
                      and not host.get("CapAdd") and "no-new-privileges:true" in host.get("SecurityOpt", [])
                      and host.get("RestartPolicy", {}).get("Name") == "no"
                      and host.get("NetworkMode") == "cf-ten-" + plan["run_id"]
                      and set(info.get("NetworkSettings", {}).get("Networks", {})) == {"cf-ten-" + plan["run_id"]}
                      and info["NetworkSettings"]["Networks"]["cf-ten-" + plan["run_id"]].get("NetworkID") == network_id
                      and not any(rows for rows in (info.get("NetworkSettings", {}).get("Ports") or {}).values()),
                      "ten_service_runtime_constraints")
        logs = host.get("LogConfig", {})
        smoke.require(logs.get("Type") == "local" and logs.get("Config", {}).get("max-size") == "16k"
                      and logs.get("Config", {}).get("max-file") == "1"
                      and logs.get("Config", {}).get("compress") == "false", "ten_service_diagnostic_log_bound")
        smoke.require(re.fullmatch(r"[0-9]+:[0-9]+", config.get("User", "")) is not None
                      and all(0 < int(part) < 2**31 for part in config["User"].split(":")),
                      "ten_service_numeric_user")
        smoke.require(type(config.get("Cmd")) is list and type(config.get("Entrypoint")) is list
                      and config["Entrypoint"] + config["Cmd"] == TEN_ENTRYPOINT + plan["shipping_argv"][name],
                      "ten_service_intrinsic_deadline_argv")
        mounts = info.get("Mounts", [])
        smoke.require(all(m.get("Type") in {"bind", "tmpfs"}
                          and Path(m.get("Destination", "")).is_absolute()
                          and ".." not in Path(m["Destination"]).parts
                          and (not any(m.get("Destination", "").startswith(prefix)
                                       for prefix in ("/proc", "/sys", "/dev", "/run", "/var/run"))
                               or (name == "db" and m["Type"] == "tmpfs"
                                   and m.get("Destination") == "/var/run/postgresql")
                               or (name == "kong" and m["Type"] == "tmpfs"
                                   and m.get("Destination") == auth_stack.KONG_RUNTIME_PREFIX))
                          and (m["Type"] != "bind" or (m.get("Source", "").startswith(plan["target_root"] + "/")
                               and ".." not in Path(m["Source"]).parts)) for m in mounts), "ten_service_unowned_mount")
        smoke.require(set(plan["images"][name].get("declared_volumes", [])) <= {m["Destination"] for m in mounts},
                      "ten_service_implicit_volume")
    return ids, starts


def ten_service_snapshot(request, container_ids, *, expected_commit, expected_tree, runner=smoke.docker_runner,
                         environ=None, runtime_started_at=None):
    """Collect owned Docker metadata and capacities only; no exec, data or secrets."""
    admitted = datetime.fromisoformat(request["observation"]["observed_at"].replace("Z", "+00:00"))
    start = admitted if runtime_started_at is None else datetime.fromisoformat(runtime_started_at)
    smoke.require(start.tzinfo is not None and 0 <= (start - admitted).total_seconds() <= 120,
                  "ten_service_runtime_start_binding")
    plan = ten_service_plan(request, expected_commit=expected_commit, expected_tree=expected_tree, now=admitted)
    smoke.require(plan["phase"] == "runtime" and type(container_ids) is dict
                  and set(container_ids) == set(TEN_LIMITS)
                  and len(set(container_ids.values())) == 10
                  and all(type(v) is str and re.fullmatch(r"[0-9a-f]{64}", v) for v in container_ids.values()),
                  "ten_service_complete_container_ids")
    observed = ten_service_observation(expected_commit=expected_commit, expected_tree=expected_tree,
                                       runner=runner, environ=environ)
    smoke.require(observed["github_run_id"] == plan["github_run_id"] and observed["same_filesystem"] is True
                  and (observed["storage_driver"], observed["snapshotter_type"]) ==
                      (request["observation"]["storage_driver"], request["observation"]["snapshotter_type"])
                  and observed["cached_pg"]["id"] == TEN_PG_ID and TEN_PG_REF in observed["cached_pg"]["repo_digests"],
                  "ten_service_snapshot_job_binding")
    def read(args):
        done = runner(["docker", *args], capture_output=True, text=True, timeout=20,
                      env={"PATH": "/usr/local/bin" + os.pathsep + os.defpath, "LANG": "C.UTF-8"})
        smoke.require(done.returncode == 0, "ten_service_snapshot_read_failed")
        return json.loads(done.stdout)
    network_name = "cf-ten-" + plan["run_id"]
    networks = read(["network", "inspect", network_name])
    smoke.require(type(networks) is list and len(networks) == 1, "ten_service_private_network")
    net = networks[0]
    smoke.require(net.get("Internal") is True and net.get("Labels", {}).get(TEN_LABEL) == plan["run_id"]
                  and set(net.get("Containers", {})) == set(container_ids.values()), "ten_service_private_network")
    infos = read(["container", "inspect", *container_ids.values()])
    smoke.require(type(infos) is list and len(infos) == 10, "ten_service_complete_container_ids")
    reverse = {value: name for name, value in container_ids.items()}
    containers = {}
    for info in infos:
        identity = info.get("Id")
        smoke.require(identity in reverse and reverse[identity] not in containers
                      and info.get("Config", {}).get("Labels", {}).get(TEN_LABEL) == plan["run_id"],
                      "ten_service_container_identity")
        # Do not retain Config.Env, proxy strings, log output or arbitrary labels.
        config = info["Config"]
        containers[reverse[identity]] = {key: info[key] for key in
                                       ("Id", "Image", "State", "HostConfig", "Mounts", "NetworkSettings", "RestartCount")}
        containers[reverse[identity]]["Config"] = {key: config[key] for key in ("User", "Entrypoint", "Cmd")}
        containers[reverse[identity]]["Config"]["Labels"] = {TEN_LABEL: plan["run_id"]}
        host = containers[reverse[identity]]["HostConfig"]
        containers[reverse[identity]]["HostConfig"] = {key: host.get(key) for key in
            ("Memory", "MemorySwap", "NanoCpus", "PidsLimit", "Privileged", "ReadonlyRootfs", "CapDrop", "CapAdd",
             "SecurityOpt", "RestartPolicy", "NetworkMode", "Tmpfs")}
        logging = host.get("LogConfig", {})
        containers[reverse[identity]]["HostConfig"]["LogConfig"] = {"Type": logging.get("Type"),
            "Config": {key: logging.get("Config", {}).get(key) for key in ("max-size", "max-file", "compress")}}
        containers[reverse[identity]]["State"] = {key: info["State"].get(key) for key in
                                                 ("Running", "Status", "StartedAt", "OOMKilled", "Error")}
        containers[reverse[identity]]["NetworkSettings"] = {
            "Ports": info["NetworkSettings"].get("Ports"),
            "Networks": {key: {"NetworkID": value.get("NetworkID")} for key, value in
                         info["NetworkSettings"].get("Networks", {}).items()}}
    _ten_container_constraints(containers, plan, net["Id"])
    elapsed = (datetime.now(UTC) - start).total_seconds()
    smoke.require(0 <= elapsed <= 600 and observed["root_available_bytes"] >= 8 * TEN_GIB
                  and observed["available_memory_bytes"] >= TEN_GIB, "ten_service_resource_reserve")
    return {"schema": "costflow.ten-service.snapshot.v1", "run_id": plan["run_id"],
        "github_run_id": plan["github_run_id"], "plan_sha256": smoke.digest(plan),
        "network": {"name": network_name, "id": net["Id"], "internal": True, "label": plan["run_id"]},
        "snapshot": {"elapsed_seconds": elapsed, "containers": containers},
        "resource_sample": {"elapsed_seconds": elapsed,
                            **{key: observed[key] for key in ("root_available_bytes", "available_memory_bytes")}},
        "docker_mutations": 0, "registry_requests": 0}


def ten_service_acceptance(record, *, expected_commit, expected_tree):
    """Check one run's private native evidence, not accumulated historical success."""
    smoke.require(record.get("schema") == "costflow.ten-service.acceptance.v1", "ten_service_acceptance_schema")
    request = record["admission"]
    # Admission is evaluated at its recorded start; actual lifetime is checked below.
    start = datetime.fromisoformat(request["observation"]["observed_at"].replace("Z", "+00:00"))
    plan = ten_service_plan(request, expected_commit=expected_commit, expected_tree=expected_tree, now=start)
    if "runtime_started_at" in record:
        actual_start = datetime.fromisoformat(record["runtime_started_at"])
        smoke.require(actual_start.tzinfo is not None and 0 <= (actual_start - start).total_seconds() <= 120,
                      "ten_service_runtime_start_binding")
        start = actual_start
    smoke.require(plan["phase"] == "runtime" and record.get("plan_sha256") == smoke.digest(plan)
                  and record.get("run_id") == plan["run_id"], "ten_service_run_binding")
    run_id, network = record["run_id"], record["network"]
    smoke.require(network.get("internal") is True and network.get("label") == run_id
                  and network.get("name") == "cf-ten-" + run_id
                  and re.fullmatch(r"[0-9a-f]{64}", network.get("id", "")), "ten_service_private_network")
    snapshots = record["snapshots"]
    smoke.require(type(snapshots) is list and len(snapshots) >= 2, "ten_service_common_running_window")
    expected_ids, first_start = None, None
    previous = -1
    for snapshot in snapshots:
        second = snapshot.get("elapsed_seconds")
        smoke.require(type(second) in (int, float) and math.isfinite(second) and 0 <= second <= 600
                      and previous < second, "ten_service_snapshot_time")
        previous = second
        containers = snapshot["containers"]
        smoke.require(type(containers) is dict and set(containers) == set(TEN_LIMITS), "ten_service_common_running_window")
        ids, starts = _ten_container_constraints(containers, plan, network["id"])
        smoke.require(all((datetime.fromisoformat(value.replace("Z", "+00:00")) - start).total_seconds() <= second
                          for value in starts.values()), "ten_service_container_start_time")
        smoke.require(expected_ids is None or ids == expected_ids, "ten_service_container_replaced")
        smoke.require(first_start is None or starts == first_start, "ten_service_container_restarted")
        expected_ids = ids
        first_start = starts
    smoke.require(snapshots[-1]["elapsed_seconds"] - snapshots[0]["elapsed_seconds"] >= 5,
                  "ten_service_common_running_window")
    proofs = record["proofs"]
    for field in ("image_inventory", "shipping_argv", "intrinsic_deadlines", "schema_oracle", "sql_readback",
                  "auth_tls_protocol", "http_readback", "job_readback", "retention_readback", "cleanup_readback"):
        proof = proofs[field]
        _ten_digest(proof.get("record_sha256"))
        smoke.require(proof.get("run_id") == run_id and proof.get("github_run_id") == plan["github_run_id"]
                      and (proof.get("source_commit"), proof.get("source_tree")) == (expected_commit, expected_tree)
                      and proof.get("plan_sha256") == smoke.digest(plan), "ten_service_proof_run_binding")
    probe = record["readback"]
    smoke.require(probe.get("postgres_version_num") == 150008 and probe.get("auth_migrations") == 69
                  and probe.get("pooler_tenants") == 1 and probe.get("pooler_metadata_tables") == 5
                  and probe.get("migration_ledger_rows") == 74 and probe.get("session_column_type") == "uuid"
                  and probe.get("ai_table_count") == 5 and probe.get("ai_provider_secret_rows") == 0,
                  "ten_service_schema_readback")
    smoke.require(probe.get("health_statuses") == {name: profile[3] for name, profile in TEN_HTTP_HEALTH.items()}
                  and probe.get("native_health_exit_codes") == {"db": 0, "kong": 0, "rest": 0}
                  and probe.get("admin_boundary") == {"unauthorized": 401, "docs": 404, "openapi": 404}
                  and probe.get("admin_workflow") == {"create": True, "reset": True, "disable": True, "role_denied": True}
                  and probe.get("ai_workers") == 2 and probe.get("auth_session_cases") == 15
                  and type(probe.get("session_sql_readbacks")) is int and probe["session_sql_readbacks"] >= 5
                  and probe.get("session_rows") == 1 and probe.get("session_revoked") is True
                  and probe.get("session_scope") == "current_protocol" and probe.get("seed_session_rows") == 2
                  and probe.get("total_session_rows") == probe["seed_session_rows"] + probe["session_rows"]
                  and probe.get("seed_sessions_unchanged") is True and probe.get("session_acl_verified") is True
                  and probe.get("operator_users", 0) >= 2 and probe.get("verified_totp_factors") == 1
                  and probe.get("tls_versions") == ["TLSv1.2", "TLSv1.3"],
                  "ten_service_protocol_readback")
    verify_cold_start_jobs(probe["bootstrap_jobs"])
    verify_import_jobs(probe["import_jobs"], probe["expected_import_job_ids"])
    smoke.require(probe.get("project_sql_total") == probe.get("project_provider_total") == "50.00"
                  and probe.get("protected_before_sha256") == probe.get("protected_after_sha256")
                  and probe.get("retention") == {"old_remaining": 0, "current_remaining": 1, "deleted_audit": 1,
                                                   "target": "staging"}, "ten_service_durable_readback")
    _ten_digest(probe.get("protected_before_sha256"))
    smoke.require(type(record.get("elapsed_seconds")) in (int, float) and math.isfinite(record["elapsed_seconds"]),
                  "ten_service_cleanup_or_scope")
    _ten_resource_samples(record["resource_samples"], request["observation"],
                          peak=plan["added_disk_peak_bytes"], last_second=record["elapsed_seconds"])
    cleanup = record["cleanup"]
    smoke.require(cleanup.get("complete") is True and cleanup.get("errors") == []
                  and set(cleanup.get("absent_container_ids", [])) == set(expected_ids.values())
                  and cleanup.get("network_absent") is True and cleanup.get("helper_processes_reaped") is True
                  and cleanup.get("private_files_absent") is True and cleanup.get("owned_new_images_absent") is True
                  and cleanup.get("baseline_inventory_restored") is True
                  and type(record.get("elapsed_seconds")) in (int, float)
                  and snapshots[-1]["elapsed_seconds"] <= record["elapsed_seconds"] <= 690
                  and type(record.get("production_calls")) is int and type(record.get("provider_calls")) is int
                  and record["production_calls"] == record["provider_calls"] == 0,
                  "ten_service_cleanup_or_scope")
    return {"schema": "costflow.ten-service.evidence-check.v1", "evidence_consistency_valid": True,
        "canonical_service_count": 10, "run_id": run_id, "source_commit": expected_commit,
        "source_tree": expected_tree, "plan_sha256": smoke.digest(plan),
        "native_evidence_sha256": smoke.digest(record), "production_parity": "unverified",
        "ten_service_qualified": False, "protocol_evidence_independently_verified": False,
        "production_recovery_qualified": False, "execution_performed_by_checker": False}


class TenServiceStack(auth_stack.OwnedStack):
    """Ten-service adapter on the retained owner, relay and cleanup lifecycle."""

    relay_endpoints = {("db", 5432), ("kong", 8000), ("business_api", 8080), ("admin_service", 8080)}
    users = {"db": "105:106", "kong": "1000:1000"}

    def __init__(self, plan, *, runner=subprocess.run, check=lambda: None):
        self.last_command_failure = None
        self.http_probe = None
        self.error_redactions = set()
        def observed(command, **kwargs):
            operation = command[3] if len(command) > 3 else "operation_unavailable"
            try:
                result = runner(command, **kwargs)
            except (OSError, subprocess.SubprocessError) as error:
                self.last_command_failure = {"operation": operation, "errno": getattr(error, "errno", None),
                    "exit_code": getattr(error, "returncode", None)}
                raise
            if result.returncode:
                stdout, stderr = result.stdout, result.stderr
                if getattr(result, "costflow_combined_output", False):
                    stderr, stdout = stdout, None
                redactions = (*self.error_redactions, self.run_id, str(self.private))
                self.last_command_failure = {"operation": operation, "exit_code": result.returncode,
                    "captured_bytes": sum(len(v.encode() if isinstance(v, str) else v or b"")
                        for v in (stdout, stderr)),
                    **auth_stack.docker_error_diagnostic(stdout, stderr, redactions=redactions, operation=operation)}
            return result
        super().__init__({name: image["id"] for name, image in plan["images"].items()}, runner=observed)
        self.plan, self.check = plan, check
        self.run_id, self.network = plan["run_id"], "cf-ten-" + plan["run_id"]
        self.container_ids = {}
        self.deadline_files = {}
        self.on_cleanup_failure = lambda error: _ten_failure(error, "runtime_cleanup", self)

    def docker(self, *args, **kwargs):
        if not self.cleanup_mode:
            self.check()
        return super().docker(*args, **kwargs)

    def create_network(self):
        smoke.require(self.inspect("network", self.network, absent_ok=True) is None, "ten_service_network_collision")
        self.network_pending = True
        self.on_change()
        self.docker("network", "create", "--internal", "--label", auth_stack.LABEL + "=" + self.run_id,
                    "--label", TEN_LABEL + "=" + self.run_id, self.network)
        net = self.inspect("network", self.network)
        smoke.require(net["Internal"] is True and net["Labels"].get(TEN_LABEL) == self.run_id,
                      "ten_service_private_network")

    def require_container(self, info, service):
        net = self.inspect("network", self.network)
        _ten_container_constraints({service: info}, self.plan, net["Id"], complete=False)
        smoke.require(info["Config"]["Labels"].get(auth_stack.LABEL) == self.run_id,
                      "ten_service_owner_label")
        for mount in info.get("Mounts", []):
            if mount["Type"] == "bind":
                smoke.require(Path(mount["Source"]) in self.files and mount.get("RW") is False,
                              "ten_service_private_bind_identity")

    def create_service(self, service, env, *, mounts=(), tmpfs=(), command=None):
        smoke.require(service in TEN_LIMITS and service not in self.container_ids, "ten_service_duplicate_service")
        _ten_stage(self, service + "_create")
        image, name = self.image_ids[service], self.network + "-" + service
        smoke.require(self.inspect("container", name, absent_ok=True) is None, "ten_service_container_collision")
        self.containers.append((name, image))  # Before create can partially succeed.
        self.on_change()
        smoke.require(all(type(key) is str and re.fullmatch(r"[A-Z][A-Z0-9_]*", key)
                          and type(value) is str and not any(c in value for c in "\x00\r\n")
                          for key, value in env.items()), "ten_service_environment_shape")
        self.error_redactions.update(value for key, value in env.items() if value and re.search(
            r"PASSWORD|PASSWD|SECRET|TOKEN|KEY|JWT|DSN|DATABASE_URL", key))
        private_env = self.private_file(service + ".env", "".join(key + "=" + value + "\n" for key, value in env.items()))
        uid = self.users.get(service, "1000:1000")
        limits = self.plan["services"][service]
        args = ["create", "--pull=never", "--platform", "linux/amd64", "--name", name,
                "--label", auth_stack.LABEL + "=" + self.run_id, "--label", TEN_LABEL + "=" + self.run_id,
                "--network", self.network, "--network-alias", service, "--user", uid, "--read-only",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--restart", "no",
                "--memory", str(limits["memory_mib"]) + "m", "--memory-swap", str(limits["memory_mib"]) + "m",
                "--cpus", str(limits["cpu_millicores"] / 1000), "--pids-limit", "128", "--ulimit", "nofile=1024:1024",
                "--log-driver", "local", "--log-opt", "max-size=16k", "--log-opt", "max-file=1",
                "--log-opt", "compress=false",
                "--health-cmd", "none", "--env-file", str(private_env),
                "--tmpfs", "/tmp:rw,nosuid,nodev,size=32m,mode=1777"]
        for alias in {"db": ("postgres",), "auth": ("gotrue",), "rest": ("postgrest",),
                      "business_api": ("business-api",)}.get(service, ()):
            args += ["--network-alias", alias]
        for destination, options in tmpfs:
            args += ["--tmpfs", destination + ":" + options]
        for path, destination in (*mounts, *((p, "/deadline/" + key) for key, p in self.deadline_files.items())):
            smoke.require(path in self.files and path.parent == self.private, "ten_service_unowned_bind")
            args += ["--mount", f"type=bind,src={path},dst={destination},readonly"]
        payload = self.plan["shipping_argv"][service] if command is None else command
        smoke.require(command is None, "ten_service_shipping_payload_override")
        args += ["--entrypoint", TEN_ENTRYPOINT[0], image, *TEN_ENTRYPOINT[1:], *payload]
        created = self.docker(*args).strip()
        smoke.require(re.fullmatch(r"[0-9a-f]{64}", created), "ten_service_created_id")
        self.container_ids[service] = created
        self.on_change()
        before = self.inspect("container", created)
        smoke.require(before["Image"] == image and before["Config"]["Labels"].get(TEN_LABEL) == self.run_id,
                      "ten_service_created_identity")
        _ten_stage(self, service + "_start")
        self.docker("start", created)
        self.require_container(self.inspect("container", created), service)
        return created

    def failure_containers(self):
        """Read owned synthetic state and fixed log codes; retain bounded redacted State.Error."""
        records = []
        finish = min(self.deadline, time.monotonic() + 10)
        for name, image in self.containers[:10]:
            service = name.removeprefix(self.network + "-")
            if service not in TEN_LIMITS or time.monotonic() >= finish:
                continue
            record = {"service": service, "scope": "owned_synthetic_only"}
            try:
                info = self.inspect("container", name, absent_ok=True)
                if info is None:
                    record["absent"] = True
                    records.append(record)
                    continue
                smoke.require(info["Image"] == image and info["Config"]["Labels"].get(TEN_LABEL) == self.run_id
                    and info["Config"]["Labels"].get(auth_stack.LABEL) == self.run_id,
                    "ten_service_diagnostic_owner")
                state = info["State"]
                record.update(running=state["Running"] is True, oom_killed=state.get("OOMKilled") is True,
                    exit_code=state.get("ExitCode") if type(state.get("ExitCode")) is int else None)
                record["state_error"] = auth_stack.docker_error_diagnostic(None, state.get("Error", ""),
                    redactions=(*self.error_redactions, self.run_id, str(self.private)))["error_structure"]
                record.update(state_status=state.get("Status"), state_pid=state.get("Pid"))
                logging = info["HostConfig"].get("LogConfig", {})
                smoke.require(logging.get("Type") == "local" and logging.get("Config", {}).get("max-size") == "16k"
                    and logging.get("Config", {}).get("max-file") == "1"
                    and logging.get("Config", {}).get("compress") == "false", "ten_service_diagnostic_log_bound")
                seconds = min(2, finish - time.monotonic())
                smoke.require(seconds > 0, "ten_service_diagnostic_deadline")
                with auth_stack.deferred_signals():
                    process = subprocess.Popen(["docker", "--host", "unix:///var/run/docker.sock", "logs", "--tail", "40", info["Id"]],
                        env=auth_stack.clean_env() | {"COSTFLOW_AUTH_RUN_ID": self.run_id}, stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                        preexec_fn=auth_stack.clear_child_signals)
                    self.startup_observers.append((process, None))
                    try:
                        created = psutil.Process(process.pid).create_time()
                    except psutil.NoSuchProcess:
                        created = None
                    self.startup_observers[-1] = (process, created)
                logs = auth_stack.collect_startup(process, stop=lambda proc=process, stamp=created: self.stop_startup_observer(proc, stamp),
                    maximum_seconds=seconds, maximum_bytes=16384)
                record["log_summary"] = {key: logs[key] for key in
                    ("codes", "captured_bytes", "capture_limit", "observer_returncode")}
            except BaseException as error:
                partial = getattr(error, "costflow_startup_summary", None)
                if type(partial) is dict:
                    record["log_summary"] = partial
                record["diagnostic_failure"] = _ten_failure(error, self.stage)
            records.append(record)
        return records

    def exec_owned(self, service, *argv):
        identity = self.container_ids[service]
        self.require_container(self.inspect("container", identity), service)
        return self.docker("exec", identity, *argv)

    def wait_exec(self, service, argv, *, seconds=60):
        finish = min(self.deadline, time.monotonic() + seconds)
        while time.monotonic() < finish:
            self.check()
            try:
                self.exec_owned(service, *argv)
                return 0
            except auth_stack.contract.RehearsalBlocked:
                self.require_container(self.inspect("container", self.container_ids[service]), service)
                time.sleep(0.2)
        raise smoke.SmokeFailure("ten_service_health_timeout_" + service)


def _ten_inventory(owner):
    return {"containers": sorted(owner.docker("container", "ls", "-aq", "--no-trunc").splitlines()),
            "volumes": sorted(owner.docker("volume", "ls", "-q").splitlines()),
            "images": sorted(set(owner.docker("image", "ls", "-q", "--no-trunc").splitlines())),
            "networks": sorted(owner.docker("network", "ls", "--format", "{{.ID}} {{.Name}}").splitlines())}


def _ten_copy_helpers(owner, descriptors):
    from scripts import phase9_local_dump_restore as restore
    smoke.require(type(descriptors) is dict and set(descriptors) == set(TEN_HELPERS), "ten_service_helper_set")
    for name, expected in TEN_HELPERS.items():
        smoke.require(descriptors[name].get("sha256") == expected, "ten_service_helper_identity")
        _, raw = restore._component_read(descriptors[name], maximum=2 * 1024**2, collect=True, check=owner.check)
        path = owner.private_file("deadline-" + name, "", 0o700)
        path.write_bytes(raw)
        path.chmod(0o555)
        owner.deadline_files[name] = path
    smoke.require(owner.plan["lifetime_proof"]["wrapper_sha256"] == smoke.digest(TEN_HELPERS),
                  "ten_service_wrapper_binding")


def _ten_deadline_probes(owner):
    """Test supervising-parent expiry before the canonical common window."""
    results = {}
    for name, ignore, expected in (("term", False, 143), ("kill", True, 137)):
        container_name = owner.network + "-deadline-" + name
        image = owner.image_ids["auth"]
        smoke.require(owner.inspect("container", container_name, absent_ok=True) is None, "ten_service_probe_collision")
        owner.containers.append((container_name, image))
        owner.on_change()
        script = TEN_ENTRYPOINT[4].replace(" 600 ", " 1 ").replace("-k 5", "-k 1")
        sleep = TEN_ENTRYPOINT[0] + " /deadline/busybox sleep "
        payload = 'trap "" TERM; while :; do ' + sleep + '1; done' if ignore else sleep + '30'
        args = ["create", "--pull=never", "--name", container_name, "--label", auth_stack.LABEL + "=" + owner.run_id,
                "--network", "none", "--user", "1000:1000", "--read-only", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges:true", "--memory", "32m", "--memory-swap", "32m",
                "--cpus", "0.1", "--pids-limit", "16", "--restart", "no", "--log-driver", "none"]
        for key, path in owner.deadline_files.items():
            args += ["--mount", f"type=bind,src={path},dst=/deadline/{key},readonly"]
        args += ["--entrypoint", TEN_ENTRYPOINT[0], image, *TEN_ENTRYPOINT[1:4], script, "--",
                 TEN_ENTRYPOINT[0], "/deadline/busybox", "sh", "-c", payload]
        cid = owner.docker(*args).strip()
        smoke.require(re.fullmatch(r"[0-9a-f]{64}", cid), "ten_service_probe_id")
        owner.docker("start", cid)
        code = int(owner.docker("wait", cid).strip())
        before = owner.inspect("container", cid)
        smoke.require(code == expected and before["Image"] == image and before["State"]["OOMKilled"] is False
                      and before["Config"]["Labels"].get(auth_stack.LABEL) == owner.run_id, "ten_service_deadline_probe")
        owner.docker("rm", cid)
        smoke.require(owner.inspect("container", cid, absent_ok=True) is None, "ten_service_deadline_probe_remains")
        owner.containers.remove((container_name, image))
        results[name] = {"exit_code": code, "id": cid, "absence_verified": True}
    return {"wrapper_sha256": smoke.digest(TEN_HELPERS), "pid1_is_supervising_parent": True,
            "ordinary_child_term_exit": results["term"]["exit_code"], "ignoring_child_kill_exit": results["kill"]["exit_code"],
            "detached_probe_absence_verified": True, "probes": results}


def _ten_database_files(owner):
    from scripts import phase9_local_dump_restore as restore
    vendor = ROOT / "deployment/server-reference/vendor/supabase/pg15-image-defaults"
    mounts = []
    for index, (relative, expected) in enumerate(restore.SUPABASE_IMAGE_DEFAULTS.items()):
        raw = (vendor / relative).read_bytes()
        smoke.require(hashlib.sha256(raw).hexdigest() == expected, "ten_service_public_default_identity")
        path = owner.private_file("pg-default-" + str(index), raw.decode(), 0o444)
        mounts.append((path, "/etc/postgresql-custom/" + relative))
    raw = (vendor / "postgresql.conf").read_text()
    # Keep the exact image's extension/bootstrap settings, bound in the proof;
    # append explicit synthetic resource limits rather than changing the image.
    config = raw + "\nshared_buffers=32MB\nmax_connections=60\nwork_mem=1MB\nmaintenance_work_mem=32MB\nmax_wal_size=128MB\nmin_wal_size=32MB\ntemp_file_limit=16384\nlogging_collector=off\n"
    # The exact image executes postgres -D /etc/postgresql. Its primary file
    # refers to HBA, ident and logging here; custom extension defaults stay above.
    mounts += [(owner.private_file("postgresql.conf", config, 0o444), "/etc/postgresql/postgresql.conf"),
               (owner.private_file("pg_hba.conf", "local all all trust\nhost all all 0.0.0.0/0 scram-sha-256\n", 0o444),
                "/etc/postgresql/pg_hba.conf"),
               (owner.private_file("pg_ident.conf", "", 0o444), "/etc/postgresql/pg_ident.conf"),
               (owner.private_file("logging.conf", "logging_collector=off\n", 0o444), "/etc/postgresql/logging.conf")]
    return mounts


def _ten_seed(owner, port, passwords):
    from scripts import phase9_local_dump_restore as restore
    _ten_stage(owner, "db_ready")
    owner.wait_exec("db", ["pg_isready", "-U", "supabase_admin", "-h", "127.0.0.1", "-t", "1"])
    owner.verify_relays()
    admin = f"postgresql://supabase_admin:{quote(passwords['supabase_admin'], safe='')}@127.0.0.1:{port}/postgres?connect_timeout=3"
    _ten_stage(owner, "db_bootstrap_identity")
    with psycopg.connect(admin, autocommit=True) as connection:
        smoke.require(connection.execute("select current_database(),current_user,current_setting('server_version_num')").fetchone()
                      == ("postgres", "supabase_admin", "150008"), "ten_service_bootstrap_identity")
        smoke.require(connection.execute("select count(*) from pg_database where datname='costflow_shadow'").fetchone()[0] == 0,
                      "ten_service_existing_database")
    def owned_runner(command, **kwargs):
        smoke.require(command[:3] == ["docker", "exec", owner.container_ids["db"]], "ten_service_role_helper_scope")
        text = owner.exec_owned("db", *command[3:])
        return subprocess.CompletedProcess(command, 0, text, "")
    roles = ("costflow_business", "supabase_auth_admin", "authenticator", "ai_gw", "pgbouncer")
    _ten_stage(owner, "db_login_roles")
    restore._ensure_login_least_privilege_roles(runner=owned_runner, container_id=owner.container_ids["db"], roles=roles, timeout=20)
    _ten_stage(owner, "db_owner_roles")
    restore._ensure_nologin_owner_roles(runner=owned_runner, container_id=owner.container_ids["db"],
                                       roles=("anon", "authenticated", "service_role"), timeout=20)
    _ten_stage(owner, "db_role_passwords")
    with psycopg.connect(admin, autocommit=True) as connection:
        for role in roles:
            connection.execute(sql.SQL("alter role {} password {}").format(sql.Identifier(role), sql.Literal(passwords[role])))
        connection.execute("alter role authenticator noinherit")
        _ten_stage(owner, "db_shadow_create")
        connection.execute("create database costflow_shadow template template0 owner supabase_admin")
    shadow = admin.replace("/postgres?", "/costflow_shadow?")
    business = shadow.replace("supabase_admin:" + quote(passwords["supabase_admin"], safe=""),
                              "costflow_business:" + quote(passwords["costflow_business"], safe=""))
    _ten_stage(owner, "db_seed_schema")
    seeded = smoke.seed_database(shadow, business, smoke.baseline_declarations(), canonical_sessions=True)
    # The retained roundtrip fixture grants table-wide DML after its Admin
    # baseline. Restore that baseline only in this owned synthetic database.
    with psycopg.connect(shadow) as connection:
        connection.execute((ROOT / "admin_service/schema.sql").read_text(encoding="utf-8"))
    with psycopg.connect(shadow) as connection:
        connection.execute("set transaction read only")
        sessions, acl = _ten_session_state(connection)
    owner.sql_probe = {"seed_session_rows": len(sessions), **acl}
    smoke.require(len(sessions) == 2 and all(row[8] is None for row in sessions)
                  and acl["session_acl_verified"], "ten_service_seed_session_baseline")
    owner.seed_session_guard = sessions
    _ten_stage(owner, "db_auth_schema")
    with psycopg.connect(shadow) as connection:
        connection.execute("create schema auth authorization supabase_auth_admin")
        connection.execute("alter role supabase_auth_admin set search_path=auth,public")
        connection.execute("create extension if not exists pgcrypto")
        connection.execute("grant anon,authenticated,service_role to authenticator")
        connection.execute("grant usage on schema public to authenticator,anon,authenticated,service_role")
        connection.execute("create policy rehearsal_service_sessions on public.cloud_sessions for all to service_role using(true) with check(true)")
        connection.execute("create schema ai_gateway authorization ai_gw")
        connection.execute("update cloud_project_master set project_name='Synthetic Ten Project' where org_id='local' and project_id='project-1'")
        connection.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) values('local','project-1','yes')")
        connection.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values('local','01-00-0000','Synthetic General',1),('local','01-01-0010','Synthetic Cost',3)")
        connection.execute("insert into business_diagnostics_events(diagnostics_id,event_type,severity,message,created_at) values('synthetic-old','test','info','synthetic old fixture',now()-interval '181 days'),('synthetic-current','test','info','synthetic current fixture',now())")
    _ten_stage(owner, "db_pooler_database")
    with psycopg.connect(admin, autocommit=True) as connection:
        # The fresh image can already carry its metadata DB; reuse only that
        # owned bootstrap DB after checking its schema is absent, never a table.
        exists = connection.execute("select count(*) from pg_database where datname='_supabase'").fetchone()[0]
        if not exists:
            connection.execute("create database _supabase owner supabase_admin")
    pooler = admin.replace("/postgres?", "/_supabase?")
    _ten_stage(owner, "db_pooler_schema")
    with psycopg.connect(pooler) as connection:
        smoke.require(connection.execute("select count(*) from pg_namespace where nspname='_supavisor'").fetchone()[0] == 0,
                      "ten_service_existing_pooler_schema")
        connection.execute("create schema _supavisor authorization supabase_admin")
    _ten_stage(owner, "db_initializer")
    asyncio.run(initialize_owned_empty_flow(business, port))
    return shadow, business, pooler, seeded


def _ten_start_services(owner, passwords, secret, anon, service):
    _ten_stage(owner, "db_relay")
    port = owner.owned_loopback_port("db", 5432)
    shadow, business, pooler, seeded = _ten_seed(owner, port, passwords)
    common = {"SUPABASE_URL": "http://kong:8000", "INTERNAL_EMAIL_DOMAIN": "costflow.local"}
    def dsn(role, db="costflow_shadow"):
        return f"postgresql://{role}:{quote(passwords[role], safe='')}@db:5432/{db}"
    _ten_stage(owner, "auth_create")
    owner.create_service("auth", {"GOTRUE_API_HOST": "0.0.0.0", "GOTRUE_API_PORT": "9999",
        "API_EXTERNAL_URL": "http://127.0.0.1/auth/v1", "GOTRUE_SITE_URL": "http://127.0.0.1",
        "GOTRUE_DB_DRIVER": "postgres", "GOTRUE_DB_NAMESPACE": "auth", "GOTRUE_DB_DATABASE_URL": dsn("supabase_auth_admin"),
        "GOTRUE_JWT_SECRET": secret, "GOTRUE_JWT_ADMIN_ROLES": "service_role", "GOTRUE_JWT_AUD": "authenticated",
        "GOTRUE_JWT_DEFAULT_GROUP_NAME": "authenticated", "GOTRUE_JWT_EXP": "900", "GOTRUE_DISABLE_SIGNUP": "true",
        "GOTRUE_MFA_TOTP_ENROLL_ENABLED": "true", "GOTRUE_MFA_TOTP_VERIFY_ENABLED": "true",
        "GOTRUE_EXTERNAL_EMAIL_ENABLED": "true", "GOTRUE_MAILER_AUTOCONFIRM": "true"})
    _ten_stage(owner, "rest_create")
    owner.create_service("rest", {"PGRST_DB_URI": dsn("authenticator"), "PGRST_DB_SCHEMAS": "public",
        "PGRST_DB_ANON_ROLE": "anon", "PGRST_JWT_SECRET": secret, "PGRST_DB_POOL": "2",
        "PGRST_SERVER_HOST": "0.0.0.0", "PGRST_SERVER_PORT": "3000", "PGRST_ADMIN_SERVER_PORT": "3001"})
    config = owner.private_file("kong.json", auth_stack.kong_config(anon, service), 0o444)
    _ten_stage(owner, "kong_create")
    owner.create_service("kong", auth_stack.kong_environment(), mounts=[(config, "/etc/kong/rehearsal.json")],
        tmpfs=[(auth_stack.KONG_RUNTIME_PREFIX, auth_stack.KONG_RUNTIME_TMPFS)])
    pooler_file = owner.private_file("pooler.exs", (ROOT / "deployment/server-reference/vendor/supabase/docker/volumes/pooler/pooler.exs").read_text(), 0o444)
    _ten_stage(owner, "supavisor_create")
    owner.create_service("supavisor", {"PORT": "4000", "POSTGRES_PORT": "5432", "POSTGRES_HOST": "db",
        "POSTGRES_DB": "costflow_shadow", "POSTGRES_PASSWORD": passwords["pgbouncer"], "DATABASE_URL": dsn("supabase_admin", "_supabase").replace("postgresql://", "ecto://"),
        "CLUSTER_POSTGRES": "true", "SECRET_KEY_BASE": secrets.token_hex(32), "VAULT_ENC_KEY": secrets.token_hex(16),
        "API_JWT_SECRET": secret, "METRICS_JWT_SECRET": secret, "REGION": "local", "ERL_AFLAGS": "+S 2:2 +SDio 1 +SDcpu 1",
        "POOLER_TENANT_ID": "synthetic-ten", "POOLER_DEFAULT_POOL_SIZE": "2", "POOLER_MAX_CLIENT_CONN": "10",
        "POOLER_POOL_MODE": "transaction", "DB_POOL_SIZE": "2", "RELEASE_TMP": "/tmp", "RLIMIT_NOFILE": "1024",
        "ERL_CRASH_DUMP": "/tmp/erl_crash.dump"}, mounts=[(pooler_file, "/etc/pooler/pooler.exs")])
    pool = {"BUSINESS_DB_DSN": dsn("costflow_business"), "BUSINESS_API_POSTGRES_ASYNC_POOL_MIN_SIZE": "1",
            "BUSINESS_API_POSTGRES_ASYNC_POOL_MAX_SIZE": "2", "BUSINESS_API_POSTGRES_ASYNC_POOL_TIMEOUT_SECONDS": "5",
            "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
    _ten_stage(owner, "business_api_create")
    owner.create_service("business_api", common | pool | {"SUPABASE_ANON_KEY": anon, "BUSINESS_API_ENVIRONMENT": "development",
        "BUSINESS_API_ACTIVE_SESSION_ENFORCEMENT_ENABLED": "true", "MIN_CLIENT_VERSION": auth_stack.contract.CLIENT_VERSION})
    _ten_stage(owner, "admin_service_create")
    owner.create_service("admin_service", common | {"SERVICE_ROLE_KEY": service})
    _ten_stage(owner, "ai_gateway_create")
    owner.create_service("ai_gateway", {"GOTRUE_URL": "http://kong:8000/auth/v1", "SUPABASE_ANON_KEY": anon,
        "AI_GW_DSN": dsn("ai_gw"), "ADMIN_USER_IDS": "20000000-0000-0000-0000-000000000001",
        "ZHIPU_API_KEY": "", "DASHSCOPE_API_KEY": "", "DEEPSEEK_API_KEY": "", "TENCENT_SECRET_ID": "", "TENCENT_SECRET_KEY": ""})
    _ten_stage(owner, "projection_job_executor_create")
    owner.create_service("projection_job_executor", pool | {"BUSINESS_COMPUTE_CONCURRENCY": "1"})
    _ten_stage(owner, "diagnostics_retention_create")
    owner.create_service("diagnostics_retention", {"PHASE9_STAGING_DB_DSN": dsn("costflow_business")})
    return shadow, business, pooler, seeded


def _ten_protected(dsn):
    with psycopg.connect(dsn) as connection:
        connection.execute("set transaction read only")
        result = {"ledger": connection.execute(smoke.rehearsal.FULL_LEDGER_SQL).fetchall(),
            "roles": connection.execute("select rolname,rolcanlogin,rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolreplication,rolbypassrls,rolconfig::text from pg_roles order by 1").fetchall(),
            "objects": connection.execute("select n.nspname,c.relname,r.rolname,c.relacl::text,c.relrowsecurity,c.relforcerowsecurity from pg_class c join pg_namespace n on n.oid=c.relnamespace join pg_roles r on r.oid=c.relowner where n.nspname in ('public','auth') and c.relkind in ('r','p','S','v') order by 1,2").fetchall(),
            "policies": connection.execute("select schemaname,tablename,policyname,roles,cmd,qual,with_check from pg_policies where schemaname in ('public','auth') order by 1,2,3").fetchall()}
    smoke.require(len(result["ledger"]) == 74, "ten_service_ledger_count")
    return smoke.digest(result)


def _ten_jobs(owner, dsn, expected=None):
    finish = min(owner.deadline, time.monotonic() + 60)
    while time.monotonic() < finish:
        owner.check()
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as connection:
            connection.execute("set transaction read only")
            rows = connection.execute("select job_id,job_type,status,last_error,output_revision,finished_at from business_compute_jobs order by created_at,job_id").fetchall()
        smoke.require(not any(row["status"] in {"failed", "dead"} or row["last_error"] for row in rows), "ten_service_worker_failed")
        if expected is None and len(rows) == 4 and all(row["status"] == "succeeded" for row in rows):
            verify_cold_start_jobs(rows)
            return rows
        if expected is not None and set(expected) <= {row["job_id"] for row in rows if row["status"] == "succeeded"}:
            verify_import_jobs(rows, expected)
            return rows
        time.sleep(0.2)
    raise smoke.SmokeFailure("ten_service_worker_timeout")


def _ten_worker_flow(owner, admin_dsn, runtime_dsn):
    from decimal import Decimal

    from business_api.impact import ImpactGraph
    from business_api.models import SourceImportRequest, UserContext
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.postgres_repository import PostgresBusinessRepository
    _ten_stage(owner, "worker_bootstrap")
    bootstrap = _ten_jobs(owner, runtime_dsn)
    _ten_stage(owner, "worker_protected_before")
    protected_before = _ten_protected(admin_dsn)
    rows = [normalized_source_row({"record_key": "synthetic-ten:" + str(i), "request_no": "SYNTHETIC-TEN-" + str(i),
        "amount": amount, "flow_split_amount": amount, "flow_type": "Speed Lark", "payee": "Synthetic Ten Vendor",
        "desc_project": "Synthetic Ten Project", "sw_project_addr": "Synthetic Ten Project", "sw_cost_code": "01-01-0010",
        "status": "Approved", "currency": "USD"}) for i, amount in enumerate(("32.78", "17.22"), 1)]
    user = UserContext(user_id="synthetic-ten-user", role="super_admin")
    async def commit():
        repository = PostgresBusinessRepository(runtime_dsn)
        try:
            body = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
                client_import_id=owner.run_id, import_mode="incremental", rows=rows)
            result = await repository.import_source(body, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
                operation_id=owner.run_id, diagnostics_id=owner.run_id)
            return result.model_dump(mode="json")
        finally:
            await repository._pool.close()
    _ten_stage(owner, "worker_import")
    committed = asyncio.run(commit())
    ids = [row["job_id"] for row in committed["queued_jobs"]]
    _ten_stage(owner, "worker_jobs")
    jobs = _ten_jobs(owner, runtime_dsn, ids)
    _ten_stage(owner, "worker_sql")
    with psycopg.connect(runtime_dsn, row_factory=psycopg.rows.dict_row) as connection:
        connection.execute("set transaction read only")
        source = connection.execute("select record_key,amount from source_transactions order by record_key").fetchall()
        leaves = connection.execute("select record_key,recognized_project_id,split_amount,source_batch_id,output_revision from business_flow_projection_leaf_rows where is_leaf order by record_key").fetchall()
        output = connection.execute("select job_id,output_revision from business_project_rollup_outputs order by output_revision desc limit 1").fetchone()
        flow = connection.execute("select output_revision,source_batch_id,leaf_rows from business_flow_projection_outputs order by output_revision desc limit 1").fetchone()
        published = connection.execute("select output_revision,values from business_project_financial_snapshot_read where project_id='project-1' order by output_revision desc limit 1").fetchone()
    project_job = next(j for j in jobs if j["job_id"] in ids and j["job_type"] == "recalculate_project_rollups")
    flow_job = next(j for j in jobs if j["job_id"] in ids and j["job_type"] == "rebuild_split_rows")
    smoke.require(len(source) == len(leaves) == 2 and sum(Decimal(str(r["amount"])) for r in source) == Decimal("50.00")
        and sum(Decimal(str(r["split_amount"])) for r in leaves) == Decimal("50.00")
        and all(r["recognized_project_id"] == "project-1" for r in leaves), "ten_service_source_flow_readback")
    smoke.require(output and output["job_id"] == project_job["job_id"] and output["output_revision"] == project_job["output_revision"]
        and flow and flow["output_revision"] == flow_job["output_revision"] and flow["source_batch_id"] == committed["source_batch_id"]
        and flow["leaf_rows"] == 2 and published and published["output_revision"] == project_job["output_revision"],
        "ten_service_publication_identity")
    _ten_stage(owner, "worker_provider")
    provider = PostgresReadModelProvider(runtime_dsn, pool_max_size=2)
    try:
        summary = provider.cost_summary(user=user, project_ids=("project-1",))
        smoke.require(summary["source_complete"] is True and summary["projection_revision"] == f"cost_summary:{project_job['output_revision']}"
            and len(summary["rows"]) == 1 and summary["rows"][0]["row_key"] == "project-1", "ten_service_provider_revision")
        total = Decimal(str(summary["rows"][0]["values"]["summary_dynamic_cost"]))
        sql_total = Decimal(str(published["values"]["summary_dynamic_cost"]))
        smoke.require(total == sql_total == Decimal("50.00"), "ten_service_provider_total")
    finally:
        provider.close()
    _ten_stage(owner, "worker_protected_after")
    protected_after = _ten_protected(admin_dsn)
    smoke.require(protected_before == protected_after, "ten_service_protected_drift")
    return {"bootstrap_jobs": bootstrap, "import_jobs": jobs, "expected_import_job_ids": ids,
            "project_sql_total": str(sql_total.quantize(Decimal("0.00"))), "project_provider_total": str(total.quantize(Decimal("0.00"))),
            "protected_before_sha256": protected_before, "protected_after_sha256": protected_after}


def _ten_totp(secret, when):
    import struct
    key = base64.b32decode(secret.upper() + "=" * ((-len(secret)) % 8))
    raw = hmac.new(key, struct.pack(">Q", int(when) // 30), hashlib.sha1).digest()
    offset = raw[-1] & 15
    return f"{(struct.unpack('>I', raw[offset:offset + 4])[0] & 0x7fffffff) % 1_000_000:06d}"


async def _ten_admin_workflow(gateway, admin, anon, service, *, owner=None):
    svc = {"apikey": service, "Authorization": "Bearer " + service}
    async def accepted(client, method, path, expected=200, **kwargs):
        response = await client.request(method, path, follow_redirects=False, **kwargs)
        smoke.require(response.status_code == expected, "ten_service_admin_http_" + str(response.status_code))
        return response.json()
    operator = auth_stack.contract.SyntheticIdentity()
    created = await accepted(gateway, "POST", "/auth/v1/admin/users", headers=svc, json={"email": operator.email,
        "password": operator.password, "email_confirm": True, "app_metadata": {"role": "super_admin"},
        "user_metadata": {"username": operator.username}})
    uid = str(uuid.UUID(created["id"]))
    login = await accepted(gateway, "POST", "/auth/v1/token?grant_type=password", headers={"apikey": anon},
                           json={"email": operator.email, "password": operator.password})
    auth = {"apikey": anon, "Authorization": "Bearer " + login["access_token"]}
    # Same enrolled/challenge/verify API as the retained official GoTrue client;
    # no synthesized AAL2 claims or MFA gate bypass.
    if owner is not None:
        _ten_stage(owner, "admin_totp")
    enrolled = await accepted(gateway, "POST", "/auth/v1/factors", headers=auth,
        json={"factor_type": "totp", "friendly_name": "synthetic-ten", "issuer": "CostFlow"})
    factor = str(uuid.UUID(enrolled["id"]))
    challenge = await accepted(gateway, "POST", f"/auth/v1/factors/{factor}/challenge", headers=auth, json={})
    verified = await accepted(gateway, "POST", f"/auth/v1/factors/{factor}/verify", headers=auth,
        json={"factor_id": factor, "challenge_id": challenge["id"], "code": _ten_totp(enrolled["totp"]["secret"], time.time())})
    token = verified["access_token"]
    claims = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=" * ((-len(token.split(".")[1])) % 4)))
    smoke.require(claims.get("sub") == uid and claims.get("aal") == "aal2", "ten_service_real_aal2")
    headers = {"Authorization": "Bearer " + token}
    target = auth_stack.contract.SyntheticIdentity()
    added = await accepted(admin, "POST", "/admin/users", headers=headers,
        json={"username": target.username, "password": target.password, "role": "editor"})
    target_id = str(uuid.UUID(added["user_id"]))
    changed_password = "Aa9!" + secrets.token_urlsafe(32)
    await accepted(admin, "POST", f"/admin/users/{target_id}/password", headers=headers, json={"new_password": changed_password})
    old = await gateway.post("/auth/v1/token?grant_type=password", headers={"apikey": anon},
                             json={"email": target.email, "password": target.password})
    smoke.require(old.status_code == 400, "ten_service_old_password_accepted")
    target_login = await accepted(gateway, "POST", "/auth/v1/token?grant_type=password", headers={"apikey": anon},
                                  json={"email": target.email, "password": changed_password})
    denied = await admin.get("/admin/users", headers={"Authorization": "Bearer " + target_login["access_token"]})
    smoke.require(denied.status_code == 403, "ten_service_non_admin_accepted")
    await accepted(admin, "POST", f"/admin/users/{target_id}/active", headers=headers, json={"active": False})
    rejected = await gateway.post("/auth/v1/token?grant_type=password", headers={"apikey": anon},
                                  json={"email": target.email, "password": changed_password})
    smoke.require(rejected.status_code in {400, 403}, "ten_service_disabled_login_accepted")
    row = await accepted(gateway, "GET", f"/auth/v1/admin/users/{target_id}", headers=svc)
    smoke.require(row.get("banned_until") is not None and row.get("app_metadata", {}).get("role") == "editor",
                  "ten_service_admin_durable_readback")
    return {"create": True, "reset": True, "disable": True, "role_denied": True, "real_totp_aal2_verified": True}


def _ten_session_state(connection, seed_ids=None):
    query = "select session_id,user_id,username,device_name,machine_id,app_version,login_at,last_seen_at,revoked_at,revoked_by,revoked_reason from public.cloud_sessions"
    sessions = connection.execute(query + " order by session_id" if seed_ids is None else
        query + " where session_id=any(%s) order by session_id", () if seed_ids is None else (seed_ids,)).fetchall()
    values = connection.execute("""select
        has_table_privilege('costflow_business','public.cloud_sessions','INSERT'),
        has_table_privilege('costflow_business','public.cloud_sessions','DELETE'),
        has_column_privilege('costflow_business','public.cloud_sessions','user_id','UPDATE'),
        has_column_privilege('costflow_business','public.cloud_sessions','revoked_at','UPDATE'),
        (select bool_and(has_column_privilege('costflow_business','public.cloud_sessions',name,'SELECT'))
            from unnest(array['session_id','user_id','revoked_at','login_at']) as name),
        (select relrowsecurity from pg_class where oid='public.cloud_sessions'::regclass)""").fetchone()
    policies = connection.execute("select policyname,cmd,qual,with_check from pg_policies where schemaname='public' and tablename='cloud_sessions' and 'costflow_business'=any(roles) order by policyname").fetchall()
    policy_ok = policies == [("costflow_business_session_select", "SELECT", "true", None),
                            ("costflow_business_session_update", "UPDATE", "true", "true")]
    acl = dict(zip(("runtime_insert_allowed", "runtime_delete_allowed", "runtime_identity_update_allowed",
        "runtime_revocation_update_allowed", "runtime_session_read_allowed", "session_rls_enabled"), values, strict=True))
    acl.update(session_policies_expected=policy_ok,
        session_acl_verified=values == (False, False, False, True, True, True) and policy_ok)
    return sessions, acl


def _ten_admin_sql(owner, admin_dsn):
    _ten_stage(owner, "admin_sql")
    owner.sql_probe = None
    binding, guard = getattr(owner, "protocol_session_binding", None), getattr(owner, "seed_session_guard", None)
    smoke.require(type(binding) is dict and set(binding) == {"run_id", "user_id", "session_id"}
                  and binding["run_id"] == owner.run_id and type(guard) is list and len(guard) == 2,
                  "ten_service_protocol_session_binding")
    try:
        uid, sid = (str(uuid.UUID(binding[key])) for key in ("user_id", "session_id"))
    except (ValueError, AttributeError, TypeError):
        raise smoke.SmokeFailure("ten_service_protocol_session_binding") from None
    smoke.require(sid not in {str(row[0]) for row in guard}, "ten_service_protocol_seed_session_collision")
    _ten_stage(owner, "admin_sql")
    with psycopg.connect(admin_dsn) as connection:
        connection.execute("set transaction read only")
        rows, revoked = connection.execute("select count(*),bool_and(revoked_at is not null) from public.cloud_sessions where user_id=%s and session_id=%s", (uid, sid)).fetchone()
        sessions, acl = _ten_session_state(connection, [row[0] for row in guard])
        total = connection.execute("select count(*) from public.cloud_sessions").fetchone()[0]
        operators = connection.execute("select count(*) from auth.users where coalesce(raw_app_meta_data->>'role','') in ('super_admin','editor')").fetchone()[0]
        factors = connection.execute("select count(*) from auth.mfa_factors where factor_type='totp' and status='verified'").fetchone()[0]
    owner.sql_probe = {"session_rows": rows, "session_revoked": revoked, "seed_session_rows": len(sessions),
        "seed_sessions_unchanged": sessions == guard, "total_session_rows": total,
        "operator_users": operators, "verified_totp_factors": factors, **acl}
    smoke.require(rows == 1 and revoked is True and operators >= 2 and factors == 1,
                  "ten_service_session_and_mfa_sql")
    smoke.require(sessions == guard and len(sessions) == 2, "ten_service_seed_sessions_changed")
    smoke.require(total == len(guard) + rows, "ten_service_unexpected_session_rows")
    smoke.require(acl["session_acl_verified"], "ten_service_session_acl_changed")
    return {"session_scope": "current_protocol", **owner.sql_probe}


async def _ten_protocol(owner, admin_dsn, anon, service):
    from contextlib import AsyncExitStack

    from scripts import real_auth_recovery as recovery
    _ten_stage(owner, "auth_relays")
    gateway_port = owner.owned_loopback_port("kong", 8000)
    business_port = owner.owned_loopback_port("business_api", 8080)
    admin_port = owner.owned_loopback_port("admin_service", 8080)
    protocol_identity = auth_stack.contract.SyntheticIdentity()
    owner.protocol_session_binding = None
    reads = 0
    async def session(uid, sid):
        nonlocal reads
        owner.check()
        owner.verify_relays()
        _ten_stage(owner, "auth_session_sql")
        with psycopg.connect(admin_dsn) as connection:
            connection.execute("set transaction read only")
            row = connection.execute("select user_id::text,revoked_at is not null from cloud_sessions where user_id=%s and session_id=%s", (uid, sid)).fetchone()
        reads += 1
        _ten_stage(owner, "auth_protocol")
        return None if row is None else {"user_id": row[0], "revoked": row[1]}
    tls_result = {}
    async with AsyncExitStack() as clients:
        gateway = await clients.enter_async_context(httpx.AsyncClient(base_url=f"http://127.0.0.1:{gateway_port}", trust_env=False, timeout=5))
        business = await clients.enter_async_context(httpx.AsyncClient(base_url=f"http://127.0.0.1:{business_port}", trust_env=False, timeout=5))
        admin = await clients.enter_async_context(httpx.AsyncClient(base_url=f"http://127.0.0.1:{admin_port}", trust_env=False, timeout=5))
        _ten_stage(owner, "auth_health")
        for client, path, headers in ((gateway, "/auth/v1/health", {"apikey": anon}), (business, "/ready", {}), (admin, "/health", {})):
            await auth_stack.wait_http(client, path, headers=headers)
        _ten_stage(owner, "admin_boundary")
        for path, status in (("/admin/users", 401), ("/docs", 404), ("/openapi.json", 404)):
            response = await admin.get(path)
            smoke.require(response.status_code == status, "ten_service_admin_boundary")
        async def active(uid, identity, token):
            _ten_stage(owner, "tls_material")
            cert, key = recovery.tls_material(owner)
            _ten_stage(owner, "tls_relays")
            tls_ports = {name: owner.owned_loopback_port(name, 8080, tls=(cert, key))
                         for name in ("business_api", "admin_service")}
            targets = {}
            _ten_stage(owner, "tls_health")
            for name, port in tls_ports.items():
                target = await clients.enter_async_context(httpx.AsyncClient(base_url=f"https://127.0.0.1:{port}",
                    verify=recovery.verified_context(cert), trust_env=False, timeout=5))
                await auth_stack.wait_http(target, "/health")
                _ten_stage(owner, "tls_rejections")
                recovery.tls_rejections(port, cert)
                targets[name] = target
            headers = {"Authorization": "Bearer " + token, "X-CostFlow-Actor-Session-Id": identity.session_id,
                       "X-CostFlow-Client-Version": auth_stack.contract.CLIENT_VERSION}
            import ssl
            _ten_stage(owner, "tls_protocol")
            for version in (ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3):
                for name, port in tls_ports.items():
                    async with httpx.AsyncClient(base_url=f"https://127.0.0.1:{port}", trust_env=False,
                        verify=recovery.verified_context(cert, version), timeout=5) as client:
                        response = await client.get("/auth/me", headers=headers) if name == "business_api" else await client.post(
                            "/sessions/heartbeat", headers={"Authorization": "Bearer " + token}, json={"session_id": identity.session_id})
                        smoke.require(response.status_code == 200 and response.json().get("user_id") == uid, "ten_service_tls_protected_readback")
            tls_result.update(tls_versions=["TLSv1.2", "TLSv1.3"], certificate_sha256=hashlib.sha256(cert.read_bytes()).hexdigest(),
                container_ids={name: owner.container_ids[name] for name in tls_ports}, native_duplicate_apps_started=False,
                untrusted_wrong_host_plaintext_rejected=True)
            smoke.require(identity is protocol_identity, "ten_service_protocol_session_binding")
            owner.protocol_session_binding = {"run_id": owner.run_id, "user_id": str(uuid.UUID(uid)),
                "session_id": str(uuid.UUID(identity.session_id))}
            _ten_stage(owner, "auth_protocol")
            return targets["business_api"], targets["admin_service"]
        _ten_stage(owner, "auth_protocol")
        result = await auth_stack.contract.protocol(gateway, anon_key=anon, service_key=service,
            identity=protocol_identity, read_session=session, business_client=business,
            admin_client=admin, invalid_token_contract=auth_stack.contract.CONTAINER_INVALID_TOKEN_CONTRACT,
            on_active_session=active)
        smoke.require(len(result["protocol_checks"]) == 15, "ten_service_auth_protocol_count")
        _ten_stage(owner, "admin_workflow")
        workflow = await _ten_admin_workflow(gateway, admin, anon, service, owner=owner)
    session_sql = _ten_admin_sql(owner, admin_dsn)
    return {"auth_session_cases": len(result["protocol_checks"]), "session_sql_readbacks": reads,
            **session_sql, "tls_versions": tls_result["tls_versions"],
            "admin_workflow": {key: workflow[key] for key in ("create", "reset", "disable", "role_denied")},
            "admin_boundary": {"unauthorized": 401, "docs": 404, "openapi": 404},
            "details": {"auth": result, "tls": tls_result, "admin": workflow}}


def _ten_health_schema(owner, admin_dsn, pooler_dsn, anon):
    native = {"db": ["pg_isready", "-U", "supabase_admin", "-h", "127.0.0.1", "-t", "1"],
              "rest": ["/bin/postgrest", "--ready"], "kong": ["kong", "health"]}
    _ten_stage(owner, "health_native")
    native_result = {name: owner.wait_exec(name, args) for name, args in native.items()}
    statuses = {}
    _ten_stage(owner, "health_http")
    for name, (actual, port, path, expected_status) in TEN_HTTP_HEALTH.items():
        owner.http_probe = {"check": name, "service": actual, "port": port, "route": path,
            "expected_status": expected_status, "last_http_status": None, "last_transport_error": None,
            "successful_checks": dict(statuses)}
        destination = owner.owned_endpoint(actual)
        with httpx.Client(trust_env=False, timeout=3) as client:
            finish = min(owner.deadline, time.monotonic() + 60)
            while True:
                owner.check()
                try:
                    response = client.get(f"http://{destination['ip']}:{port}{path}", headers={"apikey": anon} if name == "kong_auth" else {})
                    owner.http_probe.update(last_http_status=response.status_code, last_transport_error=None)
                    if response.status_code == expected_status:
                        if name in {"business_ready", "admin_service"}:
                            body = response.json()
                            smoke.require(body.get("ok") is True and body.get("configured") is True,
                                          "ten_service_configured_health")
                        statuses[name] = response.status_code
                        break
                except httpx.HTTPError as error:
                    transport = {"exception_type": type(error).__name__}
                    cause = error
                    for _ in range(4):
                        if isinstance(cause, OSError):
                            transport["errno"] = cause.errno
                            break
                        cause = cause.__cause__
                        if cause is None:
                            break
                    owner.http_probe["last_transport_error"] = transport
                smoke.require(time.monotonic() < finish, "ten_service_http_health_timeout")
                time.sleep(0.2)
    _ten_stage(owner, "schema_sql")
    with psycopg.connect(admin_dsn) as connection:
        connection.execute("set transaction read only")
        data = {"postgres_version_num": int(connection.execute("show server_version_num").fetchone()[0]),
            "auth_migrations": connection.execute("select count(*) from auth.schema_migrations").fetchone()[0],
            "migration_ledger_rows": connection.execute("select count(*) from phase9_shadow_migrations").fetchone()[0],
            "session_column_type": connection.execute("select data_type from information_schema.columns where table_schema='public' and table_name='cloud_sessions' and column_name='session_id'").fetchone()[0],
            "ai_table_count": connection.execute("select count(*) from pg_tables where schemaname='ai_gateway'").fetchone()[0],
            "ai_provider_secret_rows": connection.execute("select count(*) from ai_gateway.provider_secrets").fetchone()[0]}
    _ten_stage(owner, "pooler_sql")
    with psycopg.connect(pooler_dsn) as connection:
        connection.execute("set transaction read only")
        data |= {"pooler_tenants": connection.execute("select count(*) from _supavisor.tenants where external_id='synthetic-ten'").fetchone()[0],
                 "pooler_metadata_tables": connection.execute("select count(*) from pg_tables where schemaname='_supavisor'").fetchone()[0]}
    _ten_stage(owner, "ai_worker_count")
    top = owner.docker("top", owner.container_ids["ai_gateway"], "-eo", "pid,args")
    workers = sum("multiprocessing.spawn" in line and "spawn_main" in line for line in top.splitlines())
    smoke.require(workers == 2, "ten_service_actual_ai_worker_count")
    data.update(health_statuses=statuses, native_health_exit_codes=native_result, ai_workers=workers)
    return data


def _ten_retention(owner, dsn):
    _ten_stage(owner, "retention_sql")
    finish = min(owner.deadline, time.monotonic() + 60)
    while True:
        owner.check()
        with psycopg.connect(dsn) as connection:
            connection.execute("set transaction read only")
            old = connection.execute("select count(*) from business_diagnostics_events where diagnostics_id='synthetic-old'").fetchone()[0]
            current = connection.execute("select count(*) from business_diagnostics_events where diagnostics_id='synthetic-current'").fetchone()[0]
            audit = connection.execute("select count(*) from business_diagnostics_events where event_type='maintenance' and context->>'status'='succeeded' and context->>'deleted'='1'").fetchone()[0]
        if old == 0 and current == 1 and audit == 1:
            return {"old_remaining": old, "current_remaining": current, "deleted_audit": audit, "target": "staging"}
        smoke.require(time.monotonic() < finish, "ten_service_retention_readback")
        time.sleep(0.2)


def _ten_runtime_admission(request, output, expected_commit, expected_tree):
    from scripts import server_rebuild_reference as reference
    stage = "runtime_admission"
    try:
        smoke.require(type(request) is dict and set(request) == {"admission", "deadline_helpers"}, "ten_service_execution_inputs")
        admission = request["admission"]
        stage = "runtime_admission"
        plan = ten_service_plan(admission, expected_commit=expected_commit, expected_tree=expected_tree)
        smoke.require(plan["phase"] == "runtime", "ten_service_runtime_admission_required")
        stage = "runtime_observation"
        observed = ten_service_observation(expected_commit=expected_commit, expected_tree=expected_tree)
        smoke.require((observed["github_run_id"], observed["storage_driver"], observed["snapshotter_type"]) ==
                      (plan["github_run_id"], admission["observation"]["storage_driver"], admission["observation"]["snapshotter_type"])
                      and observed["same_filesystem"] is True and observed["root_available_bytes"] >= 9 * TEN_GIB
                      and observed["available_memory_bytes"] >= 4544 * 1024**2 and observed["cpu_millicores"] >= 2000
                      and observed["cached_pg"]["id"] == TEN_PG_ID
                      and TEN_PG_REF in observed["cached_pg"]["repo_digests"], "ten_service_runtime_capacity_changed")
        cost_age = (datetime.now(UTC) - datetime.fromisoformat(admission["cost"]["observed_at"])).total_seconds()
        smoke.require(admission["cost"]["job_seconds_remaining"] - max(0, cost_age) >= 690,
                      "ten_service_zero_cost_job_margin")
        stage = "runtime_evidence_directory"
        output = Path(output).absolute()
        smoke.require(output != Path(plan["target_root"]) and not output.is_relative_to(ROOT)
                      and not output.is_relative_to(Path(plan["target_root"])), "ten_service_evidence_directory")
        with reference._private_parent(output) as (parent_fd, check):
            check()
            os.mkdir(output.name, mode=0o700, dir_fd=parent_fd)
            check()
        with reference._private_parent(output / "receipt.json") as (_, check):
            check()
    except BaseException as error:
        error.costflow_ten_diagnostic = _ten_failure(error, stage)
        raise
    return plan, observed, output


def ten_service_execute(request, output, *, expected_commit, expected_tree, runner=subprocess.run):
    """Run only the admitted CI synthetic stack; always attempt retained cleanup."""
    from scripts import real_auth_recovery as recovery
    from scripts import server_rebuild_reference as reference
    plan, observed, output = _ten_runtime_admission(request, output, expected_commit, expected_tree)
    admission = request["admission"]
    stop, samples, faults, sampler_diagnostics = threading.Event(), [], [], []
    # Admission freshness and the runtime clock are separate: supplied metadata
    # can be up to120s old; live samples start here before the first mutation.
    phase_start = datetime.now(UTC)
    def resource_sample():
        elapsed = (datetime.now(UTC) - phase_start).total_seconds()
        sample = {"elapsed_seconds": elapsed, "root_available_bytes": shutil.disk_usage("/").free,
                  "available_memory_bytes": recovery.memory_headroom()["effective_available_bytes"]}
        smoke.require(0 <= elapsed <= 690 and sample["root_available_bytes"] >= 8 * TEN_GIB
                      and sample["available_memory_bytes"] >= TEN_GIB
                      and observed["root_available_bytes"] - sample["root_available_bytes"] <= TEN_GIB,
                      "ten_service_live_reserve")
        samples.append(sample)
    def guard():
        if faults:
            raise smoke.SmokeFailure(faults[0])
        smoke.require((datetime.now(UTC) - phase_start).total_seconds() <= 600, "ten_service_stage_deadline")
    def watch():
        while not stop.wait(0.5):
            try:
                resource_sample()
            except BaseException as error:
                if not sampler_diagnostics:
                    sampler_diagnostics.append(_ten_failure(error, "resource_admission"))
                faults.append("ten_service_live_sampler_failed_or_reserve")
                # The next bounded command/protocol boundary stops work. Never
                # inject SIGALRM after fresh_signals restores the caller handler.
                return
    try:
        owner = TenServiceStack(plan, runner=runner, check=guard)
    except BaseException as error:
        error.costflow_ten_diagnostic = _ten_failure(error, "runtime_owner")
        raise
    owner.deadline = time.monotonic() + max(0, 600 - (datetime.now(UTC) - phase_start).total_seconds())
    _ten_stage(owner, "resource_admission")
    report = {"schema": "costflow.ten-service.runtime-receipt.v1", "status": "running", "run_id": owner.run_id,
        "source_commit": expected_commit, "source_tree": expected_tree, "plan_sha256": smoke.digest(plan),
        "ten_service_qualified": False, "production_recovery_qualified": False, "production_parity": "unverified",
        "production_calls": 0, "provider_calls": 0, "execution_performed": True, "cleanup": {"complete": False}}
    report["runtime_started_at"] = phase_start.isoformat()
    proof_paths = {}
    def write(name, value):
        path = output / name
        return reference._write_private_compose(path, json.loads(json.dumps(value, default=str)))
    def journal():
        # Exclusive bounded journals avoid overwriting an uncertain handoff.
        index = len(list(output.glob("owned-*.json")))
        smoke.require(index < 256, "ten_service_journal_bound")
        write(f"owned-{index:03d}.json", owner.snapshot())
    owner.on_change = journal
    def proof(name, value):
        digest = write(name + ".json", value)
        proof_paths[name] = {"record_sha256": digest, "run_id": owner.run_id, "github_run_id": plan["github_run_id"],
            "source_commit": expected_commit, "source_tree": expected_tree, "plan_sha256": smoke.digest(plan)}
    baseline = None
    thread = threading.Thread(target=watch, name="costflow-ten-resource-watch", daemon=True)
    try:
        # Fresh_signals reserves120s internally; passing work deadline+120 keeps
        # the retained600s work alarm while cleanup gets its separate90s bound.
        with recovery.fresh_signals(owner.deadline + 120):
            resource_sample()
            _ten_stage(owner, "runtime_target")
            baseline = _ten_inventory(owner)
            target = Path(plan["target_root"])
            with reference._private_parent(target) as (parent_fd, check):
                check()
                os.mkdir(target.name, mode=0o700, dir_fd=parent_fd)
                owner.private = target  # Register immediately after creation.
                check()
            with reference._private_parent(target / "probe") as (_, check):
                check()
            smoke.require(os.stat(target).st_dev == os.stat("/").st_dev, "ten_service_target_filesystem")
            thread.start()
            journal()
            _ten_stage(owner, "image_inventory")
            for name, image in plan["images"].items():
                actual = owner.inspect("image", image["id"])
                smoke.require(actual["Id"] == image["id"] and (actual["Os"], actual["Architecture"]) == ("linux", "amd64")
                    and not actual.get("Config", {}).get("Volumes")
                    and (name in TEN_VENDOR_IDS or actual["Size"] == image["size_bytes"]), "ten_service_live_image_identity")
                if name not in TEN_VENDOR_IDS:
                    labels = actual.get("Config", {}).get("Labels") or {}
                    smoke.require(all(labels.get("com.costflow.synthetic." + key.replace("_", "-")) == image[key]
                        for key in ("source_commit", "source_tree", "source_archive_sha256", "build_recipe_sha256",
                                    "dependency_inventory_sha256")), "ten_service_live_source_binding")
            proof("image_inventory", plan["images"])
            _ten_stage(owner, "deadline_helpers")
            _ten_copy_helpers(owner, request["deadline_helpers"])
            _ten_stage(owner, "deadline_probes")
            proof("intrinsic_deadlines", _ten_deadline_probes(owner))
            _ten_stage(owner, "private_network")
            owner.create_network()
            passwords = {role: secrets.token_hex(24) for role in
                         ("supabase_admin", "costflow_business", "supabase_auth_admin", "authenticator", "ai_gw", "pgbouncer")}
            secret = secrets.token_hex(32)
            anon, service = auth_stack.jwt(secret, "anon"), auth_stack.jwt(secret, "service_role")
            owner.error_redactions.update((*passwords.values(), secret, anon, service))
            _ten_stage(owner, "db_files")
            db_files = _ten_database_files(owner)
            _ten_stage(owner, "db_create")
            owner.create_service("db", {"POSTGRES_USER": "supabase_admin", "POSTGRES_DB": "postgres",
                "POSTGRES_PASSWORD": passwords["supabase_admin"], "PGPASSWORD": passwords["supabase_admin"],
                "PGDATA": "/var/lib/postgresql/data", "JWT_SECRET": secret, "JWT_EXP": "900"},
                mounts=db_files, tmpfs=[("/var/lib/postgresql/data", "rw,nosuid,nodev,size=256m,mode=0700,uid=105,gid=106"),
                    ("/etc/postgresql-custom", "rw,nosuid,nodev,size=16m,mode=0755,uid=105,gid=106"),
                    ("/var/run/postgresql", "rw,nosuid,nodev,size=8m,uid=105,gid=106")])
            _ten_stage(owner, "db_relay")
            admin_dsn, runtime_dsn, pooler_dsn, seeded = _ten_start_services(owner, passwords, secret, anon, service)
            proof("schema_oracle", seeded)
            _ten_stage(owner, "health_native")
            data = _ten_health_schema(owner, admin_dsn, pooler_dsn, anon)
            proof("http_readback", data)
            _ten_stage(owner, "snapshot_first")
            first = ten_service_snapshot(admission, owner.container_ids, expected_commit=expected_commit,
                                         expected_tree=expected_tree, runtime_started_at=phase_start.isoformat())
            _ten_stage(owner, "auth_protocol")
            protocol = asyncio.run(_ten_protocol(owner, admin_dsn, anon, service))
            proof("auth_tls_protocol", protocol["details"])
            data |= {key: value for key, value in protocol.items() if key != "details"}
            _ten_stage(owner, "worker_bootstrap")
            flow = _ten_worker_flow(owner, admin_dsn, runtime_dsn)
            proof("job_readback", flow)
            data |= flow
            _ten_stage(owner, "retention_sql")
            data["retention"] = _ten_retention(owner, admin_dsn)
            proof("retention_readback", data["retention"])
            proof("sql_readback", data)
            proof("shipping_argv", {"argv": plan["shipping_argv"], "container_ids": owner.container_ids})
            _ten_stage(owner, "common_running_window")
            while (datetime.now(UTC) - phase_start).total_seconds() - first["snapshot"]["elapsed_seconds"] < 5:
                guard()
                time.sleep(0.1)
            _ten_stage(owner, "snapshot_second")
            second = ten_service_snapshot(admission, owner.container_ids, expected_commit=expected_commit,
                                          expected_tree=expected_tree, runtime_started_at=phase_start.isoformat())
            smoke.require(first["network"] == second["network"], "ten_service_network_replaced")
            report["acceptance"] = {"schema": "costflow.ten-service.acceptance.v1", "admission": admission,
                "run_id": owner.run_id, "plan_sha256": smoke.digest(plan), "network": first["network"],
                "snapshots": [first["snapshot"], second["snapshot"]], "proofs": proof_paths, "readback": data,
                "production_calls": 0, "provider_calls": 0, "runtime_started_at": phase_start.isoformat()}
            report["status"] = "protocol_and_worker_passed_pending_cleanup"
    except BaseException as error:
        report.update(status="failed", failure=str(error) if isinstance(error, (smoke.SmokeFailure, auth_stack.contract.RehearsalBlocked))
                      else "ten_service_execution_failed", exception_type=type(error).__name__,
                      failure_diagnostic=_ten_failure(error, owner.stage, owner))
        diagnostic_reader = getattr(owner, "failure_containers", None)
        if diagnostic_reader is not None:
            try:
                report["container_diagnostics"] = diagnostic_reader()
            except BaseException as diagnostic_error:
                report["diagnostic_collection_failure"] = _ten_failure(diagnostic_error, owner.stage)
    finally:
        _ten_stage(owner, "runtime_cleanup")
        owner.cleanup_mode = True
        owner.deadline = time.monotonic() + min(90, max(0.001, 690 - (datetime.now(UTC) - phase_start).total_seconds()))
        try:
            with auth_stack.deferred_signals():
                cleanup = owner.cleanup()
                cleanup["private_files_absent"] = owner.private is None or not owner.private.exists()
                _ten_stage(owner, "cleanup_inventory")
                cleanup["baseline_inventory_restored"] = baseline is not None and _ten_inventory(owner) == baseline
                cleanup["owned_new_images_absent"] = True  # This entry never builds/pulls/creates an image.
                cleanup["helper_processes_reaped"] = all(not psutil.pid_exists(proc.pid) for proc, _ in owner.processes)
                cleanup["absent_container_ids"] = list(owner.container_ids.values()) if cleanup["complete"] else []
                cleanup["network_absent"] = (cleanup.get("resources", {}).get("network") or {}).get("absent", not owner.network_pending)
                cleanup["complete"] = cleanup["complete"] and all(cleanup.get(k) is True for k in
                    ("private_files_absent", "baseline_inventory_restored", "helper_processes_reaped", "network_absent"))
        except BaseException as error:
            report["cleanup_diagnostic"] = _ten_failure(error, owner.stage, owner)
            cleanup = {"complete": False, "errors": ["ten_service_retained_cleanup_failed"]}
        report["cleanup"] = cleanup
        stop.set()
        if thread.is_alive():
            thread.join(timeout=2)
        try:
            _ten_stage(owner, "cleanup_sampler")
            resource_sample()
            smoke.require(not faults and not thread.is_alive(), "ten_service_sampler_terminal")
            _ten_stage(owner, "cleanup_proof")
            proof("cleanup_readback", cleanup)
            if report["status"] == "protocol_and_worker_passed_pending_cleanup" and cleanup.get("complete") is True:
                record = report["acceptance"]
                record.update(proofs=proof_paths, cleanup=cleanup, resource_samples=samples,
                              elapsed_seconds=(datetime.now(UTC) - phase_start).total_seconds())
                _ten_stage(owner, "acceptance_check")
                checked = ten_service_acceptance(record, expected_commit=expected_commit, expected_tree=expected_tree)
                # Verify every proof from this exclusive run directory, not just
                # the supplied format/hash string accepted by the offline checker.
                _ten_stage(owner, "proof_readback")
                for name, binding in proof_paths.items():
                    smoke.require(hashlib.sha256((output / (name + ".json")).read_bytes()).hexdigest() == binding["record_sha256"],
                                  "ten_service_native_proof_changed")
                report.update(status="passed", ten_service_qualified=True, current_run_protocol_oracles_executed=True,
                              evidence_check=checked)
        except BaseException as error:
            report.update(status="failed", ten_service_qualified=False, terminal_failure=str(error)
                          if isinstance(error, smoke.SmokeFailure) else "ten_service_terminal_failed",
                          terminal_diagnostic=_ten_failure(error, owner.stage, owner))
        report["resource_samples"] = samples
        if sampler_diagnostics:
            report["sampler_diagnostic"] = sampler_diagnostics[0]
        report["elapsed_seconds"] = (datetime.now(UTC) - phase_start).total_seconds()
        if not cleanup.get("complete"):
            report.update(status="cleanup_incomplete", ten_service_qualified=False)
        _ten_stage(owner, "receipt_write")
        try:
            digest = write("receipt.json", report)
        except BaseException as error:
            from scripts.ten_service_cloud_ci import runtime_evidence_diagnostics
            error.costflow_ten_evidence = runtime_evidence_diagnostics(ROOT, report)
            error.costflow_ten_evidence["receipt_diagnostic"] = _ten_failure(error, owner.stage, owner)
            error.costflow_ten_diagnostic = (report.get("failure_diagnostic") or report.get("terminal_diagnostic")
                or error.costflow_ten_evidence["receipt_diagnostic"])
            raise
    return {"status": report["status"], "run_id": owner.run_id, "receipt_sha256": digest,
            "ten_service_qualified": report["ten_service_qualified"], "production_recovery_qualified": False}


def verify_owned_process(process, created, run_id, *, check_resources=True):
    smoke.require(process.poll() is None, "owned_process_not_running")
    identity = psutil.Process(process.pid)
    smoke.require(
        identity.create_time() == created
        and identity.cmdline() == process.args
        and identity.environ().get("COSTFLOW_SYNTHETIC_RUN_ID") == run_id,
        "process_ownership_mismatch",
    )
    if check_resources:
        smoke.require(
            identity.memory_info().rss < 768 * 1024 * 1024, "process_memory_bound_exceeded"
        )
    return identity


def stop_owned_process(process, created, run_id):
    if process.poll() is None:
        verify_owned_process(process, created, run_id, check_resources=False)
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            verify_owned_process(process, created, run_id, check_resources=False)
            process.kill()
            process.wait(timeout=5)
    smoke.require(not psutil.pid_exists(process.pid), "process_absence_unverified")
    return {"exit_code": process.returncode, "process_absent": True}


def verify_import_jobs(jobs, expected_ids):
    smoke.require(
        len(expected_ids) == 5 and len(set(expected_ids)) == 5, "expected_five_distinct_import_jobs"
    )
    actual = {job["job_id"]: job for job in jobs if job["job_id"] in expected_ids}
    smoke.require(set(actual) == set(expected_ids), "import_job_missing")
    smoke.require(
        all(
            job["status"] == "succeeded"
            and job["output_revision"] is not None
            and job["output_revision"] > 0
            and job["finished_at"] is not None
            and not job["last_error"]
            for job in actual.values()
        ),
        "import_jobs_without_successful_persisted_output",
    )


def verify_cold_start_jobs(jobs):
    smoke.require(
        len(jobs) == 4
        and {job["job_type"] for job in jobs}
        == {
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
            "recalculate_contract_rollups",
        },
        "automatic_cold_start_job_types_mismatch",
    )
    smoke.require(
        all(
            job["status"] == "succeeded"
            and job["output_revision"] is not None
            and job["output_revision"] > 0
            and job["finished_at"] is not None
            and not job["last_error"]
            for job in jobs
        ),
        "automatic_cold_start_without_successful_persisted_output",
    )


def verify_cold_start_readback(payload):
    rows = payload["rows"]
    smoke.require(
        payload["source_complete"] is True
        and payload["projection_revision"] == "cost_summary:1"
        and len(rows) == 1
        and rows[0]["row_key"] == "project-1"
        and str(rows[0]["values"]["summary_dynamic_cost"]) in ("0", "0.0"),
        "automatic_cold_start_api_readback_mismatch",
    )


def validate_synthetic_binding(dsn, expected_port):
    smoke.require(bool(dsn), "synthetic_runtime_configuration_missing")
    parts = conninfo_to_dict(dsn)
    smoke.require(
        set(parts) <= {"host", "port", "dbname", "user", "password", "connect_timeout"}
        and parts.get("host") == "127.0.0.1"
        and parts.get("port") == str(expected_port)
        and parts.get("dbname") == "costflow_shadow"
        and parts.get("user") == "costflow_business"
        and bool(parts.get("password")),
        "synthetic_runtime_binding_refused",
    )


def require_schema_inventory(actual, expected):
    smoke.require(
        set(actual) == set(expected) | {"phase9_shadow_migrations"},
        "synthetic_schema_inventory_mismatch",
    )


def require_empty_projection_inputs(counts):
    smoke.require(
        all(value == 0 for value in counts.values()), "synthetic_initializer_requires_empty_inputs"
    )


async def initialize_owned_empty_flow(dsn, expected_port):
    """Use the retained staging builder, never synthetic output/status INSERTs."""
    validate_synthetic_binding(dsn, expected_port)
    from scripts.phase9_capture_business_restore_expected import restore_contract

    async with await psycopg.AsyncConnection.connect(
        dsn, row_factory=psycopg.rows.dict_row
    ) as conn:
        async with conn.cursor() as cursor:
            await cursor.execute(
                "select current_database() as db,current_user as role,current_setting('server_version_num') as version,(select datdba::regrole::text from pg_database where datname=current_database()) as owner,(select rolsuper or rolcreatedb or rolcreaterole or rolreplication or rolbypassrls from pg_roles where rolname=current_user) as privileged"
            )
            identity = await cursor.fetchone()
            smoke.require(
                identity
                == {
                    "db": "costflow_shadow",
                    "role": "costflow_business",
                    "version": "150008",
                    "owner": "supabase_admin",
                    "privileged": False,
                },
                "synthetic_initializer_identity_refused",
            )
            await cursor.execute("select tablename from pg_tables where schemaname='public'")
            require_schema_inventory(
                [row["tablename"] for row in await cursor.fetchall()], restore_contract("2.4.6")[0]
            )
            counts = {}
            for table in (
                "source_transactions",
                "source_import_batches",
                "business_source_snapshot_manifests",
                "business_flow_projection_leaf_rows",
                "business_flow_projection_outputs",
                "business_compute_jobs",
            ):
                await cursor.execute(
                    sql.SQL("select count(*) as count from {}").format(sql.Identifier(table))
                )
                counts[table] = (await cursor.fetchone())["count"]
            await cursor.execute(
                "select revision from business_projection_revisions where projection_key='flow'"
            )
            counts["flow_projection_revision"] = (await cursor.fetchone())["revision"]
            require_empty_projection_inputs(counts)
            from business_api.flow_projection_jobs import rebuild_flow_projection

            result = await rebuild_flow_projection(
                cursor, {"job_id": uuid.uuid4().hex, "job_type": "rebuild_split_rows"}
            )
            smoke.require(
                result.output_revision > 0
                and (result.detail_rows, result.rollup_rows, result.leaf_rows) == (0, 0, 0),
                "empty_flow_builder_result_mismatch",
            )
            await cursor.execute(
                "select output_revision,detail_rows,rollup_rows,leaf_rows from business_flow_projection_outputs"
            )
            outputs = await cursor.fetchall()
            smoke.require(
                outputs
                == [
                    {
                        "output_revision": result.output_revision,
                        "detail_rows": 0,
                        "rollup_rows": 0,
                        "leaf_rows": 0,
                    }
                ],
                "empty_flow_builder_readback_mismatch",
            )
            return {
                "method": "shipping rebuild_flow_projection on owned empty schema, same retained staging initialization contract",
                "before_counts": counts,
                "identity": identity,
                "persisted_output": outputs[0],
                "no_manual_bootstrap_job_queue": True,
            }


def execute(output, *, expected_commit=None, expected_tree=None):
    RUN = "synthetic-api-" + uuid.uuid4().hex
    OUT = output.resolve()
    smoke.require(Path.cwd() == ROOT, "unexpected_cwd")
    smoke.require(OUT != ROOT and ROOT not in OUT.parents, "output_must_be_outside_checkout")
    OUT.mkdir(parents=True, exist_ok=False)
    os.chmod(OUT, 0o700)
    password, runtime_password, token = [secrets.token_hex(24) for _ in range(3)]
    credentials = (password, runtime_password, token)
    report = {
        "classification": "transient synthetic HTTP/PostgreSQL functional rehearsal; no TLS/persistent staging/restore/BUSINESS acceptance",
        "run_id": RUN,
        "output": str(OUT),
        "incremental_spending": 0,
    }
    stage = "preflight"
    container = None
    create_attempted = False
    api = None
    api_identity = None
    listener = None
    api_log = None
    worker = None
    worker_identity = None
    worker_log = None
    archive_before = None
    port = None
    api_port = None
    name = "costflow-" + RUN
    marker = ROOT / "business_api/sql/086_flow_digest_check_cost.sql"
    marker_sha = hashlib.sha256(marker.read_bytes()).hexdigest()

    def save(filename, value):
        (OUT / filename).write_text(smoke.evidence_json(value, credentials))

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    def archive_state():
        directory = ROOT / "docs/qualification/archive/2026-10-02-cloud-chain-checkpoint"
        return {
            str(p.relative_to(directory)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in directory.rglob("*")
            if p.is_file()
        }

    def expire(signum, frame):
        raise RuntimeError(
            "bounded_runtime_timeout" if signum == signal.SIGALRM else "execution_interrupted"
        )

    def dsn(role, secret, database):
        return f"postgresql://{role}:{quote(secret, safe='')}@127.0.0.1:{port}/{database}?connect_timeout=5"

    def integrity(connection):
        tables = (
            "source_transactions",
            "business_mutations",
            "business_compute_jobs",
            "business_source_snapshot_manifests",
        )
        counts = {
            table: connection.execute(
                sql.SQL("select count(*) from {}").format(sql.Identifier(table))
            ).fetchone()[0]
            for table in tables
        }
        return {"counts": counts}

    def protected_state():
        with psycopg.connect(admin_dsn) as connection:
            connection.execute("set transaction isolation level repeatable read read only")
            identity = connection.execute(
                "select current_database(),current_user,current_setting('server_version_num')"
            ).fetchone()
            smoke.require(
                identity == ("costflow_shadow", "supabase_admin", "150008"),
                "admin_verifier_identity_mismatch",
            )
            ledger = connection.execute(smoke.rehearsal.FULL_LEDGER_SQL).fetchall()
            objects = connection.execute(
                "select n.nspname,c.relname,r.rolname,c.relacl::text,c.relrowsecurity,c.relforcerowsecurity from pg_class c join pg_namespace n on n.oid=c.relnamespace join pg_roles r on r.oid=c.relowner where n.nspname in ('public','auth') order by 1,2"
            ).fetchall()
            roles = connection.execute(
                "select rolname,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,rolcanlogin from pg_roles where rolname in ('costflow_business','supabase_admin','anon','authenticated') order by 1"
            ).fetchall()
            policies = connection.execute(
                "select schemaname,tablename,policyname,permissive,roles,cmd,qual,with_check from pg_policies where schemaname in ('public','auth') order by 1,2,3"
            ).fetchall()
            namespaces = connection.execute(
                "select nspname,nspowner,nspacl::text from pg_namespace where nspname in ('public','auth') order by 1"
            ).fetchall()
            functions = connection.execute(
                "select n.nspname,p.proname,pg_get_function_identity_arguments(p.oid),p.proowner,p.proacl::text from pg_proc p join pg_namespace n on n.oid=p.pronamespace where n.nspname in ('public','auth') order by 1,2,3"
            ).fetchall()
            database = connection.execute(
                "select datname,datdba,datacl::text from pg_database where datname=current_database()"
            ).fetchall()
            return {
                "admin_identity": identity,
                "ledger_sha256": smoke.digest(ledger),
                "ledger_count": len(ledger),
                "owners_acl_rls_policies_roles_sha256": smoke.digest(
                    [objects, roles, policies, namespaces, functions, database]
                ),
                "roles": roles,
            }

    def api_owned(*, check_resources=True):
        return verify_owned_process(api, api_identity, RUN, check_resources=check_resources)

    CHILD = """
    import os,sys,socket,resource
    sys.path[:0]=[os.environ['COSTFLOW_SYNTHETIC_SOURCE']]
    resource.setrlimit(resource.RLIMIT_CPU,(120,120))
    resource.setrlimit(resource.RLIMIT_NOFILE,(256,256))
    os.sched_setaffinity(0,{min(os.sched_getaffinity(0))})
    from business_api.app import create_app
    from business_api.auth import AuthError
    from business_api.config import Settings
    from business_api.models import UserContext
    import uvicorn
    class SyntheticAuth:
        async def user_from_bearer(self,token):
            if token != os.environ['COSTFLOW_SYNTHETIC_TOKEN']:
                raise AuthError('synthetic bearer rejected')
            return UserContext(user_id='user-1',role='super_admin')
    settings=Settings(supabase_url='',business_db_dsn=os.environ['COSTFLOW_SYNTHETIC_DSN'],runtime_environment='development',postgres_read_pool_max_size=2,postgres_async_pool_max_size=2,max_worker_count=1)
    app=create_app(settings,auth_backend=SyntheticAuth())
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=int(os.environ['COSTFLOW_SYNTHETIC_PORT']),workers=1,limit_concurrency=8,timeout_keep_alive=1,access_log=False,log_level='warning'))
    server.run(sockets=[socket.socket(fileno=int(os.environ['COSTFLOW_SYNTHETIC_FD']))])
    """

    old_handlers = {
        sig: signal.signal(sig, expire) for sig in (signal.SIGALRM, signal.SIGTERM, signal.SIGINT)
    }
    signal.alarm(300)
    try:
        smoke.require(Path.cwd() == ROOT, "unexpected_cwd")
        smoke.require(not git("status", "--porcelain", "--untracked-files=all"), "dirty_checkout")
        report.update(
            cwd=str(Path.cwd()),
            head=git("rev-parse", "HEAD"),
            tree=git("rev-parse", "HEAD^{tree}"),
            branch=git("branch", "--show-current"),
            python=sys.executable,
            python_version=sys.version.split()[0],
        )
        smoke.require(
            len(report["head"]) == 40 and len(report["tree"]) == 40, "source_identity_invalid"
        )
        smoke.require(
            report["head"] == expected_commit and report["tree"] == expected_tree,
            "expected_source_identity_mismatch",
        )
        smoke.require(
            not any(os.environ.get(k) for k in smoke.ROUTING), "alternate_routing_forbidden"
        )
        archive_before = archive_state()
        report["archive_file_count"] = len(archive_before)
        report["archive_evidence_count"] = json.loads(
            (
                ROOT / "docs/qualification/archive/2026-10-02-cloud-chain-checkpoint/INDEX.json"
            ).read_text()
        )["evidence_file_count"]
        stage = "cached_image_identity"
        image_id, digests = smoke.local._image_provenance(
            runner=smoke.docker_runner, image=smoke.IMAGE, timeout=20
        )
        smoke.require(image_id == smoke.IMAGE_ID, "cached_image_mismatch")
        report.update(image=smoke.IMAGE, image_id=image_id, repo_digests=digests)
        stage = "container_create"
        create_attempted = True
        container = smoke.local._create_container(
            runner=smoke.docker_runner,
            dump_path=marker,
            dump_sha256=marker_sha,
            image=smoke.IMAGE,
            container_name=name,
            run_id=RUN,
            password=password,
            timeout=30,
        )
        report["container_id"] = container
        smoke.local._verify_container_identity(
            runner=smoke.docker_runner,
            container_id=container,
            container_name=name,
            image_id=image_id,
            run_id=RUN,
            dump_sha256=marker_sha,
            timeout=20,
        )
        port = smoke.local._loopback_port(
            runner=smoke.docker_runner, container_id=container, timeout=20
        )
        report["database_endpoint"] = f"127.0.0.1:{port}/costflow_shadow"
        stage = "postgres_ready"
        ready, _ = smoke.local._wait_ready(
            runner=smoke.docker_runner,
            container_id=container,
            database="postgres",
            timeout=20,
            sleeper=time.sleep,
        )
        smoke.local._verify_restore_role(
            runner=smoke.docker_runner, container_id=container, database="postgres", timeout=20
        )
        stage = "synthetic_database_seed"
        with psycopg.connect(dsn("supabase_admin", password, "postgres"), autocommit=True) as conn:
            conn.execute(
                sql.SQL(
                    "create role costflow_business login nosuperuser nocreatedb nocreaterole noreplication nobypassrls password {}"
                ).format(sql.Literal(runtime_password))
            )
            for role in ("anon", "authenticated"):
                conn.execute(
                    sql.SQL("create role {} nologin nosuperuser nobypassrls").format(
                        sql.Identifier(role)
                    )
                )
            conn.execute("create database costflow_shadow owner supabase_admin")
        runtime_dsn = dsn("costflow_business", runtime_password, "costflow_shadow")
        admin_dsn = dsn("supabase_admin", password, "costflow_shadow")
        stage = "negative_missing_configuration_and_schema"
        negatives = {}
        for label, binding, error in (
            ("missing_configuration", "", "synthetic_runtime_configuration_missing"),
            ("missing_schema", runtime_dsn, "synthetic_schema_inventory_mismatch"),
        ):
            try:
                asyncio.run(initialize_owned_empty_flow(binding, port))
            except smoke.SmokeFailure as exc:
                smoke.require(str(exc) == error, "unexpected_initializer_negative_failure")
                negatives[label] = {"rejected": True, "error": error}
            else:
                raise smoke.SmokeFailure("initializer_negative_unexpected_success")
        with psycopg.connect(admin_dsn) as conn:
            conn.execute("set transaction read only")
            smoke.require(
                conn.execute("select count(*) from pg_tables where schemaname='public'").fetchone()[
                    0
                ]
                == 0,
                "missing_schema_negative_mutated_database",
            )
        report["initialization_negatives"] = negatives
        report["seed_migration_result"] = smoke.seed_database(
            admin_dsn, runtime_dsn, smoke.baseline_declarations()
        )
        with psycopg.connect(runtime_dsn) as conn:
            conn.execute(
                "update cloud_project_master set project_name='Synthetic Project' where org_id='local' and project_id='project-1'"
            )
            conn.execute(
                "insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) values ('local','project-1','yes')"
            )
            conn.execute(
                "insert into cloud_cost_code_dict(org_id,code,description,level) values ('local','01-00-0000','Synthetic General',1),('local','01-01-0010','Synthetic Cost',3)"
            )
        stage = "runtime_role_security_negative_control"
        try:
            with psycopg.connect(runtime_dsn) as negative:
                negative.execute("set transaction read only")
                negative.execute(smoke.rehearsal.FULL_LEDGER_SQL)
        except psycopg.errors.InsufficientPrivilege as exc:
            smoke.require(exc.sqlstate == "42501", "ledger_denial_sqlstate_mismatch")
            report["ledger_runtime_security_negative"] = {
                "role": "costflow_business",
                "denied": True,
                "sqlstate": exc.sqlstate,
                "error": "permission denied for table phase9_shadow_migrations",
                "extra_grants_added": False,
            }
        else:
            raise RuntimeError("security_boundary_failure:runtime_can_read_admin_ledger")
        stage = "admin_only_protected_verification"
        protected_before = protected_state()
        report["protected_before"] = protected_before
        from scripts.phase9_shadow_gate import discover_migrations

        with psycopg.connect(admin_dsn) as conn:
            conn.execute("set transaction read only")
            ledger_source = conn.execute(
                "select migration_version,filename,sha256 from public.phase9_shadow_migrations order by migration_version"
            ).fetchall()
            smoke.require(
                ledger_source
                == [(m.version, m.filename, m.sha256) for m in discover_migrations(ROOT)],
                "initialized_schema_source_ledger_mismatch",
            )
        stage = "runtime_data_verification"
        with psycopg.connect(runtime_dsn) as conn:
            conn.execute("set transaction read only")
            report["database_identity"] = conn.execute(
                "select current_database(),current_user,current_setting('server_version_num'),(select rolsuper from pg_roles where rolname=current_user),(select rolbypassrls from pg_roles where rolname=current_user)"
            ).fetchone()
            before = integrity(conn)
        smoke.require(
            report["database_identity"]
            == ("costflow_shadow", "costflow_business", "150008", False, False),
            "runtime_database_identity_mismatch",
        )
        stage = "approved_empty_flow_initialization"
        smoke.local._verify_container_identity(
            runner=smoke.docker_runner,
            container_id=container,
            container_name=name,
            image_id=image_id,
            run_id=RUN,
            dump_sha256=marker_sha,
            timeout=20,
        )
        report["empty_flow_initialization"] = asyncio.run(
            initialize_owned_empty_flow(runtime_dsn, port)
        )
        stage = "api_start"
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        api_port = listener.getsockname()[1]
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "TZ")}
        env.update(
            COSTFLOW_SYNTHETIC_RUN_ID=RUN,
            COSTFLOW_SYNTHETIC_SOURCE=str(ROOT),
            COSTFLOW_SYNTHETIC_DSN=runtime_dsn,
            COSTFLOW_SYNTHETIC_TOKEN=token,
            COSTFLOW_SYNTHETIC_PORT=str(api_port),
            COSTFLOW_SYNTHETIC_FD=str(listener.fileno()),
            PYTHONDONTWRITEBYTECODE="1",
            QT_QPA_PLATFORM="offscreen",
            OPENBLAS_NUM_THREADS="1",
            OMP_NUM_THREADS="1",
            MKL_NUM_THREADS="1",
        )
        stage = "actual_repository_worker_start"
        worker_env = {
            **env,
            "BUSINESS_DB_DSN": runtime_dsn,
            "BUSINESS_COMPUTE_CONCURRENCY": "1",
            "BUSINESS_API_POSTGRES_ASYNC_POOL_MAX_SIZE": "2",
        }
        worker_env.pop("COSTFLOW_SYNTHETIC_TOKEN")
        worker_env.pop("COSTFLOW_SYNTHETIC_FD")
        worker_code = "import os,sys,resource\nsys.path[:0]=[os.environ['COSTFLOW_SYNTHETIC_SOURCE']]\nresource.setrlimit(resource.RLIMIT_CPU,(120,120))\nresource.setrlimit(resource.RLIMIT_NOFILE,(256,256))\nos.sched_setaffinity(0,{min(os.sched_getaffinity(0))})\nfrom business_api.compute_projection_jobs import main\nraise SystemExit(main(['--loop','--max-jobs','5','--poll-interval-seconds','0.1','--retry-delay-seconds','1']))"
        worker_log = (OUT / "worker.log").open("w")
        worker = subprocess.Popen(
            [sys.executable, "-B", "-c", worker_code],
            cwd=ROOT,
            env=worker_env,
            stdout=worker_log,
            stderr=subprocess.STDOUT,
        )
        worker_identity = psutil.Process(worker.pid).create_time()
        report["worker_pid"] = worker.pid
        api_log = (OUT / "api.log").open("w")
        api = subprocess.Popen(
            [sys.executable, "-B", "-c", textwrap.dedent(CHILD)],
            cwd=ROOT,
            env=env,
            pass_fds=(listener.fileno(),),
            stdout=api_log,
            stderr=subprocess.STDOUT,
        )
        api_identity = psutil.Process(api.pid).create_time()
        listener.close()
        listener = None
        report.update(
            api_pid=api.pid,
            endpoints={
                "api": f"http://127.0.0.1:{api_port}",
                "postgres": f"127.0.0.1:{port}/costflow_shadow",
            },
            resources={
                "postgres_memory_bytes": 768 * 1024 * 1024,
                "postgres_cpus": 1,
                "postgres_tmpfs_bytes": 512 * 1024 * 1024,
                "api_processes": 1,
                "api_cpu_affinity_count": 1,
                "api_cpu_seconds_limit": 120,
                "api_rss_guard_bytes": 768 * 1024 * 1024,
                "api_pool_max_each": 2,
                "api_concurrency": 8,
                "overall_deadline_seconds": 300,
            },
        )
        headers = {
            "Authorization": "Bearer " + token,
            "X-CostFlow-Client-Version": "2.4.6",
            "X-CostFlow-Actor-Session-Id": "session-1",
            "Idempotency-Key": RUN,
            "X-CostFlow-Expected-User-Id": "user-1",
        }
        with httpx.Client(
            base_url=report["endpoints"]["api"], timeout=30, trust_env=False
        ) as client:
            stage = "api_ready"
            for _attempt in range(60):
                api_owned()
                try:
                    if client.get("/ready").status_code == 200:
                        break
                except httpx.ConnectError:
                    pass
                time.sleep(0.25)
            else:
                raise RuntimeError("api_readiness_timeout")
            connections = api_owned().net_connections(kind="tcp")
            smoke.require(
                any(
                    c.status == "LISTEN" and tuple(c.laddr) == ("127.0.0.1", api_port)
                    for c in connections
                ),
                "api_loopback_listener_not_owned",
            )

            def request(method, path, **kwargs):
                api_owned()
                response = client.request(method, path, headers=headers, **kwargs)
                save(
                    "last-response.json",
                    {"path": path, "status": response.status_code, "body": response.json()},
                )
                smoke.require(
                    response.status_code == 200,
                    "http_failed:" + path + ":" + str(response.status_code),
                )
                return response.json()

            report["readiness"] = {
                path: request("GET", path) for path in ("/health", "/ready", "/meta/version")
            }
            unauth = client.get(
                "/source/revisions?source_kind=source_rows&source_key=speed_lark",
                headers={"X-CostFlow-Client-Version": "2.4.6"},
            )
            smoke.require(unauth.status_code == 401, "missing_bearer_not_rejected")
            bad = client.get(
                "/source/revisions?source_kind=source_rows&source_key=speed_lark",
                headers={**headers, "Authorization": "Bearer rejected-synthetic-token"},
            )
            smoke.require(bad.status_code == 401, "invalid_bearer_not_rejected")
            wrong_session = client.get(
                "/source/revisions?source_kind=source_rows&source_key=speed_lark",
                headers={**headers, "X-CostFlow-Actor-Session-Id": "unknown-synthetic-session"},
            )
            smoke.require(wrong_session.status_code == 401, "wrong_session_not_rejected")
            report["auth_assertions"] = {
                "missing_bearer_status": 401,
                "wrong_bearer_status": 401,
                "real_postgres_unknown_session_status": 401,
                "synthetic_auth_only": True,
            }
            stage = "automatic_worker_cold_start"
            cold_deadline = time.monotonic() + 90
            while True:
                verify_owned_process(worker, worker_identity, RUN)
                with psycopg.connect(runtime_dsn, row_factory=psycopg.rows.dict_row) as conn:
                    conn.execute("set transaction read only")
                    cold_jobs = conn.execute(
                        "select job_id,job_type,status,last_error,output_revision,finished_at from business_compute_jobs order by created_at,job_id"
                    ).fetchall()
                    save("automatic-cold-start-jobs.json", cold_jobs)
                    smoke.require(
                        not any(
                            job["status"] == "failed" or job["last_error"] for job in cold_jobs
                        ),
                        "automatic_cold_start_worker_error",
                    )
                    if len(cold_jobs) == 4 and all(
                        job["status"] == "succeeded" for job in cold_jobs
                    ):
                        verify_cold_start_jobs(cold_jobs)
                        smoke.require(
                            conn.execute(
                                "select count(*) as count from source_transactions"
                            ).fetchone()["count"]
                            == 0,
                            "cold_start_has_user_source_data",
                        )
                        break
                smoke.require(time.monotonic() < cold_deadline, "automatic_cold_start_timeout")
                time.sleep(0.1)
            report["automatic_cold_start_jobs"] = cold_jobs
            cold_read = request("GET", "/read-models/cost-summary?project_ids=project-1")
            save("automatic-cold-start-api-readback.json", cold_read)
            verify_cold_start_readback(cold_read["payload"])
            report["automatic_cold_start_result"] = {
                "status": "passed",
                "source_rows_before_import": 0,
                "bootstrap_jobs_queued_by_real_worker": 4,
                "manual_job_queue_calls": 0,
                "api_computed_revision": "cost_summary:1",
                "empty_project_dynamic_cost": 0,
                "initializer": "retained shipping empty-FLOW builder; test/staging prerequisite",
            }
            report["resources"].update(
                worker_processes=1,
                worker_cpu_affinity_count=1,
                worker_cpu_seconds_limit=120,
                worker_pool_max=2,
                worker_concurrency=1,
            )
            stage = "source_inventory"
            revision = request(
                "GET", "/source/revisions?source_kind=source_rows&source_key=speed_lark"
            )
            smoke.require(revision["revision"] == 0, "unexpected_initial_revision")
            rows = [
                normalized_source_row(
                    {
                        "record_key": "synthetic:" + RUN + ":" + str(i),
                        "request_no": "SYNTHETIC-" + str(i),
                        "amount": amount,
                        "flow_split_amount": amount,
                        "flow_type": "Speed Lark",
                        "payee": "Acme",
                        "desc_project": "Synthetic Project",
                        "sw_project_addr": "Synthetic Project",
                        "sw_cost_code": "01-01-0010",
                        "status": "Approved",
                        "currency": "USD",
                    }
                )
                for i, amount in enumerate(("12.34", "56.78"))
            ]
            inventory = build_source_inventory(
                rows, source_key="speed_lark", base_revision=0, import_mode="incremental"
            )
            checked = request("POST", "/source/inventory", json=inventory)
            smoke.require(
                set(checked["upload_record_keys"]) == {r["record_key"] for r in rows},
                "inventory_row_mismatch",
            )
            body = {
                "source_kind": "source_rows",
                "source_key": "speed_lark",
                "base_revision": 0,
                "import_mode": "incremental",
                "client_import_id": RUN,
                "actor_session_id": "session-1",
                "rows": rows,
                "inventory": inventory,
                "inventory_hash": checked["inventory_hash"],
                "removed_record_keys": [],
            }
            save("synthetic-request.json", body)
            stage = "source_delta_commit"
            committed = request("POST", "/source/delta", json=body)
            save("commit-response.json", committed)
            smoke.require(committed["business_changed"] is True, "source_commit_no_business_change")
            stage = "idempotent_replay"
            replay = request("POST", "/source/delta", json=body)
            smoke.require(replay == committed, "idempotent_response_mismatch")
            result = request(
                "POST",
                "/source/delta/result",
                json={"source_key": "speed_lark", "idempotency_key": RUN},
            )
            smoke.require(result == committed, "delta_result_readback_mismatch")
            revision = request(
                "GET", "/source/revisions?source_kind=source_rows&source_key=speed_lark"
            )
            smoke.require(revision["revision"] == 1, "source_revision_not_one")
            stage = "api_snapshot_readback"
            readback = request(
                "GET", "/read-models/source-transactions?source_keys=speed_lark&limit=10"
            )
            save("api-readback.json", readback)
            payload = readback["payload"]
            smoke.require(
                payload["source_complete"] is True
                and payload["has_more"] is False
                and len(payload["rows"]) == 2
                and payload["projection_revision"] == "source_transactions:1",
                "snapshot_readback_contract_mismatch",
            )
            got = {r["record_key"]: str(r["amount"]) for r in payload["rows"]}
            from decimal import Decimal

            smoke.require(
                {k: Decimal(v) for k, v in got.items()}
                == {r["record_key"]: Decimal(r["amount"]) for r in rows},
                "api_amount_readback_mismatch",
            )
            stage = "independent_sql_readback"
            with psycopg.connect(runtime_dsn) as conn:
                conn.execute("set transaction read only")
                after = integrity(conn)
                stored = conn.execute(
                    "select record_key,amount,source_key from source_transactions order by record_key"
                ).fetchall()
                smoke.require(
                    len(stored) == 2
                    and {key: Decimal(amount) for key, amount, source in stored}
                    == {r["record_key"]: Decimal(r["amount"]) for r in rows}
                    and all(source == "speed_lark" for key, amount, source in stored),
                    "sql_row_readback_mismatch",
                )
                smoke.require(
                    after["counts"]["source_transactions"]
                    == before["counts"]["source_transactions"] + 2,
                    "row_count_mismatch",
                )
            expected_job_ids = [job["job_id"] for job in committed["queued_jobs"]]
            smoke.require(len(expected_job_ids) == 5, "unexpected_source_import_job_count")
            stage = "worker_terminal_success"
            worker_deadline = time.monotonic() + 120
            while True:
                verify_owned_process(worker, worker_identity, RUN)
                api_owned()
                with psycopg.connect(runtime_dsn, row_factory=psycopg.rows.dict_row) as conn:
                    conn.execute("set transaction read only")
                    worker_jobs = conn.execute(
                        "select job_id,job_type,status,last_error,output_revision,finished_at from business_compute_jobs order by created_at,job_id"
                    ).fetchall()
                    save("worker-jobs.json", worker_jobs)
                    smoke.require(
                        not any(
                            job["status"] == "failed" or job["last_error"] for job in worker_jobs
                        ),
                        "worker_reported_error",
                    )
                    if len(worker_jobs) >= 5 and all(
                        job["status"] == "succeeded" for job in worker_jobs
                    ):
                        verify_import_jobs(worker_jobs, expected_job_ids)
                        break
                smoke.require(time.monotonic() < worker_deadline, "worker_terminal_timeout")
                time.sleep(0.1)
            # Stop the real loop only after persisted terminal states are verified.
            report["worker_stop"] = stop_owned_process(worker, worker_identity, RUN)
            report["worker_jobs"] = worker_jobs
            report["import_job_ids"] = expected_job_ids
            stage = "computed_published_revision_readback"
            with psycopg.connect(runtime_dsn, row_factory=psycopg.rows.dict_row) as conn:
                conn.execute("set transaction read only")
                outputs = conn.execute(
                    "select job_id,output_revision,row_count from business_project_rollup_outputs order by output_revision"
                ).fetchall()
                flow_outputs = conn.execute(
                    "select output_revision,source_key,source_batch_id,leaf_rows from business_flow_projection_outputs order by output_revision"
                ).fetchall()
                published = conn.execute(
                    "select output_revision,project_id,values from business_project_financial_snapshot_read where project_id='project-1' order by output_revision"
                ).fetchall()
                smoke.require(
                    outputs and published and flow_outputs, "worker_persisted_publication_missing"
                )
                published_revision = outputs[-1]["output_revision"]
                import_project_job = next(
                    job
                    for job in worker_jobs
                    if job["job_id"] in expected_job_ids
                    and job["job_type"] == "recalculate_project_rollups"
                )
                import_flow_job = next(
                    job
                    for job in worker_jobs
                    if job["job_id"] in expected_job_ids and job["job_type"] == "rebuild_split_rows"
                )
                smoke.require(
                    outputs[-1]["job_id"] == import_project_job["job_id"]
                    and published_revision == import_project_job["output_revision"],
                    "project_publication_not_bound_to_import_job",
                )
                smoke.require(
                    any(
                        row["output_revision"] == import_flow_job["output_revision"]
                        and row["source_batch_id"] == committed["source_batch_id"]
                        and row["leaf_rows"] == 2
                        for row in flow_outputs
                    ),
                    "flow_publication_not_bound_to_import_batch",
                )
                leaves = conn.execute(
                    "select record_key,recognized_project_id,split_amount from business_flow_projection_leaf_rows where is_leaf and source_key='speed_lark' order by record_key"
                ).fetchall()
                smoke.require(
                    len(leaves) == 2
                    and {row["record_key"] for row in leaves} == {row["record_key"] for row in rows}
                    and all(row["recognized_project_id"] == "project-1" for row in leaves)
                    and sum(Decimal(str(row["split_amount"])) for row in leaves)
                    == Decimal("69.12"),
                    "computed_flow_leaf_content_mismatch",
                )
                smoke.require(
                    published[-1]["output_revision"] == published_revision
                    and published_revision > 0,
                    "published_revision_mismatch",
                )
            report.update(
                persisted_project_outputs=outputs,
                persisted_flow_outputs=flow_outputs,
                published_project_snapshots=published,
                computed_flow_leaves=leaves,
                published_revision=published_revision,
            )
            computed = request("GET", "/read-models/cost-summary?project_ids=project-1")
            save("computed-api-readback.json", computed)
            smoke.require(
                computed["payload"]["projection_revision"] == f"cost_summary:{published_revision}"
                and computed["payload"]["source_complete"] is True
                and len(computed["payload"]["rows"]) == 1,
                "computed_api_publication_mismatch",
            )
            actual_values = computed["payload"]["rows"][0]["values"]
            stored_values = published[-1]["values"]
            smoke.require(
                computed["payload"]["rows"][0]["row_key"] == "project-1"
                and Decimal(str(actual_values["summary_dynamic_cost"])) == Decimal("69.12")
                and actual_values["summary_dynamic_cost"] == stored_values["summary_dynamic_cost"],
                "computed_project_content_readback_mismatch",
            )
            post_worker = request(
                "GET", "/read-models/source-transactions?source_keys=speed_lark&limit=10"
            )
            save("post-worker-source-readback.json", post_worker)
            smoke.require(post_worker["payload"] == payload, "source_snapshot_changed_after_worker")
            with psycopg.connect(runtime_dsn) as conn:
                conn.execute("set transaction read only")
                after = integrity(conn)
            report.update(
                worker_jobs=worker_jobs,
                import_job_ids=expected_job_ids,
                worker_actual_entry="business_api.compute_projection_jobs.main --loop --max-jobs 5",
                published_revision=published_revision,
                persisted_project_outputs=outputs,
                persisted_flow_outputs=flow_outputs,
                published_project_snapshots=published,
                computed_api_projection_revision=computed["payload"]["projection_revision"],
                expected_computed_dynamic_cost="69.12",
                computed_flow_leaves=leaves,
            )
            protected_after = protected_state()
            smoke.require(
                protected_after == protected_before, "protected_ledger_owner_acl_rls_role_drift"
            )
            report.update(
                before=before,
                after=after,
                protected_after=protected_after,
                sql_rows=stored,
                assertions={
                    "http_delta_wrote_two_synthetic_rows": True,
                    "idempotent_replay_identical": True,
                    "stored_result_identical": True,
                    "revision_zero_to_one": True,
                    "api_snapshot_complete_two_rows_exact_amounts": True,
                    "independent_sql_readback_identical": True,
                    "migration_ledger_unchanged": True,
                    "owners_acl_rls_policies_roles_unchanged": True,
                    "five_import_jobs_actually_succeeded": True,
                    "computed_publication_readback": True,
                    "source_snapshot_unchanged_after_worker": True,
                },
                api_observed_rss=api_owned().memory_info().rss,
            )
        smoke.require(archive_state() == archive_before, "archive_changed")
        report.update(
            status="passed",
            stage="completed",
            archives_unchanged=True,
            git_status=git("status", "--porcelain", "--untracked-files=all"),
        )
    except BaseException as exc:
        report.update(
            status="failed",
            stage=stage,
            error=smoke.sanitized(type(exc).__name__ + ": " + str(exc), credentials),
        )
    finally:
        signal.alarm(0)
        cleanup = {}
        try:
            if worker is not None:
                cleanup["worker"] = stop_owned_process(worker, worker_identity, RUN)
        except BaseException as exc:
            report.update(
                status="failed", worker_cleanup_error=smoke.sanitized(str(exc), credentials)
            )
        try:
            if worker_log is not None:
                worker_log.close()
                raw = (OUT / "worker.log").read_text()
                (OUT / "worker.log").write_text(smoke.sanitized(raw, credentials))
        except BaseException as exc:
            report.update(status="failed", worker_log_error=smoke.sanitized(str(exc), credentials))
        try:
            if listener is not None:
                listener.close()
            if api is not None:
                if api.poll() is None:
                    api_owned(check_resources=False)
                    api.terminate()
                    try:
                        api.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        api_owned(check_resources=False)
                        api.kill()
                        api.wait(timeout=5)
                cleanup["api_exit_code"] = api.returncode
                cleanup["api_process_absent"] = not psutil.pid_exists(api.pid)
                smoke.require(cleanup["api_process_absent"], "api_process_absence_unverified")
            if api_log is not None:
                api_log.close()
                raw = (OUT / "api.log").read_text()
                (OUT / "api.log").write_text(smoke.sanitized(raw, credentials))
            for key, endpoint in (("api", api_port),):
                if endpoint is not None:
                    with socket.socket() as probe:
                        probe.settimeout(1)
                        cleanup[key + "_port_closed"] = (
                            probe.connect_ex(("127.0.0.1", endpoint)) != 0
                        )
                    smoke.require(cleanup[key + "_port_closed"], key + "_port_still_open")
            cleanup["git_status"] = git("status", "--porcelain", "--untracked-files=all")
            cleanup["archives_unchanged"] = (
                archive_before is None or archive_state() == archive_before
            )
        except BaseException as exc:
            report.update(status="failed", cleanup_error=smoke.sanitized(str(exc), credentials))
        try:
            if create_attempted:
                cleanup.update(
                    smoke.cleanup_owned(
                        runner=smoke.docker_runner,
                        container_id=container,
                        container_name=name,
                        image_id=smoke.IMAGE_ID,
                        run_id=RUN,
                        marker_sha=marker_sha,
                    )
                )
            if port is not None:
                with socket.socket() as probe:
                    probe.settimeout(1)
                    cleanup["postgres_port_closed"] = probe.connect_ex(("127.0.0.1", port)) != 0
                smoke.require(cleanup["postgres_port_closed"], "postgres_port_still_open")
        except BaseException as exc:
            report.update(
                status="failed", container_cleanup_error=smoke.sanitized(str(exc), credentials)
            )
        for sig, handler in old_handlers.items():
            signal.signal(sig, handler)
        report["cleanup"] = cleanup
        save("result.json", report)
        (OUT / "rehearsal-harness.py").write_bytes(Path(__file__).read_bytes())
        print(smoke.evidence_json(report, credentials))
    return 0 if report["status"] == "passed" else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--expected-commit")
    parser.add_argument("--expected-tree")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--ten-service-observe", action="store_true", help="Read-only existing Linux CI job capacity/cache")
    modes.add_argument("--ten-service-plan", type=Path, help="Private admission JSON; no execution")
    modes.add_argument("--ten-service-snapshot", type=Path, help="Private admission and exact IDs; read-only Docker snapshot")
    modes.add_argument("--ten-service-check", type=Path, help="Check one run's private ten-service evidence")
    modes.add_argument("--ten-service-run", type=Path, help="Execute admitted synthetic CI stack; private input JSON")
    parser.add_argument("--expected-record-sha256")
    args = parser.parse_args(argv)
    record_path = args.ten_service_plan or args.ten_service_snapshot or args.ten_service_check or args.ten_service_run
    if args.ten_service_observe or record_path:
        if (args.execute != bool(args.ten_service_run)) or not all(v and re.fullmatch(r"[0-9a-f]{40}", v)
                                  for v in (args.expected_commit, args.expected_tree)):
            parser.error("ten-service modes require exact source identities; only --ten-service-run requires --execute")
        if args.ten_service_run and args.output is None:
            parser.error("--ten-service-run requires a new private --output directory outside the checkout")
        from scripts import server_rebuild_reference as reference
        try:
            if args.ten_service_observe:
                result = ten_service_observation(expected_commit=args.expected_commit, expected_tree=args.expected_tree)
            else:
                record = reference._private_record(record_path.absolute(), args.expected_record_sha256)
                if args.ten_service_run:
                    result = ten_service_execute(record, args.output, expected_commit=args.expected_commit,
                                                 expected_tree=args.expected_tree)
                    print(json.dumps(result, sort_keys=True))
                    return 0 if result["status"] == "passed" else 1
                if args.ten_service_plan:
                    result = ten_service_plan(record, expected_commit=args.expected_commit, expected_tree=args.expected_tree)
                elif args.ten_service_snapshot:
                    result = ten_service_snapshot(record["admission"], record["container_ids"],
                        expected_commit=args.expected_commit, expected_tree=args.expected_tree)
                else:
                    result = ten_service_acceptance(record, expected_commit=args.expected_commit, expected_tree=args.expected_tree)
            if args.output:
                digest = reference._write_private_compose(args.output.absolute(), result)
                print(json.dumps({"record_sha256": digest, "docker_mutations": 0, "registry_requests": 0}))
            else:
                print(json.dumps(result, sort_keys=True))
            return 0
        except (smoke.SmokeFailure, reference.ReferenceError, OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
            code = str(exc) if isinstance(exc, (smoke.SmokeFailure, reference.ReferenceError)) else type(exc).__name__
            print(json.dumps({"status": "blocked", "code": code,
                              "execution_performed": None if args.ten_service_run else False}))
            return 2
    if not args.execute:
        print(
            json.dumps(
                {
                    "mode": "dry-run",
                    "image": smoke.IMAGE,
                    "registry_requests": 0,
                    "entry": "tiny synthetic API/source/worker/readback; no formal qualification",
                }
            )
        )
        return 0
    if args.output is None:
        parser.error("--execute requires --output outside the checkout")
    if not all(
        value and re.fullmatch(r"[0-9a-f]{40}", value)
        for value in (args.expected_commit, args.expected_tree)
    ):
        parser.error("--execute requires exact --expected-commit and --expected-tree")
    return execute(
        args.output, expected_commit=args.expected_commit, expected_tree=args.expected_tree
    )


if __name__ == "__main__":
    raise SystemExit(main())
