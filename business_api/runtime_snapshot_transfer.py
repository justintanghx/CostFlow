"""Publish JSON once and stream desktop envelopes without expanding row objects."""

import gzip
import hashlib
import io
import json
import zlib

from fastapi.responses import StreamingResponse

from .read_models import ReadModelUnavailable

PAYLOAD_GZIP_KEY = "_published_payload_gzip"
CHUNK_BYTES = 256 * 1024
MAX_ENCODED_BYTES = 64 * 1024 * 1024
MAX_JSON_BYTES = 512 * 1024 * 1024


class CanonicalJsonSubtrees(dict):
    """Transaction-owned pieces produced with the project's canonical encoder."""


def _flat_small_json_subtree(value, limit):
    """Bound shallow scalar facts without emitting one Python token per value."""
    kind = type(value)
    length = len(value)
    if length > 1024:
        return False
    size = 2 + 2 * length
    values = value.values() if kind is dict else value
    for item in values:
        scalar = type(item)
        if scalar is str:
            size += 2 + 6 * len(item)
        elif scalar is int:
            size += int.bit_length(item) + 5
        elif scalar is float:
            size += 32
        elif item is None or scalar is bool:
            size += 7
        else:
            return False
        if size > limit:
            return False
    if kind is dict:
        try:
            size += 2 * length + 6 * sum(map(str.__len__, value))
        except TypeError:
            return False
    return size <= limit


def _small_json_subtree(value, shared_subtrees=None, *, canonical=False):
    """Bound each C encoder call without traversing a large container twice."""
    pending = [value]
    nodes, size = 256, 0
    limit = min(CHUNK_BYTES, 64 * 1024)
    while pending:
        item = pending.pop()
        nodes -= 1
        if nodes < 0:
            return False
        if isinstance(item, str):
            size += 2 + 6 * len(item)  # Worst-case JSON escaping exceeds UTF-8 width.
        elif type(item) is dict:
            if shared_subtrees and id(item) in shared_subtrees:
                return False
            length = len(item)
            if length * 2 + len(pending) > nodes:
                return item is value and _flat_small_json_subtree(item, limit)
            size += 2 + 2 * length
            try:
                # Authority descriptors repeat these string keys at every row.
                # Count their exact same conservative bound in C, without one
                # Python stack entry/type-dispatch pass per individual key.
                key_bytes = 2 * length + 6 * sum(map(str.__len__, item))
            except TypeError:
                if canonical:
                    raise TypeError("canonical project JSON requires string object keys") from None
                # JSON also accepts numeric/bool/null keys. Keep their original
                # scalar accounting, including rejection of unsupported keys.
                for key, child in item.items():
                    pending.extend((key, child))
            else:
                nodes -= length
                size += key_bytes
                pending.extend(item.values())
        elif isinstance(item, dict):
            if shared_subtrees and id(item) in shared_subtrees:
                return False
            # Subclasses can expose different JSON content through items().
            if len(item) * 2 + len(pending) > nodes:
                return False
            size += 2 + 2 * len(item)
            for key, child in item.items():
                if canonical and not isinstance(key, str):
                    raise TypeError("canonical project JSON requires string object keys")
                pending.extend((key, child))
        elif isinstance(item, (list, tuple)):
            if shared_subtrees and id(item) in shared_subtrees:
                return False
            if len(item) + len(pending) > nodes:
                return item is value and type(item) in (list, tuple) and _flat_small_json_subtree(item, limit)
            size += 2 + len(item)
            pending.extend(item)
        elif item is None or isinstance(item, bool):
            size += 7  # Includes quotes when the value occurs as an object key.
        elif isinstance(item, int):
            size += int.bit_length(item) + 5
        elif isinstance(item, float):
            size += 32
        else:
            size += 5  # None/bools; the encoder still rejects unsupported values.
        if size > limit:
            return False
    return True


def _json_key(key):
    if isinstance(key, str):
        return key
    if key is True:
        return "true"
    if key is False:
        return "false"
    if key is None:
        return "null"
    if isinstance(key, (int, float)):
        return json.dumps(key, allow_nan=False)
    raise TypeError("JSON object keys must be str, int, float, bool or None")


