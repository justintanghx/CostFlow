"""Explicitly authorized one-shot paging-notice acknowledgment, disabled by default.

This is a separate owned action worker, never an exception in passive admission.
The UI/API/identity contract bounds the action; it does not prove callback internals.
OK may open a configuration page. Any such page or other warning stops continuation.
No keyboard, mouse, focus, window-close, settings or trust API is used.

Native contracts: Microsoft UIAutomationClient.h (GetCurrentPatternAs slot 14,
IUIAutomationInvokePattern IID/Invoke slot 3), GetDlgCtrlID, and Invoke:
https://learn.microsoft.com/en-us/windows/win32/api/uiautomationclient/nf-uiautomationclient-iuiautomationelement-getcurrentpatternas
https://learn.microsoft.com/en-us/windows/win32/api/uiautomationclient/nf-uiautomationclient-iuiautomationinvokepattern-invoke
https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getdlgctrlid
"""

from __future__ import annotations

import argparse
import copy
import ctypes
import hashlib
import json
import math
import os
import re
import stat
import sys
import tempfile
import time
import uuid
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import cloud_dev  # noqa: E402
from scripts import cloud_windows_catalog as catalog  # noqa: E402
from scripts import cloud_windows_historical_diagnostic as diagnostic  # noqa: E402
from scripts import cloud_windows_passive as passive  # noqa: E402

SCHEMA = "costflow.paging_notice_one_shot.v1"
SCOPE = "ephemeral-github-windows-exact-paging-notice-OK-once"
TITLE = "System Properties"
NOTICE = (
    "Windows created a temporary paging file on your computer because of a problem that occurred with your "
    "paging file configuration when you started your computer.  The total paging file size for all disk drives "
    "may be somewhat larger than the size you specified."
)
MEMBER = r"C:\Windows\System32\SystemPropertiesPerformance.exe"
MEMBER_SHA = "969ded862b76b2b1e7c639e743f24636d1f522477817a983b5ee329cf9f186e9"
CATALOG = (
    r"C:\Windows\system32\CatRoot\{F750E6C3-38EE-11D1-85E5-00C04FC295EE}"
    r"\Microsoft-Windows-SystemControl-Package~31bf3856ad364e35~amd64~~10.0.26100.1150.cat"
)
CATALOG_SHA = "1a75ff67d6ec19ffb60d590d34c437342b12e94388994a6b7326c597022afc44"
SIP_SHA = "78c97f01fa18085e70cfd81ce41526551d237b9fdc7cce6c0bedbb93b189f7c2"
LEAF_SHA = "ce08760345bd5a18aa9091e6f083522ad593bd42f587699e025afd55be589334"
WORKER_SECONDS = 30
LAUNCH_SECONDS = 35
FAILURE_OBSERVATION_SCHEMA = "costflow.paging_notice_failure_observation.v1"
FAILURE_OBSERVATION_BYTES = 256 * 1024
FAILURE_PHASES = frozenset(
    {
        "attempt_check",
        "capture_before",
        "select_before",
        "prepare",
        "capture_fresh",
        "select_fresh",
        "recheck_before_intent",
        "consume_intent",
        "recheck_after_intent",
        "persist_proof",
        "invoke",
        "capture_after",
        "post_after",
        "close",
        "ledger_readback",
    }
)
CODES = frozenset(
    "paging." + key
    for key in (
        "approval",
        "host",
        "source",
        "snapshot",
        "security",
        "owner",
        "catalog",
        "body",
        "button",
        "binding",
        "desktop",
        "property",
        "variant",
        "pattern",
        "runtime_id",
        "com",
        "cleanup",
        "deadline",
        "attempt",
        "invoke",
        "post_observation",
        "post_configuration",
        "post_warning_or_unknown",
        "worker",
        "receipt",
    )
)
PRIMITIVES = (
    CODES
    | passive.PREDICATES
    | catalog.CODES
    | diagnostic.OBSERVER_PRIMITIVES
    | diagnostic.INFRA_CODES
)


def fixed_detail(exc):
    original = getattr(exc, "original", None) or exc
    kind = getattr(exc, "kind", None) or type(original).__name__
    allowed = diagnostic.PROBE_EXCEPTION_KINDS | {
        "PagingFailure",
        "PassivePredicateFailure",
        "CatalogFailure",
        "ObserverPrimitiveFailure",
        "InfrastructureFailure",
    }
    number = getattr(exc, "os_error", None)
    if number is None:
        number = getattr(original, "winerror", None) or getattr(original, "errno", None)
    primitive = getattr(exc, "code", None)
    return {
        "kind": kind if kind in allowed else "other",
        "os_error": number if type(number) is int and 0 <= number < 2**32 else None,
        "primitive": primitive if primitive in PRIMITIVES else None,
    }


class PagingFailure(RuntimeError):
    def __init__(self, code):
        if code not in CODES:
            raise ValueError("Fixed paging failure required")
        self.code, self.cleanup, self.evidence = code, [], {}
        super().__init__(code)


def require(condition, code):
    if condition is not True:
        raise PagingFailure(code)


def same_path(left, right):
    return type(left) is str and PureWindowsPath(left) == PureWindowsPath(right)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def approval_contract(approval, source):
    require(
        type(approval) is dict
        and set(approval)
        == {
            "schema",
            "scope",
            "source",
            "activation_commit",
            "max_invokes",
            "owner_authorized",
            "configuration_page_stops",
            "continue_historical",
        },
        "paging.approval",
    )
    require(
        approval["schema"] == SCHEMA
        and approval["scope"] == SCOPE
        and approval["source"] == source
        and approval["owner_authorized"] is True
        and type(approval["max_invokes"]) is int
        and approval["max_invokes"] == 1
        and approval["configuration_page_stops"] is True
        and type(approval["continue_historical"]) is bool
        and type(approval["activation_commit"]) is str
        and re.fullmatch(r"[0-9a-f]{40}", approval["activation_commit"]) is not None,
        "paging.approval",
    )
    require(
        type(source) is dict
        and set(source) == {"commit", "tree"}
        and all(type(v) is str and re.fullmatch(r"[0-9a-f]{40}", v) for v in source.values()),
        "paging.source",
    )


def security_clear(snapshot):
    require(
        snapshot.get("active") is True
        and snapshot.get("desktop") == "WinSta0/Default"
        and type(snapshot.get("session_id")) is int
        and snapshot["session_id"] > 0,
        "paging.desktop",
    )
    security = snapshot.get("security")
    require(
        type(security) is dict
        and set(security) == diagnostic.SECURITY_PROCESSES
        and all(type(v) is list and not v for v in security.values()),
        "paging.security",
    )


def measured_name(value, expected):
    require(
        type(value) is dict
        and value.get("state") == "measured"
        and value.get("text") == expected
        and all(
            type(value.get(k)) is int and value[k] == 0
            for k in ("read_hresult", "check_hresult", "clear_hresult")
        )
        and value.get("variant_tag") == 8
        and type(value.get("check_bool")) is int
        and value["check_bool"] == 0,
        "paging.body",
    )


def ordinary_roots(snapshot, excluded_pid=None):
    for window in snapshot["windows"].values():
        if window["visible"] and window["pid"] != excluded_pid:
            diagnostics = {}
            role = passive.background_role(
                snapshot, snapshot, window, diagnostics, operation_scope="read-only"
            )
            if role is None:
                failure = PagingFailure("paging.post_warning_or_unknown")
                failure.ordinary_rejection = {
                    "window_hwnd": window["hwnd"],
                    "owner_pid": window["pid"],
                    "notice_owner_excluded": excluded_pid is not None,
                    "diagnostics": diagnostics,
                }
                raise failure


