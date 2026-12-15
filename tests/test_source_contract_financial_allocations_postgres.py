"""Real attribution, financial reads and scoped physical-contract closure."""

import json
import uuid
from copy import deepcopy
from decimal import Decimal

import pytest

from business_api.analysis_projections import (
    _contract_display_allocations,
    _cost_eligible_scope_contract_rows,
    _load_cost_scope,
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
    project_financial_detail_values,
)
from costflow.services.project_facts import _unpack_project_scope, pack_project_facts
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_contract_financial_rollup import _source_contract
from tests.test_master_edit_history_postgres import _commit
from tests.test_source_contract_financial_allocations import allocation_inputs
from tests.test_source_contract_multi_project_entries import rows as multi_project_rows

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("index", [0, 1])
def test_mixed_co_original_components_persist_scope_and_contract(postgres_dsn, index):
    from business_api.flow_leaf_projection import _insert_leaf_rows
    from tests.test_source_contract_split_terminal import mixed_co_case, replay_mixed_co_case

    case = mixed_co_case(index)
    original = deepcopy(case)
    parsed, _, rows = replay_mixed_co_case(case)
    source, contract = case["source"], case["contract"]
    project = case["project_id"]

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                        "values('local',%s,%s)", (project, case["project_name"]))
                    await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                        "values('local','VEN-0122','Lams Drywall')")
                    for code, level in (("09-29-0000", 2), ("09-29-0030", 3)):
                        await cur.execute("insert into cloud_cost_code_dict(org_id,code,level) "
                            "values('local',%s,%s)", (code, level))
                    await cur.execute("insert into source_transactions(source_key,record_key,source_record_id,"
                        "request_no,amount,status,flow_type,payee,raw_json) values(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        tuple(source[k] for k in ("source_key", "record_key", "source_record_id", "request_no",
                            "amount", "status", "flow_type", "payee")) + (json.dumps(source["raw_json"]),))
                    await cur.execute("insert into cloud_contract_ledger(org_id,id,project_id,contract_name,"
                        "vendor_id,contract_amount,award_status,raw_json) values('local',%s,%s,'Drywall','VEN-0122',%s,%s,%s)",
                        (contract["contract_id"], project, contract["contract_amount"], contract["award_status"],
                         json.dumps(contract["contract_raw_json"])))
                    await cur.execute("insert into cloud_contract_ledger_lines(org_id,id,contract_id,project_id,"
                        "scope_cost_code,split_amount,raw_json) values('local',%s,%s,%s,%s,%s,'{}')",
                        tuple(contract[k] for k in ("line_id", "contract_id", "line_project_id", "scope_cost_code", "split_amount")))
                    # Use the production JSON writer, not a hand-created allocation row.
                    await _insert_leaf_rows(cur, rows)
                    await cur.execute("insert into business_vendor_resolution_rows(org_id,source_key,record_key,"
                        "record_id,recognized_vendor_id,recognized_vendor_name,recognized_vendor_state,"
                        "flow_output_revision,output_revision) values('local',%s,%s,%s,'VEN-0122','Lams Drywall','confirmed',1,1)",
                        (source["source_key"], source["record_key"], int(source["source_record_id"])))
                    for revision in (1, 2):
                        await _rebuild_contract_attributions(cur, project_ids=(project,), output_revision=revision)
                        await cur.execute("select f.recognized_cost_code,f.split_amount,f.contract_allocation,"
                            "a.contract_ids_json,a.allocations_json from business_flow_projection_leaf_rows f "
                            "join business_contract_attribution_rows a using(org_id,row_id) "
                            "where f.is_leaf and f.record_key=%s order by f.sort_order", (source["record_key"],))
                        base, change = await cur.fetchall()
                        assert base["recognized_cost_code"] == "09-29-0030"
                        assert base["contract_allocation"]["source_work"]["expense_code"] == base["recognized_cost_code"]
                        assert base["contract_allocation"]["code"] == "09-29-0000"
                        assert base["contract_allocation"]["contract_id"] == contract["contract_id"]
                        assert json.loads(base["contract_ids_json"]) == [contract["contract_id"]]
                        assert json.loads(base["allocations_json"])[0]["amount_minor"] == case["base_minor"]
                        assert change["recognized_cost_code"] == "09-29-0030"
                        assert not json.loads(change["contract_ids_json"])
                        assert json.loads(change["allocations_json"])[0]["basis"] == "source_contract_change_order_conflict"
                        assert (base["split_amount"] + change["split_amount"]) * 100 == parsed.total_minor
                        _, result = await facts(cur, project)
                        assert result.paid == Decimal(source["amount"])
                        assert result.incurred == Decimal(str(contract["contract_amount"])) + Decimal(case["co_minor"]) / 100
                    await cur.execute("select amount,raw_json from source_transactions where record_key=%s", (source["record_key"],))
                    stored = await cur.fetchone()
                    assert Decimal(stored["amount"]) == Decimal(source["amount"])
                    stored_source_raw = stored["raw_json"]
                    assert (json.loads(stored_source_raw) if isinstance(stored_source_raw, str)
                            else stored_source_raw) == source["raw_json"]
                    await cur.execute("select raw_json from cloud_contract_ledger where id=%s", (contract["contract_id"],))
                    stored_contract_raw = (await cur.fetchone())["raw_json"]
                    assert (json.loads(stored_contract_raw) if isinstance(stored_contract_raw, str)
                            else stored_contract_raw) == contract["contract_raw_json"]
        finally:
            await repository._pool.close()

    _run_async(scenario())
    assert case == original



