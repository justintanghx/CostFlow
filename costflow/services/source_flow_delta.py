"""Assemble source-import FLOW successors without downloading complete rows."""

import re

from .flow_bucket_hash import CONTEXT_SCHEMA
from .flow_row_store import FlowRowStore, freeze_flow_value
from .scalar_flow_delta import assemble_flow_candidate


def source_flow_preparation(scope, event, snapshot):
    """Admit a bounded wait only for a durable preparation over our exact root."""
    from .scalar_edit_delta import value_hash

    marker = event.payload.get("source_flow_prepared") if isinstance(event.payload, dict) else None
    if marker is None or snapshot is None or scope.view_key != "flow":
        return None
    if (not isinstance(marker, dict) or marker.get("schema_version") != "source_flow_prepared.v1"
            or event.scope != scope or event.operation != "source_flow_prepared" or event.entity_type != "source_rows"
            or event.revision_scope != "collection" or event.field_key or event.is_deleted
            or marker.get("org_id") != scope.org_id or marker.get("operation_id") != event.operation_id
            or not event.operation_id or marker.get("source_key") != event.entity_id
            or value_hash(event.payload) != event.content_hash):
        raise ValueError("source FLOW preparation event is invalid")
    for key in ("scope_hash", "base_root", "preparation_hash"):
        if not isinstance(marker.get(key), str) or re.fullmatch(r"[0-9a-f]{64}", marker[key]) is None:
            raise ValueError("source FLOW preparation hash is invalid")
    identity = "source-flow-prepared:" + value_hash({"org_id": scope.org_id,
        "operation_id": event.operation_id, "scope_hash": marker["scope_hash"]})
    if event.event_id != identity or event.audit_id != identity or event.diagnostics_id != identity:
        raise ValueError("source FLOW preparation identity is invalid")
    if (event.scope_key != marker.get("scope_key") or marker.get("scope_key") != scope.project_id
            or tuple(marker.get("project_ids", ())) != scope.project_ids
            or snapshot.manifest.content_hash_schema != "flow_bucket_root.v1"
            or marker["base_root"] != snapshot.manifest.content_hash
            or not isinstance(snapshot.payload.get("rows"), FlowRowStore)
            or event.sequence <= snapshot.manifest.event_sequence):
        return None
    return marker


def source_flow_event_patch(scope, event):
    """Validate source notification identity before consulting a local baseline."""
    from .scalar_edit_delta import value_hash

    if (scope.view_key != "flow" or not isinstance(event.payload, dict)
            or "source_flow_delta" not in event.payload):
        return None
    if (event.scope != scope or event.operation != "source_flow_published"
            or event.entity_type != "source_rows" or event.revision_scope != "collection"
            or event.is_deleted or event.field_key or not event.operation_id
            or value_hash(event.payload) != event.content_hash):
        raise ValueError("source FLOW event binding mismatch")
    delta = event.payload["source_flow_delta"]
    if (not isinstance(delta, dict) or set(delta) != {"schema_version", "preparation_hash", "publication_scope_hashes", "patches"}
            or delta["schema_version"] != "source_flow_delta.v1"
            or not isinstance(delta["preparation_hash"], str)
            or re.fullmatch(r"[0-9a-f]{64}", delta["preparation_hash"]) is None):
        raise ValueError("source FLOW event schema is invalid")
    scopes, patches = delta["publication_scope_hashes"], delta["patches"]
    if (not isinstance(scopes, list) or not scopes or any(not isinstance(key, str)
            or re.fullmatch(r"[0-9a-f]{64}", key) is None for key in scopes)
            or scopes != sorted(set(scopes)) or not isinstance(patches, list) or len(patches) > 1):
        raise ValueError("source FLOW event scope set is invalid")
    if not patches:
        return None  # Server permission filtering can remove this scope's patch.
    patch = patches[0]
    receipt = patch["receipt"]
    identity = "source-flow:" + value_hash({"org_id": scope.org_id,
        "operation_id": event.operation_id, "scope_hash": receipt["scope_hash"]})
    if (receipt["scope_hash"] not in scopes or event.event_id != identity
            or event.audit_id != identity or event.diagnostics_id != identity
            or event.scope_key != patch["scope_key"] or event.revision != receipt["target_revision"]
            or event.operation_id != receipt["operation_id"]):
        raise ValueError("source FLOW event identity differs from its receipt")
    if patch["scope_key"] != scope.project_id or tuple(patch["project_ids"]) != scope.project_ids:
        return None
    return patch


