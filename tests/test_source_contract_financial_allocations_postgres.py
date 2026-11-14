"""Real attribution, financial reads and scoped physical-contract closure."""

import json
import uuid
from copy import deepcopy
from decimal import Decimal

import pytest

from business_api.analysis_projections import (
    _contract_display_allocations,
    _cost_eligible_scope_contract_rows,
    _metrics_contract_inputs,
    read_cost_scope_contract_rows,
)
from business_api.authority_jobs import _rebuild_contract_attributions
from business_api.financial_authority import FinancialAuthorityError
from business_api.financial_edit import (
    compute_financial_patch,
    derive_edit_impact,
    read_financial_edit_leaf,
)
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import _build_with_transaction_reader
from business_api.project_rollup_jobs import (
    compute_project_financial_facts,
    load_project_financial_inputs,
)
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_source_contract_financial_allocations import allocation_inputs
from tests.test_source_contract_multi_project_entries import rows as multi_project_rows

postgres_dsn = _postgres_dsn


async def seed(cur, contracts, *, project, code, vendor, amount, original_source=False):
    projects = sorted({row["line_project_id"] for row in contracts})
    for project_id in projects:
        await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                          "values('local',%s,%s) on conflict(org_id,project_id) do nothing", (project_id, project_id))
    await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) "
                      "values('local',%s,'Scope',3)", (code,))
    await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                      "values('local',%s,'Supplier')", (vendor,))
    heads = set()
    for row in contracts:
        if row["contract_id"] not in heads:
            heads.add(row["contract_id"])
            await cur.execute("""insert into cloud_contract_ledger(org_id,id,project_id,
                contract_name,contract_amount,vendor_id,award_status,raw_json)
                values('local',%s,%s,'Source contract',%s,%s,%s,%s)""",
                (row["contract_id"], row["contract_project_id"], row["contract_amount"],
                 vendor, "已中标", json.dumps(row["contract_raw_json"])))
        await cur.execute("""insert into cloud_contract_ledger_lines(org_id,id,contract_id,
            project_id,scope_cost_code,split_amount,raw_json) values('local',%s,%s,%s,%s,%s,'{}')""",
            (row["line_id"], row["contract_id"], row["line_project_id"], row["scope_cost_code"], row["split_amount"]))
    await cur.execute("""insert into source_transactions(source_key,record_key,amount,flow_type,status,payee)
        values('ramp','retained-manual-source',%s,'Ramp','Approved','Supplier')""", (str(amount),))
    if original_source:
        # A complete observed Ramp item lets the real FLOW job derive all leaf
        # identities and allocations. Do not seed a projected/manual tree.
        await cur.execute("update source_transactions set source_record_id='allocation-payment',"
                          "sw_project_addr=%s,sw_cost_code=%s where source_key='ramp' "
                          "and record_key='retained-manual-source'", (project, code))
        return
    await cur.execute("""insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,
        record_id,row_id,level,sort_order,is_leaf,recognized_project_id,recognized_project_name,
        recognized_project_state,recognized_cost_code,recognized_cost_code_state,split_amount,
        is_user_modified,output_revision) values('local','ramp','retained-manual-source',1,
        'manual-leaf',3,1,true,%s,%s,'user',%s,'user',%s,true,1)""", (project, project, code, amount))
    await cur.execute("""insert into business_vendor_resolution_rows(org_id,source_key,record_key,
        record_id,recognized_vendor_id,recognized_vendor_name,recognized_vendor_state,
        flow_output_revision,output_revision) values('local','ramp','retained-manual-source',1,
        %s,'Supplier','confirmed',1,1)""", (vendor,))


