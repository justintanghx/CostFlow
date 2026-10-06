"""Offline gates/readbacks and real sparse RLIMIT only; no native cgroup claim."""

import copy
import json
import signal
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from tests import native_same_host_batch_controls as controls


def environment():
    return {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "justintanghx/CostFlow",
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "123",
        "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx",
        "GITHUB_REF": "refs/heads/prep/controls", "GITHUB_SHA": "a" * 40, "GITHUB_WORKFLOW_SHA": "a" * 40,
        "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64",
        "CF_SOURCE_SHA": "b" * 40, "CF_SOURCE_TREE": "c" * 40, "CF_ENTRY_SHA": "a" * 40,
        "CF_ZERO_SPEND_EVIDENCE_SHA256": "d" * 64, "CF_ZERO_INCREMENTAL_SPEND": "true",
        "CF_BUDGET_REVIEWED_AT": "2026-10-06T14:00:00Z", "CF_INCLUDED_MINUTES": "10",
        "CF_INCLUDED_ARTIFACT_BYTES": "1048576"}


@pytest.mark.parametrize("key,value", [("GITHUB_EVENT_NAME", "push"), ("GITHUB_RUN_ATTEMPT", "2"),
    ("GITHUB_ACTOR", "other"), ("RUNNER_ENVIRONMENT", "self-hosted"), ("RUNNER_ARCH", "ARM64"),
    ("CF_ZERO_INCREMENTAL_SPEND", "false"), ("CF_SOURCE_SHA", "main"), ("CF_SOURCE_TREE", "A" * 40),
    ("CF_ENTRY_SHA", "b" * 40), ("GITHUB_REF", "refs/heads/main"), ("CF_INCLUDED_MINUTES", "9"),
    ("CF_INCLUDED_ARTIFACT_BYTES", "1048575"), ("CF_ZERO_SPEND_EVIDENCE_SHA256", ""), ("GITHUB_RUN_ID", "")])
def test_manual_identity_and_zero_cost_fail_closed(key, value):
    facts = environment()
    facts[key] = value
    with pytest.raises(controls.restore.RestoreFailure):
        controls.reviewed(facts, datetime(2026, 10, 6, 14, tzinfo=UTC))


def test_review_has_one_hour_expiry_and_no_billing_claim():
    now = datetime(2026, 10, 6, 14, tzinfo=UTC)
    assert controls.reviewed(environment(), now)["fresh_billing_read_performed_by_runner"] is False
    for then in (now - timedelta(seconds=1), now + timedelta(hours=1, seconds=1)):
        with pytest.raises(controls.restore.RestoreFailure):
            controls.reviewed(environment(), then)


@pytest.mark.parametrize("index", range(3))
def test_headroom_retains_each_original_floor(monkeypatch, index):
    floors = [2560 * controls.base.MIB, 12 * controls.base.GIB + 256 * controls.base.MIB, 32 * controls.base.MIB]
    monkeypatch.setattr(controls.restore, "_diagnostic_capacity", lambda: floors)
    assert controls.capacity()
    floors[index] -= 1
    with pytest.raises(controls.restore.RestoreFailure, match="controls_original_headroom_required"):
        controls.capacity()


def observations():
    native = {}
    for name, memory, pids in (("root", 384, 64), ("worker", 320, 56), ("watchdog", 64, 8)):
        settings = {"memory.max": str(memory * controls.base.MIB), "memory.swap.max": "0", "pids.max": str(pids),
                    "memory.oom.group": "0" if name == "root" else "1"}
        if name == "root":
            settings["cpu.max"] = "100000 100000"
        native[name] = {"controls": settings, "memory_peak_bytes": 20 * controls.base.MIB,
                        "memory_events": {"oom_kill": 0}, "pids_events": {"max": 0},
                        "cpu_stat": {"nr_throttled": 0}, "populated": False}
    return native


def test_numeric_kernel_counter_extensions_are_bounded(monkeypatch):
    monkeypatch.setattr(controls.restore, "_helper_read", lambda _: "usage_usec 2\ncore_sched.force_idle_usec 0")
    assert controls.counters(Path("unused")) == {"usage_usec": 2, "core_sched.force_idle_usec": 0}
    monkeypatch.setattr(controls.restore, "_helper_read", lambda _: "unbounded_" * 5 + " 0")
    with pytest.raises(controls.restore.RestoreFailure, match="controls_counter_shape"):
        controls.counters(Path("unused"))


def receipt():
    record = {"schema": "costflow.native_batch_controls_receipt.v1", "status": "passed",
              "real_900second_elapsed_verified": False, "production_restore_accepted": False, "production_data_used": False,
              "cases": {}, "checks": dict.fromkeys(controls.CHECKS, True)}
    for case in controls.CASES:
        measured, initial = observations(), observations()
        if case == "limits":
            measured["root"]["cpu_stat"]["nr_throttled"] = 2
            measured["worker"]["pids_events"]["max"] = 1
        if case == "worker-oom":
            measured["worker"]["memory_events"]["oom_kill"] = 3
        reason = {"limits": "normal_completion", "controller-loss": "controller_loss",
                  "short-deadline": "helper_work_deadline", "worker-oom": "controller_loss"}[case]
        result = controls.evaluate(case, {"initial": initial}, {"status": "passed", "helper_groups_absent": True, "reason": reason},
                                   measured, 0 if case == "limits" else -signal.SIGKILL, True)
        result["lock_held_through_loss"] = case == "controller-loss"
        if case == "limits":
            result.update(go_startup=True, sparse_file_limit=True)
        record["cases"][case] = result
    return record


