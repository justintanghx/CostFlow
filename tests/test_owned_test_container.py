"""No Docker/DB required: ownership durability and exceptional cleanup contracts."""

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.owned_test_container import (
    OwnedTestContainer,
    cleanup_containers,
    cleanup_recorded_containers,
)

IMAGE = "sha256:" + "a" * 64
CID = "b" * 64


class FakeDocker:
    def __init__(self):
        self.calls = []
        self.actual = None
        self.create_error = None
        self.inspect_error = None
        self.remove_error = False
        self.cidfile = None

    def __call__(self, command, **kwargs):
        self.calls.append(command)
        stdout, stderr, code = "", "", 0
        if command[1] == "create":
            self.cidfile = Path(command[command.index("--cidfile") + 1])
            reserved = json.loads((self.cidfile.parent / "ownership.json").read_text())
            assert reserved["status"] == "creating"
            assert reserved["container_id"] is None
            labels = dict(part.split("=", 1) for i, part in enumerate(command) if command[i - 1] == "--label")
            self.actual = {
                "id": CID, "name": "/" + reserved["name"], "image": IMAGE,
                "labels": labels, "auto_remove": False,
                "created": datetime.now(UTC).isoformat(), "running": False,
                "exit_code": 0, "oom_killed": False,
                "network_mode": "bridge",  # Observed Linux Docker default, not copied from reservation.
                "read_only": reserved["purpose"] == "policy",
                "cap_drop": ["ALL"] if reserved["purpose"] == "policy" else None,
                "memory": int(command[command.index("--memory") + 1].removesuffix("m")) * 1024**2,
                "nano_cpus": int(command[command.index("--cpus") + 1]) * 1_000_000_000,
                "ports": {} if reserved["purpose"] == "policy" else {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": ""}]},
                "mounts": [] if reserved["purpose"] == "policy" else [
                    {"Type": "bind", "Source": command[command.index("--mount") + 1].split("source=", 1)[1].split(",")[0],
                     "Destination": "/restore/input.dump", "RW": False},
                    {"Type": "volume", "Source": "/var/lib/docker/volumes/anonymous/_data",
                     "Name": "e" * 64, "Destination": "/var/lib/postgresql/data", "RW": True},
                ],
            }
            self.cidfile.write_text(CID)
            if self.create_error:
                raise self.create_error
            stdout = CID + "\n"
        elif command[1:3] == ["image", "inspect"]:
            stdout = json.dumps({"/var/lib/postgresql/data": {}})
        elif command[1] == "inspect":
            if self.inspect_error:
                code, stderr = 1, self.inspect_error
            elif self.actual is None:
                code, stderr = 1, "Error: No such object: " + command[-1]
            else:
                stdout = json.dumps(self.actual)
        elif command[1] == "start":
            saved = json.loads((self.cidfile.parent / "ownership.json").read_text())
            assert saved["container_id"] == CID and saved["created"] == self.actual["created"]
            assert saved["status"] == "starting"
            self.actual["running"] = True
        elif command[1] == "rm":
            assert command == ["docker", "rm", "--force", CID]
            if self.remove_error:
                code, stderr = 1, "synthetic removal failure"
            else:
                self.actual = None
        elif command[1] == "stop":
            assert command == ["docker", "stop", "--time", "10", CID]
            self.actual.update(running=False, exit_code=137)
        else:
            raise AssertionError(command)
        return subprocess.CompletedProcess(command, code, stdout, stderr)


def owned(tmp_path, docker, *, purpose="policy"):
    prefix = "costflow-test-policy-" if purpose == "policy" else "costflow-restore-recovery230-"
    labels = {} if purpose == "policy" else {"costflow.restore.run_id": "run", "costflow.restore.dump_sha256": "c" * 64}
    return OwnedTestContainer(name=prefix + "unit", image_id=IMAGE, labels=labels,
                              purpose=purpose, directory=tmp_path, runner=docker)


def creation_command(container):
    options = (["--read-only", "--network", "bridge", "--memory", "512m", "--cpus", "1", "--cap-drop", "ALL"]
               if container.record["purpose"] == "policy" else
               ["--memory", "768m", "--cpus", "1", "--mount", "type=bind,source=synthetic,target=/restore/input.dump,readonly", "--publish", "127.0.0.1::5432"])
    return ["docker", "create", "--name", container.record["name"], "-i", *options, IMAGE]


def create(container):
    return container.create(creation_command(container))


@pytest.mark.parametrize("message", [
    "error: no such object: {target}\n", "Error: No such object: {target}",
    "Error: No such container: {target}\r\n",
])
def test_exact_docker_absence_diagnostic_accepts_observed_case(tmp_path, message):
    docker = FakeDocker()
    container = owned(tmp_path, docker)
    docker.inspect_error = message.format(target=CID)
    assert container._inspect(CID) is None
    assert all(call[1] == "inspect" for call in docker.calls)


@pytest.mark.parametrize("message", [
    "error: no such object: {target}0\n", "error: no such object: bbbbbbbb\n",
    "error: no such object: {target}\npermission denied\n",
    "permission denied\nerror: no such object: {target}\n",
    "error: no such object: {target}\nerror: no such object: other\n",
    "unexpected prefix error: no such object: {target}\n",
    "Error response from daemon: permission denied for {target}",
    "error: no such object: {target}\n\n",
])
def test_absence_diagnostic_rejects_wrong_target_or_extra_error(tmp_path, message):
    docker = FakeDocker()
    container = owned(tmp_path, docker)
    docker.inspect_error = message.format(target=CID)
    with pytest.raises(RuntimeError, match="outcome unknown"):
        container._inspect(CID)
    assert all(call[1] == "inspect" for call in docker.calls)


def test_recovery_default_bridge_is_reserved_before_create(tmp_path):
    docker = FakeDocker()
    container = owned(tmp_path, docker, purpose="recovery")
    assert container.record["network_mode"] == "bridge"
    assert "--network" not in creation_command(container)  # Original restore argv unchanged.
    assert create(container) == CID
    assert docker.actual["network_mode"] == "bridge"
    docker.actual["network_mode"] = "host"
    with pytest.raises(ExceptionGroup):
        container.cleanup()
    assert not any(call[1] in ("start", "stop", "rm") for call in docker.calls)


def test_registered_before_attached_start_and_removed(tmp_path, monkeypatch):
    docker = FakeDocker()
    container = owned(tmp_path, docker)
    assert create(container) == CID
    def popen(command, **kwargs):
        docker(command, **kwargs)
        assert kwargs["stdin"] == subprocess.PIPE
        return "process"
    monkeypatch.setattr(subprocess, "Popen", popen)
    assert container.start_attached() == "process"
    container.cleanup()
    record = json.loads(container.path.read_text())
    assert record["status"] == "removed"
    assert record["terminal_state"] == {"running": False, "exit_code": 137, "oom_killed": False}
    assert "--rm" not in docker.calls[0]


@pytest.mark.parametrize("field,value", [
    ("id", "c" * 64), ("name", "/unrelated"), ("image", "sha256:" + "c" * 64),
    ("labels", {}), ("auto_remove", True), ("created", "2000-01-01T00:00:00+00:00"),
    ("network_mode", "host"),
    ("mounts", [{"Type": "bind", "Source": "unexpected", "Destination": "/other", "RW": True}]),
    ("read_only", False), ("cap_drop", None), ("memory", 0), ("nano_cpus", 0),
    ("ports", {"5432/tcp": [{"HostIp": "0.0.0.0", "HostPort": "5432"}]}),
])
def test_identity_mismatch_never_mutates(tmp_path, field, value):
    docker = FakeDocker()
    container = owned(tmp_path, docker)
    create(container)
    docker.actual[field] = value
    with pytest.raises(ExceptionGroup):
        container.cleanup()
    assert not any(call[1] in ("start", "rm") for call in docker.calls)


def test_uncertain_create_is_reconciled_not_retried_or_started(tmp_path):
    docker = FakeDocker()
    docker.create_error = subprocess.TimeoutExpired("docker create", 45)
    container = owned(tmp_path, docker)
    with pytest.raises(subprocess.TimeoutExpired):
        create(container)
    assert container.record["container_id"] == CID
    assert json.loads(container.path.read_text())["status"] == "create_failed"
    with pytest.raises(RuntimeError, match="already attempted"):
        create(container)
    with pytest.raises(RuntimeError, match="successful, unstarted"):
        container.start_attached()
    container.cleanup()
    assert sum(call[1] == "create" for call in docker.calls) == 1
    assert not any(call[1] == "start" for call in docker.calls)


@pytest.mark.parametrize("cidfile_state", [None, "", "b" * 16])
def test_uncertain_create_without_complete_cidfile_uses_exact_reserved_identity(tmp_path, cidfile_state):
    docker = FakeDocker()
    container = owned(tmp_path, docker)
    def interrupted(command, **kwargs):
        result = docker(command, **kwargs)
        if command[1] == "create":
            if cidfile_state is None:
                docker.cidfile.unlink()
            else:
                docker.cidfile.write_text(cidfile_state)
            raise subprocess.TimeoutExpired(command, 45)
        return result
    container.runner = interrupted
    with pytest.raises(subprocess.TimeoutExpired):
        create(container)
    assert container.record["container_id"] == CID
    assert docker.calls[1][-1] == container.record["name"]
    container.cleanup()


def test_inspect_permission_failure_is_not_absence(tmp_path):
    docker = FakeDocker()
    container = owned(tmp_path, docker)
    create(container)
    docker.inspect_error = "permission denied connecting to Docker pipe"
    with pytest.raises(ExceptionGroup):
        container.cleanup()
    assert not any(call[1] == "rm" for call in docker.calls)
    assert container.record["status"] != "absent"


def test_cidfile_mismatch_refuses_cleanup(tmp_path):
    docker = FakeDocker()
    container = owned(tmp_path, docker)
    create(container)
    container.cidfile.write_text("d" * 64)
    with pytest.raises(ExceptionGroup):
        container.cleanup()
    assert not any(call[1] == "rm" for call in docker.calls)


def test_recovery_adapter_preserves_options_and_persists_before_start(tmp_path):
    docker = FakeDocker()
    container = owned(tmp_path, docker, purpose="recovery")
    options = ["--name", container.record["name"], "--env-file", "synthetic.env",
               "--mount", "type=bind,source=synthetic,target=/restore/input.dump,readonly",
               "--publish", "127.0.0.1::5432", "--health-cmd", "exec pg_isready", IMAGE]
    result = container.recovery_runner(["docker", "run", "--detach", *options])
    assert result.stdout.strip() == CID
    argv = next(call for call in docker.calls if call[1] == "create")
    assert argv[-len(options):] == options
    assert argv.count("--memory") == argv.count("--cpus") == 1
    assert argv[argv.index("--memory") + 1] == "768m"
    assert argv[argv.index("--cpus") + 1] == "1"
    assert container.record["configuration"]["memory"] == 768 * 1024**2
    assert container.record["configuration"]["nano_cpus"] == 1_000_000_000
    assert docker.actual["labels"]["costflow.restore.run_id"] == "run"
    container.cleanup()


def test_original_restore_create_uses_adapter_without_recording_secrets(tmp_path):
    from scripts import phase9_local_dump_restore as restore

    docker = FakeDocker()
    container = owned(tmp_path, docker, purpose="recovery")
    seed = tmp_path / "synthetic-seed.txt"
    seed.write_text("not a production dump")
    secret = "synthetic-test-password-not-for-records"
    cid = restore._create_container(
        runner=container.recovery_runner, dump_path=seed, dump_sha256="c" * 64,
        image=IMAGE, container_name=container.record["name"], run_id="run",
        password=secret, timeout=45,
    )
    assert cid == CID
    argv = next(call for call in docker.calls if call[1] == "create")
    assert argv[argv.index("--publish") + 1] == "127.0.0.1::5432"
    assert argv[argv.index("--health-cmd") + 1] == "exec pg_isready -U postgres -h localhost -t 1"
    assert secret not in container.path.read_text()
    assert not Path(argv[argv.index("--env-file") + 1]).exists()
    container.cleanup()


def test_recovery_setup_failure_still_removes_registered_container(tmp_path):
    docker = FakeDocker()
    container = owned(tmp_path, docker, purpose="recovery")
    def fail_start(command, **kwargs):
        if command[1] == "start":
            raise subprocess.TimeoutExpired(command, 45)
        return docker(command, **kwargs)
    container.runner = fail_start
    with pytest.raises(subprocess.TimeoutExpired):
        container.recovery_runner(["docker", "run", "--detach", *creation_command(container)[2:]])
    container.cleanup()
    assert container.record["status"] == "removed"


def test_failed_removal_is_not_reported_as_absent(tmp_path):
    docker = FakeDocker()
    container = owned(tmp_path, docker)
    create(container)
    docker.remove_error = True
    with pytest.raises(ExceptionGroup):
        container.cleanup()
    assert container.record["status"] == "removing" and docker.actual is not None


def test_cleanup_attempts_every_child_and_preserves_primary_error():
    calls = []
    def fail(process):
        calls.append("first")
        raise RuntimeError("synthetic first cleanup failure")
    def succeed(process):
        calls.append("second")
    children = [(SimpleNamespace(cleanup=fail), None), (SimpleNamespace(cleanup=succeed), None)]
    error = AssertionError("original business assertion")
    cleanup_containers(children, error)
    assert calls == ["first", "second"]
    assert str(error) == "original business assertion" and error.__notes__
    with pytest.raises(ExceptionGroup):
        cleanup_containers(children)
    assert calls == ["first", "second", "first", "second"]


def test_cli_wait_timeout_still_removes_exact_owned_container(tmp_path):
    docker = FakeDocker()
    container = owned(tmp_path, docker)
    create(container)
    calls = []
    def wait(*, timeout):
        calls.append("wait")
        if len(calls) == 1:
            raise subprocess.TimeoutExpired("docker start", timeout)
        return 137
    process = SimpleNamespace(stdin=SimpleNamespace(close=lambda: None), poll=lambda: None, wait=wait)
    container.cleanup(process)
    assert len(calls) == 2 and container.record["status"] == "removed"
    assert container.record["cli_exit_code"] == 137


def test_already_absent_is_idempotent(tmp_path):
    docker = FakeDocker()
    container = owned(tmp_path, docker)
    create(container)
    container.cleanup()
    container.cleanup()
    assert container.record["status"] == "absent"
    assert sum(call[1] == "rm" for call in docker.calls) == 1


def test_main_gate_database_cannot_be_registered_for_disposal(tmp_path):
    with pytest.raises(ValueError, match="only disposable"):
        OwnedTestContainer(name="costflow-profile-gate-fe3-keep", image_id=IMAGE,
                           labels={}, purpose="policy", directory=tmp_path)


def test_unique_reservations_do_not_reuse_evidence(tmp_path):
    first, second = owned(tmp_path, FakeDocker()), owned(tmp_path, FakeDocker())
    assert first.path != second.path and first.cidfile != second.cidfile
    assert first.record["labels"] != second.record["labels"]


def test_optional_gate_source_and_run_are_bound_before_create(tmp_path, monkeypatch):
    monkeypatch.setenv("COSTFLOW_TEST_RUN_ID", "gate-candidate-01")
    monkeypatch.setenv("COSTFLOW_TEST_SOURCE_COMMIT", "e" * 40)
    container = owned(tmp_path, FakeDocker())
    saved = json.loads(container.path.read_text())
    assert saved["labels"]["costflow.test.source_commit"] == "e" * 40
    assert saved["labels"]["costflow.test.run_id"] == "gate-candidate-01"
    assert saved["labels"]["costflow.test.purpose"] == "policy"


def test_existing_cidfile_blocks_create_without_docker(tmp_path):
    docker = FakeDocker()
    container = owned(tmp_path, docker)
    container.cidfile.write_text(CID)
    with pytest.raises(RuntimeError, match="already attempted"):
        create(container)
    assert docker.calls == []


def test_uncertain_create_cannot_adopt_existing_same_name(tmp_path):
    docker = FakeDocker()
    other = owned(tmp_path, docker)
    create(other)
    container = owned(tmp_path, docker)
    def refuse_create(command, **kwargs):
        if command[1] == "create":
            return subprocess.CompletedProcess(command, 1, "", "name already in use")
        return docker(command, **kwargs)
    container.runner = refuse_create
    with pytest.raises(RuntimeError, match="identity mismatch"):
        create(container)
    with pytest.raises(ExceptionGroup):
        container.cleanup()
    assert not any(call[1] in ("start", "rm") for call in docker.calls)
    assert container.record["container_id"] is None


def test_lost_start_response_keeps_registered_identity_for_cleanup(tmp_path, monkeypatch):
    docker = FakeDocker()
    container = owned(tmp_path, docker)
    create(container)
    def popen(command, **kwargs):
        docker(command, **kwargs)
        raise OSError("lost start response")
    monkeypatch.setattr(subprocess, "Popen", popen)
    with pytest.raises(OSError):
        container.start_attached()
    assert container.record["status"] == "starting"
    with pytest.raises(RuntimeError, match="successful, unstarted"):
        container.start_attached()
    container.cleanup()
    assert container.record["status"] == "removed"


@pytest.mark.parametrize("change", ["seed-source", "seed-writable", "extra-bind", "extra-volume", "shared-volume", "public-port", "memory-cap", "cpu-cap"])
def test_recovery_configuration_mismatch_refuses_mutation(tmp_path, change):
    docker = FakeDocker()
    container = owned(tmp_path, docker, purpose="recovery")
    create(container)
    if change == "seed-source":
        docker.actual["mounts"][0]["Source"] = "other-seed"
    elif change == "seed-writable":
        docker.actual["mounts"][0]["RW"] = True
    elif change == "extra-bind":
        docker.actual["mounts"].append({"Type": "bind", "Source": "other", "Destination": "/other", "RW": False})
    elif change == "extra-volume":
        docker.actual["mounts"].append({"Type": "volume", "Source": "other", "Destination": "/other", "RW": True, "Name": "a" * 64})
    elif change == "shared-volume":
        docker.actual["mounts"][1]["Name"] = "existing-shared-data"
    elif change == "public-port":
        docker.actual["ports"]["5432/tcp"][0]["HostIp"] = "0.0.0.0"
    elif change == "memory-cap":
        docker.actual["memory"] = 0
    else:
        docker.actual["nano_cpus"] = 0
    with pytest.raises(ExceptionGroup):
        container.cleanup()
    assert not any(call[1] in ("start", "stop", "rm") for call in docker.calls)


def test_recovery_mount_order_and_ephemeral_port_change_are_not_identity_changes(tmp_path):
    docker = FakeDocker()
    container = owned(tmp_path, docker, purpose="recovery")
    create(container)
    docker.actual["mounts"].reverse()
    docker.actual["ports"]["5432/tcp"][0]["HostPort"] = "56789"
    container.cleanup()
    assert container.record["status"] == "removed"
    assert next(call for call in docker.calls if call[1] == "rm") == ["docker", "rm", "--force", CID]


@pytest.mark.parametrize("actual_source", ["C:\\Users\\test\\seed.txt", "/run/desktop/mnt/host/c/Users/test/seed.txt"])
def test_windows_seed_bind_matches_only_corresponding_desktop_path(tmp_path, actual_source):
    docker = FakeDocker()
    container = owned(tmp_path, docker, purpose="recovery")
    command = creation_command(container)
    command[command.index("--mount") + 1] = "type=bind,source=C:\\Users\\test\\seed.txt,target=/restore/input.dump,readonly"
    def runner(argv, **kwargs):
        result = docker(argv, **kwargs)
        if argv[1] == "create":
            docker.actual["mounts"][0]["Source"] = actual_source
        return result
    container.runner = runner
    container.create(command)
    container.cleanup()
    assert container.record["status"] == "removed"


def test_supervisor_reopens_same_guard_without_reinitializing(tmp_path, monkeypatch):
    monkeypatch.setenv("COSTFLOW_TEST_RUN_ID", "unit-run")
    monkeypatch.setenv("COSTFLOW_TEST_SOURCE_COMMIT", "f" * 40)
    docker = FakeDocker()
    container = owned(tmp_path, docker)
    create(container)
    before = container.path.read_bytes()
    reopened = OwnedTestContainer.from_record(container.path, root=tmp_path, run_id="unit-run",
                                               source_commit="f" * 40, runner=docker)
    assert container.path.read_bytes() == before
    assert reopened.path == container.path and reopened.record == container.record
    results = cleanup_recorded_containers(tmp_path, run_id="unit-run", source_commit="f" * 40, runner=docker)
    assert results == [{"container_id": CID, "status": "removed"}]
    assert sum(call[1] == "create" for call in docker.calls) == 1


@pytest.mark.parametrize("mismatch", ["root", "run", "source", "owner", "cidfile", "main-db"])
def test_supervisor_rejects_record_scope_mismatch_without_docker(tmp_path, monkeypatch, mismatch):
    monkeypatch.setenv("COSTFLOW_TEST_RUN_ID", "unit-run")
    monkeypatch.setenv("COSTFLOW_TEST_SOURCE_COMMIT", "f" * 40)
    docker = FakeDocker()
    container = owned(tmp_path, docker)
    root, run, source = tmp_path, "unit-run", "f" * 40
    if mismatch == "root":
        root = tmp_path.parent
    elif mismatch == "run":
        run = "other-run"
    elif mismatch == "source":
        source = "a" * 40
    else:
        if mismatch == "owner":
            container.record["labels"]["costflow.test.owner"] = "a" * 32
        elif mismatch == "cidfile":
            container.record["cidfile"] = str(tmp_path / "other.cid")
        else:
            container.record["name"] = "costflow-profile-gate-retained"
        container._save("reserved")
    with pytest.raises(ValueError):
        OwnedTestContainer.from_record(container.path, root=root, run_id=run, source_commit=source, runner=docker)
    assert docker.calls == []


def test_supervisor_bad_record_does_not_skip_other_owned_children(tmp_path, monkeypatch):
    monkeypatch.setenv("COSTFLOW_TEST_RUN_ID", "unit-run")
    monkeypatch.setenv("COSTFLOW_TEST_SOURCE_COMMIT", "f" * 40)
    docker = FakeDocker()
    first = owned(tmp_path, docker)
    second = owned(tmp_path, docker)
    first.record["source_commit"] = "a" * 40
    first._save("reserved")
    with pytest.raises(ExceptionGroup):
        cleanup_recorded_containers(tmp_path, run_id="unit-run", source_commit="f" * 40, runner=docker)
    assert json.loads(second.path.read_text())["status"] == "absent"
    assert not any(call[1] in ("start", "stop", "rm") for call in docker.calls)


def test_supervisor_unreadable_root_is_not_reported_as_empty_success(tmp_path, monkeypatch):
    original = Path.iterdir
    def denied(path):
        if path == tmp_path:
            raise PermissionError("synthetic root access failure")
        return original(path)
    monkeypatch.setattr(Path, "iterdir", denied)
    with pytest.raises(PermissionError):
        cleanup_recorded_containers(tmp_path, run_id="unit-run", source_commit="f" * 40)


def test_supervisor_unreadable_record_does_not_skip_other_records(tmp_path, monkeypatch):
    monkeypatch.setenv("COSTFLOW_TEST_RUN_ID", "unit-run")
    monkeypatch.setenv("COSTFLOW_TEST_SOURCE_COMMIT", "f" * 40)
    docker = FakeDocker()
    first, second = owned(tmp_path, docker), owned(tmp_path, docker)
    original = Path.read_text
    def denied(path, *args, **kwargs):
        if path == first.path:
            raise PermissionError("synthetic record access failure")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", denied)
    with pytest.raises(ExceptionGroup):
        cleanup_recorded_containers(tmp_path, run_id="unit-run", source_commit="f" * 40, runner=docker)
    assert json.loads(second.path.read_text())["status"] == "absent"


@pytest.mark.parametrize("option,value", [("--memory", "768m"), ("--cpus", "1")])
@pytest.mark.parametrize("change", ["missing", "wrong", "duplicate", "equals"])
def test_recovery_resource_options_fail_before_docker_create(tmp_path, option, value, change):
    docker = FakeDocker()
    container = owned(tmp_path, docker, purpose="recovery")
    command = creation_command(container)
    index = command.index(option)
    if change == "missing":
        del command[index:index + 2]
    elif change == "wrong":
        command[index + 1] = "0"
    elif change == "duplicate":
        command[index:index] = [option, value]
    else:
        command[index:index + 2] = [option + "=" + value]
    with pytest.raises(ValueError, match="resource limits changed"):
        container.recovery_runner(["docker", "run", "--detach", *command[2:]])
    assert not docker.calls
    assert container.record["status"] == "reserved"


def test_recovery_direct_create_requires_both_fixed_limits(tmp_path):
    docker = FakeDocker()
    container = owned(tmp_path, docker, purpose="recovery")
    command = creation_command(container)
    for option in ("--memory", "--cpus"):
        index = command.index(option)
        del command[index:index + 2]
    with pytest.raises(ValueError, match="resource limits changed"):
        container.create(command)
    assert not docker.calls
