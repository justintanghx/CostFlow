"""Real PostgreSQL job regression for partial manual groups and source IDs."""

import json

import pytest

from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_manual_group_source_reprojection import (
    persisted_group,
    retained_exact_code_inputs,
    retained_project_name_inputs,
    retained_unsplit_speed_tree,
)
from tests.test_source_contract_import import manifest, parse
from tests.test_source_flow_evidence import payment_source

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("decision", ["project_clear", "code_clear", "contract_clear", "amount", "delete_one", "delete_all"])
def test_actual_flow_job_preserves_partial_manual_group_and_independent_refresh(postgres_dsn, monkeypatch, decision):
    from business_api.compute_projection_jobs import run_compute_projection_jobs
    from business_api.file_imports import apply_business_file_import
    from business_api.flow_leaf_projection import rebuild_flow_leaf_projection
    from business_api.impact import ImpactGraph

    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")

    async def verified(parsed):
        return parsed.rows

    monkeypatch.setattr("business_api.source_contract_import.verify_current_capture", verified)

    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        source = payment_source()
        rows = persisted_group((40, 60), record_key=source["record_key"])
        chosen = rows[-1]
        chosen.update(recognized_project_id="old-project", recognized_project_state="confirmed")
        if decision == "project_clear":
            chosen.update(recognized_project_id="", recognized_project_state="unmatched",
                leaf_overrides_json={"recognized_project_id": "", "__amount_origin_v1": "auto"})
        elif decision == "code_clear":
            chosen.update(recognized_cost_code="", recognized_cost_code_state="unmatched",
                leaf_overrides_json={"recognized_cost_code": "", "__amount_origin_v1": "auto"})
        elif decision == "amount":
            chosen.update(split_amount=65, leaf_overrides_json={"__amount_origin_v1": "manual"})
        elif decision.startswith("delete"):
            chosen["is_deleted"] = 1
            if decision == "delete_all":
                rows[1]["is_deleted"] = 1
        try:
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name,raw_json) "
                        "values('local','S0047','S0047','975 Berry Ave','{}')")
                    await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level,sort_index) "
                        "values('local','06-11-0030','Framing',3,0)")
                    await cur.execute("insert into source_transactions(record_key,source_key,source_record_id,request_no,amount,raw_json) "
                        "values(%s,%s,%s,%s,%s,%s::jsonb)", tuple(source[k] for k in
                        ("record_key", "source_key", "source_record_id", "request_no", "amount")) + (json.dumps(source["raw_json"]),))
                    fields = tuple(rows[0])
                    for row in rows:
                        await cur.execute("insert into split_rows(org_id," + ",".join(fields) + ") values('local'," +
                            ",".join(["%s"] * len(fields)) + ")", tuple(json.dumps(row[key]) if isinstance(row[key], (dict, list))
                            else row[key] for key in fields))
                    if decision == "contract_clear":
                        await cur.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json,raw_json) "
                            "values('local',%s,'[]','{}')", (chosen["row_id"],))
                    await cur.execute("select to_jsonb(s) as value from split_rows s order by row_id")
                    before = await cur.fetchall()
            capture = manifest()
            capture["capture"]["records"][0]["fields"]["vendor"] = "Contract Supplier"
            response = await apply_business_file_import(repo, parse(capture),
                user=UserContext(user_id="actor", role="super_admin"),
                impact=ImpactGraph().resolve("import", "contract_ledger"),
                operation_id="partial-manual-source-group", diagnostics_id="partial-manual-source-group",
                actor_session_id="test-session")
            job = next(j for j in response["queued_jobs"] if j["job_type"] == "rebuild_split_rows")
            async with repo._pool.connection() as conn:
                result = await run_compute_projection_jobs(conn, max_jobs=1, target_job_id=job["job_id"], worker_id="manual-group-test")
                assert result.completed == 1 and result.failed == 0, result.model_dump()
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    async def read_projection():
                        await cur.execute("select row_id,parent_row_id,level,is_leaf,split_amount,is_user_modified,"
                            "recognized_project_id,recognized_cost_code,warning_flags,contract_allocation "
                            "from business_flow_projection_leaf_rows order by sort_order,row_id")
                        return await cur.fetchall()

                    projected = await read_projection()
                    expected_ids = {row["row_id"] for row in rows if not row["is_deleted"]}
                    assert {row["row_id"] for row in projected} == expected_ids
                    assert len(projected) == len(expected_ids)
                    assert not projected[0]["is_leaf"]
                    assert sum(float(row["split_amount"]) for row in projected if row["is_leaf"]) == {
                        "amount": 105, "delete_one": 40, "delete_all": 0}.get(decision, 100)
                    persisted = {row["row_id"]: row for row in rows}
                    for row in projected:
                        old = persisted[row["row_id"]]
                        assert (row["parent_row_id"], row["level"], float(row["split_amount"]), row["is_user_modified"]) == (
                            old["parent_row_id"], old["level"], old["split_amount"], bool(old["is_user_modified"]))
                        flags = row["warning_flags"]
                        if isinstance(flags, str):
                            flags = json.loads(flags)
                        assert flags[:2] == ["old-diagnostic", "manual_source_item_mapping_required"]
                        assert row["contract_allocation"] == {}
                        if row["is_leaf"]:
                            selected = row["row_id"] == chosen["row_id"]
                            assert row["recognized_project_id"] == (
                                "" if selected and decision == "project_clear" else "S0047")
                            assert row["recognized_cost_code"] == (
                                "" if selected and decision == "code_clear" else
                                "old-code" if selected and decision == "contract_clear" else "06-11-0030")
                    await rebuild_flow_leaf_projection(cur, source_key="payment_lark", output_revision=100)
                    assert await read_projection() == projected
                    await cur.execute("select to_jsonb(s) as value from split_rows s order by row_id")
                    assert await cur.fetchall() == before
                    await cur.execute("select amount,raw_json from source_transactions where record_key=%s", (source["record_key"],))
                    observed = await cur.fetchone()
                    assert observed["amount"] == source["amount"] and observed["raw_json"] == source["raw_json"]
                    if decision == "contract_clear":
                        await cur.execute("select contract_ids_json,is_deleted from cloud_contract_row_overrides where row_id=%s", (chosen["row_id"],))
                        saved = await cur.fetchone()
                        assert json.loads(saved["contract_ids_json"]) == [] and not saved["is_deleted"]
        finally:
            await repo._pool.close()

    _run_async(work())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("case,decision", [("madrone", None), ("millar", None), ("mancuso", None),
    ("madrone", "user"), ("madrone", "manual_override"), ("madrone", "clear"), ("madrone", "ignored")])
