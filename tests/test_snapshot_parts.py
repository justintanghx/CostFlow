import base64
import copy
import json

import pytest

from costflow.services.snapshot_parts import index_payload, read_changed_payload


def test_changed_bytes_round_trip_reordering_removal_and_no_change():
    before = {"rows": [{"row_key": str(i), "amount": i, "project": "项目" + str(i % 5)} for i in range(1200)]}
    after = copy.deepcopy(before)
    after["rows"][541]["amount"] = 536
    after["rows"] = after["rows"][50:] + after["rows"][:49] + [{"row_key": "new", "amount": 16}]
    root, nodes = index_payload(after)
    _, known = index_payload(before)
    transferred = {}

    def fetch(keys):
        for key in keys:
            binary = bytes.fromhex(key)
            assert binary not in known and key not in transferred
            transferred[key] = nodes[binary]
        return {key: base64.b64encode(transferred[key]).decode() for key in keys}

    assert read_changed_payload(before, root, fetch) == after
    assert sum(map(len, transferred.values())) < len(json.dumps(after).encode()) // 2
    assert read_changed_payload(after, root, lambda _: pytest.fail("unchanged content requested")) == after
    with pytest.raises(ValueError, match="mismatch"):
        read_changed_payload(before, root, lambda keys: dict.fromkeys(keys, "YQ=="))


@pytest.mark.parametrize("blocks", [False, True])
def test_cloud_parts_use_the_normal_authenticated_runtime_publication(blocks):
    from business_api.change_events import InMemoryChangeEventStore
    from costflow.services.cloud_runtime import canonical_snapshot_content_hash
    from tests.test_business_api_runtime_events import _client, _event, _headers

    with _client(InMemoryChangeEventStore([_event()])) as client:
        params = {"view_key": "project_budget", "scope_key": "p1"}
        from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION

        hdr = {**_headers(), "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION}
        path = "/runtime/snapshots/parts"
        assert client.post(path, params=params, json={}).status_code in (401, 426)
        if blocks:
            params["part_encoding"] = "row_blocks.v2"
        first = client.post(path, headers=hdr, params=params, json={})
        assert first.status_code == 200, first.text
        assert (first.json().get("part_encoding") == "row_blocks.v2") is blocks
        root = first.json()["root"]
        def fetch(keys):
            response = client.post(path, headers=hdr, params=params, json={"root": root, "parts": keys})
            assert response.status_code == 200
            return response.json()["parts"]
        current = client.get("/runtime/snapshots", headers=hdr, params=params).json()
        payload = read_changed_payload(None, root, fetch, blocks=blocks)
        assert payload == current["payload"]
        assert canonical_snapshot_content_hash(payload) == current["content_hash"] == first.json()["manifest"]["content_hash"]
        invalid = client.post(path, headers=hdr, params=params, json={"root": root, "parts": ["0" * 64]})
        assert invalid.status_code == 404



def test_row_blocks_use_identical_rows_across_batches_and_bound_large_fields():
    from costflow.services.snapshot_parts import BLOCK_BYTES

    rows = [{"row_key": str(i), "values": {"contract_override_revision": 6,
             "amount": i, "text": "description " * 80}} for i in range(2100)]
    before = {"view_key": "flow", "rows": rows}
    after = copy.deepcopy(before)
    after["rows"][25]["values"]["text"] = "长" * BLOCK_BYTES
    for row in after["rows"]:
        row["values"]["contract_override_revision"] = 7
    root, cells = index_payload(after, blocks=True)
    _, known = index_payload(before, blocks=True)
    calls = []
    def fetch(keys):
        assert all(bytes.fromhex(key) not in known for key in keys)
        calls.append(keys)
        return {key: base64.b64encode(cells[bytes.fromhex(key)]).decode() for key in keys}
    assert read_changed_payload(before, root, fetch, blocks=True) == after
    assert 0 < len(calls) < 8
    assert max(len(cell) for cell in cells.values()) <= BLOCK_BYTES + 1


def test_direct_read_checks_organization_before_opening_any_snapshot():
    from business_api.change_events import InMemoryChangeEventStore
    from tests.test_business_api_runtime_events import _Auth, _client, _headers

    class ForeignAccount(_Auth):
        async def user_from_bearer(self, token):
            user = await super().user_from_bearer(token)
            return user.model_copy(update={"org_id": "other-organization"})

    with _client(InMemoryChangeEventStore(), auth_backend=ForeignAccount()) as client:
        result = client.post("/runtime/snapshots/parts", params={"view_key": "project_budget"},
                             headers=_headers(), json={})
        assert result.status_code == 403
        assert result.json()["code"] == "runtime_parts_organization_mismatch"


def test_flow_revision_column_preserves_absence_null_and_types():
    before = {"view_key": "flow", "rows": [{"values": {"amount": pos, "contract_override_revision": "12"}}
                                          for pos in range(2000)]}
    after = copy.deepcopy(before)
    for row in after["rows"]:
        row["values"]["contract_override_revision"] = 13
    del after["rows"][3]["values"]["contract_override_revision"]
    after["rows"][4]["values"]["contract_override_revision"] = None
    root, nodes = index_payload(after)
    traffic = []
    def fetch(keys):
        response = {key: base64.b64encode(nodes[bytes.fromhex(key)]).decode() for key in keys}
        traffic.append(len(json.dumps(response)))
        return response
    assert read_changed_payload(before, root, fetch) == after
    assert sum(traffic) < len(json.dumps(after)) // 5


def test_complete_analysis_hash_matches_standard_json_for_large_scopes():
    import hashlib

    from business_api.analysis_projections import _canonical_hash
    from business_api.postgres_read_models import _a8_canonical_hash

    payload = {
        "rows": [{"name": "项目", "value": 1.3e-7, "sequence": i} for i in range(1001)],
        "data": {"language": "中文", "optional": None, "flags": [True, False]},
    }
    expected = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                         separators=(",", ":")).encode()).hexdigest()
    assert _canonical_hash(payload) == _a8_canonical_hash(payload) == expected


