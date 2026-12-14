"""Focused readbacks for the independently reproduced contract ledger regressions."""

import asyncio
import base64
import json
import uuid
from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import Workbook
from psycopg import Connection
from psycopg.rows import dict_row

from business_api.analysis_projections import (
    _contract_display_allocations,
    read_cost_scope_contract_rows,
)
from business_api.authority_jobs import _rebuild_contract_attributions
from business_api.file_imports import apply_business_file_import, parse_import_file
from business_api.impact import ImpactGraph
from business_api.models import UserContext
from business_api.postgres_read_models import PostgresReadModelProvider, _a8_scope_hash
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_rollup_jobs import _load_p1_project_financial_facts
from business_api.repository import MutationRejected
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_business_api_read_models import _client, _headers
from tests.test_contract_financial_rollup import CODE, _source_contract
from tests.test_master_edit_history_postgres import _commit

postgres_dsn = _postgres_dsn
PROJECT = "project-1"
USER = UserContext(user_id="contract-acceptance", role="super_admin", project_ids=[PROJECT])


def test_contract_ledger_https_paginates_empty_and_null_projects(postgres_dsn):
    contracts = [
        ("contract-f", "project-2"),
        ("contract-d", PROJECT),
        ("contract-c", ""),
        ("contract-a", ""),
        ("contract-e", PROJECT),
        ("contract-b", None),
    ]
    with Connection.connect(postgres_dsn) as conn, conn.cursor() as cur:
        cur.executemany(
            "insert into cloud_contract_ledger(id,org_id,project_id) values(%s,'local',%s)",
            contracts,
        )
    provider = PostgresReadModelProvider(postgres_dsn)
    try:
        client = _client(read_model_provider=provider)
        path = "/read-models/contract-ledger"

        def page(**params):
            return client.get(path, params={"limit": 2, **params}, headers=_headers())

        first = page()
        assert first.status_code == 200
        payload = first.json()["payload"]
        first_cursor = payload["next_cursor"]
        assert first_cursor
        observed = [(row["id"], row["project_id"]) for row in payload["contracts"]]
        for _ in range(2):
            assert payload["has_more"] and payload["next_cursor"]
            following = page(cursor=payload["next_cursor"])
            assert following.status_code == 200
            payload = following.json()["payload"]
            observed.extend((row["id"], row["project_id"]) for row in payload["contracts"])
        assert observed == sorted(contracts)
        assert not payload["has_more"] and not payload["next_cursor"]

        scoped = page(project_ids=PROJECT)
        assert scoped.status_code == 200
        assert [row["id"] for row in scoped.json()["payload"]["contracts"]] == ["contract-d", "contract-e"]
        wrong_scope = page(cursor=first_cursor, project_ids=PROJECT)
        assert wrong_scope.status_code == 400
        assert wrong_scope.json()["code"] == "invalid_cursor"

        key = json.loads(base64.urlsafe_b64decode(first_cursor + "=" * (-len(first_cursor) % 4)))
        for invalid in (
            ["wrong-revision", *key[1:]],
            [*key[:-1], ""],
            [*key[:2], None, key[-1]],
            [key[0], _a8_scope_hash("contract_ledger:"), "project-1", "contract-d"],
        ):
            cursor = base64.urlsafe_b64encode(json.dumps(invalid).encode()).decode().rstrip("=")
            response = page(cursor=cursor)
            assert response.status_code == 400
            assert response.json()["code"] == "invalid_cursor"
        malformed = page(cursor="not-a-cursor")
        assert malformed.status_code == 400
        assert malformed.json()["code"] == "invalid_cursor"
    finally:
        provider.close()


async def _setup(repository):
    async with repository._pool.connection() as conn:
        await conn.execute("update cloud_project_master set project_name='Acceptance House',revision=revision+1 "
                           "where project_id=%s", (PROJECT,))
        await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) "
                           "values('local',%s,'Acceptance scope',3) on conflict do nothing", (CODE,))


async def _financial(repository):
    async with repository._pool.connection() as conn, conn.cursor() as cur:
        result, _, _, _ = await _load_p1_project_financial_facts(cur, (PROJECT,))
        return result[PROJECT]


