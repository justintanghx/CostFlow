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
            row = connection.execute("select payload from pending where scope=?", (self._key(identity),)).fetchone()
        if row is None:
            return None
        envelope = json.loads(self.protector.unprotect(row[0]))
        if envelope["identity"] != list(identity):
            raise ValueError("pending history identity mismatch")
        return envelope["request"]

    def write(self, identity, request):
        payload = self.protector.protect(json.dumps({"identity": list(identity), "request": request}).encode())
        with sqlite3.connect(self.path) as connection:
            connection.execute("create table if not exists pending(scope text primary key,payload blob not null)")
            connection.execute("insert into pending values(?,?) on conflict(scope) do update set payload=excluded.payload",
                               (self._key(identity), payload))

    @staticmethod
    def _key(identity):
        if len(identity) != 2 or not all(identity):
            raise ValueError("authenticated history identity is required")
        return hashlib.sha256(json.dumps(list(identity)).encode()).hexdigest()
