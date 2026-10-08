"""Synthetic action-scope and Setup exit regressions; no native execution."""

from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import psutil
import pytest
from test_cloud_windows_phase_diagnostics import driver as driver_fixture
from test_cloud_windows_window_guard import Function

from scripts import cloud_windows_historical_diagnostic as d

driver = driver_fixture
SYNTHETIC_ROOT = Path("C:/synthetic") if d.sys.platform == "win32" else Path("/synthetic")


def target_evidence(uia=None):
    diagnostics = d.target_nonmodal_diagnostics(uia or {"is_dialog": False, "is_modal": False,
                                                       "window_pattern": True, "property_errors": {}})
    return {"target_root_facts": {key: diagnostics["root_nonmodal"] if key == "root_nonmodal" else True
                                   for key in d.TARGET_ROOT_FACTS},
            "target_nonmodal_diagnostics": diagnostics}


@pytest.mark.parametrize("fault", ["dialog", "modal", "unknown"])
def test_owned_app_read_allows_dialog_modal_and_unrelated_property_unknown(target_worker, fault):
    target_worker.fault = fault
    value = d.execute_window_observer(SOURCE, direct_baseline=True)
    assert d.valid_gui_binding(value, SOURCE, GUI_TARGET)
    diagnostics = value["target_nonmodal_diagnostics"]
    assert diagnostics["required_for_owned_target"] is False and diagnostics["root_nonmodal"] is False
    assert all(value["target_root_facts"][key] for key in d.TARGET_IDENTITY_FACTS)
    assert target_worker.owner_reads == 2 and target_worker.metadata_reads == 1
    assert target_worker.closed == [True]
    expected = {"dialog": "is_dialog_false", "modal": "is_modal_false", "unknown": "property_errors_empty"}[fault]
    assert diagnostics["predicates"][expected] is False


@pytest.mark.parametrize("key,changed,failed_predicate,state", [
    ("is_dialog", True, "is_dialog_false", "true"),
    ("is_modal", True, "is_modal_false", "true"),
    ("window_pattern", None, "window_pattern_boolean", "unmeasured"),
    ("window_pattern", "SECRET-provider-value", "window_pattern_boolean", "invalid"),
    ("is_dialog", None, "is_dialog_false", "unmeasured"),
    ("is_modal", None, "is_modal_false", "unmeasured"),
])
def test_each_strict_nonmodal_predicate_is_recorded_without_guessing(key, changed,
                                                                  failed_predicate, state):
    import json

    uia = {"is_dialog": False, "is_modal": False, "window_pattern": True, "property_errors": {}}
    uia[key] = changed
    value = d.target_nonmodal_diagnostics(uia)
    assert d.valid_target_nonmodal_diagnostics(value)
    assert value["root_nonmodal"] == d.passive.root_nonmodal(uia) is False
    assert value["predicates"][failed_predicate] is False
    assert value["properties"][key] == state and value["required_for_owned_target"] is False
    assert "SECRET" not in json.dumps(value)


@pytest.mark.parametrize("key", list(d.passive.PROPERTIES))
@pytest.mark.parametrize("cleanup,hresult", [(False, "0x00000000"), (True, "0x00000000"),
                                          (False, "0x80070005")])
def test_all_already_sampled_property_errors_keep_fixed_code_and_hresult(key, cleanup, hresult):
    uia = {"is_dialog": False, "is_modal": False, "window_pattern": True,
           "property_errors": {key: {"predicate": f"passive.uia.{key}.unsupported", "hresult": hresult}}}
    uia[key] = None
    if cleanup:
        uia["property_errors"][key]["cleanup"] = ["passive.root_uia.VariantClear"]
    value = d.target_nonmodal_diagnostics(uia)
    assert d.valid_target_nonmodal_diagnostics(value)
    assert value["root_nonmodal"] == d.passive.root_nonmodal(uia) is False
    assert value["predicates"]["property_errors_empty"] is False
    expected_unsupported = not cleanup and hresult == "0x00000000"
    assert value["properties"][key] == ("unsupported" if expected_unsupported else "failed")
    assert value["property_errors"][key] == {
        "predicate": f"passive.uia.{key}.unsupported", "hresult": hresult,
        "cleanup_reported": cleanup, "canonical_unsupported": expected_unsupported}


def test_uia_root_error_is_distinct_from_nonmodal_and_remains_binding_failure(target_worker, monkeypatch):
    original = d.passive.native_window

    def metadata(*a, **k):
        value = original(*a, **k)
        value["uia"]["error"] = {"message": "SECRET-root-error"}
        return value

    monkeypatch.setattr(d.passive, "native_window", metadata)
    value = d.execute_window_observer(SOURCE, direct_baseline=True)
    assert value["failure"]["target_root_facts"]["root_read_succeeded"] is False
    diag = value["failure"]["target_nonmodal_diagnostics"]
    assert diag["predicates"]["uia_error_absent"] is False and diag["root_nonmodal"] is False
    assert d.valid_target_nonmodal_diagnostics(diag)
    assert target_worker.closed == [True] and "bound" not in value


