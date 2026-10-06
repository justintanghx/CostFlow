"""Synthetic one-shot action contracts; never native Windows or callback qualification."""

import copy
import ctypes
import json
import time
from types import SimpleNamespace

import pytest
from test_cloud_windows_catalog import CATALOG, LEAF, SHA
from test_cloud_windows_coherent_guard import body_row, install_body, performance

from scripts import cloud_windows_paging_ack as a

SOURCE = {"commit": "a" * 40, "tree": "b" * 40}


def approval():
    return {
        "schema": a.SCHEMA,
        "scope": a.SCOPE,
        "source": SOURCE,
        "activation_commit": "c" * 40,
        "max_invokes": 1,
        "owner_authorized": True,
        "configuration_page_stops": True,
        "continue_historical": True,
    }


def notice(monkeypatch):
    # Existing fake catalog/file/COM data only; no captured VM IDs or raw fixtures.
    monkeypatch.setattr(a, "MEMBER_SHA", SHA)
    monkeypatch.setattr(a, "CATALOG", CATALOG)
    monkeypatch.setattr(a, "CATALOG_SHA", "b" * 64)
    monkeypatch.setattr(a, "LEAF_SHA", LEAF)
    monkeypatch.setattr(a, "SIP_SHA", (b"H" * 32).hex())
    snapshot = performance(monkeypatch)
    rows = [body_row(50006, ""), body_row(50000, "OK"), body_row(50020, a.NOTICE)]
    rows[1]["properties"]["native_hwnd"] = 702
    uia = snapshot["passive"]["windows"]["700"]["uia"]
    install_body(uia, rows)
    uia["body"].update(warning_text=True, text_complete=True)
    uia["descendant_scan"]["warning"] = True
    snapshot["windows"]["700"]["owner_hwnd"] = 800
    snapshot["windows"]["800"] = {
        **snapshot["windows"]["700"],
        "hwnd": 800,
        "tid": 801,
        "owner_hwnd": 0,
        "visible": False,
    }
    snapshot["passive"]["windows"]["700"]["root_owner_hwnd"] = 800
    snapshot["passive"]["windows"]["700"]["parent_hwnd"] = 800
    return snapshot


def disappeared(snapshot):
    value = copy.deepcopy(snapshot)
    value["windows"].pop("700")
    value["windows"].pop("800")
    value["processes"].pop("50")
    value["passive"]["windows"].pop("700")
    value["passive"]["signers"].pop("50")
    value["passive"]["catalogs"].pop("50")
    return value


class Backend:
    def __init__(self, snapshot, *, post=None, failure=None, fresh=None, hr=0):
        self.snapshot, self.post, self.failure = (
            snapshot,
            post or (disappeared(snapshot) if "700" in snapshot["windows"] else snapshot),
            failure,
        )
        self.fresh, self.hr, self.events, self.captures = fresh or snapshot, hr, [], 0

    def capture(self):
        self.events.append("capture")
        self.captures += 1
        if self.failure == "post" and self.captures == 3:
            raise RuntimeError("private failure")
        return copy.deepcopy(
            self.snapshot if self.captures == 1 else self.fresh if self.captures == 2 else self.post
        )

    def prepare(self, target):
        self.events.append("prepare")
        if self.failure == "prepare":
            raise a.PagingFailure("paging.pattern")

    def recheck(self, target):
        self.events.append("recheck")
        if (
            self.failure == "changed"
            or self.failure == "changed_after_intent"
            and self.events.count("recheck") == 2
        ):
            raise a.PagingFailure("paging.binding")

    def invoke(self):
        self.events.append("invoke")
        if self.failure == "timeout":
            raise TimeoutError("private text")
        return self.hr

    def dispatched(self):
        return "invoke" in self.events

    def proof(self):
        return {"synthetic": True}

    def close(self):
        self.events.append("close")
        if self.failure == "close":
            raise RuntimeError("private close failure")


