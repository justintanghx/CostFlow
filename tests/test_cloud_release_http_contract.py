"""Actual loopback HTTP, synthetic bytes/tokens only; no provider/TLS qualification."""

import hashlib
import io
import json
import socket
import threading
import zipfile
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from scripts import cloud_release_assets as assets
from scripts import cloud_windows_acceptance as qa

SIGNING = "https://api.github.com/repos/justintanghx/CostFlow-Signing/actions"
ARTIFACT = SIGNING + "/artifacts/11406935685/zip"
AZURE = "https://synthetic.blob.core.windows.net/frozen?sig=synthetic-only"
SOURCE = {"commit": "a" * 40, "tree": "b" * 40}
JSON_ACCEPT = "application/vnd.github+json"
BINARY_ACCEPT = "application/octet-stream"


def synthetic_zip():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("fixture.txt", "synthetic, never executable")
    return stream.getvalue()


@pytest.fixture
def http_intake(tmp_path, monkeypatch):
    # Preserve the production binding except for the three in-memory byte pins.
    binding = qa.payload_qa_binding(
        qa.cloud_dev.ROOT / "scripts/cloud_windows_payload_qa_binding.json",
        qa.PAYLOAD_QA_BINDING_SHA256,
    )
    bodies = {ARTIFACT: synthetic_zip()}
    rows = [assets.known_asset(i) for i in (598034903, 598034912)]
    for index, row in enumerate(rows):
        url = f"{assets.API_ROOT}/assets/{row['asset_id']}"
        bodies[url] = b"synthetic release fixture; never executable " + str(index).encode()
        row.update(bytes=len(bodies[url]), sha256=hashlib.sha256(bodies[url]).hexdigest())
        monkeypatch.setitem(assets.KNOWN_ASSETS, row["asset_id"], row)
    artifact = binding["artifact"]
    artifact.update(archive_bytes=len(bodies[ARTIFACT]),
                    verified_download_sha256=hashlib.sha256(bodies[ARTIFACT]).hexdigest())
    metadata = {
        SIGNING + "/runs/37449626136": {
            "id": binding["run_id"], "run_attempt": 1,
            "head_sha": binding["signing_commit"], "conclusion": "success",
        },
        SIGNING + "/artifacts/11406935685": {
            "id": artifact["artifact_id"], "name": artifact["artifact_name"],
            "expired": False, "expires_at": artifact["expiry_utc"],
            "workflow_run": {"id": binding["run_id"], "head_sha": binding["signing_commit"]},
        },
        f"{assets.GIT_ROOT}/ref/tags/v2.4.6": {
            "ref": "refs/tags/v2.4.6",
            "object": {"type": "commit", "sha": rows[0]["source_sha"]},
        },
    }
    members = []
    for row in rows:
        url = f"{assets.API_ROOT}/assets/{row['asset_id']}"
        value = {"id": row["asset_id"], "name": row["name"], "size": row["bytes"],
                 "digest": "sha256:" + row["sha256"], "state": "uploaded", "url": url}
        members.append(value)
        metadata[url] = value
    metadata[f"{assets.API_ROOT}/399073136"] = {
        "id": 399073136, "tag_name": "v2.4.6", "target_commitish": rows[0]["source_sha"],
        "draft": False, "immutable": True, "assets": members,
    }
    release_urls = list(bodies)[1:]
    redirects = {
        ARTIFACT: AZURE,
        **{url: "https://release-assets.githubusercontent.com/github-production-release-asset/"
           + str(index) + "/fixture?jwt=synthetic-only"
           for index, url in enumerate(release_urls)},
    }
    reverse_redirects = {location: url for url, location in redirects.items()}
    routes = list(dict.fromkeys([*metadata, *bodies, *reverse_redirects]))
    state = SimpleNamespace(binding=binding, rows=rows, bodies=bodies, metadata=metadata,
                            redirects=redirects, calls=[], mode={}, release_redirects=set(),
                            wrong_artifact_accept=False, framing="length", source_checks=[])

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 7, 3, 0, tzinfo=UTC)

    monkeypatch.setattr(assets, "datetime", SimpleNamespace(datetime=FrozenDatetime, UTC=UTC))
    # Simulate only the acquisition host gate; leave Linux's actual TLS setup intact.
    monkeypatch.setattr(assets, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(assets.cloud_dev, "check_source", lambda *args: state.source_checks.append(args))
    original_connect = socket.socket.connect

    def loopback_only(sock, address):
        assert isinstance(address, tuple) and address[0] == "127.0.0.1", "External socket refused"
        return original_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", loopback_only)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def send(self, status, body=b"", headers=None, framing="length"):
            self.send_response(status)
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            if framing == "chunked":
                self.send_header("Transfer-Encoding", "chunked")
            elif framing == "close":
                self.send_header("Connection", "close")
                self.close_connection = True
            else:
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                if framing == "chunked":
                    self.wfile.write(f"{len(body):X}\r\n".encode() + body + b"\r\n0\r\n\r\n")
                else:
                    self.wfile.write(body)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass  # A refused response may be closed before its body is consumed.

        def do_GET(self):
            url = routes[int(self.path.removeprefix("/fixture/"))]
            headers = {key.lower(): value for key, value in self.headers.items()}
            state.calls.append((url, headers))
            accept = headers.get("accept")
            if url in reverse_redirects:
                assert accept == BINARY_ACCEPT
                assert not {"authorization", "cookie", "x-github-api-version", "cache-control"}.intersection(headers)
                original = reverse_redirects[url]
                mode = state.mode.get(original)
                if mode == "second-redirect":
                    return self.send(302, headers={"Location": AZURE})
                body = bodies[original]
                content = {"Content-Type": "application/zip" if original == ARTIFACT else BINARY_ACCEPT}
                if mode == "json-body":
                    body = b"{}" + b" " * (len(body) - 2)
                    content["Content-Type"] = "application/json"
                elif mode == "short-body":
                    body = body[:-1]
                elif mode == "long-body":
                    body += b"x"
                elif mode == "encoded":
                    content["Content-Encoding"] = "gzip"
                return self.send(200, body, content, state.framing)
            role = "synthetic-own-token" if url.startswith(SIGNING) else "synthetic-source-token"
            assert headers.get("authorization") == "Bearer " + role
            assert headers.get("x-github-api-version") == "2026-03-10"
            assert headers.get("cache-control") == "no-cache"
            if url == ARTIFACT:
                if accept != JSON_ACCEPT:
                    return self.send(415, b'{"message":"synthetic unsupported Accept"}',
                                     {"Content-Type": "application/json"})
                mode = state.mode.get(url)
                if mode in (410, 415):
                    return self.send(mode, b'{"message":"synthetic terminal failure"}')
                location = "https://unapproved.example/fixture" if mode == "bad-origin" else redirects[url]
                return self.send(302, headers={"Location": location, "Set-Cookie": "synthetic=never-forward"})
            if url in bodies and accept == BINARY_ACCEPT:
                if url in state.release_redirects:
                    return self.send(302, headers={"Location": redirects[url], "Set-Cookie": "synthetic=never-forward"})
                return self.send(200, bodies[url], {"Content-Type": BINARY_ACCEPT})
            assert accept == JSON_ACCEPT
            return self.send(200, json.dumps(metadata[url]).encode(), {"Content-Type": "application/json"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    worker.start()

    class LoopbackTransport(assets.HttpTransport):
        def open(self, url, headers, timeout):
            # Exact known virtual origins only; production origin validation runs unchanged.
            assert url in routes, "Unmapped URL refused"
            if state.wrong_artifact_accept and url == ARTIFACT:
                headers = {**headers, "Accept": BINARY_ACCEPT}
            return self.request("GET", f"http://127.0.0.1:{server.server_port}/fixture/{routes.index(url)}",
                                headers, timeout)

    transport = LoopbackTransport()
    env = {
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": binding["repository"],
        "GITHUB_RUN_ATTEMPT": "1", "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Windows",
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR": "justintanghx",
        "GITHUB_TRIGGERING_ACTOR": "justintanghx", "GITHUB_SHA": "c" * 40,
        "GITHUB_WORKFLOW_SHA": "c" * 40, "GITHUB_REF": "refs/heads/" + assets.PAYLOAD_QA_BRANCH,
        "GITHUB_WORKFLOW_REF": binding["repository"] + "/" + assets.PAYLOAD_QA_WORKFLOW_PATH
        + "@refs/heads/" + assets.PAYLOAD_QA_BRANCH,
        "FROZEN_SOURCE_SHA": SOURCE["commit"], "FROZEN_SOURCE_TREE": SOURCE["tree"],
        "GITHUB_TOKEN": "synthetic-own-token", "COSTFLOW_SOURCE_READ_TOKEN": "synthetic-source-token",
        "RUNNER_TEMP": str(tmp_path),
    }
    state.staging = tmp_path / "exact-inputs"
    state.acquire = lambda: assets.acquire_payload_qa_inputs(
        binding, SOURCE, state.staging, FrozenDatetime.now(UTC).isoformat(), environ=env, transport=transport)
    yield state
    server.shutdown()
    server.server_close()
    worker.join(timeout=1)
    assert not worker.is_alive()


@pytest.mark.parametrize("redirect_index", [0, 1])
@pytest.mark.parametrize("framing", ["length", "chunked", "close"])
def test_real_http_exact_chain_and_separate_media_contracts(http_intake, redirect_index, framing):
    fixture = http_intake
    fixture.release_redirects.add(list(fixture.bodies)[redirect_index + 1])
    fixture.framing = framing
    result = fixture.acquire()
    assert result["binary_hash_verified"] and result["inputs_downloaded"]
    assert result["downloaded_bytes"] == sum(map(len, fixture.bodies.values()))
    assert result["qualified"] is False and result["signing_performed"] is False
    assert fixture.source_checks == [(SOURCE["commit"], SOURCE["tree"], "1")] * 2
    assert [url for url, _ in fixture.calls[:6]] == [
        SIGNING + "/runs/37449626136", SIGNING + "/artifacts/11406935685",
        f"{assets.API_ROOT}/399073136", *list(fixture.bodies)[1:],
        f"{assets.GIT_ROOT}/ref/tags/v2.4.6",
    ]
    assert [url for url, _ in fixture.calls[6:8]] == [ARTIFACT, AZURE]
    assert len(fixture.calls) == 11
    assert (fixture.staging / "signed-outer.zip").read_bytes() == fixture.bodies[ARTIFACT]
    for row in fixture.rows:
        assert (fixture.staging / row["name"]).read_bytes() == fixture.bodies[f"{assets.API_ROOT}/assets/{row['asset_id']}"]
    assert len(list(fixture.staging.iterdir())) == 3


@pytest.mark.parametrize("mode,stage,kind,status,calls", [
    ("old-accept", "binary-api-get", "http", 415, 7),
    (410, "binary-api-get", "http", 410, 7),
    (415, "binary-api-get", "http", 415, 7),
    ("bad-origin", "binary-redirect-validation", "policy", None, 7),
    ("second-redirect", "binary-redirect-get", "http", 302, 8),
    ("json-body", "binary-verification", "hash", None, 8),
    ("short-body", "binary-verification", "length", None, 8),
    ("long-body", "binary-body", "length", None, 8),
    ("long-header", "binary-headers", "length", None, 8),
    ("encoded", "binary-headers", "policy", None, 8),
])
def test_real_http_terminal_refusal_and_cleanup(http_intake, monkeypatch, mode, stage, kind, status, calls):
    fixture = http_intake
    fixture.mode[ARTIFACT] = mode
    if mode == "long-header":
        fixture.mode[ARTIFACT] = "long-body"
    fixture.wrong_artifact_accept = mode == "old-accept"
    # No Content-Length masks the short/long stream boundary cases.
    fixture.framing = "chunked" if mode in {"short-body", "long-body"} else "length"
    monkeypatch.setattr(assets.time, "sleep", lambda _: pytest.fail("Terminal failure must not retry"))
    with pytest.raises(assets.AcquisitionError) as caught:
        fixture.acquire()
    diagnostic = caught.value.diagnostic()
    assert diagnostic["stage"] == stage and diagnostic["kind"] == kind
    assert diagnostic["http_status"] == status and diagnostic["get_attempt"] == 1
    assert diagnostic["response_close_request"] == "requested"
    assert diagnostic["staging_cleanup"] == "removed" and not fixture.staging.exists()
    assert len(fixture.calls) == calls
    serialized = json.dumps(diagnostic)
    assert all(value not in serialized for value in ("synthetic-own-token", "synthetic-source-token", "sig=", "jwt=", "message"))


@pytest.mark.parametrize("release_index", [0, 1])
def test_real_http_release_failure_removes_already_verified_outer(http_intake, release_index):
    fixture = http_intake
    url = list(fixture.bodies)[release_index + 1]
    fixture.release_redirects.add(url)
    fixture.mode[url] = "json-body"
    with pytest.raises(assets.AcquisitionError) as caught:
        fixture.acquire()
    assert caught.value.stage == "binary-verification" and caught.value.kind == "hash"
    assert caught.value.cleanup == "removed" and not fixture.staging.exists()
    assert len(fixture.calls) == 10 + release_index
    assert fixture.source_checks == [(SOURCE["commit"], SOURCE["tree"], "1")]


def test_real_http_metadata_drift_precedes_all_binary_transfers(http_intake):
    fixture = http_intake
    fixture.metadata[f"{assets.GIT_ROOT}/ref/tags/v2.4.6"]["object"]["sha"] = "f" * 40
    with pytest.raises(assets.AcquisitionError) as caught:
        fixture.acquire()
    assert caught.value.stage == "tag-ref-validation" and caught.value.kind == "metadata-identity"
    assert len(fixture.calls) == 6
    assert caught.value.cleanup == "not-created" and not fixture.staging.exists()
