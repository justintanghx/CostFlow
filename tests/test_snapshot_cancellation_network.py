"""A snapshot worker owns cancellation of reads, never shared mutation intent."""
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

from costflow.services.cloud_runtime import (
    CloudRuntimeError,
    HttpCloudRuntime,
    HttpxCloudRuntimeAdapter,
    SessionReady,
)
from costflow.workers.cloud_runtime_worker import CloudSnapshotWorker


@pytest.mark.parametrize('phase', ['headers', 'body', 'error_body', 'flow_chunk'])
def test_snapshot_cancel_interrupts_network_but_preserves_other_reader_and_write(qapp, phase):
    entered, release = threading.Event(), threading.Event()
    mutations, refreshes = [], []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *_args):
            pass

        def do_POST(self):
            mutations.append(self.headers.get('Idempotency-Key'))
            self.rfile.read(int(self.headers.get('Content-Length', 0)))
            self.send_response(200)
            self.send_header('Content-Length', '11')
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def do_GET(self):
            if self.path == '/other':
                self.send_response(200)
                self.send_header('Content-Length', '11')
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
                return
            if phase == 'headers':
                entered.set()
                release.wait(5)
            try:
                self.send_response(401 if phase == 'error_body' else 200)
                self.send_header('Connection', 'close')
                if phase == 'flow_chunk':
                    self.send_header('X-CostFlow-Flow-Bundle', 'flow_bundle.v1')
                    self.send_header('Content-Encoding', 'gzip')
                    self.send_header('Content-Type', 'application/x-costflow-flow-bundle+ndjson')
                else:
                    self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(b'\x1f\x8b' if phase == 'flow_chunk' else b'{')
                self.wfile.flush()
                entered.set()
                release.wait(5)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    adapter = HttpxCloudRuntimeAdapter(base_url=f'http://127.0.0.1:{server.server_port}',
        token_provider=lambda: 'synthetic', token_refresher=lambda old: refreshes.append(old) or 'new',
        session_id_provider=lambda: 'session', session_registrar=lambda: SessionReady('user', 'session', True))
    runtime = HttpCloudRuntime(adapter)
    state = SimpleNamespace(load=lambda *_a, **_kw: adapter._request('GET', '/blocked',
        _stream_flow_bundle=phase == 'flow_chunk'))
    worker = CloudSnapshotWorker(state=state, runtime=runtime,
        scope=SimpleNamespace(view_key='flow'), generation=1)
    emitted = []
    worker.failed.connect(lambda *_a: emitted.append('failed'))
    worker.loaded.connect(lambda *_a: emitted.append('loaded'))
    try:
        worker.start()
        assert entered.wait(3)
        time.sleep(.05)
        worker.cancel()
        stopped = worker.wait(1000)
        with runtime.snapshot_read_cycle(threading.Event()):
            assert adapter._request('GET', '/other') == {'ok': True}
        # Even a cancelled read context must not cancel or reclassify a mutation.
        cancelled = threading.Event()
        cancelled.set()
        with runtime.snapshot_read_cycle(cancelled):
            assert adapter._request('POST', '/mutation', json_body={}, idempotency_key='same-intent') == {'ok': True}
        qapp.processEvents()
        assert mutations == ['same-intent'] and not refreshes and not emitted
    finally:
        release.set()
        worker.cancel()
        cleaned = worker.wait(6000)
        adapter.close()
        server.shutdown()
        server.server_close()
        thread.join(2)
        assert cleaned and not thread.is_alive()
    assert stopped, 'snapshot cancellation waited for network progress'


def test_snapshot_cancel_at_401_does_not_refresh_or_retry():
    stop = threading.Event()
    calls, refreshed, clients = [], [], []

    async def handler(request):
        calls.append(request)
        stop.set()
        return httpx.Response(401, json={'code': 'token_expired'})

    def factory():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        clients.append(client)
        return client

    adapter = HttpxCloudRuntimeAdapter(base_url='https://synthetic.invalid',
        token_provider=lambda: 'old', token_refresher=lambda old: refreshed.append(old) or 'new',
        session_id_provider=lambda: 'session', session_registrar=lambda: SessionReady('user', 'session', True),
        snapshot_client_factory=factory)
    try:
        with adapter.snapshot_read_cycle(stop), pytest.raises(CloudRuntimeError, match='cancelled'):
            adapter._request('GET', '/snapshot')
        assert len(calls) == 1 and not refreshed
        assert all(client.is_closed for client in clients)
    finally:
        adapter.close()


