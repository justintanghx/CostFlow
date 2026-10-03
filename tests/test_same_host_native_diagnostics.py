"""Offline orchestration/real client failures; no Docker or PostgreSQL qualification."""

import errno
import io
import json
import os
import signal
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_same_host_recovery_ci_proposal import native

PHASES = (
    "reviewed_authority", "root_route", "source_commit_tree", "new_output", "private_io_setup", "initial_resources",
    "initial_admission", "host_docker_path", "host_docker_version", "host_zstd_path", "host_zstd_version",
    "docker_backing", "fixed_synthetic_paths", "fixture_parent_selection", "fixture_create", "fixture_binding",
    "root_storage_binding", "cold_image_absence", "single_image_pull",
    "image_provenance", "public_defaults", "pinned_startup", "source_create", "source_container_identity", "source_isolation_resources",
    "source_ready", "source_role", "source_database", "source_seed", "source_oracle", "image_pg_dump_version",
    "fixture_dump", "fixture_dump_readback", "source_remove", "fixture_compress", "fixture_compressed_readback",
    "daily_precheck", "precheck_persist", "decoder_identity_read", "decode_budget", "bounded_decode",
    "positive_fresh_precheck", "positive_budget", "positive_spawn", "positive_flight", "positive_oracle_pause",
    "positive_controller_finish", "controller-loss_fresh_precheck", "controller-loss_budget", "controller-loss_spawn",
    "controller-loss_flight", "controller_loss_SIGKILL", "controller_loss_intrinsic_expiry",
    "controller_loss_owned_cleanup", "final_exact_name_absence", "receipt_write",
)


