from __future__ import annotations

import json

import pytest

from costflow.services.raw_file_import_client import (
    ImportCancelled,
    RawFileImportClient,
    RawFileImportWorker,
    RawImportFailed,
    RawImportRequest,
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


def test_raw_import_sends_chunked_body_and_required_headers(tmp_path) -> None:
    path = tmp_path / "upload.xlsx"
    path.write_bytes(b"abcdefghij")
    seen = {}

    def transport(method, url, headers, body_chunks, timeout):
        seen.update(method=method, url=url, headers=headers, chunks=list(body_chunks), timeout=timeout)
        return 200, json.dumps({"ok": True, "revision": 1}).encode()

    client = RawFileImportClient(base_url="https://api.test", token_provider=lambda: "token", transport=transport, chunk_bytes=3)
    progress = []
    response = client.upload(_request(str(path)), progress=lambda sent, total: progress.append((sent, total)))

    assert response["revision"] == 1
    assert seen["url"] == "https://api.test/imports/files"
    assert seen["chunks"] == [b"abc", b"def", b"ghi", b"j"]
    assert b"--" not in b"".join(seen["chunks"])
    assert "multipart" not in seen["headers"]["Content-Type"]
    assert seen["headers"]["Authorization"] == "Bearer token"
    assert seen["headers"]["Idempotency-Key"] == "idem-1"
    assert seen["headers"]["X-CostFlow-Project-Ids"] == "p1,p2"
    assert seen["timeout"] == 30.0
    assert progress[-1] == (10, 10)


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
        return (503, b"unavailable") if len(seen) == 1 else (200, b'{"ok":true}')

    client = RawFileImportClient(base_url="https://api.test", token_provider=lambda: "token", transport=transport, retries=1)
    assert client.upload(_request(str(path), "stable-key"))["ok"] is True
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
