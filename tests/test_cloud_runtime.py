from __future__ import annotations

import json
import sqlite3
import threading
import zlib
from collections.abc import Iterable

import pytest


@pytest.mark.parametrize("number", ["", "MAN-1"])
def test_project_info_business_number_contract_retains_uid_and_scope(tmp_path, number):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )
    from costflow.services.runtime_presentation import (
        normalize_runtime_presentation_row,
        presentation_contract_payload,
    )

    contract = presentation_contract_payload("project_info")
    assert contract["field_aliases"]["project_info_project_id"] == ["project_number"]
    assert contract["nonempty_fields"] == ["project_info_project_name"]
    _, values = normalize_runtime_presentation_row(
        "project_info", row_key="p1", raw={}, values={
            "id": "p1", "project_id": "p1", "project_uid": "p1",
            "project_number": number, "project_name": "1031 Example Drive, Example City",
        })
    assert values["project_info_project_id"] == number
    assert values["project_id"] == values["project_uid"] == "p1"
    scope = _scope(view_key="project_info")
    payload = _ui_payload([values], view_key="project_info")
    manifest = _manifest("project_info:r1", payload, 1, scope=scope)
    store = VerifiedSnapshotStore(tmp_path / "project.sqlite", protector=_Protector())
    runtime = HttpCloudRuntime(_Adapter([manifest], [_envelope(manifest, payload)]), cache=store)
    assert runtime.load_authoritative_snapshot(scope).payload == payload
    assert store.load(manifest) is not None

    payload["presentation"]["metadata"]["project_id"] = "other"
    wrong = _manifest("project_info:r2", payload, 2, scope=scope)
    runtime = HttpCloudRuntime(_Adapter([wrong], [_envelope(wrong, payload)]), cache=store)
    with pytest.raises(SnapshotVerificationError, match="project identity"):
        runtime.load_authoritative_snapshot(scope)
    assert store.load(wrong) is None


def test_canonical_bytes_preserve_complete_json_contract():
    from costflow.services.cloud_runtime import _canonical_json_bytes

    class Row(dict):
        pass

    class Rows(list):
        pass

    payload = {
        "rows": Rows(Row(id=i, text="中文\n\t\\\"", values=[None, True, -3, 1.25])
                     for i in range(2000)),
        "long": "中文\n\"" * 100000,
        "numeric_keys": {i: str(i) for i in range(2000)},
        "special": [float("inf"), float("-inf"), float("nan"), (), {}, []],
    }
    expected = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":")).encode("utf-8")
    chunks = list(_canonical_json_bytes(payload))
    assert b"".join(chunks) == expected
    assert max(map(len, chunks)) <= 131072


def test_canonical_encoder_bounds_allocations_for_nested_facts_and_long_text(monkeypatch):
    from costflow.services.cloud_runtime import _canonical_json_bytes
    from costflow.services.flow_row_store import freeze_flow_value

    row = {"id": "row-1", "values": {str(i): {"value": "sample", "permission": {
        "editable": True, "revision": 12}} for i in range(30)}}
    payload = freeze_flow_value({"rows": [row] * 200, "remark": "中文\n" * 100000})
    expected = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":")).encode("utf-8")
    encode = json.JSONEncoder.encode
    allocations = []

    def bounded_encode(self, value):
        result = encode(self, value)
        allocations.append(len(result.encode("utf-8")))
        return result

    monkeypatch.setattr(json.JSONEncoder, "encode", bounded_encode)
    assert b"".join(_canonical_json_bytes(payload)) == expected
    assert allocations and max(allocations) <= 65536


@pytest.mark.parametrize("payload", [{"x": object()}, {1: 1, "x": 2}, {("x",): 1}])
def test_canonical_bytes_preserve_invalid_value_rejection(payload):
    from costflow.services.cloud_runtime import _canonical_json_bytes

    with pytest.raises(TypeError):
        b"".join(_canonical_json_bytes(payload))


def test_canonical_bytes_reject_large_cycle():
    from costflow.services.cloud_runtime import _canonical_json_bytes

    payload = list(range(2000))
    payload.append(payload)
    with pytest.raises(ValueError, match="Circular reference"):
        b"".join(_canonical_json_bytes(payload))


@pytest.mark.parametrize("error", [MemoryError("allocation"), ValueError("invalid JSON")])
def test_response_decoder_never_retries_through_text(error):
    from costflow.services.cloud_runtime import SnapshotVerificationError, _response_payload

    class Response:
        status_code = 200
        calls = 0

        def json(self):
            self.calls += 1
            raise error

        @property
        def text(self):
            raise AssertionError("second complete decode")

    response = Response()
    expected = MemoryError if isinstance(error, MemoryError) else SnapshotVerificationError
    with pytest.raises(expected):
        _response_payload(response)
    assert response.calls == 1


def test_httpx_cloud_runtime_ignores_machine_proxy_environment(monkeypatch):
    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter, SessionReady

    captured = {}

    class _Client:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def close(self):
            return None

    import httpx

    monkeypatch.setattr(httpx, "Client", _Client)
    adapter = HttpxCloudRuntimeAdapter(
        base_url="http://127.0.0.1:62730",
        token_provider=lambda: "token",
        session_id_provider=lambda: "session",
        session_registrar=lambda: SessionReady("user", "session", True),
    )
    adapter.close()

    assert captured["trust_env"] is False


def test_http_cloud_runtime_close_interrupts_its_transport():
    from costflow.services.cloud_runtime import HttpCloudRuntime

    class _Adapter:
        def __init__(self) -> None:
            self.closed = 0

        def close(self) -> None:
            self.closed += 1

    adapter = _Adapter()
    runtime = HttpCloudRuntime(adapter)

    runtime.close()

    assert adapter.closed == 1


def test_http_cloud_runtime_close_unblocks_real_qthread_request():
    """Closing the runtime must wake a QThread blocked in first-party HTTP."""

    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from PyQt6.QtCore import QThread

    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        SessionReady,
    )

    accepted = threading.Event()
    release = threading.Event()

    class _BlockedHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - stdlib HTTP hook
            accepted.set()
            release.wait(8.0)
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")
            except OSError:
                # Closing the client is expected to tear down this socket.
                pass

        def log_message(self, *_args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _BlockedHandler)
    server.daemon_threads = True
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    adapter = HttpxCloudRuntimeAdapter(
        base_url=f"http://127.0.0.1:{server.server_address[1]}",
        token_provider=lambda: "test-token",
        session_id_provider=lambda: "test-session",
        session_registrar=lambda: SessionReady("user", "session", True),
        timeout_seconds=30.0,
    )
    runtime = HttpCloudRuntime(adapter)

    class _BlockedRequestWorker(QThread):
        def __init__(self) -> None:
            super().__init__()
            self.error_code = ""

        def run(self) -> None:
            try:
                adapter._request("GET", "/blocked")
            except Exception as exc:  # noqa: BLE001 - capture worker terminal
                self.error_code = str(getattr(exc, "code", "") or "")

    worker = _BlockedRequestWorker()
    request_entered = False
    finished_after_close = False
    try:
        worker.start()
        request_entered = accepted.wait(2.0)
        if request_entered:
            runtime.close()
            finished_after_close = bool(worker.wait(3000))
    finally:
        release.set()
        worker.wait(5000)
        server.shutdown()
        server.server_close()

    assert request_entered
    assert finished_after_close
    assert worker.error_code == "transport_unavailable"


def test_http_adapter_treats_token_refresh_outage_as_transient_without_sending_request():
    from costflow.services.cloud_runtime import (
        CloudRuntimeError,
        HttpxCloudRuntimeAdapter,
        SessionReady,
    )

    class _RefreshUnavailable(RuntimeError):
        code = "session_refresh_unavailable"

    class _Client:
        calls = 0

        def request(self, *args, **kwargs):
            del args, kwargs
            self.calls += 1
            raise AssertionError("an expired token must never reach the transport")

    client = _Client()
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: (_ for _ in ()).throw(_RefreshUnavailable()),
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady("u1", "s1", True),
        client=client,
    )

    with pytest.raises(CloudRuntimeError) as exc_info:
        adapter.fetch_snapshot_manifest(_scope())

    assert exc_info.value.code == "session_refresh_unavailable"
    assert exc_info.value.status_code == 0
    assert client.calls == 0


class _Protector:
    def protect(self, plaintext: bytes) -> bytes:
        return b"protected:" + plaintext

    def unprotect(self, ciphertext: bytes) -> bytes:
        prefix = b"protected:"
        if not ciphertext.startswith(prefix):
            raise ValueError("invalid protected payload")
        return ciphertext[len(prefix) :]


def _block_envelope(*, revision="r1", changed=False, scope=None, row_count=400, root_authority=False,
                    fractional=False, template_hash=False):
    from costflow.services.cloud_runtime import canonical_flow_content_hash
    from costflow.services.flow_bucket_hash import bundle_root_context
    from costflow.services.flow_row_store import FlowRowStore

    scope = scope or _scope()
    payload = _ui_payload([{"id": f"leaf-{number}", "split_amount":
                           (35 if changed and number == 10 else number) + (0.25 if fractional else 0)}
                           for number in range(row_count)], project_id=scope.project_id)
    payload["paging"] = {"cursor": "", "next_cursor": "", "has_more": False, "page_count": row_count,
                         "total_count": row_count, "logical_hash": revision,
                         "full_content_hash": canonical_flow_content_hash(payload["rows"])}
    payload["paging"]["result_content_hash"] = payload["paging"]["full_content_hash"]
    if root_authority:
        payload["projection_revision"] = revision
    binding = {"scope_key": scope.project_id, "view_key": "flow", "revision": revision}
    if template_hash:
        from business_api.runtime_snapshot_transfer import bind_flow_bucket_row_hash
        from costflow.services.flow_bucket_hash import TEMPLATE_ROW_SCHEMA, FlowBucketIndex

        assert root_authority
        payload["row_hash_schema"] = TEMPLATE_ROW_SCHEMA
        payload["presentation"]["metadata"]["authoritative_footer"] = {
            "schema_version": "flow_footer.v1", "projection_revision": revision, "scope_hash": "fixture",
            "query_hash": "", "total_count": row_count, "result_content_hash": payload["paging"]["full_content_hash"],
            "values": {"flow_amount": 0, "split_amount": 0}}
        index = FlowBucketIndex(bundle_root_context(binding, payload), payload["rows"])
        payload = bind_flow_bucket_row_hash(binding, payload, index.manifest())
    payload["rows"] = FlowRowStore(bundle_root_context(binding, payload), payload["rows"])
    manifest = _manifest(revision, payload, 2 if changed else 1, scope=scope)
    if root_authority:
        from dataclasses import replace

        manifest = replace(manifest, content_hash_schema="flow_bucket_root.v1",
                           content_hash=payload["rows"].bucket_index.root)
    return _envelope(manifest, payload)


@pytest.mark.parametrize("row_count", [400, 40000])
def test_reopen_complete_flow_does_not_build_legacy_content_copy(tmp_path, monkeypatch, record_property, row_count):
    from time import perf_counter

    from costflow.services.cloud_runtime import HttpCloudRuntime, VerifiedSnapshotStore

    envelope = _block_envelope(row_count=row_count)
    cache = VerifiedSnapshotStore(tmp_path / "reopen.sqlite", protector=_Protector())
    adapter = _Adapter([envelope.manifest], [envelope])
    runtime = HttpCloudRuntime(adapter, cache=cache)
    first = runtime.load_authoritative_snapshot(envelope.manifest.scope)
    calls = (adapter.manifest_calls, adapter.snapshot_calls)

    def reject_inventory(*args, **kwargs):
        raise AssertionError("reopening complete FLOW encoded a redundant whole-table inventory")

    with monkeypatch.context() as guard:
        guard.setattr(runtime, "_ensure_flow_content_inventory", reject_inventory)
        started = perf_counter()
        reopened = runtime.load_cached_complete_snapshot(envelope.manifest.scope)
        record_property("runtime_reopen_ms", (perf_counter() - started) * 1000)
    assert reopened.payload["rows"] is first.payload["rows"]
    assert len(reopened.payload["rows"]) == row_count
    assert (adapter.manifest_calls, adapter.snapshot_calls) == calls
    assert not runtime._flow_content_inventories
    # The legacy event path can still request and validate its inventory lazily.
    inventory = runtime._ensure_flow_content_inventory(reopened)
    assert inventory["full_content_hash"] == envelope.manifest.full_content_hash
    assert len(inventory["row_positions"]) == row_count


