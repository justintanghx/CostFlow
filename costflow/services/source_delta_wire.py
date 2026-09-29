"""Lossless bounded transport for a single atomic source delta commit."""

import base64
import binascii
import json
import zlib

SOURCE_DELTA_ENCODING = "source.delta.gzip.v1"
# 40k real-shaped source rows exceed the ordinary 8 MiB wire budget. Bound
# expansion separately; this does not change raw source values or row hashes.
MAX_SOURCE_DELTA_EXPANDED_BYTES = 128 * 1024 * 1024


class SourceDeltaSizeError(ValueError):
    pass


def encode_compressed_source_delta(body, *, wire_limit):
    compressor = zlib.compressobj(wbits=31)
    compressed = bytearray()
    pending = bytearray()
    expanded = 0
    # Reserve the JSON envelope and base64 expansion before retaining data.
    compressed_limit = max(0, (wire_limit - 128) // 4 * 3)

    def retain(part):
        if len(compressed) + len(part) > compressed_limit:
            raise SourceDeltaSizeError("compressed source delta exceeds the wire limit")
        compressed.extend(part)

    for text in json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).iterencode(body):
        part = text.encode("utf-8")
        expanded += len(part)
        if expanded > MAX_SOURCE_DELTA_EXPANDED_BYTES:
            raise SourceDeltaSizeError("source delta exceeds the expanded size limit")
        pending.extend(part)
        if len(pending) >= 65536:
            retain(compressor.compress(pending))
            pending.clear()
    retain(compressor.compress(pending))
    retain(compressor.flush())
    encoded = json.dumps({"encoding": SOURCE_DELTA_ENCODING,
                          "payload": base64.b64encode(compressed).decode("ascii")},
                         separators=(",", ":")).encode("ascii")
    if len(encoded) > wire_limit:
        raise SourceDeltaSizeError("compressed source delta exceeds the wire limit")
    return encoded


def decode_source_delta(payload):
    """Call only after import authorization. Reject truncation/trailing members."""
    try:
        compressed = base64.b64decode(payload, validate=True)
        decompressor = zlib.decompressobj(wbits=31)
        decoded = decompressor.decompress(compressed, MAX_SOURCE_DELTA_EXPANDED_BYTES + 1)
    except (ValueError, binascii.Error, zlib.error) as exc:
        raise ValueError("invalid compressed source delta") from exc
    if len(decoded) > MAX_SOURCE_DELTA_EXPANDED_BYTES:
        raise SourceDeltaSizeError("source delta exceeds the expanded size limit")
    if not decompressor.eof or decompressor.unused_data or decompressor.unconsumed_tail:
        raise ValueError("incomplete or trailing compressed source delta")
    return decoded
