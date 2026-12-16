"""Full input-count and financial-scope checks; not production timing qualification."""

import json
import os
import uuid
from time import perf_counter

import pytest

from business_api.authority_jobs import recalculate_contract_rollups
from business_api.impact import ImpactGraph
from business_api.models import (
    SourceDeltaCommitRequest,
    SourceImportRequest,
    SourceInventoryRequest,
    UserContext,
)
from business_api.postgres_repository import PostgresBusinessRepository
from costflow.services.source_delta import build_source_inventory
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
@pytest.mark.parametrize("flow_delta", [False, True], ids=["financial-terminal", "flow-candidate-terminal"])
def test_25208_source_inventory_uploads_only_200_changed_bodies(postgres_dsn, monkeypatch, record_property, flow_delta):
    from psycopg import AsyncCursor

    from business_api.project_grouping import project_directory_sql, project_group_sql

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    if flow_delta:
        monkeypatch.setenv("BUSINESS_SOURCE_FLOW_DELTAS", "1")
    else:
        monkeypatch.delenv("BUSINESS_SOURCE_FLOW_DELTAS", raising=False)
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="delta-scale", role="super_admin")
        impact = ImpactGraph().resolve("import", "source_rows")
        rows = [{"raw_json": {"__lark_source_times": {"updated_at": "2026-09-01T00:00:00Z"}},
                 "record_key": f"scale:{index:05d}", "request_no": f"20260913{index:05d}",
                 "amount": "100", "flow_split_amount": "100", "payee": "Acme", "status": "Approved",
                 "flow_type": "Speed Lark", "desc_project": f"Scale Project {index % 438:03d}",
                 "sw_project_addr": f"Scale Project {index % 438:03d}", "sw_cost_code": "01-01-0010"}
                for index in range(25208)]
        # All 438 projects have real costs. Only twelve own changed records.
        for index in range(200):
            rows[index]["desc_project"] = rows[index]["sw_project_addr"] = f"Scale Project {index % 12:03d}"
        try:
            async with repository._pool.connection() as conn:
                await conn.execute("update cloud_project_master set project_id='scale-000',project_name='Scale Project 000' "
                                   "where org_id='local' and project_id='project-1'")
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                    "select 'local','scale-'||lpad(n::text,3,'0'),'Scale Project '||lpad(n::text,3,'0') "
                    "from generate_series(1,437) n")
                await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                   "select org_id,project_id,'yes' from cloud_project_master where org_id='local'")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                    "('local','01-00-0000','General',1),('local','01-01-0010','Original',3)")
                # A real empty baseline keeps the output and revision counter aligned.
                async with conn.cursor() as cur:
                    baseline = await recalculate_contract_rollups(cur, {"job_id": "scale-contracts"})
                    assert baseline.output_revision == 1 and baseline.row_count == 0
            initial = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
                client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=rows)
            started = perf_counter()
            first = await repository.import_source(initial, user=user, impact=impact,
                operation_id=initial.client_import_id, diagnostics_id="scale-seed")
            record_property("initial_source_import_ms", (perf_counter() - started) * 1000)
            started = perf_counter()
            baseline = await repository.run_queued_compute_jobs(max_jobs=5)
            record_property("initial_financial_publication_ms", (perf_counter() - started) * 1000)
            assert baseline.completed == 5 and baseline.failed == 0, baseline.model_dump()
            before_flow = None
            if flow_delta:
                import asyncio

                from tests.test_source_refresh_postgres import _complete_source_flow

                template_hash = os.environ.get("COSTFLOW_MEASURE_FLOW_TEMPLATE_HASH") == "1"
                before_flow = await asyncio.to_thread(_complete_source_flow, postgres_dsn, user, "__org__",
                    row_hash_schema="flow_template_row_buckets.v1" if template_hash else "flow_row_buckets.v1")
                assert before_flow["payload"]["rows"].bucket_index.row_hash_schema == ("flow_row_templates.v1" if template_hash else "")
                record_property("flow_row_hash_schema", before_flow["payload"]["rows"].bucket_index.row_hash_schema)
                assert len(before_flow["payload"]["rows"]) == 25208
            async with repository._pool.connection() as conn:
                untouched_before = await (await conn.execute("select record_key,xmin::text as version "
                    "from source_transactions where record_key>='scale:00200' order by record_key")).fetchall()
                before_heads = await (await conn.execute("select *,xmin::text as physical_version from "
                    "business_project_financial_heads order by project_id")).fetchall()
                assert len(before_heads) == 438
                before_proofs = await (await conn.execute("select project_id,input_hash from business_project_financial_snapshot_read "
                    "where output_revision=(select max(output_revision) from business_project_rollup_outputs) order by project_id")).fetchall()
                global_before = await (await conn.execute("select revision from business_dependency_revisions where scope_key='global'")).fetchall()
            incoming = [{**row, "amount": "101", "flow_split_amount": "101",
                         "raw_json": {"__lark_source_times": {"updated_at": "2026-09-02T00:00:00Z"}}} if index < 200 else row
                        for index, row in enumerate(rows)]
            inventory = SourceInventoryRequest.model_validate(build_source_inventory(incoming,
                source_key="speed_lark", base_revision=first.revision, import_mode="snapshot"))
            started = perf_counter()
            checked = await repository.compare_source_inventory(inventory, user=user)
            record_property("inventory_check_ms", (perf_counter() - started) * 1000)
            assert len(checked.upload_record_keys) == 200 and checked.unchanged_count == 25008
            assert checked.removed_record_keys == []
            commit = SourceDeltaCommitRequest(source_kind="source_rows", source_key="speed_lark",
                base_revision=first.revision, client_import_id=uuid.uuid4().hex, import_mode="snapshot",
                rows=incoming[:200], inventory=inventory, inventory_hash=checked.inventory_hash)
            assert len(json.dumps(commit.model_dump()).encode()) < len(json.dumps(initial.model_dump()).encode())
            body_reads, sql_times, publisher_body_scopes, rollup_reads = [], {}, [], []
            directory_identity_reads = []
            evidence_projections = []
            directory_identity_sql = " ".join((f"select project_id from {project_directory_sql()} project "
                "where org_id=%s and coalesce(is_deleted,0)=0 order by project_id").lower().split())
            scoped_rollup_sql = " ".join(f"""select {project_group_sql()} as recognized_project_id,
                sum(leaf.split_amount) as split_amount,count(*) as row_count,
                max(leaf.output_revision) as output_revision
                from business_flow_projection_leaf_rows leaf
                join source_transactions source on source.org_id=leaf.org_id
                  and source.source_key=leaf.source_key and source.record_key=leaf.record_key
                  and coalesce(source.is_deleted,0)=0
                where leaf.org_id=%s and leaf.is_leaf=true and {project_group_sql()}=any(%s::text[])
                group by {project_group_sql()} order by {project_group_sql()}""".lower().split())
            locked_parent_reads = []
            diagnostic_queries = {}
            execute = AsyncCursor.execute
            generation_diagnostics = []
            generation_results = {}
            fetchall = AsyncCursor.fetchall

            async def observed_fetchall(cur):
                diagnostic = generation_results.get(id(cur.pgresult))
                fetch_started = perf_counter()
                result = await fetchall(cur)
                if diagnostic is not None:
                    diagnostic["fetch_ms"] = (perf_counter() - fetch_started) * 1000
                    # Measure proof amplification without retaining or logging
                    # business identifiers. Whole proofs differ by project;
                    # inventory their large subtrees separately.
                    import hashlib

                    components = {}
                    for row in result:
                        proof = row.get("input_proof")
                        if not isinstance(proof, dict):
                            continue
                        inputs = proof.get("inputs")
                        fields = {"proof": proof, "publication": proof.get("publication")}
                        publication = proof.get("publication")
                        if isinstance(publication, dict):
                            fields.update({"publication." + key: value for key, value in publication.items()})
                        if isinstance(inputs, dict):
                            fields["versions"] = inputs.get("versions")
                            scope = inputs.get("scope")
                            if isinstance(scope, dict):
                                fields.update({"scope." + key: value for key, value in scope.items()})
                        for key, value in fields.items():
                            encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                                                 ensure_ascii=False).encode("utf-8")
                            stats = components.setdefault(key, {"bytes": 0, "copies": 0, "unique": {}})
                            stats["bytes"] += len(encoded)
                            stats["copies"] += 1
                            stats["unique"][hashlib.sha256(encoded).hexdigest()] = len(encoded)
                    diagnostic["proof_components"] = {key: {
                        "bytes": stats["bytes"], "copies": stats["copies"],
                        "distinct": len(stats["unique"]), "unique_bytes": sum(stats["unique"].values()),
                    } for key, stats in components.items()}
                return result

            if os.environ.get("COSTFLOW_DIAGNOSE_GENERATION_SQL") == "1":
                monkeypatch.setattr(AsyncCursor, "fetchall", observed_fetchall)
            profile = None
            publication_stages = {}
            if os.environ.get("COSTFLOW_MEASURE_SOURCE_PUBLICATION") == "1":
                from functools import wraps

                from business_api import (
                    compute_projection_jobs,
                    source_flow_preparation,
                    source_flow_publication,
                )

                def measure_publication(module, name):
                    original = getattr(module, name)

                    @wraps(original)
                    async def measured(*args, **kwargs):
                        began = perf_counter()
                        try:
                            return await original(*args, **kwargs)
                        finally:
                            publication_stages.setdefault(name, []).append((perf_counter() - began) * 1000)

                    monkeypatch.setattr(module, name, measured)

                for module, names in (
                    (source_flow_publication, ("finalize_source_flow",
                        "prepare_source_flow_contexts", "persist_source_flow_scopes", "append_source_flow_events")),
                    (source_flow_preparation, ("read_source_flow_row_changes", "lock_source_flow_baselines")),
                    (compute_projection_jobs, ("complete_compute_job", "_run_deferred_publication_handler")),
                ):
                    for name in names:
                        measure_publication(module, name)
            if os.environ.get("COSTFLOW_PROFILE_SOURCE_COMMIT") == "1":
                import cProfile
                from functools import wraps

                from business_api import scalar_flow_content, source_flow_preparation

                profile = cProfile.Profile()
                stages = {}

                def measured_stage(module, name):
                    original = getattr(module, name)

                    @wraps(original)
                    async def measured(*args, **kwargs):
                        stage_started = perf_counter()
                        result = await original(*args, **kwargs)
                        stages.setdefault(name, []).append((perf_counter() - stage_started) * 1000)
                        if name == "prepare_source_flow_images" and result:
                            stages["preparation_counts"] = {key: result[key] for key in (
                                "scope_count", "unique_image_count", "decoded_bytes", "compressed_bytes")}
                        return result

                    monkeypatch.setattr(module, name, measured)

                for module, name in ((scalar_flow_content, "capture_flow_change_baselines"),
                                     (source_flow_preparation, "_source_images"),
                                     (source_flow_preparation, "prepare_source_flow_images")):
                    measured_stage(module, name)

            async def observe(cur, sql, params=None, **kwargs):
                normalized = " ".join(str(sql).lower().split())
                # Collect aggregate candidates broadly, then require the exact
                # grouped/scoped query below; unknown variants must not pass.
                if (normalized.startswith("select") and "sum(leaf.split_amount)" in normalized
                        and "from business_flow_projection_leaf_rows leaf" in normalized):
                    rollup_reads.append((normalized, params))
                diagnostic = None
                if os.environ.get("COSTFLOW_DIAGNOSE_GENERATION_SQL") == "1" and "pending_jobs as materialized" in normalized:
                    # Diagnostic only: explain at the actual before/after source
                    # state. This extra read is inside the business timer, so
                    # diagnostic runs must never qualify performance thresholds.
                    await execute(cur, "explain (analyze,buffers,format json) " + str(sql), params)
                    diagnostic = {"plan": (await fetchall(cur))[0]["QUERY PLAN"][0]}
                if os.environ.get("COSTFLOW_EXPLAIN_SOURCE_COVERAGE") == "1":
                    if normalized.startswith("/* source_projection_coverage */"):
                        diagnostic_queries.setdefault("source_coverage", (sql, params))
                    elif "pending_jobs as materialized" in normalized:
                        diagnostic_queries.setdefault("publication_inputs", (sql, params))
                directory_identity = normalized == directory_identity_sql
                if (not directory_identity and normalized.startswith("select")
                        and "raw_json" in normalized and "from source_transactions" in normalized):
                    if normalized.startswith("select caption as original_name,min(priority)"):
                        assert params == {"org": "local"}
                        evidence_projections.append((cur, ("original_name", "original_priority", "door_evidence")))
                    elif normalized.startswith("select s.source_key,s.record_key,item->>'project' caption"):
                        assert params == ("local",) and "item->>'work_description' ~*" in normalized
                        evidence_projections.append((cur, ("source_key", "record_key", "caption", "work")))
                    else:
                        body_reads.append((normalized, params))
                if "version.values as base_values" in normalized:
                    publisher_body_scopes.append(set(params[2]))
                query_started = perf_counter()
                result = await execute(cur, sql, params, **kwargs)
                if evidence_projections and evidence_projections[-1][0] is cur:
                    _, fields = evidence_projections[-1]
                    assert tuple(col.name for col in cur.description) == fields
                    evidence_projections[-1] = (None, fields)
                if directory_identity:
                    # The directory embeds master.raw_json and a source EXISTS,
                    # but returns identities, not source bodies. Exempt only this
                    # exact query and prove its actual result shape and org scope.
                    assert params == ("local",)
                    assert [cur.pgresult.fname(index) for index in range(cur.pgresult.nfields)] == [b"project_id"]
                    directory_identity_reads.append(cur.pgresult.ntuples)
                if normalized.startswith("select * from source_transactions where org_id") and "for update" in normalized:
                    locked_parent_reads.append((params, cur.pgresult.ntuples))
                stats = sql_times.setdefault(normalized, [0, 0.0])
                stats[0] += 1
                stats[1] += (perf_counter() - query_started) * 1000
                if diagnostic is not None:
                    diagnostic.update(result=cur.pgresult, execute_ms=(perf_counter() - query_started) * 1000)
                    generation_results[id(cur.pgresult)] = diagnostic
                    generation_diagnostics.append(diagnostic)
                return result

            monkeypatch.setattr(AsyncCursor, "execute", observe)
            started = perf_counter()
            if profile:
                profile.enable()
            try:
                changed = await repository.commit_source_delta(commit, user=user, impact=impact,
                    operation_id=commit.client_import_id, diagnostics_id="scale-change")
            finally:
                if profile:
                    profile.disable()
            record_property("delta_source_commit_ms", (perf_counter() - started) * 1000)
            assert changed.revision == first.revision + 1 and changed.rows_imported == 25208
            # Original-form evidence adds one bounded cache read. The two
            # ordinary body reads still reuse only the 200 changed identities.
            evidence_reads = [(sql, params) for sql, params in body_reads
                              if "raw_json ? '_original_form'" in sql]
            assert len(evidence_reads) == 1
            assert evidence_reads[0][1][:2] == ("local", "speed_lark")
            assert len(body_reads) == 3
            assert [fields[0] for _, fields in evidence_projections] == ["original_name", "source_key"]
            assert len(directory_identity_reads) == int(flow_delta)
            assert all("record_key=any(" in sql for sql, _ in body_reads)
            assert all(set(params[-1]) == set(checked.upload_record_keys) for _, params in body_reads)
            assert len(locked_parent_reads) == 1
            parent_params, parent_count = locked_parent_reads[0]
            assert parent_count == 200 and set(parent_params[3]) == set(checked.upload_record_keys)
            async with repository._pool.connection() as conn:
                untouched_after = await (await conn.execute("select record_key,xmin::text as version "
                    "from source_transactions where record_key>='scale:00200' order by record_key")).fetchall()
                assert untouched_after == untouched_before
                counts = await (await conn.execute("select count(*) as total,count(*) filter(where amount='101') as changed "
                                                  "from source_transactions where is_deleted=0")).fetchone()
                assert dict(counts) == {"total": 25208, "changed": 200}
                stored = await (await conn.execute("select payload,octet_length(payload::text) as audit_bytes from business_mutations where operation_id=%s",
                                                  (commit.client_import_id,))).fetchone()
                assert len(stored["payload"]["rows"]) == 200
                assert stored["payload"]["source_change_counts"]["source_changed_rows"] == 200
                assert "items" not in stored["payload"]["inventory"]
                assert stored["payload"]["inventory"]["item_count"] == 25208
                assert len(json.dumps(stored["payload"]["inventory"]).encode()) < 1024
                record_property("delta_audit_payload_logical_bytes", stored["audit_bytes"])
            # The source transaction alone is not the business terminal.
            result = await repository.run_queued_compute_jobs(max_jobs=5)
            record_property("delta_through_financial_publication_ms", (perf_counter() - started) * 1000)
            assert result.completed == 5 and result.failed == 0, result.model_dump()
            if flow_delta:
                from costflow.services.cloud_runtime import (
                    CloudScope,
                    SnapshotEnvelope,
                    _manifest_from_payload,
                )
                from costflow.services.source_flow_delta import prepare_source_flow_candidate

                async with repository._pool.connection() as conn:
                    events = await (await conn.execute("select event_sequence,authoritative_result from business_change_events "
                        "where operation_id=%s and operation='source_flow_published'", (commit.client_import_id,))).fetchall()
                    assert len(events) == 1
                    patch, = events[0]["authoritative_result"]["source_flow_delta"]["patches"]
                    assert len(patch["upserts"]) == 200 and not patch["deletes"]
                    scope = CloudScope(user.user_id, "local", "__org__", "flow")
                    old = SnapshotEnvelope(_manifest_from_payload(scope, before_flow), before_flow["payload"])
                    candidate = prepare_source_flow_candidate(old, patch,
                        operation_id=commit.client_import_id, event_sequence=events[0]["event_sequence"])
                    assert candidate is not None and len(candidate.payload["rows"]) == 25208
                    head = await (await conn.execute("select manifest->>'root' as root from business_flow_content_heads "
                        "where org_id='local'")).fetchone()
                    assert candidate.payload["rows"].bucket_index.root == head["root"]
                    changed_ids = {row["row_key"] for row in patch["upserts"]}
                    assert all(row is old.payload["rows"].row(row["row_key"])
                        for row in candidate.payload["rows"] if row["row_key"] not in changed_ids)
                record_property("delta_through_verified_flow_candidate_ms", (perf_counter() - started) * 1000)
            record_property("delta_sql_statement_count", sum(stats[0] for stats in sql_times.values()))
            if publication_stages:
                record_property("delta_publication_stages_ms", json.dumps(publication_stages))
            if flow_delta:
                assert len(rollup_reads) == 1
                assert rollup_reads[0][0] == scoped_rollup_sql
                assert len(rollup_reads[0][1]) == 2 and rollup_reads[0][1][0] == "local"
                assert set(rollup_reads[0][1][1]) == {f"scale-{index:03d}" for index in range(12)}
            record_property("delta_lease_renew_statements", sum(stats[0] for statement, stats in sql_times.items()
                if statement.startswith("update business_compute_jobs set heartbeat_at=now()")))
            record_property("delta_slowest_sql", json.dumps([
                {"statement": statement[:1000], "calls": stats[0], "elapsed_ms": round(stats[1], 3)}
                for statement, stats in sorted(sql_times.items(), key=lambda pair: pair[1][1], reverse=True)[:15]]))
            expected = {f"scale-{index:03d}" for index in range(12)}
            assert publisher_body_scopes == [expected]
            record_property("delta_publisher_body_project_count", len(expected))
            async with repository._pool.connection() as conn:
                timings = await (await conn.execute("select job_type,extract(epoch from finished_at-started_at)*1000 as elapsed_ms "
                    "from business_compute_jobs where operation_id=%s order by started_at", (commit.client_import_id,))).fetchall()
                for row in timings:
                    record_property("delta_job_" + row["job_type"] + "_ms", float(row["elapsed_ms"]))
                job = await (await conn.execute("select project_ids,request_scope from business_compute_jobs "
                    "where operation_id=%s and job_type='recalculate_project_rollups'", (commit.client_import_id,))).fetchone()
                assert set(job["project_ids"]) == expected
                assert job["request_scope"]["scope_version"] == 2
                after_heads = await (await conn.execute("select *,xmin::text as physical_version from "
                    "business_project_financial_heads order by project_id")).fetchall()
                assert {after["project_id"] for before, after in zip(before_heads, after_heads, strict=True)
                        if before != after} == expected
                after_proofs = await (await conn.execute("select project_id,input_hash from business_project_financial_snapshot_read "
                    "where output_revision=(select max(output_revision) from business_project_rollup_outputs) order by project_id")).fetchall()
                assert {after["project_id"] for before, after in zip(before_proofs, after_proofs, strict=True)
                        if before != after} == expected
                assert (await (await conn.execute("select count(*) as n from business_project_financial_versions")).fetchone())["n"] == 450
                assert (await (await conn.execute("select sum((values->>'summary_dynamic_cost')::numeric) as cost "
                    "from business_project_financial_current_read")).fetchone())["cost"] == 25208 * 100 + 200
                assert await (await conn.execute("select revision from business_dependency_revisions where scope_key='global'")).fetchall() == global_before
            if profile:
                import io
                import pstats

                record_property("source_commit_profile_stages", json.dumps(stages))
                for sort in ("cumulative", "tottime"):
                    stream = io.StringIO()
                    pstats.Stats(profile, stream=stream).strip_dirs().sort_stats(sort).print_stats(30)
                    record_property("source_commit_profile_" + sort, stream.getvalue())
            for index, diagnostic in enumerate(generation_diagnostics):
                result = diagnostic.pop("result")
                diagnostic["rows"] = result.ntuples
                diagnostic["column_bytes"] = {result.fname(column).decode(): sum(
                    len(result.get_value(row, column) or b"") for row in range(result.ntuples))
                    for column in range(result.nfields)}
                record_property(f"generation_sql_diagnostic_{index}", json.dumps(diagnostic))
            if flow_delta:
                # Independent full aggregate after the business timer proves
                # the scoped refresh retains every untouched project summary.
                from business_api.postgres_read_models import (
                    PostgresReadModelProvider,
                    _flow_rollup,
                )
                from business_api.project_analysis_outputs import _build_with_transaction_reader

                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        all_rollups = await _build_with_transaction_reader(cur, lambda fetch:
                            [_flow_rollup(row) for row in PostgresReadModelProvider("", org_id="local",
                                query_runner=fetch)._flow_rollup_rows(None)])
                assert candidate.payload["presentation"]["metadata"]["rollups"] == all_rollups
            # Diagnostic repetitions run after every business-terminal timer.
            # They use the same captured read SQL and transaction-local settings.
            if diagnostic_queries:
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        for label, (query, params) in diagnostic_queries.items():
                            for mode in ("on", "off"):
                                await execute(cur, "select set_config('jit',%s,true)", (mode,))
                                await execute(cur, "explain (analyze,buffers,format json) " + str(query), params)
                                plan = next(iter((await cur.fetchone()).values()))[0]
                                record_property(f"{label}_jit_{mode}_plan", json.dumps(plan))
        finally:
            await repository._pool.close()

    _run_async(scenario())
