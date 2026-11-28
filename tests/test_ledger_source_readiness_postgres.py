"""Accounting must never join current source identities to obsolete flow leaves."""

import uuid
from dataclasses import asdict

import httpx
import pytest

from business_api.app import create_app
from business_api.impact import ImpactGraph
from business_api.ledger_comparison_refresh import refresh_ledger_comparisons
from business_api.models import SourceImportRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.read_models import ReadModelUnavailable
from costflow.services.financial_ledger import RULE_VERSION, PaymentLine
from tests.test_business_api_contracts import FakeSessionChecker, _settings
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_projection_replay_postgres import _business_hashes

postgres_dsn = _postgres_dsn


def test_comparison_storage_writes_only_changed_rows(postgres_dsn):
    from business_api.ledger_projection import store_comparisons

    def row(identity, amount="10.00"):
        return {"row_kind": "flow", "row_id": identity, "status": "matched", "ledger_amount": amount,
                "flow_amount": amount, "line_refs": [], "project_names": ["Project"], "reason": ""}

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async def save(rows, project="project-1", revision=1):
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        return await store_comparisons(cur, org_id="local", project_id=project, revision=revision, rows=rows)

            async def physical():
                async with repository._pool.connection() as conn:
                    records = await (await conn.execute("select project_id,row_id,xmin::text as physical,is_deleted "
                        "from business_financial_ledger_comparisons")).fetchall()
                    return {(item["project_id"], item["row_id"]): (item["physical"], item["is_deleted"]) for item in records}

            original = [row("a"), row("b"), row("c")]
            await save(original)
            await save([row("peer")], "project-2")
            before = await physical()
            assert await save(original) == []
            assert await save(original, revision=2) == []
            assert await physical() == before
            changed = await save([row("a", "12.34"), row("c"), row("d")])
            assert {(item["action"], item["row_id"]) for item in changed} == {("upsert", "a"), ("delete", "b"), ("upsert", "d")}
            after = await physical()
            assert after[("project-1", "c")] == before[("project-1", "c")]
            assert after[("project-2", "peer")] == before[("project-2", "peer")]
            assert after[("project-1", "a")][0] != before[("project-1", "a")][0]
            assert after[("project-1", "b")][1] == 1
            restored = await save([row("a", "12.34"), row("b"), row("c"), row("d")])
            assert restored == [{"action": "upsert", "row_kind": "flow", "row_id": "b"}]
            assert (await physical())[("project-1", "b")][1] == 0
            with pytest.raises(ValueError, match="unique"):
                await save([row("a"), row("a")])
            deleted = await save([])
            assert len(deleted) == 4 and {item["action"] for item in deleted} == {"delete"}
            assert await save([]) == []
            assert (await physical())[("project-2", "peer")] == before[("project-2", "peer")]
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_comparison_refresh_waits_only_for_an_actual_financial_scope(postgres_dsn):
    from business_api.ledger_projection import comparison_published_or_pending
    from tests.test_projection_project_concurrency_postgres import _queue_job

    def scope(projects=(), *, kind="records", reason=None, **extra):
        return {"scope_version": 2, "scope_kind": kind, "write_project_ids": list(projects),
                "comparison_project_ids": [], "global_reason": reason, **extra}

    cases = [
        ("empty-v2", [], scope(), False),
        ("comparison-only", [], scope(comparison_project_ids=["project-1"]), False),
        ("pending-input", [], scope(financial_scope_pending=True, comparison_project_ids=["project-1"]), False),
        ("other-project", ["project-2"], scope(["project-2"]), False),
        ("this-project", ["project-1"], scope(["project-1"]), True),
        ("explicit-global", [], scope(kind="global", reason="shared_rule_change"), True),
        ("invalid-global", [], scope(kind="global"), False),
        ("foreign-org", ["project-1"], scope(["project-1"], org_id="other-org"), False),
        ("mismatched-write-set", ["project-1"], scope(["project-2"]), False),
        ("legacy-global", [], {}, True),
        ("legacy-records", [], {"source_records": []}, False),
        ("unsupported-version", [], scope(scope_version=3), False),
    ]

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                for name, projects, request, expected in cases:
                    await _queue_job(conn, name, projects, request_scope=request)
                    # A batch ID must not turn a v2 empty write set into global work.
                    await conn.execute("update business_compute_jobs set source_batch_id='source-batch' where job_id=%s", (name,))
                    async with conn.cursor() as cur:
                        actual = await comparison_published_or_pending(cur, org_id="local", project_id="project-1",
                                                                       content_hash="not-yet-published")
                    assert actual is expected, name
                    await conn.rollback()
        finally:
            await repository._pool.close()

    _run_async(scenario())


