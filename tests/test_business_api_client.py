from __future__ import annotations

import gzip
import http.server
import json
import threading

import pytest

from costflow.db import open_db
from costflow.services.business_api_client import (
    SETTING_BUSINESS_API_URL,
    BusinessApiAuthError,
    BusinessApiClient,
    BusinessApiClientVersionError,
    BusinessApiUnavailable,
    _decode_http_body,
    build_business_api_client,
    build_business_api_client_from_cloud,
    load_business_api_url,
)


@pytest.mark.parametrize("change", ["schema", "scope", "content", "valid"])
def test_published_ledger_read_rejects_changed_scope_or_content(monkeypatch, change):
    from costflow.services.financial_ledger_candidates import candidate_hash

    value = {"schema": "published_ledger.v1", "org_id": "local", "project_id": "p1", "revision": 1,
             "version_id": "one", "lines": [], "import_context": {}}
    value["content_hash"] = candidate_hash(value)
    if change == "schema":
        value["schema"] = "future.v9"
    elif change == "scope":
        value["project_id"] = "p2"
        value["content_hash"] = candidate_hash({k: v for k, v in value.items() if k != "content_hash"})
    elif change == "content":
        value["revision"] = 2
    client = BusinessApiClient(base_url="http://test", token_provider=lambda: "test")
    monkeypatch.setattr(client, "_request", lambda *_args, **_kwargs: value)
    if change == "valid":
        assert client.read_published_financial_ledger("p1") == value
    else:
        with pytest.raises(ValueError, match="scope or content"):
            client.read_published_financial_ledger("p1")


def test_plain_http_transport_does_not_initialize_https_handler(monkeypatch) -> None:
    requested: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requested.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, _format, *_args) -> None:
            pass

    monkeypatch.setattr(
        "costflow.services.business_api_client.urllib.request.HTTPSHandler",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("plain HTTP must not initialize the HTTPS handler")
        ),
    )
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        client = BusinessApiClient(
            base_url=f"http://127.0.0.1:{port}",
            token_provider=lambda: "token-1",
        )
        response = client._raw_request(
            "GET",
            f"http://127.0.0.1:{port}/health",
            headers={},
            body=None,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert response.status == 200
    assert response.text == '{"ok": true}'
    assert requested == ["/health"]


def test_plain_http_transport_lazily_handles_https_redirect(monkeypatch) -> None:
    opened: list[str] = []

    class Response:
        status = 200
        code = 200
        msg = "OK"
        headers = {"content-type": "application/json"}

        def read(self) -> bytes:
            return b'{"ok": true}'

        def close(self) -> None:
            pass

        def info(self):
            return self.headers

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(302)
            self.send_header("Location", "https://example.test/health")
            self.end_headers()

        def log_message(self, _format, *_args) -> None:
            pass

    def https_open(_self, request):
        opened.append(request.full_url)
        return Response()

    monkeypatch.setattr(
        "costflow.services.business_api_client._LazyHTTPSHandler.https_open",
        https_open,
    )
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        client = BusinessApiClient(
            base_url=f"http://127.0.0.1:{port}",
            token_provider=lambda: "token-1",
        )
        response = client._raw_request(
            "GET",
            f"http://127.0.0.1:{port}/upgrade",
            headers={},
            body=None,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert response.status == 200
    assert response.text == '{"ok": true}'
    assert opened == ["https://example.test/health"]


def test_business_api_client_reads_projects_and_sets_headers(tmp_path, monkeypatch) -> None:
    seen: dict[str, object] = {}

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen["method"] = method
        seen["url"] = url
        seen["headers"] = headers
        seen["body"] = body
        return (
            200,
            json.dumps(
                {
                    "ok": True,
                    "read_model": "project_master",
                    "snapshot_version": "project_master:abc",
                    "generated_at": "2026-07-05T00:00:00+00:00",
                    "scope": {},
                    "payload": [{"project_uid": "project-1"}],
                }
            ),
        )

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        version_provider=lambda: "2.2.1",
        transport=transport,
    )
    response = client.read_projects()

    assert response["payload"][0]["project_uid"] == "project-1"
    assert seen["method"] == "GET"
    assert seen["url"] == "https://example.test/business-api/read-models/projects"
    assert seen["headers"]["Authorization"] == "Bearer token-1"
    assert seen["headers"]["X-CostFlow-Client-Version"] == "2.2.1"
    assert seen["headers"]["X-CostFlow-Operation-Id"]
    assert seen["headers"]["X-CostFlow-Diagnostics-Id"]
    assert seen["headers"]["X-CostFlow-Actor-Session-Id"]

    db = open_db(tmp_path / "device-settings.db", device_settings_only=True)
    try:
        from costflow.db import SettingsDAO

        SettingsDAO(db).set(SETTING_BUSINESS_API_URL, "http://127.0.0.1:60930")
        assert load_business_api_url(db) == "http://127.0.0.1:60930"
        monkeypatch.setattr(
            SettingsDAO,
            "get",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("db busy")),
        )
        with pytest.raises(BusinessApiUnavailable, match="endpoint could not be read"):
            load_business_api_url(db)
        cloud = type(
            "Cloud",
            (),
            {
                "_costflow_verified_business_api_url": "http://127.0.0.1:60930",
                "_access_token": lambda self: "token-1",
                "session_id": lambda self: "session-1",
                "ensure_active_session": lambda self, *, force: {"active": True},
            },
        )()
        rebound = build_business_api_client_from_cloud(db, cloud, transport=transport)
        rebound.read_projects()
        assert seen["url"] == "http://127.0.0.1:60930/read-models/projects"
    finally:
        db.close()