def test_one_dispatch_consumed_before_invoke_and_post_disappearance(monkeypatch, tmp_path):
    snapshot = notice(monkeypatch)
    backend, ledger = Backend(snapshot), tmp_path / "once.json"
    original = backend.invoke

    def invoke():
        assert json.loads(ledger.read_text())["consumed"] is True
        return original()

    backend.invoke = invoke
    result = a.execute_once(backend, approval(), SOURCE, ledger)
    assert result["outcome"] == "acknowledged" and result["acknowledgment_observed"] is True
    assert result["invokes"] == 1 and result["attempt_consumed"] is True
    assert result["may_enter_ordinary_historical_gates"] is True
    assert (
        result["callback_internals_proved"] is False
        and result["configuration_page_may_open"] is True
    )
    assert backend.events == [
        "capture",
        "prepare",
        "capture",
        "recheck",
        "recheck",
        "invoke",
        "capture",
        "close",
    ]
    other = Backend(snapshot)
    blocked = a.execute_once(other, approval(), SOURCE, ledger)
    assert blocked["failure"] == "paging.attempt" and other.events == ["close"]
    assert blocked["attempt_consumed"] is True


def test_canonical_nonapplicable_pattern_unknown_is_retained_not_false(monkeypatch, tmp_path):
    snapshot = notice(monkeypatch)
    uia = snapshot["passive"]["windows"]["700"]["uia"]
    for row in uia["body"]["rows"]:
        for key in ("window_pattern", "is_modal"):
            row["properties"][key] = None
            row["property_errors"][key] = {
                "kind": "NativeFailure",
                "hresult": "0x00000000",
                "predicate": f"passive.uia.{key}.unsupported",
            }
    rows = uia["body"]["rows"]
    install_body(uia, rows)
    uia["body"].update(warning_text=True, text_complete=True)
    uia["descendant_scan"]["warning"] = True
    selected = a.select_notice(snapshot)
    assert selected["button"]["properties"]["window_pattern"] is None
    result = a.execute_once(Backend(snapshot), approval(), SOURCE, tmp_path / "once.json")
    assert result["outcome"] == "acknowledged"


def test_native_recheck_scopes_security_to_fresh_complete_visible_owners(monkeypatch):
    snapshot = notice(monkeypatch)
    target = a.select_notice(snapshot)
    backend = a.NativeBackend(SOURCE)
    backend.bound_session = 2
    monkeypatch.setattr(a.diagnostic, "default_desktop", lambda _: None)
    monkeypatch.setattr(a.diagnostic, "desktop_context", lambda: {"session_id": 2})
    monkeypatch.setattr(a.diagnostic, "local_session_active", lambda _: True)
    monkeypatch.setattr(
        a.diagnostic,
        "visible_windows",
        lambda _: {int(k): v for k, v in target["visible_owners"].items()},
    )
    calls = []

    def scoped_security(psutil, deadline, *, owner_pids):
        calls.append(owner_pids)
        assert owner_pids == set(target["visible_owners"].values())
        return {role: [] for role in a.diagnostic.SECURITY_PROCESSES}

    monkeypatch.setattr(a.diagnostic, "security_process_names", scoped_security)
    monkeypatch.setattr(a.diagnostic, "observed_process", lambda *_: target["process"])
    monkeypatch.setattr(a.catalog, "catalog_trust", lambda *_: target["catalog"])
    monkeypatch.setattr(backend, "native_binding", lambda _: None)
    backend.button = SimpleNamespace(recheck=lambda: calls.append("button"))
    backend.recheck(target)
    assert calls[-1] == "button"


def test_partial_durable_intent_reports_consumed_and_cannot_dispatch(monkeypatch, tmp_path):
    snapshot = notice(monkeypatch)
    ledger = tmp_path / "once.json"

    def partial(path, _):
        path.write_bytes(b"{")
        raise a.PagingFailure("paging.attempt")

    monkeypatch.setattr(a, "consume_attempt", partial)
    backend = Backend(snapshot)
    result = a.execute_once(backend, approval(), SOURCE, ledger)
    assert result["attempt_consumed"] is True and result["invokes"] == 0
    assert a.ledger_readback(ledger)["consumed_or_uncertain"] is True
    assert a.ledger_readback(ledger)["intent_verified"] is False and "invoke" not in backend.events


