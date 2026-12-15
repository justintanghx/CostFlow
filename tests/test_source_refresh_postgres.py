"""Source refreshes preserve unchanged rows, generations and personal edits."""

import asyncio
import uuid

import pytest

from business_api.authority_jobs import recalculate_contract_rollups
from business_api.impact import ImpactGraph
from business_api.models import SourceImportRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import RevisionConflict
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("extra", [
    {}, {"source_row": "5", "amount": "10.00", "source_sheet": "合同"},
    {"raw_json": {"text": "原文", "currency": " USD ", "imported_at": 9}},
    {"raw_json": '{"amount": "1.00", "unknown": [1, null]}'},
    {"raw_json": "broken json"}, {"raw_json": "[1,2]"}, {"raw_json": ""},
    {"source_row": "not-a-row", "source_record_id": "manual-id", "updated_at": 99},
])
def test_desktop_source_delta_hash_matches_authoritative_normalization(extra):
    from business_api.source_import_changes import source_content_hash as server_hash
    from costflow.services.source_delta import build_source_inventory, source_content_hash

    row = {"record_key": "speed_lark:request:001", "payee": " Home Depot ", **extra}
    request = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0, rows=[row])
    assert source_content_hash(row, "speed_lark") == server_hash(request.rows[0], "speed_lark")
    inventory = build_source_inventory([row], source_key="speed_lark", base_revision=0, import_mode="snapshot")
    assert inventory["items"] == [{"record_key": row["record_key"], "content_hash": server_hash(request.rows[0], "speed_lark")}]
    with pytest.raises(ValueError):
        build_source_inventory([row, row], source_key="speed_lark", base_revision=0, import_mode="snapshot")
    with pytest.raises(ValueError):
        source_content_hash({**row, "currency": "EUR"}, "speed_lark")


def test_source_inventory_http_requires_permission_and_valid_identity(postgres_dsn, tmp_path, worker_runner=None):
    import selectors

    from fastapi.testclient import TestClient

    from business_api.app import create_app
    from business_api.config import Settings
    from tests.test_business_api_runtime_events import _Auth

    class Auth(_Auth):
        async def user_from_bearer(self, token):
            return UserContext(user_id="other-user" if token == "other-admin" else "inventory-user",
                role="super_admin" if token in {"admin", "other-admin"} else "viewer")

    repository = PostgresBusinessRepository(postgres_dsn)
    app = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0",
        supabase_url="http://kong:8000", supabase_anon_key="anon"), auth_backend=Auth(), repository=repository)
    body = {"source_key": "speed_lark", "base_revision": 0, "import_mode": "incremental",
            "items": [{"record_key": "new-source", "content_hash": "a" * 64}]}
    with TestClient(app, backend_options={"loop_factory": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}) as client:
        headers = {"Authorization": "Bearer admin", "X-CostFlow-Client-Version": "2.3.2"}
        result = client.post("/source/inventory", json=body, headers=headers)
        assert result.status_code == 200, result.text
        assert result.json()["upload_record_keys"] == ["new-source"]
        assert client.post("/source/inventory", json={**body, "base_revision": 1}, headers=headers).status_code == 409
        assert client.post("/source/inventory", json={**body, "items": body["items"] * 2}, headers=headers).status_code == 422
        assert client.post("/source/inventory", json=body,
            headers={**headers, "Authorization": "Bearer viewer"}).status_code == 403
        from business_api.source_import_changes import source_content_hash

        request = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
            import_mode="incremental", rows=[{"record_key": "new-source", "amount": "10", "payee": "Acme"}])
        body["items"][0]["content_hash"] = source_content_hash(request.rows[0], "speed_lark")
        verified = client.post("/source/inventory", json=body, headers=headers).json()
        commit_body = {**request.model_dump(), "inventory": body, "inventory_hash": verified["inventory_hash"],
                       "removed_record_keys": [], "client_import_id": "http-source-delta"}
        write_headers = {**headers, "X-CostFlow-Actor-Session-Id": "inventory-session", "Idempotency-Key": "http-source-delta"}
        assert client.post("/source/delta", json={**commit_body, "rows": []}, headers=write_headers).status_code == 400
        committed = client.post("/source/delta", json=commit_body, headers=write_headers)
        assert committed.status_code == 200, committed.text
        assert committed.json()["rows_imported"] == 1 and committed.json()["revision"] == 1
        replay = client.post("/source/delta", json=commit_body, headers=write_headers)
        assert replay.status_code == 200 and replay.json() == committed.json()
        # A supplied inventory_hash cannot hide a changed manifest on replay.
        altered_inventory = {**body, "items": [{"record_key": "different-source", "content_hash": body["items"][0]["content_hash"]}]}
        assert client.post("/source/delta", json={**commit_body, "inventory": altered_inventory},
                           headers=write_headers).status_code == 409
        from psycopg import Connection
        from psycopg.types.json import Jsonb

        from business_api.models import SourceDeltaCommitRequest

        with Connection.connect(postgres_dsn) as conn:
            audit_payload = conn.execute("select payload from business_mutations where operation_id=%s",
                                         (committed.json()["operation_id"],)).fetchone()[0]
            assert "items" not in audit_payload["inventory"]
            assert audit_payload["inventory"]["item_count"] == 1
            # Old audit rows retained the complete validated request manifest.
            audit_payload["inventory"] = SourceDeltaCommitRequest.model_validate(commit_body).inventory.model_dump()
            conn.execute("update business_mutations set payload=%s where operation_id=%s",
                         (Jsonb(audit_payload), committed.json()["operation_id"]))
        legacy_replay = client.post("/source/delta", json=commit_body, headers=write_headers)
        assert legacy_replay.status_code == 200 and legacy_replay.json() == committed.json()
        identity = {"source_key": "speed_lark", "idempotency_key": "http-source-delta"}
        recovered = client.post("/source/delta/result", json=identity, headers=headers)
        assert recovered.status_code == 200 and recovered.json() == committed.json()
        assert client.post("/source/delta/result", json={**identity, "source_key": "payment_lark"}, headers=headers).status_code == 404
        assert client.post("/source/delta/result", json=identity,
            headers={**headers, "Authorization": "Bearer other-admin"}).status_code == 404
        from urllib.parse import urlsplit

        from openpyxl import Workbook

        from costflow.services.raw_file_import_client import RawFileImportClient, RawImportRequest
        from costflow.services.source_delta import SourceDeltaWorker

        path = tmp_path / "delta-payment.xlsx"
        workbook = Workbook()
        workbook.active.title = "Payment Request 2026"
        prefix = "Payment Details (Project Expense - Hard Cost)"
        workbook.active.append(["Request No.", "Status", "Level", "Confirm Total Amount", prefix + "-Project",
                               prefix + "-Cost Code", prefix + "-Reason for payment", prefix + "-Amount"])
        workbook.active.append(["delta-payment-1", "Approved", "Project Expense (Hard Cost)", "10",
                               "Project One", "01-01-0010", "Materials", "10"])
        workbook.save(path)
        calls = []

        def transport(method, url, request_headers, chunks, timeout):
            parsed = urlsplit(url)
            route = parsed.path + ("?" + parsed.query if parsed.query else "")
            calls.append(route)
            response = client.request(method, route, headers=request_headers, content=b"".join(chunks))
            return response.status_code, response.content

        raw_client = RawFileImportClient(base_url="http://testserver", token_provider=lambda: "admin", transport=transport)
        raw_request = RawImportRequest(import_type="source_payment_lark", file_path=str(path), org_id="local",
            actor_session_id="inventory-session", idempotency_key="desktop-delta-payment", base_revision=0,
            client_version="2.3.2", import_mode="snapshot")
        worker = SourceDeltaWorker(raw_client, raw_request, source_key="payment_lark")
        if worker_runner is None:
            preview = worker.preview()
            assert calls == ["/source/inventory", "/source/delta?preview=true"]
            terminal = worker.confirm()
        else:
            preview, terminal = worker_runner(worker, calls)
        assert preview["status"] == "awaiting_confirmation"
        assert preview["report"]["delta_upload_rows"] == 1
        assert terminal["status"] == "succeeded" and terminal["rows_imported"] == 1
        resumed = SourceDeltaWorker(raw_client, raw_request, source_key="payment_lark", resume_existing=True)
        assert resumed.preview() == terminal
        assert calls == ["/source/inventory", "/source/delta?preview=true", "/source/delta", "/source/delta/result"]
        from dataclasses import replace

        from costflow.services.raw_file_import_client import ImportCancelled

        cancelled = SourceDeltaWorker(raw_client, replace(raw_request,
            idempotency_key="cancelled-delta", base_revision=terminal["revision"]), source_key="payment_lark")
        assert cancelled.preview()["report"]["delta_upload_rows"] == 0
        assert cancelled.cancel_preview()["status"] == "cancelled"
        with pytest.raises(ImportCancelled):
            cancelled.confirm()
        assert calls.count("/source/delta") == 1


def test_financial_leaf_input_difference_ignores_receipt_and_numeric_representation():
    from business_api.flow_financial_changes import _financial_hash, financial_leaf_difference

    fact = {"project_id": "A", "cost_code": "01-01-0010", "split_amount": "10.00",
            "include_in_dynamic": "yes", "leaf_vendor_id": None, "leaf_vendor_name": None,
            "payee": "Acme", "allocation_line_id": ""}
    before = {"row-a": {"project_id": "A", "financial_hash": _financial_hash(fact)}}
    relocated = {**fact, "split_amount": "10", "source_sheet": "New sheet", "source_row": 999,
                 "source_batch_id": "new-batch", "remark": "new note"}
    assert _financial_hash(relocated) == before["row-a"]["financial_hash"]
    assert financial_leaf_difference(before, before).changed_leaf_ids == ()
    moved = {"row-a": {"project_id": "B", "financial_hash": _financial_hash({**fact, "project_id": "B"})}}
    difference = financial_leaf_difference(before, moved)
    assert difference.changed_leaf_ids == ("row-a",)
    assert difference.candidate_project_ids == ("A", "B")
    assert financial_leaf_difference(before, {}).candidate_project_ids == ("A",)


def test_source_change_categories_and_transaction_work_counts(postgres_dsn):
    from business_api.source_import_changes import plan_source_import_changes
    from scripts.phase9_projection_performance_collect import (
        _RunSqlObserver,
        _transaction_tuple_counts,
    )

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into source_transactions(source_key,record_key,amount,"
                        "source_sheet,source_row,is_deleted,raw_json) values "
                        "('count-source','content','10','old',1,0,'{}'),"
                        "('count-source','location','10','old',1,0,'{}'),"
                        "('count-source','restored','10','old',1,1,'{}'),"
                        "('count-source','removed','10','old',1,0,'{}'),"
                        "('count-source','same','10','old',1,0,'{}')")
                    rows = [{"record_key": key, "amount": amount, "source_sheet": sheet,
                             "source_row": 1, "raw_json": {}}
                            for key, amount, sheet in (
                                ("content", "20", "old"), ("location", "10", "new"),
                                ("restored", "10", "old"), ("same", "10", "old"),
                                ("added", "10", "old"))]
                    body = SourceImportRequest(source_kind="source_rows", source_key="count-source",
                        base_revision=0, client_import_id=uuid.uuid4().hex,
                        import_mode="snapshot", rows=rows)
                    before = await _transaction_tuple_counts(cur)
                    observed = _RunSqlObserver(cur)
                    changes = await plan_source_import_changes(observed, body)
                    after = await _transaction_tuple_counts(cur)
                    assert changes.observation(input_rows=len(rows)) == {
                        "input_rows": 5, "source_changed_rows": 5, "added_rows": 1,
                        "restored_rows": 1, "removed_rows": 1, "content_changed_rows": 1,
                        "provenance_only_rows": 1,
                    }
                    assert changes.removed_keys == ["removed"]
                    # Cold rows require fingerprint lookup, changed-body read
                    # and complete-import deletion identities, separately.
                    assert observed.statement_count == 3
                    assert after["rows_read"] > before["rows_read"]
                    assert after["rows_written"] == before["rows_written"]
                    from dataclasses import replace

                    await cur.execute("select * from source_transactions where source_key='count-source' for update")
                    locked = [dict(row) for row in await cur.fetchall()]
                    locked.append({**locked[0], "source_key": "unrelated", "amount": "9999"})
                    reads = observed.statement_count
                    reused = await plan_source_import_changes(observed,
                        body.model_copy(update={"import_mode": "incremental"}), existing_rows=locked)
                    assert reused == replace(changes, removed_keys=[])
                    assert observed.statement_count == reads
                    await observed.execute("update source_transactions set amount='30' "
                        "where source_key='count-source' and record_key='content'")
                    written = await _transaction_tuple_counts(cur)
                    assert written["rows_written"] - after["rows_written"] == 1
                    assert observed.statement_count == 4
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize(("source_batch", "leaf_batches", "rejected"), [
    (None, [None, None], False), ("", ["", ""], False), ("new", ["new", "new"], False),
    ("new", ["new", "old"], True), (None, [""], True), ("", [None], True),
])
def test_automatic_source_batch_guard_preserves_null_identity_and_checks_every_leaf(source_batch, leaf_batches, rejected):
    from business_api.repository import MutationRejected
    from business_api.split_edit_inputs import require_current_automatic_source

    class Cursor:
        async def execute(self, sql, params):
            assert "from source_transactions" in sql and "coalesce(is_deleted,0)=0" in sql
            assert params == ("local", "speed_lark", "guard-record")

        async def fetchone(self):
            return {"source_batch_id": source_batch}

    rows = [{"org_id": "local", "source_key": "speed_lark", "record_key": "guard-record",
             "source_batch_id": batch} for batch in leaf_batches]
    if rejected:
        with pytest.raises(MutationRejected) as error:
            _run_async(require_current_automatic_source(Cursor(), rows, org_id="local"))
        assert error.value.status_code == 409 and error.value.code == "split_projection_pending"
    else:
        _run_async(require_current_automatic_source(Cursor(), rows, org_id="local"))


@pytest.mark.parametrize(("dormant", "interleaved"), [(False, False), (True, False), (False, True)],
                         ids=["first-edit", "dormant-input", "interleaved-independent-edit"])
