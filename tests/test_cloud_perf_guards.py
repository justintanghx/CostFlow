"""Fail-closed container isolation checks, without a Docker daemon or images."""
from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace

import pytest

from scripts.cloud_perf import LABEL, LIMITS, ROOT, validate_runtime
from scripts.cloud_perf_service import checked_dsn


def stack():
    state = {"project": "costflow-perf-012345abcdef", "output": "/tmp/owned-costflow-output", "driver_output": "/tmp/owned-costflow-output/driver-output"}
    containers = []
    for service, (cpu, memory) in LIMITS.items():
        mounts = [{"Type": "volume", "Destination": "/var/lib/postgresql/data" if service == "postgres" else "/run/costflow", "Name": state["project"] + "_database"}]
        if service == "postgres":
            mounts.append({"Type": "bind", "Destination": "/docker-entrypoint-initdb.d/roles.sql", "Source": str(ROOT / ".devcontainer/init-test-db.sql"), "RW": False})
        else:
            mounts.append({"Type": "bind", "Destination": "/workspace/CostFlow", "Source": str(ROOT), "RW": False})
        if service == "driver":
            mounts.append({"Type": "bind", "Destination": "/output", "Source": state["driver_output"], "RW": True})
        containers.append({"Id": service + "-id", "Config": {"Labels": {LABEL: state["project"], "com.docker.compose.service": service, "org.costflow.synthetic": "1"}},
                           "State": {"Status": "running", "OOMKilled": False}, "RestartCount": 0, "Mounts": mounts,
                           "HostConfig": {"NanoCpus": cpu, "Memory": memory, "MemorySwap": memory, "PidsLimit": 128,
                                          "NetworkMode": state["project"] + "_isolated" if service == "postgres" else "container:postgres-id",
                                          "RestartPolicy": {"Name": "no"}, "SecurityOpt": ["no-new-privileges:true"],
                                          "LogConfig": {"Type": "json-file", "Config": {"max-size": "2m", "max-file": "1"}}}})
    networks = [{"Internal": True, "Labels": {LABEL: state["project"]}}]
    return state, containers, networks


def test_owned_caps_and_loopback_namespace_accepted():
    validate_runtime(*stack())
    assert sum(cpu for cpu, _ in LIMITS.values()) <= 4e9
    assert sum(memory for _, memory in LIMITS.values()) <= 4 << 30


@pytest.mark.parametrize("change", [
    lambda c: c[1]["HostConfig"].update(MemorySwap=-1),
    lambda c: c[1]["HostConfig"].update(NanoCpus=0),
    lambda c: c[1]["HostConfig"].update(PortBindings={"8080/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8080"}]}),
    lambda c: c[1]["HostConfig"].update(NetworkMode="host"),
    lambda c: c[1]["HostConfig"].update(Privileged=True),
    lambda c: c[1]["Mounts"][1].update(RW=True),
    lambda c: c[1]["Mounts"].append({"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock", "RW": True}),
    lambda c: c[1]["Config"]["Labels"].update({LABEL: "another-project"}),
    lambda c: c[1]["State"].update(OOMKilled=True),
    lambda c: c[1]["State"].update(Status="exited", ExitCode=1),
])
def test_unsafe_runtime_rejected(change):
    state, containers, networks = stack()
    containers = copy.deepcopy(containers)
    change(containers)
    with pytest.raises(RuntimeError):
        validate_runtime(state, containers, networks)


@pytest.mark.parametrize("dsn", [
    "postgresql://costflow_business@public.example:5432/costflow_shadow",
    "postgresql://postgres@127.0.0.1:5432/costflow_shadow",
    "host=127.0.0.1 port=5432 user=costflow_business dbname=production",
    "host=127.0.0.1 port=5432 user=costflow_business dbname=costflow_shadow password=secret options='-c search_path=public'",
])
def test_service_rejects_external_privileged_or_unscoped_binding(tmp_path, dsn):
    path = tmp_path / "schema-dsn"
    path.write_text(dsn)
    with pytest.raises(RuntimeError):
        checked_dsn(path)


def test_service_accepts_only_scoped_synthetic_binding(tmp_path):
    path = tmp_path / "schema-dsn"
    dsn = "host=127.0.0.1 port=5432 user=costflow_business dbname=costflow_shadow options='-c search_path=costflow_lane_a_" + "a" * 32 + "'"
    path.write_text(dsn)
    assert checked_dsn(path) == dsn