def notice_target(snapshot):
    """Complete current UI witnesses; no old PID/HWND or warning exemption admitted."""
    security_clear(snapshot)
    passive.validate_evidence(snapshot["passive"], snapshot["windows"], snapshot["processes"])
    candidates = [
        w
        for w in snapshot["windows"].values()
        if w["visible"] and same_path(snapshot["processes"][str(w["pid"])]["path"], MEMBER)
    ]
    if not candidates:
        return None
    require(len(candidates) == 1, "paging.owner")
    window = candidates[0]
    process = snapshot["processes"][str(window["pid"])]
    require(
        process["sha256"] == MEMBER_SHA
        and process["session_id"] == snapshot["session_id"]
        and window["class_sha256"] == hashlib.sha256(b"#32770").hexdigest(),
        "paging.owner",
    )
    metadata = snapshot["passive"]["windows"][str(window["hwnd"])]
    require(
        metadata["class"] == "#32770"
        and window["owner_hwnd"] != 0
        and metadata["parent_hwnd"] == window["owner_hwnd"]
        and metadata["cloaked"] == 0
        and metadata["screen_intersects"] is True
        and not metadata["geometry_errors"],
        "paging.body",
    )
    uia, body = metadata["uia"], metadata["uia"].get("body", {})
    require(
        uia["pid"] == process["pid"]
        and uia["native_hwnd"] == window["hwnd"]
        and uia["control_type_id"] == 50032
        and uia["enabled"] is True
        and uia["is_dialog"] is True
        and uia["window_pattern"] is True
        and "error" not in uia
        and body.get("complete") is True
        and body.get("text_complete", True) is True
        and body.get("warning_text") is True
        and uia["descendant_scan"]["warning"] is True,
        "paging.body",
    )
    measured_name(uia.get("private_name"), TITLE)
    rows = body["rows"]
    # Match semantic content and finite nonclient chrome, including raw-view
    # TitleBar/Close and empty Group/Pane wrappers. Never dispatch chrome.
    button, text_count, image_count, title_count, close_count = None, 0, 0, 0, 0
    ancestors = []
    for row in rows:
        props = row["properties"]
        kind = props["control_type_id"]
        depth = row["depth"]
        require(1 <= depth <= 8 and depth <= len(ancestors) + 1, "paging.body")
        ancestors = ancestors[: depth - 1]
        parent_kind = ancestors[-1] if ancestors else None
        chrome = kind == 50037 or kind == 50000 and parent_kind == 50037
        container = kind in {50026, 50033}
        require(
            row["geometry"]["state"] == "measured"
            and props["pid"] == process["pid"]
            and type(props["enabled"]) is bool
            and type(props["offscreen"]) is bool
            and (chrome or container or props["enabled"] is True and props["offscreen"] is False)
            and passive.root_nonmodal(
                props | {"property_errors": row["property_errors"]},
                allow_unsupported=True,
                allow_nonwindow_unknown=True,
            )
            and props["window_pattern"] is not True
            and all(
                type(row["geometry"][k]) is int and row["geometry"][k] == 0
                for k in ("read_hresult", "check_hresult", "clear_hresult")
            ),
            "paging.body",
        )
        if chrome:
            measured_name(row["name"], "" if kind == 50037 else "Close")
            title_count += kind == 50037
            close_count += kind == 50000
            require(title_count <= 1 and close_count <= 1, "paging.body")
        elif container:
            measured_name(row["name"], "")
        elif kind == 50000:
            measured_name(row["name"], "OK")
            require(button is None, "paging.button")
            require(type(props["native_hwnd"]) is int and props["native_hwnd"] > 0, "paging.button")
            button = copy.deepcopy(row)
        elif kind == 50020:
            measured_name(row["name"], NOTICE)
            text_count += 1
        elif kind == 50006:
            measured_name(row["name"], "")
            image_count += 1
        else:
            raise PagingFailure("paging.body")
        if kind in {50000, 50020} and not chrome:
            require(all(row["geometry"]["rect"][i] > 0 for i in (2, 3)), "paging.body")
        if ancestors:
            require(parent_kind in {50026, 50033, 50037}, "paging.body")
            require(parent_kind != 50037 or kind == 50000 and chrome, "paging.body")
        ancestors.append(kind)
    require(button is not None and text_count == 1 and image_count <= 1, "paging.body")
    chain, owner, seen = [], window["owner_hwnd"], {window["hwnd"]}
    require(owner != 0 and metadata["root_owner_hwnd"] != window["hwnd"], "paging.owner")
    while owner:
        require(
            owner not in seen and len(chain) < 8 and str(owner) in snapshot["windows"],
            "paging.owner",
        )
        seen.add(owner)
        entry = snapshot["windows"][str(owner)]
        require(entry["pid"] == process["pid"] and entry["visible"] is False, "paging.owner")
        chain.append(copy.deepcopy(entry))
        owner = entry["owner_hwnd"]
    require(chain[-1]["hwnd"] == metadata["root_owner_hwnd"], "paging.owner")
    proof = snapshot["passive"].get("catalogs", {}).get(str(process["pid"]))
    require(proof is not None, "paging.catalog")
    catalog.validate_result(
        proof, MEMBER, MEMBER_SHA, snapshot["passive"]["context"]["windows_directory"]
    )
    require(proof["trust"]["leaf_sha256"] == LEAF_SHA, "paging.catalog")
    require(
        any(
            a["algorithm"] == "SHA256"
            and a["native_member_hash"] == SIP_SHA
            and same_path(a["catalog_path"], CATALOG)
            and a["trust"] == proof["trust"]
            and a["catalog_before"]["sha256"] == CATALOG_SHA
            and a["catalog_after"]["sha256"] == CATALOG_SHA
            for a in proof["evidence"]["attempts"]
        ),
        "paging.catalog",
    )
    return {
        "window": copy.deepcopy(window),
        "process": copy.deepcopy(process),
        "owners": chain,
        "metadata": copy.deepcopy(metadata),
        "catalog": copy.deepcopy(proof),
        "button": button,
        "session_id": snapshot["session_id"],
        "visible_owners": {
            str(w["hwnd"]): w["pid"] for w in snapshot["windows"].values() if w["visible"]
        },
    }


def select_notice(snapshot):
    target = notice_target(snapshot)
    ordinary_roots(snapshot, target["process"]["pid"] if target else None)
    return target


def consume_attempt(path, intent):
    """Exclusive, flushed, fsynced and read-back intent. Never delete or reset it."""
    require(
        path.is_absolute() and path.parent.is_dir() and not path.parent.is_symlink(),
        "paging.attempt",
    )
    payload = canonical({"schema": SCHEMA, "consumed": True, "intent": intent})
    try:
        with path.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        path.chmod(0o600)
        with path.open("rb") as stream:
            stamp = os.fstat(stream.fileno())
            require(
                stat.S_ISREG(stamp.st_mode)
                and stamp.st_size == len(payload)
                and stream.read(len(payload) + 1) == payload,
                "paging.attempt",
            )
    except PagingFailure:
        raise
    except Exception:
        raise PagingFailure("paging.attempt") from None


def write_action_proof(path, source, target, backend):
    proof = {
        "schema": SCHEMA,
        "scope": SCOPE,
        "source": source,
        "target": target,
        "fresh_target_sha256": hashlib.sha256(canonical(target)).hexdigest(),
        "native": backend.proof(),
    }
    payload = canonical(proof)
    require(len(payload) <= 64 * 1024, "paging.receipt")
    with path.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    path.chmod(0o600)
    require(path.read_bytes() == payload, "paging.receipt")


