"""Bounded native root metadata and exact preexisting infrastructure roles.

Historical guards read bounded private UIA Names/rectangles for exact bound OS baseline roots.
No mode reads Value/Text patterns, sends input or changes focus/policy.
Interactive baseline roots receive a bounded read-only raw-view warning scan.
All native calls run inside the existing hard-timeout owned observer.
"""
import ctypes
import hashlib
import json
import math
import re
import time
import uuid
from pathlib import PureWindowsPath

CLASSES = {"Progman", "Shell_TrayWnd", "DummyDWMListenerWindow", "EdgeUiInputTopWndClass",
           "CASCADIA_HOSTING_WINDOW_CLASS", "PseudoConsoleWindow", "#32770"}
PROPERTIES = {"control_type_id": (30003, int), "native_hwnd": (30020, int),
              "pid": (30002, int), "enabled": (30010, bool), "offscreen": (30022, bool),
              "is_dialog": (30174, bool), "window_pattern": (30044, bool),
              "is_modal": (30077, bool), "keyboard_focus": (30008, bool)}



# Fixed source predicates; neither exception messages nor native strings are serialized.
PREDICATES = {
    'passive.root_uia.variant_abi',
    'passive.uia.check_method',
    'passive.geometry.DwmGetWindowAttribute',
    'passive.geometry.EnumDisplayMonitors',
    'passive.geometry.GetAwarenessFromDpiAwarenessContext',
    'passive.geometry.GetForegroundWindow',
    'passive.geometry.GetThreadDpiAwarenessContext',
    'passive.geometry.GetWindowRect',
    'passive.geometry.cloak_bits',
    'passive.geometry.cloak_status',
    'passive.geometry.dpi_value',
    'passive.geometry.monitor_api',
    'passive.geometry.monitor_callback',
    'passive.geometry.monitor_empty',
    'passive.geometry.monitor_limit',
    'passive.geometry.monitor_order',
    'passive.geometry.monitor_pointer',
    'passive.geometry.monitor_rect',
    'passive.geometry.rect_api',
    'passive.geometry.rect_order',
    'passive.geometry.unclassified',
    'passive.microsoft_trust.CertGetNameStringW',
    'passive.microsoft_trust.WTHelperGetProvCertFromChain',
    'passive.microsoft_trust.WTHelperGetProvSignerFromChain',
    'passive.microsoft_trust.WTHelperProvDataFromStateData',
    'passive.microsoft_trust.WinVerifyTrust',
    'passive.microsoft_trust.bounded_leaf_organization_required.01',
    'passive.microsoft_trust.bounded_native_leaf_required.01',
    'passive.microsoft_trust.bounded_native_leaf_required.02',
    'passive.microsoft_trust.native_signer_leaf_unavailable.01',
    'passive.microsoft_trust.native_signer_leaf_unavailable.02',
    'passive.microsoft_trust.native_signer_leaf_unavailable.03',
    'passive.microsoft_trust.unclassified',
    'passive.native_context.CoTaskMemFree',
    'passive.native_context.GetConsoleWindow',
    'passive.native_context.GetShellWindow',
    'passive.native_context.GetWindowsDirectoryW',
    'passive.native_context.SHGetKnownFolderPath',
    'passive.native_context.actual_programfiles_directory_required.01',
    'passive.native_context.actual_programfiles_directory_required.02',
    'passive.native_context.actual_windows_directory_required.01',
    'passive.native_context.cleanup',
    'passive.native_context.unclassified',
    'passive.native_window.GetAncestor',
    'passive.native_window.GetClassNameW',
    'passive.native_window.GetParent',
    'passive.native_window.bounded_class_required.01',
    'passive.native_window.unclassified',
    'passive.root_uia.CoCreateInstance',
    'passive.root_uia.CoInitializeEx',
    'passive.root_uia.CoUninitialize',
    'passive.root_uia.VariantClear',
    'passive.root_uia.typed_variant_bool_required.01',
    'passive.root_uia.uia_automation_unavailable.01',
    'passive.root_uia.uia_root_unavailable.01',
    'passive.root_uia.unclassified',
    'passive.root_uia.unsupported_root_property.01',
    'passive.signer.mapping',
    'passive.trust.close',
    'passive.uia.cleanup',
    'passive.uia.control_type_id.clear',
    'passive.uia.control_type_id.read',
    'passive.uia.control_type_id.variant_bool',
    'passive.uia.control_type_id.variant_type',
    'passive.uia.create',
    'passive.uia.enabled.clear',
    'passive.uia.enabled.read',
    'passive.uia.enabled.variant_bool',
    'passive.uia.enabled.variant_type',
    'passive.uia.from_handle',
    'passive.uia.initialize',
    'passive.uia.method_read',
    'passive.uia.is_dialog.clear',
    'passive.uia.is_dialog.read',
    'passive.uia.is_dialog.variant_bool',
    'passive.uia.is_dialog.variant_type',
    'passive.uia.is_modal.clear',
    'passive.uia.is_modal.read',
    'passive.uia.is_modal.variant_bool',
    'passive.uia.is_modal.variant_type',
    'passive.uia.keyboard_focus.clear',
    'passive.uia.keyboard_focus.read',
    'passive.uia.keyboard_focus.variant_bool',
    'passive.uia.keyboard_focus.variant_type',
    'passive.uia.native_hwnd.clear',
    'passive.uia.native_hwnd.read',
    'passive.uia.native_hwnd.variant_bool',
    'passive.uia.native_hwnd.variant_type',
    'passive.uia.offscreen.clear',
    'passive.uia.offscreen.read',
    'passive.uia.offscreen.variant_bool',
    'passive.uia.offscreen.variant_type',
    'passive.uia.pid.clear',
    'passive.uia.pid.read',
    'passive.uia.pid.variant_bool',
    'passive.uia.pid.variant_type',
    'passive.uia.release_automation',
    'passive.uia.release_element',
    'passive.uia.uninitialize',
    'passive.uia.window_pattern.clear',
    'passive.uia.window_pattern.read',
    'passive.uia.window_pattern.variant_bool',
    'passive.uia.window_pattern.variant_type',
    'passive.validate.context.01',
    'passive.validate.context.02',
    'passive.validate.context.03',
    'passive.validate.context.04',
    'passive.validate.identity.01',
    'passive.validate.identity.02',
    'passive.validate.identity.03',
    'passive.validate.identity.04',
    'passive.validate.coverage.01',
    'passive.validate.coverage.02',
    'passive.validate.coverage.03',
    'passive.validate.coverage.04',
    'passive.validate.coverage.05',
    'passive.validate.schema.01',
    'passive.validate.schema.02',
    'passive.validate.signer_error.01',
    'passive.validate.signer_error.02',
    'passive.validate.signer.01',
    'passive.validate.signer.02',
    'passive.validate.signer.03',
    'passive.validate.signer.04',
    'passive.validate.signer.05',
    'passive.validate.signer.06',
    'passive.validate.error.01',
    'passive.validate.error.02',
    'passive.validate.uia.01',
    'passive.validate.uia.02',
    'passive.validate.uia.03',
    'passive.validate.uia.04',
    'passive.validate.uia.05',
    'passive.validate.uia.06',
    'passive.validate.uia.07',
    'passive.validate.uia.08',
    'passive.validate.uia.09',
    'passive.validate.uia.10',
    'passive.validate.geometry.01',
    'passive.validate.geometry.02',
    'passive.validate.geometry.03',
    'passive.validate.geometry.04',
    'passive.validate.geometry.05',
    'passive.validate.geometry.06',
    'passive.validate.geometry.07',
    'passive.validate.geometry.08',
    'passive.validate.geometry.09',
    'passive.validate_evidence.unclassified',
    'passive.role.contract01',
    'passive.role.contract01.p01',
    'passive.role.contract01.p02',
    'passive.role.contract01.p03',
    'passive.role.contract01.p04',
    'passive.role.contract01.p05',
    'passive.role.contract01.p06',
    'passive.role.contract01.p07',
    'passive.role.contract01.p08',
    'passive.role.contract01.p09',
    'passive.role.contract01.p10',
    'passive.role.contract01.p11',
    'passive.role.contract02',
    'passive.role.contract02.p01',
    'passive.role.contract03',
    'passive.role.contract03.p01',
    'passive.role.contract03.p02',
    'passive.role.contract03.p03',
    'passive.role.contract03.p04',
    'passive.role.contract03.p05',
    'passive.role.contract04',
    'passive.role.contract04.p01',
    'passive.role.contract05',
    'passive.role.contract05.p01',
    'passive.role.contract05.p02',
    'passive.role.contract05.p03',
    'passive.role.contract05.p04',
    'passive.role.contract05.p05',
    'passive.role.contract06',
    'passive.role.contract06.p01',
    'passive.role.contract06.p02',
    'passive.role.contract06.p03',
    'passive.role.contract06.p04',
    'passive.role.contract06.p05',
    'passive.role.contract06.p06',
    'passive.role.contract06.p07',
    'passive.role.contract06.p08',
    'passive.role.contract07',
    'passive.role.contract07.p01',
    'passive.role.contract07.p02',
    'passive.role.contract07.p03',
    'passive.role.contract07.p04',
    'passive.role.contract07.p05',
    'passive.role.contract08',
    'passive.role.contract08.p01',
    'passive.role.contract08.p02',
    'passive.role.contract09',
    'passive.role.contract09.p01',
    'passive.role.contract09.p02',
    'passive.role.contract10',
    'passive.role.contract10.p01',
    'passive.role.contract10.p02',
    'passive.role.contract10.p03',
    'passive.role.contract10.p04',
    'passive.role.contract10.p05',
    'passive.role.contract10.p06',
    'passive.role.contract11',
    'passive.role.contract11.p01',
    'passive.role.contract11.p02',
    'passive.role.contract11.p03',
    'passive.role.contract12',
    'passive.role.contract12.p01',
    'passive.role.contract12.p02',
    'passive.role.contract12.p03',
    'passive.role.contract12.p04',
    'passive.role.contract12.p05',
    'passive.role.contract12.p06',
    'passive.role.contract12.p07',
}


class PassivePredicateFailure(RuntimeError):
    def __init__(self, code, message=None, exc=None):
        if not isinstance(code, str) or code not in PREDICATES:
            raise ValueError("Fixed passive predicate required")
        self.code, self.original = code, exc
        self.cleanup = []
        super().__init__(message or code)


def native_call(code, action):
    try:
        return action()
    except PassivePredicateFailure:
        raise
    except Exception as exc:
        raise PassivePredicateFailure(code, exc=exc) from None


def diagnostic_condition(code, action):
    return native_call(code, action)


def diagnostic_stage(code):
    def decorate(action):
        def wrapped(*args, **kwargs):
            return native_call(code, lambda: action(*args, **kwargs))
        return wrapped
    return decorate


def cleanup_failure(primary, code, action):
    try:
        return native_call(code, action)
    except PassivePredicateFailure as exc:
        if primary is None:
            raise
        primary.cleanup.append(exc.code)
        return None


def failure(exc):
    original = exc.original if isinstance(exc, PassivePredicateFailure) else exc
    number = getattr(original, "winerror", None) or getattr(original, "errno", None)
    number = number if type(number) is int and -(2**31) <= number < 2**32 else 0
    result = {"kind": "NativeFailure", "hresult": f"0x{number & 0xffffffff:08x}"}
    if isinstance(exc, PassivePredicateFailure):
        result["predicate"] = exc.code
        if exc.cleanup:
            result["cleanup"] = sorted(set(exc.cleanup))
    return result


PREDICATES.update({"passive.role.operation", "passive.descendants.walker", "passive.descendants.navigate",
                   "passive.descendants.release", "passive.descendants.budget", "passive.descendants.limit",
                   "passive.descendants.warning_or_unknown", "passive.descendants.schema"})
PREDICATES.update(f"passive.uia.{key}.{suffix}" for key in PROPERTIES for suffix in ("check", "unsupported"))
PREDICATES.update(f"passive.private_name.{suffix}" for suffix in ("read", "check", "type", "size", "clear", "encoding", "binding"))
PREDICATES.update(f"passive.private_title.{suffix}" for suffix in ("read", "size", "changed"))


def canonical_unknown(uia, key):
    error = uia.get("property_errors", {}).get(key, {})
    return (uia.get(key) is None and error.get("predicate") == f"passive.uia.{key}.unsupported"
            and not error.get("cleanup") and error.get("hresult") == "0x00000000")


