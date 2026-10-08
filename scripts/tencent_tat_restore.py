"""Disabled-by-default 900-second adapter over the retained TAT SDK and ledger.

No Create/Modify/Cancel API exists here. One separate fixed command, one
submission, one durable deadline, and observations of that same Invocation.
User-specific binding and credentials remain outside the repository.
"""

from __future__ import annotations

import argparse
import base64
import importlib.util
import json
import os
import re
import stat
import time
from pathlib import Path


def neighbor(name):
    spec = importlib.util.spec_from_file_location("costflow_restore_" + name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


report = neighbor("tencent_tat_report")
carrier = neighbor("same_host_restore_carrier")
STATE = Path("/workspace/.costflow-ops-same-host-restore")
BINDING = Path("/workspace/.costflow-same-host-restore.binding.json")
FIELDS = {"schema", "command_id", "instance_id", "manifest_sha256", "input_sha256",
          "execution_enabled", "owner_approved", "native_tat_termination_qualified", "qualification_reference"}


class FixedBinding:
    def __init__(self, record):
        report.closed(record, FIELDS)
        if (record["schema"] != "costflow.same_host_restore_binding.v1"
                or type(record["command_id"]) is not str or re.fullmatch(r"cmd-[a-z0-9]{8}", record["command_id"]) is None
                or record["command_id"] in (report.COMMAND, "cmd-580w5nc8")
                or type(record["instance_id"]) is not str or re.fullmatch(r"lhins-[a-z0-9]{8}", record["instance_id"]) is None
                or any(type(record[key]) is not str or carrier.HEX.fullmatch(record[key]) is None
                       for key in ("manifest_sha256", "input_sha256"))
                or any(record[key] is not True for key in
                       ("execution_enabled", "owner_approved", "native_tat_termination_qualified"))
                or type(record["qualification_reference"]) is not str
                or not 1 <= len(record["qualification_reference"]) <= 128):
            report.fail("ReportActivationBlocked")
        _, raw = carrier.package()
        if carrier.digest(raw) != record["manifest_sha256"]:
            report.fail("SettingsRejected")
        self.settings, self.hashes = carrier.definition(carrier.strict(raw), record["input_sha256"])
        self.command, self.instance = record["command_id"], record["instance_id"]
        self.operation = carrier.digest(carrier.canonical(record))
        self.invocation = None

    def payload(self, action, supplied=None):
        if action == "DescribeCommands":
            return {"CommandIds": [self.command], "Limit": 1, "Offset": 0}
        if action == "InvokeCommand":
            return {"CommandId": self.command, "InstanceIds": [self.instance]}
        if action == "DescribeInvocationTasks" and self.invocation is not None:
            return {"Filters": [{"Name": "command-id", "Values": [self.command]},
                                {"Name": "instance-id", "Values": [self.instance]},
                                {"Name": "invocation-id", "Values": [self.invocation]}],
                    "Limit": 1, "Offset": 0, "HideOutput": False}
        report.fail("ScopeRejected")

    def verify_settings(self, response):
        if (type(response.TotalCount) is not int or response.TotalCount != 1
                or type(response.CommandSet) is not list or len(response.CommandSet) != 1):
            report.fail("SettingsRejected")
        command = response.CommandSet[0]
        self.verify_document(command)
        if (command.CommandId != self.command or command.CommandName != self.settings["CommandName"]
                or command.EnableParameter is not False
                or command.DefaultParameters not in (None, "")
                or command.DefaultParameterConfs not in (None, [])):
            report.fail("SettingsRejected")

    def verify_document(self, command):
        for key in ("Content", "CommandType", "Username", "WorkingDirectory", "Timeout",
                    "OutputCOSBucketUrl", "OutputCOSKeyPrefix"):
            value = getattr(command, key, None)
            if value != self.settings[key] or type(value) is not type(self.settings[key]):
                report.fail("SettingsRejected")

    def verify_output(self, result):
        if (type(result.ExitCode) is not int or result.ExitCode != 0
                or type(result.Dropped) is not int or result.Dropped != 0
                or result.OutputUrl != "" or result.OutputUploadCOSErrorInfo != ""
                or type(result.Output) is not str or len(result.Output) > 4096):
            report.fail("OutputRejected")
        try:
            raw = base64.b64decode(result.Output, validate=True)
            record = report.strict_json(raw)
            report.closed(record, {"schema", "status", "cleanup_verified", "manifest_sha256", "input_sha256",
                "elapsed_seconds", "total_seconds", "production_modified", "complete_recovery_qualified", "native_qualification_inferred"})
            if (record["schema"] != "costflow.same_host_restore_carrier_result.v1"
                    or record["status"] != "batch_passed" or record["cleanup_verified"] is not True
                    or record["manifest_sha256"] != self.hashes["manifest_sha256"]
                    or record["input_sha256"] != self.hashes["input_sha256"]
                    or type(record["total_seconds"]) is not int or record["total_seconds"] != 900
                    or any(record[key] is not False for key in ("production_modified", "complete_recovery_qualified",
                                                               "native_qualification_inferred"))):
                report.fail("OutputRejected")
            report.number(record["elapsed_seconds"], 899.999)
            return record
        except report.ReportError:
            raise
        except Exception:
            report.fail("OutputRejected")


class OneShotGuard(report.Guard):
    def __init__(self, binding, *, state_dir=STATE):
        super().__init__(state_dir=state_dir, stem="restore-carrier",
                         schema="costflow.same_host_restore_attempt.v1." + binding.operation, operation_seconds=900)

    def reserve(self):
        if self.record["submitted_at"] is not None:
            report.fail("UnresolvedSubmission")
        super().reserve()


def collect(client, models, protocol, guard, binding, *, observe=False, reserved=False, sleeper=time.sleep, secrets=()):
    def call(action):
        payload = binding.payload(action)
        protocol.expect(action, payload)
        with report.reader._retained._quiet_sdk():
            request = getattr(models, action + "Request")()
            request.from_json_string(json.dumps(payload))
            return getattr(client, action)(request)

    if observe:
        if (guard.record["submitted_at"] is None or guard.record["terminal"]
                or guard.record["invocation_id"] is None):
            report.fail("UnresolvedSubmission")
        binding.invocation = report.identifier(guard.record["invocation_id"], secrets)
        protocol.deadline = guard.operation_deadline()
    else:
        if not reserved and guard.record["submitted_at"] is not None:
            report.fail("UnresolvedSubmission")
        if reserved:
            if (guard.record["submitted_at"] is None or guard.record["terminal"]
                    or guard.record["invocation_id"] is not None):
                report.fail("UnresolvedSubmission")
        else:
            guard.reserve()
        # Reservation includes metadata, SDK construction/transport and all polls.
        protocol.deadline = guard.operation_deadline()
    binding.verify_settings(call("DescribeCommands"))
    if not observe:
        response = call("InvokeCommand")
        binding.invocation = report.identifier(response.InvocationId, secrets)
        guard.record["invocation_id"] = binding.invocation
        guard.save()
    for _index in range(180):
        response = call("DescribeInvocationTasks")
        rows = response.InvocationTaskSet
        if (type(response.TotalCount) is not int or type(rows) is not list
                or response.TotalCount != len(rows) or len(rows) > 1):
            report.fail("TaskRejected")
        if rows:
            task = rows[0]
            if (task.InvocationId != binding.invocation or task.CommandId != binding.command
                    or task.InstanceId != binding.instance):
                report.fail("TaskRejected")
            task_id = report.identifier(task.InvocationTaskId, secrets)
            if guard.record["task_id"] not in (None, task_id):
                report.fail("TaskRejected")
            if guard.record["task_id"] is None:
                guard.record["task_id"] = task_id
                guard.save()
            if task.TaskStatus in report.TERMINAL:
                guard.record.update(terminal=True, blocked=True)
                guard.save()
                if task.TaskStatus != "SUCCESS":
                    report.fail("TaskFailed")
                binding.verify_document(task.CommandDocument)
                result = binding.verify_output(task.TaskResult)
                protocol.within_deadline()
                clean = {"status": "batch_passed", "cleanup_verified": True, "result": result,
                         "invocation_id": binding.invocation, "task_id": task_id,
                         "complete_recovery_qualified": False}
                if any(secret and secret in json.dumps(clean, sort_keys=True) for secret in secrets):
                    report.fail("OutputRejected")
                guard.record["blocked"] = False
                guard.save()
                return clean
            if task.TaskStatus not in report.PENDING:
                report.fail("TaskRejected")
        protocol.within_deadline()
        sleeper(min(5, max(0, protocol.deadline - time.monotonic())))
    report.fail("PollLimit")


def load_binding():
    for parent in BINDING.parents:
        if not stat.S_ISDIR(parent.lstat().st_mode):
            report.fail("ReportActivationBlocked")
    fd = os.open(BINDING, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or not 0 < info.st_size <= 4096):
            report.fail("ReportActivationBlocked")
        raw = os.read(fd, 4097)
        if len(raw) != info.st_size or carrier.stable_stat(os.fstat(fd)) != carrier.stable_stat(info):
            report.fail("ReportActivationBlocked")
        return FixedBinding(report.strict_json(raw))
    finally:
        os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live-restore", action="store_true")
    mode.add_argument("--observe", action="store_true")
    args = parser.parse_args(argv)
    if not (args.live_restore or args.observe):
        payload, raw = carrier.package()
        print(json.dumps({"status": "offline_only", "apply_enabled": False,
                          "package_sha256": carrier.digest(payload), "manifest_sha256": carrier.digest(raw),
                          "native_tat_termination_qualified": False}, sort_keys=True))
        return 0
    guard = None
    secrets = ()
    try:
        binding = load_binding()
        models = report.reader._sdk()[-1]  # Pin/import check before credentials or a reservation.
        with OneShotGuard(binding) as guard:
            if args.observe:
                deadline = guard.operation_deadline()
            else:
                if guard.record["submitted_at"] is not None:
                    report.fail("UnresolvedSubmission")
                guard.reserve()
                deadline = guard.operation_deadline()
            with report.process_deadline(deadline=deadline):
                protocol = report.Protocol(binding, deadline=deadline, max_polls=180,
                                           deadline_provider=guard.operation_deadline)
                secrets = tuple(os.environ.get(key, "") for key in report.reader.ENV_KEYS)
                if any(not value for value in secrets):
                    report.fail("ReportActivationBlocked")
                client = report.make_client(*secrets, protocol)
                # main already durably reserved, so collect follows exactly the
                # same path after metadata without another reservation or Invoke.
                result = collect(client, models, protocol, guard, binding, observe=args.observe, reserved=True, secrets=secrets)
        print(json.dumps(result, sort_keys=True))
        return 0
    except BaseException as error:
        submitted = guard is not None and guard.record is not None and guard.record["submitted_at"] is not None
        terminal = submitted and guard.record["terminal"]
        result = {"status": "terminal_rejected" if terminal else "unknown" if submitted else "blocked_before_submission", "cleanup_verified": False,
                  "complete_recovery_qualified": False, "error": report.safe_error(error, secrets)}
        print(json.dumps(result, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
