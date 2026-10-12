"""New recovery glue boundaries only: isolated files, fake Git/SDK, zero network."""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import socket
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool = load("query_recovery_test", ROOT / "scripts/tls_query_only_recovery.py")


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(socket, "socket", lambda *_a, **_k: pytest.fail("No network"))
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: pytest.fail("No real process"))
    monkeypatch.setattr(tool, "SOURCE_ROOT", tmp_path / "source")
    monkeypatch.setattr(tool, "SDK_ROOT", tmp_path / "sdk")
    monkeypatch.setattr(tool, "QUERY_ACTIVATION", tmp_path / "query-activation.json")


def template():
    return json.loads((ROOT / tool.TEMPLATE_PATH).read_text())


@pytest.fixture
def cli(monkeypatch):
    value = load("query_recovery_retained_cli", ROOT / "scripts/tls_diagnostic_cli_v1.py")
    value.ACTIVATION = tool.QUERY_ACTIVATION
    metadata = {
        ("rev-parse", "HEAD"): tool.SOURCE_COMMIT,
        ("rev-parse", "HEAD^{tree}"): tool.SOURCE_TREE,
        ("status", "--porcelain=v1", "--untracked-files=all"): "",
    }
    monkeypatch.setattr(
        value.engine.subprocess,
        "run",
        lambda args, **_k: SimpleNamespace(returncode=0, stdout=metadata[tuple(args[3:])].encode()),
    )
    return value


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--plan"],
        ["--live-report"],
        ["--query-known"],
        ["--recover-query-only", "--live-report"],
    ],
)
def test_default_and_invalid_modes_never_prepare_or_read_credentials(monkeypatch, capsys, args):
    monkeypatch.setattr(tool, "recover_query_only", lambda: pytest.fail("No recovery"))
    status = tool.main(args)
    value = json.loads(capsys.readouterr().out)
    assert value["invoke_enabled"] is False
    assert status == int(args not in ([], ["--plan"]))
    assert not tool.QUERY_ACTIVATION.exists() and not tool.SDK_ROOT.exists()


def test_setup_never_accesses_secret_values_and_preserves_normal_environment(monkeypatch):
    class Env(dict):
        def __getitem__(self, key):
            if key in {"TENCENTCLOUD_SECRET_ID", "TENCENTCLOUD_SECRET_KEY", "GITHUB_TOKEN"}:
                pytest.fail("Secret value accessed")
            return super().__getitem__(key)

    monkeypatch.setattr(
        tool.os,
        "environ",
        Env(
            PATH="/usr/bin",
            LANG="C",
            TENCENTCLOUD_SECRET_ID="synthetic",
            TENCENTCLOUD_SECRET_KEY="synthetic",
            GITHUB_TOKEN="synthetic",
        ),
    )
    assert tool.setup_environment() == {"PATH": "/usr/bin", "LANG": "C"}


def source_stub(monkeypatch, *, existing=False, wrong=False):
    calls = []
    if existing:
        tool.SOURCE_ROOT.mkdir()
    (tool.SOURCE_ROOT if existing else tool.SOURCE_ROOT.parent).chmod(0o700)

    def run(args):
        calls.append(tuple(args))
        return b""

    def git(*args):
        calls.append(args)
        if (
            args[:2] == ("checkout", "--detach")
            or args[:2] == ("remote", "add")
            or args[0] == "fetch"
        ):
            return b""
        if args == ("rev-parse", "--show-toplevel"):
            return str(tool.SOURCE_ROOT).encode()
        if args == ("rev-parse", "HEAD"):
            return ("0" * 40 if wrong else tool.SOURCE_COMMIT).encode()
        if args == ("rev-parse", "HEAD^{tree}"):
            return tool.SOURCE_TREE.encode()
        if args[0] in {"status", "branch"}:
            return b""
        if args[0] == "remote":
            return tool.REPOSITORY.encode()
        if args[0] == "show":
            return (ROOT / tool.TEMPLATE_PATH).read_bytes()
        pytest.fail(str(args))

    monkeypatch.setattr(tool, "setup_run", run)
    monkeypatch.setattr(tool, "source_git", git)
    # Simulate files populated by fixed checkout; nothing real is executed.
    original = tool.SOURCE_ROOT.mkdir

    def populated(*args, **kwargs):
        original(*args, **kwargs)
        (tool.SOURCE_ROOT / "requirements").mkdir()
        for name in tool.LOCKS:
            (tool.SOURCE_ROOT / "requirements" / name).write_bytes(
                (ROOT / "requirements" / name).read_bytes()
            )

    if existing:
        (tool.SOURCE_ROOT / "requirements").mkdir()
        for name in tool.LOCKS:
            (tool.SOURCE_ROOT / "requirements" / name).write_bytes(
                (ROOT / "requirements" / name).read_bytes()
            )
    else:
        monkeypatch.setattr(
            Path,
            "mkdir",
            lambda self, *a, **k: (
                populated(*a, **k) if self == tool.SOURCE_ROOT else original.__func__(self, *a, **k)
            ),
        )
    return calls


