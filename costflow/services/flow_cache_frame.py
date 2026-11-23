"""Authenticated local FLOW data frames with Windows user-protected data keys."""

QUERY_FRAME = b"CostFlow encrypted FLOW query v1\0"


def protect_frame(frame, binding, protector, prefix=QUERY_FRAME):
    """Protect a single-use data key with the existing Windows user protector."""
    import os

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = AESGCM.generate_key(bit_length=256)
    wrapped = protector.protect(key)
    nonce = os.urandom(12)
    header = prefix + len(wrapped).to_bytes(4, "big") + wrapped + nonce
    return header + AESGCM(key).encrypt(nonce, frame, header + binding)


def open_frame(record, binding, protector, prefix=QUERY_FRAME):
    """Authenticate the ciphertext, its exact source and scope before decompressing."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    start = len(prefix) + 4
    if not record.startswith(prefix) or len(record) < start:
        raise ValueError("unrecognized FLOW cache frame")
    size = int.from_bytes(record[start - 4:start], "big")
    end = start + size
    if not 0 < size <= 65536 or end + 12 + 16 > len(record):
        raise ValueError("invalid FLOW cache key envelope")
    key = protector.unprotect(record[start:end])
    if len(key) != 32:
        raise ValueError("invalid FLOW cache data key")
    nonce = record[end:end + 12]
    try:
        return AESGCM(key).decrypt(nonce, memoryview(record)[end + 12:], record[:end + 12] + binding)
    except InvalidTag as exc:
        raise ValueError("FLOW cache frame authentication failed") from exc


_HEAD_FRAME = b"CostFlow encrypted FLOW startup v1\0"


class StartupFrames:
    """Read exact JSON replicas of large, previously verified FLOW heads and row orders."""

    def __init__(self, conn):
        self.reload(conn)

    def reload(self, conn):
        directory = {}
        heads = {}
        for scope, field, size, digest in conn.execute("SELECT scope_key,field,size,digest FROM flow_startup_frames"):
            directory.setdefault(size, {})[digest] = (scope, field)
            if field == "head":
                heads[scope] = digest
        self.directory, self.heads = directory, heads

    @staticmethod
    def _binding(scope, field, digest):
        return b"\0".join((scope.encode("utf8"), field.encode("ascii"), bytes.fromhex(digest)))

    def read(self, store, original):
        matches = self.directory.get(len(original))
        if not matches:
            return None
        import hashlib
        import json
        import sqlite3

        from .business_api_read_cache import ReadCacheProtectionError

        digest = hashlib.sha256(original).hexdigest()
        identity = matches.get(digest)
        if identity is None:
            return None
        try:
            from compression import zstd
        except ImportError:
            return None
        try:
            scope, field = identity
            with store._connect() as conn:
                row = conn.execute("SELECT payload FROM flow_startup_frames WHERE scope_key=? AND field=? AND digest=?",
                                   (scope, field, digest)).fetchone()
            if row is None:
                return None
            packet = open_frame(row[0], self._binding(scope, field, digest), store._protector, _HEAD_FRAME)
            version, frame = packet.split(b"\0", 1)
            raw = zstd.decompress(frame)
            if version:
                import orjson

                if version == orjson.__version__.encode("ascii"):
                    return orjson.loads(raw)
            return json.loads(raw)
        except (ImportError, OSError, sqlite3.Error):
            return None
        except (ValueError, TypeError, ReadCacheProtectionError, zstd.ZstdError):
            self.heads.pop(scope, None)
            matches.pop(digest, None)
            return None

    def prepare(self, store, conn, scope, protected, head_digest):
        import hashlib
        import json
        import sqlite3
        import zlib

        from .business_api_read_cache import ReadCacheProtectionError
        from .cloud_runtime import _SNAPSHOT_CACHE_ZLIB_PREFIX

        if len(protected) < 262144 or self.heads.get(scope) == head_digest:
            return
        try:
            from compression import zstd
        except ImportError:
            return
        try:
            if not conn.execute("SELECT 1 FROM verified_snapshots WHERE scope_key=? AND payload=?",
                                (scope, protected)).fetchone():
                return
            order = conn.execute("SELECT payload FROM verified_flow_order WHERE scope_key=?", (scope,)).fetchone()
            if order is None:
                return
            for field, source, digest in (("head", protected, head_digest),
                                          ("order", order[0], hashlib.sha256(order[0]).hexdigest())):
                if len(source) < 262144 or self.directory.get(len(source), {}).get(digest) == (scope, field):
                    continue
                raw = store._protector.unprotect(source)
                if raw.startswith(_SNAPSHOT_CACHE_ZLIB_PREFIX):
                    raw = zlib.decompress(raw[len(_SNAPSHOT_CACHE_ZLIB_PREFIX):])
                value = json.loads(raw)
                version = b""
                try:
                    import orjson

                    # Pin the native decoder only if all types, large integers,
                    # signed zeros and ordered object keys round-trip identically.
                    if json.dumps(orjson.loads(raw), ensure_ascii=False) == json.dumps(value, ensure_ascii=False):
                        version = orjson.__version__.encode("ascii")
                except (ImportError, ValueError, OverflowError):
                    pass
                frame = zstd.compress(raw, level=3)
                if zstd.decompress(frame) != raw:
                    raise ValueError("FLOW startup frame differs from its source")
                packet = protect_frame(version + b"\0" + frame, self._binding(scope, field, digest),
                                       store._protector, _HEAD_FRAME)
                # This connection still pins the head, order and facts that
                # passed the cache reader. An intervening writer forces a retry.
                conn.execute("INSERT OR REPLACE INTO flow_startup_frames VALUES(?,?,?,?,?)",
                             (scope, field, len(source), digest, packet))
            self.reload(conn)
        except (ImportError, ValueError, TypeError, OSError, sqlite3.Error, ReadCacheProtectionError, zlib.error, zstd.ZstdError):
            pass