def test_source_refresh_rejects_stale_automatic_edit_before_materializing_amount(postgres_dsn, dormant, interleaved):
    from business_api.models import MutationDryRunRequest
    from business_api.postgres_mutations import _materialize_automatic_projection_tree
    from business_api.repository import MutationRejected

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="source-edit-race", role="super_admin")
        impact = ImpactGraph()

        async def read(sql, params=()):
            async with repository._pool.connection() as conn:
                return [dict(row) for row in await (await conn.execute(sql, params)).fetchall()]

        async def import_rows(rows, revision):
            request = SourceImportRequest(source_kind="source_rows", source_key="speed_lark",
                base_revision=revision, client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=rows)
            return await repository.import_source(request, user=user, impact=impact.resolve("import", "source_rows"),
                operation_id=request.client_import_id, diagnostics_id="stale-auto-import")

        def command(row, value="01-01-0020"):
            return MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=row["row_id"],
                field_key="recognized_cost_code", expected_revision=row.get("revision", row["output_revision"]),
                revision_scope="row", client_mutation_id=uuid.uuid4().hex,
                payload={"row_id": row["row_id"], "project_id": "project-1",
                         "field_key": "recognized_cost_code", "new_value": value})

        async def edit(row):
            body = command(row)
            return await repository.commit_mutation(body, user=user, impact=impact.resolve("update", "split_row"),
                operation_id=body.client_mutation_id, diagnostics_id="stale-auto-edit")

        async def state():
            return {table: await read("select to_jsonb(value) as row from " + table +
                " value order by to_jsonb(value)::text") for table in (
                    "source_transactions", "split_rows", "business_revisions", "business_mutations",
                    "business_compute_jobs", "business_change_events", "business_audit_history")}

        async def rejects_without_writes(row):
            before = await state()
            rejected = None
            try:
                await edit(row)
            except MutationRejected as exc:
                rejected = exc
            materialized = await read("select split_amount,is_user_modified from split_rows where row_id=%s",
                                      (row["row_id"],))
            assert rejected is not None, {"unexpected_successful_edit": materialized,
                "source_amount": "200", "old_leaf_amount": "100"}
            assert rejected.status_code == 409 and rejected.code == "split_projection_pending"
            assert await state() == before

        try:
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                   "values('local','project-1','yes')")
                await conn.execute("update cloud_project_master set project_name='16970 Cypress Way' "
                                   "where project_id='project-1'")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                                   "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),"
                                   "('local','01-01-0010','Original',3),('local','01-01-0020','Changed',3)")
                # A real empty baseline keeps the output and revision counter aligned.
                async with conn.cursor() as cur:
                    baseline = await recalculate_contract_rollups(cur, {"job_id": "stale-auto-contracts"})
                    assert baseline.output_revision == 1 and baseline.row_count == 0
            rows = [{"record_key": f"speed_lark:request:stale-{key}", "request_no": f"20260909{index:04}",
                     "amount": "100", "flow_split_amount": "100", "payee": "Acme", "status": "Approved",
                     "flow_type": "Speed Lark", "desc_project": "16970 Cypress Way",
                     "desc_cost_code": "01-01-0010", "sw_project_addr": "16970 Cypress Way",
                     "sw_cost_code": "01-01-0010",
                     "raw_json": {"__lark_source_times": {"updated_at": "2026-09-09T01:00:00Z"}}}
                    for index, key in enumerate(("b", "c"), 1)]
            imported = await import_rows(rows, 0)
            completed = await repository.run_queued_compute_jobs(max_jobs=5)
            assert completed.attempted == completed.completed == 5
            leaves = await read("select * from business_flow_projection_leaf_rows where is_leaf order by record_key")
            assert len(leaves) == 2 and all(row["split_amount"] == 100 for row in leaves)
            target, unchanged = leaves
            if dormant:
                # Use the real materializer and genuine published input; do not
                # manufacture a split amount or a source/projection identity.
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        from business_api.financial_ledger_accounting import (
                            lock_accounting_mutation_scope,
                        )

                        body = command(target)
                        await lock_accounting_mutation_scope(cur, body, user)
                        await _materialize_automatic_projection_tree(cur, body, row_id=target["row_id"])
                assert (await read("select is_user_modified from split_rows where row_id=%s", (target["row_id"],))) == [
                    {"is_user_modified": 0}]
            await import_rows([{**rows[0], "amount": "200", "flow_split_amount": "200",
                "raw_json": {"__lark_source_times": {"updated_at": "2026-09-09T02:00:00Z"}}}, rows[1]], imported.revision)
            await rejects_without_writes(target)
            fingerprint = await repository.run_queued_compute_jobs(max_jobs=1)
            assert fingerprint.completed == 1 and fingerprint.items[0].job_type == "fingerprint_source_rows"
            await rejects_without_writes(target)
            # Another source record retains its own batch/OCC, even though the
            # same project's changed source is still waiting for its flow job.
            if interleaved:
                await edit(unchanged)
            completed = await repository.run_queued_compute_jobs(max_jobs=20)
            assert completed.failed == 0, [(item.job_type, item.detail) for item in completed.items if item.status == "failed"]
            fresh = (await read("select * from business_flow_projection_leaf_rows where row_id=%s", (target["row_id"],)))[0]
            assert fresh["split_amount"] == 200
            if dormant:
                fresh["revision"] = (await read("select revision from split_rows where row_id=%s", (target["row_id"],)))[0]["revision"]
            sources = await read("select * from source_transactions order by record_key")
            await edit(fresh)
            assert await read("select split_amount,is_user_modified,recognized_cost_code from split_rows where row_id=%s",
                              (target["row_id"],)) == [{"split_amount": 200, "is_user_modified": 1,
                                                       "recognized_cost_code": "01-01-0020"}]
            assert await read("select * from source_transactions order by record_key") == sources
            completed = await repository.run_queued_compute_jobs(max_jobs=10)
            assert completed.failed == 0 and completed.completed > 0
            def readers():
                from business_api.postgres_read_models import PostgresReadModelProvider
                from costflow.services.project_facts import (
                    project_facts_content_hash,
                    unpack_project_facts,
                )

                versions = []
                for _ in range(2):
                    provider = PostgresReadModelProvider(postgres_dsn)
                    try:
                        assert provider.source_projection_coverage()["complete"]
                        payload, digest, revision, _ = provider.project_runtime_snapshot(
                            project_id="project-1", view_key="project_facts", metadata_only=False)
                        assert project_facts_content_hash(payload) == digest
                        scope = unpack_project_facts(payload, expected_hash=digest,
                            expected_org_id="local", expected_project_id="project-1")
                        flow = next(row for row in scope["flows"] if row["row_id"] == target["row_id"])
                        assert flow["recognized_cost_code"] == "01-01-0020" and float(flow["split_amount"]) == 200
                        versions.append((digest, revision))
                    finally:
                        provider.close()
                assert versions[0] == versions[1]
            await asyncio.to_thread(readers)
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["077", "085"], indirect=True)
def test_fingerprint_batches_keep_hash_scope_replay_and_cancel_rollback(postgres_dsn):
    from business_api.authority_jobs import _hash, fingerprint_source_rows
    from business_api.job_control import (
        ComputeJobCancelled,
        bind_job_runtime_control,
        reset_job_runtime_control,
    )

    class CountCursor:
        def __init__(self, cursor):
            self.cursor, self.writes, self.source_rows = cursor, [], []
            self.reading_source = False

        async def execute(self, sql, params=()):
            self.reading_source = "select source_key,record_key,flow_type" in sql
            if "insert into business_source_fingerprint_rows(" in sql:
                self.writes.append(len(params[2]) if isinstance(params[2], list) else 1)
            return await self.cursor.execute(sql, params)

        async def fetchall(self):
            rows = await self.cursor.fetchall()
            if self.reading_source:
                self.source_rows = rows
            return rows

        def __getattr__(self, key):
            return getattr(self.cursor, key)

    class Progress:
        def __init__(self, *, cancel_at=None):
            self.boundaries, self.cancel_at = [], cancel_at

        async def checkpoint(self, job, *, stage, current, total):
            self.boundaries.append((current, total))
            return self.cancel_at is not None and current >= self.cancel_at

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        async def stored():
            async with repository._pool.connection() as conn:
                return await (await conn.execute("select * from business_source_fingerprint_rows "
                                                  "order by org_id,source_key,record_key")).fetchall()
        try:
            async with repository._pool.connection() as conn:
                await conn.execute("insert into source_transactions(source_key,record_key,amount,raw_json) "
                                   "select 'batch-source','row-'||lpad(n::text,3,'0'),n::text,"
                                   "jsonb_build_object('description','金额','row',n) from generate_series(1,251) n")
                await conn.execute("insert into business_source_fingerprint_rows "
                                   "(org_id,source_key,record_key,row_fingerprint,output_revision) values "
                                   "('other-org','batch-source','row-001','foreign',8),"
                                   "('local','unrelated-source','keep','unrelated',9)")
            job = {"job_id": "batch-first", "source_key": "batch-source"}
            progress = Progress()
            token = bind_job_runtime_control(progress)
            try:
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        counted = CountCursor(cur)
                        result = await fingerprint_source_rows(counted, job)
                        expected_hashes = {row["record_key"]: _hash({key: value for key, value in row.items()
                            if key != "_fingerprint_input_version"}) for row in counted.source_rows}
            finally:
                reset_job_runtime_control(token)
            assert result.row_count == 251 and result.output_revision == 1
            assert progress.boundaries == [(0, 1), (100, 251), (200, 251), (251, 251)]
            first = await stored()
            local = {row["record_key"]: row for row in first if row["org_id"] == "local"
                     and row["source_key"] == "batch-source"}
            assert {key: row["row_fingerprint"] for key, row in local.items()} == expected_hashes
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    replay_cursor = CountCursor(cur)
                    assert await fingerprint_source_rows(replay_cursor, job) == result
                    assert replay_cursor.writes == []
                await conn.execute("update source_transactions set amount='changed' "
                                   "where source_key='batch-source' and record_key='row-001'")
                await conn.execute("update source_transactions set is_deleted=1 "
                                   "where source_key='batch-source' and record_key='row-003'")
                async with conn.cursor() as cur:
                    scoped = await fingerprint_source_rows(cur, {"job_id": "batch-partial", "source_key": "batch-source",
                        "request_scope": {"source_records": [
                            {"source_key": "batch-source", "record_key": key} for key in ("row-001", "row-003")]}})
            assert scoped.row_count == 1 and scoped.output_revision == 2
            second = await stored()
            remaining = {(row["org_id"], row["source_key"], row["record_key"]): row for row in second}
            assert ("local", "batch-source", "row-003") not in remaining
            for row in first:
                key = (row["org_id"], row["source_key"], row["record_key"])
                if key not in {("local", "batch-source", "row-001"), ("local", "batch-source", "row-003")}:
                    assert remaining[key] == row
            cancelled = Progress(cancel_at=100)
            token = bind_job_runtime_control(cancelled)
            try:
                with pytest.raises(ComputeJobCancelled):
                    async with repository._pool.connection() as conn:
                        async with conn.cursor() as cur:
                            await fingerprint_source_rows(cur, {"job_id": "batch-cancel", "source_key": "batch-source"})
            finally:
                reset_job_runtime_control(token)
            assert cancelled.boundaries == [(0, 1), (100, 250)]
            assert await stored() == second
            async with repository._pool.connection() as conn:
                assert (await (await conn.execute("select count(*) as n from business_source_fingerprint_outputs "
                                                  "where job_id='batch-cancel'")).fetchone())["n"] == 0
            assert counted.writes == [100, 100, 51], "Fingerprint writes must follow the existing 100-row checkpoints"
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("source_key", ["speed_lark", "payment_lark"])
@pytest.mark.parametrize("delta", [False, True])
def test_unchanged_refresh_is_metadata_only_and_changed_snapshot_is_scoped(postgres_dsn, source_key, delta):
    _run_async(_refresh(postgres_dsn, source_key, delta=delta))


@pytest.mark.parametrize("record,field,value", [
    ("r0", "recognized_cost_code", "01-01-0020"), ("r1", "split_amount", "55"),
    ("r0", "recognized_project_name", "Project Two"),
    ("r0", "recognized_vendor_name", "Replacement Supplier"),
    ("r0", "source_amount", "120"),
    ("r0", "source_sheet", "Moved sheet"),
    ("r0", "source_payee", " Acme "),
    ("r0", "source_new", "120"),
    ("r0", "source_delete", ""),
    ("r0", "source_move", "Project Two"),
])
def test_single_leaf_edit_produces_and_publishes_only_its_financial_project(
    postgres_dsn, monkeypatch, record, field, value,
):
    from business_api.models import MutationDryRunRequest

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="exact-editor", role="super_admin")
        impact = ImpactGraph()
        moved = field in {"recognized_project_name", "source_move"}
        source_edit = field.startswith("source_")
        source_no_financial = field in {"source_sheet", "source_payee"}
        expected_projects = [] if source_no_financial else ["A", "B"] if moved else ["A"]
        untouched = ["A", "B", "C"] if source_no_financial else ["C"] if moved else ["B", "C"]

        async def read(sql, params=()):
            async with repository._pool.connection() as conn:
                return [dict(row) for row in await (await conn.execute(sql, params)).fetchall()]

        try:
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) values "
                    "('local','A','Project One'),('local','B','Project Two'),('local','C','Project Three')")
                await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                   "values('local','A','yes'),('local','B','yes'),('local','C','yes')")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                    "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),"
                    "('local','01-01-0010','Original',3),('local','01-01-0020','Changed',3)")
                await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                                   "values('local','replacement-vendor','Replacement Supplier')")
                # A real empty baseline keeps the output and revision counter aligned.
                async with conn.cursor() as cur:
                    baseline = await recalculate_contract_rollups(cur, {"job_id": "exact-contracts"})
                    assert baseline.output_revision == 1 and baseline.row_count == 0
            rows = [{"record_key": f"exact:{key}", "request_no": f"20260913{index:04}",
                     "amount": "100", "flow_split_amount": amounts, "payee": "Acme", "status": "Approved",
                     "flow_type": "Speed Lark", "desc_project": projects,
                     "sw_project_addr": projects, "sw_cost_code": "01-01-0010",
                     "raw_json": {"__lark_source_times": {"updated_at": "2026-09-13T01:00:00Z"}}}
                    for index, (key, projects, amounts) in enumerate((
                        ("r0", "Project One", "100"),
                        ("r1", "Project One | Project Two", "60 | 40"),
                        ("r2", "Project Two | Project Three", "60 | 40")), 1)]
            request = SourceImportRequest(source_kind="source_rows", source_key="speed_lark",
                base_revision=0, client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=rows)
            imported = await repository.import_source(request, user=user, impact=impact.resolve("import", "source_rows"),
                operation_id=request.client_import_id, diagnostics_id="exact-import")
            initial = await repository.run_queued_compute_jobs(max_jobs=5)
            assert initial.completed == 5, initial.model_dump()
            before = await read("select project_id,values,input_proof,input_hash from business_project_financial_snapshot_read "
                                "where project_id=any(%s::text[]) and output_revision=(select max(output_revision) from business_project_rollup_outputs) order by project_id", (untouched,))
            target = (await read("select * from business_flow_projection_leaf_rows "
                                "where record_key=%s and recognized_project_id='A' and is_leaf", (f"exact:{record}",)))[0]
            source_before = await read("select * from source_transactions order by record_key")
            supplier_before = await read("select *,xmin::text as physical_revision "
                "from business_supplier_rollup_rows where project_id=any(%s::text[]) "
                "order by project_id,group_key", (untouched,))
            operation_id = uuid.uuid4().hex
            if source_edit:
                global_before = await read("select revision from business_dependency_revisions where scope_key='global'")
                change = ({"amount": value, "flow_split_amount": value} if field == "source_amount"
                          else {"source_sheet" if field == "source_sheet" else "payee": value})
                changed_rows = [{**rows[0], **change}, *rows[1:]]
                if field == "source_new":
                    changed_rows = [*rows, {**rows[0], "record_key": "exact:new",
                        "request_no": "202609139999", "amount": value, "flow_split_amount": value}]
                elif field == "source_delete":
                    changed_rows = rows[1:]
                elif field == "source_move":
                    changed_rows = [{**rows[0], "desc_project": value, "sw_project_addr": value}, *rows[1:]]
                if field not in {"source_new", "source_delete"}:
                    changed_rows[0] = {**changed_rows[0],
                        "raw_json": {"__lark_source_times": {"updated_at": "2026-09-13T02:00:00Z"}}}
                changed_request = SourceImportRequest(source_kind="source_rows", source_key="speed_lark",
                    base_revision=imported.revision, client_import_id=operation_id, import_mode="snapshot", rows=changed_rows)
                response = await repository.import_source(changed_request, user=user, impact=impact.resolve("import", "source_rows"),
                    operation_id=operation_id, diagnostics_id="exact-source-update")
            else:
                body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=target["row_id"],
                    field_key=field, expected_revision=target["output_revision"], revision_scope="row",
                    client_mutation_id=operation_id, payload={"row_id": target["row_id"],
                        "field_key": field, "new_value": value})
                response = await repository.commit_mutation(body, user=user, impact=impact.resolve("update", "split_row"),
                    operation_id=operation_id, diagnostics_id="exact-edit")
            assert response.queued_jobs
            assert all(job.project_ids == ([] if source_edit else expected_projects) and job.request_scope["scope_version"] == 2
                       for job in response.queued_jobs)
            if source_edit:
                def pending_state():
                    from business_api.deferred_project_publication import (
                        read_project_input_statuses,
                    )
                    from business_api.postgres_read_models import PostgresReadModelProvider

                    provider = PostgresReadModelProvider(postgres_dsn)
                    try:
                        return read_project_input_statuses(provider._fetchall,
                            org_id="local", project_ids=("A",))["A"]["state"]
                    finally:
                        provider.close()
                assert await asyncio.to_thread(pending_state) == "pending"
            completed = await repository.run_queued_compute_jobs(max_jobs=10)
            assert completed.failed == 0 and completed.completed > 0, completed.model_dump()
            assert await read("select project_id,values,input_proof,input_hash from business_project_financial_snapshot_read "
                              "where project_id=any(%s::text[]) and output_revision=(select max(output_revision) from business_project_rollup_outputs) order by project_id", (untouched,)) == before
            persisted = await read("select project_ids from business_compute_jobs where operation_id=%s "
                                   "and job_type in ('recalculate_supplier_rollups','recalculate_project_rollups')", (operation_id,))
            assert persisted and all(row["project_ids"] == expected_projects for row in persisted)
            assert await read("select *,xmin::text as physical_revision "
                "from business_supplier_rollup_rows where project_id=any(%s::text[]) "
                "order by project_id,group_key", (untouched,)) == supplier_before
            if field == "recognized_cost_code":
                from business_api.vendor_supplier_jobs import _validate_supplier_row_versions

                # Retained rows are valid only with their original publication
                # binding; mixed versions must not mean accepting arbitrary data.
                async with repository._pool.connection() as conn:
                    head = await (await conn.execute("select output_revision,vendor_resolution_revision "
                        "from business_supplier_rollup_outputs order by output_revision desc limit 1")).fetchone()
                    for corruption in ("future", "wrong-project"):
                        with pytest.raises(RuntimeError, match="unbound row versions"):
                            async with conn.transaction():
                                if corruption == "future":
                                    await conn.execute("update business_supplier_rollup_rows "
                                        "set output_revision=%s where project_id='C'", (head["output_revision"] + 1,))
                                else:
                                    await conn.execute("update business_supplier_rollup_outputs "
                                        "set project_ids='[\"A\"]'::jsonb where output_revision in "
                                        "(select output_revision from business_supplier_rollup_rows where project_id='C')")
                                async with conn.cursor() as cur:
                                    await _validate_supplier_row_versions(cur, **head)
            if source_edit:
                assert await read("select revision from business_dependency_revisions where scope_key='global'") == global_before
            else:
                assert await read("select * from source_transactions order by record_key") == source_before
            updated_rows = await read("select recognized_project_name,recognized_cost_code,split_amount from business_flow_projection_leaf_rows "
                                     "where row_id=%s", (target["row_id"],))
            if field == "source_delete":
                assert updated_rows == []
                assert await read("select row_id from business_flow_leaf_financial_fingerprints "
                                  "where row_id=%s", (target["row_id"],)) == []
            if field == "source_new":
                new_leaf = await read("select recognized_project_id,split_amount from business_flow_projection_leaf_rows "
                                     "where record_key='exact:new' and is_leaf")
                assert len(new_leaf) == 1 and new_leaf[0]["recognized_project_id"] == "A"
                assert new_leaf[0]["split_amount"] == 120
            updated = updated_rows[0] if updated_rows else {}
            if field == "source_move":
                assert updated["recognized_project_name"] == value
            if field == "recognized_vendor_name":
                supplier_rows = await read("select vendor_id,split_amount from business_supplier_rollup_rows "
                    "where project_id='A' and vendor_id='replacement-vendor'")
                assert len(supplier_rows) == 1 and supplier_rows[0]["split_amount"] == 100
            elif field in {"split_amount", "source_amount"}:
                from decimal import Decimal

                assert Decimal(str(updated["split_amount"])) == Decimal(value)
            elif not source_edit:
                assert updated[field] == value
            def read_other_projects():
                from business_api.deferred_project_publication import read_project_input_statuses
                from business_api.postgres_read_models import PostgresReadModelProvider

                provider = PostgresReadModelProvider(postgres_dsn)
                try:
                    states = read_project_input_statuses(provider._fetchall, org_id="local", project_ids=("B", "C"))
                    current = {row["scope_key"]: row["revision"] for row in provider._fetchall(
                        "select scope_key,revision from business_dependency_revisions where org_id=%s", ("local",))}
                    differences = {project: {key: (value, current.get(key, 0))
                        for key, value in state["input_proof"]["inputs"]["versions"].items()
                        if value != current.get(key, 0)} for project, state in states.items()}
                    assert {key: state["state"] for key, state in states.items()} == {"B": "ready", "C": "ready"}, differences
                    return {project: provider.financial_summary(project_ids=(project,), scope_key=project)
                            for project in ("B", "C")}
                finally:
                    provider.close()
            summaries = await asyncio.to_thread(read_other_projects)
            assert summaries["B"]["metrics"]["dynamic_cost"] == (200 if moved else 100)
            assert summaries["C"]["metrics"]["dynamic_cost"] == 40
        finally:
            await repository._pool.close()

    _run_async(scenario())


