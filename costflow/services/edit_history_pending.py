"""Encrypted, account-scoped retry identity for an uncertain history request."""

from __future__ import annotations

import hashlib
import json
import re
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
            return self._clear(connection, identity, request)

    def _clear(self, connection, identity, request):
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

    def reject(self, identity, request, error):
        """Persist an explicit rejection before releasing only its request fence."""
        from .pending_edit import DEFINITIVE_REJECTION_STATUSES, edit_commands
        from .queued_edits import draft_record

        status = getattr(error, "status_code", None)
        if status not in DEFINITIVE_REJECTION_STATUSES:
            raise ValueError("a definitive rejection is required")
        commands = edit_commands(request)
        rejection = {"status_code": status}
        for key in ("code", "diagnostics_id"):
            value = str(getattr(error, key, "") or "")
            rejection[key] = value if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value) else ""
        with sqlite3.connect(self.path) as connection:
            connection.execute("begin immediate")
            self._schema(connection)
            self._draft_schema(connection)
            current = self._read_all(connection, identity)
            if request not in current:
                return False
            draft_id = self._draft_key(commands[0].idempotency_key)
            row = connection.execute("select payload from edit_drafts where scope=? and id=?",
                                     (self._key(identity), draft_id)).fetchone()
            if row is not None:
                envelope = json.loads(self.protector.unprotect(row[0]))
                record = envelope["record"]
                if envelope["identity"] != list(identity) or record["commands"] != request["commands"]:
                    raise ValueError("rejected input identity changed")
            else:
                command = commands[0]
                record = draft_record({"command": commands, "context": {
                    "row_id": command.entity_id, "field_key": command.field_key,
                    "proposed_value": command.payload.get("new_value"),
                }}, "failed")
            record = {**record, "status": "failed", "pending_request": request, "rejection": rejection}
            payload = self.protector.protect(json.dumps({"identity": list(identity), "record": record}).encode())
            connection.execute("insert into edit_drafts values(?,?,?) on conflict(scope,id) "
                               "do update set payload=excluded.payload", (self._key(identity), draft_id, payload))
            self._clear(connection, identity, request)
            return True

    def drafts(self, identity):
        """Display/recovery data only; never authority to replay an input."""
        if not self.path.is_file():
            return []
        with sqlite3.connect(self.path, timeout=0.01) as connection:
            key = self._key(identity)
            # Reading a legacy pending-only store must not create a draft table.
            # Schema creation remains in the transactional write entry points.
            if connection.execute("select 1 from sqlite_schema where type='table' and name='edit_drafts'").fetchone() is None:
                return []
            rows = connection.execute("select payload from edit_drafts where scope=? order by rowid", (key,)).fetchall()
        records = []
        for (payload,) in rows:
            envelope = json.loads(self.protector.unprotect(payload))
            if envelope["identity"] != list(identity):
                raise ValueError("draft identity mismatch")
            records.append(envelope["record"])
        return records

    def save_draft(self, identity, record, *, replaced_id=None):
        with sqlite3.connect(self.path, timeout=0.01) as connection:
            connection.execute("begin immediate")
            self._schema(connection)
            self._draft_schema(connection)
            # A legacy pending request can exist without any UI draft. Check it
            # in the same write transaction, never infer "unsent" from absence
            # in edit_drafts or erase it through scalar coalescing.
            def request_ids(value):
                return {str(value.get("idempotency_key") or value.get("id") or ""),
                        *(str(command.get("idempotency_key") or "") for command in value.get("commands", ()))} - {""}

            ids = request_ids(record)
            for pending in self._read_all(connection, identity):
                pending_ids = request_ids(pending)
                if replaced_id and str(replaced_id) in pending_ids:
                    raise ValueError("replacement cannot remove preserved pending evidence")
                if ids & pending_ids:
                    if record.get("status") in {"queued", "inflight"}:
                        raise ValueError("preserved pending request cannot become unsent")
                    if record["commands"] != pending.get("commands"):
                        raise ValueError("preserved pending input identity changed")
            row = connection.execute("select payload from edit_drafts where scope=? and id=?",
                                     (self._key(identity), self._draft_key(record["id"]))).fetchone()
            if row is not None:
                envelope = json.loads(self.protector.unprotect(row[0]))
                previous = envelope["record"]
                if envelope["identity"] != list(identity):
                    raise ValueError("draft identity mismatch")
                if previous["commands"] != record["commands"]:
                    # Only a still-unclaimed queued command may advance its OCC
                    # token after a verified earlier ACK; input identity stays fixed.
                    def without_revision(commands):
                        return [{key: value for key, value in command.items()
                                 if key != "expected_revision"} for command in commands]
                    if not (previous.get("status") == "queued" and record.get("status") in {"queued", "inflight"}
                            and without_revision(previous["commands"]) == without_revision(record["commands"])):
                        raise ValueError("preserved draft input identity changed")
                if previous.get("status") in {"inflight", "uncertain", "review", "failed"} or previous.get("rejection"):
                    if previous["commands"] != record["commands"]:
                        raise ValueError("preserved draft identity changed")
                    if record.get("status") in {"queued", "inflight"}:
                        raise ValueError("preserved draft requires its original result")
                if previous.get("rejection"):
                    if previous["commands"] != record["commands"]:
                        raise ValueError("rejected input identity changed")
                    # A queued UI callback may carry only its older display draft.
                    record = {**record, "status": "failed", "pending_request": previous["pending_request"],
                              "rejection": previous["rejection"]}
            plaintext = json.dumps({"identity": list(identity), "record": record}).encode()
            payload = self.protector.protect(plaintext)
            if replaced_id:
                replaced = connection.execute("select payload from edit_drafts where scope=? and id=?",
                    (self._key(identity), self._draft_key(replaced_id))).fetchone()
                if replaced is not None:
                    envelope = json.loads(self.protector.unprotect(replaced[0]))
                    if envelope["identity"] != list(identity):
                        raise ValueError("draft identity mismatch")
                    previous = envelope["record"]
                    if previous.get("status") != "queued" or previous.get("rejection"):
                        raise ValueError("replacement cannot remove a preserved draft")
                connection.execute("delete from edit_drafts where scope=? and id=?", (self._key(identity), self._draft_key(replaced_id)))
            connection.execute("insert into edit_drafts values(?,?,?) on conflict(scope,id) do update set payload=excluded.payload",
                               (self._key(identity), self._draft_key(record["id"]), payload))
        # The transaction has committed. Return what actually reached disk,
        # including any retained terminal metadata, not the caller's proposal.
        return json.loads(plaintext)["record"]

    def resolve_failed_leaf(self, identity, draft_id, marker, *, replacement=None):
        """Atomically discard or supersede only an explicitly qualified failure."""
        from .failed_leaf_recovery import validate_replacement, validated_failure
        with sqlite3.connect(self.path, timeout=0.01) as connection:
            connection.execute("begin immediate")
            self._schema(connection)
            self._draft_schema(connection)
            pending_ids = {str(command.get("idempotency_key"))
                           for request in self._read_all(connection, identity)
                           for command in request.get("commands", ())}
            pending_ids.update(str(request.get("idempotency_key")) for request in self._read_all(connection, identity))
            if str(draft_id) in pending_ids or (replacement and str(replacement.get("id")) in pending_ids):
                raise ValueError("pending evidence cannot be retired")
            row=connection.execute("select payload from edit_drafts where scope=? and id=?",
                (self._key(identity),self._draft_key(draft_id))).fetchone()
            if row is None:
                raise ValueError("failed proposal no longer matches")
            envelope=json.loads(self.protector.unprotect(row[0]))
            old=envelope["record"]
            if envelope["identity"] != list(identity):
                raise ValueError("failed account changed")
            _, saved_marker=validated_failure(old,identity)
            if saved_marker != marker:
                raise ValueError("failed marker changed")
            if replacement is not None:
                validate_replacement(old,replacement,identity)
                if connection.execute("select 1 from edit_drafts where scope=? and id=?",
                    (self._key(identity),self._draft_key(replacement["id"]))).fetchone():
                    raise ValueError("replacement identity already exists")
                plaintext=json.dumps({"identity":list(identity),"record":replacement})
                payload=self.protector.protect(plaintext.encode())
                connection.execute("insert into edit_drafts values(?,?,?)",
                    (self._key(identity),self._draft_key(replacement["id"]),payload))
            connection.execute("delete from edit_drafts where scope=? and id=?",
                (self._key(identity),self._draft_key(draft_id)))
        return json.loads(plaintext)["record"] if replacement is not None else True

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