def test_fresh_source_is_exact_pin_then_existing_source_only_verifies(monkeypatch):
    calls = source_stub(monkeypatch)
    raw, created = tool.prepare_source()
    assert created is True and json.loads(raw)["enabled"] is False
    assert any(
        c[0] == "fetch" and c[-2:] == (tool.SOURCE_COMMIT, tool.TEMPLATE_COMMIT) for c in calls
    )
    calls.clear()
    assert tool.prepare_source()[1] is False
    assert not any(c[0] in {"fetch", "checkout", "init"} for c in calls)


def test_wrong_existing_source_is_preserved_without_fetch_or_repair(monkeypatch):
    calls = source_stub(monkeypatch, existing=True, wrong=True)
    with pytest.raises(RuntimeError, match="RecoverySourceRejected"):
        tool.prepare_source()
    assert not any(c[0] in {"fetch", "checkout", "init"} for c in calls)


def test_missing_existing_sdk_never_reinstalls(monkeypatch):
    tool.SDK_ROOT.mkdir()
    calls = []

    def run(args):
        calls.append(args)
        raise RuntimeError("RecoverySetupFailed")

    monkeypatch.setattr(tool, "setup_run", run)
    with pytest.raises(RuntimeError, match="RecoverySetupFailed"):
        tool.prepare_sdk()
    assert len(calls) == 1 and calls[0][3] == "-c"


def test_new_sdk_uses_only_separate_hash_locked_install_and_existing_only_probes(monkeypatch):
    calls = []

    def run(args):
        calls.append(args)
        return b"SDKVerified\n" if "-c" in args else b""

    monkeypatch.setattr(tool, "setup_run", run)
    assert tool.prepare_sdk() is True
    pip = next(c for c in calls if "pip" in c)
    assert "--require-hashes" in pip and "--only-binary=:all:" in pip and "--isolated" in pip
    assert pip[-1] == str(tool.SOURCE_ROOT / "requirements/tencent-tat-readonly-sdk.txt")
    calls.clear()
    assert tool.prepare_sdk() is False and len(calls) == 1 and "-c" in calls[0]


def test_query_activation_is_separate_create_only_and_idempotent(cli):
    expected = template()
    expected["enabled"] = True
    expected["owner_approval_reference"] += ":explicit_query_only_entry"
    assert str(tool.QUERY_ACTIVATION) != "/workspace/.costflow-tls-diagnostic-v1.activation.json"
    assert tool.query_activation(cli, expected) is True
    info = tool.QUERY_ACTIVATION.stat()
    assert (
        stat.S_IMODE(info.st_mode) == 0o600 and info.st_uid == os.geteuid() and info.st_nlink == 1
    )
    raw = tool.QUERY_ACTIVATION.read_bytes()
    assert (
        tool.query_activation(cli, expected) is False and tool.QUERY_ACTIVATION.read_bytes() == raw
    )


@pytest.mark.parametrize("mutation", ["mode", "epoch", "source", "hardlink", "symlink"])
def test_bad_existing_activation_is_not_replaced(cli, tmp_path, mutation):
    expected = template()
    expected["enabled"] = True
    tool.query_activation(cli, expected)
    if mutation == "mode":
        tool.QUERY_ACTIVATION.chmod(0o644)
    if mutation in {"epoch", "source"}:
        changed = dict(expected)
        changed["installation_epoch" if mutation == "epoch" else "source_commit"] = "0" * (
            32 if mutation == "epoch" else 40
        )
        tool.QUERY_ACTIVATION.write_text(json.dumps(changed))
    if mutation == "hardlink":
        os.link(tool.QUERY_ACTIVATION, tmp_path / "another")
    if mutation == "symlink":
        target = tmp_path / "target"
        tool.QUERY_ACTIVATION.rename(target)
        tool.QUERY_ACTIVATION.symlink_to(target)
    raw = tool.QUERY_ACTIVATION.read_bytes()
    with pytest.raises(RuntimeError):
        tool.query_activation(cli, expected)
    assert tool.QUERY_ACTIVATION.read_bytes() == raw


