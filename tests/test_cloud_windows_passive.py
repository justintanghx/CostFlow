"""Synthetic passive infrastructure contracts; no desktop data or native qualification."""
import copy
import ctypes
import hashlib
from types import SimpleNamespace

import pytest

from scripts import cloud_windows_historical_diagnostic as d
from scripts import cloud_windows_passive as p


@pytest.mark.parametrize("mode", ["typed", "unsupported", "wrong-tag", "invalid-bool", "read-failed", "check-failed", "clear-failed", "s-false", "init-failed", "scan"])
def test_diagnostic_variant_facts_survive_cleanup_and_canonical_check(monkeypatch, mode):
    held, events = [], []

    class Borrowed(ctypes.Structure):
        _fields_ = [("vt", ctypes.c_uint16), ("reserved", ctypes.c_uint16 * 3),
                    ("payload", ctypes.c_uint64 * (2 if ctypes.sizeof(ctypes.c_void_p) == 8 else 1))]

    def table(functions):
        array = (ctypes.c_void_p * 54)()
        for slot, function in functions.items():
            array[slot] = ctypes.cast(function, ctypes.c_void_p)
        pointer = ctypes.pointer(ctypes.cast(array, ctypes.POINTER(ctypes.c_void_p)))
        held.extend([array, pointer, *functions.values()])
        return ctypes.cast(pointer, ctypes.c_void_p).value

    release = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p)(lambda _: events.append("release") or 0)

    def read(_element, identifier, ignore_default, pointer):
        assert ignore_default == 1
        events.append("read")
        ctypes.memset(pointer, 0, ctypes.sizeof(Borrowed))
        numeric = identifier in (30003, 30020, 30002)
        special = identifier == 30174
        tag = 13 if special and mode == "unsupported" else 8 if special and mode == "wrong-tag" else 3 if numeric else 11
        ctypes.c_uint16.from_address(pointer).value = tag
        if numeric:
            ctypes.c_int32.from_address(pointer + 8).value = {30003: 50033, 30020: 100, 30002: 42}[identifier]
        elif tag == 11:
            ctypes.c_int16.from_address(pointer + 8).value = 1 if special and mode == "invalid-bool" else 0
        return -2147467259 if special and mode == "read-failed" else 0

    def check(_automation, borrowed, output):
        assert ctypes.sizeof(borrowed) == 24 and ctypes.alignment(borrowed) == 8
        assert not isinstance(borrowed, ctypes._Pointer)
        events.append("check")
        output.contents.value = 1 if borrowed.vt == 13 else 0
        return -2147467259 if mode == "check-failed" else 0

    read_callback = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_void_p)(read)
    element = table({2: release, 11: read_callback})
    from_handle = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p))(lambda _a, _b, output: setattr(output.contents, "value", element) or 0)
    check_callback = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, Borrowed, ctypes.POINTER(ctypes.c_int32))(check)
    child = table({2: release, 11: read_callback})
    def first(_walker, parent, output):
        output.contents.value = child if parent == element else None
        return 0
    first_callback = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p))(first)
    sibling_callback = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p))(lambda _w, _n, output: setattr(output.contents, "value", None) or 0)
    walker = table({2: release, 4: first_callback, 6: sibling_callback})
    get_walker = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
        lambda _a, output: setattr(output.contents, "value", walker) or 0)
    automation = table({2: release, 6: from_handle, 16: get_walker, 53: check_callback})

    def clear(pointer):
        events.append("clear")
        ctypes.memset(pointer, 0, ctypes.sizeof(Borrowed))
        return -2147467259 if mode == "clear-failed" else 0

    ole = SimpleNamespace(CoInitializeEx=Function(lambda *_: -2147467259 if mode == "init-failed" else 1 if mode == "s-false" else 0),
        CoUninitialize=Function(lambda: events.append("uninitialize")),
        CoCreateInstance=Function(lambda _a, _b, _c, _d, output: setattr(output._obj, "value", automation) or 0))
    auto = SimpleNamespace(VariantClear=Function(clear))
    monkeypatch.setattr(p.ctypes, "WinDLL", lambda name, **kw: auto if name == "oleaut32" else ole, raising=False)
    monkeypatch.setattr(p.ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, raising=False)
    result = p.root_uia(100, diagnostic_details=True, scan_descendants=mode == "scan", deadline=float("inf"))
    if mode == "init-failed":
        assert result["variant_facts"] == {} and events == []
        assert result["error"]["predicate"] == "passive.uia.initialize"
        return
    facts = result["variant_facts"]["is_dialog"]
    assert facts["variant_tag"] == (13 if mode == "unsupported" else 8 if mode == "wrong-tag" else 11)
    assert facts["read_hresult"] == (-2147467259 if mode == "read-failed" else 0)
    assert facts["clear_hresult"] == (-2147467259 if mode == "clear-failed" else 0)
    assert facts["semantic"] == {"unsupported": "unsupported", "wrong-tag": "wrong-type", "invalid-bool": "wrong-type",
        "read-failed": "read-failed", "check-failed": "check-failed"}.get(mode, "typed")
    if mode == "unsupported":
        assert facts["check_hresult"] == 0 and facts["check_bool"] == 1 and facts["not_supported"] is True
    if mode == "check-failed":
        assert facts["check_hresult"] == -2147467259 and facts["not_supported"] is None
    if mode == "invalid-bool":
        assert facts["bool_valid"] is False and facts["typed_value"] is None
    assert p.no_dialog(result) is (mode in {"typed", "s-false", "scan"})
    if mode == "scan":
        p.validate_descendant_scan(result["descendant_scan"])
        assert result["descendant_scan"]["nodes"] == 1 and events.count("release") == 4
    assert events.count("clear") == len(p.PROPERTIES) * (2 if mode == "scan" else 1)
    assert events[-3:] == ["release", "release", "uninitialize"]
    assert result["variant_facts"]["pid"]["typed_value"] is None


