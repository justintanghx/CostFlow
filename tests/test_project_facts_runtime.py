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


def _bundle(*, canonical_financial_values=False):
    scope, bundle = _fixture()
    bundle["payment_facts"] = {"schema_version": "project_payment_facts.v1", "project_ids": ["project-1"],
        "events": [["project-1", "01-01-0010", "2026-09-08", 3.25]], "context": {
            "desc_by_code": {}, "project_names": {"project-1": "Project 1"},
            "amounts_by_project": {}, "amount_cost_code_keys_by_project": {},
            "combined_by_code": {}, "all_codes": [], "budget_total_by_project": {},
            "incurred_total_by_project": {}}}
    for view in ("cost_code", "fee_category", "supplier", "cost_summary_detail"):
        native = build_project_view_native(bundle, view, **_args(bundle))
        expected = normalize_runtime_snapshot(view, native)
        fields = ("entity_type", "entity_id", "row_revision", "field_revisions", "editable_fields", "field_mutations", "row_actions")
        bundle["authority"][view] = {
            row["row_key"]: {**{key: row[key] for key in fields}, "binding_values": {
                key: value for key, value in row["values"].items() if key.startswith("_contract_")}}
            for row in expected["rows"]
        }
    if canonical_financial_values:
        from costflow.services.project_facts import pack_project_facts

        bundle = pack_project_facts(scope, org_id=bundle["org_id"], project_id=bundle["project_id"],
            revision=int(bundle["revision"]), canonical_financial_values=True,
            **{key: bundle[key] for key in ("component_revisions", "profile", "supplier_masters",
                "payment_facts", "contract_links", "authority", "presentation_context")})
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