async def _import(repository, rows, *, with_detail=False, name="Acceptance contract"):
    book = Workbook()
    sheet = book.active
    header = ["Project", "Scope", "Vendor", "Contract Amount", "Award Status"]
    sheet.append(header + (["Cost Code", "Line Amount"] if with_detail else []))
    for vendor, status in rows:
        sheet.append(["Acceptance House", name, vendor, 100, status] + ([CODE, 100] if with_detail else []))
    data = BytesIO()
    book.save(data)
    data.seek(0)
    parsed = parse_import_file(import_type="contract_ledger", filename="acceptance.xlsx", stream=data)
    return await apply_business_file_import(
        repository, parsed, user=USER, impact=ImpactGraph().resolve("import", "contract_ledger"),
        operation_id=uuid.uuid4().hex, diagnostics_id=uuid.uuid4().hex, idempotency_key=uuid.uuid4().hex,
    )


async def _ledger(provider):
    return (await asyncio.to_thread(provider.contract_ledger, project_ids=(PROJECT,)))["contracts"]


@pytest.mark.parametrize(("original_awarded", "status", "category"),
                         [(True, "投标中", "reviewing"), (True, "未中标", "lost"), (True, "", ""),
                          (False, "中标", "unknown")])
def test_feishu_status_edit_removes_commitment_and_keeps_actuals(postgres_dsn, original_awarded, status, category):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        provider = PostgresReadModelProvider(postgres_dsn)
        try:
            await _setup(repository)
            original = _source_contract("accepted-sfh", 100, awarded=original_awarded)
            cid, lid = original["contract_id"], original["line_id"]
            evidence = json.dumps(original["contract_raw_json"])
            async with repository._pool.connection() as conn:
                await conn.execute(
                    "insert into cloud_contract_ledger(id,org_id,project_id,contract_name,contract_amount,"
                    "vendor_id,vendor_name,award_status,raw_json) values(%s,'local',%s,'SFH contract',100,"
                    "'supplier-1','Supplier',%s,%s)", (cid, PROJECT, "中标" if original_awarded else "", evidence),
                )
                await conn.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id,"
                                   "scope_cost_code,split_amount) values(%s,'local',%s,%s,%s,100)",
                                   (lid, cid, PROJECT, CODE))
                for index, amount in enumerate((25, -5), 1):
                    await _add_payment(conn, index, "supplier-1", "Supplier", amount)
                    await conn.execute("insert into business_contract_attribution_rows(org_id,row_id,project_id,"
                                       "contract_ids_json,output_revision) values('local',%s,%s,%s,1)",
                                       (f"acceptance-leaf-{index}", PROJECT, json.dumps([cid])))
            before = await _financial(repository)
            assert (before.incurred, before.paid) == (Decimal(100 if original_awarded else 20), Decimal(20))
            head = next(row for row in await _ledger(provider) if row["id"] == cid)
            await _commit(repository, USER, "contract_ledger", cid, revision=head["revision"], payload={
                "project_id": PROJECT, "field_key": "award_status", "new_value": status,
            })
            head = next(row for row in await _ledger(provider) if row["id"] == cid)
            assert head["effective_award_status"] == category
            after = await _financial(repository)
            assert (after.incurred, after.paid) == (Decimal(20), Decimal(20))
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await _rebuild_contract_attributions(cur, project_ids=(PROJECT,), output_revision=2)
                await cur.execute("select contract_ids_json from business_contract_attribution_rows")
                assert all(not json.loads(row["contract_ids_json"]) for row in await cur.fetchall())
                await cur.execute("select raw_json from cloud_contract_ledger where id=%s", (cid,))
                assert (await cur.fetchone())["raw_json"] == evidence
        finally:
            provider.close()
            await repository._pool.close()
    _run_async(scenario())


def test_awarded_ordinary_file_is_visible_in_cost_code_display(postgres_dsn):
    async def prepare():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _setup(repository)
            await _import(repository, [("Unique Supplier", "Awarded")], with_detail=True)
            result = await _financial(repository)
            assert result.incurred == Decimal(100)
        finally:
            await repository._pool.close()
    _run_async(prepare())

    with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
        rows = read_cost_scope_contract_rows(lambda sql, args: conn.execute(sql, args).fetchall(),
                                             org_id="local", project_ids=(PROJECT,))
        display = _contract_display_allocations(rows, cost_code_rows=[{"code": CODE}], project_ids=(PROJECT,))
    assert [(row["leaf_code"], row["commitment"], row["total_amount"]) for row in display] == [(CODE, 100, 100)]


