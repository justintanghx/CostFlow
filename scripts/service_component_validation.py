"""Bounded Linux component checks; no native-chain, PostgreSQL or release authority.

The public entry lives in cloud_dev. This file also supplies the read-only
container payload, so its top-level imports use only the standard library.
"""
from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import re
import shutil
import signal
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

SERVICES = ("business_api", "admin_service", "ai_gateway")
TOTAL_SECONDS = 1200
CLEANUP_SECONDS = 60
CAPTURE_BYTES = 2 * 1024**2
SERVER_CAPTURE_BYTES = 64 * 1024
SOURCE_LABEL = "com.costflow.source."
COMPONENT_LABEL = "com.costflow.component."


class ComponentBlocked(RuntimeError):
    """Only fixed, nonprivate classifications may leave the entry."""


def require(ok, code):
    if not ok:
        raise ComponentBlocked(code)


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def external_bytes(path, root, maximum):
    path = Path(path).absolute()
    require(path == path.resolve() and not any(p.is_symlink() for p in (path, *path.parents))
            and root.resolve() not in (path, *path.parents) and path.is_file(), "external_input_path")
    require(0 < path.stat().st_size <= maximum, "external_input_size")
    with path.open("rb") as stream:
        raw = stream.read(maximum + 1)
    require(0 < len(raw) <= maximum, "external_input_size")
    return raw


def approved_ca(args, root):
    fields = (args.ca_file, args.ca_sha256, args.ca_der_sha256, args.ca_authorization)
    if not args.trust_existing_proxy_ca:
        require(not any(fields), "ca_explicit_switch_required")
        return None
    require(all(fields), "ca_current_task_authorization_and_fingerprints_required")
    note = args.ca_authorization
    require(isinstance(note, str) and len(note) <= 512
            and re.fullmatch(r"current-task:[A-Za-z0-9_-]{3,80}:.{12,}", note) is not None
            and all(c.isprintable() for c in note), "ca_current_task_authorization_description_required")
    require(all(re.fullmatch(r"[0-9a-f]{64}", h) for h in (args.ca_sha256, args.ca_der_sha256)),
            "ca_fingerprint_format")
    raw = external_bytes(args.ca_file, root, 16 * 1024)
    require(sha256(raw) == args.ca_sha256, "ca_pem_fingerprint_mismatch")
    require(re.fullmatch(rb"-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\r\n]+\s*"
                         rb"-----END CERTIFICATE-----\s*", raw) is not None, "ca_single_public_certificate_required")
    der = ssl.PEM_cert_to_DER_cert(raw.decode("ascii"))
    require(sha256(der) == args.ca_der_sha256, "ca_der_fingerprint_mismatch")
    # Parsing without opening a socket rejects malformed or untrusted input bytes.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=raw.decode("ascii"))
    require(len(context.get_ca_certs(binary_form=True)) == 1, "ca_single_root_required")
    return {"pem": raw, "pem_sha256": args.ca_sha256, "der_sha256": args.ca_der_sha256,
            "authorization_sha256": sha256(note.encode()), "additional_ca_count": 1}


def build_proxy_config(path, root):
    """Transfer only an existing credential-free default proxy; never auths."""
    if path is None:
        return {}
    value = json.loads(external_bytes(path, root, 64 * 1024))
    require(isinstance(value, dict), "proxy_config_object_required")
    default = value.get("proxies", {}).get("default")
    require(isinstance(default, dict) and bool(default)
            and set(default) <= {"httpProxy", "httpsProxy", "noProxy"}, "proxy_default_scope")
    for key, item in default.items():
        require(isinstance(item, str) and 0 < len(item) <= 2048
                and all(c.isprintable() for c in item), "proxy_value_bound")
        if key != "noProxy":
            parsed = urlsplit(item)
            require(parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username
                    and not parsed.password and not parsed.query and not parsed.fragment
                    and parsed.path in {"", "/"}, "proxy_credentials_or_routing_refused")
        else:
            require(re.fullmatch(r"[A-Za-z0-9*_.:,/\-]+", item), "proxy_bypass_scope")
    return {"proxies": {"default": default}}


