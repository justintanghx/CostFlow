"""Synthetic scoped OS baseline rules; no native trust or installation qualification."""

import copy
import hashlib
import json
from pathlib import Path

import pytest
from test_cloud_windows_catalog import MEMBER, SHA, FakeNative, invoke
from test_cloud_windows_passive import scoped_fixture

from scripts import cloud_windows_historical_diagnostic as d
from scripts import cloud_windows_passive as p


def name(text):
    return {
        "state": "measured",
        "variant_tag": 8,
        "read_hresult": 0,
        "check_hresult": 0,
        "check_bool": 0,
        "clear_hresult": 0,
        "bstr_units": len(text),
        **p.bounded_private_text(text),
    }


def body_row(kind, text, pid=50, *, focus=False):
    return {
        "depth": 1,
        "properties": {
            "control_type_id": kind,
            "native_hwnd": 0,
            "pid": pid,
            "enabled": True,
            "offscreen": False,
            "is_dialog": False,
            "window_pattern": False,
            "is_modal": False,
            "keyboard_focus": focus,
        },
        "property_errors": {},
        "name": name(text),
        "geometry": {
            "state": "measured",
            "variant_tag": 0x2005,
            "read_hresult": 0,
            "check_hresult": 0,
            "check_bool": 0,
            "clear_hresult": 0,
            "rect": [10.0, 20.0, 100.0, 30.0],
        },
    }


