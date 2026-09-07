"""Multiple project views share one verified fact generation on disk and network."""

from copy import deepcopy
from dataclasses import replace

import pytest

from business_api.runtime_snapshots import normalize_runtime_snapshot
from costflow.services.cloud_runtime import (
    CloudScope,
    HttpCloudRuntime,
    SessionReady,
    SnapshotEnvelope,
    SnapshotManifest,
    SnapshotVerificationError,
    VerifiedSnapshotStore,
    canonical_preferences_hash,
    canonical_snapshot_content_hash,
)
from costflow.services.cloud_view_authority import SnapshotValidationError, validate_view_snapshot
from costflow.services.project_fact_views import build_project_view_native
from costflow.services.project_facts import project_facts_content_hash
from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
from tests.test_cloud_runtime import _Protector
from tests.test_project_fact_views import _args, _fixture


def _bundle():
    _, bundle = _fixture()
    for view in ("cost_code", "fee_category", "supplier", "cost_summary_detail"):
        native = build_project_view_native(bundle, view, **_args(bundle))
        expected = normalize_runtime_snapshot(view, native)
        fields = ("entity_type", "entity_id", "row_revision", "field_revisions", "editable_fields", "field_mutations", "row_actions")
        bundle["authority"][view] = {
            row["row_key"]: {**{key: row[key] for key in fields}, "binding_values": {
                key: value for key, value in row["values"].items() if key.startswith("_contract_")}}
            for row in expected["rows"]
        }
    return bundle


class _FactsAdapter:
    supports_project_facts = True

    def __init__(self, bundle):
        self.bundle = bundle
        self.manifest_calls = 0
        self.snapshot_calls = 0
        self.offline = False
        self.user_id = "user-1"
        self.preferences = {}
        self.sequence = 1

    def ensure_session_ready(self):
        return SessionReady(self.user_id, "session", True)

    def fetch_snapshot_manifest(self, scope):
        assert scope.view_key == "project_facts", "view display must not be fetched or cached separately"
        self.manifest_calls += 1
        if self.offline:
            raise ConnectionError("offline")
        return SnapshotManifest(scope=scope, revision=self.bundle["revision"],
                                content_hash=project_facts_content_hash(self.bundle), event_sequence=self.sequence,
                                total_count=len(self.bundle["leaves"]), state="ready",
                                presentation_contract_version=PRESENTATION_CONTRACT_VERSION, preferences=self.preferences)

    def fetch_snapshot(self, manifest):
        self.snapshot_calls += 1
        return SnapshotEnvelope(manifest, deepcopy(self.bundle))


def _runtime(tmp_path):
    adapter = _FactsAdapter(_bundle())
    cache = VerifiedSnapshotStore(tmp_path / "facts.sqlite", protector=_Protector())
    runtime = HttpCloudRuntime(adapter, cache=cache, authorized_project_ids=("project-1",))
    scope = CloudScope("user-1", "local", "project-1", "cost_code")
    return runtime, adapter, cache, scope


def test_two_views_download_and_persist_one_facts_generation(tmp_path, qapp):
    runtime, adapter, cache, scope = _runtime(tmp_path)
    first = runtime.load_authoritative_snapshot(scope)
    second_scope = replace(scope, view_key="supplier")
    second = runtime.load_authoritative_snapshot(second_scope)
    assert adapter.snapshot_calls == adapter.manifest_calls == 1
    assert first.source_manifest == second.source_manifest
    assert first.source_manifest.scope.view_key == "project_facts"
    assert first.manifest.content_hash != first.source_manifest.content_hash
    assert validate_view_snapshot(first, expected_scope=scope).state == "ready"
    assert validate_view_snapshot(second, expected_scope=second_scope).state == "ready"
    with cache._connect() as conn:
        assert conn.execute("select count(*) from verified_snapshots").fetchone()[0] == 1
    assert cache.load_current(scope) is None