class _Auth:
    async def user_from_bearer(self, token):
        return UserContext(user_id=token, role="super_admin", project_ids=["project-1"])


async def _start(dsn):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="ledger-owner", role="super_admin")
    async with repository._pool.connection() as conn:
        from business_api.models import MutationDryRunRequest
        from business_api.postgres_mutations import apply_project_master_mutation

        # Seed through the retained row mutation so production OCC stays enabled.
        async with conn.cursor() as cur:
            await apply_project_master_mutation(cur, MutationDryRunRequest(
                operation="upsert", entity_type="project_master", entity_id="project-1",
                client_mutation_id=uuid.uuid4().hex, payload={"field_key": "project_info_project_name", "new_value": "16970 Cypress Way"}), user)
        await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values"
                           "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),('local','01-01-0010','Labor',3)")
        await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                           "values('local','project-1','yes')")
        from business_api.authority_jobs import recalculate_contract_rollups
        async with conn.cursor() as cur:
            await recalculate_contract_rollups(cur, {"job_id": uuid.uuid4().hex,
                "project_ids": ["project-1"], "job_type": "recalculate_contract_rollups"})
    row = {"record_key": "payment:one", "request_no": "FLOW-001", "amount": "100", "flow_split_amount": "100",
           "payee": "Acme", "status": "Approved", "flow_type": "Payment - Project Expense (Hard Cost)",
           "desc_project": "16970 Cypress Way", "sw_project_addr": "16970 Cypress Way",
           "desc_cost_code": "01-01-0010", "sw_cost_code": "01-01-0010",
           "desc_reason": "null", "desc_details": "[]",
           "raw_json": {"__lark_source_times": {"updated_at": "2026-09-01T00:00:00Z"}}}

    async def import_rows(rows, revision):
        request = SourceImportRequest(source_kind="source_rows", source_key="payment_lark", base_revision=revision,
                                      client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=rows)
        return await repository.import_source(request, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
            operation_id=request.client_import_id, diagnostics_id="ledger-input-readiness")

    first = await import_rows([row], 0)
    jobs = await repository.run_queued_compute_jobs(max_jobs=5)
    assert jobs.completed == 5, jobs.model_dump()
    app = create_app(_settings(), auth_backend=_Auth(), repository=repository, session_checker=FakeSessionChecker())
    headers = {"Authorization": "Bearer ledger-owner", "X-CostFlow-Client-Version": "2.3.0",
               "X-CostFlow-Actor-Session-Id": "ledger-session"}
    request = {"project_id": "project-1", "currency": "USD", "currency_confirmed": True,
               "rule_version": RULE_VERSION, "mode": "complete",
               "lines": [asdict(PaymentLine(uuid.uuid4().hex, "Payments", 2, "-100", flow_no="FLOW-001", payee="Acme"))]}
    return repository, app, headers, request, row, first, import_rows