def _bounded_json_parts(value, active, shared_subtrees=None, *, canonical=False):
    encode_json = _canonical_json if canonical else _json
    if shared_subtrees:
        entry = shared_subtrees.get(id(value))
        if entry is not None and entry[0] is value:
            yield from entry[1]
            return
    if _small_json_subtree(value, shared_subtrees, canonical=canonical):
        yield encode_json(value)
    elif isinstance(value, str):
        yield b'"'
        characters = max(1, min(CHUNK_BYTES, 64 * 1024) // 6)
        for start in range(0, len(value), characters):
            yield encode_json(value[start:start + characters])[1:-1]
        yield b'"'
    elif isinstance(value, (dict, list, tuple)):
        identity = id(value)
        if identity in active:
            raise ValueError("Circular reference detected")
        active.add(identity)
        try:
            mapping = isinstance(value, dict)
            yield b"{" if mapping else b"["
            items = value.items() if mapping else value
            if mapping and canonical:
                # Project facts are JSON-frozen before publication. Sorting
                # numeric keys after coercion would not match json.dumps.
                if any(not isinstance(key, str) for key in value):
                    raise TypeError("canonical project JSON requires string object keys")
                items = sorted(items)
            for index, item in enumerate(items):
                if index:
                    yield b","
                if mapping:
                    key, item = item
                    yield from _bounded_json_parts(_json_key(key), active, shared_subtrees, canonical=canonical)
                    yield b":"
                yield from _bounded_json_parts(item, active, shared_subtrees, canonical=canonical)
            yield b"}" if mapping else b"]"
        finally:
            active.remove(identity)
    else:
        yield encode_json(value)


def preencode_shared_json(values, *, max_bytes=8 * 1024 * 1024):
    """Encode transaction-owned, read-only directories once within a raw-byte cap.

    Entries retain the source object and immutable JSON parts; callers must not
    mutate these shared inputs while publishing. Identity reuse never crosses
    a transaction. Objects that exceed the optimization budget stay uncached.
    """
    return _preencode_json(values, max_bytes=max_bytes, canonical=False)


def preencode_project_json(values, *, max_bytes=8 * 1024 * 1024):
    """Replace the project directory cache with canonical pieces, at the same cap."""
    return _preencode_json(values, max_bytes=max_bytes, canonical=True)


def _preencode_json(values, *, max_bytes, canonical):
    capacity = min(8 * 1024 * 1024, max(0, int(max_bytes)))
    chunk_bytes = min(CHUNK_BYTES, 64 * 1024)
    shared, retained = CanonicalJsonSubtrees() if canonical else {}, 0
    for value in values:
        if retained >= capacity:
            break
        identity = id(value)
        if identity in shared:
            continue
        parts, pending, size = [], bytearray(), 0
        for part in _bounded_json_parts(value, set(), canonical=canonical):
            size += len(part)
            if retained + size > capacity:
                break
            pending.extend(part)
            while len(pending) >= chunk_bytes:
                parts.append(bytes(pending[:chunk_bytes]))
                del pending[:chunk_bytes]
        else:
            if pending:
                parts.append(bytes(pending))
            shared[identity] = (value, tuple(parts))
            retained += size
    return shared


def encode_published_payload(payload, *, shared_subtrees=None):
    """C-encode bounded subtrees without retaining another full JSON string."""
    return _encode_payload(payload, shared_subtrees=shared_subtrees, canonical=False)[0]


def encode_project_facts(payload, *, shared_subtrees=None, include_size=False):
    """Hash and compress precisely the same bounded canonical UTF-8 pieces."""
    if shared_subtrees is not None and not isinstance(shared_subtrees, CanonicalJsonSubtrees):
        raise TypeError("project publication requires a canonical subtree cache")
    result = _encode_payload(payload, shared_subtrees=shared_subtrees, canonical=True)
    return result if include_size else result[:2]


def _encode_payload(payload, *, shared_subtrees, canonical):
    target = io.BytesIO()
    pending = bytearray()
    total = 0
    digest = hashlib.sha256() if canonical else None
    with gzip.GzipFile(fileobj=target, mode="wb", compresslevel=1, mtime=0) as stream:
        for data in _bounded_json_parts({key: value for key, value in payload.items() if key != "preferences"},
                                        set(), shared_subtrees, canonical=canonical):
            total += len(data)
            if total > MAX_JSON_BYTES:
                raise ReadModelUnavailable("project desktop JSON exceeds its bounded byte capacity")
            if digest is not None:
                digest.update(data)
            offset = 0
            while offset < len(data):
                count = min(CHUNK_BYTES - len(pending), len(data) - offset)
                pending.extend(data[offset:offset + count])
                offset += count
                if len(pending) == CHUNK_BYTES:
                    stream.write(pending)
                    pending.clear()
                    if target.tell() > MAX_ENCODED_BYTES:
                        raise ReadModelUnavailable("project desktop transfer exceeds its bounded byte capacity")
        stream.write(pending)
    if target.tell() > MAX_ENCODED_BYTES:
        raise ReadModelUnavailable("project desktop transfer exceeds its bounded byte capacity")
    return target.getvalue(), digest.hexdigest() if digest is not None else None, total


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _canonical_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
                      sort_keys=True).encode("utf-8")