def plan(args, root):
    from scripts import service_build_inputs, verify_service_build_locks

    require(all(re.fullmatch(r"[0-9a-f]{40}", value or "")
                for value in (args.expected_commit, args.expected_tree)), "source_pin_format")
    require(not args.execute or args.output is not None, "execute_fresh_output_required")
    ca = approved_ca(args, root)
    proxies = build_proxy_config(args.build_proxy_config, root)
    inputs_only = getattr(args, "mode", "three-components") == "ai-inputs"
    services = []
    for service in (("ai_gateway",) if inputs_only else SERVICES):
        identity = service_build_inputs.verified_inputs(root / service)
        closure = verify_service_build_locks.verify_service(root, service)
        services.append({"service": service, "base": identity, "closure": closure["targets"],
                         "dockerfile_sha256": sha256((root / service / "Dockerfile").read_bytes()),
                         "checks": ["active_pins", "pip_check", "import"]
                         + (["health", "uvicorn_cli_shutdown"] if service != "ai_gateway" else [])})
    report = {"schema": "costflow.service_components.v1", "status": "planned",
            "source": {"commit": args.expected_commit, "tree": args.expected_tree, "verified": False},
            "services": services, "execution": "explicit_execute_required", "plan_network_calls": 0,
            "runtime_network": "none", "runtime_client_config": "empty",
            "build_proxy": "existing_default_only" if proxies else "none",
            "ca": {k: v for k, v in ca.items() if k != "pem"} if ca else {"additional_ca_count": 0},
            "ca_authority": "caller_must_have_current_task_approval; flags_and_history_do_not_grant_authority",
            "limits": {"total_seconds": TOTAL_SECONDS, "cleanup_reserved_seconds": CLEANUP_SECONDS,
                       "build_seconds": 180, "build_memory_mib": 1024, "build_cpus": 1,
                       "command_capture_bytes_per_stream": CAPTURE_BYTES,
                       "server_capture_bytes": SERVER_CAPTURE_BYTES, "container_pids": 64},
            "qualification": {"native_chain": False, "windows": False, "release": False}}
    if inputs_only:
        from scripts import ai_database_validation

        pg = json.loads((root / ai_database_validation.MANIFEST).read_bytes())["images"]["postgres"]
        require(pg["repository"] + "@" + pg["digest"] == ai_database_validation.PG_REF
                and pg["local_image_id"] == ai_database_validation.PG_ID
                and pg["observed_server_version_num"] == 150008, "postgres_reviewed_manifest_drift")
        report.update(mode="ai-inputs", postgres_input={"reference": ai_database_validation.PG_REF,
            "image_id": ai_database_validation.PG_ID, "platform": "linux/amd64",
            "policy": "exact_cached_identity_or_one_bounded_official_pull; no_alias_or_fallback",
            "pull_seconds": 180}, database_started=False, ai_lifespan_started=False)
    return report


def derived_recipe(root, service, run_id, ca):
    from scripts import service_build_inputs, ten_service_cloud_ci

    directory = root / service
    identity = service_build_inputs.verified_inputs(directory)
    raw = (directory / "Dockerfile").read_text()
    adapted = ten_service_cloud_ci.recipe(raw, identity["immutable_ref"], run_id,
        base_lock=json.loads((directory / "build-lock.json").read_bytes()),
        base_manifest=(directory / "base-image.manifest.json").read_bytes())
    from scripts.real_auth_stack import LABEL

    adapted = adapted.replace(f'LABEL {ten_service_cloud_ci.LABEL}="{run_id}"',
                              f'LABEL {ten_service_cloud_ci.LABEL}="{run_id}" {LABEL}="{run_id}"', 1)
    # Always remove the caller-overridable index; the frozen source stays intact.
    adapted = adapted.replace("${PIP_INDEX_URL}", "https://pypi.org/simple")
    if ca:
        require(adapted.count("RUN python -c ") == 1 and adapted.count("--isolated install ") == 1,
                "ca_recipe_shape_changed")
        payload = base64.b64encode(ca["pem"]).decode("ascii")
        guard = ("import base64,hashlib,pathlib,ssl; p=pathlib.Path('$cf_bundle'); "
                 f"raw=base64.b64decode('{payload}'); "
                 f"assert hashlib.sha256(raw).hexdigest()=='{ca['pem_sha256']}'; "
                 f"assert hashlib.sha256(ssl.PEM_cert_to_DER_cert(raw.decode())).hexdigest()=='{ca['der_sha256']}'; "
                 "p.write_bytes(pathlib.Path('/etc/ssl/certs/ca-certificates.crt').read_bytes()+b'\\n'+raw)")
        adapted = adapted.replace("RUN python -c ", "RUN cf_bundle=$(mktemp /tmp/costflow-build-ca.XXXXXX) "
            "; trap 'rm -f \"$cf_bundle\"' EXIT HUP INT TERM; python -c \"" + guard + "\" && python -c ", 1)
        adapted = adapted.replace("--isolated install ", '--isolated install --cert "$cf_bundle" ', 1)
    labels = {"original-dockerfile-sha256": sha256(raw.encode()), "release-qualified": "false",
              "ca-pem-sha256": ca["pem_sha256"] if ca else "none",
              "ca-der-sha256": ca["der_sha256"] if ca else "none",
              "additional-ca-count": "1" if ca else "0"}
    adapted += "\nLABEL " + " ".join(f'{COMPONENT_LABEL}{key}="{value}"' for key, value in labels.items()) + "\n"
    return adapted.encode()


