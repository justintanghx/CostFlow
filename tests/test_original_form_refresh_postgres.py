"""Actual source import transaction with an official-reader test double, no API calls."""
import pytest

from business_api.impact import ImpactGraph
from business_api.models import SourceImportRequest, SourceInventoryRequest, UserContext
from business_api.original_form_refresh import refresh_original_forms
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.source_import_changes import FLOW_TRANSACTION_COLUMNS, source_content_hash
from business_api.source_refresh import PostgresSourceRefresh
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_original_form_evidence_binding import group

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["093_source_schedule"], indirect=True)
@pytest.mark.parametrize("nightly", [False, True])
def test_native_page_add_update_recall_and_replay(postgres_dsn, nightly, monkeypatch):
    from uuid import UUID

    from psycopg.types.json import Jsonb

    from business_api.native_approval_import import import_archived_page
    from tests.test_business_api_postgres_roundtrip import _schema_scoped_sql
    from tests.test_source_generation_lease_postgres import (
        _install_refresh_schema,
        _refresh_test_admin,
    )

    _install_refresh_schema(postgres_dsn)
    with _refresh_test_admin(postgres_dsn) as conn:
        schema = conn.execute("select current_schema()").fetchone()[0]
        for path in ("095_native_approval_instances", "096_native_approval_progress", "097_native_currency_confirmation"):
            conn.execute(_schema_scoped_sql("business_api/sql/" + path + ".sql",schema))
    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        repo.source_refresh = PostgresSourceRefresh(repo._pool)
        user = UserContext(user_id="native-test", role="admin")
        template = "ea761c59-6afc-4c28-80e0-ebbbcc799443"
        code = str(UUID(int=123))
        data = {"instance_code":code,"approval_code":template,"serial_number":"T123","start_time":"10",
                "status":"APPROVED","form":[{"name":"Confirm Total Amount","value":40,"ext":{"currency":"USD"}},
                {"name":"Vendor Name","value":"Test Vendor"},{"type":"fieldList","id":"details","name":"Payment Details",
                 "value":[[{"name":"Amount","value":40},{"name":"Project Name","value":"Test"}]]}]}
        async def check():
            pass
        page = None
        if nightly:
            from datetime import time
            from uuid import uuid4

            from business_api.api_source_nightly_schedule import ApiSourceNightlySchedule
            from business_api.native_approval_import import NativeSchedulePage
            for name in ("BUSINESS_API_LARK_API_SYNC_ENABLED","BUSINESS_API_LARK_SOURCE_NIGHTLY_ENABLED",
                         "BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED"):
                monkeypatch.setenv(name,"1")
            async def actor(user_id):
                assert user_id == user.user_id
                return user
            schedule = ApiSourceNightlySchedule(repo._pool, repository=repo, current_actor_resolver=actor)
            # A supplier-only reader cannot authorize an approval capture.
            assert schedule._actor_reader("speed_lark") is None
            assert schedule._actor_reader("payment") is None
            schedule = ApiSourceNightlySchedule(repo._pool, repository=repo,
                                                native_actor_resolvers={"speed_lark": actor})
            await schedule.configure("speed_lark",enabled=True,user=user,time_zone="UTC",local_time=time(0),
                expected_config_revision=0,bind_import_actor=True,actor_session_id="test-session")
            await schedule.request_update("speed_lark",str(uuid4()),user=user,requested_by=user,actor_session_id="test-session")
            claim = await schedule.claim("speed_lark",user=user)
            assert claim is not None
            page = NativeSchedulePage(schedule,claim,template,"tenant",(code,))
        async def run():
            return await import_archived_page(repo,user,"" if nightly else "test-session","tenant",
                                              template,[code],check,schedule_page=page)
        try:
            async with repo._pool.connection() as conn:
                await conn.execute("""insert into business_native_approval_instances
                    (org_id,tenant_key,instance_code,approval_code,serial_number,instance,observed_at)
                    values('local','tenant',%s,%s,'T123',%s,now())""",(code,template,Jsonb(data)))
            if nightly:
                import asyncio

                finish = repo.source_refresh.finish
                compare = repo.compare_source_inventory
                operate = repo.source_refresh.operate
                renewed = asyncio.Event()

                async def observe_renewal(**kwargs):
                    result = await operate(**kwargs)
                    if kwargs["action"] == "renew":
                        assert kwargs["scheduled_original_forms"] is page
                        renewed.set()
                    return result

                async def wait_for_renewal(*args, **kwargs):
                    await asyncio.wait_for(renewed.wait(), timeout=5)
                    return await compare(*args, **kwargs)

                async def finish_while_renewing(cur, context, **kwargs):
                    # Use another actual connection while all the import writes are pending.
                    await asyncio.wait_for(schedule.heartbeat(claim, user=user), timeout=5)
                    return await finish(cur, context, **kwargs)

                with monkeypatch.context() as patch:
                    patch.setattr("business_api.native_approval_import._PAGE_RENEW_SECONDS", 0.1)
                    patch.setattr(repo.source_refresh, "operate", observe_renewal)
                    patch.setattr(repo, "compare_source_inventory", wait_for_renewal)
                    patch.setattr(repo.source_refresh, "finish", finish_while_renewing)
                    first = await run()
            else:
                first = await run()
            assert first.changed_record_keys == ["speed_lark:request:t123"] and first.queued_jobs
            assert not first.authoritative_readback["native_approval_failures"]
            # A replay must not supplement suppliers from unrelated approvals
            # in the same source, even before the preceding jobs have finished.
            async def unrelated_supplier_scan(*args, **kwargs):
                raise AssertionError("unexpected source-wide supplier repair on native page replay")

            with monkeypatch.context() as patch:
                patch.setattr("business_api.supplier_master.supplement_refresh_suppliers", unrelated_supplier_scan)
                second = await run()
            assert not second.business_changed and not second.queued_jobs
            data["status"] = "REVERTED"
            data["form"][0]["value"] = data["form"][-1]["value"][0][0]["value"] = 55
            async with repo._pool.connection() as conn:
                await conn.execute("update business_native_approval_instances set instance=%s,applied=false where instance_code=%s",
                                   (Jsonb(data),code))
            third = await run()
            assert third.changed_record_keys == first.changed_record_keys and third.queued_jobs
            async with repo._pool.connection() as conn:
                row = await (await conn.execute("select amount,status,raw_json from source_transactions where request_no='T123'")).fetchone()
                assert float(row["amount"]) == 55 and row["status"] == "Recalled"
                assert row["raw_json"]["_original_form"]["native_details"][0]["amount"] == 55

            if not nightly:
                from types import SimpleNamespace

                from business_api import native_approval_instances as native
                from business_api.lark_provider import LarkSettings
                from business_api.native_approval_schedule import process_window_page
                from business_api.source_refresh_router import NativeApprovalPage

                settings = SimpleNamespace(org_id=user.org_id, tenant_key="tenant")
                reads = []
                class Reader:
                    provider = SimpleNamespace(settings=settings)
                    async def __aenter__(self): return self
                    async def __aexit__(self, *args): pass
                    async def request(self, method, path, *, params, body=None):
                        reads.append(method)
                        if method == "POST":
                            return {"data":{"instance_list":[{"instance":{"code":code}}],"has_more":False}}
                        document = dict(data)
                        if reads.count("GET") < 3:
                            document["serial_number"] = ""
                        return {"data":document}

                monkeypatch.setattr(LarkSettings,"from_env",lambda:settings)
                monkeypatch.setattr(native,"LarkReadTransport",Reader)
                window = NativeApprovalPage(approval_code=template,start_time=1,end_time=1000)
                selected = window.model_copy(update={"archived_instance_codes": [UUID(code)]})
                archive = await native.reproject_archived_page(repo, user, "test-session", selected, check)
                assert archive["archived"] == 1 and not archive["queued_jobs"] and not reads
                with pytest.raises(ValueError, match="archive_selection_changed"):
                    await native.reproject_archived_page(repo, user, "test-session",
                        selected.model_copy(update={"start_time": 11}), check)
                async def advance():
                    return await process_window_page(repo,user,"test-session",window,check)
                failed = await advance()
                assert not failed["complete"] and failed["pending_reads"] == 1 and code in failed["processing_errors"]
                assert (await advance())["retry_failed"]
                finished = await advance()
                assert finished["complete"] and finished["pending_reads"] == 0
                assert reads == ["POST","GET","GET","GET"]
                async with repo._pool.connection() as conn:
                    coverage = await (await conn.execute("select listed,read_count,failed from business_native_approval_windows")).fetchone()
                    assert dict(coverage) == {"listed":1,"read_count":1,"failed":[]}
                    applied = await (await conn.execute("select applied,processing_error from business_native_approval_instances")).fetchone()
                    assert applied["applied"] and applied["processing_error"] is None
                    assert (await (await conn.execute("select count(*) as n from source_transactions where request_no='T123'")).fetchone())["n"] == 1

            if nightly:
                from types import SimpleNamespace

                from fastapi import FastAPI

                from business_api import native_approval_instances as native
                from business_api.lark_provider import LarkSettings
                from business_api.native_approval_schedule import install_native_schedule
                from costflow.integrations.lark_read_transport import LarkReadError
                settings = SimpleNamespace(org_id=user.org_id,tenant_key="tenant")
                app = FastAPI()
                app.state.repository = repo
                app.state.scheduled_original_import_authorizer = schedule.require_backend_import_authorization
                worker = install_native_schedule(app, lambda: user, "speed_lark", template)
                await schedule.fail(claim, user=user, failure_code="capture_failed",retryable=False)
                await schedule.request_update("speed_lark",str(uuid4()),user=user,requested_by=user,actor_session_id="test-session")
                reads = []
                class Reader:
                    provider = SimpleNamespace(settings=settings)
                    async def __aenter__(self): return self
                    async def __aexit__(self,*args): pass
                    async def request(self, method, path, *, params, body=None):
                        if method == "POST":
                            assert path.endswith("/instances/query") and body["with_revoked_instance"]
                            reads.append("list")
                            return {"data":{"instance_list":[{"instance":{"code":code}}],"has_more":False}}
                        reads.append("read")
                        if reads.count("read") == 1:
                            raise LarkReadError("lark_read_temporarily_unavailable")
                        return {"data":data}
                monkeypatch.setattr(LarkSettings,"from_env",lambda:settings)
                monkeypatch.setattr(native,"LarkReadTransport",Reader)
                result = await worker.run_once()
                assert result["status"] == "published", result
                assert reads == ["list","read","read"]
                async with repo._pool.connection() as conn:
                    coverage=await (await conn.execute("select complete,listed,read_count,failed from business_native_approval_windows")).fetchone()
                    assert dict(coverage)=={"complete":True,"listed":1,"read_count":1,"failed":[]}
                    from business_api.native_approval_schedule import (
                        _evidence_gaps,
                        _missing_creation_window,
                    )

                    async with conn.transaction(force_rollback=True):
                        await conn.execute("update business_native_approval_instances set applied=false,observed_at=now()")
                        today = (await (await conn.execute("select date_trunc('day', now()) as t")).fetchone())["t"]
                        codes, _ = await _evidence_gaps(conn, settings, template, today)
                        assert codes == {code: "T123"}
                        await conn.execute("""update source_transactions set request_no='202501140073',
                            raw_json='{}',revision=revision+1 where request_no='T123'""")
                        start_ms = 1736812800000
                        failure = {"instance_code": code, "reason": "native_approval_legacy_identity_conflict"}
                        for read in (False, True):
                            await conn.execute("""update business_native_approval_windows
                                set start_ms=%s,end_ms=%s,complete=false,listing_complete=true,failed=%s""",
                                (start_ms, start_ms+86400000, Jsonb([{**failure, "provider_read": read}])))
                            day = await _missing_creation_window(conn, settings, template, start_ms+86400000)
                            assert day == (None if read else (start_ms, start_ms+86400000))
                        pending = await (await conn.execute("select complete,failed from business_native_approval_windows")).fetchone()
                        assert not pending["complete"] and pending["failed"] == [{**failure, "provider_read": True}]
                    # The creation window is already complete. An older archive
                    # whose business binding failed must still get a direct GET.
                    await conn.execute("""update business_native_approval_instances
                        set applied=false,observed_at=now()-interval '2 days' where instance_code=%s""", (code,))
                data["form"][-1]["value"][0][1]["value"] = "120 Orchard Way"
                await schedule.request_update("speed_lark",str(uuid4()),user=user,requested_by=user,actor_session_id="test-session")
                assert (await worker.run_once())["status"] == "published"
                assert reads == ["list", "read", "read", "read"]
                async with repo._pool.connection() as conn:
                    recovered = await (await conn.execute("""select raw_json::jsonb#>>'{_original_form,native_details,0,project}' as project
                        from source_transactions where request_no='T123'""")).fetchone()
                    assert recovered["project"] == "120 Orchard Way"
                    from business_api.flow_leaf_projection import rebuild_flow_leaf_projection

                    async with conn.cursor() as cur:
                        await rebuild_flow_leaf_projection(cur, source_key="speed_lark", output_revision=1,
                            job={"request_scope": {"source_records": [
                                {"source_key": "speed_lark", "record_key": first.changed_record_keys[0]}]}})
                        await cur.execute("""select recognized_project_name,split_amount
                            from business_flow_projection_leaf_rows where is_leaf and record_key=%s""",
                            (first.changed_record_keys[0],))
                        assert [(row["recognized_project_name"], row["split_amount"]) for row in await cur.fetchall()] == [
                            ("120 Orchard Way", 55)]
                await schedule.request_update("speed_lark",str(uuid4()),user=user,requested_by=user,actor_session_id="test-session")
                assert (await worker.run_once())["status"] == "published"
                assert reads == ["list", "read", "read", "read"]
                async with repo._pool.connection() as conn:
                    # A repeatedly failing window must not starve older changes
                    # in approvals whose previous scans completed successfully.
                    start = (await (await conn.execute("select start_ms from business_native_approval_windows")).fetchone())["start_ms"]
                    day = 86400000
                    await conn.execute("""insert into business_native_approval_windows
                        (org_id,tenant_key,approval_code,start_ms,end_ms,complete,listing_complete,last_read)
                        values('local','tenant',%s,%s,%s,true,true,now()-interval '3 days'),
                              ('local','tenant',%s,%s,%s,false,false,now())""",
                        (template,start-2*day,start-day,template,start-day,start))
                await schedule.request_update("speed_lark",str(uuid4()),user=user,requested_by=user,actor_session_id="test-session")
                assert (await worker.run_once())["status"] == "published"
                async with repo._pool.connection() as conn:
                    revisited = await (await conn.execute("""select complete,read_count from business_native_approval_windows
                        where start_ms=%s""",(start-2*day,))).fetchone()
                    assert revisited["complete"] and revisited["read_count"] == 1
                await schedule.request_update("speed_lark",str(uuid4()),user=user,requested_by=user,actor_session_id="test-session")
                claim = await schedule.claim("speed_lark",user=user)
                assert claim
                page = NativeSchedulePage(schedule, claim, template, "tenant", (code,))
                data["form"][0]["value"] = data["form"][-1]["value"][0][0]["value"] = 88
                async with repo._pool.connection() as conn:
                    await conn.execute("update business_native_approval_instances set instance=%s where instance_code=%s",
                                       (Jsonb(data), code))
                    prior_jobs = (await (await conn.execute("select count(*) as n from business_compute_jobs")).fetchone())["n"]

                async def lose_claim_before_commit(cur, context, **kwargs):
                    await asyncio.wait_for(schedule.fail(claim, user=user, failure_code="capture_failed",
                                                          retryable=False), timeout=5)
                    return await finish(cur, context, **kwargs)

                with monkeypatch.context() as patch:
                    patch.setattr(repo.source_refresh, "finish", lose_claim_before_commit)
                    with pytest.raises(ValueError, match="claim_expired"):
                        await run()
                async with repo._pool.connection() as conn:
                    original = await (await conn.execute("select amount from source_transactions where request_no='T123'")).fetchone()
                    assert float(original["amount"]) == 55
                    assert (await (await conn.execute("select count(*) as n from business_compute_jobs")).fetchone())["n"] == prior_jobs
        finally:
            await repo._pool.close()
    _run_async(scenario())