@pytest.mark.parametrize(
    "mutation",
    [
        "partial",
        "text_unknown",
        "wrong_text",
        "extra_button",
        "edit",
        "disabled",
        "offscreen",
        "foreign",
        "owner_visible",
        "owner_foreign",
        "owner_cycle",
        "root_owner",
        "image",
        "catalog",
        "leaf",
        "security",
        "desktop",
        "session",
        "warning_false",
        "title",
        "button_hwnd",
        "geometry",
        "modal",
        "window_pattern",
    ],
)
def test_ambiguous_or_unbound_notice_never_dispatches(monkeypatch, tmp_path, mutation):
    snapshot = notice(monkeypatch)
    uia = snapshot["passive"]["windows"]["700"]["uia"]
    body = uia["body"]
    button = next(row for row in body["rows"] if row["properties"]["control_type_id"] == 50000)
    if mutation == "partial":
        body["complete"] = False
    elif mutation == "text_unknown":
        body["text_complete"] = False
    elif mutation == "wrong_text":
        body["rows"][-1]["name"]["text"] = "another warning"
    elif mutation == "extra_button":
        body["rows"].append(body_row(50000, "Cancel"))
    elif mutation == "edit":
        body["rows"][0]["properties"]["control_type_id"] = 50004
    elif mutation == "disabled":
        button["properties"]["enabled"] = False
    elif mutation == "offscreen":
        button["properties"]["offscreen"] = True
    elif mutation == "foreign":
        button["properties"]["pid"] = 51
    elif mutation == "owner_visible":
        snapshot["windows"]["800"]["visible"] = True
    elif mutation == "owner_foreign":
        snapshot["windows"]["800"]["pid"] = 10
    elif mutation == "owner_cycle":
        snapshot["windows"]["800"]["owner_hwnd"] = 700
    elif mutation == "root_owner":
        snapshot["passive"]["windows"]["700"]["root_owner_hwnd"] = 700
    elif mutation == "image":
        snapshot["processes"]["50"]["sha256"] = "f" * 64
    elif mutation == "catalog":
        snapshot["passive"]["catalogs"]["50"]["evidence"]["attempts"][0]["catalog_before"][
            "sha256"
        ] = "f" * 64
    elif mutation == "leaf":
        snapshot["passive"]["catalogs"]["50"]["trust"]["leaf_sha256"] = "f" * 64
    elif mutation == "security":
        snapshot["security"]["consent.exe"] = [50]
    elif mutation == "desktop":
        snapshot["desktop"] = "WinSta0/Winlogon"
    elif mutation == "session":
        snapshot["active"] = False
    elif mutation == "warning_false":
        body["warning_text"] = False
    elif mutation == "title":
        uia["private_name"]["text"] = "Consent"
    elif mutation == "button_hwnd":
        button["properties"]["native_hwnd"] = 0
    elif mutation == "geometry":
        button["geometry"]["state"] = "unavailable"
    elif mutation == "modal":
        button["properties"]["is_modal"] = True
    elif mutation == "window_pattern":
        button["properties"]["window_pattern"] = True
    backend, ledger = Backend(snapshot), tmp_path / "once.json"
    result = a.execute_once(backend, approval(), SOURCE, ledger)
    assert result["failure"] and result["invokes"] == 0 and not ledger.exists()
    assert "invoke" not in backend.events and result["may_enter_ordinary_historical_gates"] is False


@pytest.mark.parametrize(
    "failure,hr,consumed,invokes",
    [
        ("prepare", 0, False, 0),
        ("changed", 0, False, 0),
        ("changed_after_intent", 0, True, 0),
        ("timeout", 0, True, 1),
        (None, -2147467259, True, 1),
        (None, 1, True, 1),
        ("post", 0, True, 1),
        ("close", 0, True, 1),
    ],
)
def test_uncertainty_and_cleanup_never_retry_or_continue(
    monkeypatch, tmp_path, failure, hr, consumed, invokes
):
    backend, ledger = Backend(notice(monkeypatch), failure=failure, hr=hr), tmp_path / "once.json"
    result = a.execute_once(backend, approval(), SOURCE, ledger)
    assert result["failure"] and result["may_enter_ordinary_historical_gates"] is False
    assert result["attempt_consumed"] is consumed and ledger.exists() is consumed
    assert result["invokes"] == invokes and backend.events.count("invoke") == invokes
    if invokes:
        assert backend.captures == 3  # Failed/uncertain Invoke still attempts observation.


