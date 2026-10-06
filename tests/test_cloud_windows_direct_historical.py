"""Synthetic no-background-input guards; no captured VM data or native execution."""

import copy
import ctypes

import pytest
from test_cloud_windows_coherent_body_native import BodyCOM
from test_cloud_windows_coherent_guard import body_row, install_body, unsupported_name
from test_cloud_windows_paging_ack import notice
from test_cloud_windows_passive import scoped_fixture

from scripts import cloud_windows_historical_diagnostic as d
from scripts import cloud_windows_paging_ack as a
from scripts import cloud_windows_passive as p


def chrome(snapshot, *, wrapped=False, icon=True, close=True):
    u = snapshot["passive"]["windows"]["700"]["uia"]
    rows = copy.deepcopy(u["body"]["rows"])
    if not icon:
        rows = [r for r in rows if r["properties"]["control_type_id"] != 50006]
    if wrapped:
        for r in rows:
            r["depth"] = 2
        rows.insert(0, body_row(50026, ""))
    rows.append(body_row(50037, ""))
    if close:
        r = body_row(50000, "Close")
        r["depth"] = 2
        rows.append(r)
    install_body(u, rows)
    u["body"].update(warning_text=True, text_complete=True)
    u["descendant_scan"]["warning"] = True
    return snapshot


def partial_root(snapshot, hwnd):
    w = snapshot["windows"][str(hwnd)]
    role = {100: "desktop", 200: "taskbar", 400: "terminal"}[hwnd]
    u = snapshot["passive"]["windows"][str(hwnd)]["uia"]
    row = body_row(50025 if hwnd == 400 else 50020, "", pid=w["pid"])
    row["name"] = unsupported_name()
    if hwnd == 200:
        row["properties"]["offscreen"] = True
        row["geometry"] = {
            "state": "unavailable",
            "variant_tag": 13,
            "check_bool": 1,
            "read_hresult": 0,
            "check_hresult": 0,
            "clear_hresult": 0,
            "error": {
                "kind": "NativeFailure",
                "hresult": "0x00000000",
                "predicate": "passive.body.geometry.type",
            },
        }
    install_body(u, [body_row(50020, "Normal label", pid=w["pid"]), row])
    error = {"kind": "NativeFailure", "hresult": "0x00000000", "predicate": "passive.body.name"}
    u["body"].update(complete=False, text_complete=False, baseline_role=role, error=error)
    u["error"] = error
    u.pop("descendant_scan")
    return u


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("icon", [False, True])
@pytest.mark.parametrize("close", [False, True])
def test_semantic_notice_layout_keeps_unique_OK_and_finite_chrome(
    monkeypatch, wrapped, icon, close
):
    s = chrome(notice(monkeypatch), wrapped=wrapped, icon=icon, close=close)
    target = a.notice_target(s)
    assert target["button"]["name"]["text"] == "OK"
    assert target["button"]["properties"]["native_hwnd"] == 702
    assert target["metadata"]["parent_hwnd"] == target["window"]["owner_hwnd"] == 800


@pytest.mark.parametrize(
    "mutation",
    [
        "parent_zero",
        "parent_foreign",
        "extra_OK",
        "extra_Cancel",
        "chrome_Cancel",
        "unparented_Close",
        "extra_text",
        "edit",
        "title_unknown",
        "OK_geometry",
        "foreign_chrome",
        "depth_gap",
        "nested_warning",
    ],
)
def test_notice_readonly_characterization_rejects_unbound_or_extra_actions(monkeypatch, mutation):
    s = chrome(notice(monkeypatch))
    u = s["passive"]["windows"]["700"]["uia"]
    rows = u["body"]["rows"]
    if mutation.startswith("parent_"):
        s["passive"]["windows"]["700"]["parent_hwnd"] = 0 if mutation == "parent_zero" else 999
    elif mutation in {"extra_OK", "extra_Cancel", "extra_text", "edit", "nested_warning"}:
        kind, label = {
            "extra_OK": (50000, "OK"),
            "extra_Cancel": (50000, "Cancel"),
            "extra_text": (50020, "other"),
            "edit": (50004, ""),
            "nested_warning": (50020, "Security warning"),
        }[mutation]
        rows.append(body_row(kind, label))
    elif mutation == "chrome_Cancel":
        rows[-1]["name"]["text"] = "Cancel"
    elif mutation == "unparented_Close":
        rows[-1]["depth"] = 1
    elif mutation == "title_unknown":
        u["private_name"] = unsupported_name()
    elif mutation == "OK_geometry":
        next(r for r in rows if r["name"].get("text") == "OK")["geometry"]["rect"][2] = 0
    elif mutation == "foreign_chrome":
        rows[-1]["properties"]["pid"] = 999
    else:
        rows[-1]["depth"] = 4
    with pytest.raises((a.PagingFailure, p.PassivePredicateFailure)):
        a.notice_target(s)