def _complete_source_flow(dsn, user, scope_key, *, event_after=None, event_count=1, row_hash_schema="flow_row_buckets.v1",
                          reopen_base=None):
    import selectors

    from business_api.change_events import PostgresChangeEventStore
    from business_api.postgres_read_models import PostgresReadModelProvider
    from costflow.services.flow_bundle import read_flow_bundle
    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
    from tests.test_business_api_runtime_events import _client, _headers

    class Auth:
        async def user_from_bearer(self, token):
            return user

    reader_repository = PostgresBusinessRepository(dsn)
    provider = PostgresReadModelProvider(dsn)
    events = PostgresChangeEventStore(dsn, connection_pool=reader_repository._pool)
    headers = {**_headers(), "X-CostFlow-Flow-Bundle": "flow_bundle.v1",
        "X-CostFlow-Flow-Root": "flow_bucket_root.v1", "X-CostFlow-Flow-Row-Hash": row_hash_schema,
        "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION}
    try:
        with _client(events, repository=reader_repository, provider=provider, auth_backend=Auth(),
                backend_options={"loop_factory": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}) as client:
            if reopen_base is not None:
                from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter, SessionReady

                paths = []
                client.event_hooks["request"].append(lambda request: paths.append(request.url.path))
                active = SessionReady(user.user_id, headers["X-CostFlow-Actor-Session-Id"], True)
                adapter = HttpxCloudRuntimeAdapter(base_url=str(client.base_url), client=client,
                    token_provider=lambda: headers["Authorization"].removeprefix("Bearer "),
                    session_id_provider=lambda: active.session_id, session_registrar=lambda: active,
                    flow_bundle_enabled=True, flow_root_enabled=True, flow_bucket_rows_enabled=True)
                envelope = adapter.fetch_changed_snapshot(reopen_base.manifest.scope, reopen_base)
                return envelope, paths
            if event_after is not None:
                from unittest.mock import patch

                import business_api.app as api
                from costflow.services.cloud_runtime import CloudScope, _iter_sse_events

                actual_stream = api.sse_event_stream

                async def one_frame(*args, **kwargs):
                    stream = actual_stream(*args, **kwargs)
                    try:
                        for _ in range(event_count):
                            yield await anext(stream)
                    finally:
                        await stream.aclose()

                with patch.object(provider, "complete_flow_projection_at_event",
                        side_effect=AssertionError("source event attempted complete FLOW reconstruction")), \
                        patch.object(api, "sse_event_stream", one_frame):
                    response = client.get("/events", params={"scope_key": scope_key, "view_key": "flow",
                        "last_event_id": event_after}, headers=headers)
                assert response.status_code == 200
                scope = CloudScope(user.user_id, "local", scope_key, "flow")
                return tuple(_iter_sse_events(response.iter_lines(), scope=scope, stop_event=None))
            with client.stream("GET", "/runtime/snapshots", params={"scope_key": scope_key, "view_key": "flow",
                    "complete_flow": "true"}, headers=headers) as response:
                assert response.status_code == 200, response.read()
                bundle = read_flow_bundle(response.iter_raw())
            preferences = client.get("/runtime/flow/preferences", params={"scope_key": scope_key}, headers=headers)
            assert preferences.status_code == 200
            bundle["payload"]["preferences"] = preferences.json()["preferences"]
            return bundle
    finally:
        provider.close()


async def _assert_source_dependency_steps(cur, *, operation_id, preparation, preparation_hash):
    from business_api.source_flow_preparation import (
        matching_source_dependency_scopes,
        matching_source_manifest_scopes,
        matching_source_projection_scopes,
    )

    assert set(await matching_source_dependency_scopes(cur, preparation=preparation)) == {
        binding["scope_hash"] for binding in preparation["scopes"]}
    expected_scopes = tuple(binding["scope_hash"] for binding in preparation["scopes"])
    assert await matching_source_manifest_scopes(cur, preparation=preparation) == expected_scopes
    assert await matching_source_projection_scopes(cur, preparation=preparation) == expected_scopes
    for key in ("flow", "vendor_resolution", "supplier_rollup", "project_rollup", "unrelated_projection"):
        await cur.execute("savepoint foreign_projection")
        await cur.execute("insert into business_projection_revisions(projection_key,revision) values(%s,1) "
            "on conflict(projection_key) do update set revision=business_projection_revisions.revision+1", (key,))
        assert await matching_source_projection_scopes(cur, preparation=preparation) == ()
        await cur.execute("rollback to savepoint foreign_projection")
        await cur.execute("release savepoint foreign_projection")
    assert await matching_source_projection_scopes(cur, preparation=preparation) == expected_scopes
    source = preparation["source_records"][0][0]
    for assignment in ("revision=revision+1", "source_batch_id='another-batch'",
                       "content_hash=repeat('0',64)", "row_count=row_count+1", "hash_schema='other-schema'"):
        await cur.execute("savepoint source_manifest_fault")
        await cur.execute("update business_source_snapshot_manifests set " + assignment + " where source_key=%s", (source,))
        assert cur.rowcount == 1
        assert await matching_source_manifest_scopes(cur, preparation=preparation) == ()
        await cur.execute("rollback to savepoint source_manifest_fault")
        await cur.execute("release savepoint source_manifest_fault")
    await cur.execute("savepoint unrelated_source_manifest")
    await cur.execute("insert into business_source_snapshot_manifests(source_key,revision,content_hash,row_count,source_batch_id) "
        "values('unrelated-source-transition',1,repeat('1',64),1,'foreign-batch')")
    assert await matching_source_manifest_scopes(cur, preparation=preparation) == ()
    await cur.execute("rollback to savepoint unrelated_source_manifest")
    await cur.execute("release savepoint unrelated_source_manifest")
    assert await matching_source_manifest_scopes(cur, preparation=preparation) == expected_scopes
    await cur.execute("select job_type,output_detail from business_compute_jobs where operation_id=%s "
        "order by finished_at,job_id", (operation_id,))
    jobs = await cur.fetchall()
    assert len(jobs) == 5
    expected = {row["scope_key"]: row["revision"] for row in preparation["scopes"][0]["inputs"]["dependencies"]}
    identity = preparation["scopes"][0]["identity"]
    projects = identity["project_ids"] or [identity["scope_key"]]
    assert projects and "__org__" not in projects
    allowed_writes = {f"project:{project}" for project in projects}
    for project in projects:
        for prefix in ("project:", "comparison:"):
            expected.setdefault(prefix + project, 0)
    transitions = {}
    for job in jobs:
        step = job["output_detail"]["source_flow_dependency_step"]
        assert step["schema"] == "source_flow_dependency_step.v1"
        assert step["preparation_hash"] == preparation_hash
        for key, before, after in step["writes"]:
            assert key == "global" or key.startswith(("project:", "comparison:"))
            if key.startswith("project:"):
                assert key in allowed_writes, "source task claimed a foreign financial version write"
            assert after == before + 1
            if key in expected:
                transitions.setdefault(key, []).append((before, after))
    for key, intervals in transitions.items():
        for before, after in sorted(intervals):
            assert expected[key] == before
            expected[key] = after
    await cur.execute("select scope_key,revision from business_dependency_revisions where org_id='local' "
        "and scope_key=any(%s::text[])", (list(expected),))
    actual = {row["scope_key"]: row["revision"] for row in await cur.fetchall()}
    assert {key: actual.get(key, 0) for key in expected} == expected


async def _reject_broken_source_dependency_steps(cur, preparation):
    from business_api.read_models import ReadModelUnavailable
    from business_api.source_flow_preparation import (
        matching_source_dependency_scopes,
        matching_source_manifest_scopes,
        matching_source_projection_scopes,
    )

    operation = preparation["operation_id"]
    expected = tuple(binding["scope_hash"] for binding in preparation["scopes"])
    for stage in ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution",
                  "recalculate_supplier_rollups", "recalculate_project_rollups"):
        await cur.execute("savepoint missing_typed_output")
        await cur.execute("update business_compute_jobs set output_revision=output_revision+100000 "
            "where operation_id=%s and job_type=%s", (operation, stage))
        assert cur.rowcount == 1
        assert await matching_source_projection_scopes(cur, preparation=preparation) == ()
        await cur.execute("rollback to savepoint missing_typed_output")
        await cur.execute("release savepoint missing_typed_output")
    assert await matching_source_projection_scopes(cur, preparation=preparation) == expected
    for assignment in ("operation='missing-import'", "content_hash=repeat('0',64)",
                       "authoritative_result=jsonb_set(authoritative_result,'{row_count}','999999'::jsonb)"):
        await cur.execute("savepoint import_event_fault")
        await cur.execute("update business_change_events set " + assignment +
            " where operation_id=%s and operation='import'", (operation,))
        assert cur.rowcount == 1
        with pytest.raises(ReadModelUnavailable, match="source FLOW import event"):
            await matching_source_manifest_scopes(cur, preparation=preparation)
        await cur.execute("rollback to savepoint import_event_fault")
        await cur.execute("release savepoint import_event_fault")
    assert await matching_source_manifest_scopes(cur, preparation=preparation) == expected
    patches = (
        ("missing", "output_detail=output_detail-'source_flow_dependency_step'", False),
        ("gap", "output_detail=jsonb_set(output_detail,'{source_flow_dependency_step,writes}','[]'::jsonb)", False),
        ("wrong-body", "output_detail=jsonb_set(output_detail,'{source_flow_dependency_step,preparation_hash}',to_jsonb(repeat('0',64)))", True),
        ("wrong-batch", "source_batch_id='different-source-batch'", True),
        ("unfinished", "status='failed'", False),
        ("missing-output", "output_revision=null", False),
    )
    for _name, assignment, invalid in patches:
        await cur.execute("savepoint source_step_fault")
        await cur.execute("update business_compute_jobs set " + assignment + " where operation_id=%s "
            "and job_type='recalculate_supplier_rollups'", (operation,))
        assert cur.rowcount == 1
        if invalid:
            with pytest.raises(ReadModelUnavailable, match="source FLOW dependency"):
                await matching_source_dependency_scopes(cur, preparation=preparation)
        else:
            assert await matching_source_dependency_scopes(cur, preparation=preparation) == ()
        await cur.execute("rollback to savepoint source_step_fault")
        await cur.execute("release savepoint source_step_fault")
    await cur.execute("savepoint duplicate_step")
    await cur.execute("update business_compute_jobs target set output_detail=jsonb_set(target.output_detail,"
        "'{source_flow_dependency_step}',original.output_detail->'source_flow_dependency_step') "
        "from business_compute_jobs original where original.operation_id=%s and target.operation_id=original.operation_id "
        "and original.job_type='recalculate_supplier_rollups' and target.job_type='fingerprint_source_rows'", (operation,))
    assert cur.rowcount == 1
    assert await matching_source_dependency_scopes(cur, preparation=preparation) == ()
    await cur.execute("rollback to savepoint duplicate_step")
    await cur.execute("release savepoint duplicate_step")
    project = preparation["scopes"][0]["identity"]["scope_key"]
    assert project != "__org__"
    for key, matches in (("project:" + project, ()), ("global", ()), ("project:unrelated-dependency-project", expected)):
        await cur.execute("savepoint external_step")
        await cur.execute("insert into business_dependency_revisions(org_id,scope_key,revision) values('local',%s,1) "
            "on conflict(org_id,scope_key) do update set revision=business_dependency_revisions.revision+1", (key,))
        assert await matching_source_dependency_scopes(cur, preparation=preparation) == matches
        await cur.execute("rollback to savepoint external_step")
        await cur.execute("release savepoint external_step")
    assert await matching_source_dependency_scopes(cur, preparation=preparation) == expected


def test_source_rollup_replacement_preserves_peers_and_removes_empty_projects():
    from business_api.read_models import ReadModelUnavailable
    from business_api.source_flow_publication import _replace_source_flow_rollups

    def row(project, amount, count, revision):
        return dict(recognized_project_id=project, split_amount=amount,
                    row_count=count, output_revision=revision)

    peer = row("C", 301.25, 3, 4)
    previous = [row("", 50, 1, 2), row("A", 100, 1, 2), peer]
    # Last A leaf moves to B; the unassigned bucket is emptied. A peer retains
    # its exact authoritative amount, count, revision and object.
    updated = row("B", 150, 2, 5)
    result = _replace_source_flow_rollups(previous, [updated], ["", "A", "B"])
    assert result == [updated, peer] and result[1] is peer
    assert _replace_source_flow_rollups(previous, [], []) == previous
    with pytest.raises(ReadModelUnavailable):
        _replace_source_flow_rollups(previous, [peer], ["A"])
    with pytest.raises(ReadModelUnavailable):
        _replace_source_flow_rollups(previous, [updated, updated], ["B"])
    with pytest.raises(ReadModelUnavailable):
        _replace_source_flow_rollups([peer, peer], [], [])


@pytest.mark.parametrize("before,after,expected", [
    ({}, {"recognized_project_id": ""}, None),
    ({"recognized_project_id": ""}, {"recognized_project_id": ""}, None),
    ({"recognized_project_id": "", "split_project_name": "", "recognized_project_state": ""},
     {"recognized_project_id": "", "split_project_name": "New address", "recognized_project_state": ""},
     ["raw:New address", "raw:__costflow_bucket__:project:empty"]),
    ({"recognized_project_id": "A"}, {"recognized_project_id": "B"}, ["A", "B"]),
    ({"recognized_project_id": "A"}, {"recognized_project_id": "A"}, ["A"]),
])
def test_source_rollup_selection_distinguishes_missing_identity_and_unchanged_siblings(
    monkeypatch, before, after, expected,
):
    import hashlib

    from business_api import source_flow_preparation as preparation

    old = {"row_key": "leaf", "values": before}
    ref = hashlib.sha256(preparation._encode(old)).hexdigest()
    saved = {"org_id": "local", "source_records": [["source", "record"]], "images": {ref: old},
        "scopes": [{"scope_hash": "scope", "identity": {"scope_key": "__org__", "project_ids": []}, "rows": [ref]}]}

    async def images(*_args):
        return [{"row_key": "leaf", "values": after}]

    monkeypatch.setattr(preparation, "_source_images", images)
    monkeypatch.setattr(preparation, "_source_image_totals", lambda rows: {"count": sum(1 for _ in rows)})
    changes = _run_async(preparation.read_source_flow_row_changes(None, preparation=saved))["scope"]
    assert changes["rollup_project_ids"] == expected
    if before == after:
        assert not changes["upserts"] and not changes["deletes"]


def test_scoped_flow_rollup_query_matches_full_after_project_move_and_source_delete(postgres_dsn):
    import psycopg
    from psycopg.rows import dict_row

    from business_api.postgres_read_models import PostgresReadModelProvider, _flow_rollup
    from business_api.source_flow_publication import _replace_source_flow_rollups

    source = "rollup-" + uuid.uuid4().hex
    with psycopg.connect(postgres_dsn, row_factory=dict_row) as conn, conn.cursor() as cur:
        for index, project in enumerate(("", "A", "C"), 1):
            cur.execute("insert into source_transactions(org_id,source_key,record_key) values('local',%s,%s)",
                        (source, str(index)))
            cur.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,"
                "row_id,level,sort_order,is_leaf,recognized_project_id,split_amount,output_revision) "
                "values('local',%s,%s,%s,%s,2,%s,true,%s,%s,4)",
                (source, str(index), index, "rollup:" + str(index), index, project, str(index * 10) + ".25"))

        def fetch(sql, params):
            cur.execute(sql, params)
            return cur.fetchall()

        provider = PostgresReadModelProvider("", query_runner=fetch)
        before = [_flow_rollup(row) for row in provider._flow_rollup_rows(None)]
        peer = next(row for row in before if row["recognized_project_id"] == "C")
        cur.execute("update source_transactions set is_deleted=1 where source_key=%s and record_key='1'", (source,))
        cur.execute("update business_flow_projection_leaf_rows set recognized_project_id='B',output_revision=9 "
                    "where source_key=%s and record_key='2'", (source,))
        empty_group = next(row for row in before if row["recognized_project_id"].startswith("raw:"))
        assert empty_group["split_amount"] == 10.25 and empty_group["row_count"] == 1
        affected = (empty_group["recognized_project_id"], "A", "B")
        partial = [_flow_rollup(row) for row in provider._flow_rollup_rows(affected)]
        merged = _replace_source_flow_rollups(before, partial, affected)
        full = [_flow_rollup(row) for row in provider._flow_rollup_rows(None)]
        assert {row["recognized_project_id"]: row for row in merged} == {
            row["recognized_project_id"]: row for row in full}
        assert next(row for row in merged if row["recognized_project_id"] == "C") is peer
        assert {row["recognized_project_id"] for row in merged} == {"B", "C"}