@pytest.mark.parametrize("root_authority,template_hash", [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize("parsed_floats", [False, True])
def test_flow_block_cache_roundtrip_and_one_bucket_delta_write(tmp_path, monkeypatch, root_authority, parsed_floats, template_hash):
    from costflow.services.cloud_runtime import SnapshotVerificationError, VerifiedSnapshotStore
    from costflow.services.flow_bucket_hash import bucket_id
    from costflow.services.flow_row_store import FlowRowStore

    class CountProtector(_Protector):
        calls = 0

        def protect(self, plaintext):
            self.calls += 1
            return super().protect(plaintext)

    protector = CountProtector()
    cache = VerifiedSnapshotStore(tmp_path / "blocks.sqlite", protector=protector)
    first = _block_envelope(root_authority=root_authority, fractional=parsed_floats, template_hash=template_hash)
    if parsed_floats:
        from dataclasses import replace

        from costflow.services.bounded_json import CanonicalJsonFloat
        from costflow.services.flow_column_values import flow_json_default

        original = first.payload["rows"]
        decoded = json.loads(json.dumps(original, default=flow_json_default), parse_float=CanonicalJsonFloat)
        store = FlowRowStore(original.context, decoded, expected_manifest=original.bucket_index.manifest(),
                             parsed_floats=True)
        assert type(store[0]["values"]["split_amount"]) is CanonicalJsonFloat
        first = replace(first, payload={**first.payload, "rows": store})
    assert cache.activate_page(first) is first
    assert protector.calls == 258  # 256 buckets, one order block and one head.
    loaded = cache.load(first.manifest)
    assert loaded is not None and loaded.payload == first.payload
    assert isinstance(loaded.payload["rows"], FlowRowStore)
    from costflow.services.flow_column_values import FlowColumnValues

    values = [row["values"] for row in loaded.payload["rows"]]
    assert all(isinstance(value, FlowColumnValues) for value in values)
    assert all(value.layout is values[0].layout for value in values)
    assert loaded.payload["rows"].bucket_index.root == first.payload["rows"].bucket_index.root
    with cache._connect() as conn:
        assert conn.execute("SELECT count(*) FROM verified_snapshot_row_owners").fetchone()[0] == 0
        conn.execute("CREATE TABLE bucket_writes(bucket INTEGER)")
        conn.execute("CREATE TRIGGER count_bucket_writes AFTER INSERT ON verified_flow_blocks "
                     "BEGIN INSERT INTO bucket_writes VALUES(NEW.bucket_id); END")
        old_order = bytes(conn.execute("SELECT payload FROM verified_flow_order").fetchone()[0])
    second = _block_envelope(revision="r2", changed=True, root_authority=root_authority, fractional=parsed_floats, template_hash=template_hash)
    base_root = first.payload["rows"].bucket_index.root
    calls = protector.calls
    def no_full_iteration(self):
        raise AssertionError("incremental cache write scanned all FLOW rows")

    with monkeypatch.context() as guard:
        guard.setattr(FlowRowStore, "__iter__", no_full_iteration)
        cache._activate_verified_envelope(second, expected_flow_base_root=base_root)
    assert protector.calls - calls == 2
    with cache._connect() as conn:
        assert [row[0] for row in conn.execute("SELECT bucket FROM bucket_writes")] == [bucket_id(first.payload["rows"][10]["row_key"])]
        assert bytes(conn.execute("SELECT payload FROM verified_flow_order").fetchone()[0]) == old_order
    assert cache.load(second.manifest).payload == second.payload
    assert cache.load(first.manifest) is None
    with pytest.raises(SnapshotVerificationError, match="base root"):
        cache._activate_verified_envelope(second, expected_flow_base_root=base_root)
    assert cache.load(second.manifest).payload == second.payload



@pytest.mark.parametrize("variant", ["ordinary", "unknown", "null-option", "nested", "bool-revision", "float-revision"])
def test_flow_cache_restores_shared_edit_templates_without_changing_semantics(tmp_path, variant):
    from costflow.services import flow_block_cache
    from costflow.services.cloud_runtime import VerifiedSnapshotStore, _compressed_snapshot_payload
    from costflow.services.flow_column_values import flow_json_default
    from costflow.services.flow_row_store import FlowEditBindings, FlowRowStore

    base = _block_envelope(root_authority=True, row_count=12)
    rows = json.loads(json.dumps(base.payload["rows"], default=flow_json_default))
    for number, row in enumerate(rows):
        route = {"operation": "update", "entity_type": "split_row", "entity_id": f"leaf-{number}",
                 "field_key": "remark", "expected_revision": number,
                 "payload": {"field_key": "remark", "project_id": f"project-{number % 2}"}}
        if variant == "unknown":
            route["future_extension"] = {"flags": [True, 1, 1.0, None, ""]}
        elif variant == "null-option":
            route["options_source"] = None
        elif variant == "nested":
            route["payload"]["nested"] = [True, 1, 1.0, None, ""]
        elif variant == "bool-revision":
            route["expected_revision"] = True
        elif variant == "float-revision":
            route["expected_revision"] = 1.0
        row["field_mutations"] = {"remark": route}
    payload = {**base.payload, "rows": FlowRowStore(base.payload["rows"].context, rows)}
    cache = VerifiedSnapshotStore(tmp_path / "shared.sqlite", protector=_Protector())
    with cache._connect() as conn:
        stub = flow_block_cache.write(conn, "test-scope", payload, lambda value: cache._protector.protect(
            _compressed_snapshot_payload(value)))
    reopened = VerifiedSnapshotStore(tmp_path / "shared.sqlite", protector=_Protector())
    with reopened._connect() as conn:
        restored = flow_block_cache.read(conn, "test-scope", stub, reopened._decode_payload)
    assert json.dumps(restored["rows"], sort_keys=True, default=flow_json_default) == json.dumps(rows, sort_keys=True)
    assert restored["rows"].context == payload["rows"].context
    assert restored["rows"].bucket_index.root == payload["rows"].bucket_index.root
    if variant in {"ordinary", "nested"}:
        bindings = [row["field_mutations"] for row in restored["rows"]]
        assert all(isinstance(item, FlowEditBindings) for item in bindings)
        assert len({id(dict.__getitem__(item, "remark")[0]) for item in bindings}) == 1


def test_flow_load_cycle_reuses_preview_only_after_exact_online_validation(tmp_path, monkeypatch):
    from contextlib import nullcontext

    from costflow.services import flow_block_cache
    from costflow.services.cloud_runtime import HttpCloudRuntime, VerifiedSnapshotStore

    envelope = _block_envelope(root_authority=True)
    cache = VerifiedSnapshotStore(tmp_path / "cycle.sqlite", protector=_Protector())
    cache.activate_page(envelope)
    adapter = _Adapter([envelope.manifest], [])
    runtime = HttpCloudRuntime(adapter, cache=cache)
    reads = []
    original = flow_block_cache.read
    monkeypatch.setattr(flow_block_cache, "read", lambda *a, **k: (reads.append(1), original(*a, **k))[1])
    with getattr(runtime, "snapshot_load_cycle", nullcontext)():
        preview = runtime.load_last_known_snapshot(envelope.manifest.scope)
        assert runtime.peek_verified_snapshot(envelope.manifest.scope) is None
        current = runtime.load_authoritative_snapshot(envelope.manifest.scope)
    assert adapter.manifest_calls == 1 and adapter.snapshot_calls == 0
    assert len(reads) == 1
    assert current.payload["rows"] is preview.payload["rows"]
    assert current.manifest == envelope.manifest



@pytest.mark.parametrize("change", ["cycle-ended", "event", "revision", "metadata", "cursor", "scope", "session", "permissions", "inflight-event", "inflight-session", "tamper"])
def test_flow_preview_never_bypasses_authority_boundaries(tmp_path, monkeypatch, change):
    from dataclasses import replace

    from costflow.services import flow_block_cache
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SessionReady,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    initial = _block_envelope(root_authority=True)
    scope = initial.manifest.scope
    target = _block_envelope(root_authority=True, revision="r2", changed=True) if change == "revision" else initial
    if change == "metadata":
        from costflow.services.flow_bucket_hash import bundle_root_context
        from costflow.services.flow_row_store import FlowRowStore

        payload = {**initial.payload, "presentation": {**initial.payload["presentation"],
            "metadata": {**initial.payload["presentation"]["metadata"], "layout_note": "new metadata"}}}
        rows = FlowRowStore(bundle_root_context(initial.payload["rows"].context, payload), initial.payload["rows"])
        target = replace(initial, manifest=replace(initial.manifest, content_hash=rows.bucket_index.root),
                         payload={**payload, "rows": rows})
        assert target.payload["rows"] == initial.payload["rows"]
        assert target.payload["rows"].context != initial.payload["rows"].context
    elif change == "cursor":
        target = replace(initial, manifest=replace(initial.manifest, event_sequence=2))
    elif change == "scope":
        target = _block_envelope(root_authority=True, scope=_scope(project_id="p2"))
    cache = VerifiedSnapshotStore(tmp_path / "boundary.sqlite", protector=_Protector())
    cache.activate_page(initial)
    adapter = _Adapter([target.manifest], [target])
    runtime = HttpCloudRuntime(adapter, cache=cache, authorized_project_ids=("p1", "p2"))
    reads = []
    read = flow_block_cache.read
    monkeypatch.setattr(flow_block_cache, "read", lambda *a, **k: (reads.append(1), read(*a, **k))[1])
    with runtime.snapshot_load_cycle():
        preview = runtime.load_last_known_snapshot(scope)
        assert runtime.peek_verified_snapshot(scope) is None
        if change == "cycle-ended":
            pass
        else:
            if change == "event":
                runtime.invalidate_snapshot(scope)
            elif change == "session":
                monkeypatch.setattr(adapter, "ensure_session_ready", lambda: SessionReady("u1", "s2", True))
            elif change == "permissions":
                runtime._authorized_project_ids = ("p2",)
            elif change == "tamper":
                preview.payload["rows"] = _block_envelope(root_authority=True, changed=True).payload["rows"]
            elif change == "inflight-session":
                def manifest(_scope):
                    monkeypatch.setattr(adapter, "ensure_session_ready", lambda: SessionReady("u1", "s2", True))
                    return initial.manifest
                monkeypatch.setattr(adapter, "fetch_snapshot_manifest", manifest)
            elif change == "inflight-event":
                def manifest(_scope):
                    runtime.invalidate_snapshot(scope)
                    return replace(initial.manifest)
                monkeypatch.setattr(adapter, "fetch_snapshot_manifest", manifest)
            if change in {"permissions", "inflight-event", "inflight-session", "tamper"}:
                with pytest.raises(SnapshotVerificationError):
                    runtime.load_authoritative_snapshot(scope)
                assert runtime.peek_verified_snapshot(scope) is None
                return
            current = runtime.load_authoritative_snapshot(target.manifest.scope)
            assert current.manifest == target.manifest
            assert current.payload["rows"] is not preview.payload["rows"]
            return
    current = runtime.load_authoritative_snapshot(scope)
    assert len(reads) == 2 and current.payload["rows"] is not preview.payload["rows"]


@pytest.mark.parametrize("fault", ["legacy_authority", "legacy_footer", "payload_algorithm"])
def test_versioned_flow_runtime_rejects_algorithm_downgrade(fault):
    from dataclasses import replace

    from costflow.services.cloud_runtime import (
        SnapshotVerificationError,
        _verify_snapshot,
        canonical_snapshot_content_hash,
    )

    envelope = _block_envelope(root_authority=True, template_hash=True)
    if fault == "legacy_authority":
        envelope = replace(envelope, manifest=replace(envelope.manifest,
            content_hash_schema="snapshot_canonical.v1", content_hash=canonical_snapshot_content_hash(envelope.payload)))
    elif fault == "legacy_footer":
        footer = {**envelope.manifest.authoritative_footer, "row_content_hash_schema": "flow_row_buckets.v1"}
        envelope = replace(envelope, manifest=replace(envelope.manifest, authoritative_footer=footer))
    else:
        envelope = replace(envelope, payload={**envelope.payload, "row_hash_schema": ""})
    with pytest.raises((SnapshotVerificationError, ValueError)):
        _verify_snapshot(envelope, expected=envelope.manifest)


def test_flow_candidate_rejects_a_concurrently_advanced_disk_event_cursor(tmp_path):
    from costflow.services.cloud_runtime import SnapshotVerificationError, VerifiedSnapshotStore

    cache = VerifiedSnapshotStore(tmp_path / "flow-candidate-event.sqlite", protector=_Protector())
    base = _block_envelope(root_authority=True)
    cache.activate_page(base)
    target = _block_envelope(revision="r2", changed=True, root_authority=True)
    newer = cache.advance_metadata_cursor(base, sequence=2)
    with cache._connect() as conn:
        blocks = conn.execute("SELECT bucket_id,payload FROM verified_flow_blocks ORDER BY bucket_id").fetchall()
    with pytest.raises(SnapshotVerificationError, match="event base changed"):
        cache.commit_flow_candidate(target, base=base)
    assert cache.load_current(base.manifest.scope).manifest == newer.manifest
    with cache._connect() as conn:
        assert conn.execute("SELECT bucket_id,payload FROM verified_flow_blocks ORDER BY bucket_id").fetchall() == blocks


def test_source_preparation_expiry_reports_unavailable_without_full_read(tmp_path, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace

    import costflow.services.cloud_runtime as module
    from costflow.services.scalar_edit_delta import value_hash

    base = _block_envelope(root_authority=True)
    scope = base.manifest.scope
    marker = {"schema_version": "source_flow_prepared.v1", "org_id": scope.org_id,
        "operation_id": "source-operation", "source_key": "speed_lark", "scope_hash": "a" * 64,
        "base_root": base.manifest.content_hash, "preparation_hash": "b" * 64,
        "scope_key": scope.project_id, "project_ids": list(scope.project_ids)}
    identity = "source-flow-prepared:" + value_hash({"org_id": scope.org_id,
        "operation_id": marker["operation_id"], "scope_hash": marker["scope_hash"]})
    payload = {"source_flow_prepared": marker}
    prepared = module.ChangeEvent(2, scope, "2", value_hash(payload), "business-change", payload=payload,
        event_id=identity, audit_id=identity, diagnostics_id=identity, scope_key=scope.project_id,
        operation_id=marker["operation_id"], operation="source_flow_prepared", entity_type="source_rows",
        entity_id="speed_lark", revision_scope="collection")
    progress = replace(prepared, sequence=3, operation="import", payload={}, content_hash=value_hash({}))
    adapter = _Adapter([base.manifest], [base], [[prepared, progress]])
    cache = module.VerifiedSnapshotStore(tmp_path / "source-expiry.sqlite", protector=_Protector())
    runtime = module.HttpCloudRuntime(adapter, cache=cache)
    runtime.load_authoritative_snapshot(scope)
    clock = [0.0]
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    listener = runtime.subscribe_scope_changes(scope, last_event_id=1)
    first = next(listener)
    assert first.event_type == "snapshot_pending" and first.publication_pending_code == "source_flow_preparing"
    clock[0] = 5.01
    expired = next(listener)
    assert expired.event_type == "snapshot_unavailable" and expired.publication_pending_code == "source_flow_timeout"
    assert (adapter.manifest_calls, adapter.snapshot_calls) == (1, 1)
    assert runtime.peek_verified_snapshot(scope) is None
    assert cache.load_current(scope).manifest == base.manifest
    listener.close()


@pytest.mark.parametrize("status,code,root_authority,accepted", [
    (404, "runtime_flow_manifest_missing", True, True),
    (404, "runtime_flow_manifest_missing", False, False),
    (403, "runtime_flow_manifest_missing", True, False),
    (404, "other_missing", True, False),
])
def test_missing_flow_manifest_bootstraps_only_verified_root(tmp_path, status, code, root_authority, accepted):
    from costflow.services import cloud_runtime

    envelope = _block_envelope(root_authority=root_authority)

    class BootstrapAdapter(_Adapter):
        atomic_calls = 0

        def fetch_snapshot_manifest(self, scope):
            error = cloud_runtime.CloudRuntimeError("manifest unavailable")
            error.status_code, error.code = status, code
            raise error

        def fetch_authoritative_snapshot(self, scope):
            self.atomic_calls += 1
            assert scope == envelope.manifest.scope
            return envelope

    adapter = BootstrapAdapter([], [])
    cache = cloud_runtime.VerifiedSnapshotStore(tmp_path / "bootstrap.sqlite", protector=_Protector())
    runtime = cloud_runtime.HttpCloudRuntime(adapter, cache=cache)
    if accepted:
        loaded = runtime.load_authoritative_snapshot(envelope.manifest.scope)
        assert loaded.manifest == envelope.manifest
        assert cache.load_current(envelope.manifest.scope).payload == envelope.payload
    else:
        with pytest.raises(cloud_runtime.CloudRuntimeError):
            runtime.load_authoritative_snapshot(envelope.manifest.scope)
        assert cache.load_current(envelope.manifest.scope) is None
    assert adapter.atomic_calls == int(status == 404 and code == "runtime_flow_manifest_missing")
    assert adapter.snapshot_calls == 0


def test_flow_root_runtime_and_reopened_cache_never_use_legacy_snapshot_hash(tmp_path, monkeypatch):
    from costflow.services import cloud_runtime

    envelope = _block_envelope(root_authority=True)
    path = tmp_path / "root-runtime.sqlite"
    cache = cloud_runtime.VerifiedSnapshotStore(path, protector=_Protector())
    adapter = _Adapter([envelope.manifest], [envelope])
    runtime = cloud_runtime.HttpCloudRuntime(adapter, cache=cache)

    def no_legacy_hash(*args, **kwargs):
        raise AssertionError("FLOW root verification re-encoded the complete legacy snapshot")

    monkeypatch.setattr(cloud_runtime, "canonical_snapshot_content_hash", no_legacy_hash)
    loaded = runtime.load_authoritative_snapshot(envelope.manifest.scope)
    reopened = cloud_runtime.VerifiedSnapshotStore(path, protector=_Protector()).load(envelope.manifest)
    assert reopened is not None and reopened.payload == loaded.payload
    calls = adapter.manifest_calls, adapter.snapshot_calls
    warm = runtime.load_cached_complete_snapshot(envelope.manifest.scope)
    assert warm.payload["rows"] is loaded.payload["rows"]
    assert (adapter.manifest_calls, adapter.snapshot_calls) == calls


@pytest.mark.parametrize("root_authority", [False, True])
def test_flow_cache_manifest_preserves_hash_protocol_without_decrypting(tmp_path, monkeypatch, root_authority):
    from costflow.services.cloud_runtime import VerifiedSnapshotStore

    envelope = _block_envelope(root_authority=root_authority)
    cache = VerifiedSnapshotStore(tmp_path / "manifest.sqlite", protector=_Protector())
    cache.activate_page(envelope)
    with monkeypatch.context() as guard:
        guard.setattr(cache, "_decode_stored_payload", lambda *a: pytest.fail("manifest decrypted complete FLOW"))
        manifest = cache.current_manifest(envelope.manifest.scope)
    assert manifest == envelope.manifest
    assert cache.load(manifest).payload == envelope.payload
    assert cache.load_current(manifest.scope).manifest == manifest


@pytest.mark.parametrize("entity_type", ["source_metadata", "edit_history"])
def test_flow_root_metadata_sse_retains_disk_cursor_without_rewriting_rows(tmp_path, monkeypatch, entity_type):
    from dataclasses import replace

    from costflow.services import cloud_runtime

    envelope = _block_envelope(root_authority=True)
    scope = envelope.manifest.scope
    event = cloud_runtime.ChangeEvent(sequence=2, scope=scope, revision="metadata-2",
        content_hash="metadata-hash", event_type="mutation", entity_type=entity_type,
        payload={"updated_at": "2026-09-14T00:00:00Z"})
    stop = threading.Event()
    adapter = _Adapter([envelope.manifest], [envelope], [[event, event, replace(event, sequence=3)]])
    path = tmp_path / "metadata-root.sqlite"
    cache = cloud_runtime.VerifiedSnapshotStore(path, protector=_Protector())
    runtime = cloud_runtime.HttpCloudRuntime(adapter, cache=cache)
    loaded = runtime.load_authoritative_snapshot(scope)
    calls = adapter.manifest_calls, adapter.snapshot_calls
    with cache._connect() as conn:
        before = [tuple(row) for row in conn.execute("SELECT bucket_id,payload FROM verified_flow_blocks ORDER BY bucket_id")]

    def no_whole_table(*args, **kwargs):
        pytest.fail("metadata event rewrote or rehashed complete FLOW")

    with monkeypatch.context() as guard:
        guard.setattr(cache._protector, "protect", no_whole_table)
        guard.setattr(runtime, "_ensure_flow_content_inventory", no_whole_table)
        guard.setattr(cloud_runtime, "canonical_snapshot_content_hash", no_whole_table)
        stream = runtime.subscribe_scope_changes(scope, last_event_id=1, stop_event=stop)
        try:
            assert next(stream) == event
            assert next(stream).sequence == 3  # Duplicate sequence 2 is ignored.
            stop.set()
            assert list(stream) == []
            warm = runtime.load_cached_complete_snapshot(scope)
        finally:
            stream.close()
    assert warm.manifest == replace(envelope.manifest, event_sequence=3)
    assert warm.payload["rows"] is loaded.payload["rows"]
    assert (adapter.manifest_calls, adapter.snapshot_calls) == calls
    reopened = cloud_runtime.VerifiedSnapshotStore(path, protector=_Protector()).load_current(scope)
    assert reopened is not None and reopened.manifest == warm.manifest
    assert reopened.payload == loaded.payload
    with cache._connect() as conn:
        assert [tuple(row) for row in conn.execute("SELECT bucket_id,payload FROM verified_flow_blocks ORDER BY bucket_id")] == before


@pytest.mark.parametrize("root_authority", [False, True])
def test_stale_flow_manifest_never_evicts_newer_metadata_cursor(tmp_path, monkeypatch, root_authority):
    from costflow.services.cloud_runtime import VerifiedSnapshotStore

    envelope = _block_envelope(root_authority=root_authority)
    cache = VerifiedSnapshotStore(tmp_path / "cursor-race.sqlite", protector=_Protector())
    cache.activate_page(envelope)
    updated = cache.advance_metadata_cursor(envelope, sequence=2)
    with monkeypatch.context() as guard:
        guard.setattr(cache, "_decode_stored_payload", lambda *a: pytest.fail("stale manifest decrypted current FLOW"))
        assert cache.load(envelope.manifest) is None
    assert cache.current_manifest(updated.manifest.scope) == updated.manifest
    assert cache.load(updated.manifest).payload == envelope.payload


@pytest.mark.parametrize("boundary", ["invalidated", "unapplied_event", "other_account", "closed"])
def test_flow_root_metadata_does_not_bless_unverified_base(tmp_path, boundary):
    from dataclasses import replace

    from costflow.services import cloud_runtime

    envelope = _block_envelope(root_authority=True)
    scope = envelope.manifest.scope
    cache = cloud_runtime.VerifiedSnapshotStore(tmp_path / "metadata-boundary.sqlite", protector=_Protector())
    runtime = cloud_runtime.HttpCloudRuntime(_Adapter([envelope.manifest], [envelope]), cache=cache)
    loaded = runtime.load_authoritative_snapshot(scope)
    observed = 1
    if boundary == "invalidated":
        runtime._mark_all_scopes_invalidated()
    elif boundary == "unapplied_event":
        observed = 2
    elif boundary == "other_account":
        scope = replace(scope, account_id="another-account")
    else:
        runtime.close()
    event = cloud_runtime.ChangeEvent(sequence=3, scope=scope, revision="metadata-3",
        content_hash="metadata", entity_type="source_metadata", event_type="mutation", payload={})
    runtime._retain_metadata_cursor(scope, event, observed)
    assert cache.current_manifest(envelope.manifest.scope) == loaded.manifest
    assert cache.load_current(envelope.manifest.scope).payload == loaded.payload


@pytest.mark.parametrize("fault", ["hash", "scope", "revision", "view", "mutable", "metadata", "paging", "malformed", "partial"])
def test_flow_root_cache_rejects_unbound_envelope_before_replacing_current(tmp_path, fault):
    from dataclasses import replace

    from costflow.services.cloud_runtime import (
        SnapshotEnvelope,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    cache = VerifiedSnapshotStore(tmp_path / "root-rejection.sqlite", protector=_Protector())
    original = _block_envelope(root_authority=True)
    cache.activate_page(original)
    manifest, payload = original.manifest, dict(original.payload)
    if fault == "hash":
        manifest = replace(manifest, content_hash="0" * 64)
    elif fault == "scope":
        manifest = replace(manifest, scope=replace(manifest.scope, project_id="other"))
    elif fault == "revision":
        manifest = replace(manifest, revision="other")
    elif fault == "view":
        manifest = replace(manifest, scope=replace(manifest.scope, view_key="metrics"))
    elif fault == "mutable":
        payload["rows"] = list(payload["rows"])
    elif fault == "metadata":
        payload["candidate_sources"] = {"changed": True}
    elif fault == "paging":
        payload["paging"] = {**payload["paging"], "logical_hash": "wrong"}
    elif fault == "malformed":
        payload["paging"] = ["not a mapping"]
    else:
        manifest = replace(manifest, next_cursor="next")
    with pytest.raises(SnapshotVerificationError):
        cache._activate_verified_envelope(SnapshotEnvelope(manifest, payload))
    assert cache.load(original.manifest).payload == original.payload


@pytest.mark.parametrize("root_authority", [False, True])
def test_flow_block_cache_transaction_failure_preserves_old_head_and_blocks(tmp_path, root_authority):
    from costflow.services.cloud_runtime import VerifiedSnapshotStore

    cache = VerifiedSnapshotStore(tmp_path / "rollback.sqlite", protector=_Protector())
    first = _block_envelope(root_authority=root_authority)
    cache.activate_page(first)
    with cache._connect() as conn:
        conn.execute("CREATE TRIGGER fail_head BEFORE INSERT ON verified_snapshots BEGIN SELECT RAISE(ABORT,'injected'); END")
        blocks = [tuple(row) for row in conn.execute("SELECT * FROM verified_flow_blocks ORDER BY bucket_id")]
    with pytest.raises(sqlite3.IntegrityError, match="injected"):
        cache._activate_verified_envelope(_block_envelope(revision="r2", changed=True, root_authority=root_authority),
                                          expected_flow_base_root=first.payload["rows"].bucket_index.root)
    assert cache.load_current(first.manifest.scope).payload == first.payload
    with cache._connect() as conn:
        assert [tuple(row) for row in conn.execute("SELECT * FROM verified_flow_blocks ORDER BY bucket_id")] == blocks


@pytest.mark.parametrize("root_authority", [False, True])
def test_flow_block_cache_rejects_missing_blocks_and_clears_only_own_scope(tmp_path, root_authority):
    from dataclasses import replace

    from costflow.services.cloud_runtime import VerifiedSnapshotStore

    cache = VerifiedSnapshotStore(tmp_path / "isolation.sqlite", protector=_Protector())
    first = _block_envelope(root_authority=root_authority)
    other = _block_envelope(scope=replace(first.manifest.scope, account_id="u2"), root_authority=root_authority)
    cache.activate_page(first)
    cache.activate_page(other)
    cache.clear_scope(first.manifest.scope)
    assert cache.load_current(first.manifest.scope) is None
    assert cache.load(other.manifest).payload == other.payload
    with cache._connect() as conn:
        conn.execute("DELETE FROM verified_flow_blocks WHERE bucket_id=0")
    assert cache.load(other.manifest) is None


@pytest.mark.parametrize("root_authority", [False, True])
def test_flow_block_cache_reopens_with_real_windows_dpapi(tmp_path, root_authority):
    import os

    from costflow.services.cloud_runtime import VerifiedSnapshotStore

    if os.name != "nt":
        pytest.skip("Windows DPAPI integration")
    path = tmp_path / "dpapi-blocks.sqlite"
    cache = VerifiedSnapshotStore(path)
    envelope = _block_envelope(root_authority=root_authority)
    cache.activate_page(envelope)
    reopened = VerifiedSnapshotStore(path)
    assert reopened.load(envelope.manifest).payload == envelope.payload
    with reopened._connect() as conn:
        ciphertext = bytes(conn.execute("SELECT payload FROM verified_flow_blocks LIMIT 1").fetchone()[0])
    assert not ciphertext.startswith(b"protected:")
    assert "rows" in reopened._decode_payload(ciphertext)
    updated = reopened.advance_metadata_cursor(envelope, sequence=2)
    assert reopened.load(envelope.manifest) is None
    restarted = VerifiedSnapshotStore(path)
    assert restarted.current_manifest(envelope.manifest.scope) == updated.manifest
    assert restarted.load_current(envelope.manifest.scope).payload == envelope.payload


def test_production_defaults_use_filed_domain_without_ip_fallback():
    from costflow.services.business_api_client import DEFAULT_BUSINESS_API_URL
    from costflow.services.cloud import DEFAULT_ADMIN_API_URL, DEFAULT_SUPABASE_URL
    from costflow.services.cloud_ai import DEFAULT_GATEWAY_URL

    assert DEFAULT_SUPABASE_URL == "https://api.costflowx.com"
    assert DEFAULT_BUSINESS_API_URL == "https://api.costflowx.com/business-api"
    assert DEFAULT_ADMIN_API_URL == "https://api.costflowx.com/admin-api"
    assert DEFAULT_GATEWAY_URL == "https://api.costflowx.com/ai"
    assert all(
        "124.223.205.189" not in value
        for value in (
            DEFAULT_SUPABASE_URL,
            DEFAULT_BUSINESS_API_URL,
            DEFAULT_ADMIN_API_URL,
            DEFAULT_GATEWAY_URL,
        )
    )


class _Adapter:
    def __init__(self, manifests, snapshots, event_streams=()):
        self.manifests = list(manifests)
        self.snapshots = list(snapshots)
        self.event_streams = list(event_streams)
        self.manifest_calls = 0
        self.snapshot_calls = 0
        self.subscribe_after: list[int] = []

    def ensure_session_ready(self):
        from costflow.services.cloud_runtime import SessionReady

        return SessionReady(user_id="u1", session_id="s1", active=True)

    def fetch_snapshot_manifest(self, scope):
        self.manifest_calls += 1
        value = self.manifests.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    def fetch_snapshot(self, manifest):
        self.snapshot_calls += 1
        value = self.snapshots.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    def submit_mutation(self, command, *, expected_user_id=""):
        raise AssertionError("unused")

    def start_job(self, command):
        raise AssertionError("unused")

    def observe_job(self, job_id):
        raise AssertionError("unused")

    def stream_scope_changes(
        self,
        scope,
        *,
        last_event_id,
        stop_event=None,
        admission_event=None,
    ) -> Iterable:
        self.subscribe_after.append(last_event_id)
        if admission_event is not None:
            admission_event.set()
        stream = self.event_streams.pop(0)
        if isinstance(stream, Exception):
            raise stream
        yield from stream


def _scope(*, project_id="p1", view_key="flow", project_ids=()):
    from costflow.services.cloud_runtime import CloudScope

    return CloudScope(
        account_id="u1",
        org_id="org1",
        project_id=project_id,
        view_key=view_key,
        project_ids=tuple(project_ids),
    )


_WIDGET_UNSET = object()


def _ui_payload(
    values_rows,
    *,
    view_key="flow",
    project_id="p1",
    project_ids=("p1", "p2"),
    widget_payload=_WIDGET_UNSET,
):
    from costflow.services.runtime_presentation import (
        PRESENTATION_CONTRACT_VERSION,
        presentation_contract_payload,
    )

    rows = []
    for index, values in enumerate(values_rows, start=1):
        values = dict(values)
        entity_id = str(values.get("id") or f"row-{index}")
        rows.append(
            {
                "row_key": f"{view_key}:{entity_id}",
                "entity_type": view_key,
                "entity_id": entity_id,
                "row_revision": index,
                "values": values,
                "field_revisions": {},
                "editable_fields": [],
                "field_mutations": {},
                "row_actions": {},
            }
        )
    metadata = (
        {"project_ids": list(project_ids)}
        if project_id == "__org__"
        else {"project_id": project_id}
    )
    if view_key == "flow":
        metadata["authoritative_footer"] = {
            "row_count": len(rows),
            "total_count": len(rows),
        }
    if project_id == "__org__" and not project_ids:
        metadata["scope_catalog_complete"] = True
    presentation = {
        "kind": view_key,
        "source_schema_version": f"{view_key}.v1",
        "metadata": metadata,
        "contract": presentation_contract_payload(view_key),
        "authority_evidence": {
            "source_complete": True,
            "empty_query_complete": not rows,
            "project_row_counts": (
                {value: 0 for value in project_ids}
                if project_id == "__org__"
                else {project_id: len(rows)}
            ),
        },
    }
    if widget_payload is not _WIDGET_UNSET:
        presentation["widget_payload"] = widget_payload
    from costflow.services.cloud_runtime import canonical_preferences_hash

    preferences = {
        "view_key": view_key,
        "preferences": {},
        "revision": "preferences:r1",
    }
    preferences["content_hash"] = canonical_preferences_hash(preferences)
    return {
        "schema_version": "cloud_ui_snapshot.v1",
        "view_key": view_key,
        "complete": True,
        "state": "ready" if rows else "verified_empty",
        "presentation_contract_version": PRESENTATION_CONTRACT_VERSION,
        "missing_requirements": [],
        "total_count": len(rows),
        "projection_revision": f"{view_key}:r1",
        "generated_at": "2026-07-14T00:00:00+00:00",
        "rows": rows,
        "presentation": presentation,
        "preferences": preferences,
    }


def _manifest(revision: str, payload, sequence: int, *, scope=None):
    from costflow.services.cloud_runtime import SnapshotManifest, canonical_snapshot_content_hash

    content_hash = canonical_snapshot_content_hash(payload)
    paging = dict(payload.get("paging") or {})
    presentation = payload.get("presentation") or {}
    metadata = presentation.get("metadata") or {}
    footer = metadata.get("authoritative_footer") if isinstance(metadata, dict) else None
    if scope is None or (scope is not None and scope.view_key == "flow"):
        footer = footer or {
            "row_count": len(payload.get("rows") or ()),
            "total_count": int(paging.get("total_count") or len(payload.get("rows") or ())),
        }
    return SnapshotManifest(
        scope=scope or _scope(),
        revision=revision,
        content_hash=content_hash,
        event_sequence=sequence,
        state=str(payload["state"]),
        presentation_contract_version=str(payload["presentation_contract_version"]),
        missing_requirements=tuple(payload["missing_requirements"]),
        total_count=int(paging.get("total_count") or len(payload.get("rows") or ())),
        full_content_hash=str(paging.get("full_content_hash") or content_hash),
        logical_hash=str(paging.get("logical_hash") or content_hash),
        next_cursor=str(paging.get("next_cursor") or ""),
        authoritative_footer=dict(footer or {}),
    )


def _envelope(manifest, payload):
    from costflow.services.cloud_runtime import SnapshotEnvelope

    return SnapshotEnvelope(manifest=manifest, payload=payload)


def test_source_status_reads_small_snapshot_without_business_record_catchup(tmp_path, monkeypatch):
    from costflow.services.cloud_runtime import HttpCloudRuntime, VerifiedSnapshotStore

    scope = _scope(project_id="__org__", view_key="source_metadata")
    data = _ui_payload([{"source_key": "payment"}], project_id="__org__", view_key="source_metadata")
    manifest = _manifest("r1", data, 1, scope=scope)
    adapter = _Adapter([manifest], [_envelope(manifest, data)])
    runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / "status.sqlite", protector=_Protector()))
    monkeypatch.setattr(runtime, "_uses_packaged_database", lambda _: True)
    for method in ("_read_packaged_edition", "_read_cloud_changes", "_schedule_business_records"):
        monkeypatch.setattr(runtime, method, lambda *args: pytest.fail("status opened the business records path"))
    try:
        assert runtime.load_authoritative_snapshot(scope).payload == data
        assert (adapter.manifest_calls, adapter.snapshot_calls) == (1, 1)
    finally:
        runtime.close()


@pytest.mark.parametrize("online", (True, False))
def test_record_catchup_starts_after_foreground_read(tmp_path, monkeypatch, online):
    from costflow.services.cloud_runtime import (
        CloudRuntimeError,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
    )

    scope = _scope(view_key="project_info")
    data = _ui_payload([{"project_name": "Current"}], view_key="project_info")
    manifest = _manifest("r1", data, 1, scope=scope)
    adapter = _Adapter([manifest if online else CloudRuntimeError("offline")], [_envelope(manifest, data)])
    runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / "foreground.sqlite", protector=_Protector()))
    scheduled = []
    monkeypatch.setattr(runtime, "_schedule_business_records",
                        lambda given: scheduled.append((given, adapter.manifest_calls, adapter.snapshot_calls)))
    try:
        if online:
            assert runtime.load_authoritative_snapshot(scope).manifest == manifest
        else:
            with pytest.raises(CloudRuntimeError):
                runtime.load_authoritative_snapshot(scope)
        assert scheduled == [(scope, 1, int(online))]
    finally:
        runtime.close()