@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("code_scope", ["different-code", "same-code-identified-line"])
def test_included_change_detail_normal_jobs_persist_and_reconcile(postgres_dsn, code_scope):
    from business_api.canonical_cost_facts import canonical_flow_cost_facts_cte
    from business_api.compute_projection_jobs import run_compute_projection_jobs
    from business_api.models import ComputeJobStartRequest, UserContext
    from tests.test_source_contract_split_terminal import included_change_contract

    source, ledger = included_change_contract(same_code=code_scope == "same-code-identified-line")
    contract_rows = [{"contract_id": source.contract_id, "contract_project_id": "P1",
        "contract_amount": 110, "contract_raw_json": {"_source_contract": ledger.source_packet},
        "line_id": line.line_id, "line_project_id": line.project_id,
        "scope_cost_code": line.code, "split_amount": line.amount_minor / 100} for line in source.details]

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="test", role="super_admin")
        operation = "included-change:" + uuid.uuid4().hex

        async def run_jobs(kinds, phase):
            last = None
            for kind in kinds:
                source_job = kind in {"fingerprint_source_rows", "rebuild_split_rows"}
                last = await repository.queue_compute_job(ComputeJobStartRequest(job_type=kind,
                    source_key="ramp" if source_job else "", project_ids=[] if source_job else ["P1"],
                    idempotency_key=f"{operation}:{phase}:{kind}"), user=user,
                    operation_id=f"{operation}:{phase}", diagnostics_id=operation)
                async with repository._pool.connection() as connection:
                    done = await run_compute_projection_jobs(connection, target_job_ids=(last.job_id,), max_jobs=1)
                assert done.completed == 1, done.model_dump_json()
            return last.job_id

        async def read_leaves(cur):
            await cur.execute("select * from business_flow_projection_leaf_rows where org_id='local' "
                "and source_key='ramp' and is_leaf order by record_key,row_id")
            return {row["record_key"]: dict(row) for row in await cur.fetchall()}

        async def read_originals(cur):
            result = {}
            for table in ("source_transactions", "cloud_contract_ledger", "cloud_contract_ledger_lines"):
                await cur.execute(f"select to_jsonb(t) as value from {table} t order by to_jsonb(t)::text")
                result[table] = await cur.fetchall()
            return result

        async def assert_terminal(cur, job_id, expected):
            await cur.execute("with " + canonical_flow_cost_facts_cte() +
                " select * from canonical_flow_cost_facts where project_id='P1' order by record_key", ("local",))
            canonical = {row["record_key"]: row for row in await cur.fetchall()}
            assert len(canonical) == 2
            assert sum(row["split_amount"] for row in canonical.values()) == 110
            assert all(row["include_in_dynamic"] == "yes" for row in canonical.values())
            inputs, current = await facts(cur, "P1")
            assert len(inputs.contract_rows) == 2
            assert sum(Decimal(str(row["split_amount"])) for row in inputs.contract_rows) == 110
            assert current.paid == 110 and current.incurred == current.dynamic == expected
            await cur.execute("select v.values from business_project_rollup_outputs o "
                "join business_project_financial_publications p using(output_revision) "
                "join business_project_financial_versions v using(org_id,project_id,financial_revision) "
                "where o.job_id=%s and p.project_id='P1'", (job_id,))
            published = (await cur.fetchone())["values"]
            assert Decimal(str(published["summary_paid_amount"])) == 110
            assert Decimal(str(published["summary_incurred_cost"])) == expected
            assert Decimal(str(published["summary_dynamic_cost"])) == expected
            return canonical

        try:
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await seed(cur, contract_rows, project="P1", code=source.codes[0],
                        vendor="V1", amount=100, original_source=True)
                    await cur.execute("update source_transactions set desc_details='Base frame installation' "
                        "where source_key='ramp' and record_key='retained-manual-source'")
                    for code in sorted({source.codes[1], "02-00-0000"} - {source.codes[0]}):
                        await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) "
                            "values('local',%s,'Scope',3)", (code,))
                    await cur.execute("insert into source_transactions(source_key,record_key,source_record_id,"
                        "amount,flow_type,status,payee,sw_project_addr,sw_cost_code,desc_details) "
                        "values('ramp','included-change-source','included-change-source','10','Ramp','Approved',"
                        "'Supplier','P1',%s,%s)", (source.codes[1], "Framing\nExtra window\nCO Contract Amount: $10.00"))
            # Real FLOW publication creates the required input baselines and generations.
            await run_jobs(("fingerprint_source_rows", "rebuild_split_rows"), "source")
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    before = await read_leaves(cur)
                    assert len(before) == 2
                    change = before["included-change-source"]
                    assert change["contract_allocation"]["contract_line_ids"] == ["change"]
                    originals = await read_originals(cur)
                    # Retained automatic code drift must be repaired by the normal contract job.
                    await cur.execute("update business_flow_projection_leaf_rows set recognized_cost_code='02-00-0000' "
                        "where org_id='local' and row_id=%s", (change["row_id"],))
            jobs = ("rebuild_vendor_resolution", "recalculate_contract_rollups",
                    "recalculate_supplier_rollups", "recalculate_project_rollups")
            publication = await run_jobs(jobs, "automatic")
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    current = await read_leaves(cur)
                    repaired = current["included-change-source"]
                    assert current["retained-manual-source"] == before["retained-manual-source"]
                    assert repaired["recognized_cost_code"] == source.codes[1]
                    assert repaired["split_amount"] == 10
                    assert repaired["output_revision"] > change["output_revision"]
                    allocation = repaired["contract_allocation"]
                    assert allocation["code"] == source.codes[1] and allocation["amount_minor"] == 1000
                    assert allocation["contract_id"] == source.contract_id and allocation["contract_line_ids"] == ["change"]
                    await cur.execute("select v.flow_output_revision,max(f.output_revision) as revision "
                        "from business_vendor_resolution_rows v join business_flow_projection_leaf_rows f "
                        "using(org_id,source_key,record_key) where f.is_leaf and f.record_key='included-change-source' "
                        "group by v.flow_output_revision")
                    binding = await cur.fetchone()
                    assert binding["flow_output_revision"] == binding["revision"] == repaired["output_revision"]
                    canonical = await assert_terminal(cur, publication, Decimal(110))
                    assert canonical["included-change-source"]["cost_code"] == source.codes[1]
                    # Explicit manual code and contract clear must survive the same normal jobs.
                    await cur.execute("insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,"
                        "split_amount,is_user_modified,recognized_project_id,recognized_project_name,recognized_project_state,"
                        "recognized_cost_code,recognized_cost_code_state,leaf_overrides_json,raw_json) "
                        "values('local',%s,%s,'included-change-source',3,1,10,1,'P1','P1','user','02-00-0000','user',%s,%s)",
                        (repaired["row_id"], repaired["record_id"],
                         json.dumps({"recognized_cost_code": "02-00-0000", "attributed_contract": ""}),
                         json.dumps({"note": "preserve manual fields"})))
                    await cur.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json) "
                        "values('local',%s,'[]')", (repaired["row_id"],))
                    await cur.execute("update business_flow_projection_leaf_rows set recognized_cost_code='02-00-0000',"
                        "recognized_cost_code_state='user',is_user_modified=true where org_id='local' and row_id=%s",
                        (repaired["row_id"],))
                    protected_leaves = await read_leaves(cur)
                    await cur.execute("select to_jsonb(s) as value from split_rows s where row_id=%s", (repaired["row_id"],))
                    protected_manual = await cur.fetchone()
            manual_publication = await run_jobs(jobs, "manual")
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    assert await read_leaves(cur) == protected_leaves
                    await cur.execute("select to_jsonb(s) as value from split_rows s where row_id=%s", (change["row_id"],))
                    assert await cur.fetchone() == protected_manual
                    canonical = await assert_terminal(cur, manual_publication, Decimal(120))
                    assert canonical["included-change-source"]["cost_code"] == "02-00-0000"
                    await cur.execute("select contract_ids_json from business_contract_attribution_rows "
                        "where org_id='local' and row_id=%s", (change["row_id"],))
                    assert json.loads((await cur.fetchone())["contract_ids_json"]) == []
                    assert await read_originals(cur) == originals
        finally:
            await repository._pool.close()

    _run_async(scenario())



