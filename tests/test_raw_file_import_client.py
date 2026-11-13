from __future__ import annotations

import json
import ssl

import pytest

from costflow.db import open_db
from costflow.services.raw_file_import_client import (
    HttpxRawImportTransport,
    ImportCancelled,
    RawFileImportClient,
    RawFileImportWorker,
    RawImportFailed,
    RawImportRequest,
    build_raw_file_import_client_from_cloud,
)


def _request(path: str, key: str = "idem-1") -> RawImportRequest:
    return RawImportRequest(
        import_type="source_speed_lark",
        file_path=path,
        org_id="org-1",
        actor_session_id="session-1",
        idempotency_key=key,
        project_ids=("p1", "p2"),
        base_revision=7,
        client_version="2.2.1",
    )


def _preview_body(*, run_id: str = "run-1", token: str = "preview-token") -> bytes:
    return json.dumps(
        {
            "run_id": run_id,
            "status": "awaiting_confirmation",
            "preview_token": token,
            "report": {"rows": 3},
        }
    ).encode()


def test_raw_contract_import_uses_first_party_route_not_inherited_proxy(monkeypatch, tmp_path):
    import httpx
    import httpx._client

    # Exercise HTTPX's real environment-proxy routing, but replace its socket
    # transports. No external or loopback server and no machine proxy changes.
    proxy_lookups = []
    captured = []
    verify = ssl.create_default_context()

    def environment_proxies():
        proxy_lookups.append(True)
        return {"all://": "http://synthetic-proxy.invalid:8080"}

    class NoNetworkTransport(httpx.BaseTransport):
        def __init__(self, *args, proxy=None, **kwargs):
            self.proxy = proxy
            assert kwargs["verify"] is verify

        def handle_request(self, request):
            if self.proxy is not None:
                raise httpx.ProxyError("synthetic inherited proxy is unavailable")
            captured.append((request.method, str(request.url), dict(request.headers), request.read()))
            return httpx.Response(200, content=_preview_body(), request=request)

    monkeypatch.setattr(httpx._client, "get_environment_proxies", environment_proxies)
    monkeypatch.setattr(httpx._client, "HTTPTransport", NoNetworkTransport)
    path = tmp_path / "synthetic-contract.csv"
    path.write_bytes(b"synthetic-contract-only")
    request = RawImportRequest(**{**_request(str(path)).__dict__, "import_type": "contract_ledger"})
    client = RawFileImportClient(
        base_url="https://api.test", token_provider=lambda: "synthetic-token",
        transport=HttpxRawImportTransport(verify=verify), chunk_bytes=3,
    )

    assert client.upload(request)["status"] == "awaiting_confirmation"
    assert proxy_lookups == []
    assert len(captured) == 1
    method, url, headers, body = captured[0]
    assert (method, url, body) == (
        "POST", "https://api.test/imports/files", b"synthetic-contract-only")
    assert headers["authorization"] == "Bearer synthetic-token"
    assert headers["idempotency-key"] == "idem-1"
    assert headers["x-costflow-actor-session-id"] == "session-1"
    assert headers["x-costflow-import-type"] == "contract_ledger"


def test_raw_import_sends_chunked_body_and_required_headers(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"abcdefghij")
    seen = {}

    def transport(method, url, headers, body_chunks, timeout):
        seen.update(
            method=method, url=url, headers=headers, chunks=list(body_chunks), timeout=timeout
        )
        return 200, _preview_body()

    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        transport=transport,
        chunk_bytes=3,
    )
    progress = []
    response = client.upload(
        _request(str(path)), progress=lambda sent, total: progress.append((sent, total))
    )

    assert response == {
        "run_id": "run-1",
        "status": "awaiting_confirmation",
        "preview_token": "preview-token",
        "report": {"rows": 3},
    }
    assert seen["url"] == "https://api.test/imports/files"
    assert seen["chunks"] == [b"abc", b"def", b"ghi", b"j"]
    assert b"--" not in b"".join(seen["chunks"])
    assert "multipart" not in seen["headers"]["Content-Type"]
    assert seen["headers"]["Authorization"] == "Bearer token"
    assert seen["headers"]["Idempotency-Key"] == "idem-1"
    assert seen["headers"]["X-CostFlow-Project-Ids"] == "p1,p2"
    assert seen["headers"]["X-CostFlow-Import-Mode"] == "incremental"
    assert seen["timeout"] == 30.0
    assert progress[-1] == (10, 10)