def root_nonmodal(uia, *, allow_unsupported=False, allow_nonwindow_unknown=False, diagnostics=None):
    nonwindow = (type(uia.get("control_type_id")) is int and 50000 <= uia["control_type_id"] <= 50040
                 and uia["control_type_id"] != 50032
                 and (uia.get("window_pattern") is False or canonical_unknown(uia, "window_pattern")))
    unknown_dialog = allow_unsupported and allow_nonwindow_unknown and nonwindow and canonical_unknown(uia, "is_dialog")
    if (background_component(diagnostics, "root-uia-error", "error" in uia, reject=True)
            or background_component(diagnostics, "root-dialog", not (uia.get("is_dialog") is False or unknown_dialog), reject=True)):
        return False
    allowed = {"window_pattern", "is_modal", "offscreen"}
    if nonwindow and allow_nonwindow_unknown:
        allowed |= {"is_dialog", "native_hwnd"}
    permitted = ({key for key in allowed if canonical_unknown(uia, key)} if allow_unsupported else set())
    if background_component(diagnostics, "root-property-errors", set(uia.get("property_errors", {})) - permitted, reject=True):
        return False
    pattern, modal = uia.get("window_pattern"), uia.get("is_modal")
    if pattern is True:
        return background_component(diagnostics, "root-modal", modal is False)
    return background_component(diagnostics, "root-window-pattern", (pattern is False or allow_unsupported and canonical_unknown(uia, "window_pattern"))) and background_component(
            diagnostics, "root-modal", (modal is False or allow_unsupported and canonical_unknown(uia, "is_modal")))


def validate_descendant_scan(value):
    base = {"view", "complete", "nodes", "depth", "sha256", "warning"}
    if (not isinstance(value, dict) or not base <= set(value) <= base | {"input_policy"}
            or ("input_policy" in value and value["input_policy"] != "no-global-input")
            or value["view"] != "raw" or value["complete"] is not True or type(value["warning"]) is not bool
            or type(value["nodes"]) is not int or not 0 <= value["nodes"] <= 128
            or type(value["depth"]) is not int or not 0 <= value["depth"] <= 8
            or not isinstance(value["sha256"], str) or re.fullmatch(r"[0-9a-f]{64}", value["sha256"]) is None):
        raise PassivePredicateFailure("passive.descendants.schema")


def clear_descendants(uia, *, operation_scope=None, diagnostics=None):
    try:
        validate_descendant_scan(uia.get("descendant_scan"))
    except PassivePredicateFailure:
        background_component(diagnostics, "descendant-schema", False)
        return False
    if background_component(diagnostics, "descendant-warning", uia["descendant_scan"]["warning"] is not False, reject=True):
        return False
    if operation_scope in NO_GLOBAL_INPUT_SCOPES:
        body = uia.get("body", {})
        return (background_component(diagnostics, "descendant-input-policy", uia["descendant_scan"].get("input_policy") == "no-global-input")
                and background_component(diagnostics, "body-incomplete", body.get("complete") is True)
                and background_component(diagnostics, "body-warning", body.get("warning_text") is False))
    return background_component(diagnostics, "descendant-input-policy", "input_policy" not in uia["descendant_scan"])


def bounded_private_text(text):
    """Private diagnostic strings are bounded before serialization; never truncate silently."""
    if not isinstance(text, str):
        raise PassivePredicateFailure("passive.private_name.type")
    try:
        units, size = len(text.encode("utf-16-le")) // 2, len(text.encode("utf-8"))
    except UnicodeError as exc:
        raise PassivePredicateFailure("passive.private_name.encoding", exc=exc) from None
    if units > 512 or size > 2048:
        raise PassivePredicateFailure("passive.private_name.size")
    return {"text": text, "utf16_units": units, "utf8_bytes": size}


def descendant_rejection_facts(value, owner_pid, *, operation_scope=None):
    """Every disjunct of the unchanged fail-closed child contract, without captions."""
    facts = {"owner_valid": type(owner_pid) is int and owner_pid > 0,
            "owner_matches": value.get("pid") == owner_pid,
            "control_known": type(value.get("control_type_id")) is int and 50000 <= value["control_type_id"] <= 50040,
            "nonmodal": root_nonmodal(value, allow_unsupported=True, allow_nonwindow_unknown=operation_scope in NO_GLOBAL_INPUT_SCOPES),
            "dialog_true": value.get("is_dialog") is True, "modal_true": value.get("is_modal") is True,
            "window_control": value.get("control_type_id") == 50032,
            "focus_clear": value.get("keyboard_focus") is False}
    if operation_scope is not None:
        facts["focus_relevant"] = operation_scope not in NO_GLOBAL_INPUT_SCOPES
    return facts


NO_GLOBAL_INPUT_SCOPES = {"silent-install", "login-visibility", "read-only"}
PREDICATES.update({"passive.body.schema", "passive.body.name", "passive.body.geometry", "passive.body.limit",
                   "passive.body.warning", "passive.body.unknown", "passive.body.release", "passive.body.binding"})
PREDICATES.update(f"passive.body.geometry.{suffix}" for suffix in ("read", "check", "type", "bounds", "element", "clear"))


def warning_text(text):
    return re.search(r"\b(?:warning|error|failed|failure|security alert|user account control|do you want to allow|"
                     r"windows protected|blocked|temporary paging file|restart required)\b", text, re.IGNORECASE) is not None


def canonical_unsupported_name(value):
    """Unknown Name, with native S_OK witnesses; never empty text or a failure."""
    return (type(value) is dict and set(value) == {"state", "variant_tag", "read_hresult", "check_hresult",
            "check_bool", "clear_hresult", "bstr_units"}
            and value["state"] == "unsupported" and type(value["variant_tag"]) is int
            and value["variant_tag"] == 13 and type(value["check_bool"]) is int and value["check_bool"] == 1
            and value["bstr_units"] is None
            and all(type(value[k]) is int and value[k] == 0 for k in ("read_hresult", "check_hresult", "clear_hresult")))


def baseline_body_role(name, path, context):
    """Finite selection only; actual trust and preexisting identity are separate gates."""
    image, windows = PureWindowsPath(path), PureWindowsPath(context["windows_directory"])
    if name == "#32770" and image == windows / "System32" / "SystemPropertiesPerformance.exe":
        return "performance"
    if image == windows / "Explorer.EXE":
        return {"Progman": "desktop", "Shell_TrayWnd": "taskbar"}.get(name)
    if (name == "CASCADIA_HOSTING_WINDOW_CLASS" and image.name.casefold() == "windowsterminal.exe"
            and image.parent.parent == PureWindowsPath(context["program_files"]) / "WindowsApps"
            and re.fullmatch(r"Microsoft\.WindowsTerminal_\d+\.\d+\.\d+\.\d+_x64__8wekyb3d8bbwe",
                             image.parent.name, re.IGNORECASE)):
        return "terminal"
    return None


def scoped_name_unknown(row, owner_pid, baseline_role):
    """Missing Name is coverage only for classified nonWindow baseline controls.

    This is operation applicability, never a claim that the provider conforms or
    that unseen text is empty/benign. Positive text and action assertions remain
    separate. No UI action is performed by this structural scanner.
    """
    from scripts.cloud_windows_uia_contracts import SCOPED_NAME_COVERAGE_TYPES
    if baseline_role not in {"performance", "desktop", "taskbar", "terminal"}:
        return False
    facts = descendant_rejection_facts(row["properties"] | {"property_errors": row["property_errors"]},
                                       owner_pid, operation_scope="read-only")
    kind = row["properties"].get("control_type_id")
    return ((kind in SCOPED_NAME_COVERAGE_TYPES or kind == 50025 and baseline_role == "terminal")
            and canonical_unsupported_name(row["name"])
            and (row["geometry"].get("state") == "measured" or scoped_geometry_unknown(row, owner_pid, baseline_role))
            and all(facts[k] for k in ("owner_valid", "owner_matches", "control_known", "nonmodal"))
            and not any(facts[k] for k in ("dialog_true", "modal_true", "window_control"))
            and row["properties"].get("window_pattern") is not True)


def scoped_geometry_unknown(row, owner_pid, baseline_role):
    """NotSupported geometry is coverage only for an offscreen OS baseline leaf."""
    if baseline_role not in {"desktop", "taskbar", "terminal"}:
        return False
    box = row["geometry"]
    fields = {"state", "variant_tag", "read_hresult", "check_hresult", "check_bool", "clear_hresult", "error"}
    facts = descendant_rejection_facts(row["properties"] | {"property_errors": row["property_errors"]},
                                       owner_pid, operation_scope="read-only")
    return (type(box) is dict and set(box) == fields and box["state"] == "unavailable"
            and type(box["variant_tag"]) is int and box["variant_tag"] == 13
            and type(box["check_bool"]) is int and box["check_bool"] == 1
            and all(type(box[k]) is int and box[k] == 0 for k in ("read_hresult", "check_hresult", "clear_hresult"))
            and box["error"] == {"kind": "NativeFailure", "hresult": "0x00000000", "predicate": "passive.body.geometry.type"}
            and row["properties"].get("offscreen") is True
            and row["properties"].get("window_pattern") is not True
            and all(facts[k] for k in ("owner_valid", "owner_matches", "control_known", "nonmodal"))
            and not any(facts[k] for k in ("dialog_true", "modal_true", "window_control")))


def partial_baseline_coverage(uia, owner_pid, baseline_role, *, diagnostics=None):
    """Classify canonical nonapplicability, never complete an uncaptured suffix.

    Called only after finite root identity/trust checks for no-global-input work.
    Original partial body/errors remain telemetry; visible top-level roots and
    secure desktop are checked independently. No claim of unseen warning absence.
    """
    if background_component(diagnostics, "coverage-role", baseline_role not in {"desktop", "taskbar", "terminal"}, reject=True):
        return False
    body = uia.get("body", {})
    rows, error = body.get("rows"), body.get("error")
    if (background_component(diagnostics, "coverage-partial-body", body.get("complete") is not False, reject=True)
            or background_component(diagnostics, "coverage-baseline-role", body.get("baseline_role") != baseline_role, reject=True)
            or background_component(diagnostics, "coverage-warning", body.get("warning_text") is not False, reject=True)
            or background_component(diagnostics, "coverage-rows-type", type(rows) is not list, reject=True)
            or background_component(diagnostics, "coverage-rows-empty", not rows, reject=True)
            or background_component(diagnostics, "coverage-descendant-warning", uia.get("descendant_scan", {}).get("warning") is True, reject=True)
            or background_component(diagnostics, "coverage-canonical-error", error not in [{"kind": "NativeFailure", "hresult": "0x00000000", "predicate": code}
                             for code in ("passive.body.name", "passive.body.geometry")], reject=True)
            or background_component(diagnostics, "coverage-uia-error-binding", uia.get("error") != error, reject=True)):
        return False
    for row in rows:
        facts = descendant_rejection_facts(row["properties"] | {"property_errors": row["property_errors"]},
                                           owner_pid, operation_scope="read-only")
        if (not all(background_component(diagnostics, "coverage-" + k.replace("_", "-"), facts[k]) for k in ("owner_valid", "owner_matches", "control_known", "nonmodal"))
                or any(background_component(diagnostics, "coverage-" + k.replace("_", "-"), facts[k], reject=True) for k in ("dialog_true", "modal_true", "window_control"))
                or background_component(diagnostics, "coverage-name", not (row["name"].get("state") == "measured" and not warning_text(row["name"]["text"])
                        or scoped_name_unknown(row, owner_pid, baseline_role)), reject=True)
                or background_component(diagnostics, "coverage-geometry", not (row["geometry"].get("state") == "measured" or scoped_geometry_unknown(row, owner_pid, baseline_role)), reject=True)):
            return False
    last = rows[-1]
    return (background_component(diagnostics, "coverage-last-name", scoped_name_unknown(last, owner_pid, baseline_role)) if error["predicate"] == "passive.body.name"
            else background_component(diagnostics, "coverage-last-geometry", scoped_geometry_unknown(last, owner_pid, baseline_role)))