def install_body(uia, rows):
    uia["body"] = {
        "schema": "costflow.private_uia_body.v1",
        "complete": True,
        "input_policy": "no-global-input",
        "warning_text": False,
        "rows": rows,
    }
    raw = [{**row["properties"], "depth": row["depth"]} for row in rows]
    uia["descendant_scan"] = {
        "view": "raw",
        "complete": True,
        "nodes": len(rows),
        "depth": max((row["depth"] for row in rows), default=0),
        "warning": False,
        "input_policy": "no-global-input",
        "sha256": hashlib.sha256(
            json.dumps(raw, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
    }


def performance(monkeypatch):
    s = scoped_fixture()
    s["processes"]["50"] = {
        "pid": 50,
        "created": 99.0,
        "path": MEMBER,
        "sha256": SHA,
        "session_id": 2,
    }
    s["windows"]["700"] = {
        "hwnd": 700,
        "tid": 701,
        "pid": 50,
        "visible": True,
        "owner_hwnd": 0,
        "class_sha256": hashlib.sha256(b"#32770").hexdigest(),
    }
    uia = {
        "root_only": True,
        "property_errors": {},
        "control_type_id": 50032,
        "native_hwnd": 700,
        "pid": 50,
        "enabled": True,
        "offscreen": False,
        "is_dialog": True,
        "window_pattern": True,
        "is_modal": False,
        "keyboard_focus": True,
        "private_name": name("System Properties"),
    }
    rows = [
        body_row(kind, label)
        for kind, labels in (
            (50000, ("OK", "Cancel", "Apply")),
            (50019, ("Visual Effects", "Advanced", "Data Execution Prevention")),
            (
                50013,
                (
                    "Let Windows choose what's best for my computer",
                    "Adjust for best appearance",
                    "Adjust for best performance",
                    "Custom:",
                ),
            ),
            (
                50002,
                (
                    "Animate controls and elements inside windows",
                    "Animate windows when minimizing and maximizing",
                    "Animations in the taskbar",
                    "Enable Peek",
                    "Fade or slide menus into view",
                    "Fade or slide ToolTips into view",
                    "Fade out menu items after clicking",
                    "Save taskbar thumbnail previews",
                ),
            ),
        )
        for label in labels
    ]
    install_body(uia, rows)
    s["passive"]["windows"]["700"] = {
        "class": "#32770",
        "parent_hwnd": 0,
        "root_owner_hwnd": 700,
        "rect": [0, 0, 500, 600],
        "cloaked": 0,
        "dpi_awareness": 0,
        "geometry_errors": {},
        "screen_intersects": True,
        "foreground": True,
        "uia": uia,
    }
    s["passive"]["signers"]["50"] = {
        "trusted": False,
        "microsoft_leaf": False,
        "leaf_sha256": None,
        "state_closed": True,
        "policy": "cache-only-no-revocation",
        "status": "0x800b0100",
    }
    s["passive"]["catalogs"] = {"50": invoke(monkeypatch, FakeNative())}
    return s


def validate(s):
    p.validate_evidence(s["passive"], s["windows"], s["processes"])


def test_catalog_only_bound_finite_settings_body_admits_without_dead_parent(monkeypatch):
    s = performance(monkeypatch)
    validate(s)
    assert "parent" not in s["processes"]["50"]
    assert s["passive"]["signers"]["50"]["status"] == "0x800b0100"
    assert (
        p.background_role(s, s, s["windows"]["700"], operation_scope="silent-install")
        == "preexisting-performance-options"
    )
    assert (
        d.guard_window_scope(s, s, "silent-install", {}, Path("synthetic.exe"), "a" * 64, {})
        == set()
    )
    assert p.background_role(s, s, s["windows"]["700"]) is None


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_catalog",
        "false_leaf",
        "unclosed",
        "hash",
        "catalog_path",
        "member_path",
        "cleanup",
        "warning",
        "unknown_text",
        "unknown_control",
        "missing_radio",
        "missing_effects",
        "caption_only",
        "root_modal",
        "root_binding",
        "new_owner",
        "secure_desktop",
        "inactive",
        "zero_box",
        "unknown_body",
        "extra_name",
        "extra_catalog",
    ],
)
def test_each_missing_trust_owner_content_or_desktop_proof_stops(monkeypatch, mutation):
    before = performance(monkeypatch)
    now = copy.deepcopy(before)
    uia = now["passive"]["windows"]["700"]["uia"]
    record = now["passive"]["catalogs"]["50"]
    if mutation == "missing_catalog":
        now["passive"]["catalogs"] = {}
    elif mutation == "extra_catalog":
        record["unexpected"] = "extra"
    elif mutation == "false_leaf":
        record["trust"]["microsoft_leaf"] = False
    elif mutation == "unclosed":
        record["trust"]["state_closed"] = False
    elif mutation == "hash":
        record["evidence"]["expected_sha256"] = "f" * 64
    elif mutation == "catalog_path":
        record["evidence"]["attempts"][0]["catalog_path"] = r"C:\Other\synthetic.cat"
    elif mutation == "member_path":
        now["processes"]["50"]["path"] = r"C:\Other\SystemPropertiesPerformance.exe"
    elif mutation == "cleanup":
        record["evidence"]["cleanup"]["errors"] = ["catalog.state_close"]
    elif mutation in {"warning", "unknown_text", "unknown_control"}:
        row = body_row(
            50020 if mutation != "unknown_control" else 50004,
            "WARNING: blocked"
            if mutation == "warning"
            else "Malware detected"
            if mutation == "unknown_text"
            else "",
        )
        install_body(uia, uia["body"]["rows"] + [row])
        if mutation == "warning":
            uia["body"]["warning_text"] = True
    elif mutation in {"missing_radio", "missing_effects", "caption_only"}:
        install_body(
            uia,
            [
                r
                for r in uia["body"]["rows"]
                if mutation != "caption_only"
                and r["properties"]["control_type_id"]
                != (50013 if mutation == "missing_radio" else 50002)
            ],
        )
    elif mutation == "root_modal":
        uia["is_modal"] = True
    elif mutation == "root_binding":
        uia["native_hwnd"] = 999
    elif mutation == "new_owner":
        now["processes"]["50"]["created"] += 1
    elif mutation == "secure_desktop":
        now["desktop"] = "WinSta0/Winlogon"
    elif mutation == "inactive":
        now["active"] = False
    elif mutation == "zero_box":
        uia["body"]["rows"][0]["geometry"]["rect"][2] = 0
    elif mutation == "unknown_body":
        uia["body"]["complete"] = False
    elif mutation == "extra_name":
        uia["private_name"]["unexpected"] = "extra"
    try:
        validate(now)
    except p.PassivePredicateFailure:
        return
    assert (
        p.background_role(now, before, now["windows"]["700"], operation_scope="silent-install")
        is None
    )


