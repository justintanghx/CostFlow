"""Stable project content nodes for complete and incremental publication.

This is a separate schema from both FLOW roots and the canonical transfer hash.
The externally bound complete packet remains authority until a committed delta
supplies the target root. Hashing a local candidate alone grants no authority.
"""

import json
import re

from .flow_bucket_hash import FlowBucketIndex, _bucket_hash, _hash, bucket_id


class ProjectBucketIndex(FlowBucketIndex):
    schema = "project_bucket_root.v2"

    def __init__(self, context, rows):
        super().__init__(context, rows)
        object.__setattr__(self, "_sealed", True)

    def __setattr__(self, name, value):
        if getattr(self, "_sealed", False):
            raise TypeError("verified project content index is immutable")
        object.__setattr__(self, name, value)

    def __delattr__(self, name):
        raise TypeError("verified project content index is immutable")

    def changed(self, *, context, upserts=(), deletes=()):
        candidate = super().changed(context=context, upserts=upserts, deletes=deletes)
        object.__setattr__(candidate, "_sealed", True)
        return candidate


class LegacyProjectBucketIndex(ProjectBucketIndex):
    schema = "project_bucket_root.v1"


PROJECT_METADATA_SPLIT_PATHS = frozenset({
    ("metadata", "component_revisions"), ("metadata", "presentation_context"),
    ("metadata", "presentation_context", "native"),
    ("metadata", "presentation_context", "native", "component_revisions"),
    ("metadata", "presentation_context", "candidate_sources"),
    ("metadata", "presentation_context", "by_view"),
})


def _index_type(schema):
    for kind in (ProjectBucketIndex, LegacyProjectBucketIndex):
        if kind.schema == schema:
            return kind
    raise ValueError("project content root schema is unsupported")


def project_node_key(*parts):
    if any(not isinstance(part, str) or not part for part in parts):
        raise ValueError("project content identity is invalid")
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


PROJECT_EDIT_METADATA_PATHS = (
    ("revision",), ("component_revisions", "flow"), ("component_revisions", "project_rollup"),
    ("presentation_context", "native", "generated_at"),
    ("presentation_context", "native", "projection_revision"),
    ("presentation_context", "native", "component_revisions", "flow"),
    ("presentation_context", "native", "component_revisions", "project_rollup"),
    ("presentation_context", "native", "scope_status_flow_identity"),
)
PROJECT_EDIT_METADATA_KEYS = frozenset(project_node_key("metadata", *path) for path in PROJECT_EDIT_METADATA_PATHS)


def project_edit_metadata(payload):
    """Only the eight mutable binding nodes, not directories or business bodies."""
    if payload.get("bucket_manifest", {}).get("schema") != ProjectBucketIndex.schema:
        return None
    result = {}
    for path in PROJECT_EDIT_METADATA_PATHS:
        value = payload
        for key in path:
            if not isinstance(value, dict) or key not in value:
                break
            value = value[key]
        else:
            key = project_node_key("metadata", *path)
            result[key] = {"row_key": key, "value": value}
    return result


