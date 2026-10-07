"""Legal synthetic evidence through the real functional window policy.

No native API, executable, signing, desktop input or fabricated exception is used.
Classifier rejection and the policy terminal are measured separately: the real
policy checks baseline stability before classification and ignores hidden HWNDs.
"""

import copy
import hashlib
from pathlib import Path, PureWindowsPath

import pytest
from test_cloud_windows_coherent_guard import body_row, install_body, name, unsupported_name
from test_cloud_windows_passive import scoped_fixture

from scripts import cloud_velopack_fixture as packer
from scripts import cloud_windows_acceptance as qa
from scripts import cloud_windows_catalog as catalog
from scripts import cloud_windows_historical_diagnostic as historical
from scripts import cloud_windows_passive as passive
from scripts import cloud_windows_stage_diagnostics as stage_api

pytest_plugins = ["test_cloud_windows_payload_functional"]

ROLES = {
    100: "desktop", 200: "taskbar", 300: "passive-explorer-helper", 350: "passive-explorer-helper",
    400: "preexisting-runner-terminal", 500: "preexisting-empty-pseudoconsole",
    700: "preexisting-performance-options",
}
CANDIDATES = {100: "desktop", 200: "taskbar", 300: "explorer-helper", 350: "explorer-helper",
              400: "terminal", 500: "pseudoconsole", 700: "performance"}
ERROR = {"kind": "NativeFailure", "hresult": "0x80004005"}


def snapshot():
    value = scoped_fixture()
    value["processes"]["50"] = {"pid": 50, "created": 150.0,
        "path": r"C:\Windows\System32\SystemPropertiesPerformance.exe", "sha256": "c" * 64, "session_id": 2}
    value["passive"]["signers"]["50"] = copy.deepcopy(value["passive"]["signers"]["10"])
    value["windows"]["700"] = {"hwnd": 700, "tid": 701, "pid": 50, "visible": True,
        "owner_hwnd": 0, "class_sha256": hashlib.sha256(b"#32770").hexdigest()}
    uia = {"root_only": True, "property_errors": {}, "control_type_id": 50032, "native_hwnd": 700,
        "pid": 50, "enabled": True, "offscreen": False, "is_dialog": True,
        "window_pattern": True, "is_modal": False, "keyboard_focus": True, "private_name": name("System Properties")}
    labels = {50000: ("OK", "Cancel", "Apply"), 50019: ("Visual Effects", "Advanced", "Data Execution Prevention"),
        50013: ("Let Windows choose what's best for my computer", "Adjust for best appearance",
                "Adjust for best performance", "Custom:"),
        50002: ("Animate controls and elements inside windows", "Animate windows when minimizing and maximizing",
                "Animations in the taskbar", "Enable Peek", "Fade or slide menus into view",
                "Fade or slide ToolTips into view", "Fade out menu items after clicking", "Save taskbar thumbnail previews")}
    install_body(uia, [body_row(kind, text) for kind, texts in labels.items() for text in texts])
    value["passive"]["windows"]["700"] = {"class": "#32770", "parent_hwnd": 0, "root_owner_hwnd": 700,
        "rect": [0, 0, 500, 600], "cloaked": 0, "dpi_awareness": 0, "geometry_errors": {},
        "screen_intersects": True, "foreground": True, "uia": uia}
    return value


def validate(value):
    passive.validate_evidence(value["passive"], value["windows"], value["processes"])


def policy(now, before):
    checks = {}
    qa.functional_window_policy(now, before, {}, Path("synthetic/CostFlow.exe"), {}, checks)
    return checks


