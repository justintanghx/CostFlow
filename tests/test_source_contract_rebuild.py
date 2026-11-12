import asyncio
import copy
import json
from types import SimpleNamespace

import pytest

from business_api.source_contract_import import parse_capture_manifest, prepare_packets
from business_api.source_contract_rebuild import (
    TABLES,
    begin_replacement,
    ledger_snapshot_hash,
    manual_reference_plans,
)
from tests.test_source_contract_import import CODES, PROJECTS, VENDORS, manifest


def fixture():
    data = manifest()
    rows, metadata = parse_capture_manifest(data)
    packets = prepare_packets(
        rows, metadata["schema"], projects=PROJECTS, vendors=VENDORS, codes=CODES
    )
    packet = packets[0]
    contract = packet["source_contract"]
    line = contract["details"][0]
    snapshot = {table: [] for table in TABLES}
    snapshot["cloud_contract_ledger"] = [
        {
            "id": "old",
            "project_id": "S0047",
            "vendor_id": "V1",
            "raw_json": json.dumps({"source_identity": packet["source_identity"]}),
        }
    ]
    snapshot["cloud_contract_ledger_lines"] = [
        {
            "id": "old-line",
            "contract_id": "old",
            "project_id": "S0047",
            "scope_cost_code": "06-11-0030",
        }
    ]
    snapshot["cloud_contract_row_overrides"] = [
        {
            "row_id": "manual",
            "contract_ids_json": '["old"]',
            "raw_json": '{"allocation_line_id":"old-line"}',
        }
    ]
    snapshot["split_rows"] = [
        {
            "row_id": "manual",
            "leaf_overrides_json": '{"attributed_contract":"old-line"}',
            "recognized_cost_code": "06-11-0030",
            "recognized_cost_code_state": "user",
        }
    ]
    return snapshot, packets, contract, line, metadata


def test_manual_migration_uses_source_identity_and_preserves_original_snapshot():
    before, packets, contract, line, _ = fixture()
    original = copy.deepcopy(before)
    row_id, plan = manual_reference_plans(before, packets, frozenset(r["code"] for r in CODES))[0]
    assert row_id == "manual"
    assert plan.status == "migrated"
    assert plan.new_contract_id == contract["contract_id"]
    assert plan.new_line_id == line["line_id"]
    assert plan.effective_for_deduplication
    assert plan.original_choice["contract_ids_json"] == '["old"]'
    assert before == original


def test_legacy_name_amount_is_not_identity_and_pending_keeps_original_ids():
    before, packets, _, _, _ = fixture()
    before["cloud_contract_ledger"][0]["raw_json"] = "{}"
    plan = manual_reference_plans(before, packets, frozenset(r["code"] for r in CODES))[0][1]
    assert plan.status == "pending_restore"
    assert not plan.effective_for_deduplication
    assert plan.old_contract_id == "old" and plan.old_line_id == "old-line"
    assert plan.original_choice["contract_ids_json"] == '["old"]'


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_empty_legacy_metadata_is_unproven_identity_not_a_batch_crash(raw):
    before, packets, _, _, _ = fixture()
    before["cloud_contract_ledger"][0]["raw_json"] = raw
    plan = manual_reference_plans(before, packets, frozenset(r["code"] for r in CODES))[0][1]
    assert plan.status == "pending_restore"
    assert not plan.effective_for_deduplication


def test_explicit_clear_is_preserved_and_multi_choice_is_not_partially_migrated():
    before, packets, _, _, _ = fixture()
    before["cloud_contract_row_overrides"][0].update(contract_ids_json="[]", raw_json="{}")
    before["split_rows"][0]["leaf_overrides_json"] = '{"attributed_contract":""}'
    assert (
        manual_reference_plans(before, packets, frozenset(r["code"] for r in CODES))[0][1].status
        == "manual_clear"
    )
    before["cloud_contract_row_overrides"][0]["contract_ids_json"] = '["old","another"]'
    plan = manual_reference_plans(before, packets, frozenset(r["code"] for r in CODES))[0][1]
    assert plan.status == "pending_restore"
    assert plan.basis == "manual_multi_contract_choice_requires_batch"


def test_split_only_manual_line_is_not_dropped():
    before, packets, contract, _, _ = fixture()
    before["cloud_contract_row_overrides"] = []
    plan = manual_reference_plans(before, packets, frozenset(r["code"] for r in CODES))[0][1]
    assert plan.status == "migrated"
    assert plan.new_contract_id == contract["contract_id"]


def test_explicit_replacement_requires_fresh_ledger_preview():
    data = manifest()
    data["mode"] = "replace_all_recoverable"
    with pytest.raises(ValueError, match="preview_required"):
        parse_capture_manifest(data)
    data["expected_ledger_hash"] = "0" * 64
    _, metadata = parse_capture_manifest(data)
    assert metadata["mode"] == data["mode"]
    assert metadata["expected_ledger_hash"] == data["expected_ledger_hash"]


class SnapshotCursor:
    def __init__(self, before):
        self.before, self.result, self.inserted = before, [], False

    async def execute(self, sql, params):
        if "to_jsonb(t)" in sql:
            table = sql.split(" from ")[1].split()[0]
            self.result = [{"row_data": row} for row in self.before[table]]
        elif "select status,after_snapshot from business_source_contract_rebuilds" in sql:
            self.result = getattr(self, "previous", [])
        elif "insert into business_source_contract_rebuilds" in sql:
            self.inserted = True
            self.result = [{"before_snapshot": json.loads(params[-1])}]
        else:
            raise AssertionError(sql)

    async def fetchall(self):
        return self.result

    async def fetchone(self):
        return self.result[0] if self.result else None


