"""Enable only the image-store feature on an empty GitHub-hosted Linux runner."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

SOCKET = "unix:///var/run/docker.sock"
CONFIG = Path("/etc/docker/daemon.json")


def hosted_guard(env: dict[str, str], platform: str, uid: int) -> None:
    required = {
        "GITHUB_ACTIONS": "true",
        "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Linux",
        "GITHUB_REPOSITORY": "justintanghx/CostFlow",
    }
    if (
        platform != "linux"
        or uid != 0
        or any(env.get(key) != value for key, value in required.items())
    ):
        raise RuntimeError(
            "Only this repository's fresh GitHub-hosted Linux job may configure its daemon"
        )
    if not env.get("RUNNER_TEMP") or not Path(env["RUNNER_TEMP"]).is_absolute():
        raise RuntimeError("GitHub runner temporary directory is required")


def enable_feature(value: dict) -> dict:
    if not isinstance(value, dict) or not isinstance(value.get("features", {}), dict):
        raise RuntimeError("Unsupported existing Docker daemon configuration")
    return {**value, "features": {**value.get("features", {}), "containerd-snapshotter": True}}


def command(args: list[str]) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("DOCKER_")}
    result = subprocess.run(args, env=env, text=True, capture_output=True, timeout=30, check=False)
    if result.returncode:
        raise RuntimeError("Hosted image-store preparation command failed")
    return result.stdout.strip()


def docker(*args: str) -> str:
    return command(["docker", "--host", SOCKET, *args])


def empty_runner() -> None:
    # This step is placed before any test/image-loading work in the fresh job.
    if docker("container", "ls", "--all", "--quiet") or docker("volume", "ls", "--quiet"):
        raise RuntimeError("Existing containers or volumes forbid a daemon restart")
    networks = set(docker("network", "ls", "--format", "{{.Name}}").splitlines())
    if networks != {"bridge", "host", "none"}:
        raise RuntimeError("Non-default Docker networks forbid a daemon restart")


def containerd_store() -> bool:
    status = json.loads(docker("info", "--format", "{{json .DriverStatus}}"))
    return ["driver-type", "io.containerd.snapshotter.v1"] in status


def prepare() -> dict:
    hosted_guard(dict(os.environ), sys.platform, os.geteuid() if hasattr(os, "geteuid") else -1)
    empty_runner()
    if containerd_store():
        return {"verified": True, "changed": False, "socket": SOCKET}
    if (
        CONFIG.parent.is_symlink()
        or CONFIG.is_symlink()
        or (CONFIG.exists() and not CONFIG.is_file())
    ):
        raise RuntimeError("Linked or non-regular Docker configuration refused")
    if CONFIG.exists() and (
        CONFIG.stat().st_size > 1024**2 or CONFIG.stat().st_uid != 0 or CONFIG.stat().st_gid != 0
    ):
        raise RuntimeError("Unexpected Docker configuration size or ownership")
    if CONFIG.exists() and (not hasattr(os, "listxattr") or os.listxattr(CONFIG)):
        raise RuntimeError(
            "Docker configuration ACLs or extended attributes require separate review"
        )
    original = CONFIG.read_bytes() if CONFIG.exists() else b"{}"
    current = json.loads(original)
    prepared = json.dumps(enable_feature(current), indent=2).encode() + b"\n"
    empty_runner()  # Recheck immediately before the only configuration change.
    CONFIG.parent.mkdir(exist_ok=True)
    temporary = CONFIG.with_name(".costflow-image-store-" + uuid.uuid4().hex + ".json")
    mode = stat.S_IMODE(CONFIG.stat().st_mode) if CONFIG.exists() else 0o644
    with temporary.open("xb") as stream:
        stream.write(prepared)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temporary, mode)
    os.replace(temporary, CONFIG)
    command(["systemctl", "restart", "docker"])
    deadline = time.monotonic() + 30
    while True:
        try:
            verified = containerd_store()
        except RuntimeError:
            verified = False
        if verified:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("Containerd image-store activation could not be verified")
        time.sleep(1)
    empty_runner()
    return {
        "verified": True,
        "changed": True,
        "socket": SOCKET,
        "config_before_sha256": hashlib.sha256(original).hexdigest(),
        "config_after_sha256": hashlib.sha256(prepared).hexdigest(),
        "changed_setting": "features.containerd-snapshotter",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    # The exclusive receipt is reserved before any mutation; no automatic retry.
    hosted_guard(dict(os.environ), sys.platform, os.geteuid() if hasattr(os, "geteuid") else -1)
    if args.evidence.resolve().parent != Path(os.environ["RUNNER_TEMP"]).resolve():
        raise RuntimeError("Image-store evidence must stay in this job's temporary directory")
    with args.evidence.open("x", encoding="utf-8") as stream:
        try:
            receipt = prepare()
        except Exception as error:
            json.dump({"verified": False, "error_type": type(error).__name__}, stream)
            raise RuntimeError(
                "Hosted image-store setup incomplete; inspect the private job"
            ) from None
        json.dump(receipt, stream, indent=2)


if __name__ == "__main__":
    main()
