"""Actual loopback HTTP client contracts, not a Docker/PG workload pass."""
from __future__ import annotations

import gzip
import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from business_api.runtime_snapshot_transfer import encode_flow_bundle
from costflow.services.cloud_runtime import CloudRuntimeError, SnapshotVerificationError
from scripts.cloud_workload import read_workload_snapshot
from scripts.profile_flow_bundle import fixture


@contextmanager
def server(fault=""):
    _, payload, metadata, wire = fixture(100, project_id="__org__")
    metadata.update(state=payload["state"], presentation_contract_version=payload["presentation_contract_version"],
                    missing_requirements=[], logical_hash=payload["paging"]["logical_hash"],
                    authoritative_footer=payload["presentation"]["metadata"]["authoritative_footer"],
                    preferences=payload["preferences"])
    wire = encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v6")
    calls, entered, release = [], threading.Event(), threading.Event()
    if fault == "tamper":
        frames = [json.loads(line) for line in gzip.decompress(wire).splitlines()]
        # Keep gzip/body checks valid, so authoritative business hashes must reject.
        row_frame = next(frame for frame in frames if frame["type"] == "rows")
        position = frames[0]["value_fields"].index("split_amount")
        row_frame["rows"][0][1][position] = "999999.25"
        prefix = b"".join(json.dumps(frame).encode() + b"\n" for frame in frames[:-1])
        frames[-1]["body_sha256"] = hashlib.sha256(prefix).hexdigest()
        wire = gzip.compress(prefix + json.dumps(frames[-1]).encode() + b"\n")
    if fault == "version":
        metadata = {**metadata, "revision": "wrong-revision"}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *args):
            pass
        def do_GET(self):
            path = urlsplit(self.path).path
            calls.append({"path": path, "bundle": self.headers.get("X-CostFlow-Flow-Bundle"),
                          "encoding": self.headers.get("X-CostFlow-Flow-Row-Encoding"),
                          "root": self.headers.get("X-CostFlow-Flow-Root"),
                          "expected_user": self.headers.get("X-CostFlow-Expected-User-Id")})
            bundle = path == "/runtime/snapshots" and self.headers.get("X-CostFlow-Flow-Bundle") == "flow_bundle.v1"
            body = wire if bundle else json.dumps(
                metadata if path == "/runtime/snapshots/manifest" else
                {"scope_key": "__org__", "view_key": "flow", "preferences": payload["preferences"]}
                if path == "/runtime/flow/preferences" else {**metadata, "payload": payload}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Type", "application/x-costflow-flow-bundle+ndjson" if bundle else "application/json")
            if bundle:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("X-CostFlow-Flow-Bundle", "flow_bundle.v1")
            self.end_headers()
            try:
                if fault == "cancel" and bundle:
                    self.wfile.write(body[:32])
                    self.wfile.flush()
                    entered.set()
                    release.wait(5)
                    self.wfile.write(body[32:])
                else:
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{http.server_port}", payload, calls, entered, release
    finally:
        release.set()
        http.shutdown()
        http.server_close()
        thread.join(2)
        assert not thread.is_alive()


def test_both_labelled_paths_preserve_actual_http_identity_amounts_edits_and_versions():
    with server() as (url, payload, calls, _, _):
        received = []
        for path in ("compatibility-json", "default-bundle-v6"):
            for actor in ("observer-a", "observer-b"):
                manifest, snapshot = read_workload_snapshot(base_url=url, observer=actor, transport=path)
                assert snapshot.payload == payload
                assert len(snapshot.payload["rows"]) == 100
                assert manifest.revision == "flow:r1"
                received.append((manifest.revision, manifest.content_hash, snapshot.payload))
        assert all(item == received[0] for item in received)
        reads = [c for c in calls if c["path"] == "/runtime/snapshots"]
        assert len(reads) == 4
        assert [c["encoding"] for c in reads] == [None, None, "normalized-row-arrays.v6", "normalized-row-arrays.v6"]
        assert all(c["root"] is None for c in reads)
        assert len([c for c in calls if c["path"] == "/runtime/flow/preferences"]) == 2


@pytest.mark.parametrize("fault", ["tamper", "version"])
def test_default_network_rejects_rehashed_payload_and_manifest_version_mismatch(fault):
    with server(fault) as (url, _, _, _, _):
        with pytest.raises(SnapshotVerificationError, match="content hash|bucket.*mismatch" if fault == "tamper" else "manifest mismatch"):
            read_workload_snapshot(base_url=url, observer="observer-a", transport="default-bundle-v6")


def test_default_network_cancellation_returns_no_candidate_and_preserves_other_reader():
    with server("cancel") as (url, payload, _, entered, release):
        stop = threading.Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(read_workload_snapshot, base_url=url, observer="observer-a",
                                 transport="default-bundle-v6", stop_event=stop)
            assert entered.wait(5)
            stop.set()
            try:
                with pytest.raises(CloudRuntimeError, match="cancel"):
                    future.result(timeout=3)
                # Cancellation belongs only to the snapshot read cycle.
                _, unaffected = read_workload_snapshot(base_url=url, observer="observer-b", transport="compatibility-json")
                assert unaffected.payload == payload
            finally:
                release.set()