@pytest.mark.parametrize("scope", ["silent-install", "login-visibility"])
def test_opt_in_direct_guard_matches_notice_without_action_and_retains_partial_telemetry(
    monkeypatch, scope
):
    s = chrome(notice(monkeypatch))
    partial_root(s, 400)
    partial_root(s, 200)
    before = copy.deepcopy(s)
    monkeypatch.setattr(a, "select_notice", lambda *_: pytest.fail("No acknowledgment path"))
    monkeypatch.setattr(a, "consume_attempt", lambda *_: pytest.fail("No intent"))
    monkeypatch.setattr(a.NativeBackend, "invoke", lambda *_: pytest.fail("No Invoke"))
    with pytest.raises(d.InfrastructureFailure):
        d.guard_window_scope(s, s, scope, {}, d.Path("synthetic.exe"), "0" * 64, {})
    assert (
        d.guard_window_scope(
            s,
            s,
            scope,
            {},
            d.Path("synthetic.exe"),
            "0" * 64,
            {},
            allow_preexisting_paging_notice=True,
        )
        == set()
    )
    assert s == before
    for hwnd in (200, 400):
        assert s["passive"]["windows"][str(hwnd)]["uia"]["body"]["complete"] is False
        assert s["passive"]["windows"][str(hwnd)]["uia"]["body"]["text_complete"] is False


@pytest.mark.parametrize("hwnd", [200, 400])
@pytest.mark.parametrize(
    "mutation",
    [
        "read",
        "check",
        "clear",
        "bool",
        "tag",
        "warning",
        "modal",
        "dialog",
        "window",
        "foreign",
        "unknown_type",
        "cleanup",
        "empty",
        "wrong_role",
        "trusted_false",
        "root_modal",
        "new_birth",
    ],
)
def test_partial_nonapplicability_never_masks_root_identity_or_interaction_risk(hwnd, mutation):
    s = scoped_fixture()
    u = partial_root(s, hwnd)
    baseline = copy.deepcopy(s)
    r = u["body"]["rows"][-1]
    if mutation in {"read", "check", "clear"}:
        r["name"][mutation + "_hresult"] = -1
    elif mutation in {"bool", "tag"}:
        r["name"]["check_bool" if mutation == "bool" else "variant_tag"] = 0
    elif mutation == "warning":
        u["body"]["rows"][0]["name"]["text"] = "Security warning"
    elif mutation in {"modal", "dialog", "window", "foreign", "unknown_type"}:
        key, value = {
            "modal": ("is_modal", True),
            "dialog": ("is_dialog", True),
            "window": ("control_type_id", 50032),
            "foreign": ("pid", 99),
            "unknown_type": ("control_type_id", 59999),
        }[mutation]
        r["properties"][key] = value
    elif mutation == "cleanup":
        u["error"]["cleanup"] = ["passive.body.release"]
    elif mutation == "empty":
        u["body"]["rows"] = []
    elif mutation == "wrong_role":
        u["body"]["baseline_role"] = "performance"
    elif mutation == "trusted_false":
        s["passive"]["signers"][str(s["windows"][str(hwnd)]["pid"])]["trusted"] = False
    elif mutation == "root_modal":
        u["is_modal"] = True
    else:
        s["processes"][str(s["windows"][str(hwnd)]["pid"])]["created"] += 1
    assert (
        p.background_role(s, baseline, s["windows"][str(hwnd)], operation_scope="silent-install")
        is None
    )


