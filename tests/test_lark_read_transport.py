import asyncio
import json
from types import SimpleNamespace
from urllib.parse import quote

import httpx
import pytest

from costflow.integrations.lark_read_transport import (
    APP_ID,
    MAX_RESPONSE_BYTES,
    LarkReadError,
    LarkReadTransport,
)

PDF = b"%PDF-1.7\nsample"


def attachment(**updates):
    extra = quote(json.dumps({"bitablePerm": {"tableId": "table1", "rev": 5}}))
    result = {"file_token": "file1", "size": len(PDF), "type": "application/pdf",
              "url": "https://open.larksuite.com/open-apis/drive/v1/medias/file1/download?extra=" + extra}
    result.update(updates)
    return result


def download(metadata=None, *, status=200, body=PDF, headers=None):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status, content=body, headers=headers or {"content-type": "application/pdf"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            transport = LarkReadTransport(SimpleNamespace(settings=SimpleNamespace(app_id=APP_ID), client=client))
            transport._token = "test-token"
            result = await transport.download_bitable_attachment(
                attachment() if metadata is None else metadata, table_id="table1")
            return result

    return run, calls


def test_exact_source_attachment_download():
    run, calls = download()
    assert asyncio.run(run()) == PDF
    assert len(calls) == 1
    assert calls[0].url.host == "open.larksuite.com"
    assert calls[0].url.path == "/open-apis/drive/v1/medias/file1/download"
    assert json.loads(calls[0].url.params["extra"])["bitablePerm"]["tableId"] == "table1"


@pytest.mark.parametrize("changes", [
    {"size": MAX_RESPONSE_BYTES + 1}, {"size": 0}, {"size": True},
    {"file_token": "../escape"}, {"file_token": ""}, {"url": {}},
])
def test_invalid_metadata_stops_before_network(changes):
    run, calls = download(attachment(**changes))
    with pytest.raises(LarkReadError, match="lark_attachment_metadata_invalid"):
        asyncio.run(run())
    assert not calls


@pytest.mark.parametrize("url", [
    "https://evil.example/file", "http://open.larksuite.com/file",
    attachment()["url"].replace("/file1/", "/file2/"),
    attachment()["url"].replace("open.larksuite.com", "open.larksuite.com.evil.example"),
    attachment()["url"] + "#fragment", attachment()["url"] + "&extra=%7B%7D",
    attachment()["url"] + "&unknown=1",
    attachment()["url"].replace("table1", "table2"),
    attachment()["url"].split("?", 1)[0] + "?extra=null",
    attachment()["url"].split("?", 1)[0] + "?extra=%5B%5D",
    attachment()["url"].split("?", 1)[0] + "?extra=%7B%22bitablePerm%22%3A%5B%5D%7D",
])
def test_invalid_url_binding_stops_before_network(url):
    run, calls = download(attachment(url=url))
    with pytest.raises(LarkReadError, match="lark_attachment_binding_invalid"):
        asyncio.run(run())
    assert not calls


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirect_is_never_followed_even_when_client_defaults_to_follow(status):
    run, calls = download(status=status, headers={"location": "https://evil.example/token"})
    with pytest.raises(LarkReadError, match="lark_read_http_rejected"):
        asyncio.run(run())
    assert len(calls) == 1


@pytest.mark.parametrize("body,mime", [
    (b'{"code": 99991672, "message": "secret-provider-error"}', "application/json"),
    (b'{"code": 0, "data": {}}', "application/octet-stream"),
    (b"<html>login required</html>", "text/html"),
    (b"<!DOCTYPE html>", "application/octet-stream"),
    (b"<html>login required</html>", "application/octet-stream"),
    (b"<HTML>login required</HTML>", "application/octet-stream"),
    (b"<!doctype html>", "application/octet-stream"),
])
def test_error_payload_is_not_an_attachment(body, mime):
    run, calls = download(body=body, headers={"content-type": mime})
    with pytest.raises(LarkReadError, match="^lark_attachment_document_unavailable$"):
        asyncio.run(run())
    assert len(calls) == 1


def test_forbidden_stops_without_retry_or_error_body_exposure():
    run, calls = download(status=403, body=b"secret")
    with pytest.raises(LarkReadError, match="^lark_read_document_or_scope_forbidden$"):
        asyncio.run(run())
    assert len(calls) == 1


def test_size_drift_is_rejected():
    run, calls = download(body=PDF + b"x")
    with pytest.raises(LarkReadError, match="lark_attachment_size_mismatch"):
        asyncio.run(run())
    assert len(calls) == 1


def test_response_size_is_bounded_even_when_metadata_is_small(monkeypatch):
    monkeypatch.setattr("costflow.integrations.lark_read_transport.MAX_RESPONSE_BYTES", len(PDF))
    run, calls = download(body=PDF + b"x")
    with pytest.raises(LarkReadError, match="lark_read_response_byte_bound"):
        asyncio.run(run())
    assert len(calls) == 1


@pytest.mark.parametrize("kind", ["export", "json"])
def test_existing_export_bytes_and_json_reads_are_compatible(kind):
    response_payload = b'{"code": 0, "data": {"items": []}}'
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, content=response_payload, headers={"content-type": "application/json"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            transport = LarkReadTransport(SimpleNamespace(settings=SimpleNamespace(app_id=APP_ID), client=client))
            transport._token = "test-token"
            if kind == "export":
                assert await transport.download_export("exportFile") == response_payload
            else:
                assert await transport.request("GET", "/open-apis/bitable/v1/apps/base/tables") == json.loads(response_payload)

    asyncio.run(run())
    assert len(calls) == 1
    if kind == "export":
        assert calls[0].url.path == "/open-apis/drive/v1/export_tasks/file/exportFile/download"
