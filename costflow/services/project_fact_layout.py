"""Lossless ordering metadata for canonical project content buckets."""

from .flow_row_store import thaw_flow_value
from .project_bucket_hash import PROJECT_METADATA_SPLIT_PATHS, project_node_key


def project_layout(payload):
    """Keep identities and container shape, never duplicate business values."""
    def ref(*parts):
        return ["node", project_node_key(*parts)]

    def metadata(parts, value):
        if parts in PROJECT_METADATA_SPLIT_PATHS and isinstance(value, dict):
            return ["map", {key: metadata((*parts, key), item) for key, item in value.items()}]
        return ref(*parts)

    def array(items):
        return ["array", list(items)]

    layout = {}
    for key, value in payload.items():
        if key in {"org_id", "project_id", "bucket_manifest", "preferences"}:
            continue
        if key == "source_records":
            layout[key] = array(ref("source", row["source_key"], row["record_key"]) for row in value)
        elif key == "leaves":
            layout[key] = array(["leaf", project_node_key("leaf", row["row_id"])] for row in value)
        elif key == "supplier_masters":
            layout[key] = array(ref("supplier", row["vendor_id"]) for row in value)
        elif key == "authority":
            layout[key] = ["map", {view: ["map", {identity: ref("authority", view, identity)
                for identity in rows}] for view, rows in value.items()}]
        elif key == "scope":
            scope = {}
            for name, rows in value.items():
                if name == "ledger_comparisons":
                    scope[name] = array(ref("comparison", row["row_kind"], row["row_id"]) for row in rows)
                elif name == "project_financial_rows":
                    scope[name] = array(["financial", project_node_key("financial", row["project_id"]),
                        None if "financial_by_cost_code" not in row["values"] else [
                            project_node_key("financial_fact", row["project_id"], fact["cost_code"])
                            for fact in row["values"]["financial_by_cost_code"]]] for row in rows)
                else:
                    scope[name] = ref("scope", name)
            layout[key] = ["map", scope]
        else:
            layout[key] = metadata(("metadata", key), value)
    return ["map", layout]


def restore_project_nodes(nodes, layout, *, org_id, project_id, manifest):
    """Rebuild exact collection order; verify node coverage again after assembly.

    Layout must be authenticated by the protected cache head. Content authority
    still comes from that head's root, not from the layout's ordering choices.
    """
    from .project_bucket_hash import project_bucket_index

    sources = {}
    for key, node in nodes.items():
        if key.startswith('["source",'):
            row = node["value"]
            sources[(row["source_key"], row["record_key"])] = key

    def value(key):
        return thaw_flow_value(nodes[key]["value"])

    leaf_sources = []
    def restore(item):
        tag = item[0]
        if tag == "node" and len(item) == 2:
            return value(item[1])
        if tag == "map" and len(item) == 2:
            return {key: restore(child) for key, child in item[1].items()}
        if tag == "array" and len(item) == 2:
            return [restore(child) for child in item[1]]
        if tag == "leaf" and len(item) == 2:
            node = nodes[item[1]]
            row = value(item[1])
            leaf_sources.append((row, tuple(node["source_identity"])))
            return row
        if tag == "financial" and len(item) == 3:
            row = value(item[1])
            if item[2] is not None:
                row["values"]["financial_by_cost_code"] = [value(key) for key in item[2]]
            return row
        raise ValueError("project cache layout tag is invalid")

    payload = restore(layout)
    source_positions = {(row["source_key"], row["record_key"]): number
                        for number, row in enumerate(payload["source_records"])}
    for row, identity in leaf_sources:
        if identity not in sources or identity not in source_positions:
            raise ValueError("project cache leaf source is missing")
        row["source_index"] = source_positions[identity]
    payload.update(org_id=org_id, project_id=project_id, bucket_manifest=manifest)
    if project_bucket_index(payload).manifest() != manifest:
        raise ValueError("project cache layout differs from authenticated content")
    return payload