@pytest.mark.parametrize("postgres_dsn", ["093_source_schedule"], indirect=True)
@pytest.mark.parametrize(("untouched_peer", "global_vendor"), [
    (False, False), (True, False), (True, True), (True, "recover"), (True, "mixed"), (True, "successor"),
    (False, "other_source"), (False, "transient"), (True, "directory"), (True, "directory_vendor"),
])
def test_native_pages_resolve_suppliers_before_the_other_page_is_published(postgres_dsn, monkeypatch, untouched_peer, global_vendor):
    from uuid import UUID

    from psycopg.types.json import Jsonb

    from business_api.native_approval_import import import_archived_page
    from business_api.vendor_supplier_jobs import (
        VENDOR_RESOLUTION_COVERAGE_SQL,
        validate_vendor_resolution_coverage,
    )
    from tests.test_business_api_postgres_roundtrip import _schema_scoped_sql
    from tests.test_source_generation_lease_postgres import (
        _install_refresh_schema,
        _refresh_test_admin,
    )

    monkeypatch.setenv("BUSINESS_SOURCE_FLOW_DELTAS", "1")
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    _install_refresh_schema(postgres_dsn)
    with _refresh_test_admin(postgres_dsn) as conn:
        schema = conn.execute("select current_schema()").fetchone()[0]
        for name in ("095_native_approval_instances", "096_native_approval_progress", "097_native_currency_confirmation"):
            conn.execute(_schema_scoped_sql(f"business_api/sql/{name}.sql", schema))

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        repo.source_refresh = PostgresSourceRefresh(repo._pool)
        user = UserContext(user_id="native-test", role="admin")
        template = "ea761c59-6afc-4c28-80e0-ebbbcc799443"
        pages = []

        async def check():
            pass

        async def execute(job_id):
            result = await repo.run_queued_compute_jobs(max_jobs=1, target_job_ids=(job_id,))
            assert [(item.job_id, item.status) for item in result.items] == [(job_id, "succeeded")], result

        try:
            from tests.test_projection_project_concurrency_postgres import _queue_job

            async with repo._pool.connection() as conn:
                await _queue_job(conn, "native-prior-financial", [], request_scope={"publication_mode": "deferred_v1"})
            await execute("native-prior-financial")
            from tests.test_manual_group_source_reprojection import retained_exact_code_inputs

            _, _, sites, codes, _, source_contracts = retained_exact_code_inputs("07-25-0030")
            matched = source_contracts[0]
            if global_vendor in ("directory", "directory_vendor"):
                matched["contract_raw_json"]["_source_contract"].update(
                    display={"vendor_name": "Supplier"}, raw_record={"fields": {"Vendor": "Supplier"}})
            async with repo._pool.connection() as conn:
                for item in codes:
                    await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values('local',%s,%s,%s)",
                                       (item["code"], item["description"], item["level"]))
                await conn.execute("""insert into cloud_contract_ledger(id,org_id,project_id,contract_name,
                    vendor_id,vendor_name,contract_amount,award_status,raw_json) values(%s,'local',%s,%s,'V1','Supplier',20000,'won',%s)""",
                    (matched["contract_id"], sites[0]["project_id"], matched["contract_name"],
                     Jsonb(matched["contract_raw_json"])))
                await conn.execute("""insert into cloud_contract_ledger_lines(id,org_id,contract_id,scope_cost_code,
                    project_id,split_amount) values(%s,'local',%s,%s,%s,20000)""",
                    (matched["line_id"], matched["contract_id"], matched["scope_cost_code"], sites[0]["project_id"]))
            for index in (1, 2):
                code = str(UUID(int=index))
                serial, vendor, project = f"S{index}", f"Historic Vendor {index}", f"Historic Site {index}"
                project_id, vendor_id = f"native-site-{index}", f"native-vendor-{index}"
                if index == 1:
                    project_id, vendor_id, project, vendor = sites[0]["project_id"], "V1", sites[0]["project_name"], "Supplier"
                data = {"instance_code": code, "approval_code": template, "serial_number": serial,
                        "status": "APPROVED", "form": [
                            {"name": "Confirm Total Amount", "value": 40, "ext": {"currency": "USD"}},
                            {"name": "Vendor Name", "value": vendor},
                            {"type": "fieldList", "id": "details", "name": "Payment Details",
                             "value": [[{"name": "Amount", "value": 40}, {"name": "Project Name", "value": project}]]}]}
                async with repo._pool.connection() as conn:
                    if index == 1 or global_vendor != "transient":
                        await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local',%s,%s)",
                                           (project_id, project))
                    await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values('local',%s,%s)",
                                       (vendor_id, vendor))
                    await conn.execute("""insert into business_native_approval_instances
                        (org_id,tenant_key,instance_code,approval_code,serial_number,instance,observed_at)
                        values('local','tenant',%s,%s,%s,%s,now())""", (code, template, serial, Jsonb(data)))
                page = await import_archived_page(repo, user, "test-session", "tenant", template, [code], check)
                jobs = {entry.job_type: entry.job_id for entry in page.queued_jobs}
                pages.append(jobs)
                for stage in ("fingerprint_source_rows", "rebuild_split_rows"):
                    await execute(jobs[stage])
            await execute(pages[0]["rebuild_vendor_resolution"])
            async with repo._pool.connection() as conn:
                coverage = await (await conn.execute(VENDOR_RESOLUTION_COVERAGE_SQL, ("local",))).fetchone()
                with pytest.raises(RuntimeError, match="missing=1"):
                    validate_vendor_resolution_coverage(coverage)
            await execute(pages[1]["rebuild_vendor_resolution"])
            async with repo._pool.connection() as conn:
                coverage = await (await conn.execute(VENDOR_RESOLUTION_COVERAGE_SQL, ("local",))).fetchone()
                assert validate_vendor_resolution_coverage(coverage)["current_resolution_count"] == 2
                child = await (await conn.execute("""select job_id,operation_id from business_compute_jobs
                    where job_type='recalculate_contract_rollups' and request_scope->>'source_contract_attribution_stage'='true'"""
                )).fetchall()
                assert len(child) == 1
            await execute(child[0]["job_id"])
            async with repo._pool.connection() as conn:
                pair = await (await conn.execute("""select a.contract_ids_json::jsonb as ids,
                    l.contract_allocation->>'contract_id' as assigned,l.split_amount
                    from business_flow_projection_leaf_rows l join business_contract_attribution_rows a using(org_id,row_id)
                    where l.is_leaf and l.source_key='speed_lark' and l.record_key='speed_lark:request:s1'""")).fetchone()
                assert pair and pair["ids"] == [pair["assigned"]] == [matched["contract_id"]]
                assert pair["split_amount"] == 40
            if global_vendor == "transient":
                from business_api.project_financial_versions import (
                    _admitted_raw_financial_groups,
                )

                await execute(pages[0]["recalculate_supplier_rollups"])
                await execute(pages[0]["recalculate_project_rollups"])
                await execute(pages[1]["recalculate_supplier_rollups"])
                original = pages[1]["recalculate_project_rollups"]
                async with repo._pool.connection() as conn, conn.cursor() as cur:
                    await cur.execute("select project_ids from business_compute_jobs where job_id=%s", (original,))
                    old_groups = (await cur.fetchone())["project_ids"]
                    assert len(old_groups) == 1 and old_groups[0].startswith("raw:")
                    assert await _admitted_raw_financial_groups(cur, original, old_groups + ["raw:Never Published"]) == set(old_groups)
                    await cur.execute("select 1 from business_project_financial_publications where project_id=%s", (old_groups[0],))
                    assert await cur.fetchone() is None
                    data["form"][-1]["value"][0][-1]["value"] = sites[0]["project_name"]
                    await cur.execute("update business_native_approval_instances set instance=%s,applied=false where instance_code=%s",
                                      (Jsonb(data), code))
                changed = await import_archived_page(repo, user, "test-session", "tenant", template, [code], check)
                jobs = {entry.job_type: entry.job_id for entry in changed.queued_jobs}
                for stage in ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution"):
                    await execute(jobs[stage])
                await execute(jobs["recalculate_supplier_rollups"])
                await execute(original)
                await execute(jobs["recalculate_project_rollups"])
                async with repo._pool.connection() as conn, conn.cursor() as cur:
                    await cur.execute("select 1 from business_project_financial_current_read where project_id=%s", (old_groups[0],))
                    assert await cur.fetchone() is None
                    await cur.execute("select split_amount,recognized_project_id from business_flow_projection_leaf_rows where is_leaf and record_key='speed_lark:request:s2'")
                    assert await cur.fetchone() == {"split_amount": 40, "recognized_project_id": sites[0]["project_id"]}
                return
            if global_vendor == "other_source":
                for prior in pages:
                    await execute(prior["recalculate_supplier_rollups"])
                    await execute(prior["recalculate_project_rollups"])
                payment_template = "bd3715b7-879f-4014-b3cb-43d3eff9fdb5"
                payment_code = str(UUID(int=44))
                payment = {"instance_code": payment_code, "approval_code": payment_template, "serial_number": "P44",
                           "status": "APPROVED", "form": [
                               {"name": "Confirm Total Amount", "value": 22, "type": "amount", "ext": {"currency": "USD"}},
                               {"name": "Vendor Name", "value": "Supplier"},
                               {"name": "Level", "value": "Project Expense (Hard Cost)"},
                               {"id": "widget17685074295810001", "type": "fieldList", "value": [[
                                   {"id": "widget17891538221160001", "type": "radioV2", "value": sites[0]["project_name"]},
                                   {"id": "widget17685074301300001", "type": "amount", "value": 22}]]}]}
                async with repo._pool.connection() as conn:
                    await conn.execute("""insert into business_native_approval_instances
                        (org_id,tenant_key,instance_code,approval_code,serial_number,instance,observed_at)
                        values('local','tenant',%s,%s,'P44',%s,now())""", (payment_code, payment_template, Jsonb(payment)))
                    before = await (await conn.execute("""select output_revision,row_fingerprint from
                        business_source_fingerprint_rows where source_key='speed_lark' and record_key='speed_lark:request:s1'""")).fetchone()
                async def import_payment():
                    return await import_archived_page(repo, user, "test-session", "tenant", payment_template, [payment_code], check)
                page = await import_payment()
                jobs = {j.job_type: j.job_id for j in page.queued_jobs}
                async with repo._pool.connection() as conn, conn.cursor() as cur:
                    from copy import deepcopy

                    from business_api.authority_jobs import fingerprint_source_rows

                    original = await (await cur.execute("select * from business_compute_jobs where job_id=%s",
                                                        (jobs["fingerprint_source_rows"],))).fetchone()
                    assert {row["source_key"] for row in original["request_scope"]["source_records"]} == {"speed_lark", "payment_lark"}
                    forged = deepcopy(original)
                    forged["request_scope"]["source_records"].append({"source_key": "ramp", "record_key": "unowned"})
                    with pytest.raises(RuntimeError, match="scope must match"):
                        await fingerprint_source_rows(cur, forged)
                for stage in ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution"):
                    await execute(jobs[stage])
                async with repo._pool.connection() as conn:
                    completed = await (await conn.execute("""select row_count from business_source_fingerprint_outputs
                        where job_id=%s""", (jobs["fingerprint_source_rows"],))).fetchone()
                    assert completed["row_count"] == 1
                    after = await (await conn.execute("""select output_revision,row_fingerprint from
                        business_source_fingerprint_rows where source_key='speed_lark' and record_key='speed_lark:request:s1'""")).fetchone()
                    assert before == after and before
                    contract = await (await conn.execute("""select job_id from business_compute_jobs where job_type=
                        'recalculate_contract_rollups' and source_batch_id=%s""", (page.source_batch_id,))).fetchone()
                await execute(contract["job_id"])
                async with repo._pool.connection() as conn:
                    leaves = await (await conn.execute("""select l.source_key,l.split_amount,a.contract_ids_json::jsonb as ids
                        from business_flow_projection_leaf_rows l join business_contract_attribution_rows a using(org_id,row_id)
                        where is_leaf and l.record_key=any(%s) order by source_key""",
                        (["speed_lark:request:s1", "payment_lark:request:p44"],))).fetchall()
                    assert [(r["source_key"],r["split_amount"],r["ids"]) for r in leaves] == [
                        ("payment_lark",22,[matched["contract_id"]]), ("speed_lark",40,[matched["contract_id"]])]
                await execute(jobs["recalculate_supplier_rollups"])
                await execute(jobs["recalculate_project_rollups"])
                assert not (await import_payment()).queued_jobs
                return
            async with repo._pool.connection() as conn:
                first = await (await conn.execute("""select instance from business_native_approval_instances
                    where serial_number='S1'""")).fetchone()
                third_code = str(UUID(int=3))
                third = {**first["instance"], "serial_number": "S3", "instance_code": third_code}
                if global_vendor == "successor":
                    from copy import deepcopy

                    lines = third["form"][-1]["value"]
                    lines.append(deepcopy(lines[0]))
                    lines[0][0]["value"], lines[1][0]["value"] = 10, 30
                await conn.execute("""insert into business_native_approval_instances
                    (org_id,tenant_key,instance_code,approval_code,serial_number,instance,observed_at)
                    values('local','tenant',%s,%s,'S3',%s,now())""", (third_code, template, Jsonb(third)))
                original_codes = [third_code]
                expected_keys = {"speed_lark:request:s1", "speed_lark:request:s3"}
                if untouched_peer:
                    extra = await (await conn.execute("""select instance from business_native_approval_instances
                        where serial_number='S2'""")).fetchone()
                    other = {**extra["instance"], "serial_number": "S5", "instance_code": str(UUID(int=5))}
                    await conn.execute("""insert into business_native_approval_instances
                        (org_id,tenant_key,instance_code,approval_code,serial_number,instance,observed_at)
                        values('local','tenant',%s,%s,'S5',%s,now())""",
                        (other["instance_code"], template, Jsonb(other)))
                    original_codes.append(other["instance_code"])
                    expected_keys.add("speed_lark:request:s5")
            page = await import_archived_page(repo, user, "test-session", "tenant", template, original_codes, check)
            for stage in ("fingerprint_source_rows", "rebuild_split_rows"):
                await execute(next(j.job_id for j in page.queued_jobs if j.job_type == stage))

            async def replace_directory():
                # A directory refresh may overtake both kinds of ordinary follow-up.
                async with repo._pool.connection() as conn:
                    await _queue_job(conn, "dir-flow", [], job_type="rebuild_project_resolution",
                                     request_scope={"dependency_global": True})
                    await conn.execute("""update business_mutations set operation='import',entity_type='project_master',
                        entity_id='project_master' where audit_id='dir-flow'""")
                    for name, kind in (("dir-vendor", "rebuild_vendor_resolution"),
                                       ("dir-contract", "recalculate_contract_rollups")):
                        await conn.execute("""insert into business_compute_jobs(job_id,audit_id,operation_id,
                            diagnostics_id,job_type,project_ids,status,not_before,request_scope)
                            select %s,audit_id,operation_id,diagnostics_id,%s,project_ids,'queued',not_before,request_scope
                            from business_compute_jobs where job_id='dir-flow'""", (name, kind))
                for name in ("dir-flow", "dir-vendor", "dir-contract"):
                    await execute(name)

            if global_vendor == "directory_vendor":
                await replace_directory()
                await execute(next(j.job_id for j in page.queued_jobs if j.job_type == "rebuild_vendor_resolution"))
                async with repo._pool.connection() as conn:
                    vendor = await (await conn.execute("""select r.output_revision=j.output_revision as current_owner
                        from business_vendor_resolution_rows r cross join business_compute_jobs j
                        where j.job_id='dir-vendor' and r.record_key='speed_lark:request:s3'""")).fetchone()
                    assert vendor["current_owner"]
                    assert not await (await conn.execute("""select 1 from business_compute_jobs where
                        source_batch_id=%s and job_type='recalculate_contract_rollups'""", (page.source_batch_id,))).fetchone()
                return
            await execute(next(j.job_id for j in page.queued_jobs if j.job_type == "rebuild_vendor_resolution"))
            async with repo._pool.connection() as conn:
                child = await (await conn.execute("""select job_id,request_scope from business_compute_jobs
                    where source_batch_id=%s and job_type='recalculate_contract_rollups'""",
                    (page.source_batch_id,))).fetchone()
                assert expected_keys <= {r["record_key"] for r in child["request_scope"]["source_records"]}
                if not untouched_peer:
                    assert len(child["request_scope"]["source_records"]) == len(expected_keys)
            # A later page for the same contract can publish a new split for the
            # prior page's peers before its contract job gets a worker.
            previous_child = child["job_id"]
            if global_vendor == "directory":
                from business_api.authority_jobs import _require_ordinary_source_attribution_input
                from business_api.flow_leaf_projection import source_record_scope

                await replace_directory()
                async with repo._pool.connection() as conn, conn.transaction(force_rollback=True), conn.cursor() as cur:
                    owner = await (await cur.execute("select * from business_compute_jobs where job_id=%s",
                                                     (previous_child,))).fetchone()
                    records = source_record_scope(owner)
                    assert await _require_ordinary_source_attribution_input(cur, owner, records) == ()
                    await cur.execute("""update business_contract_attribution_rows set output_revision=output_revision+1
                        where row_id in (select row_id from business_flow_projection_leaf_rows
                        where record_key='speed_lark:request:s3' and is_leaf)""")
                    assert cur.rowcount == 1
                    with pytest.raises(ValueError, match="input was superseded"):
                        await _require_ordinary_source_attribution_input(cur, owner, records)
                await execute(previous_child)
                async with repo._pool.connection() as conn:
                    result = await (await conn.execute("""select a.output_revision=j.output_revision as intact,
                        a.contract_ids_json::jsonb ids from business_contract_attribution_rows a
                        join business_flow_projection_leaf_rows l using(org_id,row_id) cross join business_compute_jobs j
                        where j.job_id='dir-contract' and l.record_key='speed_lark:request:s3'""")).fetchone()
                    assert result["intact"] and result["ids"] == [matched["contract_id"]]
                return
            fourth = {**third, "instance_code": str(UUID(int=4)), "serial_number": "S4"}
            async with repo._pool.connection() as conn:
                await conn.execute("""insert into business_native_approval_instances
                    (org_id,tenant_key,instance_code,approval_code,serial_number,instance,observed_at)
                    values('local','tenant',%s,%s,'S4',%s,now())""",
                    (fourth["instance_code"], template, Jsonb(fourth)))
            if global_vendor in (True, "recover"):
                # An existing posted cost has no sealed financial baseline. The
                # vendor fallback stays global; its sibling split still owns an
                # exact record list and must publish its contract decisions.
                from business_api import source_import_changes

                async def unsealed_baseline(*args, **kwargs):
                    return False

                monkeypatch.setattr(source_import_changes, "supports_resolved_source_scope", unsealed_baseline)
            later_codes = [fourth["instance_code"]]
            if global_vendor == "mixed":
                sixth = {**other, "instance_code": str(UUID(int=6)), "serial_number": "S6"}
                async with repo._pool.connection() as conn:
                    await conn.execute("""insert into business_native_approval_instances
                        (org_id,tenant_key,instance_code,approval_code,serial_number,instance,observed_at)
                        values('local','tenant',%s,%s,'S6',%s,now())""", (sixth["instance_code"], template, Jsonb(sixth)))
                later_codes.append(sixth["instance_code"])
            later = await import_archived_page(repo, user, "test-session", "tenant", template, later_codes, check)
            from business_api import vendor_supplier_jobs
            from business_api.dependency_scopes import lock_projection_scope

            queue_attribution = vendor_supplier_jobs._queue_scoped_source_contract_attribution
            if global_vendor == "recover":
                async def previous_global_vendor(*args, **kwargs):
                    return None

                monkeypatch.setattr(vendor_supplier_jobs, "_queue_scoped_source_contract_attribution", previous_global_vendor)
            for stage in ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution"):
                await execute(next(j.job_id for j in later.queued_jobs if j.job_type == stage))
                if global_vendor == "mixed" and stage == "rebuild_split_rows":
                    # A newer split changes just the unrelated record before this
                    # vendor job runs. Its receipt now spans two FLOW revisions.
                    sixth["form"][0]["value"] = sixth["form"][-1]["value"][0][0]["value"] = 51
                    async with repo._pool.connection() as conn:
                        await conn.execute("update business_native_approval_instances set instance=%s,applied=false where instance_code=%s",
                                           (Jsonb(sixth), sixth["instance_code"]))
                    newest = await import_archived_page(repo, user, "test-session", "tenant", template, [sixth["instance_code"]], check)
                    for earlier in ("fingerprint_source_rows", "rebuild_split_rows"):
                        await execute(next(j.job_id for j in newest.queued_jobs if j.job_type == earlier))
            if global_vendor == "mixed":
                await execute(next(j.job_id for j in newest.queued_jobs if j.job_type == "rebuild_vendor_resolution"))
                async with repo._pool.connection() as conn:
                    marks = await (await conn.execute("""select r.flow_output_revision, vr.flow_output_revision as head,
                        r.output_revision=vr.output_revision as owned from business_vendor_resolution_rows r
                        join business_vendor_resolution_outputs vr on vr.source_batch_id=%s
                        where r.record_key='speed_lark:request:s1'""",(later.source_batch_id,))).fetchone()
                    assert marks["owned"] and marks["head"] > marks["flow_output_revision"]
                    newest_child = await (await conn.execute("""select job_id from business_compute_jobs where
                        source_batch_id=%s and job_type='recalculate_contract_rollups'""", (newest.source_batch_id,))).fetchone()
                if newest_child:
                    await execute(newest_child["job_id"])
            if global_vendor == "recover":
                # Already completed global work keeps its receipt. Recover the
                # missing child against the same original split and vendor.
                monkeypatch.setattr(vendor_supplier_jobs, "_queue_scoped_source_contract_attribution", queue_attribution)
                async with repo._pool.connection() as conn, conn.cursor() as cur:
                    vendor = await (await cur.execute("""select * from business_compute_jobs where source_batch_id=%s
                        and job_type='rebuild_vendor_resolution' and status='succeeded'""",(later.source_batch_id,))).fetchone()
                    assert vendor["output_detail"].get("source_contract_attribution_job_id") is None
                    guard = await lock_projection_scope(cur, vendor)
                    recovered = await queue_attribution(cur, vendor, guard, source_key=vendor["source_key"], source_records=None)
                    assert recovered and await queue_attribution(cur, vendor, guard, source_key=vendor["source_key"], source_records=None) == recovered

            deferred = await repo.run_queued_compute_jobs(max_jobs=1, target_job_ids=(previous_child,))
            assert not deferred.items
            async with repo._pool.connection() as conn:
                waiting = await (await conn.execute("select status,attempts from business_compute_jobs where job_id=%s",
                                                     (previous_child,))).fetchone()
                assert waiting == {"status": "queued", "attempts": 0}
                later_child = await (await conn.execute("""select job_id from business_compute_jobs where
                    source_batch_id=%s and job_type='recalculate_contract_rollups'""", (later.source_batch_id,))).fetchone()
            await execute(later_child["job_id"])
            if global_vendor == "successor":
                # Reproduce an already published partial correction. Its unchanged
                # sibling retains the original split revision. Both financial rows
                # must still belong to the same completed contract publication.
                from business_api.authority_jobs import _require_ordinary_source_attribution_input
                from business_api.flow_leaf_projection import source_record_scope
                from business_api.flow_projection_jobs import (
                    _next_flow_revision,
                    _publish_flow_output,
                )

                async with repo._pool.connection() as conn, conn.cursor() as cur:
                    actual = await (await cur.execute("""select l.row_id, l.output_revision, a.output_revision as assigned
                        from business_flow_projection_leaf_rows l join business_contract_attribution_rows a using(org_id,row_id)
                        where l.is_leaf and l.record_key='speed_lark:request:s3' order by l.row_id""")).fetchall()
                    assert len(actual) == 2 and len({v["output_revision"] for v in actual}) == 1
                    newer = await (await cur.execute("select * from business_compute_jobs where job_id=%s",
                                                     (later_child["job_id"],))).fetchone()
                    assert all(v["assigned"] == newer["output_revision"] for v in actual)
                    successor = await _next_flow_revision(cur)
                    await cur.execute("update business_flow_projection_leaf_rows set output_revision=%s where row_id=%s",
                                      (successor, actual[0]["row_id"]))
                    await cur.execute("""update business_vendor_resolution_rows set flow_output_revision=%s
                        where org_id='local' and record_key='speed_lark:request:s3'""", (successor,))
                    await _publish_flow_output(cur, output_revision=successor, source_key="", source_batch_id="",
                                               detail_rows=1, rollup_rows=1, leaf_rows=1)
                    await cur.execute("""update business_compute_jobs set output_detail=output_detail ||
                        jsonb_build_object('source_contract_attribution',jsonb_build_object('flow_successor_revision',%s::bigint))
                        where job_id=%s""", (successor, later_child["job_id"]))
                async with repo._pool.connection() as conn, conn.transaction(force_rollback=True), conn.cursor() as cur:
                    original = await (await cur.execute("select * from business_compute_jobs where job_id=%s",
                                                        (previous_child,))).fetchone()
                    from business_api.vendor_supplier_jobs import _require_record_flow_provenance

                    selected = (("speed_lark", "speed_lark:request:s3"),)
                    assert await _require_record_flow_provenance(cur, original, selected) > 0
                    await cur.execute("update business_contract_attribution_rows set output_revision=output_revision+1 where row_id=%s",
                                      (actual[1]["row_id"],))
                    with pytest.raises(RuntimeError, match="unproven="):
                        await _require_record_flow_provenance(cur, original, selected)
                    with pytest.raises(ValueError, match="input was superseded"):
                        await _require_ordinary_source_attribution_input(cur, original, source_record_scope(original))
            async with repo._pool.connection() as conn:
                await conn.execute("update business_compute_jobs set not_before=clock_timestamp() where job_id=%s",
                                   (previous_child,))
            if global_vendor == "mixed":
                from business_api.authority_jobs import _require_ordinary_source_attribution_input
                from business_api.flow_leaf_projection import source_record_scope

                async with repo._pool.connection() as conn, conn.transaction(force_rollback=True), conn.cursor() as cur:
                    owner = await (await cur.execute("select * from business_compute_jobs where job_id=%s",
                                                     (previous_child,))).fetchone()
                    await cur.execute("""update business_vendor_resolution_rows set output_revision=output_revision+100
                        where org_id='local' and record_key='speed_lark:request:s1'""")
                    assert cur.rowcount == 1
                    with pytest.raises(ValueError, match="input was superseded"):
                        await _require_ordinary_source_attribution_input(cur, owner, source_record_scope(owner))
            await execute(previous_child)
            async with repo._pool.connection() as conn:
                matches = await (await conn.execute("""select l.record_key,a.contract_ids_json::jsonb as ids
                    from business_flow_projection_leaf_rows l join business_contract_attribution_rows a using(org_id,row_id)
                    where l.is_leaf and l.record_key=any(%s)""",
                    (["speed_lark:request:s1", "speed_lark:request:s3"],))).fetchall()
                assert len(matches) == (3 if global_vendor == "successor" else 2)
                assert all(row["ids"] == [matched["contract_id"]] for row in matches)
        finally:
            await repo._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_new_and_removed_original_address_revisit_only_related_doors(postgres_dsn):
    from business_api.flow_leaf_projection import rebuild_flow_leaf_projection
    from business_api.source_import_changes import incoming_project_candidates

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repo._pool.connection() as conn, conn.cursor() as cur:
                async def change(key, address, revision):
                    peers = set()
                    rows = [{"record_key": key, "sw_project_addr": address}] if address else []
                    await incoming_project_candidates(cur, source_key="speed_lark", rows=rows,
                        removed_keys=() if rows else (key,), recognition_peers=peers, peers_only=True)
                    if address:
                        await cur.execute("""insert into source_transactions
                            (source_key,record_key,source_record_id,request_no,amount,sw_project_addr,status,flow_type,raw_json)
                            values('speed_lark',%s,%s,%s,'10',%s,'Approved','Speed Lark','{}')""",
                            (key, key, key, address))
                    else:
                        await cur.execute("update source_transactions set is_deleted=1 where record_key=%s", (key,))
                    records = [{"source_key": s, "record_key": k} for s,k in peers | {("speed_lark", key)}]
                    await rebuild_flow_leaf_projection(cur, source_key="speed_lark", output_revision=revision,
                        job={"request_scope": {"source_records": records}})
                    await cur.execute("""select recognized_project_name from business_flow_projection_leaf_rows
                        where record_key='short' and is_leaf""")
                    return peers, (await cur.fetchone())["recognized_project_name"]

                await change("short", "706 final payment", 1)
                await change("bare", "706", 2)
                assert not (await change("other", "720 Hill Rd", 3))[0]
                assert await change("first", "706 Cedar Ave", 4) == (
                    {("speed_lark", "short"), ("speed_lark", "bare")}, "706 Cedar Ave")
                peers, name = await change("second", "706 Elm Rd", 5)
                assert ("speed_lark", "short") in peers and name == "706"
                assert (await change("second", None, 6))[1] == "706 Cedar Ave"
        finally:
            await repo._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("specific_first", [True, False])