@pytest.fixture
def orchestration(tmp_path, monkeypatch):
    state, source, output = tmp_path / "state", tmp_path / "source", tmp_path / "receipt"
    monkeypatch.setattr(native, "STATE", state)
    monkeypatch.setattr(native, "SOURCE", source)
    monkeypatch.setattr(native.restore, "DIAGNOSTIC_STATE", state)
    class OfflinePaths:
        def __init__(self):
            self.state, self.source = state, source

        @classmethod
        def create(cls, stage, creation=None):
            stage("fixture_parent_selection", "filesystem")
            stage("fixture_create", "filesystem")
            state.mkdir(mode=0o700)
            source.mkdir(mode=0o700)
            stage("fixture_binding", "filesystem")
            return cls()

        def bind(self, *_):
            return nullcontext()

        def recheck(self):
            pass

        def record(self):
            return {"offline_mock_only": True, "production_paths_qualified": False}

    monkeypatch.setattr(native, "FixturePaths", OfflinePaths)
    monkeypatch.setattr(native, "reviewed_ci", lambda _: {"max_incremental_usd": 0})
    monkeypatch.setattr(native.os, "getuid", lambda: 0)
    monkeypatch.setattr(native.os, "geteuid", lambda: 0)
    monkeypatch.setattr(native.os, "chown", lambda *_: None)
    original_stat, original_fstat, original_access = os.stat, os.fstat, os.access

    def root_facts(info):
        facts = {key: getattr(info, key) for key in dir(info) if key.startswith("st_")}
        facts["st_uid"] = 0
        return SimpleNamespace(**facts)

    def as_root(path, *args, **kwargs):
        if str(path) == "/usr/bin/docker":
            path = "/usr/local/bin/docker"
        return root_facts(original_stat(path, *args, **kwargs))

    monkeypatch.setattr(native.os, "stat", as_root)
    monkeypatch.setattr(native.os, "fstat", lambda *args, **kwargs: root_facts(original_fstat(*args, **kwargs)))
    monkeypatch.setattr(native.os, "access", lambda path, mode: True if str(path) == "/usr/bin/docker" else original_access(path, mode))
    monkeypatch.setattr(native.subprocess, "check_output", lambda command: b"" if "--porcelain" in command else
        (("b" * 40 if "HEAD^{tree}" in command else "a" * 40) + "\n").encode())
    monkeypatch.setattr(native.restore, "_diagnostic_capacity", lambda: (8 * native.GIB, 20 * native.GIB, 0))
    root_device = original_stat(tmp_path).st_dev
    monkeypatch.setattr(native.restore, "_diagnostic_storage_binding", lambda **_: (("/", root_device, 1),))
    containers, children = {}, {}
    oracle = {"version": 150008, "rows": 37, "owner": "supabase_admin", "acl": "synthetic",
        "rls": True, "policy": "id > 0", "sequence": 41, "extensions": ["pgcrypto", "plpgsql"], "data_sha": "synthetic"}

    def command(command, **kwargs):
        if command[-1] == "--version":
            text = "pg_dump (PostgreSQL) 15.8" if "exec" in command else "synthetic tool version"
            return subprocess.CompletedProcess(command, 0, text, "")
        parts = command[5:]
        code, text, error = 0, "", ""
        if parts[0] == "info":
            text = json.dumps({"Driver": "overlay2", "DockerRootDir": "/var/lib/docker"})
        elif parts[:2] == ["image", "inspect"]:
            code, error = 1, "Error response from daemon: No such image: " + parts[-1]
        elif parts[0] == "exec":
            text = json.dumps(oracle) if parts[-1] == native.ORACLE else ""
        elif parts[0] == "inspect":
            text = json.dumps({"Id": parts[-1], "Image": native.IMAGE_ID, "State": {"Running": False, "OOMKilled": False}})
        elif parts[0] == "rm":
            containers.pop(parts[-1], None)
        elif parts[0] == "ps":
            selected = parts[-1].removeprefix("name=^/").removesuffix("$")
            text = "\n".join(cid for cid, name in containers.items() if name == selected)
        return subprocess.CompletedProcess(command, code, text, error)

    monkeypatch.setattr(native.restore, "_diagnostic_run", command)
    monkeypatch.setattr(native.restore, "_image_provenance", lambda **_: (native.IMAGE_ID, [native.IMAGE]))
    monkeypatch.setattr(native.restore, "_diagnostic_image_defaults", lambda _: {})
    monkeypatch.setattr(native.restore, "_diagnostic_startup", lambda **_: ["--signal=TERM", "--kill-after=5s", "180s", "docker-entrypoint.sh", "postgres", "-D", "/etc/postgresql"])
    for name in ("_verify_container_identity", "_verify_resource_limits", "_verify_diagnostic_isolation", "_wait_ready",
                 "_verify_restore_role", "_create_restore_database"):
        monkeypatch.setattr(native.restore, name, lambda **_: None)

    def create(**kwargs):
        cid = "1" * 64
        containers[cid] = kwargs["container_name"]
        return cid

    monkeypatch.setattr(native.restore, "_create_container", create)

    def stream(command, path, *, tool, diagnostics, **kwargs):
        diagnostics.stage("fixture_dump" if tool == "pg_dump" else "fixture_compress", tool)
        path.write_bytes(b"PGDMP-offline-orchestration" if tool == "pg_dump" else b"\x28\xb5\x2f\xfd-offline")
        path.chmod(0o600)

    monkeypatch.setattr(native, "fixture_stream", stream)
    monkeypatch.setattr(native.daily, "diagnose", lambda _: {"status": "diagnostic_observation",
        "selected": {"name": "synthetic.dump.zst", "sha256": "c" * 64, "bytes": 12, "format": "zstd_magic"}})
    monkeypatch.setattr(native.daily.preflight, "observe", lambda: {})

    def helper(arguments, *, stdout, **kwargs):
        if arguments[0] == "--same-host-decode":
            raw = (state / "fixture.dump").read_bytes()
            dump = state / "decoded-synthetic.dump"
            dump.write_bytes(raw)
            dump.chmod(0o600)
            result = {"status": "decoded_source_bound", "decoded_basename": dump.name,
                "decoded_sha256": native.hashlib.sha256(raw).hexdigest(), "decoded_bytes": len(raw)}
        else:
            (state / "decoded-synthetic.dump").unlink()
            containers.pop("3" * 64, None)
            result = {"status": "owned_cleanup_passed"}
        stdout.write(json.dumps(result))
        return 0

    monkeypatch.setattr(native.restore, "main", helper)

    class Child:
        returncode = None

        def __init__(self, phase):
            self.phase, self.pid = phase, 900001 if phase == "positive" else 900002

        def poll(self):
            return self.returncode

        def wait(self, timeout):
            if self.returncode is None:
                self.returncode = 0
                containers.pop("2" * 64, None)
            return self.returncode

        def kill(self):
            self.returncode = -signal.SIGKILL

    def spawn(program, private):
        phase = "positive" if "synthetic-positive" in program else "controller-loss"
        trial_sha = native.hashlib.sha256((state / (phase + "-budget.json")).read_bytes()).hexdigest()
        cid = ("2" if phase == "positive" else "3") * 64
        containers[cid] = native.restore.CONTAINER_PREFIX + "20261003t000000z-synthetic-" + phase
        native.write_private(state / ("flight-" + trial_sha + ".json"),
            {"container_id": cid, "isolation_and_resource_limits_verified": True})
        native.write_private(state / (phase + "-diagnostics.json"), {"schema": "costflow.synthetic_stage_diagnostics.v1",
            "events": [], "last_stage": "controller_psql"})
        child = Child(phase)
        children[child.pid] = child
        return child, io.BytesIO(), io.BytesIO()

    monkeypatch.setattr(native, "spawn_controller", spawn)
    # BytesIO has no fstat FD; use real private TemporaryFiles for collection.
    original_spawn = spawn

    def spawn_files(program, private):
        child, _, _ = original_spawn(program, private)
        return child, native.tempfile.TemporaryFile(dir=private), native.tempfile.TemporaryFile(dir=private)

    monkeypatch.setattr(native, "spawn_controller", spawn_files)
    monkeypatch.setattr(native.os, "kill", lambda pid, sig: children[pid].kill() if sig == signal.SIGKILL else None)
    original_read_text = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda path, *args, **kwargs: "State:\tT (stopped)\n" if str(path).startswith("/proc/") else original_read_text(path, *args, **kwargs))
    args = SimpleNamespace(output=output, source_commit="a" * 40, source_tree="b" * 40)
    return args, output, containers


