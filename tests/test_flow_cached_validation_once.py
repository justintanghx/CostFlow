"""Owned disk previews verify canonical content once without relaxing UI gates."""

import sqlite3
import threading
from contextlib import nullcontext
from dataclasses import replace

import pytest

from costflow.services import cloud_runtime, cloud_view_authority
from costflow.services.cloud_runtime import (
    HttpCloudRuntime,
    SnapshotEnvelope,
    SnapshotVerificationError,
    VerifiedSnapshotStore,
)
from costflow.services.cloud_view_authority import SnapshotValidationError, validate_view_snapshot
from costflow.services.flow_bucket_hash import bundle_root_context
from costflow.services.flow_row_store import FlowRowStore
from tests.test_cloud_runtime import _Adapter, _manifest, _Protector, _scope
from tests.test_cloud_view_authority import _envelope


def _cached_runtime(tmp_path, *, mutate=None, root=False, compact=True, row_count=8):
    scope = _scope(project_id="project")
    payload = _envelope(scope, flow_row_count=row_count).payload
    payload["projection_revision"] = "r1"
    payload["presentation"]["authority_evidence"]["project_row_counts"] = {
        scope.project_id: len(payload["rows"])
    }
    if mutate is not None:
        mutate(payload)
    if compact:
        payload["rows"] = FlowRowStore(
            bundle_root_context(
                {"scope_key": scope.project_id, "view_key": "flow", "revision": "r1"}, payload
            ),
            payload["rows"],
        )
    envelope = SnapshotEnvelope(_manifest("r1", payload, 7, scope=scope), payload)
    if root:
        envelope = replace(
            envelope,
            manifest=replace(
                envelope.manifest,
                content_hash_schema="flow_bucket_root.v1",
                content_hash=payload["rows"].bucket_index.root,
            ),
        )
    cache = VerifiedSnapshotStore(tmp_path / "preview.sqlite", protector=_Protector())
    if compact:
        cache.activate_page(envelope)
    else:
        cache.activate(envelope)
    adapter = _Adapter([], [])
    runtime = HttpCloudRuntime(adapter, cache=cache, authorized_project_ids=(scope.project_id,))
    return runtime, cache, envelope


@pytest.mark.parametrize("compact", [False, True])
def test_fresh_disk_preview_hashes_canonical_snapshot_once(tmp_path, monkeypatch, compact):
    runtime, _cache, envelope = _cached_runtime(tmp_path, compact=compact)
    calls = []
    checksum_calls = []
    canonical_hash = cloud_runtime.canonical_snapshot_content_hash
    row_checksum = cloud_view_authority.canonical_flow_content_hash

    def hash_content(payload):
        calls.append(payload)
        return canonical_hash(payload)

    def checksum(rows):
        checksum_calls.append(rows)
        return row_checksum(rows)

    monkeypatch.setattr(cloud_runtime, "canonical_snapshot_content_hash", hash_content)
    monkeypatch.setattr(cloud_view_authority, "canonical_snapshot_content_hash", hash_content)
    monkeypatch.setattr(cloud_view_authority, "canonical_flow_content_hash", checksum)
    result = runtime.load_validated_view_snapshot(envelope.manifest.scope, last_known=True)
    assert len(calls) == 1
    assert checksum_calls == [result.rows]
    if compact:
        assert isinstance(result.rows, FlowRowStore)
        assert result.rows is result.payload["rows"]
    else:
        assert result.rows is not result.payload["rows"]
    assert runtime.peek_verified_snapshot(envelope.manifest.scope) is None
    assert runtime._adapter.manifest_calls == runtime._adapter.snapshot_calls == 0


@pytest.mark.parametrize("fault", ["hierarchy", "checksum", "preferences", "contract", "fields"])
def test_hash_valid_disk_preview_keeps_ui_checks_and_does_not_evict(tmp_path, fault):
    def mutate(payload):
        if fault == "hierarchy":
            row = payload["rows"][0]
            row["parent_row_key"] = row["values"]["parent_row_key"] = row["row_key"]
        elif fault == "checksum":
            payload["paging"]["result_content_hash"] = "bad"
        elif fault == "preferences":
            payload["preferences"]["content_hash"] = "bad"
        elif fault == "contract":
            payload["presentation"]["contract"] = {}
        else:
            row = payload["rows"][0]
            row["editable_fields"] = ["missing"]

    runtime, cache, envelope = _cached_runtime(tmp_path, mutate=mutate)
    error = (
        SnapshotValidationError if fault in {"hierarchy", "checksum"} else SnapshotVerificationError
    )
    with pytest.raises(error):
        runtime.load_validated_view_snapshot(envelope.manifest.scope, last_known=True)
    assert cache.load_current(envelope.manifest.scope) is not None
    assert runtime.peek_verified_snapshot(envelope.manifest.scope) is None


@pytest.mark.parametrize("public_store", [False, True])
@pytest.mark.parametrize("fault", ["hash", "footer"])
def test_corrupt_disk_content_still_rejected_and_evicted(tmp_path, public_store, fault):
    runtime, cache, envelope = _cached_runtime(tmp_path)
    with sqlite3.connect(cache.path) as conn:
        if fault == "hash":
            conn.execute("UPDATE verified_snapshots SET content_hash='corrupt'")
        else:
            conn.execute("UPDATE verified_snapshots SET authoritative_footer='{}'")
    result = (
        cache.load_current(envelope.manifest.scope)
        if public_store
        else runtime.load_validated_view_snapshot(envelope.manifest.scope, last_known=True)
    )
    assert result is None
    assert cache.current_manifest(envelope.manifest.scope) is None


def test_returned_mutable_payload_never_carries_reusable_verification(tmp_path):
    runtime, cache, envelope = _cached_runtime(tmp_path)
    result = runtime.load_validated_view_snapshot(envelope.manifest.scope, last_known=True)
    result.payload["projection_revision"] = "tampered"
    with pytest.raises(SnapshotValidationError, match="content hash"):
        validate_view_snapshot(
            SnapshotEnvelope(envelope.manifest, result.payload),
            expected_scope=envelope.manifest.scope,
        )
    again = runtime.load_validated_view_snapshot(envelope.manifest.scope, last_known=True)
    assert again.presentation["metadata"]["project_id"] == envelope.manifest.scope.project_id
    public = cache.load_current(envelope.manifest.scope)
    public.payload["projection_revision"] = "tampered"
    with pytest.raises(SnapshotValidationError, match="content hash"):
        validate_view_snapshot(public, expected_scope=envelope.manifest.scope)