def test_retained_ui_generation_respects_runtime_invalidation_without_io(tmp_path):
    from costflow.services.cloud_runtime import HttpCloudRuntime, VerifiedSnapshotStore

    scope = _scope(view_key="project_info")
    first = _ui_payload([{"project_name": "Before"}], view_key="project_info")
    second = _ui_payload([{"project_name": "After"}], view_key="project_info")
    m1, m2 = _manifest("r1", first, 1, scope=scope), _manifest("r2", second, 2, scope=scope)
    adapter = _Adapter([m1, m2], [_envelope(m1, first), _envelope(m2, second)])
    runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / "views.sqlite"))
    old = runtime.load_authoritative_snapshot(scope).manifest
    assert runtime.is_view_snapshot_current(old)
    runtime.invalidate_snapshot(scope)
    assert not runtime.is_view_snapshot_current(old)
    assert (adapter.manifest_calls, adapter.snapshot_calls) == (1, 1)
    new = runtime.load_authoritative_snapshot(scope).manifest
    assert runtime.is_view_snapshot_current(new)
    assert not runtime.is_view_snapshot_current(old)
    assert (adapter.manifest_calls, adapter.snapshot_calls) == (2, 2)


def test_verified_warm_cache_is_usable_until_runtime_scope_invalidation(tmp_path):
    from costflow.services.cloud_runtime import (
        CloudRuntimeError,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
    )

    payload_v1 = _ui_payload([{"id": "1", "amount": "10"}])
    payload_v2 = _ui_payload([{"id": "1", "amount": "20"}])
    m1 = _manifest("r1", payload_v1, 1)
    m2 = _manifest("r2", payload_v2, 2)
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())

    first = HttpCloudRuntime(_Adapter([m1], [_envelope(m1, payload_v1)]), cache=store)
    assert first.load_authoritative_snapshot(_scope()).payload == payload_v1

    offline_adapter = _Adapter([CloudRuntimeError("manifest unavailable")], [])
    offline = HttpCloudRuntime(offline_adapter, cache=store)
    with pytest.raises(CloudRuntimeError, match="manifest unavailable"):
        offline.load_authoritative_snapshot(_scope())
    assert offline_adapter.manifest_calls == 1
    assert store.load(m1).payload == payload_v1

    failed_upgrade = HttpCloudRuntime(
        _Adapter([m2], [CloudRuntimeError("download interrupted")]), cache=store
    )
    failed_upgrade._mark_scope_invalidated(_scope())
    with pytest.raises(CloudRuntimeError, match="download interrupted"):
        failed_upgrade.load_authoritative_snapshot(_scope())
    assert store.load(m1) is not None
    assert store.load(m2) is None

    upgraded = HttpCloudRuntime(_Adapter([m2], [_envelope(m2, payload_v2)]), cache=store)
    upgraded._mark_scope_invalidated(_scope())
    assert upgraded.load_authoritative_snapshot(_scope()).payload == payload_v2
    assert store.load(m1) is None
    assert store.load(m2) is not None


def test_runtime_verified_cache_path_avoids_duplicate_verification_but_direct_activate_stays_strict(
    tmp_path,
    monkeypatch,
):
    from costflow.services import cloud_runtime
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    payload = _ui_payload([{"id": "1", "amount": "10"}])
    manifest = _manifest("r1", payload, 1)
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    original_verify = cloud_runtime._verify_snapshot
    verified: list[str] = []

    def counted_verify(envelope, *, expected):
        verified.append(envelope.manifest.revision)
        return original_verify(envelope, expected=expected)

    monkeypatch.setattr(cloud_runtime, "_verify_snapshot", counted_verify)

    runtime = HttpCloudRuntime(
        _Adapter([manifest], [_envelope(manifest, payload)]),
        cache=store,
    )
    assert runtime.load_authoritative_snapshot(_scope()).payload == payload
    assert verified == ["r1"]

    tampered_payload = json.loads(json.dumps(payload))
    tampered_payload["rows"][0]["values"]["amount"] = "999"
    with pytest.raises(SnapshotVerificationError, match="content hash"):
        store.activate(_envelope(manifest, tampered_payload))
    assert verified == ["r1", "r1"]


def test_verified_snapshot_store_compresses_protected_payload_and_roundtrips(tmp_path):
    from costflow.services import cloud_runtime
    from costflow.services.cloud_runtime import VerifiedSnapshotStore

    payload = _ui_payload(
        [{"id": str(index), "memo": "repeated-value" * 20} for index in range(50)]
    )
    manifest = _manifest("r-compressed", payload, 3)
    protector = _Protector()
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=protector)

    store.activate(_envelope(manifest, payload))

    with sqlite3.connect(store.path) as conn:
        protected = bytes(conn.execute("SELECT payload FROM verified_snapshots").fetchone()[0])
    encoded = protector.unprotect(protected)
    assert encoded.startswith(cloud_runtime._SNAPSHOT_CACHE_ZLIB_PREFIX)
    compressed = encoded[len(cloud_runtime._SNAPSHOT_CACHE_ZLIB_PREFIX) :]
    canonical = cloud_runtime._canonical_json(payload).encode("utf-8")
    assert zlib.decompress(compressed) == canonical
    assert len(compressed) < len(canonical)
    assert store.load(manifest).payload == payload


def test_verified_snapshot_store_rejects_legacy_payload_without_presentation_contract(
    tmp_path,
):
    from costflow.services import cloud_runtime
    from costflow.services.cloud_runtime import VerifiedSnapshotStore

    payload = _ui_payload([{"id": "legacy", "amount": "10"}])
    manifest = _manifest("r-legacy", payload, 4)
    protector = _Protector()
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=protector)
    protected = protector.protect(cloud_runtime._canonical_json(payload).encode("utf-8"))
    with sqlite3.connect(store.path) as conn:
        conn.execute(
            """
            INSERT INTO verified_snapshots(
                cache_key, scope_key, revision, content_hash,
                event_sequence, payload, activated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cloud_runtime._cache_key(manifest),
                cloud_runtime._scope_key(manifest.scope),
                manifest.revision,
                manifest.content_hash,
                manifest.event_sequence,
                protected,
                1.0,
            ),
        )

    assert store.load(manifest) is None
    with sqlite3.connect(store.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM verified_snapshots").fetchone()[0] == 0


def test_verified_snapshot_store_rejects_and_removes_corrupt_compressed_payload(tmp_path):
    from costflow.services import cloud_runtime
    from costflow.services.cloud_runtime import VerifiedSnapshotStore

    payload = _ui_payload([{"id": "corrupt"}])
    manifest = _manifest("r-corrupt", payload, 5)
    protector = _Protector()
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=protector)
    corrupt = protector.protect(cloud_runtime._SNAPSHOT_CACHE_ZLIB_PREFIX + b"not-zlib")
    with sqlite3.connect(store.path) as conn:
        conn.execute(
            """
            INSERT INTO verified_snapshots(
                cache_key, scope_key, revision, content_hash,
                event_sequence, payload, activated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cloud_runtime._cache_key(manifest),
                cloud_runtime._scope_key(manifest.scope),
                manifest.revision,
                manifest.content_hash,
                manifest.event_sequence,
                corrupt,
                1.0,
            ),
        )

    assert store.load(manifest) is None
    with sqlite3.connect(store.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM verified_snapshots").fetchone()[0] == 0


def test_verified_snapshot_store_failed_replacement_keeps_previous_revision(tmp_path):
    from costflow.services.cloud_runtime import VerifiedSnapshotStore

    payload_v1 = _ui_payload([{"id": "1", "amount": "10"}])
    payload_v2 = _ui_payload([{"id": "1", "amount": "20"}])
    manifest_v1 = _manifest("r1", payload_v1, 1)
    manifest_v2 = _manifest("r2", payload_v2, 2)
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    store.activate(_envelope(manifest_v1, payload_v1))
    with sqlite3.connect(store.path) as conn:
        conn.execute(
            """
            CREATE TRIGGER reject_r2 BEFORE INSERT ON verified_snapshots
            WHEN NEW.revision = 'r2'
            BEGIN
                SELECT RAISE(ABORT, 'forced replacement failure');
            END
            """
        )

    with pytest.raises(sqlite3.IntegrityError, match="forced replacement failure"):
        store.activate(_envelope(manifest_v2, payload_v2))

    assert store.load(manifest_v1).payload == payload_v1
    assert store.load(manifest_v2) is None


def test_verified_snapshot_store_closes_constructor_connection(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from costflow.services import cloud_runtime
    from costflow.services.cloud_runtime import VerifiedSnapshotStore

    connection = MagicMock()
    connection.__enter__.return_value = connection
    monkeypatch.setattr(cloud_runtime.sqlite3, "connect", MagicMock(return_value=connection))

    VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())

    connection.close.assert_called_once_with()


def test_matching_verified_cache_revalidates_manifest_without_redownloading_payload(tmp_path):
    from costflow.services.cloud_runtime import HttpCloudRuntime, VerifiedSnapshotStore

    scope = _scope(view_key="cost_summary")
    payload = _ui_payload([{"id": "1"}], view_key="cost_summary")
    manifest = _manifest("r1", payload, 7, scope=scope)
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    store.activate(_envelope(manifest, payload))
    adapter = _Adapter([manifest, manifest], [])

    runtime = HttpCloudRuntime(adapter, cache=store)
    result = runtime.load_authoritative_snapshot(scope)
    revisited = runtime.load_authoritative_snapshot(scope)
    revalidated = runtime.revalidate_authoritative_snapshot(scope)

    assert result.payload == payload
    assert revisited.payload == payload
    assert revalidated.payload == payload
    assert adapter.manifest_calls == 2
    assert adapter.snapshot_calls == 0


def test_nonterminal_snapshot_is_revalidated_online_on_retry(tmp_path):
    from costflow.services.cloud_runtime import HttpCloudRuntime, VerifiedSnapshotStore

    incomplete = _ui_payload([])
    incomplete["complete"] = False
    incomplete["state"] = "incomplete"
    incomplete["missing_requirements"] = ["source.incomplete"]
    incomplete["presentation"]["authority_evidence"] = {
        "source_complete": False,
        "empty_query_complete": False,
    }
    incomplete_manifest = _manifest("r-building", incomplete, 1)
    ready = _ui_payload([{"id": "row-1", "flow_detail": "Ready"}])
    ready_manifest = _manifest("r-ready", ready, 1)
    adapter = _Adapter(
        [incomplete_manifest, ready_manifest],
        [_envelope(incomplete_manifest, incomplete), _envelope(ready_manifest, ready)],
    )
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "retry.sqlite", protector=_Protector()),
    )

    first = runtime.load_authoritative_snapshot(_scope())
    second = runtime.load_authoritative_snapshot(_scope())

    assert first.manifest.state == "incomplete"
    assert second.manifest.state == "ready"
    assert adapter.manifest_calls == adapter.snapshot_calls == 2


