"""Versioned complete-row hashes with copy-on-write updates to 256 buckets."""

import hashlib
import json
import re
from types import MappingProxyType

from .flow_column_values import flow_json_default

SCHEMA = "flow_bucket_root.v1"
ROW_SCHEMA = "flow_row_buckets.v1"
TEMPLATE_ROW_SCHEMA = "flow_row_templates.v1"
TEMPLATE_ROWS_SCHEMA = "flow_template_row_buckets.v1"
CONTEXT_SCHEMA = "flow_context_refs.v1"


def _row_hash_schema(value):
    schema = value.get("row_hash_schema", "")
    if schema not in ("", TEMPLATE_ROW_SCHEMA):
        raise ValueError("unsupported FLOW row hash schema")
    return schema


def row_checksum_schema(value):
    """Return the checksum domain bound to a validated row algorithm."""
    return TEMPLATE_ROWS_SCHEMA if _row_hash_schema(value) else ROW_SCHEMA


class _TemplateRowHasher:
    """Commit every row field while sharing immutable edit-template digests."""

    def __init__(self, *, parsed_floats=False):
        from .bounded_json import CanonicalJsonEncoder

        self.encoder = CanonicalJsonEncoder(parsed_floats=parsed_floats)
        self.templates = {}

    def _template(self, template):
        saved = self.templates.get(id(template))
        if saved is not None and saved[0] is template:
            return saved[1]
        from .flow_row_store import FlowValueDict

        descriptor, payload = template["descriptor"], template["payload"]
        if (not isinstance(descriptor, dict) or not isinstance(payload, dict)
                or {"entity_id", "expected_revision", "payload"}.intersection(descriptor)
                or set(payload) - {"field_key"}):
            return None
        digest = _hash({"schema": "flow_edit_template.v1", "descriptor": descriptor, "payload": payload})
        # Directly constructed readonly containers may still contain mutable
        # children. Cache only frozen templates with string-only static parts.
        if (len(self.templates) < 256 and type(template) is FlowValueDict
                and all(type(part) is FlowValueDict and all(type(key) is str and type(value) is str
                    for key, value in part.items()) for part in (descriptor, payload))):
            self.templates[id(template)] = (template, digest)
        return digest

    def _descriptor(self, descriptor):
        if (not isinstance(descriptor, dict)
                or not {"entity_id", "expected_revision", "payload"} <= descriptor.keys()
                or not isinstance(descriptor["payload"], dict)):
            return ["raw", descriptor]
        payload = descriptor["payload"]
        template = {"descriptor": {key: value for key, value in descriptor.items()
                    if key not in {"entity_id", "expected_revision", "payload"}},
                    "payload": {"field_key": payload["field_key"]} if "field_key" in payload else {}}
        return ["bound", self._template(template), descriptor["entity_id"], descriptor["expected_revision"],
                {key: value for key, value in payload.items() if key != "field_key"}]

    def hash(self, row):
        from .flow_row_store import FlowEditBindings

        if "field_mutations" not in row:
            edits = ["absent"]
        else:
            mutations = row["field_mutations"]
            if isinstance(mutations, FlowEditBindings):
                bindings = {}
                for field, (template, identity, revision, variable) in dict.items(mutations):
                    digest = self._template(template)
                    if digest is not None and isinstance(variable, dict) and "field_key" not in variable:
                        bindings[field] = ["bound", digest, identity, revision, variable]
                    else:
                        bindings[field] = self._descriptor(mutations[field])
                edits = ["mapping", bindings]
            elif isinstance(mutations, dict):
                edits = ["mapping", {key: self._descriptor(value) for key, value in mutations.items()}]
            else:
                edits = ["value", mutations]
        projected = {"schema": TEMPLATE_ROW_SCHEMA,
                     "row": {key: value for key, value in row.items() if key != "field_mutations"},
                     "edits": edits}
        return hashlib.sha256(self.encoder.encode(projected)).hexdigest()

_CONTEXT_BRANCHES = frozenset({(), ("presentation",), ("presentation", "metadata"), ("candidate_sources",)})
_CONTEXT_VALUES = frozenset((key,) for key in (
    "schema_version", "view_key", "state", "presentation_contract_version", "missing_requirements",
    "total_count", "complete", "projection_revision", "generated_at", "content_context_schema", "content_revision_schema", "query_hash",
)) | frozenset(("presentation", "metadata", key) for key in (
    "authoritative_footer", "scope_status_summary", "financial_contract", "rollups", "component_revisions",
    "output_revision", "full_content_hash", "result_content_hash", "base_total_count", "base_logical_hash", "query_hash",
))