def stable_mutation(now, before, hwnd, mutation):
    """Alter both observations so rejection concerns the role, not baseline churn."""
    for value in (now, before):
        row = value["passive"]["windows"][str(hwnd)]
        uia, window = row["uia"], value["windows"][str(hwnd)]
        process = value["processes"][str(window["pid"])]
        if mutation.startswith("uia:"):
            field, raw = mutation[4:].split("=", 1)
            replacements = {"true": True, "false": False, "none": None}
            uia[field] = replacements[raw] if raw in replacements else int(raw)
            uia["property_errors"].pop(field, None)
        elif mutation.startswith("unsupported:"):
            field = mutation.split(":")[1]
            uia[field] = None
            uia["property_errors"][field] = {"kind": "NativeFailure", "hresult": "0x00000000",
                "predicate": "passive.uia." + field + ".unsupported"}
        elif mutation.startswith("read-failed:"):
            field = mutation.split(":")[1]
            uia[field] = None
            uia["property_errors"][field] = copy.deepcopy(ERROR)
        elif mutation.startswith("geometry:"):
            field = mutation.split(":")[1]
            row[field] = None
            row["geometry_errors"][field] = copy.deepcopy(ERROR)
        elif mutation == "root-error":
            uia["error"] = copy.deepcopy(ERROR)
            uia.pop("body", None)
            uia.pop("private_name", None)
        elif mutation == "root-owner-zero":
            row["root_owner_hwnd"] = 0
        elif mutation == "root-owner-other":
            row["root_owner_hwnd"] = 999
        elif mutation == "class-digest":
            window["class_sha256"] = "f" * 64
        elif mutation == "unknown-class":
            row["class"] = "other"
            window["class_sha256"] = hashlib.sha256(b"other").hexdigest()
        elif mutation == "foreign-path":
            process["path"] = r"C:\Synthetic\foreign.exe"
        elif mutation == "foreign-image":
            process["path"] = str(PureWindowsPath(process["path"]).parent / "Synthetic.exe")
        elif mutation == "package-root":
            process["path"] = process["path"].replace("WindowsApps", "OtherApps")
        elif mutation == "package-name":
            process["path"] = process["path"].replace("Microsoft.WindowsTerminal_", "Other.Terminal_")
        elif mutation == "package-version":
            process["path"] = process["path"].replace("1.2.3.0", "invalid")
        elif mutation == "package-architecture":
            process["path"] = process["path"].replace("_x64__", "_arm64__")
        elif mutation == "package-publisher":
            process["path"] = process["path"].replace("8wekyb3d8bbwe", "synthetic")
        elif mutation == "body-missing":
            uia.pop("body", None)
        elif mutation == "scan-missing":
            uia.pop("body", None)
            uia.pop("descendant_scan", None)
        elif mutation == "body-incomplete":
            uia["body"]["complete"] = False
        elif mutation == "scan-policy-missing":
            uia.pop("body", None)
            uia["descendant_scan"].pop("input_policy")
        elif mutation == "body-warning":
            rows = uia["body"]["rows"] + [body_row(50020, "Synthetic warning", pid=window["pid"])]
            install_body(uia, rows)
            uia["body"]["warning_text"] = uia["descendant_scan"]["warning"] = True
        elif mutation == "scan-warning":
            uia.pop("body", None)
            uia["descendant_scan"]["warning"] = True
        elif mutation == "title-unmeasured":
            uia["private_name"] = unsupported_name()
        elif mutation == "title-other":
            uia["private_name"] = name("Synthetic settings")
        elif mutation in {"body-kind", "body-label", "body-unmeasured-name", "body-zero-width", "body-missing-button", "body-missing-radio", "body-seven-effects"}:
            rows = copy.deepcopy(uia["body"]["rows"])
            if mutation == "body-kind":
                rows[0]["properties"]["control_type_id"] = 50020
            elif mutation == "body-label":
                rows[0]["name"] = name("Synthetic benign label")
            elif mutation == "body-unmeasured-name":
                rows[0]["name"] = unsupported_name()
            elif mutation == "body-zero-width":
                rows[0]["geometry"]["rect"][2] = 0.0
            elif mutation == "body-missing-button":
                rows = rows[1:]
            elif mutation == "body-missing-radio":
                rows.pop(6)
            else:
                rows = rows[:-1]
            install_body(uia, rows)
            if mutation == "body-unmeasured-name":
                uia["body"].update(baseline_role="performance", text_complete=False)
        elif mutation == "foreground":
            row["foreground"] = True
        elif mutation == "uncloaked":
            row["cloaked"] = 0
        elif mutation == "cloaked":
            row["cloaked"] = 1
        elif mutation == "nonempty":
            row["rect"] = [0, 0, 100, 100]
        elif mutation == "onscreen":
            row["screen_intersects"] = True
        elif mutation == "offscreen":
            row["screen_intersects"] = False
        elif mutation == "owned-window":
            window["owner_hwnd"] = 999
        elif mutation == "wrong-shell-handle":
            value["passive"]["context"]["shell_hwnd"] = 101
            duplicate = copy.deepcopy(value["windows"]["100"])
            duplicate.update(hwnd=101, tid=102)
            value["windows"]["101"] = duplicate
            value["passive"]["windows"]["101"] = copy.deepcopy(value["passive"]["windows"]["100"])
            value["passive"]["windows"]["101"]["uia"]["native_hwnd"] = 101
            value["passive"]["windows"]["101"]["root_owner_hwnd"] = 101
        elif mutation == "missing-shell":
            value["passive"]["context"]["shell_hwnd"] = 999
        elif mutation == "shell-other-owner":
            value["windows"]["100"]["pid"] = 20
            value["passive"]["windows"]["100"]["uia"]["pid"] = 20
        elif mutation == "taskbar-duplicate":
            duplicate = copy.deepcopy(value["windows"]["200"])
            duplicate.update(hwnd=201, tid=202)
            value["windows"]["201"] = duplicate
            value["passive"]["windows"]["201"] = copy.deepcopy(value["passive"]["windows"]["200"])
            value["passive"]["windows"]["201"]["uia"]["native_hwnd"] = 201
            value["passive"]["windows"]["201"]["root_owner_hwnd"] = 201
        elif mutation == "helper-count":
            value["windows"].pop("340")
            value["passive"]["windows"].pop("340")
        else:
            raise AssertionError("Unknown synthetic mutation: " + mutation)


