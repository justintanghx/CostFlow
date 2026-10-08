"""Synthetic worker identities and bounded real Linux child lifecycles; no Windows desktop."""

import copy
import json
import tempfile
import time
from pathlib import PureWindowsPath
from types import SimpleNamespace

import pytest

from scripts import cloud_windows_historical_diagnostic as d

SOURCE = {"commit": "1" * 40, "tree": "2" * 40}


@pytest.fixture
def owned(tmp_path, monkeypatch):
    import psutil

    image, site, script = tmp_path / "python.exe", tmp_path / "site", tmp_path / "observer.py"
    image.write_bytes(b"synthetic-python")
    (tmp_path / "different-python.exe").write_bytes(b"synthetic-other-python")
    site.mkdir()
    script.write_text("# synthetic observer")
    args = (str(image), "-I", "-S", "-B", "-c", d.OBSERVER_BOOTSTRAP,
            str(site), str(script), "--observe-windows",
            "--source-commit", SOURCE["commit"], "--source-tree", SOURCE["tree"])
    state = {"command": list(args), "parent": d.os.getpid(), "alive": True, "kills": 0, "proofs": 0}
    proof = {"pid": 123, "created": 100.0, "path": args[0], "sha256": "a" * 64, "session_id": 2}
    def identity(*_):
        state["proofs"] += 1
        return copy.deepcopy(proof)
    def kill():
        state.update(alive=False, kills=state["kills"] + 1)
    def wait(**_):
        state["alive"] = False
        return 1 if state["kills"] else 0
    child = SimpleNamespace(pid=123, poll=lambda: None if state["alive"] else 0, kill=kill, wait=wait)
    monkeypatch.setattr(d, "observed_process", identity)
    monkeypatch.setattr(d, "python_image", lambda _: {"sha256": "a" * 64})
    monkeypatch.setattr(d, "python_process", lambda _: {"pid": 99, "created": 90.0})
    monkeypatch.setattr(psutil, "Process", lambda _: SimpleNamespace(
        cmdline=lambda: state["command"], ppid=lambda: state["parent"]))
    ready, ack = tmp_path / "ready", tmp_path / "ack"
    ready.write_text("synthetic-nonce")
    return args, state, proof, child, ready, ack


@pytest.mark.parametrize("mode,code", [
    ("path", "worker.image_path"), ("hash", "worker.image_hash"), ("parent", "worker.parent"),
    ("argv_length", "worker.argv_length"), ("argv0", "worker.argv_executable"),
    ("argv_tail", "worker.argv_arguments"), ("birth", "worker.identity_match"),
    ("early_exit", "worker.early_exit"), ("nonce", "worker.ready_nonce"),
])
def test_each_identity_mismatch_fails_once_before_ack_and_reaps_owned_child(owned, monkeypatch, mode, code):
    args, state, proof, child, ready, ack = owned
    if mode == "path":
        proof["path"] = str(d.Path(args[0]).with_name("different-python.exe"))
    elif mode == "hash":
        proof["sha256"] = "b" * 64
    elif mode == "parent":
        state["parent"] += 1
    elif mode == "argv_length":
        state["command"].pop()
    elif mode == "argv0":
        state["command"][0] = str(d.Path(args[0]).with_name("different-python.exe"))
    elif mode == "argv_tail":
        state["command"][5] += "SECRET-bootstrap"
    elif mode == "early_exit":
        state["alive"] = False
    elif mode == "nonce":
        ready.write_text("x" * len("synthetic-nonce"))
    elif mode == "birth":
        def changed(*_):
            state["proofs"] += 1
            return {**proof, "created": 100.0 if state["proofs"] == 1 else 101.0}
        monkeypatch.setattr(d, "observed_process", changed)
    metadata = {"timeout_seconds": 15, "timed_out": False}
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d._verify_observation_process(child, args, metadata, time.monotonic() + 1, ready, ack, "synthetic-nonce")
    assert caught.value.code == code
    assert not ack.exists() and not metadata["direct_worker"] and metadata["worker_reaped"]
    assert state["proofs"] <= 2 and state["kills"] == (0 if mode == "early_exit" else 1)
    assert "SECRET" not in json.dumps(caught.value.receipt)


