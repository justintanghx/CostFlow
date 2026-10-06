"""Synthetic target selection, private evidence and product-isolation contracts."""
import copy
import ctypes
import json
from pathlib import PureWindowsPath
from types import SimpleNamespace

import pytest

from scripts import cloud_windows_historical_diagnostic as d
from scripts import cloud_windows_passive as p

SOURCE = {"commit": "1" * 40, "tree": "2" * 40}
CONTEXT = {"windows_directory": r"C:\Windows", "program_files": r"C:\Program Files",
           "shell_hwnd": 120, "console_hwnd": 0}
TERMINAL = r"C:\Program Files\WindowsApps\Microsoft.WindowsTerminal_1.2.3.0_x64__8wekyb3d8bbwe\WindowsTerminal.exe"


def capture():
    return {"collection_complete": False, "target_state": "incomplete", "roots": {},
            **{key: False for key in ("product_assets_accessed", "product_executed", "profile_accessed",
                                      "trust_store_changed", "private_key_used", "guard_qualified")}}


def private_name(text):
    return {"state": "measured", **p.bounded_private_text(text), "variant_tag": 8, "read_hresult": 0,
            "check_hresult": 0, "check_bool": 0, "clear_hresult": 0, "bstr_units": len(text)}


def properties(pid, hwnd):
    return {"pid": pid, "native_hwnd": hwnd, "control_type_id": 50033, "enabled": True, "offscreen": False,
            "is_dialog": False, "window_pattern": False, "is_modal": False, "keyboard_focus": False}


def facts(values):
    return {key: {"variant_tag": 3 if kind is int else 11, "read_hresult": 0, "check_hresult": 0,
                  "check_bool": 0, "not_supported": False, "type_matches": True,
                  "bool_valid": True if kind is bool else None,
                  "typed_value": None if key in {"pid", "native_hwnd"} else values[key],
                  "clear_hresult": 0, "semantic": "typed"} for key, (_, kind) in p.PROPERTIES.items()}


class Call:
    def __init__(self, action):
        self.action = action

    def __call__(self, *args):
        return self.action(*args)


@pytest.fixture
def native(monkeypatch):
    from ctypes import wintypes

    import psutil

    rows = {110: (11, "#32770"), 120: (12, "Progman"), 130: (12, "Shell_TrayWnd"),
            140: (14, "CASCADIA_HOSTING_WINDOW_CLASS"), 150: (99, "SyntheticPrivateWindow")}
    paths = {11: r"C:\Windows\System32\SystemPropertiesPerformance.exe", 12: r"C:\Windows\Explorer.EXE",
             14: TERMINAL, 50: r"C:\Windows\System32\SyntheticParent.exe"}
    events, calls = [], {}
    def process(pid):
        calls[pid] = calls.get(pid, 0) + 1
        return {"pid": pid, "created": 1.0 if pid == 50 else 100.0,
                "path": paths[pid], "sha256": "a" * 64, "session_id": 2}
    monkeypatch.setattr(d, "observed_process", lambda pid, deadline: process(pid))
    monkeypatch.setattr(psutil, "Process", lambda pid: SimpleNamespace(
        exe=lambda: events.append(("exe", pid)) or paths[pid], ppid=lambda: 50))
    monkeypatch.setattr(d, "local_image_path", lambda raw: PureWindowsPath(raw))
    monkeypatch.setattr(d, "default_desktop", lambda checks: None)
    monkeypatch.setattr(d, "desktop_context", lambda: {"session_id": 2, "session_query_succeeded": True})
    monkeypatch.setattr(d, "local_session_active", lambda _: True)
    monkeypatch.setattr(p, "native_context", lambda: copy.deepcopy(CONTEXT))
    def signer(path):
        events.append(("signer", path))
        return {"trusted": True, "microsoft_leaf": True, "leaf_sha256": "b" * 64,
                "state_closed": True, "policy": "cache-only-no-revocation", "status": "0x00000000"}
    monkeypatch.setattr(p, "microsoft_trust", signer)
    def metadata(hwnd, **kwargs):
        events.append(("uia", hwnd, kwargs))
        pid, name = rows[hwnd]
        values = properties(pid, hwnd)
        uia = {**values, "root_only": True, "property_errors": {}, "variant_facts": facts(values)}
        if hwnd == 110:
            uia["private_name"] = private_name("Synthetic dialog name")
        else:
            child = properties(pid, 0)
            child["is_dialog"] = True
            uia["descendant_witness"] = {"state": "rejected", "depth": 1, "accepted_nodes": 0,
                "conditions": p.descendant_rejection_facts(child, pid), "properties": child,
                "property_errors": {}, "variant_facts": facts(child),
                "private_name": private_name("Synthetic rejected child")}
            uia["error"] = p.failure(p.PassivePredicateFailure("passive.descendants.warning_or_unknown"))
        return {"class": name if name in p.CLASSES else "other", "root_owner_hwnd": hwnd,
                "parent_hwnd": 0, "rect": [0, 0, 100, 100], "cloaked": 0, "dpi_awareness": 0,
                "screen_intersects": True, "foreground": False, "geometry_errors": {}, "uia": uia}
    monkeypatch.setattr(p, "native_window", metadata)
    def class_name(hwnd, buffer, _):
        buffer.value = rows[hwnd][1]
        return len(buffer.value)
    def thread(hwnd, pointer):
        ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD)).contents.value = rows[hwnd][0]
        return hwnd + 1
    text = "Synthetic performance title"
    api = SimpleNamespace(**{name: Call(fn) for name, fn in {
        "OpenInputDesktop": lambda *_: 1, "CloseDesktop": lambda *_: events.append(("closed",)) or True,
        "EnumDesktopWindows": lambda _, callback, __: all(callback(hwnd, 0) for hwnd in list(rows)),
        "IsWindow": lambda hwnd: hwnd in rows, "IsWindowVisible": lambda _: True,
        "GetWindowThreadProcessId": thread, "GetClassNameW": class_name, "GetWindow": lambda *_: 0,
        "GetWindowTextLengthW": lambda _: len(text),
        "GetWindowTextW": lambda _, buffer, __: setattr(buffer, "value", text) or len(text),
    }.items()})
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_, **__: api, raising=False)
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, raising=False)
    monkeypatch.setattr(ctypes, "set_last_error", lambda _: None, raising=False)
    monkeypatch.setattr(d, "win32_error", lambda: 0)
    return SimpleNamespace(rows=rows, paths=paths, events=events, calls=calls, api=api, process=process)