def test_incomplete_successor_keeps_complete_disk_edition_after_restart(tmp_path):
    from costflow.services.cloud_runtime import (
        CloudRuntimeError,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
    )

    scope = _scope()
    complete = _ui_payload([{"id": "kept", "flow_detail": "Readable offline"}])
    ready = _manifest("r1", complete, 1)
    incomplete = _ui_payload([])
    incomplete.update(complete=False, state="incomplete", missing_requirements=["source.incomplete"])
    successor = _manifest("r2", incomplete, 2)
    adapter = _Adapter([ready, successor], [_envelope(ready, complete)])
    path = tmp_path / "offline.sqlite"
    runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(path, protector=_Protector()))
    runtime.load_authoritative_snapshot(scope)
    with pytest.raises(CloudRuntimeError) as pending:
        runtime.revalidate_authoritative_snapshot(scope)
    assert pending.value.code == "runtime_snapshot_pending"
    assert adapter.snapshot_calls == 1

    offline = _Adapter([], [])
    relaunched = HttpCloudRuntime(offline, cache=VerifiedSnapshotStore(path, protector=_Protector()))
    assert relaunched.load_last_known_snapshot(scope).payload == complete
    assert offline.manifest_calls == offline.snapshot_calls == 0


def test_unchanged_nonterminal_snapshot_reuses_verified_memory_after_manifest_check(tmp_path):
    from costflow.services.cloud_runtime import HttpCloudRuntime, VerifiedSnapshotStore

    incomplete = _ui_payload([{"id": "row-1", "flow_detail": "Verified partial"}])
    incomplete["complete"] = False
    incomplete["state"] = "incomplete"
    incomplete["missing_requirements"] = ["source.projection_coverage"]
    incomplete["presentation"]["authority_evidence"] = {
        "source_complete": False,
        "empty_query_complete": False,
    }
    manifest = _manifest("r-incomplete", incomplete, 1)
    adapter = _Adapter(
        [manifest, manifest],
        [_envelope(manifest, incomplete)],
    )
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "partial.sqlite", protector=_Protector()),
    )

    first = runtime.load_authoritative_snapshot(_scope())
    second = runtime.load_authoritative_snapshot(_scope())

    assert first.payload == second.payload == incomplete
    assert adapter.manifest_calls == 2
    assert adapter.snapshot_calls == 1


def test_flow_snapshot_rejects_an_empty_first_page_for_a_nonempty_result(tmp_path):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    payload = _ui_payload([])
    payload["state"] = "ready"
    payload["total_count"] = 1
    payload["presentation"]["authority_evidence"]["empty_query_complete"] = False
    payload["paging"] = {
        "cursor": "",
        "next_cursor": "next",
        "has_more": True,
        "page_count": 0,
        "total_count": 1,
        "logical_hash": "logical",
        "base_total_count": 1,
        "base_logical_hash": "logical",
        "query_hash": "",
        "full_content_hash": "full",
        "result_content_hash": "full",
    }
    manifest = _manifest("r1", payload, 1)
    runtime = HttpCloudRuntime(
        _Adapter([manifest], [_envelope(manifest, payload)]),
        cache=VerifiedSnapshotStore(tmp_path / "empty-first-page.sqlite", protector=_Protector()),
    )

    with pytest.raises(SnapshotVerificationError, match="paging identity"):
        runtime.load_authoritative_snapshot(_scope())


def test_flow_snapshot_rejects_footer_that_differs_from_online_manifest(tmp_path):
    from dataclasses import replace

    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    payload = _ui_payload([{"id": "row-1", "flow_detail": "Ready"}])
    online = replace(_manifest("r1", payload, 1), authoritative_footer={"amount": 10})
    downloaded = replace(online, authoritative_footer={"amount": 11})
    runtime = HttpCloudRuntime(
        _Adapter([online], [_envelope(downloaded, payload)]),
        cache=VerifiedSnapshotStore(tmp_path / "footer-mismatch.sqlite", protector=_Protector()),
    )

    with pytest.raises(SnapshotVerificationError, match="manifest mismatch"):
        runtime.load_authoritative_snapshot(_scope())


def test_atomic_flow_snapshot_rejects_missing_manifest_footer(tmp_path):
    from dataclasses import replace

    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    stale_payload = _ui_payload([{"id": "row-1", "flow_detail": "stale"}])
    fresh_payload = _ui_payload([{"id": "row-1", "flow_detail": "fresh"}])
    stale_manifest = _manifest("r1", stale_payload, 1)
    malformed_manifest = replace(
        _manifest("r2", fresh_payload, 2),
        authoritative_footer={},
    )

    class RacingAdapter(_Adapter):
        def fetch_authoritative_snapshot(self, scope):
            assert scope == _scope()
            return _envelope(malformed_manifest, fresh_payload)

    runtime = HttpCloudRuntime(
        RacingAdapter([stale_manifest], [_envelope(malformed_manifest, fresh_payload)]),
        cache=VerifiedSnapshotStore(tmp_path / "missing-footer.sqlite", protector=_Protector()),
    )

    with pytest.raises(SnapshotVerificationError, match="footer|identity"):
        runtime.load_authoritative_snapshot(_scope())


def test_manifest_download_race_recovers_through_atomic_snapshot_endpoint(tmp_path):
    from costflow.services.cloud_runtime import HttpCloudRuntime, VerifiedSnapshotStore

    stale_payload = _ui_payload([{"id": "row-1", "flow_detail": "stale"}])
    fresh_payload = _ui_payload([{"id": "row-1", "flow_detail": "fresh"}])
    stale_manifest = _manifest("r1", stale_payload, 1)
    fresh_manifest = _manifest("r2", fresh_payload, 2)

    class RacingAdapter(_Adapter):
        atomic_calls = 0

        def fetch_authoritative_snapshot(self, scope):
            self.atomic_calls += 1
            assert scope == _scope()
            return _envelope(fresh_manifest, fresh_payload)

    adapter = RacingAdapter(
        [stale_manifest],
        [_envelope(fresh_manifest, fresh_payload)],
    )
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "race.sqlite", protector=_Protector()),
    )

    loaded = runtime.load_authoritative_snapshot(_scope())

    assert loaded.manifest == fresh_manifest
    assert loaded.payload == fresh_payload
    assert adapter.atomic_calls == 1


def test_manifest_download_race_preserves_atomic_flow_footer(tmp_path):
    from dataclasses import replace

    from costflow.services.cloud_runtime import HttpCloudRuntime, VerifiedSnapshotStore

    stale_payload = _ui_payload([{"id": "row-1", "flow_detail": "stale"}])
    fresh_payload = _ui_payload([{"id": "row-1", "flow_detail": "fresh"}])
    footer = {"amount": "123.45", "row_count": 1}
    fresh_payload["presentation"]["metadata"]["authoritative_footer"] = footer
    stale_manifest = _manifest("r1", stale_payload, 1)
    fresh_manifest = replace(
        _manifest("r2", fresh_payload, 2),
        authoritative_footer=footer,
    )

    class RacingAdapter(_Adapter):
        def fetch_authoritative_snapshot(self, scope):
            assert scope == _scope()
            return _envelope(fresh_manifest, fresh_payload)

    runtime = HttpCloudRuntime(
        RacingAdapter(
            [stale_manifest],
            [_envelope(fresh_manifest, fresh_payload)],
        ),
        cache=VerifiedSnapshotStore(
            tmp_path / "race-footer.sqlite",
            protector=_Protector(),
        ),
    )

    loaded = runtime.load_authoritative_snapshot(_scope())

    assert loaded.manifest.authoritative_footer == footer
    assert loaded.payload["presentation"]["metadata"]["authoritative_footer"] == footer


@pytest.mark.parametrize(
    "case",
    [
        "schema_version",
        "view_key",
        "complete",
        "projection_revision",
        "rows",
        "presentation",
        "presentation_kind",
        "source_schema_version",
        "metadata",
        "project_identity",
        "preferences",
        "preferences_hash",
    ],
)
def test_ui_snapshot_contract_fails_closed_before_cache_activation(tmp_path, case):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    payload = _ui_payload([{"id": "1", "amount": "10"}])
    if case == "schema_version":
        payload["schema_version"] = "generic_rows.v1"
    elif case == "view_key":
        payload["view_key"] = "supplier"
    elif case == "complete":
        payload["complete"] = False
    elif case == "projection_revision":
        payload["projection_revision"] = ""
    elif case == "rows":
        payload["rows"] = [{"id": "generic-row"}]
    elif case == "presentation":
        payload["presentation"] = []
    elif case == "presentation_kind":
        payload["presentation"]["kind"] = "supplier"
    elif case == "source_schema_version":
        payload["presentation"]["source_schema_version"] = ""
    elif case == "metadata":
        payload["presentation"]["metadata"] = []
    elif case == "project_identity":
        payload["presentation"]["metadata"]["project_id"] = "p2"
    elif case == "preferences":
        payload["preferences"] = {}
    elif case == "preferences_hash":
        payload["preferences"]["content_hash"] = "forged"
    manifest = _manifest("r-invalid", payload, 1)
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    runtime = HttpCloudRuntime(
        _Adapter([manifest], [_envelope(manifest, payload)]),
        cache=store,
    )

    with pytest.raises(SnapshotVerificationError):
        runtime.load_authoritative_snapshot(_scope())

    assert store.load(manifest) is None


def test_ui_snapshot_accepts_zero_revision_for_empty_cloud_preferences(tmp_path) -> None:
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        VerifiedSnapshotStore,
        canonical_preferences_hash,
    )

    payload = _ui_payload([{"id": "1", "amount": "10"}])
    payload["preferences"]["revision"] = 0
    payload["preferences"]["content_hash"] = canonical_preferences_hash(payload["preferences"])
    manifest = _manifest("r-no-preferences", payload, 1)
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    runtime = HttpCloudRuntime(
        _Adapter([manifest], [_envelope(manifest, payload)]),
        cache=store,
    )

    loaded = runtime.load_authoritative_snapshot(_scope())

    assert loaded.manifest == manifest
    assert loaded.payload["preferences"] == payload["preferences"]


@pytest.mark.parametrize("view_key", ["payment", "project_budget", "metrics", "cost_report"])
def test_composite_widget_snapshot_requires_nonempty_widget_payload(tmp_path, view_key):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    scope = _scope(view_key=view_key)
    for invalid_widget in (_WIDGET_UNSET, {}):
        payload = _ui_payload(
            [],
            view_key=view_key,
            widget_payload=invalid_widget,
        )
        manifest = _manifest("r-invalid", payload, 1, scope=scope)
        runtime = HttpCloudRuntime(
            _Adapter([manifest], [_envelope(manifest, payload)]),
            cache=VerifiedSnapshotStore(
                tmp_path / f"{view_key}-{invalid_widget is _WIDGET_UNSET}.sqlite",
                protector=_Protector(),
            ),
        )
        with pytest.raises(SnapshotVerificationError, match="widget payload"):
            runtime.load_authoritative_snapshot(scope)

    valid = _ui_payload(
        [],
        view_key=view_key,
        widget_payload={"schema_version": f"{view_key}.widget.v1"},
    )
    manifest = _manifest("r-valid", valid, 2, scope=scope)
    runtime = HttpCloudRuntime(
        _Adapter([manifest], [_envelope(manifest, valid)]),
        cache=VerifiedSnapshotStore(
            tmp_path / f"{view_key}-valid.sqlite",
            protector=_Protector(),
        ),
    )
    assert runtime.load_authoritative_snapshot(scope).payload == valid


def test_grid_snapshot_rejects_composite_widget_payload(tmp_path):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    payload = _ui_payload(
        [],
        view_key="flow",
        widget_payload={"schema_version": "flow.widget.v1"},
    )
    manifest = _manifest("r-invalid", payload, 1)
    runtime = HttpCloudRuntime(
        _Adapter([manifest], [_envelope(manifest, payload)]),
        cache=VerifiedSnapshotStore(tmp_path / "grid.sqlite", protector=_Protector()),
    )

    with pytest.raises(SnapshotVerificationError, match="must not include"):
        runtime.load_authoritative_snapshot(_scope())


def test_org_snapshot_project_identity_uses_server_scope_not_legacy_edit_scope(tmp_path):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        VerifiedSnapshotStore,
    )

    scope = _scope(project_id="__org__")
    valid = _ui_payload([], project_id="__org__", project_ids=("p1", "p2"))
    manifest = _manifest("r1", valid, 1, scope=scope)
    runtime = HttpCloudRuntime(
        _Adapter([manifest], [_envelope(manifest, valid)]),
        cache=VerifiedSnapshotStore(tmp_path / "valid.sqlite", protector=_Protector()),
        authorized_project_ids=("p1", "p2"),
    )
    assert runtime.load_authoritative_snapshot(scope).payload == valid

    mismatched = _ui_payload([], project_id="__org__", project_ids=("p1",))
    manifest = _manifest("r2", mismatched, 2, scope=scope)
    runtime = HttpCloudRuntime(
        _Adapter([manifest], [_envelope(manifest, mismatched)]),
        cache=VerifiedSnapshotStore(tmp_path / "mismatch.sqlite", protector=_Protector()),
        authorized_project_ids=("p1", "p2"),
    )
    assert runtime.load_authoritative_snapshot(scope).payload == mismatched


def test_org_snapshot_accepts_only_the_exact_requested_project_subset(tmp_path):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    scope = _scope(project_id="__org__", project_ids=("p1",))
    valid = _ui_payload([], project_id="__org__", project_ids=("p1",))
    manifest = _manifest("r1", valid, 1, scope=scope)
    runtime = HttpCloudRuntime(
        _Adapter([manifest], [_envelope(manifest, valid)]),
        cache=VerifiedSnapshotStore(tmp_path / "valid-subset.sqlite", protector=_Protector()),
        authorized_project_ids=("p1", "p2"),
    )
    assert runtime.load_authoritative_snapshot(scope).payload == valid

    broader = _ui_payload([], project_id="__org__", project_ids=("p1", "p2"))
    manifest = _manifest("r2", broader, 2, scope=scope)
    runtime = HttpCloudRuntime(
        _Adapter([manifest], [_envelope(manifest, broader)]),
        cache=VerifiedSnapshotStore(tmp_path / "broad-subset.sqlite", protector=_Protector()),
        authorized_project_ids=("p1", "p2"),
    )
    with pytest.raises(SnapshotVerificationError, match="completion evidence"):
        runtime.load_authoritative_snapshot(scope)


def test_org_snapshot_accepts_an_explicit_verified_empty_project_catalog(tmp_path):
    from costflow.services.cloud_runtime import HttpCloudRuntime, VerifiedSnapshotStore

    scope = _scope(project_id="__org__", project_ids=())
    payload = _ui_payload([], project_id="__org__", project_ids=())
    manifest = _manifest("empty-catalog", payload, 1, scope=scope)
    runtime = HttpCloudRuntime(
        _Adapter([manifest], [_envelope(manifest, payload)]),
        cache=VerifiedSnapshotStore(tmp_path / "empty-catalog.sqlite", protector=_Protector()),
        authorized_project_ids=(),
    )

    loaded = runtime.load_authoritative_snapshot(scope)

    assert loaded.manifest.state == "verified_empty"
    assert loaded.payload["presentation"]["metadata"]["project_ids"] == []


def test_manifest_sends_each_requested_project_as_a_repeated_query_parameter():
    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter, SessionReady

    client = _HttpClient(
        [
            _Response(
                200,
                {
                    "scope_key": "__org__",
                    "view_key": "flow",
                    "revision": "flow-r1",
                    "content_hash": "flow-h1",
                    "event_sequence": 1,
                },
            )
        ]
    )
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True),
        client=client,
    )

    adapter.fetch_snapshot_manifest(_scope(project_id="__org__", project_ids=("p1", "p2")))

    assert client.calls[0][2]["params"] == [
        ("scope_key", "__org__"),
        ("view_key", "flow"),
        ("project_ids", "p1"),
        ("project_ids", "p2"),
        ("limit", "200"),
        ("complete_flow", "true"),
    ]


def test_snapshot_scope_rejects_empty_project_identity_before_transport(tmp_path):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    adapter = _Adapter([], [])
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector()),
    )

    with pytest.raises(SnapshotVerificationError, match="scope identity"):
        runtime.load_authoritative_snapshot(_scope(project_id=""))

    assert adapter.manifest_calls == 0


def test_matching_but_invalid_cached_ui_snapshot_is_cleared_and_rejected(tmp_path):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    payload = _ui_payload([])
    payload["complete"] = False
    manifest = _manifest("r-invalid", payload, 1)
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    store.activate(_envelope(manifest, payload))
    runtime = HttpCloudRuntime(_Adapter([manifest], []), cache=store)

    with pytest.raises(SnapshotVerificationError, match="incomplete"):
        runtime.load_authoritative_snapshot(_scope())

    assert store.load(manifest) is None


def test_snapshot_rejects_non_viewmode_payload_before_cache_activation(tmp_path):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotEnvelope,
        SnapshotManifest,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
        canonical_content_hash,
    )

    payload = {"arbitrary": "json"}
    scope = _scope(view_key="runtime_test")
    manifest = SnapshotManifest(
        scope=scope,
        revision="r-list",
        content_hash=canonical_content_hash(payload),
        event_sequence=3,
    )
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    adapter = _Adapter([manifest], [SnapshotEnvelope(manifest=manifest, payload=payload)])
    runtime = HttpCloudRuntime(
        adapter,
        cache=store,
    )

    with pytest.raises(SnapshotVerificationError, match="view key"):
        runtime.load_authoritative_snapshot(scope)

    assert adapter.manifest_calls == 0
    assert adapter.snapshot_calls == 0
    with pytest.raises(SnapshotVerificationError, match="view key"):
        store.activate(SnapshotEnvelope(manifest=manifest, payload=payload))


def test_sse_gap_and_hash_mismatch_force_authoritative_snapshot_reload(tmp_path):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
    )

    payload = _ui_payload([{"id": "1"}])
    manifest = _manifest("r5", payload, 5)
    gap = ChangeEvent(
        sequence=5,
        scope=_scope(),
        revision="r5",
        content_hash=manifest.content_hash,
        event_type="mutation",
        payload={},
    )
    adapter = _Adapter([manifest], [_envelope(manifest, payload)], [[gap]])
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector()),
    )

    event = next(runtime.subscribe_scope_changes(_scope(), last_event_id=1))

    assert event.event_type == "snapshot_reloaded"
    assert event.sequence == 5
    assert event.payload == payload
    assert adapter.subscribe_after == [1]
    assert adapter.manifest_calls == 1


@pytest.mark.parametrize("code", ["runtime_snapshot_pending", "runtime_transfer_pending"])
@pytest.mark.parametrize("trigger", ["gap", "verification", "disconnect"])
def test_sse_gap_publication_pending_keeps_cursor_without_announcing_disconnect(tmp_path, code, trigger):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        CloudRuntimeError,
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        VerifiedSnapshotStore,
    )

    payload = _ui_payload([{"id": "1"}])
    manifest = _manifest("r5", payload, 5)
    gap = ChangeEvent(sequence=5, scope=_scope(project_id="other") if trigger == "verification" else _scope(), revision="r5",
                      content_hash=manifest.content_hash, event_type="mutation", payload={})
    following = ChangeEvent(sequence=6, scope=_scope(), revision="r6",
                            content_hash="next-hash", event_type="mutation", payload={})
    pending = HttpxCloudRuntimeAdapter._error_from_response(503, {"code": code, "message": "publication pending"})
    first_stream = CloudRuntimeError("connection interrupted") if trigger == "disconnect" else [gap]
    adapter = _Adapter([pending, pending, manifest], [_envelope(manifest, payload)],
                       [first_stream, [following]])
    runtime = HttpCloudRuntime(
        adapter, cache=VerifiedSnapshotStore(tmp_path / "pending.sqlite", protector=_Protector()),
        reconnect_delay_seconds=0, max_reconnect_attempts=1 if trigger == "disconnect" else 0,
    )
    changes = runtime.subscribe_scope_changes(_scope(), last_event_id=1)
    try:
        if trigger == "disconnect":
            assert next(changes).event_type == "stream_disconnected"
        waiting = next(changes)
        assert waiting.event_type == "snapshot_pending"
        assert waiting.sequence == 1
        assert waiting.payload == {"code": code}
        assert adapter.subscribe_after == [1]
        recovered = next(changes)
        assert recovered.event_type == "snapshot_reloaded"
        assert recovered.sequence == 5
        assert recovered.payload == payload
        assert next(changes) == following
        assert adapter.subscribe_after == [1, 5]
        assert adapter.manifest_calls == 3
    finally:
        changes.close()


