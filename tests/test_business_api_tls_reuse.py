"""TLS initialization is bounded by the owning client, not background requests."""

from __future__ import annotations

import gc
import io
import socket
import ssl
import threading
import urllib.error
import urllib.request
import weakref
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from test_first_party_network_proxy import (
    local_tls_with_broken_proxy as local_tls_with_broken_proxy,
)

from costflow.services import business_api_client as api


class Cloud:
    _costflow_verified_business_api_url = "https://example.test"

    def __init__(self, token="test-token"):
        self.token = token

    def _access_token(self):
        return self.token

    def session_id(self):
        return "test-session"


@pytest.fixture
def observed_tls(monkeypatch):
    created, opened, closed = [], [], []

    def create_context(*args, **kwargs):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        created.append((context, kwargs))
        return context

    class Response:
        status = 200
        headers = {}

        def read(self):
            return b'{"ok": true}'

        def close(self):
            closed.append(self)

    def open_request(opener, request, timeout):
        context = next(h._context for h in opener.handlers if isinstance(h, urllib.request.HTTPSHandler))
        opened.append((context, request, opener))
        return Response()

    monkeypatch.setattr(ssl, "create_default_context", create_context)
    monkeypatch.setattr(ssl, "_create_default_https_context", create_context)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", open_request)
    return SimpleNamespace(created=created, opened=opened, closed=closed)


def request(client):
    return client._raw_request("GET", client._base_url + "/health", headers={}, body=None)


def test_repeated_https_requests_reuse_context_but_not_opener(observed_tls):
    client = api.BusinessApiClient(base_url="https://example.test")
    for _ in range(4):
        assert request(client).status == 200
    assert len(observed_tls.created) == 1
    assert len({id(opener) for _, _, opener in observed_tls.opened}) == 4
    assert len(observed_tls.closed) == 4
    context = observed_tls.created[0][0]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert all(h.proxies == {} for _, _, o in observed_tls.opened
               for h in o.handlers if isinstance(h, urllib.request.ProxyHandler))


def test_factory_refreshes_share_tls_only_with_same_cloud(observed_tls):
    cloud = Cloud()
    for token in ("one", "two", "three"):
        cloud.token = token
        client = api.build_business_api_client_from_cloud(None, cloud)
        client._diagnostics_enabled = False
        assert client.auth_me()["ok"] is True
    assert len(observed_tls.created) == 1
    assert [r.get_header("Authorization") for _, r, _ in observed_tls.opened] == [
        "Bearer one", "Bearer two", "Bearer three",
    ]
    request(api.build_business_api_client_from_cloud(None, Cloud()))
    request(api.BusinessApiClient(base_url="https://example.test"))
    assert len(observed_tls.created) == 3


def test_concurrent_factory_refreshes_initialize_once(observed_tls):
    cloud = Cloud()
    barrier = threading.Barrier(6)

    def read(_):
        client = api.build_business_api_client_from_cloud(None, cloud)
        barrier.wait(timeout=5)
        return request(client).status

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert list(pool.map(read, range(6))) == [200] * 6
    assert len(observed_tls.created) == 1
    assert len(observed_tls.closed) == 6


def test_changed_ca_and_verification_never_reuse_incompatible_context(observed_tls):
    cloud = Cloud()
    options = ({}, {"ca_cert": "CA A"}, {"ca_cert": "CA B"}, {}, {"verify_tls": False})
    contexts = []
    for settings in options:
        client = api.build_business_api_client_from_cloud(None, cloud, **settings)
        request(client)
        request(client)
        contexts.append(observed_tls.opened[-1][0])
    assert len({id(context) for context in contexts}) == 5
    assert len(observed_tls.created) == 4
    assert contexts[-1].check_hostname is False
    assert contexts[-1].verify_mode == ssl.CERT_NONE
    assert all(c.verify_mode == ssl.CERT_REQUIRED and c.check_hostname for c in contexts[:-1])


def test_changed_environment_trust_configuration_invalidates_context(monkeypatch, observed_tls):
    client = api.BusinessApiClient(base_url="https://example.test")
    request(client)
    monkeypatch.setenv("SSL_CERT_FILE", "new-trust.pem")
    request(client)
    request(client)
    monkeypatch.setenv("SSL_CERT_DIR", "new-trust-directory")
    request(client)
    # Do not keep a prior key-logging configuration after it is removed either.
    monkeypatch.setenv("SSLKEYLOGFILE", "test-only-keylog-path")
    request(client)
    monkeypatch.delenv("SSLKEYLOGFILE")
    request(client)
    assert len(observed_tls.created) == 5