def test_contract_balance_across_projected_batches(postgres_dsn, specific_first):
    import json

    from business_api.flow_leaf_projection import rebuild_flow_leaf_projection
    from tests.test_manual_group_source_reprojection import retained_exact_code_inputs

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        _, _, projects, codes, _, contracts = retained_exact_code_inputs("07-25-0030")
        async with repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                project = projects[0]
                await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local',%s,%s)",
                                  (project["project_id"],project["project_name"]))
                await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values('local','V1','Supplier')")
                for code in codes:
                    await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values('local',%s,%s,%s)",
                                      (code["code"],code["description"],code["level"]))
                for c in contracts:
                    await cur.execute("""insert into cloud_contract_ledger(id,org_id,project_id,contract_name,vendor_id,vendor_name,
                        contract_amount,award_status,raw_json) values(%s,'local',%s,%s,'V1','Supplier',20000,'won',%s)""",
                        (c["contract_id"],project["project_id"],c["contract_name"],json.dumps(c["contract_raw_json"])))
                    await cur.execute("""insert into cloud_contract_ledger_lines(id,org_id,contract_id,scope_cost_code,
                        project_id,split_amount) values(%s,'local',%s,%s,%s,20000)""",
                        (c["line_id"],c["contract_id"],c["scope_cost_code"],project["project_id"]))
                async def insert(key, money, code):
                    await cur.execute("""insert into source_transactions(source_key,record_key,source_record_id,request_no,
                        amount,sw_project_addr,sw_cost_code,payee,status,flow_type,raw_json)
                        values('speed_lark',%s,%s,%s,%s,%s,%s,'Supplier','Approved','Speed Lark','{}')""",
                        (key,key,key,str(money),project["project_name"],code))
                async def project_rows(keys):
                    await rebuild_flow_leaf_projection(cur,source_key="speed_lark",output_revision=1,
                        job={"request_scope":{"source_records":[{"source_key":"speed_lark","record_key":k} for k in keys]}})
                async def read():
                    await cur.execute("""select record_key,contract_allocation->>'contract_id' as cid,
                        split_amount from business_flow_projection_leaf_rows where is_leaf order by record_key,cid""")
                    return [(r["record_key"],r["cid"],r["split_amount"]) for r in await cur.fetchall()]
                first,second = sorted(c["contract_id"] for c in contracts)
                explicit_code = next(c["scope_cost_code"] for c in contracts if c["contract_id"]==first)
                from business_api.flow_contract_scope import expand_payment_scope
                from business_api.source_import_changes import incoming_project_candidates

                for key, amount, code in ([("z-specific",8000,explicit_code),("a-other",15000,"")]
                                         if specific_first else [("a-other",15000,""),("z-specific",8000,explicit_code)]):
                    await insert(key,amount,code)
                    await cur.execute("select * from source_transactions where record_key=%s",(key,))
                    incoming = dict(await cur.fetchone())
                    groups = set()
                    await incoming_project_candidates(cur,source_key="speed_lark",rows=[incoming],allocation_groups=groups)
                    assert groups
                    records = await expand_payment_scope(cur, [("speed_lark",key)],
                                                       [("speed_lark",*item) for item in groups])
                    await project_rows([changed for _,changed in records])
                expected = [("a-other",first,12000),("a-other",second,3000),("z-specific",first,8000)]
                assert await read() == expected
                await project_rows(["z-specific","a-other"])
                assert await read() == expected

                # A dictionary scan must stage the same cross-payment balances as the normal FLOW worker.
                from business_api.cost_code_projection_jobs import _changed_records
                from business_api.flow_leaf_projection import stage_cost_code_projection_candidates

                staged_job = {"job_id": "scope-dictionary"}
                assert await stage_cost_code_projection_candidates(cur, job=staged_job) == 2
                assert staged_job["_cost_code_cell_merge"]
                assert await _changed_records(cur, merged_cells=True) == []

                # An edit of one allocation must fence and recalculate competing payments.
                from types import SimpleNamespace

                from business_api.flow_contract_scope import edited_allocation_peers
                await cur.execute("select row_id from business_flow_projection_leaf_rows where record_key='z-specific' and is_leaf")
                leaf_id = (await cur.fetchone())["row_id"]
                mutation = SimpleNamespace(entity_id=leaf_id, entity_type="split_row", operation="update",
                                           payload={"field_key": "include_in_dynamic", "new_value": "no"})
                peers, owners = await edited_allocation_peers(cur, [mutation], SimpleNamespace(org_id="local"),
                                                             {("speed_lark","z-specific")})
                assert peers == [("speed_lark","a-other")]
                assert set(owners) == {project["project_id"]}

                # A saved non-billing application is visible but cannot spend a cost-bearing balance.
                await cur.execute("update source_transactions set flow_type='Payment - Entity Expense' where record_key='z-specific'")
                await project_rows(["a-other", "z-specific"])
                assert await read() == [("a-other", first, 15000), ("z-specific", first, 8000)]
                await cur.execute("update source_transactions set flow_type='Speed Lark' where record_key='z-specific'")
                await project_rows(["a-other", "z-specific"])
                assert await read() == expected

                # Restore the three independently protected cells on the specific payment.
                # The credit must move to the other agreement and leave the first available.
                other_code = next(c["scope_cost_code"] for c in contracts if c["contract_id"] == second)
                await cur.execute("""insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,
                    project_name,recognized_project_id,recognized_project_name,recognized_project_state,
                    recognized_cost_code,recognized_cost_code_state,split_amount,is_user_modified,leaf_overrides_json)
                    select org_id,row_id,record_id,record_key,level,sort_order,project_name,recognized_project_id,
                    recognized_project_name,'user',%s,'user',7000,1,%s
                    from business_flow_projection_leaf_rows where record_key='z-specific' and is_leaf""",
                    (other_code,json.dumps({"recognized_project_id":project["project_id"],
                                          "recognized_cost_code":other_code,"split_amount":7000})))
                await project_rows(["z-specific","a-other"])
                assert await read() == [("a-other",first,15000),("z-specific",second,7000)]
                if specific_first:
                    from business_api.postgres_repository import _derive_mutation_job_scope
                    parent, child = project["project_id"], "child-B"
                    await cur.execute("""insert into cloud_project_master(org_id,project_id,project_name,raw_json)
                        values('local',%s,'1981 Test Avenue Lot 2',%s)""",(child,json.dumps({"parent_id":parent})))
                    await cur.execute("""insert into cloud_project_profile(org_id,project_id,show_in_cost_summary)
                        values('local',%s,'Yes'),('local',%s,'No')""",(parent, child))
                    await insert("lot-payment",30,explicit_code)
                    await cur.execute("update source_transactions set sw_project_addr='1981 Test Avenue Lot 2' where record_key='lot-payment'")
                    await project_rows(["lot-payment"])
                    async def owner():
                        await cur.execute("""select recognized_project_id from business_flow_projection_leaf_rows
                            where record_key='lot-payment' and is_leaf""")
                        return (await cur.fetchone())["recognized_project_id"]
                    assert await owner() == parent
                    await cur.execute("""update cloud_project_profile set show_in_cost_summary =
                        case when project_id=%s then 'Yes' else 'No' end where project_id=any(%s)""",(child,[parent,child]))
                    family, affected = await _derive_mutation_job_scope(cur,
                        body=SimpleNamespace(entity_type="project_profile",operation="upsert",entity_id=child,
                                             payload={"field_key":"show_in_cost_summary"}),authoritative={})
                    assert set(family) == {parent,child}
                    keys = [r["record_key"] for r in affected["source_records"]]
                    assert "lot-payment" in keys
                    await project_rows(keys)
                    assert await owner() == child
        await repo._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("changed_during_capture", [False, True])
