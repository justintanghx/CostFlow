from __future__ import annotations

import json
import ssl

import pytest

from costflow.db import open_db
from costflow.services.raw_file_import_client import (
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


def test_raw_import_retries_with_same_idempotency_key(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"abcdef")
    seen = []

    def transport(_method, _url, headers, body_chunks, _timeout):
        seen.append((headers["Idempotency-Key"], b"".join(body_chunks)))
        return (503, b"unavailable") if len(seen) == 1 else (200, _preview_body())

    client = RawFileImportClient(
        base_url="https://api.test", token_provider=lambda: "token", transport=transport, retries=1
    )
    assert client.upload(_request(str(path), "stable-key"))["run_id"] == "run-1"
    assert seen == [("stable-key", b"abcdef"), ("stable-key", b"abcdef")]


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


def test_raw_import_reregisters_session_unknown_and_retries_once(tmp_path) -> None:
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

    assert client.upload(_request(str(path)))["run_id"] == "run-1"
    assert registrations == ["register"]
    assert calls == [
        ("Bearer token-before", b"xlsx"),
        ("Bearer token-after", b"xlsx"),
    ]


def test_raw_import_does_not_reregister_repeated_session_unknown(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    registrations = []
    calls = []

    def transport(_method, _url, _headers, body_chunks, _timeout):
        calls.append(b"".join(body_chunks))
        return 401, b'{"code":"session_unknown"}'

    client = RawFileImportClient(
        base_url="https://api.test",
        token_provider=lambda: "token",
        session_registrar=lambda: registrations.append("register") or {"active": True},
        transport=transport,
        retries=2,
    )

    with pytest.raises(RawImportFailed) as caught:
        client.upload(_request(str(path)))

    assert caught.value.code == "session_unknown"
    assert registrations == ["register"]
    assert calls == [b"xlsx", b"xlsx"]


def test_cloud_raw_import_builder_injects_active_session_reregistration(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"xlsx")
    db = open_db(str(tmp_path / "cloud.db"))

    class _Cloud:
        token = "token-before"
        registrations = 0

        def _access_token(self):
            return self.token

        def ensure_active_session(self, *, force):
            assert force is True
            self.registrations += 1
            self.token = "token-after"
            return {"active": True}

    cloud = _Cloud()
    calls = []

    def transport(_method, _url, headers, body_chunks, _timeout):
        calls.append((headers["Authorization"], b"".join(body_chunks)))
        if len(calls) == 1:
            return 401, b'{"code":"session_unknown"}'
        return 200, _preview_body()

    try:
        client = build_raw_file_import_client_from_cloud(
            db,
            cloud,
            transport=transport,
            retries=0,
        )
        assert client.upload(_request(str(path)))["run_id"] == "run-1"
    finally:
        db.close()

    assert cloud.registrations == 1
    assert calls == [
        ("Bearer token-before", b"xlsx"),
        ("Bearer token-after", b"xlsx"),
    ]