_TABLES = ("business_financial_ledgers", "business_financial_ledger_links", "business_financial_ledger_flags",
           "business_financial_ledger_comparisons", "cloud_off_process_cost", "cell_state", "business_revisions",
           "business_dependency_revisions", "business_mutations", "business_change_events")


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_read_only_candidates_bind_complete_content_scope_and_reject_stale(postgres_dsn):
    async def scenario():
        repository, app, headers, request, row, first, import_rows = await _start(postgres_dsn)
        try:
            before = await _business_hashes(repository, (*_TABLES, "business_compute_jobs"))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post("/financial-ledgers/candidates", headers=headers, json=request)
                assert response.status_code == 200, response.text
                result = response.json()
                assert result["complete"] and len(result["rows"]) == 1
                assert result["groups"][0]["amount"] == "100.00"
                assert result["scope"]["project_id"] == "project-1"
                assert result["scope"]["user_id"] == "ledger-owner"
                assert result["read_scope"]["returned_leaf_count"] == 1
                peer = await client.post("/financial-ledgers/candidates", headers=headers, json=request)
                assert peer.json() == result
                assert await _business_hashes(repository, (*_TABLES, "business_compute_jobs")) == before
                stale = {**request, "candidate_revision": "wrong"}
                denied = await client.post("/financial-ledgers/candidates", headers=headers, json=stale)
                assert denied.status_code == 409 and denied.json()["code"] == "ledger_candidates_changed"
                rejected_preview = await client.post("/financial-ledgers/preview", headers=headers, json=stale)
                assert rejected_preview.status_code == 409 and rejected_preview.json()["code"] == "ledger_candidates_changed"
                current = {**request, "candidate_revision": result["candidate_revision"]}
                preview = await client.post("/financial-ledgers/preview", headers=headers, json=current)
                assert preview.status_code == 200 and not preview.json()["blocked"], preview.text
                invalid_choice = await client.post("/financial-ledgers/preview", headers=headers,
                    json={**current, "decisions": {request["lines"][0]["line_id"]: "unseen-candidate"}})
                assert invalid_choice.status_code == 409
                await import_rows([{**row, "amount": "150", "flow_split_amount": "150",
                    "raw_json": {"__lark_source_times": {"updated_at": "2026-09-02T00:00:00Z"}}}], first.revision)
                pending = await client.post("/financial-ledgers/candidates", headers=headers, json=request)
                assert pending.status_code == 409 and pending.json()["code"] == "ledger_projection_pending", pending.text
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed
                old = await client.post("/financial-ledgers/preview", headers=headers, json=current)
                assert old.status_code == 409 and old.json()["code"] == "ledger_candidates_changed", old.text
                commit = _command(preview.json())
                old = await client.post("/financial-ledgers/commit", headers={**headers, "Idempotency-Key": commit["client_mutation_id"]}, json=commit)
                assert old.status_code == 409, old.text
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_read_candidates_use_server_permissions_and_one_read_only_snapshot(postgres_dsn, monkeypatch):
    async def scenario():
        from business_api import financial_ledger_candidates as candidates
        repository, app, headers, request, row, first, import_rows = await _start(postgres_dsn)
        try:
            class Auth:
                user = UserContext(user_id="ledger-owner", role="viewer", project_ids=["project-1"])

                async def user_from_bearer(self, _token):
                    return self.user

            auth = Auth()
            app.state.auth_backend = auth
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                   "values('local','hidden','Hidden project')")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                body = {**request, "visible_project_ids": ["project-1", "hidden"]}
                response = await client.post("/financial-ledgers/candidates", headers=headers, json=body)
                assert response.status_code == 200, response.text
                original = response.json()
                assert original["scope"]["visible_project_ids"] == ["project-1"]
                denied = await client.post("/financial-ledgers/candidates", headers=headers,
                                           json={**body, "project_id": "hidden"})
                assert denied.status_code == 403
                auth.user = auth.user.model_copy(update={"project_ids": []})
                denied = await client.post("/financial-ledgers/candidates", headers=headers, json=body)
                assert denied.status_code == 403
                auth.user = auth.user.model_copy(update={"project_ids": ["project-1"]})
                read = candidates._load_flow_comparison_inputs

                async def concurrent_update(cur, **kwargs):
                    await cur.execute("show transaction_read_only")
                    assert (await cur.fetchone())["transaction_read_only"] == "on"
                    await cur.execute("show transaction_isolation")
                    assert (await cur.fetchone())["transaction_isolation"] == "repeatable read"
                    result = await read(cur, **kwargs)
                    await import_rows([{**row, "amount": "150", "flow_split_amount": "150",
                    "raw_json": {"__lark_source_times": {"updated_at": "2026-09-02T00:00:00Z"}}}], first.revision)
                    return result

                monkeypatch.setattr(candidates, "_load_flow_comparison_inputs", concurrent_update)
                stable = await client.post("/financial-ledgers/candidates", headers=headers, json=body)
                assert stable.status_code == 200, stable.text
                assert stable.json() == original, "Candidate rows and coverage must use one MVCC snapshot"
                monkeypatch.setattr(candidates, "_load_flow_comparison_inputs", read)
                changed = await client.post("/financial-ledgers/candidates", headers=headers,
                    json={**body, "candidate_revision": original["candidate_revision"]})
                assert changed.status_code == 409
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_read_candidates_require_published_proof_for_deleted_final_leaf(postgres_dsn):
    async def scenario():
        from business_api.models import MutationDryRunRequest

        repository, app, headers, request, _row, _first, _import_rows = await _start(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                leaf = await (await conn.execute("select row_id,output_revision from business_flow_projection_leaf_rows where is_leaf")).fetchone()
            command = MutationDryRunRequest(operation="delete", entity_type="split_row", entity_id=leaf["row_id"],
                revision_scope="row", expected_revision=leaf["output_revision"], client_mutation_id=uuid.uuid4().hex,
                payload={"row_id": leaf["row_id"], "project_id": "project-1"})
            await repository.commit_mutation(command, user=UserContext(user_id="ledger-owner", role="super_admin"),
                impact=ImpactGraph().resolve("delete", "split_row"), operation_id=command.client_mutation_id,
                diagnostics_id="ledger-zero-candidates")
            jobs = await repository.run_queued_compute_jobs(max_jobs=20)
            assert not jobs.failed
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post("/financial-ledgers/candidates", headers=headers, json=request)
                assert response.status_code == 200, response.text
                assert response.json()["complete"] and response.json()["rows"] == []
                assert response.json()["read_scope"]["source_record_count"] == 1
                async with repository._pool.connection() as conn:
                    await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                       "values('local','empty-peer','Empty peer')")
                other_scope = {**request, "project_id": "empty-peer", "lines": []}
                other = await client.post("/financial-ledgers/candidates", headers=headers, json=other_scope)
                assert other.status_code == 200 and other.json()["rows"] == [], other.text
                async with repository._pool.connection() as conn:
                    await conn.execute("update business_compute_jobs set output_detail=output_detail-'empty_source_records' "
                                       "where output_detail ? 'empty_source_records'")
                before = await _business_hashes(repository, (*_TABLES, "business_compute_jobs"))
                pending = await client.post("/financial-ledgers/candidates", headers=headers, json=request)
                assert pending.status_code == 409 and pending.json()["code"] == "ledger_projection_pending", pending.text
                unknown = await client.post("/financial-ledgers/candidates", headers=headers, json=other_scope)
                assert unknown.status_code == 409 and unknown.json()["code"] == "ledger_projection_pending", unknown.text
                assert await _business_hashes(repository, (*_TABLES, "business_compute_jobs")) == before
        finally:
            await repository._pool.close()
    _run_async(scenario())


