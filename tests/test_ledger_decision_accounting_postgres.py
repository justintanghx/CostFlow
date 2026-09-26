"""Versioned decisions through the existing PostgreSQL preview/commit path."""
import json
import uuid
from copy import deepcopy
from dataclasses import asdict
from decimal import Decimal

import httpx
import pytest

from costflow.services.financial_ledger import PaymentLine
from costflow.services.financial_ledger_decisions import make_decision, refresh_candidates
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_ledger_source_readiness_postgres import _TABLES, _command, _start
from tests.test_projection_replay_postgres import _business_hashes

postgres_dsn = _postgres_dsn


async def _decision_payload(client, headers, request, *, action="confirm", basis="ledger", custom=None):
    response = await client.post("/financial-ledgers/candidates", headers=headers, json=request)
    assert response.status_code == 200, response.text
    value = response.json()
    draft = refresh_candidates(request, value)
    leaves = [row for row in value["rows"] if row["recognized_project_id"] == request["project_id"]] if action == "confirm" else []
    total = (sum((Decimal(row["split_amount"]) for row in leaves), Decimal(0)) if basis == "recognized" else
             Decimal(custom) if basis == "custom" else -sum((Decimal(line["raw_amount"]) for line in request["lines"]), Decimal(0)))
    allocations = [{"leaf_id": row["row_id"], "project_id": request["project_id"], "amount": str(total)} for row in leaves]
    decision = make_decision(draft, line_ids=[line["line_id"] for line in request["lines"]],
        leaf_ids=[row["row_id"] for row in leaves], action=action, cost_basis=basis,
        allocations=allocations, custom_amount=custom)
    return {**request, "decision_protocol": "ledger_decisions.v1", "match_decisions": [decision], "candidate_revision": value["candidate_revision"]}


