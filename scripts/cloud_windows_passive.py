"""Bounded native root metadata and exact preexisting infrastructure roles.

No captions, values, tree walking, input, focus changes or OS policy changes.
All native calls run inside the existing hard-timeout owned observer.
"""
import ctypes
import hashlib
import re
import uuid
from pathlib import PureWindowsPath

CLASSES = {"Progman", "Shell_TrayWnd", "DummyDWMListenerWindow", "EdgeUiInputTopWndClass",
           "CASCADIA_HOSTING_WINDOW_CLASS", "PseudoConsoleWindow"}
PROPERTIES = {"control_type_id": (30003, int), "native_hwnd": (30020, int),
              "pid": (30002, int), "enabled": (30010, bool), "offscreen": (30022, bool),
              "is_dialog": (30174, bool), "window_pattern": (30044, bool),
              "is_modal": (30077, bool), "keyboard_focus": (30008, bool)}


def failure(exc):
    number = getattr(exc, "winerror", None) or getattr(exc, "errno", None) or 0
    return {"kind": "NativeFailure", "hresult": f"0x{number & 0xffffffff:08x}"}


def root_uia(hwnd):
    """Only the fixed numeric/boolean root properties, with defaults disabled."""
    class Record(ctypes.Structure):
        _fields_ = [("record", ctypes.c_void_p), ("info", ctypes.c_void_p)]

    class Data(ctypes.Union):
        _fields_ = [("number", ctypes.c_int32), ("boolean", ctypes.c_int16), ("record", Record)]

    class Variant(ctypes.Structure):
        _fields_ = [("vt", ctypes.c_uint16), ("reserved", ctypes.c_uint16 * 3), ("data", Data)]

    def method(pointer, slot, result, *args):
        table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *args)(table[slot])

    def checked(hr):
        if hr < 0:
            raise OSError(hr & 0xffffffff, "Native UIA read failed")

    ole = ctypes.WinDLL("ole32", winmode=0x800)
    auto = ctypes.WinDLL("oleaut32", winmode=0x800)
    ole.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    ole.CoInitializeEx.restype = ctypes.c_int32
    ole.CoUninitialize.argtypes = []
    ole.CoUninitialize.restype = None
    ole.CoCreateInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                                    ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    ole.CoCreateInstance.restype = ctypes.c_int32
    auto.VariantClear.argtypes = [ctypes.POINTER(Variant)]
    auto.VariantClear.restype = ctypes.c_int32
    automation, element = ctypes.c_void_p(), ctypes.c_void_p()
    result = {"root_only": True, **{k: None for k in PROPERTIES}, "property_errors": {}}
    initialized = False
    try:
        checked(ole.CoInitializeEx(None, 2))
        initialized = True
        def guid(value):
            return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le)
        clsid, iid = guid("ff48dba4-60ef-4201-aa87-54103eef594e"), guid("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee")
        checked(ole.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(automation)))
        if not automation.value:
            raise RuntimeError("UIA automation unavailable")
        checked(method(automation, 6, ctypes.c_int32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
            automation, hwnd, ctypes.byref(element)))
        if not element.value:
            raise RuntimeError("UIA root unavailable")
        read = method(element, 11, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.POINTER(Variant))
        for key, (identifier, kind) in PROPERTIES.items():
            value = Variant()
            try:
                checked(read(element, identifier, 1, ctypes.byref(value)))
                if value.vt != (3 if kind is int else 11):  # VT_I4 / VT_BOOL, never default/VT_UNKNOWN.
                    raise RuntimeError("Unsupported root property")
                if kind is bool and value.data.boolean not in (0, -1):
                    raise RuntimeError("Typed VARIANT_BOOL required")
                result[key] = int(value.data.number) if kind is int else bool(value.data.boolean)
            except (OSError, RuntimeError) as exc:
                result["property_errors"][key] = failure(exc)
            finally:
                checked(auto.VariantClear(ctypes.byref(value)))
    except (OSError, RuntimeError) as exc:
        result["error"] = failure(exc)
    finally:
        for pointer in (element, automation):
            if pointer.value:
                method(pointer, 2, ctypes.c_uint32)(pointer)
        if initialized:
            ole.CoUninitialize()
    return result