def test_offline_orchestration_reaches_every_declared_phase(orchestration, monkeypatch):
    args, output, _ = orchestration
    stages = []
    original = native.Diagnostics.stage

    def track(self, stage, tool="python"):
        stages.append(stage)
        return original(self, stage, tool)

    monkeypatch.setattr(native.Diagnostics, "stage", track)
    assert native.run(args) == 0
    assert set(PHASES) <= set(stages)
    assert native.validate(output)["status"] == "passed"


@pytest.mark.parametrize("phase", PHASES)
def test_each_orchestration_early_stop_has_phase_tool_exception_errno(orchestration, monkeypatch, capsys, phase):
    args, output, _ = orchestration
    original = native.Diagnostics.stage
    injected = False

    def fault(self, stage, tool="python"):
        nonlocal injected
        original(self, stage, tool)
        if stage == phase and not injected:
            injected = True
            raise FileNotFoundError(errno.ENOENT, "never-record-this-message-or-argv")

    monkeypatch.setattr(native.Diagnostics, "stage", fault)
    assert native.run(args) == 2
    if (output / "receipt.json").exists():
        result = json.loads((output / "receipt.json").read_bytes())
        failure = result["diagnostics"]["primary_failure"]
        assert len((output / "receipt.json").read_bytes()) <= native.TEXT_MAX
    else:
        failure = json.loads(capsys.readouterr().out)["failure"]
    assert injected and failure["stage"] == phase and failure["tool"]
    assert failure["exception_type"] == "FileNotFoundError" and failure["errno"] == errno.ENOENT
    assert "never-record" not in json.dumps(failure)


def test_cleanup_failure_is_located_without_overwriting_original_work_failure(orchestration, monkeypatch):
    args, output, _ = orchestration
    original_stage = native.Diagnostics.stage
    active = ""

    def stage(self, name, tool="python"):
        nonlocal active
        active = name
        original_stage(self, name, tool)
        if name == "source_oracle":
            raise ValueError("never-record-private-work-error")

    def identity(**kwargs):
        if active == "final_owned_cleanup":
            raise PermissionError(errno.EACCES, "never-record-private-cleanup-error")

    monkeypatch.setattr(native.Diagnostics, "stage", stage)
    monkeypatch.setattr(native.restore, "_verify_container_identity", identity)
    assert native.run(args) == 2
    result = native.validate(output)
    assert result["status"] == "cleanup_incomplete" and result["owned_container_cleanup"] is False
    assert result["diagnostics"]["primary_failure"]["stage"] == "source_oracle"
    assert any(item.get("stage") == "final_owned_cleanup" and item.get("exception_type") == "PermissionError"
        and item.get("errno") == errno.EACCES for item in result["diagnostics"]["events"])