@pytest.mark.parametrize(
    "post_kind",
    [
        "same_notice",
        "configuration",
        "other_warning",
        "unknown",
        "security",
        "changed_source_owner",
    ],
)
def test_post_action_settings_or_new_warning_stops_without_second_click(
    monkeypatch, tmp_path, post_kind
):
    snapshot = notice(monkeypatch)
    post = disappeared(snapshot)
    if post_kind in {"same_notice", "configuration"}:
        post = copy.deepcopy(snapshot)
        if post_kind == "configuration":
            post = performance(monkeypatch)
    elif post_kind == "security":
        post["security"]["smartscreen.exe"] = [99]
    elif post_kind == "changed_source_owner":
        post["processes"]["10"]["created"] += 1
    else:
        post["windows"]["900"] = {**post["windows"]["100"], "hwnd": 900}
        post["passive"]["windows"]["900"] = copy.deepcopy(post["passive"]["windows"]["100"])
        post["passive"]["windows"]["900"]["root_owner_hwnd"] = 900
        post["passive"]["windows"]["900"]["uia"]["native_hwnd"] = 900
        if post_kind == "other_warning":
            uia = post["passive"]["windows"]["900"]["uia"]
            install_body(uia, [body_row(50020, "warning: unrelated actual warning", pid=10)])
            uia["body"]["warning_text"] = uia["descendant_scan"]["warning"] = True
    backend = Backend(snapshot, post=post)
    result = a.execute_once(backend, approval(), SOURCE, tmp_path / "once.json")
    assert result["failure"] and result["may_enter_ordinary_historical_gates"] is False
    assert backend.events.count("invoke") == 1 and result["acknowledgment_observed"] is False
    if post_kind in {"configuration", "same_notice"}:
        assert result["failure"] == "paging.post_configuration"


def test_notice_absent_uses_all_ordinary_gates_without_consuming(monkeypatch, tmp_path):
    backend = Backend(disappeared(notice(monkeypatch)))
    result = a.execute_once(backend, approval(), SOURCE, tmp_path / "once.json")
    assert result["outcome"] == "notice_absent" and result["invokes"] == 0
    assert result["may_enter_ordinary_historical_gates"] is True and backend.events == [
        "capture",
        "close",
    ]


@pytest.mark.parametrize(
    "key,value",
    [
        ("owner_authorized", False),
        ("max_invokes", True),
        ("max_invokes", 2),
        ("configuration_page_stops", False),
        ("scope", "all warnings"),
        ("activation_commit", "abc"),
    ],
)
def test_approval_must_be_exact_and_explicit(key, value):
    permit = approval()
    permit[key] = value
    with pytest.raises(a.PagingFailure, match="paging.approval"):
        a.approval_contract(permit, SOURCE)


class Call:
    def __init__(self, call):
        self.call = call

    def __call__(self, *args):
        return self.call(*args)