@pytest.mark.parametrize("filename", ["中标合同台账 100%+2026.xlsx", "café.xlsx", "literal%20+name.xlsx"])
def test_raw_import_filename_survives_httpx_and_server_headers(tmp_path, monkeypatch, filename):
    import httpx
    from starlette.requests import Request

    from business_api.secure_file_import_router import _import_request_from_headers
    from costflow.services.raw_file_import_client import HttpxRawImportTransport

    path = tmp_path / filename
    path.write_bytes(b"contract-upload")
    received = []

    def handle(request):
        metadata = _import_request_from_headers(Request({
            "type": "http", "headers": [(key.lower(), value) for key, value in request.headers.raw],
        }))
        received.append((metadata.filename, request.read()))
        return httpx.Response(200, content=_preview_body())

    original_client = httpx.Client

    def isolated_client(**kwargs):
        assert kwargs["trust_env"] is False
        return original_client(**kwargs, transport=httpx.MockTransport(handle))

    monkeypatch.setattr(httpx, "Client", isolated_client)
    client = RawFileImportClient(
        base_url="https://isolated.invalid", token_provider=lambda: "token",
        transport=HttpxRawImportTransport(),
    )
    request = RawImportRequest(**{**_request(str(path)).__dict__, "import_type": "contract_ledger"})

    assert client.upload(request)["status"] == "awaiting_confirmation"
    assert received == [(filename, b"contract-upload")]


def test_raw_import_sends_explicit_snapshot_mode(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"x")
    seen = {}

    def transport(_method, _url, headers, body_chunks, _timeout):
        list(body_chunks)
        seen.update(headers)
        return 200, _preview_body()

    client = RawFileImportClient(
        base_url="https://api.test", token_provider=lambda: "token", transport=transport
    )
    request = _request(str(path))
    request = RawImportRequest(**{**request.__dict__, "import_mode": "snapshot"})
    client.upload(request)

    assert seen["X-CostFlow-Import-Mode"] == "snapshot"


def test_raw_ramp_import_sends_complete_form_identity_contract(tmp_path) -> None:
    path = tmp_path / "ramp.csv"
    path.write_bytes(b"ramp")
    seen = {}

    def transport(_method, _url, headers, body_chunks, _timeout):
        list(body_chunks)
        seen.update(headers)
        return 200, _preview_body()

    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        transport=transport,
    )
    client.upload(
        RawImportRequest(
            import_type="source_ramp",
            file_path=str(path),
            org_id="org-1",
            actor_session_id="session-1",
            idempotency_key="ramp-import-1",
            base_revision=23,
            import_mode="snapshot",
            form_key="construction_ramp",
            snapshot_mode="complete_form",
            identity_version="ramp.identity.v2",
        )
    )

    assert seen["Idempotency-Key"] == "ramp-import-1"
    assert seen["X-CostFlow-Base-Revision"] == "23"
    assert seen["X-CostFlow-Import-Mode"] == "snapshot"
    assert seen["X-CostFlow-Form-Key"] == "construction_ramp"
    assert seen["X-CostFlow-Snapshot-Mode"] == "complete_form"
    assert seen["X-CostFlow-Identity-Version"] == "ramp.identity.v2"


@pytest.mark.parametrize(
    "overrides",
    [
        {"form_key": ""},
        {"form_key": "unknown"},
        {"snapshot_mode": "incremental"},
        {"identity_version": "ramp.identity.v1"},
        {"import_mode": "incremental"},
    ],
)
def test_raw_ramp_import_rejects_incomplete_identity_contract(
    tmp_path,
    overrides,
) -> None:
    path = tmp_path / "ramp.csv"
    path.write_bytes(b"ramp")
    request = {
        "import_type": "source_ramp",
        "file_path": str(path),
        "org_id": "org-1",
        "actor_session_id": "session-1",
        "idempotency_key": "ramp-import-1",
        "import_mode": "snapshot",
        "form_key": "other_ramp",
        "snapshot_mode": "complete_form",
        "identity_version": "ramp.identity.v2",
    }
    request.update(overrides)
    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        transport=lambda *_args: (_ for _ in ()).throw(
            AssertionError("invalid Ramp request must not reach transport")
        ),
    )

    with pytest.raises(ValueError, match="source_ramp"):
        client.upload(RawImportRequest(**request))


def test_non_ramp_request_rejects_ramp_only_contract_fields(tmp_path) -> None:
    path = tmp_path / "speed.xlsx"
    path.write_bytes(b"speed")
    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        transport=lambda *_args: (_ for _ in ()).throw(
            AssertionError("invalid non-Ramp request must not reach transport")
        ),
    )

    with pytest.raises(ValueError, match="Ramp-only"):
        client.upload(
            RawImportRequest(
                **{
                    **_request(str(path)).__dict__,
                    "form_key": "other_ramp",
                    "snapshot_mode": "complete_form",
                    "identity_version": "ramp.identity.v2",
                }
            )
        )


