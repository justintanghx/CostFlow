from copy import deepcopy

import pytest

from business_api.runtime_snapshots import runtime_row_authority
from costflow.services.flow_bucket_hash import (
    SCHEMA,
    TEMPLATE_ROW_SCHEMA,
    FlowBucketIndex,
    _TemplateRowHasher,
    bucket_id,
    prepare_flow_bucket_patch,
    row_content_hash,
)
from costflow.services.flow_row_store import (
    FlowEditBindings,
    FlowRowStore,
    FlowValueDict,
    freeze_flow_value,
    thaw_flow_value,
)


def _row(identity="leaf-1"):
    values = {"row_id": identity, "record_id": 1, "recognized_project_id": "project-a",
              "split_amount": 1.25, "raw_amount": "-1.20", "raw_payee": "原收款方",
              "_contract_allocation_selection": True, "allocation_assignment_revision": 2}
    raw = {"row_id": identity, "row_revision": 3}
    return {"row_key": identity, "values": values,
            **runtime_row_authority("flow", raw, values, {}, row_key=identity, flow_edit_templates={})}


def _context(revision="1"):
    return {"schema": SCHEMA, "scope_key": "project-a", "view_key": "flow", "revision": revision,
            "payload_metadata": {}, "row_hash_schema": TEMPLATE_ROW_SCHEMA}


@pytest.mark.parametrize("change", ["replace", "insert", "delete", "metadata"])
def test_template_full_index_and_both_delta_paths_agree_without_full_rebuild(monkeypatch, change):
    base = FlowRowStore(_context(), [_row(), _row("leaf-2")])
    replacement = thaw_flow_value(base[0])
    replacement["values"]["split_amount"] = 1e-7
    replacement["field_mutations"]["remark"]["expected_revision"] += 1
    upserts = [replacement] if change == "replace" else [_row("leaf-3")] if change == "insert" else []
    deletes = [base[0]["row_key"]] if change == "delete" else []
    before = [thaw_flow_value(base[0])] if change in {"replace", "delete"} else []
    excluded = {*deletes, *(row["row_key"] for row in upserts)}
    expected = FlowRowStore(_context("2"), [row for row in base if row["row_key"] not in excluded] + upserts)
    touched = {bucket_id(key) for key in excluded}
    buckets = {number: dict(base.bucket_index.row_hashes(number)) for number in touched}
    previous = deepcopy(buckets)

    def no_full_index(*args, **kwargs):
        raise AssertionError("delta rebuilt the complete index")

    with monkeypatch.context() as guard:
        guard.setattr(FlowBucketIndex, "__init__", no_full_index)
        patch = prepare_flow_bucket_patch(base.bucket_index.manifest(), base_context=base.context,
            target_context=expected.context, buckets=buckets, before_rows=before, upserts=upserts, deletes=deletes)
        candidate = base.prepare_delta(base_root=base.bucket_index.root, target_context=expected.context,
            target_root=patch["target_manifest"]["root"],
            changed_bucket_hashes={int(key): value for key, value in patch["changed_bucket_hashes"].items()},
            upserts=upserts, deletes=deletes)
    assert candidate.bucket_index.manifest() == expected.bucket_index.manifest() == patch["target_manifest"]
    assert candidate.bucket_index.row_content_hash == expected.bucket_index.row_content_hash
    assert buckets == previous
    assert base[0]["values"]["split_amount"] == 1.25


@pytest.mark.parametrize("field", ["operation", "entity_id", "expected_revision", "options_source",
                                   "unknown_permission", "variable_project", "payload_field"])
def test_template_commitment_covers_every_edit_binding_component(field):
    row = _row()
    expanded = thaw_flow_value(row)
    initial = FlowBucketIndex(_context(), [row])
    assert FlowBucketIndex(_context(), [expanded]).manifest() == initial.manifest()
    descriptor = expanded["field_mutations"]["remark"]
    if field == "variable_project":
        descriptor["payload"]["project_id"] = "project-b"
    elif field == "payload_field":
        descriptor["payload"]["field_key"] = "another-field"
    elif field == "expected_revision":
        descriptor[field] += 1
    else:
        descriptor[field] = "changed"
    assert FlowBucketIndex(_context(), [expanded]).root != initial.root


@pytest.mark.parametrize("field", ["values", "row_revision", "editable_fields", "field_revisions",
                                   "row_actions", "unknown_top_level"])
def test_template_commitment_retains_all_non_route_fields(field):
    row = _row()
    changed = thaw_flow_value(row)
    changed[field] = {"changed": [-0.0, 1e20, "原始值"]}
    assert FlowBucketIndex(_context(), [changed]).root != FlowBucketIndex(_context(), [row]).root


@pytest.mark.parametrize("field,value", [("raw_amount", "1.20"), ("raw_payee", "另一个收款方")])
def test_template_commitment_binds_raw_amount_sign_and_payee(field, value):
    row = _row()
    changed = thaw_flow_value(row)
    changed["values"][field] = value
    assert FlowBucketIndex(_context(), [changed]).root != FlowBucketIndex(_context(), [row]).root


def test_template_commitment_distinguishes_missing_null_mapping_and_raw_routes():
    row = _row()
    variants = []
    for value in (None, {}, [], {"remark": None}, {"remark": {}}, {"remark": {"payload": {}}}):
        variants.append({**row, "field_mutations": value})
    variants.append({key: value for key, value in row.items() if key != "field_mutations"})
    assert len({FlowBucketIndex(_context(), [value]).root for value in variants}) == len(variants)


