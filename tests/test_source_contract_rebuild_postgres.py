"""Real migration, source import, preserved manual choices and recovery readback."""

import json
from dataclasses import replace

import pytest

from business_api.dependency_scopes import lock_global_scope
from business_api.file_imports import _apply_rows
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.source_contract_rebuild import (
    ledger_snapshot_hash,
    read_rebuild_snapshot,
    restore_replacement,
)
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _show_fixture_projects_in_cost_summary
from tests.test_source_contract_import import manifest, parse

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_production_fence_executes_actual_snapshot_predicates(postgres_dsn):
    """Actual SQL in an isolated schema; synthetic admission is not production approval."""
    from types import SimpleNamespace

    from psycopg import connect, sql
    from psycopg.rows import dict_row

    from business_api.source_contract_rebuild import TABLES
    from scripts.contract_production_admission import digest
    from scripts.contract_production_sessions import fixed_statement_package
    from tests.test_contract_production_admission import ROOT, admitted

    _plan, admission, owner, io = admitted()
    io.cfg = {"managed_names": ["fixture-api", "fixture-worker"], "gateway_name": "fixture-ingress"}
    io.inspect = lambda _name: {"State": {"Running": False}}
    admission.qualification["business_fence"]["org_ids"] = ["local"]
    with connect(postgres_dsn, row_factory=dict_row) as connection:
        schema = connection.execute("select current_schema() as name").fetchone()["name"]
        assert schema.startswith("costflow_lane_a_") and schema != "public"
        connection.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json) "
                           "values('local','fence-manual','[]')")
        connection.execute("""insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,
            split_amount,project_name,recognized_project_id,recognized_project_state,
            recognized_cost_code,recognized_cost_code_state,is_user_modified,leaf_overrides_json)
            values('local','fence-manual',812,'fence-source',3,1,17.55,'Manual original project','',
                'user','06-11-0030','user',1,'{}'),
                  ('local','fence-unrelated',813,'other-source',3,2,23.50,'Other manual project','',
                'user','06-11-0030','user',1,'{}')""")
        snapshot = {}
        for table, (order, predicate) in TABLES.items():
            query = f"select to_jsonb(t) as row_data from {table} t " \
                    f"where org_id=%s and ({predicate.replace('{alias}', 't')}) order by {order}"
            snapshot[table] = connection.execute(query, ("local",)).fetchall()
        # This is the limited ledger fence, not the independent all-FLOW input protection.
        assert [row["row_data"]["row_id"] for row in snapshot["split_rows"]] == ["fence-manual"]
        admission.qualification["business_fence"]["snapshots"] = {"local": digest(snapshot)}
        allowed, parameters = fixed_statement_package(ROOT, ["local"])
        calls = []

        def execute(actual, statement, params=None):
            assert actual is connection and statement in allowed
            assert params is None or tuple(params) in parameters
            assert "{alias}" not in statement
            calls.append(statement)
            # The retained fixture substitutes only its disposable schema for public.
            qualified = sql.Identifier(schema).as_string(connection) + "."
            return actual.execute(statement.replace("public.", qualified), params)

        database = SimpleNamespace(maintenance=connection, release_io=io, owner=owner, _execute=execute)
        admission.latest_fence(database)
        assert admission.fence_observed == {"local": digest(snapshot)}
        assert any("a.org_id=t.org_id and a.row_id=t.row_id" in query for query in calls)
        connection.execute("update split_rows set project_name='Newer manual choice',revision=revision+1 "
                           "where row_id='fence-manual'")
        with pytest.raises(ValueError, match="Latest protected business edits differ"):
            admission.latest_fence(database)
        assert connection.execute("select project_name from split_rows where row_id='fence-manual'").fetchone()[
            "project_name"] == "Newer manual choice"
        connection.rollback()


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_pending_manual_active_id_stays_independent_in_real_financial_loader(postgres_dsn):
    from decimal import Decimal

    from business_api.flow_leaf_projection import _insert_leaf_rows
    from business_api.project_rollup_jobs import (
        compute_project_financial_facts,
        load_project_financial_inputs,
    )
    from tests.test_contract_projection_protection import leaf

    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into source_transactions(record_key,source_key,amount,raw_json) "
                                      "values('pending:source','speed_lark','40','{}')")
                    await cur.execute("insert into cell_state(record_id,\"column\",value,is_user_modified,updated_at) "
                                      "values(1,'include_in_dynamic','yes',1,0)")
                    await _insert_leaf_rows(cur, [leaf(record_key='pending:source', row_id='pending:leaf', split_amount=40)])
                    await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level,sort_index) "
                                      "values('local','03-00-0000','Concrete',1,0) on conflict do nothing")
                    await cur.execute("insert into cloud_contract_ledger(org_id,id,project_id,contract_name,contract_amount,award_status,raw_json) "
                                      "values('local','still-active','p1','Retained active identity',100,%s,'{}')", ('已中标',))
                    await cur.execute("insert into cloud_contract_ledger_lines(org_id,id,contract_id,project_id,scope_cost_code,split_amount,raw_json) "
                                      "values('local','active-line','still-active','p1','03-00-0000',100,'{}')")
                    await cur.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json,raw_json) "
                                      "values('local','pending:leaf',%s,%s)",
                                      (json.dumps(['still-active']), json.dumps({'contract_rebuild': {'status': 'pending_restore'}})))
                    inputs = await load_project_financial_inputs(cur, ('p1',))
                    assert len(inputs.flow_rows) == 1
                    assert inputs.flow_rows[0]['contract_ids_json'] == '[]'
                    facts = compute_project_financial_facts(inputs)[0]['p1']
                    assert facts.incurred == Decimal('140') and facts.paid == Decimal('40')
                    await cur.execute("select contract_ids_json,raw_json from cloud_contract_row_overrides where row_id='pending:leaf'")
                    saved = await cur.fetchone()
                    assert json.loads(saved['contract_ids_json']) == ['still-active']
                    assert json.loads(saved['raw_json'])['contract_rebuild']['status'] == 'pending_restore'
                    # A genuine new manual decision clears the marker; the same
                    # chosen ID then becomes an effective deduction again.
                    await cur.execute("update cloud_contract_row_overrides set raw_json='{}' where row_id='pending:leaf'")
                    current = await load_project_financial_inputs(cur, ('p1',))
                    assert compute_project_financial_facts(current)[0]['p1'].incurred == Decimal('100')
        finally:
            await repo._pool.close()

    _run_async(work())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_source_amount_override_reaches_actual_flow_job_and_keeps_original(postgres_dsn, monkeypatch):
    from business_api.compute_projection_jobs import run_compute_projection_jobs
    from business_api.file_imports import apply_business_file_import
    from business_api.impact import ImpactGraph
    from costflow.schema import record_id_for_key
    from tests.test_source_flow_evidence import payment_source

    async def verified(parsed):
        return parsed.rows

    monkeypatch.setattr("business_api.source_contract_import.verify_current_capture", verified)

    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        source = payment_source()
        try:
            async with repo._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name,raw_json) "
                                   "values('local','S0047','S0047','975 Berry Ave','{}')")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level,sort_index) "
                                   "values('local','06-11-0030','Framing',3,0)")
                await conn.execute("insert into source_transactions(record_key,source_key,source_record_id,request_no,amount,raw_json) "
                    "values(%s,%s,%s,%s,%s,%s::jsonb)", tuple(source[k] for k in
                    ("record_key", "source_key", "source_record_id", "request_no", "amount")) + (json.dumps(source["raw_json"]),))
                await conn.execute("insert into cell_state(record_id,\"column\",value,is_user_modified,updated_at) "
                                   "values(%s,'amount','70',1,0)", (record_id_for_key(source["record_key"]),))
            capture = manifest()
            capture["capture"]["records"][0]["fields"]["vendor"] = "Contract Supplier"
            response = await apply_business_file_import(repo, parse(capture), user=UserContext(user_id="actor", role="super_admin"),
                impact=ImpactGraph().resolve("import", "contract_ledger"), operation_id="manual-source-amount",
                diagnostics_id="manual-source-amount", actor_session_id="test-session")
            job = next(j for j in response["queued_jobs"] if j["job_type"] == "rebuild_split_rows")
            async with repo._pool.connection() as conn:
                result = await run_compute_projection_jobs(conn, max_jobs=1, target_job_id=job["job_id"], worker_id="amount-test")
                assert result.completed == 1 and result.failed == 0, result.model_dump()
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select split_amount,recognized_project_id,contract_allocation "
                                      "from business_flow_projection_leaf_rows where is_leaf=true")
                    leaves = await cur.fetchall()
                    assert len(leaves) == 1 and float(leaves[0]["split_amount"]) == 70
                    assert leaves[0]["recognized_project_id"] == "S0047"
                    assert leaves[0]["contract_allocation"]["amount_origin"] == "manual_source_amount"
                    assert leaves[0]["contract_allocation"]["observed_source_total_minor"] == 10000
                    await cur.execute("select amount,raw_json from source_transactions where record_key=%s", (source["record_key"],))
                    raw = await cur.fetchone()
                    assert raw["amount"] == "100.000" and raw["raw_json"] == source["raw_json"]
        finally:
            await repo._pool.close()

    _run_async(work())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_actual_import_rejects_master_edit_during_unlocked_preparation(postgres_dsn, monkeypatch):
    from business_api.file_imports import apply_business_file_import
    from business_api.impact import ImpactGraph

    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)

        async def verify_after_preparation(parsed):
            # Another real connection commits while no import writer gate is held.
            async with repo._pool.connection() as conn:
                await conn.execute("update cloud_project_master set project_name='New manual name' "
                                   "where project_id='project-1'")
            return parsed.rows

        monkeypatch.setattr("business_api.source_contract_import.verify_current_capture", verify_after_preparation)
        try:
            with pytest.raises(ValueError, match="preparation_changed_retry_required"):
                await apply_business_file_import(repo, parse(), user=UserContext(user_id="actor", role="super_admin"),
                    impact=ImpactGraph().resolve("import", "contract_ledger"), operation_id="stale-preparation",
                    diagnostics_id="stale-preparation", actor_session_id="real-test-session")
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    for table in ("cloud_contract_ledger", "cloud_contract_ledger_lines", "business_compute_jobs"):
                        await cur.execute(f"select count(*) as count from {table}")
                        assert (await cur.fetchone())["count"] == 0
                    await cur.execute("select project_name from cloud_project_master where project_id='project-1'")
                    assert (await cur.fetchone())["project_name"] == "New manual name"
        finally:
            await repo._pool.close()

    _run_async(work())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_currency_veto_preserves_manual_inputs_and_only_blocks_verified_reason(postgres_dsn, monkeypatch):
    from business_api import authority_jobs
    from business_api.canonical_cost_facts import canonical_flow_cost_facts_cte
    from business_api.flow_leaf_projection import _insert_leaf_rows
    from tests.test_contract_projection_protection import leaf

    observed = []
    original_matcher = authority_jobs.match_contracts

    def inspect(leaves, *args, **kwargs):
        observed.extend(row.row_id for row in leaves)
        return original_matcher(leaves, *args, **kwargs)

    monkeypatch.setattr(authority_jobs, "match_contracts", inspect)

    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    for index, flags in enumerate([
                        ("source_currency_unsupported_or_ambiguous",),
                        ("original_form_evidence_missing",), (),
                    ], start=1):
                        key = f"currency:{index}"
                        await cur.execute("insert into source_transactions(record_key,source_key,amount,raw_json) "
                                          "values(%s,'speed_lark','100','{}')", (key,))
                        await cur.execute("insert into cell_state(record_id,\"column\",value,is_user_modified,updated_at) "
                                          "values(%s,'include_in_dynamic','yes',1,0)", (index,))
                        await _insert_leaf_rows(cur, [leaf(record_key=key, row_id=key, record_id=index,
                            recognized_project_state="user", recognized_cost_code_state="user", warning_flags=flags)])
                    await cur.execute("with " + canonical_flow_cost_facts_cte() +
                        " select row_id,include_in_dynamic,include_in_dynamic_override,split_amount "
                        "from canonical_flow_cost_facts order by row_id", ("local",))
                    rows = await cur.fetchall()
                    assert [row["include_in_dynamic"] for row in rows] == ["no", "yes", "yes"]
                    assert all(row["include_in_dynamic_override"] == "yes" and row["split_amount"] == 100 for row in rows)
                    await authority_jobs._rebuild_contract_attributions(cur, project_ids=("p1",), output_revision=2)
                    assert observed == ["currency:2", "currency:3"]
                    await cur.execute("select value,is_user_modified from cell_state order by record_id")
                    assert all(row == {"value": "yes", "is_user_modified": 1} for row in await cur.fetchall())
        finally:
            await repo._pool.close()

    _run_async(work())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("new_manual_edit", [False, True])