def geometry(hwnd):
    class Rect(ctypes.Structure):
        _fields_ = [(name, ctypes.c_int32) for name in ("left", "top", "right", "bottom")]

    api = ctypes.WinDLL("user32", use_last_error=True, winmode=0x800)
    dwm = ctypes.WinDLL("dwmapi", winmode=0x800)
    api.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(Rect)]
    api.GetWindowRect.restype = ctypes.c_int32
    api.GetForegroundWindow.argtypes = []
    api.GetForegroundWindow.restype = ctypes.c_void_p
    api.GetThreadDpiAwarenessContext.argtypes = []
    api.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    api.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    api.GetAwarenessFromDpiAwarenessContext.restype = ctypes.c_int32
    dwm.DwmGetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
    dwm.DwmGetWindowAttribute.restype = ctypes.c_int32
    result = {"rect": None, "screen_intersects": None, "cloaked": None,
              "dpi_awareness": None, "foreground": api.GetForegroundWindow() == hwnd, "geometry_errors": {}}
    rect, cloak = Rect(), ctypes.c_uint32()
    if api.GetWindowRect(hwnd, ctypes.byref(rect)) and rect.right >= rect.left and rect.bottom >= rect.top:
        result["rect"] = [rect.left, rect.top, rect.right, rect.bottom]
    else:
        result["geometry_errors"]["rect"] = failure(RuntimeError("Native rectangle unavailable"))
    hr = dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloak), ctypes.sizeof(cloak))
    if hr >= 0 and not cloak.value & ~7:
        result["cloaked"] = int(cloak.value)
    else:
        result["geometry_errors"]["cloaked"] = failure(OSError(hr, "Native cloaking unavailable"))
    monitors, errors = [], []
    callback = ctypes.WINFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p,
                                 ctypes.POINTER(Rect), ctypes.c_ssize_t)

    @callback
    def collect(_monitor, _dc, bounds, _data):
        if len(monitors) >= 16 or not bounds:
            errors.append(True)
            return 0
        r = bounds.contents
        if r.right <= r.left or r.bottom <= r.top:
            errors.append(True)
            return 0
        monitors.append((r.left, r.top, r.right, r.bottom))
        return 1

    api.EnumDisplayMonitors.argtypes = [ctypes.c_void_p, ctypes.c_void_p, callback, ctypes.c_ssize_t]
    api.EnumDisplayMonitors.restype = ctypes.c_int32
    if api.EnumDisplayMonitors(None, None, collect, 0) and not errors and monitors and result["rect"] is not None:
        result["screen_intersects"] = any(max(rect.left, a) < min(rect.right, c)
                                           and max(rect.top, b) < min(rect.bottom, d) for a, b, c, d in monitors)
    else:
        result["geometry_errors"]["screen_intersects"] = failure(RuntimeError("Monitor intersection unavailable"))
    awareness = int(api.GetAwarenessFromDpiAwarenessContext(api.GetThreadDpiAwarenessContext()))
    if awareness in (0, 1, 2):
        result["dpi_awareness"] = awareness
    else:
        result["geometry_errors"]["dpi_awareness"] = failure(RuntimeError("DPI awareness unavailable"))
    return result


