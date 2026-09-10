"""Large desktop snapshots retain canonical bytes without whole JSON copies."""

import hashlib
import json
import tracemalloc
import zlib

import pytest

from costflow.services.cloud_runtime import (
    _SNAPSHOT_CACHE_ZLIB_PREFIX,
    _compressed_snapshot_payload,
    canonical_content_hash,
)


@pytest.mark.parametrize(
    "payload",
    [
        {"中文": [None, True, False, -0.0, 1.25, 'quotes"\n✓']},
        {2: "two", 1: "one"},
        [float("nan"), float("inf"), -float("inf")],
        {"rows": [{"id": n, "text": "费用" * 100} for n in range(1000)]},
    ],
)
def test_snapshot_hash_and_cache_compression_preserve_existing_bytes(payload):
    expected = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode()
    assert canonical_content_hash(payload) == hashlib.sha256(expected).hexdigest()
    encoded = _compressed_snapshot_payload(payload)
    assert encoded.startswith(_SNAPSHOT_CACHE_ZLIB_PREFIX)
    assert zlib.decompress(encoded[len(_SNAPSHOT_CACHE_ZLIB_PREFIX) :]) == expected


@pytest.mark.parametrize("operation", [canonical_content_hash, _compressed_snapshot_payload])
def test_large_snapshot_encoding_does_not_allocate_a_whole_serialized_copy(operation):
    payload = {"rows": [{"id": n, "text": "费用✓" * 100} for n in range(6000)]}
    expected = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()
    tracemalloc.start()
    try:
        actual = operation(payload)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    if isinstance(actual, bytes):
        actual = hashlib.sha256(
            zlib.decompress(actual[len(_SNAPSHOT_CACHE_ZLIB_PREFIX) :])
        ).hexdigest()
    assert actual == expected
    assert peak < 2 * 1024 * 1024, f"snapshot encoding allocated {peak} temporary bytes"