@pytest.mark.parametrize(
    "mutation",
    [
        "visible",
        "read",
        "clear",
        "not_supported_false",
        "bad_tag",
        "cleanup",
        "performance",
        "modal",
    ],
)
def test_unavailable_geometry_requires_canonical_offscreen_nonWindow_baseline(mutation):
    s = scoped_fixture()
    u = partial_root(s, 200)
    r = u["body"]["rows"][-1]
    role = "taskbar"
    if mutation == "visible":
        r["properties"]["offscreen"] = False
    elif mutation in {"read", "clear"}:
        r["geometry"][mutation + "_hresult"] = -1
    elif mutation == "not_supported_false":
        r["geometry"]["check_bool"] = 0
    elif mutation == "bad_tag":
        r["geometry"]["variant_tag"] = 3
    elif mutation == "cleanup":
        r["geometry"]["error"]["cleanup"] = ["passive.body.release"]
    elif mutation == "performance":
        role = "performance"
    else:
        r["properties"]["is_modal"] = True
    assert not p.scoped_geometry_unknown(r, 10, role)


def test_Custom_unknown_name_continues_to_descendant_warning(monkeypatch):
    native = BodyCOM(monkeypatch, mode="structural_unknown", nodes=3, chain=True)
    native.structural_kind = 50025
    native.names[2].value = "warning"
    u = native.run(baseline_role="terminal")
    assert u["body"]["complete"] and not u["body"]["text_complete"]
    assert len(u["body"]["rows"]) == 3 and u["body"]["warning_text"]
    assert not p.clear_descendants(u, operation_scope="silent-install")


def test_geometry_only_exception_rejects_actual_WindowPattern():
    s = scoped_fixture()
    u = partial_root(s, 200)
    row = u["body"]["rows"][-1]
    row["name"] = body_row(50020, "Normal", pid=10)["name"]
    row["properties"]["window_pattern"] = True
    assert not p.scoped_geometry_unknown(row, 10, "taskbar")


def test_partial_route_never_ignores_independently_measured_scan_warning():
    s = scoped_fixture()
    u = partial_root(s, 400)
    u["descendant_scan"] = {"warning": True}
    assert not p.partial_baseline_coverage(u, 20, "terminal")
    assert p.background_role(s, s, s["windows"]["400"], operation_scope="silent-install") is None


@pytest.mark.parametrize("role", ["desktop", "taskbar", "performance"])
def test_Custom_name_nonapplicability_is_terminal_specific(monkeypatch, role):
    native = BodyCOM(monkeypatch, mode="structural_unknown", nodes=3, chain=True)
    native.structural_kind = 50025
    u = native.run(baseline_role=role)
    assert not u["body"]["complete"] and u["error"]["predicate"] == "passive.body.name"


class OffscreenCOM(BodyCOM):
    def read(self, node, identifier, ignore_defaults, variant):
        hr = super().read(node, identifier, ignore_defaults, variant)
        if self.node_index[node] == 1:
            if identifier == 30001:
                ctypes.c_uint16.from_address(variant).value = 13
            elif identifier == p.PROPERTIES["offscreen"][0]:
                ctypes.c_int16.from_address(variant + 8).value = -1
        return hr


@pytest.mark.parametrize("warning", [False, True])
def test_native_offscreen_geometry_coverage_preserved_and_children_still_scanned(
    monkeypatch, warning
):
    native = OffscreenCOM(monkeypatch, mode="structural_unknown", nodes=3, chain=True)
    native.structural_kind = 50020
    if warning:
        native.names[2].value = "warning"
    u = native.run(baseline_role="taskbar")
    assert (
        u["body"]["complete"]
        and not u["body"]["geometry_complete"]
        and not u["body"]["text_complete"]
    )
    assert len(u["body"]["rows"]) == 3
    assert u["body"]["rows"][0]["geometry"]["state"] == "unavailable"
    assert u["body"]["warning_text"] is warning
    assert p.clear_descendants(u, operation_scope="silent-install") is (not warning)
    assert {event[1] for event in native.events if event[0] == "release"} == {
        0,
        1,
        2,
        3,
        "walker",
        "automation",
    }


