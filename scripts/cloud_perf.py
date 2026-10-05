"""Prepare/run/inspect/retire the owned synthetic existing-service stack."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from scripts.cloud_dev import ROOT, check_locks, check_python, fresh_output, identity

COMPOSE = ROOT / ".devcontainer/perf/compose.json"
LIMITS = {"postgres": (1500000000, 1536 << 20), "api": (1000000000, 768 << 20),
          "worker": (750000000, 768 << 20), "driver": (250000000, 512 << 20)}
LABEL = "com.docker.compose.project"
POSTGRES_IMAGE = "postgres@sha256:8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809"
# Verified official pinned index -> linux/amd64 manifest -> image config, 2026-10-01.
POSTGRES_CONFIG_ID = "sha256:0b42deb40e1694f2595be402b1c3d9f0ab132aef0912f0904d1f3efc94edc9e1"
POSTGRES_LLVM_METADATA_SHA256 = "9152e2e8f5537cfd19fb6d46be46bf9e42883adf36a6e897cbcd1904baf40ae1"


def require_local_daemon() -> None:
    host = os.environ.get("DOCKER_HOST")
    endpoint = host or json.loads(subprocess.check_output(
        ["docker", "context", "inspect", "--format", "{{json .Endpoints.docker.Host}}"], text=True))
    if endpoint != "unix:///var/run/docker.sock":
        raise RuntimeError("Only the existing local Unix Docker socket is authorized")


def docker(*args: str) -> str:
    require_local_daemon()
    env = {key: value for key, value in os.environ.items() if key not in {"DOCKER_HOST", "DOCKER_CONTEXT"}}
    return subprocess.check_output(["docker", "--host", "unix:///var/run/docker.sock", *args], env=env,
                                   stderr=subprocess.STDOUT if args and args[0] == "logs" else None, text=True).strip()


def inspect(kind: str, ids: list[str]) -> list[dict]:
    return json.loads(docker(kind, "inspect", *ids)) if ids else []


def environment(state: dict) -> dict:
    # No .env, credentials, production bindings or proxy variables are inherited by containers.
    env = {key: value for key, value in os.environ.items()
           if key in {"PATH", "HOME", "DOCKER_CONFIG"}}
    env.update(COSTFLOW_PERF_SOURCE=str(ROOT), COSTFLOW_PERF_OUTPUT=state["driver_output"],
               COSTFLOW_PERF_IMAGE=state["image"], COSTFLOW_PERF_POSTGRES_IMAGE=state["postgres_image"],
               COSTFLOW_PERF_ROWS=str(state["rows"]),
               COSTFLOW_PERF_FIXTURE_MODE=state.get("fixture_mode", "historical-smoke"))
    return env


def compose(state: dict, *args: str) -> str:
    require_local_daemon()
    return subprocess.check_output(["docker", "--host", "unix:///var/run/docker.sock", "compose", "--project-name", state["project"],
                                    "--env-file", "/dev/null", "-f", str(COMPOSE), *args],
                                   env=environment(state), text=True).strip()


def inventory(state: dict) -> dict:
    selector = f"label={LABEL}={state['project']}"
    return {kind: sorted(docker(*args, "--filter", selector).splitlines()) for kind, args in (
        ("containers", ("ps", "-aq")), ("networks", ("network", "ls", "-q")),
        ("volumes", ("volume", "ls", "-q")))}


class ImageEnvironmentRejected(RuntimeError):
    def __init__(self, image: dict, family: str, reason: str, names: set[str], malformed: int = 0):
        safe_names = sorted(name for name in names if re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", name))
        image_id = image.get("Id", "")
        self.detail = {
            "image_id": image_id if isinstance(image_id, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) else "unavailable",
            "family": family if family in {"development", "postgres"} else "unavailable",
            "reason": reason,
            "unknown_names": safe_names,
            "unreported_name_count": len(names) - len(safe_names),
            "malformed_entry_count": malformed,
        }
        super().__init__("Image environment rejected: " + json.dumps(self.detail, sort_keys=True))


def checked_image_environment(image: dict, *, family: str = "development") -> dict:
    entries = image["Config"].get("Env", []) or []
    malformed = sum(not isinstance(v, str) or "=" not in v for v in entries)
    if malformed:
        raise ImageEnvironmentRejected(image, family, "malformed_entries", set(), malformed)
    pairs = [v.split("=", 1) for v in entries]
    env = dict(pairs)
    if len(env) != len(pairs):
        raise ImageEnvironmentRejected(image, family, "duplicate_names", {k for k, _ in pairs if sum(p[0] == k for p in pairs) > 1})
    allowed = {"PATH", "LANG", "LC_ALL", "PYTHON_VERSION", "PYTHON_SHA256", "PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED", "QT_QPA_PLATFORM", "PGDATA", "PG_MAJOR", "PG_VERSION", "PG_SHA256", "GOSU_VERSION", "GPG_KEY"}
    unknown = set(env) - allowed
    if "DOCKER_PG_LLVM_DEPS" in unknown and family == "postgres":
        if image.get("Id") != POSTGRES_CONFIG_ID:
            raise ImageEnvironmentRejected(image, family, "metadata_identity_mismatch", {"DOCKER_PG_LLVM_DEPS"})
        if hashlib.sha256(env["DOCKER_PG_LLVM_DEPS"].encode()).hexdigest() != POSTGRES_LLVM_METADATA_SHA256:
            raise ImageEnvironmentRejected(image, family, "metadata_value_mismatch", {"DOCKER_PG_LLVM_DEPS"})
        unknown.remove("DOCKER_PG_LLVM_DEPS")
    if unknown:
        raise ImageEnvironmentRejected(image, family, "unknown_names", unknown)
    # Official Python image exposes its public source-signing fingerprint, not credentials.
    if "GPG_KEY" in env and env["GPG_KEY"] != "7169605F62C751356D054A26A821E680E5FA6305":
        raise ImageEnvironmentRejected(image, family, "unexpected_signing_fingerprint", {"GPG_KEY"})
    return env


def validate_configuration(config: dict, state: dict) -> None:
    if set(config["services"]) != set(LIMITS) or len(config["networks"]) != 1:
        raise RuntimeError("Unexpected service/network set")
    if config["networks"] != {"isolated": {"name": state["project"] + "_isolated", "ipam": {}, "internal": True}}:
        raise RuntimeError("Only a newly owned internal network is accepted")
    if config["volumes"] != {name: {"name": state["project"] + "_" + name} for name in ("database", "runtime")}:
        raise RuntimeError("Only newly owned nonexternal volumes are accepted")
    if not next(iter(config["networks"].values())).get("internal"):
        raise RuntimeError("Network must be internal")
    for name, service in config["services"].items():
        cpu, memory = LIMITS[name]
        if (float(service["cpus"]) * 1e9 != cpu or int(service["mem_limit"]) != memory
                or int(service["memswap_limit"]) != memory or service["pids_limit"] != 128
                or service.get("ports") or service.get("build") or service.get("env_file")
                or service.get("privileged") or service.get("devices") or service.get("cap_add")
                or service.get("restart") != "no" or service.get("pid") == "host"
                or service.get("network_mode") == "host"):
            raise RuntimeError("Unsafe precreation configuration")
        for mount in service["volumes"]:
            if mount["type"] == "bind":
                target = mount["target"]
                expected = {"/workspace/CostFlow": (str(ROOT), True),
                            "/output": (config["services"]["driver"]["environment"]["WORKLOAD_OUTPUT"], False),
                            "/docker-entrypoint-initdb.d/roles.sql": (str(ROOT / ".devcontainer/init-test-db.sql"), True)}
                if target == "/output":
                    if name != "driver" or mount.get("read_only", False) or mount["source"] != state["driver_output"]:
                        raise RuntimeError("Unexpected output mount")
                elif target not in expected or (mount["source"], mount.get("read_only", False)) != expected[target]:
                    raise RuntimeError("Unsafe bind mount")
            elif mount["type"] != "volume" or mount["target"] not in {"/run/costflow", "/var/lib/postgresql/data"}:
                raise RuntimeError("Unexpected mount type")


def validate_runtime(state: dict, containers: list[dict], networks: list[dict]) -> None:
    if len(containers) != 4:
        raise RuntimeError("Expected exactly four owned containers")
    seen = set()
    for c in containers:
        labels = c["Config"]["Labels"]
        service = labels.get("com.docker.compose.service")
        if labels.get(LABEL) != state["project"] or labels.get("org.costflow.synthetic") != "1" or service not in LIMITS or service in seen:
            raise RuntimeError("Unexpected/duplicate container identity")
        seen.add(service)
        if state.get("approved_images") and c["Image"] != state["approved_images"][service]:
            raise RuntimeError("Actual container image differs from approved image")
        if state.get("approved_env") and dict(v.split("=", 1) for v in c["Config"]["Env"]) != state["approved_env"][service]:
            raise RuntimeError("Container environment differs from inspected synthetic configuration")
        if state.get("approved_entrypoint") and c["Config"].get("Entrypoint") != state["approved_entrypoint"][service]:
            raise RuntimeError("Unexpected entrypoint")
        if c["State"]["Status"] == "exited" and c["State"]["ExitCode"] != 0:
            raise RuntimeError(f"Service exited unsuccessfully: {service}")
        h = c["HostConfig"]
        cpu, memory = LIMITS[service]
        if (h.get("NanoCpus") != cpu or h.get("Memory") != memory or h.get("MemorySwap") != memory
                or h.get("PidsLimit") != 128 or h.get("Privileged") or h.get("PortBindings")
                or h.get("PublishAllPorts") or h.get("RestartPolicy", {}).get("Name") != "no"
                or h.get("CapAdd") or h.get("Devices")
                or h.get("PidMode") or h.get("IpcMode") == "host"):
            raise RuntimeError(f"Resource/isolation guard mismatch: {service}")
        if h.get("LogConfig") != {"Type": "json-file", "Config": {"max-size": "2m", "max-file": "1"}}:
            raise RuntimeError("Bounded logging configuration required")
        if "no-new-privileges:true" not in h.get("SecurityOpt", []):
            raise RuntimeError("No-new-privileges missing")
        if service == "postgres":
            if h["NetworkMode"] in {"host", "bridge", "default"}:
                raise RuntimeError("Postgres must use the owned internal network")
        else:
            pg = next(x for x in containers if x["Config"]["Labels"].get("com.docker.compose.service") == "postgres")
            if h["NetworkMode"] != "container:" + pg["Id"]:
                raise RuntimeError("Services must share only the owned loopback namespace")
        expected = {"/workspace/CostFlow": (str(ROOT), False),
                    "/output": (state["driver_output"], True),
                    "/docker-entrypoint-initdb.d/roles.sql": (str(ROOT / ".devcontainer/init-test-db.sql"), False)}
        actual_bind = {}
        for m in c["Mounts"]:
            if m["Type"] == "bind":
                actual_bind[m["Destination"]] = (m["Source"], m["RW"])
            elif m["Type"] != "volume" or m["Destination"] not in {"/run/costflow", "/var/lib/postgresql/data"} or not m["Name"].startswith(state["project"] + "_"):
                raise RuntimeError("Unexpected mount")
        required = ({"/docker-entrypoint-initdb.d/roles.sql"} if service == "postgres" else
                    {"/workspace/CostFlow", "/output"} if service == "driver" else {"/workspace/CostFlow"})
        if actual_bind != {key: expected[key] for key in required}:
            raise RuntimeError("Unexpected/writable source or host mount")
        if c["State"].get("OOMKilled") or c.get("RestartCount", 0):
            raise RuntimeError("OOM/restart invalidates the run")
    if len(networks) != 1 or not networks[0].get("Internal") or networks[0]["Labels"].get(LABEL) != state["project"]:
        raise RuntimeError("Expected one owned internal network")


def read_state(output: Path) -> dict:
    state = json.loads((output / "stack.json").read_text())
    if (state["output"] != str(output.resolve()) or not re.fullmatch(r"costflow-perf-[0-9a-f]{12}", state["project"])
            or state["source"] != str(ROOT)
            or state["driver_output"] != str(output.resolve() / "driver-output")
            or Path(state["driver_output"]).is_symlink()
            or output.stat().st_mode & 0o7777 != 0o700
            or Path(state["driver_output"]).stat().st_mode & 0o7777 != 0o1777):
        raise RuntimeError("Invalid ownership manifest")
    return state


def prepare_driver_output(output: Path) -> Path:
    # A new private control parent hides the cross-UID synthetic-only handoff.
    if output.is_symlink() or output.stat().st_uid != os.getuid() or any(output.iterdir()):
        raise RuntimeError("Driver output requires a new empty task-owned nonsymlink directory")
    output.chmod(0o700)
    driver_output = output / "driver-output"
    driver_output.mkdir(mode=0o700)
    driver_output.chmod(0o1777)
    if output.stat().st_mode & 0o7777 != 0o700 or driver_output.stat().st_mode & 0o7777 != 0o1777:
        raise RuntimeError("Synthetic output permission handoff failed")
    return driver_output


def save(state: dict) -> None:
    (Path(state["output"]) / "stack.json").write_text(json.dumps(state, indent=2) + "\n")


def smoke(image: str, output: Path, timeout: int) -> int:
    """One fresh small lifecycle; existing directories/data are never reused."""
    if output.exists() or output.is_symlink():
        raise RuntimeError("Smoke requires a new output directory; existing state/data is preserved")
    prefix = [os.sys.executable, "-m", "scripts.cloud_perf"]
    result = 1
    cleanup = 0
    try:
        result = subprocess.run([*prefix, "prepare", "--image", image, "--rows", "1000",
                                 "--output", str(output)], cwd=ROOT, check=False, timeout=60).returncode
        if result == 0:
            result = subprocess.run([*prefix, "run", "--output", str(output), "--timeout", str(timeout)],
                                    cwd=ROOT, check=False, timeout=720).returncode
    finally:
        if (output / "stack.json").is_file():
            try:
                cleanup = subprocess.run([*prefix, "teardown", "--output", str(output)],
                                         cwd=ROOT, check=False, timeout=180).returncode
            except Exception:
                cleanup = 1
            if cleanup:
                print("Owned teardown failed; retain evidence and inspect ownership", file=os.sys.stderr)
        elif result == 0:
            cleanup = 1
            print("Successful child left no ownership manifest", file=os.sys.stderr)
    return result or cleanup


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("smoke", "prepare", "run", "status", "teardown", "check-environment"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image")
    parser.add_argument("--postgres-image", default=POSTGRES_IMAGE)
    parser.add_argument("--rows", type=int)
    parser.add_argument("--timeout", type=int)
    parser.add_argument("--fixture-mode", choices=("historical-smoke", "representative-v1"),
                        default="historical-smoke")
    args = parser.parse_args()
    args.rows = args.rows if args.rows is not None else (1000 if args.command == "smoke" else 30000)
    args.timeout = args.timeout if args.timeout is not None else (480 if args.command == "smoke" else 5400)
    if args.command == "smoke":
        if args.fixture_mode != "historical-smoke":
            parser.error("smoke retains its historical fixture; representative data uses prepare/run")
        if not args.image or not re.fullmatch(r"sha256:[0-9a-f]{64}", args.image):
            parser.error("--image requires an already-built locked image ID")
        if args.postgres_image != POSTGRES_IMAGE or args.rows != 1000 or not 60 <= args.timeout <= 480:
            parser.error("smoke requires the fixed PG image,1000 rows and60..480 seconds")
        # Check the un-resolved path too: a dangling symlink must never be followed.
        if args.output.is_symlink():
            raise RuntimeError("Smoke requires a new nonsymlink output directory")
        return smoke(args.image, args.output.resolve(), args.timeout)
    output = args.output.resolve()
    if args.command == "check-environment":
        check_python()
        check_locks()
        subprocess.run([os.sys.executable, "-m", "pip", "check"], check=True)
        import importlib.metadata

        from packaging.requirements import Requirement
        from packaging.utils import canonicalize_name
        expected = {}
        for lock in (ROOT / "requirements/cloud-build.lock", ROOT / "requirements/cloud-dev.lock"):
            for line in lock.read_text().splitlines():
                line = line.strip().rstrip("\\").strip()
                if "==" not in line or line.startswith("#"):
                    continue
                req = Requirement(line)
                if req.marker is None or req.marker.evaluate():
                    expected[canonicalize_name(req.name)] = str(next(iter(req.specifier)).version)
        installed = {canonicalize_name(d.metadata["Name"]): d.version for d in importlib.metadata.distributions()}
        if any(installed.get(name) != version for name, version in expected.items()):
            raise RuntimeError("Installed package differs from the locked environment")
        (output / "container-environment.json").write_text(json.dumps({"python": os.sys.version, "locked_packages": expected}, indent=2))
        return 0
    if args.command == "prepare":
        check_python()
        check_locks()
        if not args.image or not re.fullmatch(r"sha256:[0-9a-f]{64}", args.image):
            parser.error("--image requires an already-built locked image ID")
        if args.postgres_image != POSTGRES_IMAGE:
            parser.error("Only the previously verified plain PG15.8 digest is accepted")
        if args.rows < 4 or args.rows % 2 or args.rows > 30000:
            parser.error("--rows must be even, 4..30000")
        output = fresh_output(output)
        driver_output = prepare_driver_output(output)
        state = {"project": "costflow-perf-" + uuid.uuid4().hex[:12], "output": str(output),
                 "driver_output": str(driver_output),
                 "output_permissions": {"control_parent": "0700", "synthetic_driver_child": "01777"},
                 "source": str(ROOT), "image": args.image, "postgres_image": args.postgres_image,
                 "rows": args.rows, "identity": identity(), "status": "prepared-not-running",
                 "fixture_mode": args.fixture_mode,
                 "resource_boundary": "4 containers total 3.5 CPU/3584 MiB; host/daemon outside cap",
                 "retention_days": 7, "verified": False}
        save(state)
        config = json.loads(compose(state, "config", "--format", "json"))
        validate_configuration(config, state)
        (output / "compose-resolved.json").write_text(json.dumps(config, indent=2) + "\n")
        state["compose_sha256"] = hashlib.sha256(COMPOSE.read_bytes()).hexdigest()
        save(state)
        return 0
    state = read_state(output)
    if not 60 <= args.timeout <= 5400:
        parser.error("--timeout must be 60..5400 seconds")
    if args.command == "run":
        if state["status"] != "prepared-not-running" or any(inventory(state).values()):
            raise RuntimeError("Run needs a fresh prepared ownership manifest")
        if state["identity"]["source_content_sha256"] != identity()["source_content_sha256"]:
            raise RuntimeError("Prepared source content changed; prepare a new run")
        if hashlib.sha256(COMPOSE.read_bytes()).hexdigest() != state["compose_sha256"]:
            raise RuntimeError("Prepared compose changed")
        config = json.loads(compose(state, "config", "--format", "json"))
        validate_configuration(config, state)
        info = json.loads(docker("info", "--format", "{{json .}}"))
        if not info.get("MemoryLimit") or not info.get("SwapLimit") or str(info.get("CgroupVersion")) != "2":
            raise RuntimeError("Required cgroup v2 memory/swap controls unavailable")
        images = inspect("image", [state["image"], state["postgres_image"]])  # no pull/build workaround
        image_env = []
        for family, image in zip(("development", "postgres"), images, strict=True):
            try:
                image_env.append(checked_image_environment(image, family=family))
            except ImageEnvironmentRejected as exc:
                (output / "image-environment-rejection.json").write_text(json.dumps(exc.detail, indent=2) + "\n")
                raise RuntimeError(f"{family} image preflight: {exc}") from exc
        if images[0]["Config"].get("Entrypoint") or images[1]["Config"].get("Entrypoint") != ["docker-entrypoint.sh"]:
            raise RuntimeError("Unexpected image entrypoint")
        state["approved_images"] = {name: images[name == "postgres"]["Id"] for name in LIMITS}
        state["approved_env"] = {name: {**image_env[name == "postgres"], **config["services"][name].get("environment", {})} for name in LIMITS}
        state["approved_entrypoint"] = {name: images[name == "postgres"]["Config"].get("Entrypoint") for name in LIMITS}
        state["status"] = "starting"
        save(state)
        try:
            compose(state, "up", "-d", "--no-build", "--pull", "never")
        finally:
            state["owned"] = inventory(state)
            save(state)
        owned = state["owned"]
        containers = inspect("container", owned["containers"])
        validate_runtime(state, containers, inspect("network", owned["networks"]))
        if any(c["State"]["Status"] != "running" for c in containers):
            raise RuntimeError("All four services must be running before synthetic writes")
        (output / "runtime-inspection.json").write_text(json.dumps(containers, indent=2) + "\n")
        driver = next(c["Id"] for c in containers if c["Config"]["Labels"]["com.docker.compose.service"] == "driver")
        postgres = next(c["Id"] for c in containers if c["Config"]["Labels"]["com.docker.compose.service"] == "postgres")
        version = docker("exec", postgres, "psql", "-U", "postgres", "-d", "costflow_shadow", "-Atc", "show server_version_num")
        if version != "150008":
            raise RuntimeError("Requires actual PostgreSQL 15.8 before workload writes")
        docker("exec", driver, "python", "-m", "scripts.cloud_perf", "check-environment", "--output", "/output")
        docker("exec", driver, "python", "-c", "from pathlib import Path; Path('/run/costflow/resources-verified').touch()")
        state["status"] = "running-runtime-guards-verified"
        save(state)
        deadline = time.monotonic() + args.timeout
        with (output / "container-resources.jsonl").open("w") as trace:
            while True:
                current = inspect("container", owned["containers"])
                validate_runtime(state, current, inspect("network", owned["networks"]))
                trace.write(json.dumps({"monotonic": time.monotonic(), "stats": docker("stats", "--no-stream", "--format", "{{json .}}", *owned["containers"]).splitlines()}) + "\n")
                trace.flush()
                if trace.tell() > 8 << 20 or sum(p.stat().st_size for directory in (output, Path(state["driver_output"]))
                                               for p in directory.iterdir() if p.is_file()) > 32 << 20:
                    raise RuntimeError("Evidence size bound exceeded; stop owned services")
                terminal = next(c for c in current if c["Id"] == driver)["State"]
                if terminal["Status"] == "running" and any(c["State"]["Status"] == "exited" for c in current if c["Id"] != driver):
                    try:
                        stopping = docker("exec", driver, "python", "-c", "from pathlib import Path; print(Path('/run/costflow/stop').exists())")
                    except subprocess.CalledProcessError:
                        latest_driver = inspect("container", [driver])[0]["State"]
                        if latest_driver["Status"] == "exited":
                            if latest_driver["ExitCode"] != 0:
                                raise RuntimeError("Synthetic workload failed; retain evidence and teardown owned resources") from None
                            continue  # Next iteration enforces JUnit and clean service exits.
                        raise
                    if stopping != "True":
                        raise RuntimeError("Service stopped before the driver's explicit shutdown boundary")
                if terminal["Status"] == "exited":
                    if terminal["ExitCode"] != 0:
                        raise RuntimeError("Synthetic workload failed; retain evidence and teardown owned resources")
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError("Workload timeout; no successful performance qualification")
                time.sleep(2)
        report = ET.parse(Path(state["driver_output"]) / "junit.xml").getroot()
        cases = list(report.iter("testcase"))
        if len(cases) != 1 or any(case.find(tag) is not None for case in cases for tag in ("failure", "error", "skipped")):
            raise RuntimeError("Incomplete/skipped synthetic workload")
        join_deadline = time.monotonic() + 10
        while any(c["State"]["Status"] == "running" for c in current if c["Config"]["Labels"]["com.docker.compose.service"] in {"api", "worker"}):
            if time.monotonic() >= join_deadline:
                raise RuntimeError("Services did not reach clean process exit after shutdown markers")
            time.sleep(0.1)
            current = inspect("container", owned["containers"])
            validate_runtime(state, current, inspect("network", owned["networks"]))
        if any(c["State"]["Status"] != "exited" or c["State"]["ExitCode"] != 0 for c in current
               if c["Config"]["Labels"]["com.docker.compose.service"] != "postgres"):
            raise RuntimeError("API/worker/driver must have clean terminal exits")
        state["status"] = "synthetic-run-completed"
        state["verified"] = True
        save(state)
    elif args.command == "status":
        text = inventory(state)
        print(json.dumps({"status": state["status"], "owned": text}, indent=2))
    else:
        owned = state.get("owned", {"containers": [], "networks": [], "volumes": []})
        current = inventory(state)
        if current != owned:
            raise RuntimeError("Ownership changed; refuse automatic removal")
        containers = inspect("container", owned.get("containers", []))
        for kind, records in (("container", containers), ("network", inspect("network", owned.get("networks", []))),
                              ("volume", inspect("volume", owned.get("volumes", [])))):
            if any((record.get("Config", {}).get("Labels", {}) if kind == "container" else record.get("Labels", {})).get(LABEL) != state["project"] for record in records):
                raise RuntimeError("Ownership label mismatch")
        (output / "owned-removal-list.json").write_text(json.dumps(owned, indent=2) + "\n")
        for c in containers:
            (output / (c["Config"]["Labels"]["com.docker.compose.service"] + ".log")).write_text(docker("logs", c["Id"]))
        if owned.get("containers"):
            docker("stop", "--time", "75", *owned["containers"])
            docker("rm", *owned["containers"])
        if owned.get("networks"):
            docker("network", "rm", *owned["networks"])
        if owned.get("volumes"):
            docker("volume", "rm", *owned["volumes"])
        state["status"] = "retired-owned-resources"
        save(state)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("command")
        parser.add_argument("--output", type=Path, required=True)
        parsed, _ = parser.parse_known_args()
        if parsed.command == "run":
            state = read_state(parsed.output.resolve())
            ids = state.get("owned", {}).get("containers", [])
            records = inspect("container", ids)
            if ids and all(c["Config"]["Labels"].get(LABEL) == state["project"] for c in records):
                try:
                    snapshot = [{"Id": c["Id"], "service": c["Config"]["Labels"]["com.docker.compose.service"],
                                 "State": {key: c["State"].get(key) for key in (
                                     "Status", "Running", "OOMKilled", "ExitCode", "StartedAt", "FinishedAt")},
                                 "RestartCount": c.get("RestartCount", 0),
                                 "caps": {key: c["HostConfig"].get(key) for key in (
                                     "NanoCpus", "Memory", "MemorySwap", "PidsLimit")}} for c in records]
                    (parsed.output.resolve() / "failure-inspection.json").write_text(json.dumps(snapshot, indent=2) + "\n")
                except Exception:
                    print("Failure state snapshot unavailable; continue owned cleanup", file=os.sys.stderr)
                finally:
                    docker("stop", "--time", "75", *ids)
                state["status"] = "failed-stopped-owned-containers"
                save(state)
        raise
