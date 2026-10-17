"""Explicit, unqualified cloud Docker adapter for one private local dump.

This is wiring over the retained bounded decoder/client and OwnedStack cleanup.
The admission pin is intentionally absent. Neither request booleans, --apply,
nor a successful worksheet can create real execution qualification.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import stat
import subprocess
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from scripts import phase9_local_dump_restore as retained

INPUT_ROOT = Path("/workspace/CostFlow-Recovery-cloud-inputs")
RUN_ROOT = Path("/workspace/CostFlow-Recovery-cloud-runs")
ACCEPTED_ADMISSION_SHA256 = None  # Set only after independent real qualification and authorization.
PROBE_IMAGE = "busybox@sha256:dc88b80842580654294472735332ec7c7789a4010ec9a68b69f9b88c19abede6"
TOTAL_SECONDS = 1800
CLEANUP_SECONDS = 90
INODE_RESERVE = 10000
MIB = 1024**2
CLIENT_AS_BYTES = 2048 * MIB
SHA = re.compile(r"[0-9a-f]{64}")
REQUEST_KEYS = {"schema", "resource", "source_sha256", "decoded_sha256", "decoder_sha256",
                "image_id", "probe_image_id", "image_startup_sha256"}
QUALIFICATIONS = {"source_identity_qualified", "docker_backend_qualified", "storage_budget_qualified",
                  "owned_failure_cleanup_qualified", "platform_execution_authorization_qualified",
                  "soft_disk_overshoot_accepted", "controller_loss_retention_accepted"}
ADMISSION_KEYS = QUALIFICATIONS | {"schema", "request_sha256", "apply_authorized", "observed_at",
                                    "authorization_reference", "evidence_reference"}
# Only this newly created volume is inspected. Output is numeric metadata only.
VOLUME_PROBE = ("set -eu; df -Pk /work | tail -n 1; df -Pi /work | tail -n 1; "
                "du -sk /work; find /work -mindepth 1 -maxdepth 1 | wc -l")


def require(condition, code):
    if not condition:
        raise retained.RestoreFailure(code)


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def fingerprint(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def policy(request, *, now=None):
    require(type(request) is dict and set(request) == REQUEST_KEYS
            and request["schema"] == "costflow.cloud_disk_restore_request.v1", "cloud_request_rejected")
    for key in ("source_sha256", "decoded_sha256", "decoder_sha256", "image_startup_sha256"):
        require(type(request[key]) is str and SHA.fullmatch(request[key]), "cloud_identity_rejected")
    for key in ("image_id", "probe_image_id"):
        require(type(request[key]) is str and retained.IMAGE_ID_RE.fullmatch(request[key]), "cloud_image_id_rejected")
    resource = request["resource"]
    require(type(resource) is dict and resource.get("resource_profile") == "cloud_disk_v1", "cloud_explicit_profile_required")
    plan = retained.single_db_resource_plan(resource, now=now)
    require(plan["resource_plan_status"] == "arithmetic_complete_not_admitted", "cloud_resource_budget_blocked")
    # Controller, decoder and a concurrent observation CLI have separate AS caps.
    require(resource["helper_memory_reserve_bytes"] >= 2 * CLIENT_AS_BYTES + 512 * MIB,
            "cloud_complete_helper_reserve_required")
    return {"plan": plan, "request_sha256": fingerprint(request),
            "decode_bytes": resource["maximum_decoded_bytes"], "decoded_bytes": resource["decoded_bytes"],
            "pg_memory_bytes": plan["postgres_cgroup_cap_bytes"], "pgdata_bytes": plan["pgdata_budget_bytes"],
            "disk_reserve_bytes": resource["production_root_reserve_bytes"], "inode_reserve": INODE_RESERVE,
            "total_seconds": TOTAL_SECONDS, "cleanup_seconds": CLEANUP_SECONDS, "decode_seconds": 180,
            "cpus": 1, "pids": 64, "swap_bytes": 0, "controller_as_bytes": 256 * MIB,
            "client_as_bytes": CLIENT_AS_BYTES, "ready": False, "execution_supported": False,
            "aggregate_disk_hard_quota": False, "controller_loss_cleanup_guaranteed": False}


def admit(request, admission, *, now=None):
    # This check precedes paths, files, credentials, Docker, or process creation.
    require(type(ACCEPTED_ADMISSION_SHA256) is str and SHA.fullmatch(ACCEPTED_ADMISSION_SHA256),
            "cloud_execution_not_qualified")
    require(type(admission) is dict and set(admission) == ADMISSION_KEYS
            and fingerprint(admission) == ACCEPTED_ADMISSION_SHA256
            and admission["schema"] == "costflow.cloud_disk_restore_admission.v1"
            and admission["apply_authorized"] is True
            and all(admission[k] is True for k in QUALIFICATIONS), "cloud_explicit_admission_required")
    require(admission["request_sha256"] == fingerprint(request), "cloud_admission_request_mismatch")
    for key in ("authorization_reference", "evidence_reference"):
        value = admission[key]
        require(type(value) is str and 0 < len(value) <= 256 and value.isascii()
                and not any(ord(c) < 32 for c in value), "cloud_admission_reference_rejected")
    try:
        observed = datetime.fromisoformat(admission["observed_at"].replace("Z", "+00:00"))
        require(observed.tzinfo is not None and -60 <= ((now or datetime.now(retained.UTC)) - observed).total_seconds() <= 300,
                "cloud_fresh_admission_required")
    except (AttributeError, ValueError, TypeError):
        raise retained.RestoreFailure("cloud_fresh_admission_required") from None
    limits = policy(request, now=now)
    require(request["resource"]["source_present_on_target"] is True, "cloud_private_source_not_present")
    return limits


def private_directory(path):
    require(path.is_absolute() and path.resolve() == path and not path.is_symlink(), "cloud_private_directory_required")
    info = path.stat(follow_symlinks=False)
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700, "cloud_private_directory_required")
    return info.st_dev, info.st_ino, info.st_uid


def file_identity(path):
    info = path.stat(follow_symlinks=False)
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600, "cloud_private_file_required")
    return info.st_dev, info.st_ino, info.st_uid


def controller_limits():
    """Keep inherited hard ceilings so ordinary children can raise only soft AS."""
    import resource

    _, address_hard = resource.getrlimit(resource.RLIMIT_AS)
    _, cpu_hard = resource.getrlimit(resource.RLIMIT_CPU)
    require(address_hard == resource.RLIM_INFINITY or address_hard >= CLIENT_AS_BYTES,
            "cloud_inherited_address_ceiling_insufficient")
    require(cpu_hard == resource.RLIM_INFINITY or cpu_hard >= TOTAL_SECONDS,
            "cloud_inherited_cpu_ceiling_insufficient")
    resource.setrlimit(resource.RLIMIT_AS, (256 * MIB, address_hard))
    resource.setrlimit(resource.RLIMIT_CPU, (TOTAL_SECONDS, cpu_hard))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def client_limits(timeout):
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (CLIENT_AS_BYTES, CLIENT_AS_BYTES))
    seconds = max(1, math.ceil(timeout))
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))


class _CloudOwnedRun:
    """Internal ownership/isolation mechanics; no input or execution entrypoint."""

    def _init_owned(self, request, limits, *, runner=None, clock=time.monotonic):
        from scripts.real_auth_stack import OwnedStack
        self.request, self.limits, self.runner, self.clock = request, limits, runner, clock
        self.run_id = uuid4().hex
        self.deadline = clock() + limits["total_seconds"]
        self.cleaning = False
        self.observing = False
        self.files, self.identities, self.immutable_files, self.active_children = [], {}, {}, set()
        self.owner = None
        self.directory_identity = self.config_identity = None
        self.probe_id = self.pg_id = None
        self.expected_config = {}
        self.volume = None
        self.next_observation = 0
        self.run_root = self._prepare_run_root()
        self.root_identity = private_directory(self.run_root)
        self.directory = self.run_root / ("run-" + self.run_id)
        self.directory.mkdir(mode=0o700)  # Never adopt an existing operation.
        self.directory_identity = private_directory(self.directory)
        self.config = self.directory / "config"
        self.config.mkdir(mode=0o700)
        self.config_identity = private_directory(self.config)
        self.write_file(self.config / "config.json", b"{}\n")
        self.owner = OwnedStack({}, runner=self.command, named_volume_request_sha256=limits["request_sha256"])
        self.owner.run_id, self.owner.deadline = self.run_id, self.deadline
        self.names = {kind: "cf-cloud-" + self.run_id + "-" + kind for kind in ("probe", "pg")}

    def _prepare_run_root(self):
        if not RUN_ROOT.exists():
            require(RUN_ROOT.parent.resolve() == RUN_ROOT.parent, "cloud_run_parent_rejected")
            RUN_ROOT.mkdir(mode=0o700)
        return RUN_ROOT

    def write_file(self, path, raw):
        require(path.parent in (self.directory, self.config), "cloud_output_scope_rejected")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        self.files.append(path)
        try:
            self.identities[path] = file_identity(path)
        except BaseException:
            os.close(fd)
            raise
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        self.immutable_files[path] = retained._diagnostic_file_identity(path.stat(follow_symlinks=False))

    def check_paths(self):
        require(private_directory(self.run_root) == self.root_identity
                and private_directory(self.directory) == self.directory_identity
                and private_directory(self.config) == self.config_identity, "cloud_directory_identity_changed")
        for path, identity in self.identities.items():
            require(file_identity(path) == identity, "cloud_owned_file_identity_changed")
            if path in self.immutable_files:
                require(retained._diagnostic_file_identity(path.stat(follow_symlinks=False)) == self.immutable_files[path],
                        "cloud_owned_file_content_changed")

    def remaining(self, maximum):
        finish = self.deadline if self.cleaning else self.deadline - self.limits["cleanup_seconds"]
        require(finish > self.clock(), "cloud_deadline_exhausted")
        return min(maximum, finish - self.clock())

    def child_event(self, event, process):
        if event == "started":
            require(len(self.active_children) < 2, "cloud_child_count_bound")
            self.active_children.add(process.pid)
        elif event == "finished":
            self.active_children.discard(process.pid)

    def check_work(self, *, observe=True):
        self.remaining(1)
        self.check_paths()
        if not self.cleaning:
            # This observes our local staging directory, never daemon backing storage.
            available = os.statvfs(self.directory)
            require(available.f_bavail * available.f_frsize >= self.limits["disk_reserve_bytes"]
                    and available.f_favail >= self.limits["inode_reserve"],
                    "cloud_private_space_or_inode_reserve_breached")
        if not self.cleaning and not self.observing and observe and self.probe_id is not None and self.clock() >= self.next_observation:
            self.next_observation = self.clock() + 1
            self.observe_volume()

    def command(self, argv, **kwargs):
        # All commands originate in fixed builders/retained SQL helpers, never JSON.
        require(type(argv) in (list, tuple) and argv and argv[0] == "docker", "cloud_command_scope_rejected")
        tail = list(argv[1:])
        if tail[:2] == ["--host", "unix:///var/run/docker.sock"]:
            tail = tail[2:]
        require(tail and tail[0] in {"info", "version", "image", "volume", "container", "inspect", "create", "start", "exec", "rm"},
                "cloud_command_scope_rejected")
        require(not any(v in tail for v in ("--privileged", "--pid=host", "--network=host", "--volumes-from", "--cap-add")),
                "cloud_command_scope_rejected")
        timeout = self.remaining(kwargs.get("timeout", 10))
        command = ["docker", "--config", str(self.config), "--host", "unix:///var/run/docker.sock", *tail]
        monitor = kwargs.pop("cloud_monitor", True)
        stdin_fd = kwargs.pop("stdin_fd", None)
        if self.runner is not None:
            self.check_work(observe=monitor)
            try:
                result = self.runner(command, capture_output=True, text=True, timeout=timeout, stdin=stdin_fd,
                                     env={"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C"})
            except subprocess.TimeoutExpired:
                raise retained.RestoreFailure("command_timed_out") from None
            require(len((result.stdout or "").encode()) < 65536 and len((result.stderr or "").encode()) < 65536,
                    "cloud_client_output_limit")
            self.check_work(observe=monitor)
            return result

        return retained._diagnostic_run(command, private_dir=self.directory,
            check_capacity=lambda: self.check_work(observe=monitor), client_limits=lambda: client_limits(timeout), stdin_fd=stdin_fd,
            child_observer=self.child_event, terminate_descendants=True, timeout=timeout,
            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"})

    def docker(self, *args, monitor=True, seconds=10):
        result = self.command(["docker", *args], timeout=seconds, cloud_monitor=monitor)
        require(result.returncode == 0, "cloud_docker_operation_failed")
        return result.stdout

    def verify_container(self, info, kind, image_id, memory, pids):
        from scripts.real_auth_stack import LABEL

        host, config = info.get("HostConfig", {}), info.get("Config", {})
        require(retained.CONTAINER_ID_RE.fullmatch(str(info.get("Id", "")))
                and info.get("Name") == "/" + self.names[kind] and info.get("Image") == image_id
                and config.get("Labels", {}).get(LABEL) == self.run_id
                and config.get("Labels", {}).get("com.costflow.restore.request_sha256") == self.limits["request_sha256"]
                and config.get("User") == "105:106" and host.get("NetworkMode") == "none"
                and host.get("ReadonlyRootfs") is True and host.get("Privileged") is False
                and host.get("Memory") == host.get("MemorySwap") == memory
                and host.get("NanoCpus") == (250000000 if kind == "probe" else 1000000000)
                and host.get("PidsLimit") == pids and host.get("CapDrop") == ["ALL"]
                and "no-new-privileges:true" in host.get("SecurityOpt", [])
                and not host.get("CapAdd") and not host.get("Devices") and not host.get("DeviceRequests")
                and not host.get("VolumesFrom") and not host.get("PortBindings")
                and all(host.get(k) in ("", "private") for k in ("PidMode", "IpcMode", "UTSMode", "UsernsMode"))
                and host.get("CgroupnsMode") == "private" and host.get("RestartPolicy", {}).get("Name") == "no",
                "cloud_container_isolation_rejected")
        volumes = [m for m in info.get("Mounts", []) if m.get("Type") == "volume"]
        require(len(volumes) == 1 and volumes[0].get("Name") == self.volume and volumes[0].get("RW") is True
                and volumes[0].get("Destination") == self._volume_destination(kind),
                "cloud_volume_mount_rejected")
        binds = [m for m in info.get("Mounts", []) if m.get("Type") == "bind"]
        require(not binds, "cloud_unexpected_bind_rejected")
        require(all(m.get("Type") in ("volume", "bind", "tmpfs") for m in info.get("Mounts", [])), "cloud_mount_type_rejected")
        expected = self.expected_config[kind]
        require(config.get("Entrypoint") == expected["entrypoint"] and config.get("Cmd") == expected["cmd"]
                and (host.get("Tmpfs") or {}) == expected["tmpfs"]
                and host.get("LogConfig", {}).get("Type") == "none"
                and not any(v is not None for v in (info.get("NetworkSettings", {}).get("Ports") or {}).values()),
                "cloud_intrinsic_expiry_or_runtime_rejected")
        if kind == "pg":
            require(config.get("Env", []).count("PGDATA=/var/lib/postgresql/data") == 1,
                    "cloud_pgdata_binding_rejected")

    def create_container(self, kind, image, image_id, *, startup=None):
        from scripts.real_auth_stack import LABEL

        memory = 64 * MIB if kind == "probe" else self.limits["pg_memory_bytes"]
        pids = 16 if kind == "probe" else self.limits["pids"]
        name = self.names[kind]
        # Register generated name before create; cleanup still verifies returned ID and labels.
        require(self.owner.inspect("container", name, absent_ok=True) is None, "cloud_existing_container_refused")
        self._register_image_expectation(kind, name, image_id)
        self.owner.containers.append((name, image_id))
        args = ["create", "--pull=never", *self._create_image_options(kind), "--name", name, "--label", LABEL + "=" + self.run_id,
                "--label", "com.costflow.restore.request_sha256=" + self.limits["request_sha256"],
                "--network", "none", "--cgroupns", "private", "--ipc", "private", "--read-only", "--restart", "no",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--user", "105:106",
                "--memory", str(memory), "--memory-swap", str(memory), "--pids-limit", str(pids),
                "--cpus", "0.25" if kind == "probe" else "1", "--log-driver", "none"]
        if kind == "probe":
            args += ["--mount", "type=volume,source=" + self.volume + ",target=/work,volume-nocopy",
                     "--entrypoint", "/bin/busybox", image, "timeout", "-s", "TERM", "-k", "5",
                     str(math.ceil(self.remaining(TOTAL_SECONDS))), "/bin/busybox", "sleep", str(TOTAL_SECONDS)]
        else:
            startup, extra_tmpfs = self._pg_runtime(startup)
            # The private default is unchanged; public layout overrides only this fixed destination.
            args += ["--mount", "type=volume,source=" + self.volume + ",target=" + self._volume_destination(kind),
                     "--env-file", str(self.directory / "postgres.env"),
                     "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16m,uid=105,gid=106,mode=0700",
                     "--tmpfs", "/run:rw,nosuid,nodev,size=16m,uid=105,gid=106,mode=0700",
                     *[item for target, options in extra_tmpfs.items() for item in ("--tmpfs", target + ":" + options)],
                     "--entrypoint", "/usr/bin/timeout", image, "--signal=TERM", "--kill-after=5s",
                     str(math.ceil(self.remaining(TOTAL_SECONDS))) + "s", *startup]
        self.expected_config[kind] = {
            "entrypoint": [args[args.index("--entrypoint") + 1]],
            "cmd": args[args.index(image) + 1:],
            "tmpfs": dict(args[i + 1].split(":", 1) for i, arg in enumerate(args) if arg == "--tmpfs")}
        cid = self.docker(*args, monitor=False).strip()
        require(retained.CONTAINER_ID_RE.fullmatch(cid), "cloud_created_container_id_rejected")
        self.verify_container(self.owner.inspect("container", cid), kind, image_id, memory, pids)
        self.owner.cloud_container_ids[name] = cid
        return cid

    def _pg_runtime(self, startup):
        return startup, {}

    def _volume_destination(self, kind):
        return "/work" if kind == "probe" else "/var/lib/postgresql/data"

    def _create_image_options(self, kind):
        return []

    def _register_image_expectation(self, kind, name, image_id):
        pass

    def observe_volume(self, *, require_empty=False):
        self.observing = True
        try:
            return self._observe_volume(require_empty=require_empty)
        finally:
            self.observing = False

    def _observe_volume(self, *, require_empty=False):
        self.owner.require_owned_volume(self.owner.inspect("volume", self.volume), self.owner.owned_volumes[0])
        info = self.owner.inspect("container", self.probe_id)
        self.verify_container(info, "probe", self.request["probe_image_id"], 64 * MIB, 16)
        require(info.get("State", {}).get("Running") is True, "cloud_probe_not_running")
        raw = self.docker("exec", self.probe_id, "sh", "-c", VOLUME_PROBE, monitor=False)
        try:
            lines = raw.strip().splitlines()
            require(len(lines) == 4, "cloud_volume_observation_rejected")
            space, inodes = lines[0].split(), lines[1].split()
            used = lines[2].split()
            require(len(space) == len(inodes) == 6 and len(used) == 2
                    and space[-1] in ("/", "/work") and inodes[-1] in ("/", "/work") and used[-1] == "/work"
                    and all(v.isdecimal() for v in (space[3], inodes[3], used[0], lines[3])),
                    "cloud_volume_observation_rejected")
            available, inode_free, pgdata, count = int(space[3]) * 1024, int(inodes[3]), int(used[0]) * 1024, int(lines[3])
        except (ValueError, TypeError, IndexError):
            raise retained.RestoreFailure("cloud_volume_observation_rejected") from None
        if require_empty:
            self.owner.mark_owned_volume_empty(self.volume, mounted_name=self.volume, empty_entry_count=count)
        require(available >= self.limits["disk_reserve_bytes"] and inode_free >= self.limits["inode_reserve"]
                and pgdata <= self.limits["pgdata_bytes"], "cloud_volume_reserve_or_budget_breached")
        return {"available_bytes": available, "available_inodes": inode_free, "owned_pgdata_bytes": pgdata}

    def hash_fd(self, fd):
        os.lseek(fd, 0, os.SEEK_SET)
        digest = hashlib.sha256()
        while chunk := os.read(fd, MIB):
            self.check_work()
            digest.update(chunk)
        os.lseek(fd, 0, os.SEEK_SET)
        return digest.hexdigest()

    def cleanup(self):
        self.cleaning = True
        result = {"complete": True, "errors": [], "resources": {}}
        if self.owner is not None:
            self.owner.cleanup_mode = True
            result = self.owner.cleanup()
        if self.active_children:
            result["complete"] = False
            result["errors"].append("cloud_owned_process_cleanup_unverified")
        if result["complete"] and self.directory_identity is not None:
            try:
                require(private_directory(self.run_root) == self.root_identity
                        and private_directory(self.directory) == self.directory_identity, "cloud_directory_identity_changed")
                for path in reversed(self.files):
                    require(file_identity(path) == self.identities[path], "cloud_cleanup_file_identity_changed")
                    path.unlink()
                if self.config_identity is not None:
                    require(private_directory(self.config) == self.config_identity, "cloud_directory_identity_changed")
                    self.config.rmdir()
                self.directory.rmdir()  # Unknown files cause failure; never recursive deletion.
            except (OSError, retained.RestoreFailure):
                result["complete"] = False
                result["errors"].append("cloud_private_file_cleanup_failed")
        result["controller_loss_cleanup_guaranteed"] = False
        result["soft_disk_budget_overshoot_possible"] = True
        return result


class CloudDockerRun(_CloudOwnedRun):
    """Private input route: admission always precedes paths or owned resources."""

    def __init__(self, request, limits, *, admission=None, runner=None, clock=time.monotonic):
        require(limits == admit(request, admission), "cloud_runtime_policy_binding_rejected")
        self.owner, self.active_children, self.directory_identity = None, set(), None
        self.source_dir = INPUT_ROOT / limits["request_sha256"]
        private_directory(INPUT_ROOT)
        private_directory(self.source_dir)
        self._init_owned(request, limits, runner=runner, clock=clock)

    def decode(self):
        source_path = self.source_dir / "source.dump.zst"
        identity = file_identity(source_path)
        source_fd = os.open(source_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        binary_fd = output_fd = None
        try:
            source_info = os.fstat(source_fd)
            require((source_info.st_dev, source_info.st_ino, source_info.st_uid) == identity
                    and source_info.st_size == self.request["resource"]["source_bytes"]
                    and self.hash_fd(source_fd) == self.request["source_sha256"], "cloud_source_binding_rejected")
            before = retained._diagnostic_file_identity(source_info)
            binary_fd = os.open("/usr/bin/zstd", os.O_RDONLY | os.O_NOFOLLOW)
            binary_info = os.fstat(binary_fd)
            require(stat.S_ISREG(binary_info.st_mode) and binary_info.st_uid == 0 and not binary_info.st_mode & 0o022
                    and binary_info.st_size <= 16 * MIB and self.hash_fd(binary_fd) == self.request["decoder_sha256"],
                    "cloud_decoder_binding_rejected")
            space = os.statvfs(self.directory)
            require(space.f_bavail * space.f_frsize >= self.limits["disk_reserve_bytes"] + self.limits["decode_bytes"],
                    "cloud_private_decode_headroom_insufficient")
            path = self.directory / "decoded.dump"
            output_fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            self.files.append(path)
            self.identities[path] = file_identity(path)
            retained._bounded_decode(source_fd, output_fd, binary_fd=binary_fd,
                maximum_bytes=self.limits["decode_bytes"], timeout=math.ceil(self.remaining(self.limits["decode_seconds"])),
                check_capacity=self.check_work, child_observer=self.child_event, terminate_descendants=True)
            require(before == retained._diagnostic_file_identity(os.fstat(source_fd))
                    and file_identity(source_path) == identity
                    and os.fstat(output_fd).st_size == self.limits["decoded_bytes"]
                    and self.hash_fd(output_fd) == self.request["decoded_sha256"]
                    and os.read(output_fd, 5) == b"PGDMP", "cloud_decoded_binding_rejected")
            self.immutable_files[path] = retained._diagnostic_file_identity(path.stat(follow_symlinks=False))
        finally:
            for fd in (source_fd, binary_fd, output_fd):
                if fd is not None:
                    os.close(fd)


def execute(request, admission=None, *, apply=False, runner=None):
    result = {"schema": "costflow.cloud_disk_restore_result.v1", "status": "blocked", "ready": False,
              "execution_supported": False, "restore_admitted": False, "execution_performed": False,
              "complete_recovery_qualified": False, "application_restore_qualified": False,
              "aggregate_disk_hard_quota": False, "controller_loss_cleanup_guaranteed": False,
              "soft_disk_budget_overshoot_possible": True, "cleanup": {"complete": True, "errors": []}}
    run = None
    try:
        limits = admit(request, admission) if apply else policy(request)
        result["policy"] = limits
        if not apply:
            result["status"] = "planned_not_admitted"
            return result
        if runner is None:
            controller_limits()
        run = CloudDockerRun.__new__(CloudDockerRun)
        CloudDockerRun.__init__(run, request, limits, admission=admission, runner=runner, clock=time.monotonic)
        # No credential helper: every command uses the new private empty Docker config.
        for image, key in ((retained.SUPABASE_DIAGNOSTIC_IMAGE, "image_id"), (PROBE_IMAGE, "probe_image_id")):
            image_id, _ = retained._image_provenance(runner=run.command, image=image, timeout=run.remaining(10))
            require(image_id == request[key], "cloud_cached_image_binding_rejected")
        raw = run.docker("image", "inspect", "--format", "{{json .Config}}", retained.SUPABASE_DIAGNOSTIC_IMAGE)
        config = json.loads(raw)
        startup = (config.get("Entrypoint") or []) + (config.get("Cmd") or [])
        require(retained._diagnostic_startup_digest(startup) == request["image_startup_sha256"], "cloud_startup_binding_rejected")
        run.volume = run.owner.create_owned_volume()
        run.probe_id = run.create_container("probe", PROBE_IMAGE, request["probe_image_id"])
        run.docker("start", run.probe_id, monitor=False)
        run.observe_volume(require_empty=True)
        run.decode()
        # Ephemeral local target password is generated only after pinned admission.
        password = retained._default_secret()
        run.write_file(run.directory / "postgres.env", (
            "POSTGRES_USER=supabase_admin\nPOSTGRES_DB=postgres\nPGDATA=/var/lib/postgresql/data\n"
            + "POSTGRES_PASSWORD=" + password + "\nPGPASSWORD=" + password + "\n").encode())
        run.pg_id = run.create_container("pg", retained.SUPABASE_DIAGNOSTIC_IMAGE, request["image_id"], startup=startup)
        run.observe_volume(require_empty=True)
        run.docker("start", run.pg_id)
        result["execution_performed"] = True
        ready_deadline = min(run.clock() + 120, run.deadline - CLEANUP_SECONDS)
        while True:
            probe = run.command(["docker", "exec", run.pg_id, "pg_isready", "-U", "supabase_admin", "-t", "1"], timeout=5)
            if probe.returncode == 0:
                break
            require(run.clock() < ready_deadline, "cloud_postgres_ready_timeout")
            time.sleep(0.2)
        retained._create_restore_database(runner=run.command, container_id=run.pg_id,
            database="costflow_restore", timeout=run.remaining(30))
        path = run.directory / "decoded.dump"
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as archive:
            require(retained._diagnostic_file_identity(os.fstat(archive.fileno())) == run.immutable_files[path],
                    "cloud_restore_source_changed")
            restored = retained._restore_dump(runner=lambda argv, **kw: run.command(argv, stdin_fd=archive.fileno(), **kw),
                container_id=run.pg_id, database="costflow_restore", no_owner=False, no_acl=False, schemas=(),
                timeout=run.remaining(1200), stdin_archive=True)
            require(restored.returncode == 0 and archive.tell() == limits["decoded_bytes"], "cloud_restore_failed_or_input_incomplete")
        metadata = retained._read_metadata(runner=run.command, container_id=run.pg_id,
                                          database="costflow_restore", timeout=run.remaining(30))
        result["readback"] = {k: metadata.get(k) for k in ("server_version", "schema_count", "table_count", "extension_count")}
        result["status"] = "bounded_restore_readback_completed_not_qualified"
    except (retained.RestoreFailure, OSError, ValueError, TypeError, KeyError) as error:
        result["error_code"] = error.error_code if isinstance(error, retained.RestoreFailure) else "cloud_operation_failed"
    except Exception:
        result["error_code"] = "cloud_operation_failed"
    finally:
        if run is not None:
            try:
                result["cleanup"] = run.cleanup()
            except Exception:
                result["cleanup"] = {"complete": False, "errors": ["cloud_owned_cleanup_unverified"]}
            if not result["cleanup"]["complete"]:
                result["status"] = "blocked"
                result["error_code"] = "cloud_owned_cleanup_unverified"
    return result


def entry(argv, *, stdout, runner=None):
    parser = argparse.ArgumentParser(description="Closed cloud disk preparation; execution is unqualified")
    parser.add_argument("--request-sha256", required=True)
    parser.add_argument("--admission-sha256")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.apply:
            require(type(ACCEPTED_ADMISSION_SHA256) is str and args.admission_sha256 == ACCEPTED_ADMISSION_SHA256,
                    "cloud_execution_not_qualified")
        require(SHA.fullmatch(args.request_sha256), "cloud_request_identity_rejected")
        private_directory(INPUT_ROOT)
        directory = INPUT_ROOT / args.request_sha256
        private_directory(directory)
        request = retained._diagnostic_record(directory / "request.json", args.request_sha256)
        admission = retained._diagnostic_record(directory / "admission.json", args.admission_sha256) if args.apply else None
        result = execute(request, admission, apply=args.apply, runner=runner)
    except (retained.RestoreFailure, OSError, ValueError, TypeError):
        result = {"status": "blocked", "error_code": "cloud_input_or_admission_rejected",
                  "ready": False, "execution_supported": False, "execution_performed": False}
    stdout.write(json.dumps(result, sort_keys=True) + "\n")
    return 0 if result["status"] in ("planned_not_admitted", "bounded_restore_readback_completed_not_qualified") else 2
