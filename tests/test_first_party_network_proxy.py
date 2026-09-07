"""Real local TLS requests must use one direct first-party network policy."""

from __future__ import annotations

import ipaddress
import json
import ssl
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

pytestmark = pytest.mark.gate_b


@pytest.fixture
def local_tls_with_broken_proxy(tmp_path, monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    cert_path, key_path = tmp_path / "server.pem", tmp_path / "server.key"
    cert_path.write_text(cert_pem, encoding="ascii")
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    requests, connects = [], []

    class Target(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.do_GET()

        def do_GET(self):
            requests.append(self.path)
            body = json.dumps({"active": True, "ok": True}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    class BrokenProxy(BaseHTTPRequestHandler):
        def do_CONNECT(self):
            connects.append(self.path)
            self.send_error(503, "Local test proxy unavailable")

        def log_message(self, *_args):
            pass

    target = ThreadingHTTPServer(("127.0.0.1", 0), Target)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert_path, key_path)
    target.socket = server_context.wrap_socket(target.socket, server_side=True)
    proxy = ThreadingHTTPServer(("127.0.0.1", 0), BrokenProxy)
    threads = [
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        for server in (target, proxy)
    ]
    for thread in threads:
        thread.start()
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(key, f"http://127.0.0.1:{proxy.server_port}")
    for key in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(key, "")
    context = ssl.create_default_context(cadata=cert_pem)
    url = f"https://127.0.0.1:{target.server_port}"
    try:
        # The same hostname-valid TLS endpoint works directly and fails through
        # the environment proxy. Thus neither TLS nor the endpoint is the cause.
        with httpx.Client(verify=context, trust_env=False) as client:
            assert client.get(url + "/control").status_code == 200
        with httpx.Client(verify=context) as client, pytest.raises(httpx.ProxyError):
            client.get(url + "/proxy-control")
        requests.clear()
        connects.clear()
        yield SimpleNamespace(
            url=url, context=context, ca_pem=cert_pem, requests=requests, connects=connects
        )
    finally:
        for server in (target, proxy):
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(timeout=2)


@pytest.mark.parametrize("entry", ["heartbeat", "public_admin", "supabase_sdk"])
def test_cloud_session_transports_ignore_environment_proxy(
    local_tls_with_broken_proxy, tmp_path, monkeypatch, entry
):
    from costflow.db import open_db
    from costflow.services import cloud

    local = local_tls_with_broken_proxy
    monkeypatch.setattr(cloud, "_httpx_verify_value", lambda: local.context)
    db = open_db(str(tmp_path / "cloud.db"))
    client = cloud.CloudClient(db, admin_api_url=local.url)
    client.configure(local.url, "local-test-key")
    try:
        if entry == "heartbeat":
            response = client._admin_request(
                "POST", "/sessions/heartbeat", {}, access_token="local-test-token"
            )
        elif entry == "public_admin":
            response = client._admin_public_request("POST", "/account-requests", {})
        else:
            sdk = client._ensure_client()
            response = sdk.auth._http_client.get(local.url + "/sdk").json()
        assert response["ok"] is True
        assert len(local.requests) == 1
        assert local.connects == []
    finally:
        client._discard_supabase_client()
        db.close()


def test_business_login_uses_same_direct_tls_policy(local_tls_with_broken_proxy):
    from costflow.services.business_api_client import BusinessApiClient

    local = local_tls_with_broken_proxy
    client = BusinessApiClient(
        base_url=local.url, ca_cert=local.ca_pem, timeout=2, diagnostics_enabled=False
    )
    assert client.auth_login("local-user", "local-password")["ok"] is True
    assert local.requests == ["/auth/login"]
    assert local.connects == []
