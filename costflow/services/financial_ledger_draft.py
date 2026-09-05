"""Account/project scoped encrypted ledger drafts on this desktop only."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from costflow.paths import state_dir
from costflow.services.business_api_read_cache import DpapiPayloadProtector


class LedgerDraftStore:
    def __init__(self, *, root=None, protector=None):
        self.path = Path(state_dir(root)) / "financial-ledger-drafts.sqlite"
        self.protector = protector or DpapiPayloadProtector()

    @staticmethod
    def _key(org_id, user_id, project_id):
        if not all(str(value or "").strip() for value in (org_id, user_id, project_id)):
            raise ValueError("authenticated draft scope is required")
        return hashlib.sha256(json.dumps([org_id, user_id, project_id]).encode()).hexdigest()

    def save(self, *, org_id, user_id, project_id, draft):
        key = self._key(org_id, user_id, project_id)
        envelope = {"scope": [org_id, user_id, project_id], "draft": draft}
        encrypted = self.protector.protect(json.dumps(envelope, ensure_ascii=False).encode())
        with sqlite3.connect(self.path) as connection:
            connection.execute("create table if not exists ledger_drafts(scope_key text primary key, payload blob not null)")
            connection.execute("insert into ledger_drafts values (?,?) on conflict(scope_key) do update set payload=excluded.payload",
                               (key, encrypted))

    def load(self, *, org_id, user_id, project_id):
        key = self._key(org_id, user_id, project_id)
        if not self.path.is_file():
            return None
        with sqlite3.connect(self.path) as connection:
            row = connection.execute("select payload from ledger_drafts where scope_key=?", (key,)).fetchone()
        if row is None:
            return None
        envelope = json.loads(self.protector.unprotect(row[0]))
        if envelope.get("scope") != [org_id, user_id, project_id]:
            raise ValueError("draft identity does not match the active account")
        return envelope["draft"]