def test_raw_import_cancellation_stops_before_next_chunk(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"abcdef")
    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        transport=lambda _m, _u, _h, chunks, _t: (list(chunks), (200, b"{}"))[1],
        chunk_bytes=2,
    )
    worker = RawFileImportWorker(client, _request(str(path)))

    with pytest.raises(ImportCancelled):
        worker.run(progress=lambda sent, total: worker.cancel())


def test_cancel_interrupts_inflight_transport_wait(tmp_path) -> None:
    path = tmp_path / "source.csv"
    path.write_bytes(b"payload")

    class Transport:
        cancelled = False

        def __call__(self, *_args, **_kwargs):
            raise RuntimeError("socket closed")

        def cancel_active(self):
            self.cancelled = True

    transport = Transport()
    client = RawFileImportClient(
        base_url="https://api.example",
        token_provider=lambda: "token",
        transport=transport,
    )
    worker = RawFileImportWorker(client, _request(str(path)))
    worker.cancel()

    assert transport.cancelled is True
    with pytest.raises(ImportCancelled):
        worker.preview()


def test_reused_identity_resumes_without_second_preview_post(tmp_path) -> None:
    path = tmp_path / "source.csv"
    path.write_bytes(b"payload")
    paths = []

    def transport(_method, url, _headers, _body, _timeout):
        paths.append(url)
        return (
            200,
            b'{"run_id":"run-1","preview_token":"rotated","status":"awaiting_confirmation","report":{"rows":1}}',
        )

    client = RawFileImportClient(
        base_url="https://api.example",
        token_provider=lambda: "token",
        transport=transport,
    )
    worker = RawFileImportWorker(
        client,
        _request(str(path), "stable-preview"),
        resume_existing=True,
    )

    assert worker.preview()["preview_token"] == "rotated"
    assert paths == ["https://api.example/imports/files/resume"]


def test_resume_validating_is_retryable_and_never_reposts(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    paths = []

    def transport(_method, url, _headers, _body, _timeout):
        paths.append(url)
        return 200, b'{"run_id":"run-1","status":"validating"}'

    worker = RawFileImportWorker(
        RawFileImportClient(
            base_url="https://api.example",
            token_provider=lambda: "token",
            transport=transport,
        ),
        _request(str(path), "stable-preview"),
        resume_existing=True,
    )

    with pytest.raises(RawImportFailed) as caught:
        worker.preview()

    assert caught.value.code == "preview_validating"
    assert caught.value.retryable is True
    assert paths == ["https://api.example/imports/files/resume"]


def test_cancel_during_resume_cancels_same_identity(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    cancelled = []

    class Client:
        def resume(self, _request, **_kwargs):
            raise ImportCancelled("cancelled")

        def cancel_identity(self, request):
            cancelled.append(request.idempotency_key)
            return {"status": "cancelled"}

        def cancel_active(self):
            return None

    worker = RawFileImportWorker(
        Client(),
        _request(str(path), "stable-preview"),
        resume_existing=True,
    )

    with pytest.raises(ImportCancelled):
        worker.preview()

    assert cancelled == ["stable-preview"]


def test_raw_import_preview_never_reposts_after_transport_failure(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"abcdef")
    seen = []

    def transport(_method, _url, headers, body_chunks, _timeout):
        seen.append((headers["Idempotency-Key"], b"".join(body_chunks)))
        raise TimeoutError("preview connection dropped")

    client = RawFileImportClient(
        base_url="https://api.test", token_provider=lambda: "token", transport=transport, retries=1
    )
    with pytest.raises(RawImportFailed) as caught:
        client.upload(_request(str(path), "stable-key"))

    assert caught.value.code == "network_error"
    assert caught.value.retryable is True
    assert seen == [("stable-key", b"abcdef")]


def test_raw_import_error_never_returns_local_success(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"abcdef")
    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        transport=lambda _m, _u, _h, chunks, _t: (list(chunks), (400, b"bad import"))[1],
        retries=0,
    )

    with pytest.raises(RawImportFailed, match="HTTP 400"):
        client.upload(_request(str(path)))


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "awaiting_confirmation", "preview_token": "token"},
        {"run_id": "run-1", "status": "awaiting_confirmation"},
        {"run_id": "run-1", "status": "succeeded", "preview_token": "token"},
    ],
)
def test_upload_rejects_non_durable_preview_responses(tmp_path, payload) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        transport=lambda _m, _u, _h, _chunks, _t: (
            200,
            json.dumps(payload).encode(),
        ),
        retries=0,
    )

    with pytest.raises(RawImportFailed) as caught:
        client.upload(_request(str(path)))

    assert caught.value.status == 200
    assert caught.value.code == "invalid_preview"


