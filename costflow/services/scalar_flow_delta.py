"""Verify and assemble scalar FLOW successors over a complete local baseline."""

import re
from dataclasses import dataclass, replace

from .flow_bucket_hash import (
    _CONTEXT_BRANCHES,
    _CONTEXT_VALUES,
    CONTEXT_SCHEMA,
    _hash,
    bundle_root_context,
)
from .flow_row_store import FlowRowStore

_COVERAGE_REF = '["presentation","metadata","source_projection_coverage"]'


def _coverage_replacement(patch):
    """Bind the one permitted shared replacement to the target content root."""
    coverage = patch.get("source_projection_coverage")
    metadata = patch["target_context"].get("payload_metadata")
    refs = metadata.get("shared_refs") if isinstance(metadata, dict) else None
    if (patch.get("schema_version") != "flow_scope_patch.v3" or patch.get("scope_key") != "__org__"
            or patch.get("project_ids") != [] or not isinstance(coverage, dict)
            or coverage.get("complete") is not True or not isinstance(refs, dict)
            or refs.get(_COVERAGE_REF) != _hash(coverage)):
        raise ValueError("scalar FLOW source coverage binding mismatch")
    return coverage


def prepare_scalar_flow_candidate(snapshot, item, *, operation_id, publication, event):
    """Return a scope-matched candidate, or None when its baseline is unavailable.

    Integrity/identity failures raise. Exact server-admitted base roots can
    bridge notification-only gaps; unrelated event consumers retain their cursor.
    A different complete root always requires reconciliation.
    """
    store = snapshot.payload.get("rows")
    manifest = snapshot.manifest
    if (not isinstance(store, FlowRowStore) or manifest.content_hash_schema != "flow_bucket_root.v1"
            or snapshot.payload.get("content_context_schema") != CONTEXT_SCHEMA):
        return None
    patches = item.get("flow_scope_patches", [])
    matches = [patch for patch in patches if patch["receipt"]["base_root"] == store.bucket_index.root
               and patch.get("scope_key", item["flow_leaf_change"]["project_id"]) == manifest.scope.project_id
               and tuple(patch["project_ids"]) == manifest.scope.project_ids]
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("ambiguous scalar FLOW baseline")
    patch = matches[0]
    receipt, target = patch["receipt"], patch["target_context"]
    if manifest.scope.project_id == "__org__" and item["upserted_leaves"][0]["org_id"] != manifest.scope.org_id:
        raise ValueError("scalar FLOW organization differs from its cache")
    event_project = item["flow_leaf_change"]["project_id"]
    if (event.scope_key != event_project or event.previous_scope_sequence is None
            or manifest.scope.project_id != "__org__" and event.previous_scope_sequence < manifest.event_sequence
            or event.event_sequence <= manifest.event_sequence):
        return None
    if (receipt["base_revision"] != manifest.revision or receipt["operation_id"] != operation_id
            or receipt["base_event_sequence"] > manifest.event_sequence
            or target["scope_key"] != manifest.scope.project_id):
        raise ValueError("scalar FLOW baseline binding mismatch")
    base_refs = store.context["payload_metadata"]["shared_refs"]
    target_refs = target["payload_metadata"]["shared_refs"]
    shared_payload = None
    if patch.get("schema_version") == "flow_scope_patch.v3":
        from .flow_row_store import freeze_flow_value

        coverage = _coverage_replacement(patch)
        if target_refs != {**base_refs, _COVERAGE_REF: _hash(coverage)}:
            raise ValueError("scalar FLOW unrelated shared metadata changed")
        presentation = snapshot.payload["presentation"]
        shared_payload = {**snapshot.payload, "presentation": {**presentation, "metadata": {
            **presentation["metadata"], "source_projection_coverage": freeze_flow_value(coverage)}}}
    elif target_refs != base_refs:
        raise ValueError("scalar FLOW baseline binding mismatch")
    return assemble_flow_candidate(snapshot, patch, event_sequence=event.event_sequence, shared_payload=shared_payload)