def test_actual_original_form_refresh_transaction(postgres_dsn, monkeypatch, changed_during_capture):
    from business_api import original_form_refresh as refresh
    from tests.test_source_generation_lease_postgres import _install_refresh_schema

    _install_refresh_schema(postgres_dsn)

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        repo.source_refresh = PostgresSourceRefresh(repo._pool)
        user = UserContext(user_id="original-form-operator", role="super_admin")
        assert await repo.source_refresh.available()
        async def read():
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select amount,payee,raw_json,revision from source_transactions where record_key='speed:one'")
                    return dict(await cur.fetchone())
        class Collector:
            def __init__(self, *, sink, capture_unit):
                self.sink, self.sid = sink, capture_unit.split(":")[1]
            async def __call__(self, claim):
                self.sink.groups[self.sid] = group(self.sid, "R1" if self.sid == "speed_1" else self.sid)
                if changed_during_capture and self.sid == "speed_3":
                    # Simulate a writer not bumping collection revision: the
                    # transaction's independent full content check must catch it.
                    async with repo._pool.connection() as conn:
                        await conn.execute("update source_transactions set amount='124' where record_key='speed:one'")
        monkeypatch.setattr(refresh, "LarkNightlyCollector", Collector)
        try:
            async with repo._pool.connection() as conn:
                await conn.execute("insert into source_transactions(record_key,source_key,source_record_id,request_no,amount,payee,raw_json) "
                    "values('speed:one','speed_lark','stable','R1','123.45','Actual Payee','{\"kept\":\"yes\",\"currency\":\"USD\"}')")
            async def install():
                return await refresh_original_forms(repo, user=user, session_id="real-test-session",
                    source_key="speed_lark", record_keys=["speed:one"], begin_key="bounded-install",
                    impact=ImpactGraph().resolve("import", "source_rows"), operation_id="install", diagnostics_id="install")
            if changed_during_capture:
                with pytest.raises(ValueError, match="source_changed_retry"):
                    await install()
                row = await read()
                assert row["amount"] == "124" and "_original_form" not in row["raw_json"]
            else:
                response = await install()
                assert response["selected"] == 1 and response["pending_binding"] == 0
                row = await read()
                assert row["amount"] == "123.45" and row["payee"] == "Actual Payee"
                assert row["raw_json"]["kept"] == "yes"
                packet = row["raw_json"]["_original_form"]
                assert packet["source_identity"] == ["speed_lark", "stable"]
                assert packet["unique_request_match"] is True
                assert "Bank Secret" not in packet["record"]["fields"]
                # Real ordinary reconciliation/import after installation cannot
                # erase or replace the server cache. This is not only a planner test.
                async with repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute(f"select {', '.join(FLOW_TRANSACTION_COLUMNS)} from source_transactions where record_key='speed:one'")
                        ordinary = dict(await cur.fetchone())
                ordinary["raw_json"].pop("_original_form")
                revision = await repo.source_revision(source_kind="source_rows", source_key="speed_lark")
                inventory = SourceInventoryRequest(source_key="speed_lark", base_revision=revision,
                    import_mode="incremental", lark_import_intent="manual_file",
                    items=[{"record_key": "speed:one", "content_hash": source_content_hash(ordinary, "speed_lark")}])
                compared = await repo.compare_source_inventory(inventory, user=user)
                assert compared.upload_record_keys == [] and compared.unchanged_count == 1
                body = SourceImportRequest(source_kind="source_rows", source_key="speed_lark",
                    base_revision=revision, rows=[ordinary], lark_import_intent="manual_file",
                    actor_session_id="real-test-session", client_import_id="ordinary-refresh",
                    idempotency_key="ordinary-refresh")
                await repo.import_source(body, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
                    operation_id="ordinary-refresh", diagnostics_id="ordinary-refresh")
                after = await read()
                assert after["amount"] == "123.45" and after["payee"] == "Actual Payee"
                assert after["raw_json"]["_original_form"]["record"] == packet["record"]

                async with repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("select count(*) as n from business_mutations where operation_id='install'")
                        assert (await cur.fetchone())["n"] == 1
                        await cur.execute("select state from business_source_refresh_runs where user_id=%s", (user.user_id,))
                        assert (await cur.fetchone())["state"]["status"] == "succeeded"
        finally:
            await repo._pool.close()
    _run_async(scenario())