@pytest.mark.parametrize("status,code", [(503, "backend_failed"), (503, "runtime_snapshot_unavailable"),
                                       (400, "runtime_snapshot_pending"), (0, "transport_unavailable")])
def test_sse_reconciliation_only_treats_explicit_publication_503_as_pending(tmp_path, status, code):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        CloudRuntimeError,
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        VerifiedSnapshotStore,
    )

    gap = ChangeEvent(sequence=5, scope=_scope(), revision="r5", content_hash="h5",
                      event_type="mutation", payload={})
    error = HttpxCloudRuntimeAdapter._error_from_response(status, {"code": code, "message": "failure"})
    adapter = _Adapter([error], [], [[gap]])
    runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(
        tmp_path / "failure.sqlite", protector=_Protector()), reconnect_delay_seconds=0, max_reconnect_attempts=0)
    changes = runtime.subscribe_scope_changes(_scope(), last_event_id=1)
    try:
        assert next(changes).event_type == ("stream_disconnected" if status == 0 else "snapshot_unavailable")
        with pytest.raises(CloudRuntimeError):
            next(changes)
    finally:
        changes.close()


def test_sse_publication_wait_does_not_accept_unverified_replacement(tmp_path):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    payload = _ui_payload([{"id": "1"}])
    manifest = _manifest("r5", payload, 5)
    gap = ChangeEvent(sequence=5, scope=_scope(), revision="r5", content_hash=manifest.content_hash,
                      event_type="mutation", payload={})
    pending = HttpxCloudRuntimeAdapter._error_from_response(
        503, {"code": "runtime_snapshot_pending", "message": "publication pending"})
    store = VerifiedSnapshotStore(tmp_path / "unverified.sqlite", protector=_Protector())
    adapter = _Adapter([pending, manifest], [_envelope(manifest, _ui_payload([{"id": "changed"}]))], [[gap]])
    runtime = HttpCloudRuntime(adapter, cache=store, reconnect_delay_seconds=0)
    changes = runtime.subscribe_scope_changes(_scope(), last_event_id=1)
    assert next(changes).event_type == "snapshot_pending"
    with pytest.raises(SnapshotVerificationError, match="hash"):
        next(changes)
    assert store.load(manifest) is None
    assert adapter.subscribe_after == [1]


@pytest.mark.parametrize("code,expected_event", [("runtime_snapshot_pending", "snapshot_pending"),
                                                ("runtime_snapshot_unavailable", "snapshot_unavailable")])
def test_contiguous_flow_manifest_503_does_not_advance_cursor_before_verified_recovery(tmp_path, code, expected_event):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        VerifiedSnapshotStore,
        _scope_key,
        canonical_content_hash,
        canonical_flow_content_hash,
    )

    def packet(value):
        payload = _ui_payload([{"id": "1", "split_amount": value}])
        payload["paging"] = {"cursor": "", "next_cursor": "", "has_more": False,
                             "page_count": 1, "total_count": 1,
                             "full_content_hash": canonical_flow_content_hash(payload["rows"]),
                             "result_content_hash": canonical_flow_content_hash(payload["rows"]),
                             "logical_hash": canonical_content_hash({"value": value})}
        return payload

    before, after = packet("1"), packet("2")
    m1, m2 = _manifest("r1", before, 1), _manifest("r2", after, 2)
    # Unknown event kinds intentionally bypass legacy manifest-based patches.
    # Use a real admitted event so the queued 503s actually test that boundary.
    event = ChangeEvent(sequence=2, scope=_scope(), revision="2", content_hash=m2.content_hash,
                        previous_content_hash=m1.content_hash, event_type="mutation",
                        payload={"row_id": "1", "split_amount": "2", "revision": 2},
                        entity_type="split_row", entity_id="1", field_key="split_amount", operation="update")
    error = HttpxCloudRuntimeAdapter._error_from_response(503, {"code": code, "message": "synthetic read status"})
    adapter = _Adapter([m1, error, error, m2], [_envelope(m1, before), _envelope(m2, after)], [[event]])
    store = VerifiedSnapshotStore(tmp_path / "contiguous.sqlite", protector=_Protector())
    runtime = HttpCloudRuntime(adapter, cache=store, reconnect_delay_seconds=0)
    assert runtime.load_authoritative_snapshot(_scope()).payload == before
    changes = runtime.subscribe_scope_changes(_scope(), last_event_id=1)
    try:
        waiting = next(changes)
        if code == "runtime_snapshot_pending":
            # An observed pending event retains its identity for own-edit
            # acknowledgment, but must not advance verified cache authority.
            assert waiting.sequence == event.sequence
            assert waiting.publication_pending_code == code
            assert waiting.event_type == expected_event
            assert waiting.payload == event.payload
            assert waiting.content_hash == event.content_hash
            assert runtime._known_hashes[_scope_key(_scope())] == m1.content_hash
            assert runtime._memory_snapshots[_scope_key(_scope())].payload == before
            assert adapter.snapshot_calls == 1
            assert store.load_page(_scope(), cursor="", revision="r2", event_sequence=2,
                                   logical_hash=after["paging"]["logical_hash"]) is None
            disconnected = next(changes)
            assert disconnected.event_type == "stream_disconnected"
            assert disconnected.sequence == 1
            assert disconnected.previous_content_hash == m1.content_hash
            assert runtime._known_hashes[_scope_key(_scope())] == m1.content_hash
            assert adapter.snapshot_calls == 1
            waiting = next(changes)
        assert waiting.sequence == 1
        assert waiting.event_type == expected_event
        assert runtime._known_hashes[_scope_key(_scope())] == m1.content_hash
        assert runtime._memory_snapshots[_scope_key(_scope())].payload == before
        assert store.load_page(_scope(), cursor="", revision="r1", event_sequence=1,
                               logical_hash=before["paging"]["logical_hash"]).payload == before
        assert adapter.manifest_calls == (3 if code == "runtime_snapshot_pending" else 2)
        assert adapter.snapshot_calls == 1
        recovered = next(changes)
        assert recovered.event_type == "snapshot_reloaded"
        assert recovered.sequence == 2
        assert recovered.payload == after
        assert adapter.subscribe_after == [1]
        assert adapter.manifest_calls == 4
        stored = store.load_page(_scope(), cursor="", revision="r2", event_sequence=2,
                                 logical_hash=after["paging"]["logical_hash"])
        assert stored.payload == after
    finally:
        changes.close()


@pytest.mark.parametrize("status,event_type", [(503, "snapshot_unavailable"), (0, "stream_disconnected")])
def test_sse_pending_does_not_suppress_a_recurring_failure_status(tmp_path, status, event_type):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        VerifiedSnapshotStore,
    )

    before = _ui_payload([{"id": "1", "amount": "1"}])
    after = _ui_payload([{"id": "1", "amount": "2"}])
    m1, m2 = _manifest("r1", before, 1), _manifest("r2", after, 5)
    failure = HttpxCloudRuntimeAdapter._error_from_response(status, {"code": "synthetic_failure", "message": "failed"})
    pending = HttpxCloudRuntimeAdapter._error_from_response(503, {"code": "runtime_snapshot_pending", "message": "pending"})
    gap = ChangeEvent(sequence=4, scope=_scope(), revision="r2", content_hash=m2.content_hash,
                      previous_content_hash=m1.content_hash, event_type="mutation", payload={})
    adapter = _Adapter([m1, failure, pending, failure, m2], [_envelope(m1, before), _envelope(m2, after)], [[gap]])
    runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / "statuses.sqlite", protector=_Protector()),
                               reconnect_delay_seconds=0, max_reconnect_attempts=2)
    runtime.load_authoritative_snapshot(_scope())
    changes = runtime.subscribe_scope_changes(_scope(), last_event_id=1)
    try:
        first, waiting, repeated = next(changes), next(changes), next(changes)
        assert [item.event_type for item in (first, waiting, repeated)] == [event_type, "snapshot_pending", event_type]
        assert [item.sequence for item in (first, waiting, repeated)] == [1, 1, 1]
        assert first.payload["reconnect_attempt"] == 1 and repeated.payload["reconnect_attempt"] == 2
        recovered = next(changes)
        assert recovered.event_type == "snapshot_reloaded" and recovered.sequence == 5
        assert recovered.payload == after
    finally:
        changes.close()


def test_sse_previous_hash_mismatch_reloads_even_without_sequence_gap(tmp_path):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
    )

    payload_v1 = _ui_payload([{"id": "1", "amount": "1"}])
    payload_v2 = _ui_payload([{"id": "1", "amount": "2"}])
    m1 = _manifest("r1", payload_v1, 1)
    m2 = _manifest("r2", payload_v2, 2)
    event = ChangeEvent(
        sequence=2,
        scope=_scope(),
        revision="r2",
        content_hash=m2.content_hash,
        previous_content_hash="not-the-current-hash",
        event_type="mutation",
        payload={},
    )
    adapter = _Adapter(
        [m1, m2],
        [_envelope(m1, payload_v1), _envelope(m2, payload_v2)],
        [[event]],
    )
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector()),
    )
    runtime.load_authoritative_snapshot(_scope())

    recovered = next(runtime.subscribe_scope_changes(_scope(), last_event_id=1))

    assert recovered.event_type == "snapshot_reloaded"
    assert recovered.payload == payload_v2
    assert adapter.manifest_calls == 2


def test_sse_event_invalidates_verified_warm_cache_before_next_load(tmp_path):
    from costflow.services.cloud_runtime import ChangeEvent, HttpCloudRuntime, VerifiedSnapshotStore

    payload_v1 = _ui_payload([{"id": "1", "amount": "1"}])
    payload_v2 = _ui_payload([{"id": "1", "amount": "2"}])
    m1 = _manifest("r1", payload_v1, 1)
    m2 = _manifest("r2", payload_v2, 2)
    event = ChangeEvent(
        sequence=2,
        scope=_scope(),
        revision="r2",
        content_hash=m2.content_hash,
        previous_content_hash=m1.content_hash,
        event_type="mutation",
        payload={},
    )
    adapter = _Adapter(
        [m1, m2],
        [_envelope(m1, payload_v1), _envelope(m2, payload_v2)],
        [[event]],
    )
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector()),
    )

    assert runtime.load_authoritative_snapshot(_scope()).payload == payload_v1
    assert next(runtime.subscribe_scope_changes(_scope(), last_event_id=1)) == event
    assert runtime.load_authoritative_snapshot(_scope()).payload == payload_v2
    assert adapter.manifest_calls == 2


@pytest.mark.parametrize("entity_type", ["source_metadata", "edit_history"])
@pytest.mark.parametrize("proven_scope_gap", [False, True])
def test_source_timestamp_event_keeps_verified_business_cache(tmp_path, entity_type, proven_scope_gap):
    from costflow.services.cloud_runtime import ChangeEvent, HttpCloudRuntime, VerifiedSnapshotStore

    payload = _ui_payload([{"id": "1", "amount": "1"}])
    manifest = _manifest("r1", payload, 1)
    event = ChangeEvent(
        sequence=4 if proven_scope_gap else 2, scope=_scope(), revision="2", content_hash="metadata-hash",
        previous_content_hash="unrelated-metadata-hash", event_type="mutation",
        entity_type=entity_type,
        previous_visible_sequence=1 if proven_scope_gap else None,
        payload={"source_meta": {"source_key": "ramp", "status": "success", "updated_at": 100}},
    )
    adapter = _Adapter([manifest], [_envelope(manifest, payload)], [[event]])
    runtime = HttpCloudRuntime(
        adapter, cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector()),
    )
    assert runtime.load_authoritative_snapshot(_scope()).payload == payload
    assert next(runtime.subscribe_scope_changes(_scope(), last_event_id=1)) == event
    assert runtime.load_authoritative_snapshot(_scope()).payload == payload
    runtime.discard_candidate(_scope(view_key="source_metadata"))
    assert runtime.peek_verified_snapshot(_scope()).payload == payload
    metadata = _scope(project_id="__org__", view_key="source_metadata")
    business_version = runtime._scope_versions(_scope())
    organization_version = runtime._scope_versions(_scope(project_id="__org__"))
    metadata_version = runtime._scope_versions(metadata)[0]
    runtime.invalidate_snapshot(metadata)
    assert runtime._scope_versions(_scope()) == business_version
    assert runtime._scope_versions(_scope(project_id="__org__")) == organization_version
    assert runtime.peek_verified_snapshot(_scope()).payload == payload
    from costflow.services.cloud_runtime import SnapshotVerificationError

    with pytest.raises(SnapshotVerificationError, match="authority changed"):
        runtime._require_authority_epoch(metadata_version, metadata)
    metadata_version = runtime._scope_versions(metadata)[0]
    runtime._mark_all_scopes_invalidated()
    with pytest.raises(SnapshotVerificationError, match="authority changed"):
        runtime._require_authority_epoch(metadata_version, metadata)
    assert runtime.peek_verified_snapshot(_scope()) is None
    assert adapter.manifest_calls == 1


@pytest.mark.parametrize("entity_type", ["source_metadata", "edit_history"])
@pytest.mark.parametrize("previous_visible_sequence", [None, 3])
def test_source_timestamp_gap_reconciles_missed_business_events(tmp_path, entity_type, previous_visible_sequence):
    from costflow.services.cloud_runtime import ChangeEvent, HttpCloudRuntime, VerifiedSnapshotStore

    payload = _ui_payload([{"id": "1", "amount": "2"}])
    manifest = _manifest("r5", payload, 5)
    event = ChangeEvent(
        sequence=5, scope=_scope(), revision="2", content_hash="metadata-hash",
        event_type="mutation", entity_type=entity_type, payload={},
        previous_visible_sequence=previous_visible_sequence,
    )
    adapter = _Adapter([manifest], [_envelope(manifest, payload)], [[event]])
    runtime = HttpCloudRuntime(
        adapter, cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector()),
    )
    stream = runtime.subscribe_scope_changes(_scope(), last_event_id=1)
    recovered = next(stream)
    assert recovered.event_type == "snapshot_reloaded"
    assert recovered.source_status_refresh
    assert recovered.payload == payload
    assert next(stream) == event
    assert adapter.manifest_calls == 1


def test_one_view_event_invalidates_warm_cache_for_other_views(tmp_path):
    from costflow.services.cloud_runtime import ChangeEvent, HttpCloudRuntime, VerifiedSnapshotStore

    flow_scope = _scope(view_key="flow")
    cost_scope = _scope(view_key="cost_summary")
    flow_payload = _ui_payload([{"id": "flow-1"}], view_key="flow")
    cost_v1 = _ui_payload([{"id": "cost-1"}], view_key="cost_summary")
    cost_v2 = _ui_payload([{"id": "cost-2"}], view_key="cost_summary")
    flow_manifest = _manifest("flow-r1", flow_payload, 1, scope=flow_scope)
    cost_m1 = _manifest("cost-r1", cost_v1, 1, scope=cost_scope)
    cost_m2 = _manifest("cost-r2", cost_v2, 2, scope=cost_scope)
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    store.activate(_envelope(flow_manifest, flow_payload))
    store.activate(_envelope(cost_m1, cost_v1))
    event = ChangeEvent(
        sequence=2,
        scope=flow_scope,
        revision="flow-r2",
        content_hash="flow-h2",
        previous_content_hash=flow_manifest.content_hash,
        event_type="mutation",
        payload={},
    )
    adapter = _Adapter([cost_m1, cost_m2], [_envelope(cost_m2, cost_v2)], [[event]])
    runtime = HttpCloudRuntime(adapter, cache=store)

    assert runtime.load_authoritative_snapshot(cost_scope).payload == cost_v1
    assert next(runtime.subscribe_scope_changes(flow_scope, last_event_id=1)) == event
    assert runtime.load_authoritative_snapshot(cost_scope).payload == cost_v2
    assert adapter.manifest_calls == 2


def test_mutation_job_and_session_boundary_invalidate_before_refresh(tmp_path):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        JobStatus,
        MutationCommand,
        MutationResult,
        SessionReady,
        VerifiedSnapshotStore,
    )

    scope = _scope(view_key="cost_summary")
    payloads = [
        _ui_payload(
            [{"id": "1", "amount": str(value)}],
            view_key="cost_summary",
        )
        for value in range(1, 5)
    ]
    manifests = [
        _manifest(f"r{index}", payload, index, scope=scope)
        for index, payload in enumerate(payloads, 1)
    ]
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    store.activate(_envelope(manifests[0], payloads[0]))

    class Adapter(_Adapter):
        boundary = None

        def set_session_boundary_callback(self, callback):
            self.boundary = callback

        def submit_mutation(self, command, *, expected_user_id=""):
            del command
            return MutationResult("mutation-r2", "mutation-h2", 2, {})

        def observe_job(self, job_id):
            return JobStatus(
                job_id=job_id,
                status="succeeded",
                progress=1.0,
                output_revision="job-r3",
                progress_stage="succeeded",
            )

    adapter = Adapter(
        manifests,
        [
            _envelope(manifest, payload)
            for manifest, payload in zip(manifests[1:], payloads[1:], strict=True)
        ],
    )
    runtime = HttpCloudRuntime(adapter, cache=store)
    boundaries = []
    runtime.set_session_boundary_callback(boundaries.append)

    assert runtime.load_authoritative_snapshot(scope).payload == payloads[0]
    runtime.submit_mutation(
        MutationCommand(
            operation="update",
            entity_type="flow",
            entity_id="1",
            expected_revision="r1",
            payload={},
            idempotency_key="mutation-1",
            client_mutation_id="client-1",
        )
    )
    assert runtime.load_authoritative_snapshot(scope).payload == payloads[1]
    assert runtime.observe_job("job-1").status == "succeeded"
    assert runtime.load_authoritative_snapshot(scope).payload == payloads[2]
    adapter.boundary(SessionReady(user_id="u1", session_id="s2", active=True))
    assert runtime.load_authoritative_snapshot(scope).payload == payloads[3]
    assert [ready.session_id for ready in boundaries] == ["s2"]


def test_invalidation_during_load_rejects_candidate_before_cache_or_publication(tmp_path):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    scope = _scope(view_key="cost_summary")
    payload = _ui_payload([{"id": "1"}], view_key="cost_summary")
    manifest = _manifest("r1", payload, 1, scope=scope)

    class RacingAdapter(_Adapter):
        runtime = None

        def fetch_snapshot(self, expected):
            self.runtime._mark_scope_invalidated(expected.scope)
            return _envelope(manifest, payload)

    adapter = RacingAdapter([manifest], [])
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    runtime = HttpCloudRuntime(adapter, cache=store)
    adapter.runtime = runtime

    with pytest.raises(SnapshotVerificationError, match="changed while"):
        runtime.load_authoritative_snapshot(scope)

    assert store.load(manifest) is None


def test_sse_disconnect_reconnects_from_last_event_id(tmp_path):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        CloudRuntimeError,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
    )

    event = ChangeEvent(
        sequence=2,
        scope=_scope(),
        revision="r2",
        content_hash="h2",
        event_type="mutation",
        payload={"id": "1"},
    )
    payload = _ui_payload([{"id": "1", "amount": "1"}])
    manifest = _manifest("r1", payload, 1)
    adapter = _Adapter(
        [manifest],
        [_envelope(manifest, payload)],
        [CloudRuntimeError("disconnect"), [event]],
    )
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector()),
        reconnect_delay_seconds=0,
        max_reconnect_attempts=1,
    )

    changes = runtime.subscribe_scope_changes(_scope(), last_event_id=1)
    disconnected = next(changes)
    revalidated = next(changes)
    received = next(changes)

    assert disconnected.event_type == "stream_disconnected"
    assert disconnected.sequence == 1
    assert revalidated.event_type == "snapshot_reloaded"
    assert revalidated.sequence == 1
    assert revalidated.payload == payload
    assert received == event
    assert adapter.subscribe_after == [1, 1]