def assemble_flow_candidate(snapshot, patch, *, event_sequence, shared_payload=None):
    """Verify a separate complete successor, retaining unchanged row objects.

    Callers bind operation, event, scope and base revision before assembling.
    Shared replacements are checked against every target context reference.
    """
    from .cloud_runtime import SnapshotEnvelope, _verify_snapshot

    manifest, store = snapshot.manifest, snapshot.payload["rows"]
    receipt, target = patch["receipt"], patch["target_context"]
    candidate = store.prepare_delta(base_root=receipt["base_root"], target_context=target,
        target_root=receipt["target_root"], changed_bucket_hashes={int(k): v for k, v in receipt["changed_bucket_hashes"].items()},
        upserts=patch["upserts"], deletes=patch["deletes"])

    def merge(base, changes, path=()):
        result = dict(base)
        for key, value in changes.items():
            if not path and key == "shared_refs":
                continue
            child = (*path, key)
            if child in _CONTEXT_VALUES:
                result[key] = value
            elif child in _CONTEXT_BRANCHES and isinstance(value, dict):
                result[key] = merge(base.get(key, {}), value, child)
            else:
                raise ValueError("scalar FLOW context contains an unsupported mutable field")
        return result

    payload = merge(shared_payload if shared_payload is not None else snapshot.payload, target["payload_metadata"])
    payload.pop("query_hash", None)  # This binding belongs to paging in the envelope.
    payload["rows"] = candidate
    details = payload["presentation"]["metadata"]
    footer = details["authoritative_footer"]
    payload["paging"] = {**snapshot.payload["paging"], "total_count": len(candidate), "page_count": len(candidate),
        "logical_hash": details["base_logical_hash"], "full_content_hash": candidate.bucket_index.row_content_hash,
        "result_content_hash": candidate.bucket_index.row_content_hash}
    if bundle_root_context(target, payload) != target:
        raise ValueError("scalar FLOW shared context reconstruction mismatch")
    envelope = SnapshotEnvelope(replace(manifest, revision=receipt["target_revision"],
        content_hash=receipt["target_root"], event_sequence=event_sequence, total_count=len(candidate),
        full_content_hash=candidate.bucket_index.row_content_hash, logical_hash=details["base_logical_hash"],
        authoritative_footer=footer), payload)
    _verify_snapshot(envelope, expected=envelope.manifest)
    return envelope


