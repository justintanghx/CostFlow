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