def _shared_value_hash(value):
    from .flow_row_store import FlowValueDict, FlowValueList

    if isinstance(value, (FlowValueDict, FlowValueList)):
        digest = getattr(value, "_flow_shared_hash", None)
        if digest is None:
            digest = _hash(value)
            value._flow_shared_hash = digest
        return digest
    return _hash(value)


def compact_flow_context_metadata(metadata):
    """Keep mutable bindings and hash every shared subtree, including unknown keys."""
    references = {}

    def visit(value, path):
        if path in _CONTEXT_VALUES:
            return value
        if path in _CONTEXT_BRANCHES and isinstance(value, dict):
            kept = {}
            for key, item in value.items():
                child = (*path, key)
                if child in _CONTEXT_VALUES or child in _CONTEXT_BRANCHES and isinstance(item, dict):
                    kept[key] = visit(item, child)
                else:
                    references[json.dumps(child, ensure_ascii=False, separators=(",", ":"))] = _shared_value_hash(item)
            return kept
        raise ValueError("FLOW context branch is malformed")

    result = visit(metadata, ())
    result["shared_refs"] = references
    return result


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False, default=flow_json_default).encode("utf-8")).hexdigest()


def bucket_id(row_id):
    if not isinstance(row_id, str) or not row_id:
        raise ValueError("FLOW row identity is required")
    return hashlib.sha256(row_id.encode("utf-8")).digest()[0]


def _bucket_hash(rows):
    return _hash([[key, rows[key]] for key in sorted(rows)])


def row_content_hash(manifest):
    """Commit rows from a verified small manifest, without loading digest nodes."""
    hashes = manifest.get("bucket_hashes")
    count = manifest.get("row_count")
    if (manifest.get("schema") != SCHEMA or type(count) is not int or count < 0
            or not isinstance(hashes, (list, tuple)) or len(hashes) != 256
            or any(not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None for value in hashes)):
        raise ValueError("FLOW row checksum requires a valid bucket manifest")
    schema = row_checksum_schema(manifest)
    return _hash({"schema": schema, "row_count": count, "buckets": hashes})


def flow_projection_logical_hash(*, output_revision, scope_hash, total_count):
    """Share the existing logical-v1 identity between complete and delta reads."""
    if (type(output_revision) is not int or output_revision <= 0
            or not isinstance(scope_hash, str) or re.fullmatch(r"[0-9a-f]{16}", scope_hash) is None
            or type(total_count) is not int or total_count < 0):
        raise ValueError("FLOW logical identity is malformed")
    return _hash({"schema_version": "flow_projection.logical.v1",
        "output_revision": output_revision, "scope_hash": scope_hash, "total_count": total_count})


def bind_compact_flow_patch_context(context, manifest):
    """Bind changed row hashes into small context metadata without shared bodies."""
    metadata = dict(context["payload_metadata"])
    if metadata.get("content_context_schema") != CONTEXT_SCHEMA:
        raise ValueError("FLOW patch requires compact context metadata")
    presentation = dict(metadata["presentation"])
    details = dict(presentation["metadata"])
    footer = dict(details["authoritative_footer"])
    row_schema = _row_hash_schema(context)
    expected_schema = row_checksum_schema(context)
    if (footer.get("schema_version") != "flow_footer.bucket.v1"
            or footer.get("row_content_hash_schema") != expected_schema
            or _row_hash_schema(manifest) != row_schema):
        raise ValueError("FLOW patch footer checksum schema is invalid")
    digest = row_content_hash(manifest)
    footer.pop("content_hash", None)
    footer.update(result_content_hash=digest, projection_revision=context["revision"], total_count=manifest["row_count"])
    footer["content_hash"] = _hash(footer)
    details["authoritative_footer"] = footer
    if metadata.get("content_revision_schema") == "flow_projection_revision.v1":
        revision = context["revision"]
        if not isinstance(revision, str) or re.fullmatch(r"[1-9][0-9]*", revision) is None:
            raise ValueError("FLOW patch requires an independent data revision")
        if "output_revision" in details:
            details["output_revision"] = int(revision)
        if "base_logical_hash" in details:
            if metadata.get("query_hash") or footer.get("query_hash"):
                raise ValueError("complete FLOW patch cannot contain a server query")
            details["base_logical_hash"] = flow_projection_logical_hash(
                output_revision=int(revision), scope_hash=footer["scope_hash"], total_count=manifest["row_count"])
            if "base_total_count" in details:
                details["base_total_count"] = manifest["row_count"]
    for key in ("full_content_hash", "result_content_hash"):
        if key in details:
            details[key] = digest
    presentation["metadata"] = details
    metadata.update(presentation=presentation, total_count=manifest["row_count"], projection_revision=context["revision"])
    updated = {**context, "payload_metadata": metadata}
    target = {**manifest, "context_hash": _hash(updated)}
    target["root"] = _hash({"schema": target["schema"], "context_hash": target["context_hash"],
        "row_count": target["row_count"], "buckets": target["bucket_hashes"]})
    return updated, target