def fixture():
    s = {"session_id": 2, "active": True, "desktop": "WinSta0/Default", "windows": {},
         "processes": {}, "security": {name: [] for name in d.SECURITY_PROCESSES},
         "passive": {"context": {"shell_hwnd": 100, "console_hwnd": 500,
                                 "windows_directory": "C:\\Windows", "program_files": "C:\\Program Files"},
                     "windows": {}, "signers": {}}}
    folder = "C:\\Program Files\\WindowsApps\\Microsoft.WindowsTerminal_1.2.3.0_x64__8wekyb3d8bbwe"
    for pid, path in ((10, "C:\\Windows\\Explorer.EXE"), (20, folder + "\\WindowsTerminal.exe"),
                      (30, folder + "\\OpenConsole.exe")):
        s["processes"][str(pid)] = {"pid": pid, "created": 100.0 + pid, "path": path,
                                   "sha256": "a" * 64, "session_id": 2}
        s["passive"]["signers"][str(pid)] = {"trusted": True, "microsoft_leaf": True,
            "leaf_sha256": "b" * 64, "state_closed": True, "policy": "cache-only-no-revocation", "status": "0x00000000"}
    for hwnd, pid, name in ((100, 10, "Progman"), (200, 10, "Shell_TrayWnd"),
                            (300, 10, "DummyDWMListenerWindow"), (350, 10, "EdgeUiInputTopWndClass"),
                            (400, 20, "CASCADIA_HOSTING_WINDOW_CLASS"), (500, 30, "PseudoConsoleWindow")):
        s["windows"][str(hwnd)] = {"hwnd": hwnd, "tid": hwnd + 1, "pid": pid, "visible": True,
            "owner_hwnd": 400 if hwnd == 500 else 0, "class_sha256": hashlib.sha256(name.encode()).hexdigest()}
        uia = {"root_only": True, "property_errors": {}, **{key: None for key in p.PROPERTIES}}
        uia.update(control_type_id=50032 if hwnd == 400 else 50033, native_hwnd=hwnd, pid=pid,
                   enabled=True, offscreen=hwnd == 300, is_dialog=False, window_pattern=False,
                   is_modal=None, keyboard_focus=False)
        uia["property_errors"]["is_modal"] = {"kind": "NativeFailure", "hresult": "0x00000000",
            "predicate": "passive.uia.is_modal.unsupported"}
        if hwnd == 400:
            uia.update(window_pattern=True, is_modal=False)
            uia["property_errors"] = {}
        if hwnd in (100, 200, 400):
            uia["descendant_scan"] = {"view": "raw", "complete": True, "nodes": 0, "depth": 0,
                                      "sha256": "e" * 64, "warning": False}
        s["passive"]["windows"][str(hwnd)] = {"class": name, "parent_hwnd": 400 if hwnd == 500 else 0,
            "root_owner_hwnd": 400 if hwnd == 500 else hwnd, "rect": [0, 0, 0, 0] if hwnd in (300, 350, 500) else [0, 0, 100, 100],
            "cloaked": 1 if hwnd in (300, 350) else 0, "dpi_awareness": 0, "geometry_errors": {}, "screen_intersects": hwnd not in (300, 350, 500),
            "foreground": hwnd == 400, "uia": uia}
    for hwnd in (310, 320, 330, 340):
        s["windows"][str(hwnd)] = {**s["windows"]["300"], "hwnd": hwnd, "tid": hwnd + 1}
        s["passive"]["windows"][str(hwnd)] = copy.deepcopy(s["passive"]["windows"]["300"])
        s["passive"]["windows"][str(hwnd)]["root_owner_hwnd"] = hwnd
        s["passive"]["windows"][str(hwnd)]["uia"]["native_hwnd"] = hwnd
    return s


def scoped_fixture():
    s = fixture()
    for hwnd in (100, 200, 400):
        uia = s["passive"]["windows"][str(hwnd)]["uia"]
        uia["body"] = {"schema": "costflow.private_uia_body.v1", "complete": True,
                       "input_policy": "no-global-input", "warning_text": False, "rows": []}
        uia["descendant_scan"].update(input_policy="no-global-input", sha256=hashlib.sha256(b"[]").hexdigest())
    return s


@pytest.mark.parametrize("hwnd,role", [(100, "desktop"), (200, "taskbar"), (300, "passive-explorer-helper"),
    (350, "passive-explorer-helper"), (400, "preexisting-runner-terminal"), (500, "preexisting-empty-pseudoconsole")])
def test_exact_preexisting_native_roles_without_process_wide_permission(hwnd, role):
    s = fixture()
    p.validate_evidence(s["passive"], s["windows"], s["processes"])
    assert p.background_role(s, s, s["windows"][str(hwnd)]) == role


@pytest.mark.parametrize("hwnd", [100, 400])
@pytest.mark.parametrize("baseline_kind,current_kind", [
    ("missing", "missing"), ("empty", "empty"), ("missing", "empty"), ("empty", "missing"),
])
def test_absent_signer_evidence_is_not_misreported_as_changed_or_accepted(hwnd, baseline_kind, current_kind):
    before = fixture()
    now = copy.deepcopy(before)
    key = str(before["windows"][str(hwnd)]["pid"])
    for snapshot, kind in ((before, baseline_kind), (now, current_kind)):
        if kind == "missing":
            del snapshot["passive"]["signers"][key]
        else:
            snapshot["passive"]["signers"][key] = {}
    classification = {}
    assert p.background_role(now, before, now["windows"][str(hwnd)], classification) is None
    assert classification["predicate"] == "passive.role.contract03.p02"


@pytest.mark.parametrize("missing_side", ["baseline", "current"])
def test_one_sided_signer_evidence_still_reports_a_changed_witness(missing_side):
    before = fixture()
    now = copy.deepcopy(before)
    del (before if missing_side == "baseline" else now)["passive"]["signers"]["10"]
    classification = {}
    assert p.background_role(now, before, now["windows"]["100"], classification) is None
    assert classification["predicate"] == "passive.role.contract03.p01"


