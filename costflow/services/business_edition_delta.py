"""Authenticated sparse updates between immutable business editions."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import sqlite3
import struct
import zlib

from cryptography.hazmat.primitives.ciphers.aead import AESSIV

from .business_edition_crypto import FORMAT, content_digest

PATCH_FORMAT = b"costflow.business-edition-patch.v1"
STREAM_FORMAT = b"costflow.business-edition-patch.v2\n"
_FRAME_BYTES = 256 * 1024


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


def _common_prefix(old, new, left, right):
    length = min(len(old) - left, len(new) - right)
    matched = 0
    step = 65536
    while matched < length:
        size = min(step, length - matched)
        if old[left+matched:left+matched+size] == new[right+matched:right+matched+size]:
            matched += size
        elif size == 1:
            break
        else:
            step = size // 2
    return matched


def _aligned_edits(old, new):
    """Reuse long unchanged ranges even when an insertion shifts their offsets."""
    if min(len(old), len(new)) < 4096:
        return _edits(old, new)
    parts = []
    left = right = 0
    while left < len(old) and right < len(new):
        size = _common_prefix(old, new, left, right)
        if size:
            parts.append([left, size])
            left += size
            right += size
        if left == len(old) or right == len(new):
            break
        # Probe progressively further into the old value. A match establishes
        # alignment; the next prefix comparison consumes the whole shared run.
        distance = 0
        while left + distance + 48 <= len(old):
            anchor = left + distance
            window = max(2048, distance * 2)
            low = max(right, right + distance - window)
            high = min(len(new), right + distance + window + 48)
            found = new.find(old[anchor:anchor+48], low, high)
            if found >= 0:
                # Extend the match backwards to exclude equal bytes near the edit.
                while anchor > left and found > right and old[anchor-1] == new[found-1]:
                    anchor -= 1
                    found -= 1
                break
            distance = distance * 4 if distance else 64
        else:
            break
        if found > right:
            parts.append([left, anchor-left, _edits(old[left:anchor], new[right:found])])
        left, right = anchor, found
    if right < len(new):
        parts.append([left, len(old)-left, _edits(old[left:], new[right:])])
    return {"parts": parts}


def _patched(old: bytes, delta):
    if isinstance(delta, dict):
        result = bytearray()
        previous = 0
        for part in delta["parts"]:
            start, size = part[:2]
            if (len(part) not in (2, 3) or type(start) is not int or type(size) is not int
                    or not (previous <= start <= start + size <= len(old))):
                raise ValueError("invalid edition copy span")
            block = old[start:start+size]
            result.extend(block if len(part) == 2 else _patched(block, part[2]))
            previous = start + size
        return bytes(result)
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


def _changes(previous, target, key):
    cipher = AESSIV(key)
    directory = "SELECT name,digest FROM entries ORDER BY name"
    prior = iter(previous.execute(directory))
    old = next(prior, None)
    for name, digest in target.execute(directory):
        while old is not None and old[0] < name:
            yield [old[0].hex(), old[1].hex(), "", None]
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
        yield [name.hex(), old_hash.hex() if old_hash else "", digest.hex(), _aligned_edits(old_data, new_data)]
    while old is not None:
        yield [old[0].hex(), old[1].hex(), "", None]
        old = next(prior, None)


def write_patch(previous, target, key, output):
    cipher = AESSIV(key)
    base, head = edition_root(previous), edition_root(target)
    sequence, = target.execute("SELECT sequence FROM edition_format").fetchone()
    context = [STREAM_FORMAT, base.encode(), head.encode(), str(sequence).encode()]
    index = 0

    def write_frame(raw):
        nonlocal index
        encrypted = cipher.encrypt(zlib.compress(raw), [*context, struct.pack(">Q", index)])
        output.write(struct.pack(">I", len(encrypted)))
        output.write(encrypted)
        index += 1

    output.write(STREAM_FORMAT)
    batch = bytearray()
    for change in _changes(previous, target, key):
        line = json.dumps(change, separators=(",", ":")).encode() + b"\n"
        if batch and len(batch) + len(line) > _FRAME_BYTES:
            write_frame(batch)
            batch.clear()
        batch.extend(line)
    if batch:
        write_frame(batch)
    write_frame(b"")
    return base, head


def build_patch(previous, target, key):
    output = io.BytesIO()
    base, head = write_patch(previous, target, key, output)
    return base, head, output.getvalue()


def _read_changes(source, cipher, base, head, sequence):
    binding = [base.encode(), head.encode(), str(sequence).encode()]
    source.seek(0)
    if source.read(len(STREAM_FORMAT)) != STREAM_FORMAT:
        source.seek(0)
        yield from json.loads(zlib.decompress(cipher.decrypt(source.read(), [PATCH_FORMAT, *binding])))
        return
    end = source.seek(0, 2)
    source.seek(len(STREAM_FORMAT))
    index = 0
    while source.tell() < end:
        length = source.read(4)
        if len(length) != 4:
            raise ValueError("truncated edition patch frame")
        size, = struct.unpack(">I", length)
        if size < 16 or size > end - source.tell():
            raise ValueError("invalid edition patch frame size")
        protected = source.read(size)
        raw = zlib.decompress(cipher.decrypt(protected, [STREAM_FORMAT, *binding, struct.pack(">Q", index)]))
        if not raw:
            if source.tell() != end:
                raise ValueError("unexpected data after edition patch")
            return
        for line in io.BytesIO(raw):
            yield json.loads(line)
        index += 1
    raise ValueError("missing final edition patch frame")


def apply_patch(db, key, *, base, head, sequence, patch):
    """Commit all rows together. SQLite readers keep their prior snapshot until commit."""
    cipher = AESSIV(key)
    source = io.BytesIO(patch) if isinstance(patch, (bytes, bytearray)) else patch
    with db:
        db.execute("BEGIN IMMEDIATE")
        previous, cutoff = db.execute("SELECT root,sequence FROM edition_format").fetchone()
        if previous != base or type(sequence) is not int or sequence <= cutoff or edition_root(db) != base:
            raise ValueError("edition patch base mismatch")
        for raw_name, expected, target, edits in _read_changes(source, cipher, base, head, sequence):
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