@pytest.mark.parametrize("fault", ["target_legacy", "target_unknown", "manifest_missing", "manifest_unknown"])
def test_template_patch_rejects_algorithm_changes_and_unbound_manifest(fault):
    base = FlowRowStore(_context(), [_row()])
    target, manifest = _context("2"), base.bucket_index.manifest()
    if fault.startswith("target"):
        target["row_hash_schema"] = "" if fault == "target_legacy" else "future-unknown"
        with pytest.raises(ValueError, match="schema"):
            base.bucket_index.changed(context=target)
    elif fault == "manifest_missing":
        manifest.pop("row_hash_schema")
    else:
        manifest["row_hash_schema"] = "future-unknown"
    with pytest.raises(ValueError, match="schema"):
        prepare_flow_bucket_patch(manifest, base_context=base.context, target_context=target,
                                  buckets={}, before_rows=[])


def test_legacy_manifest_stays_unchanged_and_new_row_checksum_has_separate_domain():
    context = {key: value for key, value in _context().items() if key != "row_hash_schema"}
    legacy = FlowBucketIndex(context, [_row()])
    assert set(legacy.manifest()) == {"schema", "root", "row_count", "context_hash", "bucket_hashes"}
    new = FlowBucketIndex(_context(), [_row()])
    assert new.manifest()["row_hash_schema"] == TEMPLATE_ROW_SCHEMA
    assert new.root != legacy.root
    assert row_content_hash(new.manifest()) != row_content_hash({key: value for key, value in new.manifest().items()
                                                               if key != "row_hash_schema"})


def test_template_hash_cache_is_bounded_and_does_not_trust_mutable_children():
    hasher = _TemplateRowHasher()
    for number in range(300):
        template = freeze_flow_value({"descriptor": {"operation": str(number)}, "payload": {}})
        hasher.hash({"row_key": "row", "field_mutations": FlowEditBindings({"x": (template, "id", 1, {})})})
    assert len(hasher.templates) == 256
    for outer in (dict, FlowValueDict):
        hasher = _TemplateRowHasher()
        template = outer({"descriptor": {"operation": "old"}, "payload": {}})
        row = {"row_key": "row", "field_mutations": FlowEditBindings({"x": (template, "id", 1, {})})}
        before = hasher.hash(row)
        assert not hasher.templates
        template["descriptor"]["operation"] = "changed"
        assert hasher.hash(row) != before


def test_nonstandard_template_partition_still_matches_expanded_descriptor():
    template = freeze_flow_value({"descriptor": {"operation": "edit", "entity_id": "overridden"},
                                  "payload": {"field_key": "old", "extra": "base"}})
    bindings = FlowEditBindings({"remark": (template, "actual", 2, freeze_flow_value({"field_key": "new", "extra": "variable"}))})
    row = {"row_key": "row", "field_mutations": bindings}
    assert _TemplateRowHasher().hash(row) == _TemplateRowHasher().hash(thaw_flow_value(row))


def test_template_hash_preserves_json_scalar_types_in_static_and_variable_parts():
    hasher = _TemplateRowHasher()
    digests = []
    for value in (-0.0, 0.0, False, 0, "0", 1e-7, "中文\n😀"):
        template = freeze_flow_value({"descriptor": {"operation": "edit", "future_binding": value},
                                      "payload": {"field_key": "remark"}})
        row = {"row_key": "row", "field_mutations": FlowEditBindings({
            "remark": (template, "id", 2, freeze_flow_value({"future_variable": value}))})}
        digest = hasher.hash(row)
        assert digest == hasher.hash(thaw_flow_value(row))
        digests.append(digest)
    assert len(set(digests)) == len(digests)


def test_template_patch_rejects_changed_authority_before_image():
    base = FlowRowStore(_context(), [_row()])
    before = thaw_flow_value(base[0])
    before["field_mutations"]["remark"]["operation"] = "forged-route"
    number = bucket_id(before["row_key"])
    buckets = {number: dict(base.bucket_index.row_hashes(number))}
    original = deepcopy(buckets)
    with pytest.raises(ValueError, match="before-image"):
        prepare_flow_bucket_patch(base.bucket_index.manifest(), base_context=base.context,
            target_context=_context("2"), buckets=buckets, before_rows=[before], upserts=[_row()])
    assert buckets == original


def test_template_footer_context_binds_the_same_versioned_row_checksum():
    from costflow.services.flow_bucket_hash import (
        CONTEXT_SCHEMA,
        TEMPLATE_ROWS_SCHEMA,
        bind_compact_flow_patch_context,
    )

    context = _context()
    context["payload_metadata"] = {"content_context_schema": CONTEXT_SCHEMA,
        "presentation": {"metadata": {"authoritative_footer": {
            "schema_version": "flow_footer.bucket.v1", "row_content_hash_schema": TEMPLATE_ROWS_SCHEMA}}}}
    rows = [_row()]
    index = FlowBucketIndex(context, rows)
    updated, manifest = bind_compact_flow_patch_context(context, index.manifest())
    assert FlowBucketIndex(updated, rows).manifest() == manifest
    footer = updated["payload_metadata"]["presentation"]["metadata"]["authoritative_footer"]
    assert footer["result_content_hash"] == index.row_content_hash
    tampered = {**index.manifest(), "row_hash_schema": ""}
    with pytest.raises(ValueError, match="schema"):
        bind_compact_flow_patch_context(context, tampered)
