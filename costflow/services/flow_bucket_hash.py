"""Versioned complete-row hashes with copy-on-write updates to 256 buckets."""

import hashlib
import json
from types import MappingProxyType

SCHEMA = "flow_bucket_root.v1"


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def bucket_id(row_id):
    if not isinstance(row_id, str) or not row_id:
        raise ValueError("FLOW row identity is required")
    return hashlib.sha256(row_id.encode("utf-8")).digest()[0]


def _bucket_hash(rows):
    return _hash([[key, rows[key]] for key in sorted(rows)])


def bundle_root_context(metadata, payload):
    """Bind scope and shared definitions/summary without transient preferences."""
    shared = {key: value for key, value in payload.items()
              if key not in {"rows", "preferences", "paging"}}
    paging = payload.get("paging") or {}
    # Legacy full-table hashes remain independently checked on complete loads.
    # Including them here would force their whole-table reconstruction on deltas.
    shared["query_hash"] = paging.get("query_hash", "")
    return {"schema": SCHEMA, "scope_key": metadata.get("scope_key"),
            "view_key": metadata.get("view_key"), "revision": metadata.get("revision"),
            "payload_metadata": shared}


class FlowBucketIndex:
    """Index hashes only; authoritative values stay in the caller's row store."""

    schema = SCHEMA

    def __init__(self, context, rows):
        buckets = [{} for _ in range(256)]
        for row in rows:
            identity = row.get("row_key")
            bucket = buckets[bucket_id(identity)]
            if identity in bucket:
                raise ValueError("duplicate FLOW row identity")
            bucket[identity] = _hash(row)
        self._context_hash = _hash(context)
        self._buckets = tuple(MappingProxyType(bucket) for bucket in buckets)
        self.bucket_hashes = tuple(_bucket_hash(bucket) for bucket in buckets)
        self.row_count = sum(map(len, buckets))
        self.root = self._root()

    def _root(self):
        return _hash({"schema": self.schema, "context_hash": self._context_hash,
                      "row_count": self.row_count, "buckets": self.bucket_hashes})

    def changed(self, *, context, upserts=(), deletes=()):
        """Prepare a new index atomically, retaining untouched buckets by identity."""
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
            touched[number][identity] = _hash(row)
        updated = object.__new__(type(self))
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
                "context_hash": self._context_hash, "bucket_hashes": list(self.bucket_hashes)}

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
