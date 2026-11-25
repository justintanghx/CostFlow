"""SFH peer binding and read-only Compose comparison for the existing Admin release."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import uuid
from pathlib import Path

SFH_SECRET = "/var/lib/costflow/secrets/sfh-source-identity-read.token"
SFH_VENDOR_SECRET = "/var/lib/costflow/secrets/source-identity-read.token"
SFH_MOUNT = "/run/secrets/costflow-sfh-source-identity-read.token"
SFH_ORIGIN = "https://api.costflowx.com"
# Classic Docker loads the manifest's config hash as its image ID.
SFH_ADMIN_IMAGE = "sha256:8bba84836fae58adb4a44680742ec263034163fb42ab4acdac1c2e712627e63e"


def sfh_identity_verifier(guard):
    """Provision the reviewed server-local file atomically, returning only its verifier."""
    guard()
    if os.name != "posix" or os.geteuid() != 0:
        raise RuntimeError("The SFH peer file requires the existing privileged target")
    path = Path(SFH_SECRET)
    parent = path.parent
    if parent.resolve(strict=True) != parent:
        raise RuntimeError("Unexpected SFH peer directory identity")
    with os.fdopen(os.open(SFH_VENDOR_SECRET, os.O_RDONLY | os.O_NOFOLLOW), "rb") as previous:
        if not stat.S_ISREG(os.fstat(previous.fileno()).st_mode):
            raise RuntimeError("Unexpected original identity file")
        vendor = previous.read(68).rstrip(b"\r\n")
    if not re.fullmatch(b"[a-f0-9]{64}", vendor):
        raise RuntimeError("Original peer file has an unexpected format")
    directory = os.open(parent, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        parent_stat = os.fstat(directory)
        if parent_stat.st_uid != 0 or parent_stat.st_mode & 0o022:
            raise RuntimeError("Unexpected SFH peer directory permissions")
        if not os.path.lexists(path):
            guard()
            temporary = ".sfh-source-peer-" + uuid.uuid4().hex
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb") as secret_file:
                    secret_file.write(secrets.token_hex(32).encode("ascii"))
                    secret_file.flush()
                    os.fsync(secret_file.fileno())
                os.link(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
                os.fsync(directory)
            finally:
                os.unlink(temporary, dir_fd=directory)
        with os.fdopen(os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory), "rb") as secret_file:
            info = os.fstat(secret_file.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o400):
                raise RuntimeError("Unexpected SFH peer file identity")
            raw = secret_file.read(67)
        if not re.fullmatch(b"[a-f0-9]{64}", raw) or secrets.compare_digest(vendor, raw):
            raise RuntimeError("Invalid or shared SFH peer file")
        guard()
        return hashlib.sha256(raw).hexdigest()
    finally:
        os.close(directory)


def sfh_compose_services(actor_id, verifier, *, api_image):
    """Layer the SFH settings on the original effective Compose files for each service."""
    if (str(uuid.UUID(actor_id)) != actor_id or not re.fullmatch(r"[a-f0-9]{64}", verifier)
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", api_image)):
        raise ValueError("Invalid bound SFH actor, peer verifier or service image")
    env = {"BUSINESS_API_SOURCE_CONTRACT_RUNTIME_ENABLED": "1",
           "BUSINESS_API_SFH_IDENTITY_ACTOR_ID": actor_id,
           "BUSINESS_API_SFH_IDENTITY_READ_URL": SFH_ORIGIN + "/admin-api/internal/source-identities/sfh/current",
           "BUSINESS_API_SFH_IDENTITY_PEER_ORIGIN": SFH_ORIGIN,
           "BUSINESS_API_SFH_IDENTITY_READ_TOKEN_FILE": SFH_MOUNT}
    services = {"business_api": {"image": api_image, "environment": env,
        "volumes": [{"type": "bind", "source": SFH_SECRET, "target": SFH_MOUNT, "read_only": True,
                     "bind": {"create_host_path": False}}]}}
    services["admin_service"] = {"image": SFH_ADMIN_IMAGE,
        "environment": {"SOURCE_IDENTITY_SFH_TOKEN_SHA256": verifier, "SOURCE_IDENTITY_SFH_ACTOR_ID": actor_id}}
    return services


def check_sfh_compose_delta(before, after, service, patch):
    """Compare the full resolved models while permitting only the reviewed SFH fields."""
    expected = copy.deepcopy(before)
    observed = copy.deepcopy(after)
    original = expected["services"][service]
    original["image"] = patch["image"]
    original.setdefault("environment", {}).update(patch["environment"])
    if "volumes" in patch:
        volumes = original.setdefault("volumes", [])
        if any(v["target"] == SFH_MOUNT for v in volumes):
            raise ValueError("An SFH mount already exists in the original Compose chain")
        volumes.extend(copy.deepcopy(patch["volumes"]))
        # Compose omits a false create_host_path in its resolved JSON output.
        # Normalize only this new mount. Existing mounts must match exactly.
        for model in (original, observed["services"][service]):
            for mount in model.get("volumes", []):
                if mount["target"] == SFH_MOUNT and mount.get("bind") in (
                    None, {}, {"create_host_path": False}
                ):
                    mount.pop("bind", None)
            model["volumes"].sort(key=lambda item: item["target"])
    if expected != observed:
        raise ValueError(f"Unexpected resolved Compose change for {service}")


def sfh_compose_preview(bindings, overlay):
    """Read each running service's original ordered file list; return no effective env values."""
    actual = overlay["services"]
    admin_env = actual["admin_service"]["environment"]
    patches = sfh_compose_services(admin_env["SOURCE_IDENTITY_SFH_ACTOR_ID"],
        admin_env["SOURCE_IDENTITY_SFH_TOKEN_SHA256"], api_image=bindings["costflow-business-api"]["image"])
    if overlay != {"services": patches}:
        raise ValueError("Unexpected SFH Compose input")

    def read(args, *, content=None):
        response = subprocess.run(args, input=content, capture_output=True, timeout=90, check=False)
        if response.returncode:
            raise RuntimeError("SFH Compose readback command failed")
        return response.stdout.decode().strip()

    result = {}
    for name, service in (("costflow-admin", "admin_service"), ("costflow-business-api", "business_api")):
        bound = bindings[name]
        files = bound["compose_files"]
        if not files or bound["workdir"] != "/home/ubuntu/supabase/docker" or bound["project"] != "supabase":
            raise ValueError("Unexpected original Compose project")
        for key, value in (("project", bound["project"]), ("service", service),
                           ("project.working_dir", bound["workdir"]), ("project.config_files", ",".join(files))):
            label = '{{index .Config.Labels "com.docker.compose.' + key + '"}}'
            if read(["docker", "inspect", "--format", label, name]) != value:
                raise ValueError("Running service Compose binding changed")
        if read(["docker", "inspect", "--format", "{{.Image}} {{.State.Running}}", name]) != bound["image"] + " true":
            raise ValueError("Running service image or state changed")
        args = ["docker", "compose", "--project-directory", bound["workdir"], "-p", bound["project"]]
        for source in files:
            if not source.startswith("/home/ubuntu/") or ".." in Path(source).parts:
                raise ValueError("Unexpected original Compose file")
            args.extend(["-f", source])
        config = ["config", "--format", "json", service]
        before = json.loads(read([*args, *config]))
        original_image = before["services"][service]["image"]
        if read(["docker", "image", "inspect", "--format", "{{.Id}}", original_image]) != bound["image"]:
            raise ValueError("Original Compose image no longer resolves to the running image")
        patch = patches[service]
        content = json.dumps({"services": {service: patch}}).encode()
        after = json.loads(read([*args, "-f", "-", *config], content=content))
        check_sfh_compose_delta(before, after, service, patch)
        result[service] = {"file_count": len(files), "original_image": bound["image"],
            "candidate_image": patch["image"], "environment_keys": sorted(patch["environment"]),
            "new_readonly_mount": SFH_MOUNT if "volumes" in patch else None,
            "rollback_argv": [*args, "up", "-d", "--no-deps", "--no-build", "--pull", "never", service]}
    return result


def preview_files(bindings_path, overlay_path):
    try:
        bindings, overlay = (json.loads(path.read_text(encoding="utf-8-sig"))
                             for path in (bindings_path, overlay_path))
        report = sfh_compose_preview(bindings, overlay)
    except (OSError, ValueError, KeyError, RuntimeError, TimeoutError, subprocess.SubprocessError):
        print("SFH Compose preview failed. Check the bound service images, files and effective configurations.")
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Read the bound API and Admin Compose models and their rollback commands.")
    parser.add_argument("--sfh-compose-bindings", required=True, type=Path)
    parser.add_argument("--sfh-compose-overlay", required=True, type=Path)
    args = parser.parse_args()
    raise SystemExit(preview_files(args.sfh_compose_bindings, args.sfh_compose_overlay))