def test_ready_is_only_hint_all_bindings_still_required(owned):
    args, state, proof, child, ready, ack = owned
    metadata = {"timeout_seconds": 15, "timed_out": False}
    d._verify_observation_process(child, args, metadata, time.monotonic() + 1, ready, ack, "synthetic-nonce")
    assert ack.read_text() == "synthetic-nonce" and metadata["direct_worker"]
    assert all(metadata[k] for k in ("worker_ready", "image_same", "hash_same", "parent_same",
                                    "argv0_path_same", "argv_tail_same", "birth_stable", "worker_reaped"))
    assert state["proofs"] == 2 and state["kills"] == 0


def test_missing_ready_has_finite_deadline_and_no_identity_retry(owned):
    args, state, proof, child, ready, ack = owned
    ready.unlink()
    metadata = {"timeout_seconds": 15, "timed_out": False}
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d._verify_observation_process(child, args, metadata, time.monotonic(), ready, ack, "synthetic-nonce")
    assert caught.value.code == "worker.ready_budget" and state["proofs"] == 0
    assert metadata["worker_reaped"] and state["kills"] == 1


def test_first_failure_survives_cleanup_error(owned, monkeypatch):
    args, state, proof, child, ready, ack = owned
    state["parent"] += 1
    def denied():
        raise PermissionError(5, "SECRET-cleanup")
    child.kill = denied
    metadata = {"timeout_seconds": 15, "timed_out": False}
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d._verify_observation_process(child, args, metadata, time.monotonic() + 1, ready, ack, "synthetic-nonce")
    assert caught.value.code == "worker.parent"
    assert metadata["observer_cleanup_primitive"] == "worker.kill" and metadata["worker_reaped"]


@pytest.mark.parametrize("field", [0, 6, 7, 5, 10, 1])
def test_only_windows_filesystem_arguments_normalize(owned, monkeypatch, field):
    args = list(owned[0])
    args[0], args[6], args[7] = r"C:\Python\python.exe", r"C:\Site", r"C:\Source\script.py"
    command = list(args)
    command[field] = "f" * 40 if field == 10 else command[field].swapcase()
    class StrictPath(PureWindowsPath):
        def resolve(self, strict=False):
            assert strict
            return self
    monkeypatch.setattr(d, "sys", SimpleNamespace(**{**vars(d.sys), "platform": "win32"}))
    monkeypatch.setattr(d, "local_image_path", StrictPath)
    metadata = {}
    if field in {0, 6, 7}:
        d.verify_observer_argv(command, args, metadata)
        assert metadata["argv0_path_same"] and metadata["argv_tail_same"]
    else:
        with pytest.raises(d.ObserverPrimitiveFailure) as caught:
            d.verify_observer_argv(command, args, metadata)
        assert caught.value.code == "worker.argv_arguments"


@pytest.fixture
def windows_owned(owned, monkeypatch):
    """Exercise the real path validator with local Windows semantics on any host."""
    class StrictPath(PureWindowsPath):
        def resolve(self, strict=False):
            assert strict and self.is_absolute()
            return self

    args, state, proof, child, ready, ack = owned
    command = list(args)
    for index, name in ((0, "python.exe"), (6, "site"), (7, "observer.py")):
        command[index] = str(StrictPath("C:/synthetic") / name)
    state["command"] = command.copy()
    proof["path"] = command[0]
    monkeypatch.setattr(d, "sys", SimpleNamespace(**{**vars(d.sys), "platform": "win32"}))
    monkeypatch.setattr(d, "Path", StrictPath)
    api = SimpleNamespace(GetDriveTypeW=lambda _: 3, GetFileAttributesW=lambda _: 0x80)
    monkeypatch.setattr(d.ctypes, "WinDLL", lambda *a, **k: api, raising=False)
    return tuple(command), state, proof, child, ready, ack


@pytest.mark.parametrize("mode,code", [
    ("path", "worker.image_path"), ("hash", "worker.image_hash"), ("parent", "worker.parent"),
    ("argv_length", "worker.argv_length"), ("argv0", "worker.argv_executable"),
    ("argv_tail", "worker.argv_arguments"), ("birth", "worker.identity_match"),
    ("early_exit", "worker.early_exit"), ("nonce", "worker.ready_nonce"), ("valid", None),
])
def test_windows_fixture_reaches_original_worker_predicates(windows_owned, monkeypatch, mode, code):
    if mode == "valid":
        test_ready_is_only_hint_all_bindings_still_required(windows_owned)
    else:
        test_each_identity_mismatch_fails_once_before_ack_and_reaps_owned_child(
            windows_owned, monkeypatch, mode, code)