@pytest.mark.parametrize("following", ["metadata", "unapplied"])
def test_pending_observation_never_becomes_reconnect_last_event_id(tmp_path, monkeypatch, following):
    from costflow.services.cloud_runtime import (
        CloudRuntimeError,
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        SessionReady,
        VerifiedSnapshotStore,
        _scope_key,
        canonical_content_hash,
        canonical_flow_content_hash,
    )

    scope = _scope()
    payload = _ui_payload([{"id": "1"}])
    payload["complete"] = True
    rows_hash = canonical_flow_content_hash(payload["rows"])
    payload["paging"] = {"cursor": "", "next_cursor": "", "page_count": 1, "total_count": 1, "has_more": False,
                         "full_content_hash": rows_hash, "logical_hash": rows_hash, "result_content_hash": rows_hash}
    manifest = _manifest("r7", payload, 7)
    pending = CloudRuntimeError("publication in progress")
    pending.status_code, pending.code = 503, "runtime_snapshot_pending"
    initial = {"sequence": 8, "revision": "8", "content_hash": canonical_content_hash({"revision": 8}),
               "entity_type": "split_row", "entity_id": "1", "field_key": "split_amount",
               "payload": {"revision": 8}}
    later = {**initial, "sequence": 9, "entity_type": "edit_history" if following == "metadata" else "split_row",
             "field_key": "recognized_cost_code"}

    def frame(event):
        return ["id: " + str(event["sequence"]), "event: business-change", "data: " + json.dumps(event), ""]

    client = _SequencedStreamingHttpClient([
        _StreamResponse(frame(initial) + frame(later)),
        _StreamResponse(frame({**later, "sequence": 8, "entity_type": "edit_history"})),
    ])
    adapter = HttpxCloudRuntimeAdapter(base_url="http://testserver", token_provider=lambda: "valid",
        session_id_provider=lambda: "s1", session_registrar=lambda: SessionReady("u1", "s1", True), client=client)
    runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / "cursor.sqlite", protector=_Protector()),
                               reconnect_delay_seconds=0)
    runtime._memory_snapshots[_scope_key(scope)] = _envelope(manifest, payload)
    runtime._known_hashes[_scope_key(scope)] = manifest.content_hash
    responses = [pending, manifest]

    def fetch_manifest(_scope):
        result = responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(adapter, "fetch_snapshot_manifest", fetch_manifest)
    monkeypatch.setattr(adapter, "fetch_snapshot", lambda _manifest: _envelope(manifest, payload))
    stream = runtime.subscribe_scope_changes(scope, last_event_id=7)
    try:
        assert next(stream).publication_pending_code == "runtime_snapshot_pending"
        assert next(stream).sequence == 9
        disconnected = next(stream)
        assert disconnected.event_type == "stream_disconnected" and disconnected.sequence == 7
        assert runtime._known_hashes[_scope_key(scope)] == manifest.content_hash
        reloaded = next(stream)
        assert reloaded.event_type == "snapshot_reloaded" and reloaded.sequence == 7
        assert next(stream).sequence == 8
        assert [call[2]["headers"]["Last-Event-ID"] for call in client.stream_calls] == ["7", "7"]
    finally:
        stream.close()
        runtime.close()


def test_sse_clean_eof_is_a_visible_disconnect_before_revalidation(tmp_path):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
    )

    event = ChangeEvent(
        sequence=2,
        scope=_scope(),
        revision="r2",
        content_hash="h2",
        event_type="mutation",
        payload={"id": "1"},
    )
    payload = _ui_payload([{"id": "1", "amount": "1"}])
    manifest = _manifest("r1", payload, 1)
    adapter = _Adapter(
        [manifest],
        [_envelope(manifest, payload)],
        [[], [event]],
    )
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "clean-eof.sqlite", protector=_Protector()),
        reconnect_delay_seconds=0,
        max_reconnect_attempts=1,
    )

    changes = runtime.subscribe_scope_changes(_scope(), last_event_id=1)

    assert next(changes).event_type == "stream_disconnected"
    assert next(changes).event_type == "snapshot_reloaded"
    assert next(changes) == event
    assert adapter.subscribe_after == [1, 1]


class _Response:
    def __init__(self, status: int, payload: dict, headers: dict | None = None):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


class _HttpClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)

    def close(self):
        return None


def test_published_snapshot_wait_preserves_request_and_does_not_retry_other_failures():
    from costflow.services.cloud_runtime import (
        CloudRuntimeError,
        HttpxCloudRuntimeAdapter,
        SessionReady,
    )
    client = _HttpClient([
        _Response(503, {"code": "runtime_transfer_pending", "message": "preparing"}),
        _Response(200, {"ready": True}),
        _Response(503, {"code": "runtime_snapshot_unavailable", "message": "upstream failed"}),
    ])
    adapter = HttpxCloudRuntimeAdapter(base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token", session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady("u1", "s1", True), client=client)
    params = {"scope_key": "p1", "view_key": "flow", "cursor": "same-page"}
    try:
        assert adapter._request_published_snapshot(_scope(), "/runtime/snapshots", params=params) == {"ready": True}
        assert len(client.calls) == 2 and client.calls[0][:2] == client.calls[1][:2]
        for _method, _url, request in client.calls:
            assert request["params"] == params
            assert request["headers"]["X-CostFlow-Expected-User-Id"] == "u1"
            assert request["headers"]["X-CostFlow-Actor-Session-Id"] == "s1"
        with pytest.raises(CloudRuntimeError, match="upstream failed"):
            adapter._request_published_snapshot(_scope(), "/runtime/snapshots", params=params)
        assert len(client.calls) == 3
    finally:
        adapter.close()


def test_close_interrupts_shared_publication_wait_without_another_request():
    from costflow.services.cloud_runtime import (
        CloudRuntimeError,
        HttpxCloudRuntimeAdapter,
        SessionReady,
    )
    entered = threading.Event()
    class Client(_HttpClient):
        def request(self, *args, **kwargs):
            response = super().request(*args, **kwargs)
            entered.set()
            return response
    client = Client([_Response(503, {"code": "runtime_transfer_pending", "message": "preparing"})])
    adapter = HttpxCloudRuntimeAdapter(base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token", session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady("u1", "s1", True), client=client)
    errors = []
    def wait():
        try:
            adapter._request_published_snapshot(_scope(), "/runtime/snapshots", params={})
        except CloudRuntimeError as exc:
            errors.append(str(exc))
    worker = threading.Thread(target=wait)
    worker.start()
    try:
        assert entered.wait(2)
    finally:
        adapter.close()
        worker.join(2)
    assert not worker.is_alive() and errors == ["snapshot preparation cancelled"]
    assert len(client.calls) == 1


class _StreamResponse(_Response):
    def __init__(self, lines, *, status=200, payload=None):
        super().__init__(status, payload or {})
        self._lines = list(lines)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def iter_lines(self):
        yield from self._lines


class _StreamingHttpClient(_HttpClient):
    def __init__(self, lines):
        super().__init__([])
        self._stream_response = _StreamResponse(lines)
        self.stream_calls = []

    def stream(self, method, url, **kwargs):
        self.stream_calls.append((method, url, kwargs))
        return self._stream_response


class _SequencedStreamingHttpClient(_HttpClient):
    def __init__(self, responses):
        super().__init__([])
        self._stream_responses = list(responses)
        self.stream_calls = []

    def stream(self, method, url, **kwargs):
        self.stream_calls.append((method, url, kwargs))
        return self._stream_responses.pop(0)


class _RequestAndStreamHttpClient(_HttpClient):
    def __init__(self, responses, stream_response):
        super().__init__(responses)
        self.stream_response = stream_response
        self.stream_calls = []

    def stream(self, method, url, **kwargs):
        self.stream_calls.append((method, url, kwargs))
        return self.stream_response


class _FailingStreamResponse(_StreamResponse):
    def __init__(self, error):
        super().__init__([])
        self._error = error

    def iter_lines(self):
        raise self._error
        yield  # pragma: no cover


def test_session_unknown_reregisters_and_retries_exactly_once():
    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter, SessionReady

    client = _HttpClient(
        [
            _Response(
                401,
                {
                    "detail": {
                        "code": "session_unknown",
                        "message": "session is not active",
                    },
                    "diagnostics_id": "d1",
                },
            ),
            _Response(
                200,
                {
                    "view_key": "flow",
                    "revision": "r1",
                    "content_hash": "h1",
                    "event_sequence": 1,
                },
            ),
        ]
    )
    registrations = []
    boundaries = []
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: (
            registrations.append(True) or SessionReady(user_id="u1", session_id="s1", active=True)
        ),
        session_boundary_callback=boundaries.append,
        client=client,
    )

    adapter.fetch_snapshot_manifest(_scope())

    assert len(client.calls) == 2
    assert registrations == [True]
    assert [ready.session_id for ready in boundaries] == ["s1"]


def test_manifest_selects_exact_requested_projection_and_scope_params():
    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter, SessionReady

    client = _HttpClient(
        [
            _Response(
                200,
                {
                    "scope_key": "p1",
                    "revision": "aggregate-r9",
                    "content_hash": "aggregate-h9",
                    "event_sequence": 9,
                    "projections": [
                        {
                            "view_key": "budget",
                            "revision": "budget-r9",
                            "content_hash": "budget-h9",
                            "event_sequence": 8,
                        },
                        {
                            "view_key": "flow",
                            "revision": "flow-r9",
                            "content_hash": "flow-h9",
                            "event_sequence": 9,
                        },
                    ],
                },
            )
        ]
    )
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True),
        client=client,
    )

    manifest = adapter.fetch_snapshot_manifest(_scope())

    assert manifest.revision == "flow-r9"
    assert manifest.content_hash == "flow-h9"
    assert manifest.event_sequence == 9
    assert client.calls[0][2]["params"] == {
        "scope_key": "p1",
        "view_key": "flow",
        "limit": "200",
        "complete_flow": "true",
    }


def test_http_runtime_fetches_matching_flow_manifest_and_page(tmp_path):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        SessionReady,
        VerifiedSnapshotStore,
    )

    payload = _ui_payload([{"id": "flow-1", "amount": "10"}])
    payload["paging"] = {
        "cursor": "",
        "next_cursor": "",
        "page_count": 1,
        "total_count": 1,
        "has_more": False,
        "full_content_hash": "full-flow-r9",
        "logical_hash": "logical-flow-r9",
        "result_content_hash": "result-flow-r9",
    }
    manifest = _manifest("flow-r9", payload, 9)
    client = _HttpClient(
        [
            _Response(
                200,
                {
                    "scope_key": "p1",
                    "view_key": "flow",
                    "revision": manifest.revision,
                    "content_hash": manifest.content_hash,
                    "event_sequence": manifest.event_sequence,
                    "state": manifest.state,
                    "presentation_contract_version": (
                        manifest.presentation_contract_version
                    ),
                    "missing_requirements": list(manifest.missing_requirements),
                    "total_count": manifest.total_count,
                    "full_content_hash": manifest.full_content_hash,
                    "logical_hash": manifest.logical_hash,
                    "authoritative_footer": manifest.authoritative_footer,
                },
            ),
            _Response(
                200,
                {
                    "scope_key": "p1",
                    "view_key": "flow",
                    "revision": manifest.revision,
                    "content_hash": manifest.content_hash,
                    "event_sequence": manifest.event_sequence,
                    "state": manifest.state,
                    "presentation_contract_version": (
                        manifest.presentation_contract_version
                    ),
                    "missing_requirements": list(manifest.missing_requirements),
                    "total_count": manifest.total_count,
                    "full_content_hash": manifest.full_content_hash,
                    "logical_hash": manifest.logical_hash,
                    "authoritative_footer": manifest.authoritative_footer,
                    "payload": payload,
                },
            ),
        ]
    )
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True),
        client=client,
    )
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector()),
    )

    loaded = runtime.load_authoritative_snapshot(_scope())

    assert loaded.payload == payload
    assert [(method, url.rsplit("/", 1)[-1]) for method, url, _kwargs in client.calls] == [
        ("GET", "manifest"),
        ("GET", "snapshots"),
    ]
    assert [call[2]["params"] for call in client.calls] == [
        {"scope_key": "p1", "view_key": "flow", "limit": "200", "complete_flow": "true"},
        {"scope_key": "p1", "view_key": "flow", "limit": "200", "complete_flow": "true"},
    ]


@pytest.mark.parametrize(
    ("contract_version", "visible_no", "visible_yes"),
    [
        ("costflow.view_presentation.v2", "no", "yes"),
        ("costflow.view_presentation.v1", "否", "是"),
    ],
)
def test_rejected_flow_yes_override_sse_becomes_yes_without_full_reload(
    tmp_path,
    contract_version,
    visible_no,
    visible_yes,
):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
        canonical_flow_content_hash,
    )

    scope = _scope()
    payload = _ui_payload(
        [
            {
                "id": "flow-1",
                "record_id": 7,
                "flow_type": "Speed Lark",
                "flow_status": "Rejected",
                "include_in_dynamic": visible_no,
                "_source_include_in_dynamic": "",
            }
        ]
    )
    from costflow.services.runtime_presentation import presentation_contract_payload

    payload["presentation_contract_version"] = contract_version
    payload["presentation"]["contract"] = presentation_contract_payload(
        "flow", contract_version
    )
    full_hash = canonical_flow_content_hash(payload["rows"])
    payload["paging"] = {
        "cursor": "",
        "next_cursor": "",
        "has_more": False,
        "page_count": 1,
        "total_count": 1,
        "base_total_count": 1,
        "logical_hash": full_hash,
        "base_logical_hash": full_hash,
        "query_hash": "",
        "full_content_hash": full_hash,
        "result_content_hash": full_hash,
    }
    initial = _manifest("flow:r1", payload, 1, scope=scope)
    footer = dict(initial.authoritative_footer)
    updated_rows = [dict(row) for row in payload["rows"]]
    updated_values = dict(updated_rows[0]["values"])
    updated_values["include_in_dynamic"] = visible_yes
    updated_rows[0]["values"] = updated_values
    updated_full_hash = canonical_flow_content_hash(updated_rows)
    adapter = _Adapter([initial], [_envelope(initial, payload)])
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "flow-sse.sqlite", protector=_Protector()),
    )
    runtime.load_authoritative_snapshot(scope)
    invalidation_version = runtime._mark_scope_invalidated(scope)
    event = ChangeEvent(
        sequence=2,
        scope=scope,
        revision="flow:r2",
        content_hash="flow-payload-r2",
        event_type="mutation",
        entity_type="cell_state",
        entity_id="7:include_in_dynamic",
        field_key="include_in_dynamic",
        payload={
            "record_id": 7,
            "column": "include_in_dynamic",
            "value": "yes",
            "revision": 2,
            "_snapshot_manifest": {
                "scope_key": scope.project_id,
                "view_key": scope.view_key,
                "revision": "flow:r2",
                "content_hash": "flow-payload-r2",
                "event_sequence": 2,
                "state": "ready",
                "presentation_contract_version": initial.presentation_contract_version,
                "missing_requirements": [],
                "total_count": 1,
                "full_content_hash": updated_full_hash,
                "logical_hash": updated_full_hash,
                "authoritative_footer": footer,
            },
        },
    )

    updated = runtime._try_apply_complete_flow_event(
        scope,
        event,
        invalidation_version=invalidation_version,
    )

    assert updated is not None
    values = updated.payload["rows"][0]["values"]
    assert values["include_in_dynamic"] == visible_yes
    assert values["_source_include_in_dynamic"] == "yes"
    assert updated.payload["incremental_verified"] is True
    assert adapter.manifest_calls == 1


def test_flow_amount_sse_patches_every_leaf_and_revision_without_full_reload(tmp_path):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
        canonical_flow_content_hash,
    )

    scope = _scope()
    payload = _ui_payload(
        [
            {
                "id": "split-1",
                "row_id": "split-1",
                "record_id": 7,
                "source_key": "speed_lark",
                "record_key": "record-1",
                "flow_amount": "100.00",
                "split_amount": "40.00",
                "flow_amount_override_revision": 4,
            },
            {
                "id": "split-2",
                "row_id": "split-2",
                "record_id": 7,
                "source_key": "speed_lark",
                "record_key": "record-1",
                "flow_amount": "100.00",
                "split_amount": "60.00",
                "flow_amount_override_revision": 4,
            },
        ]
    )
    for row in payload["rows"]:
        row["field_revisions"] = {"flow_amount": 4}
        row["field_mutations"] = {
            "flow_amount": {
                "entity_type": "flow_amount_override",
                "entity_id": "7",
                "field_key": "amount",
                "revision_scope": "row",
                "expected_revision": 4,
            }
        }
    initial_hash = canonical_flow_content_hash(payload["rows"])
    payload["paging"] = {
        "cursor": "",
        "next_cursor": "",
        "has_more": False,
        "page_count": 2,
        "total_count": 2,
        "base_total_count": 2,
        "logical_hash": initial_hash,
        "base_logical_hash": initial_hash,
        "query_hash": "",
        "full_content_hash": initial_hash,
        "result_content_hash": initial_hash,
    }
    initial = _manifest("flow:r1", payload, 1, scope=scope)
    adapter = _Adapter([initial], [_envelope(initial, payload)])
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "flow-amount-sse.sqlite", protector=_Protector()),
    )
    runtime.load_authoritative_snapshot(scope)

    expected_rows = []
    for source in payload["rows"]:
        row = {**source, "values": {**source["values"]}}
        row["values"]["flow_amount"] = "125.00"
        expected_rows.append(row)
    updated_hash = canonical_flow_content_hash(expected_rows)
    invalidation_version = runtime._mark_scope_invalidated(scope)
    event = ChangeEvent(
        sequence=2,
        scope=scope,
        revision="flow:r2",
        content_hash="flow-payload-r2",
        event_type="mutation",
        entity_type="flow_amount_override",
        entity_id="7",
        field_key="flow_amount",
        payload={
            "record_id": 7,
            "flow_amount": "125.00",
            "authoritative_revision": 5,
            "_snapshot_manifest": {
                "scope_key": scope.project_id,
                "view_key": scope.view_key,
                "revision": "flow:r2",
                "content_hash": "flow-payload-r2",
                "event_sequence": 2,
                "state": "ready",
                "presentation_contract_version": initial.presentation_contract_version,
                "missing_requirements": [],
                "total_count": 2,
                "full_content_hash": updated_hash,
                "logical_hash": updated_hash,
                "authoritative_footer": {
                    "row_count": 2,
                    "total_count": 2,
                    "values": {"flow_amount": 125.0, "split_amount": 100.0},
                },
            },
        },
    )

    updated = runtime._try_apply_complete_flow_event(
        scope,
        event,
        invalidation_version=invalidation_version,
    )

    assert updated is not None
    assert len(updated.payload["incremental_rows"]) == 2
    assert {
        row["values"]["flow_amount"] for row in updated.payload["rows"]
    } == {"125.00"}
    assert {
        row["values"]["flow_amount_override_revision"]
        for row in updated.payload["rows"]
    } == {5}
    assert {
        row["field_revisions"]["flow_amount"] for row in updated.payload["rows"]
    } == {5}
    assert {
        row["field_mutations"]["flow_amount"]["expected_revision"]
        for row in updated.payload["rows"]
    } == {5}
    assert updated.payload["incremental_verified"] is True
    assert adapter.manifest_calls == 1


