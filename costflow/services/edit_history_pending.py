"""Encrypted, account-scoped retry identity for an uncertain history request."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from costflow.paths import state_dir
from costflow.services.business_api_read_cache import DpapiPayloadProtector


class PendingHistoryStore:
    def __init__(self, root=None, *, protector=None):
        self.path = Path(state_dir(root)) / "pending-edit-history.sqlite"
        self.protector = protector or DpapiPayloadProtector()

    def read(self, identity):
        if not self.path.is_file():
            return None
        with sqlite3.connect(self.path) as connection:
            self._schema(connection)
            return self._read(connection, identity)

    def _read(self, connection, identity):
        row = connection.execute("select payload from pending where scope=?", (self._key(identity),)).fetchone()
        if row is None:
            return None
        envelope = json.loads(self.protector.unprotect(row[0]))
        if envelope["identity"] != list(identity):
            raise ValueError("pending history identity mismatch")
        return envelope["request"]

    def claim(self, identity, request):
        """Reserve one shared request; an existing unknown result always wins."""
        if not isinstance(request, dict) or not request.get("idempotency_key"):
            raise ValueError("a history retry identity is required")
        with sqlite3.connect(self.path) as connection:
            connection.execute("begin immediate")
            self._schema(connection)
            current = self._read(connection, identity)
            if current is not None:
                return current
            self._write(connection, identity, request)
            return request

    def clear(self, identity, request):
        """Never clear a request reserved by a different window."""
        with sqlite3.connect(self.path) as connection:
            connection.execute("begin immediate")
            self._schema(connection)
            if self._read(connection, identity) != request:
                return False
            self._write(connection, identity, None)
            return True

    def _write(self, connection, identity, request):
        payload = self.protector.protect(json.dumps({"identity": list(identity), "request": request}).encode())
        connection.execute("insert into pending values(?,?) on conflict(scope) do update set payload=excluded.payload",
                           (self._key(identity), payload))

    @staticmethod
    def _schema(connection):
        connection.execute("create table if not exists pending(scope text primary key,payload blob not null)")

    @staticmethod
    def _key(identity):
        if len(identity) != 2 or not all(identity):
            raise ValueError("authenticated history identity is required")
        return hashlib.sha256(json.dumps(list(identity)).encode()).hexdigest()
