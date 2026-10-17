"""Explicit, cached-image-only disposable real-provider rehearsal adapter.

No pulls, builds, installation, external DSNs or production configuration.
Live execution requires an approved manifest and independently verified local
images. Unresolved PG compatibility permits ONLY an explicitly approved probe.
"""
from __future__ import annotations

import asyncio
import base64
import errno
import hashlib
import hmac
import importlib.metadata
import ipaddress
import json
import os
import re
import secrets
import selectors
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx
import psutil
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import real_auth_rehearsal as contract  # noqa: E402

PG_DIGEST = "sha256:2c0d947901cfeaee8121e4f2f60fc55a4d1d6835708a21c9c70fec8eaf3f3dcb"
PG_ID = "sha256:f5d14bcd5e0c590ecdb08b07284fb9470d3b94df5ee55da61964c3e88068fd1d"
LOCK_MANIFEST_SHA = "0cdf6ccf7022ca3345ab4d28c58c3aac7596ae4ec41f69bfc7c65c3523475f01"
LABEL = "com.costflow.auth-rehearsal"
MAX_SECONDS = 300
ROUTING = ("PGSERVICE", "PGSERVICEFILE", "PGHOSTADDR", "PGOPTIONS")
STARTUP_SECONDS = 15
STARTUP_BYTES = 64 * 1024
KONG_RUNTIME_PREFIX = "/var/run/costflow-kong"
KONG_RUNTIME_TMPFS = "rw,nosuid,size=64m,uid=1000,gid=1000"


def startup_codes(raw):
    """Discard raw provider output; export only fixed classifications, never lines."""
    value = raw.lower()
    markers = {
        "permission_denied": b"permission denied",
        "read_only_filesystem": b"read-only file system",
        "no_space": b"no space left on device",
        "too_many_open_files": b"too many open files",
        "operation_not_permitted": b"operation not permitted",
        "nginx_emergency": b"[emerg]",
        "declarative_config_error": b"failed parsing declarative configuration",
        "module_load_failed": b"module 'kong",
        "unknown_nginx_user": b"getpwnam(",
        "unknown_nginx_group": b"getgrnam(",
        "address_in_use": b"address already in use",
        "invalid_configuration": b"invalid configuration",
        "declarative_config_open_failed": b"could not open declarative config file",
        "lmdb_error": b"mdb_",
        "docker_start_rejected": b"error response from daemon:",
        "docker_ps_pid_field_missing": b"couldn't find pid field in ps output",
        "logging_driver_initialization_failed": b"failed to initialize logging driver",
        "logging_compression_single_file_conflict": b"compression cannot be enabled when max file count is 1",
        "oci_runtime_create_failed": b"oci runtime create failed",
        "container_task_create_failed": b"failed to create task for container",
        "container_process_start_failed": b"unable to start container process",
        "mount_failed": b"error mounting",
        "mount_configuration_invalid": b"invalid mount config",
        "mount_type_mismatch": b"not a directory",
        "cgroup_failed": b"cgroup",
        "runtime_shim_failed": b"failed to create shim task",
        "runtime_shim_start_failed": b"failed to start shim",
        "runtime_shim_version_unsupported": b"unsupported shim version",
        "runtime_path_resolution_failed": b"failed to resolve runtime path",
        "runtime_not_implemented": b"not implemented",
        "runtime_flag_invalid": b"unknown flag",
        "runtime_task_address_missing": b"no address for task",
        "namespace_create_failed": b"failed to create namespace",
        "namespace_entry_failed": b"failed to enter namespace",
        "runtime_unavailable": b"unknown or invalid runtime name",
        "port_allocation_failed": b"port is already allocated",
        "port_binding_failed": b"failed to bind host port",
        "executable_format_invalid": b"exec format error",
        "executable_not_found": b"executable file not found",
        "container_user_not_found": b"unable to find user",
        "seccomp_failed": b"error loading seccomp filter",
        "resource_allocation_failed": b"cannot allocate memory",
        "resource_temporarily_unavailable": b"resource temporarily unavailable",
        "storage_io_failed": b"input/output error",
        "storage_quota_exceeded": b"disk quota exceeded",
        "device_not_found": b"no such device",
        "invalid_argument": b"invalid argument",
        "file_not_found": b"no such file or directory",
        "ssl_certificate_load_failed": b"cannot load certificate",
        "ssl_key_load_failed": b"cannot load certificate key",
        "lua_initialization_error": b"init_by_lua error",
        "insufficient_memory": b"not enough memory",
        "upstream_dns_failed": b"host not found in upstream",
        "dns_resolution_failed": b"dns resolution failed",
        "name_resolution_failed": b"name or service not known",
        "postgres_fatal": b"fatal:",
        "postgres_panic": b"panic:",
        "postgres_authentication_failed": b"password authentication failed",
        "postgres_hba_rejected": b"no pg_hba.conf entry",
        "postgres_connection_refused": b"connection refused",
        "postgres_object_missing": b"does not exist",
        "postgres_initdb_failed": b"initdb: error:",
        "postgres_configuration_failed": b"configuration file contains errors",
        "postgres_shutdown": b"database system is shut down",
    }
    result = [code for code, marker in markers.items() if marker in value]
    if re.search(rb'\bconfiguration file "[^"\r\n]*" contains errors\b', value):
        result.append("postgres_configuration_failed")
    # A path is useful only on a line with a recognized error marker. Neither
    # arbitrary paths nor any part of the actual line can leave this function.
    paths = {"declarative_file": b"/etc/kong/rehearsal.json",
             "kong_prefix": b"/usr/local/kong", "temporary_directory": b"/tmp/",
             "kong_runtime_prefix": KONG_RUNTIME_PREFIX.encode(),
             "openresty_prefix": b"/usr/local/openresty", "lmdb_environment": b"dbless.lmdb"}
    for line in value.splitlines():
        if any(marker in line for marker in markers.values()):
            result.extend("path:" + code for code, path in paths.items() if path in line)
    return sorted(set(result)) or ["unclassified_output"]


def docker_error_diagnostic(stdout, stderr, *, redactions=None, operation=None):
    """Classify the original failed CLI result before its private text is lost."""
    maximum = 16 * 1024
    raw = bytearray()
    truncated = False
    # Docker's causal error is normally on stderr; a noisy stdout cannot hide it.
    for output in (stderr, stdout):
        if not isinstance(output, (str, bytes)):
            continue
        remaining = maximum - len(raw)
        sample = output[:remaining + 1]
        if isinstance(sample, str):
            sample = sample.encode("utf-8", errors="replace")
        raw.extend(sample[:remaining])
        truncated |= len(sample) > remaining or len(output) > remaining + 1
    numbers = sorted({int(match[1]) for match in re.finditer(
        rb"(?i)\b(?:os error|errno)\s*(?:[:=]\s*)?\(?(\d{1,4})(?=[\s),;:]|$)", raw)
        if not (truncated and match.end() == len(raw)) and 0 <= int(match[1]) <= 4095})[:8]
    result = {"codes": startup_codes(raw), "os_error_numbers": numbers,
            "classified_bytes": len(raw), "classification_limit_bytes": maximum,
            "classification_truncated": truncated}
    if operation is not None and operation != "start" and "docker_start_rejected" in result["codes"]:
        result["codes"] = sorted((set(result["codes"]) - {"docker_start_rejected"}) | {"docker_daemon_rejected"})
    if redactions is not None:
        from scripts.ten_service_cloud_ci import redacted_docker_error
        result["error_structure"] = redacted_docker_error(bytes(raw), redactions=redactions, truncated=truncated)
    return result


def startup_cause(raw, *, redactions, truncated=False):
    """Keep a bounded Lua cause from our synthetic startup, after full-buffer redaction."""
    value = bytes(raw).decode("utf-8", errors="replace")
    value = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value)
    if truncated:
        value = re.sub(r"\x1b(?:\[[0-?]*[ -/]*)?$", "", value)
    for private in sorted(set(redactions), key=len, reverse=True):
        require(isinstance(private, str) and len(private) >= 8, "startup:invalid_redaction")
        value = value.replace(private, "<redacted>")
        if truncated:
            # The byte ceiling can cut a known secret before its final byte.
            # Remove any such suffix before selecting/truncating the causal text.
            for size in range(min(len(private) - 1, len(value)), 0, -1):
                if value.endswith(private[:size]):
                    value = value[:-size] + "<redacted>"
                    break
    value = re.sub(r"[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
                   "<redacted-jwt>", value)
    value = re.sub(r"(?i)\b[a-z][a-z0-9+.-]{1,20}://[^\s<>\"']+", "<redacted-uri>", value)
    value = re.sub(r"(?im)\b(password|passwd|secret|token|apikey|api_key|authorization)\b"
                   r"[\"']?\s*[:=]\s*(?:\"[^\"\n]*(?:\"|$)|'[^'\n]*(?:'|$)|[^\s,;]+)",
                   r"\1=<redacted>", value)
    value = re.sub(r"/tmp/[^\s<>\"']+|/workspace/[^\s<>\"']+", "<redacted-private-path>", value)
    # Provider output is untrusted text, even with entirely synthetic inputs.
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = "".join(char if char in "\n\t" or 32 <= ord(char) <= 126 else "?" for char in value)
    lines = value.splitlines()
    block = []
    for index, line in enumerate(lines):
        if "init_by_lua error:" not in line:
            continue
        block.append(line.split("init_by_lua error:", 1)[1].strip())
        for following in lines[index + 1:index + 8]:
            if not following.strip() or "stack traceback:" in following or re.match(r"^\d{4}/\d", following):
                break
            block.append(following.strip())
        break
    # Paths must be library-module locations under these immutable image roots,
    # not arbitrary paths scraped from a log. Keep bounded line numbers as data.
    modules = []
    pattern = (r"(?:/usr/local/share/lua/5\.1/|/usr/local/openresty/lualib/)"
               r"((?:kong|resty)/[a-zA-Z0-9_/-]{1,120}\.lua):(\d{1,6})(?!\d)")
    for module, line in re.findall(pattern, value):
        entry = {"module": module, "line": int(line)}
        if entry not in modules:
            modules.append(entry)
        if len(modules) == 8:
            break
    message = "\n".join(block)
    public_paths = {"/etc/kong/rehearsal.json", "/usr/local/kong/.kong_env", "/usr/local/kong/dbless.lmdb",
                    KONG_RUNTIME_PREFIX + "/.kong_env", KONG_RUNTIME_PREFIX + "/dbless.lmdb"}
    def redact_path(match):
        path = match.group()
        return path if path.rstrip(":.") in public_paths else "<redacted-path>"
    message = re.sub(r"/[^\s<>\"'(){}\[\],;]+", redact_path, message)
    return {"message": message[:1024] if message else None,
            "message_truncated": len(message) > 1024 or len(block) == 8,
            "module_locations": modules, "scope": "redacted_synthetic_lua_startup_only"}