def uvicorn_shutdown_verdict(record):
    expected = {"SIGTERM": -15, "SIGINT": 0}
    return bool(record.get("uvicorn_version") == "0.34.0" and record.get("cli_single_worker") is True
        and record.get("requested_signal") in expected
        and record.get("child_returncode") == expected[record["requested_signal"]]
        and all(record.get(k) is True for k in ("health_passed", "signal_sent", "startup_complete",
            "shutdown_complete", "finished_server_process", "child_reaped", "child_identity_gone", "capture_complete"))
        and all(record.get(k) is False for k in ("shutdown_error", "shutdown_timeout", "forced_kill", "capture_limit_reached"))
        and record.get("process_group_remaining") == [] and record.get("process_group_read_errors") == 0)


def proc_identity(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return {"pid": pid, "pgrp": int(fields[2]), "starttime_ticks": int(fields[19])}
    except FileNotFoundError:
        return None


def observe_group(pgrp):
    members, errors = [], 0
    for path in Path("/proc").iterdir():
        if path.name.isdigit():
            try:
                identity = proc_identity(int(path.name))
                if identity and identity["pgrp"] == pgrp:
                    members.append(identity)
            except (OSError, ValueError, IndexError):
                errors += 1
    return sorted(members, key=lambda value: value["pid"]), errors


def server_file_limit():
    import resource

    resource.setrlimit(resource.RLIMIT_FSIZE, (SERVER_CAPTURE_BYTES, SERVER_CAPTURE_BYTES))


def check_uvicorn_health_shutdown(argv, *, cwd=None, requested_signal=signal.SIGTERM,
                                  shutdown_wait_seconds=3, port=8080, env=None):
    require(sys.platform == "linux", "uvicorn_linux_required")
    try:
        version = importlib.metadata.version("uvicorn")
    except importlib.metadata.PackageNotFoundError:
        raise ComponentBlocked("uvicorn_package_missing") from None
    require(version == "0.34.0", "fixed_uvicorn_version_drift")
    require(requested_signal in {signal.SIGTERM, signal.SIGINT} and 0 < shutdown_wait_seconds <= 3
            and isinstance(port, int) and 0 < port < 65536, "uvicorn_check_bounds")
    require(argv[:3] == [sys.executable, "-m", "uvicorn"] and "--workers" not in argv
            and argv[-4:] == ["--host", "127.0.0.1", "--port", str(port)], "uvicorn_cli_single_worker_required")
    record = {"uvicorn_version": version, "cli_single_worker": True,
              "requested_signal": signal.Signals(requested_signal).name, "health_passed": False,
              "signal_sent": False, "shutdown_timeout": False, "forced_kill": False,
              "child_reaped": False, "capture_complete": False, "capture_limit_bytes": SERVER_CAPTURE_BYTES,
              "started_monotonic": time.monotonic()}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with tempfile.TemporaryFile() as capture:
        process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=capture,
            stderr=subprocess.STDOUT, start_new_session=True, preexec_fn=server_file_limit)
        identity = proc_identity(process.pid)
        require(identity and identity["pgrp"] == process.pid, "uvicorn_child_identity_missing")
        record["spawn_identity"] = identity
        try:
            health_end = time.monotonic() + 15
            while process.poll() is None and time.monotonic() < health_end:
                try:
                    with opener.open(f"http://127.0.0.1:{port}/health", timeout=0.5) as response:
                        raw = response.read(4097)
                        require(len(raw) <= 4096 and response.status == 200, "health_response_bound")
                        body = json.loads(raw)
                        require(body.get("ok") is True and body.get("configured") is False, "health_body")
                    require(proc_identity(process.pid) == identity and process.poll() is None, "health_child_exited")
                    record["health_passed"] = True
                    break
                except (OSError, TimeoutError):
                    time.sleep(0.05)
        except (Exception, KeyboardInterrupt) as error:
            record["health_error"] = str(error) if isinstance(error, ComponentBlocked) else type(error).__name__
        finally:
            if process.poll() is None:
                require(proc_identity(process.pid) == identity, "uvicorn_child_identity_changed")
                process.send_signal(requested_signal)
                record["signal_sent"] = True
            try:
                process.wait(timeout=shutdown_wait_seconds)
                record["child_reaped"] = True
            except subprocess.TimeoutExpired:
                record.update(shutdown_timeout=True, forced_kill=True)
                require(proc_identity(process.pid) == identity, "uvicorn_child_identity_changed_before_kill")
                process.kill()
                process.wait(timeout=2)
                record["child_reaped"] = True
            record["child_returncode"] = process.returncode
            record["child_identity_gone"] = proc_identity(process.pid) != identity
            members, errors = observe_group(identity["pgrp"])
            record["process_group_remaining"], record["process_group_read_errors"] = members, errors
            # A residual group is failure even when bounded cleanup subsequently succeeds.
            if members and not errors and all(proc_identity(row["pid"]) == row for row in members):
                os.killpg(identity["pgrp"], signal.SIGKILL)
            size = os.fstat(capture.fileno()).st_size
            capture.seek(0)
            logs = capture.read(SERVER_CAPTURE_BYTES + 1)
            text = logs.decode("utf-8", errors="replace")
            record.update(captured_bytes=size, capture_limit_reached=size >= SERVER_CAPTURE_BYTES,
                          capture_complete=len(logs) == size and not members and not errors,
                          startup_complete="Application startup complete." in text,
                          shutdown_complete="Application shutdown complete." in text,
                          finished_server_process=f"Finished server process [{process.pid}]" in text,
                          shutdown_error=any(marker in text for marker in ("Application shutdown failed.", "Traceback",
                              "ERROR:", "timeout graceful shutdown exceeded", "ASGI 'lifespan' protocol appears unsupported.")),
                          server_logs_sha256=sha256(logs), finished_monotonic=time.monotonic())
            record["shutdown_verdict"] = "passed" if uvicorn_shutdown_verdict(record) else "failed"
    return record