@pytest.mark.parametrize("where", ["decode", "ui"])
@pytest.mark.parametrize("boundary", ["invalidate", "close", "session"])
@pytest.mark.parametrize("cycle", [False, True])
def test_preview_fences_authority_changes_through_ui_validation(
    tmp_path, monkeypatch, where, boundary, cycle
):
    runtime, cache, envelope = _cached_runtime(tmp_path)
    scope = envelope.manifest.scope
    changed = []
    boundaries = []
    monkeypatch.setattr(
        runtime._adapter, "set_session_boundary_callback", boundaries.append, raising=False
    )
    runtime.set_session_boundary_callback(None)

    def change():
        if not changed:
            changed.append(True)
            if boundary == "close":
                runtime.close()
            elif boundary == "session":
                boundaries[0](cloud_runtime.SessionReady("u1", "s2", True))
            else:
                runtime.invalidate_snapshot(scope)

    owner, name = (
        (cache._protector, "unprotect")
        if where == "decode"
        else (cloud_view_authority, "canonical_flow_content_hash")
    )
    original = getattr(owner, name)

    def interrupted(*args, **kwargs):
        result = original(*args, **kwargs)
        change()
        return result

    monkeypatch.setattr(owner, name, interrupted)
    with runtime.snapshot_load_cycle() if cycle else nullcontext():
        with pytest.raises(SnapshotVerificationError, match="changed while"):
            runtime.load_validated_view_snapshot(scope, last_known=True)
        if cycle:
            assert not runtime._snapshot_load_local.cycle
    assert cache.current_manifest(scope) == envelope.manifest


def test_ui_consumer_runs_after_cache_lock_and_propagates_failure(tmp_path, monkeypatch):
    runtime, cache, envelope = _cached_runtime(tmp_path)
    finished = threading.Event()

    def fail_after_read(_rows):
        def read_manifest():
            cache.current_manifest(envelope.manifest.scope)
            finished.set()

        reader = threading.Thread(target=read_manifest, daemon=True)
        reader.start()
        reader.join(5)
        assert finished.is_set(), "UI validation held the encrypted cache lock"
        raise SnapshotValidationError("visible UI failure")

    monkeypatch.setattr(cloud_view_authority, "canonical_flow_content_hash", fail_after_read)
    with pytest.raises(SnapshotValidationError, match="visible UI failure"):
        runtime.load_validated_view_snapshot(envelope.manifest.scope, last_known=True)
    assert cache.current_manifest(envelope.manifest.scope) == envelope.manifest


@pytest.mark.parametrize("source", ["memory", "root"])
def test_memory_and_root_previews_still_enter_public_validation(tmp_path, monkeypatch, source):
    runtime, _cache, envelope = _cached_runtime(tmp_path, root=source == "root")
    if source == "memory":
        runtime._adapter.manifests.append(envelope.manifest)
        runtime.load_authoritative_snapshot(envelope.manifest.scope)
    calls = []
    validate = cloud_view_authority.validate_view_snapshot

    def public_validate(candidate, *, expected_scope):
        calls.append(candidate)
        return validate(candidate, expected_scope=expected_scope)

    monkeypatch.setattr(cloud_view_authority, "validate_view_snapshot", public_validate)
    result = runtime.load_validated_view_snapshot(envelope.manifest.scope, last_known=True)
    assert len(calls) == 1
    assert result.rows is calls[0].payload["rows"]


@pytest.mark.parametrize("change", ["none", "damaged_check", "missing_table", "manifest", "metadata", "blocks", "order"])
def test_restored_flow_rechecks_actual_content_after_restart(tmp_path, monkeypatch, change):
    runtime, store, original = _cached_runtime(tmp_path)
    scope = original.manifest.scope
    assert store.load_current(scope) is not None
    # The second reader has no Python objects or verification state from the first.
    reopened = VerifiedSnapshotStore(store.path, protector=_Protector())
    with reopened._connect() as db:
        assert db.execute("SELECT COUNT(*) FROM verified_flow_content_checks").fetchone()[0] == 1
        if change == "damaged_check":
            db.execute("UPDATE verified_flow_content_checks SET protected_digest=?", (b"damaged",))
        elif change == "missing_table":
            db.execute("DROP TABLE verified_flow_content_checks")
        elif change == "manifest":
            db.execute("UPDATE verified_snapshots SET content_hash=?", ("1"*64,))
        elif change == "metadata":
            head = reopened._decode_payload(db.execute("SELECT payload FROM verified_snapshots").fetchone()[0])
            head["metadata"]["projection_revision"] = "different"
            db.execute("UPDATE verified_snapshots SET payload=?", (
                reopened._protector.protect(cloud_runtime._compressed_snapshot_payload(head)),))
        elif change == "blocks":
            db.execute("UPDATE verified_flow_blocks SET payload=?", (b"damaged",))
        elif change == "order":
            db.execute("UPDATE verified_flow_order SET payload=?", (b"damaged",))
    calls = []
    hash_content = cloud_runtime.canonical_snapshot_content_hash
    def counted(payload):
        calls.append(True)
        return hash_content(payload)
    monkeypatch.setattr(cloud_runtime, "canonical_snapshot_content_hash", counted)
    loaded = reopened.load_current(scope)
    if change in {"none", "damaged_check", "missing_table"}:
        assert loaded is not None and list(loaded.payload["rows"]) == list(original.payload["rows"])
        assert len(calls) == int(change != "none")
    else:
        assert loaded is None
        if change == "manifest":
            assert calls == [True]


def test_confirmed_view_uses_private_verified_preview(tmp_path, monkeypatch):
    runtime, _, original = _cached_runtime(tmp_path)
    scope = original.manifest.scope
    runtime._adapter.manifests.append(original.manifest)
    with runtime.snapshot_load_cycle():
        preview = runtime.load_validated_view_snapshot(scope, last_known=True)
        expected_revision = preview.payload["projection_revision"]
        preview.payload["projection_revision"] = "local-change"
        preview.preferences["test-only"] = True

        def unexpected_hash(*args):
            pytest.fail("the unchanged owned cache was hashed again")

        for module in (cloud_runtime, cloud_view_authority):
            monkeypatch.setattr(module, "canonical_snapshot_content_hash", unexpected_hash)
        current = runtime.load_validated_view_snapshot(scope, revalidate=True)
    assert current.rows is preview.rows
    assert current.payload["projection_revision"] == expected_revision
    assert "test-only" not in current.preferences
    assert runtime._adapter.manifest_calls == 1 and runtime._adapter.snapshot_calls == 0