def test_project_resolution_job_refreshes_retained_own_names_without_changing_tree(postgres_dsn, case, decision):
    from decimal import Decimal

    from business_api.compute_projection_jobs import run_compute_projection_jobs
    from business_api.models import ComputeJobStartRequest

    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        source, rows, projects, target_id, project_id = retained_project_name_inputs(case, decision)
        try:
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    for project in projects:
                        await cur.execute("insert into cloud_project_master(org_id,project_id,project_name,raw_json) "
                            "values('local',%s,%s,'{}')", (project["project_id"], project["project_name"]))
                    await cur.execute("insert into source_transactions(record_key,source_key,source_record_id,request_no,"
                        "amount,status,raw_json) values(%s,%s,%s,%s,%s,%s,%s::jsonb)",
                        tuple(source[key] for key in ("record_key", "source_key", "source_record_id", "request_no",
                            "amount", "status")) + (json.dumps(source["raw_json"]),))
                    fields = tuple(rows[0])
                    for row in rows:
                        await cur.execute("insert into split_rows(org_id," + ",".join(fields) + ") values('local'," +
                            ",".join(["%s"] * len(fields)) + ")", tuple(json.dumps(row[key]) if isinstance(row[key], (dict, list))
                            else row[key] for key in fields))
                    await cur.execute("select to_jsonb(s) as value from split_rows s order by row_id")
                    before = await cur.fetchall()
                    await cur.execute("select to_jsonb(s) as value from source_transactions s")
                    source_before = await cur.fetchall()
            user = UserContext(user_id="actor", role="super_admin")
            for kind in ("fingerprint_source_rows", "rebuild_project_resolution"):
                queued = await repo.queue_compute_job(ComputeJobStartRequest(job_type=kind,
                    source_key=source["source_key"], idempotency_key="retained-project:" + kind),
                    user=user, operation_id="retained-project", diagnostics_id="retained-project")
                async with repo._pool.connection() as conn:
                    result = await run_compute_projection_jobs(conn, target_job_ids=(queued.job_id,), max_jobs=1)
                    assert result.completed == 1 and result.failed == 0, result.model_dump_json()
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select * from business_flow_projection_leaf_rows order by sort_order,row_id")
                    projected = await cur.fetchall()
                    saved = {row["row_id"]: row for row in rows if not row["is_deleted"]}
                    assert {row["row_id"] for row in projected} == set(saved)
                    target = next(row for row in projected if row["row_id"] == target_id)
                    expected = saved[target_id]
                    assert target["recognized_project_id"] == (expected["recognized_project_id"] if decision else project_id)
                    assert target["recognized_project_state"] == (expected["recognized_project_state"] if decision else "confirmed")
                    for row in projected:
                        old = saved[row["row_id"]]
                        assert (row["parent_row_id"], row["level"], row["project_name"], row["split_amount"], row["is_user_modified"]) == (
                            old["parent_row_id"], old["level"],
                            next(p["project_name"] for p in projects if p["project_id"] == row["recognized_project_id"])
                            if row["is_leaf"] and row["recognized_project_state"] == "confirmed"
                            else old["recognized_project_name"] if row["is_leaf"] and old["recognized_project_state"] == "user"
                            else old["project_name"],
                            Decimal(str(old["split_amount"])), bool(old["is_user_modified"]))
                        if old["recognized_project_state"] == "user":
                            assert (row["recognized_project_id"], row["recognized_project_state"]) == (old["recognized_project_id"], "user")
                        if row["is_leaf"]:
                            assert row["recognized_cost_code"] == old["recognized_cost_code"]
                            assert row["contract_allocation"] == (old["raw_json"] or {}).get("contract_allocation", {})
                    await cur.execute("select to_jsonb(s) as value from split_rows s order by row_id")
                    assert await cur.fetchall() == before
                    await cur.execute("select to_jsonb(s) as value from source_transactions s")
                    assert await cur.fetchall() == source_before
        finally:
            await repo._pool.close()

    _run_async(work())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("root_level", [0, 1, 2])