def test_new_manual_flow_choices_are_read_at_commit_but_new_ledger_edits_reject():
    before, _, _, _, metadata = fixture()
    metadata.update(
        mode="replace_all_recoverable", expected_ledger_hash=ledger_snapshot_hash(before)
    )
    # A new manual flow choice does not block the import and is captured now.
    before["cloud_contract_row_overrides"].append({"row_id": "new", "contract_ids_json": "[]"})
    cur = SnapshotCursor(before)
    state = asyncio.run(
        begin_replacement(
            cur,
            SimpleNamespace(source_metadata=metadata),
            user=SimpleNamespace(org_id="local", user_id="admin"),
        )
    )
    assert cur.inserted and len(state[1]["cloud_contract_row_overrides"]) == 2
    # A new ledger edit cannot be discarded by a preview prepared earlier.
    before["cloud_contract_ledger"][0]["contract_amount"] = 123
    cur = SnapshotCursor(before)
    with pytest.raises(ValueError, match="ledger_changed_repreview"):
        asyncio.run(
            begin_replacement(
                cur,
                SimpleNamespace(source_metadata=metadata),
                user=SimpleNamespace(org_id="local", user_id="admin"),
            )
        )
    assert not cur.inserted


def test_replay_uses_saved_after_state_without_overwriting_new_flow_choice():
    before, _, _, _, metadata = fixture()
    metadata.update(mode="replace_all_recoverable", expected_ledger_hash=ledger_snapshot_hash(before))
    after = copy.deepcopy(before)
    after["cloud_contract_ledger"][0]["contract_amount"] = 100
    cur = SnapshotCursor(after)
    cur.previous = [{"status": "applied", "after_snapshot": copy.deepcopy(after)}]
    after["cloud_contract_row_overrides"].append({"row_id": "new", "contract_ids_json": "[]"})
    state = asyncio.run(begin_replacement(cur, SimpleNamespace(source_metadata=metadata),
                                         user=SimpleNamespace(org_id="local", user_id="admin")))
    assert state[1] is None and not cur.inserted
    after["cloud_contract_ledger"][0]["contract_amount"] = 101
    with pytest.raises(ValueError, match="ledger_changed_repreview"):
        asyncio.run(begin_replacement(cur, SimpleNamespace(source_metadata=metadata),
                                     user=SimpleNamespace(org_id="local", user_id="admin")))


def test_real_import_queue_is_bounded_and_keeps_one_dependency_operation(monkeypatch):
    from business_api.impact import ImpactGraph
    from business_api.source_contract_rebuild import queue_source_contract_projection_jobs

    calls = []

    class Cursor:
        async def execute(self, query, params=None):
            self.query = query

        async def fetchall(self):
            if "source_transactions" in self.query:
                return [
                    {"source_key": "payment_lark", "record_key": f"payment:{n}"} for n in range(513)
                ]
            return [{"project_id": f"P{n:02}"} for n in range(17)]

    async def queue(cur, impact, **kwargs):
        calls.append((impact, kwargs))
        return impact.compute_jobs

    monkeypatch.setattr("business_api.file_imports._queue_jobs", queue)
    result = asyncio.run(
        queue_source_contract_projection_jobs(
            Cursor(),
            ImpactGraph().resolve("import", "contract_ledger"),
            audit_id="audit",
            operation_id="same-operation",
            diagnostics_id="diag",
            source_detail="verified-source",
            rows_imported=5498,
            rows_skipped=0,
        )
    )
    assert len(result) == 12
    assert [len(call[1]["request_scope"]["source_records"]) for call in calls[:3]] == [256, 256, 1]
    assert [len(call[1]["project_ids"]) for call in calls[3:]] == [16, 1]
    assert {call[1]["operation_id"] for call in calls} == {"same-operation"}
    assert all(call[1]["request_scope"]["scope_kind"] != "global" for call in calls)


@pytest.mark.parametrize("source_key,source_batch_id", [("", ""), ("speed_lark", "current-batch")])
def test_internal_queue_keeps_explicit_source_binding(source_key, source_batch_id):
    from business_api.file_imports import _queue_jobs
    from business_api.impact import ImpactGraph

    calls = []

    class Cursor:
        async def execute(self, query, params):
            calls.append((query, params))

    scope = {"scope_version": 2, "scope_kind": "records",
             "source_records": [{"source_key": "speed_lark", "record_key": "one"}]}
    jobs = asyncio.run(_queue_jobs(Cursor(),
        ImpactGraph().resolve("import", "contract_ledger").model_copy(update={
            "compute_jobs": ["fingerprint_source_rows"]}),
        audit_id="audit", operation_id="one-operation", diagnostics_id="diagnostics",
        source_detail="bounded prerequisite", rows_imported=0, rows_skipped=0,
        request_scope=scope, source_key=source_key, source_batch_id=source_batch_id))
    assert len(jobs) == len(calls) == 1
    assert calls[0][1][7:9] == (source_key, source_batch_id)
    assert jobs[0].request_scope["source_records"] == scope["source_records"]