def test_owned_ui_preview_preserves_one_decode_online_confirmation(tmp_path, monkeypatch):
    runtime, cache, envelope = _cached_runtime(tmp_path)
    runtime._adapter.manifests.append(envelope.manifest)
    from costflow.services import flow_block_cache

    reads = []
    read = flow_block_cache.read

    def counted(*args, **kwargs):
        reads.append(True)
        return read(*args, **kwargs)

    monkeypatch.setattr(flow_block_cache, "read", counted)
    with runtime.snapshot_load_cycle():
        preview = runtime.load_validated_view_snapshot(envelope.manifest.scope, last_known=True)
        current = runtime.revalidate_authoritative_snapshot(envelope.manifest.scope)
    assert reads == [True]
    assert current.payload["rows"] is preview.rows
    assert runtime._adapter.manifest_calls == 1
    assert runtime._adapter.snapshot_calls == 0
    assert cache.current_manifest(envelope.manifest.scope) == envelope.manifest


@pytest.mark.parametrize(
    "kind", ["duck", "public_override", "private_override", "instance_override"]
)
def test_custom_cache_loading_keeps_override_and_full_validation(tmp_path, monkeypatch, kind):
    from types import SimpleNamespace

    runtime, cache, envelope = _cached_runtime(tmp_path)
    candidate = cache.load_current(envelope.manifest.scope)
    candidate.payload["projection_revision"] = "tampered"
    calls = []

    def supplied(scope):
        calls.append(scope)
        return candidate

    if kind == "duck":
        replacement = SimpleNamespace(load_current=supplied)
    elif kind == "instance_override":
        replacement = cache
        monkeypatch.setattr(replacement, "load_current", supplied)
    else:

        class CustomStore(VerifiedSnapshotStore):
            pass

        name = "load_current" if kind == "public_override" else "_load_current"
        setattr(CustomStore, name, lambda self, scope, **kwargs: supplied(scope))
        replacement = CustomStore(cache.path, protector=_Protector())
    runtime = HttpCloudRuntime(runtime._adapter, cache=replacement)
    with pytest.raises(SnapshotValidationError, match="content hash"):
        runtime.load_validated_view_snapshot(envelope.manifest.scope, last_known=True)
    assert calls == [envelope.manifest.scope]


def test_runtime_authority_precedes_owned_ui_consumer(tmp_path, monkeypatch):
    def mutate(payload):
        payload["presentation"]["authority_evidence"]["project_row_counts"] = {"other": 8}

    runtime, cache, envelope = _cached_runtime(tmp_path, mutate=mutate)
    checks = []
    checksum = cloud_view_authority.canonical_flow_content_hash

    def checked(rows):
        checks.append(True)
        return checksum(rows)

    monkeypatch.setattr(cloud_view_authority, "canonical_flow_content_hash", checked)
    with runtime.snapshot_load_cycle():
        with pytest.raises(SnapshotVerificationError, match="project completion evidence"):
            runtime.load_validated_view_snapshot(envelope.manifest.scope, last_known=True)
        assert not runtime._snapshot_load_local.cycle
    assert not checks
    assert cache.current_manifest(envelope.manifest.scope) == envelope.manifest


@pytest.mark.parametrize("decoder", ["_decode_payload", "_decode_stored_payload"])
def test_custom_decoder_cannot_supply_shared_payload_to_owned_consumer(tmp_path, monkeypatch, decoder):
    runtime, cache, envelope = _cached_runtime(tmp_path, compact=False)
    shared = cache.load_current(envelope.manifest.scope).payload

    class SharedDecoderStore(VerifiedSnapshotStore):
        pass

    setattr(SharedDecoderStore, decoder, lambda self, *args, **kwargs: shared)
    runtime = HttpCloudRuntime(runtime._adapter,
                              cache=SharedDecoderStore(cache.path, protector=_Protector()))
    validate_authority = cloud_runtime._validate_authoritative_snapshot_payload

    def change_external_payload(*args, **kwargs):
        result = validate_authority(*args, **kwargs)
        # A custom decoder can retain aliases. This unknown presentation field
        # is committed by the canonical hash, not the business row checksum.
        shared["presentation"]["external_metadata"] = "changed after cache verification"
        return result

    monkeypatch.setattr(cloud_runtime, "_validate_authoritative_snapshot_payload", change_external_payload)
    with pytest.raises(SnapshotValidationError, match="content hash"):
        runtime.load_validated_view_snapshot(envelope.manifest.scope, last_known=True)


def test_standard_reader_subclass_keeps_owned_decode_optimization(tmp_path, monkeypatch):
    runtime, cache, envelope = _cached_runtime(tmp_path)
    reads = []

    class ObservedStore(VerifiedSnapshotStore):
        def _connect(self):
            reads.append(True)
            return super()._connect()

    runtime = HttpCloudRuntime(
        runtime._adapter, cache=ObservedStore(cache.path, protector=_Protector())
    )

    def reject_duplicate(_payload):
        raise AssertionError("fresh cache re-entered public canonical hash")

    monkeypatch.setattr(cloud_view_authority, "canonical_snapshot_content_hash", reject_duplicate)
    result = runtime.load_validated_view_snapshot(envelope.manifest.scope, last_known=True)
    assert result.rows and reads


def test_partial_cache_replacement_gets_full_public_validation(tmp_path, monkeypatch):
    def partial(payload):
        payload["rows"] = payload["rows"][:4]
        payload["paging"].update(page_count=4, has_more=True, next_cursor="next-page")

    runtime, cache, envelope = _cached_runtime(tmp_path / "partial", mutate=partial, compact=False)
    _other, _other_cache, complete = _cached_runtime(tmp_path / "complete")
    complete.payload["projection_revision"] = "tampered"
    monkeypatch.setattr(cache, "load_complete_flow_delta", lambda manifest: None)
    monkeypatch.setattr(cache, "load_complete_flow", lambda manifest: complete)
    with pytest.raises(SnapshotValidationError, match="content hash"):
        runtime.load_validated_view_snapshot(envelope.manifest.scope, last_known=True)


def test_query_cache_cannot_be_consumed_as_complete_preview(tmp_path, monkeypatch):
    runtime, _cache, envelope = _cached_runtime(
        tmp_path, mutate=lambda payload: payload.update(query_hash="query")
    )

    def reject(_rows):
        raise AssertionError("query snapshot reached complete UI validation")

    monkeypatch.setattr(cloud_view_authority, "canonical_flow_content_hash", reject)
    assert runtime.load_validated_view_snapshot(envelope.manifest.scope, last_known=True) is None


@pytest.mark.parametrize("fault", ["account", "permission"])
def test_preview_authorization_precedes_disk_decode(tmp_path, monkeypatch, fault):
    runtime, cache, envelope = _cached_runtime(tmp_path)
    scope = envelope.manifest.scope
    if fault == "account":
        scope = replace(scope, account_id="other")
    else:
        runtime._authorized_project_ids = ("other",)

    def reject(_protected):
        raise AssertionError("unauthorized preview decoded cache")

    monkeypatch.setattr(cache._protector, "unprotect", reject)
    with pytest.raises(SnapshotVerificationError):
        runtime.load_validated_view_snapshot(scope, last_known=True)

