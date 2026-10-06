"""Independent diagnostic transport checks; synthetic fixture only, no Docker."""
import json
import time

import pytest
from test_phase9_synthetic_api_rehearsal import ten_execution, ten_model  # noqa: F401

from scripts import phase9_synthetic_api_rehearsal as runtime
from scripts import real_auth_recovery as recovery
from scripts import real_auth_stack as owners
from scripts import server_rebuild_reference as reference
from scripts import ten_service_cloud_ci as controller


def test_receipt_write_failure_keeps_the_original_database_cause(ten_execution, monkeypatch):  # noqa: F811
    state = ten_execution
    state.fail = "seed"
    state.error = runtime.psycopg.errors.UndefinedTable("postgresql://u:review-secret@host/db")
    original_write = reference._write_private_compose

    def deny_receipt(path, value):
        if path.name == "receipt.json":
            raise PermissionError(13, "Authorization: Bearer review-secret")
        return original_write(path, value)

    monkeypatch.setattr(reference, "_write_private_compose", deny_receipt)
    with pytest.raises(PermissionError) as caught:
        state.run()
    diagnostic = caught.value.costflow_ten_diagnostic
    assert diagnostic["stage"] == "db_relay"
    assert diagnostic["exception_type"] == "UndefinedTable"
    assert diagnostic["sqlstate"] == "42P01"
    assert "review-secret" not in json.dumps(diagnostic)
    transported = caught.value.costflow_ten_evidence
    assert transported["failure_diagnostic"] == diagnostic
    assert transported["receipt_diagnostic"]["stage"] == "receipt_write"
    assert transported["receipt_diagnostic"]["exception_type"] == "PermissionError"
    assert transported["receipt_diagnostic"]["errno"] == 13
    assert "review-secret" not in json.dumps(transported)
    assert state.events[-1] == "cleanup" and not state.owner.private.exists()


def test_outer_public_receipt_keeps_database_and_secondary_write_causes(ten_execution, monkeypatch, tmp_path, capsys):  # noqa: F811
    state = ten_execution
    state.fail = "seed"
    state.error = runtime.psycopg.errors.UndefinedTable("postgresql://u:review-secret@host/db")
    original_write = reference._write_private_compose

    def deny_receipt(path, value):
        if path.name == "receipt.json":
            raise PermissionError(13, "Authorization: Bearer review-secret")
        return original_write(path, value)

    class Acquisition:
        def __init__(self, *args):
            self.run_id, self.stage, self.substage = state.plan["run_id"], "current_ten_service_runtime", "frozen_executor"
            self.runtime_result, self.phase, self.observations = None, None, {}

        def execute(self):
            return state.run()

        def cleanup(self):
            return {"complete": True, "status": "complete", "errors": []}

        def runtime_metadata(self):
            return None  # The final private receipt could not be written.

    monkeypatch.setattr(reference, "_write_private_compose", deny_receipt)
    monkeypatch.setattr(controller, "verify_source", lambda *args: None)
    monkeypatch.setattr(controller, "load_runtime", lambda *args: (runtime, recovery, owners))
    monkeypatch.setattr(controller, "Acquisition", Acquisition)
    monkeypatch.setenv("CF_TEN_ABSOLUTE_DEADLINE", str(time.monotonic() + 600))
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    public = tmp_path / "public"
    public.mkdir(mode=0o700)
    review = {"CF_SOURCE_SHA": "a" * 40, "CF_SOURCE_TREE": "b" * 40, "CF_CONSTRUCTION_SHA": "c" * 40}
    assert controller.run(runtime.ROOT, tmp_path, public, review) == 1
    report = json.loads((public / "summary.json").read_text())
    evidence = report["runtime_evidence"]
    assert evidence["failure_diagnostic"]["stage"] == "db_relay"
    assert evidence["failure_diagnostic"]["sqlstate"] == "42P01"
    assert evidence["receipt_diagnostic"]["stage"] == "receipt_write"
    assert evidence["receipt_diagnostic"]["errno"] == 13
    assert report["native_ten_service_qualified"] is False and report["cleanup"]["complete"] is True
    output = capsys.readouterr().out
    assert "sqlstate=42P01" in output and "runtime_receipt_diagnostic_stage=receipt_write" in output
    assert "review-secret" not in output + json.dumps(report)


def test_live_sampler_records_one_failure_and_stops_sampling_until_cleanup(ten_execution, monkeypatch):  # noqa: F811
    state = ten_execution
    calls = []

    def memory():
        calls.append(time.monotonic())
        if len(calls) == 2:
            raise PermissionError(13, "review-secret")
        return {"effective_available_bytes": 6 * runtime.TEN_GIB}

    def delayed_health(*args):
        time.sleep(1.2)
        return {}

    monkeypatch.setattr(recovery, "memory_headroom", memory)
    monkeypatch.setattr(runtime, "_ten_health_schema", delayed_health)
    result = state.run()
    receipt = json.loads((state.output / "receipt.json").read_text())
    assert len(calls) == 3  # Initial sample, one watch failure, final cleanup sample.
    assert result["ten_service_qualified"] is False and receipt["cleanup"]["complete"] is True
    assert receipt["sampler_diagnostic"]["stage"] == "resource_admission"
    assert receipt["sampler_diagnostic"]["exception_type"] == "PermissionError"
    assert receipt["sampler_diagnostic"]["errno"] == 13
    assert receipt["terminal_diagnostic"]["stage"] == "cleanup_sampler"
    assert "review-secret" not in json.dumps(receipt)


@pytest.mark.parametrize("stage,exception", [
    ("db_bootstrap_identity", runtime.psycopg.errors.InvalidPassword("review-secret")),
    ("worker_sql", runtime.psycopg.errors.InsufficientPrivilege("review-secret")),
    ("admin_sql", runtime.psycopg.errors.UniqueViolation("review-secret")),
])
def test_independent_public_transport_retains_sqlstate_without_private_fields(stage, exception, capsys):
    diagnostic = runtime._ten_failure(exception, stage)
    poisoned = dict(diagnostic, message="postgresql://u:review-secret@host/db", password="review-secret",
        Authorization="Bearer review-secret", source_frames=[{"file": "/tmp/review-secret.py", "line": 13}],
        command={"operation": "exec", "exit_code": 1, "argv": ["review-secret"]})
    reduced = controller.runtime_evidence_diagnostics(runtime.ROOT, {"failure_diagnostic": poisoned,
        "container_diagnostics": [{"service": "db", "scope": "owned_synthetic_only",
            "log_summary": {"codes": ["postgres_fatal", "review-secret"], "message": "review-secret"}}],
        "cleanup_failures": [poisoned]})
    controller.public_diagnostic({"status": "failed", "runtime_evidence": reduced})
    output = capsys.readouterr().out
    assert reduced["failure_diagnostic"]["stage"] == stage
    assert reduced["failure_diagnostic"]["sqlstate"] == exception.sqlstate
    assert "sqlstate=" + exception.sqlstate in output
    assert "review-secret" not in output + json.dumps(reduced)