def validate_private_body(uia, owner_pid, error):
    """Bounded private scalar witnesses, preserving failures without trusting them."""
    def require(condition):
        if not condition:
            raise PassivePredicateFailure("passive.body.schema")
    def integer(value, low=-(2**31), high=2**31):
        return type(value) is int and low <= value < high
    def name(value):
        numeric = {"variant_tag", "read_hresult", "check_hresult", "check_bool", "clear_hresult", "bstr_units"}
        require(type(value) is dict and value.get("state") in {"measured", "unsupported", "unavailable", "not_read"}
                and set(value) <= numeric | {"state", "error", "reason", "text", "utf16_units", "utf8_bytes"})
        if value["state"] == "measured":
            measured = bounded_private_text(value.get("text"))
            require(set(value) == numeric | {"state", *measured}
                    and all(type(value.get(k)) is type(v) and value.get(k) == v for k, v in measured.items())
                    and value["variant_tag"] == 8 and value["check_bool"] == 0
                    and value["bstr_units"] == measured["utf16_units"]
                    and all(integer(value[k], 0) for k in ("read_hresult", "check_hresult", "clear_hresult")))
        elif value["state"] == "unsupported":
            require(canonical_unsupported_name(value))
        else:
            require(not {"text", "utf16_units", "utf8_bytes"} & set(value))
            require(set(value) in ({"state", "reason"}, {"state", "reason", "error"})
                    if value["state"] == "not_read" else set(value) == numeric | {"state", "error"})
            require(value.get("reason") in {"unbound_root", "changed_binding", "foreign_or_unknown_owner"}
                    if value["state"] == "not_read" else error(value.get("error")))
        require(all(value[k] is None or integer(value[k], 0, 2**16 if k == "variant_tag" else 2**32) if k in {"variant_tag", "bstr_units"}
                    else value[k] is None or integer(value[k]) for k in numeric & set(value)))
        require("error" not in value or error(value["error"]))
    if "private_name" in uia:
        name(uia["private_name"])
    body = uia["body"]
    require(type(body) is dict and set(body) - {"baseline_role", "text_complete", "geometry_complete"} in ({"schema", "complete", "input_policy", "warning_text", "rows"},
            {"schema", "complete", "input_policy", "warning_text", "rows", "error"})
            and body["schema"] == "costflow.private_uia_body.v1" and body["input_policy"] == "no-global-input"
            and type(body["complete"]) is bool and type(body["warning_text"]) is bool
            and type(body["rows"]) is list and len(body["rows"]) <= 128
            and ("error" not in body or error(body["error"])))
    require("baseline_role" not in body or body["baseline_role"] in {"performance", "desktop", "taskbar", "terminal"})
    require("text_complete" not in body or type(body["text_complete"]) is bool)
    require("geometry_complete" not in body or type(body["geometry_complete"]) is bool)
    total, warned = 0, False
    for row in body["rows"]:
        require(type(row) is dict and set(row) == {"depth", "properties", "property_errors", "name", "geometry"}
                and integer(row["depth"], 1, 9) and type(row["properties"]) is dict
                and set(row["properties"]) == set(PROPERTIES)
                and row["properties"]["pid"] == owner_pid
                and all(value is None or type(value) is PROPERTIES[key][1] for key, value in row["properties"].items())
                and type(row["property_errors"]) is dict and set(row["property_errors"]) <= set(PROPERTIES)
                and all(row["properties"][k] is None and error(v) for k, v in row["property_errors"].items()))
        name(row["name"])
        box = row["geometry"]
        fields = {"state", "variant_tag", "read_hresult", "check_hresult", "check_bool", "clear_hresult"}
        require(type(box) is dict and fields <= set(box) <= fields | {"rect", "error"}
                and box["state"] in {"measured", "unavailable"}
                and all(box[k] is None or integer(box[k], 0, 2**16) if k == "variant_tag"
                        else box[k] is None or integer(box[k]) for k in fields - {"state"}))
        if box["state"] == "measured":
            require(set(box) == fields | {"rect"} and box["variant_tag"] == 0x2005 and box["check_bool"] == 0
                    and all(integer(box[k], 0) for k in ("read_hresult", "check_hresult", "clear_hresult"))
                    and type(box["rect"]) is list and len(box["rect"]) == 4
                    and all(type(v) in {int, float} and math.isfinite(v) and -(2**31) < v < 2**31 for v in box["rect"])
                    and box["rect"][2] >= 0 and box["rect"][3] >= 0)
        else:
            require("rect" not in box and error(box.get("error")))
        if row["name"]["state"] == "measured":
            total += row["name"]["utf16_units"]
            warned |= warning_text(row["name"]["text"])
        if body["complete"]:
            facts = descendant_rejection_facts(row["properties"] | {"property_errors": row["property_errors"]}, owner_pid,
                                               operation_scope="read-only")
            require((box["state"] == "measured" or scoped_geometry_unknown(row, owner_pid, body.get("baseline_role")))
                    and (row["name"]["state"] == "measured" or scoped_name_unknown(row, owner_pid, body.get("baseline_role")))
                    and all(facts[key] for key in ("owner_valid", "owner_matches", "control_known", "nonmodal"))
                    and not any(facts[key] for key in ("dialog_true", "modal_true", "window_control")))
    require(total <= 4096 + 512 and body["warning_text"] == warned)
    text_complete = all(row["name"]["state"] == "measured" for row in body["rows"])
    require(body.get("text_complete", True) == text_complete)
    require(body.get("geometry_complete", all(row["geometry"]["state"] == "measured" for row in body["rows"]))
            == all(row["geometry"]["state"] == "measured" for row in body["rows"]))
    if body["complete"]:
        require(total <= 4096 and "error" not in body and "error" not in uia)
        validate_descendant_scan(uia.get("descendant_scan"))
        rows = [{**row["properties"], "depth": row["depth"]} for row in body["rows"]]
        require(uia["descendant_scan"]["warning"] == warned
                and uia["descendant_scan"].get("input_policy") == "no-global-input"
                and uia["descendant_scan"]["nodes"] == len(rows)
                and uia["descendant_scan"]["depth"] == max((row["depth"] for row in rows), default=0)
                and uia["descendant_scan"]["sha256"] == hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest())
    # Detailed rejection facts stay in private targeted mode; body rows contain the same typed properties.
    if "descendant_witness" in uia:
        witness = uia["descendant_witness"]
        require(type(witness) is dict and witness.get("state") in {"complete", "rejected", "unavailable"})
        if witness["state"] == "complete":
            require(set(witness) == {"state", "nodes"} and integer(witness["nodes"], 0, 129))
        else:
            require(set(witness) == {"state", "error"} and error(witness["error"]))


def benign_performance_body(uia, *, diagnostics=None):
    """A measured settings profile, never caption/path/signature or no-warning alone."""
    body, name = uia.get("body", {}), uia.get("private_name", {})
    if (background_component(diagnostics, "performance-body-complete", body.get("complete") is not True, reject=True)
            or background_component(diagnostics, "performance-body-warning", body.get("warning_text") is not False, reject=True)
            or background_component(diagnostics, "performance-name-measured", name.get("state") != "measured", reject=True)):
        return False
    if background_component(diagnostics, "performance-name-profile", name.get("text") not in {"Performance Options", "System Properties"}, reject=True):
        return False
    rows = body.get("rows", [])
    radio = {"Let Windows choose what's best for my computer", "Adjust for best appearance",
             "Adjust for best performance", "Custom:"}
    effects = {"Animate controls and elements inside windows", "Animate windows when minimizing and maximizing",
        "Animations in the taskbar", "Enable Peek", "Fade or slide menus into view", "Fade or slide ToolTips into view",
        "Fade out menu items after clicking", "Save taskbar thumbnail previews", "Show shadows under mouse pointer",
        "Show shadows under windows", "Show thumbnails instead of icons", "Show translucent selection rectangle",
        "Show window contents while dragging", "Slide open combo boxes", "Smooth edges of screen fonts",
        "Smooth-scroll list boxes", "Use drop shadows for icon labels on the desktop"}
    allowed = {50000: {"OK", "Cancel", "Apply"}, 50013: radio,
        50019: {"Visual Effects", "Advanced", "Data Execution Prevention"}, 50002: effects, 50007: effects,
        50008: {"", "Visual Effects"}, 50018: {"", "Performance Options"},
        50026: {"", "Visual Effects"}, 50033: {"", "Visual Effects", "Performance Options"},
        50020: {"Select the settings you want to use for the appearance and performance of Windows on this computer."}}
    from scripts.cloud_windows_uia_contracts import CONTROL_CONTRACTS
    labels = set()
    for row in rows:
        if row["name"].get("state") != "measured":
            kind = row["properties"]["control_type_id"]
            if (kind in allowed and CONTROL_CONTRACTS.get(kind, {}).get("kind") == "container"
                    and scoped_name_unknown(row, uia.get("pid"), body.get("baseline_role"))):
                continue  # Container Name contributes no positive content/label proof.
            # This profile is a text assertion, unlike ordinary baseline traversal.
            # Unknown action/item/text labels do not qualify its finite positive content.
            background_component(diagnostics, "performance-label-measured", False)
            return False
        kind, text = row["properties"]["control_type_id"], row["name"]["text"].replace("&", "").strip()
        if (background_component(diagnostics, "performance-label-profile", text not in allowed.get(kind, set()), reject=True)
                or background_component(diagnostics, "performance-label-geometry", row["geometry"].get("state") != "measured", reject=True)):
            return False
        if text and background_component(diagnostics, "performance-label-dimensions", (row["geometry"]["rect"][2] <= 0 or row["geometry"]["rect"][3] <= 0), reject=True):
            return False
        labels.add((kind, text))
    return (background_component(diagnostics, "performance-required-controls", {(50000, "OK"), (50000, "Cancel"), (50000, "Apply"), (50019, "Visual Effects"),
             (50019, "Advanced"), (50019, "Data Execution Prevention")} <= labels)
            and background_component(diagnostics, "performance-required-radio", {(50013, text) for text in radio} <= labels)
            and background_component(diagnostics, "performance-required-effects", len({text for kind, text in labels if kind in {50002, 50007}}) >= 8))



def bounded_descendant_scan(root, owner_pid, first, sibling, read, release, budget, *, diagnostics=None, rejected_name=None, operation_scope=None, inspect_node=None):
    """Borrow root; own/release each returned COM element, including failed traversal."""
    if operation_scope in NO_GLOBAL_INPUT_SCOPES and inspect_node is None:
        raise PassivePredicateFailure("passive.body.unknown")
    rows, depth_seen = [], 0
    def present(node):
        return bool(getattr(node, "value", node))
    def visit(parent, depth):
        nonlocal depth_seen
        if not budget():
            raise PassivePredicateFailure("passive.descendants.budget")
        node = first(parent)
        while present(node):
            primary = None
            next_node = None
            try:
                if not budget() or len(rows) >= 128 or depth > 8:
                    raise PassivePredicateFailure("passive.descendants.limit")
                value = read(node)
                facts = descendant_rejection_facts(value, owner_pid, operation_scope=operation_scope)
                if inspect_node is not None and facts["owner_matches"]:
                    inspect_node(node, value, depth)
                if (not facts["owner_valid"] or not facts["owner_matches"] or not facts["control_known"]
                        or not facts["nonmodal"] or facts["dialog_true"] or facts["modal_true"]
                        or facts["window_control"] or not facts["focus_clear"] and facts.get("focus_relevant", True)):
                    if diagnostics is not None:
                        diagnostics.update(state="rejected", depth=depth, accepted_nodes=len(rows),
                            conditions=facts, properties={key: value.get(key) for key in PROPERTIES},
                            property_errors=value.get("property_errors", {}), variant_facts=value.get("variant_facts", {}))
                        if rejected_name is not None:
                            diagnostics["private_name"] = (rejected_name(node) if facts["owner_matches"] else
                                                           {"state": "not_read", "reason": "foreign_or_unknown_owner"})
                    raise PassivePredicateFailure("passive.descendants.warning_or_unknown")
                rows.append({key: value.get(key) for key in PROPERTIES} | {"depth": depth})
                depth_seen = max(depth_seen, depth)
                visit(node, depth + 1)
                next_node = sibling(node)
            except BaseException as exc:
                primary = exc
                raise
            finally:
                try:
                    native_call("passive.descendants.release", lambda node=node: release(node))
                except PassivePredicateFailure as exc:
                    if primary is None:
                        if present(next_node):
                            cleanup_failure(exc, "passive.descendants.release", lambda next_node=next_node: release(next_node))
                        raise
                    if isinstance(primary, PassivePredicateFailure):
                        primary.cleanup.append(exc.code)
            node = next_node
    visit(root, 1)
    return {**({"input_policy": "no-global-input"} if operation_scope in NO_GLOBAL_INPUT_SCOPES else {}),
            "view": "raw", "complete": True, "nodes": len(rows), "depth": depth_seen,
            "sha256": hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            "warning": False}