@pytest.mark.parametrize("active_child", [False, True])
def test_actual_speed_unsplit_root_preserves_tombstones_and_manual_authority(postgres_dsn, root_level, active_child):
    from decimal import Decimal

    from business_api.flow_leaf_projection import rebuild_flow_leaf_projection

    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        rows = retained_unsplit_speed_tree()
        rows[0]["level"] = root_level
        if active_child:
            rows[1]["is_deleted"] = 0
        def rich(value):
            return [{"type": "text", "text": value}]
        raw = {"_original_form": {"schema": "costflow.original-form.v1",
            "source_identity": ["speed_lark", "844278875827670684"], "unique_request_match": True,
            "source_id": "speed_3", "record": {"record_id": "recvfFmMXc6Cag", "fields": {
                "Request No.": rich("202604020094"), "Status": "Approved",
                "Vendor Name": rich("JL Lath & Plastering"), "Project Name": rich("1343 Poplar Avenue"),
                "Confirm Total Amount": 11660.8, "Payment Details": rich("Payment Details1"),
                "Payment Details-Amount": rich("11660.80"),
                "Payment Details-Hard Cost Cost Code": rich("07-24-0030 Finishes - Stucco - Stucco Subcontractor"),
                "Payment Details-Reason for payment": rich("Stucco Works\nContract Amount: $29,152.00")}}}}
        try:
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name,raw_json) "
                        "values('local','S0176','S0176','1343 Poplar Avenue, Sunnyvale, CA 94087','{}')")
                    await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level,sort_index) "
                        "values('local','07-24-0000','Stucco',2,0)")
                    await cur.execute("insert into source_transactions(record_key,source_key,source_record_id,request_no,amount,raw_json) "
                        "values(%s,'speed_lark','844278875827670684','202604020094','11660.8',%s::jsonb)",
                        (rows[0]["record_key"], json.dumps(raw)))
                    fields = tuple(rows[0])
                    for row in rows:
                        await cur.execute("insert into split_rows(org_id," + ",".join(fields) + ") values('local'," +
                            ",".join(["%s"] * len(fields)) + ")", tuple(json.dumps(row[key]) if isinstance(row[key], (dict, list))
                            else row[key] for key in fields))
                    await cur.execute("select to_jsonb(s) as value from split_rows s order by row_id")
                    before = await cur.fetchall()
                    expected_ids = {row["row_id"] for row in rows if not row["is_deleted"]}
                    for revision in (372, 373):
                        count = await rebuild_flow_leaf_projection(cur, source_key="speed_lark", output_revision=revision)
                        assert count == len(expected_ids)
                        await cur.execute("select row_id,parent_row_id,level,is_leaf,split_amount,is_user_modified,"
                            "project_name,cost_code,recognized_project_id,recognized_project_state,recognized_project_name,"
                            "recognized_cost_code,recognized_cost_code_state,recognized_cost_code_desc "
                            "from business_flow_projection_leaf_rows order by sort_order,row_id")
                        projected = await cur.fetchall()
                        assert {row["row_id"] for row in projected} == expected_ids
                        assert projected[0]["is_leaf"] is (root_level == 0 and not active_child)
                        expected_total = Decimal("5830.40") if active_child else Decimal("11660.80") if root_level == 0 else Decimal(0)
                        assert sum(Decimal(str(row["split_amount"])) for row in projected if row["is_leaf"]) == expected_total
                        for row in projected:
                            old = next(item for item in rows if item["row_id"] == row["row_id"])
                            expected = dict(old)
                            if row["is_leaf"] and old["recognized_project_state"] == "user":
                                expected["project_name"] = old["recognized_project_name"]
                            if root_level == 0 and not active_child:
                                # The original 0030 code is absent from this fixture's
                                # dictionary. The old confirmed 0000 is not a user edit.
                                expected.update(recognized_cost_code="07-24-0030", recognized_cost_code_state="original",
                                                recognized_cost_code_desc="Finishes - Stucco - Stucco Subcontractor")
                            assert all(row[key] == expected[key] for key in row if key not in {"is_leaf", "split_amount"})
                            assert Decimal(str(row["split_amount"])) == Decimal(str(old["split_amount"]))
                        await cur.execute("select to_jsonb(s) as value from split_rows s order by row_id")
                        assert await cur.fetchall() == before
                    await cur.execute("select amount,raw_json from source_transactions where record_key=%s", (rows[0]["record_key"],))
                    original = await cur.fetchone()
                    assert original["amount"] == "11660.8" and original["raw_json"] == raw
        finally:
            await repo._pool.close()

    _run_async(work())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("manual_code,source_amount,amount_origin,item_amount_missing", [
    (False, "11660.8", None, False), (True, "11660.8", None, False), (False, "12000", "auto", False),
    (False, "11660.8", None, True)], ids=["False-11660.8-None", "True-11660.8-None", "False-12000-auto",
        "False-11660.8-None-missing-item-amount"])