def test_confirm_retries_stably_and_is_idempotent(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    seen: list[tuple[str, str, dict[str, str], bytes]] = []
    responses = [
        (503, b'{"code":"busy","message":"try again","retryable":true}'),
        (200, b'{"ok":true,"revision":8}'),
        (200, b'{"ok":true,"revision":8}'),
    ]

    def transport(method, url, headers, body_chunks, _timeout):
        seen.append((method, url, dict(headers), b"".join(body_chunks)))
        return responses.pop(0)

    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        transport=transport,
        retries=1,
    )
    request = _request(str(path), "stable-confirm")

    first = client.confirm(request, run_id="run / 1", preview_token="preview-token")
    replay = client.confirm(request, run_id="run / 1", preview_token="preview-token")

    assert first == replay == {"ok": True, "revision": 8}
    assert [item[0] for item in seen] == ["POST", "POST", "POST"]
    assert all(item[1].endswith("/imports/files/run%20%2F%201/confirm") for item in seen)
    first_headers = seen[0][2]
    retry_headers = seen[1][2]
    assert first_headers["Authorization"] == "Bearer token"
    assert first_headers["Idempotency-Key"] == "stable-confirm"
    assert first_headers["X-CostFlow-Actor-Session-Id"] == "session-1"
    assert first_headers["X-CostFlow-Org-Id"] == "org-1"
    assert first_headers["X-CostFlow-Base-Revision"] == "7"
    assert first_headers["X-CostFlow-Operation-Id"] == retry_headers["X-CostFlow-Operation-Id"]
    assert first_headers["X-CostFlow-Diagnostics-Id"] == retry_headers["X-CostFlow-Diagnostics-Id"]
    assert (
        seen[0][3]
        == seen[1][3]
        == json.dumps(
            {"preview_token": "preview-token", "base_revision": 7},
            separators=(",", ":"),
        ).encode()
    )


def test_confirm_uses_dedicated_timeout_without_changing_upload_or_cancel(
    tmp_path,
) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    seen: list[tuple[str, float]] = []

    def transport(_method, url, _headers, body_chunks, timeout):
        list(body_chunks)
        seen.append((url, timeout))
        if url.endswith("/imports/files"):
            return 200, _preview_body()
        if url.endswith("/confirm"):
            return 200, b'{"ok":true,"revision":8}'
        return 200, b'{"run_id":"run-1","status":"cancelled"}'

    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        transport=transport,
        timeout_seconds=30.0,
        confirm_timeout_seconds=300.0,
    )
    request = _request(str(path))

    client.upload(request)
    client.confirm(
        request,
        run_id="run-1",
        preview_token="preview-token",
    )
    client.cancel(request, run_id="run-1")

    assert [(url.rsplit("/", 1)[-1], timeout) for url, timeout in seen] == [
        ("files", 30.0),
        ("confirm", 300.0),
        ("cancel", 30.0),
    ]


def test_confirm_binds_explicit_ramp_resolutions_to_request_body(tmp_path) -> None:
    path = tmp_path / "ramp.csv"
    path.write_bytes(b"ramp")
    seen = []

    def transport(method, url, headers, body_chunks, _timeout):
        seen.append((method, url, dict(headers), b"".join(body_chunks)))
        return 200, b'{"ok":true,"revision":8}'

    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        transport=transport,
    )
    resolution = {
        "ambiguity_id": "a" * 64,
        "pairs": [{"existing_record_key": "old-1", "incoming_index": 3}],
        "as_new_incoming_indexes": [4],
        "retire_existing_record_keys": ["old-2"],
    }

    client.confirm(
        _request(str(path), "ramp-resolution"),
        run_id="run-ramp",
        preview_token="token-ramp",
        ramp_resolutions=[resolution],
    )

    assert json.loads(seen[0][3]) == {
        "preview_token": "token-ramp",
        "base_revision": 7,
        "ramp_resolutions": [resolution],
    }