def test_business_api_client_reads_project_mapping_conditionally() -> None:
    seen = {}

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen.update(method=method, url=url, headers=headers, body=body)
        return (
            200,
            json.dumps(
                {
                    "ok": True,
                    "read_model": "project_mapping",
                    "snapshot_version": "project_mapping:abc",
                    "generated_at": "2026-07-11T00:00:00+00:00",
                    "scope": {"source_project_token": "Project One"},
                    "payload": {"mapping": {"revision": 3}},
                }
            ),
            {"etag": '"project_mapping:abc"'},
        )

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )
    result = client.read_project_mapping("Project One", etag='"old"')

    assert result.envelope["payload"]["mapping"]["revision"] == 3
    assert seen["method"] == "GET"
    assert seen["url"].endswith("/read-models/project-mappings/Project%20One")
    assert seen["headers"]["If-None-Match"] == '"old"'


def test_business_api_client_reads_project_mapping_batch_once() -> None:
    seen = {}

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen.update(method=method, url=url, headers=headers, body=body)
        return (
            200,
            json.dumps(
                {
                    "ok": True,
                    "read_model": "project_mappings",
                    "snapshot_version": "project_mappings:4:abc",
                    "generated_at": "2026-07-11T00:00:00+00:00",
                    "scope": {"source_project_tokens": ["Project One", "Project Two"]},
                    "payload": {
                        "schema_version": "project_mappings.v1",
                        "source_project_tokens": ["Project One", "Project Two"],
                        "mappings": [],
                        "projection_revision": "project_mappings:4:abc",
                        "canonical_hash": "a" * 64,
                    },
                }
            ),
        )

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )

    response = client.read_project_mappings(("Project One", "Project Two"))

    assert response["read_model"] == "project_mappings"
    assert seen["method"] == "POST"
    assert seen["url"].endswith("/read-models/project-mappings/batch")
    assert json.loads(seen["body"]) == {"source_project_tokens": ["Project One", "Project Two"]}


def test_business_api_client_auth_facade_uses_public_login_and_token_logout() -> None:
    seen: list[tuple[str, str, dict[str, str], bytes | None]] = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen.append((method, url, headers, body))
        if url.endswith("/auth/login"):
            return (
                200,
                json.dumps(
                    {
                        "access_token": "token-1",
                        "refresh_token": "refresh-1",
                        "user_id": "uid-1",
                        "role": "editor",
                        "force_password_change": True,
                    }
                ),
            )
        return (200, '{"ok":true}')

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        version_provider=lambda: "2.2.1",
        transport=transport,
    )

    login = client.auth_login("ZhangSan", "secret")
    changed = client.auth_change_password("Current1!", "NewPass1!")
    logout = client.auth_logout()

    assert login["access_token"] == "token-1"
    assert login["force_password_change"] is True
    assert changed == {"ok": True}
    assert logout == {"ok": True}
    login_method, login_url, login_headers, login_body = seen[0]
    assert (login_method, login_url) == ("POST", "https://example.test/business-api/auth/login")
    assert "Authorization" not in login_headers
    assert json.loads(login_body or b"{}") == {"username": "ZhangSan", "password": "secret"}
    assert seen[1][0:2] == ("POST", "https://example.test/business-api/auth/password")
    assert seen[1][2]["Authorization"] == "Bearer token-1"
    assert json.loads(seen[1][3] or b"{}") == {
        "current_password": "Current1!",
        "new_password": "NewPass1!",
    }
    assert seen[2][0:2] == ("POST", "https://example.test/business-api/auth/logout")
    assert seen[2][2]["Authorization"] == "Bearer token-1"


def test_business_api_client_uploads_api_request_diagnostics(monkeypatch) -> None:
    events: list[dict[str, object]] = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        return (
            200,
            json.dumps(
                {
                    "ok": True,
                    "read_model": "project_master",
                    "snapshot_version": "project_master:abc",
                    "generated_at": "2026-07-05T00:00:00+00:00",
                    "scope": {},
                    "payload": [],
                }
            ),
        )

    def upload_event_async(client, **kwargs):
        events.append(kwargs)

    from costflow.services import cloud_diagnostics

    monkeypatch.setattr(cloud_diagnostics, "upload_event_async", upload_event_async)
    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        version_provider=lambda: "2.2.1",
        transport=transport,
        diagnostics_enabled=True,
    )

    client.read_projects()

    assert events[0]["component"] == "desktop.business_api"
    assert events[0]["context"]["event_type"] == "api_request"
    assert events[0]["context"]["path"] == "/read-models/projects"
    assert events[0]["context"]["status"] == 200


