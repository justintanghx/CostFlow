"""Real public-proxy boundary; opt in with COSTFLOW_TEST_NGINX_IMAGE.

The upstream is an isolated HTTP receiver. API authorization, parsing and delta
semantics are exercised separately by test_source_request_limits.
"""

import http.server
import os
import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest

from costflow.services.source_delta import MAX_SOURCE_DELTA_REQUEST_BYTES

SNIPPET = Path(__file__).resolve().parents[1] / "business_api/nginx-source-delta.snippet.conf"


@pytest.fixture(scope="module")
def proxy(tmp_path_factory):
    image = os.environ.get("COSTFLOW_TEST_NGINX_IMAGE")
    if not image:
        pytest.skip("set COSTFLOW_TEST_NGINX_IMAGE to run the real Nginx boundary")
    received = []

    class Receiver(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            if self.headers.get("Transfer-Encoding") == "chunked":
                size = 0
                while count := int(self.rfile.readline().strip(), 16):
                    size += len(self.rfile.read(count))
                    assert self.rfile.read(2) == b"\r\n"
                self.rfile.readline()
            else:
                size = len(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            received.append((self.path, size, self.headers.get("X-Forwarded-Proto")))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    upstream = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Receiver)
    thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    thread.start()
    target = f"http://host.docker.internal:{upstream.server_port}"
    config = tmp_path_factory.mktemp("source-ingress") / "nginx.conf"
    config.write_text("events {}\nhttp { server { listen 8080;\n" +
                      SNIPPET.read_text().replace("http://127.0.0.1:8000", target) +
                      f"\nlocation / {{ proxy_pass {target}; }}\n}} }}", encoding="utf-8")
    container = subprocess.check_output([
        "docker", "run", "--rm", "-d", "-p", "127.0.0.1::8080",
        "--add-host", "host.docker.internal:host-gateway",
        "--mount", f"type=bind,src={config},dst=/etc/nginx/nginx.conf,readonly", image,
    ], text=True).strip()
    try:
        port = subprocess.check_output(["docker", "port", container, "8080"], text=True).strip()
        url = f"http://{port}"
        with httpx.Client(timeout=15, trust_env=False) as client:
            for _ in range(50):
                try:
                    if client.post(url, content=b"ready").status_code == 200:
                        break
                except httpx.TransportError:
                    time.sleep(0.1)
            else:
                pytest.fail("isolated Nginx did not become ready")
            yield client, url, received
    finally:
        subprocess.run(["docker", "stop", "--time", "2", container], check=True, capture_output=True)
        upstream.shutdown()
        upstream.server_close()
        thread.join(5)


@pytest.mark.parametrize("path", ["inventory", "delta"])
@pytest.mark.parametrize("chunked", [False, True])
def test_source_inventory_and_delta_reach_upstream(proxy, path, chunked):
    client, url, received = proxy
    body = b" " * 3312857  # Actual rejected production inventory size.
    response = client.post(f"{url}/business-api/source/{path}",
                           content=iter([body]) if chunked else body)
    assert response.status_code == 200
    assert received[-1] == (f"/business-api/source/{path}", len(body), "https")


@pytest.mark.parametrize("size,expected", [(MAX_SOURCE_DELTA_REQUEST_BYTES, 200),
                                          (MAX_SOURCE_DELTA_REQUEST_BYTES + 1, 413)])
def test_source_limit_is_still_bounded(proxy, size, expected):
    client, url, received = proxy
    before = len(received)
    assert client.post(f"{url}/business-api/source/delta", content=b" " * size).status_code == expected
    assert len(received) == before + (expected == 200)


@pytest.mark.parametrize("path", ["mutations", "source/delta/result", "source/inventory/other"])
def test_other_routes_retain_original_limit(proxy, path):
    client, url, received = proxy
    before = len(received)
    assert client.post(f"{url}/business-api/{path}", content=b" " * (1024 * 1024 + 1)).status_code == 413
    assert len(received) == before
