"""Explicit Linux loopback TLS rehearsal, outside default test_*.py discovery.

Actual transport only; no gateway, auth service, PG or worker proof.

Requires existing openssl and locked Python dependencies. Ephemeral fixture
certificates are trusted by individual test clients only, never globally.
"""

import hashlib
import json
import os
import selectors
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import httpx
import psutil
import pytest

from scripts.phase9_synthetic_api_rehearsal import (
    stop_owned_process,
    verify_owned_process,
)

pytestmark = pytest.mark.skipif(
    sys.platform != "linux",
    reason="Linux-only resource/pass_fds fixture; no Windows TLS acceptance claimed",
)

ROOT = Path(__file__).resolve().parents[1]
CHILD = """
import os, resource, socket, ssl, sys
sys.path.insert(0, os.environ['COSTFLOW_SYNTHETIC_SOURCE'])
resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
from business_api.app import create_app
from business_api.auth import AuthError
from business_api.config import Settings
import uvicorn
class RejectAuth:
    async def user_from_bearer(self, token):
        raise AuthError('synthetic transport fixture rejects all tokens')
app = create_app(Settings(supabase_url='', supabase_anon_key='',
    business_db_dsn='', business_read_db_path='', runtime_environment='development'),
    auth_backend=RejectAuth())
config = uvicorn.Config(app, host='127.0.0.1', workers=1, limit_concurrency=8,
    access_log=False, log_level='critical', timeout_keep_alive=1,
    ssl_certfile=os.environ['COSTFLOW_TLS_CERT'],
    ssl_keyfile=os.environ['COSTFLOW_TLS_KEY'], ssl_version=ssl.PROTOCOL_TLS_SERVER,
    ssl_ciphers='ECDHE+AESGCM')
config.load()
config.ssl.minimum_version = ssl.TLSVersion.TLSv1_2
config.ssl.maximum_version = ssl.TLSVersion.TLSv1_3
uvicorn.Server(config).run(sockets=[socket.socket(
    fileno=int(os.environ['COSTFLOW_SYNTHETIC_FD']))])
"""


def verified_context(cert, version=None):
    context = ssl.create_default_context(cafile=str(cert))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if version is not None:
        context.minimum_version = context.maximum_version = version
    return context


@contextmanager
def managed_fixture_termination():
    previous = signal.getsignal(signal.SIGTERM)

    def interrupted(_signum, _frame):
        raise KeyboardInterrupt("owned_tls_fixture_terminated")

    signal.signal(signal.SIGTERM, interrupted)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


