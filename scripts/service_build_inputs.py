"""Small offline verifier for declared service inputs and official OCI identity."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

REVIEWED_BASES = {
    "3.13-slim": "sha256:bf44cdfcb76cd3b41e879bc058fc37ec5872002ccfde7fcb765e218cde0cd79c",
    "3.12-slim": "sha256:05cda9777409a9c3ffddd94a4c476b79f0769a0b4857f0c7ed9226b6800b0d6f",
}
SERVICE_MINOR = {"business_api": "3.13", "admin_service": "3.12", "ai_gateway": "3.12"}
REGISTRY = "https://registry-1.docker.io/v2/library/python/"


def require(ok, code):
    if not ok:
        raise ValueError(code)


def checked_bytes(directory: Path, name: str) -> bytes:
    require(Path(name).name == name, "service_build_input_path")
    path = directory / name
    require(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= 2 * 1024**2,
            "service_build_input_file")
    return path.read_bytes()


def digest(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def verified_inputs(directory: Path) -> dict:
    """Bind input bytes and index → linux/amd64 manifest → image config."""
    minor = SERVICE_MINOR[directory.name]
    lock = json.loads(checked_bytes(directory, "build-lock.json"))
    names = {"requirements.txt", "requirements.lock"}
    if directory.name == "ai_gateway":
        names.add("build-constraints.txt")
    require(lock["python_minor"] == minor and set(lock["sha256"]) == names,
            "service_build_input_binding")
    for name in names:
        require(hashlib.sha256(checked_bytes(directory, name)).hexdigest() == lock["sha256"][name],
                "service_build_input_drift")
    image = lock["base_image"]
    tag, expected = minor + "-slim", REVIEWED_BASES[minor + "-slim"]
    require(image["tag"] == tag and image["digest"] == expected
            and image["url"] == REGISTRY + "manifests/" + tag
            and image["manifest_file"] == "base-image.manifest.json",
            "service_base_index_binding")
    index_raw = checked_bytes(directory, "base-image.manifest.json")
    require(digest(index_raw) == expected, "service_base_index_digest")
    index = json.loads(index_raw)
    require(index["schemaVersion"] == 2 and index["mediaType"] == "application/vnd.oci.image.index.v1+json",
            "service_base_index_type")
    platform = {"architecture": "amd64", "os": "linux"}
    descriptors = [row for row in index["manifests"] if row.get("platform") == platform]
    require(len(descriptors) == 1, "service_base_platform_binding")
    descriptor = descriptors[0]
    binding = image["platform_metadata"]["linux/amd64"]
    manifest_name, config_name = "base-image.amd64.manifest.json", "base-image.amd64.config.json"
    require(binding["platform"] == platform and binding["digest"] == descriptor["digest"]
            and binding["manifest_file"] == manifest_name and binding["config_file"] == config_name
            and binding["url"] == REGISTRY + "manifests/" + descriptor["digest"],
            "service_base_platform_binding")
    manifest_raw = checked_bytes(directory, manifest_name)
    require(digest(manifest_raw) == descriptor["digest"] and len(manifest_raw) == descriptor["size"],
            "service_base_platform_digest")
    manifest = json.loads(manifest_raw)
    require(manifest["schemaVersion"] == 2
            and manifest["mediaType"] == descriptor["mediaType"] == "application/vnd.oci.image.manifest.v1+json",
            "service_base_platform_type")
    config_descriptor = manifest["config"]
    require(binding["config_digest"] == config_descriptor["digest"]
            and binding["config_url"] == REGISTRY + "blobs/" + config_descriptor["digest"],
            "service_base_config_binding")
    config_raw = checked_bytes(directory, config_name)
    require(digest(config_raw) == config_descriptor["digest"] and len(config_raw) == config_descriptor["size"],
            "service_base_config_digest")
    config = json.loads(config_raw)
    require(config["os"] == "linux" and config["architecture"] == "amd64" and not config.get("variant"),
            "service_base_config_platform")
    require("PYTHON_VERSION=" + lock["python_manifest_version"] in config["config"]["Env"],
            "service_base_python_version")
    docker = checked_bytes(directory, "Dockerfile").decode()
    require(next((line for line in docker.splitlines() if line.startswith("FROM ")), "")
            == "FROM python:" + tag + "@" + expected, "service_base_recipe_binding")
    return {"immutable_ref": "python@" + expected, "image_id": config_descriptor["digest"],
            "platform": "linux/amd64", "platform_manifest_digest": descriptor["digest"],
            "source_files": sorted(names | {"Dockerfile", "build-lock.json", "base-image.manifest.json",
                                           manifest_name, config_name})}