def test_targeted_one_pass_keeps_all_rejected_properties_and_never_qualifies(native):
    value, checks = capture(), {}
    d.targeted_native_capture(value, checks, d.time.monotonic() + 12)
    assert value["collection_complete"] and value["desktop_closed"]
    assert set(value["roots"]) == set(d.TARGET_CLASSES)
    assert 99 not in {event[1] for event in native.events if event[0] == "exe"}
    performance = value["roots"]["performance"]
    assert performance["parent"]["depth"] == 1 and performance["parent"]["stable"]
    assert performance["private_title"]["text"] == "Synthetic performance title"
    for role in ("desktop", "taskbar", "terminal"):
        child = value["roots"][role]["metadata"]["uia"]["descendant_witness"]
        assert set(child["properties"]) == set(p.PROPERTIES) == set(child["variant_facts"])
        assert child["conditions"]["dialog_true"] and not child["conditions"]["nonmodal"]
    assert not value["guard_qualified"]
    value.update(source_before=True, source_after=True, infrastructure_checks=d.safe_check_states(checks))
    d.validate_targeted_observation({"schema": d.TARGETED_OBSERVATION_SCHEMA, "source": SOURCE, "capture": value}, SOURCE)


@pytest.mark.parametrize("kind", ["absent", "ambiguous", "wrong-image"])
def test_performance_absent_or_ambiguous_stops_without_substitute_text(native, kind):
    if kind == "absent":
        del native.rows[110]
    elif kind == "ambiguous":
        native.rows[111] = native.rows[110]
    else:
        native.paths[11] = r"C:\Synthetic\SystemPropertiesPerformance.exe"
    value = capture()
    d.targeted_native_capture(value, {}, d.time.monotonic() + 12)
    assert value["target_state"] == "not_reproduced" and not value["collection_complete"]
    assert not value["roots"] and not any(x[0] in {"uia", "signer"} for x in native.events)
    assert value["desktop_closed"]


def test_parent_signature_failure_keeps_lineage_and_does_not_inherit_trust(native, monkeypatch):
    monkeypatch.setattr(p, "microsoft_trust", lambda path: (_ for _ in ()).throw(
        p.PassivePredicateFailure("passive.microsoft_trust.unclassified")))
    result = d.targeted_parent(11, native.process(11), d.time.monotonic() + 12)
    assert result["state"] == "measured" and result["depth"] == 1 and result["stable"]
    assert result["process"]["pid"] == 50 and "error" in result["signer"]