class FakeInvokeCOM:
    def __init__(self, monkeypatch, *, fail=None):
        self.fail, self.events, self.held = fail, [], []
        self.strings = {
            30005: ctypes.create_unicode_buffer("OK"),
            30011: ctypes.create_unicode_buffer("1"),
            30013: ctypes.create_unicode_buffer(""),
        }
        self.rectangle = (ctypes.c_double * 4)(10.0, 20.0, 100.0, 30.0)
        self.element = self.table(
            {
                11: self.callback(
                    ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.POINTER(a.Variant)
                )(self.read),
                14: self.callback(
                    ctypes.c_int32, ctypes.c_int32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
                )(self.pattern),
            }
        )
        self.invoke = self.table(
            {3: self.callback(ctypes.c_int32)(lambda _: self.events.append("invoke") or 0)}
        )
        self.automation = self.table(
            {
                6: self.callback(ctypes.c_int32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
                    lambda _, hwnd, out: setattr(out.contents, "value", self.element) or 0
                ),
                3: self.callback(
                    ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int32)
                )(
                    lambda _, old, new, out: (
                        setattr(out.contents, "value", 0 if fail == "identity" else 1) or 0
                    )
                ),
                53: self.callback(ctypes.c_int32, a.Variant, ctypes.POINTER(ctypes.c_int32))(
                    lambda _, value, out: setattr(out.contents, "value", 0) or 0
                ),
            }
        )
        ole = SimpleNamespace(
            CoInitializeEx=Call(lambda *_: 0),
            CoUninitialize=Call(lambda: self.events.append("uninitialize")),
            CoCreateInstance=Call(
                lambda _, p, c, iid, out: setattr(out._obj, "value", self.automation) or 0
            ),
        )
        auto = SimpleNamespace(
            VariantClear=Call(self.clear),
            SysStringLen=Call(
                lambda ptr: len(
                    next(
                        text.value
                        for text in self.strings.values()
                        if ctypes.addressof(text) == ptr
                    )
                )
            ),
            SafeArrayGetDim=Call(lambda _: 1),
            SafeArrayGetLBound=Call(lambda _, dim, out: setattr(out._obj, "value", 0) or 0),
            SafeArrayGetUBound=Call(lambda _, dim, out: setattr(out._obj, "value", 3) or 0),
            SafeArrayGetElement=Call(
                lambda _, position, out: (
                    setattr(out._obj, "value", self.rectangle[position._obj.value]) or 0
                )
            ),
        )
        monkeypatch.setattr(
            ctypes, "WinDLL", lambda name, **_: ole if name == "ole32" else auto, raising=False
        )
        monkeypatch.setattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, raising=False)

    def callback(self, restype, *args):
        return ctypes.CFUNCTYPE(restype, ctypes.c_void_p, *args)

    def table(self, slots):
        array = (ctypes.c_void_p * 54)()
        release = self.callback(ctypes.c_uint32)(lambda _: self.events.append("release") or 0)
        for slot, callback in {2: release, **slots}.items():
            array[slot] = ctypes.cast(callback, ctypes.c_void_p)
        pointer = ctypes.pointer(ctypes.cast(array, ctypes.POINTER(ctypes.c_void_p)))
        self.held.extend((array, pointer, release, *slots.values()))
        return ctypes.cast(pointer, ctypes.c_void_p).value

    def read(self, _, identifier, ignore_defaults, out):
        assert ignore_defaults == 1
        self.events.append(("read", identifier))
        value = out.contents
        ctypes.memset(out, 0, ctypes.sizeof(a.Variant))
        if identifier in self.strings:
            value.vt, value.payload[0] = 8, ctypes.addressof(self.strings[identifier])
        elif identifier == 30001:
            value.vt, value.payload[0] = 0x2005, ctypes.addressof(self.rectangle)
        elif identifier in (30002, 30020, 30003):
            value.vt = 3
            ctypes.c_int32.from_buffer(value, 8).value = {30002: 50, 30020: 702, 30003: 50000}[
                identifier
            ]
        else:
            value.vt = 11
            ctypes.c_int16.from_buffer(value, 8).value = 0 if identifier == 30022 else -1
        if self.fail == "wrong_tag" and identifier == 30031:
            value.vt = 3
        if self.fail == "disabled" and identifier == 30010:
            ctypes.c_int16.from_buffer(value, 8).value = 0
        return 1 if self.fail == "s_false" and identifier == 30005 else 0

    def pattern(self, _, pattern_id, iid, out):
        assert pattern_id == 10000
        self.events.append("pattern")
        out.contents.value = self.invoke
        return -2147467259 if self.fail == "pattern" else 0

    def clear(self, _):
        self.events.append("clear")
        return -2147467259 if self.fail == "clear" else 0


def test_actual_com_slots_typed_pattern_identity_and_one_dispatch(monkeypatch):
    fake = FakeInvokeCOM(monkeypatch)
    button = a.InvokeButton(702, 50, time.monotonic() + 30)
    assert "invoke" not in fake.events
    button.recheck()
    assert button.invoke() == 0
    with pytest.raises(a.PagingFailure):
        button.invoke()
    button.close()
    assert fake.events.count("invoke") == 1 and fake.events.count("release") == 4
    assert fake.events.count("uninitialize") == 1