def test_business_api_client_records_client_diagnostic_without_recursive_event(monkeypatch) -> None:
    calls: list[tuple[str, str, dict[str, str], bytes | None]] = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        calls.append((method, url, headers, body))
        return (200, '{"ok":true,"diagnostics_id":"diag-1"}')

    def fail_upload_event_async(*args, **kwargs):
        raise AssertionError("diagnostics upload should not recursively emit an API event")

    from costflow.services import cloud_diagnostics

    monkeypatch.setattr(cloud_diagnostics, "upload_event_async", fail_upload_event_async)
    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )

    response = client.record_client_diagnostic(
        {
            "severity": "info",
            "component": "desktop.test",
            "message": "hello",
            "context": {"machine_id": "m1"},
            "redacted": True,
            "diagnostics_id": "visible-diagnostic-1",
        }
    )

    assert response["diagnostics_id"] == "diag-1"
    assert calls[0][0] == "POST"
    assert calls[0][1].endswith("/diagnostics/client-errors")
    assert calls[0][2]["X-CostFlow-Diagnostics-Id"] == "visible-diagnostic-1"
    assert b"visible-diagnostic-1" not in (calls[0][3] or b"")


def test_build_business_api_client_has_no_implicit_embedded_ca(tmp_path) -> None:
    db = open_db(str(tmp_path / "t.db"))
    try:
        client = build_business_api_client(db, lambda: "token-1")
        assert client._ca_cert is None
        assert client._verify_tls is True
    finally:
        db.close()


def test_business_api_client_builds_query_string_for_cost_summary() -> None:
    seen = {}

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen["url"] = url
        return (
            200,
            json.dumps(
                {
                    "ok": True,
                    "read_model": "cost_summary",
                    "snapshot_version": "cost_summary:abc",
                    "generated_at": "2026-07-05T00:00:00+00:00",
                    "scope": {},
                    "payload": {"rows": []},
                }
            ),
        )

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )
    client.read_cost_summary(
        project_ids=("project-1",),
        project_types=("Spec",),
        cost_owners=("Owner A",),
        include_unconfirmed=False,
        cached_only=True,
    )

    assert "project_ids=project-1" in seen["url"]
    assert "project_types=Spec" in seen["url"]
    assert "cost_owners=Owner+A" in seen["url"]
    assert "include_unconfirmed=false" in seen["url"]
    assert "cached_only=true" in seen["url"]


def test_business_api_client_reads_off_process_costs() -> None:
    seen = {}

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen["method"] = method
        seen["url"] = url
        return (
            200,
            json.dumps(
                {
                    "ok": True,
                    "read_model": "off_process_costs",
                    "snapshot_version": "off_process_costs:abc",
                    "generated_at": "2026-07-06T00:00:00+00:00",
                    "scope": {},
                    "payload": {
                        "rows": [
                            {
                                "id": "opc-1",
                                "project_id": "project-1",
                                "project_name": "Alpha",
                                "cost_code": "06-11-0010",
                            }
                        ]
                    },
                }
            ),
        )

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )

    response = client.read_off_process_costs()

    assert response["payload"]["rows"][0]["id"] == "opc-1"
    assert seen["method"] == "GET"
    assert seen["url"].endswith("/read-models/off-process-costs")


def test_business_api_client_reads_source_transactions_with_page_scope() -> None:
    seen = {}

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen["method"] = method
        seen["url"] = url
        seen["headers"] = headers
        return (
            200,
            json.dumps(
                {
                    "ok": True,
                    "read_model": "source_transactions",
                    "snapshot_version": "source_transactions:abc",
                    "generated_at": "2026-07-06T00:00:00+00:00",
                    "scope": {
                        "source_keys": ["speed_lark"],
                        "limit": 100,
                        "offset": 200,
                    },
                    "payload": {
                        "rows": [
                            {
                                "source_key": "speed_lark",
                                "record_key": "speed-1",
                                "request_no": "REQ-1",
                            }
                        ],
                        "limit": 100,
                        "offset": 200,
                        "has_more": False,
                        "source_keys": ["speed_lark"],
                    },
                }
            ),
        )

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )

    response = client.read_source_transactions(
        source_keys=("speed_lark",),
        limit=100,
        cursor="source-cursor-200",
    )

    assert response["payload"]["rows"][0]["record_key"] == "speed-1"
    assert seen["method"] == "GET"
    assert seen["url"].endswith(
        "/read-models/source-transactions?source_keys=speed_lark&limit=100&cursor=source-cursor-200"
    )
    assert seen["headers"]["X-CostFlow-Actor-Session-Id"]


