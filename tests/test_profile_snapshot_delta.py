"""Two independent cache baselines converge only to complete committed grid hashes."""
import asyncio
from copy import deepcopy

import pytest

from business_api.runtime_snapshot_cache import RuntimeSnapshotCache
from business_api.runtime_snapshot_transfer import published_profile_delta
from costflow.services.cloud_runtime import canonical_snapshot_content_hash
from costflow.services.profile_snapshot_delta import apply_profile_delta, build_profile_delta
from tests.test_cloud_runtime import _ui_payload


def _body():
    return _ui_payload([{"id": f"p{i}", "project_id": f"p{i}", "project_type": "", "project_number": f"P{i}",
                         "project_name": "Example project " + str(i), "summary_dynamic_cost": 123.5}
                        for i in range(30)], view_key="project_info", project_id="__org__")


def _patch(base, target):
    return build_profile_delta(base, target, base_hash=canonical_snapshot_content_hash(base),
                               target_hash=canonical_snapshot_content_hash(target))


def test_two_clients_converge_from_different_bases_without_changing_old_data():
    old = _body()
    first = deepcopy(old)
    first["rows"][0]["values"]["project_type"] = "SFH"
    first["rows"][0]["values"]["project_info_project_type"] = "SFH"
    first["rows"][0]["row_revision"] += 1
    last = deepcopy(first)
    last["rows"][1]["values"]["project_cost_owner"] = "Owner"
    untouched = deepcopy(old)
    for base in (old, first):
        delta = _patch(base, last)
        result = apply_profile_delta(base, delta, base_hash=canonical_snapshot_content_hash(base),
                                     target_hash=canonical_snapshot_content_hash(last))
        assert result == last
        assert result["rows"][0]["values"]["summary_dynamic_cost"] == 123.5
    assert old == untouched


@pytest.mark.parametrize("change", ["amount", "membership", "identity", "order"])
def test_non_profile_changes_fall_back_to_complete_read(change):
    old = _body()
    new = deepcopy(old)
    if change == "amount":
        new["rows"][0]["values"]["summary_dynamic_cost"] += 1
    elif change == "membership":
        new["rows"].pop()
    elif change == "identity":
        new["rows"][0]["entity_id"] = "other"
    else:
        new["rows"].reverse()
    assert _patch(old, new) is None


@pytest.mark.parametrize("corruption", ["base_hash", "target_hash", "value", "duplicate", "count"])
def test_invalid_delta_never_activates(corruption):
    old = _body()
    new = deepcopy(old)
    new["rows"][0]["values"]["project_type"] = "SFH"
    delta = _patch(old, new)
    if corruption in {"base_hash", "target_hash"}:
        delta[corruption] = "0" * 64
    elif corruption == "value":
        delta["upserts"][0]["values"]["project_type"] = "wrong"
    elif corruption == "duplicate":
        delta["upserts"].append(deepcopy(delta["upserts"][0]))
    else:
        delta["row_count"] += 1
    with pytest.raises(ValueError):
        apply_profile_delta(old, delta, base_hash=canonical_snapshot_content_hash(old),
                            target_hash=canonical_snapshot_content_hash(new))


def test_server_delta_baselines_are_scoped_and_bounded():
    async def scenario():
        cache = RuntimeSnapshotCache(max_entries=4)
        old, new = _body(), _body()
        new["rows"][0]["values"]["project_type"] = "SFH"
        a = (old, canonical_snapshot_content_hash(old), "1", "time")
        b = (new, canonical_snapshot_content_hash(new), "2", "time")
        alice, bob = ("org", "alice", "role", "scope"), ("org", "bob", "role", "scope")
        assert await published_profile_delta(cache, identity=alice, snapshot=a, base_hash="bootstrap") is None
        assert await published_profile_delta(cache, identity=bob, snapshot=b, base_hash=a[1]) is None
        delta = await published_profile_delta(cache, identity=alice, snapshot=b, base_hash=a[1])
        assert delta is not None and len(delta["upserts"]) == 1
        changed_permissions = (*alice, "new-permissions")
        assert await published_profile_delta(cache, identity=changed_permissions, snapshot=b, base_hash=a[1]) is None
        # Eviction is a cache miss, never an instruction to guess a baseline.
        cache._entries.clear()
        assert await published_profile_delta(cache, identity=alice, snapshot=b, base_hash=a[1]) is None
    asyncio.run(scenario())


@pytest.mark.parametrize("full_fallback", [False, True])
def test_http_adapter_uses_bound_delta_or_legacy_complete_response(full_fallback):
    from dataclasses import asdict

    from costflow.services.cloud_runtime import (
        HttpxCloudRuntimeAdapter,
        SessionReady,
        SnapshotEnvelope,
    )
    from tests.test_cloud_runtime import _HttpClient, _manifest, _Response, _scope
    old, new = _body(), _body()
    new["rows"][0]["values"]["project_type"] = "SFH"
    scope = _scope(project_id="__org__", view_key="project_info")
    before, after = _manifest("1", old, 1, scope=scope), _manifest("2", new, 2, scope=scope)
    response = {**asdict(after), "scope_key": scope.project_id, "view_key": scope.view_key}
    response["payload" if full_fallback else "payload_delta"] = new if full_fallback else _patch(old, new)
    client = _HttpClient([_Response(200, response)])
    adapter = HttpxCloudRuntimeAdapter(base_url="https://api.costflowx.com/business-api",
        token_provider=lambda: "token", session_id_provider=lambda: "s1",
        session_registrar=lambda: SessionReady("u1", "s1", True), client=client)
    result = adapter.fetch_profile_snapshot(after, SnapshotEnvelope(before, old))
    assert result.payload == new and result.manifest.content_hash == after.content_hash
    assert dict(client.calls[0][2]["params"])["profile_delta_base"] == before.content_hash