def check_runtime_isolation(info, image_id, memory_mib, cpus, mounts):
    host = info["HostConfig"]
    require(info["Image"] == image_id and host["NetworkMode"] == "none"
            and host["Memory"] == host["MemorySwap"] == memory_mib * 1024**2
            and host["NanoCpus"] == int(cpus * 10**9) and host["PidsLimit"] == 64
            and host["ReadonlyRootfs"] is True and host["CapDrop"] == ["ALL"]
            and "no-new-privileges" in host["SecurityOpt"]
            and host["LogConfig"]["Type"] == "none" and not host.get("PortBindings"), "runtime_resource_isolation")
    observed = [(row["Source"], row["Destination"]) for row in info["Mounts"]
                if row["Type"] == "bind" and row["RW"] is False]
    extra = [row for row in info["Mounts"] if row["Type"] != "bind"]
    require(sorted(observed) == sorted(mounts) and sum(row["Type"] == "bind" for row in info["Mounts"]) == len(mounts)
            and all(row["Type"] == "tmpfs" and row["Destination"] == "/tmp" for row in extra), "runtime_mount_isolation")
    require(not any(value.partition("=")[0].lower() in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
                    for value in info["Config"]["Env"]), "runtime_proxy_refused")


def import_component_app(service, application_root=Path("/app")):
    """Bind script-mode imports to the shipping WORKDIR before executing code."""
    require(service in SERVICES, "application_service")
    root = Path(application_root).absolute()
    require(root.is_dir() and root == root.resolve() and Path.cwd() == root
            and not any(path.is_symlink() for path in (root, *root.parents)), "application_workdir")
    module_name = "app" if service == "admin_service" else service + ".app"
    target = root / ("app.py" if service == "admin_service" else service + "/app.py")
    top_target = target if service == "admin_service" else root / service / "__init__.py"
    require(all(path.is_file() and not path.is_symlink() and path == path.resolve()
                for path in (target, top_target)), "application_layout")
    try:
        prior = importlib.util.find_spec(module_name.split(".")[0])
    except (ImportError, ValueError):
        raise ComponentBlocked("application_import_shadow") from None
    require(prior is None or (prior.origin is not None and Path(prior.origin) == top_target),
            "application_import_shadow")
    # The mounted validator is in /opt. Only the verified /app WORKDIR is added;
    # caller PYTHONPATH and arbitrary search roots are never required.
    sys.path.insert(0, str(root))
    spec = importlib.util.find_spec(module_name)
    require(spec is not None and spec.origin is not None and Path(spec.origin) == target,
            "application_import_origin")
    application = importlib.import_module(module_name)
    require(Path(application.__file__) == target, "application_import_origin")
    return application


def active_service_pins(root, service):
    """Use the reviewed lock/marker checks for the exact shipping Linux target."""
    from scripts import verify_service_build_locks as verify

    require(service in SERVICES, "application_service")
    directory = root / service
    closure = verify.verify_service(root, service)
    manifest = json.loads((directory / "build-lock.json").read_bytes())
    full = manifest["python_manifest_version"]
    env = {**verify.default_environment(), "sys_platform": "linux", "os_name": "posix",
           "platform_system": "Linux", "platform_machine": "x86_64", "implementation_name": "cpython",
           "platform_python_implementation": "CPython", "python_version": manifest["python_minor"],
           "python_full_version": full, "implementation_version": full}
    pins = {verify.canonicalize_name(req.name): next(iter(req.specifier)).version
            for req, _ in verify.requirements(directory / "requirements.lock", locked=True)
            if verify.active(req, env, set())}
    require(len(pins) == closure["targets"][0]["active_pins"], "active_pin_selection")
    return pins