@pytest.mark.parametrize("text", ["x" * 513, "🙂" * 257, "\ud800"])
def test_private_text_rejects_oversize_and_invalid_unicode_without_truncation(text):
    with pytest.raises(p.PassivePredicateFailure):
        p.bounded_private_text(text)


def test_descendant_witness_lists_simultaneous_failures_and_preserves_release():
    value = properties(99, 0)
    value.update(control_type_id=50032, is_dialog=True, is_modal=True, keyboard_focus=True)
    value.update(property_errors={}, variant_facts=facts(value))
    witness, released = {}, []
    with pytest.raises(p.PassivePredicateFailure) as caught:
        p.bounded_descendant_scan(0, 10, lambda root: 1, lambda _: None, lambda _: value, released.append,
            lambda: True, diagnostics=witness, rejected_name=lambda _: pytest.fail("Foreign name read"))
    assert caught.value.code == "passive.descendants.warning_or_unknown" and released == [1]
    assert not witness["conditions"]["owner_matches"] and witness["conditions"]["dialog_true"]
    assert witness["conditions"]["modal_true"] and witness["conditions"]["window_control"]
    assert not witness["conditions"]["focus_clear"]
    assert witness["private_name"]["state"] == "not_read"


@pytest.mark.parametrize("key", ["product_executed", "profile_accessed", "guard_qualified"])
def test_parent_validator_rejects_any_qualification_or_product_flag(key):
    value = capture()
    value[key] = True
    with pytest.raises(d.ObserverPrimitiveFailure):
        d.validate_targeted_observation({"schema": d.TARGETED_OBSERVATION_SCHEMA, "source": SOURCE, "capture": value}, SOURCE)