@pytest.mark.parametrize(
    "mutation",
    [
        "consent",
        "smartscreen",
        "secure_desktop",
        "new_visible",
        "notice_text",
        "notice_catalog",
        "owner_changed",
        "unknown_dialog",
        "terminal_warning",
        "taskbar_visible_unknown_geometry",
    ],
)
def test_direct_guard_still_blocks_security_or_changed_interactive_scope(monkeypatch, mutation):
    s = chrome(notice(monkeypatch))
    partial_root(s, 400)
    partial_root(s, 200)
    baseline = copy.deepcopy(s)
    if mutation in {"consent", "smartscreen"}:
        s["security"]["consent.exe" if mutation == "consent" else "smartscreen.exe"] = [50]
    elif mutation == "secure_desktop":
        s["desktop"] = "WinSta0/Winlogon"
    elif mutation == "new_visible":
        s["windows"]["800"]["visible"] = True
    elif mutation == "notice_text":
        s["passive"]["windows"]["700"]["uia"]["body"]["rows"][2]["name"]["text"] = "another warning"
    elif mutation == "notice_catalog":
        s["passive"]["catalogs"]["50"]["trust"]["trusted"] = False
    elif mutation == "owner_changed":
        s["windows"]["700"]["owner_hwnd"] = 999
    elif mutation == "unknown_dialog":
        s["passive"]["windows"]["400"]["uia"]["is_dialog"] = True
    elif mutation == "terminal_warning":
        s["passive"]["windows"]["400"]["uia"]["body"]["rows"][0]["name"]["text"] = (
            "Security warning"
        )
    else:
        s["passive"]["windows"]["200"]["uia"]["body"]["rows"][-1]["properties"]["offscreen"] = False
    with pytest.raises(d.InfrastructureFailure):
        d.guard_window_scope(
            s,
            baseline,
            "silent-install",
            {},
            d.Path("synthetic.exe"),
            "0" * 64,
            {},
            allow_preexisting_paging_notice=True,
        )


DIRECT_SOURCE = {"commit": "a" * 40, "tree": "b" * 40}


@pytest.fixture
def windows_paths(monkeypatch):
    from pathlib import PureWindowsPath

    monkeypatch.setattr(d, "Path", PureWindowsPath)


def telemetry_pair(hwnd=400):
    before = scoped_fixture()
    owner = before["windows"][str(hwnd)]["pid"]
    install_body(
        before["passive"]["windows"][str(hwnd)]["uia"], [body_row(50020, "Ready", pid=owner)]
    )
    return before, copy.deepcopy(before)


def pair_packet(before, after):
    return {
        "schema": d.WINDOW_OBSERVATION_SCHEMA,
        "source": DIRECT_SOURCE,
        "snapshots": [before, after],
    }


@pytest.mark.parametrize("hwnd", [100, 200, 400])
@pytest.mark.parametrize(
    "drift", ["text", "nodes", "layout", "focus", "enabled", "root_name", "partial"]
)
def test_direct_finite_baseline_telemetry_drift_keeps_raw_and_both_gates(
    windows_paths, hwnd, drift
):
    from test_cloud_windows_coherent_guard import name

    before, after = telemetry_pair(hwnd)
    u = after["passive"]["windows"][str(hwnd)]["uia"]
    rows = copy.deepcopy(u["body"]["rows"])
    if drift == "text":
        rows[0]["name"] = name("Installing synthetic package 37 percent")
    elif drift == "nodes":
        rows.append(body_row(50020, "New ordinary label", pid=after["windows"][str(hwnd)]["pid"]))
    elif drift == "layout":
        rows[0]["geometry"]["rect"] = [25.0, 40.0, 300.0, 45.0]
    elif drift == "focus":
        u["keyboard_focus"] = not u["keyboard_focus"]
        after["passive"]["windows"][str(hwnd)]["foreground"] = not after["passive"]["windows"][
            str(hwnd)
        ]["foreground"]
        rows[0]["properties"]["keyboard_focus"] = True
    elif drift == "enabled":
        u["enabled"] = not u["enabled"]
        rows[0]["properties"]["enabled"] = False
    elif drift == "root_name":
        u["private_name"] = name("Ordinary background title")
    if drift == "partial":
        partial_root(after, hwnd)
    else:
        install_body(u, rows)
    raw = copy.deepcopy(pair_packet(before, after))
    assert d.direct_baseline_projection(before) == d.direct_baseline_projection(after)
    assert d.validate_window_observation(raw, DIRECT_SOURCE, direct_baseline=True) == before
    assert raw == pair_packet(before, after)
    with pytest.raises(d.InfrastructureFailure):
        d.validate_window_observation(raw, DIRECT_SOURCE)
    assert (
        d.guard_window_scope(
            after,
            before,
            "silent-install",
            {},
            d.Path("synthetic.exe"),
            "0" * 64,
            {},
            allow_preexisting_paging_notice=True,
        )
        == set()
    )


