"""Full input-count checks for delta transport; not performance qualification."""

import json
import uuid
from time import perf_counter

from business_api.impact import ImpactGraph
from business_api.models import (
    SourceDeltaCommitRequest,
    SourceImportRequest,
    SourceInventoryRequest,
    UserContext,
)
from business_api.postgres_repository import PostgresBusinessRepository
from costflow.services.source_delta import build_source_inventory
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


def test_25208_source_inventory_uploads_only_200_changed_bodies(postgres_dsn, monkeypatch, record_property):
    from psycopg import AsyncCursor

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="delta-scale", role="super_admin")
        impact = ImpactGraph().resolve("import", "source_rows")
        rows = [{"record_key": f"scale:{index:05d}", "request_no": f"20260913{index:05d}",
                 "amount": "100", "flow_split_amount": "100", "payee": "Acme", "status": "Approved",
                 "flow_type": "Speed Lark", "desc_project": f"Scale Project {index % 438:03d}",
                 "sw_project_addr": f"Scale Project {index % 438:03d}", "sw_cost_code": "01-01-0010"}
                for index in range(25208)]
        # The changed records span exactly twelve source project names. This
        # test does not claim financial write scopes before projection runs.
        for index in range(200):
            rows[index]["desc_project"] = rows[index]["sw_project_addr"] = f"Scale Project {index % 12:03d}"
        try:
            initial = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
                client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=rows)
            started = perf_counter()
            first = await repository.import_source(initial, user=user, impact=impact,
                operation_id=initial.client_import_id, diagnostics_id="scale-seed")
            record_property("initial_source_import_ms", (perf_counter() - started) * 1000)
            async with repository._pool.connection() as conn:
                untouched_before = await (await conn.execute("select record_key,xmin::text as version "
                    "from source_transactions where record_key>='scale:00200' order by record_key")).fetchall()
            incoming = [{**row, "amount": "101", "flow_split_amount": "101"} if index < 200 else row
                        for index, row in enumerate(rows)]
            inventory = SourceInventoryRequest.model_validate(build_source_inventory(incoming,
                source_key="speed_lark", base_revision=first.revision, import_mode="snapshot"))
            started = perf_counter()
            checked = await repository.compare_source_inventory(inventory, user=user)
            record_property("inventory_check_ms", (perf_counter() - started) * 1000)
            assert len(checked.upload_record_keys) == 200 and checked.unchanged_count == 25008
            assert checked.removed_record_keys == []
            commit = SourceDeltaCommitRequest(source_kind="source_rows", source_key="speed_lark",
                base_revision=first.revision, client_import_id=uuid.uuid4().hex, import_mode="snapshot",
                rows=incoming[:200], inventory=inventory, inventory_hash=checked.inventory_hash)
            assert len(json.dumps(commit.model_dump()).encode()) < len(json.dumps(initial.model_dump()).encode())
            body_reads = []
            execute = AsyncCursor.execute

            async def observe(cur, sql, params=None, **kwargs):
                normalized = " ".join(str(sql).lower().split())
                if normalized.startswith("select") and "raw_json" in normalized and "from source_transactions" in normalized:
                    body_reads.append(params)
                return await execute(cur, sql, params, **kwargs)

            monkeypatch.setattr(AsyncCursor, "execute", observe)
            started = perf_counter()
            changed = await repository.commit_source_delta(commit, user=user, impact=impact,
                operation_id=commit.client_import_id, diagnostics_id="scale-change")
            record_property("delta_source_commit_ms", (perf_counter() - started) * 1000)
            assert changed.revision == first.revision + 1 and changed.rows_imported == 25208
            assert len(body_reads) == 2  # Before comparison and persisted changed-content hashes.
            assert all(set(params[1]) == set(checked.upload_record_keys) for params in body_reads)
            async with repository._pool.connection() as conn:
                untouched_after = await (await conn.execute("select record_key,xmin::text as version "
                    "from source_transactions where record_key>='scale:00200' order by record_key")).fetchall()
                assert untouched_after == untouched_before
                counts = await (await conn.execute("select count(*) as total,count(*) filter(where amount='101') as changed "
                                                  "from source_transactions where is_deleted=0")).fetchone()
                assert dict(counts) == {"total": 25208, "changed": 200}
                stored = await (await conn.execute("select payload from business_mutations where operation_id=%s",
                                                  (commit.client_import_id,))).fetchone()
                assert len(stored["payload"]["rows"]) == 200
                assert stored["payload"]["source_change_counts"]["source_changed_rows"] == 200
        finally:
            await repository._pool.close()

    _run_async(scenario())