async def _preview_commit(client, headers, payload):
    response = await client.post("/financial-ledgers/preview", headers=headers, json=payload)
    assert response.status_code == 200 and not response.json()["blocked"], response.text
    preview = response.json()
    command = _command(preview)
    response = await client.post("/financial-ledgers/commit", headers={**headers, "Idempotency-Key": command["client_mutation_id"]}, json=command)
    assert response.status_code == 200, response.text
    return preview, response.json()


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_versioned_leaf_preview_commit_replay_and_shared_financial_result(postgres_dsn):
    async def scenario():
        repository, app, headers, request, _row, _first, _imports = await _start(postgres_dsn)
        try:
            request["lines"][0]["raw_amount"] = "-120"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post("/financial-ledgers/candidates", headers=headers, json=request)
                assert response.status_code == 200, response.text
                candidates = response.json()
                draft = refresh_candidates(request, candidates)
                leaf = candidates["rows"][0]["row_id"]
                draft["match_decisions"] = [make_decision(draft, line_ids=[request["lines"][0]["line_id"]],
                    leaf_ids=[leaf], allocations=[{"leaf_id": leaf, "project_id": "project-1", "amount": "120"}])]
                payload = {**request, "decision_protocol": "ledger_decisions.v1", "match_decisions": draft["match_decisions"],
                    "candidate_revision": candidates["candidate_revision"]}
                tables = (*_TABLES, "split_rows", "business_compute_jobs", "business_edit_history")
                before = await _business_hashes(repository, tables)
                response = await client.post("/financial-ledgers/preview", headers=headers, json=payload)
                assert response.status_code == 200, response.text
                preview = response.json()
                assert not preview["blocked"], preview
                assert Decimal(preview["financial_impact"]["after"]["project-1"]["paid"]) == 120
                assert await _business_hashes(repository, tables) == before
                tampered = deepcopy(payload)
                tampered["match_decisions"][0]["allocations"][0]["amount"] = "1"
                bad = await client.post("/financial-ledgers/preview", headers=headers, json=tampered)
                assert bad.status_code == 409, bad.text
                assert await _business_hashes(repository, tables) == before
                command = _command(preview)
                commit_headers = {**headers, "Idempotency-Key": command["client_mutation_id"]}
                response = await client.post("/financial-ledgers/commit", headers=commit_headers, json=command)
                assert response.status_code == 200, response.text
                receipt = response.json()
                replay = await client.post("/financial-ledgers/commit", headers=commit_headers, json=command)
                assert replay.json() == receipt
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed, jobs.model_dump()
                cold = await client.post("/financial-ledgers/candidates", headers=headers, json=request)
                assert cold.status_code == 200, cold.text
                assert Decimal(cold.json()["rows"][0]["split_amount"]) == 120
                async with repository._pool.connection() as conn:
                    from business_api.project_rollup_jobs import _load_p1_project_financial_facts
                    async with conn.cursor() as cur:
                        facts = (await _load_p1_project_financial_facts(cur, ("project-1",)))[0]["project-1"]
                    assert facts.paid == 120
                    ledger = await (await conn.execute("select import_context from business_financial_ledgers where project_id='project-1'")).fetchone()
                    assert ledger["import_context"]["match_decisions"][0]["cost_amount"] == "120.00"
                    raw = await (await conn.execute("select amount from source_transactions where record_key='payment:one'")).fetchone()
                    assert Decimal(raw["amount"]) == 100
                    annotation = await (await conn.execute("select status,flow_amount from business_financial_ledger_comparisons where row_id=%s and is_deleted=0", (leaf,))).fetchone()
                    assert annotation["status"] == "matched" and annotation["flow_amount"] == 120, annotation
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
@pytest.mark.parametrize("basis,raw,custom,expected", [("recognized", "-120", None, "100"), ("custom", "-120", "125.43", "125.43"), ("ledger", "20", None, "-20")])
def test_selected_basis_and_refund_use_exact_shared_calculation(postgres_dsn, basis, raw, custom, expected):
    async def scenario():
        repository, app, headers, request, *_ = await _start(postgres_dsn)
        try:
            request["lines"][0]["raw_amount"] = raw
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                payload = await _decision_payload(client, headers, request, basis=basis, custom=custom)
                preview, _receipt = await _preview_commit(client, headers, payload)
                assert Decimal(preview["financial_impact"]["after"]["project-1"]["paid"]) == Decimal(expected)
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed, jobs.model_dump()
                cold = await client.post("/financial-ledgers/candidates", headers=headers, json=request)
                assert cold.status_code == 200, cold.text
                assert Decimal(cold.json()["rows"][0]["split_amount"]) == Decimal(expected)
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_grouped_new_cost_keeps_refund_children_and_authoritative_readback(postgres_dsn):
    async def scenario():
        repository, app, headers, request, *_ = await _start(postgres_dsn)
        try:
            request["lines"] = [asdict(PaymentLine(uuid.uuid4().hex, "Bank", i + 2, amount,
                ledger_type="Bank", raw_cost_code="01-01-0010", payment_date="2026-09-01", payee="New Recipient"))
                for i, amount in enumerate(("-100", "20"))]
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                payload = await _decision_payload(client, headers, request, action="no_match", basis="custom", custom="90")
                preview, receipt = await _preview_commit(client, headers, payload)
                assert Decimal(preview["financial_impact"]["after"]["project-1"]["incurred"]) == 190
                assert Decimal(preview["financial_impact"]["after"]["project-1"]["paid"]) == 180
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed, jobs.model_dump()
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as peer:
                    read = await peer.post("/financial-ledgers/read", headers={**headers, "X-CostFlow-Actor-Session-Id": "peer"}, json={"project_id": "project-1"})
                    assert read.status_code == 200, read.text
                    assert read.json()["revision"] == receipt["revision"]
                    assert read.json()["lines"] == json.loads(json.dumps(request["lines"]))
                    assert read.json()["import_context"]["match_decisions"][0]["cost_amount"] == "90.00"
                async with repository._pool.connection() as conn:
                    costs = await (await conn.execute("select amount from cloud_off_process_cost where is_deleted=0")).fetchall()
                    payments = await (await conn.execute("select amount from cloud_off_process_payments where is_deleted=0 order by amount")).fetchall()
                    assert len(costs) == 1 and Decimal(costs[0]["amount"]) == 90
                    assert [p["amount"] for p in payments] == [Decimal(-20), Decimal(100)]
                # Removing a refund changes the grouped parent, never deletes
                # the parent still linked to the remaining payment.
                request["previous_lines"] = request["lines"]
                request["lines"] = request["lines"][:1]
                request["prior_links"] = {line["line_id"]: line["line_id"] for line in request["lines"]}
                payload = await _decision_payload(client, headers, request, action="no_match")
                await _preview_commit(client, headers, payload)
                async with repository._pool.connection() as conn:
                    costs = await (await conn.execute("select amount from cloud_off_process_cost where is_deleted=0")).fetchall()
                    assert len(costs) == 1 and Decimal(costs[0]["amount"]) == 100
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed, jobs.model_dump()
                from business_api.models import UserContext
                from tests.test_master_edit_history_postgres import _commit

                async with repository._pool.connection() as conn:
                    cost = await (await conn.execute("select id,revision from cloud_off_process_cost where is_deleted=0")).fetchone()
                await _commit(repository, UserContext(user_id="manual-editor", role="super_admin"), "off_process_cost", cost["id"],
                    revision=cost["revision"], payload={"project_id": "project-1", "field_key": "amount", "new_value": "111"})
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed, jobs.model_dump()
                payload = await _decision_payload(client, headers, request, action="no_match")
                before = await _business_hashes(repository, (*_TABLES, "cloud_off_process_payments"))
                response = await client.post("/financial-ledgers/preview", headers=headers, json=payload)
                assert response.status_code == 200 and response.json()["blocked"], response.text
                assert response.json()["blocked"][0]["reason"] == "manual_change_requires_review"
                assert await _business_hashes(repository, (*_TABLES, "cloud_off_process_payments")) == before
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_decision_stale_unrelated_change_and_atomic_failure(postgres_dsn, monkeypatch):
    async def scenario():
        from business_api import postgres_mutations
        from business_api.models import UserContext
        from business_api.repository import MutationRejected
        from tests.test_master_edit_history_postgres import _commit
        repository, app, headers, request, row, first, import_rows = await _start(postgres_dsn)
        try:
            request["lines"][0]["raw_amount"] = "-120"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                payload = await _decision_payload(client, headers, request)
                # A source without a matching number cannot invalidate this intent.
                extra = {**row, "record_key": "payment:unrelated", "request_no": "UNRELATED"}
                await import_rows([row, extra], first.revision)
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed
                response = await client.post("/financial-ledgers/preview", headers=headers, json=payload)
                assert response.status_code == 200 and not response.json()["blocked"], response.text
                preview = response.json()
                command = _command(preview)
                tables = (*_TABLES, "split_rows", "cloud_off_process_payments", "business_compute_jobs", "business_edit_history")
                before = await _business_hashes(repository, tables)
                original = postgres_mutations.apply_split_row_mutation
                async def fail_after_write(cur, body, user):
                    await original(cur, body, user)
                    raise MutationRejected(409, "injected_accounting_failure", "injected after real leaf write")
                with monkeypatch.context() as patch:
                    patch.setattr(postgres_mutations, "apply_split_row_mutation", fail_after_write)
                    rejected = await client.post("/financial-ledgers/commit", headers={**headers, "Idempotency-Key": command["client_mutation_id"]}, json=command)
                    assert rejected.status_code == 409 and rejected.json()["code"] == "injected_accounting_failure", rejected.text
                assert await _business_hashes(repository, tables) == before
                # Real concurrent leaf edit after preview must reject that batch.
                leaf = payload["match_decisions"][0]["leaf_ids"][0]
                expected = payload["match_decisions"][0]["expected_leaf_revisions"][leaf]["output_revision"]
                await _commit(repository, UserContext(user_id="other-editor", role="super_admin"), "split_row", leaf,
                    operation="update", revision=expected,
                    payload={"project_id": "project-1", "field_key": "split_amount", "new_value": "105"})
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed
                before = await _business_hashes(repository, tables)
                rejected = await client.post("/financial-ledgers/commit", headers={**headers, "Idempotency-Key": command["client_mutation_id"]}, json=command)
                assert rejected.status_code == 409, rejected.text
                assert await _business_hashes(repository, tables) == before
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_protocol_authorization_tamper_and_idempotent_payload_binding(postgres_dsn):
    async def scenario():
        from business_api.models import UserContext
        repository, app, headers, request, *_ = await _start(postgres_dsn)
        try:
            class Auth:
                user = UserContext(user_id="ledger-owner", role="super_admin", project_ids=["project-1"])
                async def user_from_bearer(self, _token):
                    return self.user
            auth = Auth()
            app.state.auth_backend = auth
            request["lines"][0]["raw_amount"] = "-120"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                payload = await _decision_payload(client, headers, request)
                tables = (*_TABLES, "split_rows", "business_compute_jobs", "business_edit_history")
                before = await _business_hashes(repository, tables)
                for change in ({"decision_protocol": "future.v9"}, {"decision_protocol": None},
                        {"match_decisions": [{**payload["match_decisions"][0], "status": "needs_review"}]},
                        {"match_decisions": [{**payload["match_decisions"][0], "leaf_ids": ["foreign-leaf"]}]}):
                    bad = await client.post("/financial-ledgers/preview", headers=headers, json={**payload, **change})
                    assert bad.status_code in {400, 409}, bad.text
                from costflow.services.financial_ledger_decisions import _intent_hash

                fractional = deepcopy(payload)
                fractional["match_decisions"][0]["cost_amount"] = "120.001"
                fractional["match_decisions"][0]["intent_hash"] = _intent_hash(fractional["match_decisions"][0])
                bad = await client.post("/financial-ledgers/preview", headers=headers, json=fractional)
                assert bad.status_code == 409, bad.text
                auth.user = auth.user.model_copy(update={"role": "guest"})
                for endpoint in ("preview", "read"):
                    denied = await client.post("/financial-ledgers/" + endpoint, headers=headers, json=payload)
                    assert denied.status_code == 403, denied.text
                auth.user = auth.user.model_copy(update={"role": "editor", "project_ids": []})
                denied = await client.post("/financial-ledgers/read", headers=headers, json={"project_id": "project-1"})
                assert denied.status_code == 403, denied.text
                assert await _business_hashes(repository, tables) == before
                auth.user = auth.user.model_copy(update={"role": "super_admin", "project_ids": ["project-1"]})
                preview, receipt = await _preview_commit(client, headers, payload)
                command = _command(preview)
                command["client_mutation_id"] = receipt["authoritative"]["version_id"]
                # The lost-response caller retains the exact command from preview.
                headers2 = {**headers, "Idempotency-Key": command["client_mutation_id"]}
                exact = await client.post("/financial-ledgers/commit", headers=headers2, json=command)
                assert exact.status_code == 200 and exact.json() == receipt, exact.text
                command["payload"]["lines"][0]["raw_amount"] = "-121"
                before = await _business_hashes(repository, tables)
                changed = await client.post("/financial-ledgers/commit", headers=headers2, json=command)
                assert changed.status_code == 409, changed.text
                assert await _business_hashes(repository, tables) == before
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_multi_leaf_reinclude_preserves_cross_project_sibling_and_history(postgres_dsn):
    async def scenario():
        from business_api.models import UserContext
        from tests.test_master_edit_history_postgres import _commit
        repository, app, headers, request, row, first, import_rows = await _start(postgres_dsn)
        actor = UserContext(user_id="ledger-owner", role="super_admin")
        try:
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','peer','Peer Project')")
                await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values('local','peer-vendor','Peer Recipient')")
            # One Lark parent, two local leaves and one cross-project sibling.
            shared = {**row, "amount": "130", "flow_split_amount": "60 | 40 | 30",
                      "sw_project_addr": "16970 Cypress Way | Peer Project | 16970 Cypress Way",
                      "desc_project": "16970 Cypress Way | Peer Project | 16970 Cypress Way",
                      "sw_cost_code": "01-01-0010 | 01-01-0010 | 01-01-0010",
                      "raw_json": {"__lark_source_times": {"updated_at": "2026-09-02T00:00:00Z"}}}
            await import_rows([shared], first.revision)
            jobs = await repository.run_queued_compute_jobs(max_jobs=10)
            assert not jobs.failed
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                value = (await client.post("/financial-ledgers/candidates", headers=headers, json=request)).json()
                local = [r for r in value["rows"] if r["recognized_project_id"] == "project-1"]
                async with repository._pool.connection() as conn:
                    foreign = await (await conn.execute("select * from business_flow_projection_leaf_rows where is_leaf and recognized_project_id='peer'")).fetchall()
                assert len(local) == 2 and len(foreign) == 1, value
                for selected, field, new in ((local[0], "include_in_dynamic", "no"),
                                            (foreign[0], "recognized_vendor_name", "Peer Recipient")):
                    await _commit(repository, actor, "split_row", selected["row_id"], operation="update",
                        revision=selected["output_revision"], payload={"project_id": selected["recognized_project_id"], "field_key": field, "new_value": new})
                    jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                    assert not jobs.failed, jobs.model_dump()
                async with repository._pool.connection() as conn:
                    peer_before = await (await conn.execute("select * from split_rows where recognized_project_id='peer' order by row_id")).fetchall()
                    raw_before = await (await conn.execute("select * from source_transactions order by record_key")).fetchall()
                request["lines"][0]["raw_amount"] = "-120"
                response = await client.post("/financial-ledgers/candidates", headers=headers, json=request)
                assert response.status_code == 200, response.text
                value = response.json()
                rows = {r["row_id"]: r for r in value["rows"]}
                assert rows[local[0]["row_id"]]["include_in_dynamic"] == "no"
                peer_request = {**request, "project_id": "peer"}
                peer_candidates = (await client.post("/financial-ledgers/candidates", headers=headers, json=peer_request)).json()
                assert peer_candidates["rows"][0]["recognized_vendor_name"] == "Peer Recipient"
                draft = refresh_candidates(request, value)
                decision = make_decision(draft, line_ids=[request["lines"][0]["line_id"]], leaf_ids=[r["row_id"] for r in local],
                    allocations=[{"leaf_id": r["row_id"], "project_id": "project-1", "amount": amount}
                                 for r, amount in zip(local, ("70.01", "49.99"), strict=True)])
                payload = {**request, "decision_protocol": "ledger_decisions.v1", "match_decisions": [decision]}
                preview, receipt = await _preview_commit(client, headers, payload)
                assert Decimal(preview["financial_impact"]["after"]["project-1"]["paid"]) == 120
                assert all(job["request_scope"]["write_project_ids"] == ["project-1"] for job in receipt["queued_jobs"])
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed, jobs.model_dump()
                cold = (await client.post("/financial-ledgers/candidates", headers=headers, json=request)).json()
                current = {r["row_id"]: r for r in cold["rows"]}
                for r, amount in zip(local, ("70.01", "49.99"), strict=True):
                    assert Decimal(current[r["row_id"]]["split_amount"]) == Decimal(amount)
                    assert current[r["row_id"]]["include_in_dynamic"] == "yes"
                async with repository._pool.connection() as conn:
                    assert await (await conn.execute("select * from split_rows where recognized_project_id='peer' order by row_id")).fetchall() == peer_before
                    assert await (await conn.execute("select * from source_transactions order by record_key")).fetchall() == raw_before
                history = await repository.edit_history(user=actor)
                assert history["undo"][0]["edit_count"] == 3, history
                from tests.test_edit_history_postgres import _move

                await _move(repository, actor, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed, jobs.model_dump()
                cold = (await client.post("/financial-ledgers/candidates", headers=headers, json=request)).json()
                restored = {r["row_id"]: r for r in cold["rows"]}
                for r in local:
                    assert Decimal(restored[r["row_id"]]["split_amount"]) == Decimal(r["split_amount"])
                assert restored[local[0]["row_id"]]["include_in_dynamic"] == "no"
                async with repository._pool.connection() as conn:
                    assert await (await conn.execute("select * from split_rows where recognized_project_id='peer' order by row_id")).fetchall() == peer_before
                    annotation = await (await conn.execute("select status from business_financial_ledger_comparisons where row_id=%s and is_deleted=0", (local[0]["row_id"],))).fetchone()
                    assert annotation["status"] == "pending_confirmation"
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
@pytest.mark.parametrize("manual", [False, True], ids=["contract-floor", "manual-incurred-pending"])
def test_preview_uses_contract_and_manual_locks_then_matches_publication(postgres_dsn, manual):
    async def scenario():
        from business_api.authority_jobs import recalculate_contract_rollups
        from business_api.project_rollup_jobs import _load_p1_project_financial_facts
        repository, app, headers, request, *_ = await _start(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_name,contract_amount,award_status) "
                    "values('ledger-contract','local','project-1','Signed',1000,'已中标')")
                await conn.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id,scope_cost_code,split_amount) "
                    "values('ledger-contract-line','local','ledger-contract','project-1','01-01-0010',1000)")
                await conn.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json) "
                    "select 'local',row_id,'[\"ledger-contract\"]' from business_flow_projection_leaf_rows where is_leaf")
                if manual:
                    await conn.execute("insert into cloud_cost_code_overrides(org_id,project_id,cost_code,field_key,override_value) values "
                        "('local','project-1','01-00-0000','incurred_manual','275'),"
                        "('local','project-1','01-00-0000','unincurred','33')")
                async with conn.cursor() as cur:
                    await recalculate_contract_rollups(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"], "job_type": "recalculate_contract_rollups"})
            request["lines"][0]["raw_amount"] = "-120"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                payload = await _decision_payload(client, headers, request)
                preview, _ = await _preview_commit(client, headers, payload)
                after = preview["financial_impact"]["after"]["project-1"]
                assert Decimal(after["incurred"]) == (275 if manual else 1000)
                assert Decimal(after["paid"]) == 120
                if manual:
                    assert Decimal(after["pending"]) == 33
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed, jobs.model_dump()
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        facts = (await _load_p1_project_financial_facts(cur, ("project-1",)))[0]["project-1"]
                assert json.loads(json.dumps(asdict(facts), default=str)) == after
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_concurrent_preview_commit_keeps_one_project_result(postgres_dsn, monkeypatch):
    async def scenario():
        import asyncio

        from business_api import financial_ledger_accounting as accounting
        repository, app, headers, request, *_ = await _start(postgres_dsn)
        try:
            request["lines"][0]["raw_amount"] = "-120"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                payload = await _decision_payload(client, headers, request)
                preview = (await client.post("/financial-ledgers/preview", headers=headers, json=payload)).json()
                first, second = _command(preview), _command(preview)
                prepared, resume = asyncio.Event(), asyncio.Event()
                prepare = accounting.prepare_repository_accounting
                calls = 0
                async def paused(*args, **kwargs):
                    nonlocal calls
                    calls += 1
                    index = calls
                    value = await prepare(*args, **kwargs)
                    if index == 1:
                        prepared.set()
                        await resume.wait()
                    return value
                with monkeypatch.context() as patch:
                    patch.setattr(accounting, "prepare_repository_accounting", paused)
                    task = asyncio.create_task(client.post("/financial-ledgers/commit", headers={**headers, "Idempotency-Key": first["client_mutation_id"]}, json=first))
                    try:
                        await asyncio.wait_for(prepared.wait(), 5)
                        winner = await client.post("/financial-ledgers/commit", headers={**headers, "Idempotency-Key": second["client_mutation_id"]}, json=second)
                        assert winner.status_code == 200, winner.text
                        before = await _business_hashes(repository, (*_TABLES, "split_rows", "business_edit_history", "business_compute_jobs"))
                    finally:
                        resume.set()
                    loser = await task
                    assert loser.status_code == 409, loser.text
                assert await _business_hashes(repository, (*_TABLES, "split_rows", "business_edit_history", "business_compute_jobs")) == before
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
@pytest.mark.parametrize("assigned", [True, False], ids=["foreign-project", "unassigned"])
def test_explicit_foreign_cost_warns_without_changing_foreign_flow(postgres_dsn, assigned):
    async def scenario():
        repository, app, headers, request, row, first, import_rows = await _start(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','peer','Peer Project')")
            foreign = {**row, "record_key": "peer-flow", "request_no": "FOREIGN", "amount": "50", "flow_split_amount": "50",
                       "sw_project_addr": "Peer Project" if assigned else "Unrecognized Project", "desc_project": "Peer Project" if assigned else "Unrecognized Project"}
            await import_rows([row, foreign], first.revision)
            jobs = await repository.run_queued_compute_jobs(max_jobs=10)
            assert not jobs.failed
            request["lines"][0].update(flow_no="FOREIGN", raw_amount="-70", ledger_type="Bank", payment_date="2026-09-01", raw_cost_code="01-01-0010")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post("/financial-ledgers/candidates", headers=headers, json=request)
                assert response.status_code == 200, response.text
                value = response.json()
                selected = [r for r in value["rows"] if r["record_key"] == "peer-flow"]
                assert len(selected) == 1
                draft = refresh_candidates(request, value)
                with pytest.raises(ValueError, match="cross_project"):
                    make_decision(draft, line_ids=[request["lines"][0]["line_id"]], leaf_ids=[selected[0]["row_id"]])
                decision = make_decision(draft, line_ids=[request["lines"][0]["line_id"]], leaf_ids=[selected[0]["row_id"]], allow_cross_project_cost=True)
                payload = {**request, "decision_protocol": "ledger_decisions.v1", "match_decisions": [decision]}
                before = await _business_hashes(repository, ("source_transactions", "split_rows", "business_flow_projection_leaf_rows"))
                preview, _ = await _preview_commit(client, headers, payload)
                assert preview["warnings"] == [{"reason": "other_project_cost_remains", "line_ids": decision["line_ids"]}]
                assert Decimal(preview["financial_impact"]["after"]["project-1"]["incurred"]) == 170
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed, jobs.model_dump()
                assert await _business_hashes(repository, ("source_transactions", "split_rows", "business_flow_projection_leaf_rows")) == before
                async with repository._pool.connection() as conn:
                    annotation = await (await conn.execute("select status from business_financial_ledger_comparisons where project_id='project-1' and row_kind='off_process' and is_deleted=0")).fetchone()
                    assert annotation and annotation["status"] == "other_project", annotation
                from business_api.models import UserContext

                class Auth:
                    user = UserContext(user_id="peer-reader", role="editor", project_ids=["project-1"])

                    async def user_from_bearer(self, _token):
                        return self.user

                auth = Auth()
                app.state.auth_backend = auth
                denied = await client.post("/financial-ledgers/read", headers=headers, json={"project_id": "project-1"})
                assert denied.status_code == 403, denied.text
                assert selected[0]["row_id"] not in denied.text
                auth.user = auth.user.model_copy(update={"project_ids": ["project-1", "peer"], "role": "editor" if assigned else "super_admin"})
                read = await client.post("/financial-ledgers/read", headers=headers, json={"project_id": "project-1"})
                assert read.status_code == 200, read.text
                assert read.json()["import_context"]["match_decisions"][0]["leaf_ids"] == decision["leaf_ids"]
                assert "decision_scope" not in read.json()["import_context"]
                assert await _business_hashes(repository, ("source_transactions", "split_rows", "business_flow_projection_leaf_rows")) == before
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_regrouping_retired_payment_uses_one_current_cost_parent(postgres_dsn):
    async def scenario():
        from business_api.project_rollup_jobs import _load_p1_project_financial_facts

        repository, app, headers, request, *_ = await _start(postgres_dsn)
        try:
            request["lines"] = [asdict(PaymentLine(uuid.uuid4().hex, "Bank", i + 2, amount,
                ledger_type="Bank", raw_cost_code="01-01-0010", payment_date="2026-09-01", payee="New Recipient"))
                for i, amount in enumerate(("-100", "-50"))]
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                for actions in (("no_match", "no_match"), ("exclude", "no_match")):
                    value = (await client.post("/financial-ledgers/candidates", headers=headers, json=request)).json()
                    draft = refresh_candidates(request, value)
                    decisions = [make_decision(draft, line_ids=[line["line_id"]], action=action)
                                 for line, action in zip(request["lines"], actions, strict=True)]
                    await _preview_commit(client, headers, {**request, "decision_protocol": "ledger_decisions.v1", "match_decisions": decisions})
                    jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                    assert not jobs.failed, jobs.model_dump()
                    request["previous_lines"] = request["lines"]
                    request["prior_links"] = {line["line_id"]: line["line_id"] for line in request["lines"]}
                payload = await _decision_payload(client, headers, request, action="no_match")
                preview, _ = await _preview_commit(client, headers, payload)
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed, jobs.model_dump()
                async with repository._pool.connection() as conn:
                    costs = await (await conn.execute("select id,amount from cloud_off_process_cost where is_deleted=0")).fetchall()
                    assert len(costs) == 1 and Decimal(costs[0]["amount"]) == 150, costs
                    links = await (await conn.execute("select cost_id from business_financial_ledger_links where not retired")).fetchall()
                    assert len(links) == 2 and {link["cost_id"] for link in links} == {costs[0]["id"]}
                    async with conn.cursor() as cur:
                        facts = (await _load_p1_project_financial_facts(cur, ("project-1",)))[0]["project-1"]
                    assert json.loads(json.dumps(asdict(facts), default=str)) == preview["financial_impact"]["after"]["project-1"]
        finally:
            await repository._pool.close()
    _run_async(scenario())