def test_unknown_dialog_with_missing_signers_still_blocks_before_product_scope():
    before = fixture()
    before["windows"]["100"]["class_sha256"] = hashlib.sha256(b"#32770").hexdigest()
    before["passive"]["windows"]["100"]["class"] = "other"
    before["passive"]["windows"]["100"]["uia"].update(is_dialog=True, window_pattern=True, is_modal=False)
    del before["passive"]["signers"]["10"]
    now = copy.deepcopy(before)
    checks = {}
    with pytest.raises(d.InfrastructureFailure) as caught:
        d.guard_window_scope(now, before, "silent-install", {}, d.Path("synthetic/CostFlow.exe"), "0" * 64, checks)
    assert caught.value.receipt["infrastructure_code"] == "guard.new_owner"
    assert caught.value.receipt["observer_primitive"] == "passive.role.contract03.p02"
    assert caught.value.receipt["conditions"]["owner_tracked"] is False


@pytest.mark.parametrize("hwnd", [100, 200, 300, 350, 400, 500])
@pytest.mark.parametrize("change", ["new", "birth", "path", "hash", "session", "class", "tid", "owner", "trust", "leaf"])
def test_unknown_new_or_reused_identity_never_inherits_baseline_permission(hwnd, change):
    before = fixture()
    now = copy.deepcopy(before)
    key = str(hwnd)
    process = now["processes"][str(now["windows"][key]["pid"])]
    if change == "new":
        del before["windows"][key]
    elif change in {"birth", "path", "hash", "session"}:
        field = {"birth": "created", "hash": "sha256", "session": "session_id"}.get(change, change)
        process[field] = process[field] + 1 if isinstance(process[field], (int, float)) else process[field] + "x"
    elif change == "class":
        now["passive"]["windows"][key]["class"] = "other"
    elif change in {"tid", "owner"}:
        now["windows"][key]["tid" if change == "tid" else "owner_hwnd"] += 1
    else:
        now["passive"]["signers"][str(process["pid"])]["trusted" if change == "trust" else "leaf_sha256"] = False
    assert p.background_role(now, before, now["windows"][key]) is None


@pytest.mark.parametrize("hwnd", [100, 200, 300, 350, 400])
@pytest.mark.parametrize("change", ["dialog", "modal", "contradictory-modal", "unknown-dialog", "unknown-pattern", "uia-owner"])
def test_real_dialog_modal_or_unknown_safety_remains_blocked(hwnd, change):
    before = fixture()
    now = copy.deepcopy(before)
    uia = now["passive"]["windows"][str(hwnd)]["uia"]
    if change == "dialog":
        uia["is_dialog"] = True
    elif change == "modal":
        uia.update(window_pattern=True, is_modal=True)
    elif change == "contradictory-modal":
        uia["is_modal"] = True
    elif change == "unknown-dialog":
        uia["is_dialog"] = None
    elif change == "unknown-pattern":
        uia["window_pattern"] = None
    else:
        uia["pid"] += 1
    assert p.background_role(now, before, now["windows"][str(hwnd)]) is None


@pytest.mark.parametrize("hwnd", [300, 350])
@pytest.mark.parametrize("change", ["onscreen", "focused", "foreground", "unknown-offscreen"])
def test_explorer_helper_needs_native_nonpresentation_and_passive_safety(hwnd, change):
    s = fixture()
    m = s["passive"]["windows"][str(hwnd)]
    if change == "onscreen":
        m.update(rect=[0, 0, 100, 100], screen_intersects=True)
    elif change == "focused":
        m["uia"]["keyboard_focus"] = True
    elif change == "foreground":
        m["foreground"] = True
    else:
        m["uia"]["offscreen"] = None
        m["uia"]["property_errors"]["offscreen"] = {"kind": "NativeFailure", "hresult": "0x00000000",
            "predicate": "passive.uia.offscreen.unsupported"}
    expected = "passive-explorer-helper" if change == "unknown-offscreen" or hwnd == 350 and change == "onscreen" else None
    assert p.background_role(s, s, s["windows"][str(hwnd)]) == expected


@pytest.mark.parametrize("change", ["console-witness", "package", "root", "present", "dialog", "uia-owner"])
def test_pseudoconsole_changes_never_inherit_exact_baseline_permission(change):
    before = fixture()
    s = copy.deepcopy(before)
    m = s["passive"]["windows"]["500"]
    if change == "console-witness":
        s["passive"]["context"]["console_hwnd"] = 0
    elif change == "package":
        s["processes"]["30"]["path"] = s["processes"]["30"]["path"].replace("1.2.3.0", "1.2.4.0")
    elif change == "root":
        m["root_owner_hwnd"] = 100
    elif change == "present":
        m.update(rect=[0, 0, 100, 100], screen_intersects=True)
    elif change == "uia-owner":
        m["uia"]["pid"] = 99
    else:
        m["uia"] = copy.deepcopy(s["passive"]["windows"]["400"]["uia"])
        m["uia"].update(native_hwnd=500, pid=30, is_dialog=True)
    assert p.background_role(s, before, s["windows"]["500"]) is None


def test_dpi_virtualization_does_not_authorize_off_monitor_exception():
    metadata = {"rect": [10, 10, 20, 20], "screen_intersects": False, "cloaked": 0, "dpi_awareness": 0}
    assert not p.nonpresent(metadata)
    metadata["dpi_awareness"] = 2
    assert p.nonpresent(metadata)


@pytest.mark.parametrize("field", ["title", "value", "password", "children", "raw_command"])
def test_passive_receipt_cannot_add_unbounded_sensitive_fields(field):
    s = fixture()
    s["passive"]["windows"]["350"]["uia"][field] = "synthetic-sensitive"
    with pytest.raises(RuntimeError, match="Fixed root"):
        p.validate_evidence(s["passive"], s["windows"], s["processes"])