def test_cancel_preview_is_authenticated_and_idempotent(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    seen = []

    def transport(method, url, headers, body_chunks, _timeout):
        seen.append((method, url, dict(headers), b"".join(body_chunks)))
        return 200, b'{"run_id":"run-1","status":"cancelled"}'

    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        transport=transport,
    )
    request = _request(str(path), "stable-cancel")

    first = client.cancel(request, run_id="run-1")
    replay = client.cancel(request, run_id="run-1")

    assert first == replay == {"run_id": "run-1", "status": "cancelled"}
    assert len(seen) == 2
    assert all(item[1].endswith("/imports/files/run-1/cancel") for item in seen)
    assert all(item[2]["Authorization"] == "Bearer token" for item in seen)
    assert all(item[2]["Idempotency-Key"] == "stable-cancel" for item in seen)
    assert all(item[2]["X-CostFlow-Actor-Session-Id"] == "session-1" for item in seen)
    assert all(item[2]["X-CostFlow-Org-Id"] == "org-1" for item in seen)
    assert all(item[2]["X-CostFlow-Base-Revision"] == "7" for item in seen)


@pytest.mark.parametrize(
    "status,code,message",
    [
        (403, "business_permission_denied", "project import denied"),
        (409, "revision_conflict", "base revision is stale"),
    ],
)
def test_confirm_surfaces_permission_and_stale_diagnostics(
    tmp_path, status: int, code: str, message: str
) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    calls = []
    payload = {
        "ok": False,
        "code": code,
        "message": message,
        "operation_id": "server-operation",
        "diagnostics_id": "server-diagnostics",
        "retryable": False,
    }

    def transport(_method, _url, _headers, _body, _timeout):
        calls.append(status)
        return status, json.dumps(payload).encode()

    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        transport=transport,
        retries=2,
    )

    with pytest.raises(RawImportFailed, match=message) as caught:
        client.confirm(_request(str(path)), run_id="run-1", preview_token="token")

    assert calls == [status]
    assert caught.value.status == status
    assert caught.value.code == code
    assert caught.value.operation_id == "server-operation"
    assert caught.value.diagnostics_id == "server-diagnostics"
    assert caught.value.retryable is False


def test_network_failure_surfaces_stable_local_diagnostics(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    seen_headers = []

    def transport(_method, _url, headers, _body, _timeout):
        seen_headers.append(dict(headers))
        raise TimeoutError("network offline")

    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        transport=transport,
        retries=1,
    )

    with pytest.raises(RawImportFailed, match="network offline") as caught:
        client.cancel(_request(str(path)), run_id="run-1")

    assert len(seen_headers) == 2
    assert caught.value.status == 0
    assert caught.value.code == "network_error"
    assert caught.value.retryable is True
    assert caught.value.operation_id
    assert caught.value.diagnostics_id
    assert {item["X-CostFlow-Operation-Id"] for item in seen_headers} == {caught.value.operation_id}
    assert {item["X-CostFlow-Diagnostics-Id"] for item in seen_headers} == {
        caught.value.diagnostics_id
    }


def test_worker_is_explicit_preview_then_confirm_or_cancel(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    paths: list[str] = []

    def transport(_method, url, _headers, body_chunks, _timeout):
        paths.append(url)
        list(body_chunks)
        if url.endswith("/imports/files"):
            return 200, _preview_body()
        if url.endswith("/confirm"):
            return 200, b'{"ok":true,"revision":8}'
        return 200, b'{"run_id":"run-1","status":"cancelled"}'

    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        transport=transport,
    )
    worker = RawFileImportWorker(client, _request(str(path)))

    preview = worker.preview()
    assert preview["run_id"] == "run-1"
    assert paths == ["https://api.test/imports/files"]
    path.unlink()
    assert worker.confirm() == {"ok": True, "revision": 8}
    assert paths[-1].endswith("/imports/files/run-1/confirm")

    path.write_bytes(b"xlsx")
    cancel_worker = RawFileImportWorker(client, _request(str(path), "cancel-key"))
    assert cancel_worker.run()["status"] == "awaiting_confirmation"
    assert cancel_worker.cancel_preview() == {"run_id": "run-1", "status": "cancelled"}
    assert paths[-1].endswith("/imports/files/run-1/cancel")


