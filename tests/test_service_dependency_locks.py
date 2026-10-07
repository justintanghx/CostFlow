"""Bounded service-lock contracts; no installation, Docker or network calls."""
import hashlib
import json
import re
from pathlib import Path

import pytest
from packaging.markers import default_environment
from packaging.requirements import Requirement

from scripts import server_rebuild_reference, ten_service_cloud_ci

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ("admin_service", "ai_gateway")


def verify(service, files):
    meta = json.loads((ROOT / service / "requirements.lock.json").read_text())
    for name, digest in meta["sha256"].items():
        assert hashlib.sha256(files[name]).hexdigest() == digest
    logical = files["requirements.lock"].decode().replace("\\\n", " ")
    packages = {}
    for line in logical.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        requirement, *hashes = line.split(" --hash=")
        req = Requirement(requirement.strip())
        pins = list(req.specifier)
        assert len(pins) == 1 and pins[0].operator == "==" and "*" not in pins[0].version
        assert hashes and all(re.fullmatch(r"sha256:[0-9a-f]{64}", h.strip()) for h in hashes)
        packages[req.name.lower().replace("_", "-")] = pins[0].version
    assert packages == meta["packages"]
    for line in files["requirements.txt"].decode().splitlines():
        if line.strip() and not line.startswith("#"):
            req = Requirement(line)
            assert req.specifier.contains(packages[req.name.lower().replace("_", "-")])
    assert meta["target"] == {"os": "linux", "architecture": "amd64", "implementation": "CPython", "python": "3.12.15"}


@pytest.mark.parametrize("service", SERVICES)
def test_service_lock_inputs_versions_hashes_and_target(service):
    verify(service, {n: (ROOT / service / n).read_bytes() for n in
                     ("requirements.txt", "requirements.constraints", "requirements.lock")})


@pytest.mark.parametrize("service", SERVICES)
@pytest.mark.parametrize("mutation", ("input", "constraint", "version", "hash"))
def test_service_lock_refuses_mutated_binding(service, mutation):
    files = {n: (ROOT / service / n).read_bytes() for n in
             ("requirements.txt", "requirements.constraints", "requirements.lock")}
    if mutation == "input":
        files["requirements.txt"] += b"unexpected==1.0\n"
    elif mutation == "constraint":
        files["requirements.constraints"] += b"unexpected==1.0\n"
    elif mutation == "version":
        files["requirements.lock"] = re.sub(rb"fastapi==[0-9.]+", b"fastapi==0.116.0", files["requirements.lock"], count=1)
    else:
        files["requirements.lock"] = re.sub(rb"--hash=sha256:[0-9a-f]{64}", b"--hash=sha256:" + b"0" * 64, files["requirements.lock"], count=1)
    with pytest.raises(AssertionError):
        verify(service, files)


@pytest.mark.parametrize("service", SERVICES)
def test_actual_docker_recipe_consumes_hash_lock_and_preserves_entry(service):
    raw = (ROOT / service / "Dockerfile").read_text()
    assert "FROM python:3.12-slim\n" in raw
    assert "COPY requirements.txt requirements.lock .\n" in raw
    assert "RUN python -m pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.lock\n" in raw
    result = ten_service_cloud_ci.recipe(raw, "python@sha256:" + "1" * 64, "a" * 32)
    assert result.endswith(raw.split("FROM python:3.12-slim\n", 1)[1])
    assert "COPY app.py ." in raw if service == "admin_service" else "COPY . /app/ai_gateway/" in raw
    assert '"app:app"' in raw if service == "admin_service" else '"ai_gateway.app:app"' in raw


@pytest.mark.parametrize("service", SERVICES)
def test_extras_and_markers_keep_linux_uvloop_and_conditional_windows_packages(service):
    text = (ROOT / service / "requirements.lock").read_text()
    assert re.search(r"^uvloop==", text, re.M)
    assert re.search(r"^colorama==0.4.6 ; sys_platform == 'win32'", text, re.M)
    env = {**default_environment(), "sys_platform": "linux", "platform_machine": "x86_64",
           "python_version": "3.12", "python_full_version": "3.12.15"}
    colorama = Requirement(next(line.rstrip(" \\") for line in text.splitlines() if line.startswith("colorama==")))
    assert not colorama.marker.evaluate(env)


@pytest.mark.parametrize("service", SERVICES)
def test_historical_runtime_reference_is_not_refreshed_for_changed_dockerfile(service):
    reference = json.loads((ROOT / "deployment/server-reference/runtime.reference.json").read_text())
    def rows(value):
        if isinstance(value, dict):
            if value.get("path") == service + "/Dockerfile":
                yield value
            for v in value.values():
                yield from rows(v)
        elif isinstance(value, list):
            for v in value:
                yield from rows(v)
    bound = list(rows(reference))
    assert len(bound) == 1
    with pytest.raises(server_rebuild_reference.ReferenceError, match="^artifact_changed$"):
        server_rebuild_reference.checked_artifact(bound[0], ROOT)