def test_both_guard_paths_skip_exact_background_and_inspect_only_owned_product(tmp_path, monkeypatch):
    baseline = scoped_fixture()
    current = copy.deepcopy(baseline)
    image = tmp_path / "CostFlow.exe"
    current["processes"]["40"] = {"pid": 40, "created": 140.0, "path": str(image),
                                   "sha256": "c" * 64, "session_id": 2}
    current["windows"]["600"] = {"hwnd": 600, "tid": 601, "pid": 40, "visible": True,
        "owner_hwnd": 0, "class_sha256": "d" * 64}
    current["passive"]["windows"]["600"] = {"uia": {"root_only": True, "property_errors": {},
        "pid": 40, "native_hwnd": 600, "is_dialog": False, "window_pattern": True, "is_modal": False}}
    selected = d.guard_window_scope(current, baseline, "login-visibility", {40: (140.0, image)}, image, "c" * 64, {})
    seen = []
    monkeypatch.setattr(d, "window_kind", lambda hwnd, checks: seen.append(hwnd) or "login-candidate")
    d.guard_owned_window_kinds(current, selected, {40: 600}, {})
    assert selected == {600} and seen == [600]
    assert d.guard_window_scope(baseline, baseline, "silent-install", {}, image, "c" * 64, {}) == set()


def test_visible_security_window_cannot_inherit_infrastructure_exception(tmp_path):
    s = fixture()
    s["security"]["smartscreen.exe"] = [10]
    with pytest.raises(d.InfrastructureFailure, match="guard.security"):
        d.guard_window_scope(s, s, "silent-install", {}, tmp_path / "CostFlow.exe", "c" * 64, {})


@pytest.mark.parametrize("flag", ["is_dialog", "is_modal"])
def test_observed_product_prompt_still_blocks_after_exact_image_ownership(tmp_path, flag):
    before = scoped_fixture()
    now = copy.deepcopy(before)
    image = tmp_path / "CostFlow.exe"
    now["processes"]["40"] = {"pid": 40, "created": 140.0, "path": str(image),
                               "sha256": "c" * 64, "session_id": 2}
    now["windows"]["600"] = {"hwnd": 600, "tid": 601, "pid": 40, "visible": True,
                             "owner_hwnd": 0, "class_sha256": "d" * 64}
    now["passive"]["windows"]["600"] = {"uia": {flag: True}}
    with pytest.raises(d.InfrastructureFailure, match="guard.passive"):
        d.guard_window_scope(now, before, "login-visibility", {40: (140.0, image)}, image, "c" * 64, {})


class Function:
    def __init__(self, callback):
        self.callback = callback

    def __call__(self, *args):
        return self.callback(*args)


@pytest.mark.parametrize("mode", ["normal", "cloaking-unavailable", "rectangle-unavailable", "partial-monitor", "dpi-unknown"])
def test_native_geometry_retains_unknowns_and_bounded_negative_monitor_coordinates(monkeypatch, mode):
    def rectangle(_hwnd, output):
        r = output._obj
        r.left, r.top, r.right, r.bottom = -150, -10, -100, 10
        return mode != "rectangle-unavailable"

    def cloak(_hwnd, identifier, output, size):
        assert identifier == 14 and size == 4
        output._obj.value = 0
        return -2147024809 if mode == "cloaking-unavailable" else 0

    def monitors(_dc, _clip, callback, data):
        rect_type = callback._argtypes_[2]._type_
        bounds = rect_type(-200, -100, 0, 100)
        callback(None, None, ctypes.pointer(bounds), data)
        return mode != "partial-monitor"

    api = SimpleNamespace(GetWindowRect=Function(rectangle), GetForegroundWindow=Function(lambda: 100),
        GetThreadDpiAwarenessContext=Function(lambda: 9),
        GetAwarenessFromDpiAwarenessContext=Function(lambda _: -1 if mode == "dpi-unknown" else 0),
        EnumDisplayMonitors=Function(monitors))
    dwm = SimpleNamespace(DwmGetWindowAttribute=Function(cloak))
    monkeypatch.setattr(p.ctypes, "WinDLL", lambda name, **kw: dwm if name == "dwmapi" else api, raising=False)
    monkeypatch.setattr(p.ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, raising=False)
    result = p.geometry(100)
    assert result["foreground"] is True
    assert result["screen_intersects"] is (None if mode in {"rectangle-unavailable", "partial-monitor"} else True)
    assert result["cloaked"] is (None if mode == "cloaking-unavailable" else 0)
    assert result["dpi_awareness"] is (None if mode == "dpi-unknown" else 0)
    s = fixture()
    s["passive"]["windows"]["100"].update(result)
    p.validate_evidence(s["passive"], s["windows"], s["processes"])


@pytest.mark.parametrize("mode", ["normal", "non-microsoft", "leaf-unavailable", "untrusted"])
def test_actual_provider_leaf_is_read_before_state_close_and_only_signer_zero(monkeypatch, mode):
    events, held = [], []

    def verify(_hwnd, _guid, pointer):
        data = pointer._obj
        assert data.ui == 2 and data.flags == 0x1010
        if data.action == 1:
            events.append("verify")
            data.state = 123
            return 1 if mode == "untrusted" else 0
        events.append("close")
        return 0

    def signer(provider, index, counter, counter_index):
        assert provider == 456 and index == counter == counter_index == 0
        return 789

    def certificate(_signer, index):
        events.append("leaf")
        assert index == 0
        if mode == "leaf-unavailable":
            return None
        provider_type = win.WTHelperGetProvCertFromChain.restype._type_
        cert_type = dict(provider_type._fields_)["cert"]._type_
        encoded = ctypes.create_string_buffer(b"synthetic-public-certificate")
        cert = cert_type(1, ctypes.cast(encoded, ctypes.c_void_p), len(encoded) - 1, None, None)
        provider = provider_type()
        provider.size, provider.cert = ctypes.sizeof(provider_type), ctypes.pointer(cert)
        held.extend([encoded, cert, provider])
        return ctypes.pointer(provider)

    def name(_cert, kind, flags, oid, text, limit):
        events.append("organization")
        assert kind == 3 and flags == 0 and ctypes.string_at(oid) == b"2.5.4.10" and limit == 256
        text.value = "Other Organization" if mode == "non-microsoft" else "Microsoft Corporation"
        return len(text.value) + 1

    win = SimpleNamespace(WinVerifyTrust=Function(verify), WTHelperProvDataFromStateData=Function(lambda _: 456),
        WTHelperGetProvSignerFromChain=Function(signer), WTHelperGetProvCertFromChain=Function(certificate))
    crypto = SimpleNamespace(CertGetNameStringW=Function(name))
    monkeypatch.setattr(p.ctypes, "WinDLL", lambda name, **kw: crypto if name == "crypt32.dll" else win, raising=False)
    if mode == "leaf-unavailable":
        with pytest.raises(RuntimeError, match="leaf unavailable"):
            p.microsoft_trust("C:\\Windows\\synthetic.exe")
    else:
        result = p.microsoft_trust("C:\\Windows\\synthetic.exe")
        assert result["microsoft_leaf"] is (mode == "normal")
        assert result["state_closed"] is True
    assert events[0] == "verify" and events[-1] == "close"
    if mode in {"normal", "non-microsoft"}:
        assert events == ["verify", "leaf", "organization", "close"]