def test_display_search_cache_binds_scope_and_content(tmp_path):
    cache = VerifiedSnapshotStore(tmp_path / "flow.sqlite", protector=_Protector())
    scope = _scope(project_id="one")
    other = _scope(project_id="two")
    binding = "a" * 64
    rows = [["one", "first\0末行"]]
    cache.write_flow_search(scope, binding, rows)
    assert cache.read_flow_search(scope, binding) == rows
    assert cache.read_flow_search(other, binding) is None
    assert cache.read_flow_search(scope, "b" * 64) is None
    with cache._connect() as conn:
        conn.execute("UPDATE flow_display_search SET binding=?", ("b" * 64,))
    assert cache.read_flow_search(scope, "b" * 64) is None
    with cache._connect() as conn:
        conn.execute("UPDATE flow_display_search SET payload=?", (b"broken",))
    assert cache.read_flow_search(scope, "b" * 64) is None
    cache.clear_scope(scope)
    with cache._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM flow_display_search").fetchone()[0] == 0


def test_late_display_writers_preserve_current_generation(tmp_path):
    _, cache, envelope = _cached_runtime(tmp_path)
    manifest = envelope.manifest
    scope = manifest.scope
    current = dict(revision=manifest.revision, content_hash=manifest.content_hash)
    old = dict(revision=manifest.revision, content_hash="older")
    groups = [[["group", [0], ["3", "3", 1, ""]]], []]
    for writer, reader, payload in (
        (cache.write_flow_search, cache.read_flow_search, [["row", "text"]]),
        (cache.write_flow_layout, cache.read_flow_layout, groups),
    ):
        writer(scope, "current", payload, **current)
        writer(scope, "stale", payload, **old)
        assert reader(scope, "current") == payload
        assert reader(scope, "stale") is None

    fields = [("head", ["structure"]), ("style", ["styles"]), ("cell/n", [[], [0]])]
    cache.write_flow_display_columns(scope, "current", fields, **current)
    read, _ = cache.read_flow_display_columns(scope, "current")
    assert read("cell/n") == [[], [0]]
    cache.write_flow_display_columns(scope, "stale", fields, **old)
    assert cache.read_flow_display_columns(scope, "stale") is None
    with cache._connect() as conn:
        conn.execute("UPDATE flow_display_columns SET payload=? WHERE field=?", (b"damage", "cell/n"))
    assert cache.read_flow_display_columns(scope, "current") is None
    cache.write_flow_display_columns(scope, "current", fields, **current)
    read, _ = cache.read_flow_display_columns(scope, "current")
    assert read("cell/n") == [[], [0]]


def test_viewport_column_reads_verify_actual_bytes_and_preserve_newer_generation(tmp_path):
    from types import SimpleNamespace

    from costflow.services.flow_ready_grid import FlowReadyGrid, ReadyGridRow, columns_for_storage
    from costflow.views.grid_columns import FlowGridRow

    _, cache, envelope = _cached_runtime(tmp_path)
    scope = envelope.manifest.scope
    authority = {"revision": envelope.manifest.revision, "content_hash": envelope.manifest.content_hash}
    facts = FlowGridRow(row_id="r", record_id=1, level=0, cells={"remark": "first"})
    fields = dict(columns_for_storage([facts], [SimpleNamespace(key="remark")], None))
    cache.write_flow_display_columns(scope, "one", fields.items(), **authority)
    old, names = cache.read_flow_display_columns(scope, "one", first_viewport=True)
    loaded = []

    def fact(position):
        loaded.append(position)
        return facts, {}

    ready = FlowReadyGrid(old, names, ["r"], None, fact)
    row = ReadyGridRow(ready, 0)
    fields["cell/remark"] = [["second"], [2]]
    cache.write_flow_display_columns(scope, "two", fields.items(), **authority)
    assert row.cells["remark"] == "first" and loaded == [0]
    row.cells["remark"] = "private"
    assert facts.cells["remark"] == "first"
    current, _ = cache.read_flow_display_columns(scope, "two", first_viewport=True)
    assert current("cell/remark") == [["second"], [2]]
    with cache._connect() as conn:
        conn.execute("UPDATE flow_display_columns SET payload=? WHERE field='cell/remark'", (b"broken",))
    assert current("cell/remark") is None
    assert cache.read_flow_display_columns(scope, "two", first_viewport=True) is None
    cache.write_flow_display_columns(scope, "two", fields.items(), **authority)
    rebuilt, _ = cache.read_flow_display_columns(scope, "two", first_viewport=True)
    assert rebuilt("cell/remark") == [["second"], [2]]


def test_style_upgrade_changes_only_its_pinned_generation(tmp_path):
    _, cache, envelope = _cached_runtime(tmp_path)
    scope = envelope.manifest.scope
    authority = {"revision": envelope.manifest.revision, "content_hash": envelope.manifest.content_hash}
    old_styles = [[[["semantic_edit_values", "dict", [["note", "str", s]]]] for s in ("a", "b")], [0, 1]]
    compact = [[[["semantic_edit_values", "source", []]]], [0, 0]]
    fields = [("head", []), ("style", old_styles), ("cell/note", [["visible"], [2, 2]])]
    cache.write_flow_display_columns(scope, "one", fields, **authority)
    stale, _ = cache.read_flow_display_columns(scope, "one")
    cache.write_flow_display_columns(scope, "two", fields, **authority)
    assert stale("style") == compact
    key = cloud_runtime._scope_key(scope)

    def blobs():
        with cache._connect() as conn:
            return dict(conn.execute("SELECT field,payload FROM flow_display_columns WHERE scope_key=?", (key,)))

    old = blobs()
    assert cache._decode_payload(old["style"])[1] == old_styles
    current, _ = cache.read_flow_display_columns(scope, "two")
    assert current("style") == compact
    updated = blobs()
    assert {name for name in old if old[name] != updated[name]} == {"", "style"}
    again, _ = cache.read_flow_display_columns(scope, "two")
    assert again("style") == compact and again("cell/note") == [["visible"], [2, 2]]
    assert blobs() == updated


