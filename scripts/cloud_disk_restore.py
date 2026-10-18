"""Explicit, unqualified cloud Docker adapter for one private local dump.

This is wiring over the retained bounded decoder/client and OwnedStack cleanup.
The admission pin is intentionally absent. Neither request booleans, --apply,
nor a successful worksheet can create real execution qualification.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import re
import signal
import stat
import subprocess
import threading
import time
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from scripts import cloud_cluster_script as cluster
from scripts import phase9_local_dump_restore as retained
from scripts import real_auth_stack as stack
from scripts.real_auth_rehearsal import RehearsalBlocked

INPUT_ROOT = Path("/workspace/CostFlow-Recovery-cloud-inputs")
RUN_ROOT = Path("/workspace/CostFlow-Recovery-cloud-runs")
ACCEPTED_ADMISSION_SHA256 = None  # Set only after independent real qualification and authorization.
PROBE_IMAGE = "busybox@sha256:dc88b80842580654294472735332ec7c7789a4010ec9a68b69f9b88c19abede6"
TOTAL_SECONDS = 1800
CLEANUP_SECONDS = 90
PG_RUN_PARENT = Path("/var/tmp")
INODE_RESERVE = 10000
MIB = 1024**2
CLIENT_AS_BYTES = 2048 * MIB
SHA = re.compile(r"[0-9a-f]{64}")
REQUEST_KEYS = {"schema", "resource", "source_sha256", "decoded_sha256", "decoder_sha256",
                "image_id", "probe_image_id", "image_startup_sha256", "runtime_startup_sha256"}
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
    is_cluster = type(request) is dict and request.get("schema") == "costflow.cloud_disk_restore_request.v3"
    require(type(request) is dict and set(request) == REQUEST_KEYS | ({"cluster"} if is_cluster else set())
            and request["schema"] == ("costflow.cloud_disk_restore_request.v3" if is_cluster else "costflow.cloud_disk_restore_request.v2"), "cloud_request_rejected")
    if is_cluster:
        cluster.validate(request["cluster"], request["decoded_sha256"])
    for key in ("source_sha256", "decoded_sha256", "decoder_sha256", "image_startup_sha256", "runtime_startup_sha256"):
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
            and admission["schema"] == ("costflow.cloud_disk_restore_admission.v3" if request.get("schema") == "costflow.cloud_disk_restore_request.v3" else "costflow.cloud_disk_restore_admission.v2")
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
    require(request["image_startup_sha256"] == retained._diagnostic_startup_digest(IMAGE_STARTUP),
            "cloud_startup_binding_rejected")
    options = request.get("cluster")
    require(request["runtime_startup_sha256"] == _runtime_identity(
        profile="pristine" if options else "vendor", bootstrap_role=options["bootstrap_role"] if options else None,
        bootstrap_locale=cluster.target_locale(options) if options else "C.UTF-8")["startup_sha256"],
            "cloud_runtime_startup_binding_rejected")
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


PG_CONFIG_DIGEST = "sha256:8613ba8eab946dff6674a2db6aab75b80aa101da39035fe20f62b0c7591ab35d"


IMAGE_STARTUP = ["docker-entrypoint.sh", "postgres", "-D", "/etc/postgresql"]


CUSTOM_TMPFS = "rw,nosuid,nodev,noexec,size=16m,uid=105,gid=106,mode=0700"


LAYOUT_PROBE = ('set -eu; test "$(id -u):$(id -g)" = 105:106; '
    "stat -c '%u:%g:%a' /work; "
    'if test -d /work && test ! -L /work; then echo directory; else echo rejected; fi; '
    'if test -w /work && test -x /work; then echo writable; else echo rejected; fi; '
    'if test ! -e /work/data && test ! -L /work/data; then echo absent; else echo present; fi')


LAYOUT_GUARD = '''fixture_layout_blocked() { printf '%s\\n' fixture_layout_guard_rejected >&2; exit 1; }
test "${PGDATA:-}" = /var/lib/postgresql/data || fixture_layout_blocked
test -d /var/lib/postgresql && test ! -L /var/lib/postgresql || fixture_layout_blocked
test "$(stat -c '%u:%g:%a' /var/lib/postgresql)" = 105:106:755 || fixture_layout_blocked
test -w /var/lib/postgresql && test -x /var/lib/postgresql || fixture_layout_blocked
test ! -e /var/lib/postgresql/data && test ! -L /var/lib/postgresql/data || fixture_layout_blocked
test "$(find /var/lib/postgresql -mindepth 1 -maxdepth 1 | wc -l)" -eq 0 || fixture_layout_blocked
'''


METADATA = "deployment/server-reference/vendor/cloud-fixture-image-metadata/"


OLD_METADATA = "docs/rehearsal/same-host-recovery-ci-proposal-20261003/"


IMAGE_RECORDS = {
    "pg": (retained.SUPABASE_DIAGNOSTIC_IMAGE,
        (METADATA + "postgres-index.json", "af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b", 1609),
        (OLD_METADATA + "linux-amd64.manifest.json", "caae3d066f437332d593011e3e7ecf78ab005ce9b89378efd53f97f0410563ad", 9392),
        (OLD_METADATA + "linux-amd64.config.json", PG_CONFIG_DIGEST[7:], 20164)),
    "probe": (PROBE_IMAGE,
        (METADATA + "busybox-manifest.json", "dc88b80842580654294472735332ec7c7789a4010ec9a68b69f9b88c19abede6", 608),
        (METADATA + "busybox-manifest.json", "dc88b80842580654294472735332ec7c7789a4010ec9a68b69f9b88c19abede6", 608),
        (METADATA + "busybox-config.json", "4b3c3c5fa628f793b84f999b8be30200339beb0a017e8546983af9766480029a", 462)),
}


IMAGE_FORMAT = ('{"Id":{{json .Id}},"RepoDigests":{{json .RepoDigests}},'
    '"Os":{{json .Os}},"Architecture":{{json .Architecture}},"RootFS":{{json .RootFS}},'
    '"Config":{"Entrypoint":{{json (index .Config "Entrypoint")}},"Cmd":{{json .Config.Cmd}},'
    '"Volumes":{{json (index .Config "Volumes")}}}}')


STORE_FORMAT = ('{"Driver":{{json .Driver}},"DriverStatus":{{json .DriverStatus}},'
                '"OSType":{{json .OSType}},"Architecture":{{json .Architecture}}}')


API_FORMAT = '{"Client":{{json .Client.APIVersion}},"Server":{{json .Server.APIVersion}}}'


# Fixed finite projection retains every identity, isolation and cleanup input.
CONTAINER_FORMAT = (
    '{"Id":{{json .Id}},"Name":{{json .Name}},"Image":{{json .Image}},"Platform":{{json .Platform}},'
    '"ImageManifestDescriptor":{{json (index . "ImageManifestDescriptor")}},'
    '"Config":{"Image":{{json .Config.Image}},"Labels":{{json .Config.Labels}},'
    '"User":{{json .Config.User}},"Entrypoint":{{json (index .Config "Entrypoint")}},'
    '"Cmd":{{json .Config.Cmd}},"Env":{{json .Config.Env}}},'
    '"HostConfig":{' + ','.join(
        '"' + key + '":{{json .HostConfig.' + key + '}}' for key in (
            "NetworkMode", "ReadonlyRootfs", "Privileged", "Memory", "MemorySwap", "NanoCpus", "PidsLimit",
            "CapDrop", "SecurityOpt", "PidMode", "IpcMode", "UTSMode", "UsernsMode", "CgroupnsMode")) + ','
    '"RestartPolicy":{"Name":{{json .HostConfig.RestartPolicy.Name}}},'
    '"LogConfig":{"Type":{{json .HostConfig.LogConfig.Type}}},' + ','.join(
        '"' + key + '":{{json (index .HostConfig "' + key + '")}}' for key in (
            "CapAdd", "Devices", "DeviceRequests", "VolumesFrom", "PortBindings", "Tmpfs")) + '},'
    '"Mounts":[{{range $i, $m := .Mounts}}{{if $i}},{{end}}'
    '{"Type":{{json $m.Type}},"Name":{{json (index $m "Name")}},'
    '"RW":{{json $m.RW}},"Destination":{{json $m.Destination}}}{{end}}],'
    '"NetworkSettings":{"Ports":{{json (index .NetworkSettings "Ports")}}},'
    '"State":{"Running":{{json .State.Running}},"Status":{{json .State.Status}},'
    '"ExitCode":{{json .State.ExitCode}},"OOMKilled":{{json .State.OOMKilled}}}}')


def _error_record(error, stage):
    code = (error.error_code if isinstance(error, retained.RestoreFailure) else
            "fixture_backend_blocked" if isinstance(error, RehearsalBlocked) else "fixture_operation_failed")
    record = {"stage": stage, "code": code}
    # Explicit fixed classifications only; never arbitrary exception/provider text.
    if isinstance(error, RehearsalBlocked) and str(error) in {
        "docker:command_failed", "docker:command_rejected", "docker:invalid_inspection",
        "image:container_shape_rejected", "image:container_binding_rejected",
        "image:descriptor_rejected", "cleanup:container_ownership", "cleanup:cloud_container_binding",
        "cleanup:container_id", "cleanup:startup_observer_ownership", "cleanup:startup_observer_remains",
        "cleanup:typed_image_binding_missing", "volume:unexpected_contents_retained",
        "runtime:interrupted",
    }:
        record["reason"] = str(error)
    return record


class _FixedPGOwner(stack.OwnedStack):
    def docker(self, *args, absent_ok=False):
        if args[:3] == ("rm", "--force", "--volumes"):
            info = self.inspect("container", args[-1])
            name = info.get("Name", "").removeprefix("/")
            labels = info.get("Config", {}).get("Labels", {})
            require(info.get("Id") == args[-1] and info.get("Name") == "/" + name
                and name in self.public_mounts and labels.get(stack.LABEL) == self.run_id
                and labels.get("com.costflow.restore.request_sha256") == self.named_volume_request_sha256,
                "fixture_cleanup_container_binding_rejected")
            stack.require_cloud_image_binding(info, self.cloud_image_expectations.get(name))
            expected = self.public_mounts[name]
            mounts = info.get("Mounts")
            require(info.get("Id") == args[-1] and expected is not None and type(mounts) is list
                and all(type(m) is dict and m.get("Type") in {"volume", "tmpfs"} for m in mounts),
                "fixture_cleanup_mount_binding_rejected")
            volumes = [m for m in mounts if m["Type"] == "volume"]
            require(len(volumes) == 1 and volumes[0].get("Name") == expected["volume"]
                and volumes[0].get("Destination") == expected["destination"] and volumes[0].get("RW") is True,
                "fixture_cleanup_mount_binding_rejected")
        return super().docker(*args, absent_ok=absent_ok)

    def stop_startup_observer(self, process, created):
        super().stop_startup_observer(process, created)
        self.observer_finished(process)

    def inspect(self, kind, name, *, absent_ok=False):
        if kind != "container":
            return super().inspect(kind, name, absent_ok=absent_ok)
        raw = self.docker("container", "inspect", "--format", CONTAINER_FORMAT, name, absent_ok=absent_ok)
        if raw is None:
            return None
        try:
            value = json.loads(raw)
            require(type(value) is dict, "fixture_container_projection_rejected")
            return value
        except (ValueError, TypeError):
            raise retained.RestoreFailure("fixture_container_projection_rejected") from None


def _startup_excerpt(raw, *, redactions, truncated):
    if type(raw) is tuple:
        parts = [_startup_excerpt(stream, redactions=redactions, truncated=truncated) for stream in raw]
        value = "\n".join(name + ":\n" + part["excerpt"] for name, part in zip(("stdout", "stderr"), parts, strict=True)
                          if part["excerpt"])
        return {"excerpt": value[:4096], "excerpt_truncated": len(value) > 4096 or any(p["excerpt_truncated"] for p in parts)}
    # Redact the full bounded buffer BEFORE selecting or truncating its excerpt.
    value = bytes(raw).decode("utf-8", errors="replace")
    value = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value)
    if truncated:
        value = re.sub(r"\x1b(?:\[[0-?]*[ -/]*)?$", "", value)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    for private in sorted(set(redactions), key=len, reverse=True):
        require(type(private) is str and len(private) >= 8, "fixture_startup_redaction_rejected")
        value = value.replace(private, "<redacted>")
        if truncated:
            for size in range(min(len(private) - 1, len(value)), 0, -1):
                if value.endswith(private[:size]):
                    value = value[:-size] + "<redacted>"
                    break
    value = re.sub(r"[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}", "<redacted-jwt>", value)
    value = re.sub(r"(?i)\b[a-z][a-z0-9+.-]{1,20}://[^\s<>\"']+", "<redacted-uri>", value)
    value = re.sub(r"(?im)\b(password|passwd|secret|token|apikey|api_key|authorization)\b"
                   r"[\"']?\s*[:=]\s*(?:\"[^\"\n]*(?:\"|$)|'[^'\n]*(?:'|$)|[^\s,;]+)", r"\1=<redacted>", value)
    value = re.sub(r"/[^\s<>\"'(){}\[\],;]+", "<redacted-path>", value)
    value = "".join(c if c in "\n\t" or 32 <= ord(c) <= 126 else "?" for c in value)
    return {"excerpt": value[:4096], "excerpt_truncated": truncated or len(value) > 4096}


class _StartupObserver:
    """Drain attach pipes concurrently with readiness; only the owned CLI is killed."""

    def __init__(self, run, password):
        self.run, self.record, self.error = run, None, None
        self.process = self.created = self.thread = None
        self.thread_started = False
        self.stop_requested = threading.Event()
        run.check_work()
        state = run.checked_pg_state()  # Validate fixed ID and every existing isolation guard before attach.
        require(state["status"] == "created" and not state["running"], "fixture_postgres_already_started")
        require(len(run.active_children) < 2, "cloud_child_count_bound")
        command = ["docker", "--config", str(run.config), "--host", "unix:///var/run/docker.sock",
                   "start", "--attach", run.pg_id]
        self.redactions = (password, run.run_id, str(run.run_root), str(run.directory), str(run.config))
        self.seconds = min(stack.STARTUP_SECONDS, run.remaining(stack.STARTUP_SECONDS))
        run.startup_observer = self  # Publish before Popen or pending cancellation can unwind.
        def limits():
            stack.clear_child_signals()
            client_limits(stack.STARTUP_SECONDS)
        with stack.deferred_signals():
            run.postgres_start_attempted = True
            self.process = retained.subprocess.Popen(command,
                env=stack.clean_env() | {"COSTFLOW_AUTH_RUN_ID": run.run_id}, stdin=retained.subprocess.DEVNULL,
                stdout=retained.subprocess.PIPE, stderr=retained.subprocess.PIPE,
                start_new_session=True, cwd=retained.ROOT, preexec_fn=limits)
            run.postgres_start_dispatched = True
            run.owner.startup_observers.append((self.process, None))
            run.child_event("started", self.process)
            try:
                created = stack.psutil.Process(self.process.pid).create_time()
            except stack.psutil.NoSuchProcess:
                created = None
            run.owner.startup_observers[-1] = (self.process, created)
            self.created = created
        try:
            with stack.deferred_signals():
                self.thread = threading.Thread(target=self._collect, name="costflow-public-startup", daemon=True)
                self.thread.start()
                self.thread_started = True
        except (OSError, RuntimeError):
            # The CLI is already registered; owned cleanup still reaps it.
            self.error = {"stage": "startup_observer", "code": "fixture_startup_observer_start_failed"}
            raise retained.RestoreFailure("fixture_startup_observer_start_failed") from None

    def _stop(self):
        self.run.owner.stop_startup_observer(self.process, self.created)
        self.run.child_event("finished", self.process)

    def _collect(self):
        try:
            self.record = stack.collect_startup(self.process, stop=self._stop, redactions=self.redactions,
                maximum_seconds=self.seconds, stop_requested=self.stop_requested, summarize=_startup_excerpt)
            self.record.update(service="postgres", container_id=self.run.pg_id)
        except Exception as error:
            self.record = getattr(error, "costflow_startup_summary", None)
            self.error = _error_record(error, "startup_observer")

    def finish(self):
        self.stop_requested.set()
        if not self.thread_started:
            if self.process is not None:
                self._stop()
            self.record = {"service": "postgres", "container_id": self.run.pg_id,
                "captured_bytes": 0, "capture_limit": "collector_not_started", "excerpt": "",
                "excerpt_truncated": True, "observer_returncode": None if self.process is None else self.process.returncode}
            return self.record
        self.thread.join(timeout=6)  # Collector polls at 0.1s; existing precise kill/wait is bounded at 5s.
        require(not self.thread.is_alive(), "fixture_startup_observer_join_failed")
        require(self.error is None and self.record is not None, "fixture_startup_observer_failed")
        return self.record


def _public_json(record):
    relative, digest, size = record
    path = retained.ROOT / relative
    require(path.resolve() == path, "fixture_image_metadata_rejected")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_size == size <= 65536,
                      "fixture_image_metadata_rejected")
        raw = os.read(fd, size + 1)
        require(len(raw) == size and hashlib.sha256(raw).hexdigest() == digest
            and retained._diagnostic_file_identity(before) == retained._diagnostic_file_identity(os.fstat(fd)),
            "fixture_image_metadata_rejected")
        return json.loads(raw)
    finally:
        os.close(fd)


def _image_definitions():
    definitions = {}
    for kind, (reference, root_record, leaf_record, config_record) in IMAGE_RECORDS.items():
        root, leaf, config = (_public_json(r) for r in (root_record, leaf_record, config_record))
        target = dict(digest="sha256:" + root_record[1], size=root_record[2], mediaType=root["mediaType"])
        manifest = dict(digest="sha256:" + leaf_record[1], size=leaf_record[2], mediaType=leaf["mediaType"])
        require(reference.split("@", 1)[1] == target["digest"] and root["schemaVersion"] == leaf["schemaVersion"] == 2,
                      "fixture_image_metadata_chain_rejected")
        if kind == "pg":
            selected = [r for r in root["manifests"] if r.get("platform") == {"os": "linux", "architecture": "amd64"}]
            require(len(selected) == 1 and all(selected[0].get(k) == v for k, v in manifest.items()),
                          "fixture_image_metadata_chain_rejected")
        else:
            require(target == manifest, "fixture_image_metadata_chain_rejected")
        require(leaf["config"] == dict(digest="sha256:" + config_record[1], size=config_record[2],
                mediaType="application/vnd.oci.image.config.v1+json")
            and config["os"] == "linux" and config["architecture"] == "amd64"
            and config["rootfs"]["type"] == "layers"
            and len(config["rootfs"]["diff_ids"]) == len(leaf["layers"])
            and all(type(d) is str and retained.IMAGE_ID_RE.fullmatch(d) for d in config["rootfs"]["diff_ids"]),
            "fixture_image_metadata_chain_rejected")
        cfg = config["config"]
        definitions[kind] = dict(reference=reference, target=target, manifest=manifest,
            config_digest="sha256:" + config_record[1], rootfs={"Type": "layers", "Layers": config["rootfs"]["diff_ids"]},
            config={k: cfg.get(k) for k in ("Entrypoint", "Cmd", "Volumes")}, platform="linux/amd64")
    return definitions


def _image_store(info, api):
    require(type(info) is dict and type(api) is dict, "fixture_image_store_rejected")
    for key in ("Client", "Server"):
        value = api.get(key)
        require(type(value) is str and re.fullmatch(r"1\.[0-9]+", value)
            and int(value.split(".")[1]) >= 49, "fixture_docker_api_rejected")
    status = info.get("DriverStatus")
    require(info.get("OSType") == "linux" and info.get("Architecture") in ("amd64", "x86_64")
        and type(status) is list and all(type(row) is list and len(row) == 2
            and all(type(v) is str for v in row) for row in status), "fixture_image_store_rejected")
    markers = [row[1] for row in status if row[0] == "driver-type"]
    if markers == ["io.containerd.snapshotter.v1"] and info.get("Driver") == "overlayfs":
        return "containerd"
    require(not markers and info.get("Driver") in ("overlay2", "vfs"), "fixture_image_store_rejected")
    return "classic"


def _verify_image(definition, store, info, *, selected=False):
    require(type(info) is dict and store in ("classic", "containerd"), "fixture_image_identity_rejected")
    config = info.get("Config")
    if type(config) is dict:
        config = dict(config)
        # Only empty representations of these two bound optional fields agree.
        for key, empty in (("Entrypoint", []), ("Volumes", {})):
            if definition["config"][key] is None and config.get(key) == empty:
                config[key] = None
    expected = definition["config_digest"] if store == "classic" else definition["manifest" if selected else "target"]["digest"]
    require(store in ("classic", "containerd") and info.get("Id") == expected
        and type(info.get("RepoDigests")) is list and definition["reference"] in info["RepoDigests"]
        and info.get("Os") == "linux" and info.get("Architecture") == "amd64"
        and info.get("RootFS") == definition["rootfs"] and config == definition["config"],
        "fixture_image_identity_rejected")
    if store == "containerd":
        from scripts.real_auth_stack import require_descriptor
        require_descriptor(info.get("Descriptor"), definition["manifest" if selected else "target"])


def _bootstrap():
    """Only fixed, hash-bound public repository bytes; no host bind or key."""
    folder = retained.ROOT / "deployment/server-reference/vendor/supabase/pg15-image-defaults"
    lines = ["set -euo pipefail", "export PATH=/usr/local/bin:/usr/bin:/bin", "umask 077",
             'test "$(id -u):$(id -g)" = 105:106',
             LAYOUT_GUARD.rstrip(),
             'test -z "$(ls -A /etc/postgresql-custom)"']
    for relative, digest in retained.SUPABASE_IMAGE_DEFAULTS.items():
        source = folder / relative
        require(source.resolve() == source, "fixture_public_defaults_rejected")
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            before = os.fstat(fd)
            require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= 8192,
                          "fixture_public_defaults_rejected")
            raw = os.read(fd, 8193)
            require(hashlib.sha256(raw).hexdigest() == digest
                and retained._diagnostic_file_identity(before) == retained._diagnostic_file_identity(os.fstat(fd)),
                "fixture_public_defaults_rejected")
        finally:
            os.close(fd)
        target = "/etc/postgresql-custom/" + relative
        # Relative names come exclusively from the retained literal allowlist.
        lines += ["mkdir -p " + str(Path(target).parent),
                  "printf %s '" + base64.b64encode(raw).decode("ascii") + "' | base64 --decode > " + target,
                  "chmod 0400 " + target,
                  "printf '%s  %s\\n' '" + digest + "' '" + target + "' | sha256sum -c - >/dev/null"]
    lines.append('exec "$@"')
    return "\n".join(lines) + "\n"


@contextmanager
def _cancel_signals():
    def interrupted(signum, frame):
        raise RehearsalBlocked("runtime:interrupted")
    watched = (signal.SIGINT, signal.SIGTERM)
    previous = {sig: signal.signal(sig, interrupted) for sig in watched}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _runtime_identity(bootstrap=None, *, profile="vendor", bootstrap_role=None, bootstrap_locale="C.UTF-8"):
    require(profile in ("vendor", "pristine"), "cloud_runtime_profile_rejected")
    if profile == "pristine":
        bootstrap = cluster.bootstrap(bootstrap_role, LAYOUT_GUARD, locale=bootstrap_locale) if bootstrap is None else bootstrap
        startup = ["/bin/bash", "-c", bootstrap, "costflow-pristine-bootstrap"]
    else:
        bootstrap = _bootstrap() if bootstrap is None else bootstrap
        startup = ["/bin/bash", "-c", bootstrap, "costflow-public-bootstrap", *IMAGE_STARTUP]
    return {"schema": "costflow.fixed_pg_runtime.v1",
            "bootstrap_sha256": hashlib.sha256(bootstrap.encode("ascii")).hexdigest(),
            "startup_sha256": fingerprint(startup), "actual_argv_sha256": None,
            "requires_new_private_admission": True}


def _finish_owned_result(run, result):
    if run is None:
        return
    result["postgres_start_attempted"] = getattr(run, "postgres_start_attempted", False)
    result["postgres_start_dispatched"] = getattr(run, "postgres_start_dispatched", False)
    result["execution_performed"] = result["execution_performed"] or result["postgres_start_dispatched"]
    try:
        result["cleanup"] = run.cleanup()
    except Exception as error:
        result["cleanup"] = {"complete": False, "errors": ["cloud_owned_cleanup_unverified"]}
        result["cleanup_error"] = _error_record(error, "cleanup")
    if getattr(run, "startup_observer", None) is not None:
        result["startup_diagnostics"] = run.startup_observer.record
        if run.startup_observer.error:
            result["startup_observer_error"] = run.startup_observer.error
    if getattr(run, "pg_state", None) is not None:
        result["postgres_state"] = run.pg_state
    if not result["cleanup"]["complete"]:
        result["cleanup_error"] = result["cleanup_error"] or {
            "stage": "cleanup", "code": "cloud_owned_cleanup_unverified", "errors": result["cleanup"]["errors"]}
        result.update(status="blocked", error_code="cloud_owned_cleanup_unverified")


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
        # Preserve the cleanup window and fit the existing kill grace inside
        # the sampled work budget. Daemon/start scheduling is not hard realtime.
        expiry_seconds = math.floor(self.remaining(TOTAL_SECONDS)) - 5
        require(expiry_seconds > 0, "cloud_intrinsic_expiry_budget_exhausted")
        if kind == "probe":
            args += ["--mount", "type=volume,source=" + self.volume + ",target=/work,volume-nocopy",
                     "--entrypoint", "/bin/busybox", image, "timeout", "-s", "TERM", "-k", "5",
                     str(expiry_seconds), "/bin/busybox", "sleep", str(TOTAL_SECONDS)]
        else:
            startup, extra_tmpfs = self._pg_runtime(startup)
            # The private default is unchanged; public layout overrides only this fixed destination.
            args += ["--mount", "type=volume,source=" + self.volume + ",target=" + self._volume_destination(kind),
                     "--env-file", str(self.directory / "postgres.env"),
                     "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16m,uid=105,gid=106,mode=0700",
                     "--tmpfs", "/run:rw,nosuid,nodev,size=16m,uid=105,gid=106,mode=0700",
                     *[item for target, options in extra_tmpfs.items() for item in ("--tmpfs", target + ":" + options)],
                     "--entrypoint", "/usr/bin/timeout", image, "--signal=TERM", "--kill-after=5s",
                     str(expiry_seconds) + "s", *startup]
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


class _FixedPGRun(_CloudOwnedRun):
    """Fixed-image PG mechanics; callers supply independently validated limits."""

    def _init_fixed_pg(self, request, limits, *, runner=None, clock=time.monotonic, profile="vendor", bootstrap_role=None,
                       bootstrap_locale="C.UTF-8"):
        self.owned_run_root = None
        self.startup_observer = None
        self.postgres_start_attempted = self.postgres_start_dispatched = False
        self.pg_state = None
        self.profile = profile
        self.bootstrap_role = bootstrap_role if profile == "pristine" else "supabase_admin"
        self.bootstrap = cluster.bootstrap(self.bootstrap_role, LAYOUT_GUARD, locale=bootstrap_locale) if profile == "pristine" else _bootstrap()
        self.runtime_identity = _runtime_identity(self.bootstrap, profile=profile, bootstrap_role=self.bootstrap_role)
        if "runtime_startup_sha256" in request:
            require(request["runtime_startup_sha256"] == self.runtime_identity["startup_sha256"],
                    "cloud_runtime_startup_binding_rejected")
        self.image_bindings = {}
        self._init_owned(request, limits, runner=runner, clock=clock)
        self.owner = _FixedPGOwner({}, runner=self._owner_command,
            named_volume_request_sha256=limits["request_sha256"])
        self.owner.run_id, self.owner.deadline = self.run_id, self.deadline
        self.owner.observer_finished = lambda process: self.child_event("finished", process)
        self.owner.on_cleanup_failure = lambda error: _error_record(error, "owned_cleanup")
        self.owner.cloud_image_expectations = {}
        self.owner.cloud_image_expectations_required = True
        self.owner.public_mounts = {}

    def _prepare_run_root(self):
        root = PG_RUN_PARENT / ("costflow-private-restore-" + self.run_id)
        require(root.parent.resolve() == root.parent, "cloud_run_parent_rejected")
        root.mkdir(mode=0o700)
        self.owned_run_root = root
        return root

    @stack.deferred_signals()
    def cleanup(self):
        observer_error = None
        if self.startup_observer is not None:
            try:
                self.startup_observer.finish()
            except Exception as error:
                observer_error = _error_record(error, "startup_observer_cleanup")
        result = super().cleanup()
        if observer_error is not None:
            result["complete"] = False
            result["errors"].append(observer_error["code"])
            result.setdefault("diagnostics", []).append(observer_error)
        if self.owned_run_root is not None:
            record = {"path": str(self.owned_run_root), "absent": False}
            result["resources"]["directories"] = [record]
            if result["complete"]:
                try:
                    require(private_directory(self.owned_run_root) == getattr(self, "root_identity", None),
                                  "cloud_directory_identity_changed")
                    self.owned_run_root.rmdir()  # Unknown files retain this task directory.
                    record["absent"] = True
                except (OSError, retained.RestoreFailure):
                    result["complete"] = False
                    result["errors"].append("fixture_temp_root_cleanup_failed")
        return result

    def _owner_command(self, argv, **kwargs):
        return self.command(argv, cloud_monitor=False, **kwargs)

    def checked_pg_state(self):
        info = self.owner.inspect("container", self.pg_id)
        self.verify_container(info, "pg", self.request["image_id"], self.limits["pg_memory_bytes"], self.limits["pids"])
        require(info["Id"] == self.pg_id == self.owner.cloud_container_ids[self.names["pg"]],
                      "fixture_postgres_identity_changed")
        state = info["State"]
        require(state.get("Status") in {"created", "running", "exited", "dead", "restarting", "paused", "removing"}
                      and type(state.get("Running")) is bool and type(state.get("ExitCode")) is int
                      and type(state.get("OOMKilled")) is bool, "fixture_postgres_state_rejected")
        self.pg_state = {"container_id": self.pg_id, "status": state["Status"], "running": state["Running"],
                         "exit_code": state["ExitCode"], "oom_killed": state["OOMKilled"]}
        return self.pg_state

    def wait_ready(self):
        finish = self.clock() + min(120, self.remaining(120))
        while True:
            self.check_work()
            state = self.checked_pg_state()
            require(state["status"] not in {"exited", "dead", "removing"}, "fixture_postgres_exited_before_ready")
            if self.startup_observer.error is not None:
                raise retained.RestoreFailure("fixture_startup_observer_failed")
            ready = self.command(["docker", "exec", self.pg_id, "pg_isready", "-U", self.bootstrap_role, "-t", "1",
                                  *(["--host=/run/postgresql"] if self.profile == "pristine" else [])],
                                 timeout=5, cloud_monitor=False)
            state = self.checked_pg_state()
            require(state["status"] not in {"exited", "dead", "removing"}, "fixture_postgres_exited_before_ready")
            if ready.returncode == 0:
                require(state["running"] and state["status"] == "running", "fixture_postgres_state_rejected")
                return
            require(self.clock() < finish, "fixture_postgres_ready_timeout")
            time.sleep(0.2)

    def _create_image_options(self, kind):
        return ["--platform", "linux/amd64"]

    def _volume_destination(self, kind):
        return "/work" if kind == "probe" else "/var/lib/postgresql"

    def _check_public_layout(self):
        state = self.checked_pg_state()
        require(state["status"] == "created" and not state["running"], "fixture_postgres_already_started")
        # Copy-up must not import any existing contents, including an empty data
        # directory. Preserve the owner's unexpected-content retention marker.
        try:
            self.observe_volume(require_empty=True)
        except RehearsalBlocked as error:
            if str(error) == "volume:unexpected_initial_contents":
                raise retained.RestoreFailure("fixture_copy_up_target_not_empty") from None
            raise
        raw = self.docker("exec", self.probe_id, "sh", "-c", LAYOUT_PROBE, monitor=False)
        lines = raw.splitlines()
        require(len(lines) == 4, "fixture_layout_probe_rejected")
        require(lines[0] == "105:106:755", "fixture_volume_parent_owner_mode_rejected")
        require(lines[1] == "directory", "fixture_volume_parent_not_directory")
        require(lines[2] == "writable", "fixture_volume_parent_not_writable")
        if lines[3] == "present":
            try:
                self.owner.mark_owned_volume_empty(self.volume, mounted_name=self.volume, empty_entry_count=1)
            except RehearsalBlocked as error:
                if str(error) == "volume:unexpected_initial_contents":
                    raise retained.RestoreFailure("fixture_existing_pgdata_refused") from None
                raise
        require(lines[3] == "absent", "fixture_existing_pgdata_refused")
        return {"volume_destination": "/var/lib/postgresql", "parent_uid": 105, "parent_gid": 106,
                "parent_mode": "0755", "parent_writable": True, "pgdata": "/var/lib/postgresql/data", "pgdata_absent": True}

    def _register_image_expectation(self, kind, name, image_id):
        binding = self.image_bindings[kind]
        expected = binding["config_digest"] if binding["store"] == "classic" else binding["target"]["digest"]
        require(image_id == expected, "fixture_container_image_binding_rejected")
        # Separate copy survives any later readback failure or mutable run state.
        self.owner.cloud_image_expectations[name] = json.loads(json.dumps(binding))
        self.owner.public_mounts[name] = {"volume": self.volume, "destination": self._volume_destination(kind)}

    def verify_container(self, info, kind, image_id, memory, pids):
        from scripts.real_auth_stack import require_cloud_image_binding
        require_cloud_image_binding(info, self.image_bindings[kind])
        super().verify_container(info, kind, image_id, memory, pids)

    def _bind_images(self):
        store = _image_store(json.loads(self.docker("info", "--format", STORE_FORMAT)),
                             json.loads(self.docker("version", "--format", API_FORMAT)))
        definitions = _image_definitions()
        for kind, definition in definitions.items():
            fmt = IMAGE_FORMAT if store == "classic" else IMAGE_FORMAT[:-1] + ',"Descriptor":{{json .Descriptor}}}'
            info = json.loads(self.docker("image", "inspect", "--format", fmt, definition["reference"]))
            _verify_image(definition, store, info)
            if store == "containerd":
                selected = json.loads(self.docker("image", "inspect", "--platform", "linux/amd64", "--format", fmt, definition["reference"]))
                _verify_image(definition, store, selected, selected=True)
            binding = {k: definition[k] for k in ("reference", "target", "manifest", "config_digest", "platform")}
            binding["store"] = store
            self.image_bindings[kind] = binding
            key = "image_id" if kind == "pg" else "probe_image_id"
            expected = binding["config_digest"] if store == "classic" else binding["target"]["digest"]
            require(self.request.get(key) in (None, expected), "cloud_cached_image_binding_rejected")
            if self.request.get(key) is None:  # Only the compiled public plan has unbound IDs.
                self.request[key] = expected
        return store

    def _pg_runtime(self, startup):
        require(startup == IMAGE_STARTUP, "fixture_image_startup_rejected")
        if self.profile == "pristine":
            return ["/bin/bash", "-c", self.bootstrap, "costflow-pristine-bootstrap"], {}
        return ["/bin/bash", "-c", self.bootstrap, "costflow-public-bootstrap", *IMAGE_STARTUP], {
            "/etc/postgresql-custom": CUSTOM_TMPFS}

    def _check_defaults(self):
        if self.profile == "pristine":
            settings = cluster.query(self, self.pg_id, "postgres", cluster.SETTINGS_SQL)
            require(settings == ["/var/lib/postgresql/data", "/var/lib/postgresql/data/postgresql.conf",
                    "/var/lib/postgresql/data/pg_hba.conf", "", "", "/run/postgresql"], "cluster_pristine_settings_rejected")
            return
        names = ["/etc/postgresql-custom/" + n for n in retained.SUPABASE_IMAGE_DEFAULTS]
        hashes = self.docker("exec", self.pg_id, "sha256sum", *names).splitlines()
        modes = self.docker("exec", self.pg_id, "stat", "--format=%a", *names).splitlines()
        require(hashes == [digest + "  " + name for name, digest in zip(names,
            retained.SUPABASE_IMAGE_DEFAULTS.values(), strict=True)] and modes == ["400"] * len(names),
            "fixture_default_readback_rejected")


class CloudDockerRun(_FixedPGRun):
    """Private input route: admission always precedes paths or owned resources."""

    def __init__(self, request, limits, *, admission=None, runner=None, clock=time.monotonic):
        require(limits == admit(request, admission), "cloud_runtime_policy_binding_rejected")
        self.owner, self.active_children, self.directory_identity = None, set(), None
        self.owned_run_root = self.startup_observer = self.pg_state = None
        self.postgres_start_attempted = self.postgres_start_dispatched = False
        self.source_dir = INPUT_ROOT / limits["request_sha256"]
        private_directory(INPUT_ROOT)
        private_directory(self.source_dir)
        options = request.get("cluster")
        self._init_fixed_pg(request, limits, runner=runner, clock=clock,
                            profile="pristine" if options else "vendor", bootstrap_role=options["bootstrap_role"] if options else None,
                            bootstrap_locale=cluster.target_locale(options) if options else "C.UTF-8")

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
                    and ("cluster" in self.request or os.read(output_fd, 5) == b"PGDMP"), "cloud_decoded_binding_rejected")
            self.immutable_files[path] = retained._diagnostic_file_identity(path.stat(follow_symlinks=False))
        finally:
            for fd in (source_fd, binary_fd, output_fd):
                if fd is not None:
                    os.close(fd)


def execute(request, admission=None, *, apply=False, runner=None):
    result = {"schema": "costflow.cloud_disk_restore_result.v3" if type(request) is dict and request.get("schema") == "costflow.cloud_disk_restore_request.v3" else "costflow.cloud_disk_restore_result.v2", "status": "blocked", "ready": False,
              "execution_supported": False, "restore_admitted": False, "execution_performed": False,
              "complete_recovery_qualified": False, "application_restore_qualified": False,
              "aggregate_disk_hard_quota": False, "controller_loss_cleanup_guaranteed": False,
              "soft_disk_budget_overshoot_possible": True, "cleanup": {"complete": True, "errors": []},
              "primary_error": None, "cleanup_error": None, "startup_diagnostics": None}
    run = None
    stage = "admission"
    with ExitStack() as cancellation:
        try:
            limits = admit(request, admission) if apply else policy(request)
            result["policy"] = limits
            if not apply:
                result["status"] = "planned_not_admitted"
                return result
            # No handler, metadata read, path or process precedes pinned admission.
            cancellation.enter_context(_cancel_signals())
            if runner is None:
                controller_limits()
            stage = "prepare_owned_target"
            run = CloudDockerRun.__new__(CloudDockerRun)
            CloudDockerRun.__init__(run, request, limits, admission=admission, runner=runner, clock=time.monotonic)
            result["runtime_identity"] = run.runtime_identity
            stage = "bind_images"
            result["image_store"] = run._bind_images()
            result["image_bindings"] = run.image_bindings
            require(retained._diagnostic_startup_digest(IMAGE_STARTUP) == request["image_startup_sha256"],
                    "cloud_startup_binding_rejected")
            stage = "create_owned_resources"
            run.volume = run.owner.create_owned_volume()
            run.probe_id = run.create_container("probe", PROBE_IMAGE, request["probe_image_id"])
            run.docker("start", run.probe_id, monitor=False)
            run.observe_volume(require_empty=True)
            stage = "decode"
            run.decode()  # Includes source/decoder/result hashes; no PG exists yet.
            stage = "create_postgres"
            password = retained._default_secret()  # New target only, after admission.
            run.write_file(run.directory / "postgres.env", (
                "POSTGRES_USER=" + run.bootstrap_role + "\nPOSTGRES_DB=postgres\nPGDATA=/var/lib/postgresql/data\n"
                + "POSTGRES_PASSWORD=" + password + "\nPGPASSWORD=" + password + "\n").encode())
            run.pg_id = run.create_container("pg", retained.SUPABASE_DIAGNOSTIC_IMAGE,
                                             request["image_id"], startup=IMAGE_STARTUP)
            config = run.expected_config["pg"]
            run.runtime_identity["actual_argv_sha256"] = fingerprint(config["entrypoint"] + config["cmd"])
            stage = "pg_layout_preflight"
            result["layout_preflight"] = run._check_public_layout()
            stage = "postgres_startup"
            run.startup_observer = _StartupObserver(run, password)
            stage = "postgres_readiness"
            run.wait_ready()
            result["startup_diagnostics"] = run.startup_observer.finish()
            run._check_defaults()
            stage = "restore"
            if "cluster" in request:
                before = cluster.baseline(run, run.pg_id)
                path = run.directory / "decoded.dump"
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as script:
                    require(retained._diagnostic_file_identity(os.fstat(script.fileno())) == run.immutable_files[path],
                            "cloud_restore_source_changed")
                    if request["cluster"]["schema"] == cluster.BOUND_CONTRACT_SCHEMA:
                        result["readback"] = cluster.restore(run, run.pg_id, script.fileno(), request["cluster"]["oracle"], before,
                                                              manifest=request["cluster"]["source_manifest"])
                    else:
                        result["readback"] = cluster.restore(run, run.pg_id, script.fileno(), request["cluster"]["oracle"], before)
                    require(script.tell() == limits["decoded_bytes"]
                            and retained._diagnostic_file_identity(os.fstat(script.fileno())) == run.immutable_files[path]
                            and file_identity(path) == run.identities[path], "cloud_restore_source_changed")
                result["status"] = "bounded_cluster_script_readback_completed_not_qualified"
                return result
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
            stage = "readback"
            metadata = retained._read_metadata(runner=run.command, container_id=run.pg_id,
                                              database="costflow_restore", timeout=run.remaining(30))
            result["readback"] = {k: metadata.get(k) for k in ("server_version", "schema_count", "table_count", "extension_count")}
            result["status"] = "bounded_restore_readback_completed_not_qualified"
        except Exception as error:
            result["primary_error"] = _error_record(error, stage)
            result["error_code"] = result["primary_error"]["code"]
        finally:
            _finish_owned_result(run, result)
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
    except (retained.RestoreFailure, RehearsalBlocked, OSError, ValueError, TypeError) as error:
        result = {"status": "blocked", "error_code": "cloud_input_or_admission_rejected",
                  "ready": False, "execution_supported": False, "execution_performed": False,
                  "primary_error": _error_record(error, "entry"),
                  "cleanup_error": {"stage": "entry", "code": "cloud_cleanup_not_reported"},
                  "cleanup": {"complete": False, "errors": ["cloud_cleanup_not_reported"]}}
    stdout.write(json.dumps(result, sort_keys=True) + "\n")
    return 0 if result["status"] in ("planned_not_admitted", "bounded_restore_readback_completed_not_qualified",
                                    "bounded_cluster_script_readback_completed_not_qualified") else 2
