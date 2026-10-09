"""Offline carrier contracts: no Tencent, Docker or production file access."""

import base64
import io
import json
import re
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from scripts import cloud_dev
from scripts import phase9_local_dump_restore as retained
from scripts import same_host_restore_carrier as packet
from scripts import tencent_tat_restore as adapter


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    import socket
    def forbidden(*_args, **_kwargs):
        pytest.fail("network forbidden in carrier contracts")
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)


def private_binding():
    _, manifest = packet.package()
    return {"schema": "costflow.same_host_restore_binding.v1", "command_id": "cmd-test900a",
            "instance_id": "lhins-test900a", "manifest_sha256": packet.digest(manifest), "input_sha256": "a" * 64,
            "execution_enabled": True, "owner_approved": True, "native_tat_termination_qualified": True,
            "qualification_reference": "synthetic-test-only"}


class Clock:
    mono, boot, wall = 10000.0, 20000.0, 1791298800.0
    def sleep(self, seconds):
        self.mono += seconds
        self.boot += seconds
        self.wall += seconds


@pytest.fixture
def clock(monkeypatch):
    value = Clock()
    monkeypatch.setattr(adapter.report.time, "monotonic", lambda: value.mono)
    monkeypatch.setattr(adapter.report.time, "time", lambda: value.wall)
    monkeypatch.setattr(adapter.report.time, "clock_gettime_ns", lambda _clock: int(value.boot * 10**9))
    monkeypatch.setattr(adapter.report.Guard, "clock_id", lambda _self: "b" * 64)
    return value


class Request:
    def from_json_string(self, raw):
        self.payload = json.loads(raw)


MODELS = NS(**{action + "Request": Request for action in
               ("DescribeCommands", "InvokeCommand", "DescribeInvocationTasks")})


class Client:
    def __init__(self, binding, protocol, responses):
        self.binding, self.protocol, self.responses = binding, protocol, iter(responses)
        self.calls = []
    def call(self, action, request):
        assert request.payload == self.binding.payload(action)
        self.protocol.consume()  # The real SDK consumes immediately before send.
        self.calls.append((action, request.payload))
        if action == "DescribeCommands":
            command = NS(**self.binding.settings, CommandId=self.binding.command,
                         DefaultParameters="", DefaultParameterConfs=[])
            return NS(TotalCount=1, CommandSet=[command])
        if action == "InvokeCommand":
            response = getattr(self, "invoke_response", NS(InvocationId="inv-synthetic900"))
        else:
            response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response
    def DescribeCommands(self, request):
        return self.call("DescribeCommands", request)
    def InvokeCommand(self, request):
        return self.call("InvokeCommand", request)
    def DescribeInvocationTasks(self, request):
        return self.call("DescribeInvocationTasks", request)


def task(binding, *, status="SUCCESS", clean=True):
    output = {"schema": "costflow.same_host_restore_carrier_result.v1", "status": "batch_passed",
              "cleanup_verified": clean, "manifest_sha256": binding.hashes["manifest_sha256"],
              "input_sha256": binding.hashes["input_sha256"], "elapsed_seconds": 125,
              "total_seconds": 900, "production_modified": False, "complete_recovery_qualified": False,
              "native_qualification_inferred": False}
    result = NS(ExitCode=0, Dropped=0, OutputUrl="", OutputUploadCOSErrorInfo="",
                Output=base64.b64encode(packet.canonical(output)).decode())
    value = NS(InvocationId="inv-synthetic900", InvocationTaskId="invt-synthetic900", CommandId=binding.command,
               InstanceId=binding.instance, TaskStatus=status, CommandDocument=NS(**binding.settings), TaskResult=result)
    return NS(TotalCount=1, InvocationTaskSet=[value])


def protocol(binding, guard=None):
    return adapter.report.Protocol(binding, deadline=adapter.report.time.monotonic() + 900, max_polls=180,
                                   deadline_provider=None if guard is None else guard.operation_deadline)