def _command(preview):
    return {"operation": "upsert", "entity_type": "financial_ledger", "entity_id": "project-1",
            "base_revision": preview["revision"], "client_mutation_id": uuid.uuid4().hex,
            "payload": {**preview["request"], "preview_hash": preview["preview_hash"]}}


@pytest.mark.parametrize("terminal", ["failed", "dead", "cancelled", "cancelling"])
def test_unpublished_source_blocks_ledger_preview_commit_without_drift(postgres_dsn, terminal):
    async def scenario():
        repository, app, headers, request, row, first, import_rows = await _start(postgres_dsn)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                preview = await client.post("/financial-ledgers/preview", headers=headers, json=request)
                assert preview.status_code == 200, preview.text
                old = preview.json()
                initial = _command(old)
                saved = await client.post("/financial-ledgers/commit", headers={**headers, "Idempotency-Key": initial["client_mutation_id"]}, json=initial)
                assert saved.status_code == 200, saved.text
                published = await repository.run_queued_compute_jobs(max_jobs=5)
                assert published.items and all(item.status == "succeeded" for item in published.items), published
                old = (await client.post("/financial-ledgers/preview", headers=headers, json=request)).json()
                changed = await import_rows([{**row, "amount": "150", "flow_split_amount": "150",
                    "raw_json": {"__lark_source_times": {"updated_at": "2026-09-02T00:00:00Z"}}}], first.revision)
                ids = [job.job_id for job in changed.queued_jobs]
                async with repository._pool.connection() as conn:
                    await conn.execute("update business_compute_jobs set status=%s where job_id=any(%s::text[])", (terminal, ids))
                    leaf = await (await conn.execute("select sum(split_amount) as amount from business_flow_projection_leaf_rows where is_leaf")).fetchone()
                    assert leaf["amount"] == 100  # Preserve the actual preceding worker output.
                before = await _business_hashes(repository, _TABLES)
                pending = await client.post("/financial-ledgers/preview", headers=headers, json=request)
                assert pending.status_code == 409 and pending.json()["code"] == "ledger_projection_pending", pending.text
                command = _command(old)
                rejected = await client.post("/financial-ledgers/commit", headers={**headers, "Idempotency-Key": command["client_mutation_id"]}, json=command)
                assert rejected.status_code == 409 and rejected.json()["code"] == "ledger_projection_pending", rejected.text
                with pytest.raises(ReadModelUnavailable, match="complete Flow publication"):
                    async with repository._pool.connection() as conn:
                        async with conn.cursor() as cur:
                            await refresh_ledger_comparisons(cur, {"job_id": uuid.uuid4().hex,
                                "job_type": "recalculate_project_rollups", "project_ids": ["project-1"],
                                "request_scope": {"source_records": [], "candidate_change": False}})
                assert await _business_hashes(repository, _TABLES) == before
                if terminal == "dead":
                    # A later genuine import/worker supersedes failed history;
                    # the failed receipts themselves are never rewritten.
                    await import_rows([{**row, "amount": "160", "flow_split_amount": "160",
                    "raw_json": {"__lark_source_times": {"updated_at": "2026-09-03T00:00:00Z"}}}], changed.revision)
                else:
                    async with repository._pool.connection() as conn:
                        await conn.execute("update business_compute_jobs set status='queued',not_before=now(),cancel_requested_at=null "
                                           "where job_id=any(%s::text[])", (ids,))
                recovered = await repository.run_queued_compute_jobs(max_jobs=5)
                assert recovered.completed == 5, recovered.model_dump()
                ready = await client.post("/financial-ledgers/preview", headers=headers, json=request)
                assert ready.status_code == 200, ready.text
                assert ready.json()["comparisons"][0]["flow_amount"] == ("160.00" if terminal == "dead" else "150.00")
        finally:
            await repository._pool.close()
    _run_async(scenario())


