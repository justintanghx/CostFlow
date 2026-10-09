"""Frozen build inputs and downstream metadata contracts; no Docker/CI calls."""
import hashlib
import json
import re
import shlex
import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_phase9_synthetic_api_rehearsal import ten_model  # noqa: F401

from scripts import phase9_synthetic_api_rehearsal as runtime
from scripts import ten_service_cloud_ci as controller

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def candidate_source(tmp_path):
    source = tmp_path / "source"
    for service in ("business_api", "admin_service", "ai_gateway"):
        directory = source / service
        directory.mkdir(parents=True)
        for name in controller.service_inputs.verified_inputs(ROOT / service)["source_files"]:
            shutil.copyfile(ROOT / service / name, directory / name)
    path = Path("docs/rehearsal/ten-service-runner-admission-20261005/image-metadata.json")
    (source / path).parent.mkdir(parents=True)
    shutil.copyfile(ROOT / path, source / path)
    return source


@pytest.mark.parametrize("mutation", ["ref", "repo", "floating", "config_bytes", "config_id", "platform", "platform_bytes", "missing_config"])
def test_execute_rejects_wrong_candidate_identity_before_any_docker(candidate_source, mutation):
    directory = candidate_source / "business_api"
    path = directory / "build-lock.json"
    lock = json.loads(path.read_bytes())
    binding = lock["base_image"]["platform_metadata"]["linux/amd64"]
    if mutation == "ref":
        dockerfile = directory / "Dockerfile"
        dockerfile.write_bytes(dockerfile.read_bytes().replace(lock["base_image"]["digest"].encode(), b"sha256:" + b"0" * 64, 1))
    elif mutation in {"repo", "floating"}:
        dockerfile = directory / "Dockerfile"
        raw = dockerfile.read_bytes()
        raw = raw.replace(b"FROM python:", b"FROM foreign:", 1) if mutation == "repo" else raw.replace(b"@" + lock["base_image"]["digest"].encode(), b"", 1)
        dockerfile.write_bytes(raw)
    elif mutation == "config_bytes":
        config = directory / binding["config_file"]
        config.write_bytes(config.read_bytes() + b"\n")
    elif mutation == "config_id":
        binding["config_digest"] = "sha256:" + "0" * 64
    elif mutation == "platform":
        binding["platform"]["architecture"] = "arm64"
    elif mutation == "platform_bytes":
        manifest = directory / binding["manifest_file"]
        manifest.write_bytes(manifest.read_bytes() + b"\n")
    elif mutation == "missing_config":
        (directory / binding["config_file"]).unlink()
    path.write_bytes((json.dumps(lock) + "\n").encode())
    owner = controller.Acquisition.__new__(controller.Acquisition)
    owner.source = candidate_source
    calls = []
    owner.docker = lambda *args, **kwargs: calls.append(args)
    with pytest.raises(controller.Blocked, match="^reviewed_base_identity_required$"):
        owner.execute()
    assert calls == []