@pytest.mark.parametrize("hwnd", [100, 200, 400])
def test_scoped_typed_focus_is_retained_and_only_focus_changes_are_irrelevant(hwnd):
    before = scoped_fixture()
    now = copy.deepcopy(before)
    uia = now["passive"]["windows"][str(hwnd)]["uia"]
    row = body_row(50033, "Normal Item", pid=now["windows"][str(hwnd)]["pid"], focus=True)
    install_body(uia, [row])
    uia["keyboard_focus"] = True
    old = before["passive"]["windows"][str(hwnd)]["uia"]
    install_body(old, [copy.deepcopy(row)])
    old["body"]["rows"][0]["properties"]["keyboard_focus"] = False
    install_body(old, old["body"]["rows"])
    validate(before)
    validate(now)
    assert uia["keyboard_focus"] is True and row["properties"]["keyboard_focus"] is True
    assert d.operation_snapshot(now) == d.operation_snapshot(before)
    assert (
        p.background_role(now, before, now["windows"][str(hwnd)], operation_scope="silent-install")
        is not None
    )
    assert p.background_role(now, before, now["windows"][str(hwnd)]) is None
    row["name"] = name("Changed body")
    assert d.operation_snapshot(now) != d.operation_snapshot(before)


def test_scoped_canonical_unknown_listitem_needs_body_inspection_and_stays_unknown():
    row = body_row(50007, "Desktop item", pid=10)
    for key in ("is_dialog", "window_pattern", "is_modal", "native_hwnd"):
        row["properties"][key] = None
        row["property_errors"][key] = {
            "kind": "NativeFailure",
            "hresult": "0x00000000",
            "predicate": f"passive.uia.{key}.unsupported",
        }
    value = row["properties"] | {"property_errors": row["property_errors"]}
    assert not p.descendant_rejection_facts(value, 10)["nonmodal"]
    assert p.descendant_rejection_facts(value, 10, operation_scope="silent-install")["nonmodal"]
    with pytest.raises(p.PassivePredicateFailure, match="passive.body.unknown"):
        p.bounded_descendant_scan(
            0,
            10,
            lambda _: None,
            lambda _: None,
            lambda _: value,
            lambda _: None,
            lambda: True,
            operation_scope="silent-install",
        )
    uia = {}
    install_body(uia, [row])
    p.validate_private_body(uia, 10, lambda error: error.get("hresult") == "0x00000000")
    assert row["properties"]["is_dialog"] is None


@pytest.mark.parametrize(
    "mutation",
    [
        "hash",
        "nodes",
        "depth",
        "owner",
        "dialog",
        "window",
        "modal",
        "name_type",
        "name_size",
        "geometry_type",
        "geometry_clear",
        "text_total",
        "extra_witness",
    ],
)
def test_parent_rejects_forged_complete_body(mutation):
    row = body_row(50033, "Normal", pid=10)
    uia = {}
    install_body(uia, [row])
    if mutation in {"hash", "nodes", "depth"}:
        uia["descendant_scan"][{"hash": "sha256", "nodes": "nodes", "depth": "depth"}[mutation]] = (
            "a" * 64 if mutation == "hash" else 2
        )
    elif mutation in {"owner", "dialog", "window", "modal"}:
        row["properties"][
            {
                "owner": "pid",
                "dialog": "is_dialog",
                "window": "control_type_id",
                "modal": "is_modal",
            }[mutation]
        ] = 999 if mutation == "owner" else 50032 if mutation == "window" else True
        install_body(uia, [row])
    elif mutation == "name_type":
        row["name"]["variant_tag"] = 11
    elif mutation == "name_size":
        row["name"]["utf8_bytes"] += 1
    elif mutation == "geometry_type":
        row["geometry"]["variant_tag"] = 5
    elif mutation == "geometry_clear":
        row["geometry"]["clear_hresult"] = -1
    elif mutation == "text_total":
        install_body(uia, [body_row(50033, "N" * 512, pid=10) for _ in range(9)])
    else:
        uia["descendant_witness"] = {"state": "complete", "nodes": 1, "extra": 1}
    with pytest.raises(p.PassivePredicateFailure):
        p.validate_private_body(uia, 10, lambda _: False)


