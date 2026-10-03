"""Synthetic census continuation, boundaries, privacy and lifecycle contracts."""

import copy
import json
from types import SimpleNamespace

import psutil
import pytest

from scripts import cloud_windows_diagnostic_census as c

SOURCE = {"commit": "a" * 40, "tree": "b" * 40}


class Backend:
    def __init__(self):
        self.events = []
        self.handles = [101, 102]

    def context(self, field):
        self.events.append(("context", field))
        return {
            "session": 1,
            "active": True,
            "station": "WinSta0",
            "thread_desktop": "Default",
            "input_desktop": "Default",
            "passive_context": {
                "shell_hwnd": 0,
                "console_hwnd": 0,
                "windows_directory": "C:\\Windows",
                "program_files": "C:\\Program Files",
            },
        }[field]

    def windows(self):
        self.events.append(("enumerate",))
        return list(self.handles)

    def window(self, hwnd, field):
        self.events.append((hwnd, field))
        return {
            "alive": True,
            "visible": True,
            "thread_process": (42, 43),
            "class": ("視窗-類別", 5, 512),
            "owner": 0,
            "parent": 0,
            "root_owner": hwnd,
        }[field]

    def geometry(self, hwnd):
        self.events.append((hwnd, "geometry"))
        return {
            "rect": [-1, -1, 100, 100],
            "cloaked": 0,
            "screen_intersects": True,
            "dpi_awareness": 2,
            "foreground": False,
            "geometry_errors": {},
        }

    def close(self):
        self.events.append(("closed",))

    def uia(self, hwnd, deadline):
        self.events.append((hwnd, "uia"))
        return c.project_uia(
            {
                key: 42
                if key == "pid"
                else hwnd
                if key == "native_hwnd"
                else 50033
                if kind is int
                else False
                for key, (_, kind) in c.passive.PROPERTIES.items()
            },
            hwnd,
            42,
        )


def processes(pids=(0, 4, 42), modify=None):
    events, constructions = [], {}

    def process(pid):
        constructions[pid] = constructions.get(pid, 0) + 1
        phase = constructions[pid]
        if modify:
            problem = modify(pid, phase, "construct")
            if isinstance(problem, Exception):
                raise problem

        def read(field):
            events.append((pid, phase, field))
            values = {
                "name": "System Idle Process"
                if pid == 0
                else "System"
                if pid == 4
                else "space Unicode 名稱.exe",
                "image": "" if pid in (0, 4) else "C:\\Windows\\space Unicode 名稱.exe",
                "birth": 0.0 if pid in (0, 4) else 100.0,
                "status": "running",
                "alive": True,
            }
            value = modify(pid, phase, field) if modify else NotImplemented
            if value is NotImplemented:
                value = values[field]
            if isinstance(value, Exception):
                raise value
            return value

        return SimpleNamespace(
            name=lambda: read("name"),
            exe=lambda: read("image"),
            create_time=lambda: read("birth"),
            status=lambda: read("status"),
            is_running=lambda: read("alive"),
        )

    return SimpleNamespace(pids=lambda: list(pids), Process=process), events


def census(ps=None, backend=None, **kwargs):
    engine = c.Census(ps or processes()[0], backend or Backend(), SOURCE, now=lambda: 0, **kwargs)
    collect = engine.run

    def run():
        report = collect()
        plan = c.make_plan(engine, SOURCE, "0" * 32)
        c.enrich_uia(
            report,
            plan,
            SOURCE,
            engine.deadline,
            reader=lambda hwnd, owner, deadline: engine.backend.uia(hwnd, deadline),
            now=engine.now,
            checkpoint=engine.checkpoint,
        )
        return report

    engine.run = run
    return engine