def test_nonmodal_diagnostics_sanitize_unknown_property_errors_and_values():
    import json

    value = d.target_nonmodal_diagnostics({"is_dialog": None, "is_modal": "SECRET-value",
        "property_errors": {"SECRET-key": {"message": "SECRET-caption"},
                            "is_dialog": {"predicate": "SECRET-predicate", "hresult": "SECRET-url"}}})
    assert d.valid_target_nonmodal_diagnostics(value) and value["unknown_property_error"] is True
    assert value["property_errors"]["is_dialog"]["predicate"] == "unknown"
    assert value["property_errors"]["is_dialog"]["hresult"] is None
    assert "SECRET" not in json.dumps(value)


@pytest.mark.parametrize("fault", ["extra", "schema", "required", "missing-predicate", "bool-as-int",
                                  "bad-state", "missing-property", "unknown-error", "raw-predicate",
                                  "raw-hresult", "raw-cleanup", "inconsistent"])
def test_nonmodal_transport_rejects_malformed_or_raw_diagnostics(fault):
    value = target_evidence()["target_nonmodal_diagnostics"]
    if fault == "extra":
        value["caption"] = "SECRET"
    elif fault == "schema":
        value["schema"] = "other"
    elif fault == "required":
        value["required_for_owned_target"] = True
    elif fault == "missing-predicate":
        value["predicates"].pop("is_modal_false")
    elif fault == "bool-as-int":
        value["predicates"]["is_modal_false"] = 0
    elif fault == "bad-state":
        value["properties"]["is_modal"] = {"SECRET": "text"}
    elif fault == "missing-property":
        value["properties"].pop("is_modal")
    elif fault == "inconsistent":
        value["root_nonmodal"] = not value["root_nonmodal"]
    else:
        error = {"predicate": "passive.uia.is_modal.unsupported", "hresult": "0x00000000",
                 "cleanup_reported": False, "canonical_unsupported": True}
        value["property_errors"]["SECRET" if fault == "unknown-error" else "is_modal"] = error
        if fault == "raw-predicate":
            error["predicate"] = "SECRET"
        elif fault == "raw-hresult":
            error["hresult"] = "SECRET"
        elif fault == "raw-cleanup":
            error["cleanup_reported"] = ["SECRET"]
    assert not d.valid_target_nonmodal_diagnostics(value)
    cleaned = d.HistoricalChildFailure("child.observation_failed", {"target_nonmodal_diagnostics": value})
    assert "target_nonmodal_diagnostics" not in cleaned.receipt["child_process"]


@pytest.mark.parametrize("nonmodal", ["dialog", "modal", "unsupported"])
def test_modal_or_unknown_owned_login_reads_and_fresh_functional_close_complete(direct_driver,
                                                                              monkeypatch, nonmodal):
    original = d.run_json
    uia = {"is_dialog": nonmodal == "dialog", "is_modal": nonmodal == "modal",
           "window_pattern": True, "property_errors": {}}
    if nonmodal == "unsupported":
        uia["is_dialog"] = None
        uia["property_errors"] = {"is_dialog": {"predicate": "passive.uia.is_dialog.unsupported",
                                               "hresult": "0x00000000"}}
    reads = []

    def run(*a, **k):
        value = original(*a, **k)
        if k.get("role") == "observation":
            value.update(target_evidence(uia))
        elif a[0] == "winapp":
            reads.append(a[2])
        return value

    monkeypatch.setattr(d, "run_json", run)
    result = direct_driver.execute()
    assert result["passed"], result["failure"]
    assert result["steps"]["ordinary_setup_install"]["completed"]
    assert result["steps"]["ordinary_setup_install"]["process_exit_observation"]["exit_code"] == 0
    assert all(v["completed"] for v in result["steps"]["two_cold_native_launches"])
    assert result["last_target_root_facts"]["root_nonmodal"] is False
    assert result["last_target_nonmodal_diagnostics"]["required_for_owned_target"] is False
    assert reads.count("get-property") == 4 and reads.count("get-value") == 4
    assert result["infrastructure_checks"]["app.close_message"]["state"] == "complete"
    assert result["infrastructure_checks"]["app.close_owner"]["conditions"]["identity_stable"] is True


@pytest.mark.parametrize("fault", ["selector", "disabled", "offscreen", "size", "type", "password",
                                  "property-error", "value-selector", "value-text", "value-error"])
def test_changed_login_or_unknown_confirmation_cannot_inherit_close_eligibility(direct_driver,
                                                                              monkeypatch, fault):
    original = d.run_json
    properties = []

    def run(*a, **k):
        if k.get("role") == "observation":
            value = original(*a, **k)
            value.update(target_evidence({"is_dialog": True, "is_modal": True, "window_pattern": True}))
            return value
        if a[0] == "winapp" and a[2] == "get-property":
            properties.append(1)
            if len(properties) == 2 and fault == "property-error":
                raise d.HistoricalChildFailure("child.uia_failed", {"uia_error_code": "stale_element"})
            value = original(*a, **k)
            if len(properties) == 2:
                if fault == "selector":
                    value["elementId"] = "unproved-confirmation"
                for key, changed in {"disabled": ("isEnabled", False), "offscreen": ("isOffscreen", True),
                                     "size": ("width", 0), "type": ("type", "Button"),
                                     "password": ("isPassword", True)}.items():
                    if fault == key:
                        value["element"][changed[0]] = changed[1]
            return value
        if a[0] == "winapp" and a[2] == "get-value" and len(properties) == 2:
            if fault == "value-error":
                raise d.HistoricalChildFailure("child.uia_failed", {"uia_error_code": "stale_element"})
            value = original(*a, **k)
            if fault == "value-selector":
                value["elementId"] = "unproved-confirmation"
            elif fault == "value-text":
                value["text"] = "unknown confirmation content"
            return value
        return original(*a, **k)

    monkeypatch.setattr(d, "run_json", run)
    result = direct_driver.execute()
    assert not result["passed"] and result["failure"]["step"] == "two_cold_native_launches"
    assert result["steps"]["ordinary_setup_install"]["completed"]
    assert result["steps"]["ordinary_setup_install"]["exit_code"] == 0
    assert result["steps"]["two_cold_native_launches"][0]["completed"] is False
    assert "app.close_message" not in result["infrastructure_checks"]
    assert result["forced_cleanup"] and result["last_target_root_facts"]["root_nonmodal"] is False


