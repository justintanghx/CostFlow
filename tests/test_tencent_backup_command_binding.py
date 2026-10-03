import base64
import copy
import json

import pytest

from scripts import tencent_backup_command_binding as mod


def saved_command():
    return {"CommandId": "cmd-580w5nc8", "Content": base64.b64encode(mod.frozen_body()).decode(),
            "CommandName": "costflow-backup-local-check-20261003", "CommandType": "SHELL",
            "Username": "root", "WorkingDirectory": "/", "Timeout": 50, "EnableParameter": False,
            "DefaultParameters": "{}", "DefaultParameterConfs": [],
            "OutputCOSBucketUrl": "", "OutputCOSKeyPrefix": ""}


def test_exact_real_owner_id_and_no_override_fields():
    requests = mod.requests("cmd-580w5nc8", "synthetic-invocation")
    assert requests["InvokeCommand"] == {"CommandId": "cmd-580w5nc8", "InstanceIds": ["lhins-aj1j9uqu"]}
    assert requests["DescribeInvocationTasks"]["Filters"] == [
        {"Name": "command-id", "Values": ["cmd-580w5nc8"]},
        {"Name": "instance-id", "Values": ["lhins-aj1j9uqu"]},
        {"Name": "invocation-id", "Values": ["synthetic-invocation"]}]
    assert "*" not in json.dumps(mod.policy("cmd-580w5nc8"))
    assert mod.settings(saved_command(), "cmd-580w5nc8")["settings_accepted"] is True


@pytest.mark.parametrize("value", [None, "", "cmd-im4yg8hw", "cmd/new", "cmd\nsecret", 1])
def test_no_id_guess_or_report_reuse(value):
    with pytest.raises(mod.BindingError):
        mod.requests(value)


@pytest.mark.parametrize("key,value", [
    ("Timeout", True), ("Username", "ubuntu"), ("WorkingDirectory", "/tmp"), ("EnableParameter", 0),
    ("DefaultParameters", '{"x":"private"}'), ("DefaultParameterConfs", [{}]),
    ("OutputCOSBucketUrl", "private"), ("OutputCOSKeyPrefix", "private"), ("Content", base64.b64encode(b"changed").decode()),
])
def test_settings_drift_never_accepted_or_rendered(key, value):
    command = saved_command()
    command[key] = value
    result = mod.settings(command, "cmd-580w5nc8")
    assert result["settings_accepted"] is False
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize("key", ["DefaultParameters", "DefaultParameterConfs", "OutputCOSBucketUrl", "OutputCOSKeyPrefix"])
def test_absent_or_null_remains_unverified(key):
    command = copy.deepcopy(saved_command())
    command[key] = None
    assert mod.settings(command, "cmd-580w5nc8")["setting_status"][key] == "unverified"


@pytest.mark.parametrize("raw", ['{"a":1,"a":2}', '{"a":NaN}', '{"a":Infinity}'])
def test_strict_json(raw):
    with pytest.raises(mod.BindingError):
        mod.strict_json(raw)


@pytest.mark.parametrize("variant", ["accepted", "original", "extra_lf", "crlf", "space"])
def test_accepted_eof_wire_is_exactly_one_reviewed_identity(variant):
    original = mod.frozen_body()
    bodies = {"accepted": original[:-1], "original": original, "extra_lf": original+b"\n",
              "crlf": original.replace(b"\n", b"\r\n"), "space": original[:-1]+b" "}
    command = saved_command()
    command["Content"] = base64.b64encode(bodies[variant]).decode()
    result = mod.settings(command, "cmd-580w5nc8", accepted_eof_wire=True)
    assert result["settings_accepted"] is (variant == "accepted")
    if variant == "accepted":
        assert result["verified_body_sha256"] == mod.EOF_WIRE_SHA256
        assert result["observed_body_bytes"] == mod.EOF_WIRE_BYTES
