"""Offline contracts and four real Linux Uvicorn processes; no Docker/PG calls."""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from scripts import ci_postgres_partition, cloud_dev
from scripts import service_component_validation as component

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def docker_json():
    return json.loads((ROOT / "tests/fixtures/service_component_docker_json.json").read_bytes())


def test_docker_json_capacity_uses_live_field_spelling_and_exact_disk_floor(docker_json, monkeypatch):
    directories = []
    def disk_usage(directory):
        directories.append(directory)
        return SimpleNamespace(free=8 * 1024**3)
    monkeypatch.setattr(component.shutil, "disk_usage", disk_usage)
    capacity = component.check_docker_capacity(docker_json["info"])
    assert capacity["memory_limit_available"] is True and capacity["cpu_cfs_quota_available"] is True
    assert capacity["free_disk_bytes"] == capacity["minimum_free_disk_bytes"] == 8 * 1024**3
    assert directories == [docker_json["info"]["DockerRootDir"]]


@pytest.mark.parametrize("field", ["MemoryLimit", "CpuCfsQuota"])
@pytest.mark.parametrize("fault", ["missing", "false", "null", "integer", "string"])
def test_docker_json_capacity_requires_explicit_boolean_capabilities(docker_json, monkeypatch, field, fault):
    info = docker_json["info"]
    if fault == "missing":
        info.pop(field)
    else:
        info[field] = {"false": False, "null": None, "integer": 1, "string": "true"}[fault]
    def forbidden(*args):
        pytest.fail("disk admission reached without resource capabilities")
    monkeypatch.setattr(component.shutil, "disk_usage", forbidden)
    with pytest.raises(component.ComponentBlocked, match="^docker_platform_or_limits$"):
        component.check_docker_capacity(info)


def test_docker_json_old_cpu_alias_cannot_supply_missing_capability(docker_json):
    info = docker_json["info"]
    info["CPUCfsQuota"] = info.pop("CpuCfsQuota")
    with pytest.raises(component.ComponentBlocked, match="^docker_platform_or_limits$"):
        component.check_docker_capacity(info)


@pytest.mark.parametrize("info", [None, [], {}, {"OSType": "windows"}, {"Architecture": "arm64"}])
def test_docker_json_capacity_rejects_wrong_platform_or_info_schema(docker_json, info):
    if isinstance(info, dict) and info:
        info = {**docker_json["info"], **info}
    with pytest.raises(component.ComponentBlocked, match="^docker_platform_or_limits$"):
        component.check_docker_capacity(info)


@pytest.mark.parametrize("root", [None, 0, "", "relative/docker"])
def test_docker_json_capacity_rejects_unreadable_root_schema(docker_json, root):
    info = docker_json["info"]
    info["DockerRootDir"] = root
    with pytest.raises(component.ComponentBlocked, match="^docker_root_directory_schema$"):
        component.check_docker_capacity(info)


@pytest.mark.parametrize("fault,code", [("below_floor", "docker_disk_headroom"),
    ("read_error", "docker_disk_readback_failed")])
def test_docker_json_capacity_rejects_short_or_unavailable_disk(docker_json, monkeypatch, fault, code):
    def disk_usage(directory):
        if fault == "read_error":
            raise PermissionError("controlled unavailable filesystem")
        return SimpleNamespace(free=8 * 1024**3 - 1)
    monkeypatch.setattr(component.shutil, "disk_usage", disk_usage)
    with pytest.raises(component.ComponentBlocked, match="^" + code + "$"):
        component.check_docker_capacity(docker_json["info"])


def test_docker_json_real_inspect_fields_and_historical_isolation_rejection(docker_json):
    from scripts import service_build_inputs

    for service in component.SERVICES:
        image = docker_json["images"][service]
        assert image["Id"] == service_build_inputs.verified_inputs(ROOT / service)["image_id"]
        assert image["Os"] == "linux" and image["Architecture"] == "amd64"
        previous = docker_json["cached_component_images"][service]
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", previous["Id"]) and isinstance(previous["Size"], int)
        labels = previous["Config"]["Labels"]
        assert all(isinstance(labels[component.SOURCE_LABEL + key], str)
                   for key in ("commit", "tree", "archive-sha256"))
        # These real cached images predate this validator and cannot satisfy its label binding.
        assert component.COMPONENT_LABEL + "derived-recipe-sha256" not in labels
    container = docker_json["container"]
    assert re.fullmatch(r"[0-9a-f]{64}", container["Id"]) and container["Name"].startswith("/")
    assert isinstance(container["Image"], str) and isinstance(container["Config"]["Labels"], dict)
    assert all(value.endswith("=<redacted>") for value in container["Config"]["Env"])
    assert isinstance(container["Mounts"], list) and isinstance(container["NetworkSettings"]["Ports"], dict)
    assert container["State"] == {"Running": False, "ExitCode": 0, "OOMKilled": False}
    host = container["HostConfig"]
    assert all(isinstance(host[key], int) for key in ("Memory", "MemorySwap", "NanoCpus", "PidsLimit"))
    assert host["NetworkMode"] == "none" and host["CapDrop"] == ["ALL"]
    assert host["SecurityOpt"] == ["no-new-privileges"] and host["PortBindings"] == {}
    assert host["ReadonlyRootfs"] is False and host["LogConfig"]["Type"] == "json-file"
    with pytest.raises(component.ComponentBlocked, match="^runtime_resource_isolation$"):
        component.check_runtime_isolation(container, container["Image"], 192, 0.1, [])
    mount = docker_json["bind_mount"]
    assert mount["Type"] == "bind" and mount["RW"] is False
    assert mount["Source"].startswith("/<redacted>/") and mount["Destination"].startswith("/opt/")
    assert docker_json["provenance"]["execute_version_fields_consumed"] == []
    assert all(isinstance(docker_json["version"][side][key], str)
               for side in ("Client", "Server") for key in ("Version", "ApiVersion", "Os", "Arch"))