def test_default_os_baseline_nonmodal_policy_remains_strict_for_dialogs_and_unknowns():
    for uia in ({"is_dialog": True, "is_modal": False, "window_pattern": True},
                {"is_dialog": False, "is_modal": True, "window_pattern": True},
                {"is_dialog": None, "is_modal": False, "window_pattern": True}):
        assert d.passive.root_nonmodal(uia) is False


@pytest.mark.parametrize("mode,exit_code", [(None, 0), ("setup.exit", 9)])
def test_setup_exit_poll_is_retained_including_success_after_final_step_update(
    driver,
    mode,
    exit_code,  # noqa: F811
):  # noqa: F811
    driver.mode = mode
    r = driver.execute()
    setup = r["steps"]["ordinary_setup_install"]
    assert setup["process_exit_observation"] == {
        "exit_code": exit_code,
        "observed_at": "setup-wait",
        "before_forced_cleanup": True,
    }
    assert setup["process_status"]["exit_code"] == exit_code
    if exit_code:
        assert not setup["completed"] and r["failure"]["infrastructure_code"] == "setup.exit"
    else:
        assert setup["completed"] and setup["exit_code"] == 0


def test_zero_exit_before_post_wait_guard_failure_does_not_qualify_install(driver, monkeypatch):  # noqa: F811
    original = d.observe_windows

    def observe(*args, **kwargs):
        if 100 in driver.processes:
            raise d.ObserverPrimitiveFailure("snapshot.guard.untracked")
        return original(*args, **kwargs)

    monkeypatch.setattr(d, "observe_windows", observe)
    r = driver.execute()
    setup = r["steps"]["ordinary_setup_install"]
    assert r["failure"]["observer_primitive"] == "snapshot.guard.untracked"
    assert setup["process_exit_observation"]["exit_code"] == 0 and not setup["completed"]
    assert "two_cold_native_launches" not in r["steps"] and not r["current_candidate_qualified"]


def test_cleanup_poll_exit_is_labelled_without_replacing_original_guard_failure(
    driver,
    monkeypatch,  # noqa: F811
):  # noqa: F811
    original_start, original_observe = d.subprocess.Popen, d.observe_windows

    def start(*args, **kwargs):
        child = original_start(*args, **kwargs)
        if child.pid == 100:
            calls = []

            def poll():
                calls.append(1)
                if len(calls) == 1:
                    return None
                child.returncode = 0
                driver.processes[100].alive = False
                return 0

            child.poll = poll
        return child

    def observe(*args, **kwargs):
        if 100 in driver.processes:
            raise d.ObserverPrimitiveFailure("snapshot.guard.untracked")
        return original_observe(*args, **kwargs)

    monkeypatch.setattr(d.subprocess, "Popen", start)
    monkeypatch.setattr(d, "observe_windows", observe)
    r = driver.execute()
    setup = r["steps"]["ordinary_setup_install"]
    assert r["failure"]["observer_primitive"] == "snapshot.guard.untracked"
    assert setup["process_exit_observation"] == {
        "exit_code": 0,
        "observed_at": "cleanup-poll",
        "before_forced_cleanup": True,
    }
    assert not setup["completed"] and "two_cold_native_launches" not in r["steps"]


@pytest.fixture
def direct_driver(driver, monkeypatch):
    original = d.execute
    monkeypatch.setattr(
        d,
        "execute",
        lambda *a, **k: original(
            *a, **k, allow_preexisting_paging_notice=True, forbid_paging_configuration=False
        ),
    )
    driver.target_reads = []
    original_handle = d.read_owned_handle

    def handle(api, pid, *, include_image=True):
        value = original_handle(api, pid)
        if include_image:
            return value
        return {
            "pid": value["pid"],
            "creation": value["creation"],
            "exit_code": 259 if driver.processes[pid].alive else 0,
            "exited": not driver.processes[pid].alive,
        }

    monkeypatch.setattr(d, "read_owned_handle", handle)
    monkeypatch.setattr(d, "local_session_active", lambda _: True)
    monkeypatch.setattr(
        d,
        "observation_command",
        lambda source, **k: tuple(
            ["synthetic"] * 8
            + [
                "--observe-direct-baseline",
                "--source-commit",
                source["commit"],
                "--source-tree",
                source["tree"],
            ]
        ),
    )
    original_run = d.run_json

    def run(*a, **k):
        if k.get("role") == "observation":
            target = k["gui_target"]
            assert k["timeout"] == 15 and target["native_creation_filetime"] > 0
            driver.target_reads.append((target["hwnd"], target["pid"]))
            return {
                "schema": "costflow.bound_gui_target.v1",
                "source": {"commit": "1" * 40, "tree": "2" * 40},
                "target": target,
                "bound": True,
                "native_binding": [1, target["pid"], "d" * 64],
                "observer_runtime": {},
                **target_evidence(),
            }
        return original_run(*a, **k)

    monkeypatch.setattr(d, "run_json", run)
    monkeypatch.setattr(d, "gui_target_native_identity", lambda hwnd, pid, *a: (1, pid, "d" * 64))
    monkeypatch.setattr(
        d,
        "owned_visible_windows",
        lambda tracked, image, checks: {
            hwnd: pid
            for hwnd, pid in d.visible_windows(checks).items()
            if pid in tracked and tracked[pid][1] == image
        },
    )
    monkeypatch.setattr(
        d,
        "observe_windows",
        lambda *a, **k: pytest.fail("Global desktop scan must not gate direct wait/actions"),
    )
    return driver


