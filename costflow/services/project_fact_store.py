"""Immutable complete project facts with reusable content and identity indexes."""

import json
from types import MappingProxyType

from .flow_row_store import FlowValueDict, freeze_flow_value
from .project_bucket_hash import verify_project_bucket_manifest


def _auxiliary_positions(facts):
    positions = {}
    for number, row in enumerate(facts.get("supplier_masters", ())):
        positions[("supplier", row["vendor_id"])] = number
    for number, row in enumerate(facts["scope"].get("ledger_comparisons", ())):
        positions[("comparison", row["row_kind"], row["row_id"])] = number
    for number, row in enumerate(facts["scope"]["project_financial_rows"]):
        positions[("financial", row["project_id"])] = number
        for position, item in enumerate(row["values"].get("financial_by_cost_code", ())):
            positions[("financial_fact", row["project_id"], item["cost_code"])] = (number, position)
    return MappingProxyType(positions)


class ProjectFactStore(FlowValueDict):
    """Construct after the caller verifies complete transfer authority.

    The embedded root is checked against frozen values; its presence alone
    does not make a transfer authoritative. Account ownership remains bound by
    the surrounding SnapshotEnvelope.
    """

    def __init__(self, payload):
        if hasattr(self, "bucket_index"):
            raise TypeError("verified project facts cannot be reinitialized")
        frozen = freeze_flow_value(payload)
        index = verify_project_bucket_manifest(frozen)
        revision = frozen.get("revision")
        if not isinstance(revision, str) or not revision.isdigit() or int(revision) <= 0:
            raise ValueError("complete project store requires its publication revision")
        dict.__init__(self, frozen)
        object.__setattr__(self, "bucket_index", index)
        object.__setattr__(self, "publication_revision", int(revision))
        object.__setattr__(self, "delta_sequence", 0)
        object.__setattr__(self, "_auxiliary_positions", _auxiliary_positions(frozen))
        object.__setattr__(self, "leaf_positions", MappingProxyType({
            leaf["row_id"]: position for position, leaf in enumerate(self["leaves"])}))
        object.__setattr__(self, "source_positions", MappingProxyType({
            (source["source_key"], source["record_key"]): position
            for position, source in enumerate(self["source_records"])}))

    def __setattr__(self, name, value):
        raise TypeError("verified project facts are immutable")

    def __delattr__(self, name):
        raise TypeError("verified project facts are immutable")

    def leaf(self, row_id):
        return self["leaves"][self.leaf_positions[row_id]]

    def content_node(self, key):
        """Read one indexed canonical node without enumerating project facts."""
        from .flow_bucket_hash import _hash, bucket_id
        from .project_bucket_hash import (
            PROJECT_METADATA_SPLIT_PATHS,
            ProjectBucketIndex,
            _project_leaf_node,
        )

        if self.bucket_index.schema != ProjectBucketIndex.schema:
            raise ValueError("indexed project node reads require the current root schema")
        expected = self.bucket_index.row_hashes(bucket_id(key)).get(key)
        if expected is None:
            raise KeyError(key)
        parts = tuple(json.loads(key))
        kind = parts[0]
        if kind == "source":
            value = self["source_records"][self.source_positions[parts[1:]]]
        elif kind == "leaf":
            leaf = self.leaf(parts[1])
            source = self["source_records"][leaf["source_index"]]
            node = _project_leaf_node(leaf, (source["source_key"], source["record_key"]))
            value = None
        elif kind == "supplier":
            value = self["supplier_masters"][self._auxiliary_positions[parts]]
        elif kind == "comparison":
            value = self["scope"]["ledger_comparisons"][self._auxiliary_positions[parts]]
        elif kind == "authority":
            value = self["authority"][parts[1]][parts[2]]
        elif kind == "financial_fact":
            number, position = self._auxiliary_positions[parts]
            value = self["scope"]["project_financial_rows"][number]["values"]["financial_by_cost_code"][position]
        elif kind == "financial":
            row = self["scope"]["project_financial_rows"][self._auxiliary_positions[parts]]
            value = {**row, "values": {name: item for name, item in row["values"].items() if name != "financial_by_cost_code"}}
        elif kind == "scope":
            value = self["scope"][parts[1]]
        elif kind == "metadata":
            value = self
            for part in parts[1:]:
                value = value[part]
            if parts in PROJECT_METADATA_SPLIT_PATHS and isinstance(value, dict):
                value = {}
        else:
            raise ValueError("unsupported indexed project content node")
        if kind != "leaf":
            node = {"row_key": key, "value": value}
        if _hash(node) != expected:
            raise ValueError("indexed project value differs from its verified node hash")
        return node

    def _retain_verified_successor(self, facts, index, receipt, *, changed_leaf_id):
        """Internal final step after controlled scalar nodes were verified.

        Do not use this as a loader for untrusted or deserialized bodies.
        It retains the original transfer anchor while advancing delta order.
        """
        if (not isinstance(facts, FlowValueDict) or facts["org_id"] != self["org_id"]
                or facts["project_id"] != self["project_id"] or facts["schema_version"] != self["schema_version"]
                or receipt["base_publication_revision"] != self.publication_revision
                or receipt["base_delta_sequence"] != self.delta_sequence
                or receipt["base_root"] != self.bucket_index.root or receipt["target_root"] != index.root):
            raise ValueError("verified project successor binding differs from its baseline")
        position = self.leaf_positions[changed_leaf_id]
        source_position = self["leaves"][position]["source_index"]
        if (len(facts["leaves"]) != len(self["leaves"])
                or len(facts["source_records"]) != len(self["source_records"])
                or facts["leaves"][position]["row_id"] != changed_leaf_id
                or facts["leaves"][position]["source_index"] != source_position
                or any(new is not old for number, (old, new) in enumerate(zip(self["leaves"], facts["leaves"], strict=True))
                       if number != position)
                or any(new is not old for number, (old, new) in enumerate(zip(self["source_records"], facts["source_records"], strict=True))
                       if number != source_position)):
            raise ValueError("same-project scalar successor replaces unrelated rows")
        result = dict.__new__(type(self))
        dict.__init__(result, {**facts, "bucket_manifest": freeze_flow_value(index.manifest())})
        object.__setattr__(result, "bucket_index", index)
        object.__setattr__(result, "publication_revision", self.publication_revision)
        object.__setattr__(result, "delta_sequence", receipt["target_delta_sequence"])
        object.__setattr__(result, "_auxiliary_positions", _auxiliary_positions(facts))
        object.__setattr__(result, "leaf_positions", self.leaf_positions)
        object.__setattr__(result, "source_positions", self.source_positions)
        return result

    def prepare_content_index(self, receipt, *, operation_id, publication_revision, delta_sequence,
                              before_nodes, upserts=(), deletes=()):
        """Verify caller-derived changed nodes against the committed target.

        This returns a separate sealed index and never modifies or activates
        cached business values. The caller must derive nodes from its actual
        candidate, and atomically retain that candidate with this index.
        """
        from .flow_bucket_hash import bucket_id
        from .project_bucket_hash import prepare_project_bucket_patch, project_manifest_from_receipt

        manifest = self.bucket_index.manifest()
        binding = {"org_id": self["org_id"], "project_id": self["project_id"]}
        announced = project_manifest_from_receipt(receipt, manifest, **binding, operation_id=operation_id,
            publication_revision=publication_revision, delta_sequence=delta_sequence)
        upserts, deletes = list(upserts), list(deletes)
        numbers = {bucket_id(row["row_key"]) for row in upserts} | {bucket_id(key) for key in deletes}
        patch = prepare_project_bucket_patch(manifest, **binding,
            buckets={number: dict(self.bucket_index.row_hashes(number)) for number in numbers},
            before_nodes=before_nodes, upserts=upserts, deletes=deletes)
        if (patch["target_manifest"] != announced
                or patch["changed_bucket_hashes"] != receipt["changed_bucket_hashes"]):
            raise ValueError("candidate content nodes differ from the committed project root")
        index = self.bucket_index.changed(context={"schema": self.bucket_index.schema, **binding},
                                          upserts=upserts, deletes=deletes)
        if index.manifest() != announced:
            raise ValueError("candidate content index differs from the committed project root")
        return index
