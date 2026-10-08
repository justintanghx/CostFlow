"""Offline binding for the owner's frozen backup check; never calls Tencent.

The accepted fixed-report client is the execution model. This module supplies
its new command binding and strict settings check, without changing that
client's old command, ledger, credentials, transport or activation controls.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKET = ROOT / "docs/rehearsal/same-host-recovery-tat-proposal-20261003"
BODY_SHA256 = "a579a1cfacb7ce3539d488303174eb0d926485a138c268c53ebf462a627a7f74"
BODY_BYTES = 11669
EOF_WIRE_SHA256 = "9e7f628b321a0ba327cc132834de88cbdbde973fe6b7bff4a169261c5d8f5066"
EOF_WIRE_BYTES = 11668
MAX_READBACK_BODY_BYTES = 16384  # Bounded diagnosis only; acceptance remains exact frozen bytes.
DAILY_PACKET = ROOT / "docs/rehearsal/daily-diagnostic-owner-update-proposal-20261003"
DAILY_SHA256 = "76849a4fe0258864f7c1212287f05782b9bf22b3b15cdb2179910cc68073fc5a"
DAILY_BYTES = 20497
INSTANCE = "lhins-aj1j9uqu"
REGION = "ap-shanghai"
OWNER_UIN = "100049796149"
REPORT_COMMAND = "cmd-im4yg8hw"
IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}\Z")


class BindingError(ValueError):
    """Only constant error codes escape this offline preparation tool."""


def identifier(value):
    if type(value) is not str or IDENTIFIER.fullmatch(value) is None:
        raise BindingError("actual_identifier_required")
    return value


def command_id(value):
    identifier(value)
    if value == REPORT_COMMAND:
        raise BindingError("report_command_reuse_forbidden")
    return value


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise BindingError("duplicate_json_key")
            result[key] = value
        return result

    def constant(_):
        raise BindingError("invalid_json")

    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, TypeError, UnicodeError):
        raise BindingError("invalid_json") from None


def frozen_body():
    raw = (PACKET / "resource-preflight.command.txt").read_bytes()
    if len(raw) != BODY_BYTES or hashlib.sha256(raw).hexdigest() != BODY_SHA256:
        raise BindingError("frozen_body_identity_mismatch")
    return raw


def accepted_eof_wire_body():
    """Only the independently reviewed and explicitly accepted final-LF variant."""
    raw = frozen_body()
    wire = raw[:-1]
    if (raw[-1:] != b"\n" or len(wire) != EOF_WIRE_BYTES
            or hashlib.sha256(wire).hexdigest() != EOF_WIRE_SHA256):
        raise BindingError("accepted_wire_identity_mismatch")
    return wire


def daily_body():
    raw = (DAILY_PACKET / "new.command.txt").read_bytes()
    if len(raw) != DAILY_BYTES or hashlib.sha256(raw).hexdigest() != DAILY_SHA256:
        raise BindingError("daily_body_identity_mismatch")
    return raw


def requests(actual_command_id, invocation_id=None):
    target = command_id(actual_command_id)
    result = {
        "DescribeCommands": {"CommandIds": [target], "Limit": 1, "Offset": 0},
        "InvokeCommand": {"CommandId": target, "InstanceIds": [INSTANCE]},
    }
    if invocation_id is not None:
        result["DescribeInvocationTasks"] = {
            "Filters": [
                {"Name": name, "Values": [value]}
                for name, value in (
                    ("command-id", target), ("instance-id", INSTANCE),
                    ("invocation-id", identifier(invocation_id)),
                )
            ],
            "Limit": 1, "Offset": 0, "HideOutput": False,
        }
    return result


def policy(actual_command_id):
    resource = f"qcs::tat:{REGION}:uin/{OWNER_UIN}:command/{command_id(actual_command_id)}"
    instance = f"qcs::lighthouse:{REGION}:uin/{OWNER_UIN}:instance/{INSTANCE}"
    return {"version": "2.0", "statement": [
        {"effect": "allow", "action": ["tat:DescribeCommands"], "resource": [resource]},
        {"effect": "allow", "action": ["tat:InvokeCommand", "tat:DescribeInvocationTasks"],
         "resource": [resource, instance]},
    ]}


def settings(command, actual_command_id, *, accepted_eof_wire=False, daily_diagnostic=False):
    """Validate an SDK command converted to a dict; absent/null stays unverified."""
    if type(command) is not dict or command.get("CommandId") != command_id(actual_command_id):
        raise BindingError("unexpected_command")
    if (type(accepted_eof_wire) is not bool or type(daily_diagnostic) is not bool
            or (accepted_eof_wire and daily_diagnostic)):
        raise BindingError("accepted_wire_selector_rejected")
    maximum = 32768 if daily_diagnostic else MAX_READBACK_BODY_BYTES
    content = command.get("Content")
    if type(content) is not str or len(content) > ((maximum + 2) // 3) * 4:
        raise BindingError("command_content_rejected")
    try:
        body = base64.b64decode(content, validate=True)
    except (ValueError, TypeError):
        raise BindingError("command_content_rejected") from None
    if len(body) > maximum or base64.b64encode(body).decode("ascii") != content:
        raise BindingError("command_content_rejected")
    original_body = frozen_body()
    expected_body = daily_body() if daily_diagnostic else accepted_eof_wire_body() if accepted_eof_wire else original_body
    expected_hash = DAILY_SHA256 if daily_diagnostic else EOF_WIRE_SHA256 if accepted_eof_wire else BODY_SHA256
    body_matches = body == expected_body
    expected = {
        "CommandName": "costflow-backup-local-check-20261003", "CommandType": "SHELL",
        "Username": "root", "WorkingDirectory": "/", "Timeout": 50, "EnableParameter": False,
    }
    statuses = {
        key: "unverified" if command.get(key) is None else
        "match" if type(command[key]) is type(value) and command[key] == value else "mismatch"
        for key, value in expected.items()
    }
    for key in ("DefaultParameters", "DefaultParameterConfs", "OutputCOSBucketUrl", "OutputCOSKeyPrefix"):
        value = command.get(key)
        if value is None:
            status = "unverified"
        elif key == "DefaultParameterConfs":
            status = "empty" if type(value) is list and not value else "nonempty_or_invalid"
        elif type(value) is not str or len(value) > BODY_BYTES:
            status = "nonempty_or_invalid"
        elif value == "":
            status = "empty"
        elif key == "DefaultParameters" and strict_json(value) == {}:
            status = "empty"
        else:
            status = "nonempty_or_invalid"
        statuses[key] = status
    return {
        "command_id": actual_command_id, "body_matches": body_matches,
        "observed_body_bytes": len(body), "observed_body_sha256": hashlib.sha256(body).hexdigest(),
        "accepted_body_reference": "exact_daily_diagnostic" if daily_diagnostic else
                                   "exact_final_lf_variant" if accepted_eof_wire else "frozen_original",
        "diagnostic_body_comparisons": {
            "equals_without_final_lf": body == original_body[:-1],
            "equals_with_crlf": body == original_body.replace(b"\n", b"\r\n"),
            "equals_with_utf8_bom": body == b"\xef\xbb\xbf" + original_body,
            "first_difference_offset": next((index for index, pair in enumerate(zip(body, original_body, strict=False))
                                             if pair[0] != pair[1]), min(len(body), len(original_body)))
            if body != original_body else None,
        },
        "verified_body_sha256": expected_hash if body_matches else None,
        "setting_status": statuses,
        "settings_accepted": body_matches and all(s in {"match", "empty"} for s in statuses.values()),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--command-id", required=True, help="actual owner-created CommandId")
    parser.add_argument("--invocation-id", help="actual InvokeCommand response ID, never guessed")
    parser.add_argument("--readback-json", type=Path, help="private SDK command dict, not raw provider logs")
    parser.add_argument("--daily-diagnostic", action="store_true", help="Validate the deferred exact Content update, never invoke it")
    args = parser.parse_args(argv)
    try:
        frozen_body()
        result = {
            "schema": "costflow.backup_check_binding.v1", "mode": "offline_preparation",
            "execution_supported": False, "grant_applied": False,
            "target": {"command_id": command_id(args.command_id), "instance_id": INSTANCE, "region": REGION},
            "requests": requests(args.command_id, args.invocation_id),
            "policy_for_owner_review_only": policy(args.command_id),
            "body_sha256": DAILY_SHA256 if args.daily_diagnostic else BODY_SHA256,
            "body_bytes": DAILY_BYTES if args.daily_diagnostic else BODY_BYTES,
            "caller_adaptation_required": True,
        }
        if args.readback_json is not None:
            if args.readback_json.stat().st_size > 65536:
                raise BindingError("readback_size_rejected")
            result["command_settings"] = settings(strict_json(args.readback_json.read_bytes()), args.command_id,
                                                  daily_diagnostic=args.daily_diagnostic)
    except (BindingError, OSError) as exc:
        code = str(exc) if isinstance(exc, BindingError) else "local_file_unavailable"
        result = {"status": "blocked", "error": code, "execution_supported": False}
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        return 2
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