@pytest.mark.parametrize("mode", ["normal", "unsupported-dialog", "invalid-bool", "read-error", "s-false", "native-zero", "vt-unknown"])
def test_root_com_never_defaults_unsupported_properties_or_reads_values(monkeypatch, mode):
    held, events = [], []

    def table(functions):
        array = (ctypes.c_void_p * 12)()
        for slot, function in functions.items():
            array[slot] = ctypes.cast(function, ctypes.c_void_p)
        pointer = ctypes.pointer(ctypes.cast(array, ctypes.POINTER(ctypes.c_void_p)))
        held.extend([array, pointer, *functions.values()])
        return ctypes.cast(pointer, ctypes.c_void_p).value

    release = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p)(lambda _: events.append("release") or 0)

    def property_read(_element, identifier, ignore_default, variant):
        assert ignore_default == 1 and identifier in {item[0] for item in p.PROPERTIES.values()}
        events.append(identifier)
        ctypes.memset(variant, 0, 24)
        if mode == "read-error" and identifier == 30174:
            return -2147467259
        if mode in {"unsupported-dialog", "vt-unknown"} and identifier == 30174:
            if mode == "vt-unknown":
                ctypes.c_uint16.from_address(variant).value = 13  # VT_UNKNOWN reserved unsupported value.
            return 0  # VT_EMPTY, never the default false.
        numeric = identifier in (30003, 30020, 30002)
        ctypes.c_uint16.from_address(variant).value = 3 if numeric else 11
        if numeric:
            ctypes.c_int32.from_address(variant + 8).value = {30003: 50033, 30020: 0 if mode == "native-zero" else 100, 30002: 10}[identifier]
        else:
            ctypes.c_int16.from_address(variant + 8).value = 1 if mode == "invalid-bool" and identifier == 30174 else 0
        return 0

    read = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_void_p)(property_read)
    element = table({2: release, 11: read})
    from_handle = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p))(lambda _a, hwnd, output: setattr(output.contents, "value", element) or 0)
    automation = table({2: release, 6: from_handle})
    ole = SimpleNamespace(CoInitializeEx=Function(lambda _a, _b: 1 if mode == "s-false" else 0),
        CoUninitialize=Function(lambda: events.append("uninitialize")),
        CoCreateInstance=Function(lambda _a, _b, _c, _d, output: setattr(output._obj, "value", automation) or 0))
    auto = SimpleNamespace(VariantClear=Function(lambda _v: 0))
    monkeypatch.setattr(p.ctypes, "WinDLL", lambda name, **kw: auto if name == "oleaut32" else ole, raising=False)
    monkeypatch.setattr(p.ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, raising=False)
    result = p.root_uia(100)
    success = mode in {"normal", "s-false", "native-zero"}
    assert result["is_dialog"] is (False if success else None)
    assert p.no_dialog(result) is success
    if mode == "native-zero":
        s = fixture()
        s["passive"]["windows"]["100"]["uia"] = result
        assert result["native_hwnd"] == 0
        p.validate_evidence(s["passive"], s["windows"], s["processes"])
        assert p.background_role(s, s, s["windows"]["100"]) is None
    if mode == "vt-unknown":
        assert result["property_errors"]["is_dialog"]["predicate"] == "passive.uia.is_dialog.variant_type"
    assert events.count("release") == 2 and events[-1] == "uninitialize"


def test_early_uia_failure_preserves_schema_valid_unknown_and_geometry(monkeypatch):
    api = SimpleNamespace(GetClassNameW=Function(lambda _h, text, _n: setattr(text, "value", "Progman") or 7),
        GetAncestor=Function(lambda _h, _f: 100), GetParent=Function(lambda _h: 0))
    monkeypatch.setattr(p.ctypes, "WinDLL", lambda *a, **kw: api, raising=False)
    measured = {k: v for k, v in fixture()["passive"]["windows"]["100"].items()
                if k not in {"class", "parent_hwnd", "root_owner_hwnd", "uia"}}
    monkeypatch.setattr(p, "geometry", lambda _: measured)
    monkeypatch.setattr(p, "root_uia", lambda _, **kw: (_ for _ in ()).throw(OSError("synthetic-sensitive")))
    s = fixture()
    s["passive"]["windows"]["100"] = p.native_window(100)
    p.validate_evidence(s["passive"], s["windows"], s["processes"])
    assert s["passive"]["windows"]["100"]["rect"] == measured["rect"]
    assert not p.no_dialog(s["passive"]["windows"]["100"]["uia"])
    assert "synthetic-sensitive" not in str(s["passive"]["windows"]["100"])


@pytest.mark.parametrize("value", [[], None, True, "private"])
def test_malformed_signer_and_unhashable_class_get_fixed_predicates(value):
    s = fixture()
    s["passive"]["signers"]["10"] = value
    with pytest.raises(p.PassivePredicateFailure) as caught:
        p.validate_evidence(s["passive"], s["windows"], s["processes"])
    assert caught.value.code == "passive.signer.mapping"
    s = fixture()
    s["passive"]["windows"]["100"]["class"] = []
    with pytest.raises(p.PassivePredicateFailure) as caught:
        p.validate_evidence(s["passive"], s["windows"], s["processes"])
    assert caught.value.code == "passive.validate.identity.03"