@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_kirk_summary_items_reach_raw_project_financial_publication(postgres_dsn):
    from business_api.canonical_cost_facts import canonical_flow_cost_facts_cte
    from business_api.compute_projection_jobs import run_compute_projection_jobs
    from business_api.models import ComputeJobStartRequest, UserContext
    from tests.test_source_contract_split_terminal import kirk_source_case

    source, contract, packet = kirk_source_case()
    # Compare the entire persisted packet in its JSON representation (arrays, not tuples).
    packet = json.loads(json.dumps(packet))
    project = "raw:125 Kirk Ave."

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        operation = "kirk-summary:" + uuid.uuid4().hex
        user = UserContext(user_id="test", role="super_admin")

        async def read_contract_originals(cur):
            await cur.execute("select to_jsonb(c) as value from cloud_contract_ledger c "
                "where org_id='local' and id=%s", (contract.contract_id,))
            ledger = await cur.fetchone()
            await cur.execute("select to_jsonb(l) as value from cloud_contract_ledger_lines l "
                "where org_id='local' and contract_id=%s order by id", (contract.contract_id,))
            return ledger, await cur.fetchall()

        try:
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                        "values('local','VEN-0885','FLOWRITE INC.')")
                    await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) "
                        "values('local','32-00-0000','Exterior Improvements',1)")
                    await cur.execute("insert into source_transactions(source_key,record_key,source_record_id,request_no,"
                        "amount,status,flow_type,payee,raw_json) values(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        tuple(source[k] for k in ("source_key", "record_key", "source_record_id", "request_no",
                            "amount", "status", "flow_type", "payee")) + (json.dumps(source["raw_json"]),))
                    await cur.execute("insert into cloud_contract_ledger(org_id,id,project_id,contract_name,"
                        "vendor_id,contract_amount,award_status,raw_json) values('local',%s,%s,%s,'VEN-0885',264150,'中标',%s)",
                        (contract.contract_id, project, contract.scope, json.dumps({"_source_contract": packet})))
                    await cur.execute("insert into cloud_contract_ledger_lines(org_id,id,contract_id,project_id,"
                        "scope_cost_code,split_amount) values('local','kirk-line',%s,%s,'32-00-0000',264150)",
                        (contract.contract_id, project))
                    original_contract_rows = await read_contract_originals(cur)
            for kind in ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution",
                         "recalculate_contract_rollups", "recalculate_supplier_rollups", "recalculate_project_rollups"):
                source_job = kind in {"fingerprint_source_rows", "rebuild_split_rows"}
                queued = await repository.queue_compute_job(ComputeJobStartRequest(job_type=kind,
                    source_key="speed_lark" if source_job else "", project_ids=[] if source_job else [project],
                    idempotency_key=f"{operation}:{kind}"), user=user, operation_id=operation, diagnostics_id=operation)
                async with repository._pool.connection() as connection:
                    done = await run_compute_projection_jobs(connection, target_job_ids=(queued.job_id,), max_jobs=1)
                assert done.completed == 1, done.model_dump_json()
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await cur.execute("with " + canonical_flow_cost_facts_cte() +
                        " select f.*,a.contract_ids_json,a.allocations_json from canonical_flow_cost_facts f "
                        "join business_contract_attribution_rows a using(org_id,row_id) where f.record_key=%s "
                        "order by f.sort_order", ("local", source["record_key"]))
                    rows = await cur.fetchall()
                    assert len(rows) == 5
                    assert sum(row["split_amount"] for row in rows) == Decimal("96699.16")
                    assert [row["split_amount"] for row in rows] == [Decimal(value) for value in
                        ("16200", "2250", "18810", "12864.16", "46575")]
                    assert all(row["project_id"] == project and not row["recognized_project_id"] for row in rows)
                    assert all(row["cost_code"] == row["recognized_cost_code"] == "32-00-0000" for row in rows)
                    assert all(json.loads(row["contract_ids_json"]) == [contract.contract_id] for row in rows)
                    assert all(json.loads(row["allocations_json"])[0]["amount_minor"] == round(row["split_amount"] * 100)
                        for row in rows)
                    assert all("invoice_relation_state" not in row["contract_allocation"]["source_work"] for row in rows)
                    inputs, current = await facts(cur, project)
                    assert len(inputs.contract_rows) == 1 and Decimal(str(inputs.contract_rows[0]["split_amount"])) == 264150
                    assert current.paid == Decimal("96699.16")
                    assert current.incurred == current.dynamic == Decimal(264150)
                    # The exact original-name bucket remains distinct from aliases or standard IDs.
                    assert not {row["project_id"] for row in rows} & {"raw:125 Kirk", "S0118"}
                    await cur.execute("select p.project_id,v.values from business_project_rollup_outputs o "
                        "join business_project_financial_publications p using(output_revision) "
                        "join business_project_financial_versions v using(org_id,project_id,financial_revision) "
                        "where o.job_id=%s", (queued.job_id,))
                    publications = await cur.fetchall()
                    assert {row["project_id"] for row in publications} == {project}
                    published = publications[0]["values"]
                    assert Decimal(str(published["summary_paid_amount"])) == Decimal("96699.16")
                    assert Decimal(str(published["summary_incurred_cost"])) == Decimal(264150)
                    await cur.execute("select amount,raw_json from source_transactions where record_key=%s", (source["record_key"],))
                    stored = await cur.fetchone()
                    assert Decimal(stored["amount"]) == Decimal("96699.16")
                    raw = stored["raw_json"]
                    assert (json.loads(raw) if isinstance(raw, str) else raw) == source["raw_json"]
                    await cur.execute("select contract_amount,raw_json from cloud_contract_ledger where id=%s", (contract.contract_id,))
                    stored = await cur.fetchone()
                    assert stored["contract_amount"] == 264150
                    raw = stored["raw_json"]
                    assert (json.loads(raw) if isinstance(raw, str) else raw) == {"_source_contract": packet}
                    assert await read_contract_originals(cur) == original_contract_rows
        finally:
            await repository._pool.close()

    _run_async(scenario())


