"""Bounded ephemeral capture reuse, never an authorization or durable job store."""
import gzip
import json
import threading
import time
import uuid
from copy import deepcopy
from functools import wraps

from .source_import_changes import source_content_hash

MAX_BYTES = 32 * 1024 * 1024
MAX_EXPANDED_BYTES = 100 * 1024 * 1024
TTL_SECONDS = 600
_ENTRIES = {}
_LOCK = threading.RLock()


def _locked(function):
    @wraps(function)
    def call(*args, **kwargs):
        with _LOCK:
            return function(*args, **kwargs)
    return call


def business_snapshot(rows, source_key):
    result = {}
    for row in rows:
        value = dict(row)
        raw = value.get("raw_json") or {}
        if isinstance(raw, str):
            raw = json.loads(raw)
        if isinstance(raw, dict):
            raw = deepcopy(raw)
            raw.pop("_original_form", None)
            value["raw_json"] = raw
        result[row["record_key"]] = source_content_hash(value, source_key)
    return result


def _prune():
    now = time.monotonic()
    for key in list(_ENTRIES):
        if _ENTRIES[key][1] < now:
            del _ENTRIES[key]


@_locked
def put_capture(owner, snapshots, bound):
    _prune()
    # Compress records separately: a 25/250-row continuation never inflates the
    # complete capture again. All byte budgets still cover the complete entry.
    records = {}
    expanded = compressed_size = 0
    for item in bound:
        key = tuple(item["source_identity"])
        if key in records:
            raise ValueError("original_form_source_identity_not_unique")
        encoded = json.dumps(item, ensure_ascii=False).encode()
        expanded += len(encoded)
        if expanded > MAX_EXPANDED_BYTES:
            raise ValueError("original_form_capture_byte_limit")
        records[key] = gzip.compress(encoded)
        compressed_size += len(records[key])
        if compressed_size > MAX_BYTES:
            raise ValueError("original_form_capture_byte_limit")
    while _ENTRIES and (len(_ENTRIES) >= 2 or sum(v[2]["size"] for v in _ENTRIES.values()) + compressed_size > MAX_BYTES):
        del _ENTRIES[next(iter(_ENTRIES))]
    key = str(uuid.uuid4())
    _ENTRIES[key] = (owner, time.monotonic()+TTL_SECONDS,
                     {"proof": deepcopy(snapshots), "records": records, "size": compressed_size})
    return key


@_locked
def get_capture(key, owner, snapshots, identities=None):
    _prune()
    value = _ENTRIES.get(key)
    if value is None:
        raise ValueError("original_form_capture_expired")
    if value[0] != owner:
        raise ValueError("original_form_capture_owner_mismatch")
    if value[2]["proof"] != snapshots:
        raise ValueError("original_form_capture_source_changed")
    records = value[2]["records"]
    keys = tuple(records) if identities is None else tuple(map(tuple, identities))
    if not set(keys) <= records.keys():
        raise ValueError("original_form_capture_source_changed")
    return [json.loads(gzip.decompress(records[key])) for key in keys]


@_locked
def advance_capture(key, owner, before, after):
    """Only the official service calls this after its original durable commit.

    This cache is not authority. Every use still checks the complete live source
    proof and the sealed receipt under the source write gate.
    """
    _prune()
    value = _ENTRIES.get(key)
    if value is None:
        return
    if value[0] != owner or value[2]["proof"] not in (before, after):
        raise ValueError("original_form_capture_source_changed")
    value[2]["proof"] = deepcopy(after)