def test_fixed_signer_error_receipt_is_valid_and_never_authorizes_role():
    s = fixture()
    s["passive"]["signers"]["10"] = {"error": p.failure(p.PassivePredicateFailure("passive.trust.close"))}
    p.validate_evidence(s["passive"], s["windows"], s["processes"])
    classification = {}
    assert p.background_role(s, s, s["windows"]["100"], classification) is None
    assert classification["predicate"] in p.PREDICATES


def test_uia_first_hresult_failure_survives_uninitialize_exception(monkeypatch):
    events = []

    def uninitialize():
        events.append("uninitialize")
        raise OSError(5, "synthetic-sensitive-cleanup")
    ole = SimpleNamespace(CoInitializeEx=Function(lambda *args: 0), CoUninitialize=Function(uninitialize),
                          CoCreateInstance=Function(lambda *args: -2147467259))
    auto = SimpleNamespace(VariantClear=Function(lambda *args: 0))
    monkeypatch.setattr(p.ctypes, "WinDLL", lambda name, **kw: auto if name == "oleaut32" else ole, raising=False)
    result = p.root_uia(100)
    assert result["error"] == {"kind": "NativeFailure", "hresult": "0x80004005",
                               "predicate": "passive.uia.create", "cleanup": ["passive.uia.uninitialize"]}
    assert events == ["uninitialize"] and not p.no_dialog(result)
    assert "synthetic-sensitive" not in str(result)


@pytest.mark.parametrize("mode,code", [("pointer", "passive.geometry.monitor_pointer"),
    ("order", "passive.geometry.monitor_order"), ("exception", "passive.geometry.monitor_callback"),
    ("empty", "passive.geometry.monitor_empty"), ("partial", "passive.geometry.monitor_api")])
def test_monitor_callback_failure_cannot_be_silently_ignored(monkeypatch, mode, code):
    def rectangle(hwnd, out):
        out._obj.left, out._obj.top, out._obj.right, out._obj.bottom = 0, 0, 1, 1
        return 1

    class BadBounds:
        @property
        def contents(self):
            raise OSError(5, "synthetic-sensitive-monitor")

    def monitors(dc, clip, callback, data):
        if mode not in {"empty", "partial"}:
            bounds = None if mode == "pointer" else BadBounds() if mode == "exception" else SimpleNamespace(contents=SimpleNamespace(left=1, right=0, top=0, bottom=1))
            assert callback(None, None, bounds, data) == 0
        # Deliberately lying success must not override a contained callback failure.
        return mode != "partial"
    api = SimpleNamespace(GetWindowRect=Function(rectangle), GetForegroundWindow=Function(lambda: 0),
        GetThreadDpiAwarenessContext=Function(lambda: 1), GetAwarenessFromDpiAwarenessContext=Function(lambda _: 0),
        EnumDisplayMonitors=Function(monitors))
    dwm = SimpleNamespace(DwmGetWindowAttribute=Function(lambda *a: 0))
    monkeypatch.setattr(p.ctypes, "WinDLL", lambda name, **kw: dwm if name == "dwmapi" else api, raising=False)
    monkeypatch.setattr(p.ctypes, "WINFUNCTYPE", lambda *a: lambda function: function, raising=False)
    result = p.geometry(100)
    assert result["screen_intersects"] is None and result["geometry_errors"]["screen_intersects"]["predicate"] == code
    assert "synthetic-sensitive" not in str(result)


@pytest.mark.parametrize("field,code", [("foreground", "passive.role.contract10.p03"),
    ("keyboard_focus", "passive.role.contract10.p04"), ("control_type_id", "passive.role.contract05.p05")])
def test_role_rejection_reports_relevant_contract_without_loosening(field, code):
    s = fixture()
    metadata = s["passive"]["windows"]["350"]
    if field == "foreground":
        metadata[field] = True
    else:
        metadata["uia"][field] = True if field == "keyboard_focus" else 999
    classification = {}
    assert p.background_role(s, s, s["windows"]["350"], classification) is None
    assert classification["predicate"] == code


def test_native_trust_first_leaf_failure_survives_close_exception(monkeypatch):
    events = []

    def verify(hwnd, guid, pointer):
        if pointer._obj.action == 1:
            pointer._obj.state = 123
            events.append("verify")
            return 0
        events.append("close")
        raise OSError(5, "private-trust-close")
    win = SimpleNamespace(WinVerifyTrust=Function(verify),
        WTHelperProvDataFromStateData=Function(lambda state: None),
        WTHelperGetProvSignerFromChain=Function(lambda *args: None),
        WTHelperGetProvCertFromChain=Function(lambda *args: None))
    crypto = SimpleNamespace(CertGetNameStringW=Function(lambda *args: 0))
    monkeypatch.setattr(p.ctypes, "WinDLL", lambda name, **kw: crypto if name == "crypt32.dll" else win, raising=False)
    with pytest.raises(p.PassivePredicateFailure) as caught:
        p.microsoft_trust("C:\\Windows\\synthetic.exe")
    error = p.failure(caught.value)
    assert error["predicate"] == "passive.microsoft_trust.native_signer_leaf_unavailable.01"
    assert error["cleanup"] == ["passive.trust.close"] and events == ["verify", "close"]
    assert "private" not in str(error)