def test_real_replace_restore_and_concurrent_edit_guard(postgres_dsn, new_manual_edit):
    _run_async(scenario(postgres_dsn, new_manual_edit))


async def scenario(dsn, new_manual_edit):
    repo = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="rebuild-operator", role="super_admin")
    parsed = parse()
    identity = [
        "z1wxnr4c1l",
        "international",
        "V58pbeYEaahd9HsGjKdu1ifgsCc",
        "tblFzApsj6DGcpo0",
        "recOne",
    ]
    try:
        async with repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "insert into cloud_project_master(org_id,project_id,project_number,project_name,raw_json) "
                    "values('local','S0047','S0047','975 Berry Ave','{}')"
                )
                await cur.execute(
                    "insert into cloud_vendor_master(org_id,vendor_id,vendor_number,vendor_name) "
                    "values('local','V1','V1','Supplier')"
                )
                await cur.execute(
                    "insert into cloud_cost_code_dict(org_id,code,description,level,sort_index) "
                    "values('local','06-11-0030','Framing',3,0)"
                )
                await cur.execute(
                    "insert into cloud_contract_ledger(org_id,id,project_id,vendor_id,contract_name,contract_amount,raw_json) "
                    "values('local','old','S0047','V1','Old work',999,%s)",
                    (json.dumps({"source_identity": identity}),),
                )
                await cur.execute(
                    "insert into cloud_contract_ledger_lines(org_id,id,contract_id,project_id,scope_cost_code,split_amount) "
                    "values('local','old-line','old','S0047','06-11-0030',999)"
                )
                await cur.execute(
                    "insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json,raw_json) "
                    "values('local','manual','[\"old\"]','{\"allocation_line_id\":\"old-line\"}')"
                )
                await cur.execute(
                    "insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json,raw_json) "
                    "values('local','clear','[]','{\"allocation_line_id\":\"\"}')"
                )
                await cur.execute(
                    "insert into cloud_custom_cell_values(org_id,view_key,row_key,column_key,value) "
                    "values('local','contract_ledger','old','recognized_vendor_id','V2'),"
                    "('local','unrelated','old','note','Keep me')"
                )
        async with repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                before = await read_rebuild_snapshot(cur, org_id="local")
                metadata = {
                    **parsed.source_metadata,
                    "mode": "replace_all_recoverable",
                    "operation_scope": "organization",
                    "expected_ledger_hash": ledger_snapshot_hash(before),
                }
                await lock_global_scope(cur)
                changed = []
                assert (
                    await _apply_rows(
                        cur,
                        replace(parsed, source_metadata=metadata),
                        user=user,
                        changed_master_rows=changed,
                    )
                    == 1
                )
                await cur.execute("select * from business_source_contract_rebuilds")
                saved = await cur.fetchone()
                assert saved["status"] == "applied"
                rid = saved["rebuild_id"]
                assert saved["result"]["manual_migrated"] == 1
                assert saved["result"]["manual_clear"] == 1
                await cur.execute(
                    "select id,contract_amount from cloud_contract_ledger where is_deleted=0"
                )
                heads = await cur.fetchall()
                assert len(heads) == 1 and float(heads[0]["contract_amount"]) == 100
                await cur.execute(
                    "select contract_ids_json,raw_json from cloud_contract_row_overrides where row_id='manual'"
                )
                selected = await cur.fetchone()
                assert json.loads(selected["contract_ids_json"]) == [heads[0]["id"]]
                assert (
                    json.loads(selected["raw_json"])["contract_rebuild"]["original_choice"][
                        "contract_ids_json"
                    ]
                    == '["old"]'
                )
                await cur.execute(
                    "select value from cloud_custom_cell_values where view_key='unrelated' and is_deleted=0"
                )
                assert (await cur.fetchone())["value"] == "Keep me"
        # A retry with the original manifest reuses its immutable receipt even
        # though the ledger now has the replacement amounts and revisions.
        async with repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await lock_global_scope(cur)
                unchanged = []
                assert await _apply_rows(
                    cur, replace(parsed, source_metadata=metadata), user=user,
                    changed_master_rows=unchanged,
                ) == 1
                assert unchanged == []
                await cur.execute("select count(*) as count from business_source_contract_rebuilds")
                assert (await cur.fetchone())["count"] == 1
        if new_manual_edit:
            # A post-rebuild manual edit is not overwritten by recovery.
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "update cloud_contract_row_overrides set revision=revision+1,contract_ids_json='[]' where row_id='manual'"
                    )
            with pytest.raises(ValueError, match="inputs_changed_no_overwrite"):
                async with repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await restore_replacement(cur, rid, user=user)
        else:
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    result = await restore_replacement(cur, rid, user=user)
                    assert result["status"] == "restored"
                    await cur.execute(
                        "select id,contract_amount from cloud_contract_ledger where is_deleted=0"
                    )
                    rows = await cur.fetchall()
                    assert (
                        len(rows) == 1
                        and rows[0]["id"] == "old"
                        and rows[0]["contract_amount"] == 999
                    )
                    await cur.execute(
                        "select contract_ids_json,raw_json from cloud_contract_row_overrides where row_id='manual'"
                    )
                    choice = await cur.fetchone()
                    assert choice["contract_ids_json"] == '["old"]'
                    assert json.loads(choice["raw_json"]) == {"allocation_line_id": "old-line"}
                    await cur.execute(
                        "select value from cloud_custom_cell_values where view_key='contract_ledger' and is_deleted=0"
                    )
                    assert (await cur.fetchone())["value"] == "V2"
    finally:
        await repo._pool.close()


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_real_empty_ledger_recovery_retains_new_source_as_tombstone(postgres_dsn):
    _run_async(empty_restore(postgres_dsn))