def test_worker_uses_replacement_token_for_second_ramp_confirmation(
    tmp_path,
) -> None:
    path = tmp_path / "ramp.csv"
    path.write_bytes(b"ramp")
    confirmation_bodies: list[dict] = []

    def transport(_method, url, _headers, body_chunks, _timeout):
        body = b"".join(body_chunks)
        if url.endswith("/imports/files"):
            return 200, _preview_body(token="token-1")
        confirmation_bodies.append(json.loads(body))
        if len(confirmation_bodies) == 1:
            return (
                200,
                _preview_body(token="token-2"),
            )
        return 200, b'{"status":"succeeded","revision":8}'

    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        transport=transport,
    )
    worker = RawFileImportWorker(
        client,
        _request(str(path), "two-step-ramp"),
    )
    resolution = {
        "ambiguity_id": "a" * 64,
        "pairs": [{"existing_record_key": "old", "incoming_index": 0}],
        "as_new_incoming_indexes": [],
        "retire_existing_record_keys": [],
    }

    worker.preview()
    assert worker.confirm(ramp_resolutions=[resolution])["preview_token"] == "token-2"
    assert worker.confirm() == {"status": "succeeded", "revision": 8}
    assert confirmation_bodies == [
        {
            "preview_token": "token-1",
            "base_revision": 7,
            "ramp_resolutions": [resolution],
        },
        {
            "preview_token": "token-2",
            "base_revision": 7,
        },
    ]


def test_cloud_import_builder_uses_public_hostname_verifying_tls(tmp_path) -> None:
    db = open_db(str(tmp_path / "cloud.db"))

    class _Cloud:
        @staticmethod
        def _access_token():
            return "token"

    try:
        client = build_raw_file_import_client_from_cloud(db, _Cloud())
        verify = client._transport._verify
        assert isinstance(verify, ssl.SSLContext)
        assert verify.check_hostname is True
        assert verify.verify_mode == ssl.CERT_REQUIRED
    finally:
        db.close()


def test_raw_import_preview_does_not_repost_after_session_unknown(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    tokens = ["token-before"]
    registrations = []
    calls = []

    def transport(_method, _url, headers, body_chunks, _timeout):
        calls.append((headers["Authorization"], b"".join(body_chunks)))
        if len(calls) == 1:
            return 401, b'{"detail":{"code":"session_unknown","message":"register"}}'
        return 200, _preview_body()

    def register():
        registrations.append("register")
        tokens[0] = "token-after"
        return {"active": True}

    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: tokens[0],
        session_registrar=register,
        transport=transport,
        retries=0,
    )

    with pytest.raises(RawImportFailed) as caught:
        client.upload(_request(str(path)))

    assert caught.value.code == "session_unknown"
    assert registrations == []
    assert calls == [("Bearer token-before", b"xlsx")]


@pytest.mark.parametrize("action", ["confirm", "cancel"])
def test_raw_import_session_reregistration_publishes_boundary_before_retry(
    tmp_path,
    action: str,
) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    tokens = ["token-before"]
    events = []
    auth_failures = []
    registered = {
        "active": True,
        "session_id": "session-1",
        "user_id": "user-1",
        "org_id": "org-1",
        "project_ids": ["p1", "p2"],
    }

    def transport(_method, url, headers, body_chunks, _timeout):
        events.append(("transport", headers["Authorization"], b"".join(body_chunks)))
        if len([event for event in events if event[0] == "transport"]) == 1:
            return 401, b'{"detail":{"code":"session_unknown","message":"register"}}'
        if url.endswith("/confirm"):
            return 200, b'{"ok":true,"revision":8}'
        if url.endswith("/cancel"):
            return 200, b'{"run_id":"run-1","status":"cancelled"}'
        return 200, _preview_body()

    def register():
        events.append(("register",))
        tokens[0] = "token-after"
        return registered

    def publish_boundary(ready):
        events.append(("boundary", ready))

    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: tokens[0],
        session_registrar=register,
        session_boundary_callback=publish_boundary,
        auth_failure_callback=auth_failures.append,
        transport=transport,
        retries=0,
    )
    request = _request(str(path))

    if action == "confirm":
        expected_body = json.dumps(
            {"preview_token": "preview-token", "base_revision": 7},
            separators=(",", ":"),
        ).encode()
        assert client.confirm(
            request,
            run_id="run-1",
            preview_token="preview-token",
        ) == {"ok": True, "revision": 8}
    else:
        expected_body = json.dumps(
            {"base_revision": 7, "idempotency_key": "idem-1"},
            separators=(",", ":"),
        ).encode()
        assert client.cancel(request, run_id="run-1") == {
            "run_id": "run-1",
            "status": "cancelled",
        }

    assert events == [
        ("transport", "Bearer token-before", expected_body),
        ("register",),
        ("boundary", registered),
        ("transport", "Bearer token-after", expected_body),
    ]
    assert auth_failures == []