def _envelope_parts(envelope, encoded, preferences):
    # The published payload is a nonempty JSON object. Retain only its last
    # byte so the request's own preferences can be inserted before its brace.
    yield _json(envelope)[:-1] + b',"payload":'
    tail = b""
    with gzip.GzipFile(fileobj=io.BytesIO(encoded), mode="rb") as stream:
        while chunk := stream.read(CHUNK_BYTES):
            data = tail + chunk
            yield data[:-1]
            tail = data[-1:]
    if tail != b"}":
        raise ReadModelUnavailable("published desktop transfer is malformed")
    yield b',"preferences":' + _json(preferences) + b"}}"


def _compressed(parts):
    # One standard gzip member works with both urllib and HTTP client decoders.
    # Compression runs in StreamingResponse's worker iterator, off the API loop.
    encoder = zlib.compressobj(level=1, wbits=31)
    pending = bytearray()
    for part in parts:
        if len(part) <= CHUNK_BYTES - len(pending):
            pending.extend(part)
            if len(pending) == CHUNK_BYTES:
                if chunk := encoder.compress(pending):
                    yield chunk
                pending.clear()
            continue
        view = memoryview(part)
        offset = 0
        while offset < len(view):
            count = min(CHUNK_BYTES - len(pending), len(view) - offset)
            pending.extend(view[offset:offset + count])
            offset += count
            if len(pending) == CHUNK_BYTES:
                if chunk := encoder.compress(pending):
                    yield chunk
                pending.clear()
    if pending:
        if chunk := encoder.compress(pending):
            yield chunk
    yield encoder.flush()


def accepts_gzip(header):
    for value in header.split(","):
        coding, *parameters = value.strip().lower().split(";")
        if coding != "gzip":
            continue
        try:
            return all(float(item.strip().split("=", 1)[1]) > 0
                       for item in parameters if item.strip().startswith("q="))
        except (ValueError, IndexError):
            return False
    return False


def published_snapshot_response(envelope, payload, *, accept_encoding):
    encoded = payload[PAYLOAD_GZIP_KEY]
    metadata = envelope.model_dump(mode="json", exclude={"payload"})
    parts = _envelope_parts(metadata, encoded, payload["preferences"])
    headers = {"Vary": "Accept-Encoding", "Cache-Control": "private, no-store"}
    if accepts_gzip(accept_encoding):
        headers["Content-Encoding"] = "gzip"
        parts = _compressed(parts)
    return StreamingResponse(parts, media_type="application/json", headers=headers)


FLOW_BUNDLE_GZIP_KEY = "_published_flow_bundle_gzip"
FLOW_BUNDLE_PROTOCOL = "flow_bundle.v1"
FLOW_BUNDLE_MEDIA_TYPE = "application/x-costflow-flow-bundle+ndjson"