def microsoft_trust(path):
    """Exact native provider leaf while trust state is open; never import trust."""
    u32, pointer = ctypes.c_uint32, ctypes.c_void_p

    class File(ctypes.Structure):
        _fields_ = [("size", u32), ("path", ctypes.c_wchar_p), ("handle", pointer), ("subject", pointer)]

    class Trust(ctypes.Structure):
        _fields_ = [("size", u32), ("policy", pointer), ("sip", pointer), ("ui", u32),
                    ("revocation", u32), ("choice", u32), ("file", ctypes.POINTER(File)),
                    ("action", u32), ("state", pointer), ("url", pointer), ("flags", u32),
                    ("context", u32), ("signature", pointer)]

    class Cert(ctypes.Structure):
        _fields_ = [("encoding", u32), ("encoded", pointer), ("length", u32),
                    ("info", pointer), ("store", pointer)]

    class ProviderCert(ctypes.Structure):
        _fields_ = [("size", u32), ("cert", ctypes.POINTER(Cert)),
                    *((name, ctypes.c_int32) for name in ("commercial", "root", "self", "test")),
                    *((name, u32) for name in ("revoked", "confidence", "error")),
                    ("trust_list", pointer), ("list_signer", ctypes.c_int32), ("ctl", pointer),
                    ("ctl_error", u32), ("cyclic", ctypes.c_int32), ("chain", pointer)]

    lib = ctypes.WinDLL("wintrust.dll", winmode=0x800)
    crypto = ctypes.WinDLL("crypt32.dll", winmode=0x800)
    lib.WinVerifyTrust.argtypes = [pointer, pointer, ctypes.POINTER(Trust)]
    lib.WinVerifyTrust.restype = ctypes.c_int32
    lib.WTHelperProvDataFromStateData.argtypes = [pointer]
    lib.WTHelperProvDataFromStateData.restype = pointer
    lib.WTHelperGetProvSignerFromChain.argtypes = [pointer, u32, ctypes.c_int32, u32]
    lib.WTHelperGetProvSignerFromChain.restype = pointer
    lib.WTHelperGetProvCertFromChain.argtypes = [pointer, u32]
    lib.WTHelperGetProvCertFromChain.restype = ctypes.POINTER(ProviderCert)
    crypto.CertGetNameStringW.argtypes = [ctypes.POINTER(Cert), u32, u32, pointer, ctypes.c_wchar_p, u32]
    crypto.CertGetNameStringW.restype = u32
    file = File(ctypes.sizeof(File), str(path), None, None)
    data = Trust()
    data.size, data.ui, data.choice, data.file = ctypes.sizeof(Trust), 2, 1, ctypes.pointer(file)
    data.action, data.flags = 1, 0x1000 | 0x10
    action = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID("00aac56b-cd44-11d0-8cc2-00c04fc295ee").bytes_le)
    result = {"trusted": False, "microsoft_leaf": False, "leaf_sha256": None,
              "state_closed": False, "policy": "cache-only-no-revocation"}
    try:
        status = lib.WinVerifyTrust(pointer(-1), ctypes.byref(action), ctypes.byref(data))
        result["trusted"], result["status"] = status == 0, f"0x{status & 0xffffffff:08x}"
        if status == 0 and data.state:
            provider = lib.WTHelperProvDataFromStateData(data.state)
            signer = lib.WTHelperGetProvSignerFromChain(provider, 0, 0, 0) if provider else None
            leaf = lib.WTHelperGetProvCertFromChain(signer, 0) if signer else None
            if not leaf or leaf.contents.size < ctypes.sizeof(ProviderCert) or not leaf.contents.cert:
                raise RuntimeError("Native signer leaf unavailable")
            cert = leaf.contents.cert
            if not cert.contents.encoded or not 0 < cert.contents.length <= 65536:
                raise RuntimeError("Bounded native leaf required")
            text, oid = ctypes.create_unicode_buffer(256), ctypes.create_string_buffer(b"2.5.4.10")
            count = crypto.CertGetNameStringW(cert, 3, 0, ctypes.cast(oid, pointer), text, len(text))
            if not 1 < count < len(text):
                raise RuntimeError("Bounded leaf organization required")
            result["microsoft_leaf"] = text.value == "Microsoft Corporation"
            result["leaf_sha256"] = hashlib.sha256(ctypes.string_at(cert.contents.encoded, cert.contents.length)).hexdigest()
    finally:
        data.action = 2
        result["state_closed"] = lib.WinVerifyTrust(pointer(-1), ctypes.byref(action), ctypes.byref(data)) == 0
    return result