def test_flow_and_contract_jobs_keep_original_exact_code_or_real_manual_choice(
    postgres_dsn, monkeypatch, manual_code, source_amount, amount_origin, item_amount_missing,
):
    from decimal import Decimal

    from business_api.compute_projection_jobs import run_compute_projection_jobs
    from business_api.models import ComputeJobStartRequest
    from business_api.project_rollup_jobs import (
        compute_project_financial_facts,
        load_project_financial_inputs,
    )

    expected_amount = Decimal(source_amount)
    expected_minor = int(expected_amount * 100)
    if amount_origin == "auto":
        monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")

    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        source, rows, projects, codes, vendors, contracts = retained_exact_code_inputs()
        if manual_code:
            rows[0]["recognized_cost_code_state"] = "user"
        if amount_origin == "auto":
            source["amount"] = source_amount
            original_fields = source["raw_json"]["_original_form"]["record"]["fields"]
            original_fields["Confirm Total Amount"] = float(source_amount)
            original_fields["Payment Details-Amount"] = source_amount
            rows[0]["leaf_overrides_json"] = {"__amount_origin_v1": amount_origin}
        if item_amount_missing:
            source["raw_json"]["_original_form"]["record"]["fields"].pop("Payment Details-Amount")
        try:
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_name,raw_json) "
                        "values('local','S0176',%s,'{}')", (projects[0]["project_name"],))
                    for code in codes:
                        await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level,sort_index) "
                            "values('local',%s,%s,%s,0)", (code["code"], code["description"], code["level"]))
                    await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                        "values('local',%s,%s)", (vendors[0]["vendor_id"], vendors[0]["vendor_name"]))
                    for contract in contracts:
                        await cur.execute("insert into cloud_contract_ledger(org_id,id,project_id,contract_name,"
                            "contract_amount,vendor_id,award_status,raw_json) values('local',%s,'S0176',%s,20000,'V1','中标',%s)",
                            (contract["contract_id"], contract["contract_name"], json.dumps(contract["contract_raw_json"])))
                        await cur.execute("insert into cloud_contract_ledger_lines(org_id,id,contract_id,project_id,"
                            "scope_cost_code,split_amount,raw_json) values('local',%s,%s,'S0176',%s,20000,'{}')",
                            (contract["line_id"], contract["contract_id"], contract["scope_cost_code"]))
                    await cur.execute("insert into source_transactions(record_key,source_key,source_record_id,request_no,"
                        "amount,status,payee,flow_type,desc_reason,desc_details,raw_json) "
                        "values(%s,'speed_lark',%s,%s,%s,'Approved','Supplier','Speed Lark','','',%s::jsonb)",
                        (source["record_key"], source["source_record_id"], source["request_no"], source["amount"],
                         json.dumps(source["raw_json"])))
                    fields = tuple(rows[0])
                    for row in rows:
                        await cur.execute("insert into split_rows(org_id," + ",".join(fields) + ") values('local'," +
                            ",".join(["%s"] * len(fields)) + ")", tuple(json.dumps(row[key]) if isinstance(row[key], (dict, list))
                            else row[key] for key in fields))
                    await cur.execute("select to_jsonb(s) as value from split_rows s order by row_id")
                    before = await cur.fetchall()
            user = UserContext(user_id="actor", role="super_admin")
            for kind in ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution",
                         "recalculate_supplier_rollups", "recalculate_contract_rollups"):
                queued = await repo.queue_compute_job(ComputeJobStartRequest(job_type=kind,
                    idempotency_key="unsplit-exact-code:" + kind,
                    source_key="speed_lark" if kind in {"fingerprint_source_rows", "rebuild_split_rows"} else ""),
                    user=user, operation_id="unsplit-exact-code", diagnostics_id="unsplit-exact-code")
                async with repo._pool.connection() as conn:
                    done = await run_compute_projection_jobs(conn, target_job_ids=(queued.job_id,), max_jobs=1)
                    assert done.completed == 1 and done.failed == 0, done.model_dump_json()
                    if kind == "rebuild_split_rows":
                        async with conn.cursor() as cur:
                            await cur.execute("select recognized_cost_code,split_amount from business_flow_projection_leaf_rows where is_leaf")
                            assert await cur.fetchall() == [{
                                "recognized_cost_code": "07-24-0000" if manual_code else "07-24-0030",
                                "split_amount": expected_amount}]
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    expected_code = "07-24-0000" if manual_code else "07-24-0030"
                    expected_contract = contracts[1 if manual_code else 0]["contract_id"]
                    await cur.execute("select row_id,is_leaf,split_amount,cost_code,recognized_cost_code,recognized_cost_code_state,"
                        "contract_allocation,source_key,record_key,record_id from business_flow_projection_leaf_rows")
                    projected = await cur.fetchall()
                    assert len(projected) == 1 and projected[0]["is_leaf"]
                    assert projected[0]["row_id"] == rows[0]["row_id"]
                    assert projected[0]["split_amount"] == expected_amount
                    assert projected[0]["cost_code"] == rows[0]["cost_code"]
                    assert projected[0]["recognized_cost_code"] == expected_code
                    assert projected[0]["recognized_cost_code_state"] == ("user" if manual_code else "confirmed")
                    await cur.execute("select contract_ids_json,allocations_json from business_contract_attribution_rows where row_id=%s",
                        (rows[0]["row_id"],))
                    attribution = await cur.fetchone()
                    assert json.loads(attribution["contract_ids_json"]) == [expected_contract]
                    allocations = json.loads(attribution["allocations_json"])
                    assert len(allocations) == 1
                    assert (allocations[0]["contract_id"], allocations[0]["code"], allocations[0]["amount_minor"]) == (
                        expected_contract, expected_code, expected_minor)
                    if not manual_code:
                        saved = projected[0]["contract_allocation"]
                        assert (saved["contract_id"], saved["code"], saved["amount_minor"]) == (expected_contract, expected_code, expected_minor)
                        if item_amount_missing:
                            assert (projected[0]["source_key"], projected[0]["record_key"], projected[0]["record_id"]) == (
                                source["source_key"], source["record_key"], rows[0]["record_id"])
                            # Row identity is retained above. Both writes refer to the same original form item.
                            source_item_id = f"speed_lark:{source['source_record_id']}:0"
                            assert saved["source_item_id"] == allocations[0]["source_item_id"] == source_item_id
                            assert saved["project_id"] == allocations[0]["project_id"] == "S0176"
                            assert saved["supplier_key"] == "V1"
                            assert saved["contract_line_ids"] == allocations[0]["contract_line_ids"] == [contracts[0]["line_id"]]
                    inputs = await load_project_financial_inputs(cur, ("S0176",))
                    facts = compute_project_financial_facts(inputs)[0]["S0176"]
                    assert facts.paid == expected_amount and facts.incurred == Decimal("40000")
                    await cur.execute("select to_jsonb(s) as value from split_rows s order by row_id")
                    assert await cur.fetchall() == before
                    await cur.execute("select amount,raw_json from source_transactions where record_key=%s", (source["record_key"],))
                    assert await cur.fetchone() == {"amount": source["amount"], "raw_json": source["raw_json"]}
        finally:
            await repo._pool.close()

    _run_async(work())