def test_business_api_client_supports_cursor_and_conditional_gzip_read_models() -> None:
    seen = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen.append((method, url, dict(headers)))
        if headers.get("If-None-Match"):
            return 304, "", {"ETag": "etag-current"}
        return (
            200,
            json.dumps({"snapshot_version": "projects:1", "payload": []}),
            {"ETag": "etag-1"},
        )

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )

    client.read_source_transactions(cursor="next-page")
    fresh = client.read_model_conditional("/read-models/projects")
    not_modified = client.read_model_conditional("/read-models/projects", etag=fresh.etag)

    assert "cursor=next-page" in seen[0][1]
    assert seen[1][2]["Accept-Encoding"] == "gzip"
    assert fresh.envelope == {"snapshot_version": "projects:1", "payload": []}
    assert fresh.etag == "etag-1"
    assert not_modified.not_modified is True
    assert not_modified.status == 304
    assert seen[2][2]["If-None-Match"] == "etag-1"


def test_business_api_client_reads_scoped_flow_projection_keyset_page() -> None:
    seen = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen.append((method, url, dict(headers), body))
        return 200, json.dumps({"payload": {"details": []}}), {"ETag": "flow-etag"}

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )

    result = client.read_flow_projection_page(
        project_ids=("P-2", "P-1"),
        limit=250,
        cursor="opaque-cursor",
        etag='"previous"',
    )

    assert seen[0][0] == "GET"
    assert seen[0][1].endswith(
        "/read-models/flow-projection?project_ids=P-2&project_ids=P-1&limit=250&cursor=opaque-cursor"
    )
    assert seen[0][2]["If-None-Match"] == '"previous"'
    assert result.etag == "flow-etag"


def test_business_api_client_decodes_gzip_response_payload() -> None:
    compressed = gzip.compress(b'{"payload":{"rows":[]}}')

    assert _decode_http_body(compressed, {"content-encoding": "gzip"}) == '{"payload":{"rows":[]}}'


def test_business_api_client_posts_mutations() -> None:
    seen: list[tuple[str, str, dict[str, str], bytes | None]] = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen.append((method, url, dict(headers), body))
        if url.endswith("/mutations/validate"):
            return (
                200,
                json.dumps(
                    {
                        "ok": True,
                        "accepted": True,
                        "operation_id": "op-1",
                        "diagnostics_id": "diag-1",
                        "impacted": {
                            "operation": "upsert",
                            "entity_type": "project_master",
                            "direct_tables": ["project_master"],
                            "read_models": ["project_resolution"],
                            "compute_jobs": ["rebuild_project_resolution"],
                            "cache_scopes": ["project"],
                        },
                        "queued": True,
                        "reason": "",
                    }
                ),
            )
        return (
            200,
            json.dumps(
                {
                    "ok": True,
                    "revision": 4,
                    "audit_id": "audit-1",
                    "operation_id": "op-1",
                    "diagnostics_id": "diag-1",
                    "impacted": {
                        "operation": "upsert",
                        "entity_type": "project_master",
                        "direct_tables": ["project_master"],
                        "read_models": ["project_resolution"],
                        "compute_jobs": ["rebuild_project_resolution"],
                        "cache_scopes": ["project"],
                    },
                    "queued_jobs": [],
                }
            ),
        )

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )

    payload = {
        "operation": "upsert",
        "entity_type": "project_master",
        "entity_id": "project-1",
        "base_revision": 3,
        "payload": {"field_key": "project_info_project_name", "new_value": "Renamed"},
        "client_mutation_id": "client-1",
    }
    validated = client.validate_mutation(payload)
    committed = client.commit_mutation(payload)

    assert validated["accepted"] is True
    assert validated["queued"] is True
    assert committed["audit_id"] == "audit-1"
    assert seen[0][0] == "POST"
    assert seen[0][1].endswith("/mutations/validate")
    validate_body = json.loads((seen[0][3] or b"{}").decode("utf-8"))
    assert validate_body["entity_type"] == "project_master"
    assert "actor_session_id" not in validate_body
    assert seen[0][2]["X-CostFlow-Actor-Session-Id"]
    assert seen[1][0] == "POST"
    assert seen[1][1].endswith("/mutations")
    commit_body = json.loads((seen[1][3] or b"{}").decode("utf-8"))
    assert commit_body["actor_session_id"]
    assert commit_body["idempotency_key"] == "client-1"
    assert seen[1][2]["Idempotency-Key"] == "client-1"
    assert seen[1][2]["X-CostFlow-Actor-Session-Id"] == commit_body["actor_session_id"]