def advance_project_edit_metadata(metadata, binding, *, project_id, record_count_delta):
    """Derive the eight binding nodes without reading a complete project packet."""
    from datetime import datetime

    if (not isinstance(metadata, dict) or set(metadata) != PROJECT_EDIT_METADATA_KEYS
            or any(not isinstance(row, dict) or set(row) != {"row_key", "value"} or row["row_key"] != key
                   for key, row in metadata.items())):
        raise ValueError("project edit metadata baseline is incomplete")
    if (not isinstance(binding, dict) or binding.get("schema_version") != "project_scalar_binding.v1"
            or binding.get("project_id") != project_id
            or any(type(binding.get(key)) is not int or binding[key] < 1 for key in ("project_revision", "flow_revision"))
            or not isinstance(binding.get("generated_at"), str)
            or type(record_count_delta) is not int or record_count_delta not in {-1, 0, 1}):
        raise ValueError("project edit metadata target binding is invalid")
    if datetime.fromisoformat(binding["generated_at"]).utcoffset() is None:
        raise ValueError("project edit metadata target time requires a timezone")
    def value(*path):
        return metadata[project_node_key("metadata", *path)]["value"]
    old_project, old_flow = value("component_revisions", "project_rollup"), value("component_revisions", "flow")
    native = ("presentation_context", "native")
    flow = value(*native, "scope_status_flow_identity")
    if (type(old_project) is not int or old_project < 1 or type(old_flow) is not int or old_flow < 1
            or value("revision") != str(old_project) or value(*native, "projection_revision") != str(old_project)
            or value(*native, "component_revisions", "project_rollup") != old_project
            or value(*native, "component_revisions", "flow") != old_flow
            or not isinstance(flow, dict) or flow.get("scope_key") != project_id
            or flow.get("authorized_project_ids") != [project_id]
            or flow.get("flow_projection_revision") != str(old_flow)
            or type(flow.get("flow_count")) is not int or flow["flow_count"] < 0):
        raise ValueError("project edit metadata baseline versions or scope disagree")
    revision, flow_revision = binding["project_revision"], binding["flow_revision"]
    if revision < old_project or flow_revision < old_flow or flow["flow_count"] + record_count_delta < 0:
        raise ValueError("project edit metadata target regresses its baseline")
    target_flow = {**flow, "flow_projection_revision": str(flow_revision), "flow_count": flow["flow_count"] + record_count_delta}
    replacements = (str(revision), flow_revision, revision, binding["generated_at"], str(revision),
                    flow_revision, revision, target_flow)
    target = {}
    for path, replacement in zip(PROJECT_EDIT_METADATA_PATHS, replacements, strict=True):
        key = project_node_key("metadata", *path)
        target[key] = {"row_key": key, "value": replacement}
    upserts = [row for key, row in target.items() if row != metadata[key]]
    return {"metadata": target, "before_nodes": [metadata[row["row_key"]] for row in upserts],
            "upserts": upserts, "flow_identity": target_flow}


def project_financial_content_nodes(row):
    """One financial summary and individually addressable cost-code facts."""
    project, values = row["project_id"], row["values"]
    for fact in values.get("financial_by_cost_code", ()):
        yield {"row_key": project_node_key("financial_fact", project, fact["cost_code"]), "value": fact}
    yield {"row_key": project_node_key("financial", project), "value": {**row, "values": {
        key: value for key, value in values.items() if key != "financial_by_cost_code"}}}


def project_financial_node_changes(before, after):
    if before["project_id"] != after["project_id"]:
        raise ValueError("project financial node patch changes project identity")
    return _node_changes(project_financial_content_nodes(before), project_financial_content_nodes(after))


def _node_changes(before_nodes, after_nodes):
    old, new = {}, {}
    for rows, target in ((before_nodes, old), (after_nodes, new)):
        for row in rows:
            if row["row_key"] in target:
                raise ValueError("project content node identity is duplicated")
            target[row["row_key"]] = row
    upserts = [row for key, row in new.items() if row != old.get(key)]
    deletes = sorted(old.keys() - new.keys())
    return {"before_nodes": [old[row["row_key"]] for row in upserts if row["row_key"] in old] + [old[key] for key in deletes],
            "upserts": upserts, "deletes": deletes}


def _project_leaf_node(leaf, source_identity):
    return {"row_key": project_node_key("leaf", leaf["row_id"]),
            "value": {key: value for key, value in leaf.items() if key != "source_index"},
            "source_identity": list(source_identity)}


def project_leaf_node_changes(before, after, *, before_authority, after_authority):
    """Canonical same-project leaf/source/route changes, including inactive rows."""
    from .project_facts import _json_default, split_project_flow_values

    if any(before.get(key) != after.get(key) for key in ("project_id", "row_id", "source_key", "record_key")):
        raise ValueError("same-project leaf content patch changes immutable identity")
    def nodes(flow, authority):
        # Match the existing complete packet's JSON normalization, but only
        # for this leaf. No whole packet serialization or financial algorithm.
        flow = json.loads(json.dumps(flow, ensure_ascii=False, default=_json_default, allow_nan=False))
        source, leaf = split_project_flow_values(flow)
        identity = (source["source_key"], source["record_key"])
        leaf.pop("ledger_comparison", None)  # v2 root uses the shared comparison nodes.
        yield {"row_key": project_node_key("source", *identity), "value": source}
        yield _project_leaf_node(leaf, identity)
        if flow["include_in_dynamic"] == "yes":
            if not isinstance(authority, dict) or authority.get("schema_version") != "project_leaf_authority.v1":
                raise ValueError("active project leaf content lacks server authority")
            yield {"row_key": project_node_key("authority", "cost_code", authority["row_key"]),
                   "value": authority["descriptor"]}
    return _node_changes(nodes(before, before_authority), nodes(after, after_authority))


