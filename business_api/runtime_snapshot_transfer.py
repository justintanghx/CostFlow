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


def encode_published_payload(payload):
    """Exclude per-user preferences; never make a second full JSON string."""
    target = io.BytesIO()
    pending = bytearray()
    total = 0
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    with gzip.GzipFile(fileobj=target, mode="wb", compresslevel=1, mtime=0) as stream:
        for token in encoder.iterencode({key: value for key, value in payload.items() if key != "preferences"}):
            data = token.encode("utf-8")
            total += len(data)
            if total > MAX_JSON_BYTES:
                raise ReadModelUnavailable("project desktop JSON exceeds its bounded byte capacity")
            pending.extend(data)
            if len(pending) >= CHUNK_BYTES:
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
