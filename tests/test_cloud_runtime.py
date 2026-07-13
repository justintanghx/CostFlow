from __future__ import annotations

import json
from collections.abc import Iterable

import pytest


class _Protector:
    def protect(self, plaintext: bytes) -> bytes:
        return b"protected:" + plaintext

    def unprotect(self, ciphertext: bytes) -> bytes:
        prefix = b"protected:"
        if not ciphertext.startswith(prefix):
            raise ValueError("invalid protected payload")
        return ciphertext[len(prefix) :]


def test_production_defaults_use_filed_domain_without_ip_fallback():
    from costflow.services.business_api_client import DEFAULT_BUSINESS_API_URL
    from costflow.services.cloud import DEFAULT_ADMIN_API_URL, DEFAULT_SUPABASE_URL
    from costflow.services.cloud_ai import DEFAULT_GATEWAY_URL

    assert DEFAULT_SUPABASE_URL == "https://api.costflowx.com"
    assert DEFAULT_BUSINESS_API_URL == "https://api.costflowx.com/business-api"
    assert DEFAULT_ADMIN_API_URL == "https://api.costflowx.com/admin-api"
    assert DEFAULT_GATEWAY_URL == "https://api.costflowx.com/ai"
    assert all("124.223.205.189" not in value for value in (
        DEFAULT_SUPABASE_URL,
        DEFAULT_BUSINESS_API_URL,
        DEFAULT_ADMIN_API_URL,
        DEFAULT_GATEWAY_URL,
    ))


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

    def submit_mutation(self, command):
        raise AssertionError("unused")

    def start_job(self, command):
        raise AssertionError("unused")

    def observe_job(self, job_id):
        raise AssertionError("unused")

    def stream_scope_changes(self, scope, *, last_event_id, stop_event=None) -> Iterable:
        self.subscribe_after.append(last_event_id)
        stream = self.event_streams.pop(0)
        if isinstance(stream, Exception):
            raise stream
        yield from stream


def _scope():
    from costflow.services.cloud_runtime import CloudScope

    return CloudScope(account_id="u1", org_id="org1", project_id="p1", view_key="flow")


def _manifest(revision: str, payload: dict, sequence: int):
    from costflow.services.cloud_runtime import SnapshotManifest, canonical_content_hash

    return SnapshotManifest(
        scope=_scope(),
        revision=revision,
        content_hash=canonical_content_hash(payload),
        event_sequence=sequence,
    )


def _envelope(manifest, payload):
    from costflow.services.cloud_runtime import SnapshotEnvelope

    return SnapshotEnvelope(manifest=manifest, payload=payload)


def test_validated_cache_requires_online_manifest_and_switches_atomically(tmp_path):
    from costflow.services.cloud_runtime import (
        CloudRuntimeError,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
    )

    payload_v1 = {"rows": [{"id": "1", "amount": "10"}]}
    payload_v2 = {"rows": [{"id": "1", "amount": "20"}]}
    m1 = _manifest("r1", payload_v1, 1)
    m2 = _manifest("r2", payload_v2, 2)
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())

    first = HttpCloudRuntime(_Adapter([m1], [_envelope(m1, payload_v1)]), cache=store)
    assert first.load_authoritative_snapshot(_scope()).payload == payload_v1

    offline = HttpCloudRuntime(
        _Adapter([CloudRuntimeError("manifest unavailable")], []),
        cache=store,
    )
    with pytest.raises(CloudRuntimeError, match="manifest unavailable"):
        offline.load_authoritative_snapshot(_scope())

    failed_upgrade = HttpCloudRuntime(
        _Adapter([m2], [CloudRuntimeError("download interrupted")]),
        cache=store,
    )
    with pytest.raises(CloudRuntimeError, match="download interrupted"):
        failed_upgrade.load_authoritative_snapshot(_scope())
    assert store.load(m1) is not None
    assert store.load(m2) is None

    upgraded = HttpCloudRuntime(_Adapter([m2], [_envelope(m2, payload_v2)]), cache=store)
    assert upgraded.load_authoritative_snapshot(_scope()).payload == payload_v2
    assert store.load(m1) is None
    assert store.load(m2) is not None


def test_matching_online_manifest_may_publish_verified_cache_without_redownload(tmp_path):
    from costflow.services.cloud_runtime import HttpCloudRuntime, VerifiedSnapshotStore

    payload = {"rows": [{"id": "1"}]}
    manifest = _manifest("r1", payload, 7)
    store = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    store.activate(_envelope(manifest, payload))
    adapter = _Adapter([manifest], [])

    result = HttpCloudRuntime(adapter, cache=store).load_authoritative_snapshot(_scope())

    assert result.payload == payload
    assert adapter.manifest_calls == 1
    assert adapter.snapshot_calls == 0


def test_authoritative_snapshot_accepts_list_payload_with_same_canonical_hash_rule(tmp_path):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotEnvelope,
        SnapshotManifest,
        VerifiedSnapshotStore,
        canonical_content_hash,
    )

    payload = [{"id": "1", "amount": "10"}, {"id": "2", "amount": "20"}]
    manifest = SnapshotManifest(
        scope=_scope(),
        revision="r-list",
        content_hash=canonical_content_hash(payload),
        event_sequence=3,
    )
    runtime = HttpCloudRuntime(
        _Adapter([manifest], [SnapshotEnvelope(manifest=manifest, payload=payload)]),
        cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector()),
    )

    assert runtime.load_authoritative_snapshot(_scope()).payload == payload


def test_sse_gap_and_hash_mismatch_force_authoritative_snapshot_reload(tmp_path):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
    )

    payload = {"rows": [{"id": "1"}]}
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


def test_sse_previous_hash_mismatch_reloads_even_without_sequence_gap(tmp_path):
    from costflow.services.cloud_runtime import (
        ChangeEvent,
        HttpCloudRuntime,
        VerifiedSnapshotStore,
    )

    payload_v1 = {"rows": [{"id": "1", "amount": "1"}]}
    payload_v2 = {"rows": [{"id": "1", "amount": "2"}]}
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
    adapter = _Adapter([], [], [CloudRuntimeError("disconnect"), [event]])
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector()),
        reconnect_delay_seconds=0,
        max_reconnect_attempts=1,
    )

    received = next(runtime.subscribe_scope_changes(_scope(), last_event_id=1))

    assert received == event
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


class _StreamResponse(_Response):
    def __init__(self, lines):
        super().__init__(200, {})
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


def test_session_unknown_reregisters_and_retries_exactly_once():
    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter, SessionReady

    client = _HttpClient(
        [
            _Response(
                401,
                {
                    "code": "session_unknown",
                    "message": "session is not active",
                    "diagnostics_id": "d1",
                },
            ),
            _Response(200, {"revision": "r1", "content_hash": "h1", "event_sequence": 1}),
        ]
    )
    registrations = []
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token",
        session_id_provider=lambda: "s1",
        session_registrar=lambda: registrations.append(True)
        or SessionReady(user_id="u1", session_id="s1", active=True),
        client=client,
    )

    adapter.fetch_snapshot_manifest(_scope())

    assert len(client.calls) == 2
    assert registrations == [True]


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
    assert client.calls[0][2]["params"] == {"scope_key": "p1", "view_key": "flow"}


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
        session_registrar=lambda: registrations.append(True)
        or SessionReady(user_id="u1", session_id="s1", active=True),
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


def test_memory_runtime_implements_same_five_capabilities():
    from costflow.services.cloud_runtime import JobCommand, MemoryCloudRuntime, MutationCommand

    payload = {"rows": []}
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