@pytest.mark.parametrize("postgres_dsn", ["093_source_schedule"], indirect=True)
@pytest.mark.parametrize("with_retired_alias", [False, True])
def test_linked_approval_amendment_recall_and_old_page_replay(postgres_dsn, with_retired_alias):
    from uuid import UUID

    from psycopg.types.json import Jsonb

    from business_api.native_approval_import import import_archived_page
    from tests.test_business_api_postgres_roundtrip import _schema_scoped_sql
    from tests.test_source_generation_lease_postgres import (
        _install_refresh_schema,
        _refresh_test_admin,
    )

    _install_refresh_schema(postgres_dsn)
    with _refresh_test_admin(postgres_dsn) as conn:
        schema = conn.execute("select current_schema()").fetchone()[0]
        for name in ("095_native_approval_instances", "096_native_approval_progress", "097_native_currency_confirmation"):
            conn.execute(_schema_scoped_sql("business_api/sql/" + name + ".sql", schema))

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        repo.source_refresh = PostgresSourceRefresh(repo._pool)
        user = UserContext(user_id="native-test", role="admin")
        template = "ea761c59-6afc-4c28-80e0-ebbbcc799443"
        original, amendment, withdrawal, unrelated = [str(UUID(int=i)) for i in range(301, 305)]

        async def check():
            pass

        async def save(code, amount, status, **links):
            document = dict(instance_code=code, approval_code=template, serial_number="L123",
                            status=status, form=[
                                {"name": "Confirm Total Amount", "value": amount, "ext": {"currency": "USD"}},
                                {"name": "Payment Details", "type": "fieldList", "id": "detail", "value": [
                                    [{"name": "Amount", "value": amount}, {"name": "Project Name", "value": "Test"}]
                                ]},
                            ], **links)
            async with repo._pool.connection() as conn:
                await conn.execute("""insert into business_native_approval_instances
                    (org_id,tenant_key,instance_code,approval_code,serial_number,instance,observed_at)
                    values('local','tenant',%s,%s,'L123',%s,now())
                    on conflict(org_id,tenant_key,instance_code) do update
                    set instance=excluded.instance,applied=false""", (code, template, Jsonb(document)))

        async def apply(*codes):
            return await import_archived_page(repo, user, "test-session", "tenant", template, list(codes), check)

        async def row():
            async with repo._pool.connection() as conn:
                rows = await (await conn.execute("""select record_key,source_record_id,amount,status,
                    raw_json->'_original_form'->>'instance_code' as effective
                    from source_transactions where request_no='L123' and is_deleted=0""")).fetchall()
            assert len(rows) == 1
            return rows[0]

        try:
            await save(original, 40, "APPROVED")
            if with_retired_alias:
                from tests.test_lark_parent_identity_postgres import commit, seed_legacy, test_row

                legacy = test_row("L123", amount="27")
                alias = dict(legacy, record_key=legacy["record_key"] + ":dup:historical")
                await seed_legacy(repo, [legacy, alias])
                refused = await apply(original)
                assert refused.authoritative_readback["native_approval_failures"] == {
                    original: "native_approval_legacy_identity_conflict"
                }
                # Reproduce the historical ledger import that recorded this parent mapping.
                historical = PostgresBusinessRepository(postgres_dsn)
                try:
                    merged, _, _ = await commit(historical, [legacy], refused.revision)
                finally:
                    await historical._pool.close()
                assert merged.source_identity_mappings[0]["retired_keys"] == [alias["record_key"]]
            assert (await apply(original)).queued_jobs
            before = await row()
            await save(amendment, 55, "APPROVED", modified_instance_code=original.upper())
            update = await apply(amendment)
            assert update.changed_record_keys == [before["record_key"]] and update.queued_jobs
            after = await row()
            assert after["source_record_id"] == before["source_record_id"]
            assert after["effective"] == amendment and after["amount"] == "55.00"
            cancelled = str(UUID(int=305))
            await save(cancelled, 90, "CANCELED", modified_instance_code=original)
            no_change = await apply(cancelled, original, amendment)
            assert not no_change.authoritative_readback["native_approval_failures"]
            assert not no_change.queued_jobs and (await row()) == after
            await save(cancelled, 90, "APPROVED", modified_instance_code=original)
            competing = await apply(cancelled)
            assert competing.authoritative_readback["native_approval_failures"][cancelled] == "native_approval_serial_ambiguous"
            assert not competing.queued_jobs and (await row()) == after
            await save(cancelled, 90, "REJECTED", modified_instance_code=original)
            assert not (await apply(cancelled, original, amendment)).queued_jobs
            await save(withdrawal, 0, "PENDING", reverted_instance_code=amendment)
            assert not (await apply(withdrawal)).queued_jobs
            assert (await row())["status"] == "Approved"
            await save(withdrawal, 0, "APPROVED", reverted_instance_code=amendment)
            assert (await apply(withdrawal)).queued_jobs
            recalled = await row()
            assert recalled["status"] == "Recalled" and recalled["amount"] == "55.00"
            assert not (await apply(original)).queued_jobs
            await save(unrelated, 100, "APPROVED")
            conflict = await apply(unrelated)
            assert conflict.authoritative_readback["native_approval_failures"][unrelated] == "native_approval_serial_ambiguous"
            assert not conflict.queued_jobs and (await row()) == recalled
        finally:
            await repo._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["093_source_schedule"], indirect=True)