def test_context_creation_failure_is_not_cached_or_replaced_by_old_trust(monkeypatch, observed_tls):
    cloud = Cloud()
    request(api.build_business_api_client_from_cloud(None, cloud))
    attempts = []

    def fail(**kwargs):
        attempts.append(kwargs)
        raise ssl.SSLError("bad CA")

    monkeypatch.setattr(ssl, "create_default_context", fail)
    client = api.build_business_api_client_from_cloud(None, cloud, ca_cert="invalid PEM")
    for _ in range(2):
        with pytest.raises(ssl.SSLError, match="bad CA"):
            request(client)
    assert len(attempts) == 2
    assert len(observed_tls.opened) == 1


def test_cloud_and_clients_are_not_retained_by_global_cache(observed_tls):
    cloud = Cloud()
    client = api.build_business_api_client_from_cloud(None, cloud)
    request(client)
    refs = weakref.ref(cloud), weakref.ref(client)
    del cloud, client
    gc.collect()
    assert all(ref() is None for ref in refs)


def test_injected_transport_never_initializes_or_shares_tls(observed_tls):
    cloud = Cloud()
    client = api.build_business_api_client_from_cloud(
        None, cloud, transport=lambda *_: (200, "{}"),
    )
    assert request(client).status == 200
    assert observed_tls.created == []
    assert not hasattr(cloud, "_costflow_business_api_tls_context_cache")


def test_explicit_ca_preserves_verification_even_when_verify_flag_is_false(observed_tls):
    client = api.BusinessApiClient(
        base_url="https://example.test", verify_tls=False, ca_cert="explicit CA",
    )
    request(client)
    request(client)
    assert len(observed_tls.created) == 1
    context, kwargs = observed_tls.created[0]
    assert kwargs == {"cadata": "explicit CA"}
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def test_real_cloud_owner_reuses_only_tls_across_auth_clear(tmp_path, observed_tls):
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "owner.db"))
    cloud = CloudClient(db)
    cloud._costflow_verified_business_api_url = "https://example.test"
    try:
        request(api.build_business_api_client_from_cloud(None, cloud))
        cloud.clear_live_session()
        client = api.build_business_api_client_from_cloud(None, cloud)
        request(client)
        with pytest.raises(api.BusinessApiAuthError, match="missing business api token"):
            client.auth_me()
        assert len(observed_tls.created) == 1
    finally:
        db.close()


def test_response_closes_on_http_error_with_reused_tls(monkeypatch, observed_tls):
    client = api.BusinessApiClient(base_url="https://example.test")
    request(client)
    body = io.BytesIO(b'{"error": "rejected"}')

    def reject(*_args, **_kwargs):
        raise urllib.error.HTTPError(client._base_url, 403, "Forbidden", {}, body)

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", reject)
    assert request(client).status == 403
    assert body.closed
    assert len(observed_tls.created) == 1


@pytest.mark.gate_b
def test_reused_context_preserves_real_tls_verification_and_direct_proxy_policy(
    local_tls_with_broken_proxy, monkeypatch,
):
    local = local_tls_with_broken_proxy
    cloud = Cloud()
    cloud._costflow_verified_business_api_url = local.url
    for _ in range(3):
        client = api.build_business_api_client_from_cloud(None, cloud, ca_cert=local.ca_pem)
        assert request(client).status == 200
    # Same owner, changed trust: never use the prior explicit test CA.
    with pytest.raises(api.BusinessApiUnavailable, match="CERTIFICATE_VERIFY_FAILED"):
        request(api.build_business_api_client_from_cloud(None, cloud))
    # Trusted certificate with an incorrect hostname must still be rejected.
    client = api.build_business_api_client_from_cloud(None, cloud, ca_cert=local.ca_pem)
    client._base_url = local.url.replace("127.0.0.1", "wrong-host.invalid")
    getaddrinfo = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *args, **kwargs: getaddrinfo(
        "127.0.0.1" if host == "wrong-host.invalid" else host, *args, **kwargs,
    ))
    with pytest.raises(api.BusinessApiUnavailable, match="CERTIFICATE_VERIFY_FAILED"):
        request(client)
    assert local.requests == ["/health"] * 3
    assert local.connects == []