def test_prepared_commit_rechecks_job_readiness_without_business_version_change(postgres_dsn, monkeypatch):
    async def scenario():
        from business_api import financial_ledger_accounting as accounting

        repository, app, headers, request, _row, first, _import_rows = await _start(postgres_dsn)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                preview = await client.post("/financial-ledgers/preview", headers=headers, json=request)
                assert preview.status_code == 200, preview.text
                command = _command(preview.json())
                before = await _business_hashes(repository, _TABLES)
                original = accounting.prepare_repository_accounting

                async def prepared_then_failed(*args, **kwargs):
                    prepared = await original(*args, **kwargs)
                    target = next(job.job_id for job in first.queued_jobs if job.job_type == "rebuild_split_rows")
                    async with repository._pool.connection() as conn:
                        await conn.execute("update business_compute_jobs set status='failed' where job_id=%s", (target,))
                    return prepared

                monkeypatch.setattr(accounting, "prepare_repository_accounting", prepared_then_failed)
                rejected = await client.post("/financial-ledgers/commit", headers={**headers, "Idempotency-Key": command["client_mutation_id"]}, json=command)
                assert rejected.status_code == 409 and rejected.json()["code"] == "ledger_projection_pending", rejected.text
                assert await _business_hashes(repository, _TABLES) == before
        finally:
            await repository._pool.close()
    _run_async(scenario())