def test_code_packet_deterministic_closed_and_identity_free(tmp_path):
    first, manifest = packet.package()
    assert packet.package() == (first, manifest)
    with tarfile.open(fileobj=io.BytesIO(first)) as archive:
        assert archive.getnames() == sorted([*packet.FILES, "manifest.json"])
        for member in archive:
            assert member.isfile() and member.uid == member.gid == member.mtime == 0
            assert member.mode == 0o644 and not member.uname and not member.gname
        helper = archive.extractfile("scripts/phase9_local_dump_restore.py").read()
        assert b"DIAGNOSTIC_INSTANCE = None" in helper and b"lhins-aj1j9uqu" not in first
        build_helper = archive.extractfile("scripts/service_build_inputs.py").read()
        source = (packet.ROOT / "scripts/service_build_inputs.py").read_bytes()
        assert build_helper == source
        row = next(item for item in packet.strict(manifest)["files"] if item["path"] == "scripts/service_build_inputs.py")
        assert row == {"path": "scripts/service_build_inputs.py", "bytes": len(source),
                       "sha256": packet.digest(source), "source_sha256": packet.digest(source)}
        assert re.search(rb"(?:lhins-|cmd-|qcs::|AKID)[A-Za-z0-9_-]+", first) is None
        archive.extractall(tmp_path, filter="data")
    probe = """
import os, sys
from pathlib import Path
assert sys.flags.isolated and sys.flags.dont_write_bytecode and sys.flags.no_site
def inert_import(event, args):
    if event in {"subprocess.Popen", "os.system", "os.posix_spawn", "socket.connect", "socket.bind",
                 "os.mkdir", "os.remove", "os.rename"}:
        raise AssertionError("import attempted execution or mutation: " + event)
    if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
        raise AssertionError("import attempted file write")
sys.addaudithook(inert_import)
root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root))
from scripts import phase9_local_dump_restore as m, ops_backup_daily_diagnostics
from scripts import server_rebuild_reference as reference, service_build_inputs as build
assert m.DIAGNOSTIC_INSTANCE is None
assert Path(reference.__file__).resolve() == root / "scripts/server_rebuild_reference.py"
assert Path(build.__file__).resolve() == root / "scripts/service_build_inputs.py"
assert Path(reference.service_inputs.__file__).resolve() == Path(build.__file__).resolve()
"""
    completed = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", probe, str(tmp_path)],
                               capture_output=True, timeout=10)
    assert completed.returncode == 0, completed.stderr
    assert not list(tmp_path.rglob("__pycache__"))


def test_fixed_command_small_and_has_no_parameters_or_data(tmp_path):
    _, raw = packet.package()
    settings, hashes = packet.definition(packet.strict(raw))
    body = base64.b64decode(settings["Content"])
    assert hashes["content_bytes"] == len(body) and hashes["base64_bytes"] < 64 * 1024
    assert packet.digest(body) == hashes["content_sha256"]
    assert settings["Timeout"] == 900 and settings["EnableParameter"] is False
    assert settings["Username"] == "root" and settings["WorkingDirectory"] == "/"
    assert settings["OutputCOSBucketUrl"] == settings["OutputCOSKeyPrefix"] == ""
    assert b"--foreground --signal=TERM --kill-after=90s 810s" in body
    assert b"--input-sha256 " + b"0" * 64 in body and b"{{" not in body
    completed = subprocess.run(["/bin/sh", "-n"], input=body, capture_output=True, timeout=5)
    assert completed.returncode == 0


@pytest.fixture
def extracted_packet(tmp_path, monkeypatch):
    payload, raw = packet.package()
    manifest_sha = packet.digest(raw)
    state = tmp_path / "state"
    root = state / "helper-source" / ("packet-" + manifest_sha)
    root.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
        archive.extractall(root, filter="data")
    monkeypatch.setattr(packet, "STATE", state)
    monkeypatch.setattr(packet, "ROOT", root)
    # Logic-only fixtures: real root ownership/native permission remains a gate.
    monkeypatch.setattr(packet, "checked_file", lambda path, _maximum, **_kwargs: path.read_bytes())
    return root, manifest_sha


