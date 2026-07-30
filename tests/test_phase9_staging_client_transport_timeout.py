from __future__ import annotations

import ast
import importlib.util
import inspect
import json
import select
import socket
import socketserver
import ssl
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from costflow.services.business_api_client import BusinessApiClient, BusinessApiUnavailable

ROOT = Path(__file__).resolve().parents[1]

# Test-only localhost CA/key pair: it has no external trust or production use.
_CERTIFICATE = """-----BEGIN CERTIFICATE-----
MIIC3zCCAcegAwIBAgIUSB2i4xTLceHCJJqJB38U5yCqUUowDQYJKoZIhvcNAQEL
BQAwFDESMBAGA1UEAwwJbG9jYWxob3N0MB4XDTIwMDEwMTAwMDAwMFoXDTQwMDEw
MTAwMDAwMFowFDESMBAGA1UEAwwJbG9jYWxob3N0MIIBIjANBgkqhkiG9w0BAQEF
AAOCAQ8AMIIBCgKCAQEAsYui8wdVf04aXuPlP1HTisebCxTaIIgKW7QMkeGUCFLd
KVNbTVutLis0GbelpSg0yuStR0JsSg2urikEOjlefYRvEh3tu8u9/+INnLkSeCAC
zj3U0ZgNA1m5KLbAx0tnKC41TfC+bfrJHgQJg1vNJL9CYBeX0/ixImITZO34420d
Wp9U3bAHbkctW+ryvDbLyAJ+pcqD+MQCjYGO7mNE9CD33KxjtrCvR2alLz/VRIVI
INIFtWm6co4yldXNPfqedsrnScYlUnsrZhAnNtrYp+UQnQYTfoieG6egIKRBlOZJ
uC1mo5UVXehAvgaAABaZrv1M4sR8QtbaB/VzHv0IaQIDAQABoykwJzAUBgNVHREE
DTALgglsb2NhbGhvc3QwDwYDVR0TAQH/BAUwAwEB/zANBgkqhkiG9w0BAQsFAAOC
AQEAaF5SM4wG5iEjN0e1J/zz4QBfw7YPpURJ8HVB8GUjQ2Jh+dxik24DPtsjHWuw
wzhi1z9EjFpxi6M1i1bdpLEZxMT1/uz1oBWL/gZLhk4aIwyDyORxFI+xDvsPLLEL
AKlU8rRQmWJnMQMBny1H1BG5KAWF4+hcmMhB5lfFx8L/cecly6sRmb6XqcvLnHfQ
ipzjfo30x5MmZgwmimW19SRFyJwD/pvso+2PjQbR+kPQLWGUxYgB46CJS/ul3WfA
nCmGIubA41JFaf8OClTTHstLGtcfmPUbeMMFxuv1FtG2zdxDIC61bkT+Jifts/0n
ZeiC7iGN3Tiv5Onow0/tGe3n6Q==
-----END CERTIFICATE-----
"""