def test_direct_wait_and_target_actions_ignore_unknown_desktop_churn(direct_driver):
    direct_driver.mode = "guard.new_owner"
    result = direct_driver.execute()
    assert result["passed"], result["failure"]
    assert result["steps"]["ordinary_setup_install"]["completed"]
    assert result["steps"]["ordinary_setup_install"]["process_exit_observation"]["exit_code"] == 0
    assert result["steps"]["passive_baseline_precheck"]["performed"] is False
    assert (
        result["steps"]["silent_install_wait_contract"]["security_warning_absence_qualified"]
        is False
    )
    assert len(result["steps"]["two_cold_native_launches"]) == 2
    assert direct_driver.target_reads and all(pid >= 200 for _, pid in direct_driver.target_reads)
    assert all(hwnd != 999 for hwnd, _ in direct_driver.target_reads)


def test_direct_silent_setup_visible_lifecycle_window_can_exit_normally(direct_driver, monkeypatch):
    direct_driver.mode = "guard.setup_window"
    original = d.subprocess.Popen

    def start(*a, **k):
        child = original(*a, **k)
        if child.pid == 100:
            polls = []

            def poll():
                polls.append(1)
                if len(polls) == 1:
                    return None
                child.returncode = 0
                direct_driver.processes[100].alive = False
                return 0

            child.poll = poll
        return child

    monkeypatch.setattr(d.subprocess, "Popen", start)
    result = direct_driver.execute()
    assert result["passed"], result["failure"]
    assert result["steps"]["ordinary_setup_install"]["completed"]
    assert all(pid != 100 for _, pid in direct_driver.target_reads)


@pytest.mark.parametrize(
    "mode", ["setup.exit", "install.image", "install.updater", "install.version"]
)
def test_direct_zero_or_nonzero_exit_still_requires_installed_output(direct_driver, mode):
    direct_driver.mode = mode
    result = direct_driver.execute()
    assert not result["passed"]
    assert result["failure"]["infrastructure_code"] == mode
    assert not result["steps"]["ordinary_setup_install"]["completed"]
    assert "two_cold_native_launches" not in result["steps"]


def test_direct_unknown_blocking_reason_times_out_without_input(direct_driver):
    direct_driver.mode = "setup.timeout"
    result = direct_driver.execute()
    row = result["steps"]["ordinary_setup_install"]
    assert not result["passed"] and result["failure"]["infrastructure_code"] == "setup.timeout"
    assert row["wait_status"] == "blocked-timeout"
    assert row["blocking_reason"] == "unmeasured-no-input-wait"
    assert row["process_status"]["state"] == "running"
    assert not direct_driver.target_reads
    assert not row["completed"] and "two_cold_native_launches" not in result["steps"]


@pytest.mark.parametrize("fault", ["handle", "hash"])
def test_direct_wait_retains_owned_handle_and_frozen_hash(direct_driver, monkeypatch, fault):
    if fault == "handle":
        original = d.read_owned_handle

        def read(api, handle, **kwargs):
            row = original(api, handle, **kwargs)
            return {**row, "creation": 99999} if 100 in direct_driver.processes else row

        monkeypatch.setattr(d, "read_owned_handle", read)
    else:
        original = d.signatures._bound_file
        calls = []

        def bound(path, *a):
            if path.name == "synthetic-setup.exe" and 100 in direct_driver.processes:
                calls.append(1)
                if len(calls) > 1:
                    raise RuntimeError("synthetic hash mismatch")
            return original(path, *a)

        monkeypatch.setattr(d.signatures, "_bound_file", bound)
    result = direct_driver.execute()
    assert not result["passed"]
    assert not result["steps"]["ordinary_setup_install"]["completed"]
    assert "two_cold_native_launches" not in result["steps"]