def test_private_controller_never_calls_assets_profile_or_apply(tmp_path, monkeypatch):
    for name in ("execute", "execute_probe", "validate", "repository_fixture", "observe_windows"):
        monkeypatch.setattr(d, name, lambda *_, **__: pytest.fail("Product or broad census entered"))
    monkeypatch.setattr(d.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(d.cloud_dev, "check_locks", lambda: None)
    reads = []
    monkeypatch.setattr(d, "selfcheck_source", lambda source: reads.append(source))
    monkeypatch.setattr(d, "observation_command", lambda source, **kw: ("synthetic",))
    monkeypatch.setattr(d, "run_json", lambda *_, **__: {"schema": d.TARGETED_OBSERVATION_SCHEMA,
        "source": SOURCE, "capture": capture(), "observer_runtime": {"worker_reaped": True}})
    result = d.targeted_window_diagnostic(SOURCE, str(tmp_path / "private"))
    assert reads == [SOURCE, SOURCE] and not result["collection_complete"]
    assert not result["product_executed"] and not result["profile_accessed"]
    assert json.loads((tmp_path / "private" / "receipt.json").read_text()) == result


@pytest.mark.parametrize("extra", ["--apply", "--provenance-only", "--observe-windows", "--window-snapshot-diagnostic"])
def test_cli_conflicting_product_or_broad_mode_is_rejected(monkeypatch, extra):
    monkeypatch.setattr(d, "os", SimpleNamespace(name="nt", environ={"GITHUB_ACTIONS": "true",
        "RUNNER_OS": "Windows", "GITHUB_RUN_ATTEMPT": "1"}))
    monkeypatch.setattr(d.sys, "argv", ["diagnostic", "--targeted-windows-diagnostic", "--source-commit",
        SOURCE["commit"], "--source-tree", SOURCE["tree"], "--output", "synthetic", extra])
    monkeypatch.setattr(d, "targeted_window_diagnostic", lambda *_: pytest.fail("Conflicting capture ran"))
    with pytest.raises(SystemExit) as exc:
        d.main()
    assert exc.value.code == 2


def test_public_controller_summary_never_prints_private_text(monkeypatch, capsys):
    monkeypatch.setattr(d, "os", SimpleNamespace(name="nt", environ={"GITHUB_ACTIONS": "true",
        "RUNNER_OS": "Windows", "GITHUB_RUN_ATTEMPT": "1"}))
    monkeypatch.setattr(d.sys, "argv", ["diagnostic", "--targeted-windows-diagnostic", "--source-commit",
        SOURCE["commit"], "--source-tree", SOURCE["tree"], "--output", "synthetic"])
    monkeypatch.setattr(d, "targeted_window_diagnostic", lambda *_: {"collection_complete": True,
        "capture": {"private_title": "synthetic-private-caption", "pid": 123}})
    assert d.main() == 0
    public = json.loads(capsys.readouterr().out)
    assert set(public) == {"collection_complete", "product_executed", "release_qualified"}


def test_disabled_workflow_retains_five_minute_one_attempt_private_contract():
    text = (d.ROOT / ".github/workflows/cloud-windows-targeted-diagnostic.yml").read_text()
    assert "false &&" in text and "timeout-minutes: 5" in text and "timeout-minutes: 1" in text
    assert "retention-days: 1" in text and "github.run_attempt == 1" in text
    assert "workflow_dispatch" not in text and "setup-WinAppCli" not in text
    assert "--apply" not in text and "--freeze" not in text and "--acquired" not in text


@pytest.mark.parametrize("mode", ["name", "empty", "check-failed", "read-failed", "unsupported", "oversize",
                                  "clear-failed", "unbound-root", "unbound-child", "foreign-child", "changed-root", "changed-child"])
def test_private_bstr_bounds_all_hresult_outputs_and_external_owner_scope(monkeypatch, mode):
    held, events = [], []
    class Borrowed(ctypes.Structure):
        _fields_ = [("vt", ctypes.c_uint16), ("reserved", ctypes.c_uint16 * 3), ("payload", ctypes.c_uint64 * 2)]
    def table(slots):
        array = (ctypes.c_void_p * 54)()
        for index, callback in slots.items():
            array[index] = ctypes.cast(callback, ctypes.c_void_p)
        pointer = ctypes.pointer(ctypes.cast(array, ctypes.POINTER(ctypes.c_void_p)))
        held.extend([array, pointer, *slots.values()])
        return ctypes.cast(pointer, ctypes.c_void_p).value
    release = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p)(lambda _: events.append("release") or 0)
    string = ctypes.create_unicode_buffer("SAFE")
    def read(element, identifier, ignore_defaults, pointer):
        assert ignore_defaults == 1
        ctypes.memset(pointer, 0, 24)
        if identifier == 30005:
            events.append("name-read")
            ctypes.c_uint16.from_address(pointer).value = 13 if mode == "unsupported" else 8
            ctypes.c_uint64.from_address(pointer + 8).value = 0 if mode == "empty" else ctypes.addressof(string)
            return -2147467259 if mode == "read-failed" else 0
        numeric = identifier in {30003, 30020, 30002}
        ctypes.c_uint16.from_address(pointer).value = 3 if numeric else 11
        if numeric:
            child = element == child_element
            value = {30003: 50032 if child else 50033, 30020: 0 if child else 100,
                     30002: 99 if child and mode == "foreign-child" else 42}[identifier]
            ctypes.c_int32.from_address(pointer + 8).value = value
        else:
            ctypes.c_int16.from_address(pointer + 8).value = 0
        return 0
    reader = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_void_p)(read)
    root_element, child_element = table({2: release, 11: reader}), table({2: release, 11: reader})
    def check(_, variant, output):
        is_name = variant.vt in {8, 13}
        output.contents.value = 7 if is_name and mode == "check-failed" else 1 if variant.vt == 13 else 0
        return -2147467259 if is_name and mode == "check-failed" else 0
    check_callback = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, Borrowed, ctypes.POINTER(ctypes.c_int32))(check)
    from_handle = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
        lambda _a, _h, output: setattr(output.contents, "value", root_element) or 0)
    first = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
        lambda _w, parent, output: setattr(output.contents, "value", child_element if parent == root_element else None) or 0)
    sibling = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
        lambda _w, _n, output: setattr(output.contents, "value", None) or 0)
    walker = table({2: release, 4: first, 6: sibling})
    get_walker = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
        lambda _a, output: setattr(output.contents, "value", walker) or 0)
    automation = table({2: release, 6: from_handle, 16: get_walker, 53: check_callback})
    def create(_a, _b, _c, _d, output):
        ctypes.cast(output, ctypes.POINTER(ctypes.c_void_p)).contents.value = automation
        return 0
    def clear(pointer):
        address = ctypes.cast(pointer, ctypes.c_void_p).value
        tag = ctypes.c_uint16.from_address(address).value
        events.append(("clear", tag))
        ctypes.c_uint16.from_address(address).value = 0
        return -2147467259 if tag == 8 and mode == "clear-failed" else 0
    def length(pointer):
        events.append("length")
        return 0 if not pointer else 513 if mode == "oversize" else 4
    ole = SimpleNamespace(CoInitializeEx=Call(lambda *_: 0), CoUninitialize=Call(lambda: events.append("uninitialize")),
                          CoCreateInstance=Call(create))
    auto = SimpleNamespace(VariantClear=Call(clear), SysStringLen=Call(length))
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, **_: ole if name == "ole32" else auto, raising=False)
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, raising=False)
    if mode == "oversize":
        monkeypatch.setattr(ctypes, "wstring_at", lambda *_: pytest.fail("Oversized BSTR dereferenced"))
    child_mode = mode in {"unbound-child", "foreign-child", "changed-child"}
    result = p.root_uia(100, private_diagnostic=True, private_root_text=not child_mode,
        private_owner_pid=43 if mode in {"unbound-root", "unbound-child"} else 42,
        scan_descendants=child_mode, deadline=p.time.monotonic() + 12,
        private_binding_check=lambda: mode not in {"changed-root", "changed-child"})
    assert set(result["variant_facts"]) == set(p.PROPERTIES)
    assert events[-1] == "uninitialize"
    if mode in {"unbound-root", "unbound-child", "foreign-child", "changed-root", "changed-child"}:
        assert "name-read" not in events
        answer = result["descendant_witness"]["private_name"] if child_mode else result["private_name"]
        assert answer["state"] == "not_read"
    else:
        answer = result["private_name"]
        assert answer["clear_hresult"] is not None
        if mode in {"name", "empty"}:
            assert answer["state"] == "measured" and answer["text"] == ("" if mode == "empty" else "SAFE")
        elif mode == "unsupported":
            assert p.canonical_unsupported_name(answer) and "text" not in answer and "error" not in answer
            assert "length" not in events
        else:
            assert answer["state"] == "unavailable" and "text" not in answer
        if mode == "check-failed":
            assert answer["check_hresult"] == -2147467259 and answer["check_bool"] == 7
        if mode == "oversize":
            assert answer["bstr_units"] == 513