@pytest.mark.parametrize(
    "args",
    [
        ("push", "origin"),
        ("update-ref", "refs/heads/other"),
        ("fetch", "origin", "other:refs/heads/other"),
        ("config", "credential.helper", "other"),
        ("commit-tree", "a" * 40),
    ],
)
def test_query_git_denies_all_mutation_routes_before_process(cli, monkeypatch, args):
    ReadGit, _, _ = tool.query_guards(cli.engine)
    obj = object.__new__(ReadGit)
    obj.ref = cli.contract.REF
    monkeypatch.setattr(
        cli.engine.NativeGit, "_process", lambda *_a, **_k: pytest.fail("Forbidden Git process")
    )
    with pytest.raises(RuntimeError, match="QueryOnlyMutationDenied"):
        obj._process(args)


@pytest.mark.parametrize(
    "method", ["reserve", "prepare_invoke", "invoke_plan", "record_invocation", "finish", "_write"]
)
def test_query_custody_cannot_adopt_submit_or_write(cli, method):
    _, ReadCustody, _ = tool.query_guards(cli.engine)
    obj = object.__new__(ReadCustody)
    with pytest.raises(RuntimeError, match="QueryOnlyMutationDenied"):
        getattr(obj, method)()


def test_protocol_and_http_both_reject_invoke(cli):
    _, _, ReadProtocol = tool.query_guards(cli.engine)
    protocol = ReadProtocol(binding=cli.contract.REPORT)
    with pytest.raises(RuntimeError, match="QueryOnlyMutationDenied"):
        protocol.expect("InvokeCommand", cli.contract.invoke_payload())
    with pytest.raises(RuntimeError, match="QueryOnlyMutationDenied"):
        protocol.guard(SimpleNamespace(headers={"X-TC-Action": "InvokeCommand"}), {})
    protocol.expect("DescribeCommands", cli.contract.reader.payload_for())
    assert protocol.counts["InvokeCommand"] == 0


@pytest.mark.parametrize("failure", ["rewind", "unknown", "clock"])
def test_state_or_clock_failure_stops_before_activation_credentials_or_sdk(
    cli, monkeypatch, failure
):
    monkeypatch.setattr(tool.sys, "prefix", str(tool.SDK_ROOT))
    monkeypatch.setattr(
        tool, "prepare_source", lambda: ((ROOT / tool.TEMPLATE_PATH).read_bytes(), False)
    )
    monkeypatch.setattr(tool, "prepare_sdk", lambda: False)
    monkeypatch.setattr(tool, "load_cli", lambda: cli)
    record = {"invocation_id": None if failure == "unknown" else "inv-synthetic", "updated_at": 10}

    class Store:
        network_counts = {"push": 0}

        def __init__(self, **_k):
            pass

        def refresh(self, **_k):
            pass

        def git(self, *_a, **_k):
            return 1 if failure == "rewind" else 0

    class Owner:
        def __init__(self, *_a, **_k):
            pass

        def snapshot(self):
            return SimpleNamespace(sha=tool.ACCEPTED_HEAD, record=record)

    monkeypatch.setattr(tool, "query_guards", lambda _e: (Store, Owner, object))
    monkeypatch.setattr(
        cli.engine,
        "KernelClock",
        lambda: SimpleNamespace(
            sample=lambda: cli.engine.custody.ClockSample(10, failure != "clock")
        ),
    )
    monkeypatch.setattr(tool, "query_activation", lambda *_a: pytest.fail("No activation"))
    monkeypatch.setattr(cli.engine, "sdk_models", lambda: pytest.fail("No SDK"))
    monkeypatch.setattr(cli.engine, "credentials", lambda: pytest.fail("No credentials"))
    with pytest.raises(
        Exception,
        match={
            "rewind": "RecoveryCustodyRewind",
            "unknown": "UnknownSubmissionBlocked",
            "clock": "ClockUntrusted",
        }[failure],
    ):
        tool.recover_query_only()