def bundle_root_context(metadata, payload):
    """Bind scope and shared definitions/summary without transient preferences."""
    row_schema = _row_hash_schema(payload)
    if "row_hash_schema" in metadata and _row_hash_schema(metadata) != row_schema:
        raise ValueError("FLOW row hash context differs from its payload")
    shared = {key: value for key, value in payload.items()
              if key not in {"rows", "preferences", "paging", "row_hash_schema"}}
    paging = payload.get("paging") or {}
    # Legacy envelopes independently check flat row hashes. Negotiated bucket-row
    # envelopes bind ROW_SCHEMA in their footer and replace those metadata hashes.
    # Paging preferences/legacy identities are validated by the envelope reader.
    shared["query_hash"] = paging.get("query_hash", "")
    mode = payload.get("content_context_schema", "")
    if mode:
        if mode != CONTEXT_SCHEMA:
            raise ValueError("unsupported FLOW content context schema")
        shared = compact_flow_context_metadata(shared)
    return {"schema": SCHEMA, "scope_key": metadata.get("scope_key"),
            "view_key": metadata.get("view_key"), "revision": metadata.get("revision"),
            "payload_metadata": shared,
            **({"row_hash_schema": row_schema} if row_schema else {})}


class _DeferredBucketHashes:
    def __init__(self, loader):
        from threading import Lock

        self.loader = loader
        self.lock = Lock()
        self.values = None

    def __getitem__(self, i):
        with self.lock:
            if self.values is None:
                self.values = self.loader()
                self.loader = None
        return self.values[i]

    def __len__(self):
        return 256


