"""Frozen build inputs and downstream metadata contracts; no Docker/CI calls."""
import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest
from test_phase9_synthetic_api_rehearsal import ten_model  # noqa: F401

from scripts import phase9_synthetic_api_rehearsal as runtime
from scripts import ten_service_cloud_ci as controller

ROOT = Path(__file__).resolve().parents[1]


def candidate_recipe(service="business_api"):
    directory = ROOT / service
    lock = json.loads((directory / "build-lock.json").read_bytes())
    return ((directory / "Dockerfile").read_text(), "python@" + lock["base_image"]["digest"],
            lock, (directory / "base-image.manifest.json").read_bytes())


@pytest.mark.parametrize("service", ["business_api", "admin_service", "ai_gateway"])
def test_current_digest_recipe_requires_and_preserves_official_binding(service):
    raw, base, lock, manifest = candidate_recipe(service)
    output = controller.recipe(raw, base, "a" * 32, base_lock=lock, base_manifest=manifest)
    first = next(line for line in output.splitlines() if line.startswith("FROM "))
    assert first == "FROM " + base
    assert output.endswith(raw.split("FROM python:", 1)[1].split("\n", 1)[1])
    assert "--require-hashes" in output and "com.costflow.source.commit=${COSTFLOW_SOURCE_COMMIT}" in output


@pytest.mark.parametrize("mutation", [
    "from_repo", "from_tag", "from_digest", "unreviewed_tag", "missing_lock", "missing_manifest",
    "manifest_drift", "lock_url", "lock_digest", "manifest_name", "override_base", "forged_manifest",
])
def test_digest_recipe_rejects_unreviewed_or_unbound_image(mutation):
    raw, base, lock, manifest = candidate_recipe()
    expected = lock["base_image"]["digest"]
    if mutation == "from_repo":
        raw = raw.replace("FROM python:", "FROM foreign:", 1)
    elif mutation == "from_tag":
        raw = raw.replace("FROM python:3.13-slim@", "FROM python:3.12-slim@", 1)
    elif mutation == "from_digest":
        raw = raw.replace(expected, "sha256:" + "0" * 64, 1)
    elif mutation == "unreviewed_tag":
        raw = raw.replace("FROM python:3.13-slim@", "FROM python:3.14-slim@", 1)
        lock["base_image"]["tag"] = "3.14-slim"
    elif mutation == "missing_lock":
        lock = None
    elif mutation == "missing_manifest":
        manifest = None
    elif mutation == "manifest_drift":
        manifest += b"\n"
    elif mutation == "lock_url":
        lock["base_image"]["url"] = "https://registry-1.docker.io/v2/library/foreign/manifests/3.13-slim"
    elif mutation == "lock_digest":
        lock["base_image"]["digest"] = "sha256:" + "0" * 64
    elif mutation == "manifest_name":
        lock["base_image"]["manifest_file"] = "../base-image.manifest.json"
    elif mutation == "override_base":
        base = "python@sha256:" + "0" * 64
    elif mutation == "forged_manifest":
        manifest = b'{"manifests": []}\n'
        forged = "sha256:" + hashlib.sha256(manifest).hexdigest()
        raw = raw.replace(expected, forged, 1)
        lock["base_image"]["digest"], base = forged, "python@" + forged
    with pytest.raises(controller.Blocked):
        controller.recipe(raw, base, "a" * 32, base_lock=lock, base_manifest=manifest)


@pytest.mark.parametrize("prefix,extra", [
    ("# syntax=docker/dockerfile:1\n", ""),
    ("", "FROM foreign:latest\n"),
    ("", "FR\\\nOM foreign:latest\n"),
])
def test_digest_recipe_retains_frontend_and_single_stage_checks(prefix, extra):
    raw, base, lock, manifest = candidate_recipe()
    with pytest.raises(controller.Blocked, match="reviewed_single_stage_recipe_required"):
        controller.recipe(prefix + raw + extra, base, "a" * 32, base_lock=lock, base_manifest=manifest)