@diagnostic_stage("passive.root_uia.unclassified")
def root_uia(hwnd, *, diagnostic_details=False, scan_descendants=False, deadline=None,
             private_diagnostic=False, private_root_text=False, private_owner_pid=None, private_binding_check=None, operation_scope=None, collect_body=False, baseline_role=None):
    """Fixed typed properties; private target mode adds bounded Name getters only."""
    diagnostic_details = diagnostic_details or private_diagnostic or collect_body
    class Record(ctypes.Structure):
        _fields_ = [("record", ctypes.c_void_p), ("info", ctypes.c_void_p)]

    class Data(ctypes.Union):
        _fields_ = [("number", ctypes.c_int32), ("boolean", ctypes.c_int16), ("record", Record), ("wide", ctypes.c_int64), ("real", ctypes.c_double), ("bstr", ctypes.c_void_p)]

    class Variant(ctypes.Structure):
        _fields_ = [("vt", ctypes.c_uint16), ("reserved", ctypes.c_uint16 * 3), ("data", Data)]

    class BorrowedVariant(ctypes.Structure):
        # ctypes does not support unions by value. This flat ABI-equivalent
        # structure borrows the live bytes; only the original VARIANT owns them.
        _fields_ = [("vt", ctypes.c_uint16), ("reserved", ctypes.c_uint16 * 3),
                    ("payload", ctypes.c_uint64 * (2 if ctypes.sizeof(ctypes.c_void_p) == 8 else 1))]

    if (ctypes.sizeof(BorrowedVariant) != ctypes.sizeof(Variant)
            or ctypes.alignment(BorrowedVariant) != 8 or BorrowedVariant.payload.offset != 8):
        raise PassivePredicateFailure("passive.root_uia.variant_abi")
    if (ctypes.sizeof(Variant) != (24 if ctypes.sizeof(ctypes.c_void_p) == 8 else 16)
            or ctypes.alignment(Variant) != 8 or Variant.vt.offset != 0 or Variant.data.offset != 8):
        raise PassivePredicateFailure("passive.root_uia.variant_abi")

    def method(pointer, slot, result, *args):
        table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *args)(table[slot])

    def checked(code, action):
        hr = native_call(code, action)
        if type(hr) is not int or not -(2**31) <= hr < 2**31:
            raise PassivePredicateFailure(code)
        if hr < 0:
            raise PassivePredicateFailure(code, exc=OSError(hr & 0xffffffff, "Native UIA read failed"))
        return hr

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
    if private_diagnostic or collect_body:
        auto.SysStringLen.argtypes, auto.SysStringLen.restype = [ctypes.c_void_p], ctypes.c_uint32
    automation, element = ctypes.c_void_p(), ctypes.c_void_p()
    result = {"root_only": True, **{k: None for k in PROPERTIES}, "property_errors": {}}
    if diagnostic_details:
        result["variant_facts"] = {}
    def read_properties(element):
        result = {"root_only": True, **{k: None for k in PROPERTIES}, "property_errors": {}}
        if diagnostic_details:
            result["variant_facts"] = {}
        read = native_call("passive.uia.method_read", lambda: method(element, 11, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.POINTER(Variant)))
        check_supported = (native_call("passive.uia.check_method", lambda: method(automation, 53, ctypes.c_int32,
                            BorrowedVariant, ctypes.POINTER(ctypes.c_int32))) if diagnostic_details else None)
        for key, (identifier, kind) in PROPERTIES.items():
            value = Variant()
            facts = {"variant_tag": None, "read_hresult": None, "check_hresult": None, "check_bool": None,
                     "not_supported": None, "type_matches": False, "bool_valid": None, "typed_value": None,
                     "clear_hresult": None, "semantic": "unread"}
            if diagnostic_details:
                result["variant_facts"][key] = facts
            def remember(action, field, facts=facts):
                hr = action()
                facts[field] = hr if type(hr) is int and -(2**31) <= hr < 2**31 else None
                return hr
            property_failure = None
            try:
                checked(f"passive.uia.{key}.read", lambda identifier=identifier, value=value: remember(
                    lambda: read(element, identifier, 1, ctypes.byref(value)), "read_hresult"))
                facts.update(variant_tag=int(value.vt), type_matches=value.vt == (3 if kind is int else 11),
                             bool_valid=value.data.boolean in (0, -1) if kind is bool and value.vt == 11 else None,
                             semantic="wrong-type")
                if check_supported is not None:
                    supported = ctypes.c_int32()
                    facts["semantic"] = "check-failed"
                    borrowed = BorrowedVariant.from_buffer_copy(value)
                    def check_result(borrowed=borrowed, supported=supported, facts=facts):
                        hr = check_supported(automation, borrowed, ctypes.byref(supported))
                        facts["check_bool"] = int(supported.value)
                        return hr
                    checked(f"passive.uia.{key}.check", lambda: remember(check_result, "check_hresult"))
                    facts["not_supported"] = bool(supported.value)
                    if facts["not_supported"]:
                        facts["semantic"] = "unsupported"
                        raise PassivePredicateFailure(f"passive.uia.{key}.unsupported")
                    facts["semantic"] = "wrong-type"
                if diagnostic_condition(f"passive.uia.{key}.variant_type", lambda kind=kind, value=value: (value.vt != (3 if kind is int else 11))):
                    raise PassivePredicateFailure(f"passive.uia.{key}.variant_type", 'Unsupported root property')
                if diagnostic_condition(f"passive.uia.{key}.variant_bool", lambda kind=kind, value=value: (kind is bool and value.data.boolean not in (0, -1))):
                    raise PassivePredicateFailure(f"passive.uia.{key}.variant_bool", 'Typed VARIANT_BOOL required')
                result[key] = int(value.data.number) if kind is int else bool(value.data.boolean)
                facts["typed_value"] = result[key] if key not in {"pid", "native_hwnd"} else None
                facts["semantic"] = "typed"
            except PassivePredicateFailure as exc:
                property_failure = exc
                if facts["read_hresult"] is None or facts["read_hresult"] < 0:
                    facts["semantic"] = "read-failed"
            finally:
                # Capture the tag before VariantClear can reset/free its union.
                if facts["variant_tag"] is None:
                    facts["variant_tag"] = int(value.vt)
                try:
                    checked(f"passive.uia.{key}.clear", lambda value=value: remember(
                        lambda: auto.VariantClear(ctypes.byref(value)), "clear_hresult"))
                except PassivePredicateFailure as exc:
                    if property_failure is None:
                        property_failure = exc
                    else:
                        property_failure.cleanup.append(exc.code)
                if property_failure is not None:
                    result[key] = None
                    result["property_errors"][key] = failure(property_failure)
        return result

    if collect_body:
        auto.SafeArrayGetDim.argtypes, auto.SafeArrayGetDim.restype = [ctypes.c_void_p], ctypes.c_uint32
        for function in (auto.SafeArrayGetLBound, auto.SafeArrayGetUBound):
            function.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_int32)]
            function.restype = ctypes.c_int32
        auto.SafeArrayGetElement.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int32), ctypes.c_void_p]
        auto.SafeArrayGetElement.restype = ctypes.c_int32

    def private_rectangle(node):
        value, primary = Variant(), None
        answer = {"state": "unavailable", "variant_tag": None, "read_hresult": None,
                  "check_hresult": None, "check_bool": None, "clear_hresult": None}
        def remember(action, field):
            hr = action()
            answer[field] = hr
            return hr
        try:
            checked("passive.body.geometry.read", lambda: remember(lambda: method(node, 11, ctypes.c_int32,
                ctypes.c_int32, ctypes.c_int32, ctypes.POINTER(Variant))(node, 30001, 1, ctypes.byref(value)), "read_hresult"))
            answer["variant_tag"] = int(value.vt)
            supported = ctypes.c_int32()
            def check_support():
                hr = method(automation, 53, ctypes.c_int32, BorrowedVariant, ctypes.POINTER(ctypes.c_int32))(
                    automation, BorrowedVariant.from_buffer_copy(value), ctypes.byref(supported))
                answer["check_bool"] = int(supported.value)
                return hr
            checked("passive.body.geometry.check", lambda: remember(check_support, "check_hresult"))
            if supported.value or value.vt != 0x2005 or not value.data.bstr:
                raise PassivePredicateFailure("passive.body.geometry.type")
            if auto.SafeArrayGetDim(value.data.bstr) != 1:
                raise PassivePredicateFailure("passive.body.geometry.bounds")
            low, high = ctypes.c_int32(), ctypes.c_int32()
            checked("passive.body.geometry.bounds", lambda: auto.SafeArrayGetLBound(value.data.bstr, 1, ctypes.byref(low)))
            checked("passive.body.geometry.bounds", lambda: auto.SafeArrayGetUBound(value.data.bstr, 1, ctypes.byref(high)))
            if low.value != 0 or high.value != 3:
                raise PassivePredicateFailure("passive.body.geometry.bounds")
            rect = []
            for index in range(4):
                coordinate, offset = ctypes.c_double(), ctypes.c_int32(index)
                checked("passive.body.geometry.element", lambda coordinate=coordinate, offset=offset: auto.SafeArrayGetElement(
                    value.data.bstr, ctypes.byref(offset), ctypes.byref(coordinate)))
                if not math.isfinite(coordinate.value) or not -(2**31) < coordinate.value < 2**31:
                    raise PassivePredicateFailure("passive.body.geometry.bounds")
                rect.append(coordinate.value)
            if rect[2] < 0 or rect[3] < 0:
                raise PassivePredicateFailure("passive.body.geometry.bounds")
            answer.update(state="measured", rect=rect)
        except Exception as exc:
            primary = exc if isinstance(exc, PassivePredicateFailure) else PassivePredicateFailure("passive.body.geometry", exc=exc)
        finally:
            answer["variant_tag"] = int(value.vt) if answer["variant_tag"] is None else answer["variant_tag"]
            try:
                checked("passive.body.geometry.clear", lambda: remember(lambda: auto.VariantClear(ctypes.byref(value)), "clear_hresult"))
            except PassivePredicateFailure as exc:
                if primary is None:
                    primary = exc
                else:
                    primary.cleanup.append(exc.code)
            if primary is not None:
                answer.pop("rect", None)
                answer.update(state="unavailable", error=failure(primary))
        return answer

    def private_name(element):
        # Name only: never UIA Value/Text patterns. BSTR length is measured before dereference.
        value, primary = Variant(), None
        answer = {"state": "unavailable", "variant_tag": None, "read_hresult": None,
                  "check_hresult": None, "check_bool": None, "clear_hresult": None, "bstr_units": None}
        def remember(action, key):
            hr = action()
            answer[key] = hr
            return hr
        try:
            checked("passive.private_name.read", lambda: remember(lambda: method(element, 11, ctypes.c_int32,
                ctypes.c_int32, ctypes.c_int32, ctypes.POINTER(Variant))(element, 30005, 1, ctypes.byref(value)), "read_hresult"))
            answer["variant_tag"] = int(value.vt)
            supported = ctypes.c_int32()
            def name_supported():
                hr = method(automation, 53, ctypes.c_int32, BorrowedVariant, ctypes.POINTER(ctypes.c_int32))(
                    automation, BorrowedVariant.from_buffer_copy(value), ctypes.byref(supported))
                answer["check_bool"] = int(supported.value)
                return hr
            checked("passive.private_name.check", lambda: remember(name_supported, "check_hresult"))
            if supported.value == 1 and value.vt == 13 and answer["read_hresult"] == answer["check_hresult"] == 0:
                answer["state"] = "unsupported"
                return answer  # finally still clears the owned VARIANT and records any failure.
            if supported.value or value.vt != 8:
                raise PassivePredicateFailure("passive.private_name.type")
            units = native_call("passive.private_name.size", lambda: auto.SysStringLen(value.data.bstr))
            answer["bstr_units"] = units
            if type(units) is not int or not 0 <= units <= 512:
                raise PassivePredicateFailure("passive.private_name.size")
            text = ctypes.wstring_at(value.data.bstr, units) if units else ""
            answer.update(bounded_private_text(text), state="measured")
        except Exception as exc:
            primary = exc if isinstance(exc, PassivePredicateFailure) else PassivePredicateFailure("passive.private_name.encoding", exc=exc)
        finally:
            answer["variant_tag"] = int(value.vt) if answer["variant_tag"] is None else answer["variant_tag"]
            try:
                checked("passive.private_name.clear", lambda: remember(lambda: auto.VariantClear(ctypes.byref(value)), "clear_hresult"))
            except PassivePredicateFailure as exc:
                if primary is None:
                    primary = exc
                else:
                    primary.cleanup.append(exc.code)
            if primary is None and answer["state"] == "unsupported" and answer["clear_hresult"] != 0:
                primary = PassivePredicateFailure("passive.private_name.clear")
            if primary is not None:
                for key in ("text", "utf16_units", "utf8_bytes"):
                    answer.pop(key, None)
                answer.update(state="unavailable", error=failure(primary))
        return answer

    initialized, primary = False, None
    try:
        checked("passive.uia.initialize", lambda: ole.CoInitializeEx(None, 2))
        initialized = True
        def guid(value):
            return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le)
        clsid, iid = guid("ff48dba4-60ef-4201-aa87-54103eef594e"), guid("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee")
        checked("passive.uia.create", lambda: ole.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(automation)))
        if diagnostic_condition('passive.root_uia.uia_automation_unavailable.01', lambda: (not automation.value)):
            raise PassivePredicateFailure('passive.root_uia.uia_automation_unavailable.01', 'UIA automation unavailable')
        checked("passive.uia.from_handle", lambda: method(automation, 6, ctypes.c_int32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
            automation, hwnd, ctypes.byref(element)))
        if diagnostic_condition('passive.root_uia.uia_root_unavailable.01', lambda: (not element.value)):
            raise PassivePredicateFailure('passive.root_uia.uia_root_unavailable.01', 'UIA root unavailable')
        result = read_properties(element)
        private_root_bound = (type(private_owner_pid) is int and result.get("pid") == private_owner_pid
                              and result.get("native_hwnd") == hwnd)
        def bound_name(node):
            if not private_root_bound:
                return {"state": "not_read", "reason": "unbound_root"}
            try:
                if private_binding_check is not None and private_binding_check() is not True:
                    raise PassivePredicateFailure("passive.private_name.binding")
            except Exception as exc:
                return {"state": "not_read", "reason": "changed_binding",
                        "error": failure(PassivePredicateFailure("passive.private_name.binding", exc=exc))}
            return private_name(node)
        if private_root_text:
            if not (private_diagnostic or collect_body):
                raise PassivePredicateFailure("passive.private_name.type")
            result["private_name"] = bound_name(element)
        if scan_descendants:
            if collect_body:
                result["body"] = {"schema": "costflow.private_uia_body.v1", "complete": False,
                                  "input_policy": "no-global-input", "warning_text": False, "rows": [], "text_complete": True,
                                  "geometry_complete": True}
                if baseline_role is not None:
                    if baseline_role not in {"performance", "desktop", "taskbar", "terminal"} or operation_scope not in NO_GLOBAL_INPUT_SCOPES:
                        raise PassivePredicateFailure("passive.body.binding")
                    result["body"]["baseline_role"] = baseline_role
                text_units = 0
            walker = ctypes.c_void_p()
            walker_primary = None
            try:
                checked("passive.descendants.walker", lambda: method(automation, 16, ctypes.c_int32,
                    ctypes.POINTER(ctypes.c_void_p))(automation, ctypes.byref(walker)))
                if not walker.value:
                    raise PassivePredicateFailure("passive.descendants.walker")
                def navigation(pointer, slot):
                    output = ctypes.c_void_p()
                    try:
                        checked("passive.descendants.navigate", lambda: method(walker, slot, ctypes.c_int32,
                            ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(walker, pointer, ctypes.byref(output)))
                        return output
                    except PassivePredicateFailure as exc:
                        if output.value:
                            cleanup_failure(exc, "passive.descendants.release", lambda: method(output, 2, ctypes.c_uint32)(output))
                        raise
                details = {} if private_diagnostic or collect_body else None
                if details is not None:
                    result["descendant_witness"] = details
                def inspect_node(node, value, depth):
                    nonlocal text_units
                    if not private_root_bound:
                        raise PassivePredicateFailure("passive.body.binding")
                    name = bound_name(node)
                    box = private_rectangle(node)
                    row = {"depth": depth, "properties": {key: value.get(key) for key in PROPERTIES},
                           "property_errors": value.get("property_errors", {}), "name": name, "geometry": box}
                    result["body"]["rows"].append(row)
                    if box.get("state") != "measured":
                        result["body"]["geometry_complete"] = False
                    if name.get("state") == "measured" and warning_text(name["text"]):
                        result["body"]["warning_text"] = True
                    if name.get("state") != "measured":
                        result["body"]["text_complete"] = False
                        if not scoped_name_unknown(row, result.get("pid"), baseline_role):
                            raise PassivePredicateFailure("passive.body.name")
                    else:
                        text_units += name["utf16_units"]
                    if text_units > 4096:
                        raise PassivePredicateFailure("passive.body.limit")
                    if box.get("state") != "measured" and not scoped_geometry_unknown(row, result.get("pid"), baseline_role):
                        raise PassivePredicateFailure("passive.body.geometry")
                    # Finish this same bounded readonly body after measured warning text.
                    # Complete characterization is needed to distinguish a notification from
                    # a settings/consent dialog. Admission still rejects either warning flag.
                result["descendant_scan"] = bounded_descendant_scan(element, result.get("pid"),
                    lambda node: navigation(node, 4), lambda node: navigation(node, 6), read_properties,
                    lambda node: native_call("passive.descendants.release", lambda: method(node, 2, ctypes.c_uint32)(node)),
                    lambda: deadline is not None and time.monotonic() < deadline,
                    diagnostics=details if private_diagnostic else None, rejected_name=bound_name if private_diagnostic else None,
                    operation_scope=operation_scope, inspect_node=inspect_node if collect_body else None)
                if details is not None:
                    details.update(state="complete", nodes=result["descendant_scan"]["nodes"])
                if collect_body:
                    result["body"]["complete"] = True
                    result["descendant_scan"]["warning"] = result["body"]["warning_text"]
            except Exception as exc:
                walker_primary = exc if isinstance(exc, PassivePredicateFailure) else PassivePredicateFailure("passive.root_uia.unclassified", exc=exc)
                if collect_body:
                    result["body"]["error"] = failure(walker_primary)
                if (private_diagnostic or collect_body) and "descendant_witness" in result:
                    result["descendant_witness"].setdefault("state", "unavailable")
                    result["descendant_witness"]["error"] = failure(walker_primary)
                raise walker_primary from None
            finally:
                if walker.value:
                    cleanup_failure(walker_primary, "passive.descendants.release", lambda: method(walker, 2, ctypes.c_uint32)(walker))
    except Exception as exc:
        primary = exc if isinstance(exc, PassivePredicateFailure) else PassivePredicateFailure("passive.root_uia.unclassified", exc=exc)
    finally:
        # Attempt every release even if an earlier release failed; preserve the first cause.
        for label, pointer in (("release_element", element), ("release_automation", automation)):
            if pointer.value:
                try:
                    native_call(f"passive.uia.{label}", lambda pointer=pointer: method(pointer, 2, ctypes.c_uint32)(pointer))
                except PassivePredicateFailure as exc:
                    if primary is None:
                        primary = exc
                    else:
                        primary.cleanup.append(exc.code)
        if initialized:
            try:
                native_call("passive.uia.uninitialize", ole.CoUninitialize)
            except PassivePredicateFailure as exc:
                if primary is None:
                    primary = exc
                else:
                    primary.cleanup.append(exc.code)
        if primary is not None:
            result["error"] = failure(primary)
            if "body" in result:
                result["body"].update(complete=False, error=failure(primary))
                if not private_diagnostic:
                    result["descendant_witness"] = {"state": "unavailable", "error": failure(primary)}
    return result


@diagnostic_stage("passive.geometry.unclassified")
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
              "dpi_awareness": None, "foreground": native_call('passive.geometry.GetForegroundWindow', lambda: api.GetForegroundWindow()) == hwnd, "geometry_errors": {}}
    rect, cloak = Rect(), ctypes.c_uint32()
    ok = native_call("passive.geometry.GetWindowRect", lambda: api.GetWindowRect(hwnd, ctypes.byref(rect)))
    if not ok:
        result["geometry_errors"]["rect"] = failure(PassivePredicateFailure("passive.geometry.rect_api",
            exc=OSError(getattr(ctypes, "get_last_error", lambda: 0)(), "Rectangle read failed")))
    elif rect.right < rect.left or rect.bottom < rect.top:
        result["geometry_errors"]["rect"] = failure(PassivePredicateFailure("passive.geometry.rect_order"))
    else:
        result["rect"] = [rect.left, rect.top, rect.right, rect.bottom]
    hr = native_call("passive.geometry.DwmGetWindowAttribute",
                     lambda: dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloak), ctypes.sizeof(cloak)))
    if hr < 0:
        result["geometry_errors"]["cloaked"] = failure(PassivePredicateFailure("passive.geometry.cloak_status", exc=OSError(hr, "Cloak read failed")))
    elif cloak.value & ~7:
        result["geometry_errors"]["cloaked"] = failure(PassivePredicateFailure("passive.geometry.cloak_bits"))
    else:
        result["cloaked"] = int(cloak.value)
    monitors, errors = [], []
    callback = ctypes.WINFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p,
                                 ctypes.POINTER(Rect), ctypes.c_ssize_t)

    @callback
    def collect(_monitor, _dc, bounds, _data):
        try:
            if len(monitors) >= 16:
                raise PassivePredicateFailure("passive.geometry.monitor_limit")
            if not bounds:
                raise PassivePredicateFailure("passive.geometry.monitor_pointer")
            measured = bounds.contents
            if measured.right <= measured.left or measured.bottom <= measured.top:
                raise PassivePredicateFailure("passive.geometry.monitor_order")
            monitors.append((measured.left, measured.top, measured.right, measured.bottom))
            return 1
        except Exception as exc:
            errors.append(exc if isinstance(exc, PassivePredicateFailure)
                          else PassivePredicateFailure("passive.geometry.monitor_callback", exc=exc))
            return 0

    api.EnumDisplayMonitors.argtypes = [ctypes.c_void_p, ctypes.c_void_p, callback, ctypes.c_ssize_t]
    api.EnumDisplayMonitors.restype = ctypes.c_int32
    complete = native_call("passive.geometry.EnumDisplayMonitors", lambda: api.EnumDisplayMonitors(None, None, collect, 0))
    problem = errors[0] if errors else (PassivePredicateFailure("passive.geometry.monitor_api") if not complete
              else PassivePredicateFailure("passive.geometry.monitor_empty") if not monitors
              else PassivePredicateFailure("passive.geometry.monitor_rect") if result["rect"] is None else None)
    if problem is not None:
        result["geometry_errors"]["screen_intersects"] = failure(problem)
    else:
        result["screen_intersects"] = any(max(rect.left, a) < min(rect.right, c)
                                           and max(rect.top, b) < min(rect.bottom, d) for a, b, c, d in monitors)
    awareness = native_call("passive.geometry.GetAwarenessFromDpiAwarenessContext", lambda: api.GetAwarenessFromDpiAwarenessContext(
        native_call("passive.geometry.GetThreadDpiAwarenessContext", api.GetThreadDpiAwarenessContext)))
    if type(awareness) is int and awareness in (0, 1, 2):
        result["dpi_awareness"] = awareness
    else:
        result["geometry_errors"]["dpi_awareness"] = failure(PassivePredicateFailure("passive.geometry.dpi_value"))
    return result