@pytest.fixture
def target(monkeypatch):
    image = Path(GUI_TARGET["path"])
    state = SimpleNamespace(fault=None, owner_reads=0, hash_reads=0, metadata_reads=0)
    context = {
        "session_query_succeeded": True,
        "session_id": 2,
        "station_available": True,
        "station_is_winsta0": True,
        "thread_desktop_available": True,
        "thread_desktop_is_default": True,
    }
    monkeypatch.setattr(d, "default_desktop", lambda _: None)
    monkeypatch.setattr(
        d,
        "desktop_context",
        lambda: {**context, "session_id": 3} if state.fault == "session" else context,
    )
    monkeypatch.setattr(d, "local_process_session", lambda _: 2)
    monkeypatch.setattr(d, "local_session_active", lambda _: True)
    monkeypatch.setattr(
        d,
        "window_kind",
        lambda *a: "shipping-splash" if state.fault == "splash" else "login-candidate",
    )
    binding = {"api": None, "handle": 7, "identity": {"pid": 7, "creation": 8, "path": image}}
    monkeypatch.setattr(
        d, "read_owned_handle", lambda *a: {} if state.fault == "handle" else binding["identity"]
    )
    monkeypatch.setattr(
        psutil,
        "Process",
        lambda _: SimpleNamespace(
            create_time=lambda: 99.0 if state.fault == "birth" else 8.0,
            exe=lambda: str(image.with_name("foreign.exe")) if state.fault == "image" else str(image),
        ),
    )

    def bound(*a):
        state.hash_reads += 1
        if state.fault == "hash":
            raise RuntimeError("synthetic hash mismatch")

    monkeypatch.setattr(d.signatures, "_bound_file", bound)

    def owner(hwnd, pid):
        state.owner_reads += 1
        pid._obj.value = 9 if state.fault == "owner" else 7
        return 99 if state.fault == "thread-reuse" and state.owner_reads > 1 else 10

    def classname(hwnd, text, length):
        text.value = (
            "foreign" if state.fault == "class-reuse" and state.owner_reads > 1 else "QtWindow"
        )
        return len(text.value)

    api = SimpleNamespace(
        IsWindow=Function(lambda _: state.fault != "gone"),
        IsWindowVisible=Function(lambda _: state.fault != "hidden"),
        GetWindowThreadProcessId=Function(owner),
        GetClassNameW=Function(classname),
    )
    monkeypatch.setattr(d.ctypes, "WinDLL", lambda *a, **k: api, raising=False)

    def native(hwnd, **kwargs):
        state.metadata_reads += 1
        assert hwnd == 70 and kwargs["deadline"] > 0
        uia = {
            "pid": 9 if state.fault == "uia-owner" else 7,
            "native_hwnd": 71 if state.fault == "uia-hwnd" else 70,
            "control_type_id": 50033 if state.fault == "uia-type" else 50032,
            "is_dialog": state.fault == "dialog",
            "is_modal": state.fault == "modal",
            "window_pattern": True,
            "property_errors": {"is_modal": {}} if state.fault == "unknown" else {},
        }
        return {
            "root_owner_hwnd": 71 if state.fault == "root-owner" else 70,
            "parent_hwnd": 1 if state.fault == "parent" else 0,
            "uia": uia,
            **({"error": {}} if state.fault == "native-error" else {}),
        }

    monkeypatch.setattr(d.passive, "native_window", native)
    state.bind = lambda: d.bind_gui_target(
        70, 7, (8.0, image), {"bytes": 5, "sha256": "a" * 64}, binding, {}
    )
    return state


def test_gui_action_binds_only_concrete_target_twice(target):
    target.bind()
    assert target.owner_reads == 2 and target.hash_reads == 2 and target.metadata_reads == 1


@pytest.mark.parametrize(
    "fault",
    [
        "session",
        "splash",
        "handle",
        "birth",
        "image",
        "hash",
        "gone",
        "hidden",
        "owner",
        "thread-reuse",
        "class-reuse",
        "uia-owner",
        "uia-hwnd",
        "uia-type",
        "root-owner",
        "parent",
        "native-error",
    ],
)
def test_gui_target_rejects_ambiguous_reused_or_unbound_identity(target, fault):
    target.fault = fault
    with pytest.raises((d.InfrastructureFailure, RuntimeError)):
        target.bind()


def test_candidate_enumeration_ignores_foreign_and_disappeared_window(monkeypatch):
    image = SYNTHETIC_ROOT / "CostFlow.exe"

    def owner(hwnd, pid):
        pid._obj.value = {1: 999, 2: 0, 3: 7, 4: 8}[hwnd]
        return 0 if hwnd == 2 else 10

    api = SimpleNamespace(
        GetWindowThreadProcessId=Function(owner),
        IsWindowVisible=Function(lambda _: True),
        EnumWindows=Function(lambda cb, _: all(cb(hwnd, 0) for hwnd in range(1, 5))),
    )
    monkeypatch.setattr(d.ctypes, "WinDLL", lambda *a, **k: api, raising=False)
    monkeypatch.setattr(
        d.ctypes, "WINFUNCTYPE", lambda *a: lambda callback: callback, raising=False
    )
    assert d.owned_visible_windows(
        {7: (8.0, image), 8: (9.0, SYNTHETIC_ROOT / "Update.exe")}, image, {}
    ) == {3: 7}


SOURCE = {"commit": "1" * 40, "tree": "2" * 40}
GUI_TARGET = {
    "hwnd": 70,
    "pid": 7,
    "created": 8.0,
    "path": str(SYNTHETIC_ROOT / "CostFlow.exe"),
    "bytes": 5,
    "sha256": "a" * 64,
    "native_creation_filetime": 8,
}


