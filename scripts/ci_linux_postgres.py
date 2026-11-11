"""Owned Linux CI main PostgreSQL fixture; sidecars keep their retained helper."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import ci_postgres_partition  # noqa: E402
from tests.owned_test_container import cleanup_recorded_containers  # noqa: E402

PG_ID = "sha256:8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809"
# This is a verified public OCI index, retained as .Id by the containerd store.
# Its linux/amd64 manifest is 68c8f729caca8638396647002948c0ab753fda787cbee9e887f7166169c6b87e;
# config is 0b42deb40e1694f2595be402b1c3d9f0ab132aef0912f0904d1f3efc94edc9e1 (PG 15.8).
# Do not substitute the config ID for the original containerd image identity.
PG_REFERENCE = "postgres@sha256:8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809"
LOCAL_DOCKER = "unix:///var/run/docker.sock"
INSPECT = (
    '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},'
    '"labels":{{json .Config.Labels}},"auto_remove":{{json .HostConfig.AutoRemove}},'
    '"network_mode":{{json .HostConfig.NetworkMode}},"networks":{{json .NetworkSettings.Networks}},'
    '"bindings":{{json .HostConfig.PortBindings}},"ports":{{json .NetworkSettings.Ports}},'
    '"running":{{json .State.Running}},"oom_killed":{{json .State.OOMKilled}},'
    '"exit_code":{{json .State.ExitCode}},"memory":{{json .HostConfig.Memory}},'
    '"nano_cpus":{{json .HostConfig.NanoCpus}}}'
)


def local_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in (
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_TLS",
        "DOCKER_TLS_VERIFY",
        "DOCKER_CERT_PATH",
    ):
        env.pop(key, None)
    env["DOCKER_HOST"] = LOCAL_DOCKER
    return env


def run(command, **kwargs):
    if command[0] == "docker":
        command = ["docker", "--host", LOCAL_DOCKER, *command[1:]]
    return subprocess.run(command, env=kwargs.pop("env", local_env()), **kwargs)


def checked(command, *, input=None, env=None, timeout=45):
    result = run(
        command,
        input=input,
        env=env or local_env(),
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        raise RuntimeError("Owned Linux CI command failed")
    return result.stdout.strip()


def save(path: Path, value: dict) -> None:
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def verify_main(actual: dict, record: dict) -> dict:
    if (
        not re.fullmatch(r"[0-9a-f]{64}", actual["id"])
        or record.get("id") not in (None, actual["id"])
        or actual["name"] != "/" + record["name"]
        or actual["image"] != PG_ID
        or any(
            (actual["labels"] or {}).get(key) != value for key, value in record["labels"].items()
        )
        or actual["auto_remove"] is not False
        or actual["network_mode"] != "bridge"
        or (actual["running"] and set(actual["networks"]) != {"bridge"})
        or actual["memory"] != 768 * 1024**2
        or actual["nano_cpus"] != 1_000_000_000
    ):
        raise RuntimeError("Owned main PostgreSQL identity or configuration changed")
    bindings = actual["bindings"] or {}
    if (
        set(bindings) != {"5432/tcp"}
        or len(bindings["5432/tcp"]) != 1
        or bindings["5432/tcp"][0]["HostIp"] != "127.0.0.1"
    ):
        raise RuntimeError("Owned main PostgreSQL is not loopback-only")
    return actual


def inspect_main(output: Path) -> tuple[dict, dict | None]:
    record = json.loads((output / "main.json").read_text(encoding="utf-8"))
    if (
        not re.fullmatch(r"[0-9a-f]{40}", record["source_commit"])
        or not re.fullmatch(r"[0-9a-f]{32}", record["owner"])
        or record["name"] != "costflow-profile-gate-ci-" + record["owner"]
        or record["labels"]
        != {"costflow.ci.owner": record["owner"], "costflow.ci.source": record["source_commit"]}
        or record.get("disposition") != "stop-retain"
    ):
        raise RuntimeError("Owned main PostgreSQL reservation is invalid")
    target = record.get("id") or record["name"]
    result = run(
        ["docker", "inspect", "--format", INSPECT, target],
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if result.returncode:
        if any(f"No such {kind}: {target}" in result.stderr for kind in ("object", "container")):
            if record["state"] == "reserved":
                return record, None
            raise RuntimeError("Main creation outcome or retained container absence is unresolved")
        raise RuntimeError("Owned main PostgreSQL inspection unavailable")
    actual = verify_main(json.loads(result.stdout), record)
    record["id"] = actual["id"]
    save(output / "main.json", record)
    return record, actual


def create_main(output: Path, source_commit: str) -> dict[str, str]:
    if not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise RuntimeError("Frozen source commit is required before fixture creation")
    identity = checked(
        [
            "docker",
            "image",
            "inspect",
            "--format",
            "{{.Id}}|{{.Os}}|{{.Architecture}}",
            PG_REFERENCE,
        ]
    )
    if identity != PG_ID + "|linux|amd64":
        raise RuntimeError("Pinned PostgreSQL image is unavailable or changed")
    owner = uuid.uuid4().hex
    record = {
        "source_commit": source_commit,
        "owner": owner,
        "name": "costflow-profile-gate-ci-" + owner,
        "id": None,
        "labels": {"costflow.ci.owner": owner, "costflow.ci.source": source_commit},
        "disposition": "stop-retain",
        "state": "reserved",
    }
    save(output / "main.json", record)
    password = secrets.token_hex(24)
    command = [
        "docker",
        "create",
        "--pull=never",
        "--name",
        record["name"],
        "--cidfile",
        str(output / "main.cid"),
        "--network",
        "bridge",
        "--restart",
        "no",
        "--memory",
        "768m",
        "--cpus",
        "1",
        "--shm-size",
        "64m",
        "--publish",
        "127.0.0.1::5432",
        "--env",
        "POSTGRES_PASSWORD",
        "--env",
        "POSTGRES_DB=costflow_shadow",
        "--env",
        "POSTGRES_INITDB_ARGS=--locale-provider=icu --icu-locale=en-US",
    ]
    for key, value in record["labels"].items():
        command += ["--label", key + "=" + value]
    record["state"] = "creating"
    save(output / "main.json", record)
    # Docker reads this synthetic value from the command environment, never argv/files.
    checked([*command, PG_REFERENCE], env={**local_env(), "POSTGRES_PASSWORD": password})
    record, actual = inspect_main(output)
    if actual is None or actual["running"]:
        raise RuntimeError("Main DB must be bound before starting")
    cidfile = output / "main.cid"
    if cidfile.is_symlink() or cidfile.read_text(encoding="ascii").strip() != actual["id"]:
        raise RuntimeError("Owned main PostgreSQL cidfile does not match inspected identity")
    record["state"] = "created"
    save(output / "main.json", record)
    checked(["docker", "start", actual["id"]])
    deadline = time.monotonic() + 60
    while True:
        record, actual = inspect_main(output)
        if actual is None or not actual["running"]:
            raise RuntimeError("Owned main DB exited before readiness")
        ready = run(
            ["docker", "exec", actual["id"], "pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
            capture_output=True,
            timeout=10,
            check=False,
        )
        if ready.returncode == 0:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("Owned main DB readiness deadline")
        time.sleep(1)
    ports = actual["ports"].get("5432/tcp") or []
    if len(ports) != 1 or ports[0]["HostIp"] != "127.0.0.1" or not ports[0]["HostPort"].isdigit():
        raise RuntimeError("Owned main DB endpoint changed")
    port = ports[0]["HostPort"]
    checked(
        [
            "docker",
            "exec",
            "-i",
            actual["id"],
            "psql",
            "-X",
            "-U",
            "postgres",
            "-d",
            "costflow_shadow",
            "-v",
            "ON_ERROR_STOP=1",
        ],
        input=f"CREATE ROLE costflow_business LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '{password}'; CREATE ROLE service_role;",
    )
    env = local_env()
    for key in list(env):
        if (
            key.startswith("PG")
            or key.startswith("COSTFLOW_TEST_")
            or key == "BUDGET_PREVIEW_PG_DSN"
        ):
            env.pop(key)
    env.update(
        PGPASSWORD=password,
        COSTFLOW_TEST_POSTGRES_DSN=f"postgresql://costflow_business@127.0.0.1:{port}/costflow_shadow",
        COSTFLOW_TEST_POSTGRES_ADMIN_DSN=f"postgresql://postgres@127.0.0.1:{port}/costflow_shadow",
        COSTFLOW_TEST_POSTGRES_TARGET="shadow",
        COSTFLOW_TEST_CONTAINER_PG_ID=actual["id"],
        COSTFLOW_TEST_CONTAINER_PG_NAME=record["name"],
        COSTFLOW_TEST_RUN_ID=owner,
        COSTFLOW_TEST_SOURCE_COMMIT=source_commit,
        COSTFLOW_TEST_CONTAINER_EVIDENCE_DIR=str(output / "owned-containers"),
    )
    from scripts.ci_retained_policy_images import IMAGE_IDS

    env.update(
        COSTFLOW_TEST_FORWARD_POLICY_IMAGE=IMAGE_IDS[0],
        COSTFLOW_TEST_ROLLBACK_POLICY_IMAGE=IMAGE_IDS[1],
    )
    return env


def cleanup_sidecars(output: Path, record: dict) -> None:
    root = output / "owned-containers"
    uncertain, errors = [], []
    for directory in root.iterdir():
        path = directory / "ownership.json"
        try:
            child = json.loads(path.read_text(encoding="utf-8"))
        except Exception as error:
            errors.append(error)
            continue
        if child.get("container_id") is None and child.get("status") in (
            "creating",
            "create_failed",
            "absent",
        ):
            uncertain.append(path)
    try:
        cleanup_recorded_containers(
            root, run_id=record["owner"], source_commit=record["source_commit"], runner=run
        )
    except Exception as error:
        errors.append(error)
    for path in uncertain:
        try:
            if json.loads(path.read_text(encoding="utf-8")).get("container_id") is None:
                raise RuntimeError("Sidecar daemon-side create outcome remains unresolved")
        except Exception as error:
            errors.append(error)
    if errors:
        raise ExceptionGroup("Owned sidecar cleanup remains incomplete", errors)


def cleanup(output: Path) -> bool:
    errors = []
    if not (output / "main.json").exists():
        return True
    try:
        record = json.loads((output / "main.json").read_text(encoding="utf-8"))
        cleanup_sidecars(output, record)
    except Exception as error:
        errors.append("sidecars:" + type(error).__name__)
    main = None
    try:
        _, main = inspect_main(output)
        if main and main["running"]:
            checked(["docker", "stop", "--time", "10", main["id"]], timeout=30)
            _, main = inspect_main(output)
        if main and (
            main["running"] or main["auto_remove"] or main["oom_killed"] or main["exit_code"] != 0
        ):
            raise RuntimeError("Owned main DB terminal is not stopped, retained and healthy")
    except Exception as error:
        errors.append("main:" + type(error).__name__)
    save(
        output / "cleanup.json",
        {
            "passed": not errors,
            "errors": errors,
            "main": {
                key: main[key]
                for key in ("id", "running", "auto_remove", "exit_code", "oom_killed")
            }
            if main
            else None,
        },
    )
    return not errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cleanup", action="store_true")
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        raise RuntimeError("Hosted owned PostgreSQL entry requires Linux")
    if args.cleanup:
        return 0 if cleanup(args.output) else 1
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "owned-containers").mkdir()
    source = ci_postgres_partition.git("rev-parse", "HEAD")
    code = 1
    try:
        env = create_main(args.output, source)
        checked([sys.executable, "-B", "scripts/prepare_ci_postgres.py"], env=env, timeout=300)
        result = run(
            [
                sys.executable,
                "-B",
                "scripts/ci_postgres_partition.py",
                "--platform",
                "linux",
                "--output",
                str(args.output / "partition"),
            ],
            env=env,
            timeout=4800,
            check=False,
        )
        code = result.returncode
    finally:
        if not cleanup(args.output):
            code = 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