@pytest.mark.parametrize("hwnd,role", ROLES.items())
def test_seven_proven_classes_retain_real_functional_policy_acceptance(hwnd, role):
    now = snapshot()
    before = copy.deepcopy(now)
    validate(now)
    validate(before)
    classification = {}
    assert passive.background_role(now, before, now["windows"][str(hwnd)], classification,
                                   operation_scope="silent-install") == role
    assert classification["background_candidate"] == CANDIDATES[hwnd]
    assert policy(now, before)["guard.security"]["state"] == "complete"


COMMON = ["uia:native_hwnd=999", "uia:pid=999", "uia:control_type_id=50020", "root-error",
          "class-digest", "root-owner-zero", "foreign-path", "unknown-class"]
SAFE = ["uia:is_dialog=true", "uia:is_modal=true", "uia:window_pattern=true", "uia:keyboard_focus=none",
        "uia:window_pattern=none", "read-failed:offscreen"]
COVERAGE = ["body-missing", "scan-missing", "body-incomplete", "scan-policy-missing", "body-warning", "scan-warning"]
NEGATIVE_CASES = [(100, mutation) for mutation in COMMON + SAFE + COVERAGE]
NEGATIVE_CASES += [(500, "geometry:" + field) for field in ("rect", "cloaked", "dpi_awareness", "screen_intersects")]
NEGATIVE_CASES += [(300, mutation) for mutation in ("foreground", "uia:keyboard_focus=true", "uncloaked", "helper-count")]
NEGATIVE_CASES += [(300, mutation) for mutation in ("nonempty", "onscreen")]
NEGATIVE_CASES += [(100, mutation) for mutation in ("wrong-shell-handle", "missing-shell")]
NEGATIVE_CASES += [(300, "shell-other-owner")]
NEGATIVE_CASES += [(200, "taskbar-duplicate")]
NEGATIVE_CASES += [(200, "scan-missing"), (400, "scan-missing")]
NEGATIVE_CASES += [(400, mutation) for mutation in
                  ("package-root", "package-name", "package-version", "package-architecture", "package-publisher")]
NEGATIVE_CASES += [(400, mutation) for mutation in
                  ("uia:window_pattern=false", "uia:is_modal=none", "uia:control_type_id=50033",
                   "owned-window", "root-owner-other", "unsupported:is_dialog")]
NEGATIVE_CASES += [(100, "uia:control_type_id=50032")]
NEGATIVE_CASES += [(500, mutation) for mutation in ("nonempty", "onscreen", "foreground", "uia:keyboard_focus=true")]
NEGATIVE_CASES += [(hwnd, "foreign-path") for hwnd in (400, 500, 700)]
NEGATIVE_CASES += [(hwnd, "foreign-image") for hwnd in (400, 500)]
NEGATIVE_CASES += [(700, mutation) for mutation in
                  ("uia:control_type_id=50033", "uia:is_dialog=false", "uia:window_pattern=false", "uia:is_modal=true", "cloaked", "offscreen",
                   "root-owner-other", "body-incomplete", "body-warning", "title-unmeasured", "title-other",
                   "body-kind", "body-label", "body-unmeasured-name", "body-zero-width", "body-missing-button", "body-missing-radio", "body-seven-effects")]

COMPONENTS = {
    "uia:native_hwnd=999": "root-hwnd-binding", "uia:pid=999": "root-pid-binding",
    "uia:control_type_id=50020": "root-control-type", "root-error": "root-uia-error",
    "class-digest": "passive.role.contract04.p01", "root-owner-zero": "root-owner-missing",
    "unknown-class": "unrecognized-candidate", "uia:is_dialog=true": "root-dialog",
    "uia:is_modal=true": "root-modal", "uia:window_pattern=true": "root-modal",
    "uia:keyboard_focus=none": "root-focus", "uia:window_pattern=none": "root-window-pattern",
    "read-failed:offscreen": "root-property-errors", "body-missing": "body-incomplete",
    "scan-missing": "descendant-schema", "body-incomplete": "body-incomplete",
    "scan-policy-missing": "descendant-input-policy", "body-warning": "descendant-warning",
    "scan-warning": "descendant-warning", "foreground": "helper-foreground",
    "uia:keyboard_focus=true": "helper-focus", "uncloaked": "helper-cloak", "helper-count": "helper-count",
    "nonempty": "helper-empty", "onscreen": "helper-offscreen", "wrong-shell-handle": "desktop-shell-hwnd",
    "missing-shell": "shell-owner", "shell-other-owner": "shell-owner", "taskbar-duplicate": "taskbar-count",
    "package-root": "package-root", "package-name": "package-family", "package-version": "package-family",
    "package-architecture": "package-family", "package-publisher": "package-family",
    "uia:window_pattern=false": "terminal-window-pattern", "uia:is_modal=none": "root-modal",
    "owned-window": "terminal-owner", "root-owner-other": "terminal-root-owner", "unsupported:is_dialog": "root-dialog",
    "uia:control_type_id=50032": "explorer-control-type",
}