_FLOW_SHARED_VECTOR_FIELDS = frozenset({"record_row_ids", "record_project_ids", "project_ids"})


def _flow_shared_vectors(rows):
    counts = {}
    for row in rows:
        for source in (row, row["values"]):
            for field in _FLOW_SHARED_VECTOR_FIELDS:
                value = source.get(field)
                if isinstance(value, (list, tuple)) and len(value) >= 2 and all(isinstance(item, str) for item in value):
                    key = tuple(value)
                    counts[key] = counts.get(key, 0) + 1
    vectors = [key for key, count in counts.items() if count > 1]
    return vectors, {key: index for index, key in enumerate(vectors)}


def _flow_row_array(fields, source, vector_indices):
    values, references = [], []
    for index, field in enumerate(fields):
        value = source.get(field)
        vector = (tuple(value) if field in _FLOW_SHARED_VECTOR_FIELDS and isinstance(value, (list, tuple))
                  and all(isinstance(item, str) for item in value) else None)
        reference = vector_indices.get(vector)
        if reference is not None:
            references.append([index, reference])
            value = None
        values.append(value)
    return values, references


_FLOW_EDIT_FIXED = frozenset({"operation", "entity_type", "field_key", "revision_scope", "options_source"})
_FLOW_EDIT_FIELDS = frozenset({"recognized_project_name", "recognized_cost_code", "split_amount",
                              "include_in_dynamic", "remark", "recognized_vendor_name", "attributed_contract"})


def _flow_edit_template(field, descriptor):
    if (field not in _FLOW_EDIT_FIELDS or not isinstance(descriptor, dict)
            or set(descriptor) - (_FLOW_EDIT_FIXED | {"entity_id", "expected_revision", "payload"})
            or not isinstance(descriptor.get("payload"), dict)
            or not isinstance(descriptor.get("entity_id"), str)
            or type(descriptor.get("expected_revision")) is not int):
        return None
    fixed = {key: value for key, value in descriptor.items() if key in _FLOW_EDIT_FIXED}
    payload_field = descriptor["payload"].get("field_key")
    if any(not isinstance(value, str) for value in fixed.values()) or (payload_field is not None and not isinstance(payload_field, str)):
        return None
    fixed_payload = {"field_key": payload_field} if "field_key" in descriptor["payload"] else {}
    key = (field, tuple(sorted(fixed.items())), tuple(fixed_payload.items()))
    return key, {"field": field, "descriptor": fixed, "payload": fixed_payload}


def _flow_edit_catalog(rows):
    templates, indices = [], {}
    for row in rows:
        mutations = row.get("field_mutations")
        if not isinstance(mutations, dict):
            continue
        if "flow_amount" in mutations:
            raise ReadModelUnavailable("FLOW bundle cannot publish an original amount edit route")
        for field, descriptor in mutations.items():
            result = _flow_edit_template(field, descriptor)
            if result is not None and result[0] not in indices:
                indices[result[0]] = len(templates)
                templates.append(result[1])
    return templates, indices


def _flow_edit_bindings(mutations, indices):
    if not isinstance(mutations, dict):
        return None
    bindings = []
    for field, descriptor in mutations.items():
        result = _flow_edit_template(field, descriptor)
        if result is None:
            return None  # Unrecognized legacy descriptors remain lossless inline values.
        bindings.append([indices[result[0]], descriptor["entity_id"], descriptor["expected_revision"],
                         {key: value for key, value in descriptor["payload"].items() if key != "field_key"}])
    return bindings