def arguments(**changes):
    values = dict(expected_commit="a" * 40, expected_tree="b" * 40, execute=False, output=None,
        build_proxy_config=None, trust_existing_proxy_ca=False, ca_file=None, ca_sha256=None,
        ca_der_sha256=None, ca_authorization=None)
    values.update(changes)
    return SimpleNamespace(**values)


def test_ai_input_plan_and_public_cli_have_no_mutations(monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("AI input plan attempted a process or network operation")
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    report = component.plan(arguments(mode="ai-inputs"), ROOT)
    assert [s["service"] for s in report["services"]] == ["ai_gateway"]
    assert report["services"][0]["checks"] == ["active_pins", "pip_check", "import"]
    assert report["postgres_input"]["reference"].endswith(
        "@sha256:2c0d947901cfeaee8121e4f2f60fc55a4d1d6835708a21c9c70fec8eaf3f3dcb")
    assert report["postgres_input"]["image_id"] == "sha256:f5d14bcd5e0c590ecdb08b07284fb9470d3b94df5ee55da61964c3e88068fd1d"
    assert report["plan_network_calls"] == 0 and not report["database_started"] and not report["ai_lifespan_started"]
    assert not any(report["qualification"].values())
    monkeypatch.setattr(sys, "argv", ["cloud_dev.py", "verify-components", "--mode", "ai-inputs",
        "--expected-commit", "a" * 40, "--expected-tree", "b" * 40])
    assert cloud_dev.main() == 0
    assert json.loads(capsys.readouterr().out) == report


@pytest.mark.parametrize("field,value", [("digest", "sha256:" + "0" * 64),
    ("local_image_id", "sha256:" + "0" * 64), ("observed_server_version_num", 160000)])
def test_ai_input_plan_refuses_fixed_postgres_manifest_drift(monkeypatch, field, value):
    from scripts import ai_database_validation as database

    path = ROOT / database.MANIFEST
    manifest = json.loads(path.read_bytes())
    manifest["images"]["postgres"][field] = value
    original = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda p: json.dumps(manifest).encode() if p == path else original(p))
    with pytest.raises(component.ComponentBlocked, match="postgres_reviewed_manifest_drift"):
        component.plan(arguments(mode="ai-inputs"), ROOT)


@pytest.mark.parametrize("switch", ["trust_existing_proxy_ca", "execute"])
def test_ai_input_plan_retains_ca_and_fresh_output_requirements(switch):
    with pytest.raises(component.ComponentBlocked, match=("ca_current_task_authorization_and_fingerprints_required"
            if switch == "trust_existing_proxy_ca" else "execute_fresh_output_required")):
        component.plan(arguments(mode="ai-inputs", **{switch: True}), ROOT)


def test_ai_input_container_payload_emits_actual_limit_readback(monkeypatch, tmp_path, capsys):
    expected = tmp_path / "expected.json"
    expected.write_text(json.dumps({"pins": {"fixture": "1"}, "stock_ca_sha256": component.sha256(b"stock"),
                                   "observe_runtime_limits": True}))
    monkeypatch.setattr(component.importlib.metadata, "distributions",
        lambda: [SimpleNamespace(metadata={"Name": "fixture"}, version="1")])
    original_bytes, original_text = Path.read_bytes, Path.read_text
    monkeypatch.setattr(Path, "read_bytes", lambda p: b"stock" if str(p) == "/etc/ssl/certs/ca-certificates.crt" else original_bytes(p))
    values = {"memory.max": "402653184", "memory.swap.max": "0", "cpu.max": "20000 100000"}
    monkeypatch.setattr(Path, "read_text", lambda p: values[p.name] if p.parent == Path("/sys/fs/cgroup") else original_text(p))
    monkeypatch.setattr(Path, "glob", lambda *args: [])
    monkeypatch.setattr(component, "import_component_app", lambda service, root: None)
    component.container_check("ai_gateway", expected)
    row = json.loads(capsys.readouterr().out)
    from scripts import ai_database_validation as database

    assert database.check_runtime_limits(row["runtime_limits"], postgres=False, inputs_only=True)["cpu_quota_us"] == 20000


@pytest.mark.parametrize("exit_code,stderr,absent,missing", [
    (1, "Error response from daemon: No such image: exact", True, True),
    (1, "Error: No such image: exact", True, True),
    (1, "Error: No such object: exact", True, True),
    (1, "Error response from daemon: No such image: other", True, False),
    (1, "permission denied", True, False),
    (2, "Error: No such image: exact", True, False),
    (1, "Error: No such image: exact", False, False),
])
def test_ai_input_missing_image_requires_exact_classification(monkeypatch, tmp_path, exit_code, stderr, absent, missing):
    from scripts import phase7s_pytest_lanes

    def captured(argv, repo, **kwargs):
        assert kwargs["capture_limit"] == 2 * 1024**2
        assert kwargs["deadline"] <= component.time.monotonic() + 30
        if argv[-3:] == ["image", "inspect", "exact"]:
            return subprocess.CompletedProcess(argv, exit_code, "[]\n", stderr)
        pytest.fail("unexpected Docker operation")
    monkeypatch.setattr(phase7s_pytest_lanes, "_run_progress_captured", captured)
    run = component.ComponentRun(ROOT, tmp_path, component.time.monotonic() + 180)
    try:
        run.prepare({})
        if missing:
            assert run.inspect("image", "exact", absent=absent) is None
        else:
            with pytest.raises(component.ComponentBlocked, match="docker_command_failed"):
                run.inspect("image", "exact", absent=absent)
    finally:
        assert run.cleanup(discover_builds=False)["complete"] is True


