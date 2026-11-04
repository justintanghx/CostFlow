"""Real normal-job publication after the audited inverse, using current code."""
import gzip
import hashlib
import importlib.util
import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest

SOURCE_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def postgres_dsn(request):
    from tests.test_business_api_postgres_roundtrip import postgres_dsn as fixture
    yield from fixture.__wrapped__(request)


@pytest.fixture
def repair_dsn(postgres_dsn):
    # The integrated 086 fixture now installs and hash-checks the exact deployed
    # owner schema itself. Do not apply that non-idempotent DDL a second time.
    return postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_audited_restore_pinned_normal_jobs_restore_structure_and_financial_data(repair_dsn, monkeypatch):
    from dataclasses import asdict

    from psycopg import AsyncConnection, sql
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb

    from business_api import file_imports, flow_projection_jobs
    from business_api import flow_leaf_projection as projection
    from business_api import split_edit_inputs as inputs
    from business_api.authority_jobs import fingerprint_source_rows, recalculate_contract_rollups
    from business_api.compute_projection_jobs import (
        PERSISTED_OUTPUT_HANDLERS,
        run_compute_projection_jobs,
    )
    from business_api.dependency_scopes import DependencyScope
    from business_api.impact import ImpactGraph
    from business_api.postgres_repository import _authoritative_json_dump
    from business_api.repository import MutationRejected
    from business_api.single_pair_restore_runtime import (
        make_single_pair_restore_leaf_builder,
        single_pair_restore_builder_matches,
    )
    from costflow.cost_code import CostCodeEntry, CostCodeIndex
    from costflow.project_map import ProjectIndex
    from costflow.services.project_facts import decode_project_facts
    from tests.test_business_api_postgres_roundtrip import _run_async

    assert Path(inputs.__file__).resolve() == (SOURCE_ROOT / "business_api/split_edit_inputs.py").resolve()
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "eager")
    old_path = Path.cwd() / "tests/fixtures/source_code_pair_previous_engine.py.txt"
    assert hashlib.sha256(old_path.read_bytes()).hexdigest() == "947baf45a9ac2aa8e9c0937ffcba26c5ad3227811fd377f1448439e1077e7626"
    from importlib.machinery import SourceFileLoader
    spec = importlib.util.spec_from_loader("costflow._single_restore_test_previous",
        SourceFileLoader("costflow._single_restore_test_previous", str(old_path)))
    old = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = old
    spec.loader.exec_module(old)
    number = "202601010001"
    key = "speed_lark:request:" + number
    source_pair = ("speed_lark", key)
    scope = DependencyScope(org_id="local", project_ids=("S0038",), source_records=(source_pair,),
        flow_numbers=(number,), candidate_write=True,
        write_project_ids=("S0038",), comparison_project_ids=())
    request_scope = {"scope_version": 2, "scope_kind": "records", "global_reason": None,
        "source_records": [{"source_key": source_pair[0], "record_key": key}],
        "write_project_ids": ["S0038"], "comparison_project_ids": [],
        "candidate_change": True, "financial_change": True, "requires_supplier_rollup": True}
    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()

    async def finish(conn, receipt, leaf_builder=None):
        import asyncio

        ids = [job["job_id"] for job in receipt["queued_jobs"]]
        handlers = dict(PERSISTED_OUTPUT_HANDLERS)
        if leaf_builder is not None:
            async def compensated_flow(cur, job):
                return await flow_projection_jobs.rebuild_flow_projection(cur, job, leaf_builder=leaf_builder)
            handlers["rebuild_split_rows"] = compensated_flow
        pending = ids
        for _ in range(8):
            result = await run_compute_projection_jobs(conn, max_jobs=4, worker_id="single-pair-restore-isolated",
                handlers=handlers, target_job_ids=pending)
            assert result.failed == 0, result.model_dump()
            async with conn.cursor() as cur:
                await cur.execute("select job_id,job_type,status,output_revision,last_error from business_compute_jobs where job_id=any(%s)", (ids,))
                states = [dict(row) for row in await cur.fetchall()]
            await conn.commit()
            assert len(states) == 4, states
            pending = [row["job_id"] for row in states if row["status"] != "succeeded"]
            if not pending:
                break
            # Dependencies or another isolated lane's terminal receipt lock may
            # defer a claim. Continue the same exact queued IDs, never re-enqueue.
            assert all(row["status"] in {"succeeded", "queued"} for row in states), states
            await asyncio.sleep(0.25)
        assert not pending and all(row["output_revision"] > 0 for row in states), states
        return {row["job_type"]: row["output_revision"] for row in states}

    async def business(cur):
        await cur.execute("select * from business_flow_projection_leaf_rows where record_key=%s order by sort_order,row_id", (key,))
        flow = [dict(row) for row in await cur.fetchall()]
        await cur.execute("select project_id,group_key,section,vendor_id,vendor_number,vendor_name,vendor_scope_of_work,"
            "is_master,is_unmatched,flow_count,split_amount from business_supplier_rollup_rows where project_id='S0038' order by group_key")
        supplier = [dict(row) for row in await cur.fetchall()]
        await cur.execute("select head.revision,head.manifest,snapshot.content_hash,snapshot.payload_gzip "
            "from business_project_analysis_heads head join business_project_runtime_snapshots snapshot "
            "on snapshot.org_id=head.org_id and snapshot.project_id=head.project_id and snapshot.revision=head.revision "
            "and snapshot.content_hash=head.manifest#>>'{facts,content_hash}' and snapshot.view_key='project_facts' "
            "where head.org_id='local' and head.project_id='S0038'")
        head = dict(await cur.fetchone())
        facts, _scope, _canonical = decode_project_facts(gzip.decompress(bytes(head["payload_gzip"])),
            expected_hash=head["content_hash"], expected_org_id="local", expected_project_id="S0038")
        assert str(head["revision"]) == str(facts["revision"])
        assert len(facts["leaves"]) == head["manifest"]["facts"]["row_count"]
        financial = facts["scope"]["project_financial_rows"]
        assert len(financial) == 1 and financial[0]["project_id"] == "S0038"
        values = {k: v for k, v in financial[0]["values"].items() if not k.endswith("_revision")}
        return flow, supplier, facts, values

    async def scenario():
        async with await AsyncConnection.connect(repair_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute("select current_database() db,current_user role")
                assert dict(await cur.fetchone()) == {"db": "costflow_shadow", "role": "costflow_business"}
                await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,desc_zh,scope_en,scope_zh,level,sort_index) "
                    "values('local','01-21-0018','General Conditions','','','',3,1)")
                await cur.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name) values('local','S0038','38','Manual project')")
                await cur.execute("insert into source_transactions(org_id,source_key,record_key,source_batch_id,request_no,flow_type,status,payee,amount,flow_split_amount,sw_project_addr,sw_cost_code) "
                    "values('local','speed_lark',%s,'fixture',%s,'Speed Lark','Under Review','Single repair supplier fixture','100','100','Source project','01-21-0018 | General Conditions')", (key, number))
                await fingerprint_source_rows(cur, {"job_id": "fixture-single-source-fingerprint", "source_key": "speed_lark"})
                await recalculate_contract_rollups(cur, {"job_id": "fixture-single-contract-baseline", "project_ids": ["S0038"]})
                await cur.execute("select * from source_transactions where record_key=%s", (key,))
                source = dict(await cur.fetchone())
                record = projection._record_from_source(source)
                index = CostCodeIndex([CostCodeEntry(code="01-21-0018", description="General Conditions", level=3, sort_index=1)])
                previous = old.SplitEngine(ProjectIndex([]), index).auto_split(record)
                replacement = projection.SplitEngine(ProjectIndex([]), index).auto_split(record)
                assert len(previous) == 3 and len(replacement) == 1
                for auto in previous:
                    row = asdict(auto)
                    for name in ("is_synthetic", "split_dim", "is_off_process"):
                        row.pop(name, None)
                    row.update(org_id="local", record_key=key, revision=5, is_deleted=0,
                        raw_json={"materialized_from": "flow_projection", "source_key": "speed_lark", "record_key": key}, leaf_overrides_json={})
                    if row["level"] == 3:
                        row.update(recognized_project_id="S0038", recognized_project_state="user", recognized_project_name="Manual project",
                            is_user_modified=1, leaf_overrides_json={"__amount_origin_v1": "auto"})
                    row["is_user_modified"] = int(row["is_user_modified"])
                    for name in ("raw_json", "leaf_overrides_json", "warning_flags"):
                        row[name] = json.dumps(row[name])
                    await cur.execute(sql.SQL("insert into split_rows ({}) values ({})").format(sql.SQL(",").join(map(sql.Identifier, row)),
                        sql.SQL(",").join(sql.Placeholder() for _ in row)), tuple(row.values()))
                await cur.execute("""insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,
                    entity_key,idempotency_key,operation,entity_type,entity_id,base_revision,revision,payload,impact)
                    values('fixture-baseline','fixture-baseline','fixture-baseline','system:controlled-maintenance',
                    'fixture-baseline','fixture-baseline','fixture_baseline','split_row',%s,0,5,'{}'::jsonb,%s::jsonb)""",
                    (previous[0].row_id, json.dumps(ImpactGraph().resolve("update", "split_row").model_dump())))
                baseline_jobs = await file_imports._queue_jobs(cur, ImpactGraph().resolve("update", "split_row"), audit_id="fixture-baseline",
                    operation_id="fixture-baseline", diagnostics_id="fixture-baseline", source_detail="isolated baseline", rows_imported=0,
                    rows_skipped=0, project_ids=["S0038"], request_scope=request_scope)
                baseline = {"queued_jobs": [job.model_dump(mode="json") for job in baseline_jobs]}
            await conn.commit()
            # Only the isolated fixture baseline uses the pinned old engine.
            # Forward uses current code; inverse supplies its private old-engine
            # builder only to the exact compensation flow job.
            with monkeypatch.context() as patch:
                patch.setattr(projection, "SplitEngine", old.SplitEngine)
                baseline_revs = await finish(conn, baseline)
            async with conn.cursor() as cur:
                before_business = await business(cur)
                assert len(before_business[2]["leaves"]) == 2, {"leaf_count": len(before_business[2]["leaves"]), "financial": before_business[3]}
                assert sum(Decimal(str(row["split_amount"])) for row in before_business[2]["leaves"]) == Decimal("100")
                assert before_business[1] and sum(Decimal(str(row["split_amount"])) for row in before_business[1]) == Decimal("100")
                for field in ("summary_incurred_cost", "summary_dynamic_cost", "summary_paid_amount"):
                    assert Decimal(str(before_business[3][field])) == Decimal("100")
                before = await inputs._read_source_code_repair_rows(cur, org_id="local", record_id=record.record_id)
                await cur.execute("select code,description,desc_zh,scope_en,scope_zh,level,sort_index from cloud_cost_code_dict where org_id='local' and coalesce(is_deleted,0)=0 order by code")
                dictionary_hash = digest([dict(r) for r in await cur.fetchall()])
                await cur.execute("select project_id,project_number,project_name from cloud_project_master where org_id='local' and coalesce(is_deleted,0)=0 order by project_id")
                project_hash = digest([dict(r) for r in await cur.fetchall()])
            await conn.commit()
            async with conn.transaction(), conn.cursor() as cur:
                forward = await inputs.commit_source_code_display_repair(cur, scope=scope, before=before, previous=previous,
                    replacement=replacement, source_hash=digest(source), dictionary_hash=dictionary_hash,
                    project_dictionary_hash=project_hash, projection_before=before_business[0])
            forward_revs = await finish(conn, forward)
            async with conn.cursor() as cur:
                forward_business = await business(cur)
                assert len([r for r in forward_business[0] if r["is_leaf"]]) == 1
                assert len(forward_business[2]["leaves"]) == 1
                assert Decimal(str(forward_business[2]["leaves"][0]["split_amount"])) == Decimal("100")
                for field in ("summary_incurred_cost", "summary_dynamic_cost", "summary_paid_amount"):
                    assert Decimal(str(forward_business[3][field])) == Decimal("100")
            await conn.commit()
            real_queue = file_imports._queue_jobs
            from copy import deepcopy
            changed_receipt = deepcopy(forward)
            changed_receipt["before"][0]["split_amount"] = "999"
            with pytest.raises(MutationRejected):
                async with conn.transaction(), conn.cursor() as cur:
                    await inputs.commit_source_code_display_restore(cur, scope=scope, original_receipt=changed_receipt)
            from dataclasses import replace
            expanded_scope = replace(scope, project_ids=("S0038", "project-1"), write_project_ids=("S0038", "project-1"))
            with pytest.raises(MutationRejected):
                async with conn.transaction(), conn.cursor() as cur:
                    await inputs.commit_source_code_display_restore(cur, scope=expanded_scope, original_receipt=forward)
            # Legacy audits cannot be backfilled or guessed during compensation.
            without_frame = deepcopy(forward)
            without_frame.pop("projection_before")
            with pytest.raises(MutationRejected, match="projection frame"):
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute("update business_mutations set payload=payload-'projection_before',"
                        "authoritative_result=%s where audit_id=%s", (Jsonb(without_frame), forward["audit_id"]))
                    await inputs.commit_source_code_display_restore(cur, scope=scope, original_receipt=without_frame)

            async def fail_after_queue(*args, **kwargs):
                await real_queue(*args, **kwargs)
                raise RuntimeError("inverse queue failure")

            with monkeypatch.context() as patch:
                patch.setattr(file_imports, "_queue_jobs", fail_after_queue)
                with pytest.raises(RuntimeError, match="inverse queue failure"):
                    async with conn.transaction(), conn.cursor() as cur:
                        await inputs.commit_source_code_display_restore(cur, scope=scope, original_receipt=forward)
            async with conn.cursor() as cur:
                assert json.loads(_authoritative_json_dump(await inputs._read_source_code_repair_rows(cur, org_id="local", record_id=record.record_id))) == forward["after"]
                await cur.execute("select count(*) n from business_mutations where operation='restore_source_code_display'")
                assert (await cur.fetchone())["n"] == 0
            await conn.commit()
            async with conn.transaction(), conn.cursor() as cur:
                restored = await inputs.commit_source_code_display_restore(cur, scope=scope, original_receipt=forward)
            current_engine = projection.SplitEngine
            leaf_builder = make_single_pair_restore_leaf_builder(restored, previous_engine_bytes=old_path.read_bytes(),
                projection_sha256=hashlib.sha256(Path(projection.__file__).read_bytes()).hexdigest())
            assert projection.SplitEngine is current_engine
            with pytest.raises(ValueError, match="different flow job"):
                await leaf_builder(None, source_key="", output_revision=1, job={"job_id": "other-operation"})
            async with conn.cursor() as cur:
                flow_id = next(job["job_id"] for job in restored["queued_jobs"] if job["job_type"] == "rebuild_split_rows")
                await cur.execute("select * from business_compute_jobs where job_id=%s", (flow_id,))
                flow_job = dict(await cur.fetchone())
                assert single_pair_restore_builder_matches(leaf_builder, flow_job)
                assert not single_pair_restore_builder_matches(leaf_builder, dict(flow_job, operation_id="different"))
                await cur.execute("select * from business_projection_revisions order by projection_key")
                revisions_before_drift = [dict(row) for row in await cur.fetchall()]
                await cur.execute("select * from business_flow_projection_leaf_rows where record_key=%s order by sort_order,row_id", (key,))
                projection_before_drift = [dict(row) for row in await cur.fetchall()]
            await conn.commit()
            # Deterministic output-fault injection, not a claim that an actual
            # vendor/alias/contract edit changes this retained manual tree. The
            # real private projector runs first; only then alter a persisted
            # business amount inside its transaction, before the real guard.
            suffix = hashlib.sha256(restored["operation_id"].encode()).hexdigest()[:20]
            private_projection = sys.modules["business_api._single_pair_restore_" + suffix]
            real_projector = private_projection.rebuild_flow_leaf_projection

            async def inject_output_drift(cur, **kwargs):
                count = await real_projector(cur, **kwargs)
                await cur.execute("update business_flow_projection_leaf_rows set split_amount=split_amount+1 "
                    "where record_key=%s and row_id=%s", (key, previous[1].row_id))
                assert cur.rowcount == 1
                return count

            with monkeypatch.context() as patch:
                patch.setattr(private_projection, "rebuild_flow_leaf_projection", inject_output_drift)
                with pytest.raises(ValueError, match="compensation projection differs from audited before"):
                    async with conn.transaction(), conn.cursor() as cur:
                        await flow_projection_jobs.rebuild_flow_projection(cur, flow_job, leaf_builder=leaf_builder)
            async with conn.cursor() as cur:
                await cur.execute("select * from business_projection_revisions order by projection_key")
                assert [dict(row) for row in await cur.fetchall()] == revisions_before_drift
                await cur.execute("select * from business_flow_projection_leaf_rows where record_key=%s order by sort_order,row_id", (key,))
                assert [dict(row) for row in await cur.fetchall()] == projection_before_drift
                await cur.execute("select status from business_compute_jobs where job_id=%s", (flow_id,))
                assert (await cur.fetchone())["status"] == flow_job["status"]
            await conn.commit()
            restored_revs = await finish(conn, restored, leaf_builder=leaf_builder)
            assert projection.SplitEngine is current_engine
            async with conn.cursor() as cur:
                result = await business(cur)
                assert restored_revs["rebuild_split_rows"] > forward_revs["rebuild_split_rows"] > baseline_revs["rebuild_split_rows"]
                monetary_fields = ("row_id", "parent_row_id", "level", "is_leaf", "project_name", "cost_code", "split_amount",
                    "recognized_project_id", "recognized_project_state", "recognized_cost_code", "recognized_cost_code_state")
                def semantic(rows):
                    return {row["row_id"]: {k: row[k] for k in monetary_fields + ("warning_flags",)} for row in rows}
                assert semantic(result[0]) == semantic(before_business[0])
                stored = await inputs._read_source_code_repair_rows(cur, org_id="local", record_id=record.record_id)
                def stable(rows):
                    return {row["row_id"]: {k: v for k, v in row.items() if k not in {"revision", "updated_at"}} for row in rows}
                assert stable(stored) == stable(before)
                assert {row["row_id"]: row["revision"] for row in stored} == {row["row_id"]: row["revision"] + 2 for row in before}
                assert len(result[0]) == len(before_business[0]) == 3
                published_ids = {row["row_id"] for row in result[0]}
                assert all(row["parent_row_id"] is None or row["parent_row_id"] in published_ids for row in result[0])
                assert result[1] == before_business[1]
                assert result[3] == before_business[3]
                assert len(result[2]["leaves"]) == len(before_business[2]["leaves"]) == 2
                fact_fields = ("row_id", "split_amount", "recognized_project_id", "recognized_cost_code")
                def fact_semantics(facts):
                    return {row["row_id"]: {k: row[k] for k in fact_fields} for row in facts["leaves"]}
                assert fact_semantics(result[2]) == fact_semantics(before_business[2])
                assert result[2]["source_records"] == before_business[2]["source_records"]
                assert not any({"source_code_pair_review_required", "amount_needs_user"} & set(row["warning_flags"]) for row in result[0])
                replay = await inputs.commit_source_code_display_restore(cur, scope=scope, original_receipt=forward)
                assert replay == restored
                await cur.execute("select count(*) n from business_mutations where operation='restore_source_code_display'")
                assert (await cur.fetchone())["n"] == 1
                await cur.execute("select count(*) n from business_compute_jobs where operation_id=%s", (restored["operation_id"],))
                assert (await cur.fetchone())["n"] == 4
            await conn.commit()
            async with conn.transaction(), conn.cursor() as cur:
                await cur.execute("update split_rows set recognized_project_name='Later human label',revision=revision+1 "
                    "where row_id=%s returning revision", (forward["plan"]["root_row_id"],))
                human_revision = (await cur.fetchone())["revision"]
            async with conn.transaction(), conn.cursor() as cur:
                assert await inputs.commit_source_code_display_restore(cur, scope=scope, original_receipt=forward) == restored
                await cur.execute("select recognized_project_name,revision from split_rows where row_id=%s", (forward["plan"]["root_row_id"],))
                assert dict(await cur.fetchone()) == {"recognized_project_name": "Later human label", "revision": human_revision}

    _run_async(scenario())


@pytest.mark.parametrize("builder", [None, False, 0, "not-callable", lambda *args, **kwargs: None])
def test_ordinary_executor_rejects_restore_before_scope_or_publication(builder):
    from business_api.flow_projection_jobs import rebuild_flow_projection
    from tests.test_business_api_postgres_roundtrip import _run_async

    async def scenario():
        with pytest.raises(ValueError, match="single_pair_restore_requires_pinned_leaf_builder"):
            await rebuild_flow_projection(None, {"request_scope": {"single_pair_restore": {}}}, leaf_builder=builder)

    _run_async(scenario())


def test_ordinary_callable_cannot_impersonate_pinned_factory():
    from business_api.flow_leaf_projection import rebuild_flow_leaf_projection
    from business_api.flow_projection_jobs import rebuild_flow_projection
    from tests.test_business_api_postgres_roundtrip import _run_async

    async def scenario():
        with pytest.raises(ValueError, match="single_pair_restore_requires_pinned_leaf_builder"):
            await rebuild_flow_projection(None, {"request_scope": {"single_pair_restore": {}}},
                leaf_builder=rebuild_flow_leaf_projection)

    _run_async(scenario())