def test_source_image_totals_preserve_split_siblings_and_source_identity():
    from business_api.source_flow_preparation import _source_image_totals

    def image(source, record, split, raw=10000):
        return {"values": {"source_key": source, "record_key": record, "is_leaf": True,
            "flow_amount": raw, "split_amount": split}}

    before = [image("speed_lark", "shared", 4000), image("speed_lark", "shared", 6000)]
    after = [image("speed_lark", "shared", 3500), before[1]]
    assert _source_image_totals(before) == {"row_count": 2, "flow_count": 1,
        "values": {"flow_amount": 10000.0, "split_amount": 10000.0}}
    assert _source_image_totals(after) == {"row_count": 2, "flow_count": 1,
        "values": {"flow_amount": 10000.0, "split_amount": 9500.0}}
    assert _source_image_totals([*after, image("payment_lark", "shared", -5, -5)])["values"] == {
        "flow_amount": 9995.0, "split_amount": 9495.0}
    assert _source_image_totals([]) == {"row_count": 0, "flow_count": 0,
        "values": {"flow_amount": 0.0, "split_amount": 0.0}}


def test_source_dependency_intervals_respect_scope_and_not_finish_order():
    from business_api.source_flow_preparation import _dependency_chain_matches

    before = [{"scope_key": "global", "revision": 1}, {"scope_key": "project:A", "revision": 2},
              {"scope_key": "project:B", "revision": 7}]
    current = [{"scope_key": "global", "revision": 1}, {"scope_key": "project:A", "revision": 4},
               {"scope_key": "project:B", "revision": 8}]
    steps = [{"writes": [["project:A", 3, 4]]}, {"writes": [["project:A", 2, 3]]}]
    project = {"identity": {"scope_key": "A", "project_ids": []}, "inputs": {"dependencies": before}}
    selected = {**project, "identity": {"scope_key": "__org__", "project_ids": ["A"]}}
    organization = {**project, "identity": {"scope_key": "__org__", "project_ids": []}}
    assert _dependency_chain_matches(project, steps, current)
    assert _dependency_chain_matches(selected, steps, current)
    assert not _dependency_chain_matches(organization, steps, current)
    assert not _dependency_chain_matches(project, steps[:1], current)
    assert not _dependency_chain_matches(project, [*steps, steps[1]], current)
    complete_steps = [*steps, {"writes": [["project:B", 7, 8], ["project:C", 0, 1]]}]
    assert _dependency_chain_matches(organization, complete_steps,
        [*current, {"scope_key": "project:C", "revision": 1}])