def collect_startup(process, *, stop, redactions=(), maximum_seconds=None, maximum_bytes=None,
                    stop_requested=None, summarize=None):
    """Bound an owned observer's private pipes; kill the CLI, never forward signals."""
    maximum_seconds = STARTUP_SECONDS if maximum_seconds is None else maximum_seconds
    maximum_bytes = STARTUP_BYTES if maximum_bytes is None else maximum_bytes
    require(type(maximum_seconds) in (int, float) and 0 < maximum_seconds <= STARTUP_SECONDS
            and type(maximum_bytes) is int and 0 < maximum_bytes <= STARTUP_BYTES, "startup:observer_limits")
    streams = (bytearray(), bytearray())
    captured = 0
    def codes():
        classified = {code for raw in streams for code in startup_codes(raw) if code != "unclassified_output"}
        return sorted(classified) or ["unclassified_output"]
    limited = None
    deadline = time.monotonic() + maximum_seconds
    try:
        with selectors.DefaultSelector() as selector:
            for index, stream in enumerate((process.stdout, process.stderr)):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, selectors.EVENT_READ, index)
            while selector.get_map():
                requested = stop_requested is not None and stop_requested.is_set()
                if requested:
                    limited = "requested"
                remaining = deadline - time.monotonic()
                if remaining <= 0 and not requested:
                    limited = "deadline"
                    break
                events = selector.select(0 if requested else min(remaining, 0.1))
                if requested and not events:
                    break  # Drain already-readable bytes before stopping; never wait for more.
                for key, _ in events:
                    chunk = os.read(key.fd, min(4096, maximum_bytes - captured))
                    if not chunk:
                        selector.unregister(key.fileobj)
                    else:
                        streams[key.data].extend(chunk)
                        captured += len(chunk)
                    if captured == maximum_bytes:
                        limited = "byte_ceiling"
                        break
                if limited == "byte_ceiling":
                    break
    finally:
        with deferred_signals():
            try:
                stop()
            except BaseException as error:
                # Preserve only fixed classifications if ownership verification
                # fails. The observer still must be handled by retained cleanup.
                error.costflow_startup_summary = {"codes": codes(),
                    "captured_bytes": captured, "capture_limit": limited,
                    "observer_returncode": process.returncode, "observer_pid": process.pid}
                raise
            finally:
                for stream in (process.stdout, process.stderr):
                    stream.close()
    if summarize is None:
        # Redact each reconstructed stream before merging; interleaved reads
        # must not split a secret or manufacture cross-stream error messages.
        causes = [startup_cause(raw, redactions=redactions, truncated=limited is not None) for raw in streams]
        message = "\n".join(cause["message"] for cause in causes if cause["message"])
        modules = []
        for cause in causes:
            for module in cause["module_locations"]:
                if module not in modules:
                    modules.append(module)
        summary = {"lua_cause": {"message": message[:1024] or None,
            "message_truncated": len(message) > 1024 or any(cause["message_truncated"] for cause in causes),
            "module_locations": modules[:8], "scope": causes[0]["scope"]}}
    else:
        summary = summarize(streams, redactions=redactions, truncated=limited is not None)
    return {"codes": codes(), **summary,
            "captured_bytes": captured,
            "capture_limit": limited, "observer_returncode": process.returncode}


def require(condition, stage):
    if not condition:
        raise contract.RehearsalBlocked(stage)


def manifest_blockers(value, *, compatibility_probe=False):
    result = [item for item in contract.blockers(value)
              if not item.startswith("readiness:")
              and item not in {"runtime_adapter:independent_readback_not_implemented",
                               "postgres:auth_stack_compatibility"}]
    source = value.get("approved_runtime_source", {})
    if (not isinstance(source, dict) or not all(re.fullmatch(r"[0-9a-f]{40}", str(source.get(key, "")))
            for key in ("commit", "tree")) or source.get("lock_manifest_sha256") != LOCK_MANIFEST_SHA):
        result.append("source:exact_reviewed_identity")
    images = value.get("images", {})
    approved = value.get("approved_image_digests", {})
    if value.get("runtime_adapter") != "disposable_v1":
        result.append("runtime_adapter:version")
    for name in contract.TAGS:
        image = images.get(name, {}) if isinstance(images, dict) else {}
        if (not isinstance(approved, dict) or not isinstance(image, dict)
                or not image.get("digest") or approved.get(name) != image.get("digest")):
            result.append(f"{name}:digest_approval")
    pg = images.get("postgres", {}) if isinstance(images, dict) else {}
    if not isinstance(pg, dict) or (pg.get("digest"), pg.get("local_image_id"),
                                  pg.get("observed_server_version_num")) != (PG_DIGEST, PG_ID, 150008):
        result.append("postgres:exact_identity")
    if compatibility_probe:
        if value.get("compatibility_probe_approved") is not True:
            result.append("postgres:compatibility_probe_approval")
    elif not isinstance(pg, dict) or pg.get("auth_stack_compatibility") != "verified":
        result.append("postgres:auth_stack_compatibility")
    return result


def image_reference(name, image):
    repository = ("registry-1.docker.io/library/postgres" if name == "postgres"
                  else contract.TAGS[name].rsplit(":", 1)[0])
    return repository + "@" + image["digest"]


def clean_env():
    # Docker is commonly installed here; retain a fixed PATH, never caller PATH.
    return {"PATH": "/usr/local/bin" + os.pathsep + os.defpath,
            "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}


def jwt(secret, role):
    def encode(value):
        return base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).rstrip(b"=")
    now = int(time.time())
    payload = encode({"alg": "HS256", "typ": "JWT"}) + b"." + encode(
        {"role": role, "aud": "authenticated", "iss": "supabase", "iat": now, "exp": now + 900})
    signature = base64.urlsafe_b64encode(hmac.new(secret.encode(), payload, hashlib.sha256).digest()).rstrip(b"=")
    return (payload + b"." + signature).decode()


@contextmanager
def deferred_signals():
    watched = {signal.SIGINT, signal.SIGTERM, signal.SIGALRM}
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, watched)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def clear_child_signals():
    signal.pthread_sigmask(signal.SIG_SETMASK, set())


@contextmanager
def bounded_signals():
    def interrupted(signum, frame):
        raise contract.RehearsalBlocked("runtime:timeout" if signum == signal.SIGALRM else "runtime:interrupted")
    watched = (signal.SIGINT, signal.SIGTERM, signal.SIGALRM)
    old = {sig: signal.signal(sig, interrupted) for sig in watched}
    old_timer = signal.getitimer(signal.ITIMER_REAL)
    signal.setitimer(signal.ITIMER_REAL, MAX_SECONDS)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, *old_timer)
        for sig, handler in old.items():
            signal.signal(sig, handler)


def require_descriptor(actual, expected):
    """Bind OCI identity fields; optional descriptor platform must agree too."""
    fields = {"digest", "size", "mediaType"}
    require(type(expected) is dict and set(expected) == fields
            and type(expected["digest"]) is str and re.fullmatch(r"sha256:[0-9a-f]{64}", expected["digest"])
            and type(expected["size"]) is int and expected["size"] > 0
            and type(expected["mediaType"]) is str and bool(expected["mediaType"])
            and type(actual) is dict and all(type(actual.get(k)) is type(expected[k])
                and actual.get(k) == expected[k] for k in fields),
            "image:manifest_descriptor_rejected")
    if "platform" in actual:
        platform = actual["platform"]
        require(type(platform) is dict and platform.get("os") == "linux"
                and platform.get("architecture") == "amd64" and platform.get("variant") in (None, ""),
                "image:descriptor_platform_rejected")


def require_cloud_image_binding(info, binding):
    """Same typed image contract for public create readback and owned cleanup."""
    require(type(binding) is dict and set(binding) == {"store", "reference", "target", "manifest", "config_digest", "platform"}
            and binding["store"] in ("classic", "containerd") and binding["platform"] == "linux/amd64"
            and type(binding["reference"]) is str and binding["reference"].count("@") == 1
            and bool(binding["reference"].split("@", 1)[0])
            and type(binding["config_digest"]) is str
            and re.fullmatch(r"sha256:[0-9a-f]{64}", binding["config_digest"]), "image:typed_binding_rejected")
    for key in ("target", "manifest"):
        require_descriptor(binding[key], binding[key])
    require(binding["reference"].split("@", 1)[1] == binding["target"]["digest"], "image:typed_binding_rejected")
    # Validate every nested object consumed by the public isolation verifier or
    # owned cleanup before either path dereferences untrusted Docker readback.
    require(type(info) is dict and all(type(info.get(k)) is dict
            for k in ("Config", "HostConfig", "NetworkSettings", "State"))
            and type(info.get("Id")) is str and re.fullmatch(r"[0-9a-f]{64}", info["Id"])
            and type(info.get("Mounts")) is list and all(type(m) is dict for m in info["Mounts"]),
            "image:container_shape_rejected")
    config, host = info["Config"], info["HostConfig"]
    ports = info["NetworkSettings"].get("Ports")
    require(type(config.get("Labels")) is dict
            and all(type(k) is str and type(v) is str for k, v in config["Labels"].items())
            and type(config.get("Env")) is list and all(type(v) is str for v in config["Env"])
            and all(type(host.get(k)) is dict for k in ("RestartPolicy", "LogConfig"))
            and type(host.get("SecurityOpt")) is list and all(type(v) is str for v in host["SecurityOpt"])
            and (host.get("Tmpfs") is None or type(host["Tmpfs"]) is dict)
            and (ports is None or type(ports) is dict and all(type(k) is str
                and (rows is None or type(rows) is list and all(type(row) is dict for row in rows))
                for k, rows in ports.items())), "image:container_shape_rejected")
    expected = binding["config_digest"] if binding["store"] == "classic" else binding["target"]["digest"]
    require(info.get("Image") == expected and info.get("Platform") == "linux"
            and config.get("Image") == binding["reference"], "image:container_binding_rejected")
    descriptor = info.get("ImageManifestDescriptor")
    if binding["store"] == "containerd" or descriptor is not None:
        require_descriptor(descriptor, binding["manifest"])