def post_outcome(before, after, target):
    security_clear(after)
    passive.validate_evidence(after["passive"], after["windows"], after["processes"])
    require(after["session_id"] == before["session_id"], "paging.desktop")
    pid = target["process"]["pid"]
    require(
        not any(w["visible"] and w["pid"] == pid for w in after["windows"].values()),
        "paging.post_configuration",
    )

    # Only the exact target process/window family may disappear. All unrelated
    # roots retain their old bindings and normal passive gates; no baseline reset.
    def remaining(snapshot):
        projected = diagnostic.operation_snapshot(snapshot)
        projected["windows"] = {k: v for k, v in projected["windows"].items() if v["pid"] != pid}
        projected["processes"] = {
            k: v for k, v in projected["processes"].items() if v["pid"] != pid
        }
        excluded = {k for k, v in snapshot["windows"].items() if v["pid"] == pid}
        projected["passive"]["windows"] = {
            k: v for k, v in projected["passive"]["windows"].items() if k not in excluded
        }
        for field in ("signers", "catalogs"):
            projected["passive"][field] = {
                k: v for k, v in projected["passive"].get(field, {}).items() if k != str(pid)
            }
        return projected

    require(remaining(before) == remaining(after), "paging.post_warning_or_unknown")
    ordinary_roots(after)


def execute_once(backend, approval, source, ledger, *, failure_context=None):
    """Synthetic-testable engine; native entry additionally enforces hosted/source authority."""
    approval_contract(approval, source)
    require(
        failure_context is None or type(failure_context) is dict and not failure_context,
        "paging.receipt",
    )
    result = {
        "schema": SCHEMA,
        "source": source,
        "invokes": 0,
        "invoke_hresult": None,
        "attempt_consumed": False,
        "acknowledgment_observed": False,
        "may_enter_ordinary_historical_gates": False,
        "callback_internals_proved": False,
        "configuration_page_may_open": True,
        "failure": None,
        "failure_detail": None,
        "cleanup": [],
    }
    phase = "attempt_check"

    def remember_failure(exc):
        if failure_context is not None and not failure_context:
            failure_context.update(
                phase=phase, ordinary_rejection=getattr(exc, "ordinary_rejection", None)
            )

    try:
        require(not ledger.exists(), "paging.attempt")
        phase = "capture_before"
        before = backend.capture()
        phase = "select_before"
        target = select_notice(before)
        if target is None:
            result.update(outcome="notice_absent", may_enter_ordinary_historical_gates=True)
            return result
        phase = "prepare"
        backend.prepare(target)
        phase = "capture_fresh"
        fresh = backend.capture()
        phase = "select_fresh"
        require(
            select_notice(fresh) == target
            and diagnostic.operation_snapshot(before) == diagnostic.operation_snapshot(fresh),
            "paging.binding",
        )
        phase = "recheck_before_intent"
        backend.recheck(target)
        phase = "consume_intent"
        consume_attempt(
            ledger,
            {
                "source": source,
                "approval_sha256": hashlib.sha256(canonical(approval)).hexdigest(),
                "target_sha256": hashlib.sha256(canonical(target)).hexdigest(),
            },
        )
        result["attempt_consumed"] = True
        phase = "recheck_after_intent"
        backend.recheck(target)
        # Bounded exact-target/native proof is private evidence, not public stdout.
        # The already-durable intent binds its target hash before any dispatch.
        phase = "persist_proof"
        write_action_proof(ledger.with_suffix(".proof.json"), source, target, backend)
        try:
            phase = "invoke"
            hr = backend.invoke()
            result["invoke_hresult"] = hr if type(hr) is int and -(2**31) <= hr < 2**31 else None
            require(type(hr) is int and hr == 0, "paging.invoke")
        except Exception as exc:
            remember_failure(exc)
            result["failure"] = "paging.invoke"
            result["failure_detail"] = fixed_detail(exc)
        dispatched = backend.dispatched()
        require(type(dispatched) is bool, "paging.receipt")
        result["invokes"] = int(dispatched)
        try:
            phase = "capture_after"
            after = backend.capture()
            phase = "post_after"
            post_outcome(before, after, target)
            if result["failure"] is None:
                result.update(
                    acknowledgment_observed=True, may_enter_ordinary_historical_gates=True
                )
        except PagingFailure as exc:
            remember_failure(exc)
            result["failure"] = result["failure"] or exc.code
            result["failure_detail"] = result["failure_detail"] or fixed_detail(exc)
        except Exception as exc:
            remember_failure(exc)
            result["failure"] = result["failure"] or "paging.post_observation"
            result["failure_detail"] = result["failure_detail"] or fixed_detail(exc)
    except PagingFailure as exc:
        remember_failure(exc)
        result["failure"] = exc.code
        result["failure_detail"] = fixed_detail(exc)
        result["cleanup"].extend(exc.cleanup)
    except Exception as exc:
        remember_failure(exc)
        result["failure"] = "paging.snapshot"
        result["failure_detail"] = fixed_detail(exc)
    finally:
        # A partly written intent or a preexisting consumed marker still consumes
        # this fixed run scope. No receipt suggests it can be retried.
        try:
            phase = "ledger_readback"
            result["attempt_consumed"] = ledger.exists()
        except Exception as exc:
            remember_failure(exc)
            result["attempt_consumed"] = True
            result["failure"] = result["failure"] or "paging.attempt"
            result["may_enter_ordinary_historical_gates"] = False
        try:
            phase = "close"
            backend.close()
        except Exception as exc:
            remember_failure(exc)
            result["cleanup"].append("paging.cleanup")
            result["may_enter_ordinary_historical_gates"] = False
            result["failure"] = result["failure"] or "paging.cleanup"
        if result["failure"]:
            result["may_enter_ordinary_historical_gates"] = False
            result["outcome"] = "blocked"
    result["outcome"] = (
        "acknowledged" if result["acknowledgment_observed"] and not result["failure"] else "blocked"
    )
    return result


def validate_receipt(result, source):
    fields = {
        "schema",
        "source",
        "invokes",
        "invoke_hresult",
        "attempt_consumed",
        "acknowledgment_observed",
        "may_enter_ordinary_historical_gates",
        "callback_internals_proved",
        "configuration_page_may_open",
        "failure",
        "failure_detail",
        "cleanup",
        "outcome",
    }
    require(
        type(result) is dict
        and set(result) == fields
        and result["schema"] == SCHEMA
        and result["source"] == source
        and type(result["invokes"]) is int
        and result["invokes"] in (0, 1)
        and all(
            type(result[k]) is bool
            for k in (
                "attempt_consumed",
                "acknowledgment_observed",
                "may_enter_ordinary_historical_gates",
                "callback_internals_proved",
                "configuration_page_may_open",
            )
        )
        and result["callback_internals_proved"] is False
        and result["configuration_page_may_open"] is True
        and (result["failure"] is None or result["failure"] in CODES)
        and type(result["cleanup"]) is list
        and len(result["cleanup"]) <= 16
        and all(code in CODES for code in result["cleanup"]),
        "paging.receipt",
    )
    require(not result["invokes"] or result["attempt_consumed"], "paging.receipt")
    require(
        result["invoke_hresult"] is None
        or type(result["invoke_hresult"]) is int
        and -(2**31) <= result["invoke_hresult"] < 2**31,
        "paging.receipt",
    )
    require(result["invokes"] == 1 or result["invoke_hresult"] is None, "paging.receipt")
    detail = result["failure_detail"]
    require(
        detail is None
        or type(detail) is dict
        and set(detail) == {"kind", "os_error", "primitive"}
        and type(detail["kind"]) is str
        and detail["kind"]
        in diagnostic.PROBE_EXCEPTION_KINDS
        | {
            "PagingFailure",
            "PassivePredicateFailure",
            "CatalogFailure",
            "ObserverPrimitiveFailure",
            "InfrastructureFailure",
        }
        and (
            detail["os_error"] is None
            or type(detail["os_error"]) is int
            and 0 <= detail["os_error"] < 2**32
        )
        and (detail["primitive"] is None or detail["primitive"] in PRIMITIVES),
        "paging.receipt",
    )
    require(not result["acknowledgment_observed"] or result["invokes"] == 1, "paging.receipt")
    if result["outcome"] == "acknowledged":
        require(
            result["invokes"] == 1
            and result["acknowledgment_observed"] is True
            and result["may_enter_ordinary_historical_gates"] is True
            and result["failure"] is None
            and not result["cleanup"],
            "paging.receipt",
        )
        require(
            result["invoke_hresult"] == 0 and result["failure_detail"] is None, "paging.receipt"
        )
    elif result["outcome"] == "notice_absent":
        require(
            result["invokes"] == 0
            and result["attempt_consumed"] is False
            and result["acknowledgment_observed"] is False
            and result["may_enter_ordinary_historical_gates"] is True
            and result["failure"] is None
            and not result["cleanup"],
            "paging.receipt",
        )
    else:
        require(
            result["outcome"] == "blocked"
            and result["failure"] in CODES
            and result["may_enter_ordinary_historical_gates"] is False,
            "paging.receipt",
        )
    return result