def configured_stack():
    from scripts.cloud_perf import validate_configuration
    state = {"project": "costflow-perf-012345abcdef", "output": "/tmp/owned-costflow-output", "driver_output": "/tmp/owned-costflow-output/driver-output"}
    config = {
        "networks": {"isolated": {"name": state["project"] + "_isolated", "ipam": {}, "internal": True}},
        "volumes": {name: {"name": state["project"] + "_" + name} for name in ("database", "runtime")},
        "services": {name: {"cpus": cpu / 1e9, "mem_limit": memory, "memswap_limit": memory, "pids_limit": 128,
                            "restart": "no", "volumes": []} for name, (cpu, memory) in LIMITS.items()},
    }
    config["services"]["driver"]["environment"] = {"WORKLOAD_OUTPUT": "/output"}
    config["services"]["driver"]["volumes"] = [{"type": "bind", "source": state["driver_output"], "target": "/output"}]
    validate_configuration(config, state)
    return config, state


@pytest.mark.parametrize("change", [
    lambda c: c["volumes"]["database"].update(external=True),
    lambda c: c["volumes"]["database"].update(name="production-data"),
    lambda c: c["networks"]["isolated"].update(external=True),
    lambda c: c["networks"]["isolated"].update(name="production-network"),
    lambda c: c["services"]["driver"]["volumes"][0].update(source="/production"),
])
def test_unsafe_configuration_rejected_before_creation(change):
    from scripts.cloud_perf import validate_configuration
    config, state = configured_stack()
    change(config)
    with pytest.raises(RuntimeError):
        validate_configuration(config, state)


def test_remote_docker_context_rejected(monkeypatch):
    from scripts.cloud_perf import require_local_daemon
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setattr("scripts.cloud_perf.subprocess.check_output", lambda *a, **k: '"tcp://remote:2375"')
    with pytest.raises(RuntimeError):
        require_local_daemon()


def test_context_cannot_override_explicit_local_socket(monkeypatch):
    from scripts.cloud_perf import docker
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    monkeypatch.setenv("DOCKER_CONTEXT", "remote-context")
    calls = []
    monkeypatch.setattr("scripts.cloud_perf.subprocess.check_output", lambda args, **kwargs: calls.append(args) or "ok")
    assert docker("info") == "ok"
    assert calls == [["docker", "--host", "unix:///var/run/docker.sock", "info"]]


def test_official_python_public_signing_fingerprint_allowed():
    from scripts.cloud_perf import checked_image_environment
    env = {"PYTHON_VERSION": "3.13.7", "GPG_KEY": "7169605F62C751356D054A26A821E680E5FA6305"}
    assert checked_image_environment({"Config": {"Env": [key + "=" + value for key, value in env.items()]}}) == env


@pytest.mark.parametrize("entry", ["BUSINESS_DB_DSN=postgresql://production", "GPG_KEY=unreviewed-value"])
def test_image_cannot_embed_bindings_or_unreviewed_fingerprint(entry):
    from scripts.cloud_perf import checked_image_environment
    with pytest.raises(RuntimeError):
        checked_image_environment({"Config": {"Env": [entry]}})


def test_image_rejection_reports_names_and_identity_without_values():
    from scripts.cloud_perf import checked_image_environment
    sentinel = "credential-value-must-never-appear"
    image_id = "sha256:" + "a" * 64
    with pytest.raises(RuntimeError) as caught:
        checked_image_environment({"Id": image_id, "Config": {"Env": ["SERVICE_ROLE_KEY=" + sentinel, "BUSINESS_DB_DSN=" + sentinel]}})
    message = str(caught.value)
    assert image_id in message
    assert '"unknown_names": ["BUSINESS_DB_DSN", "SERVICE_ROLE_KEY"]' in message
    assert sentinel not in message


@pytest.mark.parametrize("name", ["unsafe\nlog-injection", "A" * 65])
def test_image_rejection_hides_malformed_or_overlong_names(name):
    from scripts.cloud_perf import checked_image_environment
    with pytest.raises(RuntimeError) as caught:
        checked_image_environment({"Id": "untrusted-image-id\n", "Config": {"Env": [name + "=hidden-value"]}})
    message = str(caught.value)
    assert '"unknown_names": []' in message and '"unreported_name_count": 1' in message
    assert name not in message and "hidden-value" not in message and "untrusted-image-id" not in message


def official_postgres_environment():
    return json.loads((Path(__file__).parent / "fixtures/cloud_perf_postgres_environment.json").read_text())


def test_digest_bound_official_postgres_metadata_passes():
    from scripts.cloud_perf import checked_image_environment
    image = official_postgres_environment()
    assert checked_image_environment(image, family="postgres") == dict(v.split("=", 1) for v in image["Config"]["Env"])


