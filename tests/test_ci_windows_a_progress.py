"""Portable controlled subprocess evidence; this does not qualify Windows or PG."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts import ci_postgres_partition as partition
from scripts import phase7s_pytest_lanes as lanes
from scripts import pytest_file_checkpoint_plugin as checkpoints


def _plugin(directory, worker, monkeypatch):
    monkeypatch.setenv(checkpoints.PROGRESS_ENV, str(directory))
    return checkpoints.FileCheckpointPlugin(SimpleNamespace(workerinput={"workerid": worker}))


def test_workers_publish_starts_and_ends_without_parameters_or_controller_duplicates(tmp_path, monkeypatch):
    workers = [_plugin(tmp_path, worker, monkeypatch) for worker in ("gw0", "gw1")]
    secret_node = "tests/test_fixture.py::test_contract[password=SYNTHETIC_PRIVATE_ARGUMENT]"
    for plugin in workers:
        plugin.pytest_sessionstart(None)
        plugin.pytest_runtest_logstart(secret_node, None)
    running = checkpoints.read_progress(tmp_path)
    assert running["started"] == 2 and running["completed"] == 0
    assert all(row["active"]["node_sha256"] == hashlib.sha256(secret_node.encode()).hexdigest()
               for row in running["workers"])
    for plugin in workers:
        plugin.pytest_runtest_logfinish(secret_node, None)
    final = checkpoints.read_progress(tmp_path)
    assert final["completed"] == 2 and final["read_errors"] == 0
    assert {event["worker"] for event in final["recent"]} == {"gw0", "gw1"}
    for worker in ("gw0", "gw1"):
        events = [event for event in final["recent"] if event["worker"] == worker]
        assert [event["event"] for event in events] == ["start", "end"]
        assert events[0]["monotonic"] <= events[1]["monotonic"]
    controller = checkpoints.FileCheckpointPlugin(SimpleNamespace(option=SimpleNamespace(numprocesses=2)))
    controller.pytest_sessionstart(None)
    controller.pytest_runtest_logstart(secret_node, None)
    assert not (tmp_path / "progress-master.json").exists()
    raw = "".join(path.read_text() for path in tmp_path.iterdir())
    assert "SYNTHETIC_PRIVATE_ARGUMENT" not in raw and "tests/test_fixture" not in raw


def test_recent_history_is_bounded_and_counts_survive_rotation(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path, "gw0", monkeypatch)
    for index in range(400):
        node = f"tests/test_fixture.py::test_node[{index}]"
        plugin.pytest_runtest_logstart(node, None)
        plugin.pytest_runtest_logfinish(node, None)
    value = checkpoints.read_progress(tmp_path)
    assert value["started"] == value["completed"] == 400
    assert len(value["recent"]) == checkpoints.RECENT_EVENTS
    assert value["workers"][0]["dropped_events"] == 800 - checkpoints.RECENT_EVENTS
    assert (tmp_path / "progress-gw0.json").stat().st_size <= checkpoints.PROGRESS_LIMIT


@pytest.mark.parametrize("refusals", [1, 3])
def test_snapshot_reader_race_has_bounded_retry_and_keeps_previous_full_record(tmp_path, monkeypatch, refusals):
    path = tmp_path / "process.json"
    checkpoints.write_progress(path, {"generation": 1})
    replace = checkpoints.os.replace
    attempts = []

    def sharing_refusal(source, target):
        attempts.append(1)
        if len(attempts) <= refusals:
            raise PermissionError("SYNTHETIC_PRIVATE_ARGUMENT")
        replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(checkpoints.os, "replace", sharing_refusal)
        if refusals == 3:
            with pytest.raises(ValueError, match="snapshot replacement failed"):
                checkpoints.write_progress(path, {"generation": 2})
        else:
            checkpoints.write_progress(path, {"generation": 2})
    assert len(attempts) <= 3
    assert json.loads(path.read_text())["generation"] == (1 if refusals == 3 else 2)


@pytest.mark.parametrize("defect", ["truncated", "oversize", "nonfinite", "extra_private_field"])
def test_untrusted_progress_does_not_echo_content(tmp_path, monkeypatch, defect):
    plugin = _plugin(tmp_path, "gw0", monkeypatch)
    plugin.pytest_runtest_logstart("tests/test_fixture.py::test_node", None)
    path = tmp_path / "progress-gw0.json"
    value = json.loads(path.read_text())
    if defect == "truncated":
        path.write_text('{"SYNTHETIC_PRIVATE_ARGUMENT":')
    elif defect == "oversize":
        path.write_bytes(b"SYNTHETIC_PRIVATE_ARGUMENT" * checkpoints.PROGRESS_LIMIT)
    else:
        if defect == "nonfinite":
            value["active"]["monotonic"] = float("inf")
        else:
            value["private"] = "SYNTHETIC_PRIVATE_ARGUMENT"
        path.write_text(json.dumps(value))
    merged = checkpoints.read_progress(tmp_path)
    assert merged["read_errors"] == (0 if defect == "extra_private_field" else 1)
    assert "SYNTHETIC_PRIVATE_ARGUMENT" not in json.dumps(merged)


def _capture(tmp_path, program, *, seconds=2, capture_limit=2 * 1024 * 1024):
    return lanes._run_captured([sys.executable, "-c", program], tmp_path,
                               deadline=time.monotonic() + seconds,
                               diagnostics=tmp_path / "process.json", capture_limit=capture_limit)


def test_controlled_normal_process_has_durable_receipt_and_redacted_output(tmp_path):
    result = _capture(tmp_path, "import sys; print('normal'); sys.stderr.write('postgresql://owner:SECRET@localhost/db')")
    value = json.loads((tmp_path / "process.json").read_text())
    newline = "\r\n" if sys.platform == "win32" else "\n"
    assert result.returncode == 0 and result.stdout == "normal" + newline
    assert "SECRET" not in result.stderr
    assert value["state"] == "finished" and value["child_reaped"]
    assert value["cleanup_complete"] and value["capture_complete"]
    assert value["spawn_identity"]["pid"] > 0
    if sys.platform == "linux":
        spawn = value["spawn_identity"]
        assert spawn["pid"] == spawn["pgid"] == spawn["sid"]
        assert spawn["starttime_ticks"] > 0 and len(spawn["boot_id"]) == 36
        assert value["cleanup_calls"][0]["operation"] == "post_exit_group_probe"
        assert value["cleanup_calls"][0]["errno"] == 3
        assert value["group_final_observation"]["members"] == []
    assert value["finished_monotonic"] >= value["started_monotonic"]
    assert "normal" not in json.dumps(value) and "SECRET" not in json.dumps(value)


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_raw_capture_preserves_controlled_child_line_endings(tmp_path, newline):
    result = _capture(tmp_path, f"import sys; sys.stdout.reconfigure(newline={newline!r}); print('normal')")
    value = json.loads((tmp_path / "process.json").read_text())
    assert result.returncode == 0 and result.stdout == "normal" + newline
    assert value["capture_complete"] and value["child_reaped"] and value["cleanup_complete"]


def test_no_output_hang_times_out_reaps_and_preserves_failure(tmp_path):
    started = time.monotonic()
    result = _capture(tmp_path, "import time; time.sleep(60)", seconds=0.3)
    assert time.monotonic() - started < 12
    assert result.returncode == 124
    assert result.execution["state"] == "timeout"
    assert result.execution["child_reaped"] and result.execution["cleanup_complete"]
    assert json.loads((tmp_path / "process.json").read_text())["state"] == "timeout"


def test_expired_budget_does_not_launch_another_child(tmp_path):
    result = _capture(tmp_path, "raise AssertionError('must not execute')", seconds=-1)
    assert result.returncode == 124 and not result.execution["child_started"]


def test_capture_size_limit_withholds_truncated_private_text_and_cannot_pass(tmp_path):
    result = _capture(tmp_path, "import sys; sys.stdout.write('postgresql://owner:SYNTHETIC_PRIVATE_ARGUMENT@localhost/db' * 1000)",
                      capture_limit=1024)
    assert result.returncode == 1 and not result.execution["capture_complete"]
    assert result.execution["stream_truncated_bytes"][0] > 0
    assert "SYNTHETIC_PRIVATE_ARGUMENT" not in result.stdout
    assert len(result.stdout.encode()) <= 1024
    assert (tmp_path / "process.json").stat().st_size <= checkpoints.PROGRESS_LIMIT


def test_repeated_cancel_requests_during_managed_execution_are_idempotent(tmp_path, monkeypatch):
    terminate = lanes._terminate_lane_process
    cleanup_entered = threading.Event()
    second_sent = threading.Event()
    cleanup_calls = []

    def terminating(process):
        cleanup_calls.append(1)
        cleanup_entered.set()
        stop = time.monotonic() + 2
        while not second_sent.is_set() and time.monotonic() < stop:
            time.sleep(0.01)
        return terminate(process)

    monkeypatch.setattr(lanes, "_terminate_lane_process", terminating)

    def cancel_twice():
        stop = time.monotonic() + 5
        path = tmp_path / "process.json"
        while time.monotonic() < stop:
            if path.exists() and json.loads(path.read_text()).get("child_started"):
                signal.raise_signal(signal.SIGINT)
                if cleanup_entered.wait(timeout=2):
                    signal.raise_signal(signal.SIGINT)
                    second_sent.set()
                return
            time.sleep(0.02)

    requester = threading.Thread(target=cancel_twice)
    requester.start()
    try:
        result = _capture(tmp_path, "import time; time.sleep(60)", seconds=8)
    finally:
        requester.join(timeout=6)
    assert not requester.is_alive()
    assert result.returncode == 130 and result.execution["state"] == "cancelled"
    assert result.execution["cancel_requests"] == 2 and result.execution["child_reaped"]
    assert result.execution["cleanup_complete"]
    assert cleanup_calls == [1] and second_sent.is_set()


def test_tree_cleanup_failure_stays_failed_and_is_retained(tmp_path, monkeypatch):
    terminate = lanes._terminate_lane_process

    def unverified(process):
        value = terminate(process)
        return {**value, "tree_exit_code": 9, "cleanup_complete": False}

    monkeypatch.setattr(lanes, "_terminate_lane_process", unverified)
    result = _capture(tmp_path, "import time; time.sleep(60)", seconds=0.3)
    assert result.returncode != 0 and result.execution["child_reaped"]
    assert result.execution["cleanup_complete"] is False
    assert json.loads((tmp_path / "process.json").read_text())["tree_exit_code"] == 9


def test_tree_cleanup_error_fallback_reaps_direct_child_without_certifying_tree(tmp_path, monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError(13, "SYNTHETIC_PRIVATE_ARGUMENT")

    # Simulate the Windows taskkill refusal without executing Windows commands.
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    spawn = lanes._lane_process_identity(process.pid)
    process._costflow_spawn_identity = spawn
    with monkeypatch.context() as patch:
        patch.setattr(lanes.os, "name", "nt")
        patch.setattr(lanes, "_lane_process_identity", lambda pid: spawn)
        patch.setattr(lanes.subprocess, "run", denied)
        try:
            value = lanes._terminate_lane_process(process)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
    assert process.poll() is not None and value["cleanup_complete"] is False
    assert value["cleanup_calls"][0]["errno"] == 13
    assert value["tree_exit_code"] is None
    assert "SYNTHETIC_PRIVATE_ARGUMENT" not in json.dumps(value)


def test_cleanup_identity_mismatch_refuses_signals_for_new_owned_child(monkeypatch):
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    spawn = lanes._lane_process_identity(process.pid)
    process._costflow_spawn_identity = spawn
    changed = {**spawn, "starttime_ticks": -1, "creation_time": -1}
    try:
        with monkeypatch.context() as patch:
            patch.setattr(lanes, "_lane_process_identity", lambda pid: changed)
            patch.setattr(lanes.os, "killpg", lambda *args: pytest.fail("signal after identity mismatch"), raising=False)
            patch.setattr(lanes.subprocess, "run", lambda *args, **kwargs: pytest.fail("taskkill after mismatch"))
            value = lanes._terminate_lane_process(process)
        assert value["cleanup_complete"] is False and value["cleanup_calls"] == []
        assert value["cleanup_blocked"] == "spawn_identity_missing_or_mismatched"
        assert process.poll() is None
    finally:
        process.kill()
        process.wait(timeout=5)


def test_zombie_observation_never_becomes_success_or_errno_exit_code(monkeypatch):
    from types import SimpleNamespace
    spawn = {"pid": 1234, "pgid": 1234, "sid": 1234, "starttime_ticks": 1,
             "boot_id": "controlled", "creation_time": 1}
    class Process:
        pid = 1234
        _costflow_spawn_identity = spawn
        def poll(self): return 0
        def wait(self, timeout): return 0
    with monkeypatch.context() as patch:
        patch.setattr(lanes, "os", SimpleNamespace(name="posix", killpg=lambda *args: None))
        patch.setattr(lanes, "signal", SimpleNamespace(SIGINT=2, SIGKILL=9))
        patch.setattr(lanes, "_lane_process_identity", lambda pid: spawn)
        patch.setattr(lanes, "_lane_group_observation", lambda identity:
                      {"spawn_identity": identity, "members": [{**spawn, "state": "Z"}]})
        value = lanes._terminate_lane_process(Process())
    assert value["cleanup_complete"] is False and value["tree_exit_code"] is None
    assert value["group_after_cleanup"]["members"][0]["state"] == "Z"
    assert all(event["errno"] is None and event["outcome"] == "ok" for event in value["cleanup_calls"])


@pytest.mark.parametrize("stage", ["open", "iteration"])
def test_proc_enumeration_error_is_retained_without_preventing_owned_cleanup(monkeypatch, stage):
    from types import SimpleNamespace
    spawn = {"pid": 1234, "pgid": 1234, "sid": 1234, "starttime_ticks": 1, "boot_id": "controlled"}
    calls = []
    def entries():
        if stage == "open":
            raise PermissionError(13, "SYNTHETIC_PRIVATE_ARGUMENT")
        def iterate():
            yield SimpleNamespace(name="1234")
            raise PermissionError(13, "SYNTHETIC_PRIVATE_ARGUMENT")
        return iterate()
    def killpg(pid, signum):
        assert pid == spawn["pid"]
        calls.append(signum)
        if signum == 0:
            raise ProcessLookupError(3, "controlled absent group")
    class Process:
        pid = 1234
        _costflow_spawn_identity = spawn
        def poll(self): return 0
        def wait(self, timeout): return 0
    with monkeypatch.context() as patch:
        # Replace only the runner's platform surfaces, never shared os/signal/sys.
        patch.setattr(lanes, "os", SimpleNamespace(name="posix", killpg=killpg))
        patch.setattr(lanes, "signal", SimpleNamespace(SIGINT=2, SIGKILL=9))
        patch.setattr(lanes, "sys", SimpleNamespace(platform="linux"))
        patch.setattr(lanes, "Path", lambda path: SimpleNamespace(iterdir=entries))
        patch.setattr(lanes, "_lane_process_identity", lambda pid: spawn)
        value = lanes._terminate_lane_process(Process())
    assert calls == [2, 9, 0]
    for field in ("group_before_cleanup", "group_after_cleanup"):
        observed = value[field]
        assert observed["available"] is False and observed["truncated"]
        assert observed["observation_errno"] == 13 and observed["read_errors"] == 1
    assert value["tree_exit_code"] == 0 and value["cleanup_complete"] is True
    assert value["cleanup_calls"][-1]["errno"] == 3
    assert "SYNTHETIC_PRIVATE_ARGUMENT" not in json.dumps(value)


def test_cleanup_diagnostic_calls_are_bounded():
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    process._costflow_cleanup_calls = []
    process._costflow_cleanup_calls_dropped = 0
    try:
        for _ in range(40):
            lanes._lane_cleanup_call(process, "controlled", lambda: None)
        assert len(process._costflow_cleanup_calls) == 16 and process._costflow_cleanup_calls_dropped == 24
        assert len(json.dumps(process._costflow_cleanup_calls).encode()) < checkpoints.PROGRESS_LIMIT
    finally:
        process.kill()
        process.wait(timeout=5)


def test_cleanup_group_observation_bounds_matching_members(monkeypatch):
    from types import SimpleNamespace
    spawn = {"pid": 1234, "pgid": 1234, "sid": 1234, "starttime_ticks": 1, "boot_id": "controlled"}
    if sys.platform != "linux":
        assert lanes._lane_group_observation(spawn)["available"] is False
        return
    with monkeypatch.context() as patch:
        patch.setattr(lanes, "Path", lambda path: SimpleNamespace(iterdir=lambda:
                      (SimpleNamespace(name=str(pid)) for pid in range(2000, 3000))))
        patch.setattr(lanes, "_lane_process_identity", lambda pid: {**spawn, "pid": pid, "state": "Z"})
        value = lanes._lane_group_observation(spawn)
    assert value["truncated"] is True and len(value["members"]) == 8
    assert value["spawn_identity"] == spawn and value["read_errors"] == 0
    assert len(json.dumps(value).encode()) < checkpoints.PROGRESS_LIMIT


def _fixture(tmp_path, nodes, program, *, seconds=12):
    repo = tmp_path / "fixture"
    (repo / "scripts").mkdir(parents=True)
    (repo / "tests").mkdir()
    for source in (lanes, checkpoints):
        shutil.copyfile(source.__file__, repo / "scripts" / Path(source.__file__).name)
    (repo / "scripts/__init__.py").write_text("")
    (repo / "pytest.ini").write_text("[pytest]\nmarkers =\n    gate_a: fixture\n")
    for node in nodes:
        (repo / node.split("::")[0]).write_text(program)
    output = tmp_path / "reports/costflow-lane-a"
    output.mkdir(parents=True)
    selection = output / "selected-nodeids.txt"
    selection.write_text("\n".join(nodes) + "\n")
    driver = repo / "driver.py"
    driver.write_text(
        "import json,time\nfrom pathlib import Path\nfrom scripts.phase7s_pytest_lanes import _run_lane\n"
        f"result=_run_lane(Path({str(repo)!r}),Path({str(output)!r}),'a',postgres_mode='explicit_dsn',"
        f"strict_coverage=True,workers=2,nodeids_file=Path({str(selection)!r}),collected_universe={nodes!r},"
        f"deadline=time.monotonic()+{seconds!r})\n"
        f"Path({str(output / 'result.json')!r}).write_text(json.dumps(result))\n")
    environment = {key: value for key, value in os.environ.items()
                   if key not in {checkpoints.PROGRESS_ENV, checkpoints.CHECKPOINT_LOG_ENV,
                                  checkpoints.MANIFEST_ENV, "PYTEST_ADDOPTS", "PYTEST_PLUGINS"}}
    return repo, output, driver, environment


def test_real_slow_nodes_are_visible_before_finish_and_merge_both_xdist_workers(tmp_path):
    nodes = [f"tests/test_{name}.py::test_slow" for name in ("alpha", "beta")]
    repo, output, driver, environment = _fixture(
        tmp_path, nodes, "import time,pytest\npytestmark=pytest.mark.gate_a\ndef test_slow(): time.sleep(2)\n")
    progress = output / "lane-a/progress"
    process = subprocess.Popen([sys.executable, str(driver)], cwd=repo, env=environment,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    observed = None
    try:
        stop = time.monotonic() + 15
        while process.poll() is None and time.monotonic() < stop:
            value = checkpoints.read_progress(progress)
            if len(value["workers"]) == 2 and all(worker["active"] for worker in value["workers"]):
                observed = value
                break
            time.sleep(0.02)
        stdout, stderr = process.communicate(timeout=20)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
    assert process.returncode == 0, stdout + stderr
    assert observed is not None and observed["completed"] == 0
    result = json.loads((output / "result.json").read_text())
    assert result["ready"] and all(result["coverage_checks"].values())
    value = checkpoints.read_progress(progress)
    assert value["completed"] == 2 and value["read_errors"] == 0
    for worker in value["workers"]:
        recent = [event for event in value["recent"] if event["worker"] == worker["worker"]]
        assert recent[-1]["monotonic"] - recent[0]["monotonic"] >= 1.9
    staged = tmp_path / "reports/staged"
    partition.stage_report("windows", staged.parent, staged)
    assert (staged / "costflow-lane-a/lane-a/process.json").read_bytes() == (output / "lane-a/process.json").read_bytes()


def test_valid_junit_cannot_override_managed_timeout(tmp_path, monkeypatch):
    repo, output, _, _ = _fixture(tmp_path, ["tests/test_alpha.py::test_slow"], "")
    captured = lanes._run_captured

    def controlled(command, repo, **options):
        junit = next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junit-xml="))
        raw = '<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase classname="tests.test_alpha" name="test_slow"/></testsuite>'
        script = f"from pathlib import Path; import time; Path({junit!r}).write_text({raw!r}); time.sleep(60)"
        return captured([sys.executable, "-c", script], repo, **options)

    monkeypatch.setattr(lanes, "_run_captured", controlled)
    result = lanes._run_lane(repo, output, "a", postgres_mode="explicit_dsn", strict_coverage=True,
                             nodeids_file=output / "selected-nodeids.txt",
                             collected_universe=["tests/test_alpha.py::test_slow"], deadline=time.monotonic() + 0.4)
    assert not result["ready"] and result["exit_code"] == 124
    assert result["coverage_checks"]["exact_node_identities"]
    assert result["coverage_checks"]["managed_process_finished"] is False


def test_real_pytest_hang_keeps_active_node_and_reaps_xdist_before_staging(tmp_path):
    nodes = [f"tests/test_{name}.py::test_node" for name in ("alpha", "beta")]
    repo, output, driver, environment = _fixture(
        tmp_path, nodes, "import time,pytest\npytestmark=pytest.mark.gate_a\ndef test_node():\n"
        "    time.sleep(60 if __file__.endswith('test_beta.py') else 0.1)\n", seconds=4)
    completed = subprocess.run([sys.executable, str(driver)], cwd=repo, env=environment,
                               capture_output=True, text=True, timeout=20)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = json.loads((output / "result.json").read_text())
    process = json.loads((output / "lane-a/process.json").read_text())
    assert not result["ready"] and result["exit_code"] == 124
    assert process["state"] == "timeout" and process["child_reaped"] and process["cleanup_complete"]
    assert process["progress"]["started"] == 2
    # An interrupted node may emit logfinish while unwinding. The saved recent
    # start still identifies it without confusing termination with a passing test.
    hang_hash = hashlib.sha256(nodes[1].encode()).hexdigest()
    assert any(event["node_sha256"] == hang_hash and event["event"] == "start"
               for event in process["progress"]["recent"])
    partition.stage_report("windows", output.parent, output.parent / "small", progress_only=True)
    assert (output.parent / "small/costflow-lane-a/lane-a/process.json").read_bytes() == (output / "lane-a/process.json").read_bytes()


def test_oversize_full_report_has_small_readback_fallback_without_changing_caps(tmp_path):
    root = tmp_path / "costflow-lane-a/lane-a"
    root.mkdir(parents=True)
    (root / "pytest.stdout.txt").write_bytes(b"x" * partition.REPORT_LIMITS["windows"])
    checkpoints.write_progress(root / "process.json", {"state": "timeout", "cleanup_complete": False})
    with pytest.raises(ValueError, match="cap"):
        partition.stage_report("windows", tmp_path, tmp_path / "full")
    value = partition.stage_report("windows", tmp_path, tmp_path / "small", progress_only=True)
    assert value["bytes"] < 1024 * 1024 and value["retention_days"] == 1
    assert (tmp_path / "small/costflow-lane-a/lane-a/process.json").read_bytes() == (root / "process.json").read_bytes()
    assert not (tmp_path / "small/costflow-lane-a/lane-a/pytest.stdout.txt").exists()
    assert partition.REPORT_LIMITS == {"windows": 15 * 1024 * 1024, "linux": 5 * 1024 * 1024}


def test_a_budget_is_elapsed_job_time_and_other_platforms_refuse_it(tmp_path, monkeypatch):
    marker = tmp_path / "start.json"
    marker.write_text(json.dumps({"schema": "costflow.ci_job_start.v1", "started_monotonic": 100.0}))
    monkeypatch.setattr(partition.time, "monotonic", lambda: 400.0)
    assert partition.windows_a_deadline(marker) - partition.time.monotonic() == 900
    for platform, lane in (("linux", "a"), ("windows", "b"), ("windows", "c")):
        with pytest.raises(ValueError, match="only retained Windows A"):
            partition.run_partition(platform, tmp_path / "never", collect_only=False,
                                    lane=lane, job_started_file=marker)
    assert not (tmp_path / "never").exists()


@pytest.mark.parametrize("started", [float("nan"), float("inf"), -1, True, "100", 10**30])
def test_bad_budget_marker_is_rejected(tmp_path, started):
    path = tmp_path / "marker.json"
    path.write_text(json.dumps({"schema": "costflow.ci_job_start.v1", "started_monotonic": started}))
    with pytest.raises(ValueError, match="Invalid A budget"):
        partition.windows_a_deadline(path)


def test_workflow_preserves_pg_cleanup_gate_and_fixed_budget():
    workflow = yaml.safe_load((partition.ROOT / ".github/workflows/ci.yml").read_text())
    windows = workflow["jobs"]["windows-checks"]
    steps = windows["steps"]
    assert steps[0]["if"] == "${{ matrix.lane == 'a' }}" and "monotonic" in steps[0]["run"]
    lane_a = next(step for step in steps if step.get("name") == "Retained lane A")
    assert "--job-started-file" in lane_a["run"] and "--workers 2" in lane_a["run"]
    cleanup = next(step for step in steps if step.get("name") == "Stop task PostgreSQL")
    assert cleanup["if"] == "always()" and cleanup["timeout-minutes"] == 1
    assert "native-postgres-cleanup.py" in cleanup["run"] and "exit $LASTEXITCODE" in cleanup["run"]
    report = next(step for step in steps if step.get("id") == "report")
    assert report["timeout-minutes"] == 2 and "exit $fullReportExit" in report["run"]
    assert "--progress-only" in report["run"]
    assert report["run"].index("progress_ready=true") < report["run"].index("--output \"$env:RUNNER_TEMP/costflow-ci-report\"")
    upload = next(step for step in steps if step.get("name") == "Upload Windows A evidence within reserved budget")
    assert upload["timeout-minutes"] == 1 and upload["with"]["retention-days"] == 1
    assert windows["strategy"]["matrix"]["include"][0] == {"lane": "a", "timeout": 25}
    assert partition.WINDOWS_A_RESERVE_SECONDS >= 15 + 60 + 120 + 60 + 45