async def _refresh(dsn, source_key, *, delta=False, expect_resolved_counts=False, prepare_flow=False, automatic=""):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin")
    rows = [{"record_key": f"{source_key}:request:{key}", "request_no": f"20260906{index:02}",
             "amount": str(10 * index), "flow_split_amount": str(10 * index), "payee": "Acme", "status": "Approved",
             "flow_type": "Speed Lark" if source_key == "speed_lark" else "Payment - Project Expense (Hard Cost)",
             "desc_project": "16970 Cypress Way", "desc_cost_code": "01-01-0010",
             "sw_project_addr": "16970 Cypress Way", "sw_cost_code": "01-01-0010",
             "source_artifact_path": "first.xlsx", "imported_at": 1, "updated_at": 1,
             "raw_json": {"__lark_source_times": {"updated_at": "2026-09-06T01:00:00Z"}}}
            for index, key in enumerate(("a", "b", "c"), 1)]
    async def commit(rows, revision, *, mode="snapshot", request=None):
        body = request or SourceImportRequest(source_kind="source_rows", source_key=source_key,
            base_revision=revision, client_import_id=uuid.uuid4().hex, import_mode=mode, rows=rows)
        if delta and request is None:
            from business_api.models import (
                SourceDeltaCommitRequest,
                SourceInventoryItem,
                SourceInventoryRequest,
            )
            from business_api.source_import_changes import source_content_hash

            inventory = SourceInventoryRequest(source_key=source_key, base_revision=revision, import_mode=mode,
                items=[SourceInventoryItem(record_key=row["record_key"], content_hash=source_content_hash(row, source_key))
                       for row in body.rows])
            checked = await repository.compare_source_inventory(inventory, user=user)
            needed = set(checked.upload_record_keys)
            body = SourceDeltaCommitRequest(**{**body.model_dump(), "rows": [row for row in body.rows if row["record_key"] in needed]},
                inventory=inventory, inventory_hash=checked.inventory_hash, removed_record_keys=checked.removed_record_keys)
            if revision == 0:
                for invalid in ({"inventory_hash": "0" * 64}, {"rows": body.rows[:-1]},
                                {"rows": [{**body.rows[0], "amount": "999"}, *body.rows[1:]]},
                                {"removed_record_keys": ["forged-deletion"]}):
                    with pytest.raises(ValueError, match="source delta"):
                        await repository.commit_source_delta(body.model_copy(update=invalid), user=user,
                            impact=ImpactGraph().resolve("import", "source_rows"),
                            operation_id=body.client_import_id, diagnostics_id="invalid-delta")
                assert await read("select record_key from source_transactions") == []
                assert await read("select audit_id from business_mutations") == []
        result = await repository.import_source(body, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
            operation_id=body.client_import_id, diagnostics_id="refresh-test")
        return result, body
    async def read(sql, params=()):
        async with repository._pool.connection() as conn:
            return [dict(row) for row in await (await conn.execute(sql, params)).fetchall()]
    async def finish(expected_cost):
        result = await repository.run_queued_compute_jobs(max_jobs=5)
        assert result.attempted == 5 and result.completed == 5, result.model_dump()
        def verify_readback():
            from business_api.postgres_read_models import PostgresReadModelProvider
            provider = PostgresReadModelProvider(dsn)
            try:
                coverage = provider.source_projection_coverage()
                assert coverage["complete"], coverage
                financial = provider.financial_summary(project_ids=("project-1",), scope_key="project-1")
                assert financial["metrics"]["dynamic_cost"] == expected_cost
            finally:
                provider.close()
        await asyncio.to_thread(verify_readback)
    try:
        async with repository._pool.connection() as conn:
            await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                               "values('local','project-1','yes')")
            await conn.execute("update cloud_project_master set project_name='16970 Cypress Way' where project_id='project-1'")
            await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values"
                               "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),('local','01-01-0010','Labor',3)")
            await conn.execute("insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                               "values(1,'contracts','recalculate_contract_rollups',0)")
        first, _ = await commit(rows, 0)
        await finish(60)
        from business_api.models import SourceInventoryItem, SourceInventoryRequest
        from business_api.source_import_changes import source_content_hash

        normalized = SourceImportRequest(source_kind="source_rows", source_key=source_key,
            base_revision=first.revision, rows=rows)
        inventory = SourceInventoryRequest(source_key=source_key, base_revision=first.revision,
            import_mode="snapshot", items=[SourceInventoryItem(record_key=row["record_key"],
                content_hash=source_content_hash(row, source_key)) for row in normalized.rows])
        matched = await repository.compare_source_inventory(inventory, user=user)
        assert matched.upload_record_keys == [] and matched.removed_record_keys == [] and matched.unchanged_count == 3
        changed_inventory = inventory.model_copy(update={"items": [inventory.items[0].model_copy(
            update={"content_hash": "0" * 64}), SourceInventoryItem(record_key="new-key", content_hash="1" * 64)]})
        delta = await repository.compare_source_inventory(changed_inventory, user=user)
        assert delta.upload_record_keys == sorted([rows[0]["record_key"], "new-key"])
        assert delta.removed_record_keys == sorted([row["record_key"] for row in rows[1:]])
        partial = await repository.compare_source_inventory(changed_inventory.model_copy(
            update={"import_mode": "incremental"}), user=user)
        assert partial.removed_record_keys == [] and partial.inventory_hash != delta.inventory_hash
        with pytest.raises(RevisionConflict):
            await repository.compare_source_inventory(inventory.model_copy(update={"base_revision": 0}), user=user)
        from business_api.source_import_changes import (
            plan_source_import_changes,
            source_content_root,
        )

        class ContentReadCursor:
            def __init__(self, cursor):
                self.cursor, self.body_queries, self.queries = cursor, [], []

            async def execute(self, sql, params=()):
                self.queries.append(sql)
                if "raw_json" in sql and "from source_transactions" in sql:
                    self.body_queries.append(params)
                return await self.cursor.execute(sql, params)

            def __getattr__(self, name):
                return getattr(self.cursor, name)

        check_body = SourceImportRequest(source_kind="source_rows", source_key=source_key,
            base_revision=first.revision, rows=rows, import_mode="snapshot")
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                observed = ContentReadCursor(cur)
                assert not (await plan_source_import_changes(observed, check_body)).business_changed
                assert observed.body_queries == [], "Trusted unchanged hashes must avoid reading source bodies"
                observed.queries.clear()
                root, root_count = await source_content_root(observed, org_id="local", source_key=source_key)
                assert len(observed.queries) == 2
                assert all("join" not in sql.lower() for sql in observed.queries)
                assert root_count == 3 and observed.body_queries == []
                await cur.execute("select content_hash,hash_schema from business_source_snapshot_manifests where source_key=%s",
                                  (source_key,))
                assert dict(await cur.fetchone()) == {"content_hash": root, "hash_schema": "source.content.root.v1"}
            with pytest.raises(RuntimeError, match="rollback hash probe"):
                async with conn.transaction():
                    await conn.execute("update source_transactions set amount='999' where record_key=%s",
                                       (rows[0]["record_key"],))
                    async with conn.cursor() as cur:
                        observed = ContentReadCursor(cur)
                        changes = await plan_source_import_changes(observed, check_body)
                        assert [row["record_key"] for row in changes.changed_rows] == [rows[0]["record_key"]]
                        assert observed.body_queries == [(source_key, [rows[0]["record_key"]])]
                        observed.body_queries.clear()
                        changed_root, changed_count = await source_content_root(observed, org_id="local", source_key=source_key)
                        assert changed_root != root and changed_count == root_count
                        assert observed.body_queries == [(source_key, [rows[0]["record_key"]])]
                    raise RuntimeError("rollback hash probe")
        original = await read("select * from source_transactions order by record_key")
        original_leaves = await read("select * from business_flow_projection_leaf_rows order by record_key,row_id")
        original_vendors = {row["record_key"]: row for row in await read(
            "select *,xmin::text as physical_version from business_vendor_resolution_rows order by record_key")}
        original_financial_inputs = {row["record_key"]: row for row in await read(
            "select *,xmin::text as physical_version from business_flow_leaf_financial_fingerprints order by record_key")}
        assert len(original_financial_inputs) == 3
        from business_api.flow_financial_changes import (
            publish_financial_leaf_baseline,
            read_financial_leaf_baseline,
        )

        with pytest.raises(RuntimeError, match="after baseline publication"):
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("delete from business_flow_leaf_financial_fingerprints where record_key=%s",
                                      (rows[0]["record_key"],))
                    baseline = await read_financial_leaf_baseline(cur, org_id="local", source_key=source_key,
                                                                 source_records=None)
                    assert baseline.missing_leaf_count == 1
                    difference = await publish_financial_leaf_baseline(cur, org_id="local", source_key=source_key,
                                                                      source_records=None, before=baseline)
                    assert not difference.baseline_complete
                    raise RuntimeError("after baseline publication")
        assert {row["record_key"]: row for row in await read(
            "select *,xmin::text as physical_version from business_flow_leaf_financial_fingerprints")} == original_financial_inputs
        manifest = await read("select * from business_source_snapshot_manifests")
        head_table = "business_project_financial_heads" if expect_resolved_counts else "business_project_analysis_heads"
        heads = await read(f"select * from {head_table}")
        dependencies = await read("select * from business_dependency_revisions order by scope_key")
        assert heads and len(original_leaves) == 3
        # New download paths and receipt times are not new source content.
        same = [{**row, "source_artifact_path": "second.xlsx", "imported_at": 2, "updated_at": 2} for row in reversed(rows)]
        second, request = await commit(same, first.revision)
        assert not second.business_changed and not second.queued_jobs
        assert second.receipt_status == "audit_only" and second.rows_imported == 3
        assert second.revision == first.revision == 1
        assert second.source_meta.updated_at > first.source_meta.updated_at
        counts = (await read("select payload->'source_change_counts' as counts from business_mutations "
                             "where operation_id=%s", (request.client_import_id,)))[0]["counts"]
        assert counts == {"input_rows": 3, "source_changed_rows": 0, "added_rows": 0,
                          "restored_rows": 0, "removed_rows": 0, "content_changed_rows": 0,
                          "provenance_only_rows": 0}
        assert await read("select * from source_transactions order by record_key") == original
        assert await read("select * from business_source_snapshot_manifests") == manifest
        assert await read(f"select * from {head_table}") == heads
        assert await read("select * from business_flow_projection_leaf_rows order by record_key,row_id") == original_leaves
        assert await read("select * from business_dependency_revisions order by scope_key") == dependencies
        event = await read("select entity_type,authoritative_result from business_change_events where operation_id=%s", (request.client_import_id,))
        assert len(event) == 1 and event[0]["entity_type"] == "source_metadata"
        assert event[0]["authoritative_result"]["source_meta"]["updated_at"] == second.source_meta.updated_at
        replay, _ = await commit([], 0, request=request)
        assert replay == second
        with pytest.raises(RevisionConflict):
            await commit(same, 0)
        # A partial refresh of one unchanged flow keeps absent rows active.
        partial, _ = await commit([same[0]], second.revision, mode="incremental")
        assert not partial.business_changed and not partial.queued_jobs
        assert await read("select * from business_dependency_revisions order by scope_key") == dependencies
        if prepare_flow:
            before_flow = await asyncio.to_thread(_complete_source_flow, dsn, user, "project-1")
            assert await read("select * from business_source_flow_preparations") == []
            from psycopg import AsyncCursor

            execute = AsyncCursor.execute
            async def fail_source_write(cursor, sql, params=None, **kwargs):
                if "insert into source_transactions(" in " ".join(str(sql).lower().split()):
                    await execute(cursor, "select count(*) as count from business_source_flow_preparations")
                    assert (await cursor.fetchone())["count"] == 1
                    raise RuntimeError("source storage failed after preparation")
                return await execute(cursor, sql, params, **kwargs)

            tables = ("source_transactions", "business_mutations", "business_revisions", "business_compute_jobs",
                      "business_change_events", "business_dependency_revisions", "business_source_flow_preparations")
            async def state():
                return {table: await read(f"select to_jsonb(t) as row from {table} t order by to_jsonb(t)::text") for table in tables}
            before_failure = await state()
            with pytest.MonkeyPatch.context() as fault:
                if automatic == "completion-prepared":
                    fault.setenv("BUSINESS_SOURCE_FLOW_DELTAS", "1")
                fault.setattr(AsyncCursor, "execute", fail_source_write)
                with pytest.raises(RuntimeError, match="after preparation"):
                    await commit([{**rows[0], "amount": "15", "flow_split_amount": "15",
                        "raw_json": {"__lark_source_times": {"updated_at": "2026-09-06T02:00:00Z"}}}, rows[1]], partial.revision)
            assert await state() == before_failure
        # Change A, remove C, preserve B and its published leaf byte for byte.
        with pytest.MonkeyPatch.context() as flags:
            if automatic == "completion-prepared":
                flags.setenv("BUSINESS_SOURCE_FLOW_DELTAS", "1")
            changed, changed_request = await commit([{**rows[0], "amount": "15", "flow_split_amount": "15",
                "raw_json": {"__lark_source_times": {"updated_at": "2026-09-06T02:00:00Z"}}}, rows[1]], partial.revision)
        assert not changed.source_conflicts
        if prepare_flow:
            import gzip
            import hashlib
            import json

            preparations = await read("select audit_id,operation_id,content_hash,body_gzip from business_source_flow_preparations")
            assert len(preparations) == 1 and preparations[0]["operation_id"] == changed_request.client_import_id
            raw = gzip.decompress(bytes(preparations[0]["body_gzip"]))
            assert hashlib.sha256(raw).hexdigest() == preparations[0]["content_hash"]
            prepared = json.loads(raw)
            from business_api.source_flow_preparation import load_source_flow_preparation

            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    loaded = await load_source_flow_preparation(cur, org_id="local", operation_id=changed_request.client_import_id,
                        audit_id=preparations[0]["audit_id"])
                    assert loaded == prepared
                    if source_key == "speed_lark":
                        from business_api.read_models import ReadModelUnavailable

                        with pytest.raises(ReadModelUnavailable, match="import binding"):
                            await load_source_flow_preparation(cur, org_id="local", operation_id=changed_request.client_import_id,
                                audit_id="different-import-audit")
                        assert await load_source_flow_preparation(cur, org_id="local", operation_id="absent-import",
                            audit_id="absent-audit") is None
                        for corruption in ("gzip", "checksum", "operation", "image", "input", "references"):
                            malformed = json.loads(raw)
                            if corruption == "operation":
                                malformed["operation_id"] = "different-import"
                            elif corruption == "image":
                                next(iter(malformed["images"].values()))["values"]["payee"] = "Corrupted value"
                            elif corruption == "input":
                                malformed["scopes"][0]["data_input_hash"] = "0" * 64
                            elif corruption == "references":
                                malformed["scopes"][0]["rows"].append("0" * 64)
                            encoded = json.dumps(malformed, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":"), allow_nan=False).encode()
                            digest = "0" * 64 if corruption == "checksum" else hashlib.sha256(encoded).hexdigest()
                            compressed = b"not-gzip" if corruption == "gzip" else gzip.compress(encoded, mtime=0)
                            await cur.execute("savepoint corrupt_preparation")
                            await cur.execute("delete from business_source_flow_preparations where org_id='local' and operation_id=%s",
                                (changed_request.client_import_id,))
                            await cur.execute("insert into business_source_flow_preparations(org_id,operation_id,audit_id,content_hash,body_gzip) "
                                "values('local',%s,%s,%s,%s)", (changed_request.client_import_id, preparations[0]["audit_id"], digest, compressed))
                            with pytest.raises(ReadModelUnavailable, match="content is invalid"):
                                await load_source_flow_preparation(cur, org_id="local", operation_id=changed_request.client_import_id,
                                    audit_id=preparations[0]["audit_id"])
                            await cur.execute("rollback to savepoint corrupt_preparation")
                            await cur.execute("release savepoint corrupt_preparation")
                        assert await load_source_flow_preparation(cur, org_id="local", operation_id=changed_request.client_import_id,
                            audit_id=preparations[0]["audit_id"]) == loaded
            assert prepared["source_records"] == [[source_key, rows[index]["record_key"]] for index in (0, 2)]
            assert len(prepared["scopes"]) == 1 and len(prepared["images"]) == 2
            assert prepared["scopes"][0]["root"] == before_flow["payload"]["rows"].bucket_index.root
            before_rows = {row["row_key"]: row for row in before_flow["payload"]["rows"]}
            from costflow.services.flow_bucket_hash import _hash, bucket_id

            for image in prepared["images"].values():
                assert image["values"] == before_rows[image["row_key"]]["values"]
                assert _hash(image) == before_flow["payload"]["rows"].bucket_index.row_hashes(bucket_id(image["row_key"]))[image["row_key"]]
            assert await commit([], 0, request=changed_request) == (changed, changed_request)
            assert await read("select audit_id,operation_id,content_hash,body_gzip from business_source_flow_preparations") == preparations
        assert {row["record_key"]: row for row in await read(
            "select *,xmin::text as physical_version from business_flow_leaf_financial_fingerprints")} == original_financial_inputs
        assert changed.business_changed and changed.revision == 2
        expected_scope = [{"source_key": source_key, "record_key": rows[index]["record_key"]} for index in (0, 2)]
        assert all(job.request_scope["source_records"] == expected_scope for job in changed.queued_jobs if job.job_type != "rebuild_vendor_resolution")
        if automatic:
            import os
            from unittest.mock import patch

            if automatic.startswith("completion"):
                with patch.dict(os.environ, {"BUSINESS_SOURCE_FLOW_DELTAS": "1"}):
                    await finish(35)
            else:
                await finish(35)
                assert await read("select event_id from business_change_events where operation='source_flow_published'") == []
                with patch.dict(os.environ, {"BUSINESS_SOURCE_FLOW_DELTAS": "1"}):
                    drains = await asyncio.gather(*(repository.run_queued_compute_jobs(max_jobs=1) for _ in range(2)))
                    assert all(result.attempted == 0 for result in drains)
            events = await read("select * from business_change_events where operation='source_flow_published'")
            assert len(events) == 1
            event = events[0]
            assert event["operation_id"] == loaded["operation_id"]
            published_patch, = event["authoritative_result"]["source_flow_delta"]["patches"]
            assert len(published_patch["upserts"]) == 1 and len(published_patch["deletes"]) == 1
            assert published_patch["receipt"]["base_root"] == before_flow["payload"]["rows"].bucket_index.root
            job = (await read("select status,output_detail from business_compute_jobs where operation_id=%s "
                "and job_type='recalculate_project_rollups'", (loaded["operation_id"],)))[0]
            assert job["status"] == "succeeded"
            assert job["output_detail"]["source_flow_finalization"] == {"status": "published", "event_sequences": [event["event_sequence"]]}
            heads = await read("select * from business_flow_content_heads order by scope_hash")
            with patch.dict(os.environ, {"BUSINESS_SOURCE_FLOW_DELTAS": "1"}):
                await repository.run_queued_compute_jobs(max_jobs=1)
            assert await read("select * from business_flow_content_heads order by scope_hash") == heads
            assert await read("select * from business_change_events where operation='source_flow_published'") == events
            current = await asyncio.to_thread(_complete_source_flow, dsn, user, "project-1")
            assert published_patch["target_context"] == current["payload"]["rows"].context
            assert published_patch["receipt"]["target_root"] == current["payload"]["rows"].bucket_index.root
            from copy import deepcopy

            from costflow.services.cloud_runtime import (
                CloudScope,
                SnapshotEnvelope,
                _manifest_from_payload,
            )
            from costflow.services.source_flow_delta import prepare_source_flow_candidate

            scope = CloudScope(user.user_id, "local", "project-1", "flow")
            baseline = SnapshotEnvelope(_manifest_from_payload(scope, before_flow), before_flow["payload"])
            candidate = prepare_source_flow_candidate(baseline, published_patch,
                operation_id=loaded["operation_id"], event_sequence=event["event_sequence"])
            assert candidate is not None
            assert candidate.manifest.content_hash == published_patch["receipt"]["target_root"]
            assert {row["row_key"]: row for row in candidate.payload["rows"]} == {
                row["row_key"]: row for row in current["payload"]["rows"]}
            assert candidate.payload["candidate_sources"] == current["payload"]["candidate_sources"]
            changed_ids = {row["row_key"] for row in published_patch["upserts"]} | set(published_patch["deletes"])
            for row in candidate.payload["rows"]:
                if row["row_key"] not in changed_ids:
                    assert row is baseline.payload["rows"].row(row["row_key"])
            assert candidate.payload["presentation"]["authority_evidence"] == current["payload"]["presentation"]["authority_evidence"]
            for field in ("candidate_sources", "source_projection_coverage", "authority_evidence"):
                invalid = deepcopy(published_patch)
                invalid[field] = {"tampered": True}
                with pytest.raises(ValueError):
                    prepare_source_flow_candidate(baseline, invalid,
                        operation_id=loaded["operation_id"], event_sequence=event["event_sequence"])
                assert baseline.payload["rows"].bucket_index.root == published_patch["receipt"]["base_root"]
            for field, value in (("target_revision", "0"), ("operation_id", "foreign-operation"),
                    ("changed_bucket_hashes", {"256": "0" * 64}), ("target_root", "0" * 64)):
                invalid = deepcopy(published_patch)
                invalid["receipt"][field] = value
                with pytest.raises(ValueError):
                    prepare_source_flow_candidate(baseline, invalid,
                        operation_id=loaded["operation_id"], event_sequence=event["event_sequence"])
                assert baseline.payload["rows"].bucket_index.root == published_patch["receipt"]["base_root"]
            from dataclasses import replace
            from pathlib import Path
            from tempfile import TemporaryDirectory

            from costflow.services.cloud_runtime import (
                HttpCloudRuntime,
                SessionReady,
                SnapshotVerificationError,
                VerifiedSnapshotStore,
            )
            from tests.test_cloud_runtime import _Adapter, _Protector

            delivered = (await read("select * from business_change_events where event_id=%s", (event["event_id"],)))[0]
            notifications = None
            if automatic in {"completion-sequence", "completion-prepared"}:
                sequence_rows = await read("select delivery_sequence,scope_key,operation,entity_type,operation_id "
                    "from business_change_events where delivery_sequence>%s and scope_key in ('project-1','__org__') "
                    "order by delivery_sequence", (baseline.manifest.event_sequence,))
                prefix = ["source_flow_prepared"] if automatic == "completion-prepared" else []
                assert len(sequence_rows) == 7 + len(prefix)
                assert all(row["operation_id"] == loaded["operation_id"] for row in sequence_rows)
                assert [row["operation"] for row in sequence_rows] == [*prefix, "import", *["projection_job_completed"] * 5, "source_flow_published"]
                notifications = await asyncio.to_thread(_complete_source_flow, dsn, user, "project-1",
                    event_after=baseline.manifest.event_sequence, event_count=len(sequence_rows))
                from costflow.services.source_flow_delta import replay_flow_snapshot

                head = _manifest_from_payload(scope, current)
                replayed = replay_flow_snapshot(baseline, head, notifications)
                assert replayed is not None and replayed.manifest == head
                assert replayed.payload["rows"].bucket_index.root == candidate.manifest.content_hash
                # A second profile can publish the same change at the next cursor.
                next_head = replace(head, event_sequence=head.event_sequence + 1)
                same_change = replace(notifications[-1], sequence=next_head.event_sequence)
                confirmed = replay_flow_snapshot(baseline, next_head, [*notifications, same_change])
                assert confirmed is not None and confirmed.manifest == next_head
                assert confirmed.payload["rows"].bucket_index.root == candidate.manifest.content_hash
                assert replay_flow_snapshot(baseline, head, notifications[:-1]) is None
                assert replay_flow_snapshot(baseline, head, notifications[1:]) is None
                if automatic == "completion-prepared":
                    reopened, paths = await asyncio.to_thread(_complete_source_flow, dsn, user, "project-1",
                        reopen_base=baseline)
                    assert reopened.manifest == head
                    assert paths == ["/runtime/snapshots/manifest", "/events", "/runtime/flow/preferences"]

                if automatic == "completion-prepared":
                    from costflow.services.scalar_edit_delta import value_hash
                    from costflow.services.source_flow_delta import source_flow_preparation

                    prepared_event = notifications[0]
                    assert source_flow_preparation(scope, prepared_event, baseline) is not None
                    with pytest.raises(ValueError):
                        source_flow_preparation(scope, replace(prepared_event, operation_id="foreign"), baseline)
                    with pytest.raises(ValueError):
                        source_flow_preparation(scope, replace(prepared_event, content_hash="0" * 64), baseline)
                    stale = deepcopy(prepared_event.payload)
                    stale["source_flow_prepared"]["base_root"] = "0" * 64
                    assert source_flow_preparation(scope, replace(prepared_event,
                        payload=stale, content_hash=value_hash(stale)), baseline) is None
            notification, = await asyncio.to_thread(_complete_source_flow, dsn, user, "project-1",
                event_after=delivered["delivery_sequence"] - 1)
            assert notification.operation_id == delivered["operation_id"]
            assert notification.payload == delivered["authoritative_result"]

            class SourceAdapter(_Adapter):
                def ensure_session_ready(self):
                    return SessionReady(user.user_id, "source-session", True)

            with TemporaryDirectory(prefix="costflow-source-client-") as folder:
                cache = VerifiedSnapshotStore(Path(folder) / "source.sqlite", protector=_Protector())
                adapter = SourceAdapter([baseline.manifest], [baseline], [notifications or [notification]])
                runtime = HttpCloudRuntime(adapter, cache=cache)
                runtime.load_authoritative_snapshot(scope)
                for field in ("content_hash", "event_id", "audit_id", "operation_id"):
                    with pytest.raises(SnapshotVerificationError):
                        runtime._try_apply_source_flow_event(scope, replace(notification, **{field: "invalid"}))
                    assert cache.load_current(scope).manifest.content_hash == baseline.manifest.content_hash
                subscription = runtime.subscribe_scope_changes(scope, last_event_id=baseline.manifest.event_sequence)
                received_events = [next(subscription) for _ in range(len(notifications or [notification]))]
                received = received_events[-1]
                subscription.close()
                if notifications:
                    assert [item.operation for item in received_events] == [item.operation for item in notifications]
                    assert all(item.event_type != "snapshot_reloaded" for item in received_events[:-1])
                    if automatic == "completion-prepared":
                        assert all(item.event_type == "snapshot_pending" and item.publication_pending_code == "source_flow_preparing"
                            for item in received_events[:-1])
                assert received.event_type == "snapshot_reloaded" and received.source_status_refresh
                assert received.flow_display_delta.source_update
                assert received.flow_display_delta.deletes == tuple(published_patch["deletes"])
                assert received.flow_display_delta.upserts == tuple(published_patch["upserts"])
                activated = runtime.load_cached_complete_snapshot(scope)
                assert activated.manifest.content_hash == candidate.manifest.content_hash
                assert cache.load_current(scope).payload["rows"].bucket_index.root == candidate.manifest.content_hash
                assert runtime._try_apply_source_flow_event(scope, notification) == ()
                assert (adapter.manifest_calls, adapter.snapshot_calls) == (1, 1)
                if automatic == "completion-prepared":
                    from types import SimpleNamespace

                    import costflow.services.cloud_runtime as runtime_module

                    # Replay genuine endpoint events with controlled transport
                    # boundaries. Recovery envelopes deliberately retain the
                    # baseline rows; this is not concurrent database acceptance.
                    for boundary in ("foreign", "gap", "expired", "disconnect"):
                        first, progress = notifications[:2]
                        if boundary == "foreign":
                            progress = replace(progress, operation_id="another-operation")
                        elif boundary == "gap":
                            progress = replace(progress, sequence=progress.sequence + 2, previous_visible_sequence=None)
                        manifests = [baseline.manifest]
                        streams = [[first, progress]]
                        if boundary == "gap":
                            manifests.append(replace(baseline.manifest, event_sequence=progress.sequence))
                        if boundary == "disconnect":
                            manifests.append(replace(baseline.manifest, event_sequence=first.sequence))
                            streams = [[first], [progress]]
                        guarded_cache = VerifiedSnapshotStore(Path(folder) / (boundary + ".sqlite"), protector=_Protector())
                        snapshots = [baseline]
                        if len(manifests) > 1:
                            snapshots.append(SnapshotEnvelope(manifests[1], baseline.payload))
                        guarded_adapter = SourceAdapter(manifests, snapshots, streams)
                        guarded = HttpCloudRuntime(guarded_adapter, cache=guarded_cache, reconnect_delay_seconds=0)
                        guarded.load_authoritative_snapshot(scope)
                        clock = [0.0]
                        with patch.object(runtime_module, "time", SimpleNamespace(monotonic=lambda clock=clock: clock[0], sleep=lambda _: None, time=runtime_module.time.time)):
                            listener = guarded.subscribe_scope_changes(scope, last_event_id=baseline.manifest.event_sequence)
                            assert next(listener).publication_pending_code == "source_flow_preparing"
                            if boundary == "expired":
                                clock[0] = 5.01
                            elif boundary == "disconnect":
                                assert next(listener).event_type == "stream_disconnected"
                                assert next(listener).event_type == "snapshot_reloaded"
                            after_boundary = next(listener)
                            listener.close()
                        assert after_boundary.event_type == ("snapshot_reloaded" if boundary == "gap" else
                            "snapshot_unavailable" if boundary == "expired" else progress.event_type), boundary
                        assert after_boundary.publication_pending_code == (
                            "source_flow_timeout" if boundary == "expired" else ""), boundary
                        assert guarded_cache.load_current(scope).manifest.content_hash == baseline.manifest.content_hash
            return
        await finish(35)
        if prepare_flow:
            from business_api.dependency_scopes import lock_source_import_inputs
            from business_api.read_models import ReadModelUnavailable
            from business_api.source_flow_preparation import (
                lock_source_flow_baselines,
                read_source_flow_row_changes,
            )

            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await lock_source_import_inputs(cur, org_id="local")
                    await _assert_source_dependency_steps(cur, operation_id=changed_request.client_import_id,
                        preparation=loaded, preparation_hash=preparations[0]["content_hash"])
                    await cur.execute("select scope_key,revision from business_dependency_revisions order by scope_key")
                    dependency_versions = await cur.fetchall()
                    admitted = await lock_source_flow_baselines(cur, preparation=loaded)
                    assert len(admitted) == 1 and admitted[0][1] == prepared["scopes"][0]["root"]
                    assert admitted[0][0].data_input_hash == admitted[0][2]["data_input_hash"]
                    for assignment in ("data_input_hash=repeat('0',64)",
                            "manifest=jsonb_set(manifest,'{root}',to_jsonb(repeat('0',64)))"):
                        await cur.execute("savepoint changed_flow_head")
                        await cur.execute("update business_flow_content_heads set " + assignment +
                            " where org_id='local' and scope_hash=%s", (prepared["scopes"][0]["scope_hash"],))
                        assert cur.rowcount == 1
                        assert await lock_source_flow_baselines(cur, preparation=loaded) == ()
                        await cur.execute("rollback to savepoint changed_flow_head")
                        await cur.execute("release savepoint changed_flow_head")
                    assert len(await lock_source_flow_baselines(cur, preparation=loaded)) == 1
                    await cur.execute("select scope_key,revision from business_dependency_revisions order by scope_key")
                    assert await cur.fetchall() == dependency_versions
                    row_changes = await read_source_flow_row_changes(cur, preparation=loaded)
                    from business_api.flow_content_publication import prepare_flow_content_patch
                    from business_api.source_flow_publication import (
                        append_source_flow_events,
                        finalize_source_flow,
                        persist_source_flow_scopes,
                        prepare_source_flow_contexts,
                    )

                    contexts = await prepare_source_flow_contexts(cur, admitted=admitted, changes=row_changes)
                    read_scope, root, _head = admitted[0]
                    delta = row_changes[read_scope.scope.scope_hash]
                    prepared_delta = await prepare_flow_content_patch(cur, scope=read_scope.scope, expected_root=root,
                        target_context=contexts[read_scope.scope.scope_hash]["context"], event_sequence=None,
                        before_rows=delta["before_rows"], upserts=delta["upserts"], deletes=delta["deletes"])
                    await cur.execute("select * from business_flow_content_heads order by scope_hash")
                    old_heads = await cur.fetchall()
                    await cur.execute("select * from business_flow_content_nodes order by scope_hash,row_id")
                    old_nodes = await cur.fetchall()
                    await cur.execute("savepoint source_patch_write")
                    patches = await persist_source_flow_scopes(cur, admitted=admitted, changes=row_changes,
                        contexts=contexts, operation_id=loaded["operation_id"])
                    assert len(patches) == 1
                    assert patches[0]["receipt"]["target_root"] == prepared_delta.changes["target_manifest"]["root"]
                    await cur.execute("select manifest,data_input_hash,last_operation_id from business_flow_content_heads "
                        "where org_id='local' and scope_hash=%s", (read_scope.scope.scope_hash,))
                    published_head = await cur.fetchone()
                    assert published_head["manifest"] == prepared_delta.changes["target_manifest"]
                    assert published_head["data_input_hash"] and published_head["data_input_hash"] != read_scope.data_input_hash
                    assert published_head["last_operation_id"] == loaded["operation_id"]
                    events = await append_source_flow_events(cur, preparation=loaded, patches=patches)
                    assert len(events) == 1
                    assert await append_source_flow_events(cur, preparation=loaded, patches=patches) == events
                    for assignment in ("content_hash=repeat('0',64)", "actor_id='wrong-actor'", "revision=revision+1",
                                       "operation='wrong-operation'"):
                        await cur.execute("savepoint source_event_replay_fault")
                        await cur.execute("update business_change_events set " + assignment + " where event_sequence=%s", (events[0],))
                        with pytest.raises(ReadModelUnavailable, match="source FLOW event replay differs"):
                            await append_source_flow_events(cur, preparation=loaded, patches=patches)
                        await cur.execute("rollback to savepoint source_event_replay_fault")
                        await cur.execute("release savepoint source_event_replay_fault")
                    await cur.execute("select authoritative_result from business_change_events where event_sequence=%s", (events[0],))
                    event_body = (await cur.fetchone())["authoritative_result"]
                    assert event_body["source_flow_delta"]["patches"] == patches
                    from business_api.change_events import _scope_flow_receipts

                    assert _scope_flow_receipts(event_body, "project-1", ("project-1",)) == event_body
                    assert _scope_flow_receipts(event_body, "project-other", ("project-other",))["source_flow_delta"]["patches"] == []
                    assert _scope_flow_receipts(event_body, "__org__", ())["source_flow_delta"]["patches"] == []
                    assert _scope_flow_receipts(event_body, "__org__", ("project-1",)) == event_body
                    assert await lock_source_flow_baselines(cur, preparation=loaded) == ()
                    await cur.execute("rollback to savepoint source_patch_write")
                    await cur.execute("release savepoint source_patch_write")
                    await cur.execute("select count(*) as count from business_change_events where event_sequence=%s", (events[0],))
                    assert (await cur.fetchone())["count"] == 0
                    await cur.execute("select * from business_flow_content_heads order by scope_hash")
                    assert await cur.fetchall() == old_heads
                    await cur.execute("select * from business_flow_content_nodes order by scope_hash,row_id")
                    assert await cur.fetchall() == old_nodes
                    class FailSourceFence:
                        def __getattr__(self, name):
                            return getattr(cur, name)

                        async def execute(self, query, params=None):
                            if query.startswith("update business_flow_content_heads set data_input_hash="):
                                raise RuntimeError("injected source publication fence failure")
                            return await cur.execute(query, params)

                    with pytest.raises(RuntimeError, match="injected source publication"):
                        async with conn.transaction():
                            await persist_source_flow_scopes(FailSourceFence(), admitted=admitted, changes=row_changes,
                                contexts=contexts, operation_id=loaded["operation_id"])
                    await cur.execute("select * from business_flow_content_heads order by scope_hash")
                    assert await cur.fetchall() == old_heads
                    await cur.execute("select * from business_flow_content_nodes order by scope_hash,row_id")
                    assert await cur.fetchall() == old_nodes
                    finalized = await finalize_source_flow(cur, org_id="local", operation_id=loaded["operation_id"],
                        audit_id=preparations[0]["audit_id"])
                    assert finalized["status"] == "published" and len(finalized["event_sequences"]) == 1
                    await cur.execute("select * from business_flow_content_heads order by scope_hash")
                    committed_heads = await cur.fetchall()
                    assert await finalize_source_flow(cur, org_id="local", operation_id=loaded["operation_id"],
                        audit_id=preparations[0]["audit_id"]) == finalized
                    await cur.execute("select * from business_flow_content_heads order by scope_hash")
                    assert await cur.fetchall() == committed_heads
                    from psycopg.types.json import Jsonb

                    for fault in ("hash", "actor", "missing-scope-event"):
                        await cur.execute("savepoint source_recovery_fault")
                        sequence = finalized["event_sequences"][0]
                        if fault == "missing-scope-event":
                            await cur.execute("select authoritative_result from business_change_events where event_sequence=%s", (sequence,))
                            invalid_body = (await cur.fetchone())["authoritative_result"]
                            invalid_body["source_flow_delta"]["publication_scope_hashes"] = sorted([
                                *invalid_body["source_flow_delta"]["publication_scope_hashes"], "0" * 64])
                            await cur.execute("update business_change_events set authoritative_result=%s,content_hash=%s where event_sequence=%s",
                                (Jsonb(invalid_body), _hash(invalid_body), sequence))
                        else:
                            assignment = "content_hash=repeat('0',64)" if fault == "hash" else "actor_id='wrong-recovery-actor'"
                            await cur.execute("update business_change_events set " + assignment + " where event_sequence=%s", (sequence,))
                        with pytest.raises(ReadModelUnavailable, match="source FLOW recovery event set is invalid"):
                            await finalize_source_flow(cur, org_id="local", operation_id=loaded["operation_id"],
                                audit_id=preparations[0]["audit_id"])
                        await cur.execute("rollback to savepoint source_recovery_fault")
                        await cur.execute("release savepoint source_recovery_fault")
            assert len(row_changes) == 1
            change = row_changes[prepared["scopes"][0]["scope_hash"]]
            assert len(change["upserts"]) == 1 and len(change["deletes"]) == 1 and len(change["before_rows"]) == 2
            after_flow = await asyncio.to_thread(_complete_source_flow, dsn, user, "project-1")
            import os
            from unittest.mock import patch

            with patch.dict(os.environ, {"BUSINESS_SOURCE_FLOW_DELTAS": "1"}):
                with patch("business_api.source_flow_publication.finalize_source_flow", side_effect=RuntimeError("injected finalizer failure")):
                    drained = await repository.run_queued_compute_jobs(max_jobs=1)
                    assert drained.attempted == 0
                publication_job = (await read("select job_id,status,output_detail from business_compute_jobs "
                    "where operation_id=%s and job_type='recalculate_project_rollups'", (loaded["operation_id"],)))[0]
                assert publication_job["status"] == "succeeded"
                assert publication_job["output_detail"]["source_flow_finalization"]["status"] == "retry"
                with patch("business_api.source_flow_publication.finalize_source_flow", side_effect=AssertionError("retry cooldown ignored")) as premature:
                    await repository.run_queued_compute_jobs(max_jobs=1)
                    premature.assert_not_called()
                async with repository._pool.connection() as conn:
                    await conn.execute("update business_compute_jobs set output_detail=jsonb_set(output_detail,"
                        "'{source_flow_finalization,retry_at}',to_jsonb((clock_timestamp()-interval '1 minute')::text)) where job_id=%s",
                        (publication_job["job_id"],))
                await repository.run_queued_compute_jobs(max_jobs=1)
                published_job = (await read("select status,output_detail from business_compute_jobs where job_id=%s",
                    (publication_job["job_id"],)))[0]
                assert published_job["status"] == "succeeded"
                assert published_job["output_detail"]["source_flow_finalization"] == {
                    "status": "published", "event_sequences": list(finalized["event_sequences"])}
                before_idle = await read("select event_sequence,event_id from business_change_events order by event_sequence")
                await repository.run_queued_compute_jobs(max_jobs=1)
                assert await read("select event_sequence,event_id from business_change_events order by event_sequence") == before_idle
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    assert await finalize_source_flow(cur, org_id="local", operation_id=loaded["operation_id"],
                        audit_id=preparations[0]["audit_id"]) == finalized
            def context_differences(left, right, path=()):
                if isinstance(left, dict) and isinstance(right, dict):
                    return [item for key in sorted(left.keys() | right.keys())
                        for item in context_differences(left.get(key), right.get(key), (*path, key))]
                return [(path, left, right)] if left != right else []

            assert not context_differences(prepared_delta.target_context, after_flow["payload"]["rows"].context), context_differences(
                prepared_delta.target_context, after_flow["payload"]["rows"].context) + [("authority_evidence_bodies", before_flow["payload"]["presentation"].get("authority_evidence"), after_flow["payload"]["presentation"].get("authority_evidence"))]
            assert prepared_delta.changes["target_manifest"]["root"] == after_flow["payload"]["rows"].bucket_index.root
            from business_api.runtime_snapshot_builder import read_transaction_flow_candidates

            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await lock_source_import_inputs(cur, org_id="local")
                    candidates = await read_transaction_flow_candidates(cur, org_id="local",
                        project_scopes=(("project-1",), ("project-1",), ()))
            assert len(candidates) == 2
            from costflow.services.cloud_dropdown_candidates import bind_contract_candidates

            bind_contract_candidates([{"values": dict(row["values"])} for row in after_flow["payload"]["rows"]],
                candidates[("project-1",)], allocation_lines=True)
            assert candidates[("project-1",)] == after_flow["payload"]["candidate_sources"]
            assert candidates[()]["contract_ledger"]["state"] == "ready_empty"
            for key in set(candidates[()]) - {"contract_ledger"}:
                assert candidates[()][key] is candidates[("project-1",)][key], "shared directories must not be copied per scope"
            from decimal import Decimal

            old_details = before_flow["payload"]["rows"].context["payload_metadata"]["presentation"]["metadata"]
            new_details = after_flow["payload"]["rows"].context["payload_metadata"]["presentation"]["metadata"]
            for key in ("flow_amount", "split_amount"):
                delta = (Decimal(str(change["source_totals_after"]["values"][key]))
                    - Decimal(str(change["source_totals_before"]["values"][key])))
                assert Decimal(str(old_details["authoritative_footer"]["values"][key])) + delta == Decimal(
                    str(new_details["authoritative_footer"]["values"][key]))
            assert (old_details["scope_status_summary"]["flow_count"] + change["source_totals_after"]["flow_count"]
                - change["source_totals_before"]["flow_count"]) == new_details["scope_status_summary"]["flow_count"]
            current_rows = {row["row_key"]: row for row in after_flow["payload"]["rows"]}
            assert change["deletes"][0] not in current_rows
            for image in change["upserts"]:
                assert _hash(image) == _hash(current_rows[image["row_key"]])
            if source_key == "speed_lark":
                for replay_type in ("rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups"):
                    replay_job = (await read("select job_id,output_revision,output_detail from business_compute_jobs "
                        "where operation_id=%s and job_type=%s", (changed_request.client_import_id, replay_type)))[0]
                    dependency_before = await read("select * from business_dependency_revisions order by scope_key")
                    events_before = await read("select * from business_change_events order by event_sequence")
                    async with repository._pool.connection() as conn:
                        await conn.execute("update business_compute_jobs set status='queued',finished_at=null,not_before=now() "
                            "where job_id=%s", (replay_job["job_id"],))
                    replayed = await repository.run_queued_compute_jobs(max_jobs=1, target_job_ids=(replay_job["job_id"],))
                    assert replayed.completed == 1 and not replayed.failed, replayed.model_dump()
                    assert (await read("select job_id,output_revision,output_detail from business_compute_jobs where job_id=%s",
                        (replay_job["job_id"],)))[0] == replay_job
                    assert await read("select * from business_dependency_revisions order by scope_key") == dependency_before
                    assert await read("select * from business_change_events order by event_sequence") == events_before
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await lock_source_import_inputs(cur, org_id="local")
                        await _assert_source_dependency_steps(cur, operation_id=changed_request.client_import_id,
                            preparation=loaded, preparation_hash=preparations[0]["content_hash"])
                        await _reject_broken_source_dependency_steps(cur, loaded)
                        assert await lock_source_flow_baselines(cur, preparation=loaded) == (), "new complete head must not be overwritten"
        publications = await read("select job.project_ids,job.request_scope,event.authoritative_result "
            "from business_compute_jobs job join business_change_events event on event.entity_id=job.job_id "
            "where job.job_type='recalculate_project_rollups' and job.request_scope->>'scope_version'='2' "
            "and job.request_scope ? 'financial_changed_leaf_rows'")
        if expect_resolved_counts:
            assert publications
        for publication in publications:
            scope = publication["request_scope"]
            counts = publication["authoritative_result"]["work_counts"]
            assert counts["financial_changed_leaf_rows"] == scope["financial_changed_leaf_rows"]
            assert counts["write_project_count"] == len(set(publication["project_ids"]))
            assert counts["comparison_project_count"] == len(set(scope["comparison_project_ids"]))
        untouched_vendor = (await read(
            "select *,xmin::text as physical_version from business_vendor_resolution_rows where record_key=%s",
            (rows[1]["record_key"],)))[0]
        assert untouched_vendor == original_vendors[rows[1]["record_key"]]
        fingerprints = {row["record_key"]: row for row in await read(
            "select *,xmin::text as physical_version from business_flow_leaf_financial_fingerprints")}
        assert fingerprints[rows[1]["record_key"]] == original_financial_inputs[rows[1]["record_key"]]
        assert fingerprints[rows[0]["record_key"]]["financial_hash"] != original_financial_inputs[rows[0]["record_key"]]["financial_hash"]
        assert rows[2]["record_key"] not in fingerprints
        stored = {row["record_key"]: row for row in await read("select * from source_transactions")}
        assert stored[rows[1]["record_key"]] == original[1]
        assert stored[rows[0]["record_key"]]["amount"] == "15"
        assert stored[rows[2]["record_key"]]["is_deleted"] == 1
        leaves = await read("select * from business_flow_projection_leaf_rows order by record_key,row_id")
        assert len(leaves) == 2
        assert next(row for row in leaves if row["record_key"] == rows[1]["record_key"]) == original_leaves[1]
        # Reappearing source identities must be restored and recalculated.
        restored, _ = await commit([rows[2]], changed.revision, mode="incremental")
        assert restored.business_changed and restored.revision == 3
        await finish(65)
        assert (await read("select is_deleted from source_transactions where record_key=%s", (rows[2]["record_key"],)))[0]["is_deleted"] == 0
        if source_key == "payment_lark":
            # A later unchanged refresh may recreate a deleted supplier without
            # rerunning source fingerprints or any Flow split calculation.
            before = await read("select * from business_flow_projection_leaf_rows order by record_key,row_id")
            async with repository._pool.connection() as conn:
                await conn.execute("update cloud_vendor_master set is_deleted=1,revision=revision+1 where vendor_id='vendor-1'")
            generation = (await read("select revision from business_dependency_revisions where scope_key='global'"))[0]["revision"]
            supplemented, _ = await commit([rows[2]], restored.revision, mode="incremental")
            assert not supplemented.business_changed
            repair_increment = 0 if expect_resolved_counts else 1
            assert (await read("select revision from business_dependency_revisions where scope_key='global'"))[0]["revision"] == generation + repair_increment
            if expect_resolved_counts:
                assert supplemented.queued_jobs[0].request_scope["scope_version"] == 2
                assert supplemented.queued_jobs[0].request_scope["vendor_input_repair"] is True
            assert [job.job_type for job in supplemented.queued_jobs] == [
                "rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups"]
            finished = await repository.run_queued_compute_jobs(max_jobs=3)
            assert finished.completed == 3, finished.model_dump()
            assert await read("select * from business_flow_projection_leaf_rows order by record_key,row_id") == before
            automatic = await read("select vendor_id from cloud_vendor_master where is_supplemental and is_deleted=0")
            assert len(automatic) == 1
            resolved = await read("select distinct recognized_vendor_id from business_vendor_resolution_rows")
            assert resolved == [{"recognized_vendor_id": automatic[0]["vendor_id"]}]
    finally:
        await repository._pool.close()