@diagnostic_stage("passive.microsoft_trust.unclassified")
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
    primary = None
    try:
        status = native_call('passive.microsoft_trust.WinVerifyTrust', lambda: lib.WinVerifyTrust(pointer(-1), ctypes.byref(action), ctypes.byref(data)))
        result["trusted"], result["status"] = status == 0, f"0x{status & 0xffffffff:08x}"
        if status == 0 and data.state:
            provider = native_call('passive.microsoft_trust.WTHelperProvDataFromStateData', lambda: lib.WTHelperProvDataFromStateData(data.state))
            signer = native_call('passive.microsoft_trust.WTHelperGetProvSignerFromChain', lambda: lib.WTHelperGetProvSignerFromChain(provider, 0, 0, 0)) if provider else None
            leaf = native_call('passive.microsoft_trust.WTHelperGetProvCertFromChain', lambda: lib.WTHelperGetProvCertFromChain(signer, 0)) if signer else None
            if diagnostic_condition('passive.microsoft_trust.native_signer_leaf_unavailable.01', lambda: (not leaf)):
                raise PassivePredicateFailure('passive.microsoft_trust.native_signer_leaf_unavailable.01', 'Native signer leaf unavailable')
            if diagnostic_condition('passive.microsoft_trust.native_signer_leaf_unavailable.02', lambda: (leaf.contents.size < ctypes.sizeof(ProviderCert))):
                raise PassivePredicateFailure('passive.microsoft_trust.native_signer_leaf_unavailable.02', 'Native signer leaf unavailable')
            if diagnostic_condition('passive.microsoft_trust.native_signer_leaf_unavailable.03', lambda: (not leaf.contents.cert)):
                raise PassivePredicateFailure('passive.microsoft_trust.native_signer_leaf_unavailable.03', 'Native signer leaf unavailable')
            cert = leaf.contents.cert
            if diagnostic_condition('passive.microsoft_trust.bounded_native_leaf_required.01', lambda: (not cert.contents.encoded)):
                raise PassivePredicateFailure('passive.microsoft_trust.bounded_native_leaf_required.01', 'Bounded native leaf required')
            if diagnostic_condition('passive.microsoft_trust.bounded_native_leaf_required.02', lambda: (not 0 < cert.contents.length <= 65536)):
                raise PassivePredicateFailure('passive.microsoft_trust.bounded_native_leaf_required.02', 'Bounded native leaf required')
            text, oid = ctypes.create_unicode_buffer(256), ctypes.create_string_buffer(b"2.5.4.10")
            count = native_call('passive.microsoft_trust.CertGetNameStringW', lambda: crypto.CertGetNameStringW(cert, 3, 0, ctypes.cast(oid, pointer), text, len(text)))
            if diagnostic_condition('passive.microsoft_trust.bounded_leaf_organization_required.01', lambda: (not 1 < count < len(text))):
                raise PassivePredicateFailure('passive.microsoft_trust.bounded_leaf_organization_required.01', 'Bounded leaf organization required')
            result["microsoft_leaf"] = text.value == "Microsoft Corporation"
            result["leaf_sha256"] = hashlib.sha256(ctypes.string_at(cert.contents.encoded, cert.contents.length)).hexdigest()
    except Exception as exc:
        primary = exc if isinstance(exc, PassivePredicateFailure) else PassivePredicateFailure("passive.microsoft_trust.unclassified", exc=exc)
        raise primary from None
    finally:
        data.action = 2
        try:
            closed = native_call("passive.trust.close", lambda: lib.WinVerifyTrust(pointer(-1), ctypes.byref(action), ctypes.byref(data)))
            result["state_closed"] = closed == 0
            if closed != 0 and primary is not None:
                primary.cleanup.append("passive.trust.close")
        except PassivePredicateFailure as exc:
            if primary is None:
                raise
            primary.cleanup.append(exc.code)
    return result