def ledger_readback(path, *, source=None, approval=None, target_sha256=None):
    result = {
        "exists": None,
        "consumed_or_uncertain": True,
        "intent_verified": False,
        "bytes": None,
        "sha256": None,
    }
    try:
        result["exists"] = path.exists()
        if not result["exists"]:
            result["consumed_or_uncertain"] = False
            return result
        require(not path.is_symlink(), "paging.attempt")
        with path.open("rb") as stream:
            stamp = os.fstat(stream.fileno())
            require(stat.S_ISREG(stamp.st_mode) and stamp.st_size <= 4096, "paging.attempt")
            data = stream.read(4097)
        result.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        value = json.loads(data)
        intent = value.get("intent")
        result["intent_verified"] = (
            set(value) == {"schema", "consumed", "intent"}
            and value["schema"] == SCHEMA
            and value["consumed"] is True
            and type(intent) is dict
            and set(intent) == {"source", "approval_sha256", "target_sha256"}
            and all(
                type(intent[k]) is str and re.fullmatch(r"[0-9a-f]{64}", intent[k])
                for k in ("approval_sha256", "target_sha256")
            )
            and type(intent["source"]) is dict
            and set(intent["source"]) == {"commit", "tree"}
            and all(
                type(v) is str and re.fullmatch(r"[0-9a-f]{40}", v)
                for v in intent["source"].values()
            )
            and (source is None or intent["source"] == source)
            and (
                approval is None
                or intent["approval_sha256"] == hashlib.sha256(canonical(approval)).hexdigest()
            )
            and (target_sha256 is None or intent["target_sha256"] == target_sha256)
        )
    except Exception:
        pass  # Existing/unreadable/partial intent remains consumed or uncertain.
    return result


class Variant(ctypes.Structure):
    _fields_ = [
        ("vt", ctypes.c_uint16),
        ("reserved", ctypes.c_uint16 * 3),
        ("payload", ctypes.c_uint64 * 2),
    ]


def method(pointer, slot, restype, *args):
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *args)(table[slot])


def guid(value):
    return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le)