@pytest.mark.parametrize("root", [False, True])
def test_ready_facts_support_verified_delta_and_reject_altered_bytes(tmp_path, root):
    import json

    from costflow.services.flow_column_values import flow_json_default
    from costflow.services.flow_row_store import _FlowFactReference

    runtime, cache, envelope = _cached_runtime(tmp_path, root=root)
    scope = envelope.manifest.scope
    original = envelope.payload["rows"]
    # Populate the optional physical representations using normal verified reads.
    assert cache.load_current(scope) is not None
    assert cache.load_current(scope) is not None
    cache.write_flow_layout(scope, "prepared-layout", [[], []],
                            revision=envelope.manifest.revision, content_hash=envelope.manifest.content_hash)
    first = runtime.load_validated_view_snapshot(scope, last_known=True)
    reopened = HttpCloudRuntime(runtime._adapter, cache=VerifiedSnapshotStore(cache.path, protector=_Protector()),
                                authorized_project_ids=(scope.project_id,))
    rows = reopened.load_validated_view_snapshot(scope, last_known=True).rows

    # Normal iteration, list operations and JSON must only expose business rows,
    # even if most of the authenticated row handles have never been accessed.
    if not root:
        assert type(list.__getitem__(rows, -1)) is str
    assert rows[-1] is rows[-1]
    assert rows[:1] == original[:1] and list(reversed(rows)) == original[::-1]
    assert rows == original and original == rows
    assert rows.index(original[-1]) == len(rows) - 1 and rows.count(original[-1]) == 1
    assert original[-1] in rows and rows.copy() == original
    assert rows + [] == [] + rows == rows * 1 == 1 * rows == original
    assert json.dumps(rows, default=flow_json_default, sort_keys=True) == json.dumps(
        original, default=flow_json_default, sort_keys=True)
    assert isinstance(rows[0], _FlowFactReference) and rows.identity_order == first.rows.identity_order
    updates = dict(original[0], row_revision="row-r2")
    target = original.bucket_index.changed(context=original.context, upserts=[updates])
    changed = {i: digest for i, digest in enumerate(target.bucket_hashes)
               if digest != original.bucket_index.bucket_hashes[i]}
    assert len(changed) == 1
    next_rows = rows.prepare_delta(base_root=rows.bucket_index.root, target_root=target.root,
                                   target_context=rows.context, changed_bucket_hashes=changed, upserts=[updates])
    assert next_rows[0]["row_revision"] == updates["row_revision"]
    assert next_rows[1] is rows[1] and rows[0]["row_revision"] == original[0]["row_revision"]
    with cache._connect() as db:
        from costflow.services.flow_bucket_hash import bucket_id

        db.execute("UPDATE flow_prepared_blocks SET payload=? WHERE bucket_id=?",
                   (b"damaged", bucket_id(original.identity_order[0])))
    recovered = reopened.load_validated_view_snapshot(scope, last_known=True)
    assert recovered.rows == original


def test_checked_fact_directory_recovers_actual_page_and_keeps_older_generation(tmp_path):
    from costflow.services.flow_bucket_hash import bucket_id

    runtime, cache, envelope = _cached_runtime(tmp_path, row_count=1792)
    scope = envelope.manifest.scope
    key = cloud_runtime._scope_key(scope)
    assert cache.load_current(scope) and cache.load_current(scope)
    cache.write_flow_layout(scope, "prepared", [[], []],
                            revision=envelope.manifest.revision, content_hash=envelope.manifest.content_hash)
    assert runtime.load_validated_view_snapshot(scope, last_known=True) is not None
    def reopen():
        return HttpCloudRuntime(runtime._adapter, cache=VerifiedSnapshotStore(cache.path, protector=_Protector()),
                                authorized_project_ids=(scope.project_id,))

    pinned = reopen().load_validated_view_snapshot(scope, last_known=True).rows
    expected = envelope.payload["rows"][0]
    number = bucket_id(expected["row_key"])
    with cache._connect() as db:
        receipt, = db.execute("SELECT payload FROM flow_checked_page_directory WHERE scope_key=?", (key,)).fetchone()
        db.execute("UPDATE flow_prepared_blocks SET payload=X'00' WHERE scope_key=? AND bucket_id=?", (key, number))
        assert db.execute("SELECT payload FROM flow_checked_page_directory WHERE scope_key=?", (key,)).fetchone() is None
        # Inject a stale but authentic directory to exercise content verification on access.
        db.execute("INSERT INTO flow_checked_page_directory VALUES(?,?)", (key, receipt))
    rows = reopen().load_validated_view_snapshot(scope, last_known=True).rows
    assert rows.row(expected["row_key"]) == expected
    assert pinned.row(expected["row_key"]) == expected
    with cache._connect() as db:
        db.execute("UPDATE verified_flow_blocks SET payload=X'00' WHERE scope_key=? AND bucket_id=?", (key, number))
        assert db.execute("SELECT payload FROM flow_checked_page_directory WHERE scope_key=?", (key,)).fetchone() is None


@pytest.mark.parametrize("alter", [None, "changed", "unchanged"])
def test_disk_delta_reopens_only_the_changed_fact_bucket(tmp_path, monkeypatch, alter):
    from costflow.services import flow_block_cache
    from costflow.services.flow_bucket_hash import FlowBucketIndex
    from costflow.services.flow_row_store import _FlowFactReference

    runtime, cache, base = _cached_runtime(tmp_path, root=True)
    scope = base.manifest.scope
    for _ in range(2):
        assert cache.load_current(scope) is not None
    cache.write_flow_layout(scope, "previous-layout", [[], []],
                            revision=base.manifest.revision, content_hash=base.manifest.content_hash)
    before = runtime.load_validated_view_snapshot(scope, last_known=True).rows
    upsert = dict(base.payload["rows"][0], row_revision="updated-row")
    expected = before.bucket_index.changed(context=before.context, upserts=[upsert])
    changed = {n: value for n, value in enumerate(expected.bucket_hashes)
               if before.bucket_index.bucket_hashes[n] != value}
    after = before.prepare_delta(base_root=before.bucket_index.root, target_context=before.context,
                                 target_root=expected.root, changed_bucket_hashes=changed, upserts=[upsert])
    target = SnapshotEnvelope(replace(base.manifest, content_hash=expected.root,
                                      event_sequence=base.manifest.event_sequence + 1), dict(base.payload, rows=after))
    cache.commit_flow_candidate(target, base=base)
    if alter is not None:
        from costflow.services.flow_bucket_hash import bucket_id

        number = next(iter(changed)) if alter == "changed" else next(
            bucket_id(key) for key in before.identity_order if bucket_id(key) not in changed)
        with cache._connect() as conn:
            key = cloud_runtime._scope_key(scope)
            blob = conn.execute("SELECT payload FROM verified_flow_blocks WHERE scope_key=? AND bucket_id=?",
                                (key, number)).fetchone()[0]
            block = cache._decode_payload(blob)
            block["rows"][0]["row_revision"] = "unexpected"
            bad = cache._protector.protect(cloud_runtime._compressed_snapshot_payload(block))
            conn.execute("UPDATE verified_flow_blocks SET payload=? WHERE scope_key=? AND bucket_id=?",
                         (bad, key, number))
        assert cache._load_current(scope, consume_fresh=lambda *_: None) is None
        return
    hashed = []
    original = FlowBucketIndex.__init__

    def record(index, context, rows, **kwargs):
        rows = list(rows)
        hashed.extend(row["row_key"] for row in rows)
        return original(index, context, rows, **kwargs)

    monkeypatch.setattr(FlowBucketIndex, "__init__", record)
    monkeypatch.setattr(flow_block_cache, "_read", lambda *a, **kw: pytest.fail("decoded unchanged fact buckets"))
    for attempt in range(2):
        fresh = VerifiedSnapshotStore(cache.path, protector=_Protector())
        restored = fresh._load_current(scope, consume_fresh=lambda *_: None).payload["rows"]
        assert isinstance(restored[0], _FlowFactReference)
        assert restored.bucket_index.root == expected.root and restored.row(upsert["row_key"]) == upsert
        assert restored[1] == before[1]
        assert set(hashed) == (set(expected.row_hashes(next(iter(changed)))) if attempt == 0 else set())
        hashed.clear()