@diagnostic_stage("passive.native_context.unclassified")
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
    if diagnostic_condition('passive.native_context.actual_windows_directory_required.01', lambda: (not 0 < native_call('passive.native_context.GetWindowsDirectoryW', lambda: kernel.GetWindowsDirectoryW(windows, len(windows))) < len(windows))):
        raise PassivePredicateFailure('passive.native_context.actual_windows_directory_required.01', 'Actual Windows directory required')
    folder = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID("905e63b6-c1bf-494e-b29c-65b732d3d21a").bytes_le)
    pointer = ctypes.c_void_p()
    shell.SHGetKnownFolderPath.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                         ctypes.POINTER(ctypes.c_void_p)]
    shell.SHGetKnownFolderPath.restype = ctypes.c_int32
    ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole.CoTaskMemFree.restype = None
    primary = None
    try:
        if diagnostic_condition('passive.native_context.actual_programfiles_directory_required.01', lambda: (native_call('passive.native_context.SHGetKnownFolderPath', lambda: shell.SHGetKnownFolderPath(ctypes.byref(folder), 0, None, ctypes.byref(pointer))) != 0)):
            raise PassivePredicateFailure('passive.native_context.actual_programfiles_directory_required.01', 'Actual ProgramFiles directory required')
        if diagnostic_condition('passive.native_context.actual_programfiles_directory_required.02', lambda: (not pointer.value)):
            raise PassivePredicateFailure('passive.native_context.actual_programfiles_directory_required.02', 'Actual ProgramFiles directory required')
        program_files = ctypes.wstring_at(pointer)
    except Exception as exc:
        primary = exc if isinstance(exc, PassivePredicateFailure) else PassivePredicateFailure("passive.native_context.unclassified", exc=exc)
        raise primary from None
    finally:
        if pointer.value:
            cleanup_failure(primary, "passive.native_context.cleanup", lambda: ole.CoTaskMemFree(pointer))
    return {"shell_hwnd": int(native_call('passive.native_context.GetShellWindow', lambda: api.GetShellWindow()) or 0), "console_hwnd": int(native_call('passive.native_context.GetConsoleWindow', lambda: kernel.GetConsoleWindow()) or 0),
            "windows_directory": windows.value, "program_files": program_files}


@diagnostic_stage("passive.native_window.unclassified")
def native_window(hwnd, *, deadline=None, private_diagnostic=False, private_root_text=False, private_owner_pid=None, private_binding_check=None, operation_scope=None, collect_body=False, baseline_role=None):
    api = ctypes.WinDLL("user32", use_last_error=True, winmode=0x800)
    api.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int32]
    api.GetClassNameW.restype = ctypes.c_int32
    api.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    api.GetAncestor.restype = ctypes.c_void_p
    api.GetParent.argtypes = [ctypes.c_void_p]
    api.GetParent.restype = ctypes.c_void_p
    name = ctypes.create_unicode_buffer(256)
    if diagnostic_condition('passive.native_window.bounded_class_required.01', lambda: (not 0 < native_call('passive.native_window.GetClassNameW', lambda: api.GetClassNameW(hwnd, name, len(name))) < len(name) - 1)):
        raise PassivePredicateFailure('passive.native_window.bounded_class_required.01', 'Bounded class required')
    result = {"class": name.value if name.value in CLASSES else "other",
              "root_owner_hwnd": int(native_call('passive.native_window.GetAncestor', lambda: api.GetAncestor(hwnd, 3)) or 0),
              "parent_hwnd": int(native_call('passive.native_window.GetParent', lambda: api.GetParent(hwnd)) or 0)}
    try:
        measured_geometry = geometry(hwnd)
    except (OSError, RuntimeError) as exc:
        result["error"] = failure(exc)
        return result
    result.update(measured_geometry)
    try:
        interactive = result["class"] in {"Progman", "Shell_TrayWnd", "CASCADIA_HOSTING_WINDOW_CLASS"} or collect_body
        result["uia"] = root_uia(hwnd, diagnostic_details=True, scan_descendants=interactive, deadline=deadline,
                                private_diagnostic=private_diagnostic, private_root_text=private_root_text,
                                private_owner_pid=private_owner_pid, private_binding_check=private_binding_check,
                                operation_scope=operation_scope, collect_body=collect_body, baseline_role=baseline_role)
        if not private_diagnostic:
            result["uia"].pop("variant_facts", None)
    except (OSError, RuntimeError, AttributeError) as exc:
        result["uia"] = {"root_only": True, "property_errors": {},
                         **{k: None for k in PROPERTIES}, "error": failure(exc)}
    return result


@diagnostic_stage("passive.validate_evidence.unclassified")
def validate_evidence(evidence, windows, processes):
    """Exact scalar schema; provider strings/captions/raw errors cannot escape."""
    def integer(value, low=0, high=2**64):
        return type(value) is int and low <= value < high

    def error(value):
        return (isinstance(value, dict) and {"kind", "hresult"} <= set(value) <= {"kind", "hresult", "predicate", "cleanup"}
                and value["kind"] == "NativeFailure" and isinstance(value["hresult"], str)
                and re.fullmatch(r"0x[0-9a-f]{8}", value["hresult"])
                and ("predicate" not in value or isinstance(value["predicate"], str) and value["predicate"] in PREDICATES)
                and ("cleanup" not in value or isinstance(value["cleanup"], list) and 0 < len(value["cleanup"]) <= 16
                     and all(isinstance(code, str) and code in PREDICATES for code in value["cleanup"])))

    if diagnostic_condition('passive.validate.schema.01', lambda: (not isinstance(evidence, dict))):
        raise PassivePredicateFailure('passive.validate.schema.01', 'Exact passive observation required')
    if diagnostic_condition('passive.validate.schema.02', lambda: (set(evidence) not in ({"context", "windows", "signers"}, {"context", "windows", "signers", "catalogs"}))):
        raise PassivePredicateFailure('passive.validate.schema.02', 'Exact passive observation required')
    context = evidence["context"]
    if diagnostic_condition('passive.validate.context.01', lambda: (not isinstance(context, dict))):
        raise PassivePredicateFailure('passive.validate.context.01', 'Actual passive context required')
    if diagnostic_condition('passive.validate.context.02', lambda: (set(context) != {"shell_hwnd", "console_hwnd", "windows_directory", "program_files"})):
        raise PassivePredicateFailure('passive.validate.context.02', 'Actual passive context required')
    if diagnostic_condition('passive.validate.context.03', lambda: (any(not integer(context[k]) for k in ("shell_hwnd", "console_hwnd")))):
        raise PassivePredicateFailure('passive.validate.context.03', 'Actual passive context required')
    if diagnostic_condition('passive.validate.context.04', lambda: (any(not isinstance(context[k], str) or not 0 < len(context[k]) <= 1024
                   or not PureWindowsPath(context[k]).is_absolute() or any(ord(c) < 32 for c in context[k])
                   for k in ("windows_directory", "program_files")))):
        raise PassivePredicateFailure('passive.validate.context.04', 'Actual passive context required')
    rows, signers = evidence["windows"], evidence["signers"]
    if diagnostic_condition('passive.validate.coverage.01', lambda: (not isinstance(rows, dict))):
        raise PassivePredicateFailure('passive.validate.coverage.01', 'Exact passive HWND coverage required')
    if diagnostic_condition('passive.validate.coverage.02', lambda: (set(rows) != {key for key, w in windows.items() if w["visible"]})):
        raise PassivePredicateFailure('passive.validate.coverage.02', 'Exact passive HWND coverage required')
    if diagnostic_condition('passive.validate.coverage.03', lambda: (not isinstance(signers, dict))):
        raise PassivePredicateFailure('passive.validate.coverage.03', 'Exact passive HWND coverage required')
    if diagnostic_condition('passive.validate.coverage.04', lambda: (len(signers) > 32)):
        raise PassivePredicateFailure('passive.validate.coverage.04', 'Exact passive HWND coverage required')
    if diagnostic_condition('passive.validate.coverage.05', lambda: (set(signers) - set(processes))):
        raise PassivePredicateFailure('passive.validate.coverage.05', 'Exact passive HWND coverage required')
    for m in rows.values():
        base = {"class", "parent_hwnd", "root_owner_hwnd"}
        if diagnostic_condition('passive.validate.identity.01', lambda m=m: (not isinstance(m, dict))):
            raise PassivePredicateFailure('passive.validate.identity.01', 'Bounded passive identity required')
        if diagnostic_condition('passive.validate.identity.02', lambda base=base, m=m: (not base <= set(m))):
            raise PassivePredicateFailure('passive.validate.identity.02', 'Bounded passive identity required')
        if diagnostic_condition('passive.validate.identity.03', lambda m=m: (not isinstance(m["class"], str) or m["class"] not in CLASSES | {"other"})):
            raise PassivePredicateFailure('passive.validate.identity.03', 'Bounded passive identity required')
        if diagnostic_condition('passive.validate.identity.04', lambda m=m: (any(not integer(m[k]) for k in ("parent_hwnd", "root_owner_hwnd")))):
            raise PassivePredicateFailure('passive.validate.identity.04', 'Bounded passive identity required')
        if "error" in m:
            if diagnostic_condition('passive.validate.error.01', lambda base=base, m=m: (set(m) != base | {"error"})):
                raise PassivePredicateFailure('passive.validate.error.01', 'Fixed passive error required')
            if diagnostic_condition('passive.validate.error.02', lambda m=m: (not error(m["error"]))):
                raise PassivePredicateFailure('passive.validate.error.02', 'Fixed passive error required')
            continue
        if diagnostic_condition('passive.validate.geometry.01', lambda base=base, m=m: (set(m) != base | {"rect", "cloaked", "dpi_awareness", "screen_intersects", "foreground", "uia", "geometry_errors"})):
            raise PassivePredicateFailure('passive.validate.geometry.01', 'Typed native passive geometry required')
        if diagnostic_condition('passive.validate.geometry.02', lambda m=m: (m["rect"] is not None and (not isinstance(m["rect"], list) or len(m["rect"]) != 4
                    or any(not integer(x, -(2**31), 2**31) for x in m["rect"])
                    or m["rect"][2] < m["rect"][0] or m["rect"][3] < m["rect"][1]))):
            raise PassivePredicateFailure('passive.validate.geometry.02', 'Typed native passive geometry required')
        if diagnostic_condition('passive.validate.geometry.03', lambda m=m: (m["cloaked"] is not None and not integer(m["cloaked"], 0, 8))):
            raise PassivePredicateFailure('passive.validate.geometry.03', 'Typed native passive geometry required')
        if diagnostic_condition('passive.validate.geometry.04', lambda m=m: (m["dpi_awareness"] is not None and not integer(m["dpi_awareness"], 0, 3))):
            raise PassivePredicateFailure('passive.validate.geometry.04', 'Typed native passive geometry required')
        if diagnostic_condition('passive.validate.geometry.05', lambda m=m: (m["screen_intersects"] is not None and type(m["screen_intersects"]) is not bool)):
            raise PassivePredicateFailure('passive.validate.geometry.05', 'Typed native passive geometry required')
        if diagnostic_condition('passive.validate.geometry.06', lambda m=m: (type(m["foreground"]) is not bool)):
            raise PassivePredicateFailure('passive.validate.geometry.06', 'Typed native passive geometry required')
        if diagnostic_condition('passive.validate.geometry.07', lambda m=m: (not isinstance(m["geometry_errors"], dict))):
            raise PassivePredicateFailure('passive.validate.geometry.07', 'Typed native passive geometry required')
        if diagnostic_condition('passive.validate.geometry.08', lambda m=m: (set(m["geometry_errors"]) != {k for k in ("rect", "cloaked", "dpi_awareness", "screen_intersects") if m[k] is None})):
            raise PassivePredicateFailure('passive.validate.geometry.08', 'Typed native passive geometry required')
        if diagnostic_condition('passive.validate.geometry.09', lambda m=m: (any(not error(e) for e in m["geometry_errors"].values()))):
            raise PassivePredicateFailure('passive.validate.geometry.09', 'Typed native passive geometry required')
        uia = m["uia"]
        if diagnostic_condition('passive.validate.uia.01', lambda uia=uia: (not isinstance(uia, dict))):
            raise PassivePredicateFailure('passive.validate.uia.01', 'Fixed root passive UIA required')
        if diagnostic_condition('passive.validate.uia.02', lambda uia=uia: (not {"root_only", "property_errors", *PROPERTIES} <= set(uia))):
            raise PassivePredicateFailure('passive.validate.uia.02', 'Fixed root passive UIA required')
        if diagnostic_condition('passive.validate.uia.03', lambda uia=uia: (set(uia) - {"root_only", "property_errors", "error", "descendant_scan", "body", "private_name", "descendant_witness", *PROPERTIES})):
            raise PassivePredicateFailure('passive.validate.uia.03', 'Fixed root passive UIA required')
        if diagnostic_condition('passive.validate.uia.04', lambda uia=uia: (uia["root_only"] is not True)):
            raise PassivePredicateFailure('passive.validate.uia.04', 'Fixed root passive UIA required')
        if diagnostic_condition('passive.validate.uia.05', lambda uia=uia: (not isinstance(uia["property_errors"], dict))):
            raise PassivePredicateFailure('passive.validate.uia.05', 'Fixed root passive UIA required')
        if diagnostic_condition('passive.validate.uia.06', lambda uia=uia: (set(uia["property_errors"]) - set(PROPERTIES))):
            raise PassivePredicateFailure('passive.validate.uia.06', 'Fixed root passive UIA required')
        if diagnostic_condition('passive.validate.uia.07', lambda uia=uia: (any(not error(e) for e in uia["property_errors"].values()))):
            raise PassivePredicateFailure('passive.validate.uia.07', 'Fixed root passive UIA required')
        if diagnostic_condition('passive.validate.uia.08', lambda uia=uia: ("error" in uia and not error(uia["error"]))):
            raise PassivePredicateFailure('passive.validate.uia.08', 'Fixed root passive UIA required')
        if diagnostic_condition('passive.validate.uia.09', lambda uia=uia: (any(uia[k] is not None and type(uia[k]) is not kind for k, (_, kind) in PROPERTIES.items()))):
            raise PassivePredicateFailure('passive.validate.uia.09', 'Fixed root passive UIA required')
        if diagnostic_condition('passive.validate.uia.10', lambda uia=uia: (any(uia[k] is not None for k in uia["property_errors"]))):
            raise PassivePredicateFailure('passive.validate.uia.10', 'Fixed root passive UIA required')
        if "body" in uia:
            owner = next(w["pid"] for key, w in windows.items() if rows.get(key) is m)
            body_role = uia["body"].get("baseline_role")
            if body_role is not None and (baseline_body_role(m["class"], processes[str(owner)]["path"], context) != body_role
                    or uia["body"]["complete"] and (uia.get("pid") != owner
                        or uia.get("native_hwnd") != int(next(key for key in rows if rows[key] is m)))):
                raise PassivePredicateFailure("passive.body.binding")
            validate_private_body(uia, owner, error)
        elif {"private_name", "descendant_witness"} & set(uia):
            raise PassivePredicateFailure("passive.body.schema")
        if "descendant_scan" in uia:
            validate_descendant_scan(uia["descendant_scan"])
    catalogs = evidence.get("catalogs", {})
    if type(catalogs) is not dict or len(catalogs) > 32 or set(catalogs) - set(processes):
        raise PassivePredicateFailure("passive.body.schema")
    from scripts import cloud_windows_catalog as catalog
    for pid, result in catalogs.items():
        process = processes[pid]
        failed = type(result) is dict and "error" in result
        if not failed and (type(result) is not dict or set(result) != {"trust", "evidence"}):
            raise PassivePredicateFailure("passive.body.schema")
        if failed:
            if set(result) != {"trust", "evidence", "error", "cleanup"} or result["error"] not in catalog.CODES or type(result["cleanup"]) is not list or len(result["cleanup"]) > 8 or any(code not in catalog.CODES for code in result["cleanup"]):
                raise PassivePredicateFailure("passive.body.schema")
        try:
            catalog.validate_result({k: result[k] for k in ("trust", "evidence")}, process["path"], process["sha256"], context["windows_directory"], program_files=context["program_files"], failed=failed)
        except (catalog.CatalogFailure, KeyError, TypeError):
            raise PassivePredicateFailure("passive.body.schema") from None
    for value in signers.values():
        if not isinstance(value, dict):
            raise PassivePredicateFailure("passive.signer.mapping", "Fixed native signer error required")
        if "error" in value:
            if diagnostic_condition('passive.validate.signer_error.01', lambda value=value: (set(value) != {"error"})):
                raise PassivePredicateFailure('passive.validate.signer_error.01', 'Fixed native signer error required')
            if diagnostic_condition('passive.validate.signer_error.02', lambda value=value: (not error(value["error"]))):
                raise PassivePredicateFailure('passive.validate.signer_error.02', 'Fixed native signer error required')
            continue
        if diagnostic_condition('passive.validate.signer.01', lambda value=value: (set(value) != {"trusted", "microsoft_leaf", "leaf_sha256", "state_closed", "policy", "status"})):
            raise PassivePredicateFailure('passive.validate.signer.01', 'Fixed native signer witness required')
        if diagnostic_condition('passive.validate.signer.02', lambda value=value: (any(type(value[k]) is not bool for k in ("trusted", "microsoft_leaf", "state_closed")))):
            raise PassivePredicateFailure('passive.validate.signer.02', 'Fixed native signer witness required')
        if diagnostic_condition('passive.validate.signer.03', lambda value=value: (value["policy"] != "cache-only-no-revocation")):
            raise PassivePredicateFailure('passive.validate.signer.03', 'Fixed native signer witness required')
        if diagnostic_condition('passive.validate.signer.04', lambda value=value: (not isinstance(value["status"], str))):
            raise PassivePredicateFailure('passive.validate.signer.04', 'Fixed native signer witness required')
        if diagnostic_condition('passive.validate.signer.05', lambda value=value: (not re.fullmatch(r"0x[0-9a-f]{8}", value["status"]))):
            raise PassivePredicateFailure('passive.validate.signer.05', 'Fixed native signer witness required')
        if diagnostic_condition('passive.validate.signer.06', lambda value=value: (value["leaf_sha256"] is not None and (not isinstance(value["leaf_sha256"], str)
                                                       or not re.fullmatch(r"[0-9a-f]{64}", value["leaf_sha256"])))):
            raise PassivePredicateFailure('passive.validate.signer.06', 'Fixed native signer witness required')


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