def test_source_import_batches_vendor_writes_and_reaches_two_independent_fact_readers(postgres_dsn, monkeypatch):
    import time

    from psycopg import AsyncCursor

    from business_api import vendor_supplier_jobs
    from business_api.postgres_read_models import PostgresReadModelProvider
    from costflow.services.project_facts import project_facts_content_hash, unpack_project_facts

    count = 251
    writes = {"source_rows": [], "vendor_resolution": [], "supplier_rollups": []}
    checkpoints = {key: [] for key in writes if key != "source_rows"}
    execute, executemany = AsyncCursor.execute, AsyncCursor.executemany
    checkpoint = vendor_supplier_jobs.checkpoint_job

    def kind(sql):
        text = " ".join(str(sql).lower().split())
        if "insert into source_transactions(" in text:
            return "source_rows"
        if "insert into business_vendor_resolution_rows(" in text:
            return "vendor_resolution"
        if "insert into business_supplier_rollup_rows(" in text:
            return "supplier_rollups"
        return None

    async def counted_execute(self, sql, params=None, **kwargs):
        key = kind(sql)
        if key:
            width = {"source_rows": 34, "vendor_resolution": 17, "supplier_rollups": 15}[key]
            assert len(params) % width == 0 and str(sql).count("%s") == len(params)
            writes[key].append(len(params) // width)
        return await execute(self, sql, params, **kwargs)

    async def counted_many(self, sql, params, **kwargs):
        key = kind(sql)
        if key:
            pytest.fail("Source and vendor/supplier batches must each execute one multi-row statement")
        return await executemany(self, sql, params, **kwargs)

    async def counted_checkpoint(job, *, stage, current, total):
        if stage in checkpoints:
            checkpoints[stage].append((current, total))
        return await checkpoint(job, stage=stage, current=current, total=total)

    monkeypatch.setattr(AsyncCursor, "execute", counted_execute)
    monkeypatch.setattr(AsyncCursor, "executemany", counted_many)
    monkeypatch.setattr(vendor_supplier_jobs, "checkpoint_job", counted_checkpoint)
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                   "values('local','project-1','yes')")
                await conn.execute("update cloud_project_master set project_name='16970 Cypress Way' "
                                   "where project_id='project-1'")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                                   "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),"
                                   "('local','01-01-0010','Labor',3)")
                await conn.execute("insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                                   "values(1,'contracts','recalculate_contract_rollups',0)")
            rows = [{"record_key": f"speed_lark:request:medium-{index}", "request_no": f"20260908{index:04}",
                     "amount": "1", "flow_split_amount": "1", "payee": f"Supplier {index % 251}",
                     "status": "Approved", "flow_type": "Speed Lark", "desc_project": "16970 Cypress Way",
                     "desc_cost_code": "01-01-0010", "sw_project_addr": "16970 Cypress Way",
                     "sw_cost_code": "01-01-0010"} for index in range(count)]
            body = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
                                       client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=rows)
            started = time.perf_counter()
            imported = await repository.import_source(
                body, user=UserContext(user_id="source-terminal", role="super_admin"),
                impact=ImpactGraph().resolve("import", "source_rows"), operation_id=body.client_import_id,
                diagnostics_id="source-medium-terminal")
            assert imported.business_changed and imported.rows_imported == count
            expected = {"fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution",
                        "recalculate_supplier_rollups", "recalculate_project_rollups"}
            assert {job.job_type for job in imported.queued_jobs} == expected
            finished = await repository.run_queued_compute_jobs(max_jobs=5)
            assert finished.attempted == finished.completed == 5, finished.model_dump()
            assert {item.job_type for item in finished.items} == expected
            elapsed = time.perf_counter() - started

            def readback():
                versions = []
                for _ in range(2):
                    provider = PostgresReadModelProvider(postgres_dsn)
                    try:
                        assert provider.source_projection_coverage()["complete"]
                        summary = provider.financial_summary(project_ids=("project-1",), scope_key="project-1")
                        assert summary["metrics"]["dynamic_cost"] == count
                        payload, digest, revision, _ = provider.project_runtime_snapshot(
                            project_id="project-1", view_key="project_facts", metadata_only=False)
                        assert project_facts_content_hash(payload) == digest
                        scope = unpack_project_facts(payload, expected_hash=digest, expected_org_id="local",
                                                     expected_project_id="project-1")
                        assert len(scope["flows"]) == count
                        assert {row["record_key"] for row in scope["flows"]} == {row["record_key"] for row in rows}
                        versions.append((digest, revision))
                    finally:
                        provider.close()
                assert versions[0] == versions[1]
            await asyncio.to_thread(readback)
            for key, batches in writes.items():
                total = sum(batches)
                if key == "source_rows":
                    assert total == count and batches == [100, 100, 51]
                    continue
                assert total >= count
                assert checkpoints[key] == [(0, 1)] + [(current, total) for current in
                                                      [*range(100, total, 100), total]]
                assert batches == [min(100, total - start) for start in range(0, total, 100)]
            print({"source_rows": count, "actual_job_types": 5, "independent_readers": 2,
                   "import_and_compute_seconds": round(elapsed, 3)})
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_source_import_batch_write_preserves_identity_replay_and_later_batch_rollback(postgres_dsn, monkeypatch):
    from psycopg import AsyncCursor
    from psycopg.errors import NotNullViolation

    execute = AsyncCursor.execute
    batches, fail_second = [], False

    async def observed_execute(self, sql, params=None, **kwargs):
        nonlocal fail_second
        if "insert into source_transactions(" not in " ".join(str(sql).lower().split()):
            return await execute(self, sql, params, **kwargs)
        bound = list(params)
        assert len(bound) % 34 == 0 and str(sql).count("%s") == len(bound)
        batches.append(len(bound) // 34)
        if fail_second and len(batches) == 2:
            # Storage fails only after the real first 100 UPSERTs succeeded in
            # this transaction. Valid user input is unchanged by the test.
            bound[1] = None  # The stored source identity is NOT NULL.
        return await execute(self, sql, tuple(bound), **kwargs)

    monkeypatch.setattr(AsyncCursor, "execute", observed_execute)

    async def scenario():
        nonlocal fail_second
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="source-batch-replay", role="super_admin")
        tables = ("source_transactions", "business_revisions", "business_dependency_revisions",
                  "business_mutations", "source_import_batches", "business_source_metadata",
                  "cloud_source_import_versions", "business_source_snapshot_manifests",
                  "business_compute_jobs", "business_change_events")

        async def stored():
            async with repository._pool.connection() as conn:
                result = {}
                for table in tables:
                    row = await (await conn.execute(
                        f"select coalesce(jsonb_agg(to_jsonb(t) order by to_jsonb(t)::text),'[]'::jsonb) as value from {table} t"
                    )).fetchone()
                    result[table] = row["value"]
                return result

        async def commit(body):
            return await repository.import_source(body, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
                operation_id=body.client_import_id, diagnostics_id="source-batch-contract")

        try:
            rows = [{"record_key": f"speed_lark:request:batch-{index:03}", "request_no": f"20260910{index:04}",
                     "amount": "1.50", "flow_split_amount": "1.50", "payee": "  Source Payee  ",
                     "source_row": str(index), "source_sheet": "Raw Sheet", "imported_at": 11.5, "updated_at": 12.5,
                     "raw_json": {"source_text": f"原始-{index}", "nested": [False, None, "1.50"],
                                  "__lark_source_times": {"updated_at": "2026-09-10T01:00:00Z"}}}
                    for index in range(251)]
            # A later source version owns one parent before batch boundaries;
            # physical order alone no longer resolves conflicting Lark rows.
            rows += [{**rows[0], "amount": "2.50", "flow_split_amount": "2.50",
                "raw_json": {**rows[0]["raw_json"], "__lark_source_times": {"updated_at": "2026-09-10T02:00:00Z"}}},
                {"record_key": " "}]
            body = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
                client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=rows)
            first = await commit(body)
            assert batches == [100, 100, 51]
            assert first.rows_imported == 251 and first.revision == 1 and len(first.queued_jobs) == 5
            assert not first.source_conflicts
            baseline = await stored()
            sources = sorted(baseline["source_transactions"], key=lambda row: row["record_key"])
            assert len(sources) == 251
            assert sources[0]["amount"] == sources[0]["flow_split_amount"] == "2.50"
            for index, source in enumerate(sources):
                assert source["source_key"] == "speed_lark" and source["source_row"] == index
                assert source["payee"] == "Source Payee" and source["source_sheet"] == "Raw Sheet"
                assert source["imported_at"] == 11.5 and source["updated_at"] == 12.5
                assert source["raw_json"]["source_text"] == f"原始-{index}"
                assert source["raw_json"]["nested"] == [False, None, "1.50"]
            batches.clear()
            assert await commit(body) == first
            assert batches == [] and await stored() == baseline
            update_rows = [{**row, "amount": "3.50", "flow_split_amount": "3.50",
                "raw_json": {**row.get("raw_json", {}), "__lark_source_times": {"updated_at": "2026-09-10T03:00:00Z"}}}
                for row in rows]
            changed = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=1,
                client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=update_rows)
            fail_second = True
            with pytest.raises(NotNullViolation):
                await commit(changed)
            assert batches == [100, 100]
            assert await stored() == baseline, "A later batch error must roll back sources, revisions, audit, receipts and jobs"
            fail_second = False
            batches.clear()
            retried = await commit(changed)
            assert retried.revision == 2 and retried.rows_imported == 251 and len(retried.queued_jobs) == 5
            assert not retried.source_conflicts
            assert batches == [100, 100, 51]
            after = await stored()
            current = sorted(after["source_transactions"], key=lambda row: row["record_key"])
            assert [(row["source_key"], row["record_key"], row["source_record_id"]) for row in current] == [
                (row["source_key"], row["record_key"], row["source_record_id"]) for row in sources]
            assert all(row["amount"] == row["flow_split_amount"] == "3.50" for row in current)
            version_metadata = {"__lark_source_times", "__lark_source_versions", "__lark_identity_contract"}
            assert [{key: value for key, value in row["raw_json"].items() if key not in version_metadata}
                    for row in current] == [{key: value for key, value in row["raw_json"].items() if key not in version_metadata}
                                           for row in sources]
            assert all(row["raw_json"]["__lark_source_times"] == {"updated_at": "2026-09-10T03:00:00Z"} for row in current)
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("row_count", [1251, 30000])
def test_large_source_copy_matches_values_and_rolls_back_failed_or_cancelled_import(postgres_dsn, monkeypatch, row_count):
    import json

    from psycopg import AsyncCopy, AsyncCursor
    from psycopg.errors import NotNullViolation

    import business_api.postgres_repository as repository_module
    from business_api.postgres_bulk import _copy_source_import_rows, execute_values
    from business_api.postgres_pool import AsyncPostgresPool

    write_row = AsyncCopy.write_row
    cursor_copy = AsyncCursor.copy
    phase = "compare"
    copy_calls, comparisons = [], []
    cancel_entered = None

    def observed_copy(self, query, *args, **kwargs):
        assert str(query).startswith("copy pg_temp.costflow_source_import_stage (")
        copy_calls.append(phase)
        return cursor_copy(self, query, *args, **kwargs)

    async def observed_write(self, row):
        assert len(row) == 35
        if row[-1] == 1100:
            if phase == "storage_failure":
                row = (row[0], None, *row[2:])
            elif phase == "copy_failure":
                raise RuntimeError("synthetic source COPY interruption")
            elif phase == "cancel":
                cancel_entered.set()
                # Cancel at the COPY boundary itself: preparing a large source
                # is not part of this cancellation/rollback contract.
                asyncio.current_task().cancel()
                await asyncio.sleep(0)
        await write_row(self, row)

    async def compared_copy(cur, statement, rows):
        assert iter(rows) is rows, "The real import must pass a lazy normalization iterator"
        if phase != "compare":
            return await _copy_source_import_rows(cur, statement, rows)
        # Only this differential test materializes parameters to replay the
        # exact same values against the old writer in the same transaction.
        normalized = list(rows)
        assert len(normalized) == row_count
        await cur.execute("savepoint source_writer_reference")
        await execute_values(cur, statement, normalized, template="(" + ",".join(["%s"] * 34) + ",0,null)")
        await cur.execute("select * from source_transactions order by source_key,record_key")
        expected = await cur.fetchall()
        await cur.execute("rollback to savepoint source_writer_reference")
        await _copy_source_import_rows(cur, statement, iter(normalized))
        await cur.execute("select * from source_transactions order by source_key,record_key")
        actual = await cur.fetchall()
        assert actual == expected
        assert all(type(row[key]) is type(reference[key]) for row, reference in zip(actual, expected, strict=True)
                   for key in row)
        assert [json.dumps(row["raw_json"], sort_keys=True, ensure_ascii=False) for row in actual] == [
            json.dumps(row["raw_json"], sort_keys=True, ensure_ascii=False) for row in expected]
        await cur.execute("release savepoint source_writer_reference")
        comparisons.append(len(actual))

    monkeypatch.setattr(AsyncCursor, "copy", observed_copy)
    monkeypatch.setattr(AsyncCopy, "write_row", observed_write)
    monkeypatch.setattr(repository_module, "_copy_source_import_rows", compared_copy)

    async def scenario():
        nonlocal phase, cancel_entered
        # A leaked or unusable lease cannot be hidden by borrowing another
        # connection: every failure must return this single-slot pool cleanly.
        pool = AsyncPostgresPool(postgres_dsn, max_size=1)
        repository = PostgresBusinessRepository(postgres_dsn, connection_pool=pool)
        user = UserContext(user_id="source-stream-contract", role="super_admin")
        tables = ("source_transactions", "business_revisions", "business_dependency_revisions",
                  "business_mutations", "source_import_batches", "business_source_metadata",
                  "cloud_source_import_versions", "business_source_snapshot_manifests",
                  "business_compute_jobs", "business_change_events")

        async def stored():
            async with pool.connection() as conn:
                assert (await (await conn.execute("select to_regclass('pg_temp.costflow_source_import_stage') as stage")).fetchone())["stage"] is None
                result = {}
                for table in tables:
                    row = await (await conn.execute(
                        f"select coalesce(jsonb_agg(to_jsonb(t) order by to_jsonb(t)::text),'[]'::jsonb) as value from {table} t"
                    )).fetchone()
                    result[table] = row["value"]
                return result

        async def commit(body):
            return await repository.import_source(body, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
                operation_id=body.client_import_id, diagnostics_id="source-stream-contract")

        try:
            async with pool.connection() as conn:
                role = await (await conn.execute("select current_user as name,"
                    "(select relrowsecurity from pg_class where oid='source_transactions'::regclass) as rls")).fetchone()
                assert role == {"name": "costflow_business", "rls": True}
            rows = [{"record_key": f"speed_lark:request:copy-{index:05}", "request_no": f"20260910{index:05}",
                     "amount": "1.50", "flow_split_amount": "1.50", "payee": "  Source Payee  ",
                     "source_row": str(index), "source_sheet": "Raw Sheet", "imported_at": 11.5, "updated_at": 12.5,
                     "raw_json": {"source_text": f"原始-{index}\t\\\n", "nested": [False, None, "1.50"],
                                  "__lark_source_times": {"updated_at": "2026-09-10T01:00:00Z"}}}
                    for index in range(row_count)]
            rows[0]["source_row"] = None
            rows[1]["source_row"] = "not an integer"
            rows += [{**rows[0], "record_key": "  " + rows[0]["record_key"] + "  ",
                      "amount": "2.50", "flow_split_amount": "2.50",
                      "raw_json": {**rows[0]["raw_json"], "__lark_source_times": {"updated_at": "2026-09-10T02:00:00Z"}}}, {"record_key": " "}]
            body = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
                client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=rows)
            first = await commit(body)
            assert first.rows_imported == row_count and first.revision == 1 and len(first.queued_jobs) == 5
            assert copy_calls == ["compare"] and comparisons == [row_count]
            baseline = await stored()
            sources = sorted(baseline["source_transactions"], key=lambda row: row["record_key"])
            assert len(sources) == row_count and sources[0]["amount"] == "2.50"
            assert sources[0]["source_row"] is None and sources[1]["source_row"] is None
            assert all(row["payee"] == "Source Payee" and row["imported_at"] == 11.5 for row in sources)
            assert await commit(body) == first and await stored() == baseline
            assert copy_calls == ["compare"]
            unchanged = await commit(body.model_copy(update={"client_import_id": uuid.uuid4().hex, "base_revision": 1}))
            assert not unchanged.business_changed and unchanged.revision == 1
            assert copy_calls == ["compare"]
            baseline = await stored()
            assert sorted(baseline["source_transactions"], key=lambda row: row["record_key"]) == sources
            updated = [{**row, "amount": "3.50", "flow_split_amount": "3.50",
                "raw_json": {**row.get("raw_json", {}), "__lark_source_times": {"updated_at": "2026-09-10T03:00:00Z"}}}
                for row in rows]
            changed = body.model_copy(update={"client_import_id": uuid.uuid4().hex, "base_revision": 1, "rows": updated})
            for failed_phase, error in (("storage_failure", NotNullViolation), ("copy_failure", RuntimeError)):
                phase = failed_phase
                with pytest.raises(error):
                    await commit(changed)
                assert pool.metrics_snapshot().in_use == 0
                assert await stored() == baseline, "The entire failed source import must roll back"
            phase = "cancel"
            cancel_entered = asyncio.Event()
            pending = asyncio.create_task(commit(changed))
            try:
                with pytest.raises(asyncio.CancelledError):
                    await pending
                assert cancel_entered.is_set(), "Cancellation must occur inside COPY"
            finally:
                if not pending.done():
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
            assert pool.metrics_snapshot().in_use == 0
            assert await stored() == baseline
            phase = "compare"
            retried = await commit(changed)
            assert retried.revision == 2 and retried.rows_imported == row_count and len(retried.queued_jobs) == 5
            assert comparisons == [row_count, row_count]
            current = sorted((await stored())["source_transactions"], key=lambda row: row["record_key"])
            assert all(row["amount"] == row["flow_split_amount"] == "3.50" for row in current)
            assert [(row["source_key"], row["record_key"], row["source_record_id"]) for row in current] == [
                (row["source_key"], row["record_key"], row["source_record_id"]) for row in sources]
            version_metadata = {"__lark_source_times", "__lark_source_versions", "__lark_identity_contract"}
            assert [{key: value for key, value in row["raw_json"].items() if key not in version_metadata}
                    for row in current] == [{key: value for key, value in row["raw_json"].items() if key not in version_metadata}
                                           for row in sources]
            assert all(row["raw_json"]["__lark_source_times"] == {"updated_at": "2026-09-10T03:00:00Z"} for row in current)
        finally:
            await pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("precise", [False, True])
