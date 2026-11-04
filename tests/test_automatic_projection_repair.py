"""Real PG rehearsal; uses the existing isolated-schema product fixture."""
import re
import sys
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from test_business_api_postgres_roundtrip import _run_async
from test_business_api_postgres_roundtrip import postgres_dsn as _base_postgres_dsn  # noqa: E402

from business_api import automatic_projection_repair
from business_api import flow_leaf_projection as projection
from business_api.automatic_projection_repair import (
    commit_repair,
    digest,
    read_preview,
    validate_worker_repair,
)
from business_api.dependency_scopes import lock_projection_scope
from business_api.repository import MutationRejected
from business_api.source_identity import record_id_for_key

postgres_dsn = _base_postgres_dsn


@pytest.fixture
def repair_dsn(postgres_dsn, request):
    """Verify the deployed owner view and exact source in the disposable schema."""
    import hashlib
    import json

    import psycopg
    from psycopg import conninfo

    from costflow import amount_classifier, split_engine
    module_bindings = {}
    for module, relative in ((automatic_projection_repair, "business_api/automatic_projection_repair.py"),
            (worker(), "business_api/flow_projection_jobs.py"),
            (projection, "business_api/flow_leaf_projection.py"),
            (split_engine, "costflow/split_engine.py"),
            (amount_classifier, "costflow/amount_classifier.py")):
        path = Path(module.__file__).resolve()
        assert path == (Path.cwd() / relative).resolve(), "test loaded a non-integration source copy"
        module_bindings[relative] = {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    request.node.user_properties.append(("exact_integration_module_bindings", json.dumps(module_bindings, sort_keys=True)))
    options = conninfo.conninfo_to_dict(postgres_dsn)["options"]
    schema = options.split("search_path=", 1)[1]
    assert re.fullmatch(r"costflow_lane_a_[0-9a-f]+", schema)
    with psycopg.connect(postgres_dsn) as connection:
        assert connection.execute("select count(*) from business_project_source_owners").fetchone()[0] >= 0
    return postgres_dsn


def worker():
    from business_api import flow_projection_jobs
    assert Path(flow_projection_jobs.__file__).resolve() == (
        Path.cwd() / "business_api" / "flow_projection_jobs.py").resolve()
    return flow_projection_jobs


@contextmanager
def previous_algorithm():
    """Only this isolated rehearsal process; no generic algorithm selection."""
    import hashlib
    import importlib.util
    path = Path(__file__).parent / "fixtures" / "source_code_pair_previous_engine.py.txt"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == "947baf45a9ac2aa8e9c0937ffcba26c5ad3227811fd377f1448439e1077e7626"
    from importlib.machinery import SourceFileLoader
    loader = SourceFileLoader("costflow._previous_repair_fixture", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    current_class, current_module = projection.SplitEngine, automatic_projection_repair.split_engine
    projection.SplitEngine, automatic_projection_repair.split_engine = module.SplitEngine, module
    try:
        yield
    finally:
        projection.SplitEngine, automatic_projection_repair.split_engine = current_class, current_module


async def fixture_scope(cur):
    code = "01-21-0018"
    description = "General Requirement - Allowances - Construction Admin"
    await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level,sort_index) values('local',%s,%s,3,1)", (code, description))
    await cur.execute("update cloud_project_master set project_name='Synthetic Project Alpha',revision=revision+1 where project_id='project-1'")
    for number, project, slots in [("fixture-valid", "Synthetic Project Alpha", [100]), ("fixture-unmatched", "Unmatched source address", [40, 60])]:
        record_key = "speed_lark:request:" + number
        await cur.execute("""insert into source_transactions(org_id,source_key,record_key,source_batch_id,
            request_no,flow_type,status,amount,flow_split_amount,sw_cost_code,sw_project_addr,revision)
            values('local','speed_lark',%s,'fixture',%s,'Speed Lark','Under Review',%s,%s,%s,%s,7)""",
            (record_key, number, str(sum(slots)), " | ".join(map(str, slots)),
             " | ".join([f"{code} | {description}"] * len(slots)), project))
    pairs = [("speed_lark", "speed_lark:request:" + x) for x in ("fixture-valid", "fixture-unmatched")]
    from business_api.authority_jobs import fingerprint_source_rows, recalculate_contract_rollups
    await fingerprint_source_rows(cur, {"job_id": "fixture-source-fingerprint", "source_key": "speed_lark"})
    await recalculate_contract_rollups(cur, {"job_id": "fixture-contract-baseline", "project_ids": ["project-1"]})
    projects = await projection._project_authority_rows(cur)
    codes = await projection._cost_code_rows(cur)
    vendors = await projection._vendor_authority_rows(cur)
    contracts = await projection._contract_authority_rows(cur)
    _, identities = projection._project_recognition_authority_from_rows(projects)
    sources = await projection._source_rows(cur, source_key="", source_records=tuple(pairs))
    new = projection._project_automatic_chunk((list(enumerate(sources)), projects,codes,vendors,contracts,identities,1,None,None))
    with previous_algorithm():
        old_results = dict(projection._project_automatic_chunk((list(enumerate(sources)), projects,codes,vendors,contracts,identities,1,None,None)))
    # Seed the pinned previous algorithm's actual automatic output.
    records = []
    for i, rows in new:
        source = sources[i]
        leaves = [r for r in rows if r.is_leaf]
        assert [r.split_amount for r in leaves] in ([100], [40, 60])
        old = old_results[i]
        assert len([r for r in old if r.is_leaf]) == 2 * len(leaves)
        await projection._insert_leaf_rows(cur, old)
        await cur.execute("select * from source_transactions where record_key=%s", (source["record_key"],))
        raw_source = dict(await cur.fetchone())
        await cur.execute("select * from business_flow_projection_leaf_rows where record_key=%s order by sort_order,row_id", (source["record_key"],))
        stored = [dict(r, has_manual_contract_override=False, has_contract_override=False) for r in await cur.fetchall()]
        records.append({"source_key": source["source_key"], "record_key": source["record_key"],
            "record_id": record_id_for_key(source["record_key"]), "source_revision": 7,
            "source_batch_id": "fixture", "source_sha256": digest(raw_source),
            "before_rows": {r["row_id"]: digest(r) for r in stored},
            "before_leaf_count": len(old)-1, "expected_leaf_count": len(leaves),
            "expected_leaf_slots": [[r.recognized_cost_code, str(Decimal(str(r.split_amount)).normalize())] for r in leaves],
            "expected_project_id": leaves[0].recognized_project_id, "source_total": "100"})
    await cur.execute("select project_id,project_number,project_name from cloud_project_master where org_id='local' and coalesce(is_deleted,0)=0 order by project_id")
    project_dict = [dict(r) for r in await cur.fetchall()]
    return {"schema": "controlled-automatic-code-display-rebuild.v1", "org_id": "local",
        "records": records, "dictionary_sha256": digest(sorted(codes, key=lambda x: x["code"])),
        "project_dictionary_sha256": digest(project_dict)}


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_queue_idempotency_actual_projector_and_failure_rollback(repair_dsn, monkeypatch):
    async def scenario():
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row
        async with await AsyncConnection.connect(repair_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                scope = await fixture_scope(cur)
                manifest = await read_preview(cur, scope)
                assert {r["expected_project_id"] for r in scope["records"]} == {"", "project-1"}
                await conn.commit()
                real_projector = projection._project_automatic_chunk
                def unresolved_with_identical_slots(payload):
                    return [(i, [replace(r, warning_flags=("split_amount_mapping_unresolved",)) if r.is_leaf else r
                                 for r in rows]) for i, rows in real_projector(payload)]
                with monkeypatch.context() as patch:
                    patch.setattr(projection, "_project_automatic_chunk", unresolved_with_identical_slots)
                    with pytest.raises(MutationRejected) as rejected:
                        await read_preview(cur, scope)
                    assert {d["reason"] for d in rejected.value.details} == {"split_amount_mapping_unresolved"}
                await conn.rollback()
                checks = [
                    ("update source_transactions set amount='120',revision=revision+1 where record_key=%s",
                     (scope["records"][0]["record_key"],), "source hash"),
                    ("update cloud_cost_code_dict set description='changed',revision=revision+1 where code='01-21-0018'",
                     (), "cost dictionary drift"),
                    ("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json,revision) values('local',%s,'[]',1)",
                     (next(iter(scope["records"][0]["before_rows"])),), "manual or unknown projection"),
                    ("insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,is_deleted,revision) values('local','deleted-user-input',%s,%s,3,0,1,1)",
                     (scope["records"][0]["record_id"], scope["records"][0]["record_key"]), "persisted split input"),
                ]
                for sql, params, reason in checks:
                    await cur.execute(sql, params)
                    with pytest.raises(MutationRejected, match=reason):
                        await read_preview(cur, scope)
                    await conn.rollback()
                receipt = await commit_repair(cur, manifest)
                await conn.commit()
                await cur.execute("select scope_key,revision from business_dependency_revisions order by scope_key")
                versions = await cur.fetchall()
                replay = await commit_repair(cur, manifest)
                assert replay["idempotency_key"] == receipt["idempotency_key"]
                assert replay["replayed"] and replay["completion_verified"] is False
                assert {s["status"] for s in replay["observed_job_states"]} == {"queued"}
                await cur.execute("select scope_key,revision from business_dependency_revisions order by scope_key")
                assert await cur.fetchall() == versions
                await cur.execute("select * from business_compute_jobs where operation_id=%s order by job_type", (receipt["operation_id"],))
                jobs = [dict(r) for r in await cur.fetchall()]
                assert {j["job_type"] for j in jobs} == {"rebuild_split_rows", "rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups"}
                job = next(j for j in jobs if j["job_type"] == "rebuild_split_rows")
                await conn.commit()
                result = await worker().rebuild_flow_projection(cur, job)
                assert result.output_revision > 0
                await validate_worker_repair(cur, job, after=True)
                await cur.execute("select count(*) as n from business_flow_projection_leaf_rows where is_leaf")
                assert (await cur.fetchone())["n"] == 3
                await cur.execute("select count(*) as n from split_rows")
                assert (await cur.fetchone())["n"] == 0
                # A failed postcondition rolls back all output and guard revisions.
                await cur.execute("update business_flow_projection_leaf_rows set split_amount=999 where is_leaf")
                with pytest.raises(MutationRejected, match="unexpected projection"):
                    await validate_worker_repair(cur, job, after=True)
                await conn.rollback()
                await cur.execute("select count(*) as n from business_flow_projection_leaf_rows where is_leaf")
                assert (await cur.fetchone())["n"] == 6
                assert await read_preview(cur, scope) == manifest
                # A new manual source edit after enqueue rejects before writes.
                await cur.execute('insert into cell_state(org_id,record_id,"column",value,revision,updated_at) values(\'local\',%s,\'amount\',\'120\',1,extract(epoch from now()))', (scope["records"][0]["record_id"],))
                await conn.commit()
                job.pop("_dependency_guard", None)
                await lock_projection_scope(cur, job)
                with pytest.raises(MutationRejected, match="manual source cell"):
                    await validate_worker_repair(cur, job)
                await conn.rollback()
                await cur.execute("select count(*) as n from business_flow_projection_leaf_rows where is_leaf")
                assert (await cur.fetchone())["n"] == 6
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_compensation_rebuilds_pinned_before_outputs_through_domain_publication(repair_dsn):
    async def scenario():
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row
        async with await AsyncConnection.connect(repair_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                scope = await fixture_scope(cur)
                manifest = await read_preview(cur, scope)
                await conn.commit()
                forward = await commit_repair(cur, manifest)
                await conn.commit()
                await cur.execute("select * from business_compute_jobs where operation_id=%s and job_type='rebuild_split_rows'", (forward["operation_id"],))
                forward_job = dict(await cur.fetchone())
                forward_result = await worker().rebuild_flow_projection(cur, forward_job)
                await conn.commit()
                inverse_scope = deepcopy(scope)
                for entry, original in zip(inverse_scope["records"], manifest["outputs"], strict=True):
                    await cur.execute("select * from business_flow_projection_leaf_rows where record_key=%s order by sort_order,row_id", (entry["record_key"],))
                    current = [dict(r, has_manual_contract_override=False, has_contract_override=False) for r in await cur.fetchall()]
                    entry["before_rows"] = {r["row_id"]: digest(r) for r in current}
                    original_leaves = [r for r in original["before"] if r["is_leaf"]]
                    entry["expected_leaf_count"] = len(original_leaves)
                    entry["expected_leaf_slots"] = [[r["recognized_cost_code"], r["split_amount"]] for r in original_leaves]
                inverse_scope["compensates_operation_id"] = forward["operation_id"]
                with previous_algorithm():
                    inverse = await read_preview(cur, inverse_scope)
                    for original, restored in zip(manifest["outputs"], inverse["outputs"], strict=True):
                        assert sorted(original["before"], key=lambda x: x["row_id"]) == sorted(restored["expected"], key=lambda x: x["row_id"])
                    compensation = await commit_repair(cur, inverse)
                    await conn.commit()
                    assert compensation["operation_id"] != forward["operation_id"]
                    await cur.execute("select * from business_compute_jobs where operation_id=%s and job_type='rebuild_split_rows'", (compensation["operation_id"],))
                    compensation_job = dict(await cur.fetchone())
                # A competing ordinary executor cannot silently use today's
                # algorithm for a compensation manifest bound to the old one.
                await lock_projection_scope(cur, compensation_job)
                with pytest.raises(MutationRejected):
                    await validate_worker_repair(cur, compensation_job)
                await conn.rollback()
                compensation_job.pop("_dependency_guard", None)
                with previous_algorithm():
                    restored = await worker().rebuild_flow_projection(cur, compensation_job)
                    await conn.commit()
                    assert restored.output_revision > forward_result.output_revision
                    for output in inverse["outputs"]:
                        await cur.execute("select * from business_flow_projection_leaf_rows where record_key=%s order by sort_order,row_id", (output["record_key"],))
                        actual = [automatic_projection_repair.projection_values(dict(r)) for r in await cur.fetchall()]
                        assert sorted(actual, key=lambda x: x["row_id"]) == sorted(output["expected"], key=lambda x: x["row_id"])
                await cur.execute("select count(*) as n from split_rows")
                assert (await cur.fetchone())["n"] == 0
                await cur.execute("select count(*) as n from business_flow_projection_leaf_rows where is_leaf")
                assert (await cur.fetchone())["n"] == 6
                await cur.execute("select source_key,record_key,revision,amount from source_transactions order by record_key")
                assert {(r["revision"], r["amount"]) for r in await cur.fetchall()} == {(7, "100")}
    _run_async(scenario())
