"""Ledger accounting against the retained real PostgreSQL mutation fixture."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import asdict
from decimal import Decimal

import pytest

from business_api.impact import ImpactGraph
from business_api.models import MutationDryRunRequest, SourceImportRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_rollup_jobs import _load_p1_project_financial_facts
from business_api.repository import MutationRejected, RevisionConflict
from costflow.services.financial_ledger import (
    EXCLUDED,
    MATCHED,
    MISMATCH,
    RULE_VERSION,
    PaymentLine,
)
from costflow.services.off_process_cost import payment_id_for
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


async def _published_flows(repository, user, flows):
    """Create requested fixture leaves through import, recognition and workers.

    Tuples describe leaf allocations, not competing source versions. A shared
    number therefore has one synthetic parent with the declared allocation sum.
    """
    from business_api.authority_jobs import recalculate_contract_rollups

    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("update cloud_project_master set project_name='16970 Cypress Way' "
                              "where project_id='project-1'")
            await cur.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                              "values('local','project-1','yes')")
            await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                              "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),"
                              "('local','01-01-0010','Labor',3)")
            for index, name in enumerate(sorted({flow[2] for flow in flows})):
                await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values('local',%s,%s)",
                                  (f"ledger-recipient-{index}", name))
            await recalculate_contract_rollups(cur, {"job_id": uuid.uuid4().hex,
                                                     "project_ids": ["project-1"],
                                                     "job_type": "recalculate_contract_rollups"})
    parents = {}
    for flow in flows:
        parents.setdefault(flow[1], []).append(flow)
    rows = []
    for number, members in parents.items():
        key, _, payee, _ = members[0]
        rows.append({"record_key": key, "request_no": number, "payee": payee,
            "amount": str(sum(Decimal(item[3]) for item in members)),
            "flow_split_amount": " | ".join(item[3] for item in members), "status": "Approved",
            "flow_type": "Payment - Project Expense (Hard Cost)",
            "desc_project": " | ".join("16970 Cypress Way" for _ in members),
            "sw_project_addr": " | ".join("16970 Cypress Way" for _ in members),
            "desc_cost_code": "01-01-0010", "sw_cost_code": " | ".join("01-01-0010" for _ in members)})
    request = SourceImportRequest(source_kind="source_rows", source_key="payment_lark", base_revision=0,
        client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=rows)
    await repository.import_source(request, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
                                   operation_id=request.client_import_id, diagnostics_id="ledger-fixture")
    result = await repository.run_queued_compute_jobs(max_jobs=5)
    assert result.completed == 5, result.model_dump()
    from tests.test_master_edit_history_postgres import _commit

    leaves = {}
    for members in parents.values():
        async with repository._pool.connection() as conn:
            published = await (await conn.execute(
                "select record_key,record_id,row_id,output_revision from business_flow_projection_leaf_rows "
                "where source_key='payment_lark' and record_key=%s and is_leaf order by sort_order,row_id",
                (members[0][0],))).fetchall()
        assert len(published) == len(members)
        for member, leaf in zip(members, published, strict=True):
            leaves[member[0]] = dict(leaf)
            if member[2] != members[0][2]:
                # Different recipients are explicit leaf recognition, not two
                # conflicting source parents with the same Lark Request No.
                await _commit(repository, user, "split_row", leaf["row_id"], operation="update",
                    revision=leaf["output_revision"], payload={"project_id": "project-1",
                        "field_key": "recognized_vendor_name", "new_value": member[2]})
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed, jobs.model_dump()
    assert set(leaves) == {key for key, *_ in flows}
    return leaves


def test_ledger_atomic_cost_refund_replay_and_manual_delete_preservation(postgres_dsn):
    _run_async(_accounting_roundtrip(postgres_dsn))


def test_large_ledger_http_accounting_retains_auth_retry_and_atomic_capacity(postgres_dsn, monkeypatch):
    _run_async(_large_http_accounting(postgres_dsn, monkeypatch))


async def _large_http_accounting(dsn, monkeypatch):
    import httpx

    from business_api.app import create_app
    from business_api.auth import AuthError
    from costflow.services import financial_ledger_limits as limits
    from tests.test_business_api_contracts import FakeSessionChecker, _settings

    user = UserContext(user_id="ledger-http", role="super_admin", project_ids=["project-1"])

    class Auth:
        async def user_from_bearer(self, token):
            if token != "ledger-http":
                raise AuthError("invalid")
            return user

    repository = PostgresBusinessRepository(dsn)
    await _published_flows(repository, user, (("large-ledger", "001", "Recipient", "250"),))
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select count(*) as count from business_mutations")
            imported_mutation_count = (await cur.fetchone())["count"]
    checker = FakeSessionChecker()
    app = create_app(_settings(), auth_backend=Auth(), repository=repository, session_checker=checker)
    lines = [asdict(PaymentLine(uuid.uuid4().hex, "Payments", i + 1, "-1", flow_no="001", payee="Recipient",
                               other2="detail" * 900)) for i in range(250)]
    request = {"project_id": "project-1", "rule_version": RULE_VERSION, "currency": "USD", "currency_confirmed": True, "mode": "complete", "lines": lines}
    assert len(limits.encode_ledger_request(request)) > 1024 * 1024
    headers = {"Authorization": "Bearer ledger-http", "X-CostFlow-Actor-Session-Id": "session",
               "X-CostFlow-Client-Version": "2.2.6", "Idempotency-Key": "large-ledger-commit"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post("/financial-ledgers/preview", headers={key: value for key, value in headers.items()
                                                                     if key != "Authorization"}, json=request)).status_code == 401
        for currency, confirmed in ((None, True), ("USD", False), ("CAD", True)):
            rejected = await client.post("/financial-ledgers/preview", headers=headers,
                                        json={**request, "currency": currency, "currency_confirmed": confirmed})
            assert rejected.status_code == 400 and rejected.json()["code"] == "ledger_currency_required"
        preview = await client.post("/financial-ledgers/preview", headers=headers, json=request)
        assert preview.status_code == 200, preview.text
        preview = preview.json()
        assert not preview["blocked"]
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select count(*) as count from business_financial_ledgers")
                assert (await cur.fetchone())["count"] == 0  # Preview/closing without commit creates no accounting.
        command = {"operation": "upsert", "entity_type": "financial_ledger", "entity_id": "project-1",
                   "base_revision": preview["revision"], "client_mutation_id": headers["Idempotency-Key"],
                   "payload": {**preview["request"], "preview_hash": preview["preview_hash"]}}
        assert (await client.post("/mutations", headers=headers, json=command)).status_code == 413
        assert (await client.post("/financial-ledgers/commit", headers=headers,
                                  json={**command, "entity_type": "project_profile"})).status_code == 400
        missing_session = {key: value for key, value in headers.items() if key != "X-CostFlow-Actor-Session-Id"}
        assert (await client.post("/financial-ledgers/commit", headers=missing_session, json=command)).status_code == 400
        result = await client.post("/financial-ledgers/commit", headers=headers, json=command)
        assert result.status_code == 200, result.text
        replay = await client.post("/financial-ledgers/commit", headers=headers, json=command)
        assert replay.status_code == 200 and replay.json() == result.json()
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select count(*) as count from business_mutations")
                assert (await cur.fetchone())["count"] == imported_mutation_count + 1
                await cur.execute("select count(*) as count from cloud_off_process_cost")
                assert (await cur.fetchone())["count"] == 0  # All 250 payments match one flow, no duplicate costs.
                await cur.execute("select revision,jsonb_array_length(ledger_lines) as count from business_financial_ledgers")
                assert dict(await cur.fetchone()) == {"revision": 1, "count": 250}
        monkeypatch.setattr(limits, "MAX_LEDGER_ROWS", 250)
        over = {**request, "mode": "partial", "lines": [asdict(PaymentLine(uuid.uuid4().hex, "New", 1, "-1", payee="New"))]}
        overflow = await client.post("/financial-ledgers/preview", headers=headers, json=over)
        assert overflow.status_code == 400 and overflow.json()["code"] == "ledger_capacity_exceeded"
        checker.revoked = True
        assert (await client.post("/financial-ledgers/commit", headers=headers, json=command)).status_code == 401
    await repository._pool.close()


def test_ledger_matches_recipients_enables_excluded_and_partial_keeps_old_lines(postgres_dsn):
    _run_async(_flow_accounting(postgres_dsn))


def test_accounting_and_manual_edit_share_project_first_lock_order(postgres_dsn, monkeypatch):
    _run_async(_concurrent_accounting(postgres_dsn, monkeypatch))


async def _concurrent_accounting(dsn, monkeypatch):
    from business_api import financial_ledger_accounting as accounting

    repository = PostgresBusinessRepository(dsn)
    try:
        user = UserContext(user_id="ledger-editor", role="super_admin", project_ids=["project-1"])
        line = PaymentLine(str(uuid.uuid4()), "Payments", 3, "-100",
                           payee="Recipient", payment_date="2026-08-31")
        request = {"project_id": "project-1", "rule_version": RULE_VERSION, "currency": "USD", "currency_confirmed": True,
                   "mode": "complete", "lines": [asdict(line)]}

        async def commit(body):
            return await repository.commit_mutation(
                body, user=user, impact=ImpactGraph().resolve(body.operation, body.entity_type),
                operation_id="concurrent-accounting", diagnostics_id="ledger-test",
            )

        async def command(payload):
            preview = await repository.preview_financial_ledger(payload, user=user)
            assert not preview["blocked"]
            return MutationDryRunRequest(
                operation="upsert", entity_type="financial_ledger", entity_id="project-1",
                base_revision=preview["revision"], client_mutation_id=uuid.uuid4().hex,
                payload={**preview["request"], "preview_hash": preview["preview_hash"]},
            )

        await commit(await command(request))
        observer = await repository._pool.acquire()
        async with observer:
            async with observer.cursor() as cur:
                await cur.execute("select cost_id from business_financial_ledger_links where line_id=%s", (line.line_id,))
                cost_id = (await cur.fetchone())["cost_id"]
        update = await command({
            **request, "lines": [{**asdict(line), "raw_amount": "-120"}],
            "prior_links": {line.line_id: line.line_id},
        })
        manual = MutationDryRunRequest(
            operation="upsert", entity_type="off_process_cost", entity_id=cost_id,
            base_revision=1, field_key="amount", client_mutation_id=uuid.uuid4().hex,
            payload={"project_id": "project-1", "field_key": "amount", "new_value": "150"},
        )
        batch_ready, release_batch, manual_ready = asyncio.Event(), asyncio.Event(), asyncio.Event()
        apply_cost, lock_scope = accounting._apply_cost, accounting.lock_accounting_mutation_scope
        pids = {}

        async def pause_batch(cur, *args, **kwargs):
            batch_ready.set()
            await asyncio.wait_for(release_batch.wait(), timeout=5)
            return await apply_cost(cur, *args, **kwargs)

        async def observe_manual(cur, body, user):
            if body.entity_type == "off_process_cost":
                await cur.execute("select pg_backend_pid() as pid")
                pids["manual"] = (await cur.fetchone())["pid"]
                manual_ready.set()
            return await lock_scope(cur, body, user)

        monkeypatch.setattr(accounting, "_apply_cost", pause_batch)
        monkeypatch.setattr(accounting, "lock_accounting_mutation_scope", observe_manual)
        batch_task = asyncio.create_task(commit(update))
        manual_task = None
        try:
            await asyncio.wait_for(batch_ready.wait(), timeout=5)
            manual_task = asyncio.create_task(commit(manual))
            await asyncio.wait_for(manual_ready.wait(), timeout=5)
            # Observe a real PostgreSQL wait, not a guessed scheduling delay.
            observer = await repository._pool.acquire()
            async with observer:
                async with observer.cursor() as cur:
                    async with asyncio.timeout(5):
                        while True:
                            await cur.execute("select cardinality(pg_blocking_pids(%s)) as waiting", (pids["manual"],))
                            if (await cur.fetchone())["waiting"]:
                                break
                            await asyncio.sleep(0.01)
            release_batch.set()
            batch_result = await asyncio.wait_for(batch_task, timeout=5)
            with pytest.raises(RevisionConflict):
                await asyncio.wait_for(manual_task, timeout=5)
            assert await commit(update) == batch_result
            retried = manual.model_copy(update={"base_revision": 2, "client_mutation_id": uuid.uuid4().hex})
            assert (await commit(retried)).revision == 3
            observer = await repository._pool.acquire()
            async with observer:
                async with observer.cursor() as cur:
                    await cur.execute("select amount,revision from cloud_off_process_cost where id=%s", (cost_id,))
                    assert dict(await cur.fetchone()) == {"amount": "150", "revision": 3}
        finally:
            release_batch.set()
            for task in (batch_task, manual_task):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(*(task for task in (batch_task, manual_task) if task is not None),
                                 return_exceptions=True)
    finally:
        await repository._pool.close()


async def _flow_accounting(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        user = UserContext(user_id="ledger-editor", role="super_admin", project_ids=["project-1"])
        # Three recipients/flows: exact, mismatch, previously excluded.
        leaves = await _published_flows(repository, user, (
            ("flow-1", "001", "Alpha", "100"), ("flow-2", "001", "Beta", "100"),
            ("flow-3", "002", "Gamma", "100"),
        ))
        excluded_record_id = leaves["flow-3"]["record_id"]
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """insert into cell_state(record_id,"column",value,updated_at)
                values(%s,'include_in_dynamic','no',0)""", (excluded_record_id,),
                )
        lines = [PaymentLine(str(uuid.uuid4()), "Payments", index + 3, amount,
                             flow_no=number, payee=payee, payment_date="2026-08-31")
                 for index, (number, payee, amount) in enumerate(
                     (("001", "Alpha", "-100"), ("001", "Beta", "-80"), ("002", "Gamma", "-100")))]
        request = {"project_id": "project-1", "rule_version": RULE_VERSION, "currency": "USD", "currency_confirmed": True, "mode": "complete",
                   "lines": [asdict(line) for line in lines]}

        async def publish(payload):
            preview = await repository.preview_financial_ledger(payload, user=user)
            assert not preview["blocked"], preview["blocked"]
            body = MutationDryRunRequest(
                operation="upsert", entity_type="financial_ledger", entity_id="project-1",
                base_revision=preview["revision"], client_mutation_id=uuid.uuid4().hex,
                payload={**preview["request"], "preview_hash": preview["preview_hash"]},
            )
            result = await repository.commit_mutation(
                body, user=user, impact=ImpactGraph().resolve("upsert", "financial_ledger"),
                operation_id="ledger-test", diagnostics_id="ledger-test",
            )
            return preview, result

        preview, first = await publish(request)
        assert {item["status"] for item in preview["comparisons"]} == {MATCHED, MISMATCH, EXCLUDED}
        assert [change["kind"] for change in preview["changes"]] == ["include_flow"]
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("select value,revision from cell_state where record_id=%s", (excluded_record_id,))
                assert dict(await cur.fetchone()) == {"value": "yes", "revision": 2}
                await cur.execute("select count(*) as count from cloud_off_process_cost")
                assert (await cur.fetchone())["count"] == 0
                await cur.execute("select amount from source_transactions order by record_key")
                assert [Decimal(row["amount"]) for row in await cur.fetchall()] == [Decimal("200"), Decimal("100")]
        # Partial replacement of only Alpha retains Beta/Gamma and their annotations.
        replacement = {**asdict(lines[0]), "line_id": str(uuid.uuid4()), "row_number": 40}
        preview, second = await publish({
            **request, "mode": "partial", "lines": [replacement],
            "prior_links": {replacement["line_id"]: lines[0].line_id},
        })
        assert len(second.authoritative["ledger_lines"]) == 3
        assert [job.job_type for job in second.queued_jobs] == ["recalculate_project_rollups"]
        assert EXCLUDED in {item["status"] for item in preview["comparisons"]}
        assert second.revision == first.revision + 1
        # An unseen leaf edit between preview and commit invalidates the complete
        # batch; neither ledger revision nor its event may partially advance.
        current = {**request, "prior_links": {line.line_id: line.line_id for line in lines}}
        preview = await repository.preview_financial_ledger(current, user=user)
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                from business_api.vendor_supplier_jobs import rebuild_vendor_resolution

                await cur.execute("update business_flow_projection_leaf_rows set split_amount=101,"
                                  "output_revision=output_revision+1 where row_id=%s", (leaves["flow-1"]["row_id"],))
                await rebuild_vendor_resolution(cur, {"job_id": uuid.uuid4().hex, "source_key": "payment_lark",
                                                       "job_type": "rebuild_vendor_resolution"})
        stale = MutationDryRunRequest(
            operation="upsert", entity_type="financial_ledger", entity_id="project-1",
            base_revision=preview["revision"], client_mutation_id=uuid.uuid4().hex,
            payload={**preview["request"], "preview_hash": preview["preview_hash"]},
        )
        with pytest.raises(MutationRejected) as rejected:
            await repository.commit_mutation(
                stale, user=user, impact=ImpactGraph().resolve("upsert", "financial_ledger"),
                operation_id="stale-preview", diagnostics_id="ledger-test",
            )
        assert rejected.value.code == "ledger_preview_stale"
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("select revision from business_financial_ledgers where project_id='project-1'")
                assert (await cur.fetchone())["revision"] == 2
                await cur.execute("select count(*) as count from business_change_events where operation_id='stale-preview'")
                assert (await cur.fetchone())["count"] == 0

        # A complete replacement without Gamma is a missing payment, not authority
        # to revert an already accepted inclusion decision.
        preview, third = await publish({
            **request, "lines": [asdict(line) for line in lines[:2]],
            "prior_links": {line.line_id: line.line_id for line in lines[:2]},
        })
        assert [job.job_type for job in third.queued_jobs] == ["recalculate_project_rollups"]
        assert any(item["reason"] == "missing_payment_inclusion_preserved"
                   for item in preview["warnings"])
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("select value,revision from cell_state where record_id=%s", (excluded_record_id,))
                assert dict(await cur.fetchone()) == {"value": "yes", "revision": 2}
                await cur.execute("select retired from business_financial_ledger_flags where record_id=%s", (excluded_record_id,))
                assert not (await cur.fetchone())["retired"]
    finally:
        await repository._pool.close()


async def _accounting_roundtrip(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        user = UserContext(user_id="ledger-editor", role="super_admin", project_ids=["ledger-project"])
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "insert into cloud_project_master(org_id,project_id,project_name) values('local',%s,%s)",
                    ("ledger-project", "Ledger test"),
                )
        lines = [PaymentLine(
            line_id=str(uuid.uuid4()), sheet="Payments", row_number=index,
            raw_amount=amount, payee="Test vendor", payment_date="2026-08-31",
            ledger_type="Bank transfer",
        ) for index, amount in enumerate(("-100.00", "20.00"), 3)]
        request = {
            "project_id": "ledger-project", "mode": "complete", "rule_version": RULE_VERSION, "currency": "USD", "currency_confirmed": True,
            "lines": [asdict(line) for line in lines], "prior_links": {}, "decisions": {},
        }

        async def commit(body):
            return await repository.commit_mutation(
                body, user=user, impact=ImpactGraph().resolve(body.operation, body.entity_type),
                operation_id="ledger-test", diagnostics_id="ledger-test",
            )

        async def publish(payload):
            preview = await repository.preview_financial_ledger(payload, user=user)
            assert not preview["blocked"], preview["blocked"]
            body = MutationDryRunRequest(
                operation="upsert", entity_type="financial_ledger", entity_id="ledger-project",
                base_revision=preview["revision"], client_mutation_id=uuid.uuid4().hex,
                payload={**preview["request"], "preview_hash": preview["preview_hash"]},
            )
            return body, await commit(body)

        body, first = await publish(request)
        assert first.revision == 1
        assert len(first.queued_jobs) == 2
        assert await commit(body) == first
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("select sum(amount::numeric) as amount,count(*) as count from cloud_off_process_cost")
                assert dict(await cur.fetchone()) == {"amount": Decimal("80"), "count": 2}
                await cur.execute("select sum(amount) as amount,count(*) as count from cloud_off_process_payments")
                assert dict(await cur.fetchone()) == {"amount": Decimal("80"), "count": 2}
                facts, _, _, _ = await _load_p1_project_financial_facts(cur, ("ledger-project",))
                assert (facts["ledger-project"].incurred, facts["ledger-project"].paid,
                        facts["ledger-project"].dynamic) == (Decimal("80"),) * 3
                await cur.execute("select authoritative_result from business_change_events where audit_id=%s", (first.audit_id,))
                event = (await cur.fetchone())["authoritative_result"]
                assert set(event) == {"project_id", "revision", "version_id", "financial_changed", "invalidation"}
                assert event["invalidation"] == {"global": False, "project_ids": ["ledger-project"]}
                await cur.execute("select cost_id from business_financial_ledger_links where line_id=%s", (lines[0].line_id,))
                cost_id = (await cur.fetchone())["cost_id"]
        # Same explicit line identity produces no duplicate costs or recalculation.
        _, second = await publish({**request, "prior_links": {line.line_id: line.line_id for line in lines}})
        assert not second.queued_jobs
        # Recover a missing comparison publication: an unrelated empty v2 job
        # must not suppress the real project's refresh on an unchanged reimport.
        from tests.test_projection_project_concurrency_postgres import _queue_job

        async with repository._pool.connection() as conn:
            await conn.execute("update business_compute_jobs set status='succeeded' "
                               "where job_type='recalculate_project_rollups'")
            await _queue_job(conn, "unrelated-empty-v2", [], request_scope={
                "scope_version": 2, "scope_kind": "records", "write_project_ids": [],
                "comparison_project_ids": [], "global_reason": None,
            })
        _, recovered = await publish({**request, "prior_links": {line.line_id: line.line_id for line in lines}})
        assert [job.job_type for job in recovered.queued_jobs] == ["recalculate_project_rollups"]
        assert not recovered.authoritative["financial_changed"]
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select project_ids from business_compute_jobs where audit_id=%s",
                                  (recovered.audit_id,))
                assert [row["project_ids"] for row in await cur.fetchall()] == [["ledger-project"]]
        deletion = MutationDryRunRequest(
            operation="delete", entity_type="off_process_cost", entity_id=cost_id, base_revision=1,
            client_mutation_id=uuid.uuid4().hex, payload={"project_id": "ledger-project"},
        )
        await commit(deletion)
        _, third = await publish({**request, "prior_links": {line.line_id: line.line_id for line in lines}})
        assert any(item["reason"] == "manual_change_preserved"
                   for item in third.authoritative["import_context"]["warnings"])
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("select is_deleted,revision from cloud_off_process_cost where id=%s", (cost_id,))
                assert dict(await cur.fetchone()) == {"is_deleted": 1, "revision": 2}
                facts, _, _, _ = await _load_p1_project_financial_facts(cur, ("ledger-project",))
                assert (facts["ledger-project"].incurred, facts["ledger-project"].paid,
                        facts["ledger-project"].dynamic) == (Decimal("-20"),) * 3
                await cur.execute(
                    """select cost.off_process_cost_id,cost.id from cloud_off_process_cost cost
                join business_financial_ledger_links link on link.cost_id=cost.id
                where link.line_id=%s""", (lines[1].line_id,),
                )
                refund_cost = dict(await cur.fetchone())
        # A user-created payment is not represented by either of the automatic
        # link's revision tokens. It must still protect the entire parent object.
        payment_key = uuid.uuid4().hex
        payment_id = payment_id_for(refund_cost["off_process_cost_id"], payment_key)
        await commit(MutationDryRunRequest(
            operation="upsert", entity_type="off_process_payment", entity_id=payment_id,
            base_revision=0, client_mutation_id=payment_key,
            payload={"off_process_cost_id": str(refund_cost["off_process_cost_id"]),
                     "amount": "7", "paid_at": "2026-09-01", "idempotency_key": payment_key},
        ))
        _, fourth = await publish({
            **request, "lines": [asdict(lines[0])],
            "prior_links": {lines[0].line_id: lines[0].line_id},
        })
        assert any(item.get("line_id") == lines[1].line_id and item["reason"] == "manual_change_preserved"
                   for item in fourth.authoritative["import_context"]["warnings"])
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("select is_deleted from cloud_off_process_cost where id=%s", (refund_cost["id"],))
                assert (await cur.fetchone())["is_deleted"] == 0
                await cur.execute("select is_deleted from cloud_off_process_payments where payment_id=%s", (payment_id,))
                assert (await cur.fetchone())["is_deleted"] == 0
                facts, _, _, _ = await _load_p1_project_financial_facts(cur, ("ledger-project",))
                assert facts["ledger-project"].incurred == Decimal("-20")
                assert facts["ledger-project"].paid == Decimal("-13")
    finally:
        await repository._pool.close()
