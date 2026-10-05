"""Bounded read recovery through the real HTTP adapter, isolated from Qt."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from costflow.services.cloud_runtime import (
    CloudRuntimeError,
    HttpxCloudRuntimeAdapter,
    SessionReady,
)


def _adapter(client=None, **kwargs):
    return HttpxCloudRuntimeAdapter(
        base_url=kwargs.pop("base_url", "https://example.invalid"),
        token_provider=lambda: "test-token",
        session_id_provider=lambda: "test-session",
        session_registrar=lambda: SessionReady("acct", "test-session", True),
        client=client,
        **kwargs,
    )


# A 100ms real-socket deadline is a timing node, not an xdist-safe unit test.
# Keep that deadline and the adapter's single retry in the existing serial lane.
@pytest.mark.gate_b
def test_snapshot_get_recovers_from_one_real_read_timeout():
    calls = []
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            calls.append((self.path, self.headers.get("X-CostFlow-Expected-User-Id")))
            if len(calls) == 1:
                release.wait(2)
                return
            body = json.dumps({"ready": True}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    adapter = _adapter(base_url=f"http://127.0.0.1:{server.server_port}", timeout_seconds=0.1)
    try:
        result = adapter._request("GET", "/runtime/snapshots/manifest", params={"scope_key": "p1"}, expected_user_id="acct")
        assert result == {"ready": True}
        assert calls == [("/runtime/snapshots/manifest?scope_key=p1", "acct")] * 2
    finally:
        release.set()
        adapter.close()
        server.shutdown()
        server.server_close()
        thread.join(2)


@pytest.mark.parametrize("method,expected_calls", [("GET", 2), ("POST", 1)])
def test_transport_retry_is_bounded_and_never_repeats_writes(method, expected_calls):
    calls = []

    def fail(request):
        calls.append(request)
        raise httpx.ReadTimeout("temporary read timeout", request=request)

    with httpx.Client(transport=httpx.MockTransport(fail)) as client:
        adapter = _adapter(client)
        with pytest.raises(CloudRuntimeError) as caught:
            adapter._request(method, "/runtime/snapshots/manifest", expected_user_id="acct")
        assert caught.value.code == "transport_unavailable"
        assert len(calls) == expected_calls


def test_closed_transport_and_version_rejection_are_not_retried():
    calls = []

    def cancelled(request):
        calls.append(request)
        adapter.close()
        raise httpx.ReadTimeout("cancelled", request=request)

    with httpx.Client(transport=httpx.MockTransport(cancelled)) as client:
        adapter = _adapter(client)
        with pytest.raises(CloudRuntimeError):
            adapter._request("GET", "/runtime/snapshots/manifest")
        assert len(calls) == 1

    calls.clear()

    def rejected(request):
        calls.append(request)
        return httpx.Response(426, json={"code": "client_version_unsupported"})

    with httpx.Client(transport=httpx.MockTransport(rejected)) as client:
        adapter = _adapter(client)
        with pytest.raises(CloudRuntimeError) as caught:
            adapter._request("GET", "/runtime/snapshots/manifest")
        assert caught.value.code == "client_version_unsupported"
        assert len(calls) == 1
