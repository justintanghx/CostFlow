import gzip
import hashlib
import json
from copy import deepcopy

import pytest

from business_api.runtime_snapshot_transfer import encode_flow_bundle
from costflow.services.cloud_runtime import (
    CloudScope,
    HttpxCloudRuntimeAdapter,
    SessionReady,
    SnapshotVerificationError,
    canonical_flow_content_hash,
    canonical_snapshot_content_hash,
)
from costflow.services.flow_bucket_hash import FlowBucketIndex, bucket_id
from costflow.services.flow_bundle import FlowBundleError, read_flow_bundle
from costflow.services.flow_column_values import flow_json_default
from costflow.services.flow_row_store import FlowRowStore


def test_decoded_arrays_detach_nested_cells_before_becoming_immutable(monkeypatch):
    from costflow.services import flow_bundle

    metadata, payload, _ = _edit_fixture()
    for row in payload["rows"]:
        row["values"]["extra"] = {"notes": ["original", {"value": -0.0}]}
    metadata["content_hash"] = canonical_snapshot_content_hash(payload)
    metadata["full_content_hash"] = canonical_flow_content_hash(payload["rows"])
    encoded = encode_flow_bundle(metadata, payload)
    arrays = []
    restore = flow_bundle._restore

    def capture(fields, values, missing):
        if "extra" in fields and not missing:
            arrays.append((values, fields.index("extra")))
        return restore(fields, values, missing)

    monkeypatch.setattr(flow_bundle, "_restore", capture)
    restored = read_flow_bundle([encoded])
    assert arrays
    assert restored == {**metadata, "payload": payload}
    for array, position in arrays:
        array[position]["notes"][0] = "changed frame"
        array[position] = None
    assert restored == {**metadata, "payload": payload}
    for row in restored["payload"]["rows"]:
        with pytest.raises(TypeError, match="immutable"):
            row["values"]["extra"]["notes"].append("changed result")


def test_complete_index_native_encoder_preserves_canonical_float_and_binding_bytes():
    from costflow.services.bounded_json import CanonicalJsonEncoder

    encoder = CanonicalJsonEncoder()
    assert encoder.native is not None, "install the pinned runtime JSON encoder"
    _, _, encoded = _edit_fixture()
    row = read_flow_bundle([encoded])["payload"]["rows"][0]
    samples = [row, {"z": -0.0, "a": [1e-7, 1e20, 0.00001, True, None, "中文\n\u0000😀"]},
               {"huge": 2**128}, {2: "numeric key"}]
    class CustomItems(dict):
        def items(self):
            return [("repeated", 1), ("repeated", 2)]
    samples.append(CustomItems(original=3))
    for value in samples:
        expected = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                              allow_nan=False, default=flow_json_default).encode("utf-8")
        assert encoder.encode(value) == expected
    context = {"revision": "original"}
    initial = FlowBucketIndex(context, [row])
    # changed() uses the retained standard encoder; its root must be identical.
    assert initial.changed(context=context, upserts=[row]).root == initial.root
    for value in (float("nan"), float("inf"), {"unsupported": object()}):
        with pytest.raises((TypeError, ValueError)):
            encoder.encode(value)
    recursive = []
    recursive.append(recursive)
    with pytest.raises(ValueError, match="Circular"):
        encoder.encode(recursive)
    encoder.native = None
    assert encoder.encode(row) == json.dumps(row, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False, default=flow_json_default).encode("utf-8")


