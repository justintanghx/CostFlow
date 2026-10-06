"""Exact vendor health statuses and public endpoint diagnostics, without Docker or DB."""
import itertools
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import httpx
import pytest
from test_phase9_synthetic_api_rehearsal import ten_check
from test_phase9_synthetic_api_rehearsal import ten_model as shared_ten_model

from scripts import phase9_synthetic_api_rehearsal as runtime
from scripts import ten_service_cloud_ci as controller

ten_model = shared_ten_model
EXPECTED = {
    "auth": ("auth", 9999, "/health", 200),
    "kong_auth": ("kong", 8000, "/auth/v1/health", 200),
    "business_ready": ("business_api", 8080, "/ready", 200),
    "admin_service": ("admin_service", 8080, "/health", 200),
    "ai_gateway": ("ai_gateway", 8080, "/ai/health", 200),
    "supavisor": ("supavisor", 4000, "/api/health", 204),
}


class SQLBoundary(Exception):
    pass


@pytest.fixture
def health_loop(monkeypatch):
    native, destinations, requests = [], [], []
    owner = SimpleNamespace(deadline=10000, check=lambda: None,
        wait_exec=lambda service, argv: native.append((service, argv)) or 0,
        owned_endpoint=lambda service: destinations.append(service) or {"ip": "127.0.0.1"})
    original_client = httpx.Client
    clock = itertools.count(0, 10)
    monkeypatch.setattr(runtime.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(runtime.time, "sleep", lambda _: None)
    monkeypatch.setattr(runtime.psycopg, "connect", lambda *_a, **_kw: (_ for _ in ()).throw(SQLBoundary()))

    def execute(*, failure=None, status=None, transport_error=False, status_before_transport=None, body=None, real_client=None):
        def handler(request):
            profile = next(v for v in EXPECTED.values() if (v[1], v[2]) == (request.url.port, request.url.path))
            requests.append((profile[0], request.url.port, request.url.path, dict(request.headers)))
            if profile[0] == failure:
                if transport_error:
                    if status_before_transport is not None and sum(r[0] == failure for r in requests) == 1:
                        return httpx.Response(status_before_transport, request=request)
                    try:
                        raise ConnectionRefusedError(111, "private-secret /private/path")
                    except OSError as cause:
                        raise httpx.ConnectError("private-secret Bearer private-token", request=request) from cause
                if real_client is not None:
                    reply = real_client.get("/api/health")
                    return httpx.Response(reply.status_code, request=request)
                return httpx.Response(status, json=body or {"ok": True, "configured": True}, request=request)
            return httpx.Response(profile[3], json={"ok": True, "configured": True}, request=request)
        monkeypatch.setattr(runtime.httpx, "Client", lambda **kw: original_client(transport=httpx.MockTransport(handler), **kw))
        try:
            runtime._ten_health_schema(owner, "synthetic-unused", "synthetic-unused", "synthetic-private-key")
        except (runtime.smoke.SmokeFailure, SQLBoundary) as error:
            return error
        raise AssertionError("SQL boundary was bypassed")

    return SimpleNamespace(execute=execute, owner=owner, native=native, destinations=destinations,
        requests=requests, original_client=original_client)


@pytest.mark.parametrize("status,accepted", [(204, True), (200, False)])
def test_actual_loopback_supavisor_status_has_exact_contract(health_loop, status, accepted):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == "/api/health"
            self.send_response(status)
            self.end_headers()
        def log_message(self, *_args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with health_loop.original_client(base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False, timeout=3) as client:
            error = health_loop.execute(failure="supavisor", real_client=client)
        assert isinstance(error, SQLBoundary if accepted else runtime.smoke.SmokeFailure)
        assert health_loop.owner.http_probe["last_http_status"] == status
        assert health_loop.owner.http_probe["successful_checks"] == {name: 200 for name in list(EXPECTED)[:5]}
        if not accepted:
            assert str(error) == "ten_service_http_health_timeout"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        assert not thread.is_alive()


def test_all_six_routes_and_ten_service_commands_are_checked_before_sql(health_loop, ten_model):
    assert runtime.TEN_HTTP_HEALTH == EXPECTED
    assert isinstance(health_loop.execute(), SQLBoundary)
    assert health_loop.destinations == [v[0] for v in EXPECTED.values()]
    assert [v[:3] for v in health_loop.requests] == [v[:3] for v in EXPECTED.values()]
    assert [v[0] for v in health_loop.native] == ["db", "rest", "kong"]
    assert all(("apikey" in headers) == (service == "kong") for service, _, _, headers in health_loop.requests)
    assert set(ten_model.record["snapshots"][0]["containers"]) == set(runtime.TEN_LIMITS)
    assert ten_check(ten_model)["evidence_consistency_valid"] is True


@pytest.mark.parametrize("service", ["auth", "kong", "business_api", "admin_service", "ai_gateway"])
@pytest.mark.parametrize("status", [201, 204, 503])
def test_other_five_routes_still_require_exact_200(health_loop, service, status):
    error = health_loop.execute(failure=service, status=status)
    assert isinstance(error, runtime.smoke.SmokeFailure) and str(error) == "ten_service_http_health_timeout"
    diagnostic = runtime._ten_failure(error, "health_http", health_loop.owner)
    assert diagnostic["http_probe"]["service"] == service
    assert diagnostic["http_probe"]["last_http_status"] == status
    assert diagnostic["http_probe"]["expected_status"] == 200


@pytest.mark.parametrize("status", [201, 202, 503])
def test_supavisor_does_not_accept_arbitrary_success_or_unhealthy_codes(health_loop, status):
    error = health_loop.execute(failure="supavisor", status=status)
    assert isinstance(error, runtime.smoke.SmokeFailure)
    assert health_loop.owner.http_probe["expected_status"] == 204


@pytest.mark.parametrize("check", list(EXPECTED))
def test_final_oracle_rejects_each_incorrect_health_status(ten_model, check):
    ten_model.record["readback"]["health_statuses"][check] = 200 if check == "supavisor" else 204
    with pytest.raises(runtime.smoke.SmokeFailure, match="protocol_readback"):
        ten_check(ten_model)


@pytest.mark.parametrize("last_status", [None, 503])
def test_transport_diagnostic_survives_recovery_reductions_without_secrets(health_loop, tmp_path, capsys, last_status):
    error = health_loop.execute(failure="supavisor", transport_error=True, status_before_transport=last_status)
    diagnostic = runtime._ten_failure(error, "health_http", health_loop.owner)
    probe = diagnostic["http_probe"]
    assert probe["last_http_status"] == last_status
    assert probe["last_transport_error"] == {"exception_type": "ConnectError", "errno": 111}
    record = {"failure_diagnostic": diagnostic}
    for _ in range(3):
        record = controller.runtime_evidence_diagnostics(runtime.ROOT, record)
        assert record["failure_diagnostic"]["http_probe"] == probe
    owner = controller.Acquisition.__new__(controller.Acquisition)
    owner.private, owner.source = tmp_path, runtime.ROOT
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime/receipt.json").write_text(json.dumps({"status": "failed", "cleanup": {"complete": True}, **record}))
    metadata = owner.runtime_metadata()
    assert metadata["failure_diagnostic"]["http_probe"] == probe
    controller.public_diagnostic({"status": "failed", "runtime_evidence": metadata})
    output = capsys.readouterr().out
    assert "http_service=supavisor" in output and "http_route=/api/health" in output
    assert "http_transport_exception_type=ConnectError" in output and "http_transport_errno=111" in output
    assert all(v not in output + json.dumps(metadata) for v in ["private-secret", "private-token", "synthetic-private-key", "/private/path"])


@pytest.mark.parametrize("field,value", [("check", "private-secret"), ("service", "private-secret"),
    ("route", "/private-secret"), ("port", True), ("expected_status", 200)])
def test_diagnostic_endpoint_identity_cannot_be_forged(field, value):
    probe = {"check": "supavisor", "service": "supavisor", "port": 4000, "route": "/api/health", "expected_status": 204}
    probe[field] = value
    assert controller.reduced_http_probe(EXPECTED, probe) is None


def test_diagnostic_unknown_fields_and_untyped_results_are_discarded(capsys):
    probe = {"check": "supavisor", "service": "supavisor", "port": 4000, "route": "/api/health", "expected_status": 204,
        "last_http_status": True, "last_transport_error": {"exception_type": "private-secret", "errno": True, "message": "private-secret"},
        "url": "http://private-secret", "headers": {"Authorization": "Bearer private-secret"},
        "successful_checks": {"auth": 200, "kong_auth": True, "supavisor": 204, "private-secret": 200}}
    value = controller.reduced_http_probe(EXPECTED, probe)
    assert value["last_http_status"] is None and value["successful_checks"] == {"auth": 200}
    assert value["last_transport_error"] == {"exception_type": "exception_unavailable"}
    assert "private-secret" not in json.dumps(value)
    result = controller.runtime_failure_metadata(runtime.ROOT, {"stage": "health_http", "http_probe": probe})
    controller.public_diagnostic({"status": "failed", "runtime_evidence": {"failure_diagnostic": result}})
    assert "private-secret" not in capsys.readouterr().out