def verify_scalar_flow_patches(item, *, operation_id, publication, project):
    """Validate the additive receipt even when this client has no FLOW cache."""
    patches = item["flow_scope_patches"]
    if (not isinstance(patches, list) or not patches
            or item["edited_field"] not in {"remark", "split_amount", "recognized_cost_code", "include_in_dynamic", "recognized_vendor_name", "attributed_contract"}):
        raise ValueError("scalar FLOW patches have invalid scope")
    seen = set()
    for patch in patches:
        if not isinstance(patch, dict):
            raise ValueError("scalar FLOW patch schema is invalid")
        organization = patch.get("schema_version") in {"flow_scope_patch.v2", "flow_scope_patch.v3"}
        scope_key = "__org__" if organization else project
        fields = {"schema_version", "project_ids", "receipt", "target_context", "upserts", "deletes"}
        if patch.get("schema_version") == "flow_scope_patch.v3":
            fields.add("source_projection_coverage")
        selected = patch.get("project_ids")
        if (not isinstance(selected, list) or any(not isinstance(value, str) or not value or value != value.strip() for value in selected)
                or selected != sorted(set(selected)) or selected and project not in selected):
            raise ValueError("scalar FLOW project selection is invalid")
        if (set(patch) != fields | ({"scope_key"} if organization else set())
                or organization and patch.get("scope_key") != "__org__"
                or not organization and (patch["schema_version"] != "project_flow_scope_patch.v1" or patch["project_ids"] not in ([], [project]))):
            raise ValueError("scalar FLOW patch schema is invalid")
        r, context = patch["receipt"], patch["target_context"]
        if not isinstance(r, dict) or not isinstance(context, dict) or publication is None:
            raise ValueError("scalar FLOW patch binding is missing")
        if patch["schema_version"] == "flow_scope_patch.v3":
            _coverage_replacement(patch)
        if (r.get("schema_version") != "flow_content_delta.v2" or r.get("root_schema") != "flow_bucket_root.v1"
                or r.get("event_binding") != "envelope" or "event_sequence" in r
                or r.get("operation_id") != operation_id or context.get("scope_key") != scope_key
                or context.get("view_key") != "flow" or context.get("schema") != "flow_bucket_root.v1"
                or r.get("target_revision") != str(publication["output_revision"])
                or context.get("revision") != r["target_revision"]):
            raise ValueError("scalar FLOW patch authority mismatch")
        for key in ("base_root", "target_root", "scope_hash"):
            if not isinstance(r.get(key), str) or re.fullmatch(r"[0-9a-f]{64}", r[key]) is None:
                raise ValueError("scalar FLOW receipt hash is invalid")
        if r["scope_hash"] in seen:
            raise ValueError("duplicate scalar FLOW scope")
        seen.add(r["scope_hash"])
        if (not isinstance(r.get("base_revision"), str) or re.fullmatch(r"[1-9][0-9]*", r["base_revision"]) is None
                or int(r["base_revision"]) >= publication["output_revision"]):
            raise ValueError("scalar FLOW revision does not advance")
        for key in ("base_event_sequence", "base_delta_sequence", "target_delta_sequence", "total_count", "rows_written"):
            if type(r.get(key)) is not int or r[key] < 0:
                raise ValueError("scalar FLOW sequence/count is invalid")
        if r["target_delta_sequence"] != r["base_delta_sequence"] + 1:
            raise ValueError("scalar FLOW delta sequence is not consecutive")
        buckets = r.get("changed_bucket_hashes")
        if not isinstance(buckets, dict) or any(
                not isinstance(k, str) or not k.isascii() or not k.isdecimal() or str(int(k)) != k or not 0 <= int(k) <= 255
                or not isinstance(v, str) or re.fullmatch(r"[0-9a-f]{64}", v) is None for k, v in buckets.items()):
            raise ValueError("scalar FLOW changed buckets are invalid")
        metadata = context.get("payload_metadata", {})
        expected_row = item["flow_leaf_change"]["upsert"]
        if organization and not selected:
            # These are two representations of the same leaf, with the
            # organization cursor binding. All other authority must agree.
            org_id = item["upserted_leaves"][0].get("org_id")
            if not isinstance(org_id, str) or not org_id:
                raise ValueError("scalar FLOW organization identity is missing")
            expected_row = {**expected_row, "values": {**expected_row["values"], "_cursor_project_id": org_id}}
        if (not isinstance(metadata, dict) or metadata.get("generated_at") != publication["generated_at"]
                or metadata.get("projection_revision") != r["target_revision"]
                or metadata.get("content_context_schema") != CONTEXT_SCHEMA
                or metadata.get("total_count") != r["total_count"]
                or patch["deletes"] != [] or patch["upserts"] != [expected_row]):
            raise ValueError("scalar FLOW patch leaf or publication mismatch")


@dataclass(frozen=True)
class FlowDisplayDelta:
    """Local verified publication, never decoded from an external event marker."""

    base_root: str
    envelope: object
    upserts: tuple
    deletes: tuple = ()
    source_update: bool = False


def scalar_flow_display_delta(envelope, delta):
    matches = [patch for project, item in delta["projects"].items() for patch in item.get("flow_scope_patches", [])
        if patch.get("scope_key", project) == envelope.manifest.scope.project_id
        and tuple(patch["project_ids"]) == envelope.manifest.scope.project_ids
        and patch["receipt"]["target_root"] == envelope.manifest.content_hash]
    if len(matches) != 1:
        raise ValueError("FLOW display lacks its committed scope patch")
    patch = matches[0]
    return FlowDisplayDelta(patch["receipt"]["base_root"], envelope, tuple(patch["upserts"]))
