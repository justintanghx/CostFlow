"""A single Speed Lark refresh reaches verified client data with field overrides."""
from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from business_api.app import create_app
from business_api.change_events import PostgresChangeEventStore
from business_api.models import UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from costflow.services.cloud_runtime import (
    CloudScope,
    HttpxCloudRuntimeAdapter,
    SessionReady,
)
from costflow.services.cloud_view_authority import validate_view_snapshot
from costflow.services.source_delta import build_source_inventory
from costflow.services.source_import_outcome import (
    format_source_import_receipt,
    source_timestamp_explanation,
)
from tests.test_business_api_contracts import FakeSessionChecker, _settings
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn

@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
@pytest.mark.parametrize("workers", [1, 2, 5])
def test_speed_refresh_preserves_only_manual_fields_and_reaches_verified_snapshot(postgres_dsn, monkeypatch, workers):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    user = UserContext(user_id="speed-roundtrip", role="super_admin")

    class Auth:
        async def user_from_bearer(self, token):
            return user

    repo = PostgresBusinessRepository(postgres_dsn)
    events = PostgresChangeEventStore(postgres_dsn)
    app = create_app(_settings(), auth_backend=Auth(), session_checker=FakeSessionChecker(), repository=repo,
                     read_model_provider=PostgresReadModelProvider(postgres_dsn), change_event_store=events)
    app.router.add_event_handler("shutdown", events._pool.close)
    headers = {"Authorization": "Bearer synthetic", "X-CostFlow-Client-Version": "2.4.6",
               "X-CostFlow-Actor-Session-Id": "roundtrip", "X-CostFlow-Presentation-Contract": "costflow.view_presentation.v4"}
    rows = [{"record_key": f"roundtrip:{i}", "request_no": f"20260930{i:05d}", "amount": "100",
             "flow_split_amount": "100", "payee": "Acme", "status": "Approved", "flow_type": "Speed Lark",
             "desc_project": "Roundtrip", "sw_project_addr": "Roundtrip", "sw_cost_code": "01-01-0010",
             "raw_json": {"__lark_source_times": {"updated_at": "2026-09-01T00:00:00Z"}}} for i in range(10)]
    with TestClient(app) as client:
        async def seed():
            async with repo._pool.connection() as c:
                await c.execute("update cloud_project_master set project_name='Roundtrip',revision=revision+1 where project_id='project-1'")
                await c.execute("insert into cloud_cost_code_dict(org_id,code,description,level) "
                                "values('local','01-00-0000','General',1),('local','01-01-0010','Original',3)")
                await c.execute("insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                                "values(1,'roundtrip-contracts','recalculate_contract_rollups',0)")
        client.portal.call(seed)

        async def drain():
            for _ in range(10):
                runs = await asyncio.gather(*(repo.run_queued_compute_jobs(max_jobs=10) for _ in range(workers)))
                assert all(run.failed == 0 for run in runs), [run.model_dump() for run in runs]
                async with repo._pool.connection() as c:
                    remaining = await (await c.execute("select count(*) as n from business_compute_jobs "
                                                       "where status not in ('succeeded','done','cancelled')")).fetchone()
                if not remaining["n"]:
                    return
            raise AssertionError("publication queue did not drain")

        def import_rows(revision):
            inventory = build_source_inventory(rows, source_key="speed_lark", base_revision=revision, import_mode="snapshot")
            response = client.post("/source/inventory", json=inventory, headers=headers)
            assert response.status_code == 200, response.text
            plan = response.json()
            operation = uuid.uuid4().hex
            body = {"source_kind": "source_rows", "source_key": "speed_lark", "base_revision": revision,
                    "import_mode": "snapshot", "client_import_id": operation, "inventory": inventory,
                    "inventory_hash": plan["inventory_hash"], "removed_record_keys": plan["removed_record_keys"],
                    "rows": [row for row in rows if row["record_key"] in plan["upload_record_keys"]]}
            write_headers = {**headers, "Idempotency-Key": operation}
            response = client.post("/source/delta", json=body, headers=write_headers)
            assert response.status_code == 200, response.text
            receipt = response.json()
            replay = client.post("/source/delta", json=body, headers=write_headers)
            assert replay.status_code == 200 and replay.json() == receipt
            assert not receipt.get("source_conflicts")
            assert receipt["rows_imported"] == 10
            return receipt

        async def leaves():
            async with repo._pool.connection() as c:
                return await (await c.execute("select * from business_flow_projection_leaf_rows where is_leaf order by record_key,row_id")).fetchall()

        def edit(index, field, value):
            target = client.portal.call(leaves)[index]
            operation = uuid.uuid4().hex
            body = {"operation": "update", "entity_type": "split_row", "entity_id": target["row_id"],
                    "expected_revision": target["output_revision"], "revision_scope": "row", "field_key": field,
                    "client_mutation_id": operation, "payload": {"row_id": target["row_id"], "project_id": "project-1",
                                                                  "field_key": field, "new_value": value}}
            response = client.post("/mutations", json=body, headers={**headers, "Idempotency-Key": operation})
            assert response.status_code == 200, response.text
            client.portal.call(drain)

        adapter = HttpxCloudRuntimeAdapter(base_url="http://testserver", token_provider=lambda: "synthetic",
            session_id_provider=lambda: "roundtrip", session_registrar=lambda: SessionReady(user.user_id, "roundtrip", True), client=client)
        scope = CloudScope(user.user_id, "local", "__org__", "flow")

        def snapshot():
            manifest = adapter.fetch_snapshot_manifest(scope)
            result = adapter.fetch_snapshot(manifest)
            verified = validate_view_snapshot(result, expected_scope=scope)
            assert verified.state == "ready"
            return result

        first = import_rows(0)
        client.portal.call(drain)
        before = snapshot()
        edit(0, "remark", "keep manual remark")
        edit(1, "split_amount", "150.25")
        rows = [{**row, "amount": "101.75", "flow_split_amount": "101.75",
                 "raw_json": {"__lark_source_times": {"updated_at": "2026-09-02T00:00:00Z"}}} for row in rows]
        second = import_rows(first["revision"])
        assert second["business_changed"] is True
        assert second["source_meta"]["updated_at"] >= first["source_meta"]["updated_at"]
        assert "display" in format_source_import_receipt(second).lower() or "显示" in format_source_import_receipt(second)
        client.portal.call(drain)
        after = snapshot()
        assert after.manifest.revision.split(":")[0] == before.manifest.revision.split(":")[0] == "flow"
        assert tuple(map(int, after.manifest.revision.split(":")[1:])) > tuple(map(int, before.manifest.revision.split(":")[1:]))
        assert after.manifest.content_hash != before.manifest.content_hash
        actual = client.portal.call(leaves)
        assert len(actual) == 10
        assert Decimal(actual[0]["split_amount"]) == Decimal("101.75")
        assert Decimal(actual[1]["split_amount"]) == Decimal("150.25")
        assert all(Decimal(row["split_amount"]) == Decimal("101.75") for row in actual[2:])
        # Verified client payload, not just storage rows, must carry the same values.
        values = [row["values"] for row in after.payload["rows"]]
        noted = [row for row in values if row.get("remark") == "keep manual remark"]
        assert len(noted) == 1 and Decimal(str(noted[0]["split_amount"])) == Decimal("101.75")
        assert sum(Decimal(str(row["split_amount"])) == Decimal("150.25") for row in values) == 1
        assert sum(Decimal(str(row["split_amount"])) == Decimal("101.75") for row in values) == 9
        metadata_scope = CloudScope(user.user_id, "local", "__org__", "source_metadata")
        metadata = adapter.fetch_snapshot(adapter.fetch_snapshot_manifest(metadata_scope))
        validate_view_snapshot(metadata, expected_scope=metadata_scope)
        source = next(row["values"] for row in metadata.payload["rows"] if row["values"]["source_key"] == "speed_lark")
        assert source["updated_at"] == second["source_meta"]["updated_at"]
        assert source["status"] == second["source_meta"]["status"]
        assert "display" in source_timestamp_explanation().lower() or "显示" in source_timestamp_explanation()
