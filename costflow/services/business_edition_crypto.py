"""Authenticated, random-access release data. Decrypt only the requested record."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sqlite3
import struct
import zlib
from contextlib import closing
from pathlib import Path

FORMAT = "costflow.business-edition.v1"
PAGED_FORMAT = "costflow.business-edition.v2"
SHARED_VIEW_FORMAT = "costflow.business-edition.v3"
SUPPORTED_FORMATS = frozenset((FORMAT, PAGED_FORMAT, SHARED_VIEW_FORMAT))
FINANCIAL_HISTORY = "business_project_financial_publications"
HISTORY_PAGE = "financial_publication_page.v1"
VIEW_DICTIONARY = "view_dictionary.v1"
VIEW_PREFIX = b"CFVD\x01"
ZSTD_FRAME = b"\x28\xb5\x2f\xfd"
VIEW_DICTIONARY_LIMIT = 1 << 20


def create_view_dictionary_table(db):
    # Physical encoding metadata stays outside the logical record directory:
    # repacking a seed must keep the same identity for its existing local edits.
    db.execute("CREATE TABLE view_dictionaries(name BLOB PRIMARY KEY,body BLOB NOT NULL,"
               "digest BLOB NOT NULL) WITHOUT ROWID")


def financial_history_page(identity):
    """Locate a publication in a stable block of 256 revisions for one project."""
    try:
        values = json.loads(identity)
    except (ValueError, TypeError):
        return None
    if not isinstance(values, list) or len(values) != 3:
        return None
    org, revision, project = values
    if not isinstance(org, str) or not org or not isinstance(project, str) or not project:
        return None
    if type(revision) is not int or revision < 0:
        return None
    return json.dumps([org, project, revision // 256], ensure_ascii=False, separators=(",", ":"))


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


def sealed_entry(cipher, key, parts, raw, encoded=None):
    identity = lookup(key, *parts)
    body = cipher.encrypt(zlib.compress(raw, 1) if encoded is None else encoded, [FORMAT.encode(), identity])
    return identity, body, content_digest(key, identity, raw)


def write_entry(db, cipher, key, raw, *parts):
    db.execute("INSERT OR REPLACE INTO entries(name,body,digest) VALUES(?,?,?)", sealed_entry(cipher, key, parts, raw))


def _decode_entry(db, key, parts, encoded, cached_dictionary):
    if encoded.startswith(ZSTD_FRAME):
        from compression import zstd

        return zstd.decompress(encoded)
    if not encoded.startswith(VIEW_PREFIX):
        return zlib.decompress(encoded)

    from compression import zstd
    from cryptography.hazmat.primitives.ciphers.aead import AESSIV

    offset = len(VIEW_PREFIX) + hashlib.sha256().digest_size
    if len(parts) != 4 or parts[0] != "view" or not encoded.startswith(ZSTD_FRAME, offset):
        raise ValueError("invalid business view compression frame")
    expected = encoded[len(VIEW_PREFIX):offset]
    name = lookup(key, VIEW_DICTIONARY, expected.hex())

    def load():
        row = db.execute("SELECT body,digest FROM view_dictionaries WHERE name=?", (name,)).fetchone()
        if row is None:
            raise ValueError("business view compression dictionary is missing")
        packed = AESSIV(key).decrypt(row[0], [FORMAT.encode(), name])
        decoder = zstd.ZstdDecompressor()
        data = decoder.decompress(packed, max_length=VIEW_DICTIONARY_LIMIT + 1)
        if (not decoder.eof or decoder.unused_data or len(data) > VIEW_DICTIONARY_LIMIT
                or not hmac.compare_digest(content_digest(key, name, data), row[1])
                or not hmac.compare_digest(hashlib.sha256(data).digest(), expected)):
            raise ValueError("invalid business view compression dictionary")
        return zstd.ZstdDict(data, is_raw=True).as_digested_dict

    reference = load() if cached_dictionary is None else cached_dictionary(parts[2], name, load)
    return zstd.decompress(memoryview(encoded)[offset:], zstd_dict=reference)


def read_entry(db, key, *parts, cached_dictionary=None):
    from cryptography.hazmat.primitives.ciphers.aead import AESSIV

    identity = lookup(key, *parts)
    row = db.execute("SELECT body,digest FROM entries WHERE name=?", (identity,)).fetchone()
    if row is None:
        if len(parts) == 3 and parts[:2] == ("row", FINANCIAL_HISTORY):
            page = financial_history_page(parts[2])
            if page is not None:
                packed = read_entry(db, key, HISTORY_PAGE, page)
                if packed is not None:
                    records = json.loads(packed)
                    if not isinstance(records, dict):
                        raise ValueError("invalid financial publication page")
                    if parts[2] in records:
                        record = records[parts[2]]
                        if not isinstance(record, str):
                            raise ValueError("invalid financial publication record")
                        return record.encode()
        return None
    body, digest = row
    if body is None:
        # The installed index retains each authenticated digest. Open only
        # the file containing this record, including on the first offline read.
        main_file = next(path for _, name, path in db.execute("PRAGMA database_list") if name == "main")
        part = Path(main_file).with_name(edition_part_name(identity[0]))
        # A release partition is sealed with its catalog and never edited in
        # place. Live edits are read from a separate writable record store.
        with closing(sqlite3.connect(part.as_uri() + "?mode=ro&immutable=1", uri=True)) as data:
            stored = data.execute("SELECT body FROM entries WHERE name=?", (identity,)).fetchone()
        if stored is None:
            raise ValueError("installed business edition record is missing")
        body, = stored
    encoded = AESSIV(key).decrypt(body, [FORMAT.encode(), identity])
    raw = _decode_entry(db, key, parts, encoded, cached_dictionary)
    if not hmac.compare_digest(content_digest(key, identity, raw), digest):
        raise ValueError("business edition content digest mismatch")
    return raw


def edition_part_name(prefix: int) -> str:
    if type(prefix) is not int or not 0 <= prefix <= 255:
        raise ValueError("invalid business edition file number")
    return f"business-{prefix:02x}.sqlite"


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
