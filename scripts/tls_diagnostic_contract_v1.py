"""Source-fixed TLS operation/report contract; activation remains independent."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


retained = load("costflow_tls_v1_retained_report", "tencent_tat_report.py")
inventory = load("costflow_tls_v1_source_inventory", "ops_host_inventory.py")
COMMAND = "cmd-r4ypm4jm"  # Owner-console returned ID; never an argument/activation override.
GRANT_POLICY_SHA256 = "b66f72feec11c291833a46f7849c6365e22654efc22f7a8adeb67ab736a95e5a"  # Exact owner-readback canonical policy.
INSTANCE = "lhins-aj1j9uqu"
BRANCH = "ops/tls-diagnostic-custody-v1"
REF = "refs/heads/" + BRANCH
STATE_FILE = "tls-diagnostic-state.json"
SCHEMA = "costflow.tls_diagnostic_custody.v1"
INITIAL_READY_DELAY_SECONDS = 0  # Only a new, sequence-zero, history-free ready seed.
REPORT_SCHEMA = "costflow.tls_diagnostic_report.v1"
BODY = ("exec /usr/bin/env -i LANG=C LC_ALL=C /usr/bin/timeout --signal=TERM "
        "--kill-after=2s 35s /usr/bin/python3.10 -I -S -B "
        "/usr/local/libexec/costflow/tls-diagnostic-v1.py").encode("ascii")
BODY_HASH = hashlib.sha256(BODY).hexdigest()
HELPER_HASH = hashlib.sha256((ROOT / "scripts/ops_tls_diagnostic_v1.py").read_bytes()).hexdigest()
INVENTORY_HASH = hashlib.sha256((ROOT / "scripts/ops_host_inventory.py").read_bytes()).hexdigest()


def registered():
    if (type(COMMAND) is not str or re.fullmatch(r"cmd-[a-z0-9]{1,64}", COMMAND) is None
            or COMMAND == retained.COMMAND or type(GRANT_POLICY_SHA256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", GRANT_POLICY_SHA256) is None):
        raise RuntimeError("TLSActivationNotReady")


def invoke_payload():
    registered()
    return {"CommandId": COMMAND, "InstanceIds": [INSTANCE]}


def task_payload(invocation_id):
    registered()
    retained.identifier(invocation_id)
    return {"Filters": [{"Name": name, "Values": [value]} for name, value in (
        ("command-id", COMMAND), ("instance-id", INSTANCE), ("invocation-id", invocation_id))],
        "Limit": 1, "Offset": 0, "HideOutput": False}


def validate_report(encoded, submitted_at, now):
    if type(encoded) is not str or len(encoded) > 11000:
        retained.fail("ReportInvalid")
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > 8192 or raw.count(b"\n") != 1 or not raw.endswith(b"\n"):
            retained.fail("ReportInvalid")
        value = retained.strict_json(raw)
        if json.dumps(value, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode() + b"\n" != raw:
            retained.fail("ReportInvalid")
        retained.closed(value, {"schema", "status", "instance_id", "observed_at",
                                "helper_sha256", "inventory_sha256", "tls"})
        if (value["schema"] != REPORT_SCHEMA or value["status"] != "observed"
                or value["instance_id"] != INSTANCE or value["helper_sha256"] != HELPER_HASH
                or value["inventory_sha256"] != INVENTORY_HASH):
            retained.fail("ReportInvalid")
        observed = retained.timestamp(value["observed_at"])
        if not submitted_at - 60 <= observed <= now + 60 or now - observed > 300:
            retained.fail("ReportStale")
        tls = retained.closed(value["tls"], {"schema", "instance_id", "hostname", "certificate_source", "certificate", "monitor"})
        if (tls["schema"] != inventory.TLS_SCHEMA or tls["instance_id"] != INSTANCE
                or tls["hostname"] != inventory.TLS_HOSTNAME
                or tls["certificate_source"] != "fixed_public_certificate_file"):
            retained.fail("ReportInvalid")
        certificate = retained.closed(tls["certificate"], {"not_before", "not_after", "sha256_fingerprint", "hostname_matches"})
        if (retained.timestamp(certificate["not_before"]) >= retained.timestamp(certificate["not_after"])
                or type(certificate["hostname_matches"]) is not bool
                or type(certificate["sha256_fingerprint"]) is not str
                or re.fullmatch(r"[0-9a-f]{64}", certificate["sha256_fingerprint"]) is None):
            retained.fail("ReportInvalid")
        monitor = retained.closed(tls["monitor"], {"status", "units"})
        if monitor["status"] != "observed" or type(monitor["units"]) is not list or len(monitor["units"]) != 2:
            retained.fail("ReportInvalid")
        for unit, row in zip(inventory.TLS_MONITOR_UNITS, monitor["units"], strict=True):
            if type(row) is not dict or not set(row) <= set(inventory.TLS_PROPERTIES):
                retained.fail("ReportInvalid")
            lines = []
            for key, item in row.items():
                if key in {"ExecMainStartTimestamp", "ExecMainExitTimestamp", "LastTriggerUSec"}:
                    text = "" if item is None else retained.datetime.fromtimestamp(
                        retained.timestamp(item), retained.UTC).strftime("%a %Y-%m-%d %H:%M:%S UTC")
                elif key == "ExecMainStatus":
                    if type(item) is not int:
                        retained.fail("ReportInvalid")
                    text = str(item)
                elif type(item) is str:
                    text = item
                else:
                    retained.fail("ReportInvalid")
                lines.append(key + "=" + text)
            if inventory._tls_monitor("\n".join(lines), unit) != row:
                retained.fail("ReportInvalid")
        return value
    except retained.ReportError:
        raise
    except Exception:
        retained.fail("ReportInvalid")


class Reader:
    BODY = BODY
    BODY_HASH = BODY_HASH

    def payload_for(self):
        registered()
        return {"CommandIds": [COMMAND], "Limit": 1, "Offset": 0}

    def sanitize_response(self, response):
        registered()
        try:
            if type(response.TotalCount) is not int or response.TotalCount != 1 or len(response.CommandSet) != 1:
                retained.fail("SettingsRejected")
            row = response.CommandSet[0]
            expected = dict(CommandId=COMMAND, CommandName="costflow-tls-diagnostic-v1", CommandType="SHELL",
                            Username="root", WorkingDirectory="/", Timeout=50, EnableParameter=False,
                            OutputCOSBucketUrl="", OutputCOSKeyPrefix="")
            if any(type(getattr(row, key)) is not type(item) or getattr(row, key) != item for key, item in expected.items()):
                retained.fail("SettingsRejected")
            if (base64.b64decode(row.Content, validate=True) != BODY or row.DefaultParameterConfs != []
                    or retained.reader._empty_status(row.DefaultParameters, parameter_json=True) != "empty"):
                retained.fail("SettingsRejected")
        except Exception:
            retained.fail("SettingsRejected")
        return {"settings_accepted": True}


reader = Reader()


def payload(action, proposed):
    expected = reader.payload_for() if action == "DescribeCommands" else invoke_payload() if action == "InvokeCommand" else task_payload(proposed["Filters"][2]["Values"][0])
    return expected


REPORT = SimpleNamespace(COMMAND=COMMAND, INSTANCE=INSTANCE, TERMINAL=retained.TERMINAL,
                         reader=reader, invoke_payload=invoke_payload, task_payload=task_payload,
                         validate_report=validate_report, payload=payload)
OPERATION = {"version": "tls-diagnostic-v1", "command_id": COMMAND,
             "registration": "registered_grant_bound_activation_pending",
             "grant_policy_sha256": GRANT_POLICY_SHA256,
             "instance_id": INSTANCE, "region": retained.REGION, "endpoint": retained.ENDPOINT,
             "api_version": retained.VERSION, "body_sha256": BODY_HASH,
             "helper_sha256": HELPER_HASH, "inventory_sha256": INVENTORY_HASH,
             "report_schema": REPORT_SCHEMA, "username": "root", "working_directory": "/",
             "initial_ready_delay_seconds": INITIAL_READY_DELAY_SECONDS,
             "timeout": 50, "parameters": False, "output_cos": False}
OPERATION_SHA256 = hashlib.sha256(json.dumps(OPERATION, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
SCOPE = SimpleNamespace(REF=REF, BRANCH=BRANCH, STATE_FILE=STATE_FILE, SCHEMA=SCHEMA,
                        INITIAL_READY_DELAY_SECONDS=INITIAL_READY_DELAY_SECONDS,
                        OPERATION_SHA256=OPERATION_SHA256, REPORT=REPORT)
