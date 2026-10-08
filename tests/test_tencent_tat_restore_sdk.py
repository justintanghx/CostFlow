"""Official pinned SDK serialization tests; dummy credentials, mocked transport."""

import base64
import importlib.util
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/tencent_tat_restore.py"
SPEC = importlib.util.spec_from_file_location("restore_sdk_test", SCRIPT)
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)
try:
    AVAILABLE = all(tool.report.reader.importlib.metadata.version(name) == version
                    for name, version in tool.report.reader.SDK_PINS.items())
except tool.report.reader.importlib.metadata.PackageNotFoundError:
    AVAILABLE = False


@unittest.skipUnless(AVAILABLE, "optional pinned SDK unavailable")
class SDKTests(unittest.TestCase):
    def binding(self):
        _, manifest = tool.carrier.package()
        return tool.FixedBinding({"schema": "costflow.same_host_restore_binding.v1", "command_id": "cmd-test900a",
            "instance_id": "lhins-test900a", "manifest_sha256": tool.carrier.digest(manifest), "input_sha256": "a" * 64,
            "execution_enabled": True, "owner_approved": True, "native_tat_termination_qualified": True,
            "qualification_reference": "synthetic-only"})

    def reply(self, payload):
        import requests
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps({"Response": {**payload, "RequestId": "38e98d65-6e3f-4ba2-b647-c6808b461276"}}).encode()
        response._content_consumed = True
        return response

    def test_real_sdk_900_pipeline_signed_once_and_polls_past_90_without_overrides(self):
        binding, observed, clock = self.binding(), [], [10000.0]
        models = tool.report.reader._sdk()[-1]
        def sleeper(seconds):
            clock[0] += seconds
        def send(_adapter, prepared, **options):
            action = prepared.headers["X-TC-Action"]
            payload = json.loads(prepared.body)
            observed.append((action, payload))
            self.assertTrue(prepared.headers["Authorization"].startswith("TC3-HMAC-SHA256"))
            self.assertEqual(options["timeout"], 25)
            self.assertEqual(options["verify"], str(tool.report.reader.SYSTEM_CA))
            self.assertTrue(options["stream"])
            if action == "DescribeCommands":
                return self.reply({"TotalCount": 1, "CommandSet": [{**binding.settings, "CommandId": binding.command,
                    "DefaultParameters": "", "DefaultParameterConfs": []}]})
            if action == "InvokeCommand":
                self.assertEqual(payload, {"CommandId": binding.command, "InstanceIds": [binding.instance]})
                return self.reply({"InvocationId": "inv-synthetic900"})
            receipt = {"schema": "costflow.same_host_restore_carrier_result.v1", "status": "batch_passed",
                "cleanup_verified": True, "manifest_sha256": binding.hashes["manifest_sha256"],
                "input_sha256": binding.hashes["input_sha256"], "elapsed_seconds": 110, "total_seconds": 900,
                "production_modified": False, "complete_recovery_qualified": False, "native_qualification_inferred": False}
            return self.reply({"TotalCount": 1, "InvocationTaskSet": [{"InvocationId": "inv-synthetic900",
                "InvocationTaskId": "invt-synthetic900", "CommandId": binding.command, "InstanceId": binding.instance,
                "TaskStatus": "RUNNING" if clock[0] < 10110 else "SUCCESS", "CommandDocument": binding.settings,
                "TaskResult": {"ExitCode": 0, "Dropped": 0, "OutputUrl": "", "OutputUploadCOSErrorInfo": "",
                    "Output": base64.b64encode(tool.carrier.canonical(receipt)).decode()}}]})
        with (tempfile.TemporaryDirectory() as directory,
              patch.object(tool.report.time, "monotonic", side_effect=lambda: clock[0]),
              patch.object(tool.report.time, "clock_gettime_ns", side_effect=lambda _id: int(clock[0] * 10**9)),
              patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=send),
              patch("requests.sessions.get_netrc_auth", side_effect=AssertionError("netrc forbidden")),
              patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
              tool.OneShotGuard(binding, state_dir=Path(directory) / "state") as guard):
            protocol = tool.report.Protocol(binding, deadline=clock[0] + 900, max_polls=180)
            client = tool.report.make_client("SYNTHETIC_ID", "SYNTHETIC_KEY", protocol)
            result = tool.collect(client, models, protocol, guard, binding, sleeper=sleeper)
        self.assertEqual(result["status"], "batch_passed")
        self.assertEqual(sum(action == "InvokeCommand" for action, _ in observed), 1)
        polls = [payload for action, payload in observed if action == "DescribeInvocationTasks"]
        self.assertEqual(len(polls), 23)
        self.assertTrue(all(payload["Filters"][2]["Values"] == ["inv-synthetic900"] for payload in polls))
        self.assertFalse(result["complete_recovery_qualified"])

    def test_guarded_signed_request_rejects_parameter_and_timeout_overrides_before_send(self):
        from tencentcloud.common.exception.tencent_cloud_sdk_exception import (
            TencentCloudSDKException,
        )

        binding = self.binding()
        protocol = tool.report.Protocol(binding, deadline=tool.time.monotonic() + 900, max_polls=180)
        models = tool.report.reader._sdk()[-1]
        with (patch("requests.adapters.HTTPAdapter.send", side_effect=AssertionError("transport forbidden")) as sent,
              patch.object(socket, "socket", side_effect=AssertionError("network forbidden"))):
            client = tool.report.make_client("SYNTHETIC_ID", "SYNTHETIC_KEY", protocol)
            protocol.expect("InvokeCommand", binding.payload("InvokeCommand"))
            for extra in ({"Timeout": 900}, {"Parameters": "{}"}, {"OutputCOSBucketUrl": "https://synthetic.invalid"}):
                request = models.InvokeCommandRequest()
                request.from_json_string(json.dumps({**binding.payload("InvokeCommand"), **extra}))
                with self.subTest(extra=extra), self.assertRaises((tool.report.ReportError, TencentCloudSDKException)):
                    client.InvokeCommand(request)
        sent.assert_not_called()


if __name__ == "__main__":
    unittest.main()