@pytest.mark.parametrize("change", ["code", "build_helper", "manifest", "extra_file", "cache_symlink", "extra_directory"])
def test_packet_validation_rejects_mutation_and_unverified_import_paths(extracted_packet, change):
    root, manifest_sha = extracted_packet
    assert packet.verify_package(manifest_sha)["policy"]["apply_enabled"] is False
    if change in {"code", "build_helper", "manifest"}:
        name = {"code": "scripts/staging_restore_binding.py", "build_helper": "scripts/service_build_inputs.py",
                "manifest": "manifest.json"}[change]
        with (root / name).open("ab") as output:
            output.write(b"\n")
    if change == "extra_file":
        (root / "scripts/__init__.py").write_text("raise RuntimeError('forbidden')")
    if change == "cache_symlink":
        (root / "scripts/__pycache__").symlink_to(root.parent, target_is_directory=True)
    if change == "extra_directory":
        (root / "other").mkdir()
    with pytest.raises(packet.CarrierError):
        packet.verify_package(manifest_sha)


def test_missing_build_helper_rejects_package_and_isolated_reference_import(extracted_packet):
    root, manifest_sha = extracted_packet
    helper = root / "scripts/service_build_inputs.py"
    helper.unlink()
    with pytest.raises(FileNotFoundError) as missing:
        packet.verify_package(manifest_sha)
    assert Path(missing.value.filename) == helper
    probe = "import sys;sys.path.insert(0,sys.argv[1]);from scripts import server_rebuild_reference"
    result = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", probe, str(root)],
                            capture_output=True, timeout=10)
    assert result.returncode != 0 and str(helper).encode() in result.stderr
    assert b"FileNotFoundError" in result.stderr
    assert not list(root.rglob("__pycache__"))


@pytest.mark.parametrize("apply", [False, True])
def test_launcher_defaults_and_missing_native_qualification_never_read_batch(extracted_packet, monkeypatch, apply):
    root, manifest_sha = extracted_packet
    input_path = root.parent / "restore-input.json"
    record = {"schema": "costflow.same_host_restore_launch.v1", "apply_enabled": apply,
              "native_tat_termination_qualified": False, "qualification_reference": None,
              "instance_id": None, "batch_sha256": None}
    raw = packet.canonical(record)
    input_path.write_bytes(raw)
    monkeypatch.setattr(packet, "INPUT", input_path)
    monkeypatch.setattr(packet.os, "getuid", lambda: 0)
    monkeypatch.setattr(packet.os, "geteuid", lambda: 0)
    monkeypatch.setattr(packet.sys, "dont_write_bytecode", True)
    monkeypatch.setattr(packet, "original_start", lambda _argv: (packet.time.monotonic(), 0))
    monkeypatch.setattr(retained, "_batch_main", lambda *_args, **_kwargs: pytest.fail("native gate blocks batch"))
    if apply:
        with pytest.raises(packet.CarrierError, match="native_qualification_required"):
            packet.launch(manifest_sha, packet.digest(raw))
    else:
        assert packet.launch(manifest_sha, packet.digest(raw))["status"] == "planned"


def test_native_local_timeout_parent_clock_is_read_without_restore():
    source = Path(packet.__file__)
    probe = ("import importlib.util,json,sys; s=importlib.util.spec_from_file_location('packet',sys.argv[1]);"
             "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
             "origin,_=m.original_start(sys.argv[2:]);assert 0<=m.time.monotonic()-origin<5")
    arguments = ["/usr/bin/timeout", "--foreground", "--signal=TERM", "--kill-after=90s", "810s",
                 sys.executable, "-I", "-B", "-c", probe, str(source)]
    # Expected argv must include itself. Read the exact parent's cmdline inside
    # the child, then original_start independently verifies executable + birth.
    probe = probe.replace("sys.argv[2:]", "(m.Path('/proc')/str(m.os.getppid())/'cmdline').read_bytes().decode().split('\\0')[:-1]")
    arguments[-2] = probe
    completed = subprocess.run(arguments, capture_output=True, timeout=10)
    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize("change", ["execution_enabled", "owner_approved", "native_tat_termination_qualified"])
def test_all_apply_defaults_block(change):
    record = private_binding()
    record[change] = False
    with pytest.raises(adapter.report.ReportError, match="ReportActivationBlocked"):
        adapter.FixedBinding(record)