def test_verified_project_remains_readable_during_online_refresh(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    runtime, adapter, _, scope = _runtime(tmp_path)
    first = runtime.load_validated_view_snapshot(scope)
    runtime.invalidate_snapshot(scope)
    waiting, release = Event(), Event()
    original = adapter.fetch_snapshot_manifest

    def pending(selected):
        waiting.set()
        assert release.wait(10)
        return original(selected)

    monkeypatch.setattr(adapter, "fetch_snapshot_manifest", pending)
    with ThreadPoolExecutor(max_workers=2) as pool:
        live = pool.submit(runtime.load_validated_view_snapshot, scope, revalidate=True)
        try:
            assert waiting.wait(5)
            local = pool.submit(runtime.load_validated_view_snapshot, scope, last_known=True)
            kept = local.result(2)
            assert kept.rows == first.rows
            assert kept.source_manifest == first.source_manifest
        finally:
            release.set()
        assert live.result(5).rows == first.rows


def _runtime(tmp_path, *, canonical_financial_values=False):
    adapter = _FactsAdapter(_bundle(canonical_financial_values=canonical_financial_values))
    cache = VerifiedSnapshotStore(tmp_path / "facts.sqlite", protector=_Protector())
    runtime = HttpCloudRuntime(adapter, cache=cache, authorized_project_ids=("project-1",))
    scope = CloudScope("user-1", "local", "project-1", "cost_code")
    return runtime, adapter, cache, scope


@pytest.mark.parametrize("fault", [None, "body_hash", "mutation", "row", "field", "target_hash", "position", "stale_base",
                                  "display_project", "display_revision", "display_amount", "route_project",
                                  "route_revision", "route_identity", "raw_amount_route", "deleted_authority",
                                  "dictionary_changed", "dictionary_invalid", "contracts_changed", "contracts_project",
                                  "normalized_label", "annotation_identity", "unchanged", "unchanged_stale",
                                  "unchanged_invalid", "unchanged_conflict", "leaf_stale", "leaf_duplicate",
                                  "leaf_source", "leaf_revision", "legacy_leaf", "comparison_stale",
                                  "comparison_scope", "comparison_duplicate", "comparison_disagreement", "comparison_amount",
                                  "comparison_target", "comparison_missing", "scope_missing", "scope_pending",
                                  "scope_applied", "scope_wrong", "scope_legacy", "scope_invalid"])
def test_scalar_ack_verifies_financial_candidate_without_activating_partial_view(tmp_path, monkeypatch, fault):
    from costflow.services.cloud_runtime import MutationCommand, MutationResult, MutationScopeEvent
    from costflow.services.scalar_edit_delta import value_hash

    runtime, adapter, cache, scope = _runtime(tmp_path, canonical_financial_values=True)
    base = adapter.bundle["scope"]["project_financial_rows"][0]["values"]
    base["financial_output_revision"] = 1
    base["summary_project_id"] = "project-1"
    original = deepcopy(base)
    snapshot = runtime.load_authoritative_snapshot(scope)
    target = deepcopy(base)
    target["financial_output_revision"] = 2
    fact = target["financial_by_cost_code"][0]
    fact["incurred"] = 35.75
    patch = {"value_hash_schema": "project_values.v1", "base_revision": 1, "target_revision": 2,
             "base_value_hash": value_hash(base), "target_value_hash": value_hash(target),
             "changed_values": {"financial_output_revision": 2}, "deleted_value_keys": [],
             "upserted_cost_facts": [fact], "deleted_cost_codes": [],
             "cost_fact_positions": {fact["cost_code"]: 0}}
    item = {"edited_field": "split_amount", "deleted_leaf_ids": [], "upserted_leaves": [
        {"row_id": "leaf-labor-1", "project_id": "project-1", "source_key": "speed", "record_key": "record-labor",
         "output_revision": 8, "manual_revision": 2, "split_amount": "35.75"}], "financial": patch}
    item["base_leaf_revision"], item["target_leaf_revision"] = 7, 8
    item["presentation_schema"] = "project_flow_input.v1"
    item["dictionary_refs"] = deepcopy(adapter.bundle["dictionary_refs"])
    item["display_context_refs"] = deepcopy(adapter.bundle["display_context_refs"])
    item["presentation_leaf"] = {**item["upserted_leaves"][0], "row_revision": 2, "contract_ids_json": "[]",
                                 "recognized_cost_code": fact["cost_code"], "recognized_cost_code_state": "user"}
    from business_api.project_facts_publication import scalar_project_leaf_authority

    item["presentation_authority"] = scalar_project_leaf_authority(
        item["presentation_leaf"], cost_code_rows=adapter.bundle["scope"]["cost_code_rows"])
    from costflow.services.project_fact_views import (
        normalize_project_flow_input,
        project_contract_entries,
    )

    item["normalized_presentation_leaf"] = normalize_project_flow_input(item["presentation_leaf"],
        entries={row["code"]: row for row in adapter.bundle["scope"]["cost_code_rows"]},
        contract_entries=project_contract_entries(adapter.bundle["scope"].get("contract_rows", ())),
        ledger_annotations={("flow", "leaf-labor-1"): {"row_kind": "flow", "row_id": "leaf-labor-1", "status": "mismatch",
                                                "ledger_amount": "30.00", "flow_amount": "35.75", "line_refs": [],
                                                "project_names": ["Project 1"], "reason": ""}})
    from business_api.ledger_projection import comparison_content_hash

    annotation = item["normalized_presentation_leaf"]["ledger_comparison"]
    item["ledger_comparison_delta"] = {"schema_version": "ledger_comparison_delta.v1", "project_id": "project-1",
        "base_hash": adapter.bundle["scope"]["ledger_comparison_hash"], "target_hash": comparison_content_hash([annotation]),
        "upserts": [deepcopy(annotation)], "deletes": []}
    delta = {"schema_version": "scalar_edit.v1", "operation_id": "operation-1",
             "client_mutation_id": "mutation-1", "projects": {"project-1": item}}
    payload = {"committed_delta": delta}
    if fault == "mutation":
        delta["client_mutation_id"] = "other"
    elif fault == "row":
        item["upserted_leaves"][0]["row_id"] = "other"
    elif fault == "field":
        item["edited_field"] = "remark"
    elif fault == "target_hash":
        patch["target_value_hash"] = "0" * 64
    elif fault == "position":
        patch["cost_fact_positions"][fact["cost_code"]] = 100000
    elif fault == "stale_base":
        patch["base_value_hash"] = "0" * 64
    elif fault == "display_project":
        item["presentation_leaf"]["project_id"] = "other-project"
    elif fault == "display_revision":
        item["presentation_leaf"]["row_revision"] = 0
    elif fault == "display_amount":
        item["presentation_leaf"]["split_amount"] = "350.75"
    elif fault in {"route_project", "route_revision", "route_identity"}:
        route = item["presentation_authority"]["descriptor"]["field_mutations"]["split_amount"]
        if fault == "route_project":
            route["payload"]["project_id"] = "other-project"
        elif fault == "route_identity":
            route["entity_id"] = "other-leaf"
        else:
            route["expected_revision"] = 999
    elif fault == "raw_amount_route":
        descriptor = item["presentation_authority"]["descriptor"]
        descriptor["editable_fields"].append("flow_amount")
        descriptor["field_revisions"]["flow_amount"] = 2
        descriptor["field_mutations"]["flow_amount"] = {}
    elif fault == "deleted_authority":
        item["upserted_leaves"] = []
        item["deleted_leaf_ids"] = ["leaf-labor-1"]
        item["presentation_leaf"] = None
    elif fault in {"dictionary_changed", "dictionary_invalid"}:
        item["dictionary_refs"]["cost_code_dict"]["content_hash"] = "0" * 64 if fault == "dictionary_changed" else "invalid"
    elif fault == "contracts_changed":
        item["display_context_refs"]["contracts"]["content_hash"] = "0" * 64
    elif fault == "contracts_project":
        item["display_context_refs"]["contracts"]["project_id"] = "other-project"
    elif fault == "normalized_label":
        item["normalized_presentation_leaf"]["recognized_cost_code_description"] = "Wrong description"
    elif fault == "annotation_identity":
        item["normalized_presentation_leaf"]["ledger_comparison"]["row_id"] = "other-leaf"
    elif fault in {"unchanged", "unchanged_stale", "unchanged_invalid", "unchanged_conflict"}:
        item["unchanged_financial_ref"] = {"value_hash_schema": "project_values.v1", "value_hash": value_hash(base), "revision": 1}
        if fault != "unchanged_conflict":
            del item["financial"]
        if fault == "unchanged_stale":
            item["unchanged_financial_ref"]["value_hash"] = "0" * 64
        elif fault == "unchanged_invalid":
            item["unchanged_financial_ref"]["revision"] = True
        target = original
    elif fault in {"leaf_stale", "leaf_duplicate"}:
        del item["financial"]
        item["unchanged_financial_ref"] = {"value_hash_schema": "project_values.v1", "value_hash": value_hash(base), "revision": 1}
        item["base_leaf_revision"] = 6
        if fault == "leaf_duplicate":
            item["target_leaf_revision"] = 7
            for row in (item["upserted_leaves"][0], item["presentation_leaf"], item["normalized_presentation_leaf"]):
                row["output_revision"] = 7
    elif fault == "leaf_source":
        for row in (item["upserted_leaves"][0], item["presentation_leaf"], item["normalized_presentation_leaf"]):
            row["record_key"] = "another-record"
    elif fault == "leaf_revision":
        item["base_leaf_revision"] = True
    elif fault == "legacy_leaf":
        del item["base_leaf_revision"], item["target_leaf_revision"]
    elif fault == "comparison_stale":
        item["ledger_comparison_delta"]["base_hash"] = "0" * 64
    elif fault == "comparison_scope":
        item["ledger_comparison_delta"]["project_id"] = "other-project"
    elif fault == "comparison_duplicate":
        item["ledger_comparison_delta"]["deletes"] = [{"row_kind": "flow", "row_id": "leaf-labor-1"}]
    elif fault == "comparison_disagreement":
        item["ledger_comparison_delta"]["upserts"][0]["flow_amount"] = "350.75"
    elif fault == "comparison_amount":
        item["ledger_comparison_delta"]["upserts"][0]["flow_amount"] = "NaN"
    elif fault == "comparison_target":
        item["ledger_comparison_delta"]["target_hash"] = "0" * 64
    elif fault == "comparison_missing":
        item["ledger_comparison_delta"]["deletes"] = [{"row_kind": "flow", "row_id": "absent-leaf"}]
    digest = "0" * 64 if fault == "body_hash" else value_hash(payload)
    cursor = snapshot.source_manifest.event_sequence
    event = MutationScopeEvent("project-1", cursor + 2, cursor)
    if fault == "scope_pending":
        event = replace(event, previous_scope_sequence=cursor + 1)
    elif fault == "scope_applied":
        event = replace(event, event_sequence=cursor, previous_scope_sequence=cursor - 1)
    elif fault == "scope_wrong":
        event = replace(event, scope_key="project-2")
    elif fault == "scope_legacy":
        event = replace(event, previous_scope_sequence=None)
    elif fault == "scope_invalid":
        event = replace(event, previous_scope_sequence=True)
    result = MutationResult("2", digest, cursor + 2, payload,
        scope_events=() if fault == "scope_missing" else (event,))

    def submit(command, *, expected_user_id):
        assert expected_user_id == "user-1"
        return result

    monkeypatch.setattr(adapter, "submit_mutation", submit, raising=False)
    command = MutationCommand("update", "split_row", "leaf-labor-1", field_key="split_amount",
        expected_revision="1", idempotency_key="key-1", client_mutation_id="mutation-1")
    deferred = {"stale_base", "dictionary_changed", "contracts_changed", "unchanged_stale",
                "leaf_stale", "leaf_duplicate", "legacy_leaf", "comparison_stale", "scope_missing",
                "scope_pending", "scope_applied", "scope_wrong", "scope_legacy"}
    if fault not in {None, "unchanged", *deferred}:
        with pytest.raises(SnapshotVerificationError):
            runtime.submit_mutation(command, expected_user_id="user-1")
    else:
        response = runtime.submit_mutation(command, expected_user_id="user-1")
        assert response.payload == payload
        if fault in deferred:
            assert response.financial_candidates == ()
        else:
            candidate, = response.financial_candidates
            assert candidate.values == target
            if fault == "unchanged":
                assert candidate.base_value_hash == candidate.target_value_hash == value_hash(original)
            assert candidate.org_id == "local" and candidate.project_id == "project-1"
            assert candidate.presentation_leaf == item["normalized_presentation_leaf"]
            assert candidate.presentation_authority == item["presentation_authority"]
            assert candidate.ledger_comparison_delta == item["ledger_comparison_delta"]
            assert comparison_content_hash(candidate.ledger_comparisons) == item["ledger_comparison_delta"]["target_hash"]
            with pytest.raises(TypeError):
                candidate.ledger_comparisons[0]["status"] = "corrupted"
            assert candidate.presentation_leaf["ledger_comparison"]["flow_amount"] == "35.75"
            with pytest.raises(TypeError):
                candidate.presentation_leaf["ledger_comparison"]["flow_amount"] = "0"
            with pytest.raises(TypeError):
                candidate.values["financial_output_revision"] = 3
    assert base == original
    assert cache.load_current(snapshot.source_manifest.scope).payload["scope"]["project_financial_rows"][0]["values"] == original
    assert adapter.snapshot_calls == 1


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


@pytest.mark.parametrize("canonical_financial_values", [False, True])
def test_prepare_all_project_views_uses_one_download_and_reuses_every_view(tmp_path, project_view_builds, canonical_financial_values):
    from costflow.services.cloud_runtime import PROJECT_FACT_VIEW_KEYS

    runtime, adapter, _, scope = _runtime(tmp_path, canonical_financial_values=canonical_financial_values)
    first = runtime.load_authoritative_snapshot(scope)
    progress = []
    assert runtime.prepare_project_views(scope, first.source_manifest, cancelled=lambda: False,
                                         progress=lambda done, total: progress.append((done, total)))
    assert progress == [(count, 5) for count in range(1, 6)]
    assert sorted(project_view_builds) == sorted(PROJECT_FACT_VIEW_KEYS)
    for key in PROJECT_FACT_VIEW_KEYS:
        view = runtime.load_validated_view_snapshot(replace(scope, view_key=key))
        assert view.source_manifest == first.source_manifest
    assert len(project_view_builds) == 5
    assert adapter.snapshot_calls == adapter.manifest_calls == 1


@pytest.mark.parametrize("boundary", ["cancel", "invalidate", "account"])
def test_project_preparation_stops_at_authority_boundary(tmp_path, project_view_builds, boundary):
    runtime, adapter, _, scope = _runtime(tmp_path)
    first = runtime.load_authoritative_snapshot(scope)
    progress = []

    def update(done, total):
        progress.append((done, total))
        if boundary == "invalidate":
            runtime.invalidate_snapshot(scope)
        elif boundary == "account":
            adapter.user_id = "other-user"

    def prepare():
        return runtime.prepare_project_views(scope, first.source_manifest,
            cancelled=lambda: boundary == "cancel" and bool(progress), progress=update)

    if boundary == "cancel":
        assert not prepare()
    else:
        with pytest.raises(SnapshotVerificationError):
            prepare()
    assert progress == [(1, 5)]
    assert project_view_builds == ["cost_code"]


@pytest.fixture
def project_view_builds(monkeypatch):
    from costflow.services import project_fact_snapshot

    original = project_fact_snapshot.materialize_project_view
    assembled = []

    def track(*args, **kwargs):
        assembled.append(args[1])
        return original(*args, **kwargs)

    monkeypatch.setattr(project_fact_snapshot, "materialize_project_view", track)
    return assembled


def test_cached_then_online_same_facts_assemble_once_without_sharing_mutable_rows(tmp_path, project_view_builds):
    runtime, adapter, cache, scope = _runtime(tmp_path)
    runtime.load_authoritative_snapshot(scope)
    project_view_builds.clear()
    restarted = HttpCloudRuntime(adapter, cache=cache, authorized_project_ids=("project-1",))
    cached = restarted.load_last_known_snapshot(scope)
    assert restarted.peek_verified_snapshot(scope) is None
    assert restarted._known_hashes == {}
    cached.payload["rows"][0]["values"]["window_only"] = "old window"
    fresh = restarted.load_authoritative_snapshot(scope)
    assert all("window_only" not in row["values"] for row in fresh.payload["rows"])
    fresh.payload["rows"][0]["field_revisions"]["window_only"] = 99
    peeked = restarted.peek_verified_snapshot(scope)
    assert "window_only" not in peeked.payload["rows"][0]["field_revisions"]
    revisited = restarted.revalidate_authoritative_snapshot(scope)
    assert validate_view_snapshot(revisited, expected_scope=scope).state == "ready"
    assert project_view_builds == ["cost_code"]
    assert revisited.manifest.content_hash == cached.manifest.content_hash
    assert revisited.source_manifest == cached.source_manifest
    with cache._connect() as conn:
        assert conn.execute("select count(*) from verified_snapshots").fetchone()[0] == 1


def test_derived_cache_reuses_sequence_but_rebuilds_new_preferences_and_facts(tmp_path, project_view_builds):
    runtime, adapter, _, scope = _runtime(tmp_path)
    first = runtime.load_authoritative_snapshot(scope)
    adapter.sequence += 1
    same = runtime.revalidate_authoritative_snapshot(scope)
    assert same.source_manifest.event_sequence == first.source_manifest.event_sequence + 1
    assert same.manifest.content_hash == first.manifest.content_hash
    assert project_view_builds == ["cost_code"]
    pref = {"view_key": "cost_code", "revision": 1, "preferences": {"hidden_keys": ["remark"]}}
    pref["content_hash"] = canonical_preferences_hash(pref)
    adapter.preferences = {"cost_code": pref}
    adapter.sequence += 1
    updated = runtime.revalidate_authoritative_snapshot(scope)
    assert updated.payload["preferences"]["preferences"] == {"hidden_keys": ["remark"]}
    assert first.payload["preferences"]["preferences"] == {}
    assert project_view_builds == ["cost_code", "cost_code"]
    adapter.bundle["source_records"][0]["flow_details"] = "a new authoritative generation"
    adapter.bundle["revision"] = str(int(adapter.bundle["revision"]) + 1)
    adapter.sequence += 1
    changed = runtime.revalidate_authoritative_snapshot(scope)
    assert changed.source_manifest.content_hash != first.source_manifest.content_hash
    assert project_view_builds == ["cost_code"] * 3


def test_derived_cache_rebuilds_display_identity_without_republishing_facts(tmp_path, monkeypatch, project_view_builds):
    from costflow.services import cloud_runtime

    monkeypatch.setattr(cloud_runtime, "DISPLAY_DERIVATION_VERSION", "display.before", raising=False)
    runtime, adapter, _, scope = _runtime(tmp_path, canonical_financial_values=True)
    original_facts = deepcopy(adapter.bundle)
    first = runtime.load_authoritative_snapshot(scope)
    assert project_view_builds == ["cost_code"]
    monkeypatch.setattr(cloud_runtime, "DISPLAY_DERIVATION_VERSION", "display.after")
    refreshed = runtime.load_authoritative_snapshot(scope)
    assert project_view_builds == ["cost_code", "cost_code"]
    assert refreshed.source_manifest == first.source_manifest
    assert refreshed.manifest.revision == first.manifest.revision
    assert adapter.bundle == original_facts
    assert adapter.snapshot_calls == 1
    assert project_facts_content_hash(adapter.bundle) == first.source_manifest.content_hash
    assert validate_view_snapshot(refreshed, expected_scope=scope).state == "ready"


def test_derived_cache_never_bypasses_source_hash_or_account_validation(tmp_path):
    runtime, adapter, _, scope = _runtime(tmp_path)
    runtime.load_authoritative_snapshot(scope)
    facts = runtime.load_authoritative_snapshot(replace(scope, view_key="project_facts"))
    facts.payload["leaves"][0]["split_amount"] = 999999
    with pytest.raises(SnapshotVerificationError, match="hash"):
        runtime.load_authoritative_snapshot(scope)
    adapter.user_id = "other-user"
    with pytest.raises(SnapshotVerificationError, match="account identity"):
        runtime.load_authoritative_snapshot(scope)


def test_derived_cache_evicts_oldest_view_and_releases_it_on_close(tmp_path, monkeypatch, project_view_builds):
    from costflow.services import cloud_runtime

    assert cloud_runtime._PROJECT_VIEW_CACHE_MAX_ENTRIES == 4 * len(cloud_runtime.PROJECT_FACT_VIEW_KEYS)
    monkeypatch.setattr(cloud_runtime, "_PROJECT_VIEW_CACHE_MAX_ENTRIES", 2)
    runtime, _, _, scope = _runtime(tmp_path)
    for view in ("cost_code", "supplier", "fee_category", "supplier", "cost_code"):
        runtime.load_authoritative_snapshot(replace(scope, view_key=view))
    assert project_view_builds == ["cost_code", "supplier", "fee_category", "cost_code"]
    assert len(runtime._project_view_cache) == 2
    assert all(item.source_manifest is None for item in runtime._memory_snapshots.values())
    runtime.close()
    assert not runtime._project_view_cache


def test_derived_cache_respects_byte_budget_and_skips_oversized_view(tmp_path, monkeypatch, project_view_builds):
    from costflow.services import cloud_runtime

    assert cloud_runtime._PROJECT_VIEW_CACHE_MAX_BYTES == 128 * 1024 * 1024
    runtime, _, _, scope = _runtime(tmp_path)
    runtime.load_authoritative_snapshot(scope)
    cost_size = len(next(iter(runtime._project_view_cache.values())).payload)
    monkeypatch.setattr(cloud_runtime, "_PROJECT_VIEW_CACHE_MAX_BYTES", cost_size)
    runtime.load_authoritative_snapshot(replace(scope, view_key="supplier"))
    assert len(runtime._project_view_cache) == 1
    assert sum(len(item.payload) for item in runtime._project_view_cache.values()) <= cost_size
    runtime.load_authoritative_snapshot(scope)
    assert project_view_builds == ["cost_code", "supplier", "cost_code"]
    runtime.discard_candidate(scope)
    assert not runtime._project_view_cache
    monkeypatch.setattr(cloud_runtime, "_PROJECT_VIEW_CACHE_MAX_BYTES", cost_size - 1)
    first = runtime.load_authoritative_snapshot(scope)
    second = runtime.load_authoritative_snapshot(scope)
    assert first.manifest.content_hash == second.manifest.content_hash
    assert not runtime._project_view_cache
    assert project_view_builds[-2:] == ["cost_code", "cost_code"]


def test_event_invalidation_does_not_wait_for_cached_view_decode(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from costflow.services import cloud_runtime

    runtime, _, _, scope = _runtime(tmp_path)
    runtime.load_authoritative_snapshot(scope)
    cached_bytes = next(iter(runtime._project_view_cache.values())).payload
    entered, release = threading.Event(), threading.Event()
    original = cloud_runtime.json.loads

    def delayed(value, *args, **kwargs):
        if value is cached_bytes:
            entered.set()
            assert release.wait(5)
        return original(value, *args, **kwargs)

    monkeypatch.setattr(cloud_runtime.json, "loads", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(runtime.load_authoritative_snapshot, scope)
        try:
            assert entered.wait(5)
            runtime.invalidate_snapshot(scope)
        finally:
            release.set()
        with pytest.raises(SnapshotVerificationError, match="authority changed"):
            pending.result(timeout=5)
    assert runtime.peek_verified_snapshot(scope) is None


def test_real_snapshot_worker_reuses_readonly_candidate_for_online_terminal(tmp_path, qapp, project_view_builds):
    from costflow.services.cloud_view_authority import CloudAuthorityState
    from costflow.workers.cloud_runtime_worker import CloudSnapshotWorker

    runtime, adapter, cache, scope = _runtime(tmp_path)
    runtime.load_authoritative_snapshot(scope)
    restarted = HttpCloudRuntime(adapter, cache=cache, authorized_project_ids=("project-1",))
    project_view_builds.clear()
    state = CloudAuthorityState()
    worker = CloudSnapshotWorker(state=state, runtime=restarted, scope=scope, generation=state.begin(scope))
    cached, loaded, failed = [], [], []
    worker.last_known.connect(lambda *args: cached.append(args[-1]))
    worker.loaded.connect(lambda *args: loaded.append(args[-1]))
    worker.failed.connect(lambda *args: failed.append(args[-1]))
    worker.start()
    assert worker.wait(5000)
    qapp.processEvents()
    assert not failed
    assert len(cached) == len(loaded) == 1
    assert cached[0].content_hash == loaded[0].content_hash
    assert loaded[0].state == "ready"
    assert project_view_builds == ["cost_code", "cost_summary_detail", "fee_category", "payment", "supplier"]


def test_private_typed_reader_validates_default_preferences_once_and_keeps_row_ownership(tmp_path, monkeypatch):
    from costflow.services import cloud_view_authority

    runtime, _, _, scope = _runtime(tmp_path)
    original = cloud_view_authority.validate_view_snapshot
    calls = []

    def tracked(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(cloud_view_authority, "validate_view_snapshot", tracked)
    first = runtime.load_validated_view_snapshot(scope, last_known=True)
    assert first is None
    first = runtime.load_validated_view_snapshot(scope)
    second = runtime.load_validated_view_snapshot(scope, last_known=True)
    assert calls == [True], "same verified default-pref bytes must not repeat the full validator"
    assert first.content_hash == second.content_hash == canonical_snapshot_content_hash(first.payload)
    row = next(row for row in first.rows if row["editable_fields"])
    raw = next(raw for raw in first.payload["rows"] if raw["row_key"] == row["row_key"])
    field = row["editable_fields"][0]
    baseline = deepcopy(raw)
    row["values"][field] = "window edit"
    row["field_revisions"][field] = "999"
    row["editable_fields"].clear()
    row["field_mutations"][field]["entity_id"] = "window edit"
    assert raw == baseline
    assert first.content_hash == canonical_snapshot_content_hash(first.payload)
    other = next(row for row in second.rows if row["row_key"] == raw["row_key"])
    assert other["values"] == baseline["values"]
    assert other["field_mutations"] == baseline["field_mutations"]


def test_altered_memory_is_rejected_without_falling_back_to_disk(tmp_path, monkeypatch):
    runtime, _, cache, scope = _runtime(tmp_path)
    runtime.load_authoritative_snapshot(scope)
    facts = runtime.load_authoritative_snapshot(replace(scope, view_key="project_facts"))
    facts.payload["source_records"][0]["flow_details"] = "tampered"
    monkeypatch.setattr(cache, "load_current", lambda *_: pytest.fail("integrity failure is not a cache miss"))
    with pytest.raises(SnapshotVerificationError, match="content hash"):
        runtime.load_last_known_snapshot(scope)
    assert not runtime._project_view_cache


def test_close_during_session_check_cannot_repopulate_derived_cache(tmp_path, monkeypatch):
    from costflow.services.cloud_runtime import CloudRuntimeAuthError

    runtime, adapter, _, scope = _runtime(tmp_path)
    runtime.load_authoritative_snapshot(scope)
    original = adapter.ensure_session_ready

    def close_during_ready():
        runtime.close()
        return original()

    monkeypatch.setattr(adapter, "ensure_session_ready", close_during_ready)
    with pytest.raises(CloudRuntimeAuthError, match="closed"):
        runtime.load_validated_view_snapshot(scope, last_known=True)
    assert not runtime._project_view_cache


def test_close_after_session_check_cannot_refill_last_known_cache(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    runtime, _, _, scope = _runtime(tmp_path)
    facts = runtime.load_authoritative_snapshot(replace(scope, view_key="project_facts"))
    entered, release = threading.Event(), threading.Event()
    ready = runtime.ensure_session_ready()

    def checked_session():
        entered.set()
        assert release.wait(3)
        return ready

    monkeypatch.setattr(runtime, "ensure_session_ready", checked_session)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(runtime._materialize_project_facts, scope, facts, remember=False)
        try:
            assert entered.wait(3)
            runtime.close()
        finally:
            release.set()
        with pytest.raises(SnapshotVerificationError, match="authority changed"):
            future.result(timeout=3)
    assert not runtime._project_view_cache


def test_snapshot_worker_cancel_during_preparation_publishes_nothing(tmp_path, qapp):
    import threading

    from costflow.services.cloud_view_authority import CloudAuthorityState
    from costflow.workers.cloud_runtime_worker import CloudSnapshotWorker

    runtime, _, _, scope = _runtime(tmp_path)
    entered = threading.Event()
    state = CloudAuthorityState()
    signals = []

    def prepare(snapshot, *, cancelled):
        entered.set()
        assert cancelled.wait(3)
        return snapshot.rows

    worker = CloudSnapshotWorker(state=state, runtime=runtime, scope=scope,
                                 generation=state.begin(scope), prepare_snapshot=prepare)
    for signal in (worker.prepared, worker.last_known, worker.loaded, worker.failed):
        signal.connect(lambda *_: signals.append(True))
    worker.start()
    try:
        assert entered.wait(3)
        worker.cancel()
        assert worker.wait(1000)
        qapp.processEvents()
        assert not signals
    finally:
        worker.cancel()
        worker.wait(3000)


def test_nonfacts_typed_read_does_not_wait_for_the_project_facts_lock(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from tests.test_cloud_runtime import _Adapter, _envelope, _manifest, _scope
    from tests.test_cloud_view_authority import _envelope as ui_envelope

    scope = _scope(project_id="project")
    payload = ui_envelope(scope).payload
    payload["presentation"]["authority_evidence"]["project_row_counts"] = {scope.project_id: len(payload["rows"])}
    manifest = _manifest("1", payload, 1, scope=scope)
    runtime = HttpCloudRuntime(_Adapter([manifest], [_envelope(manifest, payload)]),
        cache=VerifiedSnapshotStore(tmp_path / "parallel.sqlite", protector=_Protector()))
    with ThreadPoolExecutor(max_workers=1) as executor:
        with runtime._project_fact_lock(scope):
            future = executor.submit(runtime.load_validated_view_snapshot, scope)
            snapshot = future.result(timeout=3)
        assert snapshot.scope == scope
        assert snapshot.state == "ready"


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