@pytest.mark.parametrize("error", [PermissionError(errno.EACCES, "PRIVATE_ERROR_ARGUMENT"),
    OSError(errno.ENOSPC, "PRIVATE_ERROR_ARGUMENT"), KeyError("PRIVATE_ERROR_ARGUMENT"),
    TypeError("PRIVATE_ERROR_ARGUMENT"), subprocess.TimeoutExpired(["PRIVATE_COMMAND_ARGUMENT"], 30)])
def test_post_startup_exception_types_and_errnos_are_not_flattened(orchestration, monkeypatch, error):
    args, output, _ = orchestration
    original = native.Diagnostics.stage
    fired = False

    def stage(self, name, tool="python"):
        nonlocal fired
        original(self, name, tool)
        if name == "precheck_persist" and not fired:
            fired = True
            raise error

    monkeypatch.setattr(native.Diagnostics, "stage", stage)
    assert native.run(args) == 2
    record = native.validate(output)
    failure = record["diagnostics"]["primary_failure"]
    assert failure["stage"] == "precheck_persist" and failure["exception_type"] == type(error).__name__
    assert failure["errno"] == (error.errno if isinstance(error, OSError) else None)
    assert record["checks"]["supabase_150008_startup"] and record["owned_container_cleanup"]
    assert "PRIVATE_ERROR_ARGUMENT" not in json.dumps(record) and "PRIVATE_COMMAND_ARGUMENT" not in json.dumps(record)


def test_daily_missing_selection_keeps_exact_leaf_failure_in_receipt(orchestration, monkeypatch):
    args, output, _ = orchestration
    monkeypatch.setattr(native.daily, "diagnose", lambda _: {"status": "partial_observation",
        "failure": {"phase": "leaf_open", "errno": errno.EACCES, "component_index": 4}})
    assert native.run(args) == 2
    record = native.validate(output)
    assert record["error_code"] == "ci_daily_precheck_not_selected"
    assert record["diagnostics"]["primary_failure"]["stage"] == "daily_precheck"
    assert record["source_daily_precheck"]["failure"]["errno"] == errno.EACCES


def test_unsafe_fixture_parent_blocks_before_any_image_pull(orchestration, monkeypatch):
    args, output, _ = orchestration
    def reject(stage, creation=None):
        stage("fixture_parent_selection", "filesystem")
        raise native.FixturePathRejected("ci_fixture_no_safe_existing_parent")
    monkeypatch.setattr(native.FixturePaths, "create", reject)
    assert native.run(args) == 2
    record = native.validate(output)
    assert record["image_pull_attempts"] == 0 and record["checks"] == {}
    assert record["diagnostics"]["primary_failure"]["stage"] == "fixture_parent_selection"
    assert record["diagnostics"]["primary_failure"]["error_code"] == "ci_fixture_no_safe_existing_parent"


def test_child_rejected_fixture_reports_fixed_facts_without_writing_unbound_path(tmp_path, capsys):
    evidence = tmp_path / "must-not-write.json"
    code = native.controller_entry([], "synthetic-controller", "positive", evidence, {"schema": "unsafe"})
    result = json.loads(capsys.readouterr().out)
    assert code == 2 and not evidence.exists()
    assert result["stage"] == "controller_fixture_binding" and result["exception_type"] == "FixturePathRejected"
    assert result["error_code"] == "ci_fixture_child_binding_required" and result["errno"] is None