class InvokeButton:
    """Acquire typed Invoke only; hold its element until the sole dispatch completes."""

    def __init__(self, hwnd, pid, deadline):
        require(
            ctypes.sizeof(Variant) == 24
            and ctypes.alignment(Variant) == 8
            and Variant.payload.offset == 8,
            "paging.variant",
        )
        self.deadline, self.hwnd, self.pid = deadline, hwnd, pid
        self.automation, self.element, self.pattern = (ctypes.c_void_p() for _ in range(3))
        self.initialized, self.dispatched = False, False
        self.identity_checks = 0
        self.ole = ctypes.WinDLL("ole32", winmode=0x800)
        self.auto = ctypes.WinDLL("oleaut32", winmode=0x800)
        self.ole.CoInitializeEx.argtypes, self.ole.CoInitializeEx.restype = (
            [ctypes.c_void_p, ctypes.c_uint32],
            ctypes.c_int32,
        )
        self.ole.CoUninitialize.argtypes, self.ole.CoUninitialize.restype = [], None
        self.ole.CoCreateInstance.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self.ole.CoCreateInstance.restype = ctypes.c_int32
        self.auto.VariantClear.argtypes, self.auto.VariantClear.restype = (
            [ctypes.POINTER(Variant)],
            ctypes.c_int32,
        )
        self.auto.SysStringLen.argtypes, self.auto.SysStringLen.restype = (
            [ctypes.c_void_p],
            ctypes.c_uint32,
        )
        self.auto.SafeArrayGetDim.argtypes, self.auto.SafeArrayGetDim.restype = (
            [ctypes.c_void_p],
            ctypes.c_uint32,
        )
        self.auto.SafeArrayGetLBound.argtypes = self.auto.SafeArrayGetUBound.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_int32),
        ]
        self.auto.SafeArrayGetLBound.restype = self.auto.SafeArrayGetUBound.restype = ctypes.c_int32
        self.auto.SafeArrayGetElement.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int32),
            ctypes.c_void_p,
        ]
        self.auto.SafeArrayGetElement.restype = ctypes.c_int32
        try:
            hr = self.ole.CoInitializeEx(None, 2)
            require(type(hr) is int and hr in (0, 1), "paging.com")
            self.initialized = True
            clsid, iid = (
                guid("ff48dba4-60ef-4201-aa87-54103eef594e"),
                guid("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee"),
            )
            self.checked(
                lambda: self.ole.CoCreateInstance(
                    ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(self.automation)
                )
            )
            require(bool(self.automation.value), "paging.com")
            self.checked(
                lambda: method(
                    self.automation,
                    6,
                    ctypes.c_int32,
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_void_p),
                )(self.automation, hwnd, ctypes.byref(self.element))
            )
            require(bool(self.element.value), "paging.com")
            self.facts = self.read_facts()
            iid = guid("fb377fbe-8ea6-46d5-9c73-6499642d3059")
            self.checked(
                lambda: method(
                    self.element,
                    14,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_void_p),
                )(self.element, 10000, ctypes.byref(iid), ctypes.byref(self.pattern))
            )
            require(bool(self.pattern.value), "paging.pattern")
        except BaseException as exc:
            try:
                self.close()
            except Exception:
                if isinstance(exc, PagingFailure):
                    exc.cleanup.append("paging.cleanup")
            raise

    def checked(self, call):
        require(time.monotonic() < self.deadline, "paging.deadline")
        hr = call()
        require(type(hr) is int and hr == 0, "paging.com")
        return hr

    def property(self, identifier, tag, *, optional=False):
        value, unsupported = Variant(), ctypes.c_int32()
        primary = None
        try:
            self.checked(
                lambda: method(
                    self.element,
                    11,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.POINTER(Variant),
                )(self.element, identifier, 1, ctypes.byref(value))
            )
            self.checked(
                lambda: method(
                    self.automation, 53, ctypes.c_int32, Variant, ctypes.POINTER(ctypes.c_int32)
                )(self.automation, value, ctypes.byref(unsupported))
            )
            require(unsupported.value in (0, 1), "paging.variant")
            if unsupported.value == 1:
                require(optional and value.vt == 13, "paging.property")
                return None
            require(value.vt == tag, "paging.variant")
            if tag == 8:
                n = self.auto.SysStringLen(value.payload[0])
                require(n <= 512, "paging.property")
                return ctypes.wstring_at(value.payload[0], n) if n else ""
            if tag == 3:
                return ctypes.c_int32.from_buffer(value, 8).value
            if tag == 0x2005:
                pointer, low, high = value.payload[0], ctypes.c_int32(), ctypes.c_int32()
                require(bool(pointer) and self.auto.SafeArrayGetDim(pointer) == 1, "paging.variant")
                self.checked(lambda: self.auto.SafeArrayGetLBound(pointer, 1, ctypes.byref(low)))
                self.checked(lambda: self.auto.SafeArrayGetUBound(pointer, 1, ctypes.byref(high)))
                require(low.value == 0 and high.value == 3, "paging.variant")
                rect = []
                for index in range(4):
                    coordinate, position = ctypes.c_double(), ctypes.c_int32(index)
                    self.checked(
                        lambda position=position, coordinate=coordinate: (
                            self.auto.SafeArrayGetElement(
                                pointer, ctypes.byref(position), ctypes.byref(coordinate)
                            )
                        )
                    )
                    require(
                        math.isfinite(coordinate.value) and -(2**31) < coordinate.value < 2**31,
                        "paging.variant",
                    )
                    rect.append(coordinate.value)
                require(rect[2] > 0 and rect[3] > 0, "paging.button")
                return rect
            boolean = ctypes.c_int16.from_buffer(value, 8).value
            require(boolean in (0, -1), "paging.variant")
            return boolean == -1
        except BaseException as exc:
            primary = exc
            raise
        finally:
            try:
                hr = self.auto.VariantClear(ctypes.byref(value))
                require(type(hr) is int and hr == 0, "paging.cleanup")
            except Exception:
                if primary is None:
                    raise
                if isinstance(primary, PagingFailure):
                    primary.cleanup.append("paging.cleanup")

    def read_facts(self):
        facts = {
            key: self.property(identifier, tag)
            for key, identifier, tag in (
                ("pid", 30002, 3),
                ("hwnd", 30020, 3),
                ("kind", 30003, 3),
                ("name", 30005, 8),
                ("enabled", 30010, 11),
                ("offscreen", 30022, 11),
                ("invoke", 30031, 11),
                ("automation_id", 30011, 8),
            )
        }
        facts["help_text"] = self.property(30013, 8, optional=True)
        facts["rect"] = self.property(30001, 0x2005)
        require(
            facts
            == {
                "pid": self.pid,
                "hwnd": self.hwnd,
                "kind": 50000,
                "name": "OK",
                "enabled": True,
                "offscreen": False,
                "invoke": True,
                "automation_id": "1",
                "help_text": facts["help_text"],
                "rect": facts["rect"],
            }
            and facts["help_text"] in (None, ""),
            "paging.button",
        )
        return facts

    def recheck(self):
        require(self.read_facts() == self.facts, "paging.binding")
        current, equal = ctypes.c_void_p(), ctypes.c_int32()
        primary = None
        try:
            self.checked(
                lambda: method(
                    self.automation,
                    6,
                    ctypes.c_int32,
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_void_p),
                )(self.automation, self.hwnd, ctypes.byref(current))
            )
            require(bool(current.value), "paging.binding")
            self.checked(
                lambda: method(
                    self.automation,
                    3,
                    ctypes.c_int32,
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_int32),
                )(self.automation, self.element, current, ctypes.byref(equal))
            )
            require(equal.value == 1, "paging.binding")
            self.identity_checks += 1
        except BaseException as exc:
            primary = exc
            raise
        finally:
            if current.value:
                try:
                    method(current, 2, ctypes.c_uint32)(current)
                except Exception:
                    if primary is None:
                        raise PagingFailure("paging.cleanup") from None
                    if isinstance(primary, PagingFailure):
                        primary.cleanup.append("paging.cleanup")

    def invoke(self):
        require(not self.dispatched and time.monotonic() < self.deadline, "paging.invoke")
        self.dispatched = True
        return method(self.pattern, 3, ctypes.c_int32)(self.pattern)

    def close(self):
        failed = False
        for pointer in (self.pattern, self.element, self.automation):
            if pointer.value:
                try:
                    method(pointer, 2, ctypes.c_uint32)(pointer)
                except Exception:
                    failed = True
                pointer.value = None
        if self.initialized:
            self.initialized = False
            try:
                self.ole.CoUninitialize()
            except Exception:
                failed = True
        require(not failed, "paging.cleanup")