@pytest.mark.parametrize("wrong_cache", [False, True])
def test_execute_selects_new_config_id_and_reaches_real_build_checks(monkeypatch, tmp_path, wrong_cache):
    """Actual execute/selection/pull/build code, with only external effects faked."""
    owner = controller.Acquisition.__new__(controller.Acquisition)
    owner.source, owner.private, owner.run_id = ROOT, tmp_path, "a" * 32
    owner.deadline, owner.observations, owner.pulls = time.monotonic() + 2000, {}, []
    owner.review = {"CF_SOURCE_SHA": "b" * 40, "CF_SOURCE_TREE": "c" * 40,
                    "CF_ZERO_SPEND_EVIDENCE_SHA256": "d" * 64, "CF_INCLUDED_MINUTES": "30"}
    owner.recovery = SimpleNamespace(memory_headroom=lambda: {"effective_available_bytes": 8 * controller.GIB})
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setattr(controller.shutil, "disk_usage", lambda _: SimpleNamespace(free=30 * controller.GIB))
    class Samples:
        def __init__(self, *args, **kwargs):
            self.values = []
        def begin(self):
            return self
        def end(self):
            pass
    monkeypatch.setattr(controller, "Samples", Samples)
    class ReachedRuntime(Exception):
        pass
    observations = []
    def observe(**kwargs):
        observations.append(kwargs)
        if len(observations) == 2:
            raise ReachedRuntime
        return {"observed_at": datetime.now(UTC).isoformat(), "root_available_bytes": 30 * controller.GIB}
    owner.rt = SimpleNamespace(TEN_LIMITS=runtime.TEN_LIMITS, TEN_PG_REF=runtime.TEN_PG_REF,
        TEN_PG_ID=runtime.TEN_PG_ID, TEN_VENDOR_IDS=runtime.TEN_VENDOR_IDS, smoke=runtime.smoke,
        ten_service_cpu_headroom=lambda **kwargs: {"hierarchy_complete": True, "effective_millicores": 16000},
        ten_service_observation=observe, ten_service_plan=lambda *args, **kwargs: {})
    owner.inventory = lambda: {"images": []}
    owner.journal = lambda: None
    owner.helpers = lambda: {}
    owner.command = lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=b"offline archive fixture")
    def file(path, raw):
        path.write_bytes(raw)
        return path
    owner.file = file
    def context(service, paths):
        directory = tmp_path / service
        directory.mkdir()
        if service != "business_api":
            (directory / service).mkdir()
        return directory
    owner.context = context
    expected = {row["immutable_ref"]: row["image_id"] for row in
                (controller.service_inputs.verified_inputs(ROOT / s) for s in ("business_api", "admin_service", "ai_gateway"))}
    inspected, calls = [], []
    def inspect(kind, target, absent=False):
        if kind == "container":
            return {"State": {"Running": False, "ExitCode": 0, "OOMKilled": False}}
        if target.startswith("python@"):
            inspected.append((target, expected[target]))
            return {"Id": "sha256:" + "0" * 64 if wrong_cache else expected[target]}
        if absent:
            return None if target.startswith("costflow-ten-") else {"Id": runtime.TEN_PG_ID} if target == runtime.TEN_PG_REF else {
                "Id": next("sha256:" + r["config_sha256"] for r in json.loads((ROOT / "docs/rehearsal/ten-service-runner-admission-20261005/image-metadata.json").read_bytes())["images"] if r["frozen_ref"] == target)}
        return {"Id": "sha256:" + "f" * 64, "Size": 200 * controller.MIB, "Config": {"Labels": {controller.LABEL: owner.run_id}}}
    owner.inspect = inspect
    def docker(*args, **kwargs):
        calls.append(args)
        return json.dumps({"Driver": "overlay2", "NCPU": 16}) if args[0] == "info" else ""
    owner.docker = docker
    owner.helper = lambda *args, **kwargs: ("0" * 64, '[["fastapi", "0.115.6"]]')
    owner.remove_helper = lambda *args: None
    if wrong_cache:
        with pytest.raises(controller.Blocked, match="^cached_image_identity_changed$"):
            owner.execute()
        assert not any(call[0] == "build" for call in calls)
    else:
        with pytest.raises(ReachedRuntime):
            owner.execute()
        assert dict(inspected) == expected
        assert len([call for call in calls if call[0] == "build"]) == 6
        for service in ("business_api", "admin_service", "ai_gateway"):
            recipe = (tmp_path / service / "Dockerfile.bound").read_text()
            identity = controller.service_inputs.verified_inputs(ROOT / service)
            assert next(line for line in recipe.splitlines() if line.startswith("FROM ")) == "FROM " + identity["immutable_ref"]
            assert "--require-hashes" in recipe


def candidate_recipe(service="business_api"):
    directory = ROOT / service
    lock = json.loads((directory / "build-lock.json").read_bytes())
    return ((directory / "Dockerfile").read_text(), "python@" + lock["base_image"]["digest"],
            lock, (directory / "base-image.manifest.json").read_bytes())


@pytest.mark.parametrize("service", ["business_api", "admin_service", "ai_gateway"])
def test_isolated_shipping_pip_parses_explicit_bounds_despite_environment(monkeypatch, service):
    from pip._internal.commands import create_command

    raw, base, lock, manifest = candidate_recipe(service)
    output = controller.recipe(raw, base, "a" * 32, base_lock=lock, base_manifest=manifest)
    install = next(line.strip()[3:] for line in output.splitlines()
                   if line.strip().startswith("&& python -m pip "))
    argv = shlex.split(install)
    assert argv[:5] == ["python", "-m", "pip", "--isolated", "install"]
    if service == "admin_service":
        index = next(line.split("=", 1)[1] for line in raw.splitlines()
                     if line.startswith("ARG PIP_INDEX_URL="))
        argv = [index if value == "${PIP_INDEX_URL}" else value for value in argv]
    monkeypatch.setenv("PIP_RETRIES", "37")
    monkeypatch.setenv("PIP_DEFAULT_TIMEOUT", "91")
    monkeypatch.setenv("PIP_DISABLE_PIP_VERSION_CHECK", "0")
    options, arguments = create_command("install", isolated=True).parse_args(argv[5:])
    assert arguments == [] and options.retries == 0 and options.timeout == 15
    assert options.disable_pip_version_check and options.require_hashes
    assert options.index_url == "https://pypi.org/simple"
    assert options.format_control.only_binary == {":all:"}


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


def test_historical_execute_base_selection_retains_old_identities(tmp_path):
    source = controller.SDK_UNUSED_SOURCE[0]
    for service in ("business_api", "admin_service", "ai_gateway"):
        directory = tmp_path / service
        directory.mkdir()
        raw = subprocess.check_output(["git", "-C", str(ROOT), "show", source + ":" + service + "/Dockerfile"], timeout=10)
        (directory / "Dockerfile").write_bytes(raw)
    metadata = json.loads(subprocess.check_output(["git", "-C", str(ROOT), "show", source +
        ":docs/rehearsal/ten-service-runner-admission-20261005/image-metadata.json"], timeout=10))
    owner = controller.Acquisition.__new__(controller.Acquisition)
    owner.source = tmp_path
    assert owner.python_bases(metadata) == {service: metadata["python_base_images"][0 if service == "business_api" else 1]
                                           for service in ("business_api", "admin_service", "ai_gateway")}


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