@pytest.mark.parametrize("mutation,reason", [
    ("family", "unknown_names"), ("identity", "metadata_identity_mismatch"),
    ("value", "metadata_value_mismatch"), ("credential", "unknown_names"),
    ("duplicate", "duplicate_names"), ("malformed", "malformed_entries"),
])
def test_postgres_exception_cannot_admit_malicious_metadata(mutation, reason):
    from scripts.cloud_perf import ImageEnvironmentRejected, checked_image_environment
    image = official_postgres_environment()
    family = "postgres"
    sentinel = "private-value-must-not-be-reported"
    if mutation == "family":
        family = "development"
    elif mutation == "identity":
        image["Id"] = "sha256:" + "f" * 64
    elif mutation == "value":
        image["Config"]["Env"] = [v if not v.startswith("DOCKER_PG_LLVM_DEPS=") else "DOCKER_PG_LLVM_DEPS=" + sentinel for v in image["Config"]["Env"]]
    elif mutation == "credential":
        image["Config"]["Env"].append("SERVICE_ROLE_KEY=" + sentinel)
    elif mutation == "duplicate":
        image["Config"]["Env"].append("PATH=" + sentinel)
    else:
        image["Config"]["Env"].append(sentinel)
    with pytest.raises(ImageEnvironmentRejected) as caught:
        checked_image_environment(image, family=family)
    assert caught.value.detail["reason"] == reason
    assert sentinel not in str(caught.value)


@pytest.mark.parametrize("path_type", [PurePosixPath, PureWindowsPath], ids=["posix", "windows"])
def test_driver_waits_for_guards_before_exact_pytest_process(monkeypatch, tmp_path, path_type):
    from scripts import cloud_perf_service as service
    monkeypatch.setattr("sys.argv", ["cloud_perf_service", "driver"])
    ready = iter([False, True])
    paths = []
    class GuardPath(path_type):
        def exists(self):
            paths.append(self.as_posix())
            return next(ready)
    monkeypatch.setattr(service, "Path", GuardPath)
    sleeps = []
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=sleeps.append))
    calls = []
    class Replaced(Exception):
        pass
    def replace(binary, args):
        calls.append((binary, args))
        raise Replaced
    monkeypatch.setattr(service, "os", SimpleNamespace(
        environ={"COSTFLOW_SYNTHETIC_STACK": "1"}, sys=SimpleNamespace(executable=sys.executable), execv=replace,
    ))
    ordinary = tmp_path / "ordinary.txt"
    ordinary.write_text("unrelated filesystem checks keep their real semantics")
    assert ordinary.exists() and not (tmp_path / "missing.txt").exists()
    with pytest.raises(Replaced):
        service.main()
    assert paths == ["/run/costflow/resources-verified"] * 2
    assert sleeps == [0.25]
    assert calls == [(service.os.sys.executable, [service.os.sys.executable, "-m", "pytest", "scripts/cloud_workload.py", "-q",
                                               "-p", "no:cacheprovider", "--override-ini", "addopts=",
                                               "--junitxml=/output/junit.xml"])]


@pytest.mark.parametrize("path_type", [PurePosixPath, PureWindowsPath], ids=["posix", "windows"])
def test_driver_missing_guard_marker_times_out_without_pytest(monkeypatch, path_type):
    from scripts import cloud_perf_service as service
    monkeypatch.setattr("sys.argv", ["cloud_perf_service", "driver"])
    class GuardPath(path_type):
        def exists(self):
            return False
    monkeypatch.setattr(service, "Path", GuardPath)
    times = iter([0, 181])
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: next(times)))
    monkeypatch.setattr(service, "os", SimpleNamespace(
        environ={"COSTFLOW_SYNTHETIC_STACK": "1"},
        execv=lambda *args: pytest.fail("unverified driver started"),
    ))
    with pytest.raises(RuntimeError, match="Runtime guards timed out"):
        service.main()


@pytest.mark.skipif(os.name == "nt", reason="Linux container handoff requires POSIX ownership and mode bits")
def test_only_new_synthetic_child_is_cross_uid_writable(tmp_path):
    from scripts.cloud_perf import prepare_driver_output
    control = tmp_path / "owned"
    control.mkdir()
    child = prepare_driver_output(control)
    assert control.stat().st_mode & 0o7777 == 0o700
    assert child == control / "driver-output"
    assert child.stat().st_mode & 0o7777 == 0o1777
    with pytest.raises(RuntimeError, match="new empty"):
        prepare_driver_output(control)


@pytest.mark.skipif(os.name == "nt", reason="Linux container handoff requires POSIX ownership and mode bits")
def test_output_handoff_refuses_symlink_and_existing_files(tmp_path):
    from scripts.cloud_perf import prepare_driver_output
    other = tmp_path / "other"
    other.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(other, target_is_directory=True)
    with pytest.raises(RuntimeError, match="nonsymlink"):
        prepare_driver_output(alias)
    (other / "retained.txt").write_text("retained")
    before = other.stat().st_mode
    with pytest.raises(RuntimeError, match="new empty"):
        prepare_driver_output(other)
    assert other.stat().st_mode == before
    assert (other / "retained.txt").read_text() == "retained"


