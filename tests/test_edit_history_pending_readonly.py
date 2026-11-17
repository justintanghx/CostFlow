"""Read-only draft inspection must preserve legacy pending evidence bytes."""
import gc
import json
import sqlite3
import tempfile
import unittest

from costflow.services.edit_history_pending import PendingHistoryStore


class PlainProtector:
    def protect(self, value):
        return value

    def unprotect(self, value):
        return value


class PendingDraftReadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # Existing store writers rely on connection finalization on Python 3.14.
        self.addCleanup(gc.collect)
        self.store = PendingHistoryStore(self.temp.name, protector=PlainProtector())
        self.identity = ("synthetic-org", "synthetic-account")
        self.pending = {"idempotency_key": "unknown-original", "direction": "undo"}
        self.draft = {"id": "never-submitted", "status": "queued", "commands": [], "context": {}}

    def tables(self):
        with sqlite3.connect(self.store.path) as db:
            return {row[0] for row in db.execute("select name from sqlite_schema where type='table'")}

    def test_missing_store_read_does_not_create_file(self):
        self.assertEqual(self.store.drafts(self.identity), [])
        self.assertFalse(self.store.path.exists())

    def test_pending_only_read_preserves_bytes_and_request(self):
        self.store.claim(self.identity, self.pending)
        before = self.store.path.read_bytes()
        self.assertNotIn("edit_drafts", self.tables())
        self.assertEqual(self.store.drafts(self.identity), [])
        self.assertEqual(self.store.drafts(self.identity), [])
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.store.read_all(self.identity), (self.pending,))
        self.assertNotIn("edit_drafts", self.tables())

    def test_legacy_single_table_read_does_not_migrate(self):
        with sqlite3.connect(self.store.path) as db:
            db.execute("create table pending(scope text primary key,payload blob not null)")
            self.store._write(db, self.identity, self.pending)
        before = self.store.path.read_bytes()
        self.assertEqual(self.store.drafts(self.identity), [])
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.tables(), {"pending"})

    def test_pending_only_invalid_identity_still_rejected_without_write(self):
        self.store.claim(self.identity, self.pending)
        before = self.store.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "authenticated history identity"):
            self.store.drafts(("", ""))
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_first_save_creates_schema_and_read_keeps_bytes(self):
        self.assertEqual(self.store.save_draft(self.identity, self.draft), self.draft)
        before = self.store.path.read_bytes()
        self.assertEqual(self.store.drafts(self.identity), [self.draft])
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.tables(), {"pending", "pending_requests", "edit_drafts"})

    def test_save_after_legacy_read_keeps_pending_and_creates_draft(self):
        self.store.claim(self.identity, self.pending)
        self.assertEqual(self.store.drafts(self.identity), [])
        self.store.save_draft(self.identity, self.draft)
        self.assertEqual(self.store.read_all(self.identity), (self.pending,))
        self.assertEqual(self.store.drafts(self.identity), [self.draft])

    def test_existing_draft_identity_mismatch_still_rejected_without_write(self):
        self.store.save_draft(self.identity, self.draft)
        with sqlite3.connect(self.store.path) as db:
            db.execute("update edit_drafts set payload=?", (json.dumps({"identity": ["other", "account"], "record": self.draft}).encode(),))
        before = self.store.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "draft identity mismatch"):
            self.store.drafts(self.identity)
        self.assertEqual(self.store.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