async def _peer(repository, *, project_id="peer", source_key="payment_lark", flow_no="PEER", projected=True, payee="Acme", failed_job=True):
    from psycopg.types.json import Jsonb

    from business_api.authority_jobs import fingerprint_source_rows
    from business_api.flow_projection_jobs import rebuild_flow_projection
    from business_api.vendor_supplier_jobs import rebuild_vendor_resolution
    from tests.test_projection_project_concurrency_postgres import _queue_job

    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            if project_id:
                await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local',%s,'Peer property')", (project_id,))
            await cur.execute("insert into source_transactions(source_key,record_key,request_no,payee,amount,flow_split_amount,"
                              "flow_type,status,desc_project,sw_project_addr,desc_cost_code,sw_cost_code) "
                              "values(%s,'peer-source',%s,%s,'20','20',%s,'Approved',%s,%s,'01-01-0010','01-01-0010')",
                              (source_key, flow_no, payee, "Ramp" if source_key == "ramp" else "Payment - Project Expense (Hard Cost)",
                               "Peer property" if project_id else "", "Peer property" if project_id else ""))
            refs = [{"source_key": source_key, "record_key": "peer-source"}]
            projects = [project_id] if project_id else []
            if projected:
                await fingerprint_source_rows(cur, {"job_id": uuid.uuid4().hex, "source_key": source_key})
                await rebuild_flow_projection(cur, {"job_id": uuid.uuid4().hex, "job_type": "rebuild_split_rows",
                    "source_key": source_key, "project_ids": projects, "request_scope": {"source_records": refs}})
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            if projected:
                await rebuild_vendor_resolution(cur, {"job_id": uuid.uuid4().hex, "job_type": "rebuild_vendor_resolution"})
            if not failed_job:
                return None
            target = uuid.uuid4().hex
            await _queue_job(conn, target, projects, status="dead")
            await cur.execute("update business_compute_jobs set job_type='rebuild_split_rows',source_key=%s,"
                              "request_scope=%s where job_id=%s", (source_key, Jsonb({"source_records": refs}), target))
    return target


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_ramp_candidate_query_uses_the_same_decimal_rounding_as_comparison(postgres_dsn):
    async def scenario():
        from decimal import Decimal

        from costflow.services.financial_ledger import money

        repository, app, headers, request, _row, _first, _import_rows = await _start(postgres_dsn)
        try:
            await _peer(repository, source_key="ramp", flow_no="", failed_job=False)
            request["lines"][0].update(ledger_type="Ramp", flow_no="")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                for amount in ("0.005", "0.015", "-0.005", "-0.015", "12.345", "12.355"):
                    async with repository._pool.connection() as conn:
                        await conn.execute("update business_flow_projection_leaf_rows set split_amount=%s "
                                           "where source_key='ramp' and is_leaf", (Decimal(amount),))
                    request["lines"][0]["raw_amount"] = str(-Decimal(amount))
                    response = await client.post("/financial-ledgers/candidates", headers=headers, json=request)
                    assert response.status_code == 200, response.text
                    ramps = [group for group in response.json()["groups"] if group["source_key"] == "ramp"]
                    assert len(ramps) == 1 and Decimal(ramps[0]["amount"]) == money(amount), (amount, response.json())
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("domain", ["cross_project", "no_project", "ramp", "no_leaf", "unrelated"])
def test_ledger_candidate_coverage_includes_missing_and_foreign_records_only_when_relevant(postgres_dsn, domain):
    async def scenario():
        repository, app, headers, request, _row, _first, _import_rows = await _start(postgres_dsn)
        try:
            await _peer(repository, project_id="peer" if domain in {"cross_project", "unrelated"} else "",
                        source_key="ramp" if domain == "ramp" else "payment_lark",
                        flow_no="PEER" if domain == "unrelated" else "FLOW-001", projected=domain != "no_leaf")
            if domain == "ramp":
                request["lines"][0].update(flow_no="", ledger_type="Ramp")
            before = await _business_hashes(repository, _TABLES)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post("/financial-ledgers/preview", headers=headers, json=request)
                assert response.status_code == (200 if domain == "unrelated" else 409), response.text
                if domain != "unrelated":
                    assert response.json()["code"] == "ledger_projection_pending"
            assert await _business_hashes(repository, _TABLES) == before
        finally:
            await repository._pool.close()
    _run_async(scenario())