@pytest.fixture
def target_worker(target, monkeypatch):
    import json

    for fn in ("check_python", "check_locks"):
        monkeypatch.setattr(d.cloud_dev, fn, lambda: None)
    monkeypatch.setattr(d, "selfcheck_source", lambda _: None)
    monkeypatch.setattr(
        d,
        "native_window_observation",
        lambda *a, **k: pytest.fail("Target proof must not enumerate the desktop"),
    )
    monkeypatch.setenv(
        "COSTFLOW_OBSERVER_GUI_TARGET", json.dumps({"source": SOURCE, "target": GUI_TARGET})
    )
    binding = {
        "api": None,
        "handle": 7,
        "identity": {"pid": 7, "path": Path(GUI_TARGET["path"]), "creation": 8},
    }
    monkeypatch.setattr(d, "hold_owned_handle", lambda pid, path: binding)
    target.closed = []
    monkeypatch.setattr(d, "close_owned_handle", lambda _: target.closed.append(True))
    return target


@pytest.fixture
def windows_target_worker(monkeypatch):
    class WindowsPath(PureWindowsPath):
        def resolve(self, strict=False):
            # Windows resolution adds the current drive to rooted drive-less paths.
            return self if self.is_absolute() else type(self)("C:/", self)

    monkeypatch.setattr(d, "sys", SimpleNamespace(**{**vars(d.sys), "platform": "win32"}))
    monkeypatch.setattr(d, "Path", WindowsPath)
    monkeypatch.setitem(GUI_TARGET, "path", str(WindowsPath("C:/synthetic/CostFlow.exe")))
    # Only this module's fixture constructor and the diagnostic backend use the injected paths.
    monkeypatch.setitem(globals(), "Path", WindowsPath)
    state = target.__wrapped__(monkeypatch)
    return target_worker.__wrapped__(state, monkeypatch)


@pytest.mark.parametrize("fault,code", [
    (None, None), ("dialog", None), ("modal", None), ("unknown", None),
    ("session", "guard.session"), ("splash", "window.kind"),
    ("birth", "guard.process"), ("image", "guard.process"), ("handle", "process.track"),
    ("gone", "window.alive"), ("hidden", "window.alive"), ("owner", "app.close_owner"),
    ("uia-owner", "guard.passive"), ("uia-hwnd", "guard.passive"),
    ("uia-type", "guard.passive"), ("root-owner", "guard.passive"),
    ("parent", "guard.passive"), ("native-error", "guard.passive"),
    ("thread-reuse", "guard.window_identity"), ("class-reuse", "guard.window_identity"),
    ("hash", "guard.observe"),
])
def test_windows_target_fixture_reaches_binding_and_closes_handle(windows_target_worker, fault, code):
    windows_target_worker.fault = fault
    value = d.execute_window_observer(SOURCE, direct_baseline=True)
    if code is None:
        assert d.valid_gui_binding(value, SOURCE, GUI_TARGET)
        assert windows_target_worker.metadata_reads == 1
    else:
        assert value["failure"]["infrastructure_code"] == code
        assert value["failure"]["stage"] == "target-binding" and "bound" not in value
    assert windows_target_worker.closed == [True]


@pytest.mark.parametrize("fault", ["wrong-source", "missing-field", "relative-path", "bool-pid", "bad-hash"])
def test_windows_target_fixture_keeps_request_rejection_before_handle(windows_target_worker, monkeypatch, fault):
    test_worker_rejects_unbound_target_request_before_native_read(windows_target_worker, monkeypatch, fault)


@pytest.mark.parametrize("path", ["/synthetic/CostFlow.exe", "C:synthetic/CostFlow.exe"])
def test_windows_target_fixture_rejects_drive_less_request_before_native_read(windows_target_worker, monkeypatch, path):
    import json

    request = {"source": SOURCE, "target": {**GUI_TARGET, "path": path}}
    monkeypatch.setenv("COSTFLOW_OBSERVER_GUI_TARGET", json.dumps(request))
    value = d.execute_window_observer(SOURCE, direct_baseline=True)
    assert value["failure"]["observer_primitive"] == "snapshot.json.envelope"
    assert windows_target_worker.metadata_reads == 0 and windows_target_worker.closed == []


def test_windows_target_fixture_preserves_primary_failure_on_cleanup_error(windows_target_worker, monkeypatch):
    test_target_primary_failure_survives_handle_cleanup_failure(windows_target_worker, monkeypatch)


def test_target_worker_early_return_is_source_bound_and_handle_closed(target_worker):
    value = d.execute_window_observer(SOURCE, direct_baseline=True)
    assert d.valid_gui_binding(value, SOURCE, GUI_TARGET)
    assert target_worker.closed == [True]
    assert target_worker.metadata_reads == 1


@pytest.mark.parametrize(
    "fault", ["uia-owner", "uia-hwnd", "thread-reuse", "class-reuse", "hash"]
)
def test_target_worker_failure_closes_handle_without_ui_action(target_worker, fault):
    target_worker.fault = fault
    value = d.execute_window_observer(SOURCE, direct_baseline=True)
    assert value["failure"]["stage"] == "target-binding"
    assert target_worker.closed == [True]
    assert "bound" not in value