def expected_component(hwnd, mutation):
    if mutation.startswith("geometry:"):
        return "geometry-errors"
    if mutation == "foreign-path":
        return "explorer-image" if hwnd == 100 else "performance-image" if hwnd == 700 else "package-root"
    if mutation == "foreign-image":
        return "terminal-image" if hwnd == 400 else "pseudoconsole-image"
    if mutation == "uia:control_type_id=50033":
        return "performance-control-type" if hwnd == 700 else "terminal-control-type"
    if hwnd == 500 and mutation in {"nonempty", "onscreen", "foreground", "uia:keyboard_focus=true"}:
        return {"nonempty": "pseudoconsole-empty", "onscreen": "pseudoconsole-offscreen",
                "foreground": "pseudoconsole-foreground", "uia:keyboard_focus=true": "pseudoconsole-focus"}[mutation]
    if hwnd == 700:
        return {"uia:is_dialog=false": "performance-dialog", "uia:window_pattern=false": "performance-window-pattern",
                "uia:is_modal=true": "performance-modal", "cloaked": "performance-cloak",
                "offscreen": "performance-onscreen", "root-owner-other": "performance-root-owner",
                "body-incomplete": "performance-body-complete", "body-warning": "performance-body-warning",
                "title-unmeasured": "performance-name-measured", "title-other": "performance-name-profile",
                "body-kind": "performance-label-profile", "body-label": "performance-label-profile",
                "body-unmeasured-name": "performance-label-measured",
                "body-zero-width": "performance-label-dimensions", "body-missing-button": "performance-required-controls",
                "body-missing-radio": "performance-required-radio", "body-seven-effects": "performance-required-effects"}[mutation]
    return COMPONENTS[mutation]


@pytest.mark.parametrize("hwnd,mutation", NEGATIVE_CASES, ids=lambda value: str(value))
def test_legal_role_rejection_reaches_real_functional_guard(hwnd, mutation):
    now = snapshot()
    before = copy.deepcopy(now)
    stable_mutation(now, before, hwnd, mutation)
    validate(now)
    validate(before)
    classification = {}
    assert passive.background_role(now, before, now["windows"][str(hwnd)], classification,
                                   operation_scope="silent-install") is None
    assert classification["background_candidate"] == ("unknown" if mutation == "unknown-class" else CANDIDATES[hwnd])
    assert classification["failed_component"] == expected_component(hwnd, mutation)
    with pytest.raises(historical.InfrastructureFailure) as caught:
        policy(now, before)
    assert caught.value.receipt["infrastructure_code"] == "guard.new_owner"
    assert caught.value.receipt["conditions"]["owner_tracked"] is False
    assert caught.value.receipt["observer_primitive"] in passive.PREDICATES | {"snapshot.guard.untracked"}
    assert caught.value.receipt["failed_component"] in passive.BACKGROUND_COMPONENTS | passive.PREDICATES
    assert caught.value.receipt["background_candidate"] in passive.BACKGROUND_CANDIDATES
    if mutation != "shell-other-owner":  # The policy first rejects that altered desktop root.
        assert caught.value.receipt["failed_component"] == classification["failed_component"]


@pytest.mark.parametrize("hwnd", [100, 200, 300, 350, 500])
def test_canonical_nonwindow_dialog_unknown_keeps_original_positive_scope(hwnd):
    now = snapshot()
    before = copy.deepcopy(now)
    stable_mutation(now, before, hwnd, "unsupported:is_dialog")
    validate(now)
    validate(before)
    classification = {}
    assert passive.background_role(now, before, now["windows"][str(hwnd)], classification,
                                   operation_scope="silent-install") == ROLES[hwnd]
    policy(now, before)