def project_supplier_node_changes(before_masters, after_masters, *, before_authority, after_authority):
    """Canonical supplier bodies and routes share the same changed-node contract."""
    def nodes(masters, authority):
        for master in masters:
            yield {"row_key": project_node_key("supplier", master["vendor_id"]), "value": master}
        for key, descriptor in authority.items():
            yield {"row_key": project_node_key("authority", "supplier", key), "value": descriptor}
    return _node_changes(nodes(before_masters, before_authority), nodes(after_masters, after_authority))


def project_comparison_node_changes(previous, delta):
    """Retain only changed comparison before-images from the existing read."""
    def node(row):
        value = {**row, **{key: str(row[key]) if row[key] is not None else None
                           for key in ("ledger_amount", "flow_amount")}}
        return {"row_key": project_node_key("comparison", row["row_kind"], row["row_id"]), "value": value}
    old = {}
    for row in previous:
        item = node(row)
        if item["row_key"] in old:
            raise ValueError("project comparison baseline identity is duplicated")
        old[item["row_key"]] = item
    upserts = [node(row) for row in delta["upserts"]]
    deletes = [project_node_key("comparison", row["row_kind"], row["row_id"]) for row in delta["deletes"]]
    keys = [row["row_key"] for row in upserts] + deletes
    if len(set(keys)) != len(keys) or any(key not in old for key in deletes):
        raise ValueError("project comparison node patch identities are invalid")
    before = [old[key] for key in keys if key in old]
    key = project_node_key("scope", "ledger_comparison_hash")
    before.append({"row_key": key, "value": delta["base_hash"]})
    upserts.append({"row_key": key, "value": delta["target_hash"]})
    return {"before_nodes": before, "upserts": upserts, "deletes": deletes}


def project_content_nodes(payload, *, schema=ProjectBucketIndex.schema):
    """Hash shared source bodies once; source positions are transport details."""
    def node(parts, value, **extra):
        return {"row_key": project_node_key(*parts), "value": value, **extra}

    _index_type(schema)

    def metadata_nodes(parts, value):
        # Split only declared structural maps. Container markers preserve the
        # distinction between an absent key and a present empty object.
        if schema == ProjectBucketIndex.schema and parts in PROJECT_METADATA_SPLIT_PATHS and isinstance(value, dict):
            yield node(parts, {})
            for key, item in value.items():
                yield from metadata_nodes((*parts, key), item)
        else:
            yield node(parts, value)

    sources = payload["source_records"]
    identities = []
    for source in sources:
        identity = (source["source_key"], source["record_key"])
        identities.append(identity)
        yield node(("source", *identity), source)
    for leaf in payload["leaves"]:
        index = leaf.get("source_index")
        if type(index) is not int or not 0 <= index < len(identities):
            raise ValueError("project content source reference is invalid")
        yield _project_leaf_node(leaf, identities[index])
    for master in payload.get("supplier_masters", ()):
        yield node(("supplier", master["vendor_id"]), master)
    for view, section in payload.get("authority", {}).items():
        for key, descriptor in section.items():
            yield node(("authority", view, key), descriptor)
    scope = payload["scope"]
    for row in scope.get("ledger_comparisons", ()):
        yield node(("comparison", row["row_kind"], row["row_id"]), row)
    for row in scope["project_financial_rows"]:
        yield from project_financial_content_nodes(row)
    for key, value in scope.items():
        if key not in {"ledger_comparisons", "project_financial_rows"}:
            yield node(("scope", key), value)
    for key, value in payload.items():
        if key not in {"source_records", "leaves", "supplier_masters", "authority", "scope",
                       "bucket_manifest", "preferences", "org_id", "project_id"}:
            yield from metadata_nodes(("metadata", key), value)