@pytest.mark.parametrize(
    "fault", ["wrong-source", "missing-field", "relative-path", "bool-pid", "bad-hash"]
)
def test_worker_rejects_unbound_target_request_before_native_read(
    target_worker, monkeypatch, fault
):
    import json

    request = {"source": SOURCE, "target": dict(GUI_TARGET)}
    if fault == "wrong-source":
        request["source"] = {"commit": "0" * 40, "tree": "2" * 40}
    elif fault == "missing-field":
        del request["target"]["created"]
    elif fault == "relative-path":
        request["target"]["path"] = "relative.exe"
    elif fault == "bool-pid":
        request["target"]["pid"] = True
    else:
        request["target"]["sha256"] = "bad"
    monkeypatch.setenv("COSTFLOW_OBSERVER_GUI_TARGET", json.dumps(request))
    value = d.execute_window_observer(SOURCE, direct_baseline=True)
    assert value["failure"]["observer_primitive"] == "snapshot.json.envelope"
    assert target_worker.metadata_reads == 0 and target_worker.closed == []


@pytest.mark.parametrize(
    "fault", ["source", "target", "schema", "native-pid", "native-thread", "extra", "not-bound"]
)
def test_parent_rejects_stale_or_unbound_target_response(fault):
    import copy

    value = {
        "schema": "costflow.bound_gui_target.v1",
        "source": SOURCE,
        "target": GUI_TARGET,
        "bound": True,
        "native_binding": [10, 7, "d" * 64],
        **target_evidence(),
    }
    value = copy.deepcopy(value)
    if fault == "source":
        value["source"]["commit"] = "0" * 40
    elif fault == "target":
        value["target"]["hwnd"] = 71
    elif fault == "schema":
        value["schema"] = "foreign"
    elif fault == "native-pid":
        value["native_binding"][1] = 8
    elif fault == "native-thread":
        value["native_binding"][0] = True
    elif fault == "extra":
        value["extra"] = "unbound"
    else:
        value["bound"] = False
    assert not d.valid_gui_binding(value, SOURCE, GUI_TARGET)


@pytest.mark.parametrize("fault", ["reused-target", "timeout", "wrong-source"])
def test_no_wm_close_when_last_target_binding_or_worker_fails(direct_driver, monkeypatch, fault):
    original = d.run_json
    if fault == "reused-target":
        monkeypatch.setattr(
            d, "gui_target_native_identity", lambda hwnd, pid, *a: (99, pid, "d" * 64)
        )
    else:

        def run(*a, **k):
            if k.get("role") == "observation" and ("property",) in direct_driver.calls:
                if fault == "timeout":
                    raise d.HistoricalChildFailure(
                        "child.timeout", {"timed_out": True, "worker_reaped": True}
                    )
                value = original(*a, **k)
                value["source"] = {"commit": "0" * 40, "tree": "2" * 40}
                return value
            return original(*a, **k)

        monkeypatch.setattr(d, "run_json", run)
    result = direct_driver.execute()
    assert not result["passed"] and result["failure"]["infrastructure_code"] in {
        "app.close_owner",
        "guard.passive",
    }
    assert not result["steps"]["two_cold_native_launches"][0]["completed"]
    assert "app.close_message" not in result["infrastructure_checks"]


@pytest.mark.parametrize("requested", [False, True])
def test_owned_worker_environment_clears_inherited_gui_target(monkeypatch, requested):
    import io
    import json

    calls = []
    inherited = {"COSTFLOW_OBSERVER_GUI_TARGET": "foreign"}
    monkeypatch.setattr(d, "environment", lambda: inherited.copy())
    monkeypatch.setattr(
        d.subprocess,
        "Popen",
        lambda args, **kwargs: calls.append((args, kwargs)) or SimpleNamespace(pid=123),
    )
    monkeypatch.setattr(d, "_verify_observation_process", lambda *a: None)
    args = tuple(
        ["synthetic"] * 8
        + [
            "--observe-direct-baseline",
            "--source-commit",
            SOURCE["commit"],
            "--source-tree",
            SOURCE["tree"],
        ]
    )
    d.observation_process(
        args,
        {"timeout_seconds": 15},
        io.BytesIO(),
        io.BytesIO(),
        gui_target=GUI_TARGET if requested else None,
    )
    assert (
        len(calls) == 1
        and calls[0][0] == args
        and len(args) == 13
        and calls[0][1]["shell"] is False
    )
    env = calls[0][1]["env"]
    if requested:
        assert json.loads(env["COSTFLOW_OBSERVER_GUI_TARGET"]) == {
            "source": SOURCE,
            "target": GUI_TARGET,
        }
    else:
        assert "COSTFLOW_OBSERVER_GUI_TARGET" not in env
    assert inherited["COSTFLOW_OBSERVER_GUI_TARGET"] == "foreign"


