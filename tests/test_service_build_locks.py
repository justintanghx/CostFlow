"""Reject drift and incomplete service lock candidates without package installs."""
import hashlib
import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("verify_service_build_locks", ROOT / "scripts/verify_service_build_locks.py")
verify = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify)


@pytest.fixture
def candidate(tmp_path):
    shutil.copytree(ROOT / "admin_service", tmp_path / "admin_service")
    directory = tmp_path / "admin_service"
    manifest = json.loads((directory / "build-lock.json").read_text())
    return tmp_path, directory, manifest


def save_manifest(directory, manifest):
    (directory / "build-lock.json").write_text(json.dumps(manifest))


def rebind_lock(directory, manifest, text):
    data = text.encode("utf-8")
    (directory / "requirements.lock").write_bytes(data)
    manifest["sha256"]["requirements.lock"] = hashlib.sha256(data).hexdigest()
    save_manifest(directory, manifest)


@pytest.mark.parametrize("service", verify.SERVICES)
def test_service_candidate_has_complete_linux_closure(service):
    result = verify.verify_service(ROOT, service)
    assert len(result["targets"]) == 2
    assert all(t["closure"] == "passed" and t["install_build_runtime"] == "not_executed"
               for t in result["targets"])


def test_original_input_drift_is_rejected(candidate):
    root, directory, _ = candidate
    with (directory / "requirements.txt").open("a") as stream:
        stream.write("\nhttpx==0.27.2\n")
    with pytest.raises(ValueError, match="Input/lock drift"):
        verify.verify_service(root, "admin_service")


def test_unhashed_or_wildcard_lock_is_rejected(candidate):
    root, directory, manifest = candidate
    text = (directory / "requirements.lock").read_text().replace("fastapi==0.115.6", "fastapi==0.115.*")
    rebind_lock(directory, manifest, text)
    with pytest.raises(ValueError, match="Unpinned/unhashed"):
        verify.verify_service(root, "admin_service")


def test_standard_extra_missing_from_lock_is_rejected(candidate):
    root, directory, manifest = candidate
    lines = (directory / "requirements.lock").read_text().replace("\\\n", "").splitlines()
    text = "\n".join(line for line in lines if not line.startswith("httptools==")) + "\n"
    manifest["pypi"]["packages"].pop("httptools==0.8.0")
    rebind_lock(directory, manifest, text)
    with pytest.raises(ValueError, match="Missing closure dependency: httptools"):
        verify.verify_service(root, "admin_service")


def test_incompatible_python_metadata_is_rejected(candidate):
    root, directory, manifest = candidate
    manifest["pypi"]["packages"]["fastapi==0.115.6"]["wheel_metadata"]["cp312-x86_64"]["requires_python"] = ">=3.13"
    save_manifest(directory, manifest)
    with pytest.raises(ValueError, match="Requires-Python: fastapi"):
        verify.verify_service(root, "admin_service")


def test_windows_wheel_for_linux_is_rejected(candidate):
    root, directory, manifest = candidate
    package = manifest["pypi"]["packages"]["pydantic-core==2.27.2"]
    artifact = next(a for a in package["artifacts"] if a["filename"].endswith("win_amd64.whl"))
    wheel = package["wheel_metadata"]["cp312-x86_64"]
    wheel.update(filename=artifact["filename"], wheel_sha256=artifact["sha256"], url=artifact["url"] + ".metadata")
    save_manifest(directory, manifest)
    with pytest.raises(ValueError, match="Incompatible wheel: pydantic-core"):
        verify.verify_service(root, "admin_service")


def test_missing_arm64_metadata_is_rejected(candidate):
    root, directory, manifest = candidate
    manifest["pypi"]["packages"]["pydantic-core==2.27.2"]["wheel_metadata"].pop("cp312-aarch64")
    save_manifest(directory, manifest)
    with pytest.raises(ValueError, match="No compatible wheel metadata"):
        verify.verify_service(root, "admin_service")


def test_base_manifest_byte_drift_is_rejected(candidate):
    root, directory, _ = candidate
    with (directory / "base-image.manifest.json").open("a") as stream:
        stream.write("\n")
    with pytest.raises(ValueError, match="Base manifest digest"):
        verify.verify_service(root, "admin_service")


def test_unofficial_provenance_is_rejected(candidate):
    root, directory, manifest = candidate
    manifest["pypi"]["index_url"] = "https://example.invalid/simple"
    save_manifest(directory, manifest)
    with pytest.raises(ValueError, match="Unofficial index"):
        verify.verify_service(root, "admin_service")


def test_docker_missing_lock_copy_is_rejected(candidate):
    root, directory, _ = candidate
    path = directory / "Dockerfile"
    path.write_text(path.read_text().replace("COPY requirements.txt requirements.lock build-lock.json ./", "COPY requirements.txt build-lock.json ./"))
    with pytest.raises(ValueError, match="Missing dependency COPY inputs"):
        verify.verify_service(root, "admin_service")


def test_hardcoded_preparation_source_is_rejected(candidate):
    root, directory, _ = candidate
    path = directory / "Dockerfile"
    path.write_text(path.read_text().replace('ARG COSTFLOW_SOURCE_COMMIT=""',
                                           'ARG COSTFLOW_SOURCE_COMMIT="55abd62e85d675549648f01aad04a0bc2ac9d93f"'))
    with pytest.raises(ValueError, match="Source identity argument contract: COMMIT"):
        verify.verify_service(root, "admin_service")


def test_missing_source_label_is_rejected(candidate):
    root, directory, _ = candidate
    path = directory / "Dockerfile"
    path.write_text(path.read_text().replace("com.costflow.source.tree=${COSTFLOW_SOURCE_TREE}",
                                           "com.costflow.source.tree=unbound"))
    with pytest.raises(ValueError, match="Source identity ENV/label contract"):
        verify.verify_service(root, "admin_service")