COMMON_GATES = [
    ("metadata-error", "contract01.p03", "guard.new_owner"),
    ("baseline-error", "contract01.p04", "guard.new_owner"),
    ("window-change", "contract01.p05", "guard.baseline"),
    ("process-change", "contract01.p06", "guard.baseline"),
    ("process-missing", "contract01.p07", "guard.new_owner"),
    ("process-session", "contract01.p08", "guard.new_owner"),
    ("context-change", "contract01.p09", "guard.new_owner"),
    ("active", "contract01.p10", "wp-01-rejected"),
    ("desktop", "contract01.p11", "wp-01-rejected"),
    ("identity-change", "contract02.p01", "guard.new_owner"),
    ("trust-change", "contract03.p01", "guard.new_owner"),
    ("trusted-false", "contract03.p02", "guard.new_owner"),
    ("microsoft-false", "contract03.p02", "guard.new_owner"),
    ("state-open", "contract03.p02", "guard.new_owner"),
    ("trust-missing", "contract03.p02", "guard.new_owner"),
    ("trust-error", "contract03.p02", "guard.new_owner"),
    ("trust-status", "contract03.p03", "guard.new_owner"),
    ("leaf-none", "contract03.p04", "guard.new_owner"),
]


@pytest.mark.parametrize("mutation,predicate,terminal", COMMON_GATES)
def test_real_common_gate_and_functional_terminal_are_distinct(mutation, predicate, terminal):
    now = snapshot()
    before = copy.deepcopy(now)
    key, pid = "500", "30"
    if mutation in {"metadata-error", "baseline-error"}:
        targets = (now, before) if mutation == "metadata-error" else (before,)
        for value in targets:
            row = value["passive"]["windows"][key]
            value["passive"]["windows"][key] = {k: row[k] for k in ("class", "parent_hwnd", "root_owner_hwnd")}
            value["passive"]["windows"][key]["error"] = copy.deepcopy(ERROR)
    elif mutation == "window-change":
        now["windows"][key]["tid"] += 1
    elif mutation == "process-change":
        now["processes"][pid]["created"] += 1
    elif mutation == "context-change":
        now["passive"]["context"]["console_hwnd"] = 0
    elif mutation == "identity-change":
        now["passive"]["windows"][key]["parent_hwnd"] = 999
    elif mutation == "trust-change":
        now["passive"]["signers"][pid]["leaf_sha256"] = "d" * 64
    else:
        for value in (now, before):
            if mutation == "process-missing":
                value["processes"].pop(pid)
                value["passive"]["signers"].pop(pid)
            elif mutation == "process-session":
                value["processes"][pid]["session_id"] = 3
            elif mutation == "active":
                value["active"] = False
            elif mutation == "desktop":
                value["desktop"] = "WinSta0/SyntheticOther"
            elif mutation == "trust-missing":
                value["passive"]["signers"].pop(pid)
            elif mutation == "trust-error":
                value["passive"]["signers"][pid] = {"error": copy.deepcopy(ERROR)}
            else:
                signer = value["passive"]["signers"][pid]
                field, result = {"trusted-false": ("trusted", False), "microsoft-false": ("microsoft_leaf", False),
                    "state-open": ("state_closed", False), "trust-status": ("status", "0x800b010a"),
                    "leaf-none": ("leaf_sha256", None)}[mutation]
                signer[field] = result
    validate(now)
    validate(before)
    classification = {}
    assert passive.background_role(now, before, now["windows"][key], classification,
                                   operation_scope="silent-install") is None
    assert classification["predicate"] == "passive.role." + predicate
    with pytest.raises((historical.InfrastructureFailure, qa.FunctionalStageError)) as caught:
        policy(now, before)
    if isinstance(caught.value, qa.FunctionalStageError):
        assert caught.value.failure_code == terminal
    else:
        assert caught.value.receipt["infrastructure_code"] == terminal


def synthetic_catalog(process):
    path = r"C:\Windows\System32\CatRoot\{F750E6C3-38EE-11D1-85E5-00C04FC295EE}\synthetic.cat"
    stamp = {"attributes": 32, "volume": 1, "file_index": 2, "bytes": 16, "creation": 3, "last_write": 4}
    member = {"final_path": process["path"], "sha256": process["sha256"], "stamp": stamp}
    cat = {"final_path": path, "sha256": "d" * 64, "stamp": stamp}
    trust = {"trusted": True, "microsoft_leaf": True, "leaf_sha256": "e" * 64,
             "state_closed": True, "policy": "cache-only-no-revocation", "status": "0x00000000"}
    return {"trust": trust, "evidence": {"schema": catalog.SCHEMA, "member_path": process["path"],
        "expected_sha256": process["sha256"], "member_before": member, "member_after": copy.deepcopy(member),
        "attempts": [{"algorithm": "SHA256", "native_member_hash": "a" * 64, "catalog_path": path,
                      "catalog_before": cat, "catalog_after": copy.deepcopy(cat), "trust": copy.deepcopy(trust)}],
        "binding_stable": True, "cleanup": {"member_closed": True, "catalog_files_closed": 1,
            "catalogs_released": 1, "contexts_released": 1, "errors": []}}}