_PRIVATE_KEY = """-----BEGIN RSA PRIVATE KEY-----
MIIEogIBAAKCAQEAsYui8wdVf04aXuPlP1HTisebCxTaIIgKW7QMkeGUCFLdKVNb
TVutLis0GbelpSg0yuStR0JsSg2urikEOjlefYRvEh3tu8u9/+INnLkSeCACzj3U
0ZgNA1m5KLbAx0tnKC41TfC+bfrJHgQJg1vNJL9CYBeX0/ixImITZO34420dWp9U
3bAHbkctW+ryvDbLyAJ+pcqD+MQCjYGO7mNE9CD33KxjtrCvR2alLz/VRIVIINIF
tWm6co4yldXNPfqedsrnScYlUnsrZhAnNtrYp+UQnQYTfoieG6egIKRBlOZJuC1m
o5UVXehAvgaAABaZrv1M4sR8QtbaB/VzHv0IaQIDAQABAoIBAA8ZBblO5VlXBe0N
yh/RUIDbqnaNxmK/zsmvjOYW3aS7jy0Fdp0kb5yedea99CsQOTULrySBJH5DnZgX
ytE8salQyrUqsF2o3LZWvbuXDVgDuNla7q8IFAs15QXuTIRmCBaln0jKcRcfHV0d
EMYH13EJhpZvSyzuV/nJh0as6d5E88rARbMyzYe8rZU64jV2sZJ/5dkH+HDFwSo6
zhcOtzsQtLLAJ6autrdtJfiauObpchU61OXaKnpcafTLqy9pxqjfR/ydtN8+AhHx
nBdbLDvWWqz8ua/lqD+ByvBJ4dHvlEnO+bGbvC90/EzRtA3hOd1aARr9XmCWMAjS
hO/WMoECgYEA4UETw2XqAfoOAEwGSfp/7AABiTB0218edqXdFItwxWNb/Zwb7SHl
Duc5jgG5tRfX0WdpTUGHDijwSUH7xm5980nUnaeIr+fevrd7UBfHGZoRKWTBj7FF
5A2zdTd68ah33L4bIj9uuwyP9IGmH+UaKyrwIef5oxfULz4C0hUihfkCgYEAyceA
P1AnXyRJGd168Nwhw9fr/wQoQJ0Jdawz93nVCk0zawDncnRZFxz6c3lgwbOTMFHT
7cCv5hizQcpKkfI3WSaIpTwAS7WJqxxh8R9i9VmAvGRY+KI/u/nshZWRB7iNMT4X
ETzmpj2hcE3sfDy8aLOOFq0joBJoqXTNqW2qcfECgYB5EfpmZuu8/kLyQ+qJbru9
BE/PBh15H4oHKaVHep81aO8zw+l6rmIofX2A50qCnHsikVuW66aEpNpp9a42/IJz
9nXx+u9L5OvjREliRjV8fEPHJOGosxamufqAAT7yjqNGIWQCJ2gD33+sYtcAg6pq
E10YTE/wKkmgzsrDUhrJOQKBgGn+9fzMY1JUYl5G/X0ndklF1QAKtAZ1N/HruwTG
qEYYFemg+PQj8GT24Q3l9hDq/2gDpDuh3AUYdpoZ5SBTyAV5+5ApO9KJk78iUsTy
gu51zO2qHR7HRIm/mSL3Vc9jgDAc+MsiXdt4RqUTGiaNVT//CqYY370Hzpkt9ZeK
N15RAoGAZEr0yoFsjd7zX4QuAW0vIYALh81qOvBxCeVOAUbpjv+Joq0qQR1OSmtN
d2J7MR1AG12lJjDUiqYeWo3VQGOp6l2qfSlZs1Oo42fnSBrq3C7vrgopyoCy9INH
4hUNMVXqd6f/zA4U6JVrqUca+89XgQ0M6SKm1gV5pKbbbw7dJXc=
-----END RSA PRIVATE KEY-----
"""


@pytest.mark.parametrize(
    "relative_path",
    (
        "costflow/services/request_deadline.py",
        "scripts/phase9_staging_client_performance.py",
    ),
)
def test_deadline_transport_modules_parse_as_python311(relative_path):
    path = ROOT / relative_path
    ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 11))


def test_live_http_request_uses_stably_bound_deadline_exception():
    path = ROOT / "scripts" / "phase9_staging_client_performance.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    module_imports = [
        node
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module == "costflow.services.request_deadline"
    ]
    live_http = next(
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "_LiveHttp"
    )
    request = next(
        node
        for node in live_http.body
        if isinstance(node, ast.FunctionDef) and node.name == "request"
    )

    assert len(module_imports) == 1
    assert {alias.name for alias in module_imports[0].names} == {
        "RequestDeadlineExceeded",
        "run_with_deadline",
    }
    assert not any(
        isinstance(node, ast.ImportFrom) and node.module == "costflow.services.request_deadline"
        for node in ast.walk(request)
    )


def test_live_measure_uses_the_no_recompute_call_contract():
    path = ROOT / "scripts" / "phase9_staging_client_performance.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    live_measure = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_live_measure"
    )
    calls = [
        node
        for node in ast.walk(live_measure)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_assert_no_full_recompute"
    ]

    assert calls
    assert all("full_job_types" in {keyword.arg for keyword in call.keywords} for call in calls)
    assert all("full_types" not in {keyword.arg for keyword in call.keywords} for call in calls)


