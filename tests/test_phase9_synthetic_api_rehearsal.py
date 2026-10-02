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


def test_missing_expected_source_configuration_creates_no_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(
        mod, "execute", lambda *a, **k: pytest.fail("missing configuration reached execution")
    )
    output = tmp_path / "unused"
    with pytest.raises(SystemExit) as error:
        mod.main(["--execute", "--output", str(output)])
    assert error.value.code == 2 and not output.exists()


@pytest.mark.parametrize(
    "change",
    [
        {"host": "203.0.113.1"},
        {"port": "5433"},
        {"dbname": "costflow_staging"},
        {"user": "supabase_admin"},
        {"options": "-c search_path=other"},
        {"password": ""},
    ],
)
def test_initializer_rejects_missing_or_alternate_runtime_binding(change):
    from psycopg.conninfo import make_conninfo

    parts = {
        "host": "127.0.0.1",
        "port": "5432",
        "dbname": "costflow_shadow",
        "user": "costflow_business",
        "password": "synthetic-only",
    }
    parts.update(change)
    with pytest.raises(mod.smoke.SmokeFailure, match="binding_refused"):
        mod.validate_synthetic_binding(make_conninfo(**parts), 5432)


def test_missing_runtime_configuration_is_refused_before_connection():
    with pytest.raises(mod.smoke.SmokeFailure, match="configuration_missing"):
        mod.validate_synthetic_binding("", 5432)


@pytest.mark.parametrize(
    "tables",
    [
        {"phase9_shadow_migrations"},
        {"source_transactions", "business_flow_projection_outputs"},
        {
            "source_transactions",
            "business_flow_projection_outputs",
            "phase9_shadow_migrations",
            "unexpected",
        },
    ],
)
def test_initializer_requires_exact_schema_inventory(tables):
    with pytest.raises(mod.smoke.SmokeFailure, match="schema_inventory_mismatch"):
        mod.require_schema_inventory(
            tables, {"source_transactions", "business_flow_projection_outputs"}
        )


@pytest.mark.parametrize("populated", ["sources", "outputs", "jobs", "flow_revision"])
def test_empty_initializer_refuses_existing_state(populated):
    counts = dict.fromkeys(("sources", "outputs", "jobs", "flow_revision"), 0)
    counts[populated] = 1
    with pytest.raises(mod.smoke.SmokeFailure, match="requires_empty_inputs"):
        mod.require_empty_projection_inputs(counts)


def test_expected_source_mismatch_is_red_without_docker(monkeypatch, tmp_path):
    monkeypatch.chdir(mod.ROOT)

    def read_git(command, **kwargs):
        if "status" in command:
            return ""
        if "HEAD^{tree}" in command:
            return "b" * 40
        if "--show-current" in command:
            return "synthetic-test"
        return "a" * 40

    monkeypatch.setattr(mod.subprocess, "check_output", read_git)
    monkeypatch.setattr(
        mod.smoke, "docker_runner", lambda *a, **k: pytest.fail("wrong source reached docker")
    )
    output = tmp_path / "source-mismatch"
    assert mod.execute(output, expected_commit="c" * 40, expected_tree="d" * 40) == 1
    receipt = json.loads((output / "result.json").read_text())
    assert receipt["status"] == "failed" and receipt["error"].endswith(
        "expected_source_identity_mismatch"
    )
    assert "container_id" not in receipt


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


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "running"),
        ("output_revision", None),
        ("output_revision", 0),
        ("finished_at", None),
        ("last_error", "actual-worker-error"),
    ],
)
def test_cold_start_requires_terminal_persisted_results(field, value):
    jobs = successful_jobs()[:4]
    for job, kind in zip(
        jobs,
        (
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
            "recalculate_contract_rollups",
        ),
        strict=True,
    ):
        job["job_type"] = kind
    mod.verify_cold_start_jobs(jobs)
    jobs[2][field] = value
    with pytest.raises(mod.smoke.SmokeFailure, match="successful_persisted_output"):
        mod.verify_cold_start_jobs(jobs)


@pytest.mark.parametrize("complete,revision", [(False, "cost_summary:1"), (True, "cost_summary:0")])
def test_cold_start_readback_requires_complete_actual_revision(complete, revision):
    payload = dict(
        source_complete=True,
        projection_revision="cost_summary:1",
        rows=[dict(row_key="project-1", values=dict(summary_dynamic_cost=0))],
    )
    mod.verify_cold_start_readback(payload)
    payload.update(source_complete=complete, projection_revision=revision)
    with pytest.raises(mod.smoke.SmokeFailure, match="api_readback_mismatch"):
        mod.verify_cold_start_readback(payload)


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