async def _add_payment(conn, index, vendor_id, vendor_name, amount):
    record, leaf = f"acceptance-payment-{index}", f"acceptance-leaf-{index}"
    await conn.execute("insert into source_transactions(org_id,source_key,record_key,flow_type,status,amount,payee) "
                       "values('local','ramp',%s,'Ramp','Approved',%s,%s)", (record, str(amount), vendor_name))
    await conn.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,row_id,"
                       "level,sort_order,is_leaf,recognized_project_id,recognized_project_name,recognized_project_state,"
                       "recognized_cost_code,cost_code,split_amount,output_revision) "
                       "values('local','ramp',%s,%s,%s,0,0,true,%s,'Acceptance House','confirmed',%s,%s,%s,1)",
                       (record, index, leaf, PROJECT, CODE, CODE, amount))
    await conn.execute("insert into business_vendor_resolution_rows(org_id,source_key,record_key,record_id,"
                       "recognized_vendor_id,recognized_vendor_name,recognized_vendor_state,flow_output_revision,output_revision) "
                       "values('local','ramp',%s,%s,%s,%s,'confirmed',1,1)",
                       (record, index, vendor_id, vendor_name))


def test_same_named_suppliers_stay_ambiguous_in_lookup_and_attribution(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        provider = PostgresReadModelProvider(postgres_dsn)
        try:
            await _setup(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values"
                                   "('local','duplicate-a','Same Supplier'),('local','duplicate-b','Same Supplier')")
                await _add_payment(conn, 1, "duplicate-a", "Same Supplier", 25)
                await _add_payment(conn, 2, "duplicate-b", "Same Supplier", 40)
            await _import(repository, [("Same Supplier", "Awarded")], with_detail=True)
            head = next(row for row in await _ledger(provider) if row["contract_name"] == "Acceptance contract")
            assert head["vendor_id"] == ""
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await _rebuild_contract_attributions(cur, project_ids=(PROJECT,), output_revision=1)
                await cur.execute("select row_id,contract_ids_json from business_contract_attribution_rows order by row_id")
                auto_links = [(row["row_id"], json.loads(row["contract_ids_json"])) for row in await cur.fetchall()]
            assert (head["recognized_vendor_id"], head["recognized_vendor_state"], auto_links) == ("", "ambiguous", [])
            async with repository._pool.connection() as conn:
                await conn.execute("update cloud_vendor_master set vendor_name='Selected Supplier' "
                                   "where org_id='local' and vendor_id='duplicate-b'")
            await _commit(repository, USER, "contract_vendor_resolution_override", head["id"],
                          payload={"contract_id": head["id"], "project_id": PROJECT,
                                   "field_key": "recognized_vendor_name", "new_value": "Selected Supplier"})
            async with repository._pool.connection() as conn:
                await conn.execute("update cloud_vendor_master set vendor_name='Same Supplier' "
                                   "where org_id='local' and vendor_id='duplicate-b'")
            head = next(row for row in await _ledger(provider) if row["id"] == head["id"])
            assert (head["recognized_vendor_id"], head["recognized_vendor_state"]) == ("duplicate-b", "user")
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await _rebuild_contract_attributions(cur, project_ids=(PROJECT,), output_revision=2)
                await cur.execute("select row_id,contract_ids_json from business_contract_attribution_rows order by row_id")
                assert [(row["row_id"], json.loads(row["contract_ids_json"])) for row in await cur.fetchall()] == [
                    ("acceptance-leaf-2", [head["id"]]),
                ]
        finally:
            provider.close()
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("statuses", [("Awarded", "Not awarded"), ("Not awarded", "Awarded")])
def test_conflicting_header_only_duplicate_is_rejected_in_both_orders(postgres_dsn, statuses):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        provider = PostgresReadModelProvider(postgres_dsn)
        try:
            await _setup(repository)
            with pytest.raises(MutationRejected) as rejected:
                await _import(repository, [("Unique Supplier", status) for status in statuses])
            assert rejected.value.code == "contract_file_identity_ambiguous"
            assert await _ledger(provider) == []

            await _import(repository, [("Unique Supplier", "Awarded")] * 2)
            saved = await _ledger(provider)
            assert [(row["effective_award_status"], row["contract_amount"]) for row in saved] == [("won", 100)]
        finally:
            provider.close()
            await repository._pool.close()
    _run_async(scenario())