@pytest.mark.parametrize("mutation,accepted", [(None, True), ("missing", False), ("changed", False), ("error", False)])
def test_closed_nosignature_catalog_fallback_is_measured_by_real_policy(mutation, accepted):
    now = snapshot()
    for pid in ("10", "20", "30", "50"):
        now["passive"]["signers"][pid].update(trusted=False, microsoft_leaf=False,
            leaf_sha256=None, status="0x800b0100")
        now["passive"].setdefault("catalogs", {})[pid] = synthetic_catalog(now["processes"][pid])
    before = copy.deepcopy(now)
    if mutation == "missing":
        for value in (now, before):
            value["passive"]["catalogs"].pop("30")
    elif mutation == "changed":
        now["passive"]["catalogs"]["30"]["trust"]["leaf_sha256"] = "f" * 64
        now["passive"]["catalogs"]["30"]["evidence"]["attempts"][0]["trust"]["leaf_sha256"] = "f" * 64
    elif mutation == "error":
        for value in (now, before):
            row = value["passive"]["catalogs"]["30"]
            row.update(trust=None, error="catalog.untrusted", cleanup=[])
    validate(now)
    validate(before)
    classification = {}
    assert passive.background_role(now, before, now["windows"]["500"], classification,
                                   operation_scope="silent-install") == (ROLES[500] if accepted else None)
    if accepted:
        policy(now, before)
    else:
        assert classification["failed_component"] == "catalog-" + mutation
        with pytest.raises(historical.InfrastructureFailure) as caught:
            policy(now, before)
        assert caught.value.receipt["infrastructure_code"] == "guard.new_owner"


@pytest.mark.parametrize("hwnd,mutation,root_calls,descendant_calls", [
    (100, None, 1, 1), (300, None, 1, 0), (500, None, 1, 0), (700, None, 0, 1),
    (100, "class-digest", 0, 0), (100, "root-owner-zero", 0, 0), (500, "geometry:rect", 0, 0),
    (100, "uia:native_hwnd=999", 0, 0), (100, "uia:control_type_id=50020", 0, 0),
    (100, "uia:is_dialog=true", 1, 0), (400, "uia:window_pattern=false", 1, 0),
])
def test_unchanged_short_circuit_evaluates_only_original_helpers(monkeypatch, hwnd, mutation, root_calls, descendant_calls):
    now = snapshot()
    before = copy.deepcopy(now)
    if mutation:
        stable_mutation(now, before, hwnd, mutation)
    validate(now)
    validate(before)
    calls = {"root_nonmodal": 0, "clear_descendants": 0}
    for helper in calls:
        original = getattr(passive, helper)
        def counted(*args, _helper=helper, _original=original, **kwargs):
            calls[_helper] += 1
            return _original(*args, **kwargs)  # Delegate real acceptance logic; no fake rejection.
        monkeypatch.setattr(passive, helper, counted)
    passive.background_role(now, before, now["windows"][str(hwnd)], {}, operation_scope="silent-install")
    assert calls == {"root_nonmodal": root_calls, "clear_descendants": descendant_calls}


def test_real_functional_policy_retains_original_silent_install_scope(monkeypatch):
    now = snapshot()
    before = copy.deepcopy(now)
    validate(now)
    scopes = []
    original = passive.background_role
    def measured(*args, **kwargs):
        scopes.append((kwargs["operation_scope"], kwargs["allow_preexisting_paging_notice"]))
        return original(*args, **kwargs)
    monkeypatch.setattr(passive, "background_role", measured)
    policy(now, before)
    assert scopes and set(scopes) == {("silent-install", False)}


PARTIAL_CASES = {
    "body-missing": "coverage-partial-body", "role-missing": "coverage-baseline-role",
    "warning": "coverage-warning", "rows-empty": "coverage-rows-empty",
    "scan-warning": "coverage-descendant-warning", "noncanonical-error": "coverage-canonical-error",
    "error-binding": "coverage-uia-error-binding", "owner-invalid": "coverage-owner-valid",
    "owner-mismatch": "coverage-owner-matches", "control-unknown": "coverage-control-known",
    "dialog": "coverage-nonmodal", "window-control": "coverage-window-control",
    "name": "coverage-name", "geometry": "coverage-geometry",
    "last-name": "coverage-last-name", "last-geometry": "coverage-last-geometry",
}


