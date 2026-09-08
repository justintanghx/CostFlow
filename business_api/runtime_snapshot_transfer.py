"""Publish JSON once and stream desktop envelopes without expanding row objects."""

import gzip
import io
import json
import zlib

from fastapi.responses import StreamingResponse

from .read_models import ReadModelUnavailable

PAYLOAD_GZIP_KEY = "_published_payload_gzip"
CHUNK_BYTES = 256 * 1024
MAX_ENCODED_BYTES = 64 * 1024 * 1024
MAX_JSON_BYTES = 512 * 1024 * 1024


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


def _small_json_subtree(value, shared_subtrees=None):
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


def _bounded_json_parts(value, active, shared_subtrees=None):
    if shared_subtrees:
        entry = shared_subtrees.get(id(value))
        if entry is not None and entry[0] is value:
            yield from entry[1]
            return
    if _small_json_subtree(value, shared_subtrees):
        yield _json(value)
    elif isinstance(value, str):
        yield b'"'
        characters = max(1, min(CHUNK_BYTES, 64 * 1024) // 6)
        for start in range(0, len(value), characters):
            yield _json(value[start:start + characters])[1:-1]
        yield b'"'
    elif isinstance(value, (dict, list, tuple)):
        identity = id(value)
        if identity in active:
            raise ValueError("Circular reference detected")
        active.add(identity)
        try:
            mapping = isinstance(value, dict)
            yield b"{" if mapping else b"["
            for index, item in enumerate(value.items() if mapping else value):
                if index:
                    yield b","
                if mapping:
                    key, item = item
                    yield from _bounded_json_parts(_json_key(key), active, shared_subtrees)
                    yield b":"
                yield from _bounded_json_parts(item, active, shared_subtrees)
            yield b"}" if mapping else b"]"
        finally:
            active.remove(identity)
    else:
        yield _json(value)


def preencode_shared_json(values, *, max_bytes=8 * 1024 * 1024):
    """Encode transaction-owned, read-only directories once within a raw-byte cap.

    Entries retain the source object and immutable JSON parts; callers must not
    mutate these shared inputs while publishing. Identity reuse never crosses
    a transaction. Objects that exceed the optimization budget stay uncached.
    """
    capacity = min(8 * 1024 * 1024, max(0, int(max_bytes)))
    chunk_bytes = min(CHUNK_BYTES, 64 * 1024)
    shared, retained = {}, 0
    for value in values:
        if retained >= capacity:
            break
        identity = id(value)
        if identity in shared:
            continue
        parts, pending, size = [], bytearray(), 0
        for part in _bounded_json_parts(value, set()):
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
    target = io.BytesIO()
    pending = bytearray()
    total = 0
    with gzip.GzipFile(fileobj=target, mode="wb", compresslevel=1, mtime=0) as stream:
        for data in _bounded_json_parts({key: value for key, value in payload.items() if key != "preferences"},
                                        set(), shared_subtrees):
            total += len(data)
            if total > MAX_JSON_BYTES:
                raise ReadModelUnavailable("project desktop JSON exceeds its bounded byte capacity")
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
    return target.getvalue()


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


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
    for part in parts:
        if chunk := encoder.compress(part):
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