@pytest.mark.parametrize("missing_manifest", [False, True])
def test_build_rejects_wrong_or_missing_binding_before_context_or_docker(tmp_path, missing_manifest):
    owner = controller.Acquisition.__new__(controller.Acquisition)
    owner.source, owner.run_id = ROOT, "a" * 32
    _, base, _, _ = candidate_recipe()
    if missing_manifest:
        owner.source = tmp_path
        directory = tmp_path / "business_api"
        directory.mkdir()
        (directory / "Dockerfile").write_bytes((ROOT / "business_api/Dockerfile").read_bytes())
    else:
        base = "python@sha256:" + "0" * 64
    calls = []
    owner.context = lambda *args: calls.append("context")
    owner.docker = lambda *args, **kwargs: calls.append("docker")
    with pytest.raises(controller.Blocked, match="reviewed_base_manifest"):
        owner.build("business_api", base, "b" * 64)
    assert calls == []


@pytest.mark.parametrize("service,base_index", [("business_api", 0), ("admin_service", 1), ("ai_gateway", 1)])
def test_every_frozen_shipping_recipe_preserves_tail_and_exact_image_binding(service, base_index):
    source = controller.SDK_UNUSED_SOURCE[0]
    raw = subprocess.check_output(["git", "-C", str(ROOT), "show", source + ":" + service + "/Dockerfile"], timeout=10).decode()
    metadata = json.loads(subprocess.check_output(["git", "-C", str(ROOT), "show", source +
        ":docs/rehearsal/ten-service-runner-admission-20261005/image-metadata.json"], timeout=10))
    base = metadata["python_base_images"][base_index]["immutable_ref"]
    result = controller.recipe(raw, base, "a" * 32)
    prefix, tail = raw.split("FROM python:", 1)
    tail = tail.split("\n", 1)[1]
    assert result.startswith(prefix + "FROM " + base + "\n") and result.endswith(tail)
    assert len(re.findall(r"(?im)^[ \t]*FROM(?:[ \t]|$)", result)) == 1
    assert "LABEL " + controller.LABEL + '=\"' + "a" * 32 + '\"\n' in result
    assert "PIP_ONLY_BINARY=:all:" in result and "PIP_EXTRA_INDEX_URL=\"\"" in result
    assert all(value not in result for value in ("trusted-host", "PIP_CERT", "--platform=", "FROM foreign"))
    if service != "ai_gateway":
        previous = (f"FROM {base}\nLABEL {controller.LABEL}=\"{'a' * 32}\"\n"
            "ENV PIP_INDEX_URL=https://pypi.org/simple PIP_EXTRA_INDEX_URL=\"\" "
            "PIP_ONLY_BINARY=:all: PIP_RETRIES=0 PIP_DEFAULT_TIMEOUT=15 PIP_DISABLE_PIP_VERSION_CHECK=1\n" + tail)
        assert result == previous  # Previously accepted shipping outputs stay byte-identical.
    cmd = json.loads(next(line[4:] for line in raw.splitlines() if line.startswith("CMD ")))
    assert cmd == runtime.TEN_COMMANDS[service]


@pytest.mark.parametrize("prefix", ["# ordinary comment\n", "\n\n# comment\n\n", "  # comment\r\n\r\n", "# 注释\n# FROM foreign:latest is only a comment\n"])
def test_ordinary_header_comments_and_blanks_are_preserved(prefix):
    tail = '\nCOPY . /app/\nCMD ["python", "app.py"]\n'
    output = controller.recipe(prefix + "FROM python:3.13-slim\n" + tail, "python@sha256:" + "1" * 64, "2" * 32)
    assert output.startswith(prefix + "FROM python@sha256:") and output.endswith(tail)


@pytest.mark.parametrize("raw", [
    "", "# only comment\n", "FROM python:3.13-slim", "FROM foreign:latest\n", "FROM python:3.13-slim AS app\n",
    "ARG BASE=python:3.13-slim\nFROM ${BASE}\n", "ENV BEFORE=yes\nFROM python:3.13-slim\n",
    "# syntax=docker/dockerfile:1\nFROM python:3.13-slim\n",
    "# escape=`\nFROM python:3.13-slim\n", "# Check=skip=all\nFROM python:3.13-slim\n",
    "FROM python:3.13-slim\nFROM foreign:latest\n", "FROM python:3.13-slim\nfrom foreign:latest\n",
    "FROM python:3.13-slim\n  FrOm foreign:latest\n", "FROM python:3.13-slim\nFROM\tforeign:latest\n",
])
def test_unreviewed_frontend_or_multistage_recipe_still_refuses(raw):
    with pytest.raises(controller.Blocked, match="^reviewed_single_stage_recipe_required$"):
        controller.recipe(raw, "python@sha256:" + "1" * 64, "2" * 32)