def complete_capture(native):
    value, checks = capture(), {}
    d.targeted_native_capture(value, checks, d.time.monotonic() + 12)
    value.update(source_before=True, source_after=True, infrastructure_checks=d.safe_check_states(checks))
    return value


def validate(value):
    return d.validate_targeted_observation({"schema": d.TARGETED_OBSERVATION_SCHEMA,
                                           "source": SOURCE, "capture": value}, SOURCE)


@pytest.mark.parametrize("changed", ["pid", "class", "image", "birth"])
def test_changed_identity_before_text_never_reads_performance_title_or_uia(native, monkeypatch, changed):
    original_signer = p.microsoft_trust
    def signer(path):
        if path == native.paths[11]:
            if changed == "pid":
                native.rows[110] = (12, "#32770")
            elif changed == "class":
                native.rows[110] = (11, "SyntheticPrivateWindow")
            elif changed == "image":
                native.paths[11] = r"C:\Synthetic\Substituted.exe"
            else:
                monkeypatch.setattr(d, "observed_process", lambda pid, deadline: {
                    **native.process(pid), "created": 101.0 if pid == 11 else native.process(pid)["created"]})
        return original_signer(path)
    monkeypatch.setattr(p, "microsoft_trust", signer)
    native.api.GetWindowTextW.action = lambda *_: pytest.fail("Substituted window Title read")
    value = capture()
    d.targeted_native_capture(value, {}, d.time.monotonic() + 12)
    assert value["roots"]["performance"]["state"] == "incomplete"
    assert not value["collection_complete"] and value["desktop_closed"]
    assert not any(event[0] == "uia" and event[1] == 110 for event in native.events)


def test_controller_retains_sanitized_owned_worker_failure(tmp_path, monkeypatch):
    for name in ("check_python", "check_locks"):
        monkeypatch.setattr(d.cloud_dev, name, lambda: None)
    monkeypatch.setattr(d, "selfcheck_source", lambda _: None)
    monkeypatch.setattr(d, "observation_command", lambda *_, **__: ("synthetic",))
    failure = d.HistoricalChildFailure(next(iter(d.CHILD_CODES)), {
        "role": "observation", "worker_ready": True, "direct_worker": True, "exit_code": 1,
        "timed_out": False, "worker_reaped": True, "stdout_bytes": 42, "stderr_bytes": 1,
        "raw_secret": "not retained"})
    monkeypatch.setattr(d, "run_json", lambda *_, **__: (_ for _ in ()).throw(failure))
    result = d.targeted_window_diagnostic(SOURCE, str(tmp_path / "private"))
    assert result["failure"] == failure.receipt and not result["collection_complete"]
    assert "raw_secret" not in result["failure"]["child_process"]
    assert result["failure"]["child_process"]["worker_reaped"]


