"""Offline fixed-report contracts: synthetic SDK responses and local temp state."""

import base64
import copy
import importlib.util
import io
import json
import logging
import socket
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if sys.platform != "linux":
    raise unittest.SkipTest("fixed report adapter requires saved Linux; no Windows qualification")

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/tencent_tat_report.py"
SPEC = importlib.util.spec_from_file_location("costflow_tat_report_test", SCRIPT)
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)
INVOCATION = "synthetic-invocation-123"
TASK = "synthetic-task-123"
SECRET = "SYNTHETIC_PRIVATE_KEY_NEVER_PRINT"
SECRET_ID = "SYNTHETIC_PRIVATE_ID_NEVER_PRINT"
REQUEST_ID = "38e98d65-6e3f-4ba2-b647-c6808b461276"
NOW = 1791026400
try:
    SDK_AVAILABLE = all(
        tool.reader.importlib.metadata.version(name) == version
        for name, version in tool.reader.SDK_PINS.items()
    )
except tool.reader.importlib.metadata.PackageNotFoundError:
    SDK_AVAILABLE = False


def report():
    return {
        "schema": "costflow.read_only_host_inventory.v2",
        "status": "observed",
        "routine_sha256": tool.HELPER_HASH,
        "instance_id": tool.INSTANCE,
        "observed_at": tool.datetime.fromtimestamp(NOW, tool.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "host": {
            "uptime_seconds": 123.5,
            "memory_bytes": {
                "MemTotal": 4 * 2**30,
                "MemAvailable": 2**30,
                "SwapTotal": 2**30,
                "SwapFree": 204800,
            },
            "root_disk_bytes": {"total": 40 * 2**30, "available": 13 * 2**30},
            "cpu_count": 4,
            "cpu_sample_seconds": 1,
            "cpu_percent": 36.591,
        },
        "containers": [
            {
                "name": name,
                "image_id": "sha256:" + "a" * 64,
                "status": "running",
                "health": "healthy",
                "cpu_percent": 100.72,
                "memory_bytes": {"used": 1000, "limit": 900},
            }
            for name in tool.CONTAINERS
        ],
        "recovery_metadata": {"status": "not_supplied", "coverage_verified": False},
    }


def encoded(value=None):
    return base64.b64encode(
        (json.dumps(report() if value is None else value, separators=(",", ":")) + "\n").encode()
    ).decode()


def command(**changes):
    values = dict(
        CommandId=tool.COMMAND,
        CommandName="costflow-host-report-v2",
        CommandType="SHELL",
        Content=base64.b64encode(tool.reader.BODY).decode(),
        Username="root",
        WorkingDirectory="/",
        Timeout=50,
        EnableParameter=False,
        DefaultParameters="{}",
        DefaultParameterConfs=[],
        OutputCOSBucketUrl="",
        OutputCOSKeyPrefix="",
    )
    return SimpleNamespace(**(values | changes))


def command_reply(**changes):
    return SimpleNamespace(
        **(dict(TotalCount=1, CommandSet=[command()], RequestId=REQUEST_ID) | changes)
    )


def task_reply(**changes):
    document = command()
    result = SimpleNamespace(
        ExitCode=0, Dropped=0, Output=encoded(), OutputUrl="", OutputUploadCOSErrorInfo=""
    )
    task = SimpleNamespace(
        **(
            dict(
                InvocationId=INVOCATION,
                InvocationTaskId=TASK,
                CommandId=tool.COMMAND,
                InstanceId=tool.INSTANCE,
                TaskStatus="SUCCESS",
                CommandDocument=document,
                TaskResult=result,
                ErrorInfo=SECRET,
            )
            | changes
        )
    )
    return SimpleNamespace(TotalCount=1, InvocationTaskSet=[task], RequestId=REQUEST_ID)


class Request:
    def from_json_string(self, text):
        self.payload = json.loads(text)


MODELS = SimpleNamespace(
    **{
        action + "Request": Request
        for action in ("DescribeCommands", "InvokeCommand", "DescribeInvocationTasks")
    }
)


class FakeClient:
    def __init__(self, settings=None, invoke=None, tasks=None):
        self.settings = settings or command_reply()
        self.invoke = invoke or SimpleNamespace(InvocationId=INVOCATION, RequestId=REQUEST_ID)
        self.tasks = tasks or [task_reply()]
        self.calls = []

    def record(self, action, request, value):
        self.calls.append((action, request.payload))
        if isinstance(value, BaseException):
            raise value
        return value

    def DescribeCommands(self, request):
        return self.record("DescribeCommands", request, self.settings)

    def InvokeCommand(self, request):
        return self.record("InvokeCommand", request, self.invoke)

    def DescribeInvocationTasks(self, request):
        index = sum(action == "DescribeInvocationTasks" for action, _ in self.calls)
        return self.record(
            "DescribeInvocationTasks", request, self.tasks[min(index, len(self.tasks) - 1)]
        )


class PoisonEnvironment:
    def get(self, *_args):
        raise AssertionError("environment values forbidden")

    def __getitem__(self, _key):
        raise AssertionError("environment values forbidden")


class ReportTests(unittest.TestCase):
    def test_default_import_cli_and_disabled_gate_no_sdk_credentials_state_or_network(self):
        output = io.StringIO()
        with (
            patch.object(tool.reader.os, "environ", PoisonEnvironment()),
            patch.object(tool.reader, "_sdk", side_effect=AssertionError("SDK forbidden")),
            patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
            patch.object(tool.Guard, "__enter__", side_effect=AssertionError("state forbidden")),
            redirect_stdout(output),
        ):
            fresh = importlib.util.module_from_spec(SPEC)
            SPEC.loader.exec_module(fresh)
            self.assertEqual(fresh.main([]), 0)
            with self.assertRaisesRegex(tool.ReportError, "ReportActivationBlocked"):
                tool.live_report(authorized=True)
        self.assertFalse(json.loads(output.getvalue())["credentials_accessed"])

    def test_live_flag_and_arguments_cannot_select_inputs_or_leak_values(self):
        with self.assertRaisesRegex(tool.ReportError, "LiveReportFlagRequired"):
            tool.live_report()
        for args in (
            ["--live"],
            ["--live-report", SECRET],
            ["--state", SECRET],
            ["--command", SECRET],
        ):
            output, error = io.StringIO(), io.StringIO()
            with redirect_stdout(output), redirect_stderr(error):
                self.assertEqual(tool.main(args), 1)
            self.assertNotIn(SECRET, output.getvalue() + error.getvalue())

    def test_activation_requires_exact_policy_ids_receipts_and_designated_task(self):
        # Exercise the accepted report binding without changing D's disabled
        # production connection proposal or importing its prior live ledger.
        value = json.loads((SCRIPT.parents[1] / "tests/fixtures/tencent-fixed-report-activation.json").read_text())
        activation = value["pc_off_fixed_report_route_proposal"]["fixed_adapter_activation"]
        booleans = (
            "enabled",
            "owner_approval_confirmed",
            "grant_association_confirmed",
            "network_route_confirmed",
            "designated_state_continuity_confirmed",
        )
        references = (
            "owner_approval_reference",
            "grant_confirmation_reference",
            "network_confirmation_reference",
            "state_confirmation_reference",
        )
        activation.update({key: True for key in booleans})
        activation.update({key: "synthetic-reference" for key in references})
        with patch.object(Path, "read_text", return_value=json.dumps(value)):
            tool.require_activation()
        for key in (*booleans, *references, "execution_task_id"):
            drifted = copy.deepcopy(value)
            drifted["pc_off_fixed_report_route_proposal"]["fixed_adapter_activation"][key] = None
            with (
                self.subTest(key=key),
                patch.object(Path, "read_text", return_value=json.dumps(drifted)),
                self.assertRaises(tool.ReportError),
            ):
                tool.require_activation()
        drifted = copy.deepcopy(value)
        drifted["proposed_policy_for_owner_review_only"]["statement"][0]["resource"] = ["*"]
        with (
            patch.object(Path, "read_text", return_value=json.dumps(drifted)),
            self.assertRaises(tool.ReportError),
        ):
            tool.require_activation()

    def test_valid_observations_include_stopped_unhealthy_and_over_one_cpu(self):
        value = report()
        value["containers"][0].update(status="exited", health="unhealthy")
        self.assertEqual(tool.validate_report(encoded(value), NOW, NOW + 40), value)

    def test_closed_schema_types_id_hash_container_set_memory_and_metadata(self):
        mutations = [
            lambda v: v.update(secret=SECRET),
            lambda v: v.pop("host"),
            lambda v: v.update(routine_sha256="0" * 64),
            lambda v: v.update(instance_id="other"),
            lambda v: v["host"].update(cpu_percent=True),
            lambda v: v["host"].update(cpu_count=4.0),
            lambda v: v["host"].update(cpu_sample_seconds=2),
            lambda v: v["host"].update(cpu_percent=101),
            lambda v: v["host"].update(uptime_seconds=10**1000),
            lambda v: v["host"]["memory_bytes"].update(MemAvailable=2**50),
            lambda v: v["containers"].pop(),
            lambda v: v["containers"][1].update(name=v["containers"][0]["name"]),
            lambda v: v["containers"][0].update(image_id=SECRET),
            lambda v: v["containers"][0].update(cpu_percent=-1),
            lambda v: v["containers"][0].update(status=[]),
            lambda v: v["containers"][0].update(health={}),
            lambda v: v["containers"][0].update(Env=[SECRET]),
            lambda v: v["recovery_metadata"].update(coverage_verified=True),
            lambda v: v["recovery_metadata"].update(status="owner_asserted_unverified"),
        ]
        for mutate in mutations:
            value = report()
            mutate(value)
            with self.subTest(mutate=mutate), self.assertRaises(tool.ReportError):
                tool.validate_report(encoded(value), NOW, NOW)

    def test_duplicate_keys_profile_text_multiline_nonfinite_depth_and_bounds(self):
        raw = base64.b64decode(encoded())
        cases = [
            SECRET.encode() + raw,
            raw + SECRET.encode(),
            raw + b"\n",
            raw.replace(b'"status":"observed"', b'"status":"observed","status":"observed"'),
            raw.replace(b'"cpu_count":4', b'"cpu_count":4,"cpu_count":4'),
            raw.replace(b"36.591", b"NaN"),
            raw.replace(b"36.591", b"1e9999"),
            b"[" * 6000 + b"]" * 6000 + b"\n",
            b"x" * (tool.MAX_OUTPUT_BYTES + 1),
        ]
        for data in cases:
            with self.subTest(size=len(data)), self.assertRaises(tool.ReportError):
                tool.validate_report(base64.b64encode(data).decode(), NOW, NOW)
        for value in ("!base64", "A" * 32769, None):
            with self.subTest(value_type=type(value)), self.assertRaises(tool.ReportError):
                tool.validate_report(value, NOW, NOW)

    def test_report_time_must_match_dispatch_window_and_be_fresh(self):
        for submitted, now in ((NOW + 61, NOW), (NOW - 301, NOW + 301), (NOW - 500, NOW - 61)):
            with self.subTest(submitted=submitted, now=now), self.assertRaises(tool.ReportError):
                tool.validate_report(encoded(), submitted, now)

    def test_error_text_and_unknown_codes_are_discarded(self):
        class Error(Exception):
            def __str__(self):
                raise AssertionError("must not format diagnostics")

        self.assertEqual(tool.safe_error(Error(SECRET))["code"], "SanitizedClientError")
        self.assertEqual(tool.safe_error(tool.ReportError(SECRET))["code"], "SanitizedClientError")


class GuardPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name) / "ops"
        self.state_patch = patch.object(tool, "STATE_DIR", self.state)
        self.clock_patch = patch.object(tool.time, "time", return_value=NOW)
        self.sleep_patch = patch.object(tool.time, "sleep")
        self.state_patch.start()
        self.clock_patch.start()
        self.sleep_patch.start()

    def tearDown(self):
        self.sleep_patch.stop()
        self.clock_patch.stop()
        self.state_patch.stop()
        self.temp.cleanup()

    def run_report(self, client):
        with tool.Guard() as guard:
            return tool.collect(client, MODELS, tool.Protocol(), guard, (SECRET_ID, SECRET))

    def ledger(self):
        return json.loads((self.state / "host-report.state.json").read_text())

    def test_pre_read_single_submission_exact_poll_and_sanitized_success(self):
        client = FakeClient()
        value = self.run_report(client)
        self.assertEqual(value["result"], "success")
        self.assertNotIn(SECRET, json.dumps(value))
        self.assertEqual(
            client.calls,
            [
                ("DescribeCommands", tool.reader.payload_for()),
                ("InvokeCommand", tool.invoke_payload()),
                ("DescribeInvocationTasks", tool.task_payload(INVOCATION)),
            ],
        )
        self.assertTrue(self.ledger()["terminal"])
        self.assertFalse(self.ledger()["blocked"])
        second = FakeClient()
        self.assertEqual(self.run_report(second)["error"]["code"], "HourlyLimit")
        self.assertNotIn("InvokeCommand", [action for action, _ in second.calls])

    def test_changed_settings_stop_before_reservation_or_submission(self):
        client = FakeClient(settings=command_reply(CommandSet=[command(Timeout=51)]))
        self.assertEqual(self.run_report(client)["error"]["code"], "SettingsRejected")
        self.assertEqual(len(client.calls), 1)
        self.assertIsNone(self.ledger()["submitted_at"])

    def test_lock_contention_is_nonblocking_and_no_replaced_lock_inode(self):
        with tool.Guard() as first:
            inode = (self.state / "host-report.lock").stat().st_ino
            with self.assertRaisesRegex(tool.ReportError, "ReportAlreadyRunning"):
                with tool.Guard():
                    self.fail("second lock acquired")
            first.reserve()
            self.assertEqual((self.state / "host-report.lock").stat().st_ino, inode)

    def test_lost_lock_ledger_or_both_never_reinitialize_established_state(self):
        for index, names in enumerate(
            (
                ("host-report.lock",),
                ("host-report.state.json",),
                ("host-report.lock", "host-report.state.json"),
            )
        ):
            state = Path(self.temp.name) / ("loss" + str(index))
            with self.subTest(names=names), patch.object(tool, "STATE_DIR", state):
                with tool.Guard() as guard:
                    guard.reserve()
                for name in names:
                    (state / name).unlink()  # Literal synthetic test-owned file only.
                with self.assertRaisesRegex(tool.ReportError, "LedgerInvalid"):
                    with tool.Guard():
                        self.fail("lost files adopted")
                for name in names:
                    self.assertFalse((state / name).exists())

    def test_known_hex_shaped_credential_cannot_cross_success_output(self):
        with tool.Guard() as guard:
            result = tool.collect(FakeClient(), MODELS, tool.Protocol(), guard, ("a" * 32,))
        self.assertEqual(result["error"]["code"], "OutputRejected")
        self.assertNotIn("a" * 32, json.dumps(result))
        self.assertTrue(self.ledger()["blocked"])

    def test_known_pending_after_hour_reads_only_and_stale_result_blocks(self):
        with tool.Guard() as guard:
            guard.reserve()
            guard.record["invocation_id"] = INVOCATION
            guard.save()
        second = FakeClient()
        with patch.object(tool.time, "time", return_value=NOW + 7200):
            result = self.run_report(second)
        self.assertEqual(result["error"]["code"], "ReportStale")
        self.assertEqual(
            [action for action, _ in second.calls], ["DescribeCommands", "DescribeInvocationTasks"]
        )

    def test_monotonic_deadline_stops_before_any_further_request(self):
        client = FakeClient()
        protocol = tool.Protocol()
        with (
            tool.Guard() as guard,
            patch.object(tool.time, "monotonic", return_value=protocol.deadline + 1),
        ):
            result = tool.collect(client, MODELS, protocol, guard)
        self.assertEqual(result["error"]["code"], "ReportDeadline")
        self.assertEqual(client.calls, [])

    def test_fsync_failure_prevents_submission(self):
        client = FakeClient()
        with tool.Guard() as guard, patch.object(tool.os, "fsync", side_effect=OSError(SECRET)):
            result = tool.collect(client, MODELS, tool.Protocol(), guard)
        self.assertEqual(result["result"], "error")
        self.assertNotIn("InvokeCommand", [action for action, _ in client.calls])

    def test_first_directory_durability_failure_blocks_initialization_and_retry(self):
        with patch.object(tool.os, "fsync", side_effect=OSError("synthetic fsync failure")):
            with self.assertRaises(OSError):
                with tool.Guard():
                    self.fail("unsynced parent accepted")
        self.assertTrue(self.state.is_dir())
        self.assertEqual(list(self.state.iterdir()), [])
        with self.assertRaisesRegex(tool.ReportError, "LedgerInvalid"):
            with tool.Guard():
                self.fail("partial initialization recreated")

    def test_attempt_is_durable_before_send_and_every_ambiguous_failure_keeps_it(self):
        class CheckingClient(FakeClient):
            def InvokeCommand(inner, request):
                stored = self.ledger()
                self.assertEqual(stored["submitted_at"], NOW)
                self.assertFalse(stored["terminal"])
                return super().InvokeCommand(request)

        for failure in (
            RuntimeError(SECRET),
            KeyboardInterrupt(),
            tool.ReportError("ReportDeadline"),
            SimpleNamespace(InvocationId=None),
            SimpleNamespace(InvocationId="https://" + SECRET),
        ):
            with self.subTest(kind=type(failure)):
                # Independent synthetic saved environments; never clear a live ledger.
                self.state = Path(self.temp.name) / (
                    "case" + str(len(list(Path(self.temp.name).iterdir())))
                )
                with patch.object(tool, "STATE_DIR", self.state):
                    client = CheckingClient(invoke=failure)
                    self.assertEqual(self.run_report(client)["result"], "error")
                    self.assertEqual(
                        sum(action == "InvokeCommand" for action, _ in client.calls), 1
                    )
                    with patch.object(tool.time, "time", return_value=NOW + 7200):
                        second = FakeClient()
                        self.assertEqual(
                            self.run_report(second)["error"]["code"], "UnresolvedSubmission"
                        )
                        self.assertEqual(second.calls, [])

    def test_pending_deadline_resumes_only_exact_read_after_hour_without_resubmit(self):
        pending = task_reply(TaskStatus="RUNNING", CommandDocument=None, TaskResult=None)
        first = FakeClient(tasks=[pending])
        self.assertEqual(self.run_report(first)["error"]["code"], "PollLimit")
        self.assertEqual(
            sum(action == "DescribeInvocationTasks" for action, _ in first.calls), tool.MAX_POLLS
        )
        second = FakeClient()
        self.assertEqual(self.run_report(second)["result"], "success")
        self.assertEqual(
            [action for action, _ in second.calls], ["DescribeCommands", "DescribeInvocationTasks"]
        )

    def test_wrong_task_identity_is_rejected_before_document_and_output_access(self):
        class Wrong:
            InvocationId = "wrong"
            CommandId = tool.COMMAND
            InstanceId = tool.INSTANCE

            @property
            def CommandDocument(self):
                raise AssertionError("unrelated document forbidden")

            @property
            def TaskResult(self):
                raise AssertionError("unrelated output forbidden")

        response = SimpleNamespace(TotalCount=1, InvocationTaskSet=[Wrong()], RequestId=REQUEST_ID)
        self.assertEqual(
            self.run_report(FakeClient(tasks=[response]))["error"]["code"], "TaskRejected"
        )

    def test_terminal_result_drift_truncation_upload_and_failure_block_future_calls(self):
        cases = []
        for attribute, value in (
            ("Dropped", 1),
            ("ExitCode", True),
            ("OutputUrl", SECRET),
            ("OutputUploadCOSErrorInfo", SECRET),
            ("Output", encoded() + "bad"),
        ):
            response = task_reply()
            setattr(response.InvocationTaskSet[0].TaskResult, attribute, value)
            cases.append(response)
        response = task_reply()
        response.InvocationTaskSet[0].CommandDocument.Username = SECRET
        cases.extend([response, task_reply(TaskStatus="FAILED")])
        for index, response in enumerate(cases):
            with (
                self.subTest(index=index),
                patch.object(tool, "STATE_DIR", Path(self.temp.name) / str(index)),
            ):
                value = self.run_report(FakeClient(tasks=[response]))
                self.assertEqual(value["result"], "error")
                self.assertNotIn(SECRET, json.dumps(value))
                with self.assertRaisesRegex(tool.ReportError, "ReportBlocked"):
                    self.run_report(FakeClient())

    def test_malformed_empty_symlink_and_clock_rollback_ledgers_fail_closed(self):
        with tool.Guard():
            pass
        ledger = self.state / "host-report.state.json"
        initial = ledger.read_text()
        for text in ("", "{}", '{"schema":"x","schema":"x"}'):
            ledger.write_text(text)
            with self.subTest(text=text), self.assertRaises(tool.ReportError):
                with tool.Guard():
                    pass
        ledger.write_text(initial)  # Restore only the known synthetic idle fixture.
        with tool.Guard() as guard:
            guard.reserve()
        with (
            patch.object(tool.time, "time", return_value=NOW - 1),
            self.assertRaisesRegex(tool.ReportError, "ClockRollback"),
        ):
            with tool.Guard():
                pass
        ledger.unlink()
        ledger.symlink_to(Path(self.temp.name) / "not-a-ledger")
        with self.assertRaisesRegex(tool.ReportError, "LedgerInvalid"):
            with tool.Guard():
                pass

    def test_sdk_noise_never_reaches_stdout_stderr_or_result(self):
        class Noisy(FakeClient):
            def DescribeCommands(self, request):
                print(SECRET)
                print(SECRET, file=tool.sys.stderr)
                logging.getLogger("tencentcloud").critical(SECRET)
                return super().DescribeCommands(request)

        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            value = self.run_report(Noisy())
        self.assertEqual(output.getvalue() + error.getvalue(), "")
        self.assertNotIn(SECRET, json.dumps(value))