@pytest.mark.parametrize(
    "name",
    [
        "name with spaces.exe",
        "中文.exe",
        "[Public] name.exe",
        "x" * 257,
        "",
        "\u202ename.exe",
        "\0name.exe",
        "\ud800name.exe",
        None,
        b"bytes",
        True,
    ],
)
def test_all_return_shapes_continue_without_text_leak(name):
    ps, events = processes(
        modify=lambda pid, phase, field: name if pid == 42 and field == "name" else NotImplemented
    )
    snapshots = []
    engine = census(ps, checkpoint=lambda value: snapshots.append(copy.deepcopy(value)))
    result = engine.run()
    row = result["processes"][2]
    assert row["first"]["name"]["facts"]["python_type"] == c.python_type(name)
    assert (42, 2, "alive") in events
    assert len(result["windows"]) == 2 and result["windows"][1]["uia"]["state"] == "measured"
    assert result["coverage"]["all_rows_attempted"] is True
    assert result["strict_acceptance_qualified"] is result["release_qualified"] is False
    c.validate_safe(result)
    serialized = json.dumps(result)
    assert "space Unicode 名稱.exe" not in serialized and "C:\\\\Windows" not in serialized
    if isinstance(name, str) and name and len(name) < 256:
        assert name not in serialized
    # Process and geometry checkpoints exist before the first root provider.
    first_uia = next(i for i, v in enumerate(snapshots) if v["stage"] == "uia")
    assert any(v["stage"] == "geometry" for v in snapshots[:first_uia])


@pytest.mark.parametrize("pid", [0, 4, 42])
@pytest.mark.parametrize("phase", [1, 2])
@pytest.mark.parametrize("field", ["construct", *c.PROCESS_FIELDS])
@pytest.mark.parametrize("error", [psutil.AccessDenied(99), psutil.NoSuchProcess(99)])
def test_denial_exit_races_never_hide_later_rows_or_independent_fields(pid, phase, field, error):
    ps, events = processes(
        modify=lambda p, n, f: error if (p, n, f) == (pid, phase, field) else NotImplemented
    )
    result = census(ps).run()
    row = next(r for r in result["processes"] if r["pid_category"] == c.category(pid))
    observed = row["first" if phase == 1 else "readback"][field]
    assert observed["state"] == "error" and observed["error_kind"] == type(error).__name__
    assert result["coverage"]["all_requested_fields_measured"] is False
    assert result["coverage"]["all_rows_attempted"] is True
    assert len(result["processes"]) == 3 and len(result["windows"]) == 2
    assert result["windows"][1]["uia"]["state"] == "measured"
    if field != "construct":
        assert (pid, phase, "alive") in events
    c.validate_safe(result)


def test_simultaneous_invalid_names_birth_paths_states_and_window_errors_all_recorded():
    changes = {"name": "", "birth": float("nan"), "image": None, "status": 42, "alive": False}
    ps, _ = processes(
        modify=lambda pid, phase, field: (
            changes.get(field, NotImplemented) if pid == 42 else NotImplemented
        )
    )
    backend = Backend()
    original = backend.window

    def window(hwnd, field):
        if hwnd == 101 and field in {"class", "owner"}:
            raise PermissionError(5, "private-secret-commandline")
        return original(hwnd, field)

    backend.window = window
    result = census(ps, backend).run()
    assert all(f"process.{field}.shape" in result["anomaly_counts"] for field in c.PROCESS_FIELDS)
    assert all(f"window.first.{field}" in result["anomaly_counts"] for field in ("class", "owner"))
    assert result["windows"][1]["uia"]["state"] == "measured"
    assert "private-secret-commandline" not in json.dumps(result)


@pytest.mark.parametrize("field", c.WINDOW_FIELDS)
def test_bad_window_field_does_not_skip_geometry_uia_or_later_hwnd(field):
    backend = Backend()
    original = backend.window
    backend.window = lambda hwnd, key: (
        (_ for _ in ()).throw(OSError(5, "secret"))
        if hwnd == 101 and key == field
        else original(hwnd, key)
    )
    result = census(backend=backend).run()
    assert result["windows"][0]["first"][field]["state"] == "error"
    assert (
        result["windows"][0]["geometry"]["state"]
        == result["windows"][0]["uia"]["state"]
        == "measured"
    )
    assert result["windows"][1]["first"]["class"]["state"] == "measured"