BACKGROUND_CANDIDATES = {"desktop", "taskbar", "explorer-helper", "terminal", "pseudoconsole", "performance", "unknown"}
# These identify rejected components, never grant a background exemption.
BACKGROUND_COMPONENTS = {
    "catalog-missing", "catalog-changed", "catalog-error", "geometry-errors", "geometry-incomplete", "root-owner-missing",
    "root-hwnd-binding", "root-pid-binding", "root-control-type", "root-uia-error", "root-dialog", "root-property-errors",
    "root-window-pattern", "root-modal", "root-focus", "explorer-image", "shell-owner", "explorer-control-type",
    "desktop-shell-hwnd", "taskbar-count", "helper-foreground", "helper-focus", "helper-cloak", "helper-empty",
    "helper-offscreen", "helper-count", "package-root", "package-family", "terminal-image", "terminal-class",
    "terminal-control-type", "terminal-window-pattern", "terminal-modal", "terminal-owner", "terminal-root-owner",
    "pseudoconsole-image", "pseudoconsole-class", "pseudoconsole-empty", "pseudoconsole-offscreen", "pseudoconsole-foreground",
    "pseudoconsole-focus", "performance-image", "performance-class", "performance-scope", "performance-control-type",
    "performance-dialog", "performance-window-pattern", "performance-modal", "performance-cloak", "performance-onscreen",
    "performance-root-owner", "performance-body", "descendant-schema", "descendant-warning", "descendant-input-policy",
    "body-incomplete", "body-warning", "unrecognized-candidate",
    "performance-body-complete", "performance-body-warning", "performance-name-measured", "performance-name-profile",
    "performance-label-measured", "performance-label-profile", "performance-label-geometry", "performance-label-dimensions",
    "performance-required-controls", "performance-required-radio", "performance-required-effects",
    "coverage-role", "coverage-partial-body", "coverage-baseline-role", "coverage-warning", "coverage-rows-type",
    "coverage-rows-empty", "coverage-descendant-warning", "coverage-canonical-error", "coverage-uia-error-binding",
    "coverage-owner-valid", "coverage-owner-matches", "coverage-control-known", "coverage-nonmodal", "coverage-dialog-true",
    "coverage-modal-true", "coverage-window-control", "coverage-name", "coverage-geometry", "coverage-last-name", "coverage-last-geometry",
}


def _background_error(value):
    if type(value) is not dict:
        return None
    value = {k: v for k, v in value.items() if type(k) is str}
    predicate, hresult = value.get("predicate"), value.get("hresult")
    cleanup = value.get("cleanup", [])
    return {"predicate": predicate if type(predicate) is str and predicate in PREDICATES else "unknown",
            "hresult": hresult if type(hresult) is str and len(hresult) == 10 and re.fullmatch(r"0x[0-9a-fA-F]{8}", hresult) else None,
            "cleanup_reported": len(cleanup) > 0 if type(cleanup) is list else None}


def _background_diagnostics(diagnostics, metadata):
    if type(diagnostics) is not dict:
        return
    diagnostics.pop("_coverage_component", None)
    metadata = metadata if type(metadata) is dict else {}
    name = metadata.get("class")
    candidate = {"Progman": "desktop", "Shell_TrayWnd": "taskbar", "DummyDWMListenerWindow": "explorer-helper",
                 "EdgeUiInputTopWndClass": "explorer-helper", "CASCADIA_HOSTING_WINDOW_CLASS": "terminal",
                 "PseudoConsoleWindow": "pseudoconsole", "#32770": "performance"}.get(name, "unknown") if type(name) is str else "unknown"
    uia = metadata.get("uia", {})
    uia = uia if type(uia) is dict else {}
    errors = uia.get("property_errors", {})
    errors = {k: v for k, v in errors.items() if type(k) is str} if type(errors) is dict else {}
    body = uia.get("body", {})
    body = body if type(body) is dict else {}
    diagnostics.update(background_candidate=candidate, failed_component=None,
                       background_property_errors=[{"property": key, **_background_error(errors[key])}
                                                   for key in PROPERTIES if key in errors and type(errors[key]) is dict],
                       background_error=_background_error(metadata.get("error", uia.get("error", body.get("error")))))


def background_component(diagnostics, component, value, *, candidates=None, reject=False, replace=False):
    """Return the original operand, recording only this already-evaluated component.

    No action/callback, additional native read, or evaluation of a skipped operand.
    Exact builtin truth facts avoid invoking arbitrary __bool__ for diagnostics.
    """
    if type(diagnostics) is dict and (candidates is None or diagnostics.get("background_candidate") in candidates):
        truth = value if type(value) is bool else False if value is None else (
            len(value) > 0 if type(value) in {dict, list, tuple, str, set} else value != 0 if type(value) is int else None)
        if truth is reject and (replace or diagnostics.get("failed_component") is None):
            diagnostics["failed_component"] = diagnostics.get("_coverage_component", component) if component == "root-uia-error" else component
    return value


def role_condition(code, action, diagnostics, *, reject):
    value = native_call(code, action)
    if diagnostics is not None and bool(value) is reject:
        diagnostics.setdefault("predicates", []).append(code)
        diagnostics.setdefault("first_by_contract", {}).setdefault(code.rsplit(".", 1)[0], code)
        diagnostics["predicate"] = code
        diagnostics["failed_component"] = code
    return value