def test_split_amount_sse_patches_leaf_and_row_revision_without_full_reload(tmp_path):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
        canonical_flow_content_hash,
    )

    scope = _scope()
    payload = _ui_payload(
        [
            {
                "id": "split-1",
                "row_id": "split-1",
                "record_id": 7,
                "source_key": "speed_lark",
                "record_key": "record-1",
                "flow_amount": "100.00",
                "split_amount": "100.00",
            }
        ]
    )
    row = payload["rows"][0]
    row["row_key"] = "split-1"
    row["entity_type"] = "split_row"
    row["entity_id"] = "split-1"
    row["row_revision"] = 1
    row["field_revisions"] = {
        "split_amount": 1,
        "recognized_project_name": 1,
    }
    row["field_mutations"] = {
        field: {
            "entity_type": "split_row",
            "entity_id": "split-1",
            "field_key": field,
            "revision_scope": "row",
            "expected_revision": 1,
        }
        for field in ("split_amount", "recognized_project_name")
    }
    initial_hash = canonical_flow_content_hash(payload["rows"])
    payload["paging"] = {
        "cursor": "",
        "next_cursor": "",
        "has_more": False,
        "page_count": 1,
        "total_count": 1,
        "base_total_count": 1,
        "logical_hash": initial_hash,
        "base_logical_hash": initial_hash,
        "query_hash": "",
        "full_content_hash": initial_hash,
        "result_content_hash": initial_hash,
    }
    initial = _manifest("flow:r1", payload, 1, scope=scope)
    adapter = _Adapter([initial], [_envelope(initial, payload)])
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "split-amount-sse.sqlite", protector=_Protector()),
    )
    runtime.load_authoritative_snapshot(scope)

    expected_row = {**row, "values": {**row["values"], "split_amount": "75.00"}}
    updated_hash = canonical_flow_content_hash([expected_row])
    invalidation_version = runtime._mark_scope_invalidated(scope)
    event = ChangeEvent(
        sequence=2,
        scope=scope,
        revision="flow:r2",
        content_hash="flow-payload-r2",
        event_type="mutation",
        entity_type="split_row",
        entity_id="split-1",
        field_key="split_amount",
        payload={
            "row_id": "split-1",
            "split_amount": "75.00",
            "revision": 2,
            "_snapshot_manifest": {
                "scope_key": scope.project_id,
                "view_key": scope.view_key,
                "revision": "flow:r2",
                "content_hash": "flow-payload-r2",
                "event_sequence": 2,
                "state": "ready",
                "presentation_contract_version": initial.presentation_contract_version,
                "missing_requirements": [],
                "total_count": 1,
                "full_content_hash": updated_hash,
                "logical_hash": updated_hash,
                "authoritative_footer": {
                    "row_count": 1,
                    "total_count": 1,
                    "values": {"flow_amount": 100.0, "split_amount": 75.0},
                },
            },
        },
    )

    updated = runtime._try_apply_complete_flow_event(
        scope,
        event,
        invalidation_version=invalidation_version,
    )

    assert updated is not None
    updated_row = updated.payload["rows"][0]
    assert updated_row["values"]["split_amount"] == "75.00"
    assert updated_row["row_revision"] == 2
    assert updated_row["field_revisions"] == {
        "split_amount": 2,
        "recognized_project_name": 2,
    }
    assert {
        descriptor["expected_revision"]
        for descriptor in updated_row["field_mutations"].values()
    } == {2}
    assert updated.payload["incremental_verified"] is True
    assert adapter.manifest_calls == 1


def test_verified_snapshot_store_roundtrips_a_verified_empty_flow_page(tmp_path):
    from costflow.services.cloud_runtime import VerifiedSnapshotStore

    payload = _ui_payload([])
    payload["paging"] = {
        "cursor": "",
        "next_cursor": "",
        "has_more": False,
        "page_count": 0,
        "total_count": 0,
        "logical_hash": "empty-logical",
        "base_total_count": 0,
        "base_logical_hash": "empty-logical",
        "query_hash": "",
        "full_content_hash": "empty-full",
        "result_content_hash": "empty-full",
    }
    manifest = _manifest("flow-empty", payload, 1)
    store = VerifiedSnapshotStore(tmp_path / "empty-flow.sqlite", protector=_Protector())

    store.activate_page(_envelope(manifest, payload))
    loaded = store.load_page(
        manifest.scope,
        cursor="",
        revision=manifest.revision,
        logical_hash=manifest.logical_hash,
        event_sequence=manifest.event_sequence,
    )

    assert loaded is not None
    assert loaded.payload["rows"] == []
    assert loaded.manifest.state == "verified_empty"


