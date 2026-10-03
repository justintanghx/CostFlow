"""Fixed one-shot backup precheck using the accepted TAT report transport.

Offline by default. --live-settings only reads saved command settings.
--live-check may execute once after exact settings validation and separate
owner/grant/route/startup/no-COS/state acceptance. No restore is performed.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import stat
import sys
from pathlib import Path


def _neighbor(name):
    spec = importlib.util.spec_from_file_location("costflow_backup_" + name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


report = _neighbor("tencent_tat_report")
binding = _neighbor("tencent_backup_command_binding")
output = _neighbor("tencent_tat_backup_output")
COMMAND = "cmd-580w5nc8"
BODY = binding.accepted_eof_wire_body()
BODY_HASH = binding.EOF_WIRE_SHA256
WIRE_ACCEPTANCE_REFERENCE = "parent_exact_EOF_variant_acceptance_20261003"
STATE_DIR = Path("/workspace/.costflow-ops-backup-check")
ACTIVATION = Path("/workspace/.costflow-ops-backup-check.activation.json")
POLICY_HASH = hashlib.sha256(json.dumps(binding.policy(COMMAND), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def payload(action, supplied=None):
    try:
        invocation = supplied["Filters"][2]["Values"][0] if action == "DescribeInvocationTasks" else None
        return binding.requests(COMMAND, invocation)[action]
    except (binding.BindingError, KeyError, TypeError, IndexError):
        report.fail("ScopeRejected")


def poll_payload(invocation_id):
    return binding.requests(COMMAND, invocation_id)["DescribeInvocationTasks"]


def sanitize_response(response):
    if type(response.TotalCount) is not int or response.TotalCount != 1 or type(response.CommandSet) is not list or len(response.CommandSet) != 1:
        report.fail("SettingsRejected")
    try:
        command = response.CommandSet[0]
        fields = ("CommandId", "Content", "CommandName", "CommandType", "Username", "WorkingDirectory",
                  "Timeout", "EnableParameter", "DefaultParameters", "DefaultParameterConfs", "OutputCOSBucketUrl", "OutputCOSKeyPrefix")
        return binding.settings({key: getattr(command, key, None) for key in fields}, COMMAND, accepted_eof_wire=True)
    except binding.BindingError:
        report.fail("SettingsRejected")


def validate_report(encoded, submitted_at, now):
    try:
        return output.validate_report(encoded, submitted_at, now)
    except ValueError:
        report.fail("ReportInvalid")


class OneShotGuard(report.Guard):
    def __init__(self):
        super().__init__(state_dir=STATE_DIR, stem="backup-check", schema="costflow.fixed_backup_check_attempt.v1")

    def __enter__(self):
        super().__enter__()
        if self.record["submitted_at"] is not None:
            self.__exit__(None, None, None)
            report.fail("ReportBlocked")
        return self

    def reserve(self):
        if self.record["submitted_at"] is not None:
            report.fail("ReportBlocked")
        super().reserve()


class FixedBinding:
    COMMAND, BODY, BODY_HASH = COMMAND, BODY, BODY_HASH
    payload = staticmethod(payload)
    poll_payload = staticmethod(poll_payload)
    sanitize_response = staticmethod(sanitize_response)
    validate_report = staticmethod(validate_report)


def require_activation(*, execute):
    fd = None
    try:
        fd = os.open(ACTIVATION, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid()
                or stat.S_IMODE(before.st_mode) != 0o600 or before.st_nlink != 1 or not 0 < before.st_size <= 8192):
            raise ValueError
        raw = os.read(fd, 8193)
        after = os.fstat(fd)
        def identity(info):
            return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                    info.st_uid, info.st_gid, info.st_mode, info.st_nlink)
        if len(raw) != before.st_size or identity(before) != identity(after) or identity(before) != identity(ACTIVATION.lstat()):
            raise ValueError
        record = report.strict_json(raw)
        if (record["schema"] != "costflow.fixed_backup_check_activation.v1"
                or record["target"] != {"command_id": COMMAND, "instance_id": binding.INSTANCE, "region": binding.REGION,
                                        "owner_uin": binding.OWNER_UIN, "principal_id": "100053394717", "principal_name": "costflow-dot-ops"}
                or record["body_sha256"] != BODY_HASH or record["policy_canonical_sha256"] != POLICY_HASH
                or record["wire_acceptance_reference"] != WIRE_ACCEPTANCE_REFERENCE
                or record["owner_approval_reference"] != "Sentinel_647e19172f348191a2983f386a0767ff"
                or record["command_creation_reference"] != "Sentinel_cd9aa11973848191b686257c2b46da61"):
            raise ValueError
        gates = ["owner_approval_confirmed", "grant_association_confirmed", "network_route_confirmed", "settings_read_enabled"]
        refs = ["grant_confirmation_reference", "network_confirmation_reference"]
        if execute:
            gates += ["execution_enabled", "startup_boundary_accepted", "no_cos_effective_permissions_accepted",
                      "fixed_final_request_guard_accepted", "designated_one_shot_state_accepted"]
            refs += ["startup_acceptance_reference", "no_cos_acceptance_reference", "caller_acceptance_reference", "state_acceptance_reference"]
            if record["state_directory"] != str(STATE_DIR):
                raise ValueError
            state = STATE_DIR.lstat()
            if (not stat.S_ISDIR(state.st_mode) or state.st_uid != os.geteuid()
                    or stat.S_IMODE(state.st_mode) != 0o700
                    or type(record["state_device"]) is not int or record["state_device"] != state.st_dev
                    or type(record["state_inode"]) is not int or record["state_inode"] != state.st_ino):
                raise ValueError
            refs += ["selected_worker_reference"]
        if any(record[key] is not True for key in gates):
            raise ValueError
        for key in refs:
            if type(record[key]) is not str or re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", record[key]) is None:
                raise ValueError
    except BaseException:
        report.fail("ReportActivationBlocked")
    finally:
        if fd is not None:
            os.close(fd)


def _client(protocol):
    report.reader.trusted_system_ca()
    with report.reader._retained._quiet_sdk():
        *_, models = report.reader._sdk()
    if not all(os.environ.get(key) for key in report.reader.ENV_KEYS):
        raise report.reader.ReadOnlyError("CredentialsMissing")
    secrets = tuple(os.environ[key] for key in report.reader.ENV_KEYS)
    try:
        with report.reader._retained._quiet_sdk():
            client = report.make_client(*secrets, protocol)
    except BaseException as exc:
        code = report.safe_error(exc, secrets)["code"]
        # A constant local error keeps credential-aware filtering even when
        # construction fails before secrets can be returned to the caller.
        if code not in report.LOCAL_ERRORS:
            report.fail("SanitizedClientError")
        report.fail(code)
    return client, models, secrets


def live(*, execute):
    require_activation(execute=execute)  # No SDK, credential value or ledger write before this gate.
    protocol = report.Protocol(binding=FixedBinding)
    with report.process_deadline():
        if execute:
            with OneShotGuard() as guard:
                client, models, secrets = _client(protocol)
                return {"mode": "live-backup-check", **report.collect(client, models, protocol, guard, secrets, binding=FixedBinding)}
        client, models, secrets = _client(protocol)
        try:
            request_payload = payload("DescribeCommands")
            protocol.expect("DescribeCommands", request_payload)
            with report.reader._retained._quiet_sdk():
                request = models.DescribeCommandsRequest()
                request.from_json_string(json.dumps(request_payload))
                response = client.DescribeCommands(request)
            return {"mode": "live-settings", "result": "success", **sanitize_response(response),
                    "RequestId": report.reader._retained._request_id(response.RequestId, secrets)}
        except BaseException as exc:
            return {"mode": "live-settings", "result": "error", "error": report.safe_error(exc, secrets)}


def main(argv=None):
    try:
        args = list(sys.argv[1:] if argv is None else argv)
        if args not in ([], ["--live-settings"], ["--live-check"]):
            report.fail("InvalidArguments")
        if args:
            result = live(execute=args == ["--live-check"])
        else:
            result = {"mode": "dry-run", "network_calls": 0, "credentials_accessed": False,
                      "execution_activation": "disabled", "one_shot": True,
                      "requests": binding.requests(COMMAND), "body_sha256": BODY_HASH,
                      "body_bytes": len(BODY), "state_directory": str(STATE_DIR),
                      "maximum_decoded_output_bytes": 8192, "automatic_invocation_retries": 0}
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        return int(result.get("result") == "error")
    except BaseException as exc:
        print(json.dumps({"result": "error", "error": {"code": report.safe_error(exc)["code"], "RequestId": None}}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
