from __future__ import annotations

import json

from costflow.db import Database, FlowTransactionDAO
from costflow.services.source_change_service import (
    SOURCE_ROW_ENTITY,
    SourceChangeService,
    apply_cloud_source_row_to_flow,
)
from costflow.services.source_versioning import compute_row_hash
from costflow.services.sync_contracts import MutationContext


def _row(record_key: str, *, amount: str = "100", source_row: int = 1, ts: str = "1.0"):
    return {
        "record_key": record_key,
        "source_key": "speed_lark",
        "request_no": record_key,
        "amount": amount,
        "payee": "Vendor",
        "source_row": source_row,
        "imported_at": ts,
        "updated_at": ts,
        "source_artifact_path": f"C:/tmp/{ts}.xlsx",
    }


def _ctx():
    return MutationContext.user_action(
        actor_user_id="alice",
        action="source_import",
        entity_type="source",
        entity_key="speed_lark",
        client_request_id="req-1",
    )


def test_row_hash_ignores_volatile_import_fields():
    a = _row("r1", source_row=1, ts="1.0")
    b = _row("r1", source_row=99, ts="999.0")
    assert compute_row_hash(a) == compute_row_hash(b)
    assert compute_row_hash(a) != compute_row_hash({**b, "amount": "101"})


def test_source_change_service_queues_only_real_row_deltas(tmp_path):
    db = Database(str(tmp_path / "t.db"))
    service = SourceChangeService(db)

    first = service.record_source_snapshot("speed_lark", [_row("r1"), _row("r2")], context=_ctx())
    assert first == {"inserted": 2, "updated": 0, "deleted": 0, "unchanged": 0, "queued": 2}
    db.execute("DELETE FROM sync_queue")

    same_business_rows = [
        _row("r1", source_row=10, ts="50.0"),
        _row("r2", source_row=20, ts="60.0"),
    ]
    no_op = service.record_source_snapshot("speed_lark", same_business_rows, context=_ctx())
    assert no_op == {"inserted": 0, "updated": 0, "deleted": 0, "unchanged": 2, "queued": 0}
    assert db.fetchone("SELECT COUNT(*) AS n FROM sync_queue WHERE status='pending'")["n"] == 0

    changed = service.record_source_snapshot(
        "speed_lark",
        [_row("r1", amount="150"), _row("r3", amount="300")],
        context=_ctx(),
    )
    assert changed == {"inserted": 1, "updated": 1, "deleted": 1, "unchanged": 0, "queued": 3}
    queued = db.fetchall(
        "SELECT entity_type, entity_key, action, payload_json FROM sync_queue "
        "WHERE status='pending' ORDER BY entity_key"
    )
    assert [row["entity_type"] for row in queued] == [SOURCE_ROW_ENTITY] * 3
    assert {row["action"] for row in queued} == {"upsert", "delete"}
    payload = json.loads(queued[0]["payload_json"])
    assert payload["outbox_created_by"] == "user_action"
    envelope = payload["_change_envelope"]
    assert envelope["entity"] == SOURCE_ROW_ENTITY
    assert envelope["action"] in {"source_row.upsert", "source_row.delete"}
    assert envelope["primary_key"]["source_key"] == "speed_lark"
    assert envelope["primary_key"]["record_key"]
    db.close()


def test_apply_cloud_source_row_to_flow_updates_display_cache(tmp_path):
    db = Database(str(tmp_path / "t.db"))
    row_payload = _row("r1", amount="125")
    applied = apply_cloud_source_row_to_flow(
        db,
        {
            "source_key": "speed_lark",
            "record_key": "r1",
            "payload_json": json.dumps(row_payload, ensure_ascii=False, sort_keys=True),
            "is_deleted": 0,
        },
    )
    assert applied == "speed_lark"
    assert FlowTransactionDAO(db).count() == 1
    assert (
        db.fetchone("SELECT amount FROM flow_transactions WHERE record_key='r1'")["amount"] == "125"
    )

    deleted = apply_cloud_source_row_to_flow(
        db,
        {"source_key": "speed_lark", "record_key": "r1", "is_deleted": 1},
    )
    assert deleted == "speed_lark"
    assert FlowTransactionDAO(db).count() == 0
    db.close()