def project_bucket_index(payload, *, schema=None):
    if payload.get("schema_version") != "project_facts.v3":
        raise ValueError("project bucket roots require canonical project facts")
    org, project = payload.get("org_id"), payload.get("project_id")
    project_node_key(org, project)
    if schema is None:
        manifest = payload.get("bucket_manifest")
        if manifest is not None and not isinstance(manifest, dict):
            raise ValueError("project bucket manifest is malformed")
        schema = ProjectBucketIndex.schema if manifest is None else manifest.get("schema")
    kind = _index_type(schema)
    return kind({"schema": schema, "org_id": org, "project_id": project},
                project_content_nodes(payload, schema=schema))


def verify_project_bucket_manifest(payload):
    index = project_bucket_index(payload)
    if index.manifest() != payload.get("bucket_manifest"):
        raise ValueError("project bucket manifest differs from complete content")
    return index


def validate_project_content_receipt(receipt, *, operation_id):
    """Validate a committed receipt's shape, not the candidate's business bytes."""
    def digest(value):
        return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None

    if (not isinstance(receipt, dict) or receipt.get("schema_version") != "project_content_delta.v1"
            or receipt.get("root_schema") != ProjectBucketIndex.schema
            or not isinstance(operation_id, str) or not operation_id or receipt.get("operation_id") != operation_id
            or any(type(receipt.get(key)) is not int or receipt[key] < minimum for key, minimum in (
                ("base_publication_revision", 1), ("base_delta_sequence", 0), ("target_delta_sequence", 0),
                ("node_count", 0), ("rows_written", 0)))
            or not all(digest(receipt.get(key)) for key in ("base_root", "target_root"))):
        raise ValueError("project content receipt identity is invalid")
    hashes = receipt.get("changed_bucket_hashes")
    if (not isinstance(hashes, dict) or len(hashes) > 256
            or any(not isinstance(key, str) or re.fullmatch(r"0|[1-9][0-9]{0,2}", key) is None
                   or int(key) > 255 or not digest(value) for key, value in hashes.items())):
        raise ValueError("project content receipt buckets are invalid")
    changed = receipt["base_root"] != receipt["target_root"]
    if (receipt["target_delta_sequence"] != receipt["base_delta_sequence"] + int(changed)
            or bool(hashes) != changed or bool(receipt["rows_written"]) != changed):
        raise ValueError("project content receipt transition is invalid")


def project_manifest_from_receipt(receipt, manifest, *, org_id, project_id, operation_id,
                                  publication_revision, delta_sequence):
    """Verify the announced root transition using only 256 hashes.

    The caller must separately compare its candidate's touched content buckets.
    This does not validate row values, activate a cache, or confer authority on
    a locally constructed body merely because its metadata matches a receipt.
    """
    validate_project_content_receipt(receipt, operation_id=operation_id)
    project_node_key(org_id, project_id)
    context = _hash({"schema": ProjectBucketIndex.schema, "org_id": org_id, "project_id": project_id})
    hashes = manifest.get("bucket_hashes") if isinstance(manifest, dict) else None
    if (not isinstance(manifest, dict) or manifest.get("schema") != ProjectBucketIndex.schema
            or manifest.get("context_hash") != context
            or type(manifest.get("row_count")) is not int or manifest["row_count"] < 0
            or not isinstance(hashes, list) or len(hashes) != 256
            or any(not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None for value in hashes)
            or manifest.get("root") != _hash({"schema": ProjectBucketIndex.schema,
                "context_hash": context, "row_count": manifest["row_count"], "buckets": hashes})):
        raise ValueError("project content receipt baseline manifest is invalid")
    if (type(publication_revision) is not int or type(delta_sequence) is not int
            or receipt["base_publication_revision"] != publication_revision
            or receipt["base_delta_sequence"] != delta_sequence or receipt["base_root"] != manifest["root"]):
        raise ValueError("project content receipt does not follow its cached baseline")
    target_hashes = list(hashes)
    for key, value in receipt["changed_bucket_hashes"].items():
        number = int(key)
        if target_hashes[number] == value:
            raise ValueError("project content receipt repeats an unchanged bucket")
        target_hashes[number] = value
    target = {"schema": ProjectBucketIndex.schema, "context_hash": context,
              "row_count": receipt["node_count"], "bucket_hashes": target_hashes}
    target["root"] = _hash({"schema": target["schema"], "context_hash": context,
                            "row_count": target["row_count"], "buckets": target_hashes})
    if target["root"] != receipt["target_root"]:
        raise ValueError("project content receipt target root disagrees with its buckets")
    return target


