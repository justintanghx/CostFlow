"""Bounded vendor publications require record-level FLOW evidence."""

import asyncio

import pytest

from business_api.vendor_supplier_jobs import (
    _lock_current_vendor_resolution_revision,
    _require_record_flow_provenance,
    rebuild_vendor_resolution,
)
from tests.test_vendor_supplier_projection_jobs import _inserted_values, _VendorCursor


class _ProvenanceCursor:
    def __init__(self, rows):
        self.rows = rows

    async def execute(self, sql, params):
        if "minimum_split_revision" in sql and "business_flow_projection_leaf_rows" in sql:
            # No completed contract-attribution successor exists for this fixture.
            assert params[1:] == ("local", "local")
            self.rows = []
            return
        assert "vendor_record_flow_provenance" in sql
        assert params[3:5] == ("rebuild", "rebuild")

    async def fetchall(self):
        return self.rows


def _proof(record="one", revision=1, **changes):
    return {"source_key": "speed", "record_key": record, "required_revision": revision,
            "active_source": True, "leaf_count": 1, "stale_leaf_count": 0,
            "unproven_leaf_count": 0, **changes}


@pytest.mark.parametrize("rows,error", [
    ([], "every selected record"),
    ([_proof("other")], "every selected record"),
    ([_proof(revision=None)], "persisted flow projection"),
    ([_proof(stale_leaf_count=1)], "current proven flow"),
    ([_proof(unproven_leaf_count=1)], "current proven flow"),
])
def test_record_proof_rejects_missing_stale_or_unrelated_evidence(rows, error):
    with pytest.raises(RuntimeError, match=error):
        asyncio.run(_require_record_flow_provenance(
            _ProvenanceCursor(rows), {"operation_id": "rebuild"}, (("speed", "one"),)))


@pytest.mark.parametrize("pending", [True, False])
def test_stale_vendor_waits_only_for_a_live_newer_split(pending):
    from business_api.project_publication_inputs import ProjectPublicationInputsChanged

    class Cursor(_ProvenanceCursor):
        async def execute(self, sql, params):
            if "awaiting_split" in sql:
                assert "pending.source_batch_id=source.source_batch_id" in sql
                assert params == (["speed"], ["one"], "local", "rebuild")
                return
            await super().execute(sql, params)

        async def fetchone(self):
            return {"awaiting_split": pending}

    job = {"job_type": "rebuild_vendor_resolution", "operation_id": "rebuild", "lease_token": "owned"}
    with pytest.raises(ProjectPublicationInputsChanged if pending else RuntimeError):
        asyncio.run(_require_record_flow_provenance(
            Cursor([_proof(stale_leaf_count=1)]), job, (("speed", "one"),)))


def test_record_proof_accepts_distinct_completed_revisions():
    assert asyncio.run(_require_record_flow_provenance(
        _ProvenanceCursor([_proof("one", 1), _proof("two", 3)]),
        {"operation_id": "rebuild"}, (("speed", "one"), ("speed", "two")))) == 3


@pytest.mark.parametrize("head,accepted", [(None, False), (4, False), (5, True), (7, True)])
def test_supplier_binds_only_a_current_persisted_head_at_least_as_new_as_its_prerequisite(head, accepted):
    class Cursor:
        async def execute(self, sql, params):
            assert "for share of head" in sql and "job.status='succeeded'" in sql
            assert params == ("vendor_resolution", 5)

        async def fetchone(self):
            return None if head is None else {"revision": head}

    if accepted:
        assert asyncio.run(_lock_current_vendor_resolution_revision(Cursor(), minimum_revision=5)) == head
    else:
        with pytest.raises(RuntimeError, match="current persisted vendor resolution head"):
            asyncio.run(_lock_current_vendor_resolution_revision(Cursor(), minimum_revision=5))


@pytest.mark.parametrize("extra_count,accepted", [(0, True), (1, False)])
def test_bounded_vendor_chunk_publishes_partial_count_but_never_extra_identity(extra_count, accepted):
    class ChunkCursor(_VendorCursor):
        async def execute(self, sql, params=()):
            await super().execute(sql, params)
            if "vendor_record_flow_provenance" in sql:
                for row in self._rows:
                    row["required_revision"] = 9
            elif "as current_resolution_count" in sql:
                assert len(params) == 3
                self._rows[0].update(organization_active_identity_count=5, active_identity_count=2,
                                     current_resolution_count=2, extra_resolution_count=extra_count)
            elif "count(*) as row_count from business_vendor_resolution_rows" in sql:
                self._rows = [{"row_count": 2}]

    cursor = ChunkCursor(stale_record_indexes=(0, 1))
    cursor.flow_output_revisions[:2] = [9, 12]
    job = {"job_id": "bounded-vendor", "job_type": "rebuild_vendor_resolution", "operation_id": "rebuild",
           "project_ids": [], "request_scope": {"source_records": [
               {"source_key": "speed", "record_key": key} for key in cursor.record_keys[:2]]}}
    if not accepted:
        with pytest.raises(RuntimeError, match="extra identities"):
            asyncio.run(rebuild_vendor_resolution(cursor, job))
        assert not any("insert into business_vendor_resolution_outputs" in sql for sql, _ in cursor.calls)
        return
    result = asyncio.run(rebuild_vendor_resolution(cursor, job))
    assert (result.row_count, result.flow_output_revision) == (2, 12)
    assert [row[13] for row in _inserted_values(cursor, "business_vendor_resolution_rows", 17)] == [9, 12]