@pytest.mark.parametrize("command", ["cmd-580w5nc8", adapter.report.COMMAND])
def test_consumed_report_or_backup_command_is_never_reused(command):
    record = private_binding()
    record["command_id"] = command
    with pytest.raises(adapter.report.ReportError):
        adapter.FixedBinding(record)


def test_success_after_90_seconds_is_same_invocation_and_one_shot(tmp_path, clock):
    binding = adapter.FixedBinding(private_binding())
    with adapter.OneShotGuard(binding, state_dir=tmp_path / "ledger") as guard:
        p = protocol(binding)
        responses = [task(binding, status="RUNNING") for _ in range(26)] + [task(binding)]
        client = Client(binding, p, responses)
        result = adapter.collect(client, MODELS, p, guard, binding, sleeper=clock.sleep)
        assert result["status"] == "batch_passed" and clock.mono == 10130
        assert sum(action == "InvokeCommand" for action, _ in client.calls) == 1
        assert {payload["Filters"][2]["Values"][0] for action, payload in client.calls
                if action == "DescribeInvocationTasks"} == {"inv-synthetic900"}
        with pytest.raises(adapter.report.ReportError, match="UnresolvedSubmission"):
            adapter.collect(client, MODELS, p, guard, binding)
    clock.sleep(3601)
    with adapter.OneShotGuard(binding, state_dir=tmp_path / "ledger") as guard:
        with pytest.raises(adapter.report.ReportError, match="UnresolvedSubmission"):
            guard.reserve()


def test_local_http_loss_preserves_invocation_and_original_deadline(tmp_path, clock):
    binding = adapter.FixedBinding(private_binding())
    with adapter.OneShotGuard(binding, state_dir=tmp_path / "ledger") as guard:
        p = protocol(binding)
        client = Client(binding, p, [task(binding, status="RUNNING"), TimeoutError("synthetic secret")])
        with pytest.raises(TimeoutError):
            adapter.collect(client, MODELS, p, guard, binding, sleeper=clock.sleep)
        original = guard.record.copy()
        assert not original["terminal"] and original["invocation_id"] == "inv-synthetic900"
    clock.sleep(120)
    with adapter.OneShotGuard(binding, state_dir=tmp_path / "ledger") as guard:
        p = protocol(binding)
        client = Client(binding, p, [task(binding)])
        assert adapter.collect(client, MODELS, p, guard, binding, observe=True)["status"] == "batch_passed"
        assert not any(action == "InvokeCommand" for action, _ in client.calls)
        assert guard.record["deadline_boottime_ns"] == original["deadline_boottime_ns"]
        assert p.deadline == 10900


def test_lost_invoke_response_never_reinvokes_or_observes_unknown_id(tmp_path, clock):
    binding = adapter.FixedBinding(private_binding())
    with adapter.OneShotGuard(binding, state_dir=tmp_path / "ledger") as guard:
        p = protocol(binding)
        client = Client(binding, p, [])
        client.invoke_response = TimeoutError("synthetic")
        with pytest.raises(TimeoutError):
            adapter.collect(client, MODELS, p, guard, binding)
        assert not guard.record["terminal"] and guard.record["invocation_id"] is None
        for observe in (True, False):
            with pytest.raises(adapter.report.ReportError, match="UnresolvedSubmission"):
                adapter.collect(client, MODELS, p, guard, binding, observe=observe)
        assert sum(action == "InvokeCommand" for action, _ in client.calls) == 1


@pytest.mark.parametrize("field", ["invocation", "task", "output"])
def test_credential_values_cannot_enter_identifiers_or_published_result(tmp_path, clock, field):
    binding = adapter.FixedBinding(private_binding())
    secret = "SYNTHETIC_PRIVATE_KEY"
    response = task(binding)
    if field == "task":
        response.InvocationTaskSet[0].InvocationTaskId = secret
    if field == "output":
        secret = binding.hashes["input_sha256"]  # Even coincidental substring disclosure blocks.
    with adapter.OneShotGuard(binding, state_dir=tmp_path / "ledger") as guard:
        p = protocol(binding)
        client = Client(binding, p, [response])
        if field == "invocation":
            client.invoke_response = NS(InvocationId=secret)
        with pytest.raises(adapter.report.ReportError) as error:
            adapter.collect(client, MODELS, p, guard, binding, secrets=(secret,))
        assert secret not in json.dumps(adapter.report.safe_error(error.value, (secret,)))
        if field in {"invocation", "task"}:
            assert secret not in json.dumps(guard.record)