def test_offline_other_view_uses_old_facts_without_marking_them_current(tmp_path, qapp):
    runtime, adapter, cache, scope = _runtime(tmp_path)
    first = runtime.load_authoritative_snapshot(scope)
    adapter.offline = True
    runtime.invalidate_snapshot(scope)
    other = replace(scope, view_key="cost_summary_detail")
    with pytest.raises(ConnectionError):
        runtime.load_authoritative_snapshot(other)
    old = runtime.load_last_known_snapshot(other)
    assert old.source_manifest == first.source_manifest
    assert old.payload["state"] == "ready"
    assert runtime.peek_verified_snapshot(other) is None
    adapter.user_id = "other-user"
    with pytest.raises(SnapshotVerificationError, match="account identity"):
        runtime.load_last_known_snapshot(other)


def test_modified_local_view_cannot_rebind_a_different_source_hash(tmp_path, qapp):
    runtime, adapter, cache, scope = _runtime(tmp_path)
    current = runtime.load_authoritative_snapshot(scope)
    payload = deepcopy(current.payload)
    payload["source_authority"]["content_hash"] = "f" * 64
    forged = replace(current, payload=payload, manifest=replace(current.manifest,
                     content_hash=canonical_snapshot_content_hash(payload)))
    with pytest.raises(SnapshotValidationError, match="source"):
        validate_view_snapshot(forged, expected_scope=scope)


def test_new_personal_preferences_reuse_disk_facts_and_verify_independently(tmp_path, qapp):
    runtime, adapter, cache, scope = _runtime(tmp_path)
    first = runtime.load_authoritative_snapshot(scope)
    pref = {"view_key": "cost_code", "revision": 2, "preferences": {"hidden_keys": ["remark"]}}
    pref["content_hash"] = canonical_preferences_hash(pref)
    adapter.preferences = {"cost_code": pref}
    adapter.sequence = 2
    # A new process validates the new manifest against the existing disk facts.
    restarted = HttpCloudRuntime(adapter, cache=cache, authorized_project_ids=("project-1",))
    updated = restarted.load_authoritative_snapshot(scope)
    assert updated.source_manifest.content_hash == first.source_manifest.content_hash
    assert updated.source_manifest.event_sequence == 2
    assert updated.payload["preferences"]["preferences"] == pref["preferences"]
    assert adapter.snapshot_calls == 1
    adapter.preferences["cost_code"]["preferences"]["hidden_keys"] = ["payer"]
    restarted.invalidate_snapshot(scope)
    with pytest.raises(SnapshotVerificationError, match="preferences"):
        restarted.load_authoritative_snapshot(scope)
    old = restarted.load_last_known_snapshot(scope)
    assert old.payload["preferences"]["preferences"] == {"hidden_keys": ["remark"]}


def test_project_refresh_does_not_expire_other_project_authority(tmp_path):
    runtime, _, _, scope = _runtime(tmp_path)
    other = replace(scope, project_id="project-2")
    for selected in (scope, other):
        runtime._mark_scope_validated(selected, runtime._scope_versions(selected)[0])
    runtime.invalidate_snapshot(scope)
    assert runtime._scope_versions(scope)[0] != runtime._scope_versions(scope)[1]
    assert runtime._scope_versions(other)[0] == runtime._scope_versions(other)[1]
    runtime._mark_all_scopes_invalidated()
    assert runtime._scope_versions(other)[0] != runtime._scope_versions(other)[1]


def test_project_refresh_cancels_same_project_load_but_not_other_project(tmp_path):
    runtime, _, _, scope = _runtime(tmp_path)
    other = replace(scope, project_id="project-2")
    before = runtime._scope_versions(other)[0]
    runtime.invalidate_snapshot(scope)
    runtime._require_authority_epoch(before, other)
    with pytest.raises(SnapshotVerificationError, match="authority changed"):
        runtime._require_authority_epoch(before, scope)


