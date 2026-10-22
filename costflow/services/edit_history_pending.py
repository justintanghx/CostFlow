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
        requests = self.read_all(identity)
        return requests[0] if requests else None

    def read_all(self, identity):
        if not self.path.is_file():
            return ()
        with sqlite3.connect(self.path, timeout=0.01) as connection:
            self._schema(connection)
            return self._read_all(connection, identity)

    def _read_all(self, connection, identity):
        requests = []
        legacy = self._read(connection, identity)
        if legacy is not None:
            requests.append(legacy)
        for row in connection.execute("select payload from pending_requests where scope=? order by rowid", (self._key(identity),)):
            envelope = json.loads(self.protector.unprotect(row[0]))
            if envelope["identity"] != list(identity):
                raise ValueError("pending history identity mismatch")
            request = envelope["request"]
            if request not in requests:
                requests.append(request)
        return tuple(requests)

    def _read(self, connection, identity):
        row = connection.execute("select payload from pending where scope=?", (self._key(identity),)).fetchone()
        if row is None:
            return None
        envelope = json.loads(self.protector.unprotect(row[0]))
        if envelope["identity"] != list(identity):
            raise ValueError("pending history identity mismatch")
        return envelope["request"]

    def claim(self, identity, request):
        """Keep uncertain requests durable while allowing unrelated row authorities."""
        if not isinstance(request, dict) or not request.get("idempotency_key"):
            raise ValueError("a history retry identity is required")
        with sqlite3.connect(self.path) as connection:
            connection.execute("begin immediate")
            self._schema(connection)
            current = self._read_all(connection, identity)
            from .pending_edit import pending_requests_conflict

            for pending in current:
                if pending == request:
                    return pending
                if pending.get("idempotency_key") == request["idempotency_key"] or pending_requests_conflict(pending, request):
                    return pending
            payload = self.protector.protect(json.dumps({"identity": list(identity), "request": request}).encode())
            key = hashlib.sha256(request["idempotency_key"].encode()).hexdigest()
            connection.execute("insert into pending_requests values(?,?,?)", (self._key(identity), key, payload))
            # Preserve a legacy head for rollback clients; extra requests live
            # separately and cannot be discarded by an older single-slot writer.
            if self._read(connection, identity) is None:
                self._write(connection, identity, request)
            return request

    def clear(self, identity, request):
        """Never clear a request reserved by a different window."""
        with sqlite3.connect(self.path) as connection:
            connection.execute("begin immediate")
            self._schema(connection)
            current = self._read_all(connection, identity)
            if request not in current:
                return False
            key = hashlib.sha256(request["idempotency_key"].encode()).hexdigest()
            row = connection.execute("select payload from pending_requests where scope=? and request_key=?", (self._key(identity), key)).fetchone()
            if row is not None:
                envelope = json.loads(self.protector.unprotect(row[0]))
                if envelope["identity"] == list(identity) and envelope["request"] == request:
                    connection.execute("delete from pending_requests where scope=? and request_key=?", (self._key(identity), key))
            remaining = [pending for pending in current if pending != request]
            self._write(connection, identity, remaining[0] if remaining else None)
            return True

    def drafts(self, identity):
        """Display/recovery data only; never authority to replay an input."""
        if not self.path.is_file():
            return []
        with sqlite3.connect(self.path, timeout=0.01) as connection:
            self._draft_schema(connection)
            rows = connection.execute("select payload from edit_drafts where scope=? order by rowid", (self._key(identity),)).fetchall()
        records = []
        for (payload,) in rows:
            envelope = json.loads(self.protector.unprotect(payload))
            if envelope["identity"] != list(identity):
                raise ValueError("draft identity mismatch")
            records.append(envelope["record"])
        return records

    def save_draft(self, identity, record, *, replaced_id=None):
        payload = self.protector.protect(json.dumps({"identity": list(identity), "record": record}).encode())
        with sqlite3.connect(self.path, timeout=0.01) as connection:
            self._draft_schema(connection)
            connection.execute("begin immediate")
            if replaced_id:
                connection.execute("delete from edit_drafts where scope=? and id=?", (self._key(identity), self._draft_key(replaced_id)))
            connection.execute("insert into edit_drafts values(?,?,?) on conflict(scope,id) do update set payload=excluded.payload",
                               (self._key(identity), self._draft_key(record["id"]), payload))

    def remove_draft(self, identity, draft_id):
        with sqlite3.connect(self.path, timeout=0.01) as connection:
            self._draft_schema(connection)
            connection.execute("delete from edit_drafts where scope=? and id=?", (self._key(identity), self._draft_key(draft_id)))

    @staticmethod
    def _draft_key(draft_id):
        return hashlib.sha256(str(draft_id).encode()).hexdigest()

    @staticmethod
    def _draft_schema(connection):
        connection.execute("create table if not exists edit_drafts(scope text,id text,payload blob not null,primary key(scope,id))")

    def _write(self, connection, identity, request):
        payload = self.protector.protect(json.dumps({"identity": list(identity), "request": request}).encode())
        connection.execute("insert into pending values(?,?) on conflict(scope) do update set payload=excluded.payload",
                           (self._key(identity), payload))

    @staticmethod
    def _schema(connection):
        connection.execute("create table if not exists pending(scope text primary key,payload blob not null)")
        connection.execute("create table if not exists pending_requests(scope text not null,request_key text not null,payload blob not null,primary key(scope,request_key))")

    @staticmethod
    def _key(identity):
        if len(identity) != 2 or not all(identity):
            raise ValueError("authenticated history identity is required")
        return hashlib.sha256(json.dumps(list(identity)).encode()).hexdigest()
