import json

from costflow.db import Database
from costflow.services.local_rescue_service import STATUS_APPROVED, LocalRescueService
from costflow.services.sync_engine import MIRROR_ENTITIES


def _insert_project(db: Database) -> None:
    db.execute(
        """
        INSERT INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at, revision, is_deleted
        ) VALUES('local','P-1','One Main','1','2',1,0)
        """
    )
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, project_type, cost_owner,
            created_at, updated_at, revision, is_deleted
        ) VALUES('local','P-1','SFH','Alice','1','3',2,0)
        """
    )
    db.execute(
        """
        INSERT INTO split_rows(
            org_id, row_id, record_id, level, sort_order, project_name,
            cost_code, split_amount, is_user_modified, updated_at,
            recognized_project_id, revision, is_deleted
        ) VALUES('local','row-1',1,0,0,'One Main','03-00-0000',125.0,1,4,'P-1',1,0)
        """
    )
    db.execute(
        """
        INSERT INTO cloud_cost_code_overrides(
            org_id, project_id, cost_code, field_key, override_value,
            created_at, updated_at, revision, is_deleted
        ) VALUES('local','P-1','03-00-0000','unincurred','','1','5',1,0)
        """
    )


def test_rescue_request_schema_is_syncable(tmp_path):
    db = Database(str(tmp_path / "t.db"))

    assert db.fetchone("SELECT COUNT(*) AS n FROM cloud_rescue_requests")["n"] == 0
    assert "rescue_request" in MIRROR_ENTITIES
    assert MIRROR_ENTITIES["rescue_request"].table == "cloud_rescue_requests"

    db.close()


def test_local_rescue_request_can_be_submitted_and_approved(tmp_path):
    db = Database(str(tmp_path / "t.db"))
    _insert_project(db)
    service = LocalRescueService(db)

    candidates = service.scan_projects()
    candidate = next(row for row in candidates if row["project_id"] == "P-1")
    assert candidate["profile_rows"] == 1
    assert candidate["split_rows"] == 1
    assert candidate["user_split_rows"] == 1
    assert candidate["override_rows"] == 1

    request_id = service.create_project_request(
        "P-1", requester_user_id="u-1", requester_label="User One"
    )
    request = db.fetchone("SELECT * FROM cloud_rescue_requests WHERE id=?", (request_id,))
    assert request["status"] == "pending"
    summary = json.loads(request["summary_json"])
    assert summary["counts"]["project_profile"] == 1
    assert summary["counts"]["split_row"] == 1

    counts = service.approve_request(request_id, approved_by="admin")

    assert counts["project_profile"] == 1
    assert counts["split_row"] == 1
    assert (
        db.fetchone("SELECT status FROM cloud_rescue_requests WHERE id=?", (request_id,))["status"]
        == STATUS_APPROVED
    )
    queued_types = {
        row["entity_type"]
        for row in db.fetchall("SELECT entity_type FROM sync_queue WHERE status='pending'")
    }
    assert {"rescue_request", "project_master", "project_profile", "split_row"}.issubset(
        queued_types
    )

    split_payload = db.fetchone(
        "SELECT payload_json FROM sync_queue WHERE entity_type='split_row' LIMIT 1"
    )
    envelope = json.loads(split_payload["payload_json"])["_change_envelope"]
    assert envelope["entity"] == "split_row"
    assert envelope["primary_key"]["row_id"] == "row-1"

    db.close()