def test_large_scoped_index_uses_bounded_storage_and_keeps_identical_wire_bytes():
    from business_api.runtime_snapshot_parts import _DiskParts, _encoded_parts, _index

    payload = {"rows": [{"values": {"sequence": i, "name": "明细"}} for i in range(1201)],
               "state": "ready", "total_count": 1201, "presentation_contract_version": "v4"}
    expected_root, expected = index_payload(payload)
    indexed = _index((payload, "hash", "revision", ""), "cost_code", "__org__", 1)[0]
    assert indexed["root"] == expected_root
    stored = indexed["nodes"]
    assert isinstance(stored, _DiskParts) and stored.size > 0
    assert _encoded_parts(stored, [expected_root]) == _encoded_parts(expected, [expected_root])
    assert read_changed_payload(None, expected_root, lambda keys: _encoded_parts(stored, keys)) == payload
    with pytest.raises(KeyError):
        stored[bytes(32)]


def test_disk_index_shares_compression_across_distinct_wire_parts():
    import hashlib
    import random
    import zlib

    from business_api.runtime_snapshot_parts import _DiskParts

    common = random.Random(415).randbytes(900)
    fragments = [common + i.to_bytes(4, "big") for i in range(2048)]
    digests = [hashlib.sha256(data).digest() for data in fragments]
    storage = _DiskParts()
    for digest, data in zip(digests, fragments, strict=True):
        storage.setdefault(digest, data)
        storage.setdefault(digest, data)
    storage.finish()
    assert storage.size < sum(len(zlib.compress(data)) for data in fragments) // 2
    assert storage.get_many(digests[::47]) == dict(zip(digests[::47], fragments[::47], strict=True))


def test_flow_root_discovery_retries_share_index_and_observe_new_inputs(monkeypatch):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from business_api import app as app_module
    from business_api import runtime_snapshot_parts
    from business_api.change_events import InMemoryChangeEventStore
    from costflow.services.cloud_runtime import canonical_content_hash, canonical_flow_content_hash
    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
    from tests.test_business_api_runtime_events import _client, _headers, _Provider

    class Provider(_Provider):
        generation = 1

        def require_runtime_project_inputs(self, query):
            return (self.generation,)

        def read_complete_flow_projection_at_event(self, *, project_ids, event_sequence):
            revision = "1"
            footer = dict(schema_version="flow_footer.v1", projection_revision=revision,
                          scope_hash=canonical_content_hash(sorted(project_ids)), query_hash="", total_count=0,
                          result_content_hash=canonical_flow_content_hash([]), values={})
            return dict(details=[], project_ids=list(project_ids), source_complete=True,
                        empty_authority_verified=True, projection_revision=revision, output_revision=revision,
                        authoritative_footer={**footer, "content_hash": canonical_content_hash(footer)},
                        total_count=0, logical_hash=revision, full_content_hash=canonical_flow_content_hash([]),
                        has_more=False, next_cursor="")

    provider = Provider()
    started, release = Event(), Event()
    slow_retry_scope = Event()
    read_scopes = app_module._runtime_event_scope_keys

    async def read_scopes_with_delay(*args, **kwargs):
        scopes = await read_scopes(*args, **kwargs)
        if slow_retry_scope.is_set():
            slow_retry_scope.clear()
            await asyncio.sleep(1.05)
            # The build completes shortly after the retry's budget expires.
            # A fresh waiting period after the scope read would return 200.
            asyncio.get_running_loop().call_later(0.5, release.set)
        return scopes

    monkeypatch.setattr(app_module, "_runtime_event_scope_keys", read_scopes_with_delay)
    calls = []
    index = runtime_snapshot_parts._index

    def delayed_index(*args, **kwargs):
        calls.append(args[0][2])
        started.set()
        assert release.wait(10)
        return index(*args, **kwargs)

    monkeypatch.setattr(runtime_snapshot_parts, "_index", delayed_index)
    with _client(InMemoryChangeEventStore(), provider=provider) as client, ThreadPoolExecutor(1) as executor:
        def post(body):
            return client.post("/runtime/snapshots/parts", params={"view_key": "flow", "scope_key": "p1"},
                               headers={**_headers(), "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION},
                               json=body)

        pending = executor.submit(post, {})
        try:
            assert started.wait(6), pending.result(timeout=1).text
            slow_retry_scope.set()
            retry = post({"wait_seconds": 1})
            assert retry.status_code == 503 and retry.json()["code"] == "runtime_transfer_pending"
        finally:
            release.set()
        ready = pending.result()
        assert ready.status_code == 200, ready.text
        root = ready.json()["root"]
        assert post({}).json()["root"] == root
        assert root in post({"root": root, "parts": [root]}).json()["parts"]
        assert len(calls) == 1
        provider.generation += 1
        refreshed = post({})
        assert refreshed.status_code == 200, refreshed.text
        assert refreshed.json()["root"] == root
        assert len(calls) == 2