def test_900_second_pending_is_unknown_and_cannot_get_new_budget(tmp_path, clock):
    binding = adapter.FixedBinding(private_binding())
    with adapter.OneShotGuard(binding, state_dir=tmp_path / "ledger") as guard:
        p = protocol(binding)
        client = Client(binding, p, [task(binding, status="RUNNING")] * 180)
        with pytest.raises(adapter.report.ReportError, match="PollLimit|ReportDeadline"):
            adapter.collect(client, MODELS, p, guard, binding, sleeper=clock.sleep)
        assert clock.mono == 10900 and not guard.record["terminal"]
    with adapter.OneShotGuard(binding, state_dir=tmp_path / "ledger") as guard:
        p = protocol(binding)
        client = Client(binding, p, [task(binding)])
        with pytest.raises(adapter.report.ReportError, match="ReportDeadline"):
            adapter.collect(client, MODELS, p, guard, binding, observe=True)
        assert not client.calls


@pytest.mark.parametrize("status", sorted(adapter.report.TERMINAL - {"SUCCESS"}))
def test_remote_terminal_failure_never_implies_cleanup(tmp_path, clock, status):
    binding = adapter.FixedBinding(private_binding())
    with adapter.OneShotGuard(binding, state_dir=tmp_path / "ledger") as guard:
        p = protocol(binding)
        with pytest.raises(adapter.report.ReportError, match="TaskFailed"):
            adapter.collect(Client(binding, p, [task(binding, status=status)]), MODELS, p, guard, binding)
        assert guard.record["terminal"] and guard.record["blocked"]


@pytest.mark.parametrize("change", ["cleanup", "timeout", "cos", "scope", "dropped", "hash", "qualification", "elapsed"])
def test_success_label_cannot_mask_invalid_cleanup_or_identity(tmp_path, clock, change):
    binding = adapter.FixedBinding(private_binding())
    response = task(binding, clean=change != "cleanup")
    value = response.InvocationTaskSet[0]
    if change == "timeout":
        value.CommandDocument.Timeout = 50
    if change == "cos":
        value.CommandDocument.OutputCOSBucketUrl = "https://synthetic.invalid"
    if change == "scope":
        value.InstanceId = "lhins-other900"
    if change == "dropped":
        value.TaskResult.Dropped = 1
    if change in {"hash", "qualification", "elapsed"}:
        record = packet.strict(base64.b64decode(value.TaskResult.Output))
        key, altered = {"hash": ("input_sha256", "0" * 64), "qualification": ("complete_recovery_qualified", True),
                        "elapsed": ("elapsed_seconds", 900)}[change]
        record[key] = altered
        value.TaskResult.Output = base64.b64encode(packet.canonical(record)).decode()
    with adapter.OneShotGuard(binding, state_dir=tmp_path / "ledger") as guard:
        p = protocol(binding)
        with pytest.raises(adapter.report.ReportError):
            adapter.collect(Client(binding, p, [response]), MODELS, p, guard, binding)
        if change != "scope":
            assert guard.record["terminal"] and guard.record["blocked"]


def test_resume_rejects_reboot_and_cannot_extend_for_wall_clock_changes(tmp_path, clock, monkeypatch):
    binding = adapter.FixedBinding(private_binding())
    with adapter.OneShotGuard(binding, state_dir=tmp_path / "ledger") as guard:
        guard.reserve()
        original = guard.operation_deadline()
        clock.sleep(120)
        clock.wall -= 100  # Still after submission; monotonic/boottime expires unchanged.
        assert guard.operation_deadline() == original
        clock.boot += 100  # Suspend consumes the original budget.
        assert guard.operation_deadline() == original - 100
    monkeypatch.setattr(adapter.report.Guard, "clock_id", lambda _self: "c" * 64)
    with pytest.raises(adapter.report.ReportError, match="LedgerInvalid"):
        with adapter.OneShotGuard(binding, state_dir=tmp_path / "ledger"):
            pass