def test_unchanged_supplier_refresh_repairs_matching_payees_across_sources_without_flow(postgres_dsn, monkeypatch, precise):
    if precise:
        monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="supplier-repair", role="super_admin")

        async def read(sql, params=()):
            async with repository._pool.connection() as conn:
                return [dict(row) for row in await (await conn.execute(sql, params)).fetchall()]

        async def commit(source_key, row, revision):
            body = SourceImportRequest(source_kind="source_rows", source_key=source_key,
                base_revision=revision, client_import_id=uuid.uuid4().hex, import_mode="incremental", rows=[row])
            return await repository.import_source(body, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
                operation_id=body.client_import_id, diagnostics_id="supplier-repair")

        try:
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                   "values('local','project-1','yes')")
                await conn.execute("update cloud_project_master set project_name='16970 Cypress Way' where project_id='project-1'")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values"
                                   "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),('local','01-01-0010','Labor',3)")
                await conn.execute("insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                                   "values(1,'repair-contracts','recalculate_contract_rollups',0)")
            inputs = {}
            for source_key in ("speed_lark", "payment_lark"):
                row = {"record_key": f"{source_key}:request:repair", "request_no": "2026091101" if source_key == "speed_lark" else "2026091102",
                       "amount": "10", "flow_split_amount": "10", "payee": "Acme", "status": "Approved",
                       "flow_type": "Speed Lark" if source_key == "speed_lark" else "Payment - Project Expense (Hard Cost)",
                       "desc_project": "16970 Cypress Way", "desc_cost_code": "01-01-0010",
                       "sw_project_addr": "16970 Cypress Way", "sw_cost_code": "01-01-0010"}
                imported = await commit(source_key, row, 0)
                finished = await repository.run_queued_compute_jobs(max_jobs=5)
                assert finished.completed == 5 and not finished.failed, finished.model_dump()
                inputs[source_key] = (row, imported.revision)
            before_source = await read("select * from source_transactions order by source_key,record_key")
            before_leaves = await read("select * from business_flow_projection_leaf_rows order by source_key,record_key,row_id")
            before_flow = await read("select * from business_flow_projection_outputs order by output_revision")
            async with repository._pool.connection() as conn:
                await conn.execute("update cloud_vendor_master set is_deleted=1,revision=revision+1 where vendor_id='vendor-1'")
            dependency_before = await read("select * from business_dependency_revisions where scope_key='global'")
            row, revision = inputs["payment_lark"]
            repaired = await commit("payment_lark", row, revision)
            assert not repaired.business_changed and repaired.revision == revision
            assert [job.job_type for job in repaired.queued_jobs] == [
                "rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups"]
            if precise:
                scope = repaired.queued_jobs[0].request_scope
                assert scope["scope_version"] == 2 and scope["vendor_input_repair"] is True
                assert {row["source_key"] for row in scope["source_records"]} == {"speed_lark", "payment_lark"}
                assert len(scope["source_records"]) == 2
            else:
                assert repaired.queued_jobs[0].request_scope == {"source_records": []}
            assert all(not job.source_batch_id for job in repaired.queued_jobs)
            invalidated = await read("select source_key,recognition_schema_version from business_vendor_resolution_rows order by source_key")
            assert invalidated == [{"source_key": key, "recognition_schema_version": ""}
                                   for key in ("payment_lark", "speed_lark")]
            finished = await repository.run_queued_compute_jobs(max_jobs=3)
            assert finished.completed == 3 and not finished.failed, finished.model_dump()
            if precise:
                assert await read("select * from business_dependency_revisions where scope_key='global'") == dependency_before
                financial = await read("select project_ids from business_compute_jobs where operation_id=%s "
                    "and job_type in ('recalculate_supplier_rollups','recalculate_project_rollups')", (repaired.operation_id,))
                assert len(financial) == 2 and all(row["project_ids"] == ["project-1"] for row in financial)
            automatic = await read("select vendor_id from cloud_vendor_master where is_supplemental and is_deleted=0")
            assert len(automatic) == 1
            resolved = await read("select source_key,recognized_vendor_id from business_vendor_resolution_rows order by source_key")
            assert resolved == [{"source_key": key, "recognized_vendor_id": automatic[0]["vendor_id"]}
                                for key in ("payment_lark", "speed_lark")]
            assert await read("select * from source_transactions order by source_key,record_key") == before_source
            assert await read("select * from business_flow_projection_leaf_rows order by source_key,record_key,row_id") == before_leaves
            assert await read("select * from business_flow_projection_outputs order by output_revision") == before_flow
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("invalid", ["stale", "missing", "extra", "empty-with-batch", "nonempty-without-batch", "failed-flow", "scoped-guard", "exact-stale", "exact-missing", "exact-extra"])
def test_vendor_repair_rejects_unconsumed_or_incomplete_flow_before_output_writes(postgres_dsn, monkeypatch, invalid):
    from psycopg import AsyncCursor

    from business_api.vendor_supplier_jobs import rebuild_vendor_resolution
    from tests.test_project_analysis_outputs_postgres import _seed
    from tests.test_projection_project_concurrency_postgres import _queue_job

    exact = invalid.startswith("exact-")
    invalid = invalid.removeprefix("exact-")

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            execute = AsyncCursor.execute
            writes = []

            async def observed(cur, query, *args, **kwargs):
                sql = " ".join(str(query).lower().split())
                if (sql.startswith(("insert into business_vendor_resolution", "update business_vendor_resolution",
                                    "delete from business_vendor_resolution"))):
                    writes.append(sql)
                return await execute(cur, query, *args, **kwargs)

            monkeypatch.setattr(AsyncCursor, "execute", observed)
            job = {"job_id": uuid.uuid4().hex, "operation_id": uuid.uuid4().hex,
                   "job_type": "rebuild_vendor_resolution", "project_ids": [], "request_scope": {"source_records": []}}
            match = "current complete persisted flow coverage" if invalid in {"stale", "missing", "extra"} else "persisted flow projection"
            if invalid == "scoped-guard":
                match = "organization input guard"
            with pytest.raises(RuntimeError, match=match):
                async with repository._pool.connection() as conn:
                    if exact:
                        records = await (await conn.execute("select source_key,record_key from source_transactions "
                                                           "where record_key='published-1'")).fetchall()
                        job["request_scope"].update(scope_version=2, scope_kind="records", global_reason=None,
                            source_records=[dict(row) for row in records], write_project_ids=[],
                            comparison_project_ids=[], financial_scope_pending=True, vendor_input_repair=True)
                    if invalid == "stale":
                        # Only one sibling is stale: MAX/batch sampling cannot certify the record.
                        await conn.execute("update business_flow_projection_leaf_rows set source_batch_id='unconsumed' "
                                           "where row_id='published-1-0'")
                    elif invalid == "missing":
                        await conn.execute("delete from business_flow_projection_leaf_rows where record_key='published-1'")
                    elif invalid == "extra":
                        await conn.execute("update source_transactions set is_deleted=1 where record_key='published-1'")
                    elif invalid == "empty-with-batch":
                        job["source_batch_id"] = "a-real-import-requires-flow"
                    elif invalid == "nonempty-without-batch":
                        job["request_scope"]["source_records"] = [{"source_key": "ramp", "record_key": "published-1"}]
                    elif invalid == "scoped-guard":
                        job["project_ids"] = ["project-1"]
                    else:
                        await _queue_job(conn, job["operation_id"], [], status="dead", job_type="rebuild_split_rows")
                    async with conn.cursor() as cur:
                        await rebuild_vendor_resolution(cur, job)
            assert writes == [], "A repair must reject incomplete FLOW before deleting or publishing any resolution"
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["084"], indirect=True)
@pytest.mark.parametrize("change_kind", ["amount", "retire"])
def test_ramp_change_queues_only_resolved_financial_project(postgres_dsn, monkeypatch, change_kind):
    from tests.test_postgres_ramp_reconciliation import _bind_request, _request, _row

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="ramp-scope", role="super_admin")
        impact = ImpactGraph().resolve("import", "source_rows")
        try:
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) values "
                                   "('local','A','Project One'),('local','B','Project Two')")
                await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                   "values('local','A','yes'),('local','B','yes')")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                                   "('local','01-00-0000','General',1),('local','01-01-0010','Original',3)")
                await conn.execute("insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                                   "values(1,'ramp-contracts','recalculate_contract_rollups',0)")
            rows = []
            for index, project in enumerate(("Project One", "Project Two"), 1):
                row = _row(parent=str(index) * 64, fingerprint=str(index + 2) * 64)
                row.update(desc_project=project, sw_project_addr=project, sw_cost_code="01-01-0010",
                           payee="Vendor", flow_type="Ramp", status="Approved", flow_split_amount="10")
                row["canonical_fields"]["project"] = project
                rows.append(row)
            initial = await _bind_request(repository, _request(rows=rows, base_revision=0, key=uuid.uuid4().hex))
            imported = await repository.import_source(initial, user=user, impact=impact,
                operation_id=initial.client_import_id, diagnostics_id="ramp-seed")
            result = await repository.run_queued_compute_jobs(max_jobs=5)
            assert result.completed == 5, result.model_dump()
            async with repository._pool.connection() as conn:
                before = await (await conn.execute("select values,input_proof,input_hash from business_project_financial_snapshot_read "
                    "where project_id='B' order by output_revision desc limit 1")).fetchone()
                assert before is not None
                global_before = await (await conn.execute("select revision from business_dependency_revisions where scope_key='global'")).fetchall()
            changed = {**rows[0], "amount": "12", "flow_split_amount": "12",
                       "canonical_content_hash": "e" * 64,
                       "canonical_fields": {**rows[0]["canonical_fields"], "amount": "12"}}
            before_flow = await asyncio.to_thread(_complete_source_flow, postgres_dsn, user, "A")
            request = await _bind_request(repository, _request(rows=[changed, rows[1]] if change_kind == "amount" else [rows[1]],
                base_revision=imported.revision, key=uuid.uuid4().hex))
            from psycopg import AsyncCursor

            execute = AsyncCursor.execute
            async def fail_ramp_write(cursor, sql, params=None, **kwargs):
                statement = " ".join(str(sql).lower().split())
                if "insert into source_transactions(" in statement or "update source_transactions " in statement:
                    await execute(cursor, "select count(*) as count from business_source_flow_preparations")
                    assert (await cursor.fetchone())["count"] == 1
                    raise RuntimeError("Ramp storage failed after preparation")
                return await execute(cursor, sql, params, **kwargs)

            async def import_state():
                async with repository._pool.connection() as conn:
                    return {table: await (await conn.execute(f"select to_jsonb(t) as row from {table} t order by to_jsonb(t)::text")).fetchall()
                            for table in ("source_transactions", "business_mutations", "business_revisions", "business_compute_jobs",
                                          "business_change_events", "business_dependency_revisions", "business_source_flow_preparations")}
            before_failure = await import_state()
            with monkeypatch.context() as fault:
                fault.setattr(AsyncCursor, "execute", fail_ramp_write)
                with pytest.raises(RuntimeError, match="Ramp storage failed"):
                    await repository.import_source(request, user=user, impact=impact,
                        operation_id=request.client_import_id, diagnostics_id="ramp-fault")
            assert await import_state() == before_failure
            response = await repository.import_source(request, user=user, impact=impact,
                operation_id=request.client_import_id, diagnostics_id="ramp-change")
            async with repository._pool.connection() as conn:
                counts = await (await conn.execute("""select count(*) as archived_and_active,
                    count(v.record_key) as indexed, count(*) filter(where s.is_deleted=1) as archived
                    from source_transactions s left join business_vendor_resolution_rows v
                      using (org_id,source_key,record_key) where s.source_key='ramp'""")).fetchone()
                assert counts == {"archived_and_active": 2, "indexed": 1 if change_kind == "retire" else 2,
                                  "archived": int(change_kind == "retire")}
            import gzip
            import json

            async with repository._pool.connection() as conn:
                saved = await (await conn.execute("select audit_id,operation_id,content_hash,body_gzip from business_source_flow_preparations")).fetchall()
                assert len(saved) == 1 and saved[0]["operation_id"] == request.client_import_id
                prepared = json.loads(gzip.decompress(bytes(saved[0]["body_gzip"])))
                from business_api.source_flow_preparation import load_source_flow_preparation

                async with conn.cursor() as cur:
                    loaded = await load_source_flow_preparation(cur, org_id="local", operation_id=request.client_import_id,
                        audit_id=saved[0]["audit_id"])
                    assert loaded == prepared
                assert len(prepared["scopes"]) == 1 and len(prepared["images"]) == 1
                assert prepared["scopes"][0]["root"] == before_flow["payload"]["rows"].bucket_index.root
                old_row = list(before_flow["payload"]["rows"])[0]
                assert next(iter(prepared["images"].values()))["values"] == old_row["values"]
                from costflow.services.flow_bucket_hash import _hash, bucket_id

                assert _hash(next(iter(prepared["images"].values()))) == before_flow["payload"]["rows"].bucket_index.row_hashes(
                    bucket_id(old_row["row_key"]))[old_row["row_key"]]
            assert response.queued_jobs
            assert all(job.request_scope.get("scope_version") == 2 for job in response.queued_jobs)
            assert all(len(job.request_scope["source_records"]) == 1 for job in response.queued_jobs)
            result = await repository.run_queued_compute_jobs(max_jobs=5)
            assert result.completed == 5, result.model_dump()
            from business_api.dependency_scopes import lock_source_import_inputs
            from business_api.source_flow_preparation import read_source_flow_row_changes

            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await lock_source_import_inputs(cur, org_id="local")
                    await _assert_source_dependency_steps(cur, operation_id=request.client_import_id,
                        preparation=loaded, preparation_hash=saved[0]["content_hash"])
                    row_changes = await read_source_flow_row_changes(cur, preparation=loaded)
            assert len(row_changes) == 1
            delta = row_changes[prepared["scopes"][0]["scope_hash"]]
            assert len(delta["before_rows"]) == 1
            assert len(delta["upserts"]) == (1 if change_kind == "amount" else 0)
            assert delta["deletes"] == ([] if change_kind == "amount" else [old_row["row_key"]])
            async with repository._pool.connection() as conn:
                jobs = await (await conn.execute("select job_type,project_ids from business_compute_jobs where operation_id=%s",
                                                (request.client_import_id,))).fetchall()
                assert {row["job_type"]: row["project_ids"] for row in jobs} == {
                    "fingerprint_source_rows": [], "rebuild_split_rows": [], "rebuild_vendor_resolution": ["A"],
                    "recalculate_supplier_rollups": ["A"], "recalculate_project_rollups": ["A"]}
                after = await (await conn.execute("select values,input_proof,input_hash from business_project_financial_snapshot_read "
                    "where project_id='B' order by output_revision desc limit 1")).fetchone()
                assert after == before
                leaves = await (await conn.execute("select recognized_project_id,split_amount "
                    "from business_flow_projection_leaf_rows where is_leaf order by recognized_project_id")).fetchall()
                assert [(row["recognized_project_id"], float(row["split_amount"])) for row in leaves] == (
                    [("A", 12), ("B", 10)] if change_kind == "amount" else [("B", 10)])
                assert await (await conn.execute("select revision from business_dependency_revisions where scope_key='global'")).fetchall() == global_before
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_partial_inventory_reads_only_submitted_identities(postgres_dsn):
    from business_api.models import SourceInventoryItem, SourceInventoryRequest
    from business_api.source_import_changes import compare_source_inventory

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into source_transactions(source_key,record_key,amount) "
                        "select 'speed_lark','partial-'||n::text,'10' from generate_series(1,1000) n")
                    await cur.execute("insert into business_source_content_fingerprints "
                        "(org_id,source_key,record_key,schema_version,content_hash,source_xmin) "
                        "select org_id,source_key,record_key,'source.content.v1',repeat('a',64),xmin::text "
                        "from source_transactions where source_key='speed_lark'")
                    body = SourceInventoryRequest(source_key="speed_lark", base_revision=0,
                        import_mode="incremental", items=[SourceInventoryItem(record_key="partial-1", content_hash="a" * 64),
                            SourceInventoryItem(record_key="partial-2", content_hash="b" * 64),
                            SourceInventoryItem(record_key="new-record", content_hash="c" * 64)])

                    class ObservedCursor:
                        def __init__(self, cursor):
                            self.cursor = cursor
                            self.row_counts = []

                        async def execute(self, sql, params=()):
                            return await self.cursor.execute(sql, params)

                        async def fetchone(self):
                            return await self.cursor.fetchone()

                        async def fetchall(self):
                            rows = await self.cursor.fetchall()
                            self.row_counts.append(len(rows))
                            return rows

                    observed = ObservedCursor(cur)
                    partial = await compare_source_inventory(observed, body, org_id="local")
                    assert partial.upload_record_keys == ["new-record", "partial-2"]
                    assert partial.unchanged_count == 1 and partial.removed_record_keys == []
                    # Bounded original-form mismatch and parent-identity reads both
                    # return zero: these rows have no evidence cache or Request No.
                    assert observed.row_counts == [2, 2, 0, 0]
                    observed.row_counts.clear()
                    full = await compare_source_inventory(observed,
                        body.model_copy(update={"import_mode": "snapshot"}), org_id="local")
                    assert full.upload_record_keys == partial.upload_record_keys
                    assert full.unchanged_count == 1 and len(full.removed_record_keys) == 998
                    # A complete mirror also checks its missing keys for native-owned forms.
                    assert observed.row_counts == [1000, 1000, 0, 0, 0]
                    await conn.commit()
                    await cur.execute("update source_transactions set amount='11' where record_key='partial-1'")
                    stale = await compare_source_inventory(cur, body, org_id="local")
                    assert stale.upload_record_keys == ["new-record", "partial-1", "partial-2"]
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_resolved_source_publication_preserves_exact_work_counts(postgres_dsn, monkeypatch):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    _run_async(_refresh(postgres_dsn, "speed_lark", delta=True, expect_resolved_counts=True))