def _flow_bundle_parts(metadata, payload):
    """Emit lossless row arrays; the end digest covers exact preceding frame bytes."""
    rows = payload["rows"]
    row_fields = sorted({key for row in rows for key in row if key != "values"})
    value_fields = sorted({key for row in rows for key in row["values"]})
    vectors, vector_indices = _flow_shared_vectors(rows)
    edit_templates, edit_indices = _flow_edit_catalog(rows)
    digest = hashlib.sha256()
    decoded_bytes = 0

    def emit(frame, *, hashed=True):
        nonlocal decoded_bytes
        for part in _bounded_json_parts(frame, set()):
            decoded_bytes += len(part)
            if decoded_bytes > MAX_JSON_BYTES:
                raise ReadModelUnavailable("complete FLOW bundle exceeds its decoded byte limit")
            if hashed:
                digest.update(part)
            yield part
        decoded_bytes += 1
        if decoded_bytes > MAX_JSON_BYTES:
            raise ReadModelUnavailable("complete FLOW bundle exceeds its decoded byte limit")
        if hashed:
            digest.update(b"\n")
        yield b"\n"

    yield from emit({"type": "header", "protocol": FLOW_BUNDLE_PROTOCOL,
        "bucket_root_schema": "flow_bucket_root.v1",
        "row_encoding": "normalized-row-arrays.v3", "envelope": metadata,
        "preferences_resource": "/runtime/flow/preferences",
        "expected_rows": len(rows), "row_fields": row_fields, "value_fields": value_fields})
    yield from emit({"type": "dictionary", "payload_metadata": {
        key: value for key, value in payload.items() if key != "rows"}, "shared_vectors": vectors, "edit_templates": edit_templates})
    for row in rows:
        values = row["values"]
        row_array, row_refs = _flow_row_array(row_fields, row, vector_indices)
        value_array, value_refs = _flow_row_array(value_fields, values, vector_indices)
        edit_bindings = _flow_edit_bindings(row.get("field_mutations"), edit_indices)
        if edit_bindings is not None:
            row_array[row_fields.index("field_mutations")] = None
        yield from emit({"type": "rows", "rows": [[
            row_array, value_array,
            [index for index, key in enumerate(row_fields) if key not in row],
            [index for index, key in enumerate(value_fields) if key not in values],
            row_refs, value_refs, edit_bindings,
        ]]})
    from costflow.services.flow_bucket_hash import FlowBucketIndex, bundle_root_context

    buckets = FlowBucketIndex(bundle_root_context(metadata, payload), rows)
    yield from emit({"type": "end", "bucket_manifest": buckets.manifest(), "actual_rows": len(rows),
        "full_content_hash": metadata["full_content_hash"],
        "body_sha256": digest.hexdigest(), "complete": True}, hashed=False)


def encode_flow_bundle(metadata, payload):
    """Publish the protocol body once; request preferences are separate metadata."""
    rows = payload.get("rows")
    paging = payload.get("paging") or {}
    if (payload.get("view_key") != "flow" or payload.get("complete") is not True
            or not isinstance(rows, list) or len(rows) != payload.get("total_count")
            or paging.get("has_more") or paging.get("next_cursor")
            or any(not isinstance(row, dict) or not isinstance(row.get("values"), dict) for row in rows)):
        raise ReadModelUnavailable("FLOW bundle requires a verified complete row payload")
    output = io.BytesIO()
    for chunk in _compressed(_flow_bundle_parts(metadata, {**payload, "preferences": {}})):
        output.write(chunk)
        if output.tell() > MAX_ENCODED_BYTES:
            raise ReadModelUnavailable("complete FLOW bundle exceeds its encoded byte limit")
    return output.getvalue()


def flow_bundle_response(payload):
    """Send published gzip directly; never decode it to add request preferences."""
    encoded = payload[FLOW_BUNDLE_GZIP_KEY]
    return StreamingResponse(
        (encoded[offset:offset + CHUNK_BYTES] for offset in range(0, len(encoded), CHUNK_BYTES)),
        media_type=FLOW_BUNDLE_MEDIA_TYPE, headers={
            "Content-Encoding": "gzip", "Content-Length": str(len(encoded)),
            "X-CostFlow-Flow-Bundle": FLOW_BUNDLE_PROTOCOL,
            "Vary": "Accept-Encoding, X-CostFlow-Flow-Bundle", "Cache-Control": "private, no-store",
        },
    )
