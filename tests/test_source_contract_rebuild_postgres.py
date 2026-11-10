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
from tests.test_source_contract_import import parse

postgres_dsn = _postgres_dsn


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
            response = await apply_business_file_import(repo, parse(), user=UserContext(user_id="actor", role="super_admin"),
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
def test_actual_import_enqueues_and_executes_bounded_flow_job(postgres_dsn, monkeypatch):
    from business_api.compute_projection_jobs import run_compute_projection_jobs
    from business_api.file_imports import apply_business_file_import
    from business_api.impact import ImpactGraph

    async def verified_capture(parsed):
        return parsed.rows

    monkeypatch.setattr(
        "business_api.source_contract_import.verify_current_capture", verified_capture
    )

    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="official-import-actor", role="super_admin")
        try:
            async with repo._pool.connection() as conn:
                await conn.execute(
                    "insert into cloud_project_master(org_id,project_id,project_number,project_name,raw_json) "
                    "values('local','S0047','S0047','975 Berry Ave','{}')"
                )
                await conn.execute(
                    "insert into source_transactions(record_key,source_key,source_record_id,request_no,amount,raw_json) "
                    "values('payment:test1','payment_lark','original-one','P0001','100','{}'),"
                    "('payment:test2','payment_lark','original-two','P0002','200','{}')"
                )
            response = await apply_business_file_import(
                repo,
                parse(),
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
            assert flow_jobs[0]["request_scope"]["scope_kind"] == "records"
            assert all(job["request_scope"]["scope_kind"] != "global" for job in jobs)
            async with repo._pool.connection() as conn:
                result = await run_compute_projection_jobs(
                    conn,
                    max_jobs=1,
                    target_job_id=flow_jobs[0]["job_id"],
                    worker_id="bounded-test",
                    retry_delay_seconds=0,
                )
                assert result.completed == 1 and result.failed == 0, result.model_dump()
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "select sum(split_amount) as amount from business_flow_projection_leaf_rows "
                        "where is_leaf=true and record_key=any(%s::text[])",
                        (["payment:test1", "payment:test2"],),
                    )
                    assert float((await cur.fetchone())["amount"]) == 300
                    await cur.execute(
                        "select project_ids from business_compute_jobs where job_type='recalculate_project_rollups'"
                    )
                    assert all(row["project_ids"] for row in await cur.fetchall())
        finally:
            await repo._pool.close()

    _run_async(work())