def test_new_binding_never_adopts_previous_operation_ledger(tmp_path, clock):
    binding = adapter.FixedBinding(private_binding())
    with adapter.OneShotGuard(binding, state_dir=tmp_path / "ledger") as guard:
        guard.reserve()
    record = private_binding()
    record["input_sha256"] = "c" * 64
    with pytest.raises(adapter.report.ReportError, match="LedgerInvalid"):
        with adapter.OneShotGuard(adapter.FixedBinding(record), state_dir=tmp_path / "ledger"):
            pass


def test_projection_requires_verified_cleanup_and_original_budget(monkeypatch):
    monkeypatch.setattr(packet.time, "monotonic", lambda: 1000)
    monkeypatch.setattr(packet.time, "clock_gettime", lambda _clock: 1000)
    result = {"status": "components_restored_and_oracles_matched", "cleanup": {"status": "passed", "helper_groups_absent": True},
              **{key: False for key in ("production_modified", "offhost_transfer", "complete_recovery_qualified",
                                       "application_restore_qualified", "native_qualification_inferred")}}
    assert packet.project_result(result, "a" * 64, "b" * 64, 200, 0)["status"] == "batch_passed"
    assert packet.project_result(result, "a" * 64, "b" * 64, 100, 0)["status"] == "blocked"
    result["cleanup"]["helper_groups_absent"] = False
    assert packet.project_result(result, "a" * 64, "b" * 64, 200, 0)["status"] == "blocked"


@pytest.mark.parametrize("origin", [float("nan"), float("inf"), -1, 1100, 190])
def test_batch_inherited_invalid_or_expired_origin_fails_before_reads(monkeypatch, origin):
    monkeypatch.setattr(retained.time, "monotonic", lambda: 1000)
    monkeypatch.setattr(retained, "_diagnostic_record", lambda *_args: pytest.fail("expired origin must not read inputs"))
    sink = io.StringIO()
    code = retained._batch_main(["--batch-json", "/missing", "--expected-batch-sha256", "a" * 64], runner=None,
        run_id_factory=None, secret_factory=None, sleeper=None, environ={}, stdout=sink, operation_started=origin)
    assert code == 2 and json.loads(sink.getvalue())["error_code"] == "batch_original_deadline_exhausted"


def test_sdk_sidecar_uses_retained_locks_outside_app_and_without_credentials(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("TENCENTCLOUD_SECRET_KEY", "SYNTHETIC_INSTALL_PROCESS_MUST_NOT_RECEIVE")
    def run(*args, **kwargs):
        calls.append((args, kwargs))
        if "venv" in args:
            Path(args[-1]).mkdir()
    monkeypatch.setattr(cloud_dev, "run", run)
    destination = tmp_path / "sdk"
    cloud_dev.setup_ops_sdk(destination)
    assert len(calls) == 4
    assert "--require-hashes" in calls[1][0] and "--isolated" in calls[1][0]
    assert str(cloud_dev.ROOT / "requirements/tencent-tat-readonly-sdk.txt") in calls[1][0]
    assert all("TENCENTCLOUD_SECRET_KEY" not in kwargs["env"] for _, kwargs in calls)
    with pytest.raises(RuntimeError):
        cloud_dev.setup_ops_sdk(destination)
    with pytest.raises(RuntimeError):
        cloud_dev.setup_ops_sdk(cloud_dev.ROOT / "sdk")


def test_live_entry_missing_sdk_precedes_credential_access_or_ledger(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(adapter, "load_binding", lambda: adapter.FixedBinding(private_binding()))
    monkeypatch.setattr(adapter.report.reader, "_sdk", lambda: adapter.report.fail("ReportActivationBlocked"))
    monkeypatch.setattr(adapter, "OneShotGuard", lambda *_args: pytest.fail("SDK preflight must precede ledger"))
    assert adapter.main(["--live-restore"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "blocked_before_submission"