def test_display_search_draft_and_raw_changes_invalidate_privately():
    from copy import deepcopy

    from costflow.services.flow_column_values import (
        FlowCellOverlay,
        FlowDisplayCache,
        FlowDisplayCells,
        pack_flow_values,
    )

    values = FlowCellOverlay(pack_flow_values({"remark": "old"}, {}))
    cells = FlowDisplayCells(values, {"remark": "old"}, FlowDisplayCache(lambda k, v, s: v))
    keys = ("remark",)
    cells.bind_search(keys, "old")
    assert cells.get("remark") == "old"
    draft = deepcopy(cells)
    draft["remark"] = "new"
    assert draft.search_text(keys) is None and draft.get("remark") == "new"
    assert cells.search_text(keys) == "old"
    values["remark"] = "confirmed"
    assert cells.search_text(keys) is None and cells.get("remark") == "confirmed"
    assert cells.search_text(("hidden",)) is None


@pytest.mark.parametrize("change", ["unchanged", "broken_proof", "changed_fact"])
def test_block_proof_requires_actual_protected_bytes_and_matches_delta_index(tmp_path, monkeypatch, change):
    from costflow.services.flow_bucket_hash import FlowBucketIndex

    _, store, original = _cached_runtime(tmp_path)
    scope = original.manifest.scope
    first = store.load_current(scope).payload["rows"]
    # The first prepared read authenticates the new physical encoding.
    assert store.load_current(scope) is not None
    reopened = VerifiedSnapshotStore(store.path, protector=_Protector())
    with reopened._connect() as conn:
        if change == "broken_proof":
            conn.execute("UPDATE verified_flow_block_checks SET payload=?", (b"invalid",))
        elif change == "changed_fact":
            for number, protected in conn.execute("SELECT bucket_id,payload FROM verified_flow_blocks"):
                block = reopened._decode_payload(protected)
                if block["rows"]:
                    block["rows"][0]["values"]["flow_amount"] = "different"
                    conn.execute("UPDATE verified_flow_blocks SET payload=? WHERE bucket_id=?",
                                 (reopened._protector.protect(cloud_runtime._compressed_snapshot_payload(block)), number))
                    break
            else:
                pytest.fail("expected a nonempty FLOW block")
    original_init = FlowBucketIndex.__init__
    calls = []
    def counted(self, *args, **kwargs):
        calls.append(1)
        original_init(self, *args, **kwargs)
    monkeypatch.setattr(FlowBucketIndex, "__init__", counted)
    result = reopened.load_current(scope)
    assert len(calls) == int(change != "unchanged")
    if change == "changed_fact":
        assert result is None
        return
    restored = result.payload["rows"]
    assert restored.identity_order == first.identity_order
    assert all(restored.bucket_index.row_hashes(i) == first.bucket_index.row_hashes(i) for i in range(256))
    dropped = [first.identity_order[0]]
    assert (restored.bucket_index.changed(context=restored.context, deletes=dropped).manifest()
            == first.bucket_index.changed(context=first.context, deletes=dropped).manifest())



@pytest.mark.parametrize("damage", [False, True])
def test_complete_checksum_requires_matching_protected_proof(tmp_path, monkeypatch, damage):
    runtime, cache, envelope = _cached_runtime(tmp_path)
    scope = envelope.manifest.scope
    initial = runtime.load_validated_view_snapshot(scope, last_known=True)
    with cache._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM flow_validated_views").fetchone()[0] == 1
        if damage:
            conn.execute("UPDATE flow_validated_views SET payload=?", (b"damaged",))
    reopened = HttpCloudRuntime(runtime._adapter, cache=VerifiedSnapshotStore(cache.path, protector=_Protector()),
                                authorized_project_ids=(scope.project_id,))
    calls = []
    original = cloud_view_authority.canonical_flow_content_hash

    def calculate(rows):
        calls.append(1)
        return original(rows)

    monkeypatch.setattr(cloud_view_authority, "canonical_flow_content_hash", calculate)
    restored = reopened.load_validated_view_snapshot(scope, last_known=True)
    assert restored.rows.identity_order == initial.rows.identity_order
    assert len(calls) == int(damage)

def test_restored_flow_validation_refreshes_after_grants_change(tmp_path, monkeypatch):
    runtime, cache, envelope = _cached_runtime(tmp_path)
    scope = envelope.manifest.scope
    first = runtime.load_validated_view_snapshot(scope, last_known=True)
    calls = []
    original = cloud_view_authority.canonical_flow_content_hash

    def count(rows):
        calls.append(1)
        return original(rows)

    monkeypatch.setattr(cloud_view_authority, "canonical_flow_content_hash", count)
    expanded = HttpCloudRuntime(runtime._adapter, cache=cache, authorized_project_ids=(scope.project_id, "extra"))
    second = expanded.load_validated_view_snapshot(scope, last_known=True)
    assert second == first and len(calls) == 1
    expanded._authorized_project_ids = ("different",)
    with pytest.raises(SnapshotVerificationError):
        expanded.load_validated_view_snapshot(scope, last_known=True)

def test_prepared_block_shares_immutable_field_layouts_and_preserves_nested_values():
    import json

    from costflow.services import flow_prepared_block
    from costflow.services.flow_column_values import pack_flow_values
    from costflow.services.flow_row_store import FlowEditBindings, freeze_flow_value

    layouts = {}
    rows = [freeze_flow_value({
        "row_key": str(i),
        "editable_fields": ["remark"],
        "field_revisions": {"remark": 1},
        "values": pack_flow_values({"remark": "text", "mixed": mixed}, layouts),
        "field_mutations": FlowEditBindings(),
    }) for i, mixed in enumerate((["nested"], {"amount": 1}, -0.0, True, None))]
    packed = flow_prepared_block.pack(rows)
    restored = list(flow_prepared_block.unpack(json.loads(json.dumps(packed)), {}))
    assert restored == rows
    assert restored[0]["editable_fields"] is restored[1]["editable_fields"]
    assert restored[0]["field_revisions"] is restored[1]["field_revisions"]
    with pytest.raises(TypeError):
        restored[0]["values"]["mixed"].append("edit")
    with pytest.raises(TypeError):
        restored[1]["field_revisions"]["remark"] = 2