@pytest.mark.parametrize("safe", [True, False])
def test_parent_collects_only_closed_child_binding_failure(tmp_path, safe):
    child = SimpleNamespace(returncode=2)
    record = {}
    diagnostics = native.Diagnostics(record)
    payload = {"schema": "costflow.synthetic_child_binding_failure.v1", "stage": "controller_fixture_binding",
        "tool": "filesystem", "exception_type": "FixturePathRejected", "errno": None, "error_code": "ci_fixture_child_binding_required"}
    if not safe:
        payload["unapproved_message"] = "PRIVATE_MESSAGE_NEVER_RETAIN"
    with native.tempfile.TemporaryFile(dir=tmp_path) as out, native.tempfile.TemporaryFile(dir=tmp_path) as err:
        out.write(json.dumps(payload).encode())
        out.flush()
        native.collect_controller("positive", child, out, err, tmp_path / "missing.json", record, diagnostics)
    result = record["controllers"]["positive"]
    assert ("fixture_binding_failure" in result) is safe
    assert "PRIVATE_MESSAGE" not in json.dumps(record)


def test_all_reviewed_resource_and_artifact_bounds_match_original_run():
    original = json.loads((native.ROOT / "docs/rehearsal/same-host-native-attempt-20261003/receipt.json").read_bytes())["plan"]
    current = native.plan()
    for key, value in original.items():
        if key != "activation_disabled":
            assert current[key] == value, key


@pytest.mark.parametrize("tool,program,code", [
    ("pg_dump", "import sys;sys.stderr.write('pg_dump: synthetic permission denied\\n');sys.exit(2)", "ci_pg_dump_exit_failed"),
    ("zstd", "import time;time.sleep(5)", "ci_zstd_timeout"),
    ("zstd", "import os;os.write(2,b'x'*131072)", "ci_zstd_stderr_limit"),
    ("pg_dump", "import sys;sys.stdout.buffer.write(b'x'*(9*1024**2));sys.stdout.flush()", "ci_pg_dump_exit_failed"),
])
def test_real_bounded_client_nonzero_timeout_and_stream_limits(tmp_path, tool, program, code):
    record = {}
    diagnostics = native.Diagnostics(record)
    with pytest.raises(native.restore.RestoreFailure, match=code):
        native.fixture_stream([sys.executable, "-I", "-B", "-c", program], tmp_path / "dump",
            tool=tool, timeout=0.4, private=tmp_path, capacity=lambda: None, diagnostics=diagnostics)
    events = diagnostics.data["events"]
    command = next(item for item in events if item["kind"] == "command")
    assert command["tool"] == tool and command["exit_code"] is not None
    assert len(command.get("stderr", "").encode()) <= native.STDERR_MAX
    assert diagnostics.data["primary_failure"]["stage"] in ("fixture_dump", "fixture_compress")
    assert (tmp_path / "dump").stat().st_size <= 8 * native.MIB


def test_real_missing_executable_reports_errno_and_no_command_or_exception_args(tmp_path):
    record = {}
    diagnostics = native.Diagnostics(record)
    with pytest.raises(FileNotFoundError):
        native.fixture_stream([str(tmp_path / "missing-private-argv")], tmp_path / "dump", tool="zstd",
            timeout=1, private=tmp_path, capacity=lambda: None, diagnostics=diagnostics)
    failure = diagnostics.data["primary_failure"]
    assert failure["errno"] == errno.ENOENT and failure["exception_type"] == "FileNotFoundError"
    assert "missing-private-argv" not in json.dumps(record)