@pytest.mark.parametrize("hwnd", [100, 200, 400])
@pytest.mark.parametrize(
    "fault",
    [
        "warning",
        "modal",
        "dialog",
        "Window",
        "WindowPattern",
        "foreign",
        "owner",
        "birth",
        "hash",
        "trust",
        "rectangle",
        "class",
        "scan_incomplete",
        "unknown_name",
        "root_warning",
    ],
)
def test_direct_telemetry_projection_does_not_admit_changed_safety_facts(
    windows_paths, hwnd, fault
):
    import hashlib

    from test_cloud_windows_coherent_guard import name

    before, after = telemetry_pair(hwnd)
    window = after["windows"][str(hwnd)]
    metadata = after["passive"]["windows"][str(hwnd)]
    u = metadata["uia"]
    rows = copy.deepcopy(u["body"]["rows"])
    if fault == "warning":
        rows[0]["name"] = name("Windows protected your PC: warning")
    elif fault in {"modal", "dialog", "Window", "WindowPattern", "foreign"}:
        prop, value = {
            "modal": ("is_modal", True),
            "dialog": ("is_dialog", True),
            "Window": ("control_type_id", 50032),
            "WindowPattern": ("window_pattern", True),
            "foreign": ("pid", 999),
        }[fault]
        rows[0]["properties"][prop] = value
    elif fault == "owner":
        window["owner_hwnd"] = 999
    elif fault in {"birth", "hash"}:
        after["processes"][str(window["pid"])]["created" if fault == "birth" else "sha256"] = (
            1234.0 if fault == "birth" else "f" * 64
        )
    elif fault == "trust":
        after["passive"]["signers"][str(window["pid"])]["trusted"] = False
    elif fault == "rectangle":
        metadata["rect"][2] += 1
    elif fault == "class":
        metadata["class"] = "UnapprovedInteractiveRoot"
        window["class_sha256"] = hashlib.sha256(metadata["class"].encode()).hexdigest()
    elif fault == "scan_incomplete":
        u["descendant_scan"]["complete"] = False
    elif fault == "unknown_name":
        rows[0]["name"] = {"state": "not_read", "reason": "foreign_or_unknown_owner"}
    elif fault == "root_warning":
        u["private_name"] = name("User account control: do you want to allow")
    if fault != "scan_incomplete":
        install_body(u, rows)
        if fault == "warning":
            u["body"]["warning_text"] = u["descendant_scan"]["warning"] = True
    with pytest.raises(
        (d.InfrastructureFailure, d.ObserverPrimitiveFailure, p.PassivePredicateFailure)
    ):
        d.validate_window_observation(
            pair_packet(before, after), DIRECT_SOURCE, direct_baseline=True
        )


def test_direct_does_not_project_performance_or_unapproved_target_body(monkeypatch):
    from test_cloud_windows_coherent_guard import name, performance

    before = performance(monkeypatch)
    after = copy.deepcopy(before)
    row = after["passive"]["windows"]["700"]["uia"]["body"]["rows"][0]
    row["name"] = name("Different performance setting")
    assert d.direct_baseline_projection(before) != d.direct_baseline_projection(after)