def test_readback_races_and_enumeration_drift_are_complete_diagnostics_not_acceptance():
    ps, _ = processes(
        modify=lambda pid, phase, field: (
            101.0 if pid == 42 and phase == 2 and field == "birth" else NotImplemented
        )
    )
    enumerations = iter([[0, 4, 42], [0, 4, 99]])
    ps.pids = lambda: next(enumerations)
    result = census(ps).run()
    assert result["anomaly_counts"]["process.birth.changed"] == 1
    assert result["coverage"]["process_added"] == result["coverage"]["process_removed"] == 1
    assert result["coverage"]["process_enumeration_complete"] is True
    assert result["coverage"]["readbacks_stable"] is False
    assert result["strict_acceptance_qualified"] is False


def test_invalid_duplicate_enumeration_does_not_abort_valid_entries():
    ps, _ = processes((0, True, 42, 42, -1))
    result = census(ps).run()
    assert len(result["processes"]) == 2
    assert result["coverage"]["process_before"]["invalid_count"] == 2
    assert result["coverage"]["process_before"]["duplicate_count"] == 1
    assert result["coverage"]["process_enumeration_complete"] is False
    assert result["windows"][1]["uia"]["state"] == "measured"


def test_global_row_byte_and_deadline_caps_never_claim_all(monkeypatch):
    monkeypatch.setattr(c, "MAX_PROCESSES", 2)
    engine = census()
    result = engine.run()
    assert (
        "process.limit" in result["caps_hit"] and result["coverage"]["all_rows_attempted"] is False
    )
    monkeypatch.setattr(c, "MAX_PROCESSES", 1024)
    engine = census()
    engine.now = lambda: engine.deadline + 1
    result = engine.run()
    assert (
        "budget.deadline" in result["caps_hit"]
        and result["coverage"]["all_rows_attempted"] is False
    )
    monkeypatch.setattr(c, "MAX_BYTES", 21000)
    engine = census(checkpoint=c.validate_safe)
    result = engine.run()
    assert (
        "output.bytes" in result["caps_hit"] and result["coverage"]["all_rows_attempted"] is False
    )
    assert len(json.dumps(result).encode()) < c.MAX_BYTES


def test_unicode_flags_and_utf16_units_are_observations_not_a_validity_grammar():
    shape = c.text_shape("é中\U0001f680\u202e\0\ud800")
    assert shape["length"] == 6 and shape["utf16_units"] == 7
    assert (
        shape["non_ascii"]
        and shape["format"]
        and shape["nul"]
        and shape["control"]
        and shape["surrogate"]
    )
    assert shape["current_name_shape"] is True and shape["asset_filename_grammar"] is False


@pytest.mark.parametrize(
    "raw",
    [
        "C:\\Users\\private\\credentials",
        {"commandline": "secret"},
        {"name": "raw-name.exe"},
        {"image": "a" * 40},
        {"predicate": "not-a-fixed-code"},
        float("nan"),
        2**64,
    ],
)
def test_untrusted_receipt_boundary_rejects_raw_text_and_nonfinite_values(raw):
    with pytest.raises(ValueError):
        c.validate_safe(raw)


def test_checkpoint_roundtrip_and_source_qualification_boundaries(tmp_path):
    value = census().run()
    path = tmp_path / "receipt.json"
    c.write_checkpoint(path, value)
    assert c.read_checkpoint(path, SOURCE) == value
    assert not path.with_suffix(".writing").exists()
    value["strict_acceptance_qualified"] = True
    with pytest.raises(ValueError):
        c.write_checkpoint(path, value)


def test_uia_provider_timeout_is_reaped_and_later_roots_continue(monkeypatch):
    calls = []

    def owned(command, timeout):
        calls.append(command)
        if len(calls) == 1:
            return (
                b"",
                {
                    "timed_out": True,
                    "worker_reaped": True,
                    "worker_terminated": True,
                    "exit_code": 1,
                },
                None,
            )
        value = c.project_uia(
            {
                key: 50033 if kind is int else False
                for key, (_, kind) in c.passive.PROPERTIES.items()
            },
            102,
        )
        return (
            json.dumps(value).encode(),
            {"timed_out": False, "worker_reaped": True, "exit_code": 0},
            None,
        )

    monkeypatch.setattr(c, "owned", owned)
    monkeypatch.setattr(c, "census_command", lambda source, mode, *tail: (mode, *tail))
    monkeypatch.setattr(c.time, "monotonic", lambda: 0)
    backend = Backend()
    backend.uia = lambda hwnd, deadline: c.run_uia(SOURCE, hwnd, deadline, (42, 43), 1)
    result = census(backend=backend).run()
    assert "uia.lifecycle" in result["windows"][0]["uia"]["facts"]["anomaly_codes"]
    assert result["windows"][0]["uia"]["facts"]["lifecycle"]["worker_reaped"] is True
    assert result["windows"][1]["uia"]["facts"]["properties"]["enabled"]["state"] == "measured"
    assert len(calls) == 2