def test_payment_worker_continues_same_day_packet_backfill_and_stops_at_blanks(postgres_dsn, monkeypatch):
    from datetime import time
    from types import SimpleNamespace
    from uuid import uuid4

    from fastapi import FastAPI

    from business_api import native_approval_instances as native
    from business_api import native_approval_schedule as scheduling
    from business_api.api_source_nightly_schedule import ApiSourceNightlySchedule
    from business_api.lark_provider import LarkSettings
    from tests.test_business_api_postgres_roundtrip import _schema_scoped_sql
    from tests.test_source_generation_lease_postgres import (
        _install_refresh_schema,
        _refresh_test_admin,
    )

    _install_refresh_schema(postgres_dsn)
    with _refresh_test_admin(postgres_dsn) as conn:
        schema = conn.execute("select current_schema()").fetchone()[0]
        for name in ("095_native_approval_instances", "096_native_approval_progress", "097_native_currency_confirmation"):
            conn.execute(_schema_scoped_sql("business_api/sql/" + name + ".sql", schema))
    for name in ("BUSINESS_API_LARK_API_SYNC_ENABLED", "BUSINESS_API_LARK_SOURCE_NIGHTLY_ENABLED",
                 "BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED"):
        monkeypatch.setenv(name, "1")
    monkeypatch.setattr(scheduling, "_EVIDENCE_LIMIT", 1)
    template = "bd3715b7-879f-4014-b3cb-43d3eff9fdb5"
    scope = ["HERS\nTesting", "HERS\nTesting"]
    forms = {str(uuid4()): n for n in range(3)}
    monkeypatch.setenv("BUSINESS_SOURCE_FLOW_DELTAS", "1")
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    reads = []
    settings = SimpleNamespace(org_id="local", tenant_key="tenant")

    class Reader:
        provider = SimpleNamespace(settings=settings)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def request(self, method, path, **kwargs):
            if method == "POST":
                return {"data": {"instance_list": [{"instance": {"code": k}} for k in forms], "has_more": False}}
            key = path.rsplit("/", 1)[-1]
            reads.append(key)
            fields = [] if forms[key] == 2 else [
                {"id": "widget17891538221160001", "type": "radioV2", "value": "975 Berry Ave"},
                {"id": "widget17685074300760001", "type": "textarea", "value": scope[forms[key]]}]
            return {"data": {"instance_code": key, "approval_code": template, "serial_number": f"P{forms[key]}",
                    "status": "APPROVED", "form": [
                        {"name": "Level", "value": "Project Expense (Hard Cost)"},
                        {"name": "Vendor Name", "value": "Example Contractor"},
                        {"name": "Confirm Total Amount", "type": "amount", "value": 22, "ext": {"currency": "USD"}},
                        {"id": "widget17685074295810001", "type": "fieldList", "value": [[
                            *fields,
                            {"id": "widget17685074301300001", "name": "Amount", "type": "amount", "value": 22}]]}]}}

    monkeypatch.setattr(LarkSettings, "from_env", lambda: settings)
    monkeypatch.setattr(native, "LarkReadTransport", Reader)

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        repo.source_refresh = PostgresSourceRefresh(repo._pool)
        user = UserContext(user_id="native-test", role="admin")

        async def actor(user_id):
            assert user_id == user.user_id
            return user

        try:
            schedule = ApiSourceNightlySchedule(repo._pool, repository=repo, native_actor_resolvers={"payment": actor})
            app = FastAPI()
            app.state.repository = repo
            app.state.scheduled_original_import_authorizer = schedule.require_backend_import_authorization
            worker = scheduling.install_native_schedule(app, lambda: user, "payment", template)
            await schedule.configure("payment", enabled=True, user=user, time_zone="UTC", local_time=time(0),
                                     expected_config_revision=0, bind_import_actor=True, actor_session_id="test-session")

            async def request():
                await schedule.request_update("payment", str(uuid4()), user=user, requested_by=user,
                                              actor_session_id="test-session")
                assert (await worker.run_once())["status"] == "published"

            async def drain():
                for _ in range(12):
                    batch = await repo.run_queued_compute_jobs(max_jobs=50)
                    if not batch.items:
                        return
                    failures = [(job.job_type, job.detail) for job in batch.items if job.status != "succeeded"]
                    assert not failures, failures
                pytest.fail("Payment jobs did not converge")

            # Exercise incremental publication against an initialized financial baseline.
            from business_api.vendor_supplier_jobs import SUPPLIER_ROLLUP_KEY
            from tests.test_projection_project_concurrency_postgres import _queue_job

            async with repo._pool.connection() as conn:
                await _queue_job(conn, "payment-prior-financial", [], request_scope={"publication_mode": "deferred_v1"})
                await conn.execute("""insert into business_projection_revisions(projection_key,revision,updated_at)
                    values(%s,1,now()) on conflict(projection_key) do update set revision=1""", (SUPPLIER_ROLLUP_KEY,))
                await conn.execute("""insert into business_supplier_rollup_outputs(
                    output_revision,job_id,job_type,project_ids,row_count,vendor_resolution_revision,leaf_output_revision)
                    values(1,'prior','recalculate_supplier_rollups','[]',0,1,1)""")
                await conn.execute("""insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count)
                    values(1,'prior-contract','recalculate_contract_rollups',0)""")
            await drain()
            async with repo._pool.connection() as conn:
                await conn.execute("""insert into cloud_project_master(org_id,project_id,project_name)
                    values('local','berry','975 Berry Ave')""")
                await conn.execute("""insert into cloud_project_profile(org_id,project_id,show_in_cost_summary)
                    values('local','berry',true)""")
                await conn.execute("""insert into cloud_vendor_master(org_id,vendor_id,vendor_name)
                    values('local','V1','Example Contractor')""")
                await conn.execute("""insert into cloud_cost_code_dict(org_id,code,description,level)
                    values('local','01-45-0050','HERS Testing',3),('local','07-40-0000','Roofing',2)""")

            async def snapshot():
                async with repo._pool.connection() as conn:
                    rows = await (await conn.execute("""select s.request_no,l.output_revision,
                        l.recognized_cost_code,l.split_amount from business_flow_projection_leaf_rows l
                        join source_transactions s using(source_key,record_key)
                        where l.is_leaf and l.source_key='payment_lark' order by s.request_no""")).fetchall()
                    assert len(rows) == 3
                    return {r["request_no"]: tuple(r.values())[1:] for r in rows}

            # Move only the test activation before today's scheduled slot.
            # The first import must be claimed without a refresh request.
            async with repo._pool.connection() as conn:
                await conn.execute("""update business_api_source_schedule_configs
                    set activated_at=clock_timestamp()-interval '1 day' where source_id='payment'""")
            assert (await worker.run_once())["status"] == "published"
            assert len(reads) == 3
            await drain()
            initial = await snapshot()
            assert initial["P0"][1:] == ("01-45-0050", 22)
            scope[0] = "Roof repair"
            reads.clear()
            async with repo._pool.connection() as conn:
                await conn.execute("""update source_transactions set
                    raw_json=raw_json::jsonb #- '{_original_form,payment_controls}'
                    where source_key='payment_lark' and request_no in ('P0','P1')""")
            await request()
            assert len(reads) == 1
            assert (await worker.run_once())["status"] == "published"
            assert {forms[k] for k in reads} == {0, 1} and len(reads) == 2
            assert (await worker.run_once())["status"] == "not_due"
            await drain()
            changed = await snapshot()
            assert changed["P0"][1:] == ("07-40-0000", 22)
            assert initial["P2"] == changed["P2"]
            await request()
            assert len(reads) == 2
            await drain()
            assert await snapshot() == changed
            async with repo._pool.connection() as conn:
                leaves = await (await conn.execute("""select l.recognized_cost_code, l.recognized_project_name,
                    v.recognized_vendor_name from business_flow_projection_leaf_rows l
                    join business_vendor_resolution_rows v using(org_id,source_key,record_key)
                    where l.source_key='payment_lark' and l.is_leaf and l.recognized_project_id='berry'""")).fetchall()
                assert len(leaves) == 2
                assert {tuple(row.values()) for row in leaves} == {
                    (c, "975 Berry Ave", "Example Contractor") for c in ("01-45-0050", "07-40-0000")}
                financial = await (await conn.execute("""select values->>'summary_dynamic_cost' as cost
                    from business_project_financial_current_read where project_id='berry'""")).fetchall()
                assert financial and float(financial[0]["cost"]) == 44, financial
                row = await (await conn.execute("""select count(*) as current from source_transactions
                    where source_key='payment_lark' and raw_json::jsonb#>'{_original_form,payment_controls}' is not null""")).fetchone()
                assert row["current"] == 3
        finally:
            await repo._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["093_source_schedule"], indirect=True)