class FlowBucketIndex:
    """Index hashes only; authoritative values stay in the caller's row store.

    Absent row_hash_schema retains the released canonical-row algorithm.
    Template commitments require an explicit context version and cannot be
    selected by a delta. Transport/publication negotiation is a separate gate.
    """

    schema = SCHEMA

    def __init__(self, context, rows, *, parsed_floats=False):
        from .bounded_json import CanonicalJsonEncoder

        encoder = CanonicalJsonEncoder(parsed_floats=parsed_floats)
        self.row_hash_schema = _row_hash_schema(context)
        hasher = _TemplateRowHasher(parsed_floats=parsed_floats) if self.row_hash_schema else None
        buckets = [{} for _ in range(256)]
        for row in rows:
            identity = row.get("row_key")
            bucket = buckets[bucket_id(identity)]
            if identity in bucket:
                raise ValueError("duplicate FLOW row identity")
            bucket[identity] = hasher.hash(row) if hasher is not None else hashlib.sha256(encoder.encode(row)).hexdigest()
        self._set_buckets(context, buckets)

    @classmethod
    def from_verified_block_hashes(cls, context, buckets):
        """Restore per-row commitments authenticated against the actual cache blocks."""
        index = cls.__new__(cls)
        index.row_hash_schema = _row_hash_schema(context)
        index._set_buckets(context, buckets)
        return index

    @classmethod
    def from_checked_page_manifest(cls, manifest, load_hashes):
        """Restore the immutable head; open row digests only when a delta needs them."""
        index = cls.__new__(cls)
        index._context_hash = manifest["context_hash"]
        index.bucket_hashes = tuple(manifest["bucket_hashes"])
        index.row_count = manifest["row_count"]
        index.row_hash_schema = manifest.get("row_hash_schema", "")
        index.root = manifest["root"]
        index._buckets = _DeferredBucketHashes(load_hashes)
        return index

    def _set_buckets(self, context, buckets):
        self._context_hash = _hash(context)
        self._buckets = tuple(MappingProxyType(bucket) for bucket in buckets)
        self.bucket_hashes = tuple(_bucket_hash(bucket) for bucket in buckets)
        self.row_count = sum(map(len, buckets))
        self.root = self._root()

    def _root(self):
        return _hash({"schema": self.schema, "context_hash": self._context_hash,
                      "row_count": self.row_count, "buckets": self.bucket_hashes})

    @property
    def row_content_hash(self):
        """Versioned row commitment, independent of footer/dictionary context."""
        return row_content_hash(self.manifest())

    def changed(self, *, context, upserts=(), deletes=()):
        """Prepare a new index atomically, retaining untouched buckets by identity."""
        if _row_hash_schema(context) != self.row_hash_schema:
            raise ValueError("FLOW delta cannot change its row hash schema")
        hasher = _TemplateRowHasher() if self.row_hash_schema else None
        touched, seen = {}, set()
        for identity in deletes:
            number = bucket_id(identity)
            if identity in seen or identity not in self._buckets[number]:
                raise ValueError("duplicate or missing FLOW deletion")
            seen.add(identity)
            if number not in touched:
                touched[number] = dict(self._buckets[number])
            touched[number].pop(identity)
        for row in upserts:
            identity = row.get("row_key")
            number = bucket_id(identity)
            if identity in seen:
                raise ValueError("conflicting FLOW row update")
            seen.add(identity)
            if number not in touched:
                touched[number] = dict(self._buckets[number])
            touched[number][identity] = hasher.hash(row) if hasher is not None else _hash(row)
        updated = object.__new__(type(self))
        updated.row_hash_schema = self.row_hash_schema
        updated._context_hash = _hash(context)
        buckets, hashes = list(self._buckets), list(self.bucket_hashes)
        for number, rows in touched.items():
            buckets[number] = MappingProxyType(rows)
            hashes[number] = _bucket_hash(rows)
        updated._buckets = tuple(buckets)
        updated.bucket_hashes = tuple(hashes)
        updated.row_count = sum(map(len, buckets))
        updated.root = updated._root()
        return updated

    def manifest(self):
        return {"schema": self.schema, "root": self.root, "row_count": self.row_count,
                "context_hash": self._context_hash, "bucket_hashes": list(self.bucket_hashes),
                **({"row_hash_schema": self.row_hash_schema} if self.row_hash_schema else {})}

    def row_ids(self, number):
        """Iterate bucket identities without scanning the complete row store."""
        if type(number) is not int or not 0 <= number < 256:
            raise ValueError("invalid FLOW bucket")
        return iter(self._buckets[number])

    def row_hashes(self, number):
        """Expose immutable digests for persistence without hashing values again."""
        if type(number) is not int or not 0 <= number < 256:
            raise ValueError("invalid content bucket")
        return self._buckets[number]


def prepare_flow_bucket_patch(manifest, *, base_context, target_context,
                              buckets, before_rows, upserts=(), deletes=()):
    """Derive a FLOW root from server before-images and only touched hash buckets.

    The publication caller owns the authorized scope, locked source facts,
    metadata/summary changes and atomic head/outbox persistence. A client-supplied
    before-image or a locally computed target is never publication authority.
    """
    for context in (base_context, target_context):
        if (not isinstance(context, dict) or context.get("schema") != SCHEMA
                or context.get("view_key") != "flow"
                or not isinstance(context.get("scope_key"), str) or not context["scope_key"]
                or not isinstance(context.get("revision"), str) or not context["revision"]
                or not isinstance(context.get("payload_metadata"), dict)):
            raise ValueError("FLOW content context is malformed")
    if (not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA
            or target_context["scope_key"] != base_context["scope_key"]):
        raise ValueError("FLOW content patch scope or schema mismatch")
    row_schema = _row_hash_schema(base_context)
    if _row_hash_schema(target_context) != row_schema or _row_hash_schema(manifest) != row_schema:
        raise ValueError("FLOW patch row hash schema mismatch")
    result = _prepare_bucket_patch(manifest, schema=SCHEMA, base_context=base_context,
        target_context=target_context, buckets=buckets, before_nodes=before_rows,
        upserts=upserts, deletes=deletes, label="FLOW",
        node_hash=_TemplateRowHasher().hash if row_schema else None)
    if row_schema:
        result["target_manifest"]["row_hash_schema"] = row_schema
    return result