def container_check(service, expected_file, *, application_root=Path("/app")):
    """No credentials, proxies, external sockets, PostgreSQL or AI lifespan."""
    expected = json.loads(Path(expected_file).read_bytes())
    def canonical(name):
        return re.sub(r"[-_.]+", "-", name).lower()
    actual = {canonical(d.metadata["Name"]): d.version for d in importlib.metadata.distributions()}
    require(all(actual.get(name) == version for name, version in expected["pins"].items()), "active_pin_inventory")
    bundle = Path("/etc/ssl/certs/ca-certificates.crt")
    require(sha256(bundle.read_bytes()) == expected["stock_ca_sha256"]
            and not list(Path("/tmp").glob("costflow-build-ca.*")), "temporary_ca_persisted")
    import_component_app(service, application_root)
    result = {"service": service, "active_pins": len(expected["pins"]), "import": "passed"}
    if expected.get("observe_runtime_limits"):
        require(service == "ai_gateway", "runtime_limits_ai_input_only")
        result["runtime_limits"] = "\n".join((Path("/sys/fs/cgroup") / name).read_text().strip()
            for name in ("memory.max", "memory.swap.max", "cpu.max"))
    if service != "ai_gateway":
        record = check_uvicorn_health_shutdown([sys.executable, "-m", "uvicorn",
            service + ".app:app" if service == "business_api" else "app:app",
            "--host", "127.0.0.1", "--port", "8080"])
        result["uvicorn_health_shutdown"] = record
        print(json.dumps(result), flush=True)  # Preserve diagnostics before a failed assertion.
        require(uvicorn_shutdown_verdict(record), "uvicorn_shutdown_terminal_failed")
    else:
        print(json.dumps(result), flush=True)


def check_docker_capacity(info):
    """Read actual Docker JSON names; absent capabilities fail closed."""
    require(isinstance(info, dict) and info.get("OSType") == "linux"
            and info.get("Architecture") in {"x86_64", "amd64"}
            and info.get("MemoryLimit") is True and info.get("CpuCfsQuota") is True,
            "docker_platform_or_limits")
    directory = info.get("DockerRootDir")
    require(isinstance(directory, str) and Path(directory).is_absolute(), "docker_root_directory_schema")
    try:
        free = shutil.disk_usage(directory).free
    except OSError:
        raise ComponentBlocked("docker_disk_readback_failed") from None
    require(free >= 8 * 1024**3, "docker_disk_headroom")
    return {"platform": "linux/amd64", "memory_limit_available": True, "cpu_cfs_quota_available": True,
            "free_disk_bytes": free, "minimum_free_disk_bytes": 8 * 1024**3}


class ComponentRun:
    """Three-component wiring over the existing capture/archive/owned cleanup."""

    def __init__(self, root, output, deadline):
        from scripts import real_auth_stack, ten_service_cloud_ci

        self.source, self.output, self.deadline = root, output, deadline
        self.run_id, self.sequence, self.files, self.dirs = uuid4().hex, 0, [], []
        self.diagnostics, self.build_completion_unverified = [], False
        self.context = lambda name, paths: ten_service_cloud_ci.Acquisition.context(self, name, paths)
        self.file = lambda path, raw: ten_service_cloud_ci.Acquisition.file(self, path, raw)
        self.mkdir = lambda path: ten_service_cloud_ci.Acquisition.mkdir(self, path)
        self.owner = real_auth_stack.OwnedStack({}, runner=self.command)
        self.owner.run_id, self.owner.deadline = self.run_id, deadline
        self.private = Path(tempfile.mkdtemp(prefix="costflow-components-" + self.run_id + "-"))

    def prepare(self, proxies):
        self.runtime_config = self.mkdir(self.private / "runtime-client")
        self.build_config = self.mkdir(self.private / "build-client")
        self.file(self.runtime_config / "config.json", b"{}\n")
        self.file(self.build_config / "config.json", json.dumps(proxies).encode())

    def command(self, argv, **kwargs):
        from scripts import phase7s_pytest_lanes, real_auth_stack

        require(self.sequence < 128, "command_count_bound")
        index = self.sequence
        self.sequence += 1
        is_archive = argv[0] == "git" and argv[3:5] == ["archive", "--format=tar"]
        archive_file = self.private / f"archive-{index}.tar"
        if is_archive:
            argv = [*argv[:5], "--output=" + str(archive_file), *argv[5:]]
            self.files.append(archive_file)  # Register before Git mutation.
        if argv[0] == "docker":
            build = "build" in argv[1:2]
            config = self.build_config if build else self.runtime_config
            tail = argv[3:] if argv[1:3] == ["--host", "unix:///var/run/docker.sock"] else argv[1:]
            argv = ["docker", "--config", str(config), "--host", "unix:///var/run/docker.sock", *tail]
        else:
            build = False
            require(is_archive, "command_scope")
            # Bound the archive file through the existing managed runner; no
            # additional process supervisor or recursive filesystem cleanup.
            argv = [sys.executable, "-c", "import os,resource,sys; "
                    "resource.setrlimit(resource.RLIMIT_FSIZE,(67108864,67108864)); "
                    "os.execvp('git',['git',*sys.argv[1:]])", *argv[1:]]
        env = real_auth_stack.clean_env()
        if build:
            env["DOCKER_BUILDKIT"] = "0"
        limit = self.deadline if self.owner.cleanup_mode else self.deadline - CLEANUP_SECONDS
        result = phase7s_pytest_lanes._run_progress_captured(argv, self.source,
            deadline=min(limit, time.monotonic() + kwargs.get("timeout", 30)),
            diagnostics=self.output / f"process-{index:03d}.json", env=env, capture_limit=CAPTURE_BYTES)
        if result.returncode and argv[0] == "docker":
            self.diagnostics.append({"command_index": index,
                **real_auth_stack.docker_error_diagnostic(result.stdout, result.stderr)})
            if build and result.execution["state"] != "finished":
                self.build_completion_unverified = True
        if is_archive and not result.returncode:
            require(archive_file.is_file() and archive_file.stat().st_size <= 64 * 1024**2, "archive_size_bound")
            result.stdout = archive_file.read_bytes()
        return result

    def docker(self, *argv, seconds=30, absent=False):
        result = self.command(["docker", *argv], timeout=seconds)
        if absent and argv[:2] == ("image", "inspect") and result.returncode == 1:
            expected = {"Error: No such image: " + argv[-1], "Error: No such object: " + argv[-1],
                        "Error response from daemon: No such image: " + argv[-1]}
            if result.stderr.strip() in expected:
                return None
        require(result.returncode == 0, "docker_command_failed")
        return result.stdout

    def inspect(self, kind, identity, absent=False):
        raw = self.docker(kind, "inspect", identity, absent=absent)
        if raw is None:
            return None
        rows = json.loads(raw)
        require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict), "docker_inspection")
        return rows[0]

    def cleanup(self, *, discover_builds=True):
        self.owner.cleanup_mode = True
        # The random task label is installed before any RUN. Discover only these
        # owned classic-builder containers, including a failed build's remnants.
        try:
            from scripts.real_auth_stack import LABEL

            ids = (self.docker("container", "ls", "--all", "--quiet", "--no-trunc", "--filter", "label=" + LABEL + "=" + self.run_id).split()
                   if discover_builds else [])
            require(len(ids) <= 16 and all(re.fullmatch(r"[0-9a-f]{64}", cid) for cid in ids), "owned_container_inventory_bound")
            for cid in ids:
                info = self.inspect("container", cid)
                require(info["Config"]["Labels"].get(LABEL) == self.run_id, "owned_container_label")
                if not any(name in {cid, info["Name"].lstrip("/")} for name, _ in self.owner.containers):
                    self.owner.containers.append((cid, info["Image"]))
        except Exception:
            self.build_completion_unverified = True
        result = self.owner.cleanup()
        if self.build_completion_unverified:
            result["errors"].append("daemon_build_completion_unverified")
        for path in reversed(self.files):
            try:
                require(self.private in path.parents and not path.is_symlink(), "private_cleanup_ownership")
                path.unlink(missing_ok=True)
            except (OSError, ComponentBlocked):
                result["errors"].append("private_file_cleanup_failed")
        for path in reversed(self.dirs):
            try:
                require(self.private in path.parents and not path.is_symlink(), "private_cleanup_ownership")
                path.rmdir()
            except (OSError, ComponentBlocked):
                result["errors"].append("private_directory_cleanup_failed")
        try:
            self.private.rmdir()
        except OSError:
            result["errors"].append("private_root_cleanup_failed")
        result["complete"] = not result["errors"]
        return result