async def facts(cur, project):
    inputs = await load_project_financial_inputs(cur, (project,))
    return inputs, compute_project_financial_facts(inputs)[0][project]


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_persisted_allocations_reach_real_financial_and_scalar_loaders(postgres_dsn):
    expected, manual = allocation_inputs()

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await seed(cur, expected.contract_rows, project="project-1", code=manual["cost_code"],
                               vendor="supplier-1", amount=150)
                    # An old manually retained leaf may receive a server-proven
                    # automatic average. Consume that persisted decision, not a new average.
                    await _rebuild_contract_attributions(cur, project_ids=("project-1",), output_revision=1)
                    _, automatic = await facts(cur, "project-1")
                    assert automatic.paid == 150 and automatic.incurred == 200
                    await cur.execute("select allocations_json from business_contract_attribution_rows")
                    allocated = json.loads((await cur.fetchone())["allocations_json"])
                    assert [item["amount_minor"] for item in allocated] == [7500, 7500]
                    assert all(item["assumed_average"] for item in allocated)

                    # A real persisted manual 120/30 distribution must remain
                    # 120/30, including its overrun, through the same actual writer.
                    await cur.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json) "
                                      "values('local','manual-leaf',%s)", (manual["contract_ids_json"],))
                    await cur.execute("update business_flow_projection_leaf_rows set contract_allocation=%s::jsonb",
                                      (json.dumps({"allocations": manual["contract_allocations_json"]}),))
                    await _rebuild_contract_attributions(cur, project_ids=("project-1",), output_revision=2)
                    captured, current = await facts(cur, "project-1")
                    assert current.paid == 150 and current.incurred == 220
                    before = await read_financial_edit_leaf(cur, org_id="local", row_id="manual-leaf")
                    after = {**before, "include_in_dynamic": "no"}
                    patch = compute_financial_patch(captured, derive_edit_impact(before, after, "include_in_dynamic"))
                    assert patch.result[0]["project-1"].incurred == 200
                    await cur.execute("select row_id,level,split_amount from business_flow_projection_leaf_rows")
                    assert await cur.fetchall() == [{"row_id": "manual-leaf", "level": 3, "split_amount": Decimal(150)}]

                    # Old persisted automatic evidence must not defeat a pending
                    # manual assignment, a clear, or a new explicit single choice.
                    await cur.execute("update cloud_contract_row_overrides set raw_json=%s",
                                      (json.dumps({"contract_rebuild": {"status": "pending_restore"}}),))
                    pending, current = await facts(cur, "project-1")
                    assert pending.flow_rows[0]["contract_ids_json"] == "[]"
                    assert current.incurred == 350
                    await cur.execute("update cloud_contract_row_overrides set raw_json='{}',contract_ids_json='[]'")
                    assert (await facts(cur, "project-1"))[1].incurred == 350
                    await cur.execute("update cloud_contract_row_overrides set contract_ids_json=%s",
                                      (json.dumps([expected.contract_rows[0]["contract_id"]]),))
                    assert (await facts(cur, "project-1"))[1].incurred == 250

                    await cur.execute("update cloud_contract_row_overrides set contract_ids_json=%s",
                                      (manual["contract_ids_json"],))
                    bad = deepcopy(manual["contract_allocations_json"])
                    bad[0]["amount_minor"] += 1
                    await cur.execute("update business_contract_attribution_rows set allocations_json=%s", (json.dumps(bad),))
                    with pytest.raises(FinancialAuthorityError, match="conserve"):
                        await facts(cur, "project-1")
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize(("manual_choice", "field", "value"), [
    (True, "split_amount", "160"), (True, "recognized_cost_code", "02-00-0000"),
    (True, "recognized_project_name", "Other project"),
    (False, "split_amount", "160"), (False, "recognized_cost_code", "02-00-0000")])