def test_native_context_null_shell_and_console_are_readable_ineligible_witnesses(monkeypatch):
    program_files = ctypes.create_unicode_buffer("C:\\Program Files")
    freed = []

    def windows(out, limit):
        out.value = "C:\\Windows"
        return len(out.value)

    def known_folder(folder, flags, token, out):
        out._obj.value = ctypes.addressof(program_files)
        return 0
    api = SimpleNamespace(GetShellWindow=Function(lambda: None))
    kernel = SimpleNamespace(GetConsoleWindow=Function(lambda: None), GetWindowsDirectoryW=Function(windows))
    shell = SimpleNamespace(SHGetKnownFolderPath=Function(known_folder))
    ole = SimpleNamespace(CoTaskMemFree=Function(lambda pointer: freed.append(pointer.value)))
    monkeypatch.setattr(p.ctypes, "WinDLL", lambda name, **kw: {"user32": api, "kernel32": kernel, "shell32": shell, "ole32": ole}[name], raising=False)
    context = p.native_context()
    assert context["shell_hwnd"] == context["console_hwnd"] == 0 and len(freed) == 1
    s = fixture()
    s["passive"]["context"] = context
    p.validate_evidence(s["passive"], s["windows"], s["processes"])
    assert p.background_role(s, s, s["windows"]["100"]) is None
    assert p.background_role(s, s, s["windows"]["500"]) == "preexisting-empty-pseudoconsole"


def test_native_parent_root_zero_remain_telemetry_without_terminal_root_permission(monkeypatch):
    api = SimpleNamespace(GetClassNameW=Function(lambda hwnd, text, limit: setattr(text, "value", "CASCADIA_HOSTING_WINDOW_CLASS") or 27),
        GetAncestor=Function(lambda *args: None), GetParent=Function(lambda *args: None))
    monkeypatch.setattr(p.ctypes, "WinDLL", lambda *args, **kw: api, raising=False)
    s = fixture()
    existing = s["passive"]["windows"]["400"]
    monkeypatch.setattr(p, "geometry", lambda hwnd: {key: value for key, value in existing.items()
        if key in {"rect", "cloaked", "dpi_awareness", "screen_intersects", "foreground", "geometry_errors"}})
    monkeypatch.setattr(p, "root_uia", lambda hwnd, **kw: existing["uia"])
    metadata = p.native_window(400)
    assert metadata["parent_hwnd"] == metadata["root_owner_hwnd"] == 0
    s["passive"]["windows"]["400"] = metadata
    p.validate_evidence(s["passive"], s["windows"], s["processes"])
    assert p.background_role(s, s, s["windows"]["400"]) is None


@pytest.mark.parametrize("cloaked", [0, 1, 7])
def test_empty_rectangle_and_foreground_null_are_valid_geometry_without_prompt_permission(monkeypatch, cloaked):
    def rectangle(hwnd, out):
        out._obj.left, out._obj.top, out._obj.right, out._obj.bottom = -10, -10, -10, -10
        return 1

    def cloak(hwnd, attribute, out, limit):
        out._obj.value = cloaked
        return 0

    def monitors(dc, clip, callback, data):
        assert callback(None, None, SimpleNamespace(contents=SimpleNamespace(left=-100, top=-100, right=100, bottom=100)), data) == 1
        return 1
    api = SimpleNamespace(GetWindowRect=Function(rectangle), GetForegroundWindow=Function(lambda: None),
        GetThreadDpiAwarenessContext=Function(lambda: 1), GetAwarenessFromDpiAwarenessContext=Function(lambda _: 0),
        EnumDisplayMonitors=Function(monitors))
    dwm = SimpleNamespace(DwmGetWindowAttribute=Function(cloak))
    monkeypatch.setattr(p.ctypes, "WinDLL", lambda name, **kw: dwm if name == "dwmapi" else api, raising=False)
    monkeypatch.setattr(p.ctypes, "WINFUNCTYPE", lambda *args: lambda function: function, raising=False)
    geometry = p.geometry(350)
    assert geometry["foreground"] is False and geometry["screen_intersects"] is False
    assert geometry["rect"] == [-10, -10, -10, -10] and geometry["cloaked"] == cloaked
    s = fixture()
    s["passive"]["windows"]["350"].update(geometry)
    s["passive"]["windows"]["350"]["uia"]["is_dialog"] = True
    p.validate_evidence(s["passive"], s["windows"], s["processes"])
    assert p.background_role(s, s, s["windows"]["350"]) is None


@pytest.mark.parametrize("hwnd", [100, 200, 300, 350, 500])
@pytest.mark.parametrize("fault", ["canonical", "wrong-tag", "read-failed", "clear-failed", "missing"])
def test_unknown_modality_is_role_scoped_and_requires_canonical_evidence(hwnd, fault):
    s = fixture()
    uia = s["passive"]["windows"][str(hwnd)]["uia"]
    uia.update(window_pattern=None, is_modal=None)
    uia["property_errors"] = {key: {"kind": "NativeFailure", "hresult": "0x00000000",
        "predicate": f"passive.uia.{key}.unsupported"} for key in ("window_pattern", "is_modal")}
    if fault == "wrong-tag":
        uia["property_errors"]["window_pattern"]["predicate"] = "passive.uia.window_pattern.variant_type"
    elif fault == "read-failed":
        uia["property_errors"]["window_pattern"]["hresult"] = "0x80004005"
    elif fault == "clear-failed":
        uia["property_errors"]["window_pattern"]["cleanup"] = ["passive.uia.window_pattern.clear"]
    elif fault == "missing":
        uia["property_errors"] = {}
    role = p.background_role(s, s, s["windows"][str(hwnd)])
    assert (role is not None) is (fault == "canonical")
    assert uia["window_pattern"] is None and uia["is_modal"] is None
    assert not p.root_nonmodal(uia)  # Owned product scope never gets this exception.


def child_uia(**changes):
    value = {"root_only": True, "property_errors": {}, **{key: False for key in p.PROPERTIES}}
    value.update(pid=10, native_hwnd=0, control_type_id=50033)
    value.update(changes)
    return value