def test_same_historical_job_disabled_and_bounded_without_global_census():
    workflow = (d.ROOT / ".github/workflows/cloud-windows-historical-diagnostic.yml").read_text()
    assert (
        "false &&" in workflow
        and "timeout-minutes: 18" in workflow
        and "timeout-minutes: 12" in workflow
    )
    assert "retention-days: 1" in workflow and workflow.count("actions/upload-artifact@") == 1
    import inspect

    observer = inspect.getsource(d.native_window_observation)
    assert "catalog.catalog_trust" in observer and "collect_body=role is not None" in observer
    assert "non_target_inventory(" not in observer and "targeted_parent(" not in observer
    assert 'operation_scope="read-only" if role else None' in observer



def unsupported_name():
    return {"state": "unsupported", "variant_tag": 13, "read_hresult": 0,
            "check_hresult": 0, "check_bool": 1, "clear_hresult": 0, "bstr_units": None}


def structural_baseline(hwnd=200, kind=50033):
    s = scoped_fixture()
    key = str(hwnd)
    w = s["windows"][key]
    row = body_row(kind, "unused", pid=w["pid"])
    row["name"] = unsupported_name()
    uia = s["passive"]["windows"][key]["uia"]
    install_body(uia, [row, body_row(50020, "Normal text", pid=w["pid"])])
    uia["body"].update(baseline_role="taskbar" if hwnd == 200 else "terminal", text_complete=False)
    return s


@pytest.mark.parametrize("hwnd,kind,role", [(200, 50033, "taskbar"), (400, 50018, "preexisting-runner-terminal")])
def test_scoped_bound_baseline_structural_completeness_does_not_assert_text_coverage(hwnd, kind, role):
    before = structural_baseline(hwnd, kind)
    validate(before)
    now = copy.deepcopy(before)
    assert p.background_role(now, before, now["windows"][str(hwnd)], operation_scope="silent-install") == role
    assert not now["passive"]["windows"][str(hwnd)]["uia"]["body"]["text_complete"]
    assert p.background_role(now, before, now["windows"][str(hwnd)]) is None


@pytest.mark.parametrize("mutation", ["name_read", "name_check", "name_clear", "bool", "tag", "text", "units", "missing_role",
    "wrong_role", "unknown_root", "changed_birth", "changed_hash", "changed_body", "window", "dialog", "modal", "pattern", "geometry", "coverage"])
def test_structural_name_exception_keeps_all_other_gates(mutation):
    before = structural_baseline()
    now = copy.deepcopy(before)
    uia = now["passive"]["windows"]["200"]["uia"]
    row = uia["body"]["rows"][0]
    if mutation.startswith("name_"):
        row["name"][mutation.removeprefix("name_") + "_hresult"] = 1
    elif mutation in {"bool", "tag"}:
        row["name"]["check_bool" if mutation == "bool" else "variant_tag"] = 0
    elif mutation == "text":
        row["name"]["text"] = ""
    elif mutation == "units":
        row["name"]["bstr_units"] = 0
    elif mutation == "missing_role":
        uia["body"].pop("baseline_role")
    elif mutation == "wrong_role":
        uia["body"]["baseline_role"] = "terminal"
    elif mutation == "unknown_root":
        now["passive"]["windows"]["200"]["class"] = "other"
    elif mutation == "changed_birth":
        now["processes"]["10"]["created"] += 1
    elif mutation == "changed_hash":
        now["processes"]["10"]["sha256"] = "f" * 64
    elif mutation == "changed_body":
        uia["body"]["rows"][1]["name"] = name("Security alert")
    elif mutation == "window":
        row["properties"]["control_type_id"] = 50032
    elif mutation in {"dialog", "modal", "pattern"}:
        row["properties"][{"dialog":"is_dialog", "modal":"is_modal", "pattern":"window_pattern"}[mutation]] = True
    elif mutation == "geometry":
        row["geometry"]["clear_hresult"] = -1
    elif mutation == "coverage":
        uia["body"]["text_complete"] = True
    try:
        validate(now)
    except p.PassivePredicateFailure:
        return
    assert p.background_role(now, before, now["windows"]["200"], operation_scope="silent-install") is None


