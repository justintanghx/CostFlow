"""Authenticated, random-access release data. Decrypt only the requested record."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import struct
import zlib

FORMAT = "costflow.business-edition.v1"


def key_id(key: bytes) -> str:
    if len(key) != 64:
        raise ValueError("invalid business edition key")
    return hashlib.sha256(key).hexdigest()


def org_key(master: bytes, org: str) -> bytes:
    if len(master) < 32 or not org:
        raise ValueError("business edition key is not configured")
    return hmac.digest(master, b"CostFlow business edition v1\x00" + org.encode(), "sha512")


def lookup(key: bytes, *parts: str) -> bytes:
    identity = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()
    return hmac.digest(key, b"lookup\x00" + identity, "sha256")


def content_digest(key, identity, raw):
    digest = hmac.new(key, b"content\x00" + identity, hashlib.sha256)
    digest.update(raw)
    return digest.digest()


def frame(header, body: bytes) -> bytes:
    content = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode()
    return struct.pack(">I", len(content)) + content + body


def unframe(data: bytes):
    if len(data) < 4:
        raise ValueError("truncated business edition record")
    length, = struct.unpack(">I", data[:4])
    if length > len(data) - 4:
        raise ValueError("invalid edition record")
    return json.loads(data[4:4 + length]), data[4 + length:]


def write_entry(db, cipher, key, raw, *parts):
    identity = lookup(key, *parts)
    digest = content_digest(key, identity, raw)
    body = cipher.encrypt(zlib.compress(raw, 1), [FORMAT.encode(), identity])
    db.execute("INSERT OR REPLACE INTO entries(name,body,digest) VALUES(?,?,?)", (identity, body, digest))


def read_entry(db, key, *parts):
    from cryptography.hazmat.primitives.ciphers.aead import AESSIV

    identity = lookup(key, *parts)
    row = db.execute("SELECT body,digest FROM entries WHERE name=?", (identity,)).fetchone()
    if row is None:
        return None
    raw = zlib.decompress(AESSIV(key).decrypt(row[0], [FORMAT.encode(), identity]))
    if not hmac.compare_digest(content_digest(key, identity, raw), row[1]):
        raise ValueError("business edition content digest mismatch")
    return raw


def decode_key(value: str, expected: str) -> bytes:
    key = base64.b64decode(value, validate=True)
    if not hmac.compare_digest(key_id(key), expected):
        raise ValueError("business edition key identity mismatch")
    return key


def edition_root(db) -> str:
    root = hashlib.sha256(FORMAT.encode())
    for identity, digest in db.execute("SELECT name,digest FROM entries ORDER BY name"):
        root.update(identity)
        root.update(digest)
    return root.hexdigest()