@pytest.mark.parametrize(
    "failure", ["wrong_tag", "disabled", "s_false", "pattern", "clear", "identity"]
)
def test_native_pattern_or_identity_failure_releases_without_dispatch(monkeypatch, failure):
    fake = FakeInvokeCOM(monkeypatch, fail=failure)
    with pytest.raises(a.PagingFailure):
        button = a.InvokeButton(702, 50, time.monotonic() + 30)
        try:
            button.recheck()
        finally:
            button.close()
    assert "invoke" not in fake.events and fake.events.count("uninitialize") == 1
    assert fake.events.count("release") >= 2


def test_fixed_native_worker_boundary_is_not_readonly_worker_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(a, "hosted_contract", lambda *_: None)
    monkeypatch.setattr(a, "native_ledger", lambda: tmp_path / "once.json")
    monkeypatch.setattr(
        a.diagnostic, "observation_command", lambda _: tuple(str(i) for i in range(13))
    )

    def owned_worker(args, metadata, out, err):
        assert args[:7] == tuple(str(i) for i in range(7)) and args[8] == "--worker"
        assert json.loads(args[9]) == approval() and metadata["timeout_seconds"] == 35
        metadata.update(worker_reaped=True, timed_out=True, exit_code=1)

    monkeypatch.setattr(a.diagnostic, "observation_process", owned_worker)
    with pytest.raises(a.PagingFailure, match="paging.worker"):
        a.launch(approval(), SOURCE)


@pytest.mark.parametrize(
    "mutation",
    [
        "extra",
        "invokes_bool",
        "fake_callback_proof",
        "raw_failure",
        "false_consumed",
        "outcome",
        "source",
        "unsafe_continue",
    ],
)
def test_launch_receipt_is_exact_typed_and_consistent(monkeypatch, tmp_path, mutation):
    result = a.execute_once(
        Backend(notice(monkeypatch)), approval(), SOURCE, tmp_path / "once.json"
    )
    assert a.validate_receipt(result, SOURCE) is result
    if mutation == "extra":
        result["private_caption"] = "unrelated caption"
    elif mutation == "invokes_bool":
        result["invokes"] = True
    elif mutation == "fake_callback_proof":
        result["callback_internals_proved"] = True
    elif mutation == "raw_failure":
        result["failure"] = "private exception text"
    elif mutation == "false_consumed":
        result["attempt_consumed"] = False
    elif mutation == "outcome":
        result["outcome"] = "notice_absent"
    elif mutation == "source":
        result["source"] = {"commit": "f" * 40, "tree": "e" * 40}
    elif mutation == "unsafe_continue":
        result.update(outcome="blocked", failure="paging.post_configuration")
    with pytest.raises(a.PagingFailure):
        a.validate_receipt(result, SOURCE)


def test_delayed_configuration_on_new_process_remains_blocked_in_historical_guard(monkeypatch):
    snapshot = performance(monkeypatch)
    # It ordinarily qualifies as a known benign settings baseline. The explicit
    # post-ack policy must reject it even when a callback launches a new owner.
    assert a.passive.background_role(
        snapshot, snapshot, snapshot["windows"]["700"], operation_scope="read-only"
    )
    with pytest.raises(a.diagnostic.InfrastructureFailure) as failure:
        a.diagnostic.guard_post_paging_configuration(snapshot, {})
    assert failure.value.receipt["infrastructure_code"] == "guard.paging_configuration"
    a.diagnostic.guard_post_paging_configuration(disappeared(notice(monkeypatch)), {})