@pytest.mark.parametrize("path_type", [PurePosixPath, PureWindowsPath], ids=["posix", "windows"])
def test_worker_seed_wait_honors_failure_shutdown(monkeypatch, path_type):
    from scripts import cloud_perf_service as service
    monkeypatch.setattr("sys.argv", ["cloud_perf_service", "worker"])
    touched = []
    class GuardPath(path_type):
        def exists(self):
            return self.name in {"schema-dsn", "stop"}
        def touch(self):
            touched.append(self.as_posix())
    monkeypatch.setattr(service, "Path", GuardPath)
    monkeypatch.setattr(service, "os", SimpleNamespace(environ={"COSTFLOW_SYNTHETIC_STACK": "1"}))
    monkeypatch.setattr(service, "checked_dsn", lambda path: "synthetic-unused-binding")
    service.main()
    assert touched == ["/run/costflow/worker-stopped"]


def test_bootstrap_requires_all_expected_real_jobs_without_failed_jobs():
    from scripts.cloud_workload import remote_jobs_complete
    required = ("rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups", "recalculate_contract_rollups")
    assert not remote_jobs_complete([], required)
    rows = [{"job_type": name, "status": "succeeded"} for name in required]
    assert not remote_jobs_complete(rows[:-1], required)
    assert remote_jobs_complete(rows, required)
    for status in ("queued", "running", "failed", "cancelled"):
        rows[-1]["status"] = status
        assert not remote_jobs_complete(rows, required)


@pytest.mark.parametrize("prepare_code,run_code,cleanup_code,expected,commands", [
    (0, 0, 0, 0, ["prepare", "run", "teardown"]),
    (0, 5, 0, 5, ["prepare", "run", "teardown"]),
    (0, 5, 7, 5, ["prepare", "run", "teardown"]),
    (0, 0, 7, 7, ["prepare", "run", "teardown"]),
    (3, 0, 0, 3, ["prepare", "teardown"]),
])
def test_one_command_smoke_preserves_failures_and_owned_cleanup(tmp_path, monkeypatch, prepare_code, run_code, cleanup_code, expected, commands):
    from types import SimpleNamespace

    from scripts import cloud_perf
    output = tmp_path / "new-smoke"
    calls = []
    def child(argv, **kwargs):
        command = argv[3]
        calls.append((command, argv, kwargs))
        if command == "prepare":
            output.mkdir()
            (output / "stack.json").write_text("child-owned-manifest")
        return SimpleNamespace(returncode={"prepare": prepare_code, "run": run_code, "teardown": cleanup_code}[command])
    monkeypatch.setattr(cloud_perf.subprocess, "run", child)
    image = "sha256:" + "a" * 64
    assert cloud_perf.smoke(image, output, 480) == expected
    assert [c[0] for c in calls] == commands
    assert all(c[2] == {"cwd": ROOT, "check": False, "timeout": {"prepare": 60, "run": 720, "teardown": 180}[c[0]]} for c in calls)
    assert calls[0][1][-6:] == ["--image", image, "--rows", "1000", "--output", str(output)]
    assert not any(c[0] in {"build", "pull", "compose"} for c in calls)


def test_repeated_smoke_preserves_existing_data_without_calls(tmp_path, monkeypatch):
    from scripts import cloud_perf
    output = tmp_path / "existing"
    output.mkdir()
    retained = output / "retained.txt"
    retained.write_text("existing data")
    monkeypatch.setattr(cloud_perf.subprocess, "run", lambda *args, **kwargs: pytest.fail("existing data was touched"))
    for _ in range(2):
        with pytest.raises(RuntimeError, match="existing state/data is preserved"):
            cloud_perf.smoke("sha256:" + "a" * 64, output, 480)
    assert retained.read_text() == "existing data"


@pytest.mark.parametrize("cleanup_raises", [False, True])
def test_smoke_does_not_mask_child_exception(tmp_path, monkeypatch, cleanup_raises):
    from types import SimpleNamespace

    from scripts import cloud_perf
    output = tmp_path / "new"
    calls = []
    def child(argv, **kwargs):
        command = argv[3]
        calls.append(command)
        if command == "prepare":
            output.mkdir()
            (output / "stack.json").write_text("owned")
            return SimpleNamespace(returncode=0)
        if command == "run":
            raise RuntimeError("child launch failure")
        if cleanup_raises:
            raise RuntimeError("cleanup launch failure")
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(cloud_perf.subprocess, "run", child)
    with pytest.raises(RuntimeError, match="child launch failure"):
        cloud_perf.smoke("sha256:" + "a" * 64, output, 480)
    assert calls == ["prepare", "run", "teardown"]