def test_raw_import_session_boundary_failure_stops_before_retry(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    calls = []
    auth_failures = []

    def transport(_method, _url, _headers, body_chunks, _timeout):
        calls.append(b"".join(body_chunks))
        return 401, b'{"code":"session_unknown"}'

    def reject_boundary(_ready):
        raise RuntimeError("Qt boundary unavailable")

    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        session_registrar=lambda: {"active": True},
        session_boundary_callback=reject_boundary,
        auth_failure_callback=auth_failures.append,
        transport=transport,
        retries=0,
    )

    with pytest.raises(RawImportFailed) as caught:
        client.confirm(
            _request(str(path)),
            run_id="run-1",
            preview_token="preview-token",
        )

    assert caught.value.code == "session_boundary_unavailable"
    assert calls == [
        json.dumps(
            {"preview_token": "preview-token", "base_revision": 7},
            separators=(",", ":"),
        ).encode()
    ]
    assert auth_failures == [caught.value]


def test_raw_import_final_auth_failure_publishes_auth_failure(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    auth_failures = []
    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        auth_failure_callback=auth_failures.append,
        transport=lambda _method, _url, _headers, body_chunks, _timeout: (
            list(body_chunks),
            (401, b'{"code":"authentication_failed","message":"sign in again"}'),
        )[1],
        retries=0,
    )

    with pytest.raises(RawImportFailed) as caught:
        client.upload(_request(str(path)))

    assert caught.value.code == "authentication_failed"
    assert auth_failures == [caught.value]


def test_raw_import_preview_does_not_reregister_session_unknown(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    registrations = []
    boundaries = []
    auth_failures = []
    calls = []

    def transport(_method, _url, _headers, body_chunks, _timeout):
        calls.append(b"".join(body_chunks))
        return 401, b'{"code":"session_unknown"}'

    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        session_registrar=lambda: registrations.append("register") or {"active": True},
        session_boundary_callback=boundaries.append,
        auth_failure_callback=auth_failures.append,
        transport=transport,
        retries=2,
    )

    with pytest.raises(RawImportFailed) as caught:
        client.upload(_request(str(path)))

    assert caught.value.code == "session_unknown"
    assert registrations == []
    assert boundaries == []
    assert auth_failures == [caught.value]
    assert calls == [b"xlsx"]