@pytest.mark.parametrize("postgres_dsn", ["084"], indirect=True)
@pytest.mark.parametrize("source_key", ["speed_lark", "payment_lark"])
def test_source_import_preserves_complete_flow_before_images(postgres_dsn, monkeypatch, source_key):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    _run_async(_refresh(postgres_dsn, source_key, delta=True, expect_resolved_counts=True, prepare_flow=True))


@pytest.mark.parametrize("postgres_dsn", ["084"], indirect=True)
@pytest.mark.parametrize("source_key", ["speed_lark", "payment_lark"])
@pytest.mark.parametrize("automatic", ["completion", "concurrent-recovery", "completion-sequence", "completion-prepared"])
def test_source_flow_first_publication_uses_existing_worker(postgres_dsn, monkeypatch, source_key, automatic):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    monkeypatch.delenv("BUSINESS_SOURCE_FLOW_DELTAS", raising=False)
    _run_async(_refresh(postgres_dsn, source_key, delta=True, expect_resolved_counts=True,
        prepare_flow=True, automatic=automatic))


def test_projection_work_counts_do_not_invent_unknown_financial_counts():
    from business_api.change_events import projection_completion_payload

    job = {"project_ids": ["A", "A"], "request_scope": {"scope_version": 2,
        "financial_scope_pending": False, "work_counts_version": 1, "comparison_project_ids": ["A", "B", "B"]}}
    assert projection_completion_payload(job, output_revision=1)["work_counts"] == {
        "write_project_count": 1, "comparison_project_count": 2}
    legacy = {**job, "request_scope": {key: value for key, value in job["request_scope"].items() if key != "work_counts_version"}}
    assert "work_counts" not in projection_completion_payload(legacy, output_revision=1)
    for pending in (True, None):
        job["request_scope"]["financial_scope_pending"] = pending
        assert "work_counts" not in projection_completion_payload(job, output_revision=1)
    job["request_scope"]["financial_scope_pending"] = False
    for invalid in (-1, True, "3"):
        job["request_scope"]["financial_changed_leaf_rows"] = invalid
        with pytest.raises(ValueError, match="financial change count"):
            projection_completion_payload(job, output_revision=1)
