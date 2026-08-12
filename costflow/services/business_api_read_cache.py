"""Encrypted, independent cache for Business API read-model payloads.

The cache deliberately owns a small SQLite database instead of using the
desktop business database.  Only encrypted compressed envelopes reach disk;
the primary key and account lookup key are SHA-256 digests.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import sqlite3
import threading
import time
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from costflow.paths import state_dir


class ReadCacheProtectionError(RuntimeError):
    """The platform protector could not protect or recover cached data."""


class PayloadProtector(Protocol):
    def protect(self, plaintext: bytes) -> bytes: ...

    def unprotect(self, ciphertext: bytes) -> bytes: ...


@dataclass(frozen=True)
class ReadCacheKey:
    account_id: str
    org_id: str
    read_model: str
    scope: dict[str, Any] | None = None
    filters: dict[str, Any] | None = None
    page: dict[str, Any] | None = None
    schema_version: str = "1"

    def canonical(self) -> str:
        return json.dumps(
            {
                "account_id": str(self.account_id or ""),
                "filters": _normalized(self.filters),
                "org_id": str(self.org_id or ""),
                "page": _normalized(self.page),
                "read_model": str(self.read_model or ""),
                "schema_version": str(self.schema_version or "1"),
                "scope": _normalized(self.scope),
            },
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )

    @property
    def digest(self) -> str:
        return _digest(self.canonical())

    @property
    def account_digest(self) -> str:
        return _digest(str(self.account_id or ""))


@dataclass(frozen=True)
class ReadCacheEntry:
    key: ReadCacheKey
    envelope: dict[str, Any]
    revision: str
    etag: str
    canonical_hash: str
    created_at: float
    validated_at: float
    fresh: bool

    @property
    def state(self) -> str:
        return "current" if self.fresh else "stale"


class DpapiPayloadProtector:
    """Windows DPAPI protector with no plaintext fallback."""

    def protect(self, plaintext: bytes) -> bytes:
        return self._crypt(bytes(plaintext), protect=True)

    def unprotect(self, ciphertext: bytes) -> bytes:
        return self._crypt(bytes(ciphertext), protect=False)

    @staticmethod
    def _crypt(value: bytes, *, protect: bool) -> bytes:
        if os.name != "nt":
            raise ReadCacheProtectionError("DPAPI is required for read-cache storage")
        try:
            from ctypes import wintypes

            class _Blob(ctypes.Structure):
                _fields_ = [
                    ("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char)),
                ]

            buffer = ctypes.create_string_buffer(value, len(value))
            incoming = _Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
            outgoing = _Blob()
            crypt32 = ctypes.windll.crypt32
            kernel32 = ctypes.windll.kernel32
            call = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
            if not call(
                ctypes.byref(incoming), None, None, None, None, 0, ctypes.byref(outgoing)
            ):
                raise OSError("DPAPI operation failed")
            try:
                return ctypes.string_at(outgoing.pbData, int(outgoing.cbData))
            finally:
                kernel32.LocalFree(outgoing.pbData)
        except Exception as exc:  # pragma: no cover - platform API boundary
            raise ReadCacheProtectionError("DPAPI read-cache protection failed") from exc


class BusinessApiReadCache:
    """Bounded, encrypted cache of scoped Business API read-model responses."""

    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        *,
        protector: PayloadProtector | None = None,
        ttl_seconds: float = 300,
        capacity_bytes: int = 32 * 1024 * 1024,
    ) -> None:
        self.path = str(path or default_read_cache_path())
        self._protector = protector or DpapiPayloadProtector()
        self._ttl_seconds = max(0.0, float(ttl_seconds))
        self._capacity_bytes = max(1, int(capacity_bytes))
        self._lock = threading.RLock()
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def get(self, key: ReadCacheKey, *, now: float | None = None) -> ReadCacheEntry | None:
        now = time.time() if now is None else float(now)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT payload, created_at, validated_at FROM read_cache WHERE cache_key=?",
                (key.digest,),
            ).fetchone()
            if row is None:
                return None
            try:
                stored = json.loads(
                    zlib.decompress(self._protector.unprotect(bytes(row["payload"]))).decode("utf-8")
                )
                if not isinstance(stored, dict) or stored.get("key") != key.canonical():
                    raise ValueError("cache key verification failed")
                envelope = stored.get("envelope")
                if not isinstance(envelope, dict):
                    raise ValueError("cached envelope is not an object")
            except Exception:
                conn.execute("DELETE FROM read_cache WHERE cache_key=?", (key.digest,))
                return None
            validated_at = float(row["validated_at"])
            return ReadCacheEntry(
                key=key,
                envelope=envelope,
                revision=str(stored.get("revision") or ""),
                etag=str(stored.get("etag") or ""),
                canonical_hash=str(stored.get("canonical_hash") or ""),
                created_at=float(row["created_at"]),
                validated_at=validated_at,
                fresh=now <= validated_at + self._ttl_seconds,
            )

    def put(
        self,
        key: ReadCacheKey,
        envelope: dict[str, Any],
        *,
        etag: str = "",
        revision: str = "",
        canonical_hash: str = "",
        now: float | None = None,
    ) -> ReadCacheEntry:
        now = time.time() if now is None else float(now)
        clean_envelope = dict(envelope or {})
        revision = str(revision or clean_envelope.get("revision") or clean_envelope.get("snapshot_version") or "")
        canonical_hash = str(canonical_hash or clean_envelope.get("canonical_hash") or _digest_json(clean_envelope))
        protected = self._protector.protect(
            zlib.compress(
                json.dumps(
                    {
                        "canonical_hash": canonical_hash,
                        "envelope": clean_envelope,
                        "etag": str(etag or ""),
                        "key": key.canonical(),
                        "revision": revision,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                ).encode("utf-8")
            )
        )
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO read_cache(cache_key, account_key, payload, created_at, validated_at, byte_size)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    account_key=excluded.account_key,
                    payload=excluded.payload,
                    created_at=excluded.created_at,
                    validated_at=excluded.validated_at,
                    byte_size=excluded.byte_size
                """,
                (key.digest, key.account_digest, protected, now, now, len(protected)),
            )
            self._enforce_capacity(conn)
        return ReadCacheEntry(
            key=key,
            envelope=clean_envelope,
            revision=revision,
            etag=str(etag or ""),
            canonical_hash=canonical_hash,
            created_at=now,
            validated_at=now,
            fresh=True,
        )

    def mark_validated(self, key: ReadCacheKey, *, now: float | None = None) -> ReadCacheEntry | None:
        now = time.time() if now is None else float(now)
        entry = self.get(key, now=now)
        if entry is None:
            return None
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE read_cache SET validated_at=? WHERE cache_key=?",
                (now, key.digest),
            )
        return ReadCacheEntry(
            key=entry.key,
            envelope=entry.envelope,
            revision=entry.revision,
            etag=entry.etag,
            canonical_hash=entry.canonical_hash,
            created_at=entry.created_at,
            validated_at=now,
            fresh=True,
        )

    def clear_account(self, account_id: str) -> int:
        with self._lock, self._connect() as conn:
            cursor = conn.execute("DELETE FROM read_cache WHERE account_key=?", (_digest(account_id),))
            return max(0, int(cursor.rowcount))

    def clear(self, key: ReadCacheKey) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM read_cache WHERE cache_key=?", (key.digest,))

    def clear_all(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM read_cache")

    def count(self) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM read_cache").fetchone()
            return int(row["n"] if row else 0)

    def _initialize(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS read_cache (
                    cache_key TEXT PRIMARY KEY,
                    account_key TEXT NOT NULL,
                    payload BLOB NOT NULL,
                    created_at REAL NOT NULL,
                    validated_at REAL NOT NULL,
                    byte_size INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_read_cache_account ON read_cache(account_key)"
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _enforce_capacity(self, conn: sqlite3.Connection) -> None:
        total = int(conn.execute("SELECT COALESCE(SUM(byte_size), 0) AS n FROM read_cache").fetchone()["n"])
        while total > self._capacity_bytes:
            row = conn.execute(
                "SELECT cache_key, byte_size FROM read_cache ORDER BY validated_at ASC LIMIT 1"
            ).fetchone()
            if row is None:
                return
            conn.execute("DELETE FROM read_cache WHERE cache_key=?", (row["cache_key"],))
            total -= int(row["byte_size"])


def default_read_cache_path(root: str | None = None) -> str:
    return os.path.join(state_dir(root), "business_api_read_cache.sqlite")


def _normalized(value: dict[str, Any] | None) -> dict[str, Any]:
    return dict(value or {})


def _digest(value: str) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def _digest_json(value: dict[str, Any]) -> str:
    return _digest(json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True))