def test_real_output_permission_error_is_located_before_process_launch(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    record = {}
    diagnostics = native.Diagnostics(record)
    try:
        with pytest.raises(PermissionError):
            native.fixture_stream([sys.executable, "-c", "pass"], locked / "dump", tool="pg_dump",
                timeout=1, private=tmp_path, capacity=lambda: None, diagnostics=diagnostics)
    finally:
        locked.chmod(0o700)
    assert record["diagnostics"]["primary_failure"]["errno"] == errno.EACCES
    assert record["diagnostics"]["primary_failure"]["stage"] == "fixture_dump"


def test_controller_caught_restore_failure_keeps_atomic_stage_and_safe_stderr(tmp_path, monkeypatch):
    path = tmp_path / "child-diagnostics.json"

    def client(command, *, synthetic_observer=None, **kwargs):
        synthetic_observer(returncode=1, stderr=b"pg_restore: synthetic missing role", stderr_bytes=33, error=None)
        return subprocess.CompletedProcess(command, 1, "", "pg_restore: synthetic missing role")

    def helper(arguments, *, stdout, **kwargs):
        native.restore._diagnostic_run(["docker", "exec", "1" * 64, "pg_restore"], timeout=1)
        stdout.write(json.dumps({"status": "blocked", "failure_stage": "pg_restore", "exception_type": "RestoreFailure",
            "errno": None, "error_code": "diagnostic_restore_failed_missing_role"}))
        return 2

    monkeypatch.setattr(native.restore, "_diagnostic_run", client)
    monkeypatch.setattr(native.restore, "main", helper)
    assert native.controller_entry([], "synthetic-run-id", "controller-loss", path) == 2
    result = native.read_private(path, native.DIAGNOSTICS_MAX)
    assert result["primary_failure"]["stage"] == "pg_restore" and result["helper_exit_code"] == 2
    assert any(item.get("exit_code") == 1 and "missing role" in item.get("stderr", "") for item in result["events"])
    assert not path.with_suffix(".pending").exists()


def test_retained_client_observer_records_actual_nonzero_and_bounded_stderr(tmp_path):
    record = {}
    diagnostics = native.Diagnostics(record)
    diagnostics.stage("source_client", "pg_dump")
    result = native.restore._diagnostic_run([sys.executable, "-I", "-B", "-c",
        "import sys;sys.stderr.write('pg_dump: synthetic failure\\n');sys.exit(7)"],
        private_dir=tmp_path, check_capacity=lambda: None, env={"PATH": "/usr/bin:/bin"}, timeout=2,
        synthetic_observer=diagnostics.observer("pg_dump"))
    assert result.returncode == 7
    event = record["diagnostics"]["events"][-1]
    assert event["exit_code"] == 7 and "synthetic failure" in event["stderr"]


def test_retained_client_observer_records_output_limit_before_private_files_close(tmp_path):
    record = {}
    diagnostics = native.Diagnostics(record)
    diagnostics.stage("source_client", "pg_restore")
    with pytest.raises(native.restore.RestoreFailure, match="diagnostic_command_output_limit"):
        native.restore._diagnostic_run([sys.executable, "-I", "-B", "-c",
            "import os;os.write(2,b'x'*65536)"], private_dir=tmp_path, check_capacity=lambda: None,
            env={"PATH": "/usr/bin:/bin"}, timeout=2, synthetic_observer=diagnostics.observer("pg_restore"))
    event = record["diagnostics"]["events"][-1]
    assert event["exception_type"] == "RestoreFailure" and event["stderr_bytes"] == 65536
    assert len(event["stderr"]) == 4096 and event["stderr_capture_truncated"]


def test_allowlisted_stderr_does_not_expose_credentials_or_unapproved_tool_output():
    assert "synthetic permission denied" in native.safe_stderr("pg_dump", b"pg_dump: synthetic permission denied")["stderr"]
    for raw in (b"TOKEN=private-value", b"Authorization: Bearer private-value", b"postgres://user:pw@host/db"):
        result = native.safe_stderr("zstd", raw)
        assert result["stderr_policy"] == "credential_pattern_suppressed" and "stderr" not in result
    assert "stderr" not in native.safe_stderr("docker", b"PRIVATE_DATA")


def test_diagnostic_bound_retains_primary_failure_and_latest_command():
    record = {}
    diagnostics = native.Diagnostics(record)
    diagnostics.stage("fixture_dump", "pg_dump")
    diagnostics.fail(PermissionError(errno.EACCES, "private exception text"))
    for _ in range(200):
        diagnostics.observer("pg_dump")(returncode=2, stderr=b"x" * 4096, stderr_bytes=9999, error=None)
    result = diagnostics.bounded()
    assert len(json.dumps(result, ensure_ascii=True).encode("ascii")) <= native.DIAGNOSTICS_MAX
    assert result["primary_failure"]["errno"] == errno.EACCES and result["events_dropped"] > 0
    assert result["events"][-1]["exit_code"] == 2 and result["events"][-1]["stderr_capture_truncated"]