class OwnedStack:
    relay_endpoints = {("postgres", 5432), ("kong", 8000)}
    def __init__(self, image_ids, *, runner=subprocess.run, named_volume_request_sha256=None):
        self.run_id = uuid4().hex
        self.network = "cf-auth-" + self.run_id
        self.network_pending = False
        self.containers = []
        self.processes = []
        self.process_ports = {}
        self.ports = []
        self.files = []
        self.sockets = []
        self.relays = []
        self.startup_observers = []
        self.startup_diagnostics = []
        self.private = None
        self.image_ids = image_ids
        self.runner = runner
        self.on_change = lambda: None
        self.stage = "preparing"
        self.deadline = None
        self.cleanup_mode = False
        self.named_volume_request_sha256 = named_volume_request_sha256
        self.owned_volumes = []
        self.cloud_container_ids = {}
        self.cloud_image_expectations = None  # Legacy callers keep their existing image contract.
        self.cloud_image_expectations_required = False

    def command_timeout(self, maximum=20):
        if self.deadline is None:
            return maximum
        remaining = self.deadline - time.monotonic()
        require(remaining > 0, "runtime:overall_deadline")
        return min(maximum, 2 if self.cleanup_mode else 10, remaining)

    def docker(self, *args, absent_ok=False):
        try:
            result = self.runner(["docker", "--host", "unix:///var/run/docker.sock", *args],
                                 capture_output=True, text=True, timeout=self.command_timeout(), env=clean_env())
        except (OSError, subprocess.SubprocessError):
            raise contract.RehearsalBlocked("docker:command_failed") from None
        if result.returncode:
            expected_absence = {
                "Error: No such object: " + args[-1],
                "Error: No such container: " + args[-1],
                "Error response from daemon: No such container: " + args[-1],
                "Error response from daemon: network " + args[-1] + " not found",
            }
            if self.named_volume_request_sha256 is not None:
                expected_absence |= {"Error: No such volume: " + args[-1],
                                     "Error response from daemon: get " + args[-1] + ": no such volume"}
            if absent_ok and args[1:2] == ("inspect",) and result.stderr.strip() in expected_absence:
                return None
            raise contract.RehearsalBlocked("docker:command_rejected")
        return result.stdout

    def inspect(self, kind, name, *, absent_ok=False):
        value = self.docker(kind, "inspect", name, absent_ok=absent_ok)
        if value is None:
            return None
        try:
            rows = json.loads(value)
            require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict),
                    "docker:invalid_inspection")
            return rows[0]
        except (ValueError, TypeError):
            raise contract.RehearsalBlocked("docker:invalid_inspection") from None

    def create_owned_volume(self):
        """One explicit cloud volume; never adopt an existing name or driver option."""
        require(type(self.named_volume_request_sha256) is str
                and re.fullmatch(r"[0-9a-f]{64}", self.named_volume_request_sha256)
                and re.fullmatch(r"[0-9a-f]{32}", self.run_id), "volume:explicit_cloud_scope_required")
        require(not self.owned_volumes, "volume:single_owned_target_required")
        name = "cf-cloud-data-" + self.run_id
        require(self.inspect("volume", name, absent_ok=True) is None, "volume:existing_target_refused")
        started = time.time()
        record = {"name": name, "created_at": None, "empty_verified": False, "unexpected_contents": False,
                  "creation_not_before": started - 1, "creation_not_after": started + self.command_timeout() + 1}
        self.owned_volumes.append(record)  # Reserve before a possibly ambiguous create result.
        result = self.docker("volume", "create", "--driver", "local", "--label", LABEL + "=" + self.run_id,
                            "--label", "com.costflow.restore.request_sha256=" + self.named_volume_request_sha256,
                            "--label", "com.costflow.restore.profile=cloud_disk_v1", name)
        require(result.strip() == name, "volume:create_identity_rejected")
        self.require_owned_volume(self.inspect("volume", name), record)
        return name

    def require_owned_volume(self, info, record):
        from datetime import datetime

        expected = {LABEL: self.run_id,
                    "com.costflow.restore.request_sha256": self.named_volume_request_sha256,
                    "com.costflow.restore.profile": "cloud_disk_v1"}
        require(type(info) is dict and info.get("Name") == record["name"]
                and info.get("Labels") == expected and info.get("Driver") == "local"
                and info.get("Scope") == "local" and not info.get("Options")
                and type(info.get("CreatedAt")) is str and 0 < len(info["CreatedAt"]) <= 128,
                "volume:ownership_rejected")
        try:
            created = datetime.fromisoformat(info["CreatedAt"].replace("Z", "+00:00"))
            require(created.tzinfo is not None
                    and record["creation_not_before"] <= created.timestamp() <= record["creation_not_after"],
                    "volume:creation_window_rejected")
        except (ValueError, TypeError):
            raise contract.RehearsalBlocked("volume:creation_window_rejected") from None
        require(record["created_at"] in (None, info["CreatedAt"]), "volume:creation_identity_changed")
        record["created_at"] = info["CreatedAt"]

    def mark_owned_volume_empty(self, name, *, mounted_name, empty_entry_count):
        require(len(self.owned_volumes) == 1 and name == self.owned_volumes[0]["name"]
                and mounted_name == name and type(empty_entry_count) is int and empty_entry_count >= 0,
                "volume:empty_target_unverified")
        record = self.owned_volumes[0]
        self.require_owned_volume(self.inspect("volume", name), record)
        if empty_entry_count:
            record["unexpected_contents"] = True
        require(empty_entry_count == 0, "volume:unexpected_initial_contents")
        record["empty_verified"] = True

    def set_stage(self, stage):
        require(re.fullmatch(r"[a-z_]+", stage) is not None, "runtime:invalid_stage")
        self.stage = stage
        self.on_change()

    def create_network(self):
        require(self.inspect("network", self.network, absent_ok=True) is None, "network:name_collision")
        self.network_pending = True  # Before daemon mutation, including failed/partial creation.
        self.on_change()
        self.docker("network", "create", "--internal", "--label", LABEL + "=" + self.run_id, self.network)
        info = self.inspect("network", self.network)
        require(info.get("Internal") is True and info.get("Labels", {}).get(LABEL) == self.run_id,
                "network:ownership_or_isolation")

    def private_file(self, name, content, mode=0o600):
        if self.private is None:
            self.private = Path(tempfile.mkdtemp(prefix="costflow-auth-" + self.run_id + "-"))
        path = self.private / name
        self.files.append(path)  # Track before write/chmod can fail.
        self.on_change()
        with path.open("x") as stream:
            stream.write(content)
        path.chmod(mode)
        return path

    def create(self, service, image, env, *, publish=None, mounts=(), command=(), diagnose_startup=False,
               startup_redactions=()):
        require(service in contract.TAGS, "container:unknown_service")
        require(not diagnose_startup or (service == "kong" and not publish and not command),
                "startup:diagnostic_scope")
        if service == "kong":
            require(env.get("KONG_PREFIX", KONG_RUNTIME_PREFIX) == KONG_RUNTIME_PREFIX,
                    "kong:private_runtime_prefix")
            env = env | {"KONG_PREFIX": KONG_RUNTIME_PREFIX}
        repository = "registry-1.docker.io/library/postgres" if service == "postgres" else contract.TAGS[service].rsplit(":", 1)[0]
        require(re.fullmatch(re.escape(repository) + r"@sha256:[0-9a-f]{64}", image) is not None,
                "container:immutable_reference_required")
        name = self.network + "-" + service
        require(self.inspect("container", name, absent_ok=True) is None, "container:name_collision")
        self.containers.append((name, self.image_ids[service]))
        self.on_change()
        env_file = self.private_file(service + ".env", "".join(f"{key}={value}\n" for key, value in env.items()))
        uid = "999:999" if service == "postgres" else "1000:1000"
        memory = "768m" if service == "postgres" else "384m"
        args = ["create", "--pull=never", "--platform", "linux/amd64", "--name", name,
                "--label", LABEL + "=" + self.run_id, "--network", self.network,
                "--network-alias", service, "--env-file", str(env_file), "--user", uid,
                "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--memory", memory, "--memory-swap", memory, "--cpus", "1", "--pids-limit", "128",
                "--ulimit", "nofile=256:256", "--restart", "no", "--log-driver", "none",
                "--tmpfs", "/tmp:rw,noexec,nosuid,size=32m,uid=1000,gid=1000"]
        if service == "postgres":
            args.extend(["--tmpfs", "/var/lib/postgresql/data:rw,nosuid,size=512m,uid=999,gid=999",
                         "--tmpfs", "/var/run/postgresql:rw,nosuid,size=8m,uid=999,gid=999"])
        if service == "kong":
            args.extend(["--tmpfs", KONG_RUNTIME_PREFIX + ":" + KONG_RUNTIME_TMPFS])
        if publish:
            args.extend(["--publish", "127.0.0.1::" + str(publish)])
        for path, target in mounts:
            require(self.private is not None and path.parent == self.private and path in self.files,
                    "container:unowned_mount")
            args.extend(["--mount", f"type=bind,src={path},dst={target},readonly"])
        args.extend([image, *command])
        self.docker(*args)
        info = self.inspect("container", name)
        self.require_container(info, service)
        actual_env = dict(item.split("=", 1) for item in info.get("Config", {}).get("Env", []) if "=" in item)
        require(all(actual_env.get(key) == value for key, value in env.items()), service + ":configuration_readback")
        if diagnose_startup:
            self.capture_startup(info, redactions=startup_redactions)
            return None  # A stopped container is diagnostic evidence, never acceptance.
        self.docker("start", name)
        info = self.inspect("container", name)
        require(info.get("State", {}).get("Running") is True, service + ":not_running")
        if publish:
            bindings = info.get("NetworkSettings", {}).get("Ports", {}).get(str(publish) + "/tcp")
            require(isinstance(bindings, list) and len(bindings) == 1
                    and bindings[0].get("HostIp") == "127.0.0.1"
                    and str(bindings[0].get("HostPort", "")).isdigit(), service + ":port_binding")
            port = int(bindings[0]["HostPort"])
            self.ports.append((service, port))
            self.on_change()
            return port
        return None

    def capture_startup(self, info, *, redactions=()):
        self.require_container(info, "kong")
        container_id = info.get("Id", "")
        require(re.fullmatch(r"[0-9a-f]{64}", container_id) is not None
                and (self.network + "-kong", self.image_ids["kong"]) in self.containers
                and info.get("State", {}).get("Running") is False
                and not info.get("HostConfig", {}).get("PortBindings")
                and not any((info.get("NetworkSettings", {}).get("Ports") or {}).values()),
                "startup:owned_unstarted_kong")
        command = ["docker", "--host", "unix:///var/run/docker.sock", "start", "--attach", container_id]
        with deferred_signals():
            process = subprocess.Popen(command, env=clean_env() | {"COSTFLOW_AUTH_RUN_ID": self.run_id},
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True, cwd=ROOT, preexec_fn=clear_child_signals)
            self.startup_observers.append((process, None))
            try:
                created = psutil.Process(process.pid).create_time()
            except psutil.NoSuchProcess:
                created = None
            self.startup_observers[-1] = (process, created)
            self.on_change()
        private_values = (*redactions, self.run_id, str(self.private)) if self.private else (*redactions, self.run_id)
        record = collect_startup(process, stop=lambda: self.stop_startup_observer(process, created),
                                 redactions=private_values)
        final = self.inspect("container", self.network + "-kong")
        self.require_container(final, "kong")
        require(final.get("Id") == container_id, "startup:container_identity_changed")
        state = final.get("State", {})
        record.update({"service": "kong", "container_id": container_id,
                       "container_status": state.get("Status")
                           if state.get("Status") in {"created", "running", "exited", "dead", "restarting", "paused"}
                           else "unknown",
                       "running": state.get("Running") is True,
                       "exit_code": state.get("ExitCode") if type(state.get("ExitCode")) is int else None,
                       "oom_killed": state.get("OOMKilled") is True,
                       "restart_count": final.get("RestartCount")
                           if type(final.get("RestartCount")) is int else None})
        self.startup_diagnostics.append(record)
        self.on_change()

    def stop_startup_observer(self, process, created):
        if process.poll() is None:
            identity = psutil.Process(process.pid)
            require((created is None or identity.create_time() == created)
                    and identity.environ().get("COSTFLOW_AUTH_RUN_ID") == self.run_id
                    and identity.cmdline() == process.args, "cleanup:startup_observer_ownership")
            process.kill()  # SIGKILL cannot be proxied by the Docker CLI.
        process.wait(timeout=5)
        require(not psutil.pid_exists(process.pid), "cleanup:startup_observer_remains")

    def require_container(self, info, service):
        host = info.get("HostConfig", {})
        require(info.get("Image") == self.image_ids[service]
                and info.get("Config", {}).get("Labels", {}).get(LABEL) == self.run_id
                and info.get("Config", {}).get("User") == ("999:999" if service == "postgres" else "1000:1000")
                and host.get("NetworkMode") == self.network and not host.get("Privileged")
                and host.get("ReadonlyRootfs") is True and "ALL" in host.get("CapDrop", [])
                and not host.get("CapAdd") and "no-new-privileges" in host.get("SecurityOpt", [])
                and 0 < host.get("Memory", 0) <= 768 * 1024 * 1024
                and host.get("MemorySwap") == host.get("Memory")
                and 0 < host.get("NanoCpus", 0) <= 1_000_000_000
                and 0 < host.get("PidsLimit", 0) <= 128, service + ":runtime_constraints")
        require(not any(m.get("Type") == "volume" for m in info.get("Mounts", [])),
                service + ":persistent_volume")
        if service == "kong":
            tmpfs = host.get("Tmpfs") or {}
            require("KONG_PREFIX=" + KONG_RUNTIME_PREFIX in info.get("Config", {}).get("Env", [])
                    and set(tmpfs) == {"/tmp", KONG_RUNTIME_PREFIX}
                    and set(tmpfs[KONG_RUNTIME_PREFIX].split(",")) == set(KONG_RUNTIME_TMPFS.split(",")),
                    "kong:runtime_prefix_readback")
            vendor = Path("/usr/local/kong")
            require(all(Path(m.get("Destination", "/")) != vendor
                        and Path(m.get("Destination", "/")) not in vendor.parents
                        and vendor not in Path(m.get("Destination", "/")).parents
                        for m in info.get("Mounts", [])), "kong:vendor_path_masked")
        for mount in info.get("Mounts", []):
            if mount.get("Type") == "bind":
                require(service == "kong" and Path(mount.get("Source", "")) in self.files
                        and mount.get("Destination") == "/etc/kong/rehearsal.json"
                        and mount.get("RW") is False, service + ":unexpected_mount")
        require(set(info.get("NetworkSettings", {}).get("Networks", {})) == {self.network},
                service + ":network_attachment")
        for bindings in (host.get("PortBindings") or {}).values():
            require(all(row.get("HostIp") == "127.0.0.1" for row in bindings), service + ":public_port")

    def owned_endpoint(self, service):
        """Bind an unpublished IPv4 endpoint to the complete owned internal bridge."""
        network = self.inspect("network", self.network)
        require(network.get("Internal") is True and network.get("Driver") == "bridge"
                and network.get("Labels", {}).get(LABEL) == self.run_id
                and re.fullmatch(r"[0-9a-f]{64}", network.get("Id", "")) is not None,
                "relay:network_identity")
        subnets = [ipaddress.ip_network(row["Subnet"]) for row in network.get("IPAM", {}).get("Config", [])
                   if row.get("Subnet") and ipaddress.ip_network(row["Subnet"]).version == 4]
        require(len(subnets) == 1, "relay:ipv4_ipam")
        members = {}
        destination = None
        for name, image in self.containers:
            member_service = name.removeprefix(self.network + "-")
            info = self.inspect("container", name)
            self.require_container(info, member_service)
            require(info.get("Image") == image and info.get("State", {}).get("Running") is True
                    and re.fullmatch(r"[0-9a-f]{64}", info.get("Id", "")) is not None,
                    "relay:container_identity")
            attachment = info["NetworkSettings"]["Networks"][self.network]
            endpoint = network.get("Containers", {}).get(info["Id"], {})
            address = ipaddress.ip_address(attachment.get("IPAddress", ""))
            require(address.version == 4 and address.is_private and not address.is_loopback
                    and address in subnets[0] and address not in (subnets[0].network_address, subnets[0].broadcast_address)
                    and str(address) not in {row.get("Gateway") for row in network["IPAM"]["Config"]}
                    and attachment.get("NetworkID") == network["Id"]
                    and bool(attachment.get("EndpointID"))
                    and endpoint.get("EndpointID") == attachment["EndpointID"]
                    and endpoint.get("IPv4Address") == f"{address}/{attachment.get('IPPrefixLen')}"
                    and attachment.get("IPPrefixLen") == subnets[0].prefixlen
                    and not info["HostConfig"].get("PortBindings")
                    and not any((info["NetworkSettings"].get("Ports") or {}).values()),
                    "relay:private_unpublished_endpoint")
            members[info["Id"]] = name
            if member_service == service:
                destination = {"service": service, "container_id": info["Id"],
                    "network_id": network["Id"], "endpoint_id": attachment["EndpointID"], "ip": str(address)}
        require(len(members) == len(self.containers)
                and set(network.get("Containers", {})) == set(members)
                and destination is not None, "relay:exact_owned_membership")
        return destination

    def verify_relays(self):
        for relay in self.relays:
            require(self.owned_endpoint(relay["service"]) == relay["destination"], "relay:destination_drift")
            process = relay["process"]
            require(process.poll() is None, "relay:process_exited")
            identity = psutil.Process(process.pid)
            require(identity.create_time() == relay["create_time"] and identity.cmdline() == process.args
                    and identity.environ().get("COSTFLOW_AUTH_RUN_ID") == self.run_id,
                    "relay:process_identity")
            listeners = [row.laddr for row in identity.net_connections(kind="inet") if row.status == "LISTEN"]
            require(bool(listeners) and all(row.ip == "127.0.0.1" and row.port == relay["port"]
                    for row in listeners), "relay:owned_loopback_listener")

    def owned_loopback_port(self, service, container_port, *, tls=None):
        require((service, container_port) in self.relay_endpoints, "relay:service_port")
        if tls is not None:
            require(len(tls) == 2 and all(path in self.files and path.parent == self.private
                    and path.is_file() and not path.is_symlink() and path.stat().st_mode & 0o777 == 0o600
                    for path in tls), "tls:owned_private_files")
        destination = self.owned_endpoint(service)
        sock = socket.socket()
        self.sockets.append(sock)
        sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        port = sock.getsockname()[1]
        self.ports.append((service + "-relay", port))
        self.on_change()
        env = clean_env() | {"COSTFLOW_AUTH_RUN_ID": self.run_id, "COSTFLOW_AUTH_FD": str(sock.fileno()),
            "COSTFLOW_RELAY_IP": destination["ip"], "COSTFLOW_RELAY_PORT": str(container_port)}
        if tls is not None:
            env |= {"COSTFLOW_AUTH_TLS_CERT": str(tls[0]), "COSTFLOW_AUTH_TLS_KEY": str(tls[1])}
        with deferred_signals():
            process = subprocess.Popen([sys.executable, "-I", "-B", "-c", LOOPBACK_RELAY_CHILD], env=env,
                cwd=ROOT, pass_fds=(sock.fileno(),), start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.processes.append((process, None))
            self.process_ports[process.pid] = port
            created = psutil.Process(process.pid).create_time()
            self.processes[-1] = (process, created)
            self.relays.append({"service": service, "destination": destination, "container_port": container_port,
                "process": process, "create_time": created, "port": port})
            self.on_change()
        # A new child can briefly expose empty /proc argv and environ after spawn.
        # Wait only for that unreadable pair; every identity guard still follows.
        finish = min(self.deadline or float("inf"), time.monotonic() + 1)
        while time.monotonic() < finish:
            require(process.poll() is None, "relay:process_exited")
            identity = psutil.Process(process.pid)
            require(identity.create_time() == created, "relay:process_identity")
            argv, owner_id = identity.cmdline(), identity.environ().get("COSTFLOW_AUTH_RUN_ID")
            if argv and owner_id is not None:
                break
            require(not argv and owner_id is None, "relay:process_identity")
            time.sleep(min(0.01, max(0, finish - time.monotonic())))
        # The socket was bound/listening before spawn and belongs to both tracked
        # owner and child. Readback binds the actual child rather than a free-port probe.
        self.verify_relays()
        return port

    def start_native(self, service, env, *, tls=None):
        require(not any(key.startswith("COSTFLOW_AUTH_TLS_") for key in env), "tls:caller_configuration")
        if tls is not None:
            require(service in {"business", "admin"} and len(tls) == 2
                    and all(path in self.files and path.parent == self.private
                            and path.is_file() and not path.is_symlink()
                            and path.stat().st_mode & 0o777 == 0o600 for path in tls),
                    "tls:owned_private_files")
            env = env | {"COSTFLOW_AUTH_TLS_CERT": str(tls[0]), "COSTFLOW_AUTH_TLS_KEY": str(tls[1])}
        sock = socket.socket()
        self.sockets.append(sock)
        sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        self.ports.append((service, sock.getsockname()[1]))
        env = {**clean_env(), **env, "COSTFLOW_AUTH_RUN_ID": self.run_id,
               "COSTFLOW_AUTH_SOURCE": str(ROOT), "COSTFLOW_AUTH_FD": str(sock.fileno()),
               "COSTFLOW_AUTH_SERVICE": service}
        with deferred_signals():
            process = subprocess.Popen([sys.executable, "-B", "-c", NATIVE_CHILD], env=env,
                                       cwd=ROOT, pass_fds=(sock.fileno(),), start_new_session=True,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.processes.append((process, None))
            self.process_ports[process.pid] = sock.getsockname()[1]
            created = psutil.Process(process.pid).create_time()
            self.processes[-1] = (process, created)
            self.on_change()
        return sock.getsockname()[1]

    def stop_native(self, process, created):
        require(any(proc is process and stamp == created for proc, stamp in self.processes),
                "cleanup:unregistered_process")
        if process.poll() is None:
            identity = psutil.Process(process.pid)
            require((created is None or identity.create_time() == created)
                    and identity.environ().get("COSTFLOW_AUTH_RUN_ID") == self.run_id
                    and identity.cmdline() == process.args, "cleanup:process_ownership")
            process.terminate()
            try:
                process.wait(timeout=self.command_timeout(2 if self.deadline else 10))
            except subprocess.TimeoutExpired:
                require((created is None or identity.create_time() == created)
                        and identity.environ().get("COSTFLOW_AUTH_RUN_ID") == self.run_id
                        and identity.cmdline() == process.args, "cleanup:process_identity")
                process.kill()
                process.wait(timeout=self.command_timeout(2 if self.deadline else 5))
        require(not psutil.pid_exists(process.pid), "cleanup:process_remains")

    def snapshot(self):
        return {"run_id": self.run_id, "stage": self.stage, "network": self.network,
                "network_creation_attempted": self.network_pending,
                "containers": [{"name": name, "image_id": image} for name, image in self.containers],
                "processes": [{"pid": proc.pid, "create_time": created,
                               "port": self.process_ports.get(proc.pid)} for proc, created in self.processes],
                "ports": [{"service": service, "port": port} for service, port in self.ports],
                "owned_private_directory": None if self.private is None else str(self.private),
                "owned_private_files": [str(path) for path in self.files],
                "loopback_relays": [{"service": r["service"], "destination": r["destination"],
                    "container_port": r["container_port"], "port": r["port"],
                    "pid": r["process"].pid, "create_time": r["create_time"]} for r in self.relays],
                "startup_observers": [{"pid": p.pid, "create_time": created}
                                      for p, created in self.startup_observers],
                "startup_diagnostics": self.startup_diagnostics}

    def cleanup(self):
        errors, diagnostics = [], []
        def note(error):
            callback = getattr(self, "on_cleanup_failure", None)
            if callable(callback) and len(diagnostics) < 16:
                try:
                    diagnostic = callback(error)
                    if type(diagnostic) is dict:
                        diagnostics.append(diagnostic)
                except Exception:
                    pass
        resources = {"processes": [], "containers": [], "network": None, "ports": []}
        with deferred_signals():
            for process, created in reversed(self.startup_observers):
                try:
                    self.stop_startup_observer(process, created)
                except Exception as error:
                    note(error)
                    errors.append("startup_observer_cleanup_failed")
                finally:
                    for stream in (process.stdout, process.stderr):
                        stream.close()
                resources["processes"].append({"pid": process.pid, "create_time": created,
                    "kind": "startup_observer", "absent": not psutil.pid_exists(process.pid)})
            for process, created in reversed(self.processes):
                try:
                    self.stop_native(process, created)
                except Exception as error:
                    note(error)
                    errors.append("process_cleanup_failed")
                resources["processes"].append({"pid": process.pid, "create_time": created,
                    "port": self.process_ports.get(process.pid), "absent": not psutil.pid_exists(process.pid)})
            for sock in self.sockets:
                sock.close()
            for name, image_id in reversed(self.containers):
                record = {"name": name, "image_id": image_id, "absent": False}
                resources["containers"].append(record)
                try:
                    info = self.inspect("container", name, absent_ok=True)
                    if info is not None:
                        record["id"] = info.get("Id")
                        if self.named_volume_request_sha256 is not None and self.cloud_image_expectations_required:
                            require(type(self.cloud_image_expectations) is dict and name in self.cloud_image_expectations,
                                    "cleanup:typed_image_binding_missing")
                            require_cloud_image_binding(info, self.cloud_image_expectations[name])
                        for rows in (info.get("NetworkSettings", {}).get("Ports") or {}).values():
                            for row in rows or []:
                                if row.get("HostIp") == "127.0.0.1" and str(row.get("HostPort", "")).isdigit():
                                    self.ports.append((name, int(row["HostPort"])))
                        require(info.get("Image") == image_id
                                and info.get("Config", {}).get("Labels", {}).get(LABEL) == self.run_id,
                                "cleanup:container_ownership")
                        if self.named_volume_request_sha256 is not None:
                            require(info.get("Config", {}).get("Labels", {}).get("com.costflow.restore.request_sha256")
                                    == self.named_volume_request_sha256
                                    and info.get("Name") == "/" + name
                                    and self.cloud_container_ids.get(name, info.get("Id")) == info.get("Id"),
                                    "cleanup:cloud_container_binding")
                        require(re.fullmatch(r"[0-9a-f]{64}", info.get("Id", "")) is not None,
                                "cleanup:container_id")
                        self.docker("rm", "--force", "--volumes", info["Id"])
                    require(self.inspect("container", name, absent_ok=True) is None,
                            "cleanup:container_remains")
                    record["absent"] = True
                except Exception as error:
                    note(error)
                    errors.append("container_cleanup_failed")
            if self.named_volume_request_sha256 is not None:
                resources["volumes"] = []
                for record in reversed(self.owned_volumes):
                    receipt = {"name": record["name"], "absent": False}
                    resources["volumes"].append(receipt)
                    try:
                        info = self.inspect("volume", record["name"], absent_ok=True)
                        if info is not None:
                            self.require_owned_volume(info, record)
                            require(not record["unexpected_contents"], "volume:unexpected_contents_retained")
                            # No force: Docker must refuse a volume still held by any container.
                            self.docker("volume", "rm", record["name"])
                        require(self.inspect("volume", record["name"], absent_ok=True) is None,
                                "volume:owned_target_remains")
                        receipt["absent"] = True
                    except Exception as error:
                        note(error)
                        errors.append("owned_volume_cleanup_failed")
            if self.network_pending:
                resources["network"] = {"name": self.network, "absent": False}
                try:
                    info = self.inspect("network", self.network, absent_ok=True)
                    if info is not None:
                        resources["network"]["id"] = info.get("Id")
                        require(info.get("Labels", {}).get(LABEL) == self.run_id and info.get("Internal") is True
                                and not info.get("Containers"), "cleanup:network_ownership")
                        require(re.fullmatch(r"[0-9a-f]{64}", info.get("Id", "")) is not None,
                                "cleanup:network_id")
                        self.docker("network", "rm", info["Id"])
                    require(self.inspect("network", self.network, absent_ok=True) is None,
                            "cleanup:network_remains")
                    resources["network"]["absent"] = True
                except Exception as error:
                    note(error)
                    errors.append("network_cleanup_failed")
            # Exact task-generated private files only, never a recursive delete.
            for path in reversed(self.files):
                try:
                    path.unlink()
                except OSError as error:
                    note(error)
                    errors.append("configuration_cleanup_failed")
            if self.private is not None:
                try:
                    self.private.rmdir()
                except OSError as error:
                    note(error)
                    errors.append("configuration_directory_cleanup_failed")
            for service, port in sorted(set(self.ports)):
                closed = port_closed(port)
                resources["ports"].append({"service": service, "host": "127.0.0.1", "port": port,
                                            "closed": closed})
                if not closed:
                    errors.append("loopback_port_remains")
        result = {"complete": not errors, "errors": errors, "resources": resources}
        if diagnostics:
            result["failure_diagnostics"] = diagnostics
        return result


def port_closed(port):
    try:
        with socket.socket() as probe:
            probe.settimeout(0.5)
            return probe.connect_ex(("127.0.0.1", port)) == errno.ECONNREFUSED
    except OSError:
        return False


LOOPBACK_RELAY_CHILD = '''
import asyncio,os,resource,signal,socket
signal.pthread_sigmask(signal.SIG_SETMASK,set())
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
resource.setrlimit(resource.RLIMIT_CPU,(90,90))
resource.setrlimit(resource.RLIMIT_AS,(256*1024**2,256*1024**2))
resource.setrlimit(resource.RLIMIT_NOFILE,(64,64))
os.sched_setaffinity(0,{min(os.sched_getaffinity(0))})
active=set()
async def transfer(reader,writer):
    while chunk:=await asyncio.wait_for(reader.read(65536),30):
        writer.write(chunk)
        await asyncio.wait_for(writer.drain(),5)
    if writer.can_write_eof():
        writer.write_eof()
        await asyncio.wait_for(writer.drain(),5)
async def relay(reader,writer):
    task=asyncio.current_task()
    if len(active)>=8:
        writer.close()
        return
    active.add(task)
    remote=None
    try:
        other,remote=await asyncio.wait_for(asyncio.open_connection(
            os.environ['COSTFLOW_RELAY_IP'],int(os.environ['COSTFLOW_RELAY_PORT'])),3)
        async with asyncio.timeout(60):
            async with asyncio.TaskGroup() as group:
                group.create_task(transfer(reader,remote))
                group.create_task(transfer(other,writer))
    except (OSError,TimeoutError,ExceptionGroup):
        pass
    finally:
        for stream in (writer,remote):
            if stream is not None:
                stream.close()
                try:
                    await asyncio.wait_for(stream.wait_closed(),3)
                except (OSError,TimeoutError):
                    pass
        active.discard(task)
async def main():
    options={}
    if 'COSTFLOW_AUTH_TLS_CERT' in os.environ:
        import ssl
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version=ssl.TLSVersion.TLSv1_2
        context.maximum_version=ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(os.environ['COSTFLOW_AUTH_TLS_CERT'],os.environ['COSTFLOW_AUTH_TLS_KEY'])
        options={'ssl':context,'ssl_handshake_timeout':3,'ssl_shutdown_timeout':3}
    server=await asyncio.start_server(relay,sock=socket.socket(fileno=int(os.environ['COSTFLOW_AUTH_FD'])),**options)
    async with server:
        await server.serve_forever()
asyncio.run(main())
'''


NATIVE_CHILD = '''
import os,resource,signal,socket,sys
signal.pthread_sigmask(signal.SIG_SETMASK, set())
resource.setrlimit(resource.RLIMIT_CPU,(120,120))
resource.setrlimit(resource.RLIMIT_AS,(1024**3,1024**3))
resource.setrlimit(resource.RLIMIT_NOFILE,(256,256))
os.sched_setaffinity(0,{min(os.sched_getaffinity(0))})
sys.path.insert(0,os.environ['COSTFLOW_AUTH_SOURCE'])
import uvicorn,ssl
if os.environ['COSTFLOW_AUTH_SERVICE']=='business':
    from business_api.app import create_app
    from business_api.auth import SupabaseAuthBackend
    from business_api.sessions import PostgresSessionChecker
    from business_api.account_security import PostgresAccountSecurityStore
    app=create_app()
    assert isinstance(app.state.auth_backend,SupabaseAuthBackend)
    assert isinstance(app.state.session_checker,PostgresSessionChecker)
    assert app.state.session_checker.enabled
    assert isinstance(app.state.account_security,PostgresAccountSecurityStore)
else:
    from admin_service.app import app
tls={}
if 'COSTFLOW_AUTH_TLS_CERT' in os.environ:
    tls={'ssl_certfile':os.environ['COSTFLOW_AUTH_TLS_CERT'],'ssl_keyfile':os.environ['COSTFLOW_AUTH_TLS_KEY'],
         'ssl_version':ssl.PROTOCOL_TLS_SERVER,'ssl_ciphers':'ECDHE+AESGCM'}
config=uvicorn.Config(app,host='127.0.0.1',workers=1,limit_concurrency=8,
    timeout_keep_alive=1,timeout_graceful_shutdown=3,access_log=False,log_level='critical',**tls)
config.load()
if tls:
    config.ssl.minimum_version=ssl.TLSVersion.TLSv1_2
    config.ssl.maximum_version=ssl.TLSVersion.TLSv1_3
server=uvicorn.Server(config)
server.run(sockets=[socket.socket(fileno=int(os.environ['COSTFLOW_AUTH_FD']))])
'''


def verify_source(manifest):
    require(sys.platform == "linux" and sys.version_info[:3] == (3, 13, 7), "source:python_platform")
    require(not any(os.environ.get(name) for name in ROUTING), "source:alternate_libpq_routing")
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()
    require(Path.cwd() == ROOT and not git("status", "--porcelain"), "source:cwd_or_dirty")
    subprocess.run(["git", "merge-base", "--is-ancestor", contract.BASE, "HEAD"], cwd=ROOT,
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    require((git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")) ==
            (manifest["approved_runtime_source"]["commit"], manifest["approved_runtime_source"]["tree"]),
            "source:exact_reviewed_identity")
    lock_bytes = (ROOT / "requirements/cloud-locks.json").read_bytes()
    require(hashlib.sha256(lock_bytes).hexdigest() == LOCK_MANIFEST_SHA, "source:approved_lock_manifest")
    locks = json.loads(lock_bytes)
    for name, digest in locks["sha256"].items():
        require(hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == digest, "source:lock_drift")
    for name in ("cloud-build.lock", "cloud-dev.lock"):
        for line in (ROOT / "requirements" / name).read_text().splitlines():
            if not line or line[0].isspace() or line.startswith("#"):
                continue
            req = Requirement(line.removesuffix("\\").strip())
            if req.marker is None or req.marker.evaluate():
                require(req.specifier.contains(importlib.metadata.version(req.name)), "source:dependency_drift")
    return {"head": git("rev-parse", "HEAD"), "tree": git("rev-parse", "HEAD^{tree}"),
            "python": sys.executable, "python_version": "3.13.7",
            "lock_manifest_sha256": hashlib.sha256((ROOT / "requirements/cloud-locks.json").read_bytes()).hexdigest()}


def local_images(manifest):
    inspector = OwnedStack({})
    result = {}
    for name, image in manifest["images"].items():
        reference = image_reference(name, image)
        info = inspector.inspect("image", reference)
        require(info.get("Os") == "linux" and info.get("Architecture") == "amd64"
                and reference in info.get("RepoDigests", [])
                and re.fullmatch(r"sha256:[0-9a-f]{64}", info.get("Id", "")), name + ":image_identity")
        allowed_volumes = {"/tmp"}
        if name == "postgres":
            require(info["Id"] == PG_ID, "postgres:image_id")
            allowed_volumes |= {"/var/lib/postgresql/data", "/var/run/postgresql"}
        if name == "kong":
            allowed_volumes.add(KONG_RUNTIME_PREFIX)
        require(set(info.get("Config", {}).get("Volumes") or {}) <= allowed_volumes,
                name + ":unexpected_declared_volume")
        result[name] = info["Id"]
    return result


def kong_config(anon, service):
    # JSON is valid YAML and avoids interpolation/quoting ambiguity for generated keys.
    return json.dumps({"_format_version": "3.0", "_transform": True,
        "consumers": [{"username": "synthetic-anon", "keyauth_credentials": [{"key": anon}]},
                      {"username": "synthetic-service", "keyauth_credentials": [{"key": service}]}],
        "services": [{"name": name, "url": url, "routes": [{"name": name, "paths": [path],
                       "strip_path": True}], "plugins": [{"name": "key-auth", "config": {
                       "key_names": ["apikey"], "hide_credentials": False}}]}
                     for name, url, path in [("auth", "http://gotrue:9999/", "/auth/v1/"),
                                             ("rest", "http://postgrest:3000/", "/rest/v1/")]]})


def dsn(port, role, password):
    return f"postgresql://{role}:{quote(password, safe='')}@127.0.0.1:{port}/costflow_shadow?connect_timeout=5"


def database_seed(port, passwords):
    import psycopg
    from psycopg import sql
    admin = dsn(port, "postgres", passwords["postgres"])
    with psycopg.connect(admin) as connection:
        require(connection.execute("select current_database(),current_user,current_setting('server_version_num')").fetchone()
                == ("costflow_shadow", "postgres", "150008"), "postgres:server_identity")
        require(connection.execute("select count(*) from pg_tables where schemaname='public'").fetchone()[0] == 0,
                "postgres:not_empty")
        for role in ("costflow_business", "supabase_auth_admin", "authenticator"):
            connection.execute(sql.SQL("create role {} login nosuperuser nocreatedb nocreaterole noreplication nobypassrls password {}").format(
                sql.Identifier(role), sql.Literal(passwords[role])))
        connection.execute("alter role authenticator noinherit")
        for role in ("anon", "authenticated", "service_role"):
            connection.execute(sql.SQL("create role {} nologin nosuperuser nobypassrls").format(sql.Identifier(role)))
        connection.execute("create schema auth authorization supabase_auth_admin")
        connection.execute("alter role supabase_auth_admin set search_path=auth,public")
        connection.execute("create extension pgcrypto")
    env = {**clean_env(), "COSTFLOW_TEST_POSTGRES_DSN": dsn(port, "costflow_business", passwords["costflow_business"]),
           "COSTFLOW_TEST_POSTGRES_ADMIN_DSN": admin}
    # Existing synthetic baseline +060 fixture, then all numbered migrations
    # through086. Initialization only; no migration/rollback/performance gate.
    seed_child = "import os,resource;resource.setrlimit(resource.RLIMIT_CPU,(90,90));resource.setrlimit(resource.RLIMIT_AS,(1024**3,1024**3));from scripts.phase9_synthetic_migration_rehearsal import seed_database,baseline_declarations;seed_database(os.environ['COSTFLOW_TEST_POSTGRES_ADMIN_DSN'],os.environ['COSTFLOW_TEST_POSTGRES_DSN'],baseline_declarations())"
    completed = subprocess.run([sys.executable, "-B", "-c", seed_child], cwd=ROOT, env=env,
                               capture_output=True, timeout=120)
    require(completed.returncode == 0, "postgres:retained_seed_failed")
    with psycopg.connect(admin) as connection:
        # Replace only this owned DB's abbreviated seeded session table, before
        # provider/users exist; use canonical shipping schema and runtime ACLs.
        connection.execute("drop table public.cloud_sessions")
        connection.execute((ROOT / "admin_service/schema.sql").read_text())
        connection.execute((ROOT / "business_api/sql/032_runtime_role_acl_closure.sql").read_text())
        connection.execute("grant anon,authenticated,service_role to authenticator")
        connection.execute("grant usage on schema public to authenticator,anon,authenticated")
        connection.execute("create policy rehearsal_service_sessions on public.cloud_sessions for all to service_role using (true) with check (true)")
        require(connection.execute("select count(*) from cloud_sessions").fetchone()[0] == 0, "postgres:session_seed_present")
    return admin


def kong_environment():
    return {"KONG_DATABASE": "off", "KONG_PREFIX": KONG_RUNTIME_PREFIX,
            "KONG_DECLARATIVE_CONFIG": "/etc/kong/rehearsal.json",
            "KONG_PLUGINS": "key-auth", "KONG_PROXY_LISTEN": "0.0.0.0:8000",
            "KONG_ADMIN_LISTEN": "off", "KONG_NGINX_WORKER_PROCESSES": "1",
            "KONG_PROXY_ACCESS_LOG": "/dev/null", "KONG_PROXY_ERROR_LOG": "/dev/null"}


def diagnose_kong(stack, manifest):
    stack.set_stage("kong_startup_diagnostic")
    stack.create_network()
    secret = secrets.token_urlsafe(48)
    anon, service = jwt(secret, "anon"), jwt(secret, "service_role")
    config = stack.private_file("kong.json", kong_config(anon, service), 0o444)
    # Kong's main nginx template uses PROXY_ERROR_LOG. Redirect only this
    # no-traffic diagnostic's error stream into bounded private pipes; none is
    # persisted by Docker (--log-driver none), and ordinary startup is unchanged.
    env = kong_environment() | {"KONG_PROXY_ERROR_LOG": "/dev/stderr"}
    stack.create("kong", image_reference("kong", manifest["images"]["kong"]), env,
                 mounts=[(config, "/etc/kong/rehearsal.json")], diagnose_startup=True,
                 startup_redactions=(secret, anon, service))
    return {"startup": stack.startup_diagnostics, "scope": "single_kong_first_start_no_upstream_services",
            "wall_seconds_limit": STARTUP_SECONDS, "combined_bytes_limit": STARTUP_BYTES,
            "diagnostic_error_destination": "private_stderr_pipe"}


async def wait_http(client, path, *, headers=None):
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        try:
            response = await client.get(path, headers=headers, follow_redirects=False)
            if response.status_code == 200:
                return response
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.25)
    raise contract.RehearsalBlocked("readiness:http_timeout")


def start_providers(stack, manifest, passwords, secret, anon, service):
    refs = {name: image_reference(name, image) for name, image in manifest["images"].items()}
    stack.set_stage("provider_starting")
    config = stack.private_file("kong.json", kong_config(anon, service), 0o444)
    stack.create("kong", refs["kong"], kong_environment(), mounts=[(config, "/etc/kong/rehearsal.json")])
    gateway_port = stack.owned_loopback_port("kong", 8000)
    gateway = f"http://127.0.0.1:{gateway_port}"
    stack.create("gotrue", refs["gotrue"], {"GOTRUE_API_HOST": "0.0.0.0", "GOTRUE_API_PORT": "9999",
        "API_EXTERNAL_URL": gateway + "/auth/v1", "GOTRUE_SITE_URL": gateway,
        "GOTRUE_DB_DRIVER": "postgres", "GOTRUE_DB_NAMESPACE": "auth",
        "GOTRUE_DB_DATABASE_URL": f"postgres://supabase_auth_admin:{passwords['supabase_auth_admin']}@postgres:5432/costflow_shadow",
        "GOTRUE_JWT_SECRET": secret, "GOTRUE_JWT_ADMIN_ROLES": "service_role",
        "GOTRUE_JWT_AUD": "authenticated", "GOTRUE_JWT_DEFAULT_GROUP_NAME": "authenticated",
        "GOTRUE_JWT_EXP": "900", "GOTRUE_DISABLE_SIGNUP": "true",
        "GOTRUE_EXTERNAL_EMAIL_ENABLED": "true", "GOTRUE_MAILER_AUTOCONFIRM": "true"})
    stack.create("postgrest", refs["postgrest"], {
        "PGRST_DB_URI": f"postgres://authenticator:{passwords['authenticator']}@postgres:5432/costflow_shadow",
        "PGRST_DB_SCHEMAS": "public", "PGRST_DB_ANON_ROLE": "anon", "PGRST_JWT_SECRET": secret,
        "PGRST_DB_POOL": "2", "PGRST_SERVER_HOST": "0.0.0.0", "PGRST_SERVER_PORT": "3000"})
    return gateway


async def exercise_stack(stack, manifest, *, compatibility_probe, synthetic_restore_tls=False,
                         fresh_target=None):
    import psycopg
    passwords = {role: secrets.token_hex(24) for role in
                 ("postgres", "costflow_business", "supabase_auth_admin", "authenticator")}
    secret = secrets.token_hex(32)
    anon, service = jwt(secret, "anon"), jwt(secret, "service_role")
    refs = {name: image_reference(name, image) for name, image in manifest["images"].items()}
    stack.set_stage("postgres_starting")
    stack.create_network()
    stack.create("postgres", refs["postgres"], {"POSTGRES_USER": "postgres",
                        "POSTGRES_PASSWORD": passwords["postgres"], "POSTGRES_DB": "costflow_shadow",
                        "POSTGRES_HOST_AUTH_METHOD": "scram-sha-256"})
    port = stack.owned_loopback_port("postgres", 5432)
    for _ in range(80):
        try:
            with psycopg.connect(dsn(port, "postgres", passwords["postgres"])):
                break
        except psycopg.OperationalError:
            await asyncio.sleep(0.25)
    else:
        raise contract.RehearsalBlocked("postgres:ready_timeout")
    stack.set_stage("synthetic_database_initialization")
    stack.verify_relays()
    admin_dsn = database_seed(port, passwords)
    gateway = start_providers(stack, manifest, passwords, secret, anon, service)
    stack.set_stage("provider_readiness")
    stack.verify_relays()
    async with httpx.AsyncClient(base_url=gateway, trust_env=False, timeout=5) as client:
        await wait_http(client, "/auth/v1/health", headers={"apikey": anon})
        for key in (None, "invalid-synthetic-key"):
            response = await client.get("/auth/v1/health", headers={} if key is None else {"apikey": key})
            require(response.status_code == 401, "kong:key_rejection")
        response = await wait_http(client, "/rest/v1/cloud_sessions", headers={"apikey": service,
                                   "Authorization": "Bearer " + service})
        require(response.json() == [], "postgrest:not_empty")
        with psycopg.connect(admin_dsn) as connection:
            require(connection.execute("select data_type from information_schema.columns where table_schema='auth' and table_name='users' and column_name='id'").fetchone()
                    == ("uuid",), "gotrue:schema_compatibility")
            require(connection.execute("select count(*) from auth.users").fetchone()[0] == 0, "gotrue:not_empty")
            require(connection.execute("select data_type from information_schema.columns where table_schema='public' and table_name='cloud_sessions' and column_name='session_id'").fetchone()
                    == ("uuid",), "postgres:shipping_session_schema")
        if compatibility_probe:
            return {"compatibility_probe": "passed", "real_auth_accepted": False}
        stack.set_stage("native_services_starting")
        common = {"SUPABASE_URL": gateway, "INTERNAL_EMAIL_DOMAIN": "costflow.local"}
        business_env = {**common, "SUPABASE_ANON_KEY": anon,
            "BUSINESS_DB_DSN": dsn(port, "costflow_business", passwords["costflow_business"]),
            "BUSINESS_API_ENVIRONMENT": "development", "BUSINESS_API_ACTIVE_SESSION_ENFORCEMENT_ENABLED": "true",
            "BUSINESS_API_POSTGRES_ASYNC_POOL_MAX_SIZE": "2", "BUSINESS_API_POSTGRES_READ_POOL_MAX_SIZE": "2"}
        admin_env = {**common, "SERVICE_ROLE_KEY": service}
        business_port = stack.start_native("business", business_env)
        admin_port = stack.start_native("admin", admin_env)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{business_port}", trust_env=False, timeout=5) as business:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{admin_port}", trust_env=False, timeout=5) as admin:
                require((await wait_http(business, "/health")).json().get("configured") is True, "business:not_configured")
                require((await wait_http(admin, "/health")).json().get("configured") is True, "admin:not_configured")

                session_dsn = admin_dsn
                async def read_session(user_id, session_id):
                    with psycopg.connect(session_dsn) as connection:
                        connection.execute("set transaction read only")
                        row = connection.execute("select user_id::text,revoked_at is not null from public.cloud_sessions where user_id=%s and session_id=%s", (user_id, session_id)).fetchone()
                    return None if row is None else {"user_id": row[0], "revoked": row[1]}

                stack.set_stage("auth_session_protocol")
                stack.verify_relays()
                from contextlib import AsyncExitStack
                async with AsyncExitStack() as clients:
                    options = {}
                    recovery = {}
                    if synthetic_restore_tls or fresh_target is not None:
                        from scripts.real_auth_recovery import recover_active_session
                        async def checkpoint(user_id, identity, token):
                            nonlocal session_dsn
                            if fresh_target is not None:
                                from scripts.real_auth_recovery import restore_fresh_cluster
                                session_dsn, target_gateway = await restore_fresh_cluster(stack, fresh_target,
                                    manifest, passwords, secret, anon, service, admin_dsn, recovery)
                                target_business_env = business_env | {"SUPABASE_URL": target_gateway,
                                    "BUSINESS_DB_DSN": dsn(int(urlsplit(session_dsn).port),
                                        "costflow_business", passwords["costflow_business"])}
                                target_admin_env = admin_env | {"SUPABASE_URL": target_gateway}
                                gateway_client = await clients.enter_async_context(httpx.AsyncClient(
                                    base_url=target_gateway, trust_env=False, timeout=5))
                                return await recover_active_session(fresh_target, admin_dsn=session_dsn,
                                    business_env=target_business_env, admin_env=target_admin_env,
                                    gateway=gateway_client, anon=anon, service=service, user_id=user_id,
                                    identity=identity, token=token, clients=clients, receipt=recovery,
                                    database_restored=True)
                            return await recover_active_session(stack, admin_dsn=admin_dsn,
                                business_env=business_env, admin_env=admin_env, gateway=client,
                                anon=anon, service=service, user_id=user_id, identity=identity,
                                token=token, clients=clients, receipt=recovery)
                        options["on_active_session"] = checkpoint
                    result = await contract.protocol(client, anon_key=anon, service_key=service,
                        identity=contract.SyntheticIdentity(), read_session=read_session,
                        business_client=business, admin_client=admin,
                        invalid_token_contract=contract.CONTAINER_INVALID_TOKEN_CONTRACT, **options)
                    if synthetic_restore_tls or fresh_target is not None:
                        from scripts.real_auth_recovery import verify_restored_revocation
                        if fresh_target is None:
                            recovery.update(verify_restored_revocation(admin_dsn))
                        else:
                            from scripts.real_auth_recovery import verify_fresh_revocation
                            fresh_target.verify_relays()
                            stack.verify_relays()
                            recovery.update(verify_fresh_revocation(fresh_target, session_dsn, stack, admin_dsn,
                                source_id=recovery["source_system_identifier"], target_id=recovery["target_system_identifier"]))
                        result["synthetic_recovery"] = recovery
                    return result


def execute(manifest, output, *, compatibility_probe=False, diagnose_kong_startup=False,
            synthetic_restore_tls=False, synthetic_fresh_cluster=False):
    require(not diagnose_kong_startup or compatibility_probe, "startup:explicit_probe_required")
    require(not synthetic_restore_tls or (not compatibility_probe and not diagnose_kong_startup
            and manifest.get("synthetic_restore_tls_approved") is True), "recovery:explicit_approval_required")
    require(not synthetic_fresh_cluster or (not compatibility_probe and not diagnose_kong_startup
            and not synthetic_restore_tls and manifest.get("synthetic_fresh_cluster_approved") is True),
            "fresh_cluster:explicit_approval_required")
    pending = manifest_blockers(manifest, compatibility_probe=compatibility_probe)
    require(not pending, "manifest:unresolved_or_unapproved")
    source = verify_source(manifest)
    image_ids = local_images(manifest)  # Local inspect only; never a pull.
    headroom = None
    if synthetic_fresh_cluster:
        from scripts.real_auth_recovery import fresh_headroom
        headroom = fresh_headroom()  # Before any owner/network/container mutation.
        started = time.monotonic()
        prior_alarm = signal.getitimer(signal.ITIMER_REAL)[0]
        deadline = min(started + MAX_SECONDS, started + prior_alarm) if prior_alarm > 0 else started + MAX_SECONDS
        require(deadline - started > 120, "runtime:cleanup_reserve_unavailable")
    output = output.resolve()
    require(output != ROOT and ROOT not in output.parents, "evidence:outside_repository_required")
    output.mkdir(parents=True, exist_ok=False)
    stack = OwnedStack(image_ids)
    target = OwnedStack(image_ids) if synthetic_fresh_cluster else None
    if target is not None:
        stack.deadline = target.deadline = deadline
    receipt = {"source": source, "image_ids": image_ids, "run_id": stack.run_id,
               "owned_resource_plan": {"network": "cf-auth-" + stack.run_id,
                   "containers": ["cf-auth-" + stack.run_id + "-" + name
                                  for name in (("kong",) if diagnose_kong_startup else contract.TAGS)]},
               "real_auth_accepted": False, "status": "running"}
    if target is not None:
        receipt["fresh_cluster_bounds"] = headroom
        receipt["synthetic_fresh_cluster_accepted"] = False
        receipt["owned_resource_plan"]["target"] = {"run_id": target.run_id, "network": target.network,
            "containers": [target.network + "-" + name for name in contract.TAGS]}
    (output / "result.json").write_text(json.dumps(receipt, indent=2))
    def journal():
        temporary = output / "owned-resources.next.json"
        owned = stack.snapshot()
        if target is not None:
            owned["fresh_cluster_target"] = target.snapshot()
        temporary.write_text(json.dumps(owned, indent=2))
        temporary.replace(output / "owned-resources.json")
    stack.on_change = journal
    if target is not None:
        target.on_change = journal
    journal()  # Sanitized recovery identity exists before first service mutation.
    try:
        if target is not None:
            from scripts.real_auth_recovery import fresh_signals
            timer = fresh_signals(deadline)
        else:
            timer = bounded_signals()
        with timer:
            try:
                if diagnose_kong_startup:
                    receipt["diagnostic"] = diagnose_kong(stack, manifest)
                    receipt["status"] = "startup_diagnostic_complete"
                else:
                    options = {"synthetic_restore_tls": True} if synthetic_restore_tls else {}
                    if target is not None:
                        options["fresh_target"] = target
                    receipt["protocol"] = asyncio.run(exercise_stack(stack, manifest,
                        compatibility_probe=compatibility_probe, **options))
                    if target is not None:
                        from scripts.real_auth_recovery import FRESH_PROOF_FIELDS
                        proof = receipt["protocol"].get("synthetic_recovery", {})
                        require(all(proof.get(field) is True for field in FRESH_PROOF_FIELDS)
                            and proof.get("tls_versions") == ["TLSv1.2", "TLSv1.3"], "fresh_cluster:incomplete_proof")
                    receipt["status"] = "compatibility_probe_passed" if compatibility_probe else "protocol_passed"
            finally:
                if target is None:
                    receipt["cleanup"] = stack.cleanup()
                else:
                    # Reserve the remainder of the one overall bound; interruption
                    # cannot prevent attempting source cleanup after target failure.
                    with deferred_signals():
                        signal.setitimer(signal.ITIMER_REAL, max(0.001, deadline - time.monotonic()))
                        results = {}
                        for name, owner in (("target", target), ("source", stack)):
                            owner.cleanup_mode = True
                            try:
                                results[name] = owner.cleanup()
                            except BaseException:
                                results[name] = {"complete": False, "errors": ["owner_cleanup_failed"]}
                            absent = all(not path.exists() for path in owner.files)
                            directory_absent = owner.private is None or not owner.private.exists()
                            results[name]["private_files_absent"] = absent
                            results[name]["private_directory_absent"] = directory_absent
                            results[name]["complete"] = results[name].get("complete") is True and absent and directory_absent
                        results["overall_deadline_met"] = time.monotonic() <= deadline
                        results["complete"] = results["overall_deadline_met"] and all(
                            results[name]["complete"] for name in ("source", "target"))
                        receipt["cleanup"] = results
    except BaseException as error:
        # Only our fixed stage/code errors are safe to retain; foreign exceptions
        # (including database/HTTP/process diagnostics) get a constant category.
        receipt["status"] = "failed"
        receipt["failure"] = str(error) if isinstance(error, contract.RehearsalBlocked) else "runtime:execution_failed"
        if synthetic_restore_tls or synthetic_fresh_cluster:
            from scripts.real_auth_recovery import SnapshotMismatch
            if isinstance(error, SnapshotMismatch):
                receipt["snapshot_mismatch"] = error.evidence
    receipt["last_stage"] = getattr(stack, "stage", "unknown")
    if target is not None:
        receipt["fresh_target_last_stage"] = getattr(target, "stage", "unknown")
    receipt["real_auth_accepted"] = ("failure" not in receipt and receipt["status"] == "protocol_passed"
                                     and receipt.get("cleanup", {}).get("complete") is True)
    if synthetic_restore_tls:
        receipt["synthetic_restore_tls_accepted"] = receipt["real_auth_accepted"] and bool(
            receipt.get("protocol", {}).get("synthetic_recovery"))
    if synthetic_fresh_cluster:
        receipt["synthetic_fresh_cluster_accepted"] = receipt["real_auth_accepted"]
    if not receipt.get("cleanup", {}).get("complete"):
        receipt["status"] = "cleanup_incomplete"
    if stack.private is not None and stack.private.exists():
        receipt["owned_private_configuration_directory"] = str(stack.private)
    (output / "result.json").write_text(json.dumps(receipt, indent=2))
    return receipt