@pytest.mark.parametrize("scope", ["silent-install", "login-visibility"])
def test_symmetric_warning_is_not_cleared_by_direct_comparison(scope):
    from test_cloud_windows_coherent_guard import name

    before, after = telemetry_pair()
    for s in (before, after):
        u = s["passive"]["windows"]["400"]["uia"]
        rows = copy.deepcopy(u["body"]["rows"])
        rows[0]["name"] = name("Restart required: warning")
        install_body(u, rows)
        u["body"]["warning_text"] = u["descendant_scan"]["warning"] = True
    with pytest.raises(d.InfrastructureFailure):
        d.guard_window_scope(
            after,
            before,
            scope,
            {},
            d.Path("synthetic.exe"),
            "0" * 64,
            {},
            allow_preexisting_paging_notice=True,
        )


def test_direct_observer_parent_and_worker_use_same_explicit_mode(monkeypatch, windows_paths):
    before, after = telemetry_pair()
    after["passive"]["windows"]["400"]["uia"]["body"]["rows"][0]["geometry"]["rect"][0] += 2
    calls = []
    snapshots = iter((before, after))
    monkeypatch.setattr(d.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(d.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(d, "selfcheck_source", lambda _: None)
    monkeypatch.setattr(d, "observation_budget", lambda _: None)

    def native(_checks, _deadline, **kwargs):
        calls.append(kwargs)
        return next(snapshots)

    monkeypatch.setattr(d, "native_window_observation", native)
    value = d.execute_window_observer(DIRECT_SOURCE, direct_baseline=True)
    assert "failure" not in value and len(calls) == 2
    assert all(call["direct_baseline"] is True and isinstance(call["failure_context"], dict) for call in calls)
    command = tuple(str(i) for i in range(13))

    def cmd(_source, **kwargs):
        calls.append(kwargs)
        return command

    monkeypatch.setattr(d, "observation_command", cmd)

    def run(*args, **kwargs):
        assert args == command and kwargs == {"role": "observation", "timeout": 15}
        return {**value, "observer_runtime": {}}

    monkeypatch.setattr(d, "run_json", run)
    assert d.observe_windows({}, DIRECT_SOURCE, direct_baseline=True) == before
    assert calls[-1] == {"direct_baseline": True}


@pytest.mark.parametrize(
    "other",
    [
        "--observe-windows",
        "--observer-selfcheck-worker",
        "--targeted-windows-worker",
        "--apply",
        "--observe-preexisting-paging-notice",
    ],
)
def test_direct_baseline_worker_cannot_mix_execution_or_other_modes(monkeypatch, other):
    monkeypatch.setattr(d.sys, "argv", ["diagnostic", "--observe-direct-baseline", other])
    with pytest.raises(SystemExit) as caught:
        d.main()
    assert caught.value.code == 2


@pytest.mark.parametrize("value", [1, "true", None])
def test_nonboolean_direct_mode_never_enters_observation(value):
    with pytest.raises(ValueError):
        d.observe_windows({}, DIRECT_SOURCE, direct_baseline=value)
    with pytest.raises(ValueError):
        d.execute_window_observer(DIRECT_SOURCE, direct_baseline=value)


@pytest.mark.parametrize("fault", ["WindowPattern", "root_warning"])
def test_direct_symmetric_interactive_risk_is_not_just_a_stability_difference(windows_paths, fault):
    from test_cloud_windows_coherent_guard import name

    before, after = telemetry_pair()
    for snapshot in (before, after):
        u = snapshot["passive"]["windows"]["400"]["uia"]
        if fault == "root_warning":
            u["private_name"] = name("Windows protected your PC: warning")
        else:
            rows = copy.deepcopy(u["body"]["rows"])
            rows[0]["properties"]["window_pattern"] = True
            install_body(u, rows)
    with pytest.raises(d.ObserverPrimitiveFailure):
        d.validate_window_observation(
            pair_packet(before, after), DIRECT_SOURCE, direct_baseline=True
        )