def test_uia_multiple_property_and_cleanup_anomalies_are_all_retained():
    codes = [f"passive.uia.{key}.variant_type" for key in c.passive.PROPERTIES]
    raw = {
        "property_errors": {
            key: {"predicate": code, "cleanup": ["passive.uia.release_element"]}
            for key, code in zip(c.passive.PROPERTIES, codes, strict=True)
        }
    }
    value = c.project_uia(raw, 101)
    assert set(value["anomaly_codes"]) == {*codes, "passive.uia.release_element"}
    assert all(value["properties"][key]["state"] == "error" for key in c.passive.PROPERTIES)
    c.validate_safe(value)


def test_pid_and_hwnd_never_survive_uia_projection():
    raw = {
        key: 77338822
        if key == "pid"
        else 99887766
        if key == "native_hwnd"
        else 50033
        if kind is int
        else False
        for key, (_, kind) in c.passive.PROPERTIES.items()
    }
    value = c.project_uia(raw, 99887766, 77338822)
    assert value["properties"]["pid"]["facts"]["matches_expected"] is True
    assert value["properties"]["native_hwnd"]["facts"]["matches_expected"] is True
    assert "77338822" not in json.dumps(value) and "99887766" not in json.dumps(value)


def test_census_command_reuses_qualified_bootstrap_without_touching_original(monkeypatch):
    original = (
        "C:/python.exe",
        "-I",
        "-S",
        "-B",
        "-c",
        c.strict.OBSERVER_BOOTSTRAP,
        "C:/site",
        "C:/strict.py",
        "--observe-windows",
        "--source-commit",
        SOURCE["commit"],
        "--source-tree",
        SOURCE["tree"],
    )
    monkeypatch.setattr(c.strict, "observation_command", lambda source: original)
    monkeypatch.setattr(c.strict, "local_image_path", lambda value: value)
    command = c.census_command(SOURCE, "--worker", "--checkpoint", "C:/external/worker.json")
    assert command[:7] == original[:7] and command[9:13] == original[9:13]
    assert command[8] == "--worker" and command[-2:] == ("--checkpoint", "C:/external/worker.json")
    assert original[8] == "--observe-windows"


@pytest.mark.parametrize("mode", ["denied", "malformed", "duplicate", "invalid", "backend-none"])
def test_partial_enumeration_cannot_vacuously_claim_complete_or_stable(mode):
    ps = processes(())[0]
    backend = Backend()
    backend.handles = []
    if mode == "denied":

        def fail():
            raise psutil.AccessDenied(42)

        ps.pids = fail
    elif mode == "malformed":
        ps.pids = lambda: {}
    elif mode == "duplicate":
        ps.pids = lambda: [42, 42]
    elif mode == "invalid":
        ps.pids = lambda: [True]
    else:
        backend = None
    result = c.Census(ps, backend, SOURCE, now=lambda: 0).run()
    assert result["coverage"]["all_rows_attempted"] is False
    assert result["coverage"]["all_requested_fields_measured"] is False
    assert result["coverage"]["readbacks_stable"] is False
    assert (
        result["coverage"]["window_set_stable" if mode == "backend-none" else "process_set_stable"]
        is False
    )
    c.validate_census(result)


@pytest.mark.parametrize("key", c.CONTEXT_FIELDS)
def test_malformed_context_shapes_are_typed_and_do_not_stop_processes(key):
    backend = Backend()
    original = backend.context
    backend.context = lambda field: {"arbitrary": "private"} if field == key else original(field)
    result = census(backend=backend).run()
    c.validate_census(result)
    assert len(result["processes"]) == 3
    assert result["strict_acceptance_qualified"] is False
    assert '"private"' not in json.dumps(result)