def partial_snapshot(mutation=None):
    value = snapshot()
    uia = value["passive"]["windows"]["200"]["uia"]
    rows = [body_row(50020, "Normal text", pid=10), body_row(50033, "unused", pid=10)]
    rows[-1]["name"] = unsupported_name()
    install_body(uia, rows)
    body = uia["body"]
    error = {"kind": "NativeFailure", "hresult": "0x00000000", "predicate": "passive.body.name"}
    body.update(complete=False, baseline_role="taskbar", text_complete=False, error=copy.deepcopy(error))
    uia["error"] = copy.deepcopy(error)
    if mutation == "body-missing":
        uia.pop("body")
    elif mutation == "role-missing":
        body.pop("baseline_role")
    elif mutation == "warning":
        rows[0]["name"] = name("Synthetic warning")
        body["warning_text"] = True
    elif mutation == "rows-empty":
        body.update(rows=[], text_complete=True)
    elif mutation == "scan-warning":
        uia["descendant_scan"]["warning"] = True
    elif mutation == "noncanonical-error":
        body["error"]["hresult"] = "0x80070005"
    elif mutation == "error-binding":
        uia["error"]["predicate"] = "passive.body.geometry"
    elif mutation == "owner-invalid":
        value["processes"]["10"]["pid"] = 0
    elif mutation == "owner-mismatch":
        value["processes"]["10"]["pid"] = 20
    elif mutation == "control-unknown":
        rows[-1]["properties"]["control_type_id"] = 99999
    elif mutation == "dialog":
        rows[-1]["properties"]["is_dialog"] = True
    elif mutation == "window-control":
        rows[-1]["properties"]["control_type_id"] = 50032
    elif mutation == "name":
        rows[-1]["name"] = {"state": "unavailable", "variant_tag": 13, "read_hresult": -2147024891,
            "check_hresult": None, "check_bool": None, "clear_hresult": 0, "bstr_units": None,
            "error": copy.deepcopy(ERROR)}
    elif mutation == "geometry":
        rows[-1]["geometry"] = {"state": "unavailable", "variant_tag": 13, "read_hresult": 0,
            "check_hresult": 0, "check_bool": 1, "clear_hresult": 0,
            "error": {"kind": "NativeFailure", "hresult": "0x00000000", "predicate": "passive.body.geometry.type"}}
        rows[-1]["name"] = name("Normal text")
        body.update(geometry_complete=False, text_complete=True)
    elif mutation == "last-name":
        rows[-1]["name"] = name("Normal text")
        body["text_complete"] = True
    elif mutation == "last-geometry":
        body["error"]["predicate"] = uia["error"]["predicate"] = "passive.body.geometry"
    return value


@pytest.mark.parametrize("mutation", [None, *PARTIAL_CASES])
def test_legally_partial_coverage_preserves_positive_applicability_and_real_rejection(mutation):
    now = partial_snapshot(mutation)
    before = copy.deepcopy(now)
    validate(now)
    validate(before)
    facts = {}
    role = passive.background_role(now, before, now["windows"]["200"], facts, operation_scope="silent-install")
    if mutation is None:
        assert role == "taskbar"
        policy(now, before)
    else:
        assert role is None and facts["failed_component"] == PARTIAL_CASES[mutation]
        with pytest.raises(historical.InfrastructureFailure) as caught:
            policy(now, before)
        assert caught.value.receipt["infrastructure_code"] == "guard.new_owner"
        assert caught.value.receipt["failed_component"] == PARTIAL_CASES[mutation]


def test_hidden_metadata_absence_is_legal_and_policy_skips_the_hidden_window():
    now = snapshot()
    now["windows"]["500"]["visible"] = False
    now["passive"]["windows"].pop("500")
    before = copy.deepcopy(now)
    validate(now)
    validate(before)
    facts = {}
    assert passive.background_role(now, before, now["windows"]["500"], facts, operation_scope="silent-install") is None
    assert facts["failed_component"] == "passive.role.contract01.p01"
    policy(now, before)  # Hidden HWNDs are ignored, not a functional-policy rejection.


def test_missing_baseline_metadata_hits_classifier_but_real_policy_blocks_changed_visibility_first():
    now = snapshot()
    before = copy.deepcopy(now)
    before["windows"]["500"]["visible"] = False
    before["passive"]["windows"].pop("500")
    validate(now)
    validate(before)
    facts = {}
    assert passive.background_role(now, before, now["windows"]["500"], facts, operation_scope="silent-install") is None
    assert facts["failed_component"] == "passive.role.contract01.p02"
    with pytest.raises(historical.InfrastructureFailure) as caught:
        policy(now, before)
    assert caught.value.receipt["infrastructure_code"] == "guard.baseline"


