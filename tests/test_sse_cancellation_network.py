"""Cancellation of actual HTTP listeners must not wait for heartbeat/read timeout."""
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from costflow.services.cloud_runtime import CloudScope, HttpxCloudRuntimeAdapter, SessionReady
from costflow.workers.cloud_runtime_worker import CloudChangeListenerWorker


@pytest.mark.parametrize('phase', ['headers', 'idle_body', 'partial_line', 'error_body'])
def test_cancel_listener_owns_transport_without_closing_other_requests(qapp, phase):
    entered, release = threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *_args):
            pass

        def do_GET(self):
            if self.path.startswith('/ping'):
                self.send_response(200)
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'ok')
                return
            entered.set()
            if phase == 'headers':
                release.wait(5)
            try:
                self.send_response(401 if phase == 'error_body' else 200)
                self.send_header('Content-Type', 'application/json' if phase == 'error_body' else 'text/event-stream')
                self.send_header('Connection', 'close')
                self.end_headers()
                if phase in {'idle_body', 'partial_line'}:
                    self.wfile.write(b'data: partial' if phase == 'partial_line' else b': admitted\n\n')
                    self.wfile.flush()
                release.wait(5)
                self.wfile.write(b'{}' if phase == 'error_body' else b': done\n\n')
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    url = f'http://127.0.0.1:{server.server_port}'
    adapter = HttpxCloudRuntimeAdapter(base_url=url, token_provider=lambda: 'synthetic',
        session_id_provider=lambda: 'synthetic', session_registrar=lambda: SessionReady('tester', 'synthetic', True))
    worker = CloudChangeListenerWorker(runtime=SimpleNamespace(subscribe_scope_changes=adapter.stream_scope_changes),
        scope=CloudScope('tester', 'local', '__org__', 'source_metadata'), generation=1, last_event_id=0)
    try:
        worker.start()
        assert entered.wait(3)
        if phase == 'idle_body':
            assert worker.admission_event.wait(3)
        time.sleep(.1)
        worker.cancel()
        stopped = worker.wait(1000)
        # Cancellation must not close the shared request client.
        assert adapter._client.get(url + '/ping').text == 'ok'
    finally:
        release.set()
        worker.cancel()
        cleaned = worker.wait(6000)
        adapter.close()
        server.shutdown()
        server.server_close()
        thread.join(2)
        assert cleaned and not thread.is_alive()
    assert stopped, 'subscription waited for network activity after cancellation'


@pytest.mark.parametrize('cancel_at_error', [False, True])
def test_async_sse_auth_retry_preserves_cursor_and_closes_owned_clients(cancel_at_error):
    import httpx

    stopped = threading.Event()
    clients, calls, refreshes = [], [], []

    async def handler(request):
        calls.append((request.headers['Authorization'], request.headers['Last-Event-ID']))
        if len(calls) == 1:
            if cancel_at_error:
                stopped.set()
            return httpx.Response(401, json={'code': 'token_expired'})
        return httpx.Response(200, text='id: 8\nevent: change\ndata: {"sequence":8,"revision":"r8","content_hash":"hash8","payload":{}}\n\n')

    def factory():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False)
        clients.append(client)
        return client

    def refresh(rejected):
        refreshes.append(rejected)
        return 'new'

    adapter = HttpxCloudRuntimeAdapter(base_url='http://synthetic', token_provider=lambda: 'old',
        token_refresher=refresh, session_id_provider=lambda: 'session',
        session_registrar=lambda: SessionReady('tester', 'session', True), sse_client_factory=factory)
    try:
        events = list(adapter.stream_scope_changes(CloudScope('tester', 'local', '__org__', 'source_metadata'),
                                                  last_event_id=7, stop_event=stopped))
        if cancel_at_error:
            assert not events and not refreshes and calls == [('Bearer old', '7')]
        else:
            assert [event.sequence for event in events] == [8]
            assert refreshes == ['old'] and calls == [('Bearer old', '7'), ('Bearer new', '7')]
        assert all(client.is_closed for client in clients)
    finally:
        adapter.close()


def test_cancel_during_tls_handshake(qapp):
    import socketserver

    entered, release = threading.Event(), threading.Event()

    class SilentTLS(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(3)
            header = b''
            while len(header) < 5:
                part = self.request.recv(5 - len(header))
                if not part:
                    return
                header += part
            assert header[0] == 22 and header[1] == 3  # TLS handshake record.
            entered.set()
            release.wait(5)

    server = socketserver.ThreadingTCPServer(('127.0.0.1', 0), SilentTLS)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    adapter = HttpxCloudRuntimeAdapter(base_url=f'https://127.0.0.1:{server.server_address[1]}',
        token_provider=lambda: 'synthetic', session_id_provider=lambda: 'synthetic',
        session_registrar=lambda: SessionReady('tester', 'synthetic', True))
    worker = CloudChangeListenerWorker(runtime=SimpleNamespace(subscribe_scope_changes=adapter.stream_scope_changes),
        scope=CloudScope('tester', 'local', '__org__', 'source_metadata'), generation=1, last_event_id=0)
    try:
        worker.start()
        assert entered.wait(3)
        worker.cancel()
        stopped = worker.wait(1000)
    finally:
        release.set()
        worker.cancel()
        cleaned = worker.wait(6000)
        adapter.close()
        server.shutdown()
        server.server_close()
        thread.join(2)
        assert cleaned and not thread.is_alive()
    assert stopped, 'TLS handshake ignored subscription cancellation'