def native_context():
    api = ctypes.WinDLL("user32", winmode=0x800)
    kernel = ctypes.WinDLL("kernel32", winmode=0x800)
    shell = ctypes.WinDLL("shell32", winmode=0x800)
    ole = ctypes.WinDLL("ole32", winmode=0x800)
    api.GetShellWindow.argtypes = []
    api.GetShellWindow.restype = ctypes.c_void_p
    kernel.GetConsoleWindow.argtypes = []
    kernel.GetConsoleWindow.restype = ctypes.c_void_p
    kernel.GetWindowsDirectoryW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    kernel.GetWindowsDirectoryW.restype = ctypes.c_uint32
    windows = ctypes.create_unicode_buffer(1024)
    if not 0 < kernel.GetWindowsDirectoryW(windows, len(windows)) < len(windows):
        raise RuntimeError("Actual Windows directory required")
    folder = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID("905e63b6-c1bf-494e-b29c-65b732d3d21a").bytes_le)
    pointer = ctypes.c_void_p()
    shell.SHGetKnownFolderPath.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                         ctypes.POINTER(ctypes.c_void_p)]
    shell.SHGetKnownFolderPath.restype = ctypes.c_int32
    ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole.CoTaskMemFree.restype = None
    try:
        if shell.SHGetKnownFolderPath(ctypes.byref(folder), 0, None, ctypes.byref(pointer)) != 0 or not pointer.value:
            raise RuntimeError("Actual ProgramFiles directory required")
        program_files = ctypes.wstring_at(pointer)
    finally:
        if pointer.value:
            ole.CoTaskMemFree(pointer)
    return {"shell_hwnd": int(api.GetShellWindow() or 0), "console_hwnd": int(kernel.GetConsoleWindow() or 0),
            "windows_directory": windows.value, "program_files": program_files}


def native_window(hwnd):
    api = ctypes.WinDLL("user32", use_last_error=True, winmode=0x800)
    api.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int32]
    api.GetClassNameW.restype = ctypes.c_int32
    api.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    api.GetAncestor.restype = ctypes.c_void_p
    api.GetParent.argtypes = [ctypes.c_void_p]
    api.GetParent.restype = ctypes.c_void_p
    name = ctypes.create_unicode_buffer(256)
    if not 0 < api.GetClassNameW(hwnd, name, len(name)) < len(name) - 1:
        raise RuntimeError("Bounded class required")
    result = {"class": name.value if name.value in CLASSES else "other",
              "root_owner_hwnd": int(api.GetAncestor(hwnd, 3) or 0),
              "parent_hwnd": int(api.GetParent(hwnd) or 0)}
    try:
        measured_geometry = geometry(hwnd)
    except (OSError, RuntimeError) as exc:
        result["error"] = failure(exc)
        return result
    result.update(measured_geometry)
    try:
        result["uia"] = root_uia(hwnd)
    except (OSError, RuntimeError, AttributeError) as exc:
        result["uia"] = {"root_only": True, "property_errors": {},
                         **{k: None for k in PROPERTIES}, "error": failure(exc)}
    return result