class NativeBackend:
    def __init__(self, source):
        self.source, self.checks = source, {}
        self.deadline, self.button = time.monotonic() + WORKER_SECONDS, None
        self.binding_checks, self.native_rect = 0, None
        self.last_observation = None
        self.observation_validated = False

    def capture(self):
        self.last_observation = {
            "schema": diagnostic.WINDOW_OBSERVATION_SCHEMA,
            "source": self.source,
            "snapshots": [],
        }
        self.observation_validated = False
        diagnostic.selfcheck_source(self.source)
        first = diagnostic.native_window_observation(self.checks, self.deadline)
        self.last_observation["snapshots"].append(first)
        second = diagnostic.native_window_observation(self.checks, self.deadline)
        self.last_observation["snapshots"].append(second)
        # Real independent captures retain the existing coherent snapshot contract.
        observation = {
            "schema": diagnostic.WINDOW_OBSERVATION_SCHEMA,
            "source": self.source,
            "snapshots": [first, second],
        }
        snapshot = diagnostic.validate_window_observation(observation, self.source)
        self.last_observation = observation
        self.observation_validated = True
        return snapshot

    def prepare(self, target):
        self.native_binding(target)
        self.button = InvokeButton(
            target["button"]["properties"]["native_hwnd"], target["process"]["pid"], self.deadline
        )
        self.bound_session = target["session_id"]
        require(self.button.facts["rect"] == target["button"]["geometry"]["rect"], "paging.binding")

    def native_binding(self, target):
        from ctypes import wintypes

        api = ctypes.WinDLL("user32", use_last_error=True)
        api.IsWindow.argtypes, api.IsWindow.restype = [wintypes.HWND], wintypes.BOOL
        api.IsWindowVisible.argtypes, api.IsWindowVisible.restype = [wintypes.HWND], wintypes.BOOL
        api.GetWindowThreadProcessId.argtypes, api.GetWindowThreadProcessId.restype = (
            [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)],
            wintypes.DWORD,
        )
        api.GetClassNameW.argtypes, api.GetClassNameW.restype = (
            [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int],
            ctypes.c_int,
        )
        api.GetWindow.argtypes, api.GetWindow.restype = (
            [wintypes.HWND, wintypes.UINT],
            wintypes.HWND,
        )
        api.GetParent.argtypes, api.GetParent.restype = [wintypes.HWND], wintypes.HWND
        api.GetAncestor.argtypes, api.GetAncestor.restype = (
            [wintypes.HWND, wintypes.UINT],
            wintypes.HWND,
        )

        class Rect(ctypes.Structure):
            _fields_ = [(key, ctypes.c_int32) for key in ("left", "top", "right", "bottom")]

        api.GetWindowRect.argtypes, api.GetWindowRect.restype = (
            [wintypes.HWND, ctypes.POINTER(Rect)],
            wintypes.BOOL,
        )
        api.GetDlgCtrlID.argtypes, api.GetDlgCtrlID.restype = [wintypes.HWND], ctypes.c_int
        api.GetDlgItem.argtypes, api.GetDlgItem.restype = (
            [wintypes.HWND, ctypes.c_int],
            wintypes.HWND,
        )
        api.IsWindowEnabled.argtypes, api.IsWindowEnabled.restype = [wintypes.HWND], wintypes.BOOL
        for row in [target["window"], *target["owners"]]:
            pid, name = wintypes.DWORD(), ctypes.create_unicode_buffer(256)
            require(
                time.monotonic() < self.deadline
                and bool(api.IsWindow(row["hwnd"]))
                and int(api.GetWindowThreadProcessId(row["hwnd"], ctypes.byref(pid))) == row["tid"]
                and pid.value == row["pid"]
                and 0 < api.GetClassNameW(row["hwnd"], name, len(name)) < 255
                and hashlib.sha256(name.value.encode()).hexdigest() == row["class_sha256"]
                and int(api.GetWindow(row["hwnd"], 4) or 0) == row["owner_hwnd"]
                and bool(api.IsWindowVisible(row["hwnd"])) == row["visible"],
                "paging.binding",
            )
        hwnd = target["button"]["properties"]["native_hwnd"]
        require(
            int(api.GetAncestor(target["window"]["hwnd"], 2) or 0) == target["window"]["hwnd"]
            and int(api.GetParent(target["window"]["hwnd"]) or 0) == target["window"]["owner_hwnd"]
            and int(api.GetAncestor(target["window"]["hwnd"], 3) or 0)
            == target["metadata"]["root_owner_hwnd"],
            "paging.owner",
        )
        pid, name = wintypes.DWORD(), ctypes.create_unicode_buffer(256)
        tid = int(api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)))
        require(
            bool(api.IsWindow(hwnd))
            and tid == target["window"]["tid"]
            and pid.value == target["process"]["pid"]
            and api.GetClassNameW(hwnd, name, len(name)) == 6
            and name.value == "Button"
            and int(api.GetParent(hwnd) or 0) == target["window"]["hwnd"]
            and api.GetDlgCtrlID(hwnd) == 1
            and int(api.GetDlgItem(target["window"]["hwnd"], 1) or 0) == hwnd
            and bool(api.IsWindowEnabled(hwnd))
            and bool(api.IsWindowVisible(hwnd)),
            "paging.button",
        )
        rect = Rect()
        require(
            bool(api.GetWindowRect(hwnd, ctypes.byref(rect)))
            and rect.right > rect.left
            and rect.bottom > rect.top,
            "paging.button",
        )
        # GetWindowRect may be DPI-virtualized. Keep separate positive native
        # geometry; compare held UIA physical BoundingRectangle with captured UIA.
        self.binding_checks += 1
        self.native_rect = [rect.left, rect.top, rect.right, rect.bottom]

    def recheck(self, target):
        diagnostic.default_desktop(self.checks)
        context = diagnostic.desktop_context()
        require(
            context.get("session_id") == target["session_id"]
            and diagnostic.local_session_active(target["session_id"]) is True,
            "paging.desktop",
        )
        import psutil

        visible = diagnostic.visible_windows(self.checks)
        require(
            {str(hwnd): pid for hwnd, pid in visible.items()} == target["visible_owners"],
            "paging.binding",
        )
        require(
            not any(
                diagnostic.security_process_names(
                    psutil, self.deadline, owner_pids=set(visible.values())
                ).values()
            ),
            "paging.security",
        )
        require(
            diagnostic.observed_process(target["process"]["pid"], self.deadline)
            == target["process"],
            "paging.owner",
        )
        current = catalog.catalog_trust(MEMBER, MEMBER_SHA, r"C:\Windows", self.deadline)
        require(current == target["catalog"], "paging.catalog")
        self.native_binding(target)
        self.button.recheck()
        self.desktop_recheck()

    def desktop_recheck(self):
        diagnostic.default_desktop(self.checks)
        context = diagnostic.desktop_context()
        require(
            context.get("session_id") == self.bound_session
            and diagnostic.local_session_active(self.bound_session) is True,
            "paging.desktop",
        )

    def invoke(self):
        # After proof fsync, immediately before sole dispatch; no atomic claim.
        self.desktop_recheck()
        return self.button.invoke()

    def dispatched(self):
        return self.button.dispatched

    def proof(self):
        require(
            self.binding_checks == 3
            and self.button.identity_checks == 2
            and bool(self.button.pattern.value),
            "paging.binding",
        )
        return {
            "synthetic": False,
            "pattern_id": 10000,
            "pattern_iid": "fb377fbe-8ea6-46d5-9c73-6499642d3059",
            "pattern_acquired": True,
            "button_properties": copy.deepcopy(self.button.facts),
            "native_binding_checks": self.binding_checks,
            "same_element_checks": self.button.identity_checks,
            "native_rect": self.native_rect,
            "coordinate_contract": "UIA physical rectangle bound to UIA; native GetWindowRect separately positive and possibly virtualized",
        }

    def close(self):
        if self.button is not None:
            self.button.close()


def hosted_contract(approval, source):
    approval_contract(approval, source)
    require(
        os.name == "nt"
        and os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("RUNNER_OS") == "Windows"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
        and os.environ.get("GITHUB_SHA") == approval["activation_commit"]
        and re.fullmatch(r"[1-9][0-9]{0,19}", os.environ.get("GITHUB_RUN_ID", "")) is not None,
        "paging.host",
    )
    cloud_dev.check_python()
    cloud_dev.check_locks()
    diagnostic.selfcheck_source(source)


def native_ledger():
    # Fixed per-run file: choosing another output directory cannot enable retry.
    root = diagnostic.local_image_path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    return root / ("costflow-paging-once-" + os.environ["GITHUB_RUN_ID"] + ".json")


def validate_failure_observation(packet, source, expected_result=None):
    """Private retained evidence only: never supplies admission or action authority."""
    require(
        type(packet) is dict
        and set(packet)
        == {
            "schema",
            "source",
            "action_result",
            "failure_context",
            "last_observation",
            "observation_validated",
            "observer_checks",
        }
        and packet["schema"] == FAILURE_OBSERVATION_SCHEMA
        and packet["source"] == source,
        "paging.receipt",
    )
    action = validate_receipt(packet["action_result"], source)
    require(
        action["failure"] is not None and (expected_result is None or action == expected_result),
        "paging.receipt",
    )
    context = packet["failure_context"]
    require(
        type(context) is dict
        and set(context) == {"phase", "ordinary_rejection"}
        and type(context["phase"]) is str
        and context["phase"] in FAILURE_PHASES,
        "paging.receipt",
    )
    rejection = context["ordinary_rejection"]
    if rejection is not None:
        require(
            type(rejection) is dict
            and set(rejection)
            == {"window_hwnd", "owner_pid", "notice_owner_excluded", "diagnostics"}
            and type(rejection["window_hwnd"]) is int
            and 0 < rejection["window_hwnd"] < 2**64
            and type(rejection["owner_pid"]) is int
            and 0 < rejection["owner_pid"] < 2**32
            and type(rejection["notice_owner_excluded"]) is bool,
            "paging.receipt",
        )
        diagnostics = rejection["diagnostics"]
        require(
            type(diagnostics) is dict
            and set(diagnostics) <= {"predicates", "first_by_contract", "predicate"},
            "paging.receipt",
        )
        predicates = diagnostics.get("predicates", [])
        first = diagnostics.get("first_by_contract", {})
        predicate = diagnostics.get("predicate")
        require(
            type(predicates) is list
            and len(predicates) <= 16
            and all(type(code) is str and code in passive.PREDICATES for code in predicates)
            and type(first) is dict
            and len(first) <= 16
            and all(
                type(code) is str and code in passive.PREDICATES and key == code.rsplit(".", 1)[0]
                for key, code in first.items()
            )
            and (predicate is None or type(predicate) is str and predicate in passive.PREDICATES),
            "paging.receipt",
        )
    observation = packet["last_observation"]
    require(
        type(packet["observation_validated"]) is bool and type(packet["observer_checks"]) is dict,
        "paging.receipt",
    )
    if observation is not None:
        require(
            type(observation) is dict
            and set(observation) == {"schema", "source", "snapshots"}
            and observation["schema"] == diagnostic.WINDOW_OBSERVATION_SCHEMA
            and observation["source"] == source
            and type(observation["snapshots"]) is list
            and len(observation["snapshots"]) <= 2
            and all(type(snapshot) is dict for snapshot in observation["snapshots"]),
            "paging.receipt",
        )
        if packet["observation_validated"]:
            diagnostic.validate_window_observation(observation, source)
        if rejection is not None:
            require(packet["observation_validated"] is True, "paging.receipt")
            for snapshot in observation["snapshots"]:
                window = snapshot["windows"].get(str(rejection["window_hwnd"]))
                require(
                    window is not None
                    and window["pid"] == rejection["owner_pid"]
                    and window["visible"] is True,
                    "paging.receipt",
                )
    else:
        require(rejection is None and packet["observation_validated"] is False, "paging.receipt")
    return packet


