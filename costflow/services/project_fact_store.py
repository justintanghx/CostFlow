"""Immutable complete project facts with reusable content and identity indexes."""

from types import MappingProxyType

from .flow_row_store import FlowValueDict, freeze_flow_value
from .project_bucket_hash import verify_project_bucket_manifest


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
        dict.__init__(self, frozen)
        object.__setattr__(self, "bucket_index", index)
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