@pytest.mark.parametrize("hwnd", [100, 200, 300, 400, 500])
def test_catalog_member_trust_can_cover_each_exact_baseline_owner(monkeypatch, hwnd):
    from scripts import cloud_windows_catalog as catalog
    s = scoped_fixture()
    pid = str(s["windows"][str(hwnd)]["pid"])
    process = s["processes"][pid]
    process["sha256"] = SHA
    native = FakeNative(member_path=process["path"])
    monkeypatch.setattr(catalog, "_Native", lambda: native)
    result = catalog.catalog_trust(process["path"], SHA, s["passive"]["context"]["windows_directory"],
        p.time.monotonic() + 12, program_files=s["passive"]["context"]["program_files"])
    s["passive"]["catalogs"] = {pid: result}
    s["passive"]["signers"][pid].update(trusted=False, microsoft_leaf=False, leaf_sha256=None, status="0x800b0100")
    validate(s)
    assert p.background_role(s, copy.deepcopy(s), s["windows"][str(hwnd)], operation_scope="silent-install") is not None
    for status in ("0x800b010a", "0x800b0111"):
        changed = copy.deepcopy(s)
        changed["passive"]["signers"][pid]["status"] = status
        assert p.background_role(changed, copy.deepcopy(changed), changed["windows"][str(hwnd)], operation_scope="silent-install") is None



def test_verified_catalog_never_admits_an_unclassified_interactive_root(monkeypatch):
    s = performance(monkeypatch)
    s["passive"]["windows"]["700"]["class"] = "other"
    s["windows"]["700"]["class_sha256"] = hashlib.sha256(b"other").hexdigest()
    validate(s)
    assert p.background_role(s, copy.deepcopy(s), s["windows"]["700"], operation_scope="silent-install") is None


def test_unknown_structural_name_contributes_no_positive_performance_label(monkeypatch):
    s = performance(monkeypatch)
    uia = s["passive"]["windows"]["700"]["uia"]
    row = body_row(50018, "unused")
    row["name"] = unsupported_name()
    install_body(uia, uia["body"]["rows"] + [row])
    uia["body"].update(baseline_role="performance", text_complete=False)
    validate(s)
    assert p.benign_performance_body(uia)
    # The required positive labels remain mandatory even with structural completeness.
    rows = [r for r in uia["body"]["rows"] if r["name"].get("text") != "OK"]
    install_body(uia, rows)
    uia["body"].update(baseline_role="performance", text_complete=False)
    validate(s)
    assert not p.benign_performance_body(uia)



@pytest.mark.parametrize("kind", [50000, 50002, 50007, 50013, 50019, 50020])
def test_unknown_action_item_or_text_name_cannot_supply_positive_performance_assertions(monkeypatch, kind):
    s = performance(monkeypatch)
    uia = s["passive"]["windows"]["700"]["uia"]
    unknown = body_row(kind, "unused")
    unknown["name"] = unsupported_name()
    install_body(uia, uia["body"]["rows"] + [unknown])
    uia["body"].update(baseline_role="performance", text_complete=False)
    validate(s)
    assert p.clear_descendants(uia, operation_scope="silent-install")
    assert not p.benign_performance_body(uia)
    assert p.background_role(s, copy.deepcopy(s), s["windows"]["700"], operation_scope="silent-install") is None


def test_complete_warning_body_and_scan_are_negative_evidence_not_passive_clearance(monkeypatch):
    s = performance(monkeypatch)
    uia = s["passive"]["windows"]["700"]["uia"]
    warning = body_row(50020, "Synthetic temporary paging file notification")
    install_body(uia, uia["body"]["rows"] + [warning])
    uia["body"]["warning_text"] = uia["descendant_scan"]["warning"] = True
    validate(s)
    assert not p.clear_descendants(uia, operation_scope="silent-install")
    assert not p.background_role(s, copy.deepcopy(s), s["windows"]["700"], operation_scope="silent-install")
    uia["descendant_scan"]["warning"] = False
    with pytest.raises(p.PassivePredicateFailure):
        validate(s)


def test_new_name_policy_cannot_promote_a_retained_partial_body_to_native_acceptance():
    s = structural_baseline(kind=50008)
    uia = s["passive"]["windows"]["200"]["uia"]
    uia["body"]["complete"] = False
    uia["body"]["error"] = uia["error"] = {
        "kind": "NativeFailure", "hresult": "0x00000000", "predicate": "passive.body.name"
    }
    uia.pop("descendant_scan")
    validate(s)
    assert not p.clear_descendants(uia, operation_scope="silent-install")
    assert p.background_role(s, copy.deepcopy(s), s["windows"]["200"], operation_scope="silent-install") is None
