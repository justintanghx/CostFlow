import base64
import copy
import importlib.metadata
import importlib.util
import io
import json
import socket
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from scripts import ops_same_host_restore_preflight as preflight
from scripts import tencent_backup_command_binding

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/tencent_tat_backup_check.py"


def saved_command():
    value = json.loads((tencent_backup_command_binding.PACKET / "resource-preflight.create-command-input.json").read_text())
    return {**value, "CommandId": "cmd-580w5nc8", "DefaultParameters": "{}", "DefaultParameterConfs": [],
            "Content": base64.b64encode(tencent_backup_command_binding.accepted_eof_wire_body()).decode(),
            "OutputCOSBucketUrl": "", "OutputCOSKeyPrefix": ""}


def load():
    spec = importlib.util.spec_from_file_location("backup_check_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def tool():
    return load()


def observed(now):
    record = preflight.observe(read_meminfo=lambda: b"MemTotal: 4194304 kB\nMemAvailable: 1572864 kB\nSwapTotal: 2097152 kB\nSwapFree: 200 kB\n",
        statvfs=lambda _: SimpleNamespace(f_blocks=40 * 1024, f_bfree=13 * 1024, f_bavail=13 * 1024, f_frsize=1024**2))
    record["observed_at"] = datetime.fromtimestamp(now, UTC).isoformat().replace("+00:00", "Z")

    def unavailable(*_, **__):
        raise ValueError

    record["local_backup_check"] = preflight.inspect_selected(reader=unavailable)
    return record


def command_reply(daily=False):
    command = saved_command()
    if daily:
        command["Content"] = base64.b64encode(tencent_backup_command_binding.daily_body()).decode()
    return SimpleNamespace(TotalCount=1, CommandSet=[SimpleNamespace(**command)], RequestId=None)


def task_reply(now, *, daily=False, **overrides):
    value = observed(now)
    command = saved_command()
    if daily:
        from scripts.ops_backup_daily_diagnostics import allowed_names
        command["Content"] = base64.b64encode(tencent_backup_command_binding.daily_body()).decode()
        value.pop("local_backup_check")
        today, previous, _ = allowed_names(datetime.fromtimestamp(now, UTC))
        value = {"schema": "costflow.backup_daily_diagnostic.v1", "observed_at": value["observed_at"],
                 "host_resources": value, "daily": {"directory": "/opt/costflow/backups/daily",
                    "calendar_offset": "+08:00", "today_name": today, "previous_name": previous,
                    "old_fixed_name": "costflow-20261003.dump.zst", "restore_admitted": False,
                    "status": "partial_observation", "failure": {"status": "blocked", "phase": "parent_open",
                        "component_index": 4, "rejected_predicates": [], "errno": 2, "errno_name": "ENOENT"}},
                 "production_backup_changed": False, "container_or_database_created": False, "restore_admitted": False}
    raw = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()
    task = SimpleNamespace(InvocationId="synthetic-invocation", CommandId="cmd-580w5nc8", InstanceId="lhins-aj1j9uqu",
        InvocationTaskId="synthetic-task", TaskStatus="SUCCESS", CommandDocument=SimpleNamespace(**command),
        TaskResult=SimpleNamespace(ExitCode=0, Dropped=0, Output=base64.b64encode(raw).decode(), OutputUrl="", OutputUploadCOSErrorInfo=""))
    task.__dict__.update(overrides)
    return SimpleNamespace(TotalCount=1, InvocationTaskSet=[task], RequestId=None)


class Request:
    def from_json_string(self, raw):
        self.payload = json.loads(raw)


MODELS = SimpleNamespace(DescribeCommandsRequest=Request, InvokeCommandRequest=Request, DescribeInvocationTasksRequest=Request)


class Client:
    def __init__(self, now, settings=None, task=None):
        self.now, self.settings, self.task = now, settings, task
        self.calls = []

    def DescribeCommands(self, request):
        self.calls.append(("DescribeCommands", request.payload))
        return self.settings or command_reply()

    def InvokeCommand(self, request):
        self.calls.append(("InvokeCommand", request.payload))
        return SimpleNamespace(InvocationId="synthetic-invocation")

    def DescribeInvocationTasks(self, request):
        self.calls.append(("DescribeInvocationTasks", request.payload))
        return self.task or task_reply(self.now)


def test_default_and_disabled_live_gate_access_no_credentials_sdk_state_or_network(tool, tmp_path):
    class Poison:
        def get(self, *_):
            raise AssertionError("credential access")

    output = io.StringIO()
    with patch.object(tool.os, "environ", Poison()), patch.object(tool.report.reader, "_sdk", side_effect=AssertionError), patch.object(socket, "socket", side_effect=AssertionError), patch.object(tool, "ACTIVATION", tmp_path / "absent"), redirect_stdout(output):
        assert tool.main([]) == 0
        assert tool.main(["--live-check"]) == 1
        assert tool.main(["--live-settings"]) == 1
        assert tool.main(["--daily-diagnostic"]) == 0
        assert tool.main(["--daily-diagnostic", "--live-check"]) == 1
        assert tool.main(["--daily-diagnostic", "--live-settings"]) == 1
    assert not (tmp_path / "absent").exists()
    assert '"credentials_accessed":false' in output.getvalue()


def provision_versions(tool, path):
    with patch.object(tool, "STATE_DIR", path), tool.OneShotGuard() as old:
        old.record.update(submitted_at=int(tool.report.time.time()) - 1,
                          invocation_id="synthetic-old-invocation", task_id="synthetic-old-task", terminal=True)
        old.save()
    seed = {"schema": tool.DAILY_SCHEMA, "submitted_at": None, "invocation_id": None,
            "task_id": None, "terminal": True, "blocked": False}
    ledger = path / (tool.DAILY_STEM + ".state.json")
    with ledger.open("x") as stream:
        json.dump(seed, stream)
    ledger.chmod(0o600)
    return (path / "backup-check.state.json").read_bytes()


def test_version_once_and_old_ledger_preserved_with_shared_command_lock(tool, tmp_path):
    state = tmp_path / "saved-state"
    old_bytes = provision_versions(tool, state)
    with patch.object(tool, "STATE_DIR", state), tool.DailyOneShotGuard() as guard:
        assert guard.lock_stem == "backup-check"
        with pytest.raises(tool.report.ReportError, match="ReportAlreadyRunning"):
            with tool.OneShotGuard():
                pytest.fail("old profile must share new profile's command lock")
        guard.reserve()
    assert (state / "backup-check.state.json").read_bytes() == old_bytes
    with patch.object(tool, "STATE_DIR", state), pytest.raises(tool.report.ReportError, match="ReportBlocked"):
        with tool.DailyOneShotGuard():
            pytest.fail("new version cannot replay even when prior submission lost its result")


@pytest.mark.parametrize("drift", ["missing_new", "new_symlink", "new_schema", "old_unresolved"])
def test_version_ledger_requires_existing_private_seed_and_consumed_old_record(tool, tmp_path, drift):
    state = tmp_path / "saved-state"
    provision_versions(tool, state)
    ledger = state / (tool.DAILY_STEM + ".state.json")
    if drift == "missing_new":
        ledger.unlink()
    elif drift == "new_symlink":
        ledger.unlink()
        ledger.symlink_to(state / "backup-check.state.json")
    elif drift == "new_schema":
        value = json.loads(ledger.read_text())
        value["schema"] = "other-version"
        ledger.write_text(json.dumps(value))
    else:
        old = state / "backup-check.state.json"
        value = json.loads(old.read_text())
        value["terminal"] = False
        old.write_text(json.dumps(value))
    with patch.object(tool, "STATE_DIR", state), pytest.raises(tool.report.ReportError):
        with tool.DailyOneShotGuard():
            pytest.fail("must not silently seed or repair a ledger")


def test_new_body_profile_is_exact_and_old_settings_do_not_accept_it(tool):
    reply = command_reply()
    reply.CommandSet[0].Content = base64.b64encode(tool.DAILY_BODY).decode()
    assert tool.DailyBinding.sanitize_response(reply)["settings_accepted"] is True
    with pytest.raises(tool.report.ReportError):
        tool.FixedBinding.sanitize_response(reply)
    reply.CommandSet[0].Content = base64.b64encode(tool.DAILY_BODY + b"\n").decode()
    assert tool.DailyBinding.sanitize_response(reply)["settings_accepted"] is False


def test_daily_activation_does_not_accept_historical_approval(tool, tmp_path):
    template = json.loads((SCRIPT.parents[1] / "deployment/server-reference/backup-daily-check.activation.template.json").read_text())
    template.update(owner_approval_confirmed=True, settings_read_enabled=True,
                    grant_association_confirmed=True, network_route_confirmed=True,
                    owner_approval_reference="synthetic-new-owner-decision", body_update_readback_reference="synthetic-new-readback",
                    body_review_reference="synthetic-new-review", grant_confirmation_reference="synthetic-grant", network_confirmation_reference="synthetic-route")
    path = tmp_path / "activation.json"
    path.write_text(json.dumps(template))
    path.chmod(0o600)
    with patch.object(tool, "ACTIVATION", path):
        tool.require_activation(execute=False, daily=True)
        template["owner_approval_reference"] = "Sentinel_647e19172f348191a2983f386a0767ff"
        path.write_text(json.dumps(template))
        with pytest.raises(tool.report.ReportError, match="ReportActivationBlocked"):
            tool.require_activation(execute=False, daily=True)


def test_daily_activation_binds_actual_new_ledger_inode_before_sdk(tool, tmp_path):
    state = tmp_path / "saved-state"
    provision_versions(tool, state)
    template = json.loads((SCRIPT.parents[1] / "deployment/server-reference/backup-daily-check.activation.template.json").read_text())
    for key in ("owner_approval_confirmed", "grant_association_confirmed", "network_route_confirmed", "settings_read_enabled",
                "execution_enabled", "startup_boundary_accepted", "no_cos_effective_permissions_accepted",
                "fixed_final_request_guard_accepted", "designated_one_shot_state_accepted"):
        template[key] = True
    for key in ("owner_approval_reference", "body_update_readback_reference", "body_review_reference",
                "grant_confirmation_reference", "network_confirmation_reference", "startup_acceptance_reference",
                "no_cos_acceptance_reference", "caller_acceptance_reference", "state_acceptance_reference", "selected_worker_reference"):
        template[key] = "synthetic-new-acceptance"
    ledger = state / (tool.DAILY_STEM + ".state.json")
    template.update(state_directory=str(state), state_device=state.stat().st_dev, state_inode=state.stat().st_ino,
                    execution_ledger_device=ledger.stat().st_dev, execution_ledger_inode=ledger.stat().st_ino)
    path = tmp_path / "activation.json"
    path.write_text(json.dumps(template))
    path.chmod(0o600)
    with patch.object(tool, "ACTIVATION", path), patch.object(tool, "STATE_DIR", state):
        accepted = tool.require_activation(execute=True, daily=True)
        with tool.DailyOneShotGuard(accepted):
            pass
        # Simulate a new inode after activation without overwriting the old seed.
        ledger.rename(ledger.with_suffix(".retained"))
        ledger.write_text(json.dumps({"schema": tool.DAILY_SCHEMA, "submitted_at": None,
                                     "invocation_id": None, "task_id": None, "terminal": True, "blocked": False}))
        ledger.chmod(0o600)
        with pytest.raises(tool.report.ReportError, match="LedgerInvalid"):
            with tool.DailyOneShotGuard(accepted):
                pytest.fail("accepted inode must be checked after acquiring the lock")


def test_daily_directory_disappearance_never_recreates_lock_or_seed(tool, tmp_path):
    state = tmp_path / "saved-state"
    old_bytes = provision_versions(tool, state)
    retained = tmp_path / "retained-state"
    original = Path.is_dir

    def disappear(path):
        exists = original(path)
        if path == state:
            state.rename(retained)
        return exists

    with patch.object(tool, "STATE_DIR", state), patch.object(Path, "is_dir", disappear), pytest.raises(tool.report.ReportError, match="LedgerInvalid"):
        with tool.DailyOneShotGuard():
            pytest.fail("directory disappearance must not initialize a replacement")
    assert not state.exists()
    assert (retained / "backup-check.state.json").read_bytes() == old_bytes


def test_exact_new_target_before_one_shot_submission(tool, tmp_path):
    now = int(tool.report.time.time())
    client = Client(now)
    with patch.object(tool, "STATE_DIR", tmp_path / "saved-state"), tool.OneShotGuard() as guard:
        value = tool.report.collect(client, MODELS, tool.report.Protocol(binding=tool.FixedBinding), guard, binding=tool.FixedBinding)
        assert value["result"] == "success"
        assert value["verified_command_sha256"] == tool.BODY_HASH
        assert value["report"]["restore_admitted"] is False
        assert guard.record["terminal"] is True
    assert client.calls[1] == ("InvokeCommand", {"CommandId": "cmd-580w5nc8", "InstanceIds": ["lhins-aj1j9uqu"]})
    with patch.object(tool, "STATE_DIR", tmp_path / "saved-state"), pytest.raises(tool.report.ReportError, match="ReportBlocked"):
        with tool.OneShotGuard():
            pytest.fail("previous submission must never be reused")


def test_body_settings_drift_blocks_before_invocation(tool, tmp_path):
    settings = command_reply()
    settings.CommandSet[0].Content = base64.b64encode(b"private changed body").decode()
    client = Client(int(tool.report.time.time()), settings=settings)
    with patch.object(tool, "STATE_DIR", tmp_path / "saved-state"), tool.OneShotGuard() as guard:
        value = tool.report.collect(client, MODELS, tool.report.Protocol(binding=tool.FixedBinding), guard, binding=tool.FixedBinding)
        assert guard.record["submitted_at"] is None
    assert value["error"]["code"] == "SettingsRejected"
    assert [name for name, _ in client.calls] == ["DescribeCommands"]
    assert "private" not in json.dumps(value)


@pytest.mark.parametrize("drift", ["CommandId", "InstanceId", "InvocationId"])
def test_unrelated_task_output_is_never_read(tool, tmp_path, drift):
    now = int(tool.report.time.time())
    task = task_reply(now, **{drift: "other"})
    task.InvocationTaskSet[0].TaskResult = object()
    client = Client(now, task=task)
    with patch.object(tool, "STATE_DIR", tmp_path / "state"), tool.OneShotGuard() as guard:
        value = tool.report.collect(client, MODELS, tool.report.Protocol(binding=tool.FixedBinding), guard, binding=tool.FixedBinding)
    assert value["error"]["code"] == "TaskRejected"


def test_final_signed_request_protocol_rejects_override_and_old_id(tool):
    protocol = tool.report.Protocol(binding=tool.FixedBinding)
    for changed in [dict(CommandId="cmd-im4yg8hw", InstanceIds=["lhins-aj1j9uqu"]),
                    dict(CommandId="cmd-580w5nc8", InstanceIds=["lhins-aj1j9uqu"], Username="root"),
                    dict(CommandId="cmd-580w5nc8", InstanceIds=["lhins-aj1j9uqu"], OutputCOSBucketUrl="private")]:
        with pytest.raises(tool.report.ReportError):
            protocol.expect("InvokeCommand", changed)
    protocol.expect("InvokeCommand", tool.payload("InvokeCommand"))
    prepared = SimpleNamespace(url="https://tat.tencentcloudapi.com/", method="POST",
        headers={"Host":tool.report.ENDPOINT, "X-TC-Region":"ap-shanghai", "X-TC-Version":tool.report.VERSION, "X-TC-Action":"InvokeCommand"},
        body=json.dumps(tool.payload("InvokeCommand")))
    with patch.object(tool.report.reader, "trusted_system_ca", return_value="/existing/ca"):
        protocol.guard(prepared, {"allow_redirects":False, "verify":"/existing/ca", "stream":True, "timeout":25, "cert":None})
        prepared.body = json.dumps({**tool.payload("InvokeCommand"), "Timeout":300})
        with pytest.raises(tool.report.ReportError):
            protocol.guard(prepared, {"allow_redirects":False, "verify":"/existing/ca", "stream":True, "timeout":25, "cert":None})


def test_activation_receipts_separate_read_and_execute(tool, tmp_path):
    template = json.loads((SCRIPT.parents[1] / "deployment/server-reference/backup-check.activation.template.json").read_text())
    path = tmp_path / "activation.json"
    template.update(settings_read_enabled=True, grant_association_confirmed=True, network_route_confirmed=True,
                    grant_confirmation_reference="synthetic-grant", network_confirmation_reference="synthetic-route")
    path.write_text(json.dumps(template))
    path.chmod(0o600)
    with patch.object(tool, "ACTIVATION", path), patch.object(tool, "STATE_DIR", tmp_path / "new-state"):
        tool.require_activation(execute=False)
        with pytest.raises(tool.report.ReportError):
            tool.require_activation(execute=True)
        accepted = copy.deepcopy(template)
        with tool.OneShotGuard():
            pass
        state = tool.STATE_DIR.stat()
        accepted.update(state_directory=str(tool.STATE_DIR),state_device=state.st_dev,state_inode=state.st_ino,
                        selected_worker_reference="synthetic-new-worker")
        for key in ("execution_enabled", "startup_boundary_accepted", "no_cos_effective_permissions_accepted",
                    "fixed_final_request_guard_accepted", "designated_one_shot_state_accepted"):
            accepted[key] = True
        for key in ("startup_acceptance_reference", "no_cos_acceptance_reference", "caller_acceptance_reference", "state_acceptance_reference"):
            accepted[key] = "synthetic-acceptance"
        path.write_text(json.dumps(accepted))
        tool.require_activation(execute=True)
        accepted["target"]["command_id"] = "cmd-im4yg8hw"
        path.write_text(json.dumps(accepted))
        with pytest.raises(tool.report.ReportError):
            tool.require_activation(execute=True)


@pytest.mark.parametrize("daily", [False, True])
def test_actual_pinned_sdk_signs_new_check_without_socket_or_netrc(tool, tmp_path, daily):
    try:
        if any(importlib.metadata.version(name) != version for name, version in tool.report.reader.SDK_PINS.items()):
            pytest.skip("pinned optional SDK not present")
    except importlib.metadata.PackageNotFoundError:
        pytest.skip("pinned optional SDK not present")
    import requests

    now = int(tool.report.time.time())
    observed_requests = []

    def send(adapter, prepared, **options):
        action = prepared.headers["X-TC-Action"]
        observed_requests.append((action, json.loads(prepared.body)))
        assert prepared.headers["Authorization"].startswith("TC3-HMAC-SHA256")
        assert options["verify"] == str(tool.report.reader.SYSTEM_CA)
        assert options["stream"] is True and options["timeout"] == 25
        response = requests.Response()
        response.status_code = 200
        value = command_reply(daily) if action == "DescribeCommands" else task_reply(now, daily=daily) if action == "DescribeInvocationTasks" else SimpleNamespace(InvocationId="synthetic-invocation", RequestId=None)
        response._content = json.dumps({"Response": value}, default=vars).encode()
        response._content_consumed = True
        return response

    selected = tool.DailyBinding if daily else tool.FixedBinding
    protocol = tool.report.Protocol(binding=selected)
    models = tool.report.reader._sdk()[-1]
    state = tmp_path / "sdk-state"
    if daily:
        provision_versions(tool, state)
    with patch.object(tool, "STATE_DIR", state), patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=send), patch("requests.sessions.get_netrc_auth", side_effect=AssertionError("netrc forbidden")), patch.object(socket, "socket", side_effect=AssertionError("network forbidden")), (tool.DailyOneShotGuard() if daily else tool.OneShotGuard()) as guard:
        client = tool.report.make_client("SYNTHETIC_PRIVATE_ID", "SYNTHETIC_PRIVATE_KEY", protocol)
        result = tool.report.collect(client, models, protocol, guard, ("SYNTHETIC_PRIVATE_ID", "SYNTHETIC_PRIVATE_KEY"), binding=selected)
    assert result["result"] == "success"
    assert observed_requests == [("DescribeCommands", tool.payload("DescribeCommands")),
                                 ("InvokeCommand", tool.payload("InvokeCommand")),
                                 ("DescribeInvocationTasks", tool.poll_payload("synthetic-invocation"))]
    assert "PRIVATE_KEY" not in json.dumps(result)
    if daily:
        assert result["report"]["daily"]["failure"]["phase"] == "parent_open"
        assert result["report"]["restore_admitted"] is False


def test_client_construction_retains_credential_substring_filter(tool):
    stream = io.StringIO()
    with patch.object(tool, "require_activation"), patch.object(tool.report.reader, "_sdk", return_value=(object(),)), patch.dict(tool.os.environ, {"TENCENTCLOUD_SECRET_ID":"TransportRejected", "TENCENTCLOUD_SECRET_KEY":"SYNTHETIC_PRIVATE_KEY"}), patch.object(tool.report, "make_client", side_effect=tool.report.ReportError("TransportRejected")), redirect_stdout(stream):
        assert tool.main(["--live-settings"]) == 1
    assert "TransportRejected" not in stream.getvalue()
    assert "SYNTHETIC_PRIVATE_KEY" not in stream.getvalue()