def test_precharged_watchdog_pages_do_not_require_a_positive_new_group_peak():
    value = receipt()
    for case in value["cases"].values():
        case["native"]["watchdog"]["memory_peak_bytes"] = 0
    assert controls.validate(value) is value


@pytest.mark.parametrize("fault", ["cleanup", "reason", "exit", "peak", "populated", "drift", "cpu", "pids", "oom", "watchdog_oom"])
def test_native_evaluation_rejects_missing_kernel_or_cleanup_evidence(fault):
    case = "worker-oom" if "oom" in fault else "limits"
    ready = {"initial": observations()}
    data = copy.deepcopy(receipt()["cases"][case])
    terminal = {"status": "passed", "helper_groups_absent": True, "reason": data["reason"]}
    exit_code = data["controller_exit"]
    if fault == "cleanup":
        terminal["helper_groups_absent"] = False
    if fault == "reason":
        terminal["reason"] = "other"
    if fault == "exit":
        exit_code = 1
    if fault == "peak":
        data["native"]["worker"]["memory_peak_bytes"] = 321 * controls.base.MIB
    if fault == "populated":
        data["native"]["worker"]["populated"] = True
    if fault == "drift":
        data["native"]["worker"]["controls"]["pids.max"] = "57"
    if fault == "cpu":
        data["native"]["root"]["cpu_stat"]["nr_throttled"] = 0
    if fault == "pids":
        data["native"]["worker"]["pids_events"]["max"] = 0
    if fault == "oom":
        data["native"]["worker"]["memory_events"]["oom_kill"] = 0
    if fault == "watchdog_oom":
        data["native"]["watchdog"]["memory_events"]["oom_kill"] = 1
    with pytest.raises(controls.restore.RestoreFailure):
        controls.evaluate(case, ready, terminal, data["native"], exit_code, True)


@pytest.mark.parametrize("fault", ["900", "production", "check", "case", "false_oom", "extra_field", "raw_native", "false_loss_lock"])
def test_receipt_cannot_infer_native_success_or_expand_scope(fault):
    value = receipt()
    assert controls.validate(value) is value
    if fault == "900":
        value["real_900second_elapsed_verified"] = True
    if fault == "production":
        value["production_restore_accepted"] = True
    if fault == "check":
        value["checks"]["cpu_throttled"] = False
    if fault == "case":
        value["cases"].pop("short-deadline")
    if fault == "false_oom":
        value["cases"]["worker-oom"]["native"]["worker"]["memory_events"]["oom_kill"] = 0
    if fault == "extra_field":
        value["raw_environment"] = "private"
    if fault == "raw_native":
        value["cases"]["limits"]["native"]["worker"]["stderr"] = "private"
    if fault == "false_loss_lock":
        value["cases"]["controller-loss"]["lock_held_through_loss"] = False
    with pytest.raises(controls.restore.RestoreFailure):
        controls.validate(value)


def test_real_sparse_file_rlimit_is_bounded_and_removed(tmp_path):
    target = tmp_path / "owned-sparse"
    command = "import resource;resource.setrlimit(resource.RLIMIT_FSIZE,(16777216,16777216));" + controls.file_probe(target)
    result = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", command], capture_output=True, timeout=5)
    assert result.returncode == 0 and not target.exists() and result.stdout == b"" and result.stderr == b""