def test_bound_contract_columns_keep_field_order_and_isolate_mutable_values():
    from costflow.services.flow_column_values import (
        FlowCellOverlay,
        freeze_bound_columns,
        pack_flow_values,
    )

    source = pack_flow_values({"unchanged": 7, "override": "old"}, {})
    extra = [{"id": "one"}]
    overlay = FlowCellOverlay(source, {"override": "new", "contracts": extra})
    plans = {}
    fact = freeze_bound_columns(overlay, plans)
    second = freeze_bound_columns(FlowCellOverlay(source, {"override": "other", "contracts": []}), plans)
    assert second.layout is fact.layout
    assert list(fact) == ["unchanged", "override", "contracts"]
    assert fact["override"] == "new" and second["override"] == "other"
    assert source["override"] == "old"
    extra[0]["id"] = "changed"
    assert fact["contracts"] == [{"id": "one"}]
    with pytest.raises(TypeError):
        fact["contracts"][0]["id"] = "write"
    del overlay["unchanged"]
    assert list(freeze_bound_columns(overlay, plans)) == ["override", "contracts"]


def test_deferred_head_rejects_changed_column_and_uses_pinned_original(tmp_path):
    import hashlib
    import random

    from costflow.services.cloud_runtime import _scope_key
    from costflow.services.flow_ready_grid import HEAD

    _, cache, envelope = _cached_runtime(tmp_path)
    manifest = envelope.manifest
    scope = manifest.scope
    head = [None] * (len(HEAD) + 2)
    column = HEAD.index("source_row_id")
    source = [random.Random(i).randbytes(400).hex() for i in range(1400)]
    head[column] = source

    def publish(binding, values):
        fields = [("head", values), ("style", [])]
        cache.write_flow_display_columns(scope, binding, fields, revision=manifest.revision,
                                         content_hash=manifest.content_hash)

    def read(binding):
        return cache.read_flow_display_columns(scope, binding, first_viewport=True)[0]("head")

    publish("old", head)
    assert read("old") == head
    first = read("old")[column]
    assert first.values is None and first.at(1399) == source[-1]
    late = read("old")[column]
    with cache._connect() as conn:
        key = _scope_key(scope)
        conn.execute("UPDATE flow_display_head_parts SET payload=? WHERE scope_key=? AND part='source_row_id'",
                     (hashlib.sha256(b"damaged").digest(), key))
    assert late.at(123) == source[123]
    pinned = read("old")[column]
    updated = head.copy()
    updated[column] = list(reversed(source))
    publish("new", updated)
    assert read("new") == updated
    assert read("new")[column].at(0) == source[-1]
    assert pinned.at(0) == source[0]
    cache.clear_scope(scope)
    with cache._connect() as conn:
        assert conn.execute("SELECT count(*) FROM flow_display_head_parts WHERE scope_key=?", (key,)).fetchone()[0] == 0


def test_compressed_query_verifies_actual_bytes_and_rejects_stale_writes(tmp_path):
    import base64
    import random

    pytest.importorskip("compression.zstd")
    _, cache, envelope = _cached_runtime(tmp_path)
    manifest = envelope.manifest
    scope = manifest.scope
    current = dict(revision=manifest.revision, content_hash=manifest.content_hash)
    text = base64.b64encode(random.Random(37).randbytes(300000))

    def publish(key, value):
        fields = [("head", []), ("style", []), ("search", value)]
        cache.write_flow_display_columns(scope, key, fields, **current)
        return cache.read_flow_display_columns(scope, key)[0]

    older = publish("before", text)
    assert older("search") == text
    with cache._connect() as db:
        original = db.execute("SELECT payload FROM flow_display_fast_search").fetchone()[0]
        db.execute("UPDATE flow_display_fast_search SET payload=?", (original[:-1],))
    assert older("search") == text
    newer = publish("after", text[::-1])
    assert newer("search") == text[::-1]
    with cache._connect() as db:
        head = tuple(db.execute("SELECT source_digest,payload FROM flow_display_fast_search").fetchone())
    assert older("search") == text
    with cache._connect() as db:
        assert tuple(db.execute("SELECT source_digest,payload FROM flow_display_fast_search").fetchone()) == head


    # A normal open can use its separately authenticated complete query frame.
    fast = cache.read_flow_display_columns(scope, "after", first_viewport=True)[0]
    with cache._connect() as db:
        db.execute("UPDATE flow_display_columns SET payload=X'00' WHERE field='search'")
    assert fast("search") == text[::-1]
    with cache._connect() as db:
        db.execute("UPDATE flow_display_fast_search SET payload=X'00'")
    with pytest.raises(ValueError, match="recovery column changed"):
        fast("search")


def test_query_frame_binds_scope_source_and_ciphertext():
    from costflow.services.flow_cache_frame import open_frame, protect_frame

    protector = _Protector()
    value = b"compressed query column"
    first = protect_frame(value, b"scope-A/source-1", protector)
    second = protect_frame(value, b"scope-A/source-1", protector)
    assert first != second
    assert open_frame(first, b"scope-A/source-1", protector) == value
    for binding in (b"scope-B/source-1", b"scope-A/source-2"):
        with pytest.raises(ValueError, match="authentication failed"):
            open_frame(first, binding, protector)
    for position in (-1, -20):
        altered = bytearray(first)
        altered[position] ^= 1
        with pytest.raises(ValueError):
            open_frame(bytes(altered), b"scope-A/source-1", protector)