@pytest.mark.parametrize("base", [
    "python:latest", "foreign@sha256:" + "1" * 64, "python@sha256:" + "A" * 64,
    "python@sha256:" + "1" * 63, "python@sha256:" + "1" * 65,
    "python@sha256:" + "1" * 64 + "\nFROM foreign:latest\n",
    "python@sha256:" + "1" * 64 + " AS other", "python@sha256:" + "1" * 64 + " ",
])
def test_recipe_base_requires_literal_immutable_python_digest(base):
    with pytest.raises(controller.Blocked, match="^reviewed_single_stage_recipe_required$"):
        controller.recipe('FROM python:3.13-slim\nCMD ["python"]\n', base, "2" * 32)


@pytest.mark.parametrize("extra", [
    "FR\\\nOM foreign:latest\n", "FR\\ \t\r\nOM foreign:latest\r\n",
    "FR\\\n# continuation comment\n\nOm foreign:latest\n",
    "\vFROM foreign:latest\n", "FROM\vforeign:latest\n",
])
def test_extra_from_continuation_and_special_whitespace_refuse(extra):
    with pytest.raises(controller.Blocked, match="^reviewed_single_stage_recipe_required$"):
        controller.recipe('FROM python:3.13-slim\nCMD ["python"]\n' + extra, "python@sha256:" + "1" * 64, "2" * 32)


def test_all_frozen_build_results_form_exact_downstream_ten_image_and_argv_contract(ten_model):  # noqa: F811
    from copy import deepcopy

    source, tree = controller.SDK_UNUSED_SOURCE
    metadata = json.loads((ROOT / "docs/rehearsal/ten-service-runner-admission-20261005/image-metadata.json").read_bytes())
    assert {row["service"]: "sha256:" + row["config_sha256"] for row in metadata["images"]} == runtime.TEN_VENDOR_IDS
    assert len(metadata["python_base_images"]) == 2 and all(not row["declared_volumes"] for row in metadata["images"])
    admission = deepcopy(ten_model.admission)
    # The model checks metadata shape/binding; it cannot qualify real builds or runtime.
    for service, base_index in (("business_api", 0), ("admin_service", 1), ("ai_gateway", 1)):
        raw = subprocess.check_output(["git", "-C", str(ROOT), "show", source + ":" + service + "/Dockerfile"], timeout=10).decode()
        bound = controller.recipe(raw, metadata["python_base_images"][base_index]["immutable_ref"], admission["run_id"])
        image = admission["images"][service]
        image["build_recipe_sha256"] = hashlib.sha256(bound.encode()).hexdigest()
        # Actual build() emits all five source/dependency/recipe labels in its identity layer.
        for key in ("source_commit", "source_tree", "source_archive_sha256", "build_recipe_sha256", "dependency_inventory_sha256"):
            width = 40 if key in {"source_commit", "source_tree"} else 64
            assert re.fullmatch(r"[0-9a-f]{" + str(width) + "}", image[key])
        assert "VOLUME " not in raw and "ENTRYPOINT " not in raw
    for service in ("projection_job_executor", "diagnostics_retention"):
        admission["images"][service] = dict(admission["images"]["business_api"])
    result = runtime.ten_service_plan(admission, expected_commit=ten_model.commit, expected_tree=ten_model.tree, now=ten_model.now)
    assert set(result["images"]) == set(runtime.TEN_LIMITS) and len(result["images"]) == 10
    assert result["images"]["business_api"] == result["images"]["projection_job_executor"] == result["images"]["diagnostics_retention"]
    assert result["shipping_argv"]["ai_gateway"][-2:] == ["--workers", "2"]
    assert result["shipping_argv"]["diagnostics_retention"][-2:] == ["--target", "staging"]
    assert result["execution_performed"] is False and result["ten_service_qualified"] is False
    assert tree == subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", source + "^{tree}"], timeout=10).decode().strip()
