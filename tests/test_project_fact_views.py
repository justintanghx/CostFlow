"""Published facts preserve the same view values and server edit descriptors."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from business_api.analysis_projections import _load_cost_scope, _metadata
from business_api.financial_consistency import build_financial_contract
from business_api.runtime_snapshots import normalize_runtime_snapshot
from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.services.cloud_runtime import canonical_snapshot_content_hash
from costflow.services.cloud_view_authority import validate_view_snapshot
from costflow.services.project_fact_snapshot import materialize_project_view
from costflow.services.project_fact_views import build_project_view_native
from costflow.services.project_facts import (
    ReadModelUnavailable,
    pack_project_facts,
    project_facts_content_hash,
    unpack_project_facts,
)
from costflow.views.grid import Grid
from costflow.views.grid_columns import ViewMode
from tests.test_analysis_projection_read_model import _AnalysisRunner


def _fixture():
    runner = _AnalysisRunner()
    metadata = _metadata(runner, org_id="local", view_key="cost_code", project_ids=("project-1",))
    scope = _load_cost_scope(runner, org_id="local", project_ids=("project-1",), metadata=metadata)
    # The retained synthetic view fixture labels each split as its source
    # description. A real canonical source join supplies one immutable value.
    descriptions = {}
    for flow in scope["flows"]:
        identity = (flow["source_key"], flow["record_key"])
        flow["flow_details"] = descriptions.setdefault(identity, flow["flow_details"])
    scope["project_master_rows"] = [row for row in scope["project_master_rows"] if row["project_id"] == "project-1"]
    bundle = pack_project_facts(scope, org_id="local", project_id="project-1", revision=9,
                                component_revisions=metadata["component_revisions"],
                                presentation_context={"native": {
                                    "generated_at": "2026-09-07T00:00:00Z",
                                    "financial_contract": build_financial_contract(scope["project_financial_rows"], scope_key="project-1"),
                                }})
    return scope, bundle


def _canonical_financial_fixture():
    scope, old = _fixture()
    new = pack_project_facts(scope, org_id=old["org_id"], project_id=old["project_id"], revision=int(old["revision"]),
        component_revisions=old["component_revisions"], profile=old["profile"], supplier_masters=old["supplier_masters"],
        payment_facts=old["payment_facts"], contract_links=old["contract_links"], authority=old["authority"],
        presentation_context=old["presentation_context"], canonical_financial_values=True)
    return scope, old, new


def test_canonical_dictionary_reference_binds_content_and_preserves_legacy_reads():
    from costflow.services.project_facts import cost_code_dictionary_ref, project_facts_v2

    _scope, old, packet = _canonical_financial_fixture()
    rows = packet["scope"]["cost_code_rows"]
    assert packet["dictionary_refs"]["cost_code_dict"] == cost_code_dictionary_ref(list(reversed(rows)))
    assert project_facts_v2(packet) == old
    legacy = deepcopy(packet)
    legacy.pop("dictionary_refs")
    assert unpack_project_facts(legacy, expected_hash=project_facts_content_hash(legacy),
        expected_org_id="local", expected_project_id="project-1")["entries"]
    packet["scope"]["cost_code_rows"][0]["description"] = "Changed after this context was published"
    with pytest.raises(ReadModelUnavailable, match="dictionary content version"):
        unpack_project_facts(packet, expected_hash=project_facts_content_hash(packet),
                             expected_org_id="local", expected_project_id="project-1")


def test_complete_project_cache_freezes_values_and_reuses_verified_indexes(tmp_path, monkeypatch):
    from dataclasses import replace

    from costflow.services.cloud_runtime import (
        CloudScope,
        SnapshotEnvelope,
        SnapshotManifest,
        SnapshotVerificationError,
        VerifiedSnapshotStore,
        _manifest_from_payload,
        _validate_manifest,
        _verify_snapshot,
    )
    from costflow.services.project_bucket_hash import project_bucket_index
    from costflow.services.project_fact_store import ProjectFactStore
    from costflow.services.project_facts import project_facts_v2
    from tests.test_cloud_runtime import _Protector

    _scope, old, packet = _canonical_financial_fixture()
    packet["bucket_manifest"] = project_bucket_index(packet).manifest()
    digest = canonical_snapshot_content_hash(packet)
    manifest = SnapshotManifest(CloudScope("reader", "local", "project-1", "project_facts"),
        revision=packet["revision"], content_hash=digest, event_sequence=3, state="ready")
    cache = VerifiedSnapshotStore(tmp_path / "project.sqlite", protector=_Protector())
    activated = cache.activate(SnapshotEnvelope(manifest, packet))
    store = activated.payload
    assert isinstance(store, ProjectFactStore)
    assert store.bucket_index.manifest() == packet["bucket_manifest"]
    assert canonical_snapshot_content_hash(store) == digest
    assert cache.activate(activated).payload is store
    reopened = VerifiedSnapshotStore(tmp_path / "project.sqlite", protector=_Protector())
    restored = reopened.load(manifest)
    assert restored is not None and isinstance(restored.payload, ProjectFactStore)
    assert restored.payload == store
    assert reopened.load_current(manifest.scope).payload == store
    with reopened._connect() as conn:
        assert conn.execute("SELECT count(*) FROM verified_project_blocks").fetchone()[0] == 256
        stub = reopened._decode_payload(bytes(conn.execute("SELECT payload FROM verified_snapshots").fetchone()[0]))
        assert "_verified_project_blocks_v1" in stub and "leaves" not in stub
        blocks_before = [tuple(row) for row in conn.execute("SELECT * FROM verified_project_blocks ORDER BY bucket_id")]
    calls = 0
    original_protect = reopened._protector.protect
    def failing_protect(value):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("cache protection interrupted")
        return original_protect(value)
    with monkeypatch.context() as guard:
        guard.setattr(reopened._protector, "protect", failing_protect)
        with pytest.raises(RuntimeError, match="protection interrupted"):
            reopened.activate(activated)
    assert reopened.load_current(manifest.scope).payload == store
    with reopened._connect() as conn:
        assert [tuple(row) for row in conn.execute("SELECT * FROM verified_project_blocks ORDER BY bucket_id")] == blocks_before
    reopened.clear_scope(manifest.scope)
    assert reopened.load_current(manifest.scope) is None
    with reopened._connect() as conn:
        assert conn.execute("SELECT count(*) FROM verified_project_blocks").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM verified_project_layout").fetchone()[0] == 0
    cache.activate(activated)
    from costflow.services.project_bucket_hash import project_content_nodes

    expected_nodes = list(project_content_nodes(store))
    def no_content_enumeration(*args, **kwargs):
        raise AssertionError("indexed node lookup must not enumerate complete content")
    with monkeypatch.context() as guard:
        guard.setattr("costflow.services.project_bucket_hash.project_content_nodes", no_content_enumeration)
        assert [store.content_node(node["row_key"]) for node in expected_nodes] == expected_nodes
    with pytest.raises(KeyError):
        store.content_node('["leaf","missing"]')
    root_manifest = replace(manifest, content_hash_schema="project_bucket_root.v2", content_hash=store.bucket_index.root)
    for schema in ("snapshot_canonical.v1", "project_bucket_root.v2", "unknown", None, {}):
        parsed = _manifest_from_payload(manifest.scope, {"revision": manifest.revision, "content_hash": digest,
            "state": "ready", "content_hash_schema": schema})
        assert parsed.content_hash_schema == schema
        if schema not in ("snapshot_canonical.v1", "project_bucket_root.v2"):
            with pytest.raises(SnapshotVerificationError):
                _validate_manifest(parsed)
    root_envelope = replace(activated, manifest=root_manifest)
    from costflow.services.cloud_runtime import (
        _validate_authoritative_snapshot_payload,
        _validate_project_view_source,
    )

    legacy_native = build_project_view_native(store, "cost_code", expected_hash=digest,
        expected_org_id="local", expected_project_id="project-1")
    with monkeypatch.context() as guard:
        def no_project_digest(value):
            if value.get("schema_version") == "project_facts.v3":
                raise AssertionError("root views must not hash the whole project")
            return project_facts_content_hash(value)
        guard.setattr("costflow.services.project_facts.project_facts_content_hash", no_project_digest)
        assert build_project_view_native(store, "cost_code", expected_hash=store.bucket_index.root,
            content_hash_schema="project_bucket_root.v2", expected_org_id="local", expected_project_id="project-1") == legacy_native
        _validate_authoritative_snapshot_payload(root_envelope, expected_scope=root_manifest.scope,
                                               authorized_project_ids=("project-1",))
        root_view = materialize_project_view(store, "fee_category", expected_hash=store.bucket_index.root,
            content_hash_schema="project_bucket_root.v2", expected_org_id="local", expected_project_id="project-1")
    view_envelope = SnapshotEnvelope(replace(manifest, scope=replace(manifest.scope, view_key="fee_category"),
        content_hash=canonical_snapshot_content_hash(root_view)), root_view, source_manifest=root_manifest)
    _validate_project_view_source(view_envelope)
    bad_view = deepcopy(root_view)
    bad_view["source_authority"].pop("content_hash_schema")
    with pytest.raises(SnapshotVerificationError, match="source authority"):
        _validate_project_view_source(replace(view_envelope, payload=bad_view))
    with pytest.raises(ReadModelUnavailable, match="immutable verified store"):
        unpack_project_facts(dict(store), expected_hash=store.bucket_index.root,
            content_hash_schema="project_bucket_root.v2", expected_org_id="local", expected_project_id="project-1")
    def no_legacy_digest(*args, **kwargs):
        raise AssertionError("root authority must not rehash complete JSON")
    with monkeypatch.context() as guard:
        guard.setattr("costflow.services.cloud_runtime.canonical_snapshot_content_hash", no_legacy_digest)
        _verify_snapshot(root_envelope, expected=root_manifest)
    for bad in (
        replace(root_manifest, content_hash_schema="unknown"),
        replace(root_manifest, content_hash=digest),
        replace(root_manifest, revision="different"),
        replace(root_manifest, scope=replace(root_manifest.scope, project_id="foreign")),
        replace(root_manifest, scope=replace(root_manifest.scope, view_key="cost_code")),
    ):
        with pytest.raises(SnapshotVerificationError):
            _verify_snapshot(replace(root_envelope, manifest=bad), expected=bad)
    with pytest.raises(SnapshotVerificationError):
        _verify_snapshot(replace(root_envelope, payload=dict(store)), expected=root_manifest)
    legacy_with_root = replace(manifest, content_hash=store.bucket_index.root)
    with pytest.raises(SnapshotVerificationError):
        _verify_snapshot(replace(activated, manifest=legacy_with_root), expected=legacy_with_root)
    with pytest.raises(SnapshotVerificationError, match="persistence is not yet supported"):
        cache.activate(root_envelope)
    assert deepcopy(store) is store
    leaf = store["leaves"][0]
    assert store.leaf(leaf["row_id"]) is leaf
    from costflow.services.flow_row_store import FlowValueList
    from costflow.services.scalar_edit_delta import require_scalar_leaf_base

    source = store["source_records"][leaf["source_index"]]
    receipt = {"base_leaf_revision": leaf["output_revision"], "target_leaf_revision": 99,
        "upserted_leaves": [{"row_id": leaf["row_id"], "source_key": source["source_key"],
                             "record_key": source["record_key"]}], "deleted_leaf_ids": []}
    def no_scan(_self):
        raise AssertionError("cached leaf baseline must use the identity index")
    with monkeypatch.context() as patch:
        patch.setattr(FlowValueList, "__iter__", no_scan)
        require_scalar_leaf_base(store, receipt)
    with pytest.raises(TypeError):
        leaf["remark"] = "Uncommitted mutation"
    with pytest.raises(TypeError):
        store.leaf_positions[leaf["row_id"]] = 1
    with pytest.raises(TypeError):
        store.bucket_index = None
    with pytest.raises(TypeError):
        store.bucket_index.root = "f" * 64
    with pytest.raises(TypeError):
        store.__init__(packet)
    unchanged_index = store.bucket_index.changed(context={"schema": store.bucket_index.schema,
        "org_id": "local", "project_id": "project-1"})
    assert unchanged_index.manifest() == store.bucket_index.manifest()
    assert unchanged_index.row_hashes(0) is store.bucket_index.row_hashes(0)
    with pytest.raises(TypeError):
        unchanged_index.root = "f" * 64
    packet["leaves"][0]["remark"] = "Caller changed its input"
    assert canonical_snapshot_content_hash(store) == digest
    legacy = project_facts_v2(store)
    assert legacy == old
    legacy["leaves"][0]["remark"] = "Mutable legacy adapter"
    assert canonical_snapshot_content_hash(store) == digest
    from costflow.services.flow_row_store import thaw_flow_value

    legacy_packet = thaw_flow_value(store)
    legacy_packet["bucket_manifest"] = project_bucket_index(legacy_packet, schema="project_bucket_root.v1").manifest()
    legacy_manifest = replace(manifest, content_hash=canonical_snapshot_content_hash(legacy_packet))
    cache.activate(SnapshotEnvelope(legacy_manifest, legacy_packet))
    assert cache.load(legacy_manifest).payload == legacy_packet
    with cache._connect() as conn:
        assert conn.execute("SELECT count(*) FROM verified_project_blocks").fetchone()[0] == 0


@pytest.mark.parametrize("failure", [None, "project", "flow", "stale", "time", "incomplete"])
def test_scalar_project_candidate_binds_versions_without_claiming_root_authority(failure):
    from dataclasses import replace

    from costflow.services.flow_row_store import freeze_flow_value
    from costflow.services.scalar_edit_delta import (
        FinancialCandidate,
        assemble_scalar_project_candidate,
    )

    _, _, packet = _canonical_financial_fixture()
    packet["bucket_manifest"] = {"root": "old-complete-root"}
    payload = freeze_flow_value(packet)
    revision = payload["component_revisions"]["project_rollup"] + 1
    flow_revision = payload["component_revisions"].get("flow", 0) + 1
    flow_identity = freeze_flow_value({"scope_key": "project-1", "authorized_project_ids": ["project-1"],
        "flow_projection_revision": str(flow_revision), "flow_count": len(payload["source_records"])})
    candidate = FinancialCandidate("local", "project-1", "old", "new",
        payload["scope"]["project_financial_rows"][0]["values"], project_leaves=payload["leaves"],
        source_records=payload["source_records"], flow_identity=flow_identity,
        supplier_masters=payload["supplier_masters"], authority=payload["authority"])
    binding = {"schema_version": "project_scalar_binding.v1", "project_id": "project-1",
        "project_revision": revision, "flow_revision": flow_revision, "generated_at": "2026-09-13T12:00:00+00:00"}
    if failure == "project":
        binding["project_id"] = "foreign"
    elif failure == "flow":
        binding["flow_revision"] += 1
    elif failure == "stale":
        binding["project_revision"] -= 2
    elif failure == "time":
        binding["generated_at"] = "2026-09-13T12:00:00"
    elif failure == "incomplete":
        candidate = replace(candidate, authority=None)
    if failure:
        with pytest.raises(ValueError):
            assemble_scalar_project_candidate(candidate, {"project_binding": binding}, payload)
        assert candidate.project_facts is None
        return
    result = assemble_scalar_project_candidate(candidate, {"project_binding": binding}, payload)
    facts = result.project_facts
    assert facts["revision"] == str(revision)
    assert facts["component_revisions"]["project_rollup"] == revision
    assert facts["presentation_context"]["native"]["component_revisions"] == facts["component_revisions"]
    assert facts["scope"]["project_financial_rows"][0]["output_revision"] == revision
    assert facts["source_records"] is payload["source_records"]
    assert facts["leaves"] is payload["leaves"]
    assert facts["scope"]["cost_code_rows"] is payload["scope"]["cost_code_rows"]
    assert facts["payment_facts"] is payload["payment_facts"]
    assert "bucket_manifest" not in facts and payload["bucket_manifest"]["root"] == "old-complete-root"
    with pytest.raises(TypeError):
        facts["component_revisions"]["flow"] = 0


def test_canonical_comparison_baseline_is_shared_complete_and_legacy_compatible():
    from costflow.services.financial_ledger import comparison_content_hash
    from costflow.services.project_facts import project_facts_v2, project_native_metadata

    scope, _, packet = _canonical_financial_fixture()
    annotation = {"row_kind": "flow", "row_id": scope["flows"][0]["row_id"], "status": "matched",
                  "ledger_amount": "10.00", "flow_amount": "10.00", "line_refs": [], "project_names": [], "reason": ""}
    scope["flows"][0]["ledger_comparison"] = annotation
    hidden = {**annotation, "row_id": "excluded-leaf", "status": "originally_excluded"}
    scope["ledger_comparisons"] = [annotation, hidden]
    scope["ledger_comparison_hash"] = comparison_content_hash(scope["ledger_comparisons"])
    args = {"org_id": "local", "project_id": "project-1", "revision": int(packet["revision"]),
            **{key: packet[key] for key in ("component_revisions", "profile", "supplier_masters", "payment_facts",
                                           "contract_links", "authority", "presentation_context")}}
    args["presentation_context"] = {**packet["presentation_context"], "native": project_native_metadata(packet)}
    canonical = pack_project_facts(scope, **args, canonical_financial_values=True)
    legacy = pack_project_facts(scope, **args)
    assert len(canonical["scope"]["ledger_comparisons"]) == 2
    assert all("ledger_comparison" not in leaf for leaf in canonical["leaves"])
    unpacked = unpack_project_facts(canonical, expected_hash=project_facts_content_hash(canonical),
                                   expected_org_id="local", expected_project_id="project-1")
    assert unpacked["flows"][0]["ledger_comparison"] == annotation
    assert project_facts_v2(canonical) == legacy
    corrupt = deepcopy(canonical)
    corrupt["scope"]["ledger_comparisons"][0]["flow_amount"] = "999"
    with pytest.raises(ReadModelUnavailable, match="comparison content hash"):
        unpack_project_facts(corrupt, expected_hash=project_facts_content_hash(corrupt),
                             expected_org_id="local", expected_project_id="project-1")
    corrupt = deepcopy(canonical)
    corrupt["leaves"][0]["ledger_comparison"] = annotation
    with pytest.raises(ReadModelUnavailable, match="duplicates"):
        unpack_project_facts(corrupt, expected_hash=project_facts_content_hash(corrupt),
                             expected_org_id="local", expected_project_id="project-1")


def test_contract_context_reference_binds_scoped_display_rows():
    from costflow.services.project_facts import project_contract_context_ref

    scope, _old, packet = _canonical_financial_fixture()
    scope["contract_rows"] = [
        {"contract_id": "contract-a", "line_id": "line-a", "line_project_id": "project-1",
         "contract_project_id": "project-1", "vendor_name": "Supplier A", "split_amount": "100.00"},
        {"contract_id": "contract-a", "line_id": "line-b", "line_project_id": "project-1",
         "contract_project_id": "project-1", "vendor_name": "Supplier A", "split_amount": "200.00"},
    ]
    packet = pack_project_facts(scope, org_id="local", project_id="project-1", revision=int(packet["revision"]),
        component_revisions=packet["component_revisions"], canonical_financial_values=True)
    rows = packet["scope"]["contract_rows"]
    assert rows
    assert packet["display_context_refs"]["contracts"] == project_contract_context_ref(
        reversed(rows), project_id="project-1")
    with pytest.raises(ReadModelUnavailable, match="contract context identity"):
        project_contract_context_ref(rows, project_id="other-project")
    packet["scope"]["contract_rows"][0]["vendor_name"] = "Supplier changed after publication"
    with pytest.raises(ReadModelUnavailable, match="display context version"):
        unpack_project_facts(packet, expected_hash=project_facts_content_hash(packet),
                             expected_org_id="local", expected_project_id="project-1")


def test_shared_leaf_normalization_preserves_sources_and_explicit_context():
    from costflow.services.project_fact_views import normalize_project_flow_input

    original = {"row_id": "leaf-a", "flow_cost_code": "01-01-0010", "recognized_cost_code": "02-00-0000",
                "flow_amount": "10000.00", "split_amount": "3500.00", "contract_ids_json": '["c1","c1","missing"]',
                "recognized_cost_code_state": "user", "is_user_modified": True, "warning_flags": ["manual"],
                "remark": "source note", "ledger_comparison": {"status": "obsolete"}}
    before = deepcopy(original)
    entries = {"01-01-0010": {"description": "Original"}, "02-00-0000": {"description": "Demolition"}}
    contract = {"id": "c1", "name": "Current contract", "resolved": True}
    row = normalize_project_flow_input(original, entries=entries, contract_entries={"c1": contract},
                                       ledger_annotations={("flow", "leaf-a"): {"status": "pending"}})
    assert row["flow_cost_code"] == "01-01-0010" and row["flow_cost_code_description"] == "Original"
    assert row["scope_cost_code"] == "02-00-0000" and row["recognized_cost_code_description"] == "Demolition"
    assert row["contract_ids"] == ["c1", "missing"]
    assert row["attributed_contract_entries"] == [contract, {"id": "missing", "resolved": False}]
    assert row["ledger_comparison"] == {"status": "pending"}
    for key in ("flow_amount", "split_amount", "recognized_cost_code_state", "is_user_modified", "warning_flags", "remark"):
        assert row[key] == before[key]
    assert original == before


@pytest.mark.parametrize("value", ['{"c1":true}', '["c1"', None])
def test_shared_leaf_normalization_rejects_invalid_contract_identity(value):
    from costflow.services.project_fact_views import normalize_project_flow_input

    with pytest.raises(ReadModelUnavailable, match="contract attribution"):
        normalize_project_flow_input({"row_id": "leaf-a", "contract_ids_json": value},
                                     entries={}, contract_entries={}, ledger_annotations={})


@pytest.mark.parametrize("view", ["cost_code", "fee_category", "supplier", "cost_summary_detail"])
def test_canonical_financial_baseline_preserves_views_without_duplicate_facts(view):
    from business_api.change_events import canonical_content_hash
    from costflow.services.project_facts import project_facts_v2

    scope, old, new = _canonical_financial_fixture()
    assert new["schema_version"] == "project_facts.v3"
    assert "facts" not in new["scope"]
    baseline = new["scope"]["project_financial_rows"][0]["values"]
    assert isinstance(baseline["financial_by_cost_code"], list)
    assert canonical_content_hash(baseline) == canonical_content_hash(scope["project_financial_rows"][0]["values"])
    assert project_facts_v2(new) == old
    new_view = build_project_view_native(new, view, **_args(new))
    old_view = build_project_view_native(old, view, **_args(old))
    assert new_view.pop("schema_version") == "project_facts.v3"
    assert old_view.pop("schema_version") == "project_facts.v2"
    assert new_view == old_view


@pytest.mark.parametrize("fault", ["duplicate_display", "revision", "project", "missing_financial_rows"])
def test_canonical_financial_baseline_still_checks_scope_and_version(fault):
    _, _, new = _canonical_financial_fixture()
    if fault == "duplicate_display":
        new["scope"]["facts"] = {}
    elif fault == "revision":
        new["scope"]["project_financial_rows"][0]["output_revision"] += 1
    elif fault == "project":
        new["scope"]["project_financial_rows"][0]["project_id"] = "other"
    else:
        new["scope"]["project_financial_rows"] = []
    with pytest.raises(ReadModelUnavailable):
        unpack_project_facts(new, **_args(new))


def test_canonical_payment_context_uses_one_financial_baseline():
    from business_api.widget_projections import payment_fact_payload
    from costflow.services.project_fact_payment import FINANCIAL_CONTEXT_KEYS, project_payment_facts
    from costflow.services.project_facts import pack_project_facts, project_facts_v2

    scope, old, _ = _canonical_financial_fixture()

    def fetchall(sql, params):
        if "from cloud_cost_code_dict" in sql:
            return scope["cost_code_rows"]
        if "from cloud_project_master" in sql:
            return [{"project_id": "project-1", "project_name": "Project 1"}]
        if "canonical_flow_cost_facts" in sql or "cloud_off_process_payments" in sql:
            return []
        raise AssertionError(sql)

    payment = payment_fact_payload(fetchall, org_id="local", project_ids=("project-1",),
                                   prepared_financial_rows=scope["project_financial_rows"])
    packet = pack_project_facts(scope, org_id="local", project_id="project-1", revision=old["revision"],
        component_revisions=old["component_revisions"], payment_facts=payment, canonical_financial_values=True)
    assert not FINANCIAL_CONTEXT_KEYS.intersection(packet["payment_facts"]["context"])
    assert project_payment_facts(packet) == payment
    assert project_facts_v2(packet)["payment_facts"] == payment
    displayed = build_project_view_native(packet, "payment", **_args(packet))["widget_payload"]
    assert displayed["amounts_by_project"] == payment["context"]["amounts_by_project"]
    # Display adaptation reads the changed canonical values, never the stale
    # amount map retained by the former payment representation.
    values = packet["scope"]["project_financial_rows"][0]["values"]
    values["summary_incurred_cost"] = 123.45
    assert project_payment_facts(packet)["context"]["incurred_total_by_project"] == {"project-1": 123.45}
    assert payment["context"]["incurred_total_by_project"] != {"project-1": 123.45}
    packet["payment_facts"]["context"]["incurred_total_by_project"] = {"project-1": 0}
    with pytest.raises(ReadModelUnavailable, match="duplicates"):
        project_payment_facts(packet)


def test_payment_leaf_events_group_exact_amounts_before_display_rounding():
    from costflow.services.project_fact_payment import project_leaf_payment_events

    row = {"row_id": "a", "project_id": "p", "payment_cost_code": "01", "request_no": "20260913001",
           "flow_type": "Lark", "flow_status": "approved", "payment_dynamic_override": "",
           "include_in_dynamic": "yes", "split_amount": "0.004"}
    rows = [row, {**row, "row_id": "b"}, {**row, "row_id": "refund", "payment_cost_code": "02", "split_amount": "-3"},
            {**row, "row_id": "excluded", "include_in_dynamic": "no", "split_amount": "100"},
            {**row, "row_id": "undated", "request_no": "salary", "split_amount": "10"}]
    events = project_leaf_payment_events(rows, project_id="p")
    assert [(code, paid.isoformat(), amount) for _, code, paid, amount in events] == [
        ("01", "2026-09-13", 0.01), ("02", "2026-09-13", -3.0)]
    rows[1]["payment_dynamic_override"] = "yes"
    assert [event[3] for event in project_leaf_payment_events(rows, project_id="p")] == [0.0, 0.0, -3.0]
    with pytest.raises(ReadModelUnavailable, match="identity"):
        project_leaf_payment_events([row, row], project_id="p")
    with pytest.raises(ReadModelUnavailable, match="amount"):
        project_leaf_payment_events([{**row, "split_amount": "NaN"}], project_id="p")


def test_inactive_flow_baseline_is_retained_without_adding_display_costs():
    from costflow.services.project_facts import project_facts_v2
    from costflow.services.scalar_edit_delta import require_scalar_leaf_base

    scope, old, _ = _canonical_financial_fixture()
    for row in scope["flows"]:
        row["include_in_dynamic"] = "yes"
    hidden = {**scope["flows"][0], "row_id": "inactive-leaf", "include_in_dynamic": "no", "output_revision": 7}
    scope["inactive_flows"] = [hidden]
    packet = pack_project_facts(scope, org_id="local", project_id="project-1", revision=old["revision"],
        component_revisions=old["component_revisions"], canonical_financial_values=True)
    assert packet["leaf_scope"] == "all_project_flows.v1"
    assert "inactive-leaf" in {row["row_id"] for row in packet["leaves"]}
    visible = unpack_project_facts(packet, **_args(packet))["flows"]
    assert "inactive-leaf" not in {row["row_id"] for row in visible}
    legacy = project_facts_v2(packet)
    assert "leaf_scope" not in legacy and "inactive-leaf" not in {row["row_id"] for row in legacy["leaves"]}
    assert {row["row_id"] for row in visible} == {row["row_id"] for row in scope["flows"]}
    assert packet["scope"]["project_financial_rows"][0]["values"] == scope["project_financial_rows"][0]["values"]
    require_scalar_leaf_base(packet, {"base_leaf_revision": 7, "target_leaf_revision": 8,
        "upserted_leaves": [{**hidden, "include_in_dynamic": "yes", "output_revision": 8}], "deleted_leaf_ids": []})


@pytest.mark.parametrize("action", ["update", "delete", "insert_shared", "insert_source", "raw_change", "wrong_source", "duplicate_source"])
def test_scalar_project_leaf_candidate_preserves_shared_sources(action):
    from costflow.services.project_facts import split_project_flow_values
    from costflow.services.scalar_edit_delta import (
        FinancialCandidate,
        apply_scalar_project_leaves,
        attach_scalar_flow_identity,
    )

    scope, old, _ = _canonical_financial_fixture()
    scope["flows"] = json.loads(json.dumps(scope["flows"], default=str))
    scope["inactive_flows"] = []
    original = scope["flows"][0]
    original["output_revision"] = 7
    packet = pack_project_facts(scope, org_id="local", project_id="project-1", revision=old["revision"],
        component_revisions=old["component_revisions"], canonical_financial_values=True)
    before = deepcopy(packet)
    after = {**original, "remark": "Edited", "output_revision": 8}
    if action.startswith("insert"):
        after["row_id"] = "incoming-leaf"
    if action == "insert_source":
        after.update(record_key="incoming-record", record_id="incoming-record")
    source, _ = split_project_flow_values(after)
    item = {"base_leaf_revision": None if action.startswith("insert") else 7, "target_leaf_revision": 8,
        "upserted_leaves": [] if action == "delete" else [after],
        "deleted_leaf_ids": [after["row_id"]] if action == "delete" else [], "source_record": source}
    candidate = FinancialCandidate("local", "project-1", "base", "target", {},
                                   presentation_leaf=None if action == "delete" else after)
    if action == "raw_change":
        source["flow_amount"] = "999999"
    elif action == "wrong_source":
        source["record_key"] = "wrong-record"
    elif action == "duplicate_source":
        packet["source_records"].append(dict(source))
    if action in {"raw_change", "wrong_source", "duplicate_source"}:
        with pytest.raises(ValueError):
            apply_scalar_project_leaves(candidate, item, packet)
        return
    result = apply_scalar_project_leaves(candidate, item, packet)
    base_count = len({(source["source_key"], source["record_key"]) for source in packet["source_records"]})
    packet["presentation_context"]["native"] = {"scope_status_flow_identity": {"scope_key": "project-1",
        "authorized_project_ids": ["project-1"], "flow_projection_revision": "7", "flow_count": base_count}}
    count_change = 1 if action == "insert_source" else 0
    item["flow_identity_delta"] = {"schema_version": "project_flow_identity_delta.v1", "project_id": "project-1",
                                   "target_revision": "8", "record_count_delta": count_change}
    bound = attach_scalar_flow_identity(result, item, packet)
    assert bound.flow_identity["flow_count"] == base_count + count_change
    assert bound.flow_identity["flow_projection_revision"] == "8"
    item["flow_identity_delta"]["record_count_delta"] = -1
    with pytest.raises(ValueError):
        attach_scalar_flow_identity(result, item, packet)
    packet["presentation_context"] = before["presentation_context"]
    rows = {row["row_id"]: {**result.source_records[row["source_index"]],
                           **{key: value for key, value in row.items() if key != "source_index"}}
            for row in result.project_leaves}
    expected = {row["row_id"]: row for row in scope["flows"]}
    if action == "delete":
        expected.pop(after["row_id"])
    else:
        expected[after["row_id"]] = after
    if "ledger_comparisons" in packet["scope"]:
        expected = {key: {field: value for field, value in row.items() if field != "ledger_comparison"}
                    for key, row in expected.items()}
    assert rows == expected
    assert len(result.source_records) == len({(row["source_key"], row["record_key"]) for row in expected.values()})
    assert packet == before
    with pytest.raises(TypeError):
        result.project_leaves[0]["remark"] = "unverified"


@pytest.mark.parametrize("action", ["replace", "shared", "retired", "inactive", "move_out", "amount", "missing", "foreign", "duplicate"])
def test_scalar_supplier_candidate_preserves_shared_masters_and_prunes_unused(action):
    from costflow.services.scalar_edit_delta import (
        FinancialCandidate,
        attach_scalar_supplier_masters,
    )

    old = {"vendor_id": "old", "vendor_name": "Old", "revision": 1}
    new = {"vendor_id": "new", "vendor_name": "Home Depot", "vendor_number": "HD",
           "scope_of_work": "Materials", "revision": 2}
    peer = {"vendor_id": "peer", "vendor_name": "Other", "revision": 3}
    payload = {"supplier_masters": [old, peer]}
    before = deepcopy(payload)
    leaf = {"row_id": "changed", "vendor_id": "new", "vendor_state": "user", "vendor_name": "Home Depot",
            "include_in_dynamic": "yes", "split_amount": "35.75"}
    rows = [{"row_id": "peer-leaf", "vendor_id": "peer", "include_in_dynamic": "yes", "split_amount": "2"}]
    item = {"edited_field": "recognized_vendor_name", "supplier_master_delta": {
        "schema_version": "project_supplier_delta.v1", "checked_vendor_ids": ["new"], "masters": [new]}}
    if action == "shared":
        rows.append({"row_id": "old-peer", "vendor_id": "old", "include_in_dynamic": "yes", "split_amount": "1"})
    if action in {"inactive", "move_out"}:
        leaf["include_in_dynamic"] = "no"
        item["supplier_master_delta"].update(checked_vendor_ids=[], masters=[])
    if action == "move_out":
        leaf = None
        item["edited_field"] = "recognized_project_name"
    if action == "retired":
        payload["supplier_masters"].append(new)
        before = deepcopy(payload)
        item["supplier_master_delta"]["masters"] = []
    if action == "amount":
        leaf["vendor_id"] = "old"
        item = {"edited_field": "split_amount"}
    if action == "missing":
        item.pop("supplier_master_delta")
    if action == "foreign":
        item["supplier_master_delta"]["masters"].append(peer)
    if action == "duplicate":
        item["supplier_master_delta"]["masters"].append(new)
    if leaf:
        rows.append(leaf)
    candidate = FinancialCandidate("local", "project-1", "base", "target", {},
                                   presentation_leaf=leaf, project_leaves=rows)
    if action in {"missing", "foreign", "duplicate"}:
        with pytest.raises(ValueError):
            attach_scalar_supplier_masters(candidate, item, payload)
        assert payload == before
        return
    result = attach_scalar_supplier_masters(candidate, item, payload)
    expected_ids = {"peer"}
    if action in {"replace", "shared"}:
        expected_ids.add("new")
    if action in {"shared", "amount"}:
        expected_ids.add("old")
    assert {row["vendor_id"] for row in result.supplier_masters} == expected_ids
    assert payload == before
    from costflow.services.project_fact_views import build_subject_supplier_rows

    display = build_subject_supplier_rows({"flows": rows}, result.supplier_masters)
    if action in {"replace", "shared"}:
        confirmed = next(row for row in display if row["values"]["vendor_name"] == "Home Depot")
        assert confirmed["values"]["vendor_number"] == "HD"
        assert confirmed["values"]["vendor_scope_of_work"] == "Materials"
    with pytest.raises(TypeError):
        result.supplier_masters[0]["vendor_name"] = "Uncommitted"


@pytest.mark.parametrize("action", ["amount", "code", "exclude", "remove", "vendor", "wrong_vendor_route", "unrecognized", "writable_header"])
def test_scalar_project_authority_matches_complete_server_routes(action):
    from business_api.project_facts_publication import (
        _authority,
        project_supplier_authority,
        scalar_project_leaf_authority,
        unrecognized_scope_authority,
    )
    from costflow.services.scalar_edit_delta import (
        FinancialCandidate,
        attach_scalar_project_authority,
    )

    scope, old = _fixture()
    for row in scope["flows"]:
        row["include_in_dynamic"] = "yes"
    flow = scope["flows"][0]
    flow["vendor_id"] = "old-vendor"
    old_master = {"vendor_id": "old-vendor", "revision": 3}
    native = {"project_id": "project-1", "project_ids": ["project-1"]}
    base_authority = _authority(scope, native=native, masters=[old_master], candidates={})
    if action in {"unrecognized", "writable_header"}:
        for key in unrecognized_scope_authority():
            base_authority["cost_code"].pop(key)  # A previously published packet may lack this empty group.
    packet = pack_project_facts(scope, org_id="local", project_id="project-1", revision=old["revision"],
        component_revisions=old["component_revisions"], authority=base_authority, canonical_financial_values=True)
    target = deepcopy(scope)
    changed = target["flows"][0]
    changed.update(row_revision=8, output_revision=8, split_amount=35.75)
    field = "split_amount"
    masters = [old_master]
    if action == "code":
        field = "recognized_cost_code"
        changed.update(scope_cost_code="01-00-0020", recognized_cost_code="01-00-0020", cost_code="01-00-0020")
    if action in {"unrecognized", "writable_header"}:
        field = "recognized_cost_code"
        changed.update(scope_cost_code="(unrecognized)", recognized_cost_code="unknown-code", cost_code="unknown-code")
    if action in {"exclude", "remove"}:
        field = "include_in_dynamic" if action == "exclude" else "recognized_project_name"
        changed["include_in_dynamic"] = "no"
        target["flows"] = target["flows"][1:]
        masters = []
    if action in {"vendor", "wrong_vendor_route"}:
        field = "recognized_vendor_name"
        changed["vendor_id"] = "new-vendor"
        masters = [{"vendor_id": "new-vendor", "revision": 4}]
    item = {"edited_field": field, "deleted_leaf_ids": [flow["row_id"]] if action == "remove" else [],
            "upserted_leaves": [] if action == "remove" else [changed], "scope_header_authority": unrecognized_scope_authority()}
    binding = None if action == "remove" else scalar_project_leaf_authority(changed, cost_code_rows=scope["cost_code_rows"])
    if field in {"recognized_vendor_name", "recognized_project_name", "include_in_dynamic"}:
        item["supplier_master_delta"] = {"checked_vendor_ids": [changed["vendor_id"]] if masters else [], "masters": masters,
            "authority": project_supplier_authority(masters, native=native)}
    candidate = FinancialCandidate("local", "project-1", "before", "after", {},
        presentation_leaf=None if action == "remove" else changed, presentation_authority=binding,
        project_leaves=target["flows"], supplier_masters=masters)
    if action == "writable_header":
        next(iter(item["scope_header_authority"].values()))["editable_fields"] = ["split_amount"]
        with pytest.raises(ValueError, match="scope header must remain read-only"):
            attach_scalar_project_authority(candidate, item, packet)
        return
    if action == "wrong_vendor_route":
        item["supplier_master_delta"]["authority"]["new-vendor"]["field_mutations"]["supplier_name"]["entity_id"] = "foreign-vendor"
        with pytest.raises(ValueError, match="supplier authority route"):
            attach_scalar_project_authority(candidate, item, packet)
        return
    result = attach_scalar_project_authority(candidate, item, packet)
    expected = _authority(target, native=native, masters=masters, candidates={})
    assert result.authority == expected
    assert packet["authority"] == base_authority
    with pytest.raises(TypeError):
        result.authority["supplier"]["unverified"] = {}


@pytest.mark.parametrize("amount", [90, 110, 80])
def test_contract_display_uses_server_allocations_and_current_leaves(amount, monkeypatch):
    from business_api.analysis_projections import (
        _contract_display_allocations,
        _contract_display_by_code,
    )
    from costflow.services.contract_index import ContractIndex
    from costflow.services.project_facts import _unpack_project_scope, project_facts_v2

    scope, old = _fixture()
    flow = scope["flows"][0]
    code = flow["scope_cost_code"]
    scope["contract_rows"] = [{"contract_id": "test-contract", "contract_name": "Framing Contract",
        "vendor_name": "Worker A", "contract_amount": 100, "signed_date": "2026-01-01",
        "contracting_method": "Lump sum", "award_status": "已中标", "contract_project_id": "project-1",
        "contract_project_name": "Project One", "line_id": "line-1", "line_project_id": "project-1",
        "scope_cost_code": code, "split_amount": 100}]
    flow.update(contract_ids=["test-contract"], split_amount=amount)
    scope["contract_display_inputs"] = _contract_display_allocations(scope["contract_rows"],
        cost_code_rows=scope["cost_code_rows"], project_ids=("project-1",))
    expected = _contract_display_by_code(scope["contract_rows"], cost_code_rows=scope["cost_code_rows"],
        flow_rows=scope["flows"], project_ids=("project-1",))
    scope["contract_displays"] = expected
    packet = pack_project_facts(scope, org_id="local", project_id="project-1", revision=old["revision"],
        component_revisions=old["component_revisions"], canonical_financial_values=True)
    assert "contract_displays" not in packet["scope"]
    assert packet["scope"]["contract_display_schema"] == "project_contract_allocations.v1"
    monkeypatch.setattr(ContractIndex, "build", lambda *args, **kwargs: pytest.fail("client reran contract recognition"))
    rendered = _unpack_project_scope(packet, "project-1")["contract_displays"]
    assert rendered == expected
    assert rendered[code]["commitment"] == 100
    assert rendered[code]["entries"][0]["paid"] == amount
    assert "Framing Contract" in rendered[code]["names"]
    legacy = project_facts_v2(packet)
    assert legacy["scope"]["contract_displays"] == expected
    assert "contract_display_schema" not in legacy["scope"]
    assert "contract_display_inputs" not in legacy["scope"]
    changed = deepcopy(packet)
    next(row for row in changed["leaves"] if row["row_id"] == flow["row_id"])["split_amount"] = amount + 5
    assert _unpack_project_scope(changed, "project-1")["contract_displays"][code]["entries"][0]["paid"] == amount + 5
    assert changed["scope"]["contract_display_inputs"] == packet["scope"]["contract_display_inputs"]
    packet["scope"]["contract_displays"] = expected
    with pytest.raises(ReadModelUnavailable, match="contract display"):
        _unpack_project_scope(packet, "project-1")


def test_project_bucket_root_ignores_source_positions_but_binds_business_and_authority():
    from costflow.services.project_bucket_hash import (
        project_bucket_index,
        verify_project_bucket_manifest,
    )

    _, _, packet = _canonical_financial_fixture()
    packet["authority"] = {"cost_code": {"example": {"editable_fields": [], "row_revision": 3}}}
    packet["bucket_manifest"] = project_bucket_index(packet).manifest()
    original = deepcopy(packet)
    count = len(packet["source_records"])
    assert count > 1
    packet["source_records"].reverse()
    for row in packet["leaves"]:
        row["source_index"] = count - row["source_index"] - 1
    assert verify_project_bucket_manifest(packet).manifest() == original["bucket_manifest"]
    packet["preferences"] = {"personal": "not shared financial authority"}
    assert project_bucket_index(packet).manifest() == original["bucket_manifest"]
    for mutation in (lambda value: value["leaves"][0].update(split_amount=999),
                     lambda value: value["authority"]["cost_code"]["example"].update(row_revision=4),
                     lambda value: value["scope"]["cost_code_rows"][0].update(description="Changed"),
                     lambda value: value.update(project_id="other-project")):
        changed = deepcopy(packet)
        mutation(changed)
        with pytest.raises(ValueError, match="manifest differs"):
            verify_project_bucket_manifest(changed)


def test_project_bucket_changes_match_complete_root_and_reuse_untouched_buckets():
    from costflow.services.flow_bucket_hash import bucket_id
    from costflow.services.project_bucket_hash import (
        ProjectBucketIndex,
        project_bucket_index,
        project_content_nodes,
    )

    _, _, packet = _canonical_financial_fixture()
    before = project_bucket_index(packet)
    target = deepcopy(packet)
    target["leaves"][0]["split_amount"] = 35.75
    target["revision"] = "10"
    old_nodes = {row["row_key"]: row for row in project_content_nodes(packet)}
    new_nodes = {row["row_key"]: row for row in project_content_nodes(target)}
    upserts = [row for key, row in new_nodes.items() if old_nodes.get(key) != row]
    assert len(upserts) == 2  # One leaf and the explicit publication version.
    context = {"schema": ProjectBucketIndex.schema, "org_id": packet["org_id"], "project_id": packet["project_id"]}
    changed = before.changed(context=context, upserts=upserts)
    assert changed.manifest() == project_bucket_index(target).manifest()
    assert changed.manifest()["schema"] == "project_bucket_root.v2"
    touched = {bucket_id(row["row_key"]) for row in upserts}
    for number in set(range(256)) - touched:
        assert changed._buckets[number] is before._buckets[number]
    from costflow.services.project_bucket_hash import prepare_project_bucket_patch

    buckets = {number: dict(before.row_hashes(number)) for number in touched}
    before_nodes = [old_nodes[row["row_key"]] for row in upserts]
    patch = prepare_project_bucket_patch(before.manifest(), org_id=packet["org_id"], project_id=packet["project_id"],
                                         buckets=buckets, before_nodes=before_nodes, upserts=upserts)
    assert patch["target_manifest"] == changed.manifest()
    assert len(patch["upserted_hashes"]) == 2
    assert set(patch["changed_bucket_hashes"]) == {str(number) for number in touched}
    for failure in ("bucket_hash", "missing_bucket", "context", "duplicate", "delete_missing"):
        broken = deepcopy(buckets)
        arguments = {"org_id": packet["org_id"], "project_id": packet["project_id"], "buckets": broken,
                     "before_nodes": before_nodes, "upserts": upserts}
        if failure == "bucket_hash":
            number = next(iter(broken))
            broken[number][next(iter(broken[number]))] = "0" * 64
        elif failure == "missing_bucket":
            broken.pop(next(iter(broken)))
        elif failure == "context":
            arguments["project_id"] = "foreign"
        elif failure == "duplicate":
            arguments["upserts"] = [*upserts, upserts[0]]
        else:
            key = "missing-node"
            number = bucket_id(key)
            broken[number] = dict(before.row_hashes(number))
            arguments["deletes"] = [key]
        with pytest.raises(ValueError):
            prepare_project_bucket_patch(before.manifest(), **arguments)


@pytest.mark.parametrize("action", ["delete", "insert", "noop"])
def test_project_bucket_patch_node_membership_matches_complete_content(action):
    from costflow.services.flow_bucket_hash import bucket_id
    from costflow.services.project_bucket_hash import (
        prepare_project_bucket_patch,
        project_bucket_index,
        project_content_nodes,
    )

    _, _, packet = _canonical_financial_fixture()
    index = project_bucket_index(packet)
    target = deepcopy(packet)
    if action == "delete":
        target["leaves"].pop(0)
    elif action == "insert":
        target["leaves"].append({**target["leaves"][0], "row_id": "incoming-leaf"})
    old = {row["row_key"]: row for row in project_content_nodes(packet)}
    new = {row["row_key"]: row for row in project_content_nodes(target)}
    upserts = [row for key, row in new.items() if old.get(key) != row]
    deletes = sorted(old.keys() - new.keys())
    if action == "noop":
        upserts = [next(iter(old.values()))]
    touched = {bucket_id(key) for key in deletes} | {bucket_id(row["row_key"]) for row in upserts}
    patch = prepare_project_bucket_patch(index.manifest(), org_id="local", project_id="project-1",
        buckets={number: dict(index.row_hashes(number)) for number in touched},
        before_nodes=[old[key] for key in {*deletes, *(row["row_key"] for row in upserts)} if key in old],
        upserts=upserts, deletes=deletes)
    assert patch["target_manifest"] == project_bucket_index(target).manifest()
    assert len(patch["upserted_hashes"]) == (1 if action == "insert" else 0)
    assert len(patch["deleted_node_keys"]) == (1 if action == "delete" else 0)
    if action == "noop":
        assert patch["changed_bucket_hashes"] == {}


@pytest.mark.parametrize("failure", ["old_amount", "missing_existing", "duplicate", "unrelated", "false_presence"])
def test_project_bucket_patch_rejects_wrong_domain_baseline_under_valid_root(failure):
    from costflow.services.flow_bucket_hash import bucket_id
    from costflow.services.project_bucket_hash import (
        prepare_project_bucket_patch,
        project_bucket_index,
        project_content_nodes,
    )

    _, _, packet = _canonical_financial_fixture()
    index = project_bucket_index(packet)
    nodes = list(project_content_nodes(packet))
    old = next(row for row in nodes if row["row_key"].startswith('["leaf",'))
    updated = deepcopy(old)
    updated["value"]["split_amount"] = 35.75
    before_nodes = [deepcopy(old)]
    if failure == "old_amount":
        before_nodes[0]["value"]["split_amount"] = -999
    elif failure == "missing_existing":
        before_nodes = []
    elif failure == "duplicate":
        before_nodes *= 2
    elif failure == "unrelated":
        before_nodes.append(next(row for row in nodes if row["row_key"] != old["row_key"]))
    else:
        updated["row_key"] = '[\"leaf\",\"absent\"]'
        before_nodes[0]["row_key"] = updated["row_key"]
    number = bucket_id(updated["row_key"])
    with pytest.raises(ValueError, match="before-image"):
        prepare_project_bucket_patch(index.manifest(), org_id="local", project_id="project-1",
            buckets={number: dict(index.row_hashes(number))}, before_nodes=before_nodes, upserts=[updated])


@pytest.mark.parametrize("schema", ["project_bucket_root.v1", "project_bucket_root.v2"])
def test_project_root_metadata_versions_do_not_rehash_candidate_directories(schema):
    from costflow.services.flow_bucket_hash import bucket_id
    from costflow.services.project_bucket_hash import (
        prepare_project_bucket_patch,
        project_bucket_index,
        project_content_nodes,
        project_edit_metadata,
        verify_project_bucket_manifest,
    )

    _, _, packet = _canonical_financial_fixture()
    packet["presentation_context"]["candidate_sources"] = {"projects": [
        {"value": f"project-{number}", "label": f"Project {number}"} for number in range(3000)]}
    index = project_bucket_index(packet, schema=schema)
    packet["bucket_manifest"] = index.manifest()
    assert verify_project_bucket_manifest(packet).manifest() == index.manifest()
    for manifest in ([], {"schema": "project_bucket_root.future"}, {}):
        with pytest.raises(ValueError):
            verify_project_bucket_manifest({**packet, "bucket_manifest": manifest})
    changed = deepcopy(packet)
    changed["component_revisions"]["project_rollup"] += 1
    changed["presentation_context"]["native"]["generated_at"] = "2026-09-13T00:00:00+00:00"
    old_nodes = {row["row_key"]: row for row in project_content_nodes(packet, schema=schema)}
    metadata = project_edit_metadata(packet)
    if schema == "project_bucket_root.v2":
        assert metadata and len(metadata) <= 8
        assert all(row == old_nodes[key] for key, row in metadata.items())
        assert len(json.dumps(metadata).encode()) < 4096
        assert all("candidate_sources" not in key for key in metadata)
    else:
        assert metadata is None
    new_nodes = {row["row_key"]: row for row in project_content_nodes(changed, schema=schema)}
    upserts = [row for key, row in new_nodes.items() if row != old_nodes.get(key)]
    assert len(upserts) == 2
    if schema == "project_bucket_root.v2":
        assert all("candidate_sources" not in row["row_key"] for row in upserts)
        assert len(json.dumps(upserts).encode()) < 1024
    else:
        assert len(json.dumps(upserts).encode()) > 100_000
    touched = {bucket_id(row["row_key"]) for row in upserts}
    patch = prepare_project_bucket_patch(index.manifest(), org_id="local", project_id="project-1",
        buckets={number: dict(index.row_hashes(number)) for number in touched},
        before_nodes=[old_nodes[row["row_key"]] for row in upserts], upserts=upserts)
    assert patch["target_manifest"] == project_bucket_index(changed).manifest()
    assert patch["target_manifest"]["schema"] == schema
    changed["bucket_manifest"] = patch["target_manifest"]
    verify_project_bucket_manifest(changed)
    # Explicit container identities prevent missing and empty maps collapsing.
    absent = deepcopy(packet)
    absent["presentation_context"].pop("candidate_sources")
    empty = deepcopy(absent)
    empty["presentation_context"]["candidate_sources"] = {}
    assert project_bucket_index(absent).root != project_bucket_index(empty).root


@pytest.mark.parametrize("count_delta", [-1, 0, 1])
def test_bounded_edit_metadata_advancement_matches_complete_binding(count_delta):
    from costflow.services.project_bucket_hash import (
        advance_project_edit_metadata,
        project_edit_metadata,
        project_node_key,
    )

    flow = {"scope_key": "project-1", "authorized_project_ids": ["project-1"],
            "flow_projection_revision": "7", "flow_count": 3}
    components = {"flow": 7, "project_rollup": 9}
    packet = {"bucket_manifest": {"schema": "project_bucket_root.v2"}, "revision": "9",
        "component_revisions": components, "presentation_context": {"native": {
            "projection_revision": "9", "component_revisions": components,
            "generated_at": "2026-09-13T10:00:00+00:00", "scope_status_flow_identity": flow}}}
    binding = {"schema_version": "project_scalar_binding.v1", "project_id": "project-1",
        "project_revision": 10, "flow_revision": 8, "generated_at": "2026-09-13T11:00:00+00:00"}
    before = project_edit_metadata(packet)
    changes = advance_project_edit_metadata(before, binding, project_id="project-1", record_count_delta=count_delta)
    expected = deepcopy(packet)
    expected["revision"] = "10"
    expected["component_revisions"].update(project_rollup=10, flow=8)
    expected["presentation_context"]["native"].update(projection_revision="10", generated_at=binding["generated_at"],
        scope_status_flow_identity={**flow, "flow_projection_revision": "8", "flow_count": 3 + count_delta})
    assert changes["metadata"] == project_edit_metadata(expected)
    assert len(changes["upserts"]) == len(changes["before_nodes"]) == 8
    assert project_edit_metadata(packet) == before
    assert len(json.dumps(changes).encode()) < 8192
    for failure in ("missing", "project", "revision", "negative_count", "bool_delta", "time", "stale"):
        bad, target, delta = deepcopy(before), dict(binding), count_delta
        flow_node = bad[project_node_key("metadata", "presentation_context", "native", "scope_status_flow_identity")]
        if failure == "missing":
            bad.pop(next(iter(bad)))
        elif failure == "project":
            flow_node["value"]["authorized_project_ids"] = ["foreign"]
        elif failure == "revision":
            flow_node["value"]["flow_projection_revision"] = "6"
        elif failure == "negative_count":
            flow_node["value"]["flow_count"], delta = 0, -1
        elif failure == "bool_delta":
            delta = True
        elif failure == "time":
            target["generated_at"] = "2026-09-13T12:00:00"
        else:
            target["project_revision"] = 8
        with pytest.raises(ValueError):
            advance_project_edit_metadata(bad, target, project_id="project-1", record_count_delta=delta)


@pytest.mark.parametrize("action", ["update", "insert", "delete", "noop"])
def test_financial_content_node_changes_match_complete_root(action, monkeypatch):
    from costflow.services.flow_bucket_hash import bucket_id
    from costflow.services.project_bucket_hash import (
        prepare_project_bucket_patch,
        project_bucket_index,
        project_financial_node_changes,
        project_manifest_from_receipt,
    )

    before = {"project_id": "project-1", "output_revision": 1, "values": {
        "financial_by_cost_code": [{"cost_code": "01", "dynamic_cost": "10"}, {"cost_code": "02", "dynamic_cost": "20"}],
        "total": "30"}}
    after = deepcopy(before)
    if action == "update":
        after["values"]["financial_by_cost_code"][0]["dynamic_cost"], after["values"]["total"] = "11", "31"
    elif action == "insert":
        after["values"]["financial_by_cost_code"].append({"cost_code": "03", "dynamic_cost": "10"})
        after["values"]["total"] = "40"
    elif action == "delete":
        after["values"]["financial_by_cost_code"].pop()
        after["values"]["total"] = "10"
    packet = {"schema_version": "project_facts.v3", "org_id": "local", "project_id": "project-1", "revision": "1",
        "source_records": [], "leaves": [], "scope": {"project_financial_rows": [before]}}
    target = {**packet, "scope": {"project_financial_rows": [after]}}
    index = project_bucket_index(packet)
    changes = project_financial_node_changes(before, after)
    keys = [row["row_key"] for row in changes["upserts"]] + changes["deletes"]
    patch = prepare_project_bucket_patch(index.manifest(), org_id="local", project_id="project-1",
        buckets={bucket_id(key): dict(index.row_hashes(bucket_id(key))) for key in keys}, **changes)
    assert patch["target_manifest"] == project_bucket_index(target).manifest()
    changed = action != "noop"
    receipt = {"schema_version": "project_content_delta.v1", "root_schema": index.schema,
        "operation_id": "committed-edit", "base_publication_revision": 1,
        "base_delta_sequence": 4, "target_delta_sequence": 4 + int(changed),
        "base_root": index.root, "target_root": patch["target_manifest"]["root"],
        "changed_bucket_hashes": patch["changed_bucket_hashes"],
        "node_count": patch["target_manifest"]["row_count"], "rows_written": int(changed)}
    binding = {"org_id": "local", "project_id": "project-1", "operation_id": "committed-edit",
               "publication_revision": 1, "delta_sequence": 4}
    manifest = index.manifest()
    saved = deepcopy(manifest)
    assert project_manifest_from_receipt(receipt, manifest, **binding) == project_bucket_index(target).manifest()
    assert manifest == saved
    from costflow.services.project_fact_store import ProjectFactStore

    store = ProjectFactStore({**packet, "bucket_manifest": manifest})
    content_binding = {key: value for key, value in binding.items() if key not in {"org_id", "project_id"}}
    def no_full_content_scan(*args, **kwargs):
        raise AssertionError("incremental verification must not enumerate complete project content")
    with monkeypatch.context() as guard:
        guard.setattr("costflow.services.project_bucket_hash.project_content_nodes", no_full_content_scan)
        candidate_index = store.prepare_content_index(receipt, **content_binding, **changes)
        bad_changes = deepcopy(changes)
        bad_changes["upserts"].append({"row_key": "unexpected-node", "value": "Not committed"})
        with pytest.raises(ValueError):
            store.prepare_content_index(receipt, **content_binding, **bad_changes)
        if changes["before_nodes"]:
            bad_changes = deepcopy(changes)
            bad_changes["before_nodes"][0]["value"] = "Different base"
            with pytest.raises(ValueError):
                store.prepare_content_index(receipt, **content_binding, **bad_changes)
    assert candidate_index.manifest() == patch["target_manifest"]
    assert store.bucket_index.manifest() == saved
    for number in set(range(256)) - {bucket_id(key) for key in keys}:
        assert candidate_index.row_hashes(number) is store.bucket_index.row_hashes(number)
    for key, value in (("org_id", "foreign"), ("project_id", "foreign"), ("operation_id", "different-edit"),
                       ("publication_revision", 2), ("delta_sequence", 3), ("delta_sequence", True)):
        with pytest.raises(ValueError):
            project_manifest_from_receipt(receipt, manifest, **{**binding, key: value})
    for key, value in (("root_schema", "project_bucket_root.v1"), ("target_root", "f" * 64),
                       ("base_root", "f" * 64), ("node_count", receipt["node_count"] + 1),
                       ("target_delta_sequence", 8), ("base_delta_sequence", True), ("rows_written", -1),
                       ("changed_bucket_hashes", {"256": "a" * 64}),
                       ("changed_bucket_hashes", {"01": "a" * 64}),
                       ("changed_bucket_hashes", {1: "a" * 64}),
                       ("changed_bucket_hashes", {"1": "invalid"})):
        with pytest.raises(ValueError):
            project_manifest_from_receipt({**receipt, key: value}, manifest, **binding)
    bad_manifest = deepcopy(manifest)
    bad_manifest["bucket_hashes"][0] = "f" * 64
    with pytest.raises(ValueError):
        project_manifest_from_receipt(receipt, bad_manifest, **binding)
    if action == "noop":
        assert changes == {"before_nodes": [], "upserts": [], "deletes": []}


def test_comparison_content_nodes_preserve_exact_money_and_changed_membership():
    from decimal import Decimal

    from costflow.services.financial_ledger import comparison_content_hash
    from costflow.services.flow_bucket_hash import bucket_id
    from costflow.services.project_bucket_hash import (
        prepare_project_bucket_patch,
        project_bucket_index,
        project_comparison_node_changes,
    )

    row = {"row_kind": "flow", "row_id": "leaf-1", "status": "matched", "ledger_amount": "10.00",
           "flow_amount": "10.00", "line_refs": [], "project_names": [], "reason": ""}
    previous = [row, {**row, "row_id": "removed"}]
    target = [{**row, "status": "mismatch", "flow_amount": "10.01"}, {**row, "row_id": "added"}]
    before_hash, target_hash = comparison_content_hash(previous), comparison_content_hash(target)
    delta = {"base_hash": before_hash, "target_hash": target_hash, "upserts": target,
             "deletes": [{"row_kind": "flow", "row_id": "removed"}]}
    db_rows = [{**item, "ledger_amount": Decimal(item["ledger_amount"]), "flow_amount": Decimal(item["flow_amount"])}
               for item in previous]
    changes = project_comparison_node_changes(db_rows, delta)
    packet = {"schema_version": "project_facts.v3", "org_id": "local", "project_id": "project-1",
        "source_records": [], "leaves": [], "scope": {"project_financial_rows": [],
        "ledger_comparisons": previous, "ledger_comparison_hash": before_hash}}
    after = {**packet, "scope": {**packet["scope"], "ledger_comparisons": target, "ledger_comparison_hash": target_hash}}
    index = project_bucket_index(packet)
    keys = [row["row_key"] for row in changes["upserts"]] + changes["deletes"]
    patch = prepare_project_bucket_patch(index.manifest(), org_id="local", project_id="project-1",
        buckets={bucket_id(key): dict(index.row_hashes(bucket_id(key))) for key in keys}, **changes)
    assert patch["target_manifest"] == project_bucket_index(after).manifest()
    assert len(changes["before_nodes"]) == len(changes["upserts"]) == 3
    assert len(changes["deletes"]) == 1
    assert db_rows[0]["flow_amount"] == Decimal("10.00")


def test_compact_project_metadata_rebuilds_financial_and_status_identity_together():
    from costflow.services.project_facts import project_facts_v2, project_native_metadata
    from costflow.services.scope_status_summary import (
        build_scope_status_summary,
        validate_scope_status_summary,
    )

    scope, old, _ = _canonical_financial_fixture()
    context = deepcopy(old["presentation_context"])
    financial = context["native"]["financial_contract"]
    context["native"]["scope_status_summary"] = build_scope_status_summary(scope_key="project-1",
        authorized_project_ids=("project-1",), flow_identity={"scope_key": "project-1",
            "authorized_project_ids": ["project-1"], "flow_projection_revision": "7", "flow_count": 3},
        financial_contract=financial)
    packet = pack_project_facts(scope, org_id="local", project_id="project-1", revision=old["revision"],
        component_revisions=old["component_revisions"], presentation_context=context, canonical_financial_values=True)
    native = packet["presentation_context"]["native"]
    assert "financial_contract" not in native and "scope_status_summary" not in native
    assert project_native_metadata(packet) == context["native"]
    assert project_facts_v2(packet)["presentation_context"]["native"] == context["native"]
    values = packet["scope"]["project_financial_rows"][0]["values"]
    values["summary_dynamic_cost"] = 123.45
    values["financial_output_revision"] = 10
    updated = project_native_metadata(packet)
    assert updated["financial_contract"]["metrics"]["dynamic_cost"] == 123.45
    assert updated["financial_contract"]["project_revisions"] == {"project-1": 10}
    status = validate_scope_status_summary(updated["scope_status_summary"])
    assert status["financial_contract_content_hash"] == updated["financial_contract"]["content_hash"]
    assert status["flow_count"] == 3 and status["flow_projection_revision"] == "7"
    native["financial_contract"] = financial
    with pytest.raises(ReadModelUnavailable, match="ambiguous"):
        project_native_metadata(packet)


def _args(bundle):
    return dict(expected_hash=project_facts_content_hash(bundle), expected_org_id="local", expected_project_id="project-1")


def test_unknown_cost_leaf_groups_once_before_presenting_financial_facts():
    from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID
    from costflow.services.project_fact_views import _build_cost_code_rows
    from tests.test_contract_financial_rollup import _flow, _load

    scope, _ = _fixture()
    original = dict(scope["flows"][0])
    original.update(cost_code="01-10-9999", recognized_cost_code="01-10-9999",
                    flow_cost_code="01-10-9999", split_amount=575, flow_amount=575)
    scope["flows"] = [original]
    facts = _load(flows=[_flow(575, code="01-10-9999")])
    scope["facts"] = {row["cost_code"]: row for row in facts.cost_codes}
    scope["entries"] = {code: {"code": code, "level": level, "description": "Scope"}
                        for code, level in (("01-00-0000", 1), ("01-10-0000", 2),
                                            ("01-10-0010", 3))}
    scope["cost_code_rows"] = list(scope["entries"].values())
    rows = _build_cost_code_rows(scope)
    headers = [row for row in rows if row["values"]["is_group"]]
    unknown = [row for row in headers if row["group_key"] == UNCATEGORIZED_COST_CODE_BUCKET_ID]
    assert len(unknown) == 1
    assert float(unknown[0]["values"]["subject_incurred_dynamic_cost"]) == 575
    details = [row for row in rows if not row["values"]["is_group"]]
    assert len(details) == 1
    assert details[0]["values"]["parent_row_key"] == unknown[0]["row_key"]
    assert details[0]["values"]["flow_cost_code"] == "01-10-9999"
    assert scope["flows"][0] == original


@pytest.mark.parametrize("canonical", [False, True])
def test_project_fact_byte_decode_keeps_full_validation_and_legacy_hash_fallback(monkeypatch, canonical):
    import hashlib

    import costflow.services.project_facts as module

    _, bundle = _fixture()
    bundle["profile"] = {"note": "中文\n", "ratio": 1.0}
    kwargs = _args(bundle)
    text = json.dumps(bundle, ensure_ascii=not canonical, sort_keys=canonical,
                      separators=(",", ":") if canonical else None)
    if not canonical:
        text = text.replace('"ratio": 1.0', '"ratio": 1e0, "ratio": 1.000')
    raw = text.encode()
    expected = unpack_project_facts(bundle, **kwargs)
    original = module.project_facts_content_hash
    calls = []

    def counted(payload):
        calls.append(True)
        return original(payload)

    monkeypatch.setattr(module, "project_facts_content_hash", counted)
    facts, scope, proven = module.decode_project_facts(raw, **kwargs)
    assert facts == bundle and scope == expected and proven is canonical
    assert len(calls) == (0 if canonical else 1)
    assert (hashlib.sha256(raw).hexdigest() == kwargs["expected_hash"]) is canonical


@pytest.mark.parametrize("corruption", ["schema", "assembler", "org", "project", "leaf_project", "leaf_index",
                                        "leaf_duplicate", "source_field", "override_duplicate", "dict_duplicate"])
def test_canonical_byte_hash_never_bypasses_project_fact_structure_or_authority(corruption):
    import hashlib

    from costflow.services.project_facts import decode_project_facts

    _, bundle = _fixture()
    if corruption in {"schema", "assembler", "org", "project"}:
        key = {"schema": "schema_version", "assembler": "assembler_version", "org": "org_id", "project": "project_id"}[corruption]
        bundle[key] = "foreign"
    elif corruption == "leaf_project":
        bundle["leaves"][0].update(project_id="foreign", recognized_project_id="foreign")
    elif corruption == "leaf_index":
        bundle["leaves"][0]["source_index"] = True
    elif corruption == "leaf_duplicate":
        bundle["leaves"].append(dict(bundle["leaves"][0]))
    elif corruption == "source_field":
        bundle["leaves"][0]["flow_amount"] = 999
    elif corruption == "override_duplicate":
        bundle["scope"]["cost_code_override_revisions"] = [{"cost_code": "01", "field_key": "x", "revision": 1}] * 2
    else:
        bundle["scope"]["cost_code_rows"].append(dict(bundle["scope"]["cost_code_rows"][0]))
    raw = json.dumps(bundle, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    with pytest.raises(ReadModelUnavailable):
        decode_project_facts(raw, expected_hash=hashlib.sha256(raw).hexdigest(),
                             expected_org_id="local", expected_project_id="project-1")


def test_project_fact_decode_rejects_changed_content_even_with_valid_json():
    from costflow.services.project_facts import decode_project_facts

    _, bundle = _fixture()
    kwargs = _args(bundle)
    bundle["leaves"][0]["split_amount"] = 919
    with pytest.raises(ReadModelUnavailable, match="content hash"):
        decode_project_facts(json.dumps(bundle).encode(), **kwargs)


@pytest.mark.parametrize("spelling", ["NaN", "Infinity", "1e999", '"\\ud800"'])
def test_project_fact_byte_proof_still_rejects_invalid_json_scalars(spelling):
    import hashlib

    from costflow.services.project_facts import decode_project_facts

    _, bundle = _fixture()
    bundle["profile"] = {"bad": "replace-this-token"}
    raw = json.dumps(bundle, sort_keys=True, separators=(",", ":")).replace('"replace-this-token"', spelling).encode()
    with pytest.raises((ValueError, UnicodeEncodeError)):
        decode_project_facts(raw, expected_hash=hashlib.sha256(raw).hexdigest(),
                             expected_org_id="local", expected_project_id="project-1")


def test_project_fact_pack_preserves_leaf_fields_and_occ_without_duplicate_sources():
    scope, bundle = _fixture()
    unpacked = unpack_project_facts(bundle, **_args(bundle))
    assert unpacked["flows"] == json.loads(json.dumps(scope["flows"], default=str))
    assert unpacked["facts"] == json.loads(json.dumps(scope["facts"], default=str))
    assert unpacked["cost_code_override_revisions"] == scope["cost_code_override_revisions"]
    assert len(bundle["source_records"]) == len({(row["source_key"], row["record_key"]) for row in scope["flows"]})
    assert len(bundle["leaves"]) == len(scope["flows"])
    assert all("flow_details" not in row and "flow_cost_code" not in row for row in bundle["leaves"])
    assert "entries" not in bundle["scope"]
    assert all("financial_by_cost_code" not in row["values"] for row in bundle["scope"]["project_financial_rows"])
    assert "project-2" not in {row["project_id"] for row in bundle["scope"]["project_master_rows"]}


def test_effective_leaf_values_survive_shared_source_packing_and_legacy_reads():
    scope, original = _fixture()
    first = scope["flows"][0]
    sibling = next(row for row in scope["flows"][1:] if row["record_key"] == first["record_key"])
    first.update(remark="", include_in_dynamic="no", vendor_name="", vendor_state="user")
    sibling.update(remark="Sibling", include_in_dynamic="yes", vendor_name="Vendor", vendor_state="auto")
    bundle = pack_project_facts(scope, org_id="local", project_id="project-1", revision=9,
                               component_revisions=original["component_revisions"])
    assert bundle["schema_version"] == "project_facts.v2"
    assert unpack_project_facts(bundle, **_args(bundle))["flows"] == json.loads(json.dumps(scope["flows"], default=str))
    assert all("remark" not in source for source in bundle["source_records"])
    # A real v1 layout stores effective values once on the shared source.
    legacy = deepcopy(original)
    legacy["schema_version"] = "project_facts.v1"
    from costflow.services.project_facts import _LEAF_VALUE_FIELDS
    for leaf in legacy["leaves"]:
        for key in _LEAF_VALUE_FIELDS.intersection(leaf):
            legacy["source_records"][leaf["source_index"]][key] = leaf.pop(key)
    assert len(unpack_project_facts(legacy, **_args(legacy))["flows"]) == len(original["leaves"])


@pytest.mark.parametrize("view", ["cost_code", "fee_category"])
@pytest.mark.parametrize("reverse", [False, True])
def test_excluding_one_leaf_keeps_included_sibling_in_project_details(view, reverse):
    from costflow.services.project_fact_views import _p1_presenter_rows

    scope, _ = _fixture()
    first = scope["flows"][0]
    sibling = next(row for row in scope["flows"][1:] if row["record_key"] == first["record_key"])
    first["include_in_dynamic"] = "no"
    sibling["include_in_dynamic"] = "yes"
    scope["flows"] = [sibling, first] if reverse else [first, sibling]
    original = deepcopy(scope["flows"])
    rows, _ = _p1_presenter_rows(scope, view_key=view)
    expected, _ = _p1_presenter_rows({**scope, "flows": [sibling]}, view_key=view)
    assert rows == expected and rows
    if view == "cost_code":
        ids = {row.row_id for row in rows}
        assert sibling["row_id"] in ids
        assert first["row_id"] not in ids
    assert scope["flows"] == original


def test_v1_compatibility_restores_record_values_without_changing_source_or_leaf_identity():
    from costflow.services.project_facts import legacy_project_facts

    scope, bundle = _fixture()
    compatible = legacy_project_facts(bundle)
    assert compatible["schema_version"] == "project_facts.v1"
    assert unpack_project_facts(compatible, **_args(compatible))["flows"] == (
        json.loads(json.dumps(scope["flows"], default=str)))
    assert bundle["schema_version"] == "project_facts.v2"
    assert project_facts_content_hash(compatible) != project_facts_content_hash(bundle)


@pytest.mark.parametrize("change", [{"include_in_dynamic": "no"}, {"remark": "leaf only"},
                                   {"vendor_name": "", "vendor_state": "user"}])
def test_v1_read_rejects_leaf_semantics_its_released_assembler_cannot_render(change):
    from costflow.services.project_facts import legacy_project_facts

    _, bundle = _fixture()
    bundle["leaves"][0].update(change)
    with pytest.raises(ReadModelUnavailable, match="newer CostFlow") as failure:
        legacy_project_facts(bundle)
    assert failure.value.code == "client_update_required"


def test_conflicting_source_text_is_rejected_instead_of_silently_deduplicated():
    scope, bundle = _fixture()
    identity = scope["flows"][0]["record_key"]
    sibling = next(row for row in scope["flows"][1:] if row["record_key"] == identity)
    sibling["flow_details"] = "different source text"
    with pytest.raises(ReadModelUnavailable, match="source fields disagree"):
        pack_project_facts(scope, org_id="local", project_id="project-1", revision=9,
                           component_revisions=bundle["component_revisions"])


def test_pack_freezes_database_values_and_keeps_nested_inputs_independent():
    from datetime import UTC, datetime, timedelta, timezone
    from decimal import Decimal

    stamp = datetime(2026, 9, 8, 20, tzinfo=timezone(timedelta(hours=8)))
    nested = {"amount": Decimal("1.2300"), "at": stamp, "notes": ["raw source"]}
    financial = {"project_id": "project-1", "output_revision": 1,
                 "values": {"nested": nested, "financial_by_cost_code": {"01": nested}}}
    scope = {"project_ids": ("project-1",), "flows": [], "facts": {"01": nested},
             "project_financial_rows": [financial], "cost_code_rows": [{"code": "01", "extra": nested}],
             "project_master_rows": [{"project_id": "project-1", "raw_json": nested}]}
    before = deepcopy(scope)
    authority = {"cost_code": {"scope:01": {"field_mutations": {"incurred": {"expected_revision": "7"}}}}}
    bundle = pack_project_facts(scope, org_id="local", project_id="project-1", revision=9,
                               component_revisions={"project_rollup": 9}, authority=authority)
    assert scope == before
    frozen = {"amount": "1.2300", "at": stamp.astimezone(UTC).isoformat(), "notes": ["raw source"]}
    assert bundle["scope"]["facts"]["01"] == frozen
    assert bundle["scope"]["project_financial_rows"][0]["values"] == {"nested": frozen}
    nested["notes"].append("later input edit")
    authority["cost_code"]["scope:01"]["field_mutations"]["incurred"]["expected_revision"] = "8"
    assert bundle["scope"]["facts"]["01"] == frozen
    assert bundle["authority"]["cost_code"]["scope:01"]["field_mutations"]["incurred"]["expected_revision"] == "7"
    bundle["scope"]["project_master_rows"][0]["raw_json"]["notes"].clear()
    assert nested["notes"] == ["raw source", "later input edit"]
    assert "financial_by_cost_code" in financial["values"]


@pytest.mark.parametrize("changed", ["content", "project", "schema", "assembler", "reference"])
def test_project_fact_identity_is_checked_before_render(changed):
    _, original = _fixture()
    bundle = deepcopy(original)
    args = _args(bundle)
    if changed == "content":
        bundle["leaves"][0]["split_amount"] = 999
    elif changed == "project":
        args["expected_project_id"] = "project-2"
    elif changed == "schema":
        bundle["schema_version"] = "project_facts.v999"
    elif changed == "assembler":
        bundle["assembler_version"] = "project_fact_views.v999"
    else:
        bundle["leaves"][0]["source_index"] = 9999
        args["expected_hash"] = project_facts_content_hash(bundle)
    with pytest.raises(ReadModelUnavailable):
        build_project_view_native(bundle, "cost_code", **args)


@pytest.mark.parametrize("view", ["cost_code", "fee_category", "supplier", "cost_summary_detail"])
def test_local_project_render_preserves_existing_normalized_rows_and_edit_authority(view, qapp):
    _, bundle = _fixture()
    native = build_project_view_native(bundle, view, **_args(bundle))
    expected = normalize_runtime_snapshot(view, native)
    fields = ("entity_type", "entity_id", "row_revision", "field_revisions", "editable_fields", "field_mutations", "row_actions")
    bundle["authority"][view] = {
        row["row_key"]: {**{key: row[key] for key in fields},
                         "binding_values": {key: value for key, value in row["values"].items()
                                            if key.startswith("_contract_")}}
        for row in expected["rows"]
    }
    actual = materialize_project_view(bundle, view, **_args(bundle))
    assert actual["rows"] == expected["rows"]
    assert actual["total_count"] == expected["total_count"]
    assert actual["state"] == expected["state"]
    assert actual["state"] == "ready"
    assert actual["missing_requirements"] == expected["missing_requirements"]
    assert actual["source_authority"]["content_hash"] == project_facts_content_hash(bundle)
    assert actual["source_authority"]["assembler_version"] == "project_fact_views.v1"
    scope = SimpleNamespace(account_id="user-1", org_id="local", project_id="project-1", view_key=view)
    envelope = SimpleNamespace(manifest=SimpleNamespace(scope=scope, revision="9", event_sequence=1,
                                                       content_hash=canonical_snapshot_content_hash(actual)), payload=actual,
                               source_manifest=SimpleNamespace(scope=SimpleNamespace(account_id="user-1", org_id="local",
                                    project_id="project-1", view_key="project_facts"), revision="9", event_sequence=1,
                                    content_hash=project_facts_content_hash(bundle)))
    snapshot = validate_view_snapshot(envelope, expected_scope=scope)
    mode = ViewMode(view)
    rows, _, _ = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(SimpleNamespace(_v2_hidden_keys=set()), snapshot, mode)
    widget = Grid()
    try:
        widget.set_view_mode(mode)
        widget.set_rows(rows)
        widget.resize(1100, 500)
        widget.show()
        qapp.processEvents()
        assert widget.isVisible()
        assert widget.model().rowCount() == len(rows)
        assert len(rows) == len(actual["rows"])
        visible_key = {"cost_code": "cc_code", "fee_category": "fee_category",
                       "supplier": "supplier_name", "cost_summary_detail": "csd_code"}[view]
        column_index = next(index for index, column in enumerate(widget.model().columns()) if column.key == visible_key)
        assert any(str(widget.model().index(index, column_index).data() or "") for index in range(len(rows)))
    finally:
        widget.close()
        widget.deleteLater()
        qapp.processEvents()


def test_missing_server_edit_authority_fails_instead_of_inventing_mutations(qapp):
    _, bundle = _fixture()
    with pytest.raises(ReadModelUnavailable, match="edit authority"):
        materialize_project_view(bundle, "cost_code", **_args(bundle))


def test_display_code_alias_preserves_the_published_leaf_edit_authority(qapp):
    from business_api.project_facts_publication import _authority

    scope, bundle = _fixture()
    flow = scope["flows"][0]
    canonical = flow["scope_cost_code"]
    alias = canonical + " Material"
    flow["scope_cost_code"] = alias
    flow["recognized_cost_code"] = alias
    native = {**bundle["presentation_context"]["native"], "project_id": "project-1",
              "project_ids": ["project-1"], "projection_revision": "9"}
    authority = _authority(scope, native=native, masters=[], candidates={})
    bundle = pack_project_facts(scope, org_id="local", project_id="project-1", revision=9,
                                component_revisions=bundle["component_revisions"],
                                authority=authority, presentation_context={"native": native})
    stable = ":".join(str(flow[key]) for key in ("source_key", "record_key", "row_id"))
    source_key = f"detail:{alias}:{stable}"
    display_key = f"detail:{canonical}:{stable}"
    assert source_key in authority["cost_code"] and display_key not in authority["cost_code"]
    actual = materialize_project_view(bundle, "cost_code", **_args(bundle))
    row = next(item for item in actual["rows"] if item["row_key"] == display_key)
    assert row["field_mutations"] == authority["cost_code"][source_key]["field_mutations"]
    assert row["field_revisions"] == authority["cost_code"][source_key]["field_revisions"]
    assert row["entity_id"] == authority["cost_code"][source_key]["entity_id"]
    assert actual["state"] == "ready"
    # No descriptor for a different source record or split may be borrowed.
    bundle["authority"]["cost_code"].pop(source_key)
    with pytest.raises(ReadModelUnavailable, match="edit authority"):
        materialize_project_view(bundle, "cost_code", **_args(bundle))


def test_subject_off_process_contract_uses_same_assignment_as_source_view(qapp):
    from business_api.project_facts_publication import _authority

    scope, original = _fixture()
    flow = scope["flows"][0]
    contract = {"id": "contract-1", "name": "Plumbing", "label": "Plumbing agreement",
                "vendor": "Supplier", "total_amount": 1000, "resolved": True,
                "project_id": "project-1", "lines": []}
    flow.update(source_key="off_process_cost", record_key="cost-1", record_id=901,
                row_id="offproc-cost-1", is_off_process=True, off_process_id="cost-1",
                row_revision=7, contract_ids=["contract-1"], attributed_contract_entries=[contract])
    candidates = {"contract_ledger": {"state": "ready", "revision": "9", "entries": [contract]}}
    native = {**original["presentation_context"]["native"], "project_id": "project-1",
              "project_ids": ["project-1"], "projection_revision": "9"}
    authority = _authority(scope, native=native, masters=[], candidates=candidates)
    bundle = pack_project_facts(scope, org_id="local", project_id="project-1", revision=9,
                                component_revisions=original["component_revisions"], authority=authority,
                                presentation_context={"native": native, "candidate_sources": candidates})
    subject = materialize_project_view(bundle, "cost_code", **_args(bundle))
    row = next(item for item in subject["rows"] if item["values"].get("off_process_id") == "cost-1")
    subject_edit = row["field_mutations"]["attributed_contract"]
    source = normalize_runtime_snapshot("off_process_cost", {"source_complete": True, "rows": [{
        "id": "cost-1", "project_id": "project-1", "revision": 7,
        "cost_code": flow["recognized_cost_code"], "contract_ids": ["contract-1"],
        "attributed_contract_entries": [contract],
    }]}, candidate_sources={"contract_ledger": candidates["contract_ledger"]})
    source_row = source["rows"][0]
    source_edit = source_row["field_mutations"]["op_attributed_contract"]
    for key in ("entity_type", "entity_id", "operation", "expected_revision", "payload"):
        assert subject_edit[key] == source_edit[key]
    assert subject_edit["entity_type"] == "off_process_cost"
    assert subject_edit["entity_id"] == "cost-1" and subject_edit["expected_revision"] == 7
    assert subject_edit["payload"]["field_key"] == "contract_ids"
    assert row["values"]["attributed_contract"] == source_row["values"]["op_attributed_contract"]
    options = subject["candidate_sources"][subject_edit["options_source"]]["options"]
    assert [option["value"] for option in options] == ["contract-1"]


@pytest.mark.parametrize("view", ["cost_code", "supplier"])
def test_published_allocation_basis_is_derived_only_after_facts_verification(view):
    _scope, _old, packet = _canonical_financial_fixture()
    baseline = build_project_view_native(packet, view, expected_hash=project_facts_content_hash(packet),
        expected_org_id="local", expected_project_id="project-1")
    leaf = packet["leaves"][0]
    allocation = {"source_item_id": "original-item", "project_id": "project-1",
        "code": leaf["recognized_cost_code"], "amount_minor": int(leaf["split_amount"] * 100),
        "contract_id": "published-contract", "contract_line_ids": ["published-real-line"],
        "basis": "exact_cost_code", "assumed_average": False}
    leaf.update(projection_split_basis="source_contract_change_order_conflict",
        warning_flags=["source_contract_change_order_conflict", "keep_original_warning"],
        contract_allocation={**allocation, "source_work": {"source_item_id": "original-item", "description": "work"}},
        contract_ids_json=json.dumps(["published-contract"]), contract_ids=["published-contract"],
        contract_allocations_json=json.dumps([allocation], ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    before = deepcopy(packet)
    expected_hash = project_facts_content_hash(packet)
    native = build_project_view_native(packet, view, expected_hash=expected_hash,
        expected_org_id="local", expected_project_id="project-1")
    values = [row["values"] for row in native["rows"] if row["values"].get("row_id") == leaf["row_id"]]
    if view == "supplier":
        # Supplier is a summary-only view; do not invent a new detail column.
        assert native["rows"] == baseline["rows"]
    else:
        assert values and all(value["split_basis"] == "exact_cost_code" for value in values)
    assert packet == before
    assert project_facts_content_hash(packet) == expected_hash
    assert native["projection_revision"] == before["revision"]
    assert native["financial_contract"] == baseline["financial_contract"]
    # A view must not accept a repaired label as a substitute for original hash verification.
    packet["leaves"][0]["split_amount"] += 1
    with pytest.raises(ReadModelUnavailable, match="content hash"):
        build_project_view_native(packet, view, expected_hash=expected_hash,
            expected_org_id="local", expected_project_id="project-1")


def _original_name_payment_packet(project, *, names=None, payment_projects=None):
    projects = [project] if payment_projects is None else payment_projects
    return pack_project_facts({"project_ids": (project,), "flows": [{
        "source_key": "speed_lark", "record_key": "manual-source", "row_id": "manual-leaf",
        "project_id": project, "project_name": project.removeprefix("raw:"),
        "recognized_project_id": "", "recognized_project_state": "unmatched",
        "flow_project": "Different original source project", "is_user_modified": True,
        "split_amount": 10,
    }], "project_financial_rows": [{"project_id": project, "output_revision": 54,
                                     "values": {"summary_incurred_cost": 10}}]},
        org_id="local", project_id=project, revision=54, component_revisions={"project_rollup": 54},
        payment_facts={"schema_version": "project_payment_facts.v1", "project_ids": projects,
            "events": [[projects[0], "32-00-0000", "2026-09-18", 10]],
            "context": {"project_names": {} if names is None else names,
                "desc_by_code": {}, "combined_by_code": {}, "all_codes": [],
                "amounts_by_project": {project: {}}, "budget_total_by_project": {project: 0},
                "amount_cost_code_keys_by_project": {project: {}},
                "incurred_total_by_project": {project: 10}}})


@pytest.mark.parametrize("project", ["raw:125 Kirk Ave.", "raw:125 Kirk Ave", "raw:345 Morse"])
def test_payment_original_name_label_is_derived_after_verification_without_fact_changes(project):
    from costflow.services.project_fact_payment import (
        payment_widget_from_facts,
        project_payment_facts,
    )

    packet = _original_name_payment_packet(project)
    original, expected_hash = deepcopy(packet), project_facts_content_hash(packet)
    prior_widget = payment_widget_from_facts(project_payment_facts(packet))
    native = build_project_view_native(packet, "payment", expected_hash=expected_hash,
        expected_org_id="local", expected_project_id=project)
    assert native["widget_payload"] == {**prior_widget, "project_names": {project: project[4:]}}
    displayed = materialize_project_view(packet, "payment", expected_hash=expected_hash,
        expected_org_id="local", expected_project_id=project)
    assert displayed["state"] == "ready"
    assert not displayed["missing_requirements"]
    assert native["projection_revision"] == "54" and native["component_revisions"] == {"project_rollup": 54}
    assert packet == original and project_facts_content_hash(packet) == expected_hash
    assert packet["payment_facts"]["context"]["project_names"] == {}
    for invalid in ({"expected_hash": "invalid"}, {"expected_org_id": "other"},
                    {"expected_project_id": project + "."}):
        args = {"expected_hash": expected_hash, "expected_org_id": "local", "expected_project_id": project, **invalid}
        with pytest.raises(ReadModelUnavailable):
            build_project_view_native(packet, "payment", **args)


@pytest.mark.parametrize(("project", "names", "payment_projects", "expected_names", "missing"), [
    ("S0118", {}, None, {}, "widget.project_coverage"),
    ("raw:", {}, None, {}, "widget.project_coverage"),
    ("raw:125 Kirk Ave.", [], None, [], "widget.project_names.type"),
    ("raw:125 Kirk Ave.", {}, ["raw:125 Kirk Ave"], {}, "widget.project_coverage"),
    ("raw:125 Kirk Ave.", {"raw:125 Kirk Ave": "Retained other bucket"}, None,
     {"raw:125 Kirk Ave": "Retained other bucket", "raw:125 Kirk Ave.": "125 Kirk Ave."}, "widget.project_coverage"),
    ("raw:125 Kirk Ave.", {"raw:125 Kirk Ave.": "Retained label"}, None,
     {"raw:125 Kirk Ave.": "Retained label"}, None),
])
def test_payment_original_name_fallback_does_not_relax_coverage_or_replace_labels(
        project, names, payment_projects, expected_names, missing):
    packet = _original_name_payment_packet(project, names=names, payment_projects=payment_projects)
    original = deepcopy(packet)
    native = build_project_view_native(packet, "payment", expected_hash=project_facts_content_hash(packet),
        expected_org_id="local", expected_project_id=project)
    assert native["widget_payload"]["project_names"] == expected_names
    displayed = materialize_project_view(packet, "payment", expected_hash=project_facts_content_hash(packet),
        expected_org_id="local", expected_project_id=project)
    if missing:
        assert displayed["state"] == "incomplete" and missing in displayed["missing_requirements"]
    else:
        assert displayed["state"] == "ready"
    assert packet == original
