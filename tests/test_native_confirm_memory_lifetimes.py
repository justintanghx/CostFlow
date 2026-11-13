import hashlib
import json
import weakref
from dataclasses import asdict, dataclass
from datetime import datetime

import pytest

from business_api.file_imports import ParsedImportFile
from business_api.secure_file_imports import _parsed_fingerprint
from tests import test_postgres_import_lifecycle as native


class TrackedRow(dict):
    pass


def test_fingerprint_preserves_exact_canonical_bytes(monkeypatch):
    @dataclass
    class Nested:
        text: str

    parsed = ParsedImportFile(
        import_type="project_master", entity_type="project_master",
        rows=[{"unicode": "中文😀", "nested": Nested("é"),
               "date": datetime(2026, 1, 1), "unknown": [None, True, -0.0],
               "numbers": [float("nan"), float("inf"), -float("inf")],
               "source_artifact_path": "excluded", "imported_at": "excluded",
               "updated_at": "excluded",
               "child": {"updated_at": "preserved"}}],
        source_metadata={"updated_at": "preserved"},
    )
    before = repr(parsed)
    state = asdict(parsed)
    for row in state["rows"]:
        for key in ("source_artifact_path", "imported_at", "updated_at"):
            row.pop(key, None)
    canonical = json.dumps(
        state, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str,
    ).encode("utf-8")
    real_sha = hashlib.sha256
    chunks = []

    class RecordingDigest:
        def __init__(self):
            self.digest = real_sha()

        def update(self, chunk):
            chunks.append(chunk)
            self.digest.update(chunk)

        def hexdigest(self):
            return self.digest.hexdigest()

    monkeypatch.setattr(hashlib, "sha256", RecordingDigest)
    assert _parsed_fingerprint(parsed) == real_sha(canonical).hexdigest()
    assert b"".join(chunks) == canonical
    assert len(chunks) > 1
    assert repr(parsed) == before
    with pytest.raises(TypeError):
        ParsedImportFile(import_type="x", entity_type="x", unknown=True)


def test_locked_row_released_before_update(monkeypatch):
    refs = []
    original_locked = native.PostgresImportLifecycleStore._locked_run
    original_execute = native._FakeCursor.execute

    async def locked(self, *args, **kwargs):
        row = TrackedRow(await original_locked(self, *args, **kwargs))
        refs.append(weakref.ref(row))
        return row

    async def execute(self, sql, params=()):
        if "lifecycle:mark_applying" in sql:
            assert refs and refs[-1]() is None
        return await original_execute(self, sql, params)

    monkeypatch.setattr(native.PostgresImportLifecycleStore, "_locked_run", locked)
    monkeypatch.setattr(native._FakeCursor, "execute", execute)
    native.test_postgres_store_locks_claim_and_persists_confirmation_result()


def test_owned_and_claimed_envelopes_released_before_apply(monkeypatch):
    refs = {}
    cls = native.PostgresImportLifecycleStore
    original_load = cls.load
    original_claim = cls.claim_confirmation
    original_invoke = native.SecureImportService.confirm.__globals__["_invoke_apply_with_lease"]

    async def load(self, *args, **kwargs):
        row = TrackedRow(await original_load(self, *args, **kwargs))
        refs["owned"] = weakref.ref(row)
        return row

    async def claim(self, *args, **kwargs):
        assert refs["owned"]() is None
        row = TrackedRow(await original_claim(self, *args, **kwargs))
        refs["claimed"] = weakref.ref(row)
        return row

    async def invoke(**kwargs):
        assert refs["owned"]() is None
        assert refs["claimed"]() is None
        assert kwargs["run"].apply_claim_id
        return await original_invoke(**kwargs)

    monkeypatch.setattr(cls, "load", load)
    monkeypatch.setattr(cls, "claim_confirmation", claim)
    monkeypatch.setitem(native.SecureImportService.confirm.__globals__,
                        "_invoke_apply_with_lease", invoke)
    native.test_concurrent_live_confirm_invokes_domain_apply_only_once()