@pytest.mark.parametrize(
    "mutation",
    [
        "bool-session",
        "integer-alive",
        "extra-row",
        "duplicate-slot",
        "raw-field",
        "bad-cap",
        "missing-property",
    ],
)
def test_exact_checkpoint_schema_blocks_type_compatible_privacy_bypasses(mutation):
    result = census().run()
    if mutation == "bool-session":
        result["context"]["session"]["facts"]["positive"] = 42
    elif mutation == "integer-alive":
        result["processes"][0]["first"]["alive"]["facts"]["value"] = 42
    elif mutation == "extra-row":
        result["processes"][0]["pid"] = 42
    elif mutation == "duplicate-slot":
        result["processes"][1]["slot"] = 0
    elif mutation == "raw-field":
        result["windows"][0]["first"]["class"]["facts"]["private"] = "secret"
    elif mutation == "bad-cap":
        result["caps"]["processes"] = True
    else:
        del result["windows"][0]["uia"]["facts"]["properties"]["enabled"]
    with pytest.raises(ValueError):
        c.validate_census(result)


@pytest.mark.parametrize(
    "mutation", ["source", "nonce", "extra", "slot", "bool-pid", "duplicate-hwnd", "unstable"]
)
def test_internal_uia_plan_is_exactly_bound_and_never_receipt_metadata(tmp_path, mutation):
    engine = c.Census(processes()[0], Backend(), SOURCE, now=lambda: 0)
    report = engine.run()
    nonce = "0" * 32
    plan = c.make_plan(engine, SOURCE, nonce)
    path = tmp_path / "plan.json"
    c.write_plan(path, plan)
    assert c.read_plan(path, SOURCE, nonce, report) == plan
    if mutation == "source":
        plan["source"] = {"commit": "c" * 40, "tree": "d" * 40}
    elif mutation == "nonce":
        plan["nonce"] = "1" * 32
    elif mutation == "extra":
        plan["windows"][0]["path"] = "private"
    elif mutation == "slot":
        plan["windows"][0]["slot"] = 250
    elif mutation == "bool-pid":
        plan["windows"][0]["pid"] = True
    elif mutation == "duplicate-hwnd":
        plan["windows"][1]["hwnd"] = plan["windows"][0]["hwnd"]
    else:
        report["windows"][0]["stable"]["thread_process"] = False
    c.write_plan(path, plan)
    with pytest.raises(ValueError):
        c.read_plan(path, SOURCE, nonce, report)
    assert "hwnd" not in json.dumps(report)  # Native property uses native_hwnd, not raw identity.


@pytest.mark.parametrize("mode", ["context", "identity", "deadline", "missing"])
def test_controller_revalidates_and_blocks_each_unavailable_root(mode):
    backend = Backend()
    engine = c.Census(processes()[0], backend, SOURCE, now=lambda: 0)
    report = engine.run()
    plan = c.make_plan(engine, SOURCE, "0" * 32)
    calls = []
    if mode == "context":
        original = backend.context
        backend.context = lambda field: "Other" if field == "input_desktop" else original(field)
    elif mode == "identity":
        original = backend.window
        backend.window = lambda hwnd, field: (
            (99, 43) if field == "thread_process" else original(hwnd, field)
        )
    elif mode == "missing":
        plan["windows"] = []
    c.enrich_uia(
        report,
        plan,
        SOURCE,
        24,
        now=lambda: 25 if mode == "deadline" else 0,
        reader=lambda hwnd, owner, deadline: c.uia_probe(
            SOURCE,
            hwnd,
            owner,
            1,
            backend=backend,
            root_reader=lambda target: calls.append(target),
            now=lambda: 0,
        ),
    )
    assert calls == []
    assert report["coverage"]["all_requested_fields_measured"] is False
    if mode in {"context", "identity"}:
        assert all(row["uia"]["facts"]["backend_closed"] is True for row in report["windows"])
        assert ("closed",) in backend.events
    c.validate_census(report)


