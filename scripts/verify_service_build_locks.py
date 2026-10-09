"""Offline service candidate checks; no network, installation or Docker calls."""
from __future__ import annotations

import argparse
import email
import hashlib
import importlib.util
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.tags import compatible_tags, cpython_tags
from packaging.utils import canonicalize_name, parse_wheel_filename

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ("business_api", "admin_service", "ai_gateway")

_input_spec = importlib.util.spec_from_file_location("service_build_inputs", Path(__file__).with_name("service_build_inputs.py"))
service_inputs = importlib.util.module_from_spec(_input_spec)
_input_spec.loader.exec_module(service_inputs)


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def requirements(path: Path, *, locked: bool = False) -> list[tuple[Requirement, set[str]]]:
    rows = []
    for raw in path.read_text().replace("\\\n", "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        req = Requirement(line.split("--hash=", 1)[0].strip())
        hashes = set(re.findall(r"--hash=sha256:([0-9a-f]{64})(?=\s|$)", line))
        require(req.url is None, f"Direct URL refused: {req.name}")
        if locked:
            specs = list(req.specifier)
            require(len(specs) == 1 and specs[0].operator == "=="
                    and "*" not in specs[0].version and hashes, f"Unpinned/unhashed: {req.name}")
            require(line.count("--hash=") == len(hashes), f"Invalid/duplicate hash: {req.name}")
        rows.append((req, hashes))
    return rows


def official(url: str, hosts: set[str]) -> bool:
    parsed = urlsplit(url)
    return parsed.scheme == "https" and parsed.hostname in hosts and not (
        parsed.username or parsed.password or parsed.fragment
    )


def wheel_tags(minor: int, arch: str) -> set:
    platforms = [f"manylinux_2_{v}_{arch}" for v in range(28, 4, -1)]
    platforms += [f"manylinux2014_{arch}"]
    if arch == "x86_64":
        platforms += [f"manylinux2010_{arch}", f"manylinux1_{arch}"]
    return set(cpython_tags((3, minor), platforms=platforms)) | set(
        compatible_tags((3, minor), interpreter=f"cp3{minor}", platforms=platforms)
    )


def active(req: Requirement, env: dict, extras: set[str]) -> bool:
    return req.marker is None or any(
        req.marker.evaluate({**env, "extra": extra}) for extra in (extras | {""})
    )


def verify_source_wiring(docker: str) -> None:
    fields = ("COMMIT", "TREE", "ARCHIVE_SHA256")
    for field in fields:
        require(re.search(rf'^ARG COSTFLOW_SOURCE_{field}=""$', docker, re.M),
                f"Source identity argument contract: {field}")
    logical = " ".join(docker.replace("\\\n", " ").split())
    env = "ENV " + " ".join(
        f"COSTFLOW_IMAGE_SOURCE_{field}=${{COSTFLOW_SOURCE_{field}}}" for field in fields)
    labels = "LABEL " + " ".join(
        f"com.costflow.source.{label}=${{COSTFLOW_SOURCE_{field}}}" for label, field in
        zip(("commit", "tree", "archive-sha256"), fields, strict=True))
    require(env in logical and labels in logical, "Source identity ENV/label contract")
    require(docker.index("--require-hashes") < docker.index('ARG COSTFLOW_SOURCE_COMMIT=""')
            < docker.rindex("COPY "), "Source identity/dependency layer ordering")


def verify_target(directory: Path, manifest: dict, arch: str) -> dict:
    full = manifest["python_manifest_version"]
    minor = int(manifest["python_minor"].split(".")[1])
    env = {**default_environment(), "sys_platform": "linux", "os_name": "posix",
           "platform_system": "Linux", "platform_machine": arch,
           "implementation_name": "cpython", "platform_python_implementation": "CPython",
           "python_version": manifest["python_minor"], "python_full_version": full,
           "implementation_version": full}
    locked = {}
    for req, hashes in requirements(directory / "requirements.lock", locked=True):
        if active(req, env, set()):
            name = canonicalize_name(req.name)
            require(name not in locked, f"Duplicate active pin: {name}")
            locked[name] = (req, hashes)
    metadata = {}
    target = f"cp3{minor}-{arch}"
    tags = wheel_tags(minor, arch)
    for name, (req, hashes) in locked.items():
        version = next(iter(req.specifier)).version
        package = manifest["pypi"]["packages"][f"{name}=={version}"]
        require(hashes <= {a["sha256"] for a in package["artifacts"]}, f"Unknown PyPI hash: {name}")
        wheel = package["wheel_metadata"].get(target)
        require(wheel, f"No compatible wheel metadata: {name}/{target}")
        artifact = next((a for a in package["artifacts"] if a["filename"] == wheel["filename"]), None)
        require(artifact and not artifact["yanked"] and artifact["sha256"] in hashes
                and artifact["sha256"] == wheel["wheel_sha256"], f"Wheel/hash mismatch: {name}")
        require(official(wheel["url"], {"files.pythonhosted.org"}), f"Unofficial metadata: {name}")
        require(parse_wheel_filename(wheel["filename"])[3] & tags, f"Incompatible wheel: {name}")
        for constraint in (package["requires_python"], artifact["requires_python"], wheel["requires_python"]):
            require(not constraint or SpecifierSet(constraint).contains(full), f"Requires-Python: {name}")
        metadata[name] = wheel
    reached: dict[str, set[str]] = {}
    pending = [req for req, _ in requirements(directory / "requirements.txt") if active(req, env, set())]
    while pending:
        dep = pending.pop()
        name = canonicalize_name(dep.name)
        require(name in locked, f"Missing closure dependency: {name}")
        version = next(iter(locked[name][0].specifier)).version
        require(dep.specifier.contains(version), f"Constraint mismatch: {dep} vs {version}")
        new_extras = set(dep.extras) | reached.get(name, set())
        if name in reached and new_extras == reached[name]:
            continue
        reached[name] = new_extras
        for raw in metadata[name]["requires_dist"]:
            child = Requirement(raw)
            if active(child, env, new_extras):
                pending.append(child)
    require(set(reached) == set(locked), f"Unreachable active pins: {sorted(set(locked) - set(reached))}")
    constraints = directory / "build-constraints.txt"
    if constraints.exists():
        for req, _ in requirements(constraints):
            if active(req, env, set()):
                name = canonicalize_name(req.name)
                require(name in locked and req.specifier.contains(next(iter(locked[name][0].specifier)).version),
                        f"Build constraint mismatch: {name}")
    return {"platform": f"linux/{'amd64' if arch == 'x86_64' else 'arm64'}",
            "python": full, "active_pins": len(locked), "closure": "passed",
            "wheel_metadata_and_tags": "passed", "install_build_runtime": "not_executed"}


def verify_source_evidence(manifest: dict, evidence: Path) -> None:
    for key, package in manifest["pypi"]["packages"].items():
        release_path = evidence / f"{key.replace('==', '-')}.json"
        require(sha256(release_path) == package["release_response_sha256"], f"Release snapshot hash: {key}")
        release = json.loads(release_path.read_bytes())
        official_hashes = {a["filename"]: a["digests"]["sha256"] for a in release["urls"]}
        for artifact in package["artifacts"]:
            require(official_hashes.get(artifact["filename"]) == artifact["sha256"], f"Release artifact: {key}")
        simple_path = evidence / f"{package['name']}-simple.json"
        require(sha256(simple_path) == package["simple_response_sha256"], f"Simple snapshot hash: {key}")
        simple = {f["filename"]: f for f in json.loads(simple_path.read_bytes())["files"]}
        for wheel in package["wheel_metadata"].values():
            path = evidence / (wheel["filename"] + ".metadata")
            require(sha256(path) == wheel["sha256"], f"METADATA snapshot hash: {key}")
            record = email.message_from_bytes(path.read_bytes())
            require((record.get_all("Requires-Dist") or []) == wheel["requires_dist"]
                    and (record["Requires-Python"] or "") == wheel["requires_python"], f"METADATA content: {key}")
            declared = simple[wheel["filename"]].get("core-metadata") or simple[wheel["filename"]].get("dist-info-metadata")
            require(declared["sha256"] == wheel["sha256"], f"PyPI METADATA hash: {key}")


def verify_service(root: Path, service: str, evidence: Path | None = None) -> dict:
    directory = root / service
    manifest = json.loads((directory / "build-lock.json").read_text())
    expected = {"requirements.txt", "requirements.lock"}
    if service == "ai_gateway":
        expected.add("build-constraints.txt")
    require(set(manifest["sha256"]) == expected, "Incomplete input/lock binding")
    for name, digest in manifest["sha256"].items():
        require(sha256(directory / name) == digest, f"Input/lock drift: {service}/{name}")
    image = manifest["base_image"]
    require(sha256(directory / image["manifest_file"]) == image["digest"].removeprefix("sha256:"), "Base manifest digest")
    index = json.loads((directory / image["manifest_file"]).read_bytes())
    require(official(image["url"], {"registry-1.docker.io"}), "Unofficial Docker source")
    identity = service_inputs.verified_inputs(directory)
    require(manifest["pypi"]["index_url"] == "https://pypi.org/simple", "Unofficial index")
    lock_keys = {f"{canonicalize_name(r.name)}=={next(iter(r.specifier)).version}"
                 for r, _ in requirements(directory / "requirements.lock", locked=True)}
    require(lock_keys == set(manifest["pypi"]["packages"]), "Incomplete provenance")
    for package in manifest["pypi"]["packages"].values():
        require(official(package["release_url"], {"pypi.org"}) and official(package["simple_url"], {"pypi.org"}), "Unofficial PyPI source")
        require(all(official(a["url"], {"files.pythonhosted.org"}) for a in package["artifacts"]), "Unofficial artifact")
    for arch in ("amd64", "arm64"):
        platform = next(m for m in index["manifests"] if m["platform"] == (
            {"architecture": arch, "os": "linux"} if arch == "amd64" else
            {"architecture": arch, "os": "linux", "variant": "v8"}))
        require(platform["annotations"]["org.opencontainers.image.version"].startswith(manifest["python_manifest_version"] + "-slim"), "Python manifest version")
    docker = (directory / "Dockerfile").read_text()
    require(f"FROM python:{manifest['python_minor']}-slim@{image['digest']}\n" in docker, "Docker base pin")
    context = root if service == "business_api" else directory
    copied = set()
    for line in docker.splitlines():
        if line.startswith("COPY "):
            for src in line.split()[1:-1]:
                require((context / src).exists(), f"Missing COPY source: {src}")
                copied.add(Path(src).name)
    require(expected | {"build-lock.json"} <= copied, "Missing dependency COPY inputs")
    require("--require-hashes" in docker and "--only-binary=:all:" in docker
            and "--isolated install" in docker and "-r requirements.lock" in docker
            and "m['sha256'].items()" in docker, "Docker hashed install/input guard")
    verify_source_wiring(docker)
    if evidence:
        verify_source_evidence(manifest, evidence)
    return {"service": service, "source_snapshots": "passed" if evidence else "not_supplied",
            "base_amd64_identity": identity,
            "source_identity_wiring": "passed", "frozen_source_and_image_readback": "not_executed",
            "targets": [verify_target(directory, manifest, arch) for arch in ("x86_64", "aarch64")]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-evidence", type=Path, help="Private saved PyPI JSON/METADATA directory")
    args = parser.parse_args()
    try:
        result = {"status": "passed", "network": "not_used", "services": [
            verify_service(ROOT, service, args.source_evidence) for service in SERVICES]}
    except (ValueError, KeyError, OSError, StopIteration) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
