import json
from dataclasses import replace

import pytest

from costflow.services.cloud_runtime import canonical_snapshot_content_hash
from costflow.services.cloud_view_authority import SnapshotValidationError, validate_view_snapshot
from costflow.services.flow_bucket_hash import bundle_root_context
from costflow.services.flow_row_store import FlowRowStore
from tests.test_cloud_view_authority import _envelope, _Scope


def cached_envelope():
    scope = _Scope("acct", "org", "project", "flow")
    envelope = _envelope(scope)
    payload = dict(envelope.payload)
    payload["rows"] = FlowRowStore(
        bundle_root_context(
            {"scope_key": "project", "view_key": "flow", "revision": "r1"}, payload
        ),
        payload["rows"],
    )
    return replace(envelope, payload=payload)


def test_legacy_canonical_flow_retains_store_without_skipping_validation():
    envelope = cached_envelope()
    result = validate_view_snapshot(envelope, expected_scope=envelope.manifest.scope)
    assert result.rows is envelope.payload["rows"]
    assert result.rows[0] is envelope.payload["rows"][0]


def test_legacy_retention_rejects_changed_content_hash():
    envelope = cached_envelope()
    with pytest.raises(SnapshotValidationError, match="content hash"):
        validate_view_snapshot(
            replace(envelope, manifest=replace(envelope.manifest, content_hash="bad")),
            expected_scope=envelope.manifest.scope,
        )


def test_legacy_retention_rejects_invalid_hierarchy_with_valid_hash():
    envelope = cached_envelope()
    from costflow.services.flow_row_store import thaw_flow_value

    payload = dict(envelope.payload)
    rows = thaw_flow_value(payload["rows"])
    rows[0]["parent_row_key"] = rows[0]["values"]["parent_row_key"] = rows[0]["row_key"]
    payload["rows"] = FlowRowStore(
        bundle_root_context(
            {"scope_key": "project", "view_key": "flow", "revision": "r1"}, payload
        ),
        rows,
    )
    envelope = replace(
        envelope,
        payload=payload,
        manifest=replace(envelope.manifest, content_hash=canonical_snapshot_content_hash(payload)),
    )
    with pytest.raises(SnapshotValidationError, match="parent"):
        validate_view_snapshot(envelope, expected_scope=envelope.manifest.scope)


def test_bounded_bytes_match_legacy_for_frozen_and_expanding_routes():
    from costflow.services.bounded_json import canonical_json_parts
    from costflow.services.flow_column_values import flow_json_default
    from costflow.services.flow_edit_routes import compact_flow_edit_routes
    from costflow.services.flow_row_store import freeze_flow_value

    value = freeze_flow_value(
        {
            "rows": [
                {
                    "cells": list(range(500)),
                    "unicode": "汉字" * 100,
                    "routes": compact_flow_edit_routes(
                        {
                            "remark": {
                                "operation": "upsert",
                                "entity_type": "split_row",
                                "entity_id": "id",
                                "expected_revision": 1,
                                "field_key": "remark",
                                "payload": {"field_key": "remark", "new_value": "x"},
                            }
                        },
                        {},
                    ),
                }
                for _ in range(20)
            ]
        }
    )
    parts = list(canonical_json_parts(value))
    assert (
        b"".join(parts)
        == json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=flow_json_default,
        ).encode()
    )
    assert max(map(len, parts)) <= 65536


def test_mutable_legacy_rows_still_normalize_into_private_rows():
    envelope = _envelope(_Scope("acct", "org", "project", "flow"))
    result = validate_view_snapshot(envelope, expected_scope=envelope.manifest.scope)
    assert result.rows is not envelope.payload["rows"]
    assert result.rows[0] is not envelope.payload["rows"][0]


@pytest.mark.parametrize("kind", ["frozen", "columns"])
def test_wide_frozen_mapping_probe_never_counts_only_keys(kind):
    from costflow.services.bounded_json import small_json_subtree
    from costflow.services.flow_column_values import pack_flow_values
    from costflow.services.flow_row_store import freeze_flow_value

    value = {str(i): "x" * 10000 for i in range(300)}
    value = freeze_flow_value(value) if kind == "frozen" else pack_flow_values(value, {})
    assert not small_json_subtree(value, max_nodes=256)


def test_legacy_disk_cache_runtime_path_retains_verified_store(tmp_path):
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        SnapshotEnvelope,
        VerifiedSnapshotStore,
    )
    from tests.test_cloud_runtime import _Adapter, _manifest, _Protector, _scope

    scope = _scope(project_id="project")
    seed = _envelope(scope, flow_row_count=100)
    payload = dict(seed.payload)
    payload["presentation"]["authority_evidence"]["project_row_counts"] = {
        scope.project_id: len(payload["rows"])
    }
    payload["rows"] = FlowRowStore(
        bundle_root_context(
            {"scope_key": "project", "view_key": "flow", "revision": "r1"}, payload
        ),
        payload["rows"],
    )
    envelope = SnapshotEnvelope(_manifest("r1", payload, 7, scope=scope), payload)
    cache = VerifiedSnapshotStore(tmp_path / "canonical-cache.sqlite", protector=_Protector())
    cache.activate_page(envelope)
    adapter = _Adapter([], [])
    runtime = HttpCloudRuntime(adapter, cache=cache, authorized_project_ids=(scope.project_id,))
    result = runtime.load_validated_view_snapshot(scope, last_known=True)
    assert isinstance(result.rows, FlowRowStore)
    assert result.rows is result.payload["rows"]
    assert len(result.rows) == 100
    assert adapter.manifest_calls == adapter.snapshot_calls == 0