@pytest.mark.parametrize("descriptor,invalidated", [
    ({"global": False, "project_ids": ["project-1"]}, {"project-1"}),
    ({"global": False, "project_ids": ["project-1", "project-2"]}, {"project-1", "project-2"}),
    ({"global": True, "project_ids": []}, {"project-1", "project-2", "project-3"}),
    ({"global": False, "project_ids": []}, {"project-1", "project-2", "project-3"}),
    (None, {"project-1", "project-2", "project-3"}),
])
def test_only_complete_server_edit_footprint_can_limit_invalidation(tmp_path, descriptor, invalidated):
    runtime, _, _, scope = _runtime(tmp_path)
    scopes = [replace(scope, project_id=p) for p in ("project-1", "project-2", "project-3")]
    for selected in scopes:
        runtime._mark_scope_validated(selected, runtime._scope_versions(selected)[0])
    runtime._invalidate_authoritative_dependencies({"invalidation": descriptor})
    for selected in scopes:
        current, validated = runtime._scope_versions(selected)
        assert (current != validated) is (selected.project_id in invalidated)


def test_concurrent_views_share_the_inflight_facts_download(tmp_path, qapp):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    runtime, adapter, _, scope = _runtime(tmp_path)
    original = adapter.fetch_snapshot
    entered = threading.Event()
    release = threading.Event()
    def delayed(manifest):
        entered.set()
        assert release.wait(5)
        return original(manifest)
    adapter.fetch_snapshot = delayed
    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(runtime.load_authoritative_snapshot, scope)
        assert entered.wait(5)
        two = pool.submit(runtime.load_authoritative_snapshot, replace(scope, view_key="supplier"))
        release.set()
        first, second = one.result(timeout=10), two.result(timeout=10)
    assert first.source_manifest == second.source_manifest
    assert adapter.manifest_calls == adapter.snapshot_calls == 1


def test_independent_clients_reassemble_same_generation_after_scoped_sse(tmp_path, qapp):
    import threading

    from costflow.services.cloud_runtime import ChangeEvent

    adapter = _FactsAdapter(_bundle())
    scope = CloudScope("user-1", "local", "project-1", "cost_code")
    clients = [HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / f"client-{index}.sqlite", protector=_Protector()),
                               authorized_project_ids=("project-1",)) for index in range(2)]
    previous = [runtime.load_authoritative_snapshot(scope) for runtime in clients]
    adapter.bundle["revision"] = "10"
    adapter.bundle["source_records"][0]["flow_details"] = "Updated by another user"
    adapter.sequence = 2
    def stream(selected_scope, *, stop_event, **kwargs):
        stop_event.set()
        yield ChangeEvent(sequence=2, scope=selected_scope, revision="10", content_hash="f" * 64,
                          event_type="mutation_committed", payload={"invalidation": {"global": False, "project_ids": ["project-1"]}})
    adapter.stream_scope_changes = stream
    updated = []
    for runtime in clients:
        event = list(runtime.subscribe_scope_changes(scope, last_event_id=1, stop_event=threading.Event()))
        assert len(event) == 1 and event[0].event_type == "mutation_committed"
        assert runtime.peek_verified_snapshot(scope) is None
        updated.append(runtime.load_authoritative_snapshot(scope))
    assert updated[0].source_manifest == updated[1].source_manifest
    assert updated[0].manifest.content_hash == updated[1].manifest.content_hash
    assert updated[0].source_manifest.content_hash != previous[0].source_manifest.content_hash
    assert any(row["values"].get("flow_details") == "Updated by another user" for row in updated[0].payload["rows"])


@pytest.mark.parametrize("method", ["observe_job", "cancel_job"])
@pytest.mark.parametrize("descriptor", [{"global": False, "project_ids": ["project-1"]}, None])
def test_job_terminal_uses_server_dependency_scope_or_safe_global_fallback(tmp_path, method, descriptor):
    from costflow.services.cloud_runtime import _job_from_payload

    runtime, adapter, _, scope = _runtime(tmp_path)
    other = replace(scope, project_id="project-2")
    for selected in (scope, other):
        runtime._mark_scope_validated(selected, runtime._scope_versions(selected)[0])
    status = _job_from_payload({"job_id": "job-1", "status": "succeeded", "progress": 1, "output_revision": "10",
                                       "invalidation": descriptor})
    setattr(adapter, method, lambda job_id: status)
    getattr(runtime, method)("job-1")
    assert runtime._scope_versions(scope)[0] != runtime._scope_versions(scope)[1]
    assert (runtime._scope_versions(other)[0] != runtime._scope_versions(other)[1]) is (descriptor is None)