def test_cloud_raw_import_builder_injects_active_session_reregistration(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    db = open_db(str(tmp_path / "cloud.db"))

    class _Cloud:
        def __init__(self):
            self.token = "token-before"
            self.registrations = 0
            self.boundaries = []
            self.auth_failures = []
            self._costflow_business_api_session_boundary_callback = self.boundaries.append
            self._costflow_business_api_auth_failure_callback = self.auth_failures.append

        def _access_token(self):
            return self.token

        def ensure_active_session(self, *, force):
            assert force is True
            self.registrations += 1
            self.token = "token-after"
            return {"active": True, "session_id": "session-1", "user_id": "user-1"}

    cloud = _Cloud()
    calls = []

    def transport(_method, _url, headers, body_chunks, _timeout):
        calls.append((headers["Authorization"], b"".join(body_chunks)))
        if len(calls) == 1:
            return 401, b'{"code":"session_unknown"}'
        return 200, b'{"ok":true,"revision":8}'

    try:
        client = build_raw_file_import_client_from_cloud(
            db,
            cloud,
            transport=transport,
            retries=0,
        )
        assert client.confirm(
            _request(str(path)),
            run_id="run-1",
            preview_token="preview-token",
        ) == {"ok": True, "revision": 8}
    finally:
        db.close()

    assert cloud.registrations == 1
    expected_body = json.dumps(
        {"preview_token": "preview-token", "base_revision": 7},
        separators=(",", ":"),
    ).encode()
    assert calls == [
        ("Bearer token-before", expected_body),
        ("Bearer token-after", expected_body),
    ]
    assert cloud.boundaries == [{"active": True, "session_id": "session-1", "user_id": "user-1"}]
    assert cloud.auth_failures == []


def test_cloud_raw_import_builder_inherits_auth_failure_callback(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    db = open_db(str(tmp_path / "cloud.db"))

    class _Cloud:
        def __init__(self):
            self.auth_failures = []
            self._costflow_business_api_session_boundary_callback = lambda _ready: None
            self._costflow_business_api_auth_failure_callback = self.auth_failures.append

        @staticmethod
        def _access_token():
            return "token"

        @staticmethod
        def ensure_active_session(*, force):
            raise AssertionError(f"unexpected session registration: {force}")

    cloud = _Cloud()
    try:
        client = build_raw_file_import_client_from_cloud(
            db,
            cloud,
            transport=lambda _method, _url, _headers, body_chunks, _timeout: (
                list(body_chunks),
                (401, b'{"code":"authentication_failed"}'),
            )[1],
            retries=0,
        )
        with pytest.raises(RawImportFailed) as caught:
            client.upload(_request(str(path)))
    finally:
        db.close()

    assert cloud.auth_failures == [caught.value]


def _contract_recovery_preview():
    return {
        "run_id": "synthetic-recovery-run", "status": "recovery_confirmation_required",
        "preview_token": "synthetic-recovery-token", "report": {"rows": 3},
        "recovery": {"kind": "expired_contract_apply", "persisted_status": "applying",
                     "requires_confirmation": True},
    }


def test_contract_recovery_requires_explicit_confirm_without_upload():
    calls = []
    preview = _contract_recovery_preview()

    def transport(method, url, headers, chunks, timeout):
        calls.append((url, b"".join(chunks)))
        return 200, json.dumps(preview if url.endswith("/resume") else {
            "run_id": preview["run_id"], "status": "succeeded"}).encode()

    request = RawImportRequest(**{**_request("missing-original-file").__dict__,
                                  "import_type": "contract_ledger"})
    client = RawFileImportClient(base_url="https://api.test", token_provider=lambda: "synthetic",
                                 transport=transport)
    worker = RawFileImportWorker(client, request, resume_existing=True)
    assert worker.preview() == preview
    assert calls == [("https://api.test/imports/files/resume", b"{}")]
    assert worker.confirm()["status"] == "succeeded"
    assert len(calls) == 2
    assert calls[1][0].endswith("/synthetic-recovery-run/confirm")
    assert json.loads(calls[1][1])["preview_token"] == preview["preview_token"]


@pytest.mark.parametrize("change", [
    {"status": "applying"}, {"report": None}, {"run_id": 12},
    {"preview_token": ""}, {"recovery": {}},
    {"recovery": {"kind": "expired_contract_apply", "persisted_status": "applying",
                  "requires_confirmation": 1}},
    {"recovery": {"kind": "expired_contract_apply", "persisted_status": "validating",
                  "requires_confirmation": True}},
])
def test_contract_recovery_rejects_malformed_preview(change):
    preview = {**_contract_recovery_preview(), **change}
    client = RawFileImportClient(base_url="https://api.test", token_provider=lambda: "synthetic",
        transport=lambda *args: (200, json.dumps(preview).encode()))
    request = RawImportRequest(**{**_request("missing").__dict__, "import_type": "contract_ledger"})
    with pytest.raises(RawImportFailed, match="durable confirmation") as error:
        client.resume(request)
    assert error.value.code == "invalid_preview"


def test_contract_recovery_is_not_accepted_for_other_imports_or_upload(tmp_path):
    client = RawFileImportClient(base_url="https://api.test", token_provider=lambda: "synthetic",
        transport=lambda *args: (200, json.dumps(_contract_recovery_preview()).encode()))
    with pytest.raises(RawImportFailed):
        client.resume(_request("missing"))
    path = tmp_path / "contract.csv"
    path.write_bytes(b"synthetic")
    request = RawImportRequest(**{**_request(str(path)).__dict__, "import_type": "contract_ledger"})
    with pytest.raises(RawImportFailed):
        client.upload(request)


def test_contract_recovery_dismiss_is_local_and_preserves_pending_identity():
    from costflow.services.business_api_source_imports import BusinessApiSourceImportLifecycle
    calls = []
    def transport(method, url, headers, chunks, timeout):
        calls.append((url, headers["Idempotency-Key"]))
        return 200, json.dumps(_contract_recovery_preview()).encode()
    request = RawImportRequest(**{**_request("missing").__dict__, "import_type": "contract_ledger"})
    client = RawFileImportClient(base_url="https://api.test", token_provider=lambda: "synthetic", transport=transport)
    worker = RawFileImportWorker(client, request, resume_existing=True)
    worker.preview()
    lifecycle = object.__new__(BusinessApiSourceImportLifecycle)
    lifecycle._worker = worker
    lifecycle._finish_capture = lambda *args: pytest.fail("must not cancel capture")
    lifecycle._clear_pending_identity = lambda: pytest.fail("must retain pending identity")
    assert lifecycle.cancel_preview() == {"run_id": "synthetic-recovery-run",
        "status": "recovery_deferred", "persisted_status": "applying"}
    assert len(calls) == 1
    worker.preview()
    assert calls == [("https://api.test/imports/files/resume", "idem-1")] * 2