def test_business_api_client_uploads_import_file_with_write_contract(tmp_path) -> None:
    seen: list[tuple[str, str, dict[str, str], bytes | None]] = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen.append((method, url, headers, body))
        return (
            200,
            json.dumps(
                {
                    "ok": True,
                    "revision": 1,
                    "source_kind": "source_rows",
                    "source_key": "speed_lark",
                    "source_batch_id": "batch-1",
                    "rows_imported": 1,
                    "rows_skipped": 0,
                    "source_meta": {
                        "source_key": "speed_lark",
                        "updated_at": 123.0,
                        "status": "success",
                        "detail": "imported 1 source rows",
                        "excel_path": "speed.xlsx",
                    },
                    "operation_id": "op-1",
                    "diagnostics_id": "diag-1",
                    "impacted": {
                        "operation": "import",
                        "entity_type": "source_rows",
                        "direct_tables": ["source_transactions", "source_versions"],
                        "read_models": ["split_rows"],
                        "compute_jobs": ["rebuild_split_rows"],
                        "cache_scopes": ["source"],
                    },
                    "queued_jobs": [],
                }
            ),
        )

    file_path = tmp_path / "speed.xlsx"
    file_path.write_bytes(b"raw-workbook-bytes")
    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )

    response = client.import_file(
        import_type="source_speed_lark",
        file_path=str(file_path),
        source_detail="speed.xlsx",
        client_import_id="source-import-1",
    )

    assert response["revision"] == 1
    assert response["source_batch_id"] == "batch-1"
    assert seen[0][0] == "POST"
    assert seen[0][1].endswith("/imports/files")
    import_body = (seen[0][3] or b"").decode("utf-8")
    assert 'name="import_type"' in import_body
    assert "source_speed_lark" in import_body
    assert "raw-workbook-bytes" in import_body
    assert seen[0][2]["Idempotency-Key"] == "source-import-1"
    assert seen[0][2]["X-CostFlow-Actor-Session-Id"]


def test_business_api_client_reads_source_revision() -> None:
    seen: dict[str, str] = {}

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen["method"] = method
        seen["url"] = url
        return (
            200,
            json.dumps(
                {
                    "ok": True,
                    "source_kind": "source_rows",
                    "source_key": "speed_lark",
                    "revision": 7,
                }
            ),
        )

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )

    assert client.source_revision(source_kind="source_rows", source_key="speed_lark") == 7
    assert seen["method"] == "GET"
    assert seen["url"].endswith("/source/revisions?source_kind=source_rows&source_key=speed_lark")


def test_business_api_client_lists_reads_and_cancels_jobs() -> None:
    seen: list[tuple[str, str, bytes | None]] = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen.append((method, url, body))
        if url.endswith(
            "/jobs?project_ids=project-1&status=queued&job_type=recalculate_project_rollups&source_key=speed_lark&source_batch_id=batch-1&limit=10&offset=5"
        ):
            return (
                200,
                json.dumps(
                    {
                        "ok": True,
                        "items": [
                            {
                                "job_id": "job-1",
                                "audit_id": "audit-1",
                                "operation_id": "op-1",
                                "diagnostics_id": "diag-1",
                                "job_type": "recalculate_project_rollups",
                                "status": "queued",
                                "cache_scopes": ["project_summary:project-1"],
                                "project_ids": ["project-1"],
                                "source_key": "speed_lark",
                                "source_batch_id": "batch-1",
                                "source_detail": "speed.xlsx",
                                "rows_imported": 1,
                                "rows_skipped": 0,
                                "created_at": "2026-07-06T00:00:00+00:00",
                            }
                        ],
                        "limit": 10,
                        "offset": 5,
                        "has_more": False,
                    }
                ),
            )
        if url.endswith("/jobs/run-once?max_jobs=12"):
            return (
                200,
                json.dumps(
                    {
                        "attempted": 1,
                        "completed": 1,
                        "failed": 0,
                        "items": [
                            {
                                "job_id": "job-1",
                                "job_type": "recalculate_project_rollups",
                                "status": "succeeded",
                                "output_revision": 8,
                            }
                        ],
                    }
                ),
            )
        return (
            200,
            json.dumps(
                {
                    "ok": True,
                    "job_id": "job-1",
                    "audit_id": "audit-1",
                    "operation_id": "op-1",
                    "diagnostics_id": "diag-1",
                    "job_type": "recalculate_project_rollups",
                    "status": "queued",
                    "cache_scopes": ["project_summary:project-1"],
                    "project_ids": ["project-1"],
                    "source_key": "speed_lark",
                    "source_batch_id": "batch-1",
                    "source_detail": "speed.xlsx",
                    "rows_imported": 1,
                    "rows_skipped": 0,
                    "created_at": "2026-07-06T00:00:00+00:00",
                }
            ),
        )

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )

    listed = client.list_jobs(
        project_ids=("project-1",),
        status="queued",
        job_type="recalculate_project_rollups",
        source_key="speed_lark",
        source_batch_id="batch-1",
        limit=10,
        offset=5,
    )
    fetched = client.read_job("job-1")
    cancelled = client.cancel_job("job-1")
    run = client.run_jobs_once(max_jobs=12)

    assert listed["items"][0]["job_id"] == "job-1"
    assert listed["items"][0]["project_ids"] == ["project-1"]
    assert listed["items"][0]["source_batch_id"] == "batch-1"
    assert listed["items"][0]["rows_imported"] == 1
    assert fetched["audit_id"] == "audit-1"
    assert fetched["source_key"] == "speed_lark"
    assert fetched["source_detail"] == "speed.xlsx"
    assert cancelled["job_id"] == "job-1"
    assert run["items"][0]["output_revision"] == 8
    assert seen[0][0] == "GET"
    assert seen[0][1].endswith(
        "/jobs?project_ids=project-1&status=queued&job_type=recalculate_project_rollups&source_key=speed_lark&source_batch_id=batch-1&limit=10&offset=5"
    )
    assert seen[1][0] == "GET"
    assert seen[1][1].endswith("/jobs/job-1")
    assert seen[2][0] == "POST"
    assert seen[2][1].endswith("/jobs/job-1/cancel")
    assert seen[3][0] == "POST"
    assert seen[3][1].endswith("/jobs/run-once?max_jobs=12")
    assert seen[3][2] is None

    with pytest.raises(ValueError, match="between 1 and 200"):
        client.run_jobs_once(max_jobs=0)