@pytest.fixture
def ca(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "controlled-component-fixture")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(1).not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(key, hashes.SHA256()))
    pem = certificate.public_bytes(serialization.Encoding.PEM)
    path = tmp_path / "public-fixture.pem"
    path.write_bytes(pem)
    return arguments(trust_existing_proxy_ca=True, ca_file=path, ca_sha256=hashlib.sha256(pem).hexdigest(),
        ca_der_sha256=hashlib.sha256(certificate.public_bytes(serialization.Encoding.DER)).hexdigest(),
        ca_authorization="current-task:offline-fixture:Explicit approval of this synthetic public fixture")


def test_default_plan_has_no_process_socket_or_trust_expansion(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("plan attempted an external operation")
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    report = component.plan(arguments(), ROOT)
    assert report["status"] == "planned" and report["plan_network_calls"] == 0
    assert "network_calls" not in report
    assert report["ca"] == {"additional_ca_count": 0}
    assert report["runtime_client_config"] == "empty" and report["runtime_network"] == "none"
    assert [row["service"] for row in report["services"]] == list(component.SERVICES)
    assert report["services"][-1]["checks"] == ["active_pins", "pip_check", "import"]
    assert report["source"]["verified"] is False
    assert not any(report["qualification"].values())


@pytest.mark.parametrize("field,value,code", [
    ("expected_commit", "HEAD", "source_pin_format"),
    ("expected_tree", "latest", "source_pin_format"),
    ("execute", True, "execute_fresh_output_required"),
    ("ca_authorization", "historical authorization", "ca_explicit_switch_required"),
    ("trust_existing_proxy_ca", True, "ca_current_task_authorization_and_fingerprints_required"),
])
def test_plan_rejects_ambiguous_source_or_authority(field, value, code):
    with pytest.raises(component.ComponentBlocked, match=code):
        component.plan(arguments(**{field: value}), ROOT)


def test_ai_input_reuses_approved_single_ca_recipe_without_new_trust(ca):
    ca.mode = "ai-inputs"
    report = component.plan(ca, ROOT)
    approved = component.approved_ca(ca, ROOT)
    recipe = component.derived_recipe(ROOT, "ai_gateway", "f" * 32, approved)
    assert report["ca"]["additional_ca_count"] == 1 and len(report["services"]) == 1
    assert b'--isolated install --cert "$cf_bundle"' in recipe and b"https://pypi.org/simple" in recipe
    assert b"trap 'rm -f" in recipe and b"--require-hashes" in recipe
    assert b"update-ca-certificates" not in recipe and b"--trusted-host" not in recipe


@pytest.mark.parametrize("state,uncertain", [("finished", False), ("timed_out", True), ("capture_limit", True)])
def test_ai_input_managed_build_uncertainty_preserves_cleanup_gate(monkeypatch, tmp_path, state, uncertain):
    from scripts import phase7s_pytest_lanes

    def captured(argv, repo, **kwargs):
        assert kwargs["capture_limit"] == 2 * 1024**2 and kwargs["env"]["DOCKER_BUILDKIT"] == "0"
        result = subprocess.CompletedProcess(argv, 1, "", "controlled failure")
        result.execution = {"state": state}
        return result
    monkeypatch.setattr(phase7s_pytest_lanes, "_run_progress_captured", captured)
    run = component.ComponentRun(ROOT, tmp_path, component.time.monotonic() + 1200)
    run.prepare({})
    assert run.command(["docker", "build", "--quiet", "controlled"], timeout=180).returncode == 1
    cleanup = run.cleanup(discover_builds=False)
    assert run.build_completion_unverified is uncertain and cleanup["complete"] is not uncertain
    assert not run.private.exists()


def test_ca_is_one_bound_external_public_root_and_note_is_not_saved(ca):
    approved = component.approved_ca(ca, ROOT)
    assert approved["additional_ca_count"] == 1
    assert approved["pem"] == ca.ca_file.read_bytes()
    report = component.plan(ca, ROOT)
    assert "pem" not in report["ca"]
    assert ca.ca_authorization not in json.dumps(report)
    assert ca.ca_file.read_text() not in json.dumps(report)


@pytest.mark.parametrize("change,code", [
    ({"trust_existing_proxy_ca": False}, "ca_explicit_switch_required"),
    ({"ca_sha256": "0" * 64}, "ca_pem_fingerprint_mismatch"),
    ({"ca_der_sha256": "0" * 64}, "ca_der_fingerprint_mismatch"),
    ({"ca_authorization": "Approved by a previous task"}, "ca_current_task_authorization_description_required"),
    ({"ca_authorization": "yes"}, "ca_current_task_authorization_description_required"),
    ({"ca_sha256": "latest"}, "ca_fingerprint_format"),
])
def test_ca_rejects_old_boolean_or_mismatched_authority(ca, change, code):
    for key, value in change.items():
        setattr(ca, key, value)
    with pytest.raises(component.ComponentBlocked, match=code):
        component.approved_ca(ca, ROOT)


@pytest.mark.parametrize("suffix", [b"-----BEGIN PRIVATE KEY-----\nfixture", b"\nSECOND ROOT\n"])
def test_ca_rejects_private_or_extra_certificate_material(ca, suffix):
    ca.ca_file.write_bytes(ca.ca_file.read_bytes() + suffix)
    ca.ca_sha256 = hashlib.sha256(ca.ca_file.read_bytes()).hexdigest()
    with pytest.raises(component.ComponentBlocked, match="ca_single_public_certificate_required"):
        component.approved_ca(ca, ROOT)


def test_external_inputs_refuse_symlink_repository_and_size(tmp_path):
    original = tmp_path / "input"
    original.write_bytes(b"fixture")
    link = tmp_path / "link"
    link.symlink_to(original)
    for path, maximum, code in ((link, 10, "external_input_path"), (ROOT / "AGENTS.md", 20000, "external_input_path"),
                                (original, 2, "external_input_size")):
        with pytest.raises(component.ComponentBlocked, match=code):
            component.external_bytes(path, ROOT, maximum)


def test_proxy_transfer_discards_auth_and_preserves_only_existing_default(tmp_path):
    path = tmp_path / "docker.json"
    default = {"httpProxy": "http://fixture.invalid:8080", "httpsProxy": "http://fixture.invalid:8080",
               "noProxy": "localhost,127.0.0.1"}
    path.write_text(json.dumps({"proxies": {"default": default}, "auths": {"unrelated": "private-fixture"}}))
    result = component.build_proxy_config(path, ROOT)
    assert result == {"proxies": {"default": default}}
    assert "private-fixture" not in json.dumps(result)


@pytest.mark.parametrize("default", [
    {"httpProxy": "http://username:password@fixture.invalid"}, {"httpsProxy": "http://fixture.invalid/?token=value"},
    {"httpProxy": "socks5://fixture.invalid"}, {"allProxy": "http://fixture.invalid"},
    {"httpProxy": "http://fixture.invalid\nBAD=value"}, {"noProxy": "username:password@fixture.invalid"}, {},
])
def test_proxy_refuses_credentials_or_new_scope(tmp_path, default):
    path = tmp_path / "docker.json"
    path.write_text(json.dumps({"proxies": {"default": default}}))
    with pytest.raises(component.ComponentBlocked, match="proxy_"):
        component.build_proxy_config(path, ROOT)


@pytest.mark.parametrize("service", component.SERVICES)
def test_derived_recipe_keeps_hashes_pins_and_ephemeral_cert(ca, service):
    original = (ROOT / service / "Dockerfile").read_bytes()
    default = component.derived_recipe(ROOT, service, "c" * 32, None).decode()
    trusted = component.derived_recipe(ROOT, service, "c" * 32, component.approved_ca(ca, ROOT)).decode()
    assert "--cert" not in default and "costflow-build-ca" not in default
    for retained in ("--require-hashes", "--only-binary=:all:", "--isolated install", "-r requirements.lock",
                     "--retries 0", "--timeout 15", "https://pypi.org/simple"):
        assert retained in trusted
    assert '--cert "$cf_bundle"' in trusted and "trap 'rm -f" in trusted
    assert "update-ca-certificates" not in trusted and "PIP_CERT=" not in trusted
    assert "${PIP_INDEX_URL}" not in trusted
    assert "release-qualified=\"false\"" in trusted
    assert (ROOT / service / "Dockerfile").read_bytes() == original


def test_execute_prerequisites_refuse_root_or_missing_docker_without_mutation(monkeypatch, tmp_path):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    args = arguments(execute=True, output=tmp_path / "not-created")
    with pytest.raises(component.ComponentBlocked, match="ordinary_linux_user_required"):
        component.execute(args, ROOT, {})
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(component.shutil, "which", lambda *a, **k: None)
    with pytest.raises(component.ComponentBlocked, match="docker_missing"):
        component.execute(args, ROOT, {})
    assert not args.output.exists()


def test_existing_managed_runner_private_clients_and_cleanup_are_reused(monkeypatch, tmp_path):
    from scripts import phase7s_pytest_lanes

    calls = []
    def captured(argv, repo, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(phase7s_pytest_lanes, "_run_progress_captured", captured)
    run = component.ComponentRun(ROOT, tmp_path, component.time.monotonic() + 1200)
    private = run.private
    try:
        run.prepare({"proxies": {"default": {"httpsProxy": "http://fixture.invalid:8080"}}})
        assert json.loads((run.runtime_config / "config.json").read_bytes()) == {}
        assert (run.build_config / "config.json").stat().st_mode & 0o777 == 0o600
        run.command(["docker", "build", "--quiet", "fixture"], timeout=180)
        argv, kwargs = calls[-1]
        assert argv[1:3] == ["--config", str(run.build_config)]
        assert kwargs["env"]["DOCKER_BUILDKIT"] == "0"
        assert "httpsProxy" not in kwargs["env"] and "HTTP_PROXY" not in kwargs["env"]
        assert kwargs["capture_limit"] == 2 * 1024**2
        run.command(["docker", "info"])
        assert calls[-1][0][2] == str(run.runtime_config)
        assert "DOCKER_BUILDKIT" not in calls[-1][1]["env"]
        assert run.cleanup()["complete"] is True
        assert not private.exists()
    finally:
        if private.exists():
            run.cleanup()


def test_cleanup_failure_keeps_foreign_file_and_fails_gate(monkeypatch, tmp_path):
    from scripts import phase7s_pytest_lanes

    monkeypatch.setattr(phase7s_pytest_lanes, "_run_progress_captured",
        lambda argv, repo, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    run = component.ComponentRun(ROOT, tmp_path, component.time.monotonic() + 1200)
    run.prepare({})
    foreign = run.private / "caller-owned-fixture"
    foreign.write_text("must be retained")
    result = run.cleanup()
    assert not result["complete"] and "private_root_cleanup_failed" in result["errors"]
    assert foreign.read_text() == "must be retained"
    foreign.unlink()  # Explicit test-fixture ownership, after asserting preservation.
    run.private.rmdir()


def isolation_info(image="sha256:" + "d" * 64):
    return {"Image": image, "HostConfig": {"NetworkMode": "none", "Memory": 192 * 1024**2,
        "MemorySwap": 192 * 1024**2, "NanoCpus": 100000000, "PidsLimit": 64, "ReadonlyRootfs": True,
        "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges"], "LogConfig": {"Type": "none"}, "PortBindings": {}},
        "Config": {"Env": ["PATH=/usr/bin"]}, "Mounts": [{"Source": "/fixture/expected.json",
            "Destination": "/opt/expected.json", "Type": "bind", "RW": False}]}


@pytest.mark.parametrize("field,value", [("NetworkMode", "bridge"), ("Memory", 0), ("MemorySwap", -1),
    ("NanoCpus", 0), ("PidsLimit", 0), ("ReadonlyRootfs", False), ("CapDrop", []), ("SecurityOpt", []),
    ("PortBindings", {"8080/tcp": [{"HostPort": "8080"}]})])
def test_runtime_readback_rejects_ignored_isolation(field, value):
    info = isolation_info()
    mounts = [("/fixture/expected.json", "/opt/expected.json")]
    component.check_runtime_isolation(info, info["Image"], 192, 0.1, mounts)
    info["HostConfig"][field] = value
    with pytest.raises(component.ComponentBlocked, match="runtime_resource_isolation"):
        component.check_runtime_isolation(info, info["Image"], 192, 0.1, mounts)


def test_runtime_readback_rejects_proxy_or_writable_extra_mount():
    info = isolation_info()
    info["Config"]["Env"].append("HTTP_PROXY=http://fixture.invalid")
    with pytest.raises(component.ComponentBlocked, match="runtime_proxy_refused"):
        component.check_runtime_isolation(info, info["Image"], 192, 0.1, [("/fixture/expected.json", "/opt/expected.json")])
    info["Config"]["Env"] = []
    info["Mounts"][0]["RW"] = True
    with pytest.raises(component.ComponentBlocked, match="runtime_mount_isolation"):
        component.check_runtime_isolation(info, info["Image"], 192, 0.1, [("/fixture/expected.json", "/opt/expected.json")])


@pytest.mark.parametrize("mode,cached_pg,failure", [
    (mode, cached, failure) for mode, cached in
    (("three-components", False), ("ai-inputs", False), ("ai-inputs", True))
    for failure in ("none", "runtime", "cleanup", "source_changed")
] + [("ai-inputs", False, failure) for failure in
     ("pull_failure", "pull_cancelled", "pg_identity", "effective_limits", "alias_collision", "image_binding")]
  + [("ai-inputs", True, "cached_architecture")])
def test_mocked_execute_stops_on_failure_and_never_promotes_cleanup_or_source_failure(monkeypatch, tmp_path, failure, mode, cached_pg):
    """Wire real checks/receipts through a daemon substitute; no Docker calls."""
    from scripts import ai_database_validation as database
    from scripts import service_build_inputs

    source_checks, commands = [], []
    original_signal_handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    def check_source(commit, tree):
        source_checks.append((commit, tree))
        if failure == "source_changed" and len(source_checks) > 1:
            raise RuntimeError("controlled source change")
        return {"commit": commit, "tree": tree}
    monkeypatch.setattr(cloud_dev, "check_source", check_source)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(Path, "is_socket", lambda _: True)
    monkeypatch.setattr(os, "access", lambda *a: True)
    monkeypatch.setattr(component.shutil, "which", lambda *a, **k: "/fixture/docker")
    monkeypatch.setattr(component.shutil, "disk_usage", lambda _: SimpleNamespace(free=16 * 1024**3))
    monkeypatch.setattr(database, "cpu_diagnostics", lambda info: {"capacity": "unknown", "admission_gate": False,
        "visible_controls": [{"cpu.max": "10000 100000", "cpuset.cpus.effective": "0"}]})
    class DaemonSubstitute:
        def __init__(self, root, output, deadline):
            self.private = tmp_path / "mock-private"
            self.private.mkdir()
            self.files, self.dirs = [], [self.private]
            self.owner = SimpleNamespace(containers=[])
            self.run_id, self.diagnostics = "f" * 32, []
            self.labels, self.names, self.image_ids = {}, {}, {}
            self.pg_cached = cached_pg
        def prepare(self, proxies):
            assert proxies == {}
        def context(self, service, paths):
            context = self.private / service
            context.mkdir()
            nested = context / service
            nested.mkdir()
            self.dirs.extend((context, nested))
            self.file(self.private / (service + ".tar"), b"controlled archive")
            return context
        def file(self, path, raw):
            self.files.append(path)
            path.write_bytes(raw)
            return path
        def docker(self, *argv, seconds=30):
            commands.append(argv)
            if mode == "three-components":
                assert not any("postgres" in str(arg) for arg in argv)
            if argv[:2] == ("image", "ls"):
                return database.PG_ID if self.pg_cached or failure == "alias_collision" else ""
            if argv[0] == "pull":
                assert argv == ("pull", "--quiet", "--platform", "linux/amd64", database.PG_REF)
                assert seconds == 180
                assert self.pulls == [{"reference": database.PG_REF, "image_id": database.PG_ID, "completed": False}]
                assert json.loads((tmp_path / "receipt/components.json").read_bytes())["pulls"] == self.pulls
                if failure == "pull_failure":
                    raise component.ComponentBlocked("controlled_pull_failure")
                if failure == "pull_cancelled":
                    raise KeyboardInterrupt
                self.pg_cached = True
                return database.PG_ID
            if argv[0] == "info":
                return json.dumps({"OSType": "linux", "Architecture": "amd64", "MemoryLimit": True,
                    "CpuCfsQuota": True, "DockerRootDir": "/fixture/docker-root"})
            if argv[0] == "build":
                service = next(s for s in component.SERVICES if s in argv[argv.index("--tag") + 1])
                recipe = Path(argv[argv.index("--file") + 1]).read_bytes()
                def label(key):
                    return re.search(re.escape(key) + r'="([^"]+)"', recipe.decode())[1]
                bindings = {key.lower().replace("_", "-"): next(v.partition("=")[2] for v in argv
                    if v.startswith("COSTFLOW_SOURCE_" + key + "=")) for key in ("COMMIT", "TREE", "ARCHIVE_SHA256")}
                self.labels[service] = {component.SOURCE_LABEL + k: v for k, v in bindings.items()}
                if failure == "image_binding":
                    self.labels[service][component.SOURCE_LABEL + "commit"] = "190bb42ba0cfc4a46ab95ca20197cbb31746f349"
                self.labels[service].update({component.COMPONENT_LABEL + k: label(component.COMPONENT_LABEL + k)
                    for k in ("original-dockerfile-sha256", "additional-ca-count", "ca-pem-sha256", "ca-der-sha256")})
                self.labels[service][component.COMPONENT_LABEL + "derived-recipe-sha256"] = hashlib.sha256(recipe).hexdigest()
                return ""
            if argv[0] == "create":
                cid = f"{len(self.names) + 1:064x}"
                name = argv[argv.index("--name") + 1]
                self.names[cid] = name
                self.image_ids[cid] = next(value for value in argv if value.startswith("sha256:"))
                return cid
            if argv[0] == "start":
                return json.dumps("e" * 64)
            pytest.fail("unexpected daemon operation")
        def inspect(self, kind, identity, absent=False):
            if kind == "image" and identity == database.PG_REF:
                if not self.pg_cached:
                    assert absent is True
                    return None
                return {"Id": database.PG_ID if failure != "pg_identity" else "sha256:" + "0" * 64,
                        "Os": "linux", "Architecture": "arm64" if failure == "cached_architecture" else "amd64"}
            if kind == "image" and identity.startswith("python@"):
                base = service_build_inputs.verified_inputs(ROOT / ("business_api" if "bf44" in identity else "admin_service"))
                return {"Id": base["image_id"], "Os": "linux", "Architecture": "amd64"}
            if kind == "image":
                service = next(s for s in component.SERVICES if s in identity)
                return {"Id": "sha256:" + "d" * 64, "Size": 1000, "Config": {"Labels": self.labels[service]}}
            if kind == "container":
                info = isolation_info(self.image_ids[identity])
                name = self.names[identity]
                service = next(s for s in component.SERVICES if s in name)
                if service != "admin_service":
                    info["HostConfig"].update(Memory=384 * 1024**2, MemorySwap=384 * 1024**2, NanoCpus=200000000)
                info["Mounts"] = [{"Type": "bind", "RW": False, "Source": str(self.private / (service + suffix)),
                    "Destination": destination} for suffix, destination in
                    (("-expected.json", "/opt/expected.json"), ("-validator.py", "/opt/component-validator.py"))]
                info["State"] = {"Running": False, "ExitCode": 0, "OOMKilled": False}
                return info
            pytest.fail("unexpected inspection")
        def command(self, argv, timeout):
            name = self.names[argv[-1]]
            service = next(s for s in component.SERVICES if s in name)
            record = {"service": service, "uvicorn_health_shutdown": {"fixture": True}}
            if mode == "ai-inputs":
                record["runtime_limits"] = "402653184\n0\n" + (
                    "max 100000" if failure == "effective_limits" else "20000 100000")
            return subprocess.CompletedProcess(argv, 1 if failure == "runtime" else 0, json.dumps(record), "")
        def cleanup(self):
            # Delete only files created by this controlled substitute.
            for path in reversed(self.files):
                path.unlink()
            for path in reversed(self.dirs):
                path.rmdir()
            return {"complete": failure != "cleanup", "errors": ["controlled cleanup failure"] if failure == "cleanup" else []}
    monkeypatch.setattr(component, "ComponentRun", DaemonSubstitute)
    monkeypatch.setattr(component, "uvicorn_shutdown_verdict", lambda record: record == {"fixture": True})
    args = arguments(execute=True, output=tmp_path / "receipt", mode=mode)
    report = component.execute(args, ROOT, component.plan(args, ROOT))
    assert report["status"] == ("passed" if failure == "none" else "failed")
    saved = json.loads((args.output / "components.json").read_bytes())
    assert saved == report and len(source_checks) == 2
    assert not (tmp_path / "mock-private").exists()
    assert {sig: signal.getsignal(sig) for sig in original_signal_handlers} == original_signal_handlers
    selected = list(component.SERVICES) if mode == "three-components" else ["ai_gateway"]
    if failure in {"runtime", "effective_limits"}:
        assert report["completed_services"] == []
        assert report["services"][0]["runtime_diagnostics"][0]["uvicorn_health_shutdown"] == {"fixture": True}
        assert sum(argv[0] == "build" for argv in commands) == 1
    elif failure in {"pull_failure", "pull_cancelled", "pg_identity"}:
        assert report["completed_services"] == [] and not any(argv[0] == "build" for argv in commands)
        assert not report["cleanup"]["complete"] and "daemon_pull_completion_unverified" in report["cleanup"]["errors"]
    elif failure in {"alias_collision", "cached_architecture", "image_binding"}:
        assert report["completed_services"] == [] and report["cleanup"]["complete"]
        if failure != "image_binding":
            assert not any(argv[0] in {"pull", "build"} for argv in commands)
    else:
        assert report["completed_services"] == selected
    if mode == "ai-inputs" and failure not in {"pull_failure", "pull_cancelled", "pg_identity", "alias_collision", "cached_architecture"}:
        assert report["postgres_input"]["verified"] is True
        assert sum(argv[0] == "build" for argv in commands) == 1
        assert all("business_api" not in str(argv) and "admin_service" not in str(argv) for argv in commands)
        assert report["capacity"]["cpu"]["admission_gate"] is False
        if failure == "none":
            assert report["services"][0]["runtime_limits"]["cpu_quota_us"] == 20000


FIXTURE_APP = '''
import asyncio,os
async def app(scope,receive,send):
    if scope['type']=='lifespan':
        while True:
            message=await receive()
            if message['type']=='lifespan.startup':
                await send({'type':'lifespan.startup.complete'})
            elif message['type']=='lifespan.shutdown':
                mode=os.environ['CF_SHUTDOWN_FIXTURE']
                if mode=='hang': await asyncio.Event().wait()
                if mode=='failed': await send({'type':'lifespan.shutdown.failed','message':'controlled failure'})
                else: await send({'type':'lifespan.shutdown.complete'})
                return
    elif scope['type']=='http':
        await send({'type':'http.response.start','status':200,'headers':[(b'content-type',b'application/json')]})
        await send({'type':'http.response.body','body':b'{"ok":true,"configured":false}'})
'''


@pytest.mark.parametrize("mode,requested,expected_code,passed", [
    ("normal", signal.SIGTERM, -15, True), ("normal", signal.SIGINT, 0, True),
    ("failed", signal.SIGTERM, -15, False), ("hang", signal.SIGTERM, -9, False),
])
def test_real_uvicorn_cli_shutdown_preserves_terminal_and_reaps(tmp_path, mode, requested, expected_code, passed, record_property):
    (tmp_path / "fixture_app.py").write_text(FIXTURE_APP)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    env = {"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1", "CF_SHUTDOWN_FIXTURE": mode}
    record = component.check_uvicorn_health_shutdown([sys.executable, "-m", "uvicorn", "fixture_app:app",
        "--host", "127.0.0.1", "--port", str(port)], cwd=tmp_path, requested_signal=requested,
        shutdown_wait_seconds=0.75 if mode == "hang" else 3, port=port, env=env)
    record_property("uvicorn_terminal", json.dumps(record, sort_keys=True))
    assert record["child_returncode"] == expected_code
    assert component.uvicorn_shutdown_verdict(record) is passed
    assert record["child_reaped"] and record["child_identity_gone"] and not record["process_group_remaining"]
    assert "server_logs" not in record and len(record["server_logs_sha256"]) == 64
    if mode == "failed":
        assert record["shutdown_error"] and not record["shutdown_complete"]
    if mode == "hang":
        assert record["shutdown_timeout"] and record["forced_kill"]
    if mode == "normal" and requested == signal.SIGTERM:
        for mutation in ({"child_returncode": 0}, {"child_returncode": 7}, {"child_returncode": -9},
                         {"shutdown_timeout": True}, {"forced_kill": True}, {"shutdown_complete": False},
                         {"finished_server_process": False}, {"process_group_remaining": [{"pid": 1}]},
                         {"child_reaped": False}, {"child_identity_gone": False},
                         {"capture_complete": False}, {"capture_limit_reached": True}):
            assert component.uvicorn_shutdown_verdict({**record, **mutation}) is False


def test_uvicorn_version_or_workers_drift_refused_before_spawn(monkeypatch):
    monkeypatch.setattr(component.importlib.metadata, "version", lambda _: "0.35.0")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("must not spawn"))
    argv = [sys.executable, "-m", "uvicorn", "fixture:app", "--host", "127.0.0.1", "--port", "8080"]
    with pytest.raises(component.ComponentBlocked, match="fixed_uvicorn_version_drift"):
        component.check_uvicorn_health_shutdown(argv)
    monkeypatch.setattr(component.importlib.metadata, "version", lambda _: "0.34.0")
    with pytest.raises(component.ComponentBlocked, match="uvicorn_cli_single_worker_required"):
        component.check_uvicorn_health_shutdown([*argv[:4], "--workers", "2", *argv[4:]])


def test_every_new_test_is_linux_owned_before_windows_import():
    from tests import conftest

    module = "tests/test_service_component_validation.py"
    functions = [name for name in globals() if name.startswith("test_")]
    assert functions
    for function in functions:
        for lane in ("a", "b", "c"):
            assert ci_postgres_partition.node_platform(module + "::" + function, lane) == "linux"
            assert ci_postgres_partition.node_platform(module + "::" + function + "[fixture]", lane) == "linux"
    assert Path(module).name in conftest._non_linux_owner_collect_ignore("win32")
    assert len(ci_postgres_partition.ORIGINAL_OPTIONAL_NODES) == 4


def test_cloud_entry_is_thin_plan_only_and_coded_failure(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["cloud_dev.py", "verify-components", "--expected-commit", "a" * 40,
                                    "--expected-tree", "b" * 40])
    assert cloud_dev.main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "planned"
    monkeypatch.setattr(sys, "argv", ["cloud_dev.py", "verify-components", "--expected-commit", "HEAD",
                                    "--expected-tree", "b" * 40])
    assert cloud_dev.main() == 1
    assert json.loads(capsys.readouterr().out)["error"] == "source_pin_format"


@pytest.mark.parametrize("service", component.SERVICES)
@pytest.mark.parametrize("fault", ["none", "wrong_cwd", "missing_app", "shadow_module", "shadow_package"])
def test_script_mode_app_import_is_bound_to_verified_cwd(tmp_path, service, fault):
    """Actual file-mode interpreter, separate /opt-like script and /app-like cwd."""
    scripts, application = tmp_path / "opt", tmp_path / "app"
    scripts.mkdir()
    application.mkdir()
    validator = scripts / "component_validator.py"
    validator.write_bytes(Path(component.__file__).read_bytes())
    module_name = "app" if service == "admin_service" else service + ".app"
    target = application / ("app.py" if service == "admin_service" else service + "/app.py")
    if service != "admin_service":
        target.parent.mkdir()
        (target.parent / "__init__.py").write_text("")
    target.write_text(f"SERVICE_TOKEN = {service!r}\n")
    if fault == "missing_app":
        target.unlink()
    sentinel = tmp_path / "shadow-was-executed"
    shadow = "from pathlib import Path\nPath(" + repr(str(sentinel)) + ").write_text('wrong module')\n"
    top_name = module_name.split(".")[0]
    if fault == "shadow_module":
        (scripts / (top_name + ".py")).write_text(shadow)
    if fault == "shadow_package":
        package = scripts / top_name
        package.mkdir()
        (package / "__init__.py").write_text(shadow)
    runner = scripts / "import_probe.py"
    runner.write_text("import importlib.util,json,sys\nfrom pathlib import Path\n"
        "from component_validator import ComponentBlocked,import_component_app\n"
        "prior=importlib.util.find_spec(sys.argv[1].split('.')[0])\n"
        "try:\n"
        "    app=import_component_app(sys.argv[2],Path(sys.argv[3]))\n"
        "except ComponentBlocked as error:\n"
        "    print(json.dumps({'status':'failed','error':str(error)})); sys.exit(1)\n"
        "print(json.dumps({'status':'passed','origin':app.__file__,'token':app.SERVICE_TOKEN,"
        "'prior_spec_missing':prior is None,'pythonpath_present':'PYTHONPATH' in __import__('os').environ}))\n")
    result = subprocess.run([sys.executable, "-B", str(runner), module_name, service, str(application)],
        cwd=tmp_path if fault == "wrong_cwd" else application, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=10,
        env={"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"})
    observed = json.loads(result.stdout)
    assert not sentinel.exists() and not result.stderr
    if fault == "none":
        assert result.returncode == 0 and observed == {"status": "passed", "origin": str(target),
            "token": service, "prior_spec_missing": True, "pythonpath_present": False}
    else:
        assert result.returncode == 1 and observed["status"] == "failed"
        assert observed["error"] == {"wrong_cwd": "application_workdir", "missing_app": "application_layout",
            "shadow_module": "application_import_shadow", "shadow_package": "application_import_shadow"}[fault]


@pytest.mark.parametrize("service,count", [("business_api", 34), ("admin_service", 20), ("ai_gateway", 24)])
def test_reviewed_linux_marker_selection_retains_exact_active_pins(service, count):
    pins = component.active_service_pins(ROOT, service)
    assert len(pins) == count and "colorama" not in pins
    assert ("tzdata" in pins) is (service == "business_api")
    manifest = json.loads((ROOT / service / "build-lock.json").read_bytes())
    assert all(name + "==" + version in manifest["pypi"]["packages"] for name, version in pins.items())


@pytest.mark.parametrize("service", component.SERVICES)
@pytest.mark.parametrize("fault", ["none", "missing_pin", "wrong_version", "inactive_pin"])
def test_real_payload_pin_and_import_paths_with_controlled_distribution_files(tmp_path, service, fault, record_property):
    """Real payload and file-backed metadata, isolated from differing host wheels.

    Fixture METADATA is a controlled protocol input, not an installed-wheel or
    Docker acceptance claim. Production pin/version/hash predicates are intact.
    """
    scripts, application = tmp_path / "opt", tmp_path / "app"
    scripts.mkdir()
    application.mkdir()
    (scripts / "component_validator.py").write_bytes(Path(component.__file__).read_bytes())
    target = application / ("app.py" if service == "admin_service" else service + "/app.py")
    if service != "admin_service":
        target.parent.mkdir()
        (target.parent / "__init__.py").write_text("")
    target.write_text(FIXTURE_APP)
    pins = component.active_service_pins(ROOT, service)
    assert len(pins) == {"business_api": 34, "admin_service": 20, "ai_gateway": 24}[service]
    assert "colorama" not in pins and ("tzdata" in pins) is (service == "business_api")
    affected = next(iter(pins))
    for name, version in pins.items():
        if fault == "missing_pin" and name == affected:
            continue
        metadata = scripts / (name.replace("-", "_") + "-" + version + ".dist-info")
        metadata.mkdir()
        observed_version = "0.0.0" if fault == "wrong_version" and name == affected else version
        (metadata / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {observed_version}\n")
    if fault == "inactive_pin":
        pins = {**pins, "colorama": "0.4.6"}
    expected = scripts / "expected.json"
    expected.write_text(json.dumps({"pins": pins,
        "stock_ca_sha256": hashlib.sha256(Path("/etc/ssl/certs/ca-certificates.crt").read_bytes()).hexdigest()}))
    runner = scripts / "payload_probe.py"
    runner.write_text("import json,sys\nfrom pathlib import Path\nimport component_validator as payload\n"
        "try:\n"
        "    payload.container_check(sys.argv[1],sys.argv[2],application_root=Path(sys.argv[3]))\n"
        "except payload.ComponentBlocked as error:\n"
        "    print(json.dumps({'payload_status':'failed','error':str(error)})); sys.exit(1)\n"
        "print(json.dumps({'payload_status':'passed'}))\n")
    # -S narrows metadata discovery to these real fixture directories; no
    # PYTHONPATH, package installation, mocked checker or daemon substitute.
    result = subprocess.run([sys.executable, "-S", "-B", str(runner), service, str(expected), str(application)],
        cwd=application, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=25,
        env={"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1", "CF_SHUTDOWN_FIXTURE": "normal"})
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert not result.stderr
    record_property("real_payload_result", json.dumps({"service": service, "fault": fault,
        "exit_code": result.returncode, "records": rows}, sort_keys=True))
    if fault == "none":
        assert result.returncode == 0 and rows[-1] == {"payload_status": "passed"}
        assert rows[0]["service"] == service and rows[0]["active_pins"] == len(pins) and rows[0]["import"] == "passed"
        if service != "ai_gateway":
            assert component.uvicorn_shutdown_verdict(rows[0]["uvicorn_health_shutdown"])
    else:
        assert result.returncode == 1 and rows == [{"payload_status": "failed", "error": "active_pin_inventory"}]