@pytest.mark.parametrize("path,code", [
    ("/synthetic/python.exe", "path.absolute"),
    ("C:synthetic/python.exe", "path.absolute"),
    ("//server/share/python.exe", "path.literal"),
])
def test_windows_fixture_keeps_drive_less_and_remote_paths_rejected(windows_owned, path, code):
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.local_image_path(path)
    assert caught.value.code == code


def test_start_failure_measures_output_without_publishing_content(owned, monkeypatch):
    args = owned[0]
    monkeypatch.setattr(d, "observation_command", lambda _: args)
    def failed(args, metadata, outgoing, errors):
        outgoing.write(b"SECRET-stdout")
        errors.write(b"SECRET-stderr")
        outgoing.flush()
        errors.flush()
        metadata.update(worker_reaped=True, worker_terminated=True, direct_worker=False)
        raise d.ObserverPrimitiveFailure("worker.parent")
    monkeypatch.setattr(d, "observation_process", failed)
    with pytest.raises(d.HistoricalChildFailure) as caught:
        d.run_json(*args, role="observation", timeout=15)
    r = caught.value.receipt["child_process"]
    assert r["observer_primitive"] == "worker.parent" and r["output_measured"]
    assert r["stdout_bytes"] == len(b"SECRET-stdout") and r["stderr_bytes"] == len(b"SECRET-stderr")
    assert "SECRET" not in json.dumps(caught.value.receipt)


def test_real_early_exit_is_reaped_and_labeled_before_identity(tmp_path, monkeypatch):
    import psutil

    args = (str(d.Path(d.sys._base_executable).resolve()), "-I", "-S", "-B", "-c", "raise SystemExit(3)")
    metadata = {"timeout_seconds": 1, "timed_out": False}
    with tempfile.TemporaryFile() as outgoing, tempfile.TemporaryFile() as errors:
        with pytest.raises(d.ObserverPrimitiveFailure) as caught:
            d.observation_process(args, metadata, outgoing, errors)
    assert caught.value.code == "worker.early_exit" and metadata["worker_reaped"]
    assert metadata["exit_code"] == 3 and not psutil.pid_exists(metadata["worker_pid"])