@pytest.mark.parametrize("blocked", ["leaf-regex", "geometry-incomplete", "coverage-rows-type", "body-warning", "performance-label-geometry"])
def test_upstream_schema_blocks_infeasible_deeper_components_without_counting_policy_coverage(blocked):
    now = snapshot()
    if blocked == "leaf-regex":
        now["passive"]["signers"]["30"]["leaf_sha256"] = "not-a-sha256"
        predicate = "passive.validate.signer.06"
    elif blocked == "geometry-incomplete":
        now["passive"]["windows"]["500"]["rect"] = None
        predicate = "passive.validate.geometry.08"
    elif blocked == "coverage-rows-type":
        now = partial_snapshot()
        now["passive"]["windows"]["200"]["uia"]["body"]["rows"] = {}
        predicate = "passive.body.schema"
    elif blocked == "body-warning":
        before = copy.deepcopy(now)
        stable_mutation(now, before, 100, "body-warning")
        now["passive"]["windows"]["100"]["uia"]["descendant_scan"]["warning"] = False
        predicate = "passive.body.schema"
    else:
        row = now["passive"]["windows"]["700"]["uia"]["body"]["rows"][0]
        row["geometry"] = {"state": "unavailable", "variant_tag": 13, "read_hresult": 0,
            "check_hresult": 0, "check_bool": 1, "clear_hresult": 0,
            "error": {"kind": "NativeFailure", "hresult": "0x00000000", "predicate": "passive.body.geometry.type"}}
        predicate = "passive.body.schema"
    with pytest.raises(passive.PassivePredicateFailure) as caught:
        validate(now)  # The unchanged evidence validator creates this actual failure.
    assert caught.value.code == predicate


@pytest.mark.parametrize("variant,hwnd,mutation,candidate", [
    ("approved", 100, None, None), ("desktop", 100, "uia:native_hwnd=999", "desktop"),
    ("taskbar", 200, "taskbar-duplicate", "taskbar"), ("helper", 300, "foreground", "explorer-helper"),
    ("terminal", 400, "dialog-read", "terminal"), ("pseudoconsole", 500, "foreground", "pseudoconsole"),
    ("performance", 700, "body-label", "performance"), ("unknown", 100, "unknown-class", "unknown"),
])
def test_seven_categories_reach_real_entry_log_stdout_result_summary_and_validator(
    readback_entry, monkeypatch, variant, hwnd, mutation, candidate
):
    now = snapshot()
    before = copy.deepcopy(now)
    if mutation == "dialog-read":
        for value in (now, before):
            uia = value["passive"]["windows"]["400"]["uia"]
            uia["is_dialog"] = None
            uia["property_errors"]["is_dialog"] = {"kind": "NativeFailure", "hresult": "0x80070005",
                "predicate": "passive.uia.is_dialog.read"}
    elif mutation:
        stable_mutation(now, before, hwnd, mutation)
    validate(now)
    validate(before)
    monkeypatch.setattr(packer, "pack_verified_payload", lambda *_args, **_kwargs: {})
    observed = []
    def flow(_context, _packed, _root, _source, _started, stages, _readings, **kwargs):
        progress = kwargs["stage_diagnostics"]
        progress.infrastructure_error_type = historical.InfrastructureFailure
        progress.enter("baseline_for_shipping", "window-policy")
        try:
            policy(now, before)  # The actual production policy creates the failure.
        except historical.InfrastructureFailure as error:
            observed.append(copy.deepcopy(error.receipt))
            stages["baseline_for_shipping"] = "blocked"
            progress.failed(error)
            raise
        stages["baseline_for_shipping"] = "passed"
    monkeypatch.setattr(qa, "functional_native_flow", flow)
    result, summary = readback_entry.run(allow_historical_logs=True)
    stage = summary["stage_diagnostics"]["baseline_for_shipping"]
    assert stage == result["stage_diagnostics"]["baseline_for_shipping"]
    failed_logs = [row for row in readback_entry.public_logs if row["state"] == "failed"]
    if variant == "approved":
        assert stage == stage_api.row("completed") and not observed and not failed_logs
        return
    receipt = stage["observer_failure"]
    assert stage["failure_code"] == "historical-guard.new_owner"
    assert receipt == failed_logs[-1]["observer_failure"]
    fields = ("background_candidate", "failed_component", "background_property_errors", "background_error")
    assert {field: receipt[field] for field in fields} == {field: observed[0][field] for field in fields}
    assert receipt["background_candidate"] == candidate
    assert receipt["failed_component"] == ("root-dialog" if mutation == "dialog-read" else expected_component(hwnd, mutation))
    assert stage_api.safe_historical_receipt(receipt) == receipt
    if mutation == "dialog-read":
        assert receipt["background_property_errors"] == [{"property": "is_dialog",
            "predicate": "passive.uia.is_dialog.read", "hresult": "0x80070005", "cleanup_reported": False}]
        assert receipt["background_error"] is None
        assert receipt["observer_primitive"] == "passive.role.operation"
    assert qa.check_safe_functional_summary(readback_entry.output / "reports/summary.json",
        result["summary"]["sha256"], {"commit": "a" * 40, "tree": "b" * 40})["safe_public_summary"]
