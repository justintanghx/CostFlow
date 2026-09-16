"""Assemble source-import FLOW successors without downloading complete rows."""

import re

from .flow_bucket_hash import CONTEXT_SCHEMA
from .flow_row_store import FlowRowStore, freeze_flow_value
from .scalar_flow_delta import assemble_flow_candidate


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
    if not isinstance(patch, dict) or set(patch) != fields or patch["schema_version"] != "source_flow_scope_patch.v1":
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
    presentation["metadata"] = {**presentation["metadata"],
        "source_projection_coverage": freeze_flow_value(patch["source_projection_coverage"])}
    payload["presentation"] = presentation
    return assemble_flow_candidate(snapshot, patch, event_sequence=event_sequence, shared_payload=payload)