def validate_evidence(evidence, windows, processes):
    """Exact scalar schema; provider strings/captions/raw errors cannot escape."""
    def integer(value, low=0, high=2**64):
        return type(value) is int and low <= value < high

    def error(value):
        return (isinstance(value, dict) and set(value) == {"kind", "hresult"}
                and value["kind"] == "NativeFailure" and isinstance(value["hresult"], str)
                and re.fullmatch(r"0x[0-9a-f]{8}", value["hresult"]))

    if not isinstance(evidence, dict) or set(evidence) != {"context", "windows", "signers"}:
        raise RuntimeError("Exact passive observation required")
    context = evidence["context"]
    if (not isinstance(context, dict) or set(context) != {"shell_hwnd", "console_hwnd", "windows_directory", "program_files"}
            or any(not integer(context[k]) for k in ("shell_hwnd", "console_hwnd"))
            or any(not isinstance(context[k], str) or not 0 < len(context[k]) <= 1024
                   or not PureWindowsPath(context[k]).is_absolute() or any(ord(c) < 32 for c in context[k])
                   for k in ("windows_directory", "program_files"))):
        raise RuntimeError("Actual passive context required")
    rows, signers = evidence["windows"], evidence["signers"]
    if (not isinstance(rows, dict) or set(rows) != {key for key, w in windows.items() if w["visible"]}
            or not isinstance(signers, dict) or len(signers) > 32 or set(signers) - set(processes)):
        raise RuntimeError("Exact passive HWND coverage required")
    for m in rows.values():
        base = {"class", "parent_hwnd", "root_owner_hwnd"}
        if (not isinstance(m, dict) or not base <= set(m) or m["class"] not in CLASSES | {"other"}
                or any(not integer(m[k]) for k in ("parent_hwnd", "root_owner_hwnd"))):
            raise RuntimeError("Bounded passive identity required")
        if "error" in m:
            if set(m) != base | {"error"} or not error(m["error"]):
                raise RuntimeError("Fixed passive error required")
            continue
        if (set(m) != base | {"rect", "cloaked", "dpi_awareness", "screen_intersects", "foreground", "uia", "geometry_errors"}
                or m["rect"] is not None and (not isinstance(m["rect"], list) or len(m["rect"]) != 4
                    or any(not integer(x, -(2**31), 2**31) for x in m["rect"])
                    or m["rect"][2] < m["rect"][0] or m["rect"][3] < m["rect"][1])
                or m["cloaked"] is not None and not integer(m["cloaked"], 0, 8)
                or m["dpi_awareness"] is not None and not integer(m["dpi_awareness"], 0, 3)
                or m["screen_intersects"] is not None and type(m["screen_intersects"]) is not bool
                or type(m["foreground"]) is not bool or not isinstance(m["geometry_errors"], dict)
                or set(m["geometry_errors"]) != {k for k in ("rect", "cloaked", "dpi_awareness", "screen_intersects") if m[k] is None}
                or any(not error(e) for e in m["geometry_errors"].values())):
            raise RuntimeError("Typed native passive geometry required")
        uia = m["uia"]
        if (not isinstance(uia, dict) or not {"root_only", "property_errors", *PROPERTIES} <= set(uia)
                or set(uia) - {"root_only", "property_errors", "error", *PROPERTIES}
                or uia["root_only"] is not True or not isinstance(uia["property_errors"], dict)
                or set(uia["property_errors"]) - set(PROPERTIES)
                or any(not error(e) for e in uia["property_errors"].values())
                or "error" in uia and not error(uia["error"])
                or any(uia[k] is not None and type(uia[k]) is not kind for k, (_, kind) in PROPERTIES.items())
                or any(uia[k] is not None for k in uia["property_errors"])):
            raise RuntimeError("Fixed root passive UIA required")
    for value in signers.values():
        if "error" in value:
            if set(value) != {"error"} or not error(value["error"]):
                raise RuntimeError("Fixed native signer error required")
        elif (set(value) != {"trusted", "microsoft_leaf", "leaf_sha256", "state_closed", "policy", "status"}
              or any(type(value[k]) is not bool for k in ("trusted", "microsoft_leaf", "state_closed"))
              or value["policy"] != "cache-only-no-revocation" or not isinstance(value["status"], str)
              or not re.fullmatch(r"0x[0-9a-f]{8}", value["status"])
              or value["leaf_sha256"] is not None and (not isinstance(value["leaf_sha256"], str)
                                                       or not re.fullmatch(r"[0-9a-f]{64}", value["leaf_sha256"]))):
            raise RuntimeError("Fixed native signer witness required")


def nonpresent(metadata):
    rect = metadata["rect"]
    return (rect is not None and (rect[0] == rect[2] or rect[1] == rect[3])
            or type(metadata["cloaked"]) is int and metadata["cloaked"] != 0
            or metadata["dpi_awareness"] == 2 and metadata["screen_intersects"] is False)


def no_dialog(uia):
    return ("error" not in uia and uia.get("root_only") is True and uia.get("is_dialog") is False
            and uia.get("is_modal") is not True
            and (uia.get("window_pattern") is False or uia.get("window_pattern") is True
                 and uia.get("is_modal") is False))