@pytest.mark.parametrize(
    "outcome", ["launch_timeout", "configuration_stop", "historical_failed", "historical_passed"]
)
def test_single_wrapper_receipt_retains_every_terminal_branch(monkeypatch, tmp_path, outcome):
    snapshot = notice(monkeypatch)
    context = {"freeze": {"source": SOURCE}}
    ledger = tmp_path / "consumed.json"
    action = a.execute_once(Backend(snapshot), approval(), SOURCE, ledger)
    launched = {
        "action": action,
        "worker_runtime": {"worker_reaped": True},
        "ledger": a.ledger_readback(ledger),
    }
    if outcome == "configuration_stop":
        launched["action"].update(
            outcome="blocked",
            failure="paging.post_configuration",
            acknowledgment_observed=False,
            may_enter_ordinary_historical_gates=False,
        )

    def launch(*_):
        if outcome == "launch_timeout":
            failure = a.PagingFailure("paging.worker")
            failure.evidence = {
                "dispatch_count": None,
                "dispatch_uncertain": True,
                "worker_runtime": {"timed_out": True, "worker_reaped": True},
                "ledger": a.ledger_readback(ledger),
            }
            raise failure
        return launched

    calls = []

    def historical(context, output, confirm, *, forbid_paging_configuration):
        assert forbid_paging_configuration is True
        calls.append(output)
        return {
            "passed": outcome == "historical_passed",
            "profile_accessed": True,
            "packaged_code_executed": True,
            "release_qualified": False,
        }

    monkeypatch.setattr(a, "launch", launch)
    monkeypatch.setattr(a.diagnostic, "execute", historical)
    result = a.execute_profile(context, str(tmp_path / "profile"), a.diagnostic.CONFIRM, approval())
    retained = json.loads((tmp_path / "profile/evidence/receipt.json").read_text())
    assert retained == result and retained["release_qualified"] is False
    if outcome == "launch_timeout":
        assert (
            retained["paging"]["dispatch_count"] is None
            and retained["paging"]["ledger"]["consumed_or_uncertain"] is True
        )
    else:
        assert retained["paging"]["action"]["invokes"] == 1
    assert len(calls) == (1 if outcome.startswith("historical") else 0)
    assert retained["passed"] is (outcome == "historical_passed")
    if outcome == "historical_failed":
        assert retained["failure"] == "historical.blocked"


@pytest.mark.parametrize("binding", ["source", "approval", "target"])
def test_durable_ledger_readback_requires_exact_approved_bindings(monkeypatch, tmp_path, binding):
    path = tmp_path / "once.json"
    a.execute_once(Backend(notice(monkeypatch)), approval(), SOURCE, path)
    value = json.loads(path.read_bytes())
    expect_source, expect_approval = SOURCE, approval()
    expect_target = value["intent"]["target_sha256"]
    assert (
        a.ledger_readback(
            path, source=expect_source, approval=expect_approval, target_sha256=expect_target
        )["intent_verified"]
        is True
    )
    if binding == "source":
        expect_source = {"commit": "f" * 40, "tree": "e" * 40}
    elif binding == "approval":
        expect_approval = {**expect_approval, "activation_commit": "e" * 40}
    else:
        expect_target = "f" * 64
    witness = a.ledger_readback(
        path, source=expect_source, approval=expect_approval, target_sha256=expect_target
    )
    assert witness["intent_verified"] is False and witness["consumed_or_uncertain"] is True


def test_native_action_proof_and_ledger_share_target_hash(monkeypatch, tmp_path):
    snapshot = notice(monkeypatch)
    path = tmp_path / "once.json"
    a.execute_once(Backend(snapshot), approval(), SOURCE, path)
    proof = json.loads(path.with_suffix(".proof.json").read_bytes())
    assert proof["fresh_target_sha256"] == json.loads(path.read_bytes())["intent"]["target_sha256"]
    target = proof["target"]
    proof["native"] = {
        "synthetic": False,
        "pattern_id": 10000,
        "pattern_iid": "fb377fbe-8ea6-46d5-9c73-6499642d3059",
        "pattern_acquired": True,
        "button_properties": {
            "pid": 50,
            "hwnd": 702,
            "kind": 50000,
            "name": "OK",
            "enabled": True,
            "offscreen": False,
            "invoke": True,
            "automation_id": "1",
            "help_text": None,
            "rect": target["button"]["geometry"]["rect"],
        },
        "native_binding_checks": 3,
        "same_element_checks": 2,
        "native_rect": [5, 10, 55, 25],
        "coordinate_contract": "UIA physical rectangle bound to UIA; native GetWindowRect separately positive and possibly virtualized",
    }
    path.with_suffix(".proof.json").write_bytes(a.canonical(proof))
    # Synthetic coordinate case: native virtualized pixels need not equal UIA
    # physical coordinates; these are read-only geometries, not click positions.
    assert a.read_action_proof(path.with_suffix(".proof.json"), SOURCE) == proof
    proof["target"]["process"]["created"] += 1
    path.with_suffix(".proof.json").write_bytes(a.canonical(proof))
    with pytest.raises(a.PagingFailure):
        a.read_action_proof(path.with_suffix(".proof.json"), SOURCE)