def execute(args, root, report):
    from scripts import cloud_dev, real_auth_stack

    require(sys.platform == "linux" and os.geteuid() != 0, "ordinary_linux_user_required")
    require(shutil.which("docker", path=real_auth_stack.clean_env()["PATH"]) is not None, "docker_missing")
    require(Path("/var/run/docker.sock").is_socket() and os.access("/var/run/docker.sock", os.R_OK | os.W_OK),
            "docker_socket_permission")
    report["source"] = {**cloud_dev.check_source(args.expected_commit, args.expected_tree), "verified": True}
    require(root.resolve() == cloud_dev.ROOT.resolve(), "entry_source_root_mismatch")
    output = cloud_dev.fresh_output(str(args.output))
    report.update(status="running", execution="linux_three_components", completed_services=[],
                  execution_network="official_PyPI_HTTPS; actual_call_count_not_measured")
    run = None
    ca = approved_ca(args, root)
    def interrupted(signum, frame):
        raise ComponentBlocked("component_execution_interrupted")

    previous = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        run = ComponentRun(root, output, time.monotonic() + TOTAL_SECONDS)
        run.prepare(build_proxy_config(args.build_proxy_config, root))
        (output / "components.json").write_text(json.dumps(report, indent=2) + "\n")
        info = json.loads(run.docker("info", "--format", "{{json .}}"))
        report["capacity"] = check_docker_capacity(info)
        inputs_only = report.get("mode") == "ai-inputs"
        if inputs_only:
            from scripts import ai_database_validation, ten_service_cloud_ci

            report["execution"] = "linux_ai_input_preparation"
            report["capacity"]["cpu"] = ai_database_validation.cpu_diagnostics(info)
            run.baseline_images = set(run.docker("image", "ls", "--all", "--quiet", "--no-trunc").split())
            require(len(run.baseline_images) <= 256 and all(re.fullmatch(r"sha256:[0-9a-f]{64}", i)
                    for i in run.baseline_images), "baseline_image_inventory_bound")
            run.pulls = report["pulls"] = []
            run.journal = lambda: (output / "components.json").write_text(json.dumps(report, indent=2) + "\n")
            pg = report["postgres_input"]
            ten_service_cloud_ci.Acquisition.pull(run, pg["reference"], pg["image_id"])
            observed = run.inspect("image", pg["reference"])
            require(observed["Id"] == pg["image_id"] and observed["Os"] == "linux"
                    and observed["Architecture"] == "amd64", "postgres_acquired_image_identity")
            report["postgres_input"]["verified"] = True
            run.journal()
        for item in report["services"]:
            service, base = item["service"], item["base"]
            item.update(status="running", stage="base_and_build", started_monotonic=time.monotonic())
            (output / "components.json").write_text(json.dumps(report, indent=2) + "\n")
            observed = run.inspect("image", base["immutable_ref"])
            require(observed["Id"] == base["image_id"] and observed["Os"] == "linux"
                    and observed["Architecture"] == "amd64", "cached_official_base_identity")
            base_name = "cf-component-" + run.run_id + "-" + service + "-base-ca"
            run.owner.containers.append((base_name, base["image_id"]))
            base_cid = run.docker("create", "--name", base_name, "--label", real_auth_stack.LABEL + "=" + run.run_id,
                "--pull=never", "--network=none", "--read-only",
                "--cap-drop=ALL", "--security-opt=no-new-privileges", "--memory=64m", "--memory-swap=64m",
                "--cpus=0.1", "--pids-limit=8", "--log-driver=none", "--restart=no", "--entrypoint=/usr/bin/timeout",
                base["image_id"], "-s", "TERM", "-k", "2", "10", "python", "-c",
                "import hashlib,json,pathlib;print(json.dumps(hashlib.sha256(pathlib.Path('/etc/ssl/certs/ca-certificates.crt').read_bytes()).hexdigest()))").strip()
            require(re.fullmatch(r"[0-9a-f]{64}", base_cid), "base_container_id")
            base_ca = json.loads(run.docker("start", "--attach", base_cid, seconds=15))
            base_state = run.inspect("container", base_cid)["State"]
            require(not base_state["Running"] and base_state["ExitCode"] == 0 and not base_state["OOMKilled"]
                    and re.fullmatch(r"[0-9a-f]{64}", base_ca), "base_ca_probe_failed")
            context = run.context(service, ["business_api", "costflow"] if service == "business_api" else [service])
            archive_hash = sha256((run.private / (service + ".tar")).read_bytes())
            adapted = derived_recipe(root, service, run.run_id, ca)
            recipe = run.file(context / "Dockerfile.component", adapted)
            recipe_hash = sha256(adapted)
            tag = "costflow-component-" + run.run_id + "-" + service + ":synthetic"
            run.docker("build", "--quiet", "--rm", "--force-rm", "--pull=false", "--platform=linux/amd64",
                "--memory=1024m", "--memory-swap=1024m", "--cpu-period=100000", "--cpu-quota=100000",
                "--label", COMPONENT_LABEL + "derived-recipe-sha256=" + recipe_hash,
                "--build-arg", "COSTFLOW_SOURCE_COMMIT=" + args.expected_commit,
                "--build-arg", "COSTFLOW_SOURCE_TREE=" + args.expected_tree,
                "--build-arg", "COSTFLOW_SOURCE_ARCHIVE_SHA256=" + archive_hash,
                "--file", str(recipe), "--tag", tag, str(context if service == "business_api" else context / service), seconds=180)
            image = run.inspect("image", tag)
            labels = image["Config"]["Labels"]
            require(image["Size"] <= 512 * 1024**2 and all(labels.get(SOURCE_LABEL + key) == value for key, value in
                (("commit", args.expected_commit), ("tree", args.expected_tree), ("archive-sha256", archive_hash)))
                and labels.get(COMPONENT_LABEL + "derived-recipe-sha256") == recipe_hash
                and labels.get(COMPONENT_LABEL + "original-dockerfile-sha256") == item["dockerfile_sha256"]
                and labels.get(COMPONENT_LABEL + "additional-ca-count") == ("1" if ca else "0")
                and labels.get(COMPONENT_LABEL + "ca-pem-sha256") == (ca["pem_sha256"] if ca else "none")
                and labels.get(COMPONENT_LABEL + "ca-der-sha256") == (ca["der_sha256"] if ca else "none"), "built_image_binding")
            pins = active_service_pins(root, service)
            expected_data = {"pins": pins, "stock_ca_sha256": base_ca}
            if inputs_only:
                expected_data["observe_runtime_limits"] = True
            expected = run.file(run.private / (service + "-expected.json"), json.dumps(expected_data).encode())
            expected.chmod(0o644)
            payload = run.file(run.private / (service + "-validator.py"), Path(__file__).read_bytes())
            payload.chmod(0o644)
            name = "cf-component-" + run.run_id + "-" + service
            run.owner.containers.append((name, image["Id"]))
            memory, cpus = ("192m", "0.1") if service == "admin_service" else ("384m", "0.2")
            cid = run.docker("create", "--name", name, "--pull=never", "--platform=linux/amd64", "--network=none",
                "--label", real_auth_stack.LABEL + "=" + run.run_id, "--read-only", "--cap-drop=ALL",
                "--security-opt=no-new-privileges", "--memory=" + memory, "--memory-swap=" + memory,
                "--cpus=" + cpus, "--pids-limit=64", "--restart=no", "--log-driver=none",
                "--tmpfs=/tmp:rw,noexec,nosuid,size=16m", "--mount", f"type=bind,source={expected},target=/opt/expected.json,readonly",
                "--mount", f"type=bind,source={payload},target=/opt/component-validator.py,readonly",
                "--entrypoint=/usr/bin/timeout", image["Id"], "-s", "TERM", "-k", "2", "55", "sh", "-c",
                "python -m pip --isolated check && python -B /opt/component-validator.py --container-check "
                + service + " /opt/expected.json").strip()
            require(re.fullmatch(r"[0-9a-f]{64}", cid), "container_id")
            check_runtime_isolation(run.inspect("container", cid), image["Id"],
                192 if service == "admin_service" else 384, float(cpus),
                [(str(expected), "/opt/expected.json"), (str(payload), "/opt/component-validator.py")])
            item["stage"] = "runtime_checks"
            (output / "components.json").write_text(json.dumps(report, indent=2) + "\n")
            result = run.command(["docker", "start", "--attach", cid], timeout=65)
            state = run.inspect("container", cid)["State"]
            rows = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
            item["runtime_diagnostics"] = rows
            require(result.returncode == 0 and not state["Running"] and state["ExitCode"] == 0
                    and not state["OOMKilled"] and len(rows) == 1 and rows[0]["service"] == service,
                    "container_check_failed")
            if inputs_only:
                item["runtime_limits"] = ai_database_validation.check_runtime_limits(
                    rows[0].get("runtime_limits", ""), postgres=False, inputs_only=True)
            if service != "ai_gateway":
                require(uvicorn_shutdown_verdict(rows[0]["uvicorn_health_shutdown"]), "uvicorn_shutdown_terminal_failed")
            item.update(image_id=image["Id"], archive_sha256=archive_hash, derived_recipe_sha256=recipe_hash,
                        result=rows[0], status="passed", stage="finished", finished_monotonic=time.monotonic(),
                        public_ca_in_image_history=bool(ca))
            report["completed_services"].append(service)
            (output / "components.json").write_text(json.dumps(report, indent=2) + "\n")
        report["status"] = "passed"
    except (Exception, KeyboardInterrupt) as error:
        report.update(status="failed", error=str(error) if isinstance(error, ComponentBlocked) else type(error).__name__)
    finally:
        try:
            with real_auth_stack.deferred_signals():
                report["cleanup"] = run.cleanup() if run else {"complete": True, "errors": []}
                if report.get("mode") == "ai-inputs" and run and any(not p["completed"] for p in getattr(run, "pulls", [])):
                    report["cleanup"]["errors"].append("daemon_pull_completion_unverified")
                    report["cleanup"]["complete"] = False
                report["command_diagnostics"] = run.diagnostics if run else []
                report["images_retained_local_cache"] = True
                if not report["cleanup"]["complete"]:
                    report["status"] = "failed"
                try:
                    cloud_dev.check_source(args.expected_commit, args.expected_tree)
                    report["source_unchanged"] = True
                except Exception:
                    report.update(status="failed", source_unchanged=False)
                if signal.sigpending() & {signal.SIGINT, signal.SIGTERM}:
                    report.update(status="failed", error="component_cancelled_during_cleanup")
                (output / "components.json").write_text(json.dumps(report, indent=2) + "\n")
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
    return report


def entry(args, root):
    try:
        if getattr(args, "mode", "three-components") == "ai-database":
            from scripts import ai_database_validation

            report = ai_database_validation.plan(args, root)
            if args.execute:
                report = ai_database_validation.execute(args, root, report)
        else:
            require(not getattr(args, "ai_image_id", None), "ai_image_requires_database_mode")
            report = plan(args, root)
            if args.execute:
                report = execute(args, root, report)
    except (Exception, KeyboardInterrupt) as error:
        report = {"status": "failed", "error": str(error) if isinstance(error, ComponentBlocked) else type(error).__name__,
                  "qualification": {"native_chain": False, "windows": False, "release": False}}
    print(json.dumps(report, indent=2))
    return 0 if report["status"] in {"planned", "passed"} else 1


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 4 and sys.argv[1] == "--container-check" and sys.argv[2] in SERVICES,
                "internal_container_payload_only")
        container_check(sys.argv[2], sys.argv[3])
    except Exception as error:
        print(json.dumps({"status": "failed", "error": str(error) if isinstance(error, ComponentBlocked)
                         else type(error).__name__}), flush=True)
        raise SystemExit(1) from None