def test_native_geometry_api_failure_keeps_other_fields_and_precise_codes(monkeypatch):
    import ctypes

    calls = []
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, raising=False)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: object(), raising=False)

    class Native:
        api = object()

        def invoke(self, dll, name, result, arguments, *values):
            calls.append(name)
            if name == "GetWindowRect":
                raise OSError(5, "private rectangle error")
            if name == "GetForegroundWindow":
                return 101
            if name == "DwmGetWindowAttribute":
                return 0
            if name == "EnumDisplayMonitors":
                # Bad monitor callback rows must continue, never short-circuit.
                callback = values[2]
                assert callback(None, None, None, 0) == 1
                rect_type = arguments[2]._argtypes_[2]._type_
                rect = rect_type(-10, -10, 200, 200)
                assert callback(None, None, ctypes.pointer(rect), 0) == 1
                return 1
            if name == "GetThreadDpiAwarenessContext":
                return 1
            if name == "GetAwarenessFromDpiAwarenessContext":
                return 7
            raise AssertionError(name)

    facts = c.geometry_shape(c.independent_geometry(Native(), 101))
    assert facts["monitor_count"] == facts["monitor_invalid_count"] == 1
    assert facts["foreground"]["value"] is True and facts["cloaked"]["value"] == 0
    assert {
        "passive.geometry.rect_api",
        "passive.geometry.monitor_pointer",
        "passive.geometry.monitor_rect",
        "passive.geometry.dpi_value",
    } <= set(facts["anomaly_codes"])
    assert "GetAwarenessFromDpiAwarenessContext" in calls
    assert "private" not in json.dumps(facts)
    c.validate_facts("geometry", facts)