@pytest.mark.parametrize("layout", ["earlier", "accounting", "refund", "bare_rejected"])
def test_earlier_payment_rows_reach_official_import_without_duplicate_cost(postgres_dsn, layout):
    from psycopg.types.json import Jsonb

    from business_api.native_approval_import import import_archived_page
    from tests.test_business_api_postgres_roundtrip import _schema_scoped_sql
    from tests.test_source_generation_lease_postgres import (
        _install_refresh_schema,
        _refresh_test_admin,
    )

    _install_refresh_schema(postgres_dsn)
    with _refresh_test_admin(postgres_dsn) as conn:
        schema = conn.execute("select current_schema()").fetchone()[0]
        for name in ("095_native_approval_instances", "096_native_approval_progress", "097_native_currency_confirmation"):
            conn.execute(_schema_scoped_sql("business_api/sql/" + name + ".sql", schema))

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        repo.source_refresh = PostgresSourceRefresh(repo._pool)
        user = UserContext(user_id="native-test", role="admin")
        code, template = "00000000-0000-0000-0000-000000000044", "bd3715b7-879f-4014-b3cb-43d3eff9fdb5"
        data = {"instance_code": code, "approval_code": template, "serial_number": "P44", "status": "APPROVED",
                "form": [{"name": "Confirm Total Amount", "type": "amount", "value": 22, "ext": {"currency":"USD"}},
                         {"id": "widget17674121858430001", "type": "fieldList", "value": [[
                             {"id":"widget17613514268730001","name":"Project","type":"input","value":"Oak Unit 3"},
                             {"id":"widget17674122606190001","name":"Amount","type":"amount","value":22}]]}]}

        if layout == "bare_rejected":
            data["status"] = "REJECTED"
            data["form"] = [{"name": "Project", "type": "input", "value": "Oak Unit 3"},
                            {"id": "widget16794530484870001", "type": "fieldList", "name": "Payment Details",
                             "value": [[{"id": "widget16413479611470001", "type": "number", "name": "Amount", "value": 22}]]}]
        elif layout == "accounting":
            data["form"][-1]["value"].append([
                {"id": "widget17677591611150001", "type": "radioV2", "name": "COA DR", "value": "General Ledger"},
                {"id": "widget17779151509310001", "type": "radioV2", "name": "Class", "value": "Building"}])
        elif layout == "refund":
            data["form"][1:] = [{"name": "Level", "type": "radioV2", "value": "Client Refund"},
                                {"id": "widget17849130294380001", "type": "fieldList", "name": "Client Refund Details",
                                 "value": [[{"id": "widget17849130829200001", "type": "input", "value": "Oak Unit 3"},
                                            {"id": "widget17849131009290001", "type": "input", "value": "Client name"},
                                            {"id": "widget17849131551240001", "type": "amount", "value": 22}]]}]

        async def check():
            pass

        try:
            async with repo._pool.connection() as conn:
                await conn.execute("""insert into business_native_approval_instances
                    (org_id,tenant_key,instance_code,approval_code,serial_number,instance,observed_at)
                    values('local','tenant',%s,%s,'P44',%s,now())""", (code, template, Jsonb(data)))
            first = await import_archived_page(repo, user, "test-session", "tenant", template, [code], check)
            assert first.changed_record_keys and first.queued_jobs
            second = await import_archived_page(repo, user, "test-session", "tenant", template, [code], check)
            assert not second.changed_record_keys and not second.queued_jobs
            async with repo._pool.connection() as conn:
                rows = await (await conn.execute("""select sw_project_addr, amount, flow_type, status,
                    raw_json->'_original_form'->'native_details' as details from source_transactions
                    where org_id='local' and source_key='payment_lark' and request_no='P44' and is_deleted=0""")).fetchall()
                assert len(rows) == 1
                row = rows[0]
                if layout == "bare_rejected":
                    from business_api.financial_authority import p1_effective_in_dynamic

                    assert row["status"] == "Rejected"
                    assert not p1_effective_in_dynamic(row["flow_type"], row["status"])
                if layout == "refund":
                    from business_api.financial_authority import p1_effective_in_dynamic

                    assert row["flow_type"] == "Payment Lark"
                    assert not p1_effective_in_dynamic(row["flow_type"], "Approved")
                assert row["sw_project_addr"] == "Oak Unit 3" and row["amount"] == "22.00"
                assert [(x["project"], x["amount"]) for x in row["details"]] == [("Oak Unit 3", 22)]
        finally:
            await repo._pool.close()

    _run_async(scenario())