@pytest.fixture(scope="module")
def tls_api():
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.fail("Existing openssl required; no install or fallback")
    # The directory and private fixture key disappear on exit, including failures.
    with managed_fixture_termination(), tempfile.TemporaryDirectory(
        prefix="costflow-test-tls-"
    ) as directory:
        cert, key = Path(directory) / "localhost.pem", Path(directory) / "localhost.key"
        result = subprocess.run(
            [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
             "-keyout", str(key), "-out", str(cert)],
            capture_output=True, timeout=15, check=False,
        )
        if result.returncode:
            pytest.fail("Ephemeral certificate fixture generation failed")
        key.chmod(0o600)
        run_id = "tls-transport-" + uuid.uuid4().hex
        listener = socket.socket()
        process = None
        created = None
        cleanup = {}
        try:
            listener.bind(("127.0.0.1", 0))
            listener.listen(8)
            port = listener.getsockname()[1]
            # No inherited credentials, DSNs, proxy settings or application config.
            environment = {
                "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1",
                "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
                "COSTFLOW_SYNTHETIC_RUN_ID": run_id,
                "COSTFLOW_SYNTHETIC_SOURCE": str(ROOT),
                "COSTFLOW_SYNTHETIC_FD": str(listener.fileno()),
                "COSTFLOW_TLS_CERT": str(cert), "COSTFLOW_TLS_KEY": str(key),
            }
            process = subprocess.Popen(
                [sys.executable, "-B", "-c", CHILD], cwd=ROOT, env=environment,
                pass_fds=(listener.fileno(),), stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            created = psutil.Process(process.pid).create_time()
            listener.close()
            endpoint = f"https://localhost:{port}"
            with httpx.Client(verify=verified_context(cert), trust_env=False, timeout=2) as client:
                deadline = time.monotonic() + 15
                while True:
                    verify_owned_process(process, created, run_id)
                    try:
                        if client.get(endpoint + "/health").status_code == 200:
                            break
                    except httpx.ConnectError:
                        pass
                    if time.monotonic() >= deadline:
                        pytest.fail("Owned loopback TLS API readiness timed out")
                    time.sleep(0.1)
            connections = verify_owned_process(process, created, run_id).net_connections(kind="tcp")
            listeners = [tuple(c.laddr) for c in connections if c.status == "LISTEN"]
            assert listeners == [("127.0.0.1", port)], "Unexpected/public listener"
            yield {
                "endpoint": endpoint, "port": port, "cert": cert,
                "certificate_sha256": hashlib.sha256(cert.read_bytes()).hexdigest(),
                "cleanup": cleanup,
            }
        finally:
            listener.close()
            if process is not None:
                cleanup.update(stop_owned_process(process, created, run_id))
            if "port" in locals():
                with socket.socket() as probe:
                    probe.settimeout(1)
                    cleanup["port_closed"] = probe.connect_ex(("127.0.0.1", port)) != 0
                assert cleanup["port_closed"], "Owned TLS port remains open"
    assert not Path(directory).exists(), "Private certificate fixture remains"


@pytest.mark.parametrize("version", [ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3])
def test_verified_tls_reaches_real_offline_api(tls_api, version, record_property):
    record_property("scope", "offline Business API transport; no PG/worker/gateway acceptance")
    record_property("certificate_sha256", tls_api["certificate_sha256"])
    record_property("tls_version", version.name)
    with httpx.Client(verify=verified_context(tls_api["cert"], version),
                      trust_env=False, timeout=2) as client:
        health = client.get(tls_api["endpoint"] + "/health")
        assert health.status_code == 200
        assert health.json()["ok"] is True
        assert health.json()["configured"] is False
        version_info = client.get(tls_api["endpoint"] + "/meta/version")
        assert version_info.status_code == 200
        assert version_info.json()["service"] == "costflow-business-api"


@pytest.mark.parametrize("identity", ["untrusted", "wrong-host"])
def test_tls_rejects_untrusted_certificate_and_wrong_host(tls_api, identity):
    context = (ssl.create_default_context() if identity == "untrusted"
               else verified_context(tls_api["cert"]))
    endpoint = (tls_api["endpoint"] if identity == "untrusted"
                else f"https://127.0.0.1:{tls_api['port']}")
    with httpx.Client(verify=context, trust_env=False, timeout=2) as client:
        with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
            client.get(endpoint + "/health")


def test_plaintext_is_rejected_by_owned_tls_listener(tls_api):
    with httpx.Client(trust_env=False, timeout=2) as client:
        with pytest.raises((httpx.ReadError, httpx.RemoteProtocolError)):
            client.get(f"http://127.0.0.1:{tls_api['port']}/health")


@pytest.mark.parametrize("authorization", [None, "Bearer rejected-synthetic-token"])
def test_auth_enforcement_survives_tls(tls_api, authorization):
    headers = {"X-CostFlow-Client-Version": "2.4.6"}
    if authorization:
        headers["Authorization"] = authorization
    with httpx.Client(verify=verified_context(tls_api["cert"]),
                      trust_env=False, timeout=2) as client:
        response = client.get(tls_api["endpoint"] + "/compute/queue/status", headers=headers)
    assert response.status_code == 401


def test_unknown_api_path_is_rejected_over_tls(tls_api):
    with httpx.Client(verify=verified_context(tls_api["cert"]),
                      trust_env=False, timeout=2) as client:
        response = client.get(tls_api["endpoint"] + "/not-a-costflow-route",
                              headers={"X-CostFlow-Client-Version": "2.4.6"})
        assert response.status_code == 404


def test_sigterm_cleans_owned_tls_fixture():
    child = """
import importlib.util, json, pathlib, signal, sys, time
root = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(root))
spec = importlib.util.spec_from_file_location('owned_tls_rehearsal',
    root / 'tests/rehearsal_loopback_tls_transport.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
previous = signal.getsignal(signal.SIGTERM)
fixture = module.tls_api.__wrapped__()
interrupted = False
try:
    data = next(fixture)
    print(json.dumps({'ready': True}), flush=True)
    time.sleep(30)
except KeyboardInterrupt:
    interrupted = True
finally:
    fixture.close()
assert interrupted
assert data['cleanup']['process_absent'] and data['cleanup']['port_closed']
assert not data['cert'].parent.exists()
assert signal.getsignal(signal.SIGTERM) == previous
print(json.dumps({'interrupted': True, 'process_absent': True,
    'port_closed': True, 'private_files_absent': True,
    'previous_signal_handler_restored': True}), flush=True)
"""
    process = subprocess.Popen(
        [sys.executable, "-I", "-B", "-c", child, str(ROOT)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            assert selector.select(20), "TLS fixture readiness unavailable"
            assert json.loads(process.stdout.readline())["ready"] is True
        process.send_signal(signal.SIGTERM)
        stdout, _stderr = process.communicate(timeout=20)
        assert process.returncode == 0, "Owned TLS termination cleanup failed"
        assert all(json.loads(stdout).values())
    finally:
        if process.poll() is None:
            process.terminate()
            process.communicate(timeout=20)