def test_selfcheck_never_enters_snapshot_or_product_prerequisites(monkeypatch):
    monkeypatch.setattr(d.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(d.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(d.cloud_dev, "check_source", lambda **_: None)
    monkeypatch.setattr(d, "native_window_observation", lambda *_: pytest.fail("Native snapshot entered"))
    assert d.execute_window_observer(SOURCE, selfcheck=True) == {
        "schema": d.OBSERVER_SELFCHECK_SCHEMA, "source": SOURCE, "passed": True}


def test_primitive_envelope_rejects_metadata_and_preserves_fixed_code_only():
    r = d.HistoricalChildFailure("child.start_failed", {"role": "observation",
        "observer_primitive": "worker.parent", "raw_argv": "SECRET", "nonce": "SECRET", "error": "SECRET"})
    assert r.receipt["child_process"] == {"role": "observation", "observer_primitive": "worker.parent"}


def test_measurement_error_preserves_primary_and_explicitly_unknown_sizes(owned, monkeypatch):
    args = owned[0]
    monkeypatch.setattr(d, "observation_command", lambda _: args)
    def failed(*_):
        raise d.ObserverPrimitiveFailure("worker.parent")
    monkeypatch.setattr(d, "observation_process", failed)
    def denied(*_):
        raise PermissionError(5, "SECRET-output")
    monkeypatch.setattr(d.os, "fstat", denied)
    with pytest.raises(d.HistoricalChildFailure) as caught:
        d.run_json(*args, role="observation", timeout=15)
    r = caught.value.receipt["child_process"]
    assert r["observer_primitive"] == "worker.parent" and r["output_measurement_primitive"] == "output.measure"
    assert r["stdout_bytes"] is None and r["stderr_bytes"] is None and not r["output_measured"]


def test_barrier_cleanup_error_preserves_primary(tmp_path, monkeypatch):
    original = d.tempfile.TemporaryDirectory
    def barrier(**kwargs):
        value = original(**kwargs)
        def cleanup():
            value.cleanup()
            raise PermissionError(5, "SECRET-barrier")
        return SimpleNamespace(name=value.name, cleanup=cleanup)
    monkeypatch.setattr(d.tempfile, "TemporaryDirectory", barrier)
    monkeypatch.setattr(d.subprocess, "Popen", lambda *_a, **_k: SimpleNamespace(pid=123))
    def failed(*_):
        raise d.ObserverPrimitiveFailure("worker.parent")
    monkeypatch.setattr(d, "_verify_observation_process", failed)
    metadata = {"timeout_seconds": 15, "timed_out": False}
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.observation_process(("/synthetic/python",), metadata, None, None)
    assert caught.value.code == "worker.parent" and metadata["barrier_cleanup_primitive"] == "barrier.cleanup"


def test_timeout_keeps_first_cause_when_kill_and_reap_fail(owned):
    args, state, proof, child, ready, ack = owned
    def timeout(**_):
        raise d.subprocess.TimeoutExpired("SECRET-command", 15)
    def denied():
        raise PermissionError(5, "SECRET-kill")
    child.wait, child.kill = timeout, denied
    metadata = {"timeout_seconds": 15, "timed_out": False}
    d._verify_observation_process(child, args, metadata, time.monotonic() + 1, ready, ack, "synthetic-nonce")
    assert metadata["timed_out"] and not metadata["worker_reaped"]
    assert metadata["observer_cleanup_primitive"] == "worker.kill"


def test_selfcheck_source_caps_and_restores_existing_helper_timeout(monkeypatch):
    previous = d.cloud_dev.GIT_PREFLIGHT_TIMEOUT
    seen = []
    def denied(**_):
        seen.append(d.cloud_dev.GIT_PREFLIGHT_TIMEOUT)
        raise PermissionError(5, "SECRET-source")
    monkeypatch.setattr(d.cloud_dev, "check_source", denied)
    with pytest.raises(PermissionError):
        d.selfcheck_source(SOURCE)
    assert seen == [3] and d.cloud_dev.GIT_PREFLIGHT_TIMEOUT == previous


@pytest.mark.parametrize("mode,code", [
    ("birth", "process.birth"), ("empty", "image.size"), ("birth_drift", "process.identity_changed"),
    ("session", "process.session"), ("path", "path.literal"), ("inspect", "process.inspect"),
])
def test_process_and_image_primitives_retain_exact_code_without_messages(tmp_path, monkeypatch, mode, code):
    import psutil

    image = tmp_path / "synthetic-image"
    image.write_bytes(b"" if mode == "empty" else b"synthetic-only")
    reads = []
    def birth():
        reads.append(1)
        return float("nan") if mode == "birth" else 101.0 if mode == "birth_drift" and len(reads) > 1 else 100.0
    def process(_):
        if mode == "inspect":
            raise psutil.AccessDenied(123, "SECRET-process")
        return SimpleNamespace(create_time=birth, exe=lambda: "//SECRET-network" if mode == "path" else str(image))
    def session(_):
        if mode == "session":
            raise PermissionError(5, "SECRET-session")
        return 2
    monkeypatch.setattr(psutil, "Process", process)
    monkeypatch.setattr(d, "local_process_session", session)
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.observed_process(123, time.monotonic() + 1)
    assert caught.value.code == code and "SECRET" not in json.dumps(caught.value.receipt)


@pytest.mark.parametrize("mode", ["source", "schema", "passed", "extra"])
def test_selfcheck_child_receipt_requires_exact_source_and_shape(owned, monkeypatch, mode):
    command = list(owned[0])
    command[8] = "--observer-selfcheck-worker"
    monkeypatch.setattr(d, "observation_command", lambda _, **__: tuple(command))
    value = {"schema": d.OBSERVER_SELFCHECK_SCHEMA, "source": SOURCE, "passed": True}
    if mode == "source":
        value["source"] = {**SOURCE, "commit": "f" * 40}
    elif mode == "schema":
        value["schema"] = "unknown"
    elif mode == "passed":
        value["passed"] = 1
    else:
        value["extra"] = "SECRET"
    def child(args, metadata, outgoing, errors):
        metadata["exit_code"] = 0
        outgoing.write(json.dumps(value).encode())
        outgoing.flush()
    monkeypatch.setattr(d, "observation_process", child)
    with pytest.raises(d.HistoricalChildFailure) as caught:
        d.run_json(*command, role="observation", timeout=15)
    assert caught.value.receipt["diagnostic_code"] == "child.json_invalid"
    assert "SECRET" not in json.dumps(caught.value.receipt)


def test_launch_selfcheck_receipt_cannot_call_product_or_window_layers(tmp_path, monkeypatch):
    monkeypatch.setattr(d.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(d.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(d.cloud_dev, "check_source", lambda **_: None)
    monkeypatch.setattr(d, "observation_command", lambda _, **__: ("synthetic",))
    monkeypatch.setattr(d, "run_json", lambda *_, **__: {"observer_runtime": {"direct_worker": True}})
    for name in ("verify_public_provenance", "native_window_observation", "probe", "execute"):
        monkeypatch.setattr(d, name, lambda *_a, **_k: pytest.fail("Product or window prerequisite entered"))
    output = tmp_path / "fresh-receipt"
    r = d.observer_launch_selfcheck(SOURCE, str(output))
    assert r["passed"] and r["observer_runtime"]["direct_worker"]
    assert not any(r[k] for k in ("window_observation_executed", "product_assets_accessed", "product_executed",
                                 "profile_accessed", "trust_store_changed", "private_key_used", "release_qualified"))
    assert json.loads((output / "receipt.json").read_text()) == r


def test_selfcheck_stdout_omits_ephemeral_process_metadata(monkeypatch, capsys):
    monkeypatch.setattr(d, "os", SimpleNamespace(name="nt", environ={"GITHUB_ACTIONS": "true",
                         "RUNNER_OS": "Windows", "GITHUB_RUN_ATTEMPT": "1"}))
    monkeypatch.setattr(d.sys, "argv", ["diagnostic", "--observer-launch-selfcheck", "--output", "/synthetic/output",
                       "--source-commit", SOURCE["commit"], "--source-tree", SOURCE["tree"]])
    monkeypatch.setattr(d, "observer_launch_selfcheck", lambda *_: {"passed": False, "failure": {
        "diagnostic_code": "child.start_failed", "infrastructure_code": "guard.observe",
        "child_process": {"observer_primitive": "worker.parent", "worker_pid": 123456,
                          "worker_image_path": "SECRET-VM-path", "worker_created": 123456.789}}})
    assert d.main() == 1
    out = capsys.readouterr().out
    assert "SECRET" not in out and "123456" not in out
    assert json.loads(out)["failure"]["observer_primitive"] == "worker.parent"


STAMP_FIELDS = {"dev": "st_dev", "ino": "st_ino", "size": "st_size", "mtime": "st_mtime_ns",
                "ctime": "st_ctime_ns", "birthtime": "st_birthtime_ns"}
STAMP_STAGES = ("image.stable_before", "image.handle_stable", "image.stable_after")


def windows_stamp(*, path=False):
    # Stable files may have distinct creation and change times on pinned Windows.
    return SimpleNamespace(st_dev=1, st_ino=123, st_size=14, st_mtime_ns=300,
                           st_ctime_ns=200 if path else 400, st_birthtime_ns=200)


@pytest.fixture
def stamped_process(tmp_path, monkeypatch):
    import psutil

    image = tmp_path / "synthetic-image"
    image.write_bytes(b"synthetic-only")
    snapshots = [windows_stamp(), windows_stamp(path=True), windows_stamp(), windows_stamp(path=True)]
    handles, paths = iter((snapshots[0], snapshots[2])), iter((snapshots[1], snapshots[3]))
    wrapper = SimpleNamespace(open=image.open, stat=lambda: next(paths))
    monkeypatch.setattr(d.sys, "platform", "win32")
    monkeypatch.setattr(d, "local_image_path", lambda _: wrapper)
    monkeypatch.setattr(d.os, "fstat", lambda _: next(handles))
    monkeypatch.setattr(d, "local_process_session", lambda _: 2)
    monkeypatch.setattr(psutil, "Process", lambda _: SimpleNamespace(create_time=lambda: 100.0, exe=lambda: str(image)))
    return snapshots


def test_windows_process_accepts_stable_distinct_birth_and_change_times(stamped_process):
    result = d.observed_process(123, time.monotonic() + 1)
    assert result["sha256"] == d.hashlib.sha256(b"synthetic-only").hexdigest()
    assert result["created"] == 100.0 and result["session_id"] == 2


@pytest.mark.parametrize("stage", STAMP_STAGES)
@pytest.mark.parametrize("field", STAMP_FIELDS)
def test_windows_each_before_handle_after_field_mutation_rejected(stamped_process, stage, field):
    snapshot = stamped_process[{"image.stable_before": 1, "image.handle_stable": 2, "image.stable_after": 3}[stage]]
    attribute = STAMP_FIELDS[field]
    setattr(snapshot, attribute, getattr(snapshot, attribute) + 1)
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.observed_process(123, time.monotonic() + 1)
    assert caught.value.code == f"{stage}.{field}"
    assert set(caught.value.receipt) <= {"observer_primitive", "exception_kind", "os_error"}
    assert "123" not in json.dumps(caught.value.receipt)


@pytest.mark.parametrize("stage", STAMP_STAGES)
@pytest.mark.parametrize("field", STAMP_FIELDS)
@pytest.mark.parametrize("malformed", ["missing", "bool", "text"])
def test_windows_each_stamp_field_missing_or_malformed_fails_closed(monkeypatch, stage, field, malformed):
    monkeypatch.setattr(d.sys, "platform", "win32")
    left, right = windows_stamp(), windows_stamp(path=stage != "image.handle_stable")
    attribute = STAMP_FIELDS[field]
    if malformed == "missing":
        delattr(right, attribute)
    else:
        setattr(right, attribute, True if malformed == "bool" else "SECRET-field-value")
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.require_image_stamp(left, right, stage, same_handle=stage == "image.handle_stable")
    assert caught.value.code == f"{stage}.{field}" and "SECRET" not in json.dumps(caught.value.receipt)


@pytest.mark.parametrize("malformed", [None, True, "SECRET-change"])
def test_windows_handle_change_time_is_required_before_hashing(monkeypatch, malformed):
    monkeypatch.setattr(d.sys, "platform", "win32")
    left, right = windows_stamp(), windows_stamp(path=True)
    left.st_ctime_ns = malformed
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.require_image_stamp(left, right, "image.stable_before")
    assert caught.value.code == "image.stable_before.ctime"
    assert "SECRET" not in json.dumps(caught.value.receipt)


@pytest.mark.parametrize("mode", ["version", "implementation"])
def test_windows_stamp_semantics_require_exact_pinned_runtime(monkeypatch, mode):
    monkeypatch.setattr(d.sys, "platform", "win32")
    if mode == "version":
        monkeypatch.setattr(d.sys, "version_info", (3, 13, 8))
    else:
        monkeypatch.setattr(d.sys, "implementation", SimpleNamespace(name="other"))
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.require_image_stamp(windows_stamp(), windows_stamp(path=True), "image.stable_before")
    assert caught.value.code == "image.stamp_runtime"


def test_non_windows_cross_api_still_compares_change_time(monkeypatch):
    monkeypatch.setattr(d.sys, "platform", "linux")
    left, right = windows_stamp(), windows_stamp(path=True)
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.require_image_stamp(left, right, "image.stable_before")
    assert caught.value.code == "image.stable_before.ctime"
    right.st_ctime_ns = left.st_ctime_ns
    del left.st_birthtime_ns, right.st_birthtime_ns
    d.require_image_stamp(left, right, "image.stable_before")


@pytest.mark.parametrize("field", STAMP_FIELDS)
@pytest.mark.parametrize("malformed", ["missing", "bool", "text"])
def test_initial_handle_fields_fail_with_exact_code_before_hash(stamped_process, field, malformed):
    initial = stamped_process[0]
    attribute = STAMP_FIELDS[field]
    if malformed == "missing":
        delattr(initial, attribute)
    else:
        setattr(initial, attribute, True if malformed == "bool" else "SECRET-initial-field")
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.observed_process(123, time.monotonic() + 1)
    assert caught.value.code == f"image.stable_before.{field}"
    assert "SECRET" not in json.dumps(caught.value.receipt)
