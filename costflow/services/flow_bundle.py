"""Strict streaming reader for the complete FLOW gzip NDJSON protocol."""

import hashlib
import json
import zlib

MAX_ENCODED_BYTES = 64 * 1024 * 1024
MAX_DECODED_BYTES = 512 * 1024 * 1024
CHUNK_BYTES = 64 * 1024


class FlowBundleError(ValueError):
    """No candidate from this transfer may be activated."""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise FlowBundleError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(value):
    raise FlowBundleError("nonfinite JSON number")


def _decoded_chunks(chunks):
    decoder = zlib.decompressobj(31)
    encoded_count = decoded_count = 0
    try:
        for chunk in chunks:
            if not isinstance(chunk, bytes):
                raise FlowBundleError("bundle transport must yield bytes")
            if not chunk:
                continue
            encoded_count += len(chunk)
            if encoded_count > MAX_ENCODED_BYTES or decoder.eof:
                raise FlowBundleError("oversized or trailing gzip data")
            pending = chunk
            while pending:
                decoded = decoder.decompress(pending, CHUNK_BYTES)
                pending = decoder.unconsumed_tail
                decoded_count += len(decoded)
                if decoded_count > MAX_DECODED_BYTES or decoder.unused_data:
                    raise FlowBundleError("oversized or trailing gzip data")
                if decoded:
                    yield decoded
        if not decoder.eof:
            raise FlowBundleError("incomplete gzip stream")
    except zlib.error as exc:
        raise FlowBundleError("invalid gzip stream") from exc


def _fields(value):
    if (not isinstance(value, list) or any(not isinstance(key, str) for key in value)
            or len(set(value)) != len(value)):
        raise FlowBundleError("invalid bundle field order")
    return value


def _restore(fields, values, missing):
    if not isinstance(values, list) or len(values) != len(fields) or not isinstance(missing, list):
        raise FlowBundleError("invalid row array width")
    if (any(type(index) is not int or index < 0 or index >= len(fields) for index in missing)
            or missing != sorted(set(missing)) or any(values[index] is not None for index in missing)):
        raise FlowBundleError("invalid missing-field indices")
    absent = set(missing)
    return {key: values[index] for index, key in enumerate(fields) if index not in absent}


def read_flow_bundle(chunks):
    """Return only after end, gzip checksum/EOF and both content hashes verify."""
    from .cloud_runtime import canonical_flow_content_hash, canonical_snapshot_content_hash

    buffer = bytearray()
    digest = hashlib.sha256()
    header = payload = end = None
    rows = []
    identities = set()
    for chunk in _decoded_chunks(chunks):
        buffer.extend(chunk)
        while (newline := buffer.find(b"\n")) >= 0:
            line = bytes(buffer[:newline + 1])
            del buffer[:newline + 1]
            if end is not None:
                raise FlowBundleError("frame after bundle end")
            try:
                frame = json.loads(line.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_reject_constant)
            except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
                raise FlowBundleError("invalid bundle JSON frame") from exc
            if not isinstance(frame, dict):
                raise FlowBundleError("bundle frame must be an object")
            kind = frame.get("type")
            if header is None:
                if (kind != "header" or frame.get("protocol") != "flow_bundle.v1"
                        or frame.get("row_encoding") != "normalized-row-arrays.v1"
                        or frame.get("preferences_resource") != "/runtime/flow/preferences"
                        or not isinstance(frame.get("envelope"), dict)
                        or type(frame.get("expected_rows")) is not int or frame["expected_rows"] < 0):
                    raise FlowBundleError("invalid bundle header")
                header = frame
                row_fields = _fields(header.get("row_fields"))
                value_fields = _fields(header.get("value_fields"))
                if "values" in row_fields:
                    raise FlowBundleError("nested values field in row schema")
            elif payload is None:
                if kind != "dictionary" or not isinstance(frame.get("payload_metadata"), dict):
                    raise FlowBundleError("bundle dictionary missing")
                payload = frame["payload_metadata"]
                if "rows" in payload:
                    raise FlowBundleError("dictionary contains rows")
            elif kind == "rows":
                if not isinstance(frame.get("rows"), list) or not frame["rows"]:
                    raise FlowBundleError("invalid rows frame")
                for entry in frame["rows"]:
                    if not isinstance(entry, list) or len(entry) != 4:
                        raise FlowBundleError("invalid bundle row")
                    row = _restore(row_fields, entry[0], entry[2])
                    row["values"] = _restore(value_fields, entry[1], entry[3])
                    identity = row.get("row_key")
                    if not isinstance(identity, str) or not identity or identity in identities:
                        raise FlowBundleError("invalid or duplicate row identity")
                    identities.add(identity)
                    rows.append(row)
                    if len(rows) > header["expected_rows"]:
                        raise FlowBundleError("bundle row count exceeded")
            elif kind == "end":
                if (frame.get("complete") is not True or type(frame.get("actual_rows")) is not int
                        or frame["actual_rows"] != len(rows) or len(rows) != header["expected_rows"]
                        or frame.get("body_sha256") != digest.hexdigest()):
                    raise FlowBundleError("bundle end count or digest mismatch")
                end = frame
            else:
                raise FlowBundleError("unexpected bundle frame")
            if kind != "end":
                digest.update(line)
    if buffer or end is None or payload is None:
        raise FlowBundleError("incomplete bundle")
    metadata = header["envelope"]
    if "paging" in payload and not isinstance(payload["paging"], dict):
        raise FlowBundleError("invalid bundle paging identity")
    if (metadata.get("view_key") != "flow" or payload.get("view_key") != "flow"
            or payload.get("complete") is not True or metadata.get("next_cursor")
            or (payload.get("paging") or {}).get("has_more")
            or (payload.get("paging") or {}).get("next_cursor")
            or metadata.get("total_count") != len(rows) or payload.get("total_count") != len(rows)):
        raise FlowBundleError("bundle completion identity mismatch")
    payload["rows"] = rows
    content_hash = canonical_flow_content_hash(rows)
    if (end.get("full_content_hash") != content_hash or metadata.get("full_content_hash") != content_hash
            or canonical_snapshot_content_hash(payload) != metadata.get("content_hash")):
        raise FlowBundleError("bundle content hash mismatch")
    return {**metadata, "payload": payload}