def test_vendor_rebuild_binds_native_payment_amount_and_inactive_status(postgres_dsn):
    from psycopg.types.json import Jsonb

    from business_api.vendor_supplier_jobs import _projected_source_rows
    from costflow.integrations.native_approval_source import SCHEMA
    from costflow.integrations.source_flow_evidence import source_supplier_name

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repo._pool.connection() as conn, conn.cursor() as cur:
                packet = {"schema": SCHEMA, "source_identity": ["payment_lark", "native-id"],
                          "approval_code": "bd3715b7-879f-4014-b3cb-43d3eff9fdb5",
                          "instance_code": "native-id", "tenant_key": "tenant", "request_no": "P1",
                          "total_minor": 1250, "currency": "", "unmarked_inactive_amount": True,
                          "native_details": [], "contract_supplier": "Original Supplier"}
                await cur.execute("""insert into source_transactions(source_key,record_key,source_record_id,
                    request_no,amount,status,payee,raw_json) values
                    ('payment_lark','p1','native-id','P1',12.50,'Recalled','',%s)""",
                    (Jsonb({"_original_form": packet}),))
                await cur.execute("""insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,
                    record_id,row_id,level,sort_order,is_leaf,output_revision)
                    values('local','payment_lark','p1',1,'payment-leaf',1,1,true,1)""")
                [row] = await _projected_source_rows(cur, source_key="payment_lark", source_records=None)
                assert source_supplier_name(row) == "Original Supplier"
                assert source_supplier_name({**row, "amount": "12.51"}) == ""
                assert source_supplier_name({**row, "status": "Approved"}) == ""
        finally:
            await repo._pool.close()

    _run_async(scenario())