@pytest.mark.parametrize("fault", [None, "wrong-target", "timeout"])
def test_target_result_uses_real_run_json_validation_and_timeout_transport(monkeypatch, fault):
    import json

    args = tuple(
        ["synthetic"] * 8
        + [
            "--observe-direct-baseline",
            "--source-commit",
            SOURCE["commit"],
            "--source-tree",
            SOURCE["tree"],
        ]
    )
    monkeypatch.setattr(d, "observation_command", lambda *a, **k: args)

    def observe(args, metadata, outgoing, errors, *, gui_target):
        assert gui_target == GUI_TARGET and metadata["timeout_seconds"] == 15
        target = {**gui_target, "hwnd": 71} if fault == "wrong-target" else gui_target
        value = {
            "schema": "costflow.bound_gui_target.v1",
            "source": SOURCE,
            "target": target,
            "bound": True,
            "native_binding": [10, 7, "d" * 64],
            **target_evidence(),
        }
        metadata.update(
            exit_code=0, output_measured=True, worker_reaped=True, timed_out=fault == "timeout"
        )
        outgoing.write(json.dumps(value).encode())

    monkeypatch.setattr(d, "observation_process", observe)
    if fault is None:
        assert d.valid_gui_binding(
            d.run_json(*args, role="observation", timeout=15, gui_target=GUI_TARGET),
            SOURCE,
            GUI_TARGET,
            runtime=True,
        )
    else:
        with pytest.raises(d.HistoricalChildFailure) as caught:
            d.run_json(*args, role="observation", timeout=15, gui_target=GUI_TARGET)
        assert caught.value.receipt["diagnostic_code"] == (
            "child.timeout" if fault == "timeout" else "child.json_invalid"
        )
        assert caught.value.receipt["child_process"]["worker_reaped"] is True


def test_exited_setup_does_not_need_live_image_query(direct_driver, monkeypatch):
    original = d.read_owned_handle

    def read(api, handle, *, include_image=True):
        if include_image and handle == 100 and not direct_driver.processes[100].alive:
            raise d.ObserverPrimitiveFailure(
                "owned.handle.image", OSError(5, "synthetic exited image unavailable")
            )
        return original(api, handle, include_image=include_image)

    monkeypatch.setattr(d, "read_owned_handle", read)
    result = direct_driver.execute()
    assert result["passed"], result["failure"]
    assert result["steps"]["ordinary_setup_install"]["process_exit_observation"]["exit_code"] == 0


def test_target_primary_failure_survives_handle_cleanup_failure(target_worker, monkeypatch):
    target_worker.fault = "uia-owner"

    def close(_):
        raise d.ObserverPrimitiveFailure("owned.handle.close", OSError(5, "synthetic cleanup"))

    monkeypatch.setattr(d, "close_owned_handle", close)
    value = d.execute_window_observer(SOURCE, direct_baseline=True)
    assert value["failure"]["infrastructure_code"] == "guard.passive"
    assert value["failure"]["observer_cleanup_primitive"] == "owned.handle.close"


def test_stronger_configuration_stop_and_direct_wait_cannot_be_combined(driver):
    original = d.execute

    def execute(*a, **k):
        return original(
            *a, **k, allow_preexisting_paging_notice=True, forbid_paging_configuration=True
        )

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(d, "execute", execute)
        with pytest.raises(RuntimeError):
            driver.execute()
        assert not driver.processes.get(100)
    finally:
        monkeypatch.undo()


def test_modal_app_root_is_read_bound_and_retains_exact_boolean_predicates(target_worker):
    target_worker.fault = "modal"
    value = d.execute_window_observer(SOURCE, direct_baseline=True)
    assert d.valid_gui_binding(value, SOURCE, GUI_TARGET)
    facts = value["target_root_facts"]
    assert d.valid_target_root_facts(facts)
    assert facts["root_nonmodal"] is False and all(
        v for k, v in facts.items() if k != "root_nonmodal"
    )
    clean = d.HistoricalChildFailure("child.observation_failed", {"target_root_facts": facts})
    assert clean.receipt["child_process"]["target_root_facts"] == facts
    malformed = d.HistoricalChildFailure(
        "child.observation_failed", {"target_root_facts": {**facts, "caption": "secret"}}
    )
    assert "target_root_facts" not in malformed.receipt["child_process"]


@pytest.mark.parametrize("exited,exit_code", [(False, 259), (True, 0), (True, 259)])
def test_retained_process_object_state_never_queries_exited_image(monkeypatch, exited, exit_code):
    def times(handle, creation, exit_time, kernel, user):
        creation._obj.low = 8
        exit_time._obj.low = 9 if exited else 0
        return True

    def code(handle, value):
        value._obj.value = exit_code
        return True

    api = SimpleNamespace(
        GetProcessId=Function(lambda _: 7),
        GetProcessTimes=Function(times),
        GetExitCodeProcess=Function(code),
        QueryFullProcessImageNameW=Function(lambda *a: pytest.fail("No exited image query")),
    )
    value = d.read_owned_handle(api, 7, include_image=False)
    assert value == {"pid": 7, "creation": 8, "exited": exited, "exit_code": exit_code}


def test_target_request_cap_is_checked_before_json_parse(target_worker, monkeypatch):
    monkeypatch.setenv("COSTFLOW_OBSERVER_GUI_TARGET", "x" * 8193)
    monkeypatch.setattr(
        d.json, "loads", lambda *a: pytest.fail("Oversized target must not be parsed")
    )
    value = d.execute_window_observer(SOURCE, direct_baseline=True)
    assert value["failure"]["observer_primitive"] == "snapshot.json.envelope"
    assert target_worker.closed == [] and target_worker.metadata_reads == 0


@pytest.mark.parametrize("pid", [2**32, True])
def test_target_pid_has_native_32_bit_nonbool_bound(pid):
    assert not d.valid_gui_target({**GUI_TARGET, "pid": pid})