def test_worker_identity_failure_retains_first_fixed_cause_and_measured_counts(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(a, "hosted_contract", lambda *_: None)
    monkeypatch.setattr(a, "native_ledger", lambda: tmp_path / "once.json")
    monkeypatch.setattr(
        a.diagnostic, "observation_command", lambda _: tuple(str(i) for i in range(13))
    )

    def failure(args, metadata, out, err):
        err.write(b"private error must not be retained verbatim")
        err.flush()
        metadata.update(worker_reaped=True, worker_terminated=True)
        raise a.diagnostic.ObserverPrimitiveFailure(
            "worker.image_hash", OSError(5, "private detail")
        )

    monkeypatch.setattr(a.diagnostic, "observation_process", failure)
    with pytest.raises(a.PagingFailure) as caught:
        a.launch(approval(), SOURCE)
    evidence = caught.value.evidence
    assert evidence["first_detail"]["primitive"] == "worker.image_hash"
    assert evidence["first_detail"]["os_error"] == 5
    assert evidence["worker_runtime"]["stderr_bytes"] > 0
    assert "private detail" not in json.dumps(evidence)


def test_host_failure_and_preexisting_marker_keep_terminal_evidence(monkeypatch, tmp_path):
    def blocked(*_):
        raise a.PagingFailure("paging.host")

    monkeypatch.setattr(a, "hosted_contract", blocked)
    with pytest.raises(a.PagingFailure) as caught:
        a.launch(approval(), SOURCE)
    assert caught.value.code == "paging.host" and caught.value.evidence["dispatch_count"] is None
    monkeypatch.setattr(a, "hosted_contract", lambda *_: None)
    path = tmp_path / "once.json"
    path.write_bytes(b"{")
    monkeypatch.setattr(a, "native_ledger", lambda: path)
    with pytest.raises(a.PagingFailure) as caught:
        a.launch(approval(), SOURCE)
    assert (
        caught.value.code == "paging.attempt"
        and caught.value.evidence["ledger"]["consumed_or_uncertain"] is True
    )


def test_action_worker_environment_retains_only_needed_nonsecret_host_fields(monkeypatch):
    for key, value in {
        "GITHUB_SHA": "c" * 40,
        "GITHUB_RUN_ID": "12345",
        "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_TEMP": "synthetic temporary root",
        "COSTFLOW_SECRET": "must not escape",
    }.items():
        monkeypatch.setenv(key, value)
    environment = a.diagnostic.environment()
    assert all(
        key in environment
        for key in ("GITHUB_SHA", "GITHUB_RUN_ID", "RUNNER_ENVIRONMENT", "RUNNER_TEMP")
    )
    assert "COSTFLOW_SECRET" not in environment


def test_desktop_readback_follows_com_identity_and_immediately_precedes_dispatch(monkeypatch):
    events = []
    backend = a.NativeBackend(SOURCE)
    backend.bound_session = 2
    monkeypatch.setattr(a.diagnostic, "default_desktop", lambda _: events.append("default"))
    monkeypatch.setattr(
        a.diagnostic, "desktop_context", lambda: events.append("session") or {"session_id": 2}
    )
    monkeypatch.setattr(a.diagnostic, "local_session_active", lambda _: True)
    backend.button = SimpleNamespace(invoke=lambda: events.append("invoke") or 0)
    assert backend.invoke() == 0 and events == ["default", "session", "invoke"]