def test_typed_multi_allocation_edit_jobs_and_undo(postgres_dsn, monkeypatch, manual_choice, field, value):
    from business_api.compute_projection_jobs import run_compute_projection_jobs
    from business_api.impact import ImpactGraph
    from business_api.models import ComputeJobStartRequest, MutationDryRunRequest, UserContext
    from business_api.source_identity import record_id_for_key
    from tests.test_edit_history_postgres import _move

    monkeypatch.setenv("BUSINESS_SCALAR_EDIT_MODE", "atomic_v1")
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "0")
    expected, manual = allocation_inputs()
    allocation = {"allocations": manual["contract_allocations_json"]} if manual_choice else {}

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="test", role="super_admin")
        try:
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await seed(cur, expected.contract_rows, project="project-1", code=manual["cost_code"],
                               vendor="supplier-1", amount=150)
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                      "values('local','edit-peer','Other project')")
                    await cur.execute("update cloud_project_master set project_name='project-1' where project_id='project-1'")
                    await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) "
                                      "values('local','02-00-0000','Other scope',1)")
                    record_id = record_id_for_key("retained-manual-source")
                    await cur.execute("update business_flow_projection_leaf_rows set record_id=%s,contract_allocation=%s::jsonb",
                                      (record_id, json.dumps(allocation)))
                    await cur.execute("update business_vendor_resolution_rows set record_id=%s", (record_id,))
                    # Seed durable original inputs, not an invented post-edit image.
                    await cur.execute("""insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,
                        split_amount,is_user_modified,recognized_project_id,recognized_project_state,
                        recognized_project_name,recognized_cost_code,recognized_cost_code_state,raw_json,revision)
                        values('local','manual-leaf',%s,'retained-manual-source',3,1,150,1,
                        'project-1','user','project-1',%s,'user',%s,1)""",
                        (record_id, manual["cost_code"], json.dumps({"contract_allocation": allocation})))
                    if manual_choice:
                        await cur.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json,raw_json) "
                                          "values('local','manual-leaf',%s,'{}')", (manual["contract_ids_json"],))
                    await _rebuild_contract_attributions(cur, project_ids=("project-1",), output_revision=1)
                    assert (await facts(cur, "project-1"))[1].incurred == (220 if manual_choice else 200)

            # An edit consumes an already imported source, including its
            # fingerprint receipt. Build that baseline through the real jobs;
            # no fabricated coverage rows or relaxed publication guards.
            baseline = "allocation-edit-baseline:" + uuid.uuid4().hex
            for kind in ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution",
                         "recalculate_supplier_rollups", "recalculate_contract_rollups", "recalculate_project_rollups"):
                queued = await repository.queue_compute_job(ComputeJobStartRequest(job_type=kind,
                    idempotency_key=baseline + ":" + kind,
                    source_key="ramp" if kind in {"fingerprint_source_rows", "rebuild_split_rows"} else ""),
                    user=user, operation_id=baseline, diagnostics_id=baseline)
                async with repository._pool.connection() as connection:
                    done = await run_compute_projection_jobs(connection, target_job_ids=(queued.job_id,), max_jobs=1)
                assert done.completed == 1, done.model_dump_json()

            async def run_jobs():
                count = 0
                for _ in range(4):
                    run = await repository.run_queued_compute_jobs(max_jobs=8)
                    count += len(run.items)
                    failed = [{"job_type": item.job_type, "status": item.status, "detail": item.detail}
                              for item in run.items if item.status != "succeeded"]
                    if failed:
                        pytest.fail(json.dumps(failed, ensure_ascii=False))
                    if not run.items:
                        return count
                pytest.fail("bounded edit jobs did not finish")

            operation = uuid.uuid4().hex
            body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="manual-leaf",
                expected_revision=1, client_mutation_id=operation,
                payload={"project_id": "project-1", "field_key": field, "new_value": value})
            result = await repository.commit_mutation(body, user=user,
                impact=ImpactGraph().resolve(body.operation, body.entity_type),
                operation_id=operation, diagnostics_id="allocation-edit")
            assert result.queued_jobs and "committed_delta" not in result.authoritative
            contract_jobs = [job for job in result.queued_jobs if job.job_type == "recalculate_contract_rollups"]
            assert len(contract_jobs) == 1
            assert set(contract_jobs[0].project_ids) == ({"project-1", "edit-peer"}
                if field == "recognized_project_name" else {"project-1"})
            assert await run_jobs()

            async def inspect(*, undone=False):
                async with repository._pool.connection() as connection:
                    async with connection.cursor() as cur:
                        await cur.execute("select raw_json,split_amount,recognized_cost_code,recognized_project_id "
                                          "from split_rows where row_id='manual-leaf'")
                        persisted = await cur.fetchone()
                        assert json.loads(persisted["raw_json"])["contract_allocation"] == allocation
                        leaf = await read_financial_edit_leaf(cur, org_id="local", row_id="manual-leaf")
                        assert leaf["split_amount"] == (160 if field == "split_amount" and not undone else 150)
                        project = "edit-peer" if field == "recognized_project_name" and not undone else "project-1"
                        assert leaf["project_id"] == project
                        _, calculated = await facts(cur, project)
                        if manual_choice:
                            await cur.execute("select contract_ids_json,raw_json from cloud_contract_row_overrides "
                                              "where row_id='manual-leaf'")
                            choice = await cur.fetchone()
                            assert choice["contract_ids_json"] == manual["contract_ids_json"]
                            if undone:
                                assert json.loads(choice["raw_json"]) == {}
                                assert calculated.incurred == 220
                            else:
                                assert json.loads(choice["raw_json"])["contract_rebuild"]["changed_field"] == field
                                assert leaf["contract_ids_json"] == "[]"
                                assert calculated.incurred == (150 if project == "edit-peer" else
                                                              200 + (160 if field == "split_amount" else 150))
                        else:
                            assert calculated.incurred == (350 if field == "recognized_cost_code" and not undone else 200)
                            if field == "recognized_cost_code" and not undone:
                                assert leaf["cost_code"] == "02-00-0000"
                                await cur.execute("select contract_ids_json,allocations_json from business_contract_attribution_rows "
                                                  "where row_id='manual-leaf'")
                                saved = await cur.fetchone()
                                assert json.loads(saved["contract_ids_json"]) == []
                                shares = json.loads(saved["allocations_json"])
                                assert len(shares) == 1
                                assert (shares[0]["project_id"], shares[0]["code"], shares[0]["amount_minor"],
                                        shares[0]["contract_id"], shares[0]["basis"]) == (
                                    "project-1", "02-00-0000", 15000, "", "persisted_leaf_scope_conflict")
                            if field == "split_amount":
                                shares = json.loads(leaf["contract_allocations_json"])
                                assert sum(item["amount_minor"] for item in shares) == (15000 if undone else 16000)
                        await cur.execute("select values from business_project_financial_current_read where project_id=%s", (project,))
                        terminal = await cur.fetchone()
                        assert terminal["values"]["summary_incurred_cost"] == float(calculated.incurred)

            await inspect()
            history = await repository.edit_history(user=user)
            action = history["undo"][0]["action_id"]
            await _move(repository, user, direction="undo", target=action, revision=history["revision"])
            if field == "recognized_project_name":
                async with repository._pool.connection() as connection:
                    queued = await (await connection.execute("select project_ids from business_compute_jobs "
                        "where operation_id='move-history-test' and job_type='recalculate_contract_rollups'")).fetchall()
                    assert queued and all(set(job["project_ids"]) == {"project-1", "edit-peer"} for job in queued)
            assert await run_jobs()
            await inspect(undone=True)
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("damage", ["missing", "changed"])
def test_cross_project_physical_closure_in_real_financial_and_analysis_reads(postgres_dsn, damage):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        code = "06-11-0030"
        try:
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await seed(cur, multi_project_rows(), project="P1", code=code, vendor="V1", amount=10)

                    async def inspect(expected):
                        await _rebuild_contract_attributions(cur, project_ids=("P1",), output_revision=1)
                        captured, current = await facts(cur, "P1")
                        assert len(captured.contract_rows) == (1 if damage == "missing" and not expected else 2)
                        assert current.incurred == (30 if expected else 10)

                        def analyze(fetchall):
                            selected = read_cost_scope_contract_rows(fetchall, org_id="local", project_ids=("P1",))
                            assert all(row["line_project_id"] == "P1" for row in selected)
                            eligible = _cost_eligible_scope_contract_rows(selected, {code})
                            displayed = _contract_display_allocations(eligible,
                                cost_code_rows=[{"code": code, "level": 3}], project_ids=("P1",))
                            metrics = _metrics_contract_inputs(fetchall, org_id="local", project_ids=("P1",), dictionary={code})
                            return eligible, displayed, metrics

                        eligible, displayed, metrics = await _build_with_transaction_reader(cur, analyze)
                        assert bool(eligible) is expected and bool(metrics) is expected and bool(displayed) is expected
                        if expected:
                            assert displayed[0]["commitment"] == 30
                            assert metrics[0]["lines"] == [{"code": code, "amount": Decimal(30), "project_id": "P1"}]
                        await cur.execute("select contract_ids_json from business_contract_attribution_rows where row_id='manual-leaf'")
                        attribution = await cur.fetchone()
                        assert bool(attribution and json.loads(attribution["contract_ids_json"])) is expected

                    await inspect(True)
                    if damage == "missing":
                        await cur.execute("update cloud_contract_ledger_lines set is_deleted=1,revision=revision+1 where id='line-2'")
                    else:
                        await cur.execute("update cloud_contract_ledger_lines set split_amount=71,revision=revision+1 where id='line-2'")
                    await inspect(False)
        finally:
            await repository._pool.close()

    _run_async(scenario())
