"""Actual bounded TAR/OCI identity and allocation inspection; no extraction.

Allocation is the existing 4 KiB model, not a measured daemon import peak.
"""

import gzip
import hashlib
import json
import re
import tarfile
from pathlib import Path, PurePosixPath


def require(value, message):
    if not value:
        raise RuntimeError(message)


def file_sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def chains(diff_ids):
    result = []
    for value in diff_ids:
        result.append(
            value
            if not result
            else "sha256:" + hashlib.sha256((result[-1] + " " + value).encode()).hexdigest()
        )
    return result


def safe_name(name):
    path = PurePosixPath(name)
    require(
        not path.is_absolute() and ".." not in path.parts and "\\" not in name,
        "Unsafe archive member",
    )
    return str(path)


def unique_object(pairs):
    value = {}
    for key, item in pairs:
        require(key not in value, "Duplicate metadata key")
        value[key] = item
    return value


def inspect_archive(
    path, expected_sha256, expected_bytes, *, block_size=4096, maximum_uncompressed=4 * 1024**3
):
    """Verify exact source bytes, blobs, config and every uncompressed diff ID."""
    path = Path(path)
    before = path.stat()
    require(
        before.st_size == expected_bytes and file_sha(path) == expected_sha256,
        "Archive bytes/hash mismatch",
    )
    with tarfile.open(path, "r:*") as archive:
        members = archive.getmembers()
        require(len(members) <= 10000, "Outer archive member limit")
        names = [safe_name(m.name) for m in members]
        require(
            len(set(names)) == len(names) and all(m.isfile() or m.isdir() for m in members),
            "Duplicate or special outer archive member",
        )

        def read(name):
            member = archive.getmember(safe_name(name))
            require(member.isfile() and member.size <= 16 * 1024**2, "Metadata member limit")
            return archive.extractfile(member).read()

        for member in members:
            if member.isfile() and member.name.startswith("blobs/sha256/"):
                h = hashlib.sha256()
                with archive.extractfile(member) as source:
                    for block in iter(lambda: source.read(1024 * 1024), b""):
                        h.update(block)
                require(h.hexdigest() == member.name.rsplit("/", 1)[-1], "OCI blob digest mismatch")
        manifests = json.loads(read("manifest.json"), object_pairs_hook=unique_object)
        require(len(manifests) == 1, "Ambiguous image archive")
        manifest = manifests[0]
        config_raw = read(manifest["Config"])
        config = json.loads(config_raw, object_pairs_hook=unique_object)
        config_id = "sha256:" + hashlib.sha256(config_raw).hexdigest()
        diff_ids = config["rootfs"]["diff_ids"]
        require(len(diff_ids) == len(manifest["Layers"]), "Layer/config length mismatch")
        layers = []
        for diff_id, chain, name in zip(
            diff_ids, chains(diff_ids), manifest["Layers"], strict=True
        ):
            with archive.extractfile(safe_name(name)) as source:
                magic = source.read(2)
                source.seek(0)
                decoded = gzip.GzipFile(fileobj=source) if magic == b"\x1f\x8b" else source
                h, size = hashlib.sha256(), 0
                for block in iter(lambda decoded=decoded: decoded.read(1024 * 1024), b""):
                    size += len(block)
                    require(size <= maximum_uncompressed, "Uncompressed layer limit")
                    h.update(block)
                require("sha256:" + h.hexdigest() == diff_id, "Uncompressed diff ID mismatch")
            allocated, directories, count = 0, set(), 0
            with tarfile.open(fileobj=archive.extractfile(name), mode="r|*") as layer:
                for entry in layer:
                    count += 1
                    require(count <= 500000, "Layer entry limit")
                    entry_path = PurePosixPath(safe_name(entry.name))
                    directories.update(str(p) for p in entry_path.parents if str(p) != ".")
                    if entry.isdir():
                        directories.add(str(entry_path))
                    elif entry.isfile():
                        allocated += (entry.size + block_size - 1) // block_size * block_size
                    elif entry.issym() or entry.islnk():
                        # Symlink payload allocation is conservatively one block.
                        allocated += block_size
                    else:
                        require(False, "Unsupported layer special member")
            layers.append(
                dict(
                    diff_id=diff_id,
                    chain_id=chain,
                    allocation_model_bytes=allocated + len(directories) * block_size,
                )
            )
        def descriptor_blob(descriptor, *, complete=False):
            digest = descriptor["digest"]
            require(isinstance(digest, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", digest),
                    "Invalid OCI descriptor digest")
            raw = read("blobs/sha256/" + digest.removeprefix("sha256:"))
            require("sha256:" + hashlib.sha256(raw).hexdigest() == digest,
                    "OCI descriptor digest mismatch")
            if complete or "size" in descriptor:
                require(type(descriptor.get("size")) is int and descriptor["size"] == len(raw),
                        "OCI descriptor size mismatch")
            return json.loads(raw, object_pairs_hook=unique_object)

        root_index = json.loads(read("index.json"), object_pairs_hook=unique_object)
        require(len(root_index["manifests"]) == 1, "Ambiguous root OCI index")
        root_descriptor = root_index["manifests"][0]
        oci_index = root_descriptor["digest"]
        index = descriptor_blob(root_descriptor)
        platform_identity = {"architecture": "amd64", "os": "linux"}
        manifest_types = {"application/vnd.oci.image.manifest.v1+json",
                          "application/vnd.docker.distribution.manifest.v2+json"}
        if root_descriptor.get("mediaType") in manifest_types:
            # Docker's containerd image store may save a single manifest directly.
            # Keep its actual root digest as the engine OCI identity, not config_id.
            platform = descriptor_blob(root_descriptor, complete=True)
            require(platform.get("schemaVersion") == 2
                    and platform.get("mediaType") == root_descriptor["mediaType"]
                    and "manifests" not in platform, "Invalid direct OCI manifest")
            require("platform" not in root_descriptor
                    or root_descriptor["platform"] == platform_identity,
                    "Direct OCI platform mismatch")
            platform_descriptor = root_descriptor
            descriptor_blob(platform["config"], complete=True)
            for layer_descriptor in platform["layers"]:
                digest = layer_descriptor["digest"]
                require(isinstance(digest, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", digest),
                        "Invalid layer descriptor digest")
                member = archive.getmember("blobs/sha256/" + digest.removeprefix("sha256:"))
                require(member.isfile() and type(layer_descriptor.get("size")) is int
                        and layer_descriptor["size"] == member.size, "Layer descriptor size mismatch")
        else:
            require(root_descriptor.get("mediaType") in (None,
                    "application/vnd.oci.image.index.v1+json",
                    "application/vnd.docker.distribution.manifest.list.v2+json"),
                    "Unsupported OCI root descriptor")
            platforms = [m for m in index["manifests"] if m.get("platform") == platform_identity]
            require(len(platforms) == 1, "Missing unique linux/amd64 platform")
            platform_descriptor = platforms[0]
            platform = descriptor_blob(platform_descriptor)
        require(platform["config"]["digest"] == config_id, "OCI platform/config mapping mismatch")
        require(
            [i["digest"] for i in platform["layers"]]
            == ["sha256:" + p.rsplit("/", 1)[-1] for p in manifest["Layers"]],
            "OCI platform/archive layer mapping mismatch",
        )
        require(
            config["architecture"] == "amd64" and config["os"] == "linux", "Image platform mismatch"
        )
        outer_dirs = set()
        outer_bytes = 0
        for member in members:
            p = PurePosixPath(member.name)
            outer_dirs.update(str(x) for x in p.parents if str(x) != ".")
            if member.isdir():
                outer_dirs.add(str(p))
            if member.isfile():
                outer_bytes += (member.size + block_size - 1) // block_size * block_size
    after = path.stat()
    require(
        (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
        == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns),
        "Archive changed during inspection",
    )
    return dict(
        archive_sha256=expected_sha256,
        archive_bytes=expected_bytes,
        archive_allocated_bytes=(expected_bytes + block_size - 1) // block_size * block_size,
        config_id=config_id,
        oci_index=oci_index,
        platform_manifest=platform_descriptor["digest"],
        repo_tags=manifest.get("RepoTags") or [],
        config=config["config"],
        diff_ids=diff_ids,
        layers=layers,
        load_temporary_bytes=outer_bytes + len(outer_dirs) * block_size,
    )


def verify_engine_image(actual, archive, engine_mode):
    """Do not rewrite an observed OCI ID into a classic config identity."""
    require(engine_mode in ("classic", "oci"), "Unreviewed engine identity mode")
    expected = archive["config_id" if engine_mode == "classic" else "oci_index"]
    require(actual["Id"] == expected, "Actual engine image identity mismatch")
    require(
        actual["Architecture"] == "amd64" and actual["Os"] == "linux", "Engine platform mismatch"
    )
    require(actual["RootFS"]["Layers"] == archive["diff_ids"], "Engine layer identity mismatch")
    require(
        actual["Config"].get("Labels") == archive["config"].get("Labels")
        and actual["Config"].get("Env") == archive["config"].get("Env"),
        "Engine provenance/config mismatch",
    )
    return expected