def prepare_source_flow_candidate(snapshot, patch, *, operation_id, event_sequence):
    """Build an isolated candidate from an authenticated, digest-verified event.

    A missing complete baseline returns None for normal reconciliation. A patch
    claiming this baseline must verify entirely before any cache activation.
    This function never advances event cursors or writes the visible cache.
    """
    store, manifest = snapshot.payload.get("rows"), snapshot.manifest
    if (not isinstance(store, FlowRowStore) or manifest.content_hash_schema != "flow_bucket_root.v1"
            or snapshot.payload.get("content_context_schema") != CONTEXT_SCHEMA):
        return None
    fields = {"schema_version", "scope_key", "project_ids", "receipt", "target_context",
        "upserts", "deletes", "candidate_sources", "source_projection_coverage"}
    if isinstance(patch, dict) and patch.get("schema_version") == "source_flow_scope_patch.v2":
        fields.add("authority_evidence")
    if (not isinstance(patch, dict) or set(patch) != fields
            or patch["schema_version"] not in {"source_flow_scope_patch.v1", "source_flow_scope_patch.v2"}):
        raise ValueError("source FLOW patch schema is invalid")
    if (patch["scope_key"] != manifest.scope.project_id
            or tuple(patch["project_ids"]) != manifest.scope.project_ids):
        return None
    receipt, target = patch["receipt"], patch["target_context"]
    if not isinstance(receipt, dict) or not isinstance(target, dict) or type(event_sequence) is not int:
        raise ValueError("source FLOW receipt is malformed")
    if receipt["base_root"] != manifest.content_hash or event_sequence <= manifest.event_sequence:
        return None
    if (type(event_sequence) is not int or not operation_id
            or receipt.get("schema_version") != "flow_content_delta.v2"
            or receipt.get("root_schema") != "flow_bucket_root.v1"
            or receipt.get("event_binding") != "envelope" or "event_sequence" in receipt
            or receipt.get("operation_id") != operation_id
            or receipt.get("base_revision") != manifest.revision
            or target.get("scope_key") != manifest.scope.project_id or target.get("view_key") != "flow"
            or target.get("schema") != "flow_bucket_root.v1"
            or target.get("revision") != receipt.get("target_revision")):
        raise ValueError("source FLOW authority binding mismatch")
    for key in ("base_revision", "target_revision"):
        if not isinstance(receipt.get(key), str) or re.fullmatch(r"[1-9][0-9]*", receipt[key]) is None:
            raise ValueError("source FLOW revision is invalid")
    if int(receipt["target_revision"]) <= int(receipt["base_revision"]):
        raise ValueError("source FLOW revision does not advance")
    for key in ("base_root", "target_root", "scope_hash"):
        if not isinstance(receipt.get(key), str) or re.fullmatch(r"[0-9a-f]{64}", receipt[key]) is None:
            raise ValueError("source FLOW receipt hash is invalid")
    for key in ("base_event_sequence", "base_delta_sequence", "target_delta_sequence", "total_count", "rows_written"):
        if type(receipt.get(key)) is not int or receipt[key] < 0:
            raise ValueError("source FLOW sequence/count is invalid")
    if (receipt["base_event_sequence"] > manifest.event_sequence
            or receipt["target_delta_sequence"] != receipt["base_delta_sequence"] + 1):
        raise ValueError("source FLOW baseline sequence mismatch")
    buckets = receipt.get("changed_bucket_hashes")
    if not isinstance(buckets, dict) or any(
            not isinstance(key, str) or not key.isascii() or not key.isdecimal()
            or str(int(key)) != key or not 0 <= int(key) <= 255
            or not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None
            for key, value in buckets.items()):
        raise ValueError("source FLOW changed bucket identity is invalid")
    payload = dict(snapshot.payload)
    payload["candidate_sources"] = freeze_flow_value(patch["candidate_sources"])
    presentation = dict(payload["presentation"])
    if patch["schema_version"] == "source_flow_scope_patch.v2":
        presentation["authority_evidence"] = freeze_flow_value(patch["authority_evidence"])
    presentation["metadata"] = {**presentation["metadata"],
        "source_projection_coverage": freeze_flow_value(patch["source_projection_coverage"])}
    payload["presentation"] = presentation
    return assemble_flow_candidate(snapshot, patch, event_sequence=event_sequence, shared_payload=payload)


def replay_flow_snapshot(base, head, events):
    """Verify missed source or scalar publications in memory before activating the live head."""
    from dataclasses import replace

    from .cloud_runtime import MutationScopeEvent, SnapshotVerificationError
    from .scalar_edit_delta import verified_scalar_delta
    from .scalar_flow_delta import prepare_scalar_flow_candidate

    cursor = base.manifest.event_sequence
    candidate = base
    for event in events:
        if (event.scope != head.scope or event.sequence <= cursor or event.sequence > head.event_sequence
                or event.sequence != cursor + 1 and event.previous_visible_sequence != cursor):
            return None
        cursor = event.sequence
        try:
            patch = source_flow_event_patch(head.scope, event)
            if patch is not None:
                # The same organization stream can include publications for several
                # read profiles. Apply only a receipt over this verified base.
                if patch["receipt"]["base_root"] != candidate.manifest.content_hash:
                    continue
                candidate = prepare_source_flow_candidate(candidate, patch, operation_id=event.operation_id,
                                                          event_sequence=cursor)
            elif (event.entity_type == "split_row" and event.client_mutation_id
                    and isinstance(event.payload, dict) and "committed_delta" in event.payload):
                delta = verified_scalar_delta(event.payload, event.content_hash, client_mutation_id=event.client_mutation_id)
                if delta is None or delta["operation_id"] != event.operation_id:
                    return None
                item = delta["projects"].get(event.scope_key)
                if (item is None or not item.get("flow_scope_patches")
                        or head.scope.project_id != "__org__" and set(delta["projects"]) != {head.scope.project_id}):
                    return None
                candidate = prepare_scalar_flow_candidate(candidate, item, operation_id=event.operation_id,
                    publication=delta["flow_publication"],
                    event=MutationScopeEvent(event.scope_key, cursor, event.previous_scope_sequence))
        except (TypeError, ValueError, KeyError) as exc:
            raise SnapshotVerificationError("FLOW replay publication failed verification") from exc
        if candidate is None:
            return None
    if cursor == head.event_sequence and replace(candidate.manifest, event_sequence=cursor) == head:
        return replace(candidate, manifest=head)
    return None