@pytest.mark.parametrize("key", ["roots", "source_before", "source_after", "desktop_closed", "selection_stable",
                                 "desktop_stable", "selection_counts", "selection_readback_counts", "infrastructure_checks"])
def test_complete_capture_requires_every_positive_proof(native, key):
    value = complete_capture(native)
    value.pop(key)
    with pytest.raises(d.ObserverPrimitiveFailure):
        validate(value)


def test_empty_complete_capture_is_rejected():
    value = capture()
    value.update(collection_complete=True, target_state="captured")
    with pytest.raises(d.ObserverPrimitiveFailure):
        validate(value)


@pytest.mark.parametrize("kind", ["variant_hresult", "variant_bool", "variant_tag", "variant_value", "variant_semantic",
                                  "parent_extra", "parent_lineage", "parent_pid", "name_extra", "name_hresult",
                                  "title_extra", "binding_pid", "identity_bool", "child_condition", "child_errors"])
def test_parent_rejects_malformed_nested_private_evidence(native, kind):
    value = complete_capture(native)
    performance = value["roots"]["performance"]
    fact = performance["metadata"]["uia"]["variant_facts"]["enabled"]
    name = performance["metadata"]["uia"]["private_name"]
    child = value["roots"]["desktop"]["metadata"]["uia"]["descendant_witness"]
    mutations = {
        "variant_hresult": lambda: fact.update(read_hresult="0"),
        "variant_bool": lambda: fact.update(check_bool=True),
        "variant_tag": lambda: fact.update(variant_tag=65536),
        "variant_value": lambda: fact.update(typed_value="True"),
        "variant_semantic": lambda: fact.update(semantic="arbitrary"),
        "parent_extra": lambda: performance["parent"].update(command_line="unapproved"),
        "parent_lineage": lambda: performance["parent"].update(stable=False),
        "parent_pid": lambda: performance["parent"].update(pid=True),
        "name_extra": lambda: name.update(value_pattern="unapproved"),
        "name_hresult": lambda: name.update(check_hresult=-1),
        "title_extra": lambda: performance["private_title"].update(arbitrary="unapproved"),
        "binding_pid": lambda: performance["binding"].update(pid=True),
        "identity_bool": lambda: performance.update(identity_stable=1),
        "child_condition": lambda: child["conditions"].update(nonmodal=True),
        "child_errors": lambda: child["property_errors"].update(arbitrary={}),
    }
    mutations[kind]()
    with pytest.raises((d.ObserverPrimitiveFailure, p.PassivePredicateFailure)):
        validate(value)


def test_partial_missing_target_and_cleanup_failures_remain_inspectable(native):
    del native.rows[110]
    value = capture()
    d.targeted_native_capture(value, {}, d.time.monotonic() + 12)
    assert validate(value)["target_state"] == "not_reproduced"
    value["desktop_closed"] = False
    value["failure"] = d.targeted_error(d.ObserverPrimitiveFailure("snapshot.desktop.close"))
    assert validate(value)["failure"] and not value["collection_complete"]


@pytest.mark.parametrize("mutation", [None, "s_false", "fake_empty", "bad_bool"])
def test_targeted_unknown_name_is_telemetry_with_exact_native_witness(native, mutation):
    value = complete_capture(native)
    name = {"state": "unsupported", "variant_tag": 13, "read_hresult": 0,
            "check_hresult": 0, "check_bool": 1, "clear_hresult": 0, "bstr_units": None}
    value["roots"]["performance"]["metadata"]["uia"]["private_name"] = name
    if mutation == "s_false":
        name["clear_hresult"] = 1
    elif mutation == "fake_empty":
        name["text"] = ""
    elif mutation == "bad_bool":
        name["check_bool"] = True
    if mutation:
        with pytest.raises((d.ObserverPrimitiveFailure, p.PassivePredicateFailure)):
            validate(value)
    else:
        result = validate(value)
        assert not result["guard_qualified"] and not result["product_executed"]