def test_startup_frames_bind_actual_source_and_recover_exact_json(tmp_path):
    import hashlib
    import json

    pytest.importorskip("compression.zstd")
    _, cache, envelope = _cached_runtime(tmp_path)
    scope = cloud_runtime._scope_key(envelope.manifest.scope)
    value = {"padding": "v" * 270000, "huge": 2**87, "negative_zero": -0.0, "nested": [1, True, None]}
    source = cache._protector.protect(json.dumps(value).encode())
    digest = hashlib.sha256(source).hexdigest()
    with cache._connect() as conn:
        conn.execute("UPDATE verified_snapshots SET payload=? WHERE scope_key=?", (source, scope))
        cache._flow_startup_frames.prepare(cache, conn, scope, source, digest)
    frames = VerifiedSnapshotStore(cache.path, protector=_Protector())
    assert json.dumps(frames._flow_startup_frames.read(frames, source)) == json.dumps(value)
    restored = frames._decode_payload(source)
    restored["nested"].append("private")
    assert frames._decode_payload(source) == value
    with frames._connect() as conn:
        conn.execute("UPDATE flow_startup_frames SET payload=X'00' WHERE scope_key=?", (scope,))
    assert frames._flow_startup_frames.read(frames, source) is None
    assert frames._decode_payload(source) == value
    with frames._connect() as conn:
        frames._flow_startup_frames.prepare(frames, conn, scope, source, digest)
    assert frames._flow_startup_frames.read(frames, source) == value
    changed = source.replace(b"vvvv", b"VVVV", 1)
    assert changed != source and len(changed) == len(source)
    assert frames._flow_startup_frames.read(frames, changed) is None


def test_flow_metadata_catalog_opens_on_access_and_recovers_from_damaged_part(tmp_path):
    import hashlib
    import json

    pytest.importorskip("compression.zstd")
    from costflow.services.flow_prepared_metadata import read_head

    _, cache, _ = _cached_runtime(tmp_path)
    catalog = {"field": {"options": [{"label": "A", "value": 2**75}, {"label": "B", "value": None}]}}
    source = {"metadata": {"padding": "x" * 270000, "candidate_sources": catalog}}
    blob = json.dumps(source).encode()
    digest = hashlib.sha256(blob).hexdigest()
    reads = []

    def decode(value):
        reads.append(1)
        return json.loads(value)

    with cache._connect() as db:
        def read():
            return read_head(db, "scope", blob, digest, decode, cache._protector)["metadata"]["candidate_sources"]

        assert read() == catalog
        saved = read()
        assert tuple(saved) == ("field",) and saved._load is not None and len(reads) == 1
        assert saved["field"]["options"][0]["value"] == 2**75
        assert len(reads) == 1 and saved._load is None
        with pytest.raises(TypeError):
            saved["field"]["options"].append(None)
        (ciphertext,) = db.execute("SELECT payload FROM flow_prepared_metadata WHERE scope_key='scope'").fetchone()
        packet = cache._protector.unprotect(ciphertext)
        changed = cache._protector.protect(packet[:-1] + bytes([packet[-1] ^ 1]))
        db.execute("UPDATE flow_prepared_metadata SET payload=? WHERE scope_key='scope'", (changed,))
        recovered = read()
        assert len(reads) == 1 and recovered.copy() == catalog and len(reads) == 2

        # A readable catalog with a different key directory must also recover.
        from compression import zstd

        from costflow.services.flow_prepared_metadata import _pack

        prefix = b"CostFlow FLOW metadata v3\0scope\0" + bytes.fromhex(digest)
        start = len(prefix) + 4
        size = int.from_bytes(packet[len(prefix):start], "big")
        primary = json.loads(zstd.decompress(packet[start:start + size]))
        wrong = zstd.compress(json.dumps(_pack({"other": {}})).encode())
        primary[3][1] = hashlib.sha256(wrong).hexdigest()
        encoded = zstd.compress(json.dumps(primary).encode())
        changed = cache._protector.protect(prefix + len(encoded).to_bytes(4, "big") + encoded + wrong)
        db.execute("UPDATE flow_prepared_metadata SET payload=? WHERE scope_key='scope'", (changed,))
        assert read().copy() == catalog and len(reads) == 3


def test_flow_metadata_reads_budget_diagnostics_from_its_original_generation(tmp_path):
    import hashlib
    import json

    pytest.importorskip("compression.zstd")
    from costflow.services.flow_prepared_metadata import read_head

    _, cache, _ = _cached_runtime(tmp_path)
    reads = []

    def decode(blob):
        reads.append(hashlib.sha256(blob).digest())
        return json.loads(blob)

    def source(value):
        contract = {"budget_diagnostics": {"p": {"note": value, "items": [1, True]}}}
        return json.dumps({"metadata": {"presentation": {"metadata": {"financial_contract": contract}}}}).encode()

    original, newer = source("a" * 270000), source("changed" * 50000)
    with cache._connect() as db:
        def read(blob):
            return read_head(db, "scope", blob, hashlib.sha256(blob).hexdigest(), decode, cache._protector)

        read(original)
        pinned = read(original)["metadata"]["presentation"]["metadata"]["financial_contract"]["budget_diagnostics"]
        assert tuple(pinned) == ("p",) and len(reads) == 1
        read(newer)
        assert len(reads) == 2
        assert {**pinned}["p"]["note"] == "a" * 270000 and len(reads) == 3
        assert json.loads(json.dumps(pinned))["p"]["items"] == [1, True]
        assert len(reads) == 3
        with pytest.raises(TypeError):
            pinned["p"]["items"].append(3)


def test_prepared_metadata_checks_source_bytes_and_restores_typed_immutable_values(tmp_path):
    import hashlib
    import json

    pytest.importorskip("compression.zstd")
    from costflow.services.flow_prepared_metadata import read_head

    _, cache, _ = _cached_runtime(tmp_path)
    shared = {"amount": -0.0, "limit": 2**82, "stages": [True, 1, 1.0, None, "中文"]}
    source = {"metadata": {"a": shared, "b": shared, "text": "x" * 270000}, "order": [1, 2]}
    original = json.dumps(source, ensure_ascii=False).encode()
    new = original.replace(b'"limit"', b'"limit2"')
    reads = []

    def decode(blob):
        reads.append(1)
        return json.loads(blob)

    with cache._connect() as db:
        def read(blob, scope):
            return read_head(db, scope, blob, hashlib.sha256(blob).hexdigest(), decode, cache._protector)

        assert read(original, "test") == source
        restored = read(original, "test")
        assert len(reads) == 1
        assert json.dumps(restored["metadata"]) == json.dumps(source["metadata"])
        assert restored["metadata"]["a"] is restored["metadata"]["b"]
        with pytest.raises(TypeError):
            restored["metadata"]["a"]["stages"].append(0)
        assert read(new, "test")["metadata"]["a"]["limit2"] == 2**82
        assert len(reads) == 2
        record = db.execute("SELECT payload FROM flow_prepared_metadata WHERE scope_key='test'").fetchone()[0]
        db.execute("UPDATE flow_prepared_metadata SET payload=?", (record[:5],))
        assert read(new, "test") == json.loads(new)
        assert len(reads) == 3
        digest = hashlib.sha256(new).hexdigest()
        db.execute("INSERT INTO flow_prepared_metadata VALUES(?,?,?)", ("different", digest, record))
        assert read(new, "different") == json.loads(new)
        assert len(reads) == 4