def test_blocked_nonroot_entry_preserves_safe_receipt_before_any_fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(controls, "reviewed", lambda _: {})
    monkeypatch.setattr(controls.os, "getuid", lambda: 1000)
    monkeypatch.setattr(controls.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(controls.os, "chown", lambda *_: None)
    monkeypatch.setattr(controls.base.FixturePaths, "create", lambda *_: pytest.fail("rejected entry created fixture"))
    args = SimpleNamespace(output=tmp_path / "public", source_commit="a" * 40, source_tree="b" * 40)
    assert controls.run(args) == 2
    record = json.loads((args.output / "receipt.json").read_bytes())
    assert record["failure"]["error_code"] == "controls_native_root_required"
    assert not record["production_restore_accepted"]


def test_public_report_validator_accepts_safe_public_mode_and_rejects_symlink(tmp_path):
    path = tmp_path / "receipt.json"
    path.write_text(json.dumps(receipt()))
    path.chmod(0o644)
    assert controls.read_report(path)["status"] == "passed"
    link = tmp_path / "linked.json"
    link.symlink_to(path)
    with pytest.raises(OSError):
        controls.read_report(link)


def test_unknown_fixture_file_is_preserved(tmp_path):
    state, source = tmp_path / "state", tmp_path / "daily"
    state.mkdir()
    source.mkdir()
    other = state / "not-owned"
    other.write_bytes(b"preserve")
    paths = SimpleNamespace(root=tmp_path, state=state, source=source, recheck=lambda: None)
    with pytest.raises(controls.restore.RestoreFailure, match="controls_unknown_fixture_preserved"):
        controls.remove_fixture(paths)
    assert other.read_bytes() == b"preserve" and state.exists() and source.exists()


def test_active_owned_group_preserves_its_fixture(tmp_path, monkeypatch):
    state, source = tmp_path / "state", tmp_path / "daily"
    state.mkdir()
    source.mkdir()
    budget = state / "limits-budget.json"
    controls.base.write_private(budget, {"synthetic": True})
    group = tmp_path / "simulated-group"
    group.mkdir()
    monkeypatch.setattr(controls, "Path", lambda *parts: group if parts[0] == "/sys/fs/cgroup" else Path(*parts))
    paths = SimpleNamespace(root=tmp_path, state=state, source=source, recheck=lambda: None)
    with pytest.raises(controls.restore.RestoreFailure, match="controls_active_fixture_preserved"):
        controls.remove_fixture(paths)
    assert budget.exists() and state.exists() and source.exists()


def test_serialized_controller_program_compiles_before_any_native_probe(tmp_path, monkeypatch):
    paths = SimpleNamespace(root=tmp_path, state=tmp_path, recheck=lambda: None,
                            record=lambda: {"schema": "synthetic-compilation-only", "root": str(tmp_path)})
    monkeypatch.setattr(controls, "capacity", lambda: {})
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("CF_SOURCE_SHA", "a" * 40)
    def not_started(program, _state, *, file_limit):
        assert file_limit == 16 * controls.base.MIB
        compile(program, "isolated_control_program", "exec")
        assert "KeyboardInterrupt" in program and "error_facts" in program
        raise RuntimeError("test stops before native spawn")
    monkeypatch.setattr(controls.base, "spawn_controller", not_started)
    with pytest.raises(RuntimeError, match="test stops before native spawn"):
        controls.run_case(paths, "limits", controls.time.monotonic() + 200)


def test_manual_branch_variant_is_one_ten_minute_job_without_old_matrix_or_secrets():
    path = controls.ROOT / ".github/workflows/native-minimum-diagnostic.yml"
    raw = path.read_text()
    workflow = yaml.safe_load(raw)
    assert set(workflow["on"]) == {"workflow_dispatch"} and workflow["permissions"] == {"contents": "read"}
    assert set(workflow["jobs"]) == {"linux_controls"}
    job = workflow["jobs"]["linux_controls"]
    assert job["runs-on"] == "ubuntu-24.04" and job["timeout-minutes"] == 10
    assert "approved_entry_sha" in job["if"] and "confirm_zero_incremental_spend == true" in job["if"]
    assert "--batch-controls" in raw and "retention-days: 1" in raw
    assert "secrets." not in raw and "pip install" not in raw and "docker pull" not in raw and "--run " not in raw
    assert "--kill-after=95s 430s" in raw and "16384" in raw
    for step in job["steps"]:
        if "run" in step and "<<'PY'" in step["run"]:
            compile(step["run"].split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0], str(path), "exec")


@pytest.mark.parametrize("have_receipt", [False, True])
def test_workflow_always_preserves_failure_and_never_reuses_a_pass(tmp_path, monkeypatch, have_receipt):
    workflow = yaml.safe_load((controls.ROOT / ".github/workflows/native-minimum-diagnostic.yml").read_text())
    code = next(step["run"] for step in workflow["jobs"]["linux_controls"]["steps"] if step.get("id") == "reports")
    program = code.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    out = tmp_path / "costflow-helper-controls"
    if have_receipt:
        out.mkdir()
        (out / "receipt.json").write_text(json.dumps(receipt()))
    for key, value in {"RUNNER_TEMP": str(tmp_path), "GITHUB_WORKSPACE": str(tmp_path),
                       "GITHUB_OUTPUT": str(tmp_path / "output"), "CONTROLS_OUTCOME": "failure"}.items():
        monkeypatch.setenv(key, value)
    exec(compile(program, "manual_reports", "exec"), {})
    result = controls.read_report(out / "receipt.json")
    assert result["status"] == "blocked" and not result["production_restore_accepted"]
    assert (tmp_path / "output").read_text() == "passed=false\n"
    assert set(path.name for path in out.iterdir()) == {"receipt.json"}


def test_legacy_controller_cap_and_pg_entry_stay_unchanged():
    assert controls.base.plan()["job_timeout_minutes"] == 25
    assert controls.restore.HELPER_WORK_SECONDS == 810 and controls.restore.HELPER_CLEANUP_SECONDS == 90
    assert controls.plan()["image_pulls"] == controls.plan()["containers"] == controls.plan()["databases"] == 0
    assert controls.plan()["report_bytes"] == 16384