def prepare_project_bucket_patch(manifest, *, org_id, project_id, buckets, before_nodes, upserts=(), deletes=()):
    """Verify the domain before-images against touched buckets before deriving a target.

    Every existing changed node needs its canonical before-image. An omitted
    before-image asserts absence (an insertion), not permission to overwrite
    whatever happens to be stored under a valid root.
    """
    schema = manifest.get("schema") if isinstance(manifest, dict) else None
    _index_type(schema)
    context = {"schema": schema, "org_id": org_id, "project_id": project_id}
    project_node_key(org_id, project_id)
    hashes = manifest.get("bucket_hashes") if isinstance(manifest, dict) else None
    def valid_hash(value):
        return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None
    if (not isinstance(manifest, dict)
            or manifest.get("context_hash") != _hash(context) or type(manifest.get("row_count")) is not int
            or manifest["row_count"] < 0 or not isinstance(hashes, list) or len(hashes) != 256
            or not all(valid_hash(value) for value in hashes)
            or manifest.get("root") != _hash({"schema": schema,
                "context_hash": _hash(context), "row_count": manifest["row_count"], "buckets": hashes})):
        raise ValueError("project bucket baseline manifest is invalid")
    upserts, deletes = list(upserts), list(deletes)
    if any(not isinstance(row, dict) for row in upserts):
        raise ValueError("project bucket upsert is malformed")
    keys = [row.get("row_key") for row in upserts] + deletes
    touched = {bucket_id(key) for key in keys}
    if len(keys) != len(set(keys)):
        raise ValueError("project bucket patch repeats a node identity")
    if (not isinstance(buckets, dict) or any(type(number) is not int for number in buckets)
            or set(buckets) != touched):
        raise ValueError("project bucket patch requires exactly its touched buckets")
    working = {}
    for number, rows in buckets.items():
        if (not isinstance(rows, dict) or any(bucket_id(key) != number or not valid_hash(value) for key, value in rows.items())
                or _bucket_hash(rows) != hashes[number]):
            raise ValueError("project content bucket differs from its baseline manifest")
        working[number] = dict(rows)
    before = {}
    for row in before_nodes:
        if not isinstance(row, dict) or row.get("row_key") not in keys:
            raise ValueError("project content before-image is outside the patch")
        key = row["row_key"]
        if key in before:
            raise ValueError("project content before-image repeats a node identity")
        before[key] = _hash(row)
    for key in keys:
        if working[bucket_id(key)].get(key) != before.get(key):
            raise ValueError("project content before-image differs from its published baseline")
    removed = []
    for key in deletes:
        if working[bucket_id(key)].pop(key, None) is None:
            raise ValueError("project bucket deletion is absent from its baseline")
        removed.append(key)
    updates = []
    for row in upserts:
        key = row["row_key"]
        number, digest = bucket_id(key), _hash(row)
        if working[number].get(key) != digest:
            updates.append({"node_key": key, "bucket_id": number, "node_hash": digest})
            working[number][key] = digest
    count = manifest["row_count"] + sum(len(working[number]) - len(buckets[number]) for number in touched)
    if count < 0:
        raise ValueError("project bucket patch has an invalid node count")
    target_hashes = list(hashes)
    for number, rows in working.items():
        target_hashes[number] = _bucket_hash(rows)
    target = {"schema": schema, "context_hash": _hash(context), "row_count": count,
              "bucket_hashes": target_hashes}
    target["root"] = _hash({"schema": target["schema"], "context_hash": target["context_hash"],
                            "row_count": count, "buckets": target_hashes})
    return {"base_root": manifest["root"], "target_manifest": target, "upserted_hashes": updates,
            "deleted_node_keys": removed,
            "changed_bucket_hashes": {str(number): target_hashes[number] for number in sorted(touched)
                                      if hashes[number] != target_hashes[number]}}
