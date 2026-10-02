import json
from types import SimpleNamespace

import pytest

from scripts import phase9_synthetic_api_rehearsal as mod


def test_dry_run_creates_no_runtime_or_output(monkeypatch, tmp_path, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("dry-run reached runtime")

    monkeypatch.setattr(mod, "execute", forbidden)
    monkeypatch.setattr(mod.smoke, "docker_runner", forbidden)
    output = tmp_path / "unused"
    assert mod.main(["--output", str(output)]) == 0
    assert not output.exists()
    assert json.loads(capsys.readouterr().out)["mode"] == "dry-run"


def test_wrong_cwd_fails_before_output_or_docker(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    output = tmp_path / "unused"
    with pytest.raises(mod.smoke.SmokeFailure, match="unexpected_cwd"):
        mod.execute(output)
    assert not output.exists()


def test_repository_output_fails_before_runtime(monkeypatch):
    monkeypatch.chdir(mod.ROOT)
    with pytest.raises(mod.smoke.SmokeFailure, match="outside_checkout"):
        mod.execute(mod.ROOT / "unused-synthetic-output")
    assert not (mod.ROOT / "unused-synthetic-output").exists()


def successful_jobs():
    return [
        dict(
            job_id=str(i),
            status="succeeded",
            output_revision=i + 1,
            finished_at="synthetic-time",
            last_error=None,
        )
        for i in range(5)
    ]


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "queued"),
        ("status", "running"),
        ("status", "failed"),
        ("status", "cancelled"),
        ("output_revision", None),
        ("output_revision", 0),
        ("finished_at", None),
        ("last_error", "actual-worker-error"),
    ],
)
def test_import_success_requires_terminal_persisted_results(field, value):
    jobs = successful_jobs()
    jobs[2][field] = value
    with pytest.raises(mod.smoke.SmokeFailure, match="successful_persisted_output"):
        mod.verify_import_jobs(jobs, [str(i) for i in range(5)])


def test_missing_import_job_cannot_be_replaced_by_successful_bootstrap():
    jobs = successful_jobs()
    jobs[-1]["job_id"] = "real-bootstrap-job"
    with pytest.raises(mod.smoke.SmokeFailure, match="import_job_missing"):
        mod.verify_import_jobs(jobs, [str(i) for i in range(5)])


def test_all_five_import_jobs_allow_separately_reported_bootstrap():
    jobs = successful_jobs() + [dict(job_id="real-bootstrap-job")]
    mod.verify_import_jobs(jobs, [str(i) for i in range(5)])


@pytest.mark.parametrize("mismatch", ["time", "command", "run"])
def test_unowned_process_is_never_signalled(monkeypatch, mismatch):
    process = SimpleNamespace(
        pid=123,
        args=["python", "synthetic"],
        poll=lambda: None,
        terminate=lambda: pytest.fail("unowned process signalled"),
    )
    identity = SimpleNamespace(
        create_time=lambda: 2 if mismatch == "time" else 1,
        cmdline=lambda: ["other"] if mismatch == "command" else process.args,
        environ=lambda: {"COSTFLOW_SYNTHETIC_RUN_ID": "other" if mismatch == "run" else "owned"},
    )
    monkeypatch.setattr(mod.psutil, "Process", lambda pid: identity)
    with pytest.raises(mod.smoke.SmokeFailure, match="ownership_mismatch"):
        mod.stop_owned_process(process, 1, "owned")


def test_owned_process_over_memory_bound_can_still_be_cleaned(monkeypatch):
    state = {"running": True, "signals": 0}

    def terminate():
        state["signals"] += 1
        state["running"] = False

    process = SimpleNamespace(
        pid=123,
        args=["python", "synthetic"],
        returncode=0,
        poll=lambda: None if state["running"] else 0,
        terminate=terminate,
        wait=lambda timeout: 0,
    )
    identity = SimpleNamespace(
        create_time=lambda: 1,
        cmdline=lambda: process.args,
        environ=lambda: {"COSTFLOW_SYNTHETIC_RUN_ID": "owned"},
        memory_info=lambda: SimpleNamespace(rss=9999999999),
    )
    monkeypatch.setattr(mod.psutil, "Process", lambda pid: identity)
    monkeypatch.setattr(mod.psutil, "pid_exists", lambda pid: False)
    with pytest.raises(mod.smoke.SmokeFailure, match="memory_bound"):
        mod.verify_owned_process(process, 1, "owned")
    assert mod.stop_owned_process(process, 1, "owned")["process_absent"]
    assert state["signals"] == 1