def test_business_api_client_runs_only_an_exact_target_job_set() -> None:
    seen: list[tuple[str, str, bytes | None]] = []

    def transport(
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
    ):
        del headers
        seen.append((method, url, body))
        return (
            200,
            json.dumps(
                {
                    "attempted": 2,
                    "completed": 2,
                    "failed": 0,
                    "items": [],
                }
            ),
        )

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )

    client.run_jobs_once(
        max_jobs=2,
        target_job_ids=("job-a", "job-b"),
    )

    assert seen == [
        (
            "POST",
            (
                "https://example.test/business-api/jobs/run-once"
                "?max_jobs=2&job_ids=job-a&job_ids=job-b"
            ),
            None,
        )
    ]
    with pytest.raises(ValueError, match="unique, non-empty"):
        client.run_jobs_once(
            max_jobs=2,
            target_job_ids=("job-a", "job-a"),
        )
    with pytest.raises(ValueError, match="within max_jobs"):
        client.run_jobs_once(
            max_jobs=1,
            target_job_ids=("job-a", "job-b"),
        )


def test_business_api_client_uses_a_bounded_long_timeout_for_compute_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
    )
    seen: dict[str, object] = {}

    def request(method: str, path: str, **kwargs) -> dict[str, object]:
        seen.update({"method": method, "path": path, **kwargs})
        return {"items": []}

    monkeypatch.setattr(client, "_request", request)

    client.run_jobs_once(max_jobs=1, target_job_ids=("job-project",))

    assert seen["method"] == "POST"
    assert seen["path"] == "/jobs/run-once"
    assert seen["timeout_seconds"] == 300.0
    with pytest.raises(ValueError, match="timeout_seconds must be positive"):
        client.run_jobs_once(max_jobs=1, timeout_seconds=0)


def test_business_api_client_posts_and_reads_report_snapshots() -> None:
    seen: list[tuple[str, str, dict[str, str], bytes | None]] = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen.append((method, url, headers, body))
        if method == "POST":
            return (
                200,
                json.dumps(
                    {
                        "ok": True,
                        "report_id": "report-1",
                        "report_type": "dynamic",
                        "title": "Dynamic Report",
                        "snapshot_version": "report_snapshot:abc",
                        "generated_at": "2026-07-05 10:30",
                        "generated_by": "Tester",
                        "scope_type": "project",
                        "scope_key": "project-1",
                        "project_ids": ["project-1"],
                        "source_snapshot_versions": {"cost_snapshot:project-1:current": "snap-1"},
                        "payload": {"title": "Dynamic Report"},
                    }
                ),
            )
        return (
            200,
            json.dumps(
                {
                    "ok": True,
                    "report_id": "report-1",
                    "report_type": "dynamic",
                    "title": "Dynamic Report",
                    "snapshot_version": "report_snapshot:abc",
                    "generated_at": "2026-07-05 10:30",
                    "generated_by": "Tester",
                    "scope_type": "project",
                    "scope_key": "project-1",
                    "project_ids": ["project-1"],
                    "source_snapshot_versions": {"cost_snapshot:project-1:current": "snap-1"},
                    "payload": {"title": "Dynamic Report"},
                }
            ),
        )

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )

    created = client.generate_report_snapshot(
        {
            "report_type": "dynamic",
            "title": "Dynamic Report",
            "project_ids": ["project-1"],
            "payload": {"title": "Dynamic Report"},
        }
    )
    fetched = client.read_report_snapshot("report-1")

    assert created["report_id"] == "report-1"
    assert fetched["snapshot_version"] == "report_snapshot:abc"
    assert seen[0][0] == "POST"
    assert seen[0][1].endswith("/reports/generate-snapshot")
    report_body = json.loads((seen[0][3] or b"{}").decode("utf-8"))
    assert report_body["title"] == "Dynamic Report"
    assert report_body["actor_session_id"]
    assert report_body["client_snapshot_id"].startswith("report-snapshot-")
    assert report_body["idempotency_key"] == report_body["client_snapshot_id"]
    assert seen[0][2]["Idempotency-Key"] == report_body["client_snapshot_id"]
    assert seen[0][2]["X-CostFlow-Actor-Session-Id"] == report_body["actor_session_id"]
    assert seen[1][0] == "GET"
    assert seen[1][1].endswith("/reports/report-1")