def test_complete_index_encoder_matches_standard_for_numeric_and_unicode_corpus():
    import math
    import random
    import struct

    from costflow.services.bounded_json import CanonicalJsonEncoder, CanonicalJsonFloat
    from costflow.services.flow_column_values import pack_flow_values
    from costflow.services.flow_row_store import freeze_flow_value

    randomizer = random.Random(731)
    encoder = CanonicalJsonEncoder()
    parsed_encoder = CanonicalJsonEncoder(parsed_floats=True)
    for index in range(1000):
        number = struct.unpack("!d", randomizer.getrandbits(64).to_bytes(8))[0]
        if not math.isfinite(number):
            continue
        value = {"number": number, "id": index, "integer": 2**(index % 128),
                 "text": chr(index) + "\"\\\n中文😀", "flags": [True, False, None]}
        frozen = freeze_flow_value(value)
        expected = json.dumps(value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode("utf-8")
        assert encoder.encode(frozen) == expected
        assert encoder.encode({"nested": frozen}) == b'{"nested":' + expected + b'}'
        packed = pack_flow_values(value, {})
        assert encoder.encode(packed) == expected
        assert encoder.encode({"nested": packed}) == b'{"nested":' + expected + b'}'
        parsed = freeze_flow_value(json.loads(expected, parse_float=CanonicalJsonFloat))
        assert parsed_encoder.encode(parsed) == expected
        assert parsed_encoder.encode({"nested": parsed}) == b'{"nested":' + expected + b'}'
    assert len(encoder.shared) <= 256
    for number in ("NaN", "Infinity", "-Infinity", "1e999"):
        value = json.loads(number, parse_float=CanonicalJsonFloat, parse_constant=CanonicalJsonFloat)
        with pytest.raises(ValueError):
            parsed_encoder.encode(value)


def test_lazy_grid_display_preserves_mapping_edits_and_bounds_format_cache():
    from costflow.services.flow_column_values import (
        FlowDisplayCache,
        FlowDisplayCells,
        pack_flow_values,
    )

    calls = []
    def formatter(key, value, source):
        calls.append((key, value))
        return str(value)

    cache = FlowDisplayCache(formatter, limit=2)
    source = pack_flow_values({"amount": "1.20", "note": "原值", "other": None}, {})
    cells = FlowDisplayCells(source, {"amount": "1.20", "note": "alias", "other": None}, cache)
    assert not calls and len(cells) == 3 and list(cells) == ["amount", "note", "other"]
    assert cells["amount"] == cells["amount"] == "1.20" and len(calls) == 1
    assert dict(cells) == {"amount": "1.20", "note": "alias", "other": "None"}
    assert len(cache.entries) == 2
    copy = deepcopy(cells)
    copy["amount"] = "draft"
    del copy["note"]
    copy["new"] = "added"
    assert copy.get("note") is None and len(copy) == 3
    assert cells["amount"] == source["amount"] == "1.20"
    assert cells["note"] == "alias" and source["note"] == "原值"
    assert copy.source is source
    copy.clear()
    assert not copy and len(cells) == 3
    with pytest.raises(KeyError):
        del copy["absent"]
    for index in range(20):
        row = FlowDisplayCells(source, {"amount": str(index)}, cache)
        assert row["amount"] == str(index)
    assert len(cache.entries) == 2


def test_shared_grid_field_sets_detach_on_permission_changes():
    from copy import copy

    from costflow.services.flow_column_values import FlowFieldSet

    base = frozenset({"remark", "recognized_cost_code"})
    first, second = FlowFieldSet(base), FlowFieldSet(base)
    assert first.base is second.base is base
    first.difference_update({"remark"})
    assert first == {"recognized_cost_code"} and second == base
    draft = copy(first)
    draft.update({"custom_field"})
    draft.add("remark")
    draft.discard("recognized_cost_code")
    assert draft == {"custom_field", "remark"} and first == {"recognized_cost_code"}
    draft.clear()
    assert not draft and second == base


def test_empty_flow_containers_share_immutable_storage_without_sharing_nonempty_values():
    from costflow.services.flow_row_store import freeze_flow_value

    source = {"styles": {}, "values": {"styles": {}, "options": []}, "options": [], "tuple": ()}
    frozen = freeze_flow_value(source)
    assert frozen["styles"] is frozen["values"]["styles"] is freeze_flow_value({})
    assert frozen["options"] is frozen["values"]["options"] is frozen["tuple"]
    with pytest.raises(TypeError, match="immutable"):
        frozen["styles"]["changed"] = True
    with pytest.raises(TypeError, match="immutable"):
        frozen["options"].append("changed")
    source["styles"]["source_edit"] = True
    assert frozen["styles"] == {}
    assert frozen["values"] == {"styles": {}, "options": []}

    class MappingWithCustomLength(dict):
        def __len__(self):
            return 0

    class ListWithCustomLength(list):
        def __len__(self):
            return 0

    assert freeze_flow_value(MappingWithCustomLength(kept="value")) == {"kept": "value"}
    assert freeze_flow_value(ListWithCustomLength(["kept"])) == ["kept"]


@pytest.mark.parametrize("change", ["replace", "insert", "delete", "metadata"])
def test_server_flow_patch_uses_only_touched_buckets_and_matches_complete_bundle(monkeypatch, change):
    from costflow.services import flow_bucket_hash

    metadata, payload, encoded = _root_fixture()
    base = read_flow_bundle([encoded])["payload"]["rows"]
    old = base[0]
    replacement = {**old, "values": {**old["values"], "remark": "changed"}}
    upserts = [replacement] if change == "replace" else []
    deletes = [old["row_key"]] if change == "delete" else []
    if change == "insert":
        upserts = [{**old, "row_key": "new-leaf", "entity_id": "new-leaf"}]
    before = [old] if change in {"replace", "delete"} else []
    rows = [row for row in base if row["row_key"] not in {*deletes, *(r["row_key"] for r in upserts)}] + upserts
    target_payload = {**payload, "rows": rows, "projection_revision": "target-2", "total_count": len(rows)}
    target_payload["paging"] = {**payload.get("paging", {}), "total_count": len(rows), "page_count": len(rows),
                                "full_content_hash": canonical_flow_content_hash(rows)}
    target_payload["paging"]["result_content_hash"] = target_payload["paging"]["full_content_hash"]
    target_metadata = {**metadata, "revision": "target-2", "total_count": len(rows),
                       "full_content_hash": target_payload["paging"]["full_content_hash"]}
    target_context = flow_bucket_hash.bundle_root_context(target_metadata, target_payload)
    expected = FlowBucketIndex(target_context, rows)
    target_metadata["content_hash"] = expected.root
    complete = read_flow_bundle([encode_flow_bundle(target_metadata, target_payload)])["payload"]["rows"]
    touched = {bucket_id(row["row_key"]) for row in upserts} | {bucket_id(key) for key in deletes}
    buckets = {number: dict(base.bucket_index.row_hashes(number)) for number in touched}
    original_buckets = deepcopy(buckets)

    def no_full_index(*args, **kwargs):
        pytest.fail("server delta reconstructed the complete FLOW index")

    with monkeypatch.context() as guard:
        guard.setattr(FlowBucketIndex, "__init__", no_full_index)
        patch = flow_bucket_hash.prepare_flow_bucket_patch(base.bucket_index.manifest(),
            base_context=base.context, target_context=target_context, buckets=buckets,
            before_rows=before, upserts=upserts, deletes=deletes)
        candidate = base.prepare_delta(base_root=patch["base_root"], target_context=target_context,
            target_root=patch["target_manifest"]["root"],
            changed_bucket_hashes={int(key): value for key, value in patch["changed_bucket_hashes"].items()},
            upserts=upserts, deletes=deletes)
    assert buckets == original_buckets
    assert candidate.bucket_index.manifest() == complete.bucket_index.manifest()
    assert {row["row_key"]: row for row in candidate} == {row["row_key"]: row for row in complete}
    assert len(patch["upserted_hashes"]) == len(upserts)
    assert patch["deleted_node_keys"] == deletes


@pytest.mark.parametrize("fault", ["root", "schema", "base_scope", "target_scope", "target_revision",
    "missing_bucket", "extra_bucket", "bucket_value", "missing_before", "wrong_before",
    "duplicate_before", "duplicate_upsert", "missing_delete", "conflicting_delete"])
def test_server_flow_patch_rejects_unverified_baselines_without_mutating_buckets(fault):
    from costflow.services.flow_bucket_hash import prepare_flow_bucket_patch

    _, _, encoded = _fixture()
    store = read_flow_bundle([encoded])["payload"]["rows"]
    old = store[0]
    replacement = {**old, "values": {**old["values"], "split_amount": 15}}
    number = bucket_id(old["row_key"])
    manifest = store.bucket_index.manifest()
    args = {"base_context": store.context, "target_context": {**store.context, "revision": "2"},
            "buckets": {number: dict(store.bucket_index.row_hashes(number))},
            "before_rows": [old], "upserts": [replacement]}
    if fault == "root":
        manifest["root"] = "0" * 64
    elif fault == "schema":
        manifest["schema"] = "project_bucket_root.v2"
    elif fault == "base_scope":
        args["base_context"] = {**store.context, "scope_key": "other"}
        args["target_context"]["scope_key"] = "other"
    elif fault == "target_scope":
        args["target_context"]["scope_key"] = "other"
    elif fault == "target_revision":
        args["target_context"]["revision"] = None
    elif fault == "missing_bucket":
        args["buckets"] = {}
    elif fault == "extra_bucket":
        args["buckets"][(number + 1) % 256] = dict(store.bucket_index.row_hashes((number + 1) % 256))
    elif fault == "bucket_value":
        args["buckets"][number][old["row_key"]] = "f" * 64
    elif fault == "missing_before":
        args["before_rows"] = []
    elif fault == "wrong_before":
        args["before_rows"] = [{**old, "row_revision": "forged"}]
    elif fault == "duplicate_before":
        args["before_rows"] = [old, old]
    elif fault == "duplicate_upsert":
        args["upserts"] = [replacement, replacement]
    elif fault == "missing_delete":
        key = "absent"
        args["buckets"][bucket_id(key)] = dict(store.bucket_index.row_hashes(bucket_id(key)))
        args["deletes"] = [key]
    else:
        args["deletes"] = [old["row_key"]]
    unchanged = deepcopy(args["buckets"])
    with pytest.raises(ValueError):
        prepare_flow_bucket_patch(manifest, **args)
    assert args["buckets"] == unchanged


def test_row_store_retains_verified_rows_and_prepares_isolated_delta(monkeypatch):
    _, payload, encoded = _fixture()
    result = read_flow_bundle([encoded])
    store = result["payload"]["rows"]
    assert isinstance(store, FlowRowStore)
    assert deepcopy(store) is store
    assert store.row("r1") is store[0]
    assert store == payload["rows"]
    with pytest.raises(TypeError):
        store.row("r1")["values"]["split_amount"] = 999
    with pytest.raises(TypeError):
        store.append({"row_key": "bad"})
    replacement = {**store.row("r1"), "values": {**store.row("r1")["values"], "split_amount": 35}}
    target_context = {**store.context, "revision": "2"}
    target_index = store.bucket_index.changed(context=target_context, upserts=[replacement])
    changes = {number: value for number, value in enumerate(target_index.bucket_hashes)
               if value != store.bucket_index.bucket_hashes[number]}
    from costflow.services.flow_row_store import FlowValueDict

    def no_unchanged_row_lookup(row, key):
        if key == "row_key" and dict.get(row, "row_key") == "r2":
            raise AssertionError("replacement must not inspect unchanged row identities")
        return dict.__getitem__(row, key)
    with monkeypatch.context() as guard:
        guard.setattr(FlowValueDict, "__getitem__", no_unchanged_row_lookup)
        candidate = store.prepare_delta(base_root=store.bucket_index.root, target_context=target_context,
            target_root=target_index.root, changed_bucket_hashes=changes, upserts=[replacement])
    assert candidate.row_id_to_position is store.row_id_to_position
    assert candidate.row("r2") is store.row("r2")
    assert candidate.identity_order is store.identity_order
    assert candidate.order_hash == store.order_hash
    assert candidate.row("r1")["values"]["split_amount"] == 35
    assert store.row("r1")["values"]["split_amount"] == 1.25
    replacement["values"]["split_amount"] = 777
    assert candidate.row("r1")["values"]["split_amount"] == 35
    assert json.loads(json.dumps(candidate, default=flow_json_default)) == list(candidate)


def test_row_store_context_and_payload_share_one_frozen_candidate_catalog():
    metadata, payload, _ = _fixture()
    payload["candidate_sources"] = {"vendor_master": {"options": [{"value": "v1", "label": "Vendor"}]}}
    metadata["content_hash"] = canonical_snapshot_content_hash(payload)
    decoded = read_flow_bundle([encode_flow_bundle(metadata, payload)])["payload"]
    store = decoded["rows"]
    assert store.context["payload_metadata"]["candidate_sources"] is decoded["candidate_sources"]
    assert deepcopy(decoded)["candidate_sources"] is decoded["candidate_sources"]
    with pytest.raises(TypeError):
        decoded["candidate_sources"]["vendor_master"]["options"][0]["value"] = "another"


def test_large_row_store_replacements_retain_indexes_and_converge(record_testsuite_property):
    import gc
    import tracemalloc

    base = FlowRowStore({"schema": "test", "scope_key": "authorized", "view_key": "flow", "revision": 1},
        [{"row_key": f"r{i}", "values": {"amount": i}} for i in range(40000)])
    current = base
    tracemalloc.start()
    try:
        for revision in range(2, 102):
            replacement = {"row_key": "r123", "values": {"amount": revision}}
            context = {**current.context, "revision": revision}
            expected = current.bucket_index.changed(context=context, upserts=[replacement])
            hashes = {number: value for number, value in enumerate(expected.bucket_hashes)
                      if value != current.bucket_index.bucket_hashes[number]}
            previous = current
            current = previous.prepare_delta(base_root=previous.bucket_index.root, target_context=context,
                target_root=expected.root, changed_bucket_hashes=hashes, upserts=[replacement])
            assert current.row_id_to_position is base.row_id_to_position
            assert current.identity_order is base.identity_order
            assert current.row("r39999") is base.row("r39999")
            assert previous.row("r123")["values"]["amount"] != revision
        del previous
        gc.collect()
        retained, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert base.row("r123")["values"]["amount"] == 123
    assert current.row("r123")["values"]["amount"] == 101
    assert FlowBucketIndex(current.context, current).root == current.bucket_index.root
    # Allow allocator bookkeeping while rejecting retention of all 100 complete
    # reference vectors (at least 32 MB before accounting for any hash indexes).
    assert retained < 8 * 1024 * 1024
    record_testsuite_property("flow_store_replacement_memory", json.dumps({
        "rows": 40000, "replacements": 100, "retained_python_bytes": retained,
        "peak_python_bytes": peak, "includes_initial_store": False,
    }))


@pytest.mark.parametrize("fault", ["base", "target", "bucket", "scope", None])
def test_row_store_rejects_delta_without_changing_visible_base(fault):
    _, _, encoded = _fixture()
    store = read_flow_bundle([encoded])["payload"]["rows"]
    before = json.dumps(store, default=flow_json_default)
    context = {**store.context, "revision": "2"}
    row = {"row_key": "new", "values": {"split_amount": 7}}
    target = store.bucket_index.changed(context=context, upserts=[row], deletes=["r1"])
    args = {"base_root": store.bucket_index.root, "target_context": context, "target_root": target.root,
            "changed_bucket_hashes": {number: value for number, value in enumerate(target.bucket_hashes)
                                       if value != store.bucket_index.bucket_hashes[number]},
            "upserts": [row], "deletes": ["r1"]}
    if fault == "base":
        args["base_root"] = "bad"
    elif fault == "target":
        args["target_root"] = "bad"
    elif fault == "bucket":
        args["changed_bucket_hashes"] = {}
    elif fault == "scope":
        args["target_context"] = {**context, "scope_key": "other"}
    if fault is None:
        candidate = store.prepare_delta(**args)
        assert list(candidate.row_id_to_position) == ["r2", "new"]
        assert candidate.row("r2") is store.row("r2")
        assert candidate.bucket_index.root == target.root
        assert candidate.row("new")["values"]["split_amount"] == 7
    else:
        with pytest.raises(ValueError):
            store.prepare_delta(**args)
    assert json.dumps(store, default=flow_json_default) == before


def test_bucket_delta_matches_full_rebuild_without_reading_unchanged_rows(monkeypatch):
    import costflow.services.flow_bucket_hash as hashing

    rows = [{"row_key": f"row-{number}", "revision": 1,
             "values": {"split_amount": number}, "editable_fields": ["split_amount"]}
            for number in range(40000)]
    context = {"scope": "authorized-project", "dictionary_revision": 1, "footer": 1}
    before = FlowBucketIndex(context, rows)
    old_manifest = before.manifest()
    replacement = {**rows[10], "revision": 2, "values": {"split_amount": 35}}
    insertion = {"row_key": "new-row", "revision": 1, "values": {"split_amount": 5}}
    target_context = {**context, "footer": 2}
    expected = FlowBucketIndex(target_context, [row for row in rows if row["row_key"] not in {"row-10", "row-20"}]
                               + [replacement, insertion])
    calls = []
    original_hash = hashing._bucket_hash

    def track_bucket(bucket):
        calls.append(bucket)
        return original_hash(bucket)

    monkeypatch.setattr(hashing, "_bucket_hash", track_bucket)
    # The index must retain only hashes: invalidating original dictionaries cannot
    # affect incremental computation or cause a second row serialization pass.
    for row in rows:
        row.clear()
    after = before.changed(context=target_context, upserts=[replacement, insertion], deletes=["row-20"])
    touched = {bucket_id(identity) for identity in ["row-10", "row-20", "new-row"]}
    assert len(calls) == len(touched)
    assert after.manifest() == expected.manifest()
    assert before.manifest() == old_manifest
    assert all(after._buckets[number] is before._buckets[number] for number in range(256) if number not in touched)


@pytest.mark.parametrize("fault", ["duplicate", "delete_missing", "delete_twice", "delete_upsert", "invalid_amount"])
def test_bucket_delta_failure_preserves_committed_index(fault):
    row = {"row_key": "one", "values": {"split_amount": 1}}
    index = FlowBucketIndex({}, [row])
    original = index.manifest()
    upserts, deletes = [], []
    if fault == "duplicate":
        upserts = [row, row]
    elif fault == "delete_missing":
        deletes = ["missing"]
    elif fault == "delete_twice":
        deletes = ["one", "one"]
    elif fault == "delete_upsert":
        deletes, upserts = ["one"], [row]
    else:
        upserts = [{**row, "values": {"split_amount": float("nan")}}]
    with pytest.raises(ValueError):
        index.changed(context={}, upserts=upserts, deletes=deletes)
    assert index.manifest() == original


def test_bucket_root_binds_permissions_revision_and_shared_context():
    row = {"row_key": "one", "revision": 1, "values": {"raw_amount": 100, "split_amount": 90},
           "editable_fields": ["split_amount"]}
    other = {"row_key": "two", "revision": 1}
    index = FlowBucketIndex({"scope": "A"}, [row, other])
    assert FlowBucketIndex({"scope": "A"}, [other, row]).root == index.root
    for change in ({"editable_fields": []}, {"revision": 2}, {"values": {"raw_amount": 99, "split_amount": 90}}):
        assert index.changed(context={"scope": "A"}, upserts=[{**row, **change}]).root != index.root
    scoped = index.changed(context={"scope": "B"})
    assert scoped.root != index.root
    assert scoped.bucket_hashes == index.bucket_hashes


def test_bucket_context_does_not_depend_on_legacy_whole_table_hashes():
    from costflow.services.flow_bucket_hash import bundle_root_context

    metadata = {"scope_key": "A", "view_key": "flow", "revision": "1"}
    payload = {"total_count": 1, "presentation": {"footer": 10}, "candidate_sources": {"revision": 2},
               "paging": {"query_hash": "query", "full_content_hash": "old", "logical_hash": "old"}}
    context = bundle_root_context(metadata, payload)
    assert bundle_root_context(metadata, {**payload, "preferences": {"width": 50},
        "paging": {**payload["paging"], "full_content_hash": "new", "logical_hash": "new"}}) == context
    for changed in ({"presentation": {"footer": 11}}, {"candidate_sources": {"revision": 3}},
                    {"paging": {"query_hash": "different"}}, {"total_count": 2}):
        assert bundle_root_context(metadata, {**payload, **changed}) != context


@pytest.mark.parametrize("fault", ["missing", "root", "bucket", "schema"])
def test_bundle_rejects_invalid_advertised_bucket_manifest(fault):
    _, _, encoded = _fixture()
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    if fault == "missing":
        frames[-1].pop("bucket_manifest")
    elif fault == "root":
        frames[-1]["bucket_manifest"]["root"] = "0" * 64
    elif fault == "bucket":
        frames[-1]["bucket_manifest"]["bucket_hashes"][0] = "0" * 64
    else:
        frames[-1]["bucket_manifest"]["schema"] = "unknown"
    # Re-encoding preceding frames must not mask the bucket-specific failure.
    frames[-1]["body_sha256"] = hashlib.sha256(b"".join(json.dumps(frame).encode() + b"\n" for frame in frames[:-1])).hexdigest()
    encoded = gzip.compress(b"".join(json.dumps(frame).encode() + b"\n" for frame in frames))
    with pytest.raises(FlowBundleError, match="bucket root"):
        read_flow_bundle([encoded])


def _fixture():
    rows = [{"row_key": "r1", "values": {"row_id": "r1", "record_id": 1,
             "remark": "中文\n😀", "split_amount": 1.25, "missing": None}},
            {"row_key": "r2", "values": {"row_id": "r2", "record_id": 2, "split_amount": -2}}]
    payload = {"view_key": "flow", "complete": True, "total_count": 2,
               "rows": rows, "preferences": {}, "paging": {"has_more": False, "next_cursor": ""}}
    metadata = {"view_key": "flow", "scope_key": "p1", "revision": "1", "event_sequence": 1,
                "total_count": 2, "full_content_hash": canonical_flow_content_hash(rows),
                "content_hash": canonical_snapshot_content_hash(payload)}
    return metadata, payload, encode_flow_bundle(metadata, payload)


def _root_fixture():
    from costflow.services.flow_bucket_hash import bundle_root_context

    metadata, payload, _ = _edit_fixture()
    index = FlowBucketIndex(bundle_root_context(metadata, payload), payload["rows"])
    metadata = {**metadata, "content_hash_schema": index.schema, "content_hash": index.root}
    return metadata, payload, encode_flow_bundle(metadata, payload, bucket_index=index)


def _bucket_row_fixture(*, template_hash=False):
    from business_api.runtime_snapshot_transfer import bind_flow_bucket_row_hash
    from costflow.services.flow_bucket_hash import bundle_root_context

    metadata, payload, _ = _root_fixture()
    footer = {"schema_version": "flow_footer.v1", "projection_revision": "1", "scope_hash": "fixture",
              "query_hash": "", "total_count": len(payload["rows"]),
              "result_content_hash": metadata["full_content_hash"], "values": {"flow_amount": 0, "split_amount": 0}}
    payload = {**payload, "paging": {"has_more": False, "next_cursor": "", "full_content_hash": metadata["full_content_hash"]},
               "presentation": {"metadata": {"authoritative_footer": footer}}}
    if template_hash:
        from costflow.services.flow_bucket_hash import TEMPLATE_ROW_SCHEMA

        payload["row_hash_schema"] = TEMPLATE_ROW_SCHEMA
    index = FlowBucketIndex(bundle_root_context(metadata, payload), payload["rows"])
    payload = bind_flow_bucket_row_hash(metadata, payload, index.manifest())
    index = index.changed(context=bundle_root_context(metadata, payload))
    metadata = {**metadata, "content_hash": index.root, "full_content_hash": index.row_content_hash,
                "authoritative_footer": payload["presentation"]["metadata"]["authoritative_footer"]}
    return metadata, payload, encode_flow_bundle(metadata, payload, bucket_index=index)


@pytest.mark.parametrize("template_hash", [False, True])
def test_bucket_row_complete_and_delta_never_rehash_flat_table(monkeypatch, template_hash):
    from business_api.runtime_snapshot_transfer import bind_flow_bucket_row_hash
    from costflow.services import cloud_runtime
    from costflow.services.flow_bucket_hash import bundle_root_context

    metadata, payload, encoded = _bucket_row_fixture(template_hash=template_hash)

    def forbidden(*args, **kwargs):
        raise AssertionError("bucket rows reconstructed a legacy whole-table hash")

    monkeypatch.setattr(cloud_runtime, "canonical_flow_content_hash", forbidden)
    monkeypatch.setattr(cloud_runtime, "canonical_snapshot_content_hash", forbidden)
    base = read_flow_bundle([encoded])["payload"]["rows"]
    changed = {**base[0], "values": {**base[0]["values"], "remark": "edited"}}
    target_metadata = {**metadata, "revision": "2"}
    target_payload = {**payload, "projection_revision": "2"}
    with monkeypatch.context() as guard:
        guard.setattr(FlowBucketIndex, "__init__", forbidden)
        index = base.bucket_index.changed(context=base.context, upserts=[changed])
        prepared = bind_flow_bucket_row_hash(target_metadata, target_payload, index.manifest())
        index = index.changed(context=bundle_root_context(target_metadata, prepared))
        candidate = base.prepare_delta(base_root=base.bucket_index.root,
            target_context=bundle_root_context(target_metadata, prepared), target_root=index.root,
            changed_bucket_hashes={i: value for i, value in enumerate(index.bucket_hashes)
                                  if value != base.bucket_index.bucket_hashes[i]}, upserts=[changed])
    final = {**prepared, "rows": candidate}
    target_metadata.update(content_hash=index.root, full_content_hash=index.row_content_hash,
        authoritative_footer=final["presentation"]["metadata"]["authoritative_footer"])
    complete = read_flow_bundle([encode_flow_bundle(target_metadata, final, bucket_index=index)])
    assert complete["payload"]["rows"].bucket_index.manifest() == candidate.bucket_index.manifest()
    assert candidate[1] is base[1] and candidate[0] == changed
    assert index.row_content_hash != base.bucket_index.row_content_hash


@pytest.mark.parametrize("fault", ["footer_schema", "footer_hash", "header_hash", "end_hash", "legacy_authority",
                                   "unknown_context_field", "unknown_context_schema"])
@pytest.mark.parametrize("template_hash", [False, True])
def test_bucket_row_bundle_rejects_mixed_or_corrupt_checksum_authority(fault, template_hash):
    _, _, encoded = _bucket_row_fixture(template_hash=template_hash)
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    metadata = frames[0]["envelope"]
    if fault == "footer_schema":
        metadata["authoritative_footer"]["row_content_hash_schema"] = "unknown"
    elif fault == "footer_hash":
        metadata["authoritative_footer"]["result_content_hash"] = "0" * 64
    elif fault == "header_hash":
        metadata["full_content_hash"] = "0" * 64
    elif fault == "end_hash":
        frames[-1]["full_content_hash"] = "0" * 64
    elif fault == "unknown_context_field":
        frames[1]["payload_metadata"]["future_widget"] = {"note": "changed outside the known fields"}
    elif fault == "unknown_context_schema":
        frames[1]["payload_metadata"]["content_context_schema"] = "unknown"
    else:
        metadata["content_hash_schema"] = "snapshot_canonical.v1"
    prior = b"".join(json.dumps(frame, ensure_ascii=False).encode() + b"\n" for frame in frames[:-1])
    frames[-1]["body_sha256"] = hashlib.sha256(prior).hexdigest()
    modified = gzip.compress(prior + json.dumps(frames[-1]).encode() + b"\n")
    with pytest.raises(FlowBundleError):
        read_flow_bundle([modified])


@pytest.mark.parametrize("fault", ["missing_algorithm", "unknown_algorithm", "legacy_algorithm",
                                   "manifest_algorithm", "context_only_algorithm", "legacy_footer"])
def test_template_bundle_rejects_algorithm_confusion_even_with_valid_frame_digest(fault):
    from costflow.services.flow_bucket_hash import TEMPLATE_ROW_SCHEMA

    _, _, encoded = _bucket_row_fixture(template_hash=True)
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    payload = frames[1]["payload_metadata"]
    if fault == "missing_algorithm":
        payload.pop("row_hash_schema")
    elif fault == "unknown_algorithm":
        payload["row_hash_schema"] = "future.unrecognized"
    elif fault == "legacy_algorithm":
        payload["row_hash_schema"] = ""
    elif fault == "manifest_algorithm":
        frames[-1]["bucket_manifest"].pop("row_hash_schema")
    elif fault == "context_only_algorithm":
        payload.pop("row_hash_schema")
        frames[0]["envelope"]["row_hash_schema"] = TEMPLATE_ROW_SCHEMA
    else:
        frames[0]["envelope"]["authoritative_footer"]["schema_version"] = "flow_footer.v1"
    prior = b"".join(json.dumps(frame, ensure_ascii=False).encode() + b"\n" for frame in frames[:-1])
    frames[-1]["body_sha256"] = hashlib.sha256(prior).hexdigest()
    with pytest.raises(FlowBundleError):
        read_flow_bundle([gzip.compress(prior + json.dumps(frames[-1]).encode() + b"\n")])


@pytest.mark.parametrize("template_hash", [False, True])
def test_bucket_footer_display_checks_its_versioned_checksum(template_hash):
    from costflow.services.cloud_financial_display import (
        CloudFinancialDisplayError,
        _validated_authoritative_footer,
    )

    metadata, _, _ = _bucket_row_fixture(template_hash=template_hash)
    footer = metadata["authoritative_footer"]
    arguments = {"snapshot_revision": metadata["revision"], "query_hash": "", "total_count": metadata["total_count"],
                 "result_content_hash": metadata["full_content_hash"]}
    assert _validated_authoritative_footer(footer, **arguments) == footer
    with pytest.raises(CloudFinancialDisplayError):
        _validated_authoritative_footer({**footer, "row_content_hash_schema": "unsupported"}, **arguments)


def test_compact_flow_context_retains_shared_hashes_without_catalog_bodies(monkeypatch):
    from costflow.services import flow_bucket_hash
    from costflow.services.flow_row_store import freeze_flow_value

    metadata = {"scope_key": "p1", "view_key": "flow", "revision": "1"}
    catalog = freeze_flow_value({"options": [{"value": "vendor-1", "label": "private supplier body"}]})
    payload = {"content_context_schema": "flow_context_refs.v1", "state": "ready", "total_count": 1,
               "candidate_sources": {"vendor_master": catalog},
               "presentation": {"metadata": {"authoritative_footer": {"amount": 10}}}}
    first = flow_bucket_hash.bundle_root_context(metadata, payload)
    assert "private supplier body" not in json.dumps(first)
    assert first["payload_metadata"]["presentation"]["metadata"]["authoritative_footer"] == {"amount": 10}
    original = flow_bucket_hash._hash

    def forbid_shared_body(value):
        if value is catalog:
            raise AssertionError("metadata change rehashed the unchanged shared catalog")
        return original(value)

    monkeypatch.setattr(flow_bucket_hash, "_hash", forbid_shared_body)
    changed = flow_bucket_hash.bundle_root_context({**metadata, "revision": "2"},
        {**payload, "presentation": {"metadata": {"authoritative_footer": {"amount": 11}}}})
    assert changed != first
    assert changed["payload_metadata"]["shared_refs"] == first["payload_metadata"]["shared_refs"]
    assert changed["payload_metadata"]["presentation"]["metadata"]["authoritative_footer"] == {"amount": 11}


def test_flow_root_bundle_verifies_all_rows_without_legacy_snapshot_encoding(monkeypatch):
    from costflow.services import cloud_runtime

    metadata, payload, encoded = _root_fixture()

    def forbidden_legacy_hash(*args, **kwargs):
        raise AssertionError("root-authoritative bundles must not re-encode the whole snapshot")

    monkeypatch.setattr(cloud_runtime, "canonical_snapshot_content_hash", forbidden_legacy_hash)
    result = read_flow_bundle([encoded])
    assert result == {**metadata, "payload": payload}
    assert result["payload"]["rows"].bucket_index.root == metadata["content_hash"]


def test_flow_root_encoder_rejects_prepared_index_from_another_scope():
    from business_api.read_models import ReadModelUnavailable
    from costflow.services.flow_bucket_hash import bundle_root_context

    metadata, payload, _ = _root_fixture()
    wrong_index = FlowBucketIndex(bundle_root_context({**metadata, "scope_key": "another"}, payload), payload["rows"])
    with pytest.raises(ReadModelUnavailable, match="preparation binding"):
        encode_flow_bundle(metadata, payload, bucket_index=wrong_index)


@pytest.mark.parametrize("fault", ["schema", "downgrade", "root", "scope", "revision", "dictionary", "permissions"])
def test_flow_root_bundle_rejects_changed_authority_even_with_rehashed_body(fault):
    _, _, encoded = _root_fixture()
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    header = frames[0]["envelope"]
    if fault == "schema":
        header["content_hash_schema"] = ["flow_bucket_root.v1"]
    elif fault == "downgrade":
        header["content_hash_schema"] = "snapshot_canonical.v1"
    elif fault == "root":
        header["content_hash"] = "0" * 64
    elif fault in {"scope", "revision"}:
        header["scope_key" if fault == "scope" else "revision"] = "changed"
    elif fault == "dictionary":
        frames[1]["payload_metadata"]["candidate_sources"] = {"unexpected": True}
    else:
        frames[2]["rows"][0][6][0][2] += 1  # Change the row's OCC permission binding.
    prefix = b"".join(json.dumps(frame).encode() + b"\n" for frame in frames[:-1])
    frames[-1]["body_sha256"] = hashlib.sha256(prefix).hexdigest()
    changed = gzip.compress(prefix + json.dumps(frames[-1]).encode() + b"\n")
    with pytest.raises(FlowBundleError):
        read_flow_bundle([changed])


def test_bundle_encodes_nested_row_whole_and_streams_oversized_text(monkeypatch):
    from business_api import runtime_snapshot_transfer as transfer

    metadata, payload, _ = _fixture()
    payload["rows"][0]["values"]["details"] = [
        {"name": "original value", "value": index, "allowed": True} for index in range(60)]
    payload["rows"][1]["values"]["remark"] = "中文\n" * 100000
    metadata["full_content_hash"] = canonical_flow_content_hash(payload["rows"])
    metadata["content_hash"] = canonical_snapshot_content_hash(payload)
    encode = transfer._json
    sizes, whole_rows = [], []

    def measured(value):
        encoded = encode(value)
        sizes.append(len(encoded))
        if isinstance(value, dict) and value.get("type") == "rows":
            whole_rows.append(value)
        return encoded

    monkeypatch.setattr(transfer, "_json", measured)
    encoded = encode_flow_bundle(metadata, payload)
    assert len(whole_rows) == 1
    assert max(sizes) <= 65536
    assert read_flow_bundle([encoded])["payload"]["rows"] == payload["rows"]


@pytest.mark.parametrize("registration_fails", [False, True])
def test_complete_end_waits_for_authoritative_registration(registration_fails):
    from business_api.runtime_snapshot_transfer import _flow_bundle_parts

    metadata, payload, _ = _fixture()
    parts, calls = [], []

    def before_end():
        frames = [json.loads(line) for line in b"".join(parts).splitlines()]
        assert sum(len(frame["rows"]) for frame in frames if frame["type"] == "rows") == len(payload["rows"])
        assert all(frame["type"] != "end" for frame in frames)
        calls.append("registered")
        if registration_fails:
            raise RuntimeError("authority changed during registration")

    def collect():
        for part in _flow_bundle_parts(metadata, payload, before_end=before_end):
            parts.append(part)

    if registration_fails:
        with pytest.raises(RuntimeError, match="authority changed"):
            collect()
        with pytest.raises(FlowBundleError, match="incomplete"):
            read_flow_bundle([gzip.compress(b"".join(parts))])
    else:
        collect()
        assert read_flow_bundle([gzip.compress(b"".join(parts))])["payload"] == payload
    assert calls == ["registered"]


def test_long_frame_search_scans_each_decoded_byte_once(monkeypatch):
    import costflow.services.flow_bundle as reader

    metadata, payload, _ = _fixture()
    payload["rows"][0]["values"]["remark"] = "原始备注" * 100000
    metadata["full_content_hash"] = canonical_flow_content_hash(payload["rows"])
    metadata["content_hash"] = canonical_snapshot_content_hash(payload)
    encoded = encode_flow_bundle(metadata, payload)
    searched = 0

    class CountedBuffer(bytearray):
        def find(self, needle, start=0):
            nonlocal searched
            position = super().find(needle, start)
            searched += (position + 1 if position >= 0 else len(self)) - start
            return position

    monkeypatch.setattr(reader, "bytearray", CountedBuffer, raising=False)
    decoded = read_flow_bundle([encoded])
    assert decoded["payload"] == payload
    assert searched <= len(gzip.decompress(encoded)), "partial frames were repeatedly scanned from their beginning"


@pytest.mark.parametrize("chunk_size", [1, 7, 65536])
def test_complete_bundle_roundtrip_requires_transport_eof(chunk_size):
    metadata, payload, encoded = _fixture()
    exhausted = False

    def chunks():
        nonlocal exhausted
        for offset in range(0, len(encoded), chunk_size):
            yield encoded[offset:offset + chunk_size]
        exhausted = True

    assert read_flow_bundle(chunks()) == {**metadata, "payload": payload}
    assert exhausted


@pytest.mark.parametrize("fault", ["trailer", "end", "gzip_extra", "frame_extra", "digest", "count",
                                    "duplicate_row", "row_width", "missing_index", "value", "order"])
def test_corrupt_bundle_never_returns_candidate(fault):
    _, _, encoded = _fixture()
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    if fault == "trailer":
        encoded = encoded[:-3]
    elif fault == "gzip_extra":
        encoded += gzip.compress(b"extra")
    else:
        if fault == "end":
            frames.pop()
        elif fault == "frame_extra":
            frames.append({"type": "rows", "rows": []})
        elif fault == "digest":
            frames[-1]["body_sha256"] = "0" * 64
        elif fault == "count":
            frames[-1]["actual_rows"] = 1
        elif fault == "duplicate_row":
            frames[3] = frames[2]
        elif fault == "row_width":
            frames[2]["rows"][0][0].append("extra")
        elif fault == "missing_index":
            frames[2]["rows"][0][2] = [-1]
        elif fault == "value":
            frames[2]["rows"][0][1][0] = "tampered"
        elif fault == "order":
            frames[1], frames[2] = frames[2], frames[1]
        if fault == "value":
            prior = b"".join(json.dumps(frame, ensure_ascii=False).encode() + b"\n" for frame in frames[:-1])
            frames[-1]["body_sha256"] = hashlib.sha256(prior).hexdigest()
        encoded = gzip.compress(b"".join(json.dumps(frame, ensure_ascii=False).encode() + b"\n" for frame in frames))
    with pytest.raises(FlowBundleError):
        read_flow_bundle([encoded])


@pytest.mark.parametrize("profiles,factory", [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize("expired_access", [False, True])
def test_httpx_adapter_streams_bundle_without_read_or_json_and_fetches_preferences(profiles, factory, expired_access, monkeypatch, tmp_path):
    import httpx

    metadata, payload, encoded = _fixture()
    encoding = "normalized-row-arrays.v6" if factory else "normalized-row-arrays.v4"
    if profiles:
        encoded = encode_flow_bundle(metadata, payload, row_encoding=encoding)
    calls = []
    tokens = ["token"]

    def renew(rejected):
        assert rejected == tokens[0] == "token"
        tokens[0] = "renewed-token"
        return tokens[0]

    class Stream(httpx.SyncByteStream, httpx.AsyncByteStream):
        def __iter__(self):
            for offset in range(0, len(encoded), 11):
                yield encoded[offset:offset + 11]

        async def __aiter__(self):
            for chunk in self:
                yield chunk

    class Response(httpx.Response):
        def read(self):
            raise AssertionError("full response read")

        async def aread(self):
            raise AssertionError("full response async read")

        def json(self, **kwargs):
            raise AssertionError("full response json")

    def handler(request):
        calls.append(request)
        if request.url.path == "/runtime/snapshots":
            assert request.headers["X-CostFlow-Flow-Bundle"] == "flow_bundle.v1"
            assert request.headers.get("X-CostFlow-Flow-Row-Encoding") == (encoding if profiles else None)
            assert request.headers["X-CostFlow-Expected-User-Id"] == "u1"
            if expired_access and len(calls) == 1:
                return httpx.Response(401, json={"code": "invalid_token"})
            assert request.headers["Authorization"] == f"Bearer {tokens[0]}"
            return Response(200, headers={"Content-Encoding": "gzip", "X-CostFlow-Flow-Bundle": "flow_bundle.v1",
                "Content-Type": "application/x-costflow-flow-bundle+ndjson"}, stream=Stream())
        assert request.url.path == "/runtime/flow/preferences"
        return httpx.Response(200, json={"scope_key": "p1", "view_key": "flow", "preferences": {"hidden": ["remark"]}})

    if factory:
        from types import SimpleNamespace

        from costflow.services.cloud_runtime import VerifiedSnapshotStore, build_cloud_runtime

        client_type = httpx.Client
        async_client_type = httpx.AsyncClient

        def client_factory(**kwargs):
            assert kwargs["trust_env"] is False
            return client_type(transport=httpx.MockTransport(handler), **kwargs)

        def async_client_factory(**kwargs):
            assert kwargs["trust_env"] is False
            return async_client_type(transport=httpx.MockTransport(handler), **kwargs)

        monkeypatch.setattr(httpx, "Client", client_factory)
        # Factory snapshot reads own an async transport for cancellation. Keep
        # those requests on the same strict mock as the legacy sync client.
        monkeypatch.setattr(httpx, "AsyncClient", async_client_factory)
        cloud = SimpleNamespace(is_session_ready=True, current_user_id=lambda: "u1",
            session_id=lambda: "s1", _access_token=lambda: tokens[0], refresh_access_token=renew)
        runtime = build_cloud_runtime(None, cloud, base_url="https://test", verify=False,
            cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite"))
        adapter = runtime._adapter
    else:
        client = httpx.Client(transport=httpx.MockTransport(handler))
        adapter = HttpxCloudRuntimeAdapter(base_url="https://test", token_provider=lambda: tokens[0], token_refresher=renew,
            session_id_provider=lambda: "s1", session_registrar=lambda: SessionReady("u1", "s1", True),
            client=client, flow_bundle_enabled=True, flow_row_profiles_enabled=profiles)
    try:
        result = adapter.fetch_authoritative_snapshot(CloudScope("u1", "local", "p1", "flow"))
        assert result.payload == {**payload, "preferences": {"hidden": ["remark"]}}
        assert isinstance(result.payload["rows"], FlowRowStore)
        assert result.payload["rows"].bucket_index.row_count == len(payload["rows"])
        assert len(calls) == 2 + int(expired_access)
        if expired_access:
            assert calls[0].headers["X-CostFlow-Operation-Id"] == calls[1].headers["X-CostFlow-Operation-Id"]
            assert calls[0].url == calls[1].url
        encoded = encoded[:-3]
        with pytest.raises(SnapshotVerificationError):
            adapter._request_published_snapshot(CloudScope("u1", "local", "p1", "flow"),
                "/runtime/snapshots", params={"scope_key": "p1", "view_key": "flow", "complete_flow": "true"})
        assert len(calls) == 3 + int(expired_access)  # No retry or preference read after corrupt transport.
    finally:
        adapter.close()


@pytest.mark.parametrize("retry", ["session", "transport", "token"])
@pytest.mark.parametrize("encoding", ["normalized-row-arrays.v4", "normalized-row-arrays.v5", "normalized-row-arrays.v6"])
def test_bundle_manifest_retry_preserves_representation_negotiation(retry, encoding):
    import httpx

    metadata, _, _ = _fixture()
    calls = []

    def handler(request):
        calls.append(request)
        assert request.url.path == "/runtime/snapshots/manifest"
        assert request.headers["X-CostFlow-Flow-Bundle"] == "flow_bundle.v1"
        assert request.headers["X-CostFlow-Flow-Row-Encoding"] == encoding
        assert request.url.params["complete_flow"] == "true"
        if len(calls) == 1:
            if retry == "transport":
                raise httpx.ConnectError("fixture reconnect")
            if retry == "token":
                return httpx.Response(401, json={"code": "token_expired"})
            return httpx.Response(401, json={"code": "session_unknown"})
        return httpx.Response(200, json=metadata)

    adapter = HttpxCloudRuntimeAdapter(base_url="https://test", token_provider=lambda: "token",
        token_refresher=lambda rejected: "renewed-token",
        session_id_provider=lambda: "s1", session_registrar=lambda: SessionReady("u1", "s1", True),
        client=httpx.Client(transport=httpx.MockTransport(handler)), flow_bundle_enabled=True,
        flow_row_profiles_enabled=True, flow_edit_groups_enabled=encoding != "normalized-row-arrays.v4",
        flow_structure_aliases_enabled=encoding == "normalized-row-arrays.v6")
    try:
        manifest = adapter.fetch_snapshot_manifest(CloudScope("u1", "local", "p1", "flow"))
        assert manifest.content_hash == metadata["content_hash"]
        assert len(calls) == 2
        if retry == "token":
            assert calls[1].headers["Authorization"] == "Bearer renewed-token"
    finally:
        adapter.close()


def test_bundle_does_not_return_before_transport_exhaustion_or_beyond_size_limit(monkeypatch):
    import costflow.services.flow_bundle as bundle

    _, _, encoded = _fixture()

    def failed_transport():
        yield encoded
        raise OSError("transport did not finish")

    with pytest.raises(OSError):
        read_flow_bundle(failed_transport())
    monkeypatch.setattr(bundle, "MAX_DECODED_BYTES", 32)
    with pytest.raises(FlowBundleError, match="oversized"):
        read_flow_bundle([encoded])


@pytest.mark.parametrize("flow_root,bucket_rows,template_hash", [(False, False, False), (True, False, False), (True, True, False), (True, True, True)])
@pytest.mark.parametrize("retry", ["session", "transport"])
@pytest.mark.parametrize("profiles", [False, True])
def test_bundle_session_retry_preserves_stream_negotiation(flow_root, bucket_rows, retry, profiles, template_hash):
    import httpx

    metadata, payload, encoded = _bucket_row_fixture(template_hash=template_hash) if bucket_rows else _root_fixture() if flow_root else _fixture()
    if profiles:
        encoded = encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v4")
    calls = []
    registrations = []
    row_schema = "flow_template_row_buckets.v1" if template_hash else "flow_row_buckets.v1"

    def handler(request):
        calls.append(request)
        assert request.headers.get("X-CostFlow-Flow-Root") == ("flow_bucket_root.v1" if flow_root else None)
        assert request.headers.get("X-CostFlow-Flow-Row-Encoding") == ("normalized-row-arrays.v4" if profiles else None)
        assert request.headers.get("X-CostFlow-Flow-Row-Hash") == (row_schema if bucket_rows else None)
        if len(calls) == 1:
            if retry == "transport":
                raise httpx.ConnectError("fixture reconnect")
            return httpx.Response(401, json={"code": "session_unknown"})
        assert request.headers["X-CostFlow-Flow-Bundle"] == "flow_bundle.v1"
        assert request.headers["X-CostFlow-Expected-User-Id"] == "u1"
        return httpx.Response(200, stream=httpx.ByteStream(encoded), headers={"Content-Encoding": "gzip",
            "X-CostFlow-Flow-Bundle": "flow_bundle.v1", "Content-Type": "application/x-costflow-flow-bundle+ndjson"})

    def register():
        registrations.append(True)
        return SessionReady("u1", "s1", True)

    adapter = HttpxCloudRuntimeAdapter(base_url="https://test", token_provider=lambda: "token",
        session_id_provider=lambda: "s1", session_registrar=register,
        client=httpx.Client(transport=httpx.MockTransport(handler)), flow_bundle_enabled=True, flow_root_enabled=flow_root,
        flow_bucket_rows_enabled=bucket_rows, flow_row_profiles_enabled=profiles, flow_row_hash_schema=row_schema)
    try:
        result = adapter._request("GET", "/runtime/snapshots", params={"scope_key": metadata["scope_key"]},
                                  expected_user_id="u1", _stream_flow_bundle=True, _flow_root=flow_root, _flow_bucket_rows=bucket_rows)
        assert len(result["payload"]["rows"]) == len(payload["rows"])
        assert len(calls) == 2 and len(registrations) == (1 if retry == "session" else 0)
    finally:
        adapter.close()


@pytest.mark.parametrize("profiles", [False, True])
def test_adapter_rejects_silent_bucket_row_protocol_downgrade(profiles):
    import httpx

    _, _, encoded = _root_fixture()

    def handler(request):
        return httpx.Response(200, stream=httpx.ByteStream(encoded), headers={"Content-Encoding": "gzip",
            "X-CostFlow-Flow-Bundle": "flow_bundle.v1", "Content-Type": "application/x-costflow-flow-bundle+ndjson"})

    adapter = HttpxCloudRuntimeAdapter(base_url="https://test", token_provider=lambda: "token",
        session_id_provider=lambda: "s1", session_registrar=lambda: SessionReady("u1", "s1", True),
        client=httpx.Client(transport=httpx.MockTransport(handler)), flow_bundle_enabled=True, flow_root_enabled=True,
        flow_bucket_rows_enabled=not profiles, flow_row_profiles_enabled=profiles)
    try:
        with pytest.raises(SnapshotVerificationError, match="did not honor"):
            adapter._request("GET", "/runtime/snapshots", _stream_flow_bundle=True, _flow_root=True, _flow_bucket_rows=not profiles)
    finally:
        adapter.close()


def _shared_fixture():
    identities = [f"identity-{index:04}" for index in range(200)]
    rows = [{"row_key": f"r{index}", "record_row_ids": identities,
             "values": {"row_id": f"r{index}", "record_id": 1,
                        "record_row_ids": identities, "project_ids": ["p1", "p2"]}}
            for index in range(100)]
    payload = {"view_key": "flow", "complete": True, "total_count": len(rows), "rows": rows, "preferences": {}}
    metadata = {"view_key": "flow", "scope_key": "p1", "revision": "1", "total_count": len(rows),
                "full_content_hash": canonical_flow_content_hash(rows), "content_hash": canonical_snapshot_content_hash(payload)}
    return metadata, payload, encode_flow_bundle(metadata, payload)


def test_sibling_vectors_are_transmitted_once_and_shared_readonly_after_validation():
    import copy

    metadata, payload, encoded = _shared_fixture()
    body = gzip.decompress(encoded)
    frames = [json.loads(line) for line in body.splitlines()]
    assert frames[0]["row_encoding"] == "normalized-row-arrays.v3"
    assert len(frames[1]["shared_vectors"]) == 2
    assert body.count(b"identity-0001") == 1
    assert len(body) < len(json.dumps(payload).encode()) / 10
    result = read_flow_bundle([encoded])
    assert result == {**metadata, "payload": payload}
    rows = result["payload"]["rows"]
    shared = rows[0]["record_row_ids"]
    assert shared is rows[0]["values"]["record_row_ids"] is rows[-1]["record_row_ids"]
    assert copy.deepcopy(shared) is shared
    with pytest.raises(TypeError, match="immutable"):
        shared.append("new")
    with pytest.raises(TypeError, match="immutable"):
        shared[0] = "changed"
    assert rows[-1]["record_row_ids"][0] == "identity-0000"


@pytest.mark.parametrize("fault", ["range", "target", "duplicate_ref", "catalog", "catalog_duplicate"])
def test_shared_vector_tampering_is_rejected_even_with_new_body_digest(fault):
    _, _, encoded = _shared_fixture()
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    entry = frames[2]["rows"][0]
    if fault == "range":
        entry[4][0][1] = 999
    elif fault == "target":
        index = frames[0]["row_fields"].index("row_key")
        entry[0][index] = None
        entry[4] = [[index, 0]]
    elif fault == "duplicate_ref":
        entry[4].append(entry[4][0])
    elif fault == "catalog":
        frames[1]["shared_vectors"][0][0] = "forged"
    else:
        frames[1]["shared_vectors"].append(frames[1]["shared_vectors"][0])
    prefix = b"".join(json.dumps(frame, ensure_ascii=False).encode() + b"\n" for frame in frames[:-1])
    frames[-1]["body_sha256"] = hashlib.sha256(prefix).hexdigest()
    wire = gzip.compress(prefix + json.dumps(frames[-1]).encode() + b"\n")
    with pytest.raises(FlowBundleError):
        read_flow_bundle([wire])


@pytest.mark.parametrize("version,width", [("v1", 4), ("v2", 6)])
def test_reader_keeps_legacy_row_array_encoding_compatible(version, width):
    metadata, payload, encoded = _fixture()
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    frames[0]["row_encoding"] = "normalized-row-arrays." + version
    del frames[1]["edit_templates"]
    if version == "v1":
        del frames[1]["shared_vectors"]
    for frame in frames[2:-1]:
        frame["rows"] = [row[:width] for row in frame["rows"]]
    prefix = b"".join(json.dumps(frame, ensure_ascii=False).encode() + b"\n" for frame in frames[:-1])
    frames[-1]["body_sha256"] = hashlib.sha256(prefix).hexdigest()
    assert read_flow_bundle([gzip.compress(prefix + json.dumps(frames[-1]).encode() + b"\n")]) == {**metadata, "payload": payload}


def _edit_fixture():
    from business_api.runtime_snapshots import runtime_row_authority

    rows = []
    for index in range(100):
        values = {"row_id": f"r{index}", "record_id": index + 1,
                  "recognized_project_id": "p1" if index % 2 else "p2",
                  "_contract_allocation_selection": True, "allocation_assignment_revision": index + 3}
        raw = {"row_id": f"r{index}", "row_revision": index + 1}
        authority = runtime_row_authority("flow", raw, values, {}, row_key=f"r{index}")
        rows.append({"row_key": f"r{index}", "values": values, **authority})
    payload = {"view_key": "flow", "complete": True, "total_count": len(rows), "rows": rows, "preferences": {}}
    metadata = {"view_key": "flow", "scope_key": "__org__", "revision": "1", "total_count": len(rows),
                "full_content_hash": canonical_flow_content_hash(rows), "content_hash": canonical_snapshot_content_hash(payload)}
    return metadata, payload, encode_flow_bundle(metadata, payload)


def _profile_fixture():
    metadata, payload, _ = _shared_fixture()
    for row in payload["rows"]:
        row.update(editable_fields=["remark"], field_revisions={"remark": 7},
                   cell_backgrounds={"recognized_cost_code": "#ffff00"},
                   tooltips={"recognized_cost_code": {"message_key": "unmatched", "params": {}}})
    metadata["full_content_hash"] = canonical_flow_content_hash(payload["rows"])
    metadata["content_hash"] = canonical_snapshot_content_hash(payload)
    return metadata, payload


@pytest.mark.parametrize("root", [False, True])
def test_optional_v4_row_profiles_are_lossless_shared_and_smaller(root):
    from costflow.services.flow_bucket_hash import bundle_root_context

    metadata, payload = _profile_fixture()
    if root:
        metadata["content_hash_schema"] = "flow_bucket_root.v1"
        metadata["content_hash"] = FlowBucketIndex(bundle_root_context(metadata, payload), payload["rows"]).root
    legacy = encode_flow_bundle(metadata, payload)
    encoded = encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v4")
    assert len(gzip.decompress(encoded)) < len(gzip.decompress(legacy))
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    assert frames[0]["row_encoding"] == "normalized-row-arrays.v4"
    assert len(frames[1]["row_profiles"]) == 1
    assert all("row_key" not in profile and "entity_id" not in profile for profile in frames[1]["row_profiles"])
    result = read_flow_bundle([encoded])
    assert result == {**metadata, "payload": payload}
    rows = result["payload"]["rows"]
    assert rows[0]["field_revisions"] is rows[-1]["field_revisions"]
    with pytest.raises(TypeError, match="immutable"):
        rows[0]["field_revisions"]["remark"] = 8
    assert json.loads(gzip.decompress(legacy).splitlines()[0])["row_encoding"] == "normalized-row-arrays.v3"


@pytest.mark.parametrize("fault", ["identity", "duplicate", "missing", "reference", "bool", "target", "content"])
def test_v4_row_profile_tampering_is_rejected_even_with_new_frame_digest(fault):
    metadata, payload = _profile_fixture()
    encoded = encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v4")
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    if fault == "identity":
        frames[1]["row_profiles"][0]["row_key"] = "injected"
    elif fault == "duplicate":
        frames[1]["row_profiles"].append(frames[1]["row_profiles"][0])
    elif fault == "missing":
        del frames[1]["row_profiles"]
    elif fault in {"reference", "bool"}:
        frames[2]["rows"][0][7] = 999 if fault == "reference" else True
    elif fault == "target":
        index = frames[0]["row_fields"].index("editable_fields")
        frames[2]["rows"][0][0][index] = ["remark"]
    else:
        frames[1]["row_profiles"][0]["field_revisions"]["remark"] = 8
    prefix = b"".join(json.dumps(frame).encode() + b"\n" for frame in frames[:-1])
    frames[-1]["body_sha256"] = hashlib.sha256(prefix).hexdigest()
    with pytest.raises(FlowBundleError):
        read_flow_bundle([gzip.compress(prefix + json.dumps(frames[-1]).encode() + b"\n")])


def test_v4_profile_capacity_and_large_values_fall_back_losslessly(monkeypatch):
    from costflow.services import flow_row_profiles

    metadata, payload = _profile_fixture()
    payload["rows"][0]["tooltips"] = {"remark": "large" * 20_000}
    payload["rows"][1]["cell_backgrounds"] = {"recognized_cost_code": "#111111"}
    payload["rows"][2]["cell_backgrounds"] = {"recognized_cost_code": "#111111"}
    monkeypatch.setattr(flow_row_profiles, "MAX_PROFILES", 1)
    metadata["full_content_hash"] = canonical_flow_content_hash(payload["rows"])
    metadata["content_hash"] = canonical_snapshot_content_hash(payload)
    encoded = encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v4")
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    assert len(frames[1]["row_profiles"]) == 1
    assert frames[2]["rows"][0][7] is None
    assert frames[5]["rows"][0][7] is None
    assert read_flow_bundle([encoded]) == {**metadata, "payload": payload}


@pytest.mark.parametrize("before,after", [(False, 0), (1, 1.0), (0.0, -0.0), ([True], [1])])
@pytest.mark.parametrize("intern", [False, True])
def test_v4_repeated_profiles_preserve_json_distinct_equal_python_values(before, after, intern):
    metadata, payload = _profile_fixture()
    for index, row in enumerate(payload["rows"]):
        row["tooltips"] = {"remark": {"params": {"value": before if index < 2 else after}}}
    metadata["full_content_hash"] = canonical_flow_content_hash(payload["rows"])
    metadata["content_hash"] = canonical_snapshot_content_hash(payload)
    original_json = json.dumps(payload, sort_keys=True)
    if intern:
        from costflow.services.flow_row_profiles import FlowProfileInterner

        interner = FlowProfileInterner()
        for row in payload["rows"]:
            interner.apply(row)
        assert json.dumps(payload, sort_keys=True) == original_json
    encoded = encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v4")
    result = read_flow_bundle([encoded])
    assert json.dumps(result["payload"], sort_keys=True, default=flow_json_default) == json.dumps(payload, sort_keys=True)


@pytest.mark.parametrize("large", [False, True])
def test_shared_column_values_preserve_complete_bundle_and_all_hashes(large):
    from copy import deepcopy

    from business_api.change_events import canonical_content_hash
    from costflow.services.flow_bucket_hash import _hash
    from costflow.services.flow_column_values import FlowColumnValues, pack_flow_values

    metadata, payload = _profile_fixture()
    payload["rows"][0]["values"]["remark"] = "汉字\n" * (30_000 if large else 1)
    payload["rows"][1]["values"].pop("remark", None)
    metadata["full_content_hash"] = canonical_flow_content_hash(payload["rows"])
    metadata["content_hash"] = canonical_snapshot_content_hash(payload)
    expected = deepcopy(payload)
    layouts = {}
    for row in payload["rows"]:
        row["values"] = pack_flow_values(row["values"], layouts)
    assert isinstance(payload["rows"][0]["values"], FlowColumnValues)
    assert gzip.decompress(encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v4")) == gzip.decompress(
        encode_flow_bundle(metadata, expected, row_encoding="normalized-row-arrays.v4"))
    assert payload == expected
    assert _hash(payload) == _hash(expected)
    assert canonical_content_hash(payload) == canonical_content_hash(expected)
    assert canonical_snapshot_content_hash(payload) == metadata["content_hash"]
    assert canonical_flow_content_hash(payload["rows"]) == metadata["full_content_hash"]
    assert read_flow_bundle([encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v4")]) == {**metadata, "payload": expected}
    values = payload["rows"][0]["values"]
    assert deepcopy(values) is values
    with pytest.raises(TypeError):
        values.cells = ()
    with pytest.raises(TypeError):
        values.layout["injected"] = 0
    with pytest.raises(KeyError):
        values["missing-field"]


def test_server_profile_interning_is_bounded_immutable_and_lossless(monkeypatch):
    from copy import deepcopy

    from costflow.services import flow_row_profiles

    monkeypatch.setattr(flow_row_profiles, "MAX_PROFILES", 1)
    interner = flow_row_profiles.FlowProfileInterner()
    rows = [{"row_key": str(index), "field_revisions": {"remark": revision},
             "tooltips": {"remark": {"params": ["text"]}}} for index, revision in enumerate((1, 1, 2))]
    original = deepcopy(rows)
    original_payload = rows[0]["tooltips"]
    for row in rows:
        interner.apply(row)
    assert rows == original
    assert rows[0]["field_revisions"] is rows[1]["field_revisions"]
    assert len(interner.profiles) == 1
    assert type(rows[2]["field_revisions"]) is dict
    original_payload["remark"]["params"].append("changed")
    assert rows == original
    with pytest.raises(TypeError, match="immutable"):
        rows[0]["tooltips"]["remark"]["params"].append("changed")
    large = {"tooltips": {"remark": "x" * 10_000}}
    large_original = large["tooltips"]
    interner.apply(large)
    assert large["tooltips"] is large_original
    assert len(interner.profiles) == 1


def test_server_profile_interning_releases_both_structure_aliases_without_hiding_mismatch():
    import weakref

    from costflow.services.flow_row_profiles import FlowProfileInterner

    class Profile(dict):
        pass

    interner = FlowProfileInterner()
    def row():
        style = Profile(remark="#aabbcc")
        return {"cell_backgrounds": style, "values": {"cell_backgrounds": style}}, weakref.ref(style)

    first, _ = row()
    interner.apply(first)
    second, released = row()
    interner.apply(second)
    assert second["values"]["cell_backgrounds"] is first["cell_backgrounds"]
    assert second["cell_backgrounds"] is first["cell_backgrounds"]
    assert released() is None
    divergent = {"cell_backgrounds": {"remark": "#aabbcc"},
                 "values": {"cell_backgrounds": {"remark": "#different"}}}
    interner.apply(divergent)
    assert divergent["values"]["cell_backgrounds"] == {"remark": "#different"}


def test_v4_singleton_profiles_before_shared_profiles_keep_correct_row_binding():
    metadata, payload = _profile_fixture()
    payload["rows"][0]["field_revisions"] = {"remark": 999}
    metadata["content_hash"] = canonical_snapshot_content_hash(payload)
    metadata["full_content_hash"] = canonical_flow_content_hash(payload["rows"])
    encoded = encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v4")
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    assert len(frames[1]["row_profiles"]) == 1
    assert frames[2]["rows"][0][7] is None
    assert frames[3]["rows"][0][7] == 0
    assert read_flow_bundle([encoded]) == {**metadata, "payload": payload}


def test_retained_route_encoding_expands_each_shared_template_only_once(monkeypatch):
    from business_api.runtime_snapshot_transfer import _flow_edit_bindings, _flow_edit_catalog
    from costflow.services.flow_row_store import FlowEditBindings

    metadata, payload, encoded = _edit_fixture()
    expected_templates, expected_indices = _flow_edit_catalog(payload["rows"])
    expected_bindings = [_flow_edit_bindings(row["field_mutations"], expected_indices) for row in payload["rows"]]
    rows = read_flow_bundle([encoded])["payload"]["rows"]
    original = FlowEditBindings.__getitem__
    calls = []
    def counted(self, key):
        calls.append(key)
        return original(self, key)
    monkeypatch.setattr(FlowEditBindings, "__getitem__", counted)
    templates, indices = _flow_edit_catalog(rows)
    assert templates == expected_templates
    assert [_flow_edit_bindings(row["field_mutations"], indices) for row in rows] == expected_bindings
    assert len(calls) == len(templates)
    assert gzip.decompress(encode_flow_bundle(metadata, {**payload, "rows": rows})) == gzip.decompress(encoded)


def test_received_rows_and_delta_share_column_layout_without_mutable_value_aliases():
    from costflow.services.flow_column_values import FlowColumnValues
    from costflow.services.flow_row_store import thaw_flow_value

    _, original, encoded = _edit_fixture()
    store = read_flow_bundle([encoded])["payload"]["rows"]
    assert all(isinstance(row["values"], FlowColumnValues) for row in store)
    layout = store[0]["values"].layout
    assert all(row["values"].layout is layout for row in store)
    assert store == original["rows"]
    replacement = thaw_flow_value(store[0])
    replacement["values"]["record_id"] += 1000
    context = {**store.context, "revision": "next"}
    target = store.bucket_index.changed(context=context, upserts=[replacement])
    changes = {i: digest for i, digest in enumerate(target.bucket_hashes) if digest != store.bucket_index.bucket_hashes[i]}
    candidate = store.prepare_delta(base_root=store.bucket_index.root, target_context=context,
        target_root=target.root, changed_bucket_hashes=changes, upserts=[replacement])
    assert candidate[0]["values"].layout is layout
    assert candidate[1] is store[1]
    assert candidate[0]["values"]["record_id"] == original["rows"][0]["values"]["record_id"] + 1000
    replacement["values"]["record_id"] = -1
    assert candidate[0]["values"]["record_id"] != -1
    with pytest.raises(TypeError):
        layout["record_id"] = 1000


def test_grid_cell_overlay_shares_facts_and_isolates_mutable_presentation():
    from copy import deepcopy

    from costflow.services.flow_column_values import FlowCellOverlay
    from costflow.services.flow_row_store import FlowRowStore

    store = FlowRowStore({}, [{"row_key": "one", "values": {"amount": "12.30", "remark": "original",
                                                              "nested": {"raw": [1, 2]}}}])
    base = store[0]["values"]
    assert base.get("amount") == "12.30" and "amount" in base
    assert base.get("missing", "fallback") == "fallback" and "missing" not in base
    cells = FlowCellOverlay(base, {"marker": {"selected": True}})
    class NoIteration(dict):
        def __iter__(self):
            raise AssertionError("nonempty base must not enumerate overrides for truthiness")

    cells.changes = NoIteration(cells.changes)
    assert bool(cells)
    cells.changes = dict(cells.changes)
    cells["remark"] = "draft"
    del cells["amount"]
    assert cells.get("amount", "deleted") == "deleted"
    cells["null"] = None
    assert cells.get("null", "fallback") is None and "null" in cells
    del cells["null"]
    assert dict(cells) == {"remark": "draft", "nested": {"raw": [1, 2]}, "marker": {"selected": True}}
    assert len(cells) == 3
    copied = deepcopy(cells)
    assert copied.base is cells.base is base
    copied["marker"]["selected"] = False
    copied["amount"] = "7"
    assert copied["amount"] == "7" and "amount" not in cells
    assert cells["marker"]["selected"] is True
    assert base["amount"] == "12.30" and base["remark"] == "original"
    with pytest.raises(TypeError):
        cells["nested"]["raw"].append(3)
    flattened = FlowCellOverlay(cells, {"other": "value"})
    assert flattened.base is base and len(flattened) == 4
    cells.clear()
    assert len(cells) == 0 and dict(cells) == {}
    assert not cells
    cells["new"] = None
    assert cells and len(cells) == 1
    del cells["new"]
    assert not cells
    cells["amount"] = 0
    assert cells and len(cells) == 1
    del cells["amount"]
    assert not cells
    assert len(base) == 3 and flattened["remark"] == "draft"


def test_received_column_layout_budget_preserves_unusual_fields_and_nested_values():
    rows = [{"row_key": f"row-{i}", "values": {f"unusual-{i}": [i, {"text": "original"}]}}
            for i in range(260)]
    context = {"scope_key": "project", "view_key": "flow", "revision": "1"}
    reference = FlowBucketIndex(context, rows)
    store = FlowRowStore(context, rows)
    assert len(store.value_layouts) == 256
    assert store == rows and store.bucket_index.manifest() == reference.manifest()
    rows[-1]["values"]["unusual-259"][1]["text"] = "changed"
    assert store[-1]["values"]["unusual-259"][1]["text"] == "original"
    with pytest.raises(TypeError):
        store[-1]["values"]["unusual-259"].append("changed")


def test_real_flow_edit_routes_share_templates_and_keep_each_row_binding():
    metadata, payload, encoded = _edit_fixture()
    body = gzip.decompress(encoded)
    frames = [json.loads(line) for line in body.splitlines()]
    templates = frames[1]["edit_templates"]
    assert len(templates) == 7
    assert body.count(b'"revision_scope"') == 7
    assert all("entity_id" not in item["descriptor"] and "expected_revision" not in item["descriptor"] for item in templates)
    restored = read_flow_bundle([encoded])
    assert restored == {**metadata, "payload": payload}
    for index, row in enumerate(restored["payload"]["rows"]):
        assert "flow_amount" not in row["field_mutations"]
        for descriptor in row["field_mutations"].values():
            assert descriptor["entity_id"] == f"r{index}" and descriptor["expected_revision"] == index + 1
            assert descriptor["payload"]["project_id"] == ("p1" if index % 2 else "p2")
        assert row["field_mutations"]["attributed_contract"]["payload"]["expected_assignment_revision"] == index + 3


def test_compact_edit_mapping_preserves_json_and_mapping_consumers():
    from copy import deepcopy

    from costflow.services.flow_row_store import FlowEditBindings

    _, payload, encoded = _edit_fixture()
    restored = read_flow_bundle([encoded])
    for original, row in zip(payload["rows"], restored["payload"]["rows"], strict=True):
        expected = original["field_mutations"]
        compact = row["field_mutations"]
        assert isinstance(compact, FlowEditBindings)
        assert compact == expected and expected == compact
        assert not (compact != expected or expected != compact)
        for materialized in (dict(compact), {**compact}, compact.copy(), compact | {}, {} | compact):
            assert materialized == expected
        updated = {}
        updated.update(compact)
        assert updated == expected
        assert list(compact.values()) == list(expected.values())
        assert list(compact.items()) == list(expected.items())
        assert json.dumps(compact, sort_keys=True) == json.dumps(expected, sort_keys=True)
        assert deepcopy(compact) is compact
        assert compact.get("absent", "fallback") == "fallback"
        for field in expected:
            assert compact.get(field) == expected[field]
        # Retained bindings are compact; equal string-only row/project payloads
        # share one immutable object, without changing per-field descriptions.
        first = dict.__getitem__(compact, "recognized_cost_code")
        second = dict.__getitem__(compact, "remark")
        assert isinstance(first, tuple) and first[3] is second[3]


def test_restored_edit_templates_keep_nested_payloads_immutable_and_detached():
    metadata, payload, _ = _edit_fixture()
    nested = {"notes": [{"text": "original"}]}
    payload["rows"][0]["field_mutations"]["remark"]["payload"]["context"] = nested
    metadata["content_hash"] = canonical_snapshot_content_hash(payload)
    metadata["full_content_hash"] = canonical_flow_content_hash(payload["rows"])
    restored = read_flow_bundle([encode_flow_bundle(metadata, payload)])
    assert restored == {**metadata, "payload": payload}
    mutations = restored["payload"]["rows"][0]["field_mutations"]
    descriptor = mutations["remark"]
    for target, key, value in ((mutations, "remark", {}), (descriptor, "entity_id", "other"),
            (descriptor["payload"], "project_id", "other"),
            (descriptor["payload"]["context"]["notes"][0], "text", "changed")):
        with pytest.raises(TypeError, match="immutable"):
            target[key] = value
    with pytest.raises(TypeError, match="immutable"):
        descriptor["payload"]["context"]["notes"].append({})
    nested["notes"][0]["text"] = "changed original"
    assert descriptor["payload"]["context"]["notes"][0]["text"] == "original"


def test_edit_templates_keep_absent_empty_and_invalid_optional_values_distinct():
    metadata, payload, _ = _edit_fixture()
    payload["rows"][0]["field_mutations"]["recognized_vendor_name"].pop("options_source", None)
    payload["rows"][1]["field_mutations"]["recognized_vendor_name"]["options_source"] = None
    payload["rows"][2]["field_mutations"]["recognized_vendor_name"]["options_source"] = ""
    metadata["content_hash"] = canonical_snapshot_content_hash(payload)
    encoded = encode_flow_bundle(metadata, payload)
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    assert frames[2]["rows"][0][6] is not None
    assert frames[3]["rows"][0][6] is None
    assert frames[4]["rows"][0][6] is not None
    assert read_flow_bundle([encoded]) == {**metadata, "payload": payload}


def test_edit_catalog_keeps_late_template_variants_and_unknown_legacy_descriptors():
    metadata, payload, _ = _edit_fixture()
    payload["rows"][-1]["field_mutations"]["recognized_vendor_name"]["options_source"] = "vendor_override.v2"
    payload["rows"][1]["field_mutations"]["remark"]["future_descriptor"] = {"preserved": True}
    metadata["content_hash"] = canonical_snapshot_content_hash(payload)
    encoded = encode_flow_bundle(metadata, payload)
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    vendor_templates = [template for template in frames[1]["edit_templates"]
                        if template["field"] == "recognized_vendor_name"]
    assert len(vendor_templates) == 2
    assert frames[3]["rows"][0][6] is None  # Unknown legacy descriptors stay inline.
    assert read_flow_bundle([encoded]) == {**metadata, "payload": payload}


@pytest.mark.parametrize("fault", ["reference", "duplicate", "revision", "entity", "payload", "template", "executable"])
def test_edit_template_or_binding_tampering_never_passes_authoritative_hash(fault):
    _, _, encoded = _edit_fixture()
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    bindings = frames[2]["rows"][0][6]
    if fault == "reference":
        bindings[0][0] = 999
    elif fault == "duplicate":
        bindings.append(bindings[0])
    elif fault == "revision":
        bindings[0][2] += 1
    elif fault == "entity":
        bindings[0][1] = "r99"
    elif fault == "payload":
        bindings[0][3]["field_key"] = "amount"
    elif fault == "template":
        frames[1]["edit_templates"][0]["field"] = "flow_amount"
    else:
        frames[1]["edit_templates"][0]["descriptor"]["expression"] = "not executable"
    prefix = b"".join(json.dumps(frame, ensure_ascii=False).encode() + b"\n" for frame in frames[:-1])
    frames[-1]["body_sha256"] = hashlib.sha256(prefix).hexdigest()
    with pytest.raises(FlowBundleError):
        read_flow_bundle([gzip.compress(prefix + json.dumps(frames[-1]).encode() + b"\n")])


@pytest.mark.parametrize("value,expected", [(["a", "b"], ([None], [[0, 0]])),
    ([1, 2], ([[1, 2]], [])), ([["a"], "b"], ([[["a"], "b"]], [])),
    ([None, True], ([[None, True]], []))])
def test_vector_reference_lookup_preserves_non_string_values(value, expected):
    from business_api.runtime_snapshot_transfer import _flow_row_array

    assert _flow_row_array(["record_row_ids"], {"record_row_ids": value},
                           {("a", "b"): 0}, [0]) == expected


def test_vector_lookup_does_not_admit_non_json_string_impostor():
    from business_api.runtime_snapshot_transfer import _flow_row_array, _flow_shared_vectors

    class Impostor:
        def __hash__(self):
            return hash("a")

        def __eq__(self, other):
            return other == "a"

    values = [Impostor(), "b"]
    rows = [{"record_row_ids": values, "values": {}}] * 2
    assert _flow_shared_vectors(rows) == ([], {})
    inline, references = _flow_row_array(["record_row_ids"], rows[0], {("a", "b"): 0}, [0])
    assert inline[0] is values
    assert references == []


@pytest.mark.parametrize("variant", ["ordinary", "typed_extensions", "different_revision", "unknown_route"])
@pytest.mark.parametrize("root", [False, True])
def test_v5_edit_groups_preserve_exact_routes_and_content_roots(variant, root):
    from costflow.services.flow_bucket_hash import bundle_root_context

    metadata, payload, _ = _edit_fixture()
    routes = payload["rows"][0]["field_mutations"]
    if variant == "typed_extensions":
        for route, value in zip(routes.values(), [True, 1, 0.0, -0.0, None, [False, 0], {"x": "中文"}], strict=True):
            route["payload"]["extension"] = value
    elif variant == "different_revision":
        for index, route in enumerate(routes.values()):
            route["expected_revision"] = index + 2
    elif variant == "unknown_route":
        next(iter(routes.values()))["future_extension"] = {"keep": True}
    metadata["full_content_hash"] = canonical_flow_content_hash(payload["rows"])
    metadata["content_hash"] = canonical_snapshot_content_hash(payload)
    if root:
        metadata["content_hash_schema"] = "flow_bucket_root.v1"
        metadata["content_hash"] = FlowBucketIndex(bundle_root_context(metadata, payload), payload["rows"]).root
    original = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    older = encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v4")
    encoded = encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v5")
    assert len(gzip.decompress(encoded)) < len(gzip.decompress(older))
    result = read_flow_bundle([encoded], expected_row_encoding="normalized-row-arrays.v5")
    assert result == {**metadata, "payload": payload}
    assert json.dumps(result["payload"], sort_keys=True, ensure_ascii=False, default=flow_json_default) == original
    assert json.dumps(payload, sort_keys=True, ensure_ascii=False) == original
    with pytest.raises(FlowBundleError):
        read_flow_bundle([encoded], expected_row_encoding="normalized-row-arrays.v4")
    restored = result["payload"]["rows"][0]["field_mutations"]
    with pytest.raises(TypeError):
        restored["remark"]["payload"]["project_id"] = "another-project"


@pytest.mark.parametrize("fault", ["duplicate", "empty", "bool_reference", "reference", "revision", "entity", "override", "group_shape"])
def test_v5_edit_group_corruption_rejected_with_recomputed_body_digest(fault):
    metadata, payload, _ = _edit_fixture()
    encoded = encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v5")
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    groups = frames[2]["rows"][0][6]
    if fault == "duplicate":
        groups.append(deepcopy(groups[0]))
    elif fault == "empty":
        groups[0][3] = []
    elif fault == "bool_reference":
        groups[0][3][0] = True
    elif fault == "reference":
        groups[0][3][0] = -1
    elif fault == "revision":
        groups[0][1] += 1
    elif fault == "entity":
        groups[0][0] = "another-leaf"
    elif fault == "override":
        groups[0][2]["field_key"] = "amount"
    else:
        groups[0] = {}
    prefix = b"".join(json.dumps(frame, ensure_ascii=False).encode() + b"\n" for frame in frames[:-1])
    frames[-1]["body_sha256"] = hashlib.sha256(prefix).hexdigest()
    with pytest.raises(FlowBundleError):
        read_flow_bundle([gzip.compress(prefix + json.dumps(frames[-1]).encode() + b"\n")])


def _mirrored_fixture():
    metadata, payload = _profile_fixture()
    for row in payload["rows"]:
        row.update(shared_columns=["flow_amount", "flow_project", "flow_payee"],
                   span_overrides={"flow_amount": "flow_payee"})
        for field in ("shared_columns", "span_overrides"):
            row["values"][field] = row[field]
    metadata["full_content_hash"] = canonical_flow_content_hash(payload["rows"])
    metadata["content_hash"] = canonical_snapshot_content_hash(payload)
    return metadata, payload


@pytest.mark.parametrize("root", [False, True])
def test_v6_mirrored_structure_preserves_exact_values_and_root(root):
    from costflow.services.flow_bucket_hash import bundle_root_context

    metadata, payload = _mirrored_fixture()
    # Equal-but-distinct and divergent values remain explicit, never silently
    # replaced by their similarly named top-level structure.
    payload["rows"][0]["values"]["span_overrides"] = deepcopy(payload["rows"][0]["span_overrides"])
    payload["rows"][1]["values"]["span_overrides"] = {"original": "different"}
    del payload["rows"][2]["values"]["shared_columns"]
    metadata["full_content_hash"] = canonical_flow_content_hash(payload["rows"])
    metadata["content_hash"] = canonical_snapshot_content_hash(payload)
    if root:
        metadata["content_hash_schema"] = "flow_bucket_root.v1"
        metadata["content_hash"] = FlowBucketIndex(bundle_root_context(metadata, payload), payload["rows"]).root
    before = deepcopy(payload)
    old = encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v5")
    encoded = encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v6")
    assert len(gzip.decompress(encoded)) < len(gzip.decompress(old))
    result = read_flow_bundle([encoded], expected_row_encoding="normalized-row-arrays.v6")
    assert result == {**metadata, "payload": payload}
    assert payload == before
    row = result["payload"]["rows"][-1]
    assert row["values"]["span_overrides"] is row["span_overrides"]
    with pytest.raises(TypeError):
        row["values"]["span_overrides"]["changed"] = True


@pytest.mark.parametrize("fault", ["bool", "negative", "range", "float", "content", "occupied", "missing", "shape"])
def test_v6_invalid_mirrored_reference_rejected_after_digest_repair(fault):
    from costflow.services.runtime_presentation import PRESENTATION_STRUCTURE_FIELDS

    metadata, payload = _mirrored_fixture()
    encoded = encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v6")
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    entry = frames[2]["rows"][0]
    mask = entry[8]
    assert mask
    fields = [key for key in frames[0]["value_fields"]
              if key in PRESENTATION_STRUCTURE_FIELDS and key in frames[0]["row_fields"]]
    field = fields[(mask & -mask).bit_length() - 1]
    position = frames[0]["value_fields"].index(field)
    if fault == "bool":
        entry[8] = True
    elif fault == "negative":
        entry[8] = -1
    elif fault == "range":
        entry[8] = 1 << len(fields)
    elif fault == "float":
        entry[8] = float(mask)
    elif fault == "content":
        frames[1]["row_profiles"][entry[7]][field] = ["injected"]
    elif fault == "occupied":
        entry[1][position] = {"injected": True}
    elif fault == "missing":
        entry[3].append(position)
        entry[3].sort()
    else:
        entry[8] = {}
    prefix = b"".join(json.dumps(frame, ensure_ascii=False).encode() + b"\n" for frame in frames[:-1])
    frames[-1]["body_sha256"] = hashlib.sha256(prefix).hexdigest()
    with pytest.raises(FlowBundleError):
        read_flow_bundle([gzip.compress(prefix + json.dumps(frames[-1]).encode() + b"\n")])