def background_role(current, baseline, window):
    """Recognize this exact preexisting HWND, never all windows of its process."""
    evidence = current.get("passive", {})
    old = baseline.get("passive", {})
    key, pid = str(window["hwnd"]), str(window["pid"])
    metadata, before = evidence.get("windows", {}).get(key), old.get("windows", {}).get(key)
    process, previous = current["processes"].get(pid), baseline["processes"].get(pid)
    context = evidence.get("context", {})
    if (not metadata or not before or "error" in metadata or "error" in before
            or window != baseline["windows"].get(key) or process != previous
            or not process or process["session_id"] != current["session_id"]
            or context != old.get("context") or not current["active"]
            or current["desktop"] != "WinSta0/Default"):
        return None
    identity = ("class", "root_owner_hwnd", "parent_hwnd", "rect", "cloaked", "dpi_awareness", "screen_intersects")
    if any(metadata.get(k) != before.get(k) for k in identity):
        return None
    trust = evidence.get("signers", {}).get(pid, {})
    if (trust != old.get("signers", {}).get(pid) or any(trust.get(k) is not True for k in
            ("trusted", "microsoft_leaf", "state_closed")) or trust.get("status") != "0x00000000"
            or not isinstance(trust.get("leaf_sha256"), str)
            or re.fullmatch(r"[0-9a-f]{64}", trust["leaf_sha256"]) is None):
        return None
    name, uia = metadata["class"], metadata["uia"]
    if hashlib.sha256(name.encode()).hexdigest() != window["class_sha256"]:
        return None
    path = PureWindowsPath(process["path"])
    explorer = path == PureWindowsPath(context["windows_directory"]) / "Explorer.EXE"
    shell = current["windows"].get(str(context["shell_hwnd"]))
    same_shell_owner = (shell and shell["pid"] == window["pid"]
                        and evidence["windows"].get(str(shell["hwnd"]), {}).get("class") == "Progman")
    root_binding = (uia.get("native_hwnd") == window["hwnd"] and uia.get("pid") == window["pid"])
    if (explorer and same_shell_owner and root_binding and no_dialog(uia)
            and uia.get("control_type_id") == 50033):
        if name == "Progman" and window["hwnd"] == context["shell_hwnd"]:
            return "desktop"
        if name == "Shell_TrayWnd" and sum(w.get("class") == name for w in evidence["windows"].values()) == 1:
            return "taskbar"
        if (name in {"DummyDWMListenerWindow", "EdgeUiInputTopWndClass"} and nonpresent(metadata)
                and metadata["foreground"] is False and uia.get("keyboard_focus") is False
                and uia.get("control_type_id") == 50033
                and (name != "DummyDWMListenerWindow" or uia.get("offscreen") is True)):
            return "passive-explorer-helper"
    package = path.parent.name
    expected_root = PureWindowsPath(context["program_files"]) / "WindowsApps"
    package_ok = (path.parent.parent == expected_root and re.fullmatch(
        r"Microsoft\.WindowsTerminal_\d+\.\d+\.\d+\.\d+_x64__8wekyb3d8bbwe", package, re.IGNORECASE) is not None)
    if (package_ok and path.name.casefold() == "windowsterminal.exe"
            and name == "CASCADIA_HOSTING_WINDOW_CLASS" and root_binding and no_dialog(uia)
            and uia.get("control_type_id") == 50032 and window["owner_hwnd"] == 0
            and metadata["root_owner_hwnd"] == window["hwnd"]):
        return "preexisting-runner-terminal"
    if (package_ok and path.name.casefold() == "openconsole.exe" and name == "PseudoConsoleWindow"
            and window["hwnd"] == context["console_hwnd"] and nonpresent(metadata)):
        root = current["windows"].get(str(metadata["root_owner_hwnd"]))
        if root and root["hwnd"] != window["hwnd"] and window["owner_hwnd"] == root["hwnd"]:
            parent = current["processes"].get(str(root["pid"]))
            if (parent and PureWindowsPath(parent["path"]).parent == path.parent
                    and background_role(current, baseline, root) == "preexisting-runner-terminal"
                    and metadata["foreground"] is False
                    and all(uia.get(k) is not True for k in ("is_dialog", "is_modal", "keyboard_focus"))
                    and all(uia.get(k) is None or uia[k] == expected for k, expected in
                            (("native_hwnd", window["hwnd"]), ("pid", window["pid"])))
                    and ("error" in uia or uia.get("native_hwnd") is None or root_binding and no_dialog(uia))):
                return "verified-message-only-pseudoconsole"
    return None