@unittest.skipUnless(SDK_AVAILABLE, "optional pinned Tencent SDK not installed")
class SDKTests(unittest.TestCase):
    def setUp(self):
        from tencentcloud.common.exception.tencent_cloud_sdk_exception import (
            TencentCloudSDKException,
        )

        self.sdk_error = TencentCloudSDKException

    def reply(self, payload=None, *, status=200, headers=None):
        import requests

        response = requests.Response()
        response.status_code = status
        response.headers.update(headers or {})
        response._content = json.dumps(
            {"Response": payload or {"InvocationId": INVOCATION, "RequestId": REQUEST_ID}}
        ).encode()
        response._content_consumed = True
        return response

    def test_real_sdk_signs_exact_actions_once_tls_and_never_network_or_netrc(self):
        protocol = tool.Protocol()
        models = tool.reader._sdk()[-1]
        observed = []

        def send(adapter, prepared, **options):
            observed.append((prepared.headers["X-TC-Action"], json.loads(prepared.body)))
            self.assertTrue(prepared.headers["Authorization"].startswith("TC3-HMAC-SHA256"))
            self.assertEqual(options["verify"], str(tool.reader.SYSTEM_CA))
            return self.reply()

        with (
            patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=send) as adapter,
            patch(
                "requests.sessions.get_netrc_auth", side_effect=AssertionError("netrc forbidden")
            ),
            patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
        ):
            client = tool.make_client(SECRET_ID, SECRET, protocol)
            protocol.expect("InvokeCommand", tool.invoke_payload())
            request = models.InvokeCommandRequest()
            request.from_json_string(json.dumps(tool.invoke_payload()))
            self.assertEqual(client.InvokeCommand(request).InvocationId, INVOCATION)
            with self.assertRaises((tool.ReportError, self.sdk_error)):
                client.InvokeCommand(request)
        self.assertEqual(adapter.call_count, 1)
        self.assertEqual(observed, [("InvokeCommand", tool.invoke_payload())])

    def test_full_actual_sdk_pipeline_has_only_pre_read_one_submit_and_exact_poll(self):
        observed = []
        protocol = tool.Protocol()
        models = tool.reader._sdk()[-1]

        def send(adapter, prepared, **options):
            action = prepared.headers["X-TC-Action"]
            observed.append((action, json.loads(prepared.body)))
            self.assertTrue(prepared.headers["Authorization"].startswith("TC3-HMAC-SHA256"))
            self.assertEqual(options["verify"], str(tool.reader.SYSTEM_CA))
            payload = (
                command_reply()
                if action == "DescribeCommands"
                else (
                    task_reply()
                    if action == "DescribeInvocationTasks"
                    else SimpleNamespace(InvocationId=INVOCATION, RequestId=REQUEST_ID)
                )
            )
            return self.reply(json.loads(json.dumps(payload, default=vars)))

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(tool, "STATE_DIR", Path(directory) / "saved-state"),
            patch.object(tool.time, "time", return_value=NOW),
            patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=send),
            patch(
                "requests.sessions.get_netrc_auth", side_effect=AssertionError("netrc forbidden")
            ),
            patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
            tool.Guard() as guard,
        ):
            with tool.reader._retained._quiet_sdk():
                client = tool.make_client(SECRET_ID, SECRET, protocol)
            result = tool.collect(client, models, protocol, guard, (SECRET_ID, SECRET))
        self.assertEqual(result["result"], "success")
        self.assertEqual(
            observed,
            [
                ("DescribeCommands", tool.reader.payload_for()),
                ("InvokeCommand", tool.invoke_payload()),
                ("DescribeInvocationTasks", tool.task_payload(INVOCATION)),
            ],
        )

    def test_native_sdk_absent_or_null_result_fields_never_become_verified_empty(self):
        models = tool.reader._sdk()[-1]
        for section, field, absent in (
            ("CommandDocument", "OutputCOSBucketUrl", True),
            ("CommandDocument", "OutputCOSKeyPrefix", False),
            ("TaskResult", "OutputUrl", True),
            ("TaskResult", "OutputUploadCOSErrorInfo", False),
            ("TaskResult", "Dropped", True),
        ):
            protocol = tool.Protocol()

            def send(adapter, prepared, section=section, field=field, absent=absent, **options):
                action = prepared.headers["X-TC-Action"]
                payload = (
                    command_reply()
                    if action == "DescribeCommands"
                    else (
                        task_reply()
                        if action == "DescribeInvocationTasks"
                        else SimpleNamespace(InvocationId=INVOCATION, RequestId=REQUEST_ID)
                    )
                )
                raw = json.loads(json.dumps(payload, default=vars))
                if action == "DescribeInvocationTasks":
                    selected = raw["InvocationTaskSet"][0][section]
                    if absent:
                        selected.pop(field)
                    else:
                        selected[field] = None
                return self.reply(raw)

            with (
                self.subTest(section=section, field=field, absent=absent),
                tempfile.TemporaryDirectory() as directory,
                patch.object(tool, "STATE_DIR", Path(directory) / "saved-state"),
                patch.object(tool.time, "time", return_value=NOW),
                patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=send),
                patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
                tool.Guard() as guard,
            ):
                with tool.reader._retained._quiet_sdk():
                    client = tool.make_client(SECRET_ID, SECRET, protocol)
                result = tool.collect(client, models, protocol, guard, (SECRET_ID, SECRET))
                self.assertTrue(guard.record["blocked"])
            self.assertEqual(result["result"], "error")
            self.assertEqual(
                result["error"]["code"],
                "SettingsRejected" if section == "CommandDocument" else "OutputRejected",
            )
            self.assertNotIn(SECRET, json.dumps(result))

    def test_signed_adapter_bounds_chunked_response_before_sdk_parsing(self):
        protocol = tool.Protocol()
        models = tool.reader._sdk()[-1]
        response = self.reply()
        with (
            patch.object(response, "iter_content", return_value=iter([b"x" * 1024] * 65)),
            patch.object(response, "close") as close,
            patch("requests.adapters.HTTPAdapter.send", return_value=response) as send,
        ):
            client = tool.make_client(SECRET_ID, SECRET, protocol)
            protocol.expect("InvokeCommand", tool.invoke_payload())
            request = models.InvokeCommandRequest()
            request.from_json_string(json.dumps(tool.invoke_payload()))
            with self.assertRaises((tool.reader.ReadOnlyError, self.sdk_error)):
                client.InvokeCommand(request)
        send.assert_called_once()
        close.assert_called_once()

    def test_redirect_body_bounds_and_network_errors_never_retry(self):
        models = tool.reader._sdk()[-1]
        for status in (301, 302, 303, 304, 307, 308):
            response = self.reply(status=status, headers={"Location": "https://" + SECRET})
            protocol = tool.Protocol()
            with (
                self.subTest(status=status),
                patch("requests.adapters.HTTPAdapter.send", return_value=response) as send,
                patch.object(
                    response, "iter_content", side_effect=AssertionError("redirect body forbidden")
                ),
                patch.object(response, "close") as close,
            ):
                client = tool.make_client(SECRET_ID, SECRET, protocol)
                protocol.expect("InvokeCommand", tool.invoke_payload())
                request = models.InvokeCommandRequest()
                request.from_json_string(json.dumps(tool.invoke_payload()))
                with self.assertRaises((tool.ReportError, self.sdk_error)):
                    client.InvokeCommand(request)
            send.assert_called_once()
            close.assert_called_once()
        protocol = tool.Protocol()
        with patch("requests.adapters.HTTPAdapter.send", side_effect=RuntimeError(SECRET)) as send:
            client = tool.make_client(SECRET_ID, SECRET, protocol)
            protocol.expect("InvokeCommand", tool.invoke_payload())
            request = models.InvokeCommandRequest()
            request.from_json_string(json.dumps(tool.invoke_payload()))
            with self.assertRaises((tool.ReportError, self.sdk_error)):
                client.InvokeCommand(request)
            send.assert_called_once()

    def test_transport_rejects_override_extra_action_id_tls_and_poll_budget(self):
        protocol = tool.Protocol()
        protocol.expect("InvokeCommand", tool.invoke_payload())
        prepared = SimpleNamespace(
            url="https://" + tool.ENDPOINT,
            method="POST",
            body=json.dumps(tool.invoke_payload()),
            headers={
                "Host": tool.ENDPOINT,
                "X-TC-Action": "InvokeCommand",
                "X-TC-Region": tool.REGION,
                "X-TC-Version": tool.VERSION,
            },
        )
        options = dict(
            verify=str(tool.reader.SYSTEM_CA),
            allow_redirects=False,
            stream=True,
            timeout=tool.reader.REQUEST_TIMEOUT,
            cert=None,
        )
        protocol.guard(prepared, options)
        for extra in (
            "Parameters",
            "Username",
            "WorkingDirectory",
            "Timeout",
            "OutputCOSBucketUrl",
            "OutputCOSKeyPrefix",
        ):
            with self.subTest(extra=extra), self.assertRaises(tool.ReportError):
                protocol.guard(
                    SimpleNamespace(
                        **(
                            vars(prepared)
                            | {"body": json.dumps(tool.invoke_payload() | {extra: SECRET})}
                        )
                    ),
                    options,
                )
        for change in (
            dict(verify=False),
            dict(allow_redirects=True),
            dict(timeout=90),
            dict(stream=False),
        ):
            with self.subTest(change=change), self.assertRaises(tool.ReportError):
                protocol.guard(prepared, options | change)
        protocol.expect("DescribeInvocationTasks", tool.task_payload(INVOCATION))
        for _ in range(tool.MAX_POLLS):
            protocol.consume()
        with self.assertRaisesRegex(tool.ReportError, "RequestBudgetExhausted"):
            protocol.consume()


if __name__ == "__main__":
    unittest.main()