def _prepare_bucket_patch(manifest, *, schema, base_context, target_context,
                          buckets, before_nodes, upserts=(), deletes=(), label, node_hash=None):
    """Shared hash-only patch calculation; public callers bind schema and scope.

    The supplied buckets must be complete and agree with the verified manifest.
    Before-images assert existing values; omitted images assert insertion. No
    persistence, authorization or transaction completion is implied here.
    """
    node_hash = node_hash or _hash
    hashes = manifest.get("bucket_hashes") if isinstance(manifest, dict) else None
    def valid_hash(value):
        return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None
    if (not isinstance(manifest, dict)
            or manifest.get("context_hash") != _hash(base_context) or type(manifest.get("row_count")) is not int
            or manifest["row_count"] < 0 or not isinstance(hashes, list) or len(hashes) != 256
            or not all(valid_hash(value) for value in hashes)
            or manifest.get("root") != _hash({"schema": schema,
                "context_hash": _hash(base_context), "row_count": manifest["row_count"], "buckets": hashes})):
        raise ValueError(f"{label} bucket baseline manifest is invalid")
    upserts, deletes = list(upserts), list(deletes)
    if any(not isinstance(row, dict) for row in upserts):
        raise ValueError(f"{label} bucket upsert is malformed")
    keys = [row.get("row_key") for row in upserts] + deletes
    touched = {bucket_id(key) for key in keys}
    if len(keys) != len(set(keys)):
        raise ValueError(f"{label} bucket patch repeats a node identity")
    if (not isinstance(buckets, dict) or any(type(number) is not int for number in buckets)
            or set(buckets) != touched):
        raise ValueError(f"{label} bucket patch requires exactly its touched buckets")
    working = {}
    for number, rows in buckets.items():
        if (not isinstance(rows, dict) or any(bucket_id(key) != number or not valid_hash(value) for key, value in rows.items())
                or _bucket_hash(rows) != hashes[number]):
            raise ValueError(f"{label} content bucket differs from its baseline manifest")
        working[number] = dict(rows)
    before = {}
    for row in before_nodes:
        if not isinstance(row, dict) or row.get("row_key") not in keys:
            raise ValueError(f"{label} content before-image is outside the patch")
        key = row["row_key"]
        if key in before:
            raise ValueError(f"{label} content before-image repeats a node identity")
        before[key] = node_hash(row)
    for key in keys:
        if working[bucket_id(key)].get(key) != before.get(key):
            raise ValueError(f"{label} content before-image differs from its published baseline")
    removed = []
    for key in deletes:
        if working[bucket_id(key)].pop(key, None) is None:
            raise ValueError(f"{label} bucket deletion is absent from its baseline")
        removed.append(key)
    updates = []
    for row in upserts:
        key = row["row_key"]
        number, digest = bucket_id(key), node_hash(row)
        if working[number].get(key) != digest:
            updates.append({"node_key": key, "bucket_id": number, "node_hash": digest})
            working[number][key] = digest
    count = manifest["row_count"] + sum(len(working[number]) - len(buckets[number]) for number in touched)
    if count < 0:
        raise ValueError(f"{label} bucket patch has an invalid node count")
    target_hashes = list(hashes)
    for number, rows in working.items():
        target_hashes[number] = _bucket_hash(rows)
    target = {"schema": schema, "context_hash": _hash(target_context), "row_count": count,
              "bucket_hashes": target_hashes}
    target["root"] = _hash({"schema": target["schema"], "context_hash": target["context_hash"],
                            "row_count": count, "buckets": target_hashes})
    return {"base_root": manifest["root"], "target_manifest": target, "upserted_hashes": updates,
            "deleted_node_keys": removed,
            "changed_bucket_hashes": {str(number): target_hashes[number] for number in sorted(touched)
                                      if hashes[number] != target_hashes[number]}}