def test_business_api_client_lists_report_snapshots() -> None:
    seen = {}

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen["method"] = method
        seen["url"] = url
        return (
            200,
            json.dumps(
                {
                    "ok": True,
                    "items": [
                        {
                            "report_id": "report-2",
                            "report_type": "post_eval",
                            "title": "Post Report",
                            "snapshot_version": "report_snapshot:def",
                            "generated_at": "2026-07-05 11:00",
                            "generated_by": "Tester",
                            "scope_type": "multi",
                            "scope_key": "project-1,project-2",
                            "project_ids": ["project-1", "project-2"],
                            "source_snapshot_versions": {
                                "cost_snapshot:project-1:current": "snap-1"
                            },
                        }
                    ],
                    "limit": 20,
                    "offset": 0,
                    "has_more": False,
                }
            ),
        )

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )
    response = client.list_report_snapshots(
        report_type="post_eval",
        project_ids=("project-1",),
        scope_type="multi",
        limit=20,
        offset=0,
    )

    assert response["items"][0]["report_id"] == "report-2"
    assert seen["method"] == "GET"
    assert "/reports?" in seen["url"]
    assert "report_type=post_eval" in seen["url"]
    assert "project_ids=project-1" in seen["url"]
    assert "scope_type=multi" in seen["url"]
    assert "limit=20" in seen["url"]


def test_business_api_client_requires_token_for_protected_endpoints() -> None:
    client = BusinessApiClient(base_url="https://example.test/business-api")

    with pytest.raises(BusinessApiAuthError):
        client.read_vendors()


def test_business_api_client_maps_version_and_unavailable_errors() -> None:
    def version_transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        return 426, json.dumps({"code": "client_version_unsupported", "message": "too old"})

    version_client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=version_transport,
    )
    with pytest.raises(BusinessApiClientVersionError):
        version_client.read_projects()

    def unavailable_transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        return 503, json.dumps(
            {
                "code": "password_changed_security_pending",
                "message": "account security finalization is pending",
                "diagnostics_id": "diag-password-1",
            }
        )

    unavailable_client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=unavailable_transport,
    )
    with pytest.raises(BusinessApiUnavailable) as raised:
        unavailable_client.read_projects()
    assert raised.value.code == "password_changed_security_pending"
    assert raised.value.diagnostics_id == "diag-password-1"


def test_business_api_client_reregisters_session_unknown_and_retries_once() -> None:
    tokens = ["token-before"]
    calls: list[str] = []
    registrations: list[str] = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        del method, url, body
        calls.append(headers["Authorization"])
        if len(calls) == 1:
            return 401, json.dumps({"code": "session_unknown", "message": "register"})
        return 200, json.dumps({"payload": []})

    def register() -> dict[str, object]:
        registrations.append("register")
        tokens[0] = "token-after"
        return {"active": True}

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: tokens[0],
        session_registrar=register,
        transport=transport,
    )

    assert client.read_projects()["payload"] == []
    assert registrations == ["register"]
    assert calls == ["Bearer token-before", "Bearer token-after"]


def test_business_api_client_does_not_retry_repeated_session_unknown() -> None:
    calls = []
    registrations = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        del method, url, headers, body
        calls.append("request")
        return 401, json.dumps({"detail": {"code": "session_unknown"}})

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token",
        session_registrar=lambda: registrations.append("register") or {"active": True},
        transport=transport,
    )

    with pytest.raises(BusinessApiAuthError):
        client.read_projects()

    assert registrations == ["register"]
    assert calls == ["request", "request"]


def test_cloud_business_api_builder_injects_active_session_reregistration() -> None:
    class _Cloud:
        token = "token-before"
        active_session_id = "session-before"
        registrations = 0

        def _access_token(self):
            return self.token

        def session_id(self):
            return self.active_session_id

        def ensure_active_session(self, *, force):
            assert force is True
            self.registrations += 1
            self.token = "token-after"
            self.active_session_id = "session-after"
            return {"active": True}

    cloud = _Cloud()
    calls = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        del method, url, body
        calls.append(
            (
                headers["Authorization"],
                headers["X-CostFlow-Actor-Session-Id"],
            )
        )
        if len(calls) == 1:
            return 401, '{"code":"session_unknown"}'
        return 200, '{"payload":[]}'

    client = build_business_api_client_from_cloud(None, cloud, transport=transport)

    assert client.read_projects()["payload"] == []
    assert cloud.registrations == 1
    assert calls == [
        ("Bearer token-before", "session-before"),
        ("Bearer token-after", "session-after"),
    ]


