"""Stable project content nodes for complete and incremental publication.

This is a separate schema from both FLOW roots and the canonical transfer hash.
The externally bound complete packet remains authority until a committed delta
supplies the target root. Hashing a local candidate alone grants no authority.
"""

import json

from .flow_bucket_hash import FlowBucketIndex


class ProjectBucketIndex(FlowBucketIndex):
    schema = "project_bucket_root.v1"


def project_node_key(*parts):
    if any(not isinstance(part, str) or not part for part in parts):
        raise ValueError("project content identity is invalid")
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


def project_content_nodes(payload):
    """Hash shared source bodies once; source positions are transport details."""
    def node(parts, value, **extra):
        return {"row_key": project_node_key(*parts), "value": value, **extra}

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
        yield node(("leaf", leaf["row_id"]), {key: value for key, value in leaf.items() if key != "source_index"},
                   source_identity=list(identities[index]))
    for master in payload.get("supplier_masters", ()):
        yield node(("supplier", master["vendor_id"]), master)
    for view, section in payload.get("authority", {}).items():
        for key, descriptor in section.items():
            yield node(("authority", view, key), descriptor)
    scope = payload["scope"]
    for row in scope.get("ledger_comparisons", ()):
        yield node(("comparison", row["row_kind"], row["row_id"]), row)
    for row in scope["project_financial_rows"]:
        project = row["project_id"]
        values = row["values"]
        for fact in values.get("financial_by_cost_code", ()):
            yield node(("financial_fact", project, fact["cost_code"]), fact)
        yield node(("financial", project), {**row, "values": {
            key: value for key, value in values.items() if key != "financial_by_cost_code"}})
    for key, value in scope.items():
        if key not in {"ledger_comparisons", "project_financial_rows"}:
            yield node(("scope", key), value)
    for key, value in payload.items():
        if key not in {"source_records", "leaves", "supplier_masters", "authority", "scope",
                       "bucket_manifest", "preferences", "org_id", "project_id"}:
            yield node(("metadata", key), value)


def project_bucket_index(payload):
    if payload.get("schema_version") != "project_facts.v3":
        raise ValueError("project bucket roots require canonical project facts")
    org, project = payload.get("org_id"), payload.get("project_id")
    project_node_key(org, project)
    return ProjectBucketIndex({"schema": ProjectBucketIndex.schema, "org_id": org, "project_id": project},
                              project_content_nodes(payload))


def verify_project_bucket_manifest(payload):
    index = project_bucket_index(payload)
    if index.manifest() != payload.get("bucket_manifest"):
        raise ValueError("project bucket manifest differs from complete content")
    return index