@pytest.mark.parametrize("case,accepted", [
    ("modal", True), ("pattern", True), ("offscreen", True),
    ("dialog", False), ("focus", False), ("modal-on-window", False),
    ("modal-without-witness", False), ("modal-wrong-type", False), ("modal-cleanup-failed", False),
    ("real-dialog", False), ("real-modal", False), ("focused", False), ("window-control", False),
    ("foreign-owner", False),
])
def test_descendant_canonical_not_supported_is_distinct_from_warning_or_unknown(case, accepted):
    value = child_uia()
    unsupported = {"modal": "is_modal", "pattern": "window_pattern", "offscreen": "offscreen",
                   "dialog": "is_dialog", "focus": "keyboard_focus", "modal-on-window": "is_modal",
                   "modal-wrong-type": "is_modal", "modal-cleanup-failed": "is_modal"}
    if case in unsupported:
        key = unsupported[case]
        value[key] = None
        value["property_errors"][key] = {"kind": "NativeFailure", "hresult": "0x00000000",
                                         "predicate": f"passive.uia.{key}.unsupported"}
        if case == "modal-on-window":
            value["window_pattern"] = True
        elif case == "modal-wrong-type":
            value["property_errors"][key]["predicate"] = "passive.uia.is_modal.variant_type"
        elif case == "modal-cleanup-failed":
            value["property_errors"][key]["cleanup"] = ["passive.uia.is_modal.clear"]
    elif case == "modal-without-witness":
        value["is_modal"] = None
    else:
        key, scalar = {"real-dialog": ("is_dialog", True), "real-modal": ("is_modal", True),
                       "focused": ("keyboard_focus", True), "window-control": ("control_type_id", 50032),
                       "foreign-owner": ("pid", 99)}[case]
        value[key] = scalar
    released = []
    def scan():
        return p.bounded_descendant_scan(0, 10, lambda parent: 1 if parent == 0 else None,
            lambda node: None, lambda node: value, released.append, lambda: True)
    if accepted:
        measured = scan()
        p.validate_descendant_scan(measured)
        assert measured["nodes"] == 1
    else:
        with pytest.raises(p.PassivePredicateFailure) as caught:
            scan()
        assert caught.value.code == "passive.descendants.warning_or_unknown"
    assert released == [1]


@pytest.mark.parametrize("fault", [None, "dialog", "modal", "unknown", "owner", "window", "focus", "read", "budget", "nodes", "depth", "navigation", "release", "release-debt"])
def test_bounded_descendant_scan_stops_warning_unknown_and_caps_and_releases(fault):
    tree = {0: [1, 2], 1: [], 2: []}
    if fault == "nodes":
        tree[0] = list(range(1, 130))
    if fault == "depth":
        tree = {n: [n + 1] for n in range(10)}
    acquired, released = [], []
    def first(parent):
        if fault == "navigation" and parent == 1:
            raise p.PassivePredicateFailure("passive.descendants.navigate")
        value = tree.get(parent, [None])[0] if tree.get(parent) else None
        if value is not None:
            acquired.append(value)
        return value
    def sibling(node):
        for nodes in tree.values():
            if node in nodes:
                at = nodes.index(node)
                value = nodes[at + 1] if at + 1 < len(nodes) else None
                if value is not None:
                    acquired.append(value)
                return value
    def read(node):
        value = child_uia()
        if node == 1:
            if fault in {"dialog", "modal", "focus"}:
                value[{"dialog": "is_dialog", "modal": "is_modal", "focus": "keyboard_focus"}[fault]] = True
            elif fault == "unknown":
                value["is_modal"] = None
            elif fault == "owner":
                value["pid"] = 99
            elif fault == "window":
                value["control_type_id"] = 50032
            elif fault in {"read", "release-debt"}:
                raise p.PassivePredicateFailure("passive.uia.is_dialog.read")
        return value
    def release(node):
        released.append(node)
        if fault in {"release", "release-debt"}:
            raise p.PassivePredicateFailure("passive.descendants.release")
    if fault is None:
        result = p.bounded_descendant_scan(0, 10, first, sibling, read, release, lambda: True)
        p.validate_descendant_scan(result)
        assert result["nodes"] == 2 and result["depth"] == 1
    else:
        with pytest.raises(p.PassivePredicateFailure) as caught:
            p.bounded_descendant_scan(0, 10, first, sibling, read, release, lambda: fault != "budget")
        if fault == "release-debt":
            assert caught.value.code == "passive.uia.is_dialog.read"
            assert caught.value.cleanup == ["passive.descendants.release"]
    assert sorted(acquired) == sorted(released)


@pytest.mark.parametrize("hwnd", [100, 200, 400])
@pytest.mark.parametrize("fault", ["missing", "incomplete", "warning", "count", "digest", "extra"])
def test_interactive_baseline_never_bypasses_descendant_warning_scan(hwnd, fault):
    s = fixture()
    scan = s["passive"]["windows"][str(hwnd)]["uia"]["descendant_scan"]
    if fault == "missing":
        del s["passive"]["windows"][str(hwnd)]["uia"]["descendant_scan"]
    else:
        field, value = {"incomplete": ("complete", False), "warning": ("warning", True), "count": ("nodes", 129),
                        "digest": ("sha256", "unknown"), "extra": ("caption", "private")}[fault]
        scan[field] = value
    assert p.background_role(s, s, s["windows"][str(hwnd)]) is None


@pytest.mark.parametrize("count", [4, 5, 6])
def test_dummy_dwm_permission_is_limited_to_five_bound_cloaked_empty_roots(count):
    s = fixture()
    for key in [str(hwnd) for hwnd in (310, 320, 330, 340)][:5 - count if count < 5 else 0]:
        del s["windows"][key]
        del s["passive"]["windows"][key]
    if count == 6:
        s["windows"]["360"] = {**s["windows"]["300"], "hwnd": 360}
        s["passive"]["windows"]["360"] = copy.deepcopy(s["passive"]["windows"]["300"])
    assert (p.background_role(s, s, s["windows"]["300"]) is not None) is (count == 5)


@pytest.mark.parametrize("control", [None, True, -1, 0, 49999, 50041])
def test_descendant_unknown_control_type_never_proves_non_window_role(control):
    released = []
    with pytest.raises(p.PassivePredicateFailure) as caught:
        p.bounded_descendant_scan(0, 10, lambda parent: 1 if parent == 0 else None, lambda node: None,
            lambda node: child_uia(control_type_id=control), released.append, lambda: True)
    assert caught.value.code == "passive.descendants.warning_or_unknown" and released == [1]