def test_capture_never_spawns_uia_before_terminal_reap_and_removes_plan(monkeypatch, tmp_path):
    monkeypatch.setattr(c.strict.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(c.strict.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(c.strict, "selfcheck_source", lambda source: None)
    monkeypatch.setattr(c, "census_command", lambda source, mode, *tail: (mode, *tail))
    monkeypatch.setattr(c, "owned", lambda command, timeout: (b"", {"worker_reaped": False}, None))

    def forbidden(*args, **kwargs):
        raise AssertionError("UIA/backend must not start before reap")

    monkeypatch.setattr(c, "NativeBackend", forbidden)
    report = c.capture(SOURCE, tmp_path / "fresh")
    assert report["collection_complete"] is False and "uia.lifecycle" in report["anomaly_counts"]
    assert not (tmp_path / "fresh" / "uia-plan.json").exists()
    assert not (tmp_path / "fresh" / "uia-plan.writing").exists()
    c.validate_census(report)


def test_collector_never_calls_uia_and_checkpoints_every_independent_row():
    backend = Backend()
    engine = c.Census(processes()[0], backend, SOURCE, now=lambda: 0, checkpoint=c.validate_census)
    report = engine.run()
    assert not any(event[-1] == "uia" for event in backend.events)
    assert (
        report["stage"] == "collected"
        and report["coverage"]["all_requested_fields_measured"] is False
    )


def test_unhashable_error_metadata_and_large_text_do_not_break_sanitization():
    exc = c.strict.ObserverPrimitiveFailure("process.inspect", TypeError("private"))
    exc.kind = []
    exc.code = {}
    exc.cleanup = [["private"], "passive.trust.close"]
    c.validate_error(c.error_shape(exc))
    facts = c.text_shape("x" * (c.TEXT_SCAN + 1))
    assert facts["utf16_units_complete"] is facts["flags_complete"] is False
    c.validate_text(facts)


@pytest.mark.parametrize(
    "bad",
    [
        "direct_worker",
        "worker_ready",
        "image_same",
        "hash_same",
        "parent_same",
        "argv0_path_same",
        "argv_tail_same",
        "birth_stable",
        "output_measured",
        "source_before",
        "source_after",
        "backend_closed",
    ],
)
def test_reaped_collector_without_complete_identity_source_proof_cannot_supply_plan(
    monkeypatch, tmp_path, bad
):
    monkeypatch.setattr(c.strict.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(c.strict.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(c.strict, "selfcheck_source", lambda source: None)
    monkeypatch.setattr(c, "census_command", lambda source, mode, *tail: (mode, *tail))
    report = c.Census(processes()[0], Backend(), SOURCE, now=lambda: 0).run()
    report.update(source_before=True, source_after=True, backend_closed=True)
    lifecycle = {
        key: True
        for key in (
            "direct_worker",
            "worker_ready",
            "image_same",
            "hash_same",
            "parent_same",
            "argv0_path_same",
            "argv_tail_same",
            "birth_stable",
            "worker_reaped",
            "output_measured",
        )
    }
    lifecycle.update(
        timed_out=False, worker_terminated=False, exit_code=0, stdout_bytes=0, stderr_bytes=0
    )
    if bad in report:
        report[bad] = False
    else:
        lifecycle[bad] = False

    def owned(command, timeout):
        c.write_checkpoint(c.Path(command[command.index("--checkpoint") + 1]), report)
        return b"", lifecycle, None

    monkeypatch.setattr(c, "owned", owned)

    def forbidden(*args, **kwargs):
        raise AssertionError("Unqualified producer cannot supply a plan or UIA")

    monkeypatch.setattr(c, "read_plan", forbidden)
    monkeypatch.setattr(c, "NativeBackend", forbidden)
    value = c.capture(SOURCE, tmp_path / "fresh")
    assert "uia.lifecycle" in value["anomaly_counts"] and value["collection_complete"] is False
    assert len(value["processes"]) == 3


def test_private_plan_cleanup_failure_preserves_original_failure_and_final_receipt(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(c.strict.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(c.strict.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(c.strict, "selfcheck_source", lambda source: None)
    monkeypatch.setattr(c, "census_command", lambda source, mode, *tail: (mode, *tail))
    monkeypatch.setattr(c, "owned", lambda command, timeout: (b"", {"worker_reaped": False}, None))
    original = c.Path.unlink

    def unlink(path, *args, **kwargs):
        if path.name == "uia-plan.json":
            raise PermissionError(5, "private cleanup error")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(c.Path, "unlink", unlink)
    value = c.capture(SOURCE, tmp_path / "fresh")
    assert value["collection_complete"] is False and value["source_verified_after"] is True
    assert {"worker.lifecycle", "uia.lifecycle", "uia.plan.cleanup"} <= set(value["anomaly_counts"])
    assert c.read_checkpoint(tmp_path / "fresh" / "receipt.json", SOURCE) == value
    assert "private cleanup error" not in json.dumps(value)


def test_native_child_context_identity_and_properties_are_complete_but_never_acceptance():
    backend = Backend()
    raw = {
        key: 42
        if key == "pid"
        else 101
        if key == "native_hwnd"
        else 50033
        if kind is int
        else False
        for key, (_, kind) in c.passive.PROPERTIES.items()
    }
    value = c.uia_probe(
        SOURCE, 101, (42, 43), 1, backend=backend, root_reader=lambda hwnd: raw, now=lambda: 0
    )
    assert set(value["context"]) == set(c.CONTEXT_FIELDS)
    assert all(record["state"] == "measured" for record in value["properties"].values())
    assert set(value["identity"]) == {"alive", "thread_process"} and value["backend_closed"] is True
    c.validate_safe(value)
    c.validate_uia(value)


def test_controller_contains_no_native_observation_and_uses_owned_child_gate(monkeypatch):
    backend = Backend()
    engine = c.Census(processes()[0], backend, SOURCE, now=lambda: 0)
    report = engine.run()
    plan = c.make_plan(engine, SOURCE, "0" * 32)
    calls = []

    def forbidden(*args, **kwargs):
        raise AssertionError("Controller cannot perform native reads")

    monkeypatch.setattr(c, "NativeBackend", forbidden)

    def child(source, hwnd, deadline, owner, session):
        calls.append((hwnd, owner, session))
        return backend.uia(hwnd, deadline)

    monkeypatch.setattr(c, "run_uia", child)
    c.enrich_uia(report, plan, SOURCE, 24, now=lambda: 0)
    assert calls == [(101, (42, 43), 1), (102, (42, 43), 1)]
    assert report["strict_acceptance_qualified"] is False