async def seed(cur, contracts, *, project, code, vendor, amount, original_source=False):
    projects = sorted({row["line_project_id"] for row in contracts})
    for project_id in projects:
        await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                          "values('local',%s,%s) on conflict(org_id,project_id) do nothing", (project_id, project_id))
        await cur.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                          "values('local',%s,'yes') on conflict(org_id,project_id) do update "
                          "set show_in_cost_summary=excluded.show_in_cost_summary", (project_id,))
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


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_first_hidden_project_retains_source_and_calculates_history_when_shown(postgres_dsn):
    from business_api.impact import ImpactGraph
    from business_api.models import ComputeJobStartRequest, MutationDryRunRequest, UserContext

    expected, manual = allocation_inputs()

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        actor = UserContext(user_id="admin", role="super_admin")
        try:
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await seed(cur, expected.contract_rows, project="project-1", code=manual["cost_code"],
                               vendor="supplier-1", amount=150, original_source=True)
                    await cur.execute("update cloud_project_master set project_name='project-1' where project_id='project-1'")
                    await cur.execute("update cloud_project_profile set show_in_cost_summary='no' where project_id='project-1'")
            for kind in ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution",
                         "recalculate_supplier_rollups", "recalculate_contract_rollups", "recalculate_project_rollups"):
                await repository.queue_compute_job(ComputeJobStartRequest(job_type=kind, idempotency_key="hidden-"+kind,
                    source_key="ramp" if kind in {"fingerprint_source_rows", "rebuild_split_rows"} else ""),
                    user=actor, operation_id="hidden", diagnostics_id="hidden")
                done = await repository.run_queued_compute_jobs(max_jobs=1)
                assert done.completed == 1, done.model_dump()
            async with repository._pool.connection() as conn:
                assert await (await conn.execute("select 1 from business_project_financial_current_read "
                    "where project_id='project-1'")).fetchone() is None
                assert (await (await conn.execute("select sum(split_amount) as total from "
                    "business_flow_projection_leaf_rows where is_leaf")).fetchone())["total"] == 150
                from business_api.project_publication_inputs import _global_repair_required

                async with conn.cursor() as cur:
                    assert not await _global_repair_required(cur, "local")
            change = MutationDryRunRequest(operation="upsert", entity_type="project_profile", entity_id="project-1",
                expected_revision=0, client_mutation_id=uuid.uuid4().hex,
                payload={"field_key":"show_in_cost_summary","new_value":"yes","project_id":"project-1"})
            await repository.commit_mutation(change, user=actor, impact=ImpactGraph().resolve_mutation(change),
                                             operation_id="show-history", diagnostics_id="show-history")
            done = await repository.run_queued_compute_jobs(max_jobs=20)
            assert done.completed and done.completed == done.attempted, done.model_dump()
            async with repository._pool.connection() as conn:
                shown = await (await conn.execute("select values from business_project_financial_current_read "
                    "where org_id='local' and project_id='project-1'")).fetchone()
                assert shown["values"]["summary_paid_amount"] == 150
                assert shown["values"]["summary_incurred_cost"] == 200
        finally:
            await repository._pool.close()

    _run_async(scenario())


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
                    # Use the persisted remaining-balance allocation for an unassigned manual leaf.
                    await _rebuild_contract_attributions(cur, project_ids=("project-1",), output_revision=1)
                    _, automatic = await facts(cur, "project-1")
                    assert automatic.paid == 150 and automatic.incurred == 200
                    await cur.execute("select allocations_json from business_contract_attribution_rows")
                    allocated = json.loads((await cur.fetchone())["allocations_json"])
                    assert [item["amount_minor"] for item in allocated] == [10000, 5000]
                    assert all(not item["assumed_average"] and item["basis"] == "remaining_contract_amount:exact_cost_code"
                               for item in allocated)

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
@pytest.mark.parametrize("damage", [None, "originally-unawarded", "physical-amount", "payment-share"])
def test_contract_downgrade_rebuild_preserves_only_verified_manual_shares(postgres_dsn, damage):
    from business_api.models import UserContext

    expected, manual = allocation_inputs(shares=(2000, 3000), amount=50)
    active, paused = expected.contract_rows
    active_id, paused_id = active["contract_id"], paused["contract_id"]
    code = manual["cost_code"]
    shares = manual["contract_allocations_json"]
    override_ids = manual["contract_ids_json"]

    async def read_finance(cur, incurred, commitment):
        inputs = await load_project_financial_inputs(cur, ("project-1",))
        calculated, versions, counts, budgets = compute_project_financial_facts(inputs)
        current = calculated["project-1"]
        subject = next(row for row in current.cost_codes if row["cost_code"] == code)
        assert (current.incurred, current.paid, subject["own_contract_amount"]) == (incurred, 50, commitment)
        return project_financial_detail_values("project-1", current, budgets["project-1"], versions["project-1"], counts)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as connection, connection.cursor() as cur:
                await seed(cur, expected.contract_rows, project="project-1", code=code,
                           vendor="supplier-1", amount=50)
                await cur.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json) "
                                  "values('local','manual-leaf',%s)", (override_ids,))
                await cur.execute("update business_flow_projection_leaf_rows set contract_allocation=%s::jsonb",
                                  (json.dumps({"allocations": shares}),))
                await _rebuild_contract_attributions(cur, project_ids=("project-1",), output_revision=1)
                await read_finance(cur, 200, 200)
                await cur.execute("select revision from cloud_contract_ledger where id=%s", (paused_id,))
                revision = (await cur.fetchone())["revision"]
            await _commit(repository, UserContext(user_id="admin", role="super_admin"),
                          "contract_ledger", paused_id, revision=revision,
                          payload={"project_id": "project-1", "field_key": "award_status", "new_value": "未中标"})
            async with repository._pool.connection() as connection, connection.cursor() as cur:
                await read_finance(cur, 130, 100)
                if damage == "originally-unawarded":
                    unawarded = _source_contract("allocation-b", 100, awarded=False, date="2026-02-01")
                    assert unawarded["contract_id"] == paused_id
                    await cur.execute("update cloud_contract_ledger set raw_json=%s,revision=revision+1 where id=%s",
                                      (json.dumps(unawarded["contract_raw_json"]), paused_id))
                elif damage == "physical-amount":
                    await cur.execute("update cloud_contract_ledger_lines set split_amount=99,revision=revision+1 where id=%s",
                                      (paused["line_id"],))
                elif damage == "payment-share":
                    corrupted = deepcopy(shares)
                    corrupted[1]["amount_minor"] += 1
                    await cur.execute("update business_flow_projection_leaf_rows set contract_allocation=%s::jsonb",
                                      (json.dumps({"allocations": corrupted}),))
                for output_revision in (2, 3):
                    await _rebuild_contract_attributions(cur, project_ids=("project-1",), output_revision=output_revision)
                    if damage:
                        with pytest.raises(FinancialAuthorityError, match="multiple contract"):
                            await facts(cur, "project-1")
                        continue
                    financial_values = await read_finance(cur, 130, 100)
                    await cur.execute("""select a.contract_ids_json,a.allocations_json,m.contract_ids_json as manual_ids,
                        f.contract_allocation from business_contract_attribution_rows a
                        join cloud_contract_row_overrides m using(org_id,row_id)
                        join business_flow_projection_leaf_rows f using(org_id,row_id)
                        where a.row_id='manual-leaf'""")
                    (rebuilt,) = await cur.fetchall()
                    assert json.loads(rebuilt["contract_ids_json"]) == [active_id]
                    assert json.loads(rebuilt["allocations_json"]) == shares
                    assert rebuilt["manual_ids"] == override_ids
                    assert rebuilt["contract_allocation"] == {"allocations": shares}
                if damage is None:
                    revisions = {"project_rollup": 1, "contract_rollup": 3, "flow": 1}
                    scope = await _build_with_transaction_reader(cur, lambda fetchall: _load_cost_scope(
                        fetchall, org_id="local", project_ids=("project-1",),
                        metadata={"component_revisions": revisions},
                        prepared_financial_rows=[{"project_id": "project-1", "output_revision": 1,
                                                  "values": financial_values}],
                    ))
                    packet = pack_project_facts(scope, org_id="local", project_id="project-1", revision=3,
                                               component_revisions=revisions, canonical_financial_values=True)
                    restored = _unpack_project_scope(packet, "project-1")
                    assert restored["contract_displays"] == scope["contract_displays"]
                    assert restored["facts"] == scope["facts"]
                    assert restored["contract_displays"][code]["entries"][0]["paid"] == 20
                    assert [row["contract_id"] for row in restored["contract_rows"]] == [active_id]
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize(("manual_choice", "field", "value"), [
    (True, "split_amount", "160"), (True, "recognized_cost_code", "02-00-0000"),
    (True, "recognized_project_name", "Other project")])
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
                    await cur.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                      "values('local','edit-peer','yes')")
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
@pytest.mark.parametrize(("field", "value"), [
    ("split_amount", "160"), ("recognized_cost_code", "02-00-0000")])
