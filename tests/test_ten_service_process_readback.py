"""Strict process/read-only SQL contracts; shipping DB and Docker are modelled."""
import json
import subprocess
import time
from types import SimpleNamespace

import httpx
import pytest
from test_phase9_synthetic_api_rehearsal import ten_check, ten_plan
from test_phase9_synthetic_api_rehearsal import ten_model as shared_ten_model

from scripts import phase9_synthetic_api_rehearsal as runtime
from scripts import real_auth_stack as stack
from scripts import ten_service_cloud_ci as controller

ten_model = shared_ten_model
TOP_ERROR = "Error response from daemon: Couldn't find PID field in ps output\n"
READBACK = {
    "show server_version_num": "150008",
    "select count(*) from auth.schema_migrations": 69,
    "select count(*) from phase9_shadow_migrations": 74,
    "select data_type from information_schema.columns where table_schema='public' and table_name='cloud_sessions' and column_name='session_id'": "uuid",
    "select count(*) from pg_tables where schemaname='ai_gateway'": 5,
    "select count(*) from ai_gateway.provider_secrets": 0,
    "select count(*) from _supavisor.tenants where external_id='synthetic-ten'": 1,
    "select count(*) from pg_tables where schemaname='_supavisor'": 5,
}


@pytest.fixture
def process_readback(monkeypatch):
    statements, commands, connections = [], [], []
    class Connection:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            pass
        def execute(self, statement):
            statements.append(statement)
            assert statement == "set transaction read only" or statement in READBACK
            return SimpleNamespace(fetchone=lambda: (READBACK[statement],))
    def connect(dsn):
        connections.append(dsn)
        return Connection()
    original_client = httpx.Client
    def reply(request):
        status = 204 if request.url.port == 4000 else 200
        return httpx.Response(status, json={"ok": True, "configured": True}, request=request)
    monkeypatch.setattr(runtime.psycopg, "connect", connect)
    monkeypatch.setattr(runtime.httpx, "Client", lambda **kw: original_client(transport=httpx.MockTransport(reply), **kw))
    owner = SimpleNamespace(deadline=time.monotonic()+30, check=lambda: None,
        container_ids={"ai_gateway": "a" * 64}, owned_endpoint=lambda _: {"ip": "127.0.0.1"},
        wait_exec=lambda service, argv: commands.append(("native", service, tuple(argv))) or 0)
    def execute(count):
        def docker(*args):
            commands.append(args)
            assert args == ("top", "a" * 64, "-eo", "pid,args")
            return "PID COMMAND\n1 uvicorn ai_gateway.app:app --workers 2\n2 python resource_tracker\n" + "".join(
                f"{n+10} python -c from multiprocessing.spawn import spawn_main; spawn_main()\n" for n in range(count))
        owner.docker = docker
        return runtime._ten_health_schema(owner, "synthetic-admin", "synthetic-pooler", "synthetic-key")
    return SimpleNamespace(execute=execute, statements=statements, commands=commands, connections=connections)


def test_worker_probe_keeps_PID_and_all_existing_readonly_SQL_contracts(process_readback):
    result = process_readback.execute(2)
    assert result["ai_workers"] == 2
    assert result["health_statuses"] == {k: v[3] for k, v in runtime.TEN_HTTP_HEALTH.items()}
    assert result["native_health_exit_codes"] == {"db": 0, "rest": 0, "kong": 0}
    assert process_readback.connections == ["synthetic-admin", "synthetic-pooler"]
    assert process_readback.statements == ["set transaction read only", *list(READBACK)[:6],
        "set transaction read only", *list(READBACK)[6:]]
    assert process_readback.commands[-1] == ("top", "a" * 64, "-eo", "pid,args")


@pytest.mark.parametrize("count", [0, 1, 3])
def test_actual_probe_still_rejects_any_worker_count_other_than_two(process_readback, count):
    with pytest.raises(runtime.smoke.SmokeFailure, match="ten_service_actual_ai_worker_count"):
        process_readback.execute(count)