def background_role(current, baseline, window, diagnostics=None, *, operation_scope=None,
                    allow_preexisting_paging_notice=False):
    """Recognize this exact preexisting HWND, never all windows of its process."""
    evidence = current.get("passive", {})
    old = baseline.get("passive", {})
    key, pid = str(window["hwnd"]), str(window["pid"])
    metadata, before = evidence.get("windows", {}).get(key), old.get("windows", {}).get(key)
    process, previous = current["processes"].get(pid), baseline["processes"].get(pid)
    context = evidence.get("context", {})
    _background_diagnostics(diagnostics, metadata)
    if (role_condition('passive.role.contract01.p01', lambda: (not metadata), diagnostics, reject=True)
            or role_condition('passive.role.contract01.p02', lambda: (not before), diagnostics, reject=True)
            or role_condition('passive.role.contract01.p03', lambda: ("error" in metadata), diagnostics, reject=True)
            or role_condition('passive.role.contract01.p04', lambda: ("error" in before), diagnostics, reject=True)
            or role_condition('passive.role.contract01.p05', lambda: (window != baseline["windows"].get(key)), diagnostics, reject=True)
            or role_condition('passive.role.contract01.p06', lambda: (process != previous), diagnostics, reject=True)
            or role_condition('passive.role.contract01.p07', lambda: (not process), diagnostics, reject=True)
            or role_condition('passive.role.contract01.p08', lambda: (process["session_id"] != current["session_id"]), diagnostics, reject=True)
            or role_condition('passive.role.contract01.p09', lambda: (context != old.get("context")), diagnostics, reject=True)
            or role_condition('passive.role.contract01.p10', lambda: (not current["active"]), diagnostics, reject=True)
            or role_condition('passive.role.contract01.p11', lambda: (current["desktop"] != "WinSta0/Default"), diagnostics, reject=True)):
        return None
    identity = ("class", "root_owner_hwnd", "parent_hwnd", "rect", "cloaked", "dpi_awareness", "screen_intersects")
    if (role_condition('passive.role.contract02.p01', lambda: (any(metadata.get(k) != before.get(k) for k in identity)), diagnostics, reject=True)):
        return None
    trust = evidence.get("signers", {}).get(pid, {})
    previous_trust = old.get("signers", {}).get(pid, {})
    # Only FILE's closed, exact NOSIGNATURE result selects the separately measured member trust.
    # Stable native member/hash/chain proofs do not confer a role; finite owner rules below still apply.
    if (operation_scope in NO_GLOBAL_INPUT_SCOPES and trust == previous_trust
            and trust.get("status") == "0x800b0100" and trust.get("state_closed") is True
            and trust.get("trusted") is False and "error" not in trust):
        current_catalog, previous_catalog = evidence.get("catalogs", {}).get(pid), old.get("catalogs", {}).get(pid)
        if background_component(diagnostics, 'catalog-missing', (not current_catalog), reject=True, replace=True) or background_component(diagnostics, 'catalog-changed', (current_catalog != previous_catalog), reject=True, replace=True) or background_component(diagnostics, 'catalog-error', ("error" in current_catalog), reject=True, replace=True):
            return None
        trust, previous_trust = current_catalog.get("trust", {}), previous_catalog.get("trust", {})
    # Missing evidence uses the same comparison default; the trust gate below still rejects it.
    if (role_condition('passive.role.contract03.p01', lambda: (trust != previous_trust), diagnostics, reject=True)
            or role_condition('passive.role.contract03.p02', lambda: (any(trust.get(k) is not True for k in
            ("trusted", "microsoft_leaf", "state_closed"))), diagnostics, reject=True) or role_condition('passive.role.contract03.p03', lambda: (trust.get("status") != "0x00000000"), diagnostics, reject=True) or role_condition('passive.role.contract03.p04', lambda: (not isinstance(trust.get("leaf_sha256"), str)), diagnostics, reject=True) or role_condition('passive.role.contract03.p05', lambda: (re.fullmatch(r"[0-9a-f]{64}", trust["leaf_sha256"]) is None), diagnostics, reject=True)):
        return None
    name, uia = metadata["class"], metadata["uia"]
    if (role_condition('passive.role.contract04.p01', lambda: (hashlib.sha256(name.encode()).hexdigest() != window["class_sha256"]), diagnostics, reject=True)):
        return None
    path = PureWindowsPath(process["path"])
    explorer = path == PureWindowsPath(context["windows_directory"]) / "Explorer.EXE"
    shell = current["windows"].get(str(context["shell_hwnd"]))
    same_shell_owner = (shell and shell["pid"] == window["pid"]
                        and evidence["windows"].get(str(shell["hwnd"]), {}).get("class") == "Progman")
    root_binding = (background_component(diagnostics, 'root-hwnd-binding', (uia.get("native_hwnd") == window["hwnd"])) and background_component(diagnostics, 'root-pid-binding', (uia.get("pid") == window["pid"])))
    if background_component(diagnostics, 'geometry-errors', (metadata.get("geometry_errors")), reject=True, replace=True) or background_component(diagnostics, 'geometry-incomplete', (any(metadata.get(k) is None for k in
            ("rect", "cloaked", "dpi_awareness", "screen_intersects"))), reject=True, replace=True):
        return None
    if background_component(diagnostics, 'root-owner-missing', (not metadata.get("root_owner_hwnd")), reject=True, replace=True):
        return None
    performance = path == PureWindowsPath(context["windows_directory"]) / "System32" / "SystemPropertiesPerformance.exe"
    if (allow_preexisting_paging_notice is True and operation_scope in {"silent-install", "login-visibility"}
            and performance and name == "#32770"):
        from scripts import cloud_windows_paging_ack as paging
        try:
            target = paging.notice_target(current)
        except (paging.PagingFailure, paging.catalog.CatalogFailure, PassivePredicateFailure, KeyError, ValueError, TypeError):
            target = None
        if target is not None and target["window"] == window:
            return "preexisting-paging-notice-read-only"
    if (background_component(diagnostics, 'performance-image', (performance), candidates={'performance'})
            and background_component(diagnostics, 'performance-class', (name == "#32770"), candidates={'performance'})
            and background_component(diagnostics, 'performance-scope', (operation_scope in NO_GLOBAL_INPUT_SCOPES), candidates={'performance'})
            and background_component(diagnostics, 'root-hwnd-binding', (root_binding), candidates={'performance'})
            and background_component(diagnostics, 'performance-control-type', (uia.get("control_type_id") == 50032), candidates={'performance'})
            and background_component(diagnostics, 'performance-dialog', (uia.get("is_dialog") is True), candidates={'performance'})
            and background_component(diagnostics, 'performance-window-pattern', (uia.get("window_pattern") is True), candidates={'performance'})
            and background_component(diagnostics, 'performance-modal', (uia.get("is_modal") is False), candidates={'performance'})
            and background_component(diagnostics, 'performance-cloak', (metadata["cloaked"] == 0), candidates={'performance'})
            and background_component(diagnostics, 'performance-onscreen', (metadata["screen_intersects"] is True), candidates={'performance'})
            and background_component(diagnostics, 'performance-root-owner', (metadata["root_owner_hwnd"] == window["hwnd"]), candidates={'performance'})
            and background_component(diagnostics, 'performance-body', (benign_performance_body(uia, diagnostics=diagnostics)), candidates={'performance'})
            and clear_descendants(uia, operation_scope=operation_scope, diagnostics=diagnostics)):
        return "preexisting-performance-options"
    # Unknown applies only when CheckNotSupported established it, without cleanup/read failure.
    baseline_role = baseline_body_role(name, process["path"], context)
    coverage_diagnostics = {} if type(diagnostics) is dict else None
    partial_coverage = (operation_scope in NO_GLOBAL_INPUT_SCOPES
                        and partial_baseline_coverage(uia, process["pid"], baseline_role, diagnostics=coverage_diagnostics))
    if (type(diagnostics) is dict and type(uia.get("error")) is dict
            and uia["error"].get("predicate") in {"passive.body.name", "passive.body.geometry"}
            and baseline_role in {"desktop", "taskbar", "terminal"}
            and coverage_diagnostics.get("failed_component") is not None):
        diagnostics["_coverage_component"] = coverage_diagnostics["failed_component"]
    # Exclude only the proven inapplicable body error from root-property logic;
    # the captured error, completeFalse and unknown text/geometry are unchanged.
    root_properties = {k: v for k, v in uia.items() if k != "error"} if partial_coverage else uia
    safe_root = (root_binding and background_component(diagnostics, 'root-control-type', (uia.get("control_type_id") in {50032, 50033}))
                 and root_nonmodal(root_properties, allow_unsupported=True, allow_nonwindow_unknown=operation_scope in NO_GLOBAL_INPUT_SCOPES, diagnostics=diagnostics)
                 and background_component(diagnostics, 'root-focus', (type(uia.get("keyboard_focus")) is bool if operation_scope in NO_GLOBAL_INPUT_SCOPES
                      else uia.get("keyboard_focus") is False)))
    if background_component(diagnostics, 'explorer-image', (explorer), candidates={'explorer-helper', 'taskbar', 'desktop'}) and background_component(diagnostics, 'shell-owner', (same_shell_owner), candidates={'explorer-helper', 'taskbar', 'desktop'}) and safe_root and background_component(diagnostics, 'explorer-control-type', (uia.get("control_type_id") == 50033), candidates={'explorer-helper', 'taskbar', 'desktop'}):
        if name == "Progman" and background_component(diagnostics, 'desktop-shell-hwnd', (window["hwnd"] == context["shell_hwnd"]), candidates={'desktop'}) and (partial_coverage or clear_descendants(uia, operation_scope=operation_scope, diagnostics=diagnostics)):
            return "desktop"
        if name == "Shell_TrayWnd" and background_component(diagnostics, 'taskbar-count', (sum(w.get("class") == name for w in evidence["windows"].values()) == 1), candidates={'taskbar'}) and (partial_coverage or clear_descendants(uia, operation_scope=operation_scope, diagnostics=diagnostics)):
            return "taskbar"
        empty = metadata["rect"][0] == metadata["rect"][2] or metadata["rect"][1] == metadata["rect"][3]
        if (name in {"DummyDWMListenerWindow", "EdgeUiInputTopWndClass"}
                and background_component(diagnostics, 'helper-foreground', (metadata["foreground"] is False), candidates={'explorer-helper'}) and background_component(diagnostics, 'helper-focus', (uia.get("keyboard_focus") is False), candidates={'explorer-helper'})
                and background_component(diagnostics, 'helper-cloak', (metadata["cloaked"] == 1), candidates={'explorer-helper'})
                and (name != "DummyDWMListenerWindow" or background_component(diagnostics, 'helper-empty', (empty), candidates={'explorer-helper'}) and background_component(diagnostics, 'helper-offscreen', (metadata["screen_intersects"] is False), candidates={'explorer-helper'}))
                and background_component(diagnostics, 'helper-count', (sum(w.get("class") == "DummyDWMListenerWindow" for w in evidence["windows"].values()) == 5), candidates={'explorer-helper'})):
            return "passive-explorer-helper"
    package = path.parent.name
    expected_root = PureWindowsPath(context["program_files"]) / "WindowsApps"
    package_ok = (background_component(diagnostics, 'package-root', (path.parent.parent == expected_root), candidates={'pseudoconsole', 'terminal'}) and background_component(diagnostics, 'package-family', (re.fullmatch(
        r"Microsoft\.WindowsTerminal_\d+\.\d+\.\d+\.\d+_x64__8wekyb3d8bbwe", package, re.IGNORECASE) is not None), candidates={'pseudoconsole', 'terminal'}))
    if (package_ok and background_component(diagnostics, 'terminal-image', (path.name.casefold() == "windowsterminal.exe"), candidates={'terminal'})
            and background_component(diagnostics, 'terminal-class', (name == "CASCADIA_HOSTING_WINDOW_CLASS"), candidates={'terminal'}) and safe_root
            and background_component(diagnostics, 'terminal-control-type', (uia.get("control_type_id") == 50032), candidates={'terminal'}) and background_component(diagnostics, 'terminal-window-pattern', (uia.get("window_pattern") is True), candidates={'terminal'})
            and background_component(diagnostics, 'terminal-modal', (uia.get("is_modal") is False), candidates={'terminal'}) and background_component(diagnostics, 'terminal-owner', (window["owner_hwnd"] == 0), candidates={'terminal'})
            and background_component(diagnostics, 'terminal-root-owner', (metadata["root_owner_hwnd"] == window["hwnd"]), candidates={'terminal'}) and (partial_coverage or clear_descendants(uia, operation_scope=operation_scope, diagnostics=diagnostics))):
        return "preexisting-runner-terminal"
    empty = metadata["rect"][0] == metadata["rect"][2] or metadata["rect"][1] == metadata["rect"][3]
    if (package_ok and background_component(diagnostics, 'pseudoconsole-image', (path.name.casefold() == "openconsole.exe"), candidates={'pseudoconsole'}) and background_component(diagnostics, 'pseudoconsole-class', (name == "PseudoConsoleWindow"), candidates={'pseudoconsole'})
            and background_component(diagnostics, 'pseudoconsole-empty', (empty), candidates={'pseudoconsole'}) and background_component(diagnostics, 'pseudoconsole-offscreen', (metadata["screen_intersects"] is False), candidates={'pseudoconsole'}) and background_component(diagnostics, 'pseudoconsole-foreground', (metadata["foreground"] is False), candidates={'pseudoconsole'})
            and safe_root and background_component(diagnostics, 'pseudoconsole-focus', (uia.get("keyboard_focus") is False), candidates={'pseudoconsole'})):
        # This binds one measured nonpresent HWND; it makes no message-only/console association claim.
        return "preexisting-empty-pseudoconsole"
    if diagnostics is not None:
        predicate = ("passive.role.contract10.p03" if name in {"DummyDWMListenerWindow", "EdgeUiInputTopWndClass"} and metadata["foreground"] is not False else
                     "passive.role.contract10.p04" if name in {"DummyDWMListenerWindow", "EdgeUiInputTopWndClass"} and uia.get("keyboard_focus") is not False else
                     "passive.role.contract05.p05" if explorer and uia.get("control_type_id") != 50033 else "passive.role.operation")
        diagnostics["predicate"] = predicate
        if diagnostics.get("failed_component") is None:
            diagnostics["failed_component"] = "unrecognized-candidate" if diagnostics.get("background_candidate") == "unknown" else None
    return None
