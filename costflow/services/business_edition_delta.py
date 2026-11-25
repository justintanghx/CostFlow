"""Authenticated sparse updates between immutable business editions."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
import zlib

from cryptography.hazmat.primitives.ciphers.aead import AESSIV

from .business_edition_crypto import FORMAT, content_digest

PATCH_FORMAT = b"costflow.business-edition-patch.v1"


def edition_root(db: sqlite3.Connection) -> str:
    root = hashlib.sha256(FORMAT.encode())
    for identity, digest in db.execute("SELECT name,digest FROM entries ORDER BY name"):
        root.update(identity)
        root.update(digest)
    return root.hexdigest()


def _edits(old: bytes, new: bytes):
    """At equal offsets transmit just the unequal byte runs, plus any inserted tail."""
    common = min(len(old), len(new))
    end = 0
    if len(old) != len(new):
        # Preserve an unchanged tail across insertions/deletions.
        while end < common and old[-1-end] == new[-1-end]:
            end += 1
    before = old[:len(old)-end] if end else old
    after = new[:len(new)-end] if end else new
    spans = []
    for start in range(0, min(len(before), len(after)), 65536):
        size = min(len(before), len(after), start + 65536) - start
        a, b = before[start:start+size], after[start:start+size]
        if a == b:
            continue
        mask = (int.from_bytes(a, "little") ^ int.from_bytes(b, "little")).to_bytes(size, "little")
        for run in re.finditer(rb"[^\x00]+", mask):
            left, right = run.span()
            spans.append([start+left, base64.b64encode(b[left:right]).decode("ascii")])
    if len(after) > len(before):
        spans.append([len(before), base64.b64encode(after[len(before):]).decode("ascii")])
    return [len(after), end, spans]


def _patched(old: bytes, delta):
    length, tail, spans = delta
    if type(length) is not int or type(tail) is not int or not (0 <= tail <= len(old)) or length < 0:
        raise ValueError("invalid edition patch span")
    source_end = len(old)-tail
    result = bytearray(old[:min(source_end, length)])
    last = 0
    for offset, encoded in spans:
        data = base64.b64decode(encoded, validate=True)
        if type(offset) is not int or not (last <= offset <= len(result)) or offset+len(data) > length:
            raise ValueError("invalid edition patch offset")
        result[offset:offset+len(data)] = data
        last = offset+len(data)
    if len(result) != length:
        raise ValueError("incomplete edition patch")
    if tail:
        result.extend(old[source_end:])
    return bytes(result)


def build_patch(previous, target, key):
    cipher = AESSIV(key)
    base_hash = hashlib.sha256(FORMAT.encode())
    head_hash = hashlib.sha256(FORMAT.encode())
    changes, removed = [], []

    def directory(db, root):
        for name, digest in db.execute("SELECT name,digest FROM entries ORDER BY name"):
            root.update(name)
            root.update(digest)
            yield name, digest

    prior = directory(previous, base_hash)
    old = next(prior, None)
    for name, digest in directory(target, head_hash):
        while old is not None and old[0] < name:
            removed.append([old[0].hex(), old[1].hex(), "", None])
            old = next(prior, None)
        old_hash = None
        if old is not None and old[0] == name:
            old_hash = old[1]
            old = next(prior, None)
        if old_hash == digest:
            continue
        context = [FORMAT.encode(), name]
        old_data = b""
        if old_hash is not None:
            old_body, = previous.execute("SELECT body FROM entries WHERE name=?", (name,)).fetchone()
            old_data = zlib.decompress(cipher.decrypt(old_body, context))
            if content_digest(key, name, old_data) != old_hash:
                raise ValueError("source edition entry digest mismatch")
        new_body, = target.execute("SELECT body FROM entries WHERE name=?", (name,)).fetchone()
        new_data = zlib.decompress(cipher.decrypt(new_body, context))
        if content_digest(key, name, new_data) != digest:
            raise ValueError("target edition entry digest mismatch")
        changes.append([name.hex(), old_hash.hex() if old_hash else "", digest.hex(), _edits(old_data, new_data)])
    while old is not None:
        removed.append([old[0].hex(), old[1].hex(), "", None])
        old = next(prior, None)
    changes.extend(removed)
    base, head = base_hash.hexdigest(), head_hash.hexdigest()
    packed = zlib.compress(json.dumps(changes, separators=(",", ":")).encode(), 6)
    sequence, = target.execute("SELECT sequence FROM edition_format").fetchone()
    return base, head, cipher.encrypt(packed, [PATCH_FORMAT, base.encode(), head.encode(), str(sequence).encode()])


def apply_patch(db, key, *, base, head, sequence, patch):
    """Commit all rows together. SQLite readers keep their prior snapshot until commit."""
    cipher = AESSIV(key)
    changes = json.loads(zlib.decompress(cipher.decrypt(patch, [PATCH_FORMAT, base.encode(), head.encode(), str(sequence).encode()])))
    with db:
        db.execute("BEGIN IMMEDIATE")
        previous, cutoff = db.execute("SELECT root,sequence FROM edition_format").fetchone()
        if previous != base or type(sequence) is not int or sequence <= cutoff or edition_root(db) != base:
            raise ValueError("edition patch base mismatch")
        for raw_name, expected, target, edits in changes:
            name = bytes.fromhex(raw_name)
            stored = db.execute("SELECT body,digest FROM entries WHERE name=?", (name,)).fetchone()
            context = [FORMAT.encode(), name]
            old = zlib.decompress(cipher.decrypt(stored[0], context)) if stored else b""
            actual = content_digest(key, name, old).hex() if stored else ""
            if actual != expected or (stored and stored[1].hex() != actual):
                raise ValueError("edition patch entry mismatch")
            if not target:
                db.execute("DELETE FROM entries WHERE name=?", (name,))
                continue
            raw = _patched(old, edits)
            body = cipher.encrypt(zlib.compress(raw, 1), context)
            digest = content_digest(key, name, raw)
            if digest.hex() != target:
                raise ValueError("edition patch failed content verification")
            db.execute("INSERT OR REPLACE INTO entries VALUES (?,?,?)", (name, body, digest))
        if edition_root(db) != head:
            raise ValueError("edition patch target mismatch")
        db.execute("UPDATE edition_format SET root=?, sequence=?", (head, sequence))