def test_verified_snapshot_store_invalidates_all_legacy_cache_tables_on_schema_upgrade(
    tmp_path,
):
    from costflow.services.cloud_runtime import VerifiedSnapshotStore

    path = tmp_path / "legacy-cache.sqlite"
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE verified_snapshots(
                cache_key TEXT PRIMARY KEY, scope_key TEXT, revision TEXT,
                content_hash TEXT, event_sequence INTEGER, payload BLOB, activated_at REAL
            );
            CREATE TABLE verified_snapshot_pages(
                page_key TEXT PRIMARY KEY, scope_key TEXT, cursor TEXT, revision TEXT,
                logical_hash TEXT, full_content_hash TEXT, total_count INTEGER,
                event_sequence INTEGER, content_hash TEXT, payload BLOB, activated_at REAL
            );
            CREATE TABLE verified_snapshot_row_owners(
                scope_key TEXT, revision TEXT, event_sequence INTEGER,
                row_key TEXT, page_key TEXT,
                PRIMARY KEY(scope_key,revision,event_sequence,row_key)
            );
            CREATE TABLE verified_snapshot_deltas(
                scope_key TEXT PRIMARY KEY, base_cache_key TEXT, base_revision TEXT,
                base_event_sequence INTEGER, base_total_count INTEGER,
                base_full_content_hash TEXT, revision TEXT, content_hash TEXT,
                event_sequence INTEGER, total_count INTEGER, full_content_hash TEXT,
                logical_hash TEXT, next_cursor TEXT, payload BLOB, activated_at REAL
            );
            INSERT INTO verified_snapshots VALUES('s','scope','r','h',1,x'00',0);
            INSERT INTO verified_snapshot_pages VALUES(
                'p','scope','','r','l','f',1,1,'h',x'00',0
            );
            INSERT INTO verified_snapshot_row_owners VALUES('scope','r',1,'row','p');
            INSERT INTO verified_snapshot_deltas VALUES(
                'scope','s','r',1,1,'f','r2','h2',2,1,'f2','l2','',x'00',0
            );
            """
        )

    VerifiedSnapshotStore(path, protector=_Protector())

    with sqlite3.connect(path) as conn:
        assert {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "verified_snapshots",
                "verified_snapshot_pages",
                "verified_snapshot_row_owners",
                "verified_snapshot_deltas",
            )
        } == {
            "verified_snapshots": 0,
            "verified_snapshot_pages": 0,
            "verified_snapshot_row_owners": 0,
            "verified_snapshot_deltas": 0,
        }


def test_http_runtime_uses_warm_verified_cache_without_an_http_observer(tmp_path):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        SessionReady,
        VerifiedSnapshotStore,
    )

    payload = _ui_payload([{"id": "flow-1", "amount": "10"}])
    payload["paging"] = {
        "cursor": "",
        "next_cursor": "",
        "page_count": 1,
        "total_count": 1,
        "has_more": False,
        "full_content_hash": "full-flow-r9",
        "logical_hash": "logical-flow-r9",
        "result_content_hash": "result-flow-r9",
    }
    manifest = _manifest("flow-r9", payload, 9)
    client = _HttpClient(
        [
            _Response(
                200,
                {
                    "scope_key": "p1",
                    "view_key": "flow",
                    "revision": manifest.revision,
                    "content_hash": manifest.content_hash,
                    "event_sequence": manifest.event_sequence,
                    "state": manifest.state,
                    "presentation_contract_version": (
                        manifest.presentation_contract_version
                    ),
                    "missing_requirements": list(manifest.missing_requirements),
                    "total_count": manifest.total_count,
                    "full_content_hash": manifest.full_content_hash,
                    "logical_hash": manifest.logical_hash,
                    "authoritative_footer": manifest.authoritative_footer,
                },
            ),
            _Response(
                200,
                {
                    "scope_key": "p1",
                    "view_key": "flow",
                    "revision": manifest.revision,
                    "content_hash": manifest.content_hash,
                    "event_sequence": manifest.event_sequence,
                    "state": manifest.state,
                    "presentation_contract_version": (
                        manifest.presentation_contract_version
                    ),
                    "missing_requirements": list(manifest.missing_requirements),
                    "total_count": manifest.total_count,
                    "full_content_hash": manifest.full_content_hash,
                    "logical_hash": manifest.logical_hash,
                    "authoritative_footer": manifest.authoritative_footer,
                    "payload": payload,
                },
            ),
        ]
    )
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True),
        client=client,
    )
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    runtime = HttpCloudRuntime(adapter, cache=store)
    assert runtime.load_authoritative_snapshot(_scope()).payload == payload
    assert [url.rsplit("/", 1)[-1] for _method, url, _kwargs in client.calls] == [
        "manifest",
        "snapshots",
    ]

    authoritative_footer = manifest.authoritative_footer
    warm_client = _HttpClient(
        [
            _Response(
                200,
                {
                    "scope_key": "p1",
                    "view_key": "flow",
                    "revision": manifest.revision,
                    "content_hash": manifest.content_hash,
                    "event_sequence": manifest.event_sequence,
                    "state": manifest.state,
                    "presentation_contract_version": (
                        manifest.presentation_contract_version
                    ),
                    "missing_requirements": list(manifest.missing_requirements),
                    "total_count": manifest.total_count,
                    "full_content_hash": manifest.full_content_hash,
                    "logical_hash": manifest.logical_hash,
                    "authoritative_footer": authoritative_footer,
                },
            )
        ]
    )
    warm_adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True),
        client=warm_client,
    )

    warm = HttpCloudRuntime(warm_adapter, cache=store).load_authoritative_snapshot(_scope())
    assert warm.payload["presentation"]["metadata"]["authoritative_footer"] == (
        authoritative_footer
    )
    assert [url.rsplit("/", 1)[-1] for _method, url, _kwargs in warm_client.calls] == ["manifest"]


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("scope_key", "p2", "scope_key mismatch"),
        ("view_key", "cost", "view_key mismatch"),
    ],
)
def test_http_runtime_rejects_mismatched_top_level_snapshot_scope(
    tmp_path,
    field,
    value,
    message,
):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        SessionReady,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    scope = _scope(view_key="cost_summary")
    payload = _ui_payload([{"id": "cost-1", "amount": "10"}], view_key="cost_summary")
    manifest = _manifest("cost-r9", payload, 9, scope=scope)
    response = {
        "scope_key": "p1",
        "view_key": "cost_summary",
        "revision": manifest.revision,
        "content_hash": manifest.content_hash,
        "event_sequence": manifest.event_sequence,
        "state": manifest.state,
        "presentation_contract_version": manifest.presentation_contract_version,
        "missing_requirements": list(manifest.missing_requirements),
        "payload": payload,
    }
    response[field] = value
    manifest_response = {
        "scope_key": "p1",
        "view_key": "cost_summary",
        "revision": manifest.revision,
        "content_hash": manifest.content_hash,
        "event_sequence": manifest.event_sequence,
        "state": manifest.state,
        "presentation_contract_version": manifest.presentation_contract_version,
        "missing_requirements": list(manifest.missing_requirements),
    }
    client = _HttpClient([_Response(200, manifest_response), _Response(200, response)])
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True),
        client=client,
    )
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector()),
    )

    with pytest.raises(SnapshotVerificationError, match=message):
        runtime.load_authoritative_snapshot(scope)


def test_manifest_projection_inventory_fails_closed_when_view_is_missing():
    from costflow.services.cloud_runtime import (
        HttpxCloudRuntimeAdapter,
        SessionReady,
        SnapshotVerificationError,
    )

    client = _HttpClient(
        [
            _Response(
                200,
                {
                    "scope_key": "p1",
                    "revision": "aggregate-r9",
                    "content_hash": "aggregate-h9",
                    "event_sequence": 9,
                    "projections": [
                        {
                            "view_key": "budget",
                            "revision": "budget-r9",
                            "content_hash": "budget-h9",
                            "event_sequence": 8,
                        }
                    ],
                },
            )
        ]
    )
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True),
        client=client,
    )

    with pytest.raises(SnapshotVerificationError, match="requested projection"):
        adapter.fetch_snapshot_manifest(_scope())


def test_repeated_session_unknown_is_not_retried_a_second_time():
    from costflow.services.cloud_runtime import (
        CloudRuntimeAuthError,
        HttpxCloudRuntimeAdapter,
        SessionReady,
    )

    response = {
        "code": "session_unknown",
        "message": "session is not active",
        "diagnostics_id": "d-repeat",
    }
    client = _HttpClient([_Response(401, response), _Response(401, response)])
    registrations = []
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: (
            registrations.append(True) or SessionReady(user_id="u1", session_id="s1", active=True)
        ),
        client=client,
    )

    with pytest.raises(CloudRuntimeAuthError) as caught:
        adapter.fetch_snapshot_manifest(_scope())

    assert caught.value.code == "session_unknown"
    assert caught.value.diagnostics_id == "d-repeat"
    assert registrations == [True]
    assert len(client.calls) == 2


def test_other_401_fails_closed_without_session_retry_and_exposes_diagnostics_id():
    from costflow.services.cloud_runtime import CloudRuntimeAuthError, HttpxCloudRuntimeAdapter

    client = _HttpClient(
        [
            _Response(
                401,
                {
                    "code": "session_revoked",
                    "message": "revoked",
                    "diagnostics_id": "diag-revoked",
                },
            )
        ]
    )
    registrations = []
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: registrations.append(True),
        client=client,
    )

    with pytest.raises(CloudRuntimeAuthError) as caught:
        adapter.fetch_snapshot_manifest(_scope())

    assert caught.value.code == "session_revoked"
    assert caught.value.diagnostics_id == "diag-revoked"
    assert registrations == []
    assert len(client.calls) == 1


def test_auth_error_uses_diagnostics_header_when_body_omits_it():
    from costflow.services.cloud_runtime import CloudRuntimeAuthError, HttpxCloudRuntimeAdapter

    client = _HttpClient(
        [
            _Response(
                401,
                {"code": "session_revoked", "message": "revoked"},
                headers={"X-CostFlow-Diagnostics-Id": "diag-from-header"},
            )
        ]
    )
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: pytest.fail("must not re-register revoked session"),
        client=client,
    )

    with pytest.raises(CloudRuntimeAuthError) as caught:
        adapter.fetch_snapshot_manifest(_scope())

    assert caught.value.diagnostics_id == "diag-from-header"


def test_revision_conflict_exposes_authoritative_value_revision_and_actor():
    from costflow.services.cloud_runtime import (
        CloudRuntimeConflictError,
        HttpxCloudRuntimeAdapter,
        MutationCommand,
        SessionReady,
    )

    client = _HttpClient(
        [
            _Response(
                409,
                {
                    "code": "revision_conflict",
                    "message": "field changed on the server",
                    "current_value": "server-value",
                    "current_revision": "field-r8",
                    "modified_by": "u2",
                    "modified_at": "2026-07-13T12:00:00Z",
                    "diagnostics_id": "diag-conflict",
                },
            )
        ]
    )
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True),
        client=client,
    )
    command = MutationCommand(
        operation="update_field",
        entity_type="flow",
        entity_id="row-1",
        field_key="description",
        expected_revision="field-r7",
        payload={"value": "my-value"},
        idempotency_key="idem-1",
        client_mutation_id="cm-1",
    )

    with pytest.raises(CloudRuntimeConflictError) as caught:
        adapter.submit_mutation(command)

    assert caught.value.current_value == "server-value"
    assert caught.value.current_revision == "field-r8"
    assert caught.value.modified_by == "u2"
    assert caught.value.modified_at == "2026-07-13T12:00:00Z"
    assert caught.value.diagnostics_id == "diag-conflict"


@pytest.mark.parametrize(
    "response",
    [
        {"payload": {}, "content_hash": "h1", "event_sequence": 1},
        {"revision": "r1", "payload": {}, "event_sequence": 1},
        {"revision": "r1", "payload": {}, "content_hash": "h1"},
        {"revision": "r1", "content_hash": "h1", "event_sequence": 1},
    ],
)
def test_successful_mutation_requires_complete_authoritative_response(response):
    from costflow.services.cloud_runtime import (
        HttpxCloudRuntimeAdapter,
        MutationCommand,
        SessionReady,
        SnapshotVerificationError,
    )

    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True),
        client=_HttpClient([_Response(200, response)]),
    )
    command = MutationCommand(
        operation="update_field",
        entity_type="flow",
        entity_id="row-1",
        field_key="description",
        expected_revision="field-r7",
        payload={"value": "my-value"},
        idempotency_key="idem-1",
        client_mutation_id="cm-1",
    )

    with pytest.raises(SnapshotVerificationError, match="mutation response"):
        adapter.submit_mutation(command)


@pytest.mark.parametrize("predecessor", [None, 0, 6, True, -1, 7, "6"])
def test_http_mutation_preserves_and_checks_scoped_delivery(predecessor):
    from costflow.services.cloud_runtime import (
        HttpxCloudRuntimeAdapter,
        MutationScopeEvent,
        SnapshotVerificationError,
    )

    payload = {"revision": "r1", "authoritative": {}, "content_hash": "h1", "event_sequence": 7,
        "scope_events": [{"scope_key": "project-1", "event_sequence": 7, "previous_scope_sequence": predecessor}]}
    if predecessor is not None and (type(predecessor) is not int or not 0 <= predecessor < 7):
        with pytest.raises(SnapshotVerificationError):
            HttpxCloudRuntimeAdapter._mutation_result(payload)
    else:
        result = HttpxCloudRuntimeAdapter._mutation_result(payload)
        assert result.scope_events == (MutationScopeEvent("project-1", 7, predecessor),)
        assert result.payload == {} and result.content_hash == "h1"


def test_http_adapter_lists_and_validates_recoverable_mutations():
    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter, SessionReady

    client = _HttpClient(
        [
            _Response(
                200,
                {
                    "items": [
                        {
                            "audit_id": "audit-1",
                            "operation_id": "operation-1",
                            "diagnostics_id": "diagnostics-1",
                            "user_id": "user-1",
                            "entity_key": "project_master:project-1",
                            "entity_type": "project_master",
                            "entity_id": "project-1",
                            "expected_revision": 7,
                            "payload": {"project_id": "project-1"},
                            "created_at": "2026-08-15T00:00:00Z",
                        }
                    ]
                },
            )
        ]
    )
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True),
        client=client,
    )

    items = adapter.list_recoverable_mutations(limit=10)

    assert [(item.entity_type, item.entity_id, item.expected_revision) for item in items] == [
        ("project_master", "project-1", "7")
    ]
    assert client.calls[0][2]["params"] == {"limit": "10", "offset": "0"}


def test_http_sse_sends_last_event_id_and_parses_sequence():
    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter, SessionReady

    client = _StreamingHttpClient(
        [
            "id: 9",
            "event: mutation",
            'data: {"sequence":9,"revision":"r9","content_hash":"h9","payload":{"id":"1"}}',
            "",
        ]
    )
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True),
        client=client,
    )

    event = next(adapter.stream_scope_changes(_scope(), last_event_id=8))

    assert event.sequence == 9
    assert client.stream_calls[0][2]["headers"]["Last-Event-ID"] == "8"


def test_http_sse_admission_requires_successful_stream_response():
    from costflow.services.cloud_runtime import (
        CloudRuntimeAuthError,
        HttpxCloudRuntimeAdapter,
        SessionReady,
    )

    admitted = threading.Event()
    client = _SequencedStreamingHttpClient(
        [
            _StreamResponse(
                [],
                status=401,
                payload={"code": "invalid_token", "message": "denied"},
            ),
            _StreamResponse(
                [
                    "id: 9",
                    "event: mutation",
                    'data: {"sequence":9,"revision":"r9","content_hash":"h9","payload":{}}',
                    "",
                ]
            ),
        ]
    )
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True),
        client=client,
    )

    with pytest.raises(CloudRuntimeAuthError):
        next(
            adapter.stream_scope_changes(
                _scope(),
                last_event_id=8,
                admission_event=admitted,
            )
        )
    assert admitted.is_set() is False

    changes = adapter.stream_scope_changes(
        _scope(),
        last_event_id=8,
        admission_event=admitted,
    )
    event = next(changes)
    assert event.sequence == 9
    assert admitted.is_set() is True
    changes.close()
    assert admitted.is_set() is False


def test_runtime_reconnect_requires_new_stream_admission(tmp_path):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        CloudRuntimeError,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
    )

    scope = _scope()
    payload = _ui_payload([{"id": "1"}])
    manifest = _manifest("r1", payload, 1)
    event = ChangeEvent(
        sequence=2,
        scope=scope,
        revision="r2",
        content_hash="h2",
        event_type="mutation",
        payload={},
    )

    class ReconnectingAdapter(_Adapter):
        def __init__(self):
            super().__init__([manifest], [_envelope(manifest, payload)])
            self.admission_states = []

        def stream_scope_changes(
            self,
            scope,
            *,
            last_event_id,
            stop_event=None,
            admission_event=None,
        ):
            del scope, last_event_id, stop_event
            assert admission_event is not None
            self.admission_states.append(admission_event.is_set())
            admission_event.set()
            if len(self.admission_states) == 1:
                raise CloudRuntimeError("stream disconnected")
            yield event

    adapter = ReconnectingAdapter()
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector()),
        reconnect_delay_seconds=0,
    )
    admitted = threading.Event()
    changes = runtime.subscribe_scope_changes(
        scope,
        last_event_id=1,
        admission_event=admitted,
    )

    assert next(changes).event_type == "stream_disconnected"
    assert admitted.is_set() is False
    assert next(changes).event_type == "snapshot_reloaded"
    assert admitted.is_set() is False
    assert next(changes) == event
    assert admitted.is_set() is True
    assert adapter.admission_states == [False, False]


def test_http_sse_session_unknown_announces_boundary_before_outer_reconnect():
    from costflow.services.cloud_runtime import (
        CloudRuntimeError,
        HttpxCloudRuntimeAdapter,
        SessionReady,
    )

    client = _SequencedStreamingHttpClient(
        [
            _StreamResponse(
                [],
                status=401,
                payload={"code": "session_unknown", "message": "register again"},
            ),
            _StreamResponse(
                [
                    "id: 9",
                    "event: mutation",
                    'data: {"sequence":9,"revision":"r9","content_hash":"h9","payload":{}}',
                    "",
                ]
            ),
        ]
    )
    registrations = []
    boundaries = []
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: (
            registrations.append(True) or SessionReady(user_id="u1", session_id="s1", active=True)
        ),
        session_boundary_callback=boundaries.append,
        client=client,
    )

    with pytest.raises(CloudRuntimeError, match="revalidation"):
        next(adapter.stream_scope_changes(_scope(), last_event_id=8))

    assert registrations == [True]
    assert [ready.session_id for ready in boundaries] == ["s1"]
    assert len(client.stream_calls) == 1


def test_all_http_runtime_calls_send_client_version_required_by_426_gate():
    import costflow
    from costflow.services.cloud_runtime import (
        CloudScope,
        HttpxCloudRuntimeAdapter,
        JobCommand,
        MutationCommand,
        SessionReady,
        SnapshotManifest,
    )

    scope = CloudScope(account_id="u1", org_id="org1", project_id="p1", view_key="flow")
    manifest = SnapshotManifest(
        scope=scope,
        revision="r1",
        content_hash="h1",
        event_sequence=1,
    )
    client = _RequestAndStreamHttpClient(
        [
                _Response(
                    200,
                    {
                        "view_key": "flow",
                        "revision": "r1",
                        "content_hash": "h1",
                        "event_sequence": 1,
                    },
                ),
            _Response(
                200,
                {
                    "scope_key": "p1",
                    "view_key": "flow",
                    "manifest": {
                        "revision": "r1",
                        "content_hash": "h1",
                        "event_sequence": 1,
                    },
                    "payload": {},
                },
            ),
            _Response(
                200,
                {
                    "revision": "r2",
                    "content_hash": "h2",
                    "event_sequence": 2,
                    "payload": {},
                },
            ),
            _Response(200, {"job_id": "job-1", "status": "queued", "progress": 0}),
            _Response(
                200,
                {
                    "job_id": "job-1",
                    "status": "succeeded",
                    "progress": 1,
                    "output_revision": "projection-r2",
                },
            ),
        ],
        _StreamResponse(
            [
                "id: 3",
                "event: mutation",
                'data: {"sequence":3,"revision":"r3","content_hash":"h3","payload":{}}',
                "",
            ]
        ),
    )
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True),
        client=client,
    )

    adapter.fetch_snapshot_manifest(scope)
    adapter.fetch_snapshot(manifest)
    adapter.submit_mutation(
        MutationCommand(
            operation="update_field",
            entity_type="flow",
            entity_id="row-1",
            field_key="amount",
            expected_revision="field-r1",
            revision_scope="field",
            payload={"value": "1"},
            idempotency_key="mutation-idem",
            client_mutation_id="client-mutation-1",
        )
    )
    adapter.start_job(
        JobCommand(
            job_type="recalculate",
            scope=scope,
            idempotency_key="job-idem",
            client_job_id="client-job-1",
        )
    )
    adapter.observe_job("job-1")
    assert next(adapter.stream_scope_changes(scope, last_event_id=2)).sequence == 3

    calls = [*client.calls, *client.stream_calls]
    assert len(calls) == 6
    assert client.calls[2][2]["json"]["revision_scope"] == "field"
    assert {call[2]["headers"]["X-CostFlow-Client-Version"] for call in calls} == {
        costflow.__version__
    }


@pytest.mark.parametrize(
    ("method", "response", "expected_job_id", "message"),
    [
        ("start", {"job_id": "", "status": "queued", "progress": 0}, "", "job id"),
        ("start", {"job_id": 1, "status": "queued", "progress": 0}, "", "job id"),
        ("start", {"job_id": "job-1", "status": "", "progress": 0}, "", "status"),
        ("start", {"job_id": "job-1", "status": " queued ", "progress": 0}, "", "status"),
        (
            "start",
            {"job_id": "job-1", "status": "unknown", "progress": 0},
            "",
            "status",
        ),
        ("start", {"job_id": "job-1", "status": "queued", "progress": -0.1}, "", "progress"),
        ("start", {"job_id": "job-1", "status": "queued", "progress": 1.1}, "", "progress"),
        ("start", {"job_id": "job-1", "status": "queued"}, "", "progress"),
        ("start", {"job_id": "job-1", "status": "queued", "progress": "0.5"}, "", "progress"),
        ("start", {"job_id": "job-1", "status": "queued", "progress": "nan"}, "", "progress"),
        (
            "start",
            {"job_id": "job-1", "status": "succeeded", "progress": 1},
            "",
            "output revision",
        ),
        (
            "start",
            {
                "job_id": "job-1",
                "status": "succeeded",
                "progress": 1,
                "output_revision": True,
            },
            "",
            "output revision",
        ),
        (
            "observe",
            {
                "job_id": "job-other",
                "status": "succeeded",
                "progress": 1,
                "output_revision": "r2",
            },
            "job-1",
            "job id mismatch",
        ),
    ],
)
def test_http_jobs_fail_closed_on_invalid_authority(method, response, expected_job_id, message):
    from costflow.services.cloud_runtime import (
        HttpxCloudRuntimeAdapter,
        JobCommand,
        SessionReady,
        SnapshotVerificationError,
    )

    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True),
        client=_HttpClient([_Response(200, response)]),
    )

    with pytest.raises(SnapshotVerificationError, match=message):
        if method == "observe":
            adapter.observe_job(expected_job_id)
        else:
            adapter.start_job(
                JobCommand(
                    job_type="recalculate",
                    scope=_scope(),
                    idempotency_key="job-idem",
                    client_job_id="client-job-1",
                )
            )


@pytest.mark.parametrize("project_ids", [(), ("p1",), ("p1", "p2")])
def test_http_job_scope_matches_server_string_scope_and_project_list(project_ids):
    from business_api.models import ComputeJobStartRequest
    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter, JobCommand, SessionReady

    client = _HttpClient([_Response(200, {"job_id": "job-1", "status": "queued", "progress": 0})])
    adapter = HttpxCloudRuntimeAdapter(base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token", session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True), client=client)
    scope = _scope(project_id="p1" if len(project_ids) < 2 else "__org__", project_ids=project_ids)
    adapter.start_job(JobCommand(job_type="recalculate_project_rollups", scope=scope,
        idempotency_key="job-idem", client_job_id="client-job-1"))
    wire = client.calls[0][2]["json"]
    request = ComputeJobStartRequest.model_validate(wire)
    assert request.scope == {"account_id": scope.account_id, "org_id": scope.org_id,
                            "project_id": scope.project_id, "view_key": scope.view_key}
    assert request.project_ids == list(project_ids)
    assert request.client_job_id == "client-job-1" and request.idempotency_key == "job-idem"


def test_http_job_normalizes_server_integer_output_revision() -> None:
    from costflow.services.cloud_runtime import (
        HttpxCloudRuntimeAdapter,
        JobCommand,
        SessionReady,
    )

    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady(user_id="u1", session_id="s1", active=True),
        client=_HttpClient(
            [
                _Response(
                    200,
                    {
                        "job_id": "job-1",
                        "status": "succeeded",
                        "progress": 1,
                        "output_revision": 2,
                    },
                )
            ]
        ),
    )

    status = adapter.start_job(JobCommand(job_type="recalculate_project_rollups", scope=_scope()))

    assert status.output_revision == "2"


def test_http_sse_repeated_session_unknown_does_not_reregister_twice():
    from costflow.services.cloud_runtime import (
        CloudRuntimeAuthError,
        CloudRuntimeError,
        HttpxCloudRuntimeAdapter,
        SessionReady,
    )

    rejected = _StreamResponse(
        [],
        status=401,
        payload={"code": "session_unknown", "message": "register again"},
    )
    client = _SequencedStreamingHttpClient([rejected, rejected])
    registrations = []
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: (
            registrations.append(True) or SessionReady(user_id="u1", session_id="s1", active=True)
        ),
        client=client,
    )

    with pytest.raises(CloudRuntimeError, match="revalidation"):
        next(adapter.stream_scope_changes(_scope(), last_event_id=8))
    with pytest.raises(CloudRuntimeAuthError) as caught:
        next(adapter.stream_scope_changes(_scope(), last_event_id=8))

    assert caught.value.code == "session_unknown"
    assert registrations == [True]


@pytest.mark.parametrize(
    "response",
    [
        _FailingStreamResponse(OSError("connection reset")),
        _StreamResponse(["data: not-json", ""]),
    ],
)
def test_http_sse_transport_and_parse_errors_use_heartbeat_safe_timeout(response):
    from costflow.services.cloud_runtime import CloudRuntimeError, HttpxCloudRuntimeAdapter

    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: pytest.fail("transport errors must not re-register session"),
        client=_SequencedStreamingHttpClient([response]),
        sse_read_timeout_seconds=0.2,
    )

    with pytest.raises(CloudRuntimeError, match="SSE"):
        next(adapter.stream_scope_changes(_scope(), last_event_id=8))

    assert adapter._client.stream_calls[0][2]["timeout"] == 20.0


def test_incomplete_change_event_reloads_authoritative_snapshot(tmp_path):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
    )

    payload = _ui_payload([{"id": "1", "amount": "2"}])
    manifest = _manifest("r2", payload, 2)
    incomplete = ChangeEvent(
        sequence=2,
        scope=_scope(),
        revision="",
        content_hash="",
        event_type="mutation",
        payload=None,
    )
    runtime = HttpCloudRuntime(
        _Adapter([manifest], [_envelope(manifest, payload)], [[incomplete]]),
        cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector()),
        reconnect_delay_seconds=0,
    )

    event = next(runtime.subscribe_scope_changes(_scope(), last_event_id=1))

    assert event.event_type == "snapshot_reloaded"
    assert event.revision == "r2"
    assert event.payload == payload


def test_memory_runtime_implements_same_five_capabilities():
    from costflow.services.cloud_runtime import JobCommand, MemoryCloudRuntime, MutationCommand

    payload = _ui_payload([])
    manifest = _manifest("r1", payload, 1)
    runtime = MemoryCloudRuntime([_envelope(manifest, payload)])

    assert runtime.ensure_session_ready().active is True
    assert runtime.load_authoritative_snapshot(_scope()).manifest.revision == "r1"
    mutation = runtime.submit_mutation(
        MutationCommand(
            operation="update",
            entity_type="flow",
            entity_id="1",
            expected_revision="r1",
            payload={"amount": "1"},
            idempotency_key="idem-1",
            client_mutation_id="cm-1",
        )
    )
    assert mutation.revision
    job = runtime.start_job(
        JobCommand(
            job_type="recalculate",
            scope=_scope(),
            payload={},
            idempotency_key="job-idem-1",
            client_job_id="cj-1",
        )
    )
    assert runtime.observe_job(job.job_id).job_id == job.job_id


def test_job_and_sse_reject_unknown_view_before_adapter_io():
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        JobCommand,
        SnapshotVerificationError,
    )

    adapter = _Adapter([], [])
    runtime = HttpCloudRuntime(adapter)
    invalid_scope = _scope(view_key="not-a-viewmode")

    with pytest.raises(SnapshotVerificationError, match="view key"):
        runtime.start_job(
            JobCommand(
                job_type="recalculate",
                scope=invalid_scope,
                payload={},
                idempotency_key="job-idem",
                client_job_id="client-job",
            )
        )
    with pytest.raises(SnapshotVerificationError, match="view key"):
        next(runtime.subscribe_scope_changes(invalid_scope))

    assert adapter.subscribe_after == []


def test_internal_ai_snapshot_uses_the_same_manifest_payload_and_hash_gate(tmp_path):
    from costflow.services.cloud_runtime import (
        CLOUD_AUTHORITY_SNAPSHOT_KEYS,
        CLOUD_INTERNAL_SNAPSHOT_KEYS,
        CLOUD_UI_VIEW_KEYS,
        HttpCloudRuntime,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
    )

    assert "ai_cost_analysis" in CLOUD_INTERNAL_SNAPSHOT_KEYS
    assert "ai_cost_analysis" in CLOUD_AUTHORITY_SNAPSHOT_KEYS
    assert "ai_cost_analysis" not in CLOUD_UI_VIEW_KEYS

    scope = _scope(view_key="ai_cost_analysis")
    payload = _ui_payload(
        [{"id": "analysis-1", "status": "pending", "rows_json": []}],
        view_key="ai_cost_analysis",
    )
    manifest = _manifest("ai-r1", payload, 7, scope=scope)
    runtime = HttpCloudRuntime(
        _Adapter([manifest], [_envelope(manifest, payload)]),
        cache=VerifiedSnapshotStore(
            tmp_path / "ai-cache.sqlite",
            protector=_Protector(),
        ),
    )

    assert runtime.load_authoritative_snapshot(scope).payload == payload

    tampered_payload = json.loads(json.dumps(payload))
    tampered_payload["rows"][0]["values"]["status"] = "applied"
    newer_manifest = _manifest("ai-r2", payload, 8, scope=scope)
    tampered = HttpCloudRuntime(
        _Adapter(
            [newer_manifest],
            [_envelope(newer_manifest, tampered_payload)],
        ),
        cache=VerifiedSnapshotStore(
            tmp_path / "ai-tampered-cache.sqlite",
            protector=_Protector(),
        ),
    )
    with pytest.raises(SnapshotVerificationError, match="content hash"):
        tampered.load_authoritative_snapshot(scope)


@pytest.mark.parametrize("validation", [False, True])
def test_runtime_factory_negotiates_flow_delta_for_matching_deployment(tmp_path, monkeypatch, validation):
    from costflow import deployment
    from costflow.services.cloud_runtime import VerifiedSnapshotStore, build_cloud_runtime

    monkeypatch.setattr(deployment, "IS_VALIDATION", validation)
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    adapter = build_cloud_runtime(None, None, cache=store)._adapter
    try:
        assert adapter._flow_bundle_enabled and adapter._flow_root_enabled
        assert adapter._flow_bucket_rows_enabled and adapter._flow_row_hash_schema == "flow_row_buckets.v1"
        assert adapter._compact_receipts_enabled
        assert adapter._project_facts_schema == "project_facts.v3"
    finally:
        adapter.close()


def test_runtime_factory_uses_public_endpoint_unless_dev_override_is_explicit(tmp_path):
    from costflow.services.cloud_runtime import VerifiedSnapshotStore, build_cloud_runtime

    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    production = build_cloud_runtime(None, None, cache=store)
    development = build_cloud_runtime(
        None,
        None,
        cache=store,
        base_url="https://dev.costflow.invalid/business-api",
        verify=False,
    )
    try:
        assert production._adapter._base_url == "https://api.costflowx.com/business-api"
        assert development._adapter._base_url == "https://dev.costflow.invalid/business-api"
    finally:
        production._adapter.close()
        development._adapter.close()


def test_runtime_factory_uses_configured_business_endpoint(tmp_path):
    from costflow.db import SettingsDAO, open_db
    from costflow.services.business_api_client import SETTING_BUSINESS_API_URL
    from costflow.services.cloud_runtime import VerifiedSnapshotStore, build_cloud_runtime

    database = open_db(str(tmp_path / "settings.db"))
    SettingsDAO(database).set(
        SETTING_BUSINESS_API_URL,
        "http://127.0.0.1:18547",
    )
    runtime = build_cloud_runtime(
        database,
        None,
        cache=VerifiedSnapshotStore(
            tmp_path / "cache.sqlite",
            protector=_Protector(),
        ),
    )
    try:
        assert runtime._adapter._base_url == "http://127.0.0.1:18547"
    finally:
        runtime._adapter.close()
        database.close()


def test_runtime_factory_preserves_structured_reregistration_failure(tmp_path):
    from costflow.services.cloud import CloudSessionReadyError
    from costflow.services.cloud_runtime import (
        CloudRuntimeAuthError,
        VerifiedSnapshotStore,
        build_cloud_runtime,
    )

    class _Cloud:
        is_session_ready = True

        def current_user_id(self):
            return "u1"

        def session_id(self):
            return "s1"

        def current_project_ids(self):
            return ("p1",)

        def ensure_active_session(self, *, force=False):
            assert force is True
            raise CloudSessionReadyError(
                "scope mismatch",
                code="session_scope_mismatch",
                diagnostics_id="diag-scope-2",
            )

        def _access_token(self):
            return "token"

    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    runtime = build_cloud_runtime(None, _Cloud(), cache=store)
    try:
        with pytest.raises(CloudRuntimeAuthError) as exc_info:
            runtime._adapter._session_registrar()
        assert exc_info.value.code == "session_scope_mismatch"
        assert exc_info.value.diagnostics_id == "diag-scope-2"
    finally:
        runtime._adapter.close()

@pytest.mark.parametrize("compressed,total_known", [(False, True), (True, True), (True, False)])
def test_snapshot_transfer_progress_uses_wire_bytes_without_authorizing_payload(compressed, total_known):
    import gzip

    import httpx

    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter

    payload = {"payload": {"rows": [{"id": "r1", "text": "x" * 150000}]}}
    plain = json.dumps(payload).encode()
    wire = gzip.compress(plain) if compressed else plain

    class Chunks(httpx.SyncByteStream):
        def __iter__(self):
            for offset in range(0, len(wire), 73):
                yield wire[offset:offset + 73]

    headers = {"Content-Encoding": "gzip"} if compressed else {}
    if total_known:
        headers["Content-Length"] = str(len(wire))
    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, headers=headers, stream=Chunks())))
    adapter = HttpxCloudRuntimeAdapter(base_url="https://example.invalid", token_provider=lambda: "test",
        session_id_provider=lambda: "test", session_registrar=lambda: None, client=client)
    events = []
    with adapter.snapshot_transfer_progress(lambda *args: events.append(args)):
        assert adapter._request("GET", "/runtime/snapshots") == payload
    assert events[0] == ("request", 0, 0)
    assert events[-1] == ("verify", 0, 0)
    downloads = [e for e in events if e[0] == "download"]
    assert downloads and all(0 <= e[1] <= len(wire) for e in downloads)
    assert all(e[2] == (len(wire) if total_known else 0) for e in downloads)
    assert getattr(adapter._transfer_local, "callback", None) is None
    client.close()