def test_unrelated_failed_source_cannot_publish_a_new_supplier_alias(postgres_dsn):
    async def scenario():
        repository, app, headers, request, _row, _first, _import_rows = await _start(postgres_dsn)
        try:
            from business_api.financial_ledger_accounting import _load_alias_rows

            raw_payee = " \t\u00a0aCME\u00a0\r\n "
            await _peer(repository, payee=raw_payee)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    aliases = await _load_alias_rows(cur, org_id="local")
                    assert any(row["payee"] == "aCME" and row["recognized_vendor_id"] for row in aliases), aliases
                    await cur.execute("select payee from source_transactions where record_key='peer-source'")
                    assert (await cur.fetchone())["payee"] == raw_payee
                    assert all(set(row) == {"payee", "recognized_vendor_name", "recognized_vendor_id"} for row in aliases)
                record = await (await conn.execute("select record_id from business_flow_projection_leaf_rows "
                    "where record_key='peer-source' and is_leaf limit 1")).fetchone()
                await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                                   "values('local','replacement-vendor','Replacement Supplier')")
            override = {"operation": "upsert", "entity_type": "vendor_resolution_override",
                        "entity_id": str(record["record_id"]), "expected_revision": 0,
                        "client_mutation_id": uuid.uuid4().hex,
                        "payload": {"record_id": record["record_id"], "source_key": "payment_lark",
                                    "record_key": "peer-source", "project_id": "peer", "project_ids": ["peer"],
                                    "field_key": "recognized_vendor_name", "new_value": "Replacement Supplier"}}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                saved = await client.post("/mutations", headers={**headers, "Idempotency-Key": override["client_mutation_id"]}, json=override)
                assert saved.status_code == 200, saved.text
            async with repository._pool.connection() as conn:
                await conn.execute("update business_compute_jobs set status='failed' where operation_id="
                                   "(select operation_id from business_mutations where client_mutation_id=%s)",
                                   (override["client_mutation_id"],))
                async with conn.cursor() as cur:
                    published_aliases = await _load_alias_rows(cur, org_id="local")
                    assert published_aliases == aliases, "An unpublished manual override cannot change published alias identity"
                # The failed source replacement has a new raw name; the
                # published vendor still identifies the previous Acme input.
                await conn.execute("update source_transactions set payee='Unrelated new alias',source_batch_id='unpublished-peer' "
                                   "where record_key='peer-source'")
            request["lines"][0]["payee"] = "Unrelated new alias"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post("/financial-ledgers/preview", headers=headers, json=request)
                assert response.status_code == 200, response.text
                result = response.json()
                assert "unrelated new alias" not in result["aliases"]
                assert all(item["status"] != "matched" for item in result["comparisons"])
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_private_decisions_revalidate_real_independent_candidate_generations(postgres_dsn):
    from copy import deepcopy
    from decimal import Decimal

    from costflow.services.financial_ledger_candidates import verify_candidates
    from costflow.services.financial_ledger_decisions import make_decision, refresh_candidates
    async def scenario():
        repository, app, headers, request, row, first, import_rows = await _start(postgres_dsn)
        try:
            other = {**row, "record_key": "payment:other", "request_no": "OTHER", "amount": "20", "flow_split_amount": "20"}
            second = await import_rows([row, other], first.revision)
            jobs = await repository.run_queued_compute_jobs(max_jobs=10)
            assert not jobs.failed
            other_id, absent_id = uuid.uuid4().hex, uuid.uuid4().hex
            request["lines"].extend([asdict(PaymentLine(other_id, "Payments", 3, "-20", flow_no="OTHER", payee="Acme")),
                                     asdict(PaymentLine(absent_id, "Payments", 4, "-8", flow_no="ABSENT", payee="Acme"))])
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as first_client, \
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as peer:
                async def read_pair():
                    before = await _business_hashes(repository, (*_TABLES, "business_compute_jobs"))
                    a = await first_client.post("/financial-ledgers/candidates", headers=headers, json=request)
                    b = await peer.post("/financial-ledgers/candidates", headers={**headers, "X-CostFlow-Actor-Session-Id": "independent-peer"}, json=request)
                    assert a.status_code == b.status_code == 200, (a.text, b.text)
                    assert a.json() == b.json()
                    verify_candidates(a.json(), request, org_id="local", user_id="ledger-owner", project_id="project-1")
                    assert await _business_hashes(repository, (*_TABLES, "business_compute_jobs")) == before
                    return a.json()
                initial = await read_pair()
                draft = refresh_candidates({**request, "previous_lines": []}, initial)
                choices = []
                for line in request["lines"][:2]:
                    leaf = next(r for r in initial["rows"] if r["request_no"] == line["flow_no"])
                    choices.append(make_decision(draft, line_ids=[line["line_id"]], leaf_ids=[leaf["row_id"]],
                        allocations=[{"leaf_id": leaf["row_id"], "project_id": "project-1", "amount": str(-Decimal(line["raw_amount"]))}]))
                choices.append(make_decision(draft, line_ids=[absent_id], action="no_match"))
                draft["match_decisions"] = choices
                third = await import_rows([row, {**other, "amount": "25", "flow_split_amount": "25",
                    "raw_json": {"__lark_source_times": {"updated_at": "2026-09-02T00:00:00Z"}}}], second.revision)
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed
                next_value = await read_pair()
                assert next_value["candidate_revision"] != initial["candidate_revision"]
                refreshed = refresh_candidates(draft, next_value)
                assert [d["status"] for d in refreshed["match_decisions"]] == ["confirmed", "needs_review", "confirmed"], refreshed["match_decisions"]
                # New same-parent leaves change the matching membership; a
                # formerly absent flow invalidates no-match without erasing it.
                competing_leaves = {**row, "amount": "200", "flow_split_amount": "100 | 100",
                    "sw_project_addr": "16970 Cypress Way | 16970 Cypress Way",
                    "desc_project": "16970 Cypress Way | 16970 Cypress Way",
                    "sw_cost_code": "01-01-0010 | 01-01-0010",
                    "raw_json": {"__lark_source_times": {"updated_at": "2026-09-02T00:00:00Z"}}}
                absent = {**row, "record_key": "payment:absent", "request_no": "ABSENT", "amount": "8", "flow_split_amount": "8"}
                await import_rows([competing_leaves, {**other, "amount": "25", "flow_split_amount": "25",
                    "raw_json": {"__lark_source_times": {"updated_at": "2026-09-02T00:00:00Z"}}}, absent], third.revision)
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed
                final = refresh_candidates(refreshed, await read_pair())
                assert all(d["status"] == "needs_review" for d in final["match_decisions"])
                assert final["match_decisions"][0]["allocations"] == choices[0]["allocations"]
                # Private decisions must not silently enter the old preview or
                # mutation endpoint, even if a caller bypasses the Qt guard.
                clean = await first_client.post("/financial-ledgers/preview", headers=headers, json=request)
                assert clean.status_code == 200, clean.text
                before = await _business_hashes(repository, (*_TABLES, "business_compute_jobs"))
                for field in ("match_decisions", "decisions"):
                    payload = {**request, field: choices if field == "match_decisions" else {"private": choices[0]}}
                    rejected = await first_client.post("/financial-ledgers/preview", headers=headers, json=payload)
                    assert rejected.status_code == 409 and rejected.json()["code"] == "ledger_decisions_not_supported", rejected.text
                command = _command(clean.json())
                command["payload"]["match_decisions"] = deepcopy(choices)
                rejected = await first_client.post("/financial-ledgers/commit", headers={**headers, "Idempotency-Key": command["client_mutation_id"]}, json=command)
                assert rejected.status_code == 409 and rejected.json()["code"] == "ledger_decisions_not_supported", rejected.text
                assert await _business_hashes(repository, (*_TABLES, "business_compute_jobs")) == before
        finally:
            await repository._pool.close()
    _run_async(scenario())