def write_failure_observation(
    path, source, result, context, observation, *, observation_validated=True, observer_checks=None
):
    packet = validate_failure_observation(
        {
            "schema": FAILURE_OBSERVATION_SCHEMA,
            "source": source,
            "action_result": result,
            "failure_context": context,
            "last_observation": observation,
            "observation_validated": observation_validated,
            "observer_checks": {} if observer_checks is None else observer_checks,
        },
        source,
        result,
    )
    payload = canonical(packet)
    require(len(payload) <= FAILURE_OBSERVATION_BYTES, "paging.receipt")
    with path.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    path.chmod(0o600)
    require(path.read_bytes() == payload, "paging.receipt")


def read_failure_observation(path, source, expected_result=None):
    require(
        path.is_file()
        and not path.is_symlink()
        and 0 < path.stat().st_size <= FAILURE_OBSERVATION_BYTES,
        "paging.receipt",
    )
    return validate_failure_observation(json.loads(path.read_bytes()), source, expected_result)


def read_action_proof(path, source):
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size <= 64 * 1024,
        "paging.receipt",
    )
    proof = json.loads(path.read_bytes())
    require(
        type(proof) is dict
        and set(proof) == {"schema", "scope", "source", "target", "fresh_target_sha256", "native"}
        and proof["schema"] == SCHEMA
        and proof["scope"] == SCOPE
        and proof["source"] == source
        and hashlib.sha256(canonical(proof["target"])).hexdigest() == proof["fresh_target_sha256"],
        "paging.receipt",
    )
    target, native = proof["target"], proof["native"]
    require(
        type(target) is dict
        and set(target)
        == {
            "window",
            "process",
            "owners",
            "metadata",
            "catalog",
            "button",
            "session_id",
            "visible_owners",
        },
        "paging.receipt",
    )
    require(
        same_path(target["process"]["path"], MEMBER)
        and target["process"]["sha256"] == MEMBER_SHA
        and target["process"]["pid"] == target["window"]["pid"]
        and target["metadata"]["uia"]["body"]["complete"] is True
        and target["metadata"]["uia"]["body"]["warning_text"] is True
        and target["button"]["properties"]["control_type_id"] == 50000,
        "paging.receipt",
    )
    measured_name(target["metadata"]["uia"]["private_name"], TITLE)
    measured_name(target["button"]["name"], "OK")
    catalog.validate_result(target["catalog"], MEMBER, MEMBER_SHA, r"C:\Windows")
    require(
        type(native) is dict
        and set(native)
        == {
            "synthetic",
            "pattern_id",
            "pattern_iid",
            "pattern_acquired",
            "button_properties",
            "native_binding_checks",
            "same_element_checks",
            "native_rect",
            "coordinate_contract",
        }
        and native["synthetic"] is False
        and type(native["pattern_id"]) is int
        and native["pattern_id"] == 10000
        and native["pattern_iid"] == "fb377fbe-8ea6-46d5-9c73-6499642d3059"
        and native["pattern_acquired"] is True
        and type(native["native_binding_checks"]) is int
        and native["native_binding_checks"] == 3
        and type(native["same_element_checks"]) is int
        and native["same_element_checks"] == 2
        and native["coordinate_contract"]
        == "UIA physical rectangle bound to UIA; native GetWindowRect separately positive and possibly virtualized",
        "paging.receipt",
    )
    props = native["button_properties"]
    require(
        props
        == {
            "pid": target["process"]["pid"],
            "hwnd": target["button"]["properties"]["native_hwnd"],
            "kind": 50000,
            "name": "OK",
            "enabled": True,
            "offscreen": False,
            "invoke": True,
            "automation_id": "1",
            "help_text": props.get("help_text"),
            "rect": target["button"]["geometry"]["rect"],
        }
        and props["help_text"] in (None, ""),
        "paging.receipt",
    )
    return proof