@pytest.mark.parametrize("count", [0, 1, 3])
def test_final_oracle_still_rejects_non_two_worker_readback(ten_model, count):
    ten_model.record["readback"]["ai_workers"] = count
    with pytest.raises(runtime.smoke.SmokeFailure, match="ten_service_protocol_readback"):
        ten_check(ten_model)


@pytest.mark.parametrize("operation", ["top", "inspect", "create", "start"])
def test_daemon_error_is_classified_with_the_observed_operation(ten_model, operation):
    result = subprocess.CompletedProcess([], 1, TOP_ERROR, TOP_ERROR)
    result.costflow_combined_output = True
    owner = runtime.TenServiceStack(ten_plan(ten_model), runner=lambda *_a, **_kw: result)
    with pytest.raises(stack.contract.RehearsalBlocked) as caught:
        owner.docker(operation, "a" * 64)
    diagnostic = runtime._ten_failure(caught.value, "ai_worker_count", owner)
    expected = "docker_start_rejected" if operation == "start" else "docker_daemon_rejected"
    assert diagnostic["command"]["operation"] == operation
    assert diagnostic["command"]["codes"] == sorted([expected, "docker_ps_pid_field_missing"])
    assert diagnostic["command"]["captured_bytes"] == len(TOP_ERROR.encode())
    for _ in range(3):
        diagnostic = controller.runtime_failure_metadata(runtime.ROOT, diagnostic)
    assert diagnostic["command"]["codes"] == sorted([expected, "docker_ps_pid_field_missing"])


def test_top_cause_survives_public_stdout_without_becoming_start_or_exporting_secrets(ten_model, capsys):
    payload = TOP_ERROR + "Bearer private-token password=private-secret /srv/private-path"
    result = subprocess.CompletedProcess([], 1, "", payload)
    owner = runtime.TenServiceStack(ten_plan(ten_model), runner=lambda *_a, **_kw: result)
    with pytest.raises(stack.contract.RehearsalBlocked) as caught:
        owner.docker("top", "a" * 64, "-eo", "args")
    record = {"failure_diagnostic": runtime._ten_failure(caught.value, "ai_worker_count", owner)}
    for _ in range(3):
        record = controller.runtime_evidence_diagnostics(runtime.ROOT, record)
    controller.public_diagnostic({"status": "failed", "runtime_evidence": record})
    output = capsys.readouterr().out
    assert "command_operation=top" in output and "command_code=docker_ps_pid_field_missing" in output
    assert "docker_start_rejected" not in output
    assert all(value not in output+json.dumps(record) for value in ("private-token", "private-secret", "private-path"))


def test_retention_readback_preserves_current_event_and_requires_deletion_audit(monkeypatch):
    statements = []
    class Connection:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            pass
        def execute(self, statement):
            statements.append(statement)
            assert statement == "set transaction read only" or statement.startswith("select count(*) from business_diagnostics_events")
            count = 0 if "diagnostics_id='synthetic-old'" in statement else 1
            return SimpleNamespace(fetchone=lambda: (count,))
    monkeypatch.setattr(runtime.psycopg, "connect", lambda _dsn: Connection())
    owner = SimpleNamespace(deadline=time.monotonic()+30, check=lambda: None)
    result = runtime._ten_retention(owner, "synthetic-business")
    assert result == {"old_remaining": 0, "current_remaining": 1, "deleted_audit": 1, "target": "staging"}
    assert statements[0] == "set transaction read only" and len(statements) == 4
    assert "event_type='maintenance'" in statements[-1] and "context->>'status'='succeeded'" in statements[-1]


@pytest.mark.parametrize("versions", [["TLSv1.2"], ["TLSv1.3"], ["TLSv1.1", "TLSv1.3"]])
def test_final_oracle_requires_both_retained_TLS_versions(ten_model, versions):
    ten_model.record["readback"]["tls_versions"] = versions
    with pytest.raises(runtime.smoke.SmokeFailure, match="ten_service_protocol_readback"):
        ten_check(ten_model)
