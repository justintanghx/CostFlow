"""Versioned TLS package wiring; synthetic host/SDK plus owned local Git only."""

from __future__ import annotations

import base64
import importlib.util
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cli = load("tls_package_cli_test", ROOT / "scripts/tls_diagnostic_cli_v1.py")
host = load("tls_package_host_test", ROOT / "scripts/ops_tls_diagnostic_v1.py")
fixtures = load("tls_package_raw_fixtures", ROOT / "tests/test_tls_fixed_diagnostics.py")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *_a, **_k: pytest.fail("No live network"))
    monkeypatch.setattr(cli.engine, "credentials", lambda: pytest.fail("No real credential access"))


def report(now=None):
    now = int(time.time()) if now is None else now
    return {
        "schema": cli.contract.REPORT_SCHEMA, "status": "observed", "instance_id": cli.contract.INSTANCE,
        "observed_at": cli.contract.retained.datetime.fromtimestamp(now, cli.contract.retained.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "helper_sha256": cli.contract.HELPER_HASH, "inventory_sha256": cli.contract.INVENTORY_HASH,
        "tls": cli.contract.inventory._tls_extension({"certificate": fixtures.CERTIFICATE,
                                                     "monitor": [fixtures.TIMER_OUTPUT, fixtures.UNIT_OUTPUT]}),
    }


def encoded(value):
    return base64.b64encode(json.dumps(value, separators=(",", ":")).encode() + b"\n").decode()


def test_host_reads_then_irreversibly_drops_before_parsing_and_serialization(monkeypatch):
    calls = []
    library = SimpleNamespace(
        _tls_raw=lambda deadline: calls.append("read") or "synthetic raw",
        _drop_privileges=lambda approval: calls.append("drop"),
        _tls_extension=lambda raw: calls.append("parse") or report()["tls"],
    )
    monkeypatch.setattr(host, "prepare", lambda: ({"helper_sha256": cli.contract.HELPER_HASH,
                                                  "inventory_sha256": cli.contract.INVENTORY_HASH}, library))
    value = host.collect()
    assert calls == ["read", "drop", "parse"]
    now = int(time.time())
    assert cli.contract.validate_report(encoded(value), now, now) == value


def test_failed_drop_has_no_parse_or_partial_report(monkeypatch, capsys):
    monkeypatch.setattr(host.signal, "SIGALRM", 14, raising=False)
    monkeypatch.setattr(host.signal, "ITIMER_REAL", 0, raising=False)
    monkeypatch.setattr(host.signal, "signal", lambda *_: None, raising=False)
    monkeypatch.setattr(host.signal, "setitimer", lambda *_: None, raising=False)

    def rejected(_):
        raise RuntimeError("synthetic private text")

    library = SimpleNamespace(_tls_raw=lambda _: "raw", _drop_privileges=rejected,
                              _tls_extension=lambda _: pytest.fail("Parse after failed drop"))
    monkeypatch.setattr(host, "prepare", lambda: ({}, library))
    assert host.main() == 1
    text = capsys.readouterr().out
    assert "synthetic private text" not in text and "tls" not in json.loads(text)


def test_repo_host_entry_refuses_before_os_or_sensitive_imports():
    import builtins
    import io

    output = io.StringIO()
    runtime = SimpleNamespace(argv=["repository-copy"], stdout=output)

    def importing(name, *_args, **_kwargs):
        assert name == "sys", "Untrusted entry reached non-sys import"
        return runtime

    namespace = {"__name__": "__main__", "__file__": "repository-copy",
                 "__builtins__": dict(vars(builtins), __import__=importing)}
    with pytest.raises(SystemExit):
        exec(compile((ROOT / "scripts/ops_tls_diagnostic_v1.py").read_text(), "synthetic-host", "exec"), namespace)
    assert json.loads(output.getvalue())["error"] == "FixedEntryRequired"


def test_mixed_scope_stops_before_sdk_or_state_write():
    owner = SimpleNamespace(scope=None, unconfirmed=None, store=SimpleNamespace(cleanup=None))
    result = cli.engine.run_fixed_report(owner, None, None, None, None, package=cli.contract.REPORT)
    assert result["error"]["code"] == "ScopeRejected"


@pytest.mark.parametrize("change", ["extra", "hash", "instance", "rawlog", "unit", "stale", "boolean"])
def test_strict_report_rejects_wrong_binding_secret_fields_and_staleness(change):
    now = int(time.time())
    value = report(now)
    if change == "extra":
        value["Environment"] = "SECRET"
    elif change == "hash":
        value["helper_sha256"] = "0" * 64
    elif change == "instance":
        value["instance_id"] = "lhins-foreign"
    elif change == "rawlog":
        value["tls"]["monitor"]["units"][1]["StatusText"] = "SECRET"
    elif change == "unit":
        value["tls"]["monitor"]["units"][0]["Unit"] = "other.service"
    elif change == "stale":
        now += 301
    elif change == "boolean":
        value["tls"]["monitor"]["units"][1]["ExecMainStatus"] = True
    with pytest.raises(cli.contract.retained.ReportError):
        cli.contract.validate_report(encoded(value), now - 400, now)


@pytest.mark.parametrize("args", [[], ["--plan"], ["--live-report"], ["--query-known"], ["--prepare-cache"]])
def test_unregistered_cli_cannot_read_activation_or_construct_runtime(monkeypatch, capsys, args):
    monkeypatch.setattr(cli.contract, "COMMAND", None)
    monkeypatch.setattr(cli.os, "open", lambda *_a, **_k: pytest.fail("Unregistered activation read"))
    monkeypatch.setattr(cli.engine, "NativeGit", lambda *_a, **_k: pytest.fail("Unregistered runtime"))
    status = cli.main(args)
    value = json.loads(capsys.readouterr().out)
    assert value["activation_ready"] is False
    assert status == int(args in (["--live-report"], ["--query-known"], ["--prepare-cache"]))


def test_owner_registration_and_grant_are_exact_source_bindings():
    assert cli.contract.COMMAND == "cmd-r4ypm4jm"
    assert cli.contract.GRANT_POLICY_SHA256 == "b66f72feec11c291833a46f7849c6365e22654efc22f7a8adeb67ab736a95e5a"
    assert cli.contract.REPORT.COMMAND == cli.contract.COMMAND
    assert cli.contract.invoke_payload() == {"CommandId": "cmd-r4ypm4jm", "InstanceIds": ["lhins-aj1j9uqu"]}
    assert cli.plan()["activation_ready"] is False


def test_tls_initial_ready_rule_is_operation_bound_and_v2_initial_hour_is_unchanged():
    engine = cli.engine
    epoch = "f" * 32  # Synthetic epoch, not a live initialization.
    now = int(time.time())
    record = engine.custody.seed_record(epoch, engine.custody.ClockSample(now, True), scope=cli.contract.SCOPE)
    engine.custody.validate_record(record, epoch, scope=cli.contract.SCOPE)
    assert record["installation_epoch"] == epoch
    assert record["operation_sha256"] == cli.contract.OPERATION_SHA256
    assert record["updated_at"] == record["next_request_after"] == now
    assert cli.contract.OPERATION["initial_ready_delay_seconds"] == 0
    assert record["sequence"] == 0 and record["phase"] == "ready"
    assert record["history_continuity"] == "broken"
    assert record["invocation_id"] is None and record["task_id"] is None
    old = engine.custody.seed_record(epoch, engine.custody.ClockSample(now, True))
    engine.custody.validate_record(old, epoch)
    assert old["next_request_after"] == now + 3600
    old["next_request_after"] = now
    with pytest.raises(engine.custody.CustodyError, match="LedgerRejected"):
        engine.custody.validate_record(old, epoch)


@pytest.mark.parametrize("field,value", [("sequence", 1), ("request_id", "a" * 32),
    ("executor_id", "a" * 32), ("reserved_at", 1), ("submitted_at", 1),
    ("invocation_id", "inv-synthetic"), ("task_id", "invt-synthetic"),
    ("report_sha256", "a" * 64), ("reason", "terminal_rejected"),
    ("operation_sha256", "7211be023d537f33afa730253f4041ce3c81f80f86f9bef176c89c486dc142aa")])
def test_tls_immediate_ready_seed_rejects_submission_history_or_old_operation(field, value):
    custody = cli.engine.custody
    record = custody.seed_record("f" * 32, custody.ClockSample(int(time.time()), True), scope=cli.contract.SCOPE)
    record[field] = value
    with pytest.raises(custody.CustodyError, match="LedgerRejected"):
        custody.validate_record(record, "f" * 32, scope=cli.contract.SCOPE)


@pytest.mark.parametrize("delta", [-1, 1, 3600])
def test_tls_initial_ready_time_must_equal_initialization_time(delta):
    custody = cli.engine.custody
    now = int(time.time())
    record = custody.seed_record("f" * 32, custody.ClockSample(now, True), scope=cli.contract.SCOPE)
    record["next_request_after"] = now + delta
    with pytest.raises(custody.CustodyError, match="LedgerRejected"):
        custody.validate_record(record, "f" * 32, scope=cli.contract.SCOPE)


def test_new_scope_cannot_consume_v2_state_and_unknown_submission_does_not_retry(tmp_path, monkeypatch):
    engine = cli.engine
    monkeypatch.setattr(cli.contract, "COMMAND", "cmd-tlssynthetic")
    monkeypatch.setattr(cli.contract, "GRANT_POLICY_SHA256", "a" * 64)
    monkeypatch.setattr(cli.contract.REPORT, "COMMAND", "cmd-tlssynthetic")
    repo = tmp_path / "state.git"
    subprocess.run(["git", "init", "--bare", "--quiet", str(repo)], check=True)
    store = engine.custody.OfflineGit(repo, offline_root=tmp_path, scope=cli.contract.SCOPE)
    now = int(time.time())
    epoch = "b" * 32
    seed = engine.custody.seed_record(epoch, engine.custody.ClockSample(now, True), scope=cli.contract.SCOPE)
    blob = store.git("hash-object", "-w", "--stdin", data=engine.custody.canonical(seed)).strip()
    tree = store.git("mktree", data=b"100644 blob " + blob + b"\t" + store.state_file.encode() + b"\n").strip()
    anchor = store.git("commit-tree", tree.decode(), data=b"Owned TLS fixture\n").decode().strip()
    store.git("update-ref", store.ref, anchor)
    with pytest.raises(engine.custody.CustodyError, match="LedgerRejected"):
        engine.custody.validate_record(seed, epoch)
    old_op = engine.custody.OPERATION_SHA256
    owner = engine.custody.Custody(store, epoch=epoch, anchor_sha=anchor, scope=cli.contract.SCOPE)
    with pytest.raises(engine.custody.CustodyError, match="ClockUntrusted"):
        owner.reserve(engine.custody.ClockSample(now - 1, True))
    with pytest.raises(engine.custody.CustodyError, match="ClockUntrusted"):
        owner.reserve(engine.custody.ClockSample(now, False))
    owner.reserve(engine.custody.ClockSample(now, True))
    owner.prepare_invoke(engine.custody.ClockSample(now, True))
    assert owner.invoke_plan()["payload"]["CommandId"] == "cmd-tlssynthetic"
    with pytest.raises(engine.custody.CustodyError, match="InvocationNotOwned"):
        owner.invoke_plan()
    replacement = engine.custody.Custody(store, epoch=epoch, anchor_sha=anchor, scope=cli.contract.SCOPE)
    with pytest.raises(engine.custody.CustodyError, match="UnknownSubmissionBlocked"):
        replacement.poll_plan()
    with pytest.raises(engine.custody.CustodyError, match="RequestUnresolved"):
        replacement.reserve(engine.custody.ClockSample(now + 7200, True))
    assert engine.custody.OPERATION_SHA256 == old_op
    assert store.git("show-ref", "--verify", engine.custody.REF, check=False) != 0


def test_registered_synthetic_sdk_pipeline_uses_new_contract_and_reused_executor(tmp_path, monkeypatch):
    engine = cli.engine
    monkeypatch.setattr(cli.contract, "COMMAND", "cmd-tlssynthetic")
    monkeypatch.setattr(cli.contract, "GRANT_POLICY_SHA256", "a" * 64)
    monkeypatch.setattr(cli.contract.REPORT, "COMMAND", "cmd-tlssynthetic")
    now = int(time.time())
    actions = []
    value = report(now)
    doc = SimpleNamespace(CommandType="SHELL", Username="root", WorkingDirectory="/", Timeout=50,
                          OutputCOSBucketUrl="", OutputCOSKeyPrefix="", Content=base64.b64encode(cli.contract.BODY).decode())
    task = SimpleNamespace(InvocationId="inv-tlssynthetic", CommandId="cmd-tlssynthetic", InstanceId=cli.contract.INSTANCE,
                           InvocationTaskId="invt-tlssynthetic", TaskStatus="SUCCESS", CommandDocument=doc,
                           TaskResult=SimpleNamespace(ExitCode=0, Dropped=0, OutputUrl="", OutputUploadCOSErrorInfo="", Output=encoded(value)))
    settings = SimpleNamespace(**vars(doc), CommandId="cmd-tlssynthetic", CommandName="costflow-tls-diagnostic-v1",
                               EnableParameter=False, DefaultParameters="", DefaultParameterConfs=[])

    class Request:
        def from_json_string(self, text): self.value = json.loads(text)

    class Client:
        def DescribeCommands(self, request):
            actions.append("DescribeCommands")
            assert request.value == cli.contract.reader.payload_for()
            return SimpleNamespace(TotalCount=1, CommandSet=[settings], RequestId="synthetic-request")
        def InvokeCommand(self, request):
            actions.append("InvokeCommand")
            assert request.value == cli.contract.invoke_payload()
            return SimpleNamespace(InvocationId="inv-tlssynthetic")
        def DescribeInvocationTasks(self, request):
            actions.append("DescribeInvocationTasks")
            return SimpleNamespace(TotalCount=1, InvocationTaskSet=[task], RequestId="synthetic-request")

    models = SimpleNamespace(**{name + "Request": Request for name in ("DescribeCommands", "InvokeCommand", "DescribeInvocationTasks")})
    repo = tmp_path / "state.git"
    subprocess.run(["git", "init", "--bare", "--quiet", str(repo)], check=True)
    store = engine.custody.OfflineGit(repo, offline_root=tmp_path, scope=cli.contract.SCOPE)
    epoch = "b" * 32
    seed = engine.custody.seed_record(epoch, engine.custody.ClockSample(now, True), scope=cli.contract.SCOPE)
    blob = store.git("hash-object", "-w", "--stdin", data=engine.custody.canonical(seed)).strip()
    tree = store.git("mktree", data=b"100644 blob " + blob + b"\t" + store.state_file.encode() + b"\n").strip()
    anchor = store.git("commit-tree", tree.decode(), data=b"Owned TLS fixture\n").decode().strip()
    store.git("update-ref", store.ref, anchor)
    store.refresh = lambda: store.head()
    owner = engine.custody.Custody(store, epoch=epoch, anchor_sha=anchor, scope=cli.contract.SCOPE)
    protocol = engine.report.Protocol(binding=cli.contract.REPORT)
    clock = SimpleNamespace(sample=lambda: engine.custody.ClockSample(now, True))
    result = engine.run_fixed_report(owner, Client(), models, protocol, clock, package=cli.contract.REPORT)
    assert result["result"] == "success" and result["report"] == value
    assert result["verified_command_sha256"] == cli.contract.BODY_HASH
    assert result["verified_command_sha256"] != engine.report.reader.BODY_HASH
    assert actions == ["DescribeCommands", "InvokeCommand", "DescribeInvocationTasks"]
    assert owner.snapshot().record["phase"] == "completed"
    before = store.head()
    query_owner = engine.custody.Custody(store, epoch=epoch, anchor_sha=anchor, scope=cli.contract.SCOPE)
    query_protocol = engine.report.Protocol(binding=cli.contract.REPORT)
    queried = engine.run_fixed_report(query_owner, Client(), models, query_protocol, clock,
                                      query_only=True, package=cli.contract.REPORT)
    assert queried["result"] == "success" and queried["report_qualified"] is True
    assert queried["verified_command_sha256"] == cli.contract.BODY_HASH
    assert queried["verified_command_sha256"] != engine.report.reader.BODY_HASH
    assert queried["custody_written"] is False and store.head() == before
    assert actions[-2:] == ["DescribeCommands", "DescribeInvocationTasks"]
    completed = owner.snapshot().record
    assert completed["next_request_after"] == completed["updated_at"] + 3600
    with pytest.raises(engine.custody.CustodyError, match="HourlyLimit"):
        query_owner.reserve(engine.custody.ClockSample(now + 3599, True))
    assert store.head() == before
    assert query_owner.reserve(engine.custody.ClockSample(now + 3600, True)).record["sequence"] == 2