def test_typed_automatic_contract_leaf_edit_and_undo(postgres_dsn, monkeypatch, field, value):
    from business_api.compute_projection_jobs import run_compute_projection_jobs
    from business_api.impact import ImpactGraph
    from business_api.models import ComputeJobStartRequest, MutationDryRunRequest, UserContext
    from tests.test_edit_history_postgres import _move

    monkeypatch.setenv("BUSINESS_SCALAR_EDIT_MODE", "atomic_v1")
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "0")
    expected, manual = allocation_inputs()
    original_code = manual["cost_code"]
    selected_contract, sibling_contract = sorted(row["contract_id"] for row in expected.contract_rows)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="test", role="super_admin")
        try:
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await seed(cur, expected.contract_rows, project="project-1", code=original_code,
                               vendor="supplier-1", amount=150, original_source=True)
                    # The roundtrip fixture already owns this ID with an empty
                    # name. Supply the source's real name-matching test master.
                    await cur.execute("update cloud_project_master set project_name='project-1',revision=revision+1 "
                                      "where org_id='local' and project_id='project-1'")
                    await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) "
                                      "values('local','02-00-0000','Other scope',1)")

            # Generate the real source tree and its sealed financial baseline.
            # The first contract covers 100 and the second covers the remaining 50.
            baseline = "automatic-leaf-edit:" + uuid.uuid4().hex
            for kind in ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution",
                         "recalculate_supplier_rollups", "recalculate_contract_rollups", "recalculate_project_rollups"):
                queued = await repository.queue_compute_job(ComputeJobStartRequest(job_type=kind,
                    idempotency_key=baseline + ":" + kind,
                    source_key="ramp" if kind in {"fingerprint_source_rows", "rebuild_split_rows"} else ""),
                    user=user, operation_id=baseline, diagnostics_id=baseline)
                async with repository._pool.connection() as connection:
                    done = await run_compute_projection_jobs(connection, target_job_ids=(queued.job_id,), max_jobs=1)
                assert done.completed == 1, done.model_dump_json()

            async def read_leaves(cur):
                await cur.execute("select row_id,record_id,parent_row_id,level,sort_order,project_name,cost_code,"
                    "recognized_project_id,recognized_project_name,recognized_project_state,recognized_cost_code,"
                    "recognized_cost_code_state,split_amount,is_user_modified,contract_allocation,warning_flags "
                    "from business_flow_projection_leaf_rows where org_id='local' and source_key='ramp' "
                    "and record_key='retained-manual-source' and is_leaf order by row_id")
                return {row["row_id"]: row for row in await cur.fetchall()}

            async def read_source(cur):
                await cur.execute("select amount,sw_cost_code,sw_project_addr,source_record_id,revision "
                    "from source_transactions where org_id='local' and source_key='ramp' "
                    "and record_key='retained-manual-source'")
                return await cur.fetchone()

            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    original = await read_leaves(cur)
                    assert len(original) == 2
                    assert sorted(row["split_amount"] for row in original.values()) == [50, 100]
                    assert all(not row["is_user_modified"]
                               and row["contract_allocation"]["source_item_id"] == "ramp:allocation-payment:0"
                               for row in original.values())
                    by_contract = {row["contract_allocation"]["contract_id"]: row_id
                                   for row_id, row in original.items()}
                    assert set(by_contract) == {selected_contract, sibling_contract}
                    row_id, sibling_id = by_contract[selected_contract], by_contract[sibling_contract]
                    await cur.execute("select output_revision from business_flow_projection_leaf_rows "
                                      "where org_id='local' and row_id=%s", (row_id,))
                    revision = (await cur.fetchone())["output_revision"]
                    original_source = await read_source(cur)
                    assert Decimal(original_source["amount"]) == 150
                    await cur.execute("select count(*) as count from split_rows")
                    assert (await cur.fetchone())["count"] == 0

            async def run_jobs():
                # Scalar publication may complete synchronously. Either route
                # must reach the same financial terminal without a forced job.
                for _ in range(4):
                    run = await repository.run_queued_compute_jobs(max_jobs=8)
                    failed = [{"job_type": item.job_type, "status": item.status, "detail": item.detail}
                              for item in run.items if item.status != "succeeded"]
                    assert not failed, json.dumps(failed, ensure_ascii=False)
                    if not run.items:
                        return
                pytest.fail("bounded automatic leaf edit jobs did not finish")

            async def inspect(*, edited=False):
                amount = 160 if edited and field == "split_amount" else 100
                code_changed = edited and field == "recognized_cost_code"
                code = value if code_changed else original_code
                incurred = 300 if code_changed else 260 if amount == 160 else 200
                async with repository._pool.connection() as connection:
                    async with connection.cursor() as cur:
                        current = await read_leaves(cur)
                        assert set(current) == {row_id, sibling_id}
                        assert current[sibling_id] == original[sibling_id]
                        assert await read_source(cur) == original_source
                        selected = current[row_id]
                        assert selected["row_id"] == row_id and selected["split_amount"] == amount
                        assert selected["recognized_cost_code"] == code
                        for key in ("record_id", "parent_row_id", "level", "sort_order", "project_name", "cost_code",
                                    "recognized_project_id", "recognized_project_name", "recognized_project_state"):
                            assert selected[key] == original[row_id][key]
                        if not edited:
                            assert selected == original[row_id]

                        for identity, contract, paid in ((row_id, selected_contract, amount),
                                                         (sibling_id, sibling_contract, 50)):
                            leaf = await read_financial_edit_leaf(cur, org_id="local", row_id=identity)
                            assert leaf["row_id"] == identity and leaf["split_amount"] == paid
                            ids = json.loads(leaf["contract_ids_json"])
                            shares = json.loads(leaf["contract_allocations_json"])
                            if identity == row_id and code_changed:
                                # Existing native matching rejects evidence whose
                                # code/physical line no longer matches this leaf.
                                # Do not prescribe a new fallback or review basis.
                                assert ids == []
                                assert all(not item["contract_id"] and item["code"] == code for item in shares)
                            else:
                                assert ids == [contract]
                                assert len(shares) == 1
                                assert (shares[0]["contract_id"], shares[0]["code"], shares[0]["amount_minor"]) == (
                                    contract, original_code, paid * 100)
                                assert shares[0]["source_item_id"] == "ramp:allocation-payment:0"

                        _, calculated = await facts(cur, "project-1")
                        assert calculated.paid == amount + 50 and calculated.incurred == incurred
                        costs = {row["cost_code"]: row for row in calculated.cost_codes}
                        assert costs[original_code]["own_paid_amount"] == (50 if code_changed else amount + 50)
                        assert costs[original_code]["own_incurred_amount"] == (200 if code_changed else incurred)
                        assert costs.get("02-00-0000", {}).get("own_paid_amount", 0) == (100 if code_changed else 0)
                        assert costs.get("02-00-0000", {}).get("own_incurred_amount", 0) == (100 if code_changed else 0)
                        await cur.execute("select values from business_project_financial_current_read "
                                          "where org_id='local' and project_id='project-1'")
                        terminal = (await cur.fetchone())["values"]
                        assert terminal["summary_paid_amount"] == float(calculated.paid)
                        assert terminal["summary_incurred_cost"] == float(calculated.incurred)
                        assert {row["cost_code"]: {key: row[key] for key in costs[row["cost_code"]]}
                                for row in terminal["financial_by_cost_code"]} == costs

            await inspect()
            operation = uuid.uuid4().hex
            body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=row_id,
                expected_revision=revision, client_mutation_id=operation,
                payload={"row_id": row_id, "project_id": "project-1", "field_key": field, "new_value": value})
            await repository.commit_mutation(body, user=user,
                impact=ImpactGraph().resolve(body.operation, body.entity_type),
                operation_id=operation, diagnostics_id="automatic-leaf-edit")
            await run_jobs()
            await inspect(edited=True)
            history = await repository.edit_history(user=user)
            assert history["undo"][0]["location"]["row_id"] == row_id
            assert history["undo"][0]["location"]["field_key"] == field
            await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"],
                        revision=history["revision"])
            await run_jobs()
            await inspect()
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