def launch(approval, source):
    """Exact owned base-Python worker; timeout kills/reaps only that worker, never retries."""
    metadata = {
        "timeout_seconds": LAUNCH_SECONDS,
        "timed_out": False,
        "stdout_bytes": None,
        "stderr_bytes": None,
    }
    ledger = None
    result = None
    try:
        hosted_contract(approval, source)
        ledger = native_ledger()
        require(
            not ledger.exists()
            and not ledger.with_suffix(".proof.json").exists()
            and not ledger.with_suffix(".failure.json").exists(),
            "paging.attempt",
        )
        command = diagnostic.observation_command(source)
        args = (
            *command[:7],
            str(Path(__file__).resolve()),
            "--worker",
            canonical(approval).decode(),
        )
        with tempfile.TemporaryFile() as outgoing, tempfile.TemporaryFile() as errors:
            try:
                diagnostic.observation_process(args, metadata, outgoing, errors)
            finally:
                try:
                    metadata.update(
                        stdout_bytes=os.fstat(outgoing.fileno()).st_size,
                        stderr_bytes=os.fstat(errors.fileno()).st_size,
                    )
                except Exception:
                    pass  # Unknown is retained; never a synthetic zero-size output.
            if (
                metadata.get("exit_code") not in (None, 0)
                and type(metadata["stderr_bytes"]) is int
                and metadata["stderr_bytes"] <= 256 * 1024
            ):
                errors.seek(0)
                for line in errors.read(256 * 1024).splitlines():
                    try:
                        envelope = json.loads(line)
                    except (ValueError, UnicodeError):
                        continue
                    if (
                        type(envelope) is dict
                        and set(envelope) == {"schema", "blocked", "failure", "detail"}
                        and envelope["schema"] == SCHEMA
                        and envelope["blocked"] is True
                        and envelope["failure"] in CODES
                    ):
                        detail = envelope["detail"]
                        if (
                            type(detail) is dict
                            and set(detail) == {"kind", "os_error", "primitive"}
                            and type(detail["kind"]) is str
                            and detail["kind"]
                            in diagnostic.PROBE_EXCEPTION_KINDS
                            | {
                                "PagingFailure",
                                "PassivePredicateFailure",
                                "CatalogFailure",
                                "ObserverPrimitiveFailure",
                                "InfrastructureFailure",
                            }
                            and (
                                detail["os_error"] is None
                                or type(detail["os_error"]) is int
                                and 0 <= detail["os_error"] < 2**32
                            )
                            and (detail["primitive"] is None or detail["primitive"] in PRIMITIVES)
                        ):
                            failure = PagingFailure(envelope["failure"])
                            failure.child_detail = detail
                            raise failure
            require(
                metadata.get("worker_reaped") is True
                and metadata.get("timed_out") is False
                and metadata.get("exit_code") == 0
                and all(
                    metadata.get(k) is True
                    for k in (
                        "direct_worker",
                        "worker_ready",
                        "image_same",
                        "hash_same",
                        "parent_same",
                        "birth_stable",
                        "argv0_path_same",
                        "argv_tail_same",
                    )
                )
                and metadata.get("worker_terminated") is False,
                "paging.worker",
            )
            require(
                metadata["stdout_bytes"] <= 8192 and metadata["stderr_bytes"] <= 256 * 1024,
                "paging.receipt",
            )
            outgoing.seek(0)
            result = validate_receipt(json.loads(outgoing.read(8193)), source)
        private_proof = (
            read_action_proof(ledger.with_suffix(".proof.json"), source)
            if ledger.with_suffix(".proof.json").exists()
            else None
        )
        require(not result["invokes"] or private_proof is not None, "paging.receipt")
        witness = ledger_readback(
            ledger,
            source=source,
            approval=approval,
            target_sha256=private_proof["fresh_target_sha256"] if private_proof else None,
        )
        require(
            result["attempt_consumed"] == witness["consumed_or_uncertain"]
            and (not result["attempt_consumed"] or witness["intent_verified"]),
            "paging.receipt",
        )
        diagnostic.selfcheck_source(source)
        failure_path = ledger.with_suffix(".failure.json")
        failure_observation = (
            read_failure_observation(failure_path, source, result)
            if failure_path.exists()
            else None
        )
        require(result["failure"] is None or failure_observation is not None, "paging.receipt")
        return {
            "action": result,
            "worker_runtime": metadata,
            "ledger": witness,
            "private_action_proof": private_proof,
            "private_failure_observation": failure_observation,
        }
    except Exception as exc:
        failure = exc if isinstance(exc, PagingFailure) else PagingFailure("paging.worker")
        evidence_debt = None
        if result is not None and result["failure"] is not None:
            # The owned, validated typed action survived. Peer evidence/readback
            # failure is secondary debt; it never replaces that first cause.
            evidence_debt = fixed_detail(exc)
            failure = PagingFailure(result["failure"])
        witness = (
            ledger_readback(ledger, source=source, approval=approval)
            if ledger is not None
            else {
                "exists": None,
                "consumed_or_uncertain": True,
                "intent_verified": False,
                "bytes": None,
                "sha256": None,
            }
        )
        failure.evidence = {
            "worker_runtime": metadata,
            "ledger": witness,
            "dispatch_count": None,
            "dispatch_uncertain": True,
            "first_detail": getattr(exc, "child_detail", None) or fixed_detail(exc),
        }
        if result is not None:
            failure.evidence["action"] = result
            if evidence_debt is not None:
                failure.evidence["first_detail"] = result["failure_detail"]
                failure.evidence["evidence_debt"] = evidence_debt
        # A timeout may have occurred after proof creation or dispatch. Preserve
        # bounded proof when readable; never infer a zero invocation from silence.
        if ledger is not None:
            try:
                if ledger.with_suffix(".proof.json").is_file():
                    failure.evidence["private_action_proof"] = read_action_proof(
                        ledger.with_suffix(".proof.json"), source
                    )
            except Exception:
                failure.evidence["private_action_proof"] = None
            try:
                if ledger.with_suffix(".failure.json").is_file():
                    failure.evidence["private_failure_observation"] = read_failure_observation(
                        ledger.with_suffix(".failure.json"), source, result
                    )
            except Exception:
                failure.evidence["private_failure_observation"] = None
        raise failure from None


def execute_profile(context, output, confirmation, approval):
    """One owned wrapper receipt includes every action/uncertainty terminal branch.

    Historical receipt remains intact in a child directory and is included in
    this single artifact. The existing upload path and one-day retention suffice.
    """
    source = context["freeze"]["source"]
    approval_contract(approval, source)
    root = cloud_dev.fresh_output(output)
    evidence = root / "evidence"
    evidence.mkdir()
    receipt = {
        "schema": "costflow.paging_notice_historical_wrapper.v1",
        "source": source,
        "passed": False,
        "release_qualified": False,
        "paging": None,
        "historical": None,
        "failure": None,
    }

    def persist():
        payload = canonical(receipt)
        require(len(payload) <= diagnostic.MAX_RECEIPT, "paging.receipt")
        temporary = evidence / "receipt.writing"
        with temporary.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(0o600)
        os.replace(temporary, evidence / "receipt.json")

    persist()
    try:
        require(confirmation == diagnostic.CONFIRM, "paging.approval")
        receipt["paging"] = launch(approval, source)
        persist()  # Durable before entering any product/profile lane.
        action = receipt["paging"]["action"]
        require(
            action["may_enter_ordinary_historical_gates"] is True
            and action["failure"] is None
            and not action["cleanup"]
            and approval["continue_historical"] is True,
            "paging.post_observation",
        )
        receipt["historical"] = diagnostic.execute(
            context, str(root / "historical"), confirmation, forbid_paging_configuration=True
        )
        receipt["passed"] = receipt["historical"]["passed"] is True
        if not receipt["passed"]:
            receipt["failure"] = "historical.blocked"
    except PagingFailure as exc:
        receipt["failure"] = exc.code
        if receipt["paging"] is None:
            receipt["paging"] = {"failure": exc.code, **getattr(exc, "evidence", {})}
    except Exception:
        receipt["failure"] = "paging.worker"
    finally:
        persist()
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker")
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--freeze", type=Path)
    parser.add_argument("--freeze-sha256")
    parser.add_argument("--acquired", type=Path)
    parser.add_argument("--output")
    parser.add_argument("--confirm", default="")
    args = parser.parse_args()
    if args.worker:
        require(
            not any(
                (
                    args.approval,
                    args.freeze,
                    args.freeze_sha256,
                    args.acquired,
                    args.output,
                    args.confirm,
                )
            ),
            "paging.approval",
        )
        approval = json.loads(args.worker)
        source = approval["source"]
        hosted_contract(approval, source)
        backend, context, ledger = NativeBackend(source), {}, native_ledger()
        result = execute_once(backend, approval, source, ledger, failure_context=context)
        if result["failure"] is not None:
            try:
                write_failure_observation(
                    ledger.with_suffix(".failure.json"),
                    source,
                    result,
                    context,
                    backend.last_observation,
                    observation_validated=backend.observation_validated,
                    observer_checks=backend.checks,
                )
            except Exception:
                # The primary failure stays intact. Missing/partial private evidence
                # cannot authorize admission; launcher preserves uncertainty.
                result["cleanup"].append("paging.receipt")
        print(json.dumps(result))
        return 0
    require(
        args.approval is not None
        and args.freeze is not None
        and args.freeze_sha256 is not None
        and args.acquired is not None
        and args.output is not None
        and args.confirm == diagnostic.CONFIRM,
        "paging.approval",
    )
    require(
        args.approval.is_file()
        and not args.approval.is_symlink()
        and args.approval.stat().st_size <= 4096,
        "paging.approval",
    )
    approval = json.loads(args.approval.read_text())
    context = diagnostic.validate(args.freeze, args.freeze_sha256, args.acquired)
    source = context["freeze"]["source"]
    receipt = execute_profile(context, args.output, args.confirm, approval)
    print(
        json.dumps(
            {
                "passed": receipt["passed"],
                "failure": receipt["failure"],
                "historical_started": receipt["historical"] is not None,
                "release_qualified": False,
            }
        )
    )
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(
            json.dumps(
                {
                    "schema": SCHEMA,
                    "blocked": True,
                    "failure": exc.code if isinstance(exc, PagingFailure) else "paging.worker",
                    "detail": fixed_detail(exc),
                }
            ),
            file=sys.stderr,
        )
        raise SystemExit(1) from None