@pytest.mark.parametrize("remote_changed", [False, True])
def test_recovery_uses_real_retained_query_path_without_custody_writes(
    cli, monkeypatch, remote_changed
):
    e, c = cli.engine, cli.contract
    archived = ROOT / "docs/rehearsal/tls-fixed-diagnostics-20261012/cloud-acceptance-20261012"
    history = json.loads((archived / "custody-final-readback.json").read_text())["history"]
    records = {row["sha"]: row["record"] for row in history}
    parents = {row["sha"]: row["parents"] for row in history}
    actions, closed = [], []
    monkeypatch.setattr(tool.sys, "prefix", str(tool.SDK_ROOT))
    monkeypatch.setattr(
        tool, "prepare_source", lambda: ((ROOT / tool.TEMPLATE_PATH).read_bytes(), False)
    )
    monkeypatch.setattr(tool, "prepare_sdk", lambda: False)
    monkeypatch.setattr(tool, "load_cli", lambda: cli)

    def initialize(self, **_kwargs):
        self.ref, self.state_file = c.REF, c.STATE_FILE
        self.observed_sha = tool.ACCEPTED_HEAD
        self.network_counts = {"ls-remote": 0, "fetch": 0, "push": 0}

    def refresh(self, **_kwargs):
        self.network_counts["ls-remote"] += 1
        if remote_changed and self.network_counts["ls-remote"] == 2:
            self.observed_sha = history[-2]["sha"]

    monkeypatch.setattr(e.NativeGit, "__init__", initialize)
    monkeypatch.setattr(e.NativeGit, "refresh", refresh)
    monkeypatch.setattr(e.NativeGit, "parents", lambda _s, sha: parents[sha])
    monkeypatch.setattr(e.NativeGit, "record", lambda _s, sha: records[sha])
    monkeypatch.setattr(
        e.NativeGit,
        "git",
        lambda _s, *a, **_k: (
            0
            if a == ("merge-base", "--is-ancestor", tool.ACCEPTED_HEAD, tool.ACCEPTED_HEAD)
            else pytest.fail("Unexpected Git")
        ),
    )
    monkeypatch.setattr(
        e,
        "KernelClock",
        lambda: SimpleNamespace(sample=lambda: e.custody.ClockSample(1791790140, True)),
    )
    monkeypatch.setattr(e, "credentials", lambda: ("synthetic-id", "synthetic-key"))

    class Request:
        def from_json_string(self, raw):
            self.value = json.loads(raw)

    models = SimpleNamespace(**{name + "Request": Request for name in tool.READ_ACTIONS})
    monkeypatch.setattr(e, "sdk_models", lambda: models)
    document = SimpleNamespace(
        CommandId=c.COMMAND,
        CommandName="costflow-tls-diagnostic-v1",
        CommandType="SHELL",
        Username="root",
        WorkingDirectory="/",
        Timeout=50,
        EnableParameter=False,
        DefaultParameterConfs=[],
        DefaultParameters="",
        OutputCOSBucketUrl="",
        OutputCOSKeyPrefix="",
        Content=base64.b64encode(c.BODY).decode(),
    )
    output = base64.b64encode(
        (archived / "validated-report.reconstructed-canonical.json").read_bytes()
    ).decode()
    task = SimpleNamespace(
        CommandId=c.COMMAND,
        InstanceId=c.INSTANCE,
        InvocationId="inv-t9sgu2g4aa",
        InvocationTaskId="invt-t9sgu2g4ab",
        TaskStatus="SUCCESS",
        CommandDocument=document,
        TaskResult=SimpleNamespace(
            ExitCode=0, Dropped=0, Output=output, OutputUrl="", OutputUploadCOSErrorInfo=""
        ),
    )

    class Client:
        request = SimpleNamespace(
            conn=SimpleNamespace(_session=SimpleNamespace(close=lambda: closed.append(True)))
        )

        def DescribeCommands(self, request):
            assert request.value == c.reader.payload_for()
            actions.append("DescribeCommands")
            return SimpleNamespace(TotalCount=1, CommandSet=[document], RequestId="synthetic-read")

        def DescribeInvocationTasks(self, request):
            assert request.value == c.task_payload("inv-t9sgu2g4aa")
            actions.append("DescribeInvocationTasks")
            return SimpleNamespace(
                TotalCount=1, InvocationTaskSet=[task], RequestId="synthetic-task"
            )

        def InvokeCommand(self, *_a):
            pytest.fail("No Invoke")

    monkeypatch.setattr(e.report, "make_client", lambda *_a: Client())
    if remote_changed:
        with pytest.raises(e.custody.CustodyError, match="RefRewritten"):
            tool.recover_query_only()
    else:
        first = tool.recover_query_only()
        raw = tool.QUERY_ACTIVATION.read_bytes()
        second = tool.recover_query_only()
        assert first["result"] == second["result"] == "success"
        assert (
            first["query_activation_created"] is True
            and second["query_activation_created"] is False
        )
        assert first["task_status"] == "SUCCESS" and first["report_qualified"] is False
        assert first["custody_written"] is False and first["sdk_counts"]["InvokeCommand"] == 0
        assert (
            first["git_network_counts"]["push"] == 0 and tool.QUERY_ACTIVATION.read_bytes() == raw
        )
    assert actions == ["DescribeCommands", "DescribeInvocationTasks"] * (1 if remote_changed else 2)
    assert len(closed) == (1 if remote_changed else 2)