def _module():
    path = ROOT / "scripts" / "phase9_staging_client_performance.py"
    spec = importlib.util.spec_from_file_location("phase9_staging_client_performance", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stage_evidence_is_immediately_persisted_and_secret_free(tmp_path):
    mod = _module()
    path = tmp_path / "sampler.stages.jsonl"
    stages = mod._StageEvidence(path)

    stages.mark("client_constructed")
    stages.mark("jobs_start")

    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [row["stage"] for row in rows] == ["client_constructed", "jobs_start"]
    assert all(set(row) == {"stage", "monotonic_ms"} for row in rows)
    assert rows[0]["monotonic_ms"] <= rows[1]["monotonic_ms"]


class _ThreadingServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


class _TlsServer(_ThreadingServer):
    ssl_context: ssl.SSLContext

    def get_request(self):
        sock, address = super().get_request()
        return self.ssl_context.wrap_socket(sock, server_side=True), address


class _DripResponse(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        request = b""
        while b"\r\n\r\n" not in request:
            request += self.request.recv(4096)
        body = getattr(self.server, "response_body", b'{"items":[]}')
        self.request.sendall(
            b"HTTP/1.1 200 OK\r\n"
            + f"Content-Length: {len(body)}\r\n".encode()
            + b"Content-Type: application/json\r\nConnection: close\r\n\r\n"
        )
        for byte in body:
            try:
                self.request.sendall(bytes((byte,)))
            except OSError:
                return
            time.sleep(self.server.delay_seconds)


class _ConnectProxy(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        request = b""
        while b"\r\n\r\n" not in request:
            request += self.request.recv(4096)
        assert request.startswith(b"CONNECT localhost:")
        upstream = socket.create_connection(self.server.origin_address, timeout=1.0)
        try:
            self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            peers = {self.request: upstream, upstream: self.request}
            readable_sockets = list(peers)
            while readable_sockets:
                readable, _, _ = select.select(readable_sockets, [], [], 1.0)
                if not readable:
                    continue
                for source in readable:
                    destination = peers[source]
                    try:
                        data = source.recv(65536)
                    except OSError:
                        data = b""
                    if data:
                        try:
                            destination.sendall(data)
                        except OSError:
                            data = b""
                    if data:
                        continue
                    readable_sockets.remove(source)
                    try:
                        destination.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
        finally:
            upstream.close()


class _SilentTlsTunnel(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        request = b""
        while b"\r\n\r\n" not in request:
            request += self.request.recv(4096)
        assert request.startswith(b"CONNECT localhost:")
        self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        time.sleep(0.8)


@contextmanager
def _connect_tls_drip_server(
    tmp_path: Path,
    *,
    delay_seconds: float = 0.08,
    response_body: bytes = b'{"items":[]}',
):
    cert_path = tmp_path / "localhost-cert.pem"
    key_path = tmp_path / "localhost-key.pem"
    cert_path.write_text(_CERTIFICATE, encoding="ascii")
    key_path.write_text(_PRIVATE_KEY, encoding="ascii")

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    origin = _TlsServer(("127.0.0.1", 0), _DripResponse)
    origin.ssl_context = context
    origin.delay_seconds = delay_seconds
    origin.response_body = response_body
    proxy = _ThreadingServer(("127.0.0.1", 0), _ConnectProxy)
    proxy.origin_address = origin.server_address
    threads = [
        threading.Thread(target=server.serve_forever, daemon=True) for server in (origin, proxy)
    ]
    for thread in threads:
        thread.start()
    try:
        yield cert_path, origin.server_address[1], proxy.server_address[1]
    finally:
        for server in (proxy, origin):
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(timeout=1.0)


@contextmanager
def _silent_tls_tunnel():
    proxy = _ThreadingServer(("127.0.0.1", 0), _SilentTlsTunnel)
    thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    thread.start()
    try:
        yield proxy.server_address[1]
    finally:
        proxy.shutdown()
        proxy.server_close()
        thread.join(timeout=1.0)


def test_httpx_operation_timeout_covers_a_stalled_tls_handshake():
    with _silent_tls_tunnel() as proxy_port:
        with httpx.Client(
            proxy=f"http://127.0.0.1:{proxy_port}",
            verify=False,
            trust_env=False,
            timeout=0.2,
        ) as client:
            started = time.perf_counter()
            with pytest.raises(httpx.ConnectTimeout):
                client.get("https://localhost:443/business-api/jobs?limit=200")
            elapsed = time.perf_counter() - started
            assert elapsed < 0.7


def test_connect_tls_complete_response_and_close_finish_promptly(tmp_path, monkeypatch):
    mod = _module()
    real_client = httpx.Client
    real_run_with_deadline = mod.run_with_deadline
    requested_deadlines = []

    def contention_tolerant_deadline(
        operation,
        *,
        timeout_seconds,
        label,
        cancel=None,
    ):
        requested_deadlines.append(timeout_seconds)
        return real_run_with_deadline(
            operation,
            timeout_seconds=0.6,
            label=label,
            cancel=cancel,
        )

    monkeypatch.setattr(mod, "run_with_deadline", contention_tolerant_deadline)

    with _connect_tls_drip_server(tmp_path, delay_seconds=0.0) as (
        cert_path,
        origin_port,
        proxy_port,
    ):

        def client_factory(**kwargs):
            context = ssl.create_default_context(cafile=str(cert_path))
            return real_client(**{**kwargs, "verify": context})

        monkeypatch.setattr(httpx, "Client", client_factory)
        live = mod._LiveHttp(
            business_url=f"https://localhost:{origin_port}/business-api",
            admin_url=f"https://localhost:{origin_port}/admin-api",
            session=mod._Session(
                label="A",
                token="token",
                session_id="session",
                account_id="account",
                org_id="org",
                project_id="project",
            ),
            proxy=f"http://127.0.0.1:{proxy_port}",
            timeout_seconds=0.2,
        )
        started = time.perf_counter()
        try:
            assert live.jobs() == []
            elapsed = time.perf_counter() - started
            assert elapsed < 0.7
        finally:
            live.close()
    assert requested_deadlines
    assert all(deadline == 0.2 for deadline in requested_deadlines)


def test_jobs_request_has_total_deadline_across_connect_tls_and_drip_response(
    tmp_path, monkeypatch
):
    mod = _module()
    real_client = httpx.Client

    with _connect_tls_drip_server(tmp_path) as (cert_path, origin_port, proxy_port):

        def client_factory(**kwargs):
            assert kwargs["verify"] is True
            assert kwargs["proxy"] == f"http://127.0.0.1:{proxy_port}"
            context = ssl.create_default_context(cafile=str(cert_path))
            return real_client(**{**kwargs, "verify": context})

        monkeypatch.setattr(httpx, "Client", client_factory)
        live = mod._LiveHttp(
            business_url=f"https://localhost:{origin_port}/business-api",
            admin_url=f"https://localhost:{origin_port}/admin-api",
            session=mod._Session(
                label="A",
                token="token",
                session_id="session",
                account_id="account",
                org_id="org",
                project_id="project",
            ),
            proxy=f"http://127.0.0.1:{proxy_port}",
            timeout_seconds=0.2,
        )
        started = time.perf_counter()
        try:
            with pytest.raises(mod.SamplingError, match=r"timed out.*0\.20"):
                live.jobs()
            elapsed = time.perf_counter() - started
            assert elapsed < 0.7
        finally:
            live.close()


def test_authentication_has_total_deadline_across_connect_tls_and_drip_response(
    tmp_path, monkeypatch
):
    mod = _module()
    real_client = httpx.Client
    login_body = json.dumps(
        {
            "access_token": "fresh-token",
            "user_id": "account",
            "org_id": "org",
            "project_ids": ["project"],
            "padding": "x" * 100,
        }
    ).encode("utf-8")

    with _connect_tls_drip_server(
        tmp_path,
        delay_seconds=0.01,
        response_body=login_body,
    ) as (cert_path, origin_port, proxy_port):

        def client_factory(**kwargs):
            context = ssl.create_default_context(cafile=str(cert_path))
            return real_client(**{**kwargs, "verify": context})

        monkeypatch.setattr(httpx, "Client", client_factory)
        live = mod._LiveHttp(
            business_url=f"https://localhost:{origin_port}/business-api",
            admin_url=f"https://localhost:{origin_port}/admin-api",
            session=mod._Session(
                label="A",
                token="token",
                session_id="session",
                account_id="account",
                org_id="org",
                project_id="project",
            ),
            proxy=f"http://127.0.0.1:{proxy_port}",
            timeout_seconds=0.05,
        )
        live.heartbeat = lambda: ({"active": True}, 0.0)
        started = time.perf_counter()
        try:
            with pytest.raises(mod.SamplingError, match=r"timed out.*0\.05"):
                live.authenticate_and_register(
                    mod._LoginCredentials(username="user", password="password")
                )
            assert time.perf_counter() - started < 0.4
        finally:
            live.close()


def test_sse_wait_and_blocking_cancel_have_a_total_deadline():
    mod = _module()
    release = threading.Event()

    class Stream:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        @staticmethod
        def iter_lines():
            while True:
                time.sleep(0.01)
                yield ": keepalive"

    class Client:
        @staticmethod
        def stream(*_args, **_kwargs):
            return Stream()

        @staticmethod
        def close():
            release.wait(5.0)

    live = object.__new__(mod._LiveHttp)
    live.business_url = "https://example.test/business-api"
    live.client = Client()
    live.session = mod._Session(
        label="A",
        token="token",
        session_id="session",
        account_id="account",
        org_id="org",
        project_id="project",
    )
    live.timeout_seconds = 0.05
    live._deadline_expired = threading.Event()
    started = time.perf_counter()
    try:
        with pytest.raises(mod.SamplingError, match=r"timed out.*0\.05"):
            live.wait_for_event(
                scope_key="org:project",
                after_event_id=1,
                ready=threading.Event(),
                timeout_seconds=0.05,
                expected={
                    "operation": "update_field",
                    "entity_type": "flow_transaction",
                    "entity_id": "row-1",
                    "client_mutation_id": "mutation-1",
                },
            )
        assert time.perf_counter() - started < 0.3
        assert live._deadline_expired.is_set()
    finally:
        release.set()


def test_live_client_close_and_executor_shutdown_never_join_blocked_work():
    mod = _module()
    release = threading.Event()

    class Client:
        @staticmethod
        def close():
            release.wait(5.0)

    live = object.__new__(mod._LiveHttp)
    live.client = Client()
    live.timeout_seconds = 0.05
    live._deadline_expired = threading.Event()
    started = time.perf_counter()
    try:
        live.close()
        assert time.perf_counter() - started < 0.3
        assert live._deadline_expired.is_set()
    finally:
        release.set()

    executor_release = threading.Event()
    executor = ThreadPoolExecutor(max_workers=1)
    executor.submit(executor_release.wait)
    started = time.perf_counter()
    try:
        mod._shutdown_executor(executor)
        assert time.perf_counter() - started < 0.3
    finally:
        executor_release.set()


def test_desktop_harness_close_confirms_only_its_automation_exit(monkeypatch):
    mod = _module()
    from costflow.views import close_confirmation

    observed = []

    class Window:
        @staticmethod
        def close():
            observed.append(close_confirmation.confirm_application_close(None))

        @staticmethod
        def deleteLater():
            observed.append("deleted")

    class App:
        @staticmethod
        def processEvents():
            return None

    class Temporary:
        @staticmethod
        def cleanup():
            observed.append("cleaned")

    def would_block(*_args, **_kwargs):
        raise AssertionError("the live harness must not open a native modal confirmation")

    monkeypatch.setattr(close_confirmation, "confirm_application_close", would_block)
    harness = object.__new__(mod._DesktopHarness)
    harness.window = Window()
    harness.app = App()
    harness._temporary = Temporary()

    harness.close()

    assert observed == [True, "deleted"]
    assert close_confirmation.confirm_application_close is would_block


def test_live_measure_delegates_the_persisted_desktop_close_boundary():
    mod = _module()
    live_source = inspect.getsource(mod._live_measure)
    teardown_source = inspect.getsource(mod._teardown_live_measure)

    assert "_teardown_live_measure(" in live_source
    start = teardown_source.index('stages.mark("desktop_close_start")')
    close = teardown_source.index("desktop.close()", start)
    end = teardown_source.index('stages.mark("desktop_close_end")')

    assert start < close < end


def test_desktop_jobs_request_has_total_deadline_across_connect_tls_and_drip_response(
    tmp_path, monkeypatch
):
    with _connect_tls_drip_server(tmp_path) as (_, origin_port, proxy_port):
        monkeypatch.setattr(
            urllib.request,
            "getproxies",
            lambda: {"https": f"http://127.0.0.1:{proxy_port}"},
        )
        monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _host: False)
        client = BusinessApiClient(
            base_url=f"https://localhost:{origin_port}/business-api",
            token_provider=lambda: "token",
            timeout=0.2,
            ca_cert=_CERTIFICATE,
            diagnostics_enabled=False,
        )
        started = time.perf_counter()
        with pytest.raises(BusinessApiUnavailable, match=r"timed out.*0\.20"):
            client.list_jobs(limit=200)
        elapsed = time.perf_counter() - started
        assert elapsed < 0.7