async def empty_restore(dsn):
    repo = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="rebuild-operator", role="super_admin")
    try:
        async with repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                parsed = parse()
                before = await read_rebuild_snapshot(cur, org_id="local")
                parsed = replace(
                    parsed,
                    source_metadata={
                        **parsed.source_metadata,
                        "mode": "replace_all_recoverable",
                        "operation_scope": "organization",
                        "expected_ledger_hash": ledger_snapshot_hash(before),
                    },
                )
                await lock_global_scope(cur)
                await _apply_rows(cur, parsed, user=user, changed_master_rows=[])
                await cur.execute("select rebuild_id from business_source_contract_rebuilds")
                rid = (await cur.fetchone())["rebuild_id"]
        async with repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                result = await restore_replacement(cur, rid, user=user)
                assert result["status"] == "restored"
                await cur.execute("select is_deleted from cloud_contract_ledger")
                assert [r["is_deleted"] for r in await cur.fetchall()] == [1]
                await cur.execute("select status from business_source_contract_rebuilds")
                assert (await cur.fetchone())["status"] == "restored"
    finally:
        await repo._pool.close()


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("publication_mode,compensate,source_wide_repair", [
    pytest.param("eager", False, False, id="False-eager"),
    pytest.param("deferred_v1", False, False, id="False-deferred_v1"),
    pytest.param("eager", True, False, id="True-eager"),
    pytest.param("deferred_v1", True, False, id="True-deferred_v1"),
    pytest.param("eager", False, True, id="source-wide-repair"),
])
def test_actual_import_enqueues_and_executes_bounded_flow_job(
    postgres_dsn, monkeypatch, publication_mode, compensate, source_wide_repair,
):
    from decimal import Decimal

    from business_api.compute_projection_jobs import claim_compute_job, run_compute_projection_jobs
    from business_api.dependency_scopes import lock_projection_scope
    from business_api.file_imports import apply_business_file_import
    from business_api.flow_leaf_projection import _insert_leaf_rows
    from business_api.impact import ImpactGraph
    from business_api.models import ComputeJobStartRequest
    from business_api.project_grouping import project_directory_sql
    from business_api.project_rollup_jobs import prepare_project_rollup_inputs
    from business_api.repository import MutationRejected
    from costflow.schema import record_id_for_key
    from tests.test_contract_projection_protection import leaf
    from tests.test_projection_project_concurrency_postgres import _queue_job
    from tests.test_source_flow_evidence import payment_source

    async def verified_capture(parsed):
        return parsed.rows

    monkeypatch.setattr(
        "business_api.source_contract_import.verify_current_capture", verified_capture
    )
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", publication_mode)

    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="official-import-actor", role="super_admin")
        source = payment_source()
        source["raw_json"]["_original_form"]["record"]["fields"][
            "Payment Details (Project Expense - Hard Cost)-Project"] = "348 Garden Way"
        manual_key = "speed:manual"
        manual_id = record_id_for_key(manual_key)
        try:
            async with repo._pool.connection() as conn:
                baseline_projects = {row["project_id"] for row in await (await conn.execute(
                    f"select project_id from {project_directory_sql()} p where org_id='local' "
                    "and coalesce(is_deleted,0)=0")).fetchall()}
                assert "project-1" in baseline_projects
                assert baseline_projects.isdisjoint({"S0047", "raw:345 Morse", "raw:348 Garden Way"})
                await conn.execute(
                    "insert into cloud_project_master(org_id,project_id,project_number,project_name,raw_json) "
                    "values('local','S0047','S0047','975 Berry Ave','{}')"
                )
                await _show_fixture_projects_in_cost_summary(conn)
                await conn.execute(
                    "insert into cloud_cost_code_dict(org_id,code,description,level,sort_index) "
                    "values('local','06-11-0030','Framing',3,0)"
                )
                await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                                   "values('local','V1','Contract Supplier'),('local','V2','Supplier')")
                await conn.execute("insert into source_transactions(record_key,source_key,source_record_id,request_no,amount,payee,raw_json) "
                    "values(%s,%s,%s,%s,%s,%s,%s::jsonb)", tuple(source[k] for k in
                    ("record_key", "source_key", "source_record_id", "request_no", "amount", "payee")) + (json.dumps(source["raw_json"]),))
                await conn.execute("insert into source_transactions(record_key,source_key,request_no,amount,payee,flow_type,status,raw_json) "
                                   "values(%s,'speed_lark','manual','1755.29','Supplier','Speed Lark','Approved','{}')", (manual_key,))
                await conn.execute("""insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,
                    project_name,recognized_project_id,recognized_project_name,recognized_project_state,
                    recognized_cost_code,recognized_cost_code_state,split_amount,is_user_modified,leaf_overrides_json)
                    values('local','manual-raw',%s,%s,3,1,'345 Morse','','345 Morse','user',
                        '06-11-0030','user',1755.29,1,'{"split_amount":"1755.29","attributed_contract":""}')""", (manual_id, manual_key))
                for rid in (manual_id, record_id_for_key(source["record_key"])):
                    await conn.execute("insert into cell_state(record_id,\"column\",value,is_user_modified,updated_at) "
                                       "values(%s,'include_in_dynamic','yes',1,0)", (rid,))
                async with conn.cursor() as cur:
                    await _insert_leaf_rows(cur, [leaf(record_key=manual_key, record_id=manual_id, row_id="manual-raw",
                        project_name="345 Morse", recognized_project_name="345 Morse", recognized_project_id="",
                        recognized_project_state="user", recognized_cost_code="06-11-0030",
                        recognized_cost_code_state="user", split_amount=1755.29)])
                await _queue_job(conn, "retained-old-job", ["S0047"], status="cancelled", request_scope={"retained": True})
                manual_before = await (await conn.execute("select * from split_rows order by row_id")).fetchall()
                source_before = await (await conn.execute("select * from source_transactions order by record_key")).fetchall()
                cells_before = await (await conn.execute("select * from cell_state order by record_id,\"column\"")).fetchall()
                old_job = await (await conn.execute("select * from business_compute_jobs where job_id='retained-old-job'")).fetchone()
                masters_before = await (await conn.execute("select * from cloud_project_master order by org_id,project_id")).fetchall()
                groups = await (await conn.execute(f"select project_id from {project_directory_sql()} p order by project_id")).fetchall()
                assert {row["project_id"] for row in groups} == baseline_projects | {"S0047", "raw:345 Morse"}
                async with conn.cursor() as cur:
                    baseline_values = (await prepare_project_rollup_inputs(cur, {
                        "job_id": "fixture-financial-baseline", "project_ids": sorted(baseline_projects),
                    })).values_by_project
                assert set(baseline_values) == baseline_projects
            # Production imports already have source fingerprint coverage. Use
            # the real prerequisite for these directly inserted fixture inputs.
            fingerprint = await repo.queue_compute_job(ComputeJobStartRequest(
                job_type="fingerprint_source_rows", idempotency_key="source-fixture-fingerprint"),
                user=user, operation_id="source-fixture-fingerprint", diagnostics_id="source-fixture-fingerprint")
            async with repo._pool.connection() as conn:
                result = await run_compute_projection_jobs(conn, max_jobs=1, target_job_id=fingerprint.job_id)
                assert result.completed == 1 and result.failed == 0, result.model_dump()
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    snapshot = await read_rebuild_snapshot(cur, org_id="local")
            capture = manifest()
            capture.update(mode="replace_all_recoverable", operation_scope="organization",
                           expected_ledger_hash=ledger_snapshot_hash(snapshot))
            response = await apply_business_file_import(
                repo,
                parse(capture),
                user=user,
                impact=ImpactGraph().resolve("import", "contract_ledger"),
                operation_id="official-source-import",
                diagnostics_id="official-source-import",
                idempotency_key="once",
                actor_session_id="authenticated-upstream-session",
            )
            jobs = response["queued_jobs"]
            flow_jobs = [job for job in jobs if job["job_type"] == "rebuild_split_rows"]
            assert len(flow_jobs) == 1
            assert len(flow_jobs[0]["request_scope"]["source_records"]) == 2
            assert len(jobs) == 5
            assert all(job["request_scope"]["scope_kind"] == "global" for job in jobs)
            assert all(job["request_scope"]["global_reason"] == "explicit_repair" for job in jobs)
            supplier_job = next(job for job in jobs if job["job_type"] == "recalculate_supplier_rollups")
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    guard = await lock_projection_scope(cur, flow_jobs[0])
                    assert guard.scope.global_write, "New raw ownership must be fenced before FLOW writes"
                await conn.rollback()
            async with repo._pool.connection() as conn:
                result = await run_compute_projection_jobs(
                    conn,
                    max_jobs=1,
                    target_job_id=flow_jobs[0]["job_id"],
                    worker_id="bounded-test",
                    retry_delay_seconds=0,
                )
                assert result.completed == 1 and result.failed == 0, result.model_dump()
                native_revision = result.items[0].output_revision
            async def compensation(record_key, key):
                return await repo.queue_compute_job(ComputeJobStartRequest(
                    job_type="rebuild_split_rows", idempotency_key=key, split_compensation={
                        "compensates_job_id": flow_jobs[0]["job_id"], "expected_output_revision": native_revision,
                        "source_records": [{"source_key": "payment_lark" if record_key != manual_key else "speed_lark",
                                            "record_key": record_key}]}),
                    user=user, operation_id=key, diagnostics_id=key)
            if compensate:
                with pytest.raises(MutationRejected, match="original native record batch"):
                    await compensation("unrelated-record", "foreign-compensation")
                async with repo._pool.connection() as conn:
                    native_before = await (await conn.execute("select * from business_compute_jobs where job_id=%s",
                                                              (flow_jobs[0]["job_id"],))).fetchone()
                    sibling_before = await (await conn.execute("select * from business_flow_projection_leaf_rows where record_key=%s",
                                                               (manual_key,))).fetchall()
                correction = await compensation(source["record_key"], "exact-compensation")
                async with repo._pool.connection() as conn:
                    scope = (await (await conn.execute("select request_scope from business_compute_jobs where job_id=%s",
                                                       (correction.job_id,))).fetchone())["request_scope"]
                    assert scope["scope_kind"] == "global" and scope["global_reason"] == "explicit_repair"
                    assert scope["source_records"] == [{"source_key": "payment_lark", "record_key": source["record_key"]}]
                    vendor = next(job for job in jobs if job["job_type"] == "rebuild_vendor_resolution")
                    async with conn.cursor() as cur:
                        assert await claim_compute_job(cur, worker_id="premature-vendor", target_job_id=vendor["job_id"]) is None
                    await conn.commit()
                    repaired = await run_compute_projection_jobs(conn, max_jobs=1, target_job_id=correction.job_id)
                    assert repaired.completed == 1 and repaired.failed == 0, repaired.model_dump()
                    assert await (await conn.execute("select * from business_compute_jobs where job_id=%s",
                                                     (flow_jobs[0]["job_id"],))).fetchone() == native_before
                    assert await (await conn.execute("select * from business_flow_projection_leaf_rows where record_key=%s",
                                                     (manual_key,))).fetchall() == sibling_before
            async with repo._pool.connection() as conn:
                result = await run_compute_projection_jobs(conn, max_jobs=1, worker_id="bounded-vendor", retry_delay_seconds=0)
                assert result.completed == 1 and result.failed == 0, result.model_dump()
                assert result.items[0].job_type == "rebuild_vendor_resolution"
                tail_ids = [job["job_id"] for job in jobs if job["job_type"].startswith("recalculate_")]
                if source_wide_repair:
                    from business_api.vendor_supplier_jobs import (
                        VENDOR_RESOLUTION_COVERAGE_SQL,
                        validate_vendor_resolution_coverage,
                    )

                    original_ids = [job["job_id"] for job in jobs]
                    original_jobs = await (await conn.execute(
                        "select * from business_compute_jobs where job_id=any(%s::text[]) order by job_id",
                        (original_ids,))).fetchall()
                    assert len(tail_ids) == 3 and len(original_jobs) == 5
                    assert all(job["status"] == "succeeded" for job in original_jobs if job["job_id"] not in tail_ids)
                    assert all(job["status"] == "queued" and job["attempts"] == 0
                        and job["started_at"] is None for job in original_jobs if job["job_id"] in tail_ids)
                    with pytest.raises(MutationRejected, match="downstream work has started"):
                        await compensation(manual_key, "consumed-before-source-wide-repair")
                    for source_key in ("payment_lark", "speed_lark"):
                        pair = []
                        for kind in ("rebuild_project_resolution", "rebuild_vendor_resolution"):
                            queued = await repo.queue_compute_job(ComputeJobStartRequest(
                                job_type=kind, source_key=source_key,
                                idempotency_key=f"source-wide-repair:{source_key}:{kind}"),
                                user=user, operation_id="official-source-import", diagnostics_id="source-wide-repair")
                            pair.append(queued.job_id)
                        queued_pair = await (await conn.execute(
                            "select * from business_compute_jobs where job_id=any(%s::text[]) order by job_id",
                            (pair,))).fetchall()
                        assert len(queued_pair) == 2
                        assert all(job["source_key"] == source_key and not job["source_batch_id"]
                            and job["project_ids"] == [] and job["request_payload"] == {}
                            and not job["request_scope"].get("source_records") for job in queued_pair)
                        async with conn.cursor() as cur:
                            for waiting_id in (*tail_ids, pair[1]):
                                assert await claim_compute_job(cur, worker_id="waiting-source-wide-repair",
                                    target_job_id=waiting_id) is None
                        await conn.commit()
                        assert await (await conn.execute(
                            "select * from business_compute_jobs where job_id=any(%s::text[]) order by job_id",
                            (pair,))).fetchall() == queued_pair
                        assert await (await conn.execute(
                            "select * from business_compute_jobs where job_id=any(%s::text[]) order by job_id",
                            (original_ids,))).fetchall() == original_jobs
                        for job_id, kind in zip(pair, ("rebuild_project_resolution", "rebuild_vendor_resolution"), strict=True):
                            repaired = await run_compute_projection_jobs(conn, max_jobs=1, target_job_id=job_id,
                                worker_id="source-wide-repair", retry_delay_seconds=0)
                            assert repaired.completed == 1 and repaired.failed == 0, repaired.model_dump()
                            assert len(repaired.items) == 1 and repaired.items[0].job_type == kind
                        coverage = await (await conn.execute(VENDOR_RESOLUTION_COVERAGE_SQL, ("local",))).fetchone()
                        assert validate_vendor_resolution_coverage(coverage)["current_resolution_count"] == 2
                        assert coverage["organization_active_identity_count"] == 2 and coverage["extra_resolution_count"] == 0
                        current_leaves = await (await conn.execute(
                            "select source_key,record_key from business_flow_projection_leaf_rows where is_leaf "
                            "order by source_key,record_key")).fetchall()
                        assert current_leaves == [{"source_key": "payment_lark", "record_key": source["record_key"]},
                            {"source_key": "speed_lark", "record_key": manual_key}]
                        assert await (await conn.execute(
                            "select * from business_compute_jobs where job_id=any(%s::text[]) order by job_id",
                            (original_ids,))).fetchall() == original_jobs
                        with pytest.raises(MutationRejected, match="downstream work has started"):
                            await compensation(manual_key, "consumed-after-repair:" + source_key)
                async with conn.cursor() as cur:
                    assert await claim_compute_job(cur, worker_id="premature-supplier", target_job_id=supplier_job["job_id"]) is None
                await conn.commit()
                result = await run_compute_projection_jobs(conn, max_jobs=3, worker_id="bounded-test", retry_delay_seconds=0,
                    target_job_ids=tuple(tail_ids) if source_wide_repair else ())
                assert result.completed == 3 and result.failed == 0, result.model_dump()
                assert [item.job_type for item in result.items] == [
                    "recalculate_contract_rollups", "recalculate_supplier_rollups", "recalculate_project_rollups"]
            with pytest.raises(MutationRejected, match="downstream work has started"):
                await compensation(manual_key, "too-late-compensation")
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "select sum(split_amount) as amount from business_flow_projection_leaf_rows "
                        "where is_leaf=true and record_key=any(%s::text[])",
                        ([source["record_key"], manual_key],),
                    )
                    assert (await cur.fetchone())["amount"] == Decimal("1855.29")
                    await cur.execute("select project_id,values from business_project_financial_snapshot_read "
                                      "where output_revision=(select max(output_revision) from business_project_rollup_outputs)")
                    values = {row["project_id"]: row["values"] for row in await cur.fetchall()}
                    assert set(values) == baseline_projects | {"S0047", "raw:345 Morse", "raw:348 Garden Way"}
                    for project_id, baseline in baseline_values.items():
                        assert {key: values[project_id][key] for key in baseline} == baseline
                    for project_id, amount in (("raw:345 Morse", 1755.29), ("raw:348 Garden Way", 100)):
                        assert values[project_id]["summary_incurred_cost"] == amount
                        assert values[project_id]["summary_paid_amount"] == amount
                    await cur.execute("select project_id,sum(split_amount) as amount from business_supplier_rollup_rows "
                                      "where project_id like 'raw:%%' group by project_id")
                    assert {row["project_id"]: row["amount"] for row in await cur.fetchall()} == {
                        "raw:345 Morse": Decimal("1755.29"), "raw:348 Garden Way": Decimal("100")}
                    await cur.execute("select * from split_rows order by row_id")
                    assert await cur.fetchall() == manual_before
                    await cur.execute("select * from source_transactions order by record_key")
                    assert await cur.fetchall() == source_before
                    await cur.execute("select * from cell_state order by record_id,\"column\"")
                    assert await cur.fetchall() == cells_before
                    await cur.execute("select * from business_compute_jobs where job_id='retained-old-job'")
                    assert await cur.fetchone() == old_job
                    await cur.execute("select * from cloud_project_master order by org_id,project_id")
                    assert await cur.fetchall() == masters_before
        finally:
            await repo._pool.close()

    _run_async(work())