def test_snapshot_cycle_reuses_client_and_restores_nested_and_exited_context():
    clients = []
    stop, nested = threading.Event(), threading.Event()

    attempts = []

    def handle(request):
        if request.url.path == '/snapshot':
            attempts.append(1)
            if len(attempts) == 1:
                return httpx.Response(409, json={'code': 'runtime_transfer_pending'})
        return httpx.Response(200, json={'ok': True})

    def factory():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        clients.append(client)
        return client

    def synchronous(_request):
        pytest.fail('explicit async read factory must handle this request')

    adapter = HttpxCloudRuntimeAdapter(base_url='https://synthetic.invalid', token_provider=lambda: 'token',
        session_id_provider=lambda: 'session', session_registrar=lambda: SessionReady('user', 'session', True),
        client=httpx.Client(transport=httpx.MockTransport(synchronous)), snapshot_client_factory=factory)
    try:
        with adapter.snapshot_read_cycle(stop):
            assert adapter._request('GET', '/one')['ok']
            assert adapter._request('GET', '/two')['ok']
            assert len(clients) == 1 and not clients[0].is_closed
            with adapter.snapshot_read_cycle(nested):
                nested.set()
                with pytest.raises(CloudRuntimeError, match='cancelled'):
                    adapter._request('GET', '/cancelled')
            assert clients[1].is_closed and not clients[0].is_closed
            assert adapter._request('GET', '/restored')['ok']
        assert all(c.is_closed for c in clients)
        scope = SimpleNamespace(account_id='user', project_id='project', view_key='cost_code')
        assert adapter._request_published_snapshot(scope, '/snapshot', params={}) == {'ok': True}
        assert len(attempts) == 2
        assert len(clients) == 4 and all(c.is_closed for c in clients)
    finally:
        adapter.close()


def test_cancelled_read_context_retains_unknown_write_and_recovers_same_intent(tmp_path):
    from costflow.services.edit_history_pending import PendingHistoryStore
    from costflow.services.pending_edit import pending_edit_request, submit_pending_edit
    from tests.test_atomic_mutation_worker import _commands
    from tests.test_cloud_runtime import _Protector

    calls, committed = [], {}

    def handle(request):
        key = request.headers['Idempotency-Key']
        calls.append((key, request.content))
        if key not in committed:
            committed[key] = {'ok': True, 'revision': '2'}
            raise httpx.ReadError('response lost after synthetic commit', request=request)
        return httpx.Response(200, json=committed[key])

    adapter = HttpxCloudRuntimeAdapter(base_url='https://synthetic.invalid', token_provider=lambda: 'token',
        session_id_provider=lambda: 'session', session_registrar=lambda: SessionReady('alice', 'session', True),
        client=httpx.Client(transport=httpx.MockTransport(handle)))
    store = PendingHistoryStore(tmp_path, protector=_Protector())
    identity = ('org', 'alice')
    request = pending_edit_request((_commands()[0],))
    runtime = SimpleNamespace(submit_mutation=lambda command, **_kw: adapter._request('POST', '/mutation',
        json_body=command.payload, idempotency_key=command.idempotency_key))
    stop = threading.Event()
    stop.set()
    try:
        with adapter.snapshot_read_cycle(stop), pytest.raises(CloudRuntimeError) as error:
            submit_pending_edit(runtime, request, store, identity)
        assert error.value.code == 'transport_unavailable' and error.value.status_code == 0
        assert len(calls) == 1 and store.read(identity) == request
        reopened = PendingHistoryStore(tmp_path, protector=_Protector())
        assert reopened.read(identity) == request
        with adapter.snapshot_read_cycle(stop):
            assert submit_pending_edit(runtime, reopened.read(identity), reopened, identity) == ({'ok': True, 'revision': '2'},)
        assert calls[0] == calls[1] and len(committed) == 1
        assert reopened.read(identity) is None
    finally:
        adapter.close()