def test_conditional_read_reregisters_session_unknown_and_retries_once() -> None:
    tokens = ["token-before"]
    registrations = []
    calls = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        del method, url, body
        calls.append(headers["Authorization"])
        if len(calls) == 1:
            return 401, '{"detail":{"code":"session_unknown"}}'
        return 200, '{"payload":[]}', {"etag": '"projects:r2"'}

    def register():
        registrations.append("register")
        tokens[0] = "token-after"
        return {"active": True}

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: tokens[0],
        session_registrar=register,
        transport=transport,
    )

    result = client.read_model_conditional("/read-models/projects")

    assert result.envelope == {"payload": []}
    assert result.etag == '"projects:r2"'
    assert registrations == ["register"]
    assert calls == ["Bearer token-before", "Bearer token-after"]


def test_conditional_read_does_not_retry_repeated_session_unknown() -> None:
    registrations = []
    calls = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        del method, url, headers, body
        calls.append("request")
        return 401, '{"code":"session_unknown"}'

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token",
        session_registrar=lambda: registrations.append("register") or {"active": True},
        transport=transport,
    )

    with pytest.raises(BusinessApiAuthError):
        client.read_model_conditional("/read-models/projects")

    assert registrations == ["register"]
    assert calls == ["request", "request"]


def test_project_directory_review_methods_keep_the_original_authenticated_http_contract() -> None:
    from costflow import __version__

    origin = "00000000-0000-4000-8000-000000000001"
    run = "00000000-0000-4000-8000-000000000002"
    entries = [{"identity": {"source_id": "synthetic-project"},
                "adoption": {"entity_id": "existing-project", "revision": 3}}]
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            seen.append((self.command, self.path, dict(self.headers),
                         json.loads(raw) if raw else None))
            payload = {"pending_review": []}
            if self.path.endswith("/preview"):
                payload = {"status": "awaiting_confirmation", "run_id": run,
                           "preview_token": "synthetic-preview", "base_revision": 7}
            elif self.path.endswith("/confirm"):
                payload = {"status": "succeeded", "run_id": run}
            elif self.path.endswith("/cancel"):
                payload = {"status": "cancelled", "run_id": run}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def do_POST(self) -> None:
            self.do_GET()

        def log_message(self, _format, *_args) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        client = BusinessApiClient(
            base_url=base_url, token_provider=lambda: "synthetic-token",
            actor_session_id_provider=lambda: "synthetic-session",
            version_provider=lambda: __version__, diagnostics_enabled=False,
        )
        assert client.read_project_directory_reviews() == {"pending_review": []}
        preview = client.preview_project_directory_review(origin, request_id="request-1", entries=entries)
        assert preview == {"status": "awaiting_confirmation", "run_id": run,
                           "preview_token": "synthetic-preview", "base_revision": 7}
        assert client.confirm_project_directory_review(
            run, preview_token=preview["preview_token"], base_revision=preview["base_revision"],
        ) == {"status": "succeeded", "run_id": run}
        assert client.cancel_project_directory_review(
            run, request_id="request-1", base_revision=7,
        ) == {"status": "cancelled", "run_id": run}
        assert [(method, path, body) for method, path, _, body in seen] == [
            ("GET", "/api-sources/project-master/nightly", None),
            ("POST", f"/api-sources/project-master/nightly/reviews/{origin}/preview",
             {"request_id": "request-1", "entries": entries}),
            ("POST", f"/api-sources/project-master/nightly/reviews/{run}/confirm",
             {"preview_token": "synthetic-preview", "base_revision": 7}),
            ("POST", f"/imports/files/{run}/cancel",
             {"idempotency_key": "request-1", "base_revision": 7}),
        ]
        for _, _, headers, _ in seen:
            headers = {key.casefold(): value for key, value in headers.items()}
            assert headers["authorization"] == "Bearer synthetic-token"
            assert headers["x-costflow-actor-session-id"] == "synthetic-session"
            assert headers["x-costflow-client-version"] == __version__
            assert headers["x-costflow-operation-id"]

        unauthenticated = BusinessApiClient(base_url=base_url, diagnostics_enabled=False)
        for call in (
            unauthenticated.read_project_directory_reviews,
            lambda: unauthenticated.preview_project_directory_review(origin, request_id="request-1", entries=entries),
            lambda: unauthenticated.confirm_project_directory_review(run, preview_token="synthetic-preview", base_revision=7),
            lambda: unauthenticated.cancel_project_directory_review(run, request_id="request-1", base_revision=7),
        ):
            with pytest.raises(BusinessApiAuthError):
                call()
        assert len(seen) == 4
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
