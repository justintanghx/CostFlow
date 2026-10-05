#!/usr/bin/env python3
"""Run a tiny cached-image synthetic API/source/worker/readback flow, dry-run by default.

Uses tracked seed inputs and existing dependencies. No registry access, installs,
real auth/backup/provenance, external DSNs or production acceptance.
"""

import argparse
import asyncio
import hashlib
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
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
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
    "kong": ["/bin/sh", "/home/kong/kong-entrypoint.sh"],
    "business_api": ["uvicorn", "business_api.app:app", "--host", "0.0.0.0", "--port", "8080"],
    "admin_service": ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"],
    "ai_gateway": ["uvicorn", "ai_gateway.app:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "2"],
    "projection_job_executor": ["python", "-m", "business_api.compute_projection_jobs", "--loop"],
    "supavisor": ["/usr/bin/tini", "-s", "-g", "--", "/app/limits.sh", "/bin/sh", "-c",
                  '/app/bin/migrate && /app/bin/supavisor eval "$(cat /etc/pooler/pooler.exs)" && /app/bin/server'],
}
TEN_ENTRYPOINT = ["/deadline/ld-musl-x86_64.so.1", "/deadline/busybox", "sh", "-c",
    '/deadline/ld-musl-x86_64.so.1 /deadline/busybox timeout -s TERM -k 5 600 "$@"\n'
    'result=$?\nexit "$result"', "--"]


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
    cpus = min(len(os.sched_getaffinity(0)), int(info["NCPU"])) * 1000
    group = next(line.split(":", 2)[2] for line in Path("/proc/self/cgroup").read_text().splitlines()
                 if line.startswith("0::"))
    base = next(Path(line.split(" - ", 1)[0].split()[4]) for line in
                Path("/proc/self/mountinfo").read_text().splitlines() if " - cgroup2 " in line)
    cgroup = base / group.lstrip("/")
    while cgroup != base:
        quota, period = (cgroup / "cpu.max").read_text().split()
        smoke.require(int(period) > 0 and (quota == "max" or quota.isdigit()), "ten_service_cpu_hierarchy")
        if quota != "max":
            cpus = min(cpus, int(quota) * 1000 // int(period))
        cgroup = cgroup.parent
    return {"schema": "costflow.ten-service.observation.v1", "observed_at": datetime.now(UTC).isoformat(),
        "repository": env["GITHUB_REPOSITORY"], "github_run_id": env["GITHUB_RUN_ID"],
        "github_job": env["GITHUB_JOB"], "source_commit": commit, "source_tree": tree,
        "source_dirty": False, "storage_driver": info["Driver"],
        "snapshotter_type": dict(info.get("DriverStatus", [])).get("driver-type"),
        "same_filesystem": same_filesystem, "root_available_bytes": shutil.disk_usage(docker_root).free,
        "available_memory_bytes": available, "cpu_millicores": cpus,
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


def _ten_container_constraints(containers, plan, network_id):
    """Validate before serializing metadata; do not echo arbitrary command/error fields."""
    smoke.require(type(containers) is dict and set(containers) == set(TEN_LIMITS), "ten_service_common_running_window")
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
        smoke.require(re.fullmatch(r"[0-9]+:[0-9]+", config.get("User", "")) is not None
                      and all(0 < int(part) < 2**31 for part in config["User"].split(":")),
                      "ten_service_numeric_user")
        smoke.require(config.get("Cmd") == plan["shipping_argv"][name]
                      and config.get("Entrypoint") == TEN_ENTRYPOINT, "ten_service_intrinsic_deadline_argv")
        mounts = info.get("Mounts", [])
        smoke.require(all(m.get("Type") in {"bind", "tmpfs"}
                          and Path(m.get("Destination", "")).is_absolute()
                          and ".." not in Path(m["Destination"]).parts
                          and (not any(m.get("Destination", "").startswith(prefix)
                                       for prefix in ("/proc", "/sys", "/dev", "/run", "/var/run"))
                               or (name == "db" and m["Type"] == "tmpfs"
                                   and m.get("Destination") == "/var/run/postgresql"))
                          and (m["Type"] != "bind" or (m.get("Source", "").startswith(plan["target_root"] + "/")
                               and ".." not in Path(m["Source"]).parts)) for m in mounts), "ten_service_unowned_mount")
        smoke.require(set(plan["images"][name].get("declared_volumes", [])) <= {m["Destination"] for m in mounts},
                      "ten_service_implicit_volume")
    return ids, starts


def ten_service_snapshot(request, container_ids, *, expected_commit, expected_tree, runner=smoke.docker_runner,
                         environ=None):
    """Collect owned Docker metadata and capacities only; no exec, data or secrets."""
    start = datetime.fromisoformat(request["observation"]["observed_at"].replace("Z", "+00:00"))
    plan = ten_service_plan(request, expected_commit=expected_commit, expected_tree=expected_tree, now=start)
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
    smoke.require(probe.get("health_statuses") == {name: 200 for name in
                  ("auth", "kong_auth", "business_ready", "admin_service", "ai_gateway", "supavisor")}
                  and probe.get("native_health_exit_codes") == {"db": 0, "kong": 0, "rest": 0}
                  and probe.get("admin_boundary") == {"unauthorized": 401, "docs": 404, "openapi": 404}
                  and probe.get("admin_workflow") == {"create": True, "reset": True, "disable": True, "role_denied": True}
                  and probe.get("ai_workers") == 2 and probe.get("auth_session_cases") == 15
                  and probe.get("session_sql_rows") == 17 and probe.get("tls_versions") == ["TLSv1.2", "TLSv1.3"],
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
    parser.add_argument("--expected-record-sha256")
    args = parser.parse_args(argv)
    record_path = args.ten_service_plan or args.ten_service_snapshot or args.ten_service_check
    if args.ten_service_observe or record_path:
        if args.execute or not all(v and re.fullmatch(r"[0-9a-f]{40}", v)
                                  for v in (args.expected_commit, args.expected_tree)):
            parser.error("ten-service modes require exact source identities and cannot use --execute")
        from scripts import server_rebuild_reference as reference
        try:
            if args.ten_service_observe:
                result = ten_service_observation(expected_commit=args.expected_commit, expected_tree=args.expected_tree)
            else:
                record = reference._private_record(record_path.absolute(), args.expected_record_sha256)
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
            print(json.dumps({"status": "blocked", "code": code, "execution_performed": False}))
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
